# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Parity of the forecast cone's entry check in C++ (cpp/osa_trader/cone_gate.h; cpp/bin/osa_trader_rules) with the
Python one (osa_sip/broker/cone_gate.py), which stays the development version and the reference:
python3 -m unittest tests.test_trader_cone_gate_cpp (from python/osa_sip).
Random cone documents, plan rows and cone settings: the same decision record, apply() and apply_row(); read_doc on
written files (the mtime included); validate on random settings.
"""

from __future__ import annotations

import dataclasses
import datetime
import json
import os
import random
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE.parent.parent))

from osa_sip.broker import cone_gate as C  # noqa: E402
from osa_sip.broker import planner  # noqa: E402
from osa_sip.broker.settings import TradeSettings  # noqa: E402
from tests.test_trader_plan_rules_cpp import BIN, jsonable, run_cpp  # noqa: E402
from tests.test_trader_risk_cpp import canon  # noqa: E402

DAY = '2026-11-17'


def a_doc(r: random.Random, entry: float, stop: float, t1: float):
    if r.random() < 0.05:
        return None
    now_stamp = datetime.datetime(2026, 11, 17, 10, r.choice([0, 20, 29, 30, 45]), r.choice([0, 30]))
    picks = []
    for t in (['ABC'] if r.random() < 0.85 else []) + r.sample(['xyz', 'LOW', 'Q'], r.randint(0, 3)):
        hz = {}
        for h in r.sample(['5', '15', '30', '60', ' 30', 'x', '45'], r.randint(1, 6)):
            q50 = entry * r.uniform(0.95, 1.05)
            q75 = q50 * r.uniform(1.0, 1.04)
            node = {'q10': q50 * 0.95, 'q25': q50 * 0.98, 'q50': q50, 'q75': q75, 'q90': r.choice([q75 * r.uniform(1.0, 1.06), None, 'nan']),
                    'cut': r.choice([False, False, False, True, None])}
            if r.random() < 0.1:
                del node['cut']
            hz[h] = node if r.random() < 0.95 else 'bad'
        k = r.random()
        lv = {'t1': t1 * r.choice([1.0, 1.01, 1.05]), 'stop': stop * r.choice([1.0, 0.99, 0.9])}
        picks.append({'ticker': r.choice([t, t.lower()]), 'p_t1_first': r.choice([0.1, 0.25, 0.4, 0.6, None, 'nan']),
                      'levels': lv if k < 0.9 else None, 'horizons': hz, 'origin_price': r.choice([entry, None]),
                      'origin_time': '10:00', 'baseline': r.random() < 0.05})
    return {'day': r.choice([DAY] * 20 + ['2026-11-16', None]), 'phase': r.choice(['regular'] * 20 + ['pre', None]),
            'baseline': r.random() < 0.03,
            'stamp': r.choice([now_stamp.strftime('%Y%m%d_%H%M%S')] * 30 + ['bad', '', '2026111_1030001', '20261117_103060',
                                                                          now_stamp.strftime('%Y%m%d_%H%M%S') + '_x']),
            'picks': picks, '_mtime': 1000.0}


def cone_settings(r: random.Random):
    s = TradeSettings()
    s.cone_mode = r.choice(['off', 'shadow', 'on', 'on', 'on', 'shadow'])
    s.cone_skip_rule = r.choice(['both', 'odds', 'band', 'either', 'other'])
    s.cone_t1_band = r.choice(['off', 'q75', 'q80', 'q90', 'q95'])
    s.cone_skip_p_t1 = r.choice([0.2, 0.3, 0.05])
    s.cone_reduce_p_t1 = r.choice([0.0, 0.35, 0.5])
    s.cone_reduce_factor = r.choice([1.0, 0.5, 0.0])
    s.cone_reduce_low_p_t1 = r.choice([0.0, 0.2, 0.3])
    s.cone_reduce_low_factor = r.choice([1.0, 0.25])
    s.cone_t1_min_r = r.choice([0.25, 0.0, 1.0, None])
    s.cone_band_above_t1_r = r.choice([0.0, 0.5, 2.0])
    s.cone_horizon_min = r.choice([30, 15, 60, 0])
    s.cone_t1_horizon_min = r.choice([30, 45, 5])
    s.cone_max_age_min = r.choice([15, 0, 40, 40, 0])
    s.cone_level_tolerance_pct = r.choice([2.0, 0.5, 10.0])
    return s


class ConeGateParity(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        if not os.access(BIN, os.X_OK):
            raise AssertionError(f"{BIN} is not built: cmake --build cpp/build --target osa_trader_rules")

    def test_cone_gate(self):
        cs = []
        for seed in range(25000):
            r = random.Random(seed)
            s = cone_settings(r)
            sd = jsonable(dataclasses.asdict(s))
            entry = r.choice([0.85, 2.5, 7.31, 15.0])
            stop = entry * r.uniform(0.9, 0.99)
            t1 = entry * r.uniform(1.01, 1.12)
            doc = a_doc(r, entry, stop, t1)
            row = {'Ticker': 'ABC', 'Buy_Start': r.choice([entry, None]), 'Stop_Exit': r.choice([round(stop, 2)] * 6 + [None, entry * 1.1]),
                   'Sell_Target_1': r.choice([round(t1, 2)] * 6 + [None, 'x']), 'Exit_Plan': r.choice(['', 'runner', None])}
            e = r.choice([entry, None, 0, 'x'])
            ticker = r.choice(['ABC'] * 6 + ['abc', 'XYZ', 'LOW', 'NONE'])
            now = datetime.datetime(2026, 11, 17, 10, r.choice([25, 30, 35, 59]), r.choice([0, 15]))
            phase = r.choice(['regular'] * 6 + ['pre', ''])
            pm = r.choice([None, None, 900.0, 1000.5, 1002.0])
            intents = [planner.OrderIntent('ABC', f'b{k}', 'BUY', 'LIMIT', q, f'cid{k}', limit_price=entry)
                       for k, q in enumerate(r.sample([1, 3, 10, 57, 200], r.randint(1, 3)))]
            mode = s.cone_mode

            def py(doc=doc, ticker=ticker, row=row, e=e, s=s, now=now, phase=phase, pm=pm, intents=intents, mode=mode):
                d = C.decide(doc, ticker, row, e, s, now, DAY, phase, pm)
                out, why = C.apply(d, intents, mode)
                return {'record': d.record(ticker, mode), 'apply': [[i.record() for i in out], why],
                        'apply_row': C.apply_row(d, row, e, mode)}
            cs.append(('cone_gate.decide', py, {'doc': doc, 'ticker': ticker, 'row': row, 'entry': e, 'settings': sd,
                                                'now': now.isoformat(), 'day': DAY, 'phase': phase, 'plan_mtime': pm,
                                                'intents': [i.record() for i in intents], 'mode': mode}))
            if seed % 5 == 0:
                cs.append(('cone_gate.validate', lambda s=s: C.validate(s, 'x: '), {'settings': sd, 'where': 'x: '}))
        got = run_cpp([(fn, args) for fn, _, args in cs])
        n = mism = 0
        rep, kinds = [], {}
        for (fn, py, args), g in zip(cs, got):
            n += 1
            try:
                w, err = jsonable(py()), None
            except Exception as e:  # noqa: BLE001
                w, err = None, e
            if fn == 'cone_gate.decide' and w:
                kinds[w['record']['action']] = kinds.get(w['record']['action'], 0) + 1
            bad = g['ok'] if err is not None else (not g['ok'] or canon(w) != canon(g['result']))
            if bad:
                mism += 1
                if len(rep) < 8:
                    rep.append(f"{fn}: py={'raise ' + repr(err) if err else json.dumps(w)[:900]}\n  cpp={json.dumps(g)[:900]}")
        # read_doc: written files and their mtimes
        with tempfile.TemporaryDirectory() as tmp:
            reqs, want = [], []
            for k in range(60):
                r = random.Random(k)
                p = Path(tmp) / f'c{k}.json'
                content = r.choice([json.dumps({'day': DAY, 'stamp': 'x', '_mtime': 5}), '[1]', '{bad', json.dumps({'a': float('nan')}), None])
                if content is not None:
                    p.write_text(content)
                    os.utime(p, ns=(r.randint(10**18, 2 * 10**18), r.randint(10**18, 2 * 10**18)))
                reqs.append(('cone_gate.read_doc', {'path': str(p)}))
                want.append(C.read_doc(p))
            got2 = run_cpp(reqs)
            for w, g in zip(want, got2):
                n += 1
                if not g['ok'] or canon(jsonable(w)) != canon(g['result']):
                    mism += 1
                    rep.append(f"read_doc py={w} cpp={g}")
        print(f"\ncone gate parity: {n} calls, {mism} differences; actions {kinds}", file=sys.stderr)
        self.assertEqual(mism, 0, '\n'.join(rep))


if __name__ == '__main__':
    unittest.main()
