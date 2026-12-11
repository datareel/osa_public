# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The ticker reader in Python (get_market_data/osa_ticker_reader.py), the twin of osa_prod's C++ osa_ticker_reader (the
TAM / FAM per-ticker reads from Alpaca, Finviz Elite and SEC EDGAR). No network in any test: every HTTP body is a
replay file (OSA_TICKER_READER_HTTP_REPLAY), and the no-key cases fail before a request.

  - osa_prod's recorded fixtures (automate/tests/ticker_reader: the paid, free and TAGX request files and their HTTP
    bodies; the clock fixed at the recording): every check of osa_prod's run_osa_ticker_reader_tests.sh, on the
    Python port - skipped without osa_prod's checkout;
  - synthetic replay bodies written here (SYNX: intraday bars over two pages, analyst headlines, a Finviz row with
    quoted / empty / scaled cells, a reverse split, an option chain, EDGAR facts with a derived row and a TTM): the
    answers' values;
  - parity: the same request files through osa_prod's built binary and through the port's stdio main give the same
    answers, line for line (values and JSON types; the lines are compared as text too) - skipped when osa_prod is not
    built;
  - the wiring (get_market_data/ticker_reader.py): OSA_TICKER_READER=on puts the port in the C++ reader's place, in
    the order of the data feeds switch; off (the default) there is no paid reader.

    python3 -m unittest tests.test_ticker_reader_py     (from python/osa_sip)
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from osa_sip import marketdata  # noqa: E402,F401 - python/ on sys.path
from osa_sip import prod_bin  # noqa: E402
from get_market_data import osa_ticker_reader as T  # noqa: E402
from get_market_data import ticker_reader as TR  # noqa: E402

PY = HERE.parents[1]
FIX = prod_bin.prod_repo() / 'automate' / 'tests' / 'ticker_reader'
NOW = '1795186800'          # 2026-11-20 10:00 US Eastern (osa_prod's recording)
CLEAR = ('OSA_DATA', 'OSAdata', 'OSAvar', 'OSA_CORE_MAIN_DATA', 'APCA_API_KEY_ID', 'APCA_API_SECRET_KEY',
         'FINVIZ_AUTH_TOKEN', 'OSA_SEC_USER_AGENT', 'OSA_TICKER_READER', 'OSA_TICKER_READER_HTTP_RECORD',
         'OSA_TICKER_READER_HTTP_REPLAY', 'OSA_TICKER_READER_NOW', 'OSA_TICKER_READER_CACHE', 'OSA_DATA_FEEDS',
         'OSA_YAHOO_SOURCE', 'OSA_ALPACA_TRADING_URL', 'OSA_TICKER_READER_OPTION_DAYS', 'OSA_MARKET_CLOSED',
         'OSA_TICKER_READER_NO_EDGAR_PROFILE', 'OSA_TICKER_READER_OFF')


def strict_diff(a, b, path='') -> list:
    """Every place two parsed answers differ, JSON types included (1 and 1.0 differ)."""
    if type(a) is not type(b):
        return [f"{path}: {type(a).__name__} {a!r:.80} vs {type(b).__name__} {b!r:.80}"]
    if isinstance(a, dict):
        out = [] if sorted(a) == sorted(b) else [f"{path}: keys {sorted(set(a) ^ set(b))}"]
        return out + [d for k in a if k in b for d in strict_diff(a[k], b[k], f"{path}.{k}")]
    if isinstance(a, list):
        out = [] if len(a) == len(b) else [f"{path}: {len(a)} vs {len(b)} items"]
        return out + [d for i, (x, y) in enumerate(zip(a, b)) for d in strict_diff(x, y, f"{path}[{i}]")]
    return [] if a == b else [f"{path}: {a!r:.80} vs {b!r:.80}"]


class Scratch(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='osa_ticker_reader_py_'))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        env = {k: v for k, v in os.environ.items() if k not in CLEAR}
        env.update(TZ='America/New_York', OSA_TICKER_READER_NOW=NOW, OSA_DATA_FEEDS='paid',
                   OSA_TICKER_READER_CACHE=str(self.tmp / 'cache'), HOME=str(self.tmp))
        p = mock.patch.dict(os.environ, env, clear=True)
        p.start()
        self.addCleanup(p.stop)

    def run_port(self, requests: list, replay: Path, feed: str = 'paid', env=None) -> list:
        """The port's stdio main on a request file, as osa_prod's test script runs the binary."""
        return self.run_proc([sys.executable, '-m', 'get_market_data.osa_ticker_reader', '--feed', feed], requests,
                             replay, env, cwd=PY)

    def run_cpp(self, requests: list, replay: Path, feed: str = 'paid', env=None) -> list:
        return self.run_proc([str(prod_bin.prod_bin('osa_ticker_reader')), '--feed', feed], requests, replay, env,
                             cwd='/')

    def run_proc(self, argv, requests, replay, env, cwd) -> list:
        e = dict(os.environ, OSA_TICKER_READER_HTTP_REPLAY=str(replay), **(env or {}))
        e['OSA_TICKER_READER_CACHE'] = str(self.tmp / f"cache_{abs(hash(tuple(argv)))}_{len(requests)}")
        text = '\n'.join(r if isinstance(r, str) else json.dumps(r) for r in requests) + '\n'
        r = subprocess.run(argv, input=text, capture_output=True, text=True, timeout=120, env=e, cwd=cwd)
        self.assertEqual(r.returncode, 0, r.stderr[-2000:])
        return r.stdout.splitlines()

    def port(self, replay: Path, feed='paid', first=None) -> T.TickerReaderPort:
        with mock.patch.dict(os.environ, {'OSA_TICKER_READER_HTTP_REPLAY': str(replay)}):
            return T.TickerReaderPort(first or {'retries': 0, 'wait': 0.1, 'request_delay': 0.0}, feed)


