// SPDX-License-Identifier: GPL-3.0-or-later
#include "settings.h"

#include <algorithm>
#include <cctype>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <functional>
#include <limits>

#include "calendar.h"
#include "tech_names.h"

namespace osa {

const char *run_mode_name(RunMode m) {
  switch(m) {
    case RunMode::Paper: return "paper";
    case RunMode::Live: return "live";
    default: return "virtual";
  }
}

const char *model_name(ModelType m) {
  switch(m) {
    case ModelType::AiTrader: return "ai_trader";
    case ModelType::TamRules: return "tam_rules";
    case ModelType::FamRules: return "fam_rules";
    case ModelType::SimpleRules: return "simple_rules";
    case ModelType::HoldAi: return "hold_ai";
    case ModelType::EdgeRules: return "edge_rules";
    default: return "sip_rules";
  }
}

namespace {

std::string lower(std::string s) {
  std::transform(s.begin(), s.end(), s.begin(), [](unsigned char c) { return static_cast<char>(std::tolower(c)); });
  return s;
}

// A key that names a credential: never allowed in a core file (keys live in the encrypted key store)
bool credential_key(const std::string &k) {
  std::string s = lower(k);
  for(const char *w : {"secret", "token", "password", "passwd", "api_key", "apikey", "private_key", "credential"})
    if(s.find(w) != std::string::npos) return true;
  return s.size() > 4 && s.compare(s.size() - 4, 4, "_key") == 0;
}

void scan_credentials(const J &j, const std::string &path, std::vector<std::string> &errors) {
  if(!j.is_object()) return;
  for(auto it = j.begin(); it != j.end(); ++it) {
    std::string p = path.empty() ? it.key() : path + "." + it.key();
    if(credential_key(it.key())) errors.push_back(p + ": credentials never go in core.json");
    scan_credentials(it.value(), p, errors);
  }
}

template <class T>
struct Field {
  const char *name;
  std::function<std::string(const J &, T &)> set;   // "" when applied, else why not
};

std::function<std::string(const J &, double &)> num(double lo, double hi) {
  return [lo, hi](const J &v, double &out) -> std::string {
    if(!v.is_number()) return "must be a number";
    double d = v.get<double>();
    if(!std::isfinite(d) || d < lo || d > hi) return "must be between " + J(lo).dump() + " and " + J(hi).dump();
    out = d;
    return "";
  };
}

template <class I>
std::function<std::string(const J &, I &)> integer(long long lo, long long hi) {
  return [lo, hi](const J &v, I &out) -> std::string {
    if(!v.is_number_integer()) return "must be a whole number";
    long long d = v.get<long long>();
    if(d < lo || d > hi) return "must be between " + std::to_string(lo) + " and " + std::to_string(hi);
    out = static_cast<I>(d);
    return "";
  };
}

std::string boolean(const J &v, bool &out) {
  if(!v.is_boolean()) return "must be true or false";
  out = v.get<bool>();
  return "";
}

}  // namespace (reopened below)

Ts et_stamp(const std::string &s) {
  cal::Date d;
  int hh = -1, mm = -1;
  char end = 0;
  if(s.size() != 16 || s[10] != ' ' || !cal::parse_date(s.substr(0, 10), d) ||
     std::sscanf(s.c_str() + 11, "%2d:%2d%c", &hh, &mm, &end) != 2 || hh < 0 || hh > 23 || mm < 0 || mm > 59)
    return 0;
  return cal::from_et(d, hh * 60 + mm);
}

namespace {

std::string time_of_day(const J &v, int &out) {
  if(!v.is_string()) return "must be \"HH:MM\"";
  int m = cal::parse_hhmm(v.get<std::string>());
  if(m < 0) return "must be \"HH:MM\"";
  out = m;
  return "";
}

template <class E>
std::function<std::string(const J &, E &)> choice(std::vector<std::pair<const char *, E>> opts) {
  return [opts](const J &v, E &out) -> std::string {
    std::string all;
    for(auto &o : opts) all += std::string(all.empty() ? "" : "|") + o.first;
    if(!v.is_string()) return "must be one of " + all;
    for(auto &o : opts)
      if(v.get<std::string>() == o.first) {
        out = o.second;
        return "";
      }
    return "must be one of " + all;
  };
}

// price_qty_tiers "PRICE:QTY,..." (the old OSA planner.h share_limit): PRICE >= 0, QTY a whole number >= 0; "" = off
static std::string parse_price_qty_tiers(const J &v, std::vector<std::pair<double, long long>> &out) {
  const char *bad = "must be \"PRICE:QTY,...\" (e.g. \"100:10,20:50,5:100,0:500\") or \"\"";
  if(!v.is_string() || v.get<std::string>().size() > 400) return bad;
  std::vector<std::pair<double, long long>> r;
  std::string s = v.get<std::string>();
  for(size_t a = 0, b; a < s.size(); a = b + 1) {
    b = s.find(',', a);
    if(b == std::string::npos) b = s.size();
    std::string part = s.substr(a, b - a);
    size_t c = part.find(':');
    if(c == std::string::npos) return bad;
    char *e1 = nullptr, *e2 = nullptr;
    std::string ps = part.substr(0, c), qs = part.substr(c + 1);
    double p = std::strtod(ps.c_str(), &e1);
    long long q = std::strtoll(qs.c_str(), &e2, 10);
    if(ps.empty() || qs.empty() || *e1 || *e2 || !std::isfinite(p) || p < 0 || p > 1000000 || q < 0 || q > 100000000) return bad;
    r.push_back({p, q});
  }
  out = r;
  return "";
}
// stop_tiers "3,7,10" (the old OSA trader_enter.inc stop_tier): stop percents over 0 and up to 50; "" = off
static std::string parse_stop_tiers(const J &v, std::vector<double> &out) {
  const char *bad = "must be a comma list of stop percents (e.g. \"3,7,10\"), each over 0 and up to 50, or \"\"";
  if(!v.is_string() || v.get<std::string>().size() > 100) return bad;
  std::vector<double> r;
  std::string s = v.get<std::string>();
  for(size_t a = 0, b; a < s.size(); a = b + 1) {
    b = s.find(',', a);
    if(b == std::string::npos) b = s.size();
    std::string part = s.substr(a, b - a);
    char *e = nullptr;
    double x = std::strtod(part.c_str(), &e);
    if(part.empty() || *e || !std::isfinite(x) || x <= 0 || x > 50) return bad;
    r.push_back(x);
  }
  if(r.size() > 10) return bad;
  out = r;
  return "";
}

static std::string ticker_list(const J &v, std::vector<std::string> &to) {
  if(!v.is_array() || v.size() > 1000) return "must be a list of tickers";
  std::vector<std::string> out;
  for(const J &x : v) {
    if(!x.is_string() || x.get<std::string>().empty() || x.get<std::string>().size() > 12) return "must be a list of tickers";
    std::string up = x.get<std::string>();
    for(char &c : up) c = static_cast<char>(std::toupper(static_cast<unsigned char>(c)));
    out.push_back(up);
  }
  to = out;
  return "";
}

#define F_NUM(k, lo, hi) {#k, [](const J &v, TradeSettings &t) { return num(lo, hi)(v, t.k); }}
#define F_INT(k, lo, hi) {#k, [](const J &v, TradeSettings &t) { return integer<decltype(t.k)>(lo, hi)(v, t.k); }}
#define F_BOOL(k) {#k, [](const J &v, TradeSettings &t) { return boolean(v, t.k); }}
#define F_TIME(k) {#k, [](const J &v, TradeSettings &t) { return time_of_day(v, t.k); }}

const std::vector<Field<TradeSettings>> &trade_fields() {
  static const std::vector<Field<TradeSettings>> f = {
      F_NUM(virtual_cash, 1000, 10000000),
      F_NUM(max_position_dollars, 1, 10000000),
      F_NUM(max_risk_per_trade, 1, 1000000),
      F_NUM(max_daily_loss, 1, 10000000),
      F_NUM(max_total_exposure, 1, 100000000),
      F_INT(max_open_positions, 1, 100),
      F_INT(max_trades_per_day, 0, 10000),
      F_INT(max_losses_per_day, 0, 1000),
      F_INT(max_shares, 1, 100000000),
      F_NUM(min_price, 0, 100000),           // 0: no floor
      F_NUM(max_price, 0, 10000000),          // 0: no ceiling
      F_NUM(min_day_trade_score, 0, 100),
      F_NUM(min_entry_reward_risk, 0, 50),
      F_NUM(min_stop_pct, 0, 50),
      F_NUM(max_stop_pct, 0, 100),
      F_TIME(regular_entry_not_before),
      F_TIME(entry_end),
      F_TIME(flatten_at),
      F_BOOL(extended_hours),
      F_TIME(pre_entry_not_before),
      F_TIME(pre_entry_end),
      F_TIME(post_entry_end),
      F_TIME(post_flatten_at),
      F_TIME(pre_list_carry_until),
      F_INT(entry_ttl_min, 0, 1440),
      F_NUM(entry_ttl_away_pct, 0, 100),
      F_INT(entry_ttl_hard_min, 0, 1440),
      {"missed_entry", [](const J &v, TradeSettings &t) {
         return choice<MissedEntry>({{"half", MissedEntry::Half}, {"refuse", MissedEntry::Refuse}, {"full", MissedEntry::Full}})(
             v, t.missed_entry);
       }},
      // removed (D20): rules cores take one entry per position; the key is refused so an old core file says why
      {"add_enabled", [](const J &, TradeSettings &) -> std::string {
         return "removed: one entry per position (no adding, no scaling in, no averaging down; CHANGELOG D20)";
       }},
      F_BOOL(no_reentry_after_stop),
      F_NUM(split_min_reward_risk, 0, 1000),
      F_BOOL(exit_trail),
      F_NUM(trail_activate_r, 0.1, 50),
      F_NUM(trail_stop_r, 0, 50),
      F_INT(trail_closes, 1, 100),
      F_NUM(breakeven_at_r, 0, 50),
      // short sales
      {"plan_side", [](const J &v, TradeSettings &t) -> std::string {
         if(!v.is_string() || (v.get<std::string>() != "long" && v.get<std::string>() != "short")) return "must be one of long|short";
         t.plan_side = v.get<std::string>();
         return "";
       }},
      F_BOOL(allow_short),
      F_INT(short_max_positions, 1, 100),
      F_NUM(short_min_score, 0, 100),
      F_NUM(short_size_factor, 0.01, 10),
      F_NUM(short_margin_pct, 100, 500),
      {"hard_to_borrow", [](const J &v, TradeSettings &t) { return ticker_list(v, t.hard_to_borrow); }},
      {"etf_deny", [](const J &v, TradeSettings &t) { return ticker_list(v, t.etf_deny); }},   // A489
      {"etf_allow", [](const J &v, TradeSettings &t) { return ticker_list(v, t.etf_allow); }},
      F_INT(trend_bear_frames, 0, 4),
      F_NUM(vwap_max_over_pct, 0, 1000),
      F_NUM(toxicity_limit, 0, 100),
      F_INT(tech_entry_choice, 0, 5),   // the technical entry checks (cores/tech_checks.h)
      F_BOOL(tech_entry_news),
      F_NUM(tech_entry_news_max_age_hours, 0, 72),
      {"tech_checks", [](const J &v, TradeSettings &t) -> std::string {
         if(!v.is_array()) return "must be a list of check names";
         std::vector<std::string> out;
         for(const J &x : v) {
           if(!x.is_string() || !tech::valid_check_name(x.get<std::string>()))
             return "not a check name: " + x.dump() + " (docs/tech_checks.md)";
           out.push_back(x.get<std::string>());
         }
         t.tech_checks = out;
         return "";
       }},
      F_INT(tech_macd_fast, 1, 100),
      F_INT(tech_macd_slow, 2, 200),
      F_INT(tech_macd_signal, 1, 100),
      F_INT(tech_breakout_bars, 1, 20),
      F_NUM(tech_sar_step, 0.001, 0.5),
      F_NUM(tech_sar_max, 0.01, 1),
      F_INT(tech_vwap_bars, 1, 1000),
      F_INT(tech_stochrsi_rsi, 2, 100),
      F_INT(tech_stochrsi_stoch, 2, 100),
      F_INT(tech_stochrsi_k, 1, 20),
      F_INT(tech_stochrsi_d, 1, 20),
      F_NUM(tech_rsi_min, 0, 100),
      F_NUM(tech_rsi_max, 0, 100),
      F_NUM(tech_vol_mult, 0, 100),
      {"entry_price_mode", [](const J &v, TradeSettings &t) {
         return choice<std::string>({{"plan", "plan"}, {"last", "last"}})(v, t.entry_price_mode);
       }},
      F_NUM(entry_last_pad_pct, 0, 10),
      F_BOOL(halt_cancel),   // A493
      F_INT(halt_wait_min, 0, 1440),
      F_NUM(ext_min_stop_pct, 0, 50),
      F_NUM(ext_stop_atr_mult, 0, 10),
      F_NUM(ext_min_reward_risk, 0, 50),
      F_NUM(ext_gap_risk_pct, 0, 50),
      F_INT(max_positions_per_theme, 0, 100),
      F_BOOL(dynamic_positions),
      F_NUM(market_factor_neutral, 0, 1),
      F_NUM(market_factor_bearish, 0, 1),
      F_BOOL(short_trap),
      F_NUM(short_trap_target_r, 0.5, 10),
      F_BOOL(news_veto),
      F_INT(news_veto_hours, 1, 168),
      {"news_stale_policy", [](const J &v, TradeSettings &t) {
         return choice<NewsStalePolicy>({{"block", NewsStalePolicy::Block}, {"allow", NewsStalePolicy::Allow}})(v, t.news_stale_policy);
       }},
      // the old OSA core switches (D6, A55): the old OSA's spelling and value forms
      {"price_qty_tiers", [](const J &v, TradeSettings &t) { return parse_price_qty_tiers(v, t.price_qty_tiers); }},
      {"stop_tiers", [](const J &v, TradeSettings &t) { return parse_stop_tiers(v, t.stop_tiers); }},
      {"target_mode", [](const J &v, TradeSettings &t) -> std::string {
         if(!v.is_string() || (v != "" && v != "plan" && v != "realistic")) return "must be one of \"\"|plan|realistic";
         t.target_mode = v.get<std::string>() == "realistic" ? "realistic" : "";
         return "";
       }},
      {"confirm_entry", [](const J &v, TradeSettings &t) -> std::string {
         if(!v.is_string() || (v != "off" && v != "on")) return "must be one of off|on";
         t.confirm_entry = v == "on";
         return "";
       }},
      F_BOOL(confirm_vwap),
      F_NUM(confirm_min_run_pct, 0, 100),
      F_NUM(confirm_target_r, 0.5, 20),
      F_TIME(confirm_until),
      F_NUM(confirm_buy_pad_pct, 0, 5),
      F_NUM(confirm_stop_buffer_pct, 0, 20),
      F_NUM(big_day_gain_pct, 0, 10000),
      F_NUM(big_day_gain_pullback_pct, 0, 100),
      F_NUM(sub1_min_dollar_volume, 0, 1000000000),
      F_NUM(min_avg_dollar_volume_20d, 0, 1e12),
      F_NUM(max_order_pct_adv, 0, 100),
      {"adv20_source", [](const J &v, TradeSettings &t) {
         return choice<std::string>({{"feed_then_store", "feed_then_store"}, {"feed_only", "feed_only"}})(v, t.adv20_source);
       }},
      F_NUM(max_limit_drift_pct, 0, 1000),
      F_NUM(max_level_distance_pct, 0, 99),
      F_NUM(short_limit_band_pct, 0, 1000),
      F_BOOL(reenter_after_unfilled),
      F_BOOL(cancel_entries_at_cutoff_live),
      {"cancel_entries_at_cutoff_since", [](const J &v, TradeSettings &t) -> std::string {
         if(!v.is_string()) return "must be \"YYYY-MM-DD HH:MM\" or \"\"";
         const std::string s = v.get<std::string>();
         if(!s.empty() && et_stamp(s) <= 0) return "\"" + s + "\" is not YYYY-MM-DD HH:MM";
         t.cancel_entries_at_cutoff_since = s;
         return "";
       }},
      F_BOOL(allow_locate_shorts),
      F_TIME(borrow_list_warn_after),
      {"shortable_check_since", [](const J &v, TradeSettings &t) -> std::string {
         if(!v.is_string()) return "must be \"YYYY-MM-DD HH:MM\" or \"\"";
         const std::string s = v.get<std::string>();
         if(!s.empty() && et_stamp(s) <= 0) return "\"" + s + "\" is not YYYY-MM-DD HH:MM";
         t.shortable_check_since = s;
         return "";
       }},
      F_BOOL(refuse_mixed_direction),
      // the manual switches (docs/manual_switches.md): all off by default
      {"entry_types_off", [](const J &v, TradeSettings &t) -> std::string {
         std::string all;
         for(const std::string &n : entry_type_names()) all += (all.empty() ? "" : "|") + n;
         if(!v.is_array() || v.size() > entry_type_names().size()) return "must be a list of entry types (" + all + ")";
         std::vector<std::string> out;
         for(const J &x : v) {
           const auto &names = entry_type_names();
           if(!x.is_string() || std::find(names.begin(), names.end(), x.get<std::string>()) == names.end())
             return "not an entry type: " + x.dump() + " (" + all + ")";
           if(std::find(out.begin(), out.end(), x.get<std::string>()) == out.end()) out.push_back(x.get<std::string>());
         }
         t.entry_types_off = out;
         return "";
       }},
      F_BOOL(momentum_fade_block),
      F_NUM(momentum_fade_move_pct, 1, 1000),
      F_INT(momentum_fade_decline_bars, 1, 11),
      F_NUM(max_target_r, 0, 100),
      F_NUM(max_loss_r, 0, 20),
      F_BOOL(pause_on_major_event),
      F_INT(pause_window_min, 1, 120),
      F_BOOL(options_lean_filter),
      F_BOOL(quote_exits),   // A214
      F_INT(quote_max_age_sec, 5, 900),
      F_BOOL(liquidity_floor),
      F_BOOL(liquidity_floor_refuse),
      F_INT(liquidity_window_min, 5, 240),
      F_INT(liquidity_min_bars, 0, 240),
      F_NUM(liquidity_min_dollars, 0, 1000000000),
      {"level2_mode", [](const J &v, TradeSettings &t) -> std::string {   // Level 2 (docs/level2.md)
         if(!v.is_string() || (v != "off" && v != "shadow" && v != "enforce" && v != "require_buyers_strong"))
           return "must be one of off|shadow|enforce|require_buyers_strong";
         t.level2_mode = v.get<std::string>();
         return "";
       }},
      F_INT(level2_max_age_sec, 15, 900),
      F_NUM(level2_min_bid_ask_ratio, 1, 100),
  };
  return f;
}

bool valid_name(const std::string &n);

#define A_INT(k, lo, hi) {#k, [](const J &v, AiSettings &a) { return integer<int>(lo, hi)(v, a.k); }}
#define A_NUM(k, lo, hi) {#k, [](const J &v, AiSettings &a) { return num(lo, hi)(v, a.k); }}
#define A_TIME(k) {#k, [](const J &v, AiSettings &a) { return time_of_day(v, a.k); }}

const std::vector<Field<AiSettings>> &ai_fields() {
  static const std::vector<Field<AiSettings>> f = {
      {"backend", [](const J &v, AiSettings &a) {
         return choice<AiBackend>({{"live", AiBackend::Live}, {"api", AiBackend::Api}, {"recorded", AiBackend::Recorded}, {"stub", AiBackend::Stub}})(
             v, a.backend);
       }},
      {"model", [](const J &v, AiSettings &a) -> std::string {
         if(!v.is_string() || v.get<std::string>().size() > 80) return "must be a model name (\"\" = the tool's default)";
         a.model = v.get<std::string>();
         return "";
       }},
      A_INT(timeout_sec, 10, 3600),
      A_INT(every_min, 1, 240),
      A_INT(every_min_ext, 1, 240),
      A_INT(hold_every_min, 0, 390),
      {"hold_call_times", [](const J &v, AiSettings &a) -> std::string {
         if(!v.is_array() || v.size() > 40) return "must be a list of up to 40 times \"HH:MM\"";
         std::vector<int> out;
         for(const J &x : v) {
           int m = 0;
           const std::string bad = time_of_day(x, m);
           if(!bad.empty()) return bad;
           if(!out.empty() && m <= out.back()) return "must be in the order of the day";
           out.push_back(m);
         }
         a.hold_call_times = out;
         return "";
       }},
      A_INT(wake_gap_min, 0, 240),
      A_NUM(max_cost_usd_per_day, 0, 500),
      A_NUM(timeout_cost_usd, 0, 50),
      A_INT(entry_ttl_min, 1, 1440),
      A_NUM(marketable_pct, 0, 5),
      A_TIME(window_start),
      A_TIME(window_end),
      {"prompt_file", [](const J &v, AiSettings &a) -> std::string {
         if(!v.is_string() || v.get<std::string>().empty() || v.get<std::string>().find('/') != std::string::npos)
           return "must be a file name in cpp/prompts";
         a.prompt_file = v.get<std::string>();
         return "";
       }},
      {"prompt_note", [](const J &v, AiSettings &a) -> std::string {
         if(!v.is_string() || v.get<std::string>().size() > 1000) return "must be a text of at most 1000 characters";
         a.prompt_note = v.get<std::string>();
         return "";
       }},
      {"own_short_levels", [](const J &v, AiSettings &a) -> std::string {
         if(!v.is_boolean()) return "must be true or false";
         a.own_short_levels = v.get<bool>();
         return "";
       }},
      {"memory", [](const J &v, AiSettings &a) -> std::string {
         if(!v.is_boolean()) return "must be true or false";
         a.memory = v.get<bool>();
         return "";
       }},
      A_TIME(review_at),
      {"review_prompt_file", [](const J &v, AiSettings &a) -> std::string {
         if(!v.is_string() || v.get<std::string>().empty() || v.get<std::string>().find('/') != std::string::npos)
           return "must be a file name in cpp/prompts";
         a.review_prompt_file = v.get<std::string>();
         return "";
       }},
      A_NUM(price_in_usd_per_mtok, 0, 1000),
      A_NUM(price_out_usd_per_mtok, 0, 1000),
      A_INT(max_notes_kb, 1, 256),
      A_INT(max_setups_kb, 1, 256),
      A_INT(memory_trades_in_context, 0, 500),
      {"memory_share_from", [](const J &v, AiSettings &a) -> std::string {
         if(!v.is_array() || v.size() > 20) return "must be a list of up to 20 core names";
         std::vector<std::string> out;
         for(const J &x : v) {
           if(!x.is_string() || !valid_name(x.get<std::string>())) return "must be a list of core names (a-z, 0-9, _)";
           out.push_back(x.get<std::string>());
         }
         a.memory_share_from = out;
         return "";
       }},
  };
  return f;
}

#define H_NUM(k, lo, hi) {#k, [](const J &v, HoldSettings &h) { return num(lo, hi)(v, h.k); }}
#define H_INT(k, lo, hi) {#k, [](const J &v, HoldSettings &h) { return integer<int>(lo, hi)(v, h.k); }}

const std::vector<Field<HoldSettings>> &hold_fields() {
  static const std::vector<Field<HoldSettings>> f = {
      H_NUM(virtual_cash, 1000, 10000000),
      H_NUM(plan_dollars, 10, 10000000),
      H_INT(max_open_plans, 1, 200),
      H_NUM(max_exposure, 1, 100000000),
      H_NUM(min_price, 0, 100000),
      H_NUM(buy_pad_pct, 0, 20),
      H_NUM(sell_pad_pct, 0, 20),
      {"start_day", [](const J &v, HoldSettings &h) -> std::string {
         cal::Date d;
         if(!v.is_string() || (!v.get<std::string>().empty() && !cal::parse_date(v.get<std::string>(), d)))
           return "must be \"YYYY-MM-DD\" or \"\"";
         h.start_day = v.get<std::string>();
         return "";
       }},
      {"open_at", [](const J &v, HoldSettings &h) { return time_of_day(v, h.open_at); }},
      H_INT(close_delay_min, 1, 239),
      {"extended_hours", [](const J &v, HoldSettings &h) { return boolean(v, h.extended_hours); }},
      {"sell_on_drop", [](const J &v, HoldSettings &h) { return boolean(v, h.sell_on_drop); }},
      {"manual_buys", [](const J &v, HoldSettings &h) { return boolean(v, h.manual_buys); }},
      {"average_down", [](const J &v, HoldSettings &h) { return boolean(v, h.average_down); }},
      {"stop_rule", [](const J &v, HoldSettings &h) -> std::string {
         if(!v.is_string() || (v != "" && v != "plan" && v != "wider" && v != "disaster"))
           return "must be \"plan\", \"wider\", \"disaster\" or \"\" (the book's own)";
         h.stop_rule = v.get<std::string>();
         return "";
       }},
      H_NUM(stop_wider_mult, 1, 5),
      H_NUM(disaster_stop_pct, 5, 60),
      {"book", [](const J &v, HoldSettings &h) -> std::string {
         if(!v.is_string() || (v != "tam" && v != "fam" && v != "")) return "must be \"tam\", \"fam\" or \"\"";
         h.book = v.get<std::string>();
         return "";
       }},
  };
  return f;
}

#define M_INT(k, lo, hi) {#k, [](const J &v, MemorySettings &m) { return integer<int>(lo, hi)(v, m.k); }}
#define M_NUM(k, lo, hi) {#k, [](const J &v, MemorySettings &m) { return num(lo, hi)(v, m.k); }}

const std::vector<Field<MemorySettings>> &memory_fields() {
  static const std::vector<Field<MemorySettings>> f = {
      {"enabled", [](const J &v, MemorySettings &m) { return boolean(v, m.enabled); }},
      {"mode", [](const J &v, MemorySettings &m) {
         return choice<MemoryMode>({{"shadow", MemoryMode::Shadow}, {"enforce", MemoryMode::Enforce}})(v, m.mode);
       }},
      M_INT(lookback_days, 1, 3650),
      M_INT(min_samples, 1, 100000),
      M_NUM(min_win_rate, 0, 1),
      M_NUM(min_avg_r, -100, 100),
      {"action", [](const J &v, MemorySettings &m) {
         return choice<MemoryAction>({{"skip", MemoryAction::Skip}, {"half_size", MemoryAction::HalfSize}})(v, m.action);
       }},
      {"keys", [](const J &v, MemorySettings &m) -> std::string {
         const auto &names = memory_key_names();
         std::string all;
         for(const auto &n : names) all += (all.empty() ? "" : "|") + n;
         if(!v.is_array() || v.empty() || v.size() > names.size()) return "must be a list of 1 or more of " + all;
         std::vector<std::string> k;
         for(const J &x : v) {
           if(!x.is_string() || std::find(names.begin(), names.end(), x.get<std::string>()) == names.end())
             return "must be a list of 1 or more of " + all;
           if(std::find(k.begin(), k.end(), x.get<std::string>()) != k.end()) return "lists " + x.get<std::string>() + " twice";
           k.push_back(x.get<std::string>());
         }
         m.keys = k;
         return "";
       }},
  };
  return f;
}

#define L_NUM(k, lo, hi) {#k, [](const J &v, LiveCoreSettings &l) { return num(lo, hi)(v, l.k); }}
#define L_INT(k, lo, hi) {#k, [](const J &v, LiveCoreSettings &l) { return integer<int>(lo, hi)(v, l.k); }}

const std::vector<Field<LiveCoreSettings>> &live_fields() {
  static const std::vector<Field<LiveCoreSettings>> f = {
      L_NUM(max_drawdown_from_peak, 0, 10000000),
      L_INT(max_orders_per_minute, 0, 1000),
      L_INT(max_orders_per_day, 0, 100000),
  };
  return f;
}

#define X_NUM(k, lo, hi) {#k, [](const J &v, ExtExitSettings &x) { return num(lo, hi)(v, x.k); }}
#define X_INT(k, lo, hi) {#k, [](const J &v, ExtExitSettings &x) { return integer<int>(lo, hi)(v, x.k); }}

// the old OSA's ranges (cpp/osa_settings/settings_catalog_data.h ext_flatten_*); ladder_sec up to 600 (a osa_prod cycle is a
// minute)
const std::vector<Field<ExtExitSettings>> &ext_exit_fields() {
  static const std::vector<Field<ExtExitSettings>> f = {
      {"reprice", [](const J &v, ExtExitSettings &x) { return boolean(v, x.reprice); }},
      X_NUM(slippage_pct, 0, 20),
      X_NUM(band_pct, 1, 50),
      X_INT(ladder_sec, 10, 600),
      {"ladder_pct", [](const J &v, ExtExitSettings &x) -> std::string {
         const char *bad = "must be a list of 1 to 10 percents from 0 to 20, each at or over the one before";
         if(!v.is_array() || v.empty() || v.size() > 10) return bad;
         std::vector<double> r;
         for(const J &e : v) {
           if(!e.is_number()) return bad;
           double d = e.get<double>();
           if(!std::isfinite(d) || d < 0 || d > 20 || (!r.empty() && d < r.back())) return bad;
           r.push_back(d);
         }
         x.ladder_pct = r;
         return "";
       }},
      X_NUM(final_pct, 0, 20),
      X_NUM(final_cents, 0, 1),
      X_INT(final_lead_sec, 0, 600),
  };
  return f;
}

template <class T>
void apply_fields(const J &obj, const std::vector<Field<T>> &fields, const std::string &where, T &out,
                  std::vector<std::string> &errors) {
  if(!obj.is_object()) {
    errors.push_back(where + " must be an object");
    return;
  }
  for(auto it = obj.begin(); it != obj.end(); ++it) {
    auto f = std::find_if(fields.begin(), fields.end(), [&](const Field<T> &x) { return it.key() == x.name; });
    if(f == fields.end()) {
      errors.push_back(where + "." + it.key() + ": unknown setting");
      continue;
    }
    std::string why = f->set(it.value(), out);
    if(!why.empty()) errors.push_back(where + "." + it.key() + ": " + why);
  }
}

bool valid_name(const std::string &n) {
  if(n.empty() || n.size() > 40) return false;
  return std::all_of(n.begin(), n.end(), [](unsigned char c) { return std::islower(c) || std::isdigit(c) || c == '_'; });
}

}  // namespace

namespace {

#define S_NUM(k, lo, hi) {#k, [](const J &v, SimpleSettings &m) { return num(lo, hi)(v, m.k); }}
#define S_INT(k, lo, hi) {#k, [](const J &v, SimpleSettings &m) { return integer<int>(lo, hi)(v, m.k); }}

std::string regime_list(const J &v, std::vector<std::string> &out) {
  if(!v.is_array()) return "must be a list of bull, neutral, bear";
  std::vector<std::string> r;
  for(const J &x : v) {
    if(!x.is_string()) return "must be a list of bull, neutral, bear";
    std::string n = x.get<std::string>();
    if(n != "bull" && n != "neutral" && n != "bear") return "unknown regime \"" + n + "\" (bull, neutral, bear)";
    if(std::find(r.begin(), r.end(), n) == r.end()) r.push_back(n);
  }
  out = r;
  return "";
}

const std::vector<Field<SimpleSettings>> &simple_fields() {
  static const std::vector<Field<SimpleSettings>> f = {
      S_NUM(min_reward_risk, 0, 20),
      S_NUM(max_target_r, 0.5, 20),
      S_NUM(partial_r, 0.1, 20),
      S_NUM(min_price, 0, 100000),
      {"last_long_entry", [](const J &v, SimpleSettings &m) { return time_of_day(v, m.last_long_entry); }},
      S_INT(max_losses_per_day, 0, 1000),
      S_NUM(breakeven_r, 0, 20),
      {"flatten_at", [](const J &v, SimpleSettings &m) { return time_of_day(v, m.flatten_at); }},
      {"long_regimes", [](const J &v, SimpleSettings &m) { return regime_list(v, m.long_regimes); }},
      {"short_regimes", [](const J &v, SimpleSettings &m) { return regime_list(v, m.short_regimes); }},
      {"regime_mode", [](const J &v, SimpleSettings &m) {
         return choice<RegimeMode>({{"enforce", RegimeMode::Enforce}, {"shadow", RegimeMode::Shadow}})(v, m.regime_mode);
       }},
      S_INT(max_cores_per_ticker, 0, 100),
      {"short_levels", [](const J &v, SimpleSettings &m) {
         return choice<std::string>({{"plan", "plan"}, {"own", "own"}})(v, m.short_levels);
       }},
      S_NUM(stop_atr_mult, 0, 10),
      {"stop_over_day_high", [](const J &v, SimpleSettings &m) { return boolean(v, m.stop_over_day_high); }},
      S_NUM(stop_high_buffer_atr, 0, 5),
      S_NUM(target_atr_mult, 0.1, 20),
      S_NUM(short_min_stop_pct, 0, 100),
      S_NUM(short_low_price, 0, 100000),
      S_NUM(short_low_price_size, 0.05, 1),
  };
  return f;
}

}  // namespace

const std::vector<std::string> &simple_owned_keys() {
  static const std::vector<std::string> k = {"min_entry_reward_risk", "min_price", "entry_end", "max_losses_per_day",
                                             "breakeven_at_r", "flatten_at", "extended_hours", "split_min_reward_risk",
                                             "exit_trail", "max_target_r"};
  return k;
}

const std::vector<std::string> &entry_type_names() {
  static const std::vector<std::string> k = {"sip_plan", "confirm_break", "sip_short_plan", "short_trap", "simple_rules"};
  return k;
}

J simple_settings_json(const SimpleSettings &s) {
  return J{{"min_reward_risk", s.min_reward_risk}, {"max_target_r", s.max_target_r}, {"partial_r", s.partial_r},
           {"min_price", s.min_price}, {"last_long_entry", cal::hhmm(s.last_long_entry)}, {"max_losses_per_day", s.max_losses_per_day},
           {"breakeven_r", s.breakeven_r}, {"flatten_at", cal::hhmm(s.flatten_at)}, {"long_regimes", s.long_regimes},
           {"short_regimes", s.short_regimes}, {"regime_mode", s.regime_mode == RegimeMode::Shadow ? "shadow" : "enforce"},
           {"max_cores_per_ticker", s.max_cores_per_ticker}, {"short_levels", s.short_levels},
           {"stop_atr_mult", s.stop_atr_mult}, {"stop_over_day_high", s.stop_over_day_high},
           {"stop_high_buffer_atr", s.stop_high_buffer_atr}, {"target_atr_mult", s.target_atr_mult},
           {"short_min_stop_pct", s.short_min_stop_pct}, {"short_low_price", s.short_low_price},
           {"short_low_price_size", s.short_low_price_size}};
}

const std::vector<std::string> &memory_key_names() {
  static const std::vector<std::string> k = {"core", "model", "setup", "entry_bucket", "price_band", "gap_bucket", "rvol_bucket", "news", "regime",
                                             "options_lean", "score_band"};
  return k;
}

void apply_live_ceilings(TradeSettings &t, const LiveCeilings &c) {
  auto cap = [](auto &v, auto ceiling) {
    if(ceiling > 0 && v > ceiling) v = ceiling;
  };
  cap(t.max_position_dollars, c.max_position_dollars);
  cap(t.max_risk_per_trade, c.max_risk_per_trade);
  cap(t.max_daily_loss, c.max_daily_loss);
  cap(t.max_open_positions, c.max_open_positions);
  cap(t.max_total_exposure, c.max_total_exposure);
  cap(t.max_shares, c.max_shares);
  // a core's max_price 0 is no ceiling: the live ceiling then applies (it never lifts the cap for real money)
  if(c.max_price > 0 && (t.max_price <= 0 || t.max_price > c.max_price)) t.max_price = c.max_price;
  if(c.min_price > 0 && t.min_price < c.min_price) t.min_price = c.min_price;
}

const char *broker_name(BrokerName b) {
  switch(b) {
    case BrokerName::Alpaca: return "alpaca";
    case BrokerName::Webull: return "webull";   // no-feeds-ok: a broker account name, not a data feed
    case BrokerName::Schwab: return "schwab";
    case BrokerName::TradeStation: return "tradestation";
    default: return "virtual";
  }
}

bool parse_broker_name(const std::string &s, BrokerName &out) {
  for(BrokerName b : {BrokerName::Virtual, BrokerName::Alpaca, BrokerName::Webull, BrokerName::Schwab, BrokerName::TradeStation})   // no-feeds-ok
    if(s == broker_name(b)) {
      out = b;
      return true;
    }
  return false;
}

bool broker_has_paper(BrokerName b) { return b != BrokerName::Schwab && b != BrokerName::Virtual; }

bool load_core_config(const J &j, CoreConfig &cfg, std::vector<std::string> &errors) {
  errors.clear();
  if(!j.is_object()) {
    errors.push_back("core.json must be a JSON object");
    return false;
  }
  scan_credentials(j, "", errors);
  CoreConfig c;
  static const std::vector<std::string> top = {"name", "enabled", "description", "run_mode", "model", "settings", "ai", "osa_core", "hold", "memory", "simple", "edge",
                                             "broker", "live", "ext_exit", "regime", "regime_filter", "prod_regime_filter", "auto_pause_after_red_weeks"};
  for(auto it = j.begin(); it != j.end(); ++it)
    if(std::find(top.begin(), top.end(), it.key()) == top.end()) errors.push_back(it.key() + ": unknown key");
  if(!j.contains("name") || !j["name"].is_string() || !valid_name(j["name"].get<std::string>()))
    errors.push_back("name: must be 1-40 characters of a-z, 0-9 and _");
  else c.name = j["name"].get<std::string>();
  if(j.contains("enabled") && !j["enabled"].is_boolean()) errors.push_back("enabled: must be true or false");
  else c.enabled = j.value("enabled", true);
  if(j.contains("osa_core")) {
    if(!j["osa_core"].is_string() || (!j["osa_core"].get<std::string>().empty() && !valid_name(j["osa_core"].get<std::string>())))
      errors.push_back("osa_core: must be an old OSA core name (a-z, 0-9, _) or \"\"");
    else c.osa_core = j["osa_core"].get<std::string>();
  }
  if(j.contains("regime")) {
    std::string r = j["regime"].is_string() ? j["regime"].get<std::string>() : "";
    if(r != "bull" && r != "bear" && r != "neutral" && r != "any") errors.push_back("regime: must be one of bull|bear|neutral|any");
    else c.regime = r;
  }
  if(j.contains("regime_filter")) {
    std::string r = j["regime_filter"].is_string() ? j["regime_filter"].get<std::string>() : "";
    if(r != "shadow" && r != "enforce") errors.push_back("regime_filter: must be one of shadow|enforce");
    else c.regime_filter = r;
  }
  if(j.contains("prod_regime_filter")) {
    std::string r = j["prod_regime_filter"].is_string() ? j["prod_regime_filter"].get<std::string>() : "";
    if(r != "shadow" && r != "enforce") errors.push_back("prod_regime_filter: must be one of shadow|enforce");
    else c.prod_regime_filter = r;
  }
  if(j.contains("auto_pause_after_red_weeks")) {
    std::string why = integer<int>(0, 52)(j["auto_pause_after_red_weeks"], c.auto_pause_after_red_weeks);
    if(!why.empty()) errors.push_back("auto_pause_after_red_weeks: " + why);
  }
  if(j.contains("description")) {
    if(!j["description"].is_string()) errors.push_back("description: must be text");
    else c.description = j["description"].get<std::string>();
  }
  std::string rm = j.contains("run_mode") && j["run_mode"].is_string() ? j["run_mode"].get<std::string>() : "virtual";
  if(rm == "virtual") c.run_mode = RunMode::Virtual;
  else if(rm == "paper") c.run_mode = RunMode::Paper;
  else if(rm == "live") c.run_mode = RunMode::Live;
  else errors.push_back("run_mode: must be virtual, paper or live");
  // the broker account (paper / live: PROD, docs/live_path.md). Running PROD also needs etc/live_limits.json, a
  // promotion record and the owner's live switch: cpp/src/live/live_limits.h prod_gate, checked by the core host.
  if(j.contains("broker")) {
    if(!j["broker"].is_string() || !parse_broker_name(j["broker"].get<std::string>(), c.broker))
      errors.push_back("broker: must be virtual, alpaca, webull, schwab or tradestation");   // no-feeds-ok: broker names
  }
  std::string mt = j.contains("model") && j["model"].is_string() ? j["model"].get<std::string>() : "";
  if(mt == "sip_rules") c.model = ModelType::SipRules;
  else if(mt == "ai_trader") c.model = ModelType::AiTrader;
  else if(mt == "tam_rules") c.model = ModelType::TamRules;
  else if(mt == "fam_rules") c.model = ModelType::FamRules;
  else if(mt == "simple_rules") c.model = ModelType::SimpleRules;
  else if(mt == "hold_ai") c.model = ModelType::HoldAi;
  else if(mt == "edge_rules") c.model = ModelType::EdgeRules;
  else errors.push_back("model: must be sip_rules, simple_rules, ai_trader, tam_rules, fam_rules, hold_ai or edge_rules");
  if(c.model == ModelType::EdgeRules) {   // the rules are constants in the code: the block only names the setup
    const J e = j.contains("edge") ? j["edge"] : J();
    if(e.is_object() && e.size() == 1 && e.contains("setup") && e["setup"].is_string()) c.edge_setup = e["setup"].get<std::string>();
    if(c.edge_setup != "index_trend" && c.edge_setup != "runner_short")
      errors.push_back("edge: an edge_rules core needs its edge block, {\"setup\": \"index_trend\" | \"runner_short\"} and nothing else");
    if(c.run_mode != RunMode::Virtual) errors.push_back("run_mode: an edge_rules core runs virtual only");
  } else if(j.contains("edge")) {
    errors.push_back("edge: only an edge_rules core has an edge block");
  }
  bool hold = is_hold_model(c.model);
  if(hold && j.contains("settings")) errors.push_back("settings: a hold core (tam_rules / fam_rules / hold_ai) has a hold block, not settings");
  else if(j.contains("settings")) apply_fields(j["settings"], trade_fields(), "settings", c.trade, errors);
  if(j.contains("hold")) {
    if(!hold) errors.push_back("hold: only a tam_rules / fam_rules / hold_ai core has a hold block");
    else apply_fields(j["hold"], hold_fields(), "hold", c.hold, errors);
  } else if(hold) {
    errors.push_back("hold: a tam_rules / fam_rules / hold_ai core needs its hold block");
  }
  if(j.contains("ai")) {
    if(!is_ai_model(c.model)) errors.push_back("ai: only an ai_trader or hold_ai core has an ai block");
    else apply_fields(j["ai"], ai_fields(), "ai", c.ai, errors);
  }
  // hold_ai's own prompt unless its ai block names one
  if(c.model == ModelType::HoldAi && !(j.contains("ai") && j["ai"].is_object() && j["ai"].contains("prompt_file")))
    c.ai.prompt_file = "hold_plan.md";
  if(c.model == ModelType::SimpleRules && j.contains("settings") && j["settings"].is_object())
    for(const std::string &k : simple_owned_keys())
      if(j["settings"].contains(k)) errors.push_back("settings." + k + ": a simple_rules core sets this in its simple block");
  if(j.contains("simple")) {
    if(c.model != ModelType::SimpleRules) errors.push_back("simple: only a simple_rules core has a simple block");
    else apply_fields(j["simple"], simple_fields(), "simple", c.simple, errors);
  }
  if(c.model == ModelType::SimpleRules) {
    // the simple block owns these trade settings
    const SimpleSettings &sm = c.simple;
    c.trade.min_entry_reward_risk = 0;   // checked by the model on the plan's own target 1 (the exits are reshaped)
    c.trade.min_price = sm.min_price;
    c.trade.entry_end = sm.last_long_entry;
    c.trade.max_losses_per_day = sm.max_losses_per_day;
    c.trade.breakeven_at_r = sm.breakeven_r;
    c.trade.flatten_at = sm.flatten_at;
    c.trade.extended_hours = false;
    c.trade.split_min_reward_risk = 0;   // the model gives two targets when it wants the half at partial_r
    c.trade.exit_trail = false;          // no trail: the trail would cancel the targets (target 1 always stays)
    if(sm.partial_r >= sm.max_target_r) errors.push_back("simple: partial_r must be under max_target_r");
    if(sm.short_levels == "own" && sm.stop_atr_mult <= 0 && !sm.stop_over_day_high)
      errors.push_back("simple: short_levels own needs stop_atr_mult > 0 or stop_over_day_high");
  }
  if(j.contains("memory")) {
    // hold_ai: allowed and inert (a core switched between tam_rules / fam_rules and hold_ai keeps one core.json;
    // hold_ai learns through its own AI memory)
    if(!is_sip_rules_model(c.model) && !is_hold_model(c.model))
      errors.push_back("memory: only a sip_rules / simple_rules / tam_rules / fam_rules core has a memory block (trade_memory)");
    else apply_fields(j["memory"], memory_fields(), "memory", c.memory, errors);
  } else if(is_hold_model(c.model)) {
    c.memory.enabled = false;   // a hold core looks up and records only with a memory block (opt in)
  }
  // shadow only on the hold cores and the short side (trade_memory never changes their orders in this build)
  if(c.memory.mode == MemoryMode::Enforce && (is_hold_model(c.model) || c.trade.plan_side == "short"))
    errors.push_back(std::string("memory: mode enforce is not available on ") + (is_hold_model(c.model) ? "a hold core" : "the short side") +
                     " (shadow only)");
  if(j.contains("live")) {
    if(c.run_mode == RunMode::Virtual) errors.push_back("live: only a paper / live core has a live block");
    else apply_fields(j["live"], live_fields(), "live", c.live, errors);
  }
  if(j.contains("ext_exit")) {   // read by the PROD venue only; a virtual core may carry it for its PROD day
    if(hold) errors.push_back("ext_exit: a hold core (tam_rules / fam_rules / hold_ai) has no extended-hours exit");
    else apply_fields(j["ext_exit"], ext_exit_fields(), "ext_exit", c.ext_exit, errors);
  }
  if(c.run_mode != RunMode::Virtual) {
    if(hold) errors.push_back("run_mode: a hold core (tam_rules / fam_rules / hold_ai) runs virtual only in this build");
    if(c.broker == BrokerName::Virtual) errors.push_back("broker: a paper / live core names its broker account (alpaca, webull, schwab or tradestation)");   // no-feeds-ok
    else if(c.run_mode == RunMode::Paper && !broker_has_paper(c.broker))
      errors.push_back(std::string("run_mode: ") + broker_name(c.broker) + " has no paper account: run virtual or live");
  } else if(c.broker != BrokerName::Virtual) {
    errors.push_back("broker: a virtual core trades on the virtual broker (a broker account needs run_mode paper or live)");
  }
  // cross-field checks
  const TradeSettings &t = c.trade;
  if(t.min_price > 0 && t.max_price > 0 && t.min_price >= t.max_price) errors.push_back("settings: min_price must be under max_price");
  if(t.pre_list_carry_until != 0 && (t.pre_list_carry_until <= 570 || t.pre_list_carry_until > 960))
    errors.push_back("settings: pre_list_carry_until must be 00:00 (off) or after 09:30, at most 16:00");
  if(t.regular_entry_not_before < 570 || t.regular_entry_not_before >= t.entry_end)
    errors.push_back("settings: regular_entry_not_before must be at or after 09:30 and before entry_end");
  if(t.entry_end > t.flatten_at) errors.push_back("settings: entry_end must not be after flatten_at");
  if(t.flatten_at > 959) errors.push_back("settings: flatten_at must be before 16:00");
  if(t.max_stop_pct > 0 && t.min_stop_pct > t.max_stop_pct) errors.push_back("settings: min_stop_pct over max_stop_pct");
  if(t.max_risk_per_trade > t.max_position_dollars) errors.push_back("settings: max_risk_per_trade over max_position_dollars");
  // the manual switches: a value so small it would close or cap at the entry itself is a typo, not a rule
  if(t.max_target_r > 0 && t.max_target_r < 0.5) errors.push_back("settings: max_target_r must be 0 (off) or at least 0.5");
  if(t.max_target_r > 0 && t.min_entry_reward_risk > t.max_target_r)
    errors.push_back("settings: max_target_r under min_entry_reward_risk (every entry would be refused)");
  if(t.max_loss_r > 0 && t.max_loss_r < 0.5) errors.push_back("settings: max_loss_r must be 0 (off) or at least 0.5");
  if(t.liquidity_min_bars > t.liquidity_window_min)
    errors.push_back("settings: liquidity_min_bars must not be over liquidity_window_min (one bar a minute at most)");
  if(t.plan_side == "short" && !t.allow_short) errors.push_back("settings: plan_side short needs allow_short true");
  if(t.plan_side == "short" && !is_sip_rules_model(c.model)) errors.push_back("settings: plan_side short is for a sip_rules / simple_rules core");
  if(t.news_veto && t.news_stale_policy == NewsStalePolicy::Unset)
    errors.push_back("settings: news_stale_policy (block|allow) is required when news_veto is on");
  if(c.model == ModelType::AiTrader && c.ai.window_start >= c.ai.window_end) errors.push_back("ai: window_start must be before window_end");
  if(is_ai_model(c.model) && (c.ai.review_at < 960 || c.ai.review_at >= 1200))
    errors.push_back("ai: review_at must be after the close, from 16:00 to 19:59");
  if(is_ai_model(c.model) && std::find(c.ai.memory_share_from.begin(), c.ai.memory_share_from.end(), c.name) != c.ai.memory_share_from.end())
    errors.push_back("ai: memory_share_from must not name the core itself");
  if(is_ai_model(c.model) && c.ai.backend == AiBackend::Api) {
    // the api backend (cpp/src/cores/api_model.h): a day AI core only; its cost comes from the token prices, so
    // both are required (else the daily cost cap would never count); the model name goes in the request
    if(c.model != ModelType::AiTrader) errors.push_back("ai: backend api is for an ai_trader core only");
    if(c.ai.price_in_usd_per_mtok <= 0 || c.ai.price_out_usd_per_mtok <= 0)
      errors.push_back("ai: backend api needs price_in_usd_per_mtok and price_out_usd_per_mtok over 0 (the daily cost cap counts its cost)");
    if(!std::all_of(c.ai.model.begin(), c.ai.model.end(), [](unsigned char ch) { return std::islower(ch) || std::isdigit(ch) || ch == '.' || ch == '-'; }))
      errors.push_back("ai: an api model name is a-z, 0-9, . and - only");
  }
  if(hold) {
    const HoldSettings &h = c.hold;
    if(h.plan_dollars > h.max_exposure) errors.push_back("hold: plan_dollars over max_exposure");
    if((c.model == ModelType::TamRules && h.book == "fam") || (c.model == ModelType::FamRules && h.book == "tam"))
      errors.push_back("hold: book must be the model's own (" + std::string(c.model == ModelType::TamRules ? "tam" : "fam") + ") or \"\"");
    if(h.open_at < 240 || h.open_at > 900) errors.push_back("hold: open_at must be from 04:00 to 15:00 (the morning step)");
  }
  if(!errors.empty()) return false;
  if(c.run_mode != RunMode::Virtual) apply_live_ceilings(c.trade);
  cfg = c;
  return true;
}

std::string hold_book_of(const CoreConfig &c) {
  if(c.model == ModelType::FamRules) return "fam";
  if(c.model == ModelType::TamRules) return "tam";
  return c.hold.book.empty() ? "tam" : c.hold.book;
}

bool load_core_file(const std::string &path, CoreConfig &cfg, std::vector<std::string> &errors) {
  J j;
  std::string why;
  if(!read_json(path, j, &why)) {
    errors = {why};
    return false;
  }
  return load_core_config(j, cfg, errors);
}

J trade_settings_json(const TradeSettings &t) {
  return J{{"virtual_cash", t.virtual_cash},
           {"max_position_dollars", t.max_position_dollars},
           {"max_risk_per_trade", t.max_risk_per_trade},
           {"max_daily_loss", t.max_daily_loss},
           {"max_total_exposure", t.max_total_exposure},
           {"max_open_positions", t.max_open_positions},
           {"max_trades_per_day", t.max_trades_per_day},
           {"max_losses_per_day", t.max_losses_per_day},
           {"min_price", t.min_price},
           {"max_price", t.max_price},
           {"min_entry_reward_risk", t.min_entry_reward_risk},
           {"min_stop_pct", t.min_stop_pct},
           {"max_stop_pct", t.max_stop_pct},
           {"entry_end", cal::hhmm(t.entry_end)},
           {"flatten_at", cal::hhmm(t.flatten_at)},
           {"extended_hours", t.extended_hours},
           {"pause_on_major_event", t.pause_on_major_event},
           {"pause_window_min", t.pause_window_min},
           {"options_lean_filter", t.options_lean_filter}};
}

J ext_exit_settings_json(const ExtExitSettings &e) {
  return J{{"reprice", e.reprice},       {"slippage_pct", e.slippage_pct}, {"band_pct", e.band_pct},
           {"ladder_sec", e.ladder_sec}, {"ladder_pct", e.ladder_pct},     {"final_pct", e.final_pct},
           {"final_cents", e.final_cents}, {"final_lead_sec", e.final_lead_sec}};
}

bool load_hold_settings(const J &j, HoldSettings &h, std::vector<std::string> &errors) {
  errors.clear();
  HoldSettings x;
  apply_fields(j, hold_fields(), "hold", x, errors);
  if(!errors.empty()) return false;
  h = x;
  return true;
}

J hold_settings_json(const HoldSettings &h) {
  J j{{"virtual_cash", h.virtual_cash},   {"plan_dollars", h.plan_dollars}, {"max_open_plans", h.max_open_plans},
           {"max_exposure", h.max_exposure},   {"min_price", h.min_price},       {"buy_pad_pct", h.buy_pad_pct},
           {"sell_pad_pct", h.sell_pad_pct},   {"start_day", h.start_day},       {"open_at", cal::hhmm(h.open_at)},
           {"close_delay_min", h.close_delay_min}, {"sell_on_drop", h.sell_on_drop}, {"manual_buys", h.manual_buys},
           {"book", h.book}, {"average_down", h.average_down}, {"stop_rule", h.stop_rule},
           {"stop_wider_mult", h.stop_wider_mult}, {"disaster_stop_pct", h.disaster_stop_pct}};
  if(h.extended_hours) j["extended_hours"] = true;
  return j;
}

}  // namespace osa
