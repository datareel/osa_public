# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Parity of the market regime read, the model params loader and the fast 3x ETF list in C++ (cpp/osa_trader/regime.h,
etf_fast.h, generated model_params_defaults.h; cpp/bin/osa_trader_rules) with the Python ones (osa_sip/market_regime.py
read / read_config, osa_sip/model_params.py load / read, osa_sip/etf_policy.py read_record / allowed and
broker/explosive.fast_etfs), which stay the development versions and the reference:
python3 -m unittest tests.test_trader_etf_fast_cpp (from python/osa_sip). Random documents (good, refused, broken,
missing) in scratch roots: the same config, regime, params (or the same refusal) and ETF set.
"""

from __future__ import annotations

import copy
import datetime
import json
import os
import random
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
# the C++ twin and its generators are osa_prod's (OSA_PROD_REPO, default ~/git/osa_prod); the generators read this checkout
PROD_TRADER = Path(os.environ.get('OSA_PROD_REPO', Path.home() / 'git' / 'osa_prod')) / 'cpp' / 'osa_trader'
os.environ.setdefault('OSA_PUBLIC_REPO', str(HERE.parents[2]))
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE.parent.parent))

from osa_sip import etf_class, etf_policy, market_regime as MR, model_params as MP  # noqa: E402
from osa_sip.broker import planner  # noqa: E402
from osa_sip.broker.settings import TradeSettings  # noqa: E402
from osa_sip.broker import explosive  # noqa: E402
from tests.test_trader_plan_rules_cpp import BIN, run_cpp  # noqa: E402
from tests.test_trader_risk_cpp import canon  # noqa: E402

GEN = PROD_TRADER / 'gen_model_params_defaults.py'
TRIALS = int(os.environ.get('OSA_ETF_FAST_TRIALS', '400'))


def mutate(r, doc: dict) -> dict:
    d = copy.deepcopy(doc)
    sip = d.setdefault('sip', {})
    for _ in range(r.randint(0, 4)):
        k = r.choice(list(MP.SIP_DEFAULTS) + ['bogus'])
        v = MP.SIP_DEFAULTS.get(k, 1)
        choice = r.random()
        if choice < 0.4:
            sip[k] = copy.deepcopy(v)
        elif choice < 0.6:
            sip[k] = r.choice([None, 'x', True, 3, 2.5, -1, 401, float('nan'), [], [['a', 1]], [[1, 2], [3, 4]],
                               ['TQQQ', 'soxl ', 'BAD TICKER', 7], 'gainer,news', 'gainer,bogus', '09:45', '25:00'])
        elif isinstance(v, list) and v and isinstance(v[0], str):
            sip[k] = r.sample(['TQQQ', 'SQQQ', 'SOXL', 'soxs', 'LABU', 'TQQQ'], r.randint(0, 4))
        elif isinstance(v, (int, float)) and not isinstance(v, bool):
            sip[k] = v * r.choice([1, 2, 0.5]) if r.random() < 0.8 else int(v)
    for _ in range(r.randint(0, 2)):
        k = r.choice(list(MP.RANGES) + list(MP.STEPS))
        d[k] = r.choice([5, 0.7, 1.2, 200, 'x', [[0.1, 3.0], [0.05, 2]], [[0.01, 1], [0.05, 2]], 3.5, 4])
    if r.random() < 0.1:
        d = r.choice([[], 'x', None])
    return d


class EtfFastParity(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        if not os.access(BIN, os.X_OK):
            raise AssertionError(f"{BIN} is not built: cmake --build cpp/build --target osa_trader_rules")

    def test_header_current(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location('gen_mp', GEN)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        self.assertEqual(mod.text(), (GEN.parent / 'model_params_defaults.h').read_text(),
                         'model_params_defaults.h is stale: run python3 cpp/osa_trader/gen_model_params_defaults.py')

    def test_params_load(self):
        cs, want = [], []
        for n in range(TRIALS * 5):
            r = random.Random(n)
            doc = mutate(r, {})
            try:
                w = {'ok': True, 'params': MP.load(doc)}
            except ValueError:
                w = {'ok': False, 'kind': 'ValueError'}
            except Exception:           # noqa: BLE001
                w = {'ok': False, 'kind': 'other'}
            cs.append(('model_params.load', {'doc': doc}))
            want.append(w)
        got = run_cpp(cs)
        bad = [(c, w, g) for c, w, g in zip(cs, want, got) if not g['ok'] or canon(w) != canon(g['result'])]
        print(f"\nmodel params load parity: {len(cs)} documents, {len(bad)} differences", file=sys.stderr)
        self.assertEqual(len(bad), 0, str(bad[:2])[:3000])

    def test_regime_and_etfs(self):
        bad, cs, want = [], [], []
        saved = {k: os.environ.get(k) for k in ('OSAvar', 'OSA_SIP_ENGINE_CORE', 'OSA_CORE')}
        try:
            with tempfile.TemporaryDirectory() as tmp:
                for n in range(TRIALS):
                    r = random.Random(n + 99)
                    root = Path(tmp) / f"r{n}"
                    (root / 'var' / 'market_regime').mkdir(parents=True)
                    (root / 'var' / 'osa_sip_run_cpp').mkdir(parents=True)
                    if r.random() < 0.8:
                        cfg = {k: r.choice([v, None, 'x', 150, 5, 30, 'bear', 'auto', 'off', ' qqq ', 600, 10.5])
                               for k, v in MR.DEFAULTS.items() if r.random() < 0.4}
                        (root / 'var' / 'market_regime' / 'config.json').write_text(json.dumps(cfg) if r.random() > 0.05 else '{')
                    if r.random() < 0.8:
                        rec = {'drawdown_pct': r.choice([1.5, 12.0, 25.0, '3', None]), 'high_close': 600.1, 'high_date': '2026-10-06',
                               'computed_state': 'bull', 'since': '2026-09-01'}
                        if r.random() < 0.1:
                            rec.pop('drawdown_pct')
                        (root / 'var' / 'market_regime' / 'regime.json').write_text(json.dumps(rec))
                    now = datetime.datetime(2026, 11, r.randint(1, 18), r.randint(4, 19), 5).astimezone()
                    if r.random() < 0.85:
                        doc = {'selected': r.choice([['TQQQ', 'soxl', ' ', 3], 'x', [], ['LABU']]),
                               'generated': '2026-11-10T20:30:00', 'generated_epoch': r.choice(
                                   [now.timestamp() - 3600 * r.choice([1, 20, 40]), 'x', None])}
                        (root / 'var' / 'osa_sip_run_cpp' / 'etf_effective.json').write_text(json.dumps(doc) if r.random() > 0.05 else '[')
                    os.environ['OSAvar'] = str(root / 'var')
                    os.environ.pop('OSA_SIP_ENGINE_CORE', None)
                    os.environ['OSA_CORE'] = r.choice(['main', 'personal', ''])
                    pfile = MP.params_file()
                    if r.random() < 0.7:
                        pfile.parent.mkdir(parents=True, exist_ok=True)
                        pfile.write_text(json.dumps(mutate(r, {})) if r.random() > 0.05 else 'nope')
                    explosive._ETF_CACHE.clear()
                    etfs = sorted(explosive.fast_etfs(now, root, ttl=-1))
                    recd = etf_policy.read_record(root, now)
                    try:
                        rg = MR.read(root)
                    except Exception:   # noqa: BLE001 - the trader's _load_regime catches it
                        rg = {'raised': True}
                    want.append({'config': MR.read_config(root), 'regime': rg, 'etfs': etfs, 'record': recd})
                    cs.append((root, now, str(pfile)))
                calls = []
                for root, now, pf in cs:
                    calls += [('regime.read', {'root': str(root)}),
                              ('etf_fast.fast_etfs', {'root': str(root), 'now_epoch': now.timestamp(), 'params_path': pf})]
                got = run_cpp(calls)
        finally:
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
        for i, w in enumerate(want):
            g1, g2 = got[2 * i], got[2 * i + 1]
            g = {'config': g1.get('result', {}).get('config'), 'regime': g1.get('result', {}).get('regime'),
                 'etfs': g2.get('result', {}).get('etfs'), 'record': g2.get('result', {}).get('record')}
            w = dict(w, record={k: v for k, v in w['record'].items() if k != 'error' or v in ('', 'missing', 'bad file')})
            g['record'] = {k: v for k, v in (g['record'] or {}).items() if k != 'error' or v in ('', 'missing', 'bad file')}
            if not (g1['ok'] and g2['ok']) or canon(w) != canon(g):
                bad.append((cs[i][0], canon(w)[:400], canon(g)[:400]))
        print(f"\nregime + fast ETF parity: {len(want)} roots, {len(bad)} differences", file=sys.stderr)
        self.assertEqual(len(bad), 0, str(bad[:2])[:3000])

    def test_trader_exclusion(self):
        import dataclasses
        bad, n = [], 0
        saved = {k: os.environ.get(k) for k in ('OSAvar', 'OSA_DATA', 'OSA_CORE', 'OSA_CORE_MAIN_DATA', 'OSA_SIP_ENGINE_CORE')}
        try:
            with tempfile.TemporaryDirectory() as tmp:
                for k in range(TRIALS // 4):
                    r = random.Random(k + 5000)
                    root = Path(tmp) / f"x{k}"
                    (root / 'var' / 'osa_sip_run_cpp').mkdir(parents=True)
                    (root / 'var' / 'stock_market_data').mkdir(parents=True)
                    if r.random() < 0.8:
                        lines = ['Ticker,Company,Industry'] + [f"{t},{c},{i}" for t, c, i in r.sample([
                            ('TQQQ', 'ProShares UltraPro QQQ', 'Exchange Traded Fund'), ('QLD', 'ProShares Ultra QQQ', 'Exchange Traded Fund'),
                            ('SPY', 'SPDR S&P 500 ETF', 'Exchange Traded Fund'), ('ABC', 'ABC Corp', 'Biotechnology'),
                            ('SOXL', 'Direxion Daily Semiconductor Bull 3X Shares', 'Exchange Traded Fund'),
                            ('BEZ', '', ''), ('XYZ', 'XYZ Inc', '')], r.randint(0, 7))]
                        (root / 'var' / 'stock_market_data' / 'finvizelite_profile_stock_table_20261117.csv').write_text('\n'.join(lines) + '\n')
                    if r.random() < 0.6:
                        (root / 'var' / 'osa_sip_run_cpp' / 'asset_names.json').write_text(json.dumps(
                            {'BEZ': 'Tradr 2X Short BE Daily ETF', 'NEW': 'New Co', '_c': 'x', 'EMPTY': ' '}))
                    # the real clock: planner.eligible reads the nightly file's age against now (a fixed day made every
                    # file stale on the Python side once that day passed, while the C++ got the fixed now)
                    now = datetime.datetime.now().astimezone()
                    if r.random() < 0.7:
                        (root / 'var' / 'osa_sip_run_cpp' / 'etf_effective.json').write_text(json.dumps(
                            {'selected': r.sample(['TQQQ', 'SOXL', 'LABU', 'SQQQ'], r.randint(0, 3)), 'generated_epoch': now.timestamp() - 3600}))
                    os.environ['OSA_DATA'] = str(root)
                    os.environ['OSAvar'] = str(root / 'var')
                    os.environ['OSA_CORE'] = 'main'
                    os.environ.pop('OSA_CORE_MAIN_DATA', None)
                    os.environ.pop('OSA_SIP_ENGINE_CORE', None)
                    pf = MP.params_file()
                    if r.random() < 0.5:
                        pf.parent.mkdir(parents=True, exist_ok=True)
                        pf.write_text(json.dumps({'sip': {'etf_allowlist': r.sample(['TQQQ', 'QLD', 'SPY'], r.randint(0, 2)),
                                                          'etf_denylist': r.sample(['SOXL', 'LABU'], r.randint(0, 1))}}))
                    etf_policy._TRADER_CACHE.clear()
                    calls, want = [], []
                    for _ in range(40):
                        row = {'Ticker': r.choice(['TQQQ', 'QLD', 'SPY', 'ABC', 'SOXL', 'BEZ', 'XYZ', 'NEW', 'ZZZ', 'labu', 'SQQQ'])}
                        for key in ('Company', 'Industry'):
                            if r.random() < 0.4:
                                row[key] = r.choice(['', 'nan', 'ProShares Ultra Bear 2x', 'Exchange Traded Fund', 'Acme', None])
                        row.update({'Day_Trade_Score': r.choice([40, 70, 90]), 'Reference_Price': r.choice([0.5, 5.0, 50.0]),
                                    'Buy_Start': 5.0, 'Stop_Exit': 4.5, 'Sell_Target_1': 6.0, 'Add_Price': 4.8,
                                    'Session_Phase': r.choice(['pre', 'regular'])})
                        st = TradeSettings(etf_unnamed_refuse=r.choice([True, False]), min_price=0.1)
                        why = etf_policy.trader_exclusion(row, refuse_unnamed=st.etf_unnamed_refuse)
                        want.append([why, planner.eligible(row, st)])
                        calls.append({'row': row, 'settings': dataclasses.asdict(st)})
                    g = run_cpp([('planner.eligible_full', {'calls': calls, 'root': str(root), 'params_path': str(pf), 'now_epoch': now.timestamp(),
                                                             'overrides_path': str(etf_class.OVERRIDES_FILE)})])[0]
                    n += len(calls)
                    for c, w, gg in zip(calls, want, g.get('result') or [None] * len(calls)):
                        if not g['ok'] or canon(w) != canon(gg):
                            bad.append((str(root), c['row'], w, gg))
        finally:
            for k2, v in saved.items():
                if v is None:
                    os.environ.pop(k2, None)
                else:
                    os.environ[k2] = v
        print(f"\ntrader ETF guard + eligible parity: {n} rows, {len(bad)} differences", file=sys.stderr)
        self.assertEqual(len(bad), 0, str(bad[:3])[:3000])


if __name__ == '__main__':
    unittest.main()
