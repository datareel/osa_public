# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""transport: the twin's one live sender (standard library only) and the adapters that hand its answers to the
services' existing readers.

  Live              keys filled into a prepared request (endpoints.py), the pacing floor per host, the rest after an
                    HTTP 429, the log (never a key), one https GET
  LiveFetcher       the market and news fetcher (get(Request) -> Response), the drop-in for a recorded fetcher
  LiveCalendarHttp  the calendar's http.get(path, headers, params, key_record) -> body, HttpError on a failure
  LiveListsFetcher  the list builders' fetcher (lists Request -> lists Response)

Pacing and the rest after a 429, per provider (the one reconciliation of the two limit files):
  - a provider with an entry in etc/rate_limits.json (the data folder's copy, else the repo's; its domain label, e.g.
    the paid table export, the paid news API, company news) takes its slot from the shared rate limiter
    (osa.data.rate_limit, the engine's data/rate_limit.cpp): its spacing (rate_per_min), its block after a 429
    (Retry-After, else the body's "try again in N", else backoff_base_sec doubled up to backoff_cap_sec), shared through
    $OSA_PUBLIC_DATA/var/rate_limits/ by every twin process, and the 429'd request sent again after the block at most
    retries_after_block times. Those limits replace the endpoint's gap and the etc/providers.json rest for it.
  - every other host keeps the endpoint's floor (gap_sec) and the engine's chain backoff: the n-th 429 in a row rests
    it probe_sec * 2^(n-1), at most probe_cap_sec, of the host's service in etc/providers.json, or Retry-After when the
    host asks for longer (at most an hour). A resting host is not asked: its requests answer 429 at once.
Yahoo also keeps its own gap and cap per cycle (python/osa/data/market/fetch.py YahooGate) and the calendar its one
second between sources, as in the engine.

Tests never reach the network: install() puts a fake sender (send(url, headers, timeout) -> (status, body bytes,
headers)) and a fake clock and sleep in place of the real ones."""
import contextlib
import email.utils
import http.client
import http.cookiejar
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request

from osa.data import provider_chain as pc
from osa.data import rate_limit as rl
from osa.data.news.source import Response, full_url

from . import endpoints as ep

TIMEOUT_SEC = 30
MAX_BODY = 64 * 1024 * 1024
RETRY_AFTER_CAP_SEC = 3600


class TransportError(Exception):
    pass


class _NoForeignRedirect(urllib.request.HTTPRedirectHandler):
    """a redirect is followed only to https on a host of the feeds table; any other answers the 3xx itself"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        u = urllib.parse.urlsplit(newurl)
        if u.scheme != "https" or u.hostname not in ep.allowed_hosts() or u.port not in (None, 443):
            return None
        return urllib.request.HTTPRedirectHandler.redirect_request(self, req, fp, code, msg, headers, newurl)


class UrllibTransport:
    """https GET through urllib.request: the system's certificate check, a cookie jar for the run (the Yahoo session),
    no proxy guessing beyond the standard environment"""

    def __init__(self):
        self._opener = urllib.request.build_opener(
            urllib.request.HTTPSHandler(context=ssl.create_default_context()),
            urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()), _NoForeignRedirect())

    def send(self, url, headers, timeout):
        u = urllib.parse.urlsplit(url)
        if u.scheme != "https" or u.hostname not in ep.allowed_hosts():
            raise TransportError("not a host of the feeds table")
        req = urllib.request.Request(url, headers=dict(headers), method="GET")
        try:
            with self._opener.open(req, timeout=timeout) as r:
                return r.status, r.read(MAX_BODY), {k.lower(): v for k, v in r.headers.items()}
        except urllib.error.HTTPError as e:
            body = b""
            try:
                body = e.read(MAX_BODY)
            except (OSError, http.client.HTTPException):
                pass
            return e.code, body, {k.lower(): v for k, v in (e.headers or {}).items()}
        except (urllib.error.URLError, OSError, http.client.HTTPException, ValueError) as e:
            raise TransportError(getattr(e, "reason", None) and str(e.reason) or str(e) or type(e).__name__)


_installed = {"transport": None, "clock": None, "sleep": None}


@contextlib.contextmanager
def install(transport, clock=None, sleep=None):
    """tests: every Live made inside the block uses this sender (and clock and sleep) instead of the network"""
    old = dict(_installed)
    _installed.update(transport=transport, clock=clock, sleep=sleep)
    try:
        yield
    finally:
        _installed.update(old)


def _probe(prod_data, repo):
    """{service: (probe_sec, probe_cap_sec)} from etc/providers.json; {} when it cannot be read"""
    cfg, _ = pc.load_providers_file(pc.providers_path(prod_data, repo))
    if cfg is None:
        return {}
    return {k: (c.probe_sec, c.probe_cap_sec) for k, c in cfg.services.items()}


def _retry_after(v, now):
    if not v:
        return 0
    v = v.strip()
    if v.isdigit():
        return int(v)
    try:
        t = email.utils.parsedate_to_datetime(v)
        return max(0, int(t.timestamp() - now))
    except (TypeError, ValueError, IndexError, OverflowError):
        return 0


class _Rest:
    def __init__(self):
        self.until, self.in_row = 0.0, 0


class Live:
    def __init__(self, keys, prod_data, repo, log=None):
        self.keys = keys
        self.transport = _installed["transport"] or UrllibTransport()
        self.clock = _installed["clock"] or time.time
        self.sleep = _installed["sleep"] or time.sleep
        self.log = log
        self.probe = _probe(prod_data, repo)
        self.last = {}        # endpoint name -> the clock of its last request
        self.rest = {}        # endpoint name -> _Rest
        self.sent = 0
        # the shared rate limits (etc/rate_limits.json): a provider listed there is spaced and blocked by them
        self.limits = rl.load_live_limits(prod_data, repo, self._say) if prod_data else rl.RateLimits()
        self.state_dir = rl.rate_state_dir(prod_data) if prod_data else ""
        self.deadline = rl.job_deadline()
        if self.deadline > 0 and self.deadline <= self.clock():
            self.deadline = 0.0
        self.limiters = {}
        self.rate_limited = 0

    def _say(self, line):
        if self.log:
            self.log(self.keys.redact(line))

    def _fill(self, p):
        """(params, headers) with every {key:<field>} placeholder filled, or Refused naming the missing key"""
        def one(v):
            if isinstance(v, str) and v.startswith("{key:") and v.endswith("}"):
                field = v[5:-1]
                got = self.keys.get(p.key_record, field)
                off = self.keys.off_why(p.key_record) if hasattr(self.keys, "off_why") else ""
                if off:
                    raise ep.Refused("key %s not loaded: its feed is disabled in etc/feeds.json (%s)"
                                     % (p.key_record, off))
                if not got:
                    from .keys import env_name
                    raise ep.Refused("no key for %s field %s (set %s or the key file)"
                                     % (p.key_record or "(no record)", field, env_name(p.key_record, field)))
                return got
            return v
        return [(k, one(v)) for k, v in p.params], [(k, one(v)) for k, v in p.headers]

    def rest_sec(self, e, in_row):
        base, cap = self.probe.get(e.service, (60, 300))
        v = base
        for _ in range(1, max(1, in_row)):
            if v >= cap:
                break
            v *= 2
        return min(v, cap)

    def limit_of(self, e):
        """the etc/rate_limits.json entry of an endpoint's provider (its host's domain label), or None"""
        if not self.state_dir:
            return None
        return self.limits.find(rl.domain_label(e.host()))

    def send(self, p, timeout=0):
        """(status, body bytes, error): status 0 = no answer. timeout: this request's limit in seconds (0: 30 s)"""
        self.timeout = timeout if timeout and timeout > 0 else TIMEOUT_SEC
        e = p.endpoint
        try:
            params, headers = self._fill(p)
        except ep.Refused as x:
            return 0, b"", self.keys.redact(str(x))
        h = self.limit_of(e)
        if h is not None:
            return self._send_limited(p, e, h, params, headers)
        now = self.clock()
        r = self.rest.get(e.name)
        if r is not None and r.until > now:
            why = "%s resting after HTTP 429 for %d s more (no request sent)" % (e.name, int(r.until - now + 0.999))
            self._say("feeds: " + why)
            return 429, b"", why
        last = self.last.get(e.name)
        if last is not None and e.gap_sec > 0 and now - last < e.gap_sec:
            self.sleep(e.gap_sec - (now - last))
        url = ep.url_of(p, params)
        shown = ep.url_of(p)            # the placeholders, never the values
        self.last[e.name] = self.clock()
        self.sent += 1
        try:
            status, body, rh = self.transport.send(url, headers, getattr(self, "timeout", TIMEOUT_SEC))
        except TransportError as x:
            why = self.keys.redact("%s: no answer (%s)" % (e.name, x))
            self._say("feeds: GET " + shown + " -> " + why)
            return 0, b"", why
        except Exception as x:   # never let a key out through an unexpected error
            why = self.keys.redact("%s: no answer (%s)" % (e.name, type(x).__name__))
            self._say("feeds: GET " + shown + " -> " + why)
            return 0, b"", why
        self._say("feeds: GET %s -> %d (%d bytes)" % (shown, status, len(body or b"")))
        if status == 429:
            r = self.rest.setdefault(e.name, _Rest())
            r.in_row += 1
            wait = max(self.rest_sec(e, r.in_row), min(_retry_after((rh or {}).get("retry-after", ""), self.clock()),
                                                        RETRY_AFTER_CAP_SEC))
            r.until = self.clock() + wait
            self._say("feeds: %s answered 429: resting %d s" % (e.name, wait))
        elif e.name in self.rest:
            self.rest[e.name].in_row = 0
        return status, body or b"", "" if status == 200 else "HTTP %d" % status

    def _get(self, p, e, params, headers):
        """one GET: (status, body, headers, error); status 0 = no answer"""
        url = ep.url_of(p, params)
        shown = ep.url_of(p)
        self.sent += 1
        try:
            status, body, rh = self.transport.send(url, headers, getattr(self, "timeout", TIMEOUT_SEC))
        except TransportError as x:
            why = self.keys.redact("%s: no answer (%s)" % (e.name, x))
            self._say("feeds: GET " + shown + " -> " + why)
            return 0, b"", {}, why
        except Exception as x:   # never let a key out through an unexpected error
            why = self.keys.redact("%s: no answer (%s)" % (e.name, type(x).__name__))
            self._say("feeds: GET " + shown + " -> " + why)
            return 0, b"", {}, why
        self._say("feeds: GET %s -> %d (%d bytes)" % (shown, status, len(body or b"")))
        return status, body or b"", rh or {}, ""

    def _send_limited(self, p, e, h, params, headers):
        """the shared rate limiter's way (osa.data.rate_limit, the engine's RateGate): the slot first, a 429 blocks the
        provider for every caller, the request sent again after the block at most retries_after_block times"""
        lim = self.limiters.get(h.name)
        if lim is None:
            lim = self.limiters[h.name] = rl.HostLimiter(self.state_dir, h, self.clock, self.sleep)
        last = None
        tries = 0
        while True:
            ok, why, _ = lim.acquire(self.deadline)
            if not ok:
                self.rate_limited += 1
                self._say("feeds: " + why + " [" + e.name + "]")
                if last is not None:
                    return 429, last, why
                return 0, b"", why
            status, body, rh, err = self._get(p, e, params, headers)
            if status != 429:
                lim.record(status)
                return status, body, err if status == 0 else ("" if status == 200 else "HTTP %d" % status)
            ra = rl.parse_retry_after((rh or {}).get("retry-after", ""), self.clock())
            block = ra if ra >= 0 else rl.parse_body_block(_text(body, "ignore"))
            until = lim.record(429, block)
            self._say("feeds: rate limit: HTTP 429 from %s [%s]; every %s caller waits until %s" % (
                h.name, e.name, h.name, rl.when(until)))
            if tries >= h.retries_after_block:
                self.rate_limited += 1
                why = "rate limited: HTTP 429 from %s, blocked until %s" % (h.name, rl.when(until))
                if h.retries_after_block:
                    why += " after %d retries" % h.retries_after_block
                return 429, body, why
            last = body
            tries += 1


def _text(body, how):
    return body.decode("utf-8", how) if isinstance(body, bytes) else str(body)


class LiveFetcher:
    """the market and news fetcher: the same Request a recorded fetcher answers, read the same way (utf-8, bytes that
    are not kept as they are, as json_io.read_text reads a recorded body)"""

    def __init__(self, live):
        self.live = live
        self.asked = []
        self.paced = {}   # request label -> the clock of its last paced request

    def pace(self, r, rate_per_min):
        """a source's own per-label pacing (settings.rate_per_min): at most that many requests a minute to one label"""
        if rate_per_min <= 0:
            return
        gap = 60.0 / rate_per_min
        now = self.live.clock()
        last = self.paced.get(r.label)
        if last is not None and now - last < gap:
            self.live.sleep(gap - (now - last))
        self.paced[r.label] = self.live.clock()

    def get(self, r):
        try:
            p = ep.fetcher_request(r)
        except ep.Refused as x:
            return Response(0, "", self.live.keys.redact(str(x)))
        self.asked.append(full_url(r))
        status, body, err = self.live.send(p, getattr(r, "timeout_sec", 0))
        resp = Response(status, _text(body, "surrogateescape"), err)
        resp.rate_limited = err.startswith("rate limited")
        return resp


class LiveCalendarHttp:
    """the calendar's http adapter: a body on 200, else HttpError (the replay's ReplayHttp raises the same)"""

    def __init__(self, live, request_log=""):
        self.live, self.request_log = live, request_log

    def get(self, path, headers, params, key_record):
        from osa.core import json_io
        from osa.data.newscal import cli as calcli
        from osa.data.newscal import sources as src
        if self.request_log:
            if not json_io.write_allowed(self.request_log):
                raise src.HttpError("request log refused: " + self.request_log)
            with open(self.request_log, "a", encoding="utf-8") as fh:
                fh.write(calcli.answer_key(path, params) + "\n")
        try:
            p = ep.calendar(path, headers, params, key_record)
        except ep.Refused as x:
            raise src.HttpError(self.live.keys.redact(str(x)), 0)
        status, body, err = self.live.send(p)
        if status != 200:
            raise src.HttpError(("HTTP %d from %s" % (status, path)) if status else
                                "no answer from %s: %s" % (path, err), status)
        return _text(body, "ignore")


class LiveListsFetcher:
    def __init__(self, live):
        self.live = live
        self.asked = []

    def get(self, r):
        from osa.data.lists.sources import Response as LResponse
        self.asked.append(r)
        try:
            p = ep.lists(r)
        except ep.Refused as x:
            return LResponse(0, "", self.live.keys.redact(str(x)))
        status, body, err = self.live.send(p)
        return LResponse(status, _text(body, "surrogateescape"), err)
