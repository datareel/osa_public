# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The SIP features ported from osa_prod (C++ PROD) into this Python development version, 11/20 (parity tables: the
"PROD only" / "BOTH differs" rows of the SIP model). Offline; every file goes into a temporary folder.

    python3 -m unittest tests.test_prod_ports_sip     (from python/osa_sip)
"""

import datetime
import json
import math
import os
import signal
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

import pandas as pd  # noqa: E402

from osa_sip import marketdata  # noqa: E402,F401 - python/ on sys.path
from get_market_data import market_reader as MR  # noqa: E402
from get_market_data.alpaca import provider as AP  # noqa: E402

for _name in ('FINVIZ_AUTH_TOKEN', 'APCA_API_KEY_ID', 'APCA_API_SECRET_KEY', 'OSA_UPLOAD_KEY'):
    os.environ.pop(_name, None)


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
        for k in ('OSA_DATA_FEEDS', 'OSA_YAHOO_CHILD_SOURCE', 'OSA_CORE_MAIN_DATA'):
            os.environ.pop(k, None)
        MR._mode_state.update(got='', file='', mtime=-2)


# ---------------------------------------------------------------------------------------------- regression
class RegressionPorts(TempData):
    def test_factors_clamped_to_sip_caps_and_nan_is_one(self):
        from osa_sip.regression import apply
        self.assertEqual(apply.capped_factor(2.0, {}, 'dip'), 1.15)
        self.assertEqual(apply.capped_factor(0.1, {}, 'stop'), 0.90)
        self.assertEqual(apply.capped_factor(float('nan'), {}, 'target'), 1.0)
        self.assertEqual(apply.capped_factor(None, {}, 'target'), 1.0)
        self.assertEqual(apply.capped_factor(0.5, {'dip': [0.4, 1.0]}, 'dip'), 0.5)     # the doc's sip_caps win
        self.assertEqual(apply.capped_factor(1.05, {'dip': 'bad'}, 'dip'), 1.05)

    def test_hand_edited_frozen_factor_is_clamped_on_a_pick(self):
        from osa_sip.regression import apply
        row = {'Buy_Start': 10.0, 'Reference_Price': 10.5, 'Add_Price': 9.8, 'Stop_Exit': 9.5,
               **{f'Sell_Target_{i}': 10 + i * 0.5 for i in range(1, 5)}, 'Day_Trade_Score': 60.0}
        doc = {'phases': {'regular': {'stop_factor': 5.0}}}
        out = apply.sip_row(dict(row), doc, 'regular')
        self.assertIn('stop x1.20', out.get('Regression_Note', ''))

    def test_history_copy_written_whole(self):
        from osa_sip.regression import store
        path = store.write('sip', {'generated': '2026-11-20T10:00:00', 'phases': {}}, data_dir=self.data)
        hist = list((path.parent / 'history').iterdir())
        self.assertEqual([p.name for p in hist], ['20261120_100000.json'])
        self.assertEqual(json.loads(hist[0].read_text())['model'], 'sip')


# ---------------------------------------------------------------------------------------------- forecast
class ForecastWrites(TempData):
    def test_failed_write_never_renames_and_removes_the_temp(self):
        from osa_sip.forecast import fit
        path = self.data / 'm' / 'forecast_model.json'
        fit.write_model({'v': 1}, str(path))
        with mock.patch('os.fsync', side_effect=OSError(28, 'No space left on device')):
            with self.assertRaises(OSError) as e:
                fit.write_model({'v': 2}, str(path))
        self.assertIn('cannot write', str(e.exception))
        self.assertEqual(json.loads(path.read_text()), {'v': 1})          # the good file stays
        self.assertEqual(sorted(p.name for p in path.parent.iterdir()), ['forecast_model.json'])

    def test_cli_exits_1_on_a_failed_write(self):
        from osa_sip.forecast import cli
        with mock.patch.object(cli, 'cmd_show', side_effect=OSError('cannot write x: disk full')):
            self.assertEqual(cli.main(['--data', str(self.data), 'show']), 1)
        with mock.patch.object(cli, 'cmd_show', side_effect=OSError('another error')):
            with self.assertRaises(OSError):
                cli.main(['--data', str(self.data), 'show'])


# ---------------------------------------------------------------------------------------------- early close
def _bars(day: datetime.date, start='09:30', end='16:00'):
    idx = pd.date_range(f"{day} {start}", f"{day} {end}", freq='5min', tz='America/New_York', inclusive='left')
    return pd.DataFrame({'Open': 1.0, 'High': 1.1, 'Low': 0.9, 'Close': 1.0, 'Volume': 100}, index=idx)


class EarlyClose(TempData):
    def test_regular_session_ends_at_the_early_close(self):
        from osa_sip import validate
        day = datetime.date(2026, 11, 27)
        got = validate.regular_session(_bars(day), day)
        self.assertEqual(got.index.max().strftime('%H:%M'), '12:55')
        normal = datetime.date(2026, 11, 20)
        self.assertEqual(validate.regular_session(_bars(normal), normal).index.max().strftime('%H:%M'), '15:55')

    def test_session_score_windows_follow_the_close(self):
        from osa_sip import session_scores as ss
        self.assertEqual(ss.window('regular', datetime.date(2026, 11, 27)), (570, 780))
        self.assertEqual(ss.window('post', datetime.date(2026, 11, 27)), (780, 1020))
        self.assertEqual(ss.window('post', datetime.date(2026, 11, 20)), (960, 1200))
        self.assertEqual(ss.window('pre', datetime.date(2026, 11, 27)), (240, 570))
        self.assertEqual(ss.list_window('night', datetime.date(2026, 11, 27)), (-240, 240))


# ---------------------------------------------------------------------------------------------- data feeds
class DataFeeds(TempData):
    def flag(self, text):
        (self.data / 'flags').mkdir(exist_ok=True)
        (self.data / 'flags' / 'data_feeds').write_text(text)

    def test_mode_from_flag_file_env_and_default(self):
        self.assertEqual(MR.read_mode_full(str(self.data))[0], 'paid')
        self.flag('# the data feeds\n  free   # owner\n')
        self.assertEqual(MR.read_mode_full(str(self.data))[0], 'free')
        self.flag('cheap\n')
        self.assertEqual(MR.read_mode_full(str(self.data)), ('paid', str(self.data / 'flags' / 'data_feeds'), 'cheap'))
        self.flag('\n# only comments\n')
        self.assertEqual(MR.read_mode_full(str(self.data))[0], 'paid')
        with mock.patch.dict(os.environ, {'OSA_DATA_FEEDS': 'FREE'}):
            self.assertEqual(MR.read_mode_full(str(self.data))[0], 'free')

    def test_mode_follows_an_edit(self):
        self.flag('paid\n')
        self.assertEqual(MR.mode(), 'paid')
        self.flag('free\n')
        st = os.stat(self.data / 'flags' / 'data_feeds')
        os.utime(self.data / 'flags' / 'data_feeds', (st.st_atime, st.st_mtime + 5))
        self.assertEqual(MR.mode(), 'free')
        self.assertEqual(MR.stock_feed(), 'iex')

    def test_order_paid_free_pause_forced(self):
        self.assertEqual(MR.source_order(), ['reader', 'yfinance'])
        self.flag('free\n')
        self.assertEqual(MR.source_order(), ['yfinance', 'reader'])
        self.flag('paid\n')
        MR.set_reader_paused(True)
        self.assertEqual(MR.source_order(), ['yfinance', 'reader'])
        MR.set_reader_paused(False)
        with mock.patch.dict(os.environ, {'OSA_YAHOO_CHILD_SOURCE': 'yfinance'}):
            self.assertEqual(MR.source_order(), ['yfinance'])


class Router(TempData):
    def test_reader_first_then_yfinance_with_the_time_shares(self):
        seen = []

        def reader(args, limit):
            seen.append(('reader', round(limit)))
            raise MR.ChildError('TimeoutError', 'slow')

        def yf(args, limit):
            seen.append(('yfinance', limit))
            return {'bars': [[1, 2, 3, 1, 2, 10]]}

        doc = MR.run(['bars', 'ABC', '5d', '5m'], 60, yfinance=yf, reader=reader)
        self.assertEqual(doc['source'], 'yfinance')
        self.assertEqual(seen[0], ('reader', 24))           # 40 % when yfinance follows
        self.assertTrue(MR.reader_paused())                 # a reader time-out: yfinance first for 5 minutes

    def test_reader_answer_ends_the_pause(self):
        MR.set_reader_paused(True)
        doc = MR.run(['day', 'ABC', '2026-11-20', '5m'], 30, yfinance=lambda a, l: (_ for _ in ()).throw(
            MR.ChildError('DataError', 'none')), reader=lambda a, l: {'bars': [[1, 1, 1, 1, 1, 1]], 'source': 'alpaca_sip'})
        self.assertEqual(doc['source'], 'alpaca_sip')
        self.assertFalse(MR.reader_paused())

    def test_missing_symbols_from_the_backup(self):
        def reader(args, limit):
            return {'bars': {'AAA': [[1, 1, 1, 1, 1, 1]]}, 'missing': ['BBB']}

        def yf(args, limit):
            self.assertEqual(args, ['news_daily', 's', 'e', '30', 'BBB'])
            return {'bars': {'BBB': [[2, 2, 2, 2, 2, 2]]}}

        doc = MR.run(['news_daily', 's', 'e', '30', 'AAA', 'BBB'], 60, yfinance=yf, reader=reader)
        self.assertEqual(sorted(doc['bars']), ['AAA', 'BBB'])
        self.assertNotIn('missing', doc)

    def test_errors_and_non_tickers(self):
        with self.assertRaises(MR.ChildError) as e:
            MR.run_reader(['bars', 'A;rm', '5d', '5m'], 5)
        self.assertEqual(e.exception.type, 'ValueError')
        with self.assertRaises(MR.ChildError) as e:
            MR.run_reader(['bars', 'ABC', '5d', '5m'], 5)            # the reader is off here
        self.assertEqual(e.exception.type, 'FileNotFoundError')
        with self.assertRaises(MR.ChildError) as e:
            MR.parse_answer('{"error": "DataError: no bars"}', 'x')
        self.assertEqual(e.exception.type, 'DataError')
        self.assertTrue(MR.is_ticker('BRK-B') and MR.is_ticker('^GSPC') and not MR.is_ticker("A'B"))

    def test_the_reader_is_called_with_its_deadline(self):
        """The Python market reader (alpaca_reader.dispatch) runs in this process, told the caller's deadline."""
        from get_market_data import alpaca_reader
        seen = {}

        def dispatch(args, deadline):
            seen.update(args=args, deadline=deadline)
            return {'bars': [[1763650800.0, 1, 2, 0.5, 1.5, 100.0]], 'source': 'alpaca_sip'}

        with mock.patch.dict(os.environ, {'OSA_MARKET_READER': 'on', 'APCA_API_KEY_ID': 'k', 'APCA_API_SECRET_KEY': 's'}):
            doc = MR.run_reader(['bars', 'ABC', '5d', '5m'], 10, dispatch=dispatch)
            self.assertEqual(seen['args'], ['bars', 'ABC', '5d', '5m'])
            self.assertTrue(time.time() < seen['deadline'] <= time.time() + 10)
            self.assertEqual(doc['source'], 'alpaca_sip')

            def failing(args, deadline):
                raise alpaca_reader.ReaderError('DataError', 'no price history returned for ABC')
            with self.assertRaises(MR.ChildError) as e:
                MR.run_reader(['bars', 'ABC', '5d', '5m'], 10, dispatch=failing)
            self.assertEqual((e.exception.type, str(e.exception)), ('DataError', 'DataError: no price history returned for ABC'))

            def slow(args, deadline):
                time.sleep(3)
            with self.assertRaises(MR.ChildError) as e:
                MR.run_reader(['bars', 'ABC', '5d', '5m'], 0.5, dispatch=slow)
            self.assertEqual(e.exception.type, 'TimeoutError')

    def test_clean_rows_skips_null_prices(self):
        rows = MR.clean_rows([[1, 1, 1, 1, 1, None], [2, None, 1, 1, 1, 5], [3, float('nan'), 1, 1, 1, 5],
                              [4, 1, 1, 1, 1, float('nan')], 'bad'])
        self.assertEqual(rows, [[1.0, 1.0, 1.0, 1.0, 1.0, 0], [4.0, 1.0, 1.0, 1.0, 1.0, 0]])


