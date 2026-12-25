# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""sip_timelines: the SIP lists' summary timelines (docs/sip_charts.md), drawn as SVG. One row per pick, under the
run's data root at the engine's paths with .svg in place of .png:

  screeners/sip/reports/charts/sip_daytrade_summary.svg                the day list across 4a-8p (the report)
  screeners/sip/reports/charts/sip_daytrade_summary_<pre|regular|post>.svg   a session list on its own hours
  screeners/sip/reports/charts/sip_daytrade_summary_night.svg          the overnight list (a price ladder per pick)
  screeners/sip/reports/archive/charts/<stem>_<stamp>.svg              the dated copy
  var/internal/screeners/sip/reports/charts/<stem>.json                a session / night chart's click map (never
                                                                       published)

Same layout, texts and colours as the engine. The timelines draw the start (buy) and Target 1 (sell) levels and,
overnight, the stop: no add level, so both list forms draw the same picture."""
import json
import math
import os
import shutil

from osa.charts import sip_charts as sc
from osa.charts.plot import Axes, Box, Fig, Font, color, dashes
from osa.data.sip.base import f, fk, fmtf, get, local, pct, py_round, rstr, rtruthy, truthy, write_file
from osa.data.sip.daytrade import day_text
from osa.data.sip.html import _rng, buy_sell_windows, py_str_of
from osa.data.sip.intraday import CLOSE_MIN, OPEN_MIN, ext_prefix

C_INK, C_MUTED, C_CHASE, C_ENTRY, C_PEAK = "#0b0b0b", "#52514e", "#d03b3b", "#2a78d6", "#eb6834"
C_BOUNCE, C_UP, C_DOWN = "#6250d6", "#0ca30c", "#d03b3b"
CHART_DISCLAIMER = sc.CHART_DISCLAIMER
WINDOW_NOTE = ("Bar length = how consistent the timing is: each bar spans the middle half of the times that low or "
               "high came on recent days.\nShort = it comes at about the same time most days; long = the time varies, so "
               "lean on the price levels more than the clock.")
NIGHT_NOTE = ("Overnight (8p-4a): only stocks with an overnight session at the broker. Very thin trading: limit orders "
              "only, size small.\nNo learned windows overnight, so each bar is a price ladder (its own scale): stop, buy "
              "and Target 1. The dot is the price now, coloured by its move since 8p.")
NIGHT_LADDER_NOTE = ("Each bar runs from its lowest to its highest price (stop, buy, Target 1 and the price now), so the "
                     "bars do not share a scale.\nA level is a limit price for the overnight session, not a time.")
CH_START, CH_END, LABEL_MIN_SEP, EXT_GAP, NOW_CLEAR = 4 * 60, 20 * 60, 58, 6, 34
LANE_PT, LANE_STEP_PT, ROW_PT, AXES_IN, BOTTOM_IN = 3.4, 3.8, 12.0, 9.6 * (0.97 - 0.1), 1.3
LABEL_PAD = 0.12


def trend_color(t):
    return {"Bullish": "#0ca30c", "Bearish": "#d03b3b", "Warmup": "#cfcec9"}.get(t, "#a3a29c")


class TimelineInfo:
    """what a timeline drew, for the tests: the SVG's size, its rows (top first) and the labelled levels"""

    def __init__(self):
        self.width = self.height = 0
        self.tickers = []
        self.labels = []
        self.window_bars = self.span_bars = self.ladders = 0
        self.legend = []
        self.title = ""
        self.axes = None        # (left, bottom, right, top fractions, xmin, xmax, ymin, ymax, figure W, H)
        self.crop = None


class LegendEntry:
    def __init__(self, col, label, dot=False, lw=6.0, ls="-", dot_pt=7.0):
        self.color, self.label, self.dot, self.lw, self.ls, self.dot_pt = col, label, dot, lw, ls, dot_pt


def legend(F, es, ncol, fs, handlelength, textpad, colspacing, ax_px, ay_px):
    """matplotlib's legend box: columns, handles + labels, 'upper center' under a point, no frame; its outer box"""
    em = F.pt(fs)
    font = Font(fs)
    n = len(es)
    nrows, large = n // ncol, n % ncol
    per = [nrows + 1 if c < large else nrows for c in range(ncol)]
    tl = [F.measure(e.label, font) for e in es]
    rowh = 0.0
    for t in tl:
        rowh = max(rowh, max(t.h, 0.7 * em))
    colw, k = [], 0
    for c in range(ncol):
        w = 0.0
        for _r in range(per[c]):
            w = max(w, handlelength * em + textpad * em + tl[k].w)
            k += 1
        colw.append(w)
    maxrows = max(per) if per else 0
    innerw = sum(colw[c] + (colspacing * em if c else 0) for c in range(len(colw)))
    innerh = maxrows * rowh + max(0, maxrows - 1) * 0.5 * em
    pad = 0.4 * em
    W, Hh, gap = innerw + 2 * pad, innerh + 2 * pad, 0.5 * em
    x0, y1 = ax_px - W / 2, ay_px - gap
    b = Box().add(x0, y1 - Hh).add(x0 + W, y1)
    F.add(5, lambda X, Y: "", b)
    k = 0
    cx = x0 + pad
    for c in range(ncol):
        cy = y1 - pad
        for _r in range(per[c]):
            e = es[k]
            mid, hx0, hx1 = cy - rowh / 2, cx, cx + handlelength * em
            if e.dot:
                F.dot((hx0 + hx1) / 2, mid, e.dot_pt, color(e.color), color("white"), 1.0, 5.1)
            else:
                F.line([(hx0, mid), (hx1, mid)], e.lw, color(e.color), 5.1, dashes(e.ls, e.lw), "projecting", False)
            F.text(hx1 + textpad * em, mid, e.label, font, color(C_INK), "left", "center", 5.1, cls="legend")
            cy -= rowh + 0.5 * em
            k += 1
        cx += colw[c] + colspacing * em
    return b


