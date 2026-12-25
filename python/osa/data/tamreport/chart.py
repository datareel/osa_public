# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""chart: the TAM report charts, the twin of the engine's cpp/src/data/tamreport/tam_chart.cpp / tam_chart.h (old_osa
cpp/osa_tam_report/tam_chart.h ported unchanged, CHANGELOG A218), drawn as SVG on python/osa/charts/plot.py (the twin
of cpp/src/charts/chart_plot.h) where the engine draws PNG files with cairo + pango:

  plot_trend_chart          the five panel trend chart (price with SAR, VWAP, SMA 50 / 200, EMA 9 / 20, the trend
                            shading, the forecast zone and projected path, the price targets, catalysts, earnings and
                            the options implied move; MACD; RSI; ADX / +DI / -DI; the trend score), 15 x 17 inches at
                            110 dpi (1650 x 1870 pixels)
  plot_gamma_chart          the options positioning chart (open interest and net gamma exposure by strike), 14 x 9
                            inches at 110 dpi (1540 x 990)
  plot_gamma_public_chart   A221: the derived-only options chart for the public upload, 14 x 7 inches at 110 dpi
                            (1540 x 770): the net gamma exposure by strike, the price, the walls and the squeeze
                            verdicts; no vendor raw number (no open interest, no short % of float, no days to cover,
                            no short interest pattern)

