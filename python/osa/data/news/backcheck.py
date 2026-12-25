# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""backcheck: `news backcheck --from T --to T [--json] [--volume-vs DAY]`, the pass rule of the news_reliable gate.

Completeness: each news source (the sources of sources.py, and the e-mail source) is asked again for the window's
items through its own code (requests + parse; the e-mail source re-reads its mailboxes and the processed mailbox read
only, into a fresh spool), and every answered item published in [from, to] is looked up in the store by its source
key: the item id (title + day), or the source's own id (api + source id, the day's .sid file), on the item's day and
the days next to it. Per source: the items in the window, the ones missing (with their keys) and the latency (first
seen - published). A source that could not be asked is unchecked. This twin answers from recorded folders only
(--recorded DIR); --live is refused (the feeds-owner guard first, then: this twin makes no provider call).

Volume: per api, the items the store has in [from, to] against a reference news store on DAY in the same US Eastern
clock window ($OSA_PUBLIC_OSA_DATA/db/news/store/DAY/news.jsonl, read only). A source more than 50% below is flagged."""
import json
import math
import os
import shutil
import sys
import time as _time

from osa.calendar import market as cal
from osa.core import json_io
from osa.data.news.email import RecordedMailBox, email_settings, poll_email
from osa.data.news.item import et_day, from_line
from osa.data.news.service import load_recorded, load_watch, osa_owns_feeds
from osa.data.news.source import Fetcher, Response, load_status
from osa.data.news.sources import make_source, source_names
from osa.data.news.store import Store


def _day_shift(day, n):
    d = cal.parse_date(day)
    if d is None:
        return day
    return cal.iso(cal.civil_from_days(cal.days_from_civil(d) + n))


class _StoreView:
    """the store's days: their items by id and their source ids (api \\t source id -> item id)"""

    def __init__(self, store):
        self._store = store
        self._days = {}

    def _load(self, day):
        if day in self._days:
            return self._days[day]
        by_id, by_sid = {}, {}
        for i in self._store.day_items(day):
            by_id[i.id] = i
        t = json_io.read_text(self._store.dir() + "/" + day + ".sid")
        if t is not None:
            for l in t.split("\n"):
                a = l.find("\t")
                b = -1 if a < 0 else l.find("\t", a + 1)
                if b >= 0:
                    by_sid[l[:b]] = l[b + 1:]
        self._days[day] = (by_id, by_sid)
        return self._days[day]

    def find(self, i):
        day = et_day(i.time)
        for n in (0, -1, 1):
            by_id, by_sid = self._load(_day_shift(day, n))
            if i.id in by_id:
                return by_id[i.id]
            if i.source_id:
                s = by_sid.get(i.api + "\t" + i.source_id)
                if s is not None and s in by_id:
                    return by_id[s]
        return None


def _parse_when(s):
    if not s:
        return 0
    if s.isdigit() and s.isascii():
        return int(s)
    t = cal.parse_time(s)
    return t if t is not None else 0


class BackcheckSource:
    def __init__(self, source=""):
        self.source = source
        self.checked = False
        self.error = ""
        self.requests = self.failed = self.answered_items = self.in_window = 0
        self.oldest = 0
        self.missing = []    # {api, id, source_id, time, title}
        self.latency = []
        self.skipped = ""    # not asked, and not a failure: a backup-only source that did not run in the window


class BackcheckLimits:
    """The hard limits of a back-check, so it never hangs: each request's own timeout (connect included), each
    source's wall-clock budget, and the whole run's deadline. A source cut by either is unchecked."""

    def __init__(self, request_timeout_sec=20, source_timeout_sec=120, deadline_sec=480, start=None):
        self.request_timeout_sec = request_timeout_sec   # --request-timeout
        self.source_timeout_sec = source_timeout_sec     # --source-timeout: no request of a source starts after this
        self.deadline_sec = deadline_sec                 # --deadline: no request starts after this
        self.start = _time.monotonic() if start is None else start


class BackcheckReport:
    def __init__(self):
        self.frm = self.to = 0
        self.sources = []
        self.missing = self.unchecked = 0


def backcheck_items(out, answered, store, frm, to):
    view = _StoreView(store)
    done = set()
    for i in answered:
        out.answered_items += 1
        if i.time and (not out.oldest or i.time < out.oldest):
            out.oldest = i.time
        if i.time < frm or i.time > to or i.id in done:
            continue
        done.add(i.id)
        out.in_window += 1
        v = view.find(i)
        if v is not None:
            out.latency.append(int(v.fetched - i.time))
            continue
        out.missing.append({"api": i.api, "id": i.id, "source_id": i.source_id, "time": cal.et_iso(i.time),
                            "title": i.title})


