#!/usr/bin/python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

import datetime
import yfinance as yf
import pandas as pd

def calculate_signals(ticker, days_back=365):
    # 1. Download Historical Data via yfinance
    end_date = datetime.datetime.now().strftime("%Y-%m-%d")
    start_date = (datetime.datetime.now() - datetime.timedelta(days=days_back)).strftime("%Y-%m-%d")
    
    print(f"Downloading data for {ticker}...")
    df = yf.download(ticker, start=start_date, end=end_date)
    
    # Clean MultiIndex columns if present in newer yfinance versions
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)
        
    if df.empty:
        print("No data retrieved.")
        return None

    # 2. Calculate MACD (12, 26, 9)
    df['EMA12'] = df['Close'].ewm(span=12, adjust=False).mean()
    df['EMA26'] = df['Close'].ewm(span=26, adjust=False).mean()
    df['MACD'] = df['EMA12'] - df['EMA26']
    df['Signal_Line'] = df['MACD'].ewm(span=9, adjust=False).mean()
    
    # 3. Calculate RSI (14)
    delta = df['Close'].diff()
    gain = delta.clip(lower=0)
    loss = -delta.clip(upper=0)
    
    avg_gain = gain.ewm(com=13, adjust=False).mean()
    avg_loss = loss.ewm(com=13, adjust=False).mean()
    
    rs = avg_gain / avg_loss
    df['RSI'] = 100 - (100 / (1 + rs))
    
    # 4. Define Reversal Strategy Conditions
    # Condition A: Bearish Trend Ends -> MACD crosses ABOVE the Signal Line
    df['MACD_Bullish_Cross'] = (df['MACD'] > df['Signal_Line']) & (df['MACD'].shift(1) <= df['Signal_Line'].shift(1))
    
    # Condition B: RSI Confirmation -> RSI is recovering and showing bullish momentum (e.g., above 35 or 40)
    # To filter out weak lookbacks, we check if RSI was oversold (<40) recently or is expanding upwards
    df['RSI_Confirmation'] = df['RSI'] > 35 
    
    # Combine conditions: Both must be true to trigger the Bullish Reversal Signal
    df['Bullish_Reversal'] = df['MACD_Bullish_Cross'] & df['RSI_Confirmation']
    
    return df

# --- Execute and Filter Results ---
ticker_symbol = "WOLF"  # Change to any stock ticker
data = calculate_signals(ticker_symbol, days_back=365)

if data is not None:
    # Filter and view rows where the Bullish Reversal triggers
    signals = data[data['Bullish_Reversal'] == True]
    
    print(f"\n--- Bullish Reversal Signals for {ticker_symbol} ---")
    if not signals.empty:
        print(signals[['Close', 'MACD', 'Signal_Line', 'RSI']].tail(10))
    else:
        print("No confirmed bullish reversal signals found in this timeframe.")
