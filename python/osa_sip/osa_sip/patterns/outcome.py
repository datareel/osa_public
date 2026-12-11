# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Labels: what price did after a detection. Entry = the close of the detection bar (the pattern is known then).
For a bullish (or neutral) pattern: did price reach +3 / +5 / +7% before -3 / -5 / -10%; for a bearish one the
mirror (a fall of 3 / 5 / 7% before a rise of 3 / 5 / 10%: what an exit or short signal promises). A bar that
touches both the target and the stop counts as the stop (we can't know which came first). The horizon is the
rest of the trading day to 20:00 for 1 and 5 minute bars, the next 5 sessions for daily bars.

Also kept: the most the trade went for (MFE) and against (MAE) in percent, the return at the horizon and after
5 / 15 / 30 / 60 minutes (1 / 3 / 5 / 10 bars on daily), minutes to each target, and whether the target came
before the pattern's own stop (its invalidation price).
"""

from __future__ import annotations

import numpy as np
import pandas as pd

TARGETS = (3, 5, 7)
STOPS = (3, 5, 10)
PAIRS = [f't{t}_s{s}' for t in TARGETS for s in STOPS]


def _first(mask: np.ndarray) -> int:
    idx = np.flatnonzero(mask)
    return int(idx[0]) if len(idx) else -1


def label(df: pd.DataFrame, i: int, direction: int, horizon_end: int, pattern_stop: float | None = None,
          bar_minutes: int = 1) -> dict | None:
    """Labels for an entry at the close of bar i, judged on bars i+1 .. horizon_end-1. None without later bars."""
    entry = float(df['Close'].iat[i])
    if not np.isfinite(entry) or entry <= 0 or i + 1 >= horizon_end:
        return None
    h = df['High'].to_numpy(float)[i + 1:horizon_end]
    l = df['Low'].to_numpy(float)[i + 1:horizon_end]
    c = df['Close'].to_numpy(float)[i + 1:horizon_end]
    sign = -1 if direction < 0 else 1
    fav = (h / entry - 1) * 100 if sign > 0 else (1 - l / entry) * 100        # favourable excursion per bar
    adv = (1 - l / entry) * 100 if sign > 0 else (h / entry - 1) * 100        # adverse excursion per bar
    out = {'entry': round(entry, 6), 'bars': len(h), 'side': 'long' if sign > 0 else 'short'}
    labels = {}
    first_t = {}
    for t in TARGETS:
        first_t[t] = _first(fav >= t)
    for t in TARGETS:
        for s in STOPS:
            ti, si = first_t[t], _first(adv >= s)
            if ti < 0 and si < 0:
                labels[f't{t}_s{s}'] = 0
            elif si >= 0 and (ti < 0 or si <= ti):
                labels[f't{t}_s{s}'] = -1
            else:
                labels[f't{t}_s{s}'] = 1
    out['labels'] = labels
    out['mfe_pct'] = round(float(np.nanmax(fav)), 3)
    out['mae_pct'] = round(float(np.nanmax(adv)), 3)
    out['ret_end_pct'] = round(float(sign * (c[-1] / entry - 1) * 100), 3)
    steps = (1, 3, 5, 10) if bar_minutes >= 390 else tuple(max(1, m // bar_minutes) for m in (5, 15, 30, 60))
    for name, k in zip(('ret_5', 'ret_15', 'ret_30', 'ret_60'), steps):
        out[name] = round(float(sign * (c[k - 1] / entry - 1) * 100), 3) if k <= len(c) else None
    for t in TARGETS:
        out[f'min_to_t{t}'] = (first_t[t] + 1) * bar_minutes if first_t[t] >= 0 else None
    if pattern_stop is not None and np.isfinite(pattern_stop) and pattern_stop > 0:
        stop_dist = sign * (entry - pattern_stop) / entry * 100
        if stop_dist > 0:
            si = _first(adv >= stop_dist)
            ti = first_t[5]
            out['pstop_pct'] = round(stop_dist, 3)
            out['t5_pstop'] = 0 if (ti < 0 and si < 0) else (-1 if si >= 0 and (ti < 0 or si <= ti) else 1)
    return out


def expectancy(lbl: int, target: float, stop: float, ret_end: float) -> float:
    """The % a trade made under a pair: +target on a win, -stop on a loss, the horizon return otherwise."""
    if lbl > 0:
        return target
    if lbl < 0:
        return -stop
    return ret_end
