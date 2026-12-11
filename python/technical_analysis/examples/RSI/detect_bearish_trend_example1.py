#!/usr/bin/python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

import yfinance as yf
import pandas as pd
import numpy as np

def calculate_rsi(data, period=14):
    """Calculates the Relative Strength Index (RSI)."""
    delta = data['Close'].diff()
    gain = (delta.where(delta > 0, 0)).rolling(window=period).mean()
    loss = (-delta.where(delta < 0, 0)).rolling(window=period).mean()
    
    # Avoid division by zero
    rs = gain / np.where(loss == 0, 0.00001, loss)
    rsi = 100 - (100 / (1 + rs))
    return rsi

def detect_signals(ticker_symbol, period_days="60d", interval="1h"):
    """
    Downloads data via yfinance and checks for specific bearish RSI triggers.
    """
    # 1. Fetch Market Data
    df = yf.download(ticker_symbol, period=period_days, interval=interval)
    if df.empty:
        print(f"No data found for {ticker_symbol}")
        return
    
    # Flatten columns if multi-indexed by yfinance
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)

    # 2. Calculate Indicators
    df['RSI'] = calculate_rsi(df)
    df = df.dropna().copy()
    
    if len(df) < 5:
        print("Not enough data points after calculating RSI.")
        return

    # Extract current and previous values for crossing detection
    current_rsi = df['RSI'].iloc[-1]
    prev_rsi = df['RSI'].iloc[-2]
    
    print(f"\n--- Analysis for {ticker_symbol} (Last Close: {df['Close'].iloc[-1]:.2f} | Current RSI: {current_rsi:.2f}) ---")

    # SIGNAL 1: Bearish drop below 50
    if prev_rsi >= 50 and current_rsi < 50:
        print("[TRIGGER] 🛑 Bearish Momentum: RSI dropped below the 50 midline.")

    # SIGNAL 2: Exit overbought 70+
    if prev_rsi >= 70 and current_rsi < 70:
        print("[TRIGGER] ⚠️ Exit Overbought: RSI crossed back down below 70.")

    # SIGNAL 3: Bearish Divergence Detection
    # Look for localized peaks (local maxima) in the recent window
    # Price makes higher highs while RSI makes lower highs
    df['Price_Peak'] = (df['High'] > df['High'].shift(1)) & (df['High'] > df['High'].shift(-1))
    df['RSI_Peak'] = (df['RSI'] > df['RSI'].shift(1)) & (df['RSI'] > df['RSI'].shift(-1))
    
    # Filter rows where peaks align
    peaks = df[df['Price_Peak'] & df['RSI_Peak']]
    
    if len(peaks) >= 2:
        # Get the last two consecutive peaks
        last_peak = peaks.iloc[-1]
        prev_peak = peaks.iloc[-2]
        
        # Regular Bearish Divergence condition
        if last_peak['High'] > prev_peak['High'] and last_peak['RSI'] < prev_peak['RSI']:
            # Ensure the divergence happened relatively recently (e.g., within the last 5 bars)
            last_peak_idx = df.index.get_loc(last_peak.name)
            if len(df) - last_peak_idx <= 5:
                print("[TRIGGER] 📉 Bearish Divergence Detected: Price made a higher high, but RSI made a lower high.")
            else:
                print("[INFO] Historical Bearish Divergence observed a few periods ago.")
    
    # If no triggers fired
    if not ((prev_rsi >= 50 and current_rsi < 50) or (prev_rsi >= 70 and current_rsi < 70) or (len(peaks) >= 2 and peaks.iloc[-1]['High'] > peaks.iloc[-2]['High'] and peaks.iloc[-1]['RSI'] < peaks.iloc[-2]['RSI'])):
        print("[INFO] No active bearish signals or divergences detected on the current candle.")

# --- Example Execution ---
if __name__ == "__main__":
    # Test with a popular ticker symbol
    # detect_signals("WOLF", period_days="6mo", interval="1d")
    detect_signals("WOLF", period_days="1wk", interval="5m")
