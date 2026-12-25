# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The gainers scan through the quotes chain as the service quotes_gainers:
  alpaca_sip / alpaca_iex  every tradable listed stock's snapshot (the asset list cached 20 hours in
                           var/osa_sip/cache/alpaca_assets.json, 1000 symbols a request), its move against the
                           session's reference close, the price floor and quote spread, the best `top` by move with their
                           session dollar volume from 1 minute bars; the losers the same way down
  yfinance                 the day_gainers and day_losers screens (no spread, no bars: dollar volume = price x volume)
The scan document {"scanned", "seen", "losers", "bars", "error", "source"} goes to var/osa_sip/scan/alpaca_scan.json."""
import json
import os
import re
import time

from osa.calendar import market as cal
from osa.core import json_io
from osa.data import provider_chain as pc

from . import sources
from .bars import day_iso, et_day, parse_bars_page, today_et, valid_symbol
from .pyjson import compact
from .yahoo import parse_screen


class GainersConfig:
    def __init__(self):
        self.min_price, self.max_spread_pct, self.min_change, self.min_dollar_volume = 0.0, 5.0, 0.02, 0.0
        self.top = 40
        # A278 (config.GainersSettings): 0, the top movers by change; > top, the top that pass pool_min_price and
        # pool_min_dollar_volume first, of this many
        self.pool = 0
        self.pool_min_price, self.pool_min_dollar_volume = 0.0, 500000.0
        self.losers = True


class GainersReport:
    def __init__(self):
        self.cycle = pc.CycleReport()
        self.scan = None
        self.file = ""


def jnum(o, k):
    v = o.get(k) if isinstance(o, dict) else None
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else 0.0


def jstr(o, k):
    v = o.get(k) if isinstance(o, dict) else None
    return v if isinstance(v, str) else ""


def pyround(x, n):
    return float("%.*f" % (n, x))


def err_of(r):
    return "HTTP %d" % r.status if r.status else r.error


_SYM = re.compile(r"[A-Z]{1,5}")
_SKIP = re.compile(r"\b(warrants?|rights?|units?)\b", re.I | re.A)
_EXCH = {"NASDAQ", "NYSE", "AMEX", "ARCA", "BATS"}


def _assets(f, cache):
    """-> (assets [(symbol, name, exchange)] or None, why)"""
    try:
        fresh = time.time() - os.stat(cache).st_mtime < 20 * 3600
    except OSError:
        fresh = False
    if fresh:
        doc, _ = json_io.read_json(cache)
        if isinstance(doc, list):
            out = [(a.get("symbol", "") if isinstance(a.get("symbol"), str) else "",
                    a.get("name", "") if isinstance(a.get("name"), str) else "", jstr(a, "exchange"))
                   for a in doc if isinstance(a, dict)]
            if out:
                return out, ""
    resp = f.get(sources.assets_request())
    if resp.status != 200:
        return None, "assets: " + err_of(resp)
    try:
        doc = json.loads(resp.body)
    except ValueError:
        doc = None
    if not isinstance(doc, list):
        return None, "assets: not a list"
    out, keep = [], []
    for a in doc:
        if not isinstance(a, dict):
            continue
        sym, name, exch = jstr(a, "symbol"), jstr(a, "name"), jstr(a, "exchange")
        if a.get("tradable") is not True or exch not in _EXCH or not _SYM.fullmatch(sym) or _SKIP.search(name):
            continue
        out.append((sym, name, exch))
        row = {"symbol": sym, "name": name, "exchange": exch}
        for k in ("shortable", "easy_to_borrow"):   # can its shares be borrowed (A470)
            if isinstance(a.get(k), bool):
                row[k] = a[k]
        keep.append(row)
    json_io.atomic_write(cache, compact(keep))
    return out, ""


def tradable_assets(f, cache):
    """-> (names {symbol: name} or None, why)"""
    a, why = _assets(f, cache)
    return (None, why) if a is None else ({s: n for s, n, _ in a}, "")


def scan_phase(now):
    """A276 (H11): the regular session ends at the calendar's close (13:00 on an early close day), the post at 17:00"""
    e = cal.to_et(now)
    m, close = e.minute, cal.close_minute(e.date)
    if 240 <= m < 570:
        return "pre"
    if 570 <= m < close:
        return "regular"
    if close <= m < cal.session_end_minute(e.date, cal.Session.Post):
        return "post"
    return "closed"


