# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Day trade charts (matplotlib object API, no pyplot, no display):
  daytrade_chart()   one pick's intraday price with VWAP and EMAs, the buy band, targets and stop,
                     the session high (peak) marker and the current price, and the learned
                     entry / peak / bounce time windows shaded on the time axis.
  summary_timeline() one row per pick across the trading day, coloured by intraday trend, with the
                     entry / peak / bounce windows marked - the whole top 10 at a glance.
  session_timeline() one session's own top list (pre-market, day or after hours) on that session's
                     hours only, with its learned buy / sell windows.

Charts are a rules based estimate from recent behaviour, not a prediction.
"""

from __future__ import annotations

import datetime
import os
from pathlib import Path

import numpy as np
import pandas as pd
from matplotlib.dates import DateFormatter
from matplotlib.figure import Figure
from matplotlib.font_manager import FontProperties
from matplotlib.textpath import TextPath
from matplotlib.transforms import offset_copy

from .indicators import calculate_indicators
from .intraday import buy_sell_windows

MARKET_TZ = 'America/New_York'
COLOR_INK = '#0b0b0b'
COLOR_MUTED = '#52514e'
COLOR_GRID = '#e5e4df'
COLOR_CLOSE = '#1f5fd6'
COLOR_VWAP = '#F5A623'   # design rule 11/04: the chart line colours
COLOR_EMA9 = '#9B9B9B'
COLOR_EMA20 = '#BD10E0'
COLOR_BUY = '#0ca30c'
COLOR_STOP = '#000000'
COLOR_TARGET = '#eb6834'
COLOR_CHASE = '#d03b3b'
COLOR_ENTRY_WIN = '#2a78d6'
COLOR_PEAK_WIN = '#eb6834'
COLOR_BOUNCE_WIN = '#6250d6'
COLOR_EXT_UP, COLOR_EXT_DOWN = '#0ca30c', '#d03b3b'   # extended-hours (pre-market / after hours) move
TREND_COLOR = {'Bullish': '#0ca30c', 'Bearish': '#d03b3b', 'Sideways': '#a3a29c', 'Warmup': '#cfcec9'}
DISCLAIMER = 'Rules based estimate - not financial advice'
# Under the legend of the timelines: what a window bar's length means
WINDOW_NOTE = ('Bar length = how consistent the timing is: each bar spans the middle half of the times that low or '
               'high came on recent days.\nShort = it comes at about the same time most days; long = the time varies, '
               'so lean on the price levels more than the clock.')
OPEN_MIN, CLOSE_MIN = 9 * 60 + 30, 16 * 60          # regular session (marked on the summary timeline)
# Summary-timeline x-axis span: 4:00 AM - 8:00 PM, covering the extended SIP run window (pre-market
# through after hours). Widen these if the SIP cron window changes.
CHART_START_MIN, CHART_END_MIN = 4 * 60, 20 * 60
# Minimum horizontal gap (minutes) between the buy and sell labels on the summary timeline; when the
# two windows are closer than this, the labels are fanned apart so the words and prices stay legible.
LABEL_MIN_SEP = 58
# The learned windows overlap (they are inter-quartile ranges of the low / high times), so on the summary
# timeline each gets its own thin lane of the row - entry on top, peak in the middle, bounce below - and
# a later window never hides an earlier one (or the window a buy / sell arrow points at).
WINDOW_LANES = (('Entry_Window_Min', COLOR_ENTRY_WIN, 1), ('Peak_Window_Min', COLOR_PEAK_WIN, 0),
                ('Bounce_Window_Min', COLOR_BOUNCE_WIN, -1))
LANE_PT, LANE_STEP_PT = 3.4, 3.8    # lane line width and the distance between lane centres (points)
ROW_PT = 12                         # the row's whole track (points): the three lanes and a little margin
# A pre-market / after-hours bar carries its move label inside it when the label fits (measured, see
# _text_width) clear of the 'now' dot; else the label goes before the bar or past the dot
EXT_GAP = 6          # minutes left clear between the pre-market bar and the 9:30 open
NOW_CLEAR = 34       # a buy / sell label (about 60 min wide) this close to the 'now' line is moved off it (minutes)
# White backing behind the buy / sell labels so the 'now' line and the bars never run through the text
LABEL_BOX = dict(boxstyle='round,pad=0.12', facecolor='white', edgecolor='none', alpha=0.9)


AXES_IN = 9.6 * (0.97 - 0.1)    # a timeline's plot width (inches): figure width x the subplots_adjust span
# Under a timeline's plot (inches): tick labels, the legend, WINDOW_NOTE and the disclaimer, which are
# stacked one under the other (_legend_and_notes) so no gap opens up whatever the row count
BOTTOM_IN = 1.3


def _frame(n: int) -> tuple[float, float, float]:
    """Figure height (inches) and the plot's bottom / top fractions for an n-row timeline."""
    base = 1.9 + 0.66 * n
    top_in = 0.14 * base
    plot_in = base * (0.74 - 0.9 / (n + 2))
    height = top_in + plot_in + BOTTOM_IN
    return height, BOTTOM_IN / height, 1 - top_in / height


def _text_width(text: str, xspan: float, fontsize: float = 6.5, bold: bool = False, italic: bool = False) -> float:
    """Width of a one-line label in x data units on a timeline whose x axis spans xspan."""
    prop = FontProperties(size=fontsize, weight='bold' if bold else 'normal', style='italic' if italic else 'normal')
    return TextPath((0, 0), text, prop=prop).get_extents().width * xspan / (AXES_IN * 72)


