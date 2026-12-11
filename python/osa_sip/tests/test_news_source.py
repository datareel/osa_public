# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
SIP's news from the OSA news stack (osa_sip/news_source.py): the database when the news manager covers a
symbol, a direct fetch (cached 15 minutes) when it does not, the catalysts and the News_Sources /
News_Age_Min columns, and the process checker's news manager rows. Offline: python3 -m unittest
tests.test_news_source (run from python/osa_sip).
"""

import datetime
import json
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), '..', 'osa_news'))

import pandas as pd  # noqa: E402

from osa_news import items as I  # noqa: E402
from osa_news.store import Store  # noqa: E402
from osa_sip import datacache, news_source  # noqa: E402
from osa_sip import manager as m  # noqa: E402
from osa_sip import proc_check as pc  # noqa: E402
from osa_sip.catalysts import get_catalysts  # noqa: E402
from osa_sip.pipeline import news_columns, prefetch_news  # noqa: E402


class Coverage:
    def __init__(self, covered):
        self.set = set(covered)

    def covered(self, s):
        return s in self.set


class Base:
    def ticker(self, s):
        class T:
            news = [{'title': 'yfinance answer', 'providerPublishTime': int(time.time()), 'publisher': 'Y'}]
            info = {'shortName': s}
        return T()


def now_item(api, title, symbols, minutes=30, **kw):
    when = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(minutes=minutes)
    return I.make_item(api, title, when, symbols, **kw)


class NewsSourceTest(unittest.TestCase):
    def setUp(self):
        self.data = tempfile.mkdtemp(prefix='osa_sip_news_')
        self.store = Store(os.path.join(self.data, 'news'))
        self.store.add([now_item('finviz', 'Covered stock beats estimates', ['AAA'], 30),
                        now_item('sec', '8-K Bbb: officer change', ['BBB'], 90, kind='filing', tags=['Management'])])
        self.fetched = []

        def fetcher(symbols):
            self.fetched.append(list(symbols))
            return {s: [now_item('yahoo', f'{s} direct headline', [s], 10)] for s in symbols}
        self.cache = datacache.DiskCache(os.path.join(self.data, 'cache'))
        self.p = news_source.NewsStackProvider(Base(), self.data, cache=self.cache, coverage=Coverage(['AAA']),
                                               fetcher=fetcher, store=self.store)
        os.environ.pop('OSA_SIP_NEWS', None)

    def test_covered_reads_the_database(self):
        news = self.p.ticker('AAA').news
        self.assertEqual([n['title'] for n in news], ['Covered stock beats estimates'])
        self.assertEqual(news[0]['apis'], ['finviz'])
        self.assertEqual(self.fetched, [])
        self.assertEqual(self.p.ticker('AAA').info, {'shortName': 'AAA'})     # everything else passes through

    def test_uncovered_fetches_once_then_cache(self):
        self.assertEqual(self.p.prefetch_news(['AAA', 'BBB', 'CCC']), 2)
        self.assertEqual(self.fetched, [['BBB', 'CCC']])
        news = self.p.ticker('BBB').news                    # the cache, joined with the database's filing
        self.assertEqual({n['title'] for n in news}, {'BBB direct headline', '8-K Bbb: officer change'})
        self.assertEqual(self.p.prefetch_news(['BBB', 'CCC']), 0)
        self.assertEqual(len(self.fetched), 1)
        self.p.ticker('DDD').news                           # not prefetched: fetched on its own
        self.assertEqual(self.fetched[-1], ['DDD'])

    def test_modes(self):
        os.environ['OSA_SIP_NEWS'] = 'off'
        try:
            self.assertEqual(self.p.ticker('BBB').news, [])
            os.environ['OSA_SIP_NEWS'] = 'yahoo'
            self.assertEqual(self.p.ticker('BBB').news, [])          # yahoo: no news, as PROD (11/20)
        finally:
            del os.environ['OSA_SIP_NEWS']

    def test_failure_means_no_news(self):
        def broken(symbols):
            raise RuntimeError('network down')
        p = news_source.NewsStackProvider(Base(), self.data, coverage=Coverage([]), fetcher=broken, store=self.store)
        with self.assertLogs('osa_sip.news_source', 'WARNING'):
            self.assertEqual(p.ticker('ZZZ').news, [])

    def test_catalysts_and_columns(self):
        news, _ = get_catalysts(self.p.ticker('BBB'), None, 3, 0, analyst=False, calendar=False)
        self.assertEqual(len(news), 2)
        filing = news[news['Detail'] == '8-K Bbb: officer change'].iloc[0]
        self.assertEqual(filing['Tags'], 'Management')        # the stack's tags
        self.assertEqual(filing['Apis'], 'sec')
        cols = news_columns(news)
        self.assertEqual(cols['News_Sources'], 'sec, yahoo')
        self.assertTrue(5 <= cols['News_Age_Min'] <= 15)
        empty = news_columns(news.iloc[0:0])
        self.assertEqual(empty['News_Sources'], '')
        self.assertTrue(pd.isna(empty['News_Age_Min']))

    def test_pipeline_prefetch_skips_providers_without_it(self):
        prefetch_news(object(), ['AAA'])                      # a snapshot provider: nothing to do
        prefetch_news(self.p, ['EEE'])
        self.assertEqual(self.fetched, [['EEE']])


class NewsSubjectsTest(unittest.TestCase):
    """11/10: an item filed under a symbol it only mentions (its subjects leave the symbol out) is context, never a
    catalyst; an item with no subjects (stored before subjects) counts as before."""

    def setUp(self):
        self.data = tempfile.mkdtemp(prefix='osa_sip_news_subj_')
        own = now_item('finviz', 'Aaa wins FDA approval', ['AAA'], 40, tags=['Regulatory'])
        own['subjects'] = ['AAA']
        other = now_item('alpaca', 'Fulcrum Therapeutics soars; peers AAA, BBB move', ['FULC', 'AAA', 'BBB'], 5,
                         tags=['M&A'])
        other['subjects'], other['rating'] = ['FULC'], 'explode'
        none = now_item('yahoo', 'Old item without subjects', ['AAA'], 60)
        none.pop('subjects', None)
        self.items = [other, own, none]

        def fetcher(symbols):
            return {s: [dict(i) for i in self.items] for s in symbols}
        self.p = news_source.NewsStackProvider(Base(), self.data, coverage=Coverage([]), fetcher=fetcher,
                                               store=Store(os.path.join(self.data, 'news')))
        os.environ.pop('OSA_SIP_NEWS', None)

    def test_about(self):
        self.assertTrue(news_source.about('aaa', {'subjects': ['AAA']}))
        self.assertFalse(news_source.about('AAA', {'subjects': []}))
        self.assertIsNone(news_source.about('AAA', {'title': 'x'}))

    def test_as_yahoo_keeps_subjects(self):
        out = news_source.as_yahoo(self.items)
        self.assertEqual([o.get('subjects') for o in out], [['FULC'], ['AAA'], None])

    def test_marked_and_left_out_of_the_catalysts(self):
        with mock.patch.object(self.p, 'with_stored', lambda s, items: list(items)):
            news = self.p.ticker('AAA').news
        self.assertEqual([n.get('context') for n in news], [True, None, None])
        self.assertEqual(news_source.context_count(news), 1)
        self.assertEqual(self.p.news_subjects, {'about': 1, 'context': 1, 'no_subjects': 1})
        rows, _ = get_catalysts(type('T', (), {'news': news})(), None, 3, 0, analyst=False, calendar=False)
        self.assertEqual(sorted(rows['Detail']), ['Aaa wins FDA approval', 'Old item without subjects'])
        self.assertEqual(rows.iloc[-1]['Detail'], 'Aaa wins FDA approval')        # Latest_News: its own story
        self.assertNotIn('M&A', ', '.join(rows['Tags']))
        with self.assertLogs('osa_sip.news_source', 'INFO') as logs:
            self.p.log_subjects()
        self.assertIn('1 mention only', logs.output[0])
        # the item's own symbol: about it
        with mock.patch.object(self.p, 'with_stored', lambda s, items: list(items)):
            fulc = self.p.ticker('FULC').news
        self.assertIsNone(fulc[0].get('context'))

    def test_a_replayed_answer_is_marked_again(self):
        stale = [dict(i, context=True) for i in news_source.as_yahoo(self.items)]
        again = news_source.mark('AAA', stale)
        self.assertEqual([n.get('context') for n in again], [True, None, None])


class NewsHotPicksTest(unittest.TestCase):
    def settings(self, **kw):
        from osa_sip.config import Settings
        return Settings(**kw)

    def rows(self):
        def r(t, score, hot=None, plan=True):
            return {'Ticker': t, 'Day_Trade_Score': score, 'Session_Score': score, 'Buy_Start': 1.0 if plan else None,
                    'News_Hot_Rating': hot, 'News_Hot_Title': f"{t} news"}
        return [r('A', 90), r('B', 80), r('C', 70), r('D', 60, 'dumped'), r('E', 40, 'explode'), r('F', 50, 'up_lot'),
                r('G', 20, 'explode'), r('H', 45, 'explode', plan=False)]

    def test_add_and_mark(self):
        from osa_sip.pipeline import add_news_hot, mark_news_hot
        entries = [{'symbol': 'NEW', 'rating': 'up_lot', 'title': 't1', 'published': '2026-10-30T13:00:00Z'},
                   {'symbol': 'NEW', 'rating': 'explode', 'title': 't2', 'published': '2026-10-30T12:00:00Z'},
                   {'symbol': 'BAD', 'rating': 'dumped', 'title': 't3', 'published': '2026-10-30T13:00:00Z'}]
        screened, symbols = {}, ['OLD']
        # personal 12/07: every hot stock is analyzed (up-rated first); the rating stays on the row
        self.assertEqual(add_news_hot(entries, screened, symbols, self.settings()), ['NEW', 'BAD'])
        self.assertEqual(screened['NEW']['Source'], 'News hot')
        self.assertEqual(symbols, ['OLD', 'NEW', 'BAD'])
        s = self.settings(); s.news_hot_all = False
        self.assertEqual(add_news_hot(entries, {}, ['OLD'], s), ['NEW'])  # the old way: down news is not a pick
        row = {'Ticker': 'NEW'}
        mark_news_hot(row, entries)
        self.assertEqual((row['News_Hot_Rating'], row['News_Hot_Title']), ('explode', 't2'))

    def test_rating_after_the_check(self):
        """A weekend explode the 4:00 recheck downgraded to down_lot is not an up pick, and its row is blocked."""
        from osa_sip import daytrade
        from osa_sip.pipeline import add_news_hot, mark_news_hot
        entries = [{'symbol': 'DROP', 'rating': 'explode', 'rating_after': 'down_lot', 'title': 'deal off',
                    'published': '2026-11-01T13:00:00Z', 'fresh_at': '2026-11-02T09:00:00Z'},
                   {'symbol': 'KEEP', 'rating': 'up_lot', 'rating_after': 'up_lot', 'title': 'beat',
                    'published': '2026-11-01T13:00:00Z', 'fresh_at': '2026-11-02T09:00:00Z'}]
        screened, symbols = {}, []
        s = self.settings(); s.news_hot_all = False       # personal 12/07: news_hot_all analyzes DROP too
        self.assertEqual(add_news_hot(entries, screened, symbols, s), ['KEEP'])
        self.assertNotIn('DROP', screened)
        self.assertEqual(add_news_hot(entries, {}, [], self.settings()), ['KEEP', 'DROP'])
        row = {'Ticker': 'DROP'}
        mark_news_hot(row, entries)
        self.assertEqual(row['News_Hot_Rating'], 'down_lot')
        self.assertTrue(daytrade.news_blocked(row, self.settings()))

    def test_slots_and_blocking(self):
        import logging
        from osa_sip import daytrade
        st = self.settings(daytrade_top=4, daytrade_news_slots=2)
        rows = self.rows()
        keep = [r for r in rows if not daytrade.news_blocked(r, st)][:4]
        self.assertNotIn('D', [r['Ticker'] for r in keep])          # dumped news: off the list
        out = daytrade.hold_news_slots(keep, rows, 'Day_Trade_Score', st, logging.getLogger('t'), 'day')
        self.assertEqual([r['Ticker'] for r in out], ['A', 'B', 'F', 'E'])   # explode E first, then up_lot F; G too low
        self.assertTrue(out[3]['News_Slot'])
        off = daytrade.hold_news_slots(keep, rows, 'Day_Trade_Score', self.settings(daytrade_top=4, news_hot=False),
                                       logging.getLogger('t'), 'day')
        self.assertEqual([r['Ticker'] for r in off], ['A', 'B', 'C', 'E'])

    def test_news_rating_column(self):
        p = news_source.NewsStackProvider(Base(), tempfile.mkdtemp(), coverage=Coverage([]),
                                          fetcher=lambda s: {x: [now_item('y', 'X files for Chapter 11 bankruptcy', [x]),
                                                                 now_item('y', 'X beats estimates', [x], 20)] for x in s})
        news, _ = get_catalysts(p.ticker('X'), None, 3, 0, analyst=False, calendar=False)
        self.assertEqual(news_columns(news)['News_Rating'], 'dumped')


    def test_halt_notices_are_not_news(self):
        """DTST 11/03: Nasdaq Trader's LULD halt notices (kind halt, rated up_little 'direction unknown') and the
        wire's "shares resume trade following circuit breaker halt" gave its news slot "News_Rating up_little".
        Halt notices alone: no News_Rating and no news slot basis (a surge at most). A real headline still counts,
        and a regulatory halt's down rating still warns."""
        from osa_sip.broker import news_slots as NS
        halts = [now_item('nasdaq_halts', 'DTST trading halted (LUDP volatility pause (LULD)), resumed 11/03/2026 '
                          '10:15:29 ET', ['DTST'], 40, kind='halt', tags=['Halt'], publisher='Nasdaq Trader',
                          extra={'reason': 'LUDP'}),
                 now_item('alpaca', 'Data Storage Corp Shares Resume Trade Following Circuit Breaker Halt, Stock Now '
                          'Up ~28%', ['DTST'], 30, publisher='Benzinga')]
        self.assertEqual({i['rating'] for i in halts}, {'up_little'})              # as the news stack rates them

        def column(items):
            p = news_source.NewsStackProvider(Base(), tempfile.mkdtemp(), coverage=Coverage([]),
                                              fetcher=lambda s: {x: list(items) for x in s})
            news, _ = get_catalysts(p.ticker('DTST'), None, 3, 0, analyst=False, calendar=False)
            self.assertEqual(len(news), len(items))                           # still in the catalysts (Halt tag)
            return news_columns(news)
        cols = column(halts)
        self.assertEqual(cols['News_Rating'], '')
        self.assertTrue(cols['News_Sources'])                                 # the items are still there
        self.assertEqual(NS.news_confirmed({'News_Rating': cols['News_Rating']}), '')
        self.assertEqual(NS.news_confirmed({'News_Hot_Rating': 'up_lot', 'News_Hot_Title': halts[1]['title']}), '')
        real = now_item('alpaca', 'Data Storage Corp wins $20 million government contract', ['DTST'], 20)
        self.assertEqual(real['rating'], 'up_little')
        self.assertEqual(column(halts + [real])['News_Rating'], 'up_little')
        self.assertEqual(NS.news_confirmed({'News_Rating': 'up_little'}), 'News_Rating up_little')
        self.assertEqual(NS.news_confirmed({'News_Hot_Rating': 'up_lot', 'News_Hot_Title': real['title']}),
                         'News_Hot_Rating up_lot')
        sec = now_item('nasdaq_halts', 'DTST trading halted (SEC trading suspension)', ['DTST'], 10, kind='halt',
                       tags=['Halt'], extra={'reason': 'H10'})
        self.assertEqual(column(halts + [sec])['News_Rating'], 'dumped')