class FakeYahoo:
    throttle = None

    def __init__(self, frame=None, fail=False):
        self.frame, self.fail, self.calls = frame, fail, []

    def history(self, symbol, period, interval, prepost=False):
        self.calls.append(('history', symbol))
        if self.fail:
            raise AP.DataError('yahoo down')
        return self.frame if self.frame is not None else pd.DataFrame()

    def history_day(self, symbol, day, interval='5m'):
        self.calls.append(('day', symbol))
        if self.fail:
            raise AP.DataError('yahoo down')
        return self.frame if self.frame is not None else pd.DataFrame()

    def history_many(self, symbols, interval='1d', chunk=40, prepost=False, **kw):
        self.calls.append(('many', tuple(symbols)))
        return {s: self.frame for s in symbols if self.frame is not None}


class ReaderProvider(TempData):
    T0 = int(pd.Timestamp('2026-11-20 10:00', tz='America/New_York').timestamp())

    def reader(self, args, limit):
        if args[1] == 'BAD':
            raise MR.ChildError('DataError', 'no bars')
        return {'bars': [[self.T0, 1, 2, 0.5, 1.5, 100], [self.T0 + 300, None, 2, 1, 1, 1],
                         [self.T0 + 600, 1.5, 2, 1, 1.8, None]], 'source': 'alpaca_sip'}

    def test_reader_frame_shape_and_backup(self):
        y = FakeYahoo(frame=_bars(datetime.date(2026, 11, 20)))
        p = AP.ReaderFirstYahoo(y, reader=self.reader)
        df = p.history('ABC', '5d', '5m')
        self.assertEqual(df.attrs['source'], 'alpaca_sip')
        self.assertEqual(len(df), 2)                                  # the null price bar dropped
        self.assertEqual(int(df['Volume'].iloc[1]), 0)
        self.assertEqual(str(df.index.tz), 'America/New_York')
        self.assertEqual(y.calls, [])
        df = p.history('BAD', '5d', '5m')                             # reader fails: yfinance answers
        self.assertEqual(y.calls, [('history', 'BAD')])
        self.assertEqual(len(df), len(_bars(datetime.date(2026, 11, 20))))

    def test_free_feeds_yfinance_first(self):
        (self.data / 'flags').mkdir()
        (self.data / 'flags' / 'data_feeds').write_text('free\n')
        y = FakeYahoo(frame=_bars(datetime.date(2026, 11, 20)))
        p = AP.ReaderFirstYahoo(y, reader=self.reader)
        p.history_day('ABC', datetime.date(2026, 11, 20))
        self.assertEqual(y.calls, [('day', 'ABC')])

    def test_history_many_reader_then_bulk_yfinance(self):
        y = FakeYahoo(frame=_bars(datetime.date(2026, 11, 20)))
        p = AP.ReaderFirstYahoo(y, reader=self.reader)
        out = p.history_many(['ABC', 'BAD'], period='5d', interval='5m')
        self.assertEqual(sorted(out), ['ABC', 'BAD'])
        self.assertEqual(out['ABC'].attrs['source'], 'alpaca_sip')
        self.assertEqual(y.calls, [('many', ('BAD',))])

    def test_empty_everywhere_returns_the_empty_frame(self):
        p = AP.ReaderFirstYahoo(FakeYahoo(), reader=self.reader)
        self.assertTrue(p.history('BAD', '5d', '5m').empty)

    def test_alpaca_first_provider_yahoo_first(self):
        y = FakeYahoo(fail=True)
        p = AP.AlpacaFirstProvider(y, feed='iex', yahoo_first=True)
        frame = _bars(datetime.date(2026, 11, 20))
        with mock.patch.object(p, '_alpaca_history', return_value=(frame, '')):
            df = p.history('ABC', '5d', '5m')
        self.assertEqual(df.attrs['source'], 'alpaca_iex')
        with mock.patch.object(p, '_alpaca_history', return_value=(None, 'alpaca: no bars')):
            with self.assertRaises(AP.DataError):
                p.history('ABC', '5d', '5m')

    def test_make_provider_follows_the_switch(self):
        self.assertFalse(AP.make_provider().yahoo_first)
        (self.data / 'flags').mkdir()
        (self.data / 'flags' / 'data_feeds').write_text('free\n')
        p = AP.make_provider()
        self.assertTrue(p.yahoo_first)
        self.assertEqual(p.feed, 'iex')
        self.assertIsInstance(p.yahoo, AP.ReaderFirstYahoo)


