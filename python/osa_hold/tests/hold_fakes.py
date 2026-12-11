# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""Synthetic daily and hourly stock bars for the TAM / FAM plan tests: no network."""

import os
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))

from osa_hold.market_days import is_trading_day  # noqa: E402

NOW = pd.Timestamp('2026-10-23 17:00', tz='America/New_York')     # a Friday, after the close
DAYS = 1300

# drift and volatility per day; `shape` bends the path: 'pullback' ends with a dip to the 21 day EMA in an
# uptrend, 'down' falls, 'hot' runs straight up at the end, 'dip' eases off a steady uptrend
STOCKS = {
    'SPY': dict(base=300, drift=0.0005, vol=0.009, seed=1),
    'AAPL': dict(base=100, drift=0.0007, vol=0.015, seed=2),
    'NVDA': dict(base=50, drift=0.0012, vol=0.022, seed=3, shape='pullback'),
    'MSFT': dict(base=200, drift=0.0009, vol=0.014, seed=4, shape='pullback'),
    'INTC': dict(base=40, drift=-0.0008, vol=0.02, seed=5, shape='down'),
    'SMCI': dict(base=30, drift=0.001, vol=0.035, seed=6, shape='hot'),
    'AMZN': dict(base=120, drift=0.0008, vol=0.018, seed=7, shape='pullback'),
    'NEWCO': dict(base=20, drift=0.0, vol=0.02, seed=8, days=60),
    'KO': dict(base=50, drift=0.0004, vol=0.008, seed=9, shape='pullback'),
    'JNJ': dict(base=100, drift=0.0006, vol=0.011, seed=10, shape='dip'),
    'PG': dict(base=90, drift=0.0005, vol=0.010, seed=11, shape='dip'),
}


def trading_days(end, n):
    days, d = [], (end.tz_convert('America/New_York').date() if hasattr(end, 'tz_convert') else end)
    while len(days) < n:
        if is_trading_day(d):
            days.append(d)
        d -= pd.Timedelta(days=1).to_pytimedelta()
    return pd.DatetimeIndex(sorted(days))


def daily_series(symbol, end=NOW):
    kw = STOCKS.get(symbol, dict(base=50.0, drift=0.0, vol=0.015, seed=sum(map(ord, symbol))))
    rng = np.random.default_rng(kw['seed'])
    n = kw.get('days', DAYS)
    rets = rng.normal(kw['drift'], kw['vol'], n)
    shape = kw.get('shape')
    if shape == 'pullback':
        rets[-60:-8] = abs(rets[-60:-8]) * 0.5 + 0.002       # a strong run ...
        rets[-8:] = -0.003                                    # ... then a short dip toward the EMA
    elif shape == 'down':
        rets[-200:] = -abs(rets[-200:]) * 0.5 - 0.001
    elif shape == 'dip':                                      # a steady uptrend with a 6-7% dip
        rets[-30:] = -0.0022
    elif shape == 'hot':
        rets[-15:] = 0.04
    close = kw['base'] * np.exp(np.cumsum(rets))
    open_ = np.r_[kw['base'], close[:-1]]
    wick = np.abs(rng.normal(0, kw['vol'] / 2, n)) * close
    idx = trading_days(end, n)                     # the last bar is today's (forming before 16:00)
    vol = rng.uniform(2e6, 4e6, n)
    if shape == 'pullback':
        vol[-25:] *= 1.6
    return pd.DataFrame({'Open': open_, 'High': np.maximum(open_, close) + wick,
                         'Low': np.minimum(open_, close) - wick, 'Close': close, 'Volume': vol}, index=idx)


def hourly_path(start, prices):
    """Regular session hourly bars from `start` (Eastern) through `prices` (each bar opens at the last close)."""
    start = pd.Timestamp(start)
    times = []
    day = start.normalize()
    while len(times) < len(prices):
        if is_trading_day(day.date()):
            for h in range(7):
                t = (day + pd.Timedelta(hours=9, minutes=30) + pd.Timedelta(hours=h))
                if t >= start.floor('h') and len(times) < len(prices):
                    times.append(t)
        day += pd.Timedelta(days=1)
    idx = pd.DatetimeIndex(times)
    prices = np.asarray(prices, float)
    opens = np.r_[prices[0], prices[:-1]]
    return pd.DataFrame({'Open': opens, 'High': np.maximum(opens, prices) * 1.001,
                         'Low': np.minimum(opens, prices) * 0.999, 'Close': prices, 'Volume': 1e5}, index=idx)


GOOD = dict(exchange='NMS', sector='Technology', industry='Software', country='US', quoteType='EQUITY',
            trailingEps=6.0, forwardEps=7.0, trailingPE=16.7, forwardPE=14.3, trailingPegRatio=0.9, priceToBook=2.5,
            enterpriseToEbitda=9.0, debtToEquity=30.0, returnOnEquity=0.25, profitMargins=0.22, currentRatio=2.1,
            freeCashflow=5e9, revenueGrowth=0.18, earningsGrowth=0.2, recommendationMean=1.8, marketCap=500e9)
POOR = dict(exchange='NMS', sector='Technology', industry='Semiconductors', quoteType='EQUITY', trailingEps=-1.0,
            forwardEps=-0.8, forwardPE=-5.0, priceToBook=9.0, debtToEquity=350.0, returnOnEquity=-0.4,
            profitMargins=-0.3, currentRatio=0.6, freeCashflow=-2e8, revenueGrowth=-0.1, earningsGrowth=-0.5,
            recommendationMean=3.6, marketCap=90e9)
FUNDAMENTALS = {'INTC': POOR, 'SPY': dict(quoteType='ETF', longName='SPDR S&P 500 ETF Trust')}


class FakeTicker:
    """A company profile (info) built from the synthetic bars: GOOD fundamentals unless FUNDAMENTALS says other."""

    def __init__(self, symbol, now, calls):
        self.symbol, self.now, self.calls = symbol, now, calls

    @property
    def info(self):
        self.calls.append(('info', self.symbol))
        last = float(daily_series(self.symbol, self.now)['Close'].iloc[-1])
        base = dict(FUNDAMENTALS.get(self.symbol, GOOD))
        base.setdefault('longName', f"{self.symbol.title()} Inc.")
        base.setdefault('currentPrice', last)
        base.setdefault('targetMeanPrice', last * 1.25)
        return base

    splits = None
    quarterly_balance_sheet = None
    income_stmt = None


class HoldProvider:
    """get_market_data YahooProvider stand-in: history_many() of synthetic bars. hourly: {ticker: bars} overrides
    the default flat hours at the last price. calls: (symbols, interval, start) of every request."""

    def __init__(self, now=NOW, fail=(), hourly=None):
        self.now = now
        self.fail = set(fail)
        self.hourly = hourly or {}
        self.calls = []

    def ticker(self, symbol):
        return FakeTicker(symbol, self.now, self.calls)

    def history_many(self, symbols, period=None, interval='1d', start=None, chunk=40):
        self.calls.append((tuple(symbols), interval, start))
        out = {}
        for s in symbols:
            if s in self.fail:
                continue
            d = daily_series(s, self.now)
            if interval == '1d':
                d = d[d.index >= pd.Timestamp(start)] if start else d
                out[s] = d
                continue
            if s in self.hourly:
                h = self.hourly[s]
            else:
                last = float(d['Close'].iloc[-1])
                h = hourly_path(self.now - pd.Timedelta(days=5), [last] * 40)
            first = pd.Timestamp(start).tz_localize('America/New_York') if start else h.index[0]
            out[s] = h[(h.index >= first) & (h.index <= self.now)]
        return out
