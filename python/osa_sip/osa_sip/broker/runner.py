# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Runner mode (the owner's Trading_Plan, 2026-10-30: "chase massive gains from the runners in each session"): the trader
picks each session's biggest % gainers with real volume and buys the first pullback after a spike, instead of the
day trade list's planned levels. Pure functions on 5 minute bars, no I/O; off by default (runner_mode), so Public
trades as before.

Candidates  the session's movers list (sip_movers_<phase>.csv: the gainers screen) and the session's own list,
            ranked by the session gain measured on the bars: pre-market and the regular session from the previous
            regular close, after hours from today's 16:00 close; at least runner_min_gain_pct, the runner_top best
Volume      regular session: the last 3 closed bars average runner_min_bar_volume or more (the plan's 10K shares a
            1 minute candle = 50K a 5 minute bar); outside 9:30-16:00 Yahoo's bars carry no volume, so the list's
            session Volume (runner_min_session_volume) or a gainers-screen pick (it has its own volume floor)
Entry       the last closed bar is red (the pullback), after a spike (a green bar of runner_spike_pct or more in the
            last 6), its low holds the 9 EMA or the breakout level (the high before the spike), its volume is still
            elevated (at least the session's average bar), RSI 14 under runner_rsi_max and falling, and the price is
            at least runner_no_chase_pct under the session high
Levels      buy a limit runner_buy_pad_pct over the last price; stop runner_stop_buffer_pct under the lower of the
            pullback low and the 9 EMA; the resting target is pressure_cap_pct over the buy (the exits trail it)
Not financial advice: rules based estimates from past behavior.
"""

from __future__ import annotations

import datetime
import math

import pandas as pd

from . import plan_rules
from .strategy import num, px

OPEN, CLOSE = datetime.time(9, 30), datetime.time(16, 0)


TRAP_SHORT = 'trap_short'                # the Model of a failed-breakout short (short_trap, 11/24)
CONFIRM_BREAK = 'confirm_break'          # the Model of a confirmation entry (confirm_entry, 11/24)


def session_gain(bars: pd.DataFrame | None, now: datetime.datetime, phase: str | None) -> float | None:
    """The session's % gain at the last closed bar: from the previous regular close (pre-market and regular),
    from today's 16:00 close (after hours)."""
    df = plan_rules.bars_to(bars, now)
    if df.empty:
        return None
    t = df.index
    regular = df[(t.time >= OPEN) & (t.time < CLOSE)]
    if phase == 'post':
        ref = regular[regular.index.date == now.date()]
    else:
        ref = regular[regular.index.date < now.date()]
    if ref.empty:
        return None
    base = float(ref['Close'].iloc[-1])
    return (float(df['Close'].iloc[-1]) / base - 1) * 100 if base > 0 else None


def phase_bars(day: pd.DataFrame, phase: str | None) -> pd.DataFrame:
    """Today's bars of the session only."""
    if day.empty:
        return day
    t = day.index.time
    if phase == 'pre':
        return day[t < OPEN]
    if phase == 'post':
        return day[t >= CLOSE]
    return day[(t >= OPEN) & (t < CLOSE)]


def volume_ok(sess: pd.DataFrame, phase: str | None, row: dict, settings) -> str:
    """'' when the pick has real volume, else why not."""
    vol = sess['Volume'].fillna(0) if 'Volume' in sess else pd.Series(dtype=float)
    if phase == 'regular' and len(vol) >= 3 and vol.sum() > 0:
        avg = float(vol.iloc[-3:].mean())
        if avg < settings.runner_min_bar_volume:
            return f"runner: {avg:,.0f} shares a 5 minute bar, under {settings.runner_min_bar_volume:,.0f}"
        return ''
    listed = num(row.get('Volume'))
    if listed is not None and listed >= settings.runner_min_session_volume:
        return ''
    if num(row.get('Gainer_Change')) is not None:
        return ''                               # a gainers-screen pick: the screen has its own volume floor
    return 'runner: no volume to confirm the move'


def pullback(sess: pd.DataFrame, full: pd.DataFrame, settings) -> tuple[dict | None, str]:
    """(the entry read, '') when the last closed bar is a buyable pullback after a spike, else (None, why)."""
    if len(sess) < 4:
        return None, 'runner: not enough bars this session'
    bar = sess.iloc[-1]
    if not bar['Close'] < bar['Open']:
        return None, 'runner: waiting for a red candle (the pullback)'
    recent = sess.iloc[-7:-1]
    moves = (recent['Close'] / recent['Open'] - 1) * 100
    if moves.empty or moves.max() < settings.runner_spike_pct:
        return None, f"runner: no spike of {settings.runner_spike_pct:g}% or more in the last bars"
    spike_at = moves.idxmax()
    before = sess[sess.index < spike_at]
    breakout = float(before['High'].max()) if not before.empty else None
    ema9 = float(sess['Close'].ewm(span=9, adjust=False).mean().iloc[-1])
    holds = bar['Low'] >= ema9 or (breakout is not None and bar['Low'] >= breakout)
    if not holds:
        return None, f"runner: the pullback low {bar['Low']:.2f} broke the 9 EMA {ema9:.2f} and the breakout level"
    vol = sess['Volume'].fillna(0) if 'Volume' in sess else pd.Series(0.0, index=sess.index)
    if vol.sum() > 0 and bar['Volume'] < vol.mean():
        return None, 'runner: the pullback bar volume is under the session average'
    high = float(sess['High'].max())
    last = float(bar['Close'])
    if last > high * (1 - settings.runner_no_chase_pct / 100):
        return None, f"runner: {last:.2f} is within {settings.runner_no_chase_pct:g}% of the session high {high:.2f}"
    r = plan_rules.rsi(full['Close'].dropna())
    if len(r) >= 2:
        now_rsi, prev = float(r.iloc[-1]), float(r.iloc[-2])
        if now_rsi >= settings.runner_rsi_max:
            return None, f"runner: RSI {now_rsi:.0f} not under {settings.runner_rsi_max:g}"
        if now_rsi > prev:
            return None, f"runner: RSI {now_rsi:.0f} rising"
    return {'last': last, 'low': float(bar['Low']), 'ema9': ema9, 'breakout': breakout, 'high': high}, ''


def hod_break(sess: pd.DataFrame, settings) -> tuple[dict | None, str]:
    """(the entry read, '') when the last closed bar broke the session high of the bars before it and closed at or
    over that high (the break held), else (None, why)."""
    if len(sess) < 3:
        return None, 'runner: not enough bars this session'
    bar = sess.iloc[-1]
    prior = float(sess['High'].iloc[:-1].max())
    if not bar['High'] > prior:
        return None, f"runner: no break of the session high {prior:.4g}"
    if bar['Close'] < prior:
        return None, f"runner: the break of {prior:.4g} did not hold (close {bar['Close']:.4g})"
    if getattr(settings, 'hod_break_volume', 'off') == 'on' and 'Volume' in sess:      # a trap filter (11/24)
        vol = sess['Volume'].fillna(0).astype(float)
        if float(vol.iloc[-1]) < float(vol.iloc[:-1].mean()):
            return None, f"runner: the break of {prior:.4g} came on under the average volume"
    return {'last': float(bar['Close']), 'level': prior, 'high': float(bar['High'])}, ''


def session_vwap(sess: pd.DataFrame) -> float | None:
    """The session's volume weighted average price so far (typical price x volume over volume), None without volume."""
    if sess.empty or 'Volume' not in sess:
        return None
    v = sess['Volume'].fillna(0).astype(float)
    if float(v.sum()) <= 0:
        return None
    tp = (sess['High'].astype(float) + sess['Low'].astype(float) + sess['Close'].astype(float)) / 3
    return float((tp * v).sum() / v.sum())


def vwap_hold(sess: pd.DataFrame, settings) -> tuple[dict | None, str]:
    """The pre-market runner VWAP hold (list_runner_pre_vwap, 11/10): (the entry read, '') when the last closed bar
    pulled back to the session VWAP and held it - a low of the last list_runner_vwap_test_bars bars within
    list_runner_vwap_band_pct of the VWAP, the last bar green and closed over the VWAP, at least
    list_runner_vwap_no_chase_pct under the session high - with turnover (the session's dollar volume, close x volume,
    at least list_runner_vwap_min_dollar_volume); else (None, why)."""
    if len(sess) < 4:
        return None, 'vwap hold: not enough bars this session'
    vol = sess['Volume'].fillna(0).astype(float) if 'Volume' in sess else pd.Series(0.0, index=sess.index)
    dollars = float((sess['Close'].astype(float) * vol).sum())
    if dollars < settings.list_runner_vwap_min_dollar_volume:
        return None, f"vwap hold: ${dollars:,.0f} traded this session, under ${settings.list_runner_vwap_min_dollar_volume:,.0f}"
    vwap = session_vwap(sess)
    if vwap is None:
        return None, 'vwap hold: no volume for a VWAP'
    bar = sess.iloc[-1]
    last = float(bar['Close'])
    if not (bar['Close'] > bar['Open'] and last > vwap):
        return None, f"vwap hold: waiting for a green close over the VWAP {vwap:.4g}"
    test = sess.iloc[-max(1, int(settings.list_runner_vwap_test_bars)):]
    if float(test['Low'].min()) > vwap * (1 + settings.list_runner_vwap_band_pct / 100):
        return None, f"vwap hold: no pullback to the VWAP {vwap:.4g} in the last bars"
    high = float(sess['High'].max())
    if last > high * (1 - settings.list_runner_vwap_no_chase_pct / 100):
        return None, f"vwap hold: {last:.4g} is within {settings.list_runner_vwap_no_chase_pct:g}% of the session high"
    return {'last': last, 'vwap': vwap, 'low': float(test['Low'].min()), 'high': high, 'dollars': dollars}, ''


def vwap_levels(read: dict, settings) -> dict:
    """The plan row levels of a VWAP hold: the runner HOD model's (one buy runner_buy_pad_pct over the last price,
    target runner_target_pct over it, the time stop) with the stop list_runner_vwap_stop_pct under the lower of the
    VWAP and the pullback low, at most runner_stop_pct under the buy."""
    out = hod_levels({'last': read['last'], 'level': read['vwap'], 'high': read['high']}, settings)
    buy = out['Buy_Start']
    stop = px(max(min(read['vwap'], read['low']) * (1 - settings.list_runner_vwap_stop_pct / 100),
                  buy * (1 - settings.runner_stop_pct / 100)))
    out.update({'Stop_Exit': stop, 'Reward_Risk': round((out['Sell_Target_1'] - buy) / (buy - stop), 2) if buy > stop
                else math.nan, 'Runner_Vwap': round(read['vwap'], 4)})
    return out


def pullback_break(sess: pd.DataFrame) -> tuple[dict | None, str]:
    """The confirmation entry's read (confirm_entry, 11/24): (the read, '') when the last closed bar broke the high
    of a pullback bar (the bar before it closed under its open) and closed over that high, over the session VWAP, on
    at least the session's average bar volume; else (None, why)."""
    if len(sess) < 4:
        return None, 'confirm: not enough bars this session'
    bar, prev = sess.iloc[-1], sess.iloc[-2]
    if not prev['Close'] < prev['Open']:
        return None, 'confirm: no pullback bar before the last one'
    level = float(prev['High'])
    if not (bar['High'] > level and bar['Close'] > level):
        return None, f"confirm: no close over the pullback high {level:.4g}"
    vwap = session_vwap(sess)
    if vwap is None or not bar['Close'] > vwap:
        return None, 'confirm: the break is not over the VWAP'
    vol = sess['Volume'].fillna(0).astype(float) if 'Volume' in sess else None
    if vol is None or float(vol.iloc[-1]) < float(vol.iloc[:-1].mean()):
        return None, 'confirm: the break bar has under the average volume'
    return {'last': float(bar['Close']), 'level': level, 'low': float(min(prev['Low'], bar['Low'])), 'vwap': vwap}, ''


def confirm_levels(read: dict, row: dict, settings) -> dict:
    """The plan row levels of a confirmation entry: one marketable buy runner_buy_pad_pct over the last price, the stop
    runner_stop_buffer_pct under the pullback low, Target 1 the plan's own when it is at least confirm_target_r risk
    away, else confirm_target_r x the risk; Target 2 one more risk over Target 1."""
    buy = px(read['last'] * (1 + settings.runner_buy_pad_pct / 100))
    stop = px(read['low'] * (1 - settings.runner_stop_buffer_pct / 100))
    risk = buy - stop
    t1 = num(row.get('Sell_Target_1'))
    if risk <= 0:
        t1 = t2 = buy
    else:
        need = buy + settings.confirm_target_r * risk
        t1 = px(t1 if t1 is not None and t1 >= need else need)
        t2 = px(t1 + risk)
    return {'Buy_Start': buy, 'Add_Price': buy, 'Stop_Exit': stop, 'Sell_Target_1': t1, 'Sell_Target_2': t2,
            'Reward_Risk': round((t1 - buy) / risk, 2) if risk > 0 else math.nan,
            'Entry_Style': 'Full size', 'Direction': 'Bullish', 'Intraday_Trend': 'Bullish',
            'Intraday_Last': read['last'], 'Reference_Price': read['last'], 'Selloff_Type': 'n/a',
            'Peak_Broken': False, 'Higher_Low': True, 'Model': CONFIRM_BREAK, 'Confirm_Break_Level': read['level']}


def failed_breakout(sess: pd.DataFrame) -> tuple[dict | None, str]:
    """The trap short's read (short_trap, 11/24): (the read, '') when the bar before the last broke the session high
    of the bars before it and the last closed back under that high and under the bar before's close (the breakout
    failed); else (None, why)."""
    if len(sess) < 4:
        return None, 'trap: not enough bars this session'
    prior = float(sess['High'].iloc[:-2].max())
    spike, bar = sess.iloc[-2], sess.iloc[-1]
    if not spike['High'] > prior:
        return None, f"trap: no break of the session high {prior:.4g}"
    if not (bar['Close'] < prior and bar['Close'] < spike['Close']):
        return None, f"trap: the break of {prior:.4g} has not failed"
    return {'last': float(bar['Close']), 'level': prior, 'high': float(max(spike['High'], bar['High']))}, ''


def trap_short_levels(read: dict, settings) -> dict:
    """A trap short's levels: a SHORT limit runner_buy_pad_pct under the last price, the cover stop
    runner_stop_buffer_pct over the spike high, Cover Target 1 short_trap_target_r risks under the entry."""
    entry = px(read['last'] * (1 - settings.runner_buy_pad_pct / 100))
    stop = px(read['high'] * (1 + settings.runner_stop_buffer_pct / 100))
    risk = stop - entry
    t1 = px(max(entry - settings.short_trap_target_r * risk, 0.01)) if risk > 0 else entry
    return {'Short_Entry': entry, 'Stop_Cover': stop, 'Cover_Target_1': t1, 'Model': TRAP_SHORT,
            'Trap_Level': read['level']}


def hod_levels(read: dict, settings) -> dict:
    """The plan row levels of a HOD break: one buy runner_buy_pad_pct over the last price, the stop
    runner_stop_pct under it, one target runner_target_pct over it."""
    buy = px(read['last'] * (1 + settings.runner_buy_pad_pct / 100))
    stop = px(buy * (1 - settings.runner_stop_pct / 100))
    target = px(buy * (1 + settings.runner_target_pct / 100))
    return {'Buy_Start': buy, 'Add_Price': buy, 'Stop_Exit': stop, 'Sell_Target_1': target, 'Sell_Target_2': target,
            'Sell_Target_3': target, 'Sell_Target_4': target,
            'Reward_Risk': round((target - buy) / (buy - stop), 2) if buy > stop else math.nan,
            'Entry_Style': 'Full size', 'Direction': 'Bullish', 'Intraday_Trend': 'Bullish',
            'Intraday_Last': read['last'], 'Reference_Price': read['last'], 'Selloff_Type': 'n/a',
            'Peak_Broken': False, 'Higher_Low': True, 'Model': 'runner_hod', 'Runner_Break_Level': read['level']}


def levels(read: dict, settings) -> dict:
    """The plan row levels of a runner entry: one buy (no adds), the stop under the pullback, a far cap target."""
    buy = px(read['last'] * (1 + settings.runner_buy_pad_pct / 100))
    stop = px(min(read['low'], read['ema9']) * (1 - settings.runner_stop_buffer_pct / 100))
    cap = px(buy * (1 + settings.pressure_cap_pct / 100))
    return {'Buy_Start': buy, 'Add_Price': buy, 'Stop_Exit': stop, 'Sell_Target_1': cap, 'Sell_Target_2': cap,
            'Reward_Risk': round((cap - buy) / (buy - stop), 2) if buy > stop else math.nan,
            'Entry_Style': 'Full size', 'Direction': 'Bullish', 'Intraday_Trend': 'Bullish',
            'Intraday_Last': read['last'], 'Reference_Price': read['last'], 'Selloff_Type': 'n/a',
            'Peak_Broken': False, 'Higher_Low': True}


def upside_pct(row: dict) -> float | None:
    """The room up to the 52 week high in % of the price: Upside_Pct (the news runner detector's, from the
    screener facts), else High52_Dist (the movers list: how far under the 52 week high, as a fraction)."""
    up = num(row.get('Upside_Pct'))
    if up is not None:
        return up
    d = num(row.get('High52_Dist'))
    if d is not None and 0 < abs(d) < 1:
        return (1 / (1 - abs(d)) - 1) * 100
    return None


def strength(row: dict, settings, phase: str | None) -> int:
    """0-2: +1 for a session gain of 2x the minimum (+1 more at 4x), +1 for a news runner detector score of 5+,
    +1 for explode news, +1 for an upside of runner_upside_step_pct (50%) or more to the 52 week high (personal: a $1
    stock that can go $1-2 more buys the bigger step); at most 2."""
    s = 0
    up = upside_pct(row)
    if up is not None and settings.runner_upside_step_pct > 0 and up >= settings.runner_upside_step_pct:
        s += 1
    gain, need = num(row.get('Runner_Gain_Pct')), min_gain(settings, phase)
    if gain is not None and need > 0:
        s += (gain >= getattr(settings, 'runner_strength_gain_x', 2.0) * need) + \
            (gain >= getattr(settings, 'runner_strength_gain_x2', 4.0) * need)
    if (num(row.get('Runner_Score')) or 0) >= getattr(settings, 'runner_strength_score', 5):
        s += 1
    if str(row.get('News_Hot_Rating') or '') == 'explode':
        s += 1
    return min(int(getattr(settings, 'runner_strength_max', 2)), s)


def ladder_shares(row: dict, settings, phase: str | None, capital: float | None) -> tuple[int, str]:
    """(shares, why) of a runner buy on the share ladder (runner_ladder_shares by strength), capped by
    runner_max_capital_pct of capital, the risk to the stop (max_risk_per_trade) and runner_max_volume_pct of the
    session volume (Session_Volume, else Volume). (0, '') when the ladder is off."""
    ladder = [int(x) for x in (settings.runner_ladder_shares or []) if int(x) > 0]
    buy, stop = num(row.get('Buy_Start')), num(row.get('Stop_Exit'))
    if not ladder or not buy:
        return 0, ''
    k = min(strength(row, settings, phase), len(ladder) - 1)
    shares, why = ladder[k], [f"ladder step {k + 1}: {ladder[k]:,}"]
    if capital and settings.runner_max_capital_pct > 0:
        cap = int(capital * settings.runner_max_capital_pct / 100 // buy)
        if cap < shares:
            shares, why = cap, why + [f"{settings.runner_max_capital_pct:g}% of capital: {cap:,}"]
    if stop and buy > stop and settings.max_risk_per_trade > 0:
        cap = int(settings.max_risk_per_trade // (buy - stop))
        if cap < shares:
            shares, why = cap, why + [f"risk to the stop: {cap:,}"]
    vol = num(row.get('Session_Volume')) or num(row.get('Volume'))
    if vol and settings.runner_max_volume_pct > 0:
        cap = int(vol * settings.runner_max_volume_pct / 100)
        if cap < shares:
            shares, why = cap, why + [f"{settings.runner_max_volume_pct:g}% of the session volume: {cap:,}"]
    return max(0, shares), '; '.join(why)


def min_gain(settings, phase: str | None) -> float:
    """The session's own runner_min_gain_<phase>_pct when set, else runner_min_gain_pct."""
    own = getattr(settings, f'runner_min_gain_{phase}_pct', 0.0) if phase else 0.0
    return own if own and own > 0 else settings.runner_min_gain_pct


def candidates(movers: list[dict], session_rows: list[dict]) -> list[dict]:
    """The movers list and the session list, one row a ticker (the movers row first: it has the volume). A ticker in
    more than one keeps the first row and takes only the news fields it lacks (News_*, empty or missing) from the
    later rows: the session list's news rating reaches a movers row, so news_only and the explode strength see it
    (11/02: news_trader refused INO, explode news, as a runner with 'no explode / up_lot news'). Nothing else is
    taken (the list's Direction would add the bearish refusal to every runner)."""
    out, at = [], {}
    for r in list(movers) + list(session_rows):
        t = str(r.get('Ticker') or '').upper()
        if not t:
            continue
        if t not in at:
            at[t] = len(out)
            out.append(dict(r, Ticker=t))
            continue
        row = out[at[t]]
        for k, v in r.items():
            if k.startswith('News_') and row.get(k) in (None, '') and v not in (None, ''):
                row[k] = v
    return out


def plan_rows(cands: list[dict], bars_for, now: datetime.datetime, phase: str | None, settings, day) -> tuple[list, dict]:
    """(the runner plan rows to try, best gain first; {ticker: why skipped})."""
    ranked, skipped = [], {}
    for row in cands:
        t = row['Ticker']
        bars = bars_for(t)
        full = plan_rules.bars_to(bars, now)
        gain = session_gain(bars, now, phase)
        if gain is None:
            skipped[t] = 'runner: no bars'
            continue
        need = min_gain(settings, phase)
        if gain < need:
            skipped[t] = f"runner: session gain {gain:.1f}% under {need:g}%"
            continue
        ranked.append((gain, row, full))
    ranked.sort(key=lambda x: -x[0])
    out = []
    for gain, row, full in ranked[:settings.runner_top]:
        t = row['Ticker']
        sess = phase_bars(full[full.index.date == now.date()], phase)
        why = volume_ok(sess, phase, row, settings)
        read = None
        hod = getattr(settings, 'runner_entry', 'pullback') == 'hod_break'
        if not why:
            read, why = hod_break(sess, settings) if hod else pullback(sess, full, settings)
        if why:
            skipped[t] = why
            continue
        lv = hod_levels(read, settings) if hod else levels(read, settings)
        out.append({**row, **lv, 'Ticker': t, 'Session_Day': str(day), 'Session_Phase': phase,
                    'Day_Trade_Score': 100.0, 'Session_Score': 100.0, 'Runner_Gain_Pct': round(gain, 2),
                    'Entry_State': 'Runner HOD break' if hod else 'Runner pullback'})
    return out, skipped
