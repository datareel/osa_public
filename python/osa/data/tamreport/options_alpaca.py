# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The TAM report's Alpaca option chains (tam_options_alpaca.cpp/.h; A231, provider alpaca_contracts of the options
chain). Two read-only lists:
  contracts   the trading API's option contract list of an underlying (status active, expirations within option_days,
              limit 10000 a page, page_token): the OCC symbol, type, strike, expiration and the open interest
              (open_interest, open_interest_date: the previous session's count). The live trading API first; on
              401 / 403 (a paper key) the paper one.
  snapshots   the option snapshots of the chosen expirations (the paid options feed, else the indicative one on
              401 / 403; limit 1000 a page): the latest quote (bid, ask), the latest trade (last price, time), the daily
              bars (volume, change) and the implied volatility
merged by OCC symbol into yfinance's option_chain frames (inputs.yahoo_contracts), so the report writes
all_stocks/<T>/<T>_options_<stamp>.csv with the openInterest column. A snapshot list that cannot be read leaves the
quotes, volume and implied volatility blank: the open interest is still written (and logged as a WARNING).
A234: where a snapshot has no implied volatility, OSA computes it (analysis.implied_vol).

Limits (etc/market.json "tam_options", market/config.py TamOptionsConfig): every request waits its slot
(rate_per_min, contracts and snapshots together), carries connect / total timeouts, and is never started past the
job's deadline. A 429 waits Retry-After (else backoff_base_sec doubled per retry, at most backoff_cap_sec) and is sent
again at most max_retries times; a transport error or a 5xx likewise. A provider failure (still failing after the
retries, 401 / 403 on both APIs, an answer that is not the list, the deadline) stops Alpaca for the rest of the run.
400 / 404 / 422 for one underlying is that ticker not served (no failure). The twin fetches nothing: the requests
(market/sources.py) are names of saved answers, and the fetcher given answers them."""
import copy
import json
import math
import re
import time

from osa.calendar import market as cal
from osa.data import rate_limit as rl
from osa.data.market import sources as msrc
from osa.data.news.source import Response

from .analysis import day_num, implied_vol, option_years

NAN = float("nan")
_STOD = re.compile(r"[ \t\n\v\f\r]*[+-]?(?:(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?|inf(?:inity)?|nan)", re.I | re.A)


def _stod(s):
    """std::stod: the longest number at the start (white space first); NaN when none or out of range"""
    m = _STOD.match(s)
    if not m:
        return NAN
    t = m.group(0).strip(" \t\n\v\f\r")
    try:
        x = float(t)
    except ValueError:
        return NAN
    if math.isinf(x) and "inf" not in t.lower():
        return NAN   # ERANGE: stod throws
    if x == 0 and re.search(r"[1-9]", t.split("e")[0].split("E")[0]):
        return NAN   # underflow: stod throws
    return x


def jnum(o, k):
    if not isinstance(o, dict) or k not in o:
        return NAN
    v = o[k]
    if isinstance(v, bool):
        return NAN
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, str):
        return _stod(v)
    return NAN


def jstr(o, k):
    return o[k] if isinstance(o, dict) and isinstance(o.get(k), str) else ""


def jobj(o, k):
    return o[k] if isinstance(o, dict) and isinstance(o.get(k), dict) else {}


def _num_or_null(x):
    return x if math.isfinite(x) else None


_F2D = r"[ \t\n\v\f\r]*([+-]\d|\d{1,2})"   # a %2d field: white space skipped, then at most 2 characters
_HMS = re.compile(_F2D + ":" + _F2D + ":" + _F2D, re.A)


def iso_epoch(t):
    """"2026-11-13T18:16:18.000997459Z" -> UTC seconds; -1 when unreadable"""
    if len(t) < 19:
        return -1
    d = cal.parse_date(t[:10])
    if d is None:
        return -1
    m = _HMS.match(t[11:])   # sscanf "%2d:%2d:%2d"
    if not m:
        return -1
    return cal.days_from_civil(d) * 86400 + int(m.group(1)) * 3600 + int(m.group(2)) * 60 + int(m.group(3))


def resp_error(r):
    if not r.status:
        return r.error if r.error else "no answer"
    return "HTTP %d" % r.status + (" (" + r.error + ")" if r.error else "")


def _transient(r):
    return r.status == 0 or r.status == 429 or r.status >= 500


def _not_served(status):
    return status in (400, 404, 422)


def _auth_refused(status):
    return status in (401, 403)


def snapshot_session(snapshots):
    """the newest "dailyBar" day (YYYY-MM-DD) among the snapshots; "" when none"""
    session = ""
    if not isinstance(snapshots, dict):
        return session
    for v in snapshots.values():
        d = jstr(jobj(v, "dailyBar"), "t")[:10]
        if d > session:
            session = d
    return session


def alpaca_contract_row(c, snap, session, spot):
    """one contract of the list and its snapshot ({} when none) -> one yfinance option_chain row (the 14 columns of
    yahoo_contracts). session: the newest daily bar day of the snapshots (a contract's volume and change count only on
    that day); spot: the underlying's price (inTheMoney; NaN = false)"""
    q, tr, db, pb = jobj(snap, "latestQuote"), jobj(snap, "latestTrade"), jobj(snap, "dailyBar"), jobj(snap, "prevDailyBar")
    typ = jstr(c, "type")
    strike, last = jnum(c, "strike_price"), jnum(tr, "p")
    if not math.isfinite(last):
        last = 0.0
    today = bool(session) and jstr(db, "t")[:10] == session
    vol = jnum(db, "v") if today else NAN
    prev, change, pct = jnum(pb, "c"), 0.0, 0.0
    if today and math.isfinite(prev) and prev > 0 and math.isfinite(jnum(db, "c")):
        change = jnum(db, "c") - prev
        pct = change / prev * 100
    oi = jnum(c, "open_interest")
    itm = math.isfinite(spot) and math.isfinite(strike) and (strike < spot if typ == "call" else strike > spot)
    lt = iso_epoch(jstr(tr, "t"))
    oiv = oi if math.isfinite(oi) else 0
    return {"contractSymbol": jstr(c, "symbol"), "lastTradeDate": lt if lt >= 0 else None,
            "strike": _num_or_null(strike), "lastPrice": float(last), "bid": _num_or_null(jnum(q, "bp")),
            "ask": _num_or_null(jnum(q, "ap")), "change": float(change), "percentChange": float(pct),
            "volume": _num_or_null(vol), "openInterest": int(oiv) if abs(oiv) < 9.2e18 else -(1 << 63),
            "impliedVolatility": _num_or_null(jnum(snap, "impliedVolatility")), "inTheMoney": bool(itm),
            "contractSize": "REGULAR", "currency": "USD"}


def _std_round(x):
    a = abs(x)
    r = math.floor(a)
    if a - r >= 0.5:
        r += 1
    return math.copysign(float(r), x)


def osa_implied_vol(row, c, today, spot, rate):
    """A234: when the row has no implied volatility (none in the snapshot, or 0) but a usable price, the IV OSA
    computes (implied_vol): the quote's mid when bid > 0 and ask >= bid, else the last trade (> 0); spot the report's
    price, rate Settings.rate, q = 0, the years as the gamma counts them (option_years), rounded to 4 places as
    Alpaca's. Not for an adjusted contract (an OCC root ending in a digit, or a contract size other than 100). True:
    written to the row's impliedVolatility; else the row is left as it was"""
    have = jnum(row, "impliedVolatility")
    if math.isfinite(have) and have > 0:
        return False   # Alpaca's own
    occ, typ = jstr(c, "symbol"), jstr(c, "type")
    if len(occ) <= 15 or typ not in ("call", "put"):
        return False
    if "0" <= occ[len(occ) - 16] <= "9":
        return False   # an adjusted series (root BLNK1)
    size = jnum(c, "size")
    if math.isfinite(size) and size != 100:
        return False
    bid, ask, last, price = jnum(row, "bid"), jnum(row, "ask"), jnum(row, "lastPrice"), NAN
    if bid > 0 and ask >= bid:
        price = (bid + ask) / 2
    elif last > 0:
        price = last
    if not math.isfinite(price):
        return False
    iv = implied_vol(price, spot, jnum(row, "strike"), option_years(today, jstr(c, "expiration_date")), rate,
                     typ == "call")
    if not math.isfinite(iv):
        return False
    row["impliedVolatility"] = _std_round(iv * 10000) / 10000
    return row["impliedVolatility"] > 0


NOT_SERVED, FAILED, OK = "not_served", "failed", "ok"


class Chain:
    def __init__(self):
        self.outcome = FAILED
        self.error = ""                 # NOT_SERVED / FAILED: why
        self.warning = ""               # OK: what was left out (no contracts, no snapshots, a page cap)
        self.expirations = []           # the chosen expirations, oldest first
        self.chains = []                # (calls, puts) Raw frames of each expiration
        self.contracts = self.quoted = 0
        self.iv_computed = 0            # A234: contracts whose IV OSA computed (Alpaca gave none)
        self.oi_date = ""               # the newest open_interest_date


def _parse(body):
    try:
        return json.loads(body)
    except (ValueError, TypeError, RecursionError):
        return None


class AlpacaOptions:
    """one run's Alpaca option lists. clock: UTC seconds (tests: a fake clock); sleep: waits that many seconds"""

    def __init__(self, f, cfg, deadline=0.0, clock=None, sleep=None):
        self.f, self.cfg, self.deadline = f, cfg, deadline
        self.clock = clock or time.time
        self.sleep = sleep or time.sleep
        self.next_at = self.waited_s = 0.0
        self.requests_n = self.retries_n = 0
        self.down_, self.snapshots_down = "", ""

    def down(self):
        return bool(self.down_)

    def down_reason(self):
        return self.down_

    def requests(self):
        return self.requests_n

    def retries(self):
        return self.retries_n

    def waited(self):
        return self.waited_s

    def _send(self, q):
        q = copy.copy(q)
        q.timeout_sec = self.cfg.request_timeout_sec
        q.connect_timeout_sec = self.cfg.connect_timeout_sec
        gap = 60.0 / max(1, self.cfg.rate_per_min)
        attempt = 0
        while True:
            now = self.clock()
            at = max(now, self.next_at)
            if self.deadline > 0 and at > self.deadline:
                return Response(0, "", "the job's deadline: no Alpaca request started after it")
            if at > now:
                self.sleep(at - now)
                self.waited_s += at - now
            self.next_at = at + gap
            self.requests_n += 1
            r = self.f.get(q)
            if not _transient(r) or attempt >= self.cfg.max_retries:
                return r
            wait = -1
            if r.status == 429:
                wait = rl.parse_retry_after(r.retry_after, self.clock())
            if wait < 0:
                wait = min(float(self.cfg.backoff_cap_sec), self.cfg.backoff_base_sec * math.pow(2.0, attempt))
            if wait > self.cfg.backoff_cap_sec:
                r.error = "Retry-After %d s is over backoff_cap_sec %d" % (int(wait), self.cfg.backoff_cap_sec)
                return r
            if self.deadline > 0 and self.clock() + wait > self.deadline:
                return r
            self.sleep(wait)
            self.waited_s += wait
            self.retries_n += 1
            self.next_at = max(self.next_at, self.clock())
            attempt += 1

    def _pages(self, make, take):
        """-> (ok, last response, why, capped)"""
        token, last, why = "", None, ""
        for _page in range(self.cfg.max_pages):
            last = self._send(make(token))
            if last.status != 200:
                return False, last, resp_error(last), False
            j = _parse(last.body)
            if not isinstance(j, dict) or not take(j):
                why = "HTTP 200 but not the list (%d bytes)" % len(last.body.encode("utf-8", "surrogateescape"))
                last.status = 0
                return False, last, why, False
            t = j.get("next_page_token")
            token = t if isinstance(t, str) else ""
            if not token:
                return True, last, why, False
        return True, last, why, True

    def fetch(self, symbol, today, option_days, max_expirations, spot, rate=0.04):
        """one ticker: its contracts (expirations today..today + option_days, the first max_expirations), then their
        snapshots; rate: the IV OSA computes where Alpaca gives none (A234, osa_implied_vol)"""
        c = Chain()
        if self.down():
            c.error = self.down_
            return c
        u = msrc.alpaca_underlying(symbol)
        if not u:
            c.outcome = NOT_SERVED
            c.error = "alpaca_contracts " + symbol + ": not an Alpaca symbol"
            return c
        td = day_num(today)
        to = cal.iso(cal.civil_from_days(td + option_days))
        # the contracts (open interest): the live trading API, the paper one on 401 / 403
        lst = []
        ok, capped, last, why = False, False, None, ""

        def take_contracts(j):
            if "option_contracts" not in j:
                return False
            a = j["option_contracts"]
            if a is None:
                return True   # no contract on this page
            if not isinstance(a, list):
                return False
            lst.extend(x for x in a if isinstance(x, dict))
            return True
        for host in (0, 1):
            del lst[:]
            ok, last, why, capped = self._pages(
                lambda tok, host=host: msrc.option_contracts_request(host, u, today, to, 10000, tok), take_contracts)
            if ok or not _auth_refused(last.status):
                break
        if not ok:
            c.error = "alpaca_contracts " + symbol + ": " + why
            if _not_served(last.status):
                c.outcome = NOT_SERVED
                return c
            c.outcome = FAILED
            self.down_ = c.error
            return c
        if capped:
            c.warning = "alpaca_contracts " + symbol + ": more than %d pages of contracts, the rest left out" % \
                self.cfg.max_pages
        # the expirations within option_days, the first max_expirations
        alle = set()
        for x in lst:
            e = jstr(x, "expiration_date")
            dd = day_num(e) - td
            if len(e) == 10 and 0 <= dd <= option_days:
                alle.add(e)
        for e in sorted(alle, key=lambda s: s.encode("utf-8", "surrogateescape")):
            if len(c.expirations) >= max_expirations:
                break
            c.expirations.append(e)
        c.outcome = OK
        if not c.expirations:
            c.warning = "alpaca_contracts " + symbol + ": no listed option contracts within %d days" % option_days
            return c
        # the snapshots of those expirations (quotes, volume, implied volatility)
        snaps = {}
        if self.cfg.snapshot_feed != "none" and not self.snapshots_down:
            feeds = [self.cfg.snapshot_feed] + (["indicative"] if self.cfg.snapshot_feed == "paid" else [])
            sok, swhy, slast = False, "", None

            def take_snaps(j):
                if "snapshots" not in j:
                    return False
                s = j["snapshots"]
                if s is None:
                    return True
                if not isinstance(s, dict):
                    return False
                snaps.update(s)
                return True
            for feed in feeds:
                snaps.clear()
                sok, slast, swhy, scapped = self._pages(
                    lambda tok, feed=feed: msrc.option_snapshots_request(u, feed, c.expirations[0], c.expirations[-1],
                                                                         1000, tok), take_snaps)
                if sok and scapped:
                    c.warning += ("; " if c.warning else "") + "more than %d pages of snapshots, the rest left out" % \
                        self.cfg.max_pages
                if sok or not _auth_refused(slast.status):
                    break
            if not sok:
                snaps = {}
                w = "alpaca_contracts " + symbol + ": option snapshots unavailable (" + swhy + \
                    "): quotes, volume and implied volatility left blank"
                c.warning += ("; " if c.warning else "") + w
                # a provider-level failure: no more snapshot lists this run
                if not _not_served(slast.status):
                    self.snapshots_down = w
        elif self.snapshots_down:
            c.warning = "alpaca_contracts " + symbol + \
                ": option snapshots stopped for this run: quotes, volume and implied volatility left blank"
        # the merge by OCC symbol, each expiration's calls and puts by strike
        session = snapshot_session(snaps)
        at = {e: i for i, e in enumerate(c.expirations)}
        rows = [([], []) for _ in c.expirations]
        for x in lst:
            i = at.get(jstr(x, "expiration_date"))
            if i is None:
                continue
            occ, typ = jstr(x, "symbol"), jstr(x, "type")
            if not occ or typ not in ("call", "put"):
                continue
            od = jstr(x, "open_interest_date")
            if od > c.oi_date:
                c.oi_date = od
            s = snaps.get(occ)
            if occ in snaps:
                c.quoted += 1
            c.contracts += 1
            k = jnum(x, "strike_price")
            row = alpaca_contract_row(x, s if occ in snaps else {}, session, spot)
            if occ in snaps and osa_implied_vol(row, x, today, spot, rate):
                c.iv_computed += 1   # A234: no IV from Alpaca
            rows[i][0 if typ == "call" else 1].append((k, row))
        from .inputs import yahoo_contracts
        for calls, puts in rows:
            # std::stable_sort by strike (a contract has its strike: the list's strike_price)
            sides = [[r for _, r in sorted(side, key=lambda p: p[0])] for side in (calls, puts)]
            c.chains.append((yahoo_contracts(sides[0]), yahoo_contracts(sides[1])))
        return c

