# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The SIP plan producer (python/osa/data/sip): the plan run byte for byte against the reference engine, and its rules.

SyntheticParity (always runs): tests/fixtures/sip_synth, invented tickers, bars, quotes, fundamentals and headlines
(make_inputs.py, made at test time); expected/ is the reference engine's output for the same runs (make_goldens.sh).
Every list CSV the run publishes or archives must be byte-equal, none missing and none extra:
  post   the after-hours run at 20:00 ET: the day list, the after-hours session list, the two short lists, the movers,
         the candidates, the universe, and the gainers files from the recorded scan beside the inputs
  pre    the same market at 08:30 ET: the day list, the pre-market list, the short lists

The rest: the run repeats byte for byte, one run writes its files together and leaves another session's file alone,
the compare rule, the typed corrections file and its use only in a replay, the session phase on the one calendar, the
fast gainers pass, the feeds owner, etc/sip_plan.json, the one-entry form, the pool requests of the gather stage and
the command line.

RealDataParity (optional, local only): the reference engine's 12/14 20:00 run on real market data. The fixture is
not in the public tree: copy the reference engine's cpp/tests/fixtures/sip_plan_2026-12-14_short_bias to the
git-ignored tests/local_fixtures/sip_plan_2026-12-14_short_bias; the test skips without it."""
import calendar
import contextlib
import csv
import io
import json
import math
import os
import subprocess
import sys
import tarfile
import time
import unittest

from osa.core import json_io
from osa.data.sip import cli
from osa.data.sip.base import session_phase
from osa.data.sip.corrections import check_corrections, load_corrections
from osa.data.sip.gainers import (DisabledScan, FastGainersPass, RecordedScan, fast_gainers_pass, osa_owns_feeds,
                                   write_gainers)
from osa.data.sip.outputs import one_entry_list_csv, single_entry
from osa.data.sip.run import RunOptions, apply_plan_settings, compare_plan_csv, run_plan

from .scen import REPO, scratch

SYN = os.path.join(REPO, "tests", "fixtures", "sip_synth")
REAL = os.path.join(REPO, "tests", "local_fixtures", "sip_plan_2026-12-14_short_bias")
REP = "screeners/sip/reports/"

sys.path.insert(0, SYN)
import make_inputs  # noqa: E402


def read(p):
    with open(p, encoding="utf-8") as f:
        return f.read()


def gainers_wall():
    """the gainers files' "at" is the write time: the reference engine's own is given to the run"""
    at = json.loads(read(os.path.join(SYN, "expected", "gainers", "alpaca_gainers.json")))["at"]
    return calendar.timegm(time.strptime(at[:19], "%Y-%m-%dT%H:%M:%S"))


_MADE = {}


def inputs(phase):
    """the synthetic run folder of a phase (made once per test run): <folder>/inputs (+ the post run's scan)"""
    if phase not in _MADE:
        d = scratch("sip_inputs_" + phase)
        make_inputs.build(d + "/run/inputs", phase)
        if phase == "post":
            make_inputs.make_scan(d + "/run/screens_gainers/out/alpaca_scan.json")
        _MADE[phase] = d + "/run/inputs"
    return _MADE[phase]


def csv_column(path, name):
    with open(path, encoding="utf-8", newline="") as f:
        rows = list(csv.reader(f))
    if not rows or name not in rows[0]:
        return []
    k = rows[0].index(name)
    return [r[k] if k < len(r) else "" for r in rows[1:]]


def csvs(d):
    return sorted(n for n in os.listdir(d) if n.endswith(".csv")) if os.path.isdir(d) else []


class SyntheticParity(unittest.TestCase):
    def run_phase(self, phase):
        tmp = scratch("sip_parity_" + phase)
        inp = inputs(phase)
        r = run_plan(RunOptions(inputs=inp, data_root=tmp + "/data", corrections=inp + "/corrections.json",
                                now_utc=gainers_wall()))
        self.assertEqual(r.rc, 0, r.error)
        self.assertEqual(r.phase, phase)
        want = os.path.join(SYN, "expected", phase)
        for sub in ("", "archive/"):
            got_dir = tmp + "/data/" + REP + sub
            self.assertEqual(csvs(got_dir), csvs(want + "/" + sub), phase + " " + (sub or "published") + " files")
            for n in csvs(want + "/" + sub):
                a, b = read(want + "/" + sub + n), read(got_dir + n)
                self.assertTrue(a == b, phase + " " + sub + n + ": " + (compare_plan_csv(a, b) or "bytes differ"))
        return tmp, r

    def test_post_run_lists_byte_equal(self):
        tmp, r = self.run_phase("post")
        self.assertEqual((r.scored, r.failed, r.day_picks, r.session_picks, r.short_picks), (40, 1, 10, 10, 2))
        for n, rel in (("alpaca_gainers.json", "alpaca_gainers.json"),
                       ("alpaca_gainers_post.json", "history/2026-12-14/alpaca_gainers_post.json")):
            self.assertEqual(read(tmp + "/data/screeners/sip/gainers/" + rel),
                             read(os.path.join(SYN, "expected", "gainers", n)), n)
        # the four session top-10 lists of the run
        for n in ("sip_daytrade_top10.csv", "sip_daytrade_top10_post.csv", "sip_daytrade_short_top10.csv",
                  "sip_daytrade_short_top10_post.csv"):
            self.assertTrue(os.path.exists(tmp + "/data/" + REP + n), n)

    def test_pre_run_lists_byte_equal(self):
        _, r = self.run_phase("pre")
        self.assertEqual((r.day_picks, r.session_picks, r.short_picks), (10, 6, 1))

    def test_inputs_are_the_same_on_every_run(self):
        a, b = scratch("sip_inputs_a"), scratch("sip_inputs_b")
        make_inputs.build(a, "post")
        make_inputs.build(b, "post")
        for n in sorted(os.listdir(a)):
            self.assertEqual(read(a + "/" + n), read(b + "/" + n), n)


class PlanRules(unittest.TestCase):
    def test_run_is_repeatable_byte_for_byte(self):
        tmp, inp = scratch("sip_repeat"), inputs("post")
        a = RunOptions(inputs=inp, data_root=tmp + "/a", now_utc=1797296428)
        b = RunOptions(inputs=inp, data_root=tmp + "/b", now_utc=1797296428)
        self.assertEqual(run_plan(a).rc, 0)
        self.assertEqual(run_plan(b).rc, 0)
        for f in ("sip_daytrade_top10.csv", "sip_daytrade_top10_post.csv", "sip_candidates.csv", "sip_movers_post.csv"):
            self.assertEqual(read(a.data_root + "/" + REP + f), read(b.data_root + "/" + REP + f), f)

    def test_one_run_writes_its_files_within_300_s(self):
        """the trade tools take the lists only when their mtime is within 300 s of sip_candidates.csv; a file the run
        did not make keeps its time"""
        tmp = scratch("sip_mtime")
        o = RunOptions(inputs=inputs("post"), data_root=tmp + "/data", now_utc=1797296428)
        other = o.data_root + "/" + REP + "sip_daytrade_top10_regular.csv"
        self.assertTrue(json_io.atomic_write(other, "Ticker\nOLD\n")[0])
        os.utime(other, (1700000000, 1700000000))
        r = run_plan(o)
        self.assertEqual(r.rc, 0)
        self.assertTrue(r.shorts_written)
        cand = os.stat(o.data_root + "/" + REP + "sip_candidates.csv").st_mtime
        for f in ("sip_daytrade_top10.csv", "sip_daytrade_top10_post.csv", "sip_daytrade_short_top10.csv",
                  "sip_daytrade_short_top10_post.csv", "sip_movers_post.csv"):
            self.assertLessEqual(abs(os.stat(o.data_root + "/" + REP + f).st_mtime - cand), 300, f)
        self.assertEqual(int(os.stat(other).st_mtime), 1700000000)

    def test_compare_allows_only_an_empty_chart_and_the_dropped_columns(self):
        want = "Ticker,Chart,Buy_Start,Tiny_Staff\nAAA,AAA_intraday.png,1.5,True\n"
        self.assertEqual(compare_plan_csv(want, "Ticker,Chart,Buy_Start\nAAA,,1.5\n"), "")
        self.assertNotEqual(compare_plan_csv(want, "Ticker,Chart,Buy_Start\nAAA,,1.51\n"), "")
        self.assertNotEqual(compare_plan_csv(want, "Ticker,Chart,Buy_Start\nAAA,AAA_x.png,1.5\n"), "")
        self.assertNotEqual(compare_plan_csv(want, "Ticker,Buy_Start,Chart\nAAA,1.5,\n"), "")   # column order

    def test_corrections_file_is_typed(self):
        ok = json.loads('{"phases": {"regular": {"score_offset": -1.1, "dip_factor": 1.1, "features_active": true,'
                        ' "features": {"RVOL": {"mean": 1, "sd": 0.5, "points_per_sd": 2}}, "n_picks": 299}},'
                        ' "findings": [], "sip_caps": {"total": 12, "dip": [0.7, 1.15]}}')
        c, why = check_corrections(ok)
        self.assertEqual(why, "")
        self.assertEqual(c["phases"]["regular"]["dip_factor"], 1.1)
        self.assertNotIn("n_picks", c["phases"]["regular"])         # information only: dropped
        self.assertNotIn("findings", c)
        for bad in ('{"phases": {"pre": {"stop_factor": "1.2"}}}', '{"phases": []}',
                    '{"sip_caps": {"stop": [1.2, 0.9]}, "phases": {}}', '{"phases": {"post": {"features_active": 1}}}'):
            r, why = check_corrections(json.loads(bad))
            self.assertNotEqual(why, "", bad)
            self.assertEqual(r, {})                                 # refused: the run uses no corrections
        none, why = load_corrections("/nonexistent/corrections.json")
        self.assertEqual(none, {})
        self.assertNotEqual(why, "")                                # reported, never a refusal of the run

    def test_runs_apply_no_corrections_unless_a_replay_names_the_file(self):
        tmp, inp = scratch("sip_nocorr"), inputs("post")
        self.assertTrue(os.path.exists(inp + "/corrections.json"))  # recorded: the twin's own run does not use it
        own = RunOptions(inputs=inp, data_root=tmp + "/own", now_utc=1797296428)
        replay = RunOptions(inputs=inp, data_root=tmp + "/replay", corrections=inp + "/corrections.json",
                            now_utc=1797296428)
        a, b = run_plan(own), run_plan(replay)
        self.assertEqual((a.rc, b.rc), (0, 0))
        self.assertEqual(a.corrections, "")
        self.assertEqual(b.corrections, replay.corrections)
        own_adj = replay_adj = rows = 0
        for f in ("sip_daytrade_top10.csv", "sip_daytrade_top10_post.csv"):
            for v in csv_column(own.data_root + "/" + REP + f, "Regression_Adj"):
                rows += 1
                own_adj += bool(v and v != "0.0")
            for v in csv_column(replay.data_root + "/" + REP + f, "Regression_Adj"):
                replay_adj += bool(v and v != "0.0")
        self.assertGreater(rows, 0)
        self.assertEqual(own_adj, 0)
        self.assertGreater(replay_adj, 0)

    def test_session_phase_follows_the_one_calendar(self):
        self.assertEqual(session_phase("2026-12-14T09:29:00"), "pre")
        self.assertEqual(session_phase("2026-12-14T15:59:00"), "regular")
        self.assertEqual(session_phase("2026-12-14T16:00:00"), "post")
        self.assertEqual(session_phase("2026-11-27T13:05:00"), "post")      # the day after Thanksgiving: 13:00
        self.assertEqual(session_phase("2026-12-24T12:59:00"), "regular")

    def test_gainers_files_from_the_recorded_scan(self):
        tmp = scratch("sip_gainers")
        scan = json.loads(read(os.path.dirname(inputs("post")) + "/screens_gainers/out/alpaca_scan.json"))
        files = write_gainers(tmp, scan, "post", "2026-12-14T20:00:01.755094", 3000000.0, gainers_wall())
        self.assertEqual(len(files), 2)
        self.assertEqual(read(tmp + "/screeners/sip/gainers/alpaca_gainers.json"),
                         read(os.path.join(SYN, "expected", "gainers", "alpaca_gainers.json")))
        self.assertEqual(read(tmp + "/screeners/sip/gainers/history/2026-12-14/alpaca_gainers_post.json"),
                         read(os.path.join(SYN, "expected", "gainers", "alpaca_gainers_post.json")))
        self.assertEqual(write_gainers(tmp + "/b", {"error": "HTTP 429"}, "post", "2026-12-14T20:00:01", 1.0,
                                       gainers_wall()), [])            # a failed scan: no file

    def test_fast_gainers_wakes_once_per_session_for_a_new_top_gainer(self):
        tmp = scratch("sip_fast")

        def run_folder(stamp, syms):
            os.makedirs(tmp + "/driver/" + stamp + "/out", exist_ok=True)
            json_io.atomic_write(tmp + "/driver/" + stamp + "/symbols_1d.txt", "".join(s + "\n" for s in syms))
        run_folder("20261214_100000", ["AAA", "BBB"])
        run_folder("20261214_100500", ["AAA"])                       # the last full run
        os.makedirs(tmp + "/driver/20261214_101000")                 # a run still going: skipped
        json_io.atomic_write(tmp + "/scan.json", '{"error": "", "seen": [{"Ticker": "AAA", "Change": 0.5}, '
                             '{"Ticker": "NEW", "Change": 0.3, "Price": 2.5, "Dollar_Volume": 1000000}, '
                             '{"Ticker": "LOW", "Change": 0.05}, {"Ticker": "BIG", "Change": 0.9}]}')
        p = FastGainersPass(driver_dir=tmp + "/driver", out=tmp + "/fg", now_utc=1797267000, top=3)  # 11:50 ET
        rec = RecordedScan(tmp + "/scan.json")
        st, ok = fast_gainers_pass(p, rec)
        self.assertTrue(ok)
        self.assertEqual(st["last_run"], "20261214_100500")
        self.assertEqual(st["phase"], "regular")
        self.assertEqual(st["new"], ["BIG", "NEW"])                  # AAA analyzed; LOW under 10%, not top 3
        wake, _ = json_io.read_json(p.out + "/wake.json")
        self.assertEqual(len(wake["rows"]), 2)
        os.remove(p.out + "/wake.json")
        st, ok = fast_gainers_pass(p, rec)                           # the same names: no second wake
        self.assertTrue(ok)
        self.assertEqual(st["new"], [])
        self.assertFalse(os.path.exists(p.out + "/wake.json"))
        self.assertEqual(len(st["woken"]["2026-12-14 regular"]), 2)
        st, ok = fast_gainers_pass(p, DisabledScan("the stock project owns the feeds"))
        self.assertFalse(ok)
        self.assertIn("the stock project owns the feeds", st["error"])
        self.assertEqual(len(st["woken"]["2026-12-14 regular"]), 2)  # kept through a failed pass

    def test_feeds_are_the_stock_projects_unless_the_owner_file_says_osa(self):
        tmp = scratch("sip_owner")
        self.assertFalse(osa_owns_feeds(tmp)[0])
        json_io.atomic_write(tmp + "/etc/feeds_owner.json", '{"schema": "feeds_owner/1", "owner": "old_osa"}')
        self.assertFalse(osa_owns_feeds(tmp)[0])
        json_io.atomic_write(tmp + "/etc/feeds_owner.json", '{"schema": "feeds_owner/1", "owner": "osa"}')
        self.assertTrue(osa_owns_feeds(tmp)[0])

    def test_one_entry_files_drop_the_scale_in_columns(self):
        tmp, inp = scratch("sip_one_entry"), inputs("post")
        legacy = RunOptions(inputs=inp, data_root=tmp + "/legacy", now_utc=1797296428)
        single = RunOptions(inputs=inp, data_root=tmp + "/single", now_utc=1797296428, legacy_columns=False)
        self.assertEqual(run_plan(legacy).rc, 0)
        self.assertEqual(run_plan(single).rc, 0)
        rules = 0
        for f in ("sip_daytrade_top10.csv", "sip_daytrade_top10_post.csv"):
            for where in ("/" + REP, "/var/internal/" + REP):
                a, b = read(legacy.data_root + where + f), read(single.data_root + where + f)
                ha, hb = a.split("\n", 1)[0], b.split("\n", 1)[0]
                for c in ("Add_Price", "Entry_Style", "Entry_Style_Note"):
                    self.assertIn("," + c + ",", ha)
                    self.assertNotIn("," + c + ",", hb)
                self.assertIn("Buy_Start", hb)
                self.assertIn("Stop_Exit", hb)
                for s in ("cost-remediation", "blended", "Scale in", "Add zone"):
                    self.assertNotIn(s, b)
                for c in ("Ticker", "Buy_Start", "Stop_Exit", "Sell_Target_1", "Sell_Target_4", "Day_Trade_Score",
                          "Reward_Risk", "Entry_State", "Selloff_Type", "Session_Day"):
                    self.assertEqual(csv_column(legacy.data_root + where + f, c),
                                     csv_column(single.data_root + where + f, c), c)
                rules += sum("your entry (" in r for r in csv_column(single.data_root + where + f, "Exit_Rules"))
        self.assertGreaterEqual(rules, 20)
        arc = single.data_root + "/" + REP + "archive/"              # the archive keeps the producer's columns
        archived = 0
        for n in sorted(os.listdir(arc)):
            if not n.startswith("sip_daytrade_top10"):
                continue
            a = read(arc + n)
            self.assertEqual(a, read(legacy.data_root + "/" + REP + "archive/" + n))
            self.assertIn(",Add_Price,", a.split("\n", 1)[0])
            archived += 1
        self.assertEqual(archived, 2)
        self.assertEqual(read(single.data_root + "/" + REP + "sip_candidates.csv"),
                         read(legacy.data_root + "/" + REP + "sip_candidates.csv"))

    def test_apply_plan_settings_sets_the_run_option(self):
        tmp = scratch("sip_apply_settings")
        o = RunOptions()
        self.assertEqual(apply_plan_settings(o, tmp + "/prod_root", REPO), "")
        self.assertTrue(o.legacy_columns)                            # the repo's file: legacy
        json_io.atomic_write(tmp + "/prod_root/etc/sip_plan.json",
                             '{"schema": "sip_plan/1", "legacy_columns": false, "note": "takeover"}')
        self.assertEqual(apply_plan_settings(o, tmp + "/prod_root", REPO), "")
        self.assertFalse(o.legacy_columns)
        json_io.atomic_write(tmp + "/prod_root/etc/sip_plan.json", '{"schema": "sip_plan/1", "legacy": false}')
        why = apply_plan_settings(RunOptions(), tmp + "/prod_root", REPO)
        self.assertIn("unknown key legacy", why)

    def test_single_entry_rewrites_the_add_zone_and_the_exit_rules(self):
        r = json.loads('{"Ticker": "AAA", "Buy_Start": 9.7, "Add_Price": 9.3, "Stop_Exit": 8.9, "Sell_Target_2": 10.9,'
                       ' "Average_Entry": 9.5, "Intraday_Last": 9.2, "Entry_State": "Add zone",'
                       ' "Entry_Note": "Price 9.20 is at the add price", "Exit_Rules": ['
                       '"EXIT the whole position if it trades below 8.90 - never add below it: 9.30 is the lowest '
                       'cost-remediation add, past the stop the trade is wrong, not cheaper.",'
                       '"After Target 2 (10.90) move the stop up to your blended cost (9.50): never let a winner turn '
                       'into a loss.", "It is a day trade: be out by 3:55 PM on Tue Dec 15, win or lose."]}')
        single_entry(r)
        self.assertEqual(r["Entry_State"], "Buy window")
        self.assertEqual(r["Entry_Note"], "Price 9.20 is under the start price (9.70) and above the stop 8.90: one "
                         "entry, not a chase; keep the stop.")
        self.assertEqual(r["Exit_Rules"][0], "EXIT the whole position if it trades below 8.90 - one entry, never add: "
                         "past the stop the trade is wrong, not cheaper.")
        self.assertEqual(r["Exit_Rules"][1], "After Target 2 (10.90) move the stop up to your entry (9.70): never let "
                         "a winner turn into a loss.")
        self.assertEqual(r["Exit_Rules"][2], "It is a day trade: be out by 3:55 PM on Tue Dec 15, win or lose.")
        s = json.loads('{"Buy_Start": 0.512, "Sell_Target_2": 0.61, "Entry_State": "Chasing", "Exit_Rules": ['
                       '"After Target 2 (0.61) raise your exit to your blended cost (0.49)."]}')
        single_entry(s)
        self.assertEqual(s["Entry_State"], "Chasing")               # only the add zone changes
        self.assertEqual(s["Exit_Rules"][0], "After Target 2 (0.61) raise your exit to your entry (0.51).")

    def test_one_entry_list_csv_keeps_the_published_cells(self):
        src = ("DT_Rank,Ticker,Entry_Style,Entry_Style_Note,Buy_Start,Add_Price,Stop_Exit,Average_Entry,Sell_Target_2,"
               "Exit_Rules,Entry_State,Entry_Note,Intraday_Last,Reasons\n"
               "1,AAA,Scale in,\"buy a third, add a third\",9.7,9.3,8.9,9.5,10.9,\"EXIT the whole position if it trades "
               "below 8.90 - never add below it: 9.30 is the lowest cost-remediation add, past the stop the trade is "
               "wrong, not cheaper.; After Target 2 (10.90) move the stop up to your blended cost (9.50): never let a "
               "winner turn into a loss.; Be out by 3:55 PM, win or lose.\",Add zone,Price 9.20 is at the add price,"
               "9.2,\"volume 4.2x average; gapped +3.0%\"\n"
               "2,BBB,Full size,one entry,1.2345,1.2,1.1,1.21,1.4,,Chasing,\"Price 1.30 is above the chase line, "
               "wait\",1.3,x\n")
        out, why = one_entry_list_csv(src)
        self.assertEqual(why, "")
        self.assertEqual(out, (
            "DT_Rank,Ticker,Buy_Start,Stop_Exit,Average_Entry,Sell_Target_2,Exit_Rules,Entry_State,Entry_Note,"
            "Intraday_Last,Reasons\n"
            "1,AAA,9.7,8.9,9.5,10.9,\"EXIT the whole position if it trades below 8.90 - one entry, never add: past the "
            "stop the trade is wrong, not cheaper.; After Target 2 (10.90) move the stop up to your entry (9.70): never "
            "let a winner turn into a loss.; Be out by 3:55 PM, win or lose.\",Buy window,\"Price 9.20 is under the "
            "start price (9.70) and above the stop 8.90: one entry, not a chase; keep the stop.\",9.2,volume 4.2x "
            "average; gapped +3.0%\n"
            "2,BBB,1.2345,1.1,1.21,1.4,,Chasing,\"Price 1.30 is above the chase line, wait\",1.3,x\n"))
        out, why = one_entry_list_csv("DT_Rank,Ticker,Buy_Start,Add_Price,Stop_Exit\n1,CCC,5.5,5.4,5.2\n")
        self.assertEqual(out, "DT_Rank,Ticker,Buy_Start,Stop_Exit\n1,CCC,5.5,5.2\n")   # the night list
        out, why = one_entry_list_csv("Ticker,Change\nAAA,0.1\n")
        self.assertIsNone(out)                                       # a gainers list is not a plan list
        self.assertNotEqual(why, "")

    def test_pool_requests_are_the_intraday_bars_the_lists_read(self):
        """the gather stage: which intraday bars the lists ask for (no file written)"""
        tmp = scratch("sip_pool")
        q = []
        r = run_plan(RunOptions(inputs=inputs("post"), data_root=tmp + "/data", pool_requests=q))
        self.assertEqual(r.rc, 0)
        self.assertEqual(r.phase, "post")
        self.assertFalse(os.path.exists(tmp + "/data"))
        self.assertEqual(len(q), len(set(q)))
        for f in ("sip_daytrade_top10.csv", "sip_daytrade_top10_post.csv", "sip_daytrade_short_top10_post.csv"):
            for t in csv_column(os.path.join(SYN, "expected", "post", f), "Ticker"):
                self.assertIn(t, q, f)
        for s in ("QYI1", "QYI2", "QYI3"):                           # the market index symbols
            self.assertIn(s, q)


def cli_main(argv, env):
    """the command line in process: (rc, stdout)"""
    old = {k: os.environ.get(k) for k in env}
    os.environ.update({k: v for k, v in env.items() if v is not None})
    for k, v in env.items():
        if v is None:
            os.environ.pop(k, None)
    out, err = io.StringIO(), io.StringIO()
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = cli.main(argv)
    finally:
        for k, v in old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
    return rc, out.getvalue()


def broken_history():
    """An invented stock's daily bars, 2025-10-20 to 2026-12-22 (the shape of a real one of 12/23): an unadjusted
    split, the bars before 12/04 running from about 4,000 down to 2,000, 12/03 closing at 518.50, then 41.73 at 12/04's open and 6 to 9 after,
    the last close 7.37."""
    from osa.calendar import market as cal
    from osa.data.sip.analyze import Bars
    days = []
    d = cal.days_from_civil(cal.parse_date("2025-10-20"))
    end = cal.days_from_civil(cal.parse_date("2026-12-22"))
    while d <= end:
        c = cal.civil_from_days(d)
        if cal.is_trading_day(c):
            days.append(cal.iso(c))
        d += 1
    k = days.index("2026-12-04")
    b = Bars()
    for i, day in enumerate(days[:k - 1]):   # 4000 -> 2000, 6% a day either way; 12/03 down to 518.50
        c = 4000.0 * 0.5 ** (i / float(k - 2))
        b.push(day, c * 1.01, c * 1.06, c * 0.94, c, 2e5)
    b.push(days[k - 1], 1950.0, 1990.0, 500.0, 518.5, 8e5)
    b.push(days[k], 41.73, 42.0, 7.9, 8.6, 9e6)
    after = days[k + 1:]
    for i, day in enumerate(after):
        c = 7.37 if i == len(after) - 1 else 7.5 + (0.9 if i % 2 else -0.6)
        b.push(day, c * 1.02, c * 1.05, c * 0.95, c, 3e6)
    return b


class HistoryFlags(unittest.TestCase):
    def test_history_break_and_unusable_atr_are_flagged(self):
        # an invented stock (QZRT) shaped as a real one of 12/23: short_bias shorted it at 7.80 with its cover stop at
        # 107.82 and target 1 at 0.01. Its daily history breaks on 12/04 (12/03 closed 518.50, 12/04 opened 41.73)
        # and ATR_14 over it is far over its 7.37 close. The analysis flags it and leaves the levels as the old OSA made
        # them (parity): History_Break 2026-12-04 with the ATR after it and ATR_Unusable (the short warnings are
        # the old OSA's); the executor clamps far levels
        from osa.data.sip import analyze as model
        b = broken_history()
        k = model.history_break(b, 60)
        self.assertGreater(k, 0)
        self.assertEqual(b.date[k], "2026-12-04")
        row, why = model.analyze("QZRT", b, model.Inputs(), model.Params())
        self.assertIsInstance(row, dict, why)
        self.assertEqual(row.get("History_Break"), "2026-12-04")
        after = row.get("ATR_14_After_Break")
        self.assertTrue(isinstance(after, float) and 0 < after < 3, after)   # the bars after the break
        self.assertTrue(isinstance(row.get("ATR_Unusable"), float) and row["ATR_Unusable"] > 100, row.get("ATR_14"))
        self.assertTrue(isinstance(row.get("ATR_14"), float) and row["ATR_14"] > 100)   # the level input unchanged
        self.assertEqual(row["ATR_Unusable"], row["ATR_14"])
        self.assertEqual(list(row)[-3:], ["History_Break", "ATR_14_After_Break", "ATR_Unusable"])   # the engine's order

    def test_a_clean_history_has_no_flags(self):
        from osa.data.sip import analyze as model
        b = broken_history()
        clean = b.tail(13)   # the bars after the break only: too few to analyze; the break rule and ATR by hand
        self.assertEqual(model.history_break(clean, 60), 0)
        self.assertTrue(math.isnan(model.atr14_of(clean.tail(5))))   # fewer than 6 bars
        self.assertLess(model.atr14_of(clean), 3)
        early = model.Bars()
        for i in range(b.date.index("2026-12-03")):   # to 12/02: 6% a day, no break
            early.push(b.date[i], b.o[i], b.h[i], b.l[i], b.c[i], b.v[i])
        row, why = model.analyze("QZRT", early, model.Inputs(), model.Params())
        self.assertIsInstance(row, dict, why)
        for k in ("History_Break", "ATR_14_After_Break", "ATR_Unusable"):
            self.assertNotIn(k, row)


class CommandLine(unittest.TestCase):
    def test_run_writes_the_lists_under_the_output_root(self):
        tmp = scratch("sip_cli_run")
        env = {"OSA_PUBLIC_DATA": tmp + "/prod_root", "OSA_PUBLIC_OSA_DATA": tmp + "/osa", "HOME": tmp + "/home"}
        inp = inputs("pre")
        rc, out = cli_main(["run", "--inputs", inp, "--corrections", inp + "/corrections.json", "--work",
                            tmp + "/work"], env)
        self.assertEqual(rc, 0)
        rep = json.loads(out)
        self.assertEqual((rep["phase"], rep["day_picks"], rep["session_picks"]), ("pre", 10, 6))
        self.assertTrue(rep["legacy_columns"])
        st = tmp + "/prod_root/staging/osa_data/" + REP
        for n in csvs(os.path.join(SYN, "expected", "pre")):
            self.assertEqual(read(st + n), read(os.path.join(SYN, "expected", "pre", n)), n)
        self.assertTrue(os.path.exists(tmp + "/work/rows.jsonl"))
        # the stock project's data is never a target; no data root: refused
        os.makedirs(tmp + "/osa")
        self.assertEqual(cli_main(["run", "--inputs", inp, "--data", tmp + "/osa/x"], env)[0], 2)
        self.assertEqual(cli_main(["run", "--inputs", inp], dict(env, OSA_PUBLIC_DATA=None))[0], 2)
        self.assertEqual(cli_main(["run"], env)[0], 64)

    def test_compare_and_one_entry(self):
        tmp = scratch("sip_cli_cmp")
        exp = os.path.join(SYN, "expected", "post", "sip_daytrade_top10.csv")
        env = {"OSA_PUBLIC_OSA_DATA": tmp + "/osa", "HOME": tmp + "/home"}
        rc, out = cli_main(["compare", "--expected", exp, "--got", exp], env)
        self.assertEqual((rc, out), (0, "same\n"))
        other = os.path.join(SYN, "expected", "post", "sip_daytrade_top10_post.csv")
        self.assertEqual(cli_main(["compare", "--expected", exp, "--got", other], env)[0], 1)
        rc, _ = cli_main(["one-entry", "--in", exp, "--out", tmp + "/one.csv"], env)
        self.assertEqual(rc, 0)
        self.assertNotIn(",Add_Price,", read(tmp + "/one.csv").split("\n", 1)[0])
        self.assertEqual(cli_main(["one-entry", "--in", exp, "--out", tmp + "/osa/one.csv"], env)[0], 2)

    def test_the_module_runs_as_a_program(self):
        p = subprocess.run([sys.executable, "-m", "osa.data.sip.cli"], cwd=REPO, stdout=subprocess.PIPE,
                           stderr=subprocess.PIPE, timeout=60)
        self.assertEqual(p.returncode, 64)
        self.assertTrue(p.stderr.startswith(b"usage: python3 -m osa.data.sip.cli"))


@unittest.skipUnless(os.path.isdir(REAL), "real-data fixture not present (tests/local_fixtures/"
                     "sip_plan_2026-12-14_short_bias)")
class RealDataParity(unittest.TestCase):
    def test_short_bias_post_20261214(self):
        tmp = scratch("sip_real")
        with tarfile.open(REAL + "/inputs.tar.xz") as t:
            t.extractall(tmp, filter="data") if hasattr(tarfile, "data_filter") else t.extractall(tmp)
        inp = tmp + "/inputs"
        r = run_plan(RunOptions(inputs=inp, data_root=tmp + "/data", corrections=inp + "/corrections.json"))
        self.assertEqual(r.rc, 0, r.error)
        n = 0
        for kind, sub in (("archive", "archive/"), ("public", "")):
            d = REAL + "/expected/" + kind
            for name in sorted(os.listdir(d)):
                a, b = read(d + "/" + name), read(tmp + "/data/" + REP + sub + name)
                self.assertEqual(compare_plan_csv(a, b), "", kind + "/" + name)
                n += 1
        self.assertGreater(n, 0)


if __name__ == "__main__":
    unittest.main()
