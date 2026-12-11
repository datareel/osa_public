# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Our own candles (personal, 2026-11-02: "we need to be able to track our own candles as well"): 1 minute bars from
Alpaca SIP for every session of a day, the overnight session included (20:00 the evening before to 4:00), kept in
patterns/candles/<day>/<SYM>_1m.csv.gz with the trade count and the bar VWAP; 5 minute and session candles are
built from them (never fetched separately, so every timeframe agrees). Session candles go into the pattern
database (kind 23). Daily bars come from the OSA market data provider (Alpaca first, Yahoo backup).

The overnight bars depend on the feed: Alpaca's 'sip' feed carries the few overnight prints the exchanges
report; OSA_PATTERN_FEED=boats (or overnight) asks Alpaca for the Blue Ocean overnight feed where the plan
includes it. Prices are raw (not split adjusted) for the day's own candles.
"""

from __future__ import annotations

import datetime
import logging
import os
import sys
from pathlib import Path

import numpy as np
import pandas as pd

from . import store
from .context import PRE_START, REG_START, REG_END, POST_END

log = logging.getLogger(__name__)
ET = 'America/New_York'
_PY = Path(__file__).resolve().parents[3]
COLUMNS = ['Open', 'High', 'Low', 'Close', 'Volume', 'Trades', 'VWAP']
SESSIONS = (('overnight', None, PRE_START), ('pre', PRE_START, REG_START), ('regular', REG_START, REG_END),
            ('post', REG_END, POST_END), ('day', PRE_START, POST_END))


def _bars_module():
    if str(_PY / 'osa_news') not in sys.path:
        sys.path.insert(0, str(_PY / 'osa_news'))
    from osa_news import bars
    return bars


def _window(day: datetime.date):
    start = pd.Timestamp(datetime.datetime.combine(day - datetime.timedelta(days=1), datetime.time(20, 0)), tz=ET)
    end = pd.Timestamp(datetime.datetime.combine(day, datetime.time(20, 0)), tz=ET)
    return start.to_pydatetime(), end.to_pydatetime()


def rows_to_frame(rows: list) -> pd.DataFrame:
    if not rows:
        return pd.DataFrame(columns=COLUMNS)
    t = pd.to_datetime([r['t'] for r in rows], utc=True).tz_convert(ET)
    df = pd.DataFrame({'Open': [float(r['o']) for r in rows], 'High': [float(r['h']) for r in rows],
                       'Low': [float(r['l']) for r in rows], 'Close': [float(r['c']) for r in rows],
                       'Volume': [float(r.get('v') or 0) for r in rows], 'Trades': [float(r.get('n') or 0) for r in rows],
                       'VWAP': [float(r.get('vw') or r['c']) for r in rows]}, index=t)
    df.index.name = 'Datetime'
    return df[~df.index.duplicated(keep='last')].sort_index()


def cache_path(day: datetime.date, symbol: str, data_dir=None) -> Path:
    safe = symbol.replace('/', '_').replace('^', '_')
    return store.root(data_dir) / 'candles' / day.isoformat() / f'{safe}_1m.csv.gz'


def read_cached(day: datetime.date, symbol: str, data_dir=None) -> pd.DataFrame | None:
    path = cache_path(day, symbol, data_dir)
    if not path.exists():
        return None
    df = pd.read_csv(path, index_col=0)
    df.index = pd.to_datetime(df.index, utc=True).tz_convert(ET)
    df.index.name = 'Datetime'
    return df


def write_cached(day: datetime.date, symbol: str, df: pd.DataFrame, data_dir=None) -> None:
    path = cache_path(day, symbol, data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + '.tmp')
    df.to_csv(tmp, compression='gzip', float_format='%.6g')
    os.replace(tmp, path)


def day_finished(day: datetime.date, now: datetime.datetime | None = None) -> bool:
    """True once the day's window (to 20:00 ET) has closed: earlier days, or today after 20:00 ET. The nightly
    collect runs at 20:25 ET for today, so a plain day < today test never cached the 1 minute candles."""
    now = now or datetime.datetime.now(datetime.timezone.utc)
    now_et = pd.Timestamp(now).tz_convert(ET) if pd.Timestamp(now).tzinfo else pd.Timestamp(now, tz=ET)
    return day < now_et.date() or (day == now_et.date() and now_et.time() >= datetime.time(20, 0))


def minute_bars(symbols: list[str], day: datetime.date, provider=None, data_dir=None, refresh: bool = False,
                fetch=None, now: datetime.datetime | None = None) -> dict[str, pd.DataFrame]:
    """{symbol: 1 minute frame} for the day (20:00 the evening before to 20:00), our cached candles first.
    fetch(symbols, start, end) -> {symbol: rows} replaces the Alpaca call (tests); now overrides the clock (tests).
    The cache is written once the day is finished (day_finished), so the 20:25 nightly run keeps today's candles."""
    finished = day_finished(day, now)
    out, need = {}, []
    for s in dict.fromkeys(symbols):
        df = None if refresh else read_cached(day, s, data_dir)
        if df is not None and (finished or not df.empty):
            out[s] = df
        else:
            need.append(s)
    if not need:
        return out
    start, end = _window(day)
    got: dict = {}
    try:
        if fetch is None:
            B = _bars_module()
            feed = os.environ.get('OSA_PATTERN_FEED', 'sip')
            for i in range(0, len(need), 50):
                got.update(B.alpaca_bars_many([s.replace('-', '.') for s in need[i:i + 50]], start, end, feed=feed,
                                              timeout=30, timeframe='1Min', adjustment='raw'))
            got = {k.replace('.', '-'): v for k, v in got.items()}
        else:
            got = fetch(need, start, end)
    except Exception as error:          # noqa: BLE001 - Alpaca refused or failed: the provider's backup answers
        log.warning("Alpaca 1 minute bars for %s failed: %s", day, str(error)[:160])
    for s in need:
        df = rows_to_frame(got.get(s) or [])
        if df.empty and provider is not None:
            try:
                y = provider.history_day(s, day, interval='1m')
                if y is not None and not y.empty:
                    df = y[['Open', 'High', 'Low', 'Close', 'Volume']].astype(float).assign(Trades=np.nan, VWAP=np.nan)
                    df.index = df.index.tz_convert(ET) if df.index.tz is not None else df.index.tz_localize(ET)
            except Exception as error:   # noqa: BLE001
                log.info("%s %s 1m backup failed: %s", s, day, error)
        if not df.empty and finished:
            write_cached(day, s, df, data_dir)
        out[s] = df
    return out


