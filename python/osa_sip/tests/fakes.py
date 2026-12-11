# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""Deterministic offline market data for the OSA SIP tests (no network)."""

from __future__ import annotations

import numpy as np
import pandas as pd

from osa_sip.marketdata import DataError

END = pd.Timestamp.now().normalize() - pd.offsets.BDay(1)

# RUN: breaks out on 4x volume with news; DUMP: breaks down hard; QUIET: nothing happening;
# OFFR: runs up, then announces an offering
SURGE = {'RUN': (+1, 4.5), 'DUMP': (-1, 3.5), 'SQZ': (+1, 3.0), 'OFFR': (+1, 4.0)}
# After hours move of the last session (5 minute bars): RUN keeps rising, SQZ fades
AFTER_HOURS = {'RUN': 0.06, 'SQZ': -0.04}


def fake_history(symbol: str) -> pd.DataFrame:
    rng = np.random.default_rng(sum(map(ord, symbol)))
    idx = pd.bdate_range(end=END, periods=300)
    n = len(idx)
    steps = rng.normal(0, 0.6, n)
    side, rvol = SURGE.get(symbol, (0, 1.0))
    if side:
        steps[-25:-1] = 0.05 * -side          # a quiet base, drifting the other way
        steps[-1] = 9.0 * side                # then a big move on the last day
    close = 60 + np.cumsum(steps)
    close = close - min(0, close.min()) + 10
    open_ = np.r_[close[0], close[:-1]] + rng.normal(0, .2, n)
    if side:
        open_[-1] = close[-2] + 3.0 * side    # opening gap
    high = np.maximum(close, open_) + rng.uniform(.1, .8, n)
    low = np.minimum(close, open_) - rng.uniform(.1, .8, n)
    volume = rng.integers(1_000_000, 3_000_000, n).astype(float)
    volume[-1] = volume[-21:-1].mean() * rvol
    if symbol == 'QUIET':
        volume[-1] = volume[-21:-1].mean() * 0.8
    return pd.DataFrame({'Open': open_, 'High': high, 'Low': low, 'Close': close, 'Volume': volume}, index=idx)


def fake_intraday(symbol: str) -> pd.DataFrame:
    """5 minute bars, 4 AM to 8 PM US Eastern, of the last two sessions. The regular session ends at the
    daily close; after hours moves by AFTER_HOURS[symbol]."""
    daily = fake_history(symbol)
    rows = []
    for day in daily.index[-2:]:
        close = float(daily.loc[day, 'Close'])
        for t in pd.date_range(f'{day.date()} 04:00', f'{day.date()} 19:55', freq='5min', tz='America/New_York'):
            minute = t.hour * 60 + t.minute
            price = close
            if minute >= 960 and day == daily.index[-1]:
                price = close * (1 + AFTER_HOURS.get(symbol, 0.0) * (minute - 955) / 240)
            volume = 50_000.0 if 570 <= minute < 960 else 5_000.0
            rows.append((t, price, price * 1.001, price * 0.999, price, volume))
    df = pd.DataFrame(rows, columns=['Datetime', 'Open', 'High', 'Low', 'Close', 'Volume']).set_index('Datetime')
    return df


class FakeTicker:
    def __init__(self, symbol: str):
        self.symbol = symbol

    @property
    def news(self):
        now = pd.Timestamp.now(tz='UTC')
        if self.symbol == 'OFFR':
            return [{'content': {'title': 'OFFR announces $50 million public offering of common stock',
                                 'pubDate': (now - pd.Timedelta(hours=3)).strftime('%Y-%m-%dT%H:%M:%SZ'),
                                 'provider': {'displayName': 'GlobeNewswire'}}}]
        if self.symbol not in ('RUN', 'SQZ'):
            return []
        return [{'content': {'title': f'{self.symbol} wins FDA approval <b>today</b>',
                             'pubDate': (now - pd.Timedelta(hours=5)).strftime('%Y-%m-%dT%H:%M:%SZ'),
                             'provider': {'displayName': 'Reuters'}}}]

    @property
    def upgrades_downgrades(self):
        raise AssertionError('SIP must not download analyst actions')

    @property
    def calendar(self):
        raise AssertionError('SIP must not download the earnings calendar')

    @property
    def info(self):
        squeeze = self.symbol == 'SQZ'
        return {'longName': f'{self.symbol} Corp', 'industry': 'Biotechnology', 'sector': 'Healthcare',
                'floatShares': 15e6 if squeeze else 150e6, 'shortPercentOfFloat': 0.28 if squeeze else 0.04,
                'shortRatio': 5.0 if squeeze else 1.1, 'marketCap': 2e9}


class FakeProvider:
    """BAD raises like a failed download, TINY returns too little history."""

    def __init__(self):
        self.calls: list[str] = []
        self.intraday_calls: list[tuple] = []

    def history(self, symbol, period, interval, prepost=False):
        if interval != '1d':
            self.intraday_calls.append((symbol, interval, prepost))
            if symbol == 'NOINTRA':
                raise DataError('no intraday bars')
            return fake_intraday(symbol)
        self.calls.append(symbol)
        if symbol == 'BAD':
            raise DataError(f"no price history returned for {symbol}")
        df = fake_history(symbol)
        return df.tail(30) if symbol == 'TINY' else df

    def history_day(self, symbol, day, interval='5m'):
        self.intraday_calls.append((symbol, interval, True))
        if symbol in ('BAD', 'NODATA'):
            raise DataError('no intraday bars')
        return fake_intraday(symbol)

    def ticker(self, symbol):
        return FakeTicker(symbol)


def finviz_tables() -> dict[str, pd.DataFrame]:
    """Finviz tables as finvizfinance returns them (mixed number formats, like the saved CSV files)."""
    tickers = ['RUN', 'DUMP', 'SQZ', 'QUIET', 'BAD', 'SPYX', 'PENNY']
    overview = pd.DataFrame({'Ticker': tickers, 'Company': [f'{t} Inc' for t in tickers],
                             'Sector': 'Technology', 'Country': 'USA',
                             'Industry': ['Software'] * 5 + ['Exchange Traded Fund', 'Software'],
                             'Market Cap': 1e9, 'P/E': '-', 'Price': [30, 40, 12, 50, 20, 400, 0.5],
                             'Change %': ['12.5%', '-9.1%', '15%', '0.2%', '1%', '0.1%', '30%'],
                             'Volume': 5e6})
    technical = pd.DataFrame({'Ticker': tickers, 'ATR': [2.4, 2.8, 1.2, 1.0, 0.5, 4.0, 0.1],
                              'RSI': 55, 'Gap': [0.08, -0.06, 0.1, 0.0, 0.0, 0.0, 0.2], 'SMA20': 0.05,
                              'Price': 1, 'Change %': '0%', 'Volume': 1})
    performance = pd.DataFrame({'Ticker': tickers, 'Rel Volume': [4.5, 3.5, 3.0, 0.8, 1.0, 1.0, 9.0],
                                'Avg Volume': [2e6, 2e6, 3e6, 2.5e6, 2e6, 5e7, 5e6]})
    ownership = pd.DataFrame({'Ticker': tickers, 'Float': 1e8, 'Short Float': '5.5%', 'Short Ratio': 1.2})
    return {'overview': overview, 'technical': technical, 'performance': performance, 'ownership': ownership}
