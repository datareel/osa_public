# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""OSA TAM (Open Stock Analysis Technical Analysis Model), Datareel Software Development.

Detects bullish, bearish or sideways trends from ADX, SAR, MACD, SMA 50/200,
EMA 9/20, VWAP and RSI, confirms them with options call/put volume, gamma
squeeze and short squeeze checks and recent catalysts, projects how long the
trend is likely to last and writes CSV files, charts and HTML reports under
~/osa_data.

NOTICE: Output is a rules based estimate from public market data. It is not
financial advice.
"""

__version__ = "1.0.0"
