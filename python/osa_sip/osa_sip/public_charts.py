# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Public (derived-only) SIP charts for the open website (design rule 2026-11-04, "same look, scrubbed").

  charts/sip_daytrade_summary_<phase>_public.png   charts.session_timeline on the session list with every price and
                                                   vendor move removed: the learned buy / sell windows, the 'now'
                                                   line and the entry state stay, the labels say only buy / sell
  charts/<TICKER>_plan_<phase>_public.png          one pick's plan on the session's time axis: the levels as % from
                                                   the start price (add, stop, targets) and the learned windows; no
                                                   price line, bars, volume or indicators

Both are drawn from the published session CSV (sip_daytrade_top10_<phase>.csv), so they follow the C++ publish
too. The overnight list has no learned windows, so it gets no public chart. Tests: tests/test_public.py.
"""
from __future__ import annotations

import datetime
import re
from pathlib import Path

import numpy as np
from matplotlib.figure import Figure

from . import charts as C

PRICE_KEYS = ('Reference_Price', 'Buy_Start', 'Add_Price', 'Stop_Exit', 'Average_Entry', 'Resistance', 'Close',
              'Sell_Target_1', 'Sell_Target_2', 'Sell_Target_3', 'Sell_Target_4', 'Chase_Line', 'Night_Last', 'AH_Last')
MOVE_KEYS = ('PM_Change', 'AH_Change', 'Change', 'Gainer_Change', 'Session_Move', 'DT_Move', 'Gap')
WINDOW_KEYS = ('Entry_Window', 'Peak_Window', 'Bounce_Window', 'PM_Buy_Window', 'PM_Sell_Window', 'AH_Buy_Window',
               'AH_Sell_Window')
_TIME = re.compile(r'(\d{1,2}):(\d{2})\s*([AaPp])\.?[Mm]?')
PHASES = ('pre', 'regular', 'post')


def window_min(text):
    """'2:15 PM-3:55 PM' (en dash or hyphen) -> (855.0, 955.0); None when it is not a window."""
    times = _TIME.findall(str(text or ''))
    if len(times) != 2:
        return None
    out = []
    for h, m, ap in times:
        h = int(h) % 12 + (12 if ap.lower() == 'p' else 0)
        out.append(float(h * 60 + int(m)))
    return tuple(out)


def scrub(row: dict) -> dict:
    """A copy of a list row for a public chart: windows as minutes, every price and vendor move removed."""
    r = dict(row)
    for key in WINDOW_KEYS:
        w = window_min(r.get(key))
        if w is not None:
            r[f'{key}_Min'] = w
    for key in PRICE_KEYS + MOVE_KEYS:
        r[key] = None
    r.pop('_bars', None)
    return r


def summary_chart(rows: list[dict], path: Path, now: datetime.datetime, phase: str, dpi: int = 110):
    if phase not in PHASES:
        return None
    return C.session_timeline([scrub(r) for r in rows], path, now, phase, dpi)


def _pct(value, base):
    v, b = C._num(value), C._num(base)
    return None if v is None or not b else 100 * (v / b - 1)


def plan_chart(row: dict, path: Path, phase: str, dpi: int = 110, now: datetime.datetime | None = None):
    """One pick's plan on its session's time axis, in % from the start price: OSA's typical path for the stock (its
    usual dip into the buy window, then its usual run-up into the sell window, learned from its own recent sessions)
    with the usual range shaded, the plan's levels, the learned windows and the 'now' line. No vendor price line."""
    spec = C.SESSION_CHART.get(phase)
    buy = C._num(row.get('Buy_Start'))
    if spec is None or not buy:
        return None
    lo, hi = spec['span']
    s = scrub(row)
    fig = Figure(figsize=(9, 5.2))
    ax = fig.add_subplot(111)
    levels = [('Buy_Start', C.COLOR_BUY, '-', 'Start'), ('Add_Price', C.COLOR_BUY, ':', 'Add'),
              ('Stop_Exit', C.COLOR_STOP, '-', 'Stop'), ('Sell_Target_1', C.COLOR_TARGET, '--', 'Sell T1'),
              ('Sell_Target_2', C.COLOR_TARGET, '--', 'Sell T2'), ('Sell_Target_3', C.COLOR_TARGET, '--', 'Sell T3'),
              ('Sell_Target_4', C.COLOR_TARGET, ':', 'Peak T4')]
    ys = []
    for key, color, ls, label in levels:
        v = 0.0 if key == 'Buy_Start' else _pct(row.get(key), buy)
        if v is None:
            continue
        ys.append(v)
        ax.axhline(v, color=color, linewidth=1.0, linestyle=ls, alpha=0.8, zorder=2)
        ax.text(hi, v, f' {label} {v:+.1f}%', color=color, fontsize=7, va='center', ha='left')
    if not ys:
        return None
    prefix = {'pre': 'PM_', 'post': 'AH_'}.get(phase)
    spans = ((f'{prefix}Buy_Window_Min', C.COLOR_ENTRY_WIN, 'buy (low)'), (f'{prefix}Sell_Window_Min', C.COLOR_PEAK_WIN,
                                                                           'sell (high)')) if prefix else \
        (('Entry_Window_Min', C.COLOR_ENTRY_WIN, 'buy (low)'), ('Peak_Window_Min', C.COLOR_PEAK_WIN, 'peak (high)'),
         ('Bounce_Window_Min', C.COLOR_BOUNCE_WIN, 'bounce'))
    wins = {}
    for key, color, label in spans:
        w = s.get(key)
        if w and w[1] >= w[0]:
            a, b = max(w[0], lo), min(w[1], hi)
            if b > a:
                wins[label] = (a, b)
                ax.axvspan(a, b, color=color, alpha=0.10, zorder=1)
    # OSA's typical path, from the plan's own learned levels: from the reference down through the start toward the
    # add level in the buy window, up through Target 1-2 into the sell window, easing off toward the session end;
    # the shaded range runs from the add to the start at the dip and from Target 1 to the peak at the high
    lv = {k: (0.0 if k == 'Buy_Start' else _pct(row.get(k), buy)) for k in
          ('Buy_Start', 'Add_Price', 'Sell_Target_1', 'Sell_Target_2', 'Sell_Target_4', 'Reference_Price')}
    learned = bool(wins)
    if None not in (lv['Add_Price'], lv['Sell_Target_1'], lv['Sell_Target_2']):
        bw = wins.get('buy (low)')
        sw = next((w for k, w in wins.items() if k != 'buy (low)' and (not bw or (w[0] + w[1]) / 2 > (bw[0] + bw[1]) / 2)),
                  None)
        span = hi - lo
        bx = (bw[0] + bw[1]) / 2 if bw else lo + 0.3 * span
        sx = (sw[0] + sw[1]) / 2 if sw else max(bx + 0.3 * span, lo + 0.65 * span)
        sx = min(max(sx, bx + 0.1 * span), hi - 0.03 * span)
        open_v = lv['Reference_Price'] if lv['Reference_Price'] is not None else 0.0
        dip = lv['Add_Price'] / 2
        top = (lv['Sell_Target_1'] + lv['Sell_Target_2']) / 2
        end = (lv['Sell_Target_1'] + dip) / 2
        peak = lv['Sell_Target_4'] if lv['Sell_Target_4'] is not None else lv['Sell_Target_2']
        knots = [(lo, open_v, open_v, open_v), (bx, dip, lv['Add_Price'], 0.0), (sx, top, lv['Sell_Target_1'], peak),
                 (hi, end, end - abs(top - dip) / 4, end + abs(top - dip) / 4)]
        grid = np.linspace(lo, hi, 200)

        def curve(col):                         # cosine ease between the knots: a smooth, chart-like path
            out = np.empty_like(grid)
            for (x0, *v0), (x1, *v1) in zip(knots, knots[1:]):
                m = (grid >= x0) & (grid <= x1)
                t = (grid[m] - x0) / (x1 - x0) if x1 > x0 else 0
                out[m] = v0[col] + (v1[col] - v0[col]) * (1 - np.cos(np.pi * t)) / 2
            return out
        mid, low, high = curve(0), curve(1), curve(2)
        low, high = np.minimum(low, high), np.maximum(low, high)
        ax.fill_between(grid, low, high, color=C.COLOR_CLOSE, alpha=0.10, zorder=1, label='usual range')
        ax.plot(grid, mid, color=C.COLOR_CLOSE, linewidth=1.6, alpha=0.85, zorder=3, label="OSA's typical path (learned)")
        ys += [float(low.min()), float(high.max())]
    top_y, step_y, last_a, row_n = max(ys) + 1.2, (max(ys) - min(ys)) * 0.05 + 0.3, None, 0
    for label, (a, b) in sorted(wins.items(), key=lambda kv: kv[1][0]):
        color = {'buy (low)': C.COLOR_ENTRY_WIN, 'bounce': C.COLOR_BOUNCE_WIN}.get(label, C.COLOR_PEAK_WIN)
        row_n = row_n + 1 if last_a is not None and a - last_a < 0.12 * (hi - lo) else 0    # stagger close labels
        last_a = a
        ax.text(a, top_y - row_n * step_y, ' ' + label, color=color, fontsize=7, va='top', ha='left')
    if not learned:
        ax.text((lo + hi) / 2, max(ys) + 1.2, 'no learned window: the path is the usual shape, trade the levels',
                color=C.COLOR_MUTED, fontsize=7, style='italic', va='top', ha='center')
    if now is not None:
        try:
            local = __import__('pandas').Timestamp(now)
            local = local.tz_localize(C.MARKET_TZ) if local.tzinfo is None else local.tz_convert(C.MARKET_TZ)
            m = local.hour * 60 + local.minute
            if lo <= m <= hi:
                ax.axvline(m, color=C.COLOR_INK, linewidth=0.8, zorder=4)
                ax.text(m, min(ys) - 1.0, ' now', color=C.COLOR_INK, fontsize=7, va='bottom', ha='left')
        except Exception:                       # noqa: BLE001 - the now line is a convenience
            pass
    ax.set_xlim(lo, hi)
    ax.set_ylim(min(ys) - 1.5, max(ys) + 1.5)
    step = 30 if hi - lo <= 400 else 60
    ticks = [t for t in range(lo - lo % step + (step if lo % step else 0), hi + 1, step)]
    ax.set_xticks(ticks)
    ax.set_xticklabels([f"{(t % 1440 // 60 - 1) % 12 + 1}:{t % 60:02d}{'a' if t % 1440 < 720 else 'p'}" for t in ticks],
                       fontsize=7)
    state = row.get('Entry_State') or ''
    trend = row.get('Intraday_Trend') or ''
    name = {'pre': 'pre-market', 'regular': 'day', 'post': 'after hours'}.get(phase, phase)
    ax.set_title(f"{row.get('Ticker', '')} plan ({name}) - {state}; {trend}".rstrip('; -'), loc='left', fontsize=11,
                 color=C.COLOR_INK)
    ax.grid(True, color=C.COLOR_GRID, linewidth=0.6)
    for side in ('top', 'right'):
        ax.spines[side].set_visible(False)
    ax.set_ylabel('% from the start price')
    ax.legend(loc='lower left', fontsize=7, framealpha=0.85)
    fig.text(0.99, 0.01, C.DISCLAIMER, ha='right', va='bottom', fontsize=7, color=C.COLOR_MUTED)
    fig.subplots_adjust(right=0.86)
    return C.save_figure(fig, path, dpi)


