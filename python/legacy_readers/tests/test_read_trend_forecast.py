#!/usr/bin/env python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""Tests for python/legacy_readers/read_trend_forecast.py, the Python twin of
cpp/read_trend_forecast/read_trend_forecast.cpp.

Each case runs the program on a fresh temporary copy of
cpp/read_trend_forecast/testdata (daily/, intraday/, edge/ plus a few extra
inputs made here) and compares stdout, stderr, the exit code and every file
in the copy afterwards (names, modes, bytes), like testdata/run_parity.sh.

  - Golden outputs of the C++ program are in golden/read_trend_forecast/
    and are compared offline, without the C++ binary.
  - When cpp/bin/read_trend_forecast exists, the C++ is also run live.

Regenerate the golden outputs from the C++ binary (only after a deliberate
change to the C++ program):
  READ_TREND_FORECAST_REGEN=1 python3 -m unittest python.legacy_readers.tests.test_read_trend_forecast
"""

import hashlib
import os
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, "..", "..", ".."))
PROGRAM = os.path.join(HERE, "..", "read_trend_forecast.py")
TESTDATA = os.path.join(REPO, "cpp", "read_trend_forecast", "testdata")
CPP_BINARY = os.path.join(REPO, "cpp", "bin", "read_trend_forecast")
GOLDEN = os.path.join(HERE, "golden", "read_trend_forecast")

# The 51 cases of testdata/run_parity.sh: "inputs|arguments"
PARITY_CASES = [
    "daily|",
    "daily intraday|",
    "edge|",
    "daily intraday edge|",
    "daily intraday edge|--csv",
    "daily intraday edge|--csv --all",
    "daily intraday edge|--all",
    "edge|--sortby=Ticker --ascending --all",
    "edge|--sortby=Ticker --all",
    "edge|--sortby=Close --top=3",
    "edge|--sortby=Close --ascending --csv --all",
    "edge|--sortby=Reason --csv",
    "edge|--sortby=No_Such_Column --all",
    "edge|--sortby=Bullish_Score --ascending",
    "daily|--sortby=Short_Percent_Of_Float --top=4",
    "daily|--top=0",
    "daily|--top=-2",
    "daily|--top=abc",
    "daily|--top=100 --csv",
    "daily|--html",
    "daily intraday|--html --outdir=out",
    "daily intraday|--html --outdir=out/a/b/c",
    "edge|--html",
    "edge|--html --outdir=out",
    "daily intraday edge|--html_latest",
    "daily intraday edge|--html_latest=latest.html --table_url=../trend_table.html --outdir=site/data",
    "daily intraday edge|--html --html_latest --csv",
    "edge|--html_latest '--table_url=a&b<c>\"d'",
    "daily|--verbose",
    "daily|--debug=3 --verbose --csv",
    "data/daily/squeeze_trend_forecast_summary_20261029_112742.csv|",
    "data/daily/squeeze_trend_forecast_summary_20261029_112742.csv "
    "data/daily/squeeze_trend_forecast_summary_20261029_112742.csv daily|--csv",
    "data/edge/squeeze_trend_forecast_summary_2026102_000000.csv|",
    "data/edge/squeeze_trend_forecast_summary_2026102_000000.csv daily|",
    "no_such_folder|",
    "no_such_folder daily|",
    "empty|",
    "|",
    "daily|--help",
    "daily|-?",
    "daily|--version",
    "daily|--ver",
    "daily|-x",
    "daily|--bogus",
    "daily|--HTML --outdir=out",
    "daily|---csv",
    "daily|--sortby",
    "daily|--sortby=",
    "daily|--outdir",
    "daily|--table_url=\"quoted\"",
    "daily|--sortby= Ticker  --csv",
]

# Extra cases on inputs made by make_extra() below: a folder given through a
# symbolic link, odd numbers (hex, inf, overflow, NUL bytes, \v), a catalyst
# CSV with odd rows, outputs that cannot be written, a summary file given
# through a symbolic link, a non UTF-8 byte.
EXTRA_CASES = [
    "link_daily|",
    "link_daily|--html --outdir=out",
    "link_daily daily|--csv",
    "odd|",
    "odd|--csv --all",
    "odd|--html",
    "odd|--html_latest --sortby=Close --ascending",
    "odd|--sortby=Close --all",
    "odd|--sortby=Ticker --ascending --all --csv",
    "odd|--sortby=Generated --all --top=2147483649",
    "data/link_summary.csv|",
    "data/odd/squeeze_trend_forecast_summary_20261101_120000.csv data/odd|--all",
    "daily|--html --outdir=data/daily/AAPL_gamma_20261029_112742.png",
    "daily|--html_latest=no_such_dir/x.html",
    "daily|--html_latest=/x.html --outdir=data/empty",
    "daily|- --csv",
    "daily|--csv=1 --all=yes --debug",
    "daily|--sortby='Close' --top=\" 3 \"",
    "daily|--HELP",
    "daily|--=x",
    "daily|-- --csv",
    "data/empty/|",
]

ALL_CASES = [("parity%02d" % (i + 1), c) for i, c in enumerate(PARITY_CASES)] + \
            [("extra%02d" % (i + 1), c) for i, c in enumerate(EXTRA_CASES)]

ODD_HEADER = ("Ticker,Generated,Close,Bullish_Score,Squeeze_Final_Action,Trend,Trend_Age_Bars,Sell_Target_1,"
              "Buy_Target_1,Stop,Call_Wall,Put_Wall,Options_Bias,Gamma_Squeeze_Risk,Short_Squeeze_Risk,As_Of,"
              "Expected_Remaining_Bars,Short_Percent_Of_Float,Days_To_Cover,Implied_Move,Put_Call_Volume_Ratio,"
              "ADX_14,RSI_14,Score_Votes,Reason\n").encode()

ODD_ROWS = [
    b"HEXA,2026-11-01 12:00,0x1.8p3,0x40,BUY,Bullish,0x10,0x20,0x8,-0x1p99999,7,1e999,Bullish,Low,Low,x,inf,"
    b"0x1p-1074,  12 ,\x0b 5,-0,nan,NAN(123),INFINITY,r1\n",
    b"INFS,2026-11-01 12:00,inf,inf,SELL,Bearish,-inf,inf,-inf,1e400,-1e400,nan,Neutral,High,Moderate,y,"
    b"-inf,-INF,+inf,1e-400,4e-320,1.5e,1e+,.5,r2\n",
    b"NULS,2026-11-01 12:00,1\x00junk,5\x00,HOLD,Neu\x00tral,3,4.5.6,1_000,0x,\t9\t,\r,,,,\x00,"
    b"1.,.,+.5e-3,-.0e0,0X1P4,  -0x.8 ,-0,-0.0,r3\n",
    b"neg0,2026-11-01 12:00,-0.0,-0.0004,SHORT SELL,Bullish,-0.5,-0.004,0.004,-0.0,1e308,-1e308,a,b,c,z,"
    b"2.5,3.5,0.125,1e22,1e-7,2.675,1.005,0.05,r4\n",
    b"lower,2026-11-01 12:00,123456789012345678901234567890,-1234567.891,BUY,,,,,,,,,,,,,,,,,,,,"
    b"\xe9\xff\n",
    b"LOWER,2026-11-01 11:00,99,99,BUY\n",
    b"Lower,2026-11-01 12:00,98,98,BUY\n",
    b"ZERO,2026-11-01 12:00,0,50,BUY,,,10,0,,,,,,,,,,,,,,,,r6\n",
]

ODD_CATALYSTS = (b"Timestamp,Type,Tags,Detail,URL\n"
                 + b"".join(b"t%d,news,a&b,d<%d>,http://x/?a=1&b=%d\n" % (i, i, i) for i in range(12))
                 + b"t12,odd,\"q\"\"t\",\"line\nbreak\",HTTPS://upper\n"
                 + b"t13,short\n"
                 + b"\n\n"
                 + b"t14,ftp,,d,ftp://x\n")


def make_extra(data):
    """Extra inputs next to the copied testdata, in the data/ folder."""
    os.symlink("daily", os.path.join(data, "link_daily"))
    odd = os.path.join(data, "odd")
    os.mkdir(odd)
    stamp = "20261101_120000"
    with open(os.path.join(odd, "squeeze_trend_forecast_summary_%s.csv" % stamp), "wb") as f:
        f.write(ODD_HEADER + b"".join(ODD_ROWS))
    with open(os.path.join(odd, "squeeze_trend_forecast_summary_20261101_110000.csv"), "wb") as f:
        f.write(b"\xef\xbb\xbfTicker,Generated,Bullish_Score\r\nhexa,2026-11-02,1\r\n\"\",x,2\r\n")
    with open(os.path.join(odd, "HEXA_catalysts_%s.csv" % stamp), "wb") as f:
        f.write(ODD_CATALYSTS)
    with open(os.path.join(odd, "HEXA_gamma_%s.png" % stamp), "wb") as f:
        f.write(b"\x89PNG\r\n\x1a\nfake")
    os.mkdir(os.path.join(odd, "INFS_squeeze_forecast_%s.png" % stamp))   # a folder, not a chart
    os.symlink("no_such_target.png", os.path.join(odd, "ZERO_gamma_%s.png" % stamp))
    os.symlink("daily/squeeze_trend_forecast_summary_20261029_112813.csv", os.path.join(data, "link_summary.csv"))


def build_run(work):
    """A fresh copy of the test data, like run_case() in run_parity.sh."""
    run = os.path.join(work, "run")
    if os.path.lexists(run):
        shutil.rmtree(run)
    data = os.path.join(run, "data")
    os.makedirs(os.path.join(data, "empty"))
    for name in ("daily", "intraday", "edge"):
        shutil.copytree(os.path.join(TESTDATA, name), os.path.join(data, name), symlinks=True)
    make_extra(data)
    return run


def case_argv(case):
    inputs, args = case.split("|", 1)
    argv = shlex.split(args)
    for i in inputs.split():
        if i.startswith("data/") or i == "no_such_folder":
            argv.append(i)
        else:
            argv.append("data/" + i)
    return argv


def snapshot(run):
    """Every entry under run: 'type mode path' lines and file contents."""
    tree, files = [], {}
    for top, dirs, names in os.walk(run):
        for name in dirs + names:
            full = os.path.join(top, name)
            rel = "./" + os.path.relpath(full, run)
            st = os.lstat(full)
            kind = "d" if stat.S_ISDIR(st.st_mode) else ("l" if stat.S_ISLNK(st.st_mode) else "f")
            tree.append("%s %o %s" % (kind, stat.S_IMODE(st.st_mode), rel))
            if kind == "f":
                with open(full, "rb") as f:
                    files[rel] = f.read()
    tree.append("d %o ." % stat.S_IMODE(os.lstat(run).st_mode))
    return sorted(tree), files


def run_case(command, case, work):
    run = build_run(work)
    base_tree, base_files = snapshot(run)
    proc = subprocess.run(command + case_argv(case), cwd=run, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          preexec_fn=lambda: os.umask(0o022), timeout=120)
    tree, files = snapshot(run)
    written = {p: b for p, b in files.items() if base_files.get(p) != b}
    sums = "".join("%s  %s\n" % (hashlib.md5(files[p]).hexdigest(), p) for p in sorted(files))
    return {"stdout": proc.stdout, "stderr": proc.stderr, "status": b"%d\n" % proc.returncode,
            "tree": ("\n".join(tree) + "\n").encode(), "sums": sums.encode(), "written": written}


def python_command():
    return [sys.executable, os.path.abspath(PROGRAM)]


def save_golden(name, result):
    d = os.path.join(GOLDEN, name)
    if os.path.lexists(d):
        shutil.rmtree(d)
    os.makedirs(d)
    for key in ("stdout", "stderr", "status", "tree", "sums"):
        with open(os.path.join(d, key), "wb") as f:
            f.write(result[key])
    for rel, data in result["written"].items():
        path = os.path.join(d, "files", rel[2:])
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(data)


def load_golden(name):
    d = os.path.join(GOLDEN, name)
    result = {}
    for key in ("stdout", "stderr", "status", "tree", "sums"):
        with open(os.path.join(d, key), "rb") as f:
            result[key] = f.read()
    written = {}
    files = os.path.join(d, "files")
    for top, _, names in os.walk(files):
        for n in names:
            full = os.path.join(top, n)
            with open(full, "rb") as f:
                written["./" + os.path.relpath(full, files)] = f.read()
    result["written"] = written
    return result


class TestReadTrendForecast(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.work = tempfile.mkdtemp(prefix="read_trend_forecast_test_")
        if os.environ.get("READ_TREND_FORECAST_REGEN"):
            if not os.access(CPP_BINARY, os.X_OK):
                raise unittest.SkipTest("no C++ binary to regenerate the golden outputs from")
            for name, case in ALL_CASES:
                save_golden(name, run_case([CPP_BINARY], case, cls.work))

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.work, ignore_errors=True)

    def check(self, got, want, case):
        for key in ("status", "stdout", "stderr", "tree", "sums"):
            self.assertEqual(got[key], want[key], "%s differs for case [%s]" % (key, case))
        self.assertEqual(sorted(got["written"]), sorted(want["written"]), "written files differ for [%s]" % case)
        for rel in want["written"]:
            self.assertEqual(got["written"][rel], want["written"][rel], "%s differs for [%s]" % (rel, case))

    def test_golden(self):
        """The Python program against the stored C++ outputs."""
        self.assertTrue(os.path.isdir(GOLDEN), "golden outputs missing: " + GOLDEN)
        for name, case in ALL_CASES:
            with self.subTest(case=name):
                self.check(run_case(python_command(), case, self.work), load_golden(name), case)

    @unittest.skipUnless(os.access(CPP_BINARY, os.X_OK), "C++ binary cpp/bin/read_trend_forecast not built")
    def test_live(self):
        """The Python program against the C++ binary, run now."""
        for name, case in ALL_CASES:
            with self.subTest(case=name):
                self.check(run_case(python_command(), case, self.work), run_case([CPP_BINARY], case, self.work), case)

    def test_golden_covers_every_case(self):
        names = sorted(n for n in os.listdir(GOLDEN)) if os.path.isdir(GOLDEN) else []
        self.assertEqual(names, sorted(n for n, _ in ALL_CASES))
        self.assertEqual(len(PARITY_CASES), 51)

    def test_program_is_executable_script(self):
        with open(PROGRAM, "rb") as f:
            self.assertEqual(f.readline(), b"#!/usr/bin/env python3\n")
        self.assertTrue(os.access(PROGRAM, os.X_OK))

    def test_number_parsing(self):
        sys.path.insert(0, os.path.dirname(os.path.abspath(PROGRAM)))
        try:
            import read_trend_forecast as rtf
        finally:
            sys.path.pop(0)
        self.assertEqual(rtf.number(" 1.5 "), 1.5)
        self.assertEqual(rtf.number("0x10"), 16.0)
        self.assertEqual(rtf.number("\x0b 2"), 2.0)
        self.assertIsNone(rtf.number("2\x0b"))
        self.assertIsNone(rtf.number("nan"))
        self.assertIsNone(rtf.number("1_000"))
        self.assertIsNone(rtf.number("1e"))
        self.assertEqual(rtf.number("3\x00x"), 3.0)
        self.assertEqual(rtf.number("-INFINITY"), float("-inf"))
        self.assertEqual(rtf.fixed(1234567.891, 2, 1), "1,234,567.89")
        self.assertEqual(rtf.fixed(-0.0, 1, 0, 1), "-0.0")
        self.assertEqual(rtf.to_int("2147483649"), -2147483647)
        self.assertEqual(rtf.to_int(" -12abc"), -12)


if __name__ == "__main__":
    unittest.main()
