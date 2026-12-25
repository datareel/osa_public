# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The AI Trader and its memory. An AI core in virtual sets its own risk (the cash, the plan check and the daily cost
cap are kept); paper / live keep the rules gate. No test calls any AI: stub and small test models only."""
import json
import os
import shutil
import unittest

from osa.broker.broker import OrderIntent, OrderType, Purpose
from osa.calendar import market as cal
from osa.core.json_io import atomic_write, dump1, dumps
from osa.core.types import Bar, Side, px
from osa.cores.ai_memory import (FilesAiMemory, MemoryCaps, OodbAiMemory, ai_memory_db_path, ai_memory_folder,
                                  ai_memory_store_json, load_ai_memory_backend, open_ai_memory)
from osa.cores.ai_trader import (AiModel, AiTraderStrategy, GatedModel, ModelReply, StubModel, ai_halt_gate,
                                  make_model, validate_trade_plan)
from osa.cores.core_host import CoreHost
from osa.live.switches import clear_halt, set_halt
from osa.cores.trade_memory import TradeRecord
from osa.settings.settings import load_core_config
from osa.store.record_store import JsonlRecordStore, WriterClaim
from osa.trading.session import DayState, GateMode, Session, gate_mode, risk_check
from osa.trading.strategy import MarketBook, StrategyContext

from . import scen
from .scen import core, records, scratch

EMPTY = {"schema": "trade_plan/1", "entries": []}


class Desk:
    """One core's session at a time of day, with last prices, to apply plans to directly."""

    def __init__(self, cfg, name):
        self.cfg = cfg
        self.folder = scratch(name)
        self.session = Session(cfg, self.folder, scen.day())
        self.book = MarketBook()

    def last(self, s, p, hh=10, mm=0):
        self.book.add(s, Bar(scen.at(hh, mm) - 60, px(p), px(p), px(p), px(p), 1000))

    def ctx(self, hh=10, mm=0):
        return StrategyContext(self.session, self.book, scen.at(hh, mm))

    def decisions(self):
        return records(self.folder, "decisions.jsonl")

    def count(self, result):
        return sum(1 for r in self.decisions() if r.get("result") == result)

    def entries(self):
        return [o for o in self.session.open_orders() if o.in_.purpose == Purpose.Entry]


def ai_core(name="ai_trader"):
    c = core("ai_trader")
    c.ai.backend = "stub"
    c.name = name
    return c


def plan(entries):
    return {"schema": "trade_plan/1", "day": "2026-12-11", "entries": entries}


def strategy():
    return AiTraderStrategy(StubModel(EMPTY), "", "")


def mem_of(prod_root, name, notes_kb=16, setups_kb=16, ro=False):
    return FilesAiMemory(ai_memory_folder(prod_root, name), name, MemoryCaps(notes_kb * 1024, setups_kb * 1024), ro)


class MemModel(AiModel):
    """Counts its calls and reviews; each costs what it is told (no AI is called)."""

    def __init__(self):
        super().__init__()
        self.calls = self.reviews = 0
        self.cost = self.review_cost = 0.0
        self.notes = "# lessons\n- inverse ETFs worked in a correction tape\n"
        self.setups = ""
        self.last_context = self.last_review = None

    def decide(self, prompt, context, folder, now):
        self.calls += 1
        self.last_context = context
        return ModelReply(ok=True, fresh=True, cost_usd=self.cost, decision=dict(EMPTY))

    def review(self, prompt, context, staging, now):
        self.reviews += 1
        self.last_review = context
        atomic_write(os.path.join(staging, "notes.md"), self.notes)
        if self.setups:
            atomic_write(os.path.join(staging, "setups.json"), self.setups)
        return ModelReply(ok=True, cost_usd=self.review_cost)

    def can_review(self):
        return True


def fill_all(d, st, ctx, sym, bar):
    for f in d.session.on_bar(sym, bar):
        st.on_fill(ctx, f)


class Gate(unittest.TestCase):
    def test_gate_mode_ai_virtual_is_free_rules_otherwise(self):
        c = ai_core()
        self.assertEqual(gate_mode(c), GateMode.AiVirtualFree)
        c.run_mode = "paper"
        self.assertEqual(gate_mode(c), GateMode.Rules)
        self.assertEqual(gate_mode(core("public")), GateMode.Rules)

    def test_production_is_on_the_rules_gate(self):
        c = ai_core()
        big = OrderIntent(symbol="BIG", side=Side.Buy, type=OrderType.Limit, limit=px(10), qty=200,
                          purpose=Purpose.Entry, risk_stop=px(9))
        d = DayState(cash=px(25000))
        t = scen.at(10, 0)
        self.assertEqual(risk_check(c.trade, big, d, [], t, gate_mode(c)), "")
        c.production = True
        self.assertEqual(risk_check(c.trade, big, d, [], t, gate_mode(c)), "over max_risk_per_trade")

    def test_live_backends_are_a_stub_here(self):
        c = ai_core()
        for backend, note in (("stub", ""), ("live", "calls no AI model")):
            c.ai.backend = backend
            m = make_model(c, [])
            self.assertIsInstance(m, StubModel)
            self.assertIn(note, m.note)
            self.assertFalse(m.can_review())