def _legend_and_notes(fig: Figure, ax, handles: list, ncol: int, note_text: str = None) -> None:
    """The legend just under the tick labels, WINDOW_NOTE (or note_text) right under the legend and the
    disclaimer under that, each placed from the one above it."""
    legend = ax.legend(handles=handles, loc='upper center', bbox_to_anchor=(0.5, 0),
                       bbox_transform=offset_copy(ax.transAxes, fig=fig, y=-18, units='points'), ncol=ncol,
                       fontsize=7, frameon=False, handlelength=1.5, handletextpad=0.9, columnspacing=2.6)
    note = ax.annotate(note_text or WINDOW_NOTE, xy=(0.5, 0), xycoords=legend, xytext=(0, -2), textcoords='offset points',
                       ha='center', va='top', fontsize=7, linespacing=1.3, color=COLOR_MUTED, annotation_clip=False)
    ax.annotate(DISCLAIMER, xy=(1.0, 0), xycoords=(ax.transAxes, note), xytext=(0, -6),
                textcoords='offset points', ha='right', va='top', fontsize=7, color=COLOR_MUTED,
                annotation_clip=False)


def save_figure(fig: Figure, path: Path, dpi: int = 110) -> Path:
    """Writes the PNG to a temporary file first so a reader never sees a half written chart."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + '.tmp')
    fig.savefig(tmp, dpi=dpi, format='png', bbox_inches='tight')
    os.replace(tmp, path)
    return path


def _naive_market(bars: pd.DataFrame) -> pd.DataFrame:
    """Index in US Eastern, tz dropped, for plotting without tz surprises."""
    idx = bars.index
    idx = idx.tz_localize(MARKET_TZ) if idx.tz is None else idx.tz_convert(MARKET_TZ)
    return bars.set_axis(idx.tz_localize(None))


def _at(day: pd.Timestamp, minute) -> pd.Timestamp | None:
    if minute is None or (isinstance(minute, float) and np.isnan(minute)):
        return None
    return day + pd.Timedelta(minutes=int(round(minute)))


def _num(v):
    try:
        f = float(v)
        return None if f != f else f
    except (TypeError, ValueError):
        return None


def daytrade_chart(row: dict, session: pd.DataFrame, path: Path, dpi: int = 110) -> Path | None:
    """One pick's intraday chart. `session` is today's 5 minute bars (regular + extended)."""
    if session is None or session.empty:
        return None
    df = calculate_indicators(_naive_market(session), intraday=True)
    day = df.index[0].normalize()
    fig = Figure(figsize=(9, 5.2))
    ax = fig.add_subplot(111)
    ax.plot(df.index, df['Close'], color=COLOR_CLOSE, linewidth=1.5, label='Price', zorder=5)
    ax.plot(df.index, df['VWAP'], color=COLOR_VWAP, linewidth=1.2, label='VWAP', zorder=4)
    ax.plot(df.index, df['EMA_9'], color=COLOR_EMA9, linewidth=1.0, label='EMA 9', zorder=3)
    ax.plot(df.index, df['EMA_20'], color=COLOR_EMA20, linewidth=1.0, label='EMA 20', zorder=3)
    # Parabolic SAR (indicators.calculate_psar: 0.02 step, 0.2 max): green dots under the price in an uptrend, red
    # over it in a downtrend (design rule 2026-11-04: "include SAR data"); the C++ chart draws the same
    if 'PSAR' in df and 'SAR_Trend' in df:
        up, down = df['SAR_Trend'] > 0, df['SAR_Trend'] < 0
        ax.scatter(df.index[up], df['PSAR'][up], s=6, color=COLOR_BUY, zorder=3.5, label='SAR up')
        ax.scatter(df.index[down], df['PSAR'][down], s=6, color=COLOR_CHASE, zorder=3.5, label='SAR down')

    levels = [('Buy_Start', COLOR_BUY, '-', 'Buy'), ('Add_Price', COLOR_BUY, ':', 'Add'),
              ('Stop_Exit', COLOR_STOP, '-', 'Stop'), ('Chase_Line', COLOR_CHASE, '--', 'Chase line'),
              ('Sell_Target_1', COLOR_TARGET, '--', 'Sell T1'), ('Sell_Target_4', COLOR_TARGET, ':', 'Peak T4')]
    for key, color, ls, label in levels:
        v = _num(row.get(key))
        if v is not None:
            ax.axhline(v, color=color, linewidth=1.0, linestyle=ls, alpha=0.8)
            ax.text(df.index[-1], v, f' {label} {v:.2f}', color=color, fontsize=7, va='center', ha='left')

    bs = buy_sell_windows(row)
    sell_w = bs['Sell_Window_Min']
    for key, color, base in (('Entry_Window_Min', COLOR_ENTRY_WIN, 'buy (low)'),
                             ('Peak_Window_Min', COLOR_PEAK_WIN, 'peak (high)'),
                             ('Bounce_Window_Min', COLOR_BOUNCE_WIN, 'bounce')):
        rng = row.get(key) or (np.nan, np.nan)
        a, b = _num(rng[0]), _num(rng[1])
        start, end = _at(day, rng[0]), _at(day, rng[1])
        if start is not None and end is not None and end >= start:
            # the high window that actually follows the low is the sell; the morning peak of a fade is not
            label = f'sell ({base.split()[0]})' if key != 'Entry_Window_Min' and sell_w and (a, b) == sell_w else base
            ax.axvspan(start, end, color=color, alpha=0.10, zorder=1)
            ax.text(start, ax.get_ylim()[1], label, color=color, fontsize=7, va='top', ha='left')

    peak_i = int(np.argmax(df['High'].to_numpy()))
    ax.scatter([df.index[peak_i]], [df['High'].iloc[peak_i]], color=COLOR_PEAK_WIN, s=28, zorder=6, label='Session high')
    ax.scatter([df.index[-1]], [df['Close'].iloc[-1]], color=COLOR_CLOSE, s=28, zorder=6, edgecolor='white')

    state = row.get('Entry_State') or ''
    trend = row.get('Intraday_Trend') or ''
    broke = ' - peak broken' if row.get('Peak_Broken') else ''
    src = row.get('Bars_Source') or ''
    ax.set_title(f"{row.get('Ticker', '')} intraday - {state}; {trend}{broke}", loc='left', fontsize=11, color=COLOR_INK)
    if 'extrapolated' in src:
        ax.text(0.0, 1.015, 'OHLC estimated from 5-min intraday snapshots', transform=ax.transAxes,
                fontsize=7.5, color=COLOR_CHASE, ha='left', va='bottom')
    elif src and src not in ('yahoo', 'alpaca_sip'):
        ax.text(0.0, 1.015, 'backup data feed', transform=ax.transAxes, fontsize=7.5, color=COLOR_MUTED, ha='left', va='bottom')
    ax.grid(True, color=COLOR_GRID, linewidth=0.6)
    for side in ('top', 'right'):
        ax.spines[side].set_visible(False)
    ax.xaxis.set_major_formatter(DateFormatter('%H:%M'))
    ax.legend(loc='upper left', fontsize=7, ncol=3, framealpha=0.85)
    ax.set_ylabel('Price')
    fig.text(0.99, 0.01, DISCLAIMER, ha='right', va='bottom', fontsize=7, color=COLOR_MUTED)
    return save_figure(fig, path, dpi)


def _session_date(rows: list[dict], now: datetime.datetime):
    """The session the chart is for, from the picks' Session_Day, else today in market time."""
    for r in rows:
        day = r.get('Session_Day')
        if day:
            try:
                return pd.Timestamp(day).date()
            except Exception:
                pass
    try:
        local = pd.Timestamp(now)
        local = local.tz_localize(MARKET_TZ) if local.tzinfo is None else local.tz_convert(MARKET_TZ)
        return local.date()
    except Exception:
        return None


