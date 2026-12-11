#!/usr/bin/python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

import yfinance as yf
import pandas as pd

from calc_macd_example1 import calculate_macd

# 1. Download historical stock data using yfinance
ticker = "WOLF"
df = yf.download(ticker, start="2025-01-01", end="2026-01-01")

# Ensure column indexing handles multiple levels if applicable
if isinstance(df.columns, pd.MultiIndex):
    df.columns = df.columns.get_level_values(0)

# 2. Calculate Fast and Slow EMAs
ema_fast = df['Close'].ewm(span=12, adjust=False).mean()
ema_slow = df['Close'].ewm(span=26, adjust=False).mean()

# 3. Calculate MACD Line
df['MACD'] = ema_fast - ema_slow

# 4. Calculate Signal Line (9-day EMA of the MACD Line)
df['Signal_Line'] = df['MACD'].ewm(span=9, adjust=False).mean()

# 5. Calculate MACD Histogram
df['MACD_Histogram'] = df['MACD'] - df['Signal_Line']

# Display the final data containing MACD columns
print(df[['Close', 'MACD', 'Signal_Line', 'MACD_Histogram']].tail())

df = calculate_macd(df)

print(df[df['Bullish_Cross']].tail())
print(df[df['Bearish_Cross']].tail())
