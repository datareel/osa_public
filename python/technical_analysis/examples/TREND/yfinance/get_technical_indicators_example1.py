#!/usr/bin/python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

# Python script to fetch the data and calculate SAR, MACD, 200 MA, 50 MA, VWAP, RSI, EMA 9, and EMA 20

import sys
import os
import time
import datetime
import argparse
import yfinance as yf
import pandas as pd
import pandas_ta as ta

# Download historical data using yfinance
# Note: VWAP requires intraday data (like 5m, 15m, 1h) to calculate correctly across a day.
# If using daily data, VWAP is usually approximated using typical price and daily volume.
ticker = "WOLF"
# df = yf.download(ticker, period="ytd", interval="1d")
df = yf.download(ticker, period="1wk", interval="5m")

# Clean column names (yfinance sometimes returns MultiIndex columns)
df.columns = df.columns.get_level_values(0) if isinstance(df.columns, pd.MultiIndex) else df.columns

# For a pandas DataFrame output
# print(df.columns)

# Calculate Indicators using pandas-ta

# Moving Averages (SMA 50 and SMA 200)
df['MA50'] = ta.sma(df['Close'], length=50)
df['MA200'] = ta.sma(df['Close'], length=200)

# Exponential Moving Averages (EMA 9 and EMA 20)
df['EMA9'] = ta.ema(df['Close'], length=9)
df['EMA20'] = ta.ema(df['Close'], length=20)

# Relative Strength Index (RSI)
df['RSI'] = ta.rsi(df['Close'], length=14)

# Moving Average Convergence Divergence (MACD)
# This returns a DataFrame with MACD line, Signal line, and Histogram
macd = ta.macd(df['Close'], fast=12, slow=26, signal=9)
df = pd.concat([df, macd], axis=1)

# Parabolic SAR (Stop and Reverse)
# This returns a DataFrame with SAR values
# Calculate PSAR (returns PSARl, PSARs, PSARaf, PSARr)
# psar_df = ta.psar(df["High"], df["Low"], df["Close"], af0=0.02, af=0.02, max_af=0.2)
# Merge long and short values into a single column
# df["PSAR"] = psar_df["PSARl_0.02_0.2"].fillna(psar_df["PSARs_0.02_0.2"])
psar_df = ta.psar(df['High'], df['Low'], df['Close'], af=0.02, max_af=0.2)
# Combine the active SAR column into the main dataframe
df['SAR'] = psar_df['PSARl_0.02_0.2'].combine_first(psar_df['PSARs_0.02_0.2'])

# Volume Weighted Average Price (VWAP)
# Note: pandas-ta expects a DatetimeIndex to calculate VWAP properly
df['VWAP'] = ta.vwap(high=df['High'], low=df['Low'], close=df['Close'], volume=df['Volume'])

# To display a sample of the latest data with indicators
print(df.tail())


# Format Date and Time
# Ensure the Index is a DateTime object, reset it to a column, and format it
#df = df.reset_index()
#df.rename(columns={df.columns[0]: 'Datetime'}, inplace=True)
#df['Datetime'] = pd.to_datetime(df['Datetime']).dt.strftime('%Y-%m-%d %H:%M:%S')
df = df.reset_index()
df.rename(columns={df.columns[0]: 'Datetime'}, inplace=True)
df['Datetime'] = pd.to_datetime(df['Datetime']).dt.strftime('%Y-%m-%d %H:%M:%S')

# Format dataframe for clean CSV output
##df.index = df.index.date  # Strip time zones and keep clean dates
##df.index.name = 'Date'

output_file = "technical_indicators_example1.csv"
 
# Save to CSV
df.to_csv(output_file)

sys.exit(0)
