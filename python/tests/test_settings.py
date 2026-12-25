# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The settings loader (the engine's test_settings, case for case): unknown keys, wrong kinds, out-of-range values and
credentials are refused; a refused file leaves the config untouched; the live ceilings cap paper / live."""
import copy
import unittest

from osa.settings import settings as S


def base():
    return {"name": "t1", "run_mode": "virtual", "model": "sip_rules", "settings": {}}


def has(errs, w):
    return any(w in e for e in errs)


class Settings(unittest.TestCase):
    def load(self, j):
        return S.load_core_config(copy.deepcopy(j))

    def test_thin_stock_settings(self):
        c, e = self.load(base())
        t = c.trade
        self.assertEqual((t.quote_exits, t.quote_max_age_sec, t.liquidity_floor, t.liquidity_window_min,
                          t.liquidity_min_bars, t.liquidity_min_dollars), (True, 120, True, 30, 15, 10000.0))
        j = base()
        j["settings"].update(quote_exits=False, liquidity_floor=False, quote_max_age_sec=60, liquidity_window_min=20,
                             liquidity_min_bars=20, liquidity_min_dollars=0)
        c, e = self.load(j)
        self.assertEqual(e, [])
        self.assertEqual((c.trade.quote_exits, c.trade.liquidity_floor, c.trade.quote_max_age_sec,
                          c.trade.liquidity_min_bars), (False, False, 60, 20))
        for k, v in (("quote_max_age_sec", 4), ("quote_max_age_sec", 901), ("liquidity_window_min", 4),
                     ("liquidity_min_bars", -1), ("liquidity_min_dollars", -1), ("quote_exits", "on")):
            j = base()
            j["settings"][k] = v
            c, e = self.load(j)
            self.assertIsNone(c)
            self.assertTrue(has(e, "settings." + k + ": must be"), e)
        j = base()
        j["settings"]["liquidity_min_bars"] = 31
        c, e = self.load(j)
        self.assertIsNone(c)
        self.assertTrue(has(e, "liquidity_min_bars must not be over liquidity_window_min"))

    def test_good_minimal_file_loads_with_defaults(self):
        c, e = self.load(base())
        self.assertEqual(e, [])
        self.assertEqual(c.name, "t1")
        self.assertEqual(c.trade.max_open_positions, 3)
        self.assertEqual(c.trade.flatten_at, 955)

    def test_unknown_key_refused(self):
        j = base()
        j["settings"]["max_risk_per_trad"] = 100   # a typo
        c, e = self.load(j)
        self.assertIsNone(c)
        self.assertTrue(has(e, "settings.max_risk_per_trad: unknown setting"))
        top = base()
        top["colour"] = "red"
        c, e = self.load(top)
        self.assertIsNone(c)
        self.assertTrue(has(e, "colour: unknown key"))

    def test_out_of_range_and_wrong_kind_refused(self):
        j = base()
        j["settings"].update({"max_open_positions": 0, "max_risk_per_trade": "250", "entry_end": "25:00",
                              "missed_entry": "maybe"})
        c, e = self.load(j)
        self.assertIsNone(c)
        self.assertTrue(has(e, "max_open_positions: must be between 1 and 100"))
        self.assertTrue(has(e, "max_risk_per_trade: must be a number"))
        self.assertTrue(has(e, 'entry_end: must be "HH:MM"'))
        self.assertTrue(has(e, "missed_entry: must be one of half|refuse"))

    def test_number_bounds_are_printed_as_the_engine_prints_them(self):
        j = base()
        j["settings"].update({"virtual_cash": 5, "min_price": -1, "max_total_exposure": 0})
        c, e = self.load(j)
        self.assertIn("settings.virtual_cash: must be between 1000.0 and 10000000.0", e)
        self.assertIn("settings.min_price: must be between 0.0 and 100000.0", e)
        self.assertIn("settings.max_total_exposure: must be between 1.0 and 100000000.0", e)
        j = base()
        j["settings"]["max_open_positions"] = True   # a bool is not a number
        self.assertIn("settings.max_open_positions: must be a whole number", self.load(j)[1])
        j["settings"]["max_open_positions"] = 3.0    # nor is 3.0 a whole number
        self.assertIn("settings.max_open_positions: must be a whole number", self.load(j)[1])

    def test_add_enabled_is_removed(self):
        j = base()
        j["settings"]["add_enabled"] = False
        c, e = self.load(j)
        self.assertIsNone(c)
        self.assertTrue(has(e, "add_enabled: removed: one entry per position (no adding, no scaling in, no averaging down; CHANGELOG D20)"))

    def test_cross_field_checks(self):
        j = base()
        j["settings"].update({"min_price": 10, "max_price": 5, "entry_end": "16:30"})
        c, e = self.load(j)
        self.assertIsNone(c)
        self.assertTrue(has(e, "min_price must be under max_price"))
        self.assertTrue(has(e, "entry_end must not be after flatten_at"))

    def test_credentials_refused_anywhere(self):
        j = base()
        j["ai_api_key"] = "sk-123"
        c, e = self.load(j)
        self.assertIsNone(c)
        self.assertTrue(has(e, "ai_api_key: credentials never go in core.json"))
        c, e = self.load({"name": "t2", "model": "ai_trader", "ai": {"token": "x"}})
        self.assertIsNone(c)
        self.assertTrue(has(e, "ai.token: credentials never go in core.json"))

    def test_paper_and_live_need_a_broker_account(self):
        j = base()
        j["run_mode"] = "live"
        c, e = self.load(j)
        self.assertIsNone(c)
        self.assertTrue(has(e, "broker: a paper / live core names its broker account"))
        j["broker"] = "alpaca"
        c, e = self.load(j)
        self.assertEqual(e, [])
        self.assertEqual(c.run_mode, "live")
        self.assertEqual(c.trade.max_position_dollars, 2500.0)   # the build's own ceilings apply to every paper / live core
        j["run_mode"] = "paper"
        j["broker"] = "schwab"
        self.assertTrue(has(self.load(j)[1], "run_mode: schwab has no paper account"))
        v = base()
        v["broker"] = "alpaca"
        self.assertTrue(has(self.load(v)[1], "broker: a virtual core trades on the virtual broker"))

    def test_live_ceilings_cap(self):
        t = S.TradeSettings(max_position_dollars=25000, max_risk_per_trade=25000, max_daily_loss=25000, max_open_positions=10)
        S.apply_live_ceilings(t)
        self.assertEqual(t.max_position_dollars, 2500.0)
        self.assertEqual(t.max_risk_per_trade, 100.0)
        self.assertEqual(t.max_daily_loss, 500.0)
        self.assertEqual(t.max_open_positions, 3)
        u = S.TradeSettings(min_price=0.5)
        S.apply_live_ceilings(u, S.LiveCeilings(min_price=1, max_shares=50))
        self.assertEqual(u.min_price, 1.0)
        self.assertEqual(u.max_shares, 50)

    def test_ai_block_only_for_ai_core(self):
        j = base()
        j["ai"] = {"backend": "stub"}
        c, e = self.load(j)
        self.assertIsNone(c)
        self.assertTrue(has(e, "only an ai_trader or hold_ai core has an ai block"))
        c, e = self.load({"name": "ai1", "model": "ai_trader", "ai": {"backend": "live", "every_min": 0}})
        self.assertIsNone(c)
        self.assertTrue(has(e, "ai.every_min: must be between 1 and 240"))
        c, e = self.load({"name": "ai2", "model": "ai_trader", "ai": {"backend": "some_cloud_ai"}})
        self.assertEqual(e, [])
        self.assertEqual(c.ai.backend, "stub")
        self.assertEqual(len(c.warnings), 1)
        self.assertIn('"some_cloud_ai"', c.warnings[0])
        c, e = self.load({"name": "ai3", "model": "ai_trader", "ai": {"backend": "live"}})
        self.assertEqual((e, c.ai.backend, c.warnings), ([], "live", []))
        c, e = self.load({"name": "ai4", "model": "ai_trader", "ai": {"backend": 3}})
        self.assertIsNone(c)
        self.assertTrue(has(e, "ai.backend: must be one of live|api|recorded|stub"))
        c, e = self.load({"name": "h1", "model": "hold_ai", "hold": {}})
        self.assertEqual(e, [])
        self.assertEqual(c.ai.prompt_file, "hold_plan.md")
        self.assertFalse(S.hold_capped(c.model, c.run_mode))
        self.assertTrue(S.hold_capped(c.model, c.run_mode, production=True))

    def test_regime_and_auto_pause_keys_are_validated(self):
        c, e = self.load(base())
        self.assertEqual((c.regime, c.regime_filter, c.auto_pause_after_red_weeks), ("any", "shadow", -1))
        j = base()
        j.update({"regime": "bull", "regime_filter": "enforce", "auto_pause_after_red_weeks": 2})
        c, e = self.load(j)
        self.assertEqual((c.regime, c.regime_filter, c.auto_pause_after_red_weeks), ("bull", "enforce", 2))
        for bad in ("sideways", 1, "Bull"):
            b = base()
            b["regime"] = bad
            c, e = self.load(b)
            self.assertIsNone(c)
            self.assertTrue(has(e, "regime: must be one of bull|bear|neutral|any"))
        f = base()
        f["regime_filter"] = "off"
        self.assertTrue(has(self.load(f)[1], "regime_filter: must be one of shadow|enforce"))
        for bad in (-1, 53, 1.5, "2"):
            b = base()
            b["auto_pause_after_red_weeks"] = bad
            c, e = self.load(b)
            self.assertIsNone(c)
            self.assertTrue(has(e, "auto_pause_after_red_weeks:"))

    def test_ported_core_switches_load_and_refuse(self):
        d, e = self.load(base())
        t = d.trade
        self.assertEqual((t.price_qty_tiers, t.stop_tiers, t.target_mode, t.confirm_entry), ([], [], "", False))
        self.assertEqual((t.big_day_gain_pct, t.sub1_min_dollar_volume, t.max_limit_drift_pct), (0.0, 0.0, 0.0))
        j = base()
        j["settings"] = {"price_qty_tiers": "100:10,20:50,5:100,0:500", "stop_tiers": "3,7,10", "target_mode": "realistic",
                         "confirm_entry": "on", "confirm_until": "15:00", "big_day_gain_pct": 100,
                         "big_day_gain_pullback_pct": 20, "sub1_min_dollar_volume": 250000, "max_limit_drift_pct": 5}
        c, e = self.load(j)
        self.assertEqual(e, [])
        self.assertEqual(len(c.trade.price_qty_tiers), 4)
        self.assertEqual(c.trade.price_qty_tiers[1], (20.0, 50))
        self.assertEqual(c.trade.stop_tiers, [3.0, 7.0, 10.0])
        self.assertEqual(c.trade.target_mode, "realistic")
        self.assertTrue(c.trade.confirm_entry)
        self.assertEqual(c.trade.confirm_until, 900)
        self.assertEqual(c.trade.big_day_gain_pct, 100.0)
        self.assertEqual(c.trade.max_limit_drift_pct, 5.0)
        j["settings"]["target_mode"] = "plan"   # the other "off" spelling
        c, e = self.load(j)
        self.assertEqual(c.trade.target_mode, "")
        for k, v in [("price_qty_tiers", "100-10"), ("price_qty_tiers", "5:x"), ("price_qty_tiers", 5),
                     ("stop_tiers", "3,0"), ("stop_tiers", "3,,7"), ("target_mode", "cone"), ("confirm_entry", "only"),
                     ("confirm_entry", True), ("max_limit_drift_pct", -1), ("big_day_gain_pullback_pct", 101),
                     ("price_qty_tiers", "5:1 "), ("price_qty_tiers", "1_0:5"), ("stop_tiers", "nan")]:
            b = base()
            b["settings"][k] = v
            c, e = self.load(b)
            self.assertIsNone(c, (k, v))
            self.assertTrue(has(e, "settings." + k), (k, v, e))

    def test_macro_pause_and_options_lean_filter_settings(self):
        c, e = self.load(base())
        self.assertFalse(c.trade.pause_on_major_event)
        self.assertFalse(c.trade.options_lean_filter)
        self.assertEqual(c.trade.pause_window_min, 15)
        j = base()
        j["settings"].update({"pause_window_min": 30, "pause_on_major_event": True, "options_lean_filter": True})
        c, e = self.load(j)
        self.assertTrue(c.trade.pause_on_major_event and c.trade.options_lean_filter)
        self.assertEqual(c.trade.pause_window_min, 30)
        for bad in (0, 121, -5, 15.5, "15"):
            k = base()
            k["settings"]["pause_window_min"] = bad
            self.assertTrue(has(self.load(k)[1], "settings.pause_window_min: must be"))
        for ok in (120, 1):
            k = base()
            k["settings"]["pause_window_min"] = ok
            c2, e2 = self.load(k)
            self.assertEqual(c2.trade.pause_window_min, ok)
        self.assertIs(S.trade_settings_json(c.trade)["pause_on_major_event"], True)
        for bad in ("yes", 1, None):
            k = base()
            k["settings"]["pause_on_major_event"] = bad
            k["settings"]["options_lean_filter"] = bad
            e = self.load(k)[1]
            self.assertTrue(has(e, "settings.pause_on_major_event: must be true or false"))
            self.assertTrue(has(e, "settings.options_lean_filter: must be true or false"))
        m = base()
        m["memory"] = {"keys": ["setup", "options_lean"]}
        c, e = self.load(m)
        self.assertEqual(c.memory.keys, ["setup", "options_lean"])

    def test_ext_exit_block_loads_and_refuses(self):
        c, e = self.load(base())
        x = c.ext_exit
        self.assertTrue(x.reprice)
        self.assertEqual((x.slippage_pct, x.band_pct, x.ladder_sec, x.ladder_pct), (2.0, 10.0, 30, [0, 1, 2, 3]))
        self.assertEqual((x.final_pct, x.final_cents, x.final_lead_sec), (3.0, 0.05, 90))
        j = base()
        j["ext_exit"] = {"slippage_pct": 1.5, "ladder_pct": [0, 0.5, 1], "ladder_sec": 60, "reprice": False}
        c, e = self.load(j)
        self.assertEqual(c.ext_exit.slippage_pct, 1.5)
        self.assertEqual(c.ext_exit.ladder_pct, [0, 0.5, 1])
        self.assertEqual(c.ext_exit.ladder_sec, 60)
        self.assertFalse(c.ext_exit.reprice)
        self.assertEqual(len(S.ext_exit_settings_json(c.ext_exit)["ladder_pct"]), 3)
        for bad in ({"slippage_pct": 25}, {"band_pct": 0}, {"ladder_sec": 5}, {"ladder_pct": [2, 1]}, {"ladder_pct": []},
                    {"ladder_pct": "0,1"}, {"final_cents": 2}, {"final_lead_sec": 601}, {"reprice": "yes"}, {"bid": 1}):
            k = base()
            k["ext_exit"] = bad
            c, e = self.load(k)
            self.assertIsNone(c)
            self.assertTrue(has(e, "ext_exit."), bad)
        c, e = self.load({"name": "h1", "model": "tam_rules", "hold": {}, "ext_exit": {}})
        self.assertTrue(has(e, "ext_exit: a hold core"))

    # the twin's own checks
    def test_hold_block(self):
        c, e = self.load({"name": "h1", "model": "fam_rules", "hold": {"stop_rule": "disaster", "disaster_stop_pct": 30,
                                                                       "start_day": "2026-12-01", "open_at": "09:40"}})
        self.assertEqual(e, [])
        self.assertEqual(S.hold_book_of(c), "fam")
        self.assertFalse(c.memory.enabled)   # a hold core records only with a memory block (opt in)
        self.assertEqual(S.hold_settings_json(c.hold)["open_at"], "09:40")
        c, e = self.load({"name": "h1", "model": "tam_rules", "hold": {"book": "fam", "plan_dollars": 50000}})
        self.assertTrue(has(e, "hold: book must be the model's own (tam)"))
        self.assertTrue(has(e, "hold: plan_dollars over max_exposure"))
        self.assertTrue(has(self.load({"name": "h1", "model": "tam_rules"})[1], "needs its hold block"))
        h, e = S.load_hold_settings({"stop_rule": "tight"})
        self.assertIsNone(h)
        self.assertTrue(has(e, 'hold.stop_rule: must be "plan", "wider", "disaster" or ""'))

    def test_simple_block_owns_its_trade_settings(self):
        c, e = self.load({"name": "s1", "model": "simple_rules", "simple": {"last_long_entry": "13:00", "min_price": 3}})
        self.assertEqual(e, [])
        self.assertEqual((c.trade.entry_end, c.trade.min_price, c.trade.exit_trail), (780, 3.0, False))
        self.assertEqual(S.simple_settings_json(c.simple)["last_long_entry"], "13:00")
        c, e = self.load({"name": "s1", "model": "simple_rules", "settings": {"min_price": 3}})
        self.assertTrue(has(e, "settings.min_price: a simple_rules core sets this in its simple block"))
        c, e = self.load({"name": "s1", "model": "simple_rules", "simple": {"partial_r": 3, "long_regimes": ["up"]}})
        self.assertTrue(has(e, "simple: partial_r must be under max_target_r"))
        self.assertTrue(has(e, 'simple.long_regimes: unknown regime "up"'))

    def test_ai_api_backend_needs_prices_and_a_day_core(self):
        # A85: the api backend loads on an ai_trader core with both token prices (the daily cost cap counts its cost
        # from them); without a price, on a hold_ai core, or with a model name that is not a plain a-z 0-9 . - name it
        # is refused (the engine's ai_api_backend_needs_prices_and_a_day_core)
        ok = {"name": "g1", "model": "ai_trader", "enabled": False,
              "ai": {"backend": "api", "model": "example-model", "price_in_usd_per_mtok": 0.3,
                     "price_out_usd_per_mtok": 2.5}}
        c, e = self.load(ok)
        self.assertEqual(e, [])
        self.assertEqual(c.ai.backend, "api")
        self.assertEqual(c.ai.price_out_usd_per_mtok, 2.5)
        self.assertEqual(c.warnings, [])
        noprice = copy.deepcopy(ok)
        del noprice["ai"]["price_out_usd_per_mtok"]
        c, e = self.load(noprice)
        self.assertIsNone(c)
        self.assertTrue(has(e, "backend api needs price_in_usd_per_mtok and price_out_usd_per_mtok over 0"))
        hold = {"name": "g2", "model": "hold_ai", "hold": {},
                "ai": {"backend": "api", "price_in_usd_per_mtok": 0.3, "price_out_usd_per_mtok": 2.5,
                       "model": "example-model"}}
        c, e = self.load(hold)
        self.assertIsNone(c)
        self.assertTrue(has(e, "backend api is for an ai_trader core only"))
        path = copy.deepcopy(ok)
        path["ai"]["model"] = "example/../x?y"
        c, e = self.load(path)
        self.assertIsNone(c)
        self.assertTrue(has(e, "an api model name is a-z, 0-9, . and - only"))
        key = copy.deepcopy(ok)
        key["ai"]["api_key"] = "x"   # a key never goes in core.json
        c, e = self.load(key)
        self.assertIsNone(c)
        self.assertTrue(has(e, "credentials never go in core.json"))

    def test_errors_come_in_the_engine_order(self):
        # keys are read in sorted order, as the engine's JSON object iterates
        j = base()
        j["settings"] = {"zz": 1, "aa": 2}
        self.assertEqual(self.load(j)[1][:2], ["settings.aa: unknown setting", "settings.zz: unknown setting"])

    def test_the_default_ai_model_names_no_model(self):
        self.assertEqual(S.AiSettings().model, "")

    def test_manual_switches_load_and_refuse(self):
        # the manual switches (docs/manual_switches.md): off by default, typed and range-checked like their neighbours
        d, e = self.load(base())
        self.assertEqual(e, [])
        self.assertEqual((d.trade.entry_types_off, d.trade.momentum_fade_block, d.trade.max_target_r,
                          d.trade.max_loss_r), ([], False, 0.0, 0.0))
        j = base()
        j["settings"] = {"entry_types_off": ["confirm_break", "sip_plan", "sip_plan"], "max_target_r": 3, "max_loss_r": 1}
        c, e = self.load(j)
        self.assertEqual(e, [])
        self.assertEqual(c.trade.entry_types_off, ["confirm_break", "sip_plan"])   # a repeat once
        self.assertEqual((c.trade.max_target_r, c.trade.max_loss_r), (3.0, 1.0))
        j["settings"]["entry_types_off"] = []   # empty: off
        c, e = self.load(j)
        self.assertEqual(c.trade.entry_types_off, [])
        for k, v in (("entry_types_off", "sip_plan"), ("entry_types_off", ["runner_pullback"]),
                     ("entry_types_off", ["manual"]), ("entry_types_off", ["ai"]), ("max_target_r", -1),
                     ("max_target_r", 101), ("max_target_r", 0.2), ("max_loss_r", 21), ("max_loss_r", 0.1),
                     ("max_loss_r", "1")):
            b = base()
            b["settings"][k] = v
            x, ee = self.load(b)
            self.assertIsNone(x, (k, v))
            self.assertTrue(has(ee, "settings." + k + ":") or has(ee, "settings: " + k + " must be 0 (off) or at least 0.5"),
                            (k, v, ee))
        rr = base()   # a target cap under the reward / risk floor would refuse every entry
        rr["settings"] = {"max_target_r": 2, "min_entry_reward_risk": 2.5}
        x, e1 = self.load(rr)
        self.assertIsNone(x)
        self.assertTrue(has(e1, "settings: max_target_r under min_entry_reward_risk"))
        simple = {"name": "s1", "model": "simple_rules", "settings": {"max_target_r": 2}}   # the simple block owns it
        x, e2 = self.load(simple)
        self.assertIsNone(x)
        self.assertTrue(has(e2, "settings.max_target_r: a simple_rules core sets this in its simple block"))
        ai = {"name": "a1", "model": "ai_trader", "settings": {"max_loss_r": 1, "entry_types_off": ["sip_plan"]}}
        x, e3 = self.load(ai)   # may be set on an AI core; never applied to it (executor)
        self.assertEqual(e3, [])

    def test_borrow_check_settings(self):
        d, _ = self.load(base())
        self.assertEqual((d.trade.shortable_check_since, d.trade.allow_locate_shorts, d.trade.borrow_list_warn_after),
                         ("2026-12-25 04:00", False, 270))
        j = base()
        j["settings"] = {"shortable_check_since": "", "allow_locate_shorts": True, "borrow_list_warn_after": "05:00"}
        c, e = self.load(j)
        self.assertEqual(e, [])
        self.assertEqual((c.trade.shortable_check_since, c.trade.allow_locate_shorts, c.trade.borrow_list_warn_after),
                         ("", True, 300))
        for k, v in (("shortable_check_since", "2026-12-25"), ("shortable_check_since", 1), ("allow_locate_shorts", 1)):
            b = base()
            b["settings"][k] = v
            x, ee = self.load(b)
            self.assertIsNone(x)
            self.assertTrue(has(ee, "settings." + k + ":"), (k, v, ee))


if __name__ == "__main__":
    unittest.main()