# ------------------------------------------------------------------------------------- osa_prod's recorded fixtures
def requests_of(name: str) -> list:
    return [x for x in (FIX / name).read_text().splitlines() if x.strip()]


@unittest.skipUnless((FIX / 'http').is_dir(), f"osa_prod's ticker reader fixtures not found ({FIX})")
class RecordedFixtureTests(Scratch):
    """osa_prod's automate/tests/run_osa_ticker_reader_tests.sh checks, on the Python port."""

    def lines(self, name, feed='paid', env=None):
        return [json.loads(x) for x in self.run_port(requests_of(name), FIX / 'http', feed, env)]

    def test_paid(self):
        P = self.lines('requests_paid.jsonl')
        self.assertEqual(len(P), 14)
        self.assertEqual(P[0], {'ready': True})
        b = P[1]['bars']
        self.assertEqual(len(b['index']), 80)
        self.assertIsNone(b['tz'])
        self.assertEqual(b['v_dtype'], 'int64')
        self.assertRegex(b['index'][0], r'^\d{4}-\d{2}-\d{2} 00:00:00$')
        self.assertEqual({len(b[k]) for k in 'ohlcv'}, {80})
        self.assertEqual(P[2]['expirations'], ['2026-11-20', '2026-11-27'])
        c = P[3]
        self.assertEqual(c['calls']['columns'], T.CHAIN_COLUMNS)
        self.assertEqual(c['puts']['columns'], c['calls']['columns'])
        self.assertEqual(c['calls']['dtypes'][9], 'int64')
        self.assertEqual(c['calls']['dtypes'][11], 'bool')
        rows = c['calls']['rows']
        self.assertGreater(len(rows), 5)
        self.assertGreater(len(c['puts']['rows']), 5)
        self.assertEqual([r[2] for r in rows], sorted(r[2] for r in rows))
        self.assertTrue(all(isinstance(r[9], int) for r in rows))
        self.assertTrue([r for r in rows if r[10] is not None and r[10] > 0])
        self.assertTrue([r for r in rows if r[11] is True])
        news = P[4]['news']
        self.assertTrue(3 < len(news) <= 10)
        for n in news:
            self.assertTrue(n['content']['title'])
            self.assertRegex(n['content']['pubDate'], r'^\d{4}-\d{2}-\d{2}T')
            self.assertIsNotNone(n['content']['provider']['displayName'])
            self.assertIsNotNone(n['content']['canonicalUrl']['url'])
        up = P[5]['upgrades']
        self.assertEqual(up['columns'], ['GradeDate', 'Firm', 'ToGrade', 'FromGrade', 'Action', 'priceTargetAction',
                                         'currentPriceTarget', 'priorPriceTarget'])
        self.assertGreater(len(up['rows']), 2)
        self.assertTrue(all(r[4] in ('up', 'down', 'main', 'init', 'reit') and r[1] for r in up['rows']))
        self.assertTrue([r for r in up['rows'] if r[4] == 'up' and r[2] and r[3]])
        self.assertFalse([r for r in up['rows'] if r[1] == 'Apple'])
        self.assertEqual(len([r for r in up['rows'] if r[1] == 'Phillip Securities' and r[6] == 310 and r[7] == 300
                              and r[5] == 'Adjusts']), 1)
        cal = P[6]['calendar']
        self.assertEqual(cal['Ex-Dividend Date'], '2026-11-12')
        self.assertNotIn('Earnings Date', cal)
        info = P[7]['info']
        self.assertEqual(len(info), 7)
        self.assertEqual(info['sharesShort']['t'], 'int')
        self.assertGreater(info['floatShares']['v'], 1e9)
        self.assertEqual(info['shortRatio']['t'], 'float')
        self.assertIsNone(info['sharesShortPriorMonth']['v'])
        self.assertIsNone(info['dateShortInterest']['v'])
        pr = P[8]['info']
        self.assertGreater(pr['marketCap'], 1e12)
        self.assertEqual((pr['longName'], pr['exchange'], pr['quoteType'], pr['lastSplitFactor']),
                         ('Apple Inc', 'NMS', 'EQUITY', '4:1'))
        self.assertIsInstance(pr['lastSplitDate'], int)
        self.assertIsInstance(pr['operatingCashflow'], float)
        self.assertIsInstance(pr['freeCashflow'], float)
        self.assertNotIn('city', pr)
        self.assertEqual(P[9]['splits'], [['2020-08-31', 4.0]])
        st = P[10]['statement']
        for label in ('Total Assets', 'Current Assets', 'Current Liabilities', 'Retained Earnings', 'Stockholders Equity',
                      'Total Liabilities Net Minority Interest', 'Working Capital'):
            self.assertIn(label, st['index'])
        self.assertEqual(st['rows'][0][0], 404548000000.0)
        self.assertEqual({len(r) for r in st['rows']}, {len(st['rows'][0])})
        inc = P[11]['statement']
        self.assertEqual(inc['rows'][inc['index'].index('Operating Income')][0], 158063000000.0)
        self.assertIn('Total Revenue', inc['index'])
        self.assertEqual(P[12]['type'], 'Unavailable')
        self.assertIn('requests', P[12]['throttle'])
        self.assertEqual(P[13]['type'], 'ValueError')
        self.assertGreaterEqual(P[1]['throttle']['requests'], 0)
        self.assertGreaterEqual(P[1]['throttle']['slept'], 0)

    def test_free(self):
        F = self.lines('requests_free.jsonl', 'free')
        self.assertEqual(F[0], {'ready': True})
        self.assertEqual(F[1]['type'], 'Unavailable')
        self.assertIn('Total Assets', F[2]['statement']['index'])
        self.assertIn('Operating Income', F[3]['statement']['index'])
        self.assertEqual(F[4]['type'], 'Unavailable')
        self.assertIn('free data feeds', F[4]['error'])
        self.assertEqual(F[5]['type'], 'Unavailable')

    def test_edgar_tag_changes_stale_facts_one_period_usd_only(self):
        X = self.lines('requests_tagx.jsonl')
        self.assertEqual(X[1]['info']['operatingCashflow'], -500)
        self.assertNotIn('freeCashflow', X[1]['info'])
        self.assertNotIn('ebitda', X[1]['info'])
        self.assertEqual(X[1]['info']['totalDebt'], 320)
        self.assertIsNone(X[2]['statement'])
        inc = X[3]['statement']
        self.assertEqual(inc['rows'][inc['index'].index('Total Revenue')][0], 222)

    def test_us_eastern_whatever_the_tz(self):
        et = self.lines('requests_paid.jsonl')
        utc = self.lines('requests_paid.jsonl', env={'TZ': 'UTC', 'OSA_TICKER_READER_NOW': '1795230000'})
        for a, b in zip(et[1:4], utc[1:4]):
            a.pop('throttle')
            b.pop('throttle')
            self.assertEqual(a, b)

    def test_no_fixture_and_no_keys(self):
        miss = [json.loads(x) for x in self.run_port(['{"retries": 0}', '{"op":"profile","symbol":"MSFT"}',
                                                      '{"quit":true}'], FIX / 'http')]
        self.assertIn('no fixture', miss[1]['error'])
        self.assertEqual(miss[1]['type'], 'FetchError')
        os.environ.pop('OSA_TICKER_READER_HTTP_REPLAY', None)
        r = T.TickerReaderPort({'retries': 0}, 'paid')       # no keys, no replay: Unavailable, never a request
        a, b = r.handle({'op': 'info', 'symbol': 'AAPL'}), r.handle({'op': 'news', 'symbol': 'AAPL'})
        self.assertEqual((a['type'], b['type']), ('Unavailable', 'Unavailable'))
        self.assertIn('FINVIZ_AUTH_TOKEN', a['error'])
        self.assertIn('Alpaca keys', b['error'])
        self.assertEqual(r.handle({'op': 'balance', 'symbol': 'AAPL'})['type'], 'Unavailable')    # no EDGAR contact
        self.assertEqual(r.throttle.requests, 0)


