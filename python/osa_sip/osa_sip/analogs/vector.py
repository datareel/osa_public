# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The setup vector: what a stock's chart and context look like at the close of one 1 minute bar, as a fixed list
of numbers, so "the past setups most like this one" is a nearest neighbor search (search.py). No AI model: every
number comes from the bars and osa_sip.patterns.context.frame_context, and nothing reads a later bar.

Blocks (SPEC['blocks'], each scaled so it adds about the same to a distance whatever its length):

  shape     the last WINDOW 1 minute returns in ATR units (log return / the bar's ATR %), clipped
  volume    the last WINDOW bars' volume against the median bar volume of the day so far (log), clipped
  path      the move over the last 5 / 15 / 30 / 60 / 120 bars in ATR units, clipped
  context   distance to VWAP, to the high and low of day (ATR units), RSI, relative volume, the day's change and
            gap against the prior close, the EMA trend, time of day (sine / cosine), extension against the day's
            range so far

Changing anything here changes what the vectors mean: bump VERSION so corpus.py rebuilds the stored days.
"""

from __future__ import annotations

import math

import numpy as np
import pandas as pd

from ..patterns.context import POST_END, PRE_START, REG_END, REG_START, frame_context, minutes

VERSION = 2                      # 2: missing-value flags in the context block (a missing number is not a 0)
WINDOW = 30
PATH_STEPS = (5, 15, 30, 60, 120)
MIN_BARS = 10                    # bars of the day (from 4:00) before a vector is made
CLIP = 5.0
PHASES = ('pre', 'regular', 'post')
PHASE_CODE = {p: i for i, p in enumerate(PHASES)}

CONTEXT = ('vwap_atr', 'hod_atr', 'lod_atr', 'rsi', 'rvol', 'day_chg', 'gap', 'trend', 'tod_sin', 'tod_cos',
           'range_pos', 'no_prev_close', 'no_rsi', 'no_rvol')

SPEC = {
    'version': VERSION,
    'window': WINDOW,
    'blocks': {'shape': 1.0, 'volume': 0.6, 'path': 1.0, 'context': 1.2},
}


def dims(spec: dict | None = None) -> dict:
    spec = spec or SPEC
    w = spec['window']
    return {'shape': w, 'volume': w, 'path': len(PATH_STEPS), 'context': len(CONTEXT)}


def width(spec: dict | None = None) -> int:
    return sum(dims(spec).values())


def block_slices(spec: dict | None = None) -> dict:
    out, at = {}, 0
    for name, n in dims(spec).items():
        out[name] = slice(at, at + n)
        at += n
    return out


def _clip(a, lo=-CLIP, hi=CLIP):
    return np.clip(np.nan_to_num(np.asarray(a, dtype=float), nan=0.0, posinf=hi, neginf=lo), lo, hi)


class FrameVectors:
    """Every bar's vector for one 1 minute frame, computed once (the per-bar cost is a slice and a copy)."""

    def __init__(self, df: pd.DataFrame, prev_close: float | None = None, spec: dict | None = None,
                 ctx: pd.DataFrame | None = None):
        self.spec = spec or SPEC
        self.df = df
        self.ctx = ctx if ctx is not None else frame_context(df, intraday=True, prev_close=prev_close)
        c = df['Close'].to_numpy(float)
        v = df['Volume'].to_numpy(float) if 'Volume' in df else np.zeros(len(df))
        self.close = c
        self.minute = minutes(df.index)
        self.date = np.asarray(df.index.date)
        atr_pct = self.ctx['ATR_Pct'].to_numpy(float)
        self.atr = np.where(np.isfinite(atr_pct) & (atr_pct > 0), atr_pct / 100.0, np.nan)
        with np.errstate(divide='ignore', invalid='ignore'):
            lr = np.r_[0.0, np.diff(np.log(np.where(c > 0, c, np.nan)))]
        self.lr = np.nan_to_num(lr, nan=0.0)
        self.logc = np.log(np.where(c > 0, c, np.nan))
        self.vol = np.where(np.isfinite(v) & (v >= 0), v, 0.0)
        # the median bar volume of the day so far (from 4:00), known at each bar
        on_day = (self.minute >= PRE_START) & (self.minute < POST_END)
        self.day_start = np.zeros(len(df), dtype=int)
        self.med_vol = np.full(len(df), np.nan)
        start = None
        prev_date = None
        for i in range(len(df)):
            if self.date[i] != prev_date:
                start, prev_date = None, self.date[i]
            if on_day[i] and start is None:
                start = i
            self.day_start[i] = -1 if start is None else start
        self._on_day = on_day
        self.c_ctx = {k: self.ctx[k].to_numpy(float) for k in
                      ('VWAP_Dist', 'From_HOD', 'From_LOD', 'RSI_14', 'RVol', 'Day_Chg', 'Gap', 'Trend')}
        self.hod = self.ctx['HOD'].to_numpy(float)
        self.lod = self.ctx['LOD'].to_numpy(float)

    def phase(self, i: int) -> str:
        m = int(self.minute[i])
        if PRE_START <= m < REG_START:
            return 'pre'
        if REG_START <= m < REG_END:
            return 'regular'
        if REG_END <= m < POST_END:
            return 'post'
        return 'overnight'

    def usable(self, i: int) -> bool:
        s = self.day_start[i]
        return bool(self._on_day[i]) and s >= 0 and i - s + 1 >= MIN_BARS and np.isfinite(self.atr[i])

    def at(self, i: int) -> np.ndarray | None:
        """The vector at the close of bar i (float32, unweighted blocks scaled by weight / sqrt(length)), or
        None when the bar can't have one (outside 4:00-20:00, too few bars of the day, no ATR)."""
        if not self.usable(i):
            return None
        w = self.spec['window']
        atr = self.atr[i]
        lo = max(0, i - w + 1)
        shape = np.zeros(w)
        seg = self.lr[lo:i + 1] / atr
        shape[w - len(seg):] = seg
        s = self.day_start[i]
        day_vol = self.vol[s:i + 1]
        med = float(np.median(day_vol[day_vol > 0])) if (day_vol > 0).any() else 0.0
        volume = np.zeros(w)
        if med > 0:
            vs = np.log1p(self.vol[lo:i + 1] / med) - math.log(2.0)      # 0 at the median bar
            volume[w - len(vs):] = vs
        path = np.zeros(len(PATH_STEPS))
        for j, k in enumerate(PATH_STEPS):
            b = max(0, i - k)
            if np.isfinite(self.logc[i]) and np.isfinite(self.logc[b]):
                path[j] = (self.logc[i] - self.logc[b]) / atr / math.sqrt(k)
        cc = self.c_ctx
        rng = self.hod[i] - self.lod[i]
        tod = (self.minute[i] - PRE_START) / (POST_END - PRE_START) * 2 * math.pi
        context = np.array([
            cc['VWAP_Dist'][i] / 100 / atr / 4,
            cc['From_HOD'][i] / 100 / atr / 4,
            cc['From_LOD'][i] / 100 / atr / 4,
            (cc['RSI_14'][i] - 50) / 25 if np.isfinite(cc['RSI_14'][i]) else 0.0,
            math.log(cc['RVol'][i]) if np.isfinite(cc['RVol'][i]) and cc['RVol'][i] > 0 else 0.0,
            cc['Day_Chg'][i] / 20 if np.isfinite(cc['Day_Chg'][i]) else 0.0,
            cc['Gap'][i] / 20 if np.isfinite(cc['Gap'][i]) else 0.0,
            cc['Trend'][i] if np.isfinite(cc['Trend'][i]) else 0.0,
            math.sin(tod), math.cos(tod),
            ((self.close[i] - self.lod[i]) / rng * 2 - 1) if np.isfinite(rng) and rng > 0 else 0.0,
            # flags, so a missing value (stored as 0 above) never looks like a real 0: no prior close means no day
            # change or gap, RSI and RVol are missing early in a frame or on zero-volume stretches
            0.0 if np.isfinite(cc['Day_Chg'][i]) else 1.0,
            0.0 if np.isfinite(cc['RSI_14'][i]) else 1.0,
            0.0 if np.isfinite(cc['RVol'][i]) and cc['RVol'][i] > 0 else 1.0,
        ])
        blocks = {'shape': _clip(shape), 'volume': _clip(volume, -3, 3), 'path': _clip(path), 'context': _clip(context)}
        weights = self.spec['blocks']
        out = np.concatenate([blocks[k] * (weights[k] / math.sqrt(len(blocks[k]))) for k in dims(self.spec)])
        return out.astype(np.float32)

    def extension(self, i: int) -> dict:
        """Plain readings for reports and subsets (not part of the vector): VWAP and low-of-day distance in ATRs."""
        atr = self.atr[i]
        cc = self.c_ctx
        return {'vwap_atr': float(cc['VWAP_Dist'][i] / 100 / atr) if np.isfinite(atr) else float('nan'),
                'lod_atr': float(cc['From_LOD'][i] / 100 / atr) if np.isfinite(atr) else float('nan'),
                'day_chg': float(cc['Day_Chg'][i]) if np.isfinite(cc['Day_Chg'][i]) else float('nan')}


def vector_at(df: pd.DataFrame, i: int, prev_close: float | None = None, spec: dict | None = None):
    """One bar's vector (FrameVectors for many bars of the same frame)."""
    return FrameVectors(df, prev_close, spec).at(i)
