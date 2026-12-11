# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Stocks in play: the activity and setup measures of one stock, its SIP score, direction and trade
plan.

A stock is "in play" when it trades far more than usual, moves or gaps a lot, has a wide range and
has news, so traders are watching it today. The SIP score (0-100) rates that activity and how clean
the technical setup is in the direction the stock is moving:

  Activity (up to 60)
    volume     25  relative volume: today's volume / the 20 day average (4x or more scores full)
    move       15  the bigger of today's change and the opening gap (10% or more scores full)
    range      10  ATR 14 as a % of price (6% or more scores full)
    catalyst   10  news in the last news_days days (tagged news 10, other news 6)
  Setup in the stock's direction (up to 40)
    SAR        10  Parabolic SAR on the right side, flipped in the last fresh_bars bars scores full
    MACD       10  MACD on the right side of its signal, crossed in the last fresh_bars bars scores full
    trend       8  ADX 14 of 25 or more with +DI / -DI agreeing scores full
    breakout    8  close beyond the prior 20 day high (long) or low (short)
    squeeze     4  short interest of 10% / 20% or more of the float, or a float under 20M shares

Direction: seven votes (SAR, MACD, EMA 9 vs 20, close vs VWAP, RSI vs 50, +DI vs -DI and today's
change) from -7 to +7: Bullish at +2 or more, Bearish at -2 or less, else Mixed.
"""

from __future__ import annotations

import math

import numpy as np
import pandas as pd

from . import model_params
from .config import Settings

DIRECTION_ACTION = {'Bullish': 'LONG WATCH', 'Bearish': 'SHORT WATCH'}


def _f(value):
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(v) or math.isinf(v) else v


def bars_since_change(series: pd.Series) -> int | None:
    """Bars since the sign of the series last changed (0 = changed on the last bar)."""
    s = np.sign(series.dropna())
    s = s[s != 0]
    if len(s) < 2:
        return None
    changes = np.flatnonzero(s.to_numpy()[1:] != s.to_numpy()[:-1])
    return None if len(changes) == 0 else int(len(s) - 2 - changes[-1])


def measure(df: pd.DataFrame, info: dict, news: pd.DataFrame, settings: Settings) -> dict:
    """Every measure of one stock from its daily bars with indicators, its profile and recent news."""
    info = info or {}
    last, prev = df.iloc[-1], df.iloc[-2]
    close, prev_close = float(last['Close']), float(prev['Close'])
    avg20 = float(df['Volume'].iloc[-21:-1].mean())
    high20, low20 = float(df['High'].iloc[-21:-1].max()), float(df['Low'].iloc[-21:-1].min())
    year = df.iloc[-252:]
    atr = _f(last['ATR_14'])

    float_shares = _f(info.get('floatShares'))
    shares_short = _f(info.get('sharesShort'))
    short_pct = _f(info.get('shortPercentOfFloat'))
    if short_pct is None and shares_short and float_shares:
        short_pct = shares_short / float_shares

    votes = {
        'Vote_SAR': int(last['SAR_Trend']),
        'Vote_MACD': int(np.sign(last['MACD'] - last['MACD_Signal'])) if _f(last['MACD_Signal']) is not None else 0,
        'Vote_EMA': int(np.sign(last['EMA_9'] - last['EMA_20'])) if _f(last['EMA_20']) is not None else 0,
        'Vote_VWAP': int(np.sign(close - last['VWAP'])) if _f(last['VWAP']) is not None else 0,
        'Vote_RSI': int(np.sign(last['RSI_14'] - 50)) if _f(last['RSI_14']) is not None else 0,
        'Vote_DI': int(np.sign(last['Plus_DI'] - last['Minus_DI'])) if _f(last['Minus_DI']) is not None else 0,
        'Vote_Day': int(np.sign(close - prev_close)),
    }
    direction_score = sum(votes.values())
    dv = model_params.of(settings)['direction_votes']          # the live rules (model_params.py)
    direction = 'Bullish' if direction_score >= dv else 'Bearish' if direction_score <= -dv else 'Mixed'

    tagged = news[news['Tags'] != 'General'] if not news.empty else news
    m = {
        'As_Of': df.index[-1].strftime('%Y-%m-%d'),
        'Close': round(close, 4), 'Prev_Close': round(prev_close, 4),
        'Change': close / prev_close - 1 if prev_close else np.nan,
        'Gap': float(last['Open']) / prev_close - 1 if prev_close else np.nan,
        'Day_High': float(last['High']), 'Day_Low': float(last['Low']),
        'Volume': float(last['Volume']), 'Avg_Volume_20': avg20,
        'RVOL': float(last['Volume']) / avg20 if avg20 else np.nan,
        'ATR_14': atr, 'ATR_Pct': atr / close if atr and close else np.nan,
        'RSI_14': _f(last['RSI_14']), 'ADX_14': _f(last['ADX_14']),
        'Plus_DI': _f(last['Plus_DI']), 'Minus_DI': _f(last['Minus_DI']),
        'PSAR': _f(last['PSAR']), 'SAR_Trend': int(last['SAR_Trend']),
        'SAR_Flip_Bars': bars_since_change(df['SAR_Trend']),
        'MACD': _f(last['MACD']), 'MACD_Signal': _f(last['MACD_Signal']), 'MACD_Hist': _f(last['MACD_Hist']),
        'MACD_Hist_Prev': _f(prev['MACD_Hist']),
        'MACD_Cross_Bars': bars_since_change(df['MACD_Hist']),
        'EMA_9': _f(last['EMA_9']), 'EMA_20': _f(last['EMA_20']), 'VWAP_20': _f(last['VWAP']),
        'High_20': high20, 'Low_20': low20,
        'Breakout': 'Up' if close > high20 else 'Down' if close < low20 else '',
        'High_52W': float(year['High'].max()), 'Low_52W': float(year['Low'].min()),
        'Float_Shares': float_shares, 'Short_Percent_Of_Float': short_pct,
        'Days_To_Cover': _f(info.get('shortRatio')),
        'Market_Cap': _f(info.get('marketCap')),
        'Company': info.get('longName') or info.get('shortName') or '',
        'Sector': info.get('sector') or '', 'Industry': info.get('industry') or '',
        'News_Count': len(news), 'Tagged_News_Count': len(tagged),
        'Latest_News': '' if news.empty else str(news.iloc[-1]['Detail']),
        'News_Tags': '' if news.empty else ', '.join(sorted({t.strip() for s in news['Tags'] for t in s.split(',')})),
        **votes, 'Direction_Score': direction_score, 'Direction': direction,
    }
    m['Dist_52W_High'] = close / m['High_52W'] - 1 if m['High_52W'] else np.nan
    return m


def _steps(value, steps: list[tuple[float, float]]) -> float:
    """Points of the first (threshold, points) step that value reaches; steps from high to low."""
    if value is None or value != value:
        return 0.0
    for threshold, points in steps:
        if value >= threshold:
            return points
    return 0.0


def score(m: dict, settings: Settings) -> dict:
    """The SIP score parts and total (see the module notes)."""
    side = 1 if m['Direction'] == 'Bullish' else -1 if m['Direction'] == 'Bearish' else \
        (1 if m['Direction_Score'] > 0 else -1 if m['Direction_Score'] < 0 else (1 if (m['Change'] or 0) >= 0 else -1))
    fresh = settings.fresh_bars
    P = model_params.of(settings)                               # the live rules (model_params.py)
    move = max(abs(m['Change']) if m['Change'] == m['Change'] else 0, abs(m['Gap']) if m['Gap'] == m['Gap'] else 0)

    sar_aligned = m['SAR_Trend'] == side
    sar = P['sar_fresh'] if sar_aligned and m['SAR_Flip_Bars'] is not None and m['SAR_Flip_Bars'] < fresh else \
        P['sar_aligned'] if sar_aligned else 0
    hist, hist_prev = m['MACD_Hist'], m['MACD_Hist_Prev']
    macd_aligned = hist is not None and np.sign(hist) == side
    if macd_aligned and m['MACD_Cross_Bars'] is not None and m['MACD_Cross_Bars'] < fresh:
        macd = P['macd_fresh']
    elif macd_aligned and hist_prev is not None and (hist - hist_prev) * side > 0:
        macd = P['macd_rising']
    else:
        macd = P['macd_aligned'] if macd_aligned else 0
    adx, di_aligned = m['ADX_14'] or 0, m['Vote_DI'] == side
    trend = P['trend_strong'] if adx >= P['trend_strong_adx'] and di_aligned else \
        P['trend_aligned'] if adx >= P['trend_adx'] and di_aligned else P['trend_weak'] if adx >= P['trend_adx'] else 0
    if (side > 0 and m['Breakout'] == 'Up') or (side < 0 and m['Breakout'] == 'Down'):
        breakout = P['breakout_full']
    elif (side > 0 and m['Close'] >= P['breakout_near_long'] * m['High_20']) or \
            (side < 0 and m['Close'] <= P['breakout_near_short'] * m['Low_20']):
        breakout = P['breakout_near']
    else:
        breakout = 0
    squeeze = min(float(P['squeeze_max']), _steps(m['Short_Percent_Of_Float'], [tuple(x) for x in P['short_steps']]) +
                  (P['small_float_points'] if m['Float_Shares'] and m['Float_Shares'] < P['small_float'] else 0))
    catalyst = P['catalyst_tagged'] if m['Tagged_News_Count'] else P['catalyst_news'] if m['News_Count'] else 0

    parts = {
        'Score_Volume': _steps(m['RVOL'], [tuple(x) for x in P['volume_steps']]),
        'Score_Move': _steps(move, [tuple(x) for x in P['move_steps']]),
        'Score_Range': _steps(m['ATR_Pct'], [tuple(x) for x in P['range_steps']]),
        'Score_Catalyst': catalyst,
        'Score_SAR': sar, 'Score_MACD': macd, 'Score_Trend': trend, 'Score_Breakout': breakout,
        'Score_Squeeze': squeeze,
    }
    activity = sum(parts[k] for k in ('Score_Volume', 'Score_Move', 'Score_Range', 'Score_Catalyst'))
    total = sum(parts.values())
    return {'SIP_Score': round(float(total), 1), 'Activity_Score': float(activity),
            'Setup_Score': float(total - activity), 'Side': 'Long' if side > 0 else 'Short', **parts}


def plan(m: dict, s: dict, settings: Settings) -> dict:
    """
    Action and levels. LONG WATCH / SHORT WATCH need a Bullish / Bearish direction and a SIP score of
    min_score or more; anything else is WATCH. Long: enter on a break above today's high; the stop is
    the Parabolic SAR when it is below the entry and within 1.5 ATR, else 1.5 ATR below the entry;
    targets are 1 and 2 times that risk above the entry. Short is the mirror image from today's low.
    """
    action = DIRECTION_ACTION.get(m['Direction'], 'WATCH') if s['SIP_Score'] >= settings.min_score else 'WATCH'
    atr = m['ATR_14'] or 0
    out = {'Action': action, 'Entry': np.nan, 'Stop': np.nan, 'Target_1': np.nan, 'Target_2': np.nan,
           'Risk_Per_Share': np.nan}
    if atr <= 0:
        return out
    long_side = s['Side'] == 'Long'
    entry = m['Day_High'] if long_side else m['Day_Low']
    k = model_params.of(settings)['stop_atr']                   # the live rules (model_params.py)
    stop = entry - k * atr if long_side else entry + k * atr
    sar = m['PSAR']
    if sar is not None and (stop < sar < entry if long_side else entry < sar < stop):
        stop = sar
    risk = abs(entry - stop)
    sign = 1 if long_side else -1
    levels = {'Entry': round(entry, 2), 'Stop': round(stop, 2), 'Target_1': round(entry + sign * risk, 2),
              'Target_2': round(entry + sign * 2 * risk, 2)}
    if not all(v > 0 for v in levels.values()):     # an ATR off the price's scale (bad / unadjusted daily bars,
        return out                                  # 11/07 WFF: ATR 36.70 on 1.31, Target 1 -53.96): no levels
    out.update({**levels, 'Risk_Per_Share': round(risk, 2)})
    return out


def reasons(m: dict, s: dict, settings: Settings) -> str:
    """Plain words for the strongest signals."""
    out = []
    if m['RVOL'] == m['RVOL'] and m['RVOL'] >= 1.5:
        out.append(f"volume {m['RVOL']:.1f}x average")
    if m['Gap'] == m['Gap'] and abs(m['Gap']) >= 0.03:
        out.append(f"gapped {m['Gap']:+.1%}")
    if m['Change'] == m['Change'] and abs(m['Change']) >= 0.03:
        out.append(f"moved {m['Change']:+.1%}")
    if s['Score_SAR'] == 10:
        bars = m['SAR_Flip_Bars']
        when = 'today' if not bars else '1 day ago' if bars == 1 else f"{bars} days ago"
        out.append(f"SAR flipped {'up' if m['SAR_Trend'] > 0 else 'down'} {when}")
    if s['Score_MACD'] == 10:
        out.append('fresh MACD cross')
    if s['Score_Breakout'] == 8:
        out.append(f"broke the 20 day {'high' if m['Breakout'] == 'Up' else 'low'}")
    if s['Score_Trend'] == 8:
        out.append(f"strong trend (ADX {m['ADX_14']:.0f})")
    # no news here: Reasons is public text (the desktop apps show the news)
    if m['Short_Percent_Of_Float'] and m['Short_Percent_Of_Float'] >= 0.20:
        out.append(f"short interest {m['Short_Percent_Of_Float']:.0%} of float")
    rsi = m['RSI_14']
    if rsi is not None and ((s['Side'] == 'Long' and rsi >= 80) or (s['Side'] == 'Short' and rsi <= 20)):
        out.append(f"extended (RSI {rsi:.0f}), chasing risk")
    return '; '.join(out)
