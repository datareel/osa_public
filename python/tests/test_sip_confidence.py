# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The SIP plan outcome store, the confidence model and the session scores (python/osa/data/sip/outcomes.py,
confidence.py) and their commands (python/osa/data/sip/cli.py).

Unit tests: the hand-computed replay, the confidence level formula, the model, the minimum sample, the seed then own
switch, the file contract, the session score formula, the replay of a day from the archive, the seed.
SyntheticParity: tests/fixtures/sip_conf_synth (make_scenario.py): every command step's report and exit code, and
every file of the outcome store, the confidence and session score files and the status stamps, byte for byte with the
reference engine's (expected/, make_goldens.sh).
CommandLine: the reference engine's command test (validate, session_scores, the refusals)."""
import json
import math
import os
import subprocess
import sys
import unittest

from osa.calendar import market as cal
from osa.core import json_io
from osa.data.sip import confidence as conf
from osa.data.sip import outcomes as oc
from osa.store.market_source import FixtureSource

from .scen import REPO, scratch

SYN = os.path.join(REPO, "tests", "fixtures", "sip_conf_synth")
NAN = float("nan")

sys.path.insert(0, SYN)
import make_scenario  # noqa: E402


def put(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


def read(p):
    with open(p, encoding="utf-8") as f:
        return f.read()


def rec(day, sym, net, targets, stopped, score=60, setup="Scale in", session="regular", entered=True):
    r = oc.OutcomeRecord()
    r.day, r.session, r.symbol = day, session, sym
    r.score = float(score)
    r.band = oc.score_band(r.score)
    r.setup = setup
    r.entered, r.stopped, r.targets_hit = entered, stopped, targets
    r.net_pct = net if entered else NAN
    r.net_dollars = net * 10000 if entered else 0.0
    r.r_mult = net * 10 if entered else NAN
    r.result = oc.result_of(entered, stopped, targets)
    return r


def day_of(day, recs, source="osa"):
    d = oc.DayOutcomes(day)
    for r in recs:
        r.source = source
        s = d.sessions.setdefault(r.session, oc.SessionReplay(r.session))
        s.phase, s.status, s.source = r.session, "final", source
        s.picks += 1
        s.records.append(r)
    return d


def stats(taken=0, wins=0, win_rate=None, expectancy=None):
    s = conf.Stats()
    s.taken, s.wins, s.win_rate, s.expectancy = taken, wins, win_rate, expectancy
    return s


class Replay(unittest.TestCase):
    def test_simulate_hand_computed(self):
        """buy 10 / add 9.50 / stop 9 / targets 11 12 13 14, 1000 shares: the first leg fills 500 at 10, 250 sold at
        11 and 250 at 12: flat, "hit 2 of 4 targets", +750 = +15% of cost, R 1.5; the add never fills"""
        p = oc.PlanLevels()
        p.buy, p.add, p.stop, p.targets = 10, 9.5, 9, [11, 12, 13, 14]
        bars = [oc.SimBar(0, 10.2, 10.3, 9.9, 10.0), oc.SimBar(60, 10.0, 11.2, 9.8, 11.0),
                oc.SimBar(120, 11.0, 12.1, 10.9, 12.0)]
        s = oc.simulate(p, bars, 1000)
        self.assertTrue(s.entered)
        self.assertFalse(s.stopped)
        self.assertEqual(s.filled, 500)
        self.assertEqual(s.targets_hit, 2)
        self.assertEqual(s.net_dollars, 750.0)
        self.assertEqual(s.net_pct, 0.15)
        self.assertEqual(s.exit_reason, "hit 2 of 4 targets")
        self.assertEqual(oc.result_of(s.entered, s.stopped, s.targets_hit), "target")
        self.assertEqual(oc.round_n(oc.r_multiple(s.net_pct, s.avg_entry, p.stop), 4), 1.5)
        self.assertEqual((s.session_open, s.session_high, s.session_low, s.session_close), (10.2, 12.1, 9.8, 12.0))
        self.assertEqual((s.max_up, s.max_down), (0.21, -0.02))

    def test_a437_one_entry_plan_buys_everything_at_the_start(self):
        """all 1000 at 10, no add though the row has one; 250 sold at 11 and at 12, the rest at the close 12:
        2750 + 3000 + 6000 - 10000 = +1750"""
        p = oc.PlanLevels()
        p.buy, p.add, p.stop, p.targets, p.one_entry = 10, 9.5, 9, [11, 12, 13, 14], True
        s = oc.simulate(p, [oc.SimBar(0, 10.2, 10.3, 9.4, 10.0), oc.SimBar(60, 10.0, 11.2, 9.8, 11.0),
                            oc.SimBar(120, 11.0, 12.1, 10.9, 12.0)], 1000)
        self.assertEqual(s.filled, 1000)
        self.assertEqual(s.avg_entry, 10.0)
        self.assertEqual(s.net_dollars, 1750.0)
        self.assertEqual(oc.classify(s)[0], "Win")

    def test_simulate_stop_first_and_no_entry(self):
        p = oc.PlanLevels()
        p.buy, p.stop, p.targets = 10, 9, [11]
        s = oc.simulate(p, [oc.SimBar(0, 10, 11.5, 8.5, 9)], 1000)
        self.assertTrue(s.stopped)
        self.assertEqual(s.targets_hit, 0)
        self.assertEqual(s.net_dollars, -500.0)
        self.assertEqual(oc.result_of(s.entered, s.stopped, s.targets_hit), "stop")
        self.assertEqual(oc.classify(s)[0], "Loss (stopped)")
        n = oc.simulate(p, [oc.SimBar(0, 10.5, 10.8, 10.2, 10.6)], 1000)
        self.assertFalse(n.entered)
        self.assertEqual(oc.classify(n)[0], "No entry")
        self.assertEqual(oc.result_of(n.entered, n.stopped, n.targets_hit), "no_entry")

    def test_replay_day_from_archive(self):
        root = scratch("sipconf_replay")
        fx = root + "/fx"
        head = ("DT_Rank,Session_Day,Ticker,Day_Trade_Score,Sessions,Collapse_Risk,Entry_Style,Buy_Start,Add_Price,"
                "Stop_Exit,Sell_Target_1,Sell_Target_2,Sell_Target_3,Sell_Target_4,Warnings,Earnings_Timing\n")
        hist = root + "/screeners/sip/reports/archive/history/"
        put(hist + "sip_daytrade_top10_20261211_092504.csv",
            head + "1,2026-12-11,AAA,72,Pre-market,Low,Full size,10,9.5,9,11,12,13,14,,\n")
        put(hist + "sip_daytrade_top10_20261211_094000.csv",
            head + "1,2026-12-11,ZZZ,99,,Low,Full size,10,9.5,9,11,12,13,14,,\n")
        put(hist + "sip_daytrade_top10_pre_20261211_070001.csv",
            head + "1,2026-12-11,AAA,40,,High,Scale in,10,9.5,9,11,12,13,14,a; b,\n")
        put(fx + "/bars/AAA.json", '[{"t":"2026-12-11T12:10:00Z","o":10.1,"h":10.2,"l":9.95,"c":10.0,"v":100},\n'
            '{"t":"2026-12-11T14:31:00Z","o":10.2,"h":10.3,"l":9.9,"c":10.0,"v":100},\n'
            '{"t":"2026-12-11T14:32:00Z","o":10.0,"h":11.2,"l":9.8,"c":11.0,"v":100},\n'
            '{"t":"2026-12-11T15:30:00Z","o":11.0,"h":12.1,"l":10.9,"c":12.0,"v":100}]')
        src = FixtureSource(fx)
        day = cal.parse_date("2026-12-11")
        lst = oc.find_session_list(root, day, "regular")
        self.assertTrue(lst.have)
        self.assertEqual(oc.rstr(lst.rows[0], "Ticker"), "AAA")       # not the 09:40 list (hindsight)
        pre = oc.find_session_list(root, day, "pre")
        self.assertTrue(pre.have)
        self.assertEqual(pre.list_time, "07:00")
        mid = cal.from_et(day, 580)                                     # 09:40 ET
        d = oc.replay_day(root, src, day, mid, oc.DayOutcomes())
        self.assertEqual(d.sessions["regular"].status, "live")
        self.assertEqual(len(d.sessions["regular"].records), 1)
        self.assertEqual(d.sessions["regular"].records[0].targets_hit, 1)
        self.assertIn("open, marked", d.sessions["regular"].records[0].why)
        self.assertEqual(d.sessions["pre"].status, "final")
        self.assertEqual(d.sessions["pre"].records[0].setup, "Scale in")
        self.assertEqual(d.sessions["pre"].records[0].warnings, 2)
        self.assertEqual(d.sessions["post"].status, "waiting")
        self.assertEqual(d.sessions["night"].status, "no list")
        eod = cal.from_et(day, 21 * 60)
        e = oc.replay_day(root, src, day, eod, d)
        r = e.sessions["regular"].records[0]
        self.assertEqual(e.sessions["regular"].status, "final")
        self.assertEqual(r.result, "target")
        self.assertEqual(r.targets_hit, 2)
        self.assertEqual(r.net_pct, 0.15)
        self.assertEqual(r.setup, "Full size")
        self.assertEqual(r.band, "70+")
        self.assertEqual(e.sessions["post"].status, "no list")
        self.assertTrue(oc.write_day(root + "/out", e)[0])
        back = oc.read_day(root + "/out", "2026-12-11")
        self.assertEqual(back.sessions["regular"].records[0].net_pct, 0.15)
        os.remove(hist + "sip_daytrade_top10_20261211_092504.csv")
        again = oc.replay_day(root, src, day, eod + 3600, back)        # a final session is frozen
        self.assertEqual(len(again.sessions["regular"].records), 1)

    def test_seed_from_the_stock_projects_files(self):
        osa = scratch("sipconf_seed")
        out = osa + "_out"
        head = "DT_Rank,Session_Day,Ticker,Day_Trade_Score,Entry_Style,Buy_Start,Stop_Exit\n"
        put(osa + "/screeners/sip/reports/archive/history/sip_daytrade_top10_20261211_092000.csv",
            head + "1,2026-12-11,AAA,62,Scale in,10,9\n")
        put(osa + "/screeners/sip/validation/learning.jsonl",
            '{"session_day": "2026-12-11", "ticker": "AAA", "rank": 1, "features": {"Collapse_Risk": "Low", '
            '"Warning_Count": 0, "Earnings_Timing": NaN, "Sessions": "Pre-market"}, "outcome": "Win", "net_pct": 0.05, '
            '"net_dollars": 500.0, "targets_hit": 1, "stopped": false, "entered": true, "why": "x", '
            '"predicted_score": 62.0, "shares": 1000}\n')
        put(osa + "/screeners/sip/validation/sip_validation_2026-12-11.csv",
            "DT_Rank,Ticker,Average_Entry,Stop_Exit\n1,AAA,10,9\n")
        put(osa + "/screeners/sip/validation/sip_session_scores.json", json.dumps({"days": {"2026-12-11": {
            "day": "2026-12-11", "sessions": {
                "pre": {"status": "final", "list_time": "07:00", "picks": 2, "missing": [], "trades": [
                    {"Rank": 1, "Ticker": "BBB", "Outcome": "Loss (stopped)", "Why": "y", "Entered": True,
                     "Net_Pct": -0.04, "Net_Dollars": -400.0, "Targets_Hit": 0, "Stopped": True}]},
                "regular": {"status": "final", "list_time": "09:30", "picks": 3, "missing": ["CCC"], "trades": []},
                "post": {"status": "live", "picks": 1, "trades": []}}}}}))
        rep = oc.seed_from_old_osa(osa, out)
        self.assertEqual((rep.learning, rep.with_setup, rep.with_entry, rep.session_trades), (1, 1, 1, 1))
        d = oc.read_day(out, "2026-12-11")
        r = d.sessions["regular"].records[0]
        self.assertEqual(r.setup, "Scale in")
        self.assertEqual(r.band, "55-70")
        self.assertEqual(r.source, "old_osa")
        self.assertEqual(oc.round_n(r.r_mult, 4), 0.5)                 # 0.05 x 10 / (10 - 9)
        self.assertFalse(r.earnings)                                    # NaN is "no earnings"
        self.assertEqual(d.sessions["regular"].picks, 3)
        self.assertEqual(d.sessions["pre"].records[0].result, "stop")
        self.assertNotIn("post", d.sessions)                            # a live session is not seeded


class Model(unittest.TestCase):
    def test_confidence_level_formula(self):
        """win 0.5469 -> 55 x 0.9115 = 50.13; expectancy 0.0157 -> 30 (capped); top band beats the bottom -> 15:
        95.1, High, 309 trades"""
        o = stats(309, 169, 0.5469, 0.0157)
        lo, hi = stats(win_rate=0.5185), stats(win_rate=0.6786)
        lv = conf.confidence_level(o, [("0-40", lo), ("70+", hi)])
        self.assertEqual(lv.score, 95.1)
        self.assertEqual(lv.label, "High")
        self.assertFalse(lv.provisional)
        self.assertEqual(lv.basis, "169 wins in 309 trades")
        few = stats(10, 5, 0.5469, 0.0157)                              # inverted: 5; 10 trades: scaled by 10/20
        p = conf.confidence_level(few, [("0-40", hi), ("70+", lo)])
        self.assertEqual(p.score, oc.round_n((50.1325 + 30 + 5) * 0.5, 1))
        self.assertTrue(p.provisional)
        self.assertEqual(p.label, "Low (provisional)")
        none = conf.confidence_level(conf.Stats(), [])
        self.assertEqual(none.label, "No data")
        self.assertEqual(none.score, 0.0)

    def test_model_on_records(self):
        v = [rec("2026-12-1%d" % (i % 4), "W%d" % i, 0.03, 1, False, 72, "Full size") for i in range(16)]
        v += [rec("2026-12-1%d" % (i % 4), "L%d" % i, -0.02, 0, True, 45, "Scale in") for i in range(8)]
        v.append(rec("2026-12-10", "N0", 0, 0, False, 45, "Scale in", "regular", False))
        seed = [day_of("2026-12-1%d" % d, [r for r in v if r.day == "2026-12-1%d" % d], "old_osa") for d in range(4)]
        pool = conf.build_pool([], seed)
        self.assertEqual(pool.source, "seed")
        picks = [conf.PickIn("regular", "AAA", "Full size", 1, 75), conf.PickIn("regular", "BBB", "Hold off", 2, 50)]
        o = conf.ConfOptions()
        m = conf.build_confidence(pool, picks, [], o)
        ov = m["overall"]
        self.assertEqual((ov["picks"], ov["taken"], ov["wins"]), (25, 24, 16))
        self.assertEqual((ov["win_rate"], ov["expectancy"], ov["target_rate"], ov["stop_rate"]),
                         (0.6667, 0.0133, 0.6667, 0.3333))
        self.assertEqual(m["confidence"]["score"], 96.6)
        self.assertEqual(len(m["calibration"]), 2)
        self.assertEqual(m["days"], 4)
        self.assertEqual(m["picks"][0]["bucket"], "all")
        self.assertFalse(m["picks"][0]["min_sample"])
        b = [x for x in m["buckets"] if x["bucket"] == "Full size|70+"]
        self.assertEqual(len(b), 1)
        self.assertTrue(b[0]["min_sample"])
        self.assertEqual((b[0]["taken"], b[0]["win_rate"], b[0]["avg_r"]), (16, 1.0, 0.3))
        o.min_samples = 10
        m2 = conf.build_confidence(pool, picks, [], o)
        self.assertEqual(m2["picks"][0]["bucket"], "Full size|70+")
        self.assertEqual(m2["picks"][0]["confidence"], 100.0)
        self.assertEqual(m2["picks"][0]["label"], "High")

    def test_min_sample_flag(self):
        v = [rec("2026-12-11", "W%d" % i, 0.03, 1, False, 60) for i in range(5)]
        pool = conf.build_pool([day_of("2026-12-11", v)], [], 100)
        m = conf.build_confidence(pool, [conf.PickIn("regular", "AAA", "Scale in", 1, 60)], [], conf.ConfOptions())
        p = m["picks"][0]
        self.assertTrue(p["min_sample"])
        self.assertEqual((p["bucket"], p["sample"], p["confidence"]), ("all", 5, 25.0))
        self.assertEqual(p["label"], "Low (provisional)")
        self.assertTrue(m["confidence"]["provisional"])
        self.assertTrue(m["overall"]["min_sample"])

    def test_seed_then_own_switch(self):
        seed = [day_of("2026-12-10", [rec("2026-12-10", "AAA", -0.05, 0, True), rec("2026-12-10", "BBB", 0.02, 1, False)],
                       "old_osa")]
        own = [day_of("2026-12-10", [rec("2026-12-10", "AAA", 0.04, 2, False)])]
        p = conf.build_pool(own, seed, 2)
        self.assertEqual((p.source, p.own_taken, len(p.records)), ("seed+osa", 1, 2))
        a = [r for r in p.records if r.symbol == "AAA"][0]
        self.assertEqual((a.source, a.net_pct), ("osa", 0.04))
        own.append(day_of("2026-12-11", [rec("2026-12-11", "CCC", 0.01, 0, False)]))
        q = conf.build_pool(own, seed, 2)
        self.assertEqual((q.source, len(q.records)), ("osa", 2))
        self.assertTrue(all(r.source == "osa" for r in q.records))
        own[1].sessions["regular"].status = "live"                     # a live session is not a result yet
        self.assertEqual(conf.build_pool(own, seed, 2).source, "seed+osa")
        self.assertEqual(conf.build_pool([], seed, 2).source, "seed")

    def test_session_score_formula(self):
        """2 trades, a win of +3% and a loss of -1%, both reached Target 1: 45.83 + 20 + 15 -> 80.8"""
        a, b = rec("2026-12-11", "A", 0.03, 1, False), rec("2026-12-11", "B", -0.01, 1, True)
        self.assertEqual(conf.trade_score([a, b]), 80.8)
        n = rec("2026-12-11", "N", 0, 0, False, 50, "Scale in", "regular", False)
        self.assertIsNone(conf.trade_score([n]))

    def test_file_contract_keys(self):
        root = scratch("sipconf_files")
        v = [rec("2026-12-11", "S%d" % i, 0.01 * (i - 1), i, i == 0, 50) for i in range(3)]
        v.append(rec("2026-12-11", "P0", 0.02, 1, False, 40, "Scale in", "pre"))
        own = [day_of("2026-12-11", v)]
        m = conf.build_confidence(conf.build_pool(own, []), [conf.PickIn("regular", "S0", "Scale in", 1, 50)],
                                  [conf.TraderTrade("Scale in", 0.5, 10)], conf.ConfOptions())
        self.assertEqual(len(conf.write_confidence_files(root, m, "2026-12-11 16:35:00")), 3)
        j, _ = json_io.read_json(root + "/screeners/sip/validation/sip_confidence.json")
        for k in ("overall", "confidence", "calibration", "patterns", "plans", "days", "first_day", "last_day",
                  "records", "schema", "source", "own_taken", "own_min", "min_samples", "buckets", "picks",
                  "trader_check"):
            self.assertIn(k, j)
        for k in ("score", "label", "sample", "provisional", "basis"):
            self.assertIn(k, j["confidence"])
        for k in ("picks", "taken", "wins", "win_rate", "avg_win", "avg_loss", "expectancy", "avg_dollars", "avg_r",
                  "target_rate", "stop_rate", "flat_rate", "min_sample"):
            self.assertIn(k, j["overall"])
        for k in ("collapse_risk", "warning", "session", "earnings", "setup"):
            self.assertIn(k, j["patterns"])
        for k in ("session", "rank", "symbol", "setup", "score", "band", "confidence", "label", "bucket", "sample",
                  "min_sample"):
            self.assertIn(k, j["picks"][0])
        self.assertEqual(j["records"], 3)                               # the regular session only
        self.assertEqual(j["trader_check"][0]["trades"], 1)
        html = read(root + "/screeners/sip/validation/sip_confidence.inc.html")
        self.assertIn("osa-ring", html)
        self.assertIn("<span>confidence</span>", html)
        self.assertNotIn("learn", html)
        self.assertNotIn("Scale-in", html)
        self.assertEqual(j["schema"], "sip_confidence/2")
        store = conf.build_session_scores(own, [], "2026-12-11 16:12")
        self.assertEqual(len(conf.write_session_score_files(root, store, "2026-12-11 16:12:00")), 4)
        s, _ = json_io.read_json(root + "/screeners/sip/validation/sip_session_scores.json")
        for k in ("days", "updated", "shares", "averages"):
            self.assertIn(k, s)
        d = s["days"]["2026-12-11"]
        for k in ("day", "sessions", "combined", "updated"):
            self.assertIn(k, d)
        for k in ("phase", "label", "status", "list_time", "updated", "trades", "missing", "picks", "taken", "wins",
                  "win_rate", "avg_result", "net_dollars", "score", "final"):
            self.assertIn(k, d["sessions"]["regular"])
        for k in ("Rank", "Ticker", "Outcome", "Why", "Entered", "Net_Pct", "Net_Dollars", "Targets_Hit", "Stopped",
                  "Result", "R"):
            self.assertIn(k, d["sessions"]["regular"]["trades"][0])
        self.assertEqual(d["combined"]["picks"], 4)
        self.assertIn("sessions_scored", d["combined"])
        for k in ("night", "pre", "regular", "post", "day"):
            self.assertIn(k, s["averages"])
        self.assertNotIn(" sh</dt>", read(root + "/screeners/sip/validation/sip_session_scores_public.inc.html"))

    def test_nan_reads_as_no_value(self):
        self.assertTrue(math.isnan(oc.num({"x": "nan"}, "x")))
        self.assertEqual(oc.score_band(NAN), "")


def files_under(root):
    out = []
    for d, _, names in os.walk(root):
        for n in names:
            out.append(os.path.relpath(os.path.join(d, n), root))
    return sorted(out)


class SyntheticParity(unittest.TestCase):
    def test_steps_and_files_byte_equal(self):
        out = scratch("sipconf_parity")
        make_scenario.build(out)
        got = make_scenario.run_steps(out, [sys.executable, "-m", "osa.data.sip.cli"])
        want = json.loads(read(os.path.join(SYN, "expected", "steps.json")))
        self.assertEqual(sorted(got), sorted(want))
        for k in sorted(want, key=lambda s: int(s[4:])):
            self.assertEqual(got[k], want[k], k + " " + " ".join(make_scenario.STEPS[int(k[4:])]))
        exp = os.path.join(SYN, "expected")
        listed = [p for p in files_under(exp) if p != "steps.json"]
        self.assertGreater(len(listed), 10)
        for sub in ("prod_root/staging/osa_data/screeners/sip/validation", "prod_root/staging/osa_data/all_stocks", "prod_root/var"):
            self.assertEqual(files_under(os.path.join(out, sub)), files_under(os.path.join(exp, sub)), sub)
        for p in listed:
            self.assertEqual(read(os.path.join(out, p)), read(os.path.join(exp, p)), p)
        # the confidence score of the last step, as the reference engine computed it
        m = json.loads(read(os.path.join(out, "prod_root/staging/osa_data/screeners/sip/validation/sip_confidence.json")))
        self.assertEqual(m["confidence"], json.loads(want["step9"].split("\n", 1)[1])["confidence"])


class CommandLine(unittest.TestCase):
    """the reference engine's command test: a day's list replayed on fixture bars into the outcome store, the
    confidence and session score files in the staging root, the stock project's data refused as a target"""

    def sh(self, tmp, argv, **env):
        e = dict(os.environ)
        e.update({"OSA_PUBLIC_DATA": tmp + "/prod_root", "OSA_PUBLIC_OSA_DATA": tmp + "/osa", "HOME": tmp + "/home"})
        for k, v in env.items():
            e[k] = v
        p = subprocess.run([sys.executable, "-m", "osa.data.sip.cli"] + argv, cwd=REPO, env=e,
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120)
        return p.returncode, p.stdout.decode("utf-8")

    def test_validate_session_scores_and_refusals(self):
        tmp = scratch("sipconf_cli")
        os.makedirs(tmp + "/osa")
        st = tmp + "/prod_root/staging/osa_data"
        head = ("DT_Rank,Session_Day,Ticker,Day_Trade_Score,Entry_Style,Buy_Start,Add_Price,Stop_Exit,Sell_Target_1,"
                "Sell_Target_2,Sell_Target_3,Sell_Target_4")
        put(st + "/screeners/sip/reports/archive/history/sip_daytrade_top10_20261211_092504.csv",
            head + "\n1,2026-12-11,AAA,72,Full size,10,9.5,9,11,12,13,14\n")
        put(st + "/screeners/sip/reports/sip_daytrade_top10.csv", head + "\n1,2026-12-14,AAA,72,Full size,10,9.5,9,11,"
                                                                       "12,13,14\n")
        put(tmp + "/fx/bars/AAA.json", '[{"t":"2026-12-11T14:31:00Z","o":10.2,"h":10.3,"l":9.9,"c":10.0,"v":1},'
            '{"t":"2026-12-11T14:32:00Z","o":10.0,"h":11.2,"l":9.8,"c":11.0,"v":1},\n'
            ' {"t":"2026-12-11T15:30:00Z","o":11.0,"h":12.1,"l":10.9,"c":12.0,"v":1}]\n')
        rc, out = self.sh(tmp, ["validate", "--day", "2026-12-11", "--bars", tmp + "/fx", "--now", "1797040800"])
        self.assertEqual(rc, 0)
        self.assertIn('"regular"', out)
        self.assertIn('"net_pct": 0.15', read(tmp + "/prod_root/var/sip/outcomes/days/2026-12-11.json"))
        v = st + "/screeners/sip/validation/"
        for f in ("sip_confidence.json", "sip_confidence.inc.html", "sip_confidence.html"):
            self.assertGreater(os.path.getsize(v + f), 0, f)
        self.assertIn('"label": "Very low (provisional)"', read(v + "sip_confidence.json"))
        self.assertIn('"symbol": "AAA"', read(v + "sip_confidence.json"))
        # the day validation pages, and the public copy without the dollar total
        for f in ("sip_validation_2026-12-11.csv", "sip_validation_latest.inc.html", "sip_validation_2026-12-11.inc.html",
                  "sip_validation_latest_public.inc.html", "sip_validation_2026-12-11_public.inc.html",
                  "sip_validation_latest.html"):
            self.assertGreater(os.path.getsize(v + f), 0, f)
        self.assertIn("Net on 1,000 shares each: 750.00", read(v + "sip_validation_latest.inc.html"))
        self.assertNotIn("Net on", read(v + "sip_validation_latest_public.inc.html"))
        self.assertIn("\n1,2026-12-11,AAA,72.0,,Win,0.15,750.0,500,10.0,hit 2 of 4 targets,",
                      read(v + "sip_validation_2026-12-11.csv"))
        self.assertTrue(os.path.exists(st + "/var/internal/screeners/sip/validation/sip_validation_2026-12-11.csv"))
        rc, _ = self.sh(tmp, ["session_scores", "--day", "2026-12-11", "--bars", tmp + "/fx", "--now", "1797040800"])
        self.assertEqual(rc, 0)
        for f in ("sip_session_scores.json", "sip_session_scores.inc.html", "sip_session_scores_public.inc.html",
                  "sip_session_scores.html"):
            self.assertGreater(os.path.getsize(v + f), 0, f)
        self.assertGreater(os.path.getsize(st + "/all_stocks/osa_sip_validate_last_update.txt"), 0)
        self.assertGreater(os.path.getsize(st + "/all_stocks/osa_sip_session_scores_last_update.txt"), 0)
        self.assertIn('"score": 100.0', read(v + "sip_session_scores.json"))
        self.assertEqual(self.sh(tmp, ["confidence", "--data", tmp + "/osa"])[0], 2)     # the stock project's data
        self.assertEqual(self.sh(tmp, ["seed-outcomes"], OSA_PUBLIC_OSA_DATA="", HOME=tmp + "/home")[0], 2)
        self.assertEqual(self.sh(tmp, ["confidence"], OSA_PUBLIC_DATA="")[0], 2)      # no data root


if __name__ == "__main__":
    unittest.main()
