# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The cores on hand-built days (the engine's golden days, numbers worked out by hand in the comments) with the repo's
own cores/<name>/core.json: sip_rules, simple_rules (long and short), the AI Trader on recorded decisions."""
import unittest

from osa.cores.runner import run_day
from osa.cores.simple_rules import TickerBook
from osa.core.types import px
from osa.store.market_source import RecordedDecision

from . import scen
from .scen import Source, core, decisions, fills, scratch


def refused_with(folder, symbol, part):
    return any(r.get("symbol") == symbol and r.get("result") == "refused" and part in r.get("why", "")
               for r in decisions(folder))


class Golden(unittest.TestCase):
    def test_open_momentum_t1_then_trailing_stop(self):
        # rr 2 >= split 2: half at T1, half at T2; 500 shares (250 / 0.50). T1 250 @ 11.00; the high 11.05 >= +2R
        # turns the exit trail on: the stop trails to 11.05 - 2 x 0.50 = 10.05.  P&L = 250 + 12.50 = 262.50
        src = Source()
        src.row(9, 36, 5, "TEST", 10.00, 9.50, 11.00, 12.00)
        src.bar("TEST", 9, 36, 10.20, 10.30, 10.10, 10.20)
        src.bar("TEST", 9, 37, 10.10, 10.10, 9.95, 10.00)
        src.bar("TEST", 9, 38, 10.20, 10.40, 10.20, 10.40)
        src.bar("TEST", 9, 39, 10.50, 10.70, 10.50, 10.70)
        src.bar("TEST", 9, 40, 10.80, 11.05, 10.80, 11.00)
        src.bar("TEST", 9, 41, 11.00, 11.00, 10.60, 10.70)
        src.bar("TEST", 9, 42, 10.50, 10.50, 10.00, 10.10)
        src.flat("TEST", 9 * 60 + 43, 15 * 60 + 59, 10.10)
        out = scratch("g_om")
        s = run_day(core("open_momentum"), src, scen.day(), out)
        self.assertEqual(fills(out), ["BUY 500@10.0 b1", "SELL 250@11.0 t1", "SELL 250@10.05 sl"])
        self.assertEqual((s.realized, s.round_trips, s.wins), (px(262.50), 1, 1))

    def test_open_momentum_window_and_min_stop(self):
        src = Source()
        src.row(9, 31, 0, "WIN", 10.00, 9.90, 10.50, 10.50)
        src.row(11, 31, 0, "LATE", 5.00, 4.80, 5.50, 5.50)
        src.flat("WIN", 9 * 60 + 30, 9 * 60 + 35, 10.20)
        src.bar("WIN", 9, 36, 10.05, 10.05, 9.99, 10.00)
        src.bar("WIN", 9, 37, 9.80, 9.80, 9.60, 9.65)
        src.flat("WIN", 9 * 60 + 38, 15 * 60 + 59, 9.65)
        src.flat("LATE", 11 * 60 + 30, 12 * 60, 4.90)
        plain = core("open_momentum")
        plain.trade.confirm_entry = False
        out = scratch("g_om2")
        s = run_day(plain, src, scen.day(), out)
        # min_stop_pct 3 widens 9.90 to 9.70: 825 shares (the $8,250 cap); the stop sells 825 @ 9.70: -247.50
        self.assertEqual(fills(out), ["BUY 825@10.0 b1", "SELL 825@9.7 sl"])
        self.assertEqual((s.realized, s.losses), (px(-247.50), 1))
        # as configured (confirm_entry on): the row waits for a confirmation break; at 09:40 the last 5 minute close
        # 9.65 is under the 1% run: the plain limit 10.00 would be placed, but its stop 9.70 is already over the last
        # price 9.65, so the entry waits (A163; before, it filled at 9.65 and was stopped out at once): no trade
        out2 = scratch("g_om2c")
        s2 = run_day(core("open_momentum"), src, scen.day(), out2)
        self.assertEqual(fills(out2), [])
        self.assertEqual(s2.realized, 0)

    def test_public_exit_trail_closes(self):
        src = Source()
        src.row(9, 36, 0, "PUB", 20.00, 19.00, 22.00, 22.00)
        src.bar("PUB", 9, 37, 20.05, 20.05, 19.95, 20.00)
        src.bar("PUB", 9, 38, 20.20, 20.60, 20.20, 20.60)
        src.flat("PUB", 9 * 60 + 39, 10 * 60 + 44, 21.50)
        src.flat("PUB", 10 * 60 + 45, 15 * 60 + 59, 21.00)
        out = scratch("g_pub")
        s = run_day(core("public"), src, scen.day(), out)
        self.assertEqual(fills(out), ["BUY 50@20.0 b1", "SELL 50@21.0 x"])
        self.assertEqual(s.realized, px(50.0))

    def test_public_entry_ttl(self):
        src = Source()
        src.row(9, 36, 0, "RUN", 10.00, 9.50, 11.00, 11.00)
        src.flat("RUN", 9 * 60 + 36, 10 * 60 + 30, 10.40)
        src.flat("RUN", 10 * 60 + 31, 11 * 60, 9.90)
        out = scratch("g_ttl")
        run_day(core("public"), src, scen.day(), out)
        self.assertEqual(fills(out), [])
        self.assertTrue(any(r.get("action") == "entry_expired" for r in decisions(out)))

    def test_open_momentum_flattened_before_the_close(self):
        # extended_hours false: a 09:36 entry still held at 15:55 is flattened; after 16:00 nothing is working
        reg = Source()
        reg.row(9, 36, 0, "REG", 10.00, 9.50, 12.00, 12.00)
        reg.bar("REG", 9, 37, 10.05, 10.05, 9.95, 10.00)
        reg.flat("REG", 9 * 60 + 38, 15 * 60 + 59, 10.20)
        reg.bar("REG", 16, 30, 9.00, 9.00, 8.50, 8.60)
        out = scratch("g_f12_reg")
        run_day(core("open_momentum"), reg, scen.day(), out)
        f = fills(out)
        self.assertEqual(len(f), 2)
        self.assertIn("@10.2 flat", f[1])
        close = scen.at(16, 0)
        for r in scen.records(out):
            if r.get("type") == "order":
                self.assertLess(r["placed"], close)

    def test_ai_trader_entries_through_the_gate(self):
        # in virtual the AI sets its own risk: all three entries are placed at the default size (2,500 / buy and
        # 75 / the stop distance). ENTRY 250 @ 10.00 sells at 10.90: +225; LOWRR and WIDE end the day at 10.00.
        src = Source()
        src.flat("ENTRY", 9 * 60 + 30, 9 * 60 + 39, 10.05)
        src.bar("ENTRY", 9, 40, 10.02, 10.02, 9.98, 10.00)
        src.flat("ENTRY", 9 * 60 + 41, 9 * 60 + 59, 10.40)
        src.bar("ENTRY", 10, 0, 10.80, 10.95, 10.80, 10.90)
        src.flat("ENTRY", 10 * 60 + 1, 15 * 60 + 59, 10.50)
        src.flat("LOWRR", 9 * 60 + 30, 10 * 60, 10.00)
        src.flat("WIDE", 9 * 60 + 30, 10 * 60, 10.00)
        src.dec = [RecordedDecision(scen.at(9, 35), {"schema": "trade_plan/1", "entries": [
            {"ticker": "ENTRY", "buy": 10.00, "stop": 9.70, "target": 10.90},
            {"ticker": "LOWRR", "buy": 10.00, "stop": 9.70, "target": 10.40},
            {"ticker": "WIDE", "buy": 10.00, "stop": 9.00, "target": 13.00}]})]
        c = core("ai_trader")
        self.assertEqual(c.ai.backend, "recorded")
        out = scratch("g_ai")
        s = run_day(c, src, scen.day(), out)
        f = fills(out)
        for want in ("BUY 250@10.0 b1", "SELL 250@10.9 t1", "BUY 75@10.0 b1"):
            self.assertIn(want, f)
        self.assertEqual(s.realized, px(225.0))
        d = decisions(out)
        self.assertEqual(sum(1 for r in d if r.get("result") == "refused"), 0)
        self.assertEqual(sum(1 for r in d if r.get("result") == "placed"), 3)


def simple_core(mode="enforce"):
    c = core("public_simple")
    c.simple.regime_mode = mode
    return c


class SimpleRules(unittest.TestCase):
    def win_day(self, src, sym):
        src.row(9, 59, 30, sym, 10.00, 9.50, 11.00, 12.00)
        src.flat(sym, 9 * 60 + 35, 10 * 60, 10.20)
        src.bar(sym, 10, 1, 10.05, 10.05, 9.98, 10.00)

    def test_half_at_1_5r_rest_at_3r_cap(self):
        src = Source("bull")
        self.win_day(src, "WIN")
        src.bar("WIN", 10, 2, 10.10, 10.30, 10.10, 10.30)
        src.bar("WIN", 10, 3, 10.40, 10.80, 10.40, 10.70)
        src.bar("WIN", 10, 4, 10.90, 11.20, 10.90, 11.20)
        src.bar("WIN", 10, 5, 11.30, 11.60, 11.30, 11.55)
        src.flat("WIN", 10 * 60 + 6, 15 * 60 + 59, 11.55)
        out = scratch("s_win")
        s = run_day(simple_core(), src, scen.day(), out)
        self.assertEqual(fills(out), ["BUY 500@10.0 b1", "SELL 250@10.75 t1", "SELL 250@11.5 t2"])
        self.assertEqual((s.realized, s.wins), (px(562.50), 1))

    def test_breakeven_at_half_r(self):
        src = Source("bull")
        self.win_day(src, "BE")
        src.bar("BE", 10, 2, 10.10, 10.30, 10.10, 10.20)
        src.bar("BE", 10, 3, 10.10, 10.10, 9.90, 9.95)
        src.flat("BE", 10 * 60 + 4, 15 * 60 + 59, 9.95)
        out = scratch("s_be")
        s = run_day(simple_core(), src, scen.day(), out)
        self.assertEqual(fills(out), ["BUY 500@10.0 b1", "SELL 500@10.0 sl"])
        self.assertEqual(s.realized, 0)

    def test_stop_is_minus_1r(self):
        src = Source("bull")
        self.win_day(src, "LOSS")
        src.bar("LOSS", 10, 2, 9.70, 9.70, 9.40, 9.45)
        src.flat("LOSS", 10 * 60 + 3, 15 * 60 + 59, 9.45)
        out = scratch("s_loss")
        s = run_day(simple_core(), src, scen.day(), out)
        self.assertEqual(fills(out), ["BUY 500@10.0 b1", "SELL 500@9.5 sl"])
        self.assertEqual((s.realized, s.losses), (px(-250.0), 1))

    def test_min_reward_risk_1_5(self):
        src = Source("bull")
        src.row(9, 59, 30, "LOWRR", 10.00, 9.50, 10.70, 10.70)
        src.row(9, 59, 30, "OKRR", 10.00, 9.50, 10.75, 10.75)
        src.flat("LOWRR", 9 * 60 + 35, 15 * 60 + 59, 10.00)
        src.flat("OKRR", 9 * 60 + 35, 10 * 60, 10.20)
        src.bar("OKRR", 10, 1, 10.05, 10.05, 9.98, 10.00)
        src.flat("OKRR", 10 * 60 + 2, 15 * 60 + 59, 10.10)
        out = scratch("s_rr")
        s = run_day(simple_core(), src, scen.day(), out)
        self.assertEqual(fills(out), ["BUY 500@10.0 b1", "SELL 500@10.1 flat"])
        self.assertTrue(refused_with(out, "LOWRR", "reward/risk 1.40 under min_reward_risk 1.50"))
        self.assertEqual(s.realized, px(50.0))

    def test_min_price_and_no_longs_after_14(self):
        src = Source("bull")
        src.row(10, 0, 0, "PENNY", 1.90, 1.80, 2.20, 2.20)
        src.flat("PENNY", 9 * 60 + 35, 15 * 60 + 59, 1.90)
        src.row(13, 50, 0, "EARLY", 4.00, 3.80, 4.40, 4.40)
        src.flat("EARLY", 13 * 60 + 50, 15 * 60 + 59, 4.00)
        src.row(14, 5, 0, "LATE", 5.00, 4.80, 5.40, 5.40)
        src.flat("LATE", 14 * 60, 15 * 60 + 59, 5.00)
        out = scratch("s_time")
        c = simple_core()
        c.simple.min_price = 2   # a core's own setting (the default 0 is no price rule)
        s = run_day(c, src, scen.day(), out)
        self.assertEqual(fills(out), ["BUY 1250@4.0 b1", "SELL 1250@4.0 flat"])
        self.assertTrue(refused_with(out, "PENNY", "min_price"))
        self.assertEqual(s.realized, 0)

    def test_daily_brake_two_losses(self):
        src = Source("bull")
        for sym, m in (("AAA", 600), ("BBB", 610), ("CCC", 620)):
            src.row(m // 60, m % 60 - 1, 30, sym, 10.00, 9.50, 11.00, 12.00)
            src.flat(sym, 9 * 60 + 35, m, 10.20)
            src.bar(sym, (m + 1) // 60, (m + 1) % 60, 10.05, 10.05, 9.98, 10.00)
            src.bar(sym, (m + 2) // 60, (m + 2) % 60, 9.70, 9.70, 9.40, 9.45)
            src.flat(sym, m + 3, 15 * 60 + 59, 9.45)
        out = scratch("s_brake")
        s = run_day(simple_core(), src, scen.day(), out)
        self.assertEqual(fills(out), ["BUY 500@10.0 b1", "SELL 500@9.5 sl"] * 2)
        self.assertEqual((s.losses, s.realized), (2, px(-500.0)))

    def test_regime_enforce_and_shadow(self):
        for mode in ("enforce", "shadow"):
            src = Source("bear")
            self.win_day(src, "RG")
            src.flat("RG", 10 * 60 + 2, 15 * 60 + 59, 10.20)
            out = scratch("s_rg_" + mode)
            s = run_day(simple_core(mode), src, scen.day(), out)
            rg = decisions(out, "regime")
            self.assertEqual(len(rg), 1)
            self.assertEqual((rg[0]["regime"], rg[0]["filter"], rg[0]["mode"]), ("bear", "refuse", mode))
            if mode == "enforce":
                self.assertEqual(fills(out), [])
                self.assertTrue(refused_with(out, "RG", "regime bear"))
            else:
                self.assertEqual(len(fills(out)), 2)
                self.assertEqual(s.realized, px(100.0))

    def test_cross_core_ticker_cap(self):
        book = TickerBook()
        book.add("2026-12-11", "XYZ", "one_simple")
        self.assertEqual(book.others("2026-12-11", "XYZ", "public_simple"), 1)
        self.assertEqual(book.others("2026-12-11", "XYZ", "one_simple"), 0)
        self.assertEqual(book.others("2026-12-12", "XYZ", "public_simple"), 0)

    def test_short_mirrored(self):
        cfg = core("short_bias_simple")
        cfg.simple.short_levels = "plan"
        src = Source("bear")
        src.flat("SHS", 9 * 60 + 35, 9 * 60 + 59, 9.80)
        src.short_row(9, 59, 30, "SHS", 10.00, 10.50, 9.00, 8.00, 60)
        src.bar("SHS", 10, 0, 9.90, 10.05, 9.88, 10.00)
        src.bar("SHS", 10, 1, 9.90, 9.90, 9.74, 9.80)
        src.bar("SHS", 10, 2, 9.60, 9.60, 9.20, 9.30)
        src.bar("SHS", 10, 3, 9.00, 9.00, 8.45, 8.60)
        src.flat("SHS", 10 * 60 + 4, 15 * 60 + 59, 8.60)
        out = scratch("s_short")
        s = run_day(cfg, src, scen.day(), out)
        self.assertEqual(fills(out), ["SHORT 500@10.0 s1", "COVER 250@9.25 t1", "COVER 250@8.5 t2"])
        self.assertEqual(s.realized, px(562.50))
        bull = Source("bull")
        bull.flat("SHS", 9 * 60 + 35, 9 * 60 + 59, 9.80)
        bull.short_row(9, 59, 30, "SHS", 10.00, 10.50, 9.00, 8.00, 60)
        bull.flat("SHS", 10 * 60, 15 * 60 + 59, 10.00)
        out2 = scratch("s_short_bull")
        run_day(cfg, bull, scen.day(), out2)
        self.assertEqual(fills(out2), [])
        self.assertTrue(refused_with(out2, "SHS", "regime bull"))

    def test_short_own_levels(self):
        cfg = core("short_bias_simple")
        cfg.simple.short_levels = "own"
        cfg.simple.stop_atr_mult = 0.5
        cfg.simple.stop_high_buffer_atr = 0.1
        cfg.simple.target_atr_mult = 1.0
        src = Source("bear", {"schema": "daily_stats/1", "symbols": {
            "OWN": {"atr": 1.0, "prior_high": 10.2, "prior_low": 9.30, "prior_close": 9.20}}})
        src.flat("OWN", 9 * 60 + 35, 9 * 60 + 59, 9.80)
        src.short_row(9, 59, 30, "OWN", 10.00, 10.50, 9.80, 0, 60)
        src.bar("OWN", 10, 0, 9.90, 10.05, 9.88, 10.00)
        src.bar("OWN", 10, 1, 9.90, 9.90, 9.74, 9.80)
        src.bar("OWN", 10, 2, 9.50, 9.50, 9.15, 9.30)
        src.flat("OWN", 10 * 60 + 3, 15 * 60 + 59, 9.30)
        src.short_row(10, 29, 30, "NOATR", 10.00, 10.50, 9.80, 0, 60)
        src.flat("NOATR", 10 * 60 + 25, 15 * 60 + 59, 10.00)
        out = scratch("s_own")
        s = run_day(cfg, src, scen.day(), out)
        self.assertEqual(fills(out), ["SHORT 500@10.0 s1", "COVER 250@9.25 t1", "COVER 250@9.2 t2"])
        self.assertEqual(s.realized, px(387.50))
        lv = decisions(out, "levels")
        self.assertEqual([r["target_from"] for r in lv], ["prior session close"])
        self.assertTrue(refused_with(out, "NOATR", "no ATR"))

    def test_short_min_stop_and_low_price_size(self):
        cfg = core("short_bias_simple")
        cfg.simple.short_levels = "own"
        cfg.simple.stop_atr_mult = 1.0
        cfg.simple.stop_high_buffer_atr = 0.25
        cfg.simple.short_min_stop_pct = 5
        cfg.simple.short_low_price = 5
        cfg.simple.short_low_price_size = 0.5
        src = Source("bear", {"schema": "daily_stats/1", "symbols": {
            "LOW": {"atr": 0.10, "prior_high": 4.1, "prior_low": 3.65, "prior_close": 3.90}}})
        src.flat("LOW", 9 * 60 + 35, 9 * 60 + 59, 3.95)
        src.short_row(9, 59, 30, "LOW", 4.00, 4.50, 3.95, 0, 60)
        src.bar("LOW", 10, 0, 3.96, 4.02, 3.95, 4.00)
        src.bar("LOW", 10, 1, 3.90, 3.90, 3.60, 3.62)
        src.flat("LOW", 10 * 60 + 2, 15 * 60 + 59, 3.62)
        out = scratch("s_lowpx")
        s = run_day(cfg, src, scen.day(), out)
        self.assertEqual(fills(out), ["SHORT 625@4.0 s1", "COVER 312@3.7 t1", "COVER 313@3.65 t2"])
        self.assertEqual(s.realized, px(203.15))


class HostOwner(unittest.TestCase):
    def test_a210_a_group_manager_writes_only_its_own_cores_files(self):
        import os
        import shutil
        from osa.cores.core_host import CoreHost
        root = scratch("host_owner")
        for name in ("public_simple", "short_bias"):
            os.makedirs(os.path.join(root, "cores", name), exist_ok=True)
            shutil.copy(os.path.join(scen.REPO, "cores", name, "core.json"), os.path.join(root, "cores", name))
        host = CoreHost(root, True)
        host.set_owner(lambda name, st: name == "short_bias")
        host.begin_cycle(scen.at(9, 0), "test")
        self.assertEqual(sorted(host.cores()), ["public_simple", "short_bias"])   # every core is still read
        self.assertTrue(host.owned("short_bias"))
        self.assertFalse(host.owned("public_simple"))
        var = lambda n, f: os.path.exists(os.path.join(root, "cores", n, "var", f))
        self.assertTrue(var("short_bias", "status.json") and var("short_bias", "config_journal.jsonl"))
        self.assertFalse(var("public_simple", "status.json") or var("public_simple", "config_journal.jsonl"))


if __name__ == "__main__":
    unittest.main()
