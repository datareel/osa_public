# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The AI Trader, batch B: the plan maxima (A141), the context's row and session facts (H21), the day's hours
(A492), the market table and own list (A476 / A472), Level 2 as data, the news wake (A250b), the list (A258), the
asynchronous call and review (A165 / A181) and what the review is told (A281, A490). No test calls any AI: small
test models only."""
import os
import unittest

from osa.calendar import market as cal
from osa.core.json_io import atomic_write, dumps
from osa.core.types import Bar, px
from osa.cores import level2_context
from osa.cores.ai_trader import (AiMarket, AiModel, AiTraderStrategy, MemoryReviewInput, ModelReply, StubModel,
                                  run_memory_review, validate_trade_plan)
from osa.store.market_source import PlanRow
from osa.trading.level2_book import level2_day_path
from osa.trading.session import Session
from osa.trading.strategy import MarketBook, StrategyContext

from . import scen
from .scen import scratch
from .test_ai import EMPTY, Desk, MemModel, ai_core, fill_all, mem_of, plan, strategy


class AsyncModel(AiModel):
    """A model whose call and review run for `polls` polls before they answer (nothing is called)."""

    def __init__(self, decision, polls=2):
        super().__init__()
        self.d, self.polls = decision, polls
        self.left = 0
        self.starts = self.abandons = 0
        self.review_left = 0
        self.staging = ""

    def decide(self, prompt, context, folder, now):
        return ModelReply(ok=True, fresh=True, decision=self.d)

    def can_start(self):
        return True

    def can_review(self):
        return True

    def start(self, prompt, context, folder, now):
        self.starts += 1
        self.left = self.polls
        return True, ModelReply()

    def poll(self, now):
        self.left -= 1
        if self.left > 0:
            return False, ModelReply()
        return True, ModelReply(ok=True, fresh=True, decision=self.d, cost_usd=0.25)

    def abandon(self):
        self.abandons += 1

    def start_review(self, prompt, context, staging, now):
        self.review_left = self.polls
        self.staging = staging
        return True, ModelReply()

    def poll_review(self, now):
        self.review_left -= 1
        if self.review_left > 0:
            return False, ModelReply()
        atomic_write(os.path.join(self.staging, "notes.md"), "# lessons\n- async review\n")
        return True, ModelReply(ok=True, cost_usd=0.5)


def entry(e):
    return {"schema": "trade_plan/1", "entries": [e]}


class PlanChecks(unittest.TestCase):
    def test_null_fields_are_left_out_and_never_throw(self):
        plans = [
            entry({"ticker": "QZAA", "buy": 10.0, "stop": 9.0, "target": 12.0, "side": None}),
            entry({"ticker": "QZAA", "buy": 10.0, "stop": 9.0, "target": 12.0, "entry": None}),
            {"schema": "trade_plan/1", "side": None, "cancel_all": None, "cancel": None, "exit": None,
             "entries": [{"ticker": "QZAA", "buy": 10.0, "stop": 9.0, "target": 12.0, "shares": None, "dollars": None,
                          "setup": None, "reason": None}]},
        ]
        for i, p in enumerate(plans):
            self.assertEqual(validate_trade_plan(p), "")
            d = Desk(ai_core(), "aib_null_%d" % i)
            d.last("QZAA", 10.00)
            st = strategy()
            st.apply(d.ctx(), p)
            self.assertEqual(len(d.entries()), 1)
            self.assertEqual(d.count("placed"), 1)

    def test_maxima(self):
        e = {"ticker": "QZAA", "buy": 10.0}
        self.assertIn("shares is over", validate_trade_plan(entry(dict(e, shares=1e30))))
        self.assertIn("dollars is over", validate_trade_plan(entry(dict(e, dollars=1e30))))
        self.assertIn("buy is over", validate_trade_plan(entry({"ticker": "QZAA", "buy": 1e30})))
        self.assertIn("stop is over", validate_trade_plan(entry(dict(e, stop=2e7))))
        self.assertTrue(validate_trade_plan(entry(dict(e, target=2e7))).endswith("target is over 10000000.0"))
        self.assertEqual(validate_trade_plan(entry({"ticker": "QZAA", "buy": 999999.0, "shares": 1e7,
                                                    "dollars": 1e9})), "")
        self.assertEqual(validate_trade_plan(entry({"ticker": "QZAA", "buy": 2e6, "stop": 1.9e6})), "")

    def test_a_plan_that_throws_is_rejected(self):
        class Bad(StubModel):
            pass
        d = Desk(ai_core(), "aib_throw")
        st = AiTraderStrategy(Bad(EMPTY), "", d.folder)

        def boom(ctx, dd):
            raise ValueError("boom")
        st.apply = boom
        st.on_minute(d.ctx(10, 1))
        self.assertTrue(any(r.get("result") == "rejected" and r.get("why") == "the trade plan could not be applied: "
                            "boom" for r in d.decisions()))


class Context(unittest.TestCase):
    def test_score_change_volume_news_and_trend(self):
        d = Desk(ai_core(), "aib_h21")
        for m in range(41):
            d.book.add("QZAA", Bar(scen.at(9, 30) + m * 60, px(10.0 + m * 0.01), px(10.05 + m * 0.01),
                                   px(9.95 + m * 0.01), px(10.0 + m * 0.01), 1000))
        st = strategy()
        ctx = d.ctx(10, 11)
        a = PlanRow(symbol="QZAA")
        a.score, a.change, a.rvol, a.catalyst, a.reward_risk = 7.5, 0.25, 3.2, 2, 2.5
        a.entry_state = "Ready"
        b = PlanRow(symbol="QZBB")
        st.on_plan(ctx, a)
        st.on_plan(ctx, b)
        st.on_news_wake(ctx, "news up_lot QZAA: QZAA wins a contract")
        c = st.context(ctx)
        self.assertEqual(c["news_now"], "news up_lot QZAA: QZAA wins a contract")
        x = {k["ticker"]: k for k in c["candidates"]}
        qa, qb = x["QZAA"], x["QZBB"]
        self.assertEqual((qa["score"], qa["change_pct"], qa["rvol"], qa["news_points"], qa["reward_risk"]),
                         (7.5, 25.0, 3.2, 2.0, 2.5))
        self.assertEqual(qa["entry_state"], "Ready")
        self.assertEqual(qa["session"]["volume"], 41000)
        self.assertEqual(qa["session"]["high"], 10.45)
        self.assertEqual(qa["session"]["low"], 9.95)
        self.assertGreater(qa["session"]["move_30m_pct"], 0)
        self.assertTrue(qa["session"]["above_vwap"])
        for k in ("score", "change_pct", "rvol", "news_points", "reward_risk", "entry_state", "session"):
            self.assertNotIn(k, qb)

    def test_the_days_hours(self):
        d = Desk(ai_core(), "aib_hours")
        st = strategy()
        c = st.context(d.ctx())
        self.assertEqual(c["hours"], {"regular_open": "09:30", "regular_close": "16:00", "day_end": "20:00",
                                      "early_close": False})
        eve = cal.Date(2026, 12, 24)
        s = Session(ai_core(), scratch("aib_hours_eve"), eve)
        e = st.context(StrategyContext(s, MarketBook(), cal.from_et(eve, 10 * 60)))
        self.assertEqual((e["hours"]["regular_close"], e["hours"]["day_end"], e["hours"]["early_close"]),
                         ("13:00", "17:00", True))

    def test_market_table_own_list_and_learning(self):
        d = Desk(ai_core(), "aib_a476")
        st = strategy()
        ctx = d.ctx(10, 11)
        self.assertNotIn("market_table", st.context(ctx))
        kept, got, suggested, tables = [], [], [], [None]
        m = AiMarket(folder="/nowhere/table", table=lambda: {"folder": "/nowhere/table", "age_sec": 40})
        st.set_market(m)
        self.assertEqual(st.context(ctx)["market_table"]["age_sec"], 40)
        self.assertIn("/nowhere/table", st.model.read_paths)
        m.screen = lambda t, picks, why: (kept.append(1), got.append((picks, why)), (True, ""))[2]
        m.learning = lambda: tables[0]
        m.suggest = lambda t, lst: (suggested.append(len(lst)), True)[1]
        st.set_market(m)
        self.assertNotIn("learning", st.context(ctx))
        tables[0] = {"folder": "/nowhere/learning"}
        self.assertEqual(st.context(ctx)["learning"], tables[0])
        p = {"schema": "trade_plan/1", "entries": [], "screen": [{"symbol": "QZZZ"}], "screen_why": "volume",
             "suggest": [{"setting": "s"}]}
        own = AiTraderStrategy(StubModel(p), "", d.folder)
        own.set_market(m)
        own.on_minute(ctx)
        self.assertEqual((len(kept), sum(suggested)), (1, 1))
        self.assertEqual(got[0], ([{"symbol": "QZZZ"}], "volume"))
        replay = AiTraderStrategy(StubModel(p), "", d.folder)
        replay.on_minute(ctx)
        self.assertEqual((len(kept), sum(suggested)), (1, 1))
        # a list that cannot be kept is an error decision; the plan is still applied
        bad = AiTraderStrategy(StubModel(p), "", d.folder)
        bad.set_market(AiMarket(screen=lambda t, picks, why: (False, "disk")))
        bad.on_minute(ctx)
        self.assertTrue(any(r.get("why") == "its list of stocks could not be kept" for r in d.decisions()))

    def test_level2_book_of_the_candidates(self):
        d = Desk(ai_core(), "aib_level2")
        st = strategy()
        ctx = d.ctx(10, 11)
        st.on_plan(ctx, PlanRow(symbol="QZAA"))
        level2_context.publish("", 0)
        self.assertIn("missing", st.context(ctx)["level2"])
        prod_root = scratch("aib_level2_root")
        p = level2_day_path(prod_root, ctx.day_date())
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w") as f:
            f.write(dumps({"t": ctx.now() - 30, "symbol": "QZAA", "book": "level2", "ratio": 2.5, "near_ratio": 3.0,
                           "spread_pct": 0.4, "full_book": "buyers_strong"}) + "\n")
        try:
            level2_context.publish(prod_root, ctx.now(), 120)
            l2 = st.context(ctx)["level2"]
            self.assertNotIn("missing", l2)
            self.assertEqual(l2["symbols"]["QZAA"]["ratio"], 2.5)
        finally:
            level2_context.publish("", 0)


class Flow(unittest.TestCase):
    def test_list_keeps_rows_with_working_entries(self):
        d = Desk(ai_core(), "aib_list")
        d.last("QZAA", 10.00)
        st = strategy()
        ctx = d.ctx()
        for s in ("QZAA", "QZBB"):
            st.on_plan(ctx, PlanRow(symbol=s))
        st.apply(ctx, plan([{"ticker": "QZAA", "buy": 9.0, "stop": 8.5, "target": 11.0, "shares": 10}]))
        st.on_list(ctx, [PlanRow(symbol="QZCC")])
        self.assertEqual(sorted(st.candidates), ["QZAA", "QZCC"])

    def test_news_wake_decides_before_the_interval(self):
        c = ai_core()
        c.ai.every_min = 20
        c.ai.wake_gap_min = 2
        d = Desk(c, "aib_wake")
        mm = MemModel()
        st = AiTraderStrategy(mm, "", d.folder)
        st.on_minute(d.ctx(10, 0))
        st.on_minute(d.ctx(10, 1))
        self.assertEqual(mm.calls, 1)
        st.on_news_wake(d.ctx(10, 1), "news up_lot QZAA")
        st.on_minute(d.ctx(10, 1))   # inside wake_gap_min: waits
        self.assertEqual(mm.calls, 1)
        st.on_minute(d.ctx(10, 2))
        self.assertEqual(mm.calls, 2)
        # the engine clears the wake before it builds the context: the item is in the "woken" decision only
        self.assertNotIn("news_now", mm.last_context)
        self.assertTrue(any(r.get("result") == "woken" and r.get("why") == "news up_lot QZAA" for r in d.decisions()))
        st.on_minute(d.ctx(10, 3))
        self.assertEqual(mm.calls, 2)

    def test_async_call_applied_when_it_ends(self):
        d = Desk(ai_core(), "aib_async")
        d.last("QZAA", 10.00)
        m = AsyncModel(plan([{"ticker": "QZAA", "buy": 9.0, "stop": 8.5, "target": 11.0, "shares": 10}]), polls=3)
        st = AiTraderStrategy(m, "", d.folder)
        st.on_minute(d.ctx(10, 0))
        self.assertTrue(st.waiting())
        st.on_minute(d.ctx(10, 1))
        st.on_minute(d.ctx(10, 2))
        self.assertTrue(st.waiting())
        self.assertEqual(len(d.entries()), 0)
        st.on_minute(d.ctx(10, 3))
        self.assertFalse(st.waiting())
        self.assertEqual(len(d.entries()), 1)
        self.assertEqual(st.cost_today(), 0.25)
        self.assertEqual(m.starts, 1)

    def test_async_call_running_at_the_day_end_is_stopped(self):
        d = Desk(ai_core(), "aib_async_end")
        m = AsyncModel(EMPTY, polls=10)
        st = AiTraderStrategy(m, "", d.folder)
        st.on_minute(d.ctx(10, 0))
        st.on_day_end(d.ctx(20, 0))
        self.assertEqual(m.abandons, 1)
        self.assertFalse(st.waiting())
        self.assertTrue(any(r.get("why") == "the model call was still running at the day end: stopped"
                            for r in d.decisions()))

    def test_async_review_saved_when_it_ends_and_stopped_at_the_day_end(self):
        prod_root = scratch("aib_rv_async")
        d = Desk(ai_core(), "aib_rv_async_desk")
        m = AsyncModel(EMPTY, polls=1)
        st = AiTraderStrategy(m, "", d.folder)
        st.set_memory(mem_of(prod_root, "ai_trader"), [], "")
        st.on_minute(d.ctx(16, 30))
        self.assertTrue(st.reviewing)
        st.on_minute(d.ctx(16, 31))
        self.assertFalse(st.reviewing)
        self.assertEqual(st.memory().reviews()[-1]["result"], "saved")
        self.assertEqual(st.cost_today(), 0.5)
        v3 = scratch("aib_rv_async_end")
        e = Desk(ai_core(), "aib_rv_async_end_desk")
        m2 = AsyncModel(EMPTY, polls=10)
        s2 = AiTraderStrategy(m2, "", e.folder)
        s2.set_memory(mem_of(v3, "ai_trader"), [], "")
        s2.on_minute(e.ctx(16, 30))
        s2.on_day_end(e.ctx(20, 0))
        self.assertEqual(m2.abandons, 1)
        last = s2.memory().reviews()[-1]
        self.assertEqual((last["result"], last["why"]),
                         ("error", "the review was still running at the day end: stopped"))


class Review(unittest.TestCase):
    def test_a281_the_review_sees_the_days_fills_and_what_is_held(self):
        prod_root = scratch("aib_a281")
        d = Desk(ai_core(), "aib_a281_desk")
        d.last("QZAA", 10.00)
        mm = MemModel()
        st = AiTraderStrategy(mm, "", "")
        st.set_memory(mem_of(prod_root, "ai_trader"), [], "")
        ctx = d.ctx()
        st.apply(ctx, plan([{"ticker": "QZAA", "buy": 10.00, "stop": 9.50, "target": 11.00, "shares": 10}]))
        fill_all(d, st, ctx, "QZAA", Bar(scen.at(10, 0), px(10), px(10.1), px(9.9), px(10), 1000))
        self.assertEqual(d.session.held("QZAA"), 10)
        st.on_minute(d.ctx(16, 30))
        self.assertEqual(mm.reviews, 1)
        res = mm.last_review["results"]
        self.assertEqual(res["trades_today"], [])
        self.assertEqual(res["fills_today_total"], 1)
        self.assertEqual((res["fills_today"][0]["symbol"], res["fills_today"][0]["side"]), ("QZAA", "BUY"))
        self.assertEqual(res["holding_now"], [{"symbol": "QZAA", "side": "long", "qty": 10, "avg": 10.0}])
        self.assertIn("holding_now", res["holding_note"])

    def test_a490_a_day_without_a_folder_and_a_second_review(self):
        prod_root = scratch("aib_a490")
        mem = mem_of(prod_root, "hold_ai")
        mm = MemModel()
        ai = ai_core().ai
        inp = MemoryReviewInput(core="hold_ai", day="2026-12-11", now=scen.at(16, 30),
                                decisions=[{"result": "placed"}, {"result": "placed"}, {"result": "refused"}],
                                refused=[{"symbol": "QZAA"}], fills=[{"type": "fill", "symbol": "QZAA"}] * 3,
                                holding=[{"symbol": "QZAA", "setup": "test setup", "stop": 9.5}])
        r = run_memory_review(mm, mem, [], "", ai, inp)
        self.assertEqual(r.result, "saved")
        rc = mm.last_review
        self.assertEqual(rc["results"]["fills_today_total"], 3)
        self.assertEqual(rc["today"]["decision_counts"], {"placed": 2, "refused": 1})
        self.assertEqual((rc["today"]["decisions_total"], rc["today"]["refused_total"]), (3, 1))
        self.assertEqual(rc["results"]["holding_now"][0]["setup"], "test setup")
        self.assertNotIn("earlier_review", rc)
        self.assertTrue(run_memory_review(mm, mem, [], "", ai, inp).already)   # once a day
        self.assertEqual(mm.reviews, 1)
        inp.again = True
        mm.notes = "# lessons\n- reviewed again\n"
        r2 = run_memory_review(mm, mem, [], "", ai, inp)
        self.assertEqual(mm.reviews, 2)
        self.assertIn("earlier_review", mm.last_review)
        self.assertEqual(r2.result, "saved")
        self.assertNotEqual(r2.version, r.version)


if __name__ == "__main__":
    unittest.main()