def summary_timeline(rows: list[dict], path: Path, now: datetime.datetime, dpi: int = 110) -> Path | None:
    """One row per pick across the trading day, coloured by trend, windows marked."""
    rows = [r for r in rows if r]
    if not rows:
        return None
    n = len(rows)
    height, bottom, top = _frame(n)
    fig = Figure(figsize=(9.6, height))
    ax = fig.add_subplot(111)
    y_lo, y_hi = -0.95, n - 0.4
    unit_pt = height * (top - bottom) * 72 / (y_hi - y_lo)      # points per row (y data unit)
    lane_step, half_row = LANE_STEP_PT / unit_pt, ROW_PT / 2 / unit_pt
    now_min = None
    try:
        local = pd.Timestamp(now)
        local = local.tz_localize(MARKET_TZ) if local.tzinfo is None else local.tz_convert(MARKET_TZ)
        now_min = local.hour * 60 + local.minute
    except Exception:
        pass

    def _center(w):
        return (w[0] + w[1]) / 2 if w else None

    xspan = (CHART_END_MIN + 150) - (CHART_START_MIN - 112)     # the x axis span (set_xlim below)

    for y, r in enumerate(reversed(rows)):
        trend = r.get('Intraday_Trend') or 'Sideways'
        ax.plot([CHART_START_MIN, CHART_END_MIN], [y, y], color='#eeeeea', linewidth=ROW_PT, solid_capstyle='butt', zorder=1)
        # Today's extended-hours trading so far (pre-market 4:00-9:30, after hours 16:00-20:00): a bar
        # over the time it traded, green when up from the last close and red when down, labelled with the
        # move. Context only: the buy and sell points are always in the regular session.
        spans = _extended_spans(r, now)
        for label, shown, x, ha in (('pre', now_min is not None and now_min >= CHART_START_MIN + 30,
                                     OPEN_MIN - EXT_GAP - 4, 'right'),
                                    ('after', now_min is not None and now_min >= CLOSE_MIN + 10, CLOSE_MIN + 14, 'left')):
            if shown and not any(sp[3] == label for sp in spans):
                # no extended-hours bars for this pick yet (no trades, or a feed without them): say so
                # instead of leaving the row blank
                ax.text(x, y, f'{label}: no data', ha=ha, va='center', fontsize=6.5, style='italic',
                        color=COLOR_MUTED, zorder=3)
        for a, b, move, label in spans:
            color = COLOR_EXT_UP if move is None or move >= 0 else COLOR_EXT_DOWN
            if label == 'pre':          # stop short of 9:30, so the bar never runs into the session windows
                b = min(b, OPEN_MIN - EXT_GAP)
            b = max(b, a + 5)
            ax.plot([a, b], [y, y], color=color, linewidth=ROW_PT - 2, solid_capstyle='butt', zorder=2, alpha=0.85)
            if move is not None:
                # On the row itself, never above it (where the row above hangs its buy / sell labels):
                # inside a long enough bar in white, else in the empty time just before it
                # (measured, so a short bar or the 'now' dot at its end never cuts the label off)
                text = f'{label} {move:+.1%}'
                wide = _text_width(text, xspan, bold=True) + 8
                dot_on_bar = now_min is not None and a - 10 <= now_min <= b + 10
                room = (min(b, now_min - 10) if dot_on_bar else b) - a
                if room >= wide:
                    ax.text(a + 4, y, text, ha='left', va='center', fontsize=6.5, fontweight='bold',
                            color='white', zorder=3)
                elif label == 'pre' and a - CHART_START_MIN >= wide:
                    ax.text(a - 4, y, text, ha='right', va='center', fontsize=6.5, fontweight='bold',
                            color=color, zorder=3)
                else:   # after the bar, clear of the 'now' dot that usually sits at its end
                    x = b + 4 if now_min is None or not (b - 10 <= now_min <= b + wide) else now_min + 10
                    ax.text(x, y, text, ha='left', va='center', fontsize=6.5, fontweight='bold',
                            color=color, zorder=3, bbox=LABEL_BOX)
        for key, color, lane in WINDOW_LANES:
            w = _session_window(r.get(key))
            if w is not None:
                ax.plot([w[0], max(w[1], w[0] + 3)], [y + lane * lane_step] * 2, color=color, linewidth=LANE_PT,
                        solid_capstyle='butt', zorder=2)
        # "buy" under the low (entry) window, "sell" under the first high AFTER it (peak, or the bounce
        # for a gap-and-fade) so the arrows always read buy -> sell left to right. Both are regular-session
        # times (the windows come from 9:30-16:00 bars). Each arrow points at its own window's centre;
        # when the two are close the labels are fanned apart, never merged.
        bs = buy_sell_windows(r)
        buy_w, sell_w = _session_window(bs['Buy_Window_Min']), _session_window(bs['Sell_Window_Min'])
        buy_c, sell_c = _center(buy_w), _center(sell_w)
        sell_color = COLOR_BOUNCE_WIN if bs['Sell_Is_Bounce'] else COLOR_PEAK_WIN
        buy_p, sell_p = _num(r.get('Buy_Start')), _num(r.get('Sell_Target_1'))
        buy_x, sell_x = _label_xs(buy_c, sell_c, now_min)
        for c, x, word, price, color in ((buy_c, buy_x, 'buy', buy_p, COLOR_ENTRY_WIN),
                                         (sell_c, sell_x, 'sell', sell_p, sell_color)):
            if c is None:
                continue
            ax.annotate(word if price is None else f'{word}\n{price:.2f}', xy=(c, y - half_row),
                        xytext=(x, y - 0.40), ha='center', va='top', fontsize=6.5, linespacing=1.1,
                        color=color, bbox=LABEL_BOX, zorder=5,
                        arrowprops=dict(arrowstyle='-|>', color=color, lw=0.8, shrinkA=0, shrinkB=0))
        if now_min is not None:
            ax.scatter([now_min], [y], color=TREND_COLOR.get(trend, '#a3a29c'), s=40, zorder=4, edgecolor='white')
        # rank right-aligned, ticker left-aligned: a tidy two-part left column (numbers line up, so do tickers)
        ax.text(CHART_START_MIN - 78, y, f"{r.get('DT_Rank', '')}.", ha='right', va='center', fontsize=8, color=COLOR_INK)
        ax.text(CHART_START_MIN - 72, y, f"{r.get('Ticker', '')}", ha='left', va='center', fontsize=8, color=COLOR_INK)
        ax.text(CHART_END_MIN + 52, y, f"{r.get('Entry_State', '')}", ha='left', va='center', fontsize=7, color=COLOR_MUTED)

    for m in (OPEN_MIN, CLOSE_MIN):
        ax.axvline(m, color='#cfcec9', linewidth=0.8, linestyle='--', zorder=0)
    if now_min is not None:
        ax.axvline(now_min, color=COLOR_INK, linewidth=0.8, zorder=0)
    ax.set_xlim(CHART_START_MIN - 112, CHART_END_MIN + 150)
    ax.set_ylim(y_lo, y_hi)
    ticks = list(range(CHART_START_MIN, CHART_END_MIN + 60, 60))
    ax.set_xticks(ticks)
    ax.set_xticklabels([f"{(t // 60 - 1) % 12 + 1}{'a' if t < 720 else 'p'}" for t in ticks], fontsize=6.5)
    ax.set_yticks([])
    for side in ('top', 'right', 'left'):
        ax.spines[side].set_visible(False)
    day = _session_date(rows, now)
    when = f" - {pd.Timestamp(day):%a %b %-d, %Y}" if day is not None else ''
    # Title above the two-line subtitle, offset in points so it clears it whatever the row count
    head = offset_copy(ax.transAxes, fig=fig, y=27, units='points')
    ax.text(0.0, 1.0, f'Day trade top {n}{when}', transform=head, fontsize=11.5,
            fontweight='bold', color=COLOR_INK, ha='left', va='bottom')
    # The time of the data, right-aligned on the title line, so a stale chart is obvious at a glance
    try:
        local = pd.Timestamp(now)
        local = local.tz_localize(MARKET_TZ) if local.tzinfo is None else local.tz_convert(MARKET_TZ)
        stamp = f"Data as of {local:%-I:%M %p} ET, {local:%a %b %-d}"
    except Exception:
        stamp = ''
    if stamp:
        ax.text(1.0, 1.0, stamp, transform=head, fontsize=9, fontweight='bold', color=COLOR_INK,
                ha='right', va='bottom')
    ax.text(0.0, 1.0, 'Buy and sell in the regular session only (9:30a-4p): buy the dip in the entry (low) window, '
            'sell the first high after it (the peak, or the bounce for a gap-and-fade).\nPre-market / after hours '
            'bars are context only. The dot is the price now, coloured by intraday trend.',
            transform=offset_copy(ax.transAxes, fig=fig, y=3, units='points'), fontsize=7.5, linespacing=1.3,
            color=COLOR_MUTED, ha='left', va='bottom')
    # Legend below the plot (clear of the right-hand state labels): windows + the trend-coloured "now" dot
    handles = [plt_line(COLOR_EXT_UP, 'pre-market / after hours: up'),
               plt_line(COLOR_EXT_DOWN, 'pre-market / after hours: down'),
               plt_line(COLOR_ENTRY_WIN, 'entry (low) = buy'), plt_line(COLOR_PEAK_WIN, 'peak (session high)'),
               plt_line(COLOR_BOUNCE_WIN, 'bounce (2nd high)'),
               plt_dot(TREND_COLOR['Bullish'], 'now: trend up'), plt_dot(TREND_COLOR['Bearish'], 'now: trend down'),
               plt_dot(TREND_COLOR['Sideways'], 'now: sideways (gray)')]
    _legend_and_notes(fig, ax, handles, ncol=4)
    fig.subplots_adjust(bottom=bottom, top=top, left=0.1, right=0.97)
    return save_figure(fig, path, dpi)