class LevelMapOptions(TempData):
    def test_reader_contracts_first_and_yahoo_backup(self):
        from osa_sip.bots import levels

        class O:
            @staticmethod
            def yahoo_contracts(tk, today, near_days=30, max_expiries=3):
                return [{'type': 'C', 'expiry': today, 'strike': 5.0, 'volume': 1.0, 'oi': 7.0}]

        def run(args, limit, yfinance=None):
            self.assertEqual(args, ['news_options', 'ABC', '2026-11-20', str(levels.OPTIONS_DAYS), '2'])
            return {'contracts': [{'type': 'P', 'expiry': '2026-11-21', 'strike': 4.5, 'volume': 3, 'oi': 9}],
                    'source': 'alpaca_opra'}

        rows, src = levels.reader_contracts('ABC', datetime.date(2026, 11, 20), O, run=run)
        self.assertEqual((src, rows[0]['type'], rows[0]['expiry']), ('alpaca_opra', 'P', datetime.date(2026, 11, 21)))
        with mock.patch.dict(os.environ, {'OSA_YAHOO_CHILD_SOURCE': 'yfinance'}):
            rows, src = levels.reader_contracts('ABC', datetime.date(2026, 11, 20), O)
        self.assertEqual((src, rows[0]['strike']), ('yahoo', 5.0))


