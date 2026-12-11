#!/usr/bin/python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

import argparse
import datetime
import os
import matplotlib
import numpy as np
import pandas as pd
import yfinance as yf

# Chart colors
COLOR_INK = "#0b0b0b"
COLOR_MUTED = "#52514e"
COLOR_GRID = "#e5e4df"
COLOR_CLOSE = "#eb6834"      # orange, so it stands apart from every overlay
COLOR_SAR_UP = "#0ca30c"     # green: SAR below price
COLOR_SAR_DOWN = "#d03b3b"   # red: SAR above price
COLOR_VWAP = "#eda100"       # yellow (darkened so it reads on a white background)
COLOR_SMA_200 = "#000000"    # black
COLOR_SMA_50 = "#2a78d6"     # blue
COLOR_EMA_9 = "#8c8c8c"      # gray
COLOR_EMA_20 = "#b39ddb"     # light purple
COLOR_LINE_1 = "#2a78d6"     # lower panels: first line
COLOR_LINE_2 = "#eb6834"     # lower panels: second line
COLOR_BULLISH = "#0ca30c"
COLOR_BEARISH = "#d03b3b"
COLOR_SIDEWAYS = "#a3a29c"

# yfinance intervals shorter than one day; these get a session VWAP and time stamps on the chart
INTRADAY_INTERVALS = {'1m', '2m', '5m', '15m', '30m', '60m', '90m', '1h'}
TIMESTAMP_FORMAT = '%Y-%m-%d %H:%M:%S'

# Indicator votes that make up the trend score (+1 bullish, -1 bearish, 0 neutral/no data)
VOTE_COLUMNS = ['Vote_SAR', 'Vote_MACD', 'Vote_SMA', 'Vote_EMA', 'Vote_VWAP', 'Vote_RSI', 'Vote_DI']

def calculate_indicators(df, intraday=False):
    """Calculates ADX, SAR, MACD, SMA 50/200, EMA 9/20, VWAP and RSI."""
    high, low, close, volume = df['High'], df['Low'], df['Close'], df['Volume']

    # 1. Moving averages
    df['SMA_50'] = close.rolling(window=50).mean()
    df['SMA_200'] = close.rolling(window=200).mean()
    df['EMA_9'] = close.ewm(span=9, adjust=False).mean()
    df['EMA_20'] = close.ewm(span=20, adjust=False).mean()

    # 2. VWAP (typical price weighted by volume)
    #    Intraday bars: classic session VWAP that resets at the start of each trading day.
    #    Daily or longer bars: rolling 20 bar VWAP, since there is no intraday session to anchor to.
    typical_price = (high + low + close) / 3
    vol = volume.replace(0, np.nan)
    if intraday:
        session = df.index.date
        df['VWAP'] = (typical_price * vol).groupby(session).cumsum() / vol.groupby(session).cumsum()
    else:
        df['VWAP'] = (typical_price * vol).rolling(window=20).sum() / vol.rolling(window=20).sum()

    # 3. MACD (standard 12, 26, 9 settings)
    ema_fast = close.ewm(span=12, adjust=False).mean()
    ema_slow = close.ewm(span=26, adjust=False).mean()
    df['MACD'] = ema_fast - ema_slow
    df['MACD_Signal'] = df['MACD'].ewm(span=9, adjust=False).mean()
    df['MACD_Hist'] = df['MACD'] - df['MACD_Signal']

    # 4. RSI (Wilder smoothing, 14 periods)
    delta = close.diff()
    avg_gain = delta.clip(lower=0).ewm(alpha=1/14, adjust=False).mean()
    avg_loss = (-delta.clip(upper=0)).ewm(alpha=1/14, adjust=False).mean()
    df['RSI_14'] = 100 - (100 / (1 + avg_gain / avg_loss))

    # 5. ADX, +DI and -DI (Wilder smoothing, 14 periods)
    up_move = high.diff()
    down_move = -low.diff()
    plus_dm = np.where((up_move > down_move) & (up_move > 0), up_move, 0.0)
    minus_dm = np.where((down_move > up_move) & (down_move > 0), down_move, 0.0)
    prev_close = close.shift(1)
    true_range = pd.concat([high - low, (high - prev_close).abs(), (low - prev_close).abs()], axis=1).max(axis=1)
    atr = true_range.ewm(alpha=1/14, adjust=False).mean()
    df['ATR_14'] = atr
    df['Plus_DI'] = 100 * pd.Series(plus_dm, index=df.index).ewm(alpha=1/14, adjust=False).mean() / atr
    df['Minus_DI'] = 100 * pd.Series(minus_dm, index=df.index).ewm(alpha=1/14, adjust=False).mean() / atr
    dx = 100 * (df['Plus_DI'] - df['Minus_DI']).abs() / (df['Plus_DI'] + df['Minus_DI'])
    df['ADX_14'] = dx.ewm(alpha=1/14, adjust=False).mean()

    # 6. Parabolic SAR
    df['PSAR'], df['SAR_Trend'] = calculate_psar(high.to_numpy(), low.to_numpy(), close.to_numpy())

    # Blank out the warm-up bars where the smoothed indicators are not reliable yet
    df.loc[df.index[:19], ['EMA_20']] = np.nan
    df.loc[df.index[:33], ['MACD', 'MACD_Signal', 'MACD_Hist']] = np.nan
    df.loc[df.index[:13], ['RSI_14']] = np.nan
    df.loc[df.index[:13], ['ATR_14']] = np.nan
    df.loc[df.index[:27], ['ADX_14', 'Plus_DI', 'Minus_DI']] = np.nan
    return df