def resample(df: pd.DataFrame, minutes: int) -> pd.DataFrame:
    """N minute candles from 1 minute ones on the clock grid (9:30, 4:00, 16:00, 20:00 all fall on it for N <= 30
    dividing 30), so no candle crosses a session edge."""
    if df is None or df.empty:
        return df
    g = df.groupby(df.index.floor(f'{minutes}min'))
    out = pd.DataFrame({'Open': g['Open'].first(), 'High': g['High'].max(), 'Low': g['Low'].min(),
                        'Close': g['Close'].last(), 'Volume': g['Volume'].sum()})
    if 'Trades' in df:
        out['Trades'] = g['Trades'].sum()
    if 'VWAP' in df:
        pv = (df['VWAP'] * df['Volume']).groupby(df.index.floor(f'{minutes}min')).sum()
        out['VWAP'] = pv / out['Volume'].replace(0, np.nan)
    out.index.name = 'Datetime'
    return out


def _shape(o, h, l, c) -> str:
    rng = h - l
    if rng <= 0:
        return 'flat'
    body = abs(c - o)
    up, lo = h - max(o, c), min(o, c) - l
    if body <= 0.1 * rng:
        if lo >= 0.6 * rng:
            return 'dragonfly_doji'
        if up >= 0.6 * rng:
            return 'gravestone_doji'
        return 'doji'
    if body >= 0.9 * rng:
        return 'bull_marubozu' if c > o else 'bear_marubozu'
    if lo >= 2 * body and up <= 0.15 * rng:
        return 'hammer_shape'
    if up >= 2 * body and lo <= 0.15 * rng:
        return 'inverted_hammer_shape'
    if body <= 0.3 * rng:
        return 'spinning_top'
    return 'bull' if c > o else 'bear'