def _movers(snaps, today, phase, c, down):
    out = []
    for sym, s in snaps.items():
        if not isinstance(s, dict):
            continue

        def obj(k):
            v = s.get(k)
            return v if isinstance(v, dict) else {}
        trade, daily, prev, quote = obj("latestTrade"), obj("dailyBar"), obj("prevDailyBar"), obj("latestQuote")
        last, tt = jnum(trade, "p"), jstr(trade, "t")
        if not last > 0 or last < c.min_price or not tt:
            continue
        tts = cal.parse_time(tt[:19] + "Z")
        if tts is None or day_iso(et_day(tts)) != today:
            continue
        daily_today = jstr(daily, "t")[:10] == today
        ref_bar = (daily if daily_today else {}) if phase == "post" else (prev if daily_today else daily)
        ref = jnum(ref_bar, "c")
        rd, td = cal.parse_date(jstr(ref_bar, "t")[:10]), cal.parse_date(today)
        if ref <= 0 or rd is None or td is None or cal.days_from_civil(td) - cal.days_from_civil(rd) > 7:
            continue
        change = last / ref - 1
        if (change > -c.min_change) if down else (change < c.min_change):
            continue
        ask, bid = jnum(quote, "ap"), jnum(quote, "bp")
        hs = ask > 0 and bid > 0 and ask >= bid
        spread = (ask - bid) / ((ask + bid) / 2) * 100 if hs else 0.0
        if c.max_spread_pct > 0 and (not hs or spread > c.max_spread_pct):
            continue
        out.append((change, sym, last, ref, hs, spread))
    out.sort(key=lambda m: (m[0] if down else -m[0], m[1]))
    return out[:max(c.top, c.pool)]   # A278: the pool, cut to the top after the dollar volume


def _alpaca_scan(f, source, c, out_root, now, phase):
    """-> (Attempt, scan)"""
    listed, why = _assets(f, os.path.join(out_root, "var/osa_sip/cache/alpaca_assets.json"))
    if listed is None:
        return pc.Attempt(False, source + ": " + why), None
    names = {}
    for a in listed:
        names[a[0]] = a
    syms = sorted(names)
    snaps = {}
    for i in range(0, len(syms), 1000):
        resp = f.get(sources.snapshots_request(source, syms[i:i + 1000]))
        if resp.status != 200:
            return pc.Attempt(False, source + ": snapshots " + err_of(resp)), None
        try:
            doc = json.loads(resp.body)
        except ValueError:
            doc = None
        if not isinstance(doc, dict):
            return pc.Attempt(False, source + ": snapshots: not an object"), None
        snaps.update(doc)
    today = day_iso(today_et(now))
    ranked = _movers(snaps, today, phase, c, False)
    lose = _movers(snaps, today, phase, c, True) if c.losers else []
    bars, want = {}, []
    for m in ranked + lose:
        if m[1] not in want:
            want.append(m[1])
    td = cal.civil_from_days(today_et(now))
    start = cal.from_et(td, {"regular": 570, "post": cal.close_minute(td)}.get(phase, 240))
    for i in range(0, len(want), 100):
        token = ""
        for _ in range(200):
            resp = f.get(sources.bars_request(source, want[i:i + 100], "1Min", start, 0, "raw", token))
            if resp.status != 200:
                return pc.Attempt(False, source + ": bars " + err_of(resp)), None
            ok, token, why = parse_bars_page(resp.body, bars)
            if not ok:
                return pc.Attempt(False, source + ": bars: " + why), None
            if not token:
                break

    def volumes(sym):
        vol = dollars = 0.0
        for b in bars.get(sym, []):
            v, px = jnum(b, "v"), jnum(b, "vw")
            if not px:
                px = jnum(b, "c")
            vol += v
            dollars += v * px
        return vol, dollars

    if c.pool > c.top:   # A278: with a pool, the movers at the pool's price and dollar volume first, then the top
        def passes(m):
            return m[2] > 0 and m[2] >= c.pool_min_price and volumes(m[1])[1] >= c.pool_min_dollar_volume
        ranked = ([m for m in ranked if passes(m)] + [m for m in ranked if not passes(m)])[:c.top]
        lose = ([m for m in lose if passes(m)] + [m for m in lose if not passes(m)])[:c.top]

    def exch(sym):
        e = names.get(sym, ("", "", ""))[2]
        return e or None
    seen, losers = [], []
    src_name = "Alpaca IEX gainers" if source == "alpaca_iex" else "Alpaca SIP gainers"
    for change, sym, last, ref, hs, spread in ranked:
        vol, dollars = volumes(sym)
        seen.append({"Ticker": sym, "Company": names.get(sym, ("", "", ""))[1], "Price": pyround(last, 4),
                     "Change": pyround(change, 4), "Dollar_Volume": int(round(dollars)),
                     "Spread_Pct": pyround(spread, 2) if hs else None, "Exchange": exch(sym),
                     "Passed": dollars >= c.min_dollar_volume, "Volume": vol, "Reference_Close": ref, "Source": src_name})
    for rank, (change, sym, last, ref, hs, spread) in enumerate(lose, 1):
        vol, dollars = volumes(sym)
        losers.append({"Rank": rank, "Ticker": sym, "Company": names.get(sym, ("", "", ""))[1], "Price": pyround(last, 4),
                       "Change": pyround(change, 4), "Reference_Close": ref, "Volume": vol,
                       "Dollar_Volume": int(round(dollars)), "Spread_Pct": pyround(spread, 2) if hs else None,
                       "Exchange": exch(sym), "Passed": dollars >= c.min_dollar_volume})
    scan = {"scanned": len(snaps), "seen": seen, "losers": losers, "bars": {k: bars[k] for k in sorted(bars)},
            "error": ""}
    return pc.Attempt(True, ""), scan


