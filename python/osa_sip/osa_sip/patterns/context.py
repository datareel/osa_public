# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The context of every bar, so each detection carries what was true when it fired (the learner's features):
session phase, session VWAP and the distance to it, EMA 9 / 20 trend, RSI 14, ATR 14 as a percent of price,
relative volume (bar volume / the 20 bars before), the day's gap and change against the prior close, and the
distance to the high / low of day. Computed once per frame; nothing reads a later bar.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

PRE_START, REG_START, REG_END, POST_END = 240, 570, 960, 1200      # 4:00, 9:30, 16:00, 20:00 ET (minutes)


def phase_of(minute: int) -> str:
    if minute < PRE_START or minute >= POST_END:
        return 'overnight'
    if minute < REG_START:
        return 'pre'
    if minute < REG_END:
        return 'regular'
    return 'post'


def minutes(index) -> np.ndarray:
    return np.asarray(index.hour * 60 + index.minute)


def frame_context(df: pd.DataFrame, intraday: bool, prev_close: float | None = None) -> pd.DataFrame:
    """A frame aligned with df: Phase, VWAP, VWAP_Dist, EMA_9, EMA_20, Trend, RSI_14, ATR, ATR_Pct, RVol,
    Day_Chg, Gap, HOD, LOD, From_HOD, From_LOD, Bar_Min."""
    o, h, l, c = (df[k].astype(float) for k in ('Open', 'High', 'Low', 'Close'))
    v = df['Volume'].astype(float) if 'Volume' in df else pd.Series(0.0, index=df.index)
    ctx = pd.DataFrame(index=df.index)
    ema9 = c.ewm(span=9, adjust=False).mean()
    ema20 = c.ewm(span=20, adjust=False).mean()
    ctx['EMA_9'] = ema9
    ctx['EMA_20'] = ema20
    ctx['Trend'] = np.sign(ema9 - ema20).astype(int) * ((c - ema20).abs() > 0).astype(int)
    delta = c.diff()
    gain = delta.clip(lower=0).ewm(alpha=1 / 14, adjust=False).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1 / 14, adjust=False).mean()
    with np.errstate(divide='ignore', invalid='ignore'):
        rsi = 100 - 100 / (1 + gain / loss.replace(0, np.nan))
    ctx['RSI_14'] = rsi.where(loss != 0, 100.0)
    tr = pd.concat([h - l, (h - c.shift()).abs(), (l - c.shift()).abs()], axis=1).max(axis=1)
    atr = tr.ewm(alpha=1 / 14, adjust=False).mean()
    ctx['ATR'] = atr
    ctx['ATR_Pct'] = atr / c * 100
    avg_v = v.rolling(20, min_periods=3).mean().shift(1)
    ctx['RVol'] = (v / avg_v.replace(0, np.nan))
    typical = (h + l + c) / 3
    if intraday:
        m = minutes(df.index)
        ctx['Bar_Min'] = m
        ctx['Phase'] = [phase_of(x) for x in m]
        day_part = (m >= PRE_START) & (m < POST_END)                  # VWAP and HOD/LOD from 4:00
        dates = df.index.normalize()
        pv = (typical * v).where(day_part, 0.0).groupby(dates).cumsum()
        vv = v.where(day_part, 0.0).groupby(dates).cumsum()
        ctx['VWAP'] = (pv / vv.replace(0, np.nan)).where(day_part)
        ctx['HOD'] = h.where(day_part).groupby(dates).cummax()
        ctx['LOD'] = l.where(day_part).groupby(dates).cummin()
    else:
        ctx['Bar_Min'] = 0
        ctx['Phase'] = 'daily'
        ctx['VWAP'] = (typical * v).rolling(20, min_periods=1).sum() / v.rolling(20, min_periods=1).sum().replace(0, np.nan)
        ctx['HOD'] = h.rolling(20, min_periods=1).max()
        ctx['LOD'] = l.rolling(20, min_periods=1).min()
    ctx['VWAP_Dist'] = (c / ctx['VWAP'] - 1) * 100
    ctx['From_HOD'] = (c / ctx['HOD'] - 1) * 100
    ctx['From_LOD'] = (c / ctx['LOD'] - 1) * 100
    if intraday and prev_close and prev_close > 0:
        ctx['Day_Chg'] = (c / prev_close - 1) * 100
        # the open's gap, known only from the first regular bar on (no look-ahead for pre-market bars)
        mm = minutes(df.index)
        reg_pos = np.flatnonzero((mm >= REG_START) & (mm < REG_END))
        gap = pd.Series(np.nan, index=df.index)
        if len(reg_pos):
            gap.iloc[reg_pos[0]:] = (df['Open'].iat[reg_pos[0]] / prev_close - 1) * 100
        ctx['Gap'] = gap
    elif not intraday:
        ctx['Day_Chg'] = c.pct_change() * 100
        ctx['Gap'] = (o / c.shift() - 1) * 100
    else:
        ctx['Day_Chg'] = np.nan
        ctx['Gap'] = np.nan
    return ctx


FEATURES = ['ATR_Pct', 'RVol', 'RSI_14', 'VWAP_Dist', 'Trend', 'Day_Chg', 'Gap', 'From_HOD', 'From_LOD', 'Bar_Min']


class FeatureTable:
    """The context columns as plain arrays, so a frame's detections read their features without pandas lookups."""

    def __init__(self, ctx: pd.DataFrame):
        self.cols = {k: ctx[k].to_numpy(dtype=float) for k in FEATURES}
        self.phase = ctx['Phase'].to_numpy()

    def at(self, i: int) -> dict:
        out = {}
        for k, a in self.cols.items():
            f = a[i]
            out[k.lower()] = None if not np.isfinite(f) else round(float(f), 4)
        out['phase'] = str(self.phase[i])
        return out


def features_at(ctx: pd.DataFrame, i: int) -> dict:
    """The context of bar i as plain floats (None for missing), rounded for the JSONL."""
    return FeatureTable(ctx.iloc[[i]]).at(0)
