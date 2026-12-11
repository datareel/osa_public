#!/usr/bin/python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

import numpy as np
import pandas as pd
import yfinance as yf
import matplotlib.pyplot as plt

def calculate_indicators(df, rsi_period=14, adx_period=14):
    # 1. Calculate RSI
    delta = df['Close'].diff()
    gain = (delta.where(delta > 0, 0)).rolling(window=rsi_period).mean()
    loss = (-delta.where(delta < 0, 0)).rolling(window=rsi_period).mean()
    
    # Avoid division by zero
    rs = gain / np.where(loss == 0, 0.00001, loss)
    df['RSI'] = 100 - (100 / (1 + rs))
    
    # 2. Calculate ADX
    df['H-L'] = df['High'] - df['Low']
    df['H-PC'] = abs(df['High'] - df['Close'].shift(1))
    df['L-PC'] = abs(df['Low'] - df['Close'].shift(1))
    df['TR'] = df[['H-L', 'H-PC', 'L-PC']].max(axis=1)
    
    df['+DM'] = np.where((df['High'] - df['High'].shift(1)) > (df['Low'].shift(1) - df['Low']), 
                         np.where((df['High'] - df['High'].shift(1)) > 0, df['High'] - df['High'].shift(1), 0), 0)
    df['-DM'] = np.where((df['Low'].shift(1) - df['Low']) > (df['High'] - df['High'].shift(1)), 
                         np.where((df['Low'].shift(1) - df['Low']) > 0, df['Low'].shift(1) - df['Low'], 0), 0)
    
    # Smoothed components
    tr_smooth = df['TR'].rolling(window=adx_period).sum()
    plus_di = 100 * (df['+DM'].rolling(window=adx_period).sum() / tr_smooth)
    minus_di = 100 * (df['-DM'].rolling(window=adx_period).sum() / tr_smooth)
    
    dx = 100 * abs(plus_di - minus_di) / (plus_di + minus_di)
    df['ADX'] = dx.rolling(window=adx_period).mean()
    
    # 3. Detect Sideways Market
    # Condition: ADX < 23 (Weak trend) AND RSI between 40 and 60 (Neutral momentum)
    df['Sideways'] = (df['ADX'] < 23) & (df['RSI'] > 40) & (df['RSI'] < 60)
    
    return df

# --- Configuration & Data Fetching ---
ticker = "SKYQ"  # Change to your desired ticker
data = yf.download(ticker, start="2025-01-01", end="2026-01-01")

# Flatten multi-index columns if returned by yfinance
if isinstance(data.columns, pd.MultiIndex):
    data.columns = data.columns.get_level_values(0)

# Calculate metrics
df = calculate_indicators(data)
df = df.dropna()

# --- Plotting ---
fig, (ax1, ax2, ax3) = plt.subplots(3, 1, figsize=(14, 10), sharex=True)

# Top Plot: Price and Sideways Shading
ax1.plot(df.index, df['Close'], label='Close Price', color='blue', lw=1.5)
# Shade the background where sideways trading is detected
ax1.fill_between(df.index, df['Close'].min(), df['Close'].max(), 
                 where=df['Sideways'], color='gray', alpha=0.3, label='Sideways Market')
ax1.set_title(f"{ticker} - Sideways Market Detection")
ax1.set_ylabel("Price ($)")
ax1.legend(loc='upper left')
ax1.grid(True, alpha=0.3)

# Middle Plot: ADX
ax2.plot(df.index, df['ADX'], label='ADX (Trend Strength)', color='purple', lw=1.5)
ax2.axhline(23, color='red', linestyle='--', alpha=0.7, label='Trend Threshold (23)')
ax2.set_ylabel("ADX Value")
ax2.legend(loc='upper left')
ax2.grid(True, alpha=0.3)

# Bottom Plot: RSI
ax3.plot(df.index, df['RSI'], label='RSI (Momentum)', color='orange', lw=1.5)
ax3.axhline(60, color='gray', linestyle='--', alpha=0.5)
ax3.axhline(40, color='gray', linestyle='--', alpha=0.5)
ax3.fill_between(df.index, 40, 60, color='orange', alpha=0.1, label='Neutral Range (40-60)')
ax3.set_ylabel("RSI Value")
ax3.set_xlabel("Date")
ax3.legend(loc='upper left')
ax3.grid(True, alpha=0.3)

plt.tight_layout()
plt.show()