# ---------------------------------------------------------------------------------------------- validate bars
class ValidateBars(TempData):
    def test_frame_lines_skip_nan_prices(self):
        from osa_sip import validate_cpp
        df = _bars(datetime.date(2026, 11, 20)).iloc[:3].copy()
        df.iloc[1, df.columns.get_loc('Close')] = math.nan
        df['Volume'] = df['Volume'].astype(float)
        df.iloc[2, df.columns.get_loc('Volume')] = math.nan
        lines = validate_cpp.frame_lines('ABC', df)
        self.assertEqual(len(lines), 2)
        self.assertEqual(lines[1]['v'], 0)
        df.iloc[:, df.columns.get_loc('Open')] = math.nan
        self.assertEqual(validate_cpp.frame_lines('ABC', df), [{'s': 'ABC', 'empty': True}])

    def test_bars_child_refuses_non_tickers_and_bounds_each_symbol(self):
        from osa_sip import validate_cpp

        class Slow:
            def history_day(self, s, day, interval='5m'):
                if s == 'SLOW':
                    threading.Event().wait(2)       # not time.sleep: another test's leaked sleep patch made it instant
                return _bars(day).iloc[:1]

        out = Path(self.tmp.name) / 'bars.jsonl'
        args = mock.Mock(request_delay=0, record=None, inputs=None, day='2026-11-20',
                         symbols="ABC,A'B,SLOW", out=str(out))
        with mock.patch.object(validate_cpp, 'provider_for', return_value=Slow()), \
                mock.patch.object(validate_cpp, 'DAY_BARS_BUDGET', 0.5):
            self.assertEqual(validate_cpp.bars_child(args), 0)
        lines = [json.loads(x) for x in out.read_text().splitlines()]
        self.assertEqual(lines[0]['s'], 'ABC')
        self.assertEqual(lines[1], {'s': "A'B", 'error': 'ValueError: not a ticker'})
        self.assertTrue(lines[2]['error'].startswith('TimeoutError'))


