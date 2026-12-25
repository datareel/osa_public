# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The day rules cores' switches ported after c580ac3 (the engine's test_switches): A188 ATR_Pct as a fraction, the
20-day dollar volume floor and where adv20 comes from, the order size limit (max_order_pct_adv), the direction rule (A285), A489 entry filters, A493 halts,
rules outside regular hours, themes, a weak market and the short trap, the technical checks in a day, A131 feed
fallback. Days run on the public core with invented tickers."""
import json
import math
import os
import unittest

from osa.calendar import market as cal
from osa.core.json_io import atomic_write, read_jsonl
from osa.core.types import Bar, Dir, px
from osa.cores import regime as RG
from osa.cores import tech_checks as T
from osa.cores.runner import DayRunner, run_day
from osa.cores.sip_rules import SipRulesStrategy
from osa.cores.switches import (Halt, apply_extended_rules, apply_short_trap, apply_stop_tier, entry_filter_reason,
                                halt_reason, min_adv20_reason, regime_positions)
from osa.settings.settings import TradeSettings, load_core_config
from osa.store.market_source import PlanRow
from osa.trading.executor import EntryPlan

from . import scen


def long_row(s, buy, stop, t1, t2):
    return PlanRow(time=scen.at(9, 31), symbol=s, buy=px(buy), stop=px(stop), t1=px(t1), t2=px(t2),
                   direction="Bullish")


def plan_of(r):
    return EntryPlan(symbol=r.symbol, buy=r.buy, stop=r.stop, t1=r.t1, t2=r.t2)


def bar(hh, mm, o, h, l, c, v=1000):
    return Bar(scen.at(hh, mm), px(o), px(h), px(l), px(c), v)


def flat_at(m, p):
    return Bar(cal.from_et(scen.day(), m), px(p), px(p), px(p), px(p), 1000)


def buys(folder):
    return [f for f in scen.fills(folder) if f.startswith("BUY")]


class FixedHalts:
    """items: symbol -> [(known from, Halt)] in order."""

    def __init__(self):
        self.items = {}

    def get(self, symbol, now):
        h = Halt()
        for t, x in self.items.get(symbol, []):
            if t <= now:
                h = x
        return h


class Row:
    """A plan row with the fields the store's PlanRow may not carry yet (toxicity, fund)."""

    def __init__(self, symbol, **kw):
        self.symbol = symbol
        self.side = Dir.Long
        self.__dict__.update(kw)


