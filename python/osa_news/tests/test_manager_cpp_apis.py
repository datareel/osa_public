# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""Per-API output parity: the C++ API stack (cpp/bin/osa_news_apis_selftest) against the Python APIs on the same
recorded responses, the same fake clock and the same fake keys: every item byte for byte (json.dumps as the store
writes it), the partial errors, the request count, the URLs asked (query parameters in the same order), the raised
error text, the settings and available(). Skipped when the binary is not built."""

import json
import os
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # fakes.py, also when run as tests.<name> from python/osa_news
from fakes import FIXTURES, NOW, api, temp_data

from osa_news import apis, items
from osa_news.apis.framework import BASE_DEFAULTS
from osa_news.httpget import HttpError

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..', '..'))
BIN = os.path.join(os.environ.get('OSA_PROD_REPO') or os.path.expanduser('~/git/osa_prod'), 'cpp', 'bin', 'osa_news_apis_selftest')
CHILD = os.path.join(REPO, 'python', 'osa_news', 'osa_news', 'cpp_child.py')
TOKEN = 'SECRETtoken12345'
KEYS = {'FINVIZ_AUTH_TOKEN': TOKEN, 'BENZINGA_API_KEY': TOKEN, 'APCA_API_KEY_ID': 'KEYID123456',
        'APCA_API_SECRET_KEY': TOKEN, 'MASSIVE_API_KEY': TOKEN, 'FINNHUB_API_KEY': TOKEN,
        'MARKETAUX_API_TOKEN': TOKEN, 'ALPHAVANTAGE_API_KEY': TOKEN}
UA = {'user_agent': 'Test Operator ops@example.com'}
SINCE_DAY1 = NOW.replace(day=1)


def dumps(item):
    return json.dumps(item, separators=(',', ':'), ensure_ascii=False)


def fx(name):
    return os.path.join(FIXTURES, name)


# (label, api, symbols, since (datetime or None), routes [(substring, fixture file | ('error', text))], settings)
CASES = [
    ('finviz', 'finviz', ['XRX', 'ZTPH', 'BOOM'], SINCE_DAY1, [('news_export.ashx', 'finviz.csv')], {'batch_size': 2}),
    ('finviz one symbol', 'finviz', ['XRX'], SINCE_DAY1, [('news_export.ashx', 'finviz.csv')], {}),
    ('finviz default since', 'finviz', ['XRX', 'BOOM'], None, [('news_export.ashx', 'finviz.csv')], {}),
    ('finviz html', 'finviz', ['XRX'], None, [('news_export.ashx', ('body', '<html>login</html>'))], {}),
    ('finviz 401', 'finviz', ['XRX'], None, [('news_export.ashx', ('error', 'HTTP 401 Unauthorized'))], {}),
    ('benzinga', 'benzinga', ['XRX', 'BOOM'], NOW.replace(day=29), [('api.benzinga.com', 'benzinga.json')], {}),
    ('benzinga error', 'benzinga', ['XRX'], None, [('api.benzinga.com', ('body', '{"message": "bad token"}'))], {}),
    ('alpaca', 'alpaca', ['XRX'], None, [('data.alpaca.markets', 'alpaca.json')], {}),
    ('alpaca all', 'alpaca', ['XRX', 'HPQ', 'BOOM'], SINCE_DAY1, [('data.alpaca.markets', 'alpaca.json')], {}),
    ('alpaca not json', 'alpaca', ['XRX'], None, [('data.alpaca.markets', ('body', 'Too many requests\n'))], {}),
    ('alpaca 429', 'alpaca', ['XRX'], None, [('data.alpaca.markets', ('error', 'HTTP 429 Too Many Requests'))], {}),
    ('finnhub', 'finnhub', ['XRX'], NOW.replace(day=28), [('finnhub.io', 'finnhub.json')], {}),
    ('finnhub error', 'finnhub', ['XRX', 'BOOM'], None, [('finnhub.io', ('body', '{"error": "API limit reached"}'))], {}),
    ('alphavantage budget', 'alphavantage', ['XRX', 'BOOM', 'MPT'], None, [('alphavantage.co', 'alphavantage.json')],
     {'max_requests_per_day': 2}),
    ('alphavantage note', 'alphavantage', ['XRX'], None, [('alphavantage.co', ('body', '{"Information": "rate limit"}'))], {}),
    ('marketaux', 'marketaux', ['BOOM', 'XRX'], None, [('marketaux.com', 'marketaux.json')], {}),
    ('marketaux error', 'marketaux', ['BOOM'], None,
     [('marketaux.com', ('body', '{"error": {"code": "usage_limit_reached", "message": "Usage limit reached"}}'))], {}),
    ('massive both', 'massive', ['XRX'], None, [('/v2/reference/news', 'massive_news.json'),
                                               ('/benzinga/v2/news', 'massive_benzinga.json')],
     {'sources': ['news', 'benzinga']}),
    ('massive news', 'massive', ['XRX', 'BOOM'], SINCE_DAY1, [('/v2/reference/news', 'massive_news.json')], {}),
    ('massive 403', 'massive', ['XRX'], None, [('/benzinga/v2/news', ('error', 'HTTP 403 Forbidden'))],
     {'sources': ['benzinga']}),
    ('nasdaq', 'nasdaq', ['XRX'], None, [('api.nasdaq.com', 'nasdaq.json')], {}),
    ('nasdaq two', 'nasdaq', ['XRX', 'BOOM'], None, [('api.nasdaq.com', 'nasdaq.json')], {'limit': 5}),
    ('sec', 'sec', [], None, [('company_tickers.json', 'sec_tickers.json'), ('browse-edgar', 'sec_current.atom')],
     {**UA, 'forms': ['8-K']}),
    ('sec all forms', 'sec', [], None, [('company_tickers.json', 'sec_tickers.json'), ('browse-edgar', 'sec_current.atom')],
     UA),
    ('sec no tickers', 'sec', [], None, [('browse-edgar', 'sec_current.atom')], UA),
    ('sec_filings', 'sec_filings', ['XRX', 'ZZZZ'], SINCE_DAY1,
     [('company_tickers.json', 'sec_tickers.json'), ('data.sec.gov/submissions/CIK0009770450', 'sec_submissions.json')],
     UA),
    ('sec_filings all', 'sec_filings', ['XRX'], NOW.replace(year=2025),
     [('company_tickers.json', 'sec_tickers.json'), ('data.sec.gov/submissions/CIK0009770450', 'sec_submissions.json')],
     UA),
    ('wires', 'wires', [], None, [('prnewswire.com', 'prnewswire.xml'), ('businesswire', ('error', 'HTTP 403')),
                                  ('globenewswire', ('error', 'HTTP 403'))], {}),
    ('wires bad xml', 'wires', [], None, [('prnewswire.com', ('body', '<rss><channel><item><title>x</item>'))],
     {'feeds': {'PR Newswire': 'https://www.prnewswire.com/rss/x.rss'}}),
    ('halts', 'nasdaq_halts', [], None, [('nasdaqtrader.com', 'halts.xml')], {}),
    ('google', 'google', ['QZSI'], None, [('news.google.com', 'google.xml')], {}),
    ('google short', 'google', ['QZS'], None, [('news.google.com', 'google.xml')], {}),
    ('google any', 'google', ['QZS', 'QZSI'], None, [('news.google.com', 'google.xml')], {'require_symbol': False}),
    # real answers recorded 2026-11-08 (no-key sources only)
    ('live halts', 'nasdaq_halts', [], None, [('nasdaqtrader.com', 'live_halts_20261108.xml')], {}),
    ('live wires', 'wires', [], None, [('prnewswire.com', 'live_prnewswire_20261108.xml'),
                                       ('businesswire', 'live_businesswire_20261108.xml'),
                                       ('globenewswire', ('error', 'HTTP 403 Forbidden'))], {}),
    ('live google', 'google', ['AAPL'], None, [('news.google.com', 'live_google_aapl_20261108.xml')], {}),
    ('live google any', 'google', ['AAPL'], None, [('news.google.com', 'live_google_aapl_20261108.xml')],
     {'require_symbol': False}),
    ('live nasdaq', 'nasdaq', ['AAPL'], None, [('api.nasdaq.com', 'live_nasdaq_aapl_20261108.json')], {}),
]


def _ts(dt):
    return dt.timestamp() if dt is not None else 0


def run_python(name, symbols, since, routes, settings, data):
    proutes = []
    for part, what in routes:
        if isinstance(what, tuple) and what[0] == 'error':
            proutes.append((part, HttpError(what[1])))
        elif isinstance(what, tuple):
            proutes.append((part, what[1].encode('utf-8')))
        else:
            with open(fx(what), 'rb') as handle:
                proutes.append((part, handle.read()))
    keys = {k: v for k, v in KEYS.items() if k in apis.api_class(name).KEYS}
    a = api(name, proutes, keys=keys, settings=settings, data=data)
    out = {'items': [], 'errors': [], 'requests': 0, 'error': None}
    saved = items.utc_now
    items.utc_now = lambda: NOW
    try:
        res = a.fetch(symbols, since)
        out.update(items=[dumps(i) for i in res.items], errors=[list(e) for e in res.errors], requests=res.requests)
    except Exception as error:      # noqa: BLE001 - compared with the C++ text
        out['error'] = a.redact(f"{type(error).__name__}: {error}")
    finally:
        items.utc_now = saved
    out['urls'] = a.http.urls
    out['available'] = a.available()
    return out


def run_cpp(name, symbols, since, routes, settings, data, extra_env=None, child_test=None):
    responses = []
    for part, what in routes:
        if isinstance(what, tuple) and what[0] == 'error':
            responses.append({'match': part, 'error': what[1]})
        elif isinstance(what, tuple):
            responses.append({'match': part, 'body': what[1]})
        else:
            responses.append({'match': part, 'body_file': fx(what)})
    req = {'api': name, 'symbols': symbols, 'since': _ts(since), 'data': data, 'settings': settings,
           'responses': responses, 'fake_now': NOW.timestamp()}
    if child_test is not None:
        req['child_test'] = child_test
    env = {'PATH': os.environ.get('PATH', ''), 'HOME': os.environ.get('HOME', ''), 'TZ': 'America/New_York',
           'OSA_PUBLIC_REPO': REPO}
    keys = {k: v for k, v in KEYS.items() if k in apis.api_class(name).KEYS}
    env.update(keys)
    env.update(extra_env or {})
    p = subprocess.run(['nice', '-n', '19', BIN, 'fetch'], input=json.dumps(req), stdout=subprocess.PIPE,
                       stderr=subprocess.PIPE, universal_newlines=True, env=env, timeout=120)
    if p.returncode != 0:
        raise AssertionError(f"selftest failed ({p.returncode}): {p.stderr[-500:]}")
    return json.loads(p.stdout)


@unittest.skipUnless(os.access(BIN, os.X_OK), 'osa_prod not built (osa_news_apis_selftest)')
class ApiParityTest(unittest.TestCase):
    maxDiff = None

    def test_cases(self):
        for label, name, symbols, since, routes, settings in CASES:
            with self.subTest(label):
                py = run_python(name, symbols, since, routes, settings, temp_data())
                cc = run_cpp(name, symbols, since, routes, settings, temp_data())
                for key in ('error', 'requests', 'errors', 'urls', 'available', 'items'):
                    self.assertEqual(cc[key], py[key], f"{label}: {key}")
                if not py['error']:
                    self.assertTrue(py['items'] or py['errors'] or label.startswith(('google short', 'sec no')),
                                    f"{label}: an empty case")

    def test_budget_carries_over(self):
        """The second poll on the same data folder sees the first one's budget.json (both builds write it)."""
        for build in ('python', 'cpp'):
            with self.subTest(build):
                data = temp_data()
                run = run_python if build == 'python' else run_cpp
                route = [('alphavantage.co', 'alphavantage.json')]
                first = run('alphavantage', ['XRX'], None, route, {'max_requests_per_day': 2}, data)
                second = run('alphavantage', ['BOOM', 'MPT'], None, route, {'max_requests_per_day': 2}, data)
                self.assertEqual((first['requests'], second['requests']), (1, 1))
                with open(os.path.join(data, 'news', 'alphavantage', 'budget.json')) as handle:
                    self.assertEqual(handle.read(), '{"day": "2026-10-30", "count": 2}')

    def test_sec_tickers_cache_same_bytes(self):
        written = {}
        for build, run in (('python', run_python), ('cpp', run_cpp)):
            data = temp_data()
            run('sec', [], None, [('company_tickers.json', 'sec_tickers.json'), ('browse-edgar', 'sec_current.atom')],
                UA, data)
            path = os.path.join(data, 'db', 'news', 'sec', 'company_tickers.json')
            if not os.path.exists(path):
                path = os.path.join(data, 'news', 'sec', 'company_tickers.json')
            with open(path, 'rb') as handle:
                written[build] = handle.read()
        self.assertEqual(written['cpp'], written['python'])

    def test_settings_and_available(self):
        for name in apis.NEWS_API_NAMES:
            for with_keys in (False, True):
                with self.subTest(f"{name} keys={with_keys}"):
                    data = temp_data()
                    cls = apis.api_class(name)
                    keys = {k: KEYS.get(k, TOKEN) for k in cls.KEYS} if with_keys else {}
                    from fakes import secrets
                    a = cls(secrets=secrets(**keys), data=data)
                    env = {'PATH': os.environ.get('PATH', ''), 'HOME': os.environ.get('HOME', ''), **keys}
                    p = subprocess.run([BIN, 'available'], input=json.dumps({'api': name, 'data': data}),
                                       stdout=subprocess.PIPE, universal_newlines=True, env=env, timeout=60)
                    cc = json.loads(p.stdout)
                    self.assertEqual(cc['available'], a.available())
                    self.assertEqual(json.dumps(cc['settings']), json.dumps(a.settings))
                    self.assertEqual((cc['kind'], cc['title'], cc['implemented']), (a.KIND, a.TITLE, a.IMPLEMENTED))

    def test_settings_file(self):
        data = temp_data()
        os.makedirs(os.path.join(data, 'news', 'nasdaq'))
        with open(os.path.join(data, 'news', 'nasdaq', 'api_settings.json'), 'w') as h:
            json.dump({'poll_sec': 42, 'enabled': False, 'bogus': 1, '_about': 'x'}, h)
        p = subprocess.run([BIN, 'available'], input=json.dumps({'api': 'nasdaq', 'data': data}),
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, timeout=60)
        cc = json.loads(p.stdout)
        a = apis.get('nasdaq', data=data)
        self.assertEqual(json.dumps(cc['settings']), json.dumps(a.settings))
        self.assertEqual(cc['available'], a.available())
        self.assertIn('unknown settings ignored: bogus', p.stderr)

    def test_names_in_registry_order(self):
        p = subprocess.run([BIN, 'names'], stdout=subprocess.PIPE, universal_newlines=True, timeout=60)
        self.assertEqual(p.stdout.split(), list(apis.NEWS_API_NAMES))

    def test_parse_feed(self):
        from osa_news.apis.framework import parse_feed
        for name in ('google.xml', 'halts.xml', 'prnewswire.xml', 'sec_current.atom', 'yahoo_rss.xml',
                     'live_halts_20261108.xml', 'live_prnewswire_20261108.xml', 'live_businesswire_20261108.xml',
                     'live_google_aapl_20261108.xml'):
            with self.subTest(name):
                p = subprocess.run([BIN, 'parse_feed'], input=json.dumps({'body_file': fx(name)}),
                                   stdout=subprocess.PIPE, universal_newlines=True, timeout=60)
                with open(fx(name), 'rb') as handle:
                    py = parse_feed(handle.read())
                self.assertEqual(json.dumps(json.loads(p.stdout)['entries']), json.dumps(py))

    def test_parse_feed_errors(self):
        import xml.etree.ElementTree as ET
        from osa_news.apis.framework import parse_feed
        for body in (b'', b'<rss><item><title>x</item></rss>', b'not xml', b'<rss></rss> trailing'):
            with self.subTest(body):
                path = tempfile.mktemp(prefix='feed_')
                with open(path, 'wb') as handle:
                    handle.write(body)
                p = subprocess.run([BIN, 'parse_feed'], input=json.dumps({'body_file': path}),
                                   stdout=subprocess.PIPE, universal_newlines=True, timeout=60)
                os.remove(path)
                try:
                    parse_feed(body)
                    py = None
                except ET.ParseError as error:
                    py = f"ParseError: {error}"
                self.assertEqual(json.loads(p.stdout).get('error'), py)

    def test_yahoo_is_a_disabled_framework_slot(self):
        """Yahoo news was removed 11/20 (PROD e9d376a, PROD news_apis.cpp FrameworkApi "yahoo"): the C++ API is a
        disabled framework slot as the Python one; it answers with the framework error, reads nothing and never
        starts a Python (yfinance) child."""
        marker = os.path.join(tempfile.mkdtemp(prefix='yahoo_child_'), 'started')
        child = os.path.join(os.path.dirname(marker), 'child.py')
        with open(child, 'w') as h:
            h.write(f"open({marker!r}, 'w').close()\n")
        test = {'routes': [['feeds.finance.yahoo.com', fx('yahoo_rss.xml')]], 'settings': {}, 'now': NOW.timestamp()}
        py = run_python('yahoo', ['XRX', 'BOOM'], None, [('feeds.finance.yahoo.com', 'yahoo_rss.xml')], {}, temp_data())
        cc = run_cpp('yahoo', ['XRX', 'BOOM'], None, [], {}, temp_data(),
                     extra_env={'OSA_NEWS_CHILD_TEST': '1', 'OSA_NEWS_PYTHON': sys.executable,
                                'OSA_NEWS_PY_CHILD': child}, child_test=test)
        self.assertEqual(py['items'], [])
        self.assertEqual(cc['items'], [])
        self.assertTrue((cc['error'] or '').startswith('NotImplementedError: '), cc['error'])
        self.assertEqual(cc['error'], py['error'])
        self.assertFalse(os.path.exists(marker))
        p = subprocess.run([BIN, 'available'], input=json.dumps({'api': 'yahoo', 'data': temp_data()}),
                           stdout=subprocess.PIPE, universal_newlines=True, timeout=60)
        doc = json.loads(p.stdout)
        self.assertFalse(doc['implemented'])
        self.assertFalse(doc['settings']['enabled'])
        self.assertEqual(doc['title'], apis.api_class('yahoo').TITLE)

    def test_redaction_of_keys(self):
        cc = run_cpp('finviz', ['XRX'], None, [('news_export.ashx', ('error', 'HTTP 401 Unauthorized'))], {}, temp_data())
        self.assertNotIn(TOKEN, json.dumps({k: cc[k] for k in ('error', 'errors')}))
        self.assertIn('<redacted>', cc['error'])


if __name__ == '__main__':
    unittest.main()
