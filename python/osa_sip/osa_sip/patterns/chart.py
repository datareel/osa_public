# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Chart patterns on zigzag pivots: double / triple tops and bottoms, head and shoulders (and inverse),
ascending / descending / symmetric triangles, rising / falling wedges, channel breaks, cup and handle, and
ABCD both ways: the continuation (A -> B leg, C retraces 38-79% of AB, the close breaks B) and the classic
reversal at D (CD completes 1.0-1.618x AB, or 1.27-1.618x BC, and a bar turns against the leg).

Pivots: a high (or low) is confirmed once price comes back from it by the zigzag threshold, max(min_pct,
atr_mult x ATR%) at that bar; a pattern only uses pivots confirmed by the bar it fires on, and fires once per
set of pivots, so nothing looks ahead.
"""

from __future__ import annotations

from typing import NamedTuple

import numpy as np
import pandas as pd

from .setups import Hit

THRESHOLDS = {'1m': (0.8, 2.0), '5m': (1.5, 2.0), '15m': (2.0, 1.8), '1d': (4.0, 1.5)}   # (min %, ATR mult)


class Pivot(NamedTuple):
    i: int          # the bar of the extreme
    price: float
    kind: str       # 'H' or 'L'
    confirmed: int  # the bar that confirmed it


def zigzag(h: np.ndarray, l: np.ndarray, atr_pct: np.ndarray, min_pct: float, atr_mult: float) -> list[Pivot]:
    n = len(h)
    pivots: list[Pivot] = []
    if n < 2:
        return pivots
    direction = 0
    hi_i = lo_i = 0
    for t in range(1, n):
        th = max(min_pct, atr_mult * (atr_pct[t] if np.isfinite(atr_pct[t]) else 0)) / 100
        if direction >= 0:
            if h[t] >= h[hi_i]:
                hi_i = t
            if direction == 0 and l[t] <= l[lo_i]:
                lo_i = t
        if direction <= 0:
            if l[t] <= l[lo_i]:
                lo_i = t
            if direction == 0 and h[t] >= h[hi_i]:
                hi_i = t
        if direction >= 0 and l[t] <= h[hi_i] * (1 - th) and hi_i < t:
            if direction == 0 and lo_i < hi_i:
                pivots.append(Pivot(lo_i, l[lo_i], 'L', t))
            pivots.append(Pivot(hi_i, h[hi_i], 'H', t))
            direction = -1
            lo_i = t
        elif direction <= 0 and h[t] >= l[lo_i] * (1 + th) and lo_i < t:
            if direction == 0 and hi_i < lo_i:
                pivots.append(Pivot(hi_i, h[hi_i], 'H', t))
            pivots.append(Pivot(lo_i, l[lo_i], 'L', t))
            direction = 1
            hi_i = t
    return pivots


def _line(p1: Pivot, p2: Pivot, t: int) -> float:
    if p2.i == p1.i:
        return p2.price
    return p1.price + (p2.price - p1.price) * (t - p1.i) / (p2.i - p1.i)


def _slope(p1: Pivot, p2: Pivot) -> float:
    return (p2.price - p1.price) / max(1, p2.i - p1.i)


def detect(df: pd.DataFrame, ctx: pd.DataFrame, tf: str, emit_from: int = 0) -> list[Hit]:
    h = df['High'].to_numpy(float)
    l = df['Low'].to_numpy(float)
    c = df['Close'].to_numpy(float)
    o = df['Open'].to_numpy(float)
    n = len(df)
    if n < 10:
        return []
    atr = ctx['ATR'].to_numpy(float)
    atr_pct = ctx['ATR_Pct'].to_numpy(float)
    min_pct, mult = THRESHOLDS.get(tf, THRESHOLDS['5m'])
    piv = zigzag(h, l, atr_pct, min_pct, mult)
    hits: list[Hit] = []
    fired: set = set()
    k = 0
    known: list[Pivot] = []

    def add(t, name, key, level, stop, target=float('nan')):
        if (name, key) in fired:
            return
        fired.add((name, key))
        if t >= emit_from:
            hits.append(Hit(int(t), name, float(level), float(stop), float(target)))

    for t in range(1, n):
        while k < len(piv) and piv[k].confirmed <= t:
            known.append(piv[k])
            k += 1
        if len(known) < 3:
            continue
        tol = max(0.4 * atr[t] if np.isfinite(atr[t]) else 0, 0.006 * c[t])
        last = known[-6:]
        lows = [p for p in last if p.kind == 'L']
        highs = [p for p in last if p.kind == 'H']
        up_cross = lambda lvl: c[t] > lvl and c[t - 1] <= lvl          # noqa: E731
        dn_cross = lambda lvl: c[t] < lvl and c[t - 1] >= lvl          # noqa: E731
        p3 = known[-3:]
        # ---- double bottom / top: L H L (or H L H), then the close breaks the middle pivot
        if [p.kind for p in p3] == ['L', 'H', 'L']:
            a, b, d = p3
            if abs(a.price - d.price) <= tol and b.price - max(a.price, d.price) >= 2 * tol and up_cross(b.price):
                add(t, 'double_bottom', (a.i, d.i), b.price, min(a.price, d.price), b.price + (b.price - min(a.price, d.price)))
        if [p.kind for p in p3] == ['H', 'L', 'H']:
            a, b, d = p3
            if abs(a.price - d.price) <= tol and min(a.price, d.price) - b.price >= 2 * tol and dn_cross(b.price):
                add(t, 'double_top', (a.i, d.i), b.price, max(a.price, d.price), b.price - (max(a.price, d.price) - b.price))
        p5 = known[-5:]
        if len(p5) == 5:
            kinds = ''.join(p.kind for p in p5)
            if kinds == 'LHLHL':
                l1, h1, l2, h2, l3 = p5
                lo = [l1.price, l2.price, l3.price]
                neck = max(h1.price, h2.price)
                if max(lo) - min(lo) <= 1.5 * tol and up_cross(neck):
                    add(t, 'triple_bottom', (l1.i, l3.i), neck, min(lo), neck + (neck - min(lo)))
                # inverse head and shoulders: the middle low the lowest, shoulders similar, neckline through h1, h2
                if l2.price < l1.price - tol and l2.price < l3.price - tol and abs(l1.price - l3.price) <= 2 * tol:
                    neck_t = _line(h1, h2, t)
                    if up_cross(neck_t):
                        add(t, 'inverse_head_shoulders', (l1.i, l3.i), neck_t, l3.price, neck_t + (neck_t - l2.price))
            if kinds == 'HLHLH':
                h1, l1, h2, l2, h3 = p5
                hi = [h1.price, h2.price, h3.price]
                neck = min(l1.price, l2.price)
                if max(hi) - min(hi) <= 1.5 * tol and dn_cross(neck):
                    add(t, 'triple_top', (h1.i, h3.i), neck, max(hi), neck - (max(hi) - neck))
                if h2.price > h1.price + tol and h2.price > h3.price + tol and abs(h1.price - h3.price) <= 2 * tol:
                    neck_t = _line(l1, l2, t)
                    if dn_cross(neck_t):
                        add(t, 'head_shoulders', (h1.i, h3.i), neck_t, h3.price, neck_t - (h2.price - neck_t))
        # ---- triangles, wedges, channels: the last two highs and the last two lows
        if len(highs) >= 2 and len(lows) >= 2:
            ha, hb = highs[-2], highs[-1]
            la, lb = lows[-2], lows[-1]
            key = (ha.i, hb.i, la.i, lb.i)
            upper, lower = _line(ha, hb, t), _line(la, lb, t)
            sh, sl = _slope(ha, hb), _slope(la, lb)
            flat_h = abs(hb.price - ha.price) <= tol
            flat_l = abs(lb.price - la.price) <= tol
            rising_l = lb.price > la.price + tol
            falling_h = hb.price < ha.price - tol
            height = max(ha.price, hb.price) - min(la.price, lb.price)
            if upper > lower:
                if flat_h and rising_l and up_cross(max(ha.price, hb.price)):
                    add(t, 'ascending_triangle', key, max(ha.price, hb.price), lb.price, max(ha.price, hb.price) + height)
                elif flat_l and falling_h and dn_cross(min(la.price, lb.price)):
                    add(t, 'descending_triangle', key, min(la.price, lb.price), hb.price, min(la.price, lb.price) - height)
                elif falling_h and rising_l:
                    if up_cross(upper):
                        add(t, 'symmetric_triangle_up', key, upper, lb.price, upper + height)
                    elif dn_cross(lower):
                        add(t, 'symmetric_triangle_down', key, lower, hb.price, lower - height)
                elif sh > 0 and sl > 0 and sl > 1.3 * sh and dn_cross(lower):
                    add(t, 'rising_wedge', key, lower, hb.price, la.price)
                elif sh < 0 and sl < 0 and sh < 1.3 * sl and up_cross(upper):
                    add(t, 'falling_wedge', key, upper, lb.price, ha.price)
                elif sh * sl > 0 and 0.7 <= sh / sl <= 1.3:
                    if sh > 0 and up_cross(upper):
                        add(t, 'channel_up_break', key, upper, lower, upper + (upper - lower))
                    elif sh > 0 and dn_cross(lower):
                        add(t, 'channel_up_breakdown', key, lower, upper, lower - (upper - lower))
                    elif sh < 0 and up_cross(upper):
                        add(t, 'channel_down_break', key, upper, lower, upper + (upper - lower))
        # ---- cup and handle: H (rim) L (cup) H (rim) L (handle), close breaks the rim
        p4 = known[-4:]
        if len(p4) == 4 and ''.join(p.kind for p in p4) == 'HLHL':
            r1, cup, r2, hd = p4
            depth = max(r1.price, r2.price) - cup.price
            if (abs(r1.price - r2.price) <= 2 * tol and depth >= 3 * tol and cup.i - r1.i >= 5 and r2.i - cup.i >= 5
                    and hd.price >= r2.price - 0.5 * depth and hd.i - r2.i <= (r2.i - r1.i) / 2):
                rim = max(r1.price, r2.price)
                if up_cross(rim):
                    add(t, 'cup_handle', (r1.i, hd.i), rim, hd.price, rim + depth)
        # ---- ABCD continuation and the classic AB=CD reversal at D
        if len(p3) == 3:
            a, b, cc = p3
            if ''.join(p.kind for p in p3) == 'LHL':          # up leg: A low, B high, C higher low
                ab = b.price - a.price
                retr = (b.price - cc.price) / ab if ab > 0 else 0
                if ab > 0 and 0.382 <= retr <= 0.786:
                    if up_cross(b.price):
                        add(t, 'abcd_bull', (a.i, b.i, cc.i), b.price, cc.price, cc.price + ab)
                    _abcd_reversal(t, -1, a, b, cc, h, l, c, o, add)
            if ''.join(p.kind for p in p3) == 'HLH':          # down leg: A high, B low, C lower high
                ab = a.price - b.price
                retr = (cc.price - b.price) / ab if ab > 0 else 0
                if ab > 0 and 0.382 <= retr <= 0.786:
                    if dn_cross(b.price):
                        add(t, 'abcd_bear', (a.i, b.i, cc.i), b.price, cc.price, cc.price - ab)
                    _abcd_reversal(t, 1, a, b, cc, h, l, c, o, add)
    return hits


def _abcd_reversal(t, direction, a, b, cc, h, l, c, o, add):
    """D completes the C -> D leg at 1.0-1.618x AB (or 1.27-1.618x BC) and the bar at t turns: for an up leg
    (direction -1, a bearish reversal) a red bar closing under the prior low; for a down leg the mirror."""
    if t <= cc.i + 1:
        return
    seg = slice(cc.i, t + 1)
    if direction < 0:
        ab, bc = b.price - a.price, b.price - cc.price
        d_i = cc.i + int(np.argmax(h[seg]))
        cd = h[d_i] - cc.price
        in_zone = 1.0 <= cd / ab <= 1.618 or (bc > 0 and 1.27 <= cd / bc <= 1.618)
        if in_zone and h[d_i] > b.price and t - d_i <= 3 and c[t] < o[t] and c[t] < l[t - 1]:
            add(t, 'abcd_bear_reversal', (a.i, b.i, cc.i), h[d_i], h[d_i], h[d_i] - 0.618 * cd)
    else:
        ab, bc = a.price - b.price, cc.price - b.price
        d_i = cc.i + int(np.argmin(l[seg]))
        cd = cc.price - l[d_i]
        in_zone = 1.0 <= cd / ab <= 1.618 or (bc > 0 and 1.27 <= cd / bc <= 1.618)
        if in_zone and l[d_i] < b.price and t - d_i <= 3 and c[t] > o[t] and c[t] > h[t - 1]:
            add(t, 'abcd_bull_reversal', (a.i, b.i, cc.i), l[d_i], l[d_i], l[d_i] + 0.618 * cd)
