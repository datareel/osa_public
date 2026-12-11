#!/usr/bin/env python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""Parity tests: python/legacy_readers/read_finviz_stocks_list.py against
the C++ cpp/bin/read_finviz_stocks_list.

Every case runs the Python reader in a scratch copy of
golden/read_finviz_stocks_list/inputs (fixed file times, so --latest is
deterministic) and compares stdout, stderr and the exit code, byte for
byte, with the golden output recorded from the C++ binary. When the C++
binary is built, each case is also compared live against it.

Run:    python3 -m unittest python/legacy_readers/tests/test_read_finviz_stocks_list.py
Regen:  python3 python/legacy_readers/tests/test_read_finviz_stocks_list.py --regen
        (rewrites the golden files from the C++ binary)
"""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
GOLDEN = os.path.join(HERE, "golden", "read_finviz_stocks_list")
INPUTS = os.path.join(GOLDEN, "inputs")
PY_PROG = os.path.join(os.path.dirname(HERE), "read_finviz_stocks_list.py")
REPO = os.path.dirname(os.path.dirname(os.path.dirname(HERE)))
CPP_PROG = os.path.join(REPO, "cpp", "bin", "read_finviz_stocks_list")
RUN_TESTS = os.path.join(REPO, "cpp", "read_finviz_stocks_list", "examples", "run_tests.sh")

# File times for the --latest data directory, seconds since the epoch
T0 = 1793000000
MTIMES = {
    "finvizelite_overview_stock_table_2026-11-01.csv": T0,
    "finvizfinance_overview_stock_table_2026-11-02.csv": T0 + 200,
    "finvizelite_overview_stock_table_2026-11-03.csv": T0 + 100,
    # Same time: the greater name (finvizfinance_) wins
    "finvizelite_technical_stock_table_2026-11-01.csv": T0 + 50,
    "finvizfinance_technical_stock_table_2026-11-01.csv": T0 + 50,
    "finvizelite_ownership_stock_table_2026-11-01.csv.bak": T0 + 900,
    ".finvizelite_ownership_stock_table_2026-11-01.csv.tmp": T0 + 900,
}


def make_sandbox():
    """A scratch copy of the inputs, laid out like the run_tests.sh tree."""
    root = tempfile.mkdtemp(prefix="finviz_parity_")
    box = os.path.join(root, "box")
    shutil.copytree(INPUTS, box)
    latest = os.path.join(box, "in", "latest")
    os.makedirs(os.path.join(latest, "finvizelite_valuation_stock_table_dir.csv"), exist_ok=True)
    for name, t in MTIMES.items():
        p = os.path.join(latest, name)
        if os.path.exists(p):
            os.utime(p, (t, t))
    # Default data directories used by --latest without --data_dir
    shutil.copytree(latest, os.path.join(box, "osavar", "stock_market_data"))
    shutil.copytree(latest, os.path.join(box, "home", "osa_data", "proc", "stock_market_data"))
    for d in ("osavar", "home"):
        for dirpath, _, files in os.walk(os.path.join(box, d)):
            for f in files:
                if f in MTIMES:
                    os.utime(os.path.join(dirpath, f), (MTIMES[f], MTIMES[f]))
    return root, box


# --------------------------------------------------------------
# Cases: name -> (args, env, cwd relative to the sandbox)
# --------------------------------------------------------------
TABLES = ["overview", "valuation", "financial", "ownership", "performance", "technical"]
LEGACY = "finviz_stocks_list_example.csv"
LEGACY_FF = "finvizfinance_stocks_list_example.csv"
TIES = "in/ties_overview.csv"
DATE = " -- 2026-11-23 16:30"


def build_cases():
    cases = {}

    def add(name, args, env=None, cwd="."):
        assert name not in cases, name
        assert re.match(r"^[A-Za-z0-9_.-]+$", name), name
        cases[name] = (list(args), dict(env or {}), cwd)

    # Help, version and command line errors
    add("help", ["--help"])
    add("help_dash_q", ["-?"])
    add("help_dash_q_file", ["-?", LEGACY])
    add("help_ddq", ["--?"])
    add("help_triple_dash", ["---help"])
    add("help_upper", ["--HELP"])
    add("help_after_file", [LEGACY, "--help"])
    add("version", ["--version"])
    add("version_ver", ["--ver"])
    add("version_with_eq", ["--version=1"])
    add("no_args", [])
    add("no_files_with_args", ["--csv", "--verbose"])
    add("no_files_debug", ["--debug=2"])
    add("single_dash_switch", ["-x", LEGACY])
    add("unknown_switch", ["--bogus", LEGACY])
    add("unknown_switch_upper", ["--Bogus-Switch=3", LEGACY])
    add("bare_double_dash", ["--", LEGACY])
    add("eq_only_switch", ["--=x", LEGACY])
    add("empty_arg_skipped", ["", LEGACY])
    add("dash_file", ["-"])
    add("missing_file", ["in/no_such_file.csv"])
    add("directory_file", ["in"])
    add("missing_second_file", [LEGACY, "in/nope.csv"])

    # Odd files
    for f in ("empty", "blank_only", "header_only", "no_ticker", "no_newline", "custom",
              "export_suffix", "export_nomag", "finvizelite_technical_extra"):
        add("file_" + f, ["in/%s.csv" % f])
        add("file_%s_csv" % f, ["--csv", "in/%s.csv" % f])
        add("file_%s_list" % f, ["--list_columns", "in/%s.csv" % f])
    add("custom_sort_auto", ["--sortby=foo_bar", "in/custom.csv"])
    add("custom_sort_auto_desc", ["--sortby=foo_bar", "--descending", "in/custom.csv"])
    add("custom_sort_auto_pct", ["--sortby=baz_", "--descending", "--csv", "in/custom.csv"])
    add("custom_html", ["--html", "in/custom.csv"])
    add("custom_top", ["--top=2", "--top_by=foo_bar", "in/custom.csv"])
    add("custom_top_change_missing", ["--top10", "in/custom.csv"])
    add("custom_table_warning", ["--table=overview", "in/custom.csv"])

    # Every example table from every source, every output form
    for t in TABLES:
        for src in ("finvizfinance", "finvizelite", "elite_export"):
            f = "ex/%s_%s.csv" % (src, t)
            base = "%s_%s" % (src, t)
            add(base, [f])
            add(base + "_csv", ["--csv", f])
            add(base + "_html", ["--html", f])
            add(base + "_list", ["--list_columns", f])
            add(base + "_top1", ["--top=1", f])
            add(base + "_desc_price", ["--sortby=price", "--descending", f])
        add("table_ok_" + t, ["--table=" + t, "ex/finvizfinance_%s.csv" % t])
        add("table_mismatch_" + t, ["--table=" + t, LEGACY])
        for src in ("auto", "finvizfinance", "elite", "elite_export", "finviz"):
            add("source_%s_%s" % (src, t), ["--csv", "--source=" + src, "ex/elite_export_%s.csv" % t])

    # Legacy overview files
    for f, n in ((LEGACY, "legacy"), (LEGACY_FF, "legacyff"), (TIES, "ties"),
                 ("ex/elite_export_overview.csv", "eeover"), ("ex/finvizelite_overview.csv", "feover")):
        add(n, [f])
        add(n + "_csv", ["--csv", f])
        add(n + "_html", ["--html", f])
        add(n + "_html_link", ["--html", "--quote_link", f])
        add(n + "_list", ["--list_columns", f])
        # The screener scripts: automate/top10_screener.sh, automate/highrisk_screener.sh
        add(n + "_top10", ["--top10", f])
        add(n + "_highrisk_csv", ["--top10", "--sortby=change", "--lower_price=10", "--upper_volume=5M", f])
        add(n + "_top10_html", ["--top10", "--html", "--html_title=OSA", "--quote_link", "--html_date=" + DATE, f])
        add(n + "_highrisk_html", ["--top10", "--lower_price=10", "--upper_volume=5M", "--html",
                                   "--html_title=OSA High Risk", "--quote_link", "--html_date=" + DATE, f])
        add(n + "_top10_csvout", ["--top10", "--csv", f])
        for key in ("ticker", "volume", "change", "price", "cap", "pe", "company", "sector",
                    "industry", "country", "market_cap", "notes", "score"):
            add("%s_sort_%s" % (n, key), ["--sortby=" + key, f])
            add("%s_sort_%s_desc" % (n, key), ["--sortby=" + key, "--descending", f])
        for ch in ("5", "-5", "0", "-0.05", "abc", "1e1", "nan", "-inf", "0x2"):
            add("%s_change_%s" % (n, ch.replace(".", "p")), ["--change=" + ch, f])

    # Ties and unusual values
    add("ties_top3_price", ["--top=3", "--top_by=price", TIES])
    add("ties_top30", ["--top=30", TIES])
    add("ties_top_volume_html", ["--top=5", "--top_by=volume", "--html", TIES])
    add("ties_top_company", ["--top=5", "--top_by=company", TIES])
    add("ties_top_company_html", ["--top=5", "--top_by=company", "--html", "--html_title=T", TIES])
    add("ties_top_notes", ["--top=5", "--top_by=notes", TIES])
    add("ties_top_score_csv", ["--top=4", "--top_by=score", "--csv", TIES])
    add("ties_columns", ["--columns=notes,score,price,cap,volume", TIES])
    add("ties_columns_csv", ["--csv", "--columns=company,notes,score,price,cap,volume,pe", TIES])
    add("ties_verbose_filters", ["--verbose", "--min=volume:1M", "--max=price:10", TIES])
    add("ties_debug", ["--debug", "--debug=7", TIES])
    add("ties_debug_abc", ["--debug=abc", "--verbose", TIES])
    add("ties_source_elite", ["--source=elite", "--csv", TIES])
    add("ties_source_ff", ["--source=finvizfinance", "--csv", TIES])
    add("ties_source_ee", ["--source=elite_export", "--csv", TIES])

    # Joins
    add("join_run_tests", ["--csv", "--columns=company,rsi,short_float", "elite_export_overview.csv",
                           "finvizelite_technical.csv", "finvizfinance_ownership.csv"], cwd="ex")
    add("join_extra", ["ex/finvizfinance_overview.csv", "in/finvizelite_technical_extra.csv"])
    add("join_extra_csv", ["--csv", "ex/finvizfinance_overview.csv", "in/finvizelite_technical_extra.csv", TIES])
    add("join_extra_sort_rsi", ["--sortby=rsi", "--descending", "in/finvizelite_technical_extra.csv",
                                "ex/finvizelite_technical.csv"])
    add("join_same_twice", [LEGACY, LEGACY])
    add("join_all_tables", ["--csv"] + ["ex/finvizelite_%s.csv" % t for t in TABLES])
    add("join_all_tables_list", ["--list_columns"] + ["ex/elite_export_%s.csv" % t for t in TABLES])
    add("join_table_all", ["--table=all"] + ["ex/finvizfinance_%s.csv" % t for t in TABLES])
    add("join_table_all_wrongorder", ["--table=all"] + ["ex/finvizfinance_%s.csv" % t for t in reversed(TABLES)])
    add("join_table_count_mismatch", ["--table=overview,technical", "ex/finvizfinance_overview.csv",
                                      "ex/finvizfinance_ownership.csv", "ex/finvizfinance_technical.csv"])
    add("join_html_top", ["--top=1", "--top_by=rsi", "--html", "ex/finvizfinance_overview.csv",
                          "ex/finvizfinance_technical.csv"])

    # --table / --source switches
    add("table_empty", ["--table=", LEGACY])
    add("table_noeq", ["--table", LEGACY])
    add("table_bogus", ["--table=bogus", LEGACY])
    add("table_comma_only", ["--table=,", LEGACY])
    add("tables_alias", ["--tables=Overview", LEGACY])
    add("table_spaces", ["--table= overview , technical ", "ex/finvizfinance_overview.csv",
                         "ex/finvizfinance_technical.csv"])
    add("source_bogus", ["--source=bogus", LEGACY])
    add("source_empty", ["--source", LEGACY])
    add("source_upper", ["--source=FINVIZ", "--csv", LEGACY])

    # --latest
    add("latest_no_table", ["--latest", "--data_dir=in/latest"])
    add("latest_overview", ["--latest", "--table=overview", "--data_dir=in/latest"])
    add("latest_technical_tie", ["--latest", "--table=technical", "--data_dir=in/latest", "--columns=rsi"])
    add("latest_two", ["--latest", "--table=overview,technical", "--data_dir=in/latest", "--csv"])
    add("latest_valuation_none", ["--latest", "--table=valuation", "--data_dir=in/latest"])
    add("latest_ownership_none", ["--latest", "--table=ownership", "--data_dir=in/latest"])
    add("latest_all", ["--latest", "--table=all", "--data_dir=in/latest"])
    add("latest_bad_dir", ["--latest", "--table=overview", "--data_dir=in/nodir"])
    add("latest_file_as_dir", ["--latest", "--table=overview", "--data_dir=" + LEGACY])
    add("latest_trailing_slash", ["--latest", "--table=overview", "--data_dir=in/latest/"])
    add("latest_plus_file", ["--latest", "--table=technical", "--data_dir=in/latest", "ex/finvizfinance_overview.csv"])
    add("data_dir_empty", ["--data_dir=", "--latest", "--table=overview"])
    add("latest_env_osavar", ["--latest", "--table=overview"], env={"OSAvar": "osavar"})
    add("latest_env_home_proc", ["--latest", "--table=overview"], env={"HOME": "home"})
    add("latest_env_home_none", ["--latest", "--table=overview"], env={"HOME": "nohome"})
    add("latest_env_osadata", ["--latest", "--table=technical"], env={"OSAdata": "home/osa_data"})
    add("latest_env_osaproc_missing", ["--latest", "--table=overview"],
        env={"OSAdata": "home/osa_data", "OSAproc": "procx"})
    add("latest_env_osaproc", ["--latest", "--table=overview"], env={"OSAproc": "home/osa_data/proc"})
    add("latest_env_nothing", ["--latest", "--table=overview"])

    # --sortby / --descending / --columns
    add("sortby_empty", ["--sortby=", LEGACY])
    add("sortby_missing", ["--sortby=rsi", LEGACY])
    add("sortby_alias", ["--sortby=Market Cap", "--descending", LEGACY])
    add("sortby_upper", ["--sortby=PRICE", LEGACY])
    add("sortby_label_alias", ["--sortby=Change %", LEGACY_FF])
    add("descending_default_ticker", ["--descending", LEGACY])
    add("columns_empty", ["--columns=", LEGACY])
    add("columns_commas", ["--columns=,,", LEGACY])
    add("columns_missing", ["--columns=price,rsi", LEGACY])
    add("columns_ticker_dup", ["--columns=ticker,price,price,cap", LEGACY])
    add("columns_html", ["--html", "--columns=company,price", LEGACY])
    add("columns_sortby_not_listed", ["--columns=company", "--sortby=volume", LEGACY])

    # --min / --max
    add("min_rsi", ["--min=rsi:50", "--columns=rsi,sma50,atr", "ex/finvizfinance_technical.csv"])
    add("min_eq_sep", ["--min=volume=1M", TIES])
    add("min_pct", ["--min=change:5%", TIES])
    add("min_g", ["--min=cap:1g", TIES])
    add("min_k_lower", ["--min=volume:10k", TIES])
    add("min_t", ["--min=volume:1T", TIES])
    add("min_dollar", ["--min=price:$1,000", TIES])
    add("min_space_key", ["--min= Price :5", TIES])
    add("min_alias_key", ["--min=Market Cap:1B", TIES])
    add("min_auto_col", ["--min=notes:1", "--columns=notes", TIES])
    add("max_neg", ["--max=change:-2.5", TIES])
    add("max_pe", ["--max=pe:15", TIES])
    add("min_no_colon", ["--min=rsi", LEGACY])
    add("min_bad_value", ["--min=rsi:abc", LEGACY])
    add("min_empty", ["--min=", LEGACY])
    add("max_empty_value", ["--max=price:", LEGACY])
    add("max_missing_col", ["--max=rsi:1", LEGACY])
    add("min_missing_col_after_sort_error", ["--sortby=rsi", "--max=rsi:1", LEGACY])
    add("min_max_both", ["--min=price:5", "--max=price:10", "--sortby=price", TIES])

    # Legacy filters
    for v in ("5M", "5m", "5g", "5000000", "1,000", "abc", "", "0.5K", "$5M"):
        add("upper_volume_" + (re.sub(r"[^A-Za-z0-9]", "_", v) or "empty"), ["--upper_volume=" + v, TIES])
    for v in ("10", "10%", "abc", "", "1k", "9.99"):
        add("lower_price_" + (re.sub(r"[^A-Za-z0-9]", "_", v) or "empty"), ["--lower_price=" + v, TIES])
    add("upper_volume_noeq", ["--upper_volume", TIES])
    add("lower_price_noeq", ["--lower_price", TIES])
    add("change_empty", ["--change=", TIES])
    add("change_noeq", ["--change", TIES])
    add("change_ties", ["--change=5", "--sortby=change", "--descending", TIES])

    # --top / --top_by / --top10
    for v in ("3", "0", "-1", "abc", "2x", " 4 ", "99999999999"):
        add("top_" + re.sub(r"[^A-Za-z0-9]", "_", v), ["--top=" + v, TIES])
    add("top_noeq", ["--top", TIES])
    add("top_empty", ["--top=", TIES])
    add("top_by_empty", ["--top_by=", TIES])
    add("top_by_missing", ["--top=2", "--top_by=rsi", TIES])
    add("top_by_cap", ["--top=2", "--top_by=cap", TIES])
    add("top_by_without_top", ["--top_by=price", TIES])
    add("top_change_filtered_out", ["--top10", "--min=price:100000000", TIES])
    add("top10_title_only", ["--top10", "--html", "--html_title=Only", TIES])
    add("top10_date_only", ["--top10", "--html", "--html_date=" + DATE, TIES])
    add("top10_custom_link", ["--top10", "--html", "--quote_link=https://example.com/q?s=", TIES])
    add("top10_link_no_html", ["--top10", "--quote_link", TIES])

    # HTML options
    add("html_title_empty", ["--html_title=", LEGACY])
    add("html_title_noeq", ["--html_title", LEGACY])
    add("html_date_empty", ["--html_date=", LEGACY])
    add("html_title_quoted", ["--html", "--html_title=\"OSA <b>\"", LEGACY])
    add("html_title_spaces_quotes", ["--html", "--html_title=  '\"x\"'  ", LEGACY])
    add("html_title_only_quotes", ["--html", "--html_title=\"\"", LEGACY])
    add("html_title_no_html", ["--html_title=OSA", LEGACY])
    add("html_then_csv", ["--html", "--csv", LEGACY])
    add("csv_then_html", ["--csv", "--html", LEGACY])
    add("html_date_title", ["--html", "--html_title=A", "--html_date=B", TIES])
    add("quote_link_listing", ["--quote_link", LEGACY])
    add("quote_link_custom_html", ["--html", "--quote_link='https://x.test/?a=1&b='", TIES])
    add("dash_switch_spellings", ["--list-columns", LEGACY])
    add("dash_switch_html_title", ["--html", "--HTML-Title=Dashes", "--Quote-Link", "--top-by=price", "--top=2", TIES])

    # The run_tests.sh invocations, from its own directory
    for t in TABLES:
        for src in ("elite_export", "finvizfinance", "finvizelite"):
            f = "%s_%s.csv" % (src, t)
            add("rt_%s_%s_cpv" % (src, t), ["--csv", "--columns=price,change,volume", f], cwd="ex")
            add("rt_%s_%s_detect" % (src, t), ["--list_columns", f, "--table=" + t], cwd="ex")
    for f in ("elite_export_overview.csv", "finvizfinance_overview.csv"):
        add("rt_cap_" + f[:-4], ["--csv", "--columns=cap", f], cwd="ex")
    for f in ("elite_export_ownership.csv", "finvizfinance_ownership.csv", "finvizelite_ownership.csv"):
        add("rt_shares_" + f[:-4], ["--csv", "--columns=avg_volume,float,short_float", f], cwd="ex")
    for f in ("elite_export_technical.csv", "finvizfinance_technical.csv", "finvizelite_technical.csv"):
        add("rt_tech_" + f[:-4], ["--min=rsi:50", "--columns=rsi,sma50,atr", f], cwd="ex")
    for f in ("elite_export_performance.csv", "finvizfinance_performance.csv"):
        add("rt_perf_" + f[:-4], ["--sortby=perf_year", "--columns=perf_year,rel_volume", "--max=perf_year:-10%", f],
            cwd="ex")
    for f in ("elite_export_valuation.csv", "finvizfinance_valuation.csv"):
        add("rt_val_" + f[:-4], ["--min=fwd_pe:1", "--columns=fwd_pe,eps_this_y", f], cwd="ex")
    for f in ("elite_export_financial.csv", "finvizfinance_financial.csv"):
        add("rt_fin_" + f[:-4], ["--max=roe:0", "--columns=curr_r,profit_m", f], cwd="ex")
    add("rt_legacy_listing", ["--change=5", "../" + LEGACY], cwd="ex")
    add("rt_top_by_rsi", ["--top=1", "--top_by=rsi", "--columns=rsi", "finvizfinance_technical.csv"], cwd="ex")
    add("rt_top10_filters", ["--top10", "--lower_price=10", "--columns=change", "elite_export_overview.csv"], cwd="ex")
    add("rt_err_sort_missing", ["--sortby=rsi", "elite_export_overview.csv"], cwd="ex")
    add("rt_err_unknown_table", ["--table=bogus", "elite_export_overview.csv"], cwd="ex")
    return cases


CASES = build_cases()


def clean_env(extra):
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "LC_ALL": "C"}
    env.update(extra)
    return env


def run_prog(cmd, args, env, cwd, box):
    p = subprocess.run(cmd + args, cwd=os.path.join(box, cwd), env=clean_env(env),
                       stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
    return {"exit": p.returncode, "stdout": p.stdout.decode("latin-1"), "stderr": p.stderr.decode("latin-1")}


def golden_path(name):
    return os.path.join(GOLDEN, name + ".json")


def load_golden(name):
    with open(golden_path(name), encoding="utf-8") as f:
        return json.load(f)


def regen():
    if not os.access(CPP_PROG, os.X_OK):
        sys.exit("ERROR - %s not built" % CPP_PROG)
    root, box = make_sandbox()
    try:
        for old in os.listdir(GOLDEN):
            if old.endswith(".json"):
                os.unlink(os.path.join(GOLDEN, old))
        for name, (args, env, cwd) in sorted(CASES.items()):
            res = run_prog([CPP_PROG], args, env, cwd, box)
            rec = {"args": args, "env": env, "cwd": cwd}
            rec.update(res)
            with open(golden_path(name), "w", encoding="utf-8") as f:
                json.dump(rec, f, indent=1, ensure_ascii=True)
                f.write("\n")
        if os.access(RUN_TESTS, os.X_OK):
            res = run_run_tests(box, [CPP_PROG])
            with open(os.path.join(GOLDEN, "run_tests_sh.json"), "w", encoding="utf-8") as f:
                json.dump(res, f, indent=1)
                f.write("\n")
        print("%d golden cases written to %s" % (len(CASES), GOLDEN))
    finally:
        shutil.rmtree(root, ignore_errors=True)


def run_run_tests(box, prog_cmd):
    """run_tests.sh, copied next to the example tables (with the Elite
    fixtures), against a program. prog_cmd is a path to an executable."""
    script = os.path.join(box, "ex", "run_tests.sh")
    shutil.copy(RUN_TESTS, script)
    p = subprocess.run(["bash", script] + prog_cmd, cwd=box, env=clean_env({}), stdin=subprocess.DEVNULL,
                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=300)
    return {"exit": p.returncode, "output": p.stdout.decode("latin-1")}


class FinvizParityTest(unittest.TestCase):
    maxDiff = None

    @classmethod
    def setUpClass(cls):
        cls.root, cls.box = make_sandbox()
        cls.have_cpp = os.access(CPP_PROG, os.X_OK)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.root, ignore_errors=True)

    def check(self, got, want, what):
        self.assertEqual(got["exit"], want["exit"], what + ": exit code")
        self.assertEqual(got["stdout"], want["stdout"], what + ": stdout")
        self.assertEqual(got["stderr"], want["stderr"], what + ": stderr")

    def test_every_case_has_golden(self):
        missing = [n for n in CASES if not os.path.exists(golden_path(n))]
        self.assertEqual(missing, [], "run with --regen to record golden output")

    def test_golden(self):
        for name, (args, env, cwd) in sorted(CASES.items()):
            if not os.path.exists(golden_path(name)):
                continue
            with self.subTest(case=name):
                want = load_golden(name)
                self.assertEqual(want["args"], args, "case changed, regen the golden files")
                got = run_prog([sys.executable, PY_PROG], args, env, cwd, self.box)
                self.check(got, want, name)

    def test_live_cpp(self):
        if not self.have_cpp:
            self.skipTest("C++ binary not built: " + CPP_PROG)
        for name, (args, env, cwd) in sorted(CASES.items()):
            with self.subTest(case=name):
                want = run_prog([CPP_PROG], args, env, cwd, self.box)
                got = run_prog([sys.executable, PY_PROG], args, env, cwd, self.box)
                self.check(got, want, name)

    def test_run_tests_sh(self):
        if not os.path.exists(RUN_TESTS) or shutil.which("bash") is None:
            self.skipTest("run_tests.sh or bash not found")
        gfile = os.path.join(GOLDEN, "run_tests_sh.json")
        got = run_run_tests(self.box, [PY_PROG])
        self.assertEqual(got["exit"], 0, got["output"])
        if os.path.exists(gfile):
            with open(gfile, encoding="utf-8") as f:
                self.assertEqual(got, json.load(f))
        if self.have_cpp:
            self.assertEqual(got, run_run_tests(self.box, [CPP_PROG]))


if __name__ == "__main__":
    if "--regen" in sys.argv:
        regen()
    else:
        unittest.main()