class KillSwitch(unittest.TestCase):
    """A87: no AI call under HALT, on every backend that would call one (the engine's api_kill_switch_makes_no_call_
    and_reads_no_key and cli_kill_switch_makes_no_call). The gate wraps the model the manager makes; under HALT each
    cycle is an error that names the switch, no model is asked and no file is written; after the resume it asks."""

    def run_gated(self, backend, what):
        prod_root = scratch("ai_halt_" + backend)
        ok, err = set_halt(prod_root, "test stop", scen.at(9, 0))
        self.assertTrue(ok, err)
        c = ai_core()
        c.ai.backend = backend
        c.ai.every_min = 1
        self.assertIsInstance(make_model(c, [], ai_halt_gate(prod_root)), GatedModel)   # as the manager makes it
        inner = MemModel()
        d = Desk(c, "ai_halt_desk_" + backend)
        folder = scratch("ai_halt_ai_" + backend)
        st = AiTraderStrategy(GatedModel(inner, ai_halt_gate(prod_root), what), "", folder)
        for i in range(3):
            st.on_minute(d.ctx(10, i))
        self.assertEqual(inner.calls, 0)
        self.assertEqual(os.listdir(folder), [])   # not even a context file
        said = [r for r in d.decisions() if r.get("result") == "error" and r["why"].startswith("kill switch on (HALT since")
                and ("test stop): no " + what + " call") in r["why"]]
        self.assertEqual(len(said), 3)
        ok, err = clear_halt(prod_root, "RESUME", scen.at(10, 5))
        self.assertTrue(ok, err)
        st.on_minute(d.ctx(10, 6))
        self.assertEqual(inner.calls, 1)

    def test_cli_kill_switch_makes_no_call(self):
        self.run_gated("live", "AI CLI")

    def test_api_kill_switch_makes_no_call(self):
        self.run_gated("api", "AI API")

    def test_stub_and_recorded_are_not_gated(self):
        prod_root = scratch("ai_halt_none")
        c = ai_core()
        for backend in ("stub", "recorded"):
            c.ai.backend = backend
            self.assertNotIsInstance(make_model(c, [], ai_halt_gate(prod_root)), GatedModel)

    def test_api_core_file_loads_disabled_and_off_the_registry(self):
        c = core("ai_alt")
        self.assertEqual(c.name, "ai_alt")
        self.assertFalse(c.enabled)
        self.assertEqual(c.model, "ai_trader")
        self.assertEqual(c.ai.backend, "api")
        self.assertEqual(c.run_mode, "virtual")
        self.assertEqual(c.osa_core, "ai_alt_trader")
        self.assertEqual(c.ai.max_cost_usd_per_day, 3.0)
        self.assertTrue(c.ai.price_in_usd_per_mtok > 0 and c.ai.price_out_usd_per_mtok > 0)
        self.assertTrue(c.ai.memory)
        self.assertEqual(c.warnings, [])
        self.assertEqual(gate_mode(c), GateMode.AiVirtualFree)
        root = scratch("ai_alt_host")
        os.makedirs(os.path.join(root, "cores", "ai_alt"))
        shutil.copy(os.path.join(scen.REPO, "cores", "ai_alt", "core.json"), os.path.join(root, "cores", "ai_alt"))
        shutil.copy(os.path.join(scen.REPO, "cores", "registry.json"), os.path.join(root, "cores"))
        host = CoreHost(root, False)
        host.begin_cycle(scen.at(10, 0))
        self.assertNotEqual(host.production(), "ai_alt")
        st = host.core("ai_alt")
        self.assertTrue(st is not None and st.good and not st.cfg.enabled)
        self.assertNotIn("ai_alt", host.running())
        # the twin calls no AI model: the api backend runs as the stub, and says so
        m = make_model(c, [])
        self.assertIsInstance(m, StubModel)
        self.assertIn("calls no AI model", m.note)


