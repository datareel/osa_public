# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The hourly market volume commands that make no request, byte for byte against the reference engine
(tests/fixtures/market_hourly_synth): `market hour-marks` six times through Tuesday 2026-12-22 (before the first
mark, the premarket marks with stale daily bars, a gap of hours missed, the marks after the close and the tests of
the volume basis) and `market hv-picks-check` at seven half hours of the day, on a day the store lacks enough days
before, and on a day it does not hold. The inputs are made by make_inputs.py (invented QZ.. tickers); expected/ is
what make_goldens.sh got from the engine: each run's report and exit status, the marks file after each run and the
status file.

ReplayParity (tests/fixtures/market_hourly_replay): `market replay hourly-bars` (20 days filled outside the session,
then the regular session refused), `replay hv-picks` (the half hour's picks from the store, the snapshot's prior
closes with a split of the day, then "is made") and `replay tech-bars` (the day's list, picks and --symbols; then
nothing new), on saved answers of a synthesizer (make_inputs.py). Every file under the data root (the shared rate
limiter's state left out), each report and exit status equal the engine's."""
import calendar
import io
import shutil
import json
import os
import re
import subprocess
import sys
import unittest

from osa.data.market import cli

from .scen import REPO, scratch

FX = os.path.join(REPO, "tests", "fixtures", "market_hourly_synth")
RX = os.path.join(REPO, "tests", "fixtures", "market_hourly_replay")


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


def t_of(m):
    return str(calendar.timegm((2026, 12, 22, 0, 0, 0)) + (int(m.group(1)) * 60 + int(m.group(2))) * 60 + 5 * 3600)


class HourlyParity(unittest.TestCase):
    maxDiff = 4000

    def setUp(self):
        self.tmp = scratch("market_hourly_parity")
        self.root = os.path.join(self.tmp, "in")
        subprocess.run([sys.executable, "-I", os.path.join(FX, "make_inputs.py"), self.root], check=True)
        self.prod_root = os.path.join(self.root, "prod_root")
        self.env = os.environ.get("OSA_PUBLIC_DATA")
        os.environ["OSA_PUBLIC_DATA"] = self.prod_root

    def tearDown(self):
        if self.env is None:
            os.environ.pop("OSA_PUBLIC_DATA", None)
        else:
            os.environ["OSA_PUBLIC_DATA"] = self.env

    def test_runs_byte_equal(self):
        with open(os.path.join(FX, "runs.json")) as f:
            runs = json.load(f)
        marks = os.path.join(self.prod_root, "market/hourly/marks/2026-12-22.json")
        for i, run in enumerate(runs):
            argv = [re.sub(r"\{t:(\d\d):(\d\d)\}", t_of, a.replace("{root}", self.root)) for a in run]
            o, e = io.StringIO(), io.StringIO()
            rc = cli.main(argv + ["--out", os.path.join(self.tmp, "out")], o, e)
            want = os.path.join(FX, "expected", "stdout", "%02d" % i)
            self.assertEqual(str(rc), read(want + ".rc").decode().strip(), "run %02d rc; stderr: %s" % (i, e.getvalue()))
            self.assertEqual(o.getvalue().replace(self.root, "{root}"), read(want + ".txt").decode(), "run %02d report" % i)
            wm = os.path.join(FX, "expected", "marks", "%02d.json" % i)
            self.assertEqual(os.path.exists(marks), os.path.exists(wm), "run %02d marks file" % i)
            if os.path.exists(wm):
                self.assertTrue(read(marks) == read(wm), "run %02d: the marks file differs" % i)
        st = os.path.join(FX, "expected", "status")
        self.assertEqual(sorted(os.listdir(os.path.join(self.prod_root, "market/status"))), sorted(os.listdir(st)))
        for n in os.listdir(st):
            got = read(os.path.join(self.prod_root, "market/status", n)).decode().replace(self.root, "{root}")
            self.assertEqual(got, read(os.path.join(st, n)).decode(), n)



class ReplayParity(unittest.TestCase):
    maxDiff = 4000

    def setUp(self):
        self.tmp = scratch("market_hourly_replay")
        self.prod_root, self.out = os.path.join(self.tmp, "prod_root"), os.path.join(self.tmp, "out")
        os.makedirs(self.prod_root)
        shutil.copytree(os.path.join(RX, "seed"), self.out)
        self.env = os.environ.get("OSA_PUBLIC_DATA")
        os.environ["OSA_PUBLIC_DATA"] = self.prod_root

    def tearDown(self):
        if self.env is None:
            os.environ.pop("OSA_PUBLIC_DATA", None)
        else:
            os.environ["OSA_PUBLIC_DATA"] = self.env

    def test_runs_byte_equal(self):
        with open(os.path.join(RX, "runs.json")) as f:
            runs = json.load(f)
        for i, run in enumerate(runs):
            o, e = io.StringIO(), io.StringIO()
            rc = cli.main(run + ["--recorded", os.path.join(RX, "recorded"), "--out", self.out], o, e)
            want = os.path.join(RX, "expected", "stdout", "%02d" % i)
            self.assertEqual(str(rc), read(want + ".rc").decode().strip(), "run %02d rc; stderr: %s" % (i, e.getvalue()))
            got = o.getvalue().replace(self.prod_root, "{prod_root}").replace(self.out, "{out}")
            self.assertEqual(got, read(want + ".txt").decode(), "run %02d report" % i)
        shutil.rmtree(os.path.join(self.prod_root, "var", "rate_limits"), ignore_errors=True)
        want = os.path.join(RX, "expected", "prod_root")
        self.assertEqual(files_under(self.prod_root), files_under(want))
        for rel in files_under(want):
            self.assertTrue(read(os.path.join(self.prod_root, rel)) == read(os.path.join(want, rel)), "differs: " + rel)


if __name__ == "__main__":
    unittest.main()
