#!/usr/bin/python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

# Projects how long the current trend is likely to last, gives a BUY / HOLD / SELL / SHORT SELL
# action and future price targets, built on the indicators and trend labels from
# multi_indicator_trend.py (ADX, SAR, MACD, SMA 50/200, EMA 9/20, VWAP, RSI).
#
# NOTICE: Output is a rules based estimate from past price data only. It is not financial
# advice and it cannot see news, earnings or anything else that moves a stock.

import argparse
import datetime
import os
import textwrap
import matplotlib
import numpy as np
import pandas as pd

from multi_indicator_trend import (INTRADAY_INTERVALS, TIMESTAMP_FORMAT, COLOR_INK, COLOR_MUTED,
                                   calculate_indicators, classify_trend, fetch_data, report,
                                   write_csv, draw_panels, format_time_axis, save_chart)

COLOR_BUY = "#0ca30c"     # buy targets (green)
COLOR_SELL = "#d03b3b"    # sell targets (red)
COLOR_STOP = "#000000"
COLOR_PROJECTION = "#6250d6"
COLOR_FUTURE = "#f1f0ed"

def add_trend_age(df):
    """Trend_Age = how many bars the current confirmed trend has lasted so far."""
    run_id = (df['Trend'] != df['Trend'].shift()).cumsum()
    df['Trend_Age'] = df.groupby(run_id).cumcount() + 1
    return df

def past_run_lengths(df, trend):
    """Lengths of every finished run of the given trend (the first and the ongoing run are skipped)."""
    runs = df[df['Trend'] != 'Warmup'].groupby((df['Trend'] != df['Trend'].shift()).cumsum())
    lengths = [(g['Trend'].iloc[0], len(g)) for _, g in runs]
    return np.array([n for t, n in lengths[1:-1] if t == trend])

def project_duration(df, horizon):
    """
    Estimates how much longer the current trend lasts, from this ticker's own history:
    take every past run of the same trend that lasted at least as long as the current one,
    and look at how much longer those runs went on.
    """
    trend = df['Trend'].iloc[-1]
    age = int(df['Trend_Age'].iloc[-1])
    lengths = past_run_lengths(df, trend)
    survivors = lengths[lengths >= age]

    result = {'Trend': trend, 'Trend_Age_Bars': age, 'Past_Runs': len(lengths),
              'Comparable_Runs': len(survivors), 'Median_Run_Bars': float(np.median(lengths)) if len(lengths) else np.nan,
              'Expected_Remaining_Bars': np.nan, f'Prob_Continue_{horizon}_Bars': np.nan}
    if len(survivors) >= 3:
        result['Expected_Remaining_Bars'] = float(max(np.median(survivors) - age, 0))
        result[f'Prob_Continue_{horizon}_Bars'] = round(float((survivors >= age + horizon).mean()), 2)
    result['Confidence'] = 'High' if len(survivors) >= 15 else 'Medium' if len(survivors) >= 8 else 'Low'
    return result

def price_targets(df, lookback=20):
    """
    ATR and swing based levels from the last bar.
    - Uptrend:   sell (take profit) targets above price, stop at the SAR below price.
    - Downtrend: buy targets below price, stop for a short at the SAR above price.
    - Sideways:  buy near the recent range low, sell near the recent range high.
    """
    last = df.iloc[-1]
    close, atr, psar = last['Close'], last['ATR_14'], last['PSAR']
    recent = df.tail(lookback)
    range_low, range_high = recent['Low'].min(), recent['High'].max()
    trend = last['Trend']

    if trend == 'Bullish':
        sells = [max(close + atr, range_high), close + 2 * atr, close + 3 * atr]
        return {'Sell_Target_1': sells[0], 'Sell_Target_2': sells[1], 'Sell_Target_3': sells[2],
                'Buy_Target_1': last['EMA_20'], 'Buy_Target_2': np.nan, 'Buy_Target_3': np.nan,
                'Stop': min(psar, close - 2 * atr)}
    if trend == 'Bearish':
        buys = [min(close - atr, range_low), close - 2 * atr, close - 3 * atr]
        return {'Buy_Target_1': buys[0], 'Buy_Target_2': buys[1], 'Buy_Target_3': buys[2],
                'Sell_Target_1': last['EMA_20'], 'Sell_Target_2': np.nan, 'Sell_Target_3': np.nan,
                'Stop': max(psar, close + 2 * atr)}
    return {'Buy_Target_1': range_low, 'Buy_Target_2': range_low - atr, 'Buy_Target_3': np.nan,
            'Sell_Target_1': range_high, 'Sell_Target_2': range_high + atr, 'Sell_Target_3': np.nan,
            'Stop': np.nan}