def calculate_psar(high, low, close, init_af=0.02, af_step=0.02, max_af=0.2):
    """Parabolic SAR (Wilder). Returns the SAR values and trend (1 = up, -1 = down)."""
    n = len(close)
    psar = np.full(n, np.nan)
    trend_list = np.zeros(n, dtype=int)

    trend = 1 if n > 1 and close[1] >= close[0] else -1
    sar = low[0] if trend == 1 else high[0]
    ep = high[0] if trend == 1 else low[0]
    af = init_af
    psar[0], trend_list[0] = sar, trend

    for i in range(1, n):
        sar = sar + af * (ep - sar)
        if trend == 1:
            sar = min(sar, low[i-1], low[i-2] if i >= 2 else low[i-1])
            if low[i] < sar:
                trend, sar, ep, af = -1, ep, low[i], init_af
            elif high[i] > ep:
                ep, af = high[i], min(af + af_step, max_af)
        else:
            sar = max(sar, high[i-1], high[i-2] if i >= 2 else high[i-1])
            if high[i] > sar:
                trend, sar, ep, af = 1, ep, high[i], init_af
            elif low[i] < ep:
                ep, af = low[i], min(af + af_step, max_af)
        psar[i], trend_list[i] = sar, trend

    return psar, trend_list

def vote(a, b):
    """+1 when a > b, -1 when a < b, 0 when equal or either value is missing."""
    return np.sign(a - b).fillna(0).astype(int)

