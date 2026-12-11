# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Trend reads -> how to buy (entry mode) and how to sell (exit mode). Pure functions, no I/O.

Inputs are a day trade row (sip_daytrade_top10.csv) refreshed with osa_sip.intraday.analyze on the latest
5 minute bars, plus Higher_Low from higher_low() below.

Entry modes
  bottom    strong downtrend likely to continue: buy nothing while it falls; once price is at the add
            price and the trend cycle shows a bottom, buy the full size there in one order
  scale_in  downtrend bottoming out, or Entry_Style 'Scale in': thirds at Buy_Start, Add_Price and a
            flush level halfway from Add_Price to Stop_Exit
  full      not in a downtrend and Entry_Style 'Full size': one buy at Buy_Start

Exit modes
  split     more upside predicted: half at Sell_Target_1, half at Sell_Target_2
  target1   weak uptrend: the whole position at Sell_Target_1
"""

from __future__ import annotations

import math
import re

import pandas as pd

BOTTOM, SCALE_IN, FULL = 'bottom', 'scale_in', 'full'
SPLIT, TARGET1 = 'split', 'target1'


def px(price):
    """An order price at the broker's tick: 4 decimals under $1 (news picks and runners down to news_min_price),
    2 decimals from $1 up."""
    if price is None:
        return None
    return round(price, 4) if abs(price) < 1 else round(price, 2)


def tick(price) -> float:
    """The price step at this price: $0.0001 under $1, $0.01 from $1 up."""
    return 0.0001 if price is not None and abs(price) < 1 else 0.01


def num(value):
    """A float, or None for missing / NaN / text."""
    try:
        f = float(value)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(f) else f


def truthy(value) -> bool:
    """CSV booleans come back as True/False, 'True'/'False' or NaN."""
    if isinstance(value, str):
        return value.strip().lower() in ('true', '1', 'yes')
    return bool(num(value))


def higher_low(session: pd.DataFrame) -> bool:
    """The last 5 minute bar's low is above the lowest low of the two bars before it."""
    if session is None or len(session) < 3:
        return False
    lows = session['Low'].to_numpy()
    return bool(lows[-1] > min(lows[-3], lows[-2]))


def downtrend(row: dict) -> str:
    """'strong' (likely to continue), 'bottoming' or 'none'."""
    selloff = row.get('Selloff_Type')
    trend = row.get('Intraday_Trend')
    if selloff == 'Bounce likely' or (selloff == 'Holding' and truthy(row.get('Higher_Low'))):
        return 'bottoming'
    if selloff == 'Exhausted' or trend == 'Bearish' or row.get('Entry_Style') == 'Hold off':
        return 'strong'
    return 'none'


def entry_mode(row: dict) -> str:
    trend = downtrend(row)
    if trend == 'strong':
        return BOTTOM
    if trend == 'bottoming':
        return SCALE_IN
    return FULL if row.get('Entry_Style') == 'Full size' else SCALE_IN


def bottom_confirmed(row: dict) -> bool:
    """For the bottom entry mode: price is at or under the add price, above the stop, and turning up."""
    last, add, stop = num(row.get('Intraday_Last')), num(row.get('Add_Price')), num(row.get('Stop_Exit'))
    if last is None or add is None or stop is None:
        return False
    return stop < last <= add and downtrend(row) == 'bottoming'


def exit_mode(row: dict, min_reward_risk: float = 1.5) -> str:
    """Split when more upside is predicted, else everything at Target 1."""
    rr = num(row.get('Reward_Risk'))
    upside = (row.get('Direction') == 'Bullish'
              and row.get('Intraday_Trend') != 'Bearish'
              and not truthy(row.get('Peak_Broken'))
              and row.get('Selloff_Type') != 'Exhausted'
              and rr is not None and rr >= min_reward_risk)
    return SPLIT if upside else TARGET1


def weakened(row: dict) -> bool:
    """A split trade loses its Target 2 once the peak is broken or the sell-off looks exhausted."""
    return truthy(row.get('Peak_Broken')) or row.get('Selloff_Type') == 'Exhausted'


def buy_levels(row: dict, mode: str) -> list[float]:
    """The buy limit prices of an entry mode (one per chunk)."""
    buy1, add, stop = num(row.get('Buy_Start')), num(row.get('Add_Price')), num(row.get('Stop_Exit'))
    if buy1 is None or add is None or stop is None:
        return []
    if mode == FULL:
        return [px(buy1)]
    if mode == BOTTOM:
        return [px(add)]
    flush = add - 0.5 * (add - stop)
    return [px(buy1), px(add), px(flush)]


_CLOCK = re.compile(r'(\d{1,2}):(\d{2})\s*([AP]M)')


def parse_window(text) -> tuple[float, float] | None:
    """'7:05 AM–8:10 AM' (intraday.fmt_clock text, as the CSV keeps it) -> (425, 490) minutes, else None."""
    found = _CLOCK.findall(str(text or ''))
    if len(found) != 2:
        return None
    mins = [(int(h) % 12 + (12 if ap == 'PM' else 0)) * 60 + int(m) for h, m, ap in found]
    return float(mins[0]), float(mins[1])


def ext_window_reason(row: dict, phase: str, minute: float, settings) -> str:
    """
    '' when a pre-market / after-hours pick may be bought at this minute of the day, else why not: the
    stock needs enough days of real trading in that session (a thin name's 'window' is noise) and, with
    ext_require_window, the time must be inside its learned low window (give or take the slack).
    """
    prefix = 'PM' if phase == 'pre' else 'AH'
    days = num(row.get(f'{prefix}_Timing_Days')) or 0
    if days < settings.ext_min_timing_days:
        name = 'pre-market' if phase == 'pre' else 'after-hours'
        return f"only {days:.0f} days of {name} trading learned (needs {settings.ext_min_timing_days})"
    if not settings.ext_require_window:
        return ''
    w = row.get(f'{prefix}_Buy_Window_Min')
    try:
        w = (float(w[0]), float(w[1])) if w is not None and not isinstance(w, str) else None
        w = w if w and w[0] == w[0] and w[1] == w[1] else None
    except (TypeError, ValueError, IndexError):
        w = None
    w = w or parse_window(row.get(f'{prefix}_Buy_Window'))
    if w is None:
        return 'no learned buy window for this session'
    slack = settings.ext_window_slack_min
    if not w[0] - slack <= minute <= w[1] + slack:
        return f"outside its learned buy window {row.get(f'{prefix}_Buy_Window') or ''}".strip()
    return ''