class PureSwitches(unittest.TestCase):
    def test_a188_atr_pct_as_a_fraction(self):
        s = TradeSettings(stop_tiers=[3, 7, 10])
        r = long_row("QZT", 10.00, 9.50, 11.00, 12.00)
        for a, stop in ((0.04, 9.70), (0.0599, 9.70), (0.06, 9.30), (0.149, 9.30), (0.15, 9.00), (0.1684, 9.00),
                        (1.0, 9.00), (4, 9.70), (6, 9.30), (15, 9.00)):
            r.atr_pct = a
            p = plan_of(r)
            self.assertTrue(apply_stop_tier(s, r, p))
            self.assertEqual(p.stop, px(stop), a)
        r.atr_pct = 0.1684
        self.assertIn("ATR 16.8%", apply_stop_tier(s, r, plan_of(r)))

    def test_min_avg_dollar_volume_20d_reason(self):
        s = TradeSettings()
        r = long_row("QZTH", 5.00, 4.50, 6.00, 7.00)
        self.assertEqual(min_adv20_reason(s, r, 100000), "")
        s.min_avg_dollar_volume_20d = 1000000
        self.assertEqual(min_adv20_reason(s, r, 100000),
                         "20-day average $ volume 100000 under min_avg_dollar_volume_20d 1000000")
        self.assertEqual(min_adv20_reason(s, r, 2000000), "")
        self.assertEqual(min_adv20_reason(s, r, 0), "")
        r.side = Dir.Short
        self.assertEqual(min_adv20_reason(s, r, 100000), "")

    def test_a489_the_trend_filter(self):
        s = TradeSettings()
        r = long_row("QZT", 10, 9.5, 11, 12)
        down = [bar(8 + m // 60, m % 60, 10 - m * 0.01, 10 - m * 0.01, 10 - m * 0.01, 10 - m * 0.01) for m in range(240)]
        up = [bar(8 + m // 60, m % 60, 10 + m * 0.01, 10 + m * 0.01, 10 + m * 0.01, 10 + m * 0.01) for m in range(240)]
        now = scen.at(12, 0)
        self.assertEqual(entry_filter_reason(s, r, down, 0, now), "")
        s.trend_bear_frames = 4
        self.assertEqual(entry_filter_reason(s, r, down, 0, now),
                         "trend_bear_frames: the 5, 15, 30, 60 minute charts point down")
        self.assertEqual(entry_filter_reason(s, r, up, 0, now), "")
        self.assertEqual(entry_filter_reason(s, r, [], 0, now), "")
        early = down[:60]
        self.assertEqual(entry_filter_reason(s, r, early, 0, scen.at(9, 0)), "")
        s.trend_bear_frames = 2
        self.assertEqual(entry_filter_reason(s, r, early, 0, scen.at(9, 0)),
                         "trend_bear_frames: the 5, 15 minute charts point down")

    def test_a489_the_vwap_filter(self):
        s = TradeSettings()
        r = long_row("QZV", 10, 9.5, 11, 12)
        b = [bar(9, 0, 5, 5, 5, 5, 1000000), bar(9, 30, 10, 10, 10, 10), bar(9, 31, 10, 10, 10, 10)]
        now = scen.at(9, 32)
        self.assertEqual(entry_filter_reason(s, r, b, px(12), now), "")
        s.vwap_max_over_pct = 5
        self.assertEqual(entry_filter_reason(s, r, b, px(12), now),
                         "vwap_max_over_pct: 12 is 20.0% over the VWAP 10 (at most 5%)")
        self.assertEqual(entry_filter_reason(s, r, b, px(10.4), now), "")
        self.assertEqual(entry_filter_reason(s, r, [], px(12), now), "")

    def test_a489_toxicity_and_fund_lists(self):
        rows = [Row("QZBD", fund=False, toxicity=65.0, toxicity_why="price under $1"),
                Row("QZFN", fund=True, toxicity=float("nan"), toxicity_why=""),
                Row("QZOK", fund=False, toxicity=5.0, toxicity_why="")]
        s = TradeSettings()

        def why(i):
            return entry_filter_reason(s, rows[i], [], 0, scen.at(10, 0))
        self.assertEqual([why(i) for i in range(3)], ["", "", ""])
        s.toxicity_limit = 65
        self.assertEqual(why(0), "toxicity_limit: 65 of 65 (price under $1)")
        self.assertEqual((why(1), why(2)), ("", ""))
        s = TradeSettings(etf_allow=["QZSP"])
        self.assertTrue(why(0) == "" and why(1) != "" and why(2) == "")
        s.etf_allow = ["QZSP", "QZFN"]
        self.assertEqual(why(1), "")
        s.etf_deny = ["QZFN"]
        self.assertNotEqual(why(1), "")

    def test_a493_every_new_rule_is_off_but_the_halt_cancel(self):
        for t in [TradeSettings()] + [scen.core(c).trade for c in ("public", "open_momentum", "short_bias")]:
            self.assertTrue(t.halt_cancel)
            self.assertEqual((t.halt_wait_min, t.max_positions_per_theme, t.dynamic_positions, t.short_trap),
                             (0, 0, False, False))
            self.assertEqual((t.ext_min_stop_pct, t.ext_stop_atr_mult, t.ext_min_reward_risk, t.ext_gap_risk_pct),
                             (0, 0, 0, 0))

    def test_a493_halted_until_it_trades_again(self):
        s = TradeSettings()
        h = Halt()
        b = [bar(10, 0, 5, 5, 5, 5, 100)]
        self.assertEqual(halt_reason(s, h, b, scen.at(10, 5)), "")
        h.halted = scen.at(10, 1) + 30
        self.assertEqual(halt_reason(s, h, b, scen.at(10, 1)), "")
        self.assertEqual(halt_reason(s, h, b, scen.at(10, 3)), "halted since 10:01:30")
        b.append(bar(10, 1, 5, 5, 5, 5, 100))
        self.assertNotEqual(halt_reason(s, h, b, scen.at(10, 3)), "")
        h.resumed = scen.at(10, 6) + 30
        self.assertNotEqual(halt_reason(s, h, b, scen.at(10, 6)), "")
        self.assertEqual(halt_reason(s, h, b, scen.at(10, 7)), "")
        h.resumed = 0
        b.append(bar(10, 7, 5, 5, 5, 5, 100))
        self.assertEqual(halt_reason(s, h, b, scen.at(10, 8)), "")
        s.halt_wait_min = 5
        self.assertEqual(halt_reason(s, h, b, scen.at(10, 8)), "halt_wait_min: trading again since 10:07:00")
        self.assertEqual(halt_reason(s, h, b, scen.at(10, 12)), "")
        s.halt_wait_min = 0
        s.halt_cancel = False
        self.assertEqual(halt_reason(s, h, [], scen.at(10, 3)), "")
        self.assertEqual(halt_reason(TradeSettings(), None, [], scen.at(10, 3)), "")

    def test_a493_rules_outside_regular_hours(self):
        s = TradeSettings()
        r = long_row("QZX", 10, 9.9, 10.5, 11)
        r.atr14 = 1.0
        r.reference_price = 10
        p = plan_of(r)
        self.assertEqual(apply_extended_rules(s, r, scen.at(8, 0), p), ("", ""))
        self.assertTrue(p.stop == px(9.9) and p.gap_risk == 0)
        s.ext_min_stop_pct = 3
        p = plan_of(r)
        self.assertEqual(apply_extended_rules(s, r, scen.at(8, 0), p)[0], "")
        self.assertEqual(p.stop, px(9.7))
        p = plan_of(r)
        apply_extended_rules(s, r, scen.at(10, 0), p)
        self.assertEqual(p.stop, px(9.9))
        s.ext_stop_atr_mult = 0.5
        p = plan_of(r)
        apply_extended_rules(s, r, scen.at(17, 0), p)
        self.assertEqual(p.stop, px(9.5))
        s.ext_min_reward_risk = 1.5
        self.assertEqual(apply_extended_rules(s, r, scen.at(17, 0), plan_of(r))[0],
                         "ext_min_reward_risk: 1.00 under 1.5 outside regular hours")
        s = TradeSettings(ext_gap_risk_pct=3)
        p = plan_of(r)
        apply_extended_rules(s, r, scen.at(17, 0), p)
        self.assertEqual((p.gap_risk, p.stop), (px(0.3), px(9.9)))

    def test_a493_positions_in_a_weak_market(self):
        s = TradeSettings(max_open_positions=5)
        self.assertEqual(regime_positions(s, "bear"), 5)
        s.dynamic_positions = True
        self.assertEqual([regime_positions(s, x) for x in ("bull", "neutral", "bear", "unknown")], [5, 3, 2, 5])

    def test_a493_the_short_trap(self):
        s = TradeSettings()
        b = [bar(9, 30, 10, 10.2, 9.9, 10.1, 100), bar(9, 35, 10.1, 10.3, 10, 10.2, 100),
             bar(9, 40, 10.2, 10.6, 10.2, 10.5, 100), bar(9, 45, 10.5, 10.5, 10, 10.1, 100)]
        p = EntryPlan(side=Dir.Short, buy=px(9), stop=px(9.5), t1=px(8))
        self.assertEqual(apply_short_trap(s, b, scen.at(9, 50), p), "")
        s.short_trap = True
        s.confirm_buy_pad_pct = 0
        s.confirm_stop_buffer_pct = 0
        self.assertEqual(apply_short_trap(s, b, scen.at(9, 50), p), "short_trap: the break of 10.3 failed")
        self.assertEqual((p.buy, p.stop, p.t1, p.source), (px(10.1), px(10.6), px(9.1), "short_trap"))
        b[3] = bar(9, 45, 10.5, 10.6, 10.35, 10.4, 100)
        self.assertEqual(apply_short_trap(s, b, scen.at(9, 50), EntryPlan()), "")
        self.assertEqual(apply_short_trap(s, b, scen.at(8, 50), EntryPlan()), "")


def rule_day(c, rows, halts, name, price, regime="bull", theme=None):
    out = scen.scratch(name)
    st = SipRulesStrategy()
    if theme is not None:
        st.set_themes(theme)
    st.set_day_regime(regime)
    r = DayRunner(c, scen.day(), out, st)
    r.session().set_halts(halts)
    for m in range(570, 631):
        bars = []
        for row in rows:
            b = price(m, row.symbol)
            if b.c > 0:
                bars.append((row.symbol, b))
        r.minute(m, bars, [], rows if m == 575 else None)
    got = {"buys": [], "sells": [], "cancels": []}
    for x in scen.records(out):
        if x.get("type") == "fill":
            got["buys" if x.get("side") == "BUY" else "sells"].append(x["time"][11:16] + " " + x["symbol"])
    got["cancels"] = [x["symbol"] for x in scen.records(out, "decisions.jsonl") if x.get("action") == "entry_halted"]
    return got


class Days(unittest.TestCase):
    def test_a466_a_bearish_row_is_not_bought(self):
        def run(direction, name):
            src = scen.Source()
            src.row(9, 36, 0, "QZDR", 10.00, 9.00, 11.00, 11.00)
            src._rows[-1].direction = direction
            src.flat("QZDR", 9 * 60 + 35, 15 * 60 + 59, 9.60)
            out = scen.scratch(name)
            run_day(scen.core("public"), src, scen.day(), out)
            return len(buys(out))
        self.assertEqual(run("Bullish", "trade_sw_dir_bull"), 1)
        self.assertEqual(run("", "trade_sw_dir_none"), 1)
        self.assertEqual(run("Bearish", "trade_sw_dir_bear"), 0)
        self.assertEqual(run("Mixed", "trade_sw_dir_mixed"), 1)   # A285: refused only with refuse_mixed_direction

    def test_min_avg_dollar_volume_20d_in_a_day(self):
        def run(floor, name):
            src = scen.Source()
            for s in ("QZLQ", "QZTH", "QZNW"):
                src.row(9, 36, 0, s, 10.00, 9.00, 11.00, 11.00)
                src.flat(s, 9 * 60 + 35, 15 * 60 + 59, 10.00)
            base = {"atr": 0.5, "prior_high": 10.2, "prior_low": 9.8, "prior_close": 10.0, "asof": "2026-12-10"}
            src.daily = {"schema": "daily_stats/1",
                         "symbols": {"QZLQ": dict(base, adv20=5000000.0), "QZTH": dict(base, adv20=200000.0)}}
            c = scen.core("public")
            c.trade.min_avg_dollar_volume_20d = floor
            out = scen.scratch(name)
            run_day(c, src, scen.day(), out)
            return {f["symbol"] for f in scen.records(out) if f.get("type") == "fill" and f.get("side") == "BUY"}
        self.assertEqual(run(0, "trade_sw_adv20_off"), {"QZLQ", "QZNW", "QZTH"})
        self.assertEqual(run(1000000, "trade_sw_adv20_on"), {"QZLQ", "QZNW"})

    def test_a489_the_filters_in_a_day(self):
        def run(over, name):
            src = scen.Source()
            src.row(9, 45, 0, "QZEX", 12.00, 11.00, 14.00, 15.00)
            src.flat("QZEX", 9 * 60 + 30, 9 * 60 + 44, 10.00)
            src.flat("QZEX", 9 * 60 + 45, 9 * 60 + 50, 11.90)
            src.flat("QZEX", 9 * 60 + 51, 15 * 60 + 59, 11.20)
            c = scen.core("open_momentum")
            c.trade.vwap_max_over_pct = over
            out = scen.scratch(name)
            run_day(c, src, scen.day(), out)
            return buys(out)
        off, on = run(0, "trade_sw_vwap_off"), run(5, "trade_sw_vwap_on")
        self.assertTrue(len(off) == 1 and "@11.9 " in off[0], off)
        self.assertTrue(len(on) == 1 and "@11.2 " in on[0], on)

    def test_a493_a_halt_takes_a_working_buy_back(self):
        rows = [long_row("QZHL", 10, 9.5, 11, 12)]

        def price(m, _):
            return flat_at(m, 0 if 590 < m < 596 else (10.10 if m < 600 else 9.95))

        def run(cancel, wait, name):
            h = FixedHalts()
            h.items["QZHL"] = [(scen.at(9, 52), Halt(scen.at(9, 50) + 30, 0, "QZHL trading halted (LUDP)"))]
            c = scen.core("public")
            c.trade.halt_cancel = cancel
            c.trade.halt_wait_min = wait
            return rule_day(c, rows, h, name, price)
        on, off, wait = run(True, 0, "trade_sw_halt_on"), run(False, 0, "trade_sw_halt_off"), run(True, 10, "trade_sw_halt_wait")
        self.assertEqual(len(on["cancels"]), 1)
        self.assertIn(on["buys"], (["10:00 QZHL"], ["10:01 QZHL"]))
        self.assertTrue(not off["cancels"] and len(off["buys"]) == 1)
        self.assertEqual(len(wait["cancels"]), 1)
        self.assertTrue(len(wait["buys"]) == 1 and wait["buys"][0] >= "10:06", wait)

    def test_a493_a_halt_of_another_time_changes_nothing(self):
        rows = [long_row("QZHL", 10, 9.5, 11, 12)]
        h = FixedHalts()
        h.items["QZHL"] = [(scen.at(9, 40), Halt(scen.at(9, 31), scen.at(9, 36), ""))]
        d = rule_day(scen.core("public"), rows, h, "trade_sw_halt_old",
                     lambda m, _: flat_at(m, 10.10 if m < 600 else 9.95))
        self.assertEqual((d["cancels"], len(d["buys"])), ([], 1))

    def test_a493_themes_and_a_weak_market_hold_entries_back(self):
        rows = [long_row(s, 10, 9.5, 11, 12) for s in ("QZAA", "QZBB", "QZCC", "QZNN")]

        def price(m, _):
            return flat_at(m, 10)

        def theme(s):
            return "" if s == "QZNN" else ("energy" if s == "QZCC" else "fund")
        h = FixedHalts()
        c = scen.core("public")
        c.trade.max_open_positions = 4
        self.assertEqual(len(rule_day(c, rows, h, "trade_sw_room_off", price, "bear", theme)["buys"]), 4)
        c.trade.max_positions_per_theme = 1
        d = rule_day(c, rows, h, "trade_sw_theme", price, "bear", theme)
        self.assertEqual(len(d["buys"]), 3)
        self.assertFalse(any("QZBB" in x for x in d["buys"]))
        c.trade.max_positions_per_theme = 0
        c.trade.dynamic_positions = True
        self.assertEqual(len(rule_day(c, rows, h, "trade_sw_bear", price, "bear", theme)["buys"]), 1)
        self.assertEqual(len(rule_day(c, rows, h, "trade_sw_neutral", price, "neutral", theme)["buys"]), 2)
        self.assertEqual(len(rule_day(c, rows, h, "trade_sw_bull", price, "bull", theme)["buys"]), 4)

    def test_adv20_source_feed_then_store(self):
        def run(name, feed, store, source):
            src = scen.Source()
            src.row(9, 36, 0, "QZAA", 5.00, 4.80, 5.50, 5.80)
            src.flat("QZAA", 9 * 60 + 30, 9 * 60 + 50, 4.98)
            c = scen.core("public")
            c.trade.min_avg_dollar_volume_20d = 1000000
            c.trade.adv20_source = source
            daily = {}
            if feed > 0:
                daily["QZAA"] = RG.DailyStats(0.2, 5, 4.8, 4.9, "", feed)
            st = SipRulesStrategy(None, daily)
            self.assertEqual(st.wants_adv20("QZAA"), not (feed > 0))
            if store > 0:
                st.add_adv20("QZAA", store)
            out = scen.scratch(name)
            run_day(c, src, scen.day(), out, "", st)
            for x in scen.records(out, "decisions.jsonl"):
                if x.get("symbol") == "QZAA" and x.get("result") in ("placed", "waiting"):
                    return x["result"] + ": " + x.get("why", "")
            return ""
        w = run("trade_adv_feed_wins", 2e6, 5e5, "feed_then_store")
        self.assertTrue(w.startswith("placed") and "adv20_src feed 2000000" in w, w)
        w = run("trade_adv_store_thin", 0, 5e5, "feed_then_store")
        self.assertTrue(w.startswith("waiting") and "(adv20_src store)" in w, w)
        w = run("trade_adv_store_ok", 0, 3e6, "feed_then_store")
        self.assertTrue(w.startswith("placed") and "adv20_src store 3000000" in w, w)
        w = run("trade_adv_none", 0, 0, "feed_then_store")
        self.assertTrue(w.startswith("placed") and "adv20_src none" in w, w)
        w = run("trade_adv_feed_only", 0, 5e5, "feed_only")
        self.assertTrue(w.startswith("placed") and "adv20_src none" in w, w)
        w = run("trade_adv_feed_thin", 4e5, 3e6, "feed_then_store")
        self.assertTrue(w.startswith("waiting") and "(adv20_src feed)" in w, w)

    def test_max_order_pct_adv_refuses_an_order_over_the_volume(self):
        """max_order_pct_adv (old_osa's virtual_max_order_pct_adv, liquidity_reason): QZAA's row at 09:36, buy 5.00,
        stop 4.80. Off, it is placed for Q shares (the core's sizing). At 1%, the volume in shares is adv20 / 5.00:
        adv20 = Q x 500 gives Q x 100 shares a day, 1% = Q: Q is not over it, placed; adv20 = (Q - 1) x 500 gives a
        limit of Q - 1: refused, "liquidity: Q shares over 1% of the average daily volume (Q - 1) x 100 shares
        (adv20_src feed)"; the same from the hourly store says adv20_src store; a stock with no 20-day volume is not
        limited."""
        def run(name, pct, feed, store):
            src = scen.Source()
            src.row(9, 36, 0, "QZAA", 5.00, 4.80, 5.50, 5.80)
            src.flat("QZAA", 9 * 60 + 30, 9 * 60 + 50, 4.98)
            c = scen.core("public")
            c.trade.max_order_pct_adv = pct
            daily = {}
            if feed > 0:
                daily["QZAA"] = RG.DailyStats(0.2, 5, 4.8, 4.9, "", feed)
            st = SipRulesStrategy(None, daily)
            if store > 0:
                st.add_adv20("QZAA", store)
            out = scen.scratch(name)
            run_day(c, src, scen.day(), out, "", st)
            result, why, qty = "", "", 0
            for x in scen.records(out, "decisions.jsonl"):
                if x.get("symbol") == "QZAA" and x.get("result") in ("placed", "refused"):
                    result, why = x["result"], x.get("why", "")
                    break
            for x in scen.records(out):
                if x.get("type") == "order" and x.get("symbol") == "QZAA" and x.get("purpose") == "entry":
                    qty = x.get("qty", 0)
                    break
            return result, why, qty
        r, _, q = run("adv_cap_off", 0, 0, 0)
        self.assertEqual(r, "placed")
        self.assertGreater(q, 1)
        r, _, n = run("adv_cap_at", 1, q * 500.0, 0)   # the limit is exactly Q: not over it
        self.assertEqual((r, n), ("placed", q))
        r, why, n = run("adv_cap_over", 1, (q - 1) * 500.0, 0)
        self.assertEqual((r, n), ("refused", 0))
        # (a switch's note may follow it after "; ")
        self.assertTrue(why.startswith("liquidity: %d shares over 1%% of the average daily volume %d shares "
                                       "(adv20_src feed)" % (q, (q - 1) * 100)), why)
        r, why, _ = run("adv_cap_store", 1, 0, (q - 1) * 500.0)
        self.assertEqual(r, "refused")
        self.assertIn("(adv20_src store)", why)
        r, _, n = run("adv_cap_none", 1, 0, 0)   # no 20-day volume known: not limited
        self.assertEqual((r, n), ("placed", q))
        # the setting: 0 (off) by default, 0-100
        x, e = load_core_config({"name": "t", "model": "sip_rules", "settings": {"max_order_pct_adv": 1}})
        self.assertIsNotNone(x, e)
        self.assertEqual(x.trade.max_order_pct_adv, 1.0)
        self.assertIsNone(load_core_config({"name": "t", "model": "sip_rules",
                                            "settings": {"max_order_pct_adv": 101}})[0])
        self.assertEqual(TradeSettings().max_order_pct_adv, 0.0)

    def test_the_tech_check_holds_the_buy_until_it_passes(self):
        def run(on, name):
            src = scen.Source()
            src.row(9, 36, 0, "QZAA", 5.00, 4.80, 5.50, 5.80)
            src.flat("QZAA", 570, 579, 4.98)
            src.bar("QZAA", 9, 40, 4.98, 5.06, 4.98, 5.05)
            src.bar("QZAA", 9, 41, 5.03, 5.04, 4.99, 5.00)
            src.flat("QZAA", 582, 590, 5.01)
            c = scen.core("public")
            c.trade.tech_checks = ["ma_above:sma:1m:5"] if on else []
            st = SipRulesStrategy(None, RG.daily_stats_from_json(src.daily_info(scen.day())))
            h = T.History(d1=[T.TBar(cal.from_et(cal.Date(2026, 12, 8), 570) + 86400 * i, x, x, x, x, 1000)
                              for i, x in enumerate((4, 4.5, 5))])
            st.add_tech("QZAA", T.history_to_json(h))
            out = scen.scratch(name)
            run_day(c, src, scen.day(), out, "", st)
            waits = sum(1 for x in scen.records(out, "decisions.jsonl")
                        if x.get("why", "").startswith("tech_checks ma_above:sma:1m:5: no"))
            return len(buys(out)), waits
        self.assertEqual(run(False, "trade_tech_day_off"), (1, 0))
        n, waits = run(True, "trade_tech_day_on")
        self.assertEqual(n, 1)
        self.assertGreaterEqual(waits, 1)


class Adv20Store(unittest.TestCase):
    def test_store_read_for_the_floor_or_the_order_limit(self):
        # 3617b02: the manager reads the hourly store's adv20 for a core with either setting that uses it on (with
        # max_order_pct_adv alone, stocks the feed had no adv20 for were never limited); both off, nothing is read
        # and nothing recorded; feed_only never
        w = RG.adv20_store_wanted
        self.assertFalse(w(0, 0, "feed_then_store"))
        self.assertTrue(w(1000000, 0, "feed_then_store"))
        self.assertTrue(w(0, 1, "feed_then_store"))
        self.assertTrue(w(1000000, 1, "feed_then_store"))
        self.assertFalse(w(0, 1, "feed_only"))
        self.assertFalse(w(1000000, 0, "feed_only"))
        t = TradeSettings()   # shipped: both off
        self.assertFalse(w(t.min_avg_dollar_volume_20d, t.max_order_pct_adv, t.adv20_source))

    def test_adv20_from_the_hourly_store(self):
        d = scen.scratch("trade_adv20_store")

        def write_day(day, with_b):
            v = [0.0] * 32
            c = [None] * 32
            v[0], c[0], v[20], c[20] = 1000, 10.0, 500, 12.0
            doc = {"schema": "halfhour_bars/1", "day": cal.iso(day), "symbols": {"QZAA": v}, "closes": {"QZAA": c}}
            if with_b:
                doc["symbols"]["QZBB"] = [2000.0]
                doc["closes"]["QZBB"] = [5.0]
            atomic_write(os.path.join(d, cal.iso(day) + ".json"), json.dumps(doc))
        day = cal.Date(2026, 12, 22)
        days = []
        z = cal.days_from_civil(day) - 1
        while len(days) < 20:
            x = cal.civil_from_days(z)
            if cal.is_trading_day(x):
                days.append(x)
            z -= 1
        for i in range(19):
            write_day(days[i], i < 10)
        self.assertEqual(RG.adv20_from_hourly_store(d, day), {})
        write_day(days[19], False)
        write_day(day, True)
        a = RG.adv20_from_hourly_store(d, day)
        self.assertEqual(a, {"QZAA": 16000.0, "QZBB": 5000.0})


class FeedFallback(unittest.TestCase):
    def test_a131_daily_stats_fill_from_older_files_and_adv20(self):
        root = scen.scratch("trade_a131_feed")
        feed = os.path.join(root, "osa", "market", "feed")
        day = cal.Date(2026, 12, 11)
        dates = []
        z = cal.days_from_civil(day) - 1
        while len(dates) < 25:
            x = cal.civil_from_days(z)
            if cal.is_trading_day(x):
                dates.append(cal.iso(x))
            z -= 1
        dates.reverse()

        def line(s, d, c, v=None):
            j = {"k": "d", "s": s, "d": d, "o": c, "h": c + 1, "l": c - 1, "c": c}
            if v is not None:
                j["v"] = v
            return json.dumps(j) + "\n"
        # the newest folder holds only 2 days (the feed did not write the history); the older one the rest
        atomic_write(os.path.join(feed, "2026-12-11", "bars.jsonl"),
                     "".join(line("QZAA", d, 10.0, 1000) for d in dates[-2:]) + line("SPY", dates[-1], 600.0))
        atomic_write(os.path.join(feed, "2026-12-10", "bars.jsonl"),
                     "".join(line("QZAA", d, 9.0, 1000) for d in dates)
                     + "".join(line("SPY", d, 500.0 + i) for i, d in enumerate(dates)))
        st = RG.daily_stats(os.path.join(root, "osa"), "", day)
        self.assertIn("QZAA", st)
        self.assertEqual(st["QZAA"].prior_close, 10.0)   # the newer file's bar of a date wins
        self.assertEqual(st["QZAA"].asof, dates[-1])
        self.assertAlmostEqual(st["QZAA"].adv20, (2 * 10000 + 18 * 9000) / 20.0)
        closes = RG.load_daily_closes(os.path.join(root, "osa"), day)
        self.assertEqual(len(closes), 25)
        self.assertEqual(dict(closes)[dates[-1]], 600.0)
        j = RG.daily_stats_json(st)
        self.assertEqual(RG.daily_stats_from_json(j)["QZAA"].adv20, st["QZAA"].adv20)


class ShortList(unittest.TestCase):
    def test_a258_the_short_core_trades_the_list_in_effect(self):
        from osa.cores.short_rules import ShortRulesStrategy
        from osa.trading.session import Session
        from osa.trading.strategy import MarketBook, StrategyContext
        out = scen.scratch("sw_short_list")
        cfg = scen.core("short_bias")
        s = Session(cfg, out, scen.day())
        book = MarketBook()
        for sym in ("QZAA", "QZBB"):
            book.add(sym, Bar(scen.at(10, 0) - 60, px(10), px(10), px(10), px(10), 1000))
        st = ShortRulesStrategy()
        ctx = StrategyContext(s, book, scen.at(10, 0))

        def row(sym):
            return PlanRow(symbol=sym, side=Dir.Short, buy=px(10.00), add=px(10.00), stop=px(10.50), t1=px(9.00),
                           t2=px(8.50))
        st.on_list(ctx, [row("QZAA")])
        st.on_plan(ctx, row("QZBB"))   # not on the list in effect: not traded
        self.assertEqual(s.open_orders(), [])
        st.on_minute(ctx)   # every listed row is tried
        self.assertEqual(sorted({o.in_.symbol for o in s.open_orders()}), ["QZAA"])
        st.on_list(ctx, [row("QZBB")])
        dropped = [r for r in scen.records(out, "decisions.jsonl") if r.get("result") == "dropped"]
        self.assertEqual([r["symbol"] for r in dropped], ["QZAA"])


if __name__ == "__main__":
    unittest.main()
