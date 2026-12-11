#!/usr/bin/python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

# To calculate the bottom of a bearish trend (a bullish reversal) using MACD in Python,
# you look for a bullish crossover (where the MACD line crosses above the signal line),
# often combined with bullish divergence (where the price makes a lower low, but the
# MACD makes a higher low) or a zero-line/oversold turn

import numpy as np
import pandas as pd
import yfinance as yf

# 1. Fetch historical data
df = yf.download('WOLF', start='2025-01-01', end='2026-10-09')

# 2. Calculate EMAs and MACD
exp12 = df['Close'].ewm(span=12, adjust=False).mean()
exp26 = df['Close'].ewm(span=26, adjust=False).mean()
df['MACD'] = exp12 - exp26
df['Signal_Line'] = df['MACD'].ewm(span=9, adjust=False).mean()
df['Histogram'] = df['MACD'] - df['Signal_Line']

# 3. Identify potential bottom / bullish reversal signals
# Bullish crossover: MACD crosses above Signal Line
df['Crossover'] = (df['MACD'] > df['Signal_Line']) & (
    df['MACD'].shift(1) <= df['Signal_Line'].shift(1)
)

# Filter for bottom conditions: Crossover happens while MACD is below zero (oversold/bearish zone)
df['Bullish_Bottom_Signal'] = df['Crossover'] & (df['MACD'] < 0)

# Display the detected bottom signals
bottoms = df[df['Bullish_Bottom_Signal']]
print(bottoms[['Close', 'MACD', 'Signal_Line', 'Histogram']])

