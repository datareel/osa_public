# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Trend duration projection, BUY / HOLD / SELL / SHORT SELL action and price targets.

The duration comes from the ticker's own history: every past run of the same trend
that lasted at least as long as the current one, and how much longer those runs went on.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from .config import TIMESTAMP_FORMAT


def add_trend_age(df: pd.DataFrame) -> pd.DataFrame:
    """Trend_Age = how many bars the current confirmed trend has lasted so far."""
    run_id = (df['Trend'] != df['Trend'].shift()).cumsum()
    df['Trend_Age'] = df.groupby(run_id).cumcount() + 1
    return df


def add_bar_actions(df: pd.DataFrame, fresh_bars: int) -> pd.DataFrame:
    """Per bar action from the confirmed trend and its age."""
    bull, bear = df['Trend'] == 'Bullish', df['Trend'] == 'Bearish'
    fresh = df['Trend_Age'] <= fresh_bars
    df['Action'] = np.select([bull & fresh, bull, bear & fresh, bear, df['Trend'] == 'Sideways'],
                             ['BUY', 'HOLD', 'SHORT SELL', 'SELL', 'HOLD'], default='')
    return df


def past_run_lengths(df: pd.DataFrame, trend: str) -> np.ndarray:
    """Lengths of every finished run of `trend` (the first, cut-off run and the ongoing run are skipped)."""
    labelled = df[df['Trend'] != 'Warmup']
    runs = labelled.groupby((labelled['Trend'] != labelled['Trend'].shift()).cumsum())
    lengths = [(g['Trend'].iloc[0], len(g)) for _, g in runs]
    return np.array([n for t, n in lengths[1:-1] if t == trend], dtype=float)


def project_duration(df: pd.DataFrame, horizon: int) -> dict:
    trend = df['Trend'].iloc[-1]
    age = int(df['Trend_Age'].iloc[-1])
    lengths = past_run_lengths(df, trend)
    survivors = lengths[lengths >= age]
    result = {'Trend': trend, 'Trend_Age_Bars': age, 'Past_Runs': len(lengths),
              'Comparable_Runs': len(survivors),
              'Median_Run_Bars': float(np.median(lengths)) if len(lengths) else np.nan,
              'Expected_Remaining_Bars': np.nan, 'Prob_Continue': np.nan, 'Horizon_Bars': horizon}
    if len(survivors) >= 3:
        result['Expected_Remaining_Bars'] = float(max(np.median(survivors) - age, 0))
        result['Prob_Continue'] = round(float((survivors >= age + horizon).mean()), 2)
    result['Confidence'] = 'High' if len(survivors) >= 15 else 'Medium' if len(survivors) >= 8 else 'Low'
    return result


def price_targets(df: pd.DataFrame, lookback: int = 20) -> dict:
    """
    ATR and swing levels from the last bar.
    - Uptrend:   sell (take profit) targets above price, buy-the-dip at EMA 20, stop at the SAR.
    - Downtrend: buy targets below price, sell-the-rally at EMA 20, short stop at the SAR.
    - Sideways:  buy near the range low, sell near the range high.
    """
    last = df.iloc[-1]
    close, atr, psar = last['Close'], last['ATR_14'], last['PSAR']
    recent = df.tail(lookback)
    range_low, range_high = recent['Low'].min(), recent['High'].max()
    trend = last['Trend']
    nan = np.nan
    if trend == 'Bullish':
        return {'Sell_Target_1': max(close + atr, range_high), 'Sell_Target_2': close + 2 * atr,
                'Sell_Target_3': close + 3 * atr, 'Buy_Target_1': last['EMA_20'], 'Buy_Target_2': nan,
                'Buy_Target_3': nan, 'Stop': min(psar, close - 2 * atr)}
    if trend == 'Bearish':
        return {'Buy_Target_1': min(close - atr, range_low), 'Buy_Target_2': close - 2 * atr,
                'Buy_Target_3': close - 3 * atr, 'Sell_Target_1': last['EMA_20'], 'Sell_Target_2': nan,
                'Sell_Target_3': nan, 'Stop': max(psar, close + 2 * atr)}
    return {'Buy_Target_1': range_low, 'Buy_Target_2': range_low - atr, 'Buy_Target_3': nan,
            'Sell_Target_1': range_high, 'Sell_Target_2': range_high + atr, 'Sell_Target_3': nan, 'Stop': nan}


