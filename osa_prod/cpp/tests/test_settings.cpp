// SPDX-License-Identifier: GPL-3.0-or-later
// The settings loader: unknown keys, wrong kinds, out-of-range values and credentials are refused; a refused
// file leaves the config untouched; the live ceilings cap paper / live.
#include "settings.h"
#include "test_main.h"

using namespace osa;

static J base() {
  return J{{"name", "t1"}, {"run_mode", "virtual"}, {"model", "sip_rules"}, {"settings", J::object()}};
}

static bool has(const std::vector<std::string> &errs, const std::string &w) {
  for(const auto &e : errs)
    if(e.find(w) != std::string::npos) return true;
  return false;
}

TEST(good_minimal_file_loads_with_defaults) {
  CoreConfig c;
  std::vector<std::string> e;
  CHECK(load_core_config(base(), c, e));
  CHECK_EQ(c.name, std::string("t1"));
  CHECK_EQ(c.trade.max_open_positions, 3);
  CHECK_EQ(c.trade.flatten_at, 955);
}

TEST(unknown_key_refused) {
  J j = base();
  j["settings"]["max_risk_per_trad"] = 100;   // a typo
  CoreConfig c;
  c.name = "untouched";
  std::vector<std::string> e;
  CHECK(!load_core_config(j, c, e));
  CHECK(has(e, "settings.max_risk_per_trad: unknown setting"));
  CHECK_EQ(c.name, std::string("untouched"));
  J top = base();
  top["colour"] = "red";
  CHECK(!load_core_config(top, c, e));
  CHECK(has(e, "colour: unknown key"));
}

TEST(out_of_range_and_wrong_kind_refused) {
  J j = base();
  j["settings"]["max_open_positions"] = 0;
  j["settings"]["max_risk_per_trade"] = "250";
  j["settings"]["entry_end"] = "25:00";
  j["settings"]["missed_entry"] = "maybe";
  CoreConfig c;
  std::vector<std::string> e;
  CHECK(!load_core_config(j, c, e));
  CHECK(has(e, "max_open_positions: must be between 1 and 100"));
  CHECK(has(e, "max_risk_per_trade: must be a number"));
  CHECK(has(e, "entry_end: must be \"HH:MM\""));
  CHECK(has(e, "missed_entry: must be one of half|refuse"));
}

// D20: scaling in is removed; an old core file with add_enabled says why it is refused
TEST(add_enabled_is_removed) {
  J j = base();
  j["settings"]["add_enabled"] = false;
  CoreConfig c;
  std::vector<std::string> e;
  CHECK(!load_core_config(j, c, e));
  CHECK(has(e, "add_enabled: removed: one entry per position (no adding, no scaling in, no averaging down; CHANGELOG D20)"));
}

TEST(cross_field_checks) {
  J j = base();
  j["settings"]["min_price"] = 10;
  j["settings"]["max_price"] = 5;
  j["settings"]["entry_end"] = "16:30";
  CoreConfig c;
  std::vector<std::string> e;
  CHECK(!load_core_config(j, c, e));
  CHECK(has(e, "min_price must be under max_price"));
  CHECK(has(e, "entry_end must not be after flatten_at"));
}

TEST(credentials_refused_anywhere) {
  J j = base();
  j["ai_api_key"] = "sk-123";
  CoreConfig c;
  std::vector<std::string> e;
  CHECK(!load_core_config(j, c, e));
  CHECK(has(e, "ai_api_key: credentials never go in core.json"));
  J k = J{{"name", "t2"}, {"model", "ai_trader"}, {"ai", {{"token", "x"}}}};
  CHECK(!load_core_config(k, c, e));
  CHECK(has(e, "ai.token: credentials never go in core.json"));
}

TEST(paper_and_live_need_a_broker_account) {
  // PROD itself (live_limits, promotion, the owner's switch) is checked by the core host: test_live.cpp
  J j = base();
  j["run_mode"] = "live";
  CoreConfig c;
  std::vector<std::string> e;
  CHECK(!load_core_config(j, c, e));
  CHECK(has(e, "broker: a paper / live core names its broker account"));
  j["broker"] = "alpaca";
  CHECK(load_core_config(j, c, e));
  CHECK(c.run_mode == RunMode::Live);
  CHECK_EQ(c.trade.max_position_dollars, 2500.0);   // the build's own ceilings apply to every paper / live core
}

