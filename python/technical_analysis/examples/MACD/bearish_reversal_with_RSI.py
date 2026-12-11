#!/usr/bin/python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

import pandas as pd
import yfinance as yf

def calculate_indicators(df):
    """Calculates MACD and RSI for a given DataFrame."""
    # 1. Calculate MACD (Standard 12, 26, 9 settings)
    ema_fast = df['Close'].ewm(span=12, adjust=False).mean()
    ema_slow = df['Close'].ewm(span=26, adjust=False).mean()
    df['MACD'] = ema_fast - ema_slow
    df['Signal_Line'] = df['MACD'].ewm(span=9, adjust=False).mean()
    
    # 2. Calculate RSI (Standard 14 periods)
    delta = df['Close'].diff()
    gain = delta.where(delta > 0, 0.0)
    loss = -delta.where(delta < 0, 0.0)
    
    # Use exponential moving averages for smoothed RSI matching standard charting platforms
    avg_gain = gain.ewm(com=13, adjust=False).mean()
    avg_loss = loss.ewm(com=13, adjust=False).mean()
    
    rs = avg_gain / avg_loss
    df['RSI'] = 100 - (100 / (1 + rs))
    
    return df

def find_bearish_reversals(df, rsi_threshold=70):
    """
    Identifies the exact start of a bearish reversal.
    Conditions:
    - Current MACD line crosses BELOW the Signal Line.
    - RSI was overbought (>= threshold) within the last 3 periods.
    """
    df['Bearish_Reversal'] = False
    
    for i in range(1, len(df)):
        # Check for MACD Bearish Crossover
        macd_cross_below = (df['MACD'].iloc[i-1] >= df['Signal_Line'].iloc[i-1]) and \
                           (df['MACD'].iloc[i] < df['Signal_Line'].iloc[i])
        
        # Check if RSI was overbought recently (looking back up to 3 days to catch peak exhaustion)
        rsi_overbought = any(df['RSI'].iloc[i-lookback] >= rsi_threshold for lookback in range(4) if i - lookback >= 0)
        
        if macd_cross_below and rsi_overbought:
            df.at[df.index[i], 'Bearish_Reversal'] = True
            
    return df

# --- Execution Example ---
if __name__ == "__main__":
    # Ticker and timeframe selection
    ticker_symbol = "WOLF" 
    
    # Fetch historical data from yfinance
    print(f"Fetching data for {ticker_symbol}...")
    raw_data = yf.download(ticker_symbol, start="2025-01-01", end="2026-10-01")
    
    # Clean multi-level index columns if returned by yfinance
    if isinstance(raw_data.columns, pd.MultiIndex):
        raw_data.columns = raw_data.columns.get_level_values(0)
        
    # Run strategy calculations
    df_indicators = calculate_indicators(raw_data)
    df_signals = find_bearish_reversals(df_indicators, rsi_threshold=70)
    
    # Filter and display the identified entry dates
    reversal_signals = df_signals[df_signals['Bearish_Reversal'] == True]
    
    print("\n--- Bearish Reversal Triggered Dates ---")
    if not reversal_signals.empty:
        for date, row in reversal_signals.iterrows():
            print(f"Date: {date.strftime('%Y-%m-%d')} | Close: {row['Close']:.2f} | MACD: {row['MACD']:.2f} | RSI: {row['RSI']:.2f}")
    else:
        print("No bearish reversal entry points found in the specified timeframe.")
