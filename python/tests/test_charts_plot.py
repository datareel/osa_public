# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The SVG figure (python/osa/charts/plot.py, docs/sip_charts.md): the engine's figure model written as SVG. Ticks
(MaxNLocator), tick labels (ScalarFormatter), dash scaling, the tight crop (every item's extent + 0.1 inch), the
display-to-SVG transform (y from the top, two fixed decimals), text anchors and baselines from the font table, clips,
and the same figure giving the same bytes."""
import os
import unittest
import xml.etree.ElementTree as ET

from osa.charts import plot
from osa.charts.font_metrics import STYLES

from .scen import scratch


def close(a, b, tol=1e-9):
    return all(abs(x - y) <= tol for x, y in zip(a, b)) and len(a) == len(b)


class Ticks(unittest.TestCase):
    def test_max_n_ticks_is_matplotlibs(self):
        # MaxNLocator(nbins, steps=[1, 2, 2.5, 5, 10]): the values matplotlib gives for these ranges
        self.assertTrue(close(plot.max_n_ticks(0.0, 1.0, 9), [0.0, 0.2, 0.4, 0.6, 0.8, 1.0], 1e-12))
        self.assertTrue(close(plot.max_n_ticks(-6.5, 9.5, 9), [-8.0 + 2 * i for i in range(10)], 1e-12))
        self.assertTrue(close(plot.max_n_ticks(-7.3, 14.1, 9), [-7.5 + 2.5 * i for i in range(10)], 1e-12))
        # 0.06 / 6 is a hair over 0.01 in floating point, so the step is 0.02 (as in matplotlib)
        self.assertTrue(close(plot.max_n_ticks(3.01, 3.07, 6), [3.0, 3.02, 3.04, 3.06, 3.08], 1e-9))
        self.assertEqual(plot.max_n_ticks(2.0, 2.0, 6), [2.0])

    def test_scalar_labels_fewest_exact_decimals_and_the_minus_sign(self):
        self.assertEqual(plot.scalar_labels([-2.5, 0.0, 2.5, 5.0]), ["−2.5", "0.0", "2.5", "5.0"])
        self.assertEqual(plot.scalar_labels([0.0, 5.0, 10.0]), ["0", "5", "10"])
        self.assertEqual(plot.scalar_labels([3.0, 3.01, 3.02]), ["3.00", "3.01", "3.02"])

    def test_dashes_scale_with_the_line_width(self):
        self.assertEqual(plot.dashes("--", 1.0), [3.7, 1.6])
        self.assertEqual(plot.dashes("--", 2.0), [7.4, 3.2])
        self.assertEqual(plot.dashes(":", 1.0), [1.0, 1.65])
        self.assertEqual(plot.dashes("-.", 1.0), [6.4, 1.6, 1.0, 1.6])
        self.assertEqual(plot.dashes("-", 1.0), [])


class Figure(unittest.TestCase):
    def figure(self):
        F = plot.Fig(4.0, 3.0, 100.0)
        ax = plot.Axes(F, 0.1, 0.2, 0.9, 0.8)
        ax.xmin, ax.xmax, ax.ymin, ax.ymax = 0.0, 10.0, 0.0, 5.0
        F.line([(0, 0), (F.W(), 0), (F.W(), F.H()), (0, F.H()), (0, 0)], 0.1, plot.color("white"), 0, None, "butt",
               False)
        F.rect(plot.box(ax.X(2), ax.Y(1), ax.X(4), ax.Y(3)), plot.color("#2a78d6", 0.5), 1, ax.box(), cls="bar",
               data={"i": 1})
        F.line([(ax.X(0), ax.Y(2)), (ax.X(10), ax.Y(2))], 1.5, plot.color("#d0191b"), 2, plot.dashes("--", 1.5),
               "butt", True, ax.box(), cls="level", data={"name": "STOP"})
        for ha in ("left", "center", "right"):
            F.text(ax.X(5), ax.Y(4), "Ag " + ha, plot.Font(10), plot.color("#0b0b0b"), ha, "center", cls="t" + ha)
        return F

    def test_size_crop_transform_and_attributes(self):
        F = self.figure()
        text, crop = F.to_svg()
        root = ET.fromstring(text)
        # the canvas outline makes the crop the whole figure + 0.1 inch: 400 x 300 + 2 x 10
        self.assertEqual((root.get("width"), root.get("height"), root.get("viewBox")), ("420", "320", "0 0 420 320"))
        self.assertEqual((root.get("data-crop-x0"), root.get("data-crop-y1")), ("-10.00", "310.00"))
        self.assertEqual((crop.x0, crop.y1), (-10.0, 310.0))
        bar = [e for e in root.iter() if e.get("class") == "bar"][0]
        # x 2..4 of 0..10 over 0.1..0.9 of 400 px; y 1..3 of 0..5 over 0.2..0.8 of 300 px; y from the top
        x0, x1 = (0.1 + 0.8 * 0.2) * 400, (0.1 + 0.8 * 0.4) * 400
        y0, y1 = (0.2 + 0.6 * 0.2) * 300, (0.2 + 0.6 * 0.6) * 300
        self.assertEqual(bar.get("x"), "%.2f" % (x0 + 10))
        self.assertEqual(bar.get("y"), "%.2f" % (310 - y1))
        self.assertEqual((bar.get("width"), bar.get("height")), ("%.2f" % (x1 - x0), "%.2f" % (y1 - y0)))
        self.assertEqual((bar.get("fill"), bar.get("fill-opacity"), bar.get("data-i")), ("#2a78d6", "0.50", "1"))
        lv = [e for e in root.iter() if e.get("class") == "level"][0]
        self.assertEqual(lv.get("stroke"), "#d0191b")
        self.assertEqual(lv.get("stroke-width"), "%.2f" % (1.5 * 100 / 72))
        self.assertEqual(lv.get("stroke-dasharray"), "%.2f %.2f" % (3.7 * 1.5 * 100 / 72, 1.6 * 1.5 * 100 / 72))
        y = 310 - (0.2 + 0.6 * 0.4) * 300
        self.assertEqual(lv.get("d"), "M%.2f %.2f L%.2f %.2f" % (0.1 * 400 + 10, y, 0.9 * 400 + 10, y))
        # both clipped items share one clip path: the axes box
        clips = [e for e in root.iter() if e.tag.endswith("clipPath")]
        self.assertEqual(len(clips), 1)
        r = list(clips[0])[0]
        self.assertEqual((r.get("x"), r.get("y"), r.get("width"), r.get("height")),
                         ("50.00", "70.00", "320.00", "180.00"))

    def test_text_anchor_size_and_baseline_from_the_font_table(self):
        root = ET.fromstring(self.figure().to_svg()[0])
        upem, top, bottom, _missing, _w = STYLES["regular"]
        px = 10 * 100 / 72
        line_h, desc = (top - bottom) * px / upem, -bottom * px / upem
        yc = 310 - (0.2 + 0.6 * 0.8) * 300               # the y of 4, from the top
        for ha, anchor in (("left", "start"), ("center", "middle"), ("right", "end")):
            t = [e for e in root.iter() if e.get("class") == "t" + ha][0]
            self.assertEqual(t.text, "Ag " + ha)
            self.assertEqual(t.get("text-anchor"), anchor)
            self.assertEqual(t.get("x"), "%.2f" % ((0.1 + 0.8 * 0.5) * 400 + 10))
            self.assertAlmostEqual(float(t.get("y")), yc + line_h / 2 - desc, delta=0.006)
            self.assertEqual(t.get("font-size"), "%.2f" % px)
            self.assertIn("DejaVu Sans", t.get("font-family"))

    def test_text_width_is_the_sum_of_the_advances(self):
        upem, _t, _b, _m, w = STYLES["bold"]
        want = sum(w[c] for c in "QYG1") * (14 * 220 / 72) / upem
        self.assertAlmostEqual(plot.text_width("QYG1", plot.Font(14, True), 220), want, places=9)
        self.assertGreater(plot.text_width("W", plot.Font(10), 72), plot.text_width("i", plot.Font(10), 72))

    def test_the_same_figure_gives_the_same_bytes(self):
        tmp = scratch("charts_plot_bytes")
        ok1, _ = self.figure().save(tmp + "/a.svg")
        ok2, _ = self.figure().save(tmp + "/b.svg")
        self.assertTrue(ok1 and ok2)
        with open(tmp + "/a.svg", "rb") as a, open(tmp + "/b.svg", "rb") as b:
            self.assertEqual(a.read(), b.read())
        self.assertTrue(os.path.getsize(tmp + "/a.svg") > 0)

    def test_tight_crop_follows_the_text(self):
        F = plot.Fig(2.0, 1.0, 100.0)
        e = F.text(10, 10, "x", plot.Font(10), plot.color("#000000"), "left", "bottom")
        crop = F.tight()
        self.assertEqual((crop.x0, crop.y0), (e.x0 - 10, e.y0 - 10))
        self.assertEqual((crop.x1, crop.y1), (e.x1 + 10, e.y1 + 10))


if __name__ == "__main__":
    unittest.main()
