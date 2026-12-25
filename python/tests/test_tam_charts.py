# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The TAM report charts as SVG (python/osa/data/tamreport/chart.py, the twin of cpp/src/data/tamreport/tam_chart.cpp).
The engine draws PNG files with cairo, so there is no byte parity: each SVG is parsed with xml.etree and its geometry is
checked against values computed here from the same inputs with the engine's layout constants (figure inches x 110 dpi,
the panels' figure fractions, the y limits, X / Y), not with the drawing code. The whole figure is saved (no crop), so
an SVG y is the figure height minus the display y.

  * the trend chart of synthetic daily bars (QZTA): 1650 x 1870, the five panels' spines, every series with its colour,
    the SAR dots, the trend shading, the future zone on every panel, the price targets and an extra level at their
    rows (the limits widen to show them), the projected path, the implied move cone, the catalysts (numbered, stacked,
    the skipped ones), the earnings line on every panel, the MACD histogram, the RSI references, the score bars, the
    footer; plot_bars; an intraday run's two-line time labels; the same input giving the same bytes; the failures;
  * the gamma charts: test_tam_pages.cpp's A238 thin chain and A239 uneven spacing / header cases on gamma_plot, then
    both SVGs: 1540 x 990 and 1540 x 770, the bars at their strikes and widths and never overlapping, a thin chain's
    far strikes drawn and a tiny bar at least 2 pixels tall, the walls and price lines, the header wording and the
    public chart carrying no vendor raw number (no open interest, no short % of float, no days to cover)."""
import math
import os
import re
import unittest
import xml.etree.ElementTree as ET

from osa.charts.font_metrics import STYLES
from osa.data.hold_data import htime
from osa.data.tamreport import analysis as AN
from osa.data.tamreport import chart as C
from osa.data.tamreport.frame import Frame

from .scen import scratch

DPI = 110.0
GENERATED, TODAY = "2026-12-24 20:30:00", "2026-12-24"


def pt(p):
    return p * DPI / 72.0


def svg(path):
    return ET.parse(path).getroot()


def of(root, cls, **data):
    return [e for e in root.iter() if e.get("class") == cls and
            all(e.get("data-" + k.replace("_", "-")) == str(v) for k, v in data.items())]


def points(d):
    nums = [float(t) for t in re.sub(r"[MLZ]", " ", d).split()]
    return list(zip(nums[0::2], nums[1::2]))


def read(p):
    with open(p, encoding="utf-8") as fh:
        return fh.read()


def texts(root):
    return [e.text or "" for e in root.iter() if e.tag.endswith("text")]


def near(a, b, tol=0.011):
    return abs(a - b) <= tol


def descent(size_pt):
    upem, _top, bottom, _m, _w = STYLES["regular"]
    return -bottom * size_pt * DPI / 72.0 / upem


# ---- synthetic inputs -------------------------------------------------------------------------------------------
def business_days(first, count):
    out, d = [], htime.parse_day(first)
    while len(out) < count:
        if htime.weekday_mon0(d) < 5:
            out.append(htime.day_iso(d))
        d += 1
    return out


def daily_bars(count=260):
    b = AN.Bars()
    for i, day in enumerate(business_days("2025-01-06", count)):
        c = 20 + 3 * math.sin(i / 9.0) + 0.012 * i
        b.index.append(day + " 00:00:00")
        b.o.append(c - 0.1)
        b.h.append(c + 0.4)
        b.l.append(c - 0.4)
        b.c.append(c)
        b.v.append(100000.0 + (i * 37) % 5000)
    return b


def after_last(b, k):
    """the k-th business day after the last bar"""
    d = htime.parse_day(b.index[-1][:10])
    while k:
        d += 1
        if htime.weekday_mon0(d) < 5:
            k -= 1
    return htime.day_iso(d)


def trend_inputs(plot_bars=200):
    b = daily_bars()
    s = AN.Settings()
    a = AN.calculate(b, s)
    f, _bars = AN.forecast(b, a, s, AN.polyfit_slope(b.c[-20:]))
    close = b.c[-1]
    f.update({"Action": "HOLD", "Reason": "synthetic test", "Trend": "Bullish", "Trend_Age_Bars": 7,
              "Expected_Remaining_Bars": 6.0, "Expected_End": after_last(b, 6), "Projected_Price_At_End": close + 1.25,
              "Sell_Target_1": close + 0.8, "Sell_Target_2": close + 1.6, "Sell_Target_3": 40.0,
              "Buy_Target_1": close - 0.8, "Buy_Target_2": float("nan"), "Buy_Target_3": float("nan"),
              "Stop": close - 1.9})
    ti = C.TrendInputs()
    ti.symbol, ti.generated, ti.b, ti.a, ti.f = "QZTA", GENERATED, b, a, f
    ti.plot_bars = plot_bars
    ti.title_extra = "QZT synthetic extra line"
    ti.levels_extra = [("Plan entry", close - 0.4, "#123456")]
    ti.options = {"Implied_Move": 1.5, "Implied_Move_Expiration": after_last(b, 10)}
    ti.next_earnings = after_last(b, 5) + " 00:00:00"
    nxt = htime.day_iso(htime.parse_day(b.index[-1][:10]) + 1)
    ti.catalysts = Frame(["Number", "Type", "Timestamp", "Detail"], None, [
        {"Number": 1, "Type": "News", "Timestamp": b.index[0], "Detail": "before the plotted bars"},
        {"Number": 2, "Type": "News", "Timestamp": b.index[-30], "Detail": "kept"},
        {"Number": 3, "Type": "Analyst", "Timestamp": b.index[-29], "Detail": "kept, stacked"},
        {"Number": 4, "Type": "Earnings (upcoming)", "Timestamp": b.index[-10], "Detail": "never drawn"},
        {"Number": 5, "Type": "News", "Timestamp": nxt + " 00:00:00", "Detail": "the day after the last bar"},
        {"Number": 6, "Type": "News", "Timestamp": after_last(b, 3) + " 00:00:00", "Detail": "too late"}])
    return ti


class Layout:
    """the engine's trend chart layout, from its constants"""

    def __init__(self, ti, title_lines):
        self.W, self.H = 15 * DPI, 17 * DPI
        N = ti.b.size()
        self.s0 = N - ti.plot_bars if N > ti.plot_bars else 0
        self.n = N - self.s0
        self.pad = ti.future_bars + max(int(self.n * 0.12), 10)
        self.x_end = self.n - 1 + self.pad
        top = 1 - (pt(10 * 1.17 * title_lines + 44 + 4) + 4) / self.H
        bottom = 0.012 + pt(8 + 3.5 + 3.5 + 6) / self.H
        self.left, self.right = 78 / self.W, 1 - pt(12) / self.W
        gap = 53 / self.H
        avail = top - bottom - 4 * gap
        self.panels, t = [], top
        for r in (4.2, 1.4, 1.2, 1.2, 1.2):
            h = avail * r / 9.2
            self.panels.append((t - h, t))
            t -= h + gap

    def X(self, x):
        return (self.left + (self.right - self.left) * (x + 1) / (self.x_end + 2)) * self.W

    def row(self, k, y, ymin, ymax):
        b, t = self.panels[k]
        return self.H - (b + (t - b) * (y - ymin) / (ymax - ymin)) * self.H


