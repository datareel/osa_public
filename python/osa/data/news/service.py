# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""service: the news data service: one poll of one source (answer -> parse -> store -> status), the staleness check
(per source and overall, alerts with a daily cap, $OSA_PUBLIC_DATA/news/status.json for NewsView and the CLI), and the
replay of recorded answers with a simulated clock. Nothing here loops or sleeps; every time is a parameter (now), so
a replay is exact.

The provider chain: the company news sources are one chain (etc/providers.json services.news: the paid sources);
the free company news sources and the market-wide sources with no paid alternative (halts, SEC, wires) are its
supplements. The news chain polls all ("poll": "all"): one poll asks every chain source that is not resting, each
paced by its provider's rate limit, and their items are merged in the store; a paid source that fails is a FAIL
naming it even while the others answer; none answering is the hard fail. A chain provider "answers" when its poll
got an answer, or when it is not due yet and its last poll was good. Before any answer is read the chain checks the
feeds owner flag."""
import os
import time

from osa.calendar import market as cal
from osa.core import json_io
from osa.data import provider_chain as pc
from osa.data.news.alert import raise_alert
from osa.data.news.item import et_day
from osa.data.news.source import (MARKET_WIDE, LabelBlock, Response, auth_status, backoff_sec, blocking_status,
                                   load_status, save_status)
from osa.data.news.sources import make_source
from osa.data.news.store import AddStats, Store


def load_watch(path):
    """The symbols the per-symbol and batch sources ask about, best first (a watch file: {"symbols": {SYM: {"tier":
    n, "sources": [...]}}}; tier, then name)"""
    j, _ = json_io.read_json(path)
    v = []
    if isinstance(j, dict) and isinstance(j.get("symbols"), dict):
        for k, val in j["symbols"].items():
            t = val.get("tier") if isinstance(val, dict) else None
            tier = int(t) if isinstance(t, (int, float)) and not isinstance(t, bool) else 9
            v.append((tier, k))
    return [k for _, k in sorted(v)]


class PollReport:
    def __init__(self, source=""):
        self.source = source
        self.ran = False
        self.skipped = ""
        self.requests = self.ok = self.failed = self.blocked = self.items = 0
        self.added = AddStats()
        self.error = ""
        self.cut = ""     # the poll stopped at its time budget (A247): "budget N s: asked K of M requests"
        self.secs = 0.0   # the poll's time, pacing waits included (A247)
        self.quota = False   # the provider said the plan's daily quota is used up (settings.quota_status): a WARN, the
                             # source rests to the next day; not a failed poll (the job exits 0)


def _roll_day(st, now):
    d = et_day(now)
    if st.day == d:
        return
    st.day = d
    st.polls_today = st.errors_today = st.items_today = st.new_today = st.requests_today = 0


def _next_day_start(s, now):
    """the start of the source's polling window (settings.day_from_min, US Eastern) on the day after now's"""
    d = cal.to_et(now).date
    return cal.from_et(cal.civil_from_days(cal.days_from_civil(d) + 1), s.day_from_min)


def _auth_rest(s, failures):
    """a 401 / 403: the rest. Flat auth_rest_sec, or (auth_rest_cap_sec > 0) doubled per refusal in a row up to the
    cap"""
    if s.auth_rest_cap_sec <= 0:
        return s.auth_rest_sec
    r = s.auth_rest_sec << min(max(failures, 1) - 1, 16)
    return min(r, max(s.auth_rest_cap_sec, s.auth_rest_sec))


def _one_response(src, st, req, resp, now, items, rep):
    rep.requests += 1
    if src.settings.max_requests_per_day > 0:
        st.requests_today += 1

    def label_failed(why):   # A274
        st.label_fails[req.label] = st.label_fails.get(req.label, 0) + 1
        st.label_error[req.label] = why
    st.last_http = resp.status
    if resp.status == 200:
        p = src.parse(req, resp.body, now)
        if not p.ok:
            rep.failed += 1
            rep.error = p.error
            label_failed(p.error)
            return
        rep.ok += 1
        st.blocked.pop(req.label, None)
        st.label_fails.pop(req.label, None)
        st.label_error.pop(req.label, None)
        items.extend(p.items)
        return
    rep.failed += 1
    if src.settings.quota_status > 0 and resp.status == src.settings.quota_status:   # the plan's day is used up
        rep.quota = True
        if src.settings.max_requests_per_day > 0:
            st.requests_today = max(st.requests_today, src.settings.max_requests_per_day)
        st.quota_day = et_day(now)
        rep.error = ("HTTP %d from %s: the plan's daily quota is used up, no request until %s"
                     % (resp.status, req.label, cal.et_iso(_next_day_start(src.settings, now))))
        return
    if blocking_status(resp.status):
        b = st.blocked.setdefault(req.label, LabelBlock())
        b.failures += 1
        b.http = resp.status
        wait = backoff_sec(b.failures, src.settings.backoff_base_sec, src.settings.backoff_cap_sec)
        auth = auth_status(resp.status) and src.settings.auth_rest_sec > 0
        if auth:   # the key refused: one try a rest, not every cycle (A247)
            wait = max(wait, _auth_rest(src.settings, b.failures))
        b.until = now + wait
        rep.error = "HTTP %d from %s: %s%d s" % (resp.status, req.label, "key refused, resting " if auth else "blocked ",
                                                 wait)
        if getattr(resp, "rate_limited", False):   # the shared rate limiter's block (osa.data.rate_limit)
            rep.error += " (" + resp.error + ")"
        label_failed(rep.error)
        return
    rep.error = ("HTTP %d from %s" % (resp.status, req.label)) if resp.status else (resp.error or "no answer")
    label_failed(rep.error)


def _finish(src, st, items, store, prod_data, now, all_blocked, unblock, rep):
    rep.items = len(items)
    rep.added = store.add(items, now)
    if not rep.added.ok:   # a store that cannot be written is a failed poll, never a success
        rep.ok = 0
        rep.error = "store: " + rep.added.error
    st.last_try = now
    st.polls_today += 1
    if rep.ok > 0:
        st.last_success = now
        st.failures_in_row = 0
        st.last_items = rep.items
        st.items_today += rep.items
        if rep.items > 0:
            st.last_items_at = now
        st.last_new = rep.added.new_items
        st.new_today += rep.added.new_items
        if rep.added.new_items > 0:
            st.last_new_at = now
        if rep.failed > 0:
            st.last_error = rep.error
            st.last_error_at = now
    elif rep.quota:   # the plan's quota: an answer (the key works), not a failure; told once (one WARN)
        st.errors_today += 1
        st.last_error = rep.error
        st.last_error_at = now
        raise_alert(prod_data, now, "news_quota_" + src.name(), "warning",
                    "news source %s: %s (%d asked today)" % (src.name(), rep.error, st.requests_today), 1)
    else:
        st.failures_in_row += 1
        st.errors_today += 1
        st.last_error = rep.error or "every request failed"
        st.last_error_at = now
    slow = src.settings.slow_poll_sec > 0 and cal.session_at(now) == cal.Session.Closed   # A477
    st.next_try = now + (src.settings.slow_poll_sec if slow else src.settings.poll_sec)
    if all_blocked and unblock > st.next_try:
        st.next_try = unblock
    if rep.quota:
        st.next_try = max(st.next_try, _next_day_start(src.settings, now))
    ok, why = save_status(prod_data, st)
    if not ok and not rep.error:
        rep.error = why


def _min_unblock(st, now, unblock):
    for b in st.blocked.values():
        if b.until > now:
            unblock = b.until if unblock == 0 else min(unblock, b.until)
    return unblock


def _clock(f):
    """the fetcher's seconds clock (A247; test fetchers answer a fake one); monotonic for one without it"""
    c = getattr(f, "clock_sec", None)
    return c() if callable(c) else time.monotonic()


