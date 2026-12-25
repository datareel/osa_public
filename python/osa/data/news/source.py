# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""source: a news source (sources.py), the answer it reads behind an interface, and each source's status file with
its backoff.

A source only builds its requests and parses an answer body into items; it never fetches. In this twin the answers
come from files only: DisabledFetcher (the default: every request answers "fetch disabled"), RecordedFetcher
(backcheck.py: recorded bodies of a replay folder) or a test's scripted fetcher. There is no live fetcher.

Status: $OSA_PUBLIC_DATA/news/status/<source>.json (atomic write): the last try and success, the items and new items,
failures in a row, the last error and HTTP status, the next try, and per request label a block after HTTP
401/403/429/5xx. The block is exponential: base * 2^(failures - 1), at most cap; any other failure waits the poll
interval. A poll never runs before next_try, so there is no tight retry."""
import time

from osa.core import json_io

MARKET_WIDE, PER_SYMBOL, BATCH = "market_wide", "per_symbol", "batch"


def kind_name(k):
    return k


class Request:
    def __init__(self, source="", label="", url="", params=None, headers=None, key_record="", symbols=None, since=0):
        self.source = source
        self.label = label           # what a block applies to: the source, or one feed of it
        self.url = url               # the request's name in a recorded folder (this twin has no network)
        self.params = list(params or [])
        self.headers = list(headers or [])
        self.key_record = key_record
        self.symbols = list(symbols or [])
        self.since = since
        self.timeout_sec = 0         # the longest this request may take (0: the fetcher's default)
        self.connect_timeout_sec = 0  # the longest the connect may take (0: the same as timeout_sec)


class Response:
    def __init__(self, status=0, body="", error=""):
        self.status = status         # HTTP status; 0 = no answer
        self.body = body
        self.error = error
        self.retry_after = ""        # the answer's Retry-After header ("" none)
        self.rate_limited = False    # the shared rate limiter held the request back or gave up after a 429


class Fetcher:
    def get(self, req):
        raise NotImplementedError

    def pace(self, req, rate_per_min):
        """before each request of a source with settings.rate_per_min > 0: a live fetcher waits so one label gets at
        most that many requests a minute; recorded and scripted fetchers do not wait"""

    def clock_sec(self):
        """the seconds clock a poll's budget and deadline are measured on (A247): monotonic, the waits of pace()
        included; test fetchers answer a fake clock"""
        return time.monotonic()


class DisabledFetcher(Fetcher):
    """The fetcher of every run: nothing leaves the machine"""

    def get(self, req):
        return Response(0, "", "fetch disabled (news sources are off until the takeover)")


class ParseResult:
    def __init__(self, ok=True, error="", items=None):
        self.ok = ok
        self.error = error
        self.items = list(items or [])


class SourceSettings:
    def __init__(self, **kw):
        self.poll_sec = 60
        self.slow_poll_sec = 0        # A477: the poll interval while the market is closed (0: poll_sec)
        self.max_requests_per_day = 0  # A477: the most requests in a US Eastern day (0: no budget)
        self.max_symbols = 0          # per-symbol / batch: the most symbols one poll asks about (0: all)
        self.batch_size = 1
        self.lookback_hours = 72
        self.backoff_base_sec = 60
        self.backoff_cap_sec = 3600
        self.stale_min = 30           # 04:00-20:00 on a trading day (A275): no success for this long is an alert
        self.alert_after_failures = 3
        self.rate_per_min = 0         # the most requests a minute to one label (0: no pacing; Fetcher.pace)
        self.request_timeout_sec = 0  # each request's hard timeout (0: the fetcher's default)
        self.poll_deadline_sec = 0    # the whole poll's deadline, wall clock: no request starts after it (0: none)
        self.poll_budget_sec = 0      # A247: the poll's time budget: no request starts after it, the rest of the watch
                                      # list is asked by the next polls (a planned stop, not an error; 0: none)
        self.auth_rest_sec = 0        # A247: after a 401 / 403 the label rests this long (0: the backoff)
        self.auth_rest_cap_sec = 0    # > 0: each 401 / 403 in a row doubles the rest (auth_rest_sec, 2x, 4x ...), at most
                                      # this long, so a key refused for days is tried a few times a day (0: flat)
        self.quota_status = 0         # > 0: the HTTP status that means "the plan's daily quota is used up" (Marketaux:
                                      # 402). It spends the day's budget: no request until the next US Eastern day
                                      # (day_from_min), one WARN (news_quota_<source>), not counted as a failed poll
        self.day_from_min = 0         # the US Eastern minutes of the day the source is polled in, [from, to): outside
        self.day_to_min = 1440        # them nothing is asked and the next try is the window's next start
        self.rotate_symbols = True    # per-symbol / batch: walk the watch list across polls (False: always its top)
        self.pages = 1                # A254: the most pages one request may read (a source with next_page)
        for k, v in kw.items():
            setattr(self, k, v)


class NewsSource:
    NAME = ""
    TITLE = ""
    KIND = MARKET_WIDE

    def __init__(self):
        self.settings = SourceSettings()

    def name(self):
        return self.NAME

    def title(self):
        return self.TITLE

    def kind(self):
        return self.KIND

    def requests(self, symbols, since, now):
        raise NotImplementedError

    def parse(self, req, body, now):
        raise NotImplementedError

    def set_data_root(self, root):
        pass

    def next_page(self, req, body):
        """A254: the request for the page after this answer, or None"""
        return None


# ---- status ----
class LabelBlock:
    def __init__(self, until=0, failures=0, http=0):
        self.until, self.failures, self.http = until, failures, http


class SourceStatus:
    def __init__(self, source=""):
        self.source = source
        self.day = ""
        self.last_try = self.last_success = self.last_error_at = self.last_items_at = self.last_new_at = 0
        self.next_try = 0
        self.last_items = self.last_new = self.last_http = self.failures_in_row = self.symbol_offset = 0
        self.polls_today = self.errors_today = self.items_today = self.new_today = self.requests_today = 0
        self.last_error = ""
        self.quota_day = ""   # the US Eastern day the plan's daily quota answer (settings.quota_status) came; "" none
        self.blocked = {}
        # A274: the failures in a row of each request label (a feed of the source), cleared by its next good answer,
        # and its last error: one good feed no longer hides another's failures
        self.label_fails = {}
        self.label_error = {}


def status_json(s):
    out = {"source": s.source, "day": s.day, "last_try": s.last_try, "last_success": s.last_success,
            "last_items": s.last_items, "last_items_at": s.last_items_at, "last_new": s.last_new,
            "last_new_at": s.last_new_at, "failures_in_row": s.failures_in_row, "last_error": s.last_error,
            "last_error_at": s.last_error_at, "last_http": s.last_http, "next_try": s.next_try,
            "polls_today": s.polls_today, "errors_today": s.errors_today, "items_today": s.items_today,
            "new_today": s.new_today, "symbol_offset": s.symbol_offset,
            "blocked": {k: {"until": b.until, "failures": b.failures, "http": b.http} for k, b in s.blocked.items()}}
    if s.requests_today > 0:   # A477: a source with a daily budget
        out["requests_today"] = s.requests_today
    if s.quota_day:
        out["quota_day"] = s.quota_day
    if s.label_fails:   # A274: only when a feed is failing
        out["label_fails"] = {k: {"in_row": n, "error": s.label_error.get(k, "")} for k, n in s.label_fails.items()}
    return out


def _num(j, k):
    v = j.get(k)
    return int(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else 0


def status_from_json(j):
    s = SourceStatus()
    if not isinstance(j, dict):
        return s
    txt = lambda k: j[k] if isinstance(j.get(k), str) else ""
    s.source = txt("source")
    s.day = txt("day")
    for k in ("last_try", "last_success", "last_items", "last_items_at", "last_new", "last_new_at", "failures_in_row",
              "last_error_at", "last_http", "next_try", "polls_today", "errors_today", "items_today", "new_today",
              "symbol_offset", "requests_today"):
        setattr(s, k, _num(j, k))
    s.last_error = txt("last_error")
    s.quota_day = txt("quota_day")
    b = j.get("blocked")
    if isinstance(b, dict):
        for k, v in b.items():
            v = v if isinstance(v, dict) else {}
            s.blocked[k] = LabelBlock(_num(v, "until"), _num(v, "failures"), _num(v, "http"))
    lf = j.get("label_fails")
    if isinstance(lf, dict):
        for k, v in lf.items():
            if isinstance(v, dict) and _num(v, "in_row") > 0:
                s.label_fails[k] = _num(v, "in_row")
                s.label_error[k] = v["error"] if isinstance(v.get("error"), str) else ""
    return s


def status_path(prod_data, source):
    return prod_data + "/news/status/" + source + ".json"


def load_status(prod_data, source):
    j, _ = json_io.read_json(status_path(prod_data, source))
    s = status_from_json(j) if j is not None else SourceStatus()
    s.source = source
    return s


def save_status(prod_data, s):
    """(ok, why)"""
    return json_io.atomic_write(status_path(prod_data, s.source), json_io.dump1(status_json(s)) + "\n")


def backoff_sec(failures, base, cap):
    """the block after the n-th failure in a row (n >= 1): base * 2^(n-1), at most cap"""
    failures = max(failures, 1)
    v = base
    i = 1
    while i < failures and v < cap:
        v *= 2
        i += 1
    return min(v, cap)


def auth_status(http):
    """401 / 403: the key refused (A247)"""
    return http in (401, 403)


def blocking_status(http):
    """HTTP statuses that block a label: 401, 403, 429, 5xx"""
    return http in (401, 403, 429) or 500 <= http <= 599


def url_encode(s):
    """application/x-www-form-urlencoded, as Python's urlencode"""
    o = []
    for c in s.encode("utf-8", "surrogateescape"):
        ch = chr(c)
        if ch.isascii() and (ch.isalnum() or ch in "-_.~"):
            o.append(ch)
        elif ch == " ":
            o.append("+")
        else:
            o.append("%%%02X" % c)
    return "".join(o)


def full_url(r):
    """url?k=v&... (the {key:...} placeholders left as they are)"""
    u = r.url
    for i, (k, v) in enumerate(r.params):
        u += ("&" if i else "?") + url_encode(k) + "=" + (v if v.startswith("{key:") else url_encode(v))
    return u
