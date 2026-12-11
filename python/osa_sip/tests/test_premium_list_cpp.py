# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The C++ premium list (cpp/bin/osa_premium_list) against premium_policy.refresh, which stays the reference:
python3 -m unittest tests.test_premium_list_cpp (from python/osa_sip). The parity cases are skipped when the binary is
not built (cmake --build cpp/build --target osa_premium_list).

  parity     the same inputs through both, premium_effective.json byte for byte: the Python inputs step on a written
             snapshot (a pandas universe frame: NaN, text and None cells, repeated and lower case tickers, ETFs of the
             3x pool), a Finviz profile table (quoted cells, short rows, '-' caps, repeated tickers), daily bars as
             feed lines (unsorted days, missing / null / text fields, other kinds, bad lines, short histories); edited
             params (premium_max, floors as ints, allow / deny lists, windows 0 / 1 / 30); no snapshot; no profile
             table; random fuzz; the newest real snapshot and profile table of $OSA_DATA (read only) with bars made
             from its own prices
  inputs     osa_prod's cpp/bin/osa_premium_inputs (since 11/20/2026 osa_premium_list requires --inputs FILE, which
             automate/osa_sip_premium_list.sh in osa_prod writes with it; the parity cases above pass the Python
             inputs step's file, premium_cpp.run_cpp) on a driver run folder holding the same universe frame
             (run_inputs' universe.csv) against premium_cpp.inputs on the snapshot, byte for byte: odd cells, edited
             params, no run / no snapshot
  wrapper    automate/osa_sip_premium_list.sh runs the Python job only (no cpp switch since 11/23/2026)
"""

import datetime
import gzip
import json
import math
import os
import pickle
import random
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from osa_sip import model_params  # noqa: E402
from osa_sip import premium_cpp as pc  # noqa: E402
from osa_sip import premium_policy as pp  # noqa: E402
from osa_sip import snapshot  # noqa: E402

BIN = pc.BINARY
REPO = HERE.parents[2]
WRAPPER = REPO / 'automate' / 'osa_sip_premium_list.sh'
built = unittest.skipUnless(os.access(BIN, os.X_OK), f"{BIN} not built")
NOW = datetime.datetime(2026, 11, 9, 20, 35, 4, 250001, tzinfo=datetime.timezone(datetime.timedelta(hours=-5)))


def bar_lines(sym, closes, seed=0, start=datetime.date(2026, 9, 1), vol=5e6):
    rng = random.Random(f'{sym}{seed}')
    out, d = [], start
    for c in closes:
        while d.weekday() >= 5:
            d += datetime.timedelta(days=1)
        h, l = c * (1 + rng.uniform(0, 0.05)), c * (1 - rng.uniform(0, 0.05))
        out.append({'k': 'd', 's': sym, 'd': d.isoformat(), 'o': round(c * rng.uniform(0.97, 1.03), 2), 'h': round(h, 4),
                    'l': round(l, 4), 'c': c, 'v': int(vol * rng.uniform(0.5, 2))})
        d += datetime.timedelta(days=1)
    return out


def walk(px, n, seed, vol=0.03):
    rng = random.Random(seed)
    out = []
    for _ in range(n):
        px = round(px * (1 + rng.gauss(0, vol)), 2)
        out.append(px)
    return out


class Scratch(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.universe = None
        self.profile = None
        self.bars = []
        self.params = None
        self.snap_name = '20261109_200001'

    def tearDown(self):
        self.tmp.cleanup()

    def seed_side(self, d):
        if self.universe is not None:
            f = d / 'screeners' / 'sip' / 'reports' / 'archive' / 'inputs' / self.snap_name
            f.mkdir(parents=True, exist_ok=True)
            with gzip.open(f / 'snapshot.pkl.gz', 'wb') as fh:
                pickle.dump({'version': snapshot.VERSION, 'universe': self.universe}, fh)
            (f / 'READY').write_text('')
        if self.profile is not None:
            md = d / 'var' / 'stock_market_data'
            md.mkdir(parents=True, exist_ok=True)
            (md / 'finvizelite_profile_stock_table_20261101_000000_1.csv').write_text('Ticker,Market Cap\nOLD,1\n')
            (md / 'finvizelite_profile_stock_table_20261109_193140_2.csv').write_text(self.profile)

    def both(self):
        """(cpp text, python text) of premium_effective.json."""
        bars = self.root / 'bars.jsonl'
        bars.write_text(''.join((b if isinstance(b, str) else json.dumps(b)) + '\n' for b in self.bars))
        env = dict(os.environ)
        if self.params is not None:                         # the core's params file, as model_params.read finds it
            pdir = self.root / 'var' / 'osa_core_engine' / 'main'
            pdir.mkdir(parents=True, exist_ok=True)
            (pdir / 'params.json').write_text(json.dumps(self.params))
        env.update(OSAvar=str(self.root / 'var'), OSA_CORE='', OSA_SIP_ENGINE_CORE='')
        out = []
        d = self.root / 'cpp'
        self.seed_side(d)
        r = pc.run_cpp(d, NOW.isoformat(), bars=bars, env=env)
        self.cpp_err = r.stderr
        f = d / pc.REL
        out.append(f.read_text() if f.exists() else f'exit {r.returncode}: {r.stderr[-800:]}')
        d = self.root / 'python'
        self.seed_side(d)
        with mock.patch.dict(os.environ, {'OSAvar': env['OSAvar'], 'OSA_CORE': '', 'OSA_SIP_ENGINE_CORE': ''}):
            pp.refresh(d, now=NOW, bars_file=bars)
        out.append((d / pc.REL).read_text())
        return out

    def same(self):
        c, p = self.both()
        self.assertEqual(c, p, self.cpp_err[-1500:])
        return json.loads(c)


@built
class Parity(Scratch):
    def market(self):
        """Seeds with bars (some fail a floor), universe names, a 3x ETF, a denied name."""
        self.bars = []
        for i, t in enumerate(['PLTR', 'NVDA', 'AMD', 'TSLA', 'META', 'MU', 'AVGO', 'ALAB', 'ARM', 'COIN', 'MSTR']):
            self.bars += bar_lines(t, walk(80 + 30 * i, 40, i), i, vol=2e7)
        self.bars += bar_lines('SMCI', walk(15, 40, 99), 99, vol=2e7)            # under the price floor
        for i, t in enumerate(['CRDO', 'LITE', 'SNDK', 'BE', 'CLS', 'NBIS', 'IREN']):
            self.bars += bar_lines(t, walk(60 + 25 * i, 40, 50 + i), 50 + i, vol=1.5e7)
        self.bars += bar_lines('SOXL', walk(40, 40, 7), 7, vol=5e7)
        self.bars += bar_lines('THIN', walk(300, 12, 8), 8, vol=1e6)              # too few sessions
        self.universe = pd.DataFrame({
            'Ticker': ['CRDO', 'lite ', 'SNDK', 'BE', 'CLS', 'NBIS', 'IREN', 'SOXL', 'THIN', 'CRDO', None, 'NOBARS', 'TXT'],
            'Price': [150.0, 300.5, 120, 45.2, 250.0, 110.0, 60.0, 40.0, 300.0, 151.0, 50.0, 500.0, 'x'],
            'ATR': [9.5, 14.0, 8.0, 4.1, 9.9, 7.5, 5.0, 3.0, 10.0, 9.0, 5.0, 20.0, 5.0],
            'Avg_Volume': [12e6, 5e6, 8e6, 2e7, 3e6, 9e6, 3e7, 9e7, 2e6, 12e6, 1e7, 4e6, 1e7],
            'Market_Cap': [2.5e10, 2.9e10, math.nan, 1e10, 3e10, 2.6e10, 1.5e9, None, 1e10, 2.4e10, 1e10, 9e10, 1e10]})
        self.profile = ('Ticker,Company,Market Cap\nPLTR,"Palantir, Inc",400000000000.0\nNVDA,Nvidia,4.5e12\n'
                        'AMD,AMD,-\nSNDK,Sandisk,1.9e9\nMSTR,Strategy,1_000\nARM,ARM\n,blank,5\nCOIN,Coinbase,7e10\n'
                        'COIN,Coinbase dup,8e10\n\n')

    def test_market(self):
        self.market()
        doc = self.same()
        self.assertTrue(doc['selected'])
        self.assertIn('no room', json.dumps(doc) if len(doc['selected']) == 20 else 'no room')

    def test_params_edits(self):
        self.market()
        sip = dict(model_params.SIP_DEFAULTS)
        for edit in ({'premium_max': 3}, {'premium_min_price': 50, 'premium_min_atr_usd': 2, 'premium_min_dollar_volume': 1e8},
                     {'premium_allowlist': ['IREN', 'ZZZZ'], 'premium_denylist': ['NVDA', 'CRDO']},
                     {'premium_atr_days': 1, 'premium_volume_days': 30}, {'premium_seed': []},
                     {'premium_min_market_cap': 5e10}):
            with self.subTest(edit=edit):
                self.params = {'sip': dict(sip, **edit)}
                for side in ('cpp', 'python'):
                    shutil.rmtree(self.root / side, ignore_errors=True)
                self.same()

    def test_bad_bars_and_empty_inputs(self):
        self.market()
        self.bars += ['not json', '[1, 2]x', '', json.dumps({'k': 'm', 's': 'NVDA', 'd': '2026-10-01', 'c': 1}),
                      json.dumps({'k': 'd', 's': 'NVDA', 'd': '2026-08-01', 'o': 1, 'h': None, 'l': 1, 'c': 1, 'v': 1}),
                      json.dumps({'k': 'd', 's': 'NVDA', 'd': '2026-08-02', 'o': '1', 'h': 'x', 'l': 1, 'c': 1, 'v': 1}),
                      json.dumps({'k': 'd', 's': 'AMD', 'd': '2026-08-03', 'o': 1, 'h': 2, 'l': 0.5, 'c': 1, 'v': True}),
                      json.dumps({'k': 'd', 's': '', 'd': '2026-08-03', 'c': 1})]
        random.Random(3).shuffle(self.bars)
        self.same()
        self.universe, self.profile = None, None
        for side in ('cpp', 'python'):
            shutil.rmtree(self.root / side, ignore_errors=True)
        self.same()

    def test_fuzz(self):
        rng = random.Random(21)
        for case in range(12):
            for side in ('cpp', 'python'):
                shutil.rmtree(self.root / side, ignore_errors=True)
            names = [f'T{i}' for i in range(30)] + ['NVDA', 'AMD', 'PLTR']
            self.bars = []
            for t in names:
                if rng.random() < 0.9:
                    self.bars += bar_lines(t, walk(rng.uniform(5, 600), rng.randint(1, 45), rng.random(), rng.uniform(0.005, 0.08)),
                                           case, vol=rng.uniform(1e5, 5e7))
            self.universe = pd.DataFrame({'Ticker': names, 'Price': [rng.uniform(5, 600) for _ in names],
                                          'ATR': [rng.uniform(0.5, 30) for _ in names],
                                          'Avg_Volume': [rng.uniform(1e5, 5e7) for _ in names],
                                          'Market_Cap': [rng.choice([None, math.nan, rng.uniform(1e8, 1e12)]) for _ in names]})
            self.profile = 'Ticker,Market Cap\n' + ''.join(f'{t},{rng.uniform(1e8, 1e12)!r}\n' for t in names if rng.random() < 0.5)
            self.params = {'sip': dict(model_params.SIP_DEFAULTS, premium_max=rng.randint(1, 25),
                                       premium_min_dollar_volume=rng.choice([1e8, 5e8, 1e9]))}
            with self.subTest(case=case):
                self.same()

    def test_real_snapshot(self):
        data = Path(os.environ.get('OSA_DATA') or '~/osa_data').expanduser()
        from osa_sip.config import Paths
        ready = snapshot.ready(Paths(data))
        prof = sorted((data / 'var' / 'stock_market_data').glob('finvizelite_profile_stock_table_*.csv'))
        if not ready or not prof:
            self.skipTest('no real snapshot / profile table under $OSA_DATA')
        snap = snapshot.load(ready[-1])
        self.universe, self.snap_name = snap.get('universe'), ready[-1].name
        self.profile = prof[-1].read_text(encoding='utf-8')
        cands = pp.candidates_for(pp.params(model_params.SIP_DEFAULTS), self.universe)
        self.bars = []
        for i, t in enumerate(cands):                      # bars made from each name's own screen price
            row = self.universe[self.universe['Ticker'] == t]
            px = float(row['Price'].iloc[0]) if len(row) else 100.0 + i
            self.bars += bar_lines(t, walk(px, 35, i), i, vol=float(row['Avg_Volume'].iloc[0]) if len(row) else 2e7)
        doc = self.same()
        self.assertGreater(len(doc['stocks']), 12)


@unittest.skipUnless(os.access(pc.INPUTS_BINARY, os.X_OK), f"{pc.INPUTS_BINARY} not built")
class Inputs(Parity):
    """osa_premium_inputs (the newest C++ driver run's inputs/universe.csv) against premium_cpp.inputs (the newest
    input snapshot's pickled frame): the same frame on both sides, the same JSON text."""

    def side(self, d):
        from osa_sip import run_inputs
        if self.universe is not None:
            self.seed_side(d)
            run = d / 'var' / 'osa_sip_run_cpp' / 'driver' / self.snap_name
            (run / 'inputs').mkdir(parents=True, exist_ok=True)
            (run / 'out').mkdir(parents=True, exist_ok=True)
            (run / 'out' / 'lists.json').write_text('{}\n')
            run_inputs._frame_csv(self.universe, run / 'inputs' / 'universe.csv')
        if self.params is not None:
            (d / 'var' / 'osa_core_engine' / 'main').mkdir(parents=True, exist_ok=True)
            (d / 'var' / 'osa_core_engine' / 'main' / 'params.json').write_text(json.dumps(self.params))
        env = dict(os.environ, OSAvar=str(d / 'var'), OSA_CORE='', OSA_SIP_ENGINE_CORE='')
        r = subprocess.run([str(pc.INPUTS_BINARY), '--data', str(d)], capture_output=True, text=True, env=env, timeout=120)
        self.assertEqual(r.returncode, 0, r.stderr)
        f = self.root / 'py_inputs.json'
        pc.write_inputs(d, f, env=env)
        return r.stdout, f.read_text()

    def check(self, tag):
        d = self.root / tag
        shutil.rmtree(d, ignore_errors=True)
        c, p = self.side(d)
        self.assertEqual(c, p)
        return json.loads(c)

    def test_inputs_market(self):
        self.market()
        doc = self.check('market')
        self.assertEqual(len(doc['universe']), len(self.universe))

    def test_inputs_params(self):
        self.market()
        for i, edit in enumerate(({'premium_max': 3}, {'premium_allowlist': ['IREN'], 'premium_denylist': ['NVDA']},
                                  {'premium_min_price': 50, 'premium_atr_days': 1})):
            with self.subTest(edit=edit):
                self.params = {'sip': dict(model_params.SIP_DEFAULTS, **edit)}
                self.assertEqual(self.check(f'p{i}')['params']['premium_max'], edit.get('premium_max',
                                 model_params.SIP_DEFAULTS['premium_max']))

    def test_inputs_none(self):
        self.assertIsNone(self.check('none')['universe'])

    def test_inputs_fuzz(self):
        rng = random.Random(5)
        for case in range(6):
            names = [rng.choice(['', ' x', 'abc ', None]) or f'T{i}' for i in range(25)]
            self.universe = pd.DataFrame({'Ticker': names,
                                          'Price': [rng.choice([rng.uniform(1, 900), math.nan, None]) for _ in names],
                                          'ATR': [rng.uniform(0.01, 40) for _ in names],
                                          'Avg_Volume': [float(rng.randint(0, 10 ** 8)) for _ in names],
                                          'Market_Cap': [rng.choice([None, math.nan, rng.uniform(1e6, 4e12)]) for _ in names]})
            with self.subTest(case=case):
                self.check(f'f{case}')

    # the refresh cases of Parity run once, above
    test_market = test_params_edits = test_bad_bars_and_empty_inputs = test_fuzz = test_real_snapshot = None


class Fallback(unittest.TestCase):
    """The wrapper runs the Python job only (11/23/2026: no cpp switch), checked with a fake Python (OSA_PYTHON)
    that only records that it ran and a fake binary that must never run."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.data = self.root / 'data'
        self.mark = self.root / 'python_ran'
        self.fake_py = self.root / 'fake_python'
        self.fake_py.write_text(f'#!/bin/bash\necho "$@" > {self.mark}\nexit 0\n')
        self.fake_py.chmod(0o755)

    def tearDown(self):
        self.tmp.cleanup()

    def run_wrapper(self, env_extra=None, switch=None, binary=None):
        if switch is not None:
            (self.data / 'var' / 'osa_sip_run_cpp').mkdir(parents=True, exist_ok=True)
            (self.data / 'var' / 'osa_sip_run_cpp' / 'premium.public').write_text(switch + '\n')
        env = {k: v for k, v in os.environ.items() if not k.startswith('OSA') and not k.startswith('APCA')}
        env.update(OSA_PUBLIC_REPO=str(REPO), OSAdata=str(self.data), OSA_PYTHON=str(self.fake_py),
                   OSAlogs=str(self.data / 'logs'), OSAvar=str(self.data / 'var'),
                   APCA_API_KEY_ID='test-id', APCA_API_SECRET_KEY='test-secret')   # osa_market_keys.sh: no EPDB read
        if binary is not None:
            env['OSA_SIP_PREMIUM_BIN'] = str(binary)
        env.update(env_extra or {})
        if self.mark.exists():
            self.mark.unlink()
        r = subprocess.run(['bash', str(WRAPPER)], capture_output=True, text=True, env=env, timeout=120)
        return r, self.mark.exists()

    def fake_bin(self, body):
        b = self.root / 'fake_bin'
        b.write_text('#!/bin/bash\n' + body + '\n')
        b.chmod(0o755)
        return b

    def logs(self):
        return ''.join(f.read_text() for f in sorted((self.data / 'logs').glob('osa_sip_premium_list_*.log')))

    def test_default_python(self):
        for sw in (None, 'python', 'nonsense'):
            with self.subTest(switch=sw):
                r, ran = self.run_wrapper(switch=sw, binary=self.fake_bin('exit 0'))
                self.assertTrue(ran)


    def test_cpp_switch_and_env_are_ignored(self):
        mark = self.root / 'cpp_ran'
        b = self.fake_bin(f'touch {mark}; exit 0')
        for env, sw in (({}, 'cpp'), ({'OSA_SIP_PREMIUM': 'cpp'}, None), ({'OSA_SIP_PREMIUM': 'cpp'}, 'cpp')):
            with self.subTest(env=env, switch=sw):
                r, ran = self.run_wrapper(env_extra=env, switch=sw, binary=b)
                self.assertTrue(ran, r.stdout + r.stderr)
                self.assertFalse(mark.exists())


if __name__ == '__main__':
    unittest.main()