def poll_source(src, f, store, prod_data, watch, now):
    """One poll of src at now (watch: the watch list for per-symbol and batch sources). Never runs before the
    status's next_try; a 401/403/429/5xx blocks its request label with an exponential backoff (a 401 / 403 for
    settings.auth_rest_sec when set, A247); no request starts after settings.poll_budget_sec (A247); a source with a
    daily budget (A477, max_requests_per_day) asks nothing more once it is spent."""
    rep = PollReport(src.name())
    st = load_status(prod_data, src.name())
    _roll_day(st, now)
    if st.next_try > now:
        rep.skipped = "not due until " + cal.et_iso(st.next_try)
        return rep
    frm, to = src.settings.day_from_min, src.settings.day_to_min
    if frm > 0 or to < 1440:   # outside the source's hours: the next try at the window's next start ("not due")
        et = cal.to_et(now)
        if et.minute < frm or et.minute >= to:
            st.next_try = cal.from_et(et.date, frm) if et.minute < frm else _next_day_start(src.settings, now)
            save_status(prod_data, st)
            rep.skipped = "not due until %s (polled %s-%s only)" % (cal.et_iso(st.next_try), cal.hhmm(frm), cal.hhmm(to))
            return rep
    budget = src.settings.max_requests_per_day   # A477: spent, nothing is asked until the next day
    if budget > 0 and st.requests_today >= budget:
        rep.skipped = "the day's %d requests are used" % budget
        return rep
    symbols = []
    rot_start = 0
    if src.kind() != MARKET_WIDE:
        if not watch:
            rep.skipped = "no symbols to ask about (empty watch list)"
            return rep
        n = min(len(watch), src.settings.max_symbols) if src.settings.max_symbols > 0 else len(watch)
        start = st.symbol_offset % len(watch) if src.settings.rotate_symbols else 0
        symbols = [watch[(start + k) % len(watch)] for k in range(n)]
        st.symbol_offset = (start + n) % len(watch)
        rot_start = start
    reqs = src.requests(symbols, now - src.settings.lookback_hours * 3600, now)
    items = []
    rep.ran = True
    unblock = 0
    started = _clock(f)
    done = asked_symbols = 0
    pb = src.settings.poll_budget_sec
    for req in reqs:
        lim = src.settings.request_timeout_sec
        if lim > 0 and (req.timeout_sec == 0 or req.timeout_sec > lim):
            req.timeout_sec = lim
        if budget > 0 and st.requests_today >= budget:
            rep.cut = "the day's %d requests are used" % budget
            break
        spent = _clock(f) - started
        if pb > 0 and spent >= pb:   # the planned stop (A247)
            rep.cut = "budget %d s: asked %d of %d requests" % (pb, done, len(reqs))
            break
        if src.settings.poll_deadline_sec > 0 and spent >= src.settings.poll_deadline_sec:   # a hang never holds a cycle
            cut = "poll deadline %d s reached after %d of %d requests" % (src.settings.poll_deadline_sec, done, len(reqs))
            if not rep.error or rep.ok == 0:
                rep.error = cut if not rep.error else cut + "; " + rep.error
            break
        # the budget fix (A290): a request never runs past the budget. Under 3 s left it is not sent (the planned
        # stop); otherwise its timeout is cut to the time left
        if pb > 0:
            left = pb - spent
            if left < 3:
                rep.cut = "budget %d s: asked %d of %d requests" % (pb, done, len(reqs))
                break
            cap = int(left)
            if req.timeout_sec == 0 or req.timeout_sec > cap:
                req.timeout_sec = cap
        done += 1
        asked_symbols += len(req.symbols)
        b = st.blocked.get(req.label)
        if b is not None and b.until > now:   # resting after a 401 / 403 / 429 / 5xx: no request
            rep.blocked += 1
            unblock = b.until if unblock == 0 else min(unblock, b.until)
            continue
        if src.settings.rate_per_min > 0:
            f.pace(req, src.settings.rate_per_min)
        resp = f.get(req)
        _one_response(src, st, req, resp, now, items, rep)
        if rep.quota:   # the day is used up: nothing more is asked
            break
        # A254: the next pages of a full answer (the old OSA's Alpaca read 2), inside the same budget
        page, pg = req, 1
        while pg < src.settings.pages and resp.status == 200:
            nxt = src.next_page(page, resp.body)
            if nxt is None:
                break
            if pb > 0:   # the same cut and cap for a next page
                left = pb - (_clock(f) - started)
                if left < 3:
                    break
                cap = int(left)
                if nxt.timeout_sec == 0 or nxt.timeout_sec > cap:
                    nxt.timeout_sec = cap
            if src.settings.rate_per_min > 0:
                f.pace(nxt, src.settings.rate_per_min)
            resp = f.get(nxt)
            _one_response(src, st, nxt, resp, now, items, rep)
            page = nxt
            pg += 1
    rep.secs = _clock(f) - started
    # a poll cut short (budget or deadline): the next poll starts at the first symbol not asked, so the whole watch
    # list is still walked, only over more polls (A247)
    if done < len(reqs) and src.kind() != MARKET_WIDE and src.settings.rotate_symbols and watch:
        st.symbol_offset = (rot_start + asked_symbols) % len(watch)
    all_blocked = rep.ok == 0
    unblock = _min_unblock(st, now, unblock)
    if rep.requests == 0 and rep.blocked > 0:   # nothing asked: every label rests
        rep.ran = False
        rep.skipped = "every request label is blocked until " + cal.et_iso(unblock)
        st.next_try = unblock
        save_status(prod_data, st)
        return rep
    _finish(src, st, items, store, prod_data, now, all_blocked, unblock, rep)
    return rep