The same figure sizes, panels, colours, line widths, texts and z order as the engine; the whole figure is saved (the
engine's save_full: no tight crop). The caller names the file (it ends in .svg); the engine's file names
(<SYM>_trend_<stamp>.png, ...) are the caller's. There is no pixel comparison with the engine's PNG (docs/sip_charts.md
"How the SVG differs"): the tests check the geometry. Elements carry a class and data-* values (the tests read them):
spine (data-panel, data-side), series (data-panel, data-name), sar, shade, future, level / level-label (data-name,
data-price), projection, projection-end, move, catalyst / catalyst-mark / catalyst-label (data-number), earnings /
earnings-label, hist, score, ref (data-panel, data-value), bar (data-panel, data-strike, data-kind), price, call-wall,
put-wall, grid, xtick, ytick, ylabel, xlabel, title, legend, legend-frame and footer.

A238: what both gamma charts draw (gamma_plot: a thin chain draws every strike with open interest or gamma); A239:
each bar's width from its nearest drawn neighbour (no two bars overlap) and the header's wording from the whole chain.

NOTICE: Rules based estimate from public market data. It is not financial advice."""
import bisect
import math
import re

from osa.charts import plot as charts
from osa.charts.plot import Fig, Font, RGBA, box
from osa.data.hold_data import htime
from osa.data.hold_data.pyfmt import fixed, gfmt, pctf, py_str

from .analysis import div, future_index
from .frame import isnum, jget, lower

NAN = float("nan")
INF = float("inf")

SAR_UP, SAR_DOWN, VWAP_C, SMA_200, SMA_50 = "#0ca30c", "#d03b3b", "#e6b800", "#000000", "#1f5fd6"
EMA_9, EMA_20, CLOSE, INK, MUTED, GRID = "#8c8c8c", "#b39ddb", "#eb6834", "#0b0b0b", "#52514e", "#e5e4df"
LINE_1, LINE_2, BULLISH, BEARISH, SIDEWAYS = "#2a78d6", "#eb6834", "#0ca30c", "#d03b3b", "#a3a29c"
BUY, SELL, STOP, PROJECTION, FUTURE = "#0ca30c", "#d03b3b", "#000000", "#6250d6", "#f1f0ed"
CATALYST, EARNINGS, MOVE, CALL_WALL, PUT_WALL = "#6250d6", "#000000", "#2a78d6", "#e87ba4", "#1baf7a"
SQUEEZE, CALLS, PUTS = "#d98c00", "#2a78d6", "#eb6834"

CHART_DISCLAIMER = "Rules based estimate - not financial advice"

# A238 / A239 (tam_chart.h)
kThinActive = 4
kThinWidthCap, kOneStrikeWidth, kHiddenGammaNote = 0.2, 0.1, 0.01


class TrendInputs:
    """the trend chart's inputs (tam_chart.h TrendInputs)"""

    def __init__(self):
        self.symbol, self.generated, self.interval = "", "", "1d"
        self.intraday = False            # bars shorter than a day: time stamps on the title and the time axis
        self.b = None                    # analysis.Bars
        self.a = None                    # analysis.Analysis
        self.f = {}                      # the forecast with the final action and the reason with the notes
        self.levels_extra = []           # (name, price, color)
        self.title_extra = ""
        self.catalysts = None            # frame.Frame
        self.next_earnings = ""          # 'YYYY-MM-DD HH:MM:SS' or ''
        self.options = {}
        self.plot_bars, self.score_threshold, self.adx_threshold = 300, 3, 20.0
        self.future_bars = 1             # len(future)


def col(h, a=1.0):
    return charts.color(h, a)


def _num(v):
    return float(v) if isnum(v) else NAN


def fmt2(v):
    return fixed(v, 2)


def median_of(v):
    if not v:
        return NAN
    v = sorted(v)
    k = len(v) // 2
    return v[k] if len(v) % 2 else (v[k - 1] + v[k]) / 2


def int_ticks(vmin, vmax, nbins):
    """MaxNLocator(nbins, integer=True) with its default steps [1, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10] (the time axis)"""
    dv = vmax - vmin
    if dv <= 0:
        return [vmin]
    scale = math.pow(10, math.floor(math.log10(dv / nbins)))
    steps = set()
    for m in (0.1, 1.0, 10.0):
        for b in (1, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10):
            st = b * m * scale
            if st >= 1 and math.floor(st) == st:
                steps.add(st)
    steps = sorted(steps)
    raw = dv / nbins
    istep = len(steps) - 1
    for i, st in enumerate(steps):
        if st >= raw:
            istep = i
            break
    ticks = []
    for i in range(istep, -1, -1):
        st = steps[i]
        ticks = []
        k = math.floor(vmin / st)
        while k * st <= vmax + st:
            ticks.append(k * st)
            k += 1
        if sum(1 for t in ticks if vmin <= t <= vmax) >= 2:
            break
    return ticks


_WS = re.compile(r"[ \t\n\v\f\r]+")


def _blen(s):
    return len(s.encode("utf-8", "surrogateescape"))


def wrap(text, width, indent=""):
    """the engine's textwrap.fill(text, width, subsequent_indent) (widths in bytes, as std::string::size)"""
    words = [w for w in _WS.split(text) if w]
    out, line, first = "", "", True
    for w in words:
        pre = "" if first else indent
        if not line:
            line = pre + w
        elif _blen(line) + 1 + _blen(w) <= width:
            line += " " + w
        else:
            out += ("" if not out else "\n") + line
            first = False
            line = indent + w
    if line:
        out += ("" if not out else "\n") + line
    return out


def _lround(x):
    return int(math.floor(x + 0.5)) if x >= 0 else -int(math.floor(-x + 0.5))


class Panel:
    """one panel: the axes, its data limits and the drawing helpers in data coordinates"""

    def __init__(self, fig, l, b, r, t, name=""):
        self.fig = fig
        self.ax = charts.Axes(fig, l, b, r, t)
        self.legend = []                 # (kind line|dot|patch|tri, label, color, style, width)
        self.dmin, self.dmax = INF, -INF
        self.name = name

    def box(self):
        return self.ax.box()

    def see(self, y):
        if isinstance(y, (int, float)) and math.isfinite(y):
            self.dmin, self.dmax = min(self.dmin, y), max(self.dmax, y)

    def autoscale(self):
        """the 5% margins"""
        if not self.dmax >= self.dmin:
            self.ax.ymin, self.ax.ymax = 0.0, 1.0
            return
        d = self.dmax - self.dmin
        if d == 0:
            d = abs(self.dmax) * 0.1 + 1
        self.ax.ymin, self.ax.ymax = self.dmin - 0.05 * d, self.dmax + 0.05 * d

    def plot(self, x, y, c, lw, style="-", z=2.0, cls="series", data=None):
        p = [(self.ax.X(x[i]), self.ax.Y(y[i])) for i in range(len(x))]
        self.fig.line(p, lw, c, z, charts.dashes(style, lw), "projecting" if style == "-" else "butt", True, self.box(),
                      cls=cls, data=data)

    def hline(self, y, x0, x1, c, lw, style="-", z=2.0, cls="ref", data=None):
        self.plot([x0, x1], [y, y], c, lw, style, z, cls, data)

    def axhline(self, y, c, lw, style="-", cls="ref", data=None):
        if data is None:
            data = {"panel": self.name, "value": py_str(float(y))}
        self.hline(y, self.ax.xmin, self.ax.xmax, c, lw, style, 2.0, cls, data)

    def axvline(self, x, c, lw, style="-", z=2.0, cls="", data=None):
        b = self.box()
        p = [(self.ax.X(x), b.y0), (self.ax.X(x), b.y1)]
        self.fig.line(p, lw, c, z, charts.dashes(style, lw), "butt", True, b, cls=cls, data=data)

    def vspan(self, x0, x1, c, z=0.0, cls="", data=None):
        b = self.box()
        self.fig.rect(box(self.ax.X(x0), b.y0, self.ax.X(x1), b.y1), c, z, b, cls=cls, data=data)

    def bar(self, x, y0, y1, width, c, z=1.5, cls="", data=None):
        if not (math.isfinite(y1) and math.isfinite(y0)):
            return
        r = box(self.ax.X(x - width / 2), self.ax.Y(min(y0, y1)), self.ax.X(x + width / 2), self.ax.Y(max(y0, y1)))
        self.fig.rect(r, c, z, self.box(), cls=cls, data=data)

    def dot(self, x, y, s, c, z=4.0, cls="", data=None):
        if not math.isfinite(y):
            return
        self.fig.dot(self.ax.X(x), self.ax.Y(y), math.sqrt(s), c, c, 1.0, z, cls=cls, data=data)

    def fill(self, x, lo, hi, c, z=1.0, cls="", data=None):
        p = [(self.ax.X(x[i]), self.ax.Y(hi[i])) for i in range(len(x))]
        p += [(self.ax.X(x[i]), self.ax.Y(lo[i])) for i in range(len(x) - 1, -1, -1)]
        self.fig.poly(p, c, z, self.box(), cls=cls, data=data)

    def frame(self, xlabels, xlabel=None, ylabel="", xbins=12):
        """the frame: grid, the left and bottom spines, the y ticks (MaxNLocator auto) and their labels"""
        fig, ax = self.fig, self.ax
        b = self.box()
        tick_space = math.floor(fig.pt(0) + (b.h() * 72.0 / fig.dpi) / (10 * 2))
        nbins = int(max(1.0, min(9.0, tick_space)))
        yt = charts.max_n_ticks(ax.ymin, ax.ymax, nbins)
        ys = [t for t in yt if ax.ymin - 1e-12 <= t <= ax.ymax + 1e-12]
        labels = charts.scalar_labels(ys)
        maxw = 0.0
        for lb in labels:
            maxw = max(maxw, fig.measure(lb, Font(10)).w)
        pd = {"panel": self.name}
        for i, yv in enumerate(ys):
            y = ax.Y(yv)
            fig.line([(b.x0, y), (b.x1, y)], 0.6, col(GRID), 0.5, [], "butt", False, cls="grid", data=pd)
            fig.line([(b.x0 - fig.pt(3.5), y), (b.x0, y)], 0.8, col(INK), 2.5, [], "butt", False)
            fig.text(b.x0 - fig.pt(3.5 + 3.5), y, labels[i], Font(10), col(INK), "right", "center", 2.5, cls="ytick",
                     data={"panel": self.name, "value": py_str(float(yv))})
        # x ticks: MaxNLocator(nbins, integer) over the limits
        xt = int_ticks(ax.xmin, ax.xmax, xbins) if xbins > 0 else []
        for t in xt:
            if t < ax.xmin or t > ax.xmax or math.floor(t) != t:
                continue
            x = ax.X(t)
            fig.line([(x, b.y0), (x, b.y1)], 0.6, col(GRID), 0.5, [], "butt", False, cls="grid", data=pd)
            fig.line([(x, b.y0 - fig.pt(3.5)), (x, b.y0)], 0.8, col(INK), 2.5, [], "butt", False)
            if xlabels and xlabel:
                s = xlabel(t)
                if s:
                    fig.text(x, b.y0 - fig.pt(3.5 + 3.5), s, Font(8), col(INK), "center", "top", 2.5, cls="xtick",
                             data={"panel": self.name, "pos": str(int(t))})
        fig.line([(b.x0, b.y0), (b.x0, b.y1)], 0.8, col(INK), 2.5, [], "projecting", False, cls="spine",
                 data={"panel": self.name, "side": "left"})
        fig.line([(b.x0, b.y0), (b.x1, b.y0)], 0.8, col(INK), 2.5, [], "projecting", False, cls="spine",
                 data={"panel": self.name, "side": "bottom"})
        if ylabel:
            tl = fig.measure(ylabel, Font(10))
            fig.text(b.x0 - fig.pt(7 + 4) - maxw - tl.h / 2, (b.y0 + b.y1) / 2, ylabel, Font(10), col(INK), "center",
                     "center", 2.5, 1.2, 90, cls="ylabel", data=pd)

    def title(self, t, pad_pt=6.0):
        b = self.box()
        self.fig.text(b.x0, b.y1 + self.fig.pt(pad_pt), t, Font(10), col(INK), "left", "bottom", 3, 1.2, cls="title",
                      data={"panel": self.name})

    def draw_legend(self, x, y, right, ncol, fs=8.0):
        """a legend row block anchored at (x, y) display pixels: 'lower left' (grows right and up) or 'lower right'"""
        if not self.legend:
            return
        fig = self.fig
        hl, hp, cs, rowh = fig.pt(1.8 * fs), fig.pt(0.8 * fs * 0.5), fig.pt(1.2 * fs), fig.pt(fs * 1.55)
        n = len(self.legend)
        if ncol > n:
            ncol = n
        rows = (n + ncol - 1) // ncol
        # matplotlib fills the columns top to bottom: the first n % ncol columns get one more entry
        colof, rowof = [0] * n, [0] * n
        per, extra, i = n // ncol, n % ncol, 0
        for c in range(ncol):
            for r in range(per + (1 if c < extra else 0)):
                colof[i], rowof[i] = c, r
                i += 1
        widths = [0.0] * ncol
        for i in range(n):
            tl = fig.measure(self.legend[i][1], Font(fs))
            widths[colof[i]] = max(widths[colof[i]], hl + hp + tl.w)
        total = sum(widths) + cs * (ncol - 1)
        x0 = x - total if right else x
        for i in range(n):
            c, r = colof[i], rowof[i]
            cx = x0
            for k in range(c):
                cx += widths[k] + cs
            cy = y + (rows - 1 - r) * rowh + rowh / 2
            kind, label, color, style, width = self.legend[i]
            ld = {"panel": self.name, "name": label}
            if kind == "line":
                fig.line([(cx, cy), (cx + hl, cy)], width, color, 7, charts.dashes(style, width), "butt", False)
            elif kind == "dot":
                fig.dot(cx + hl / 2, cy, max(4.0, width), color, color, 1, 7)
            elif kind == "tri":
                s = fig.pt(5)
                fig.poly([(cx + hl / 2, cy + s * 0.6), (cx + hl / 2 - s * 0.55, cy - s * 0.45),
                          (cx + hl / 2 + s * 0.55, cy - s * 0.45)], color, 7)
            else:
                fig.rect(box(cx, cy - fig.pt(fs * 0.35), cx + hl, cy + fig.pt(fs * 0.35)), color, 7)
            fig.text(cx + hl + hp, cy, label, Font(fs), col(INK), "left", "center", 7, cls="legend", data=ld)


def _search(v, k):
    return float(bisect.bisect_left(v, k))


def _save_full(fig, path):
    """render every item on the whole figure (savefig without bbox_inches)"""
    try:
        ok, _crop = fig.save(path, full=True)
    except (OSError, ValueError):
        return False
    return ok


def plot_trend_chart(ti, path):
    """the five panel trend chart into path (.svg); False: not written (no bars, or the file cannot be written)"""
    B, A = ti.b, ti.a
    if B is None or A is None or not B.index or B.size() == 0:
        return False
    N = B.size()
    s0 = N - ti.plot_bars if N > ti.plot_bars else 0
    n = N - s0

    def sl(c):
        return [float(v) for v in c[s0:]]
    x = [float(i) for i in range(n)]
    idx = list(B.index[s0:])

    fig = Fig(15, 17, 110)
    pad = ti.future_bars + max(int(n * 0.12), 10)
    x_end = float(n) - 1 + pad
    # the layout: five panels with height ratios 4.2 / 1.4 / 1.2 / 1.2 / 1.2 under the title block
    cut = 19 if ti.intraday else 10
    bar_first, bar_last = idx[0][:cut], idx[-1][:cut]
    f = ti.f if isinstance(ti.f, dict) else {}

    def fnum(k):
        return _num(jget(f, k))
    rem = fnum("Expected_Remaining_Bars")
    duration = ("~" + fixed(rem, 0) + " more bars (to " + py_str(jget(f, "Expected_End")) + ")") if math.isfinite(rem) \
        else "not enough history to project"
    reason = wrap("ACTION: " + py_str(jget(f, "Action")) + " - " + py_str(jget(f, "Reason")), 110, "    ")
    title = (ti.symbol + " (" + ti.interval + " bars)  " + bar_first + "  to  " + bar_last + "  |  Generated: " +
             ti.generated + "\n" + reason + "\n" + py_str(jget(f, "Trend")) + " for " +
             py_str(jget(f, "Trend_Age_Bars")) + " bars, " + duration)
    if ti.title_extra:
        title += "\n" + wrap(ti.title_extra, 110)
    title_lines = 1 + title.count("\n")
    W, H = fig.W(), fig.H()
    top = 1 - (fig.pt(10 * 1.17 * title_lines + 44 + 4) + 4) / H
    bottom = 0.012 + fig.pt(8 + 3.5 + 3.5 + 6) / H
    left, right = 78 / W, 1 - fig.pt(12) / W
    gap = 53 / H                                           # a panel title and its legend row
    ratios, total = (4.2, 1.4, 1.2, 1.2, 1.2), 9.2
    avail = top - bottom - 4 * gap
    P = []
    t = top
    for k, name in enumerate(("price", "macd", "rsi", "adx", "score")):
        h = avail * ratios[k] / total
        P.append(Panel(fig, left, t - h, right, t, name))
        t -= h + gap
    for p in P:
        p.ax.xmin, p.ax.xmax = -1.0, x_end + 1
    ax, am, ar, aa, as_ = P

    # panel 1 limits: every plotted series and the projection, then the levels
    close, sma200, sma50, ema20, ema9, vwap, psar = (sl(c) for c in (B.c, A.sma200, A.sma50, A.ema20, A.ema9, A.vwap,
                                                                      A.psar))
    for c in (close, sma200, sma50, ema20, ema9, vwap, psar):
        for v in c:
            ax.see(v)
    proj = fnum("Projected_Price_At_End")
    if math.isfinite(proj):
        ax.see(proj)
    # the implied move cone
    opts = ti.options if isinstance(ti.options, dict) else {}
    move = _num(jget(opts, "Implied_Move"))
    exp = jget(opts, "Implied_Move_Expiration")
    exp = exp if isinstance(exp, str) else ""
    ext = future_index(idx, pad, ti.interval, ti.intraday)
    extended = idx + ext
    cx, clo, chi = [], [], []
    if math.isfinite(move) and move > 0 and exp:
        x_exp = max(_search(extended, exp + " 00:00:00"), float(n))
        a0, a1 = float(n) - 1, min(x_exp, x_end)
        for i in range(40):
            xs = a0 + (a1 - a0) * i / 39.0
            spread = move * math.sqrt((xs - a0) / max(x_exp - a0, 1.0))
            cx.append(xs)
            clo.append(fnum("Close") - spread)
            chi.append(fnum("Close") + spread)
            ax.see(fnum("Close") - spread)
            ax.see(fnum("Close") + spread)
    ax.autoscale()
    # the levels: the limits widen to show every one
    levels = []                                            # (name, price, color, extra)
    for i in (1, 2, 3):
        levels.append(("Sell T%d" % i, fnum("Sell_Target_%d" % i), SELL, False))
    for i in (1, 2, 3):
        levels.append(("Buy T%d" % i, fnum("Buy_Target_%d" % i), BUY, False))
    levels.append(("Stop", fnum("Stop"), STOP, False))
    for e in ti.levels_extra or []:
        levels.append((e[0], float(e[1]) if isnum(e[1]) else NAN, e[2], True))
    levels = sorted((lv for lv in levels if math.isfinite(lv[1])), key=lambda lv: lv[1])
    for lv in levels:
        ax.ax.ymin, ax.ax.ymax = min(ax.ax.ymin, lv[1]), max(ax.ax.ymax, lv[1])

    for p in P:
        p.vspan(float(n) - 0.5, x_end, col(FUTURE), 0, cls="future", data={"panel": p.name})
    # trend shading (step mid)
    for i in range(n):
        tr = A.trend[s0 + i]
        if tr == "Bullish":
            ax.vspan(i - 0.5, i + 0.5, col(BULLISH, 0.07), 0.2, cls="shade", data={"i": i, "trend": tr})
        elif tr == "Bearish":
            ax.vspan(i - 0.5, i + 0.5, col(BEARISH, 0.07), 0.2, cls="shade", data={"i": i, "trend": tr})
    ax.legend.append(("patch", "Bullish trend", col(BULLISH, 0.07), "", 0))
    ax.legend.append(("patch", "Bearish trend", col(BEARISH, 0.07), "", 0))
    for c, color, lw, label in ((close, CLOSE, 1.3, "Close"), (sma200, SMA_200, 1.8, "SMA 200"),
                                (sma50, SMA_50, 1.6, "SMA 50"), (ema20, EMA_20, 1.5, "EMA 20"),
                                (ema9, EMA_9, 1.2, "EMA 9"), (vwap, VWAP_C, 1.7, "VWAP")):
        ax.plot(x, c, col(color), lw, data={"panel": "price", "name": label})
        ax.legend.append(("line", label, col(color), "-", lw))
    dotsz = min(8.0, max(0.5, 3000.0 / max(float(n), 1.0)))
    for i in range(n):
        up = A.sar_trend[s0 + i] == 1
        ax.dot(x[i], psar[i], dotsz, col(SAR_UP if up else SAR_DOWN), 4, cls="sar",
               data={"i": i, "trend": "up" if up else "down"})
    ax.legend.append(("dot", "SAR (below price)", col(SAR_UP), "", 5))
    ax.legend.append(("dot", "SAR (above price)", col(SAR_DOWN), "", 5))
    if math.isfinite(proj):
        bars = int(rem) if math.isfinite(rem) else 0      # the engine: (int)rem (a projection always has its bars)
        ax.plot([float(n) - 1, float(n) - 1 + bars], [fnum("Close"), proj], col(PROJECTION), 2, "--", 3,
                cls="projection", data={"bars": bars, "price": py_str(proj)})
        ax.dot(float(n) - 1 + bars, proj, 30, col(PROJECTION), 5, cls="projection-end")
        ax.legend.append(("line", "Projected path", col(PROJECTION), "--", 2))
    ymin, ymax = ax.ax.ymin, ax.ax.ymax
    min_gap = (ymax - ymin) * 0.03
    label_y = []
    for name, price, color, extra in levels:
        style = ":" if name == "Stop" else "-." if extra else "--"
        ld = {"name": name, "price": py_str(price)}
        ax.hline(price, float(n) - 1, x_end, col(color), 1.2, style, 2.5, cls="level", data=ld)
        y = price if (not label_y or price - label_y[-1] >= min_gap) else label_y[-1] + min_gap
        label_y.append(y)
        fig.text(ax.ax.X(x_end), ax.ax.Y(y), name + " " + fmt2(price) + " ", Font(8), col(color), "right", "center",
                 3.5, 1.2, 0, 0.8, col(FUTURE), cls="level-label", data=ld)
    # catalysts, the earnings line, the implied move cone
    any_cat = False
    if ti.catalysts is not None and ti.catalysts.rows:
        y_low = ax.ax.ymin
        last_x, stack = NAN, 0
        lo = idx[0]
        dl = htime.parse_day(idx[-1][:10])
        limit = (htime.day_iso(dl + 1) + idx[-1][10:]) if dl is not None else idx[-1]
        for c in ti.catalysts.rows:
            typ, ts = py_str(jget(c, "Type")), py_str(jget(c, "Timestamp"))
            if typ == "Earnings (upcoming)" or ts < lo:
                continue
            if ts > limit:                                 # <= last bar + 1 day
                continue
            xc = min(_search(idx, ts), float(n) - 1)
            stack = stack + 1 if (math.isfinite(last_x) and xc - last_x <= max(n // 60, 2)) else 0
            last_x = xc
            number = py_str(jget(c, "Number"))
            cd = {"number": number, "x": py_str(xc)}
            ax.axvline(xc, col(CATALYST, 0.5), 0.6, "-", 2.2, cls="catalyst", data=cd)
            px, py, sz = ax.ax.X(xc), ax.ax.Y(y_low), fig.pt(math.sqrt(60.0))
            fig.poly([(px, py + sz * 0.5), (px - sz * 0.5, py - sz * 0.5), (px + sz * 0.5, py - sz * 0.5)],
                     col(CATALYST), 6, cls="catalyst-mark", data=cd)
            fig.text(px, py + fig.pt(8 + 9 * stack), number, Font(7), col(CATALYST), "center", "bottom", 6,
                     cls="catalyst-label", data=cd)
            any_cat = True
    if any_cat:
        ax.legend.append(("tri", "Catalyst (numbered)", col(CATALYST), "", 0))
    if ti.next_earnings:
        xe = _search(extended, ti.next_earnings)
        if float(n) <= xe <= x_end:
            for p in P:
                p.axvline(xe, col(EARNINGS), 1, "--", 2.6, cls="earnings", data={"panel": p.name, "x": py_str(xe)})
            fig.text(ax.ax.X(xe), ax.box().y1, " Earnings " + ti.next_earnings[:10], Font(8), col(EARNINGS), "left",
                     "top", 3.5, 1.2, 90, cls="earnings-label")
    if cx:
        ax.fill(cx, clo, chi, col(MOVE, 0.12), 1, cls="move", data={"move": py_str(move), "expiration": exp})
        ax.legend.append(("patch", "Options implied move +/-" + fmt2(move) + " by " + exp, col(MOVE, 0.12), "", 0))
    ax.frame(False, None, "Price")
    ax.title(title, 44)
    ax.draw_legend(ax.box().x0, ax.box().y1 + ax.box().h() * 0.005, False, 8)

    # panel 2: MACD
    macd, sig, hist = sl(A.macd), sl(A.macd_signal), sl(A.macd_hist)
    for c in (macd, sig, hist):
        for v in c:
            am.see(v)
    am.see(0.0)
    am.autoscale()
    for i in range(n):
        am.bar(x[i], 0.0, hist[i], 1, col(MUTED, 0.4), cls="hist", data={"i": i})
    am.plot(x, macd, col(LINE_1), 1.5, data={"panel": "macd", "name": "MACD"})
    am.plot(x, sig, col(LINE_2), 1.5, data={"panel": "macd", "name": "Signal"})
    am.axhline(0.0, col(MUTED), 0.8)
    am.legend = [("line", "MACD", col(LINE_1), "-", 1.5), ("line", "Signal", col(LINE_2), "-", 1.5),
                 ("patch", "Histogram", col(MUTED, 0.4), "", 0)]
    am.frame(False)
    am.title("MACD (12, 26, 9)")
    am.draw_legend(am.box().x1, am.box().y1, True, 3)

    # panel 3: RSI
    rsi = sl(A.rsi)
    ar.ax.ymin, ar.ax.ymax = 0.0, 100.0
    ar.plot(x, rsi, col(LINE_1), 1.5, data={"panel": "rsi", "name": "RSI 14"})
    for lv in (30.0, 50.0, 70.0):
        ar.axhline(lv, col(MUTED), 0.8, "--" if lv != 50 else ":")
    ar.frame(False)
    ar.title("RSI 14 (30 / 50 / 70)")

    # panel 4: ADX
    adx, pdi, mdi = sl(A.adx), sl(A.plus_di), sl(A.minus_di)
    for c in (adx, pdi, mdi):
        for v in c:
            aa.see(v)
    aa.see(float(ti.adx_threshold))
    aa.autoscale()
    aa.plot(x, adx, col(INK), 1.5, data={"panel": "adx", "name": "ADX 14"})
    aa.plot(x, pdi, col(LINE_1), 1.2, data={"panel": "adx", "name": "+DI"})
    aa.plot(x, mdi, col(LINE_2), 1.2, data={"panel": "adx", "name": "-DI"})
    aa.axhline(float(ti.adx_threshold), col(MUTED), 0.8, "--")
    aa.legend = [("line", "ADX 14", col(INK), "-", 1.5), ("line", "+DI", col(LINE_1), "-", 1.2),
                 ("line", "-DI", col(LINE_2), "-", 1.2),
                 ("line", "Trend threshold (" + gfmt(float(ti.adx_threshold), 6) + ")", col(MUTED), "--", 0.8)]
    aa.frame(False)
    aa.title("ADX 14 (below threshold = sideways)")
    aa.draw_legend(aa.box().x1, aa.box().y1, True, 4)

    # panel 5: the trend score
    as_.ax.ymin, as_.ax.ymax = -7.5, 7.5
    for i in range(n):
        rt = A.raw_trend[s0 + i]
        as_.bar(x[i], 0.0, float(A.score[s0 + i]), 1, col(BULLISH if rt == "Bullish" else BEARISH if rt == "Bearish"
                                                          else SIDEWAYS),
                cls="score", data={"i": i, "score": A.score[s0 + i], "trend": rt})
    for lv in (ti.score_threshold, -ti.score_threshold):
        as_.axhline(float(lv), col(MUTED), 0.8, "--")
    as_.legend = [("patch", "Bullish", col(BULLISH), "", 0), ("patch", "Bearish", col(BEARISH), "", 0),
                  ("patch", "Sideways", col(SIDEWAYS), "", 0)]

    def xlabel(pos):
        i = _lround(pos)
        if i < 0 or i >= len(extended):
            return ""
        tt = extended[i]
        return tt[:10] + "\n" + tt[11:16] if ti.intraday else tt[:10]      # '%Y-%m-%d\n%H:%M' intraday
    as_.frame(True, xlabel)
    as_.title("Trend score (sum of 7 indicator votes, threshold +/-" + str(int(ti.score_threshold)) + ")")
    as_.draw_legend(as_.box().x1, as_.box().y1, True, 3)
    for p in (am, ar, aa):                               # the engine frames these three twice (the same marks again)
        p.frame(False)
    fig.text(0.01 * W, 0.003 * H, ti.symbol + "  |  Last bar: " + bar_last + "  |  Generated: " + ti.generated +
             "  |  " + CHART_DISCLAIMER, Font(8), col(MUTED), "left", "bottom", 3, cls="footer")
    return _save_full(fig, path)


# ---------- A238: the drawn data of both gamma charts (thin chains: every strike with open interest) ----------
class GammaPlot:
    """what the gamma charts draw from the gamma by strike (tam_chart.h GammaPlot)"""

    def __init__(self):
        self.thin = False
        self.rows = []                   # the by strike rows drawn
        self.strikes, self.net = [], []  # their strikes and net GEX in the axis unit (net = Net_GEX / scale)
        self.widths = []                 # A239: each drawn bar's width
        self.call_oi, self.put_oi = [], []
        self.width, self.xmin, self.xmax, self.ymin, self.ymax = 1.0, 0.0, 1.0, 0.0, 1.0
        self.scale = 1e6
        self.unit = "$M"
        self.call_share = NAN
        self.concentration = "n/a"
        self.chain_concentration = "n/a"
        self.chain_no_gamma = True
        self.hidden_share = 0.0


def gamma_concentration(call_share):
    """tam_analysis gamma_concentration (analysis.py analyze_gamma's wording)"""
    return "Call heavy" if call_share >= 0.6 else "Put heavy" if call_share <= 0.4 else "Balanced"


def _by_strike(bs):
    """(columns, rows as lists): the analysis's (bs_cols, bs_rows), or a frame.Frame / anything with cols and rows"""
    if bs is None:
        return [], []
    if isinstance(bs, tuple):
        cols, rows = bs
    else:
        cols, rows = bs.cols, bs.rows
    cols = list(cols)
    out = []
    for r in rows:
        out.append([r.get(c) for c in cols] if isinstance(r, dict) else list(r))
    return cols, out


def gamma_plot(bs, price, call_wall, put_wall):
    p = GammaPlot()
    cols, rows = _by_strike(bs)
    if not rows:
        return p
    nc = len(cols)

    def ci(c):
        return cols.index(c) if c in cols else nc
    ks, kn, kcg, kpg, kco, kpo = (ci(c) for c in ("Strike", "Net_GEX", "Call_GEX", "Put_GEX", "Call_openInterest",
                                                  "Put_openInterest"))
    if ks >= nc or kn >= nc:
        return p

    def num(r, c):
        if c >= nc or c >= len(rows[r]) or not isnum(rows[r][c]):
            return 0.0
        v = float(rows[r][c])
        return v if math.isfinite(v) else 0.0

    def strike(r):
        v = rows[r][ks] if ks < len(rows[r]) else None
        return float(v) if isnum(v) else NAN

    def active(r):
        """a strike with open interest or gamma (a strike quoted with no open interest has GEX 0 and is not one)"""
        return num(r, kn) != 0 or num(r, kcg) != 0 or num(r, kpg) != 0 or num(r, kco) > 0 or num(r, kpo) > 0
    window, act, act_in = [], [], 0
    for r in range(len(rows)):
        k = strike(r)
        if not math.isfinite(k):
            continue
        inside = price * 0.7 <= k <= price * 1.3
        if inside:
            window.append(r)
        if active(r):
            act.append(r)
            if inside:
                act_in += 1
    p.thin = act_in < kThinActive
    if not p.thin:
        p.rows = window                                    # the old OSA's window (a normal chain)
    else:
        p.rows = act
        if not p.rows:
            p.rows = window
        if not p.rows:
            p.rows = [r for r in range(len(rows)) if math.isfinite(strike(r))]
    p.rows = sorted(p.rows, key=strike)
    # A239: each bar 0.8 x the gap to its nearest drawn neighbour, at most 0.8 x the median gap (even spacing:
    # the old OSA's width), on a thin chain at most kThinWidthCap of the range; no two bars overlap
    n = len(p.rows)
    kv = [strike(r) for r in p.rows]
    gaps = [kv[i] - kv[i - 1] for i in range(1, n) if kv[i] - kv[i - 1] > 0]
    cap = INF if not gaps else 0.8 * median_of(gaps)
    if p.thin:
        lo, hi = INF, -INF
        for k in kv:
            lo, hi = min(lo, k), max(hi, k)
        for v in (price, call_wall, put_wall):
            if math.isfinite(v):
                lo, hi = min(lo, v), max(hi, v)
        if hi - lo > 0:
            cap = min(cap, kThinWidthCap * (hi - lo))
    one = 1.0      # a lone strike: the old OSA's 1.0 (normal), kOneStrikeWidth of its strike or the price (thin)
    if p.thin and n:
        ref = max(abs(kv[0]), abs(price) if math.isfinite(price) else 0.0)
        if ref > 0:
            one = kOneStrikeWidth * ref
    p.width = 0.0
    for i in range(n):
        near = INF
        if i > 0 and kv[i] - kv[i - 1] > 0:
            near = min(near, kv[i] - kv[i - 1])
        if i + 1 < n and kv[i + 1] - kv[i] > 0:
            near = min(near, kv[i + 1] - kv[i])
        w = min(0.8 * near, cap) if math.isfinite(near) else cap if math.isfinite(cap) else one
        if not (w > 0) or not math.isfinite(w):
            w = 1.0
        p.widths.append(w)
        p.width = max(p.width, w)
    if not (p.width > 0) or not math.isfinite(p.width):
        p.width = 1.0
    # the x range: every drawn bar, the price and the walls, 5% each side
    kmin, kmax = INF, -INF
    for i in range(n):
        kmin, kmax = min(kmin, kv[i] - p.widths[i] / 2), max(kmax, kv[i] + p.widths[i] / 2)
    for v in (price, call_wall, put_wall):
        if math.isfinite(v):
            kmin, kmax = min(kmin, v), max(kmax, v)
    dx = kmax - kmin
    if not (dx > 0):
        dx = max(abs(kmin) * 0.2, 1.0)
    p.xmin, p.xmax = kmin - 0.05 * dx, kmax + 0.05 * dx
    # A239: the whole chain: the analysis's call share (the old OSA's: no call gamma is a share of 0), the gamma the
    # drawn strikes leave out
    drawn = set(p.rows)
    ccall = cput = allg = out = 0.0
    for r in range(len(rows)):
        c, q = num(r, kcg), num(r, kpg)
        ccall += c
        cput += q
        g = abs(c) + abs(q)
        allg += g
        if r not in drawn:
            out += g
    p.chain_no_gamma = allg == 0
    p.hidden_share = out / allg if allg > 0 else 0.0
    share = div(ccall, ccall - cput) if ccall else 0.0
    if nc > kcg and nc > kpg:
        p.chain_concentration = lower(gamma_concentration(share))
    # the unit of the net GEX axis: the largest bar's
    big = cs = ps = 0.0
    for r in p.rows:
        big = max(big, abs(num(r, kn)))
        cs += num(r, kcg)
        ps += num(r, kpg)
    if 0 < big < 1e3:
        p.scale, p.unit = 1.0, "$"
    elif 0 < big < 1e6:
        p.scale, p.unit = 1e3, "$K"
    dmin = dmax = 0.0
    for r in p.rows:
        p.strikes.append(strike(r))
        g = num(r, kn) / p.scale
        p.net.append(g)
        dmin, dmax = min(dmin, g), max(dmax, g)
        p.call_oi.append(num(r, kco))
        p.put_oi.append(num(r, kpo))
    # Panel.autoscale's 5% margins (0 is always seen)
    d = dmax - dmin
    if d == 0:
        d = abs(dmax) * 0.1 + 1
    p.ymin, p.ymax = dmin - 0.05 * d, dmax + 0.05 * d
    # the call / put wording from the drawn strikes (Put_GEX is negative)
    if cs - ps > 0:
        p.call_share = cs / (cs - ps)
        p.concentration = lower(gamma_concentration(p.call_share))
    return p


def gamma_panel_label(unit):
    return "Net gamma exposure, calls - puts\n(" + unit + " per 1% move)"


def gamma_header_wording(p, gamma):
    """A239: the summary's Gamma_Concentration (lower case; else the plot's chain_concentration) plus a note when the
    window hides gamma or the chain has none"""
    g = jget(gamma, "Gamma_Concentration")
    w = lower(g) if isinstance(g, str) else p.chain_concentration
    if p.chain_no_gamma:
        return w + " (no gamma in the chain)"
    if p.hidden_share >= kHiddenGammaNote:
        return w + " (chart shows strikes within 30% of price)"
    return w


def _visible(p, a, v, min_px=2.0):
    """a thin chain's nonzero bar at least min_px tall; a normal chain's bars are drawn as they are"""
    if not p.thin or v == 0 or not math.isfinite(v):
        return v
    h = a.box().h()
    per_px = (a.ax.ymax - a.ax.ymin) / (h if h > 0 else 1)
    return math.copysign(min_px * per_px, v) if abs(v) < min_px * per_px else v


def _dget2(o, k):
    return _num(jget(o, k))


def _strike_ticks(fig, a, panels):
    """strike ticks (not integer-only): MaxNLocator auto over the strikes; the grid on every panel, the ticks on a"""
    b = a.box()
    xt = charts.max_n_ticks(a.ax.xmin, a.ax.xmax, 9)
    ticks = [t for t in xt if a.ax.xmin <= t <= a.ax.xmax]
    labels = charts.scalar_labels(ticks)
    for i, tv in enumerate(ticks):
        x = a.ax.X(tv)
        for p in panels:
            fig.line([(x, p.box().y0), (x, p.box().y1)], 0.6, col(GRID), 0.5, [], "butt", False, cls="grid",
                     data={"panel": p.name})
        fig.line([(x, b.y0 - fig.pt(3.5)), (x, b.y0)], 0.8, col(INK), 2.5, [], "butt", False)
        fig.text(x, b.y0 - fig.pt(7), labels[i], Font(10), col(INK), "center", "top", 2.5, cls="xtick",
                 data={"panel": a.name, "value": py_str(float(tv))})


def _framed_legend(fig, a):
    """the legend: upper right of the panel, framed"""
    fs = 8.0
    rowh, hl, hp = fig.pt(fs * 1.55), fig.pt(1.8 * fs), fig.pt(0.4 * fs)
    wmax = 0.0
    for lg in a.legend:
        wmax = max(wmax, fig.measure(lg[1], Font(fs)).w)
    bw, bh = hl + hp + wmax + fig.pt(2 * fs * 0.4 + 4), rowh * len(a.legend) + fig.pt(fs * 0.8)
    b = a.box()
    fr = box(b.x1 - bw - fig.pt(4), b.y1 - bh - fig.pt(4), b.x1 - fig.pt(4), b.y1 - fig.pt(4))
    fig.rect(fr, RGBA(1, 1, 1, 0.9), 6.5, cls="legend-frame", data={"panel": a.name})
    fig.stroke_rect(fr, col(GRID), 1, 6.6)
    tmp = Panel(fig, 0, 0, 1, 1, a.name)
    tmp.legend = a.legend
    tmp.draw_legend(fr.x0 + fig.pt(fs * 0.4), fr.y0 + fig.pt(fs * 0.4), False, 1, fs)


def _gamma_layout(fig):
    W, H = fig.W(), fig.H()
    return (113 / W, 1 - fig.pt(8) / W, 1 - fig.pt(10 * 1.2 * 3 + 6 + 8) / H,
            0.02 + fig.pt(10 + 7 + 10 + 12) / H)


def plot_gamma_chart(symbol, by_strike, close, gamma, shortj, generated, as_of, path):
    """the options positioning chart into path (.svg); False, nothing written, when there is no gamma by strike"""
    cols, rows = _by_strike(by_strike)
    if not rows:
        return False
    price = float(close) if isnum(close) else NAN
    cw, pw = _dget2(gamma, "Call_Wall"), _dget2(gamma, "Put_Wall")
    gp = gamma_plot((cols, rows), price, cw, pw)   # A238: the strikes, bar width, x range and unit both charts draw
    if not gp.rows:
        return False
    fig = Fig(14, 9, 110)
    W, H = fig.W(), fig.H()
    left, right, top, bottom = _gamma_layout(fig)
    gap = fig.pt(10) / H
    h = (top - bottom - gap) / 2
    a1, a2 = Panel(fig, left, top - h, right, top, "oi"), Panel(fig, left, bottom, right, bottom + h, "gex")
    for p in (a1, a2):
        p.ax.xmin, p.ax.xmax = gp.xmin, gp.xmax
    for i in range(len(gp.rows)):
        a1.see(gp.call_oi[i])
        a1.see(-gp.put_oi[i])
    a1.see(0.0)
    a1.autoscale()
    a2.ax.ymin, a2.ax.ymax = gp.ymin, gp.ymax
    for i in range(len(gp.rows)):
        k = gp.strikes[i]
        width = gp.widths[i]                             # A239: its own width (its nearest neighbour's gap)
        ks = py_str(k)
        a1.bar(k, 0.0, _visible(gp, a1, gp.call_oi[i]), width, col(CALLS), cls="bar",
               data={"panel": "oi", "strike": ks, "kind": "call", "width": py_str(width)})
        a1.bar(k, 0.0, _visible(gp, a1, -gp.put_oi[i]), width, col(PUTS), cls="bar",
               data={"panel": "oi", "strike": ks, "kind": "put", "width": py_str(width)})
        g = gp.net[i]
        a2.bar(k, 0.0, _visible(gp, a2, g), width, col(CALLS if g >= 0 else PUTS), cls="bar",
               data={"panel": "gex", "strike": ks, "kind": "net", "width": py_str(width)})
    for p in (a1, a2):
        p.axhline(0.0, col(MUTED), 0.8)
        p.axvline(price, col(INK), 1.5, "-", 3, cls="price", data={"panel": p.name, "x": py_str(price)})
        if math.isfinite(cw):
            p.axvline(cw, col(CALL_WALL), 1.5, "--", 3, cls="call-wall", data={"panel": p.name, "x": py_str(cw)})
        if math.isfinite(pw):
            p.axvline(pw, col(PUT_WALL), 1.5, "--", 3, cls="put-wall", data={"panel": p.name, "x": py_str(pw)})
    a1.legend.append(("line", "Price " + fmt2(price), col(INK), "-", 1.5))
    if math.isfinite(cw):
        a1.legend.append(("line", "Call wall " + fmt2(cw), col(CALL_WALL), "--", 1.5))
    if math.isfinite(pw):
        a1.legend.append(("line", "Put wall " + fmt2(pw), col(PUT_WALL), "--", 1.5))
    a1.legend.append(("patch", "Call open interest", col(CALLS), "", 0))
    a1.legend.append(("patch", "Put open interest", col(PUTS), "", 0))
    a1.frame(False, None, "Open interest (puts below zero)", 0)
    _strike_ticks(fig, a2, (a1, a2))
    a2.frame(False, None, gamma_panel_label(gp.unit), 0)
    fig.text((a2.box().x0 + a2.box().x1) / 2, a2.box().y0 - fig.pt(7 + 12 + 4), "Strike", Font(10), col(INK), "center",
             "top", 2.5, cls="xlabel")
    _framed_legend(fig, a1)
    if py_str(jget(shortj, "Short_Squeeze_Risk")) == "Unavailable":
        short_text = "short interest unavailable"
    else:
        short_text = ("short " + pctf(_dget2(shortj, "Short_Percent_Of_Float"), 1) + " of float, " +
                      py_str(jget(shortj, "Days_To_Cover")) + " days to cover, pattern: " +
                      py_str(jget(shortj, "Short_Interest_Pattern")) + ", short squeeze " +
                      py_str(jget(shortj, "Short_Squeeze_Risk")) + " (" + py_str(jget(shortj, "Short_Squeeze_Score")) +
                      "/6)")
    conc = gamma_header_wording(gp, gamma)               # A239: the summary's whole chain wording (+ a note)
    a1.title(symbol + " options positioning  |  Price as of " + as_of + "  |  Generated: " + generated +
             "\nGamma squeeze " + py_str(jget(gamma, "Gamma_Squeeze_Risk")) + " (" +
             py_str(jget(gamma, "Gamma_Squeeze_Score")) + "/5), gamma " + conc + "\n" + short_text)
    fig.text(0.01 * W, 0.005 * H, symbol + "  |  Generated: " + generated + "  |  " + CHART_DISCLAIMER, Font(8),
             col(MUTED), "left", "bottom", 3, cls="footer")
    return _save_full(fig, path)


# ---------------- A221: the derived-only options chart for the public site ----------------
# The owner 12/22: the vendor's raw numbers (call / put open interest by strike, short % of float, days to cover) stay
# in the full chart above (local and the logged-in vendor area); the public chart shows only what OSA derives: the
# net gamma exposure by strike, the call and put walls and the squeeze verdicts.
class GammaPublicText:
    """every text the public chart draws (the tests read it; the chart draws only these)"""

    def __init__(self):
        self.title = self.panel_label = self.x_label = self.footer = ""
        self.legend = []


def gamma_public_text(symbol, price, gamma, shortj, generated, as_of, plot=None):
    t = GammaPublicText()
    price = float(price) if isnum(price) else NAN
    cw, pw = _dget2(gamma, "Call_Wall"), _dget2(gamma, "Put_Wall")
    gc = jget(gamma, "Gamma_Concentration")
    conc = gamma_header_wording(plot, gamma) if plot is not None else lower(gc) if isinstance(gc, str) else "n/a"
    sr = py_str(jget(shortj, "Short_Squeeze_Risk"))
    short_text = "short squeeze unavailable" if sr == "Unavailable" or jget(shortj, "Short_Squeeze_Risk") is None else \
        "short squeeze " + sr + " (" + py_str(jget(shortj, "Short_Squeeze_Score")) + "/6)"
    t.title = (symbol + " options positioning  |  Price as of " + as_of + "  |  Generated: " + generated +
               "\nGamma squeeze " + py_str(jget(gamma, "Gamma_Squeeze_Risk")) + " (" +
               py_str(jget(gamma, "Gamma_Squeeze_Score")) + "/5), gamma " + conc + "\n" + short_text)
    t.panel_label = gamma_panel_label(plot.unit if plot is not None else "$M")
    t.x_label = "Strike"
    t.legend.append("Price " + fmt2(price))
    if math.isfinite(cw):
        t.legend.append("Call wall " + fmt2(cw))
    if math.isfinite(pw):
        t.legend.append("Put wall " + fmt2(pw))
    t.legend.append("Net gamma, calls lead")
    t.legend.append("Net gamma, puts lead")
    t.footer = symbol + "  |  Generated: " + generated + "  |  " + CHART_DISCLAIMER
    return t


def plot_gamma_public_chart(symbol, by_strike, close, gamma, shortj, generated, as_of, path):
    """the derived-only options chart into path (.svg); False, nothing written, when there is no gamma by strike"""
    cols, rows = _by_strike(by_strike)
    if not rows:
        return False
    if "Strike" not in cols or "Net_GEX" not in cols:
        return False
    price = float(close) if isnum(close) else NAN
    cw, pw = _dget2(gamma, "Call_Wall"), _dget2(gamma, "Put_Wall")
    gp = gamma_plot((cols, rows), price, cw, pw)   # A238: the full chart's strikes, bar width, x range and unit
    if not gp.rows:
        return False
    tx = gamma_public_text(symbol, price, gamma, shortj, generated, as_of, gp)
    fig = Fig(14, 7, 110)
    W, H = fig.W(), fig.H()
    left, right, top, bottom = _gamma_layout(fig)
    a = Panel(fig, left, bottom, right, top, "gex")
    a.ax.xmin, a.ax.xmax = gp.xmin, gp.xmax
    a.ax.ymin, a.ax.ymax = gp.ymin, gp.ymax
    for i in range(len(gp.rows)):
        g = gp.net[i]
        a.bar(gp.strikes[i], 0.0, _visible(gp, a, g), gp.widths[i], col(CALLS if g >= 0 else PUTS), cls="bar",
              data={"panel": "gex", "strike": py_str(gp.strikes[i]), "kind": "net", "width": py_str(gp.widths[i])})
    a.axhline(0.0, col(MUTED), 0.8)
    a.axvline(price, col(INK), 1.5, "-", 3, cls="price", data={"panel": a.name, "x": py_str(price)})
    if math.isfinite(cw):
        a.axvline(cw, col(CALL_WALL), 1.5, "--", 3, cls="call-wall", data={"panel": a.name, "x": py_str(cw)})
    if math.isfinite(pw):
        a.axvline(pw, col(PUT_WALL), 1.5, "--", 3, cls="put-wall", data={"panel": a.name, "x": py_str(pw)})
    li = 0
    a.legend.append(("line", tx.legend[li], col(INK), "-", 1.5))
    li += 1
    if math.isfinite(cw):
        a.legend.append(("line", tx.legend[li], col(CALL_WALL), "--", 1.5))
        li += 1
    if math.isfinite(pw):
        a.legend.append(("line", tx.legend[li], col(PUT_WALL), "--", 1.5))
        li += 1
    a.legend.append(("patch", tx.legend[li], col(CALLS), "", 0))
    a.legend.append(("patch", tx.legend[li + 1], col(PUTS), "", 0))
    _strike_ticks(fig, a, (a,))
    a.frame(False, None, tx.panel_label, 0)
    fig.text((a.box().x0 + a.box().x1) / 2, a.box().y0 - fig.pt(7 + 12 + 4), tx.x_label, Font(10), col(INK), "center",
             "top", 2.5, cls="xlabel")
    _framed_legend(fig, a)
    a.title(tx.title)
    fig.text(0.01 * W, 0.005 * H, tx.footer, Font(8), col(MUTED), "left", "bottom", 3, cls="footer")
    return _save_full(fig, path)
