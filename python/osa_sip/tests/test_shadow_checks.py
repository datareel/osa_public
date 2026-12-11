# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
shadow_checks.py: the Python checks beside the C++ SIP parts, each with an off switch (design rule 11/09 "all python
shadows are off"); every C++ error, timeout or missing binary still falls back to Python.

    python3 -m unittest tests.test_shadow_checks        (from python/osa_sip)

  switch    default on, the file turns it off, the environment wins; osa_ctl rows are INFO
  pool      check off: a C++ pool that published (shadow parked) skips analyze_ticker / daytrade.build / the
            pool_parity line, the rows come from the C++ published sip_candidates.csv; the Python check still
            runs on a C++ pool error, a failed C++ publish, unreadable C++ rows, or with the check on
  finviz    a whole production run (cli.production_cpp) of a recorded snapshot with every check off still writes the
            Finviz check, with the same lines as the run with the checks on (shadows_off_check)
  inputs    diff off: no diff, no inputs_parity line, the C++ folder still published; a failed C++ gather = Python
  regime    check off: the C++ record alone; C++ error / missing binary = the Python record; same file as checked
  fit       osa_sip_regression.sh with fit_check.off: one C++ live fit (no shadow fit, no Python compare), the same
            corrections as the gate; a failed / timed-out C++ fit = the Python fit (FALLBACK)
"""

import datetime
import json
import os
import shutil
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

from osa_sip import inputs_cpp, market_regime, pipeline, pool_cpp, run_parity, shadow_checks, snapshot  # noqa: E402
from osa_sip.config import Paths  # noqa: E402

import test_pool_cpp  # noqa: E402  (the live-shaped run on a recorded snapshot)
from osa_sip import prod_bin  # noqa: E402


class Switch(unittest.TestCase):
    def test_order(self):
        with tempfile.TemporaryDirectory() as tmp:
            for name in shadow_checks.SWITCHES:
                self.assertEqual(shadow_checks.check(name, tmp, env={}), ('on', 'default'))
                f = shadow_checks.switch_file(name, tmp)
                f.parent.mkdir(parents=True, exist_ok=True)
                f.touch()
                self.assertEqual(shadow_checks.check(name, tmp, env={})[0], 'off')
                var = shadow_checks.SWITCHES[name][0]
                self.assertEqual(shadow_checks.check(name, tmp, env={var: 'on'}), ('on', var))
                f.unlink()
                self.assertEqual(shadow_checks.check(name, tmp, env={var: 'off'}), ('off', var))
            self.assertEqual(shadow_checks.switch_file('fit', tmp),
                             Path(tmp) / 'var' / 'osa_regression_cpp' / 'fit_check.off')
            self.assertEqual(shadow_checks.switch_file('pool', tmp),
                             Path(tmp) / 'var' / 'osa_sip_run_cpp' / 'pool_check.off')

    def test_status_rows_are_info(self):
        with tempfile.TemporaryDirectory() as tmp:
            shadow_checks.switch_file('pool', tmp).parent.mkdir(parents=True)
            shadow_checks.switch_file('pool', tmp).touch()
            with mock.patch.dict(os.environ, {}, clear=False):
                for k in [v[0] for v in shadow_checks.SWITCHES.values()]:
                    os.environ.pop(k, None)
                rows = shadow_checks.status_rows(tmp)
            self.assertEqual({r[0] for r in rows}, {'INFO'})
            self.assertIn('check off (switch pool_check.off)', rows[0][1])
            self.assertTrue(rows[1][1].endswith(': on'))


# ------------------------------------------------------------------ pool
@unittest.skipUnless(run_parity.BINARY.exists(), 'osa_prod not built (osa_sip_run)')
@unittest.skipUnless(test_pool_cpp.recorded(), 'no recorded production snapshot')
class PoolCheck(test_pool_cpp.LiveRun):
    """A live-shaped run (pool = cpp) with the pool check off. ready() stands in for the C++ publish: it writes the
    published candidates file (the internal twin) the way osa_sip_run does, and says 'stop' (shadow parked)."""

    def run_off(self, publish='ok', compute=None, check='off'):
        os.environ['OSA_SIP_POOL_CHECK'] = check
        os.environ['OSA_SIP_POOL_TIMEOUT'] = '120'     # a loaded test box: only the timeout test times out
        folder = test_pool_cpp.recorded()[0]
        snap = snapshot.load(folder)
        calls = {'analyze': 0}
        real_analyze = pipeline.analyze_ticker

        def analyze(*a, **k):
            calls['analyze'] += 1
            return real_analyze(*a, **k)
        work = self.tmp / 'cpp_work'
        (work / 'out').mkdir(parents=True)
        (work / 'out' / 'failed.json').write_text(json.dumps({'ZZZZ': 'no bars'}))
        paths = Paths(self.tmp / 'data')

        def ready(res):
            res.cpp_work = work
            if publish == 'failed':
                return None                 # the C++ publish failed: the Python run goes on (fallback pending)
            if publish == 'ok':
                from osa_sip.storage import atomic_write_csv
                import pandas as pd
                atomic_write_csv(pd.DataFrame({'Ticker': ['AAA', 'BBB'], 'SIP_Score': [61.5, 40.0],
                                               'News_Rating': ['up_lot', 'down_lot']}),
                                 paths.reports / 'sip_candidates.csv')
            return 'stop'
        patches = [mock.patch.object(pipeline, 'analyze_ticker', analyze)]
        if compute is not None:
            patches.append(mock.patch.object(pool_cpp, 'compute', compute))
        for p in patches:
            p.start()
        try:
            import dataclasses
            from osa_sip import runner
            from osa_sip.config import Settings
            known = {f.name for f in dataclasses.fields(Settings)}
            settings = Settings(**{k: v for k, v in (snap.get('settings') or {}).items() if k in known})
            settings.charts = False
            shadow = runner.ShadowPaths(paths, runner.root(paths=paths) / 'python')
            with runner._held_now(snap['now']), \
                    mock.patch.object(pipeline, 'build_universe', lambda *a, **k: snap['universe']), \
                    mock.patch.object(pipeline, 'session_gainers', lambda *a, **k: snap['gainers']), \
                    mock.patch.object(pipeline, 'read_news_hot', lambda *a, **k: list(snap.get('news_hot') or [])), \
                    mock.patch.object(pipeline, 'read_picks', lambda *a, **k: list(snap.get('picks') or [])):
                result = pipeline.run(list(snap.get('tickers') or []), settings, shadow, snapshot.SnapshotProvider(snap),
                                      snap['now'], inputs_ready=ready)
        finally:
            for p in patches:
                p.stop()
        parity = paths.root / 'var' / 'osa_sip_run_cpp' / pool_cpp.PARITY_FILE
        lines = parity.read_text().splitlines() if parity.exists() else []
        return result, calls, lines

    def test_off_skips_the_python_check(self):
        result, calls, lines = self.run_off()
        self.assertEqual(calls['analyze'], 0)
        self.assertEqual(lines, [])                             # no pool_parity line
        self.assertEqual(list(result.results['Ticker']), ['AAA', 'BBB'])
        self.assertEqual(result.failed, {'ZZZZ': 'no bars'})
        self.assertEqual(result.pool_check['ran'], 'off')
        self.assertIsNone(result.pool_fallback)

    def test_on_still_checks(self):
        result, calls, lines = self.run_off(check='on')
        self.assertGreater(calls['analyze'], 0)
        self.assertEqual(len(lines), 1)
        self.assertTrue(json.loads(lines[0])['check']['match'])

    def test_cpp_pool_error_runs_python(self):
        result, calls, lines = self.run_off(compute=lambda *a, **k: {'error': 'osa_sip_run --stage pool: exit 2',
                                                                      'sec': 0.1})
        self.assertGreater(calls['analyze'], 0)               # the Python path (no C++ publish at all)
        self.assertFalse(result.results.empty)
        self.assertNotEqual(getattr(result, 'pool_check', {}).get('ran'), 'off')

    def test_cpp_pool_timeout_runs_python(self):
        real = pool_cpp.compute
        slow = self.tmp / 'slow_osa_sip_run'
        slow.write_text('#!/bin/bash\nsleep 30\n')
        slow.chmod(0o755)
        got = {}

        def compute(*a, **k):
            got.update(real(*a, **{**k, 'binary': slow, 'timeout': 2.0}))
            return got
        result, calls, lines = self.run_off(compute=compute)
        self.assertIn('TimeoutExpired', got.get('error', ''))
        self.assertGreater(calls['analyze'], 0)
        self.assertFalse(result.results.empty)

    def test_failed_cpp_publish_runs_python(self):
        result, calls, lines = self.run_off(publish='failed')
        self.assertGreater(calls['analyze'], 0)
        self.assertIn('C++ publish failed', result.pool_check['ran'])
        self.assertEqual(len(lines), 1)                         # the check ran and recorded

    def test_unreadable_cpp_rows_run_python(self):
        result, calls, lines = self.run_off(publish='nothing')
        self.assertGreater(calls['analyze'], 0)
        self.assertIn('not readable', getattr(result, 'pool_check', {}).get('ran', ''), 'the C++ pool did not publish')


@unittest.skipUnless(run_parity.BINARY.exists() and inputs_cpp.available(), 'cpp/bin osa_sip_run / osa_sip_inputs not built')
@unittest.skipUnless(test_pool_cpp.recorded(), 'no recorded production snapshot')
class FinvizCheckOff(unittest.TestCase):
    """A whole production run of a recorded snapshot, checks on vs off: the Finviz check still runs with the checks
    off (fed the C++ published rows) and writes the same lines; every published file is the same."""

    def test_finviz_check_runs_and_matches(self):
        from osa_sip import shadows_off_check
        folder = test_pool_cpp.recorded()[-1]
        tmp = Path(tempfile.mkdtemp(prefix='shadows_off_test_'))
        try:
            rec = shadows_off_check.check_one(folder, test_pool_cpp.REAL.resolve(), tmp, inputs='python')
            self.assertTrue(rec['match'], {k: v for k, v in rec.items() if k not in ('on', 'off')})
            self.assertEqual(rec['off']['checks']['pool']['ran'], 'off')
            fv = sorted((tmp / 'off' / 'data' / 'screeners' / 'sip' / 'validation' / 'finviz_check').glob('*.jsonl'))
            self.assertTrue(fv, 'no Finviz check written with the checks off')
            self.assertTrue(fv[0].read_text().strip())
            self.assertEqual(fv[0].read_bytes(), (tmp / 'on' / fv[0].relative_to(tmp / 'off')).read_bytes())
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


# ------------------------------------------------------------------ inputs
class InputsDiff(unittest.TestCase):
    def gather(self, root, mode='cpp', error=''):
        out = root / 'inputs_shadow' / '20261109_120000'
        out.mkdir(parents=True)
        py = root / 'py'
        py.mkdir()
        g = types.SimpleNamespace(mode=mode, why='test', stamp='20261109_120000', root=root, py_folder=py, out=out,
                                  python_sec=1.0, sec=0.5, summary={}, error=error, published_from='cpp',
                                  env={'OSA_SIP_INPUTS_DIFF': 'off'})
        g.wait = lambda: not error
        return g

    def test_off_no_diff_no_record(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / 'var' / 'osa_sip_run_cpp'
            g = self.gather(root)
            with mock.patch.object(inputs_cpp, 'diff_folders', side_effect=AssertionError('diffed')):
                rec = inputs_cpp.finish(g)
            self.assertEqual(rec['diff'], 'off')
            self.assertEqual(rec['published_from'], 'cpp')
            self.assertFalse((root / 'inputs_parity.jsonl').exists())
            self.assertEqual(inputs_cpp.folder_for_publish(g, g.py_folder), g.out)

    def test_on_diffs(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / 'var' / 'osa_sip_run_cpp'
            g = self.gather(root)
            g.env = {'OSA_SIP_INPUTS_DIFF': 'on'}
            with mock.patch.object(inputs_cpp, 'diff_folders', return_value={'meta.json': {'match': True}}):
                rec = inputs_cpp.finish(g)
            self.assertNotIn('diff', rec)
            self.assertEqual(len((root / 'inputs_parity.jsonl').read_text().splitlines()), 1)

    def test_switch_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / 'var' / 'osa_sip_run_cpp'
            g = self.gather(root)
            g.env = {}
            (root / 'inputs_diff.off').touch()
            with mock.patch.dict(os.environ, {}), \
                    mock.patch.object(inputs_cpp, 'diff_folders', side_effect=AssertionError('diffed')):
                os.environ.pop('OSA_SIP_INPUTS_DIFF', None)
                self.assertEqual(inputs_cpp.finish(g)['diff'], 'off')

    def test_failed_gather_publishes_python(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / 'var' / 'osa_sip_run_cpp'
            g = self.gather(root, error='exit 2: boom')
            self.assertEqual(inputs_cpp.folder_for_publish(g, g.py_folder), g.py_folder)
            rec = inputs_cpp.finish(g)
            self.assertEqual(rec['error'], 'exit 2: boom')
            self.assertEqual(rec['published_from'], 'python')


# ------------------------------------------------------------------ regime
REGIME = {'version': 1, 'symbol': 'SPY', 'computed_state': 'bull', 'drawdown_pct': 1.5, 'high_close': 600.0,
          'high_date': '2026-11-02', 'last_close': 591.0, 'last_date': '2026-11-06', 'last_source': 'daily close',
          'sma50': 580.0, 'sma200': 550.0, 'since': '2026-05-01', 'since_exact': True, 'sessions': 504,
          'high_sessions': 504, 'correction_drawdown_pct': 10.0, 'bear_drawdown_pct': 20.0,
          'generated': '2026-11-06T20:30:00-05:00', 'override': 'auto', 'state': 'bull'}


class Regime(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='regime_test_'))
        market_regime.write(dict(REGIME), self.tmp)
        self.now = datetime.datetime(2026, 11, 9, 10, 0)
        bars = self.tmp / 'var' / 'osa_sip' / 'cache' / 'bars1m' / '2026-11-09'
        bars.mkdir(parents=True)
        t = self.now.astimezone().astimezone(datetime.timezone.utc).isoformat().replace('+00:00', 'Z')
        (bars / 'SPY.json').write_text(json.dumps([{'t': t, 'c': 585.0}]))
        self.env = mock.patch.dict(os.environ, {'OSA_REGIME_ENGINE': 'cpp', 'OSA_REGIME_CHECK': 'off'})
        self.env.start()
        os.environ.pop('OSAvar', None)
        market_regime.LAST_CHECK.clear()

    def tearDown(self):
        self.env.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def lines(self):
        return [json.loads(x) for x in (market_regime.folder(self.tmp) / 'parity.jsonl').read_text().splitlines()]

    def test_cpp_only_skips_python(self):
        cpp = dict(REGIME, last_close=585.0, last_source='live x')
        with mock.patch.object(market_regime, '_run_cpp', return_value=cpp), \
                mock.patch.object(market_regime, '_for_run_python', side_effect=AssertionError('python ran')):
            rec = market_regime.for_run(self.tmp, self.now)
        self.assertEqual(rec, cpp)
        self.assertEqual(market_regime.read(self.tmp)['last_close'], 585.0)     # written back (a live price)
        self.assertEqual(self.lines()[-1]['check'], 'off')
        self.assertEqual(self.lines()[-1]['published'], 'cpp')
        self.assertEqual(market_regime.LAST_CHECK['for-run'], 'cpp only (check off)')

    def test_cpp_error_falls_back(self):
        with mock.patch.object(market_regime, '_run_cpp', side_effect=RuntimeError('osa_market_regime exit 2')):
            rec = market_regime.for_run(self.tmp, self.now)
        self.assertEqual(rec['last_close'], 585.0)                          # the Python record, moved
        self.assertEqual(self.lines()[-1]['published'], 'python')
        self.assertIn('exit 2', self.lines()[-1]['error'])

    def test_missing_binary_falls_back(self):
        with mock.patch.object(market_regime, 'cpp_binary', return_value=self.tmp / 'nope'):
            rec = market_regime.for_run(self.tmp, self.now)
        self.assertEqual(rec['last_close'], 585.0)
        self.assertIn('not built', self.lines()[-1]['error'])

    def test_on_still_compares(self):
        os.environ['OSA_REGIME_CHECK'] = 'on'
        with mock.patch.object(market_regime, '_run_cpp', return_value={'other': 1}):
            rec = market_regime.for_run(self.tmp, self.now)
        self.assertEqual(rec['last_close'], 585.0)                          # differs: the Python record
        self.assertFalse(self.lines()[-1]['match'])

    @staticmethod
    def when(rec):
        # the staleness check's day (refresh: a last bar older than MAX_BAR_AGE_DAYS is refused): the day after the
        # record's last bar, so these fixed records stay fresh whatever day the suite runs
        d = datetime.date.fromisoformat(rec['last_date']) + datetime.timedelta(days=1)
        return datetime.datetime(d.year, d.month, d.day, 10, 0).astimezone()

    def test_refresh_cpp_only_and_fallback(self):
        bars = self.tmp / 'bars.jsonl'
        # 220 weekday closes up to 2026-10-28 (the refresh refuses fewer than 200 sessions)
        days = [datetime.date(2026, 10, 28) - datetime.timedelta(days=i) for i in range(320)]
        days = sorted(d for d in days if d.weekday() < 5)[-220:]
        bars.write_text('\n'.join(json.dumps({'k': 'd', 's': 'SPY', 'd': d.isoformat(), 'c': 300.0 + i})
                                  for i, d in enumerate(days)) + '\n')
        with mock.patch.object(market_regime, '_run_cpp', return_value=dict(REGIME, generated='g')), \
                mock.patch.object(market_regime, 'compute', side_effect=AssertionError('python ran')):
            self.assertEqual(market_regime.refresh(self.tmp, bars, now=self.when(REGIME))['generated'], 'g')
        with mock.patch.object(market_regime, '_run_cpp', side_effect=RuntimeError('boom')):
            rec = market_regime.refresh(self.tmp, bars, now=datetime.datetime(2026, 10, 29, 10, 0).astimezone())
        self.assertEqual(rec['last_close'], 519.0)
        self.assertEqual(self.lines()[-1]['published'], 'python')

    @unittest.skipUnless(os.access(market_regime.cpp_binary(), os.X_OK), 'osa_prod not built (osa_market_regime)')
    def test_real_binary_same_file_on_and_off(self):
        out = {}
        for check in ('on', 'off'):
            d = self.tmp / check
            market_regime.write(dict(REGIME), d)
            shutil.copytree(self.tmp / 'var' / 'osa_sip', d / 'var' / 'osa_sip')
            os.environ['OSA_REGIME_CHECK'] = check
            rec = market_regime.for_run(d, self.now)
            out[check] = (rec, (market_regime.folder(d) / 'regime.json').read_bytes())
        self.assertEqual(out['on'], out['off'])
        self.assertTrue(json.loads((market_regime.folder(self.tmp / 'on') / 'parity.jsonl').read_text()
                                   .splitlines()[-1])['match'])


# ------------------------------------------------------------------ regression fit
try:
    import test_regression_cpp as trc
except Exception:           # noqa: BLE001
    trc = None


@unittest.skipUnless(trc is not None and os.access(trc.BIN, os.X_OK), 'osa_prod not built (osa_regression_fit)')
class FitCheck(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_off_binary_byte_for_byte(self):
        """--live directly = the gate's shadow fit then --live --from-snapshot, at one time, byte for byte."""
        from osa_sip.regression import cpp_shadow, store
        for model in ('sip', 'sip_trader'):
            a = trc.make_data(self.root / f'a_{model}', 22)
            b = trc.make_data(self.root / f'b_{model}', 22)
            trc.run('--model', model, '--data', a, '--now', trc.NOW)
            trc.run('--model', model, '--data', a, '--live', '--from-snapshot', cpp_shadow.shadow_dir(model, a) / 'snapshot',
                    '--now', trc.NOW)
            trc.run('--model', model, '--data', b, '--live', '--now', trc.NOW)
            self.assertEqual(store.corrections_file(model, a).read_bytes(), store.corrections_file(model, b).read_bytes())

if __name__ == '__main__':
    unittest.main()
