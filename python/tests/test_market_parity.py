# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The market data replays byte for byte against the reference engine (tests/fixtures/market_synth).

The inputs are invented (make_inputs.py): QZ.. tickers, seeded bars, a small table. The saved answers are named by the
twin's host-free request names. expected/ is the reference engine's output for the runs of runs.json (make_goldens.sh):
  00  feed at 10:00:30 ET: a paged daily backfill, recent days, the prior days' 5 minute bars, today's 1 minute cache
      and its 5 minute sums, the trader's mtf / htf caches; a symbol with no bars, a ticker refused by the guard
  01  feed 90 s later with --symbols: only changed bars are written again, the cache merged, unchanged files kept
  02  history --model tam (1d paged, 60m from 30 minute bars, a start given as days back)
  03  info-table
Every file the runs write must be byte-equal (writer.json holds the process id and is left out), no file missing or
extra; each run's printed report and exit status too."""
import io
import json
import os
import shutil
import unittest

from osa.data.market import cli

from .scen import REPO, scratch

SYN = os.path.join(REPO, "tests", "fixtures", "market_synth")
CHAIN = os.path.join(REPO, "tests", "fixtures", "market_chain_synth")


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


class SyntheticParity(unittest.TestCase):
    maxDiff = 4000

    def setUp(self):
        self.tmp = scratch("market_parity")
        self.prod_root = os.path.join(self.tmp, "prod_root")
        shutil.copytree(os.path.join(SYN, "prod_root"), self.prod_root)
        self.out = os.path.join(self.tmp, "out")
        self.env = os.environ.get("OSA_PUBLIC_DATA")
        os.environ["OSA_PUBLIC_DATA"] = self.prod_root

    def tearDown(self):
        if self.env is None:
            os.environ.pop("OSA_PUBLIC_DATA", None)
        else:
            os.environ["OSA_PUBLIC_DATA"] = self.env

    def test_runs_byte_equal(self):
        with open(os.path.join(SYN, "runs.json")) as f:
            runs = json.load(f)
        for i, run in enumerate(runs):
            o, e = io.StringIO(), io.StringIO()
            argv = [a.replace("{out}", self.out) for a in run] + [
                "--recorded", os.path.join(SYN, "recorded"), "--out", self.out, "--in", os.path.join(SYN, "in")]
            rc = cli.main(argv, o, e)
            want = os.path.join(SYN, "expected", "stdout", "%02d" % i)
            self.assertEqual(str(rc), read(want + ".rc").decode().strip(), "run %02d rc; stderr: %s" % (i, e.getvalue()))
            self.assertEqual(o.getvalue().replace(self.out, "{out}"), read(want + ".txt").decode(), "run %02d report" % i)
        writer = json.loads(read(os.path.join(self.out, "market/feed/writer.json")))
        self.assertEqual(sorted(writer), ["heartbeat_us", "last_bar_us", "writer_pid"])
        os.remove(os.path.join(self.out, "market/feed/writer.json"))
        want = os.path.join(SYN, "expected", "out")
        self.assertEqual(files_under(self.out), files_under(want))
        for rel in files_under(want):
            self.assertTrue(read(os.path.join(self.out, rel)) == read(os.path.join(want, rel)), "differs: " + rel)

    def test_index_names_no_host(self):
        with open(os.path.join(SYN, "recorded", "index.tsv")) as f:
            for line in f:
                name = line.rstrip("\n").split("\t")[1]
                self.assertNotIn("//", name.split("?")[0])



class ChainParity(unittest.TestCase):
    """tests/fixtures/market_chain_synth: osa_prod owns the feeds, so every command goes through its provider chain.
      00     quotes: the picks of the day's lists (an earlier day's list skipped), the narrowed band, then the broad
             table for a pick the band missed; ticks appended with the microsecond stamp
      01-02  snapshots sip (the asset list filtered, cached), boats outside its session (skipped)
      03     gainers (snapshots, the movers both ways, their 1 minute bars, the OOA gainers files)
      04-06  screener (four tables, three exchanges each, one with no rows; scaled saved tables, the universe),
             fundamentals (the profile table), the screener again 10 minutes later (fresh tables not asked again)
      07-10  the same services with only the free Yahoo readers in the chains (a separate data and output root):
             screens and quotes as snapshots, the day gainers / losers, the screens as the universe (one screen
             refused), quoteSummary per symbol
      11-14  the FAM company fundamentals (out_fam, out_fam_yahoo): the paid path (four export tables per exchange,
             each company's row, EDGAR companyfacts, paged corporate actions, the Nasdaq split calendar, the
             quoteSummary key fill and whole-profile fallback, a fund, an unknown ticker), every entry fresh again,
             the pool from a saved screener table with --max-age-h, and the free yfinance path
    Every file of every output root byte-equal, none missing or extra; each run's printed report and exit status."""
    maxDiff = 4000

    def setUp(self):
        self.tmp = scratch("market_chain_parity")
        for d in ("prod_root", "prod_root_yahoo"):
            shutil.copytree(os.path.join(CHAIN, d), os.path.join(self.tmp, d))
        self.env = os.environ.get("OSA_PUBLIC_DATA")

    def tearDown(self):
        if self.env is None:
            os.environ.pop("OSA_PUBLIC_DATA", None)
        else:
            os.environ["OSA_PUBLIC_DATA"] = self.env

    def test_runs_byte_equal(self):
        with open(os.path.join(CHAIN, "runs.json")) as f:
            runs = json.load(f)
        for i, run in enumerate(runs):
            os.environ["OSA_PUBLIC_DATA"] = os.path.join(self.tmp, run["prod_root"])
            out = os.path.join(self.tmp, run.get("out", "out"))
            o, e = io.StringIO(), io.StringIO()
            rc = cli.main(run["argv"] + ["--recorded", os.path.join(CHAIN, "recorded"), "--out", out,
                                         "--in", os.path.join(CHAIN, "in")], o, e)
            want = os.path.join(CHAIN, "expected", "stdout", "%02d" % i)
            self.assertEqual(str(rc), read(want + ".rc").decode().strip(), "run %02d rc; stderr: %s" % (i, e.getvalue()))
            self.assertEqual(o.getvalue().replace(out, "{out}"), read(want + ".txt").decode(), "run %02d report" % i)
        for d in sorted({run.get("out", "out") for run in runs}):
            got, want = os.path.join(self.tmp, d), os.path.join(CHAIN, "expected", d)
            self.assertEqual(files_under(got), files_under(want))
            for rel in files_under(want):
                self.assertTrue(read(os.path.join(got, rel)) == read(os.path.join(want, rel)), "differs: " + d + "/" + rel)


if __name__ == "__main__":
    unittest.main()