def add_bar_actions(df, fresh_bars):
    """Per bar action from the confirmed trend and how old it is."""
    bull, bear = df['Trend'] == 'Bullish', df['Trend'] == 'Bearish'
    fresh = df['Trend_Age'] <= fresh_bars
    df['Action'] = np.select([bull & fresh, bull, bear & fresh, bear, df['Trend'] == 'Sideways'],
                             ['BUY', 'HOLD', 'SHORT SELL', 'SELL', 'HOLD'], default='')
    return df

def decide_action(df, duration, fresh_bars):
    """Action for the latest bar, with the reason behind it."""
    trend, age = duration['Trend'], duration['Trend_Age_Bars']
    remaining, rsi = duration['Expected_Remaining_Bars'], df['RSI_14'].iloc[-1]
    # Mature: past runs say it is about to end, or it has already outlasted almost all of them
    if not np.isnan(remaining):
        mature = remaining <= 1
    else:
        mature = duration['Past_Runs'] >= 3 and duration['Comparable_Runs'] < 3

    if trend == 'Bullish':
        if age <= fresh_bars:
            return 'BUY', f'new uptrend ({age} bars old)'
        if mature:
            return 'SELL', 'uptrend has run longer than most past uptrends - take profit at the sell targets'
        if rsi >= 70:
            return 'SELL', f'uptrend is overbought (RSI {rsi:.0f}) - take profit at the sell targets'
        return 'HOLD', 'uptrend still running - hold longs, sell into the sell targets'
    if trend == 'Bearish':
        if age <= fresh_bars:
            return 'SHORT SELL', f'new downtrend ({age} bars old)'
        if mature:
            return 'BUY', 'downtrend has run longer than most past downtrends - buy at the buy targets / cover shorts'
        if rsi <= 30:
            return 'BUY', f'downtrend is oversold (RSI {rsi:.0f}) - buy at the buy targets / cover shorts'
        return 'SELL', 'downtrend still running - stay out of longs, buy only at the buy targets'
    return 'HOLD', 'sideways range - buy near the range low, sell near the range high'

def future_index(index, bars, interval, intraday):
    """Timestamps for the next N bars, skipping weekends and (for intraday) closed hours."""
    if bars <= 0:
        return pd.DatetimeIndex([], tz=index.tz)
    last = index[-1]
    if not intraday:
        freq = {'1wk': 'W-FRI', '1mo': 'BMS', '3mo': 'BQS'}.get(interval, 'B')
        return pd.date_range(last, periods=bars + 1, freq=freq, tz=index.tz)[1:]

    times = sorted(set(index.time))
    stamps, day = [], last.normalize()
    while len(stamps) < bars:
        for t in times:
            ts = pd.Timestamp.combine(day.date(), t)
            ts = ts.tz_localize(index.tz) if index.tz is not None else ts
            if ts > last:
                stamps.append(ts)
                if len(stamps) == bars:
                    break
        day = day + pd.offsets.BDay(1)
    return pd.DatetimeIndex(stamps)

def forecast(df, interval, intraday, horizon, fresh_bars):
    """Builds the forecast summary for the latest bar."""
    duration = project_duration(df, horizon)
    targets = price_targets(df)
    action, reason = decide_action(df, duration, fresh_bars)

    # Projected price path for the expected remaining bars
    last = df.iloc[-1]
    closes = df['Close'].tail(20).to_numpy()
    slope = np.polyfit(np.arange(len(closes)), closes, 1)[0]
    remaining = duration['Expected_Remaining_Bars']
    bars = int(remaining) if not np.isnan(remaining) else 0
    future = future_index(df.index, max(bars, 1), interval, intraday)
    if duration['Trend'] == 'Bullish':
        slope = max(slope, 0.0)       # an uptrend projection never points down
    elif duration['Trend'] == 'Bearish':
        slope = min(slope, 0.0)       # a downtrend projection never points up
    else:
        slope = 0.0                   # a sideways range is projected flat
    # Keep the move within a typical random walk range: ATR x square root of the bars
    move = float(np.clip(slope * bars, -last['ATR_14'] * np.sqrt(bars), last['ATR_14'] * np.sqrt(bars)))

    summary = {
        'As_Of': df.index[-1].strftime(TIMESTAMP_FORMAT),
        'Close': last['Close'], 'Action': action, 'Reason': reason, **duration,
        'Expected_End': future[bars - 1].strftime(TIMESTAMP_FORMAT) if bars > 0 else '',
        'Slope_Per_Bar': slope,
        'Projected_Price_At_End': last['Close'] + move if bars > 0 else np.nan,
        'ATR_14': last['ATR_14'], 'RSI_14': last['RSI_14'], 'ADX_14': last['ADX_14'],
        'ADX_Change_5_Bars': last['ADX_14'] - df['ADX_14'].iloc[-6], 'Score': int(last['Score']),
        **targets,
    }
    return summary, future