def classify_trend(df, adx_threshold=20, score_threshold=3, confirm_bars=3):
    """
    Classifies every bar as Bullish, Bearish or Sideways.
    - Each indicator casts a vote (+1 bullish / -1 bearish):
        SAR below/above price, MACD above/below signal, SMA 50 above/below SMA 200,
        EMA 9 above/below EMA 20, Close above/below VWAP, RSI above/below 50, +DI above/below -DI.
    - Score = sum of the votes (-7 to +7).
    - ADX below the threshold means there is no trend strength -> Sideways.
    - Otherwise Score >= +threshold -> Bullish, Score <= -threshold -> Bearish, else Sideways.
    - Raw_Trend is that per-bar call; Trend only switches once a new call holds for confirm_bars bars.
    """
    df['Vote_SAR'] = df['SAR_Trend'].astype(int)
    df['Vote_MACD'] = vote(df['MACD'], df['MACD_Signal'])
    df['Vote_SMA'] = vote(df['SMA_50'], df['SMA_200'])
    df['Vote_EMA'] = vote(df['EMA_9'], df['EMA_20'])
    df['Vote_VWAP'] = vote(df['Close'], df['VWAP'])
    df['Vote_RSI'] = vote(df['RSI_14'], 50)
    df['Vote_DI'] = vote(df['Plus_DI'], df['Minus_DI'])
    df['Score'] = df[VOTE_COLUMNS].sum(axis=1)

    trend = np.where(df['Score'] >= score_threshold, 'Bullish',
             np.where(df['Score'] <= -score_threshold, 'Bearish', 'Sideways'))
    trend = np.where(df['ADX_14'] < adx_threshold, 'Sideways', trend)
    df['Raw_Trend'] = np.where(df['ADX_14'].isna(), 'Warmup', trend)

    # Confirmation filter to stop the label flipping back and forth around the thresholds
    raw = df['Raw_Trend'].tolist()
    confirmed = []
    for i, label in enumerate(raw):
        window = raw[max(0, i - confirm_bars + 1):i + 1]
        if not confirmed or label == 'Warmup' or (len(window) == confirm_bars and len(set(window)) == 1):
            confirmed.append(label)
        elif confirmed[-1] == 'Warmup':
            confirmed.append('Sideways')
        else:
            confirmed.append(confirmed[-1])
    df['Trend'] = confirmed
    df['Trend_Change'] = (df['Trend'] != df['Trend'].shift(1)) & (df['Trend'] != 'Warmup')
    return df

def fetch_data(ticker_symbol, period, interval):
    """Downloads price data from yfinance at the requested bar interval."""
    raw_data = yf.download(ticker_symbol, period=period, interval=interval, auto_adjust=True, progress=False)

    # Clean multi-level index columns if returned by yfinance
    if isinstance(raw_data.columns, pd.MultiIndex):
        raw_data.columns = raw_data.columns.get_level_values(0)
    return raw_data.dropna(subset=['High', 'Low', 'Close'])

def report(ticker_symbol, df):
    """Prints the latest indicator readings, their votes and the trend changes."""
    print(f"\n===== {ticker_symbol} =====")
    last = df.iloc[-1]
    print(f"Timestamp: {df.index[-1].strftime(TIMESTAMP_FORMAT)} | Close: {last['Close']:.2f}")

    readings = [
        ('SAR',     f"PSAR {last['PSAR']:.2f}", 'Vote_SAR'),
        ('MACD',    f"MACD {last['MACD']:.2f} / Signal {last['MACD_Signal']:.2f}", 'Vote_MACD'),
        ('SMA',     f"SMA50 {last['SMA_50']:.2f} / SMA200 {last['SMA_200']:.2f}", 'Vote_SMA'),
        ('EMA',     f"EMA9 {last['EMA_9']:.2f} / EMA20 {last['EMA_20']:.2f}", 'Vote_EMA'),
        ('VWAP',    f"VWAP {last['VWAP']:.2f}", 'Vote_VWAP'),
        ('RSI',     f"RSI14 {last['RSI_14']:.2f}", 'Vote_RSI'),
        ('ADX/DI',  f"+DI {last['Plus_DI']:.2f} / -DI {last['Minus_DI']:.2f}", 'Vote_DI'),
    ]
    labels = {1: 'bullish', -1: 'bearish', 0: 'neutral'}
    for name, text, col in readings:
        print(f"  {name:<7} {text:<36} -> {labels[last[col]]}")
    print(f"  ADX     {last['ADX_14']:.2f} (trend strength)")
    print(f"Score: {last['Score']:+d} of 7 | Trend: {last['Trend'].upper()}")

    changes = df[df['Trend_Change']].tail(10)
    print("--- Last 10 Trend Changes ---")
    for date, row in changes.iterrows():
        print(f"Timestamp: {date.strftime(TIMESTAMP_FORMAT)} | Close: {row['Close']:.2f} | "
              f"Score: {row['Score']:+d} | ADX: {row['ADX_14']:.2f} | {row['Trend']}")

