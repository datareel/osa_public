# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Session low bounce (P6, design rule 11/05: "Buy at the session lows and sell at the 4 or 5 dollar bounce"), an entry type of
its own for the premium-tier names (the Day list's Premium_Slot rows / var/osa_sip_run_cpp/premium_effective.json:
14 day ATR $4-5+, price $20+, very liquid). Mean reversion: not the explosive runner, not a VWAP reclaim.

Trigger (low_bounce_trigger 'higher_low'): the first higher low after a flush - in today's regular session the 5 minute
bar that set the session low is the flush; the first later bar whose low holds over the flush low and whose close is
over the flush bar's high triggers (the flush resets after a trigger or a new low). Only on a name down on the day.
The 11/02-11/05 study on 12 premium names (1 minute bars, no same-bar wins): buying a new low (1m or 5m bar closing in
its upper half on rising volume) lost $1.4-3.5K, a resting limit under the low lost; the higher low with a $3 stop, a
$5 target and a 60 minute time stop was the only variant above zero (+$115 on 52 trades at $500 risk / $5,000 cap)
and was not positive every day. Hence the defaults below; the rest is the replay's to judge.

Entry: one limit low_bounce_entry_pad_pct over the last price; stop low_bounce_stop_usd under it, target
low_bounce_target_usd over it (all out), a low_bounce_time_stop_min time stop, sized by the risk (max_risk_per_trade /
stop) capped by max_position_dollars; at most low_bounce_max_tries a name a day, none in the last
low_bounce_no_entry_min minutes before the flatten. Ledger 'low_bounce' (the entry, target, stop, session low).
Pure functions, no I/O.
"""

from __future__ import annotations

import datetime

import pandas as pd

from .strategy import px

LOW_BOUNCE = 'low_bounce'                   # the Model of a session low bounce row / entry
OPEN, CLOSE = datetime.time(9, 30), datetime.time(16, 0)


def session5(bars: pd.DataFrame | None, now: datetime.datetime) -> pd.DataFrame:
    """Today's regular-session 5 minute bars closed by now (naive Eastern)."""
    if bars is None or getattr(bars, 'empty', True):
        return pd.DataFrame()
    df = bars
    if df.index.tz is not None:
        df = df.tz_convert('America/New_York').tz_localize(None)
    df = df[~df.index.duplicated(keep='last')].sort_index()
    df = df[(df.index.date == now.date()) & (df.index.time >= OPEN) & (df.index.time < CLOSE)]
    return df[df.index + pd.Timedelta(minutes=5) <= pd.Timestamp(now)]


def trigger(day: pd.DataFrame) -> dict | None:
    """{'bar', 'flush_low', 'flush_high', 'close', 'session_low'} when the LAST closed bar is a higher-low trigger
    (the first bar after the flush with a low over the flush low and a close over the flush bar's high), else None."""
    if day is None or len(day) < 2:
        return None
    low = None
    flush = None
    hit = None
    for i, (t, b) in enumerate(day.iterrows()):
        hit = None
        if flush is not None and float(b['Low']) > flush[1] and float(b['Close']) > flush[2]:
            hit = {'bar': t.strftime('%H:%M'), 'flush_low': flush[1], 'flush_high': flush[2],
                   'close': float(b['Close']), 'session_low': low}
            flush = None
        if low is None or float(b['Low']) < low:
            low = float(b['Low'])
            flush = (t, low, float(b['High']))
    return hit


def rth_vwap(day: pd.DataFrame) -> float | None:
    """The regular-session VWAP (typical price x volume from 9:30) of the closed 5 minute bars."""
    if day is None or day.empty or 'Volume' not in day:
        return None
    v = day['Volume'].fillna(0)
    if float(v.sum()) <= 0:
        return None
    tp = (day['High'] + day['Low'] + day['Close']) / 3
    return float((tp * v).sum() / v.sum())


def levels(last: float, settings, vwap: float | None = None) -> dict:
    """The buy, stop and target. low_bounce_target 'vwap' (design rule 11/05: the bots "bought the dip and sold at VWAP"):
    the target is the VWAP at the entry minus low_bounce_vwap_offset_cents, else the dollar target when that VWAP is
    not over the buy."""
    entry = px(last * (1 + settings.low_bounce_entry_pad_pct / 100))
    stop = px(entry - settings.low_bounce_stop_usd)
    tgt = px(entry + settings.low_bounce_target_usd)
    if getattr(settings, 'low_bounce_target', 'usd') == 'vwap' and vwap:
        v = px(vwap - settings.low_bounce_vwap_offset_cents / 100)
        if v > entry:
            tgt = v
    return {'Buy_Start': entry, 'Add_Price': entry, 'Stop_Exit': stop, 'Sell_Target_1': tgt, 'Sell_Target_2': tgt,
            'Reward_Risk': round((tgt - entry) / settings.low_bounce_stop_usd, 2)
            if settings.low_bounce_stop_usd > 0 else None}
