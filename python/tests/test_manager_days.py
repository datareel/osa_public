# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The manager's day handling, twin of the prod test_manager cases: a plan row is traded from the minute it was
first seen (A198), manual requests to a core that is not trading are answered at once, the day's core symbols are
published (A123), a core that throws is stopped alone (A141), held entries replay and a restart tries again (A268),
an earlier unfinished day is finished first (A144), a disabled core still manages what it carried in (A267), and
restarts after the close carry the positions once (12/24). Scratch folders only; no AI model is called (the stub)."""
import inspect
import json
import os
import unittest

from osa.calendar import market as cal
from osa.core import json_io
from osa.core.types import px
from osa.manager.sip_manager import SipManager, day_symbols_path
from osa.trading.session import Session
from tests import scen
from tests.test_manager import HDR, World, ai_core, bars_file, iso_z, put_core, repo_core, run

DAY = "2026-12-11"


def first_minute_with(inputs, sym):
    for r in json_io.read_jsonl(inputs)[0]:
        if r.get("type") != "minute":
            continue
        for x in r.get("rows") or []:
            if x.get("ticker") == sym:
                return r["m"]
    return -1


def edit_core(prod_root, name, **kw):
    path = os.path.join(prod_root, "cores", name, "core.json")
    j, why = json_io.read_json(path)
    assert j is not None, why
    j.update(kw)
    json_io.atomic_write(path, json.dumps(j, indent=2))


class AiCarry:
    """An AI core "b" whose 04:01 plan buys 100 AAA at 10.00 on 12/11 (stop 9.00, target 12.00), carried out; on
    12/14 AAA opens the 10:00 bar at 12.10, so the target sells it there (+210.00)."""

    def __init__(self, n):
        self.d1, self.d2 = scen.day(), cal.parse_date("2026-12-14")
        self.w = World(n, core=False)
        ai_core(self.w, memory=False)
        plan = {"schema": "trade_plan/1", "day": DAY,
                "entries": [{"ticker": "AAA", "buy": 10.00, "stop": 9.00, "target": 12.00, "shares": 100}]}
        json_io.append_jsonl(os.path.join(self.w.prod_root, "cores/b/2026-12-11/inputs.jsonl"),
                             {"type": "ai", "t": cal.from_et(self.d1, 241), "ok": True, "fresh": True,
                              "decision": plan, "cost_usd": 0.0, "error": ""})
        bars_file(os.path.join(self.w.osa, "var/osa_sip/cache/bars1m/2026-12-14/AAA.json"), self.d2,
                  lambda m: 10.5 if m < 10 * 60 else 12.1 if m == 10 * 60 else 11.5)

    @staticmethod
    def run(m, d, frm, to):
        for mm in range(frm, to + 1):
            m.cycle(cal.from_et(d, mm) + 30)

    def journal(self, day):
        return self.w.journal("b", day)

    def records(self, day, typ):
        rows, _ = json_io.read_jsonl(os.path.join(self.w.prod_root, "cores/b", day, "journal.jsonl"))
        return [r for r in rows if r.get("type") == typ]


SHORT_HDR = "Side,Ticker,Short_Score,Short_Entry,Stop_Cover,Cover_Target_1,Direction\n"


class LeftoverShort(unittest.TestCase):
    """12/25: a short the day-end flatten could not cover (its bars stopped at 13:00) was booked as covered at 20:00 at
    its last price, seven hours old. It is carried and covered at the next session's first real price, as a long is.
    Here: 265 QZSH sold short at 4.38 at 12:30 on 12/11 (stop 5.32: 250 / 0.94), the last bar at 13:00 at 4.505."""
    d2, d3 = cal.parse_date("2026-12-14"), cal.parse_date("2026-12-15")

    def world(self, n):
        w = World(n, core=False)
        j = repo_core("short_bias")
        j["enabled"] = True
        j["osa_core"] = "x"
        put_core(w.prod_root, "a", j)
        self.plan(w, "short,QZSH,60,4.38,5.32,3.86,Bearish\n")
        self.bars(w, scen.day(), [(570, 749, 4.30), (750, 779, 4.38), (780, 780, 4.505)])
        return w

    @staticmethod
    def plan(w, rows):
        json_io.atomic_write(os.path.join(w.osa, "cores/x/screeners/sip/reports/sip_daytrade_short_top10.csv"),
                             SHORT_HDR + rows)

    @staticmethod
    def bars(w, day, runs):
        a = [{"t": iso_z(cal.from_et(day, m)), "o": p, "h": p, "l": p, "c": p, "v": 100}
             for lo, hi, p in runs for m in range(lo, hi + 1)]
        json_io.atomic_write(os.path.join(w.osa, "var/osa_sip/cache/bars1m", cal.iso(day), "QZSH.json"), json.dumps(a))

    @staticmethod
    def quote(w, day, m, bid, ask):
        t = cal.from_et(day, m) + 5
        json_io.atomic_write(os.path.join(w.osa, "market/snapshots/sip/%d.json" % t), json.dumps(
            {"_source": "alpaca_sip", "QZSH": {"latestQuote": {"bp": bid, "ap": ask, "t": iso_z(t - 3)}}}))

    @staticmethod
    def rows(w, day, typ):
        return [r for r in json_io.read_jsonl(os.path.join(w.prod_root, "cores/a", day, "journal.jsonl"))[0]
                if r.get("type") == typ]

    @staticmethod
    def alerts(w, key):
        return sum(1 for r in json_io.read_jsonl(os.path.join(w.prod_root, "var/alerts.jsonl"))[0] if r.get("key") == key)

    def first_day(self, w):
        m = SipManager(w.opts())
        AiCarry.run(m, scen.day(), 240, 1205)
        self.plan(w, "")
        return m

    def test_covered_at_the_next_sessions_first_bar(self):
        w = self.world("mgd_short_bar")
        self.bars(w, self.d2, [(580, 959, 4.70)])
        AiCarry.run(self.first_day(w), self.d2, 240, 1205)
        self.assertEqual(len(w.fills()), 1)
        self.assertTrue(w.fills()[0].startswith("SHORT 265@4.38 s1"), w.fills())
        out = self.rows(w, DAY, "carry_out")
        self.assertEqual([(r["symbol"], r["side"], r["qty"], r["cost"], r["last"], r["plan"]) for r in out],
                         [("QZSH", "short", 265, px(4.38) * 265, px(4.505), {"exit": "next_bar"})])
        self.assertEqual(self.alerts(w, "carried:a:2026-12-11:QZSH"), 1)
        s1, _ = json_io.read_json(os.path.join(w.prod_root, "cores/a", DAY, "summary.json"))
        self.assertEqual([(c["symbol"], c["side"]) for c in s1["carried"]], [("QZSH", "short")])
        f = w.fills(day="2026-12-14")
        self.assertEqual(len(f), 1)
        self.assertTrue(f[0].startswith("COVER 265@4.7 carried"), f)
        snap = self.rows(w, "2026-12-14", "snapshot")[-1]
        self.assertEqual((snap["realized"], snap["cash"]), (-px(0.32) * 265, px(25000) - px(0.32) * 265))
        self.assertEqual(self.rows(w, "2026-12-14", "carry_out"), [])

    def test_covered_at_the_first_quotes_ask_also_after_a_restart(self):
        one, two = self.world("mgd_short_q1"), self.world("mgd_short_q2")
        for w in (one, two):
            for m in range(570, 631):
                self.quote(w, self.d2, m, 4.60, 4.66)
        AiCarry.run(self.first_day(one), self.d2, 240, 1205)
        fl = self.rows(one, "2026-12-14", "fill")
        self.assertEqual([(r["side"], r["qty"], r["price"], r["exit_via"], r["t"]) for r in fl],
                         [("COVER", 265, px(4.66), "quote_carried", cal.from_et(self.d2, 570))])
        AiCarry.run(self.first_day(two), self.d2, 240, 600)
        os.rename(os.path.join(two.osa, "market/snapshots"), os.path.join(two.osa, "market/snapshots_gone"))
        AiCarry.run(SipManager(two.opts()), self.d2, 601, 1205)
        self.assertEqual(one.journal(day="2026-12-14"), two.journal(day="2026-12-14"))

    def test_carried_again_is_escalated_then_covered(self):
        w = self.world("mgd_short_again")
        self.bars(w, self.d3, [(570, 959, 4.20)])
        m = self.first_day(w)
        AiCarry.run(m, self.d2, 240, 1205)
        AiCarry.run(m, self.d3, 240, 1205)
        self.assertEqual(w.fills(day="2026-12-14"), [])
        self.assertEqual(self.rows(w, "2026-12-14", "carry_out")[0]["plan"], {"exit": "next_bar", "carried": 2})
        self.assertEqual(self.alerts(w, "carried_again:a:2026-12-14:QZSH"), 1)
        self.assertTrue(w.fills(day="2026-12-15")[0].startswith("COVER 265@4.2 carried"))

    def test_a_pinned_restart_keeps_the_waiting_cover(self):
        w = self.world("mgd_short_pin")
        self.bars(w, self.d2, [(660, 959, 4.70)])
        AiCarry.run(self.first_day(w), self.d2, 240, 600)
        # a row the replay does not write: the replay differs, so the journal is pinned
        json_io.append_jsonl(os.path.join(w.prod_root, "cores/a/2026-12-14/journal.jsonl"),
                             {"type": "test_marker", "time": "2026-12-14T10:00:00"})
        AiCarry.run(SipManager(w.opts()), self.d2, 601, 1205)
        self.assertEqual(len(self.rows(w, "2026-12-14", "replay_pinned")), 1)
        f = w.fills(day="2026-12-14")
        self.assertEqual(len(f), 1)
        self.assertTrue(f[0].startswith("COVER 265@4.7 carried"), f)

    def test_an_ai_cores_short_is_carried_with_its_record(self):
        # sold short at 10.00 (stop 11.60), covered at the next session's first bar 10.50: -50.00, R -0.3125; no alert
        c = AiCarry("mgd_short_ai")
        j, _ = json_io.read_json(os.path.join(c.w.prod_root, "cores/b/core.json"))
        j["ai"]["memory"] = True
        j["settings"]["allow_short"] = True
        put_core(c.w.prod_root, "b", j)
        inp = os.path.join(c.w.prod_root, "cores/b/2026-12-11/inputs.jsonl")
        rec = json_io.read_jsonl(inp)[0][0]
        rec["decision"]["entries"] = [{"ticker": "AAA", "side": "short", "buy": 10.00, "stop": 11.60, "target": 8.00,
                                       "shares": 100}]
        json_io.atomic_write(inp, json.dumps(rec) + "\n")
        m = SipManager(c.w.opts())
        c.run(m, c.d1, 240, 1205)
        c.run(m, c.d2, 240, 1205)
        self.assertEqual([r["side"] for r in c.records(DAY, "fill")], ["SHORT"])
        self.assertEqual([(r["side"], r["price"], r["tag"]) for r in c.records("2026-12-14", "fill")],
                         [("COVER", px(10.5), "carried")])
        self.assertEqual(self.alerts(c.w, "carried:b:2026-12-11:AAA"), 0)
        tr = []
        for root, _, files in os.walk(os.path.join(c.w.prod_root, "cores/b")):
            if "trades.jsonl" in files:
                tr += json_io.read_jsonl(os.path.join(root, "trades.jsonl"))[0]
        self.assertEqual([(t["side"], t["pnl"]) for t in tr], [("short", -50.0)])
        self.assertAlmostEqual(tr[0]["r_mult"], -0.3125, delta=0.005)
        self.assertGreater(tr[0]["entered"], 0)


class RowTiming(unittest.TestCase):
    def test_plan_row_waits_for_the_minute_it_was_seen(self):
        w = World("mgd_rowtime")
        run(SipManager(w.opts()), w, 4 * 60, 11 * 60)
        inp = os.path.join(w.prod_root, "cores/a", DAY, "inputs.jsonl")
        self.assertEqual(first_minute_with(inp, "BBB"), 10 * 60)
        aaa = first_minute_with(inp, "AAA")
        self.assertTrue(4 * 60 <= aaa < 4 * 60 + 5, aaa)
        self.assertIn('"type":"rows_seen"', (json_io.read_text(inp) or "").replace(" ", ""))

    def test_late_start_does_not_use_the_plan_early(self):
        w = World("mgd_late")
        run(SipManager(w.opts()), w, 9 * 60 + 20, 11 * 60)
        self.assertEqual(first_minute_with(os.path.join(w.prod_root, "cores/a", DAY, "inputs.jsonl"), "AAA"), 9 * 60 + 20)

    def test_restart_keeps_a_row_not_yet_traded(self):
        one, two = World("mgd_keep_one"), World("mgd_keep_two")
        run(SipManager(one.opts()), one, 4 * 60, 20 * 60 + 5)
        run(SipManager(two.opts()), two, 4 * 60, 10 * 60)   # stops at 10:00:30: BBB read, its minute not traded
        run(SipManager(two.opts()), two, 10 * 60 + 1, 20 * 60 + 5)
        self.assertIn("BBB", one.journal())
        self.assertEqual(one.journal(), two.journal())

    def test_restart_trades_a_row_that_came_while_down(self):
        w = World("mgd_down")
        run(SipManager(w.opts()), w, 4 * 60, 9 * 60 + 58)
        w.plan(HDR + "AAA,10.00,,9.50,11.00,12.00,2,50,Bullish\nBBB,5.00,,4.80,5.60,5.60,3,60,Bullish\n")
        m = SipManager(w.opts())
        for mm in range(10 * 60 + 5, 20 * 60 + 6):
            m.cycle(cal.from_et(scen.day(), mm) + 30)
        self.assertIn("BBB", w.journal())


class ManualAnswers(unittest.TestCase):
    @staticmethod
    def ask(w):
        r = {"schema": "manual_order/1", "id": "20261212T100000-ab12", "core": "a", "created": "",
             "action": "buy", "symbol": "AAA", "shares": 10, "limit": 10.00, "stop": 9.50, "note": "test"}
        json_io.atomic_write(os.path.join(w.prod_root, "cores/a/manual/requests/20261212T100000-ab12.json"), json.dumps(r))

    @staticmethod
    def answer(w):
        done, _ = json_io.read_json(os.path.join(w.prod_root, "cores/a/manual/done/20261212T100000-ab12.json"))
        if done is None:
            return "(none)"
        return "%s: %s" % (done["result"].get("status", ""), done["result"].get("reason", ""))

    def test_answered_when_the_core_is_not_trading(self):
        sat = World("mgd_manual_sat")
        self.ask(sat)
        SipManager(sat.opts()).cycle(cal.from_et(cal.parse_date("2026-12-12"), 10 * 60) + 30)
        self.assertEqual(self.answer(sat), "refused: not trading: today is not a trading day")
        off = World("mgd_manual_off")
        edit_core(off.prod_root, "a", enabled=False)
        self.ask(off)
        SipManager(off.opts()).cycle(cal.from_et(scen.day(), 10 * 60) + 30)
        self.assertEqual(self.answer(off), "refused: not trading: the core is disabled")


class DayHandling(unittest.TestCase):
    def test_publishes_day_core_symbols(self):
        w = World("mgd_daysyms")
        m = SipManager(w.opts())
        run(m, w, 4 * 60, 9 * 60 + 40)
        j, why = json_io.read_json(day_symbols_path(w.prod_root))
        self.assertIsNotNone(j, why)
        self.assertEqual(j.get("schema"), "day_symbols/1")
        self.assertEqual(j["symbols"], ["AAA"])
        self.assertEqual(j["cores"]["a"], ["AAA"])
        run(m, w, 9 * 60 + 41, 16 * 60 + 5)
        j, _ = json_io.read_json(day_symbols_path(w.prod_root))
        self.assertEqual(j["symbols"], [])

    def test_a_core_that_throws_is_stopped_alone(self):
        w = World("mgd_throw")
        j, _ = json_io.read_json(os.path.join(w.prod_root, "cores/a/core.json"))
        j["name"] = "b"
        json_io.atomic_write(os.path.join(w.prod_root, "cores/b/core.json"), json.dumps(j, indent=2))
        json_io.append_jsonl(os.path.join(w.prod_root, "cores/b", DAY, "inputs.jsonl"),
                             {"type": "minute", "m": "bad", "bars": [], "rows": []})
        m = SipManager(w.opts())
        run(m, w, 4 * 60, 20 * 60 + 5)   # must not raise
        s, _ = json_io.read_json(os.path.join(w.prod_root, "cores/a", DAY, "summary.json"))
        self.assertEqual(s["round_trips"], 2)
        self.assertFalse(os.path.exists(os.path.join(w.prod_root, "cores/b", DAY, "summary.json")))
        self.assertFalse(os.path.exists(os.path.join(w.prod_root, "var/ready/full_virtual_session.ok")))
        keys = [r.get("key", "") for r in json_io.read_jsonl(os.path.join(w.prod_root, "var/alerts.jsonl"))[0]]
        self.assertEqual(keys.count("core_exception:b:" + DAY), 1)
        n = sum(1 for k in keys if k.startswith("core_exception:b:" + DAY))
        self.assertTrue(15 <= n <= 24, n)
        st = m.status(cal.from_et(scen.day(), 20 * 60 + 6))
        flags = st["health"]["flags"]
        self.assertTrue(any(f.startswith("core b: error (") and "the day's start failed" in f
                            and "new entries held" in f for f in flags), flags)

    def test_a268_held_entries_replay_and_a_restart_tries_again(self):
        one, two = World("mgd_a268a"), World("mgd_a268b")
        run(SipManager(one.opts()), one, 4 * 60, 12 * 60)
        run(SipManager(two.opts()), two, 4 * 60, 9 * 60 + 45)
        inp = os.path.join(two.prod_root, "cores/a", DAY, "inputs.jsonl")
        last = 240
        for r in json_io.read_jsonl(inp)[0]:
            if r.get("type") == "minute":
                last = r["m"]
        json_io.append_jsonl(inp, {"type": "entries_held", "held": True, "m": last, "why": "trading failed: test"})
        run(SipManager(two.opts()), two, 9 * 60 + 46, 12 * 60)
        self.assertTrue(one.fills())
        self.assertEqual(one.fills(), two.fills())
        dec = [r for r in json_io.read_jsonl(os.path.join(two.prod_root, "cores/a", DAY, "decisions.jsonl"))[0]
               if r.get("type") == "entries_held"]
        self.assertEqual(sum(1 for r in dec if r.get("held")), 1)
        self.assertEqual(sum(1 for r in dec if not r.get("held")), 1)
        rec = [r for r in json_io.read_jsonl(inp)[0] if r.get("type") == "entries_held" and not r.get("held", True)]
        self.assertEqual(len(rec), 1)   # the release is recorded: a later restart replays it


class Carries(unittest.TestCase):
    def test_finishes_an_earlier_day_left_unfinished(self):
        one, two = AiCarry("mgd_late1"), AiCarry("mgd_late2")
        m = SipManager(one.w.opts())
        one.run(m, one.d1, 4 * 60, 20 * 60 + 5)
        one.run(m, one.d2, 4 * 60, 20 * 60 + 5)
        two.run(SipManager(two.w.opts()), two.d1, 4 * 60, 11 * 60)   # down from 11:00 on day 1 ...
        self.assertFalse(os.path.exists(os.path.join(two.w.prod_root, "cores/b", DAY, "summary.json")))
        two.run(SipManager(two.w.opts()), two.d2, 4 * 60, 20 * 60 + 5)   # ... until day 2
        s1, why = json_io.read_json(os.path.join(two.w.prod_root, "cores/b", DAY, "summary.json"))
        self.assertIsNotNone(s1, why)
        self.assertEqual([(c["symbol"], c["qty"]) for c in s1["carried"]], [("AAA", 100)])
        self.assertTrue(one.journal("2026-12-14"))
        self.assertEqual(one.journal("2026-12-14"), two.journal("2026-12-14"))
        keys = [r.get("key", "") for r in json_io.read_jsonl(os.path.join(two.w.prod_root, "var/alerts.jsonl"))[0]]
        self.assertEqual(keys.count("late_finish:b:" + DAY), 1)

    def test_a267_a_disabled_core_still_manages_what_it_carried_in(self):
        one = AiCarry("mgd_a267")
        m = SipManager(one.w.opts())
        one.run(m, one.d1, 4 * 60, 20 * 60 + 5)
        edit_core(one.w.prod_root, "b", enabled=False)
        one.run(m, one.d2, 4 * 60, 20 * 60 + 5)
        cin = one.records("2026-12-14", "carry_in")
        self.assertEqual(cin[-1]["qty"], 100)
        f2 = one.w.fills("b", "2026-12-14")
        self.assertTrue(len(f2) == 1 and f2[0].startswith("SELL 100@12.1 t1"), f2)
        s2, _ = json_io.read_json(os.path.join(one.w.prod_root, "cores/b/2026-12-14/summary.json"))
        self.assertEqual(s2["round_trips"], 1)
        one.run(m, cal.parse_date("2026-12-15"), 4 * 60, 5 * 60)   # nothing carried out of day 2: no day 3
        self.assertFalse(os.path.exists(os.path.join(one.w.prod_root, "cores/b/2026-12-15")))

    # the fix is in the session (cfa9c35: end_of_day writes the day end once, carried_out takes the first day end's
    # records); this test waits for the session port
    @unittest.skipUnless("day_ended" in inspect.getsource(Session), "needs the cfa9c35 session day end once")
    def test_restarts_after_the_close_carry_the_positions_once(self):
        one, two = AiCarry("mgd_carry_rs1"), AiCarry("mgd_carry_rs2")
        m = SipManager(one.w.opts())
        one.run(m, one.d1, 4 * 60, 20 * 60 + 5)
        one.run(m, one.d2, 4 * 60, 20 * 60 + 5)
        two.run(SipManager(two.w.opts()), two.d1, 4 * 60, 20 * 60 + 5)
        for k in range(3):   # three restarts after the close, each a few cycles
            two.run(SipManager(two.w.opts()), two.d1, 20 * 60 + 6 + 3 * k, 20 * 60 + 8 + 3 * k)
        self.assertEqual(len(two.records(DAY, "carry_out")), 1)
        self.assertEqual(len(two.records(DAY, "snapshot")), 1)
        s1, _ = json_io.read_json(os.path.join(two.w.prod_root, "cores/b", DAY, "summary.json"))
        self.assertEqual([c["qty"] for c in s1["carried"]], [100])
        two.run(SipManager(two.w.opts()), two.d2, 4 * 60, 20 * 60 + 5)
        cin = two.records("2026-12-14", "carry_in")
        self.assertEqual(len(cin), 1)
        self.assertEqual(sum(r.get("qty", 0) for r in cin), 100)
        self.assertTrue(one.journal("2026-12-14"))
        self.assertEqual(one.journal("2026-12-14"), two.journal("2026-12-14"))
        s2, _ = json_io.read_json(os.path.join(two.w.prod_root, "cores/b/2026-12-14/summary.json"))
        self.assertEqual(s2["realized"], 210.0)


if __name__ == "__main__":
    unittest.main()