class OwnRules(unittest.TestCase):
    """The owner 12/23 ("AI cores make their own rules"): an AI short sale in virtual needs only its sale price, as a
    long (ai.own_short_levels, shipped off). The engine's ai_short_without_stop_or_target_is_placed_in_virtual and
    ai_short_levels_ship_off."""

    def test_ai_short_without_stop_or_target_is_placed_in_virtual(self):
        # No stop and no target: placed; filled, no cover stop or target is placed and the AI covers it itself. A
        # sale limit 20% under the last price (over the rules cores' short_limit_band_pct) is its own call too. A stop
        # that is not over the sale is still refused (not a valid order), and paper refuses a short without a stop.
        c = ai_core()
        c.ai.own_short_levels = True   # shipped off: test_ai_short_levels_ship_off
        c.trade.allow_short = True
        c.trade.short_limit_band_pct = 10
        d = Desk(c, "ai_short_nostop")
        for s in ("QZTS", "QZTD", "QZTB"):
            d.last(s, 20.00)
        st = strategy()
        ctx = d.ctx()
        st.apply(ctx, plan([{"ticker": "QZTS", "side": "short", "buy": 20.00, "shares": 50},
                            {"ticker": "QZTD", "side": "short", "buy": 16.00, "shares": 10},
                            {"ticker": "QZTB", "side": "short", "buy": 20.00, "stop": 19.00, "shares": 10}]))
        self.assertEqual(d.count("placed"), 2)
        self.assertEqual(d.count("refused"), 1)
        fill_all(d, st, ctx, "QZTS", Bar(scen.at(10, 0), px(20), px(20.1), px(19.9), px(20), 1000))
        self.assertEqual(d.session.held_short("QZTS"), 50)
        self.assertEqual(d.session.open_orders("QZTS"), [])   # no cover stop, no cover target
        # later bars far over and under the sale: no break-even, no trail, no stop placed (no R)
        for m in range(1, 4):
            fill_all(d, st, ctx, "QZTS", Bar(scen.at(10, m), px(15), px(25), px(14), px(15), 1000))
        self.assertEqual(d.session.held_short("QZTS"), 50)
        self.assertEqual(d.session.open_orders("QZTS"), [])
        st.apply(ctx, {"schema": "trade_plan/1", "exit": ["QZTS"]})
        o = d.session.open_orders("QZTS")
        self.assertEqual(len(o), 1)
        self.assertTrue(o[0].in_.type == OrderType.Market and o[0].in_.side == Side.Cover and o[0].in_.qty == 50)
        # the same short in paper: the rules side refuses it (no stop)
        paper = ai_core()
        paper.ai.own_short_levels = True
        paper.trade.allow_short = True
        paper.run_mode = "paper"
        p = Desk(paper, "ai_short_nostop_paper")
        p.last("QZTS", 20.00)
        sp = strategy()
        sp.apply(p.ctx(), plan([{"ticker": "QZTS", "side": "short", "buy": 20.00, "shares": 50}]))
        self.assertEqual(p.count("placed"), 0)

    def test_ai_short_levels_ship_off(self):
        # with ai.own_short_levels false (the default) an AI short in virtual still needs its stop and target, as
        # before, and the sale price band applies
        c = ai_core()
        self.assertFalse(c.ai.own_short_levels)
        c.trade.allow_short = True
        c.trade.short_limit_band_pct = 10
        d = Desk(c, "ai_short_levels_off")
        d.last("QZTS", 20.00)
        d.last("QZTD", 20.00)
        st = strategy()
        st.apply(d.ctx(), plan([{"ticker": "QZTS", "side": "short", "buy": 20.00, "shares": 50},
                                {"ticker": "QZTD", "side": "short", "buy": 16.00, "stop": 17.00, "target": 15.00,
                                 "shares": 10}]))
        self.assertEqual(d.count("placed"), 0)   # QZTS: no stop; QZTD: 20% under the last price, over the 10% band

    def test_the_settings_ship_off_and_are_checked(self):
        c = ai_core()
        self.assertEqual((c.ai.prompt_note, c.ai.own_short_levels), ("", False))
        from osa.settings.settings import AI_FIELDS
        a = type(c.ai)()
        self.assertEqual(AI_FIELDS["prompt_note"]("x" * 1001, a), "must be a text of at most 1000 characters")
        self.assertEqual(AI_FIELDS["prompt_note"](1, a), "must be a text of at most 1000 characters")
        self.assertEqual(AI_FIELDS["prompt_note"]("the owners removed a section of your notes", a), "")
        self.assertEqual(a.prompt_note, "the owners removed a section of your notes")
        self.assertEqual(AI_FIELDS["own_short_levels"]("yes", a), "must be true or false")
        self.assertEqual(AI_FIELDS["own_short_levels"](True, a), "")
        self.assertTrue(a.own_short_levels)

    def test_the_operators_note_ends_the_prompt(self):
        from osa.cores.runner import make_strategy
        pd = scratch("ai_prompt_note")
        atomic_write(os.path.join(pd, "trade_plan.md"), "the prompt\n")
        c = ai_core()
        c.ai.prompt_note = "a note from the operators"

        class Src:
            def decisions(self, day):
                return []
        st = make_strategy(c, Src(), scen.day(), "", pd)
        self.assertEqual(st.prompt, "the prompt\n\na note from the operators\n")
        c.ai.prompt_note = ""
        self.assertEqual(make_strategy(c, Src(), scen.day(), "", pd).prompt, "the prompt\n")


class Plans(unittest.TestCase):
    def test_malformed_plan_is_rejected_and_logged(self):
        self.assertEqual(validate_trade_plan(plan([{"ticker": "OK", "buy": 10.0}])), "")
        self.assertNotEqual(validate_trade_plan([]), "")
        self.assertNotEqual(validate_trade_plan({"schema": "trade_plan/2"}), "")
        self.assertNotEqual(validate_trade_plan(plan([{"ticker": "lower", "buy": 10.0}])), "")
        self.assertNotEqual(validate_trade_plan(plan([{"ticker": "NOBUY"}])), "")
        self.assertEqual(validate_trade_plan(plan([{"ticker": "MKT", "entry": "marketable"}])), "")
        self.assertNotEqual(validate_trade_plan(plan([{"ticker": "NEG", "buy": 10.0, "stop": -1}])), "")
        self.assertNotEqual(validate_trade_plan(plan([{"ticker": "STR", "buy": "10"}])), "")
        self.assertNotEqual(validate_trade_plan({"schema": "trade_plan/1", "cancel": "ABC"}), "")
        self.assertEqual(validate_trade_plan({"schema": "trade_plan/1", "entries": None, "side": "both"}), "")
        self.assertEqual(validate_trade_plan({"schema": "trade_plan/1", "exit": [1]}), "exit: 1 is not a ticker")
        d = Desk(ai_core(), "ai_bad")
        d.last("GOOD", 10.00)
        st = strategy()
        st.apply(d.ctx(), plan([{"ticker": "GOOD", "buy": 10.00, "stop": 9.50, "target": 11.00},
                                {"ticker": "BAD", "buy": 10.00, "shares": "lots"}]))
        self.assertEqual(d.entries(), [])
        self.assertEqual(d.count("rejected"), 1)
        why = [r["why"] for r in d.decisions() if r.get("result") == "rejected"][0]
        self.assertIn("entries[1] BAD: shares", why)

    def test_cost_cap_stops_the_calls(self):
        c = ai_core()
        c.ai.every_min = 1
        c.ai.max_cost_usd_per_day = 2.5
        d = Desk(c, "ai_cap")
        m = MemModel()
        m.cost = 1.0
        st = AiTraderStrategy(m, "", "")
        for i in range(10):
            st.on_minute(d.ctx(10, i))
        self.assertEqual(m.calls, 3)
        self.assertEqual(st.cost_today(), 3.0)
        self.assertEqual(d.count("stopped"), 1)

    def test_context_tells_the_own_risk_in_virtual_and_the_limits_in_paper(self):
        d = Desk(ai_core(), "ai_ctx")
        st = strategy()
        c = st.context(d.ctx())
        self.assertEqual(c["risk"]["mode"], "own")
        self.assertNotIn("limits", c)
        self.assertEqual(c["risk"]["buying_power"], 25000.0)
        p = ai_core()
        p.run_mode = "paper"
        cp = st.context(Desk(p, "ai_ctx_p").ctx())
        self.assertEqual(cp["risk"]["mode"], "rules")
        self.assertIn("limits", cp)

    def test_a_stub_for_a_live_backend_says_so_once(self):
        c = ai_core()
        c.ai.backend = "live"
        c.ai.every_min = 1
        d = Desk(c, "ai_stub_note")
        st = AiTraderStrategy(make_model(c, []), "", "")
        for i in range(3):
            st.on_minute(d.ctx(10, i))
        self.assertEqual(d.count("stub"), 1)


