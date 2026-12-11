# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Candlestick patterns, vectorized over an OHLCV frame (Open, High, Low, Close, Volume). detect(df) returns
{pattern name: boolean array}, True on the bar that completes the pattern (the last bar of a multi-bar
pattern), so a detection is known at that bar's close and never looks ahead.

Thresholds follow the usual textbook rules, measured against the bar's own range and the average body /
range of the 10 bars before it (so a "long" bar means long for this stock at this timeframe). Prior trend
(for hammer vs hanging man and the like) = the close before the pattern against the close 5 bars earlier
and its 5 bar average. Bars with no range (a flat 1 minute print) never form a pattern.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

AVG = 10            # bars in the average body / range
TREND = 5           # bars in the prior trend


def _shift(a: np.ndarray, n: int) -> np.ndarray:
    out = np.full_like(a, np.nan, dtype=float)
    if n < len(a):
        out[n:] = a[:len(a) - n]
    return out


def _avg_before(a: np.ndarray, n: int = AVG) -> np.ndarray:
    """Mean of the n values before each bar (not including it)."""
    s = pd.Series(a).rolling(n, min_periods=max(3, n // 2)).mean().to_numpy()
    return _shift(s, 1)


class Bars:
    """The arrays every rule reads: o h l c, body, range, shadows, prior trend; s(k) = the same k bars back."""

    def __init__(self, df: pd.DataFrame):
        self.o = df['Open'].to_numpy(dtype=float)
        self.h = df['High'].to_numpy(dtype=float)
        self.l = df['Low'].to_numpy(dtype=float)
        self.c = df['Close'].to_numpy(dtype=float)
        self.v = df['Volume'].to_numpy(dtype=float) if 'Volume' in df else np.zeros(len(df))
        self.body = np.abs(self.c - self.o)
        self.rng = self.h - self.l
        self.top = np.maximum(self.o, self.c)
        self.bot = np.minimum(self.o, self.c)
        self.upper = self.h - self.top
        self.lower = self.bot - self.l
        self.mid = (self.o + self.c) / 2
        self.green = self.c > self.o
        self.red = self.c < self.o
        self.avg_body = _avg_before(self.body)
        self.avg_rng = _avg_before(self.rng)
        self.avg_vol = _avg_before(self.v, 20)
        with np.errstate(invalid='ignore', divide='ignore'):
            self.has_range = (self.rng > 0) & (self.rng >= 0.3 * np.nan_to_num(self.avg_rng, nan=0.0))
            self.doji = self.has_range & (self.body <= 0.1 * self.rng)
            self.small = self.has_range & (self.body <= 0.3 * self.rng)
            self.long = self.has_range & (self.body >= 0.6 * self.rng) & (self.body >= 1.2 * self.avg_body)
            c1 = _shift(self.c, 1)
            c6 = _shift(self.c, TREND + 1)
            m5 = _shift(pd.Series(self.c).rolling(TREND).mean().to_numpy(), 1)
            self.down_before = (c1 < c6) & (c1 < m5)          # the trend into the bar (not including it)
            self.up_before = (c1 > c6) & (c1 > m5)
        self.n = len(df)

    def s(self, name: str, k: int) -> np.ndarray:
        a = getattr(self, name)
        if a.dtype == bool:
            out = np.zeros(self.n, dtype=bool)
            if k < self.n:
                out[k:] = a[:self.n - k]
            return out
        return _shift(a, k)


def _down_before(b: Bars, k: int) -> np.ndarray:
    """The trend into the first bar of a k+1 bar pattern was down."""
    return b.s('down_before', k)


def _up_before(b: Bars, k: int) -> np.ndarray:
    return b.s('up_before', k)


def detect(df: pd.DataFrame) -> dict[str, np.ndarray]:
    b = Bars(df)
    n = b.n
    if n == 0:
        return {}
    out: dict[str, np.ndarray] = {}
    with np.errstate(invalid='ignore', divide='ignore'):
        r, body, up, lo = b.rng, b.body, b.upper, b.lower
        tiny = 0.1 * r
        # ---- one bar
        out['doji'] = b.doji & (up > tiny) & (lo > tiny)
        out['long_legged_doji'] = b.doji & (up >= 0.35 * r) & (lo >= 0.35 * r)
        out['dragonfly_doji'] = b.doji & (up <= tiny) & (lo >= 0.6 * r) & b.down_before
        out['gravestone_doji'] = b.doji & (lo <= tiny) & (up >= 0.6 * r) & b.up_before
        hammer_shape = b.has_range & ~b.doji & (lo >= 2 * body) & (up <= 0.15 * r) & (body <= 0.35 * r)
        inv_shape = b.has_range & ~b.doji & (up >= 2 * body) & (lo <= 0.15 * r) & (body <= 0.35 * r)
        out['hammer'] = hammer_shape & b.down_before
        out['hanging_man'] = hammer_shape & b.up_before
        out['inverted_hammer'] = inv_shape & b.down_before
        out['shooting_star'] = inv_shape & b.up_before
        out['spinning_top'] = b.small & ~b.doji & (up > body) & (lo > body)
        maru = b.long & (up <= 0.05 * r) & (lo <= 0.05 * r)
        out['bull_marubozu'] = maru & b.green
        out['bear_marubozu'] = maru & b.red
        out['bull_belt_hold'] = b.long & b.green & (lo <= 0.03 * r) & b.down_before
        out['bear_belt_hold'] = b.long & b.red & (up <= 0.03 * r) & b.up_before
        out['long_lower_shadow'] = b.has_range & (lo >= 2 / 3 * r)
        out['long_upper_shadow'] = b.has_range & (up >= 2 / 3 * r)
        wide = b.has_range & (r >= 2 * b.avg_rng)
        out['wide_range_bull'] = wide & b.green & (b.c >= b.h - 0.25 * r)
        out['wide_range_bear'] = wide & b.red & (b.c <= b.l + 0.25 * r)

        # ---- two bars (bar 1 = previous, bar 2 = this one)
        o1, h1, l1, c1 = b.s('o', 1), b.s('h', 1), b.s('l', 1), b.s('c', 1)
        top1, bot1, body1, r1 = b.s('top', 1), b.s('bot', 1), b.s('body', 1), b.s('rng', 1)
        green1, red1, long1, doji1 = b.s('green', 1), b.s('red', 1), b.s('long', 1), b.s('doji', 1)
        mid1 = (o1 + c1) / 2
        dn1, up1 = _down_before(b, 1), _up_before(b, 1)
        out['bull_engulfing'] = red1 & b.green & (b.o <= c1) & (b.c >= o1) & (body > body1) & dn1
        out['bear_engulfing'] = green1 & b.red & (b.o >= c1) & (b.c <= o1) & (body > body1) & up1
        inside_body = (b.top <= top1) & (b.bot >= bot1)
        out['bull_harami'] = red1 & long1 & b.green & inside_body & (body <= 0.5 * body1) & dn1
        out['bear_harami'] = green1 & long1 & b.red & inside_body & (body <= 0.5 * body1) & up1
        out['bull_harami_cross'] = red1 & long1 & b.doji & inside_body & dn1
        out['bear_harami_cross'] = green1 & long1 & b.doji & inside_body & up1
        out['piercing_line'] = red1 & long1 & b.green & (b.o < l1) & (b.c > mid1) & (b.c < o1) & dn1
        out['dark_cloud_cover'] = green1 & long1 & b.red & (b.o > h1) & (b.c < mid1) & (b.c > o1) & up1
        tol = 0.05 * np.maximum(r, r1)
        out['tweezer_bottom'] = b.has_range & (np.abs(b.l - l1) <= tol) & red1 & b.green & dn1
        out['tweezer_top'] = b.has_range & (np.abs(b.h - h1) <= tol) & green1 & b.red & up1
        out['bull_kicker'] = red1 & long1 & b.green & b.long & (b.o > o1) & (b.l > o1)
        out['bear_kicker'] = green1 & long1 & b.red & b.long & (b.o < o1) & (b.h < o1)
        near = 0.05 * np.maximum(r, r1)
        out['bull_counterattack'] = red1 & long1 & b.green & b.long & (np.abs(b.c - c1) <= near) & dn1
        out['bear_counterattack'] = green1 & long1 & b.red & b.long & (np.abs(b.c - c1) <= near) & up1
        out['on_neck'] = red1 & long1 & b.green & b.small & (b.o < l1) & (np.abs(b.c - l1) <= near) & dn1
        out['inside_bar'] = b.has_range & (b.h < h1) & (b.l > l1)
        out['outside_bar'] = b.has_range & (b.h > h1) & (b.l < l1) & ~out['bull_engulfing'] & ~out['bear_engulfing']

        # ---- three bars (bar 1 = two back, bar 2 = previous, bar 3 = this one)
        o2, c2, h2, l2 = b.s('o', 2), b.s('c', 2), b.s('h', 2), b.s('l', 2)
        top2, bot2, body2 = b.s('top', 2), b.s('bot', 2), b.s('body', 2)
        green2, red2, long2 = b.s('green', 2), b.s('red', 2), b.s('long', 2)
        small1 = b.s('small', 1)
        mid2 = (o2 + c2) / 2
        dn2, upt2 = _down_before(b, 2), _up_before(b, 2)
        star_down = top1 <= bot2          # the star's body below the first bar's body
        star_up = bot1 >= top2
        out['morning_star'] = red2 & long2 & small1 & ~doji1 & star_down & b.green & (b.c > mid2) & dn2
        out['evening_star'] = green2 & long2 & small1 & ~doji1 & star_up & b.red & (b.c < mid2) & upt2
        out['morning_doji_star'] = red2 & long2 & doji1 & star_down & b.green & (b.c > mid2) & dn2
        out['evening_doji_star'] = green2 & long2 & doji1 & star_up & b.red & (b.c < mid2) & upt2
        out['bull_abandoned_baby'] = red2 & doji1 & (h1 < l2) & b.green & (b.l > h1) & dn2
        out['bear_abandoned_baby'] = green2 & doji1 & (l1 > h2) & b.red & (b.h < l1) & upt2
        long_now = b.long
        out['three_white_soldiers'] = (green2 & long2 & green1 & long1 & b.green & long_now
                                       & (o1 > o2) & (o1 <= c2) & (b.o > o1) & (b.o <= c1)
                                       & (c1 > c2) & (b.c > c1) & (b.upper <= 0.25 * r))
        out['three_black_crows'] = (red2 & long2 & red1 & long1 & b.red & long_now
                                    & (o1 < o2) & (o1 >= c2) & (b.o < o1) & (b.o >= c1)
                                    & (c1 < c2) & (b.c < c1) & (b.lower <= 0.25 * r))
        harami_bull_prev = b.s('green', 1) & red2 & long2 & (top1 <= top2) & (bot1 >= bot2) & dn2
        harami_bear_prev = b.s('red', 1) & green2 & long2 & (top1 <= top2) & (bot1 >= bot2) & upt2
        out['three_inside_up'] = harami_bull_prev & b.green & (b.c > o2)
        out['three_inside_down'] = harami_bear_prev & b.red & (b.c < o2)
        eng_bull_prev = red2 & green1 & (o1 <= c2) & (c1 >= o2) & (body1 > body2) & dn2
        eng_bear_prev = green2 & red1 & (o1 >= c2) & (c1 <= o2) & (body1 > body2) & upt2
        out['three_outside_up'] = eng_bull_prev & b.green & (b.c > c1)
        out['three_outside_down'] = eng_bear_prev & b.red & (b.c < c1)
        out['upside_tasuki_gap'] = (green2 & green1 & (l1 > h2) & b.red & (b.o > bot1) & (b.o < top1)
                                    & (b.c < bot1) & (b.c > h2))
        out['downside_tasuki_gap'] = (red2 & red1 & (h1 < l2) & b.green & (b.o > bot1) & (b.o < top1)
                                      & (b.c > top1) & (b.c < l2))

        # ---- five bars: long bar, three small bars inside its range, long bar the same way
        o4, c4, h4, l4 = b.s('o', 4), b.s('c', 4), b.s('h', 4), b.s('l', 4)
        long4, green4, red4 = b.s('long', 4), b.s('green', 4), b.s('red', 4)
        inside3 = np.ones(n, dtype=bool)
        for k in (1, 2, 3):
            inside3 &= (b.s('h', k) <= h4) & (b.s('l', k) >= l4) & (b.s('body', k) <= 0.6 * b.s('body', 4))
        out['rising_three_methods'] = long4 & green4 & inside3 & b.green & long_now & (b.c > c4)
        out['falling_three_methods'] = long4 & red4 & inside3 & b.red & long_now & (b.c < c4)

    return {k: np.nan_to_num(v, nan=0).astype(bool) for k, v in out.items()}
