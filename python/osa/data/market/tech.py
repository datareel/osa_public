# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The technical entry checks' bars before the day (`market tech-bars`, job market_tech_bars, off as shipped; the
engine's market_tech.h; the checks: osa/cores/tech_checks.py).

Once a day per stock: when a stock first shows up on a list of the day (a SIP list CSV of a core, or the hourly volume
picks), its bars before the day are asked of the bars API (alpaca_sip, split adjusted, through the "alpaca-data"
limiter of the hourly jobs) and kept for the day:
  $OSA_PUBLIC_DATA/market/tech_bars/<YYYY-MM-DD>/<SYM>.json   (schema tech_bars/1)
1m: the trading day before (at most 260 bars); 5m: the 10 trading days before, 15m: 25 (each at most 300 bars); 1h: 120
(at most 2000); 1d: the daily bars of about 300 trading days, t = 09:30 ET of the day. Days older than keep_days are
removed. The file is the engine's plain JSON (sorted keys, compact), byte for byte."""
import os
import shutil
import time as _time

from osa.calendar import market as cal
from osa.core import json_io
from osa.settings.tech_names import tech_bars_path

from .bars import DAILY, MINUTE, valid_symbol
from .feed import csv_tickers
from .fetch import BarsQuery, fetch_bars
from .hourly import hv_picks_dir, jdump


class TechBarsConfig:
    def __init__(self):
        self.list_files = []   # SIP list CSVs (their Ticker column)
        self.hv_picks = True   # and every hourly volume pick of the day
        self.symbols = []      # and these
        self.max_new = 200     # stocks fetched by one run (the rest next run)
        self.chunk = 50        # stocks per request
        self.keep_days = 5


class TechBarsReport:
    def __init__(self):
        self.day = self.skipped = self.error = ""
        self.written, self.failed = [], []
        self.wanted = self.requests = 0


def days_back(day, n):
    """the trading day n trading days before day"""
    z = cal.days_from_civil(day)
    d = day
    while n > 0:
        z -= 1
        d = cal.civil_from_days(z)
        if cal.is_trading_day(d):
            n -= 1
    return d


def _rows(bars, cap, daily):
    v = bars[-cap:] if len(bars) > cap else bars
    return [[cal.from_et(cal.civil_from_days(b.day), 570) if daily else b.t, b.o, b.h, b.l, b.c, b.v] for b in v]


def _before(bars, day_no):
    return [b for b in bars if b.day < day_no]


def tech_bars_doc(symbol, day, made, m1, m5, m15, h1, d1):
    """one stock's file from the fetched bars (each frame cut and capped)"""
    dn = cal.days_from_civil(day)
    return {"schema": "tech_bars/1", "symbol": symbol, "day": cal.iso(day), "made": made, "source": "alpaca_sip",
            "adjustment": "split",
            "bars": {"1m": _rows(_before(m1, dn), 260, False), "5m": _rows(_before(m5, dn), 300, False),
                     "15m": _rows(_before(m15, dn), 300, False), "1h": _rows(_before(h1, dn), 2000, False),
                     "1d": _rows(_before(d1, dn), 300, True)}}


def tech_symbols(prod_data, day, cfg):
    """the symbols of the day: the lists' tickers, the day's picks and cfg.symbols (valid tickers, sorted, once each)"""
    s = set()
    for f in cfg.list_files:
        s.update(csv_tickers(f)[0])
    if cfg.hv_picks:
        d = hv_picks_dir(prod_data, cal.iso(day))
        try:
            names = os.listdir(d)
        except OSError:
            names = []
        for n in names:
            j, _ = json_io.read_json(os.path.join(d, n))
            if not isinstance(j, dict) or not isinstance(j.get("picks"), list):
                continue
            for p in j["picks"]:
                if isinstance(p, dict) and isinstance(p.get("symbol"), str):
                    s.add(p["symbol"])
    s.update(cfg.symbols)
    return [x for x in sorted(s) if valid_symbol(x)]


def tech_bars_cycle(f, prod_data, now, cfg=None, deadline=0.0):
    """one pass: fetches the stocks of tech_symbols that have no file of the day yet (f: the paced fetcher)"""
    cfg = cfg or TechBarsConfig()
    rep = TechBarsReport()
    day = cal.to_et(now).date
    rep.day = cal.iso(day)
    if not cal.is_trading_day(day):
        rep.skipped = "not a trading day"
        return rep
    base = prod_data + "/market/tech_bars"
    keep_from = cal.days_from_civil(day) - cfg.keep_days
    try:
        olds = os.listdir(base)
    except OSError:
        olds = []
    for n in olds:   # the old days go (folders named YYYY-MM-DD only)
        d = cal.parse_date(n) if len(n) == 10 else None
        if d is not None and cal.days_from_civil(d) < keep_from:
            p = os.path.join(base, n)
            if os.path.isdir(p) and not os.path.islink(p):
                shutil.rmtree(p, ignore_errors=True)
            else:
                try:
                    os.remove(p)
                except OSError:
                    pass
    want = [s for s in tech_symbols(prod_data, day, cfg) if not os.path.exists(tech_bars_path(prod_data, rep.day, s))]
    rep.wanted = len(want)
    if not want:
        return rep
    want = want[:cfg.max_new]
    day0 = cal.from_et(day, 0)
    for i in range(0, len(want), cfg.chunk):
        if deadline > 0 and _time.time() + 120 > deadline:   # job_deadline: UTC seconds
            rep.skipped = "the job's time is up; the rest next run"
            break
        syms = want[i:i + cfg.chunk]
        got = {}

        def ask(tf, frm, frame):
            q = BarsQuery(syms, tf, cal.from_et(frm, 0), day0, "split", frame, 240, 1200, chunk=cfg.chunk, now=now)
            r = fetch_bars(f, ["alpaca_sip"], q)
            rep.requests += r.requests
            if r.failed > 0:
                rep.error = "%s: %d requests failed: %s" % (tf, r.failed, r.error)
            got[tf] = r
            return r.failed == 0
        if not (ask("1Min", days_back(day, 1), MINUTE) and ask("5Min", days_back(day, 10), MINUTE)
                and ask("15Min", days_back(day, 25), MINUTE) and ask("1Hour", days_back(day, 120), MINUTE)
                and ask("1Day", days_back(day, 300), DAILY)):
            rep.failed += syms
            break   # a stock's file is written whole or not at all; the next run asks again

        def of(tf, s):
            return got[tf].bars.get(s, [])
        for s in syms:
            doc = tech_bars_doc(s, day, now, of("1Min", s), of("5Min", s), of("15Min", s), of("1Hour", s), of("1Day", s))
            path = tech_bars_path(prod_data, rep.day, s)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            ok, why = json_io.atomic_write(path, jdump(doc))
            if ok:
                rep.written.append(s)
            else:
                rep.failed.append(s)
                rep.error = s + ": " + str(why)
    return rep
