# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The synthetic inputs of the hourly market volume goldens (make_goldens.sh, tests/test_market_hourly_parity.py),
written into the folder given: snaps/<epoch>.json (quote snapshots of Tuesday 2026-12-22), prod_root/market/hourly/bars/
<day>.json (the half hour bar store: the 20 trading days before it and the day itself), assets.json and
prior_close.json. Invented tickers (QZ..); a fixed pseudo-random sequence, no clock, no network."""
import calendar
import datetime
import json
import os
import sys

SLOTS = 32
DAY = datetime.date(2026, 12, 22)
HOLIDAYS = {datetime.date(2026, 12, 25), datetime.date(2026, 11, 26)}
SYMS = ["QZA%d" % i for i in range(10)] + ["QZB%d" % i for i in range(6)]   # 16 stocks
FUNDS, OTHER = {"QZB0", "QZB1"}, {"QZB2"}


class Rng:
    def __init__(self, seed):
        self.x = seed

    def next(self):
        self.x = (self.x * 1103515245 + 12345) % (1 << 31)
        return self.x / float(1 << 31)


def et_epoch(d, minute, sec=0):
    """US Eastern wall time -> UTC seconds (EST in December: UTC-5)"""
    return calendar.timegm((d.year, d.month, d.day, 0, 0, 0)) + minute * 60 + sec + 5 * 3600


def trading_days_before(d, n):
    out = []
    x = d
    while len(out) < n:
        x -= datetime.timedelta(days=1)
        if x.weekday() < 5 and x not in HOLIDAYS:
            out.append(x)
    return out


def write(path, doc):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(json.dumps(doc) + "\n")


def main(root):
    rng = Rng(20261222)
    assets = []
    for s in SYMS:
        name = ("QZ " + s + " Bull 2X ETF") if s in FUNDS else ("QZ " + s + " Warrants") if s in OTHER else ("QZ " + s + " Inc.")
        assets.append({"symbol": s, "name": name, "exchange": "ARCA" if s == "QZB1" else "NASDAQ"})
    write(root + "/assets.json", assets)
    base = {s: 500 + int(rng.next() * 4000) for s in SYMS}
    price = {s: round(2 + rng.next() * 40, 2) for s in SYMS}
    write(root + "/prior_close.json", {s: price[s] for s in SYMS if s != "QZA9"})
    # the store: normal days, then the day itself with a few stocks waking up
    for d in trading_days_before(DAY, 20) + [DAY]:
        syms, closes = {}, {}
        for s in SYMS:
            if s == "QZA8" and d.day % 3 == 0:
                continue   # missing on some days: under min_days
            v, c = [], []
            for k in range(SLOTS):
                busy = 3.0 if 11 <= k < 25 else 0.4
                x = int(base[s] * busy * (0.5 + rng.next()))
                if d == DAY and s in ("QZA1", "QZA2", "QZA5") and k >= 8:
                    x *= {"QZA1": 9, "QZA2": 5, "QZA5": 30}[s]
                if rng.next() < 0.08:
                    x = 0
                v.append(x)
                c.append(None if x == 0 else round(price[s] * (0.97 + rng.next() * 0.06), 4))
            if d == DAY and s == "QZA3":
                c = [None if x is None else round(x * 1.3, 4) for x in c]   # up 30%: over max_change
            syms[s], closes[s] = v, closes.setdefault(s, c)
        write(root + "/prod_root/market/hourly/bars/%s.json" % d.isoformat(),
              {"schema": "halfhour_bars/1", "day": d.isoformat(), "timeframe": "30Min", "first_slot": "04:00",
               "slot_min": 30, "source": "alpaca_sip", "symbols": syms, "closes": closes})
    # the snapshots of the day: stale daily bars before 05:00, then today's growing volume; none 12:00-15:00
    minutes = [240, 297, 304, 362, 419, 481, 539, 600, 661, 958, 1021, 1079, 1140, 1199]
    for i, m in enumerate(minutes):
        snap = {"_source": "alpaca_sip"}
        stale = m < 290
        for j, s in enumerate(SYMS):
            day = (DAY - datetime.timedelta(days=1)) if stale else DAY
            vol = 0 if (m < 600 and j % 4 == 3) else int(base[s] * (i + 1) * (1 + j % 5) * (0.9 + rng.next() * 0.2))
            snap[s] = {"dailyBar": {"t": day.isoformat() + "T05:00:00Z", "o": price[s], "c": round(price[s] * 1.01, 3),
                                    "v": vol},
                       "latestTrade": {"p": round(price[s] * (1 + 0.001 * i), 4), "t": "x"},
                       "prevDailyBar": {"c": price[s], "v": base[s] * 100}}
        snap["QZNP"] = {"dailyBar": {"t": DAY.isoformat() + "T05:00:00Z", "v": 7}}
        snap["qz-bad"] = {"latestTrade": {"p": 1}}
        write(root + "/snaps/%d.json" % et_epoch(DAY, m, 7 * i % 50), snap)


if __name__ == "__main__":
    main(sys.argv[1])