# The per-session charts (session_timeline): each list's session only, zoomed, so the labels have room
SESSION_CHART = {
    'pre': {'span': (4 * 60, OPEN_MIN), 'title': 'Pre-market top', 'move': 'PM_Change',
            'note': 'Pre-market (4:00-9:30a): buy the dip in the usual pre-market low window, sell into the high '
                    'that usually follows it.\nThin trading: limit orders only. Levels and times come from each '
                    "stock's own pre-market bars."},
    'regular': {'span': (OPEN_MIN, CLOSE_MIN), 'title': 'Day top', 'move': 'Change',
                'note': 'Regular session (9:30a-4p): buy the dip in the entry (low) window, sell the first high '
                        'after it (the peak, or the bounce for a gap-and-fade).\nThe dot is the price now, '
                        'coloured by intraday trend.'},
    'post': {'span': (CLOSE_MIN, 20 * 60), 'title': 'After-hours top', 'move': 'AH_Change',
             'note': 'After hours (4p-8p): buy the dip in the usual after-hours low window, sell into the high '
                     'that usually follows it.\nThin trading: limit orders only. Levels and times come from each '
                     "stock's own after-hours bars."},
    # 20:00-04:00 across midnight: minutes past midnight run on from 24:00 (1440+), so 'span' ends at 28:00
    'night': {'span': (20 * 60, 28 * 60), 'title': 'Overnight top', 'move': 'Session_Move', 'wrap': True,
              'note': 'Overnight (8p-4a): only stocks with an overnight session at the broker. Very thin trading: '
                      'limit orders only, size small.\nNo learned windows overnight, so each bar is a price ladder '
                      '(its own scale): stop, buy and Target 1. The dot is the price now, coloured by its move since 8p.'},
}
NIGHT_LADDER_NOTE = ('Each bar runs from its lowest to its highest price (stop, buy, Target 1 and the price now), '
                     'so the bars do not share a scale.\nA level is a limit price for the overnight session, '
                     'not a time.')
