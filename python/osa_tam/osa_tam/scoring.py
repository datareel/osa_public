# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""Bullish score used to rank tickers from most to least bullish."""

from __future__ import annotations

import math


def _num(row: dict, key: str):
    try:
        v = float(row.get(key))
    except (TypeError, ValueError):
        return None
    return None if math.isnan(v) else v


def bullish_score(row: dict) -> dict:
    """
    0-100, higher is more bullish:
      indicator votes   up to 45  (latest trend score -7..+7, scaled)
      confirmed trend   up to 15  (bullish 15, sideways 7.5, bearish 0)
      options flow      up to 15  (bullish 15, neutral / unavailable 7.5, bearish 0)
      gamma squeeze     up to 10  (score out of 5; 5 when unavailable)
      short squeeze     up to 10  (score out of 6; 5 when unavailable)
      short pattern     up to 5   (confirms an uptrend 5, neutral 2.5, confirms a downtrend 0)
    """
    score = _num(row, 'Score') or 0
    trend = row.get('Trend')
    short_conf = row.get('Short_Confirmation', 'Neutral')
    if short_conf == 'Confirms':
        short_part = 5.0 if trend == 'Bullish' else 0.0 if trend == 'Bearish' else 2.5
    elif short_conf == 'Conflicts':
        short_part = 5.0 if trend == 'Bearish' else 0.0
    else:
        short_part = 2.5
    gamma, short = _num(row, 'Gamma_Squeeze_Score'), _num(row, 'Short_Squeeze_Score')
    parts = {
        'Score_Votes': 45 * (score + 7) / 14,
        'Score_Trend': {'Bullish': 15, 'Sideways': 7.5}.get(trend, 0),
        'Score_Options': {'Bullish': 15, 'Bearish': 0}.get(row.get('Options_Bias'), 7.5),
        'Score_Gamma': 10 * gamma / 5 if gamma is not None else 5,
        'Score_Short': 10 * short / 6 if short is not None else 5,
        'Score_Short_Pattern': short_part,
    }
    parts = {k: round(v, 1) for k, v in parts.items()}
    return {'Bullish_Score': round(sum(parts.values()), 1), **parts}
