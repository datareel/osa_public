# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""Bars through a chain of bar sources, and the engine's guard of a market fetch (live_allowed: --live, the job
enabled, osa_prod the feeds owner). The fetch is injected (a Fetcher's get(Request) -> Response): the RecordedFetcher answers
from a folder of saved answers (index.tsv: "<file>\\t<full url>"); the twin's own feed (python/osa/data/feeds, behind its four
gates) answers the same requests live."""
import math
import os
import re

from osa.core import json_io
from osa.data import provider_chain as pc
from osa.data.news.source import Fetcher, Response, full_url

from . import sources
from .bars import DAILY, MINUTE, api_symbol, et_day, iso_utc, parse_bars_page, to_bars
from osa.calendar import market as cal


def osa_owns_feeds(prod_data):
    """(owns, why)"""
    o = pc.read_feeds_owner(prod_data)
    if not o.osa():
        return False, pc.FEEDS_HELD + ("; " + o.error if o.error else "") + ": osa_prod fetches nothing"
    return True, ""


def job_enabled(jobs_json, job):
    j, _ = json_io.read_json(jobs_json)
    if not isinstance(j, dict) or not isinstance(j.get("jobs"), list):
        return False
    for x in j["jobs"]:
        if isinstance(x, dict) and x.get("name") == job:
            return x.get("enabled", False) is True
    return False


def live_allowed(prod_data, jobs_json, job, live):
    """(allowed, why)"""
    if not live:
        return False, "a market fetch needs --live (and the job " + job + " enabled, and osa_prod the feeds owner)"
    if not job_enabled(jobs_json, job):
        return False, ("the job " + job + " is not enabled in " + jobs_json +
                       " (every market job stays disabled until the owner's takeover)")
    return osa_owns_feeds(prod_data)


class RecordedFetcher(Fetcher):
    """Saved answers: <dir>/index.tsv lines "<file>\\t<full url>" (status 200); a request with no saved answer gets
    status 0 "no recorded answer". asked: every url asked, in order."""

    def __init__(self):
        self.answers = {}
        self.asked = []

    def load(self, d):
        """(ok, why)"""
        text = json_io.read_text(os.path.join(d, "index.tsv"))
        if text is None:
            return False, "no " + d + "/index.tsv"
        for line in text.split("\n"):
            if not line or line[0] == "#" or "\t" not in line:
                continue
            name, url = line.split("\t", 1)
            body = json_io.read_text(os.path.join(d, name))
            if body is None:
                return False, "cannot read " + d + "/" + name
            self.answers[url] = (200, body)
        return True, ""

    def get(self, r):
        url = full_url(r)
        self.asked.append(url)
        a = self.answers.get(url)
        if a is None:
            return Response(0, "", "no recorded answer")
        return Response(a[0], a[1], "" if a[0] == 200 else "HTTP %d" % a[0])


# ---- the free backup's pacing (every Yahoo request: a gap, a cap per cycle, a 429 stops the cycle)
class YahooGate(Fetcher):
    def __init__(self, inner, gap_sec=2.0, max_requests=60, sleep=None):
        self.inner, self.gap_sec, self.max_requests, self.sleep = inner, gap_sec, max_requests, sleep
        self.requests, self.stop, self.any, self.crumb = 0, "", False, ""

    def reset(self):
        self.requests = 0
        self.stop = ""

    def _send(self, r):
        if self.stop:
            return Response(0, "", self.stop)
        if self.requests >= self.max_requests:
            return Response(0, "", "Yahoo request cap (%d per cycle) reached" % self.max_requests)
        if self.any and self.sleep and self.gap_sec > 0:
            self.sleep(self.gap_sec)
        self.any = True
        self.requests += 1
        resp = self.inner.get(r)
        if resp.status == 429:
            self.stop = "Yahoo rate limit (HTTP 429): no more Yahoo requests this cycle"
        return resp

    def _session(self):
        if self.crumb:
            return ""
        self._send(sources.yahoo_cookie_request())
        c = self._send(sources.yahoo_crumb_request())
        body = (c.body or "").rstrip("\n\r ")
        if c.status != 200 or not body or len(body) > 64 or any(ch in body for ch in "<{ "):
            return "no Yahoo session crumb (" + ("HTTP %d" % c.status if c.status else c.error) + ")"
        self.crumb = body
        return ""

    def get(self, r):
        if not sources.is_yahoo(r):
            return self.inner.get(r)
        import copy
        q = copy.copy(r)
        q.params = list(r.params)
        for i, (k, v) in enumerate(q.params):
            if v != "{crumb}":
                continue
            why = self._session()
            if why:
                return Response(0, "", why)
            q.params[i] = (k, self.crumb)
        resp = self._send(q)
        if resp.status == 401:
            self.crumb = ""
        return resp


def yahoo_interval(tf):
    return {"1Min": "1m", "5Min": "5m", "15Min": "15m", "30Min": "30m", "1Hour": "60m", "1Day": "1d"}.get(tf, "")


def _num_at(arr, i):
    if not isinstance(arr, list) or i >= len(arr):
        return None
    v = arr[i]
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    v = float(v)
    return v if math.isfinite(v) else None


def _yahoo_error(doc, top):
    if not isinstance(doc, dict) or not isinstance(doc.get(top), dict):
        return "not a Yahoo " + top + " answer"
    e = doc[top].get("error")
    if e is not None:
        if isinstance(e, dict):
            d = e.get("description", e.get("code", "error"))
            return "Yahoo: " + (d if isinstance(d, str) else "error")
        return "Yahoo: " + json_io.dumps(e)
    return ""


def parse_chart(body, adjustment, daily):
    """A Yahoo chart answer -> (ok, records, why); records in the bar provider's form."""
    import json
    try:
        doc = json.loads(body)
    except ValueError:
        return False, [], "Yahoo chart: not JSON"
    why = _yahoo_error(doc, "chart")
    if why:
        return False, [], why
    res = doc["chart"].get("result")
    if not isinstance(res, list) or not res or not isinstance(res[0], dict):
        return False, [], "Yahoo chart: no result"
    r0 = res[0]
    if "timestamp" not in r0:
        return True, [], ""
    ts = r0["timestamp"]
    ind = r0.get("indicators", {})
    if not isinstance(ts, list) or not isinstance(ind, dict) or not isinstance(ind.get("quote"), list) or not ind["quote"]:
        return False, [], "Yahoo chart: no quote rows"
    q = ind["quote"][0] if isinstance(ind["quote"][0], dict) else {}
    adj = []
    if isinstance(ind.get("adjclose"), list) and ind["adjclose"] and isinstance(ind["adjclose"][0], dict):
        adj = ind["adjclose"][0].get("adjclose", [])
    O, H, L, C, V = (q.get(k, []) for k in ("open", "high", "low", "close", "volume"))
    out = []
    for i, t in enumerate(ts):
        o, h, l, c = _num_at(O, i), _num_at(H, i), _num_at(L, i), _num_at(C, i)
        if isinstance(t, bool) or not isinstance(t, (int, float)) or None in (o, h, l, c):
            continue
        v = _num_at(V, i) or 0.0
        a = _num_at(adj, i)
        if adjustment == "all" and c != 0 and a is not None:
            k = a / c
            o, h, l, c = o * k, h * k, l * k, a
        t = int(t)
        if daily:
            t = cal.from_et(cal.civil_from_days(et_day(t)), 0)
        out.append({"t": iso_utc(t), "o": o, "h": h, "l": l, "c": c,
                    "v": int(math.floor(abs(v) + 0.5)) * (1 if v >= 0 else -1)})
    return True, out, ""


