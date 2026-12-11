#!/usr/bin/python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

import argparse
import pandas as pd
import yfinance as yf

def calculate_smas(df, fast=50, slow=200):
    """Calculates the fast (50) and slow (200) simple moving averages."""
    df['SMA_Fast'] = df['Close'].rolling(window=fast).mean()
    df['SMA_Slow'] = df['Close'].rolling(window=slow).mean()

    # Slope of the slow SMA over the last 20 sessions (negative = falling long-term trend)
    df['SMA_Slow_Slope'] = df['SMA_Slow'].diff(20)
    return df

def find_bearish_signals(df):
    """
    Flags bearish SMA conditions.
    - Death_Cross:   SMA 50 crosses BELOW SMA 200 on this bar.
    - Bearish_Trend: SMA 50 is below SMA 200 (long-term downtrend in place).
    - Strong_Bearish: Close < SMA 50 < SMA 200 and SMA 200 is falling.
    """
    fast_below = df['SMA_Fast'] < df['SMA_Slow']
    prev_fast_above = (df['SMA_Fast'].shift(1) >= df['SMA_Slow'].shift(1))

    df['Death_Cross'] = fast_below & prev_fast_above
    df['Bearish_Trend'] = fast_below
    df['Strong_Bearish'] = (df['Close'] < df['SMA_Fast']) & fast_below & (df['SMA_Slow_Slope'] < 0)
    return df

def fetch_data(ticker_symbol, period):
    """Downloads daily price data from yfinance."""
    raw_data = yf.download(ticker_symbol, period=period, interval="1d", auto_adjust=True, progress=False)

    # Clean multi-level index columns if returned by yfinance
    if isinstance(raw_data.columns, pd.MultiIndex):
        raw_data.columns = raw_data.columns.get_level_values(0)
    return raw_data.dropna(subset=['Close'])

def report(ticker_symbol, df):
    """Prints the current trend state and any death crosses found."""
    print(f"\n===== {ticker_symbol} =====")
    df = df.dropna(subset=['SMA_Slow'])
    if df.empty:
        print("Not enough data to calculate the 200-day SMA.")
        return

    last = df.iloc[-1]
    print(f"Date: {df.index[-1].strftime('%Y-%m-%d')} | Close: {last['Close']:.2f} | "
          f"SMA50: {last['SMA_Fast']:.2f} | SMA200: {last['SMA_Slow']:.2f}")

    if last['Strong_Bearish']:
        print("Trend: STRONG BEARISH (Close < SMA50 < SMA200, SMA200 falling)")
    elif last['Bearish_Trend']:
        print("Trend: BEARISH (SMA50 below SMA200)")
    else:
        print("Trend: NOT BEARISH (SMA50 above SMA200)")

    crosses = df[df['Death_Cross']]
    print("--- Death Cross Dates (SMA50 crossed below SMA200) ---")
    if not crosses.empty:
        for date, row in crosses.iterrows():
            print(f"Date: {date.strftime('%Y-%m-%d')} | Close: {row['Close']:.2f} | "
                  f"SMA50: {row['SMA_Fast']:.2f} | SMA200: {row['SMA_Slow']:.2f}")
    else:
        print("No death crosses found in the specified timeframe.")

# --- Execution Example ---
if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Detect bearish trends using the 50 and 200 day SMAs.")
    parser.add_argument("tickers", nargs="*", default=["WOLF"], help="Ticker symbols (default: WOLF)")
    parser.add_argument("--period", default="2y", help="yfinance history period (default: 2y)")
    args = parser.parse_args()

    for ticker_symbol in args.tickers:
        print(f"Fetching data for {ticker_symbol}...")
        df = fetch_data(ticker_symbol, args.period)
        if df.empty:
            print(f"No data returned for {ticker_symbol}.")
            continue
        df = find_bearish_signals(calculate_smas(df))
        report(ticker_symbol, df)