def print_forecast(ticker_symbol, f, horizon):
    print(f"--- Forecast for {ticker_symbol} as of {f['As_Of']} ---")
    print(f"ACTION: {f['Action']}  ({f['Reason']})")
    strength = 'strengthening' if f['ADX_Change_5_Bars'] > 0 else 'weakening'
    print(f"Trend: {f['Trend']} for {f['Trend_Age_Bars']} bars, ADX {f['ADX_14']:.1f} and {strength}")
    if np.isnan(f['Expected_Remaining_Bars']):
        print(f"Duration: not enough comparable past {f['Trend'].lower()} runs to project "
              f"({f['Comparable_Runs']} of {f['Past_Runs']} lasted this long)")
    else:
        print(f"Duration: about {f['Expected_Remaining_Bars']:.0f} more bars (to ~{f['Expected_End']}), "
              f"chance of lasting {horizon}+ more bars: {f[f'Prob_Continue_{horizon}_Bars']:.0%} "
              f"(from {f['Comparable_Runs']} past runs, {f['Confidence'].lower()} confidence)")
        if not np.isnan(f['Projected_Price_At_End']):
            print(f"Projected price at trend end: {f['Projected_Price_At_End']:.2f} "
                  f"(trend slope {f['Slope_Per_Bar']:+.3f} per bar, capped at ATR x sqrt(bars))")
    for side in ('Sell', 'Buy'):
        levels = [f"{f[f'{side}_Target_{i}']:.2f}" for i in (1, 2, 3) if not np.isnan(f[f'{side}_Target_{i}'])]
        if levels:
            print(f"{side} targets: {', '.join(levels)}")
    if not np.isnan(f['Stop']):
        print(f"Stop: {f['Stop']:.2f}")
    print("Note: rules based estimate from past prices only - not financial advice.")

