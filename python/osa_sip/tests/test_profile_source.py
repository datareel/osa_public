# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""profile_source.py: the Finviz Elite profile fields behind the switch (off by default), offline."""

import os
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.append(str(HERE.parents[1]))

from osa_sip import profile_source  # noqa: E402
from osa_sip.config import Settings  # noqa: E402

TABLE = '''Ticker,Company,Sector,Industry,Market Cap,Shares Float,Short Float,Short Ratio,Earnings Date
AAOI,Applied Optoelectronics Inc,Technology,Communication Equipment,5431450000.0,80530000.0,20.24%,1.55,11/5/2026 4:30:00 PM
AAL,American Airlines Group Inc,Industrials,Airlines,8494770000.0,652590000.0,16.00%,1.66,10/22/2026 8:30:00 AM
NEW,New Co,,,,,-,,
'''


class Yahoo:
    def __init__(self):
        self.asked = []

    def ticker(self, symbol):
        owner = self

        class T:
            @property
            def info(self):
                owner.asked.append(symbol)
                return {'longName': 'from yahoo'}

            news = ['n']
        return T()


class ProfileSource(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        import time
        (self.dir / f"finvizelite_profile_stock_table_20261103_120000_{int(time.time())}.csv").write_text(TABLE)

        class P:
            market_data = self.dir
        self.paths = P()

    def tearDown(self):
        self.tmp.cleanup()

    def test_off_by_default(self):
        self.assertEqual(profile_source.mode(Settings(), env={}), 'yahoo')
        y = Yahoo()
        self.assertIs(profile_source.wrap(y, Settings(), self.paths), y)
        self.assertEqual(profile_source.mode(Settings(profile_source='finviz'), env={'OSA_SIP_PROFILE': 'yahoo'}), 'yahoo')
        self.assertEqual(profile_source.mode(Settings(), env={'OSA_SIP_PROFILE': 'finviz'}), 'finviz')

    def test_fields_and_fallback(self):
        y = Yahoo()
        p = profile_source.FinvizProfileProvider(y, Settings(), self.paths, downloader=lambda *a: self.fail('download'))
        info = p.ticker('aaoi').info
        self.assertEqual(info, {'longName': 'Applied Optoelectronics Inc', 'shortName': 'Applied Optoelectronics Inc',
                                'sector': 'Technology', 'industry': 'Communication Equipment', 'marketCap': 5431450000.0,
                                'floatShares': 80530000.0, 'shortPercentOfFloat': 0.2024, 'shortRatio': 1.55,
                                'earningsTimestamp': 1793914200, 'profileSource': 'finviz'})       # 11/5 16:30 EST
        self.assertEqual(p.ticker('AAL').info['earningsTimestamp'], 1792672200)                     # 10/22 08:30 EDT
        self.assertEqual(p.ticker('NEW').info, {'longName': 'New Co', 'shortName': 'New Co', 'profileSource': 'finviz'})
        self.assertEqual(p.ticker('ZZZZ').info, {'longName': 'from yahoo'})                        # not in the table
        self.assertEqual(y.asked, ['ZZZZ'])
        self.assertEqual(p.ticker('AAL').news, ['n'])                                              # passes through
        self.assertEqual(p.profile_hits, {'finviz': 3, 'yahoo': 1})

    def test_missing_table_downloads_wide(self):
        for f in self.dir.iterdir():
            f.unlink()
        got = []
        p = profile_source.FinvizProfileProvider(Yahoo(), Settings(finviz_avg_volume='Over 2M'), self.paths,
                                                 downloader=lambda t, s, paths: got.append((t, s.finviz_avg_volume,
                                                                                            s.finviz_countries,
                                                                                            s.finviz_exchanges)))
        self.assertEqual(p.ticker('AAL').info, {'longName': 'from yahoo'})
        # default (design rule 11/07): every listing (Cboe too), no average-volume floor, every country; it wrote no table,
        # so the narrow export runs in the same pass (sat-fixes 11/07)
        self.assertEqual(got, [(['profile'], 'Any', 'all', 'ALL'), (['profile'], 'Over 50K', 'all', '')])

    def write_table(self, rows, offset=0):
        import time
        body = TABLE.splitlines()[0] + '\n' + ''.join(f"T{i},Co {i},Tech,Soft,1000.0,10.0,1%,1,\n" for i in range(rows))
        (self.dir / f"finvizelite_profile_stock_table_20261107_120000_{int(time.time()) + offset}.csv").write_text(body)

    def test_small_wide_export_falls_back_to_narrow(self):
        from unittest import mock
        for f in self.dir.iterdir():
            f.unlink()
        got = []

        def dl(t, s, paths):
            got.append(s.finviz_avg_volume)
            self.write_table(0 if s.finviz_avg_volume == 'Any' else 7, offset=len(got))  # wide: a header only
            return 0
        with mock.patch.dict(os.environ, {'OSA_SIP_PROFILE_MIN_ROWS': '5'}), \
                self.assertLogs('osa_sip.profile_source', 'ERROR') as logs:
            p = profile_source.FinvizProfileProvider(Yahoo(), Settings(), self.paths, downloader=dl)
            self.assertEqual(p.ticker('T3').info['longName'], 'Co 3')
        self.assertEqual(got, ['Any', 'Over 50K'])
        self.assertTrue(any('wide export gave 0 rows' in m for m in logs.output), logs.output)
        self.assertTrue(any('narrow export gave 7 rows (fallback)' in m for m in logs.output), logs.output)

    def test_good_wide_export_no_fallback(self):
        from unittest import mock
        for f in self.dir.iterdir():
            f.unlink()
        got = []

        def dl(t, s, paths):
            got.append(s.finviz_avg_volume)
            self.write_table(6)
            return 0
        with mock.patch.dict(os.environ, {'OSA_SIP_PROFILE_MIN_ROWS': '5'}):
            p = profile_source.FinvizProfileProvider(Yahoo(), Settings(), self.paths, downloader=dl)
            self.assertEqual(len(p.tables()), 6)
        self.assertEqual(got, ['Any'])

    def test_header_only_fresh_table_is_downloaded_again(self):
        from unittest import mock
        for f in self.dir.iterdir():
            f.unlink()
        self.write_table(0)
        got = []
        with mock.patch.dict(os.environ, {'OSA_SIP_PROFILE_MIN_ROWS': '1', 'OSA_SIP_PROFILE_WIDE': 'on'}):
            p = profile_source.FinvizProfileProvider(Yahoo(), Settings(), self.paths,
                                                     downloader=lambda t, s, paths: got.append(s.finviz_avg_volume))
            p.tables()
        self.assertEqual(got, ['Any', 'Over 50K'])

    def test_script_accepts_any(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            'gfst', str(HERE.parents[1] / 'get_market_data' / 'finvizelite' / 'get_finvizelite_stock_table.py'))
        m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)
        from unittest import mock
        with mock.patch.dict(os.environ, {'FINVIZ_AUTH_TOKEN': ''}):
            # past the volume check, refused only for the missing token (64 either way: check the message)
            import io
            import contextlib
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                m.main(['--table', 'profile', '--avg-volume', 'Any'])
            self.assertNotIn('Unknown --avg-volume', buf.getvalue())
            self.assertIn('No Finviz Elite auth token', buf.getvalue())
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                m.main(['--table', 'profile', '--avg-volume', 'Lots'])
            self.assertIn('Unknown --avg-volume', buf.getvalue())
            # the token never comes from argv (security scan S5): --auth is gone
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(m.main(['--table', 'profile', '--avg-volume', 'Any', '--auth', 'x']), m.EXIT_USAGE)

    def test_widened_export_behind_its_switch(self):
        from unittest import mock
        for f in self.dir.iterdir():
            f.unlink()
        got = []
        with mock.patch.dict(os.environ, {'OSA_SIP_PROFILE_WIDE': 'off'}):
            p = profile_source.FinvizProfileProvider(Yahoo(), Settings(finviz_avg_volume='Over 2M'), self.paths,
                                                     downloader=lambda t, s, paths: got.append((t, s.finviz_avg_volume,
                                                                                                s.finviz_countries,
                                                                                                s.finviz_exchanges)))
            p.ticker('AAL').info
        # the rollback: the old Over 50K floor and the script's exchanges
        self.assertEqual(got, [(['profile'], 'Over 50K', 'all', '')])
        self.assertTrue(profile_source.wide_on(self.paths, env={'OSA_SIP_PROFILE_WIDE': 'on'}))
        with tempfile.TemporaryDirectory() as tmp:          # the switch file
            from osa_sip.config import Paths
            sw = Path(tmp) / 'var' / 'osa_sip_run_cpp' / 'profile_wide.off'
            self.assertTrue(profile_source.wide_on(Paths(Path(tmp)), env={}))
            sw.parent.mkdir(parents=True)
            sw.write_text('')
            self.assertFalse(profile_source.wide_on(Paths(Path(tmp)), env={}))

    def test_refresh_reloads_a_newer_table(self):
        import time
        p = profile_source.FinvizProfileProvider(Yahoo(), Settings(), self.paths, downloader=lambda *a: self.fail('download'))
        self.assertEqual(p.ticker('AAOI').info['marketCap'], 5431450000.0)
        self.assertFalse(p.refresh())                                       # the same file: nothing reloaded
        newer = TABLE.replace('5431450000.0', '5500000000.0')
        (self.dir / f"finvizelite_profile_stock_table_20261103_123000_{int(time.time()) + 60}.csv").write_text(newer)
        self.assertTrue(p.refresh())
        self.assertEqual(p.ticker('AAOI').info['marketCap'], 5500000000.0)
        self.assertFalse(p.refresh())

    def test_earnings_text(self):
        self.assertIsNone(profile_source.earnings_epoch(''))
        self.assertIsNone(profile_source.earnings_epoch(float('nan')))
        self.assertEqual(profile_source.earnings_epoch('3/9/2026'), 1773028800)                    # midnight EDT


