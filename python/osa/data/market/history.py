# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The hold models' bar history (var/osa_hold/<model>/bars_latest.json): daily bars (1d, adjusted, from start day) and
hourly regular-hours bars (60m: 30 minute bars 09:30-16:00 ET summed by the hour as yfinance's 60m bars)."""
from osa.calendar import market as cal

from .bars import DAILY, MINUTE, day_iso, yahoo_hours
from .fetch import BarsQuery, fetch_bars
from .pyjson import py_dumps


def fetch_history(f, chain, interval, start_day, symbols, now):
    d = cal.parse_date(start_day)
    if d is None:
        raise ValueError("start day " + start_day + " is not YYYY-MM-DD")
    q = BarsQuery(adjustment="all", volume_int=False, now=now)
    for s in symbols:
        if s not in q.symbols:
            q.symbols.append(s)
    if interval == "1d":
        q.timeframe, q.frame, q.start = "1Day", DAILY, cal.from_et(d, 0)
        return fetch_bars(f, chain, q)
    if interval != "60m":
        raise ValueError("interval " + interval + " (1d or 60m)")
    q.timeframe, q.frame, q.lo, q.hi, q.start = "30Min", MINUTE, 570, 960, cal.from_et(d, 240)
    r = fetch_bars(f, chain, q)
    for k in list(r.bars):
        # A446: an early close day's regular session ends at 13:00: the after-hours bars up to 16:00 are not its hours
        kept = [b for b in r.bars[k] if cal.to_et(b.t).minute < cal.close_minute(cal.to_et(b.t).date)]
        r.bars[k] = yahoo_hours(kept, 60)
    return r


class HoldHistory:
    def __init__(self):
        self.got = {}

    def add(self, interval, bars):
        self.got.setdefault(interval, {}).update(bars)

    def text(self):
        doc = {}
        for iv in ("1d", "60m"):
            m = {}
            for sym in sorted(self.got.get(iv, {})):
                rows = []
                for b in self.got[iv][sym]:
                    rows.append([day_iso(b.day) if iv == "1d" else int(b.t)] + [float(x) for x in (b.o, b.h, b.l, b.c, b.v)])
                m[sym] = rows
            doc[iv] = m
        return py_dumps(doc)
