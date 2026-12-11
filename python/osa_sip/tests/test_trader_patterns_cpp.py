# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Parity of the pattern detectors in C++ (cpp/osa_trader/patterns.h, generated patterns_catalog.h; cpp/bin/osa_trader_rules)
with the Python ones (osa_sip/patterns: context, candles, setups, chart, detect, book, bars.resample, signal), which stay
the development versions and the reference: python3 -m unittest tests.test_trader_patterns_cpp (from python/osa_sip).

Real cached 1 minute bars (var/osa_sip/cache/bars1m, read only), cut at random times of their day: the same
pattern_checks items (every field: name, tf, direction, score, levels, time, phase, strength, verdict from copies of the
real edge files, the book levels) on 1m / 2m / 5m frames with several lookbacks (a large one lists every detection of
the day), and the same candle_checks. The book references come from a scratch book_refs.json written by
gen_patterns_catalog.py --refs (never committed).
"""

from __future__ import annotations

import json
import os
import random
import shutil
import subprocess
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

import pandas as pd  # noqa: E402

from osa_sip import bar_cache, mtf_matrix  # noqa: E402
from osa_sip.patterns import signal  # noqa: E402
from tests.test_trader_plan_rules_cpp import BIN, jsonable, run_cpp  # noqa: E402
from tests.test_trader_risk_cpp import canon  # noqa: E402

REAL = Path(os.environ.get('OSA_PATTERNS_REAL_DATA', Path.home() / 'osa_data'))
FILES = int(os.environ.get('OSA_PATTERNS_FILES', '120'))
GEN = PROD_TRADER / 'gen_patterns_catalog.py'


class PatternsParity(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        if not os.access(BIN, os.X_OK):
            raise AssertionError(f"{BIN} is not built: cmake --build cpp/build --target osa_trader_rules")

    def test_header_current(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location('gen_pc', GEN)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        self.assertEqual(mod.text(), (GEN.parent / 'patterns_catalog.h').read_text(),
                         'patterns_catalog.h is stale: run python3 cpp/osa_trader/gen_patterns_catalog.py')

    def test_checks(self):
        root1m = bar_cache.cache_dir(REAL) if hasattr(bar_cache, 'cache_dir') else REAL / 'var' / 'osa_sip' / 'cache' / 'bars1m'
        files = sorted(Path(root1m).glob('*/*.json'))
        if not files:
            self.skipTest('no cached 1 minute bars on this node')
        rnd = random.Random(7)
        files = rnd.sample(files, min(FILES, len(files)))
        bad, n = [], 0
        saved = {k: os.environ.get(k) for k in ('OSA_PATTERNS_DIR', 'OSA_PATTERN_GENERAL_RULES')}
        with tempfile.TemporaryDirectory() as tmp:
            proot = Path(tmp) / 'patterns'
            proot.mkdir()
            for name in ('edge_patterns.json', 'edges.json'):
                if (REAL / 'patterns' / name).exists():
                    shutil.copy(REAL / 'patterns' / name, proot / name)
            subprocess.run([sys.executable, str(GEN), '--refs', tmp], check=True, capture_output=True)
            os.environ['OSA_PATTERNS_DIR'] = str(proot)
            try:
                for k, f in enumerate(files):
                    day, sym = f.parent.name, f.stem
                    rows = bar_cache.read(REAL, day, sym)
                    full = mtf_matrix._rows_frame(rows)
                    if full is None or len(full) < 5:
                        continue
                    os.environ['OSA_PATTERN_GENERAL_RULES'] = 'on' if k % 3 == 0 else 'off'
                    calls, want = [], []
                    for _ in range(4):
                        cut = full.index[rnd.randrange(3, len(full))] + pd.Timedelta(minutes=1)
                        closed = full[full.index + pd.Timedelta(minutes=1) <= cut]
                        tfs = rnd.choice([['1m', '2m', '5m'], ['5m'], ['1m'], ['1m', '5m']])
                        lookback = rnd.choice([2, 3, 100000])
                        pc = rnd.choice([None, float(full['Close'].iloc[0]) * rnd.uniform(0.7, 1.1)])
                        items = signal.pattern_checks(sym, day, bars=closed, tfs=tuple(tfs), lookback=lookback, prev_close=pc, root=proot)
                        try:
                            cc = signal.candle_checks(closed)
                        except Exception as error:  # noqa: BLE001
                            cc = {'raised': str(error)}
                        want.append({'items': jsonable(items), 'candles': cc})
                        calls.append({'until': cut.isoformat(), 'tfs': tfs, 'lookback': lookback, 'prev_close': pc})
                    bars = [[t.isoformat(), r.Open, r.High, r.Low, r.Close, r.Volume] for t, r in zip(full.index, full.itertuples())]
                    env = dict(os.environ)
                    g = run_cpp_env([('patterns.checks', {'ticker': sym, 'day': day, 'bars': bars, 'calls': calls, 'root': str(proot)})], env)[0]
                    n += len(calls)
                    if not g['ok']:
                        bad.append((str(f), 'raised', g.get('error')))
                        continue
                    for c, w, gg in zip(calls, want, g['result']):
                        if canon(w) != canon(gg):
                            bad.append((str(f), c, first_diff(w, gg)))
            finally:
                for k2, v in saved.items():
                    if v is None:
                        os.environ.pop(k2, None)
                    else:
                        os.environ[k2] = v
        print(f"\npattern checks parity: {n} cuts of {len(files)} real bar days, {len(bad)} differences", file=sys.stderr)
        self.assertEqual(len(bad), 0, json.dumps(bad[:3], default=str)[:4000])


def first_diff(w, g):
    out = []

    def walk(u, v, path=''):
        if len(out) > 4:
            return
        if isinstance(u, dict) and isinstance(v, dict):
            if list(u) != list(v):
                out.append((path + '.<keys>', list(u), list(v)))
            for k in u:
                if k in v:
                    walk(u[k], v[k], f"{path}.{k}")
        elif isinstance(u, list) and isinstance(v, list):
            if len(u) != len(v):
                out.append((path + '.<len>', [x.get('name') if isinstance(x, dict) else x for x in u][:12],
                            [x.get('name') if isinstance(x, dict) else x for x in v][:12]))
                return
            for i, (a, b) in enumerate(zip(u, v)):
                walk(a, b, f"{path}[{i}]")
        elif canon(u) != canon(v):
            out.append((path, u, v))
    walk(json.loads(canon(w)), json.loads(canon(g)))
    return out


def run_cpp_env(requests: list, env: dict) -> list:
    text = ''.join(json.dumps({'fn': fn, 'args': jsonable(args)}, allow_nan=True) + '\n' for fn, args in requests)
    r = subprocess.run([str(BIN)], input=text, capture_output=True, text=True, timeout=1800, env=env)
    if r.returncode != 0:
        raise AssertionError(f"osa_trader_rules exited {r.returncode}: {r.stderr[-500:]}")
    return [json.loads(line) for line in r.stdout.splitlines()]


if __name__ == '__main__':
    unittest.main()
