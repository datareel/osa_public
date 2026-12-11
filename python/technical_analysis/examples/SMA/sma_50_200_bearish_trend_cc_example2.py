#!/usr/bin/python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

import argparse
import os
import matplotlib
import pandas as pd
import yfinance as yf

# Chart colors: price in neutral ink, SMAs in two distinct categorical hues
COLOR_CLOSE = "#52514e"
COLOR_SMA_FAST = "#2a78d6"
COLOR_SMA_SLOW = "#eb6834"
COLOR_BEARISH = "#e34948"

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

def write_csv(ticker_symbol, df, outdir):
    """Writes the price, SMA values and bearish flags to a CSV file."""
    columns = ['Close', 'SMA_Fast', 'SMA_Slow', 'SMA_Slow_Slope',
               'Death_Cross', 'Bearish_Trend', 'Strong_Bearish']
    out = df[columns].rename(columns={'SMA_Fast': 'SMA_50', 'SMA_Slow': 'SMA_200',
                                      'SMA_Slow_Slope': 'SMA_200_Slope_20d'})
    out.index.name = 'Date'
    csv_file = os.path.join(outdir, f"{ticker_symbol}_sma_50_200.csv")
    out.round(4).to_csv(csv_file)
    print(f"CSV written: {csv_file}")

def plot_chart(ticker_symbol, df, outdir, show):
    """Plots Close, SMA 50 and SMA 200, shading bearish periods and marking death crosses."""
    import matplotlib.pyplot as plt

    fig, ax = plt.subplots(figsize=(12, 6))
    ax.plot(df.index, df['Close'], color=COLOR_CLOSE, linewidth=1, alpha=0.8, label='Close')
    ax.plot(df.index, df['SMA_Fast'], color=COLOR_SMA_FAST, linewidth=2, label='SMA 50')
    ax.plot(df.index, df['SMA_Slow'], color=COLOR_SMA_SLOW, linewidth=2, label='SMA 200')

    # Shade the periods where SMA 50 is below SMA 200
    ax.fill_between(df.index, 0, 1, where=df['Bearish_Trend'], transform=ax.get_xaxis_transform(),
                    color=COLOR_BEARISH, alpha=0.08, linewidth=0, label='Bearish (SMA 50 < SMA 200)')

    # Mark each death cross on the SMA 50 line
    crosses = df[df['Death_Cross']]
    ax.scatter(crosses.index, crosses['SMA_Fast'], marker='v', s=90, color=COLOR_BEARISH,
               edgecolors='white', linewidths=1.5, zorder=5, label='Death cross')
    for date, row in crosses.iterrows():
        ax.annotate(date.strftime('%Y-%m-%d'), (date, row['SMA_Fast']), textcoords='offset points',
                    xytext=(0, -18), ha='center', fontsize=8, color='#0b0b0b',
                    bbox=dict(boxstyle='round,pad=0.2', fc='white', ec='none', alpha=0.9))

    ax.set_title(f"{ticker_symbol} - SMA 50 / SMA 200 bearish trend", loc='left')
    ax.set_ylabel('Price')
    ax.grid(True, color='#e5e4df', linewidth=0.6)
    for side in ('top', 'right'):
        ax.spines[side].set_visible(False)
    ax.legend(loc='upper left', frameon=False)
    fig.tight_layout()

    png_file = os.path.join(outdir, f"{ticker_symbol}_sma_50_200.png")
    fig.savefig(png_file, dpi=120)
    print(f"Chart written: {png_file}")
    if show:
        plt.show()
    plt.close(fig)

# --- Execution Example ---
if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Detect bearish trends using the 50 and 200 day SMAs.")
    parser.add_argument("tickers", nargs="*", default=["SPY"], help="Ticker symbols (default: SPY)")
    parser.add_argument("--period", default="2y", help="yfinance history period (default: 2y)")
    parser.add_argument("--outdir", default=".", help="Directory for the CSV and PNG files (default: .)")
    parser.add_argument("--no-show", action="store_true", help="Save the chart without opening a window")
    args = parser.parse_args()

    if args.no_show:
        matplotlib.use("Agg")
    os.makedirs(args.outdir, exist_ok=True)

    for ticker_symbol in args.tickers:
        print(f"Fetching data for {ticker_symbol}...")
        df = fetch_data(ticker_symbol, args.period)
        if df.empty:
            print(f"No data returned for {ticker_symbol}.")
            continue
        df = find_bearish_signals(calculate_smas(df))
        report(ticker_symbol, df)
        write_csv(ticker_symbol, df, args.outdir)
        plot_chart(ticker_symbol, df, args.outdir, show=not args.no_show)
