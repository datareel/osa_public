# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Input snapshots (osa_sip/snapshot.py): a recorded run gives the same outputs as a plain one, and a shadow run on
the snapshot gives the same lists with no market data calls: python3 -m unittest tests.test_snapshot
(from python/osa_sip)
"""

import datetime
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

import pandas as pd  # noqa: E402

from osa_sip import cli, snapshot  # noqa: E402
from osa_sip.config import Paths  # noqa: E402
from fakes import FakeProvider  # noqa: E402
from test_osa_sip import run_cli  # noqa: E402

OUTPUTS = ('sip_daytrade_top10.csv', 'sip_candidates.csv')


class NoNetwork:
    """A provider that fails any call: a shadow run must never reach it."""
    def history(self, *a, **k):
        raise AssertionError('network call in a shadow run')

    def ticker(self, *a, **k):
        raise AssertionError('network call in a shadow run')


def outputs(root: Path) -> dict:
    reports = Paths(root).reports
    out = {}
    for name in OUTPUTS + tuple(p.name for p in reports.glob('sip_daytrade_top10_*.csv')):
        path = reports / name
        if path.exists():
            out[name] = pd.read_csv(path).drop(columns=['TAM_Report'], errors='ignore')
    return out


class SnapshotTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.old = os.environ.copy()
        self.addCleanup(lambda: (os.environ.clear(), os.environ.update(self.old)))
        for k in ('OSA_CORE', 'OSA_CORE_MAIN_DATA', 'OSA_SNAPSHOTS'):
            os.environ.pop(k, None)

    def tearDown(self):
        self.tmp.cleanup()

    def assertSameOutputs(self, a: dict, b: dict):
        self.assertEqual(sorted(a), sorted(b))
        for name in a:
            pd.testing.assert_frame_equal(a[name], b[name], obj=name)

    def test_recording_changes_nothing_and_writes_a_ready_snapshot(self):
        on, off = self.root / 'on', self.root / 'off'
        self.assertEqual(run_cli(on, 'EXTRA'), cli.EXIT_PARTIAL)
        os.environ['OSA_SNAPSHOTS'] = 'off'
        self.assertEqual(run_cli(off, 'EXTRA'), cli.EXIT_PARTIAL)
        self.assertSameOutputs(outputs(on), outputs(off))
        self.assertEqual(snapshot.ready(Paths(off)), [])
        ready = snapshot.ready(Paths(on))
        self.assertEqual(len(ready), 1)
        manifest = json.loads((ready[0] / 'manifest.json').read_text())
        self.assertEqual(manifest['side'], 'long')
        self.assertIn('EXTRA', manifest['symbols'])
        snap = snapshot.load(ready[0])
        self.assertFalse(snap['universe'].empty)
        self.assertTrue(any(k[0] == 'BAD' and v[0] == 'error' for k, v in snap['history'].items()))

    def test_shadow_run_reproduces_the_lists_without_market_data(self):
        prod = self.root / 'prod'
        run_cli(prod, 'EXTRA')
        folder = snapshot.ready(Paths(prod))[0]
        shadow = self.root / 'shadow'
        rc = cli.main(['--no-tech-gate', '--data-dir', str(shadow), '--snapshot', str(folder), '--request-delay', '0',
                       '--log-level', 'ERROR'], provider=NoNetwork())
        self.assertEqual(rc, cli.EXIT_PARTIAL)
        self.assertSameOutputs(outputs(prod), outputs(shadow))
        self.assertEqual(snapshot.ready(Paths(shadow)), [])      # a shadow run records nothing

    def test_snapshot_provider_misses_and_errors(self):
        rec = snapshot.RecordingProvider(FakeProvider())
        rec.history('SQZ', '1y', '1d')
        with self.assertRaises(Exception):
            rec.history('BAD', '1y', '1d')
        t = rec.ticker('SQZ')
        news = t.news
        _ = t.info
        snap = snapshot.build(rec, datetime.datetime(2026, 10, 29, 10, 0), 'regular',
                              __import__('osa_sip.config', fromlist=['Settings']).Settings(),
                              pd.DataFrame(), pd.DataFrame(), ['SQZ'], [])
        p = snapshot.SnapshotProvider(snap)
        self.assertEqual(len(p.history('SQZ', '1y', '1d')), len(FakeProvider().history('SQZ', '1y', '1d')))
        with self.assertRaises(Exception):
            p.history('BAD', '1y', '1d')                         # the recorded error
        with self.assertRaises(Exception):
            p.history('NEW', '1y', '1d')                         # never recorded
        self.assertEqual(p.misses, [('NEW', '1y', '1d', False)])
        self.assertEqual(p.ticker('SQZ').news, news)
        with self.assertRaises(Exception):
            p.ticker('SQZ').calendar                             # never read by the run
        self.assertIsNone(p.bars('SQZ'))

    def test_write_is_atomic_and_prunes(self):
        paths = Paths(self.root)
        now = datetime.datetime(2026, 10, 30, 10, 0)
        snap = {'version': 1, 'now': now, 'phase': 'regular', 'symbols': [], 'history': {}, 'ticker_fields': {}}
        old = snapshot.inputs_dir(paths) / '20261020_100000'
        old.mkdir(parents=True)
        (old / 'READY').write_text('x')
        folder = snapshot.write(paths, '20261030_100000', snap)
        self.assertTrue((folder / 'READY').exists())
        self.assertFalse(old.exists())                           # older than keep_days
        self.assertEqual([f.name for f in snapshot.ready(paths)], ['20261030_100000'])
        (snapshot.inputs_dir(paths) / '20261030_110000').mkdir()  # no READY: never listed
        self.assertEqual(len(snapshot.ready(paths)), 1)

    def test_snapshot_latest_reads_the_production_root(self):
        prod = self.root / 'prod'
        run_cli(prod, 'EXTRA')
        os.environ['OSA_CORE_MAIN_DATA'] = str(prod)
        self.assertEqual(cli.snapshot_folder('latest', Paths(self.root / 'core')), snapshot.ready(Paths(prod))[-1])
        with self.assertRaises(ValueError):
            cli.snapshot_folder(str(self.root / 'nowhere'), Paths(prod))



class CompareTests(unittest.TestCase):
    """osa_core.sh replay: a core equal to production replays to the same result; a narrower core picks a subset."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.main = Path(self.tmp.name)
        self.old = os.environ.copy()
        self.addCleanup(lambda: (os.environ.clear(), os.environ.update(self.old)))
        for k in ('OSA_CORE', 'OSA_CORE_MAIN_DATA', 'OSA_SNAPSHOTS', 'OSAvar', 'OSAlogs'):
            os.environ.pop(k, None)
        os.environ['OSA_DEV_DATA'] = str(self.main)     # DEV's cores ($OSA_DEV_DATA/cores since 12/04/2026): the scratch main root here
        run_cli(self.main, 'EXTRA')                  # production's run of today, with its input snapshot
        os.environ['OSA_DATA'] = str(self.main)
        self.day = datetime.datetime.strptime(snapshot.ready(Paths(self.main))[-1].name[:8], '%Y%m%d').date()

    def tearDown(self):
        self.tmp.cleanup()

    def compare(self, name, lists=None):
        from osa_sip.cores import compare, registry
        from fakes import fake_intraday
        registry.init_core(str(self.main), name, owner='personal')
        if lists:
            path = self.main / 'cores' / name / 'core.json'
            m = json.loads(path.read_text())
            m['lists'] = lists
            path.write_text(json.dumps(m))
        core = registry.resolve(name, {'OSA_DATA': str(self.main)})
        fetched = []
        # production ran without the technical gate (run_cli); the core's replay of it does too
        frame, csv_path, html_path = compare.run(core, self.day, self.day,
                                                 fetch_for=lambda d: lambda s: fetched.append(s) or fake_intraday(s),
                                                 runner=lambda argv: cli.main(['--no-tech-gate'] + argv))
        return frame, csv_path, html_path, fetched

    def test_equal_core_replays_like_production(self):
        if self.day.weekday() >= 5:
            self.skipTest('the fake run is dated on a weekend')
        frame, csv_path, html_path, fetched = self.compare('twin')
        row = frame.iloc[0]
        self.assertEqual(row['Mode'], 'stages')
        self.assertEqual(row['Side'], 'long')
        self.assertEqual(row['Prod_Picks'], row['Core_Picks'])
        self.assertEqual(row['Overlap'], row['Prod_Picks'])
        self.assertEqual((row['Prod_Trades'], row['Prod_Net']), (row['Core_Trades'], row['Core_Net']))
        self.assertEqual(row['Net_Diff'], 0)
        self.assertEqual(frame.iloc[-1]['Day'], 'TOTAL')
        self.assertTrue(csv_path.exists() and html_path.exists())
        self.assertEqual(len(fetched), len(set(fetched)))     # each symbol's bars fetched once

    def test_narrow_core_picks_a_subset(self):
        if self.day.weekday() >= 5:
            self.skipTest('the fake run is dated on a weekend')
        frame, *_ = self.compare('narrow', {'daytrade_top': 2})
        row = frame.iloc[0]
        self.assertLessEqual(row['Core_Picks'], row['Prod_Picks'])
        self.assertEqual(row['Core_Only'], '')

    def test_jobs_give_the_same_frame(self):
        """--jobs 4 replays the days in worker processes: the same frame as one at a time (fake runner)."""
        from osa_sip.cores import compare, registry
        from fakes import fake_intraday
        registry.init_core(str(self.main), 'jobs', owner='personal')
        core = registry.resolve('jobs', {'OSA_DATA': str(self.main)})
        first = self.day - datetime.timedelta(days=9)

        def runner(argv):                   # a shadow run that writes nothing (each day replays production's lists)
            return 0
        fetch_for = lambda d: lambda s: fake_intraday(s)
        frames = [compare.run(core, first, self.day, fetch_for=fetch_for, runner=runner, jobs=j)[0]
                  for j in (1, 4)]
        self.assertGreater(len(frames[0]), 5)
        pd.testing.assert_frame_equal(frames[0], frames[1])

    def test_jobs_keep_day_order_and_a_failed_day_stops_nothing(self):
        import random
        import time
        from osa_sip.cores import compare, registry
        registry.init_core(str(self.main), 'order', owner='personal')
        core = registry.resolve('order', {'OSA_DATA': str(self.main)})
        days = compare.weekdays(datetime.date(2026, 10, 5), datetime.date(2026, 10, 30))
        bad = days[3]

        def fake_day(core_, day, fetch, runner=None, work=None):
            time.sleep(random.random() / 20)
            if day == bad:
                raise RuntimeError('no bars')
            return {'Day': day.isoformat(), 'Side': 'long', 'Mode': 'stages', 'Prod_Net': day.day * 1.0}
        old = compare.compare_day
        compare.compare_day = fake_day      # the workers fork after this, so they replay the fake too
        try:
            one = compare.replay_days(core, days, lambda d: None, jobs=1)
            four = compare.replay_days(core, days, lambda d: None, jobs=4)
        finally:
            compare.compare_day = old
        self.assertEqual(one, four)
        self.assertEqual([r['Day'] for r in four], [d.isoformat() for d in days])
        self.assertEqual(four[3]['Mode'], 'failed: no bars')
        self.assertEqual(four[4]['Prod_Net'], days[4].day)
        self.assertGreaterEqual(compare.default_jobs(), 1)
        self.assertLessEqual(compare.default_jobs(), 4)

    def test_production_is_refused(self):
        from osa_sip.cores import compare, registry
        with self.assertRaises(registry.CoreError):
            compare.run(registry.resolve(None, {'OSA_DATA': str(self.main)}), self.day, self.day)


if __name__ == '__main__':
    unittest.main()
