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
import pandas as pd
import yfinance as yf
import pandas_ta as ta

# 1. Define configuration
TICKER_SYMBOL = "WOLF"
PERIOD = "1wk"       # Period of data to download (e.g., "1mo", "3mo", "1y")
INTERVAL = "5m"      # Use "1d", "1h", "15m", etc. (Note: VWAP requires intraday data like 1h or 15m)
OUTPUT_FILE = "technical_indicators_example2.csv"

print(f"Downloading data for {TICKER_SYMBOL}...")
# 2. Fetch data from Yahoo Finance
# proxy can be added here if needed: yf.download(..., proxy="PROXY_URL")
df = yf.download(tickers=TICKER_SYMBOL, period=PERIOD, interval=INTERVAL)

# Clean up multi-level column index if present in newer yfinance versions
if isinstance(df.columns, pd.MultiIndex):
    df.columns = df.columns.droplevel(1)

if df.empty:
    raise ValueError("No data retrieved. Check the ticker symbol or connection.")

print("Calculating technical indicators...")

# 3. Calculate Moving Averages and EMAs
df['MA50'] = ta.sma(df['Close'], length=50)
df['MA200'] = ta.sma(df['Close'], length=200)
df['EMA9'] = ta.ema(df['Close'], length=9)
df['EMA20'] = ta.ema(df['Close'], length=20)

# 4. Calculate RSI (Relative Strength Index)
df['RSI'] = ta.rsi(df['Close'], length=14)

# 5. Calculate MACD (Moving Average Convergence Divergence)
# Returns a DataFrame with MACD, MACD Signal, and MACD Histogram
macd_df = ta.macd(df['Close'], fast=12, slow=26, signal=9)
if macd_df is not None:
    df['MACD'] = macd_df['MACD_12_26_9']
    df['MACD_Signal'] = macd_df['MACDs_12_26_9']
    df['MACD_Hist'] = macd_df['MACDh_12_26_9']

# 6. Calculate Parabolic SAR (Stop and Reverse)
# Returns a DataFrame with Long and Short SAR columns; combined into one column here
sar_df = ta.psar(df['High'], df['Low'], df['Close'], af=0.02, max_af=0.2)
if sar_df is not None:
    df['SAR'] = sar_df.bfill(axis=1).iloc[:, 0]  # Merges long/short SAR into a single trackable column

# 7. Calculate VWAP (Volume Weighted Average Price)
# Note: VWAP resets daily and requires a valid datetime index with hourly/minute intervals
try:
    df['VWAP'] = ta.vwap(high=df['High'], low=df['Low'], close=df['Close'], volume=df['Volume'])
except Exception as e:
    print(f"VWAP calculation skipped or failed: {e}. (Ensure you are using intraday data like '1h' or '15m')")
    df['VWAP'] = None

# 8. Format Date and Time
# Ensure the Index is a DateTime object, reset it to a column, and format it
df = df.reset_index()
df.rename(columns={df.columns[0]: 'Datetime'}, inplace=True)
df['Datetime'] = pd.to_datetime(df['Datetime']).dt.strftime('%Y-%m-%d %H:%M:%S')

# 9. Save to CSV
df.to_csv(OUTPUT_FILE, index=False)
print(f"Success! Data exported to {OUTPUT_FILE}")
