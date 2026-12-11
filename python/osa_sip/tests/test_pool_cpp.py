# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
pool_cpp.py: the day trade bar pool in C++ (osa_sip_run --stage pool) in a live-shaped run.

  - mode(): OSA_SIP_POOL, then the pool.<core> file, else python; a bad value is ignored;
  - compare(): order and membership;
  - a live-shaped run (no snap, the recorder on) on a recorded production snapshot with pool = cpp: the C++ pool
    publishes first (inputs_ready is called before the Python analysis), the snapshot it writes holds exactly the
    pool's intraday requests, the Python check matches (pool_parity.jsonl); a wrong C++ pool sets pool_fallback and
    rewrites the snapshot with every bar Python read. Skipped without the binary or a recorded snapshot;
  - the regular session (11/09 09:30-09:40): today's daily bar moves between two downloads, so the Python check must
    read the daily bars the C++ pool read (RecordingProvider.hold), not a second download: a provider whose today's
    bar changes on every request, one request per symbol and the pools match.
"""

import datetime
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from osa_sip import pipeline, pool_cpp, run_parity, runner, snapshot  # noqa: E402
from osa_sip.config import Paths, Settings  # noqa: E402

REAL = Path(os.environ.get('OSA_POOL_TEST_DATA', os.path.expanduser('~/osa_data')))
STAMPS = [s for s in os.environ.get('OSA_POOL_TEST_STAMPS', '').split(',') if s]


def recorded(n=3):
    root = REAL / 'screeners' / 'sip' / 'reports' / 'archive' / 'inputs'
    if not root.is_dir():
        return []
    folders = sorted(f for f in root.iterdir() if (f / 'READY').exists())
    if STAMPS:
        return [f for f in folders if f.name in STAMPS]
    # one pre-market, one regular and one after-hours run when there are
    out = []
    for hhmm in ('0700', '1100', '1700'):
        f = next((f for f in reversed(folders) if f.name[9:13] >= hhmm), None)
        if f is not None and f not in out:
            out.append(f)
    return out[:n]


class Mode(unittest.TestCase):
    def test_order(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = Paths(Path(tmp))
            self.assertEqual(pool_cpp.mode(paths, env={})[0], 'python')
            f = Path(tmp) / 'var' / 'osa_sip_run_cpp' / 'pool.public'
            f.parent.mkdir(parents=True)
            f.write_text('cpp\n')
            self.assertEqual(pool_cpp.mode(paths, env={})[0], 'cpp')
            f.write_text('fast\n')
            self.assertEqual(pool_cpp.mode(paths, env={})[0], 'python')
            self.assertEqual(pool_cpp.mode(paths, env={'OSA_SIP_POOL': 'shadow'}), ('shadow', 'OSA_SIP_POOL'))

    def test_hold_answers_the_record(self):
        calls = []

        class Moving:
            def history(self, symbol, period, interval, prepost=False):
                calls.append(symbol)
                if symbol == 'BAD':
                    raise ValueError('no bars')
                return {'n': len(calls)}
        rec = snapshot.RecordingProvider(Moving())
        self.assertFalse(rec.hold('A', '1y', '1d'))            # nothing recorded yet: nothing held
        first = rec.history('A', '1y', '1d')
        self.assertTrue(rec.hold('A', '1y', '1d'))
        self.assertEqual(rec.history('A', '1y', '1d'), first)  # the recorded answer, not a second request
        self.assertEqual(calls, ['A'])
        self.assertEqual(rec.history('A', '1y', '5m'), {'n': 2})   # another key still asks
        with self.assertRaises(ValueError):
            rec.history('BAD', '1y', '1d')
        rec.hold('BAD', '1y', '1d')
        with self.assertRaises(ValueError):
            rec.history('BAD', '1y', '1d')
        self.assertEqual(calls.count('BAD'), 1)

    def test_compare(self):
        self.assertTrue(pool_cpp.compare({'pool': ['A', 'B']}, ['A', 'B'])['match'])
        r = pool_cpp.compare({'pool': ['B', 'A']}, ['A', 'B'])
        self.assertFalse(r['match'])
        self.assertTrue(r['order_only'])
        r = pool_cpp.compare({'pool': ['A']}, ['A', 'C'])
        self.assertEqual((r['python_only'], r['cpp_only']), (['C'], []))


class LiveRun(unittest.TestCase):
    """A live-shaped run (no snap, the recorder on, pool = cpp) on a recorded snapshot."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='pool_cpp_test_'))
        self.env = {'OSA_REGRESSION': 'off', 'OSA_UPLOAD': '0', 'OSA_SIP_POOL': 'cpp', 'OSA_SIP_ENGINE': 'off',
                    'OSA_SIP_CACHE': 'off', 'OSA_CORE_MAIN_DATA': str(self.tmp / 'data')}
        self.patch = mock.patch.dict(os.environ, self.env)
        self.patch.start()

    def tearDown(self):
        self.patch.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def live_run(self, folder: Path, wrong_pool=False, provider=None):
        import dataclasses
        snap = snapshot.load(folder)
        known = {f.name for f in dataclasses.fields(Settings)}
        settings = Settings(**{k: v for k, v in (snap.get('settings') or {}).items() if k in known})
        settings.charts = False
        paths = Paths(self.tmp / 'data')
        shadow = runner.ShadowPaths(paths, runner.root(paths=paths) / 'python')
        seen = {}

        def ready(res):
            seen['called_with_results'] = res.results is not None and not getattr(res.results, 'empty', True)
            seen['snapshot'] = res.snapshot
            return 'stop'
        real_compute = pool_cpp.compute

        def compute(*a, **kw):
            got = real_compute(*a, **kw)
            if wrong_pool and 'pool' in got:
                got['pool'] = got['pool'][:-1]
                got['requests'] = got['requests'][:-1]
            return got
        provider = provider(snap) if provider is not None else snapshot.SnapshotProvider(snap)
        with runner._held_now(snap['now']), \
                mock.patch.object(pipeline, 'build_universe', lambda *a, **k: snap['universe']), \
                mock.patch.object(pipeline, 'session_gainers', lambda *a, **k: snap['gainers']), \
                mock.patch.object(pipeline, 'read_news_hot', lambda *a, **k: list(snap.get('news_hot') or [])), \
                mock.patch.object(pipeline, 'read_picks', lambda *a, **k: list(snap.get('picks') or [])), \
                mock.patch.object(pool_cpp, 'compute', compute):
            result = pipeline.run(list(snap.get('tickers') or []), settings, shadow, provider, snap['now'],
                                  inputs_ready=ready)
        lines = (paths.root / 'var' / 'osa_sip_run_cpp' / pool_cpp.PARITY_FILE).read_text().splitlines()
        return snap, result, seen, json.loads(lines[-1])


