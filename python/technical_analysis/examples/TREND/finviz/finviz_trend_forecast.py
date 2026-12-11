#!/usr/bin/python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

# finvizfinance version of trend_forecast.py.
#
# finvizfinance only returns a current snapshot of each ticker (price, RSI, ATR, SMA distances,
# analyst target, 52 week range); it has no price history. SAR, MACD, ADX, VWAP and the EMAs
# need bar by bar history, so this script gets that from:
#   1. the Finviz Elite CSV export, when a Finviz Elite API token is given (--finviz-token or
#      the FINVIZ_AUTH environment variable), otherwise
#   2. yfinance.
# The finvizfinance snapshot is then added on top: analyst target and 52 week high/low become
# extra price levels, and finviz's own RSI / ATR / SMA readings are shown next to the computed ones.
#
# pip3 install finvizfinance yfinance pandas numpy matplotlib requests
#
# NOTICE: Output is a rules based estimate from past price data only. It is not financial advice.

import argparse
import datetime
import io
import os
import re
import matplotlib
import numpy as np
import pandas as pd
import requests

from multi_indicator_trend import (INTRADAY_INTERVALS, TIMESTAMP_FORMAT, calculate_indicators,
                                   classify_trend, fetch_data, report, write_csv)
from trend_forecast import (add_trend_age, add_bar_actions, forecast, print_forecast, plot_forecast)

COLOR_ANALYST = "#6250d6"   # analyst target (violet)
COLOR_52W = "#52514e"       # 52 week high / low (dark gray)

# yfinance style interval -> Finviz Elite export period code
FINVIZ_PERIODS = {'1d': 'd', '1wk': 'w', '1mo': 'm', '1m': 'i1', '3m': 'i3', '5m': 'i5',
                  '15m': 'i15', '30m': 'i30', '1h': 'h', '60m': 'h'}
FINVIZ_EXPORT_URL = "https://elite.finviz.com/quote_export.ashx?t={ticker}&p={period}&auth={token}"

def period_start(end, period):
    """Start timestamp for a yfinance style period such as 5y, 6mo, 60d or 7d (None = everything)."""
    match = re.fullmatch(r'(\d+)(d|wk|mo|y)', period or '')
    if not match:
        return None
    n, unit = int(match.group(1)), match.group(2)
    offset = {'d': pd.DateOffset(days=n), 'wk': pd.DateOffset(weeks=n),
              'mo': pd.DateOffset(months=n), 'y': pd.DateOffset(years=n)}[unit]
    return end - offset

def fetch_finviz_elite(ticker_symbol, period, interval, token):
    """Downloads price history from the Finviz Elite CSV export (needs an Elite subscription token)."""
    if interval not in FINVIZ_PERIODS:
        raise ValueError(f"Finviz export does not support the {interval} interval")
    url = FINVIZ_EXPORT_URL.format(ticker=ticker_symbol, period=FINVIZ_PERIODS[interval], token=token)
    response = requests.get(url, headers={'User-Agent': 'Mozilla/5.0'}, timeout=30)
    response.raise_for_status()
    if not response.text.lstrip().lower().startswith('date'):
        raise ValueError("Finviz export did not return CSV data - check the Elite token")

    df = pd.read_csv(io.StringIO(response.text))
    df.columns = [c.strip().title() for c in df.columns]
    df.index = pd.to_datetime(df.pop('Date'))
    df = df[['Open', 'High', 'Low', 'Close', 'Volume']].astype(float).sort_index()
    start = period_start(df.index[-1], period)
    return df[df.index >= start] if start is not None else df

