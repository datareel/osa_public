# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Hard toxicity flags (osa_sip/tox_flags.py, design rule 11/02 WETO): headline and form matching, the windows (late annual
until filed + 30 days, 10-Q 90 days, share capital 90, ATM 180, shelf 90), market-wide items ignored, the pull's
cache / 2 s wait / fail open, and the trader refusing a flagged ticker on the list, news and night paths.
Offline: python3 -m unittest tests.test_tox_flags (python/osa_sip).
"""

import datetime
import json
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

from osa_sip import tox_flags as T  # noqa: E402
from osa_sip.broker.settings import TradeSettings  # noqa: E402
from test_broker import Harness, at, plan_row, v1_settings  # noqa: E402

TODAY = datetime.date(2026, 11, 2)


def ago(days):
    return (TODAY - datetime.timedelta(days=days)).isoformat()


def h(title, days=1, n=1):
    return {'date': ago(days), 'title': title, 'symbols_n': n}


def flags(headlines=(), filings=(), edgar_ok=True, names=('Wetour Robotics Ltd',), ticker='WETO'):
    return {f['flag']: f for f in T.evaluate(ticker, TODAY, headlines, filings, edgar_ok=edgar_ok, names=names)}


class Matching(unittest.TestCase):
    def test_late_filing_headlines(self):
        for t in ('Wetour Robotics Delays Annual 20-F Filing',
                  'Wetour Robotics Delays Annual Report as Audit Remains Incomplete',
                  'XYZ Corp announces late filing of Form 10-K',
                  'ABC receives Nasdaq deficiency notice related to delayed periodic filing',
                  'Company files NT 10-K'):
            self.assertIn(('late_filing', 'annual'), T.headline_flags(t), t)
        self.assertIn(('late_filing', 'quarterly'), T.headline_flags('ABC delays its 10-Q filing'))
        for t in ('Wetour Robotics files annual report on Form 20-F', 'ABC regains compliance with Nasdaq bid price',
                  'Wetour Robotics Launches Vantrapower', 'ABC reports record annual revenue',
                  'Late-stage trial meets endpoint'):
            self.assertNotIn('late_filing', [f for f, _ in T.headline_flags(t)], t)

    def test_share_capital_and_reverse_split(self):
        for t in ('Wetour Robotics Boosts Share Capital to 2 Trillion Shares',
                  'Shareholders Approve Authorized Capital Increase to US$20 Billion',
                  'ABC to increase authorized shares to 500 million',
                  'Board approves 1-for-20 reverse stock split'):
            self.assertIn(('share_capital', ''), T.headline_flags(t), t)
        for t in ('ABC raises full-year guidance', 'ABC boosts capital spending', 'Share buyback authorized',
                  'Accendra Health Says It Received NYSE Notice Over $1.00 Minimum Share Price Rule; Will Consider '
                  'Reverse Split If Necessary'):
            self.assertNotIn(('share_capital', ''), T.headline_flags(t), t)

    def test_atm(self):
        for t in ('Wetour Robotics Announces Temporary Pause of ATM Share Sales',
                  'Wetour Robotics Announces Temporary Pause Of Its ATM Equity Offering Program',
                  'ABC files $50M at-the-market offering',
                  'Wetour Robotics Enters Sales Agreement With Rodman & Renshaw To Sell Up To $75M Of Shares'):
            self.assertIn(('atm', ''), T.headline_flags(t), t)
        for t in ('ABC opens new ATM network in Texas', 'Stocks rally at the market open',
                  'Nuwellis Announces Pricing of $3.4 Million Registered Direct Offering Priced At-the-Market under '
                  'Nasdaq Rules'):
            self.assertNotIn(('atm', ''), T.headline_flags(t), t)
        self.assertEqual(T.text_flags('424B5', 'sales deemed to be "at the market offerings" as defined'), ['atm'])
        self.assertEqual(T.text_flags('424B5', 'a registered direct offering'), [])
        self.assertEqual(T.text_flags('6-K', 'the authorised share capital of the Company be increased from US$100,000'),
                         ['share_capital'])
        self.assertEqual(T.text_flags('6-K', 'Shareholder meeting results'), [])
        boiler = ('while the Series A Warrants are outstanding, there occurs any share split, share dividend, reverse '
                  'share split, or share combination')
        self.assertEqual(T.text_flags('6-K', boiler), [])
        self.assertEqual(T.text_flags('8-K', 'its intention to cure the deficiency by effecting a reverse stock '
                                             'split, if necessary'), [])
        self.assertEqual(T.text_flags('6-K', "the Company's shareholders approved a reverse stock split of the "
                                             "Company's ordinary shares"), ['share_capital'])


class DistressFlags(unittest.TestCase):
    """bankruptcy, going concern, delisting notices, auditor changes: hard (no long), from headlines and 8-K items."""

    def test_headlines(self):
        cases = {'Acme files for Chapter 11 bankruptcy protection': 'bankruptcy',
                 'Acme Corp files voluntary petition under the Bankruptcy Code': 'bankruptcy',
                 'Acme warns of substantial doubt about its ability to continue as a going concern': 'going_concern',
                 'Acme Receives Nasdaq Notice Regarding Minimum Bid Price Deficiency': 'delisting',
                 'Acme Received NYSE Notice Over $1.00 Minimum Share Price Rule': 'delisting',
                 'Acme announces change of independent registered public accounting firm': 'auditor_change',
                 'Acme auditor resigns': 'auditor_change'}
        for t, flag in cases.items():
            self.assertIn((flag, ''), T.headline_flags(t), t)
        for t in ('Chapter 7 of the saga', 'Acme removes going concern qualification', 'Nasdaq hits a record',
                  'Acme regains compliance with Nasdaq minimum bid price rule', 'Acme emerges stronger'):
            got = {f for f, _ in T.headline_flags(t)} & {'bankruptcy', 'going_concern', 'delisting', 'auditor_change'}
            self.assertEqual(got, set(), t)
        self.assertEqual(T.text_flags('6-K', 'Change of Auditor On September 30, 2026, the Company dismissed Marcum'),
                         ['auditor_change'])

    def test_items_windows_and_compliance(self):
        f = flags(filings=[{'date': ago(5), 'form': '8-K', 'items': ['1.03', '9.01']},
                           {'date': ago(180), 'form': '8-K', 'items': ['3.01']},
                           {'date': ago(181), 'form': '8-K', 'items': ['4.01']}])
        self.assertEqual(sorted(f), ['bankruptcy', 'delisting'])
        self.assertEqual(f['bankruptcy']['what'], '8-K item 1.03')
        notice = h('Acme Receives Nasdaq Notice Regarding Minimum Bid Price Deficiency', 40, n=1)
        self.assertIn('delisting', flags([notice], ticker='ACME', names=('Acme Inc',)))
        back = h('Acme regains compliance with Nasdaq minimum bid price rule', 10, n=1)
        self.assertNotIn('delisting', flags([notice, back], ticker='ACME', names=('Acme Inc',)))
        self.assertIn('going_concern', flags([h('Acme going concern doubt', 365)], ticker='ACME'))
        self.assertNotIn('going_concern', flags([h('Acme going concern doubt', 366)], ticker='ACME'))

    def test_bankruptcy_filing_day_goes_on_the_shorts_watch_list(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / 'news'
            (root / 'by_symbol').mkdir(parents=True)
            (root / 'by_symbol' / 'BKRP.json').write_text(json.dumps({'items': [
                {'time': '2026-11-02T13:00:00Z', 'title': 'BKRP halted', 'kind': 'halt', 'symbols': ['BKRP']}]}))
            chk = T.Checker(root, sources={'finnhub': lambda t, d: {'ok': True, 'headlines': [
                {'date': '2026-11-02', 'time': '2026-11-02T12:00:00Z', 'symbols_n': 1, 'source': 'finnhub',
                 'title': 'BKRP files for Chapter 11 bankruptcy protection'}]}}, wait=1.0)
            why, info = T.pre_buy_toxicity('BKRP', {'Close': 0.5}, datetime.datetime(2026, 11, 2, 10, 0), root, chk,
                                           borrow_fn=lambda t: {'shortable': True, 'easy_to_borrow': False,
                                                                'htb': True})
            self.assertIn('bankruptcy', info['hard_flags'])
            self.assertIn('hard flags: bankruptcy', why)
            line = [json.loads(x) for x in (Path(tmp) / 'shorts' / 'watch.jsonl').read_text().splitlines()]
            day = [x for x in line if x['kind'] == 'bankruptcy_filing_day']
            self.assertEqual((day[0]['halt_risk'], day[0]['borrow']['htb']), (True, True))


class Windows(unittest.TestCase):
    def test_nt_annual_until_filed_plus_30(self):
        nt = {'date': ago(60), 'form': 'NT 20-F'}
        self.assertIn('late_filing', flags(filings=[nt]))                                  # unfiled
        self.assertIn('not filed', flags(filings=[nt])['late_filing']['what'])
        self.assertIn('late_filing', flags(filings=[nt, {'date': ago(10), 'form': '20-F'}]))   # filed 10 days ago
        self.assertNotIn('late_filing', flags(filings=[nt, {'date': ago(31), 'form': '20-F'}]))  # 31 days: clear
        old = {'date': ago(200), 'form': 'NT 10-K'}                                         # no 90-day window
        self.assertIn('late_filing', flags(filings=[old]))
        self.assertIn('late_filing', flags(filings=[old, {'date': ago(250), 'form': '10-K'}]))   # filed BEFORE the NT
        self.assertNotIn('late_filing', flags(filings=[old, {'date': ago(150), 'form': '10-K/A'}]))

    def test_annual_headline_until_filed_and_edgar_unreachable(self):
        hl = [h('Wetour Robotics Delays Annual Report as Audit Remains Incomplete', 5)]
        self.assertIn('late_filing', flags(hl))
        self.assertNotIn('late_filing', flags([h('Wetour Robotics Delays Annual 20-F Filing', 60)],
                                              [{'date': ago(40), 'form': '20-F'}]))
        # EDGAR unreachable: still unfiled as far as we know
        self.assertIn('late_filing', flags([h('Wetour Robotics Delays Annual 20-F Filing', 60)], edgar_ok=False))

    def test_quarterly_90_days(self):
        self.assertIn('late_filing', flags(filings=[{'date': ago(90), 'form': 'NT 10-Q'}]))
        self.assertNotIn('late_filing', flags(filings=[{'date': ago(91), 'form': 'NT 10-Q'}]))
        self.assertIn('late_filing', flags([h('ABC delays 10-Q filing', 90)]))
        self.assertNotIn('late_filing', flags([h('ABC delays 10-Q filing', 91)]))

    def test_share_atm_shelf_windows(self):
        sc = 'Wetour Robotics Boosts Share Capital to 2 Trillion Shares'
        self.assertIn('share_capital', flags([h(sc, 90)]))
        self.assertNotIn('share_capital', flags([h(sc, 91)]))
        self.assertIn('share_capital', flags(filings=[{'date': ago(6), 'form': '6-K', 'flags': ['share_capital']}]))
        atm = 'Wetour Robotics Announces Temporary Pause of ATM Share Sales'
        self.assertIn('atm', flags([h(atm, 180)]))
        self.assertNotIn('atm', flags([h(atm, 181)]))
        self.assertIn('atm', flags(filings=[{'date': ago(180), 'form': '424B5', 'flags': ['atm']}]))
        self.assertNotIn('atm', flags(filings=[{'date': ago(181), 'form': '424B5', 'flags': ['atm']}]))
        for form in ('S-3', 'F-3', 'S-3ASR', 'EFFECT'):
            self.assertIn('shelf', flags(filings=[{'date': ago(90), 'form': form}]), form)
            self.assertNotIn('shelf', flags(filings=[{'date': ago(91), 'form': form}]), form)
        self.assertNotIn('shelf', flags(filings=[{'date': ago(5), 'form': 'S-8'}]))
        self.assertEqual(flags([h(atm, -1)]), {})                   # after the day (a replay): not counted

    def test_market_wide_items_ignored(self):
        atm = 'Stocks moving: ABC at-the-market offering, DEF, GHI'
        self.assertNotIn('atm', flags([h(atm, 3, n=40)]))
        self.assertIn('atm', flags([h(atm, 3, n=3)]))
        self.assertIn('atm', flags([h('12 stocks moving: WETO pauses ATM share sales', 3, n=40)]))   # names the ticker
        self.assertIn('atm', flags([h('Wetour pauses ATM share sales; plus 30 more', 3, n=40)]))     # names the company

    def test_score_and_reasons(self):
        row = T.apply({'Toxicity': 25, 'Toxicity_Reasons': 'price under $1'},
                      [{'flag': 'atm', 'date': datetime.date(2026, 10, 15), 'what': 'Pause of ATM Share Sales'}])
        self.assertEqual(row['Toxicity'], 85)
        self.assertIn('hard: atm 2026-10-15 Pause of ATM Share Sales', row['Toxicity_Reasons'])
        self.assertEqual(T.apply(row, [])['Toxicity'], 25)          # applied again: not counted twice
        many = [{'flag': f, 'date': TODAY, 'what': ''} for f in T.FLAGS]
        self.assertEqual(T.apply({'Toxicity': 25}, many)['Toxicity'], 100)


class Pull(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / 'news'           # the data root is its parent (shorts/, proc/)
        self.root.mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def test_sources_cache_and_fail_open(self):
        calls = []

        def edgar(t, d):
            calls.append('edgar')
            return {'ok': True, 'names': ['Wetour Robotics Ltd'],
                    'filings': [{'date': '2026-10-29', 'form': 'NT 20-F'}]}

        def news(t, d):
            calls.append('news')
            raise OSError('network down')
        chk = T.Checker(self.root, sources={'edgar': edgar, 'news': news}, wait=1.0)
        res = chk.check('WETO', TODAY)
        self.assertEqual([f['flag'] for f in res['flags']], ['late_filing'])
        self.assertEqual(res['answered'], ['edgar'])
        self.assertIn('network down', res['failed']['news'])         # 'na' for that source, no exception
        chk.check('WETO', TODAY)
        self.assertEqual(calls.count('edgar'), 1)                     # cached (15 min)
        self.assertEqual(calls.count('news'), 1)                      # a failure is cached too: no hammering

    def test_two_second_wait_unknown_and_background_fill(self):
        go = threading.Event()

        def slow(t, d):
            go.wait(5)
            return {'ok': True, 'headlines': [{'date': '2026-10-15', 'title': 'WETO pauses ATM share sales',
                                               'symbols_n': 1}]}
        chk = T.Checker(self.root, sources={'slow': slow}, wait=0.2)
        t0 = time.monotonic()
        res = chk.check('WETO', TODAY)
        self.assertLess(time.monotonic() - t0, 1.0)
        self.assertTrue(res['unknown'])
        # unknown is a soft component (tox_points_unknown 60): a no-buy only in the veto mode (threshold)
        why, info = T.pre_buy_toxicity('WETO', {'Close': 0.99}, TODAY, self.root, chk, threshold=60)
        self.assertIn('at or over 60', why)
        self.assertEqual(info['tox_components'], {'price': 25, 'unknown': 60})
        self.assertEqual((info['hard_flags'], info['tox_score']), ([], 85))
        self.assertEqual(T.pre_buy_toxicity('WETO', {'Close': 0.99}, TODAY, self.root, chk)[0], '')   # no veto
        self.assertIn('non-US', T.pre_buy_toxicity('WETO', {'Close': 5, 'Country': 'China'}, TODAY, self.root, chk,
                                                   threshold=60)[1]['toxicity_reasons'])
        self.assertEqual(T.pre_buy_toxicity('WETO', {'Close': 5, 'Country': 'USA'}, TODAY, self.root, chk,
                                            threshold=60)[0], '')                         # fails open
        self.assertEqual(T.pre_buy_toxicity('WETO', {'Close': 0.99}, TODAY, self.root, chk, threshold=60,
                                            points={'unknown': 0})[0], '')               # its weight is a setting
        go.set()
        time.sleep(0.3)                                               # the pull finished in the background
        res = chk.check('WETO', TODAY)
        self.assertEqual([f['flag'] for f in res['flags']], ['atm'])
        self.assertFalse(res['unknown'])

    def test_local_news_db(self):
        by = self.root / 'by_symbol'
        by.mkdir()
        (by / 'WETO.json').write_text(json.dumps({'items': [
            {'time': '2026-10-15T12:00:00Z', 'title': 'Wetour Robotics Announces Temporary Pause of ATM Share Sales',
             'symbols': ['WETO']},
            {'time': '2026-11-02T17:00:00Z', 'title': 'Market roundup: 40 at-the-market offerings',
             'symbols': [f"S{i}" for i in range(40)] + ['WETO']}]}))
        chk = T.Checker(self.root, sources={'dead': lambda t, d: {'ok': False, 'note': 'down'}}, wait=0.5)
        res = chk.check('WETO', TODAY)
        self.assertEqual([(f['flag'], str(f['date'])) for f in res['flags']], [('atm', '2026-10-15')])
        self.assertTrue(res['unknown'])                               # no fresh source, the DB still counts

    def test_pre_buy_toxicity_info(self):
        """The shared pre-buy function (step 1): (reason, info) with the headlines, fresh_headline_24h, flags,
        unknown and sources_ok."""
        def news(t, d):
            return {'ok': True, 'headlines': [
                {'date': '2026-11-02', 'time': '2026-11-02T14:00:00Z', 'title': 'Wetour Robotics Delays Annual 20-F Filing',
                 'symbols_n': 1, 'source': 'finnhub'},
                {'date': '2026-11-02', 'time': '2026-11-02T14:05:00Z', 'title': 'Market roundup', 'symbols_n': 99,
                 'source': 'finnhub'}]}
        chk = T.Checker(self.root, sources={'finnhub': news}, wait=1.0)
        now = datetime.datetime(2026, 11, 2, 11, 0)                   # naive US Eastern = 15:00Z
        why, info = T.pre_buy_toxicity('weto', {'Buy_Start': 0.99, 'Close': 0.99, 'Toxicity': 25}, now, self.root, chk)
        self.assertIn('hard flags: late_filing', why)
        self.assertEqual((info['flags'], info['unknown'], info['sources_ok'], info['fresh_headline_24h']),
                         (['late_filing'], False, ['finnhub'], True))
        self.assertEqual(info['headlines'], [{'time': '2026-11-02T14:00:00Z', 'source': 'finnhub',
                                              'title': 'Wetour Robotics Delays Annual 20-F Filing'}])
        self.assertEqual(info['toxicity'], 85)
        why, info = T.pre_buy_toxicity('WETO', {'Buy_Start': 0.99}, datetime.datetime(2026, 11, 4, 11, 0), self.root,
                                       chk)
        self.assertFalse(info['fresh_headline_24h'])                  # 2 days later

    def test_weto_without_headlines_fundamentals_and_features(self):
        """the owner's WETO quote: cap $926.8k, float 1.06M, 52w high 143 vs 0.86, EPS -7.43, a 1:100 split 08/03, 39.45M
        volume, 3 month average 7.48M. No headline, no filing: the fundamentals alone score >= 60 (a no-buy at the
        threshold), turnover is only a feature, and EPS larger than the price makes it session_only."""
        fund = {'Market_Cap': 926800, 'Float_Shares': 1.06e6, 'High_52W': 143.0, 'EPS_TTM': -7.43,
                'Last_Split_Date': '2026-08-03', 'Last_Split_Factor': '1:100', 'Volume': 39.45e6,
                'Avg_Volume_3M': 7.48e6}
        chk = T.Checker(self.root, sources={T.FUND_SOURCE: lambda t, d: {'ok': True, 'fund': fund},
                                            'edgar': lambda t, d: {'ok': True, 'filings': []}}, wait=1.0)
        now = datetime.datetime(2026, 11, 2, 10, 0)
        why, info = T.pre_buy_toxicity('WETO', {'Close': 0.86, 'Buy_Start': 0.86}, now, self.root, chk, threshold=60)
        self.assertGreaterEqual(info['toxicity'], 60)
        self.assertIn('at or over 60', why)
        for part in ('market cap under $5M', '52w high', 'negative EPS under $1', 'reverse split 2026-08-03 1:100'):
            self.assertIn(part, info['toxicity_reasons'])
        self.assertNotIn('turnover', info['toxicity_reasons'])       # a volatility feature, never toxicity
        self.assertEqual((info['float'], info['turnover_pct'], info['adv3m_float_x']), (1.06e6, 3721.7, 7.06))
        self.assertTrue(info['session_only'])
        self.assertIn('EPS -7.43 larger than the price 0.86', info['session_only_reason'])
        self.assertEqual(T.pre_buy_toxicity('WETO', {'Close': 0.86}, now, self.root, chk)[0], '')   # no threshold
        self.assertIn('session only', T.pre_buy_toxicity('WETO', {'Close': 0.86}, now, self.root, chk, night=True)[0])
        ok = dict(fund, EPS_TTM=-0.5)                                 # |EPS| under the price: not session_only
        self.assertEqual(T.session_only_reason({**ok, 'Close': 0.86}), '')

    def test_empty_alpaca_splits_keep_yahoos_reverse_split(self):
        """CNSY 11/03: alpaca_splits answered ok with no splits, Yahoo had 2026-04-02 1:25. Yahoo's split stays,
        with its reverse split points; a newer Alpaca split wins, an older one does not."""
        yahoo = {'Last_Split_Date': '2026-04-02', 'Last_Split_Factor': '1:25'}
        self.assertEqual(T.merge_split(yahoo, {'ok': True, 'fund': {}, 'splits': []}), yahoo)
        self.assertEqual(T.merge_split(yahoo, {'ok': False, 'note': 'down'}), yahoo)
        self.assertEqual(T.merge_split(yahoo, None), yahoo)
        newer = {'ok': True, 'fund': {'Last_Split_Date': '2026-09-15', 'Last_Split_Factor': '1:10'}}
        self.assertEqual(T.merge_split(yahoo, newer), newer['fund'])
        older = {'ok': True, 'fund': {'Last_Split_Date': '2025-12-01', 'Last_Split_Factor': '1:8'}}
        self.assertEqual(T.merge_split(yahoo, older), yahoo)
        self.assertEqual(T.merge_split({'Market_Cap': 1}, older), {'Market_Cap': 1, **older['fund']})

        now = datetime.datetime(2026, 11, 3, 10, 0)
        for i, (split, want) in enumerate((({'ok': True, 'fund': {}, 'splits': []}, 'reverse split 2026-04-02 1:25'),
                                           (newer, 'reverse split 2026-09-15 1:10'))):
            chk = T.Checker(self.root / str(i) / 'news', sources={
                T.FUND_SOURCE: lambda t, d: {'ok': True, 'fund': dict(yahoo)},
                T.SPLIT_SOURCE: lambda t, d, s=split: s,
                'edgar': lambda t, d: {'ok': True, 'filings': []}}, wait=1.0)
            why, info = T.pre_buy_toxicity('CNSY', {'Close': 3.0, 'Buy_Start': 3.0}, now, chk.root, chk)
            self.assertIn(want, info['toxicity_reasons'])

    def test_manual_items_and_categories(self):
        """Items a person added (api 'manual') are never market-wide; extra.category (or the learn case's) counts
        directly."""
        by = self.root / 'by_symbol'
        by.mkdir()
        (self.root / 'learn_cases').mkdir()
        (by / 'WETO.json').write_text(json.dumps({'items': [
            {'id': 'm1', 'time': '2026-11-02T05:00:00Z', 'title': 'Something odd from the app', 'apis': ['manual'],
             'symbols': [f"S{i}" for i in range(9)]},
            {'id': 'm2', 'time': '2026-11-02T05:00:00Z', 'title': 'Untitled', 'apis': ['finnhub'], 'symbols': ['WETO'],
             'extra': {'category': 'authorized_share_increase'}}]}))
        (self.root / 'learn_cases' / '2026-11-02_WETO.json').write_text(json.dumps(
            {'items_added': [{'id': 'm1', 'category': 'late_filing'}]}))
        chk = T.Checker(self.root, sources={}, wait=0.1)
        got = {f['flag'] for f in chk.check('WETO', TODAY)['flags']}
        self.assertEqual(got, {'late_filing', 'share_capital'})

    def spike_bars(self):
        import pandas as pd
        idx = pd.date_range('2026-11-02 09:30', '2026-11-02 11:09', freq='1min', tz='America/New_York')
        df = pd.DataFrame({'Open': 0.80, 'High': 0.81, 'Low': 0.79, 'Close': 0.80, 'Volume': 10000.0}, index=idx)
        df.loc[pd.Timestamp('2026-11-02 11:00', tz='America/New_York'), ['High', 'Close', 'Volume']] = [1.10, 1.05, 5e5]
        return df

    def spike_checker(self, fund):
        return T.Checker(self.root, sources={'edgar': lambda t, d: {'ok': True, 'filings': []},
                                             T.FUND_SOURCE: lambda t, d: {'ok': True, 'fund': fund}}, wait=1.0)

    def test_distressed_post_spike_lock(self):
        """WETO-like: distressed (collapse, EPS loss over the price, cap under $5M); the spike at 11:00 (+37 % on 50x
        volume); a buy at 11:09 is refused for the rest of the day, long or short. Before the spike: no lock."""
        fund = {'Market_Cap': 926800, 'High_52W': 143.0, 'EPS_TTM': -7.43}
        chk = self.spike_checker(fund)
        why, info = T.pre_buy_toxicity('WETO', {'Close': 1.0}, datetime.datetime(2026, 11, 2, 11, 9), self.root, chk,
                                       bars=self.spike_bars())
        self.assertTrue(info['distressed']['fired'], info['distressed'])
        self.assertIn('distressed_post_spike_lock', info['hard_flags'])
        self.assertTrue(why.startswith('distressed_post_spike_lock'), why)
        self.assertTrue(info['session_only'])
        watch = (self.root.parent / 'shorts' / 'watch.jsonl').read_text()     # the shorts core's watch list
        self.assertIn('"symbol": "WETO"', watch)
        early = self.spike_bars()[:'2026-11-02 10:59']
        why, info = T.pre_buy_toxicity('WETO', {'Close': 0.8}, datetime.datetime(2026, 11, 2, 10, 59), self.root, chk,
                                       bars=early)
        self.assertNotIn('distressed_post_spike_lock', info['hard_flags'])

    def test_same_spike_not_locked_when_not_distressed(self):
        chk = self.spike_checker({'Market_Cap': 5e8, 'High_52W': 1.5, 'EPS_TTM': 0.4})
        why, info = T.pre_buy_toxicity('GOOD', {'Close': 1.0}, datetime.datetime(2026, 11, 2, 11, 9), self.root, chk,
                                       bars=self.spike_bars())
        self.assertFalse(info['distressed']['fired'])
        self.assertEqual((why, info['hard_flags']), ('', []))

    def test_distressed_components(self):
        bear = [[f"d{i}", 10 - i * 0.05 + 0.2, 10 - i * 0.05 - 0.2, 10 - i * 0.05] for i in range(120)]
        self.assertTrue(T.daily_fully_bearish(bear, 3.0)['bearish'])
        self.assertFalse(T.daily_fully_bearish(bear, 20.0)['bearish'])
        self.assertEqual(T.daily_fully_bearish(bear[:10], 3.0), {})                    # too few bars: unknown
        d = T.distressed({'Close': 0.86, 'Market_Cap': 926800}, [], True, TODAY)
        self.assertEqual((d['fired'], d['components']), (False, ['market_cap_under_5m', 'daily_fully_bearish']))
        d = T.distressed({'Close': 0.86, 'Market_Cap': 926800, 'EPS_TTM': -7.43}, [], True, TODAY)
        self.assertTrue(d['fired'])
        why, info = T.pre_buy_toxicity('X', {'Close': 5.0}, datetime.datetime(2026, 11, 2, 10, 0), self.root,
                                       T.Checker(self.root, sources={}, wait=0.1), daily_bearish=True)
        self.assertEqual(info['session_only_reasons'], ['daily bearish'])              # the MTF flag, for a long

    def test_never_raises(self):
        chk = T.Checker(self.root, sources={})
        with mock.patch.object(chk, '_check', side_effect=RuntimeError('x')):
            self.assertTrue(chk.check('WETO', TODAY)['unknown'])
        with mock.patch.object(T, 'checker', side_effect=RuntimeError('x')):
            self.assertEqual(T.gate({'Buy_Start': 5}, 'ABC', TODAY, self.root), ({'Buy_Start': 5}, ''))


def flagged_checker(root, tickers=('NEWS', 'RUN')):
    def edgar(t, d):
        return {'ok': True, 'names': [], 'filings': [{'date': '2026-10-15', 'form': 'NT 20-F'}] if t in tickers else []}
    return T.Checker(root, sources={'edgar': edgar}, wait=1.0)


NEWS = dict(News_Hot_Rating='up_lot', News_Hot_Title='Runco wins $2 billion Army contract',
            News_Hot_Time='2026-10-21T13:55:00Z')


class TraderPaths(unittest.TestCase):
    def setUp(self):
        self.h = Harness()

    def tearDown(self):
        self.h.close()

    def buys(self, when=None):
        return [r['intent']['ticker'] for r in self.h.trader(when or at(10, 5)).ledger.records
                if r['event'] == 'placed' and r['intent']['purpose'] == 'entry']

    def cycle(self, on, flagged=('NEWS', 'RUN')):
        self.h.settings = v1_settings(toxicity_hard_flags=on, toxicity_mode='gate', max_total_exposure=5000.0)
        chk = flagged_checker(self.h.paths.data_dir / 'news', flagged)
        with mock.patch.object(T, 'checker', return_value=chk):
            self.h.trader(at(10, 0)).cycle()

    def test_list_and_news_paths_refused(self):
        self.h.write([plan_row(), plan_row(Ticker='NEWS', DT_Rank=2, **NEWS), plan_row(Ticker='OK', DT_Rank=3)])
        self.cycle(True)
        self.assertEqual(self.buys(), ['OK'])
        recs = self.h.trader(at(10, 5)).ledger.records
        ref = {r['ticker']: r for r in recs if r['event'] == 'refused'}
        for t in ('RUN', 'NEWS'):                                     # the list path and the news book
            self.assertIn('hard flags: late_filing 2026-10-15 NT 20-F', ref[t]['reason'])
            self.assertGreaterEqual(ref[t]['toxicity'], 60)
            self.assertIn('hard: late_filing', ref[t]['toxicity_reasons'])

    def test_off_buys_as_before(self):
        self.h.write([plan_row(), plan_row(Ticker='NEWS', DT_Rank=2, **NEWS)])
        self.cycle(False)
        self.assertEqual(sorted(self.buys()), ['NEWS', 'RUN'])

    def test_runner_row_refused(self):
        self.h.write([plan_row(Ticker='NEWS', Runner_Gain_Pct=80.0, **NEWS)])
        self.cycle(True)
        self.assertEqual(self.buys(), [])

    def test_live_never_checks(self):
        s = TradeSettings(toxicity_hard_flags=True, toxicity_mode='gate')
        self.assertFalse(s.live_settings().toxicity_hard_flags)
        self.assertFalse(s.live_rules().toxicity_hard_flags)
        self.assertFalse(TradeSettings().toxicity_hard_flags)          # code default off (the script turns it on)
        t = self.h.trader(at(10, 0))
        t.mode, t.settings = 'live', s
        with mock.patch.object(T, 'gate', side_effect=AssertionError('checked in live')):
            self.assertEqual(t._hard_flags({'Buy_Start': 0.5}, 'X'), ({'Buy_Start': 0.5}, ''))


def eps_checker(root, eps=-20.0):
    """No flags; EPS (TTM) larger than the price: session_only."""
    return T.Checker(root, sources={'edgar': lambda t, d: {'ok': True, 'filings': []},
                                    T.FUND_SOURCE: lambda t, d: {'ok': True, 'fund': {'EPS_TTM': eps}}}, wait=1.0)


class SessionOnly(unittest.TestCase):
    """session_only (EPS < 0 and larger than the price, or a hard flag): flat before the session ends - pre-market
    by 09:29, regular by 15:55, after hours by 19:55 - and never carried into another session."""

    def setUp(self):
        self.h = Harness()

    def tearDown(self):
        self.h.close()

    def trader(self, when, phase_entered='regular', why='EPS -20 larger than the price 9.8'):
        t = self.h.trader(when)
        entered = {'pre': at(8, 0), 'regular': at(10, 0), 'post': at(16, 30)}[phase_entered]
        t.ledger.records.append({'time': entered.isoformat(), 'event': 'entry_levels', 'ticker': 'RUN',
                                 'session_only': why})
        return t

    def due(self, hh, mm, entered='regular', why='EPS -20 larger than the price 9.8'):
        self.h.settings = v1_settings(toxicity_hard_flags=True, toxicity_mode='gate', extended_hours=True)
        t = self.trader(at(hh, mm), entered, why)
        return t._session_only_due('RUN', t.ledger.state())

    def test_each_session_end(self):
        self.assertEqual(self.due(9, 20, 'pre'), '')
        self.assertIn('pre session ends at 09:29', self.due(9, 24, 'pre'))
        self.assertEqual(self.due(15, 49), '')
        self.assertIn('regular session ends at 15:55', self.due(15, 50))
        self.assertEqual(self.due(19, 49, 'post'), '')
        self.assertIn('post session ends at 19:55', self.due(19, 50, 'post'))

    def test_carry_is_sold_at_once(self):
        self.assertIn('carried from the pre session', self.due(9, 35, 'pre'))
        self.assertIn('carried from the regular session', self.due(16, 5, 'regular'))

    def test_off_or_live_never(self):
        self.h.settings = v1_settings(toxicity_hard_flags=False, extended_hours=True)
        t = self.trader(at(15, 52))
        self.assertEqual(t._session_only_due('RUN', t.ledger.state()), '')
        self.h.settings = v1_settings(toxicity_hard_flags=True, toxicity_mode='gate', extended_hours=True)
        t = self.trader(at(15, 52))
        t.mode = 'live'
        self.assertEqual(t._session_only_due('RUN', t.ledger.state()), '')

    def test_bought_then_sold_before_the_regular_end(self):
        """A buy marked session_only at entry (entry_levels.session_only) is sold with a marketable limit at 15:50."""
        self.h.settings = v1_settings(toxicity_hard_flags=True, toxicity_mode='gate', extended_hours=True)
        chk = eps_checker(self.h.paths.data_dir / 'news')
        with mock.patch.object(T, 'checker', return_value=chk):
            self.h.trader(at(10, 0)).cycle()
            t = self.h.trader(at(10, 1))
            lv = [r for r in t.ledger.records if r['event'] == 'entry_levels']
            self.assertIn('EPS -20 larger than the price', lv[0]['session_only'])
            for o in t.ledger.state().open_orders(purpose='entry'):
                t.ledger.append('status', client_order_id=o['client_order_id'], ticker=o['ticker'], status='FILLED',
                                filled_qty=o['quantity'], filled_price=o['limit_price'])
            self.h.trader(at(15, 50)).cycle()
            recs = self.h.trader(at(15, 51)).ledger.records
        self.assertTrue([r for r in recs if r['event'] == 'session_only_exit' and r['ticker'] == 'RUN'])
        sells = [r['intent'] for r in recs if r['event'] == 'placed' and r['intent']['leg'] == 'xs']
        self.assertTrue(sells and sells[-1]['order_type'] == 'LIMIT', sells)

    def test_flagged_after_entry_is_sold_too(self):
        """Held from before the flags: checked at the session end, ledgered, sold."""
        self.h.settings = v1_settings(toxicity_hard_flags=True, toxicity_mode='gate', extended_hours=True)
        t = self.trader(at(15, 50), why='')
        chk = flagged_checker(self.h.paths.data_dir / 'news', ('RUN',))
        with mock.patch.object(T, 'checker', return_value=chk):
            why = t._session_only_due('RUN', t.ledger.state())
        self.assertIn('hard flags: late_filing', why)
        self.assertTrue([r for r in t.ledger.records if r['event'] == 'session_only'])


class NightPath(unittest.TestCase):
    def test_night_refuses_a_flagged_ticker(self):
        import test_night
        case = test_night.Night('test_toxic_stock_is_a_day_trade_only')
        case.setUp()
        try:
            case.news(title='NITE wins FDA approval')
            case.broker.quote = {'NITE': 5.0}
            when = test_night.et(test_night.WED, 21, 0)
            chk = flagged_checker(case.data / 'news', ('NITE',))
            with mock.patch.object(T, 'checker', return_value=chk):
                case.trader(when, s=test_night.settings(toxicity_hard_flags=True, toxicity_mode='gate')).night_cycle()
            ref = [r for r in case.records(when, 'refused') if r['ticker'] == 'NITE']
            self.assertTrue(ref and 'hard flags: late_filing' in ref[-1]['reason'], ref)
            self.assertEqual(case.buys(when), [])
        finally:
            case.tearDown()

    def test_night_refuses_a_session_only_ticker(self):
        import test_night
        case = test_night.Night('test_toxic_stock_is_a_day_trade_only')
        case.setUp()
        try:
            case.news(title='NITE wins FDA approval')
            case.broker.quote = {'NITE': 5.0}
            when = test_night.et(test_night.WED, 21, 0)
            with mock.patch.object(T, 'checker', return_value=eps_checker(case.data / 'news')):
                case.trader(when, s=test_night.settings(toxicity_hard_flags=True, toxicity_mode='gate')).night_cycle()
            ref = [r for r in case.records(when, 'refused') if r['ticker'] == 'NITE']
            self.assertTrue(ref and 'session only' in ref[-1]['reason'], ref)
            self.assertEqual(case.buys(when), [])
        finally:
            case.tearDown()



class LocalHeadlinesSymbolsN(unittest.TestCase):
    # 12/05/2026: by_symbol items carry symbols_n (the count) instead of the symbols list; local_headlines reads
    # either, so a 200-ticker roundup still counts as a roundup
    def test_symbols_n_or_list(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d) / 'news'
            by = T.news_tree(root, 'by_symbol')
            by.mkdir(parents=True)
            items = [{'id': 'a', 'time': '2026-12-04T10:00:00Z', 'title': 'Roundup', 'symbols_n': 200},
                     {'id': 'b', 'time': '2026-12-04T11:00:00Z', 'title': 'Old line', 'symbols': ['XA', 'XB']}]
            (by / 'XA.json').write_text(json.dumps({'symbol': 'XA', 'items': items}))
            got = {h['title']: h['symbols_n'] for h in T.local_headlines(root, 'XA')}
            self.assertEqual(got, {'Roundup': 200, 'Old line': 2})


if __name__ == '__main__':
    unittest.main()