NIGHT_LEVELS = (('Stop_Exit', 'stop', COLOR_CHASE), ('Buy_Start', 'buy', COLOR_ENTRY_WIN),
                ('Sell_Target_1', 'T1', COLOR_PEAK_WIN))


def _night_ladder(ax, r: dict, y: float, lo: float, hi: float, half_row: float, sep: float, trend: str) -> bool:
    """An overnight row drawn as a price ladder on its own scale (there are no learned windows to put on a time
    axis): the stop, buy and Target 1 as ticks on the bar with labelled arrows below, and the 'now' dot at the
    night's last price. Returns the row's price scale and levels in data units for the chart's click map (None,
    nothing drawn, when a level is missing)."""
    levels = [(_num(r.get(key)), word, color) for key, word, color in NIGHT_LEVELS]
    if any(p is None for p, _w, _c in levels):
        return None
    last = _num(r.get('Night_Last'))
    prices = [p for p, _w, _c in levels] + ([last] if last is not None else [])
    p_lo, p_hi = min(prices), max(prices)
    if p_hi <= p_lo:
        return None
    margin = 0.08 * (hi - lo)
    x_of = lambda p: lo + margin + (p - p_lo) / (p_hi - p_lo) * (hi - lo - 2 * margin)
    xs = [x_of(p) for p, _w, _c in levels]
    ax.plot([min(xs), max(xs)], [y, y], color='#c9c8c2', linewidth=2, solid_capstyle='butt', zorder=2)
    # labels in price order, at least sep apart and inside the bar; the arrows still point at the true prices
    order = sorted(range(len(levels)), key=lambda i: xs[i])
    lx = [xs[i] for i in order]
    for j in range(1, len(lx)):
        lx[j] = max(lx[j], lx[j - 1] + sep)
    over = lx[-1] - (hi - sep / 2.5)
    if over > 0:
        lx = [x - over for x in lx]
    for j in range(len(lx) - 2, -1, -1):
        lx[j] = min(lx[j], lx[j + 1] - sep)
    for j, i in enumerate(order):
        p, word, color = levels[i]
        ax.plot([xs[i]] * 2, [y - half_row, y + half_row], color=color, linewidth=2.2, zorder=3)
        ax.annotate(f'{word}\n{p:.2f}', xy=(xs[i], y - half_row), xytext=(lx[j], y - 0.40), ha='center',
                    va='top', fontsize=6.5, linespacing=1.1, color=color, bbox=LABEL_BOX, zorder=5,
                    arrowprops=dict(arrowstyle='-|>', color=color, lw=0.8, shrinkA=0, shrinkB=0))
    if last is not None:
        ax.scatter([x_of(last)], [y], color=TREND_COLOR.get(trend, '#a3a29c'), s=40, zorder=4, edgecolor='white')
    return {'scale': (x_of(p_lo), p_lo, x_of(p_hi), p_hi),
            'levels': [(word, p, x) for (p, word, _c), x in zip(levels, xs)]}


