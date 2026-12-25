# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The SIP charts as SVG (python/osa/charts/sip_charts.py, sip_timelines.py; docs/sip_charts.md). The engine draws PNG files
with cairo, so there is no byte parity: each SVG is parsed with xml.etree and its geometry is checked against values
computed here, from the same inputs, with the engine's layout constants and formulas (figure size x dpi, the 0.1 inch
crop pad, the axes fractions, the y limits, X / Y), not with the drawing code:

  * a synthetic pick (the engine's own chart test pick): the card, the full chart and the plan chart; size, plot
    frames, each level line's row and colour, each candle's x / top, tick labels, the right axis tags;
  * the synthetic run inputs (tests/fixtures/sip_synth, pre then post) drawn with charts on: the files and names, the
    Chart column, the dated copies, the plan charts, the pages linking the .svg files, the card geometry of every
    drawn pick from the bars and row the run gave it, the summary and session timelines and the click map;
  * `sip run --charts` (etc/charts.json read), `sip gather --charts` needing --run, `sip pages` drawing the summary
    timelines from the synthetic published lists (tests/fixtures/sip_pages_synth), and the overnight list
    (tests/fixtures/lists_synth) with `lists night build --charts`;
  * the chart retention rule on .svg files."""
import contextlib
import copy
import csv
import io
import json
import math
import os
import re
import shutil
import unittest
import xml.etree.ElementTree as ET
from unittest import mock

from osa.calendar import market as cal
from osa.charts import retention
from osa.charts import sip_charts as SC
from osa.charts import sip_timelines as ST
from osa.charts.font_metrics import STYLES
from osa.data.lists import night as N
from osa.data.sip import cli
from osa.data.sip.base import IBar
from osa.data.sip.run import RunOptions, run_plan

from .scen import REPO, scratch
from .test_lists import IN as LISTS_IN
from .test_lists import Engine
from .test_sip_plan import gainers_wall, inputs

REP = "screeners/sip/reports/"
PAGES = os.path.join(REPO, "tests", "fixtures", "sip_pages_synth")


# ---- reading an SVG ---------------------------------------------------------------------------------------------
def svg(path):
    return ET.parse(path).getroot()


def of(root, cls, **data):
    return [e for e in root.iter() if e.get("class") == cls and
            all(e.get("data-" + k) == str(v) for k, v in data.items())]


def points(d):
    """the points of a path's d ("M x y L x y ...")"""
    nums = [float(t) for t in re.sub(r"[MLZ]", " ", d).split()]
    return list(zip(nums[0::2], nums[1::2]))


def crop(root):
    return float(root.get("data-crop-x0")), float(root.get("data-crop-y1"))


def baseline_offset(size_pt, dpi, bold=False):
    """a centred one-line text: its baseline below the centre (font table: "lp" ink top / bottom)"""
    upem, top, bottom, _m, _w = STYLES["bold" if bold else "regular"]
    px = size_pt * dpi / 72
    return (top - bottom) * px / upem / 2 + bottom * px / upem


def read(p):
    with open(p, encoding="utf-8") as fh:
        return fh.read()


def csv_rows(p):
    with open(p, encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh))


def clock_minute(text, x0):
    h, m = text.split(":")
    v = int(h) * 60 + int(m)
    return v + 1440 if v < x0 - 60 else v


# ---- the synthetic pick (the engine's chart test pick) ----------------------------------------------------------
DAY = 20261214


def synthetic_bars():
    out, prev = [], 10.0
    for i in range(78):                       # 09:30 .. 15:55, 5 minute bars
        b = IBar()
        b.minute, b.day = 570 + 5 * i, DAY
        b.ts = cal.from_et(cal.Date(2026, 12, 14), b.minute)
        b.c = 10 + 0.8 * math.sin(i / 5.0)
        b.o, b.v = prev, 1000.0 + 10 * i
        b.h, b.l = max(b.o, b.c) + 0.2, min(b.o, b.c) - 0.2
        prev = b.c
        out.append(b)
    return out


ROW = {"Ticker": "TEST", "Buy_Start": 10.0, "Add_Price": 9.8, "Stop_Exit": 9.5, "Sell_Target_1": 10.5,
       "Sell_Target_2": 10.6, "Sell_Target_3": 10.7, "Sell_Target_4": 10.8, "Entry_State": "Waiting",
       "Intraday_Trend": "Bullish"}
LEVEL = {"T4": ("Sell_Target_4", "#e8590c"), "T3": ("Sell_Target_3", "#e8590c"), "T2": ("Sell_Target_2", "#e8590c"),
         "T1": ("Sell_Target_1", "#e8590c"), "BUY": ("Buy_Start", "#0ca30c"), "STOP": ("Stop_Exit", "#d0191b")}


class Frame:
    """the engine's trade chart geometry: figure inches x (2 x dpi), axes fractions, the crop pad (0.1 inch)"""

    def __init__(self, full, dpi=110.0):
        self.dpi = 2 * dpi
        self.W, self.H = (16.0 if full else 5.4) * self.dpi, (9.0 if full else 4.2) * self.dpi
        self.pad = 0.1 * self.dpi
        self.L, self.R = (0.055, 0.915) if full else (0.10, 0.80)
        self.bot, self.top = (0.40, 0.845) if full else (0.105, 0.81)

    def x(self, frac_x):           # an axes fraction -> SVG x
        return self.pad + frac_x * self.W

    def y(self, frac_y):           # a figure fraction -> SVG y (from the top)
        return self.pad + self.H - frac_y * self.H

    def setx(self, x0, xend):
        self.x0, self.xend = x0, xend

    def sety(self, ymin, ymax):
        self.ymin, self.ymax = ymin, ymax

    def X(self, m):
        return self.x(self.L + (self.R - self.L) * (m - self.x0) / (self.xend - self.x0))

    def Y(self, v):
        return self.y(self.bot + (self.top - self.bot) * (v - self.ymin) / (self.ymax - self.ymin))


