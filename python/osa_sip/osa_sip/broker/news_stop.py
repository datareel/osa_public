# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The news book's stops (personal, 2026-10-31: news plays do not get "the same kill and stop rules"): volatility based,
never set off by one spike print or during a halt, and raised as the runner climbs. Pure functions on 5 minute
bars (US Eastern, tz-aware or naive), no I/O.

  start    news_stop_atr (3) x the 5 minute ATR(14) under the average cost, or the pre-news base (the lowest low
           of the hour before the headline) when that is higher; always news_stop_min_pct (2%) to
           news_stop_max_pct (25%) under the cost
  ratchet  once the high since the buy is news_trail_from_atr (2) ATRs over the cost, the stop trails the high by
           news_trail_atr (3) ATRs and never sits over the session VWAP; it only ever goes up
  trigger  a CLOSED 5 minute bar closing at or under the stop (a wick or one print under it does not), and not
           while the stock is halted (a halt without a resumption in the news, or no new bar for halt_gap_min)
The exits are a limit cap only (news_target_cap_pct over the cost); the trader watches the stop, so no resting
stop order can be set off by a print.
"""

from __future__ import annotations

import datetime

import pandas as pd


def atr(bars: pd.DataFrame, n: int = 14) -> float | None:
    if bars is None or len(bars) < 2:
        return None
    h, l, c = bars['High'], bars['Low'], bars['Close']
    tr = pd.concat([h - l, (h - c.shift()).abs(), (l - c.shift()).abs()], axis=1).max(axis=1)
    v = tr.iloc[-n:].mean()
    return float(v) if v == v and v > 0 else None


def vwap(bars: pd.DataFrame) -> float | None:
    if bars is None or bars.empty or 'Volume' not in bars:
        return None
    vol = bars['Volume'].fillna(0)
    if vol.sum() <= 0:
        return None
    typical = (bars['High'] + bars['Low'] + bars['Close']) / 3
    return float((typical * vol).sum() / vol.sum())


def _naive(ts):
    ts = pd.Timestamp(ts)
    if ts.tzinfo is not None:
        ts = ts.tz_convert('America/New_York').tz_localize(None)
    return ts


def closed(bars: pd.DataFrame, now: datetime.datetime) -> pd.DataFrame:
    """The bars closed by now (a 5 minute bar closes 5 minutes after its stamp)."""
    if bars is None or bars.empty:
        return pd.DataFrame()
    idx = pd.DatetimeIndex([_naive(t) for t in bars.index])
    out = bars.copy()
    out.index = idx
    return out[idx + pd.Timedelta(minutes=5) <= _naive(now)]


def pre_news_base(bars: pd.DataFrame, published, hours: float = 1.0) -> float | None:
    """The lowest low of the hour before the headline."""
    if bars is None or bars.empty or not published:
        return None
    t = _naive(published)
    window = bars[(bars.index >= t - pd.Timedelta(hours=hours)) & (bars.index < t)]
    return float(window['Low'].min()) if not window.empty else None


def start_stop(avg_cost: float, a: float | None, base: float | None, s, plan_stop: float | None = None) -> float:
    lo = avg_cost * (1 - s.news_stop_max_pct / 100)
    hi = avg_cost * (1 - s.news_stop_min_pct / 100)
    stop = avg_cost - s.news_stop_atr * a if a else hi
    if base is not None and base < avg_cost:
        stop = max(stop, base)
    stop = min(max(stop, lo), hi)
    # news_stop_plan_floor (SIP review 12/07): never wider than the plan's stop (one under the cost)
    if getattr(s, 'news_stop_plan_floor', False) and plan_stop and 0 < plan_stop < avg_cost:
        stop = max(stop, plan_stop)
    return stop


def ratchet(stop: float, avg_cost: float, high: float | None, a: float | None, v: float | None, s) -> float:
    """The stop after the runner's climb (never lower than `stop`)."""
    if high is None or not a or high < avg_cost + s.news_trail_from_atr * a:
        return stop
    trail = high - s.news_trail_atr * a
    if v is not None:
        trail = min(trail, v)
    return max(stop, trail)


def halted(bars: pd.DataFrame, now: datetime.datetime, halt_open: bool, gap_min: float = 10) -> bool:
    """A halt without a resumption in the news, or no new bar for gap_min minutes while the market is open."""
    if halt_open:
        return True
    if bars is None or bars.empty:
        return False
    last = _naive(bars.index[-1])
    return (_naive(now) - last).total_seconds() > (gap_min + 5) * 60


def triggered(bars_closed: pd.DataFrame, stop: float) -> bool:
    """The last closed bar closed at or under the stop (a wick under it is not enough)."""
    return bars_closed is not None and not bars_closed.empty and float(bars_closed['Close'].iloc[-1]) <= stop
