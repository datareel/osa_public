# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The second round of SIP features ported from osa_prod (C++ PROD) into this Python development version, 11/20 (the SIP
parity recheck rows to DEV): the screens and the Finviz picks follow the data feeds switch, the next-day scan follows
the early closes, the info modes of the market reader (toxicity yahoo_info, the engine feeder's engine_info),
OSA_SIP_NEWS=yahoo gives no news, the driver's news .json record, --print-settings and
osa_sip_validate.sh --confidence. Offline; every file goes into a temporary folder.

    python3 -m unittest tests.test_prod_ports_sip_r2     (from python/osa_sip)
"""

import datetime
import io
import json
import logging
import os
import subprocess
import sys
import tempfile
import textwrap
import types
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
sys.path.insert(0, str(HERE.parent))

import pandas as pd  # noqa: E402

from osa_sip import marketdata  # noqa: E402,F401 - python/ on sys.path
from get_market_data import market_reader as MR  # noqa: E402
from get_market_data.alpaca import provider as AP  # noqa: E402

for _name in ('FINVIZ_AUTH_TOKEN', 'APCA_API_KEY_ID', 'APCA_API_SECRET_KEY', 'OSA_UPLOAD_KEY'):
    os.environ.pop(_name, None)

ET = 'America/New_York'


class TempData(unittest.TestCase):
    """A scratch data folder for OSA_DATA / OSAdata / OSAvar (never the live ~/osa_data)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.data = Path(self.tmp.name) / 'data'
        self.data.mkdir()
        env = {'OSA_DATA': str(self.data), 'OSAdata': str(self.data), 'OSAvar': str(self.data / 'var'),
               'OSA_MARKET_READER': 'off', 'OSA_YAHOO_CHILD_LOG': '0',
               'OSA_DATA_FEEDS_LOG': '0'}
        p = mock.patch.dict(os.environ, env)
        p.start()
        self.addCleanup(p.stop)
        for k in ('OSA_DATA_FEEDS', 'OSA_YAHOO_CHILD_SOURCE', 'OSA_CORE_MAIN_DATA', 'OSA_SIP_NEWS'):
            os.environ.pop(k, None)
        MR._mode_state.update(got='', file='', mtime=-2)

    def free(self):
        (self.data / 'flags').mkdir(exist_ok=True)
        (self.data / 'flags' / 'data_feeds').write_text('free\n')


# ---------------------------------------------------------------------------------------------- the screens
class FreeScreens(TempData):
    def settings(self, **kw):
        from osa_sip.config import Settings
        return Settings(tech_gate=False, **kw)

    def paths(self):
        from osa_sip.config import Paths
        p = Paths(self.data)
        p.create()
        return p

    def test_source_chain(self):
        from osa_sip import universe as U
        self.assertEqual(U.source_chain('auto'), ('finviz', 'nasdaq', 'yahoo'))
        self.assertEqual(U.source_chain('auto', True), ('nasdaq', 'yahoo'))
        self.assertEqual(U.source_chain('other', True), ('nasdaq', 'yahoo'))
        self.assertEqual(U.source_chain('finviz', True), ('finviz',))
        self.assertEqual(U.source_chain('seed', True), ('seed',))

    def test_elite_token_is_empty_with_the_free_feeds(self):
        from osa_sip import universe as U
        st = self.settings(finviz_auth='tok')
        self.assertEqual(U.elite_token(st), 'tok')
        self.free()
        self.assertEqual(U.elite_token(st), '')
        with mock.patch.dict(os.environ, {'OSA_DATA_FEEDS': 'paid'}):
            self.assertEqual(U.elite_token(st), 'tok')

    def test_auto_is_nasdaq_then_yahoo_and_no_finviz_request(self):
        from osa_sip import universe as U
        self.free()
        calls = []
        nasdaq = [{'symbol': 'AAA', 'name': 'Aaa Inc', 'lastsale': '$5.00', 'pctchange': '10%', 'volume': '9000000',
                   'marketCap': '100000000', 'sector': 'Tech', 'industry': 'Software', 'country': 'United States'}]
        with self.assertLogs('osa_sip.universe', level='INFO') as cm:
            df = U.build_universe(self.settings(source='auto', finviz_auth='tok'), self.paths(),
                                  finviz_downloader=lambda *a, **k: calls.append(a),
                                  nasdaq_downloader=lambda: nasdaq, yahoo_screener=lambda n, c: [])
        self.assertEqual(calls, [])
        self.assertEqual(list(df['Ticker']), ['AAA'])
        self.assertTrue(any('data feeds free: the screens make no Finviz Elite request (--source auto: Nasdaq, '
                            'then Yahoo)' in m for m in cm.output), cm.output)
        self.assertFalse(any('Finviz Elite token not set' in m for m in cm.output))

    def test_auto_falls_to_yahoo_when_nasdaq_fails(self):
        from osa_sip import universe as U
        self.free()

        def nasdaq():
            raise RuntimeError('nasdaq down')

        yahoo = [{'symbol': 'BBB', 'shortName': 'Bbb', 'regularMarketPrice': 4.0, 'regularMarketChangePercent': 12.0,
                  'regularMarketVolume': 9e6, 'averageDailyVolume3Month': 3e6, 'marketCap': 1e8,
                  'quoteType': 'EQUITY', 'exchange': 'NMS'}]
        with mock.patch.object(U, 'nasdaq_universe', side_effect=RuntimeError('nasdaq down')):
            df = U.build_universe(self.settings(source='auto', finviz_auth='tok'), self.paths(),
                                  finviz_downloader=lambda *a, **k: self.fail('a Finviz request'),
                                  nasdaq_downloader=nasdaq, yahoo_screener=lambda n, c: yahoo)
        self.assertEqual(list(df['Ticker']), ['BBB'])

    def test_finviz_source_reads_only_saved_tables_when_free(self):
        from osa_sip import universe as U
        self.free()
        paths = self.paths()
        calls = []
        with self.assertRaises(RuntimeError):            # no saved table: nothing read, nothing downloaded
            U.finviz_universe(self.settings(finviz_tables=('overview',), finviz_auth='tok'), paths,
                              downloader=lambda *a: calls.append(a))
        self.assertEqual(calls, [])
        name = U.finviz_file_name('overview', datetime.datetime.now()).replace('finvizfinance_', 'finvizelite_')
        pd.DataFrame([{'Ticker': 'RUN', 'Price': 5.0, 'Average Volume': 9e6, 'Change': '12%'}]).to_csv(
            paths.market_data / name, index=False)
        df = U.finviz_universe(self.settings(finviz_tables=('overview',), finviz_auth='tok'), paths,
                               downloader=lambda *a: calls.append(a))
        self.assertEqual(list(df['Ticker']), ['RUN'])
        self.assertEqual(calls, [])

    def test_movers_and_gainers_make_no_elite_request_when_free(self):
        from osa_sip import universe as U
        self.free()

        class Client:
            def export_table(self, *a, **k):
                raise AssertionError('an Elite request with the free feeds')

        st = self.settings(finviz_auth='tok')
        paths = self.paths()
        self.assertTrue(U.finviz_movers(st, paths, client=Client()).empty)
        self.assertTrue(U.finviz_gainers(st, paths, client=Client()).empty)
        self.assertTrue(U.afterhours_gainers(st, paths, client=Client()).empty)

    def test_paid_movers_still_ask_with_the_token(self):
        from osa_sip import universe as U
        seen = []

        class Client:
            def export_table(self, table, token, **k):
                seen.append(token)
                return pd.DataFrame()

        U.finviz_movers(self.settings(finviz_auth='tok'), self.paths(), client=Client())
        self.assertTrue(seen and set(seen) == {'tok'})


class FinvizPicksFree(TempData):
    def test_after_run_skipped_with_the_free_feeds(self):
        from osa_sip import finviz_picks as fp
        self.free()

        def fetch(*a, **k):
            raise AssertionError('a Finviz request with the free feeds')

        settings = types.SimpleNamespace(finviz_auth='tok', model_params=None)
        with self.assertLogs('osa_sip.finviz_picks', level='INFO') as cm:
            st = fp.after_run(types.SimpleNamespace(root=self.data), settings, types.SimpleNamespace(results=None),
                              datetime.datetime(2026, 11, 20, 9, 0), {'OSA_FINVIZ_PICKS': 'on'}, fetch)
        self.assertIsNone(st)
        self.assertTrue(any('the free data feeds (no Finviz Elite), skipped' in m for m in cm.output))


# ---------------------------------------------------------------------------------------------- next-day scan
class NextdayEarlyClose(TempData):
    @staticmethod
    def bars(day: str, start: str, end: str, last_volume: int = 1000) -> pd.DataFrame:
        idx = pd.date_range(f'{day} {start}', f'{day} {end}', freq='5min', tz=ET, inclusive='left')
        vol = [100] * len(idx)
        return pd.DataFrame({'Open': 10.0, 'High': 10.5, 'Low': 9.5, 'Close': 10.0, 'Volume': vol}, index=idx)

    def table(self):
        from osa_sip import market_calendar
        return market_calendar.merge(None)

    def test_regular_session_and_after_hours_follow_the_close(self):
        from osa_sip import nextday_scan as N
        day = datetime.date(2026, 11, 27)                   # a 13:00 early close (built-in list)
        df = pd.concat([self.bars('2026-11-27', '09:30', '13:00'), self.bars('2026-11-27', '13:00', '17:00')])
        df.loc[df.index[-1], 'Close'] = 11.0                # the last after-hours bar (16:55)
        f = N.intraday_features(df, day, self.table())
        reg = 42                                            # 9:30-13:00 in 5 minute bars
        self.assertAlmostEqual(f['last30'], 6 / reg)        # 12:30-13:00
        self.assertAlmostEqual(f['last60'], 12 / reg)       # 12:00-13:00
        self.assertAlmostEqual(f['ah_move'], 0.1)           # 13:00-17:00 is the after hours
        self.assertAlmostEqual(f['ah_vol_share'], 48 / reg)

    def test_normal_day_unchanged(self):
        from osa_sip import nextday_scan as N
        day = datetime.date(2026, 11, 20)
        df = pd.concat([self.bars('2026-11-20', '09:30', '16:00'), self.bars('2026-11-20', '16:00', '20:00')])
        f = N.intraday_features(df, day, self.table())
        self.assertAlmostEqual(f['last30'], 6 / 78)
        self.assertAlmostEqual(f['last60'], 12 / 78)
        self.assertAlmostEqual(f['ah_vol_share'], 48 / 78)

    def test_default_phase(self):
        from osa_sip import nextday_scan as N
        t = self.table()
        at = lambda s: datetime.datetime.fromisoformat(s)   # noqa: E731
        self.assertEqual(N.default_phase(at('2026-11-20T18:59'), t), 'close')
        self.assertEqual(N.default_phase(at('2026-11-20T19:00'), t), 'after')
        self.assertEqual(N.default_phase(at('2026-11-27T15:59'), t), 'close')
        self.assertEqual(N.default_phase(at('2026-11-27T16:00'), t), 'after')   # 19:00 moved back 3 hours

    def test_early_closes_read_from_the_data_folder(self):
        from osa_sip import nextday_scan as N
        from osa_sip import market_calendar
        market_calendar._cache.clear()
        self.assertEqual(N.early_closes(self.data).get('2026-11-27'), 13 * 60)


# ---------------------------------------------------------------------------------------------- info modes
class InfoModes(TempData):
    def test_reader_first_missing_keys_from_the_backup(self):
        def reader(args, limit):
            self.assertEqual(args, ['engine_info', 'ABC'])
            return {'info': {'floatShares': 5e6, 'marketCap': 1e8, 'longName': 'Abc Inc', 'shortName': 'Abc',
                             'sector': 'Tech', 'industry': 'Software', 'shortPercentOfFloat': 0.1,
                             'shortRatio': 1.5}, 'source': 'finviz'}

        def yf(args, limit):
            return {'info': {'sharesShort': 4e5, 'floatShares': 1.0}}

        doc = MR.run(['engine_info', 'ABC'], 30, yfinance=yf, reader=reader)
        self.assertEqual(doc['info']['sharesShort'], 4e5)   # filled
        self.assertEqual(doc['info']['floatShares'], 5e6)   # the reader's kept
        self.assertEqual(doc['source'], 'finviz')

    def test_backup_not_asked_when_complete(self):
        full = {k: 1 for k in MR.INFO_REQUIRED['engine_info']}
        doc = MR.run(['engine_info', 'ABC'], 30, yfinance=lambda a, l: self.fail('backup asked'),
                     reader=lambda a, l: {'info': dict(full)})
        self.assertEqual(doc['info'], full)

    def test_yahoo_info_ok_and_split_keys(self):
        def reader(args, limit):
            return {'ok': False, 'fund': {}, 'note': 'no quote summary', 'source': 'finviz'}

        def yf(args, limit):
            return {'ok': True, 'fund': {'EPS_TTM': -1.2, 'Last_Split_Factor': '1:10',
                                         'Last_Split_Date': '2026-01-05'}}

        doc = MR.run(['yahoo_info', 'ABC'], 30, yfinance=yf, reader=reader)
        self.assertTrue(doc['ok'])
        self.assertNotIn('note', doc)
        self.assertEqual(doc['fund'], {'EPS_TTM': -1.2, 'Last_Split_Factor': '1:10', 'Last_Split_Date': '2026-01-05'})

    def test_free_feeds_yfinance_first_reader_fills(self):
        self.free()
        order = []

        def reader(args, limit):
            order.append('reader')
            return {'info': {'sector': 'Tech'}}

        def yf(args, limit):
            order.append('yfinance')
            return {'info': {'marketCap': 2e8}}

        doc = MR.run(['engine_info', 'ABC'], 30, yfinance=yf, reader=reader)
        self.assertEqual(order, ['yfinance', 'reader'])
        self.assertEqual(doc['info'], {'marketCap': 2e8, 'sector': 'Tech'})

    def test_toxicity_fundamentals_reader_first(self):
        from osa_sip import tox_flags as T
        yf = {'ok': True, 'fund': {'EPS_TTM': 0.5, 'Price_To_Book': 2.0, 'Last_Split_Factor': '1:5'}}
        with mock.patch.object(T, 'yahoo_fundamentals_yf', return_value=yf) as backup:
            doc = T.yahoo_fundamentals('ABC', reader=lambda a, l: {'ok': True, 'fund': {
                k: 1 for k in MR.INFO_REQUIRED['yahoo_info']}, 'source': 'finviz'})
            backup.assert_not_called()
            self.assertEqual(doc['source'], 'finviz')
            doc = T.yahoo_fundamentals('ABC', reader=lambda a, l: (_ for _ in ()).throw(
                MR.ChildError('FetchError', 'down')))
            self.assertEqual(doc['fund'], yf['fund'])
            self.assertEqual(doc['source'], 'yfinance')

    def test_reader_info_ticker_and_the_feeder(self):
        from osa_sip import market_feed

        class Ticker:
            info = {'longName': 'Abc Inc', 'sector': 'Tech', 'earningsTimestamp': 1, 'sharesShort': 7}
            news = ['n']

        class Yahoo:
            def ticker(self, symbol):
                return Ticker()

        reader = lambda a, l: {'info': {'longName': 'Abc (Finviz)'}}   # noqa: E731
        p = AP.ReaderFirstYahoo(Yahoo(), reader=reader)
        self.assertIsInstance(p.ticker('ABC'), Ticker)          # no info mode: yfinance's ticker as before
        self.assertTrue(market_feed.reader_info(p))
        t = p.ticker('ABC')
        self.assertEqual(t.news, ['n'])
        self.assertEqual(t.info, {'longName': 'Abc (Finviz)', 'sector': 'Tech', 'sharesShort': 7})
        with mock.patch.dict(os.environ, {'OSA_YAHOO_CHILD_SOURCE': 'yfinance'}):
            self.assertEqual(p.ticker('ABC').info, {'longName': 'Abc Inc', 'sector': 'Tech', 'sharesShort': 7})
        self.assertFalse(market_feed.reader_info(object()))

    def test_feeder_stack_reads_info_reader_first(self):
        from osa_sip import market_feed
        from osa_sip.config import Paths, Settings
        with mock.patch.dict(os.environ, {'OSA_SIP_PROFILE': 'yahoo', 'OSA_SIP_CACHE': 'on'}):
            p = market_feed.make_provider(Paths(self.data), Settings())
        inner = p
        while not isinstance(inner, AP.ReaderFirstYahoo):
            inner = getattr(inner, '_provider', None) or inner.yahoo
        self.assertEqual(inner.info_mode, 'engine_info')

    def test_feeder_never_writes_the_info_cache(self):
        from osa_sip import datacache, market_feed
        c = datacache.CachingProvider(object(), Path(self.tmp.name) / 'cache')
        market_feed.keep_info_cache_read_only(c)
        c.cache.put('info', 'ABC', {'a': 1})
        c.cache.put('news', 'ABC', ['x'])
        self.assertIsNone(c.cache.get('info', 'ABC'))
        self.assertEqual(c.cache.get('news', 'ABC')[1], ['x'])


# ---------------------------------------------------------------------------------------------- news
class NewsPorts(TempData):
    def test_yahoo_news_is_no_news(self):
        from osa_sip import news_source

        class Inner:
            def ticker(self, symbol):
                return types.SimpleNamespace(news=[{'title': 'yfinance answer'}])

        p = news_source.NewsStackProvider(Inner(), self.data, coverage=types.SimpleNamespace(covered=lambda s: True))
        with mock.patch.dict(os.environ, {'OSA_SIP_NEWS': 'yahoo'}):
            self.assertEqual(p.ticker('ABC').news, [])
            self.assertEqual(p.news_hot(60), [])
            self.assertEqual(p.prefetch_news(['ABC']), 0)

    def test_driver_json_record_newer_wins(self):
        from osa_sip import datacache, news_source
        now = [1_800_000_000.0]
        cache = datacache.DiskCache(Path(self.tmp.name) / 'cache', clock=lambda: now[0] - 100)
        p = news_source.NewsStackProvider(object(), self.data, cache=cache, clock=lambda: now[0])
        self.assertIsNone(p.cached('ABC'))
        cache.put(news_source.CACHE_KIND, 'ABC', [{'id': 'pkl'}])
        self.assertEqual(p.cached('ABC'), [{'id': 'pkl'}])
        j = Path(self.tmp.name) / 'cache' / news_source.CACHE_KIND / 'ABC.json'
        j.write_text(json.dumps({'fetched': now[0] - 10, 'value': [{'id': 'json'}]}))
        self.assertEqual(p.cached('ABC'), [{'id': 'json'}])
        j.write_text(json.dumps({'fetched': now[0] - 500, 'value': [{'id': 'old json'}]}))
        self.assertEqual(p.cached('ABC'), [{'id': 'pkl'}])
        j.write_text('not json')
        self.assertEqual(p.cached('ABC'), [{'id': 'pkl'}])
        (Path(self.tmp.name) / 'cache' / news_source.CACHE_KIND / 'ABC.pkl').unlink()
        j.write_text(json.dumps({'fetched': now[0] - 2000, 'value': []}))
        self.assertIsNone(p.cached('ABC'))                  # stale
        j.write_text(json.dumps({'fetched': now[0] - 5, 'value': []}))
        self.assertEqual(p.cached('ABC'), [])


# ---------------------------------------------------------------------------------------------- --print-settings
class PrintSettings(TempData):
    def test_prints_the_record_and_runs_nothing(self):
        from osa_sip import cli
        out = io.StringIO()
        with mock.patch('sys.stdout', out), mock.patch.dict(os.environ, {'FINVIZ_AUTH_TOKEN': 'secret-token'}):
            rc = cli.main(['--print-settings', '--data-dir', str(self.data), '--candidates', '7'])
        self.assertEqual(rc, cli.EXIT_OK)
        rec = json.loads(out.getvalue())
        self.assertEqual(rec['candidates'], 7)
        self.assertNotIn('finviz_auth', rec)
        self.assertNotIn('secret-token', out.getvalue())
        for k in ('model_params', 'etf_effective', 'etf_overrides', 'premium_effective', 'market_regime'):
            self.assertIn(k, rec)
        self.assertIsInstance(rec['etf_effective'], dict)
        self.assertFalse((self.data / 'screeners' / 'sip' / '.osa_sip.lock').exists())
        self.assertFalse((self.data / 'logs').exists())

    def test_regime_not_written_back(self):
        from osa_sip import market_regime
        with mock.patch.object(market_regime, '_for_run_python', return_value=({'regime': 'x'}, True)), \
                mock.patch.object(market_regime, '_gated', side_effect=lambda root, cmd, rec, args: rec), \
                mock.patch.object(market_regime, 'engine', return_value=('python', 'test')), \
                mock.patch.object(market_regime, 'write') as write:
            market_regime.for_run(self.data, datetime.datetime(2026, 11, 20, 10, 0), write_back=False)
            write.assert_not_called()
            market_regime.for_run(self.data, datetime.datetime(2026, 11, 20, 10, 0))
            write.assert_called_once()


# ---------------------------------------------------------------------------------------------- validate script
class ValidateConfidence(unittest.TestCase):
    def run_script(self, *args):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        data = root / 'data'
        (data / 'logs').mkdir(parents=True)
        (data / 'all_stocks').mkdir()
        stub = root / 'python3'
        stub.write_text(textwrap.dedent(f'''\
            #!/bin/sh
            echo "$@" >> {root}/calls.txt
            exit 0
            '''))
        stub.chmod(0o755)
        env = {'PATH': '/usr/bin:/bin', 'HOME': str(root), 'OSAdata': str(data), 'OSA_UPLOAD': '0',
               'OSA_PYTHON': str(stub), 'OSA_PUBLIC_REPO': str(REPO), 'TZ': ET,
               'OSA_KEYS_SKIP': '1'}
        p = subprocess.run(['bash', str(REPO / 'automate' / 'osa_sip_validate.sh'), *args], env=env,
                           capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL)
        calls = (root / 'calls.txt').read_text().splitlines() if (root / 'calls.txt').exists() else []
        return p, calls, data

    def test_confidence_alone_refreshes_the_model_only(self):
        p, calls, data = self.run_script('--confidence')
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(len(calls), 1)
        self.assertIn('--confidence', calls[0])
        self.assertNotIn('--validate', calls[0])
        self.assertIn('confidence refresh', p.stdout)
        self.assertFalse((data / 'all_stocks' / 'osa_sip_validate_last_update.txt').exists())
        self.assertTrue(list((data / 'logs').glob('osa_sip_validate_confidence_*.log')))


if __name__ == '__main__':
    unittest.main()
