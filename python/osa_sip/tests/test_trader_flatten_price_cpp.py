# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Parity of the flatten price in C++ (cpp/osa_trader/flatten_price.h; cpp/bin/osa_trader_rules) with the Python one
(osa_sip/broker/flatten_price.py), which stays the development version and the reference:
python3 -m unittest tests.test_trader_flatten_price_cpp (from python/osa_sip).

Seeded quotes (fresh, stale, junk prints far under the close, crossed books, missing bid / ask), bars, the dry run's
price, the Alpaca SIP confirmation and 1 minute confirmation bars, at times across the sessions (and the DST days).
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

import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE.parent.parent))

from osa_sip.broker import flatten_price as fpm  # noqa: E402
from osa_sip.broker.settings import TradeSettings  # noqa: E402
from tests.test_trader_plan_rules_cpp import BIN, frame, jsonable, make_bars, run_cpp  # noqa: E402
from tests.test_trader_risk_cpp import canon  # noqa: E402

CASES = int(os.environ.get('OSA_FLATTEN_CASES', '3000'))


def settings_variants() -> list:
    a = TradeSettings()
    b = TradeSettings()
    for k, v in (('ext_flatten_ladder_pct', []), ('ext_flatten_bid_band_pct', 3.0), ('flatten_confirm_drop_pct', 5.0),
                 ('flatten_confirm_bars', 2), ('ext_flatten_final_cents', 0.5)):
        setattr(b, k, v)
    return [a, b]


def case(seed: int, s, sd: dict) -> list:
    r = random.Random(seed)
    nowdt = datetime.datetime(2026, r.choice([3, 11, 11, 11]), r.choice([8, 1, 13, 17]), r.choice([4, 9, 12, 16, 19]),
                              r.randint(0, 59), r.randint(0, 59))
    now = nowdt.isoformat()
    try:
        epoch = pd.Timestamp(nowdt).tz_localize('America/New_York').timestamp()
    except Exception:
        epoch = 1.7e9
    close = r.choice([0.6, 2.0, 18.35, 4.85])
    trade = close * r.choice([1.0, 0.98, 0.41, 0.5, 1.2])
    quote = r.choice([None, {}, {'price': trade, 'time': epoch - r.choice([10, 200, 400, 5000]),
                                 'bid': r.choice([None, trade * 0.99, close * 0.3, trade * 1.1, 0.0]),
                                 'ask': r.choice([None, trade * 1.01, close * 0.35, trade * 0.9]),
                                 'prev_close': r.choice([None, close, 0.0]), 'close': r.choice([None, close * 1.01])}])
    rows = make_bars(seed)
    sub = [x for x in rows if x[0] <= now] if r.random() < 0.5 else rows[-r.randint(1, 30):]
    bars = sub if r.random() < 0.7 else None
    bars1m = None
    if r.random() < 0.5:
        bars1m = [[(nowdt - datetime.timedelta(minutes=k)).isoformat(), trade, trade, trade,
                   trade * r.choice([1.0, 1.02, 1.2]), r.choice([0, 100, 5000])] for k in range(5, 0, -1)]
    sip = r.choice([None, {}, {'price': trade * r.choice([1.0, 1.03, 1.5]), 'time': epoch - r.choice([5, 900])}])
    dry = r.choice([None, 0.0, trade])
    avg = r.choice([None, 0.0, close])
    prior = r.choice([None, 0.0, close])
    epoch_arg = r.choice([None, epoch])
    out = []
    args = {'ticker': 'ABC', 'now': now, 'settings': sd, 'quote': quote, 'bars': bars, 'dry_price': dry,
            'avg_cost': avg, 'epoch_now': epoch_arg, 'prior_close': prior, 'sip': sip, 'bars1m': bars1m}

    def py_assess():
        return fpm.assess('ABC', nowdt, s, quote, frame(bars) if bars else None, dry, avg, epoch_arg, prior, sip,
                          frame(bars1m) if bars1m else None)
    out.append(('flatten_price.assess', lambda: py_assess().record(), args))

    def py_ladder():
        fp = py_assess()
        return [list(fpm.ladder_price(fp, k, s)) for k in range(6)]
    out.append(('flatten_price.ladder', py_ladder, args))
    out.append(('flatten_price.regular_close', lambda: fpm.regular_close(frame(sub) if sub else None, nowdt),
                {'bars': sub, 'now': now}))
    return out


class FlattenPriceParity(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        if not os.access(BIN, os.X_OK):
            raise AssertionError(f"{BIN} is not built: cmake --build cpp/build --target osa_trader_rules")

    def test_flatten_price(self):
        n = mism = 0
        report, by_fn = [], {}
        for s in settings_variants():
            sd = jsonable(dataclasses.asdict(s))
            cs = []
            for seed in range(CASES):
                cs.extend(case(seed, s, sd))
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
                    if len(report) < 10:
                        report.append(f"{fn}: py={'raise ' + repr(err) if err else canon(w)[:900]}\n  cpp={json.dumps(g)[:900]}\n"
                                      f"  args={json.dumps(jsonable({k: v for k, v in args.items() if k not in ('settings', 'bars')}), allow_nan=True)[:500]}")
        print(f"\nflatten price parity: {n} calls, {mism} differences {by_fn}", file=sys.stderr)
        self.assertEqual(mism, 0, '\n'.join(report))


if __name__ == '__main__':
    unittest.main()