def label_arrow(F, tx, ty, px, py, text, c, info):
    """an annotate() label with the white label box at (tx, ty) (ha center, va top) and its '-|>' arrow to (px, py)"""
    tb = F.text(tx, ty, text, Font(6.5), c, "center", "top", 5, 1.1, 0, LABEL_PAD * 6.5, cls="label")
    cx, cy = (tb.x0 + tb.x1) / 2, (tb.y0 + tb.y1) / 2
    dx, dy, s = px - cx, py - cy, 1.0
    if dx != 0:
        s = min(s, (tb.w() / 2) / abs(dx))
    if dy != 0:
        s = min(s, (tb.h() / 2) / abs(dy))
    F.arrow(cx + dx * s, cy + dy * s, px, py, c, 0.8, 6.5, 5)
    if info is not None:
        info.labels.append(text)


def text_width(t, xspan, fs=6.5, bold=False, italic=False):
    m = Fig(1, 1, 72)
    return m.measure(t, Font(fs, bold, italic)).w * xspan / (AXES_IN * 72)


def timeline_frame(n):
    """(height inches, bottom, top fractions) for n rows"""
    base = 1.9 + 0.66 * n
    top_in, plot_in = 0.14 * base, base * (0.74 - 0.9 / (n + 2))
    height = top_in + plot_in + BOTTOM_IN
    return height, BOTTOM_IN / height, 1 - top_in / height


def legend_and_notes(F, ax, h, ncol, note, info):
    lg = legend(F, h, ncol, 7, 1.5, 0.9, 2.6, ax.ax_x(0.5), ax.ax_y(0) - F.pt(18))
    nb = F.text((lg.x0 + lg.x1) / 2, lg.y0 - F.pt(2), note, Font(7), color(C_MUTED), "center", "top", 3, 1.3)
    F.text(ax.ax_x(1.0), nb.y0 - F.pt(6), CHART_DISCLAIMER, Font(7), color(C_MUTED), "right", "top")
    if info is not None:
        info.legend += [e.label for e in h]


def session_window(w, lo, hi):
    """(a, b) clipped to [lo, hi], or None"""
    if not truthy(w):
        return None
    x, y = sc.num_at(w, 0), sc.num_at(w, 1)
    if x is None or y is None:
        return None
    a, b = max(x, lo), min(y, hi)
    return (a, b) if b >= a else None


def off_now(x, now, clear):
    if x is None or now is None or abs(x - now) >= clear:
        return x
    return now + clear if x >= now else now - clear


def label_xs(bc, scc, now, sep, clear, floor):
    bx, sx = off_now(bc, now, clear), off_now(scc, now, clear)
    if bx is None or sx is None or sx - bx >= sep:
        return bx, sx
    mid = (bc + scc) / 2
    b, s = mid - sep / 2, mid + sep / 2
    if now is not None and (abs(b - now) < clear or abs(s - now) < clear):
        left, right = s - (now - clear), (now + clear) - b
        if left <= right and b - left >= floor:
            b, s = b - left, s - left
        else:
            b, s = b + right, s + right
    return b, s


def extended_spans(r, bars, c):
    """the pre-market / after-hours context bars of today: [(a, b, move, label)]"""
    out = []
    if not bars:
        return out

    def isreg(x):
        return OPEN_MIN <= x.minute < CLOSE_MIN

    def today(x):
        return x.day == c.day and float(x.ts) <= c.now_s
    pre_base = after_base = None
    for x in bars:
        if isreg(x) and x.day < c.day:
            pre_base = x.c
        if isreg(x) and today(x):
            after_base = x.c
    for lo, hi, key, label in ((CH_START, OPEN_MIN, "PM_Change", "pre"), (CLOSE_MIN, CH_END, "AH_Change", "after")):
        mn, mx, last = 1 << 30, -1, float("nan")
        for x in bars:
            if today(x) and lo <= x.minute < hi:
                mn, mx, last = min(mn, x.minute), max(mx, x.minute), x.c
        if mx < 0:
            continue
        move = fk(r, key)
        base = pre_base if label == "pre" else after_base
        if move is None and base:
            m = last / base - 1
            if m == m:
                move = m
        out.append((mn, mx + 5, move, label))
    return out


