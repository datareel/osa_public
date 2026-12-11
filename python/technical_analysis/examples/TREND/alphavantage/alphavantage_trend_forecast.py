#!/usr/bin/python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

# Alpha Vantage version of trend_forecast.py: price history comes from the Alpha Vantage
# TIME_SERIES API, then ADX, SAR, MACD, SMA 50/200, EMA 9/20, VWAP and RSI are calculated
# locally (one API request per ticker instead of one per indicator).
#
# The API key is read from --apikey or the ALPHAVANTAGE_API_KEY environment variable.
# Keep it out of source files - this repository is shared.
#   export ALPHAVANTAGE_API_KEY=your_key
#
# Free keys are limited to about 25 requests a day. Daily history with outputsize=full may
# need a premium key; when Alpha Vantage refuses it the script falls back to the latest 100 bars
# (too few for SMA 200, which then stays empty and casts no vote).
#
# pip3 install requests pandas numpy matplotlib
#
# NOTICE: Output is a rules based estimate from past price data only. It is not financial advice.

import argparse
import datetime
import io
import json
import os
import time
import matplotlib
import pandas as pd
import requests

from multi_indicator_trend import (INTRADAY_INTERVALS, TIMESTAMP_FORMAT, calculate_indicators,
                                   classify_trend, report, write_csv)
from trend_forecast import (add_trend_age, add_bar_actions, forecast, print_forecast, plot_forecast)
from finviz_trend_forecast import period_start

API_URL = "https://www.alphavantage.co/query"
COLOR_ANALYST = "#6250d6"   # analyst target (violet)
COLOR_52W = "#52514e"       # 52 week high / low (dark gray)

# yfinance style interval -> Alpha Vantage function and intraday interval
AV_FUNCTIONS = {'1d': ('TIME_SERIES_DAILY', None), '1wk': ('TIME_SERIES_WEEKLY', None),
                '1mo': ('TIME_SERIES_MONTHLY', None), '1m': ('TIME_SERIES_INTRADAY', '1min'),
                '5m': ('TIME_SERIES_INTRADAY', '5min'), '15m': ('TIME_SERIES_INTRADAY', '15min'),
                '30m': ('TIME_SERIES_INTRADAY', '30min'), '60m': ('TIME_SERIES_INTRADAY', '60min'),
                '1h': ('TIME_SERIES_INTRADAY', '60min')}

class AlphaVantageError(Exception):
    pass

REQUEST_COUNT = [0]   # requests made this run (free keys allow about 25 a day)

def av_request(params, apikey):
    """One Alpha Vantage request. Errors and rate limit notes come back as JSON, so raise them."""
    REQUEST_COUNT[0] += 1
    response = requests.get(API_URL, params={**params, 'apikey': apikey}, timeout=30)
    response.raise_for_status()
    text = response.text.strip()
    if text.startswith('{'):
        payload = json.loads(text)
        message = payload.get('Error Message') or payload.get('Information') or payload.get('Note')
        if message or not payload:
            raise AlphaVantageError(message or 'empty response')
        return payload
    return text

def fetch_alphavantage(ticker_symbol, period, interval, apikey):
    """Downloads OHLCV history from Alpha Vantage as a DataFrame indexed by timestamp."""
    if interval not in AV_FUNCTIONS:
        raise ValueError(f"Alpha Vantage does not support the {interval} interval")
    function, av_interval = AV_FUNCTIONS[interval]
    params = {'function': function, 'symbol': ticker_symbol, 'datatype': 'csv'}
    if av_interval:
        params.update(interval=av_interval, extended_hours='false')   # regular session only, for VWAP
    if function in ('TIME_SERIES_DAILY', 'TIME_SERIES_INTRADAY'):
        params['outputsize'] = 'full'

    try:
        text = av_request(params, apikey)
    except AlphaVantageError as error:
        if params.get('outputsize') != 'full' or 'premium' not in str(error).lower():
            raise
        print(f"Alpha Vantage: full history needs a premium key, using the latest 100 bars ({error})")
        params['outputsize'] = 'compact'
        text = av_request(params, apikey)

    df = pd.read_csv(io.StringIO(text))
    df.columns = [c.strip().lower() for c in df.columns]
    df.index = pd.to_datetime(df.pop('timestamp'))
    df = df[['open', 'high', 'low', 'close', 'volume']].astype(float).sort_index()
    df.columns = ['Open', 'High', 'Low', 'Close', 'Volume']
    if av_interval:
        df.index = df.index.tz_localize('America/New_York')   # Alpha Vantage intraday times are US Eastern
    start = period_start(df.index[-1], period)
    return df[df.index >= start] if start is not None else df

