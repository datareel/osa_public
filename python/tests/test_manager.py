# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The manager on a simulated clock over engine-shaped files: it trades each finished minute from the bar cache and
the core's plan CSV, applies a core.json change on the next cycle, a restart rebuilds the day from inputs.jsonl to the
same journal, a full clean session writes the ready marker, and a HALT holds new entries from its own time. Every
folder is a scratch folder; no AI model is called (the stub)."""
import json
import os
import time
import unittest

from osa.calendar import market as cal
from osa.core import json_io
from osa.core.types import px
from osa.live.switches import clear_halt, halt_on, halt_since, set_halt
from osa.manager.sip_manager import ManagerOptions, SipManager, from_record, inputs_record
from osa.settings.settings import load_core_file, simple_owned_keys
from osa.store.market_source import PlanRow
from osa.trading.session import Session
from tests import scen

HDR = "Ticker,Buy_Start,Add_Price,Stop_Exit,Sell_Target_1,Sell_Target_2,Reward_Risk,Day_Trade_Score,Direction\n"
PLAN_A = HDR + "AAA,10.00,,9.50,11.00,12.00,2,50,Bullish\n"
PLAN_AB = PLAN_A + "BBB,5.00,,4.80,5.60,5.60,3,60,Bullish\n"


def iso_z(t):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))


def bars_file(path, day, price_of):
    a = []
    for m in range(9 * 60 + 30, 16 * 60):
        p = price_of(m)
        a.append({"t": iso_z(cal.from_et(day, m)), "o": p, "h": p, "l": p, "c": p, "v": 100})
    json_io.atomic_write(path, json.dumps(a))


def repo_core(name):
    j, why = json_io.read_json(os.path.join(scen.REPO, "cores", name, "core.json"))
    assert j is not None, why
    return j


def put_core(prod_root, name, j):
    j = dict(j)
    j["name"] = name
    json_io.atomic_write(os.path.join(prod_root, "cores", name, "core.json"), json.dumps(j, indent=2))


class World:
    """Core "a" (open_momentum on osa_core x); AAA 10.00 from 09:30, 11.05 at 10:30, then 10.50; BBB flat 5.00."""

    def __init__(self, n, core=True):
        self.osa = scen.scratch(n + "_osa")
        self.prod_root = scen.scratch(n + "_prod_root")
        os.makedirs(os.path.join(self.osa, "cores/x/screeners/sip/reports"))
        if core:
            j = repo_core("open_momentum")
            j["osa_core"] = "x"
            put_core(self.prod_root, "a", j)
        self.plan(PLAN_A)
        cache = os.path.join(self.osa, "var/osa_sip/cache/bars1m/2026-12-11")
        bars_file(cache + "/AAA.json", scen.day(),
                  lambda m: 10.0 if m < 10 * 60 + 30 else 11.05 if m == 10 * 60 + 30 else 10.5)
        bars_file(cache + "/BBB.json", scen.day(), lambda m: 5.0)

    def plan(self, text):
        json_io.atomic_write(os.path.join(self.osa, "cores/x/screeners/sip/reports/sip_daytrade_top10.csv"), text)

    def opts(self, **kw):
        o = ManagerOptions(prod_data=self.prod_root, osa_data=self.osa, run_jobs=False)
        for k, v in kw.items():
            setattr(o, k, v)
        return o

    def journal(self, core="a", day="2026-12-11"):
        return json_io.read_text(os.path.join(self.prod_root, "cores", core, day, "journal.jsonl")) or ""

    def fills(self, core="a", day="2026-12-11"):
        return scen.fills(os.path.join(self.prod_root, "cores", core, day))


def run(m, w, frm, to):
    """Cycles every 60 s from `frm` to `to` (ET minutes of 12/11); at 10:00 the plan CSV gains BBB."""
    for mm in range(frm, to + 1):
        if mm == 10 * 60:
            w.plan(PLAN_AB)
        m.cycle(cal.from_et(scen.day(), mm) + 30)


def ai_core(w, name="b", memory=True):
    j = repo_core("ai_trader")
    j["osa_core"] = "x"
    j["ai"]["backend"] = "stub"
    if not memory:
        j["ai"]["memory"] = False
    put_core(w.prod_root, name, j)


class Manager(unittest.TestCase):
    def test_trades_a_live_day(self):
        w = World("mg_day")
        m = SipManager(w.opts())
        run(m, w, 4 * 60, 20 * 60 + 5)
        f = w.fills()
        # AAA: 500 (risk 250 / 0.50) bought 09:35; BBB seen at 10:00: 250 / 0.20 = 1250 shares
        self.assertTrue(f and f[0] == "BUY 500@10.0 b1", f)
        self.assertTrue(any(x.startswith("BUY 1250@5.0") for x in f), f)
        s, _ = json_io.read_json(os.path.join(w.prod_root, "cores/a/2026-12-11/summary.json"))
        self.assertEqual(s["round_trips"], 2)
        marker = json_io.read_text(os.path.join(w.prod_root, "var/ready/full_virtual_session.ok")) or ""
        self.assertTrue(marker.startswith("2026-12-11"))

    def test_restart_rebuilds_the_same_day(self):
        one, two = World("mg_one"), World("mg_two")
        run(SipManager(one.opts()), one, 4 * 60, 20 * 60 + 5)
        run(SipManager(two.opts()), two, 4 * 60, 11 * 60)              # the manager stops at 11:00 ...
        run(SipManager(two.opts()), two, 11 * 60 + 1, 20 * 60 + 5)     # ... and a new one goes on
        self.assertTrue(one.journal())
        self.assertEqual(one.journal(), two.journal())

    def test_gives_an_ai_core_its_memory(self):
        # one daily review record (skipped: the stub has no review); a restart does not review twice
        w = World("mg_ai")
        ai_core(w)
        run(SipManager(w.opts()), w, 4 * 60, 17 * 60)
        run(SipManager(w.opts()), w, 17 * 60 + 1, 20 * 60 + 5)
        self.assertTrue(os.path.isdir(os.path.join(w.prod_root, "cores/b/memory")))
        self.assertFalse(os.path.exists(os.path.join(w.prod_root, "cores/a/memory")))   # a rules core has none
        r, _ = json_io.read_jsonl(os.path.join(w.prod_root, "cores/b/memory/reviews.jsonl"))
        self.assertEqual(len(r), 1)
        self.assertEqual((r[0]["day"], r[0]["result"]), ("2026-12-11", "skipped"))

    def test_ai_virtual_holds_overnight(self):
        # Day 1 (Fri 12/11): the AI's plan at 04:01 (recorded in inputs.jsonl, as a restart replays it) buys 100 AAA
        # at 10.00 (stop 9.00, target 12.00); neither is reached, so it is carried out. Day 2 (Mon 12/14): carried in
        # with its stop and target; AAA opens the 10:00 bar at 12.10: the target fills at that open, +210.00.
        d1, d2 = scen.day(), cal.parse_date("2026-12-14")

        def setup(n):
            w = World(n, core=False)
            ai_core(w, memory=False)
            plan = {"schema": "trade_plan/1", "day": "2026-12-11",
                    "entries": [{"ticker": "AAA", "buy": 10.00, "stop": 9.00, "target": 12.00, "shares": 100}]}
            json_io.append_jsonl(os.path.join(w.prod_root, "cores/b/2026-12-11/inputs.jsonl"),
                                 {"type": "ai", "t": cal.from_et(d1, 241), "ok": True, "fresh": True, "decision": plan,
                                  "cost_usd": 0.0, "error": ""})
            bars_file(os.path.join(w.osa, "var/osa_sip/cache/bars1m/2026-12-14/AAA.json"), d2,
                      lambda m: 10.5 if m < 10 * 60 else 12.1 if m == 10 * 60 else 11.5)
            return w

        def go(m, d, frm, to):
            for mm in range(frm, to + 1):
                m.cycle(cal.from_et(d, mm) + 30)

        one, two = setup("mg_carry1"), setup("mg_carry2")
        m = SipManager(one.opts())
        go(m, d1, 4 * 60, 20 * 60 + 5)
        go(m, d2, 4 * 60, 20 * 60 + 5)
        f1 = one.fills("b")
        self.assertTrue(len(f1) == 1 and f1[0].startswith("BUY 100@10.0"), f1)
        snap = out = None
        for r in json_io.read_jsonl(os.path.join(one.prod_root, "cores/b/2026-12-11/journal.jsonl"))[0]:
            if r.get("type") == "snapshot":
                snap = r
            if r.get("type") == "carry_out":
                out = r
        self.assertEqual(snap["cash"], px(24000.0))
        self.assertEqual(snap["realized"], 0)
        self.assertEqual((out["qty"], out["cost"]), (100, px(1000.0)))
        self.assertEqual((out["plan"]["stop"], out["plan"]["t1"]), (px(9.0), px(12.0)))
        s1, _ = json_io.read_json(os.path.join(one.prod_root, "cores/b/2026-12-11/summary.json"))
        self.assertEqual(s1["round_trips"], 0)
        self.assertEqual((s1["carried"][0]["symbol"], s1["carried"][0]["qty"]), ("AAA", 100))
        cin = [r for r in json_io.read_jsonl(os.path.join(one.prod_root, "cores/b/2026-12-14/journal.jsonl"))[0]
               if r.get("type") == "carry_in"]
        self.assertEqual((cin[0]["from_day"], cin[0]["qty"]), ("2026-12-11", 100))
        f2 = one.fills("b", "2026-12-14")
        self.assertTrue(len(f2) == 1 and f2[0].startswith("SELL 100@12.1 t1"), f2)
        s2, _ = json_io.read_json(os.path.join(one.prod_root, "cores/b/2026-12-14/summary.json"))
        self.assertEqual((s2["round_trips"], s2["realized"]), (1, 210.0))
        self.assertNotIn("carried", s2)
        # the same two days with a restart at 11:00 on day 2: the same journals
        m = SipManager(two.opts())
        go(m, d1, 4 * 60, 20 * 60 + 5)
        go(m, d2, 4 * 60, 11 * 60)
        go(SipManager(two.opts()), d2, 11 * 60 + 1, 20 * 60 + 5)
        self.assertTrue(one.journal("b", "2026-12-14"))
        self.assertEqual(one.journal("b", "2026-12-11"), two.journal("b", "2026-12-11"))
        self.assertEqual(one.journal("b", "2026-12-14"), two.journal("b", "2026-12-14"))
        # the session's own recovery (a restart in the same day) applies the carry_in too
        cfg, errs = load_core_file(os.path.join(one.prod_root, "cores/b/core.json"))
        self.assertIsNotNone(cfg, errs)
        rs = Session(cfg, os.path.join(one.prod_root, "cores/b/2026-12-14"), d2)
        self.assertTrue(rs.recover().ok)
        self.assertEqual(rs.day_state().cash, px(25210.0))
        self.assertEqual(rs.day_state().realized, px(210.0))
        self.assertTrue(len(rs.day_state().closed) == 1 and rs.day_state().closed[0].pnl == px(210.0))

    def test_does_not_send_past_minutes_to_the_ai(self):
        # a manager started at 14:00 replays the day from 04:00, but the AI is not asked about minutes already past
        w = World("mg_ai_past")
        ai_core(w)
        o = w.opts()
        first = cal.from_et(scen.day(), 14 * 60) + 30
        run(SipManager(o), w, 14 * 60, 15 * 60)
        past = asked = 0
        for r in json_io.read_jsonl(os.path.join(w.prod_root, "cores/b/2026-12-11/inputs.jsonl"))[0]:
            if r.get("type") != "ai":
                continue
            not_asked = (r.get("error") or "").startswith("not asked")
            self.assertEqual(not_asked, first - r["t"] > o.lag_sec + 600, r)
            if not_asked:
                past += 1
            else:
                asked += 1
        self.assertGreater(past, 10)
        self.assertGreater(asked, 3)

    def test_applies_a_config_change_next_cycle(self):
        w = World("mg_cfg")
        m = SipManager(w.opts())
        run(m, w, 4 * 60, 9 * 60 + 50)
        j, _ = json_io.read_json(os.path.join(w.prod_root, "cores/a/core.json"))
        j["settings"]["max_risk_per_trade"] = 100   # BBB at 10:00: 100 / 0.20 = 500 shares
        put_core(w.prod_root, "a", j)
        run(m, w, 9 * 60 + 51, 20 * 60 + 5)
        self.assertTrue(any(x.startswith("BUY 500@5.0") for x in w.fills()), w.fills())
        cfg = [r for r in json_io.read_jsonl(os.path.join(w.prod_root, "cores/a/2026-12-11/journal.jsonl"))[0]
               if r.get("type") == "config"]
        self.assertEqual(len(cfg), 1)

    def test_restart_replays_a_config_change(self):
        def edit(w):
            j, _ = json_io.read_json(os.path.join(w.prod_root, "cores/a/core.json"))
            j["settings"]["max_risk_per_trade"] = 100
            put_core(w.prod_root, "a", j)
        one, two = World("mg_rcfg1"), World("mg_rcfg2")
        m = SipManager(one.opts())
        run(m, one, 4 * 60, 9 * 60 + 50)
        edit(one)
        run(m, one, 9 * 60 + 51, 20 * 60 + 5)
        m = SipManager(two.opts())
        run(m, two, 4 * 60, 9 * 60 + 50)
        edit(two)
        run(m, two, 9 * 60 + 51, 11 * 60)
        run(SipManager(two.opts()), two, 11 * 60 + 1, 20 * 60 + 5)
        self.assertTrue(one.journal())
        self.assertEqual(one.journal(), two.journal())

    def test_switches_model_in_the_day(self):
        w = World("mg_model")
        m = SipManager(w.opts())
        run(m, w, 4 * 60, 8 * 60)
        j, _ = json_io.read_json(os.path.join(w.prod_root, "cores/a/core.json"))
        j["model"] = "simple_rules"
        for k in simple_owned_keys():
            j["settings"].pop(k, None)
        put_core(w.prod_root, "a", j)
        run(m, w, 8 * 60 + 1, 20 * 60 + 5)
        self.assertTrue(any(r.get("type") == "config" and "model now simple_rules" in json.dumps(r)
                            for r in json_io.read_jsonl(os.path.join(w.prod_root, "cores/a/2026-12-11/journal.jsonl"))[0]))
        self.assertNotEqual(m.days()["a"].strategy.name(), "sip_rules")

    def test_ignores_rows_for_another_day(self):
        w = World("mg_sday")
        w.plan("Ticker,Session_Day,Buy_Start,Stop_Exit,Sell_Target_1,Sell_Target_2,Direction\n"
               "AAA,2026-12-14,10.00,9.50,11.00,12.00,Bullish\nBBB,2026-12-11,5.00,4.80,5.60,5.60,Bullish\n")
        m = SipManager(w.opts())
        for mm in range(4 * 60, 11 * 60 + 1):
            m.cycle(cal.from_et(scen.day(), mm) + 30)
        f = w.fills()
        self.assertTrue(len(f) == 1 and f[0].startswith("BUY 1250@5.0"), f)   # only BBB (12/11)

    def test_skips_a_holiday(self):
        w = World("mg_hol")
        m = SipManager(w.opts())
        m.cycle(cal.from_et(cal.parse_date("2026-12-25"), 10 * 60))
        self.assertEqual(m.days(), {})

    def test_halt_holds_virtual_entries(self):
        # BBB (seen at 10:00) is not bought under a HALT set at 09:50; AAA, bought at 09:35 before it, keeps its
        # stop and target. A restart after the HALT rebuilds the same journal (the HALT applies from its own time).
        one, two = World("mg_halt_one"), World("mg_halt_two")
        for w in (one, two):
            ok, err = set_halt(w.prod_root, "test", cal.from_et(scen.day(), 9 * 60 + 50))
            self.assertTrue(ok, err)
        run(SipManager(one.opts()), one, 4 * 60, 11 * 60)
        f = one.fills()
        self.assertTrue(f and f[0] == "BUY 500@10.0 b1", f)
        self.assertFalse(any(x.startswith("BUY 1250@5.0") for x in f), f)
        self.assertIn("HALT", one.journal())
        run(SipManager(two.opts()), two, 4 * 60, 10 * 60 + 10)
        run(SipManager(two.opts()), two, 10 * 60 + 11, 11 * 60)
        self.assertEqual(one.journal(), two.journal())


class LateBars(unittest.TestCase):
    def test_late_bars_only_for_stocks_followed_minute_by_minute(self):
        # 12/24: a stock that left the list and rejoins it is reread with the feed's refill of its day. The minutes
        # refilled from before it left are no late bars (nothing followed it in between); a gap the refill fills for a
        # stock followed minute by minute still is (A199)
        from osa.manager.sip_manager import LiveSource
        osa = scen.scratch("late_rejoin")
        day = scen.day()
        d = os.path.join(osa, "var/osa_sip/cache/bars1m", cal.iso(day))
        bump = [1100000000]

        def write(sym, minutes):
            a = [{"t": iso_z(cal.from_et(day, m)), "o": 5.0, "h": 5.0, "l": 5.0, "c": 5.0, "v": 100} for m in minutes]
            f = os.path.join(d, sym + ".json")
            json_io.atomic_write(f, json.dumps(a))
            os.utime(f, (bump[0], bump[0]))
            bump[0] += 10
        src = LiveSource(osa, osa + "/plan.csv")
        t0 = 10 * 60
        write("QZFL", [t0, t0 + 1, t0 + 3])   # followed every minute; 10:02 missing
        write("QZRJ", [t0])                   # followed 10:00-10:02, then off the list, back at 10:10
        for m in range(t0, t0 + 3):
            src.bars_at(day, cal.from_et(day, m), {"QZFL", "QZRJ"})
        src.bars_at(day, cal.from_et(day, t0 + 3), {"QZFL"})
        write("QZFL", [t0, t0 + 1, t0 + 2, t0 + 3, t0 + 4])   # the refill brings 10:02
        write("QZRJ", list(range(t0, t0 + 11)))              # QZRJ's refill: 10:00 .. 10:10
        for m in range(t0 + 4, t0 + 10):
            src.bars_at(day, cal.from_et(day, m), {"QZFL"})
        late = src.take_late()
        self.assertEqual([(s, b.t) for s, b in late], [("QZFL", cal.from_et(day, t0 + 2))])
        src.bars_at(day, cal.from_et(day, t0 + 10), {"QZFL", "QZRJ"})   # QZRJ rejoins: no late bars
        self.assertEqual(src.take_late(), [])


def _borrow_core(w):
    j = json_io.read_json(os.path.join(w.prod_root, "cores/a/core.json"))[0]
    j["settings"]["allow_short"] = True
    j["settings"]["shortable_check_since"] = "2026-12-11 00:00"
    json_io.atomic_write(os.path.join(w.prod_root, "cores/a/core.json"), json.dumps(j, indent=2))


def _borrow_records(w):
    return [r for r in json_io.read_jsonl(os.path.join(w.prod_root, "cores/a/2026-12-11/inputs.jsonl"))[0]
            if isinstance(r, dict) and r.get("type") == "borrow"]


class Borrow(unittest.TestCase):
    def test_borrow_list_read_until_the_days_list_is_seen(self):
        # a live core that may sell short starts its day at 04:00:01 with no asset list of that day (refreshed at
        # 04:02): an unknown reading is kept from 04:01; the next cycle after the refresh keeps that day's list from
        # the next minute it trades, and no reading after it. A restart writes nothing new. A day whose list never
        # comes is warned once, after borrow_list_warn_after (04:30)
        w = World("mg_borrow")
        _borrow_core(w)
        o = w.opts()
        SipManager(o).cycle(cal.from_et(scen.day(), 4 * 60) + 1)   # 04:00:01: no list yet
        b = _borrow_records(w)
        self.assertEqual(len(b), 1)
        self.assertFalse(b[0]["known"])
        self.assertEqual(b[0]["at"], cal.from_et(scen.day(), 4 * 60 + 1))   # the 04:00 minute's orders on
        m = SipManager(o)   # a restart at 04:01:30 (before the refresh): the unknown reading stands, nothing new
        m.cycle(cal.from_et(scen.day(), 4 * 60 + 1) + 30)
        self.assertEqual(len(_borrow_records(w)), 1)
        assets = os.path.join(w.osa, "var/osa_sip/cache/alpaca_assets.json")   # refreshed at 04:02:03
        json_io.atomic_write(assets, json.dumps([{"symbol": "QZSH", "shortable": False, "easy_to_borrow": False},
                                                 {"symbol": "QZOK", "shortable": True, "easy_to_borrow": True}]))
        refreshed = cal.from_et(scen.day(), 4 * 60 + 2) + 3
        os.utime(assets, (refreshed, refreshed))
        m.cycle(cal.from_et(scen.day(), 4 * 60 + 3) + 20)   # 04:03:20: the day's list
        b = _borrow_records(w)
        self.assertEqual(len(b), 2)
        self.assertTrue(b[1]["known"])
        self.assertEqual(b[1]["not_shortable"], ["QZSH"])
        self.assertEqual(b[1]["asof"], "2026-12-11T04:02:03")
        # the next minute to trade at 04:03:20 is still 04:00: its orders, dated 04:01, are the first it applies to
        self.assertEqual(b[1]["at"], cal.from_et(scen.day(), 4 * 60 + 1))
        SipManager(o).cycle(cal.from_et(scen.day(), 4 * 60 + 5))   # a restart: the readings are the day's record
        self.assertEqual(len(_borrow_records(w)), 2)
        alerts = json_io.read_jsonl(os.path.join(w.prod_root, "var/alerts.jsonl"))[0]
        self.assertFalse([r for r in alerts if str(r.get("key", "")).startswith("borrow_list:")])   # before 04:30
        n = World("mg_borrow_never")
        _borrow_core(n)
        m = SipManager(n.opts())
        for mm in (4 * 60, 4 * 60 + 29, 4 * 60 + 31, 4 * 60 + 40):
            m.cycle(cal.from_et(scen.day(), mm) + 1)
        alerts = json_io.read_jsonl(os.path.join(n.prod_root, "var/alerts.jsonl"))[0]
        self.assertEqual(len([r for r in alerts if r.get("key") == "borrow_list:2026-12-11"]), 1)
        self.assertEqual(len(_borrow_records(n)), 1)   # one unknown reading, not one a cycle

    def test_a_clean_list_is_known(self):
        # 3617b02: today's list where every stock is shortable is known (status "shortable"), not "unknown", and
        # raises no warning; an empty or unreadable file is not a list
        from osa.trading.borrow import BorrowFacts, BorrowList
        c = World("mg_borrow_clean")
        _borrow_core(c)
        assets = os.path.join(c.osa, "var/osa_sip/cache/alpaca_assets.json")
        os.makedirs(os.path.dirname(assets), exist_ok=True)
        json_io.atomic_write(assets, json.dumps([{"symbol": "QZOK", "shortable": True, "easy_to_borrow": True}]))
        refreshed = cal.from_et(scen.day(), 4 * 60 + 2) + 3
        os.utime(assets, (refreshed, refreshed))
        m = SipManager(c.opts())
        for mm in (4 * 60 + 3, 4 * 60 + 31, 4 * 60 + 40):
            m.cycle(cal.from_et(scen.day(), mm) + 1)
        b = _borrow_records(c)
        self.assertEqual(len(b), 1)
        self.assertTrue(b[0]["known"])
        self.assertEqual(b[0]["not_shortable"], [])
        self.assertEqual(BorrowFacts([BorrowList(known=True)]).status("QZOK", 0), "shortable")
        alerts = json_io.read_jsonl(os.path.join(c.prod_root, "var/alerts.jsonl"))[0]
        self.assertFalse([r for r in alerts if str(r.get("key", "")).startswith("borrow_list:")])


class Switches(unittest.TestCase):
    def test_halt_file_since_and_resume(self):
        prod_root = scen.scratch("sw_halt")
        self.assertEqual(halt_on(prod_root), (False, ""))
        self.assertEqual(halt_since(prod_root), 0)
        t = cal.from_et(scen.day(), 9 * 60 + 50)
        self.assertEqual(set_halt(prod_root, "test", t), (True, ""))
        on, why = halt_on(prod_root)
        self.assertTrue(on)
        self.assertIn("HALT since 2026-12-11T09:50:00: test", why)
        self.assertEqual(halt_since(prod_root), t)
        self.assertEqual(os.stat(os.path.join(prod_root, "brokers/HALT")).st_mode & 0o777, 0o600)
        self.assertEqual(clear_halt(prod_root, "yes", t + 60)[0], False)   # needs RESUME
        self.assertEqual(clear_halt(prod_root, "RESUME", t + 60), (True, ""))
        self.assertFalse(halt_on(prod_root)[0])
        log, _ = json_io.read_jsonl(os.path.join(prod_root, "brokers/broker_log.jsonl"))
        self.assertEqual([r["event"] for r in log], ["halt", "resume"])
        # an empty root and a brokers path that is not a folder count as halted
        self.assertTrue(halt_on("")[0])
        json_io.atomic_write(os.path.join(prod_root, "x/brokers"), "not a folder")
        self.assertTrue(halt_on(os.path.join(prod_root, "x"))[0])

    def test_inputs_record_round_trip(self):
        from osa.core.types import Bar, Dir
        r = PlanRow(time=100, symbol="AAA", buy=px(10), stop=px(9.5), t1=px(11), t2=px(12), reward_risk=2.0,
                    direction="Bullish")
        s = PlanRow(time=100, symbol="ZZZ", side=Dir.Short, buy=px(5), stop=px(5.5), t1=px(4.5))
        rec = inputs_record(301, [("AAA", Bar(1, 2, 3, 1, 2, 9))], [r, s])
        rec = json.loads(json.dumps(rec))
        self.assertIsNone(rec["rows"][0]["score"])
        bars, rows = from_record(rec)
        self.assertEqual(bars[0], ("AAA", Bar(1, 2, 3, 1, 2, 9)))
        self.assertEqual((rows[0].symbol, rows[0].buy, rows[0].reward_risk), ("AAA", px(10), 2.0))
        self.assertEqual(rows[1].side, Dir.Short)


# ---------------- the hold cores in the manager ----------------

class HoldInManager(unittest.TestCase):
    def setUp(self):
        from tests.test_hold import AT, MemSource, aaa
        self.AT, self.MemSource, self.aaa = AT, MemSource, aaa

    def mgr(self, n, halt=False):
        prod_root, osa = scen.scratch(n), scen.scratch(n + "_osa")
        put_core(prod_root, "tam_public", repo_core("tam_public"))
        if halt:
            ok, err = set_halt(prod_root, "test", self.AT("2026-12-08", 9, 0))
            self.assertTrue(ok, err)
        m = SipManager(ManagerOptions(prod_data=prod_root, osa_data=osa, run_jobs=False))
        src = self.MemSource()
        self.aaa(src)
        m.hold().set_source("tam_public", src)
        m.cycle(self.AT("2026-12-08", 9, 45))
        m.cycle(self.AT("2026-12-08", 16, 45))
        return m

    def test_runs_the_hold_steps(self):
        # one core.json read per cycle; no SIP day for a hold core
        m = self.mgr("hold_sipmgr")
        self.assertEqual(m.days(), {})
        st = m.status(self.AT("2026-12-08", 16, 45))["hold"]["tam_public"]
        self.assertEqual(st["positions_open"], 1)
        self.assertEqual(st["equity"], 50010.0)

    def test_halt_reaches_the_hold_cores(self):
        # the manager reads the HALT file every cycle and hands it to the hold cores (from the file's own time)
        m = self.mgr("hold_sipmgr_halt", halt=True)
        st = m.status(self.AT("2026-12-08", 16, 45))["hold"]["tam_public"]
        self.assertEqual(st["positions_open"], 0)   # without the HALT: 1
        self.assertIn("halt", st)
        self.assertEqual(st["equity"], 50000.0)


# ---------------- health: jobs (an injected spawn: no process is started), services, cores ----------------

class FakeProc:
    """A job run: exits with `code` after `runs` polls, or (code None) runs until terminated (143)."""

    def __init__(self, code=None, runs=0):
        self.code, self.runs, self.done = code, runs, None

    def poll(self):
        if self.done is not None:
            return self.done
        if self.code is not None:
            if self.runs <= 0:
                self.done = self.code
                return self.done
            self.runs -= 1
        return None

    def terminate(self):
        if self.done is None:
            self.done = 128 + 15

    def kill(self):
        if self.done is None:
            self.done = 128 + 9


def fake_spawn(codes):
    """codes: argv[0] -> exit status (None: runs until terminated)."""
    started = []

    def spawn(argv, log, cwd):
        started.append(argv[0])
        return FakeProc(codes.get(argv[0]))
    spawn.started = started
    return spawn


def write_jobs(prod_root, jobs):
    json_io.atomic_write(os.path.join(prod_root, "etc/jobs.json"), json.dumps({"jobs": jobs}, indent=2))


def lines_with(path, key):
    return sum(1 for r in json_io.read_jsonl(path)[0] if r.get("key") == key)


def T(hh, mm, ss=0):
    return cal.from_et(scen.day(), hh * 60 + mm) + ss


class Health(unittest.TestCase):
    def jobs_only(self, prod_root, spawn):
        return ManagerOptions(prod_data=prod_root, osa_data=os.path.join(prod_root, "no_osa_data"), run_jobs=True, spawn=spawn)

    def test_alerts_a_failing_job_once(self):
        # "fit" exits 1 every minute: 6 runs from 10:00 to 10:05 -> flagged at the 3rd, exactly one alert line
        prod_root = scen.scratch("hl_streak")
        write_jobs(prod_root, [{"name": "fit", "command": ["fit"], "days": "daily", "every_min": 1, "from": "10:00",
                         "to": "10:05", "fail_alert_after": 3}])
        m = SipManager(self.jobs_only(prod_root, fake_spawn({"fit": 1})))
        for k in range(6):
            now = T(10, k, 5)
            for _ in range(5):
                m.cycle(now)
                h = m.job_health().get("fit")
                if h is not None and h.runs == k + 1:
                    break
            self.assertEqual(m.job_health().get("fit").runs, k + 1)
            if k == 1:
                self.assertFalse(m.job_health().get("fit").flagged)
        self.assertEqual(m.job_health().get("fit").streak, 6)
        self.assertEqual(lines_with(os.path.join(prod_root, "var/alerts.jsonl"), "job_fail_streak:fit"), 1)
        st = m.status(T(10, 6))
        self.assertEqual(st["health"]["jobs"]["fit"]["fail_streak"], 6)
        self.assertIn("job fit: failed 6 runs in a row", json.dumps(st["health"]["flags"]))

    def test_no_spawn_no_process(self):
        # without an injected spawn the twin starts nothing: each due start is a failed run
        prod_root = scen.scratch("hl_nospawn")
        write_jobs(prod_root, [{"name": "fit", "command": ["fit"], "days": "daily", "at": ["10:00"]}])
        m = SipManager(self.jobs_only(prod_root, None))
        notes = m.cycle(T(10, 0, 5))
        self.assertTrue(any("fit: not started" in n for n in notes), notes)
        self.assertEqual(m.job_health().get("fit").last_exit, 127)

    def test_restarts_a_hung_service(self):
        # "writer" (restart always) and "watcher" (restart never) never exit; their heartbeat stops at 10:00:05
        prod_root = scen.scratch("hl_beat")
        write_jobs(prod_root, [{"name": n, "command": [n], "kind": "service", "heartbeat_file": "var/%s.beat" % n,
                         "stale_sec": 30, "restart": "always" if n == "writer" else "never"}
                        for n in ("writer", "watcher")])
        m = SipManager(self.jobs_only(prod_root, fake_spawn({})))
        t0 = T(10, 0)
        m.cycle(t0)
        for n in ("writer", "watcher"):
            p = os.path.join(prod_root, "var/%s.beat" % n)
            json_io.atomic_write(p, "")
            os.utime(p, (t0 + 5, t0 + 5))
        m.cycle(t0 + 20)
        st = m.status(t0 + 20)
        self.assertEqual(st["health"]["services"]["writer"]["heartbeat_age_sec"], 15)
        self.assertFalse(st["health"]["services"]["writer"]["stale"])
        t1 = t0 + 40
        m.cycle(t1)
        st = m.status(t1)
        self.assertTrue(st["health"]["services"]["watcher"]["stale"])
        self.assertEqual(st["health"]["services"]["writer"]["stale_restarts"], 1)
        m.cycle(t1)   # the TERM'd run reaped
        self.assertEqual(m.job_health().get("writer").last_exit, 128 + 15)
        m.cycle(t1 + 1)   # the new run started at 10:00:40: its age counts from there
        st = m.status(t1 + 1)
        self.assertFalse(st["health"]["services"]["writer"]["stale"])
        self.assertEqual(st["health"]["services"]["writer"]["heartbeat_age_sec"], 1)
        self.assertTrue(st["health"]["services"]["watcher"]["stale"])
        self.assertIsNone(m.job_health().get("watcher"))
        m.cycle(t1 + 60)
        alerts = os.path.join(prod_root, "var/alerts.jsonl")
        self.assertEqual(lines_with(alerts, "service_stale:watcher"), 1)
        self.assertEqual(lines_with(alerts, "service_stale:writer"), 2)

    def test_flags_a_core_that_refuses_everything(self):
        # max_stop_pct 4 and the only row's stop 5 % under the buy: refused; flagged at 10:00, alerted once
        def world(n, max_stop_pct):
            w = World(n, core=False)
            j = repo_core("open_momentum")
            j["osa_core"] = "x"
            j["settings"]["max_stop_pct"] = max_stop_pct
            j["settings"]["confirm_entry"] = "off"
            put_core(w.prod_root, "a", j)
            bars_file(os.path.join(w.osa, "var/osa_sip/cache/bars1m/2026-12-11/AAA.json"), scen.day(), lambda m: 10.2)
            json_io.atomic_write(os.path.join(w.prod_root, "etc/health.json"), '{"refusal_check_at": "10:00", "refusal_min": 1}')
            return w

        def go(w):
            m = SipManager(w.opts())
            for mm in range(4 * 60, 10 * 60 + 31):
                m.cycle(cal.from_et(scen.day(), mm) + 30)
            return m
        w = world("hl_refuse", 4)
        m = go(w)
        self.assertEqual(lines_with(os.path.join(w.prod_root, "var/alerts.jsonl"), "core_all_refused:a"), 1)
        st = m.status(T(10, 31))
        self.assertTrue(st["cores"]["a"]["health"]["all_refused"])
        self.assertEqual(st["cores"]["a"]["health"]["placed_entries"], 0)
        self.assertIn("core a: every entry refused", json.dumps(st["health"]["flags"]))
        ok = world("hl_refuse_ok", 6)
        m2 = go(ok)
        self.assertEqual(lines_with(os.path.join(ok.prod_root, "var/alerts.jsonl"), "core_all_refused:a"), 0)
        self.assertGreaterEqual(m2.status(T(10, 31))["cores"]["a"]["health"]["placed_entries"], 1)   # an expired entry is placed again (prod: >= 1)


# ---------------- the per-ticker cap across two cores ----------------

class TickerCapTwo(unittest.TestCase):
    def world(self, n, cap):
        w = World(n, core=False)
        for name in ("a", "b"):
            j = repo_core("public_simple")
            j["osa_core"] = "x"
            j["simple"]["regime_mode"] = "shadow"
            put_core(w.prod_root, name, j)
        json_io.atomic_write(os.path.join(w.prod_root, "etc/ticker_cap.json"), cap)
        bars_file(os.path.join(w.osa, "var/osa_sip/cache/bars1m/2026-12-11/AAA.json"), scen.day(), lambda m: 10.0)
        return w

    def go(self, m, frm, to):
        for mm in range(frm, to + 1):
            m.cycle(cal.from_et(scen.day(), mm) + 30)

    def cap_decisions(self, w, core):
        return [r for r in scen.decisions(os.path.join(w.prod_root, "cores", core, "2026-12-11"))
                if r.get("type") == "ticker_cap"]

    def test_shadow(self):
        w = self.world("tc_two_sh", '{"mode": "shadow", "max_cores_per_ticker": 1, "max_dollars_per_ticker": 0}')
        m = SipManager(w.opts(memory=False, scoring=False))
        self.go(m, 9 * 60 + 25, 11 * 60)
        fa, fb = w.fills("a"), w.fills("b")
        self.assertTrue(fa and fb and fa[0] == fb[0], (fa, fb))   # shadow: b buys as it would without the cap
        db = self.cap_decisions(w, "b")
        self.assertEqual(len(db), 1, db)
        self.assertEqual((db[0].get("filter"), db[0].get("others")), ("shadow_would_refuse", ["a"]))
        self.assertEqual(self.cap_decisions(w, "a"), [])
        st = m.status(cal.from_et(scen.day(), 11 * 60))
        self.assertEqual((st["ticker_cap"]["mode"], st["ticker_cap"]["shadow_would_refuse"]), ("shadow", 1))
        self.assertEqual(st["cores"]["b"]["ticker_cap"]["shadow_would_refuse"], 1)

    def test_enforce_and_restart(self):
        w = self.world("tc_two_en", '{"mode": "enforce", "max_cores_per_ticker": 1, "max_dollars_per_ticker": 0}')
        m = SipManager(w.opts(memory=False, scoring=False))
        self.go(m, 9 * 60 + 25, 10 * 60 + 30)
        self.assertTrue(w.fills("a"))
        self.assertEqual(w.fills("b"), [])
        self.assertEqual(m.status(cal.from_et(scen.day(), 10 * 60 + 30))["ticker_cap"]["refused"], 1)
        before = w.journal("b")
        m = SipManager(w.opts(memory=False, scoring=False))   # a restart replays b's day: the same answers
        self.go(m, 10 * 60 + 31, 10 * 60 + 31)
        self.assertTrue(w.journal("b").startswith(before))
        self.assertEqual(w.fills("b"), [])


# ---------------- the PROD regime guard and the day end ----------------

class ProdGuard(unittest.TestCase):
    def test_prod_guard_and_day_end(self):
        # the production core "a" (bull) and a dev core "b" (bull) on a bear day: a opens nothing and its guard goes
        # to the alert path once; b trades; at the day end the report, both gate files and the PROD review
        from osa.cores.regime import Regime
        from osa.report.gate import read_gate
        w = World("rg_mgr", core=False)
        bars_file(os.path.join(w.osa, "var/osa_sip/cache/bars1m/2026-12-11/AAA.json"), scen.day(), lambda m: 10.0)
        for n in ("a", "b"):
            j = repo_core("open_momentum")
            j["osa_core"] = "x"
            j["regime"] = "bull"
            j["prod_regime_filter"] = "enforce"   # A285: the guard as it was (a warning by default)
            put_core(w.prod_root, n, j)
        json_io.atomic_write(os.path.join(w.prod_root, "cores/registry.json"), '{"production": "a"}\n')
        json_io.atomic_write(os.path.join(w.prod_root, "regime/2026-12-11.json"),
                             json.dumps(Regime(label="bear", day="2026-12-11", why="test").to_json()))
        m = SipManager(w.opts(memory=False))
        for mm in range(4 * 60, 20 * 60 + 6):
            m.cycle(cal.from_et(scen.day(), mm) + 30)
        self.assertEqual(w.fills("a"), [])
        self.assertTrue(w.fills("b"))
        ja = json_io.read_jsonl(os.path.join(w.prod_root, "cores/a/2026-12-11/journal.jsonl"))[0]
        self.assertGreaterEqual(sum(1 for r in ja if r.get("type") == "refused"
                                    and r.get("reason", "").startswith("prod_regime_guard:")), 1)
        self.assertEqual(len([r for r in scen.decisions(os.path.join(w.prod_root, "cores/a/2026-12-11"))
                              if r.get("type") == "entry_guard_set"]), 1)
        alerts = json_io.read_jsonl(os.path.join(w.prod_root, "var/alerts.jsonl"))[0]
        self.assertEqual(sum(1 for r in alerts if r.get("key") == "prod_regime_guard:a:2026-12-11"), 1)
        self.assertEqual(sum(1 for r in alerts if ":b:" in r.get("key", "")), 0)
        rep, _ = json_io.read_json(os.path.join(w.prod_root, "reports/report_2026-12-11.json"))
        self.assertIsNotNone(rep)
        ga, gb = read_gate(w.prod_root, "a")[0], read_gate(w.prod_root, "b")[0]
        self.assertTrue(ga.production and not gb.production)
        self.assertEqual(rep["prod_review"]["core"], "a")
        self.assertFalse(rep["prod_review"]["regime"]["match"])
        self.assertGreaterEqual(len(rep["prod_review"]["refused"]), 1)


    def test_virtual_prod_trades_through_a_ready_fail_and_alerts(self):
        # A284/A166: a FAIL readiness run at 09:00 holds no core: the production core "a" keeps trading with a shadow
        # record and the guard goes to the alert path once; the dev core "b" trades with a shadow record, no alert
        w = World("ready_mgr", core=False)
        bars_file(os.path.join(w.osa, "var/osa_sip/cache/bars1m/2026-12-11/AAA.json"), scen.day(), lambda m: 10.0)
        for n in ("a", "b"):
            j = repo_core("open_momentum")
            j["osa_core"] = "x"
            j["regime"] = "any"
            put_core(w.prod_root, n, j)
        json_io.atomic_write(os.path.join(w.prod_root, "cores/registry.json"), '{"production": "a"}\n')
        run_ = {"schema": "ready/1", "day": "2026-12-11", "run": "0900", "time": "2026-12-11T09:00:00",
                "ts": T(9, 0), "verdict": "FAIL", "blocks_prod": True,
                "checks": [{"id": "feeds_owner", "name": "feeds owner", "status": "FAIL", "blocks": True}]}
        json_io.atomic_write(os.path.join(w.prod_root, "var/ready/2026-12-11_0900.json"), json.dumps(run_))
        m = SipManager(w.opts(memory=False, scoring=False))
        for mm in range(4 * 60, 16 * 60 + 6):
            m.cycle(cal.from_et(scen.day(), mm) + 30)
        self.assertTrue(w.fills("a"))
        self.assertTrue(w.fills("b"))
        ja = json_io.read_jsonl(os.path.join(w.prod_root, "cores/a/2026-12-11/journal.jsonl"))[0]
        self.assertEqual(sum(1 for r in ja if r.get("type") == "refused"
                             and r.get("reason", "").startswith("ready_guard:")), 0)
        shadow_a = [r for r in scen.decisions(os.path.join(w.prod_root, "cores/a/2026-12-11"))
                    if r.get("type") == "entry_guard" and r.get("kind") == "ready_guard" and r.get("mode") == "shadow"]
        self.assertEqual(len(shadow_a), 1)
        shadow = [r for r in scen.decisions(os.path.join(w.prod_root, "cores/b/2026-12-11"))
                  if r.get("type") == "entry_guard" and r.get("kind") == "ready_guard" and r.get("mode") == "shadow"]
        self.assertEqual(len(shadow), 1)
        alerts = json_io.read_jsonl(os.path.join(w.prod_root, "var/alerts.jsonl"))[0]
        self.assertEqual(sum(1 for r in alerts if r.get("key") == "ready_guard:a:2026-12-11"), 1)
        self.assertEqual(sum(1 for r in alerts if ":b:" in r.get("key", "")), 0)


if __name__ == "__main__":
    unittest.main()