def expected_xrange(bars):
    x0, xlast = bars[0].minute - 5, bars[-1].minute + 5
    return float(x0), xlast + max(30.0, 0.25 * (xlast - x0))


class SyntheticPick(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = scratch("sip_svg_synthetic")
        cls.bars = synthetic_bars()
        cls.info, cls.finfo, cls.pinfo = SC.ChartInfo(), SC.ChartInfo(), SC.ChartInfo()
        cls.ok = SC.trade_chart(dict(ROW), cls.bars, DAY, "", cls.tmp + "/TEST_intraday.svg",
                                cls.tmp + "/TEST_intraday_full.svg", 110, -1, cls.info, cls.finfo)
        cls.pok = SC.plan_chart(dict(ROW), cls.tmp + "/TEST_plan_regular_public.svg", "regular", -1, 110, cls.pinfo)

    def frame(self, full):
        g = Frame(full)
        g.setx(*expected_xrange(self.bars))
        lo, hi = min(b.l for b in self.bars), max(b.h for b in self.bars)   # the averages and VWAP lie inside
        span = hi - lo
        g.sety(lo - (0.24 if full else 0.05) * span, hi + 0.08 * span)        # no window labels
        return g

    def test_card_size_frame_levels_and_candles(self):
        self.assertTrue(self.ok)
        root, g = svg(self.tmp + "/TEST_intraday.svg"), self.frame(False)
        # 5.4 x 4.2 in at 2 x 110 dpi plus the 0.1 in crop pad on each side (the engine's PNG: 1232 x 968)
        self.assertEqual((root.get("width"), root.get("height")), ("1232", "968"))
        self.assertEqual(crop(root), (-22.0, 946.0))
        self.assertEqual((self.info.width, self.info.height), (1232, 968))
        fr = of(root, "frame", panel="price")
        self.assertEqual(len(fr), 1)
        want = [(g.x(g.L), g.y(g.bot)), (g.x(g.R), g.y(g.bot)), (g.x(g.R), g.y(g.top)), (g.x(g.L), g.y(g.top)),
                (g.x(g.L), g.y(g.bot))]
        for got, w in zip(points(fr[0].get("d")), want):
            self.assertAlmostEqual(got[0], w[0], delta=0.006)
            self.assertAlmostEqual(got[1], w[1], delta=0.006)
        self.assertEqual(fr[0].get("stroke"), "#bdbcb6")
        # the levels: no ADD (one entry per plan), no T2 / T3 on the card, each on its row in its colour
        names = sorted(e.get("data-name") for e in of(root, "level"))
        self.assertEqual(names, ["BUY", "STOP", "T1", "T4"])
        for e in of(root, "level"):
            key, col = LEVEL[e.get("data-name")]
            p = points(e.get("d"))
            self.assertAlmostEqual(p[0][1], g.Y(ROW[key]), delta=0.006, msg=e.get("data-name"))
            self.assertAlmostEqual(p[1][1], g.Y(ROW[key]), delta=0.006)
            self.assertAlmostEqual(p[0][0], g.x(g.L), delta=0.006)
            self.assertAlmostEqual(p[1][0], g.x(g.R), delta=0.006)
            self.assertEqual((e.get("stroke"), e.get("stroke-opacity")), (col, "0.90"))
            dashed = e.get("data-name") == "STOP"
            self.assertEqual(e.get("stroke-dasharray"),
                             "%.2f %.2f" % (5 * 220 / 72, 3 * 220 / 72) if dashed else None)
            self.assertEqual(e.get("stroke-width"), "%.2f" % ((1.6 if dashed else 1.4) * 220 / 72))
        for name, _v, row, col in self.info.levels:
            self.assertAlmostEqual(row, g.Y(ROW[LEVEL[name][0]]), delta=1e-6)
            self.assertEqual(col, LEVEL[name][1])
        self.assertNotIn("9.80", "".join(t.text or "" for t in root.iter()))      # no add price anywhere
        # the candles: one per closed bar, centred on minute + 2.5, body from the open / close
        cs = of(root, "candle")
        self.assertEqual(len(cs), 78)
        bw = max(2.0, (g.X(5) - g.X(0)) * 0.72)
        for e, b in zip(cs, self.bars):
            self.assertEqual(int(e.get("data-minute")), b.minute)
            x, w = float(e.get("x")), float(e.get("width"))
            self.assertAlmostEqual(x + w / 2, g.X(b.minute + 2.5), delta=0.01)
            self.assertAlmostEqual(w, bw, delta=0.006)
            # the body's top; a body under one pixel is drawn one pixel tall
            self.assertAlmostEqual(float(e.get("y")), min(g.Y(max(b.o, b.c)), g.Y(min(b.o, b.c)) - 1), delta=0.006)
            self.assertEqual(e.get("fill"), "#dc2626" if b.c < b.o else "#16a34a")
        # the header, the tags, the axes labels
        self.assertEqual([t.text for t in of(root, "title")], ["TEST"])
        tags = [t.text for t in of(root, "tag")]
        for want_tag in ("T4 10.80", "T1 10.50", "BUY 10.00", "STOP 9.50", SC.tc_price(self.bars[-1].c)):
            self.assertIn(want_tag, tags)
        off = baseline_offset(6.8, 220)
        yt = of(root, "ytick")
        self.assertGreaterEqual(len(yt), 3)
        for t in yt:
            self.assertEqual(t.get("text-anchor"), "end")
            self.assertAlmostEqual(float(t.get("y")), g.Y(float(t.text)) + off, delta=0.01, msg=t.text)
        xt = of(root, "xtick")
        self.assertGreaterEqual(len(xt), 3)
        for t in xt:
            self.assertAlmostEqual(float(t.get("x")), g.X(clock_minute(t.text, g.x0)), delta=0.006, msg=t.text)
        self.assertIn("09:30", [t.text for t in xt])
        self.assertIn(SC.CHART_DISCLAIMER, [t.text for t in root.iter() if t.tag.endswith("text")])

    def test_full_chart_panels_levels_and_volume(self):
        root, g = svg(self.tmp + "/TEST_intraday_full.svg"), self.frame(True)
        self.assertEqual((root.get("width"), root.get("height")), ("3564", "2024"))    # 16 x 9 in
        self.assertEqual((self.finfo.width, self.finfo.height), (3564, 2024))
        panels = {"price": (0.40, 0.845), "macd": (0.27, 0.38), "stochrsi": (0.155, 0.255), "adx": (0.06, 0.14)}
        for name, (b, t) in panels.items():
            fr = of(root, "frame", panel=name)
            self.assertEqual(len(fr), 1, name)
            p = points(fr[0].get("d"))
            self.assertAlmostEqual(p[0][0], g.x(0.055), delta=0.006)
            self.assertAlmostEqual(p[1][0], g.x(0.915), delta=0.006)
            self.assertAlmostEqual(p[0][1], g.y(b), delta=0.006, msg=name)
            self.assertAlmostEqual(p[2][1], g.y(t), delta=0.006, msg=name)
        self.assertEqual(sorted(e.get("data-name") for e in of(root, "level")), ["BUY", "STOP", "T1", "T2", "T3", "T4"])
        for e in of(root, "level"):
            self.assertAlmostEqual(points(e.get("d"))[0][1], g.Y(ROW[LEVEL[e.get("data-name")][0]]), delta=0.006)
        # volume: the bottom 17 % of the price panel, the largest bar at full height
        vol_top = g.ymin + 0.17 * (g.ymax - g.ymin)
        vmax = max(b.v for b in self.bars)
        vs = of(root, "volume")
        self.assertEqual(len(vs), 78)
        for e, b in zip(vs, self.bars):
            self.assertAlmostEqual(float(e.get("y")) + float(e.get("height")), g.Y(g.ymin), delta=0.01)
            self.assertAlmostEqual(float(e.get("y")), g.Y(g.ymin + (vol_top - g.ymin) * b.v / vmax), delta=0.01)
        cs = of(root, "candle")
        self.assertEqual([int(e.get("data-minute")) for e in cs], [b.minute for b in self.bars])

    def test_plan_chart_levels_in_percent_from_the_start(self):
        self.assertTrue(self.pok)
        root = svg(self.tmp + "/TEST_plan_regular_public.svg")
        cx0, cy1 = crop(root)
        self.assertEqual((int(root.get("width")), int(root.get("height"))), (self.pinfo.width, self.pinfo.height))
        W, H = 9 * 110.0, 5.2 * 110.0
        pct = {k: 100 * (ROW[k] / ROW["Buy_Start"] - 1) for k in ("Stop_Exit", "Sell_Target_1", "Sell_Target_2",
                                                                    "Sell_Target_3", "Sell_Target_4", "Add_Price")}
        # the path's knots (start, the dip at add / 2 with the add level as its low, T1-T2 top, the end) stay inside
        # the level range here, so the y range is the levels' +- 1.5 points
        knots = [0.0, pct["Add_Price"] / 2, pct["Add_Price"], (pct["Sell_Target_1"] + pct["Sell_Target_2"]) / 2,
                 pct["Sell_Target_4"]]
        ys = [0.0] + [pct[k] for k in pct if k != "Add_Price"]
        self.assertTrue(min(ys) <= min(knots) and max(knots) <= max(ys))
        ymin, ymax = min(ys) - 1.5, max(ys) + 1.5

        def X(m):
            return (0.125 + (0.86 - 0.125) * (m - 570) / 390) * W - cx0

        def Y(v):
            return cy1 - (0.11 + (0.88 - 0.11) * (v - ymin) / (ymax - ymin)) * H
        want = {"Start": (0.0, "#0ca30c", None), "Stop": (pct["Stop_Exit"], "#000000", None),
                "Sell T1": (pct["Sell_Target_1"], "#eb6834", "--"), "Sell T2": (pct["Sell_Target_2"], "#eb6834", "--"),
                "Sell T3": (pct["Sell_Target_3"], "#eb6834", "--"), "Peak T4": (pct["Sell_Target_4"], "#eb6834", ":")}
        got = {e.get("data-name"): e for e in of(root, "level")}
        self.assertEqual(sorted(got), sorted(want))                     # no Add line
        for name, (v, col, ls) in want.items():
            e = got[name]
            p = points(e.get("d"))
            self.assertAlmostEqual(p[0][1], Y(v), delta=0.006, msg=name)
            self.assertAlmostEqual(p[0][0], X(570), delta=0.006)
            self.assertAlmostEqual(p[1][0], X(960), delta=0.006)
            self.assertEqual((e.get("stroke"), e.get("stroke-opacity")), (col, "0.80"))
            dash = {"--": (3.7, 1.6), ":": (1.0, 1.65)}.get(ls)
            self.assertEqual(e.get("stroke-dasharray"), None if dash is None else
                             "%.2f %.2f" % (dash[0] * 110 / 72, dash[1] * 110 / 72))
        x_axis, y_axis = of(root, "frame", panel="x"), of(root, "frame", panel="y")
        self.assertEqual(points(x_axis[0].get("d")), [(round(X(570), 2), round(cy1 - 0.11 * H, 2)),
                                                       (round(X(960), 2), round(cy1 - 0.11 * H, 2))])
        self.assertAlmostEqual(points(y_axis[0].get("d"))[1][1], cy1 - 0.88 * H, delta=0.006)
        xt = {t.text: float(t.get("x")) for t in of(root, "xtick")}
        self.assertEqual(list(xt), ["9:30a", "10:00a", "10:30a", "11:00a", "11:30a", "12:00p", "12:30p", "1:00p",
                                    "1:30p", "2:00p", "2:30p", "3:00p", "3:30p", "4:00p"])
        self.assertAlmostEqual(xt["12:00p"], X(720), delta=0.006)
        self.assertEqual([t.text for t in of(root, "title")], ["TEST plan (day) - Waiting; Bullish"])
        self.assertEqual(of(root, "now"), [])                           # no run minute given
        self.assertEqual(len(of(root, "path")), 1)

    def test_nothing_to_draw(self):
        tmp = scratch("sip_svg_nothing")
        one = synthetic_bars()[:1]
        self.assertFalse(SC.trade_chart(dict(ROW), one, DAY, "", tmp + "/a.svg", tmp + "/b.svg"))
        self.assertFalse(SC.plan_chart({"Ticker": "X"}, tmp + "/c.svg", "regular", -1))
        self.assertEqual(os.listdir(tmp), [])


# ---- the synthetic run inputs, drawn ----------------------------------------------------------------------------
class Recorder:
    """the drawing calls a run made, with deep copies of what it was given"""

    def __init__(self):
        self.trade, self.summary, self.session = [], [], []
        self.real = (SC.trade_chart, ST.summary_timeline, ST.session_timeline)

    def patches(self):
        def trade(row, all_, day, phase, small, full, dpi=110.0, now_minute=-1, si=None, fi=None):
            self.trade.append((copy.deepcopy(row), all_, day, phase, small, full, dpi, now_minute))
            return self.real[0](row, all_, day, phase, small, full, dpi, now_minute, si, fi)

        def summary(rows, P, path, c, dpi=110.0, info=None):
            info = info if info is not None else ST.TimelineInfo()
            ok = self.real[1](rows, P, path, c, dpi, info)
            self.summary.append((copy.deepcopy(rows), path, c, dpi, info))
            return ok

        def session(rows, path, json_path, c, phase, dpi=110.0, info=None):
            info = info if info is not None else ST.TimelineInfo()
            ok = self.real[2](rows, path, json_path, c, phase, dpi, info)
            self.session.append((copy.deepcopy(rows), path, json_path, c, phase, dpi, info))
            return ok
        return (mock.patch.object(SC, "trade_chart", trade), mock.patch.object(ST, "summary_timeline", summary),
                mock.patch.object(ST, "session_timeline", session))


def drawn_run(name, phases=("pre", "post")):
    tmp = scratch(name)
    rec, res = Recorder(), []
    p1, p2, p3 = rec.patches()
    with p1, p2, p3:
        for phase in phases:
            inp = inputs(phase)
            r = run_plan(RunOptions(inputs=inp, data_root=tmp + "/data", corrections=inp + "/corrections.json",
                                    now_utc=gainers_wall(), charts=True))
            res.append(r)
    return tmp + "/data", rec, res


def walk(d):
    out = []
    for root, _dirs, files in os.walk(d):
        out += [os.path.relpath(os.path.join(root, n), d) for n in files]
    return sorted(out)


class SyntheticRun(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data, cls.rec, cls.res = drawn_run("sip_svg_run")

    def test_runs_draw_and_name_the_svg_files(self):
        for r in self.res:
            self.assertEqual(r.rc, 0, r.error)
            self.assertGreater(r.charts_intraday, 0)
            self.assertGreater(r.charts_plan, 0)
            self.assertEqual(r.charts_summary, 2)
            self.assertEqual(r.charts_failed, 0)
        files = walk(self.data)
        self.assertFalse([f for f in files if f.endswith(".png")])
        stamps = {"pre": "20261214_083001", "post": "20261214_200001"}
        for phase, r in zip(("pre", "post"), self.res):
            for f in r.files:
                self.assertTrue(os.path.exists(self.data + "/" + f), f)
            self.assertIn(REP + "charts/sip_daytrade_summary.svg", r.files)
            self.assertIn(REP + "charts/sip_daytrade_summary_" + phase + ".svg", r.files)
            self.assertIn("var/internal/" + REP + "charts/sip_daytrade_summary_" + phase + ".json", r.files)
            self.assertIn(REP + "archive/charts/sip_daytrade_summary_" + phase + "_" + stamps[phase] + ".svg", r.files)
        # the lists name each pick's card; its enlarged chart, its plan chart and its dated copy are there too
        for lst, phase in (("sip_daytrade_top10.csv", ""), ("sip_daytrade_top10_post.csv", "post")):
            rows = csv_rows(self.data + "/" + REP + lst)
            self.assertTrue(rows)
            for r in rows:
                t = r["Ticker"]
                self.assertEqual(r["Chart"], t + "_intraday" + ("_" + phase if phase else "") + ".svg")
                for n in (r["Chart"], r["Chart"][:-4] + "_full.svg",
                          t + "_plan_" + (phase or "blended") + "_public.svg"):
                    self.assertTrue(os.path.exists(self.data + "/" + REP + "charts/" + n), n)
                self.assertTrue(os.path.exists(self.data + "/" + REP + "archive/charts/" + t + "_intraday_" +
                                               stamps["post"] + ".svg"))
        for f in files:
            if f.endswith(".svg"):
                root = svg(self.data + "/" + f)
                self.assertEqual(root.get("viewBox"), "0 0 %s %s" % (root.get("width"), root.get("height")))

    def test_pages_link_the_svg_files(self):
        page = read(self.data + "/" + REP + "sip_daytrade_post.inc.html")
        for r in csv_rows(self.data + "/" + REP + "sip_daytrade_top10_post.csv"):
            self.assertIn('src="charts/' + r["Chart"] + '"', page)
        self.assertIn('src="charts/sip_daytrade_summary_post.svg"', page)
        rep = read(self.data + "/" + REP + "sip_report.inc.html")
        self.assertIn('src="charts/sip_daytrade_summary.svg"', rep)
        for r in csv_rows(self.data + "/" + REP + "sip_daytrade_top10.csv"):
            self.assertIn('src="charts/' + r["Chart"] + '"', rep)
        for f in walk(self.data):
            if f.endswith(".html"):
                self.assertNotIn(".png", read(self.data + "/" + f), f)

    def test_every_card_from_the_run_bars(self):
        """each card: size, x range from its session's closed bars, y range from the bars, averages and nearby
        levels (the engine's formulas, written out here), each level line and candle where they belong"""
        last = {}                       # a card the post run redrew: its last drawing
        for call in self.rec.trade:
            last[call[4]] = call
        self.assertGreater(len(last), 10)
        for row, all_, day, phase, small, _full, dpi, now_minute in last.values():
            root = svg(small)
            self.assertEqual((root.get("width"), root.get("height")), ("1232", "968"), small)
            idx = [i for i, b in enumerate(all_) if b.day == day and math.isfinite(b.c) and
                   not (now_minute >= 0 and b.minute + 5 > now_minute)]
            g = Frame(False, dpi)
            g.setx(*expected_xrange([all_[idx[0]], all_[idx[-1]]]))
            t = SC.trade_cols(all_)
            lo = min(min(all_[i].l, all_[i].h) for i in idx)
            hi = max(max(all_[i].l, all_[i].h) for i in idx)
            for i in idx:
                for v in (t.ema9[i], t.ema20[i], t.vwap_day[i]):
                    if v is not None and math.isfinite(v):
                        lo, hi = min(lo, v), max(hi, v)
            blo, bhi = lo, hi
            bspan = max(bhi - blo, abs(bhi) * 0.01 + 1e-9)
            for word in ("T4", "T1", "BUY", "STOP"):
                v = SC.fk(row, LEVEL[word][0])
                if v is not None and blo - bspan <= v <= bhi + bspan:
                    lo, hi = min(lo, v), max(hi, v)
            span = hi - lo if hi > lo else abs(hi) * 0.02 + 0.01
            notes = sum(1 for k in ("Entry_Window_Min", "Peak_Window_Min", "Bounce_Window_Min")
                        if SC.num_at(row.get(k), 0) is not None and SC.num_at(row.get(k), 1) is not None)
            g.sety(lo - 0.05 * span, hi + (0.08 + 0.09 * notes) * span)
            for e in of(root, "level"):
                v = SC.fk(row, LEVEL[e.get("data-name")][0])
                self.assertTrue(g.ymin <= v <= g.ymax)
                self.assertAlmostEqual(points(e.get("d"))[0][1], g.Y(v), delta=0.006, msg=small)
            drawn = {e.get("data-name") for e in of(root, "level")}
            for word in ("T4", "T1", "BUY", "STOP"):
                v = SC.fk(row, LEVEL[word][0])
                self.assertEqual(word in drawn, v is not None and g.ymin <= v <= g.ymax, small + " " + word)
            cs = of(root, "candle")
            self.assertEqual([int(e.get("data-minute")) for e in cs], [all_[i].minute for i in idx])
            for e, i in zip(cs, idx):
                self.assertAlmostEqual(float(e.get("x")) + float(e.get("width")) / 2, g.X(all_[i].minute + 2.5),
                                       delta=0.01)
            self.assertEqual([x.text for x in of(root, "title")], [row["Ticker"]])

    def summary_geometry(self, rows, info, xmin, xmax):
        """(X, Y, lane step): the engine's timeline frame for n rows (9.6 in wide, 1.3 in under the plot)"""
        n = len(rows)
        base = 1.9 + 0.66 * n
        top_in, plot_in = 0.14 * base, base * (0.74 - 0.9 / (n + 2))
        height = top_in + plot_in + 1.3
        bottom, top = 1.3 / height, 1 - top_in / height
        W, H = 9.6 * 110, height * 110
        self.assertEqual(info.axes[:4], (0.1, bottom, 0.97, top))
        cx0, cy1 = info.crop

        def X(m):
            return (0.1 + 0.87 * (m - xmin) / (xmax - xmin)) * W - cx0

        def Y(y):
            return cy1 - (bottom + (top - bottom) * (y + 0.95) / (n - 0.4 + 0.95)) * H
        return X, Y, 3.8 / (plot_in * 72 / (n - 0.4 + 0.95))

    def test_summary_timeline_rows_windows_and_ticks(self):
        self.assertEqual(len(self.rec.summary), 2)                      # one a run: the day list
        rows, path, c, _dpi, info = self.rec.summary[-1]
        root = svg(path)
        self.assertEqual(crop(root), (round(info.crop[0], 2), round(info.crop[1], 2)))
        X, Y, lane_step = self.summary_geometry(rows, info, 240 - 112, 1200 + 150)
        n = len(rows)
        self.assertEqual([t.text for t in of(root, "ticker")], [r["Ticker"] for r in rows][::-1])   # bottom up
        bands = of(root, "row")
        self.assertEqual([e.get("data-ticker") for e in bands], [rows[n - 1 - y]["Ticker"] for y in range(n)])
        for y, e in enumerate(bands):
            p = points(e.get("d"))
            self.assertAlmostEqual(p[0][0], X(240), delta=0.006)
            self.assertAlmostEqual(p[1][0], X(1200), delta=0.006)
            self.assertAlmostEqual(p[0][1], Y(y), delta=0.006)
            self.assertEqual(e.get("stroke-width"), "%.2f" % (12 * 110 / 72))
        k = 0
        for y in range(n):
            r = rows[n - 1 - y]
            for key, col, lane in (("Entry_Window_Min", "#2a78d6", 1), ("Peak_Window_Min", "#eb6834", 0),
                                   ("Bounce_Window_Min", "#6250d6", -1)):
                w = r.get(key)
                if not (isinstance(w, list) and len(w) == 2 and w[0] is not None and w[1] is not None):
                    continue
                a, b = max(float(w[0]), 570.0), min(float(w[1]), 960.0)
                if b < a:
                    continue
                e = of(root, "window", name=key)
                p = [points(x.get("d")) for x in e]
                self.assertIn((round(X(a), 2), round(Y(y + lane * lane_step), 2)), [q[0] for q in p],
                              r["Ticker"] + " " + key)
                hit = [x for x in e if points(x.get("d"))[0] == (round(X(a), 2), round(Y(y + lane * lane_step), 2))]
                self.assertAlmostEqual(points(hit[0].get("d"))[1][0], X(max(b, a + 3)), delta=0.006)
                self.assertEqual(hit[0].get("stroke"), col)
                k += 1
        self.assertEqual(k, info.window_bars)
        self.assertEqual([t.text for t in of(root, "xtick")],
                         ["4a", "5a", "6a", "7a", "8a", "9a", "10a", "11a", "12p", "1p", "2p", "3p", "4p", "5p", "6p",
                          "7p", "8p"])
        for t in of(root, "xtick"):
            h = int(t.text[:-1]) % 12 + (12 if t.text.endswith("p") else 0)
            self.assertAlmostEqual(float(t.get("x")), X(h * 60), delta=0.006)
        dots = of(root, "now")
        self.assertEqual(len(dots), n)
        for d in dots:
            self.assertAlmostEqual(float(d.get("cx")), X(c.minute), delta=0.006)
        title = of(root, "title")[0].text
        self.assertTrue(title.startswith("Day trade top %d - " % n), title)

    def test_session_timeline_and_its_click_map(self):
        rows, path, json_path, c, phase, _dpi, info = self.rec.session[-1]
        self.assertEqual(phase, "post")
        root = svg(path)
        lo, hi = 960.0, 1200.0
        X, Y, _lane = self.summary_geometry(rows, info, lo - 0.117 * (hi - lo), hi + 0.16 * (hi - lo))
        n = len(rows)
        for y, e in enumerate(of(root, "row")):
            p = points(e.get("d"))
            self.assertAlmostEqual(p[0][0], X(lo), delta=0.006)
            self.assertAlmostEqual(p[1][0], X(hi), delta=0.006)
            self.assertAlmostEqual(p[0][1], Y(y), delta=0.006)
        self.assertEqual([t.text for t in of(root, "xtick")], ["4:00p", "4:30p", "5:00p", "5:30p", "6:00p", "6:30p",
                                                                "7:00p", "7:30p", "8:00p"])
        self.assertTrue(of(root, "title")[0].text.startswith("After-hours top %d - " % n))
        cm = json.loads(read(json_path))
        self.assertEqual(cm["png"], "sip_daytrade_summary_post.svg")        # the engine's key, the SVG's name
        self.assertEqual((cm["width"], cm["height"]), (int(root.get("width")), int(root.get("height"))))
        self.assertEqual([r["ticker"] for r in cm["rows"]], [rows[n - 1 - y]["Ticker"] for y in range(n)])
        for y, r in enumerate(cm["rows"]):
            self.assertAlmostEqual(r["y0"], Y(y + 0.45), delta=0.06)
            self.assertAlmostEqual(r["y1"], Y(y - 0.45), delta=0.06)
            for lv in r["levels"]:
                self.assertTrue(X(lo) - 0.06 <= lv["x"] <= X(hi) + 0.06)

    def test_the_same_run_draws_the_same_bytes(self):
        data2, _rec, _res = drawn_run("sip_svg_run_again")
        for f in walk(self.data):
            if f.endswith(".svg"):
                with open(self.data + "/" + f, "rb") as a, open(data2 + "/" + f, "rb") as b:
                    self.assertEqual(a.read(), b.read(), f)


class ChartlessRun(unittest.TestCase):
    def test_without_charts_nothing_is_drawn(self):
        tmp = scratch("sip_svg_chartless")
        inp = inputs("post")
        r = run_plan(RunOptions(inputs=inp, data_root=tmp + "/data", corrections=inp + "/corrections.json",
                                now_utc=gainers_wall()))
        self.assertEqual(r.rc, 0, r.error)
        self.assertEqual((r.charts_intraday, r.charts_plan, r.charts_summary, r.charts_failed), (0, 0, 0, 0))
        self.assertFalse(os.path.exists(tmp + "/data/" + REP + "charts"))
        self.assertTrue(all(row["Chart"] == "" for row in csv_rows(tmp + "/data/" + REP + "sip_daytrade_top10.csv")))
        self.assertNotIn("<img", read(tmp + "/data/" + REP + "sip_daytrade_post.inc.html"))


# ---- the commands -----------------------------------------------------------------------------------------------
def run_cli(main, argv, env):
    out, err = io.StringIO(), io.StringIO()
    with mock.patch.dict(os.environ, env), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = main(argv)
    return rc, out.getvalue(), err.getvalue()


class Commands(unittest.TestCase):
    def test_sip_run_charts_reads_etc_charts_json(self):
        tmp = scratch("sip_svg_cli_run")
        os.makedirs(tmp + "/prod_root/etc")
        with open(tmp + "/prod_root/etc/charts.json", "w") as fh:
            json.dump({"dpi": 96, "archive_copies": False, "plan_charts": False}, fh)
        rc, out, err = run_cli(cli.main, ["run", "--inputs", inputs("post"), "--data", tmp + "/data", "--charts"],
                               {"OSA_PUBLIC_DATA": tmp + "/prod_root", "OSA_PUBLIC_OSA_DATA": ""})
        self.assertEqual(rc, 0, err)
        doc = json.loads(out)
        self.assertGreater(doc["charts"]["intraday"], 0)
        self.assertEqual((doc["charts"]["plan"], doc["charts"]["summary"], doc["charts"]["failed"]), (0, 2, 0))
        ch = os.listdir(tmp + "/data/" + REP + "charts")
        self.assertFalse([n for n in ch if "_plan_" in n])
        self.assertFalse(os.path.exists(tmp + "/data/" + REP + "archive/charts"))
        # 96 dpi: the card is 5.4 x 4.2 in at 192 dpi + 2 x 19.2 px
        card = [n for n in ch if n.endswith("_intraday.svg")][0]
        root = svg(tmp + "/data/" + REP + "charts/" + card)
        self.assertEqual((root.get("width"), root.get("height")), ("1075", "845"))

    def test_sip_gather_charts_needs_run(self):
        from osa.data.market import gather_cli
        tmp = scratch("sip_svg_cli_gather")
        os.makedirs(tmp + "/prod_root")
        rc, _out, err = run_cli(gather_cli.main, ["--recorded", tmp, "--now", "1797296401", "--charts"],
                                {"OSA_PUBLIC_DATA": tmp + "/prod_root", "OSA_PUBLIC_OSA_DATA": ""})
        self.assertEqual(rc, 64)
        self.assertIn("--charts needs --run", err)

    def test_sip_pages_draws_the_summary_timelines(self):
        tmp = scratch("sip_svg_cli_pages")
        shutil.copytree(os.path.join(PAGES, "from"), tmp + "/from", copy_function=shutil.copyfile)
        rc, out, err = run_cli(cli.main, ["pages", "--from", tmp + "/from", "--out", tmp + "/out"],
                               {"OSA_PUBLIC_DATA": "", "OSA_PUBLIC_OSA_DATA": ""})
        self.assertEqual(rc, 0, err + out)
        doc = json.loads(out)
        names = ["sip_daytrade_summary_pre.svg", "sip_daytrade_summary_regular.svg", "sip_daytrade_summary_post.svg",
                 "sip_daytrade_summary_night.svg", "sip_daytrade_summary.svg"]
        self.assertEqual(doc["charts"], 5)
        self.assertEqual(doc["errors"], [])
        for n in names:
            self.assertIn(REP + "charts/" + n, doc["files"])
            root = svg(tmp + "/out/" + REP + "charts/" + n)
            self.assertGreater(len(of(root, "row")), 0, n)
        # no dated copy and no click map from a preview; the overnight page links its chart
        self.assertFalse(os.path.exists(tmp + "/out/var"))
        self.assertFalse(os.path.exists(tmp + "/out/" + REP + "archive"))
        self.assertIn('src="charts/sip_daytrade_summary_night.svg"', read(tmp + "/out/" + REP +
                                                                         "sip_daytrade_night.inc.html"))
        # the published lists carry no Chart, so the session pages show no figure (as in the engine)
        self.assertNotIn("<img", read(tmp + "/out/" + REP + "sip_daytrade_post.inc.html"))
        # each timeline lists the published list's tickers, top first
        for ph in ("pre", "post"):
            rows = csv_rows(tmp + "/from/" + REP + "sip_daytrade_top10_" + ph + ".csv")
            root = svg(tmp + "/out/" + REP + "charts/sip_daytrade_summary_" + ph + ".svg")
            self.assertEqual([t.text for t in of(root, "ticker")], [r["Ticker"] for r in rows][::-1])


# ---- the overnight list -----------------------------------------------------------------------------------------
RUN = 1797305403   # 2026-12-14 22:30:03 ET, as in test_lists_night


class NightChart(unittest.TestCase):
    def setUp(self):
        self.e = Engine()

    def tearDown(self):
        self.e.close()

    def test_night_build_charts_draws_the_ladders(self):
        from .test_lists_night import CHART_NOTE, ENGINE_FIGURE, reports_copy
        e = self.e
        e.fresh("night_svg")
        reports = reports_copy(e.tmp)
        rc, log = e.run("night", "build", "--now", str(RUN), "--osa-data", LISTS_IN + "/osa", "--reports", reports,
                        "--recorded", LISTS_IN + "/night/recorded_full.csv", "--charts")
        self.assertEqual(rc, 0, log)
        self.assertNotIn(CHART_NOTE.strip(), log)
        s = e.stg()
        self.assertTrue(os.path.exists(N.chart_path(s)))
        exp = os.path.join(REPO, "tests", "fixtures", "lists_synth", "expected", "night_1")
        # the page: the reference engine's, its figure naming the .svg
        self.assertEqual(read(N.html_path(s)), read(exp + "/sip_daytrade_night.inc.html").replace(
            ENGINE_FIGURE, N.CHART_FIGURE))
        # the lists themselves are the engine's (the chart adds files, it changes none)
        self.assertEqual(read(N.public_csv_path(s)), read(exp + "/sip_daytrade_top10_night.csv"))
        self.assertTrue(os.path.exists(s + "/" + REP + "archive/charts/sip_daytrade_summary_night_20261214_223003.svg"))
        root = svg(N.chart_path(s))
        rows = csv_rows(exp + "/sip_daytrade_top10_night_full.csv")
        n = len(rows)
        self.assertEqual([t.text for t in of(root, "ticker")], [r["Ticker"] for r in rows][::-1])
        self.assertTrue(of(root, "title")[0].text.startswith("Overnight top %d - " % n))
        cm = json.loads(read(s + "/var/internal/" + REP + "charts/sip_daytrade_summary_night.json"))
        self.assertEqual(cm["png"], "sip_daytrade_summary_night.svg")
        cx0, _cy1 = crop(root)
        lo, hi = 1200.0, 1680.0
        xmin, xmax = lo - 0.117 * (hi - lo), hi + 0.16 * (hi - lo)
        W = 9.6 * 110

        def X(m):
            return (0.1 + 0.87 * (m - xmin) / (xmax - xmin)) * W - cx0
        ladders = 0
        for r in rows:
            prices = {"stop": r["Stop_Exit"], "buy": r["Buy_Start"], "T1": r["Sell_Target_1"]}
            if any(v == "" for v in prices.values()):
                continue
            ps = {k: float(v) for k, v in prices.items()}
            allp = list(ps.values()) + ([float(r["Night_Last"])] if r["Night_Last"] else [])
            p_lo, p_hi = min(allp), max(allp)
            if not p_hi > p_lo:
                continue
            ladders += 1
            m = 0.08 * (hi - lo)
            for word, p in ps.items():
                x = lo + m + (p - p_lo) / (p_hi - p_lo) * (hi - lo - 2 * m)
                tick = of(root, "level", name=word, ticker=r["Ticker"])
                self.assertEqual(len(tick), 1, r["Ticker"] + " " + word)
                self.assertAlmostEqual(points(tick[0].get("d"))[0][0], X(x), delta=0.05, msg=r["Ticker"] + word)
            row = [c for c in cm["rows"] if c["ticker"] == r["Ticker"]][0]
            self.assertEqual(row["scale"]["p0"], p_lo)
            self.assertEqual(row["scale"]["p1"], p_hi)
        self.assertGreater(ladders, 0)
        self.assertEqual(len(of(root, "ladder")), ladders)

    def test_night_build_without_charts_draws_nothing(self):
        e = self.e
        e.fresh("night_no_svg")
        from .test_lists_night import reports_copy
        reports = reports_copy(e.tmp)
        rc, log = e.run("night", "build", "--now", str(RUN), "--osa-data", LISTS_IN + "/osa", "--reports", reports,
                        "--recorded", LISTS_IN + "/night/recorded_full.csv")
        self.assertEqual(rc, 0, log)
        self.assertIn("night chart not drawn (--charts not given)", log)
        self.assertFalse(os.path.exists(N.chart_path(e.stg())))
        self.assertNotIn("<img", read(N.html_path(e.stg())))


# ---- retention --------------------------------------------------------------------------------------------------
class RetentionSvg(unittest.TestCase):
    def test_svg_charts_are_pruned_like_png(self):
        tmp = scratch("sip_svg_retention")
        root = tmp + "/data"
        now = cal.from_et(cal.parse_date("2026-12-15"), 12 * 60)
        live, arc = root + "/" + REP + "charts/", root + "/" + REP + "archive/charts/"
        for p, t in ((live + "OLD_intraday.svg", now - 8 * 86400), (live + "NEW_intraday.svg", now - 60),
                     (arc + "AAA_intraday_20261207_200001.svg", now), (arc + "AAA_intraday_20261214_200001.svg", now),
                     (arc + "sip_daytrade_summary_night_20261101_223003.svg", now),
                     (live + "notes.svgz", now - 90 * 86400)):
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "w") as fh:
                fh.write("<svg/>")
            os.utime(p, (t, t))
        r = retention.prune_charts(root, 7, now, False)
        self.assertTrue(r.ok, r.error)
        self.assertEqual(r.removed, sorted([REP + "archive/charts/AAA_intraday_20261207_200001.svg",
                                            REP + "archive/charts/sip_daytrade_summary_night_20261101_223003.svg",
                                            REP + "charts/OLD_intraday.svg"]))
        self.assertTrue(os.path.exists(live + "NEW_intraday.svg"))
        self.assertTrue(os.path.exists(live + "notes.svgz"))


if __name__ == "__main__":
    unittest.main()