def fetch_overview(ticker_symbol, apikey):
    """Company OVERVIEW: analyst target and 52 week range (one extra request)."""
    data = av_request({'function': 'OVERVIEW', 'symbol': ticker_symbol}, apikey)

    def value(key):
        try:
            return float(data.get(key))
        except (TypeError, ValueError):
            return None

    return {'AV_Name': data.get('Name'), 'AV_Sector': data.get('Sector'),
            'AV_Analyst_Target_Price': value('AnalystTargetPrice'),
            'AV_52W_High': value('52WeekHigh'), 'AV_52W_Low': value('52WeekLow')}

# --- Execution Example ---
if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Alpha Vantage trend detection, duration projection and "
                                                 "buy / hold / sell / short sell price targets.")
    parser.add_argument("tickers", nargs="*", default=["SPY"], help="Ticker symbols (default: SPY)")
    parser.add_argument("--apikey", default=os.getenv("ALPHAVANTAGE_API_KEY"),
                        help="Alpha Vantage API key (default: ALPHAVANTAGE_API_KEY env variable)")
    parser.add_argument("--overview", action="store_true",
                        help="Also fetch the company overview for analyst target and 52 week range (1 extra request)")
    parser.add_argument("--pause", type=float, default=12,
                        help="Seconds to wait between API requests to respect rate limits (default: 12)")
    parser.add_argument("--interval", default="1d",
                        help="Bar size: 1m, 5m, 15m, 30m, 60m, 1d, 1wk, 1mo (default: 1d)")
    parser.add_argument("--period", default=None,
                        help="History period to keep (default: 5y for daily, 30d intraday)")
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

    if not args.apikey:
        parser.error("no Alpha Vantage API key: pass --apikey or set ALPHAVANTAGE_API_KEY")
    if args.no_show:
        matplotlib.use("Agg")
    os.makedirs(args.outdir, exist_ok=True)

    intraday = args.interval in INTRADAY_INTERVALS
    period = args.period or ('30d' if intraday else '5y')
    now = datetime.datetime.now()
    generated = now.strftime(TIMESTAMP_FORMAT)
    file_stamp = now.strftime('%Y%m%d_%H%M%S')
    print(f"Run started: {generated} | price history from Alpha Vantage")

    summaries = []
    for ticker_symbol in args.tickers:
        print(f"\nFetching data for {ticker_symbol}...")
        try:
            if REQUEST_COUNT[0]:
                time.sleep(args.pause)
            df = fetch_alphavantage(ticker_symbol, period, args.interval, args.apikey)
        except Exception as error:
            print(f"Price history download failed for {ticker_symbol}: {error}")
            continue
        if len(df) < 60:
            print(f"Not enough price history returned for {ticker_symbol} ({len(df)} bars).")
            continue
        if len(df) < 200:
            print(f"Note: only {len(df)} bars - SMA 200 needs 200, so it is left out of the trend vote.")

        overview = {}
        if args.overview:
            try:
                time.sleep(args.pause)
                overview = fetch_overview(ticker_symbol, args.apikey)
            except Exception as error:
                print(f"Alpha Vantage overview failed for {ticker_symbol}: {error}")

        df = classify_trend(calculate_indicators(df, intraday), args.adx_threshold, args.score_threshold,
                            args.confirm_bars)
        df = add_bar_actions(add_trend_age(df), args.fresh_bars)
        report(ticker_symbol, df)

        f, future = forecast(df, args.interval, intraday, args.horizon, args.fresh_bars)
        print_forecast(ticker_symbol, f, args.horizon)
        if overview:
            target = overview['AV_Analyst_Target_Price']
            print(f"--- Alpha Vantage overview: {overview['AV_Name']} ({overview['AV_Sector']}) ---")
            if target is not None:
                print(f"  Analyst target: {target:.2f} ({target / f['Close'] - 1:+.1%} from close)")
            if overview['AV_52W_Low'] is not None:
                print(f"  52 week range: {overview['AV_52W_Low']:.2f} - {overview['AV_52W_High']:.2f}")
        summaries.append({'Ticker': ticker_symbol, 'Interval': args.interval, 'Source': 'Alpha Vantage',
                          'Bars': len(df), 'Generated': generated, **f, **overview})

        extra_levels = [('Analyst target', overview.get('AV_Analyst_Target_Price'), COLOR_ANALYST),
                        ('52W high', overview.get('AV_52W_High'), COLOR_52W),
                        ('52W low', overview.get('AV_52W_Low'), COLOR_52W)]
        write_csv(ticker_symbol, df, args.outdir, file_stamp, extra_columns=['Trend_Age', 'Action'],
                  name='av_forecast_bars')
        plot_forecast(ticker_symbol, df, f, future, args.outdir, not args.no_show, args, intraday,
                      generated, file_stamp, extra_levels=extra_levels, file_label='av_forecast')

    if summaries:
        summary_file = os.path.join(args.outdir, f"av_trend_forecast_summary_{file_stamp}.csv")
        pd.DataFrame(summaries).round(4).to_csv(summary_file, index=False)
        print(f"\nSummary CSV written: {summary_file}")
    print(f"Alpha Vantage requests used this run: {REQUEST_COUNT[0]}")