TEST(live_ceilings_cap) {
  TradeSettings t;
  t.max_position_dollars = 25000;
  t.max_risk_per_trade = 25000;
  t.max_daily_loss = 25000;
  t.max_open_positions = 10;
  apply_live_ceilings(t);
  CHECK_EQ(t.max_position_dollars, 2500.0);
  CHECK_EQ(t.max_risk_per_trade, 100.0);
  CHECK_EQ(t.max_daily_loss, 500.0);
  CHECK_EQ(t.max_open_positions, 3);
}

TEST(ai_block_only_for_ai_core) {
  J j = base();
  j["ai"] = J{{"backend", "stub"}};
  CoreConfig c;
  std::vector<std::string> e;
  CHECK(!load_core_config(j, c, e));
  CHECK(has(e, "only an ai_trader or hold_ai core has an ai block"));
  J a = J{{"name", "ai1"}, {"model", "ai_trader"}, {"ai", {{"backend", "live"}, {"every_min", 0}}}};
  CHECK(!load_core_config(a, c, e));
  CHECK(has(e, "ai.every_min: must be between 1 and 240"));
}

// A85: the api backend (cpp/src/cores/api_model.h) loads on an ai_trader core with both token prices (the daily
// cost cap counts its cost from them); without a price, on a hold_ai core, or with a model name that is not a plain
// a-z 0-9 . - name (it goes in the request) it is refused
TEST(ai_api_backend_needs_prices_and_a_day_core) {
  CoreConfig c;
  std::vector<std::string> e;
  J ok = J{{"name", "g1"}, {"model", "ai_trader"}, {"enabled", false},
           {"ai", {{"backend", "api"}, {"model", "example-model"}, {"price_in_usd_per_mtok", 0.3}, {"price_out_usd_per_mtok", 2.5}}}};
  CHECK(load_core_config(ok, c, e));
  CHECK(c.ai.backend == AiBackend::Api);
  CHECK_EQ(c.ai.price_out_usd_per_mtok, 2.5);
  J noprice = ok;
  noprice["ai"].erase("price_out_usd_per_mtok");
  CHECK(!load_core_config(noprice, c, e));
  CHECK(has(e, "backend api needs price_in_usd_per_mtok and price_out_usd_per_mtok over 0"));
  J hold = J{{"name", "g2"}, {"model", "hold_ai"}, {"hold", J::object()},
             {"ai", {{"backend", "api"}, {"price_in_usd_per_mtok", 0.3}, {"price_out_usd_per_mtok", 2.5}, {"model", "example-model"}}}};
  CHECK(!load_core_config(hold, c, e));
  CHECK(has(e, "backend api is for an ai_trader core only"));
  J path = ok;
  path["ai"]["model"] = "example/../x?y";
  CHECK(!load_core_config(path, c, e));
  CHECK(has(e, "an api model name is a-z, 0-9, . and - only"));
  J key = ok;
  key["ai"]["api_key"] = "x";   // a key never goes in core.json
  CHECK(!load_core_config(key, c, e));
  CHECK(has(e, "credentials never go in core.json"));
}

// A21 / A22: the core's declared regime (bull|bear|neutral|any, default any), the dev guard mode (shadow by default)
// and auto_pause_after_red_weeks (0..52, 0 = off) are typed top-level keys
TEST(regime_and_auto_pause_keys_are_validated) {
  CoreConfig c;
  std::vector<std::string> e;
  CHECK(load_core_config(base(), c, e));
  CHECK_EQ(c.regime, std::string("any"));
  CHECK_EQ(c.regime_filter, std::string("shadow"));
  CHECK_EQ(c.auto_pause_after_red_weeks, -1);   // not set: the default rule (report/gate.h auto_pause_rule)
  J j = base();
  j["regime"] = "bull";
  j["regime_filter"] = "enforce";
  j["auto_pause_after_red_weeks"] = 2;
  CHECK(load_core_config(j, c, e));
  CHECK_EQ(c.regime, std::string("bull"));
  CHECK_EQ(c.regime_filter, std::string("enforce"));
  CHECK_EQ(c.auto_pause_after_red_weeks, 2);
  for(const J &bad : {J("sideways"), J(1), J("Bull")}) {
    J b = base();
    b["regime"] = bad;
    CoreConfig keep;
    keep.name = "untouched";
    CHECK(!load_core_config(b, keep, e));
    CHECK(has(e, "regime: must be one of bull|bear|neutral|any"));
    CHECK_EQ(keep.name, std::string("untouched"));
  }
  J f = base();
  f["regime_filter"] = "off";
  CHECK(!load_core_config(f, c, e));
  CHECK(has(e, "regime_filter: must be one of shadow|enforce"));
  for(const J &bad : {J(-1), J(53), J(1.5), J("2")}) {
    J b = base();
    b["auto_pause_after_red_weeks"] = bad;
    CHECK(!load_core_config(b, c, e));
    CHECK(has(e, "auto_pause_after_red_weeks:"));
  }
}

