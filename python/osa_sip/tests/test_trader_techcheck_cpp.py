# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Parity of the technical confirmation gate in C++ (cpp/osa_trader/techcheck.h; cpp/bin/osa_trader_rules) with the
Python one (osa_sip/techcheck.py), which stays the development version and the reference:
python3 -m unittest tests.test_trader_techcheck_cpp (from python/osa_sip).
Random 5 minute and 1 minute bars over several days, every session phase and the night path, rows with and without
the daily reads, and settings variants: the same Tech_* columns and Tech_Detail.
"""

from __future__ import annotations

import datetime
import json
import os
import random
import sys
import types
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE.parent.parent))

from osa_sip import techcheck as T  # noqa: E402
from tests.test_trader_mtf_cpp import frame, walk  # noqa: E402
from tests.test_trader_plan_rules_cpp import BIN, jsonable, run_cpp  # noqa: E402
from tests.test_trader_risk_cpp import canon  # noqa: E402


class TechParity(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        if not os.access(BIN, os.X_OK):
            raise AssertionError(f"{BIN} is not built: cmake --build cpp/build --target osa_trader_rules")

    def test_evaluate(self):
        cs = []
        for seed in range(3000):
            r = random.Random(seed)
            step = r.choice([5, 5, 1])
            day = datetime.date(2026, 11, r.choice([16, 17, 18]))
            start = datetime.datetime.combine(day - datetime.timedelta(days=r.choice([0, 2, 6])), datetime.time(4))
            rows = walk(r, r.choice([0.7, 3.0, 15.0]), r.choice([0, 30, 200, 600]), start, step, skip=r.choice([0.0, 0.1, 0.4]))
            phase = r.choice(['pre', 'regular', 'post', 'night', 'regular', 'bogus'])
            now = datetime.datetime.combine(day, datetime.time(r.choice([5, 8, 9, 10, 13, 15, 17, 19]), r.choice([0, 29, 31, 45])))
            row = {k: v for k, v in (('RVOL', r.choice([None, 0.5, 3.2, 'x'])), ('ADR_Pct', r.choice([None, 0, 0.08, 0.2])),
                                     ('ATR_Pct', r.choice([None, 0.05])), ('RSI_14', r.choice([None, 40, 90.5])),
                                     ('Direction', r.choice([None, 'Bullish', 'Bearish', 'Sideways', 'Warmup', ''])),
                                     ('Session_Move', r.choice([None, 0.3, -0.1])), ('Change', r.choice([None, 0.12, 0.9])))
                   if v is not None}
            if r.random() < 0.6:
                s = types.SimpleNamespace(tech_gate=True, tech_min_rvol=r.choice([1.5, 0.5]), tech_min_hold=r.choice([0.5, 0.2]),
                                          tech_max_adr=r.choice([5.0, 2.0]), tech_max_rsi=85.0, tech_low_slack=0.002,
                                          tech_min_bars=r.choice([6, 3]), tech_min_coverage=r.choice([0.5, 0.9]),
                                          tech_min_data=r.choice([3, 1, 5]),
                                          tech_required=r.choice([list(T.CHECKS), ['vwap', 'hold', 'rvol']]))
                sd = vars(s)
            else:
                s, sd = None, None
            last = r.choice([None, None, rows[-1][4] if rows else 1.0])
            path = [r.choice([1.0, 1.05, 0.98, 0, None, 'x']) for _ in range(r.randint(0, 12))] if phase == 'night' else []
            base = r.choice([None, 1.0, 0]) if phase == 'night' else None
            df = frame(rows)

            def py(row=row, phase=phase, s=s, now=now, df=df, last=last, path=path, base=base):
                return T.evaluate(dict(row), phase, s, now, bars=df if df is not None else None, last=last, path=path, base=base)
            cs.append(('techcheck.evaluate', py, {'row': row, 'phase': phase, 'settings': sd, 'now': now.isoformat(), 'bars': rows,
                                                  'last': last, 'path': path, 'base': base}))
        got = run_cpp([(fn, a) for fn, _, a in cs])
        n = mism = 0
        rep, kinds = [], {}
        for (fn, py, a), g in zip(cs, got):
            n += 1
            try:
                w, err = jsonable(py()), None
            except Exception as e:      # noqa: BLE001
                w, err = None, e
            if w:
                kinds[w['Tech_Passed']] = kinds.get(w['Tech_Passed'], 0) + 1
            if (g['ok'] if err is not None else (not g['ok'] or canon(w) != canon(g['result']))):
                mism += 1
                if len(rep) < 6:
                    rep.append(f"{a['phase']} {a['now']}: py={'raise ' + repr(err) if err else json.dumps(w)[:900]}\n  cpp={json.dumps(g)[:900]}")
        print(f"\ntechcheck parity: {n} calls, {mism} differences; passed {dict(sorted(kinds.items())[:12])}", file=sys.stderr)
        self.assertEqual(mism, 0, '\n'.join(rep))

    def test_verdict_without_values(self):
        """verdict on a detail whose 'pass' / 'fail' checks may have no value: the trader's candle fill
        (broker/trader.py _candle_fill) gives vwap, hold, rvol and higher_lows from the candles with None (2026-11-20 NXAT:
        a candle RVOL fail raised in the refusal text)."""
        cs = []
        for seed in range(600):
            r = random.Random(seed)
            detail = {}
            for c in T.CHECKS:
                state = r.choice(['na', 'pass', 'fail'])
                value = None if state == 'na' or r.random() < 0.5 else {
                    'vwap': r.choice([0.0, 2.5]), 'hold': r.choice([-2.0, 0.3, 0.8]), 'rvol': r.choice([0.4, 3.1]),
                    'higher_lows': None, 'extension': r.choice([0.5, 6.2]), 'rsi': r.choice([40.0, 91.0]),
                    'trend': r.choice(['Bullish', 'Bearish', 'Sideways'])}[c]
                if c in ('extension', 'rsi', 'trend') and state != 'na' and value is None:
                    state = 'na'            # evaluate always gives these a value; only the candle checks come without
                detail[c] = (state, value)
            s = types.SimpleNamespace(**dict(T.DEFAULTS, tech_min_data=r.choice([1, 3])))
            cs.append((detail, s))
        got = run_cpp([('techcheck.verdict', {'detail': {c: list(v) for c, v in d.items()}, 'settings': vars(s)}) for d, s in cs])
        mism, rep, low = 0, [], 0
        for (d, s), g in zip(cs, got):
            w = jsonable(T.verdict(d, s))
            low += 'low RVOL' in w['Tech_Refusal']
            if not g['ok'] or canon(w) != canon(g['result']):
                mism += 1
                if len(rep) < 4:
                    rep.append(f"{d}: py={json.dumps(w)[:600]}\n  cpp={json.dumps(g)[:600]}")
        self.assertGreater(low, 0)
        self.assertEqual(mism, 0, '\n'.join(rep))


if __name__ == '__main__':
    unittest.main()
