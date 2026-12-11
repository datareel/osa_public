# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Canonical OSA market-data provider: Yahoo Finance through the yfinance package.

This is the single home of the yfinance access code. OSA TAM (osa_tam), OSA FAM (osa_fam) and
OSA SIP (osa_sip) all import YahooProvider and the helpers from here (their own marketdata.py is a
thin re-export), so there is one place to change how Yahoo data is fetched, throttled and retried.

yfinance is a free, unofficial Yahoo scraper: it is rate limited and can be IP blocked, and Yahoo
can change its responses without notice. Everything downstream works on the plain objects returned
here, so a different provider (or a fake one in the tests) can be passed to a pipeline instead.
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Any, Callable, Protocol

import pandas as pd

log = logging.getLogger('osa.marketdata.yfinance')


class DataError(Exception):
    """Price history could not be downloaded or is unusable."""


class TickerData(Protocol):
    """The ticker attributes the analysis reads (the yfinance Ticker interface)."""
    options: tuple
    news: list
    upgrades_downgrades: Any
    calendar: Any
    info: dict
    splits: Any
    quarterly_balance_sheet: Any
    income_stmt: Any

    def option_chain(self, expiration: str) -> Any: ...


class MarketDataProvider(Protocol):
    def history(self, symbol: str, period: str, interval: str, prepost: bool = False) -> pd.DataFrame: ...

    def ticker(self, symbol: str) -> TickerData: ...

    def history_day(self, symbol: str, day, interval: str = '5m'):
        """Intraday bars (regular + extended hours) for one calendar day; for the validation backtest."""
        ...


def with_retries(action: Callable[[], Any], what: str, retries: int, wait: float) -> Any:
    """Runs action(), retrying with exponential back-off. Re-raises the last error."""
    attempt = 0
    while True:
        try:
            return action()
        except Exception as error:   # network libraries raise many different types
            attempt += 1
            if attempt > retries:
                raise
            delay = wait * 2 ** (attempt - 1)
            log.warning("%s failed (%s: %s), retry %d of %d in %.0fs", what, type(error).__name__, error,
                        attempt, retries, delay)
            time.sleep(delay)


def clean_history(raw: pd.DataFrame) -> pd.DataFrame:
    """Flattens multi-level columns and drops bars without prices."""
    if raw is None or raw.empty:
        return pd.DataFrame()
    if isinstance(raw.columns, pd.MultiIndex):
        raw = raw.copy()
        raw.columns = raw.columns.get_level_values(0)
    missing = {'Open', 'High', 'Low', 'Close', 'Volume'} - set(raw.columns)
    if missing:
        raise DataError(f"price history is missing columns {sorted(missing)}")
    df = raw[['Open', 'High', 'Low', 'Close', 'Volume']].dropna(subset=['High', 'Low', 'Close']).copy()
    df['Volume'] = df['Volume'].fillna(0)
    return df[~df.index.duplicated(keep='last')].sort_index()


class Throttle:
    """
    Spaces out data requests: wait() sleeps until at least `delay` seconds have passed since
    the previous request started. One Throttle is shared by every request of a run, so the
    delay also applies between tickers and between retries. Thread safe: requests made from
    several threads take their turns in order, still `delay` apart (only the sleeping happens
    outside the lock, so a waiting thread never holds up the others' bookkeeping).
    """

    def __init__(self, delay: float = 2.0, clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], None] = time.sleep):
        self.delay = max(0.0, float(delay))
        self._clock, self._sleep = clock, sleep
        self._last: float | None = None
        self._lock = threading.Lock()
        self.requests = 0
        self.slept = 0.0

    def wait(self, what: str = '') -> None:
        with self._lock:
            now = self._clock()
            start = now
            if self._last is not None and self.delay > 0:
                start = max(now, self._last + self.delay)
            self._last = start              # this request's turn: the next one starts delay after it
            self.requests += 1
            remaining = start - now
            if remaining > 0:
                self.slept += remaining
        if remaining > 0:
            log.debug("waiting %.1fs before %s", remaining, what or 'the next request')
            self._sleep(remaining)


