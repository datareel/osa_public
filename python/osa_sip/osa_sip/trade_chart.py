# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The SIP per-pick trading charts, Python twin of cpp/osa_sip_run/sip_run_trade_chart.h (the C++ run draws production;
this keeps the Python shadow and dev cores on the same design). design rule 2026-11-04: readable card charts "good for
trading", the full technicals chart from his example, "clearly marked buy, sell, stop targets", SAR, closed 5 minute
bars that match how often the chart is made.

  card  <TICKER>_intraday[_<phase>].png       title / entry state, EMA 9 / 20, session VWAP, candles, session high,
                                              BUY / ADD / STOP / T1 / T4 tags on the right axis, the windows
  full  <TICKER>_intraday[_<phase>]_full.png   + T2 / T3, MA 50 / 200, VWAP 14, Parabolic SAR, volume, session low,
                                              and MACD (12,26,9), StochRSI (3,3,14,14), ADX (14) panels

Indicators come from indicators.calculate_indicators on the pick's whole bar history (so the long averages are warm).
"""
from __future__ import annotations

import math
import os
from pathlib import Path

import numpy as np
import pandas as pd
from matplotlib.figure import Figure

from . import charts as C
from .indicators import calculate_indicators

UP, DOWN = '#16a34a', '#dc2626'
EMA9, EMA20, MA50, MA200, VWAPC = '#9B9B9B', '#BD10E0', '#4A90E2', '#000000', '#F5A623'   # design rule 11/04
EXT, BUYC, STOPC, SELLC = '#f3f0fb', '#0ca30c', '#d0191b', '#e8590c'
LEVELS = [('Sell_Target_4', 'T4', SELLC, False), ('Sell_Target_3', 'T3', SELLC, False),
          ('Sell_Target_2', 'T2', SELLC, False), ('Sell_Target_1', 'T1', SELLC, False),
          ('Buy_Start', 'BUY', BUYC, False), ('Add_Price', 'ADD', BUYC, False), ('Stop_Exit', 'STOP', STOPC, True)]
WINDOWS = [('Entry_Window_Min', C.COLOR_ENTRY_WIN, 'buy (low)'), ('Peak_Window_Min', C.COLOR_PEAK_WIN, 'peak (high)'),
           ('Bounce_Window_Min', C.COLOR_BOUNCE_WIN, 'bounce')]
CADENCE = [(240, 420, 30), (420, 570, 15), (570, 630, 5), (630, 900, 15), (900, 990, 5), (990, 1200, 30)]


def time_labels(x0: float, xend: float, px_per_min: float, label_px: float) -> list:
    """The time axis labels (as sip_run_trade_chart.h tc_time_labels): the smallest step of 15 / 30 / 60 / 120 / 240
    minutes whose labels are label_px apart, plus the session times 04:00, 09:30, 16:00, 20:00 in range; a step label
    too close to a session time is dropped."""
    step = next((s for s in (15, 30, 60, 120, 240) if s * px_per_min >= label_px), 240)
    bounds = [b for b in (240, 570, 960, 1200) if x0 <= b <= xend]
    gap = label_px / px_per_min if px_per_min > 0 else 0
    out = [m for m in range(int(math.ceil(x0 / step) * step), int(xend) + 1, step)
           if not any(m != b and abs(m - b) < gap for b in bounds)]
    return sorted(set(out) | set(bounds))


def _num(v):
    return C._num(v)


def price(v) -> str:
    if v is None or not math.isfinite(v):
        return '-'
    a = abs(v)
    return f'{v:.2f}' if a >= 1 else (f'{v:.4f}' if a >= 0.1 else f'{v:.6f}')


def clock(m) -> str:
    m = int(round(m))
    return f'{m // 60 % 24:02d}:{m % 60:02d}'


def quick_on() -> bool:
    return os.environ.get('OSA_SIP_QUICK_CHARTS', 'on').strip().lower() != 'off'


def cadence(minute: int) -> int:
    if quick_on() and 240 <= minute < 1200:
        return 5
    return next((n for a, b, n in CADENCE if a <= minute < b), 30)


def next_update(minute: int) -> int:
    if quick_on() and 240 <= minute < 1200:
        m = minute + 1
        while m % 5 != 1:
            m += 1
        return m
    n, m = cadence(minute), minute + 1
    while m % n:
        m += 1
    return m + 3


def _market(bars: pd.DataFrame) -> pd.DataFrame:
    b = bars.copy()
    idx = b.index if isinstance(b.index, pd.DatetimeIndex) else pd.DatetimeIndex(b.index)
    b.index = idx.tz_localize(C.MARKET_TZ) if idx.tz is None else idx.tz_convert(C.MARKET_TZ)
    return b


def columns(bars: pd.DataFrame) -> pd.DataFrame:
    """The chart columns on the whole history: calculate_indicators + VWAP 14, the session VWAP and StochRSI."""
    df = calculate_indicators(bars, intraday=True)
    tp = (df['High'] + df['Low'] + df['Close']) / 3
    df['VWAP_14'] = (tp * df['Volume']).rolling(14).sum() / df['Volume'].rolling(14).sum()
    day = df.index.normalize()
    df['VWAP_Day'] = (tp * df['Volume']).groupby(day).cumsum() / df['Volume'].groupby(day).cumsum()
    rsi = df['RSI_14']
    lo, hi = rsi.rolling(14).min(), rsi.rolling(14).max()
    st = (100 * (rsi - lo) / (hi - lo)).where(hi > lo, 50.0)
    df['StochK'] = st.rolling(3).mean()
    df['StochD'] = df['StochK'].rolling(3).mean()
    return df


def trade_chart(row: dict, bars: pd.DataFrame, now, phase: str | None, small: Path, full: Path, dpi: int = 110) -> bool:
    """Both charts of one pick. `bars` = its 5 minute bars (several days), `now` = the run time."""
    if bars is None or getattr(bars, 'empty', True):
        return False
    b = _market(bars)
    local = pd.Timestamp(now)
    local = local.tz_localize(C.MARKET_TZ) if local.tzinfo is None else local.tz_convert(C.MARKET_TZ)
    now_min = local.hour * 60 + local.minute
    df = columns(b)
    minutes = df.index.hour * 60 + df.index.minute
    today = local.normalize()
    sel = df.index.normalize() == today
    if not sel.any():
        today = df.index.normalize().max()
        sel = df.index.normalize() == today
    closed = ~((df.index.normalize() == local.normalize()) & (minutes + 5 > now_min))     # closed bars only
    s = df[sel & closed & df['Close'].notna()]
    if len(s) < 2:
        return False
    sm = (s.index.hour * 60 + s.index.minute).to_numpy(float)
    hist = df[df.index.normalize() < today]
    reg = hist[(hist.index.hour * 60 + hist.index.minute >= 570) & (hist.index.hour * 60 + hist.index.minute < 960)]
    closes = reg.groupby(reg.index.normalize())['Close'].last() if not reg.empty else pd.Series(dtype=float)
    ok1 = _draw(row, s, sm, closes, local, now_min, phase, False, small, dpi)
    ok2 = _draw(row, s, sm, closes, local, now_min, phase, True, full, dpi)
    return ok1 and ok2


def _draw(row, s, sm, closes, local, now_min, phase, full, path, dpi) -> bool:
    fig = Figure(figsize=(16, 9) if full else (5.4, 4.2))
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    FigureCanvasAgg(fig)                                # a renderer: the legend measures its texts
    L, R = (0.055, 0.915) if full else (0.10, 0.80)
    top, bot = (0.845, 0.40) if full else (0.81, 0.105)
    ax = fig.add_axes([L, bot, R - L, top - bot])
    x0, xlast = sm[0] - 5, sm[-1] + 5
    xend = xlast + max(30.0, 0.25 * (xlast - x0))
    on_card = (lambda w: w not in ('T2', 'T3'))
    ys = list(s['Low']) + list(s['High']) + list(s['EMA_9']) + list(s['EMA_20']) + list(s['VWAP_14' if full else 'VWAP_Day'])
    ys = [v for v in ys if v == v]
    blo, bhi = min(ys), max(ys)
    bspan = max(bhi - blo, abs(bhi) * 0.01 + 1e-9)
    for key, word, _c, _d in LEVELS:
        v = _num(row.get(key))
        if v is not None and (full or on_card(word)) and blo - bspan <= v <= bhi + bspan:
            ys.append(v)
    lo, hi = min(ys), max(ys)
    span = (hi - lo) or (abs(hi) * 0.02 + 0.01)
    notes = sum(1 for k, _c, _l in WINDOWS if row.get(k) is not None)
    ymin, ymax = lo - (0.24 if full else 0.05) * span, hi + (0.08 + (0.05 if full else 0.09) * notes) * span
    ax.set_xlim(x0, xend)
    ax.set_ylim(ymin, ymax)
    vol_top = ymin + 0.17 * (ymax - ymin) if full else ymin
    for a, b2 in ((x0, 570), (960, xend)):
        if min(b2, xend) > max(a, x0):
            ax.axvspan(max(a, x0), min(b2, xend), color=EXT, zorder=0)
    fs = 8.5 if full else 6.8
    row_n = 0
    for key, col, label in WINDOWS:
        w = row.get(key)
        try:
            a, b2 = float(w[0]), float(w[1])
        except (TypeError, ValueError, IndexError):
            continue
        if not (a == a and b2 == b2) or b2 < a:
            continue
        when = f'{clock(a)}-{clock(b2)}'
        y = 1 - (0.02 + 0.055 * row_n) * (1 if full else 1.4)
        row_n += 1
        s0, s1 = max(a, x0), min(b2, xend)
        if s1 <= s0:
            right = a >= xend
            ax.text(0.995 if right else 0.005, y, f'{label} {when} →' if right else f'← {label} {when}',
                    transform=ax.transAxes, ha='right' if right else 'left', va='top', fontsize=fs, color=col,
                    bbox=C.LABEL_BOX, zorder=6)
            continue
        ax.axvspan(s0, s1, color=col, alpha=0.09, zorder=0.5)
        late = (s0 - x0) / (xend - x0) > 0.55
        ax.text(0.995 if late else (s0 - x0) / (xend - x0) + 0.003, y, f'{label} {when}', transform=ax.transAxes,
                ha='right' if late else 'left', va='top', fontsize=fs, color=col, bbox=C.LABEL_BOX, zorder=6)
    ax.grid(True, color=C.COLOR_GRID, linewidth=0.5)
    # 15 minute grid; labels from the room a label needs (never overlapping), session times always labelled
    W = fig.get_figwidth() * 72 * (R - L)                       # the axes width in points
    lab_fs = 8 if full else 6.8
    labels = time_labels(x0, xend, W / max(xend - x0, 1), lab_fs * 0.62 * 5 + (10 if full else 8))
    ax.set_xticks([m for m in range(int(math.ceil(x0 / 15) * 15), int(xend) + 1, 15)], minor=True)
    ax.grid(True, which='minor', color=C.COLOR_GRID, linewidth=0.5)
    ax.set_xticks(labels)
    ax.set_xticklabels([clock(t) for t in labels], fontsize=lab_fs)
    ax.tick_params(axis='y', labelsize=8 if full else 6.8)
    o, h, l, c, v = (s[k].to_numpy(float) for k in ('Open', 'High', 'Low', 'Close', 'Volume'))
    up = c >= o
    xs = sm + 2.5
    vmax = np.nanmax(v) if full and np.isfinite(v).any() else 0
    if vmax:
        ax.bar(xs, (vol_top - ymin) * v / vmax, bottom=ymin, width=3.6, color=np.where(up, UP, DOWN), alpha=0.28,
               zorder=1)
    ax.vlines(xs, l, h, colors=np.where(up, UP, DOWN), linewidth=0.9, zorder=2)
    ax.bar(xs, np.maximum(np.abs(c - o), (ymax - ymin) * 0.002), bottom=np.minimum(o, c), width=3.6,
           color=np.where(up, UP, DOWN), zorder=2.1)
    lines = ([('SMA_200', MA200, 1.0, False), ('SMA_50', MA50, 1.0, False), ('EMA_20', EMA20, 1.0, False),
              ('EMA_9', EMA9, 1.0, False), ('VWAP_14', VWAPC, 1.2, True)] if full else
             [('EMA_20', EMA20, 1.3, False), ('EMA_9', EMA9, 1.3, False), ('VWAP_Day', VWAPC, 1.6, False)])
    for k, col, lw, step in lines:
        y = s[k].to_numpy(float)
        if step:
            ax.step(xs, y, where='post', color=col, linewidth=lw, zorder=3)
        else:
            ax.plot(xs, y, color=col, linewidth=lw, zorder=3)
        if y[-1] == y[-1]:
            ax.plot([xs[-1], xend], [y[-1], y[-1]], color=col, alpha=0.3, linewidth=0.8, zorder=2.9)
    if full:
        sar, tr = s['PSAR'].to_numpy(float), s['SAR_Trend'].to_numpy()
        m = np.isfinite(sar) & (sar >= ymin) & (sar <= ymax)
        ax.scatter(xs[m & (tr > 0)], sar[m & (tr > 0)], s=4, color=UP, zorder=3.5)
        ax.scatter(xs[m & (tr <= 0)], sar[m & (tr <= 0)], s=4, color=DOWN, zorder=3.5)
        li = int(np.nanargmin(l))
        ax.annotate(price(l[li]), xy=(xs[li], l[li]), xytext=(10, -10), textcoords='offset points', fontsize=7.5,
                    color=C.COLOR_MUTED, arrowprops=dict(arrowstyle='-', color='#8c8c8c', lw=0.6))
    hi_i = int(np.nanargmax(h))
    ax.scatter([xs[hi_i]], [h[hi_i]], s=20, color=C.COLOR_PEAK_WIN, edgecolor='white', zorder=6)
    ax.annotate(f'high {price(h[hi_i])}', xy=(xs[hi_i], h[hi_i]), xytext=(5, 4), textcoords='offset points',
                fontsize=7.5 if full else 6.8, color=C.COLOR_PEAK_WIN)
    # the plan: lines, merged tags on the right axis (stacked), BUY / SELL markers
    ax.axhline(c[-1], color=C.COLOR_MUTED, linestyle=':', linewidth=0.7, zorder=3.1)
    tags = [(c[-1], price(c[-1]), C.COLOR_MUTED)]
    merged = []
    for key, word, col, dashed in LEVELS:
        val = _num(row.get(key))
        if val is None or not (full or on_card(word)):
            continue
        if ymin <= val <= ymax:
            ax.axhline(val, color=col, linewidth=1.6 if dashed else 1.4, linestyle='--' if dashed else '-', alpha=0.9,
                       zorder=4)
        for mm in merged:
            if price(mm[0]) == price(val):
                mm[1] += ' / ' + word
                break
        else:
            merged.append([val, word, col])
    for val, words, col in merged:
        txt = f'{words} {price(val)}'
        tags.append((ymax, txt + ' ↑', col) if val > ymax else (ymin, txt + ' ↓', col) if val < ymin
                    else (val, txt, col))
    tags.sort(key=lambda t: -t[0])
    gap = (ymax - ymin) * (0.04 if full else 0.075)
    prev = math.inf
    for y, txt, col in tags:
        y2 = min(y, prev - gap)
        prev = y2
        ax.annotate(txt, xy=(1, y), xycoords=('axes fraction', 'data'), xytext=(1.01, y2),
                    textcoords=('axes fraction', 'data'), fontsize=8.5 if full else 7, fontweight='bold', color='white',
                    va='center', ha='left', annotation_clip=False,
                    bbox=dict(boxstyle='round,pad=0.25', facecolor=col, edgecolor='none', alpha=0.95),
                    arrowprops=dict(arrowstyle='-', color=col, lw=0.5) if abs(y2 - y) > gap * 0.1 else None)
    for key, wk, word, col in (('Buy_Start', 'Entry_Window_Min', 'BUY', BUYC), ('Sell_Target_1', 'Peak_Window_Min', 'SELL', SELLC)):
        val, w = _num(row.get(key)), row.get(wk)
        try:
            a, b2 = max(float(w[0]), x0), min(float(w[1]), xend)
        except (TypeError, ValueError, IndexError):
            continue
        if val is not None and b2 > a and ymin <= val <= ymax:
            ax.text((a + b2) / 2, val, word, ha='center', va='center', fontsize=8 if full else 6.5, fontweight='bold',
                    color='white', bbox=dict(boxstyle='round,pad=0.25', facecolor=col, edgecolor='none'), zorder=6.5)
    # header
    last_close = closes.iloc[-1] if len(closes) else c[-1]
    ref = closes.iloc[-2] if len(closes) > 1 else o[0]
    big, mid, small = (14, 10.5, 8.8) if full else (10.5, 7.8, 7)
    fig.text(L, 0.985, str(row.get('Ticker', '')), fontsize=big, fontweight='bold', va='top', color=C.COLOR_INK)

    def chg(last, base, x):
        d = last - base
        p = d / base * 100 if base else 0
        fig.text(x, 0.982, f'{price(last)}  {d:+.4f}  {p:+.2f}%', fontsize=mid, va='top', color=UP if d >= 0 else DOWN)
    chg(last_close, ref, L + (0.07 if full else 0.2))
    lb_min = sm[-1]
    if lb_min < 570 or lb_min >= 960:
        fig.text(L + (0.24 if full else 0.47), 0.982, 'Pre:' if lb_min < 570 else 'Post:', fontsize=mid, va='top',
                 color=C.COLOR_MUTED)
        chg(c[-1], last_close, L + (0.27 if full else 0.55))
    state = row.get('Entry_State') or ''
    trend = row.get('Intraday_Trend') or ''
    if state or trend:
        fig.text(R if full else L, 0.95 if full else 0.89, f"intraday - {state}{'; ' + trend if trend else ''}",
                 fontsize=small, va='top', ha='right' if full else 'left', color=C.COLOR_MUTED)
    # the chart's own period, and one legend line: each value in its line's colour (no period lists; design rule 11/04)
    if full:
        fig.text(L, 0.955, '5m', fontsize=small, fontweight='bold', va='top', color=C.COLOR_INK,
                 bbox=dict(boxstyle='round,pad=0.2', facecolor='#e9e7f5', edgecolor='none'))
    sar_col = UP if s['PSAR'].iloc[-1] == s['PSAR'].iloc[-1] and s['PSAR'].iloc[-1] < s['Close'].iloc[-1] else DOWN
    vals = ([('EMA9', 'EMA_9', EMA9), ('EMA20', 'EMA_20', EMA20), ('MA50', 'SMA_50', MA50), ('MA200', 'SMA_200', MA200),
             ('VWAP14', 'VWAP_14', VWAPC), ('SAR', 'PSAR', sar_col)] if full else
            [('EMA 9', 'EMA_9', EMA9), ('EMA 20', 'EMA_20', EMA20), ('VWAP', 'VWAP_Day', VWAPC)])
    x, y = L, (0.93 if full else 0.935)
    renderer = fig.canvas.get_renderer() if hasattr(fig.canvas, 'get_renderer') else None
    for n, k, col in vals:
        v = s[k].iloc[-1]
        if v != v:
            continue                                    # not warmed up: the line is not drawn, so not listed
        t = fig.text(x, y, f'{n}: {price(v)}', fontsize=small, va='top', color=col)
        try:
            w = t.get_window_extent(renderer=renderer).width / (fig.get_figwidth() * fig.dpi)
        except Exception:                               # noqa: BLE001 - no renderer: an estimate
            w = len(n) * small * 0.6 / 72 / fig.get_figwidth() + 0.04
        x += w + 12 / 72 / fig.get_figwidth()
    # lower panels
    bottom_ax = ax
    if full:
        ax.set_xticklabels([])
        pm = fig.add_axes([L, 0.27, R - L, 0.11], sharex=ax)
        hst = s['MACD_Hist'].to_numpy(float)
        prevh = np.r_[np.nan, hst[:-1]]
        rising = ~(hst < prevh)
        cols = np.where(hst >= 0, np.where(rising, '#138a3e', '#8fd4a6'), np.where(rising, '#f2a7a7', '#c62828'))
        pm.bar(xs, np.nan_to_num(hst), width=3.6, color=cols)
        pm.plot(xs, s['MACD'], color='#1f5fd6', linewidth=1.0)
        pm.plot(xs, s['MACD_Signal'], color='#ef8a17', linewidth=1.0)
        pm.axhline(0, color='#bdbcb6', linewidth=0.5)
        pm.text(0.003, 0.97, f"MACD (12,26,9)  MACD: {price(s['MACD'].iloc[-1])}  Signal: {price(s['MACD_Signal'].iloc[-1])}",
                transform=pm.transAxes, fontsize=7, va='top', color=C.COLOR_MUTED)
        ps = fig.add_axes([L, 0.155, R - L, 0.10], sharex=ax)
        ps.set_ylim(0, 100)
        ps.axhspan(20, 80, color='#efeafb', zorder=0)
        for lv in (20, 80):
            ps.axhline(lv, color='#9e9ab8', linestyle='--', linewidth=0.5)
        ps.plot(xs, s['StochK'], color='#1f5fd6', linewidth=1.0)
        ps.plot(xs, s['StochD'], color='#ef8a17', linewidth=1.0)
        ps.text(0.003, 0.97, f"StochRSI (3,3,14,14)  %K: {s['StochK'].iloc[-1]:.1f}  %D: {s['StochD'].iloc[-1]:.1f}",
                transform=ps.transAxes, fontsize=7, va='top', color=C.COLOR_MUTED)
        pa = fig.add_axes([L, 0.06, R - L, 0.08], sharex=ax)
        pa.plot(xs, s['ADX_14'], color=STOPC, linewidth=1.1)
        pa.text(0.003, 0.95, f"ADX (14)  ADX: {s['ADX_14'].iloc[-1]:.1f}", transform=pa.transAxes, fontsize=7, va='top',
                color=C.COLOR_MUTED)
        for p in (pm, ps):
            p.tick_params(labelbottom=False, labelsize=7)
            p.grid(True, color=C.COLOR_GRID, linewidth=0.5)
        pa.grid(True, color=C.COLOR_GRID, linewidth=0.5)
        pa.tick_params(labelsize=7)
        bottom_ax = pa
        bottom_ax.set_xticks(ax.get_xticks())
        bottom_ax.set_xticklabels([clock(t) for t in ax.get_xticks()], fontsize=8)
    foot = f'5 min bars to {clock(lb_min + 5)} ET'
    if now_min is not None:
        cad = cadence(now_min)
        foot += f'  ·  next update ~{clock(next_update(now_min))}' + (f' (every {cad} min now)' if cad > 5 else '')
    fig.text(L, 0.02 if full else 0.035, foot, fontsize=7.5 if full else 6.2, color=C.COLOR_MUTED)
    # the disclaimer: on the note's line (full chart), its own line under it on the small card
    fig.text(R, 0.02 if full else 0.005, C.DISCLAIMER, fontsize=7.5 if full else 6.2, ha='right', color=C.COLOR_MUTED)
    fig.savefig(path, dpi=dpi * 2)
    return True