def fmt_hour_minute(t):
    lt = local(t)
    h = lt.hour % 12 or 12
    return "%d:%02d %s" % (h, lt.minute, "AM" if lt.hour < 12 else "PM")


def day_long(d):
    return day_text(d) + ", " + str(d // 10000)


def session_date(rows, c):
    for r in rows:
        d = rstr(r, "Session_Day")
        if len(d) >= 10:
            try:
                return int(d[0:4] + d[5:7] + d[8:10])
            except ValueError:
                return 0
    return c.day


def rank_of(r):
    return (py_str_of(get(r, "DT_Rank")) if isinstance(r, dict) and "DT_Rank" in r else "") + "."


def timeline_heading(F, ax, title, c, note):
    y = ax.ax_y(1) + F.pt(27)
    F.text(ax.ax_x(0), y, title, Font(11.5, True), color(C_INK), "left", "bottom", cls="title")
    stamp = "Data as of " + fmt_hour_minute(int(math.floor(c.now_s))) + " ET, " + day_text(c.day)
    F.text(ax.ax_x(1), y, stamp, Font(9, True), color(C_INK), "right", "bottom")
    F.text(ax.ax_x(0), ax.ax_y(1) + F.pt(3), note, Font(7.5), color(C_MUTED), "left", "bottom", 3, 1.3)


def timeline_axis(F, ax, ticks):
    F.line([(ax.ax_x(0), ax.ax_y(0)), (ax.ax_x(1), ax.ax_y(0))], 0.8, color("#000000"), 2.5, None, "projecting", False,
           cls="frame", data={"panel": "x"})
    for x, label in ticks:
        F.line([(ax.X(x), ax.ax_y(0)), (ax.X(x), ax.ax_y(0) - F.pt(3.5))], 0.8, color("#000000"), 2.6, None, "butt",
               False)
        F.text(ax.X(x), ax.ax_y(0) - F.pt(7), label, Font(6.5), color("#000000"), "center", "top", cls="xtick")


def row_bar(F, ax, a, b, y, lw, c, z, cls="", data=None):
    F.line([(ax.X(a), ax.Y(y)), (ax.X(b), ax.Y(y))], lw, c, z, None, "butt", False, cls=cls, data=data)


def clock_tick(t):
    return "%d:%02d%s" % ((t % 1440 // 60 - 1 + 12) % 12 + 1, t % 60, "a" if t % 1440 < 720 else "p")


def buy_sell_labels(F, ax, r, y, half_row, lo, hi, now, sep, clear, floor, clamp, levels, info):
    """one row's buy / sell labels and arrows (the start price and Target 1: no add level); True when none"""
    bounce = buy_sell_windows(r)[4]
    bw = sw = None
    p = ext_prefix(rstr(r, "Session_Phase"))
    if p:
        bw = session_window(get(r, p + "_Buy_Window_Min"), lo, hi)
        sw = session_window(get(r, p + "_Sell_Window_Min"), lo, hi)
    else:
        e, pk, bo = _rng(r, "Entry_Window_Min"), _rng(r, "Peak_Window_Min"), _rng(r, "Bounce_Window_Min")
        if e:
            bw = session_window(get(r, "Entry_Window_Min"), lo, hi)
            bc0 = (e[0] + e[1]) / 2
            after = []
            if pk and (pk[0] + pk[1]) / 2 > bc0:
                after.append((pk[0], pk[1], "Peak_Window_Min"))
            if bo and (bo[0] + bo[1]) / 2 > bc0:
                after.append((bo[0], bo[1], "Bounce_Window_Min"))
            if after:
                best = after[0]
                for w in after:
                    if (w[0] + w[1]) / 2 < (best[0] + best[1]) / 2:
                        best = w
                sw = session_window(get(r, best[2]), lo, hi)
    bc = (bw[0] + bw[1]) / 2 if bw else None
    scc = (sw[0] + sw[1]) / 2 if sw else None
    sell_color = C_BOUNCE if bounce else C_PEAK
    bp, sp = fk(r, "Buy_Start"), fk(r, "Sell_Target_1")
    xs = label_xs(bc, scc, now, sep, clear, floor)
    if levels is not None:
        if bp is not None and bc is not None:
            levels.append(("buy", bp, bc))
        if sp is not None and scc is not None:
            levels.append(("T1", sp, scc))
    for cc, x, word, price, col in ((bc, xs[0], "buy", bp, C_ENTRY), (scc, xs[1], "sell", sp, sell_color)):
        if cc is None:
            continue
        if clamp:
            x = min(max(x, lo + sep / 2.5), hi - sep / 2.5)
        text = word + "\n" + fmtf(price, 2) if price is not None else word
        label_arrow(F, ax.X(x), ax.Y(y - 0.40), ax.X(cc), ax.Y(y - half_row), text, color(col), info)
    return bc is None and scc is None


def _axes_info(info, F, ax, crop):
    if info is not None:
        info.width, info.height = int(round(crop.w())), int(round(crop.h()))
        info.axes = (ax.l, ax.b, ax.r, ax.t, ax.xmin, ax.xmax, ax.ymin, ax.ymax, F.W(), F.H())
        info.crop = (crop.x0, crop.y1)


def _clock_ticks_session(lo, hi):
    step, ilo, ihi = (30 if hi - lo <= 400 else 60), int(lo), int(hi)
    tk = []
    t = ilo - ilo % step + (step if ilo % step else 0)
    while t <= ihi:
        tk.append(t)
        t += step
    if ilo not in tk:
        tk.insert(0, ilo)
    return [(float(t), clock_tick(t)) for t in tk]


def summary_timeline(rows, P, path, c, dpi=110.0, info=None):
    """the day list across 4a-8p; P: the run's bars (the pre-market / after-hours context bars), None when none"""
    if not rows:
        return False
    n = len(rows)
    height, bottom, top = timeline_frame(n)
    F = Fig(9.6, height, dpi)
    ax = Axes(F, 0.1, bottom, 0.97, top)
    ax.xmin, ax.xmax, ax.ymin, ax.ymax = CH_START - 112, CH_END + 150, -0.95, n - 0.4
    unit_pt = height * (top - bottom) * 72 / (ax.ymax - ax.ymin)
    lane_step, half_row = LANE_STEP_PT / unit_pt, ROW_PT / 2 / unit_pt
    now = float(c.minute)
    xspan = (CH_END + 150) - (CH_START - 112)
    for y in range(n):
        r = rows[n - 1 - y]
        if info is not None:
            info.tickers.insert(0, rstr(r, "Ticker"))
        trend = py_str_of(get(r, "Intraday_Trend")) if rtruthy(r, "Intraday_Trend") else "Sideways"
        row_bar(F, ax, CH_START, CH_END, y, ROW_PT, color("#eeeeea"), 1, "row", {"ticker": rstr(r, "Ticker")})
        spans = extended_spans(r, P.bars_of(r) if P is not None else None, c)
        for label, shown, x, ha in (("pre", now >= CH_START + 30, float(OPEN_MIN - EXT_GAP - 4), "right"),
                                    ("after", now >= CLOSE_MIN + 10, float(CLOSE_MIN + 14), "left")):
            if shown and not any(s[3] == label for s in spans):
                F.text(ax.X(x), ax.Y(y), label + ": no data", Font(6.5, False, True), color(C_MUTED), ha, "center", 3)
        for a, b, move, label in spans:
            col = C_UP if (move is None or move >= 0) else C_DOWN
            a, b = float(a), float(b)
            if label == "pre":
                b = min(b, float(OPEN_MIN - EXT_GAP))
            b = max(b, a + 5)
            row_bar(F, ax, a, b, y, ROW_PT - 2, color(col, 0.85), 2, "span", {"label": label})
            if info is not None:
                info.span_bars += 1
            if move is not None:
                text = label + " " + pct(move, 1, True)
                wide = text_width(text, xspan, 6.5, True) + 8
                dot_on_bar = a - 10 <= now <= b + 10
                room = (min(b, now - 10) if dot_on_bar else b) - a
                if room >= wide:
                    F.text(ax.X(a + 4), ax.Y(y), text, Font(6.5, True), color("white"), "left", "center", 3)
                elif label == "pre" and a - CH_START >= wide:
                    F.text(ax.X(a - 4), ax.Y(y), text, Font(6.5, True), color(col), "right", "center", 3)
                else:
                    x = b + 4 if not (b - 10 <= now <= b + wide) else now + 10
                    F.text(ax.X(x), ax.Y(y), text, Font(6.5, True), color(col), "left", "center", 3, 1.2, 0,
                           LABEL_PAD * 6.5)
        for key, col, lane in (("Entry_Window_Min", C_ENTRY, 1), ("Peak_Window_Min", C_PEAK, 0),
                               ("Bounce_Window_Min", C_BOUNCE, -1)):
            w = session_window(get(r, key), OPEN_MIN, CLOSE_MIN)
            if w:
                row_bar(F, ax, w[0], max(w[1], w[0] + 3), y + lane * lane_step, LANE_PT, color(col), 2, "window",
                        {"name": key})
                if info is not None:
                    info.window_bars += 1
        buy_sell_labels(F, ax, r, y, half_row, OPEN_MIN, CLOSE_MIN, now, LABEL_MIN_SEP, NOW_CLEAR, OPEN_MIN - 15, False,
                        None, info)
        F.dot(ax.X(now), ax.Y(y), math.sqrt(40.0), color(trend_color(trend)), color("white"), 1.5, 4, cls="now")
        F.text(ax.X(CH_START - 78), ax.Y(y), rank_of(r), Font(8), color(C_INK), "right", "center")
        F.text(ax.X(CH_START - 72), ax.Y(y), rstr(r, "Ticker"), Font(8), color(C_INK), "left", "center", cls="ticker")
        F.text(ax.X(CH_END + 52), ax.Y(y), py_str_of(get(r, "Entry_State")) if "Entry_State" in r else "", Font(7),
               color(C_MUTED), "left", "center")
    clip = ax.box()
    for m in (OPEN_MIN, CLOSE_MIN):
        F.line([(ax.X(m), ax.ax_y(0)), (ax.X(m), ax.ax_y(1))], 0.8, color("#cfcec9"), 0, dashes("--", 0.8),
               "projecting", True, clip)
    F.line([(ax.X(now), ax.ax_y(0)), (ax.X(now), ax.ax_y(1))], 0.8, color(C_INK), 0, None, "projecting", True, clip)
    ticks = [(float(t), str((t // 60 - 1) % 12 + 1) + ("a" if t < 720 else "p")) for t in range(CH_START, CH_END + 60, 60)]
    timeline_axis(F, ax, ticks)
    title = "Day trade top %d - %s" % (n, day_long(session_date(rows, c)))
    if info is not None:
        info.title = title
    timeline_heading(F, ax, title, c,
                     "Buy and sell in the regular session only (9:30a-4p): buy the dip in the entry (low) window, sell "
                     "the first high after it (the peak, or the bounce for a gap-and-fade).\nPre-market / after hours "
                     "bars are context only. The dot is the price now, coloured by intraday trend.")
    legend_and_notes(F, ax, [LegendEntry(C_UP, "pre-market / after hours: up"),
                             LegendEntry(C_DOWN, "pre-market / after hours: down"),
                             LegendEntry(C_ENTRY, "entry (low) = buy"), LegendEntry(C_PEAK, "peak (session high)"),
                             LegendEntry(C_BOUNCE, "bounce (2nd high)"),
                             LegendEntry(trend_color("Bullish"), "now: trend up", True),
                             LegendEntry(trend_color("Bearish"), "now: trend down", True),
                             LegendEntry(trend_color("Sideways"), "now: sideways (gray)", True)], 4, WINDOW_NOTE, info)
    ok, crop = F.save(path)
    if not ok:
        return False
    _axes_info(info, F, ax, crop)
    return True


SESSION_SPECS = {
    "pre": (240.0, 570.0, "Pre-market top", "PM_Change",
            "Pre-market (4:00-9:30a): buy the dip in the usual pre-market low window, sell into the high that usually "
            "follows it.\nThin trading: limit orders only. Levels and times come from each stock's own pre-market bars."),
    "post": (960.0, 1200.0, "After-hours top", "AH_Change",
             "After hours (4p-8p): buy the dip in the usual after-hours low window, sell into the high that usually "
             "follows it.\nThin trading: limit orders only. Levels and times come from each stock's own after-hours "
             "bars."),
    "regular": (570.0, 960.0, "Day top", "Change",
                "Regular session (9:30a-4p): buy the dip in the entry (low) window, sell the first high after it (the "
                "peak, or the bounce for a gap-and-fade).\nThe dot is the price now, coloured by intraday trend."),
}


def session_timeline(rows, path, json_path, c, phase, dpi=110.0, info=None):
    """one session list (phase pre | regular | post) on its own hours, + its click map at json_path ("" = none)"""
    if not rows or phase not in SESSION_SPECS:
        return False
    lo, hi, title0, move_key, note = SESSION_SPECS[phase]
    k = (hi - lo) / (CH_END - CH_START)
    sep, clear = LABEL_MIN_SEP * k * 1.6, NOW_CLEAR * k * 1.6
    n = len(rows)
    height, bottom, top = timeline_frame(n)
    F = Fig(9.6, height, dpi)
    ax = Axes(F, 0.1, bottom, 0.97, top)
    ax.xmin, ax.xmax, ax.ymin, ax.ymax = lo - 0.117 * (hi - lo), hi + 0.16 * (hi - lo), -0.95, n - 0.4
    unit_pt = height * (top - bottom) * 72 / (ax.ymax - ax.ymin)
    lane_step, half_row = LANE_STEP_PT / unit_pt, ROW_PT / 2 / unit_pt
    now_min = float(c.minute)
    in_session = lo <= now_min <= hi
    xspan = (hi - lo) * (1 + 0.117 + 0.16)
    pad = 10 * xspan / (AXES_IN * 72)
    if phase == "regular":
        lanes = [("Entry_Window_Min", C_ENTRY, 1), ("Peak_Window_Min", C_PEAK, 0), ("Bounce_Window_Min", C_BOUNCE, -1)]
    else:
        p = "PM" if phase == "pre" else "AH"
        lanes = [(p + "_Buy_Window_Min", C_ENTRY, 1), (p + "_Sell_Window_Min", C_PEAK, 0)]
    clicks = []
    for y in range(n):
        r = rows[n - 1 - y]
        if info is not None:
            info.tickers.insert(0, rstr(r, "Ticker"))
        trend = py_str_of(get(r, "Intraday_Trend")) if rtruthy(r, "Intraday_Trend") else "Sideways"
        row_bar(F, ax, lo, hi, y, ROW_PT, color("#eeeeea"), 1, "row", {"ticker": rstr(r, "Ticker")})
        for key, col, lane in lanes:
            w = session_window(get(r, key), lo, hi)
            if w:
                row_bar(F, ax, w[0], max(w[1], w[0] + 3 * k), y + lane * lane_step, LANE_PT, color(col), 2, "window",
                        {"name": key})
                if info is not None:
                    info.window_bars += 1
        ck = {"ticker": rstr(r, "Ticker"), "y": y, "levels": [], "scale": None}
        none = buy_sell_labels(F, ax, r, y, half_row, lo, hi, now_min if in_session else None, sep, clear, lo, True,
                               ck["levels"], info)
        clicks.append(ck)
        if none:
            text = "no learned window: trade the levels only"
            half, x, ha = text_width(text, xspan, 6.5, False, True) / 2, (lo + hi) / 2, "center"
            if in_session and abs(now_min - x) < half + pad:
                if hi - now_min - pad >= 2 * half or now_min - lo < hi - now_min:
                    x, ha = now_min + pad, "left"
                else:
                    x, ha = now_min - pad, "right"
            F.text(ax.X(x), ax.Y(y), text, Font(6.5, False, True), color(C_MUTED), ha, "center", 3, 1.2, 0,
                   LABEL_PAD * 6.5)
        if in_session:
            F.dot(ax.X(now_min), ax.Y(y), math.sqrt(40.0), color(trend_color(trend)), color("white"), 1.5, 4, cls="now")
        F.text(ax.X(lo - 0.081 * (hi - lo)), ax.Y(y), rank_of(r), Font(8), color(C_INK), "right", "center")
        F.text(ax.X(lo - 0.075 * (hi - lo)), ax.Y(y), rstr(r, "Ticker"), Font(8), color(C_INK), "left", "center",
               cls="ticker")
        mv = fk(r, move_key)
        right = ((pct(mv, 1, True) + "  ") if mv is not None else "") + (
            py_str_of(get(r, "Entry_State")) if rtruthy(r, "Entry_State") else "")
        F.text(ax.X(hi + 0.03 * (hi - lo)), ax.Y(y), right, Font(7), color(C_MUTED), "left", "center")
    clip = ax.box()
    if in_session:
        F.line([(ax.X(now_min), ax.ax_y(0)), (ax.X(now_min), ax.ax_y(1))], 0.8, color(C_INK), 0, None, "projecting",
               True, clip)
    timeline_axis(F, ax, _clock_ticks_session(lo, hi))
    title = "%s %d - %s" % (title0, n, day_long(session_date(rows, c)))
    if info is not None:
        info.title = title
    timeline_heading(F, ax, title, c, note)
    if phase == "regular":
        h = [LegendEntry(C_ENTRY, "entry (low) = buy"), LegendEntry(C_PEAK, "peak (session high)"),
             LegendEntry(C_BOUNCE, "bounce (2nd high)")]
    else:
        h = [LegendEntry(C_ENTRY, "session low = buy"), LegendEntry(C_PEAK, "high after the low = sell")]
    h += [LegendEntry(trend_color("Bullish"), "now: trend up", True),
          LegendEntry(trend_color("Bearish"), "now: trend down", True),
          LegendEntry(trend_color("Sideways"), "now: sideways (gray)", True)]
    legend_and_notes(F, ax, h, 3 if phase == "regular" else 5, WINDOW_NOTE, info)
    ok, crop = F.save(path)
    if not ok:
        return False
    _axes_info(info, F, ax, crop)
    return write_click_map(json_path, path, phase, ax, crop, clicks, False)


def write_click_map(json_path, path, phase, ax, crop, clicks, with_scale):
    """the click map: SVG pixels of each row's band and levels (x from the left, y from the top). The key that names
    the image stays "png", as in the engine's click map, so one reader reads both."""
    if not json_path:
        return True

    def px(x, y):
        return py_round(ax.X(x) - crop.x0, 1), py_round(crop.y1 - ax.Y(y), 1)
    rows = []
    for ck in clicks:
        o = {"levels": [{"name": n, "price": p, "x": px(x, ck["y"])[0]} for n, p, x in ck["levels"]],
             "scale": None, "ticker": ck["ticker"], "y0": px(0, ck["y"] + 0.45)[1], "y1": px(0, ck["y"] - 0.45)[1]}
        if with_scale and ck["scale"] is not None:
            x0, p0, x1, p1 = ck["scale"]
            o["scale"] = {"p0": p0, "p1": p1, "x0": px(x0, ck["y"])[0], "x1": px(x1, ck["y"])[0]}
        rows.append(o)
    cm = {"height": int(round(crop.h())), "phase": phase, "png": os.path.basename(path), "rows": rows, "version": 1,
          "width": int(round(crop.w()))}
    return write_file(json_path, json.dumps(cm, indent=1, ensure_ascii=False) + "\n")


def _fmt_level(v):
    x = f(v)
    if x is None:
        return ""
    return fmtf(x, 4 if x < 1 else 2)


def night_chart_rows(rows, history):
    """the night chart's rows: the move since 8 PM from tonight's quote history ({"quotes": {T: {"q", "base"}}}), the
    levels text and the trend of the drift; with no history the list's own Session_Move"""
    out = []
    for r in rows:
        t = rstr(r, "Ticker")
        moves = []
        for h in history:
            if not isinstance(h, dict) or not isinstance(h.get("quotes"), dict) or t not in h["quotes"]:
                continue
            p = h["quotes"][t]
            if isinstance(p, dict) and truthy(get(p, "q")) and truthy(get(p, "base")):
                q, b = f(p["q"]), f(p["base"])
                if q is not None and b:
                    moves.append(q / b - 1)
        drift = moves[-1] - moves[0] if len(moves) > 1 else (moves[-1] if moves else 0.0)
        levels = ""
        for k in ("Buy_Start", "Sell_Target_1"):
            x = _fmt_level(get(r, k))
            if x:
                levels += (" > " if levels else "") + x
        stop = _fmt_level(get(r, "Stop_Exit"))
        if stop:
            levels += (", " if levels else "") + "stop " + stop
        o = {"Ticker": t, "DT_Rank": get(r, "DT_Rank"), "Session_Day": get(r, "Session_Day"),
             "Session_Move": moves[-1] if moves else get(r, "Session_Move"), "Entry_State": levels,
             "Intraday_Trend": "Bullish" if drift > 0.005 else "Bearish" if drift < -0.005 else "Sideways"}
        for k in ("Buy_Start", "Stop_Exit", "Sell_Target_1", "Night_Last"):
            o[k] = get(r, k)
        out.append(o)
    return out


NIGHT_LEVELS = (("Stop_Exit", "stop", C_CHASE), ("Buy_Start", "buy", C_ENTRY), ("Sell_Target_1", "T1", C_PEAK))


def night_ladder(r, lo, hi):
    """one row's price ladder: (levels [(price, i)], p_lo, p_hi, x_of) or None when it is not drawn"""
    lv = []
    for i, (key, _w, _c) in enumerate(NIGHT_LEVELS):
        p = fk(r, key)
        if p is None:
            return None
        lv.append((p, i))
    last = fk(r, "Night_Last")
    p_lo, p_hi = min(x[0] for x in lv), max(x[0] for x in lv)
    if last is not None:
        p_lo, p_hi = min(p_lo, last), max(p_hi, last)
    if not p_hi > p_lo:
        return None
    margin = 0.08 * (hi - lo)

    def x_of(p):
        return lo + margin + (p - p_lo) / (p_hi - p_lo) * (hi - lo - 2 * margin)
    return lv, p_lo, p_hi, x_of


def night_timeline(rows, path, json_path, c, dpi=110.0, info=None):
    """the overnight list: rows from night_chart_rows; + its click map at json_path ("" = none)"""
    if not rows:
        return False
    lo, hi = 20 * 60.0, 28 * 60.0
    k = (hi - lo) / (CH_END - CH_START)
    sep = LABEL_MIN_SEP * k * 1.6
    n = len(rows)
    height, bottom, top = timeline_frame(n)
    F = Fig(9.6, height, dpi)
    ax = Axes(F, 0.1, bottom, 0.97, top)
    ax.xmin, ax.xmax, ax.ymin, ax.ymax = lo - 0.117 * (hi - lo), hi + 0.16 * (hi - lo), -0.95, n - 0.4
    unit_pt = height * (top - bottom) * 72 / (ax.ymax - ax.ymin)
    half_row = ROW_PT / 2 / unit_pt
    clicks, ladders = [], 0
    now_min = c.minute
    if now_min < lo:
        now_min += 24 * 60
    in_session = lo <= now_min <= hi
    for y in range(n):
        r = rows[n - 1 - y]
        if info is not None:
            info.tickers.insert(0, rstr(r, "Ticker"))
        trend = py_str_of(get(r, "Intraday_Trend")) if rtruthy(r, "Intraday_Trend") else "Sideways"
        row_bar(F, ax, lo, hi, y, ROW_PT, color("#eeeeea"), 1, "row", {"ticker": rstr(r, "Ticker")})
        ck = {"ticker": rstr(r, "Ticker"), "y": y, "levels": [], "scale": None}
        lad = night_ladder(r, lo, hi)
        if lad is not None:
            lv, p_lo, p_hi, x_of = lad
            ladders += 1
            xs = [x_of(p) for p, _i in lv]
            row_bar(F, ax, min(xs), max(xs), y, 2, color("#c9c8c2"), 2, "ladder", {"ticker": rstr(r, "Ticker")})
            order = sorted(range(3), key=lambda i: xs[i])
            lx = [xs[i] for i in order]
            for j in range(1, len(lx)):
                lx[j] = max(lx[j], lx[j - 1] + sep)
            over = lx[-1] - (hi - sep / 2.5)
            if over > 0:
                lx = [x - over for x in lx]
            for j in range(len(lx) - 2, -1, -1):
                lx[j] = min(lx[j], lx[j + 1] - sep)
            for j, i in enumerate(order):
                _key, word, col = NIGHT_LEVELS[lv[i][1]]
                F.line([(ax.X(xs[i]), ax.Y(y - half_row)), (ax.X(xs[i]), ax.Y(y + half_row))], 2.2, color(col), 3, None,
                       "butt", False, cls="level", data={"name": word, "ticker": rstr(r, "Ticker")})
                label_arrow(F, ax.X(lx[j]), ax.Y(y - 0.40), ax.X(xs[i]), ax.Y(y - half_row),
                            word + "\n" + fmtf(lv[i][0], 2), color(col), info)
            for i in range(3):
                ck["levels"].append((NIGHT_LEVELS[lv[i][1]][1], lv[i][0], xs[i]))
            last = fk(r, "Night_Last")
            if last is not None:
                F.dot(ax.X(x_of(last)), ax.Y(y), math.sqrt(40.0), color(trend_color(trend)), color("white"), 1.5, 4,
                      cls="now")
            ck["scale"] = (x_of(p_lo), p_lo, x_of(p_hi), p_hi)
        else:
            F.text(ax.X((lo + hi) / 2), ax.Y(y), "no learned window: trade the levels only", Font(6.5, False, True),
                   color(C_MUTED), "center", "center", 3, 1.2, 0, LABEL_PAD * 6.5)
            if in_session:
                F.dot(ax.X(now_min), ax.Y(y), math.sqrt(40.0), color(trend_color(trend)), color("white"), 1.5, 4,
                      cls="now")
        clicks.append(ck)
        F.text(ax.X(lo - 0.081 * (hi - lo)), ax.Y(y), rank_of(r), Font(8), color(C_INK), "right", "center")
        F.text(ax.X(lo - 0.075 * (hi - lo)), ax.Y(y), rstr(r, "Ticker"), Font(8), color(C_INK), "left", "center",
               cls="ticker")
        mv = fk(r, "Session_Move")
        right = ((pct(mv, 1, True) + "  ") if mv is not None else "") + (
            py_str_of(get(r, "Entry_State")) if rtruthy(r, "Entry_State") else "")
        F.text(ax.X(hi + 0.03 * (hi - lo)), ax.Y(y), right, Font(7), color(C_MUTED), "left", "center")
    if info is not None:
        info.ladders = ladders
    clip = ax.box()
    if in_session and not ladders:
        F.line([(ax.X(now_min), ax.ax_y(0)), (ax.X(now_min), ax.ax_y(1))], 0.8, color(C_INK), 0, None, "projecting",
               True, clip)
    if not ladders:
        timeline_axis(F, ax, [(float(t), clock_tick(t)) for t in range(int(lo), int(hi) + 1, 60)])
    title = "Overnight top %d - %s" % (n, day_long(session_date(rows, c)))
    if info is not None:
        info.title = title
    timeline_heading(F, ax, title, c, NIGHT_NOTE)
    if ladders:
        h = [LegendEntry(C_CHASE, "stop"), LegendEntry(C_ENTRY, "buy"), LegendEntry(C_PEAK, "Target 1")]
    else:
        h = [LegendEntry(C_ENTRY, "session low = buy"), LegendEntry(C_PEAK, "high after the low = sell")]
    h += [LegendEntry(trend_color("Bullish"), "now: trend up", True),
          LegendEntry(trend_color("Bearish"), "now: trend down", True),
          LegendEntry(trend_color("Sideways"), "now: sideways (gray)", True)]
    legend_and_notes(F, ax, h, 5, NIGHT_LADDER_NOTE if ladders else "", info)
    ok, crop = F.save(path)
    if not ok:
        return False
    _axes_info(info, F, ax, crop)
    return write_click_map(json_path, path, "night", ax, crop, clicks, True)


def summary_chart_name(phase):
    """sip_daytrade_summary[_<phase>].svg"""
    return "sip_daytrade_summary.svg" if not phase else "sip_daytrade_summary_" + phase + ".svg"


def write_summary_chart(data_root, rows, P, c, stamp, phase, opt, out, info=None):
    """the summary step: phase '' = the day list, pre | regular | post = that session's list, night = the overnight
    list (rows from night_chart_rows). Writes the chart, its dated copy (opt.archive, when stamp is set) and a
    session / night chart's click map; files relative to data_root."""
    if not rows:
        return False
    rel, arel = sc.REL, sc.AREL
    name = summary_chart_name(phase)
    stem = name[:-4]
    svg = data_root + "/" + rel + name
    json_rel = "var/internal/" + rel + stem + ".json" if opt.click_map else ""
    jp = data_root + "/" + json_rel if json_rel else ""
    try:
        if not phase:
            ok = summary_timeline(rows, P, svg, c, opt.dpi, info)
        elif phase == "night":
            ok = night_timeline(rows, svg, jp, c, opt.dpi, info)
        else:
            ok = session_timeline(rows, svg, jp, c, phase, opt.dpi, info)
    except (ValueError, TypeError, ZeroDivisionError, OverflowError):
        ok = False
    if not ok:
        out.failed += 1
        return False
    out.files.append(rel + name)
    if phase and json_rel:
        out.files.append(json_rel)
    if opt.archive and stamp:
        arc = arel + stem + "_" + stamp + ".svg"
        try:
            os.makedirs(data_root + "/" + arel, exist_ok=True)
            shutil.copyfile(svg, data_root + "/" + arc)
            out.files.append(arc)
        except OSError:
            pass
    return True