// The ported the old OSA core switches (CHANGELOG A55): the old OSA's value forms load; off by default; bad forms refused
TEST(ported_core_switches_load_and_refuse) {
  CoreConfig d;
  std::vector<std::string> e;
  CHECK(load_core_config(base(), d, e));
  CHECK(d.trade.price_qty_tiers.empty());
  CHECK(d.trade.stop_tiers.empty());
  CHECK(d.trade.target_mode.empty());
  CHECK(!d.trade.confirm_entry);
  CHECK_EQ(d.trade.big_day_gain_pct, 0.0);
  CHECK_EQ(d.trade.sub1_min_dollar_volume, 0.0);
  CHECK_EQ(d.trade.max_limit_drift_pct, 0.0);
  CHECK(d.trade.trend_bear_frames == 0 && d.trade.vwap_max_over_pct == 0 && d.trade.toxicity_limit == 0);   // A489
  CHECK(d.trade.etf_allow.empty() && d.trade.etf_deny.empty());
  J j = base();
  j["settings"] = J{{"price_qty_tiers", "100:10,20:50,5:100,0:500"}, {"stop_tiers", "3,7,10"}, {"target_mode", "realistic"},
                    {"confirm_entry", "on"}, {"confirm_until", "15:00"}, {"big_day_gain_pct", 100},
                    {"big_day_gain_pullback_pct", 20}, {"sub1_min_dollar_volume", 250000}, {"max_limit_drift_pct", 5}};
  CoreConfig c;
  CHECK(load_core_config(j, c, e));
  CHECK_EQ(c.trade.price_qty_tiers.size(), size_t(4));
  CHECK_EQ(c.trade.price_qty_tiers[1].first, 20.0);
  CHECK_EQ(c.trade.price_qty_tiers[1].second, 50LL);
  CHECK_EQ(c.trade.stop_tiers.size(), size_t(3));
  CHECK_EQ(c.trade.target_mode, std::string("realistic"));
  CHECK(c.trade.confirm_entry);
  CHECK_EQ(c.trade.confirm_until, 900);
  CHECK_EQ(c.trade.big_day_gain_pct, 100.0);
  CHECK_EQ(c.trade.max_limit_drift_pct, 5.0);
  j["settings"]["target_mode"] = "plan";   // the old OSA's other "off" spelling
  CHECK(load_core_config(j, c, e));
  CHECK(c.trade.target_mode.empty());
  for(auto kv : std::vector<std::pair<std::string, J>>{{"price_qty_tiers", "100-10"}, {"price_qty_tiers", "5:x"},
                                                        {"price_qty_tiers", 5}, {"stop_tiers", "3,0"}, {"stop_tiers", "3,,7"},
                                                        {"target_mode", "cone"}, {"confirm_entry", "only"},
                                                        {"confirm_entry", true}, {"max_limit_drift_pct", -1},
                                                        {"big_day_gain_pullback_pct", 101}}) {
    J b = base();
    b["settings"][kv.first] = kv.second;
    CoreConfig x;
    x.name = "untouched";
    CHECK(!load_core_config(b, x, e));
    CHECK(has(e, "settings." + kv.first));
    CHECK_EQ(x.name, std::string("untouched"));
  }
}