# ------------------------------------------------------------------------------------- synthetic replay bodies
class Synth:
    """Replay files for SYNX (and BRK.B's CIK), named as both readers name them: fnv(URL with auth=X)."""

    def __init__(self, folder: Path):
        self.dir = folder
        folder.mkdir(parents=True, exist_ok=True)

    def put(self, url: str, body) -> None:
        text = body if isinstance(body, str) else json.dumps(body)
        (self.dir / f"{T.fnv(T.fixture_key_url(url))}.body").write_text(text)

    def build(self):
        q = T.query
        bars = 'https://data.alpaca.markets/v2/stocks/bars?'
        base = [('symbols', 'SYNX'), ('timeframe', '5Min'), ('start', '2026-11-16T09:00:00Z'), ('limit', '10000'),
                ('feed', 'sip'), ('adjustment', 'all'), ('sort', 'asc')]
        self.put(bars + q(base), {'bars': {'SYNX': [
            {'t': '2026-11-19T13:00:00Z', 'o': 1, 'h': 1, 'l': 1, 'c': 1, 'v': 10},             # 08:00 pre-market
            {'t': '2026-11-19T14:30:00Z', 'o': 10.5, 'h': 11, 'l': 10, 'c': 10.75, 'v': 1234.7},
            {'t': '2026-11-19T14:35:00Z', 'o': 9, 'h': 9, 'l': 9, 'c': 9, 'v': 1}]}, 'next_page_token': 'P2'})
        self.put(bars + q(base + [('page_token', 'P2')]), {'bars': {'SYNX': [
            {'t': '2026-11-19T14:35:00Z', 'o': 10.75, 'h': 12, 'l': 10.5, 'c': 11.5, 'v': 2000},   # the last kept
            {'t': '2026-11-19T20:55:00Z', 'o': 11, 'h': 11, 'l': 11, 'c': 11, 'v': 5},
            {'t': '2026-11-19T21:00:00Z', 'o': 12, 'h': 12, 'l': 12, 'c': 12, 'v': 5},           # 16:00: after hours
            {'t': 'garbage', 'o': 1}]}, 'next_page_token': None})
        news = 'https://data.alpaca.markets/v1beta1/news?'
        nq = [('symbols', 'SYNX'), ('start', '2026-10-21T15:00:00Z'), ('limit', '50'), ('sort', 'desc'),
              ('include_content', 'false')]
        heads = ["Morgan Stanley Upgrades Synx to Overweight From Equal-Weight Rating, Raises Price Target to $1,250.50",
                 "Goldman Sachs Maintains Buy Rating on Synx, Lowers Price Target to $90 From $100",
                 "Jefferies Initiates Coverage On Synx with a Hold Rating, Announces Price Target of $70",
                 "Synx Initiates Replacement Program",
                 "Synx Raises FY26 Guidance",
                 "Barclays Cuts Synx Price Target to $55",
                 "Wedbush Reiterates Outperform on Synx",
                 "Citi Downgrades Synx to Sell",
                 "Loop Capital Maintains Synx at $80 Price Target",
                 "B of A Securities Resumes Coverage On Synx with Neutral",
                 "Truist Boosts Synx Price Target to $2,000",
                 "Mizuho Adjusts Price Target on Synx to $65 From $60"]
        items = [{'id': 1000 + i, 'headline': h, 'created_at': f"2026-11-{19 - i // 2:02d}T1{i % 10}:0{i % 6}:00Z",
                  'summary': f"s{i}", 'source': 'benzinga', 'url': f"https://example.invalid/{i}"}
                 for i, h in enumerate(heads)]
        del items[3]['id']
        self.put(news + q(nq), {'news': items[:7], 'next_page_token': 'N2'})
        self.put(news + q(nq + [('page_token', 'N2')]), {'news': items[7:], 'next_page_token': None})
        cols = ','.join(str(i) for i in range(161))
        fv = 'https://elite.finviz.com/export?' + q([('v', '152'), ('t', 'SYNX'), ('c', cols), ('auth', '')])
        head = ['No.', 'Ticker', 'Company', 'Sector', 'Industry', 'Country', 'Exchange', 'Market Cap', 'P/E',
                'Forward P/E', 'PEG', 'P/S', 'P/B', 'EPS (ttm)', 'Price', 'Prev Close', 'Book/sh', 'EV/EBITDA',
                'Enterprise Value', 'Shares Outstanding', 'Shares Float', 'Short Interest', 'Short Float',
                'Short Ratio', 'Average Volume', 'Earnings Date', 'Dividend Ex Date', '52-Week Range', 'Employees',
                'Total Debt/Equity', 'Cash/sh', 'Dividend TTM', 'Sales', 'Income', 'P/Free Cash Flow',
                'Return on Equity', 'Insider Ownership', 'Analyst Recom', 'Target Price', 'Beta']
        row = ['1', 'SYNX', 'Synx, "The" Inc.', 'Technology', 'Software - Application', 'USA', 'NYSE', '1,234.5',
               '25.5', '-', '1.2', '3.4', '-0.5', '2.10', '50.25', '49.80', '-3.0', '-5.2', '1500', '24.6', '20.1',
               '1.234', '12.50%', '2.3', '1,500', '12/3/2026 4:30:00 PM', '-', '10.50 - 99.25', '1,234', '0.45',
               '3.10', '0.24', '400.5', '-12.3', '-', '8.5%', '2.0%', '2.10', '75', '1.35']
        csv = ','.join('"' + h + '"' for h in head) + '\r\n'
        csv += ','.join('"' + c.replace('"', '""') + '"' for c in row) + '\r\n'
        self.put(fv, csv + ','.join(['2', 'SYNZ'] + [''] * (len(head) - 2)) + '\n\n')
        # the export asked for SYNY answers another ticker's row only: SYNY is not in it
        self.put('https://elite.finviz.com/export?' + q([('v', '152'), ('t', 'SYNY'), ('c', cols), ('auth', '')]), csv)
        self.put('https://data.alpaca.markets/v1/corporate-actions?' + q(
            [('symbols', 'SYNX'), ('types', 'forward_split,reverse_split'), ('start', '1990-01-01'), ('end', '2027-02-18'),
             ('limit', '1000')]),
            {'corporate_actions': {'reverse_splits': [{'ex_date': '2025-06-02', 'new_rate': 1, 'old_rate': 10},
                                                      {'ex_date': '2024-01-02', 'new_rate': 1, 'old_rate': 0}],
                                   'forward_splits': [{'ex_date': '2027-01-15', 'new_rate': 2, 'old_rate': 1},
                                                      {'ex_date': '2019-03-01', 'new_rate': '3', 'old_rate': '2'}]}})
        self.put('https://api.alpaca.markets/v2/options/contracts?' + q(
            [('underlying_symbols', 'SYNX'), ('status', 'active'), ('expiration_date_gte', '2026-11-20'),
             ('expiration_date_lte', '2027-03-20'), ('limit', '10000')]),
            {'option_contracts': [
                {'symbol': 'SYNX261127C00055000', 'type': 'call', 'strike_price': '55', 'expiration_date': '2026-11-27'},
                {'symbol': 'SYNX261127C00050000', 'type': 'call', 'strike_price': '50', 'expiration_date': '2026-11-27',
                 'open_interest': '120'},
                {'symbol': 'SYNX261127P00050000', 'type': 'put', 'strike_price': '50', 'expiration_date': '2026-11-27',
                 'open_interest': '7.9'},
                {'symbol': 'SYNX261127C00045000', 'type': 'call', 'strike_price': '45.5', 'expiration_date': '2026-11-27',
                 'open_interest': 3},
                {'symbol': 'SYNX261218C00050000', 'type': 'call', 'strike_price': '50', 'expiration_date': '2026-12-18'}],
             'next_page_token': None})
        self.put('https://data.alpaca.markets/v1beta1/options/snapshots/SYNX?' + q(
            [('feed', 'opra'), ('expiration_date', '2026-11-27'), ('limit', '1000')]), {'snapshots': {
                'SYNX261127C00050000': {'latestQuote': {'bp': 2.1, 'ap': 2.3},
                                        'latestTrade': {'p': 2.2, 't': '2026-11-19T20:59:58.123456Z'},
                                        'dailyBar': {'t': '2026-11-19T05:00:00Z', 'c': 2.2, 'v': 345},
                                        'prevDailyBar': {'c': 2.0}, 'impliedVolatility': 0.45},
                'SYNX261127C00045000': {'latestTrade': {'p': 6.0, 't': '2026-11-18T15:00:00Z'},
                                        'dailyBar': {'t': '2026-11-18T05:00:00Z', 'c': 6.0, 'v': 9}},
                'SYNX261127C00055000': {'latestQuote': {'bp': 0.1}}}})
        self.put('https://data.alpaca.markets/v2/stocks/SYNX/trades/latest?feed=sip', {'trade': {'p': 51.2}})
        self.put('https://www.sec.gov/files/company_tickers.json', {
            '1': {'cik_str': 7654321, 'ticker': 'SYNX', 'title': 'second'},
            '0': {'cik_str': 1234567, 'ticker': 'synx', 'title': 'first'},
            '10': {'cik_str': '42', 'ticker': 'BRK-B', 'title': 'B'}})

        def fact(end, val, form='10-Q', filed='2026-01-01', start=None):
            r = {'end': end, 'val': val, 'form': form, 'filed': filed}
            if start:
                r['start'] = start
            return r
        usd = lambda *rows: {'units': {'USD': list(rows)}}       # noqa: E731
        facts = {'facts': {'us-gaap': {
            'Assets': usd(fact('2026-09-30', 900, filed='2026-10-20'), fact('2026-09-30', 950, filed='2026-11-01'),
                          fact('2026-06-30', 800), fact('2025-12-31', 700, '10-K'), fact('2025-09-30', 600),
                          fact('2025-06-30', 500), fact('2025-03-31', 400), fact('2024-12-31', 300, '8-K')),
            'AssetsCurrent': usd(fact('2026-09-30', 300), fact('2026-06-30', 250)),
            'LiabilitiesCurrent': usd(fact('2026-09-30', 120)),
            'LiabilitiesAndStockholdersEquity': usd(fact('2026-09-30', 950), fact('2026-06-30', 800)),
            'StockholdersEquity': usd(fact('2026-09-30', 450), fact('2026-06-30', 420)),
            'RetainedEarningsAccumulatedDeficit': {'units': {'EUR': [fact('2026-09-30', -50)],
                                                             'AUD': [fact('2026-09-30', -60)]}},
            'Revenues': usd(fact('2025-12-31', 1000, '10-K', start='2025-01-01'),
                            fact('2024-12-31', 900, '10-K', start='2024-01-01'),
                            fact('2026-09-30', 300, '10-Q', start='2026-07-01')),
            'OperatingIncomeLoss': usd(fact('2025-12-31', 100, '10-K', start='2025-01-01'),
                                       fact('2023-12-31', 70, '10-K', start='2023-01-01')),
            'IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest':
                usd(fact('2025-12-31', 90, '10-K', start='2025-01-01')),
            'NetIncomeLoss': usd(fact('2025-12-31', 60, '10-K', start='2025-01-01')),
            'NetCashProvidedByUsedInOperatingActivities': usd(
                fact('2025-12-31', 200, '10-K', start='2025-01-01'), fact('2026-09-30', 170, start='2026-01-01'),
                fact('2025-09-30', 150, start='2025-01-01')),
            'PaymentsToAcquirePropertyPlantAndEquipment': usd(
                fact('2025-12-31', 40, '10-K', start='2025-01-01'), fact('2026-09-30', 33, start='2026-01-01'),
                fact('2025-09-30', 30, start='2025-01-01')),
            'LongTermDebtNoncurrent': usd(fact('2026-09-30', 210)),
            'LongTermDebtCurrent': usd(fact('2026-09-30', 15)),
            'ShortTermBorrowings': usd(fact('2026-09-30', 5)),
            'LongTermDebt': usd(fact('2026-06-30', 999))}}}
        self.put('https://data.sec.gov/api/xbrl/companyfacts/CIK0001234567.json', facts)
        self.put('https://data.sec.gov/api/xbrl/companyfacts/CIK0000000042.json', {'facts': {}})
        return self


