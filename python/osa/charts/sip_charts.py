# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""sip_charts: the SIP per-ticker charts (docs/sip_charts.md), drawn as SVG by the SIP plan run (`osa_services sip run
--charts`) from the run's own plan rows and 5 minute bars (no other input, no network). Under the run's data root, at
the engine's paths with .svg in place of .png:

  screeners/sip/reports/charts/<T>_intraday[_pre|_post].svg        the card chart (the plan's Chart column)
  screeners/sip/reports/charts/<T>_intraday[_pre|_post]_full.svg   the enlarged chart (+ MACD, StochRSI, ADX)
  screeners/sip/reports/charts/<T>_plan_<pre|regular|post|blended>_public.svg   the plan in % from the start
  screeners/sip/reports/archive/charts/<T>_intraday_<stamp>.svg     the dated copy of the card chart

The layout is the engine's (figure sizes, panels, scales, colours, labels; plot.py). One entry per plan: no chart
draws an add level. The dated copies are removed by retention.py."""
import math
import os
import re
import shutil

from osa.charts.plot import NAN, Axes, Fig, Font, box, color, dashes, max_n_ticks, scalar_labels
from osa.core.pandas_csv import py_obj_str
from osa.data.sip import analyze
from osa.data.sip.base import f, fk, fmtf, get, rstr, rtruthy, truthy
from osa.data.sip.intraday import today_session

C_INK, C_MUTED, C_GRID, C_ENTRY, C_PEAK, C_BOUNCE = "#0b0b0b", "#52514e", "#e5e4df", "#2a78d6", "#eb6834", "#6250d6"
TC_UP, TC_DOWN, TC_EMA9, TC_EMA20, TC_MA50 = "#16a34a", "#dc2626", "#9B9B9B", "#BD10E0", "#4A90E2"
TC_MA200, TC_VWAP, TC_EXT, TC_BUY, TC_STOP, TC_SELL = "#000000", "#F5A623", "#f3f0fb", "#0ca30c", "#d0191b", "#e8590c"
TC_K, TC_D, TC_ADX, TC_BAND = "#1f5fd6", "#ef8a17", "#d0191b", "#efeafb"
CHART_DISCLAIMER = "Rules based estimate - not financial advice"
RIGHT_ARROW, LEFT_ARROW, UP_ARROW, DOWN_ARROW, MIDDOT = "→", "←", "↑", "↓", "·"


def _fin(v):
    return isinstance(v, float) and math.isfinite(v)


def num_at(v, i):
    if not isinstance(v, list) or len(v) <= i:
        return None
    return f(v[i])


class ChartInfo:
    """where a chart's level lines landed (the tests, the docs): rows from the top of the saved SVG"""

    def __init__(self):
        self.width = self.height = 0
        self.plot_x0 = self.plot_x1 = 0.0
        self.plot_y0 = self.plot_y1 = 0.0     # the plot area's rows (top, bottom)
        self.levels = []                       # (name, value, row, colour)
        self.ymin = self.ymax = self.xmin = self.xmax = 0.0


class TradeCols:
    pass


def tc_sma(v, n):
    out = [NAN] * len(v)
    s, cnt = 0.0, 0
    for i in range(len(v)):
        if _fin(v[i]):
            s += v[i]
            cnt += 1
        if i >= n and _fin(v[i - n]):
            s -= v[i - n]
            cnt -= 1
        if i + 1 >= n and cnt == n:
            out[i] = s / n
    return out


def _iso(d):
    return "%04d-%02d-%02d" % (d // 10000, d // 100 % 100, d % 100)


def trade_cols(all_):
    """the chart's columns for the bars of all_ (the caller takes the session's slice)"""
    b = analyze.Bars()
    for x in all_:
        b.push(_iso(x.day), x.o, x.h, x.l, x.c, x.v)
    ind = analyze.indicators(b)
    n = len(all_)
    t = TradeCols()

    def fit(v):
        v = list(v)[:n]
        return v + [NAN] * (n - len(v))
    t.ema9, t.ema20, t.ma50, t.ma200 = fit(ind.ema9), fit(ind.ema20), fit(ind.sma50), fit(ind.sma200)
    t.sar, t.macd, t.sig, t.hist, t.adx = fit(ind.psar), fit(ind.macd), fit(ind.macd_signal), fit(ind.macd_hist), \
        fit(ind.adx)
    t.sar_tr = (list(ind.sar_trend) + [0] * n)[:n]
    t.vwap14 = [NAN] * n            # VWAP (14): the last 14 bars' typical price weighted by volume
    for i in range(13, n):
        pv = vv = 0.0
        for j in range(i - 13, i + 1):
            tp, v = (all_[j].h + all_[j].l + all_[j].c) / 3, all_[j].v
            if math.isfinite(tp) and math.isfinite(v):
                pv += tp * v
                vv += v
        if vv > 0:
            t.vwap14[i] = pv / vv
    t.vwap_day = [NAN] * n          # the session VWAP (cumulative per day)
    pv = vv = 0.0
    dday = -1
    for i in range(n):
        if all_[i].day != dday:
            pv = vv = 0.0
            dday = all_[i].day
        tp, v = (all_[i].h + all_[i].l + all_[i].c) / 3, all_[i].v
        if math.isfinite(tp) and math.isfinite(v):
            pv += tp * v
            vv += v
        if vv > 0:
            t.vwap_day[i] = pv / vv
    st = [NAN] * n                  # StochRSI (3,3,14,14)
    rsi = ind.rsi
    for i in range(13, min(n, len(rsi))):
        lo, hi, ok = math.inf, -math.inf, True
        for j in range(i - 13, i + 1):
            if not _fin(rsi[j]):
                ok = False
                break
            lo, hi = min(lo, rsi[j]), max(hi, rsi[j])
        if ok:
            st[i] = 100 * (rsi[i] - lo) / (hi - lo) if hi > lo else 50.0
    t.k = tc_sma(st, 3)
    t.d = tc_sma(t.k, 3)
    return t


def tc_price(v):
    if v is None or not math.isfinite(v):
        return "-"
    a = abs(v)
    return fmtf(v, 2 if a >= 1 else 4 if a >= 0.1 else 6)


def tc_signed(v, dec):
    return ("+" if v >= 0 else "") + fmtf(v, dec)


def tc_clock(m):
    mm = int(math.floor(m + 0.5)) if m >= 0 else -int(math.floor(-m + 0.5))
    return "%02d:%02d" % (mm // 60 % 24, mm % 60)


def tc_cadence(minute):
    """the chart cadence: every 5 minutes from 04:00 to 20:00, else the SIP manager's windows"""
    if 240 <= minute < 1200:
        return 5
    for a, b, c in ((240, 420, 30), (420, 570, 15), (570, 630, 5), (630, 900, 15), (900, 990, 5), (990, 1200, 30)):
        if a <= minute < b:
            return c
    return 30


def tc_time_labels(x0, xend, px_per_min, label_px):
    """the time axis labels: the smallest step (15, 30, 60, 120, 240 min) whose labels are at least label_px apart,
    plus the session boundaries (04:00, 09:30, 16:00, 20:00) in range; a step label too close to a boundary is
    dropped"""
    step = 240
    for s in (15, 30, 60, 120, 240):
        if s * px_per_min >= label_px:
            step = s
            break
    bounds = [b for b in (240.0, 570.0, 960.0, 1200.0) if x0 <= b <= xend]
    gap = label_px / px_per_min if px_per_min > 0 else 0
    out = []
    m = math.ceil(x0 / step) * step
    while m <= xend:
        if not any(m != b and abs(m - b) < gap for b in bounds):
            out.append(float(m))
        m += step
    for b in bounds:
        if b not in out:
            out.append(b)
    return sorted(out)


def tc_next_update(minute):
    if 240 <= minute < 1200:
        m = minute + 1
        while m % 5 != 1:
            m += 1
        return m
    n, m = tc_cadence(minute), minute + 1
    while m % n:
        m += 1
    return m + 3


_TIME = re.compile(r"(\d{1,2}):(\d{2})\s*([AaPp])\.?[Mm]?")


def window_min(text):
    """'2:15 PM-3:55 PM' -> (a, b) minutes, or None"""
    if not isinstance(text, str):
        return None
    out = []
    for m in _TIME.finditer(text):
        h = int(m.group(1)) % 12 + (12 if m.group(3).lower() == "p" else 0)
        out.append(float(h * 60 + int(m.group(2))))
    return (out[0], out[1]) if len(out) == 2 else None


SCRUB_NULL = ("Reference_Price", "Buy_Start", "Add_Price", "Stop_Exit", "Average_Entry", "Resistance", "Close",
              "Sell_Target_1", "Sell_Target_2", "Sell_Target_3", "Sell_Target_4", "Chase_Line", "Night_Last", "AH_Last",
              "PM_Change", "AH_Change", "Change", "Gainer_Change", "Session_Move", "DT_Move", "Gap")


def scrub(row):
    r = dict(row)
    for k in ("Entry_Window", "Peak_Window", "Bounce_Window", "PM_Buy_Window", "PM_Sell_Window", "AH_Buy_Window",
              "AH_Sell_Window"):
        w = window_min(get(r, k))
        if w:
            r[k + "_Min"] = [w[0], w[1]]
    for k in SCRUB_NULL:
        r[k] = None
    r.pop("_bars", None)
    return r


LEVELS = (("Sell_Target_4", "T4", TC_SELL, False), ("Sell_Target_3", "T3", TC_SELL, False),
          ("Sell_Target_2", "T2", TC_SELL, False), ("Sell_Target_1", "T1", TC_SELL, False),
          ("Buy_Start", "BUY", TC_BUY, False), ("Stop_Exit", "STOP", TC_STOP, True))   # no ADD: one entry per plan


def on_card(word):
    return word not in ("T2", "T3")


def trade_session(all_, day, now_minute):
    """(idx, first, last): the session day's closed 5 minute bars (a bar still forming at now_minute left out)"""
    first = next((i for i, x in enumerate(all_) if x.day == day), len(all_))
    if first >= len(all_):
        return [], first, first
    last = len(all_) - 1
    while last > first and all_[last].day != day:
        last -= 1
    idx = [i for i in range(first, last + 1)
           if all_[i].day == day and math.isfinite(all_[i].c) and not (now_minute >= 0 and all_[i].minute + 5 > now_minute)]
    return idx, first, last


def trade_xaxis(all_, idx):
    """(x0, xend): the first bar to the last bar plus about 25% for the projected levels"""
    x0, xlast = all_[idx[0]].minute - 5, all_[idx[-1]].minute + 5
    return float(x0), xlast + max(30.0, 0.25 * (xlast - x0))


def trade_ylimits(row, all_, idx, t, full):
    """(ymin, ymax, vol_top): candles, the levels within one bar range of them, the drawn lines; headroom for the
    window labels"""
    lo, hi = math.inf, -math.inf

    def addy(v):
        nonlocal lo, hi
        if v is not None and math.isfinite(v):
            lo, hi = min(lo, v), max(hi, v)
    for i in idx:
        addy(all_[i].l)
        addy(all_[i].h)
        addy(t.ema9[i])
        addy(t.ema20[i])
        addy(t.vwap14[i] if full else t.vwap_day[i])
    blo, bhi = lo, hi
    bspan = max(bhi - blo, abs(bhi) * 0.01 + 1e-9)
    for key, word, _c, _d in LEVELS:
        if full or on_card(word):
            v = fk(row, key)
            if v is not None and blo - bspan <= v <= bhi + bspan:
                addy(v)
    span = hi - lo
    if not span > 0:
        span = abs(hi) * 0.02 + 0.01
    n_notes = sum(1 for wk in ("Entry_Window_Min", "Peak_Window_Min", "Bounce_Window_Min")
                  if num_at(get(row, wk), 0) is not None and num_at(get(row, wk), 1) is not None)
    ymin = lo - (0.24 if full else 0.05) * span
    ymax = hi + (0.08 + (0.05 if full else 0.09) * n_notes) * span
    vol_top = ymin + 0.17 * (ymax - ymin) if full else ymin
    return ymin, ymax, vol_top


def trade_chart(row, all_, day, phase, small_path, full_path, dpi=110.0, now_minute=-1, small_info=None,
                full_info=None):
    """One pick's two intraday charts. all_ = its bars (several days), day = the session's ET yyyymmdd, phase = '' |
    pre | post, now_minute = the run's ET minute when it is the session's day (-1: none). False when nothing drawn."""
    idx, first, last = trade_session(all_, day, now_minute)
    if len(idx) < 2:
        return False
    t = trade_cols(all_)
    lb = all_[idx[-1]]
    closes = []      # regular-session closes by day
    for i in range(0, min(len(all_), last + 1)):
        if 570 <= all_[i].minute < 960 and math.isfinite(all_[i].c):
            if closes and closes[-1][0] == all_[i].day:
                closes[-1] = (all_[i].day, all_[i].c)
            else:
                closes.append((all_[i].day, all_[i].c))
    x0, xend = trade_xaxis(all_, idx)

    def draw(full, path, info):
        F = Fig(16.0 if full else 5.4, 9.0 if full else 4.2, dpi * 2)     # 2x: sharp on the page and on a phone
        L, R = (0.055, 0.915) if full else (0.10, 0.80)
        head_top = 0.985
        p_top, p_bot = (0.845, 0.40) if full else (0.81, 0.105)
        ax = Axes(F, L, p_bot, R, p_top)
        clip = ax.box()
        ax.ymin, ax.ymax, vol_top = trade_ylimits(row, all_, idx, t, full)
        ax.xmin, ax.xmax = x0, xend
        # extended-hours shading (before 9:30, from 16:00)
        for a0, b0 in ((x0, 570.0), (960.0, xend)):
            a, b2 = max(a0, x0), min(b0, xend)
            if b2 > a:
                F.rect(box(ax.X(a), ax.ax_y(0), ax.X(b2), ax.ax_y(1)), color(TC_EXT), 0.5, clip, cls="ext")
        # the plan's windows: light shading
        buy_w, sell_w = [], []
        win_row = edge_row = 0
        wf = Font(8.5 if full else 6.8)
        for key, col, label in (("Entry_Window_Min", C_ENTRY, "buy (low)"), ("Peak_Window_Min", C_PEAK, "peak (high)"),
                                ("Bounce_Window_Min", C_BOUNCE, "bounce")):
            v = get(row, key)
            a, b2 = num_at(v, 0), num_at(v, 1)
            if a is None or b2 is None or b2 < a:
                continue
            s0, s1 = max(a, x0), min(b2, xend)
            when = tc_clock(a) + "-" + tc_clock(b2)
            if s1 <= s0:                 # outside the view: a note at that edge
                right = a >= xend
                F.text(ax.ax_x(1) - F.pt(4) if right else ax.ax_x(0) + F.pt(4),
                       ax.ax_y(1) - F.pt(4 + 12 * (win_row + edge_row)),
                       label + " " + when + " " + RIGHT_ARROW if right else LEFT_ARROW + " " + label + " " + when, wf,
                       color(col), "right" if right else "left", "top", 6.6, 1.2, 0, 1.0)
                edge_row += 1
                continue
            F.rect(box(ax.X(s0), ax.ax_y(0), ax.X(s1), ax.ax_y(1)), color(col, 0.09), 0.6, clip, cls="window",
                   data={"name": label})
            late = ax.X(s0) > ax.ax_x(0.55)
            F.text(ax.ax_x(1) - F.pt(4) if late else ax.X(s0) + F.pt(2),
                   ax.ax_y(1) - F.pt(4 + 12 * (win_row + edge_row)), label + " " + when, wf, color(col),
                   "right" if late else "left", "top", 6.6, 1.2, 0, 1.0)
            win_row += 1
            (buy_w if key == "Entry_Window_Min" else sell_w).append((s0, s1))
        # grid: 15 minute verticals, price horizontals
        xt = []
        m = math.ceil(x0 / 15) * 15
        while m <= xend:
            xt.append(float(m))
            m += 15
        for m in xt:
            F.line([(ax.X(m), ax.ax_y(0)), (ax.X(m), ax.ax_y(1))], 0.4, color(C_GRID), 0.8, None, "butt", True, clip)
        yt = max_n_ticks(vol_top, ax.ymax, 8 if full else 6)
        for y in yt:
            if vol_top <= y <= ax.ymax:
                F.line([(ax.ax_x(0), ax.Y(y)), (ax.ax_x(1), ax.Y(y))], 0.4, color(C_GRID), 0.8, None, "butt", True,
                       clip)
        # volume bars (bottom), then candles
        vmax = 0.0
        for i in idx:
            if math.isfinite(all_[i].v):
                vmax = max(vmax, all_[i].v)
        bw = max(2.0, (ax.X(5) - ax.X(0)) * 0.72)
        for i in idx:
            b = all_[i]
            x = ax.X(b.minute + 2.5)
            up = not (b.c < b.o)
            if full and vmax > 0 and math.isfinite(b.v):
                F.rect(box(x - bw / 2, ax.Y(ax.ymin), x + bw / 2, ax.Y(ax.ymin + (vol_top - ax.ymin) * b.v / vmax)),
                       color(TC_UP if up else TC_DOWN, 0.28), 1.0, clip, cls="volume")
            F.line([(x, ax.Y(b.l)), (x, ax.Y(b.h))], 0.9, color(TC_UP if up else TC_DOWN), 2.0, None, "butt", True,
                   clip, cls="wick")
            y0, y1 = ax.Y(min(b.o, b.c)), ax.Y(max(b.o, b.c))
            if y1 - y0 < 1:
                y1 = y0 + 1
            F.rect(box(x - bw / 2, y0, x + bw / 2, y1), color(TC_UP if up else TC_DOWN), 2.1, clip, cls="candle",
                   data={"minute": b.minute})

        def series(v, step):
            p = []
            for i in idx:
                x = ax.X(all_[i].minute + 2.5)
                if step and p and _fin(v[i]):
                    p.append((x, p[-1][1]))
                p.append((x, ax.Y(v[i]) if _fin(v[i]) else NAN))
            return p
        lines = ([(t.ma200, TC_MA200, 1.0, False), (t.ma50, TC_MA50, 1.0, False), (t.ema20, TC_EMA20, 1.0, False),
                  (t.ema9, TC_EMA9, 1.0, False), (t.vwap14, TC_VWAP, 1.2, True)] if full else
                 [(t.ema20, TC_EMA20, 1.3, False), (t.ema9, TC_EMA9, 1.3, False), (t.vwap_day, TC_VWAP, 1.6, False)])
        for v, col, w, step in lines:
            F.line(series(v, step), w, color(col), 3.0, None, "butt", True, clip)
            lv = v[idx[-1]]
            if _fin(lv):
                F.line([(ax.X(lb.minute + 2.5), ax.Y(lv)), (ax.ax_x(1), ax.Y(lv))], 0.8, color(col, 0.3), 2.9, None,
                       "butt", True, clip)
        # Parabolic SAR dots: green under the price (uptrend), red over it
        if full:
            for i in idx:
                if _fin(t.sar[i]) and ax.ymin <= t.sar[i] <= ax.ymax:
                    up = t.sar_tr[i] > 0
                    F.dot(ax.X(all_[i].minute + 2.5), ax.Y(t.sar[i]), 2.4, color(TC_UP if up else TC_DOWN),
                          color(TC_UP if up else TC_DOWN), 0.2, 3.5)
        # the last price: a dotted line and a tag on the right axis
        tags = []
        F.line([(ax.ax_x(0), ax.Y(lb.c)), (ax.ax_x(1), ax.Y(lb.c))], 0.7, color(C_MUTED, 0.8), 3.1, [1, 2], "butt",
               True, clip, cls="last")
        tags.append((ax.Y(lb.c), tc_price(lb.c), C_MUTED))
        lo_i = idx[0]
        for i in idx:
            if all_[i].l < all_[lo_i].l:
                lo_i = i
        if full:
            lx, ly = ax.X(all_[lo_i].minute + 2.5), ax.Y(all_[lo_i].l)
            F.dot(lx, ly, 3.0, color("#8c8c8c"), color("#8c8c8c"), 0.2, 6)
            ex, ey = lx + F.pt(14), ly - F.pt(10)
            F.line([(lx, ly), (lx, ey), (ex, ey)], 0.6, color("#8c8c8c"), 6, None, "butt", False)
            F.text(ex + F.pt(2), ey, tc_price(all_[lo_i].l), Font(7.5), color(C_MUTED), "left", "center", 6.1)
        hi_i = idx[0]
        for i in idx:
            if all_[i].h > all_[hi_i].h:
                hi_i = i
        hx, hy2 = ax.X(all_[hi_i].minute + 2.5), ax.Y(all_[hi_i].h)
        F.dot(hx, hy2, 4.5, color(C_PEAK), color("white"), 0.8, 6, cls="high")
        F.text(hx + F.pt(5), hy2 + F.pt(4), "high " + tc_price(all_[hi_i].h), Font(7.5 if full else 6.8),
               color(C_PEAK), "left", "bottom", 6.1)
        # the plan: labelled lines, a tag on the right axis (equal prices share one tag), BUY / SELL markers
        merged = []      # [price, words, colour]
        for key, word, col, dashed in LEVELS:
            v = fk(row, key)
            if v is None or not (full or on_card(word)):
                continue
            if ax.ymin <= v <= ax.ymax:
                F.line([(ax.ax_x(0), ax.Y(v)), (ax.ax_x(1), ax.Y(v))], 1.6 if dashed else 1.4, color(col, 0.9), 4.0,
                       [5, 3] if dashed else None, "butt", True, clip, cls="level", data={"name": word})
            done = False
            for mm in merged:
                if tc_price(mm[0]) == tc_price(v):
                    mm[1] += " / " + word
                    done = True
            if not done:
                merged.append([v, word, col])
        for v, words, col in merged:
            txt = words + " " + tc_price(v)
            if v > ax.ymax:
                tags.append((ax.ax_y(1), txt + " " + UP_ARROW, col))
            elif v < ax.ymin:
                tags.append((ax.ax_y(0) + F.pt(6), txt + " " + DOWN_ARROW, col))
            else:
                tags.append((ax.Y(v), txt, col))

        def marker(ws, key, word, col):
            v = fk(row, key)
            if v is None or not ws:
                return
            for w in ws:
                F.text(ax.X((w[0] + w[1]) / 2), ax.Y(v), word, Font(8 if full else 6.5, True), color("white"),
                       "center", "center", 6.5, 1.2, 0, 1.6, color(col, 0.95))
        marker(buy_w, "Buy_Start", "BUY", TC_BUY)
        marker(sell_w, "Sell_Target_1", "SELL", TC_SELL)
        # right axis tags, stacked so they never overlap
        tags.sort(key=lambda tg: -tg[0])
        gap, prev = F.pt(12.5 if full else 10.5), math.inf
        for y0, txt, col in tags:
            y = min(y0, prev - gap)
            prev = y
            F.text(ax.ax_x(1) + F.pt(4), y, txt, Font(8.5 if full else 7, True), color("white"), "left", "center", 7,
                   1.2, 0, 1.4, color(col, 0.95), cls="tag")
            if abs(y - y0) > 1:
                F.line([(ax.ax_x(1), y0), (ax.ax_x(1) + F.pt(4), y)], 0.5, color(col), 7, None, "butt", False)
        for y in yt:
            if vol_top <= y <= ax.ymax:
                F.text(ax.ax_x(0) - F.pt(4), ax.Y(y), tc_price(y), Font(8 if full else 6.8), color(C_MUTED), "right",
                       "center", cls="ytick")

        def frame(a, name):
            F.line([(a.ax_x(0), a.ax_y(0)), (a.ax_x(1), a.ax_y(0)), (a.ax_x(1), a.ax_y(1)), (a.ax_x(0), a.ax_y(1)),
                    (a.ax_x(0), a.ax_y(0))], 0.6, color("#bdbcb6"), 8, None, "butt", False, cls="frame",
                   data={"panel": name})
        frame(ax, "price")
        # the header: ticker, last and change; the extended session's last and change; interval; O H L C; legends
        hy, lx0 = head_top * F.H(), L * F.W()
        big, mid, sm = Font(14 if full else 10.5, True), Font(10.5 if full else 7.8), Font(8.8 if full else 7)
        ext_now = lb.minute < 570 or lb.minute >= 960
        base_last, ref = lb.c, all_[idx[0]].o
        if len(closes) >= 1:
            base_last = closes[-1][1]
        if len(closes) >= 2:
            ref = closes[-2][1]
        b1 = F.text(lx0, hy, rstr(row, "Ticker"), big, color(C_INK), "left", "top", cls="title")
        cx = b1.x1 + F.pt(8)

        def chg(last, base, x):
            d = last - base
            p = d / base * 100 if base else 0
            b = F.text(x, hy - F.pt(2), tc_price(last) + "  " + tc_signed(d, 2 if abs(d) >= 1 else 4) + "  " +
                       tc_signed(p, 2) + "%", mid, color(TC_UP if d >= 0 else TC_DOWN), "left", "top")
            return b.x1
        cx = chg(base_last, ref, cx)
        state = py_obj_str(get(row, "Entry_State")) if rtruthy(row, "Entry_State") else ""
        trend = py_obj_str(get(row, "Intraday_Trend")) if rtruthy(row, "Intraday_Trend") else ""
        if state or trend:
            st = ("intraday - " + state + ("; " + trend if trend else "") +
                  (" - peak broken" if rtruthy(row, "Peak_Broken") else ""))
            F.text(R * F.W() if full else L * F.W(), hy - F.pt(22) if full else hy - F.pt(27), st, sm, color(C_MUTED),
                   "right" if full else "left", "top")
        if ext_now and math.isfinite(base_last):
            bp = F.text(cx + F.pt(14), hy - F.pt(2), "Pre:" if lb.minute < 570 else "Post:", mid, color(C_MUTED),
                        "left", "top")
            chg(lb.c, base_last, bp.x1 + F.pt(4))
        row2 = hy - F.pt(22 if full else 15)
        tx = lx0
        if full:
            b = F.text(tx, row2, "5m", Font(sm.size, True), color(C_INK), "left", "top", 3, 1.2, 0, 1.2,
                       color("#e9e7f5"))
            tx = b.x1 + F.pt(10)
            d = lb.c - lb.o
            ohlc = ("O " + tc_price(lb.o) + "   H " + tc_price(lb.h) + "   L " + tc_price(lb.l) + "   C " +
                    tc_price(lb.c) + "   " + tc_signed(d, 2 if abs(d) >= 1 else 4) + "   Vol " + fmtf(lb.v, 0))
            F.text(tx + F.pt(10), row2, ohlc, sm, color(TC_UP if d >= 0 else TC_DOWN), "left", "top")
        ly = row2 - F.pt(14) if full else row2
        if not full:
            legs = [("", [("EMA 9", t.ema9, TC_EMA9), ("EMA 20", t.ema20, TC_EMA20), ("VWAP", t.vwap_day, TC_VWAP)])]
        else:
            legs = [("", [("EMA9", t.ema9, TC_EMA9), ("EMA20", t.ema20, TC_EMA20), ("MA50", t.ma50, TC_MA50),
                          ("MA200", t.ma200, TC_MA200), ("VWAP14", t.vwap14, TC_VWAP),
                          ("SAR", t.sar, TC_UP if t.sar_tr[idx[-1]] > 0 else TC_DOWN)])]
        for head, vals in legs:
            if not any(_fin(v[idx[-1]]) for _n, v, _c in vals):
                continue
            x = lx0
            if head:
                x = F.text(lx0, ly, head, sm, color(C_MUTED), "left", "top").x1 + F.pt(8)
            for name, v, col in vals:
                val = v[idx[-1]]
                if not _fin(val):
                    continue
                bb = F.text(x, ly, name + ": " + tc_price(val), sm, color(col), "left", "top")
                x = bb.x1 + F.pt(12)
            ly -= F.pt(12 if full else 11.5)
        lower = []
        if full:
            for pb, ptop in ((0.27, 0.38), (0.155, 0.255), (0.06, 0.14)):
                a = Axes(F, L, pb, R, ptop)
                a.xmin, a.xmax = x0, xend
                lower.append(a)
            m = lower[0]                 # MACD (12,26,9): 4 colour histogram, MACD and signal lines
            mlo, mhi = math.inf, -math.inf
            for i in idx:
                for v in (t.macd[i], t.sig[i], t.hist[i]):
                    if _fin(v):
                        mlo, mhi = min(mlo, v), max(mhi, v)
            if not mhi > mlo:
                mlo, mhi = -1.0, 1.0
            mp = (mhi - mlo) * 0.08
            m.ymin, m.ymax = mlo - mp, mhi + mp
            mc = m.box()
            for mm in xt:
                F.line([(m.X(mm), m.ax_y(0)), (m.X(mm), m.ax_y(1))], 0.4, color(C_GRID), 0.8, None, "butt", True, mc)
            if m.ymin < 0 < m.ymax:
                F.line([(m.ax_x(0), m.Y(0)), (m.ax_x(1), m.Y(0))], 0.5, color("#bdbcb6"), 1, None, "butt", True, mc)
            prevh = NAN
            for i in idx:
                h = t.hist[i]
                if not _fin(h):
                    prevh = h
                    continue
                rising = h >= prevh if _fin(prevh) else True
                col = ("#138a3e" if rising else "#8fd4a6") if h >= 0 else ("#f2a7a7" if rising else "#c62828")
                x = m.X(all_[i].minute + 2.5)
                F.rect(box(x - bw / 2, m.Y(0), x + bw / 2, m.Y(h)), color(col), 2, mc)
                prevh = h

            def mser(a, v):
                return [(a.X(all_[i].minute + 2.5), a.Y(v[i]) if _fin(v[i]) else NAN) for i in idx]
            F.line(mser(m, t.macd), 1.0, color("#1f5fd6"), 3, None, "butt", True, mc)
            F.line(mser(m, t.sig), 1.0, color("#ef8a17"), 3, None, "butt", True, mc)
            frame(m, "macd")
            li = idx[-1]
            F.text(m.ax_x(0) + F.pt(3), m.ax_y(1) - F.pt(2), "MACD (12,26,9)  MACD: " + tc_price(t.macd[li]) +
                   "  Signal: " + tc_price(t.sig[li]) + "  Hist: " + tc_price(t.hist[li]), Font(7), color(C_MUTED),
                   "left", "top", 9)
            s = lower[1]                 # StochRSI (3,3,14,14): %K, %D, the 80 / 20 band
            s.ymin, s.ymax = 0.0, 100.0
            sc = s.box()
            F.rect(box(s.ax_x(0), s.Y(20), s.ax_x(1), s.Y(80)), color(TC_BAND), 0.5, sc)
            for mm in xt:
                F.line([(s.X(mm), s.ax_y(0)), (s.X(mm), s.ax_y(1))], 0.4, color(C_GRID), 0.8, None, "butt", True, sc)
            for lvl in (20.0, 80.0):
                F.line([(s.ax_x(0), s.Y(lvl)), (s.ax_x(1), s.Y(lvl))], 0.5, color("#9e9ab8"), 1, [3, 2], "butt", True,
                       sc)
            F.line(mser(s, t.k), 1.0, color(TC_K), 3, None, "butt", True, sc)
            F.line(mser(s, t.d), 1.0, color(TC_D), 3, None, "butt", True, sc)
            frame(s, "stochrsi")
            F.text(s.ax_x(0) + F.pt(3), s.ax_y(1) - F.pt(2), "StochRSI (3,3,14,14)  %K: " + fmtf(t.k[li], 1) +
                   "  %D: " + fmtf(t.d[li], 1), Font(7), color(C_MUTED), "left", "top", 9)
            a = lower[2]                 # ADX (14)
            alo, ahi = math.inf, -math.inf
            for i in idx:
                if _fin(t.adx[i]):
                    alo, ahi = min(alo, t.adx[i]), max(ahi, t.adx[i])
            if not ahi > alo:
                alo, ahi = 0.0, 50.0
            a.ymin, a.ymax = max(0.0, alo - 3), ahi + 3
            acb = a.box()
            for mm in xt:
                F.line([(a.X(mm), a.ax_y(0)), (a.X(mm), a.ax_y(1))], 0.4, color(C_GRID), 0.8, None, "butt", True, acb)
            F.line(mser(a, t.adx), 1.1, color(TC_ADX), 3, None, "butt", True, acb)
            frame(a, "adx")
            F.text(a.ax_x(0) + F.pt(3), a.ax_y(1) - F.pt(2), "ADX (14)  ADX: " + fmtf(t.adx[li], 1), Font(7),
                   color(C_MUTED), "left", "top", 9)
        # the time axis (ET) under the lowest panel; the session times always labelled
        bot = lower[-1] if full else ax
        tf = Font(8.0 if full else 6.8)
        for lab in tc_time_labels(x0, xend, bot.X(x0 + 1) - bot.X(x0), F.measure("00:00", tf).w + F.pt(10 if full else 8)):
            F.text(bot.X(lab), bot.ax_y(0) - F.pt(4), tc_clock(lab), tf, color(C_MUTED), "center", "top", cls="xtick")
        upd = "5 min bars to " + tc_clock(lb.minute + 5) + " ET"
        if now_minute >= 0:
            cad = tc_cadence(now_minute)
            upd += ("  " + MIDDOT + "  next update ~" + tc_clock(tc_next_update(now_minute)) +
                    (" (every %d min now)" % cad if cad > 5 else ""))
        F.text(L * F.W(), bot.ax_y(0) - F.pt(16 if full else 13), upd, Font(7.5 if full else 6.2), color(C_MUTED),
               "left", "top")
        F.text(R * F.W(), bot.ax_y(0) - F.pt(16 if full else 23), CHART_DISCLAIMER, Font(7.5 if full else 6.2),
               color(C_MUTED), "right", "top")
        # the whole canvas is the saved area
        F.line([(0, 0), (F.W(), 0), (F.W(), F.H()), (0, F.H()), (0, 0)], 0.1, color("white"), 0, None, "butt", False)
        ok, crop = F.save(path)
        if not ok:
            return False
        if info is not None:
            _fill_info(info, crop, ax, [(word, fk(row, key), col) for key, word, col, _d in LEVELS
                                        if (full or on_card(word)) and fk(row, key) is not None
                                        and ax.ymin <= fk(row, key) <= ax.ymax])
        return True
    ok = draw(False, small_path, small_info)
    okf = draw(True, full_path, full_info)
    return ok and okf


def _fill_info(info, crop, ax, levels):
    info.width, info.height = int(round(crop.w())), int(round(crop.h()))
    info.plot_x0, info.plot_x1 = ax.ax_x(0) - crop.x0, ax.ax_x(1) - crop.x0
    info.plot_y0, info.plot_y1 = crop.y1 - ax.ax_y(1), crop.y1 - ax.ax_y(0)
    info.xmin, info.xmax, info.ymin, info.ymax = ax.xmin, ax.xmax, ax.ymin, ax.ymax
    info.levels = [(name, v, crop.y1 - ax.Y(v), col) for name, v, col in levels]


PLAN_LEVELS = (("Buy_Start", "#0ca30c", "-", "Start"), ("Stop_Exit", "#000000", "-", "Stop"),   # no Add line
               ("Sell_Target_1", "#eb6834", "--", "Sell T1"), ("Sell_Target_2", "#eb6834", "--", "Sell T2"),
               ("Sell_Target_3", "#eb6834", "--", "Sell T3"), ("Sell_Target_4", "#eb6834", ":", "Peak T4"))


def plan_session(phase):
    return {"pre": (240.0, 570.0), "regular": (570.0, 960.0), "post": (960.0, 1200.0)}.get(phase)


def plan_geometry(row, phase):
    """the plan chart's numbers, before any drawing: lines [(pct, (key, col, ls, label))], windows {label: (a, b)},
    shades, the path (grid, mid, low, high), ymin / ymax of the data. None when nothing to draw."""
    span = plan_session(phase)
    if span is None:
        return None
    lo, hi = span
    buy = fk(row, "Buy_Start")
    if not buy:
        return None
    s = scrub(row)

    def pctof(k):
        v = fk(row, k)
        return None if v is None else 100 * (v / buy - 1)
    lines, ys = [], []
    for lv in PLAN_LEVELS:
        v = 0.0 if lv[0] == "Buy_Start" else pctof(lv[0])
        if v is None:
            continue
        ys.append(v)
        lines.append((v, lv))
    if not ys:
        return None
    prefix = "PM_" if phase == "pre" else "AH_" if phase == "post" else ""
    spans = ([(prefix + "Buy_Window_Min", "#2a78d6", "buy (low)"), (prefix + "Sell_Window_Min", "#eb6834",
                                                                    "sell (high)")] if prefix else
             [("Entry_Window_Min", "#2a78d6", "buy (low)"), ("Peak_Window_Min", "#eb6834", "peak (high)"),
              ("Bounce_Window_Min", "#6250d6", "bounce")])
    wins, shades = {}, []
    for key, col, label in spans:
        w = get(s, key)
        if not isinstance(w, list) or len(w) != 2 or float(w[1]) < float(w[0]):
            continue
        a, b = max(float(w[0]), lo), min(float(w[1]), hi)
        if b > a:
            wins[label] = (a, b)
            shades.append((a, b, col))
    grid, mid, lowv, highv = [], [], [], []
    add, t1, t2, t4, ref = (pctof("Add_Price"), pctof("Sell_Target_1"), pctof("Sell_Target_2"),
                            pctof("Sell_Target_4"), pctof("Reference_Price"))
    if add is not None and t1 is not None and t2 is not None:
        sp = hi - lo
        bwi = wins.get("buy (low)")
        bx = (bwi[0] + bwi[1]) / 2 if bwi else lo + 0.3 * sp
        sxw = None
        for label in sorted(wins):
            if label == "buy (low)":
                continue
            c = (wins[label][0] + wins[label][1]) / 2
            if bwi is None or c > (bwi[0] + bwi[1]) / 2:
                sxw = c
                break
        sx = sxw if sxw is not None else max(bx + 0.3 * sp, lo + 0.65 * sp)
        sx = min(max(sx, bx + 0.1 * sp), hi - 0.03 * sp)
        open_v = ref if ref is not None else 0.0
        dip, top, peak = add / 2, (t1 + t2) / 2, t4 if t4 is not None else t2
        end = (t1 + dip) / 2
        knots = [(lo, open_v, open_v, open_v), (bx, dip, add, 0.0), (sx, top, t1, peak),
                 (hi, end, end - abs(top - dip) / 4, end + abs(top - dip) / 4)]
        for i in range(200):
            g = lo + (hi - lo) * i / 199.0
            grid.append(g)
            v = [0.0, 0.0, 0.0]
            for k in range(3):
                xa, xb = knots[k][0], knots[k + 1][0]
                if xa <= g <= xb:
                    tt = (g - xa) / (xb - xa) if xb > xa else 0
                    for c in range(3):
                        v[c] = knots[k][1 + c] + (knots[k + 1][1 + c] - knots[k][1 + c]) * (1 - math.cos(math.pi * tt)) / 2
            mid.append(v[0])
            lowv.append(min(v[1], v[2]))
            highv.append(max(v[1], v[2]))
        ys.append(min(lowv))
        ys.append(max(highv))
    return {"lo": lo, "hi": hi, "lines": lines, "wins": wins, "shades": shades, "grid": grid, "mid": mid,
            "low": lowv, "high": highv, "ymin": min(ys), "ymax": max(ys)}


def plan_chart(row, path, phase, now_minute, dpi=110.0, info=None):
    """one pick's plan on its session's axis, in % from the start price (no price in it): phase pre | regular | post"""
    g = plan_geometry(row, phase)
    if g is None:
        return False
    lo, hi, lines, wins, ymin, ymax = g["lo"], g["hi"], g["lines"], g["wins"], g["ymin"], g["ymax"]
    grid, mid, lowv, highv = g["grid"], g["mid"], g["low"], g["high"]
    F = Fig(9, 5.2, dpi)
    ax = Axes(F, 0.125, 0.11, 0.86, 0.88)
    ax.xmin, ax.xmax, ax.ymin, ax.ymax = lo, hi, ymin - 1.5, ymax + 1.5
    clip = ax.box()
    step, ilo, ihi = (30 if hi - lo <= 400 else 60), int(lo), int(hi)
    ticks = []
    t = ilo - ilo % step + (step if ilo % step else 0)
    while t <= ihi:
        ticks.append((float(t), "%d:%02d%s" % (((t % 1440) // 60 - 1 + 12) % 12 + 1, t % 60, "a" if t % 1440 < 720 else "p")))
        t += step
    for x, _l in ticks:
        F.line([(ax.X(x), ax.ax_y(0)), (ax.X(x), ax.ax_y(1))], 0.6, color("#e5e4df"), 0.5, None, "butt", True, clip)
    yt = max_n_ticks(ax.ymin, ax.ymax, 9)
    yl = scalar_labels(yt)
    for i, y in enumerate(yt):
        if y < ax.ymin or y > ax.ymax:
            continue
        F.line([(ax.ax_x(0), ax.Y(y)), (ax.ax_x(1), ax.Y(y))], 0.6, color("#e5e4df"), 0.5, None, "butt", True, clip)
        F.line([(ax.ax_x(0), ax.Y(y)), (ax.ax_x(0) - F.pt(3.5), ax.Y(y))], 0.8, color("#000000"), 2.6, None, "butt",
               False)
        F.text(ax.ax_x(0) - F.pt(5.5), ax.Y(y), yl[i], Font(10), color("#000000"), "right", "center", cls="ytick")
    for x, label in ticks:
        F.line([(ax.X(x), ax.ax_y(0)), (ax.X(x), ax.ax_y(0) - F.pt(3.5))], 0.8, color("#000000"), 2.6, None, "butt",
               False)
        F.text(ax.X(x), ax.ax_y(0) - F.pt(5.5), label, Font(7), color("#000000"), "center", "top", cls="xtick")
    F.line([(ax.ax_x(0), ax.ax_y(0)), (ax.ax_x(1), ax.ax_y(0))], 0.8, color("#000000"), 2.5, None, "projecting", False,
           cls="frame", data={"panel": "x"})
    F.line([(ax.ax_x(0), ax.ax_y(0)), (ax.ax_x(0), ax.ax_y(1))], 0.8, color("#000000"), 2.5, None, "projecting", False,
           cls="frame", data={"panel": "y"})
    for a, b, col in g["shades"]:
        F.rect(box(ax.X(a), ax.ax_y(0), ax.X(b), ax.ax_y(1)), color(col, 0.10), 1, clip, cls="window")
    for v, lv in lines:
        F.line([(ax.ax_x(0), ax.Y(v)), (ax.ax_x(1), ax.Y(v))], 1.0, color(lv[1], 0.8), 2, dashes(lv[2], 1.0), "butt",
               True, clip, cls="level", data={"name": lv[3]})
        F.text(ax.X(hi), ax.Y(v), " %s %s%%" % (lv[3], ("+" + fmtf(v, 1)) if v >= 0 else fmtf(v, 1)), Font(7),
               color(lv[1]), "left", "center", 3)
    if grid:
        poly = [(ax.X(grid[i]), ax.Y(lowv[i])) for i in range(len(grid))]
        poly += [(ax.X(grid[i]), ax.Y(highv[i])) for i in range(len(grid) - 1, -1, -1)]
        F.poly(poly, color("#1f5fd6", 0.10), 1, clip)
        F.line([(ax.X(grid[i]), ax.Y(mid[i])) for i in range(len(grid))], 1.6, color("#1f5fd6", 0.85), 3, None,
               "projecting", True, clip, cls="path")
    top_y, step_y = ymax + 1.2, (ymax - ymin) * 0.05 + 0.3
    last_a, row_n = None, 0
    for label, (a, _b) in sorted(wins.items(), key=lambda kv: kv[1][0]):
        col = "#2a78d6" if label == "buy (low)" else "#6250d6" if label == "bounce" else "#eb6834"
        row_n = row_n + 1 if (last_a is not None and a - last_a < 0.12 * (hi - lo)) else 0
        last_a = a
        F.text(ax.X(a), ax.Y(top_y - row_n * step_y), " " + label, Font(7), color(col), "left", "top", 3)
    if not wins:
        F.text(ax.X((lo + hi) / 2), ax.Y(ymax + 1.2), "no learned window: the path is the usual shape, trade the levels",
               Font(7, False, True), color("#52514e"), "center", "top", 3)
    if now_minute >= 0 and lo <= now_minute <= hi:
        m = float(now_minute)
        F.line([(ax.X(m), ax.ax_y(0)), (ax.X(m), ax.ax_y(1))], 0.8, color("#0b0b0b"), 4, None, "butt", True, clip,
               cls="now")
        F.text(ax.X(m), ax.Y(ymin - 1.0), " now", Font(7), color("#0b0b0b"), "left", "bottom", 4)
    state = py_obj_str(get(row, "Entry_State")) if truthy(get(row, "Entry_State")) else ""
    trend = py_obj_str(get(row, "Intraday_Trend")) if truthy(get(row, "Intraday_Trend")) else ""
    pname = "pre-market" if phase == "pre" else "day" if phase == "regular" else "after hours"
    title = py_obj_str(get(row, "Ticker")) + " plan (" + pname + ") - " + state + "; " + trend
    title = title.rstrip("; -")
    F.text(ax.ax_x(0), ax.ax_y(1) + F.pt(6), title, Font(11), color("#0b0b0b"), "left", "bottom", 3, cls="title")
    F.text(ax.ax_x(0) - F.pt(40), (ax.ax_y(0) + ax.ax_y(1)) / 2, "% from the start price", Font(10), color("#000000"),
           "center", "center", 3, 1.2, 90)
    if grid:                     # ax.legend(loc='lower left', fontsize=7, framealpha=0.85)
        em = F.pt(7)
        pad, gap, hl, tp = 0.4 * em, 0.5 * em, 2.0 * em, 0.8 * em
        a, b = F.measure("usual range", Font(7)), F.measure("OSA's typical path (learned)", Font(7))
        rowh = max(a.h, b.h)
        w, h = hl + tp + max(a.w, b.w) + 2 * pad, 2 * rowh + 0.5 * em + 2 * pad
        x0, y0 = ax.ax_x(0) + gap, ax.ax_y(0) + gap
        fb = box(x0, y0, x0 + w, y0 + h)
        F.rect(fb, color("#ffffff", 0.85), 5)
        F.line([(fb.x0, fb.y0), (fb.x1, fb.y0), (fb.x1, fb.y1), (fb.x0, fb.y1), (fb.x0, fb.y0)], 0.8,
               color("#cccccc", 0.85), 5.05, None, "butt", False)
        ytop = fb.y1 - pad - rowh / 2
        ybot = ytop - rowh - 0.5 * em
        sw = box(x0 + pad, ytop - 0.35 * em, x0 + pad + hl, ytop + 0.35 * em)
        F.rect(sw, color("#1f5fd6", 0.10), 5.1)
        F.line([(sw.x0, sw.y0), (sw.x1, sw.y0), (sw.x1, sw.y1), (sw.x0, sw.y1), (sw.x0, sw.y0)], 0.5,
               color("#1f5fd6", 0.10), 5.1, None, "butt", False)
        F.text(x0 + pad + hl + tp, ytop, "usual range", Font(7), color("#0b0b0b"), "left", "center", 5.1)
        F.line([(x0 + pad, ybot), (x0 + pad + hl, ybot)], 1.6, color("#1f5fd6", 0.85), 5.1, None, "butt", False)
        F.text(x0 + pad + hl + tp, ybot, "OSA's typical path (learned)", Font(7), color("#0b0b0b"), "left", "center",
               5.1)
    F.text(F.W() * 0.99, F.H() * 0.01, CHART_DISCLAIMER, Font(7), color("#52514e"), "right", "bottom", 3)
    ok, crop = F.save(path)
    if not ok:
        return False
    if info is not None:
        _fill_info(info, crop, ax, [(lv[3], v, lv[1]) for v, lv in lines])
    return True


# ---- the charts of a list ---------------------------------------------------------------------------------------
REL, AREL = "screeners/sip/reports/charts/", "screeners/sip/reports/archive/charts/"


def charts_dir(data_root):
    return data_root + "/screeners/sip/reports/charts"


def archive_charts_dir(data_root):
    return data_root + "/screeners/sip/reports/archive/charts"


_TICKER = re.compile(r"[A-Za-z0-9.\-]{1,12}", re.A)


def ticker_ok(t):
    return bool(_TICKER.fullmatch(t))


class DrawOptions:
    def __init__(self, dpi=110.0, archive=True, plan=True, click_map=True):
        self.dpi = dpi
        self.archive = archive      # the dated copy of each card chart
        self.plan = plan            # the plan charts
        self.click_map = click_map  # a summary timeline's click map (var/internal/..., sip_timelines.py)


class DrawResult:
    def __init__(self):
        self.files = []             # written, relative to the data root
        self.intraday = self.plan = self.failed = 0


def write_intraday_charts(data_root, rows, P, c, stamp, phase, opt, out):
    """per pick: each row with bars gets its two intraday charts and its Chart field (phase '' = the day list, pre /
    post = that session's list); the dated copy when opt.archive"""
    if not rows:
        return
    for r in rows:
        t = rstr(r, "Ticker")
        if not ticker_ok(t):
            continue
        b = P.bars_of(r)
        if not b:
            continue
        s = today_session(b, c.day)
        if not s:
            continue
        name = t + "_intraday" + ("_" + phase if phase else "") + ".svg"
        full = name[:-4] + "_full.svg"
        try:
            ok = trade_chart(r, b, s[0].day, phase, data_root + "/" + REL + name, data_root + "/" + REL + full,
                             opt.dpi, c.minute if c.day == s[0].day else -1)
        except (ValueError, TypeError, ZeroDivisionError, OverflowError):
            ok = False
        if not ok:
            out.failed += 1
            continue
        r["Chart"] = name
        out.intraday += 1
        out.files += [REL + name, REL + full]
        if opt.archive:
            arc = t + "_intraday_" + stamp + ".svg"
            try:
                os.makedirs(archive_charts_dir(data_root), exist_ok=True)
                shutil.copyfile(data_root + "/" + REL + name, data_root + "/" + AREL + arc)
                out.files.append(AREL + arc)
            except OSError:
                pass


def write_plan_charts(data_root, rows, lst, c, opt, out):
    """the public plan charts: lst = pre | regular | post (a session list) or blended (the day list, day axis)"""
    if not opt.plan or lst not in ("pre", "regular", "post", "blended"):
        return
    for r in rows:
        if not truthy(get(r, "Ticker")):
            continue
        t = py_obj_str(get(r, "Ticker"))
        if not ticker_ok(t):
            continue
        name = t + "_plan_" + lst + "_public.svg"
        try:
            ok = plan_chart(r, data_root + "/" + REL + name, "regular" if lst == "blended" else lst, c.minute, opt.dpi)
        except (ValueError, TypeError, ZeroDivisionError, OverflowError):
            ok = False
        if not ok:
            out.failed += 1
            continue
        out.plan += 1
        out.files.append(REL + name)
