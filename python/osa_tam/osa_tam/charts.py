# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Charts. Uses the matplotlib object API (no pyplot), so nothing is shared between
tickers and no display is needed. Charts carry date and time stamps and no
reference to the market data provider.
"""

from __future__ import annotations

import os
import textwrap
from pathlib import Path

import numpy as np
import pandas as pd
from matplotlib.figure import Figure
from matplotlib.patches import Rectangle
from matplotlib.ticker import FuncFormatter, MaxNLocator

from .config import TIMESTAMP_FORMAT
from .forecast import future_index

# Indicator colors
COLOR_SAR_UP = "#0ca30c"      # green: SAR below price
COLOR_SAR_DOWN = "#d03b3b"    # red: SAR above price
COLOR_VWAP = "#e6b800"        # yellow (deep enough to read on white)
COLOR_SMA_200 = "#000000"     # black
COLOR_SMA_50 = "#1f5fd6"      # blue
COLOR_EMA_9 = "#8c8c8c"       # gray
COLOR_EMA_20 = "#b39ddb"      # light purple
COLOR_CLOSE = "#eb6834"       # orange, apart from every overlay
# Other chart colors
COLOR_INK = "#0b0b0b"
COLOR_MUTED = "#52514e"
COLOR_GRID = "#e5e4df"
COLOR_LINE_1 = "#2a78d6"
COLOR_LINE_2 = "#eb6834"
COLOR_BULLISH = "#0ca30c"
COLOR_BEARISH = "#d03b3b"
COLOR_SIDEWAYS = "#a3a29c"
COLOR_BUY = "#0ca30c"
COLOR_SELL = "#d03b3b"
COLOR_STOP = "#000000"
COLOR_PROJECTION = "#6250d6"
COLOR_FUTURE = "#f1f0ed"
COLOR_CATALYST = "#6250d6"
COLOR_EARNINGS = "#000000"
COLOR_MOVE = "#2a78d6"
COLOR_CALL_WALL = "#e87ba4"
COLOR_PUT_WALL = "#1baf7a"
COLOR_SQUEEZE = "#d98c00"
COLOR_CALLS = "#2a78d6"
COLOR_PUTS = "#eb6834"

DISCLAIMER = "Rules based estimate - not financial advice"


def save_figure(fig: Figure, path: Path, dpi: int = 110) -> Path:
    """Writes the PNG to a temporary file first so a reader never sees a half written chart."""
    tmp = path.with_name(path.name + '.tmp')
    fig.savefig(tmp, dpi=dpi, format='png')
    os.replace(tmp, path)
    return path


def _style(ax, title: str) -> None:
    ax.set_title(title, loc='left', fontsize=10, color=COLOR_INK)
    ax.grid(True, color=COLOR_GRID, linewidth=0.6)
    for side in ('top', 'right'):
        ax.spines[side].set_visible(False)


def _time_axis(ax, index: pd.DatetimeIndex, intraday: bool) -> None:
    fmt = '%Y-%m-%d\n%H:%M' if intraday else '%Y-%m-%d'

    def label(pos, _):
        i = int(round(pos))
        return index[i].strftime(fmt) if 0 <= i < len(index) else ''
    ax.xaxis.set_major_locator(MaxNLocator(nbins=12, integer=True))
    ax.xaxis.set_major_formatter(FuncFormatter(label))
    ax.tick_params(axis='x', labelsize=8)


def _shade(ax, x, df) -> None:
    for name, color in (('Bullish', COLOR_BULLISH), ('Bearish', COLOR_BEARISH)):
        ax.fill_between(x, 0, 1, where=(df['Trend'] == name).to_numpy(), transform=ax.get_xaxis_transform(),
                        color=color, alpha=0.07, linewidth=0, step='mid', label=f"{name} trend")


def _isnum(v) -> bool:
    return v is not None and isinstance(v, (int, float, np.floating)) and v == v


def plot_trend_chart(symbol: str, df: pd.DataFrame, f: dict, future: pd.DatetimeIndex, settings, generated: str,
                     path: Path, levels_extra=(), title_extra: str = '', catalysts: pd.DataFrame | None = None,
                     next_earnings=pd.NaT, options: dict | None = None) -> Path:
    """
    Five panels: price with SAR, VWAP, SMA 50/200, EMA 9/20, trend shading, forecast zone,
    projected path, price targets, catalysts, earnings and options implied move; then MACD,
    RSI, ADX/+DI/-DI and the trend score.
    """
    df = df.tail(settings.plot_bars)
    n = len(df)
    x = np.arange(n)
    fig = Figure(figsize=(15, 17))
    axes = fig.subplots(5, 1, sharex=True, gridspec_kw={'height_ratios': [4.2, 1.4, 1.2, 1.2, 1.2]})
    ax, ax_macd, ax_rsi, ax_adx, ax_score = axes

    pad = len(future) + max(int(n * 0.12), 10)   # room after the projection for target labels
    x_end = n - 1 + pad
    for a in axes:
        a.axvspan(n - 0.5, x_end, color=COLOR_FUTURE, zorder=0)

    # Panel 1: price and overlays
    _shade(ax, x, df)
    ax.plot(x, df['Close'], color=COLOR_CLOSE, linewidth=1.3, label='Close')
    ax.plot(x, df['SMA_200'], color=COLOR_SMA_200, linewidth=1.8, label='SMA 200')
    ax.plot(x, df['SMA_50'], color=COLOR_SMA_50, linewidth=1.6, label='SMA 50')
    ax.plot(x, df['EMA_20'], color=COLOR_EMA_20, linewidth=1.5, label='EMA 20')
    ax.plot(x, df['EMA_9'], color=COLOR_EMA_9, linewidth=1.2, label='EMA 9')
    ax.plot(x, df['VWAP'], color=COLOR_VWAP, linewidth=1.7, label='VWAP')
    up = (df['SAR_Trend'] == 1).to_numpy()
    dot = float(np.clip(3000 / max(n, 1), 0.5, 8))
    ax.scatter(x[up], df['PSAR'][up], s=dot, color=COLOR_SAR_UP, label='SAR (below price)', zorder=4)
    ax.scatter(x[~up], df['PSAR'][~up], s=dot, color=COLOR_SAR_DOWN, label='SAR (above price)', zorder=4)
    ax.set_ylabel('Price')

    if _isnum(f.get('Projected_Price_At_End')):
        bars = int(f['Expected_Remaining_Bars'])
        ax.plot([n - 1, n - 1 + bars], [f['Close'], f['Projected_Price_At_End']], color=COLOR_PROJECTION,
                linewidth=2, linestyle='--', label='Projected path')
        ax.scatter([n - 1 + bars], [f['Projected_Price_At_End']], color=COLOR_PROJECTION, s=30, zorder=5)

    # Price target lines over the future zone, labels pushed apart when they are too close
    levels = [(f'Sell T{i}', f.get(f'Sell_Target_{i}'), COLOR_SELL) for i in (1, 2, 3)] + \
             [(f'Buy T{i}', f.get(f'Buy_Target_{i}'), COLOR_BUY) for i in (1, 2, 3)] + \
             [('Stop', f.get('Stop'), COLOR_STOP)] + list(levels_extra)
    extra_names = {lv[0] for lv in levels_extra}
    levels = sorted([lv for lv in levels if _isnum(lv[1])], key=lambda lv: lv[1])
    ymin, ymax = ax.get_ylim()
    if levels:
        ymin, ymax = min([ymin] + [lv[1] for lv in levels]), max([ymax] + [lv[1] for lv in levels])
        ax.set_ylim(ymin, ymax)
    min_gap = (ymax - ymin) * 0.03
    label_y: list[float] = []
    for name, price, color in levels:
        style = ':' if name == 'Stop' else '-.' if name in extra_names else '--'
        ax.hlines(price, n - 1, x_end, colors=color, linestyles=style, linewidth=1.2)
        y = price if not label_y or price - label_y[-1] >= min_gap else label_y[-1] + min_gap
        label_y.append(y)
        ax.text(x_end, y, f"{name} {price:.2f} ", color=color, fontsize=8, va='center', ha='right',
                bbox=dict(boxstyle='square,pad=0.1', fc=COLOR_FUTURE, ec='none'))

    extended = df.index.append(future_index(df.index, pad, settings.interval, settings.intraday))
    _draw_catalysts(axes, df, extended, x_end, f, catalysts, next_earnings, options or {})

    bar_fmt = TIMESTAMP_FORMAT if settings.intraday else '%Y-%m-%d'
    first, last = df.index[0].strftime(bar_fmt), df.index[-1].strftime(bar_fmt)
    duration = ('not enough history to project' if not _isnum(f.get('Expected_Remaining_Bars'))
                else f"~{f['Expected_Remaining_Bars']:.0f} more bars (to {f['Expected_End']})")
    reason = textwrap.fill(f"ACTION: {f['Action']} - {f['Reason']}", width=110, subsequent_indent='    ')
    title = (f"{symbol} ({settings.interval} bars)  {first}  to  {last}  |  Generated: {generated}\n"
             f"{reason}\n{f['Trend']} for {f['Trend_Age_Bars']} bars, {duration}")
    if title_extra:
        title += "\n" + textwrap.fill(title_extra, width=110)
    # The legend sits in its own band between the title and the price panel
    _style(ax, title)
    ax.set_title(title, loc='left', fontsize=10, color=COLOR_INK, pad=44)
    ax.legend(loc='lower left', bbox_to_anchor=(0, 1.005), ncol=8, frameon=False, fontsize=8,
              markerscale=max(1, 3 / dot ** 0.5), columnspacing=1.2, handlelength=1.8)

    # Panel 2: MACD
    ax_macd.bar(x, df['MACD_Hist'], color=COLOR_MUTED, alpha=0.4, width=1, label='Histogram')
    ax_macd.plot(x, df['MACD'], color=COLOR_LINE_1, linewidth=1.5, label='MACD')
    ax_macd.plot(x, df['MACD_Signal'], color=COLOR_LINE_2, linewidth=1.5, label='Signal')
    ax_macd.axhline(0, color=COLOR_MUTED, linewidth=0.8)
    _style(ax_macd, 'MACD (12, 26, 9)')
    ax_macd.legend(loc='lower right', bbox_to_anchor=(1, 1), ncol=3, frameon=False, fontsize=8)

    # Panel 3: RSI
    ax_rsi.plot(x, df['RSI_14'], color=COLOR_LINE_1, linewidth=1.5, label='RSI 14')
    for level in (30, 50, 70):
        ax_rsi.axhline(level, color=COLOR_MUTED, linewidth=0.8, linestyle='--' if level != 50 else ':')
    ax_rsi.set_ylim(0, 100)
    _style(ax_rsi, 'RSI 14 (30 / 50 / 70)')

    # Panel 4: ADX and directional indicators
    ax_adx.plot(x, df['ADX_14'], color=COLOR_INK, linewidth=1.5, label='ADX 14')
    ax_adx.plot(x, df['Plus_DI'], color=COLOR_LINE_1, linewidth=1.2, label='+DI')
    ax_adx.plot(x, df['Minus_DI'], color=COLOR_LINE_2, linewidth=1.2, label='-DI')
    ax_adx.axhline(settings.adx_threshold, color=COLOR_MUTED, linewidth=0.8, linestyle='--',
                   label=f'Trend threshold ({settings.adx_threshold:g})')
    _style(ax_adx, 'ADX 14 (below threshold = sideways)')
    ax_adx.legend(loc='lower right', bbox_to_anchor=(1, 1), ncol=4, frameon=False, fontsize=8)

    # Panel 5: trend score colored by the per-bar call
    colors = df['Raw_Trend'].map({'Bullish': COLOR_BULLISH, 'Bearish': COLOR_BEARISH}).fillna(COLOR_SIDEWAYS)
    ax_score.bar(x, df['Score'], color=colors.to_numpy(), width=1)
    for level in (settings.score_threshold, -settings.score_threshold):
        ax_score.axhline(level, color=COLOR_MUTED, linewidth=0.8, linestyle='--')
    ax_score.set_ylim(-7.5, 7.5)
    handles = [Rectangle((0, 0), 1, 1, color=c) for c in (COLOR_BULLISH, COLOR_BEARISH, COLOR_SIDEWAYS)]
    ax_score.legend(handles, ['Bullish', 'Bearish', 'Sideways'], loc='lower right', bbox_to_anchor=(1, 1),
                    ncol=3, frameon=False, fontsize=8)
    _style(ax_score, f'Trend score (sum of 7 indicator votes, threshold +/-{settings.score_threshold})')

    _time_axis(ax_score, extended, settings.intraday)
    ax_score.set_xlim(-1, x_end + 1)
    fig.text(0.01, 0.003, f"{symbol}  |  Last bar: {last}  |  Generated: {generated}  |  {DISCLAIMER}",
             fontsize=8, color=COLOR_MUTED, ha='left', va='bottom')
    fig.tight_layout(rect=(0, 0.012, 1, 1))
    return save_figure(fig, path)


def _draw_catalysts(axes, df, extended, x_end, f, catalysts, next_earnings, options) -> None:
    """Catalyst markers, the upcoming earnings line and the options implied move cone."""
    ax = axes[0]
    n = len(df)
    if catalysts is not None and not catalysts.empty:
        past = catalysts[(catalysts['Type'] != 'Earnings (upcoming)') & (catalysts['Timestamp'] >= df.index[0])
                         & (catalysts['Timestamp'] <= df.index[-1] + pd.Timedelta(days=1))]
        y_low = ax.get_ylim()[0]
        last_x, stack = None, 0
        for _, c in past.iterrows():
            x = min(int(df.index.searchsorted(c['Timestamp'])), n - 1)
            stack = stack + 1 if last_x is not None and x - last_x <= max(n // 60, 2) else 0
            last_x = x
            ax.axvline(x, color=COLOR_CATALYST, linewidth=0.6, alpha=0.5)
            ax.scatter([x], [y_low], marker='^', s=60, color=COLOR_CATALYST, zorder=6, clip_on=False)
            ax.annotate(str(c['Number']), (x, y_low), xytext=(0, 8 + 9 * stack), textcoords='offset points',
                        ha='center', fontsize=7, color=COLOR_CATALYST)
        if len(past):
            ax.scatter([], [], marker='^', color=COLOR_CATALYST, label='Catalyst (numbered)')

    if next_earnings is not pd.NaT and next_earnings is not None:
        xe = int(extended.searchsorted(next_earnings))
        if n <= xe <= x_end:
            for a in axes:
                a.axvline(xe, color=COLOR_EARNINGS, linewidth=1, linestyle='--')
            ax.text(xe, ax.get_ylim()[1], f" Earnings {next_earnings:%Y-%m-%d}", fontsize=8,
                    color=COLOR_EARNINGS, va='top', rotation=90)

    move = options.get('Implied_Move', np.nan)
    if _isnum(move) and move > 0 and options.get('Implied_Move_Expiration'):
        exp = pd.Timestamp(options['Implied_Move_Expiration'])
        exp = exp.tz_localize(extended.tz) if extended.tz is not None else exp
        x_exp = max(int(extended.searchsorted(exp)), n)
        xs = np.linspace(n - 1, min(x_exp, x_end), 40)
        spread = move * np.sqrt((xs - (n - 1)) / max(x_exp - (n - 1), 1))
        ax.fill_between(xs, f['Close'] - spread, f['Close'] + spread, color=COLOR_MOVE, alpha=0.12, linewidth=0,
                        label=f"Options implied move +/-{move:.2f} by {options['Implied_Move_Expiration']}")


def plot_gamma_chart(symbol: str, by_strike: pd.DataFrame, price: float, gamma: dict, short: dict,
                     generated: str, as_of: str, path: Path) -> Path | None:
    """Open interest and gamma exposure by strike around the price."""
    if by_strike is None or by_strike.empty:
        return None
    near = by_strike[(by_strike['Strike'] >= price * 0.7) & (by_strike['Strike'] <= price * 1.3)]
    if near.empty:
        near = by_strike
    width = float(np.median(np.diff(near['Strike']))) * 0.8 if len(near) > 1 else 1.0

    fig = Figure(figsize=(14, 9))
    ax1, ax2 = fig.subplots(2, 1, sharex=True)
    ax1.bar(near['Strike'], near['Call_openInterest'], width=width, color=COLOR_CALLS, label='Call open interest')
    ax1.bar(near['Strike'], -near['Put_openInterest'], width=width, color=COLOR_PUTS, label='Put open interest')
    ax1.axhline(0, color=COLOR_MUTED, linewidth=0.8)
    ax1.set_ylabel('Open interest (puts below zero)')
    ax2.bar(near['Strike'], near['Net_GEX'] / 1e6, width=width,
            color=np.where(near['Net_GEX'] >= 0, COLOR_CALLS, COLOR_PUTS))
    ax2.axhline(0, color=COLOR_MUTED, linewidth=0.8)
    ax2.set_ylabel('Net gamma exposure, calls - puts\n($M per 1% move)')
    ax2.set_xlabel('Strike')
    for a in (ax1, ax2):
        a.axvline(price, color=COLOR_INK, linewidth=1.5, label=f'Price {price:.2f}')
        for level, color, name in ((gamma.get('Call_Wall'), COLOR_CALL_WALL, 'Call wall'),
                                   (gamma.get('Put_Wall'), COLOR_PUT_WALL, 'Put wall')):
            if _isnum(level):
                a.axvline(level, color=color, linewidth=1.5, linestyle='--', label=f'{name} {level:.2f}')
        a.grid(True, color=COLOR_GRID, linewidth=0.6)
        for side in ('top', 'right'):
            a.spines[side].set_visible(False)
    ax1.legend(loc='upper right', frameon=True, framealpha=0.9, edgecolor=COLOR_GRID, fontsize=8)

    if short.get('Short_Squeeze_Risk') == 'Unavailable':
        short_text = 'short interest unavailable'
    else:
        short_text = (f"short {short['Short_Percent_Of_Float']:.1%} of float, {short['Days_To_Cover']} days to cover, "
                      f"pattern: {short.get('Short_Interest_Pattern', '')}, short squeeze {short['Short_Squeeze_Risk']} "
                      f"({short['Short_Squeeze_Score']}/6)")
    ax1.set_title(f"{symbol} options positioning  |  Price as of {as_of}  |  Generated: {generated}\n"
                  f"Gamma squeeze {gamma.get('Gamma_Squeeze_Risk')} ({gamma.get('Gamma_Squeeze_Score')}/5), "
                  f"gamma {str(gamma.get('Gamma_Concentration', 'n/a')).lower()}\n{short_text}",
                  loc='left', fontsize=10, color=COLOR_INK)
    fig.text(0.01, 0.005, f"{symbol}  |  Generated: {generated}  |  {DISCLAIMER}", fontsize=8,
             color=COLOR_MUTED, ha='left', va='bottom')
    fig.tight_layout(rect=(0, 0.02, 1, 1))
    return save_figure(fig, path)