class Memory(unittest.TestCase):
    def test_notes_are_read_into_the_context(self):
        prod_root = scratch("am_ctx")
        m = mem_of(prod_root, "ai_trader")
        ok, vid, why = m.write_notes_version("2026-12-10", "- buy the dip only over VWAP\n",
                                             '{"avoid": ["sub 2 dollar movers"]}', "manual", scen.at(17, 0))
        self.assertEqual((ok, vid), (True, "2026-12-10_1"))
        d = Desk(ai_core(), "am_ctx_desk")
        mm = MemModel()
        st = AiTraderStrategy(mm, "", "")
        st.set_memory(m, [], "review")
        c = st.context(d.ctx())
        self.assertEqual(c["memory"]["notes"], "- buy the dip only over VWAP\n")
        self.assertEqual(c["memory"]["setups"]["avoid"][0], "sub 2 dollar movers")
        self.assertEqual(c["memory"]["version"], "2026-12-10_1")
        self.assertEqual(c["memory"]["files"]["notes"], prod_root + "/cores/ai_trader/memory/notes.md")
        self.assertNotIn("shared_memory", c)
        self.assertEqual(mm.read_paths, [prod_root + "/cores/ai_trader/memory"])

    def test_records_the_cores_own_trades(self):
        prod_root = scratch("am_trades")
        d = Desk(ai_core(), "am_trades_desk")
        d.last("WIN", 10.00)
        st = AiTraderStrategy(MemModel(), "", "")
        st.set_memory(mem_of(prod_root, "ai_trader"), [], "")
        ctx = d.ctx()
        st.apply(ctx, plan([{"ticker": "WIN", "buy": 10.00, "stop": 9.50, "target": 11.00, "shares": 100,
                             "reason": "[vwap reclaim] holds VWAP"}]))
        fill_all(d, st, ctx, "WIN", Bar(scen.at(10, 0), px(10), px(10), px(10), px(10), 1000))
        fill_all(d, st, d.ctx(10, 5), "WIN", Bar(scen.at(10, 4), px(10.5), px(11.2), px(10.5), px(11), 1000))
        t = st.memory().trades()
        self.assertEqual(len(t), 1)
        self.assertEqual((t[0].setup, t[0].core, t[0].pnl), ("vwap reclaim", "ai_trader", 100.0))
        self.assertAlmostEqual(t[0].r_mult, 2.0)
        other = TradeRecord(**vars(t[0]))
        other.core = "someone_else"
        self.assertFalse(st.memory().add_trade(other)[0])

    def test_records_a_short_as_a_short(self):
        # a short's trade record says "short", with its R over the risk above the sale (before 12/25 an AI short was
        # kept as a long with a negative risk, so no R; those records stay as they were kept)
        prod_root = scratch("am_short")
        c = ai_core()
        c.trade.allow_short = True
        d = Desk(c, "am_short_desk")
        d.last("QZSH", 10.00)
        st = AiTraderStrategy(MemModel(), "", "")
        st.set_memory(mem_of(prod_root, "ai_trader"), [], "")
        ctx = d.ctx()
        st.apply(ctx, plan([{"ticker": "QZSH", "side": "short", "buy": 10.00, "stop": 10.50, "target": 9.00,
                             "shares": 100, "reason": "[fade] fails at VWAP"}]))
        fill_all(d, st, ctx, "QZSH", Bar(scen.at(10, 0), px(10), px(10), px(10), px(10), 1000))
        self.assertEqual(d.session.held_short("QZSH"), 100)
        fill_all(d, st, d.ctx(10, 5), "QZSH", Bar(scen.at(10, 4), px(9.5), px(9.5), px(8.8), px(9), 1000))
        t = st.memory().trades()
        self.assertEqual(len(t), 1)
        self.assertEqual((t[0].side, t[0].pnl), ("short", 100.0))
        self.assertAlmostEqual(t[0].r_mult, 2.0)   # +1.00 a share over a 0.50 risk above the sale

    def test_daily_review_writes_a_new_dated_version(self):
        prod_root = scratch("am_review")
        d = Desk(ai_core(), "am_review_desk")
        d.last("ABC", 10.00)
        sm = StubModel(EMPTY)
        sm.set_review("# lessons\n- one\n", '{"setups": [{"name": "vwap reclaim", "status": "use"}]}', 0.75)
        st = AiTraderStrategy(sm, "", "")
        st.set_memory(mem_of(prod_root, "ai_trader"), [], "the review prompt")
        st.apply(d.ctx(), plan([{"ticker": "ABC", "buy": 9.00, "shares": 10}]))
        st.on_minute(d.ctx(16, 29))
        self.assertEqual(sm.reviews, 0)
        st.on_minute(d.ctx(16, 30))
        self.assertEqual(sm.reviews, 1)
        m = st.memory()
        self.assertEqual((m.current_version(), m.notes()), ("2026-12-11_1", "# lessons\n- one\n"))
        self.assertEqual(m.setups()["setups"][0]["status"], "use")
        self.assertTrue(os.path.exists(prod_root + "/cores/ai_trader/memory/notes/2026-12-11_1.md"))
        self.assertTrue(os.path.exists(prod_root + "/cores/ai_trader/memory/setups/2026-12-11_1.json"))
        self.assertEqual(st.cost_today(), 0.75)
        self.assertEqual(sm.last_review_context["staging"]["notes"], prod_root + "/cores/ai_trader/memory/staging/notes.md")
        self.assertEqual(sm.last_review_context["results"]["entries_proposed_today"], 1)
        st.on_minute(d.ctx(17, 0))
        self.assertEqual(sm.reviews, 1)
        sm2 = StubModel(EMPTY)
        sm2.set_review("# other\n", "", 0.5)
        again = AiTraderStrategy(sm2, "", "")
        again.set_memory(mem_of(prod_root, "ai_trader"), [], "the review prompt")
        again.on_minute(d.ctx(16, 31))
        self.assertEqual(sm2.reviews, 0)
        self.assertEqual(again.cost_today(), 0.75)
        self.assertEqual(again.memory().current_version(), "2026-12-11_1")
        self.assertEqual(sum(1 for r in d.decisions() if r.get("action") == "memory_review"
                             and r.get("result") == "saved"), 1)

    def test_over_the_size_cap_keeps_the_previous_version(self):
        prod_root = scratch("am_cap")
        c = ai_core()
        c.ai.max_notes_kb = 1
        d = Desk(c, "am_cap_desk")
        m = mem_of(prod_root, "ai_trader", 1, 1)
        self.assertTrue(m.write_notes_version("2026-12-10", "- short and good\n", "", "manual", scen.at(17, 0))[0])
        mm = MemModel()
        mm.notes = "x" * 2000
        st = AiTraderStrategy(mm, "", "")
        st.set_memory(m, [], "")
        d.last("ABC", 10.00)
        st.apply(d.ctx(), plan([{"ticker": "ABC", "buy": 9.00, "shares": 10}]))
        st.on_minute(d.ctx(16, 30))
        self.assertEqual(mm.reviews, 1)
        self.assertEqual((st.memory().current_version(), st.memory().notes()), ("2026-12-10_1", "- short and good\n"))
        self.assertEqual(len(st.memory().versions()), 1)
        last = st.memory().reviews()[-1]
        self.assertEqual(last["result"], "refused")
        self.assertIn("over max_notes_kb", last["why"])
        ok, _, why = st.memory().write_notes_version("2026-12-11", "- ok\n", "{not json", "manual", scen.at(17, 0))
        self.assertFalse(ok)
        self.assertIn("not valid JSON", why)
        m2 = mem_of(prod_root, "near", 1, 1)
        self.assertTrue(m2.write_notes_version("2026-12-10", "y" * 900, "", "manual", scen.at(17, 0))[0])
        d2 = Desk(ai_core("near"), "am_cap_near")
        mm2 = MemModel()
        s2 = AiTraderStrategy(mm2, "", "")
        s2.set_memory(m2, [], "")
        d2.last("ABC", 10.00)
        s2.apply(d2.ctx(), plan([{"ticker": "ABC", "buy": 9.00, "shares": 10}]))
        s2.review(d2.ctx(16, 30))
        self.assertEqual((mm2.last_review["caps"]["notes_full"], mm2.last_review["caps"]["setups_full"]), (True, False))

    def test_rollback_saves_an_old_version_as_the_newest(self):
        m = mem_of(scratch("am_rollback"), "ai_trader")
        m.write_notes_version("2026-12-10", "v1\n", '{"a": 1}', "review", scen.at(16, 30))
        m.write_notes_version("2026-12-11", "osa_prod\n", "", "review", scen.at(16, 30))
        ok, vid, _ = m.write_notes_version("2026-12-11", "v3\n", "[1, 2]", "review", scen.at(16, 40))
        self.assertEqual(vid, "2026-12-11_2")
        self.assertIsInstance(m.setups(), list)
        self.assertEqual(m.rollback("2026-12-10_1", scen.at(18, 0)), (True, ""))
        v = m.versions()
        self.assertEqual(len(v), 4)
        self.assertEqual((v[-1].id, v[-1].source, v[-1].note), ("2026-12-11_3", "rollback", "rollback of 2026-12-10_1"))
        self.assertEqual((m.current_version(), m.notes(), m.setups()), ("2026-12-11_3", "v1\n", {"a": 1}))
        ok, why = m.rollback("2026-01-01_1", scen.at(18, 0))
        self.assertFalse(ok)
        self.assertIn("no version", why)

    def test_isolated_unless_shared(self):
        prod_root = scratch("am_iso")
        mem_of(prod_root, "core_a").write_notes_version("2026-12-10", "A's own lesson\n", "", "review", scen.at(16, 30))
        d = Desk(ai_core("core_b"), "am_iso_desk")
        pb = MemModel()
        b = AiTraderStrategy(pb, "", "")
        b.set_memory(mem_of(prod_root, "core_b"), [], "")
        c = b.context(d.ctx())
        self.assertEqual(c["memory"]["notes"], "")
        self.assertNotIn("shared_memory", c)
        self.assertNotIn("A's own lesson", dumps(c))
        self.assertEqual(pb.read_paths, [prod_root + "/cores/core_b/memory"])
        ps = MemModel()
        bs = AiTraderStrategy(ps, "", "")
        bs.set_memory(mem_of(prod_root, "core_b"), [mem_of(prod_root, "core_a", ro=True)], "")
        cs = bs.context(d.ctx())
        self.assertEqual((cs["shared_memory"][0]["core"], cs["shared_memory"][0]["notes"]), ("core_a", "A's own lesson\n"))
        self.assertEqual(cs["shared_memory"][0]["recent_trades"], [])
        self.assertEqual(ps.read_paths, [prod_root + "/cores/core_b/memory", prod_root + "/cores/core_a/memory"])
        ro = mem_of(prod_root, "core_a", ro=True)
        self.assertFalse(ro.write_notes_version("2026-12-11", "B writes into A\n", "", "review", scen.at(16, 30))[0])
        self.assertEqual(ro.notes(), "A's own lesson\n")
        self.assertIsNone(load_core_config({"name": "core_b", "model": "ai_trader",
                                            "ai": {"memory_share_from": ["core_b"]}})[0])
        self.assertIsNone(load_core_config({"name": "core_b", "model": "ai_trader", "ai": {"review_at": "15:00"}})[0])
        cfg, _ = load_core_config({"name": "core_b", "model": "ai_trader",
                                   "ai": {"memory_share_from": ["core_a"], "review_at": "16:45"}})
        self.assertEqual(cfg.ai.memory_share_from, ["core_a"])

    def test_review_runs_every_trading_day_with_the_days_decisions(self):
        prod_root = scratch("am_every")
        d = Desk(ai_core(), "am_every_desk")
        mm = MemModel()
        st = AiTraderStrategy(mm, "", "")
        st.set_memory(mem_of(prod_root, "ai_trader"), [], "")
        st.apply(d.ctx(), {"schema": "trade_plan/2"})   # malformed: rejected
        o = OrderIntent(symbol="GATE", side=Side.Buy, type=OrderType.Limit, limit=px(5.00), qty=0,
                        purpose=Purpose.Entry)
        self.assertFalse(d.session.submit(o, scen.at(10, 5)).ok)
        st.on_minute(d.ctx(16, 30))
        self.assertEqual(mm.reviews, 1)
        today = mm.last_review["today"]
        self.assertEqual((today["decisions_total"], today["decisions"][0]["result"]), (1, "rejected"))
        self.assertEqual(today["decision_counts"]["rejected"], 1)
        self.assertEqual((today["refused_total"], today["refused_entries"][0]["symbol"]), (1, "GATE"))
        self.assertEqual(mm.last_review["results"]["entries_proposed_today"], 0)
        self.assertEqual(st.memory().reviews()[-1]["result"], "saved")

    def test_review_cost_counts_against_the_cap(self):
        prod_root = scratch("am_cost")
        c = ai_core()
        c.ai.every_min_ext = 1
        c.ai.max_cost_usd_per_day = 2.0
        d = Desk(c, "am_cost_desk")
        mm = MemModel()
        mm.cost, mm.review_cost = 0.5, 1.75
        st = AiTraderStrategy(mm, "", "")
        st.set_memory(mem_of(prod_root, "ai_trader"), [], "")
        d.last("ABC", 10.00)
        st.apply(d.ctx(), plan([{"ticker": "ABC", "buy": 9.00, "shares": 10}]))
        st.on_minute(d.ctx(16, 29))
        self.assertEqual(mm.calls, 1)
        st.on_minute(d.ctx(16, 30))
        self.assertEqual((mm.reviews, st.cost_today()), (1, 2.25))
        for m in range(31, 40):
            st.on_minute(d.ctx(16, m))
        self.assertEqual(mm.calls, 1)
        c2 = ai_core()
        c2.ai.max_cost_usd_per_day = 0.4
        d2 = Desk(c2, "am_cost2_desk")
        p2 = MemModel()
        p2.cost = 0.5
        s2 = AiTraderStrategy(p2, "", "")
        s2.set_memory(mem_of(scratch("am_cost2"), "ai_trader"), [], "")
        s2.on_minute(d2.ctx(16, 29))
        s2.on_minute(d2.ctx(16, 30))
        self.assertEqual(p2.reviews, 0)
        self.assertEqual(s2.memory().reviews()[-1]["why"], "max_cost_usd_per_day reached")


