#!/usr/bin/python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

# To calculate a bullish MACD reversal and find its entry point or peak momentum
# in Python, you compute the MACD line, signal line, and histogram, then detect
# when the MACD line crosses above the signal line.

import pandas as pd
import yfinance as yf

# 1. Fetch historical price data
df = yf.download("WOLF", start="2025-01-01", end="2026-10-09")

# 2. Calculate EMAs and MACD components
short_ema = df["Close"].ewm(span=12, adjust=False).mean()
long_ema = df["Close"].ewm(span=26, adjust=False).mean()

df["MACD_Line"] = short_ema - long_ema
df["Signal_Line"] = df["MACD_Line"].ewm(span=9, adjust=False).mean()
df["Histogram"] = df["MACD_Line"] - df["Signal_Line"]

# 3. Detect Bullish Crossover (MACD crosses above Signal Line)
# MACD is currently above signal line, but was below or equal on the previous candle
df["Bullish_Crossover"] = (df["MACD_Line"] > df["Signal_Line"]) & (
    df["MACD_Line"].shift(1) <= df["Signal_Line"].shift(1)
)

# Filter rows where a bullish reversal signal triggers
bullish_signals = df[df["Bullish_Crossover"]]
print(bullish_signals[["Close", "MACD_Line", "Signal_Line", "Histogram"]])

