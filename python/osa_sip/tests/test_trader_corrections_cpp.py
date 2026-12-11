# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Parity of the SIP trader regression's corrections in C++ (cpp/osa_trader/corrections.h; cpp/bin/osa_trader_rules)
with the Python ones (osa_sip/regression/apply.py trader_corrections, store.read_path, human.load / read), which stay
the development versions and the reference: python3 -m unittest tests.test_trader_corrections_cpp (from
python/osa_sip). Scratch data roots with random corrections files (fresh, stale, future, broken, other schema, frozen
copies, owner overrides), every mode and API: the same source text, phases, buy limit offsets, floors and sizes.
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

from osa_sip.broker.settings import TradeSettings  # noqa: E402
from osa_sip.regression import apply as A  # noqa: E402
from tests.test_trader_plan_rules_cpp import BIN, run_cpp  # noqa: E402
from tests.test_trader_risk_cpp import canon  # noqa: E402

TRIALS = int(os.environ.get('OSA_CORRECTIONS_TRIALS', '400'))


def phase_doc(r):
    d = {}
    for k in ('entry_offset_pct', 'size_factor', 'floor_raise'):
        if r.random() < 0.8:
            d[k] = r.choice([r.uniform(-1, 2), 0, 0.3, 0.7, 12, 'x', None, float('nan')])
    return d


def corrections_doc(r):
    now = datetime.datetime.now().astimezone()
    age_h = r.choice([1, 5, 20, 35, 40, 100, -0.5, -3])
    made = now - datetime.timedelta(hours=age_h)
    generated = made.isoformat(timespec='seconds') if r.random() < 0.7 else made.replace(tzinfo=None).isoformat(timespec='seconds')
    if r.random() < 0.05:
        generated = 'not a time'
    fits = {}
    for mode in ('paper', 'live', 'virtual'):
        if r.random() < 0.7:
            fits[mode] = {'active': r.random() < 0.6,
                          'phases': {p: phase_doc(r) for p in r.sample(['pre', 'regular', 'post'], r.randint(0, 3))}}
    doc = {'schema': r.choice([1, 1, 1, 2]), 'model': r.choice(['sip_trader'] * 9 + ['sip']), 'host': 'h1',
           'generated': generated, 'apis': {r.choice(['webull', 'webull', 'alpaca']): fits}}
    return doc


def seed(root: Path, r) -> None:
    v = root / 'var' / 'osa_regression' / 'sip_trader'
    v.mkdir(parents=True)
    kind = r.choice(['ok', 'ok', 'ok', 'none', 'broken'])
    if kind == 'ok':
        (v / 'corrections.json').write_text(json.dumps(corrections_doc(r)))
    elif kind == 'broken':
        (v / 'corrections.json').write_text('{"schema": 1, ')
    if r.random() < 0.4:
        where = r.choice([root / 'db' / 'regression' / 'sip_trader', v])
        where.mkdir(parents=True, exist_ok=True)
        h = {}
        if r.random() < 0.3:
            h['apply'] = r.choice([False, True, 0, None])
        if r.random() < 0.5:
            h['phases_off'] = r.sample(['pre', 'regular', 'post', 'night'], r.randint(0, 2))
        if r.random() < 0.5:
            h['strength'] = r.choice([0.5, 1.5, -1, 0.25, 'x'])
        if r.random() < 0.3:
            h['freeze'] = r.choice([True, 1, False])
            (where / 'frozen.json').write_text(json.dumps(corrections_doc(r)))
        if r.random() < 0.5:
            h['reason'] = r.choice(['test', '', 'personal 11/18'])
        (where / 'human.json').write_text(json.dumps(h) if r.random() > 0.05 else '[1]')


class CorrectionsParity(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        if not os.access(BIN, os.X_OK):
            raise AssertionError(f"{BIN} is not built: cmake --build cpp/build --target osa_trader_rules")

    def test_corrections(self):
        bad, cs, want = [], [], []
        with tempfile.TemporaryDirectory() as tmp:
            for n in range(TRIALS):
                r = random.Random(n)
                root = Path(tmp) / str(n)
                seed(root, r)
                mode = r.choice(['paper', 'live', 'live_preview', 'virtual'])
                api = r.choice(['webull', 'alpaca'])
                env = {'OSA_REGRESSION': r.choice(['', 'off', 'on', 'No'])} if r.random() < 0.2 else {}
                c = A.trader_corrections(root, mode, api, env=env or {})
                probes, prices, floors, sizes = [], [], [], []
                for _ in range(6):
                    ph = r.choice(['pre', 'regular', 'post', None])
                    price, last = r.choice([0.5, 2.31, 10.0, 0, None]), r.choice([None, 0.52, 2.4, 9.0])
                    st = TradeSettings(min_day_trade_score=r.choice([55, 60.5]), ext_min_session_score=r.choice([35, 40]))
                    probes.append({'phase': ph or '', 'price': price, 'last': last,
                                   'settings': {'min_day_trade_score': st.min_day_trade_score,
                                                'ext_min_session_score': st.ext_min_session_score}})
                    prices.append(c.entry_price(price, last, ph))
                    s2 = c.settings_for(st, ph)
                    floors.append([s2.min_day_trade_score, s2.ext_min_session_score])
                    sizes.append(c.phase(ph).size_factor)
                cs.append(('corrections.trader', {'data_dir': str(root), 'mode': mode, 'api': api, 'env': env, 'probes': probes}))
                want.append({'source': c.source, 'summary': c.summary(), 'prices': prices, 'floors': floors, 'sizes': sizes})
            got = run_cpp(cs)
        for c, w, g in zip(cs, want, got):
            if not g['ok'] or canon(w) != canon(g['result']):
                bad.append((c[1]['data_dir'], w, g))
        print(f"\ncorrections parity: {len(cs)} reads, {len(bad)} differences", file=sys.stderr)
        self.assertEqual(len(bad), 0, str(bad[:2])[:3000])


if __name__ == '__main__':
    unittest.main()