def _yahoo_scan(f, c):
    seen, losers, scanned = [], [], 0
    for screen in ("day_gainers", "day_losers"):
        down = screen == "day_losers"
        if down and not c.losers:
            continue
        resp = f.get(sources.yahoo_screen_request(screen, 100))
        ok, quotes, why = parse_screen(resp.body) if resp.status == 200 else (False, [], "")
        if resp.status != 200 or not ok:
            return pc.Attempt(False, "yfinance " + screen + ": " + (err_of(resp) if resp.status != 200 else why)), None
        scanned += len(quotes)
        quotes = sorted(quotes, key=lambda q: jnum(q, "regularMarketChangePercent"), reverse=not down) if not down else \
            sorted(quotes, key=lambda q: jnum(q, "regularMarketChangePercent"))
        rows = []
        for q in quotes:
            sym = jstr(q, "symbol")
            price, ch = jnum(q, "regularMarketPrice"), jnum(q, "regularMarketChangePercent") / 100
            prev, vol = jnum(q, "regularMarketPreviousClose"), jnum(q, "regularMarketVolume")
            if not valid_symbol(sym) or not price > 0 or price < c.min_price or ((ch > -c.min_change) if down else (ch < c.min_change)):
                continue
            dollars = price * vol
            r = {}
            if down:
                r["Rank"] = len(rows) + 1
            r["Ticker"] = sym
            r["Company"] = jstr(q, "longName") or jstr(q, "shortName")
            r["Price"] = pyround(price, 4)
            r["Change"] = pyround(ch, 4)
            if down:
                r["Reference_Close"] = prev
            r["Dollar_Volume"] = int(round(dollars))
            r["Spread_Pct"] = None
            r["Exchange"] = jstr(q, "fullExchangeName") or None
            r["Passed"] = dollars >= c.min_dollar_volume
            r["Volume"] = vol
            if not down:
                r["Reference_Close"] = prev
                r["Source"] = "Yahoo day_gainers"
            rows.append(r)
            if len(rows) >= c.top:
                break
        (losers if down else seen).extend(rows)
    return pc.Attempt(True, ""), {"scanned": scanned, "seen": seen, "losers": losers, "bars": {}, "error": ""}


def gainers_cycle(chain, f, cfg, out_root, now):
    rep = GainersReport()
    phase = scan_phase(now)

    def fetch(p):
        rep.scan = None
        if p.name in ("alpaca_sip", "alpaca_iex"):
            a, rep.scan = _alpaca_scan(f, p.name, cfg, out_root, now, phase)
            return a
        if p.name == "yfinance":
            a, rep.scan = _yahoo_scan(f, cfg)
            return a
        return pc.Attempt(False, p.name + ": no gainers scan for this provider")
    rep.cycle = chain.run(now, fetch)
    if rep.cycle.ok and isinstance(rep.scan, dict):
        rep.scan["source"] = rep.cycle.provider
        path = os.path.join(out_root, "var/osa_sip/scan/alpaca_scan.json")
        if json_io.atomic_write(path, compact(rep.scan) + "\n")[0]:
            rep.file = path
    return rep
