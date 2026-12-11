#!/usr/bin/python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

import pandas as pd
import yfinance as yf

# 1. Download historical data
ticker = "WOLF"
df = yf.download(ticker, period="1wk", interval="5m")

# If multi-index columns are returned by yfinance, flatten them
#if isinstance(df.columns, pd.MultiIndex):
#  df.columns = df.columns.get_level_0()

# 2. Calculate SMA 50 and SMA 200
df["SMA_50"] = df["Close"].rolling(window=50).mean()
df["SMA_200"] = df["Close"].rolling(window=200).mean()

# 3. Detect Death Cross (SMA 50 crosses below SMA 200)
# Check where SMA_50 < SMA_200 and the previous day it was >= SMA_200
df["Previous_SMA_50"] = df["SMA_50"].shift(1)
df["Previous_SMA_200"] = df["SMA_200"].shift(1)

death_cross_condition = (
    (df["SMA_50"] < df["SMA_200"])
    & (df["Previous_SMA_50"] >= df["Previous_SMA_200"])
)

df["Death_Cross"] = death_cross_condition

# Filter rows where a death cross occurred
death_crosses = df[df["Death_Cross"]]
print("Detected Death Crosses:")
print(death_crosses[["Close", "SMA_50", "SMA_200"]])

# Check current bearish state (SMA 50 currently below SMA 200)
is_currently_bearish = df["SMA_50"].iloc[-1] < df["SMA_200"].iloc[-1]
print(f"\nIs {ticker} currently in a bearish SMA trend?: {is_currently_bearish}")