@unittest.skipUnless(run_parity.BINARY.exists(), 'osa_prod not built (osa_sip_run)')
@unittest.skipUnless(recorded(), 'no recorded production snapshot')
class LiveShaped(LiveRun):
    def test_cpp_pool_publishes_first_and_matches(self):
        for folder in recorded():
            with self.subTest(stamp=folder.name):
                snap, result, seen, rec = self.live_run(folder)
                self.assertTrue('cpp' in rec and 'error' not in rec['cpp'], rec)
                self.assertFalse(seen['called_with_results'])          # published before the Python analysis
                self.assertTrue(rec['check']['match'], rec)
                self.assertIsNone(result.pool_fallback)
                written = snapshot.load(seen['snapshot'])
                self.assertEqual(sorted(run_parity.recorded_intraday(written)), sorted(rec['cpp']['requests']))
                shutil.rmtree(self.tmp / 'data', ignore_errors=True)

    def test_wrong_pool_falls_back(self):
        folder = recorded()[0]
        snap, result, seen, rec = self.live_run(folder, wrong_pool=True)
        if not rec['check'].get('python'):
            self.skipTest('empty pool')
        self.assertFalse(rec['check']['match'])
        self.assertIsNotNone(result.pool_fallback)
        again = snapshot.load(result.pool_fallback)
        self.assertGreater(len(run_parity.recorded_intraday(again)), len(rec['cpp']['requests']))


class MovingDaily(snapshot.SnapshotProvider):
    """A regular-session provider: each request of a daily frame after the first gets today's bar moved (a later
    download's Close, High and Volume), as a live provider answers 20-30 s later after the open."""

    def __init__(self, snap):
        super().__init__(snap)
        self.daily = {}

    def _moved(self, symbol, df):
        n = self.daily[symbol] = self.daily.get(symbol, 0) + 1
        if n == 1 or df is None or getattr(df, 'empty', True):
            return df
        df = df.copy()
        last = df.index[-1]
        for col, k in (('Close', 1.0 + 0.15 * (hash(symbol) % 7 - 3)), ('Volume', 4.0)):
            if col in df.columns:
                df.loc[last, col] = df.loc[last, col] * k
        if 'High' in df.columns and 'Close' in df.columns:
            df.loc[last, 'High'] = max(df.loc[last, 'High'], df.loc[last, 'Close'])
        if 'Low' in df.columns and 'Close' in df.columns:
            df.loc[last, 'Low'] = min(df.loc[last, 'Low'], df.loc[last, 'Close'])
        return df

    def history(self, symbol, period, interval, prepost=False):
        df = super().history(symbol, period, interval, prepost=prepost)
        return self._moved(symbol, df) if interval == '1d' else df

    def history_many(self, symbols, period=None, interval='1d', start=None, chunk=40, prepost=False):
        out = super().history_many(symbols, period=period, interval=interval, start=start, chunk=chunk, prepost=prepost)
        return {s: self._moved(s, df) for s, df in out.items()} if interval == '1d' else out


def regular_recorded():
    """A recorded regular-session snapshot (OSA_POOL_TEST_STAMPS picks one), the latest one by default."""
    root = REAL / 'screeners' / 'sip' / 'reports' / 'archive' / 'inputs'
    if not root.is_dir():
        return None
    for f in sorted((f for f in root.iterdir() if (f / 'READY').exists()), reverse=True):
        if STAMPS and f.name not in STAMPS:
            continue
        try:
            if json.loads((f / 'manifest.json').read_text()).get('phase') == 'regular':
                return f
        except (OSError, ValueError):
            continue
    return None


@unittest.skipUnless(run_parity.BINARY.exists(), 'osa_prod not built (osa_sip_run)')
@unittest.skipUnless(regular_recorded(), 'no recorded regular-session snapshot')
class RegularSession(LiveRun):
    def test_moving_daily_bar_same_pool(self):
        made = []

        def moving(snap):
            made.append(MovingDaily(snap))
            return made[-1]
        snap, result, seen, rec = self.live_run(regular_recorded(), provider=moving)
        self.assertEqual(snap['phase'], 'regular')
        self.assertTrue('cpp' in rec and 'error' not in rec['cpp'], rec)
        again = {s: n for s, n in made[0].daily.items() if n > 1}
        self.assertEqual(again, {}, 'daily bars requested again after the C++ pool read them')
        self.assertTrue(rec['check']['match'], rec['check'])
        self.assertIsNone(result.pool_fallback)


if __name__ == '__main__':
    unittest.main()
