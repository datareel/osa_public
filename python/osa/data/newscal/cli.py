# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""`news calendar ...`: the economic and earnings calendar (the engine's calendar job; the same options, stdout, exit
codes and files).

  news calendar [fetch] [--days N] [--sources LIST] [--live] [--out DIR] [--no-macro]
  news calendar set NAME DAY (--moved-to DAY [HH:MM] | --postponed | --cancelled | --actual X | --clear)
                    [--symbol S] [--kind K] [--note TEXT] [--out DIR] [--no-macro]
  news calendar show DAY [--out DIR]
  test options of fetch / set: --now WHEN, --replay DIR (recorded answers), --request-log FILE, --no-keys, --test-keys

A fetch reads recorded answers (--replay DIR: <key>.body or <key>.status, the key being the request's path and
parameters, no host and no key parameter, see answer_key), or, as the twin's own data feed, asks the same requests
live (--live) through python/osa/data/feeds, only when every gate there is open (feeds_owner.json says osa_public, --live,
the developer's own keys, every write in $OSA_PUBLIC_DATA); a closed gate refuses the fetch naming it (exit 2).
The calendar API sources run as the provider chain `calendar` (etc/providers.json); the official schedules are its
supplements. While the reference project owns the feeds nothing is fetched (exit 2, status HELD). A source that fails
is listed in the output and alerted once a day (var/alerts.jsonl).

Files: <output root>/db/news/calendar/<day>/calendar.jsonl and inputs/manual.jsonl (the output root: the staging root
until a root is handed over; the reference project's data is refused), then $OSA_PUBLIC_DATA/etc/macro_calendar.json
(macro_calendar/1): the jobs report, CPI, PPI and FOMC decision / press conference in the window are added or moved,
the ones the calendar marks postponed or cancelled taken out; every other event and `major` flag is kept.
Exit: 0 done, 1 every source failed (or a write failed), 2 refused, 64 bad options."""
import datetime
import fcntl
import json
import math
import os
import sys
import time as _time

from osa.calendar import macro as macro_cal
from osa.calendar import market as cal
from osa.core import json_io
from osa.core.output_root import output_allowed, read_output_root
from osa.data import provider_chain as pc
from osa.data.newscal import entries as ent
from osa.data.newscal import sources as src
from osa.manager.alerts import AlertLog

PROG = "news calendar"
UTC = datetime.timezone.utc
REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))))


class UsageError(Exception):
    pass


def _quote_plus(s):
    hexd = "0123456789ABCDEF"
    o = []
    for c in s.encode("utf-8"):
        ch = chr(c)
        if ch.isascii() and (ch.isalnum() or ch in "-_.~"):
            o.append(ch)
        elif ch == " ":
            o.append("+")
        else:
            o.append("%" + hexd[c >> 4] + hexd[c & 15])
    return "".join(o)


def answer_key(path, params):
    """the recorded answer's name: the request's path and parameters (the key parameter left out), [A-Za-z0-9._-]
    kept, the rest '_'"""
    q = "&".join(_quote_plus(k) + "=" + _quote_plus(v) for k, v in params if k != "api_key")
    u = path + ("?" + q if q else "")
    return "".join(c if (c.isascii() and c.isalnum()) or c in "._-" else "_" for c in u)


class ReplayHttp:
    """recorded answers only: <replay>/<key>.status (a failed request) or <key>.body; no network in this twin"""

    def __init__(self, replay, request_log=""):
        self.replay, self.request_log = replay, request_log

    def get(self, path, headers, params, key_record):
        key = answer_key(path, params)
        if self.request_log:
            if not json_io.write_allowed(self.request_log):
                raise src.HttpError("request log refused: " + self.request_log)
            with open(self.request_log, "a", encoding="utf-8") as fh:
                fh.write(key + "\n")
        if not self.replay:
            raise src.HttpError("no answer from %s: fetch disabled" % path, 0)
        base = os.path.join(self.replay, key)
        if os.path.exists(base + ".status"):
            s = (json_io.read_text(base + ".status") or "").strip()
            try:
                code = int(s.split()[0]) if s else 0
            except ValueError:
                code = 0
            raise src.HttpError("HTTP %s from %s" % (s, path), code)
        try:
            with open(base + ".body", "rb") as fh:
                return fh.read().decode("utf-8", "ignore")
        except OSError:
            raise src.HttpError("no answer from %s: no recorded answer" % path, 0)


def _log(err, msg):
    t = _time.time()
    lt = _time.localtime(t)
    err.write("%s,%03d news.calendar %s\n" % (_time.strftime("%Y-%m-%d %H:%M:%S", lt), int((t % 1) * 1000), msg))
    err.flush()


# ---------------------------------------------------------------- the command line
class Args:
    def __init__(self):
        self.cmd = self.out = self.symbol = self.kind = self.note = self.now_s = self.replay = self.request_log = ""
        self.sources = ",".join(src.calendar_sources())
        self.days = 30
        self.pos, self.moved_to = [], []
        self.postponed = self.cancelled = self.clear = self.has_actual = self.has_moved = False
        self.live = self.no_keys = self.test_keys = self.no_macro = False
        self.actual = 0.0


def _is_digit(c):
    return c.isascii() and c.isdigit()


def parse_args(argv, out):
    """Args, or raises UsageError (exit 64); None after --help (exit 0)"""
    a = Args()
    v = list(argv)
    if v and v[0] in ("-h", "--help"):
        out.write("usage: %s [fetch] [--days N] [--sources LIST] [--live] [--out DIR] [--no-macro]\n"
                  "       %s set NAME DAY (--moved-to DAY [HH:MM] | --postponed | --cancelled | --actual X | --clear)"
                  " [--symbol S] [--kind K] [--note TEXT] [--out DIR] [--no-macro]\n       %s show DAY [--out DIR]\n"
                  "  test options of fetch / set: --now WHEN, --replay DIR, --request-log FILE, --no-keys, --test-keys\n"
                  % (PROG, PROG, PROG))
        return None
    if not v or v[0].startswith("--"):
        v.insert(0, "fetch")
    a.cmd = v[0]
    if a.cmd not in ("fetch", "set", "show"):
        raise UsageError("argument cmd: invalid choice: '%s' (choose from 'fetch', 'set', 'show')" % a.cmd)
    modes = 0
    i = 1
    while i < len(v):
        o, val, inl = v[i], "", False
        if o.startswith("--") and "=" in o:
            o, val = o.split("=", 1)
            inl = True

        def need():
            nonlocal i
            if inl:
                return val
            if i + 1 >= len(v) or (v[i + 1].startswith("-") and len(v[i + 1]) > 1 and not _is_digit(v[i + 1][1])):
                raise UsageError("argument %s: expected one argument" % o)
            i += 1
            return v[i]
        fs_ = a.cmd in ("fetch", "set")
        if o == "--out":
            a.out = need()
        elif o == "--days" and a.cmd == "fetch":
            d = need()
            try:
                n = int(d, 10) if d and d.strip() == d else None
            except ValueError:
                n = None
            if n is None or n < 1 or n > 400:
                raise UsageError("argument --days: invalid int value: '%s'" % d)
            a.days = n
        elif o == "--sources" and a.cmd == "fetch":
            a.sources = need()
        elif o == "--live" and a.cmd == "fetch":
            a.live = True
        elif o == "--now" and fs_:
            a.now_s = need()
        elif o == "--replay" and fs_:
            a.replay = need()
        elif o == "--request-log" and fs_:
            a.request_log = need()
        elif o == "--no-keys" and fs_:
            a.no_keys = True
        elif o == "--test-keys" and fs_:
            a.test_keys = True
        elif o == "--no-macro" and fs_:
            a.no_macro = True
        elif a.cmd == "set" and o == "--moved-to":
            a.has_moved = True
            modes += 1
            if inl:
                a.moved_to.append(val)
            while i + 1 < len(v) and not v[i + 1].startswith("-"):
                i += 1
                a.moved_to.append(v[i])
            if not a.moved_to:
                raise UsageError("argument --moved-to: expected at least one argument")
        elif a.cmd == "set" and o in ("--postponed", "--cancelled", "--clear"):
            setattr(a, o[2:], True)
            modes += 1
        elif a.cmd == "set" and o == "--actual":
            x = need()
            try:
                f = float(x.strip())
            except ValueError:
                raise UsageError("argument --actual: invalid float value: '%s'" % x)
            a.actual = f
            a.has_actual = True
            modes += 1
        elif a.cmd == "set" and o == "--symbol":
            a.symbol = need()
        elif a.cmd == "set" and o == "--kind":
            a.kind = need()
            if a.kind not in ("", "macro_release", "central_bank", "earnings"):
                raise UsageError("argument --kind: invalid choice: '%s' (choose from '', 'macro_release', "
                                 "'central_bank', 'earnings')" % a.kind)
        elif a.cmd == "set" and o == "--note":
            a.note = need()
        elif o.startswith("-") and len(o) > 1:
            raise UsageError("unrecognized arguments: " + v[i])
        else:
            a.pos.append(v[i])
        i += 1
    want = 2 if a.cmd == "set" else 1 if a.cmd == "show" else 0
    if len(a.pos) < want:
        raise UsageError("the following arguments are required: " +
                         ("day" if a.cmd == "show" else "name, day" if not a.pos else "day"))
    if len(a.pos) > want:
        raise UsageError("unrecognized arguments: " + a.pos[want])
    if a.live and a.test_keys:
        raise UsageError("--test-keys is a test option: not with --live")
    if a.live and a.replay:
        raise UsageError("--replay is a test option: not with --live")
    if a.cmd == "set":
        if modes == 0:
            raise UsageError("one of the arguments --moved-to --postponed --cancelled --actual --clear is required")
        if modes > 1:
            raise UsageError("argument: not allowed with another of --moved-to --postponed --cancelled --actual --clear")
    return a


def parse_now(s):
    """epoch seconds or YYYY-MM-DDTHH:MM:SSZ -> aware UTC datetime, or None"""
    if not s:
        return None
    if all(_is_digit(c) or c == "." for c in s):
        try:
            us = int(float(s) * 1000000 + 0.5)
        except ValueError:
            return None
        return datetime.datetime(1970, 1, 1, tzinfo=UTC) + datetime.timedelta(microseconds=us)
    t = cal.parse_time(s)
    return None if t is None else datetime.datetime.fromtimestamp(t, UTC)


def _et_date(now):
    e = cal.to_et(int(math.floor(now.timestamp())))
    return datetime.date(e.date.y, e.date.m, e.date.d)


# ---------------------------------------------------------------- the macro calendar (the pause on major events)
def macro_names(e):
    """the macro calendar's event names for one calendar entry: [(name, minutes after the entry's time)]"""
    kind, name = str(e.get("kind")), str(e.get("name"))
    if e.get("indicator"):
        return []
    if kind == "central_bank" and src.is_fomc_decision(name):
        return [("FOMC decision", 0), ("FOMC press conference", 30)]
    if kind != "macro_release":
        return []
    c = ent.canonical_release(name)
    return {"Employment Situation": [("Jobs report", 0)], "Consumer Price Index": [("CPI", 0)],
            "Producer Price Index": [("PPI", 0)]}.get(c, [])


def _plus_min(hhmm_s, add):
    m = cal.parse_hhmm(hhmm_s)
    if m is None or m < 0:
        return ""
    m += add
    return cal.hhmm(m) if 0 <= m < 1440 else ""


class MacroMerge:
    def __init__(self):
        self.added = self.moved = self.removed = 0
        self.changed = False
        self.notes = []


def refresh_macro_calendar(cal_out, base, target, today, days):
    """(MacroMerge, "") or (None, why): the calendar store cal_out for days today..today+days merged into the macro
    calendar at base, written to target"""
    mm = MacroMerge()
    doc, rwhy = json_io.read_json(base)
    if doc is None:
        return None, base + ": " + (rwhy or "cannot read")
    have, errs = macro_cal.load_macro_calendar(doc)
    if errs:
        return None, base + " refused: " + errs[0]
    ev = {(e.date, e.name): {"date": e.date, "time": e.time, "name": e.name, "major": e.major} for e in have}
    t0 = cal.parse_date(today)
    if t0 is None:
        return None, "bad day " + today
    store = ent.CalendarStore(cal_out)

    def upsert(date, name, tm):
        k = (date, name)
        if k not in ev:
            ev[k] = {"date": date, "time": tm, "name": name, "major": True}
            mm.added += 1
            mm.notes.append("added %s %s %s" % (date, tm, name))
        elif ev[k]["time"] != tm:
            mm.notes.append("moved %s %s %s -> %s" % (date, name, ev[k]["time"], tm))
            ev[k]["time"] = tm
            mm.moved += 1

    def drop(date, name, why):
        if ev.pop((date, name), None) is not None:
            mm.removed += 1
            mm.notes.append("removed %s %s (%s)" % (date, name, why))

    for i in range(days + 1):
        day = cal.iso(cal.civil_from_days(cal.days_from_civil(t0) + i))
        for e in store.load(day).values():
            names = macro_names(e)
            if not names:
                continue

            def text_of(k):
                x = e.get(k)
                return "" if x is None else str(x)
            status, tm, moved = text_of("status"), text_of("time_et"), text_of("moved_to")
            if moved:
                for n in names:
                    drop(day, n[0], "moved to " + moved)
                md, mt = moved[:10], (moved[11:16] if len(moved) >= 16 else "")
                if cal.parse_date(md) is not None and mt:
                    for n in names:
                        tt = _plus_min(mt, n[1])
                        if tt:
                            upsert(md, n[0], tt)
                continue
            if status in ("postponed", "cancelled"):
                for n in names:
                    drop(day, n[0], status)
                continue
            if not tm:
                continue
            for n in names:
                tt = _plus_min(tm, n[1])
                if tt:
                    upsert(day, n[0], tt)
    mm.changed = bool(mm.added or mm.moved or mm.removed)
    if not mm.changed and base == target:
        return mm, ""
    allv = sorted(ev.values(), key=lambda x: (x["date"], x["time"], x["name"]))
    lines = ['  {"date": %s, "time": %s, "name": %s, "major": %s}' % (
        json.dumps(x["date"], ensure_ascii=False), json.dumps(x["time"], ensure_ascii=False),
        json.dumps(x["name"], ensure_ascii=False), "true" if x["major"] else "false") for x in allv]
    text = '{\n "schema": "macro_calendar/1",\n "events": [\n' + ",\n".join(lines) + ("\n" if lines else "") + " ]\n}\n"
    _, errs = macro_cal.load_macro_calendar(json.loads(text))
    if errs:   # never write a file the trader would refuse
        return None, "the refreshed macro calendar would be refused: " + errs[0]
    ok, why = json_io.atomic_write(target, text)
    if not ok:
        return None, target + ": " + why
    return mm, ""


# ---------------------------------------------------------------- the command
def calendar_main(argv, out=None, err=None, repo_dir=REPO):
    out = out or sys.stdout
    err = err or sys.stderr
    try:
        a = parse_args(argv, out)
    except UsageError as e:
        err.write("usage: %s [fetch|set|show] ...\n%s: error: %s\n" % (PROG, PROG, e))
        return 64
    if a is None:
        return 0
    prod_root = json_io.data_root()
    if not prod_root:
        err.write("news calendar: $OSA_PUBLIC_DATA is not set (the twin never guesses its data root)\n")
        return 2
    root = read_output_root(prod_root)
    cal_out = a.out or root.root + "/db/news/calendar"
    if a.cmd != "show":   # writes: through the output root; never the reference project's data
        ref, home = os.environ.get("OSA_PUBLIC_OSA_DATA", ""), os.environ.get("HOME", "")
        if (ref and not output_allowed(prod_root, cal_out, ref)) or (home and not output_allowed(prod_root, cal_out, home + "/osa_data")):
            err.write("news calendar: refused: %s is the reference project's data and no root was handed over%s\n"
                      % (cal_out, " (" + root.error + ")" if root.error else ""))
            return 2
        if not json_io.write_allowed(cal_out):
            err.write("news calendar: refused: %s is outside the twin's data folder ($OSA_PUBLIC_DATA)\n" % cal_out)
            return 2
    store = ent.CalendarStore(cal_out)

    def warn(m):
        _log(err, m)
    now = datetime.datetime.now(UTC)
    if a.now_s:
        now = parse_now(a.now_s)
        if now is None:
            err.write("usage: %s [fetch|set|show] ...\n%s: error: argument --now: 'YYYY-MM-DDTHH:MM:SSZ' or epoch "
                      "seconds\n" % (PROG, PROG))
            return 64
    now_s = int(math.floor(now.timestamp()))

    if a.cmd == "show":
        es = list(store.load(a.pos[0]).values())
        es.sort(key=lambda e: (str(e["time"]) if e.get("time") else "z", str(e["name"])))
        for e in es:
            out.write(json.dumps(e, sort_keys=True) + "\n")
        return 0

    # one fetch / set at a time
    lock_path = prod_root + "/var/news_calendar.lock"
    lock = None
    if json_io.write_allowed(lock_path):
        os.makedirs(prod_root + "/var", exist_ok=True)
        lock = open(lock_path, "a")
        try:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            if a.cmd == "fetch":
                out.write("news calendar: another run holds var/news_calendar.lock; nothing to do\n")
                return 0
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)

    replay = bool(a.replay)
    live = None
    if a.cmd == "fetch" and a.live:   # the twin's own feed: every gate of python/osa/data/feeds, before anything is asked
        from osa.data.feeds import gates, transport
        live, why = gates.open_live(prod_root, True, [cal_out, prod_root + "/etc/macro_calendar.json"], log=lambda m: _log(err, m))
        if live is None:
            err.write("calendar fetch refused: %s\n" % why)
            if lock is not None:
                lock.close()
            return 2

    def sec(record, field):
        """a placeholder for a key (the value never passes here): present in a test run unless --no-keys, and in a
        live run when the developer gave that key"""
        if a.no_keys:
            return ""
        if replay or a.test_keys or (live is not None and live.keys.has(record, field)):
            return "{key:" + field + "}"
        return ""
    http = ReplayHttp(a.replay, a.request_log) if live is None else transport.LiveCalendarHttp(live, a.request_log)

    def pause():
        """the engine's one second between two calendar sources (a live run only)"""
        if live is not None:
            live.sleep(1)
    alerts = AlertLog(prod_root + "/var/alerts.jsonl")
    today = _et_date(now)

    def macro_refresh(days):
        if a.no_macro:
            return
        target = prod_root + "/etc/macro_calendar.json"
        base = macro_cal.macro_calendar_path(prod_root, repo_dir)
        mm, why = refresh_macro_calendar(cal_out, base, target, today.isoformat(), days)
        if mm is None:
            _log(err, "macro calendar not refreshed: " + why)
            alerts.raise_("news_calendar:macro", "warn", "news calendar: etc/macro_calendar.json not refreshed: " + why,
                          now_s)
            return
        for n in mm.notes:
            _log(err, "macro calendar: " + n)
        _log(err, "macro calendar: %d added, %d moved, %d removed (%s)" % (mm.added, mm.moved, mm.removed, target))

    try:
        if a.cmd == "set":
            action = ("moved" if a.has_moved else "postponed" if a.postponed else "cancelled" if a.cancelled else
                      "actual" if a.has_actual else "clear")
            to = a.moved_to + ["", ""]
            if a.has_moved and len(a.moved_to) > 2:
                err.write("usage: %s [fetch|set|show] ...\n%s: error: --moved-to DAY [HH:MM]\n" % (PROG, PROG))
                return 64
            try:
                req = ent.manual_request(a.pos[0], a.pos[1], action, now, to[0], to[1],
                                         a.actual if a.has_actual else None, a.kind, a.symbol, a.note)
            except ValueError as e:
                err.write("usage: %s [fetch|set|show] ...\n%s: error: %s\n" % (PROG, PROG, e))
                return 64
            ent.append_manual(cal_out, req)
            written = ent.update(store, [], now, bool(sec(src.FRED_KEY_RECORD, src.FRED_KEY_FIELD)), None,
                                 ent.load_manual(cal_out), warn)
            out.write(json.dumps({"set": req, "days_written": written}) + "\n")
            out.flush()
            macro_refresh(60)
            return 0

        # fetch: recorded answers, or the twin's own feed (every gate already open)
        if not replay and live is None:
            err.write("calendar fetch is disabled: give --replay DIR (recorded answers), or --live for the twin's own "
                      "feed (docs/own_data_feed.md)\n")
            return 2
        cfg, perrs = pc.load_providers_file(pc.providers_path(prod_root, repo_dir))
        if cfg is None:
            err.write("etc/providers.json refused:\n" + "".join("  " + e + "\n" for e in perrs))
            return 2
        chain = pc.ProviderChain(cfg.services["calendar"], prod_root)
        if not pc.read_feeds_owner(prod_root).osa():   # one poller per provider: nothing fetched while the reference owns them
            r = chain.run(now_s, lambda p: pc.Attempt(False, "not asked"))
            err.write("news calendar refused: %s (status %s)\n" % (pc.FEEDS_HELD, pc.level_name(r.level)))
            return 2
        fred_on = bool(sec(src.FRED_KEY_RECORD, src.FRED_KEY_FIELD))
        if not fred_on:
            _log(err, "no FRED key in the key store: no BLS release dates (CPI, PPI, jobs, JOLTS) and no actuals; "
                      "past macro releases stay 'unconfirmed'")
        wanted = [n for n in a.sources.split(",") if n]
        raws, failed, not_on_plan = [], [], []

        def fetch_one(name):
            try:
                got = src.fetch(http, name, sec, today, a.days, cal_out + "/inputs", warn)
                _log(err, "%s: %d entries" % (name, len(got)))
                raws.extend(got)
                return True
            except src.NotOnPlan as e:
                not_on_plan.append(name)
                _log(err, "%s (the official schedules stand alone)" % e)
                return True
            except (src.HttpError, ValueError) as e:
                failed.append(name)
                _log(err, "%s: %s" % (name, e))
                return False

        chain_ran = False
        cycle = None
        for i, name in enumerate(wanted):
            if src.chain_source(name):
                if chain_ran:
                    continue
                chain_ran = True

                def attempt(p, i=i):
                    if not src.chain_provider_readable(p.name):
                        return pc.Attempt(False, "no calendar reader for provider " + p.name)
                    why = ""
                    if not sec(src.EARNINGS_KEY_RECORD, src.EARNINGS_KEY_FIELD):
                        why = "no key %s in the key store" % src.EARNINGS_KEY_RECORD
                    ok = True
                    for j in range(i, len(wanted)):
                        if src.chain_source(wanted[j]):
                            before = len(failed)
                            got = fetch_one(wanted[j])
                            if not got and not why:
                                why = wanted[j] + ": " + ("failed" if len(failed) > before else "no answer")
                            ok = ok and got
                            if j + 1 < len(wanted):
                                pause()
                    return pc.Attempt(ok and not why, why)
                cycle = chain.run(now_s, attempt)
                continue
            known = name in src.calendar_sources()
            if not fetch_one(name) and known:   # the official schedules (supplements): alerted once a day
                alerts.raise_("news_calendar_source:" + name, "warn",
                              "news calendar: source %s failed (the others stand)" % name, now_s)
            if name != "bls_file":
                pause()
        lo = (today - datetime.timedelta(days=a.days)).isoformat()
        hi = (today + datetime.timedelta(days=a.days)).isoformat()
        kept = [r for r in raws if lo <= r["day"] <= hi]
        actuals = None
        if fred_on:
            def actuals(e):
                return src.fetch_fred_actual(http, sec, e["name"], e["day"])
        written = ent.update(store, kept, now, fred_on, actuals, ent.load_manual(cal_out), warn)
        out.write(json.dumps({"entries": len(kept), "days_written": written, "failed": failed,
                              "not_on_plan": not_on_plan, "fred": fred_on}) + "\n")
        out.flush()
        if chain_ran:
            _log(err, "provider chain calendar: " + pc.level_name(cycle.level) +
                 (" (" + cycle.provider + ")" if cycle.provider else ""))
        if kept or written:
            macro_refresh(a.days)
        return 1 if failed and not kept else 0
    except Exception as e:   # a write refused or failed, a bad answer
        _log(err, "ERROR %s" % e)
        return 1
    finally:
        if lock is not None:
            lock.close()


def main():
    return calendar_main(sys.argv[1:])


if __name__ == "__main__":
    sys.exit(main())