def decide_action(df: pd.DataFrame, duration: dict, fresh_bars: int) -> tuple[str, str]:
    """Action for the latest bar and the reason for it."""
    trend, age = duration['Trend'], duration['Trend_Age_Bars']
    remaining, rsi = duration['Expected_Remaining_Bars'], df['RSI_14'].iloc[-1]
    if remaining == remaining:
        mature = remaining <= 1
    else:   # it has outlasted almost every past run of the same trend
        mature = duration['Past_Runs'] >= 3 and duration['Comparable_Runs'] < 3

    if trend == 'Bullish':
        if age <= fresh_bars:
            return 'BUY', f'new uptrend ({age} bars old)'
        if mature:
            return 'SELL', 'uptrend has run longer than most past uptrends - take profit at the sell targets'
        if rsi >= 70:
            return 'SELL', f'uptrend is overbought (RSI {rsi:.0f}) - take profit at the sell targets'
        return 'HOLD', 'uptrend still running - hold longs, sell into the sell targets, buy dips at the buy target'
    if trend == 'Bearish':
        if age <= fresh_bars:
            return 'SHORT SELL', f'new downtrend ({age} bars old)'
        if mature:
            return 'BUY', 'downtrend has run longer than most past downtrends - buy at the buy targets / cover shorts'
        if rsi <= 30:
            return 'BUY', f'downtrend is oversold (RSI {rsi:.0f}) - buy at the buy targets / cover shorts'
        return 'SELL', 'downtrend still running - stay out of longs, buy only at the buy targets'
    return 'HOLD', 'sideways range - buy near the range low, sell near the range high'


def future_index(index: pd.DatetimeIndex, bars: int, interval: str, intraday: bool) -> pd.DatetimeIndex:
    """Timestamps of the next `bars` bars, skipping weekends and (intraday) closed hours."""
    if bars <= 0:
        return pd.DatetimeIndex([], tz=index.tz)
    last = index[-1]
    if not intraday:
        freq = {'1wk': 'W-FRI', '1mo': 'BMS', '3mo': 'BQS'}.get(interval, 'B')
        return pd.date_range(last, periods=bars + 1, freq=freq, tz=index.tz)[1:]
    times = sorted(set(index.time))
    stamps, day = [], last.normalize()
    while len(stamps) < bars:
        for t in times:
            ts = pd.Timestamp.combine(day.date(), t)
            ts = ts.tz_localize(index.tz) if index.tz is not None else ts
            if ts > last:
                stamps.append(ts)
                if len(stamps) == bars:
                    break
        day = day + pd.offsets.BDay(1)
    return pd.DatetimeIndex(stamps)


def forecast(df: pd.DataFrame, interval: str, intraday: bool, horizon: int,
             fresh_bars: int) -> tuple[dict, pd.DatetimeIndex]:
    """Forecast summary for the latest bar plus the timestamps of the projected bars."""
    duration = project_duration(df, horizon)
    targets = price_targets(df)
    action, reason = decide_action(df, duration, fresh_bars)

    last = df.iloc[-1]
    closes = df['Close'].tail(20).to_numpy(float)
    slope = float(np.polyfit(np.arange(len(closes)), closes, 1)[0]) if len(closes) > 1 else 0.0
    remaining = duration['Expected_Remaining_Bars']
    bars = int(remaining) if remaining == remaining else 0
    future = future_index(df.index, max(bars, 1), interval, intraday)
    if duration['Trend'] == 'Bullish':
        slope = max(slope, 0.0)      # an uptrend projection never points down
    elif duration['Trend'] == 'Bearish':
        slope = min(slope, 0.0)      # a downtrend projection never points up
    else:
        slope = 0.0                  # a sideways range is projected flat
    # Keep the projected move inside a typical random walk range: ATR x sqrt(bars)
    limit = last['ATR_14'] * np.sqrt(bars)
    move = float(np.clip(slope * bars, -limit, limit)) if bars > 0 else 0.0
    adx_change = last['ADX_14'] - df['ADX_14'].iloc[-6] if len(df) > 6 else np.nan

    # Daily and longer bars carry no time of day
    bar_fmt = TIMESTAMP_FORMAT if intraday else '%Y-%m-%d'
    summary = {
        'As_Of': df.index[-1].strftime(bar_fmt),
        'Close': float(last['Close']), 'Action': action, 'Reason': reason, **duration,
        'Expected_End': future[bars - 1].strftime(bar_fmt) if bars > 0 else '',
        'Slope_Per_Bar': slope,
        'Projected_Price_At_End': float(last['Close'] + move) if bars > 0 else np.nan,
        'ATR_14': float(last['ATR_14']), 'RSI_14': float(last['RSI_14']), 'ADX_14': float(last['ADX_14']),
        'ADX_Change_5_Bars': float(adx_change), 'Score': int(last['Score']),
        'SMA_50': float(last['SMA_50']), 'SMA_200': float(last['SMA_200']),
        'EMA_9': float(last['EMA_9']), 'EMA_20': float(last['EMA_20']), 'VWAP': float(last['VWAP']),
        'PSAR': float(last['PSAR']), 'MACD': float(last['MACD']), 'MACD_Signal': float(last['MACD_Signal']),
        **{k: float(v) for k, v in targets.items()},
    }
    return summary, future
