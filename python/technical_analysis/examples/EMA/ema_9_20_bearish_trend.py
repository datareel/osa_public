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

# Chart colors: price in neutral ink, EMAs in two distinct categorical hues
COLOR_CLOSE = "#52514e"
COLOR_EMA_FAST = "#2a78d6"
COLOR_EMA_SLOW = "#eb6834"
COLOR_BEARISH = "#e34948"

def calculate_emas(df, fast=9, slow=20):
    """Calculates the fast (9) and slow (20) exponential moving averages."""
    df['EMA_Fast'] = df['Close'].ewm(span=fast, adjust=False).mean()
    df['EMA_Slow'] = df['Close'].ewm(span=slow, adjust=False).mean()

    # Slope of the slow EMA over the last 5 sessions (negative = falling short-term trend)
    df['EMA_Slow_Slope'] = df['EMA_Slow'].diff(5)

    # EMAs need a warm-up period before they are reliable
    df.loc[df.index[:slow - 1], ['EMA_Fast', 'EMA_Slow', 'EMA_Slow_Slope']] = float('nan')
    return df

def find_bearish_signals(df):
    """
    Flags bearish EMA conditions.
    - Bearish_Cross:  EMA 9 crosses BELOW EMA 20 on this bar.
    - Bearish_Trend:  EMA 9 is below EMA 20 (short-term downtrend in place).
    - Strong_Bearish: Close < EMA 9 < EMA 20 and EMA 20 is falling.
    """
    fast_below = df['EMA_Fast'] < df['EMA_Slow']
    prev_fast_above = (df['EMA_Fast'].shift(1) >= df['EMA_Slow'].shift(1))

    df['Bearish_Cross'] = fast_below & prev_fast_above
    df['Bearish_Trend'] = fast_below
    df['Strong_Bearish'] = (df['Close'] < df['EMA_Fast']) & fast_below & (df['EMA_Slow_Slope'] < 0)
    return df

def fetch_data(ticker_symbol, period):
    """Downloads daily price data from yfinance."""
    raw_data = yf.download(ticker_symbol, period=period, interval="1d", auto_adjust=True, progress=False)

    # Clean multi-level index columns if returned by yfinance
    if isinstance(raw_data.columns, pd.MultiIndex):
        raw_data.columns = raw_data.columns.get_level_values(0)
    return raw_data.dropna(subset=['Close'])

def report(ticker_symbol, df):
    """Prints the current trend state and any bearish crosses found."""
    print(f"\n===== {ticker_symbol} =====")
    df = df.dropna(subset=['EMA_Slow'])
    if df.empty:
        print("Not enough data to calculate the 20-day EMA.")
        return

    last = df.iloc[-1]
    print(f"Date: {df.index[-1].strftime('%Y-%m-%d')} | Close: {last['Close']:.2f} | "
          f"EMA9: {last['EMA_Fast']:.2f} | EMA20: {last['EMA_Slow']:.2f}")

    if last['Strong_Bearish']:
        print("Trend: STRONG BEARISH (Close < EMA9 < EMA20, EMA20 falling)")
    elif last['Bearish_Trend']:
        print("Trend: BEARISH (EMA9 below EMA20)")
    else:
        print("Trend: NOT BEARISH (EMA9 above EMA20)")

    crosses = df[df['Bearish_Cross']]
    print("--- Bearish Cross Dates (EMA9 crossed below EMA20) ---")
    if not crosses.empty:
        for date, row in crosses.iterrows():
            print(f"Date: {date.strftime('%Y-%m-%d')} | Close: {row['Close']:.2f} | "
                  f"EMA9: {row['EMA_Fast']:.2f} | EMA20: {row['EMA_Slow']:.2f}")
    else:
        print("No bearish crosses found in the specified timeframe.")

def write_csv(ticker_symbol, df, outdir):
    """Writes the price, EMA values and bearish flags to a CSV file."""
    columns = ['Close', 'EMA_Fast', 'EMA_Slow', 'EMA_Slow_Slope',
               'Bearish_Cross', 'Bearish_Trend', 'Strong_Bearish']
    out = df[columns].rename(columns={'EMA_Fast': 'EMA_9', 'EMA_Slow': 'EMA_20',
                                      'EMA_Slow_Slope': 'EMA_20_Slope_5d'})
    out.index.name = 'Date'
    csv_file = os.path.join(outdir, f"{ticker_symbol}_ema_9_20.csv")
    out.round(4).to_csv(csv_file)
    print(f"CSV written: {csv_file}")

def plot_chart(ticker_symbol, df, outdir, show):
    """Plots Close, EMA 9 and EMA 20, shading bearish periods and marking bearish crosses."""
    import matplotlib.pyplot as plt

    fig, ax = plt.subplots(figsize=(12, 6))
    ax.plot(df.index, df['Close'], color=COLOR_CLOSE, linewidth=1, alpha=0.8, label='Close')
    ax.plot(df.index, df['EMA_Fast'], color=COLOR_EMA_FAST, linewidth=2, label='EMA 9')
    ax.plot(df.index, df['EMA_Slow'], color=COLOR_EMA_SLOW, linewidth=2, label='EMA 20')

    # Shade the periods where EMA 9 is below EMA 20
    ax.fill_between(df.index, 0, 1, where=df['Bearish_Trend'], transform=ax.get_xaxis_transform(),
                    color=COLOR_BEARISH, alpha=0.08, linewidth=0, label='Bearish (EMA 9 < EMA 20)')

    # Mark each bearish cross on the EMA 9 line
    crosses = df[df['Bearish_Cross']]
    ax.scatter(crosses.index, crosses['EMA_Fast'], marker='v', s=90, color=COLOR_BEARISH,
               edgecolors='white', linewidths=1.5, zorder=5, label='Bearish cross')

    ax.set_title(f"{ticker_symbol} - EMA 9 / EMA 20 bearish trend", loc='left')
    ax.set_ylabel('Price')
    ax.grid(True, color='#e5e4df', linewidth=0.6)
    for side in ('top', 'right'):
        ax.spines[side].set_visible(False)
    ax.legend(loc='upper left', frameon=False)
    fig.tight_layout()

    png_file = os.path.join(outdir, f"{ticker_symbol}_ema_9_20.png")
    fig.savefig(png_file, dpi=120)
    print(f"Chart written: {png_file}")
    if show:
        plt.show()
    plt.close(fig)

# --- Execution Example ---
if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Detect bearish trends using the 9 and 20 day EMAs.")
    parser.add_argument("tickers", nargs="*", default=["SPY"], help="Ticker symbols (default: SPY)")
    parser.add_argument("--period", default="6mo", help="yfinance history period (default: 6mo)")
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
        df = find_bearish_signals(calculate_emas(df))
        report(ticker_symbol, df)
        write_csv(ticker_symbol, df, args.outdir)
        plot_chart(ticker_symbol, df, args.outdir, show=not args.no_show)