# ---- bars
class BarsQuery:
    def __init__(self, symbols=None, timeframe="1Min", start=0, end=0, adjustment="all", frame=MINUTE, lo=240, hi=1200,
                 volume_int=True, chunk=100, now=0):
        self.symbols = list(symbols or [])
        self.timeframe, self.start, self.end, self.adjustment = timeframe, start, end, adjustment
        self.frame, self.lo, self.hi, self.volume_int, self.chunk, self.now = frame, lo, hi, volume_int, chunk, now


class BarsResult:
    def __init__(self):
        self.bars = {}            # caller symbol -> [RawBar]
        self.missing = []
        self.invalid = []
        self.requests = 0
        self.failed = 0
        self.error = ""
        self.by_source = {}
        self.failed_by_source = {}
        self.error_by_source = {}


_INVALID = re.compile(r'invalid symbol: ([^"\s,]+)')


def _fetch_chunk_yahoo(f, keys, q, raw, res):
    iv = yahoo_interval(q.timeframe)
    if not iv:
        return False, "yfinance: no Yahoo interval for " + q.timeframe
    end = q.end or q.now
    if not end:
        raise ValueError("a Yahoo chart request needs an end or now (the twin reads no clock here)")
    daily = q.timeframe == "1Day"
    prepost = not daily and (q.lo < 570 or q.hi > 960)
    ok, error = True, ""
    for k in keys:
        resp = f.get(sources.yahoo_chart_request(k.replace(".", "-"), iv, q.start, end, prepost))
        res.requests += 1
        if resp.status == 404:
            continue
        if resp.status != 200:
            ok = False
            error = "yfinance: " + ("HTTP %d" % resp.status if resp.status else resp.error)
            if resp.status in (0, 429):
                break
            continue
        good, recs, why = parse_chart(resp.body, q.adjustment, daily)
        if not good:
            ok = False
            error = "yfinance: " + why
            continue
        raw.setdefault(k, []).extend(recs)
    return ok, error