def fetch_finviz_snapshot(ticker_symbol):
    """Current finvizfinance snapshot values (None for anything finviz does not report)."""
    from finvizfinance.quote import finvizfinance
    info = finvizfinance(ticker_symbol).ticker_fundament(raw=False)

    def value(key):
        v = info.get(key)
        return float(v) if isinstance(v, (int, float)) else None

    return {
        'Finviz_Company': info.get('Company'),
        'Finviz_Sector': info.get('Sector'),
        'Finviz_Price': value('Price'),
        'Finviz_Target_Price': value('Target Price'),
        'Finviz_Recom': value('Recom'),            # analyst recommendation: 1 = strong buy ... 5 = sell
        'Finviz_RSI_14': value('RSI (14)'),
        'Finviz_ATR_14': value('ATR (14)'),
        'Finviz_SMA50_Pct': value('SMA50'),        # distance of price from SMA 50, as a fraction
        'Finviz_SMA200_Pct': value('SMA200'),
        'Finviz_52W_Low': value('52W Range From'),
        'Finviz_52W_High': value('52W Range To'),
        'Finviz_Rel_Volume': value('Rel Volume'),
    }

def fetch_finviz_signals(ticker_symbol):
    """finviz chart pattern / screener signals for the ticker (one request per signal, so slow)."""
    from finvizfinance.quote import finvizfinance
    return ', '.join(finvizfinance(ticker_symbol).ticker_signal())

def print_snapshot(snapshot, df, intraday):
    """Shows the finviz snapshot next to the values computed from the price history."""
    last = df.iloc[-1]
    print(f"--- finvizfinance snapshot: {snapshot.get('Finviz_Company') or ''} "
          f"({snapshot.get('Finviz_Sector') or 'n/a'}) ---")

    def fmt(v, pct=False):
        return 'n/a' if v is None else f"{v:+.2%}" if pct else f"{v:.2f}"

    rows = [
        ('Price', snapshot['Finviz_Price'], last['Close'], False),
        ('RSI 14', snapshot['Finviz_RSI_14'], last['RSI_14'], False),
        ('ATR 14', snapshot['Finviz_ATR_14'], last['ATR_14'], False),
        ('vs SMA 50', snapshot['Finviz_SMA50_Pct'], last['Close'] / last['SMA_50'] - 1, True),
        ('vs SMA 200', snapshot['Finviz_SMA200_Pct'], last['Close'] / last['SMA_200'] - 1, True),
    ]
    print(f"  {'':<11}{'finviz':>10}{'computed':>12}")
    if intraday:
        print("  (finviz values are daily; computed values use the intraday bars, so they will differ)")
    for name, finviz_value, computed, pct in rows:
        print(f"  {name:<11}{fmt(finviz_value, pct):>10}{fmt(computed, pct):>12}")

    target = snapshot['Finviz_Target_Price']
    if target is not None:
        print(f"  Analyst target: {target:.2f} ({target / last['Close'] - 1:+.1%} from close), "
              f"recommendation {fmt(snapshot['Finviz_Recom'])} (1 = strong buy, 5 = sell)")
    if snapshot['Finviz_52W_Low'] is not None:
        print(f"  52 week range: {snapshot['Finviz_52W_Low']:.2f} - {snapshot['Finviz_52W_High']:.2f}")
    if snapshot.get('Finviz_Signals'):
        print(f"  Signals: {snapshot['Finviz_Signals']}")

