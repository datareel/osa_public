# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The forecast cone charts in Python (matplotlib, Agg): the port of osa_sip_cone's cairo drawing (osa_prod
cpp/osa_sip_cone/cone_chart.h on the shared base map cpp/osachart/chart_basemap.*). Same canvas (1100 x 620 px), the
same margins, colours, legend, bands, candles, levels and labels, drawn in pixel coordinates so the layout matches
the C++ chart; only the font rendering differs (matplotlib's DejaVu Sans for cairo's "Sans").

  base = BaseSpec.for_run(day, now_min)          # the run's shared layout (chart_spec)
  draw_cone_chart(base, forecast, today_bars, row, phase, png_path)
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field

from . import spec

OPEN_MIN, CLOSE_MIN = 9 * 60 + 30, 16 * 60
DPI = 100
PT = 72.0 / DPI                 # cairo pixels -> matplotlib points (font sizes, line widths, dashes)

SWATCH, LINE, DASHED = 0, 1, 2
DISCLAIMER = "Forecast cone: a model estimate from OSA's own picks, not advice. Internal only."
LEGEND = [
    ("5 min bars", (0.25, 0.25, 0.3, 1), LINE),
    ("10-90% band", (0.20, 0.45, 0.85, 0.18), SWATCH),
    ("25-75% band", (0.20, 0.45, 0.85, 0.40), SWATCH),
    ("Median", (0.10, 0.30, 0.70, 1), DASHED),
    ("Worst dip", (0.55, 0.35, 0.10, 1), DASHED),
    ("Buy start", (0.10, 0.55, 0.25, 1), LINE),
    ("Sell 1-3", (0.10, 0.55, 0.25, 1), DASHED),
    ("Stop", (0.80, 0.15, 0.15, 1), LINE),
    ("Entry window", (0.10, 0.60, 0.30, 0.15), SWATCH),
    ("Peak window", (0.95, 0.60, 0.10, 0.15), SWATCH),
]