def write_csv(ticker_symbol, df, outdir, file_stamp, extra_columns=(), name='trend'):
    """Writes the prices, every indicator value, the votes and the trend to a CSV file."""
    columns = ['Open', 'High', 'Low', 'Close', 'Volume',
               'SMA_50', 'SMA_200', 'EMA_9', 'EMA_20', 'VWAP', 'PSAR', 'SAR_Trend',
               'MACD', 'MACD_Signal', 'MACD_Hist', 'RSI_14', 'ADX_14', 'Plus_DI', 'Minus_DI', 'ATR_14'] + \
              VOTE_COLUMNS + ['Score', 'Raw_Trend', 'Trend', 'Trend_Change']
    out = df[columns + list(extra_columns)].round(4)

    # Date and time stamp for every bar, plus the exchange time zone when yfinance supplies one
    out.insert(0, 'Date', df.index.strftime('%Y-%m-%d'))
    out.insert(1, 'Time', df.index.strftime('%H:%M:%S'))
    out.insert(2, 'Timezone', str(df.index.tz) if df.index.tz is not None else '')
    csv_file = os.path.join(outdir, f"{ticker_symbol}_{name}_{file_stamp}.csv")
    out.to_csv(csv_file, index=False)
    print(f"CSV written: {csv_file}")

def shade_trends(ax, x, df):
    """Shades the background of an axis green (bullish) or red (bearish)."""
    for name, color in (('Bullish', COLOR_BULLISH), ('Bearish', COLOR_BEARISH)):
        ax.fill_between(x, 0, 1, where=(df['Trend'] == name).to_numpy(), transform=ax.get_xaxis_transform(),
                        color=color, alpha=0.07, linewidth=0, step='mid', label=f"{name} trend")

def style_axis(ax, title):
    ax.set_title(title, loc='left', fontsize=10, color=COLOR_INK)
    ax.grid(True, color=COLOR_GRID, linewidth=0.6)
    for side in ('top', 'right'):
        ax.spines[side].set_visible(False)

def format_time_axis(ax, index, intraday):
    """Labels bar positions with their date (and time for intraday bars)."""
    from matplotlib.ticker import FuncFormatter, MaxNLocator
    fmt = '%Y-%m-%d\n%H:%M' if intraday else '%Y-%m-%d'

    def label(pos, _):
        i = int(round(pos))
        return index[i].strftime(fmt) if 0 <= i < len(index) else ''

    ax.xaxis.set_major_locator(MaxNLocator(nbins=12, integer=True))
    ax.xaxis.set_major_formatter(FuncFormatter(label))
    ax.tick_params(axis='x', labelsize=8)

def plot_chart(ticker_symbol, df, outdir, show, adx_threshold, score_threshold,
               interval, intraday, generated, file_stamp):
    """Plots price with overlays, MACD, RSI, ADX and the trend score in stacked panels."""
    fig, axes = draw_panels(ticker_symbol, df, adx_threshold, score_threshold, interval, generated)
    format_time_axis(axes[-1], df.index, intraday)
    axes[-1].set_xlim(-1, len(df))
    save_chart(fig, os.path.join(outdir, f"{ticker_symbol}_trend_{file_stamp}.png"), show)

def save_chart(fig, png_file, show):
    import matplotlib.pyplot as plt
    fig.tight_layout()
    fig.savefig(png_file, dpi=110)
    print(f"Chart written: {png_file}")
    if show:
        plt.show()
    plt.close(fig)

