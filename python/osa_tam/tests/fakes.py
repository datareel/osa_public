# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""Deterministic offline market data for the tests (no network)."""

from __future__ import annotations

from collections import namedtuple

import numpy as np
import pandas as pd

from osa_tam.marketdata import DataError

Chain = namedtuple('Chain', 'calls puts')
END = pd.Timestamp.now().normalize() - pd.offsets.BDay(1)


def fake_history(symbol: str, interval: str = '1d') -> pd.DataFrame:
    rng = np.random.default_rng(sum(map(ord, symbol)))
    if interval == '1d':
        idx = pd.bdate_range(end=END, periods=1250)
        scale = 1.0
    else:
        days = pd.bdate_range(end=END, periods=40)
        idx = pd.DatetimeIndex([t for d in days for t in pd.date_range(f'{d.date()} 09:30', f'{d.date()} 15:55',
                                                                          freq='5min')]).tz_localize('America/New_York')
        scale = 0.15
    n = len(idx)
    drift = np.zeros(n)
    i = 0
    while i < n:   # random regimes of random length: up, flat, down
        length = rng.integers(40, 160)
        drift[i:i + length] = rng.choice([0.35, 0.0, -0.35])
        i += length
    if symbol in ('SQZ', 'BULL'):
        drift[-60:] = 0.6   # finish in a strong uptrend
    if symbol == 'BEAR':
        drift[-60:] = -0.6
    close = 100 + np.cumsum((drift + rng.normal(0, 1, n)) * scale)
    close = close - min(0, close.min()) + 20
    open_ = close + rng.normal(0, .5 * scale, n)
    high = np.maximum(close, open_) + rng.uniform(.2, 1.5, n) * scale
    low = np.minimum(close, open_) - rng.uniform(.2, 1.5, n) * scale
    volume = rng.integers(100_000, 5_000_000, n).astype(float)
    if symbol == 'SQZ':
        volume[-1] = volume[-21:-1].mean() * 3   # volume surge
    return pd.DataFrame({'Open': open_, 'High': high, 'Low': low, 'Close': close, 'Volume': volume}, index=idx)


class FakeTicker:
    def __init__(self, symbol: str, price: float):
        self.symbol, self.price = symbol, price
        self.rng = np.random.default_rng(len(symbol) + 7)
        today = pd.Timestamp.now().normalize()
        self._options = () if symbol == 'NOOPT' else tuple(
            (today + pd.Timedelta(days=d)).strftime('%Y-%m-%d') for d in (3, 10, 17, 31, 59, 90))
        self.put_mult = {'SQZ': 0.3, 'BULL': 0.5, 'BEAR': 2.2, 'CONFLICT': 2.0}.get(symbol, 0.85)

    @property
    def options(self):
        return self._options

    def option_chain(self, expiration):
        strikes = np.round(self.price * np.linspace(0.8, 1.2, 15), 1)

        def table(kind, mult):
            vol = (self.rng.integers(50, 3000, len(strikes)) * mult).astype(int)
            oi = self.rng.integers(100, 8000, len(strikes))
            if kind == 'P' and mult > 1:
                vol[3], oi[3] = 9000, 1200   # one unusual put
            if kind == 'C' and self.symbol == 'SQZ' and expiration <= self._options[1]:
                otm = strikes > self.price
                vol[otm] = vol[otm] * 6
                oi[otm] = (oi[otm] * 0.3).astype(int)
            if kind == 'C' and self.symbol == 'SQZ':
                oi[np.argmin(abs(strikes - self.price * 1.06))] = 60000
            return pd.DataFrame({'contractSymbol': [f'{self.symbol}{expiration}{kind}{s}' for s in strikes],
                                 'lastTradeDate': pd.Timestamp.now(tz='UTC').floor('min'),   # a date column, like Yahoo's
                                 'strike': strikes, 'lastPrice': self.rng.uniform(0.5, 8, len(strikes)),
                                 'volume': vol, 'openInterest': oi,
                                 'impliedVolatility': self.rng.uniform(0.3, 0.5, len(strikes))})
        return Chain(table('C', 1.0), table('P', self.put_mult))

    @property
    def news(self):
        now = pd.Timestamp.now(tz='UTC')
        return [
            {'id': 'a', 'content': {'title': f'{self.symbol} beats Q3 earnings estimates and raises guidance',
                                    'pubDate': (now - pd.Timedelta(days=1)).strftime('%Y-%m-%dT%H:%M:%SZ'),
                                    'provider': {'displayName': 'Reuters'},
                                    'canonicalUrl': {'url': 'https://example.com/a?x=1&y=<2>'}}},
            {'title': f'{self.symbol} announces $2B share buyback <script>alert(1)</script>', 'publisher': 'Bloomberg',
             'link': 'javascript:alert(1)', 'providerPublishTime': int((now - pd.Timedelta(days=3)).timestamp())},
            {'content': {'title': 'Old story', 'pubDate': (now - pd.Timedelta(days=40)).strftime('%Y-%m-%dT%H:%M:%SZ'),
                         'provider': {'displayName': 'X'}}},
        ]

    @property
    def upgrades_downgrades(self):
        now = pd.Timestamp.now()
        return pd.DataFrame({'Firm': ['Morgan Stanley', 'Citi'], 'ToGrade': ['Overweight', 'Neutral'],
                             'FromGrade': ['Equal-Weight', 'Buy'], 'Action': ['up', 'down']},
                            index=pd.Index([now - pd.Timedelta(days=5), now - pd.Timedelta(days=60)], name='GradeDate'))

    @property
    def calendar(self):
        return {'Earnings Date': [(pd.Timestamp.now() + pd.Timedelta(days=16)).date()],
                'Ex-Dividend Date': (pd.Timestamp.now() - pd.Timedelta(days=6)).date()}

    @property
    def info(self):
        if self.symbol == 'NOSI':
            return {}
        squeeze = self.symbol == 'SQZ'
        now = pd.Timestamp.now(tz='UTC')
        return {'sharesShort': 30e6 if squeeze else 4e6, 'sharesShortPriorMonth': 24e6 if squeeze else 4.4e6,
                'shortPercentOfFloat': 0.32 if squeeze else 0.03, 'shortRatio': 6.4 if squeeze else 1.2,
                'floatShares': 94e6 if squeeze else 130e6, 'averageVolume': 4.7e6,
                'dateShortInterest': int((now - pd.Timedelta(days=12)).timestamp())}


class FakeProvider:
    """BAD raises like a failed download, TINY returns too little history."""

    def __init__(self, interval: str = '1d'):
        self.interval = interval
        self.calls: list[str] = []

    def history(self, symbol, period, interval):
        self.calls.append(symbol)
        if symbol == 'BAD':
            raise DataError(f"no price history returned for {symbol}")
        df = fake_history(symbol, interval)
        return df.tail(30) if symbol == 'TINY' else df

    def ticker(self, symbol):
        return FakeTicker(symbol, float(fake_history(symbol, self.interval)['Close'].iloc[-1]))
