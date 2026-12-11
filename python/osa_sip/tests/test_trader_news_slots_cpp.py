# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Parity of news slots, the NYSE trading days and the halt notice test in C++ (cpp/osa_trader/news_slots.h;
cpp/bin/osa_trader_rules) with the Python ones (osa_sip/broker/news_slots.py, osa_hold/market_days.py,
osa_sip/catalysts.is_halt_notice), which stay the development versions and the reference:
python3 -m unittest tests.test_trader_news_slots_cpp (from python/osa_sip).
"""

from __future__ import annotations

import dataclasses
import datetime
import json
import os
import random
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE.parent.parent))
sys.path.insert(0, str(HERE.parents[1] / 'osa_hold'))

from osa_hold import market_days  # noqa: E402
from osa_sip import catalysts  # noqa: E402
from osa_sip.broker import news_slots  # noqa: E402
from osa_sip.broker.settings import TradeSettings  # noqa: E402
from tests.test_trader_plan_rules_cpp import BIN, jsonable, run_cpp  # noqa: E402
from tests.test_trader_risk_cpp import canon  # noqa: E402

UTC = datetime.timezone.utc
TITLES = ['Trading halt in ABC', 'ABC shares were halted pending news', 'LULD pause', 'ABC resumes trading at 10:05',
          'Resumption of trading', 'ABC announces FDA approval', 'circuit-breaker hit', 'stock is halted', None, '',
          'ABC to resume normal operations; trading update']


def vbars(r: random.Random, now: datetime.datetime) -> list:
    out = []
    t = (now - datetime.timedelta(days=r.choice([3, 30, 45]))).replace(minute=0, second=0, microsecond=0)
    while t < now:
        if 8 <= t.hour <= 24 and r.random() < 0.7:
            out.append([t.isoformat(), r.choice([0.0, r.uniform(100, 5e4), r.uniform(1e5, 2e6)])])
        t += datetime.timedelta(minutes=5 if r.random() < 0.7 else 35)
    return out


class NewsSlotsParity(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        if not os.access(BIN, os.X_OK):
            raise AssertionError(f"{BIN} is not built: cmake --build cpp/build --target osa_trader_rules")

    def test_news_slots(self):
        cs = []
        for y in range(2020, 2032):
            cs.append(('market_days.holidays', lambda y=y: sorted(str(d) for d in market_days.holidays(y)), {'year': y}))
        d = datetime.date(2026, 1, 1)
        while d < datetime.date(2027, 3, 1):
            cs.append(('market_days.is_trading_day', lambda d=d: market_days.is_trading_day(d), {'day': str(d)}))
            d += datetime.timedelta(days=1)
        for t in TITLES:
            cs.append(('news_slots.is_halt_notice', lambda t=t: catalysts.is_halt_notice(t), {'title': t}))
        for seed in range(300):
            r = random.Random(seed)
            s = TradeSettings()
            for k, v in (('news_slot_max_price', r.choice([20.0, 2.0])), ('news_slot_surge_max_price', r.choice([5.0, 1.0])),
                         ('news_slot_surge_max_float', r.choice([2e7, 1e6])), ('news_slot_window_min', r.choice([5, 15, 30])),
                         ('news_slot_min_volume_ratio', r.choice([3, 2.5, 0.0])), ('news_slot_low_float', r.choice([1e7, 1e9]))):
                setattr(s, k, v)
            sd = jsonable(dataclasses.asdict(s))
            now = datetime.datetime(2026, 11, r.choice([17, 18, 27]), r.randint(4, 19), r.randint(0, 59), tzinfo=UTC) + \
                datetime.timedelta(hours=5)
            bars = vbars(r, now)
            row = {'News_Hot_Rating': r.choice([None, 'explode', 'up_little', 'down_lot', ' up_lot ']),
                   'News_Hot_Title': r.choice(TITLES), 'News_Rating': r.choice([None, 'up_lot', 'flat']),
                   'Float_Shares': r.choice([None, 'x', 0, 5e6, 3e8]), 'Shares_Float': r.choice([None, 2e7]), 'Float': r.choice([None, 1e6])}
            price = r.choice([None, 0.8, 3.0, 25.0])
            cs.append(('news_slots.news_confirmed', lambda row=row: news_slots.news_confirmed(row), {'row': row}))
            cs.append(('news_slots.float_of', lambda row=row: news_slots.float_of(row), {'row': row}))
            cs.append(('news_slots.precheck', lambda row=row, price=price, s=s: news_slots.precheck(row, price, s),
                       {'row': row, 'price': price, 'settings': sd}))
            parsed = [(datetime.datetime.fromisoformat(t), v) for t, v in bars]
            for w in (5, 15):
                cs.append(('news_slots.volume_ratio', lambda w=w, parsed=parsed, now=now: list(news_slots.volume_ratio(parsed, now, w)),
                           {'vbars': bars, 'now': now.isoformat(), 'window_min': w}))
            cs.append(('news_slots.qualifies', lambda row=row, price=price, s=s, parsed=parsed, now=now: list(news_slots.qualifies(row, price, s, parsed, now, 'alpaca_sip')),
                       {'row': row, 'price': price, 'settings': sd, 'vbars': bars, 'now': now.isoformat(), 'source': 'alpaca_sip'}))
        got = run_cpp([(fn, args) for fn, _, args in cs])
        n = mism = 0
        report, by_fn = [], {}
        for (fn, py, args), g in zip(cs, got):
            n += 1
            try:
                w, err = py(), None
            except Exception as e:
                w, err = None, e
            bad = (g['ok'] if err is not None else (not g['ok'] or canon(w) != canon(g['result'])))
            if bad:
                mism += 1
                by_fn[fn] = by_fn.get(fn, 0) + 1
                if len(report) < 10:
                    report.append(f"{fn}: py={'raise ' + repr(err) if err else canon(w)[:400]}\n  cpp={json.dumps(g)[:400]}\n"
                                  f"  args={json.dumps(jsonable({k: v for k, v in args.items() if k not in ('settings', 'vbars')}))[:300]}")
        print(f"\nnews slots parity: {n} calls, {mism} differences {by_fn}", file=sys.stderr)
        self.assertEqual(mism, 0, '\n'.join(report))


if __name__ == '__main__':
    unittest.main()