def draw_panels(ticker_symbol, df, adx_threshold, score_threshold, interval, generated):
    """Draws the five chart panels and returns the figure and axes (x axis = bar number)."""
    import matplotlib.pyplot as plt

    # Plot against bar number so nights, weekends and holidays leave no gaps
    x = np.arange(len(df))

    fig, axes = plt.subplots(5, 1, figsize=(15, 16), sharex=True,
                             gridspec_kw={'height_ratios': [4, 1.4, 1.2, 1.2, 1.2]})
    ax_price, ax_macd, ax_rsi, ax_adx, ax_score = axes

    # Panel 1: price, moving averages, VWAP and SAR with trend shading
    shade_trends(ax_price, x, df)
    ax_price.plot(x, df['Close'], color=COLOR_CLOSE, linewidth=1.3, label='Close')
    ax_price.plot(x, df['SMA_200'], color=COLOR_SMA_200, linewidth=1.8, label='SMA 200')
    ax_price.plot(x, df['SMA_50'], color=COLOR_SMA_50, linewidth=1.6, label='SMA 50')
    ax_price.plot(x, df['EMA_20'], color=COLOR_EMA_20, linewidth=1.4, label='EMA 20')
    ax_price.plot(x, df['EMA_9'], color=COLOR_EMA_9, linewidth=1.2, label='EMA 9')
    ax_price.plot(x, df['VWAP'], color=COLOR_VWAP, linewidth=1.6, label='VWAP')
    up = (df['SAR_Trend'] == 1).to_numpy()
    dot = float(np.clip(3000 / len(df), 0.5, 8))  # smaller SAR dots when there are many bars
    ax_price.scatter(x[up], df['PSAR'][up], s=dot, color=COLOR_SAR_UP, label='SAR (below price)', zorder=4)
    ax_price.scatter(x[~up], df['PSAR'][~up], s=dot, color=COLOR_SAR_DOWN, label='SAR (above price)', zorder=4)
    ax_price.set_ylabel('Price')
    first, last = df.index[0].strftime(TIMESTAMP_FORMAT), df.index[-1].strftime(TIMESTAMP_FORMAT)
    style_axis(ax_price, f"{ticker_symbol} ({interval} bars)  {first}  to  {last}\n"
                         f"Trend: {df['Trend'].iloc[-1]}  |  Generated: {generated}")
    ax_price.legend(loc='lower right', bbox_to_anchor=(1, 1), ncol=5, frameon=False, fontsize=8,
                    markerscale=max(1, 3 / dot ** 0.5))

    # Panel 2: MACD
    ax_macd.bar(x, df['MACD_Hist'], color=COLOR_MUTED, alpha=0.4, width=1, label='Histogram')
    ax_macd.plot(x, df['MACD'], color=COLOR_LINE_1, linewidth=1.5, label='MACD')
    ax_macd.plot(x, df['MACD_Signal'], color=COLOR_LINE_2, linewidth=1.5, label='Signal')
    ax_macd.axhline(0, color=COLOR_MUTED, linewidth=0.8)
    style_axis(ax_macd, 'MACD (12, 26, 9)')
    ax_macd.legend(loc='lower right', bbox_to_anchor=(1, 1), ncol=3, frameon=False, fontsize=8)

    # Panel 3: RSI
    ax_rsi.plot(x, df['RSI_14'], color=COLOR_LINE_1, linewidth=1.5, label='RSI 14')
    for level in (30, 50, 70):
        ax_rsi.axhline(level, color=COLOR_MUTED, linewidth=0.8, linestyle='--' if level != 50 else ':')
    ax_rsi.set_ylim(0, 100)
    style_axis(ax_rsi, 'RSI 14 (30 / 50 / 70)')

    # Panel 4: ADX and directional indicators
    ax_adx.plot(x, df['ADX_14'], color=COLOR_INK, linewidth=1.5, label='ADX 14')
    ax_adx.plot(x, df['Plus_DI'], color=COLOR_LINE_1, linewidth=1.2, label='+DI')
    ax_adx.plot(x, df['Minus_DI'], color=COLOR_LINE_2, linewidth=1.2, label='-DI')
    ax_adx.axhline(adx_threshold, color=COLOR_MUTED, linewidth=0.8, linestyle='--',
                   label=f'Trend threshold ({adx_threshold:g})')
    style_axis(ax_adx, 'ADX 14 (below threshold = sideways)')
    ax_adx.legend(loc='lower right', bbox_to_anchor=(1, 1), ncol=4, frameon=False, fontsize=8)

    # Panel 5: trend score colored by the per-bar call
    colors = df['Raw_Trend'].map({'Bullish': COLOR_BULLISH, 'Bearish': COLOR_BEARISH}).fillna(COLOR_SIDEWAYS)
    ax_score.bar(x, df['Score'], color=colors.to_numpy(), width=1)
    for level in (score_threshold, -score_threshold):
        ax_score.axhline(level, color=COLOR_MUTED, linewidth=0.8, linestyle='--')
    ax_score.set_ylim(-7.5, 7.5)
    handles = [plt.Rectangle((0, 0), 1, 1, color=c) for c in (COLOR_BULLISH, COLOR_BEARISH, COLOR_SIDEWAYS)]
    ax_score.legend(handles, ['Bullish', 'Bearish', 'Sideways'], loc='lower right', bbox_to_anchor=(1, 1),
                    ncol=3, frameon=False, fontsize=8)
    style_axis(ax_score, f'Trend score (sum of 7 votes, threshold +/-{score_threshold}; bars show the per-bar call)')
    return fig, axes