def plot_forecast(ticker_symbol, df, f, future, outdir, show, args, intraday, generated, file_stamp,
                  extra_levels=(), file_label='forecast', extra_title='', extra_draw=None):
    """
    Trend chart plus the future zone, projected path and price target lines.
    extra_levels: more (name, price, color) lines; extra_title: more title lines;
    extra_draw(axes, df, extended_index, x_end): hook to draw more on the chart.
    """
    # Only the most recent bars are drawn so the forecast zone stays readable;
    # the projection itself used the full history.
    df = df.tail(args.plot_bars)
    fig, axes = draw_panels(ticker_symbol, df, args.adx_threshold, args.score_threshold, args.interval, generated)
    ax = axes[0]
    n = len(df)
    pad = len(future) + max(int(n * 0.12), 10)   # room after the projection for the target labels
    x_end = n - 1 + pad

    for a in axes:
        a.axvspan(n - 0.5, x_end, color=COLOR_FUTURE, zorder=0)

    # Projected price path to the expected trend end
    if not np.isnan(f['Projected_Price_At_End']):
        bars = int(f['Expected_Remaining_Bars'])
        ax.plot([n - 1, n - 1 + bars], [f['Close'], f['Projected_Price_At_End']], color=COLOR_PROJECTION,
                linewidth=2, linestyle='--', label='Projected path')
        ax.scatter([n - 1 + bars], [f['Projected_Price_At_End']], color=COLOR_PROJECTION, s=30, zorder=5)

    # Target lines drawn over the future zone with their price labels
    levels = [(f'Sell T{i}', f[f'Sell_Target_{i}'], COLOR_SELL) for i in (1, 2, 3)] + \
             [(f'Buy T{i}', f[f'Buy_Target_{i}'], COLOR_BUY) for i in (1, 2, 3)] + [('Stop', f['Stop'], COLOR_STOP)] + \
             list(extra_levels)
    extra_names = {lv[0] for lv in extra_levels}
    levels = sorted([lv for lv in levels if lv[1] is not None and not np.isnan(lv[1])], key=lambda lv: lv[1])
    ymin, ymax = ax.get_ylim()
    ymin, ymax = min([ymin] + [lv[1] for lv in levels]), max([ymax] + [lv[1] for lv in levels])
    ax.set_ylim(ymin, ymax)
    min_gap = (ymax - ymin) * 0.03
    label_y = []
    for name, price, color in levels:
        style = ':' if name == 'Stop' else '-.' if name in extra_names else '--'
        ax.hlines(price, n - 1, x_end, colors=color, linestyles=style, linewidth=1.2)
        # Push labels apart when two levels are too close to read
        y = price if not label_y or price - label_y[-1] >= min_gap else label_y[-1] + min_gap
        label_y.append(y)
        ax.text(x_end, y, f"{name} {price:.2f} ", color=color, fontsize=8, va='center', ha='right',
                bbox=dict(boxstyle='square,pad=0.1', fc=COLOR_FUTURE, ec='none'))

    duration = ('not enough history to project' if np.isnan(f['Expected_Remaining_Bars'])
                else f"~{f['Expected_Remaining_Bars']:.0f} more bars (to {f['Expected_End']})")
    reason = textwrap.fill(f"ACTION: {f['Action']} - {f['Reason']}", width=95, subsequent_indent='    ')
    ax.set_title(f"{ax.get_title(loc='left')}\n{reason}\n"
                 f"{f['Trend']} for {f['Trend_Age_Bars']} bars, {duration}" + (f"\n{textwrap.fill(extra_title, width=95)}" if extra_title else ''),
                 loc='left', fontsize=10, color=COLOR_INK)

    extended = df.index.append(future_index(df.index, pad, args.interval, intraday))
    if extra_draw:
        extra_draw(axes, df, extended, x_end)
    format_time_axis(axes[-1], extended, intraday)
    axes[-1].set_xlim(-1, x_end + 1)
    save_chart(fig, os.path.join(outdir, f"{ticker_symbol}_{file_label}_{file_stamp}.png"), show)

# --- Execution Example ---
if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Detect the trend, project how long it lasts and give "
                                                 "buy / hold / sell / short sell price targets.")
    parser.add_argument("tickers", nargs="*", default=["SPY"], help="Ticker symbols (default: SPY)")
    parser.add_argument("--interval", default="1d",
                        help="Bar size: 1m, 2m, 5m, 15m, 30m, 1h, 90m, 1d, 1wk (default: 1d)")
    parser.add_argument("--period", default=None,
                        help="yfinance history period (default: 5y for daily, 60d intraday, 7d for 1m)")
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
    # A longer default history gives the duration projection more past trends to learn from
    period = args.period or ('7d' if args.interval == '1m' else '60d' if intraday else '5y')
    now = datetime.datetime.now()
    generated = now.strftime(TIMESTAMP_FORMAT)
    file_stamp = now.strftime('%Y%m%d_%H%M%S')
    print(f"Run started: {generated}")

    summaries = []
    for ticker_symbol in args.tickers:
        print(f"Fetching data for {ticker_symbol}...")
        df = fetch_data(ticker_symbol, period, args.interval)
        if len(df) < 60:
            print(f"Not enough data returned for {ticker_symbol}.")
            continue
        df = classify_trend(calculate_indicators(df, intraday), args.adx_threshold, args.score_threshold,
                            args.confirm_bars)
        df = add_bar_actions(add_trend_age(df), args.fresh_bars)
        report(ticker_symbol, df)

        f, future = forecast(df, args.interval, intraday, args.horizon, args.fresh_bars)
        print_forecast(ticker_symbol, f, args.horizon)
        summaries.append({'Ticker': ticker_symbol, 'Interval': args.interval, 'Generated': generated, **f})

        write_csv(ticker_symbol, df, args.outdir, file_stamp, extra_columns=['Trend_Age', 'Action'], name='forecast_bars')
        plot_forecast(ticker_symbol, df, f, future, args.outdir, not args.no_show, args, intraday, generated, file_stamp)

    if summaries:
        summary_file = os.path.join(args.outdir, f"trend_forecast_summary_{file_stamp}.csv")
        pd.DataFrame(summaries).round(4).to_csv(summary_file, index=False)
        print(f"\nSummary CSV written: {summary_file}")