def apply_response(src, req, resp, store, prod_data, now):
    """One recorded answer, applied as a poll of one request (the replay)"""
    rep = PollReport(src.name())
    rep.ran = True
    st = load_status(prod_data, src.name())
    _roll_day(st, now)
    items = []
    _one_response(src, st, req, resp, now, items, rep)
    unblock = _min_unblock(st, now, 0)
    _finish(src, st, items, store, prod_data, now, rep.ok == 0, unblock, rep)
    return rep


class StaleSettings:
    def __init__(self, overall_stale_min=30, daily_cap=3, status_max_age_min=15):
        self.overall_stale_min = overall_stale_min
        self.daily_cap = daily_cap
        self.status_max_age_min = status_max_age_min


class StaleReport:
    def __init__(self):
        self.market_hours = False
        self.stale = False
        self.reason = ""
        self.last_new_any = self.last_success_any = 0
        self.problems = {}
        self.alerts_written = 0


def _session_name(s):
    return {cal.Session.Pre: "pre-market", cal.Session.Regular: "market hours", cal.Session.Post: "after hours"}.get(
        s, "closed")


def check_staleness(prod_data, enabled, now, s=None):
    """The check of the enabled sources at now: writes news/status.json and raises the alerts. A275: the checks run
    04:00-20:00 on a trading day (pre, regular and post), not in the regular session only; A274: a feed of a source
    failing while another answers is told too; A248: the e-mail reader is watched from its status file."""
    from osa.data.news.source import SourceSettings
    s = s or StaleSettings()
    r = StaleReport()
    sess = cal.session_at(now)
    r.market_hours = sess == cal.Session.Regular
    active = sess != cal.Session.Closed
    sources = {}
    for name in enabled:
        src = make_source(name)
        if src is None and name != "email":
            continue
        sset = src.settings if src is not None else SourceSettings()   # the e-mail reader: the default limits
        st = load_status(prod_data, name)
        r.last_success_any = max(r.last_success_any, st.last_success)
        r.last_new_any = max(r.last_new_any, st.last_new_at)
        stale = active and now - st.last_success > sset.stale_min * 60
        failing = st.failures_in_row >= sset.alert_after_failures
        why = ""
        # A key refused (a 401 / 403 block on a feed, kept until a good answer) and the plan's quota used up today are
        # each told once a day by their own alert (news_key_refused_<source>, news_quota_<source>); the stale / failing
        # alerts that say the same thing again every check are not raised for them (the rows below still list them).
        # Only the source as a whole failing (alert_after_failures polls in a row): a refused feed while another feed
        # answers is told as a failing feed below (A274), not quieted
        refused_http = 0
        if st.failures_in_row >= sset.alert_after_failures:
            for b in st.blocked.values():
                if auth_status(b.http):
                    refused_http = b.http
        quota_today = bool(st.quota_day) and st.quota_day == et_day(now)
        if refused_http and active:
            f = ("the key is refused (HTTP %d) since %s: %d failed polls in a row; tried again after a longer rest each "
                 "time" % (refused_http, ("the last answer " + cal.et_iso(st.last_success)) if st.last_success
                           else "its first poll", st.failures_in_row))
            why = f
            if raise_alert(prod_data, now, "news_key_refused_" + name, "warning", "news source " + name + ": " + f, 1):
                r.alerts_written += 1
        if quota_today:
            why += ("; " if why else "") + "the plan's daily quota is used up: " + st.last_error
        if refused_http or quota_today:
            if why:
                r.problems[name] = why
            sources[name] = {"stale": stale, "failing": failing, "key_refused": refused_http != 0,
                             "quota_today": quota_today, "last_success": st.last_success,
                             "last_new_at": st.last_new_at, "failures_in_row": st.failures_in_row,
                             "last_error": st.last_error, "next_try": st.next_try, "feeds_failing": {}}
            continue
        if stale:
            why = ("no answer since " + cal.et_iso(st.last_success)) if st.last_success else "no answer yet"
            if raise_alert(prod_data, now, "news_stale_" + name, "warning",
                           "news source " + name + ": " + why + " (" + _session_name(sess) + ")", s.daily_cap):
                r.alerts_written += 1
        if failing and sess != cal.Session.Closed:
            f = "%d failed polls in a row: %s" % (st.failures_in_row, st.last_error)
            why += ("; " if why else "") + f
            if raise_alert(prod_data, now, "news_failing_" + name, "warning", "news source " + name + ": " + f, s.daily_cap):
                r.alerts_written += 1
        feeds = {}
        for label in sorted(st.label_fails):   # A274 (H15)
            n = st.label_fails[label]
            if n < sset.alert_after_failures:
                continue
            e = st.label_error.get(label, "")
            f = "%s: %d failed in a row: %s" % (label, n, e)
            feeds[label] = {"in_row": n, "error": e}
            if not active:
                continue   # told 04:00-20:00 on a trading day, as the source's own failures
            why += ("; " if why else "") + f
            if raise_alert(prod_data, now, "news_feed_failing_" + name + ":" + label, "warning",
                           "news source " + name + ", feed " + f, s.daily_cap):
                r.alerts_written += 1
        if why:
            r.problems[name] = why
        sources[name] = {"stale": stale, "failing": failing, "last_success": st.last_success,
                         "last_new_at": st.last_new_at, "failures_in_row": st.failures_in_row,
                         "last_error": st.last_error, "next_try": st.next_try, "feeds_failing": feeds}
    lim = s.overall_stale_min * 60
    if not enabled:
        r.stale = True
        r.reason = "no news source is enabled"
    elif r.last_success_any == 0 or now - r.last_success_any > lim:
        r.stale = True
        r.reason = "no news source answered in %d min" % s.overall_stale_min
    elif active and now - r.last_new_any > (lim if r.market_hours else 3 * lim):   # A275: sparser outside the session
        r.stale = True
        m = s.overall_stale_min if r.market_hours else 3 * s.overall_stale_min
        r.reason = "no new item from any source in %d min (%s)" % (m, _session_name(sess))
    if r.stale and active and raise_alert(prod_data, now, "news_stale_all", "error", "news is stale: " + r.reason,
                                                  s.daily_cap):
        r.alerts_written += 1
    out = {"time": now, "time_et": cal.et_iso(now), "market_hours": r.market_hours, "stale": r.stale,
           "reason": r.reason, "last_new_any": r.last_new_any, "last_success_any": r.last_success_any,
           "sources": sources}
    json_io.atomic_write(prod_data + "/news/status.json", json_io.dump1(out) + "\n")
    return r


