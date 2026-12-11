# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""Every implemented news API on canned answers (no network), their failures and the frameworks."""

import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # fakes.py, also when run as tests.<name> from python/osa_news
from fakes import NOW, api, fixture, temp_data

from osa_news import apis, paths
from osa_news.apis.framework import ApiError
from osa_news.httpget import HttpError

TOKEN = 'SECRETtoken12345'


class FinvizTest(unittest.TestCase):
    def test_batch_items(self):
        a = api('finviz', [('news_export.ashx', fixture('finviz.csv'))], keys={'FINVIZ_AUTH_TOKEN': TOKEN},
                settings={'batch_size': 2})
        res = a.fetch(['XRX', 'ZTPH', 'BOOM'], since=NOW.replace(day=1))
        self.assertEqual(res.requests, 2)                   # 3 symbols, batches of 2
        self.assertIn('t=XRX%2CZTPH', a.http.urls[0])
        titles = {i['title']: i for i in res.items}
        self.assertNotIn('Not asked for', titles)           # AAPL was not asked
        xrx = titles['Xandar Imaging bonds tumble after Q3 loss, outlook cut and debt swap']
        self.assertEqual(xrx['symbols'], ['XRX'])
        self.assertEqual(xrx['time'], '2026-10-30T16:28:56Z')   # 12:28:56 ET (EDT)
        self.assertEqual(xrx['publisher'], 'Pitchbook')
        self.assertEqual(titles['Zeta Pharma announces FDA approval']['kind'], 'press_release')
        self.assertIn('Regulatory', titles['Zeta Pharma announces FDA approval']['tags'])

    def test_no_token_skipped_quietly(self):
        a = api('finviz')
        self.assertIn('no key', a.available())

    def test_html_page_is_an_error_and_token_redacted(self):
        a = api('finviz', [('news_export.ashx', b'<html>login</html>')], keys={'FINVIZ_AUTH_TOKEN': TOKEN})
        with self.assertRaises(ApiError):
            a.fetch(['XRX'])
        b = api('finviz', [('news_export.ashx', HttpError('HTTP 401'))], keys={'FINVIZ_AUTH_TOKEN': TOKEN})
        with self.assertRaises(ApiError) as cm:
            b.fetch(['XRX'])
        self.assertNotIn(TOKEN, str(cm.exception))
        self.assertIn('<redacted>', str(cm.exception))


class KeyedApisTest(unittest.TestCase):
    def test_benzinga(self):
        a = api('benzinga', [('api.benzinga.com', fixture('benzinga.json'))], keys={'BENZINGA_API_KEY': TOKEN})
        res = a.fetch(['XRX', 'BOOM'], since=NOW.replace(day=29))
        kinds = {i['symbols'][0]: i['kind'] for i in res.items}
        self.assertEqual(kinds, {'XRX': 'analyst', 'BOOM': 'press_release'})
        boom = [i for i in res.items if i['symbols'] == ['BOOM']][0]
        self.assertIn('Offering', boom['tags'])
        self.assertEqual(boom['time'], '2026-10-30T11:00:00Z')
        self.assertIn('dateFrom=2026-10-29', a.http.urls[0])

    def test_benzinga_without_key(self):
        self.assertEqual(api('benzinga').available(), 'no key (BENZINGA_API_KEY)')

    def test_alpaca_keys_in_headers_not_url(self):
        keys = {'APCA_API_KEY_ID': 'KEYID123456', 'APCA_API_SECRET_KEY': TOKEN}
        a = api('alpaca', [('data.alpaca.markets', fixture('alpaca.json'))], keys=keys)
        res = a.fetch(['XRX'])
        self.assertEqual(len(res.items), 1)
        self.assertEqual(res.items[0]['symbols'], ['XRX'])          # HPQ was not asked
        self.assertEqual(res.items[0]['publisher'], 'Benzinga')
        self.assertNotIn(TOKEN, a.http.urls[0])
        self.assertEqual(a.http.headers[0]['APCA-API-SECRET-KEY'], TOKEN)


