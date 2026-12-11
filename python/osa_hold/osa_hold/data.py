# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Market data for the swing (TAM) and long hold (FAM) plans.

Daily bars close at 16:00 ET on trading days; a bar of today read before the close is still forming, so
it is left out of the closed bars and its close is the latest price. Weekly bars close with the week's
last trading day. Hourly bars are regular session bars (9:30, 10:30 ... 15:30 ET; the last one ends at
16:00), used to follow the plans: when a level traded, to the hour.

Bars of a whole pool are read with one batch download per chunk of symbols (provider.history_many), once
per run: prefetch_daily() and prefetch_hourly() fill the run's cache, daily() and hourly_since() read it.
"""

from __future__ import annotations

import logging

import pandas as pd

from .market_days import MARKET_TZ, close_at, close_time, et, is_trading_day, next_trading_day

log = logging.getLogger('osa_hold.data')

OHLCV = ['Open', 'High', 'Low', 'Close', 'Volume']


class DataError(Exception):
    """No usable bars for a symbol."""


def to_daily(bars: pd.DataFrame) -> pd.DataFrame:
    """Daily bars indexed by their date (a naive midnight timestamp), oldest first."""
    if bars is None or bars.empty:
        return pd.DataFrame(columns=OHLCV)
    idx = pd.DatetimeIndex(bars.index)
    if idx.tz is not None:
        idx = idx.tz_convert(MARKET_TZ).tz_localize(None)
    df = bars[OHLCV].astype(float).copy()
    df.index = idx.normalize().rename('Date')
    df = df[~df.index.duplicated(keep='last')].sort_index()
    return df.dropna(subset=['Close'])


def to_hourly(bars: pd.DataFrame) -> pd.DataFrame:
    """Hourly bars indexed by their US Eastern start time."""
    if bars is None or bars.empty:
        return pd.DataFrame(columns=OHLCV, index=pd.DatetimeIndex([], tz=MARKET_TZ, name='Time'))
    idx = pd.DatetimeIndex(bars.index)
    idx = idx.tz_localize(MARKET_TZ) if idx.tz is None else idx.tz_convert(MARKET_TZ)
    df = bars[OHLCV].astype(float).copy()
    df.index = idx.rename('Time')
    df = df[~df.index.duplicated(keep='last')].sort_index()
    return df.dropna(subset=['Close'])


def bar_end(start) -> pd.Timestamp:
    """When an hourly bar that starts at `start` ends: an hour later, or 16:00 for the 15:30 bar."""
    start = et(start)
    return min(start + pd.Timedelta(hours=1), close_at(start.date()))


def weekly_bars(daily: pd.DataFrame, now=None) -> pd.DataFrame:
    """
    Closed daily bars rolled up into weeks, each labelled with the week's last trading day, so
    close_time(label) is when the week closed. A week still forming (its last trading day has not closed
    by `now`, or by the last bar when now is None) is left out.
    """
    if daily.empty:
        return daily
    week = daily.index.to_period('W-FRI')
    w = daily.groupby(week).agg({'Open': 'first', 'High': 'max', 'Low': 'min', 'Close': 'last', 'Volume': 'sum'})
    w.index = pd.DatetimeIndex(daily.index.to_series().groupby(week).max().to_numpy(), name='Date')
    last_day = w.index[-1].date()
    friday = (week[-1].end_time.date())
    final = friday if is_trading_day(friday) else next_trading_day(friday, -1)
    done = close_at(final) <= (et(now) if now is not None else close_at(last_day))
    return w if done and last_day >= final else w.iloc[:-1]


class HoldData:
    """
    What the TAM / FAM runs read. `provider` has history_many(symbols, period=None, interval='1d', start=None)
    -> {symbol: bars} (get_market_data.yfinance.provider.YahooProvider; the tests pass a fake one).
    """

    def __init__(self, provider, now):
        self.provider = provider
        self.now = et(now)
        self._daily: dict = {}
        self._daily_days = 0
        self._hourly: dict = {}
        self._hourly_from: dict = {}    # per symbol: the `since` its hourly bars were fetched from
        self.requests = 0

    # -------------------------------------------------------------- daily bars
    def prefetch_daily(self, symbols, days: int) -> None:
        """Downloads `days` calendar days of daily bars for the symbols not read yet this run."""
        want = [s for s in dict.fromkeys(symbols) if s not in self._daily]
        if not want:
            return
        start = (self.now - pd.Timedelta(days=int(days))).date().isoformat()
        self.requests += 1
        got = self.provider.history_many(want, interval='1d', start=start)
        for s in want:
            self._daily[s] = to_daily(got.get(s))
        self._daily_days = max(self._daily_days, days)
        log.info("daily bars: %d of %d symbols", sum(1 for s in want if len(self._daily[s])), len(want))

    def daily(self, symbol: str, days: int) -> tuple[pd.DataFrame, float]:
        """
        (closed daily bars, the latest price). A bar of today before 16:00 ET is still forming: it is left
        out of the bars and its close is the price. Raises DataError when there are no bars.
        """
        if symbol not in self._daily:
            self.prefetch_daily([symbol], days)
        bars = self._daily.get(symbol)
        if bars is None or bars.empty:
            raise DataError('no daily bars')
        bars = bars[bars.index >= (self.now - pd.Timedelta(days=days)).tz_localize(None).normalize()]
        if bars.empty:
            raise DataError('no daily bars')
        price = float(bars['Close'].iloc[-1])
        forming = close_time(bars.index[-1]) > self.now
        closed = bars.iloc[:-1] if forming else bars
        if closed.empty:
            raise DataError('no closed daily bars')
        return closed, price

    # -------------------------------------------------------------- hourly bars
    def prefetch_hourly(self, symbols, since) -> None:
        """Hourly bars from the day of `since` up to now for the symbols not read yet (one batch)."""
        since = et(since)
        want = [s for s in dict.fromkeys(symbols)
                if s not in self._hourly or since < self._hourly_from.get(s, since)]
        if not want:
            return
        start = max(since, self.now - pd.Timedelta(days=720)).date().isoformat()   # hourly history limit
        self.requests += 1
        got = self.provider.history_many(want, interval='60m', start=start)
        for s in want:
            self._hourly[s] = to_hourly(got.get(s))
            self._hourly_from[s] = since   # each symbol's own start (one shared minimum hid later-fetched gaps)

    def hourly_since(self, symbol: str, since) -> pd.DataFrame:
        """Hourly bars (US Eastern index, bar start) that end after `since`, up to now."""
        since = et(since)
        if symbol not in self._hourly or since < self._hourly_from.get(symbol, since):
            self.prefetch_hourly([symbol], since)
        bars = self._hourly.get(symbol)
        if bars is None or bars.empty:
            return to_hourly(None)
        ends = pd.DatetimeIndex([bar_end(t) for t in bars.index])
        return bars[(ends > since) & (bars.index <= self.now)]