def _row_text(ax, r: dict, y: float, lo: float, hi: float, spec: dict) -> None:
    """A session chart row's rank and ticker at the left and its move and entry state at the right."""
    ax.text(lo - 0.081 * (hi - lo), y, f"{r.get('DT_Rank', '')}.", ha='right', va='center', fontsize=8,
            color=COLOR_INK)
    ax.text(lo - 0.075 * (hi - lo), y, f"{r.get('Ticker', '')}", ha='left', va='center', fontsize=8,
            color=COLOR_INK)
    move = _num(r.get(spec['move']))
    right = (f"{move:+.1%}  " if move is not None else '') + str(r.get('Entry_State') or '')
    ax.text(hi + 0.03 * (hi - lo), y, right, ha='left', va='center', fontsize=7, color=COLOR_MUTED)


def session_timeline(rows: list[dict], path: Path, now: datetime.datetime, phase: str,
                     dpi: int = 110) -> Path | None:
    """
    One session's top list (phase 'pre', 'regular' or 'post') on that session's hours only: one row per
    pick with its learned buy (low) and sell (high) windows, labelled with the buy and Target 1 prices,
    the session move and the live entry state at the right, and the 'now' dot. The full-day
    summary_timeline squeezes 16 hours into one chart; zoomed to one session the labels stay apart.
    """
    rows = [r for r in rows if r]
    if not rows or phase not in SESSION_CHART:
        return None
    spec = SESSION_CHART[phase]
    lo, hi = spec['span']
    k = (hi - lo) / (CHART_END_MIN - CHART_START_MIN)       # this chart's minutes per full-day minute
    sep, clear = LABEL_MIN_SEP * k * 1.6, NOW_CLEAR * k * 1.6
    n = len(rows)
    height, bottom, top = _frame(n)
    fig = Figure(figsize=(9.6, height))
    ax = fig.add_subplot(111)
    y_lo, y_hi = -0.95, n - 0.4
    unit_pt = height * (top - bottom) * 72 / (y_hi - y_lo)
    lane_step, half_row = LANE_STEP_PT / unit_pt, ROW_PT / 2 / unit_pt
    now_min = None
    try:
        local = pd.Timestamp(now)
        local = local.tz_localize(MARKET_TZ) if local.tzinfo is None else local.tz_convert(MARKET_TZ)
        now_min = local.hour * 60 + local.minute
        if spec.get('wrap') and now_min < lo:
            now_min += 24 * 60
    except Exception:
        pass
    in_session = now_min is not None and lo <= now_min <= hi
    xspan = (hi - lo) * (1 + 0.117 + 0.16)      # the x axis span (set_xlim below)
    pad = 10 * xspan / (AXES_IN * 72)           # 10 points, clear of the 'now' dot
    if phase == 'regular':
        lanes = WINDOW_LANES
    elif phase == 'night':
        lanes = ()
    else:
        pre = 'PM' if phase == 'pre' else 'AH'
        lanes = ((f'{pre}_Buy_Window_Min', COLOR_ENTRY_WIN, 1), (f'{pre}_Sell_Window_Min', COLOR_PEAK_WIN, 0))

    ladders = 0
    clicks = []                                 # the click map: each row's band, price scale and levels
    for y, r in enumerate(reversed(rows)):
        trend = r.get('Intraday_Trend') or 'Sideways'
        ax.plot([lo, hi], [y, y], color='#eeeeea', linewidth=ROW_PT, solid_capstyle='butt', zorder=1)
        ladder = _night_ladder(ax, r, y, lo, hi, half_row, sep, trend) if phase == 'night' else None
        if ladder:
            ladders += 1
            clicks.append({'ticker': r.get('Ticker', ''), 'y': y, **ladder})
            _row_text(ax, r, y, lo, hi, spec)
            continue
        for key, color, lane in lanes:
            w = _session_window(r.get(key), lo, hi)
            if w is not None:
                ax.plot([w[0], max(w[1], w[0] + 3 * k)], [y + lane * lane_step] * 2, color=color,
                        linewidth=LANE_PT, solid_capstyle='butt', zorder=2)
        bs = buy_sell_windows(r)
        buy_w, sell_w = _session_window(bs['Buy_Window_Min'], lo, hi), _session_window(bs['Sell_Window_Min'], lo, hi)
        buy_c = (buy_w[0] + buy_w[1]) / 2 if buy_w else None
        sell_c = (sell_w[0] + sell_w[1]) / 2 if sell_w else None
        sell_color = COLOR_BOUNCE_WIN if bs['Sell_Is_Bounce'] else COLOR_PEAK_WIN
        buy_p, sell_p = _num(r.get('Buy_Start')), _num(r.get('Sell_Target_1'))
        buy_x, sell_x = _label_xs(buy_c, sell_c, now_min if in_session else None, sep, clear, lo)
        clicks.append({'ticker': r.get('Ticker', ''), 'y': y, 'scale': None,
                       'levels': [(w, p, c) for w, p, c in (('buy', buy_p, buy_c), ('T1', sell_p, sell_c))
                                  if p is not None and c is not None]})
        for c, x, word, price, color in ((buy_c, buy_x, 'buy', buy_p, COLOR_ENTRY_WIN),
                                         (sell_c, sell_x, 'sell', sell_p, sell_color)):
            if c is None:
                continue
            x = min(max(x, lo + sep / 2.5), hi - sep / 2.5)      # keep the label inside the session
            ax.annotate(word if price is None else f'{word}\n{price:.2f}', xy=(c, y - half_row),
                        xytext=(x, y - 0.40), ha='center', va='top', fontsize=6.5, linespacing=1.1,
                        color=color, bbox=LABEL_BOX, zorder=5,
                        arrowprops=dict(arrowstyle='-|>', color=color, lw=0.8, shrinkA=0, shrinkB=0))
        if buy_c is None and sell_c is None:
            # centred, unless the 'now' line and dot would run through it: then beside them
            text = 'no learned window: trade the levels only'
            half = _text_width(text, xspan, italic=True) / 2
            x, ha = (lo + hi) / 2, 'center'
            if in_session and abs(now_min - x) < half + pad:
                x, ha = ((now_min + pad, 'left') if hi - now_min - pad >= 2 * half or now_min - lo < hi - now_min
                         else (now_min - pad, 'right'))
            ax.text(x, y, text, ha=ha, va='center', fontsize=6.5, style='italic', color=COLOR_MUTED,
                    zorder=3, bbox=LABEL_BOX)
        if in_session:
            ax.scatter([now_min], [y], color=TREND_COLOR.get(trend, '#a3a29c'), s=40, zorder=4, edgecolor='white')
        _row_text(ax, r, y, lo, hi, spec)

    if in_session and not ladders:
        ax.axvline(now_min, color=COLOR_INK, linewidth=0.8, zorder=0)
    ax.set_xlim(lo - 0.117 * (hi - lo), hi + 0.16 * (hi - lo))
    ax.set_ylim(y_lo, y_hi)
    step = 30 if hi - lo <= 400 else 60
    ticks = list(range(lo - lo % step + (step if lo % step else 0), hi + 1, step))
    if lo not in ticks:
        ticks = [lo] + ticks
    if ladders:
        # every overnight bar has its own price scale: no shared time axis
        ax.set_xticks([])
        ax.spines['bottom'].set_visible(False)
    else:
        ax.set_xticks(ticks)
        ax.set_xticklabels([f"{(t % 1440 // 60 - 1) % 12 + 1}:{t % 60:02d}{'a' if t % 1440 < 720 else 'p'}"
                            for t in ticks],
                           fontsize=6.5)
    ax.set_yticks([])
    for side in ('top', 'right', 'left'):
        ax.spines[side].set_visible(False)
    day = _session_date(rows, now)
    when = f" - {pd.Timestamp(day):%a %b %-d, %Y}" if day is not None else ''
    head = offset_copy(ax.transAxes, fig=fig, y=27, units='points')
    ax.text(0.0, 1.0, f"{spec['title']} {n}{when}", transform=head, fontsize=11.5, fontweight='bold',
            color=COLOR_INK, ha='left', va='bottom')
    try:
        local = pd.Timestamp(now)
        local = local.tz_localize(MARKET_TZ) if local.tzinfo is None else local.tz_convert(MARKET_TZ)
        ax.text(1.0, 1.0, f"Data as of {local:%-I:%M %p} ET, {local:%a %b %-d}", transform=head, fontsize=9,
                fontweight='bold', color=COLOR_INK, ha='right', va='bottom')
    except Exception:
        pass
    ax.text(0.0, 1.0, spec['note'], transform=offset_copy(ax.transAxes, fig=fig, y=3, units='points'),
            fontsize=7.5, linespacing=1.3, color=COLOR_MUTED, ha='left', va='bottom')
    if phase == 'regular':
        handles = [plt_line(COLOR_ENTRY_WIN, 'entry (low) = buy'), plt_line(COLOR_PEAK_WIN, 'peak (session high)'),
                   plt_line(COLOR_BOUNCE_WIN, 'bounce (2nd high)')]
    elif ladders:
        handles = [plt_line(color, {'stop': 'stop', 'buy': 'buy', 'T1': 'Target 1'}[word])
                   for _k, word, color in NIGHT_LEVELS]
    else:
        handles = [plt_line(COLOR_ENTRY_WIN, 'session low = buy'), plt_line(COLOR_PEAK_WIN, 'high after the low = sell')]
    handles += [plt_dot(TREND_COLOR['Bullish'], 'now: trend up'), plt_dot(TREND_COLOR['Bearish'], 'now: trend down'),
                plt_dot(TREND_COLOR['Sideways'], 'now: sideways (gray)')]
    _legend_and_notes(fig, ax, handles, ncol=3 if phase == 'regular' else 5,
                      note_text=NIGHT_LADDER_NOTE if ladders else None)
    fig.subplots_adjust(bottom=bottom, top=top, left=0.1, right=0.97)
    out = save_figure(fig, path, dpi)
    try:
        write_click_map(fig, ax, out, dpi, clicks, phase)
    except Exception:                           # the click map is a convenience: never fail the chart for it
        pass
    return out