@dataclass
class BaseSpec:
    width: int = 1100
    height: int = 620
    margin_left: float = 64
    margin_right: float = 170
    margin_top: float = 58
    margin_bottom: float = 58
    t0_min: int = 4 * 60
    t1_min: int = 20 * 60
    grid_step_min: int = 30
    day: str = ''
    disclaimer: str = ''
    legend: list = field(default_factory=list)

    @classmethod
    def for_run(cls, day: str, now_min: int) -> 'BaseSpec':
        """cone::chart_spec: from up to 3 hours before the run to 75 minutes after it, on 30 / 15 minute marks."""
        t0 = max(240, ((now_min - 180) // 30) * 30)
        t1 = min(1200, ((now_min + 75 + 14) // 15) * 15)
        if t1 <= now_min:
            t1 = min(1200, now_min + 15)
        s = cls(t0_min=t0, t1_min=t1, day=day, disclaimer=DISCLAIMER, legend=list(LEGEND))
        if s.t1_min <= s.t0_min:
            s.t1_min = s.t0_min + 60
        return s

    def plot(self):
        return (self.margin_left, self.margin_top, self.width - self.margin_left - self.margin_right,
                self.height - self.margin_top - self.margin_bottom)

    def x(self, minute: float) -> float:
        px, _, pw, _ = self.plot()
        return px + (minute - self.t0_min) / float(self.t1_min - self.t0_min) * pw


def price_text(p: float) -> str:
    return f"{p:.2f}" if p >= 1 else f"{p:.4f}"


def _nice_step(rng: float, target: int) -> float:
    raw = rng / max(1, target)
    mag = 10.0 ** math.floor(math.log10(raw))
    f = raw / mag
    nf = 1 if f < 1.5 else 2 if f < 3 else 5 if f < 7 else 10
    return nf * mag


class PriceAxis:
    def __init__(self, base: BaseSpec, lo: float, hi: float):
        self.px, self.py, self.pw, self.ph = base.plot()
        if not hi > lo:
            m = lo if math.isfinite(lo) else 1.0
            lo, hi = m * 0.99, m * 1.01
        pad = (hi - lo) * 0.04
        self.lo, self.hi = lo - pad, hi + pad
        self.step = _nice_step(self.hi - self.lo, 6)

    def y(self, price: float) -> float:
        return self.py + self.ph - (price - self.lo) / (self.hi - self.lo) * self.ph


class _Canvas:
    """Pixel coordinates on a matplotlib figure: (0, 0) top left, like a cairo image surface."""

    def __init__(self, width, height):
        from matplotlib.figure import Figure
        from matplotlib.backends.backend_agg import FigureCanvasAgg
        self.fig = Figure(figsize=(width / DPI, height / DPI), dpi=DPI)
        FigureCanvasAgg(self.fig)
        self.ax = self.fig.add_axes((0, 0, 1, 1))
        self.ax.set_xlim(0, width)
        self.ax.set_ylim(height, 0)
        self.ax.axis('off')
        self.fig.patch.set_facecolor((1, 1, 1, 1))
        self.z = 0
        self.clip = None

    def _next(self):
        self.z += 1
        return self.z

    def _clip(self, artist):
        if self.clip is not None:
            artist.set_clip_path(self.clip)
        else:
            artist.set_clip_on(False)
        return artist

    def rect(self, x, y, w, h, color):
        from matplotlib.patches import Rectangle
        self.ax.add_patch(self._clip(Rectangle((x, y), w, h, facecolor=color, edgecolor='none', linewidth=0,
                                               zorder=self._next())))

    def frame(self, x, y, w, h, color, lw):
        from matplotlib.patches import Rectangle
        self.ax.add_patch(self._clip(Rectangle((x, y), w, h, facecolor='none', edgecolor=color, linewidth=lw * PT,
                                               zorder=self._next())))

    def poly(self, pts, color):
        from matplotlib.patches import Polygon
        self.ax.add_patch(self._clip(Polygon(pts, closed=True, facecolor=color, edgecolor='none', linewidth=0,
                                             zorder=self._next())))

    def line(self, xs, ys, color, lw, dash=None):
        from matplotlib.lines import Line2D
        ln = Line2D(xs, ys, color=color, linewidth=lw * PT, zorder=self._next(), solid_capstyle='butt',
                    dash_capstyle='butt')
        if dash:
            ln.set_dashes([d * PT for d in dash])
        self.ax.add_line(self._clip(ln))

    def circle(self, x, y, r, color):
        from matplotlib.patches import Circle
        self.ax.add_patch(self._clip(Circle((x, y), r, facecolor=color, edgecolor='none', linewidth=0,
                                            zorder=self._next())))

    def text(self, x, y, s, size, color, anchor=0, bold=False):
        t = self.ax.text(x, y, s, fontsize=size * PT, color=color, family='sans-serif',
                         weight='bold' if bold else 'normal', ha=('left', 'center', 'right')[anchor], va='baseline',
                         zorder=self._next())
        t.set_clip_on(False)

    def save(self, path):
        with open(path, 'wb') as fh:          # the caller's name (a temp name, renamed when whole)
            self.fig.savefig(fh, format='png', dpi=DPI, facecolor=(1, 1, 1, 1))


def _base(cv: _Canvas, s: BaseSpec):
    """osachart::BaseMap::render: shading, time grid, open / close, frame, day, legend, disclaimer."""
    px, py, pw, ph = s.plot()
    shade = (0.93, 0.93, 0.95, 1)
    a, b = s.x(max(s.t0_min, 0)), s.x(min(s.t1_min, OPEN_MIN))
    if b > a:
        cv.rect(a, py, b - a, ph, shade)
    a, b = s.x(max(s.t0_min, CLOSE_MIN)), s.x(s.t1_min)
    if b > a:
        cv.rect(a, py, b - a, ph, shade)
    step = max(5, s.grid_step_min)
    m = ((s.t0_min + step - 1) // step) * step
    while m <= s.t1_min:
        xx = math.floor(s.x(m)) + 0.5
        cv.line([xx, xx], [py, py + ph], (0.85, 0.85, 0.88, 1), 1)
        cv.text(xx, py + ph + 16, f"{m // 60}:{m % 60:02d}", 11, (0.35, 0.35, 0.4, 1), 1)
        m += step
    for m in (OPEN_MIN, CLOSE_MIN):
        if m <= s.t0_min or m >= s.t1_min:
            continue
        xx = math.floor(s.x(m)) + 0.5
        cv.line([xx, xx], [py, py + ph], (0.45, 0.45, 0.5, 1), 1.2)
        cv.text(xx + 4, py + 12, "open" if m == OPEN_MIN else "close", 10, (0.45, 0.45, 0.5, 1), 0)
    cv.frame(px + 0.5, py + 0.5, pw - 1, ph - 1, (0.55, 0.55, 0.6, 1), 1)
    if s.day:
        cv.text(px + pw, py + ph + 32, s.day + "  (ET)", 11, (0.35, 0.35, 0.4, 1), 2)
    if s.legend:
        lx, ly, lw, lh = px + pw + 16, py, s.margin_right - 24, 22.0 * len(s.legend) + 12
        cv.frame(lx + 0.5, ly + 0.5, lw, lh, (0.7, 0.7, 0.75, 1), 1)
        for i, (label, color, style) in enumerate(s.legend):
            yy = ly + 18 + 22.0 * i
            if style == SWATCH:
                cv.rect(lx + 8, yy - 9, 18, 12, color)
            else:
                cv.line([lx + 8, lx + 26], [yy - 3, yy - 3], color, 2, (5, 3) if style == DASHED else None)
            cv.text(lx + 32, yy, label, 11, (0.2, 0.2, 0.25, 1), 0)
    if s.disclaimer:
        cv.text(s.margin_left, s.height - 12, s.disclaimer, 10.5, (0.4, 0.4, 0.45, 1), 0)


def _axis(cv: _Canvas, ax: PriceAxis):
    v = math.ceil(ax.lo / ax.step) * ax.step
    while v <= ax.hi + 1e-12:
        yy = math.floor(ax.y(v)) + 0.5
        cv.line([ax.px, ax.px + ax.pw], [yy, yy], (0.88, 0.88, 0.9, 1), 1)
        cv.text(ax.px - 6, yy + 4, price_text(v), 11, (0.35, 0.35, 0.4, 1), 2)
        v += ax.step


_WINDOW = re.compile(r'^\s*(\d+):(\d+)\s*-\s*(\d+):(\d+)')


def parse_window(text):
    """'9:45 - 10:15' (or '9:45-10:15') -> (start, end) minutes, None when it is not a window."""
    m = _WINDOW.match(text or '')
    if not m:
        return None
    a = int(m.group(1)) * 60 + int(m.group(2))
    b = int(m.group(3)) * 60 + int(m.group(4))
    return (a, b) if b > a else None


def _num(v):
    return v if spec.isnum(v) else float('nan')


def _pct(p):
    return f"{p * 100:.0f}%"


def draw_cone_chart(s: BaseSpec, f: dict, today: list, row: dict, phase: str, png_path: str) -> bool:
    """One pick's cone chart (cone::draw_cone_chart) to png_path; False when it could not be written."""
    px, py, pw, ph = s.plot()
    origin_end = today[-1]['end'] if today else 0
    p0 = f['origin_price']
    hz = [(h, f['horizons'].get(str(h), {'cut': True})) for h in spec.HORIZONS]
    lo, hi = 1e300, -1e300
    for b in today:
        if b['end'] > s.t0_min and b['start'] < s.t1_min:
            lo, hi = min(lo, b['l']), max(hi, b['h'])
    for _, n in hz:
        if not n.get('cut', True):
            lo, hi = min(lo, n['q10']), max(hi, n['q90'])
    if not hi > lo:
        lo, hi = p0 * 0.98, p0 * 1.02
    rng = hi - lo
    lv = f.get('levels') or {}
    levels = []
    for name, key in (("Buy", 'buy_start'), ("Sell 1", 't1'), ("Sell 2", 't2'), ("Sell 3", 't3'), ("Stop", 'stop')):
        v = _num(lv.get(key))
        if spec.isnum(v) and lo - rng < v < hi + rng:
            levels.append((name, v))
            lo, hi = min(lo, v), max(hi, v)
    wd = _num(f.get('worst_dip_pct'))
    dip = p0 * (1 - wd / 100.0) if spec.isnum(wd) else float('nan')
    if spec.isnum(dip):
        lo = min(lo, dip)

    try:
        cv = _Canvas(s.width, s.height)
    except Exception:           # no matplotlib: no chart (the cone itself is still written)
        return False
    _base(cv, s)
    ax = PriceAxis(s, lo, hi)
    _axis(cv, ax)
    from matplotlib.patches import Rectangle
    clip = Rectangle((px, py), pw, ph, transform=cv.ax.transData)
    cv.clip = clip

    def band(fieldname, r, g, b, yoff):
        w = parse_window(row.get(fieldname))
        if not w:
            return
        x0, x1 = s.x(max(w[0], s.t0_min)), s.x(min(w[1], s.t1_min))
        if x1 <= x0:
            return
        cv.rect(x0, py, x1 - x0, ph, (r, g, b, 0.15))
        cv.rect(x0, py + yoff, x1 - x0, 4, (r, g, b, 0.9))
    band('Entry_Window', 0.10, 0.60, 0.30, 0)
    band('Peak_Window', 0.95, 0.60, 0.10, 5)
    cw = max(1.0, (s.x(spec.BAR_MIN) - s.x(0)) * 0.7)
    for b in today:
        if b['end'] <= s.t0_min or b['start'] >= s.t1_min:
            continue
        xc = s.x(b['start'] + spec.BAR_MIN / 2.0)
        up = b['c'] >= b['o']
        col = (0.15, 0.55, 0.3, 1) if up else (0.75, 0.2, 0.2, 1)
        cv.line([xc, xc], [ax.y(b['h']), ax.y(b['l'])], col, 1)
        y0, y1 = ax.y(max(b['o'], b['c'])), ax.y(min(b['o'], b['c']))
        cv.rect(xc - cw / 2, y0, cw, max(1.0, y1 - y0), col)
    pu = _num(f.get('p_up_60'))
    down = spec.isnum(pu) and pu < 0.40
    cr = (0.80, 0.22, 0.45) if down else (0.20, 0.45, 0.85)          # leaning down: magenta
    xs = [s.x(origin_end)]
    qs = [[p0] for _ in range(5)]
    for h, n in hz:
        if n.get('cut', True):
            continue
        xs.append(s.x(origin_end + h))
        for t, k in enumerate(spec.TAU_KEYS):
            qs[t].append(n[k])

    def poly(lo_i, hi_i, alpha):
        if len(xs) < 2:
            return
        pts = [(xs[k], ax.y(qs[hi_i][k])) for k in range(len(xs))]
        pts += [(xs[k], ax.y(qs[lo_i][k])) for k in reversed(range(len(xs)))]
        cv.poly(pts, (cr[0], cr[1], cr[2], alpha))
    poly(0, 4, 0.18)
    poly(1, 3, 0.30)
    if len(xs) >= 2:
        cv.line(xs, [ax.y(q) for q in qs[2]], (cr[0] * 0.6, cr[1] * 0.6, cr[2] * 0.8, 1), 1.8, (6, 4))
    cv.circle(s.x(origin_end), ax.y(p0), 3.5, (0.2, 0.2, 0.25, 0.8))
    win = f.get('window_min') or 0
    if spec.isnum(dip) and win > 0:
        cv.line([s.x(origin_end), s.x(origin_end + win)], [ax.y(dip), ax.y(dip)], (0.55, 0.35, 0.10, 1), 1.5, (2, 3))
    for name, v in levels:
        stop, buy = name == "Stop", name == "Buy"
        col = (0.80, 0.15, 0.15, 1) if stop else (0.10, 0.55, 0.25, 1)
        yy = math.floor(ax.y(v)) + 0.5
        cv.line([px, px + pw], [yy, yy], col, 1.3, None if (stop or buy) else (6, 3))
        cv.clip = None
        cv.text(px + pw - 4, yy - 3, f"{name} {price_text(v)}", 10.5, col, 2)   # clipped in C++: inside the plot
        cv.clip = clip
    cv.clip = None
    ph_name = "day" if phase == "regular" else "pre-market" if phase == "pre" else "after-hours"
    title = f"{f['ticker']}  forecast cone  ({ph_name}, from {spec.hhmm(origin_end)} at {price_text(p0)})"
    cv.text(px, 24, title, 15, (0.1, 0.1, 0.15, 1), 0, bold=True)
    last = None
    for h, n in hz:
        if not n.get('cut', True):
            last = (h, n)
    if last:
        h, n = last
        label = (f"{h}m 80%: {price_text(n['q10'])}-{price_text(n['q90'])}  50%: {price_text(n['q25'])}-"
                 f"{price_text(n['q75'])}  up {_pct(n['p_up'])}")
    else:
        label = "no horizon fits before the session end"
    if spec.isnum(_num(f.get('p_t1_first'))):
        label += "  T1 first " + _pct(f['p_t1_first'])
    if spec.isnum(_num(f.get('p_new_high'))):
        label += "  new high " + _pct(f['p_new_high'])
    if spec.isnum(wd):
        label += f"  dip {wd:.1f}%"
    if f.get('baseline'):
        label += "  (baseline)"
    cv.text(px, 44, label, 11.5, (0.2, 0.2, 0.3, 1), 0)
    try:
        cv.save(png_path)
    except OSError:
        return False
    return True