// D35 / A44: the macro pause and the options lean filter are typed per-core settings, both off by default
TEST(macro_pause_and_options_lean_filter_settings) {
  CoreConfig c;
  std::vector<std::string> e;
  CHECK(load_core_config(base(), c, e));
  CHECK(!c.trade.pause_on_major_event);
  CHECK(!c.trade.options_lean_filter);
  CHECK_EQ(c.trade.pause_window_min, 15);
  J j = base();
  j["settings"]["pause_window_min"] = 30;
  j["settings"]["pause_on_major_event"] = true;
  j["settings"]["options_lean_filter"] = true;
  CHECK(load_core_config(j, c, e));
  CHECK(c.trade.pause_on_major_event);
  CHECK(c.trade.options_lean_filter);
  CHECK_EQ(c.trade.pause_window_min, 30);
  for(J bad : {J(0), J(121), J(-5), J(15.5), J("15")}) {
    J k = base();
    k["settings"]["pause_window_min"] = bad;
    CoreConfig u;
    CHECK(!load_core_config(k, u, e));
    CHECK(has(e, "settings.pause_window_min: must be"));
  }
  J edge = base();
  CoreConfig ec;
  edge["settings"]["pause_window_min"] = 120;
  CHECK(load_core_config(edge, ec, e));
  edge["settings"]["pause_window_min"] = 1;
  CHECK(load_core_config(edge, ec, e));
  CHECK_EQ(ec.trade.pause_window_min, 1);
  CHECK(trade_settings_json(c.trade)["pause_on_major_event"] == true);
  for(J bad : {J("yes"), J(1), J(nullptr)}) {
    J k = base();
    k["settings"]["pause_on_major_event"] = bad;
    k["settings"]["options_lean_filter"] = bad;
    CoreConfig u;
    CHECK(!load_core_config(k, u, e));
    CHECK(has(e, "settings.pause_on_major_event: must be true or false"));
    CHECK(has(e, "settings.options_lean_filter: must be true or false"));
  }
  // the lean is a trade_memory lookup key too
  J m = base();
  m["memory"] = J{{"keys", J::array({"setup", "options_lean"})}};
  CHECK(load_core_config(m, c, e));
  CHECK(c.memory.keys.size() == 2 && c.memory.keys[1] == "options_lean");
}

// The extended-hours exit (core.json "ext_exit", read by the PROD venue): the old OSA's ext_flatten_* defaults when
// absent; typed and ranged; refused on a hold core
TEST(ext_exit_block_loads_and_refuses) {
  CoreConfig c;
  std::vector<std::string> e;
  CHECK(load_core_config(base(), c, e));
  CHECK(c.ext_exit.reprice);
  CHECK_EQ(c.ext_exit.slippage_pct, 2.0);
  CHECK_EQ(c.ext_exit.band_pct, 10.0);
  CHECK_EQ(c.ext_exit.ladder_sec, 30);
  CHECK(c.ext_exit.ladder_pct == std::vector<double>({0, 1, 2, 3}));
  CHECK_EQ(c.ext_exit.final_pct, 3.0);
  CHECK_EQ(c.ext_exit.final_cents, 0.05);
  CHECK_EQ(c.ext_exit.final_lead_sec, 90);
  J j = base();
  j["ext_exit"] = J{{"slippage_pct", 1.5}, {"ladder_pct", J::array({0, 0.5, 1})}, {"ladder_sec", 60}, {"reprice", false}};
  CHECK(load_core_config(j, c, e));
  CHECK_EQ(c.ext_exit.slippage_pct, 1.5);
  CHECK(c.ext_exit.ladder_pct == std::vector<double>({0, 0.5, 1}));
  CHECK_EQ(c.ext_exit.ladder_sec, 60);
  CHECK(!c.ext_exit.reprice);
  CHECK(ext_exit_settings_json(c.ext_exit)["ladder_pct"].size() == 3);
  for(J bad : {J{{"slippage_pct", 25}}, J{{"band_pct", 0}}, J{{"ladder_sec", 5}}, J{{"ladder_pct", J::array({2, 1})}},
               J{{"ladder_pct", J::array()}}, J{{"ladder_pct", "0,1"}}, J{{"final_cents", 2}}, J{{"final_lead_sec", 601}},
               J{{"reprice", "yes"}}, J{{"bid", 1}}}) {
    J k = base();
    k["ext_exit"] = bad;
    CoreConfig u;
    CHECK(!load_core_config(k, u, e));
    CHECK(has(e, "ext_exit."));
  }
  J h = J{{"name", "h1"}, {"model", "tam_rules"}, {"hold", J::object()}, {"ext_exit", J::object()}};
  CHECK(!load_core_config(h, c, e));
  CHECK(has(e, "ext_exit: a hold core"));
}

TEST_MAIN()