SYNTH_REQUESTS = [
    {'retries': 0, 'wait': 0.1, 'request_delay': 0.0},
    {'op': 'history', 'symbol': 'SYNX', 'period': '5d', 'interval': '5m'},
    {'op': 'history', 'symbol': 'SYNX', 'period': '5d', 'interval': '1wk'},
    {'op': 'options', 'symbol': 'SYNX'},
    {'op': 'chain', 'symbol': 'SYNX', 'expiration': '2026-11-27'},
    {'op': 'news', 'symbol': 'SYNX'},
    {'op': 'upgrades', 'symbol': 'SYNX'},
    {'op': 'calendar', 'symbol': 'SYNX'},
    {'op': 'info', 'symbol': 'SYNX'},
    {'op': 'splits', 'symbol': 'SYNX'},
    {'op': 'profile', 'symbol': 'SYNX'},
    {'op': 'balance', 'symbol': 'SYNX'},
    {'op': 'income', 'symbol': 'SYNX'},
    {'op': 'balance', 'symbol': 'BRK.B'},
    {'op': 'info', 'symbol': 'SYNY'},
    {'op': 'news', 'symbol': 'BRK/A'},
    'not json',
    '[1, 2]',
    {'op': 7, 'symbol': 'SYNX'},
    {'quit': True},
]


