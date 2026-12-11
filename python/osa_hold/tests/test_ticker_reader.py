# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The per-ticker reads on the paid / free feeds (get_market_data/ticker_reader.py, the osa_prod twin of yahoo_serve.h
and data_feeds.h): the switch, the backup rules, the score key fills, the C++ child (a fake one here), replay and the
decoded yfinance shapes. Offline: no network, no keys."""

import json
import os
import shutil
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..', '..'))

from get_market_data import ticker_reader as TR  # noqa: E402

ENV = ('OSA_DATA_FEEDS', 'OSA_YAHOO_SOURCE', 'OSA_TICKER_READER', 'OSA_YAHOO_SERVE_QUIET', 'OSA_TAM_REPLAY',
       'OSA_TAM_RECORD', 'OSA_YAHOO_BACKUP_TIMEOUT', 'OSA_YAHOO_SERVE_TIMEOUT', 'OSA_CORE_MAIN_DATA',
       'OSA_TICKER_READER_OFF')

FAKE_CHILD = textwrap.dedent('''
    import json, sys, time
    first = json.loads(sys.stdin.readline())
    feed = sys.argv[sys.argv.index('--feed') + 1] if '--feed' in sys.argv else 'paid'
    print(json.dumps({'ready': True}), flush=True)
    for line in sys.stdin:
        req = json.loads(line)
        if req.get('quit'):
            break
        op = req.get('op')
        if op == 'hang':
            time.sleep(30)
        if op == 'die':
            sys.exit(3)
        if op == 'history':
            out = {'bars': {'tz': None, 'index': ['2026-11-18 00:00:00', '2026-11-19 00:00:00'], 'o': [1.0, 2.0],
                            'h': [1.5, 2.5], 'l': [0.5, 1.5], 'c': [1.2, 2.2], 'v': [100, 200], 'v_dtype': 'int64'}}
        elif op == 'feed':
            out = {'feed': feed, 'init': first}
        else:
            out = {'error': 'op %s is not served' % op, 'type': 'Unavailable'}
        out['throttle'] = {'requests': 1, 'slept': 0}
        print(json.dumps(out), flush=True)
''')


class Fake:
    """A reader answering from a dict (op -> answer), or None for no answer."""

    def __init__(self, name, answers):
        self.name, self.answers = name, answers
        self.asked = []
        self.given_up = self.backup_off = False
        self.failed_in_row = 0

    def exchange(self, req, wait=0, tries=1):
        self.asked.append(req['op'])
        a = self.answers.get(req['op'])
        return json.loads(json.dumps(a)) if a is not None else None

    def launch(self, wait):
        return True

    def stop(self):
        pass


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self._env = {k: os.environ.get(k) for k in ENV + ('OSA_DATA',)}
        for k in ENV:
            os.environ.pop(k, None)
        os.environ['OSA_DATA'] = str(self.dir)
        os.environ['OSA_YAHOO_SERVE_QUIET'] = '1'

    def tearDown(self):
        for k, v in self._env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(self.dir, ignore_errors=True)

    def flag(self, text):
        (self.dir / 'flags').mkdir(exist_ok=True)
        (self.dir / 'flags' / 'data_feeds').write_text(text)

    def reader(self, cpp, py):
        return TR.TickerReader(python_reader=py, cpp_reader=cpp)


class FeedsSwitchTests(Base):
    def test_mode(self):
        self.assertEqual(TR.read_mode_full()[0], 'paid')                       # no file
        self.flag('# the feeds\n\n  free   # yfinance first\n')
        self.assertEqual(TR.data_feeds_mode(), 'free')
        self.flag('cheap\n')
        self.assertEqual(TR.read_mode_full()[:3:2], ('paid', 'cheap'))
        self.flag('#only a comment\n')
        self.assertEqual(TR.data_feeds_mode(), 'paid')
        os.environ['OSA_DATA_FEEDS'] = 'FREE'
        self.assertEqual(TR.read_mode_full()[:2], ('free', 'OSA_DATA_FEEDS'))

    def test_empty_answers(self):
        E = TR.empty_answer
        self.assertTrue(E('news', {'news': []}))
        self.assertFalse(E('news', {'news': [{'id': 1}]}))
        self.assertTrue(E('calendar', {'calendar': {'Ex-Dividend Date': '2026-12-01'}}))
        self.assertTrue(E('upgrades', {'upgrades': {'columns': [], 'rows': []}}))
        self.assertTrue(E('balance', {'statement': None}))
        self.assertTrue(E('info', {'info': {'floatShares': {'v': None, 't': 'NoneType'}}}))
        chain = {'calls': {'columns': ['strike', 'impliedVolatility'], 'rows': [[10, None], [11, 0]]}, 'puts': None}
        self.assertTrue(E('chain', chain))
        chain['calls']['rows'].append([12, 0.4])
        self.assertFalse(E('chain', chain))
        self.assertFalse(E('history', {'bars': {}}))


class BackupRuleTests(Base):
    def test_paid_cpp_first_python_the_backup(self):
        cpp = Fake('cpp', {'news': {'error': 'boom', 'type': 'HTTPError'}, 'options': {'expirations': ['2026-12-18']},
                           'upgrades': {'upgrades': None}})
        py = Fake('python', {'news': {'news': [{'id': 'y'}]}, 'upgrades': {'upgrades': {'columns': ['GradeDate'],
                                                                                         'rows': [['2026-11-01']]}}})
        r = self.reader(cpp, py)
        self.assertEqual(r.ask({'op': 'options', 'symbol': 'A'})['expirations'], ['2026-12-18'])
        self.assertEqual(py.asked, [])
        self.assertEqual(r.ask({'op': 'news', 'symbol': 'A'})['news'], [{'id': 'y'}])         # after an error
        self.assertEqual(r.ask({'op': 'upgrades', 'symbol': 'A'})['upgrades']['rows'], [['2026-11-01']])  # empty

    def test_backup_off_after_one_failure(self):
        cpp = Fake('cpp', {'news': {'news': []}, 'calendar': {'calendar': {}}})
        py = Fake('python', {'news': {'error': 'yahoo down', 'type': 'X'}})
        r = self.reader(cpp, py)
        self.assertEqual(r.ask({'op': 'news', 'symbol': 'A'})['news'], [])    # empty from both: the first one
        self.assertTrue(py.backup_off)
        r.ask({'op': 'calendar', 'symbol': 'A'})
        self.assertEqual(py.asked, ['news'])                                  # not asked again

    def test_info_score_keys_filled_short_interest_whole(self):
        cpp = Fake('cpp', {'info': {'info': {'sharesShort': {'v': 10, 't': 'int'}, 'floatShares': {'v': 100, 't': 'int'}}},
                           'profile': {'info': {'longName': 'Co', 'marketCap': 5}}})
        py = Fake('python', {'info': {'info': {'sharesShort': {'v': 11, 't': 'int'},
                                               'sharesShortPriorMonth': {'v': 9, 't': 'int'},
                                               'dateShortInterest': {'v': 1700000000, 't': 'int'},
                                               'averageVolume': {'v': 50, 't': 'int'},
                                               'floatShares': {'v': 999, 't': 'int'}}},
                             'profile': {'info': {'longName': 'Other', 'forwardPE': 12.0, 'city': 'X'}}})
        r = self.reader(cpp, py)
        info = r.ask({'op': 'info', 'symbol': 'A'})['info']
        self.assertEqual(info['sharesShort']['v'], 11)                         # the trio from one source
        self.assertEqual(info['sharesShortPriorMonth']['v'], 9)
        self.assertEqual(info['floatShares']['v'], 100)                        # kept
        self.assertEqual(info['averageVolume']['v'], 50)                       # filled
        prof = r.ask({'op': 'profile', 'symbol': 'A'})['info']
        self.assertEqual((prof['longName'], prof['forwardPE']), ('Co', 12.0))
        self.assertNotIn('city', prof)                                          # display-only keys never asked

    def test_free_feeds_python_first_cpp_backs_up_statements_only(self):
        self.flag('free\n')
        cpp = Fake('cpp', {'balance': {'statement': {'index': ['Total Assets'], 'rows': [[5.0]]}}})
        py = Fake('python', {'balance': {'statement': None}, 'news': {'error': 'x', 'type': 'Y'}})
        r = self.reader(cpp, py)
        self.assertEqual(r.ask({'op': 'balance', 'symbol': 'A'})['statement']['rows'], [[5.0]])
        with self.assertRaises(RuntimeError):
            r.ask({'op': 'news', 'symbol': 'A'})
        self.assertEqual(cpp.asked, ['balance'])

    def test_forced_source_has_no_backup(self):
        os.environ['OSA_YAHOO_SOURCE'] = 'python'
        cpp = Fake('cpp', {'news': {'news': [1]}})
        py = Fake('python', {'news': {'news': []}})
        self.assertEqual(self.reader(cpp, py).ask({'op': 'news', 'symbol': 'A'})['news'], [])
        self.assertEqual(cpp.asked, [])

    def test_feeds_flag_change_is_followed(self):
        cpp = Fake('cpp', {'news': {'news': ['c']}})
        py = Fake('python', {'news': {'news': ['p']}})
        r = self.reader(cpp, py)
        self.assertEqual(r.ask({'op': 'news', 'symbol': 'A'})['news'], ['c'])
        self.flag('free\n')
        r.feeds_mtime = -5                                                       # the mtime check sees a change
        self.assertEqual(r.ask({'op': 'news', 'symbol': 'A'})['news'], ['p'])

    def test_record_and_replay(self):
        rec = self.dir / 'rec'
        os.environ['OSA_TAM_RECORD'] = str(rec)
        cpp = Fake('cpp', {'options': {'expirations': ['E1']}})
        TR.TickerReader(env_prefix='OSA_TAM', python_reader=Fake('python', {}), cpp_reader=cpp).ask(
            {'op': 'options', 'symbol': '^VIX'})
        self.assertTrue((rec / 'IDX_VIX.jsonl').exists())
        os.environ.pop('OSA_TAM_RECORD')
        os.environ['OSA_TAM_REPLAY'] = str(rec)
        r = TR.TickerReader(env_prefix='OSA_TAM', python_reader=Fake('python', {}), cpp_reader=Fake('cpp', {}))
        self.assertEqual(r.ask({'op': 'options', 'symbol': '^VIX'})['expirations'], ['E1'])
        with self.assertRaises(RuntimeError):
            r.ask({'op': 'news', 'symbol': '^VIX'})


class ChildTests(Base):
    def setUp(self):
        super().setUp()
        self.child = self.dir / 'fake_reader'
        self.child.write_text(f"#!{sys.executable}\n" + FAKE_CHILD)
        self.child.chmod(0o755)
        os.environ['OSA_TICKER_READER'] = str(self.child)

    def test_cpp_child_answers_and_gets_the_feed(self):
        self.flag('free\n')
        os.environ['OSA_YAHOO_SOURCE'] = 'cpp'
        r = TR.TickerReader(retries=1, wait=0.5, request_delay=0.1, python_reader=Fake('python', {}))
        try:
            a = r.ask({'op': 'feed', 'symbol': 'A'})
            self.assertEqual(a['feed'], 'free')
            self.assertEqual(a['init'], {'retries': 1, 'wait': 0.5, 'request_delay': 0.1})
        finally:
            r.stop()

    def test_hung_child_restarted_then_given_up(self):
        cpp = TR.CppReader({}, lambda: 'paid')
        try:
            self.assertIsNone(cpp.exchange({'op': 'hang'}, wait=0.5))
            self.assertEqual(cpp.starts, 2)                                     # restarted once
            self.assertIsNotNone(cpp.exchange({'op': 'feed'}, wait=5))
            self.assertEqual(cpp.failed_in_row, 0)
            for _ in range(3):
                cpp.exchange({'op': 'die'}, wait=2)
            self.assertTrue(cpp.given_up)
            self.assertIsNone(cpp.exchange({'op': 'feed'}, wait=5))
        finally:
            cpp.stop()

    def test_no_cpp_reader_at_run_time_python_serves(self):
        """osa_public is Python: without OSA_YAHOO_SOURCE=cpp no C++ child is started, on either feed (even with a
        built one in OSA_TICKER_READER)."""
        for feeds in ('paid\n', 'free\n'):
            self.flag(feeds)
            py = Fake('python', {'news': {'news': ['p']}})
            r = TR.TickerReader(python_reader=py)
            self.assertEqual(r.ask({'op': 'news', 'symbol': 'A'})['news'], ['p'])
            self.assertIsNone(r.cpp)
            self.assertIsNone(r.backup('balance'))
            r.stop()

    def test_cpp_parity_run_without_a_build_python_serves(self):
        os.environ['OSA_TICKER_READER'] = str(self.dir / 'not_built')
        os.environ['OSA_YAHOO_SOURCE'] = 'cpp'
        py = Fake('python', {'news': {'news': ['p']}})
        r = TR.TickerReader(python_reader=py)
        with self.assertRaises(RuntimeError):            # a forced reader that does not start: no backup
            r.ask({'op': 'news', 'symbol': 'A'})
        self.assertTrue(r.cpp.start_failed)

    def test_provider_history_through_the_child(self):
        os.environ['OSA_YAHOO_SOURCE'] = 'cpp'                      # osa_prod's reader: a parity run only
        p = TR.TickerReaderProvider(reader=TR.TickerReader(python_reader=Fake('python', {})))
        try:
            df = p.history('A', '5y', '1d')
        finally:
            p.close()
        self.assertEqual(list(df.columns), ['Open', 'High', 'Low', 'Close', 'Volume'])
        self.assertEqual(str(df['Volume'].dtype), 'int64')
        self.assertEqual(df['Close'].iloc[-1], 2.2)


class DecodeTests(Base):
    def ticker(self, answers, info_op='info'):
        r = self.reader(Fake('cpp', answers), Fake('python', {}))
        return TR.ReaderTicker(r, 'A', info_op)

    def test_yfinance_shapes(self):
        t = self.ticker({
            'options': {'expirations': ['2026-12-18']},
            'chain': {'calls': {'columns': ['contractSymbol', 'lastTradeDate', 'strike', 'impliedVolatility', 'volume'],
                                'dtypes': ['object', 'datetime64[ns, UTC]', 'float64', 'float64', 'float64'],
                                'rows': [['A1', '2026-11-19 20:00:00+00:00', 10, 0.4, None]]},
                      'puts': {'columns': ['strike'], 'dtypes': ['float64'], 'rows': []}},
            'upgrades': {'upgrades': {'columns': ['GradeDate', 'Firm', 'ToGrade'], 'dtypes': ['object'] * 3,
                                      'rows': [['2026-11-01 12:00:00', 'Bank', 'Buy']]}},
            'info': {'info': {'sharesShort': {'v': 10.0, 't': 'int'}, 'shortRatio': {'v': 1.5, 't': 'float'}}},
            'splits': {'splits': [['2020-08-31', 4.0], ['2024-06-10', 0.1]]},
            'balance': {'statement': {'index': ['Total Assets', 'Retained Earnings'], 'rows': [[5.0, 4.0], [1.0, None]]}},
            'calendar': {'calendar': {'Earnings Date': ['2027-01-28'], 'Ex-Dividend Date': '2026-12-01'}},
            'news': {'news': [{'content': {'title': 't'}}]},
        })
        self.assertEqual(t.options, ('2026-12-18',))
        c = t.option_chain('2026-12-18')
        self.assertEqual(str(c.calls['lastTradeDate'].dtype).split(',')[0][:10], 'datetime64')
        self.assertTrue(pd.isna(c.calls['volume'].iloc[0]))
        self.assertTrue(c.puts.empty)
        g = t.upgrades_downgrades
        self.assertEqual(g.index.name, 'GradeDate')
        self.assertEqual(g.reset_index().iloc[0]['Firm'], 'Bank')
        self.assertEqual(t.info, {'sharesShort': 10, 'shortRatio': 1.5})
        self.assertIsInstance(t.info['sharesShort'], int)
        s = t.splits
        self.assertEqual(list(s), [4.0, 0.1])
        self.assertEqual(s.index[1], pd.Timestamp('2024-06-10'))
        b = t.quarterly_balance_sheet
        self.assertEqual(b.loc['Total Assets'].tolist(), [5.0, 4.0])
        self.assertEqual(t.calendar['Earnings Date'], ['2027-01-28'])
        self.assertEqual(t.news[0]['content']['title'], 't')
        with self.assertRaises(RuntimeError):                  # no reader answers income: an error, as yfinance's
            t.income_stmt

    def test_profile_is_the_whole_info(self):
        t = self.ticker({'profile': {'info': {'longName': 'Co', 'marketCap': 5}}}, info_op='profile')
        self.assertEqual(t.info, {'longName': 'Co', 'marketCap': 5})

    def test_make_provider_off_switch(self):
        os.environ['OSA_TICKER_READER_OFF'] = '1'
        try:
            p = TR.make_provider()
        except ImportError:
            self.skipTest('yfinance is not installed')
        self.assertEqual(type(p).__name__, 'YahooProvider')
        os.environ.pop('OSA_TICKER_READER_OFF')
        self.assertIsInstance(TR.make_provider(info_op='profile'), TR.TickerReaderProvider)


if __name__ == '__main__':
    unittest.main()