// A214: the thin-stock settings: quote exits and the liquidity floor on by default, their ranges, the cross check
TEST(thin_stock_settings) {
  CoreConfig c;
  std::vector<std::string> e;
  CHECK(load_core_config(base(), c, e));
  CHECK(c.trade.quote_exits);
  CHECK_EQ(c.trade.quote_max_age_sec, 120);
  CHECK(c.trade.liquidity_floor);
  CHECK_EQ(c.trade.liquidity_window_min, 30);
  CHECK_EQ(c.trade.liquidity_min_bars, 15);
  CHECK_EQ(c.trade.liquidity_min_dollars, 10000.0);
  J j = base();
  j["settings"]["quote_exits"] = false;
  j["settings"]["liquidity_floor"] = false;
  j["settings"]["quote_max_age_sec"] = 60;
  j["settings"]["liquidity_window_min"] = 20;
  j["settings"]["liquidity_min_bars"] = 20;
  j["settings"]["liquidity_min_dollars"] = 0;
  CHECK(load_core_config(j, c, e));
  CHECK(!c.trade.quote_exits);
  CHECK(!c.trade.liquidity_floor);
  CHECK_EQ(c.trade.quote_max_age_sec, 60);
  CHECK_EQ(c.trade.liquidity_min_bars, 20);
  for(auto kv : std::vector<std::pair<std::string, J>>{{"quote_max_age_sec", J(4)}, {"quote_max_age_sec", J(901)},
                                                      {"liquidity_window_min", J(4)}, {"liquidity_min_bars", J(-1)},
                                                      {"liquidity_min_dollars", J(-1)}, {"quote_exits", J("on")}}) {
    J k = base();
    k["settings"][kv.first] = kv.second;
    CoreConfig u;
    CHECK(!load_core_config(k, u, e));
    CHECK(has(e, "settings." + kv.first + ": must be"));
  }
  J over = base();
  over["settings"]["liquidity_min_bars"] = 31;
  CoreConfig u;
  CHECK(!load_core_config(over, u, e));
  CHECK(has(e, "liquidity_min_bars must not be over liquidity_window_min"));
}

// The manual switches (docs/manual_switches.md): off by default, typed and range-checked like their neighbours
TEST(manual_switches_load_and_refuse) {
  CoreConfig d;
  std::vector<std::string> e;
  CHECK(load_core_config(base(), d, e));
  CHECK(d.trade.entry_types_off.empty());
  CHECK(!d.trade.momentum_fade_block);
  CHECK_EQ(d.trade.max_target_r, 0.0);
  CHECK_EQ(d.trade.max_loss_r, 0.0);
  J j = base();
  j["settings"] = J{{"entry_types_off", {"confirm_break", "sip_plan", "sip_plan"}}, {"max_target_r", 3}, {"max_loss_r", 1}};
  CoreConfig c;
  CHECK(load_core_config(j, c, e));
  CHECK(c.trade.entry_types_off == (std::vector<std::string>{"confirm_break", "sip_plan"}));   // a repeat once
  CHECK_EQ(c.trade.max_target_r, 3.0);
  CHECK_EQ(c.trade.max_loss_r, 1.0);
  j["settings"]["entry_types_off"] = J::array();   // empty: off
  CHECK(load_core_config(j, c, e));
  CHECK(c.trade.entry_types_off.empty());
  for(auto kv : std::vector<std::pair<std::string, J>>{{"entry_types_off", J("sip_plan")}, {"entry_types_off", J::array({"runner_pullback"})},
                                                      {"entry_types_off", J::array({"manual"})}, {"entry_types_off", J::array({"ai"})},
                                                      {"max_target_r", J(-1)}, {"max_target_r", J(101)}, {"max_target_r", J(0.2)},
                                                      {"max_loss_r", J(21)}, {"max_loss_r", J(0.1)}, {"max_loss_r", J("1")}}) {
    J b = base();
    b["settings"][kv.first] = kv.second;
    CoreConfig x;
    x.name = "untouched";
    std::vector<std::string> ee;
    CHECK(!load_core_config(b, x, ee));
    CHECK(has(ee, "settings." + kv.first + ":") || has(ee, "settings: " + kv.first + " must be 0 (off) or at least 0.5"));
    CHECK_EQ(x.name, std::string("untouched"));
  }
  J rr = base();   // a target cap under the reward / risk floor would refuse every entry
  rr["settings"] = J{{"max_target_r", 2}, {"min_entry_reward_risk", 2.5}};
  std::vector<std::string> e1;
  CHECK(!load_core_config(rr, c, e1));
  CHECK(has(e1, "settings: max_target_r under min_entry_reward_risk"));
  J simple = J{{"name", "s1"}, {"model", "simple_rules"}, {"settings", {{"max_target_r", 2}}}};   // the simple block owns it
  std::vector<std::string> e2;
  CHECK(!load_core_config(simple, c, e2));
  CHECK(has(e2, "settings.max_target_r: a simple_rules core sets this in its simple block"));
  J ai = J{{"name", "a1"}, {"model", "ai_trader"}, {"settings", {{"max_loss_r", 1}, {"entry_types_off", J::array({"sip_plan"})}}}};
  std::vector<std::string> e3;
  CHECK(load_core_config(ai, c, e3));   // may be set on an AI core; never applied to it (executor)
}