class SyntheticTests(Scratch):
    def setUp(self):
        super().setUp()
        self.synth = Synth(self.tmp / 'replay').build()

    def answers(self):
        return [json.loads(x) for x in self.run_port(SYNTH_REQUESTS, self.synth.dir)]

    def test_values(self):
        A = self.answers()
        self.assertEqual(len(A), len(SYNTH_REQUESTS) - 1)
        b = A[1]['bars']
        self.assertEqual(b['tz'], 'America/New_York')
        self.assertEqual(b['index'], ['2026-11-19 09:30:00', '2026-11-19 09:35:00', '2026-11-19 15:55:00'])
        self.assertEqual(b['c'], [10.75, 11.5, 11.0])
        self.assertEqual(b['v'], [1234, 2000, 5])
        self.assertEqual(A[2]['type'], 'DataError')
        self.assertIn('not on Alpaca', A[2]['error'])
        self.assertEqual(A[3]['expirations'], ['2026-11-27', '2026-12-18'])
        calls, puts = A[4]['calls']['rows'], A[4]['puts']['rows']
        self.assertEqual([r[0] for r in calls], ['SYNX261127C00045000', 'SYNX261127C00050000', 'SYNX261127C00055000'])
        c50 = calls[1]
        self.assertEqual(c50[1:], ['2026-11-19 20:59:58+00:00', 50.0, 2.2, 2.1, 2.3, c50[6], c50[7], 345.0, 120, 0.45,
                                   True, 'REGULAR', 'USD'])
        self.assertAlmostEqual(c50[6], 0.2)
        self.assertAlmostEqual(c50[7], 10.0)
        self.assertEqual(calls[0][8], None)                     # an older day's bar: no volume
        self.assertEqual(calls[0][11], True)
        self.assertEqual(calls[2][1:6], [None, 55.0, 0.0, 0.1, None])
        self.assertEqual(puts, [['SYNX261127P00050000', None, 50.0, 0.0, None, None, 0.0, 0.0, None, 7, None, False,
                                 'REGULAR', 'USD']])
        news = A[5]['news']
        self.assertEqual(len(news), 10)
        self.assertIsNone(news[3]['id'])
        self.assertEqual(news[0]['id'], '1000')
        up = {r[1]: r for r in A[6]['upgrades']['rows']}
        self.assertNotIn('Synx', up)
        self.assertEqual(up['Morgan Stanley'][2:], ['Overweight', 'Equal-Weight', 'up', 'Raises', 1250.5, None])
        self.assertEqual(up['Goldman Sachs'][2:], ['Buy', 'Buy', 'main', 'Lowers', 90.0, 100.0])
        self.assertEqual(up['Jefferies'][2:6], ['Hold', '', 'init', 'Announces'])
        self.assertEqual(up['Barclays'][2:], ['', '', 'main', 'Lowers', 55.0, None])
        self.assertEqual(up['Wedbush'][2:5], ['Outperform', 'Outperform', 'reit'])
        self.assertEqual(up['Citi'][2:5], ['Sell', '', 'down'])
        self.assertEqual(up['Truist'][5:7], ['Raises', 2000.0])
        self.assertEqual(up['Mizuho'][5:], ['Adjusts', 65.0, 60.0])
        self.assertEqual(A[7]['calendar'], {'Earnings Date': ['2026-12-03']})
        info = A[8]['info']
        self.assertEqual(info['sharesShort'], {'v': 1234000, 't': 'int'})
        self.assertEqual(info['averageVolume'], {'v': 1500000, 't': 'int'})
        self.assertEqual(info['shortPercentOfFloat'], {'v': 0.125, 't': 'float'})
        self.assertEqual(A[9]['splits'], [['2019-03-01', 1.5], ['2025-06-02', 0.1]])
        p = A[10]['info']
        self.assertEqual(p['longName'], 'Synx, "The" Inc.')
        self.assertEqual((p['exchange'], p['country'], p['lastSplitFactor']), ('NYQ', 'United States', '1:10'))
        self.assertNotIn('forwardPE', p)
        self.assertEqual(p['fiftyTwoWeekLow'], 10.5)
        self.assertEqual(p['fullTimeEmployees'], 1234)
        self.assertEqual(p['operatingCashflow'], 220.0)            # 200 + 170 - 150 (TTM)
        self.assertEqual(p['freeCashflow'], 220.0 - 43.0)          # capex 40 + 33 - 30, the same period
        self.assertEqual(p['totalDebt'], 210.0 + 15 + 5)           # EDGAR (book value < 0): the newest period's debt
        self.assertEqual(p['ebitda'], 1500e6 / -5.2)               # Finviz Enterprise Value / EV/EBITDA
        bal = A[11]['statement']
        self.assertEqual(bal['index'], ['Total Assets', 'Current Assets', 'Current Liabilities',
                                        'Total Liabilities Net Minority Interest', 'Stockholders Equity',
                                        'Retained Earnings', 'Working Capital'])
        self.assertEqual(bal['rows'][5][0], -60.0)          # no USD: the statement takes the first unit (AUD < EUR)
        self.assertEqual(bal['rows'][0], [950.0, 800.0, 700.0, 600.0, 500.0])
        self.assertEqual(bal['rows'][3][:2], [500.0, 380.0])       # liabilities and equity less equity
        self.assertEqual(bal['rows'][6][:2], [180.0, None])
        inc = A[12]['statement']
        self.assertEqual(inc['index'], ['Total Revenue', 'Operating Income', 'Pretax Income', 'Net Income', 'EBIT'])
        self.assertEqual(inc['rows'][0], [1000.0, 900.0, None])
        self.assertEqual(inc['rows'][-1], [100.0, None, 70.0])     # no interest expense: operating income
        self.assertIsNone(A[13]['statement'])                     # BRK.B -> BRK-B, no facts
        self.assertEqual(A[14]['type'], 'DataError')               # the export has no SYNY row
        self.assertEqual(A[15]['type'], 'Unavailable')
        self.assertEqual([A[16]['type'], A[17]['type'], A[18]['type']], ['JSONDecodeError'] * 3)

    @unittest.skipUnless(prod_bin.built('osa_ticker_reader'), "osa_prod's osa_ticker_reader not built")
    def test_parity_with_the_binary(self):
        cpp = self.run_cpp(SYNTH_REQUESTS, self.synth.dir)
        py = self.run_port(SYNTH_REQUESTS, self.synth.dir)
        self.assertEqual(len(cpp), len(py))
        for i, (a, b) in enumerate(zip(cpp, py)):
            x, y = json.loads(a), json.loads(b)
            if i >= 16:                     # a request that is no JSON object: the parser's own message differs
                x.pop('error', None)
                y.pop('error', None)
            self.assertEqual(strict_diff(x, y), [], f"line {i + 1}: {SYNTH_REQUESTS[i]}")
            if i < 16:
                self.assertEqual(a, b, f"line {i + 1} text")


