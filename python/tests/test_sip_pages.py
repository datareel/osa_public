# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The SIP site pages (python/osa/data/sip/pages.py, html.py) byte for byte against the reference engine.

tests/fixtures/sip_pages_synth (make_goldens.sh): invented tickers, bars and headlines (../sip_synth's inputs).
  run_legacy, run_one     two runs into one data root (pre-market, then after hours): the report and its stand-alone
                          and archive pages, the session and gainers fragments, the stylesheet, the watch list and the
                          archived watch list of the first run; the scale-in form and the one-entry form
  pages_legacy, pages_one `sip pages` on ./from, the lists those runs published plus an invented Day list, the
                          overnight list of ../lists_synth, a market regime file and one technical report page
  pages_errors, refused   a list with no archived run (exit 1) and an --out inside --from (exit 2)
Every page must be byte-equal, none missing and none extra. The golden runs pass --no-charts (the twin draws
the summary timelines as SVG, so the drawn runs are checked by geometry in test_sip_charts_svg.py), and no page names a
chart its rows do not carry.

Also: the site export still refuses replay days with the page writers in place."""
import contextlib
import io
import json
import os
import shutil
import unittest

from osa.data.sip import cli
from osa.data.sip import pages as P
from osa.data.sip.run import RunOptions, run_plan
from osa.export import site_export as se

from .scen import REPO, scratch
from .test_sip_plan import gainers_wall, inputs

FIX = os.path.join(REPO, "tests", "fixtures", "sip_pages_synth")
EXP = os.path.join(FIX, "expected")


def read(p):
    with open(p, encoding="utf-8") as f:
        return f.read()


def tree(d):
    out = []
    for root, _dirs, files in os.walk(d):
        for n in files:
            out.append(os.path.relpath(os.path.join(root, n), d))
    return sorted(out)


def page_files(d):
    """the pages a run wrote (not its lists)"""
    return [f for f in tree(d) if f.startswith(("screeners/sip/css/", "screeners/sip/watchlists/")) or
            (f.startswith("screeners/sip/reports/") and f.endswith(".html"))]


def cli_main(argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = cli.main(argv)
    return rc, out.getvalue()


class RunPagesParity(unittest.TestCase):
    def two_runs(self, form):
        tmp = scratch("sip_pages_run_" + form)
        res = []
        for phase in ("pre", "post"):
            inp = inputs(phase)
            r = run_plan(RunOptions(inputs=inp, data_root=tmp + "/data", corrections=inp + "/corrections.json",
                                    now_utc=gainers_wall(), legacy_columns=(form == "legacy")))
            self.assertEqual(r.rc, 0, r.error)
            res.append(r)
        want = os.path.join(EXP, "run_" + form)
        got = page_files(tmp + "/data")
        self.assertEqual(got, tree(want))
        for f in got:
            self.assertTrue(read(tmp + "/data/" + f) == read(want + "/" + f), form + " " + f + ": bytes differ")
        for phase, r in zip(("pre", "post"), res):
            doc = json.loads(read(os.path.join(EXP, "run_%s_%s.json" % (form, phase))))
            self.assertEqual(r.files, doc["files"], phase)
        return tmp

    def test_scale_in_pages_byte_equal(self):
        tmp = self.two_runs("legacy")
        wl = read(tmp + "/data/screeners/sip/watchlists/archive/sip_daytrade_top10_20261214_083001.txt")
        self.assertIn("# PROC:NO", wl)
        self.assertIn(" / add ", wl)

    def test_one_entry_pages_byte_equal(self):
        tmp = self.two_runs("one")
        page = read(tmp + "/data/screeners/sip/reports/sip_report.inc.html")
        self.assertNotIn("Add (cost remediation)", page)
        self.assertNotIn(" / add ", read(tmp + "/data/screeners/sip/watchlists/sip_daytrade_top10.txt"))

    def test_pages_off_writes_the_lists_only(self):
        tmp = scratch("sip_pages_off")
        inp = inputs("pre")
        r = run_plan(RunOptions(inputs=inp, data_root=tmp + "/data", corrections=inp + "/corrections.json",
                                pages=False))
        self.assertEqual(r.rc, 0, r.error)
        self.assertEqual(page_files(tmp + "/data"), [])
        self.assertFalse(any(f.endswith((".html", ".css", ".txt")) and "update" not in f for f in r.files))


class PublishedParity(unittest.TestCase):
    def published(self, name, extra):
        tmp = scratch("sip_pages_" + name)
        shutil.copytree(os.path.join(FIX, "from"), tmp + "/from", copy_function=shutil.copyfile)
        rc, out = cli_main(["pages", "--from", tmp + "/from", "--out", tmp + "/" + name, "--no-charts"] + extra)
        self.assertEqual(str(rc), read(os.path.join(EXP, name + ".rc")).strip())
        self.assertEqual(out.replace(tmp, "@TMP@"), read(os.path.join(EXP, name + ".json")))
        return tmp

    def check_pages(self, name, extra):
        tmp = self.published(name, extra)
        want = os.path.join(EXP, name)
        self.assertEqual(tree(tmp + "/" + name), tree(want))
        for f in tree(want):
            self.assertTrue(read(tmp + "/" + name + "/" + f) == read(want + "/" + f), name + " " + f + ": bytes differ")
        return tmp

    def test_scale_in_pages_from_the_published_lists(self):
        tmp = self.check_pages("pages_legacy", [])
        rep = read(tmp + "/pages_legacy/screeners/sip/reports/sip_report.inc.html")
        self.assertIn('href="../../../all_stocks/QYG9/QYG9.html"', rep)
        self.assertIn("Market: bear", rep)
        self.assertNotIn("<img", rep)

    def test_one_entry_pages_from_the_published_lists(self):
        self.check_pages("pages_one", ["--one-entry"])

    def test_a_list_without_an_archived_run_is_an_error(self):
        tmp = scratch("sip_pages_errors")
        os.makedirs(tmp + "/from2/screeners/sip/reports")
        shutil.copyfile(os.path.join(FIX, "from", "screeners/sip/reports/sip_daytrade_top10_post.csv"),
                        tmp + "/from2/screeners/sip/reports/sip_daytrade_top10_post.csv")
        rc, out = cli_main(["pages", "--from", tmp + "/from2", "--out", tmp + "/pages_errors", "--no-charts"])
        self.assertEqual(str(rc), read(os.path.join(EXP, "pages_errors.rc")).strip())
        self.assertEqual(out.replace(tmp, "@TMP@"), read(os.path.join(EXP, "pages_errors.json")))

    def test_out_inside_from_is_refused(self):
        tmp = scratch("sip_pages_refused")
        shutil.copytree(os.path.join(FIX, "from"), tmp + "/from", copy_function=shutil.copyfile)
        rc, out = cli_main(["pages", "--from", tmp + "/from", "--out", tmp + "/from/preview", "--no-charts"])
        self.assertEqual(str(rc), read(os.path.join(EXP, "pages_refused.rc")).strip())
        self.assertEqual(out, read(os.path.join(EXP, "pages_refused.json")))
        self.assertFalse(os.path.exists(tmp + "/from/preview"))


class PageHelpers(unittest.TestCase):
    def test_window_text_back_to_minutes(self):
        self.assertEqual(P.window_minutes("12:18 PM–3:48 PM"), (738.0, 948.0))
        self.assertEqual(P.window_minutes(" 9:05 AM–12:00 PM "), (545.0, 720.0))
        self.assertIsNone(P.window_minutes("9:05 AM-10:00 AM"))

    def test_list_cells_back_to_values(self):
        self.assertEqual([P.cell_value(s) for s in ("", "True", "False", "12", "-3", "1.5", "1e3", "inf", "QY1")],
                         [None, True, False, 12, -3, 1.5, 1000.0, "inf", "QY1"])
        self.assertEqual(P.split_list("Overbought (RSI 93): it can reverse fast; take profits early; Gap up"),
                         ["Overbought (RSI 93): it can reverse fast; take profits early", "Gap up"])
        self.assertEqual(P.split_list("rsi; volume", False), ["rsi", "volume"])

    def test_stamps(self):
        e = P.stamp_epoch("20261214_200001")
        self.assertEqual(P.stamp_generated("20261214_200001"), "2026-12-14 20:00:01")
        self.assertEqual(e, P.stamp_epoch("20261214_200000") + 1)
        self.assertIsNone(P.stamp_epoch("2026-12-14"))
        self.assertEqual(P.report_note(0, "", 7), "7 requested stocks analyzed")
        self.assertEqual(P.report_note(40, "Nasdaq screen", 39), "40 stocks pre-screened from a public screener, 39 "
                         "analyzed")


def _put(p, text):
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8") as f:
        f.write(text)


class ExportStillRefusesReplayDays(unittest.TestCase):
    def test_site_export_with_sip_pages_written(self):
        from .test_site_export import NOW, world
        prod_root = world("sip_pages_export")
        inp = inputs("post")
        r = run_plan(RunOptions(inputs=inp, data_root=prod_root + "/staging/osa_data", corrections=inp + "/corrections.json"))
        self.assertEqual(r.rc, 0, r.error)
        self.assertIn("screeners/sip/reports/sip_report.inc.html", r.files)
        _put(prod_root + "/cores/public/2026-12-09/journal.jsonl",
             '{"type":"fill","id":1,"symbol":"RPLY","side":"BUY","qty":10,"price":100000,"t":0,"purpose":"entry",'
             '"tag":"b1","origin":"replay","time":"2026-12-09T09:40:00"}\n')
        ex = se.build_site_export(prod_root, NOW)
        self.assertTrue(ex.ok, ex.error)
        text = json.dumps(ex.doc)
        self.assertNotIn("RPLY", text)
        self.assertNotIn("2026-12-09", text)
        self.assertIn("public 2026-12-09: replay records", "\n".join(ex.notes))
        ok, _, why = se.write_site_export(prod_root, NOW)
        self.assertTrue(ok, why)
        files = [f for _, _, fs in os.walk(prod_root + "/website") for f in fs]
        self.assertEqual(files, ["osa_cores.json"])


if __name__ == "__main__":
    unittest.main()