def click_map(fig: Figure, ax, png: Path, dpi: int, clicks: list[dict], phase: str) -> dict:
    """Where each row of a saved session chart is in the PNG's pixels, for the C++ window's chart clicks: per row
    its ticker, its band (y0-y1), its price scale (x0 = p0 .. x1 = p1, the overnight ladder) or none, and its levels
    (name, price, x). Pixels of the PNG as saved (bbox_inches='tight' crops to the figure's tight box plus
    savefig.pad_inches), from the figure's own transforms, so the PNG itself is not changed."""
    import struct
    from matplotlib import rcParams
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    renderer = FigureCanvasAgg(fig).get_renderer()
    box = fig.get_tightbbox(renderer)
    pad = rcParams['savefig.pad_inches']
    left, top = box.x0 - pad, box.y1 + pad

    def px(x, y):
        dx, dy = ax.transData.transform((x, y)) / fig.dpi
        return round(float(dx - left) * dpi, 1), round(float(top - dy) * dpi, 1)

    with open(png, 'rb') as h:
        width, height = struct.unpack('>II', h.read(24)[16:24])
    rows = []
    for c in clicks:
        y = c['y']
        row = {'ticker': c['ticker'], 'y0': px(0, y + 0.45)[1], 'y1': px(0, y - 0.45)[1], 'scale': None,
               'levels': [{'name': w, 'price': p, 'x': px(x, y)[0]} for w, p, x in c['levels']]}
        if c.get('scale'):
            x0, p0, x1, p1 = c['scale']
            row['scale'] = {'x0': px(x0, y)[0], 'p0': p0, 'x1': px(x1, y)[0], 'p1': p1}
        rows.append(row)
    return {'version': 1, 'png': png.name, 'phase': phase, 'width': width, 'height': height, 'rows': rows}