@unittest.skipUnless((FIX / 'http').is_dir() and prod_bin.built('osa_ticker_reader'),
                     "osa_prod's ticker reader fixtures or its built osa_ticker_reader not found")
class RecordedParityTests(Scratch):
    """osa_prod's recorded request files through the binary and through the port: the same lines."""

    def same(self, name, feed='paid', env=None):
        reqs = requests_of(name)
        cpp, py = self.run_cpp(reqs, FIX / 'http', feed, env), self.run_port(reqs, FIX / 'http', feed, env)
        self.assertEqual(len(cpp), len(py))
        self.assertEqual(len(cpp), len(reqs) - 1)
        for i, (a, b) in enumerate(zip(cpp, py)):
            self.assertEqual(strict_diff(json.loads(a), json.loads(b)), [], f"{name} line {i + 1}")
            self.assertEqual(a, b, f"{name} line {i + 1} text")
        return len(cpp)

    def test_paid_free_tagx_and_utc(self):
        n = self.same('requests_paid.jsonl') + self.same('requests_free.jsonl', 'free') + \
            self.same('requests_tagx.jsonl') + \
            self.same('requests_paid.jsonl', env={'TZ': 'UTC', 'OSA_TICKER_READER_NOW': '1795230000'})
        self.assertEqual(n, 38)

    def test_a_request_without_a_fixture(self):
        reqs = ['{"retries": 0}', '{"op":"profile","symbol":"MSFT"}', '{"op":"chain","symbol":"AAPL",'
                '"expiration":"2026-12-04"}', '{"quit":true}']
        self.assertEqual(self.run_cpp(reqs, FIX / 'http'), self.run_port(reqs, FIX / 'http'))


