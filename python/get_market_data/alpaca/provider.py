# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Market data with Alpaca first (feed `sip`: every US exchange, extended hours) and Yahoo (yfinance) as the
automatic backup, behind the same provider interface as get_market_data/yfinance/provider.py: history(),
history_many(), history_day() and ticker() answer exactly as YahooProvider does (personal, 2026-11-01: the SIP
model's market data from Alpaca SIP, Yahoo as the backup).

  bars       1, 5, 15 and 30 minute from Alpaca; 60 minute built from Alpaca's 5 minute bars on Yahoo's own grid
             (on the hour before 9:30 and from 16:00, on the half hour 9:30-16:00); daily. Other intervals (2m,
             90m, weekly, monthly) and symbols Alpaca does not list (^GSPC, futures, FX) go to Yahoo.
  shape      the columns, dtypes, index name and timezone of a yfinance download: intraday indexed by the bar
             start in America/New_York ('Datetime'), daily by the session date without a timezone ('Date'),
             Open / High / Low / Close float64 and Volume int64, prices split and dividend adjusted (Yahoo's
             auto_adjust: adjustment=all), regular hours only unless prepost (intraday: then 4:00-20:00, as
             Yahoo; Alpaca's few overnight prints are left out)
  periods    '1d', '5d', '60d' ... = that many trading days back (NYSE calendar, today counted from 4:00);
             '1mo', '6mo', '1y', '2y', 'ytd' = calendar time back, as yfinance counts it; 'max' goes to Yahoo
  backup     a refusal (no keys, HTTP 4xx), a timeout or a network error pauses Alpaca for 300 s (osa_news
             bars: the same pause the news checks use) and Yahoo answers meanwhile; a symbol Alpaca has no bars
             for is asked of Yahoo on its own
  records    each frame says where it came from: frame.attrs['source'] ('alpaca_sip' | 'yahoo') and
             frame.attrs['fallback'] (why Alpaca was passed over); fetches() counts them per source and reason
  ticker()   company info, news, calendars, options chains: Yahoo, as before (Alpaca has no fundamentals)

OSA_MARKET_DATA=yahoo is the kill switch (make_provider returns the Yahoo provider alone). Keys:
APCA_API_KEY_ID / APCA_API_SECRET_KEY from the environment only (osa_news secrets: the encrypted store),
sent as headers, never logged.
"""

from __future__ import annotations

import datetime
import logging
import os
import re
import sys
import threading
import time
from pathlib import Path

import pandas as pd

from ..yfinance.provider import DataError, Throttle, YahooProvider

log = logging.getLogger(__name__)

ET = 'America/New_York'
_PY = Path(__file__).resolve().parents[2]
TIMEFRAMES = {'1m': '1Min', '5m': '5Min', '15m': '15Min', '30m': '30Min', '1d': '1Day'}
BUILT = {'60m': 60, '1h': 60}                   # built from 5 minute bars on Yahoo's grid
CHUNK = 100                                     # symbols per Alpaca request


def _bars_module():
    if str(_PY / 'osa_news') not in sys.path:
        sys.path.insert(0, str(_PY / 'osa_news'))
    from osa_news import bars
    return bars


def alpaca_symbol(symbol: str) -> str | None:
    """The Alpaca symbol of a Yahoo symbol (BRK-B -> BRK.B), None for indexes, futures, FX and foreign listings."""
    if not symbol or re.search(r'[\^=/]', symbol) or re.search(r'\.[A-Z]{1,3}$', symbol):
        return None
    return symbol.replace('-', '.').upper()


def trading_days_back(n: int, today: datetime.date) -> datetime.date:
    """The first of the last n NYSE trading days up to today (today counts when it is one)."""
    if str(_PY / 'osa_hold') not in sys.path:
        sys.path.insert(0, str(_PY / 'osa_hold'))
    try:
        from osa_hold.market_days import is_trading_day
    except ImportError:                         # without the calendar: weekdays
        def is_trading_day(d):
            return d.weekday() < 5
    d, got = today, 0
    while True:
        if is_trading_day(d):
            got += 1
            if got >= n:
                return d
        d -= datetime.timedelta(days=1)


def period_start(period: str, now: datetime.datetime) -> datetime.datetime | None:
    """The start (aware, ET) of a yfinance period at `now`; None when Alpaca can't answer it ('max')."""
    now = now.astimezone(pd.Timestamp.now(tz=ET).tzinfo)
    today = now.date()
    m = re.fullmatch(r'(\d+)(d|wk|mo|y)', str(period or '').strip())
    if period == 'ytd':
        first = datetime.date(today.year, 1, 1)
    elif not m:
        return None
    else:
        n, unit = int(m.group(1)), m.group(2)
        if unit == 'd':
            first = trading_days_back(n, today)
        elif unit == 'wk':
            first = today - datetime.timedelta(weeks=n)
        else:
            months = n if unit == 'mo' else 12 * n
            first = (pd.Timestamp(today) - pd.DateOffset(months=months)).date() - datetime.timedelta(days=1)
    return pd.Timestamp(datetime.datetime.combine(first, datetime.time(4, 0)), tz=ET).to_pydatetime()


def to_frame(rows: list, interval: str, prepost: bool) -> pd.DataFrame:
    """Alpaca bars as a yfinance frame (see the module notes)."""
    if not rows:
        return pd.DataFrame()
    t = pd.to_datetime([r['t'] for r in rows], utc=True).tz_convert(ET)
    df = pd.DataFrame({'Open': [float(r['o']) for r in rows], 'High': [float(r['h']) for r in rows],
                       'Low': [float(r['l']) for r in rows], 'Close': [float(r['c']) for r in rows],
                       'Volume': [int(r.get('v') or 0) for r in rows]}, index=t)
    if interval == '1d':
        df.index = pd.DatetimeIndex(df.index.tz_localize(None).normalize().astype('datetime64[s]'), name='Date')
    else:
        df.index = pd.DatetimeIndex(df.index.astype(f'datetime64[s, {ET}]'), name='Datetime')
        minutes = df.index.hour * 60 + df.index.minute
        lo, hi = (570, 960) if not prepost else (240, 1200)      # Yahoo's hours: 9:30-16:00, or 4:00-20:00
        df = df[(minutes >= lo) & (minutes < hi)]
    df = df[~df.index.duplicated(keep='last')].sort_index()
    df.columns.name = 'Price'                   # as a yfinance download's
    return df


def session_resample(df: pd.DataFrame, minutes: int) -> pd.DataFrame:
    """Bars of `minutes` from finer intraday bars on Yahoo's grid: before 9:30 and from 16:00 on the clock hour,
    9:30-16:00 from 9:30 (a bar never crosses a session edge)."""
    if df.empty:
        return df
    mins = df.index.hour * 60 + df.index.minute
    parts = []
    for lo, hi, origin in ((0, 570, 0), (570, 960, 570), (960, 1440, 960)):
        seg = df[(mins >= lo) & (mins < hi)]
        if seg.empty:
            continue
        day = seg.index.normalize()
        offs = (seg.index.hour * 60 + seg.index.minute - origin) // minutes * minutes + origin
        start = day + pd.to_timedelta(offs, unit='min')
        g = seg.groupby(start)
        parts.append(pd.DataFrame({'Open': g['Open'].first(), 'High': g['High'].max(), 'Low': g['Low'].min(),
                                   'Close': g['Close'].last(), 'Volume': g['Volume'].sum().astype('int64')}))
    out = pd.concat(parts).sort_index()
    out.index = pd.DatetimeIndex(out.index.astype(f'datetime64[s, {ET}]'), name='Datetime')
    out.columns.name = 'Price'
    return out


def _tag(df: pd.DataFrame, source: str, fallback: str = '') -> pd.DataFrame:
    df.attrs['source'] = source
    df.attrs['fallback'] = fallback
    return df


class AlpacaFirstProvider:
    """Alpaca SIP first, Yahoo as the automatic backup (see the module notes)."""

    bulk_float_volume = False                   # history_many frames are already single-download shaped

    def __init__(self, yahoo: YahooProvider, feed: str = 'sip', timeout: float = 15, request_delay: float = 0.05,
                 secrets=None, now=None, bars_module=None, yahoo_first: bool = False):
        self.yahoo = yahoo
        self.yahoo_first = yahoo_first          # the free data feeds: Yahoo first, this Alpaca feed (iex) the backup
        self.throttle = yahoo.throttle          # callers that space their own requests use Yahoo's
        self.feed, self.timeout, self.secrets = feed, timeout, secrets
        self._alpaca_throttle = Throttle(request_delay)   # AlgoTrader Plus: 10,000 calls a minute
        self._now = now or (lambda: datetime.datetime.now(datetime.timezone.utc))
        self._B = bars_module
        self._lock = threading.Lock()
        self.counts: dict = {}

    # -- bookkeeping
    def B(self):
        if self._B is None:
            self._B = _bars_module()
        return self._B

    def _count(self, source: str, why: str = '', n: int = 1) -> None:
        key = source + (f" ({why})" if why else '')
        with self._lock:
            self.counts[key] = self.counts.get(key, 0) + n

    def fetches(self) -> dict:
        """{source or 'yahoo (why)': frames} so far."""
        with self._lock:
            return dict(self.counts)

    def _plan(self, period, interval, start=None):
        """(Alpaca timeframe, minutes to build or 0, start) or a reason Alpaca can't answer (a str)."""
        if interval in BUILT:
            tf, build = '5Min', BUILT[interval]
        elif interval in TIMEFRAMES:
            tf, build = TIMEFRAMES[interval], 0
        else:
            return f"interval {interval} not on Alpaca"
        if start is not None:
            first = pd.Timestamp(start)
            first = (first.tz_localize(ET) if first.tzinfo is None else first.tz_convert(ET)).to_pydatetime()
        else:
            first = period_start(period, self._now())
            if first is None:
                return f"period {period} not on Alpaca"
        if tf == '1Day':
            first = first.replace(hour=0, minute=0)
        return tf, build, first

    def _alpaca(self, symbols: list, tf: str, start, end=None) -> dict:
        """{yahoo symbol: rows} from Alpaca (raises BarsError); pauses Alpaca on a refusal / timeout / error."""
        B = self.B()
        why = B.alpaca_paused()
        if why:
            raise B.BarsError(f"alpaca paused: {why}")
        names = {alpaca_symbol(s): s for s in symbols}
        out = {}
        try:
            keys = list(names)
            for i in range(0, len(keys), CHUNK):
                self._alpaca_throttle.wait('alpaca bars')
                got = B.alpaca_bars_many(keys[i:i + CHUNK], start, end, feed=self.feed, timeout=self.timeout,
                                         secrets=self.secrets, timeframe=tf, adjustment='all')
                for k, rows in got.items():
                    if k in names:
                        out[names[k]] = rows
        except B.BarsError as error:
            B.pause_alpaca(str(error))
            raise
        except Exception as error:              # noqa: BLE001 - any Alpaca failure falls back
            B.pause_alpaca(type(error).__name__)
            raise B.BarsError(f"{type(error).__name__}: {error}"[:160]) from None
        return out

    def _frame(self, rows, interval, prepost, build) -> pd.DataFrame:
        df = to_frame(rows, '1d' if interval == '1d' else '5m', prepost or bool(build))
        if build and not df.empty:
            df = session_resample(df, build)
            if not prepost:
                mins = df.index.hour * 60 + df.index.minute
                df = df[(mins >= 570) & (mins < 960)]
        return df

    @property
    def source_name(self) -> str:
        return f"alpaca_{self.feed}"

    def _yahoo(self, symbol, period, interval, prepost, why) -> pd.DataFrame:
        if why:
            log.info("%s %s %s bars from Yahoo: %s", symbol, period, interval, why)
        self._count('yahoo', why)
        df = self.yahoo.history(symbol, period, interval, prepost=prepost)
        return _tag(df, df.attrs.get('source') or 'yahoo', why)

    def _alpaca_history(self, symbol, period, interval, prepost):
        """(frame, '') from Alpaca, or (None, why not)."""
        plan = self._plan(period, interval)
        if isinstance(plan, str) or alpaca_symbol(symbol) is None:
            return None, plan if isinstance(plan, str) else 'not an Alpaca symbol'
        tf, build, start = plan
        try:
            rows = self._alpaca([symbol], tf, start).get(symbol) or []
        except self.B().BarsError as error:
            return None, f"alpaca: {error}"[:160]
        df = self._frame(rows, interval, prepost, build)
        if df.empty:
            return None, 'alpaca: no bars'
        return df, ''

    def _yahoo_first(self, fetch, alpaca, what):
        """The free data feeds: Yahoo's answer first, this Alpaca feed's when Yahoo has none."""
        try:
            df = fetch()
            if df is not None and not df.empty:
                self._count('yahoo', 'free feeds')
                return _tag(df, df.attrs.get('source') or 'yahoo', 'free feeds')
            first = DataError(f"{what}: no bars from Yahoo")
        except Exception as error:      # noqa: BLE001 - the Alpaca backup answers
            first = error
        df, why = alpaca()
        if df is not None:
            log.info("%s from Alpaca %s (free feeds backup): %s", what, self.feed, first)
            self._count(self.source_name, 'free feeds backup')
            return _tag(df, self.source_name, f"yahoo: {first}"[:160])
        raise first

    # -- the provider interface
    def history(self, symbol: str, period: str, interval: str, prepost: bool = False) -> pd.DataFrame:
        if self.yahoo_first:
            return self._yahoo_first(lambda: self.yahoo.history(symbol, period, interval, prepost=prepost),
                                     lambda: self._alpaca_history(symbol, period, interval, prepost),
                                     f"{symbol} {period} {interval}")
        df, why = self._alpaca_history(symbol, period, interval, prepost)
        if df is None:
            return self._yahoo(symbol, period, interval, prepost, why)
        self._count(self.source_name)
        return _tag(df, self.source_name)

    def history_many(self, symbols: list[str], period: str | None = None, interval: str = '1d', start=None,
                     chunk: int = 40, prepost: bool = False) -> dict[str, pd.DataFrame]:
        symbols = list(dict.fromkeys(symbols))
        plan = self._plan(period or '1y', interval, start)
        out: dict[str, pd.DataFrame] = {}
        rest, why = symbols, plan if isinstance(plan, str) else ''
        if self.yahoo_first:                    # the free data feeds: Yahoo for all, Alpaca for what it lacks
            kw = {'start': start} if start is not None else {'period': period}
            try:
                got = self.yahoo.history_many(symbols, interval=interval, chunk=chunk, prepost=prepost, **kw)
            except Exception as error:  # noqa: BLE001 - the Alpaca backup answers
                log.info("Yahoo history_many failed (%s): Alpaca %s for all", error, self.feed)
                got = {}
            for s, df in got.items():
                if df is not None and not df.empty:
                    out[s] = _tag(df, df.attrs.get('source') or 'yahoo', 'free feeds')
            self._count('yahoo', 'free feeds', len(out))
            rest = [s for s in symbols if s not in out]
            if rest and not isinstance(plan, str):
                tf, build, first = plan
                try:
                    for s, rows in self._alpaca([s for s in rest if alpaca_symbol(s)], tf, first).items():
                        df = self._frame(rows, interval, prepost, build)
                        if not df.empty:
                            out[s] = _tag(df, self.source_name, 'yahoo: no bars')
                            self._count(self.source_name, 'free feeds backup')
                except self.B().BarsError as error:
                    log.info("Alpaca %s backup failed: %s", self.feed, error)
            return out
        if not isinstance(plan, str):
            tf, build, first = plan
            ok = [s for s in symbols if alpaca_symbol(s)]
            try:
                got = self._alpaca(ok, tf, first)
                for s, rows in got.items():
                    df = self._frame(rows, interval, prepost, build)
                    if not df.empty:
                        out[s] = _tag(df, self.source_name)
                self._count(self.source_name, n=len(out))
                rest, why = [s for s in symbols if s not in out], 'alpaca: no bars'
            except self.B().BarsError as error:
                why = f"alpaca: {error}"[:160]
        if rest:
            log.info("%d of %d symbols' %s %s bars from Yahoo: %s", len(rest), len(symbols), period or start,
                     interval, why)
            kw = {'start': start} if start is not None else {'period': period}
            got = self.yahoo.history_many(rest, interval=interval, chunk=chunk, prepost=prepost, **kw)
            from_yahoo = 0
            for s, df in got.items():
                if getattr(self.yahoo, 'bulk_float_volume', False):
                    vol = df['Volume']
                    if vol.dtype.kind == 'f' and vol.notna().all() and (vol % 1 == 0).all():
                        df = df.copy()
                        df['Volume'] = vol.astype('int64')
                out[s] = _tag(df, df.attrs.get('source') or 'yahoo', why)
                from_yahoo += 1
            self._count('yahoo', why, from_yahoo)
        return out

    def _alpaca_day(self, symbol, start, interval):
        plan = self._plan(None, interval, start)
        why = plan if isinstance(plan, str) else ('not an Alpaca symbol' if alpaca_symbol(symbol) is None else '')
        if why:
            return None, why
        tf, build, first = plan
        end = pd.Timestamp(datetime.datetime.combine(start + datetime.timedelta(days=1), datetime.time(0)),
                           tz=ET).to_pydatetime()
        try:
            rows = self._alpaca([symbol], tf, first.replace(hour=0, minute=0), end).get(symbol) or []
            df = self._frame(rows, interval, True, build)
            return (df, '') if not df.empty else (None, 'alpaca: no bars')
        except self.B().BarsError as error:
            return None, f"alpaca: {error}"[:160]

    def history_day(self, symbol: str, day, interval: str = '5m') -> pd.DataFrame:
        start = datetime.date.fromisoformat(str(day)) if not isinstance(day, datetime.date) else day
        if self.yahoo_first:
            return self._yahoo_first(lambda: self.yahoo.history_day(symbol, start, interval),
                                     lambda: self._alpaca_day(symbol, start, interval), f"{symbol} {start} {interval}")
        df, why = self._alpaca_day(symbol, start, interval)
        if df is not None:
            self._count(self.source_name)
            return _tag(df, self.source_name)
        log.info("%s %s %s bars from Yahoo: %s", symbol, start, interval, why)
        self._count('yahoo', why)
        df = self.yahoo.history_day(symbol, start, interval)
        return _tag(df, df.attrs.get('source') or 'yahoo', why)

    def snapshots(self, symbols: list[str], feed: str | None = None) -> dict:
        """{symbol: {'last', 'bid', 'ask', 'time', 'quote_time', 'volume', 'prev_close', 'source'}} from Alpaca
        snapshots (one request per CHUNK symbols); {} when Alpaca can't answer (the caller uses its bars). feed: this
        provider's (sip) unless given, e.g. 'boats' / 'overnight' for the 20:00-04:00 overnight trades."""
        feed = feed or self.feed
        B = self.B()
        if B.alpaca_paused():
            return {}
        names = {alpaca_symbol(s): s for s in symbols if alpaca_symbol(s)}
        out = {}
        try:
            keys = list(names)
            for i in range(0, len(keys), CHUNK):
                self._alpaca_throttle.wait('alpaca snapshots')
                for k, snap in B.alpaca_snapshots(keys[i:i + CHUNK], feed=feed, timeout=self.timeout,
                                                  secrets=self.secrets).items():
                    trade, quote = snap.get('latestTrade') or {}, snap.get('latestQuote') or {}
                    day, prev = snap.get('dailyBar') or {}, snap.get('prevDailyBar') or {}
                    out[names.get(k, k)] = {'last': trade.get('p'), 'time': trade.get('t'), 'bid': quote.get('bp'),
                                            'ask': quote.get('ap'), 'quote_time': quote.get('t'), 'volume': day.get('v'),
                                            'prev_close': prev.get('c'), 'source': f'alpaca_{feed}'}
        except B.BarsError as error:
            B.pause_alpaca(str(error))
            log.info("Alpaca snapshots failed: %s", error)
            return {}
        return out

    def ticker(self, symbol: str):
        return self.yahoo.ticker(symbol)


def market_data_mode() -> str:
    """OSA_MARKET_DATA: 'alpaca' (default: Alpaca SIP first, Yahoo backup) or 'yahoo' (Yahoo only)."""
    m = (os.environ.get('OSA_MARKET_DATA') or 'alpaca').strip().lower()
    return m if m in ('alpaca', 'yahoo') else 'alpaca'


class ReaderInfoTicker:
    """A yfinance ticker whose .info is an info mode of the market reader first (market_reader.run: yfinance's
    Ticker.info, cut to the mode's fields, is the other child); everything else is the yfinance ticker's."""

    def __init__(self, ticker, symbol: str, mode: str, reader=None, limit: float = 30.0):
        self._ticker, self._symbol, self._mode, self._reader, self._limit = ticker, symbol, mode, reader, limit

    def __getattr__(self, name):
        return getattr(self._ticker, name)

    @property
    def info(self) -> dict:
        from .. import market_reader as MR
        if not MR.is_ticker(self._symbol):
            return self._ticker.info
        try:
            doc = MR.run([self._mode, self._symbol], self._limit,
                         yfinance=lambda args, limit: MR.pick_info(self._ticker.info, self._mode), reader=self._reader)
        except MR.ChildError as e:
            raise DataError(f"{self._symbol}: {e}") from None
        info = doc.get('info')
        return dict(info) if isinstance(info, dict) else {}


class ReaderFirstYahoo:
    """The 'Yahoo' side as osa_prod's yahoo_child.h has it: the market reader (get_market_data/alpaca_reader.py,
    Alpaca + Finviz Elite, in this process) first and yfinance as its backup, or the other way round with the free data
    feeds (market_reader.py). Same interface as YahooProvider; with the reader off (OSA_MARKET_READER=off) every call
    goes to yfinance.

      history       reader `bars SYMBOL PERIOD INTERVAL`, 60 s for both children (the reader 40 % when yfinance follows)
      history_day   reader `day SYMBOL DAY INTERVAL`, one 60 s budget for both
      history_many  the reader a symbol at a time in one 60 s budget (PROD driver yahoo_fill), yfinance's bulk
                    download for the rest (free mode: yfinance first, the reader for what it lacks); start= requests
                    go to yfinance alone
      ticker        yfinance (info / news / option chains; the level map asks the reader's news_options itself);
                    with info_mode 'engine_info' (the core engine feeder, osa_prod's osa_market_feed info_of) its .info
                    is the reader's `engine_info SYMBOL` first, yfinance's Ticker.info the backup (the same fields),
                    the required keys the first answer lacks once from the other
    A bar with a null / NaN price is dropped and a null volume is 0."""

    LIMIT = 60.0
    BARS_EACH = 30.0

    INFO_LIMIT = 30.0

    def __init__(self, yahoo, reader=None, info_mode: str = ''):
        self.yahoo = yahoo
        self._reader = reader                   # tests: a fake run_reader
        self.info_mode = info_mode              # '' (yfinance's info) or 'engine_info'

    def __getattr__(self, name):
        return getattr(self.yahoo, name)

    def ticker(self, symbol: str):
        t = self.yahoo.ticker(symbol)
        return ReaderInfoTicker(t, symbol, self.info_mode, self._reader, self.INFO_LIMIT) if self.info_mode else t

    @staticmethod
    def frame(doc: dict, interval: str, prepost: bool) -> pd.DataFrame:
        from .. import market_reader as MR
        rows = MR.clean_rows(doc.get('bars'))
        if not rows:
            return pd.DataFrame()
        recs = [{'t': pd.Timestamp(int(r[0]), unit='s', tz='UTC'), 'o': r[1], 'h': r[2], 'l': r[3], 'c': r[4],
                 'v': r[5]} for r in rows]
        daily = interval.endswith(('d', 'wk', 'mo'))
        df = to_frame(recs, '1d' if daily else '5m', prepost)
        return _tag(df, str(doc.get('source') or 'osa_market_reader'))

    @staticmethod
    def _yf(fetch, box: dict):
        """The yfinance side of market_reader.run: an empty frame is a DataError (the backup is asked)."""
        def go(args, limit):
            from .. import market_reader as MR
            df = fetch()
            if df is None or getattr(df, 'empty', True):
                box['empty'] = df
                raise MR.ChildError('DataError', 'no bars from yfinance')
            return {'_frame': df, 'source': 'yfinance'}
        return go

    def _route(self, args, limit, fetch, interval, prepost):
        from .. import market_reader as MR
        box: dict = {}
        try:
            doc = MR.run(args, limit, yfinance=self._yf(fetch, box), reader=self._reader)
        except MR.ChildError as e:
            if box.get('empty') is not None:    # yfinance answered empty: the caller gets that, as before
                return box['empty']
            raise DataError(f"{args[1] if len(args) > 1 else ''}: {e}") from None
        if '_frame' in doc:
            return doc['_frame']
        return self.frame(doc, interval, prepost)

    def history(self, symbol: str, period: str, interval: str, prepost: bool = False) -> pd.DataFrame:
        from .. import market_reader as MR
        if not MR.is_ticker(symbol):
            return self.yahoo.history(symbol, period, interval, prepost=prepost)
        return self._route(['bars', symbol, period, interval], self.LIMIT,
                           lambda: self.yahoo.history(symbol, period, interval, prepost=prepost), interval, prepost)

    def history_day(self, symbol: str, day, interval: str = '5m') -> pd.DataFrame:
        from .. import market_reader as MR
        day = datetime.date.fromisoformat(str(day)[:10]) if not isinstance(day, datetime.date) else day
        if not MR.is_ticker(symbol):
            raise DataError(f"{symbol!r}: not a ticker")
        return self._route(['day', symbol, day.isoformat(), interval], self.LIMIT,
                           lambda: self.yahoo.history_day(symbol, day, interval), interval, True)

    def _reader_many(self, symbols, period, interval, prepost) -> dict:
        from .. import market_reader as MR
        out, t0 = {}, time.monotonic()
        run_reader = self._reader or MR.run_reader
        for s in symbols:
            left = self.LIMIT - (time.monotonic() - t0)
            if left < 5:
                log.warning("reader bars: out of time, %d symbols left to yfinance", len(symbols) - len(out))
                break
            if not MR.is_ticker(s):
                continue
            try:
                df = self.frame(run_reader(['bars', s, period, interval], min(self.BARS_EACH, left)), interval, prepost)
            except MR.ChildError as e:
                log.info("reader bars %s %s %s: %s", s, period, interval, e)
                if MR.pausing_error(e) and not os.environ.get('OSA_YAHOO_CHILD_SOURCE'):
                    MR.set_reader_paused(True)
                    break
                continue
            if not df.empty:
                out[s] = df
        return out

    def history_many(self, symbols: list[str], period: str | None = None, interval: str = '1d', start=None,
                     chunk: int = 40, prepost: bool = False) -> dict[str, pd.DataFrame]:
        from .. import market_reader as MR
        kw = {'start': start} if start is not None else {'period': period}
        order = MR.source_order()
        no_reader = not (self._reader or MR.reader_available())
        if start is not None or not period or no_reader or order == ['yfinance']:
            return self.yahoo.history_many(symbols, interval=interval, chunk=chunk, prepost=prepost, **kw)
        if order[0] == 'reader':
            out = self._reader_many(symbols, period, interval, prepost)
            if out and MR.reader_paused():
                MR.set_reader_paused(False)
            rest = [s for s in symbols if s not in out]
            if rest and 'yfinance' in order:
                out.update(self.yahoo.history_many(rest, interval=interval, chunk=chunk, prepost=prepost, **kw))
            return out
        out = dict(self.yahoo.history_many(symbols, interval=interval, chunk=chunk, prepost=prepost, **kw))
        rest = [s for s in symbols if s not in out or out[s] is None or out[s].empty]
        if rest:
            out.update(self._reader_many(rest, period, interval, prepost))
        return out


def make_provider(retries: int = 3, wait: float = 2.0, timeout: int = 30, request_delay: float = 2.0):
    """The OSA market data provider, by the data feeds switch (market_reader.mode: $OSA_DATA/flags/data_feeds):

      paid  Alpaca SIP first; its backup is the market reader (alpaca_reader.py), then yfinance
      free  yfinance first (the market reader with Alpaca IEX as its backup), then Alpaca IEX

    OSA_MARKET_DATA=yahoo: the Yahoo side alone (reader / yfinance in the switch's order, as PROD's yahoo_child).
    Same arguments as YahooProvider (they apply to the yfinance side)."""
    from .. import market_reader as MR
    yahoo = ReaderFirstYahoo(YahooProvider(retries=retries, wait=wait, timeout=timeout, request_delay=request_delay))
    if market_data_mode() == 'yahoo':
        return yahoo
    if MR.mode() == 'free':
        return AlpacaFirstProvider(yahoo, feed='iex', yahoo_first=True)
    return AlpacaFirstProvider(yahoo)


__all__ = ['AlpacaFirstProvider', 'DataError', 'ReaderFirstYahoo', 'make_provider', 'market_data_mode', 'period_start', 'to_frame',
           'session_resample', 'alpaca_symbol']