# --- Execution Example ---
if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Detect sideways, bullish or bearish trends using "
                                                 "ADX, SAR, MACD, SMA 50/200, EMA 9/20, VWAP and RSI.")
    parser.add_argument("tickers", nargs="*", default=["SPY"], help="Ticker symbols (default: SPY)")
    parser.add_argument("--interval", default="1d",
                        help="Bar size: 1m, 2m, 5m, 15m, 30m, 1h, 90m, 1d, 1wk (default: 1d)")
    parser.add_argument("--period", default=None,
                        help="yfinance history period (default: 2y for daily, 60d intraday, 7d for 1m)")
    parser.add_argument("--adx-threshold", type=float, default=20,
                        help="ADX below this value is treated as sideways (default: 20)")
    parser.add_argument("--score-threshold", type=int, default=3,
                        help="Votes needed for a bullish or bearish call (default: 3)")
    parser.add_argument("--confirm-bars", type=int, default=3,
                        help="Bars a new trend must hold before the label changes (default: 3)")
    parser.add_argument("--outdir", default=".", help="Directory for the CSV and PNG files (default: .)")
    parser.add_argument("--no-show", action="store_true", help="Save the chart without opening a window")
    args = parser.parse_args()

    if args.no_show:
        matplotlib.use("Agg")
    os.makedirs(args.outdir, exist_ok=True)

    intraday = args.interval in INTRADAY_INTERVALS
    period = args.period or ('7d' if args.interval == '1m' else '60d' if intraday else '2y')
    now = datetime.datetime.now()
    generated = now.strftime(TIMESTAMP_FORMAT)
    file_stamp = now.strftime('%Y%m%d_%H%M%S')
    print(f"Run started: {generated}")

    for ticker_symbol in args.tickers:
        print(f"Fetching data for {ticker_symbol}...")
        df = fetch_data(ticker_symbol, period, args.interval)
        if df.empty:
            print(f"No data returned for {ticker_symbol}.")
            continue
        df = classify_trend(calculate_indicators(df, intraday), args.adx_threshold, args.score_threshold,
                            args.confirm_bars)
        report(ticker_symbol, df)
        write_csv(ticker_symbol, df, args.outdir, file_stamp)
        plot_chart(ticker_symbol, df, args.outdir, not args.no_show, args.adx_threshold, args.score_threshold,
                   args.interval, intraday, generated, file_stamp)