class Recorded:
    def __init__(self):
        self.t = 0
        self.source = self.label = ""
        self.symbols = []
        self.status = 200
        self.body = self.error = ""


def load_recorded(d):
    """(records, why): a recorded folder (index.jsonl: {"t", "source", "label", "symbols", "status", "body": file,
    "error"}), sorted by time. records None when it cannot be read."""
    lines, bad = json_io.read_jsonl(d + "/index.jsonl")
    if not lines:
        return None, "no records in " + d + "/index.jsonl"
    out = []
    for j in lines:
        if not isinstance(j, dict):
            continue
        r = Recorded()
        t = j.get("t", 0)
        r.t = int(t) if isinstance(t, (int, float)) and not isinstance(t, bool) else 0
        r.source = j.get("source", "") if isinstance(j.get("source"), str) else ""
        r.label = j.get("label", "") if isinstance(j.get("label"), str) else ""
        if isinstance(j.get("symbols"), list):
            r.symbols = [s for s in j["symbols"] if isinstance(s, str)]
        st = j.get("status", 200)
        r.status = int(st) if isinstance(st, (int, float)) and not isinstance(st, bool) else 200
        r.error = j.get("error", "") if isinstance(j.get("error"), str) else ""
        body = j.get("body", "") if isinstance(j.get("body"), str) else ""
        if body:
            text = json_io.read_text(d + "/" + body)
            if text is None:
                return None, "cannot read " + d + "/" + body
            r.body = text
        out.append(r)
    out.sort(key=lambda r: r.t)
    return out, ("%d bad index lines skipped" % bad if bad else "")