# --- Execution Example ---
if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="finvizfinance trend detection, duration projection and "
                                                 "buy / hold / sell / short sell price targets.")
    parser.add_argument("tickers", nargs="*", default=["SPY"], help="Ticker symbols (default: SPY)")
    parser.add_argument("--finviz-token", default=os.getenv("FINVIZ_AUTH"),
                        help="Finviz Elite API token for price history (default: FINVIZ_AUTH env variable; "
                             "without one, price history comes from yfinance)")
    parser.add_argument("--signals", action="store_true",
                        help="Also look up finviz pattern signals (about 30 extra requests per ticker)")
    parser.add_argument("--interval", default="1d",
                        help="Bar size: 1m, 5m, 15m, 30m, 1h, 1d, 1wk (default: 1d)")
    parser.add_argument("--period", default=None,
                        help="History period (default: 5y for daily, 60d intraday, 7d for 1m)")
    parser.add_argument("--adx-threshold", type=float, default=20,
                        help="ADX below this value is treated as sideways (default: 20)")
    parser.add_argument("--score-threshold", type=int, default=3,
                        help="Votes needed for a bullish or bearish call (default: 3)")
    parser.add_argument("--confirm-bars", type=int, default=3,
                        help="Bars a new trend must hold before the label changes (default: 3)")
    parser.add_argument("--fresh-bars", type=int, default=5,
                        help="A trend this many bars old or younger counts as new: BUY / SHORT SELL (default: 5)")
    parser.add_argument("--horizon", type=int, default=5,
                        help="Bars ahead used for the chance-of-continuing figure (default: 5)")
    parser.add_argument("--plot-bars", type=int, default=300,
                        help="Number of most recent bars drawn on the chart (default: 300)")
    parser.add_argument("--outdir", default=".", help="Directory for the CSV and PNG files (default: .)")
    parser.add_argument("--no-show", action="store_true", help="Save the charts without opening a window")
    args = parser.parse_args()

    if args.no_show:
        matplotlib.use("Agg")
    os.makedirs(args.outdir, exist_ok=True)

    intraday = args.interval in INTRADAY_INTERVALS
    period = args.period or ('7d' if args.interval == '1m' else '60d' if intraday else '5y')
    now = datetime.datetime.now()
    generated = now.strftime(TIMESTAMP_FORMAT)
    file_stamp = now.strftime('%Y%m%d_%H%M%S')
    source = 'Finviz Elite export' if args.finviz_token else 'yfinance'
    print(f"Run started: {generated} | price history from {source}")

    summaries = []
    for ticker_symbol in args.tickers:
        print(f"\nFetching data for {ticker_symbol}...")
        try:
            if args.finviz_token:
                df = fetch_finviz_elite(ticker_symbol, period, args.interval, args.finviz_token)
            else:
                df = fetch_data(ticker_symbol, period, args.interval)
        except Exception as error:
            print(f"Price history download failed for {ticker_symbol}: {error}")
            continue
        if len(df) < 60:
            print(f"Not enough price history returned for {ticker_symbol}.")
            continue

        try:
            snapshot = fetch_finviz_snapshot(ticker_symbol)
            if args.signals:
                snapshot['Finviz_Signals'] = fetch_finviz_signals(ticker_symbol)
        except Exception as error:
            print(f"finvizfinance snapshot failed for {ticker_symbol}: {error}")
            snapshot = {}

        df = classify_trend(calculate_indicators(df, intraday), args.adx_threshold, args.score_threshold,
                            args.confirm_bars)
        df = add_bar_actions(add_trend_age(df), args.fresh_bars)
        report(ticker_symbol, df)

        f, future = forecast(df, args.interval, intraday, args.horizon, args.fresh_bars)
        print_forecast(ticker_symbol, f, args.horizon)
        if snapshot:
            print_snapshot(snapshot, df, intraday)
        summaries.append({'Ticker': ticker_symbol, 'Interval': args.interval, 'Source': source,
                          'Generated': generated, **f, **snapshot})

        extra_levels = [('Finviz analyst target', snapshot.get('Finviz_Target_Price'), COLOR_ANALYST),
                        ('Finviz 52W high', snapshot.get('Finviz_52W_High'), COLOR_52W),
                        ('Finviz 52W low', snapshot.get('Finviz_52W_Low'), COLOR_52W)]
        write_csv(ticker_symbol, df, args.outdir, file_stamp, extra_columns=['Trend_Age', 'Action'],
                  name='finviz_forecast_bars')
        plot_forecast(ticker_symbol, df, f, future, args.outdir, not args.no_show, args, intraday,
                      generated, file_stamp, extra_levels=extra_levels, file_label='finviz_forecast')

    if summaries:
        summary_file = os.path.join(args.outdir, f"finviz_trend_forecast_summary_{file_stamp}.csv")
        pd.DataFrame(summaries).round(4).to_csv(summary_file, index=False)
        print(f"\nSummary CSV written: {summary_file}")