# ---------------------------------------------------------------------------------------------- manager
class ManagerPorts(unittest.TestCase):
    def test_side_job_gets_sigkill_30s_after_term(self):
        from osa_sip import manager as m
        proc = mock.Mock(pid=4242)
        with mock.patch('os.killpg') as kill:
            m.job_over_limit('night list', proc, 0.0, 300, 299)
            m.job_over_limit('night list', proc, 0.0, 300, 301)
            m.job_over_limit('night list', proc, 0.0, 300, 331)
        self.assertEqual([c.args for c in kill.call_args_list], [(4242, signal.SIGTERM), (4242, signal.SIGKILL)])

    def test_exit_5_is_no_score_slot_done_alert_after_three(self):
        from osa_sip import manager as m
        with tempfile.TemporaryDirectory() as tmp:
            files = m.Files(os.path.join(tmp, 'mgr'))
            files.create()
            with open(files.config, 'w') as f:
                json.dump({'days': []}, f)
            mgr = m.Manager(files, data_dir=os.path.join(tmp, 'data'), repo=tmp, auth_file='',
                            log_dir=os.path.join(tmp, 'logs'))
            alerts = []
            mgr.alert = alerts.append
            for i in range(4):
                mgr.run = {'pid': 1, 'start': 1000.0 + i, 'profile': 'fast', 'kind': 'slot', 'reason': 't', 'stages': {},
                           'estimate': 60.0, 'log': 'x'}
                mgr.proc = mock.Mock()
                mgr.finish(1100.0 + i, m.EXIT_NO_SCORE)
            self.assertEqual(mgr.view.last_result, 'no_score')
            self.assertEqual(mgr.view.last_ok_start, 1003.0)           # the slot is done: no 2 minute retries
            self.assertEqual(len(alerts), 1)                           # one alert at the third in a row
            hist = m.read_history(files.history)
            self.assertTrue(all(h['result'] == 'no_score' and not h['use_for_estimate'] for h in hist))
            again = m.Manager(files, data_dir=os.path.join(tmp, 'data'), repo=tmp, auth_file='',
                              log_dir=os.path.join(tmp, 'logs'))
            self.assertEqual((again.no_score_streak, again.view.last_ok_start), (4, 1003.0))


