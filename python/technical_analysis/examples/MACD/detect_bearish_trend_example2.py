#!/usr/bin/python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

import yfinance as yf
import pandas as pd
import numpy as np

def calculate_macd(df):
    """Calculates the MACD line, Signal line, and Histogram."""
    # Standard MACD settings: 12-day EMA, 26-day EMA, 9-day Signal EMA
    ema12 = df['Close'].ewm(span=12, adjust=False).mean()
    ema26 = df['Close'].ewm(span=26, adjust=False).mean()
    
    df['MACD'] = ema12 - ema26
    df['Signal'] = df['MACD'].ewm(span=9, adjust=False).mean()
    df['Hist'] = df['MACD'] - df['Signal']
    return df

def detect_bearish_signals(df):
    """Detects specified bearish conditions on the historical dataframe."""
    
    # 1. Bearish Crossover: MACD crosses BELOW the Signal line
    df['Bearish_Crossover'] = (df['MACD'] < df['Signal']) & (df['MACD'].shift(1) >= df['Signal'].shift(1))
    
    # 2. Bearish Zero-Line Cross: MACD crosses BELOW 0
    df['Zero_Line_Cross_Bearish'] = (df['MACD'] < 0) & (df['MACD'].shift(1) >= 0)
    
    # 3. Falling Histogram Bars: Current histogram bar is lower than the previous one
    df['Falling_Histogram'] = df['Hist'] < df['Hist'].shift(1)
    
    # 4. Bearish Divergence: Price makes a Higher High, but MACD makes a Lower High
    df['Bearish_Divergence'] = False
    
    # Simple rolling window lookback to identify local peaks for divergence
    window = 10 
    for i in range(window, len(df)):
        # Check if the previous point was a local peak in price and MACD
        price_slice = df['Close'].iloc[i-window:i]
        macd_slice = df['MACD'].iloc[i-window:i]
        
        # Current index i represents a potential new high compared to an older peak
        # Find the max peak in the historical window
        old_max_idx = price_slice.idxmax()
        
        if not pd.isna(old_max_idx) and old_max_idx != df.index[i-1]:
            # If price made a higher high today compared to the peak in our window
            # But the MACD today is lower than the MACD at that price peak...
            if (df['Close'].iloc[i] > df['Close'].loc[old_max_idx]) and \
               (df['MACD'].iloc[i] < df['MACD'].loc[old_max_idx]) and \
               df['MACD'].iloc[i] > 0: # Usually most reliable when MACD is above zero
                df.iloc[i, df.columns.get_loc('Bearish_Divergence')] = True
                
    return df

# --- Execution ---
if __name__ == "__main__":
    ticker = "WOLF"
    print(f"Fetching data for {ticker}...")
    
    # Download at least 6 months of data to ensure EMA indicators settle accurately
    data = yf.download(ticker, period="6mo", interval="1d")
    #data = yf.download(ticker, period="1wk", interval="5m")
    
    # Clean multi-level columns if returned by yfinance
    if isinstance(data.columns, pd.MultiIndex):
        data.columns = data.columns.get_level_values(0)

    # Calculate indicators
    data = calculate_macd(data)
    data = detect_bearish_signals(data)
    
    # Extract the most recent data row to see current signals
    latest_row = data.tail(1)
    date_str = latest_row.index[0].strftime('%Y-%m-%d')
    
    print(f"\n--- Bearish MACD Scan Results for {ticker} on {date_str} ---")
    print(f"• Bearish Crossover (MACD < Signal): {latest_row['Bearish_Crossover'].values[0]}")
    print(f"• Zero-Line Cross Bearish (MACD < 0): {latest_row['Zero_Line_Cross_Bearish'].values[0]}")
    print(f"• Falling Histogram Bar (Momentum Loss): {latest_row['Falling_Histogram'].values[0]}")
    print(f"• Bearish Divergence (Price Up / MACD Down): {latest_row['Bearish_Divergence'].values[0]}")
    
    # Optional: Display dates where a specific event triggered recently
    recent_crosses = data[data['Bearish_Crossover'] == True].tail(3)
    if not recent_crosses.empty:
        print("\nLast 3 Bearish Crossover Dates:")
        for idx in recent_crosses.index:
            print(f"  - {idx.strftime('%Y-%m-%d')}")