def price_limits(ti, L):
    """panel 1's y limits: the series, the projection and the cone, 5% margins, then every level"""
    a, s0 = ti.a, L.s0
    vals = []
    for c in (ti.b.c, a.sma200, a.sma50, a.ema20, a.ema9, a.vwap, a.psar):
        vals += [v for v in c[s0:] if v == v]
    close = ti.f["Close"]
    vals += [ti.f["Projected_Price_At_End"], close - 1.5, close + 1.5]   # the cone's ends: the full move by expiry
    lo, hi = min(vals), max(vals)
    d = hi - lo
    lo, hi = lo - 0.05 * d, hi + 0.05 * d
    for k in ("Sell_Target_1", "Sell_Target_2", "Sell_Target_3", "Buy_Target_1", "Stop"):
        lo, hi = min(lo, ti.f[k]), max(hi, ti.f[k])
    lo = min(lo, ti.levels_extra[0][1])
    return lo, hi


class TrendChart(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = scratch("tam_charts_trend")
        cls.ti = trend_inputs()
        cls.path = os.path.join(cls.dir, "QZTA_trend.svg")
        assert C.plot_trend_chart(cls.ti, cls.path)
        cls.root = svg(cls.path)
        cls.L = Layout(cls.ti, 4)
        cls.lo, cls.hi = price_limits(cls.ti, cls.L)

    def test_figure_size_and_the_five_panels(self):
        r, L = self.root, self.L
        self.assertEqual((r.get("width"), r.get("height")), ("1650", "1870"))
        self.assertEqual((r.get("data-crop-x0"), r.get("data-crop-y1")), ("0.00", "1870.00"))
        for k, name in enumerate(("price", "macd", "rsi", "adx", "score")):
            b, t = L.panels[k]
            # the engine frames macd, rsi and adx twice: the same spines again
            left = of(r, "spine", panel=name, side="left")
            self.assertEqual(len(left), 2 if name in ("macd", "rsi", "adx") else 1)
            (x0, y0), (x1, y1) = points(left[0].get("d"))
            self.assertTrue(near(x0, L.left * L.W) and near(x1, L.left * L.W))
            self.assertTrue(near(y0, L.H - b * L.H) and near(y1, L.H - t * L.H))
            (bx0, by0), (bx1, by1) = points(of(r, "spine", panel=name, side="bottom")[0].get("d"))
            self.assertTrue(near(bx0, L.left * L.W) and near(bx1, L.right * L.W) and near(by0, by1))
            # the future zone on every panel: from half a bar past the last bar to the end of the axis
            z = of(r, "future", panel=name)
            self.assertEqual(len(z), 1)
            self.assertTrue(near(float(z[0].get("x")), L.X(L.n - 0.5)))
            self.assertTrue(near(float(z[0].get("width")), L.X(L.x_end) - L.X(L.n - 0.5), 0.02))
            self.assertTrue(near(float(z[0].get("y")), L.H - t * L.H))
            self.assertEqual(z[0].get("fill"), C.FUTURE)

    def test_title_and_footer(self):
        lines = [e.text for e in of(self.root, "title", panel="price")]
        b = self.ti.b
        self.assertEqual(lines, ["QZTA (1d bars)  " + b.index[60][:10] + "  to  " + b.index[-1][:10] +
                                 "  |  Generated: " + GENERATED, "ACTION: HOLD - synthetic test",
                                 "Bullish for 7 bars, ~6 more bars (to " + self.ti.f["Expected_End"] + ")",
                                 "QZT synthetic extra line"])
        foot = of(self.root, "footer")
        self.assertEqual(foot[0].text, "QZTA  |  Last bar: " + b.index[-1][:10] + "  |  Generated: " + GENERATED +
                         "  |  Rules based estimate - not financial advice")
        titles = [e.text for e in self.root.iter() if e.get("class") == "title" and e.get("data-panel") != "price"]
        self.assertEqual(titles, ["MACD (12, 26, 9)", "RSI 14 (30 / 50 / 70)", "ADX 14 (below threshold = sideways)",
                                  "Trend score (sum of 7 indicator votes, threshold +/-3)"])

    def test_every_series_with_its_colour_and_the_close_points(self):
        r, L = self.root, self.L
        want = {("price", "Close"): (C.CLOSE, 1.3), ("price", "SMA 200"): (C.SMA_200, 1.8),
                ("price", "SMA 50"): (C.SMA_50, 1.6), ("price", "EMA 20"): (C.EMA_20, 1.5),
                ("price", "EMA 9"): (C.EMA_9, 1.2), ("price", "VWAP"): (C.VWAP_C, 1.7),
                ("macd", "MACD"): (C.LINE_1, 1.5), ("macd", "Signal"): (C.LINE_2, 1.5),
                ("rsi", "RSI 14"): (C.LINE_1, 1.5),
                ("adx", "ADX 14"): (C.INK, 1.5), ("adx", "+DI"): (C.LINE_1, 1.2), ("adx", "-DI"): (C.LINE_2, 1.2)}
        for (panel, name), (colour, lw) in want.items():
            e = of(r, "series", panel=panel, name=name)
            self.assertEqual(len(e), 1, name)
            self.assertEqual(e[0].get("stroke"), colour, name)
            self.assertEqual(e[0].get("stroke-width"), "%.2f" % pt(lw), name)
        pts = points(of(r, "series", panel="price", name="Close")[0].get("d"))
        close = self.ti.b.c[L.s0:]
        self.assertEqual(len(pts), L.n)
        for i in (0, 57, L.n - 1):
            self.assertTrue(near(pts[i][0], L.X(i)))
            self.assertTrue(near(pts[i][1], L.row(0, close[i], self.lo, self.hi)))
        # SMA 200 starts after its warm-up: its path has only the finite points
        sma = [v for v in self.ti.a.sma200[L.s0:] if v == v]
        self.assertEqual(len(points(of(r, "series", panel="price", name="SMA 200")[0].get("d"))), len(sma))
        legend = {e.text for e in of(r, "legend")}
        for name in ("Bullish trend", "Bearish trend", "Close", "SMA 200", "SAR (below price)", "Projected path",
                     "Catalyst (numbered)",
                     "Options implied move +/-1.50 by " + self.ti.options["Implied_Move_Expiration"],
                     "Histogram", "Trend threshold (20)", "Sideways"):
            self.assertIn(name, legend)

    def test_sar_dots_and_trend_shading(self):
        a, L = self.ti.a, self.L
        dots = of(self.root, "sar")
        finite = [i for i in range(L.n) if a.psar[L.s0 + i] == a.psar[L.s0 + i]]
        self.assertEqual(len(dots), len(finite))
        for e in dots:
            i = int(e.get("data-i"))
            up = a.sar_trend[L.s0 + i] == 1
            self.assertEqual(e.get("fill"), C.SAR_UP if up else C.SAR_DOWN)
            self.assertTrue(near(float(e.get("cx")), L.X(i)))
            self.assertTrue(near(float(e.get("cy")), L.row(0, a.psar[L.s0 + i], self.lo, self.hi)))
        shades = of(self.root, "shade")
        want = [i for i in range(L.n) if a.trend[L.s0 + i] in ("Bullish", "Bearish")]
        self.assertEqual(sorted(int(e.get("data-i")) for e in shades), want)
        for e in shades:
            self.assertEqual(e.get("fill"), C.BULLISH if e.get("data-trend") == "Bullish" else C.BEARISH)
            self.assertEqual(e.get("fill-opacity"), "0.07")

    def test_levels_at_their_rows(self):
        L, f = self.L, self.ti.f
        want = {"Sell T1": (f["Sell_Target_1"], C.SELL, "--"), "Sell T2": (f["Sell_Target_2"], C.SELL, "--"),
                "Sell T3": (40.0, C.SELL, "--"), "Buy T1": (f["Buy_Target_1"], C.BUY, "--"),
                "Stop": (f["Stop"], C.STOP, ":"), "Plan entry": (self.ti.levels_extra[0][1], "#123456", "-.")}
        lines = of(self.root, "level")
        self.assertEqual(sorted(e.get("data-name") for e in lines), sorted(want))   # NaN targets are not drawn
        dash = {"--": [3.7, 1.6], ":": [1.0, 1.65], "-.": [6.4, 1.6, 1.0, 1.6]}
        for e in lines:
            price, colour, style = want[e.get("data-name")]
            (x0, y0), (x1, y1) = points(e.get("d"))
            self.assertTrue(near(x0, L.X(L.n - 1)) and near(x1, L.X(L.x_end)))
            self.assertTrue(near(y0, L.row(0, price, self.lo, self.hi)) and near(y1, y0))
            self.assertEqual(e.get("stroke"), colour)
            self.assertEqual(e.get("stroke-dasharray"), " ".join("%.2f" % pt(d * 1.2) for d in dash[style]))
        # the highest level sets the top of the price axis (the limits widen to show it)
        self.assertTrue(near(L.row(0, 40.0, self.lo, self.hi), L.H - L.panels[0][1] * L.H))
        labels = {e.get("data-name"): e.text for e in of(self.root, "level-label")}
        self.assertEqual(labels["Sell T3"], "Sell T3 40.00 ")
        self.assertEqual(labels["Stop"], "Stop %.2f " % f["Stop"])

    def test_projection_and_the_implied_move_cone(self):
        L, f = self.L, self.ti.f
        p = of(self.root, "projection")
        self.assertEqual(len(p), 1)
        (x0, y0), (x1, y1) = points(p[0].get("d"))
        self.assertTrue(near(x0, L.X(L.n - 1)) and near(y0, L.row(0, f["Close"], self.lo, self.hi)))
        self.assertTrue(near(x1, L.X(L.n - 1 + 6)))
        self.assertTrue(near(y1, L.row(0, f["Projected_Price_At_End"], self.lo, self.hi)))
        self.assertEqual(p[0].get("stroke"), C.PROJECTION)
        end = of(self.root, "projection-end")[0]
        self.assertTrue(near(float(end.get("cx")), x1) and near(float(end.get("cy")), y1))
        cone = points(of(self.root, "move")[0].get("d"))
        self.assertEqual(len(cone), 80)
        x_exp = L.n - 1 + 10                                    # the expiry: the 10th business day after the last bar
        self.assertTrue(near(cone[0][0], L.X(L.n - 1)) and near(cone[0][1], L.row(0, f["Close"], self.lo, self.hi)))
        self.assertTrue(near(cone[39][0], L.X(x_exp)))
        self.assertTrue(near(cone[39][1], L.row(0, f["Close"] + 1.5, self.lo, self.hi)))
        self.assertTrue(near(cone[40][1], L.row(0, f["Close"] - 1.5, self.lo, self.hi)))
        self.assertEqual(of(self.root, "move")[0].get("fill"), C.MOVE)

    def test_catalysts_and_earnings(self):
        L = self.L
        lines = of(self.root, "catalyst")
        self.assertEqual([e.get("data-number") for e in lines], ["2", "3", "5"])
        xs = {"2": L.n - 30, "3": L.n - 29, "5": L.n - 1}           # the day after the last bar: at the last bar
        for e in lines:
            (x0, y0), (x1, y1) = points(e.get("d"))
            self.assertTrue(near(x0, L.X(xs[e.get("data-number")])) and near(x1, x0))
            self.assertTrue(near(y0, L.H - L.panels[0][0] * L.H) and near(y1, L.H - L.panels[0][1] * L.H))
            self.assertEqual((e.get("stroke"), e.get("stroke-opacity")), (C.CATALYST, "0.50"))
        self.assertEqual(len(of(self.root, "catalyst-mark")), 3)
        labels = {e.get("data-number"): e for e in of(self.root, "catalyst-label")}
        y_low = L.H - L.panels[0][0] * L.H
        # number 3 is a bar after number 2: its label stacks one step (9 points) higher
        self.assertTrue(near(float(labels["2"].get("y")), y_low - pt(8) - descent(7)))
        self.assertTrue(near(float(labels["3"].get("y")), y_low - pt(8 + 9) - descent(7)))
        self.assertTrue(near(float(labels["5"].get("y")), y_low - pt(8) - descent(7)))
        earn = of(self.root, "earnings")
        self.assertEqual(sorted(e.get("data-panel") for e in earn), sorted(["price", "macd", "rsi", "adx", "score"]))
        for e in earn:
            (x0, _y0), (x1, _y1) = points(e.get("d"))
            self.assertTrue(near(x0, L.X(L.n - 1 + 5)) and near(x1, x0))
            self.assertEqual(e.get("stroke"), C.EARNINGS)
        self.assertEqual(of(self.root, "earnings-label")[0].text, " Earnings " + self.ti.next_earnings[:10])

    def test_macd_rsi_score_panels(self):
        L, a = self.L, self.ti.a
        hist = of(self.root, "hist")
        self.assertEqual(len(hist), sum(1 for v in a.macd_hist[L.s0:] if v == v))
        refs = {e.get("data-value"): e for e in of(self.root, "ref", panel="rsi")}
        self.assertEqual(sorted(refs), ["30.0", "50.0", "70.0"])
        for v in (30.0, 50.0, 70.0):
            self.assertTrue(near(points(refs[repr(v)].get("d"))[0][1], L.row(2, v, 0.0, 100.0)))
        self.assertEqual(refs["50.0"].get("stroke-dasharray"), "%.2f %.2f" % (pt(0.8), pt(1.65 * 0.8)))
        self.assertEqual(sorted(e.get("data-value") for e in of(self.root, "ref", panel="score")), ["-3.0", "3.0"])
        self.assertEqual(len(of(self.root, "ref", panel="adx", value="20.0")), 1)
        bars = of(self.root, "score")
        self.assertEqual(len(bars), L.n)
        colours = {"Bullish": C.BULLISH, "Bearish": C.BEARISH}
        for e in bars:
            i = int(e.get("data-i"))
            sc, rt = a.score[L.s0 + i], a.raw_trend[L.s0 + i]
            self.assertEqual(e.get("fill"), colours.get(rt, C.SIDEWAYS))
            self.assertTrue(near(float(e.get("x")), L.X(i - 0.5)))
            top = L.row(4, max(sc, 0), -7.5, 7.5)
            self.assertTrue(near(float(e.get("y")), top))
            self.assertTrue(near(float(e.get("height")), abs(L.row(4, sc, -7.5, 7.5) - L.row(4, 0, -7.5, 7.5)), 0.02))
        # the time axis: date labels on the score panel only, at integer positions of the extended index
        ticks = of(self.root, "xtick", panel="score")
        self.assertTrue(ticks)
        self.assertFalse([e for e in of(self.root, "xtick") if e.get("data-panel") != "score"])
        idx = self.ti.b.index[L.s0:]
        for e in ticks:
            pos = int(e.get("data-pos"))
            if pos < L.n:
                self.assertEqual(e.text, idx[pos][:10])

    def test_same_input_same_bytes(self):
        p2 = os.path.join(self.dir, "again.svg")
        self.assertTrue(C.plot_trend_chart(trend_inputs(), p2))
        with open(self.path, "rb") as a, open(p2, "rb") as b:
            self.assertEqual(a.read(), b.read())

    def test_plot_bars_keeps_the_last_bars(self):
        ti = trend_inputs(plot_bars=400)                      # more than the bars: every bar
        p = os.path.join(self.dir, "all.svg")
        self.assertTrue(C.plot_trend_chart(ti, p))
        self.assertEqual(len(of(svg(p), "score")), ti.b.size())

    def test_intraday_time_labels(self):
        b = AN.Bars()
        days = business_days("2026-12-14", 3)
        i = 0
        for day in days:
            for m in range(78):
                c = 10 + math.sin(i / 7.0) + 0.002 * i
                b.index.append("%s %02d:%02d:00" % (day, 9 + (30 + 5 * m) // 60, (30 + 5 * m) % 60))
                b.o.append(c)
                b.h.append(c + 0.05)
                b.l.append(c - 0.05)
                b.c.append(c)
                b.v.append(1000.0 + i)
                i += 1
        s = AN.Settings()
        s.interval = "5m"
        a = AN.calculate(b, s)
        f, _ = AN.forecast(b, a, s, AN.polyfit_slope(b.c[-20:]))
        ti = C.TrendInputs()
        ti.symbol, ti.generated, ti.interval, ti.intraday, ti.b, ti.a, ti.f = "QZTB", GENERATED, "5m", True, b, a, f
        p = os.path.join(self.dir, "intraday.svg")
        self.assertTrue(C.plot_trend_chart(ti, p))
        r = svg(p)
        title = of(r, "title", panel="price")[0].text
        self.assertTrue(title.startswith("QZTB (5m bars)  " + b.index[0] + "  to  " + b.index[-1]))
        ticks = of(r, "xtick", panel="score")
        by = {}
        for e in ticks:
            by.setdefault(e.get("data-pos"), []).append(e.text)
        for pos, lines in by.items():
            if int(pos) < len(b.index):
                t = b.index[int(pos)]
                self.assertEqual(lines, [t[:10], t[11:16]])

    def test_failures_return_false(self):
        ti = trend_inputs()
        ti.b = None
        p = os.path.join(self.dir, "none.svg")
        self.assertFalse(C.plot_trend_chart(ti, p))
        self.assertFalse(os.path.exists(p))
        blocker = os.path.join(self.dir, "a_file")
        with open(blocker, "w") as fh:
            fh.write("x")
        self.assertFalse(C.plot_trend_chart(trend_inputs(), os.path.join(blocker, "x.svg")))   # its folder is a file
        refused = os.path.join(os.sep, "qzt_refused_root", "x.svg")
        self.assertFalse(C.plot_trend_chart(trend_inputs(), refused))
        self.assertFalse(os.path.exists(refused))

    def test_helpers(self):
        self.assertEqual(C.wrap("ACTION: HOLD - " + "word " * 30, 40, "    "),
                         "ACTION: HOLD - word word word word word\n    word word word word word word word\n"
                         "    word word word word word word word\n    word word word word word word word\n"
                         "    word word word word")
        self.assertEqual(C.int_ticks(-1.0, 231.0, 12), [float(x) for x in range(-20, 260, 20)])
        self.assertEqual(C.int_ticks(-1.0, 12.0, 12), [float(x) for x in range(-2, 15, 2)])


# ---- the gamma charts -------------------------------------------------------------------------------------------
BS_COLS = ["Strike", "Call_GEX", "Put_GEX", "Call_openInterest", "Put_openInterest", "Call_volume", "Put_volume",
           "Net_GEX"]


def synth(rows):
    """test_tam_pages.cpp synth: (strike, call OI, put OI, call GEX, put GEX) per row, Net_GEX = call + put"""
    return (list(BS_COLS), [[float(k), float(cg), float(pg), int(co), int(po), 0.0, 0.0, float(cg) + float(pg)]
                            for k, co, po, cg, pg in rows])


def has_strike(p, k):
    return any(abs(s - k) < 1e-9 for s in p.strikes)


def bars_inside(p):
    return all(p.strikes[i] - p.widths[i] / 2 >= p.xmin and p.strikes[i] + p.widths[i] / 2 <= p.xmax
               for i in range(len(p.strikes)))


def no_overlap(p):
    return len(p.widths) == len(p.strikes) and all(
        p.strikes[i - 1] + p.widths[i - 1] / 2 < p.strikes[i] - p.widths[i] / 2 for i in range(1, len(p.strikes)))


def width_at(p, k):
    for i, s in enumerate(p.strikes):
        if abs(s - k) < 1e-9:
            return p.widths[i]
    return float("nan")


def chain_wording(bs):
    c = sum(r[1] for r in bs[1])
    q = sum(r[2] for r in bs[1])
    return C.gamma_concentration(c / (c - q) if c else 0.0)


NAN = float("nan")
VENDOR = ("float", "days to cover", "open interest", "openinterest", "dtc", "short %", "short interest")


def vendor_text(t):
    t = t.lower()
    return any(w in t for w in VENDOR)


UNEVEN = [(k, 100, 80, 2e6, -1e6) for k in (80.0, 82.5, 85.0, 87.5, 90.0, 92.5, 95.0, 97.5, 99.0, 100.0, 101.0, 102.5,
                                             105.0, 107.5, 110.0, 112.5, 115.0, 117.5, 120.0, 125.0)]


class GammaPlot(unittest.TestCase):
    """test_tam_pages.cpp tam_gamma_thin_chain_cases and tam_gamma_uneven_spacing_and_header (the drawn data)"""

    def test_thin_chain_cases(self):
        p = C.gamma_plot(synth([(10, 5, 0, 300, 0)]), 10, NAN, NAN)       # one strike at the price
        self.assertTrue(p.thin and len(p.strikes) == 1 and abs(p.width - 1.0) < 1e-12)
        self.assertTrue(bars_inside(p) and p.xmin < 9.5 and p.xmax > 10.5)
        self.assertTrue(p.unit == "$" and abs(p.net[0] - 300) < 1e-12 and p.concentration == "call heavy")
        p = C.gamma_plot(synth([(20, 0, 4, 0, -2500), (12, 0, 0, 0, 0)]), 10, NAN, NAN)   # one strike far away
        self.assertTrue(p.thin and len(p.strikes) == 1 and has_strike(p, 20) and bars_inside(p) and p.xmin < 10)
        self.assertTrue(abs(p.width - C.kThinWidthCap * 10) < 1e-12)
        self.assertTrue(p.unit == "$K" and abs(p.net[0] + 2.5) < 1e-12 and p.concentration == "put heavy")
        p = C.gamma_plot(synth([(5, 2, 0, 40, 0), (20, 0, 0, 0, 0), (25, 0, 0, 0, 0), (50, 0, 3, 0, -10)]), 20, 50, 5)
        self.assertTrue(p.thin and len(p.strikes) == 2 and has_strike(p, 5) and has_strike(p, 50))
        self.assertFalse(has_strike(p, 20))
        self.assertTrue(abs(p.width - C.kThinWidthCap * 45) < 1e-12 and bars_inside(p))
        self.assertEqual(p.concentration, "call heavy")
        p = C.gamma_plot(synth([(9, 1, 0, 50, 0), (10, 2, 0, 80, 0), (11, 1, 0, 30, 0)]), 10, 11, NAN)   # calls only
        self.assertTrue(p.thin and len(p.strikes) == 3 and all(v > 0 for v in p.net))
        self.assertTrue(abs(p.width - C.kThinWidthCap * 2) < 1e-12 and p.ymin < 0 and p.ymax > 80)
        self.assertTrue(p.concentration == "call heavy" and abs(p.call_share - 1) < 1e-12)
        p = C.gamma_plot(synth([(9, 0, 1, 0, -50), (11, 0, 2, 0, -70)]), 10, NAN, 9)     # puts only
        self.assertTrue(p.thin and all(v < 0 for v in p.net) and p.concentration == "put heavy")
        self.assertTrue(abs(p.call_share) < 1e-12 and p.ymax > 0 and p.ymin < -70)
        p = C.gamma_plot(synth([(1, 1, 0, 0.004, 0), (1.5, 0, 1, 0, -0.0001)]), 1.2, NAN, NAN)   # a tiny $ gamma
        self.assertTrue(p.unit == "$" and p.scale == 1)
        self.assertTrue(abs(p.net[0] - 0.004) < 1e-15 and abs(p.net[1] + 0.0001) < 1e-15)
        self.assertTrue(p.ymax > 0.004 and p.ymin < -0.0001 and p.concentration == "call heavy")
        self.assertEqual(C.gamma_panel_label(p.unit), "Net gamma exposure, calls - puts\n($ per 1% move)")
        rows = [(float(k), 100, 100, 3e6, -1e6) for k in range(60, 141, 2)] + [(300, 50, 0, 1e5, 0)]   # a normal chain
        p = C.gamma_plot(synth(rows), 100, 110, 90)
        self.assertFalse(p.thin)
        self.assertTrue(not has_strike(p, 300) and has_strike(p, 70) and has_strike(p, 130) and not has_strike(p, 68))
        self.assertEqual(len(p.strikes), 31)
        self.assertTrue(abs(p.width - 1.6) < 1e-12 and p.unit == "$M" and abs(p.net[0] - 2) < 1e-12)
        self.assertTrue(abs(p.xmin - (69.2 - 0.05 * 61.6)) < 1e-9 and abs(p.xmax - (130.8 + 0.05 * 61.6)) < 1e-9)
        self.assertEqual(p.concentration, "call heavy")
        p = C.gamma_plot(synth([(9, 0, 0, 0, 0), (10, 0, 0, 0, 0)]), 10, NAN, NAN)     # no open interest anywhere
        self.assertTrue(len(p.strikes) == 2 and p.concentration == "n/a" and p.unit == "$M")
        p = C.gamma_plot(synth([(9, 0, 1, 0, -50)]), 10, NAN, 9)
        gamma = {"Call_Wall": NAN, "Put_Wall": 9.0, "Gamma_Squeeze_Risk": "Low", "Gamma_Squeeze_Score": 1,
                 "Gamma_Concentration": "Put heavy"}
        t = C.gamma_public_text("QZTC", 10, gamma, {"Short_Squeeze_Risk": "Low", "Short_Squeeze_Score": 1}, GENERATED,
                                TODAY, p)
        self.assertIn("gamma put heavy\n", t.title)
        self.assertIn("($ per 1% move)", t.panel_label)
        self.assertIn("($M per 1% move)", C.gamma_public_text("QZTC", 10, gamma, {}, GENERATED, TODAY).panel_label)
        nosum = dict(gamma)
        del nosum["Gamma_Concentration"]
        self.assertEqual(C.gamma_header_wording(p, nosum), "put heavy")

    def test_uneven_spacing_and_header(self):
        p = C.gamma_plot(synth(UNEVEN), 100, 110, 90)
        self.assertFalse(p.thin)
        self.assertEqual(len(p.strikes), len(UNEVEN))
        self.assertTrue(no_overlap(p))
        for k in (99, 100, 101):
            self.assertTrue(abs(width_at(p, k) - 0.8) < 1e-12)
        self.assertTrue(abs(width_at(p, 97.5) - 0.8 * 1.5) < 1e-12)
        for k in (85, 115, 125):
            self.assertTrue(abs(width_at(p, k) - 2.0) < 1e-12)
        self.assertTrue(abs(p.width - 2.0) < 1e-12 and bars_inside(p))
        self.assertEqual(C.gamma_header_wording(p, {"Gamma_Concentration": chain_wording(synth(UNEVEN))}), "call heavy")
        p = C.gamma_plot(synth([(1, 0, 3, 0, -20), (1.5, 2, 0, 15, 0), (10, 5, 0, 60, 0)]), 2, 10, 1)
        self.assertTrue(p.thin and no_overlap(p) and bars_inside(p))
        self.assertTrue(abs(width_at(p, 1) - 0.4) < 1e-12 and abs(width_at(p, 1.5) - 0.4) < 1e-12)
        self.assertTrue(0.4 < width_at(p, 10) <= C.kThinWidthCap * 9 + 1e-12)
        # the window's strikes put heavy, the whole chain call heavy: the summary's wording and a note
        rows = [(float(k), 10, 200, 1e5, -2e6) for k in range(80, 121, 5)] + [(200, 5000, 0, 6e7, 0),
                                                                            (250, 3000, 0, 4e7, 0)]
        bs = synth(rows)
        p = C.gamma_plot(bs, 100, 200, 90)
        self.assertTrue(not p.thin and not has_strike(p, 200) and not has_strike(p, 250))
        self.assertEqual((p.concentration, chain_wording(bs), p.chain_concentration),
                         ("put heavy", "Call heavy", "call heavy"))
        self.assertGreater(p.hidden_share, 0.5)
        gamma = {"Call_Wall": 200.0, "Put_Wall": 90.0, "Gamma_Squeeze_Risk": "Moderate", "Gamma_Squeeze_Score": 3,
                 "Gamma_Concentration": chain_wording(bs)}
        self.assertEqual(C.gamma_header_wording(p, gamma), "call heavy (chart shows strikes within 30% of price)")
        t = C.gamma_public_text("QZTC", 100, gamma, {"Short_Squeeze_Risk": "Low", "Short_Squeeze_Score": 1}, GENERATED,
                                TODAY, p)
        self.assertIn("Gamma squeeze Moderate (3/5), gamma call heavy (chart shows strikes within 30% of price)\n",
                      t.title)
        self.assertNotIn("put heavy", t.title)
        for x in [t.title, t.panel_label, t.x_label, t.footer] + t.legend:
            self.assertFalse(vendor_text(x), x)
        rows.pop()
        rows[-1] = (200, 1, 0, 1e4, 0)
        q = C.gamma_plot(synth(rows), 100, 200, 90)
        self.assertTrue(0 < q.hidden_share < C.kHiddenGammaNote)
        self.assertEqual(C.gamma_header_wording(q, {"Gamma_Concentration": "Put heavy"}), "put heavy")
        bs = synth([(9, 0, 0, 0, 0), (10, 2, 0, 0, 0), (11, 0, 0, 0, 0)])             # no gamma at all
        p = C.gamma_plot(bs, 10, 10, NAN)
        self.assertTrue(p.chain_no_gamma and p.concentration == "n/a" and p.chain_concentration == "put heavy")
        self.assertEqual(chain_wording(bs), "Put heavy")
        gamma = {"Call_Wall": 10.0, "Put_Wall": NAN, "Gamma_Squeeze_Risk": "Low", "Gamma_Squeeze_Score": 0,
                 "Gamma_Concentration": "Put heavy"}
        self.assertEqual(C.gamma_header_wording(p, gamma), "put heavy (no gamma in the chain)")
        t = C.gamma_public_text("QZTC", 10, gamma, {"Short_Squeeze_Risk": "Low", "Short_Squeeze_Score": 1}, GENERATED,
                                TODAY, p)
        self.assertIn("gamma put heavy (no gamma in the chain)\n", t.title)
        self.assertTrue(no_overlap(p))

    def test_frame_rows_are_read_too(self):
        cols, rows = synth(UNEVEN)
        fr = Frame(cols, None, [dict(zip(cols, r)) for r in rows])
        a, b = C.gamma_plot(fr, 100, 110, 90), C.gamma_plot((cols, rows), 100, 110, 90)
        self.assertEqual((a.strikes, a.widths, a.net), (b.strikes, b.widths, b.net))


GAMMA = {"Call_Wall": 110.0, "Put_Wall": 90.0, "Gamma_Squeeze_Risk": "Low", "Gamma_Squeeze_Score": 1,
         "Gamma_Concentration": "Call heavy"}
SHORT = {"Short_Squeeze_Risk": "Low", "Short_Squeeze_Score": 1, "Short_Percent_Of_Float": 0.234, "Days_To_Cover": 2.5,
         "Short_Interest_Pattern": "Rising"}


class GammaGeometry:
    """the engine's gamma chart layout (14 x h inches)"""

    def __init__(self, h_in, two, p):
        self.W, self.H = 14 * DPI, h_in * DPI
        self.left, self.right = 113 / self.W, 1 - pt(8) / self.W
        top, bottom = 1 - pt(10 * 1.2 * 3 + 6 + 8) / self.H, 0.02 + pt(10 + 7 + 10 + 12) / self.H
        if two:
            gap = pt(10) / self.H
            h = (top - bottom - gap) / 2
            self.panels = {"oi": (top - h, top), "gex": (bottom, bottom + h)}
        else:
            self.panels = {"gex": (bottom, top)}
        self.xmin, self.xmax = p.xmin, p.xmax

    def X(self, x):
        return (self.left + (self.right - self.left) * (x - self.xmin) / (self.xmax - self.xmin)) * self.W

    def row(self, panel, y, ymin, ymax):
        b, t = self.panels[panel]
        return self.H - (b + (t - b) * (y - ymin) / (ymax - ymin)) * self.H


class GammaCharts(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = scratch("tam_charts_gamma")
        cls.full = os.path.join(cls.dir, "QZTC_gamma.svg")
        cls.public = os.path.join(cls.dir, "QZTC_gamma_public.svg")
        assert C.plot_gamma_chart("QZTC", synth(UNEVEN), 100.0, GAMMA, SHORT, GENERATED, TODAY, cls.full)
        assert C.plot_gamma_public_chart("QZTC", synth(UNEVEN), 100.0, GAMMA, SHORT, GENERATED, TODAY, cls.public)

    def check_bars(self, root, G, panel, kind, values, ymin, ymax, widths, strikes):
        bars = sorted(of(root, "bar", panel=panel, kind=kind), key=lambda e: float(e.get("x")))
        self.assertEqual(len(bars), len(strikes))
        for e, k, w, v in zip(bars, strikes, widths, values):
            self.assertEqual(float(e.get("data-strike")), k)
            self.assertTrue(near(float(e.get("x")), G.X(k - w / 2)))
            self.assertTrue(near(float(e.get("width")), G.X(k + w / 2) - G.X(k - w / 2), 0.02))
            self.assertTrue(near(float(e.get("y")), G.row(panel, max(v, 0.0), ymin, ymax)))
            self.assertEqual(e.get("fill"), C.CALLS if (v >= 0 if kind != "put" else False) else C.PUTS)
        # A239: no two bars overlap (each bar's right edge left of the next bar's left edge)
        for a, b in zip(bars, bars[1:]):
            self.assertLess(float(a.get("x")) + float(a.get("width")), float(b.get("x")))

    def test_full_chart(self):
        r = svg(self.full)
        self.assertEqual((r.get("width"), r.get("height")), ("1540", "990"))
        p = C.gamma_plot(synth(UNEVEN), 100, 110, 90)
        self.assertTrue(near(p.xmin, 79 - 0.05 * 47, 1e-9) and near(p.xmax, 126 + 0.05 * 47, 1e-9))
        G = GammaGeometry(9, True, p)
        strikes = [row[0] for row in UNEVEN]
        widths = [2.0 if k not in (97.5, 99.0, 100.0, 101.0, 102.5) else 1.2 if k in (97.5, 102.5) else 0.8
                  for k in strikes]
        # open interest: calls 100 up, puts 80 down (5% margins around -80 .. 100)
        self.check_bars(r, G, "oi", "call", [100.0] * 20, -89.0, 109.0, widths, strikes)
        self.check_bars(r, G, "oi", "put", [-80.0] * 20, -89.0, 109.0, widths, strikes)
        # net GEX: 1e6 each, in $M; the axis 0 .. 1 with 5% margins
        self.check_bars(r, G, "gex", "net", [1.0] * 20, -0.05, 1.05, widths, strikes)
        for panel in ("oi", "gex"):
            for cls, x, colour in (("price", 100.0, C.INK), ("call-wall", 110.0, C.CALL_WALL),
                                   ("put-wall", 90.0, C.PUT_WALL)):
                e = of(r, cls, panel=panel)
                self.assertEqual(len(e), 1)
                self.assertTrue(near(points(e[0].get("d"))[0][0], G.X(x)))
                self.assertEqual(e[0].get("stroke"), colour)
        title = [e.text for e in of(r, "title", panel="oi")]
        self.assertEqual(title, ["QZTC options positioning  |  Price as of " + TODAY + "  |  Generated: " + GENERATED,
                                 "Gamma squeeze Low (1/5), gamma call heavy",
                                 "short 23.4% of float, 2.5 days to cover, pattern: Rising, short squeeze Low (1/6)"])
        self.assertEqual([e.text for e in of(r, "legend")], ["Price 100.00", "Call wall 110.00", "Put wall 90.00",
                                                             "Call open interest", "Put open interest"])
        self.assertEqual([e.text for e in of(r, "ylabel", panel="gex")], ["Net gamma exposure, calls - puts",
                                                                         "($M per 1% move)"])
        self.assertEqual(len(of(r, "legend-frame", panel="oi")), 1)
        self.assertEqual([e.text for e in of(r, "xtick", panel="gex")], ["80", "90", "100", "110", "120"])

    def test_public_chart_is_derived_only(self):
        r = svg(self.public)
        self.assertEqual((r.get("width"), r.get("height")), ("1540", "770"))
        p = C.gamma_plot(synth(UNEVEN), 100, 110, 90)
        G = GammaGeometry(7, False, p)
        strikes = [row[0] for row in UNEVEN]
        self.check_bars(r, G, "gex", "net", [1.0] * 20, -0.05, 1.05, p.widths, strikes)
        self.assertFalse([e for e in r.iter() if e.get("data-panel") == "oi"])    # no open interest panel or bars
        self.assertFalse([e for e in r.iter() if e.get("data-kind") in ("call", "put")])
        tx = C.gamma_public_text("QZTC", 100.0, GAMMA, SHORT, GENERATED, TODAY, p)
        drawn = texts(r)
        for t in drawn:
            self.assertFalse(vendor_text(t), t)
        self.assertEqual([e.text for e in of(r, "title", panel="gex")], tx.title.split("\n"))
        self.assertEqual([e.text for e in of(r, "legend")], tx.legend)
        self.assertEqual(tx.title.split("\n")[2], "short squeeze Low (1/6)")
        # no vendor raw number anywhere in the file: not the short % of float, not the days to cover
        body, full = read(self.public), read(self.full)
        for raw in ("23.4%", "2.5 days", "Rising"):
            self.assertNotIn(raw, body)
            self.assertIn(raw, full)
        for t in (C.gamma_public_text("QZTC", 100.0, GAMMA, {}, GENERATED, TODAY).title,):
            self.assertTrue(t.endswith("\nshort squeeze unavailable"))

    def test_thin_chain_draws_far_strikes_and_tiny_bars(self):
        path = os.path.join(self.dir, "thin.svg")
        bs = synth([(5, 2, 0, 40, 0), (20, 0, 0, 0, 0), (25, 0, 0, 0, 0), (50, 0, 3, 0, -10)])
        g = dict(GAMMA, Call_Wall=50.0, Put_Wall=5.0)
        self.assertTrue(C.plot_gamma_public_chart("QZTD", bs, 20.0, g, SHORT, GENERATED, TODAY, path))
        r = svg(path)
        bars = of(r, "bar", panel="gex")
        self.assertEqual(sorted(float(e.get("data-strike")) for e in bars), [5.0, 50.0])
        p = C.gamma_plot(bs, 20.0, 50.0, 5.0)
        G = GammaGeometry(7, False, p)
        self.check_bars(r, G, "gex", "net", [40.0, -10.0], -12.5, 42.5, [9.0, 9.0], [5.0, 50.0])
        self.assertEqual([e.text for e in of(r, "ylabel", panel="gex")][1], "($ per 1% move)")
        # a tiny bar next to a large one is still drawn at least 2 pixels tall (thin chains only)
        path = os.path.join(self.dir, "tiny.svg")
        bs = synth([(9, 1, 0, 1000, 0), (11, 0, 1, 0, -1)])
        self.assertTrue(C.plot_gamma_chart("QZTD", bs, 10.0, {}, {}, GENERATED, TODAY, path))
        r = svg(path)
        tiny = of(r, "bar", panel="gex", kind="net", strike="11.0")[0]
        self.assertTrue(near(float(tiny.get("height")), 2.0, 0.02))
        self.assertEqual(tiny.get("fill"), C.PUTS)
        # no short interest data: the engine's text of missing values (None, nan%)
        self.assertEqual(of(r, "title", panel="oi")[2].text,
                         "short nan% of float, None days to cover, pattern: None, short squeeze None (None/6)")

    def test_same_input_same_bytes(self):
        for fn, ref in ((C.plot_gamma_chart, self.full), (C.plot_gamma_public_chart, self.public)):
            p = os.path.join(self.dir, "again.svg")
            self.assertTrue(fn("QZTC", synth(UNEVEN), 100.0, GAMMA, SHORT, GENERATED, TODAY, p))
            with open(ref, "rb") as a, open(p, "rb") as b:
                self.assertEqual(a.read(), b.read())

    def test_failures_return_false(self):
        p = os.path.join(self.dir, "none.svg")
        for fn in (C.plot_gamma_chart, C.plot_gamma_public_chart):
            self.assertFalse(fn("QZTC", (list(BS_COLS), []), 100.0, GAMMA, SHORT, GENERATED, TODAY, p))
            self.assertFalse(fn("QZTC", None, 100.0, GAMMA, SHORT, GENERATED, TODAY, p))
            self.assertFalse(fn("QZTC", (["Strike", "Call_GEX"], [[100.0, 1.0]]), 100.0, GAMMA, SHORT, GENERATED,
                                TODAY, p))
            refused = os.path.join(os.sep, "qzt_refused_root", "g.svg")
            self.assertFalse(fn("QZTC", synth(UNEVEN), 100.0, GAMMA, SHORT, GENERATED, TODAY, refused))
            self.assertFalse(os.path.exists(refused))
        self.assertFalse(os.path.exists(p))


if __name__ == "__main__":
    unittest.main()
