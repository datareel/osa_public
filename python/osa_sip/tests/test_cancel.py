# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Cooperative cancel (osa_sip/cancel.py): a stop (SIGINT / SIGTERM) ends a SIP run or a validation at its next safe
point within seconds, writing no partial outputs. python3 -m unittest tests.test_cancel (from python/osa_sip).
Offline: fake market data, a temp data folder.
"""

import datetime
import os
import signal
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

from osa_sip import cancel, cli, datacache, engine, pipeline, storage, validate  # noqa: E402
from osa_sip.config import Paths  # noqa: E402
import fakes  # noqa: E402
from test_osa_sip import fake_finviz  # noqa: E402


class SlowProvider(fakes.FakeProvider):
    """Each daily download takes 0.2 s (a real one waits on the network)."""

    def history(self, symbol, period, interval, prepost=False):
        time.sleep(0.2)
        return super().history(symbol, period, interval, prepost)


def run(data, provider):
    fake_finviz(data, '')
    return cli.main(['--no-tech-gate', '--data-dir', str(data), '--request-delay', '0', '--log-level', 'ERROR',
                     '--finviz-sleep', '0', '--finviz-retry-wait', '0'], provider=provider)


class CancelTests(unittest.TestCase):
    def setUp(self):
        cancel.clear()
        self.tmp = tempfile.TemporaryDirectory()
        self.data = Path(self.tmp.name)
        self.paths = Paths(self.data)
        self.old = {s: signal.getsignal(s) for s in (signal.SIGINT, signal.SIGTERM)}

    def tearDown(self):
        cancel.clear()
        for s, h in self.old.items():
            signal.signal(s, h)
        self.tmp.cleanup()

    def outputs(self):
        return [p for p in (self.paths.reports / 'sip_daytrade_top10.csv', self.paths.reports / 'sip_report.html',
                            storage.full_path(self.paths.reports / 'sip_candidates.csv')) if p.exists()]

    def test_a_signal_mid_run_stops_it_within_seconds_and_writes_nothing(self):
        threading.Timer(0.5, os.kill, (os.getpid(), signal.SIGINT)).start()
        t0 = time.time()
        rc = run(self.data, SlowProvider())
        took = time.time() - t0
        self.assertEqual(rc, cli.EXIT_CANCELLED)
        self.assertLess(took, 5.0)
        self.assertEqual(self.outputs(), [])

    def test_the_flag_set_between_tickers(self):
        provider = fakes.FakeProvider()
        real = provider.history

        def history(symbol, *a, **kw):
            if len(provider.calls) == 2:
                cancel.request()          # what the signal handler does
            return real(symbol, *a, **kw)
        provider.history = history
        self.assertEqual(run(self.data, provider), cli.EXIT_CANCELLED)
        self.assertLessEqual(len(provider.calls), 3)
        self.assertEqual(self.outputs(), [])

    def test_download_workers_look_at_the_flag(self):
        got = []

        class P(fakes.FakeProvider):
            def history(self, symbol, *a, **kw):
                got.append(symbol)
                if len(got) == 2:
                    cancel.request()
                time.sleep(0.05)
                return super().history(symbol, *a, **kw)
        pre = datacache.Prefetched(P(), workers=2)
        pre.prefetch([f"S{i}" for i in range(40)], '1y', '1d')
        self.assertLess(len(got), 8)              # the workers stopped fetching

    def test_a_run_without_a_stop_is_unchanged(self):
        self.assertIn(run(self.data, fakes.FakeProvider()), (cli.EXIT_OK, cli.EXIT_PARTIAL))
        self.assertTrue(self.outputs())

    def test_validation_stops_between_picks(self):
        cancel.request()
        with tempfile.TemporaryDirectory() as tmp:
            paths = Paths(Path(tmp))
            paths.create()
            import pandas as pd
            pd.DataFrame([{'Ticker': 'RUN', 'Session_Day': '2026-10-29'}]).to_csv(
                paths.reports / 'sip_daytrade_top10.csv', index=False)
            with self.assertRaises(cancel.Cancelled):
                orig = validate.find_list_for_day
                validate.find_list_for_day = lambda p, d: pd.DataFrame([{'Ticker': 'RUN'}])
                try:
                    validate.validate_day(paths, fakes.FakeProvider(), datetime.date(2026, 10, 29))
                finally:
                    validate.find_list_for_day = orig


class LazyEngineRows(dict):
    """The resident engine's rows (engine.read_rows) for the fake market data, made on demand with engine.python_row
    (the reference the C++ evaluator matches), so the bridge has a row for every ticker without the C++ build."""

    def get(self, symbol, default=None):
        if symbol not in self:
            from osa_sip.catalysts import get_catalysts
            from osa_sip.config import Settings
            if symbol in ('BAD', 'TINY', 'NODATA'):
                return default
            t = fakes.FakeTicker(symbol)
            news, _ = get_catalysts(t, 'America/New_York', Settings().news_days, 0, analyst=False, calendar=False)
            self[symbol] = dict(engine.python_row(symbol, fakes.fake_history(symbol), t.info, news, Settings()),
                                Engine_Core='main')
        return dict.get(self, symbol, default)


class EngineBridgeCancelTests(unittest.TestCase):
    """The cancel checks cover the engine path (OSA_SIP_ENGINE shadow / use, engine.Bridge): a stop between tickers
    whose rows come from the engine ends the run like any other, and a stopped run writes no parity report
    (screeners/sip/engine/engine_parity_*.json), no params file of the engine and none of the run's outputs."""

    def setUp(self):
        cancel.clear()
        self.tmp = tempfile.TemporaryDirectory()
        self.data = Path(self.tmp.name) / 'data'
        self.var = Path(self.tmp.name) / 'var'
        self.paths = Paths(self.data)
        self.eng = Path(self.tmp.name) / 'dev' / 'var' / 'osa_core_engine'   # DEV's engine folder (12/04/2026)
        self.old_env = {k: os.environ.get(k) for k in ('OSAvar', 'OSA_SIP_ENGINE', 'OSA_SIP_ENGINE_CORE', 'OSA_CORE',
                                                       'OSA_DEV_DATA', 'OSA_CORE_ENGINE_DIR')}
        os.environ['OSAvar'] = str(self.var)
        os.environ['OSA_DEV_DATA'] = str(Path(self.tmp.name) / 'dev')
        for k in ('OSA_SIP_ENGINE_CORE', 'OSA_CORE', 'OSA_CORE_ENGINE_DIR'):
            os.environ.pop(k, None)
        self.old_sig = {s: signal.getsignal(s) for s in (signal.SIGINT, signal.SIGTERM)}
        self.rows = LazyEngineRows()
        self.taken = []
        self.patches = [mock.patch.object(engine, 'read_rows', lambda core='main', max_age_sec=180: self.rows),
                        mock.patch.object(engine, 'same_inputs', lambda *a: True)]
        real_row = engine.Bridge.row

        def row(bridge, symbol):
            r = real_row(bridge, symbol)
            if r is not None:
                self.taken.append(symbol)
            return r
        self.patches.append(mock.patch.object(engine.Bridge, 'row', row))
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        cancel.clear()
        for s, h in self.old_sig.items():
            signal.signal(s, h)
        for k, v in self.old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self.tmp.cleanup()

    def parity_files(self):
        return list((self.data / 'screeners' / 'sip' / 'engine').glob('engine_parity_*.json'))

    def outputs(self):
        return [p for p in (self.paths.reports / 'sip_daytrade_top10.csv', self.paths.reports / 'sip_report.html',
                            storage.full_path(self.paths.reports / 'sip_candidates.csv')) if p.exists()]

    def test_use_mode_without_a_stop_takes_engine_rows_and_writes_the_report(self):
        os.environ['OSA_SIP_ENGINE'] = 'use'
        self.assertIn(run(self.data, fakes.FakeProvider()), (cli.EXIT_OK, cli.EXIT_PARTIAL))
        self.assertGreaterEqual(len(self.taken), 3)               # rows really came from the bridge
        self.assertEqual(len(self.parity_files()), 1)
        self.assertTrue(self.outputs())

    def test_a_stop_between_engine_rows_ends_the_run(self):
        os.environ['OSA_SIP_ENGINE'] = 'use'
        real = engine.Bridge.row

        def row(bridge, symbol):
            r = real(bridge, symbol)
            if len(self.taken) == 2:
                cancel.request()          # what the signal handler does, while the engine path runs
            return r
        with mock.patch.object(engine.Bridge, 'row', row):
            rc = run(self.data, fakes.FakeProvider())
        self.assertEqual(rc, cli.EXIT_CANCELLED)
        self.assertEqual(len(self.taken), 2)                      # no ticker after the stop, engine or not
        self.assertEqual(self.parity_files(), [])
        self.assertEqual(self.outputs(), [])

    def test_a_stop_during_the_last_ticker_writes_no_parity_report(self):
        for mode in ('shadow', 'use'):
            with self.subTest(mode=mode):
                cancel.clear()
                os.environ['OSA_SIP_ENGINE'] = mode
                real = pipeline.progress

                def progress(stage, *a, **kw):
                    if stage == 'analyze' and len(a) >= 2 and a[0] == a[1] - 1:
                        cancel.request()  # after the last ticker's check: only the one before finish() is left
                    return real(stage, *a, **kw)
                data = self.data / mode
                with mock.patch.object(pipeline, 'progress', progress):
                    rc = run(data, fakes.FakeProvider())
                self.assertEqual(rc, cli.EXIT_CANCELLED)
                self.assertEqual(list((data / 'screeners' / 'sip' / 'engine').glob('engine_parity_*.json')), [])
                self.assertFalse((data / 'screeners' / 'sip' / 'reports' / 'sip_daytrade_top10.csv').exists())

    def test_a_stop_before_the_analysis_writes_no_engine_params(self):
        os.environ['OSA_SIP_ENGINE'] = 'shadow'
        real = datacache.prefetch

        def prefetch(*a, **kw):
            cancel.request()
            return real(*a, **kw)
        with mock.patch.object(datacache, 'prefetch', prefetch):
            self.assertEqual(run(self.data, fakes.FakeProvider()), cli.EXIT_CANCELLED)
        self.assertFalse((self.eng / 'main' / 'params.json').exists())
        self.assertFalse((self.var / 'osa_core_engine').exists())
        self.assertEqual(self.parity_files(), [])


if __name__ == '__main__':
    unittest.main()
