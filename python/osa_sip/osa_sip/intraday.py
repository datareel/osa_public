# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Intraday timing and trend-cycle analysis for the day trade top 10.

Works on the 5 minute bars (regular + extended hours) that daytrade.build already downloads for
each candidate, so it needs no extra data. For each pick it adds:

  Timing (learned from the last few days of bars)
    Entry_Window   the usual time of day the session low is put in (when to buy the dip)
    Peak_Window    the usual time of day the session high is put in (when to take profit)
    Bounce_Window  the usual time of day a second push / afternoon high happens, if any
  These answer "I needed to buy at this time" - and the live state below answers "am I too late?".

  Extended-hours timing (extended_profile, for the pre-market and after-hours lists)
    PM_ / AH_Buy_Window    the usual time of the pre-market (4:00-9:30) / after-hours (16:00-20:00) low
    PM_ / AH_Sell_Window   the usual time of the high that follows that low in the same session
    PM_ / AH_Dip_Pct       the usual drop from the session's first trade to its low
    PM_ / AH_Swing_Pct     the usual rise from that low to the high after it
  Each session trades differently (thin pre-market, earnings-driven after hours), so these are learned
  from that session's own bars and never from the regular session's.

  Live state (today's bars so far)
    Entry_State    Wait / Buy window / Add zone / Entry still ok / Chasing / Missed / Below stop
    Chase_Line     the price above which buying is chasing an extended move (see chase_mode)
    Entry_Note     one line telling the trader what to do right now

  Trend cycle (today's bars so far)
    Intraday_Trend   Bullish / Bearish / Sideways from the intraday indicators
    Peak_Broken      True once the session high is in and the move has rolled over (down cycle started)
    Peak_Time        when the session high was put in
    Break_Time       when the roll-over was confirmed
    Selloff_Type     'Bounce likely' (sellers drying up, may retest the highs) /
                     'Exhausted' (buyers gone, limited upside today) / 'Holding' / 'n/a'
    Cycle_Note       one line describing the current phase and what may come next

Everything here is a rules based estimate from recent behavior, not a prediction.
"""

from __future__ import annotations

import datetime

import numpy as np
import pandas as pd

from .indicators import calculate_indicators, classify_trend

MARKET_TZ = 'America/New_York'
OPEN_MIN = 9 * 60 + 30     # 09:30
CLOSE_MIN = 16 * 60        # 16:00
# The three sessions the SIP lists and the trader cover, minutes from midnight ET: [start, end)
SESSION_SPANS = {'pre': (4 * 60, OPEN_MIN), 'regular': (OPEN_MIN, CLOSE_MIN), 'post': (CLOSE_MIN, 20 * 60)}
EXT_PREFIX = {'pre': 'PM', 'post': 'AH'}     # column prefix of the extended-session timing fields


def _market_index(bars: pd.DataFrame) -> pd.DataFrame:
    """A copy of bars with the index in US Eastern (localized if naive)."""
    idx = bars.index
    idx = idx.tz_localize(MARKET_TZ) if idx.tz is None else idx.tz_convert(MARKET_TZ)
    return bars.set_axis(idx)


def _minutes(index) -> np.ndarray:
    return index.hour * 60 + index.minute


def fmt_clock(minutes) -> str:
    """570 -> '9:30', 965 -> '4:05'."""
    if minutes is None or (isinstance(minutes, float) and np.isnan(minutes)):
        return ''
    m = int(round(minutes))
    h, mm = divmod(m, 60)
    suffix = 'AM' if h < 12 else 'PM'
    h12 = h % 12 or 12
    return f"{h12}:{mm:02d} {suffix}"


def buy_sell_windows(row: dict) -> dict:
    """
    Turn the three learned time windows into a chronological buy -> sell plan for a long dip trade:
      buy  = the entry window (when the session low usually forms)
      sell = the first HIGH window (peak or bounce) whose centre comes AFTER the buy centre.
    For a gap-and-fade stock the session high is put in during the morning, before the afternoon low,
    so the peak is already past when you buy the dip and the sell is the bounce (the second high after
    the low); for a morning-low / afternoon-high mover the sell is the peak. Returns the minute ranges
    and clock text for the buy and sell, and Sell_Is_Bounce when the chosen sell is the bounce window.
    Sell_Window is '' when no high follows the low (it tends to fade into the close - no clean exit).
    """
    def _rng(key):
        v = row.get(key) or (np.nan, np.nan)
        try:
            a, b = float(v[0]), float(v[1])
        except (TypeError, ValueError, IndexError):
            return None
        return (a, b) if a == a and b == b else None
    # A pre-market / after-hours list row: its buy and sell are that session's own low and following high
    prefix = EXT_PREFIX.get(row.get('Session_Phase'))
    if prefix:
        buy, sell = _rng(f'{prefix}_Buy_Window_Min'), _rng(f'{prefix}_Sell_Window_Min')
        return {'Buy_Window_Min': buy, 'Sell_Window_Min': sell,
                'Buy_Window': f"{fmt_clock(buy[0])}–{fmt_clock(buy[1])}" if buy else '',
                'Sell_Window': f"{fmt_clock(sell[0])}–{fmt_clock(sell[1])}" if sell else '',
                'Sell_Is_Bounce': False}
    entry, peak, bounce = _rng('Entry_Window_Min'), _rng('Peak_Window_Min'), _rng('Bounce_Window_Min')
    buy_c = (entry[0] + entry[1]) / 2 if entry else None
    sell = None
    if buy_c is not None:
        after = [w for w in (peak, bounce) if w and (w[0] + w[1]) / 2 > buy_c]
        sell = min(after, key=lambda w: (w[0] + w[1]) / 2) if after else None
    return {'Buy_Window_Min': entry, 'Sell_Window_Min': sell,
            'Buy_Window': f"{fmt_clock(entry[0])}–{fmt_clock(entry[1])}" if entry else '',
            'Sell_Window': f"{fmt_clock(sell[0])}–{fmt_clock(sell[1])}" if sell else '',
            'Sell_Is_Bounce': bool(sell and bounce and sell == bounce)}


def _window(values: list[float]) -> dict:
    """Median and inter-quartile clock window from a list of minute-of-day values."""
    if not values:
        return {'start': np.nan, 'end': np.nan, 'median': np.nan, 'text': '', 'n': 0}
    arr = np.array(values, float)
    lo, med, hi = np.percentile(arr, [25, 50, 75])
    return {'start': float(lo), 'end': float(hi), 'median': float(med),
            'text': f"{fmt_clock(lo)}–{fmt_clock(hi)}", 'n': len(values)}


def timing_profile(bars: pd.DataFrame, now: datetime.datetime, lookback_days: int = 10) -> dict:
    """
    From the regular-hours bars of the days BEFORE today, the usual time of day of the session low
    (entry), the session high (peak) and a second afternoon high (bounce), as clock windows.
    """
    empty = {'Entry_Window': '', 'Peak_Window': '', 'Bounce_Window': '',
             'Entry_Window_Min': (np.nan, np.nan), 'Peak_Window_Min': (np.nan, np.nan),
             'Bounce_Window_Min': (np.nan, np.nan), 'Timing_Days': 0}
    if bars is None or bars.empty:
        return empty
    b = _market_index(bars)
    mins = _minutes(b.index)
    regular = b[(mins >= OPEN_MIN) & (mins < CLOSE_MIN)]
    if regular.empty:
        return empty
    today = pd.Timestamp(now).tz_localize(MARKET_TZ) if pd.Timestamp(now).tzinfo is None \
        else pd.Timestamp(now).tz_convert(MARKET_TZ)
    today = today.normalize()
    lows, highs, bounces = [], [], []
    days = sorted(set(regular.index.normalize()))
    prior = [d for d in days if d < today][-lookback_days:]
    for day in prior:
        session = regular[regular.index.normalize() == day]
        if len(session) < 12:                       # need most of a session
            continue
        smin = _minutes(session.index)
        lows.append(float(smin[int(np.argmin(session['Low'].to_numpy()))]))
        peak_i = int(np.argmax(session['High'].to_numpy()))
        highs.append(float(smin[peak_i]))
        # a second high in the afternoon after a pullback from the morning peak
        afternoon = session[smin >= 12 * 60]
        if not afternoon.empty and peak_i < len(session) - 3:
            bounces.append(float(_minutes(afternoon.index)[int(np.argmax(afternoon['High'].to_numpy()))]))
    entry, peak, bounce = _window(lows), _window(highs), _window(bounces)
    has_bounce = bounce['n'] >= max(2, len(prior) // 2)
    return {'Entry_Window': entry['text'], 'Peak_Window': peak['text'],
            'Bounce_Window': bounce['text'] if has_bounce else '',
            'Entry_Window_Min': (entry['start'], entry['end']),
            'Peak_Window_Min': (peak['start'], peak['end']),
            'Bounce_Window_Min': (bounce['start'], bounce['end']) if has_bounce else (np.nan, np.nan),
            'Timing_Days': len(prior)}


def extended_profile(bars: pd.DataFrame, now: datetime.datetime, phase: str, lookback_days: int = 10,
                     min_bars: int = 6, min_days: int = 3) -> dict:
    """
    The pre-market ('pre') or after-hours ('post') timing of the days BEFORE today, from that session's
    own 5 minute bars: when its low usually forms (the buy), when the high after that low forms (the
    sell), the usual dip from the session's first trade to the low and the usual swing from the low to
    the high after it. A day counts with at least min_bars bars in the session (thin names often trade
    only a few times before the open); fewer than min_days such days leave the windows blank and the
    percentages NaN, so the caller falls back to the daily profile.
    """
    prefix = EXT_PREFIX[phase]
    lo, hi = SESSION_SPANS[phase]
    out = {f'{prefix}_Buy_Window': '', f'{prefix}_Sell_Window': '',
           f'{prefix}_Buy_Window_Min': (np.nan, np.nan), f'{prefix}_Sell_Window_Min': (np.nan, np.nan),
           f'{prefix}_Dip_Pct': np.nan, f'{prefix}_Swing_Pct': np.nan, f'{prefix}_Timing_Days': 0}
    if bars is None or bars.empty:
        return out
    b = _market_index(bars)
    mins = _minutes(b.index)
    ext = b[(mins >= lo) & (mins < hi)]
    if ext.empty:
        return out
    today = pd.Timestamp(now)
    today = (today.tz_localize(MARKET_TZ) if today.tzinfo is None else today.tz_convert(MARKET_TZ)).normalize()
    lows, highs, dips, swings = [], [], [], []
    days = [d for d in sorted(set(ext.index.normalize())) if d < today][-lookback_days:]
    for day in days:
        session = ext[ext.index.normalize() == day]
        if len(session) < min_bars:
            continue
        smin = _minutes(session.index)
        low = session['Low'].to_numpy(dtype=float)
        low_i = int(np.argmin(low))
        first = float(session['Open'].iloc[0]) if 'Open' in session else float(session['Close'].iloc[0])
        lows.append(float(smin[low_i]))
        if first > 0:
            dips.append(max(0.0, 1 - low[low_i] / first))
        after = session.iloc[low_i + 1:]
        if not after.empty and low[low_i] > 0:
            high_i = int(np.argmax(after['High'].to_numpy(dtype=float)))
            highs.append(float(_minutes(after.index)[high_i]))
            swings.append(max(0.0, float(after['High'].iloc[high_i]) / low[low_i] - 1))
    if len(lows) < min_days:
        return out
    buy, sell = _window(lows), _window(highs)
    out.update({f'{prefix}_Buy_Window': buy['text'], f'{prefix}_Buy_Window_Min': (buy['start'], buy['end']),
                f'{prefix}_Dip_Pct': float(np.median(dips)) if dips else np.nan,
                f'{prefix}_Timing_Days': len(lows)})
    if len(highs) >= min_days:
        out.update({f'{prefix}_Sell_Window': sell['text'], f'{prefix}_Sell_Window_Min': (sell['start'], sell['end']),
                    f'{prefix}_Swing_Pct': float(np.median(swings))})
    return out


def chase_line(plan: dict, chase_mode: str, atr: float | None) -> float | None:
    """
    The price above which buying is chasing an extended move:
      halfway   (default) halfway from Buy_Start up to Target 1 - warns earliest
      target1   Target 1 - where the usual payoff begins
      atr       one ATR above Buy_Start - scales with the stock's range
    """
    buy1 = plan.get('Buy_Start')
    t1 = plan.get('Sell_Target_1')
    if buy1 is None:
        return None
    if chase_mode == 'target1' and t1 is not None:
        return float(t1)
    if chase_mode == 'atr' and atr:
        return float(buy1) + float(atr)
    if t1 is not None:                               # 'halfway' (default)
        return float(buy1) + 0.5 * (float(t1) - float(buy1))
    return float(buy1)


def today_session(bars: pd.DataFrame, now: datetime.datetime) -> pd.DataFrame:
    """Today's bars (regular + extended) up to now, in market time; the latest day if before open."""
    if bars is None or bars.empty:
        return pd.DataFrame()
    b = _market_index(bars)
    today = (pd.Timestamp(now).tz_localize(MARKET_TZ) if pd.Timestamp(now).tzinfo is None
             else pd.Timestamp(now).tz_convert(MARKET_TZ)).normalize()
    day_bars = b[b.index.normalize() == today]
    if day_bars.empty:                               # before the session opened: use the last day on file
        last = b.index.normalize().max()
        day_bars = b[b.index.normalize() == last]
    return day_bars


def _pt(x: float) -> str:
    """A price as text at its order tick (daytrade._pt): 4 decimals under $1, 2 from $1 up."""
    return f"{x:.4f}" if abs(x) < 1 else f"{x:.2f}"


def live_state(session: pd.DataFrame, plan: dict, chase_mode: str, atr: float | None) -> dict:
    """Where today's price sits in the buy/chase cycle right now."""
    out = {'Entry_State': '', 'Chase_Line': np.nan, 'Entry_Note': '', 'Intraday_Last': np.nan,
           'Session_High': np.nan, 'Session_Low': np.nan}
    if session is None or session.empty or not plan.get('Buy_Start'):
        return out
    cur = float(session['Close'].iloc[-1])
    hi = float(session['High'].max())
    lo = float(session['Low'].min())
    buy1 = float(plan['Buy_Start'])
    buy2 = float(plan.get('Add_Price') or buy1)
    stop = float(plan.get('Stop_Exit') or 0)
    t4 = float(plan.get('Sell_Target_4') or plan.get('Sell_Target_1') or buy1)
    line = chase_line(plan, chase_mode, atr)
    tick = lambda x: round(x, 4) if x < 1 else round(x, 2)     # noqa: E731 - the order tick (daytrade.tick_round)
    out.update({'Chase_Line': tick(line) if line else np.nan, 'Intraday_Last': tick(cur),
                'Session_High': tick(hi), 'Session_Low': tick(lo)})
    if stop and cur < stop:
        state, note = 'Below stop', f"Price {_pt(cur)} is below the stop {_pt(stop)}: stand aside, the setup is broken."
    elif cur <= buy2:
        state, note = 'Add zone', f"Price {_pt(cur)} is at the add price (≤ {_pt(buy2)}): a deeper dip to add a chunk into and remediate your cost per share, keep the stop {_pt(stop)}."
    elif cur <= buy1:
        state, note = 'Buy window', f"Price {_pt(cur)} is in the buy zone (≤ {_pt(buy1)}): this is the entry, not a chase."
    elif line and cur <= line:
        state, note = 'Entry still ok', f"Price {_pt(cur)} is a little above the {_pt(buy1)} entry but still under the chase line {_pt(line)}: ok to start, size down."
    elif cur >= t4:
        state, note = 'Missed', f"Price {_pt(cur)} is at the likely peak ({_pt(t4)}): the move is done, do not buy - wait for the next setup."
    else:
        state = 'Chasing'
        note = (f"Price {_pt(cur)} is above the chase line {_pt(line)}: buying here is chasing. "
                f"Wait for a pullback toward {_pt(buy1)} or the next session.") if line else \
               f"Price {_pt(cur)} is extended above the {_pt(buy1)} entry: do not chase."
    out['Entry_State'], out['Entry_Note'] = state, note
    return out


def _confirmed_downturn(tail: pd.DataFrame) -> bool:
    """A majority of the bearish signals present on the bars after the session high."""
    if tail.empty:
        return False
    last = tail.iloc[-1]
    signals = [last.get('SAR_Trend') == -1,
               (last.get('EMA_9') or 0) < (last.get('EMA_20') or 0),
               (last.get('Close') or 0) < (last.get('VWAP') or 0),
               (last.get('MACD_Hist') or 0) < 0]
    return sum(bool(s) for s in signals) >= 3


def trend_cycle(session: pd.DataFrame) -> dict:
    """Live intraday trend, peak-broken detection, and the bounce-vs-exhausted sell-off call."""
    out = {'Intraday_Trend': '', 'Peak_Broken': False, 'Peak_Time': '', 'Break_Time': '',
           'Selloff_Type': 'n/a', 'Cycle_Note': ''}
    if session is None or len(session) < 8:
        return out
    df = classify_trend(calculate_indicators(session, intraday=True))
    smin = _minutes(df.index)
    cur = float(df['Close'].iloc[-1])
    hi = float(df['High'].max())
    peak_i = int(np.argmax(df['High'].to_numpy()))
    out['Intraday_Trend'] = str(df['Trend'].iloc[-1])
    out['Peak_Time'] = fmt_clock(smin[peak_i])
    after = df.iloc[peak_i + 1:]
    drop = 1 - cur / hi if hi else 0.0
    peak_broken = peak_i < len(df) - 2 and drop >= 0.01 and _confirmed_downturn(after)
    out['Peak_Broken'] = bool(peak_broken)
    if peak_broken:
        for i in range(peak_i + 1, len(df)):
            if _confirmed_downturn(df.iloc[peak_i + 1:i + 1]):
                out['Break_Time'] = fmt_clock(smin[i])
                break
        # bounce vs exhaustion: volume drying up + oversold + a reclaim attempt means a retest is possible
        sess_vol = df['Volume'].mean() or 1
        recent_vol = df['Volume'].iloc[-3:].mean()
        rsi = float(df['RSI_14'].iloc[-1]) if 'RSI_14' in df else np.nan
        above_vwap = (df['Close'].iloc[-1] or 0) >= (df['VWAP'].iloc[-1] or 0)
        higher_low = df['Low'].iloc[-1] > df['Low'].iloc[-3:-1].min() if len(df) >= 3 else False
        volume_fading = recent_vol < 0.7 * sess_vol
        if (volume_fading and (rsi != rsi or rsi < 40)) and (above_vwap or higher_low):
            out['Selloff_Type'] = 'Bounce likely'
            out['Cycle_Note'] = (f"Peaked {out['Peak_Time']} then rolled over; sellers are drying up and it is trying to "
                                 "hold - a bounce and retest of the highs is possible. Watch for a higher low and a VWAP reclaim.")
        elif recent_vol > sess_vol and not above_vwap and not higher_low:
            out['Selloff_Type'] = 'Exhausted'
            out['Cycle_Note'] = (f"Peaked {out['Peak_Time']} and selling hard on rising volume below VWAP: the buyers look "
                                 "gone for now, limited upside today. Don't try to catch it.")
        else:
            out['Selloff_Type'] = 'Holding'
            out['Cycle_Note'] = (f"Peaked {out['Peak_Time']} and pulling back; undecided - wait for either a VWAP reclaim "
                                 "(bounce) or a break of the session low (more downside).")
    else:
        trend = out['Intraday_Trend']
        if trend == 'Bullish':
            out['Cycle_Note'] = "Still trending up and has not peaked: trail the stop, let the targets work."
        elif trend == 'Bearish':
            out['Cycle_Note'] = "Trending down from the open: wait, no long setup yet."
        else:
            out['Cycle_Note'] = "Sideways / building: wait for the dip into the buy zone."
    return out


def analyze(bars: pd.DataFrame, plan: dict, now: datetime.datetime, chase_mode: str = 'halfway',
            atr: float | None = None, lookback_days: int = 10) -> dict:
    """All of the intraday fields for one pick, from its 5 minute bars."""
    result = {}
    result.update(timing_profile(bars, now, lookback_days))
    if plan.get('Session_Phase') in EXT_PREFIX:     # a pre-market / after-hours list row
        result.update(extended_profile(bars, now, plan['Session_Phase'], lookback_days))
    session = today_session(bars, now)
    result.update(live_state(session, plan, chase_mode, atr))
    result.update(trend_cycle(session))
    # fold the bounce timing window into the cycle note when we both expect a bounce and know when
    if result.get('Selloff_Type') == 'Bounce likely' and result.get('Bounce_Window'):
        result['Cycle_Note'] += f" A second push usually comes around {result['Bounce_Window']}."
    return result


INTRADAY_COLUMNS = ['Entry_State', 'Chase_Line', 'Entry_Note', 'Intraday_Trend', 'Peak_Broken',
                    'Peak_Time', 'Break_Time', 'Selloff_Type', 'Cycle_Note', 'Entry_Window',
                    'Peak_Window', 'Bounce_Window', 'Intraday_Last', 'Session_High', 'Session_Low',
                    'Timing_Days']
