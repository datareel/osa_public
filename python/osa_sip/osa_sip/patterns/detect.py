# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Runs every detector on one ticker's bars at one timeframe and makes the pattern database's detection
records (kind 21). Records are flat and typed so the learner reads them as features without detecting again:

  key          det:<day>:<ticker>:<tf>:<HHMM>:<pattern>   (unique; the ingest adds a key once)
  day, ticker, tf ('1m' | '5m' | '1d'), time (bar start, ET ISO), pattern, pattern_id, family, direction,
  source ('osa' | 'finviz'), price (close), level (what broke), stop (invalidation), target (measured move),
  strength 0-1 (relative volume and range against the bars before), features (context.FEATURES at the bar)

Candles fire on every bar of the frame; setups only on intraday frames; chart patterns on all.
"""

from __future__ import annotations

import datetime

import numpy as np
import pandas as pd

from . import candles, catalog, chart, setups
from .context import POST_END, PRE_START, FeatureTable, frame_context, minutes

DETECTOR_VERSION = 1
PATTERN_IDS = {p.name: i + 1 for i, p in enumerate(catalog.PATTERNS)}


def _num(x):
    try:
        f = float(x)
    except (TypeError, ValueError):
        return None
    return round(f, 6) if np.isfinite(f) else None


def _strength(rvol_a: np.ndarray, rng_a: np.ndarray, i: int) -> float:
    rvol = rvol_a[i]
    rng = rng_a[i]
    avg = rng_a[max(0, i - 10):i].mean() if i else np.nan
    a = min(float(rvol), 5) / 5 if np.isfinite(rvol) else 0.0
    b = min(float(rng / avg), 3) / 3 if avg and np.isfinite(avg) and avg > 0 else 0.0
    return round(0.5 * a + 0.5 * b, 3)


def tf_minutes(tf: str) -> int:
    return {'1m': 1, '5m': 5, '15m': 15, '30m': 30, '1h': 60, '1d': 390}.get(tf, 1)


def detect_frame(df: pd.DataFrame, ticker: str, tf: str, day: datetime.date | None = None,
                 prev_close: float | None = None, prev_high: float | None = None, prev_low: float | None = None,
                 only_day: bool = True, families=('candle', 'chart', 'setup'), emit_from_index: int = 0) -> list[dict]:
    """Detection records for one frame. Intraday: df holds one day's bars (overnight / earlier bars allowed as
    warm-up); only bars of `day` between 4:00 and 20:00 are emitted when only_day. Daily: the bars up to and
    including `day`; only `day`'s bar is emitted when only_day (all bars from emit_from_index otherwise)."""
    if df is None or df.empty:
        return []
    df = df[['Open', 'High', 'Low', 'Close', 'Volume']].astype(float).dropna(subset=['Open', 'High', 'Low', 'Close'])
    intraday = tf != '1d'
    ctx = frame_context(df, intraday, prev_close)
    n = len(df)
    if intraday:
        m = minutes(df.index)
        emit = (m >= PRE_START) & (m < POST_END)
        if day is not None and only_day:
            emit &= np.asarray(df.index.date == day)
    else:
        emit = np.zeros(n, dtype=bool)
        if day is not None and only_day:
            emit |= np.asarray([d.date() == day for d in df.index])
        else:
            emit[emit_from_index:] = True
    if not emit.any():
        return []
    found: list[tuple[int, str, float, float, float]] = []
    if 'candle' in families:
        for name, mask in candles.detect(df).items():
            for i in np.flatnonzero(mask & emit):
                lo, hi = float(df['Low'].iat[i]), float(df['High'].iat[i])
                d = catalog.direction(name)
                found.append((int(i), name, hi if d >= 0 else lo, lo if d >= 0 else hi, float('nan')))
    if 'setup' in families and intraday:
        for hit in setups.detect(df, ctx, tf_minutes(tf), prev_close, prev_high, prev_low):
            if emit[hit.i]:
                found.append(tuple(hit))
    if 'chart' in families:
        first = int(np.flatnonzero(emit)[0])
        for hit in chart.detect(df, ctx, tf, emit_from=first):
            if emit[hit.i]:
                found.append(tuple(hit))
    out = []
    feats = FeatureTable(ctx)
    rvol_a = ctx['RVol'].to_numpy(dtype=float)
    rng_a = (df['High'] - df['Low']).to_numpy(dtype=float)
    close = df['Close'].to_numpy(dtype=float)
    index = df.index
    for i, name, level, stop, target in sorted(found, key=lambda x: (x[0], x[1])):
        p = catalog.get(name)
        ts = index[i]
        when = ts.isoformat()
        stamp = ts.strftime('%H%M') if intraday else ts.strftime('%Y%m%d')
        dday = ts.date().isoformat()
        out.append({
            'type': 'detection',
            'key': f'det:{dday}:{ticker}:{tf}:{stamp}:{name}',
            'day': dday, 'ticker': ticker, 'tf': tf, 'time': when, 'bar': int(i),
            'pattern': name, 'pattern_id': PATTERN_IDS[name], 'family': p.family, 'direction': p.direction,
            'source': 'osa', 'price': _num(close[i]), 'level': _num(level), 'stop': _num(stop),
            'target': _num(target), 'strength': _strength(rvol_a, rng_a, i), 'features': feats.at(i),
            'detector_version': DETECTOR_VERSION, 'catalog_version': catalog.CATALOG_VERSION,
        })
    return out


def recent(records: list[dict], last_bars: int, n_bars: int) -> list[dict]:
    """The records on the last `last_bars` bars of a frame of n_bars."""
    return [r for r in records if r.get('bar', -1) >= n_bars - last_bars]
