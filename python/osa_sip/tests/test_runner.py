# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
runner.py: who publishes a SIP run (C++ as production, the Python run as its shadow).

  - no runner choice: osa_public always publishes in Python (the C++ publish is osa_prod's, driven here as parity);
  - ShadowPaths: the SIP output folders moved, the quote store and validation folder not;
  - publish_cpp on a synthetic run: the Python run into the shadow folder, its snapshot moved to production's
    archive/inputs, osa_sip_run publishing into the data folder with every compared file equal to the shadow's; with a
    binary that fails, the same run publishes the Python outputs (a replay of the snapshot) and says so.
"""

import datetime
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from osa_sip import pipeline, runner, snapshot  # noqa: E402
from osa_sip.config import Paths, Settings  # noqa: E402
from tests.test_sip_run_cpp import BINARY, daily  # noqa: E402

from tests import cpp_built  # noqa: E402


def setUpModule():
    cpp_built.require(cpp_built.SIP_RUN)


class Choice(unittest.TestCase):
    def test_osa_public_always_publishes_in_python(self):
        """11/23/2026: no runner choice (OSA_SIP_RUNNER, runner.<core>, the manifest's runner): cli.main runs
        pipeline.run; cli.production_cpp (osa_prod's C++ publish) is parity tooling only."""
        from osa_sip import cli
        self.assertFalse(hasattr(runner, 'choice'))
        import inspect
        main = inspect.getsource(cli.main)
        self.assertNotIn('production_cpp(', main)
        self.assertNotIn('runner.choice', main)
        self.assertIn("osa_prod", str(BINARY))

    def test_shadow_paths(self):
        real = Paths(Path('/data'))
        sh = runner.ShadowPaths(real, Path('/var/shadow'))
        self.assertEqual(sh.reports, Path('/var/shadow/screeners/sip/reports'))
        self.assertEqual(sh.watchlists, Path('/var/shadow/screeners/sip/watchlists'))
        self.assertEqual(sh.quotes, real.quotes)
        self.assertEqual(sh.validation, real.validation)
        self.assertEqual(sh.logs, real.logs)
        self.assertEqual(sh.all_stocks, real.all_stocks)


@unittest.skipUnless(BINARY.exists(), 'osa_prod not built (osa_sip_run)')
class GatherSideFiles(unittest.TestCase):
    def test_gainers_losers_reach_production(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = Paths(Path(tmp))
            shadow = runner.ShadowPaths(paths, Path(tmp) / 'var' / 'osa_sip_run_cpp' / 'python')
            g = Path(shadow.sip) / 'gainers' / 'alpaca_gainers.json'
            h = Path(shadow.sip) / 'losers' / 'history' / '2026-11-04' / 'alpaca_losers_pre.json'
            for f in (g, h):
                f.parent.mkdir(parents=True)
                f.write_text('{"new": 1}')
            (Path(shadow.sip) / 'gainers' / '.x.tmp').write_text('partial')
            old = Path(paths.sip) / 'gainers' / 'alpaca_gainers.json'
            old.parent.mkdir(parents=True)
            old.write_text('{"old": 1}')
            os.utime(old, (1, 1))
            self.assertEqual(runner.copy_gather_side_files(paths, shadow), 2)
            self.assertEqual(old.read_text(), '{"new": 1}')
            self.assertTrue((Path(paths.sip) / 'losers' / 'history' / '2026-11-04' / 'alpaca_losers_pre.json').exists())
            self.assertFalse((Path(paths.sip) / 'gainers' / '.x.tmp').exists())
            self.assertEqual(runner.copy_gather_side_files(paths, shadow), 0)          # already up to date


class Publish(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.env = {'OSAvar': str(self.tmp / 'var'), 'OSA_REGRESSION': 'off', 'OSA_UPLOAD': '0'}
        self.old = {k: os.environ.get(k) for k in self.env}
        os.environ.update(self.env)

    def tearDown(self):
        for k, v in self.old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_once(self, name, binary=None):
        now = datetime.datetime(2026, 11, 3, 10, 15)
        uni = pd.DataFrame({'Ticker': ['U0', 'U1', 'U2'], 'Company': ['Zero Inc', 'One, Inc', 'Two Co'],
                            'Change': [0.1, 0.05, 0.01], 'Source': ['Finviz movers'] * 3, 'Pre_Score': [90.0, 80.0, 70.0]})
        hist = {(s, '1y', '1d', False): ('ok', daily(i, 200)) for i, s in enumerate(['U0', 'U1', 'U2'])}
        tf = {s: {'info': ('ok', {'longName': s + ' Corp'}), 'news': ('ok', [])} for s in ['U0', 'U1', 'U2']}
        settings = Settings(charts=False, candidates=5)
        import dataclasses
        snap = {'version': 1, 'side': 'long', 'now': now, 'phase': 'regular', 'settings': dataclasses.asdict(settings),
                'universe': uni, 'gainers': pd.DataFrame(), 'news_hot': [], 'tickers': [], 'history': hist,
                'ticker_fields': tf, 'symbols': ['U0', 'U1', 'U2']}
        paths = Paths(self.tmp / name)
        shadow = runner.ShadowPaths(paths, runner.root(paths=paths) / 'python')
        with runner._held_now(now):
            result = pipeline.run([], settings, shadow, snapshot.SnapshotProvider(snap), snap=snap)
        folder = snapshot.write(shadow, result.stamp, snap)          # what a live run leaves in the shadow folder
        result.snapshot = folder
        rec = runner.publish_cpp(paths, shadow, result, settings, binary=binary)
        return paths, rec

    def test_cpp_publishes_and_matches(self):
        paths, rec = self.run_once('ok')
        self.assertEqual(rec['published'], 'cpp', rec)
        self.assertTrue(rec['parity'], json.dumps(rec, default=str)[:2000])
        self.assertGreaterEqual(rec['compared'], 8)
        self.assertTrue((paths.reports / 'sip_candidates.csv').exists())
        self.assertTrue((paths.archive / 'inputs' / '20261103_101500' / 'READY').exists())

    def test_publish_first_then_shadow(self):
        """C++ publishes from the inputs before the Python shadow writes its outputs; the parity follows."""
        now = datetime.datetime(2026, 11, 3, 10, 15)
        uni = pd.DataFrame({'Ticker': ['U0', 'U1', 'U2'], 'Company': ['Zero Inc', 'One, Inc', 'Two Co'],
                            'Change': [0.1, 0.05, 0.01], 'Source': ['Finviz movers'] * 3, 'Pre_Score': [90.0, 80.0, 70.0]})
        hist = {(s, '1y', '1d', False): ('ok', daily(i, 200)) for i, s in enumerate(['U0', 'U1', 'U2'])}
        tf = {s: {'info': ('ok', {'longName': s + ' Corp'}), 'news': ('ok', [])} for s in ['U0', 'U1', 'U2']}
        settings = Settings(charts=False, candidates=5)
        import dataclasses
        snap = {'version': 1, 'side': 'long', 'now': now, 'phase': 'regular', 'settings': dataclasses.asdict(settings),
                'universe': uni, 'gainers': pd.DataFrame(), 'news_hot': [], 'tickers': [], 'history': hist,
                'ticker_fields': tf, 'symbols': ['U0', 'U1', 'U2']}
        paths = Paths(self.tmp / 'early')
        shadow = runner.ShadowPaths(paths, runner.root(paths=paths) / 'python')
        seen = {}

        def ready(res):
            res.snapshot = snapshot.write(shadow, res.stamp, snap)          # a live run's snapshot at this point
            seen['shadow_csv'] = (shadow.reports / 'sip_candidates.csv').exists()
            seen['rec'] = runner.publish_cpp_early(paths, shadow, res, settings)
            seen['prod_csv'] = (paths.reports / 'sip_candidates.csv').exists()
        with runner._held_now(now):
            result = pipeline.run([], settings, shadow, snapshot.SnapshotProvider(snap), snap=snap, inputs_ready=ready)
        self.assertFalse(seen['shadow_csv'])            # the Python outputs came after the C++ publish
        self.assertTrue(seen['prod_csv'])
        self.assertEqual(seen['rec']['published'], 'cpp')
        rec = runner.publish_cpp_late(paths, shadow, result, settings, seen['rec'])
        self.assertTrue(rec['parity'], json.dumps({k: v for k, v in rec.items() if not k.startswith('_')}, default=str)[:2000])
        runner.record(rec, paths)
        line = json.loads((runner.root(paths=paths) / 'production.jsonl').read_text().splitlines()[-1])
        self.assertFalse([k for k in line if k.startswith('_')])

    def run_parked(self, name, binary=None):
        """A publish-first run with the Python shadow parked: ready() returns 'stop' when C++ published, as cli does."""
        now = datetime.datetime(2026, 11, 3, 10, 15)
        uni = pd.DataFrame({'Ticker': ['U0', 'U1', 'U2'], 'Company': ['Zero Inc', 'One, Inc', 'Two Co'],
                            'Change': [0.1, 0.05, 0.01], 'Source': ['Finviz movers'] * 3, 'Pre_Score': [90.0, 80.0, 70.0]})
        hist = {(s, '1y', '1d', False): ('ok', daily(i, 200)) for i, s in enumerate(['U0', 'U1', 'U2'])}
        tf = {s: {'info': ('ok', {'longName': s + ' Corp'}), 'news': ('ok', [])} for s in ['U0', 'U1', 'U2']}
        settings = Settings(charts=False, candidates=5)
        import dataclasses
        snap = {'version': 1, 'side': 'long', 'now': now, 'phase': 'regular', 'settings': dataclasses.asdict(settings),
                'universe': uni, 'gainers': pd.DataFrame(), 'news_hot': [], 'tickers': [], 'history': hist,
                'ticker_fields': tf, 'symbols': ['U0', 'U1', 'U2']}
        paths = Paths(self.tmp / name)
        shadow = runner.ShadowPaths(paths, runner.root(paths=paths) / 'python')
        runner.root(paths=paths).mkdir(parents=True, exist_ok=True)
        (runner.root(paths=paths) / runner.SHADOW_PARKED_FILE).write_text('')
        early = {}

        def ready(res):
            res.snapshot = snapshot.write(shadow, res.stamp, snap)
            early['rec'] = runner.publish_cpp_early(paths, shadow, res, settings, binary=binary)
            if early['rec'].get('published') == 'cpp' and runner.shadow_parked(paths=paths):
                early['rec']['shadow'] = 'parked'
                return 'stop'
        with runner._held_now(now):
            result = pipeline.run([], settings, shadow, snapshot.SnapshotProvider(snap), snap=snap, inputs_ready=ready)
        rec = runner.publish_cpp_late(paths, shadow, result, settings, early['rec'])
        runner.record(rec, paths)
        return paths, shadow, rec

    def test_parked_shadow_stops_after_the_gather(self):
        self.assertFalse(runner.shadow_parked({'OSAvar': str(self.tmp / 'nothing')}))
        self.assertTrue(runner.shadow_parked({'OSA_SIP_SHADOW': 'parked'}))
        self.assertFalse(runner.shadow_parked({'OSA_SIP_SHADOW': 'run'}))
        paths, shadow, rec = self.run_parked('parked')
        self.assertEqual((rec['published'], rec['shadow']), ('cpp', 'parked'))
        self.assertNotIn('compared', rec)
        self.assertTrue((paths.reports / 'sip_candidates.csv').exists())               # C++ published
        self.assertFalse((shadow.reports / 'sip_candidates.csv').exists())             # no Python shadow outputs
        self.assertTrue((paths.archive / 'settings' / '20261103_101500.json').exists())  # the run's settings record
        self.assertFalse((runner.root(paths=paths) / 'production' / '20261103_101500').exists())

    def test_parked_shadow_still_falls_back_to_python(self):
        paths, shadow, rec = self.run_parked('parked_bad', binary=Path('/bin/false'))
        self.assertEqual(rec['published'], 'python')
        self.assertNotEqual(rec.get('shadow'), 'parked')
        self.assertIn('osa_sip_run failed', rec['why'])
        self.assertTrue((paths.reports / 'sip_candidates.csv').exists())               # the Python fallback published
        self.assertTrue((shadow.reports / 'sip_candidates.csv').exists())              # the run went on

    def test_publish_first_fallback_after_the_shadow(self):
        paths = Paths(self.tmp / 'early_bad')
        shadow = runner.ShadowPaths(paths, runner.root(paths=paths) / 'python')

        class R:
            stamp, snapshot = '20261103_101500', None
        rec = runner.publish_cpp_early(paths, shadow, R(), Settings())
        self.assertEqual((rec['published'], rec['_pending']), ('python', 'copy'))
        shadow.reports.mkdir(parents=True)
        (shadow.reports / 'x.inc.html').write_text('<p>shadow</p>')
        rec = runner.publish_cpp_late(paths, shadow, R(), Settings(), rec)
        self.assertEqual(rec['fallback'], 'copied')
        self.assertEqual((paths.reports / 'x.inc.html').read_text(), '<p>shadow</p>')

    def test_fallback(self):
        paths, rec = self.run_once('bad', binary=Path('/bin/false'))
        self.assertEqual(rec['published'], 'python')
        self.assertIn('osa_sip_run failed', rec['why'])
        self.assertTrue((paths.reports / 'sip_candidates.csv').exists())
        self.assertTrue((paths.reports / 'sip_report.inc.html').exists())


    def test_cpp_and_fallback_both_fail(self):
        """11/11 review: the C++ publish fails AND the Python fallback fails: the record says so (fallback_error) and
        publish_failed names it, so the run exits EXIT_FAILED (CliExit below), not 0 / 2."""
        from unittest import mock
        real, calls = pipeline.run, []

        def run(*a, **kw):                      # the shadow run works, the fallback replay fails
            calls.append(1)
            if len(calls) > 1:
                raise RuntimeError('disk full')
            return real(*a, **kw)
        with mock.patch.object(pipeline, 'run', side_effect=run):
            paths, rec = self.run_once('both_bad', binary=Path('/bin/false'))
        self.assertEqual(len(calls), 2)
        self.assertEqual(rec['published'], 'python')
        self.assertEqual(rec['fallback_error'], 'RuntimeError: disk full')
        why = runner.publish_failed(rec)
        self.assertIn('Python fallback failed: RuntimeError: disk full', why)
        self.assertIn('osa_sip_run failed', why)
        self.assertEqual(runner.publish_failed({'published': 'python', 'why': 'x'}), '')      # the fallback published
        self.assertEqual(runner.publish_failed({'published': 'cpp'}), '')


class CliPython(unittest.TestCase):
    """cli.main publishes with Python only (11/23/2026): the C++ publish (runner.publish_cpp / publish_cpp_early,
    osa_prod's osa_sip_run) is never asked, and the exit code is the Python run's."""

    def test_main_never_runs_the_cpp_publish(self):
        from unittest import mock
        from osa_sip import cli
        sys.path.insert(0, str(HERE))
        import fakes
        from test_osa_sip import fake_finviz
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp)
            fake_finviz(data, '')
            with mock.patch.object(runner, 'publish_cpp') as pc, mock.patch.object(runner, 'publish_cpp_early') as pe:
                rc = cli.main(['--no-tech-gate', '--data-dir', str(data), '--request-delay', '0', '--log-level',
                               'ERROR', '--finviz-sleep', '0', '--finviz-retry-wait', '0'],
                              provider=fakes.FakeProvider())
            self.assertFalse(pc.called or pe.called)
            self.assertIn(rc, (cli.EXIT_OK, cli.EXIT_PARTIAL))
            self.assertFalse((runner.root(paths=Paths(data)) / 'production.jsonl').exists())


class EarlyUpload(unittest.TestCase):
    def test_off_without_the_wrapper_or_with_osa_upload_0(self):
        p = Paths(Path(tempfile.mkdtemp()))
        self.assertIsNone(runner.early_upload(p, env={}))
        self.assertIsNone(runner.early_upload(p, env={'OSA_PUBLIC_REPO': str(HERE.parents[2]), 'OSA_UPLOAD': '0'}))
        self.assertIsNone(runner.early_upload(p, env={'OSA_PUBLIC_REPO': str(HERE.parents[2]), 'OSA_SIP_EARLY_UPLOAD': 'off'}))

    def test_runs_osa_upload_on_the_reports(self):
        tmp = Path(tempfile.mkdtemp())
        repo = tmp / 'repo'
        (repo / 'automate').mkdir(parents=True)
        (repo / 'automate' / 'osa_upload.sh').write_text('osa_upload() { echo "UPLOAD $1 $2 $3" > "$OUT"; }\n')
        p = Paths(tmp / 'data')
        proc = runner.early_upload(p, env={'OSA_PUBLIC_REPO': str(repo), 'OUT': str(tmp / 'out.txt'), 'PATH': os.environ['PATH']})
        proc.wait(10)
        self.assertEqual((tmp / 'out.txt').read_text().strip(), f"UPLOAD {p.reports} screeners/sip --exclude=archive")


if __name__ == '__main__':
    unittest.main()