class ReplaySummary:
    def __init__(self):
        self.responses = self.new_items = self.merged = self.duplicates = self.failures = self.alerts = 0
        self.new_by_source = {}


def replay(rec, prod_data, enabled, check_every_sec=300):
    """The replay of recorded answers into prod_data, with the staleness check every check_every_sec of simulated time
    over the enabled sources"""
    s = ReplaySummary()
    store = Store(prod_data, 3650)   # a replay keeps every recorded day
    srcs = {}
    next_check = 0
    for r in rec:
        if check_every_sec > 0:
            if next_check == 0:
                next_check = (r.t // check_every_sec + 1) * check_every_sec
            while next_check <= r.t:
                s.alerts += check_staleness(prod_data, enabled, next_check).alerts_written
                next_check += check_every_sec
        if r.source not in srcs:
            src = make_source(r.source)
            if src is not None:
                src.set_data_root(prod_data)
            srcs[r.source] = src
        src = srcs[r.source]
        if src is None:
            s.failures += 1
            continue
        since = r.t - src.settings.lookback_hours * 3600
        reqs = src.requests(r.symbols or ["SPY"], since, r.t)
        from osa.data.news.source import Request
        req = reqs[0] if reqs else Request()
        for q in reqs:
            if r.label and q.label == r.label:
                req = q
        if r.label:
            req.label = r.label
        req.symbols = list(r.symbols)
        req.since = since
        p = apply_response(src, req, Response(r.status, r.body, r.error), store, prod_data, r.t)
        s.responses += 1
        s.new_items += p.added.new_items
        s.merged += p.added.merged
        s.duplicates += p.added.duplicates + p.added.sid_duplicates
        if p.ok == 0:
            s.failures += 1
        s.new_by_source[r.source] = s.new_by_source.get(r.source, 0) + p.added.new_items
    if check_every_sec > 0 and rec:
        s.alerts += check_staleness(prod_data, enabled, rec[-1].t).alerts_written
    return s


def _jobs(jobs_json):
    j, _ = json_io.read_json(jobs_json)
    if not isinstance(j, dict) or not isinstance(j.get("jobs"), list):
        return []
    return [x for x in j["jobs"] if isinstance(x, dict)]


def enabled_sources(jobs_json):
    """The jobs file's enabled sources (news_source_<name> with "enabled": true)"""
    return [job["name"][12:] for job in _jobs(jobs_json)
            if str(job.get("name", "")).startswith("news_source_") and job.get("enabled", False) is True]


def job_enabled(jobs_json, name):
    for job in _jobs(jobs_json):
        if job.get("name", "") == name:
            return job.get("enabled", False) is True
    return False


class ChainPoll:
    def __init__(self):
        self.cycle = None
        self.polls = []


def _attempt_source(src, f, store, prod_data, watch, now, polls):
    r = poll_source(src, f, store, prod_data, watch, now)
    polls.append(r)
    if r.ran:
        ok = r.ok > 0 or r.quota   # the quota answer is an answer (the key works); news_quota_<source> told it
        return pc.Attempt(ok, "" if ok else (r.error or "every request failed"))
    st = load_status(prod_data, src.name())
    ok = st.last_success > 0 and st.failures_in_row == 0 and r.skipped.startswith("not due")
    err = ""
    if not ok:
        err = st.last_error if not r.skipped else r.skipped + ("" if not st.last_error else " (" + st.last_error + ")")
    return pc.Attempt(ok, err)


def _rest_on_stream(prod_data, now, polls):
    """A484: the live stream carries every story of the alpaca source: nothing is asked, and the source's status says
    it answered. The first poll without the stream is due at once."""
    from osa.data.news.stream import stream_covers
    covers, last_item = stream_covers(prod_data, now)
    if not covers:
        return False
    st = load_status(prod_data, "alpaca")
    _roll_day(st, now)
    st.last_success = now
    st.last_items_at = max(st.last_items_at, last_item)
    st.last_new_at = max(st.last_new_at, last_item)
    st.failures_in_row = 0
    st.label_fails.clear()
    st.label_error.clear()
    st.next_try = now
    r = PollReport("alpaca")
    r.skipped = "the live stream carries it"
    ok, why = save_status(prod_data, st)
    if not ok:
        r.error = why
    polls.append(r)
    return True


def poll_chain(chain, f, store, prod_data, watch, now):
    """One chain poll: the first provider that is not resting, then the next while none answers. A chain
    provider's block is capped at the chain's probe_cap_sec."""
    out = ChainPoll()
    cap = chain.config().probe_cap_sec

    def fetch(p):
        src = make_source(p.name)
        if src is None:
            return pc.Attempt(False, "no news source named " + p.name)
        src.set_data_root(prod_data)
        src.settings.backoff_cap_sec = min(src.settings.backoff_cap_sec, cap)
        if p.name == "alpaca" and _rest_on_stream(prod_data, now, out.polls):
            return pc.Attempt(True, "")
        return _attempt_source(src, f, store, prod_data, watch, now, out.polls)
    out.cycle = chain.run(now, fetch)
    return out


def poll_supplement(src, f, store, prod_data, watch, now):
    """One poll of a supplement as a chain of its own, the service "news_<source>": the same feeds owner guard, and a
    source that fails is shown, counted FAIL and alerted once (on the change, then once a day), not per poll."""
    probe = max(10, src.settings.backoff_base_sec)
    c = pc.ChainConfig("news_" + src.name(), [pc.ProviderSpec(src.name(), src.title(), False, "")], probe,
                       max(probe, src.settings.backoff_cap_sec), "news supplement " + src.name())
    # a free supplement not answering is a WARN, not a phone FAIL, as in the old OSA; the halts feed stays a FAIL (A114)
    c.down_level = "error" if src.name() == "nasdaq_halts" else "warn"
    chain = pc.ProviderChain(c, prod_data)
    out = ChainPoll()
    out.cycle = chain.run(now, lambda p: _attempt_source(src, f, store, prod_data, watch, now, out.polls))
    return out


def poll_supplement_repeat(src, f, store, prod_data, watch, budget_sec, clock, sleep_for):
    """A supplement whose poll_sec is under a minute (nasdaq_halts 20 s, sec and wires 30 s, A113) is polled again
    within one run of its every-minute job: after each poll the run sleeps until the source's next_try and polls again
    while that is within budget_sec of the run's start (0: one poll). polls: every poll's report; cycle: the last's."""
    start = clock()
    out = poll_supplement(src, f, store, prod_data, watch, start)
    while budget_sec > 0:
        nxt = load_status(prod_data, src.name()).next_try
        now = clock()
        if nxt <= now:
            nxt = now + 1   # never a tight loop
        if nxt - start > budget_sec:
            break
        sleep_for(int(nxt - now))
        more = poll_supplement(src, f, store, prod_data, watch, clock())
        out.cycle = more.cycle
        out.polls += more.polls
    return out


def repeat_budget_sec(src):
    """the run budget of poll_supplement_repeat: 40 s when poll_sec < 60, else 0"""
    return 40 if src.settings.poll_sec < 60 else 0


def record_email_status(prod_data, ok, error, items, new_items, now, poll_sec=120):
    """the e-mail reader's news/status/email.json after one poll (A248): written like the HTTP sources' own, so the
    status, the staleness check and the GUI show the reader. ok: the mailbox was read and the items stored."""
    st = load_status(prod_data, "email")
    _roll_day(st, now)
    st.last_try = now
    st.polls_today += 1
    st.last_http = 0
    if ok:
        st.last_success = now
        st.failures_in_row = 0
        st.last_items = items
        st.items_today += items
        if items > 0:
            st.last_items_at = now
        st.last_new = new_items
        st.new_today += new_items
        if new_items > 0:
            st.last_new_at = now
        if error:   # a partial failure (one mailbox), the rest read
            st.last_error = error
            st.last_error_at = now
    else:
        st.failures_in_row += 1
        st.errors_today += 1
        st.last_error = error or "the mailbox was not read"
        st.last_error_at = now
    st.next_try = now + poll_sec
    save_status(prod_data, st)


def watched_sources(jobs_json, news, prod_data):
    """The sources the staleness check watches: the enabled supplements, and when the news_chain job is enabled every
    enabled paid chain source (poll "all"; a free backup only while the chain is on it), or only the chain's current
    provider (poll "first": a backup that is not polled while the primary answers is not stale). A source disabled
    in etc/feeds.json is not watched (not stale)."""
    from osa.data import feeds_registry
    reg = feeds_registry.feeds_now(prod_data)
    on = enabled_sources(jobs_json)
    out = []
    if "email" in on and reg.is_on("news", "email"):   # the e-mail reader (job news_source_email, A248)
        out.append("email")
    out += [s for s in news.supplements if s in on and reg.is_on("news", s)]
    if not job_enabled(jobs_json, "news_chain"):
        return out
    st, _ = json_io.read_json(pc.service_status_path(prod_data, "news"))
    cur = st.get("provider", "") if isinstance(st, dict) else ""
    if news.poll_all():
        out += [p.name for p in news.chain if p.paid and reg.is_on("news", p.name)]
        c = news.find(cur) if cur else None
        if c is not None and not c.paid and reg.is_on("news", cur):
            out.append(cur)
        return out
    if not cur:
        cur = next((p.name for p in news.chain if reg.is_on("news", p.name)), "")
    if cur:
        out.append(cur)
    return out


def osa_owns_feeds(prod_data):
    """(True, why) when etc/feeds_owner.json names osa_prod; else (False, why): missing, bad or old_osa makes no
    provider call. In this twin there is no provider call either way: the sources read recorded files."""
    f = pc.read_feeds_owner(prod_data)
    path = prod_data + "/etc/feeds_owner.json"
    if not f.osa():
        return False, (pc.FEEDS_HELD + " (" + path + ("" if f.from_file else " missing or not taken") +
                       ("; " + f.error if f.error else "") + "): osa_prod makes no provider call")
    return True, "osa_prod owns the feeds (" + path + ")"