K = "ai_trader"


def at(y, mo, d, h, mi):
    return cal.parse_time("%04d-%02d-%02dT%02d:%02d:00" % (y, mo, d, h, mi))


def trade(core_name, sym, closed_min, pnl, setup):
    return TradeRecord(core=core_name, model="ai_trader", day="2026-12-14", symbol=sym, setup=setup,
                       entry_bucket="am", price_band="2_5", entered=at(2026, 12, 14, 10, 0),
                       closed=at(2026, 12, 14, 10, closed_min), hold_min=closed_min, pnl=pnl, r_mult=pnl / 50.0)


def caps_kb(n=2, s=1):
    return MemoryCaps(n * 1024, s * 1024)


def store_json(prod_root, text):
    atomic_write(ai_memory_store_json(prod_root, K), text)


def okw(r):
    ok, why = r[0], r[-1]
    return "ok []" if ok else "refused [%s]" % why


def script(prod_root):
    """Every call and what it gave, one line each (both runs use the same data root)."""
    log = []
    L = lambda what, s: log.append(what + ": " + s)   # noqa: E731
    ctx = lambda m, n: dump1(m.read_context(n))      # noqa: E731
    m = open_ai_memory(prod_root, K, caps_kb())
    L("empty context", ctx(m, 10))
    L("empty current", m.current_version())
    L("empty setups", dumps(m.setups()))
    L("trade 1", okw(m.add_trade(trade(K, "ABC", 5, 100, "vwap reclaim"))))
    L("trade 2", okw(m.add_trade(trade(K, "DEF", 9, -40.5, "gap and go"))))
    L("trade 1 again", okw(m.add_trade(trade(K, "ABC", 5, 100, "vwap reclaim"))))
    L("trade other core", okw(m.add_trade(trade("someone_else", "XYZ", 7, 10, ""))))
    L("trade 3", okw(m.add_trade(trade(K, "GHI", 20, 12.25, ""))))
    t1 = at(2026, 12, 14, 17, 0)

    def ver(what, *a):
        r = m.write_notes_version(*a)
        L(what, okw(r) + ((" " + r[1]) if r[0] else ""))
    ver("v1", "2026-12-14", "# lessons\n- one\n", '{"use": ["vwap reclaim"]}', "review", t1)
    ver("osa", "2026-12-14", "# lessons\n- one\n- two\n", "", "manual", t1 + 60)
    ver("over cap", "2026-12-14", "x" * 3000, "", "review", t1)
    ver("empty", "2026-12-14", " \n", "", "review", t1)
    ver("bad json", "2026-12-14", "n\n", "{nope", "review", t1)
    ver("not a list", "2026-12-14", "n\n", "42", "review", t1)
    ver("setups over cap", "2026-12-14", "n\n", '["' + "y" * 1100 + '"]', "review", t1)
    ver("bad day", "2026-13-40", "n\n", "", "review", t1)
    ver("not utf8", "2026-12-14", "bad \udcff\udcfe bytes\n", "", "review", t1)
    ver("v3 null setups", "2026-12-15", "# day two\n", "null", "review", at(2026, 12, 15, 17, 0))
    ver("v4 list", "2026-12-15", "# day two b\n", "[1, 2]", "review", at(2026, 12, 15, 17, 5))
    L("current", m.current_version())
    L("notes", m.notes())
    L("setups", dumps(m.setups()))
    L("rollback v1", okw(m.rollback("2026-12-14_1", at(2026, 12, 15, 18, 0))))
    L("rollback unknown", okw(m.rollback("2026-01-01_9", at(2026, 12, 15, 18, 0))))
    L("current after rollback", m.current_version())
    L("setups after rollback", dumps(m.setups()))
    for v in m.versions():
        ok, n, s = m.read_version(v.id)
        L("version " + v.id, "%s %s %s %s" % (dumps(v.to_json()), "read" if ok else "missing", dumps(n), dumps(s)))
    L("read unknown version", "read" if m.read_version("2020-01-01_1")[0] else "missing")
    L("review 1", "ok" if m.log_review({"day": "2026-12-14", "result": "saved", "cost_usd": 0.25,
                                        "through": 1765000000}) else "no")
    L("review 2", "ok" if m.log_review({"day": "2026-12-15", "result": "unchanged", "cost_usd": 0.0}) else "no")
    L("reviews", dumps(m.reviews()))
    st, why = m.stage()
    with open(st + "/notes.md") as f:
        n = f.read()
    with open(st + "/setups.json") as f:
        s = f.read()
    L("stage", st + " " + n + "|" + s)
    with open(st + "/notes.md", "w") as f:
        f.write("# edited by the review\n")
    with open(st + "/setups.json", "w") as f:
        f.write('{"avoid": ["sub 2 dollar"]}\n')
    ok, sn, ss, why = m.read_stage()
    L("read_stage", ("ok []" if ok else "refused [%s]" % why) + " " + sn + "|" + ss)
    ver("v5 from stage", "2026-12-15", sn, ss, "review", at(2026, 12, 15, 18, 30))
    L("caps", "%d %d" % (m.caps().max_notes_bytes, m.caps().max_setups_bytes))
    L("folder", m.folder())
    L("trades", str(len(m.trades())))
    L("context 1", ctx(m, 1))
    L("context 10", ctx(m, 10))
    ro = open_ai_memory(prod_root, K, caps_kb(), True)
    L("ro context", ctx(ro, 0))
    L("ro trade", okw(ro.add_trade(trade(K, "JKL", 30, 1, ""))))
    L("ro version", okw(ro.write_notes_version("2026-12-16", "x\n", "", "review", at(2026, 12, 16, 17, 0))))
    L("ro rollback", okw(ro.rollback("2026-12-14_1", at(2026, 12, 16, 17, 0))))
    L("ro review", "ok" if ro.log_review({"day": "x"}) else "no")
    st, why = ro.stage()
    L("ro stage", st + " [" + why + "]")
    L("final context", ctx(m, 10))
    return log