class NoScoreRunner(unittest.TestCase):
    def test_cpp_no_score_with_python_empty_publishes_nothing(self):
        from osa_sip import runner
        res = mock.Mock(results=pd.DataFrame(), pool_fallback=None)
        rec = runner.publish_cpp_late(None, None, res, None, {'published': 'none', 'no_score': True,
                                                              '_pending': 'no_score', 'why': 'w'})
        self.assertEqual((rec['published'], rec['no_score']), ('none', True))
        self.assertEqual(runner.publish_failed(rec), '')

    def test_cli_exit_code(self):
        from osa_sip import cli
        self.assertEqual(cli.EXIT_NO_SCORE, 5)
        from osa_sip import manager
        self.assertEqual(manager.EXIT_NO_SCORE, cli.EXIT_NO_SCORE)


# ---------------------------------------------------------------------------------------------- settings
class DriverSettings(unittest.TestCase):
    def test_fetch_source_default_is_cpp(self):
        from osa_sip.config import Settings
        self.assertEqual(Settings().fetch_source, 'cpp')

    def test_generated_header_reads_back_and_checks(self):
        from osa_sip import driver_settings as ds
        recs = ds.records()
        text = ds.render(recs)
        self.assertEqual(ds.read_header(text), recs)
        self.assertEqual(ds.differences(recs, ds.read_header(text)), [])
        self.assertNotIn('finviz_auth', recs['SETTINGS_DEFAULTS_JSON'])
        flags = {f['opt']: f for f in recs['SETTINGS_FLAGS_JSON']}
        self.assertEqual(flags['--no-alpaca-gainers'], {'opt': '--no-alpaca-gainers', 'takes': False, 'type': '',
                                                        'field': 'alpaca_gainers', 'value': False})
        self.assertTrue(flags['--download-workers'].get('min1'))
        self.assertTrue(flags['--finviz-tables'].get('split'))

    def test_against_the_prod_copy_only_fetch_source_differs(self):
        from osa_sip import driver_settings as ds
        copy = ds.REPO / 'osa_prod' / 'cpp' / 'osa_sip_driver' / 'sip_settings_defaults.h'
        self.assertTrue(copy.exists(), copy)
        lines = ds.differences(ds.records(), ds.read_header(copy.read_text()))
        self.assertTrue(all('fetch_source' in ln for ln in lines), lines)


if __name__ == '__main__':
    unittest.main()