# ------------------------------------------------------------------------------------- the wiring
class WiringTests(Scratch):
    def reader(self, **kw):
        py = mock.MagicMock(name='python')
        py.name = 'python'
        py.backup_off = py.given_up = False
        py.exchange.return_value = {'statement': {'index': ['Total Assets'], 'rows': [[1.0]]}}
        return TR.TickerReader(0, 0.1, 0.0, python_reader=py, **kw), py

    def test_off_by_default_no_paid_reader(self):
        self.assertFalse(T.enabled())
        r, _ = self.reader()
        self.assertIsNone(r.cpp)
        os.environ['OSA_TICKER_READER'] = '/some/osa_prod/cpp/bin/osa_ticker_reader'     # a path: no port
        self.assertFalse(T.enabled())
        self.assertIsNone(self.reader()[0].cpp)
        self.assertEqual(TR.reader_path(), '/some/osa_prod/cpp/bin/osa_ticker_reader')

    def test_on_paid_the_port_first(self):
        os.environ['OSA_TICKER_READER'] = 'on'
        os.environ['OSA_TICKER_READER_HTTP_REPLAY'] = str(Synth(self.tmp / 'replay').build().dir)
        r, py = self.reader()
        self.assertIsInstance(r.cpp, TR.PortReader)
        self.assertNotEqual(TR.reader_path(), 'on')
        self.assertIs(r.primary(), r.cpp)
        self.assertIs(r.backup('news'), py)
        a = r.ask({'op': 'splits', 'symbol': 'SYNX'})
        self.assertEqual(a['splits'], [['2019-03-01', 1.5], ['2025-06-02', 0.1]])
        self.assertEqual(r.cpp.reader.feed_mode, 'paid')
        py.exchange.assert_not_called()
        r.ask({'op': 'balance', 'symbol': 'BRK.B'})               # empty (no statement): the backup is asked
        py.exchange.assert_called_once()

    def test_on_free_yfinance_first_the_port_backs_up_statements(self):
        os.environ.update(OSA_TICKER_READER='on', OSA_DATA_FEEDS='free')
        os.environ['OSA_TICKER_READER_HTTP_REPLAY'] = str(Synth(self.tmp / 'replay').build().dir)
        r, py = self.reader()
        self.assertIs(r.primary(), py)
        self.assertIs(r.backup('income'), r.cpp)
        self.assertIsNone(r.backup('info'))
        py.exchange.return_value = {'error': 'no statement', 'type': 'DataError'}
        a = r.ask({'op': 'income', 'symbol': 'SYNX'})
        self.assertEqual(a['statement']['rows'][0], [1000.0, 900.0, None])
        self.assertEqual(r.cpp.reader.feed_mode, 'free')

    def test_provider_history_through_the_port(self):
        os.environ['OSA_TICKER_READER'] = 'on'
        os.environ['OSA_TICKER_READER_HTTP_REPLAY'] = str(Synth(self.tmp / 'replay').build().dir)
        p = TR.TickerReaderProvider(0, 0.1, 0.0, yahoo=mock.MagicMock())
        df = p.history('SYNX', '5d', '5m')
        self.assertEqual(list(df['Close']), [10.75, 11.5, 11.0])
        self.assertEqual(str(df['Volume'].dtype), 'int64')
        self.assertEqual(str(df.index.tz), 'America/New_York')
        self.assertEqual(p.ticker('SYNX').info['sharesShort'], 1234000)


if __name__ == '__main__':
    unittest.main()
