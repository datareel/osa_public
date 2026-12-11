#!/usr/bin/python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

import pandas as pd
import yfinance as yf


def calculate_intraday_vwap(df):
    """Calculates VWAP resetting at the start of each trading day."""
    # Ensure the index is a datetime object
    df.index = pd.to_datetime(df.index)

    # 1. Calculate Typical Price: HLC3 is the industry standard
    df["Typical_Price"] = (df["High"] + df["Low"] + df["Close"]) / 3

    # 2. Calculate Price * Volume
    df["Price_x_Volume"] = df["Typical_Price"] * df["Volume"]

    # 3. Extract date to group by session
    df["Date"] = df.index.date

    # 4. Group by date and calculate running cumulative sums per day
    grouped = df.groupby("Date")
    df["Cum_PV"] = grouped["Price_x_Volume"].cumsum()
    df["Cum_Volume"] = grouped["Volume"].cumsum()

    # 5. Divide Cumulative PV by Cumulative Volume to get VWAP
    df["VWAP"] = df["Cum_PV"] / df["Cum_Volume"]

    # Clean up temporary columns
    df.drop(
        columns=["Typical_Price", "Price_x_Volume", "Date", "Cum_PV", "Cum_Volume"],
        inplace=True,
    )
    return df


def detect_bearish_trend(df):
    """Detects bearish context and active breakdown entry triggers."""
    # Context: Is the price currently trading below the VWAP?
    df["Bearish_Context"] = df["Close"] < df["VWAP"]

    # Trigger: Did the price just cross below the VWAP on this candle?
    # Previous close was above VWAP, current close is below VWAP
    df["Bearish_Cross_Trigger"] = (df["Close"].shift(1) >= df["VWAP"].shift(1)) & (
        df["Close"] < df["VWAP"]
    )

    return df


if __name__ == "__main__":
    # Define parameters (Note: yfinance only allows intraday data for the last 60 days)
    ticker_symbol = "WOLF"
    time_interval = "15m"  # Popular intraday interval for VWAP strategies
    lookback_period = "5d"

    print(f"Fetching data for {ticker_symbol}...")
    # Fetch historical data
    data = yf.download(
        tickers=ticker_symbol, period=lookback_period, interval=time_interval
    )

    if not data.empty:
        # Flatten columns if multi-indexed by yfinance
        if isinstance(data.columns, pd.MultiIndex):
            data.columns = data.columns.get_level_values(0)

        # Execute processing pipeline
        data = calculate_intraday_vwap(data)
        data = detect_bearish_trend(data)

        # Isolate rows where a breakdown trigger just occurred
        bearish_triggers = data[data["Bearish_Cross_Trigger"] == True]

        print("\n--- Recent Bearish Trend Indicators ---")
        print(
            data[["Close", "VWAP", "Bearish_Context", "Bearish_Cross_Trigger"]].tail(
                10
            )
        )

        print(f"\n--- Total Bearish Crosses Found: {len(bearish_triggers)} ---")
        if not bearish_triggers.empty:
            print(bearish_triggers[["Close", "VWAP"]].tail(5))
    else:
        print("No market data returned. Check ticker symbol or market hours.")
