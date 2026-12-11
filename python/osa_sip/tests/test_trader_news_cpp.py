# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Parity of the news book and the news stops in C++ (cpp/osa_trader/news.h; cpp/bin/osa_trader_rules) with the
Python ones (osa_sip/broker/news_book.py, news_stop.py), which stay the development versions and the reference:
python3 -m unittest tests.test_trader_news_cpp (from python/osa_sip).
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

from osa_sip.broker import news_book, news_stop  # noqa: E402
from osa_sip.broker.settings import TradeSettings  # noqa: E402
from tests.test_trader_plan_rules_cpp import BIN, frame, jsonable, make_bars, run_cpp  # noqa: E402
from tests.test_trader_risk_cpp import TICKERS, canon, fold, random_day, real_ledgers  # noqa: E402

SERIES = int(os.environ.get('OSA_NEWS_SERIES', '500'))


def settings_variants() -> list:
    a = TradeSettings()
    b = TradeSettings()
    for k, v in (('news_book', True), ('account_floor_pct', 2.0), ('news_stop_atr', 1.5), ('news_stop_min_pct', 1.0),
                 ('news_stop_max_pct', 40.0), ('news_trail_from_atr', 0.5), ('news_trail_atr', 1.0)):
        if hasattr(b, k):
            setattr(b, k, v)
    return [a, b]


def calls(seed: int, s, sd: dict, days: list) -> list:
    r = random.Random(seed)
    rows = make_bars(seed)
    sub = rows[:r.randint(0, len(rows))]
    df = frame(sub)
    out = []
    end = datetime.datetime.fromisoformat(sub[-1][0]) if sub else datetime.datetime(2026, 11, 17, 10)
    now = (end + datetime.timedelta(minutes=r.choice([0, 3, 5, 6, 30]))).isoformat()
    for n in (14, 3, 1):
        out.append(('news_stop.atr', lambda n=n: news_stop.atr(df if len(df) else None, n), {'bars': sub, 'n': n}))
    out.append(('news_stop.vwap', lambda: news_stop.vwap(df if len(df) else None), {'bars': sub}))
    out.append(('news_stop.closed', lambda: [t.isoformat() for t in news_stop.closed(df if len(df) else None,
                                                                                      datetime.datetime.fromisoformat(now)).index],
                {'bars': sub, 'now': now}))
    for pub in ('', end.isoformat(), (end - datetime.timedelta(minutes=40)).isoformat(),
                (end + datetime.timedelta(hours=5)).strftime('%Y-%m-%dT%H:%M:%SZ'), '2026-11-17T14:30:00Z'):
        out.append(('news_stop.pre_news_base', lambda pub=pub: news_stop.pre_news_base(df if len(df) else None, pub),
                    {'bars': sub, 'published': pub}))
    cost = sub[-1][1] if sub else 2.0
    a = news_stop.atr(df) if len(df) >= 2 else None
    for aa, base in ((a, None), (None, None), (a, cost * 0.95), (0.0, cost * 1.1), (cost * 0.5, cost * 0.2)):
        out.append(('news_stop.start_stop', lambda aa=aa, base=base: news_stop.start_stop(cost, aa, base, s),
                    {'avg_cost': cost, 'a': aa, 'base': base, 'settings': sd}))
        for high, v in ((None, None), (cost * 1.3, None), (cost * 1.3, cost * 1.1), (cost * 1.01, cost)):
            out.append(('news_stop.ratchet', lambda aa=aa, high=high, v=v: news_stop.ratchet(cost * 0.9, cost, high, aa, v, s),
                        {'stop': cost * 0.9, 'avg_cost': cost, 'high': high, 'a': aa, 'v': v, 'settings': sd}))
    for ho in (False, True):
        out.append(('news_stop.halted', lambda ho=ho: news_stop.halted(df if len(df) else None,
                                                                       datetime.datetime.fromisoformat(now), ho),
                    {'bars': sub, 'now': now, 'halt_open': ho}))
    out.append(('news_stop.triggered', lambda: news_stop.triggered(df, cost), {'bars': sub, 'stop': cost}))
    row = r.choice([{}, {'News_Hot_Rating': 'explode'}, {'Runner_Score': 3.2}, {'Runner_Score': ''}, {'Runner_Score': None},
                    {'Runner_Score': float('nan')}])
    out.append(('news_book.is_play', lambda: news_book.is_play(row), {'row': row}))
    recs = r.choice(days)
    if r.random() < 0.5:
        recs = recs + [{'time': '2026-11-17T10:00:00', 'event': 'news_entry', 'ticker': t} for t in r.sample(TICKERS, 2)]
    prices = r.choice([{}, {t: r.choice([None, 1.0, 2.5]) for t in TICKERS}])
    try:
        st = fold(recs)
    except Exception:
        st = None
    if st is not None:
        book = news_book.tickers(recs)
        out.append(('news_book.tickers', lambda: sorted(news_book.tickers(recs)), {'records': recs}))
        for inside in (True, False):
            out.append(('news_book.pnl', lambda inside=inside: news_book.pnl(st, prices, book, inside),
                        {'records': recs, 'prices': prices, 'book': sorted(book), 'inside': inside}))
        out.append(('news_book.floor_breached', lambda: news_book.floor_breached(st, prices, s),
                    {'records': recs, 'prices': prices, 'settings': sd}))
    return out


class NewsParity(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        if not os.access(BIN, os.X_OK):
            raise AssertionError(f"{BIN} is not built: cmake --build cpp/build --target osa_trader_rules")

    def test_news(self):
        days = real_ledgers() + [random_day(x) for x in range(80)]
        n = mism = 0
        report, by_fn = [], {}
        for s in settings_variants():
            sd = jsonable(dataclasses.asdict(s))
            cs = [('news_book.enabled', lambda: news_book.enabled(s), {'settings': sd}),
                  ('news_book.limits', lambda: dataclasses.asdict(news_book.limits(s)), {'settings': sd})]
            for seed in range(SERIES):
                cs.extend(calls(seed, s, sd, days))
            got = run_cpp([(fn, args) for fn, _, args in cs])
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
                    if len(report) < 12:
                        report.append(f"{fn}: py={'raise ' + repr(err) if err else canon(w)[:400]}\n  cpp={json.dumps(g)[:400]}\n"
                                      f"  args={json.dumps(jsonable({k: v for k, v in args.items() if k not in ('records', 'settings', 'bars')}), allow_nan=True)[:300]}")
        print(f"\nnews parity: {n} calls, {mism} differences {by_fn}", file=sys.stderr)
        self.assertEqual(mism, 0, '\n'.join(report))


if __name__ == '__main__':
    unittest.main()
