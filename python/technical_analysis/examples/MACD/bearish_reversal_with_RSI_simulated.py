#!/usr/bin/python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

import pandas as pd
import numpy as np

def calculate_bearish_reversal(df, rsi_period=14, macd_fast=12, macd_slow=26, macd_signal=9):
    """
    Identifies the end of a bullish trend and the start of a bearish reversal.
    Requires:
      1. MACD Line crosses BELOW the Signal Line (Bearish Crossover)
      2. RSI is or was recently overbought (>60 or >70) to confirm exhaustion
    """
    # 1. Calculate MACD
    df['EMA_fast'] = df['Close'].ewm(span=macd_fast, adjust=False).mean()
    df['EMA_slow'] = df['Close'].ewm(span=macd_slow, adjust=False).mean()
    df['MACD'] = df['EMA_fast'] - df['EMA_slow']
    df['Signal'] = df['MACD'].ewm(span=macd_signal, adjust=False).mean()
    
    # 2. Calculate RSI
    delta = df['Close'].diff()
    gain = delta.where(delta > 0, 0.0)
    loss = -delta.where(delta < 0, 0.0)
    
    avg_gain = gain.rolling(window=rsi_period).mean()
    avg_loss = loss.rolling(window=rsi_period).mean()
    
    # Avoid division by zero
    rs = avg_gain / np.where(avg_loss == 0, 0.00001, avg_loss)
    df['RSI'] = 100 - (100 / (1 + rs))
    
    # 3. Detect Bearish Crossover (MACD crosses below Signal)
    df['MACD_Cross_Down'] = (df['MACD'] < df['Signal']) & (df['MACD'].shift(1) >= df['Signal'].shift(1))
    
    # 4. RSI Confirmation Filters
    # Validates that the trend was strongly bullish before rolling over (RSI > 60 in the last 3 periods)
    df['RSI_Confirmed'] = df['RSI'].rolling(window=3).max() > 60.0
    
    # 5. Final Reversal Trigger Signal
    df['Bearish_Reversal_Trigger'] = df['MACD_Cross_Down'] & df['RSI_Confirmed']
    
    return df

# --- Example Usage with Simulated Bullish-to-Bearish Data ---
np.random.seed(42)
time_periods = 100

# Generate a synthetic arc pattern (Up then Down)
price_trend = np.sin(np.linspace(0, 3.14, time_periods)) * 50 + 100 
noise = np.random.normal(0, 1.5, time_periods)
simulated_prices = price_trend + noise

data = pd.DataFrame({'Close': simulated_prices})
processed_data = calculate_bearish_reversal(data)

# Filter out the rows where the Bearish Reversal starts
signals = processed_data[processed_data['Bearish_Reversal_Trigger'] == True]

print("--- Identified Bearish Reversal Entry Points ---")
print(signals[['Close', 'MACD', 'Signal', 'RSI']])
