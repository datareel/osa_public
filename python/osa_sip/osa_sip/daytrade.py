# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Day trade top 10: the stocks in play most likely to be the next session's pre-market, market hours or
after hours gainers, each with a plan to buy low and sell high the same day.

Levels come from the stock's own behavior on its recent busy days (volume 1.5x its 20 day average or
more, or every day when there are too few), measured from the open:
  run-up = high / open - 1     how far it rose after the open
  dip    = 1 - low / open      how far it fell below the open first
and from the reference price: the latest pre-market price, else the latest after hours price, else
the last close.

  Start position  reference x (1 - dip 40th percentile)    the usual first dip - where you buy
  Add price       reference x (1 - dip 75th percentile)    a deeper dip to add a chunk into (see below)
  Stop / exit     reference x (1 - dip 90th percentile), at least 0.25 ATR under the add price
  Target 1..4     reference x (1 + run-up 50th / 70th / 85th / 95th percentile)
                  Target 1 is where the uptrend usually starts to pay, Target 4 the likely peak
Sell a quarter at each target; after Target 2, move the stop up to your blended cost.

Position sizing - NOT averaging down. A day trader never averages down a full position on a high-risk
play: it ends in a much wider loss far more often than not. The model balances the two disciplined
ways to work a dip instead, and picks one as the entry style:
  Full size   high-conviction bounce (clean setup, low collapse risk, not fighting the daily trend):
              take the whole planned size at the start price in one entry. If it loses the stop, exit
              in full and only re-enter lower on a FRESH bounce - never add to a loser. You give up
              the cheapest shares but you are all-in when the bounce you expected actually comes.
  Scale in    uncertain bounce, or price still trending down: buy a small first piece, then add fixed
              chunks down to the add price, total capped, the stop on the whole position. Chunking a
              small size down lowers (remediates) your cost per share for a higher return if the
              bounce comes, and caps the loss if the trade falls apart. You lose some upside on a
              sharp bounce off the first piece, but you are never over-committed into a falling price.
The live trend cycle (osa_sip/intraday.py) upgrades to Full size when a bounce is actually detected,
and holds off entirely when the sell-off looks exhausted.

Day trade score (0-100), long trades only:
  expected move   25  70th percentile run-up (12% or more scores full)
  volume          15  relative volume (5x or more scores full)
  catalyst        15  tagged news 15, other news 8; earnings in the next session adds 10
  momentum        15  after hours / pre-market move (5% or more full); else a close near the day high
  setup           10  the SIP long setup (SAR, MACD, trend, breakout)
  squeeze         10  float under 20M shares 5, short interest 15% of float or more 5
  price           10  $1-10 10, $10-20 7, $20-50 3: low priced stocks make bigger % moves
