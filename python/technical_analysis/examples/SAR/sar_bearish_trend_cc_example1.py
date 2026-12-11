#!/usr/bin/python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

import argparse
import os
import matplotlib
import numpy as np
import pandas as pd
import yfinance as yf

# Chart colors: price in neutral ink, SAR dots in two distinct categorical hues
COLOR_CLOSE = "#52514e"
COLOR_SAR_UP = "#2a78d6"
COLOR_SAR_DOWN = "#eb6834"
COLOR_BEARISH = "#e34948"

def calculate_psar(df, init_af=0.02, af_step=0.02, max_af=0.2):
    """
    Calculates the Parabolic SAR (Wilder) for a given DataFrame.
    Adds columns: PSAR, EP (extreme point), AF (acceleration factor), Trend (1 = up, -1 = down).
    """
    high = df['High'].to_numpy()
    low = df['Low'].to_numpy()
    close = df['Close'].to_numpy()
    n = len(df)

    psar = np.full(n, np.nan)
    ep_list = np.full(n, np.nan)
    af_list = np.full(n, np.nan)
    trend_list = np.zeros(n, dtype=int)

    # Seed the first bar from the direction of the first close-to-close move
    trend = 1 if n > 1 and close[1] >= close[0] else -1
    sar = low[0] if trend == 1 else high[0]
    ep = high[0] if trend == 1 else low[0]
    af = init_af
    psar[0], ep_list[0], af_list[0], trend_list[0] = sar, ep, af, trend

    for i in range(1, n):
        sar = sar + af * (ep - sar)

        if trend == 1:
            # SAR can never be above the prior two lows in an uptrend
            sar = min(sar, low[i-1], low[i-2] if i >= 2 else low[i-1])
            if low[i] < sar:
                trend, sar, ep, af = -1, ep, low[i], init_af
            elif high[i] > ep:
                ep, af = high[i], min(af + af_step, max_af)
        else:
            # SAR can never be below the prior two highs in a downtrend
            sar = max(sar, high[i-1], high[i-2] if i >= 2 else high[i-1])
            if high[i] > sar:
                trend, sar, ep, af = 1, ep, high[i], init_af
            elif low[i] < ep:
                ep, af = low[i], min(af + af_step, max_af)

        psar[i], ep_list[i], af_list[i], trend_list[i] = sar, ep, af, trend

    df['PSAR'] = psar
    df['EP'] = ep_list
    df['AF'] = af_list
    df['Trend'] = trend_list
    return df

def find_bearish_signals(df):
    """
    Flags bearish SAR conditions.
    - Bearish_Reversal: SAR flips from below price to above price on this bar (short signal).
    - Bearish_Trend:    SAR is above price (downtrend in place).
    - Downtrend_Days:   number of consecutive bars in the current downtrend.
    """
    bearish = df['Trend'] == -1
    df['Bearish_Reversal'] = bearish & (df['Trend'].shift(1) == 1)
    df['Bearish_Trend'] = bearish

    # Count bars since the downtrend started (0 while in an uptrend)
    run_id = (bearish != bearish.shift()).cumsum()
    df['Downtrend_Days'] = bearish.groupby(run_id).cumsum().astype(int)
    return df

def fetch_data(ticker_symbol, period):
    """Downloads daily price data from yfinance."""
    raw_data = yf.download(ticker_symbol, period=period, interval="1d", auto_adjust=True, progress=False)

    # Clean multi-level index columns if returned by yfinance
    if isinstance(raw_data.columns, pd.MultiIndex):
        raw_data.columns = raw_data.columns.get_level_values(0)
    return raw_data.dropna(subset=['High', 'Low', 'Close'])

def report(ticker_symbol, df):
    """Prints the current trend state and any bearish reversals found."""
    print(f"\n===== {ticker_symbol} =====")
    last = df.iloc[-1]
    print(f"Date: {df.index[-1].strftime('%Y-%m-%d')} | Close: {last['Close']:.2f} | "
          f"PSAR: {last['PSAR']:.2f} | AF: {last['AF']:.2f}")

    if last['Bearish_Trend']:
        print(f"Trend: BEARISH (SAR above price for {last['Downtrend_Days']} day(s))")
    else:
        print("Trend: NOT BEARISH (SAR below price)")

    reversals = df[df['Bearish_Reversal']]
    print("--- Bearish Reversal Dates (SAR flipped above price) ---")
    if not reversals.empty:
        for date, row in reversals.iterrows():
            print(f"Date: {date.strftime('%Y-%m-%d')} | Close: {row['Close']:.2f} | PSAR: {row['PSAR']:.2f}")
    else:
        print("No bearish reversals found in the specified timeframe.")

def write_csv(ticker_symbol, df, outdir):
    """Writes the price, SAR values and bearish flags to a CSV file."""
    columns = ['High', 'Low', 'Close', 'PSAR', 'EP', 'AF', 'Trend',
               'Bearish_Reversal', 'Bearish_Trend', 'Downtrend_Days']
    out = df[columns].copy()
    out.index.name = 'Date'
    csv_file = os.path.join(outdir, f"{ticker_symbol}_sar.csv")
    out.round(4).to_csv(csv_file)
    print(f"CSV written: {csv_file}")

def plot_chart(ticker_symbol, df, outdir, show):
    """Plots Close with SAR dots, shading bearish periods and marking bearish reversals."""
    import matplotlib.pyplot as plt

    fig, ax = plt.subplots(figsize=(12, 6))
    ax.plot(df.index, df['Close'], color=COLOR_CLOSE, linewidth=1.5, label='Close')

    up = df[df['Trend'] == 1]
    down = df[df['Trend'] == -1]
    ax.scatter(up.index, up['PSAR'], s=10, color=COLOR_SAR_UP, label='SAR (uptrend)')
    ax.scatter(down.index, down['PSAR'], s=10, color=COLOR_SAR_DOWN, label='SAR (downtrend)')

    # Shade the periods where SAR is above price
    ax.fill_between(df.index, 0, 1, where=df['Bearish_Trend'], transform=ax.get_xaxis_transform(),
                    color=COLOR_BEARISH, alpha=0.08, linewidth=0, label='Bearish (SAR above price)')

    # Mark each bearish reversal on the close
    reversals = df[df['Bearish_Reversal']]
    ax.scatter(reversals.index, reversals['Close'], marker='v', s=90, color=COLOR_BEARISH,
               edgecolors='white', linewidths=1.5, zorder=5, label='Bearish reversal')

    ax.set_title(f"{ticker_symbol} - Parabolic SAR bearish trend", loc='left')
    ax.set_ylabel('Price')
    ax.grid(True, color='#e5e4df', linewidth=0.6)
    for side in ('top', 'right'):
        ax.spines[side].set_visible(False)
    ax.legend(loc='upper left', frameon=False)
    fig.tight_layout()

    png_file = os.path.join(outdir, f"{ticker_symbol}_sar.png")
    fig.savefig(png_file, dpi=120)
    print(f"Chart written: {png_file}")
    if show:
        plt.show()
    plt.close(fig)

# --- Execution Example ---
if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Detect bearish trends using the Parabolic SAR.")
    parser.add_argument("tickers", nargs="*", default=["WOLF"], help="Ticker symbols (default: WOLF)")
    parser.add_argument("--period", default="1y", help="yfinance history period (default: 1y)")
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
        df = find_bearish_signals(calculate_psar(df))
        report(ticker_symbol, df)
        write_csv(ticker_symbol, df, args.outdir)
        plot_chart(ticker_symbol, df, args.outdir, show=not args.no_show)