class YahooProvider:
    """Market data from Yahoo Finance through the yfinance library, with request_delay seconds
    between consecutive data requests."""

    # history_many aligns the symbols on one index, so its Volume is float where history()'s is int64
    # (OSA SIP's bulk prefetch converts whole-number volumes back, osa_sip/datacache.py)
    bulk_float_volume = True

    def __init__(self, retries: int = 3, wait: float = 2.0, timeout: int = 30, request_delay: float = 2.0):
        import yfinance   # imported here so the rest of the package does not need it
        self._yf = yfinance
        self.retries, self.wait, self.timeout = retries, wait, timeout
        self.throttle = Throttle(request_delay)

    def history(self, symbol: str, period: str, interval: str, prepost: bool = False) -> pd.DataFrame:
        """Price bars; prepost=True adds pre-market and after hours bars (intraday intervals only)."""
        def download():
            self.throttle.wait(f"{symbol} price history")
            raw = self._yf.download(symbol, period=period, interval=interval, auto_adjust=True, prepost=prepost,
                                    progress=False, threads=False, timeout=self.timeout)
            df = clean_history(raw)
            if df.empty:
                raise DataError(f"no price history returned for {symbol}")
            return df
        return with_retries(download, f"{symbol} price history", self.retries, self.wait)

    def history_many(self, symbols: list[str], period: str | None = None, interval: str = '1d',
                     start=None, chunk: int = 40, prepost: bool = False) -> dict[str, pd.DataFrame]:
        """
        Price bars of many symbols, `chunk` symbols per download (OSA TAM swing trades and OSA FAM long
        holds read a whole stock pool this way, OSA SIP its daily and 5 minute bars). Either `period` ('2y')
        or `start` (a date or time); prepost=True adds the extended hours bars (intraday intervals).
        Returns {symbol: bars}; a symbol with no bars is left out (the caller reports it).
        """
        out: dict[str, pd.DataFrame] = {}
        symbols = list(dict.fromkeys(symbols))
        for i in range(0, len(symbols), max(1, chunk)):
            part = symbols[i:i + max(1, chunk)]

            def download(part=part):
                self.throttle.wait(f"{len(part)} symbols price history")
                kw = {'start': start} if start is not None else {'period': period or '1y'}
                if prepost:
                    kw['prepost'] = True
                return self._yf.download(part, interval=interval, auto_adjust=True, group_by='ticker',
                                         progress=False, threads=True, timeout=self.timeout, **kw)
            try:
                raw = with_retries(download, f"{len(part)} symbols price history", self.retries, self.wait)
            except Exception as error:   # one bad chunk never stops the others
                log.warning("price history of %s failed: %s", ' '.join(part), error)
                continue
            for symbol in part:
                try:
                    frame = raw[symbol] if isinstance(raw.columns, pd.MultiIndex) else raw
                    bars = clean_history(frame)
                except (KeyError, DataError):
                    continue
                if not bars.empty:
                    out[symbol] = bars
        return out

    def history_day(self, symbol: str, day, interval: str = '5m') -> pd.DataFrame:
        import datetime as _dt
        start = _dt.date.fromisoformat(str(day)) if not isinstance(day, _dt.date) else day
        end = start + _dt.timedelta(days=1)

        def download():
            self.throttle.wait(f"{symbol} {start} intraday")
            raw = self._yf.download(symbol, start=str(start), end=str(end), interval=interval, auto_adjust=True,
                                    prepost=True, progress=False, threads=False, timeout=self.timeout)
            return clean_history(raw)
        return with_retries(download, f"{symbol} {start} intraday", self.retries, self.wait)

    def ticker(self, symbol: str) -> TickerData:
        return RetryingTicker(self._yf.Ticker(symbol), symbol, self.retries, self.wait, self.throttle)


class RetryingTicker:
    """Wraps a yfinance Ticker so every network attribute is throttled and retried."""

    def __init__(self, ticker: Any, symbol: str, retries: int, wait: float, throttle: Throttle | None = None):
        self._t, self._symbol, self._retries, self._wait = ticker, symbol, retries, wait
        self._throttle = throttle or Throttle(0)

    def _get(self, name: str) -> Any:
        what = f"{self._symbol} {name}"

        def fetch():
            self._throttle.wait(what)
            return getattr(self._t, name)
        return with_retries(fetch, what, self._retries, self._wait)

    @property
    def options(self):
        return self._get('options')

    @property
    def news(self):
        return self._get('news')

    @property
    def upgrades_downgrades(self):
        return self._get('upgrades_downgrades')

    @property
    def calendar(self):
        return self._get('calendar')

    @property
    def info(self):
        return self._get('info')

    @property
    def splits(self):
        return self._get('splits')

    @property
    def quarterly_balance_sheet(self):
        return self._get('quarterly_balance_sheet')

    @property
    def income_stmt(self):
        return self._get('income_stmt')

    def option_chain(self, expiration: str):
        what = f"{self._symbol} option chain {expiration}"

        def fetch():
            self._throttle.wait(what)
            return self._t.option_chain(expiration)
        return with_retries(fetch, what, self._retries, self._wait)