def backcheck_source(src, f, store, symbols, frm, to, limits=None):
    limits = limits or BackcheckLimits()
    out = BackcheckSource(src.name())
    answered = []
    began = _time.monotonic()
    reqs = src.requests(symbols, frm, to)
    cut = False
    for k, req in enumerate(reqs):
        now = _time.monotonic()
        left_src = limits.source_timeout_sec - (now - began) if limits.source_timeout_sec > 0 else 1e9
        left_all = limits.deadline_sec - (now - limits.start) if limits.deadline_sec > 0 else 1e9
        left = min(left_src, left_all)
        if left <= 0:   # a hang never holds the run: the rest of the source is unchecked
            out.error = (("back-check deadline %d" % limits.deadline_sec) if left_all <= 0
                         else ("source timeout %d" % limits.source_timeout_sec)) + \
                " s reached after %d of %d requests" % (k, len(reqs)) + ("" if not out.error else "; " + out.error)
            cut = True
            break
        tmo = limits.request_timeout_sec if limits.request_timeout_sec > 0 else 0
        st = src.settings.request_timeout_sec
        if st > 0 and (tmo == 0 or st < tmo):
            tmo = st
        if tmo == 0 or left < tmo:   # never past the budget by 1 s
            tmo = max(1, int(math.ceil(left)))
        req.timeout_sec = tmo
        out.requests += 1
        if src.settings.rate_per_min > 0:
            f.pace(req, src.settings.rate_per_min)
        resp = f.get(req)
        if resp.status != 200:
            out.failed += 1
            if not out.error:
                out.error = req.label + ": " + ("HTTP %d" % resp.status if resp.status else resp.error or "no answer")
            continue
        p = src.parse(req, resp.body, to)
        if not p.ok:
            out.failed += 1
            if not out.error:
                out.error = req.label + ": " + p.error
            continue
        answered.extend(p.items)
    out.checked = not cut and out.requests > 0 and out.failed == 0
    if out.requests == 0 and not cut:
        out.error = "no requests (no watched symbols?)"
    backcheck_items(out, answered, store, frm, to)
    return out


class RecordedFetcher(Fetcher):
    """Recorded answers (the replay format of service.load_recorded): a request is answered by the record of its
    source and label (and its symbols when the record names some); one with no record gets status 0"""

    def __init__(self, d):
        rec, why = load_recorded(d)
        self._ok = rec is not None
        self._error = "" if self._ok else why
        self._answers = [(r.source, r.label, list(r.symbols), Response(r.status, r.body, r.error)) for r in rec or []]

    def ok(self):
        return self._ok

    def error(self):
        return self._error

    def get(self, r):
        for source, label, syms, resp in self._answers:
            if source == r.source and label == r.label and (not syms or syms == list(r.symbols)):
                return resp
        return Response(0, "", "no recorded answer")


class VolumeRow:
    def __init__(self, api=""):
        self.api = api
        self.osa = self.old_osa = 0
        self.flagged = False


def _apis_of(i):
    a = list(i.apis)
    if not a and i.api:
        a.append(i.api)
    return a


def volume_vs(store, osa_data, day, frm, to):
    """(rows, why): per api, items in [from, to] in the store against the reference store on day, same clock window"""
    rows = {}
    why = ""
    d = et_day(frm)
    while True:
        for i in store.day_items(d):
            if frm <= i.time <= to:
                for a in _apis_of(i):
                    rows.setdefault(a, VolumeRow(a)).osa += 1
        if d >= et_day(to):
            break
        d = _day_shift(d, 1)
    dd = cal.parse_date(day)
    if not osa_data or dd is None:
        return [], ("$OSA_PUBLIC_OSA_DATA is not set" if not osa_data else "not a day: " + day)
    a, b = cal.to_et(frm), cal.to_et(to)
    span = cal.days_from_civil(b.date) - cal.days_from_civil(a.date)
    ofrom = cal.from_et(dd, a.minute, a.second)
    oto = cal.from_et(cal.civil_from_days(cal.days_from_civil(dd) + span), b.minute, b.second)
    last = {}
    d = day
    while True:
        path = osa_data + "/db/news/store/" + d + "/news.jsonl"
        t = json_io.read_text(path)
        if t is not None:
            for l in t.split("\n"):
                i = from_line(l)
                if i is not None:
                    last[i.id] = i
        elif d == day:
            why = "no " + path
        if d >= et_day(oto):
            break
        d = _day_shift(d, 1)
    for k in sorted(last):
        i = last[k]
        if ofrom <= i.time <= oto:
            for x in _apis_of(i):
                rows.setdefault(x, VolumeRow(x)).old_osa += 1
    out = []
    for k in sorted(rows):
        r = rows[k]
        r.flagged = r.old_osa > 0 and r.osa * 2 < r.old_osa
        out.append(r)
    return out, why


