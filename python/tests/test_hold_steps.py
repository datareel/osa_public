# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The hold cores' newer behaviour, ported from the engine's unit tests: the day in steps (A467), the hold AI's own
changes and plans (A462, A463, A468), its call times (A486-A488), screening (A469), shorts (A470), the owner's controls
(A485), a flatten of one ticker (A260), the review told the day (A490), bad requests (A141/A142), a core's error kept
to itself (A183), a call that is polled (A223) or too late (A233), and the AI cores' clean start. Test models only: no
AI is called. Synthetic data only."""
import importlib.util
import json
import os
import unittest

from osa.calendar import market as cal
from osa.core.json_io import atomic_write, read_json, read_jsonl, read_text
from osa.core.splits import Dividend, Split
from osa.core.types import Bar, Side, px
from osa.cores.ai_trader import AiModel, ModelReply, StubModel
from osa.cores.manual_orders import manual_request_files
from osa.hold.book import HoldBook
from osa.hold.manager import hold_pass_times, hold_symbols_path, review_again_path
from osa.hold.model import hold_ai_plans, hold_plan_error, validate_hold_plan
from osa.hold.plans import HoldSource, OsaHoldSource, hold_no_end, hold_plan_json, parse_hold_plan
from osa.settings.settings import HoldSettings
from osa.trading.owner_controls import read_owner_controls

from .scen import REPO, scratch
from .test_hold import (AT, D, FAR, ISS, CostStub, World, aaa, ai_bars, ai_plan, allow_manual, hold_answer,
                        hold_request, plan_json, prompts, regular_day, repo_core)

HAVE_MARKET_TABLE = importlib.util.find_spec("osa.cores.market_table") is not None
HAVE_LEARNING = importlib.util.find_spec("osa.cores.ai_learning") is not None


def jrecs(path):
    return read_jsonl(path)[0]


def canon(j):
    return json.dumps(j, sort_keys=True)


def ai_world(n, core, extra=None):
    """An AI hold core "h" (the repo's tam_ai / fam_ai, enabled) with test prompts."""
    def edit(j):
        j["enabled"] = True
        if extra:
            extra(j)
    return World(n, core, edit, prompts(n))


def through(w, d, h1, m1, h2, m2):
    """A manager cycle every 5 minutes, 2 minutes after each bar's end (every symbol has its bar by then)."""
    m = h1 * 60 + m1
    while m <= h2 * 60 + m2:
        w.mgr.cycle(cal.from_et(D(d), m, 120))
        m += 5


def steps_of(w, day):
    """The kinds of steps.jsonl, in order ("intraday+" is one with a trading pass)."""
    return [r.get("type", "") + ("+" if r.get("trade") else "") for r in jrecs(w.prod_root + "/cores/h/hold/steps.jsonl")
            if r.get("day") == day]


class Rebuild:
    def same_after_rebuild(self, w, at):
        live = canon(w.book().to_json())
        log = jrecs(w.prod_root + "/cores/h/hold/journal.jsonl")
        os.remove(w.prod_root + "/cores/h/hold/book.json")
        w.restart()
        w.mgr.cycle(at)
        self.assertEqual(canon(w.book().to_json()), live)
        self.assertEqual(jrecs(w.prod_root + "/cores/h/hold/journal.jsonl"), log)


def hhmm_of(v):
    return "".join(cal.hhmm(cal.to_et(t).minute) + " " for t in v)


# ---- A260, A485: the owner's controls ----

class Owner(unittest.TestCase):
    def test_a260_hold_flatten_one_ticker(self):
        """A260: a flatten that names a ticker flattens that ticker only: a flatten of ZZZ (not held) is refused and AAA
        is kept; a flatten of AAA sells it at the next open. Before, any flatten sold every hold position."""
        w = World("hold_flat_one", "tam_public")
        aaa(w.src)
        w.day("2026-12-08")

        def request(rid, sym):
            q = {"schema": "manual_order/1", "id": rid, "core": "h", "created": "2026-12-08T17:00:00", "symbol": sym,
                 "action": "flatten"}
            atomic_write(w.prod_root + "/cores/h/manual/requests/" + rid + ".json", json.dumps(q))
        request("20261208T170000-0001", "ZZZ")
        w.mgr.cycle(AT("2026-12-08", 17, 5))
        a, _ = read_json(w.prod_root + "/cores/h/manual/done/20261208T170000-0001.json")
        self.assertIsNotNone(a)
        self.assertEqual(a["result"].get("status", ""), "refused")
        self.assertEqual(len(w.st().positions), 1)
        request("20261208T170100-0002", "AAA")
        w.mgr.cycle(AT("2026-12-08", 17, 6))
        b, _ = read_json(w.prod_root + "/cores/h/manual/done/20261208T170100-0002.json")
        self.assertIsNotNone(b)
        self.assertEqual(b["result"].get("status", ""), "placed")
        w.day("2026-12-09")
        self.assertEqual(w.fills(), ["2026-12-08 BUY 50@50.0 e", "2026-12-09 SELL 50@51.0 x"])

    def test_a485_owner_controls_of_a_hold_core(self):
        """A485: the owner's controls on a hold core. Paused on 12/07 and still paused after a restart: AAA's plan is
        not bought on 12/08; at half size it is bought on 12/09 with 25 of 50 shares; the owner's stop 48.00 replaces
        45.00 and sells on 12/10."""
        w = World("hold_owner", "tam_public")
        w.src.add(plan_json("tam-AAA", "AAA", "2026-12-07T20:30:00-05:00", 50.00, 45.00, [(60.00, 1.0)],
                            "2026-12-14T16:00:00-05:00", FAR))
        w.src.bar("AAA", "2026-12-07", 50.40, 50.60, 50.10, 50.50)
        w.src.bar("AAA", "2026-12-08", 50.20, 50.40, 49.50, 50.10)
        w.src.bar("AAA", "2026-12-09", 50.10, 50.40, 49.50, 50.00)
        w.src.bar("AAA", "2026-12-10", 49.50, 49.80, 47.50, 47.60)
        hold_request(w, "20261207T170000-0001", "2026-12-07T17:00:00", {"action": "pause"})
        hold_request(w, "20261207T170001-0002", "2026-12-07T17:00:01", {"action": "pause", "session": "pre"})
        w.mgr.cycle(AT("2026-12-07", 17, 5))
        self.assertEqual(hold_answer(w, "20261207T170000-0001").get("status", ""), "done")
        self.assertEqual(hold_answer(w, "20261207T170001-0002").get("status", ""), "refused")
        w.restart()
        w.day("2026-12-08")
        self.assertEqual(w.fills(), [])
        self.assertFalse(read_owner_controls(w.prod_root + "/cores/h", "2026-12-08").none())
        hold_request(w, "20261208T170000-0003", "2026-12-08T17:00:00", {"action": "resume"})
        hold_request(w, "20261208T170001-0004", "2026-12-08T17:00:01", {"action": "size", "symbol": "AAA", "part": 0.5})
        w.mgr.cycle(AT("2026-12-08", 17, 5))
        w.day("2026-12-09")
        self.assertEqual(w.fills(), ["2026-12-09 BUY 25@50.0 e"])
        hold_request(w, "20261209T170000-0005", "2026-12-09T17:00:00", {"action": "levels", "symbol": "AAA", "stop": 48.0})
        hold_request(w, "20261209T170001-0006", "2026-12-09T17:00:01", {"action": "levels", "symbol": "AAA", "stop": 55.0})
        hold_request(w, "20261209T170002-0007", "2026-12-09T17:00:02", {"action": "levels", "symbol": "ZZZ", "stop": 48.0})
        w.mgr.cycle(AT("2026-12-09", 17, 5))
        self.assertEqual(hold_answer(w, "20261209T170000-0005").get("status", ""), "done")
        self.assertEqual(hold_answer(w, "20261209T170001-0006").get("status", ""), "refused")
        self.assertEqual(hold_answer(w, "20261209T170002-0007").get("status", ""), "refused")
        w.day("2026-12-10")
        self.assertEqual(w.fills(), ["2026-12-09 BUY 25@50.0 e", "2026-12-10 SELL 25@48.0 sl"])
        live = canon(w.book().to_json())
        os.remove(w.prod_root + "/cores/h/hold/book.json")
        w.restart()
        w.mgr.cycle(AT("2026-12-10", 17, 0))
        self.assertEqual(canon(w.book().to_json()), live)


# ---- A462, A463, A468: the hold AI's facts, changes and plans ----

class ReviewStub(CostStub):
    """CostStub that keeps the review's context (A490)."""

    def __init__(self, d, cost):
        super().__init__(d, cost)
        self.last_review = None

    def review(self, prompt, context, staging, now):
        self.last_review = context
        return super().review(prompt, context, staging, now)


class AiOwnRules(unittest.TestCase):
    def test_a468_the_ai_changes_what_it_holds_either_way(self):
        """A463 / A468: the AI changes what it holds, in any direction. 12/08 it buys AAA 100 @ 50.00 (stop 45, target
        60) and CCC 100 @ 20.00 (no stop, no target). 12/09 (the last prices 50.10 and 20.00) AAA: stop 48, target 58,
        last day 12/31; CCC: a stop at 21 is over the last price, no order: left out, its two targets (equal parts) and
        its day in 2030 are taken; ZZZ, which it does not hold: written down. A bad entry does not cost the day's plan
        (BBB is bought). 12/10 AAA's stop goes down to 46, its target up to 70 and its last day away: all taken. 12/11
        AAA trades down to 47: held. 12/14 the stop is taken away, its targets too: at 40 it is held still. 12/15 half
        of it is sold at the open, 41.00: 50 x -9.00. The rebuilt book is the same."""
        w = World("hold_ai_adjust", "tam_ai", lambda j: j.update(enabled=True) or j["ai"].update(backend="stub"),
                  prompts("hold_ai_adjust"))
        ai_bars(w.src)
        w.src.bar("AAA", "2026-12-10", 51.00, 51.50, 50.80, 51.20)
        w.src.bar("AAA", "2026-12-11", 50.00, 50.20, 47.00, 47.50)
        w.src.bar("AAA", "2026-12-14", 47.00, 47.20, 40.00, 41.00)
        w.src.bar("AAA", "2026-12-15", 41.00, 41.50, 40.80, 41.20)
        for d in ("2026-12-10", "2026-12-11", "2026-12-14", "2026-12-15"):
            w.src.bar("BBB", d, 0.50, 0.51, 0.49, 0.50)
            w.src.bar("CCC", d, 20.00, 20.20, 19.90, 20.00)
        A, C = "ai-2026-12-08-AAA", "ai-2026-12-08-CCC"
        day1 = CostStub({"schema": "hold_plan/1", "plans": [ai_plan("AAA", 50.00, 45.00, [60.00], {"shares": 100}),
                                                             ai_plan("CCC", 20.00, 0, [], {"shares": 100})]}, 0.0)
        w.mgr.set_ai_model("h", day1)
        w.day("2026-12-08")
        self.assertEqual(w.st().positions[C].plan.max_hold, hold_no_end())   # no last day unless the AI names one
        day2 = CostStub({"schema": "hold_plan/1", "plans": [ai_plan("BBB", 0.50, 0.40, [], {"shares": 1000})],
                         "adjust": [{"ticker": "AAA", "stop": 48.0, "targets": [58.0], "max_hold": "2026-12-31"},
                                    {"ticker": "CCC", "stop": 21.0, "targets": [22.0, 24.0], "max_hold": "2030-01-02"},
                                    {"ticker": "ZZZ", "stop": 5.0}, "nonsense"]}, 0.0)
        w.mgr.set_ai_model("h", day2)
        w.day("2026-12-09")
        self.assertEqual(day2.last_context["positions"][0]["targets"][0]["price"], 60.0)   # what the AI was shown
        a = w.st().positions[A]
        self.assertEqual(a.stop, px(48.00))
        self.assertEqual(a.plan.stop, px(45.00))
        self.assertEqual(a.plan.targets[0].price, px(58.00))
        self.assertEqual(cal.et_iso(a.plan.max_hold)[:10], "2026-12-31")
        c = w.st().positions[C]
        self.assertEqual(c.stop, 0)
        self.assertEqual(cal.et_iso(c.plan.max_hold)[:10], "2030-01-02")
        self.assertEqual(len(c.plan.targets), 2)
        self.assertEqual((c.plan.targets[0].price, c.plan.targets[0].part, c.plan.targets[1].price),
                         (px(22.00), 0.5, px(24.00)))
        self.assertIn("ai-2026-12-09-BBB", w.st().positions)
        self.assertEqual(len(w.journal("adjust")), 4)
        day3 = CostStub({"schema": "hold_plan/1", "adjust": [{"ticker": "AAA", "stop": 46.0, "targets": [70.0],
                                                              "max_hold": "none"}]}, 0.0)
        w.mgr.set_ai_model("h", day3)
        w.day("2026-12-10")
        self.assertEqual(w.st().positions[A].stop, px(46.00))
        self.assertEqual(w.st().positions[A].plan.targets[0].price, px(70.00))
        self.assertEqual(w.st().positions[A].plan.max_hold, hold_no_end())
        w.restart()   # its own stop is in book.json
        none = CostStub({"schema": "hold_plan/1"}, 0.0)
        w.mgr.set_ai_model("h", none)
        w.day("2026-12-11")
        self.assertEqual(w.st().positions[A].stop, px(46.00))
        off = CostStub({"schema": "hold_plan/1", "adjust": [{"ticker": "AAA", "stop": "none", "targets": []}]}, 0.0)
        w.mgr.set_ai_model("h", off)
        w.day("2026-12-14")
        self.assertEqual(w.st().positions[A].shares, 100)
        self.assertEqual(w.st().positions[A].stop, 0)
        self.assertEqual(w.st().positions[A].plan.targets, [])
        w.restart()
        half = CostStub({"schema": "hold_plan/1", "exit": [{"ticker": "AAA", "part": 0.5}, {"ticker": "ZZZ", "shares": 5}]},
                        0.0)
        w.mgr.set_ai_model("h", half)
        w.day("2026-12-15")
        self.assertEqual(w.st().positions[A].shares, 50)
        self.assertEqual(w.book().realized(), px(-450.00))
        self.assertEqual(len(w.journal("ai_not_taken")), 1)   # ZZZ
        live = canon(w.book().to_json())
        os.remove(w.prod_root + "/cores/h/hold/book.json")
        w.restart()
        w.mgr.cycle(AT("2026-12-15", 17, 0))
        self.assertEqual(canon(w.book().to_json()), live)

    def test_a468_an_older_record_keeps_its_rules(self):
        """A day made before A468 (rules 3) is replayed under its own rules: a stop is only raised, a target only
        lowered, the last day only brought forward (A463)."""
        book = HoldBook(HoldSettings())
        p = hold_ai_plans({"plans": [ai_plan("AAA", 50.00, 45.00, [60.00], {"shares": 100})]}, D("2026-12-08"),
                          AT("2026-12-08", 9, 40), "tam")[0]
        book.mark("AAA", px(50.00))
        book.adopt(p, AT("2026-12-08", 9, 40))
        lower = {"ticker": "AAA", "stop": 44.0, "targets": [65.0]}
        book.adjust(p.id, lower, AT("2026-12-09", 9, 40))
        self.assertEqual(book.state().positions[p.id].stop, px(45.00))
        self.assertEqual(book.state().positions[p.id].plan.targets[0].price, px(60.00))
        book.change(p.id, lower, AT("2026-12-09", 9, 40))
        self.assertEqual(book.state().positions[p.id].stop, px(44.00))
        self.assertEqual(book.state().positions[p.id].plan.targets[0].price, px(65.00))

    def test_a468_the_ais_plan_is_taken_as_given(self):
        """A468: the AI's plan is used as it gives it. AAA: the buy at 60 over the last price 50.50 is a limit at 60,
        not at the last price + 1%; its only target sells half and the rest is held. BBB: a plan with its stop over the
        buy is left out alone. CCC: 15.00 good until 12/10: bought on 12/09 at 15.00. FAR: a stock with no price here
        yet is ordered all the same."""
        w = World("hold_ai_own", "fam_ai", lambda j: j.update(enabled=True) or j["ai"].update(backend="stub"),
                  prompts("hold_ai_own"))
        ai_bars(w.src)
        w.src.bar("AAA", "2026-12-08", 58.00, 62.50, 50.00, 60.00)
        w.src.bar("CCC", "2026-12-09", 16.00, 16.20, 14.90, 15.50)
        w.src.bar("FAR", "2026-12-08", 5.00, 5.10, 4.90, 5.00)
        half = ai_plan("AAA", 60.00, 40.00, [62.00], {"shares": 100})
        wait = ai_plan("CCC", 15.00, 0, [], {"shares": 100})
        half["targets"][0]["part"] = 0.5
        wait["good_until"] = "2026-12-10"
        day1 = CostStub({"schema": "hold_plan/1", "plans": [half, ai_plan("BBB", 0.50, 0.60, [], {"shares": 1000}), wait,
                                                             ai_plan("FAR", 5.00, 0, [], {"shares": 10})]}, 0.0)
        w.mgr.set_ai_model("h", day1)
        w.mgr.cycle(AT("2026-12-08", 9, 45))
        at60 = any(o.in_.symbol == "AAA" and o.in_.side == Side.Buy and o.in_.limit == px(60.00)
                   for o in w.book().open_orders())
        far = any(o.in_.symbol == "FAR" and o.in_.limit == px(5.00) for o in w.book().open_orders())
        self.assertTrue(at60 and far)
        w.mgr.cycle(AT("2026-12-08", 16, 45))
        self.assertEqual(len(w.journal("ai_not_taken")), 1)
        self.assertNotIn("ai-2026-12-08-BBB", w.st().positions)
        self.assertIn("ai-2026-12-08-CCC", w.st().positions)
        self.assertEqual(w.st().positions["ai-2026-12-08-CCC"].shares, 0)
        self.assertEqual(w.st().positions["ai-2026-12-08-AAA"].shares, 100)   # a daily bar: the target from the next day on
        w.src.bar("AAA", "2026-12-09", 61.00, 63.00, 60.50, 62.00)
        w.src.bar("FAR", "2026-12-09", 5.00, 5.10, 4.90, 5.00)
        w.mgr.set_ai_model("h", CostStub({"schema": "hold_plan/1"}, 0.0))
        w.day("2026-12-09")
        self.assertEqual(w.st().positions["ai-2026-12-08-AAA"].shares, 50)
        self.assertEqual(w.st().positions["ai-2026-12-08-CCC"].shares, 100)

    def test_a462_the_ai_is_told_the_news_and_the_facts(self):
        """A462: the context's facts, from files as the plan run, the feed and the news service write them. The step is
        at 09:40 on 12/08 (14:40 UTC): a story of 14:00 is told, one published at 15:00 and one fetched at 14:50 are not
        known yet, one of 12/03 is over 5 days old, one about another stock is left out, a line cut short is
        skipped."""
        w = World("hold_ai_facts", "tam_ai", lambda j: j.update(enabled=True) or j["ai"].update(backend="stub"),
                  prompts("hold_ai_facts"))
        osa = w.prod_root + "/osa"
        rep = osa + "/screeners/tam/reports"
        for d in (rep, osa + "/market/inputs", osa + "/var/osa_hold/tam", w.prod_root + "/news/items"):
            os.makedirs(d, exist_ok=True)
        p = plan_json("tam-AAA", "AAA", ISS, 50.00, 45.00, [(60.00, 1.0)], "2026-12-11T16:00:00-05:00", FAR)
        p["name"] = "Triple A Inc"
        p["rating"] = "BUY"
        p["reasons"] = "above the 50 day average; volume up 71%"
        p["warnings"] = {"trend": {"level": "WATCH", "text": "under the 21 day EMA", "since": "2026-12-04"}}
        with open(rep + "/tam_plans.json", "w") as f:
            f.write(json.dumps({"active": {"tam-AAA": p}, "closed": []}))
        with open(rep + "/tam_candidates.csv", "w") as f:
            f.write('Ticker,Name,Reasons,Sector,Next_Earnings\nAAA,"Triple A, Inc","one, two",Technology,2026-12-17\n'
                    'BBB,B,x,Energy,\n')
        with open(osa + "/market/inputs/inputs.json", "w") as f:
            f.write('{"updated": "2026-12-08T09:30:00", "symbols": {"AAA": {"industry": "Software", '
                    '"shortPercentOfFloat": 0.125, "shortRatio": 3.4}}}')
        rows = []
        for z in range(cal.days_from_civil(D("2026-11-02")), cal.days_from_civil(D("2026-12-07")) + 1):
            d = cal.civil_from_days(z)
            if not cal.is_trading_day(d):
                continue
            last = cal.iso(d) == "2026-12-07"
            rows.append([cal.iso(d), 50.0, 51.0, 49.0, 55.0 if last else 50.0, 300000 if last else 100000])
        with open(osa + "/var/osa_hold/tam/bars_latest.json", "w") as f:
            f.write(json.dumps({"1d": {"AAA": rows}}))

        def item(syms, t, fetched, title):
            return ('{"id":"1","symbols":[%s],"time":"%s","title":"%s","publisher":"Wire","kind":"news","tags":[],'
                    '"fetched":"%s","rating":"up_little"}\n' % (syms, t, title, fetched))
        with open(w.prod_root + "/news/items/2026-12-08.jsonl", "w") as f:
            f.write(item('"AAA","QQQ"', "2026-12-08T14:00:00Z", "2026-12-08T14:00:09Z", "Triple A wins an order") +
                    item('"AAA"', "2026-12-08T15:00:00Z", "2026-12-08T15:00:09Z", "later") +
                    item('"AAA"', "2026-12-08T14:10:00Z", "2026-12-08T14:50:00Z", "seen later") +
                    item('"QQQ"', "2026-12-08T14:00:00Z", "2026-12-08T14:00:09Z", "another stock") +
                    '{"id":"2","symbols":["AAA"],"ti')
        with open(w.prod_root + "/news/items/2026-12-07.jsonl", "w") as f:
            f.write(item('"AAA"', "2026-12-07T21:00:00Z", "2026-12-07T21:00:09Z", "yesterday"))
        with open(w.prod_root + "/news/items/2026-12-03.jsonl", "w") as f:
            f.write(item('"AAA"', "2026-12-03T21:00:00Z", "2026-12-03T21:00:09Z", "too old"))
        files = OsaHoldSource(osa, "tam", "")
        w.mgr.set_source("h", files)
        ai = CostStub({"schema": "hold_plan/1"}, 0.0)
        w.mgr.set_ai_model("h", ai)
        w.mgr.cycle(AT("2026-12-08", 9, 45))
        self.assertEqual(ai.calls, 1)
        f = ai.last_context["facts"].get("AAA", {})
        self.assertEqual(f.get("name", ""), "Triple A, Inc")
        self.assertEqual(f.get("sector", ""), "Technology")
        self.assertEqual(f.get("industry", ""), "Software")
        self.assertEqual(f.get("next_earnings", ""), "2026-12-17")
        self.assertEqual(f.get("short_interest", {}).get("short_pct_of_float", 0.0), 12.5)
        self.assertEqual(f.get("plan", {}).get("reasons", ""), "above the 50 day average; volume up 71%")
        self.assertEqual(f.get("plan", {}).get("warnings", {}).get("trend", {}).get("level", ""), "WATCH")
        pr = f.get("price", {})
        self.assertEqual(pr.get("change_1d_pct", -1.0), 0.0)    # the last price is that close: 55 against 55
        self.assertEqual(pr.get("change_5d_pct", -1.0), 10.0)   # 55 against 50
        self.assertEqual(pr.get("volume_ratio", 0.0), 3.0)
        n = f.get("news", [])
        self.assertEqual(len(n), 2)
        if len(n) == 2:
            self.assertEqual(n[0].get("title", ""), "Triple A wins an order")
            self.assertEqual(n[0].get("tickers", 0), 2)
            self.assertEqual(n[0].get("time", "")[:16], "2026-12-08T09:00")
            self.assertEqual(n[1].get("title", ""), "yesterday")
        self.assertNotIn("QQQ", ai.last_context["facts"])
        self.assertNotIn("BBB", ai.last_context["facts"])

    def test_a490_the_review_is_told_the_day(self):
        """A490 (added to the engine's hold_ai_virtual_has_no_caps): the review is told what the day was; the day is
        reviewed once; asked again (here after midnight) it is reviewed anew, as a new version, the trade kept once."""
        def edit(j):
            j["enabled"] = True
            j["ai"]["backend"] = "stub"
            j["ai"]["memory"] = True
            j["hold"].update(max_exposure=6000, plan_dollars=5000, max_open_plans=1)
        w = World("hold_ai_review_day", "tam_ai", edit, prompts("hold_ai_review_day"))
        ai_bars(w.src)
        day1 = ReviewStub({"schema": "hold_plan/1", "plans": [
            ai_plan("AAA", 50.00, 45.00, [60.00], {"shares": 200}), ai_plan("BBB", 0.50, 0.40, [], {"shares": 1000}),
            ai_plan("CCC", 20.00, 0, [25.00], {"dollars": 3000}), ai_plan("DDD", 10.00, 9.00, [], {"shares": 100000})]},
            0.0)
        w.mgr.set_ai_model("h", day1)
        w.day("2026-12-08")
        self.assertEqual(len(w.fills()), 3)
        rv, td = day1.last_review["results"], day1.last_review["today"]
        self.assertEqual(day1.reviews, 1)
        self.assertEqual(rv.get("fills_today_total", 0), 3)
        self.assertGreaterEqual(rv["entries_proposed_today"], 4)
        self.assertEqual(len(rv["holding_now"]), 3)
        self.assertEqual(rv["holding_now"][0].get("setup", ""), "test setup")
        self.assertIn("stop", rv["holding_now"][0])
        self.assertGreaterEqual(td.get("decisions_total", 0), 1)
        self.assertEqual(len(td["decisions"][0]["decision"]["plans"]), 4)
        self.assertGreaterEqual(td.get("refused_total", 0), 1)
        self.assertGreaterEqual(td["decision_counts"].get("ok", 0), 1)
        day2 = StubModel({"schema": "hold_plan/1", "exit": ["AAA"]})
        day2.set_review("# notes\nexits on the AI's own call\n", "", 0.25)
        w.mgr.set_ai_model("h", day2)
        w.day("2026-12-09")
        self.assertEqual(day2.last_review_context["results"].get("fills_today_total", 0), 1)   # the day's own fills only
        mem = w.core().ai_memory()
        self.assertIsNotNone(mem)
        self.assertEqual(mem.current_version(), "2026-12-09_1")
        w.mgr.cycle(AT("2026-12-09", 18, 0))
        self.assertEqual(day2.reviews, 1)
        day2.set_review("# notes\ncorrected\n", "", 0.25)
        ask = review_again_path(w.prod_root, "h")
        self.assertTrue(atomic_write(ask, "{}\n")[0])
        w.mgr.cycle(AT("2026-12-10", 0, 30))
        self.assertEqual(day2.reviews, 2)
        self.assertFalse(os.path.exists(ask))
        self.assertIn("earlier_review", day2.last_review_context)
        self.assertEqual(day2.last_review_context["results"].get("fills_today_total", 0), 1)
        self.assertEqual(mem.current_version(), "2026-12-09_2")
        self.assertEqual(len(mem.trades()), 1)
        w.mgr.cycle(AT("2026-12-10", 0, 31))
        self.assertEqual(day2.reviews, 2)
        live = canon(w.book().to_json())
        os.remove(w.prod_root + "/cores/h/hold/book.json")
        w.restart()
        w.mgr.cycle(AT("2026-12-10", 0, 32))
        self.assertEqual(canon(w.book().to_json()), live)


# ---- A141 / A142, A183 ----

class ThrowSource(HoldSource):
    def plans(self):
        raise RuntimeError("test: a broken plan book")

    def bar(self, symbol, day):
        raise RuntimeError("test: a broken bar")


class Robust(unittest.TestCase):
    def test_hold_bad_manual_request_and_null_plan_part_never_throw(self):
        """A142: a request with null or number text fields, or a huge share count, is answered with an error (moved to
        done/) and never throws: before, q.value("id", "") on a null aborted the manager, and the steps.jsonl rebuild
        again on every restart. A141: a hold_plan/1 target with "part": null is a whole part (1.0), and huge numbers
        are refused."""
        w = World("hold_mnull", "tam_public", allow_manual)
        w.src.bar("MMM", "2026-12-07", 20.00, 20.20, 19.80, 20.00)
        w.day("2026-12-07")
        hold_request(w, "20261207T170000-0001", "2026-12-07T17:00:00", {"id": None, "action": None, "symbol": 7})
        hold_request(w, "20261207T170000-0002", "2026-12-07T17:00:00",
                     {"action": "buy", "symbol": "MMM", "shares": 1000000000000, "limit": 19.0})
        hold_request(w, "20261207T170000-0003", "2026-12-07T17:00:00", {"action": "sell", "symbol": None, "note": None})
        w.mgr.cycle(AT("2026-12-07", 17, 5))
        self.assertEqual(hold_answer(w, "20261207T170000-0001").get("status", ""), "error")
        self.assertEqual(hold_answer(w, "20261207T170000-0002").get("status", ""), "error")
        self.assertEqual(hold_answer(w, "20261207T170000-0003").get("status", ""), "refused")
        self.assertEqual(manual_request_files(w.prod_root + "/cores/h"), [])
        self.assertEqual(w.st().tickets, {})
        w.restart()   # the rebuild from steps.jsonl replays the same requests without a throw
        w.mgr.cycle(AT("2026-12-07", 17, 10))
        self.assertEqual(w.st().tickets, {})
        d = {"schema": "hold_plan/1",
             "plans": [{"ticker": "AAA", "buy": 50.0, "targets": [{"price": 60.0, "part": None}]}]}
        self.assertEqual(validate_hold_plan(d), "")
        plans = hold_ai_plans(d, D("2026-12-08"), AT("2026-12-08", 9, 40), "tam")
        self.assertEqual(len(plans), 1)
        self.assertEqual(len(plans[0].targets), 1)
        self.assertEqual(plans[0].targets[0].part, 1.0)
        self.assertNotEqual(hold_plan_error({"ticker": "AAA", "buy": 50.0, "shares": 1e30}, D("2026-12-08")), "")
        self.assertNotEqual(hold_plan_error({"ticker": "AAA", "buy": 1e30}, D("2026-12-08")), "")

    def test_one_hold_cores_exception_does_not_stop_the_others(self):
        """A183: one hold core's exception is contained: a core whose source throws ("a", before "h" in name order) is
        noted as failed and retried; "h" still takes its morning and evening steps (before, the throw ended the whole
        hold cycle every cycle, so every hold core after it froze)."""
        w = World("hold_contain", "tam_public")
        aaa(w.src)
        j = repo_core("tam_public")
        j["name"] = "a"
        os.makedirs(w.prod_root + "/cores/a", exist_ok=True)
        with open(w.prod_root + "/cores/a/core.json", "w") as f:
            f.write(json.dumps(j, indent=2))
        bad = ThrowSource()
        w.restart()
        w.mgr.set_source("a", bad)
        w.day("2026-12-08")   # a raise fails the test
        self.assertIn("a", w.mgr.failed())
        self.assertNotIn("h", w.mgr.failed())
        self.assertEqual(w.fills(), ["2026-12-08 BUY 50@50.0 e"])   # h traded as if "a" were not there
        self.assertTrue(w.core().open_done(D("2026-12-08")))


# ---- A223 / A233: the hold_ai call is polled, never waited on ----

class PollModel(AiModel):
    """A model whose call is started and then polled (the twin's convention for a call started without waiting): a
    stand-in for the engine's fake process on PATH. `script` says what the running call does: "wait" (answers
    `answer` once `go` is set), "hang" (never ends), "exit1" (ends with an error), "bad_json" (writes no JSON),
    "answer" (ends with `answer` at the first poll). Every start is counted."""

    def __init__(self):
        super().__init__()
        self.script = "answer"
        self.answer = {"schema": "hold_plan/1", "plans": []}
        self.cost = 0.0
        self.go = False
        self.starts = 0
        self.running = False
        self.abandoned = 0

    def can_start(self):
        return True

    def start(self, prompt, context, folder, now):
        self.starts += 1
        self.running = True
        return True, None

    def poll(self, now):
        if not self.running:
            return True, ModelReply(error="no call is running")
        s = self.script
        if s == "hang" or (s == "wait" and not self.go):
            return False, None
        self.running = False
        if s == "exit1":
            return True, ModelReply(error="the AI process exited 1 without a decision")
        if s == "bad_json":
            return True, ModelReply(error="the decision file is not JSON")
        return True, ModelReply(ok=True, fresh=True, decision=self.answer, cost_usd=self.cost)

    def abandon(self):
        self.abandoned += 1
        self.running = False

    def decide(self, prompt, context, folder, now):
        raise AssertionError("a call that can start must never be waited on")


def ai_open(prod_root, day):
    out = None
    for r in jrecs(prod_root + "/cores/ai/hold/steps.jsonl"):
        if r.get("type") == "open" and r.get("day") == day:
            out = r
    return out


def write_ai_core(w, edit=None):
    j = repo_core("tam_ai")
    regular_day(j)
    j["name"] = "ai"
    j["enabled"] = True
    if edit:
        edit(j)
    os.makedirs(w.prod_root + "/cores/ai", exist_ok=True)
    with open(w.prod_root + "/cores/ai/core.json", "w") as f:
        f.write(json.dumps(j, indent=2))
    return j


class AiPolled(unittest.TestCase):
    def test_hold_ai_call_is_polled_and_never_changes_the_rules_hold_core(self):
        """The rules hold core h (tam_public on the AAA plan) beside an AI hold core "ai" (the repo's tam_ai, enabled)
        whose model is a polled fake, six days:
          12/08 the model answers once the test lets it: the 09:45 cycle starts it and returns at once (ai_start
                recorded); later cycles only poll; the plan (AAA 10 @ 50.25) is adopted at the first cycle after it ends
          12/09 the call hangs: every cycle returns at once; at the evening cycle (past the close) the call is stopped
                and the step made with "error", no plan
          12/10 the manager restarts while the call runs: the call is "lost" and never asked again that day (one start)
          12/11 the call ends with an error; 12/14 it writes bad JSON; 12/15 a malformed hold_plan/1 ("rejected")
        h's fills and book are byte for byte those of h alone; a rebuild of the AI book from steps.jsonl makes no call
        and gives the same book."""
        def two_more(src):
            src.bar("AAA", "2026-12-14", 50.00, 50.50, 49.50, 50.00)
            src.bar("AAA", "2026-12-15", 50.00, 50.50, 49.50, 50.00)
        days = ("2026-12-08", "2026-12-09", "2026-12-10", "2026-12-11", "2026-12-14", "2026-12-15")
        base = World("hold_aia_base", "tam_public")
        aaa(base.src)
        two_more(base.src)
        for d in days:
            base.day(d)

        w = World("hold_aia", "tam_public", prompt_dir=prompts("hold_aia"))
        aaa(w.src)
        two_more(w.src)
        write_ai_core(w)
        model = PollModel()
        starts = [0]   # the starts of models replaced by a restart

        def attach():
            w.mgr.set_source("ai", w.src)
            w.mgr.set_ai_model("ai", model)
        w.restart()
        attach()

        def cycle(d, hh, mm):
            w.mgr.cycle(AT(d, hh, mm))

        def running():
            return w.mgr.cores()["ai"].ai_running()

        def aicore():
            return w.mgr.cores()["ai"]
        # 12/08
        model.script = "wait"
        model.answer = {"schema": "hold_plan/1", "plans": [{"ticker": "AAA", "buy": 50.25, "stop": 45.0, "shares": 10,
                                                            "setup": "t", "reason": "t"}]}
        model.cost = 0.25
        cycle("2026-12-08", 9, 45)
        self.assertTrue(running())
        self.assertTrue(w.core().open_done(D("2026-12-08")))   # the rules core made its step in the same cycle
        self.assertFalse(aicore().open_done(D("2026-12-08")))
        cycle("2026-12-08", 9, 46)   # a poll while the call still waits: returns, still running
        self.assertTrue(running())
        model.go = True
        mm = 47
        while running() and mm < 59:
            cycle("2026-12-08", 9, mm)
            mm += 1
        self.assertFalse(running())
        o = ai_open(w.prod_root, "2026-12-08")
        self.assertIsNotNone(o)
        self.assertEqual(o["ai"]["result"], "ok")
        self.assertEqual(o["now"], AT("2026-12-08", 9, mm - 1))   # when the call ended (A467), not 09:40
        self.assertAlmostEqual(o["ai"].get("cost_usd", 0.0), 0.25, places=9)
        cycle("2026-12-08", 16, 45)
        # AAA 10 at 12/08's close 50.20: on a daily bar a later order has no other price
        self.assertEqual(aicore().book().state().cash, px(50000.00 - 502.00))
        # 12/09: hangs
        model.script = "hang"
        model.go = False
        cycle("2026-12-09", 9, 45)
        self.assertTrue(running())
        for i in range(46, 50):
            cycle("2026-12-09", 9, i)
        self.assertTrue(running())
        cycle("2026-12-09", 16, 45)
        self.assertFalse(running())
        o = ai_open(w.prod_root, "2026-12-09")
        self.assertIsNotNone(o)
        self.assertEqual(o["ai"]["result"], "error")
        self.assertEqual(o["ai"]["why"], "the AI call was still running at the close: stopped")
        self.assertTrue(o["ai"].get("cost_estimated", False))
        # 12/10: the manager restarts while the call runs: lost, not asked again
        model.script = "hang"
        before = model.starts
        cycle("2026-12-10", 9, 45)
        self.assertTrue(running())
        model.abandon()   # the old process is gone with its child
        starts[0] += model.starts
        model = PollModel()
        w.restart()
        attach()
        cycle("2026-12-10", 9, 46)
        cycle("2026-12-10", 9, 47)
        self.assertFalse(running())
        self.assertEqual(starts[0] + model.starts, before + 1)
        o = ai_open(w.prod_root, "2026-12-10")
        self.assertIsNotNone(o)
        self.assertEqual(o["ai"]["result"], "lost")
        cycle("2026-12-10", 16, 45)
        # 12/11, 12/14, 12/15: an error, bad JSON, a malformed plan
        for day, script, result in (("2026-12-11", "exit1", "error"), ("2026-12-14", "bad_json", "error"),
                                    ("2026-12-15", "malformed", "rejected")):
            model.script = "answer" if script == "malformed" else script
            model.answer = {"schema": "hold_plan/1", "plans": "none"}
            cycle(day, 9, 45)
            i = 46
            while running() and i < 59:
                cycle(day, 9, i)
                i += 1
            self.assertFalse(running())
            o = ai_open(w.prod_root, day)
            self.assertIsNotNone(o, day)
            self.assertEqual(o["ai"]["result"], result, day)
            cycle(day, 16, 45)
        # the rules core: the same fills and book as alone
        self.assertEqual(w.fills(), base.fills())
        self.assertEqual(canon(w.book().to_json()), canon(base.book().to_json()))
        self.assertEqual(starts[0] + model.starts, 6)   # one call a day, the restart's day included
        # the AI book rebuilt from steps.jsonl: no call, the same book
        live = canon(aicore().book().to_json())
        os.remove(w.prod_root + "/cores/ai/hold/book.json")
        starts[0] += model.starts
        model = PollModel()
        w.restart()
        attach()
        w.mgr.cycle(AT("2026-12-15", 17, 0))
        self.assertEqual(canon(aicore().book().to_json()), live)
        self.assertEqual(model.starts, 0)

    def test_hold_ai_late_enable_skips_the_days_call(self):
        """A233: the AI hold core's call window. A core enabled (or first cycled) after the day's last start time (the
        close less ai.timeout_sec) starts no call that day: the step is made "skipped" (not "error"), no process, no
        ai_start, no cost against the cap, no AI error note; the next trading day calls as usual. A first cycle
        mid-session before that time still calls. No step on a weekend or a holiday.
          12/08 first cycle 16:36 (after the close): skipped          12/09 first cycle 15:56 (latest start 15:55): skipped
          12/10 first cycle 14:00: the call runs, its step is made    12/11 09:45: the next day calls normally
          12/12 (Saturday), 12/25 (Christmas): nothing                12/24 (closes 13:00) first cycle 12:56: skipped
        A rebuild of the book from steps.jsonl makes no call and gives the same book."""
        w = World("hold_ai_late", "tam_public", prompt_dir=prompts("hold_ai_late"))
        aaa(w.src)
        j = write_ai_core(w)   # as ops turning it on: the manager sees it first at the cycle below
        self.assertEqual(j["ai"]["timeout_sec"], 300)
        model = PollModel()
        model.script = "wait"
        model.cost = 0.25

        def attach():
            w.mgr.set_source("ai", w.src)
            w.mgr.set_ai_model("ai", model)
        w.restart()
        attach()

        def running():
            return w.mgr.cores()["ai"].ai_running()

        def ai():
            return w.mgr.cores()["ai"]

        def ai_starts():
            return sum(1 for r in jrecs(w.prod_root + "/cores/ai/hold/steps.jsonl") if r.get("type") == "ai_start")

        def noted(notes, what):
            return any(what in n for n in notes)

        def skipped_on(d, hh, mm, ends):
            notes = w.mgr.cycle(AT(d, hh, mm))
            self.assertFalse(running())
            self.assertTrue(ai().open_done(D(d)))   # the step is made (the held positions keep their stops), no call
            o = ai_open(w.prod_root, d)
            self.assertIsNotNone(o, d)
            self.assertEqual(o["ai"]["result"], "skipped")
            self.assertIn("call window ended at " + ends + " ET", o["ai"].get("why", ""))
            self.assertEqual(o["ai"].get("cost_usd", -1.0), 0.0)
            self.assertNotIn("cost_estimated", o["ai"])
            self.assertTrue(noted(notes, "ai: hold morning " + d) and noted(notes, "AI skipped"), notes)
            self.assertFalse(noted(notes, "AI error") or noted(notes, "AI call started"), notes)
            self.assertEqual(ai().book().state().ai_cost, 0.0)   # nothing against the cap
            self.assertFalse(os.path.exists(w.prod_root + "/cores/ai/hold/ai/" + d))   # not even a context file
        skipped_on("2026-12-08", 16, 36, "15:55")
        w.mgr.cycle(AT("2026-12-08", 16, 45))
        self.assertTrue(ai().close_done(D("2026-12-08")))
        skipped_on("2026-12-09", 15, 56, "15:55")
        w.mgr.cycle(AT("2026-12-09", 16, 45))
        self.assertEqual(model.starts, 0)
        self.assertEqual(ai_starts(), 0)
        alerts = w.prod_root + "/var/alerts.jsonl"
        self.assertTrue(not os.path.exists(alerts) or jrecs(alerts) == [])
        # 12/10 the first cycle mid-session, before the last start: the call runs (the step is made when it ends)
        w.mgr.cycle(AT("2026-12-10", 14, 0))
        self.assertTrue(running())
        self.assertEqual(ai_starts(), 1)
        self.assertFalse(ai().open_done(D("2026-12-10")))
        model.go = True
        mm = 1
        while running() and mm < 59:
            w.mgr.cycle(AT("2026-12-10", 14, mm))
            mm += 1
        self.assertFalse(running())
        o = ai_open(w.prod_root, "2026-12-10")
        self.assertIsNotNone(o)
        self.assertEqual(o["ai"]["result"], "ok")
        self.assertGreater(o["now"], AT("2026-12-10", 14, 0))
        self.assertAlmostEqual(o["ai"].get("cost_usd", 0.0), 0.25, places=9)
        w.mgr.cycle(AT("2026-12-10", 16, 45))
        # 12/11 the next day: the morning call as usual
        w.mgr.cycle(AT("2026-12-11", 9, 45))
        mm = 46
        while running() and mm < 59:
            w.mgr.cycle(AT("2026-12-11", 9, mm))
            mm += 1
        self.assertFalse(running())
        o = ai_open(w.prod_root, "2026-12-11")
        self.assertIsNotNone(o)
        self.assertEqual(o["ai"]["result"], "ok")
        w.mgr.cycle(AT("2026-12-11", 16, 45))
        self.assertEqual(model.starts, 2)
        # a weekend day and a holiday: no step, no call
        n = len(jrecs(w.prod_root + "/cores/ai/hold/steps.jsonl"))
        for d in ("2026-12-12", "2026-12-25"):
            w.mgr.cycle(AT(d, 9, 45))
            w.mgr.cycle(AT(d, 16, 45))
            self.assertFalse(running())
        self.assertEqual(len(jrecs(w.prod_root + "/cores/ai/hold/steps.jsonl")), n)
        self.assertEqual(model.starts, 2)
        # 12/24 closes at 13:00: the last start is 12:55
        skipped_on("2026-12-24", 12, 56, "12:55")
        w.mgr.cycle(AT("2026-12-24", 13, 45))
        self.assertEqual(model.starts, 2)
        self.assertEqual(ai_starts(), 2)
        # the book rebuilt from steps.jsonl: no call, the same book
        live = canon(ai().book().to_json())
        os.remove(w.prod_root + "/cores/ai/hold/book.json")
        model = PollModel()
        w.restart()
        attach()
        w.mgr.cycle(AT("2026-12-24", 17, 0))
        self.assertEqual(canon(ai().book().to_json()), live)
        self.assertEqual(model.starts, 0)

    def test_ai_hold_cores_start_clean(self):
        """A223 clean start: the repo's tam_ai and fam_ai start with an empty book (their virtual_cash, no position, no
        plan, no step, no AI cost), whatever the engine's or another core's books hold; nothing is seeded (no osa_core).
        The same AI backend and daily cost cap as the AI Trader's core (the twin's cores/ai_trader), and one AI call a
        day (ai.memory false: no evening review)."""
        ca = repo_core("ai_trader")
        for c in ("tam_ai", "fam_ai"):
            j = repo_core(c)
            self.assertEqual((j["model"], j["run_mode"], j["osa_core"]), ("hold_ai", "virtual", ""), c)
            self.assertEqual(j["hold"]["book"], "tam" if c == "tam_ai" else "fam")
            self.assertEqual(j["ai"].get("backend"), ca["ai"].get("backend"), c)
            self.assertEqual(j["ai"].get("model"), ca["ai"].get("model"), c)
            self.assertEqual(j["ai"].get("max_cost_usd_per_day"), ca["ai"].get("max_cost_usd_per_day"), c)
            self.assertIs(j["ai"]["memory"], False)
            w = World("hold_clean_" + c, c, prompt_dir=prompts("hold_clean_" + c))
            w.restart()
            w.mgr.cycle(AT("2026-12-08", 9, 0))   # before the morning step: loaded, nothing done
            b = w.book()
            self.assertEqual(b.state().cash, px(j["hold"]["virtual_cash"]))
            self.assertEqual((b.state().positions, b.state().closed, b.state().tickets), ({}, [], {}))
            self.assertEqual(b.state().steps, 0)
            self.assertEqual(b.state().ai_cost, 0.0)
            self.assertEqual(b.equity(), px(j["hold"]["virtual_cash"]))
            self.assertEqual(jrecs(w.prod_root + "/cores/h/hold/steps.jsonl"), [])


# ---- A467: the day in steps ----

class DayInSteps(Rebuild, unittest.TestCase):
    def test_a467_targets_and_stops_work_on_the_entry_day(self):
        """One TAM day read as it happens. JJJ: entry 50.00 (50 shares), stop 45.00, targets 52.00 (half) and 60.00.
        12/08: the 09:50 bar's low 49.90 buys 50 @ 50.00; the targets work from the next bar, the entry's own day (they
        waited for the next morning before): the 11:00 bar's high 52.30 sells 25 @ 52.00 (+50.00), known at 11:07, not
        at 16:40. The stop goes to 50.03; the 13:00 bar (open 49.60) sells the last 25 @ 49.60 (-10.00)."""
        w = World("hold_day", "tam_public")
        w.src.add(plan_json("tam-JJJ", "JJJ", ISS, 50.00, 45.00, [(52.00, 0.5), (60.00, 1.0)],
                            "2026-12-11T16:00:00-05:00", FAR))
        w.src.bar("JJJ", "2026-12-07", 50.40, 50.60, 50.10, 50.50)
        w.src.flat5("JJJ", "2026-12-08", 50.30)
        w.src.bar5("JJJ", "2026-12-08", 9, 50, 50.20, 50.30, 49.90, 50.10)
        w.src.bar5("JJJ", "2026-12-08", 11, 0, 51.00, 52.30, 50.90, 52.10)
        w.src.bar5("JJJ", "2026-12-08", 13, 0, 49.60, 49.70, 49.40, 49.50)
        through(w, "2026-12-08", 9, 30, 9, 50)
        self.assertEqual(w.fills(), [])
        through(w, "2026-12-08", 9, 55, 9, 55)
        self.assertEqual(w.fills(), ["2026-12-08 BUY 50@50.0 e"])
        through(w, "2026-12-08", 10, 0, 11, 0)
        self.assertEqual(len(w.fills()), 1)
        through(w, "2026-12-08", 11, 5, 11, 5)
        self.assertEqual(len(w.fills()), 2)
        self.same_after_rebuild(w, cal.from_et(D("2026-12-08"), 667, 150))   # a restart in the middle of the day
        through(w, "2026-12-08", 11, 10, 13, 5)
        want = ["2026-12-08 BUY 50@50.0 e", "2026-12-08 SELL 25@52.0 t1", "2026-12-08 SELL 25@49.6 sl"]
        self.assertEqual(w.fills(), want)
        self.assertEqual(w.book().realized(), px(40.00))
        through(w, "2026-12-08", 13, 10, 16, 45)
        self.assertEqual(w.fills(), want)
        self.assertEqual(w.equity(), px(50040.00))
        st = steps_of(w, "2026-12-08")
        self.assertGreater(len(st), 20)
        self.assertEqual((st[0], st[-1]), ("start", "close"))
        self.assertEqual(st.count("open"), 1)
        self.assertEqual(st.count("close"), 1)
        self.same_after_rebuild(w, AT("2026-12-08", 17, 0))

    def test_a467_tam_reads_the_plan_book_every_15_minutes(self):
        """TAM reads the plan book every 15 minutes. KKK is held from 12/08 (50 @ 50.00). 12/09: at 11:00 the model
        drops KKK and issues LLL (entry 20.00, half of 5,000 = 125 shares). The 11:05 pass (11:05:20, run at 11:07)
        sells KKK at the 11:10 bar's open 49.00 (-50.00) and buys LLL on the 11:10 bar (low 19.80) @ 20.00: that day,
        not the next morning."""
        w = World("hold_pass", "tam_public")
        w.src.add(plan_json("tam-KKK", "KKK", ISS, 50.00, 45.00, [(60.00, 1.0)], "2026-12-11T16:00:00-05:00", FAR))
        w.src.bar("KKK", "2026-12-07", 50.40, 50.60, 50.10, 50.50)
        w.src.bar("KKK", "2026-12-08", 50.50, 50.60, 49.90, 50.10)
        w.src.bar("LLL", "2026-12-08", 20.10, 20.20, 20.00, 20.10)
        w.day("2026-12-08")
        self.assertEqual(w.st().positions["tam-KKK"].shares, 50)
        w.src.flat5("KKK", "2026-12-09", 49.00)
        w.src.flat5("LLL", "2026-12-09", 20.10)
        w.src.bar5("LLL", "2026-12-09", 11, 10, 20.10, 20.10, 19.80, 20.05)
        through(w, "2026-12-09", 9, 30, 10, 55)
        w.src.list = []
        w.src.add(plan_json("tam-LLL", "LLL", "2026-12-09T11:00:00-05:00", 20.00, 18.00, [(25.00, 1.0)],
                            "2026-12-11T16:00:00-05:00", FAR))
        through(w, "2026-12-09", 11, 0, 11, 0)
        self.assertNotIn("tam-LLL", w.st().positions)
        through(w, "2026-12-09", 11, 5, 11, 15)
        self.assertEqual(w.fills(), ["2026-12-08 BUY 50@50.0 e", "2026-12-09 SELL 50@49.0 x", "2026-12-09 BUY 125@20.0 e"])
        self.assertEqual(w.journal("exit"), ["the plan is gone from the model book"])
        through(w, "2026-12-09", 11, 20, 16, 45)
        self.assertNotIn("tam-KKK", w.st().positions)
        st = steps_of(w, "2026-12-09")
        self.assertEqual(st.count("intraday+"), 25)   # 09:50 to 15:50
        self.same_after_rebuild(w, AT("2026-12-09", 17, 0))

    def test_a467_pass_times(self):
        """The pass times, as the engine's: TAM 09:50 to 15:50 every 15 minutes, FAM 10:35 to 15:35 every hour and
        15:50; an early close (12/24, 13:00) ends them at 12:50."""
        self.assertEqual(hhmm_of(hold_pass_times("fam", D("2026-12-09"))), "10:35 11:35 12:35 13:35 14:35 15:35 15:50 ")
        t = hold_pass_times("tam", D("2026-12-09"))
        self.assertEqual(len(t), 25)
        self.assertEqual(hhmm_of([t[0], t[1], t[-1]]), "09:50 10:05 15:50 ")
        self.assertEqual(hhmm_of(hold_pass_times("fam", D("2026-12-24"))), "10:35 11:35 12:35 12:50 ")

    def test_a467_a_late_start_buys_nothing_in_the_past(self):
        """A manager started at 11:02. MMM is held from 12/08 (50 @ 50.00, stop 45.00): its stop is a resting order, so
        the 09:35 bar (low 44.50, open 46.00) sold it @ 45.00. NNN is a new plan at 30.00: its buy is placed at 11:02,
        so the 10:00 bar's low 29.50 is gone by; the 12:00 bar (low 29.80) buys 83 @ 30.00."""
        w = World("hold_late", "tam_public")
        w.src.add(plan_json("tam-MMM", "MMM", ISS, 50.00, 45.00, [(60.00, 1.0)], "2026-12-11T16:00:00-05:00", FAR))
        w.src.bar("MMM", "2026-12-07", 50.40, 50.60, 50.10, 50.50)
        w.src.bar("MMM", "2026-12-08", 50.50, 50.60, 49.90, 50.10)
        w.src.bar("NNN", "2026-12-08", 30.20, 30.40, 30.10, 30.20)
        w.day("2026-12-08")
        w.src.add(plan_json("tam-NNN", "NNN", "2026-12-08T20:30:00-05:00", 30.00, 27.00, [(35.00, 1.0)],
                            "2026-12-11T16:00:00-05:00", FAR))
        w.src.flat5("MMM", "2026-12-09", 47.00)
        w.src.bar5("MMM", "2026-12-09", 9, 35, 46.00, 46.00, 44.50, 45.50)
        w.src.flat5("NNN", "2026-12-09", 30.20)
        w.src.bar5("NNN", "2026-12-09", 10, 0, 30.00, 30.10, 29.50, 29.90)
        w.src.bar5("NNN", "2026-12-09", 12, 0, 30.10, 30.10, 29.80, 30.00)
        through(w, "2026-12-09", 11, 0, 11, 30)
        want = ["2026-12-08 BUY 50@50.0 e", "2026-12-09 SELL 50@45.0 sl"]
        self.assertEqual(w.fills(), want)
        through(w, "2026-12-09", 11, 35, 16, 45)
        self.assertEqual(w.fills(), want + ["2026-12-09 BUY 83@30.0 e"])

    def test_a467_a_manual_sale_is_made_the_same_day(self):
        """The owner's sale while the market is open goes at the next 5-minute bar, not at the next day's open."""
        w = World("hold_man_day", "tam_public")
        w.src.add(plan_json("tam-PPP", "PPP", ISS, 50.00, 45.00, [(60.00, 1.0)], "2026-12-11T16:00:00-05:00", FAR))
        w.src.bar("PPP", "2026-12-07", 50.40, 50.60, 50.10, 50.50)
        w.src.bar("PPP", "2026-12-08", 50.50, 50.60, 49.90, 50.10)
        w.day("2026-12-08")
        w.src.flat5("PPP", "2026-12-09", 51.00)
        through(w, "2026-12-09", 9, 30, 12, 10)
        os.makedirs(w.prod_root + "/cores/h/manual/requests", exist_ok=True)
        rid = "20261209T121300-0001"
        q = {"schema": "manual_order/1", "id": rid, "core": "h", "action": "sell", "symbol": "PPP",
             "created": "2026-12-09T12:13:00"}
        atomic_write(w.prod_root + "/cores/h/manual/requests/" + rid + ".json", json.dumps(q))
        w.mgr.cycle(AT("2026-12-09", 12, 13))
        done, _ = read_json(w.prod_root + "/cores/h/manual/done/" + rid + ".json")
        self.assertIsNotNone(done)
        self.assertEqual(done["result"].get("reason", ""), "1 position(s) offered at the market now")
        through(w, "2026-12-09", 12, 20, 12, 20)   # the 12:15 bar: the first that began after the order
        self.assertEqual(w.fills(), ["2026-12-08 BUY 50@50.0 e", "2026-12-09 SELL 50@51.0 x"])

    def test_a467_a_forming_bar_waits(self):
        """A bar the feed is still writing is not given to the book: it is read once, when the feed says it is done."""
        osa = scratch("hold_forming")
        os.makedirs(osa + "/market/feed/2026-12-11")

        def line(ts, l, f):
            return ('{"k": "m", "s": "META", "ts": %d, "o": 10.0, "h": 11.0, "l": %s, "c": 10.5, "v": 100.0, "f": %d}\n'
                    % (ts, json.dumps(l), f))
        path = osa + "/market/feed/2026-12-11/bars.jsonl"
        t, at = AT("2026-12-11", 9, 30), cal.from_et(D("2026-12-11"), 575, 20)
        with open(path, "w") as fh:
            fh.write(line(t, 9.9, 0))
        src = OsaHoldSource(osa, "tam", "")
        self.assertNotEqual(src.bars5("META", D("2026-12-11"), at), [])
        self.assertEqual(src.bars5_final("META", D("2026-12-11"), at), [])
        self.assertNotEqual(src.bars5_final("META", D("2026-12-11"), t + 300 + 600), [])   # never finished: settled
        with open(path, "a") as fh:
            fh.write(line(t, 9.2, 1))
        v = src.bars5_final("META", D("2026-12-11"), at)
        self.assertEqual(len(v), 1)
        self.assertEqual(v[0].l, px(9.2))


# ---- A468, A486, A487, A488: the hold AI through the day ----

def shipped_ai(core, j):
    """A488: the AI cores as shipped: a day from 04:00 to 20:00, 7 and 2 calls."""
    s = repo_core(core)
    j["enabled"] = True
    for k in ("open_at", "close_delay_min", "extended_hours"):
        j["hold"][k] = s["hold"][k]
    j["ai"]["hold_call_times"] = s["ai"]["hold_call_times"]
    return s


def ext_bars(w, s, day, p):
    for m in range(240, 1200, 5):
        w.src.bar5(s, day, m // 60, m % 60, p, p, p, p)


class AiThroughTheDay(Rebuild, unittest.TestCase):
    def test_a468_the_ai_is_called_through_the_day(self):
        """The hold AI is asked at the morning step and then at its book's own times (A468); its positions are watched
        and its orders kept all day."""
        w = ai_world("hold_ai_day", "tam_ai")
        ai = CostStub({"schema": "hold_plan/1", "plans": [ai_plan("AAA", 50.00, 45.00, [52.00], {"shares": 10})]}, 0.25)
        w.mgr.set_ai_model("h", ai)
        w.src.bar("AAA", "2026-12-07", 50.40, 50.60, 50.10, 50.50)
        w.src.flat5("AAA", "2026-12-08", 50.20)
        w.src.bar5("AAA", "2026-12-08", 10, 0, 50.20, 50.20, 49.90, 50.10)
        w.src.bar5("AAA", "2026-12-08", 14, 0, 51.00, 52.40, 51.00, 52.20)
        through(w, "2026-12-08", 9, 30, 10, 35)
        self.assertEqual(ai.calls, 1)
        self.assertEqual(ai.last_context["calls"], ["09:40", "10:40", "11:40", "12:40", "13:40", "14:40", "15:40"])
        w.restart()   # a restart does not ask again before the next call's time
        w.mgr.set_ai_model("h", ai)
        through(w, "2026-12-08", 10, 36, 10, 36)
        self.assertEqual(ai.calls, 1)
        through(w, "2026-12-08", 10, 40, 10, 55)
        self.assertEqual(ai.calls, 2)
        # the same stock again: a second plan
        self.assertIn("ai-2026-12-08-AAA", w.st().positions)
        self.assertIn("ai-2026-12-08-AAA-2", w.st().positions)
        through(w, "2026-12-08", 11, 0, 16, 45)
        self.assertEqual(ai.calls, 7)
        self.assertEqual(w.st().ai_cost, 7 * 0.25)
        f = w.fills()
        self.assertGreaterEqual(len(f), 2)
        self.assertEqual(f[0], "2026-12-08 BUY 10@50.0 e")
        self.assertGreaterEqual(f.count("2026-12-08 SELL 10@52.0 t1"), 1)
        self.same_after_rebuild(w, AT("2026-12-08", 17, 0))
        # FAM: the morning step and 15:35
        v = ai_world("hold_ai_fam_day", "fam_ai")
        two = CostStub({"schema": "hold_plan/1"}, 0.0)
        v.mgr.set_ai_model("h", two)
        through(v, "2026-12-08", 9, 30, 15, 30)
        self.assertEqual(two.calls, 1)
        through(v, "2026-12-08", 15, 35, 16, 45)
        self.assertEqual(two.calls, 2)

    def test_a486_a_late_call_takes_the_place_of_the_next(self):
        """A486 (12/23 15:40): the manager was down at the 14:40 call and back at 15:40:01: that late call is also the
        15:40:20 one. Before, tam_ai was asked at 15:40:01 and again at 15:40:32."""
        w = ai_world("hold_ai_late_call", "tam_ai")
        ai = CostStub({"schema": "hold_plan/1", "plans": []}, 0.0)
        w.mgr.set_ai_model("h", ai)
        through(w, "2026-12-08", 9, 30, 9, 45)
        self.assertEqual(ai.calls, 1)
        w.restart()
        w.mgr.set_ai_model("h", ai)
        w.mgr.cycle(AT("2026-12-08", 11, 40) + 1)
        self.assertEqual(ai.calls, 2)
        w.mgr.cycle(AT("2026-12-08", 11, 40) + 32)
        w.mgr.cycle(AT("2026-12-08", 11, 41))
        self.assertEqual(ai.calls, 2)
        w.mgr.cycle(AT("2026-12-08", 12, 40) + 32)   # the next one is at its own time
        self.assertEqual(ai.calls, 3)

    def test_a487_the_ai_cores_start_at_the_open(self):
        """A487: a core with open_at 09:30 is asked first at the open; the number of calls is the same."""
        for core in ("tam_ai", "fam_ai"):
            with self.subTest(core=core):
                w = ai_world("hold_ai_at_open_" + core, core, lambda j: j["hold"].update(open_at="09:30"))
                ai = CostStub({"schema": "hold_plan/1", "plans": [ai_plan("AAA", 51.00, 45.00, [60.00], {"shares": 10})]},
                              0.0)
                w.mgr.set_ai_model("h", ai)
                w.src.bar("AAA", "2026-12-07", 50.40, 50.60, 50.10, 50.50)
                w.src.flat5("AAA", "2026-12-08", 50.20)
                through(w, "2026-12-08", 9, 30, 9, 41)
                self.assertEqual(ai.calls, 1)
                self.assertEqual(ai.last_context["calls"][0], "09:30")
                self.assertEqual(len(ai.last_context["calls"]), 7 if core == "tam_ai" else 2)
                self.assertEqual(w.fills(), ["2026-12-08 BUY 10@50.2 e"])   # the bar of 09:35

    @unittest.skipUnless(HAVE_MARKET_TABLE and HAVE_LEARNING,
                         "the twin has no osa.cores.market_table / osa.cores.ai_learning yet")
    def test_a469_the_ai_screens_the_market_itself(self):
        """A469: the AI reads the whole market and buys a stock the feed does not carry: planned at the table's price,
        its symbol sent to the feed in the same cycle, bought only on a 5-minute bar that began after the order. Its
        list of stocks is kept."""
        w = ai_world("hold_ai_screen", "tam_ai")
        w.osa = w.prod_root + "/osa"
        w.restart()
        snaps = w.osa + "/market/snapshots/sip/"
        os.makedirs(snaps, exist_ok=True)

        def snap(at, p):
            with open(snaps + str(at) + ".json", "w") as f:
                f.write(json.dumps({"NEW": {"latestTrade": {"p": p, "t": "2026-12-08T14:39:00Z"},
                                            "dailyBar": {"o": 9.5, "h": 10.2, "l": 9.4, "c": p, "v": 5000,
                                                         "t": "2026-12-08T05:00:00Z"},
                                            "prevDailyBar": {"c": 8.0, "v": 900}}}))
        snap(AT("2026-12-08", 9, 39), 10.00)
        snap(AT("2026-12-08", 9, 55), 99.00)   # later than the call: not known yet
        ai = CostStub({"schema": "hold_plan/1", "plans": [ai_plan("NEW", 10.50, 0, [], {"shares": 10})],
                       "screen": [{"symbol": "new", "side": "long", "score": 90}, "BBB", {"score": 1}],
                       "screen_why": "test", "suggest": [{"setting": "plan_dollars", "value": 9, "why": "w"}]}, 0.0)
        w.mgr.set_ai_model("h", ai)
        atomic_write(w.prod_root + "/learning/brief.md", "x")   # A472: there are learning tables
        through(w, "2026-12-08", 9, 30, 9, 41)
        self.assertEqual(ai.calls, 1)
        self.assertEqual(ai.last_context["learning"].get("folder", ""), w.prod_root + "/learning")
        self.assertEqual(jrecs(w.prod_root + "/cores/h/suggestions.jsonl")[0].get("setting", ""), "plan_dollars")
        self.assertEqual(ai.last_context["market_table"].get("time", ""), "2026-12-08T09:39:00")
        self.assertEqual(w.book().mark_of("NEW"), px(10.00))
        f, _ = read_json(hold_symbols_path(w.prod_root))
        self.assertEqual(f["symbols"], ["NEW"])
        f, _ = read_json(w.prod_root + "/screeners/h/screen.json")
        self.assertEqual(json.dumps(f["picks"], sort_keys=True, separators=(",", ":")),
                         '[{"score":90,"side":"long","symbol":"NEW"},{"symbol":"BBB"}]')
        through(w, "2026-12-08", 9, 42, 9, 59)
        self.assertEqual(w.fills(), [])   # no bar of the feed: no fill, whatever the table says
        w.src.bar5("NEW", "2026-12-08", 9, 35, 9.00, 9.10, 8.90, 9.00)    # the feed's bars of before the order come with it
        w.src.bar5("NEW", "2026-12-08", 10, 0, 10.20, 10.30, 10.10, 10.20)
        through(w, "2026-12-08", 10, 0, 10, 10)
        self.assertEqual(w.fills(), ["2026-12-08 BUY 10@10.2 e"])

    def test_a470_the_ai_sells_short(self):
        """A470: the AI sells short. AAA sold at 50.20 (its limit 50.00 or better), half covered at the target 48.00,
        the stop moved to 51.00 and hit there; the money is set aside while it is short and the book is the same after a
        restart and a rebuild."""
        w = ai_world("hold_ai_short", "tam_ai")
        w.mgr.cycle(AT("2026-12-08", 8, 0))   # the core is loaded by the first cycle
        start = w.st().cash
        s = {"ticker": "AAA", "side": "short", "sell": 50.00, "stop": 55.00, "targets": [{"price": 48.00, "part": 0.5}],
             "shares": 100}
        ai = CostStub({"schema": "hold_plan/1", "plans": [s]}, 0.0)
        w.mgr.set_ai_model("h", ai)
        w.src.bar("AAA", "2026-12-07", 50.40, 50.60, 50.10, 50.50)
        w.src.flat5("AAA", "2026-12-08", 50.20)
        w.src.bar5("AAA", "2026-12-08", 10, 0, 49.00, 49.20, 47.90, 48.50)
        through(w, "2026-12-08", 9, 30, 9, 55)
        pid = "ai-2026-12-08-AAA"
        self.assertIn(pid, w.st().positions)
        self.assertTrue(w.st().positions[pid].is_short())
        self.assertEqual(w.st().cash, start - px(50.20) * 100)
        self.assertEqual(w.equity(), start)
        through(w, "2026-12-08", 10, 0, 10, 10)   # half at 48.00: + 2.20 x 50; the other half is back at 50.20
        self.assertEqual(w.st().positions[pid].realized, px(2.20) * 50)
        self.assertEqual(w.equity(), start + px(2.20) * 50)
        w.restart()
        move = CostStub({"schema": "hold_plan/1", "adjust": [{"ticker": "AAA", "stop": 49.00},
                                                              {"ticker": "AAA", "stop": 51.00}]}, 0.0)
        w.mgr.set_ai_model("h", move)
        w.src.bar5("AAA", "2026-12-08", 11, 30, 50.50, 51.40, 50.40, 51.20)
        through(w, "2026-12-08", 10, 15, 10, 55)
        self.assertEqual(move.calls, 1)
        self.assertEqual(len(move.last_context["positions"]), 1)
        self.assertEqual(move.last_context["positions"][0].get("side", ""), "short")
        through(w, "2026-12-08", 11, 0, 11, 35)
        self.assertEqual(w.fills(), ["2026-12-08 SHORT 100@50.2 e", "2026-12-08 COVER 50@48.0 t1",
                                     "2026-12-08 COVER 50@51.0 sl"])
        through(w, "2026-12-08", 11, 45, 16, 45)
        self.assertEqual(w.st().cash, start + px(2.20) * 50 - px(0.80) * 50)
        self.assertEqual(w.st().positions, {})
        self.assertTrue(w.st().closed[-1].is_short)
        self.assertEqual(w.st().closed[-1].risk, px(50.20) * 100 // px(50.00) * px(55.00) - px(50.20) * 100)
        told = any(r.get("type") == "retire" and r.get("borrow") == "borrow not checked, no fee charged"
                   for r in w.journal_recs())
        self.assertTrue(told)
        self.same_after_rebuild(w, AT("2026-12-08", 17, 0))

    def test_a470_a_short_owes_the_dividend_and_splits(self):
        """A470: what is owed on a short: the dividend; a reverse split; a price over the stop: no sale; a plan that is
        no short."""
        book = HoldBook(HoldSettings())
        start = book.state().cash
        e = {"ticker": "AAA", "side": "short", "sell": 10.00, "stop": 12.00, "shares": 15}
        p = hold_ai_plans({"plans": [e]}, D("2026-12-08"), AT("2026-12-08", 9, 40), "tam")[0]
        back, _ = parse_hold_plan(hold_plan_json(p))
        self.assertTrue(back is not None and back.is_short and back.stop == px(12.00))
        book.adopt(p, AT("2026-12-08", 9, 40))
        self.assertTrue(book.buy(p.id, "e", 15, px(10.00), AT("2026-12-08", 9, 40)))
        b = Bar(AT("2026-12-08", 9, 40), px(10.00), px(10.00), px(10.00), px(10.00), 100000)
        self.assertEqual(len(book.on_bar("AAA", b)), 1)
        book.mark("AAA", px(10.00))
        self.assertEqual(book.equity(), start)
        self.assertEqual(book.apply_dividends([Dividend("AAA", "2026-12-09", 0.10)], D("2026-12-09"),
                                              AT("2026-12-09", 9, 30)), 1)
        self.assertEqual(book.equity(), start - px(0.10) * 15)
        r = Split("AAA", "2026-12-10", 1, 10)
        self.assertEqual(book.apply_splits([r], D("2026-12-10"), AT("2026-12-10", 9, 30)), 1)
        self.assertEqual(book.state().positions[p.id].shares, 1)
        # the half share is paid at the price it was sold for: nothing gained or lost
        self.assertEqual(book.equity(), start - px(0.10) * 15)
        self.assertEqual(book.state().positions[p.id].stop, px(120.00))

        def err(x):
            return hold_plan_error(x, D("2026-12-08"))
        self.assertEqual(err(e), "")
        e["stop"] = 9.00
        self.assertNotEqual(err(e), "")
        del e["stop"]
        self.assertEqual(err(e), "")
        e["side"] = "sideways"
        self.assertNotEqual(err(e), "")

    def test_a488_the_ai_cores_trade_outside_the_session(self):
        """Bought before the open at 08:05, its target sold after the close; the evening step is at 20:15."""
        w = World("hold_ai_ext", "tam_ai", lambda j: shipped_ai("tam_ai", j), prompts("hold_ai_ext"))
        ai = CostStub({"schema": "hold_plan/1", "plans": [ai_plan("AAA", 51.00, 45.00, [60.00], {"shares": 10})]}, 0.0)
        w.mgr.set_ai_model("h", ai)
        w.src.bar("AAA", "2026-12-07", 50.40, 50.60, 50.10, 50.50)
        ext_bars(w, "AAA", "2026-12-08", 50.20)
        w.src.bar5("AAA", "2026-12-08", 17, 30, 60.5, 61, 60.4, 60.8)
        through(w, "2026-12-08", 4, 0, 8, 10)
        self.assertEqual(ai.calls, 1)
        self.assertEqual(ai.last_context["calls"], ["08:00", "09:30", "11:00", "12:30", "14:00", "15:30", "17:00"])
        self.assertEqual(ai.last_context.get("calls_left", -1), 6)
        self.assertEqual(ai.last_context["session"].get("from", ""), "04:00")
        self.assertEqual(ai.last_context["session"].get("to", ""), "20:00")
        self.assertEqual(w.fills(), ["2026-12-08 BUY 10@50.2 e"])
        quiet = CostStub({"schema": "hold_plan/1", "plans": []}, 0.0)
        w.mgr.set_ai_model("h", quiet)
        through(w, "2026-12-08", 8, 15, 20, 10)
        self.assertEqual(quiet.calls, 6)
        self.assertEqual(w.fills(), ["2026-12-08 BUY 10@50.2 e", "2026-12-08 SELL 10@60.5 t1"])
        self.assertEqual(w.st().last_close, "")
        w.mgr.cycle(AT("2026-12-08", 20, 16))
        self.assertEqual(w.st().last_close, "2026-12-08")
        self.same_after_rebuild(w, AT("2026-12-08", 20, 30))

    def test_a488_off_means_the_regular_session(self):
        """The rules cores, and an AI core without the setting, keep the regular session on the same feed."""
        w = ai_world("hold_ai_no_ext", "tam_ai")
        ai = CostStub({"schema": "hold_plan/1", "plans": [ai_plan("AAA", 51.00, 45.00, [60.00], {"shares": 10})]}, 0.0)
        w.mgr.set_ai_model("h", ai)
        w.src.bar("AAA", "2026-12-07", 50.40, 50.60, 50.10, 50.50)
        ext_bars(w, "AAA", "2026-12-08", 50.20)
        w.src.bar5("AAA", "2026-12-08", 8, 0, 40, 40, 40, 40)
        w.src.bar5("AAA", "2026-12-08", 16, 10, 40, 40, 40, 40)
        through(w, "2026-12-08", 4, 0, 9, 35)
        self.assertEqual(ai.calls, 0)
        through(w, "2026-12-08", 9, 40, 16, 45)
        self.assertEqual(ai.last_context["session"].get("from", ""), "09:30")
        for f in w.fills():
            self.assertNotIn("SELL", f)
        self.assertEqual(w.st().last_close, "2026-12-08")

    def test_a488_a_touched_stop_survives_a_restart(self):
        """A stop touched before the open sells at the next bar's open, also when the manager was restarted in
        between."""
        w = World("hold_ai_ext_stop", "tam_ai", lambda j: shipped_ai("tam_ai", j), prompts("hold_ai_ext_stop"))
        ai = CostStub({"schema": "hold_plan/1", "plans": [ai_plan("AAA", 51.00, 45.00, [], {"shares": 10})]}, 0.0)
        w.mgr.set_ai_model("h", ai)
        w.src.bar("AAA", "2026-12-07", 50.40, 50.60, 50.10, 50.50)
        ext_bars(w, "AAA", "2026-12-08", 50.20)
        w.src.bar5("AAA", "2026-12-08", 8, 30, 50, 50, 44, 44.5)
        w.src.bar5("AAA", "2026-12-08", 8, 35, 46, 47, 46, 47)
        through(w, "2026-12-08", 4, 0, 8, 35)
        self.assertEqual(len(w.fills()), 1)
        w.restart()
        w.mgr.set_ai_model("h", CostStub({"schema": "hold_plan/1", "plans": []}, 0.0))
        through(w, "2026-12-08", 8, 40, 8, 45)
        self.assertEqual(w.fills(), ["2026-12-08 BUY 10@50.2 e", "2026-12-08 SELL 10@46.0 sl"])

    def test_a488_the_ai_chooses_its_call_times(self):
        """The AI moves its calls of today, never adds one; a restart keeps its choice and the count."""
        w = World("hold_ai_next_calls", "tam_ai", lambda j: shipped_ai("tam_ai", j), prompts("hold_ai_next_calls"))
        times = ["07:00", "nonsense", "19:58"]   # gone by, no time, too late to run its full time
        for m in range(12):
            times.append("10:" + ("0" if m < 2 else "") + str(m * 5))
        ai = CostStub({"schema": "hold_plan/1", "next_calls": times}, 0.0)
        w.mgr.set_ai_model("h", ai)
        through(w, "2026-12-08", 7, 50, 8, 5)
        self.assertEqual(ai.calls, 1)
        got = [cal.hhmm(cal.to_et(t).minute) for t in w.core().ai_call_times(D("2026-12-08"))]
        self.assertEqual(got, ["10:00", "10:05", "10:10", "10:15", "10:20", "10:25"])   # six were left
        w.restart()
        quiet = CostStub({"schema": "hold_plan/1", "plans": []}, 0.0)
        w.mgr.set_ai_model("h", quiet)
        through(w, "2026-12-08", 9, 30, 9, 55)
        self.assertEqual(quiet.calls, 0)
        through(w, "2026-12-08", 10, 0, 19, 0)
        self.assertEqual(quiet.calls, 6)
        self.assertEqual(w.core().ai_calls_left(D("2026-12-08")), 0)
        through(w, "2026-12-09", 7, 50, 8, 5)   # the next day has the planned times again
        self.assertEqual(quiet.calls, 7)
        self.assertEqual(quiet.last_context.get("calls_left", -1), 6)


if __name__ == "__main__":
    unittest.main()