class KeyedNewApisTest(unittest.TestCase):
    def test_finnhub(self):
        a = api('finnhub', [('finnhub.io', fixture('finnhub.json'))], keys={'FINNHUB_API_KEY': TOKEN})
        res = a.fetch(['XRX'], since=NOW.replace(day=28))
        self.assertEqual(res.items[0]['time'], '2026-10-30T14:24:00Z')
        self.assertEqual(res.items[0]['publisher'], 'Reuters')
        self.assertIn('from=2026-10-28', a.http.urls[0])
        self.assertIn('no key', api('finnhub').available())

    def test_alphavantage_and_daily_budget(self):
        d = temp_data()
        a = api('alphavantage', [('alphavantage.co', fixture('alphavantage.json'))],
                keys={'ALPHAVANTAGE_API_KEY': TOKEN}, settings={'max_requests_per_day': 2}, data=d)
        res = a.fetch(['XRX', 'BOOM', 'MPT'])
        self.assertEqual(res.requests, 2)                           # the third waits for tomorrow
        self.assertEqual(res.items[0]['symbols'], ['XRX'])          # the AAPL story is not about XRX
        self.assertEqual(res.items[0]['time'], '2026-10-30T12:30:00Z')     # 08:30 ET
        self.assertEqual(res.items[0]['rating'], 'explode')
        self.assertIn('budget', a.available())
        self.assertEqual(api('alphavantage', keys={'ALPHAVANTAGE_API_KEY': TOKEN},
                             settings={'max_requests_per_day': 2}, data=temp_data()).available(), '')
        with self.assertRaises(ApiError):
            api('alphavantage', [('alphavantage.co', b'{"Information": "rate limit"}')],
                keys={'ALPHAVANTAGE_API_KEY': TOKEN}, data=temp_data()).fetch(['XRX'])

    def test_marketaux(self):
        a = api('marketaux', [('marketaux.com', fixture('marketaux.json'))], keys={'MARKETAUX_API_TOKEN': TOKEN},
                data=temp_data())
        res = a.fetch(['BOOM', 'XRX'])
        self.assertEqual(res.items[0]['symbols'], ['BOOM'])
        self.assertIn('symbols=BOOM%2CXRX', a.http.urls[0])
        self.assertEqual(a.settings['max_requests_per_day'], 90)

    def test_massive_news_and_benzinga(self):
        a = api('massive', [('/v2/reference/news', fixture('massive_news.json')),
                            ('/benzinga/v2/news', fixture('massive_benzinga.json'))], keys={'MASSIVE_API_KEY': TOKEN},
                settings={'sources': ['news', 'benzinga']})
        res = a.fetch(['XRX'])
        by = {i['title']: i for i in res.items}
        self.assertEqual(by['Xandar Imaging stock plunges 40% on outlook cut']['symbols'], ['XRX'])
        self.assertEqual(by['Globex Securities Downgrades Xandar Imaging to Underweight']['kind'], 'analyst')
        self.assertEqual(res.requests, 2)
        b = api('massive', [('/benzinga/v2/news', HttpError('HTTP 403 Forbidden'))], keys={'MASSIVE_API_KEY': TOKEN},
                settings={'sources': ['benzinga']})
        with self.assertRaises(ApiError) as cm:
            b.fetch(['XRX'])
        self.assertNotIn(TOKEN, str(cm.exception))
        self.assertEqual(api('massive').settings['sources'], ['news'])     # Benzinga only with the add-on