def backcheck_json(r):
    src = []
    for s in r.sources:
        l = sorted(s.latency)
        lat = {}
        if l:
            lat = {"n": len(l), "median_s": l[len(l) // 2], "p90_s": l[min(len(l) - 1, len(l) * 9 // 10)],
                   "max_s": l[-1], "mean_s": int(sum(l) / len(l))}
        src.append({"source": s.source, "checked": s.checked, "error": s.error, "requests": s.requests,
                    "failed": s.failed, "answered": s.answered_items, "in_window": s.in_window,
                    "missing_count": len(s.missing), "missing": s.missing,
                    "oldest_answered": cal.et_iso(s.oldest) if s.oldest else None,
                    "reaches_from": bool(s.oldest and s.oldest <= r.frm), "latency": lat, "skipped": s.skipped})
    return {"from": cal.et_iso(r.frm), "to": cal.et_iso(r.to), "missing": r.missing, "unchecked": r.unchecked,
            "pass": r.missing == 0 and r.unchecked == 0, "sources": src}


def backcheck_text(r):
    j = backcheck_json(r)
    o = ["news back-check " + j["from"] + " .. " + j["to"] + " ET\n"]
    for s in j["sources"]:
        o.append("  " + s["source"] + ": ")
        if s["skipped"]:
            o.append("skipped (" + s["skipped"] + ")\n")
            continue
        if not s["checked"]:
            o.append("UNCHECKED (" + s["error"] + ") ")
        o.append("%d in window, %d missing" % (s["in_window"], s["missing_count"]))
        if "median_s" in s["latency"]:
            o.append(", latency median %d s, max %d s" % (s["latency"]["median_s"], s["latency"]["max_s"]))
        if not s["reaches_from"] and s["answered"] > 0:
            o.append(" (the answer does not reach back to the window start)")
        o.append("\n")
        for m in s["missing"]:
            o.append("    missing " + m["api"] + " " + m["id"] + (" (" + m["source_id"] + ")" if m["source_id"] else "") +
                     " " + m["time"] + " " + m["title"] + "\n")
    o.append(("PASS" if j["pass"] else "FAIL") + ": %d missing, %d unchecked\n" % (r.missing, r.unchecked))
    return "".join(o)


def backcheck_main(prod_root, live_ok, watch_file, opt, out=None, err=None, backup_only=()):
    """the CLI; opt maps --flags to values (--request-timeout, --source-timeout, --deadline: whole seconds, the
    BackcheckLimits). backup_only: the free backups of the provider chain (news: nasdaq), asked only when their status
    shows a try in [from, to], skipped (not unchecked) otherwise. Returns the exit code (0 pass, 1 fail, 2 refused,
    64 usage)."""
    out = out or sys.stdout
    err = err or sys.stderr
    rep = BackcheckReport()
    limits = BackcheckLimits()
    for flag, attr in (("--request-timeout", "request_timeout_sec"), ("--source-timeout", "source_timeout_sec"),
                       ("--deadline", "deadline_sec")):
        if flag not in opt:
            continue
        x = opt[flag]
        if not x or not (x.isdigit() and x.isascii()) or int(x) < 1:
            err.write("news backcheck: " + flag + " is whole seconds, at least 1\n")
            return 64
        setattr(limits, attr, int(x))
    rep.frm = _parse_when(opt.get("--from", ""))
    rep.to = _parse_when(opt.get("--to", ""))
    if not rep.frm or not rep.to or rep.to < rep.frm:
        err.write("news backcheck: --from and --to are times (epoch seconds, or US Eastern YYYY-MM-DDTHH:MM[:SS]), "
                  "from <= to\n")
        return 64
    live, recorded, as_json = "--live" in opt, "--recorded" in opt, "--json" in opt
    if live and recorded:
        err.write("news backcheck: --live or --recorded, not both\n")
        return 64
    if not live and not recorded and "--volume-vs" not in opt:
        err.write("news backcheck: the completeness check needs --live (the feeds owner osa_prod, each source's job enabled) "
                  "or\n--recorded DIR; --volume-vs DAY alone reads only the stores\n")
        return 64
    if live:   # one poller per provider: the guard comes before anything else
        ok, why = osa_owns_feeds(prod_root)
        if not ok:
            err.write("news fetch refused: " + why + "\n")
            return 2
        err.write("news fetch refused: this twin makes no provider call (use --recorded DIR)\n")
        return 2
    store = Store(prod_root, 3650)
    res = {}
    rc = 0
    if recorded:
        watch = load_watch(watch_file)
        f = RecordedFetcher(opt["--recorded"])
        if not f.ok():
            err.write("news backcheck: " + f.error() + "\n")
        only = {w for w in opt.get("--sources", "").split(",") if w} if "--sources" in opt else set()
        for name in source_names():
            if only and name not in only:
                continue
            src = make_source(name)
            if src is None:
                continue
            src.set_data_root(prod_root)
            if name in backup_only and load_status(prod_root, name).last_try < rep.frm:   # never tried since the window start
                s = BackcheckSource(name)
                s.checked = True
                s.skipped = "backup only, not used in the window"
                rep.sources.append(s)
                continue
            rep.sources.append(backcheck_source(src, f, store, watch, rep.frm, rep.to, limits))
        if not only or "email" in only:
            s = BackcheckSource("email")
            file, _ = json_io.read_json(prod_root + "/news/email/api_settings.json")
            settings = email_settings(json.loads(json.dumps(file)) if isinstance(file, dict) else {})
            processed = settings.get("processed_mailbox", "")
            if processed and isinstance(settings.get("rules"), list):
                more = []
                for r in settings["rules"]:
                    more.append(r)
                    c = dict(r)
                    c["mailbox"] = processed
                    more.append(c)
                settings["rules"] = more
            hours = (_time.time() - rep.frm) / 3600.0 + 24
            settings["lookback_hours"] = max(hours, 24.0)
            spool = prod_root + "/news/backcheck/email_spool"
            shutil.rmtree(spool, ignore_errors=True)
            why = ""
            box = None
            if os.path.isdir(opt["--recorded"] + "/email"):
                box = RecordedMailBox(opt["--recorded"] + "/email")
            else:
                why = "no recorded mailbox (" + opt["--recorded"] + "/email)"
            if box is not None:
                p = poll_email(settings, box, spool, int(_time.time()), True)
                box.close()
                s.requests = p.requests
                if not p.ok:
                    why = p.error
                elif p.errors:
                    why = p.errors[0][0] + ": " + p.errors[0][1]
                s.failed = 0 if not why else 1
                backcheck_items(s, p.items, store, rep.frm, rep.to)
            s.error = why
            s.checked = box is not None and not why
            rep.sources.append(s)
            shutil.rmtree(spool, ignore_errors=True)
        for s in rep.sources:
            rep.missing += len(s.missing)
            rep.unchecked += 0 if s.checked else 1
        res = backcheck_json(rep)
        if rep.missing or rep.unchecked:
            rc = 1
    else:
        res = {"from": cal.et_iso(rep.frm), "to": cal.et_iso(rep.to)}
    vtext = ""
    if "--volume-vs" in opt:
        day = opt["--volume-vs"]
        rows, why = volume_vs(store, os.environ.get("OSA_PUBLIC_OSA_DATA", ""), day, rep.frm, rep.to)
        v = []
        flagged = 0
        o = ["volume vs old_osa " + day + " (same clock window)" + (": " + why if why else "") + "\n"]
        for r in rows:
            v.append({"api": r.api, "osa": r.osa, "old_osa": r.old_osa, "flagged": r.flagged})
            flagged += 1 if r.flagged else 0
            o.append("  %s: osa_prod %d, old_osa %d%s\n" % (r.api, r.osa, r.old_osa,
                                                       "  FLAG: more than 50% below" if r.flagged else ""))
        res["volume"] = {"day": day, "error": why, "flagged": flagged, "apis": v}
        vtext = "".join(o)
    if as_json:
        out.write(json_io.dumps(res) + "\n")
    else:
        out.write((backcheck_text(rep) if recorded else "") + vtext)
    return rc
