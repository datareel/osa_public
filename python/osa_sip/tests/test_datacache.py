# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Fewer SIP data requests (osa_sip/datacache.py): bulk bars give the same run, the snapshot records the same
per-symbol history() entries, shadow runs replay unchanged, info / news come from the disk cache, and the
throttle stays correct from several threads: python3 -m unittest tests.test_datacache (from python/osa_sip)
"""

import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

import pandas as pd  # noqa: E402

from osa_sip import cli, datacache, snapshot  # noqa: E402
from osa_sip.config import Paths  # noqa: E402
from osa_sip.marketdata import DataError, Throttle  # noqa: E402
from fakes import FakeProvider  # noqa: E402
from test_osa_sip import fake_finviz  # noqa: E402
from test_snapshot import NoNetwork, outputs  # noqa: E402


class BulkProvider(FakeProvider):
    """FakeProvider with history_many (one call per chunk, like YahooProvider); MISSBULK is never in a bulk
    answer, so it is fetched on its own."""

    def __init__(self):
        super().__init__()
        self.bulk_calls = []
        self.single_calls = []

    def history(self, symbol, period, interval, prepost=False):
        self.single_calls.append((symbol, interval, prepost))
        return super().history(symbol, period, interval, prepost)

    def history_many(self, symbols, period=None, interval='1d', start=None, chunk=40, prepost=False):
        self.bulk_calls.append((tuple(symbols), interval, prepost))
        out = {}
        for s in symbols:
            if s == 'MISSBULK':
                continue
            try:
                out[s] = FakeProvider.history(self, s, period, interval, prepost)
            except DataError:
                pass
        return out


def run(data_dir: Path, provider, *extra) -> int:
    fake_finviz(data_dir, '')
    return cli.main(['--data-dir', str(data_dir), '--request-delay', '0', '--log-level', 'ERROR',
                     '--finviz-sleep', '0', '--finviz-retry-wait', '0', *extra], provider=provider)


class BulkRunTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.old = os.environ.copy()
        self.addCleanup(lambda: (os.environ.clear(), os.environ.update(self.old)))
        for k in ('OSA_CORE', 'OSA_CORE_MAIN_DATA', 'OSA_SNAPSHOTS', 'OSA_SIP_CACHE'):
            os.environ.pop(k, None)

    def tearDown(self):
        self.tmp.cleanup()

    def assertSame(self, a, b):
        self.assertEqual(sorted(a), sorted(b))
        for name in a:
            pd.testing.assert_frame_equal(a[name], b[name], obj=name)

    def test_bulk_run_equals_the_single_download_run_and_records_the_same_snapshot(self):
        bulk, single = BulkProvider(), BulkProvider()
        run(self.root / 'bulk', bulk, 'EXTRA', 'MISSBULK')
        run(self.root / 'single', single, 'EXTRA', 'MISSBULK', '--no-batch-downloads')
        self.assertSame(outputs(self.root / 'bulk'), outputs(self.root / 'single'))
        self.assertEqual(single.bulk_calls, [])
        self.assertTrue(any(i == '1d' for _, i, _ in bulk.bulk_calls))
        self.assertTrue(any(i == '5m' and p for _, i, p in bulk.bulk_calls))       # the day trade pool's bars
        daily_single = [s for s, i, _ in bulk.single_calls if i == '1d']
        self.assertIn('MISSBULK', daily_single)                                   # the bulk miss, on its own
        self.assertIn('BAD', daily_single)                                        # an error, as before
        self.assertLess(len(bulk.single_calls), len(single.single_calls))
        a = snapshot.load(snapshot.ready(Paths(self.root / 'bulk'))[0])
        b = snapshot.load(snapshot.ready(Paths(self.root / 'single'))[0])
        self.assertEqual(list(a['history']), list(b['history']))                 # same entries, same order
        for key, (kind, value) in a['history'].items():
            self.assertEqual(kind, b['history'][key][0], key)
            if kind == 'ok':
                pd.testing.assert_frame_equal(value, b['history'][key][1], obj=str(key))

    def test_shadow_run_of_a_single_download_snapshot_is_unchanged(self):
        prod = self.root / 'prod'
        run(prod, FakeProvider(), 'EXTRA', '--no-batch-downloads')               # an old style snapshot
        folder = snapshot.ready(Paths(prod))[0]
        for flag in ((), ('--no-batch-downloads',)):
            shadow = self.root / ('shadow' + ''.join(flag))
            rc = cli.main(['--data-dir', str(shadow), '--snapshot', str(folder), '--request-delay', '0',
                           '--log-level', 'ERROR', *flag], provider=NoNetwork())
            self.assertEqual(rc, cli.EXIT_PARTIAL)
            self.assertSame(outputs(prod), outputs(shadow))


class PrefetchTests(unittest.TestCase):
    def test_answers_once_then_falls_through_and_keeps_errors(self):
        inner = BulkProvider()
        p = datacache.Prefetched(inner, workers=2)
        self.assertEqual(p.prefetch(['SQZ', 'RUN', 'MISSBULK', 'BAD'], '1y', '1d'), 2)
        self.assertEqual({s for s, i, _ in inner.single_calls}, {'MISSBULK', 'BAD'})
        n = len(inner.single_calls)
        self.assertFalse(p.history('SQZ', '1y', '1d').empty)
        self.assertEqual(len(inner.single_calls), n)            # from the bulk answer
        with self.assertRaises(DataError):
            p.history('BAD', '1y', '1d')                         # the kept error
        p.history('SQZ', '1y', '1d')                             # handed out once: now a real call
        self.assertEqual(len(inner.single_calls), n + 1)

    def test_bulk_volume_gets_the_single_download_dtype(self):
        one = FakeProvider().history('SQZ', '1y', '1d').astype({'Volume': 'int64'})    # Yahoo's single dtype
        bulk = one.astype({'Volume': 'float64'})
        pd.testing.assert_frame_equal(datacache.single_dtypes(bulk), one)
        odd = bulk.copy()
        odd.iloc[0, odd.columns.get_loc('Volume')] = 0.5
        self.assertEqual(datacache.single_dtypes(odd)['Volume'].dtype.kind, 'f')     # not whole: unchanged

    def test_snapshot_provider_history_many(self):
        rec = snapshot.RecordingProvider(FakeProvider())
        rec.history('SQZ', '1y', '1d')
        with self.assertRaises(Exception):
            rec.history('BAD', '1y', '1d')
        snap = {'history': {k: v for k, v in rec.history_calls.items()}, 'ticker_fields': {}}
        p = snapshot.SnapshotProvider(snap)
        got = p.history_many(['SQZ', 'BAD', 'NEW'], period='1y', interval='1d')
        self.assertEqual(list(got), ['SQZ'])

    def test_recording_provider_history_many_records_each_symbol(self):
        rec = snapshot.RecordingProvider(BulkProvider())
        rec.history_many(['SQZ', 'RUN'], period='5d', interval='5m', prepost=True)
        self.assertEqual(sorted(rec.history_calls), [('RUN', '5d', '5m', True), ('SQZ', '5d', '5m', True)])


class CacheTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.now = [1_800_000_000.0]

    def tearDown(self):
        self.tmp.cleanup()

    def provider(self):
        inner = FakeProvider()
        reads = []

        class Ticker:
            def __init__(self, s):
                self.s = s

            @property
            def info(self):
                reads.append((self.s, 'info'))
                return {'longName': self.s, 'n': len(reads)}

            @property
            def news(self):
                reads.append((self.s, 'news'))
                return [{'title': f'{self.s} {len(reads)}'}]

            @property
            def calendar(self):
                reads.append((self.s, 'calendar'))
                return {}
        inner.ticker = Ticker
        return datacache.CachingProvider(inner, Path(self.tmp.name), clock=lambda: self.now[0]), reads

    def test_info_for_the_day_news_for_15_minutes(self):
        p, reads = self.provider()
        info, news = p.ticker('SQZ').info, p.ticker('SQZ').news
        self.assertEqual(len(reads), 2)
        self.now[0] += 600
        self.assertEqual(p.ticker('SQZ').info, info)
        self.assertEqual(p.ticker('SQZ').news, news)
        self.assertEqual(len(reads), 2)
        p.ticker('SQZ').calendar                                 # never cached
        self.assertEqual(len(reads), 3)
        self.now[0] += 400                                       # news 16 min 40 s old: fetched again
        self.assertNotEqual(p.ticker('SQZ').news, news)
        self.assertEqual(p.ticker('SQZ').info, info)
        self.now[0] += 86400                                     # the next day: info fetched again
        self.assertNotEqual(p.ticker('SQZ').info, info)
        self.assertEqual(p.hits, {'info': 2, 'news': 1})

    def test_a_broken_file_is_a_miss_and_writes_are_atomic(self):
        p, reads = self.provider()
        p.ticker('SQZ').info
        path = p.cache.path('info', 'SQZ')
        path.write_bytes(b'\x80torn')
        p.ticker('SQZ').info
        self.assertEqual(len(reads), 2)
        self.assertEqual([f.name for f in path.parent.iterdir()], ['SQZ.pkl'])   # no temp files left

    def test_no_news_is_kept_an_empty_profile_is_not(self):
        p, reads = self.provider()
        inner_ticker = p._provider.ticker

        class Empty:
            def __init__(self, s):
                self.t = inner_ticker(s)

            @property
            def info(self):
                reads.append('info')
                return {}

            @property
            def news(self):
                reads.append('news')
                return []
        p._provider.ticker = Empty
        for _ in range(2):
            self.assertEqual(p.ticker('SQZ').news, [])
            self.assertEqual(p.ticker('SQZ').info, {})
        self.assertEqual(reads, ['news', 'info', 'info'])

    def test_off_switch(self):
        self.assertFalse(datacache.cache_enabled({'OSA_SIP_CACHE': 'off'}))
        self.assertTrue(datacache.cache_enabled({}))


class ThrottleThreadTests(unittest.TestCase):
    def test_requests_from_threads_stay_spaced(self):
        t = Throttle(0.05)
        starts, lock = [], threading.Lock()

        def go():
            for _ in range(4):
                t.wait()
                with lock:
                    starts.append(time.monotonic())
        threads = [threading.Thread(target=go) for _ in range(3)]
        for th in threads:
            th.start()
        for th in threads:
            th.join()
        starts.sort()
        self.assertEqual(t.requests, 12)
        gaps = [b - a for a, b in zip(starts, starts[1:])]
        self.assertGreaterEqual(min(gaps), 0.045)


if __name__ == '__main__':
    unittest.main()
