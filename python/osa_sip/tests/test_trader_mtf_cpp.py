# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Parity of the 9 x 4 indicator checklist in C++ (cpp/osa_trader/mtf.h, pandas_lite.h roll_sum / roll_minmax;
cpp/bin/osa_trader_rules) with the Python one (osa_sip/mtf_matrix.py and osa_sip/indicators.py), which stay the
development versions and the reference: python3 -m unittest tests.test_trader_mtf_cpp (from python/osa_sip).
Random 1 minute bars (today and prior days, gaps, zero and NaN volume, duplicates), 60 minute histories and daily
bars: the same matrix with every indicator value (values=True, rounded to 4 places), text, grid, compact and gate.
"""

from __future__ import annotations

import datetime
import json
import math
import os
import random
import sys
import unittest
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE.parent.parent))

from osa_sip import mtf_matrix as M  # noqa: E402
from tests.test_trader_plan_rules_cpp import BIN, jsonable, run_cpp  # noqa: E402
from tests.test_trader_risk_cpp import canon  # noqa: E402


def walk(r, price, n, start, step_min, day_hours=(4, 20), skip=0.05):
    rows, t = [], start
    while len(rows) < n:
        if day_hours[0] <= t.hour < day_hours[1] and t.weekday() < 5 and r.random() > skip:
            o = price
            c = max(0.05, price * (1 + r.gauss(0, 0.004 if step_min == 1 else 0.012)))
            h = max(o, c) * (1 + abs(r.gauss(0, 0.002)))
            lo = min(o, c) * (1 - abs(r.gauss(0, 0.002)))
            v = r.choice([0, r.randint(1, 20000), r.randint(100, 900)]) if r.random() > 0.01 else float('nan')
            rows.append([t.isoformat(), round(o, 4), round(h, 4), round(lo, 4), round(c, 4), v])
            price = c
        t += datetime.timedelta(minutes=step_min)
    return rows


def frame(rows):
    if not rows:
        return None
    idx = pd.DatetimeIndex([x[0] for x in rows])
    return pd.DataFrame({'Open': [x[1] for x in rows], 'High': [x[2] for x in rows], 'Low': [x[3] for x in rows],
                         'Close': [x[4] for x in rows], 'Volume': [x[5] for x in rows]}, index=idx)


class MtfParity(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        if not os.access(BIN, os.X_OK):
            raise AssertionError(f"{BIN} is not built: cmake --build cpp/build --target osa_trader_rules")

    def test_rolling(self):
        cs, want = [], []
        for seed in range(400):
            r = random.Random(seed)
            x = [r.choice([None, r.uniform(-5, 5), 2.5, 1e6 * r.random()]) for _ in range(r.randint(0, 60))]
            w, mp = r.randint(1, 25), r.choice([0, 1, 3, 20])
            mp = min(mp, w)
            s = pd.Series([np.nan if v is None else v for v in x], dtype=float)
            for kind in ('sum', 'mean', 'min', 'max'):
                if kind in ('min', 'max') and mp == 0:
                    continue
                ro = s.rolling(w, min_periods=mp)
                got = getattr(ro, kind)()
                want.append([None if v != v else float(v) for v in got])
                cs.append(('pandas.rolling', {'x': x, 'w': w, 'minp': mp, 'kind': kind}))
        got = run_cpp(cs)
        bad = [(c, w, g) for c, w, g in zip(cs, want, got) if not g['ok'] or w != g['result']]
        print(f"\npandas rolling parity: {len(cs)} series, {len(bad)} differences", file=sys.stderr)
        self.assertEqual(len(bad), 0, str(bad[:3])[:2000])

    def test_matrix(self):
        cs, want = [], []
        for seed in range(300):
            r = random.Random(seed)
            price = r.choice([0.6, 3.0, 12.0, 85.0])
            day = datetime.date(2026, 11, r.choice([17, 18, 19]))
            today = datetime.datetime.combine(day, datetime.time(r.choice([4, 9]), r.choice([0, 30])))
            prior = walk(r, price, r.choice([0, 200, 900]), today - datetime.timedelta(days=4), 1)
            m1 = prior + walk(r, price, r.randint(0, 400), today, 1)
            if m1 and r.random() < 0.2:
                m1.append(list(m1[r.randint(0, len(m1) - 1)]))         # a duplicate time: the last one counts
                m1[-1][4] = round(m1[-1][4] * 1.01, 4)
            if m1 and r.random() < 0.1:
                m1 = [[x[0] + '-05:00'] + x[1:] for x in m1]          # zone-aware times
            m60 = walk(r, price, r.choice([0, 300, 1000]), today - datetime.timedelta(days=80), 60) if r.random() < 0.85 else []
            daily = walk(r, price, r.choice([0, 30, 260]), datetime.datetime.combine(day, datetime.time(0)) - datetime.timedelta(days=400),
                         1440, day_hours=(0, 24), skip=0.0) if r.random() < 0.7 else None
            last_t = datetime.datetime.fromisoformat(m1[-1][0][:19]) if m1 else today
            now = last_t + datetime.timedelta(minutes=r.choice([0, 1, 3, 30]), seconds=r.choice([0, 15]))
            if r.random() < 0.05:
                now = now.replace(tzinfo=datetime.timezone(datetime.timedelta(hours=-5)))
            bt, both, ma = r.choice([3, 0, 2]), r.random() < 0.7, r.choice([0, 2, 3])

            def py(m1=m1, m60=m60, daily=daily, now=now, bt=bt, both=both, ma=ma):
                m = M.matrix(frame(m1), frame(m60), now, values=True, daily=frame(daily) if daily is not None else None)
                return {'m': m, 'text': M.text(m), 'grid': M.grid(m), 'compact': M.compact(m), 'gate': M.gate(m, bt, both, ma)}
            cs.append(('mtf.matrix', py, {'m1': m1, 'm60': m60, 'daily': daily, 'now': now.isoformat(), 'values': True,
                                          'bear_tfs': bt, 'both': both, 'min_align': ma}))
            if m1:
                fl = r.choice([None, 0, 1e6, '2.5e6', 'x', float('nan')])
                cs.append(('mtf.turnover', lambda m1=m1, fl=fl: M.turnover_pct(M._naive(frame(m1)), fl), {'m1': m1, 'float': fl}))
        for m in [None, {}, M.na('x' * 200), {'na': 'no data'}]:
            cs.append(('mtf.text', lambda m=m: M.text(m), {'m': m}))
            cs.append(('mtf.gate', lambda m=m: M.gate(m), {'m': m, 'bear_tfs': 3, 'both': True, 'min_align': 0}))
        got = run_cpp([(fn, a) for fn, _, a in cs])
        n = mism = 0
        rep, labels = [], {}
        for (fn, py, a), g in zip(cs, got):
            n += 1
            try:
                w, err = jsonable(py()), None
            except Exception as e:      # noqa: BLE001
                w, err = None, e
            if fn == 'mtf.matrix' and w:
                for tf in M.TFS:
                    labels[w['m'][tf]['l']] = labels.get(w['m'][tf]['l'], 0) + 1
            if (g['ok'] if err is not None else (not g['ok'] or canon(w) != canon(g['result']))):
                mism += 1
                if len(rep) < 6:
                    if err is None and g['ok'] and fn == 'mtf.matrix':
                        wm, gm = w['m'], g['result']['m']
                        diff = {}
                        for k in set(wm) | set(gm):
                            if canon(wm.get(k)) != canon(gm.get(k)):
                                diff[k] = (wm.get(k), gm.get(k))
                        rep.append(f"{fn} seed: diff {json.dumps(diff)[:1500]}")
                    else:
                        rep.append(f"{fn}: py={'raise ' + repr(err) if err else json.dumps(w)[:600]}\n  cpp={json.dumps(g)[:600]}")
        print(f"\nmtf matrix parity: {n} calls, {mism} differences; labels {labels}", file=sys.stderr)
        self.assertEqual(mism, 0, '\n'.join(rep))


if __name__ == '__main__':
    unittest.main()