class NewsProcCheckTest(unittest.TestCase):
    def test_rows(self):
        data = tempfile.mkdtemp(prefix='osa_pc_news_')
        mdir = os.path.join(data, 'var', 'osa_sip_manager')
        nfiles = m.Files(os.path.join(data, 'var', 'osa_news_manager'))
        nfiles.create()
        day = datetime.date(2026, 10, 30)
        now = m.at_time(day, '11:00')
        cron = ['* * * * * ~/git/osa_public/automate/osa_news_manager.sh ensure']
        state = {'active': True, 'fast_window': True, 'reason': 'polling', 'watch': {'symbols': 300},
                 'store': {'last_write': now - 3600, 'today_items': 50, 'symbols': 200},
                 'apis': {'finviz': {'available': 'yes', 'poll_sec': 120, 'last_success': now - 100, 'last_items': 9},
                          'yahoo': {'available': 'yes', 'poll_sec': 300, 'last_success': now - 3000},
                          'nasdaq': {'available': 'yes', 'poll_sec': 600, 'failures': 3, 'last_error': 'HTTP 403',
                                     'last_error_time': now - 60},
                          'benzinga': {'available': 'no key (BENZINGA_API_KEY)'}}}
        m.write_json(nfiles.state, state)

        def checker(crontab):
            return pc.Checker(day, now, data, os.path.join(data, 'logs'), mdir, '/repo', m.load_config(), crontab,
                              30, True)
        ch = checker([])
        ch.check_news_manager()
        self.assertEqual(ch.rows, [])                        # not installed: no rows
        ch = checker(cron)
        ch.check_news_manager()
        self.assertEqual(ch.rows[0]['status'], pc.FAIL)      # not running on a weekday at 11:00
        lock = m.take_lock(nfiles.lock)
        try:
            m.beat(nfiles)
            ch = checker(cron)
            ch.check_news_manager()
            rows = {r['check']: r for r in ch.rows}
            self.assertEqual(rows['news manager']['status'], pc.PASS)
            self.assertEqual(rows['news API finviz']['status'], pc.PASS)
            self.assertEqual(rows['news API yahoo']['status'], pc.WARN)          # 3000 s > 3 x 300 + 120
            self.assertEqual(rows['news API nasdaq']['status'], pc.WARN)
            self.assertNotIn('news API benzinga', rows)
            self.assertEqual(rows['news database']['status'], pc.FAIL)          # an hour without a new item
        finally:
            lock.close()


if __name__ == '__main__':
    unittest.main()