minus collapse warnings (overbought, a gap bigger than two average days, fading after hours, a bearish
daily trend). Offering / dilution news is a toxicity note (design rule 11/05: "The toxic rule is for holding more
than one day", "Not for trading decisions"): its warning, DT_Tox_Penalty and the Collapse_Risk it feeds stay
on the row, but it takes nothing off the score unless the params file's sip.toxicity_scoring is 'penalty'
(the old rule). The toxicity score (Toxicity, toxicity.py) is a column only and never ranks or gates a list.

Session lists (session_list): besides the blended list above, each run also builds the list for the
session it runs in, so pre-market, day and after-hours each get their own top 10 and their own method:
  day          the blended list as above (levels from the regular session's run-ups and dips)
  pre-market   ranked by Session_Score: half the day trade score plus this session's move (up to 35,
  after hours  20% or more scores full) and a session catalyst (earnings before the open / after the
               close, 10). Levels come from that session's OWN bars (intraday.extended_profile): from
               the latest pre-market / after-hours price, buy at the usual dip from the session's first
               trade, targets at 0.5 / 1 / 1.5 / 2 times the usual swing from the low to the high after
               it, the stop 0.6 swing (at least 1.5%) under the buy. Too few days with extended trading
               falls back to half the daily dip and run-up. Only stocks that traded in the session today
               qualify (no extended price, nothing to trade). Thin books: limit orders only.
Like the day list, the pre-market and after-hours lists hold up to settings.session_gainer_slots spots
(default: daytrade_gainer_slots) for the session's biggest gainers by session move (hold_gainer_slots): gainers
screen stocks up at least session_gainer_min_move (20%) in the session, so a stock up 90% before the open is on the Pre-market tab even when its session score is below the floor.
Hot picks (picks.py: manual entries and the Finviz feed) hold up to sip.pick_slots spots on the day list and on
the session lists (hold_pick_slots), after the gainer and news spots: a pick with a plan that passes the technical
gate (and the 3x ETF rule, the price floor - a gainer's - and no fresh down_lot / dumped news) and scores at least
sip.pick_min_score, manual picks first, then priority, then score (Pick_Slot).
Day_Trade_Score of a session row is its Session_Score (the daily score is kept in Day_Score), so
the cards, charts and the trader read every list the same way. Session_Day is the day it is traded:
today, also for the after-hours list (the blended list after 4 PM is for the next session).

Not financial advice: these are rules based estimates from past behavior, not predictions.
"""

from __future__ import annotations

import datetime
import math
import re

import numpy as np
import pandas as pd

from . import techcheck, toxicity
from .regression import apply as regression

MARKET_TZ = 'America/New_York'
DILUTION_RE = re.compile(r'offering|dilut|warrant|reverse split|shelf|at-the-market|\bATM\b|private placement',
                         re.IGNORECASE)
SELL_SHARE = '25%'


def _f(value):
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(v) or math.isinf(v) else v


# The day trade lists' live rules (model_params.SIP_DEFAULTS, the params file's "sip" block): set by build() /
# session_list() from the run's settings (use()); the defaults are today's values.
from . import model_params as _mp
DT = _mp.SIP_DEFAULTS


def use(settings) -> None:
    global DT
    DT = _mp.sip_of(settings)


def _steps(value, steps):
    if value is None:
        return 0.0
    for threshold, points in steps:
        if value >= threshold:
            return float(points)
    return 0.0


def daily_profile(df: pd.DataFrame, lookback: int = 60) -> dict:
    """Run-up and dip percentiles from the open, the average daily range and where the last bar closed."""
    d = df.iloc[-lookback:].copy()
    d = d[(d['Open'] > 0) & (d['High'] >= d['Low'])]
    avg20 = df['Volume'].rolling(20).mean().shift(1).reindex(d.index)
    busy = d[d['Volume'] >= 1.5 * avg20]
    sample = busy if len(busy) >= 12 else d
    runup = (sample['High'] / sample['Open'] - 1).clip(lower=0)
    dip = (1 - sample['Low'] / sample['Open']).clip(lower=0)
    prev_close = df['Close'].shift(1).reindex(d.index)
    adr = ((d['High'] - d['Low']) / prev_close).iloc[-10:].mean()
    last = df.iloc[-1]
    span = float(last['High'] - last['Low'])
    out = {f'Runup_P{p}': float(runup.quantile(p / 100)) for p in (50, 70, 85, 95)}
    out.update({f'Dip_P{p}': float(dip.quantile(p / 100)) for p in (40, 75, 90)})
    out.update({'Profile_Days': int(len(sample)), 'Profile_Busy_Days': bool(len(busy) >= 12),
                'ADR_Pct': float(adr) if adr == adr else np.nan,
                'Close_Location': float((last['Close'] - last['Low']) / span) if span > 0 else np.nan})
    return out


def next_session(now: datetime.datetime) -> tuple[datetime.date, str]:
    """The trading session the plan is for: today before 4 PM on a weekday, else the next weekday.
    (Market holidays are not known here.)"""
    local = pd.Timestamp(now).tz_localize(MARKET_TZ) if pd.Timestamp(now).tzinfo is None \
        else pd.Timestamp(now).tz_convert(MARKET_TZ)
    day = local.normalize()
    if local.weekday() < 5 and local.hour < 16:
        return day.date(), 'today'
    nxt = (day + pd.offsets.BDay(1)).date()
    return nxt, 'next session'


def extended_hours(bars: pd.DataFrame, now: datetime.datetime) -> dict:
    """
    From 5 minute bars with pre-market and after hours: the last regular close, the after hours move
    after it, today's pre-market move, and the volume of the last regular hour against the session
    average. Times are US Eastern.
    """
    out = {'AH_Last': np.nan, 'AH_Change': np.nan, 'PM_Last': np.nan, 'PM_Change': np.nan, 'PM_High': np.nan,
           'Last_Hour_Volume_Ratio': np.nan, 'Regular_Close': np.nan}
    if bars is None or bars.empty:
        return out
    idx = bars.index
    if idx.tz is None:
        idx = idx.tz_localize(MARKET_TZ)
    bars = bars.set_axis(idx.tz_convert(MARKET_TZ))
    minutes = bars.index.hour * 60 + bars.index.minute
    regular = bars[(minutes >= 570) & (minutes < 960)]
    if regular.empty:
        return out
    last_day = regular.index[-1].normalize()
    session = regular[regular.index.normalize() == last_day]
    close = float(session['Close'].iloc[-1])
    out['Regular_Close'] = close
    after = bars[(bars.index.normalize() == last_day) & (minutes >= 960)]
    if not after.empty:
        out['AH_Last'] = float(after['Close'].iloc[-1])
        out['AH_Change'] = out['AH_Last'] / close - 1
    later = bars[(bars.index.normalize() > last_day) & (minutes < 570)]
    if not later.empty:
        out['PM_Last'] = float(later['Close'].iloc[-1])
        out['PM_High'] = float(later['High'].max())
        out['PM_Change'] = out['PM_Last'] / close - 1
    hourly = session['Volume'].sum() / max(len(session) / 12, 1)
    last_hour = session[session.index.hour == 15]['Volume'].sum()
    out['Last_Hour_Volume_Ratio'] = float(last_hour / hourly) if hourly else np.nan
    return out


def provisional_bar(bars: pd.DataFrame, now: datetime.datetime) -> dict | None:
    """Today's daily bar so far from the 5 minute bars with extended hours (US Eastern): open = today's first bar,
    high / low / close / volume through the latest bar; None when today has no bar. build() scores a row again on it
    (pipeline.reanalyze, sip.provisional_bar) when its daily bars end before today: before the open, and at 9:30."""
    if bars is None or getattr(bars, 'empty', True):
        return None
    t = pd.Timestamp(now)
    t = t.tz_localize(MARKET_TZ) if t.tzinfo is None else t.tz_convert(MARKET_TZ)
    idx = bars.index if bars.index.tz is not None else bars.index.tz_localize(MARKET_TZ)
    on = np.asarray(idx.tz_convert(MARKET_TZ).strftime('%Y%m%d').astype(int)) == int(t.strftime('%Y%m%d'))
    if not on.any():
        return None
    today = bars[on]
    vol = float(today['Volume'].sum())
    return {'date': t.strftime('%Y-%m-%d'), 'o': float(today['Open'].iloc[0]), 'h': float(today['High'].max()),
            'l': float(today['Low'].min()), 'c': float(today['Close'].iloc[-1]), 'v': vol}


def open_carry_move(bars: pd.DataFrame, now: datetime.datetime, interval_min: int = 5):
    """A regular-session run before any of today's regular bars is complete (the 9:30 run: only the 9:30 bar, still
    forming): the last price against the previous session's regular close, the move the pre-market gainer spots
    carry into this run (hold_gainer_slots, sip.open_gainer_carry); else None. Times US Eastern, whole minutes."""
    if bars is None or getattr(bars, 'empty', True):
        return None
    t = pd.Timestamp(now)
    t = t.tz_localize(MARKET_TZ) if t.tzinfo is None else t.tz_convert(MARKET_TZ)
    now_min = t.hour * 60 + t.minute
    if not 570 <= now_min < 960:
        return None
    idx = bars.index if bars.index.tz is not None else bars.index.tz_localize(MARKET_TZ)
    idx = idx.tz_convert(MARKET_TZ)
    minutes = np.asarray(idx.hour * 60 + idx.minute)
    days = np.asarray(idx.strftime('%Y%m%d').astype(int))
    today = int(t.strftime('%Y%m%d'))
    on = days == today
    if not on.any() or ((minutes >= 570) & (minutes + interval_min <= now_min) & on).any():
        return None
    prev = (days < today) & (minutes >= 570) & (minutes < 960)
    if not prev.any():
        return None
    close = float(bars['Close'].to_numpy()[prev][-1])
    return float(bars['Close'].to_numpy()[on][-1]) / close - 1 if close else None


def earnings_timing(info: dict, session_day: datetime.date) -> str:
    """'before open' / 'after close' when the next earnings report falls on the plan's session (or
    'yesterday after close' when it came out after the last close), else ''."""
    epoch = _f((info or {}).get('earningsTimestamp') or (info or {}).get('earningsTimestampStart'))
    if epoch is None:
        return ''
    when = pd.Timestamp(epoch, unit='s', tz='UTC').tz_convert(MARKET_TZ)
    minutes = when.hour * 60 + when.minute
    if when.date() == session_day:
        return 'before open' if minutes < 570 else 'after close' if minutes >= 960 else 'during the session'
    previous = (pd.Timestamp(session_day) - pd.offsets.BDay(1)).date()
    if when.date() == previous and minutes >= 960:
        return 'yesterday after close'
    return ''


def score(row: dict) -> dict:
    """The day trade score parts, collapse warnings and session labels for one analyzed stock."""
    ext_move = max([v for v in (_f(row.get('PM_Change')), _f(row.get('AH_Change'))) if v is not None], default=None)
    price = _f(row.get('Reference_Price')) or _f(row.get('Close')) or 0
    earnings = row.get('Earnings_Timing') or ''
    parts = {
        'DT_Move': _steps(_f(row.get('Runup_P70')), DT['dt_move_steps']),
        'DT_Volume': _steps(_f(row.get('RVOL')), DT['dt_volume_steps']),
        'DT_Catalyst': min(DT['dt_catalyst_max'], (DT['dt_catalyst_tagged'] if row.get('Tagged_News_Count') else
                                                   DT['dt_catalyst_news'] if row.get('News_Count') else 0)
                           + (DT['dt_catalyst_earnings'] if earnings else 0)),
        'DT_Momentum': (_steps(ext_move, DT['dt_momentum_ext_steps']) if ext_move is not None and ext_move > 0
                        else _steps(_f(row.get('Close_Location')), DT['dt_momentum_close_steps'])),
        'DT_Setup': round(DT['dt_setup_points'] * (_f(row.get('Setup_Score')) or 0) / DT['dt_setup_scale'], 1)
        if row.get('Side') == 'Long' else 0.0,
        'DT_Squeeze': min(DT['dt_squeeze_max'], (DT['dt_small_float_points'] if (_f(row.get('Float_Shares')) or 1e12)
                                                 < DT['dt_small_float'] else 0)
                          + (DT['dt_short_points'] if (_f(row.get('Short_Percent_Of_Float')) or 0) >= DT['dt_short_float']
                             else 0)),
        'DT_Price': next((float(pts) for lo, hi, pts in DT['dt_price_bands'] if lo <= price < hi), 0.0),
    }

    warnings, penalty = [], 0
    rsi = _f(row.get('RSI_14'))
    if rsi is not None and rsi >= DT['dt_rsi_overbought']:
        warnings.append(f"Overbought (RSI {rsi:.0f}): it can reverse fast; take profits early")
        penalty += DT['dt_rsi_penalty']
    adr = _f(row.get('ADR_Pct'))
    if ext_move is not None and adr and ext_move >= DT['dt_gap_adr_x'] * adr:
        warnings.append(f"Gap of {ext_move:+.0%} is more than two average days: gap-and-fade risk, "
                        "do not chase the open")
        penalty += DT['dt_gap_penalty']
    ah = _f(row.get('AH_Change'))
    if ah is not None and ah <= DT['dt_ah_fade'] and (_f(row.get('Change')) or 0) > 0:
        warnings.append(f"Fading after hours ({ah:+.1%}) after an up day: buyers are leaving")
        penalty += DT['dt_ah_penalty']
    headline = f"{row.get('Latest_News') or ''} {row.get('News_Tags') or ''}"
    tox_penalty = 0     # the toxicity part (dilution / offering news): a note unless toxicity_scoring is 'penalty'
    if DILUTION_RE.search(headline):
        warnings.append("Offering / dilution news: new shares usually push the price down - sell into strength")
        tox_penalty += DT['dt_dilution_penalty']
    if row.get('Direction') == 'Bearish':
        warnings.append("The daily trend is bearish: only a quick bounce trade, no holding")
        penalty += DT['dt_bearish_penalty']
    risk_penalty = penalty + tox_penalty          # the collapse risk note counts both, as before
    if DT.get('toxicity_scoring', 'info') == 'penalty':
        penalty += tox_penalty

    total = max(0.0, sum(parts.values()) - penalty)
    news_pts = min(total, max(0.0, parts['DT_Catalyst'] - (DT['dt_catalyst_earnings'] if earnings else 0)))   # not news
    risk = 'High' if risk_penalty >= DT['dt_high_risk_penalty'] or len(warnings) >= DT['dt_high_risk_warnings'] else \
        'Moderate' if warnings else 'Low'

    sessions = []
    if (ext_move is not None and ext_move >= DT['dt_pre_market_ext']) or earnings in ('before open', 'yesterday after close'):
        sessions.append('Pre-market')
    if (row.get('Side') == 'Long' and (_f(row.get('RVOL')) or 0) >= DT['dt_session_rvol']) or row.get('Breakout') == 'Up' \
            or earnings == 'during the session' or not sessions:
        sessions.append('Market hours')
    if earnings == 'after close':
        sessions.append('After hours')
    return {'Day_Trade_Score': round(total, 1), 'DT_Penalty': float(penalty), 'DT_Tox_Penalty': float(tox_penalty), **parts,
            'News_Points': round(news_pts, 1), 'Tech_Points': round(total - news_pts, 1),
            'Collapse_Risk': risk, 'Warnings': warnings, 'Sessions': sessions}


PLAN_LEVELS = ('Buy_Start', 'Add_Price', 'Stop_Exit', 'Sell_Target_1', 'Sell_Target_2', 'Sell_Target_3', 'Sell_Target_4')
PLAN_KEYS = PLAN_LEVELS + ('Average_Entry', 'Gain_To_Peak_Pct', 'Gain_To_T2_From_Average_Pct', 'Risk_From_Average_Pct',
                           'Reward_Risk', 'Resistance', 'Entry_Style', 'Entry_Style_Note', 'Exit_Rules')


def tick_round(x: float) -> float:
    """A plan level at the order tick: 4 decimals under $1, 2 from $1 up (broker/strategy.px, the trader's order
    prices, and regression/apply._r; 2 decimals made a sub-$1 stop or Target 1 equal to the buy). Reference_Price
    too (11/14): at 2 decimals a 0.0221 last read 0.02 and 0.0463 read 0.05, 3-18 % off the levels made from it."""
    return round(x, 4) if x < 1 else round(x, 2)


def _pt(x: float) -> str:
    """A level as text at its tick (4 decimals under $1)."""
    return f"{x:.4f}" if abs(x) < 1 else f"{x:.2f}"


def plan_problem(levels: dict, stop_raw: float | None = None) -> str:
    """
    The plan sanity guard: '' when a long plan can be traded - every level over 0 and
    Stop_Exit < Buy_Start < Sell_Target_1 <= Sell_Target_2 (the levels as written, at the order tick) - else the reason
    in plain words. stop_raw: the stop before the 0.01 floor, so a stop under zero is not hidden by the floor
    (11/07: WFF's daily bars of 10/09-10/14, 52 -> 1,265 -> 4, left an ATR of 36.70 on a 1.31 price).
    A row with a problem gets no plan: it is never listed, so the trader never sees it.
    """
    v = {k: _f(levels.get(k)) for k in PLAN_LEVELS}
    missing = [k for k in ('Buy_Start', 'Stop_Exit', 'Sell_Target_1', 'Sell_Target_2') if v[k] is None]
    if missing:
        return 'no ' + ', '.join(missing)
    why = []
    if stop_raw is not None and stop_raw <= 0:
        why.append(f"stop {_pt(stop_raw)} at or under 0")
    low = [f"{k} {_pt(x)}" for k, x in v.items() if x is not None and x <= 0]
    if low:
        why.append('at or under 0: ' + ', '.join(low))
    buy, stop, t1, t2 = v['Buy_Start'], v['Stop_Exit'], v['Sell_Target_1'], v['Sell_Target_2']
    if stop >= buy:
        why.append(f"stop {_pt(stop)} at or above the buy {_pt(buy)}")
    if t1 <= buy:
        why.append(f"Target 1 {_pt(t1)} at or under the buy {_pt(buy)}")
    if t2 < t1:
        why.append(f"Target 2 {_pt(t2)} under Target 1 {_pt(t1)}")
    return '; '.join(why)


def no_plan(row: dict, log, where: str) -> bool:
    """The guard on a planned row (plan_problem, or plan()'s own Plan_Problem): a bad plan is taken off the row
    (no Buy_Start, so no list and no trade), its reason kept in Plan_Problem and logged. True when dropped."""
    why = row.get('Plan_Problem') or (plan_problem(row) if row.get('Buy_Start') else '')
    if not why:
        return False
    for k in PLAN_KEYS:
        row.pop(k, None)
    row['Plan_Problem'] = why
    log.warning("%s: no plan (%s): %s", row.get('Ticker'), where, why)
    return True


def plan(row: dict) -> dict:
    """Buy, cost-remediation add, stop, the four sell targets and the entry style (see module notes).
    A plan that fails the sanity guard (plan_problem) is {'Plan_Problem': reason} instead."""
    p0 = _f(row.get('Reference_Price')) or _f(row.get('Close'))
    atr = _f(row.get('ATR_14')) or 0
    get = lambda k: max(_f(row.get(k)) or 0.0, 0.0)   # noqa: E731
    if not p0:
        return {}
    buy1 = p0 * (1 - get('Dip_P40'))
    add = min(p0 * (1 - get('Dip_P75')), buy1 - DT['plan_add_atr'] * atr)
    stop = min(p0 * (1 - get('Dip_P90')), add - DT['plan_stop_atr'] * atr)
    targets = [p0 * (1 + get(f'Runup_P{p}')) for p in (50, 70, 85, 95)]
    targets[0] = max(targets[0], buy1 + DT['plan_t1_atr'] * atr)    # Target 1 always above the start position
    for i in range(1, 4):                                      # and each target above the one before
        targets[i] = max(targets[i], targets[i - 1] + DT['plan_t_step_atr'] * atr)
    avg = (buy1 + add) / 2
    resistance = sorted(v for v in (_f(row.get('High_20')), _f(row.get('High_52W')), _f(row.get('PM_High')))
                        if v and targets[0] < v < targets[3])
    out = {'Reference_Price': tick_round(p0), 'Buy_Start': tick_round(buy1), 'Add_Price': tick_round(add),
           'Stop_Exit': tick_round(max(stop, 0.01)), 'Average_Entry': tick_round(avg),
           **{f'Sell_Target_{i + 1}': tick_round(t) for i, t in enumerate(targets)}}
    why = plan_problem(out, stop)
    if why:
        return {'Plan_Problem': why}
    out.update({
           'Gain_To_Peak_Pct': round(targets[3] / buy1 - 1, 4),
           'Gain_To_T2_From_Average_Pct': round(targets[1] / avg - 1, 4),
           'Risk_From_Average_Pct': round(1 - stop / avg, 4),
           'Resistance': round(resistance[0], 2) if resistance else np.nan})
    risk = avg - stop
    out['Reward_Risk'] = round((targets[1] - avg) / risk, 2) if risk > 0 else np.nan
    out.update(entry_style(row, out))
    return out


def entry_style(row: dict, plan: dict, selloff: str | None = None) -> dict:
    """
    The disciplined entry style for a pick and the one-line plan that balances the two valid ways to
    work a dip (see the module notes). `selloff` is the live sell-off call (osa_sip/intraday.py) when
    known: 'Bounce likely' forces Full size, 'Exhausted' holds off; otherwise a static conviction read
    (day trade score, collapse risk, reward/risk, daily direction) decides.
    """
    buy1, add, stop = _f(plan.get('Buy_Start')), _f(plan.get('Add_Price')), _f(plan.get('Stop_Exit'))
    if buy1 is None:
        return {'Entry_Style': '', 'Entry_Style_Note': ''}
    if selloff == 'Exhausted':
        return {'Entry_Style': 'Hold off',
                'Entry_Style_Note': ("Sell-off looks exhausted: no bounce edge right now. Don't start a "
                                     "position - wait for sellers to dry up and a VWAP reclaim, or move on.")}
    score = _f(row.get('Day_Trade_Score')) or 0
    rr = _f(row.get('Reward_Risk'))
    bearish = row.get('Direction') == 'Bearish'
    full = (row.get('Collapse_Risk') == 'Low' and score >= DT['entry_full_score'] and not bearish
            and (rr is None or rr >= DT['entry_full_rr']))
    if selloff == 'Bounce likely':
        full = True
    if full:
        note = (f"High-conviction bounce: take your full planned size at {buy1:.2f} in one entry, not a "
                f"scale-in. If it loses {stop:.2f} exit in full and only re-enter lower on a fresh bounce "
                f"- never add to a loser.")
        return {'Entry_Style': 'Full size', 'Entry_Style_Note': note}
    note = (f"Uncertain bounce: scale in to remediate your cost per share. Buy a small first piece (about "
            f"a third) at {buy1:.2f}, add about a third at {add:.2f}, keep a third for a flush toward "
            f"{stop:.2f}. A small size chunked down lowers your average cost - cost-per-share remediation, "
            f"not averaging down a full position - and the whole position still exits at {stop:.2f}.")
    return {'Entry_Style': 'Scale in', 'Entry_Style_Note': note}


def exit_rules(row: dict, session_day: datetime.date) -> list[str]:
    """Plain exit instructions for the card."""
    rules = [f"EXIT the whole position if it trades below {row['Stop_Exit']:.2f} - never add below it: "
             f"{row['Add_Price']:.2f} is the lowest cost-remediation add, past the stop the trade is wrong, "
             f"not cheaper.",
             f"After Target 2 ({row['Sell_Target_2']:.2f}) move the stop up to your blended cost "
             f"({row['Average_Entry']:.2f}): never let a winner turn into a loss."]
    if _f(row.get('Resistance')):
        rules.append(f"Expect sellers near {row['Resistance']:.2f} (recent high): take profits into it.")
    last = 'by 7:55 PM (after hours)' if 'After hours' in row.get('Sessions', []) else 'by 3:55 PM'
    rules.append(f"It is a day trade: be out {last} on {session_day:%a %b} {session_day.day}, win or lose.")
    return rules


def session_move(row: dict, phase: str):
    """The stock's move in the current extended session: the pre-market move before the open, the
    after-hours move after the close (from its 5 minute bars), else the gainers screen's change.
    After the close the screen's change can still be the regular-session day move (right at 4 PM, and
    for a stock that has not traded after hours yet), so a pick whose bars came back without an
    after-hours trade has no after-hours move: a day winner must not hold an after-hours gainer spot."""
    measured = _f(row.get('PM_Change')) if phase == 'pre' else _f(row.get('AH_Change')) if phase == 'post' else None
    if measured is not None:
        return measured
    bars = row.get('_bars')
    if phase == 'post' and bars is not None and not getattr(bars, 'empty', True):
        return None
    return _f(row.get('Gainer_Change'))


def session_gainer_slots(settings) -> int:
    """The spots the pre-market / after-hours session lists hold for that session's biggest gainers:
    settings.session_gainer_slots, or settings.daytrade_gainer_slots when it is negative (the default)."""
    slots = getattr(settings, 'session_gainer_slots', -1)
    return getattr(settings, 'daytrade_gainer_slots', 0) if slots is None or slots < 0 else slots


def hold_gainer_slots(keep: list[dict], pool: list[dict], now: datetime.datetime, settings, log,
                      slots: int | None = None, key: str = 'Day_Trade_Score', where: str = 'the day trade list',
                      min_move: float | None = None, screened_only: bool = False) -> list[dict]:
    """
    In the extended hours (pre-market before 9:30, after hours from 4 PM), make sure the list carries
    the session's `slots` (default settings.daytrade_gainer_slots) BIGGEST gainers: the stocks with a plan
    whose move this session (session_move) is at least settings.movers_min_change, ranked by that move.
    The day trade score leans on history (run-ups, relative volume, setup), so a stock gapping 25% before
    the open often scores below yesterday's busy names, and yesterday's names that tick up 2-3% before
    the open must not count as "the gainers" in its place. Each top gainer missing from the list takes the
    place of the lowest scored pick (by `key`) that is not one; the list then stays ordered by `key`.
    Regular hours are unchanged. The day trade list (build) and the session lists (session_list, with
    session_gainer_slots and the session score) both hold them, each from its own eligible pool.
    """
    from .report_movers import session_phase
    slots = getattr(settings, 'daytrade_gainer_slots', 0) if slots is None else slots
    top = settings.daytrade_top
    phase = session_phase(now)
    # the 9:30 run (no regular bar complete yet, open_carry_move): the pre-market gainer spots carry over (11/05: LABT
    # was off every list at 9:30 and back at 9:35), by the move to the open; sip.open_gainer_carry false: none
    carry = phase == 'regular' and DT.get('open_gainer_carry', True)
    if slots <= 0 or (phase == 'regular' and not carry):
        return keep
    move = (lambda r: _f(r.get('_carry_move'))) if carry else (lambda r: session_move(r, phase))   # noqa: E731
    floor = getattr(settings, 'movers_min_change', 0.02) if min_move is None else min_move
    ranked = sorted((r for r in pool if r.get('Buy_Start') and (move(r) or 0) >= floor
                     and (not screened_only or _f(r.get('Gainer_Change')) is not None)),
                    key=lambda r: (-move(r), r['Ticker']))
    held = ranked[:min(slots, top)]
    if not held:
        return keep
    held_ids = {id(r) for r in held}
    label = 'Pre-market' if phase in ('pre', 'regular') else 'After hours'
    for r in held:
        r['Gainer_Slot'] = True
        # first, so the card's "Top ... gainer" badge names this session (report._daytrade_card)
        r['Sessions'] = [label] + [s for s in r['Sessions'] if s != label]
    kept = {id(r) for r in keep}
    extra = [r for r in held if id(r) not in kept]
    for r in extra:
        log.info("  %s gainer %s (%+.1f%%, score %.1f) holds a spot on %s", 'pre (open carry)' if carry else phase,
                 r['Ticker'], 100 * move(r), _f(r.get(key)) or 0, where)
    # Drop the lowest scored picks that are not top gainers to make room, then order by score again.
    order = lambda r: (-(_f(r.get(key)) or 0), r['Ticker'])     # noqa: E731
    others = sorted((r for r in keep if id(r) not in held_ids), key=order)
    keep = held + others[:max(0, top - len(held))]
    keep.sort(key=order)
    return keep


def price_floor(row: dict, settings) -> float:
    """min_price, or news_min_price for a news hot pick (explode / up_lot news): sub-dollar news runners are listed;
    a session gainer (the gainers screens, Gainer_Change) down to gainers_min_price (1.00 by default: no change)."""
    from .news_source import UP_RATINGS
    floor = settings.min_price
    if getattr(settings, 'news_hot', True) and row.get('News_Hot_Rating') in UP_RATINGS:
        floor = min(floor, getattr(settings, 'news_min_price', floor))
    if _f(row.get('Gainer_Change')) is not None or is_pick(row):    # a hot pick: as a gainer
        floor = min(floor, getattr(settings, 'gainers_min_price', floor))
    return floor


def news_blocked(row: dict, settings) -> bool:
    """Fresh down_lot / dumped news (the news hot list) keeps a stock off the long lists."""
    from .news_source import DOWN_RATINGS
    return bool(getattr(settings, 'news_hot', True) and getattr(settings, 'news_hot_block_down', True)
                and row.get('News_Hot_Rating') in DOWN_RATINGS)


def hold_news_slots(keep: list[dict], candidates: list[dict], key: str, settings, log, label: str) -> list[dict]:
    """
    News hot picks (pipeline.add_news_hot / mark_news_hot): up to settings.daytrade_news_slots stocks with fresh
    explode / up_lot news whose plan scores at least settings.news_hot_min_score (by `key`: the day trade or the
    session score) hold a spot on the list, strongest news first, then score. Each one missing takes the place of
    the lowest scored pick that is not a hot pick (nor a gainer slot); the list then stays ordered by score.
    """
    from .news_source import SCORES, UP_RATINGS
    slots, top = getattr(settings, 'daytrade_news_slots', 0), settings.daytrade_top
    if slots <= 0 or not getattr(settings, 'news_hot', True):
        return keep
    floor = getattr(settings, 'news_hot_min_score', 35.0)
    hot = sorted((r for r in candidates if r.get('News_Hot_Rating') in UP_RATINGS and r.get('Buy_Start')
                  and (_f(r.get(key)) or 0) >= floor and not news_blocked(r, settings)),
                 key=lambda r: (-SCORES[r['News_Hot_Rating']], -(_f(r.get(key)) or 0), r['Ticker']))[:min(slots, top)]
    if not hot:
        return keep
    for r in hot:
        r['News_Slot'] = True
    kept = {id(r) for r in keep}
    for r in hot:
        if id(r) not in kept:
            log.info("  %s news hot pick %s (%s: %s, score %.1f) holds a spot", label, r['Ticker'],
                     r['News_Hot_Rating'], str(r.get('News_Hot_Title', ''))[:80], _f(r.get(key)) or 0)
    hot_ids = {id(r) for r in hot}
    fixed = [r for r in keep if r.get('Gainer_Slot') and id(r) not in hot_ids]
    others = sorted((r for r in keep if id(r) not in hot_ids and not r.get('Gainer_Slot')),
                    key=lambda r: (-(_f(r.get(key)) or 0), r['Ticker']))
    keep = hot + fixed + others[:max(0, top - len(hot) - len(fixed))]
    keep = keep[:top]
    keep.sort(key=lambda r: (-(_f(r.get(key)) or 0), r['Ticker']))
    return keep


def is_pick(row: dict) -> bool:
    """A hot pick's row (picks.mark_pick): Pick_Source text (a row of the results frame has NaN, not a pick)."""
    v = row.get('Pick_Source')
    return isinstance(v, str) and bool(v)


def hold_pick_slots(keep: list[dict], candidates: list[dict], key: str, settings, log, label: str) -> list[dict]:
    """
    Hot picks (picks.py; Pick_Source set by pipeline / picks.mark_pick) that are not on the list on their own: up to
    sip.pick_slots of them with a plan that passed the gate (`candidates`), no fresh down_lot / dumped news and a `key`
    score of at least sip.pick_min_score hold a spot (Pick_Slot), manual picks first, then priority, then score. Each
    takes the place of the lowest scored pick that holds no spot (gainer, news or pick); the list then stays ordered
    by score. A pick already on the list keeps its place and uses no spot.
    """
    slots, top = int(DT.get('pick_slots', 0) or 0), settings.daytrade_top
    if slots <= 0:
        return keep
    floor = float(DT.get('pick_min_score', 0.0) or 0.0)
    kept = {id(r) for r in keep}
    picks = sorted((r for r in candidates if is_pick(r) and id(r) not in kept and r.get('Buy_Start')
                    and (_f(r.get(key)) or 0) >= floor and not news_blocked(r, settings)),
                   key=lambda r: (0 if str(r['Pick_Source']).startswith('manual:') else 1,
                                  -(_f(r.get('Pick_Priority')) or 0), -(_f(r.get(key)) or 0), r['Ticker']))[:min(slots, top)]
    if not picks:
        return keep
    for r in picks:
        r['Pick_Slot'] = True
        log.info("  %s hot pick %s (%s: %s, score %.1f) holds a spot", label, r['Ticker'], r['Pick_Source'],
                 str(r.get('Pick_Reason', ''))[:80], _f(r.get(key)) or 0)
    held = lambda r: r.get('Gainer_Slot') or r.get('News_Slot') or r.get('Pick_Slot')     # noqa: E731
    fixed = [r for r in keep if held(r)]
    others = sorted((r for r in keep if not held(r)), key=lambda r: (-(_f(r.get(key)) or 0), r['Ticker']))
    keep = picks + fixed + others[:max(0, top - len(picks) - len(fixed))]
    keep = keep[:top]
    keep.sort(key=lambda r: (-(_f(r.get(key)) or 0), r['Ticker']))
    return keep


def etf_spot_set(settings) -> set:
    """The 3x ETFs that may hold an ETF spot: the run's allowed list (etf_policy.allowed: the nightly effective list,
    the allowlist, minus the denylist) when sip.etf_spots is on; else none."""
    if int(DT.get('etf_spots', 0) or 0) <= 0:
        return set()
    from . import etf_policy
    return set(etf_policy.allowed(DT, getattr(settings, 'etf_effective', None)))


def etf_move(row: dict, phase: str):
    """An ETF's move this session: the pre-market / after-hours move (session_move), the day's change in regular hours."""
    return session_move(row, phase) if phase in ('pre', 'post') else _f(row.get('Change'))


def hold_etf_slots(keep: list[dict], candidates: list[dict], key: str, settings, log, label: str, phase: str,
                   etfs: set) -> list[dict]:
    """
    ETF spots (11/05: SOXS +36 % in a semis crash, LONG WATCH 67, never on the Day list - the day trade score favors
    small caps): up to sip.etf_spots of the run's allowed 3x ETFs (`etfs`) NOT already on the list, with a plan that
    passed the gate (`candidates`) and no fresh down news, up at least sip.etf_spot_min_change this session (etf_move;
    long only, so the leg that is up), biggest move first. They fill after the gainer, news and pick spots: each takes
    an open spot, else the place of the lowest scored pick that holds no spot AND moved less this session than the
    ETF (a runner is never cut for an ETF); a held spot is never displaced (Etf_Slot).
    """
    slots, top = int(DT.get('etf_spots', 0) or 0), settings.daytrade_top
    if slots <= 0 or not etfs:
        return keep
    floor = float(DT.get('etf_spot_min_change', 0.05))
    kept = {id(r) for r in keep}
    cand = sorted((r for r in candidates if r['Ticker'] in etfs and id(r) not in kept and r.get('Buy_Start')
                   and (etf_move(r, phase) or 0) >= floor and not news_blocked(r, settings)),
                  key=lambda r: (-etf_move(r, phase), r['Ticker']))
    held = lambda r: r.get('Gainer_Slot') or r.get('News_Slot') or r.get('Pick_Slot') or r.get('Etf_Slot')  # noqa: E731
    order = lambda r: (-(_f(r.get(key)) or 0), r['Ticker'])     # noqa: E731
    out, placed = list(keep), 0
    for c in cand:
        if placed >= min(slots, top):
            break
        if len(out) < top:                      # an open spot
            out.append(c)
        else:   # the lowest scored pick that holds no spot and moved less than the ETF (a runner is never cut)
            victim = next((r for r in sorted((r for r in out if not held(r)), key=order, reverse=True)
                           if (etf_move(r, phase) or 0) < etf_move(c, phase)), None)
            if victim is None:
                continue
            out[next(i for i, r in enumerate(out) if r is victim)] = c
        c['Etf_Slot'] = True
        placed += 1
        log.info("  %s ETF spot %s (%+.1f%%, score %.1f)", label, c['Ticker'], 100 * etf_move(c, phase),
                 _f(c.get(key)) or 0)
    out.sort(key=order)
    return out


def _p(key):
    """A live rule of the run, the default when the run's sip block is older than the key (a replay)."""
    return DT.get(key, _mp.SIP_DEFAULTS[key])


def premium_listed(settings) -> set:
    """The run's premium list (premium_policy.listed: the nightly file while fresh, else the seed list, + allowlist -
    denylist)."""
    from . import premium_policy
    return set(premium_policy.listed(DT, getattr(settings, 'premium_effective', None)))


def tier_active(phase: str) -> bool:
    """The price tier (sip.price_tier_max > 0) on this session's lists: every session ("all") or the pre-market only."""
    return float(_p('price_tier_max')) > 0 and (_p('price_tier_sessions') == 'all' or phase == 'pre')


def tier_drop(row: dict, etfs) -> bool:
    """Price tiers (design rule 11/05: "price tiers all sessions"): a stock priced (Reference_Price) over sip.price_tier_max
    is listed only when premium (_premium); the allowed 3x ETFs are exempt; under it the runner rules stand."""
    price = _f(row.get('Reference_Price'))
    if price is None or price <= float(_p('price_tier_max')) or row.get('_premium') or row['Ticker'] in etfs:
        return False
    return not tier_row_exempt(row)


def tier_row_exempt(row: dict) -> bool:
    """design rule 11/05 option 1 ("over-$10 runners like AEHL still get in"): a row that came in through an exempt path
    (sip.price_tier_exempt) passes the tier in every session, on the ranked list too: 'gainer' a gainers screen row
    (Gainer_Change), 'news' an up news hot pick (explode / up_lot), 'pick' a hot pick."""
    from .news_source import UP_RATINGS
    ex = tier_exempt()
    return ('gainer' in ex and _f(row.get('Gainer_Change')) is not None) \
        or ('news' in ex and row.get('News_Hot_Rating') in UP_RATINGS) or ('pick' in ex and bool(is_pick(row)))


def vwap_reclaim(bars, phase: str, now, need: int) -> str:
    """'' when the session's finished 5 minute bars (techcheck.session_bars) end with `need` closes above the running
    VWAP (typical price x volume from the session's first bar), lows rising over the last need + 1 bars and the
    reclaim bar (the first close back over the VWAP) on more volume than the bar before it; else why not."""
    session, _, _ = techcheck.session_bars(bars, phase, now)
    if session is None or len(session) < need + 1:
        return 'too few bars for a VWAP reclaim'
    hi, lo, cl = (session[k].astype(float).to_numpy() for k in ('High', 'Low', 'Close'))
    vol = np.nan_to_num(session['Volume'].astype(float).to_numpy()) if 'Volume' in session else np.zeros(len(cl))
    cv = pv = 0.0
    above = []
    for h, low, c, v in zip(hi, lo, cl, vol):
        cv += float(v)
        pv += (float(h) + float(low) + float(c)) / 3 * float(v)
        above.append(float(c) > (pv / cv if cv > 0 else float(c)))
    streak = 0
    for a in reversed(above):
        if not a:
            break
        streak += 1
    if streak < need:
        return f"{streak} of {need} closes above VWAP"
    n = len(lo)
    if not all(lo[n - k] > lo[n - k - 1] for k in range(1, need + 1)):
        return 'no higher lows'
    i = n - streak
    if i >= 1 and not vol[i] > vol[i - 1]:
        return 'reclaim bar volume not rising'
    return ''


def premium_refusal(row: dict, phase: str, now) -> str:
    """Long only: a premium stock down this session (etf_move) needs the VWAP reclaim (sip.premium_vwap_closes)."""
    move = etf_move(row, phase)
    if move is not None and move >= 0:
        return ''
    return vwap_reclaim(row.get('_bars'), phase, now, int(_p('premium_vwap_closes')))


def premium_rank(row: dict, key: str) -> float:
    """The day trade technicals (the list's score) + sip.premium_range_points a dollar from the entry to the next
    target (Buy_Start -> Sell_Target_1), up to sip.premium_range_cap_usd dollars."""
    buy, t1 = _f(row.get('Buy_Start')), _f(row.get('Sell_Target_1'))
    rng = max(0.0, t1 - buy) if buy is not None and t1 is not None else 0.0
    return (_f(row.get(key)) or 0) + float(_p('premium_range_points')) * min(rng, float(_p('premium_range_cap_usd')))


PREMIUM_NOTE = "Premium long: VWAP reclaim on rising volume and higher lows; the stop is under the last higher low"


def premium_long(row: dict, phase: str, now, day_list: bool) -> tuple[str, dict]:
    """
    The premium long check (sip.premium_spots_reserved > 0; design rule 11/06: AMD +12.7 %, MU +8.9 %, NVDA +6.3 % read as
    SHORT WATCH after the 11/05 crash and never listed): in place of the list's technical gate (its daily trend vote),
    a premium row is up this session (etf_move), its finished 5 minute bars end with sip.premium_vwap_closes closes
    above the VWAP with the reclaim bar on rising volume and higher lows over the last premium_vwap_closes + 1 bars
    (vwap_reclaim), and its plan has at least sip.premium_min_room_usd dollars from the entry to Target 1.
    The plan: the day list's plan code (plan) on the last finished close (a session list keeps its session levels'
    targets); the entry is the VWAP (the reclaim level; the plan's dip entry when higher), never over the last
    close; the stop is under the last higher low (the low of the bar before the last) by sip.premium_stop_atr x the
    session bars' average range (up to 12 bars) or sip.premium_stop_daily_atr x the daily ATR_14, the wider (thin
    pre-market bars: 11/03 AMD 476.53 / 475.89), moved off an obvious round number (a whole or half dollar).
    Returns ('', levels) or (why not, {}).
    """
    move = etf_move(row, phase)
    if move is None or move <= 0:
        return 'not up this session', {}
    why = vwap_reclaim(row.get('_bars'), phase, now, int(_p('premium_vwap_closes')))
    if why:
        return why, {}
    session, _, _ = techcheck.session_bars(row.get('_bars'), phase, now)
    hi, lo, cl = (session[k].astype(float).to_numpy() for k in ('High', 'Low', 'Close'))
    vol = np.nan_to_num(session['Volume'].astype(float).to_numpy()) if 'Volume' in session else np.zeros(len(cl))
    cv = pv = 0.0
    for h, low, c, v in zip(hi, lo, cl, vol):
        cv += float(v)
        pv += (float(h) + float(low) + float(c)) / 3 * float(v)
    n = len(cl)
    last = float(cl[-1])
    vwap = pv / cv if cv > 0 else last
    if day_list:
        lv = plan(dict(row, Reference_Price=last))
        if not lv:
            return 'no plan', {}
    else:
        lv = {k: row.get(k) for k in ('Sell_Target_1', 'Sell_Target_2', 'Sell_Target_3', 'Sell_Target_4')}
        lv['Buy_Start'] = row.get('Buy_Start')
    t = [_f(lv.get(f'Sell_Target_{i}')) for i in range(1, 5)]
    if any(x is None for x in t) or _f(lv.get('Buy_Start')) is None:
        return 'no plan', {}
    buy = round(min(last, max(float(lv['Buy_Start']), vwap)), 2)
    k = min(12, n)
    rng = 0.0
    for i in range(n - k, n):
        rng += float(hi[i]) - float(lo[i])
    pad = max(float(_p('premium_stop_atr')) * (rng / k), float(_p('premium_stop_daily_atr')) * (_f(row.get('ATR_14')) or 0))
    stop = round(min(float(lo[n - 2]), buy) - pad, 2)
    whole = math.floor(stop * 2 + 0.5) / 2
    if abs(stop - whole) < 0.05:
        stop = round(whole - 0.07, 2)
    if stop <= 0 or stop >= buy:
        return 'no room for an intraday stop', {}
    room = t[0] - buy
    if room < float(_p('premium_min_room_usd')):
        return f"{room:.2f} dollars to Target 1 < {float(_p('premium_min_room_usd')):g}", {}
    add = round(buy - DT['sl_add'] * (buy - stop), 2)
    avg = round((buy + add) / 2, 2)
    out = {'Buy_Start': buy, 'Add_Price': add, 'Stop_Exit': stop, 'Average_Entry': avg,
           **{f'Sell_Target_{i + 1}': t[i] for i in range(4)},
           'Gain_To_Peak_Pct': round(t[3] / buy - 1, 4), 'Gain_To_T2_From_Average_Pct': round(t[1] / avg - 1, 4),
           'Risk_From_Average_Pct': round(1 - stop / avg, 4)}
    out['Reward_Risk'] = round((t[1] - avg) / (avg - stop), 2) if avg > stop else np.nan
    if day_list:
        out['Reference_Price'] = lv['Reference_Price']
        out['Resistance'] = lv['Resistance']
    return '', out


# the regime's opening: a session's first 5 minutes (04:00, 09:30, 16:00), before its first 5 minute bar closes; the
# session read instead (the same day's session before it) and the text's note
OPENING_MINUTES = 5
OPENING_READ = {'pre': (None, '(opening: no closed bar yet)'), 'regular': ('pre', '(opening: pre-market bars)'),
                'post': ('regular', '(opening: regular session bars)')}


def _minute_of(now) -> int:
    """The run's US Eastern minute of the day."""
    t = pd.Timestamp(now)
    t = t.tz_localize(MARKET_TZ) if t.tzinfo is None else t.tz_convert(MARKET_TZ)
    return t.hour * 60 + t.minute


def _regime_read(bars, phase: str, now) -> dict | None:
    """One symbol's session read for the premium regime: last close over the session VWAP, the move from the last
    regular close, the bars since the session low, the closes in a row over the VWAP; None without session bars."""
    session, _, prev = techcheck.session_bars(bars, phase, now)
    if session is None or len(session) < 1:
        return None
    hi, lo, cl = (session[k].astype(float).to_numpy() for k in ('High', 'Low', 'Close'))
    vol = np.nan_to_num(session['Volume'].astype(float).to_numpy()) if 'Volume' in session else np.zeros(len(cl))
    cv = pv = 0.0
    above = []
    low_i = 0
    for i, (h, low, c, v) in enumerate(zip(hi, lo, cl, vol)):
        cv += float(v)
        pv += (float(h) + float(low) + float(c)) / 3 * float(v)
        above.append(float(c) > (pv / cv if cv > 0 else float(c)))
        if float(low) < float(lo[low_i]):
            low_i = i
    streak = 0
    for a in reversed(above):
        if not a:
            break
        streak += 1
    last = float(cl[-1])
    return {'above': above[-1], 'move': last / prev - 1 if prev else None, 'low_age': len(cl) - 1 - low_i, 'low_i': low_i,
            'streak': streak}


def _pct(v) -> str:
    return 'n/a' if v is None else f"{100 * v:+.2f}%"


def premium_regime(regime_bars: dict, rows: list[dict], phase: str, now) -> dict:
    """
    The market regime that gates the premium long check and the reserved premium spots (sip.premium_regime 'on';
    design rule 11/06: the 11/04 replay stopped every premium listing on a down day, 11/03 worked). Read on this session's
    finished 5 minute bars (techcheck.session_bars) of SPY (and the other sip.premium_regime_symbols: `regime_bars`)
    and of the list's premium rows (`rows` with _premium and bars):
      SPY        its last close over its session VWAP
      breadth    the share of the premium names whose last close is over their VWAP
      crash day  SPY down sip.premium_regime_spy_crash (1.5 %) or more from the last regular close, or the crowded
                 group's (sip.premium_crowded with bars, the regime symbols included) median move down
                 sip.premium_regime_group_crash (4 %) or more, or synchronized lows: sip.premium_regime_sync_share of
                 the crowded group (3 or more) made their session low in the last sip.premium_regime_sync_bars bars
                 (after the session's first bar: the opening bar's low is not a new low)
      reclaim    a crash day's group VWAP reclaim: sip.premium_regime_breadth of the crowded group with
                 sip.premium_vwap_closes closes in a row over their VWAP
    Allowed: SPY over VWAP (or, sip.premium_regime_spy 'up_or_vwap', up on the day), breadth at least sip.premium_regime_breadth and no crash day (or the group reclaimed).
    No SPY bars or no premium names with bars: blocked. 'off': always allowed (the reading is still logged).
    The opening (11/09 09:30 and 16:00 runs: "SPY no bars, breadth 0/0"): a run in a session's first 5 minutes, before
    its first 5 minute bar closed (no symbol with a closed bar of this session today), reads the same day's session
    before it instead: at 09:30-09:34 this morning's pre-market (VWAP from 04:00, the move from the last regular
    close), "(opening: pre-market bars)"; at 16:00-16:04 today's regular session, "(opening: regular session bars)".
    04:00-04:04 has no earlier session today: it reads none, "(opening: no closed bar yet)". A symbol without bars
    in that session either still reads none: a missing SPY feed stays "SPY no bars", blocked (and logs a warning).
    Returns {'allowed': bool, 'text': the Premium_Regime column / log line}.
    """
    def read_all(ph):
        reads = {t: _regime_read(b, ph, now) for t, b in sorted(regime_bars.items())}
        prem = {}
        for r in rows:
            if r.get('_premium') and r['Ticker'] not in prem:
                prem[r['Ticker']] = _regime_read(r.get('_bars'), ph, now)
        return reads, prem

    reads, prem = read_all(phase)
    opening = ''
    if (phase in OPENING_READ and _minute_of(now) - techcheck.SPANS[phase][0] in range(OPENING_MINUTES)
            and all(x is None for x in reads.values()) and all(x is None for x in prem.values())):
        before, opening = OPENING_READ[phase]
        if before:
            reads, prem = read_all(before)
    names = sorted(t for t, x in prem.items() if x is not None)
    spy = reads.get('SPY')
    breadth = sum(1 for t in names if prem[t]['above']) / len(names) if names else None
    crowded = set(_p('premium_crowded'))
    pool_reads = {**{t: x for t, x in prem.items() if x is not None}, **{t: x for t, x in reads.items() if x is not None}}
    crowd = sorted(t for t in pool_reads if t in crowded)
    moves = sorted(pool_reads[t]['move'] for t in crowd if pool_reads[t]['move'] is not None)
    med = None
    if moves:
        m = len(moves) // 2
        med = moves[m] if len(moves) % 2 else (moves[m - 1] + moves[m]) / 2
    # a synchronized low: the session low made in the last sync_bars bars AND after the session's first bar (11/09:
    # at 09:35 / 16:05, one bar in, every name's low is its opening bar's - "lows 13, crash sync lows" on a +1% open)
    low_n = sum(1 for t in crowd if pool_reads[t]['low_age'] < int(_p('premium_regime_sync_bars'))
                and pool_reads[t]['low_i'] > 0)
    thr = float(_p('premium_regime_breadth'))
    crash = []
    if spy is not None and spy['move'] is not None and spy['move'] <= float(_p('premium_regime_spy_crash')):
        crash.append('SPY')
    if med is not None and med <= float(_p('premium_regime_group_crash')):
        crash.append('group')
    if len(crowd) >= 3 and low_n / len(crowd) >= float(_p('premium_regime_sync_share')):
        crash.append('sync lows')
    reclaim_n = sum(1 for t in crowd if pool_reads[t]['streak'] >= int(_p('premium_vwap_closes')))
    reclaim = bool(crowd) and reclaim_n / len(crowd) >= thr
    spy_ok = spy is not None and (spy['above'] or (_p('premium_regime_spy') == 'up_or_vwap' and spy['move'] is not None
                                                  and spy['move'] > 0))
    ok = spy_ok and breadth is not None and breadth >= thr and (not crash or reclaim)
    on = _p('premium_regime') == 'on'
    allowed = ok or not on
    text = (f"{_p('premium_regime')} {'allowed' if allowed else 'blocked'} ({'pass' if ok else 'fail'}): SPY "
            f"{'no bars' if spy is None else ('over' if spy['above'] else 'under') + ' VWAP ' + _pct(spy['move'])}, "
            f"breadth {sum(1 for t in names if prem[t]['above'])}/{len(names)}, crowd {len(crowd)} median {_pct(med)} "
            f"lows {low_n}, crash {'+'.join(crash) or 'no'}{' (group reclaim ' + str(reclaim_n) + ')' if crash and reclaim else ''}"
            f"{' ' + opening if opening else ''}")
    return {'allowed': allowed, 'text': text}


def regime_symbols() -> list:
    """The symbols whose bars the premium regime reads (sip.premium_regime_symbols), when the reserved spots are on."""
    return list(_p('premium_regime_symbols')) if int(_p('premium_spots_reserved')) > 0 else []


def premium_open(now) -> bool:
    """The reserved premium spots' start (sip.premium_start, US Eastern HH:MM; '' = any time): none before it."""
    start = str(_p('premium_start') or '')
    if not start:
        return True
    t = pd.Timestamp(now)
    t = t.tz_localize(MARKET_TZ) if t.tzinfo is None else t.tz_convert(MARKET_TZ)
    return t.hour * 60 + t.minute >= int(start[:2]) * 60 + int(start[3:])


def premium_reserved(label: str) -> int:
    """The premium spots the Day and Pre-market lists reserve (sip.premium_spots_reserved; 0 = the old rule)."""
    return int(_p('premium_spots_reserved')) if label in ('day', 'pre') else 0


def hold_premium_slots(keep: list[dict], candidates: list[dict], key: str, settings, log, label: str, phase: str,
                       now, ungated: list[dict] | None = None, regime: dict | None = None) -> list[dict]:
    """
    Premium spots (design rule 11/05: "if the runners are not making the chart look at premium stocks", "4 and 5 dollar
    swings"): up to sip.premium_spots premium stocks (_premium) NOT already on the list, with a plan that passed the
    gate (`candidates`) and no fresh down news, long only (premium_refusal), best premium_rank first. After the gainer,
    news, pick and ETF spots, the ETF spots' rule: an open spot, else the place of the lowest scored pick that holds
    no spot AND moved less this session than the premium stock (a runner is never cut); a held spot is never
    displaced (Premium_Slot).
    With sip.premium_spots_reserved > 0 (the Day and Pre-market lists, premium_reserved; design rule 11/06): every premium
    row of the list (`ungated`, gate or not) with a plan takes the premium long check (premium_long) instead of the
    gate, its plan becomes the check's intraday plan, and the first premium_spots_reserved of them take an open spot
    or the place of the lowest scored pick that holds no spot, whatever it moved; up to premium_spots in all (the
    ones after the reserved spots under the old rule). Gainer, news, pick, ETF and premium spots are never displaced.
    `regime` (premium_regime): when it does not allow premium longs, the reserved mode lists none.
    """
    slots, top = int(_p('premium_spots')), settings.daytrade_top
    reserved = premium_reserved(label) if ungated is not None else 0
    if reserved > 0:
        if not premium_open(now):
            log.info("  %s premium spots: none before %s", label, _p('premium_start'))
            return keep
        if regime is not None and not regime['allowed']:
            log.info("  %s premium spots: the premium regime blocks them: %s", label, regime['text'])
            return keep
        return _hold_premium_reserved(keep, ungated, key, settings, log, label, phase, now, reserved,
                                      min(max(slots, reserved), top))
    if slots <= 0:
        return keep
    kept = {id(r) for r in keep}
    cand = []
    for r in candidates:
        if not r.get('_premium') or id(r) in kept or not r.get('Buy_Start') or news_blocked(r, settings):
            continue
        why = premium_refusal(r, phase, now)
        if why:
            log.info("  %s premium %s refused: %s", label, r['Ticker'], why)
            continue
        cand.append(r)
    cand.sort(key=lambda r: (-premium_rank(r, key), r['Ticker']))
    held = lambda r: (r.get('Gainer_Slot') or r.get('News_Slot') or r.get('Pick_Slot') or r.get('Etf_Slot')  # noqa: E731
                      or r.get('Premium_Slot'))
    order = lambda r: (-(_f(r.get(key)) or 0), r['Ticker'])     # noqa: E731
    out, placed = list(keep), 0
    for c in cand:
        if placed >= min(slots, top):
            break
        cm = etf_move(c, phase) or 0
        if len(out) < top:                      # an open spot
            out.append(c)
        else:   # the lowest scored pick that holds no spot and moved less than the premium stock
            victim = next((r for r in sorted((r for r in out if not held(r)), key=order, reverse=True)
                           if (etf_move(r, phase) or 0) < cm), None)
            if victim is None:
                continue
            out[next(i for i, r in enumerate(out) if r is victim)] = c
        c['Premium_Slot'] = True
        placed += 1
        log.info("  %s premium spot %s (%+.1f%%, score %.1f, rank %.1f)", label, c['Ticker'], 100 * cm,
                 _f(c.get(key)) or 0, premium_rank(c, key))
    out.sort(key=order)
    return out


def _hold_premium_reserved(keep, rows, key, settings, log, label, phase, now, reserved: int, limit: int):
    """hold_premium_slots with reserved spots (sip.premium_spots_reserved > 0)."""
    kept = {id(r) for r in keep}
    cand = []
    for r in rows:
        if not r.get('_premium') or id(r) in kept or not r.get('Buy_Start') or news_blocked(r, settings):
            continue
        why, lv = premium_long(r, phase, now, label == 'day')
        if why:
            log.info("  %s premium %s refused: %s", label, r['Ticker'], why)
            continue
        cand.append((r, lv, premium_rank(dict(r, **lv), key)))
    cand.sort(key=lambda x: (-x[2], x[0]['Ticker']))
    held = lambda r: (r.get('Gainer_Slot') or r.get('News_Slot') or r.get('Pick_Slot') or r.get('Etf_Slot')  # noqa: E731
                      or r.get('Premium_Slot'))
    order = lambda r: (-(_f(r.get(key)) or 0), r['Ticker'])     # noqa: E731
    out, placed = list(keep), 0
    for c, lv, rank in cand:
        if placed >= limit:
            break
        cm = etf_move(c, phase) or 0
        if len(out) < settings.daytrade_top:    # an open spot
            out.append(c)
        else:   # a reserved spot: the lowest scored pick that holds no spot; after them the old rule (moved less)
            victim = next((r for r in sorted((r for r in out if not held(r)), key=order, reverse=True)
                           if placed < reserved or (etf_move(r, phase) or 0) < cm), None)
            if victim is None:
                continue
            out[next(i for i, r in enumerate(out) if r is victim)] = c
        c.update(lv)
        c['Warnings'] = list(c.get('Warnings') or []) + [PREMIUM_NOTE]
        c.update(entry_style(c, c))
        c['Premium_Slot'] = True
        placed += 1
        log.info("  %s premium spot %s (%+.1f%%, score %.1f, rank %.1f, reserved %s)  buy %.2f stop %.2f T1 %.2f",
                 label, c['Ticker'], 100 * cm, _f(c.get(key)) or 0, rank, placed <= reserved, c['Buy_Start'],
                 c['Stop_Exit'], c['Sell_Target_1'])
    out.sort(key=order)
    return out


TIER_EXEMPT_KINDS = ('gainer', 'news', 'etf', 'pick')


def tier_exempt() -> set:
    """The spots the price tier leaves alone (sip.price_tier_exempt, design rule 11/05 option 1: "gainer,news,etf,pick"):
    a stock over sip.price_tier_max that holds one of them is listed through it; every other over-$10 row must be
    premium."""
    return {k.strip() for k in str(_p('price_tier_exempt') or '').split(',') if k.strip()}


def tier_pick(kind: str, every: list[dict], tiered: list[dict]) -> list[dict]:
    """The candidates of a `kind` spot: every gated row when the kind is exempt, else the rows the tier keeps."""
    return every if kind in tier_exempt() else tiered


def drop_tier(rows: list[dict], phase: str, etfs, log, label: str) -> list[dict]:
    """The rows the price tier keeps (tier_drop; the allowed 3x ETFs pass when 'etf' is exempt), logging the ones it
    keeps off the ranked list (an exempt spot may still list them)."""
    if not tier_active(phase):
        return rows
    etfs = etfs if 'etf' in tier_exempt() else set()
    out, off = [], []
    for r in rows:
        (off if tier_drop(r, etfs) else out).append(r)
    if off:
        log.info("price tier: %d stock(s) over $%g not premium kept off the %s list but for exempt spots: %s", len(off),
                 float(_p('price_tier_max')), label,
                 ', '.join(f"{r['Ticker']} ({_f(r.get('Reference_Price')) or 0:.2f})" for r in off))
    return out


SESSION_LABEL = {'pre': 'Pre-market', 'regular': 'Market hours', 'post': 'After hours'}
SESSION_BY = {'pre': '9:25 AM (or carry it into the open with a stop)', 'post': '7:55 PM'}


def session_score(row: dict, phase: str) -> dict:
    """The pre-market / after-hours ranking: half the day trade score, this session's move, its catalyst."""
    move = session_move(row, phase)
    earnings = row.get('Earnings_Timing') or ''
    move_pts = _steps(move, DT['session_move_steps']) if move and move > 0 else 0.0
    catalyst = DT['session_catalyst'] if (earnings in ('before open', 'yesterday after close') if phase == 'pre'
                                          else earnings == 'after close') else 0.0
    base = DT['session_day_weight'] * (_f(row.get('Day_Score', row.get('Day_Trade_Score'))) or 0)
    total = round(min(100.0, base + move_pts + catalyst), 1)
    news_pts = round(min(total, DT['session_news_weight'] * (_f(row.get('News_Points')) or 0)), 1)
    return {'Session_Score': total, 'Session_Move': move, 'News_Points': news_pts, 'Tech_Points': round(total - news_pts, 1)}


def session_levels(row: dict, phase: str) -> dict:
    """Buy, add, stop and targets for a pre-market / after-hours trade, from the session's own dip and swing."""
    prefix = 'PM' if phase == 'pre' else 'AH'
    ref = _f(row.get(f'{prefix}_Last'))
    if not ref:
        return {}
    dip = _f(row.get(f'{prefix}_Dip_Pct'))
    swing = _f(row.get(f'{prefix}_Swing_Pct'))
    learned = dip is not None and swing is not None
    if dip is None:
        dip = DT['sl_dip_share'] * (_f(row.get('Dip_P40')) or DT['sl_dip_fallback'])
    if swing is None:
        swing = DT['sl_swing_share'] * (_f(row.get('Runup_P50')) or DT['sl_swing_fallback'])
    dip = min(max(dip, DT['sl_dip_min']), DT['sl_dip_max'])
    swing = min(max(swing, DT['sl_swing_min']), DT['sl_swing_max'])
    buy1 = ref * (1 - dip)
    stop = buy1 * (1 - max(DT['sl_stop_swing'] * swing, DT['sl_stop_min']))
    add = buy1 - DT['sl_add'] * (buy1 - stop)
    targets = [buy1 * (1 + k * swing) for k in DT['sl_targets']]
    avg = (buy1 + add) / 2
    out = {'Reference_Price': tick_round(ref), 'Reference_Source': SESSION_LABEL[phase].lower(),
           'Buy_Start': tick_round(buy1), 'Add_Price': tick_round(add), 'Stop_Exit': tick_round(max(stop, 0.01)),
           'Average_Entry': tick_round(avg), **{f'Sell_Target_{i + 1}': tick_round(t) for i, t in enumerate(targets)},
           'Gain_To_Peak_Pct': round(targets[3] / buy1 - 1, 4),
           'Gain_To_T2_From_Average_Pct': round(targets[1] / avg - 1, 4),
           'Risk_From_Average_Pct': round(1 - stop / avg, 4), 'Session_Levels': 'learned' if learned else 'daily'}
    out['Reward_Risk'] = round((targets[1] - avg) / (avg - stop), 2) if avg > stop else np.nan
    why = plan_problem(out, stop)
    return {'Plan_Problem': why} if why else out


def macro_tags(settings) -> dict:
    """The run's macro list columns (python/osa_macro; settings.macro_record, set by pipeline.run from the calendar
    and recorded in snapshots / the C++ run inputs, so osa_sip_run writes the same strings): Macro_Event ('CPI 08:30;
    ...' on an event day) and Macro_Surprise (the released groups' readings). {} when off or nothing applies."""
    if not getattr(settings, 'macro_tag', True):
        return {}
    rec = getattr(settings, 'macro_record', None) or {}
    if not isinstance(rec, dict):
        return {}
    out = {}
    if isinstance(rec.get('tag'), str) and rec['tag']:
        out['Macro_Event'] = rec['tag']
    if isinstance(rec.get('surprise'), str) and rec['surprise']:
        out['Macro_Surprise'] = rec['surprise']
    return out


def macro_pre_factor(settings) -> float:
    """The pre-market Session_Score factor before a pre-market release (CPI 08:30) still ahead of the run
    (macro_record pre_score_factor: settings.macro_pre_score_factor, 1 = off)."""
    rec = getattr(settings, 'macro_record', None) or {}
    f = rec.get('pre_score_factor', 1.0) if isinstance(rec, dict) else 1.0
    return float(f) if isinstance(f, (int, float)) and not isinstance(f, bool) and 0 < f < 1 else 1.0


def session_exit_rules(row: dict, phase: str) -> list[str]:
    """Exit instructions for a pre-market / after-hours card: limit orders only, no resting stop."""
    return [f"EXIT if it trades below {row['Stop_Exit']:.2f}. In {SESSION_LABEL[phase].lower()} trading brokers take "
            f"limit orders only and a stop order does not trigger, so sell with a limit order at or just under the bid.",
            f"After Target 2 ({row['Sell_Target_2']:.2f}) raise your exit to your blended cost ({row['Average_Entry']:.2f}).",
            "Spreads are wide and volume thin: never chase, and size smaller than in the regular session.",
            f"Be out by {SESSION_BY[phase]}, win or lose."]


def session_list(pool: list[dict], phase: str, settings, now: datetime.datetime, log,
                 corrections: dict | None = None, regime: dict | None = None) -> list[dict]:
    """
    The top list for the pre-market or after-hours session this run is in, ranked and levelled the way
    that session trades (see the module notes). Rows are copies: the blended list is not changed.
    corrections: the SIP regression's (regression/apply.py), applied to each row's session score and levels.
    """
    use(settings)                                   # the live rules of this run (model_params "sip")
    from . import intraday
    prefix = 'PM' if phase == 'pre' else 'AH'
    day = (pd.Timestamp(now).tz_localize(MARKET_TZ) if pd.Timestamp(now).tzinfo is None
           else pd.Timestamp(now).tz_convert(MARKET_TZ)).date()
    out = []
    for src in pool:
        bars = src.get('_bars')
        if bars is None or getattr(bars, 'empty', True) or not _f(src.get(f'{prefix}_Last')):
            continue
        r = dict(src)
        r['Session_Phase'] = phase
        r['Day_Score'] = r.get('Day_Trade_Score')
        r.pop('Gainer_Slot', None)          # the day list's gainer spot: this list holds its own (hold_gainer_slots)
        r.pop('Pick_Slot', None)            # the day list's pick spot: this list holds its own (hold_pick_slots)
        r.pop('Etf_Slot', None)             # the day list's ETF spot: this list holds its own (hold_etf_slots)
        r.pop('Premium_Slot', None)         # the day list's premium spot: this list holds its own (hold_premium_slots)
        r.pop('Plan_Problem', None)         # the day plan's guard reason: this list makes its own levels
        try:
            r.update(intraday.extended_profile(bars, now, phase, settings.intraday_lookback_days))
        except Exception as error:
            log.warning("%s: %s timing failed: %s", r['Ticker'], phase, error)
        levels = session_levels(r, phase)
        if levels.get('Plan_Problem'):
            log.warning("%s: no plan (%s): %s", r['Ticker'], phase, levels['Plan_Problem'])
            continue
        if not levels or (_f(levels.get('Reference_Price')) or 0) < price_floor(r, settings):
            continue
        r.update(levels)
        r.update(session_score(r, phase))
        if phase == 'pre' and macro_pre_factor(settings) != 1.0:   # a CPI 08:30 still ahead (off by default)
            r['Session_Score'] = r['Session_Score'] * macro_pre_factor(settings)
        r['Day_Trade_Score'] = r['Session_Score']
        if corrections:
            regression.sip_row(r, corrections, phase)
        if no_plan(r, log, phase):              # the corrected levels: the same guard
            continue
        r['Sessions'] = [SESSION_LABEL[phase]] + [x for x in r.get('Sessions') or [] if x != SESSION_LABEL[phase]]
        r['Warnings'] = list(r.get('Warnings') or []) + [
            f"{SESSION_LABEL[phase]} trading: thin volume and wide spreads, limit orders only"]
        r['Exit_Rules'] = session_exit_rules(r, phase)
        r.update(entry_style(r, r))
        out.append(r)
    floor = getattr(settings, 'session_min_score', settings.daytrade_min_score)
    session_rows = out
    rated = techcheck.gate([r for r in out if not news_blocked(r, settings)], phase, settings, now, log, phase)
    from . import etf_policy                        # price tiers: over sip.price_tier_max premium only (ETFs exempt)
    tiered = drop_tier(rated, phase, set(etf_policy.allowed(DT, getattr(settings, 'etf_effective', None))), log,
                       SESSION_LABEL[phase].lower())
    out = [r for r in tiered if r['Session_Score'] >= floor]
    out.sort(key=lambda r: (-r['Session_Score'], r['Ticker']))
    # this session's biggest gainers hold spots, as on the day list (the pool's rules: a plan, the 3x ETF rule and
    # price floors, no fresh down news, the technical gate), whatever their session score: gainers screen stocks
    # (their liquidity floors passed) up at least session_gainer_min_move this session
    out = hold_gainer_slots(out[:settings.daytrade_top], tier_pick('gainer', rated, tiered), now, settings, log, slots=session_gainer_slots(settings),
                            key='Session_Score', where=f'the {SESSION_LABEL[phase].lower()} list',
                            min_move=getattr(settings, 'session_gainer_min_move', 0.20), screened_only=True)
    out = hold_news_slots(out, tier_pick('news', rated, tiered), 'Session_Score', settings, log, phase)
    out = hold_pick_slots(out, tier_pick('pick', rated, tiered), 'Session_Score', settings, log, phase)
    out = hold_etf_slots(out, tier_pick('etf', rated, tiered), 'Session_Score', settings, log, phase, phase,
                         etf_spot_set(settings))
    out = hold_premium_slots(out, tiered, 'Session_Score', settings, log, phase, phase, now,
                             ungated=[r for r in session_rows if not news_blocked(r, settings)], regime=regime)
    if regime is not None:
        for r in out:
            r['Premium_Regime'] = regime['text']
    for r in out:
        if r.get('Premium_Slot') and premium_reserved(phase) > 0:
            r['Exit_Rules'] = session_exit_rules(r, phase)
    for i, r in enumerate(out, 1):
        if settings.intraday and getattr(settings, 'intraday_timing', True):
            try:
                r.update(intraday.analyze(r['_bars'], r, now, settings.chase_mode, _f(r.get('ATR_14')),
                                          settings.intraday_lookback_days))
                r.update(entry_style(r, r, r.get('Selloff_Type')))
            except Exception as error:
                log.warning("%s: %s intraday timing failed: %s", r['Ticker'], phase, error)
        r['DT_Rank'] = i
        r['Session_Day'] = day.isoformat()
        r.update(macro_tags(settings))
        log.info("  %s %2d %-7s session score %5.1f (day %4.1f, move %s)  buy %.2f stop %.2f T1 %.2f  %s levels",
                 phase, i, r['Ticker'], r['Session_Score'], _f(r.get('Day_Score')) or 0,
                 f"{r['Session_Move']:+.1%}" if r.get('Session_Move') is not None else 'n/a',
                 r['Buy_Start'], r['Stop_Exit'], r['Sell_Target_1'], r['Session_Levels'])
    return out


def build(rows: list[dict], provider, settings, now: datetime.datetime, log, paths=None,
          extras: dict | None = None) -> tuple[list[dict], datetime.date, str]:
    """
    The day trade top list from the analyzed stocks (rows of the SIP run). The best
    settings.daytrade_candidates by a first score get 5 minute bars with pre-market and after hours
    (one download each) for the extended hours move; the list is then scored again and the best
    settings.daytrade_top scoring settings.daytrade_min_score or more are kept, best first.
    With `extras` (a dict), a run in the pre-market or after hours on a weekday also puts that
    session's own list (session_list) in extras['session'] and the phase in extras['phase'].
    """
    use(settings)                                   # the live rules of this run (model_params "sip")
    session_day, label = next_session(now)
    corrections = regression.sip_corrections(paths.root, now) if paths is not None else {}
    pool = []
    from . import etf_policy                        # only the fast 3x ETFs of the nightly list (etf_policy.py)
    etf_allow, etf_overrides, etf_out = etf_policy.allowed(DT, getattr(settings, 'etf_effective', None)), \
        getattr(settings, 'etf_overrides', None) or {}, []
    from . import premium_policy                    # the premium list (premium_policy.py): spots and price tiers
    premium = premium_listed(settings)
    for r in rows:
        r = dict(r)
        why = etf_policy.list_exclusion(r, DT, etf_allow, etf_overrides)
        if why:
            etf_out.append(f"{r.get('Ticker')} ({why})")
            continue
        if (_f(r.get('Close')) or 0) < price_floor(r, settings) or not _f(r.get('Runup_P70')):
            continue
        r['Earnings_Timing'] = earnings_timing({'earningsTimestamp': r.get('Earnings_Timestamp')}, session_day)
        r['Reference_Price'] = _f(r.get('Close'))
        r['First_Score'] = score(r)['Day_Trade_Score']
        r['_premium'] = r['Ticker'] in premium or premium_policy.row_passes(r, DT)
        pool.append(r)
    if etf_out:
        log.info("day trade ETF rule: %d ETF(s) kept off the lists: %s", len(etf_out), ', '.join(etf_out))
    pool.sort(key=lambda r: (-r['First_Score'], r['Ticker']))
    bar_pool = pool[:settings.daytrade_candidates]
    # First_Score is computed before the 5 minute bars, so it cannot see a stock's pre-market or after
    # hours move: a real gapper (the movers screen's whole point) ranks low here and would be cut before
    # its move is ever measured. Make sure the most active movers get their bars too, by relative volume
    # (their activity today), so a strong mover can earn its way into the scored top list.
    movers = sorted((r for r in pool if 'mover' in str(r.get('Source', '')).lower()),
                    key=lambda r: (-(_f(r.get('RVOL')) or _f(r.get('Pre_Score')) or 0), r['Ticker']))
    chosen = {id(r) for r in bar_pool}
    bar_pool += [r for r in movers if id(r) not in chosen][:settings.daytrade_mover_bars]
    # The session's biggest gainers (from the gainers screen, already capped at settings.daytrade_gainers)
    # always get their bars as well: before the open their relative volume is near zero, so neither the
    # first score nor the movers ranking above can see them.
    chosen = {id(r) for r in bar_pool}
    bar_pool += [r for r in pool if _f(r.get('Gainer_Change')) is not None and id(r) not in chosen]
    # And the news hot picks (fresh explode / up_lot news): the screens may not have seen them at all
    from .news_source import UP_RATINGS
    chosen = {id(r) for r in bar_pool}
    bar_pool += [r for r in pool if r.get('News_Hot_Rating') in UP_RATINGS and id(r) not in chosen]
    # And the hot picks (picks.py): asked for by name, so they always get their bars
    chosen = {id(r) for r in bar_pool}
    bar_pool += [r for r in pool if is_pick(r) and id(r) not in chosen]
    # And the 3x ETFs that may hold an ETF spot (hold_etf_slots): their move is measured on their bars
    etfs = etf_spot_set(settings)
    chosen = {id(r) for r in bar_pool}
    bar_pool += [r for r in pool if r['Ticker'] in etfs and id(r) not in chosen]
    # And the premium list (hold_premium_slots): the premium spots and their VWAP reclaim are read on their bars
    if int(_p('premium_spots')) > 0 or int(_p('premium_spots_reserved')) > 0:
        chosen = {id(r) for r in bar_pool}
        bar_pool += [r for r in pool if r['Ticker'] in premium and id(r) not in chosen]
    pool = bar_pool
    if extras is not None:                          # the tickers whose intraday bars the run reads (pool_cpp.py)
        extras['bar_pool'] = [r['Ticker'] for r in pool]

    from . import quotes
    from .progress import report as progress
    if settings.intraday and getattr(settings, 'bars_source', 'auto') in ('yahoo', 'auto'):
        from . import datacache         # the pool's 5 minute bars in bulk; resolve_bars then reads them
        datacache.prefetch(provider, [r['Ticker'] for r in pool], settings.intraday_period, settings.intraday_interval,
                           prepost=True)
    for i, r in enumerate(pool):
        progress('bars', i, len(pool), r['Ticker'])
        r['_bars'] = None
        if settings.intraday:
            try:
                bars, source, extrap = quotes.resolve_bars(r['Ticker'], provider, paths, settings, now)
                r['_bars'] = bars                       # kept for the intraday timing / trend-cycle / charts
                r['Bars_Source'] = source
                r['_extrapolated'] = extrap
                if bars is not None and not getattr(bars, 'empty', True):
                    r.update(extended_hours(bars, now))
                    from .quotes import _interval_min
                    r['_carry_move'] = open_carry_move(bars, now, _interval_min(settings.intraday_interval))
                    pb = provisional_bar(bars, now) if DT.get('provisional_bar', True) else None
                    if pb is not None:              # today's bar so far, when the daily bars end before today
                        from . import pipeline
                        model = pipeline.reanalyze(r['Ticker'], pb, settings)
                        if model is not None:
                            r.update(model)
                            r['_provisional'] = pb['date']
            except Exception as error:   # the list still works without the extended hours move
                log.warning("%s: no intraday bars: %s", r['Ticker'], error)
        ref = next((v for v in (_f(r.get('PM_Last')), _f(r.get('AH_Last'))) if v), None)
        r['Reference_Price'] = ref or _f(r.get('Close'))
        r['Reference_Source'] = ('pre-market' if _f(r.get('PM_Last')) else 'after hours' if _f(r.get('AH_Last'))
                                 else 'last close')
        r.update(score(r))
        r.update(plan(r))
        if corrections and r.get('Buy_Start'):        # the SIP regression's score and level corrections
            regression.sip_row(r, corrections, 'regular')
            r.update(entry_style(r, r))
        no_plan(r, log, 'day')                        # the plan sanity guard: a bad plan is no plan
        r['Exit_Rules'] = exit_rules(r, session_day) if r.get('Buy_Start') else []

    # the premium regime (premium_regime): SPY / QQQ / SOXX bars read as the pool's, and the pool's premium names
    regime = None
    if regime_symbols() and settings.intraday:
        rb = {}
        for sym in regime_symbols():
            try:
                rb[sym] = quotes.resolve_bars(sym, provider, paths, settings, now)[0]
            except Exception as error:      # noqa: BLE001 - no bars: the regime reads none for it
                log.warning("%s: no regime bars: %s", sym, error)
        if extras is not None and 'bar_pool' in extras:   # the regime's requests are intraday requests too (pool_cpp)
            extras['bar_pool'] = list(extras['bar_pool']) + list(regime_symbols())
        from .report_movers import session_phase as _rphase
        regime = premium_regime(rb, pool, _rphase(now), now)
        if 'SPY no bars' in regime['text'] and '(opening: no closed bar yet)' not in regime['text']:   # a missing SPY feed
            log.warning("premium regime: %s (no SPY bars: check the SPY feed)", regime['text'])
        else:
            log.info("premium regime: %s", regime['text'])

    # the technical confirmation gate (techcheck.py): no pick on any list without it, news or not
    listed = techcheck.gate([r for r in pool if r.get('Buy_Start') and (r['Day_Trade_Score'] >= settings.daytrade_min_score
                                                                        or r.get('News_Hot_Rating') or r.get('Gainer_Change') is not None
                                                                        or is_pick(r) or r['Ticker'] in etfs
                                                                        or r.get('_premium'))],
                            'regular', settings, now, log, 'day')
    from .report_movers import session_phase as _phase
    run_phase = _phase(now)
    every = {id(r) for r in listed}                 # price tiers: the ranked list and non-exempt spots
    ok = {id(r) for r in drop_tier(listed, run_phase, set(etf_allow), log, 'day')}
    okx = lambda kind: every if kind in tier_exempt() else ok          # noqa: E731
    keep = [r for r in pool if id(r) in ok and r['Day_Trade_Score'] >= settings.daytrade_min_score
            and not news_blocked(r, settings)]
    keep.sort(key=lambda r: (-r['Day_Trade_Score'], r['Ticker']))
    keep = hold_gainer_slots(keep[:settings.daytrade_top], [r for r in pool if id(r) in okx('gainer') and not news_blocked(r, settings)],
                             now, settings, log)
    keep = hold_news_slots(keep, [r for r in pool if id(r) in okx('news')], 'Day_Trade_Score', settings, log, 'day')
    keep = hold_pick_slots(keep, [r for r in pool if id(r) in okx('pick')], 'Day_Trade_Score', settings, log, 'day')
    keep = hold_etf_slots(keep, [r for r in pool if id(r) in okx('etf')], 'Day_Trade_Score', settings, log, 'day', run_phase,
                          etfs)
    keep = hold_premium_slots(keep, [r for r in pool if id(r) in ok], 'Day_Trade_Score', settings, log, 'day', run_phase,
                              now, ungated=pool, regime=regime)
    for r in keep:
        if r.get('Premium_Slot') and premium_reserved('day') > 0:
            r['Exit_Rules'] = exit_rules(r, session_day)
    if settings.intraday and getattr(settings, 'intraday_timing', True):
        from . import intraday
        progress('timing')
        for r in keep:
            bars = r.get('_bars')
            if bars is None or getattr(bars, 'empty', True):
                continue
            try:
                r.update(intraday.analyze(bars, r, now, settings.chase_mode, _f(r.get('ATR_14')),
                                          settings.intraday_lookback_days))
                r.update(entry_style(r, r, r.get('Selloff_Type')))   # upgrade/hold off on the live bounce call
            except Exception as error:   # the plan still stands without the intraday timing
                log.warning("%s: intraday timing failed: %s", r['Ticker'], error)
    for i, r in enumerate(keep, 1):
        if regime is not None:
            r['Premium_Regime'] = regime['text']
        r['DT_Rank'] = i
        r['Session_Day'] = session_day.isoformat()
        r['Session_Phase'] = 'regular'
        r['Day_Score'] = r['Day_Trade_Score']
        r.update(macro_tags(settings))
        log.info("  day trade %2d %-7s score %5.1f  %-28s %-9s buy %.2f / %.2f  stop %.2f  targets %.2f %.2f %.2f %.2f"
                 "  risk %s", i, r['Ticker'], r['Day_Trade_Score'], ', '.join(r['Sessions']),
                 r.get('Entry_Style', ''), r['Buy_Start'], r['Add_Price'], r['Stop_Exit'], r['Sell_Target_1'],
                 r['Sell_Target_2'], r['Sell_Target_3'], r['Sell_Target_4'], r['Collapse_Risk'])
    if extras is not None:
        from .report_movers import session_phase
        phase = session_phase(now)
        extras['phase'] = phase
        weekday = pd.Timestamp(now).weekday() < 5
        if phase != 'regular' and weekday and getattr(settings, 'session_lists', True):
            extras['session'] = session_list(pool, phase, settings, now, log, corrections, regime)
            log.info("%s list: %d picks", SESSION_LABEL[phase], len(extras['session']))
        else:
            extras['session'] = keep if phase == 'regular' and weekday else None
    return keep, session_day, label


CSV_COLUMNS = ['DT_Rank', 'Session_Day', 'Ticker', 'Company', 'Day_Trade_Score', 'Sessions', 'Collapse_Risk', 'Reference_Price',
               'Reference_Source', 'Entry_Style', 'Entry_Style_Note', 'Buy_Start', 'Add_Price', 'Stop_Exit',
               'Average_Entry', 'Sell_Target_1',
               'Sell_Target_2', 'Sell_Target_3', 'Sell_Target_4', 'Gain_To_Peak_Pct', 'Gain_To_T2_From_Average_Pct',
               'Risk_From_Average_Pct', 'Reward_Risk', 'Resistance', 'Warnings', 'Exit_Rules', 'Earnings_Timing',
               'AH_Change', 'PM_Change', 'Gainer_Change', 'Gainer_Slot', 'News_Rating', 'News_Hot_Rating',
               'News_Hot_Title', 'News_Hot_Time', 'News_Slot', 'Close', 'Change', 'RVOL', 'ATR_Pct',
               'RSI_14', 'Runup_P50', 'Runup_P70', 'Runup_P85', 'Runup_P95', 'Dip_P40', 'Dip_P75', 'Dip_P90',
               'Profile_Days', 'Float_Shares',
               'Short_Percent_Of_Float', 'News_Tags', 'Latest_News', 'Reasons', 'DT_Move', 'DT_Volume',
               'DT_Catalyst', 'DT_Momentum', 'DT_Setup', 'DT_Squeeze', 'DT_Price', 'DT_Penalty', 'DT_Tox_Penalty',
               # intraday timing and trend cycle (osa_sip/intraday.py)
               'Entry_State', 'Chase_Line', 'Entry_Note', 'Intraday_Trend', 'Peak_Broken', 'Peak_Time',
               'Break_Time', 'Selloff_Type', 'Cycle_Note', 'Entry_Window', 'Peak_Window', 'Bounce_Window',
               'Intraday_Last', 'Session_High', 'Session_Low', 'Timing_Days', 'Bars_Source', 'Chart',
               # daily direction (signals.py), read by the trader (osa_sip/broker)
               'Direction', 'ATR_14',
               # the session a list is for and the session method (session_list)
               'Session_Phase', 'Day_Score', 'Session_Score', 'Session_Move', 'Session_Levels', 'PM_Last', 'AH_Last',
               'PM_Buy_Window', 'PM_Sell_Window', 'PM_Dip_Pct', 'PM_Swing_Pct', 'PM_Timing_Days',
               'AH_Buy_Window', 'AH_Sell_Window', 'AH_Dip_Pct', 'AH_Swing_Pct', 'AH_Timing_Days',
               # the SIP regression's corrections in this row's score and levels (regression/apply.py)
               'Regression_Adj', 'Regression_Note',
               # the technical confirmation gate (techcheck.py) and the news vs technical points of the score
               *techcheck.TECH_COLUMNS, 'News_Points', 'Tech_Points',
               # the toxicity score (toxicity.py: day trade only at toxicity_threshold with toxicity_day_only)
               'Market_Cap', 'Country', *toxicity.COLUMNS,
               # the hot picks (picks.py; internal: never in the public files)
               'Pick_Source', 'Pick_Reason', 'Pick_Size_Factor', 'Pick_Priority', 'Pick_Id', 'Pick_Slot', 'Etf_Slot',
               'Premium_Slot', 'Premium_Regime',
               # the macro calendar (python/osa_macro): the day's release times and the released readings
               'Macro_Event', 'Macro_Surprise']


def _news_text(row: dict) -> str:
    v = row.get('Latest_News')
    return '; '.join(map(str, v)) if isinstance(v, list) else str(v or '')


def to_frame(keep: list[dict]) -> pd.DataFrame:
    """The list as a table for the CSV file (lists joined with '; '), each row with its toxicity score."""
    rows = [{k: ('; '.join(v) if isinstance(v, list) else v) for k, v in toxicity.annotate(r, _news_text(r)).items()
             if k in CSV_COLUMNS} for r in keep]
    return pd.DataFrame(rows, columns=CSV_COLUMNS)
