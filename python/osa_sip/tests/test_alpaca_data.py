# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Offline tests of the Alpaca-first market data provider (get_market_data/alpaca/provider.py) and the
multi-symbol Alpaca calls under it (osa_news/bars.py): python3 -m unittest tests.test_alpaca_data
"""

import datetime
import io
import json
import os
import sys
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE.parents[1] / 'osa_news'))

from osa_sip import marketdata  # noqa: E402,F401  (puts python/ on the path)
from get_market_data.alpaca import provider as A  # noqa: E402
from osa_news import bars as B  # noqa: E402

ET = 'America/New_York'
NOW = datetime.datetime(2026, 10, 30, 21, 0, tzinfo=datetime.timezone.utc)     # Friday 17:00 ET


def rows(day='2026-10-30', start='08:00', minutes=5, n=10, price=10.0, volume=1000):
    t0 = pd.Timestamp(f"{day} {start}", tz=ET).tz_convert('UTC')
    return [{'t': (t0 + pd.Timedelta(minutes=minutes * i)).strftime('%Y-%m-%dT%H:%M:%SZ'), 'o': price, 'h': price + 1,
             'l': price - 1, 'c': price + 0.5, 'v': volume, 'n': 3, 'vw': price} for i in range(n)]


def yahoo_frame(intraday=True, n=3):
    if intraday:
        idx = pd.DatetimeIndex(pd.date_range('2026-10-30 09:30', periods=n, freq='5min', tz=ET)
                               .astype(f'datetime64[s, {ET}]'), name='Datetime')
    else:
        idx = pd.DatetimeIndex(pd.date_range('2026-10-28', periods=n, freq='D').astype('datetime64[s]'), name='Date')
    return pd.DataFrame({'Open': [1.0] * n, 'High': [2.0] * n, 'Low': [0.5] * n, 'Close': [1.5] * n,
                         'Volume': pd.Series([100] * n, dtype='int64').values}, index=idx)


class FakeBars:
    """The osa_news bars module's Alpaca calls (the real pause logic, fake requests)."""
    BarsError = B.BarsError

    def __init__(self, answer=None, error=None):
        self.answer, self.error, self.calls = answer or {}, error, []
        self.paused = {'until': 0.0, 'why': ''}

    def alpaca_paused(self):
        return self.paused['why'] if self.paused['until'] > 0 else ''

    def pause_alpaca(self, why):
        self.paused.update(until=1.0, why=why)

    def alpaca_bars_many(self, symbols, start, end=None, **kw):
        self.calls.append((list(symbols), start, end, kw))
        if self.error:
            raise self.error
        return {s: self.answer[s] for s in symbols if s in self.answer}

    def alpaca_snapshots(self, symbols, **kw):
        return {}


class FakeYahoo:
    bulk_float_volume = True

    def __init__(self, intraday=True):
        self.intraday, self.calls = intraday, []
        self.throttle = A.Throttle(0)

    def history(self, symbol, period, interval, prepost=False):
        self.calls.append(('history', symbol, period, interval, prepost))
        return yahoo_frame(interval != '1d')

    def history_many(self, symbols, period=None, interval='1d', start=None, chunk=40, prepost=False):
        self.calls.append(('many', tuple(symbols)))
        out = {}
        for s in symbols:
            f = yahoo_frame(interval != '1d')
            f['Volume'] = f['Volume'].astype('float64')         # Yahoo's bulk download: float volume
            out[s] = f
        return out

    def history_day(self, symbol, day, interval='5m'):
        self.calls.append(('day', symbol, str(day)))
        return yahoo_frame()

    def ticker(self, symbol):
        return ('yahoo ticker', symbol)


def provider(fake, yahoo=None):
    return A.AlpacaFirstProvider(yahoo or FakeYahoo(), now=lambda: NOW, bars_module=fake, request_delay=0)