def _fetch_chunk(f, source, keys, q, raw, invalid, res):
    """-> (answered, error); keys may lose symbols the provider calls invalid"""
    if source == "yfinance":
        return _fetch_chunk_yahoo(f, keys, q, raw, res)
    error = ""
    for _ in range(6):
        if not keys:
            break
        got, token, ok, bad = {}, "", True, ""
        for _page in range(200):
            resp = f.get(sources.bars_request(source, keys, q.timeframe, q.start, q.end, q.adjustment, token))
            res.requests += 1
            if resp.status != 200:
                ok = False
                body = resp.body or ""
                error = source + ": " + ("HTTP %d %s" % (resp.status, body[:200]) if resp.status else resp.error)
                if resp.status == 400:
                    m = _INVALID.search(body)
                    bad = m.group(1) if m else ""
                break
            good, token, why = parse_bars_page(resp.body, got)
            if not good:
                ok = False
                error = source + ": " + why
                break
            if not token:
                break
        if ok:
            for k, v in got.items():
                raw.setdefault(k, []).extend(v)
            return True, ""
        if not bad or bad not in keys:
            return False, error
        invalid.add(bad)
        keys.remove(bad)
    return not keys, error


def fetch_bars(f, chain, q):
    out = BarsResult()
    names, keys = {}, []
    for s in q.symbols:
        a = api_symbol(s)
        if not a:
            out.missing.append(s)
            continue
        if a not in names:
            keys.append(a)
        names.setdefault(a, []).append(s)
    raw, invalid = {}, set()
    chunk = q.chunk or 100
    for i in range(0, len(keys), chunk):
        part = keys[i:i + chunk]
        answered = False
        for src in chain:
            ck = list(part)
            ok, err = _fetch_chunk(f, src, ck, q, raw, invalid, out)
            if ok:
                out.by_source[src] = out.by_source.get(src, 0) + 1
                answered = True
                break
            out.error = err
            out.failed_by_source[src] = out.failed_by_source.get(src, 0) + 1
            out.error_by_source[src] = err
        if not answered:
            out.failed += 1
    for b in sorted(invalid):
        out.invalid.extend(names.get(b, []))
    for k in keys:
        bars = to_bars(raw[k], q.frame, q.lo, q.hi, q.volume_int) if k in raw else []
        for s in names[k]:
            if not bars:
                out.missing.append(s)
            else:
                out.bars[s] = bars
    return out


class SourceTally:
    def __init__(self):
        self.answered, self.failed, self.error = {}, {}, {}

    def add(self, r):
        for k, v in r.by_source.items():
            self.answered[k] = self.answered.get(k, 0) + v
        for k, v in r.failed_by_source.items():
            self.failed[k] = self.failed.get(k, 0) + v
        self.error.update(r.error_by_source)

    def any(self):
        return bool(self.answered or self.failed)

    def attempts(self):
        out = {k: pc.Attempt(True, "") for k in self.answered}
        for k, n in self.failed.items():
            out[k] = pc.Attempt(False, "%d part(s) failed: %s" % (n, self.error.get(k, "no answer")))
        return out
