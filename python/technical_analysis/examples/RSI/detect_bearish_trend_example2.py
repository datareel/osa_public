#!/usr/bin/python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

import pandas as pd
import yfinance as yf

def calculate_rsi(data, window=14):
    """Calculates the Relative Strength Index (RSI) using Wilder's Smoothing."""
    # Calculate price changes
    delta = data['Close'].diff()
    
    # Separate gains and losses
    gain = delta.clip(lower=0)
    loss = -delta.clip(upper=0)
    
    # Calculate exponential moving averages for Wilder's technique
    avg_gain = gain.ewm(com=window - 1, adjust=False).mean()
    avg_loss = loss.ewm(com=window - 1, adjust=False).mean()
    
    # Compute Relative Strength (RS) and RSI
    rs = avg_gain / avg_loss
    rsi = 100 - (100 / (1 + rs))
    return rsi

def detect_bearish_trends(ticker_symbol, period="1y", interval="1d"):
    """Downloads data and flags bearish RSI indicators."""
    print(f"Fetching data for {ticker_symbol}...")
    
    # Download historical stock data from Yahoo Finance
    df = yf.download(ticker_symbol, period=period, interval=interval)
    
    if df.empty:
        print("No data retrieved.")
        return None
    
    # Flatten multi-index columns if they exist (common in newer yfinance versions)
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)

    # Calculate 14-period RSI
    df['RSI'] = calculate_rsi(df, window=14)
    
    # 1. Bearish Signal: RSI crosses below the 70 overbought line
    df['Bearish_Cross_70'] = (df['RSI'].shift(1) >= 70) & (df['RSI'] < 70)
    
    # 2. Bearish Signal: RSI crosses below the 50 centerline (momentum shifts negative)
    df['Bearish_Cross_50'] = (df['RSI'].shift(1) >= 50) & (df['RSI'] < 50)
    
    # 3. Basic Bearish Divergence: Price goes up, but RSI momentum drops
    df['Price_New_High'] = df['Close'] > df['Close'].shift(1)
    df['RSI_Lower_High'] = df['RSI'] < df['RSI'].shift(1)
    df['Bearish_Divergence'] = df['Price_New_High'] & df['RSI_Lower_High'] & (df['RSI'] > 50)
    
    return df

# --- Execute Script ---
if __name__ == "__main__":
    # Define stock and timeframe
    ticker = "WOLF" 
    processed_df = detect_bearish_trends(ticker, period="6mo", interval="1d")
    
    if processed_df is not None:
        # Filter and look at recent days where any bearish signal occurred
        bearish_days = processed_df[
            processed_df['Bearish_Cross_70'] | 
            processed_df['Bearish_Cross_50'] | 
            processed_df['Bearish_Divergence']
        ]
        
        print(f"\n--- Recent Bearish Signals for {ticker} ---")
        columns_to_show = ['Close', 'RSI', 'Bearish_Cross_70', 'Bearish_Cross_50', 'Bearish_Divergence']
        print(bearish_days[columns_to_show].tail(10))