class ShapeTests(unittest.TestCase):
    def test_intraday_shape_and_hours(self):
        r = rows(start='03:50', n=20 * 12 + 4)                  # 03:50 .. after 20:00
        pre = A.to_frame(r, '5m', True)
        self.assertEqual(list(pre.columns), ['Open', 'High', 'Low', 'Close', 'Volume'])
        self.assertEqual(pre.columns.name, 'Price')
        self.assertEqual(str(pre.index.dtype), f'datetime64[s, {ET}]')
        self.assertEqual(pre.index.name, 'Datetime')
        self.assertEqual(dict(pre.dtypes.astype(str)), {'Open': 'float64', 'High': 'float64', 'Low': 'float64',
                                                        'Close': 'float64', 'Volume': 'int64'})
        self.assertEqual((pre.index[0].strftime('%H:%M'), pre.index[-1].strftime('%H:%M')), ('04:00', '19:55'))
        reg = A.to_frame(r, '5m', False)
        self.assertEqual((reg.index[0].strftime('%H:%M'), reg.index[-1].strftime('%H:%M'), len(reg)), ('09:30', '15:55', 78))

    def test_daily_shape(self):
        r = [{'t': '2026-10-29T04:00:00Z', 'o': 1, 'h': 2, 'l': 0.5, 'c': 1.5, 'v': 7},
             {'t': '2026-10-30T04:00:00Z', 'o': 1, 'h': 2, 'l': 0.5, 'c': 1.5, 'v': 8}]
        d = A.to_frame(r, '1d', False)
        y = yahoo_frame(False)
        self.assertEqual((str(d.index.dtype), d.index.name), (str(y.index.dtype), y.index.name))
        self.assertEqual([str(x.date()) for x in d.index], ['2026-10-29', '2026-10-30'])
        self.assertEqual(d['Volume'].dtype.name, 'int64')

    def test_hourly_on_yahoos_grid(self):
        df = A.to_frame(rows(start='04:00', n=16 * 12), '5m', True)
        h = A.session_resample(df, 60)
        self.assertEqual([t.strftime('%H:%M') for t in h.index],
                         ['04:00', '05:00', '06:00', '07:00', '08:00', '09:00', '09:30', '10:30', '11:30', '12:30',
                          '13:30', '14:30', '15:30', '16:00', '17:00', '18:00', '19:00'])
        self.assertEqual(int(h.loc[h.index[5], 'Volume']), 6 * 1000)        # 9:00-9:30: six 5 minute bars
        self.assertEqual(int(h['Volume'].sum()), int(df['Volume'].sum()))

    def test_periods(self):
        p = A.period_start('5d', NOW)
        self.assertEqual((p.date(), p.hour), (datetime.date(2026, 10, 26), 4))   # Mon-Fri
        self.assertEqual(A.period_start('1d', datetime.datetime(2026, 11, 1, 18, tzinfo=datetime.timezone.utc)).date(),
                         datetime.date(2026, 10, 30))                                  # Sunday: Friday
        self.assertEqual(A.period_start('6mo', NOW).date(), datetime.date(2026, 4, 29))
        self.assertIsNone(A.period_start('max', NOW))

    def test_symbols(self):
        self.assertEqual(A.alpaca_symbol('BRK-B'), 'BRK.B')
        for s in ('^GSPC', 'ES=F', 'EURUSD=X', 'SHOP.TO'):
            self.assertIsNone(A.alpaca_symbol(s), s)


