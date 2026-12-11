#!/usr/bin/python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

import yfinance as yf
import pandas_ta as ta

# 1. Download historical stock data
df = yf.download("WOLF", start="2025-01-01", end="2026-01-01")

# 2. Automatically compute and append MACD columns to the DataFrame
df.ta.macd(close='Close', fast=12, slow=26, signal=9, append=True)

# Display columns (Typically named MACD_12_26_9, MACDh_12_26_9, and MACDs_12_26_9)
print(df.tail())