def session_candles(df: pd.DataFrame, ticker: str, day: datetime.date, prev_close: float | None = None) -> list[dict]:
    """Kind 23 records: one candle per session of the day (overnight, pre, regular, post, and the 4-20 'day')."""
    if df is None or df.empty:
        return []
    m = np.asarray(df.index.hour * 60 + df.index.minute)
    d = np.asarray(df.index.date)
    out = []
    for name, lo, hi in SESSIONS:
        if name == 'overnight':
            sel = (d < day) & (m >= POST_END) | (d == day) & (m < PRE_START)
        else:
            sel = (d == day) & (m >= lo) & (m < hi)
        part = df[sel]
        if part.empty:
            continue
        o, h, l, c = (float(part['Open'].iat[0]), float(part['High'].max()), float(part['Low'].min()),
                      float(part['Close'].iat[-1]))
        v = float(part['Volume'].sum())
        vw = float((part['VWAP'] * part['Volume']).sum() / v) if 'VWAP' in part and v > 0 and part['VWAP'].notna().all() else None
        rec = {'type': 'candle', 'key': f'candle:{day.isoformat()}:{ticker}:{name}', 'day': day.isoformat(),
               'ticker': ticker, 'tf': 'session', 'session': name, 'time': part.index[0].isoformat(),
               'end': part.index[-1].isoformat(), 'open': o, 'high': h, 'low': l, 'close': c, 'volume': v,
               'trades': float(part['Trades'].sum()) if 'Trades' in part and part['Trades'].notna().any() else None,
               'vwap': None if vw is None else round(vw, 6), 'bars': int(len(part)),
               'range_pct': round((h / l - 1) * 100, 3) if l > 0 else None,
               'chg_pct': round((c / prev_close - 1) * 100, 3) if prev_close else None,
               'shape': _shape(o, h, l, c), 'source': 'osa'}
        out.append(rec)
    return out


def daily_bars(symbols: list[str], last_day: datetime.date, provider=None, days_back: int = 400) -> dict[str, pd.DataFrame]:
    """{symbol: daily frame} through last_day (split adjusted), from the provider (Alpaca first, Yahoo backup).
    OSA_PATTERN_DAILY_FILE (tests): a recorded JSON file {symbol: [[YYYY-MM-DD, open, high, low, close, volume], ...]}
    is read instead (no provider, no network); the same window is kept."""
    start = last_day - datetime.timedelta(days=days_back)
    recorded = os.environ.get('OSA_PATTERN_DAILY_FILE')
    if recorded:
        import json
        with open(recorded, encoding='utf-8') as fh:
            doc = json.load(fh)
        got = {}
        for s in dict.fromkeys(symbols):
            rows = [r for r in doc.get(s) or [] if r[0] >= start.isoformat()]
            if rows:
                got[s] = pd.DataFrame([r[1:6] for r in rows], columns=['Open', 'High', 'Low', 'Close', 'Volume'],
                                      index=pd.DatetimeIndex([r[0] for r in rows]))
    else:
        got = None
    if got is None and provider is None:
        from ..marketdata import make_provider
        provider = make_provider()
    if got is None:
        try:
            got = provider.history_many(list(symbols), interval='1d', start=start)
        except TypeError:
            got = provider.history_many(list(symbols), period='2y', interval='1d')
    out = {}
    for s, df in (got or {}).items():
        if df is None or df.empty:
            continue
        df = df[['Open', 'High', 'Low', 'Close', 'Volume']].astype(float)
        out[s] = df[df.index.date <= last_day + datetime.timedelta(days=14)]
    return out