class NoTokenNoDownload(unittest.TestCase):
    """11/09 00:22:57: the core engine feeder (osa_update.sh start, no Finviz keys in its environment) found the
    profile table stale, ran the free finvizfinance script with the profile table (exit 64, wide and narrow) and
    wrote profile_state.json ok=false. A process without the Elite token, or a reader such as the feeder, never
    downloads and leaves the state file alone."""

    TOKEN = 'tok-SECRET-123'

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.market = self.root / 'var' / 'stock_market_data'
        self.market.mkdir(parents=True)
        self.state = self.root / 'var' / 'osa_sip_run_cpp' / 'profile_state.json'
        self.state.parent.mkdir(parents=True)
        self.state.write_text('{"ok": true, "rows": 11743, "kind": "wide"}')
        root, market = self.root, self.market

        class P:
            pass
        self.paths = P()
        self.paths.root, self.paths.market_data = root, market

    def tearDown(self):
        self.tmp.cleanup()

    def patched_script(self, calls):
        from unittest import mock
        from osa_sip import universe

        def fake(tables, settings, paths):
            calls.append((list(tables), bool(settings.finviz_auth)))
            return 64
        return mock.patch.object(universe, 'run_finviz_script', fake)

    def test_no_token_never_runs_the_script(self):
        calls = []
        with self.patched_script(calls), self.assertLogs('osa_sip.profile_source', 'WARNING') as logs:
            p = profile_source.FinvizProfileProvider(Yahoo(), Settings(finviz_auth=''), self.paths)
            self.assertEqual(p.info('AAOI', Yahoo().ticker('AAOI')), {'longName': 'from yahoo'})
        self.assertEqual(calls, [])
        self.assertIn('no Finviz Elite token', '\n'.join(logs.output))
        self.assertIn('"ok": true', self.state.read_text())          # the last real export's state stays

    def test_reader_never_downloads_even_with_a_token(self):
        calls = []
        with self.patched_script(calls), self.assertLogs('osa_sip.profile_source', 'WARNING') as logs:
            p = profile_source.FinvizProfileProvider(Yahoo(), Settings(finviz_auth=self.TOKEN), self.paths,
                                                     allow_download=False)
            p.tables()
        self.assertEqual(calls, [])
        self.assertNotIn(self.TOKEN, '\n'.join(logs.output))
        self.assertIn('"ok": true', self.state.read_text())

    def test_with_the_token_the_script_runs(self):
        calls = []
        with self.patched_script(calls), self.assertLogs('osa_sip.profile_source') as logs:
            profile_source.FinvizProfileProvider(Yahoo(), Settings(finviz_auth=self.TOKEN), self.paths).tables()
        self.assertEqual([c[1] for c in calls], [True, True])              # wide, then narrow
        self.assertNotIn(self.TOKEN, '\n'.join(logs.output))
        self.assertIn('"ok": false', self.state.read_text())               # a real export that failed is recorded

    def test_a_fresh_table_is_read_without_a_token(self):
        import time
        (self.market / f"finvizelite_profile_stock_table_20261109_040000_{int(time.time())}.csv").write_text(TABLE)
        calls = []
        with self.patched_script(calls):
            p = profile_source.FinvizProfileProvider(Yahoo(), Settings(finviz_auth=''), self.paths,
                                                     allow_download=False)
            self.assertEqual(p.info('AAOI', Yahoo().ticker('AAOI'))['sector'], 'Technology')
        self.assertEqual(calls, [])

    def test_the_engine_feeder_is_a_reader(self):
        from unittest import mock
        from osa_sip import market_feed
        from osa_sip.config import Paths
        with mock.patch.dict(os.environ, {'OSA_SIP_PROFILE': 'finviz', 'OSA_SIP_NEWS': 'yahoo'}):
            p = market_feed.make_provider(Paths(self.root), Settings())
        self.assertIsInstance(p, profile_source.FinvizProfileProvider)
        self.assertFalse(p._allow_download)


if __name__ == '__main__':
    unittest.main()
