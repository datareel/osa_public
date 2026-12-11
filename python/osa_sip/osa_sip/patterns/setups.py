# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Intraday setups on one day's bars (1 or 5 minute, 4:00-20:00 ET, overnight bars before 4:00 allowed as warm-up):
bull / bear flags and pennants, micro pullbacks, VWAP reclaim / rejection / bounce, red to green and green to
red, gap and go / gap fade, pre-market high and prior day high breaks, HOD / LOD breaks, opening range breaks,
volume surges, bottom / top reversals, EMA 9 / 20 pullbacks and the EMA 9 loss, support bounces and resistance
rejections (prior day high / low, pre-market high / low, whole and half dollars). The definitions are the
common day trading ones (moving average trend, VWAP trade, opening range breakout, red to green, reversals,
support / resistance, bull flag momentum).

detect() returns Hit tuples: the bar that completes the setup (known at its close), the level it broke, the
price that would prove it wrong (stop hint) and a measured-move target hint where the setup has one.
"""

from __future__ import annotations

from typing import NamedTuple

import numpy as np
import pandas as pd

from .context import PRE_START, REG_END, REG_START, POST_END, minutes


class Hit(NamedTuple):
    i: int
    name: str
    level: float
    stop: float
    target: float


def _first_index(mask: np.ndarray, start: int = 0) -> int:
    idx = np.flatnonzero(mask[start:])
    return int(idx[0]) + start if len(idx) else -1


def detect(df: pd.DataFrame, ctx: pd.DataFrame, bar_minutes: int, prev_close: float | None = None,
           prev_high: float | None = None, prev_low: float | None = None) -> list[Hit]:
    n = len(df)
    if n < 3:
        return []
    o = df['Open'].to_numpy(float)
    h = df['High'].to_numpy(float)
    l = df['Low'].to_numpy(float)
    c = df['Close'].to_numpy(float)
    v = df['Volume'].to_numpy(float)
    m = minutes(df.index)
    vwap = ctx['VWAP'].to_numpy(float)
    ema9 = ctx['EMA_9'].to_numpy(float)
    ema20 = ctx['EMA_20'].to_numpy(float)
    rsi = ctx['RSI_14'].to_numpy(float)
    atr = ctx['ATR'].to_numpy(float)
    hits: list[Hit] = []
    day = (m >= PRE_START) & (m < POST_END)
    reg = (m >= REG_START) & (m < REG_END)
    pre = (m >= PRE_START) & (m < REG_START)
    green = c > o
    red = c < o
    rng = h - l
    avg_v = pd.Series(v).rolling(20, min_periods=3).mean().shift(1).to_numpy()
    k10 = max(2, int(round(10 / max(bar_minutes, 1) ** 0.5)))        # "held 10 bars" on 1m, ~4-5 on 5m
    k5 = max(2, k10 // 2)

    def add(i, name, level, stop, target=float('nan')):
        hits.append(Hit(int(i), name, float(level), float(stop), float(target)))

    # ---- VWAP reclaim / rejection / bounce
    below = np.nan_to_num(c < vwap)
    above = np.nan_to_num(c > vwap)
    for i in range(k5 + 1, n):
        if not day[i] or not np.isfinite(vwap[i]):
            continue
        if above[i] and below[i - k5:i].all():
            add(i, 'vwap_reclaim', vwap[i], min(l[i - k5:i + 1]), c[i] + 2 * (c[i] - vwap[i]) + atr[i])
        if below[i] and above[i - k5:i].all():
            add(i, 'vwap_rejection', vwap[i], max(h[i - k5:i + 1]))
        if above[i - 2] and above[i - 1] and green[i] and l[i] <= vwap[i] * 1.002 and c[i] > vwap[i]:
            add(i, 'vwap_bounce', vwap[i], min(l[i], vwap[i] * 0.99))

    # ---- red to green / green to red (regular session, against the prior close)
    if prev_close and prev_close > 0:
        r2g = g2r = False
        for i in range(1, n):
            if not reg[i]:
                continue
            if not r2g and c[i - 1] < prev_close <= c[i] and c[i] > prev_close:
                r2g = True
                add(i, 'red_to_green', prev_close, min(l[i], np.nanmin(l[reg & (np.arange(n) <= i)])))
            if not g2r and c[i - 1] > prev_close >= c[i] and c[i] < prev_close:
                g2r = True
                add(i, 'green_to_red', prev_close, max(h[i], np.nanmax(h[reg & (np.arange(n) <= i)])))

    # ---- pre-market high / gap and go / gap fade / opening range / prior day high
    first_reg = _first_index(reg)
    if first_reg >= 0:
        pmh = np.nanmax(h[pre]) if pre.any() else np.nan
        pml = np.nanmin(l[pre]) if pre.any() else np.nan
        gap = (o[first_reg] / prev_close - 1) * 100 if prev_close else np.nan
        if np.isfinite(pmh):
            for i in range(first_reg, n):
                if reg[i] and c[i] > pmh:
                    add(i, 'premarket_high_break', pmh, max(l[i], pmh - 2 * atr[i]))
                    if np.isfinite(gap) and gap >= 4 and m[i] < REG_START + 30:
                        add(i, 'gap_and_go', pmh, np.nanmin(l[first_reg:i + 1]))
                    break
        or_end = REG_START + 15
        orb = reg & (m < or_end)
        if orb.any():
            orh, orl = np.nanmax(h[orb]), np.nanmin(l[orb])
            up = down = False
            for i in range(n):
                if not reg[i] or m[i] < or_end:
                    continue
                if not up and c[i] > orh:
                    up = True
                    add(i, 'orb_break_up', orh, orl, orh + (orh - orl))
                if not down and c[i] < orl:
                    down = True
                    add(i, 'orb_break_down', orl, orh, orl - (orh - orl))
            if np.isfinite(gap) and gap >= 4:
                five = reg & (m < REG_START + 5)
                f_low = np.nanmin(l[five]) if five.any() else orl
                for i in range(first_reg, n):
                    if m[i] >= REG_START + 30:
                        break
                    if m[i] >= REG_START + 5 and c[i] < f_low:
                        add(i, 'gap_fade', f_low, np.nanmax(h[first_reg:i + 1]))
                        break
        if prev_high:
            for i in range(n):
                if day[i] and c[i] > prev_high and (i == 0 or c[i - 1] <= prev_high):
                    add(i, 'prior_high_break', prev_high, min(l[i], prev_high * 0.98))
                    break
    else:
        pmh = pml = np.nan

    # ---- HOD / LOD breaks: a level that held k10 bars
    hod_i = lod_i = -1
    for i in range(n):
        if not day[i]:
            continue
        if hod_i < 0:
            hod_i = lod_i = i
            continue
        if c[i] > h[hod_i] and i - hod_i >= k10:
            add(i, 'hod_break', h[hod_i], max(np.nanmin(l[hod_i:i + 1]), h[hod_i] - 2 * atr[i]))
        if c[i] < l[lod_i] and i - lod_i >= k10:
            add(i, 'lod_break', l[lod_i], min(np.nanmax(h[lod_i:i + 1]), l[lod_i] + 2 * atr[i]))
        if h[i] >= h[hod_i]:
            hod_i = i
        if l[i] <= l[lod_i]:
            lod_i = i

    # ---- volume surges
    with np.errstate(invalid='ignore', divide='ignore'):
        surge = day & (v >= 5 * avg_v) & (avg_v > 0) & (rng > 0)
        for i in np.flatnonzero(surge & green & (c >= h - rng / 3)):
            add(i, 'volume_surge_up', h[i], l[i])
        for i in np.flatnonzero(surge & red & (c <= l + rng / 3)):
            add(i, 'volume_surge_down', l[i], h[i])

    # ---- flags and pennants: a pole of 3-10 bars, a flag of 3-10 bars, the close breaks the flag
    last_flag = -99
    hh = pd.Series(h).rolling(20, min_periods=1).max().shift(1).to_numpy()
    ll = pd.Series(l).rolling(20, min_periods=1).min().shift(1).to_numpy()
    for i in range(6, n):
        if not day[i] or i - last_flag < 3:
            continue
        span = hh[i] - ll[i]                   # no pole is possible without this much range in the 20 bars before
        if not (span / ll[i] >= 0.03 or span >= 3 * np.nanmin(atr[max(0, i - 20):i])):
            continue
        found = False
        a_i = atr[i - 1] if np.isfinite(atr[i - 1]) else 0.0
        for f in range(3, 11):
            fs = i - f                      # flag bars fs..i-1
            if fs < 3:
                break
            fh, fl = h[fs:i].max(), l[fs:i].min()
            bull_break = c[i] > fh and green[i]
            bear_break = c[i] < fl and red[i]
            if not (bull_break or bear_break):
                continue
            for p in range(3, 11):
                ps = fs - p                 # pole bars ps..fs-1
                if ps < 0:
                    break
                ph_seg, pl_seg = h[ps:fs], l[ps:fs]
                pl, ph = pl_seg.min(), ph_seg.max()
                move = ph - pl
                if move <= 0 or not (move / pl >= 0.03 or move >= 3 * a_i):
                    continue
                if bull_break and fh <= ph * 1.001 and fl >= ph - 0.5 * move \
                        and ph_seg.argmax() >= p - 3 and pl_seg.argmin() <= p // 2 \
                        and v[fs:i].mean() < v[ps:fs].mean():
                    half = f // 2
                    narrowing = f >= 4 and rng[fs + half:i].max() < 0.7 * rng[fs:fs + half].max()
                    add(i, 'bull_pennant' if narrowing else 'bull_flag', fh, fl, fh + move)
                    found = True
                elif bear_break and fl >= pl * 0.999 and fh <= pl + 0.5 * move \
                        and pl_seg.argmin() >= p - 3 and ph_seg.argmax() <= p // 2 \
                        and v[fs:i].mean() < v[ps:fs].mean():
                    add(i, 'bear_flag', fl, fh, fl - move)
                    found = True
                if found:
                    break
            if found:
                last_flag = i
                break

    # ---- micro pullback: strong run, 1-3 red / lower-high bars, then a close above the prior bar's high
    for i in range(8, n):
        if not day[i]:
            continue
        for k in (1, 2, 3):
            pb = slice(i - k, i)
            run_lo = np.nanmin(l[i - k - 5:i - k])
            run_hi = np.nanmax(h[i - k - 5:i - k + 0]) if i - k - 5 >= 0 else np.nan
            if not np.isfinite(run_hi) or run_hi <= run_lo:
                continue
            strong = (run_hi / run_lo - 1 >= 0.02) or (run_hi - run_lo >= 3 * atr[i])
            pulled = (h[pb] <= run_hi).all() and (red[pb] | (np.diff(np.r_[run_hi, h[pb]]) < 0)).all()
            shallow = np.nanmin(l[pb]) >= run_hi - 0.5 * (run_hi - run_lo)
            if strong and pulled and shallow and c[i] > h[i - 1] and green[i]:
                add(i, 'micro_pullback', h[i - 1], np.nanmin(l[pb]))
                break

    # ---- bottom / top reversals: 5+ bars one way, RSI extreme, an indecision bar, then the first break
    for i in range(7, n):
        if not day[i]:
            continue
        j = i - 1                            # the indecision / hammer bar
        body_j = abs(c[j] - o[j])
        indecision = rng[j] > 0 and (body_j <= 0.35 * rng[j])
        if not indecision:
            continue
        if red[j - 5:j].all() and np.nanmin(rsi[j - 5:j + 1]) < 20 and c[i] > h[j]:
            add(i, 'bottom_reversal', h[j], min(l[j], l[i]), c[i] + (np.nanmax(h[j - 5:j]) - c[i]) / 2)
        if green[j - 5:j].all() and np.nanmax(rsi[j - 5:j + 1]) > 80 and c[i] < l[j]:
            add(i, 'top_reversal', l[j], max(h[j], h[i]))

    # ---- moving average trend: pullbacks to the EMA 9 / 20, and the first close under the EMA 9
    rising = np.r_[False, ema9[1:] > ema9[:-1]]
    uptrend = (ema9 > ema20) & rising
    for i in range(10, n):
        if not day[i] or not uptrend[i - 1]:
            continue
        if green[i] and c[i] > ema9[i]:
            if l[i] <= ema9[i] and l[i] > ema20[i]:
                add(i, 'ema9_pullback', ema9[i], min(l[i], ema20[i]))
            elif l[i] <= ema20[i]:
                add(i, 'ema20_pullback', ema20[i], l[i] - 0.5 * atr[i])
        if c[i] < ema9[i] and (c[i - 10:i] > ema9[i - 10:i]).all():
            add(i, 'ema9_loss', ema9[i], h[i])

    # ---- support / resistance: prior day high / low, pre-market high / low, whole and half dollars
    levels = [x for x in (prev_high, prev_low, pmh, pml) if x and np.isfinite(x)]
    for i in range(2, n):
        if not day[i] or c[i] <= 0:
            continue
        near = 0.005 * c[i]
        half = np.round(c[i] * 2) / 2 if c[i] >= 2 else np.nan       # half dollars above $2
        lv = levels + ([half] if np.isfinite(half) else [])
        for x in lv:
            if green[i] and abs(l[i] - x) <= near and c[i] > x and l[i - 1] > x - near:
                add(i, 'support_bounce', x, min(l[i], x - near))
                break
        for x in lv:
            if red[i] and abs(h[i] - x) <= near and c[i] < x and h[i - 1] < x + near:
                add(i, 'resistance_reject', x, max(h[i], x + near))
                break
    return hits