class Backends(unittest.TestCase):
    def test_every_call_is_the_same_on_files_and_the_record_store(self):
        prod_root = scratch("aio_same")
        files = script(prod_root)
        self.assertIsInstance(open_ai_memory(prod_root, K, caps_kb(), True), FilesAiMemory)
        shutil.rmtree(prod_root)
        store_json(prod_root, '{"backend": "oodb", "description": "test"}')
        oodb = script(prod_root)
        m = open_ai_memory(prod_root, K, caps_kb(), True)
        self.assertIsInstance(m, OodbAiMemory)
        self.assertTrue(os.path.exists(ai_memory_db_path(prod_root, K) + "/records.jsonl"))
        self.assertEqual(len(files), len(oodb))
        for a, b in zip(files, oodb):
            self.assertEqual(a, b)
        c = m.read_context(10)
        for k in ("notes", "setups", "trades", "versions"):
            self.assertTrue(os.path.exists(c["files"][k]))
        with open(c["files"]["notes"]) as f:
            self.assertEqual(f.read(), m.notes())
        self.assertFalse(os.path.exists(ai_memory_folder(prod_root, K) + "/notes"))
        self.assertFalse(os.path.exists(ai_memory_folder(prod_root, K) + "/reviews.jsonl"))
        self.assertTrue(any(x.startswith("over cap: refused [notes are 3000 bytes") for x in oodb))
        self.assertTrue(any(x.startswith("not utf8: refused [notes are not UTF-8 text") for x in oodb))

    def test_store_json_chooses_the_backend_strictly(self):
        prod_root = scratch("aio_store")
        self.assertEqual(load_ai_memory_backend(prod_root, K), ("files", ""))
        store_json(prod_root, '{"backend": "oodb"}')
        self.assertEqual(load_ai_memory_backend(prod_root, K), ("oodb", ""))
        for text, part in (('{"backend": "sqlite"}', '"backend" must be'),
                           ('{"backend": "oodb", "extra": 1}', 'unknown key "extra"'), ("not json", "valid JSON")):
            store_json(prod_root, text)
            b, why = load_ai_memory_backend(prod_root, K)
            self.assertEqual(b, "files")
            self.assertIn(part, why)
        notes = []
        m = open_ai_memory(prod_root, K, caps_kb(), False, notes)
        self.assertIsInstance(m, FilesAiMemory)
        self.assertIn("stays on files", notes[0])
        self.assertTrue(m.write_notes_version("2026-12-14", "kept\n", "", "manual", at(2026, 12, 14, 17, 0))[0])
        store_json(prod_root, '{"backend": "oodb"}')
        notes = []
        m2 = open_ai_memory(prod_root, K, caps_kb(), False, notes)
        self.assertIsInstance(m2, FilesAiMemory)
        self.assertEqual(m2.notes(), "kept\n")
        self.assertIn("files data not in the database", notes[0])
        self.assertFalse(os.path.exists(ai_memory_db_path(prod_root, K)))

    def test_the_reader_stops_at_damage_and_says_so(self):
        prod_root = scratch("aio_damage")
        store_json(prod_root, '{"backend": "oodb"}')
        m = open_ai_memory(prod_root, K, caps_kb())
        self.assertTrue(m.add_trade(trade(K, "ABC", 5, 100, "vwap reclaim"))[0])
        self.assertTrue(m.write_notes_version("2026-12-14", "# version one\n", "", "review", at(2026, 12, 14, 17, 0))[0])
        self.assertTrue(m.write_notes_version("2026-12-14", "# two\n", "", "review", at(2026, 12, 14, 17, 5))[0])
        path = ai_memory_db_path(prod_root, K) + "/records.jsonl"
        with open(path, "rb") as f:
            lines = f.read().split(b"\n")
        lines[1] = lines[1].replace(b'"body":"', b'"body":"X', 1)   # the version body is no JSON object now
        with open(path, "wb") as f:
            f.write(b"\n".join(lines))
        notes = []
        m = open_ai_memory(prod_root, K, caps_kb(), False, notes)
        self.assertIsInstance(m, OodbAiMemory)
        self.assertIn("damage", m.error())
        self.assertTrue(any("damage" in n for n in notes))
        self.assertEqual((m.trades(), m.notes(), m.current_version(), m.versions()), ([], "", "", []))
        ok, _, why = m.write_notes_version("2026-12-15", "x\n", "", "review", at(2026, 12, 15, 17, 0))
        self.assertFalse(ok)
        self.assertIn("damaged", why)
        self.assertFalse(m.log_review({"day": "2026-12-15"}))
        self.assertFalse(m.add_trade(trade(K, "NEW", 40, 1, ""))[0])
        prod_root_b = scratch("aio_damage_key")
        store_json(prod_root_b, '{"backend": "oodb"}')
        self.assertEqual(JsonlRecordStore(ai_memory_db_path(prod_root_b, K)).put("something|1", "{}")[0], "added")
        self.assertIn("a key this store does not write", open_ai_memory(prod_root_b, K, caps_kb(), True).error())

    def test_one_writer_per_database(self):
        prod_root = scratch("aio_writer")
        store_json(prod_root, '{"backend": "oodb"}')
        db = ai_memory_db_path(prod_root, K)
        other = WriterClaim()   # another process holding writer.lock
        self.assertTrue(other.claim(db)[0])
        m = open_ai_memory(prod_root, K, caps_kb())
        self.assertFalse(m.writer())
        self.assertTrue(m.error().startswith("read-only: another process is the writer"))
        ok, _, why = m.write_notes_version("2026-12-14", "x\n", "", "review", at(2026, 12, 14, 17, 0))
        self.assertFalse(ok)
        self.assertIn("read-only here", why)
        self.assertFalse(m.add_trade(trade(K, "ABC", 5, 1, ""))[0])
        self.assertFalse(m.log_review({"day": "2026-12-14"}))
        other.release()
        a = open_ai_memory(prod_root, K, caps_kb())
        b = open_ai_memory(prod_root, K, caps_kb())
        self.assertTrue(a.writer() and b.writer())   # every open in one process shares the claim
        ok, vid, _ = a.write_notes_version("2026-12-14", "from a\n", "", "review", at(2026, 12, 14, 17, 0))
        self.assertEqual((b.current_version(), b.notes()), (vid, "from a\n"))
        ok, vid, _ = b.write_notes_version("2026-12-14", "from b\n", "", "review", at(2026, 12, 14, 17, 5))
        self.assertEqual((vid, a.notes()), ("2026-12-14_2", "from b\n"))
        self.assertFalse(WriterClaim().claim(db)[0])


if __name__ == "__main__":
    unittest.main()