def write_click_map(fig: Figure, ax, png: Path, dpi: int, clicks: list[dict], phase: str) -> Path | None:
    """The click map beside the chart's internal twin (var/internal/<same path>.json: never uploaded)."""
    import json
    from .storage import internal_twin
    twin = internal_twin(png)
    if twin is None:
        return None
    dest = twin.with_suffix('.json')
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + '.tmp')
    tmp.write_text(json.dumps(click_map(fig, ax, png, dpi, clicks, phase), indent=1), encoding='utf-8')
    os.replace(tmp, dest)
    return dest


def _session_window(w, lo: float = OPEN_MIN, hi: float = CLOSE_MIN):
    """A learned (start, end) minute window clipped to a session (the regular one by default), or None.
    The windows are learned from that session's own bars, so this only guards the chart's promise
    that a buy or sell point is drawn in the session it belongs to."""
    if not w:
        return None
    a, b = _num(w[0]), _num(w[1])
    if a is None or b is None:
        return None
    a, b = max(a, lo), min(b, hi)
    return (a, b) if b >= a else None


def _label_xs(buy_c, sell_c, now_min, sep: float = LABEL_MIN_SEP, clear: float = NOW_CLEAR,
              floor: float = OPEN_MIN - 15):
    """x positions of the buy and sell labels: at their windows' centres, each moved clear of the 'now'
    line; when the two would then be closer than LABEL_MIN_SEP they are fanned apart (buy left, sell
    right, so the arrows never cross) and the pair is moved clear of the line together, to the side that
    keeps the buy label in the regular session when it can. The arrows still point at the true centres.
    A zoomed session chart passes its own scaled sep / clear and its session start as the floor."""
    bx, sx = _off_now(buy_c, now_min, clear), _off_now(sell_c, now_min, clear)
    if bx is None or sx is None or sx - bx >= sep:
        return bx, sx
    mid = (buy_c + sell_c) / 2
    bx, sx = mid - sep / 2, mid + sep / 2
    if now_min is not None and (abs(bx - now_min) < clear or abs(sx - now_min) < clear):
        left = sx - (now_min - clear)       # shift that puts both left of the line
        right = (now_min + clear) - bx      # shift that puts both right of it
        go_left = left <= right and bx - left >= floor
        bx, sx = (bx - left, sx - left) if go_left else (bx + right, sx + right)
    return bx, sx


def _off_now(x: float, now_min: float | None, clear: float = NOW_CLEAR) -> float:
    """A label's x position moved clear of the 'now' line (the arrow still points at the window)."""
    if x is None or now_min is None or abs(x - now_min) >= clear:
        return x
    return now_min + clear if x >= now_min else now_min - clear


def _extended_spans(r: dict, now) -> list[tuple]:
    """(start minute, end minute, move, label) for today's pre-market and after-hours trading in the
    pick's 5 minute bars (r['_bars']), up to now. The move is PM_Change / AH_Change (from the last
    regular close) when known, else it is measured from the bars: after 9:30 the pick's PM_Change is
    no longer set (extended_hours then measures from today's regular session), so the morning's
    pre-market span on a regular-hours or after-hours run gets its move from yesterday's close."""
    bars = r.get('_bars')
    if bars is None or getattr(bars, 'empty', True):
        return []
    try:
        idx = bars.index
        idx = idx.tz_localize(MARKET_TZ) if idx.tz is None else idx.tz_convert(MARKET_TZ)
        local = pd.Timestamp(now)
        local = local.tz_localize(MARKET_TZ) if local.tzinfo is None else local.tz_convert(MARKET_TZ)
    except Exception:
        return []
    day = idx.normalize()
    today = (day == local.normalize()) & (idx <= local)
    minutes = idx.hour * 60 + idx.minute
    regular = (minutes >= OPEN_MIN) & (minutes < CLOSE_MIN)
    close = bars['Close'].to_numpy(dtype=float)
    # the last regular close before today (pre-market's base) and today's (after hours' base)
    before, today_reg = regular & (day < local.normalize()), regular & today
    bases = {'pre': close[before][-1] if before.any() else None,
             'after': close[today_reg][-1] if today_reg.any() else None}
    out = []
    for keep, key, label in (((minutes < OPEN_MIN) & (minutes >= CHART_START_MIN), 'PM_Change', 'pre'),
                             ((minutes >= CLOSE_MIN) & (minutes < CHART_END_MIN), 'AH_Change', 'after')):
        span = today & keep
        m = minutes[span]
        if len(m):
            move, base = _num(r.get(key)), bases[label]
            if move is None and base and base == base:
                move = _num(close[span][-1] / base - 1)
            out.append((int(m.min()), int(m.max()) + 5, move, label))
    return out


def plt_line(color: str, label: str):
    from matplotlib.lines import Line2D
    return Line2D([0], [0], color=color, linewidth=6, label=label)


def plt_dot(color: str, label: str):
    from matplotlib.lines import Line2D
    return Line2D([0], [0], color=color, marker='o', linestyle='none', markersize=7,
                  markeredgecolor='white', label=label)