def blended_summary(rows: list[dict], path: Path, now: datetime.datetime, dpi: int = 110):
    """The Blended tab's full-day summary chart (charts.summary_timeline) without prices or vendor moves."""
    return C.summary_timeline([scrub(r) for r in rows], path, now, dpi)


def write(reports, phase: str, rows: list[dict], now: datetime.datetime, dpi: int = 110) -> dict:
    """The phase's public summary chart and one plan chart per pick under reports/charts; {ticker: png name} plus
    'summary' when drawn. A chart that fails is skipped (never worth failing a list)."""
    charts_dir = Path(reports) / 'charts'
    charts_dir.mkdir(parents=True, exist_ok=True)
    out = {}
    if phase not in PHASES + ('blended',):
        return out
    try:
        name = f'sip_daytrade_summary_{phase}_public.png' if phase != 'blended' else 'sip_daytrade_summary_public.png'
        drawn = (blended_summary(rows, charts_dir / name, now, dpi) if phase == 'blended'
                 else summary_chart(rows, charts_dir / name, now, phase, dpi))
        if drawn is not None:
            out['summary'] = name
    except Exception as error:      # noqa: BLE001
        C_log(f"public summary chart {phase} failed: {error}")
    for r in rows:
        t = str(r.get('Ticker') or '')
        if not re.fullmatch(r'[A-Za-z0-9.\-]{1,12}', t):
            continue
        try:
            name = f'{t}_plan_{phase}_public.png'
            if plan_chart(r, charts_dir / name, phase if phase in PHASES else 'regular', dpi, now) is not None:
                out[t] = name
        except Exception as error:  # noqa: BLE001
            C_log(f"{t}: public plan chart failed: {error}")
    return out


def C_log(text: str) -> None:
    import logging
    logging.getLogger(__name__).warning(text)
