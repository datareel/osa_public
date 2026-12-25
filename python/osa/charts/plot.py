# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""plot: a small matplotlib-like figure for the SIP charts (docs/sip_charts.md), written as SVG with the standard
library only. The engine draws the same figure into a PNG (cairo + pango); this keeps its geometry: figure inches x
dpi, axes as figure fractions, points for line widths, marker sizes and fonts (DejaVu Sans), MaxNLocator ticks,
matplotlib's dash scaling and cap styles, and savefig's bbox_inches='tight' crop (every artist's extent + 0.1 inch).

Coordinates are display pixels: origin bottom left, y up. The saved SVG is the crop box: an SVG x is x - crop.x0, an
SVG y is crop.y1 - y, so a level lands on the same row as in the engine's PNG whenever the crop is the same.

Text is measured with DejaVu Sans' own advance widths (font_metrics.py) where the engine asks pango: no kerning and no
hinting, so a text box (and the tight crop, when a text sets its edge) can be a pixel or two off the engine's. The SVG
names the font; a viewer without it draws a fallback font from the same anchor (text-anchor start / middle / end).

Elements that the tests and the docs look for carry a class (and data-* values): the plot frame, the level lines, the
candles, the timeline rows. Every number is written with 2 decimals, so the same input gives the same bytes."""
import math
import os

from osa.charts.font_metrics import STYLES
from osa.core import json_io

NAN = float("nan")


# -- colours ------------------------------------------------------------------------------------------------------
class RGBA:
    __slots__ = ("r", "g", "b", "a")

    def __init__(self, r=0.0, g=0.0, b=0.0, a=1.0):
        self.r, self.g, self.b, self.a = r, g, b, a

    def hex(self):
        return "#%02x%02x%02x" % tuple(int(round(max(0.0, min(1.0, x)) * 255)) for x in (self.r, self.g, self.b))


def color(h, alpha=1.0):
    c = RGBA(a=alpha)
    if h == "white":
        c.r = c.g = c.b = 1.0
    elif len(h) == 7 and h[0] == "#":
        c.r, c.g, c.b = int(h[1:3], 16) / 255.0, int(h[3:5], 16) / 255.0, int(h[5:7], 16) / 255.0
    elif h and (h[0].isdigit() or h[0] == "."):    # a gray level '0.8'
        c.r = c.g = c.b = float(h)
    return c


# -- boxes and fonts ----------------------------------------------------------------------------------------------
class Box:
    __slots__ = ("x0", "y0", "x1", "y1")

    def __init__(self):
        self.x0 = self.y0 = math.inf
        self.x1 = self.y1 = -math.inf

    def empty(self):
        return not (self.x1 >= self.x0 and self.y1 >= self.y0)

    def add(self, x, y):
        self.x0, self.y0 = min(self.x0, x), min(self.y0, y)
        self.x1, self.y1 = max(self.x1, x), max(self.y1, y)
        return self

    def add_box(self, b):
        if not b.empty():
            self.add(b.x0, b.y0)
            self.add(b.x1, b.y1)
        return self

    def w(self):
        return self.x1 - self.x0

    def h(self):
        return self.y1 - self.y0

    def copy(self):
        b = Box()
        b.x0, b.y0, b.x1, b.y1 = self.x0, self.y0, self.x1, self.y1
        return b


def box(x0, y0, x1, y1):
    return Box().add(x0, y0).add(x1, y1)


class Font:
    __slots__ = ("size", "bold", "italic")

    def __init__(self, size=10.0, bold=False, italic=False):
        self.size, self.bold, self.italic = float(size), bold, italic


class TextLayout:
    def __init__(self):
        self.w = self.h = self.line_h = self.descent = 0.0
        self.lines = []


def _style(f):
    return STYLES["bold" if f.bold else "oblique" if f.italic else "regular"]


def text_width(s, f, dpi):
    """the advance width in pixels of one line at the font's absolute size (size x dpi / 72)"""
    upem, _top, _bottom, missing, widths = _style(f)
    px = f.size * dpi / 72.0
    return sum(widths.get(ch, missing) for ch in s) * px / upem


def measure(f, dpi, text, linespacing):
    """matplotlib's text box: lines of the font's height ("lp" ink ascent + descent) spaced linespacing x the height"""
    upem, top, bottom, _missing, _w = _style(f)
    px = f.size * dpi / 72.0
    t = TextLayout()
    t.lines = text.split("\n")
    asc, desc = top * px / upem, -bottom * px / upem
    t.line_h, t.descent = asc + desc, desc
    t.w = max(text_width(ln if ln else " ", f, dpi) for ln in t.lines)
    t.h = t.line_h + (len(t.lines) - 1) * t.line_h * linespacing
    return t


def _n(v):
    s = "%.2f" % v
    return "0.00" if s == "-0.00" else s


def _esc(s):
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")


def _fill(c, attr="fill"):
    out = ' %s="%s"' % (attr, c.hex())
    if c.a < 1:
        out += ' %s-opacity="%s"' % (attr, _n(c.a) if c.a >= 0.01 else "%.3f" % c.a)
    return out


def _extra(cls, data):
    out = ""
    if cls:
        out += ' class="%s"' % cls
    for k in sorted(data or {}):
        out += ' data-%s="%s"' % (k, _esc(str(data[k])))
    return out


class _Item:
    __slots__ = ("z", "order", "svg", "extent", "clip")

    def __init__(self, z, order, svg, extent, clip):
        self.z, self.order, self.svg, self.extent, self.clip = z, order, svg, extent, clip


class Fig:
    def __init__(self, w_in, h_in, dpi):
        self.w_in, self.h_in, self.dpi = float(w_in), float(h_in), float(dpi)
        self.items = []

    def W(self):
        return self.w_in * self.dpi

    def H(self):
        return self.h_in * self.dpi

    def pt(self, p):
        """points -> pixels"""
        return p * self.dpi / 72.0

    def measure(self, t, f, ls=1.2):
        return measure(f, self.dpi, t, ls)

    def add(self, z, svg, ext=None, clip=None):
        """svg(X, Y) -> the element's text, X / Y the crop's x and y transforms; clip: a Box (display pixels)"""
        self.items.append(_Item(float(z), len(self.items), svg, ext if ext is not None else Box(), clip))

    # A text at (x, y) display pixels with matplotlib's ha / va ('left'|'center'|'right', 'top'|'center'|'bottom'|
    # 'baseline'); rotation 0 or 90. box_pad_pt >= 0: a rounded backing (pad in points). Returns its extent.
    def text(self, x, y, s, f, c, ha, va, z=3.0, ls=1.2, rotation=0, box_pad_pt=-1.0, box_color=None, cls="",
             data=None):
        if box_color is None:
            box_color = RGBA(1, 1, 1, 0.9)
        t = self.measure(s, f, ls)
        w, h = (t.h, t.w) if rotation else (t.w, t.h)
        x0 = x if ha == "left" else x - w if ha == "right" else x - w / 2
        y0 = y if va == "bottom" else y - h if va == "top" else y - t.descent if va == "baseline" else y - h / 2
        b = box(x0, y0, x0 + w, y0 + h)
        ext = b.copy()
        pad = self.pt(box_pad_pt) if box_pad_pt >= 0 else 0.0
        if box_pad_pt >= 0:
            ext.x0 -= pad
            ext.y0 -= pad
            ext.x1 += pad
            ext.y1 += pad
        size = f.size * self.dpi / 72.0
        font = ' font-family="DejaVu Sans, sans-serif" font-size="%s"' % _n(size)
        if f.bold:
            font += ' font-weight="bold"'
        if f.italic:
            font += ' font-style="oblique"'
        anchor = {"left": "start", "right": "end"}.get(ha, "middle")

        def svg(X, Y):
            out = []
            if box_pad_pt >= 0:
                out.append('<rect x="%s" y="%s" width="%s" height="%s" rx="%s"%s/>' % (
                    _n(X(b.x0 - pad)), _n(Y(b.y1 + pad)), _n(b.w() + 2 * pad), _n(b.h() + 2 * pad), _n(pad),
                    _fill(box_color)))
            for i, ln in enumerate(t.lines):
                if rotation == 90:
                    cx = b.x0 + (t.line_h - t.descent) + i * t.line_h * ls
                    cy = (b.y0 + b.y1) / 2
                    out.append('<text transform="translate(%s %s) rotate(-90)" text-anchor="middle"%s%s%s>%s</text>' % (
                        _n(X(cx)), _n(Y(cy)), font, _fill(c), _extra(cls, data), _esc(ln)))
                    continue
                baseline = b.y1 - (t.line_h - t.descent) - i * t.line_h * ls
                lx = b.x0 if ha == "left" else b.x1 if ha == "right" else (b.x0 + b.x1) / 2
                out.append('<text x="%s" y="%s" text-anchor="%s"%s%s%s>%s</text>' % (
                    _n(X(lx)), _n(Y(baseline)), anchor, font, _fill(c), _extra(cls, data), _esc(ln)))
            return "\n".join(out)

        self.add(z, svg, ext)
        return ext

    def line(self, pts, width_pt, c, z=2.0, dash=None, cap="projecting", clip=True, clipbox=None, cls="", data=None):
        """a polyline in display pixels; width in points; dashes in points (already scaled); cap butt|projecting|round.
        A NaN point breaks the line."""
        ext = Box()
        for x, y in pts:
            if math.isfinite(x) and math.isfinite(y):
                ext.add(x, y)
        w = self.pt(width_pt)
        caps = {"butt": "butt", "round": "round"}.get(cap, "square")
        dash = [self.pt(d) for d in (dash or [])]

        def svg(X, Y):
            d, pen = [], False
            for x, y in pts:
                if not (math.isfinite(x) and math.isfinite(y)):
                    pen = False
                    continue
                d.append(("L" if pen else "M") + _n(X(x)) + " " + _n(Y(y)))
                pen = True
            if not d:
                return ""
            out = '<path d="%s" fill="none"%s stroke-width="%s" stroke-linecap="%s" stroke-linejoin="round"' % (
                " ".join(d), _fill(c, "stroke"), _n(w), caps)
            if dash:
                out += ' stroke-dasharray="%s"' % " ".join(_n(x) for x in dash)
            return out + _extra(cls, data) + "/>"

        self.add(z, svg, Box() if clip else ext, clipbox if (clip and clipbox is not None) else None)

    def rect(self, r, c, z=1.0, clipbox=None, cls="", data=None):
        def svg(X, Y):
            return '<rect x="%s" y="%s" width="%s" height="%s"%s%s/>' % (
                _n(X(r.x0)), _n(Y(r.y1)), _n(r.w()), _n(r.h()), _fill(c), _extra(cls, data))
        self.add(z, svg, Box(), clipbox)

    def poly(self, pts, c, z=1.0, clipbox=None, cls="", data=None):
        """a closed filled polygon (display pixels)"""
        def svg(X, Y):
            return '<path d="%s Z"%s%s/>' % (" ".join(("L" if i else "M") + _n(X(x)) + " " + _n(Y(y))
                                                      for i, (x, y) in enumerate(pts)), _fill(c), _extra(cls, data))
        self.add(z, svg, Box(), clipbox)

    def stroke_rect(self, r, c, width_px, z=1.0, cls="", data=None):
        """a rectangle's outline, its line width in pixels (cairo_rectangle + cairo_stroke: the TAM gamma legend frame)"""
        def svg(X, Y):
            return '<rect x="%s" y="%s" width="%s" height="%s" fill="none"%s stroke-width="%s"%s/>' % (
                _n(X(r.x0)), _n(Y(r.y1)), _n(r.w()), _n(r.h()), _fill(c, "stroke"), _n(width_px), _extra(cls, data))
        self.add(z, svg, Box())

    def dot(self, x, y, diam_pt, face, edge, edge_pt, z=6.0, cls="", data=None):
        """a circle marker: diameter in points (scatter: sqrt(s)), edge width in points"""
        r, ew = self.pt(diam_pt) / 2, self.pt(edge_pt)
        ext = box(x - r - ew / 2, y - r - ew / 2, x + r + ew / 2, y + r + ew / 2)

        def svg(X, Y):
            return '<circle cx="%s" cy="%s" r="%s"%s%s stroke-width="%s"%s/>' % (
                _n(X(x)), _n(Y(y)), _n(r), _fill(face), _fill(edge, "stroke"), _n(ew), _extra(cls, data))
        self.add(z, svg, Box())
        return ext

    def arrow(self, x0, y0, x1, y1, c, lw_pt, mutation_pt, z=5.0):
        """an arrow '-|>' from (x0, y0) to (x1, y1), head length / width from the text size (points)"""
        hl, hw, w = self.pt(0.4 * mutation_pt), self.pt(0.2 * mutation_pt), self.pt(lw_pt)

        def svg(X, Y):
            ax, ay, bx, by = X(x0), Y(y0), X(x1), Y(y1)
            dx, dy = bx - ax, by - ay
            L = math.hypot(dx, dy)
            if L <= 0:
                return ""
            ux, uy = dx / L, dy / L
            hx, hy = bx - ux * hl, by - uy * hl
            st = _fill(c, "stroke") + ' stroke-width="%s"' % _n(w)
            return ('<path d="M%s %s L%s %s" fill="none"%s stroke-linecap="butt"/>\n'
                    '<path d="M%s %s L%s %s L%s %s Z"%s%s/>') % (
                _n(ax), _n(ay), _n(hx), _n(hy), st,
                _n(bx), _n(by), _n(hx - uy * hw), _n(hy + ux * hw), _n(hx + uy * hw), _n(hy - ux * hw), _fill(c), st)
        self.add(z, svg, Box())

    def tight(self):
        """savefig(bbox_inches='tight', pad_inches=0.1): every item's extent + 0.1 inch"""
        b = Box()
        for it in self.items:
            b.add_box(it.extent)
        pad = 0.1 * self.dpi
        b.x0 -= pad
        b.y0 -= pad
        b.x1 += pad
        b.y1 += pad
        return b

    def to_svg(self, full=False):
        """(svg text, crop box); full: the whole figure (savefig without bbox_inches: the TAM report charts)"""
        crop = box(0.0, 0.0, self.W(), self.H()) if full else self.tight()
        pw, ph = int(round(crop.w())), int(round(crop.h()))

        def X(x):
            return x - crop.x0

        def Y(y):
            return crop.y1 - y
        clips, defs, body = {}, [], []
        for it in sorted(self.items, key=lambda i: (i.z, i.order)):
            s = it.svg(X, Y)
            if not s:
                continue
            if it.clip is not None:
                key = (_n(it.clip.x0), _n(it.clip.y0), _n(it.clip.x1), _n(it.clip.y1))
                if key not in clips:
                    clips[key] = "c%d" % len(clips)
                    defs.append('<clipPath id="%s"><rect x="%s" y="%s" width="%s" height="%s"/></clipPath>' % (
                        clips[key], _n(X(it.clip.x0)), _n(Y(it.clip.y1)), _n(it.clip.w()), _n(it.clip.h())))
                s = '<g clip-path="url(#%s)">\n%s\n</g>' % (clips[key], s)
            body.append(s)
        head = ('<svg xmlns="http://www.w3.org/2000/svg" width="%d" height="%d" viewBox="0 0 %d %d" '
                'data-crop-x0="%s" data-crop-y1="%s">\n') % (pw, ph, pw, ph, _n(crop.x0), _n(crop.y1))
        out = head + '<rect x="0" y="0" width="%d" height="%d" fill="#ffffff"/>\n' % (pw, ph)
        if defs:
            out += "<defs>\n" + "\n".join(defs) + "\n</defs>\n"
        return out + "\n".join(body) + "\n</svg>\n", crop

    def save(self, path, full=False):
        """(ok, crop box): the SVG written atomically; full: the whole figure, no tight crop"""
        text, crop = self.to_svg(full)
        d = os.path.dirname(path)
        if d:
            try:
                os.makedirs(d, exist_ok=True)
            except OSError:
                return False, crop
        ok, _why = json_io.atomic_write(path, text)
        return ok, crop


# -- axes ---------------------------------------------------------------------------------------------------------
class Axes:
    def __init__(self, fig, left, bottom, right, top):
        self.fig = fig
        self.l, self.b, self.r, self.t = left, bottom, right, top
        self.xmin, self.xmax, self.ymin, self.ymax = 0.0, 1.0, 0.0, 1.0

    def box(self):
        return box(self.l * self.fig.W(), self.b * self.fig.H(), self.r * self.fig.W(), self.t * self.fig.H())

    def X(self, x):
        return (self.l + (self.r - self.l) * (x - self.xmin) / (self.xmax - self.xmin)) * self.fig.W()

    def Y(self, y):
        return (self.b + (self.t - self.b) * (y - self.ymin) / (self.ymax - self.ymin)) * self.fig.H()

    def ax_x(self, f):
        return (self.l + (self.r - self.l) * f) * self.fig.W()

    def ax_y(self, f):
        return (self.b + (self.t - self.b) * f) * self.fig.H()


def dashes(ls, lw):
    """matplotlib's dash patterns (lines.scale_dashes: x the line width)"""
    if ls == "--":
        return [3.7 * lw, 1.6 * lw]
    if ls == ":":
        return [1 * lw, 1.65 * lw]
    if ls == "-.":
        return [6.4 * lw, 1.6 * lw, 1 * lw, 1.6 * lw]
    return []


# -- ticks --------------------------------------------------------------------------------------------------------
def max_n_ticks(vmin, vmax, nbins):
    """MaxNLocator(nbins, steps=[1, 2, 2.5, 5, 10], min_n_ticks=2): matplotlib's _raw_ticks"""
    dv, meanv, offset = abs(vmax - vmin), (vmax + vmin) / 2, 0.0
    if dv == 0:
        return [vmin]
    if abs(meanv) / dv >= 100:
        offset = math.copysign(10 ** math.floor(math.log10(abs(meanv))), meanv)
    scale = 10 ** math.floor(math.log10(dv / nbins))
    _vmin, _vmax = vmin - offset, vmax - offset
    st = (0.1, 0.2, 0.25, 0.5, 1, 2, 2.5, 5, 10, 20)
    raw = (_vmax - _vmin) / nbins
    istep = 9
    for i in range(10):
        if st[i] * scale >= raw:
            istep = i
            break

    def closeto(ms, edge, step):
        tol = 1e-10
        if offset > 0:
            digits = math.log10(offset / step)
            tol = min(0.4999, max(1e-10, 10 ** (digits - 12)))
        return abs(ms - edge) < tol
    ticks = []
    for i in range(istep, -1, -1):
        step = st[i] * scale
        best = math.floor(_vmin / step) * step

        def le(x):
            d = math.floor(x / step)
            m = x - d * step
            return d + 1 if closeto(m / step, 1, step) else d

        def ge(x):
            d = math.floor(x / step)
            m = x - d * step
            return d if closeto(m / step, 0, step) else d + 1
        lo, hi = le(_vmin - best), ge(_vmax - best)
        ticks = []
        k = lo
        while k <= hi:
            ticks.append(k * step + best)
            k += 1
        if sum(1 for tk in ticks if _vmin <= tk <= _vmax) >= 2:
            break
    return [tk + offset for tk in ticks]


def scalar_labels(ticks):
    """ScalarFormatter's text of a tick (the fewest decimals that keep every tick exact)"""
    dec = 0
    while dec < 10:
        sc = 10 ** dec
        if all(abs(round(t * sc) / sc - t) <= 1e-9 * max(1.0, abs(t)) for t in ticks):
            break
        dec += 1
    out = []
    for t in ticks:
        s = "%.*f" % (dec, 0.0 if abs(t) < 0.5 * 10 ** (-dec) else t)
        if s[0] == "-":
            s = "−" + s[1:]      # matplotlib's minus sign
        out.append(s)
    return out
