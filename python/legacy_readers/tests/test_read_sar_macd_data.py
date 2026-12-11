#!/usr/bin/env python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Parity tests for python/legacy_readers/read_sar_macd_data.py against the C++
program cpp/read_sar_macd_data (cpp/bin/read_sar_macd_data).

  python3 -m unittest python.legacy_readers.tests.test_read_sar_macd_data
  python3 python/legacy_readers/tests/test_read_sar_macd_data.py

Every case runs the Python reader with the working directory set to
tests/data/read_sar_macd_data (so all paths in messages are relative) and
compares stdout, stderr and the exit code byte for byte with the golden
files in tests/golden/read_sar_macd_data, which were written by the C++
binary. When cpp/bin/read_sar_macd_data exists the same cases are also run
live against it; without the binary those tests are skipped.

The only text that is masked is the HTML "generated YYYY-MM-DD HH:MM" stamp
(the local time of the run).

To rewrite the golden files from the C++ binary:
  python3 python/legacy_readers/tests/test_read_sar_macd_data.py --regen
"""

import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
PY_DIR = os.path.dirname(HERE)
REPO = os.path.dirname(os.path.dirname(PY_DIR))
SCRIPT = os.path.join(PY_DIR, "read_sar_macd_data.py")
CPP_BIN = os.path.join(REPO, "cpp", "bin", "read_sar_macd_data")
DATA = os.path.join(HERE, "data", "read_sar_macd_data")
GOLDEN = os.path.join(HERE, "golden", "read_sar_macd_data")

R = "sar_macd_combined_report.txt"
CALLER = ["--html", "--html_title=SAR and MACD Descending All Buy to All Sell Signals",
          "--html_date= -- DATE", "--quote_link", "--sortby=buy"]
SORT_KEYS = ["ticker", "buy", "sell", "volume", "change", "close", "macd", "hist", "rsi", "adx", "score"]

# (name, args); paths are relative to DATA
CASES = [
    # the screener scripts' call, and the default outputs of the shipped report
    ("caller_html", CALLER + [R]),
    ("report_csv", [R]),
    ("report_text", ["--text", R]),
    ("report_fragment", ["--html_fragment", R]),
    ("report_html_default_title", ["--html", R]),
    ("report_buy_signals", ["--buy_signals", "--text", R]),
    ("report_sell_signals", ["--sell_signals", "--text", R]),
    ("report_buy_and_sell_signals", ["--sell_signals", "--buy_signals", R]),
    ("report_top5", ["--top=5", "--sortby=volume", "--text", R]),
    ("report_top0", ["--top=0", "--text", R]),
    ("report_top_negative", ["--top=-3", "--text", R]),
    ("report_top_text_value", ["--top=abc", "--text", R]),
    ("report_top_larger", ["--top=100000", "--sortby=sell", R]),
    ("report_buy_signals_html", ["--buy_signals", "--html", "--sortby=hist", R]),
    ("report_custom_quote_link", ["--html_fragment", "--quote_link=https://example.com/q?s=", "--top=3", R]),
    ("report_title_escape", ["--html", "--html_title=A&B <\"x\"> 'y'", "--html_date=\"'11/23/2026'\"", "--top=2", R]),
    ("report_report_twice", [R, R]),
    # trend bar folders
    ("trend_csv", ["trend"]),
    ("trend_text", ["--text", "trend"]),
    ("trend_html", ["--html", "--quote_link", "trend"]),
    ("trend_fragment", ["--html_fragment", "trend"]),
    ("trend_two_folders", ["--text", "trend", "trend2"]),
    ("trend_two_folders_csv", ["trend/", "trend2"]),
    ("trend_folder_twice", ["trend", "trend"]),
    ("trend_buy_signals", ["--buy_signals", "--text", "trend"]),
    ("trend_sell_signals", ["--sell_signals", "--html", "trend"]),
    ("trend_bad_header_file", ["trend/GGG_trend_20261106_160000.csv"]),
    ("trend_summary_file", ["trend/DDD_trend_summary_20261106_160000.csv"]),
    ("trend_no_bars_file", ["trend/EEE_trend_20261106_160000.csv"]),
    ("trend_quoted_file", ["--text", "trend/FFF_trend_20261104_093000.csv"]),
    ("trend_intraday_html", ["--html_fragment", "trend/BBB_forecast_bars_20261106_153000.csv"]),
    ("trend_one_bar_html", ["--html", "trend/JJJ_trend_20261106_160000.csv"]),
    ("trend_negative_zero", ["--text", "trend/HHH_trend_20261106_160000.csv"]),
    ("trend_negative_zero_csv", ["trend/HHH_trend_20261106_160000.csv"]),
    ("trend_bad_dates", ["--html_fragment", "trend/III_trend_20261106_160000.csv"]),
    ("trend_minimal_columns", ["--html_fragment", "trend/CCC_squeeze_forecast_bars_20261105_100000.csv"]),
    ("trend_file_and_folder", ["trend/AAA_trend_20261106_160000.csv", "trend"]),
    ("trend_older_file_named", ["--text", "trend/aaa_forecast_bars_20261101_120000.csv"]),
    ("trend_newer_manual", ["--text", "trend", "single/AAA_manual_20261201_000000.csv"]),
    ("single_no_pattern", ["--text", "single/zzz.csv", "single/yyy_data.csv", "single/yyy_other.csv"]),
    ("single_no_pattern_rev", ["--text", "single/yyy_other.csv", "single/yyy_data.csv"]),
    ("single_hidden_name", ["single/.hidden.csv"]),
    ("single_long_header", ["single/long_header.csv"]),
    ("single_empty", ["single/empty.txt"]),
    # CR only line ends, NUL bytes (C strings stop there), \f and \v around numbers, hex floats
    ("single_cr_only", ["single/cr_only.csv"]),
    ("single_nul_csv", ["single/nul_csv.csv"]),
    ("single_nul_text", ["--text", "single/nul_csv.csv"]),
    ("single_nul_fragment", ["--html_fragment", "single/nul_csv.csv"]),
    ("legacy_bytes_csv", ["legacy/legacy_bytes.txt"]),
    ("legacy_bytes_text", ["--text", "legacy/legacy_bytes.txt"]),
    ("legacy_bytes_html", ["--html", "--sortby=buy", "legacy/legacy_bytes.txt"]),
    ("verbose_files", ["--verbose", "--text", "single/zzz.csv", "trend/AAA_trend_20261106_160000.csv"]),
    ("debug_default", ["--debug", "trend/JJJ_trend_20261106_160000.csv"]),
    ("debug_level", ["--debug=3", "--verbose", "trend/JJJ_trend_20261106_160000.csv"]),
    ("debug_level_text", ["--debug=abc", "trend/JJJ_trend_20261106_160000.csv"]),
    ("debug_empty_value", ["--debug=", "trend/JJJ_trend_20261106_160000.csv"]),
    # legacy reports
    ("legacy_edge_csv", ["legacy/legacy_edge.txt"]),
    ("legacy_edge_text", ["--text", "legacy/legacy_edge.txt"]),
    ("legacy_edge_html", ["--html", "--sortby=close", "legacy/legacy_edge.txt"]),
    ("legacy_only_macd", ["--html_fragment", "legacy/legacy_only_macd.txt"]),
    ("legacy_none", ["legacy/legacy_none.txt"]),
    ("legacy_bad_only", ["legacy/legacy_bad_only.txt"]),
    ("legacy_none_and_good", ["--text", "legacy/legacy_none.txt", "legacy/legacy_only_macd.txt"]),
    ("legacy_replaced_by_trend", ["--text", "legacy/legacy_aaa.txt", "trend"]),
    ("legacy_two_reports", ["--text", "legacy/legacy_aaa.txt", "legacy/legacy_edge.txt"]),
    ("mixed_all", ["--text", "--sortby=change", R, "trend", "trend2", "legacy/legacy_edge.txt"]),
    ("mixed_all_html", ["--html", "--sortby=rsi", R, "trend", "legacy/legacy_edge.txt"]),
    # missing inputs and errors
    ("missing_file", ["no_such_file.txt"]),
    ("missing_and_good", ["--text", "no_such_file.txt", "legacy/legacy_only_macd.txt"]),
    ("no_inputs", []),
    ("no_inputs_with_switch", ["--text"]),
    ("empty_arg_only", [""]),
    ("empty_arg_and_file", ["", "--text", "legacy/legacy_only_macd.txt"]),
    # option parser
    ("help", ["--help"]),
    ("help_question", ["-?"]),
    ("help_dash_question", ["--?"]),
    ("help_after_file", [R, "--text", "--help"]),
    ("version", ["--version"]),
    ("version_ver", ["--ver"]),
    ("version_upper", ["--VERSION"]),
    ("unknown_switch", ["--bogus", R]),
    ("unknown_switch_value", ["--Bogus=1", R]),
    ("unknown_after_good", [R, "--text", "--nope"]),
    ("unknown_single_dash", ["-x", R]),
    ("lone_dash", ["-", R]),
    ("double_dash", ["--", R]),
    ("triple_dash_text", ["---text", R]),
    ("upper_switch", ["--TEXT", "--SORTBY=Buy", R]),
    ("sortby_missing", ["--sortby", R]),
    ("sortby_empty", ["--sortby=", R]),
    ("sortby_quotes_only", ["--sortby=\"\"", R]),
    ("sortby_unknown", ["--sortby=date", R]),
    ("html_title_missing", ["--html_title", R]),
    ("html_date_missing", ["--html_date=", R]),
    ("top_missing", ["--top", R]),
    ("format_last_wins", ["--html", "--text", R]),
    ("format_last_wins_csv", ["--text", "--html_fragment", "--top=1", R]),
]
for _k in SORT_KEYS:
    CASES.append(("sort_%s_report" % _k, ["--text", "--sortby=" + _k, R]))
    CASES.append(("sort_%s_report_reverse" % _k, ["--sortby=" + _k, "--reverse", R]))
    CASES.append(("sort_%s_mixed" % _k, ["--text", "--sortby=" + _k, "trend", "trend2", "legacy/legacy_edge.txt"]))
    CASES.append(("sort_%s_mixed_reverse_html" % _k, ["--html_fragment", "--reverse", "--sortby=" + _k,
                                                     "trend", "legacy/legacy_edge.txt"]))

# Cases that need a file system state git cannot keep (no read permission).
# They run in a temporary copy; the golden output only names relative paths.
PERM_CASES = [
    ("perm_unreadable_report", ["locked.txt"]),
    ("perm_unreadable_folder", ["--text", "lockeddir", "legacy_only_macd.txt"]),
]

GEN_RE = re.compile(rb"generated \d{4}-\d{2}-\d{2} \d{2}:\d{2}")


def mask(b):
    return GEN_RE.sub(b"generated YYYY-MM-DD HH:MM", b)


def run(cmd, args, cwd):
    env = dict(os.environ)
    env["LC_ALL"] = "C"
    p = subprocess.run(cmd + args, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env)
    return mask(p.stdout), mask(p.stderr), p.returncode


def run_python(args, cwd):
    return run([sys.executable, SCRIPT], args, cwd)


def run_cpp(args, cwd):
    return run([CPP_BIN], args, cwd)


def make_perm_dir():
    """Temporary folder with an unreadable file and an unreadable folder."""
    d = tempfile.mkdtemp(prefix="sar_macd_perm_")
    shutil.copy(os.path.join(DATA, "legacy", "legacy_only_macd.txt"), d)
    locked = os.path.join(d, "locked.txt")
    shutil.copy(os.path.join(DATA, "legacy", "legacy_only_macd.txt"), locked)
    os.chmod(locked, 0)
    ld = os.path.join(d, "lockeddir")
    os.mkdir(ld)
    shutil.copy(os.path.join(DATA, "trend", "JJJ_trend_20261106_160000.csv"), ld)
    os.chmod(ld, 0)
    return d


def remove_perm_dir(d):
    os.chmod(os.path.join(d, "lockeddir"), 0o755)
    os.chmod(os.path.join(d, "locked.txt"), 0o644)
    shutil.rmtree(d)


def perm_ok():
    return hasattr(os, "geteuid") and os.geteuid() != 0


def golden(name):
    with open(os.path.join(GOLDEN, name + ".stdout"), "rb") as f:
        o = f.read()
    with open(os.path.join(GOLDEN, name + ".stderr"), "rb") as f:
        e = f.read()
    with open(os.path.join(GOLDEN, name + ".rc"), "rb") as f:
        rc = int(f.read().strip())
    return mask(o), mask(e), rc


def regen():
    if not os.path.exists(CPP_BIN):
        sys.exit("No C++ binary at " + CPP_BIN)
    os.makedirs(GOLDEN, exist_ok=True)

    def save(name, res):
        o, e, rc = res
        with open(os.path.join(GOLDEN, name + ".stdout"), "wb") as f:
            f.write(o)
        with open(os.path.join(GOLDEN, name + ".stderr"), "wb") as f:
            f.write(e)
        with open(os.path.join(GOLDEN, name + ".rc"), "w") as f:
            f.write("%d\n" % rc)

    for name, args in CASES:
        save(name, run_cpp(args, DATA))
    if perm_ok():
        d = make_perm_dir()
        try:
            for name, args in PERM_CASES:
                save(name, run_cpp(args, d))
        finally:
            remove_perm_dir(d)
    print("wrote %d golden cases to %s" % (len(CASES) + len(PERM_CASES), GOLDEN))


class TestGolden(unittest.TestCase):
    """Python output against the golden files written by the C++ binary."""

    def check(self, name, got):
        want = golden(name)
        self.assertEqual(got[2], want[2], name + ": exit code")
        self.assertEqual(got[1], want[1], name + ": stderr")
        self.assertEqual(got[0], want[0], name + ": stdout")

    def test_cases(self):
        for name, args in CASES:
            with self.subTest(case=name):
                self.check(name, run_python(args, DATA))

    @unittest.skipUnless(perm_ok(), "needs a non root user for unreadable files")
    def test_perm_cases(self):
        d = make_perm_dir()
        try:
            for name, args in PERM_CASES:
                with self.subTest(case=name):
                    self.check(name, run_python(args, d))
        finally:
            remove_perm_dir(d)

    def test_golden_complete(self):
        for name, _ in CASES + PERM_CASES:
            for ext in (".stdout", ".stderr", ".rc"):
                self.assertTrue(os.path.exists(os.path.join(GOLDEN, name + ext)), name + ext)


@unittest.skipUnless(os.path.exists(CPP_BIN), "C++ binary cpp/bin/read_sar_macd_data not built")
class TestLive(unittest.TestCase):
    """Python output against the C++ binary, run now on the same inputs."""

    def check(self, name, args, cwd):
        p = run_python(args, cwd)
        c = run_cpp(args, cwd)
        self.assertEqual(p[2], c[2], name + ": exit code")
        self.assertEqual(p[1], c[1], name + ": stderr")
        self.assertEqual(p[0], c[0], name + ": stdout")

    def test_cases(self):
        for name, args in CASES:
            with self.subTest(case=name):
                self.check(name, args, DATA)

    @unittest.skipUnless(perm_ok(), "needs a non root user for unreadable files")
    def test_perm_cases(self):
        d = make_perm_dir()
        try:
            for name, args in PERM_CASES:
                with self.subTest(case=name):
                    self.check(name, args, d)
        finally:
            remove_perm_dir(d)

    def test_shipped_report_in_cpp_folder(self):
        # The shipped copy next to the C++ source, as the screener scripts read it
        src = os.path.join(REPO, "cpp", "read_sar_macd_data")
        self.check("cpp_folder_report", CALLER + [R], src)


class TestUnits(unittest.TestCase):
    """Small checks of helpers whose C behaviour is easy to get wrong."""

    @classmethod
    def setUpClass(cls):
        import importlib.util
        spec = importlib.util.spec_from_file_location("read_sar_macd_data_mod", SCRIPT)
        cls.m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.m)

    def test_number(self):
        n = self.m.number
        self.assertEqual(n(" 1.5 "), 1.5)
        self.assertEqual(n("0x10"), 16.0)
        self.assertEqual(n("1e3"), 1000.0)
        self.assertEqual(n(".5"), 0.5)
        self.assertEqual(n("5."), 5.0)
        for bad in ("", "  ", "abc", "1e", "1,5", "nan", "inf", "-infinity", "1e999", "1 2", "0x"):
            self.assertIsNone(n(bad), bad)

    def test_fixed(self):
        f = self.m.fixed
        self.assertEqual(f(-0.001, 2), "0.00")
        self.assertEqual(f(-0.00001, 4), "-0.0000")   # only -0, -0.0 and -0.00 are cleaned
        self.assertEqual(f(-0.001, 2, 0, 1), "+0.00")
        self.assertEqual(f(1234567.891, 2, 1), "1,234,567.89")
        self.assertEqual(f(-1234.5, 0, 1), "-1,234")
        self.assertEqual(f(2.5, 0), "2")

    def test_day_number(self):
        d = self.m.day_number
        self.assertEqual(d("1970-01-01"), 0)
        self.assertEqual(d("07/29/2022"), d("2022-07-29"))
        self.assertEqual(d("2026-13-01"), -1)
        self.assertEqual(d("garbage"), -1)

    def test_parse_bar_file_name(self):
        p = self.m.parse_bar_file_name
        self.assertEqual(p("abc_trend_20261106_160000.csv"), ("ABC", "20261106_160000"))
        self.assertIsNone(p("KKK_20261106_160000.csv"))
        self.assertIsNone(p("_x_20261106_160000.csv"))
        self.assertIsNone(p("A_b_20261106_160000.CSV"))


if __name__ == "__main__":
    if "--regen" in sys.argv:
        regen()
    else:
        unittest.main()