class FallbackTests(unittest.TestCase):
    def test_alpaca_first(self):
        fake = FakeBars({'NUWE': rows()})
        p = provider(fake)
        df = p.history('NUWE', '5d', '5m', prepost=True)
        self.assertEqual((df.attrs['source'], len(df)), ('alpaca_sip', 10))
        sym, start, end, kw = fake.calls[0]
        self.assertEqual((sym, kw['timeframe'], kw['adjustment'], kw['feed']), (['NUWE'], '5Min', 'all', 'sip'))
        self.assertEqual(p.fetches(), {'alpaca_sip': 1})
        self.assertEqual(p.ticker('NUWE'), ('yahoo ticker', 'NUWE'))           # fundamentals stay with Yahoo

    def test_refusal_pauses_and_yahoo_answers(self):
        fake = FakeBars(error=B.BarsError('HTTP 403: subscription does not permit'))
        p = provider(fake)
        df = p.history('NUWE', '5d', '5m', prepost=True)
        self.assertEqual(df.attrs['source'], 'yahoo')
        self.assertIn('HTTP 403', df.attrs['fallback'])
        self.assertIn('HTTP 403', fake.alpaca_paused())
        p.history('AAPL', '5d', '5m', prepost=True)                              # paused: Alpaca not asked again
        self.assertEqual(len(fake.calls), 1)
        self.assertEqual(sum(p.fetches().values()), 2)

    def test_timeout_and_other_errors(self):
        for error in (TimeoutError('timed out'), ValueError('bad json')):
            fake = FakeBars(error=error)
            df = provider(fake).history('NUWE', '1y', '1d')
            self.assertEqual(df.attrs['source'], 'yahoo')
            self.assertTrue(fake.alpaca_paused())

    def test_empty_answer(self):
        df = provider(FakeBars({})).history('NUWE', '5d', '5m')
        self.assertEqual((df.attrs['source'], df.attrs['fallback']), ('yahoo', 'alpaca: no bars'))

    def test_not_alpaca(self):
        fake = FakeBars({})
        p = provider(fake)
        self.assertEqual(p.history('^GSPC', '1y', '1d').attrs['source'], 'yahoo')
        self.assertEqual(p.history('AAPL', 'max', '1d').attrs['fallback'], 'period max not on Alpaca')
        self.assertEqual(p.history('AAPL', '5d', '2m').attrs['fallback'], 'interval 2m not on Alpaca')
        self.assertEqual(fake.calls, [])

    def test_many_batches_and_fills_from_yahoo(self):
        fake = FakeBars({'AAA': rows(), 'BRK.B': rows()})
        y = FakeYahoo()
        got = provider(fake, y).history_many(['AAA', 'BRK-B', 'CCC', '^VIX'], period='5d', interval='5m', prepost=True)
        self.assertEqual(len(fake.calls), 1)                                     # one request for all of them
        self.assertEqual(sorted(fake.calls[0][0]), ['AAA', 'BRK.B', 'CCC'])     # ^VIX never asked
        self.assertEqual({s: f.attrs['source'] for s, f in got.items()},
                         {'AAA': 'alpaca_sip', 'BRK-B': 'alpaca_sip', 'CCC': 'yahoo', '^VIX': 'yahoo'})
        self.assertEqual(y.calls, [('many', ('CCC', '^VIX'))])
        for f in got.values():
            self.assertEqual(f['Volume'].dtype.name, 'int64')                   # the same as a single download

    def test_history_day(self):
        fake = FakeBars({'NUWE': rows(start='03:00', n=40)})
        df = provider(fake).history_day('NUWE', '2026-10-30')
        _, start, end, _ = fake.calls[0]
        self.assertEqual((start.isoformat(), end.isoformat()), ('2026-10-30T00:00:00-04:00', '2026-10-31T00:00:00-04:00'))
        self.assertEqual((df.attrs['source'], df.index[0].strftime('%H:%M')), ('alpaca_sip', '04:00'))

    def test_kill_switch(self):
        with mock.patch.dict(os.environ, {'OSA_MARKET_DATA': 'yahoo'}):
            self.assertNotIsInstance(A.make_provider(request_delay=0), A.AlpacaFirstProvider)
        with mock.patch.dict(os.environ, {'OSA_MARKET_DATA': ''}):
            self.assertIsInstance(A.make_provider(request_delay=0), A.AlpacaFirstProvider)


class AlpacaRequestTests(unittest.TestCase):
    KEY, SECRET = 'AKTESTKEY123', 'secretvalue456'

    def secrets(self):
        s = mock.Mock()
        s.get.side_effect = {'APCA_API_KEY_ID': self.KEY, 'APCA_API_SECRET_KEY': self.SECRET}.get
        return s

    def test_pages_and_keys_in_headers_only(self):
        seen = []
        pages = [{'bars': {'AAA': rows(n=2), 'BBB': rows(n=1)}, 'next_page_token': 'p2'},
                 {'bars': {'AAA': rows(n=1)}, 'next_page_token': None}]

        def opener(req, timeout):
            seen.append(req)
            return io.BytesIO(json.dumps(pages[len(seen) - 1]).encode())
        got = B.alpaca_bars_many(['AAA', 'BBB'], NOW, secrets=self.secrets(), opener=opener, timeframe='5Min',
                                 adjustment='all')
        self.assertEqual((len(got['AAA']), len(got['BBB'])), (3, 1))
        self.assertIn('page_token=p2', seen[1].full_url)
        for r in seen:
            self.assertNotIn(self.KEY, r.full_url)
            self.assertNotIn(self.SECRET, r.full_url)
            self.assertEqual(r.headers.get('Apca-api-key-id'), self.KEY)
        self.assertIn('symbols=AAA%2CBBB', seen[0].full_url)
        self.assertIn('adjustment=all', seen[0].full_url)

    def test_errors_are_redacted(self):
        def opener(req, timeout):
            raise urllib.error.HTTPError(req.full_url, 403, 'no', {}, io.BytesIO(f"bad key {self.KEY}".encode()))
        with self.assertRaises(B.BarsError) as ctx:
            B.alpaca_bars_many(['AAA'], NOW, secrets=self.secrets(), opener=opener)
        self.assertNotIn(self.KEY, str(ctx.exception))
        self.assertIn('<redacted>', str(ctx.exception))

    def test_single_symbol_call_unchanged(self):
        def opener(req, timeout):
            return io.BytesIO(json.dumps({'bars': {'AAA': rows(n=2)}}).encode())
        self.assertEqual(len(B.alpaca_bars('AAA', NOW, secrets=self.secrets(), opener=opener)), 2)


if __name__ == '__main__':
    unittest.main()
