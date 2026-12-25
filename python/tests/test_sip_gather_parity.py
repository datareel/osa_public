# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The SIP run inputs (osa_services sip gather) byte for byte against the reference engine
(tests/fixtures/sip_gather_synth).

The inputs are invented (make_inputs.py): QG.. tickers, seeded tables, quotes, bars and headlines. The saved answers
are named by the twin's host-free request names. expected/ is the reference engine's output for the runs of runs.json
(make_goldens.sh), every temporary folder written @TMP@:
  00  regular session: the shared movers + gainers export, the saved tables and the profile table, the gainers scan,
      the paid daily bars, the news store's fields, the hot list and the picks, the intraday pool
  01  regular session, the paid export does not answer and no saved table is seen: the screener chain's universe file,
      the free day_gainers screen (a FAIL with an alert), the free bars (daily and intraday)
  02  after hours: the after-hours export
  03  pre-market: separate movers and gainers exports, the scan merged, --no-pool
  04  run 00's time and scan again with --run: the plan's lists, archive copies, site pages (no charts), watch list and
      update stamp under the output root
Every file the runs write under the output roots must be byte-equal, no file missing or extra; each run's printed
report and exit status too."""
import contextlib
import io
import json
import os
import shutil
import unittest

from osa.cli import osa_services

from .scen import REPO, scratch

SYN = os.path.join(REPO, "tests", "fixtures", "sip_gather_synth")


def files_under(root):
    out = []
    for dp, _d, fns in os.walk(root):
        for fn in fns:
            if not (fn.startswith(".") and fn.endswith(".lock")):
                out.append(os.path.relpath(os.path.join(dp, fn), root))
    return sorted(out)


def read(p):
    with open(p, "rb") as f:
        return f.read()


TEXT = (".json", ".jsonl", ".csv", ".txt")


class SyntheticParity(unittest.TestCase):
    maxDiff = 4000

    def setUp(self):
        self.tmp = scratch("sip_gather_parity")
        shutil.copytree(os.path.join(SYN, "in"), os.path.join(self.tmp, "in"))
        self.env = {k: os.environ.get(k) for k in ("OSA_PUBLIC_DATA", "OSA_PUBLIC_OSA_DATA", "OSA_PUBLIC_ARCHIVE")}
        os.environ.pop("OSA_PUBLIC_ARCHIVE", None)
        os.environ["OSA_PUBLIC_OSA_DATA"] = os.path.join(self.tmp, "in")

    def tearDown(self):
        for k, v in self.env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def test_runs_byte_equal(self):
        with open(os.path.join(SYN, "runs.json")) as f:
            runs = json.load(f)
        outs = []
        for i, run in enumerate(runs):
            st = os.path.join(self.tmp, "state_" + run["state"])
            if not os.path.isdir(st):
                shutil.copytree(os.path.join(SYN, run["prod_root"]), st)
            out = os.path.join(self.tmp, run["out"])
            seed = os.path.join(SYN, "seed", run["out"])
            if os.path.isdir(seed) and not os.path.isdir(out):
                shutil.copytree(seed, out)
            if run["out"] not in outs:
                outs.append(run["out"])
            os.environ["OSA_PUBLIC_DATA"] = st
            o = io.StringIO()
            rc = osa_services.main(["sip", "gather"] + run["argv"] + [
                "--recorded", os.path.join(SYN, "recorded"), "--out", out,
                "--settings", os.path.join(SYN, run["settings"])], o)
            want = os.path.join(SYN, "expected", "stdout", "%02d" % i)
            self.assertEqual(str(rc), read(want + ".rc").decode().strip(), "run %02d rc" % i)
            self.assertEqual(o.getvalue().replace(self.tmp, "@TMP@"), read(want + ".txt").decode(), "run %02d report" % i)
        for name in outs:
            got, want = os.path.join(self.tmp, name), os.path.join(SYN, "expected", name)
            self.assertEqual(files_under(got), files_under(want), name)
            for rel in files_under(want):
                g = read(os.path.join(got, rel))
                if rel.endswith(TEXT):
                    g = g.replace(self.tmp.encode(), b"@TMP@")
                self.assertTrue(g == read(os.path.join(want, rel)), "differs: %s/%s" % (name, rel))

    def run00(self, rec, name):
        with open(os.path.join(SYN, "runs.json")) as f:
            run = json.load(f)[0]
        st = os.path.join(self.tmp, name)
        shutil.copytree(os.path.join(SYN, run["prod_root"]), st)
        out = os.path.join(self.tmp, name + "_out")
        seed = os.path.join(SYN, "seed", run["out"])
        if os.path.isdir(seed):
            shutil.copytree(seed, out)
        os.environ["OSA_PUBLIC_DATA"] = st
        o, e = io.StringIO(), io.StringIO()
        with contextlib.redirect_stderr(e):
            rc = osa_services.main(["sip", "gather"] + run["argv"] + [
                "--recorded", rec, "--out", out, "--settings", os.path.join(SYN, run["settings"])], o)
        return rc, json.loads(o.getvalue()), e.getvalue(), out

    def test_partial_finviz_screens_are_a_warn_not_a_fallback(self):
        # the reference rule (the engine's fix f): one export that does not answer is logged and the run goes on with
        # the others: finviz_elite stays the provider (no fallback, no rest), gather.json and the report name the
        # partial answer, a WARN line, exit 0
        rec = os.path.join(self.tmp, "rec_partial")
        shutil.copytree(os.path.join(SYN, "recorded"), rec)
        with open(os.path.join(rec, "index.tsv")) as f:
            lines = f.readlines()
        with open(os.path.join(rec, "index.tsv"), "w") as f:
            f.writelines(l for l in lines if not l.startswith("002_finviz.csv\t"))
        rc, rep, err, out = self.run00(rec, "state_partial")
        self.assertEqual(rc, 0, err)
        self.assertEqual(rep["screens"], "PASS")
        self.assertTrue(rep["screens_partial"].startswith("1 of "), rep)
        self.assertIn("sip gather: WARN screens partial: 1 of ", err)
        drv = os.path.join(out, "var", "osa_sip_run_cpp", "driver")
        g = json.loads(read(os.path.join(drv, os.listdir(drv)[0], "gather.json")))
        self.assertEqual(g["screens"]["provider"], "finviz_elite")
        self.assertEqual(g["screens"]["partial"], rep["screens_partial"])

    def test_the_yahoo_backups_real_error_not_http_0(self):
        # every export fails (the paid chain falls back) and the free screen has no answer: its attempt names the
        # real error (the engine's fix g), not "HTTP 0"
        rec = os.path.join(self.tmp, "rec_no_screens")
        shutil.copytree(os.path.join(SYN, "recorded"), rec)
        with open(os.path.join(rec, "index.tsv")) as f:
            lines = f.readlines()
        with open(os.path.join(rec, "index.tsv"), "w") as f:
            f.writelines(l for l in lines if "_finviz.csv\tfinviz_elite:/export" not in l and "day_gainers" not in l)
        rc, rep, err, _ = self.run00(rec, "state_no_screens")
        self.assertEqual(rc, 1)
        ch = json.loads(read(os.path.join(self.tmp, "state_no_screens", "services", "sip_screens", "chain.json")))
        self.assertEqual(ch["providers"]["yfinance_screens"]["last_error"], "no recorded answer")
        self.assertIn("yfinance_screens: no recorded answer", ch["tried"])
        self.assertNotIn("HTTP 0", err + json.dumps(ch))

    def test_index_names_no_host(self):
        with open(os.path.join(SYN, "recorded", "index.tsv")) as f:
            for line in f:
                name, url = line.rstrip("\n").split("\t", 1)
                self.assertNotIn("://", url, name)


if __name__ == "__main__":
    unittest.main()