class FreeApisTest(unittest.TestCase):
    def test_yahoo_removed_disabled_slot(self):
        """PROD e9d376a (11/20): no yfinance news; the name stays as a disabled framework slot."""
        a = api('yahoo', [('feeds.finance.yahoo.com', fixture('yahoo_rss.xml'))])
        self.assertFalse(a.IMPLEMENTED)
        self.assertFalse(a.settings['enabled'])
        self.assertIn('not implemented', a.available())
        with self.assertRaises(NotImplementedError):
            a.fetch(['XRX'])
        self.assertEqual(a.http.urls, [])
        self.assertIn('yahoo', apis.NEWS_API_NAMES)                     # the registry order is unchanged

    def test_nasdaq(self):
        a = api('nasdaq', [('api.nasdaq.com', fixture('nasdaq.json'))])
        res = a.fetch(['XRX'])
        first = res.items[0]
        self.assertEqual(first['time'], '2026-10-30T17:00:00Z')        # 3 hours before NOW
        self.assertEqual(first['symbols'], ['XRX'])
        self.assertTrue(first['url'].startswith('https://www.nasdaq.com/articles/'))
        self.assertEqual(res.items[1]['time'], '2026-10-27T04:00:00Z')  # no "ago": the date, 00:00 ET
        self.assertIn('q=xrx%7Cstocks', a.http.urls[0])

    def test_sec_current_and_filings(self):
        data = temp_data()
        ua = {'user_agent': 'Test Operator ops@example.com'}
        a = api('sec', [('company_tickers.json', fixture('sec_tickers.json')),
                        ('browse-edgar', fixture('sec_current.atom'))], settings={**ua, 'forms': ['8-K']}, data=data)
        self.assertEqual(a.available(), '')
        res = a.fetch()
        by = {i['symbols'][0]: i for i in res.items}
        self.assertEqual(set(by), {'XRX', 'BOOM'})                      # the private filer has no ticker
        self.assertEqual(by['XRX']['kind'], 'filing')
        self.assertIn('results of operations', by['XRX']['title'])
        self.assertIn('Earnings', by['XRX']['tags'])
        self.assertIn('Offering', by['BOOM']['tags'])
        self.assertEqual(by['XRX']['time'], '2026-10-30T11:01:12Z')
        self.assertTrue(os.path.exists(os.path.join(paths.sec_root(data), 'company_tickers.json')))   # db/news/sec
        b = api('sec_filings', [('company_tickers.json', fixture('sec_tickers.json')),
                                ('data.sec.gov/submissions/CIK0009770450', fixture('sec_submissions.json'))],
                settings=ua, data=data)
        res = b.fetch(['XRX', 'ZZZZ'], since=NOW.replace(day=1))
        self.assertEqual(len(res.items), 1)                             # form 4 and the August 8-K left out
        self.assertTrue(res.items[0]['url'].endswith('/000977045026000101/xrx-8k.htm'))
        self.assertEqual(res.errors, [])                                # ZZZZ: no CIK, no request

    def test_sec_needs_contact_user_agent(self):
        self.assertIn('user_agent', api('sec').available())
        self.assertIn('user_agent', api('sec', settings={'user_agent': 'no email'}).available())

    def test_wires_tickers_in_text(self):
        a = api('wires', [('prnewswire.com', fixture('prnewswire.xml')), ('businesswire', HttpError('HTTP 403')),
                          ('globenewswire', HttpError('HTTP 403'))])
        res = a.fetch()
        by = {i['title']: i['symbols'] for i in res.items}
        self.assertEqual(by['Boom Holdings Announces Pricing of $20 Million Registered Direct Offering'], ['BOOM'])
        self.assertEqual(by['Two listed companies merge'], ['ALP', 'BETA', 'GAMMA'])
        self.assertNotIn('A private company raises money', by)
        self.assertEqual(len(res.errors), 2)                            # the two failing wires, the rest kept
        self.assertTrue(all(i['kind'] == 'press_release' for i in res.items))

    def test_halts(self):
        a = api('nasdaq_halts', [('nasdaqtrader.com', fixture('halts.xml'))])
        res = a.fetch()
        by = {i['symbols'][0]: i for i in res.items}
        self.assertEqual(by['QRTO']['kind'], 'halt')
        self.assertEqual(by['QRTO']['tags'], ['Halt'])
        self.assertEqual(by['QRTO']['time'], '2026-10-30T23:50:00Z')
        self.assertIn('resumed 10/30/2026 10:20:02', by['ZTPH']['title'])

    def test_google(self):
        a = api('google', [('news.google.com', fixture('google.xml'))])
        res = a.fetch(['QZSI'])
        self.assertEqual(res.items[0]['title'], 'Quasarion (QZSI) shares jump on new sequencer')
        self.assertEqual(api('google', [('news.google.com', fixture('google.xml'))]).fetch(['QZS']).items, [])
        self.assertEqual(res.items[0]['publisher'], 'Investing.com')


class StackTest(unittest.TestCase):
    def test_every_api_has_the_interface(self):
        for name in apis.NEWS_API_NAMES:
            a = apis.get(name, data=temp_data())
            self.assertEqual(a.NAME, name)
            self.assertIn(a.KIND, ('per_symbol', 'batch', 'market_wide'))
            self.assertTrue(a.TITLE)
            for key in ('poll_sec', 'slow_poll_sec', 'rate_per_min', 'batch_size', 'timeout_sec', 'enabled'):
                self.assertIn(key, a.settings)

    def test_frameworks_are_off(self):
        for name in ('polygon', 'tiingo', 'webull', 'stocktwits'):
            a = apis.get(name, data=temp_data())
            self.assertFalse(a.IMPLEMENTED)
            self.assertIn('not implemented', a.available())
            with self.assertRaises(NotImplementedError):
                a.fetch(['AAPL'])

    def test_settings_file_overrides(self):
        data = temp_data()
        os.makedirs(os.path.join(data, 'news', 'nasdaq'))
        with open(os.path.join(data, 'news', 'nasdaq', 'api_settings.json'), 'w') as h:
            json.dump({'poll_sec': 42, 'enabled': False, 'bogus': 1}, h)
        a = apis.get('nasdaq', data=data)
        self.assertEqual(a.settings['poll_sec'], 42)
        self.assertNotIn('bogus', a.settings)
        self.assertIn('disabled', a.available())

    def test_unknown_api(self):
        with self.assertRaises(KeyError):
            apis.get('nope')


class FetchTest(unittest.TestCase):
    def test_budget_limits_per_symbol_apis_by_rate(self):
        from osa_news.fetch import fetch_symbols
        y = api('nasdaq', [('api.nasdaq.com', fixture('nasdaq.json'))], settings={'rate_per_min': 40})
        f = api('finviz', [('news_export.ashx', fixture('finviz.csv'))], keys={'FINVIZ_AUTH_TOKEN': TOKEN})
        syms = [f"S{i}" for i in range(40)]
        out = fetch_symbols(syms, apis=[y, f], budget_sec=30, per_symbol_limit=30)
        self.assertEqual(out['apis']['nasdaq']['requests'], 16)     # 30 s x 40/min x 0.8
        self.assertEqual(out['apis']['finviz']['requests'], 4)      # batches of 10: every symbol


if __name__ == '__main__':
    unittest.main()
