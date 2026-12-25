# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The news/hot files (osa.data.news.hot) on a synthetic day. tests/fixtures/news/hot: 1 minute bars (12/11
15:30-20:00, 12/14), snapshots, overnight snapshots, store lines and facts, every ticker, name and headline invented
and every price and volume scaled per symbol (the shape of a real session, none of its values). expected/: what the
reference engine's `news hot ... --recorded` wrote for the passes of passes.json (make_goldens.sh), with each pass's
exit code and output line (passes.txt); recorded/: two watch files (inputs) and the gap plan the reference engine made
from them alone (folder paths written as /data/osa_data)."""
import json
import os
import shutil
import time
import unittest

from osa.calendar import market as cal
from osa.core import json_io
from osa.data.news.hot import (Bar, FileMarket, defaults, detect_runners, evaluate, fired_from, load_facts, may_fire,
                                py_dumps_indent1, run_pass, runner_inputs, store_catalyst, window_of)
from tests.scen import REPO, scratch

FX = REPO + "/tests/fixtures/news/hot"


def slurp(p):
    return json_io.read_text(p) or ""


def same(a, b, at, skip=()):
    """field-equal: same keys in the same order, numbers equal to 1e-9 (relative); returns "" or the difference"""
    num = (int, float)
    if isinstance(a, num) and isinstance(b, num) and not isinstance(a, bool) and not isinstance(b, bool):
        return "" if abs(a - b) <= 1e-9 * max(1.0, abs(b)) else "%s: %r vs %r" % (at, a, b)
    if type(a) is not type(b) and not (isinstance(a, num) and isinstance(b, num)):
        return "%s: %.80r vs %.80r" % (at, a, b)
    if isinstance(a, dict):
        if list(a) != list(b):
            return "%s: keys %s vs %s" % (at, list(a), list(b))
        for k in a:
            if k in skip:
                continue
            w = same(a[k], b[k], at + "." + k, skip)
            if w:
                return w
        return ""
    if isinstance(a, list):
        if len(a) != len(b):
            return "%s: %d vs %d entries" % (at, len(a), len(b))
        for i, (x, y) in enumerate(zip(a, b)):
            w = same(x, y, "%s[%d]" % (at, i), skip)
            if w:
                return w
        return ""
    return "" if a == b else "%s: %.80r vs %.80r" % (at, a, b)


def flat(s0, frm, to, c, v, vw):
    return [Bar(s0 + i * 60, c, c, c, c, v, vw) for i in range(frm, to)]


def flt_of(facts):
    def f(sym):
        v = facts.get(sym)
        x = v.get("float_shares") if isinstance(v, dict) else None
        return float(x) if isinstance(x, (int, float)) and not isinstance(x, bool) else 0.0
    return f


def run_fixture(root):
    m = FileMarket(FX + "/bars", FX + "/snapshots", FX + "/assets.json")
    facts = load_facts(FX + "/facts.json")
    cfg = defaults()
    runners = {}
    for p in json.loads(slurp(FX + "/passes.json")):
        at = float(p["at"])
        now = int(at)
        if p["kind"] == "runners":
            runners[p["name"]] = detect_runners(root, runner_inputs(FX + "/items", now, {}), facts, {}, m, at)
            continue
        r = run_pass(root, now, cfg, p["kind"], m, lambda s, since, now=now: store_catalyst(FX + "/items", s, since, now),
                     flt_of(facts), True)
        assert r.error == "", r.error
    return runners


class Hot(unittest.TestCase):
    def test_trigger_rule_on_canned_bars(self):
        cfg = defaults()
        s0 = 1796720400
        b = flat(s0, 0, 60, 1.00, 2000, 1.00) + flat(s0, 60, 65, 1.10, 11000, 1.08)
        e = evaluate(b, 1.10, 1.00, s0, s0 + 65 * 60, cfg)
        self.assertTrue(e.trigger and e.recent > 0.09 and e.ratio > 3)
        b = flat(s0, 0, 60, 1.00, 200, 1.00) + flat(s0, 60, 65, 1.10, 1800, 1.08)
        self.assertFalse(evaluate(b, 1.10, 1.00, s0, s0 + 65 * 60, cfg).trigger)
        b = [Bar(s0, 1.40, 1.40, 1.40, 1.40, 30000, 1.40), Bar(s0 + 60, 1.45, 1.45, 1.45, 1.45, 20000, 1.44)]
        e = evaluate(b, 1.45, 1.00, s0, s0 + 120, cfg)
        self.assertTrue(e.trigger and e.moving)
        self.assertEqual(e.ratio, 99.0)
        b = flat(s0, 0, 60, 0.80, 2000, 0.80) + flat(s0, 60, 65, 0.90, 30000, 0.90)
        self.assertFalse(evaluate(b, 0.90, 1.00, s0, s0 + 65 * 60, cfg).trigger)
        self.assertEqual(window_of("04:00-09:30,16:00-20:00", 4 * 60), "pre")
        self.assertEqual(window_of("04:00-09:30,16:00-20:00", 9 * 60 + 30), "")
        self.assertEqual(window_of("04:00-09:30,16:00-20:00", 19 * 60 + 59), "post")
        self.assertEqual(window_of("09:30-16:00", 10 * 60), "regular")

    def test_fired_state_is_read_back_from_the_triggers_file(self):
        root = scratch("hot_fired")
        p = root + "/pm.jsonl"
        json_io.atomic_write(p, '{"symbol": "ABC", "last": 2.0, "time": "2026-12-14T09:10:00Z", "n": 1}\n'
                                '{"symbol": "OLD", "last": 2.0, "time": "2026-12-11T21:10:00Z", "n": 1}\n')
        f = fired_from(p, "2026-12-14")
        cfg = defaults()
        t = cal.parse_time("2026-12-14T09:10:00Z")
        self.assertTrue("ABC" in f and "OLD" not in f)
        self.assertFalse(may_fire(f, "ABC", 2.2, t + 3600, cfg))
        self.assertFalse(may_fire(f, "ABC", 2.4, t + 300, cfg))
        self.assertTrue(may_fire(f, "ABC", 2.4, t + 600, cfg))
        self.assertTrue(may_fire(f, "NEW", 1.0, t, cfg))
        f["ABC"].n = 3
        self.assertFalse(may_fire(f, "ABC", 9.0, t + 3600, cfg))

    def test_indent1_is_pythons(self):
        d = json.loads('{"a": 1, "b": [], "c": [{"x": 1.5, "y": null}], "d": {}, "e": "\\u00e9"}')
        self.assertEqual(py_dumps_indent1(d), '{\n "a": 1,\n "b": [],\n "c": [\n  {\n   "x": 1.5,\n   "y": null\n  }\n ],\n'
                                              ' "d": {},\n "e": "\\u00e9"\n}')

    def test_no_live_snapshots_without_the_market_data_port(self):
        root = scratch("hot_live")
        now = cal.from_et(cal.parse_date("2026-12-14"), 4 * 60 + 5)
        r = run_pass(root, now, defaults(), "minute", FileMarket(FX + "/bars", "", ""), None, None, True)
        self.assertIn("market data port", r.error)
        self.assertFalse(os.path.exists(root + "/news/hot/pm_triggers.jsonl"))

    def test_every_file_field_equal_on_the_recorded_day(self):
        root = scratch("hot_parity")
        runners = run_fixture(root)
        exp, hot = FX + "/expected", root + "/news/hot"
        a = [l for l in slurp(hot + "/pm_triggers.jsonl").split("\n") if l]
        b = [l for l in slurp(exp + "/pm_triggers.jsonl").split("\n") if l]
        self.assertEqual(len(a), len(b))
        self.assertGreaterEqual(len(b), 20)
        for n, (x, y) in enumerate(zip(a, b), 1):
            self.assertEqual(same(json.loads(x), json.loads(y), "pm_triggers line %d" % n), "")
        for sub in ("ah_watch", "gap_plan"):
            names = sorted(os.listdir(exp + "/" + sub))
            self.assertEqual(sorted(os.listdir(hot + "/" + sub)), names)
            for name in names:
                x = json.loads(slurp(hot + "/" + sub + "/" + name))
                y = json.loads(slurp(exp + "/" + sub + "/" + name))
                if sub == "gap_plan":
                    for k in ("after_hours_file", "overnight_file"):
                        self.assertEqual(os.path.basename(x[k]), os.path.basename(y[k]))
                    self.assertTrue(y["ranked"])
                self.assertEqual(same(x, y, name, ("after_hours_file", "overnight_file")), "")
        self.assertEqual(len(runners), 2)
        for name, doc in runners.items():
            self.assertEqual(same(doc, json.loads(slurp(exp + "/" + name)), name, ("seconds",)), "")
        self.assertTrue(slurp(hot + "/runners.json").startswith("{\n "))

    def test_the_cli_passes_equal_the_reference(self):
        """`news hot KIND --recorded FX --at AT --out ROOT`, every pass of passes.json: the exit code and the output line
        the reference engine printed (expected/passes.txt), then the files field-equal as above"""
        import io
        from osa.data.news.hot import hot_main
        root = scratch("hot_cli")
        prod_root = scratch("hot_cli_prod_root")
        got = []
        for p in json.loads(slurp(FX + "/passes.json")):
            at = repr(p["at"]) if isinstance(p["at"], float) else str(p["at"])
            out = io.StringIO()
            rc = hot_main(prod_root, {"--recorded": FX, "--at": at, "--out": root}, [p["kind"]], out=out, err=io.StringIO())
            got.append("%s %s rc=%d %s" % (p["kind"], at, rc, out.getvalue()))
        want = slurp(FX + "/expected/passes.txt").splitlines(True)
        self.assertEqual(len(got), len(want))
        for g, w in zip(got, want):
            self.assertEqual(g, w)
        a = [l for l in slurp(root + "/news/hot/pm_triggers.jsonl").split("\n") if l]
        b = [l for l in slurp(FX + "/expected/pm_triggers.jsonl").split("\n") if l]
        self.assertEqual(len(a), len(b))
        for n, (x, y) in enumerate(zip(a, b), 1):
            self.assertEqual(same(json.loads(x), json.loads(y), "pm_triggers line %d" % n), "")

    def test_what_the_trading_tool_reads_is_there(self):
        root = scratch("hot_ott")
        run_fixture(root)
        hot = root + "/news/hot"
        r = json.loads(slurp(hot + "/runners.json"))
        self.assertTrue(isinstance(r["at"], str) and len(r["at"]) == 20)
        for x in r["runners"]:
            self.assertTrue(isinstance(x["Ticker"], str) and isinstance(x["Last"], float) and
                            isinstance(x["Runner_Score"], int) and isinstance(x["Runner_Reasons"], str))
        plans = overnight = ah = 0
        for n in os.listdir(hot + "/gap_plan"):
            self.assertEqual(len(n), 15)
            g = json.loads(slurp(hot + "/gap_plan/" + n))
            self.assertIsInstance(g["made"], str)
            for x in g["ranked"]:
                self.assertIsInstance(x["symbol"], str)
            plans += 1
        for n in os.listdir(hot + "/ah_watch"):
            if n.startswith("closes_"):
                continue
            if n.startswith("overnight_"):
                self.assertEqual(len(n), 25)
                overnight += 1
            else:
                ah += 1
            for s in json.loads(slurp(hot + "/ah_watch/" + n))["symbols"].values():
                self.assertTrue(isinstance(s["first"], str) and isinstance(s["close"], (int, float)) and
                                isinstance(s["day"], (int, float)) and isinstance(s["dollars"], (int, float)))
        self.assertEqual((plans, overnight, ah), (1, 1, 1))   # A98: the Sunday night only (Friday 12/11 has none)
        trig, _ = json_io.read_jsonl(hot + "/pm_triggers.jsonl")
        for l in trig:
            self.assertTrue(l["trigger"] is True and isinstance(l["symbol"], str) and isinstance(l["time"], str) and
                            isinstance(l["phase"], str))
        ev, _ = json_io.read_jsonl(root + "/news/bus/events.jsonl")
        spikes = sum(1 for l in ev if l["kind"] == "spike" and l["source"] == "pm_trigger_1m")
        plan_events = sum(1 for l in ev if l["kind"] == "gap_plan" and l["source"] == "pm_gap_plan")
        self.assertEqual((spikes, plan_events), (len(trig), 1))
        w, _ = json_io.read_json(root + "/news/bus/wake")
        self.assertIn("kind", w)

    def test_gap_plan_from_recorded_watch_files(self):
        root = scratch("hot_recorded")
        os.makedirs(root + "/news/hot/ah_watch")
        shutil.copyfile(FX + "/recorded/2026-12-11.json", root + "/news/hot/ah_watch/2026-12-11.json")
        shutil.copyfile(FX + "/recorded/overnight_2026-12-13.json", root + "/news/hot/ah_watch/overnight_2026-12-13.json")
        m = FileMarket(FX + "/bars", FX + "/snapshots", FX + "/assets.json")
        facts = load_facts(FX + "/facts.json")
        now = cal.from_et(cal.parse_date("2026-12-14"), 4 * 60 + 1) + 11
        r = run_pass(root, now, defaults(), "minute", m,
                     lambda s, since: store_catalyst(FX + "/items", s, since, now), flt_of(facts), False)
        self.assertEqual(r.error, "")
        self.assertIsInstance(r.gap_plan, dict)
        rec = json.loads(slurp(FX + "/recorded/gap_plan_2026-12-14.json"))
        mine = {x["symbol"]: x for x in r.gap_plan["ranked"]}
        compared = 0
        for x in rec["ranked"]:
            frm = [f for f in x["from"] if f != "04:00 prints"]
            if not frm:
                continue
            a = mine.get(x["symbol"])
            self.assertIsNotNone(a, x["symbol"])
            for k in ("after_hours", "overnight", "catalyst"):
                self.assertEqual(same(a[k], x[k], x["symbol"] + "." + k), "")
            self.assertEqual([f for f in a["from"] if f != "04:00 prints"], frm)
            self.assertEqual(same(a["points"]["catalyst"], x["points"]["catalyst"], x["symbol"]), "")
            compared += 1
        self.assertGreaterEqual(compared, 10)

    def test_snapshots_files(self):
        d = scratch("hot_live_snaps")
        json_io.atomic_write(d + "/sip/1797000000.json",
                             '{"_source": "recorded", "AAA": {"latestTrade": {"p": 5.5, "t": "2026-12-11T14:59:00Z"},'
                             ' "dailyBar": {"t": "2026-12-11T05:00:00Z", "c": 5.5, "v": 100000, "vw": 5.2},'
                             ' "prevDailyBar": {"c": 4.0}}}')
        m = FileMarket("", d, d + "/assets.json")
        m.max_age_sec = 600
        s, why = m.snapshots("sip", 1797000300)
        self.assertEqual(list(s), ["AAA"])
        self.assertTrue(s["AAA"].prev_c == 4.0 and s["AAA"].last == 5.5)
        s, why = m.snapshots("sip", 1797000601)
        self.assertIsNone(s)
        self.assertIn("older than 600 s", why)
        self.assertIsNone(m.snapshots("boats", 1797000300)[0])


    def test_boats_waits_outside_the_overnight_session_and_before_its_first_snapshots(self):
        # the reference worker runs the overnight scan only 20:00-04:00 ET; the job runs all day: before 20:00, and in
        # the session's first BOATS_WAIT_SEC while the newest boats snapshots are the last session's (or none), the
        # pass is ok with a "waiting" note and writes nothing; after that a missing or stale snapshot is an error
        from osa.data.news.hot import run_pass
        root = scratch("hot_boats_wait")
        snaps = root + "/snaps"
        d = cal.parse_date("2026-12-15")
        json_io.atomic_write(root + "/news/hot/ah_watch/closes_2026-12-15.json", '{"AAA": 4.0}')
        last_night = cal.from_et(d, 3 * 60 + 55)   # the last session's last snapshot
        json_io.atomic_write(snaps + "/boats/%d.json" % last_night, '{"AAA": {"latestTrade": {"p": 4.0}}}')
        m = FileMarket("", snaps, "")
        m.max_age_sec = 600

        def run(now, r=root, mk=m):
            return run_pass(r, now, defaults(), "boats", mk, None, None, False)

        for minute in (4 * 60, 12 * 60, 19 * 60 + 55):   # outside the session: waiting
            r = run(cal.from_et(d, minute))
            self.assertEqual(r.error, "")
            self.assertIn("waiting: the overnight session", r.note)
        r = run(cal.from_et(d, 20 * 60 + 5))   # no snapshot of this session yet: waiting
        self.assertEqual(r.error, "")
        self.assertIn("no boats snapshots since", r.note)
        r = run(cal.from_et(d, 20 * 60 + 11))   # past the wait: the morning's snapshot is stale
        self.assertEqual(r.note, "")
        self.assertIn("older than 600 s", r.error)
        self.assertFalse(os.path.exists(root + "/news/hot/ah_watch/overnight_2026-12-15.json"))
        t = cal.from_et(d, 20 * 60 + 2)   # the session's first snapshot at 20:02: the 20:05 pass scans it
        json_io.atomic_write(snaps + "/boats/%d.json" % t,
                             '{"AAA": {"latestTrade": {"p": 5.0, "t": "2026-12-16T01:02:00Z"}, "dailyBar": '
                             '{"t": "2026-12-16T01:00:00Z", "c": 5.0, "v": 100000, "vw": 5.0}}}')
        r = run(cal.from_et(d, 20 * 60 + 5))
        self.assertEqual((r.error, r.note, r.scanned), ("", "", 1))
        self.assertTrue(os.path.exists(root + "/news/hot/ah_watch/overnight_2026-12-15.json"))
        r = run(cal.from_et(cal.parse_date("2026-12-16"), 3 * 60))   # 03:00, the 20:02 snapshot 7 h old: stale
        self.assertIn("older than 600 s", r.error)
        root2 = scratch("hot_boats_none")   # a dir with no file at all, past the wait: the error names it
        os.makedirs(root2 + "/snaps/boats", exist_ok=True)
        json_io.atomic_write(root2 + "/news/hot/ah_watch/closes_2026-12-15.json", '{"AAA": 4.0}')
        m2 = FileMarket("", root2 + "/snaps", "")
        self.assertTrue(run(cal.from_et(d, 20 * 60 + 3), root2, m2).note.startswith("waiting"))
        r = run(cal.from_et(d, 20 * 60 + 30), root2, m2)
        self.assertIn("no boats snapshots at or before", r.error)

    def test_boats_skips_a_night_with_no_overnight_session(self):
        # A98, the 12/19 feed test: Friday 20:00 to Sunday 20:00 and the night before a holiday the overnight venue
        # does not trade and the snapshots job asks nothing: the pass is ok with a "skipped: no overnight session" note
        # and writes nothing; Sunday night (before Monday) a stale snapshot is an error again
        from osa.data.news.hot import run_pass
        root = scratch("hot_boats_closed")
        snaps = root + "/snaps"
        for d in ("2026-12-18", "2026-12-19", "2026-12-20", "2026-12-21", "2026-12-24"):
            json_io.atomic_write(root + "/news/hot/ah_watch/closes_%s.json" % d, '{"AAA": 4.0}')
        thu_night = cal.from_et(cal.parse_date("2026-12-16"), 21 * 60 + 45)
        json_io.atomic_write(snaps + "/boats/%d.json" % thu_night, '{"AAA": {"latestTrade": {"p": 4.0}}}')
        m = FileMarket("", snaps, "")
        m.max_age_sec = 600

        def run(day, minute):
            return run_pass(root, cal.from_et(cal.parse_date(day), minute), defaults(), "boats", m, None, None, False)

        for day, minute in (("2026-12-18", 21 * 60), ("2026-12-19", 55), ("2026-12-19", 85), ("2026-12-19", 22 * 60),
                            ("2026-12-20", 2 * 60), ("2026-12-24", 21 * 60), ("2026-12-25", 3 * 60)):
            r = run(day, minute)
            self.assertEqual(r.error, "")
            self.assertTrue(r.note.startswith("skipped: no overnight session"), r.note)
        self.assertIn("2026-12-19 is not a trading day", run("2026-12-19", 55).note)
        self.assertIn("2026-12-25 is not a trading day", run("2026-12-24", 21 * 60).note)
        r = run("2026-12-20", 21 * 60)   # Sunday 21:00 (Monday trades): the session is open, the old snapshot is stale
        self.assertEqual(r.note, "")
        self.assertIn("older than 600 s", r.error)
        self.assertIn("older than 600 s", run("2026-12-21", 21 * 60).error)
        for d in ("2026-12-18", "2026-12-19", "2026-12-24"):
            self.assertFalse(os.path.exists(root + "/news/hot/ah_watch/overnight_%s.json" % d))


if __name__ == "__main__":
    unittest.main()
