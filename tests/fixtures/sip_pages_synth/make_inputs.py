# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""Builds the published-lists tree of the SIP page tests: python3 make_inputs.py RUN_DATA OUT_FROM.

RUN_DATA is a data root the reference engine's two SIP runs wrote (the pre-market run, then the after-hours run, on
the invented inputs of ../sip_synth/make_inputs.py). OUT_FROM gets the lists those runs published (their CSV files
and archive copies, nothing else), plus the invented extras a site preview reads:
  * a Day (regular session) list: the pre-market list published again under the regular name, with its archive copy
    at 12:00:01 ET (so the Day top 10 tab is rendered too)
  * the overnight list of ../lists_synth (expected/night_1) and its archive copy
  * a market regime file (an invented bear market) for the report's badge
  * one invented technical report page (all_stocks/QYG9/QYG9.html), so the cards and the table link to it
Everything is invented (QY.. tickers with a digit, not listings); no file is fetched."""
import os
import shutil
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
REP = "screeners/sip/reports"
NIGHT = os.path.join(os.path.dirname(HERE), "lists_synth", "expected", "night_1")
REGULAR_STAMP = "20261214_120001"


def copy(src, dst):
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    shutil.copyfile(src, dst)


def build(run_data, out):
    rep_in, rep_out = os.path.join(run_data, REP), os.path.join(out, REP)
    for sub in ("", "archive"):
        d = os.path.join(rep_in, sub)
        for n in sorted(os.listdir(d)):
            if n.endswith(".csv") and os.path.isfile(os.path.join(d, n)):
                copy(os.path.join(d, n), os.path.join(rep_out, sub, n))
    copy(os.path.join(rep_in, "sip_daytrade_top10_pre.csv"), os.path.join(rep_out, "sip_daytrade_top10_regular.csv"))
    copy(os.path.join(rep_in, "sip_daytrade_top10_pre.csv"),
         os.path.join(rep_out, "archive", "sip_daytrade_top10_regular_" + REGULAR_STAMP + ".csv"))
    copy(os.path.join(NIGHT, "sip_daytrade_top10_night.csv"), os.path.join(rep_out, "sip_daytrade_top10_night.csv"))
    for n in os.listdir(os.path.join(NIGHT, "archive")):
        copy(os.path.join(NIGHT, "archive", n), os.path.join(rep_out, "archive", n))
    os.makedirs(os.path.join(out, "var", "market_regime"), exist_ok=True)
    with open(os.path.join(out, "var", "market_regime", "regime.json"), "w", encoding="utf-8") as f:
        f.write('{"state": "bear", "drawdown_pct": 21.37, "computed_state": "bear"}\n')
    os.makedirs(os.path.join(out, "all_stocks", "QYG9"), exist_ok=True)
    with open(os.path.join(out, "all_stocks", "QYG9", "QYG9.html"), "w", encoding="utf-8") as f:
        f.write("<!doctype html>\n<title>QYG9 (invented)</title>\n")


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit("usage: python3 make_inputs.py RUN_DATA OUT_FROM")
    build(sys.argv[1], sys.argv[2])
