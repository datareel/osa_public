# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Short interest pattern, short squeeze check and the final squeeze-adjusted action.

Short interest is reported twice a month, so it can be a few weeks old.
"""

from __future__ import annotations

import numpy as np
import pandas as pd


def _num(info: dict, key: str):
    v = info.get(key)
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and v == v else None


def analyze_short_interest(info: dict, df: pd.DataFrame, trend: str, catalysts: pd.DataFrame,
                           news_days: int) -> dict:
    """
    Short squeeze score (0-6, one point each):
      1. short interest is 15% or more of the float
      2. short interest is 25% or more of the float
      3. days to cover is 5 or more
      4. price breakout: close above the prior 20 bar high, or a new uptrend
      5. volume spike: last volume 1.5x or more of the 20 bar average
      6. a news catalyst in the last news_days days
    The short interest pattern compares shares short with the prior month:
    rising short interest in an uptrend adds squeeze fuel; falling short interest in an
    uptrend means shorts are covering (confirms it); rising short interest in a downtrend
    confirms the downtrend.
    """
    info = info or {}
    shares_short, prior = _num(info, 'sharesShort'), _num(info, 'sharesShortPriorMonth')
    float_shares, avg_volume = _num(info, 'floatShares'), _num(info, 'averageVolume')
    short_pct = _num(info, 'shortPercentOfFloat')
    if short_pct is None and shares_short and float_shares:
        short_pct = shares_short / float_shares
    days_to_cover = _num(info, 'shortRatio')
    if days_to_cover is None and shares_short and avg_volume:
        days_to_cover = shares_short / avg_volume
    change = shares_short / prior - 1 if shares_short and prior else None
    as_of = info.get('dateShortInterest')
    as_of = pd.to_datetime(as_of, unit='s').strftime('%Y-%m-%d') if isinstance(as_of, (int, float)) else ''

    if short_pct is None:
        return {'Short_Squeeze_Score': np.nan, 'Short_Squeeze_Risk': 'Unavailable',
                'Short_Interest_Pattern': 'Unavailable'}

    last = df.iloc[-1]
    prior_high = float(df['High'].iloc[-21:-1].max())
    avg20 = df['Volume'].iloc[-21:-1].mean()
    volume_ratio = float(last['Volume'] / avg20) if avg20 else np.nan
    news = catalysts[catalysts['Type'] == 'News'] if not catalysts.empty else catalysts
    checks = {
        'Short interest >= 15% of float': short_pct >= 0.15,
        'Short interest >= 25% of float': short_pct >= 0.25,
        'Days to cover >= 5': days_to_cover is not None and days_to_cover >= 5,
        'Price breakout (above 20 bar high or new uptrend)':
            last['Close'] > prior_high or (trend == 'Bullish' and last['Trend_Age'] <= 5),
        'Volume spike (>= 1.5x 20 bar average)': volume_ratio == volume_ratio and volume_ratio >= 1.5,
        f'News catalyst in the last {news_days} days': len(news) > 0,
    }
    score = int(sum(bool(v) for v in checks.values()))
    risk = 'High' if score >= 5 else 'Moderate' if score >= 3 else 'Low'

    # Short interest pattern relative to the trend
    if change is None:
        pattern = 'No prior month data'
    elif change >= 0.05:
        pattern = {'Bullish': 'Rising into uptrend (squeeze fuel)',
                   'Bearish': 'Rising (confirms downtrend)'}.get(trend, 'Rising')
    elif change <= -0.05:
        pattern = {'Bullish': 'Falling (short covering confirms uptrend)',
                   'Bearish': 'Falling (shorts taking profit)'}.get(trend, 'Falling')
    else:
        pattern = 'Stable'
    return {
        'Short_Squeeze_Score': score, 'Short_Squeeze_Risk': risk,
        'Short_Checks_Passed': '; '.join(k for k, v in checks.items() if v),
        'Shares_Short': shares_short, 'Shares_Short_Prior_Month': prior,
        'Short_Interest_Change': round(change, 4) if change is not None else np.nan,
        'Short_Interest_Pattern': pattern,
        'Short_Percent_Of_Float': round(short_pct, 4),
        'Days_To_Cover': round(days_to_cover, 2) if days_to_cover else np.nan,
        'Float_Shares': float_shares, 'Short_Interest_Date': as_of,
        'Volume_Ratio_20': round(volume_ratio, 2) if volume_ratio == volume_ratio else np.nan,
        'Breakout_Level': prior_high,
    }


def short_confirmation(trend: str, short: dict) -> str:
    """Whether the short interest pattern confirms the trend."""
    pattern = short.get('Short_Interest_Pattern', 'Unavailable')
    if pattern in ('Unavailable', 'No prior month data', 'Stable'):
        return 'Neutral'
    if trend == 'Bullish':
        return 'Confirms' if pattern.startswith(('Falling', 'Rising into')) else 'Neutral'
    if trend == 'Bearish':
        return 'Confirms' if pattern.startswith('Rising') else 'Conflicts'
    return 'Neutral'


def squeeze_adjust(f: dict, options_action: str, gamma: dict, short: dict) -> dict:
    """Final action after the squeeze checks, plus squeeze price targets."""
    action, notes = options_action, []
    gamma_risk, short_risk = gamma.get('Gamma_Squeeze_Risk'), short.get('Short_Squeeze_Risk')
    squeeze_on = 'High' in (gamma_risk, short_risk)
    squeeze_watch = 'Moderate' in (gamma_risk, short_risk)

    if squeeze_on and action == 'SHORT SELL':
        action = 'HOLD'
        notes.append('squeeze risk is high - shorting held back')
    elif squeeze_on and f['Trend'] == 'Bullish' and action == 'SELL':
        action = 'HOLD'
        notes.append('squeeze risk is high - hold for the squeeze targets instead of selling early')
    elif squeeze_on and f['Trend'] == 'Sideways':
        level = short.get('Breakout_Level', np.nan)
        notes.append(f"squeeze risk is high - watch for a break above {level:.2f}" if level == level
                     else 'squeeze risk is high - watch for an upside breakout')
    elif squeeze_on:
        notes.append('squeeze risk is high - expect larger and faster moves than the targets suggest')
    elif squeeze_watch:
        notes.append('moderate squeeze risk')

    targets = []
    if squeeze_on or squeeze_watch:
        targets = sorted({round(t, 2) for t in (gamma.get('Call_Wall', np.nan), f['Close'] + 3 * f['ATR_14'])
                          if t == t and t > f['Close']})
    return {'Final_Action': action, 'Squeeze_Note': '; '.join(notes),
            'Squeeze_Target_1': targets[0] if targets else np.nan,
            'Squeeze_Target_2': targets[1] if len(targets) > 1 else np.nan}
