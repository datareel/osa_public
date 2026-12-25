/*
Copyright (c) 2022-2026 DataReel Software Development

This program is free software: you can redistribute it and/or modify
it under the terms of the GNU General Public License as published by
the Free Software Foundation, either version 3 of the License, or
(at your option) any later version, with the additional terms in the
NOTICE file.

This program is distributed in the hope that it will be useful,
but WITHOUT ANY WARRANTY; without even the implied warranty of
MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the GNU
General Public License for more details.

You should have received a copy of the GNU General Public License
along with this program. If not, see <https://www.gnu.org/licenses/>.

NOT FINANCIAL ADVICE: for data analysis only; see NOTICE.
*/
// SPDX-License-Identifier: GPL-3.0-or-later

// ----------------------------------------------------------- //
// sip_run_daytrade.h: the day trade lists (daytrade.py): the blended
// day list (build: first score, bar pool, extended hours move, score,
// plan, regression, technical gate, gainer and news slots, intraday
// timing) and the pre-market / after-hours session list (session_list).
// Rows keep the Python run's dict semantics (sip_run_rows.h); a pick's
// 5 minute bars are kept beside its row (Pool::bars).
// ----------------------------------------------------------- //
#ifndef OSA_SIP_DAYTRADE_H
#define OSA_SIP_DAYTRADE_H

#include <regex>
#include <iostream>

#include "sip_intraday.h"
#include "sip_regress.h"
#include "sip_tech.h"
#include "sip_etf.h"
#include "sip_select.h"

namespace osa::sip {

static const std::map<std::string, int> NEWS_SCORES = {{"explode", 3}, {"up_lot", 2}, {"up_little", 1},
                                                       {"down_little", -1}, {"down_lot", -2}, {"dumped", -3}};
inline bool down_rating(const std::string &r) { return r == "down_lot" || r == "dumped"; }
inline bool up_rating_of(const Row &r) { const json &v = get(r, "News_Hot_Rating"); return v.is_string() && up_rating(v.get<std::string>()); }
inline bool down_rating_of(const Row &r) { const json &v = get(r, "News_Hot_Rating"); return v.is_string() && down_rating(v.get<std::string>()); }

inline std::string session_label(const std::string &p) { return p == "pre" ? "Pre-market" : p == "post" ? "After hours" : "Market hours"; }
inline std::string session_by(const std::string &p) { return p == "pre" ? "9:25 AM (or carry it into the open with a stop)" : "7:55 PM"; }
inline std::string lower(std::string s) { for(auto &c : s) c = (char)std::tolower((unsigned char)c); return s; }

inline double steps(opt v, std::initializer_list<std::pair<double, double>> st) {
  if(!v) return 0.0;
  for(auto &p : st) if(*v >= p.first) return p.second;
  return 0.0;
}
inline double steps(opt v, const std::vector<std::pair<double, double>> &st) {
  if(!v) return 0.0;
  for(auto &p : st) if(*v >= p.first) return p.second;
  return 0.0;
}

// The day trade lists' live rules: the params file's "sip" block (model_params.SIP_DEFAULTS: the same keys and
// defaults = today's values), handed to the run in settings.model_params.sip
struct DTParams {
  using St = std::vector<std::pair<double, double>>;
  St dt_move_steps = {{0.12, 25}, {0.08, 20}, {0.05, 14}, {0.03, 8}, {0, 3}};
  St dt_volume_steps = {{5, 15}, {3, 12}, {2, 9}, {1.5, 5}};
  double dt_catalyst_tagged = 15, dt_catalyst_news = 8, dt_catalyst_earnings = 10, dt_catalyst_max = 15.0;
  St dt_momentum_ext_steps = {{0.05, 15}, {0.02, 10}, {0.000001, 5}};
  St dt_momentum_close_steps = {{0.8, 8}, {0.6, 4}};
  double dt_setup_points = 10, dt_setup_scale = 40;
  double dt_small_float = 20e6, dt_small_float_points = 5, dt_short_float = 0.15, dt_short_points = 5, dt_squeeze_max = 10.0;
  std::vector<std::array<double, 3>> dt_price_bands;   // [low, high, points]; none: no price points
  double dt_rsi_overbought = 85, dt_rsi_penalty = 8, dt_gap_adr_x = 2, dt_gap_penalty = 8, dt_ah_fade = -0.03, dt_ah_penalty = 15;
  double dt_dilution_penalty = 15, dt_bearish_penalty = 10, dt_high_risk_penalty = 15, dt_high_risk_warnings = 2;
  double dt_pre_market_ext = 0.02, dt_session_rvol = 1.5, entry_full_score = 55, entry_full_rr = 1.5;
  // toxicity flags in the day trade score (the owner 11/05): "info" = notes only, "penalty" = the old rule (daytrade.score)
  std::string toxicity_scoring = "info";
  bool open_gainer_carry = true;      // the 9:30 run keeps the pre-market gainer spots (daytrade.hold_gainer_slots)
  bool provisional_bar = true;        // score a row again on today's bar so far (daytrade.provisional_bar)
  double plan_add_atr = 0.1, plan_stop_atr = 0.25, plan_t1_atr = 0.25, plan_t_step_atr = 0.1;
  St session_move_steps = {{0.20, 35}, {0.10, 30}, {0.05, 22}, {0.02, 14}, {0.000001, 6}};
  double session_catalyst = 10.0, session_day_weight = 0.5, session_news_weight = 0.5;
  double sl_dip_share = 0.5, sl_dip_fallback = 0.01, sl_swing_share = 0.5, sl_swing_fallback = 0.04;
  double sl_dip_min = 0.003, sl_dip_max = 0.08, sl_swing_min = 0.01, sl_swing_max = 0.25;
  double sl_stop_swing = 0.6, sl_stop_min = 0.015, sl_add = 0.4;
  std::array<double, 4> sl_targets = {0.5, 1.0, 1.5, 2.0};
  // the day trade ETF rule (etf_policy.py, sip_run_etf.h); the nightly job's own keys are not used by the run
  std::vector<std::string> etf_pool_3x = {"SOXL", "SOXS", "TECL", "TECS", "TQQQ", "SQQQ", "SPXL", "SPXS", "UPRO", "SPXU",
      "UDOW", "SDOW", "TNA", "TZA", "URTY", "SRTY", "LABU", "LABD", "FNGU", "FNGD", "BULZ", "BERZ", "GDXU", "GDXD", "YINN",
      "YANG", "OILU", "OILD", "NRGU", "WTID", "FAS", "FAZ", "DPST", "EDC", "EDZ", "TMF", "TMV", "DRN", "DRV", "CURE", "PILL",
      "NAIL", "RETL", "KORU", "WEBL", "DFEN", "SHNY", "HIBS", "UTSL", "JETD"};
  std::vector<std::string> etf_allowlist, etf_denylist;
  double etf_max_age_hours = 36;
  bool etf_list_rule = false;         // the list-side ETF rule (etf_policy.list_exclusion; false: the denylist only)
  double etf_spots = 2, etf_spot_min_change = 0.05;   // the ETF spots (daytrade.hold_etf_slots)
  // the premium list (premium_policy.py; the nightly job's own keys are not used by the run) and the price tiers
  std::vector<std::string> premium_seed = {"PLTR", "ALAB", "NVDA", "AMD", "AVGO", "TSLA", "META", "MU", "SMCI", "ARM",
                                           "COIN", "MSTR"};
  std::vector<std::string> premium_allowlist, premium_denylist;
  double premium_min_price = 20.0, premium_min_atr_usd = 4.0, premium_min_dollar_volume = 500000000.0;
  double premium_min_market_cap = 2000000000.0, premium_max_age_hours = 84.0;
  bool premium_from_universe = true;
  double premium_spots = 3, premium_vwap_closes = 2, premium_range_points = 5.0, premium_range_cap_usd = 5.0;
  // the reserved premium spots of the Day and Pre-market lists and the premium long check (daytrade.premium_long)
  double premium_spots_reserved = 2, premium_min_room_usd = 4.0, premium_stop_atr = 0.5, premium_stop_daily_atr = 0.25;
  // the premium regime (daytrade.premium_regime): gates the long check and the reserved spots ("on" | "off")
  std::string premium_regime = "on";
  double premium_regime_breadth = 0.5, premium_regime_spy_crash = -0.015, premium_regime_group_crash = -0.04;
  double premium_regime_sync_share = 0.6, premium_regime_sync_bars = 6;
  std::vector<std::string> premium_regime_symbols = {"SPY", "QQQ", "SOXX"};
  std::string premium_regime_spy = "up_or_vwap";   // "vwap": SPY over its VWAP only
  std::string premium_start = "09:45";             // no reserved premium spots before it (US Eastern; "" = any time)
  std::vector<std::string> premium_crowded = {"NVDA", "AMD", "MU", "AVGO", "ALAB", "CRDO", "ARM", "MRVL", "SMCI", "LITE",
                                              "SNDK", "INTC", "NBIS", "CRWV", "SOXX"};
  double price_tier_max = 0;   // 0: no price tier
  std::string price_tier_sessions = "all";
  std::string price_tier_exempt = "gainer,news,etf,pick";   // the spots exempt from the price tier
  double pick_slots = 3, pick_min_score = 0.0;   // the hot picks' spots (picks.py, daytrade.hold_pick_slots)
  void load(const json &j) {             // the Python side checked the block (model_params.load_sip)
    if(!j.is_object()) return;
    auto num = [&](const char *k, double &v) { if(j.contains(k) && j[k].is_number()) v = j[k].get<double>(); };
    auto st = [&](const char *k, St &v) {
      if(!j.contains(k) || !j[k].is_array()) return;
      St o; for(auto &p : j[k]) if(p.is_array() && p.size() == 2) o.push_back({p[0].get<double>(), p[1].get<double>()});
      if(!o.empty()) v = o;
    };
    st("dt_move_steps", dt_move_steps); st("dt_volume_steps", dt_volume_steps);
    st("dt_momentum_ext_steps", dt_momentum_ext_steps); st("dt_momentum_close_steps", dt_momentum_close_steps);
    st("session_move_steps", session_move_steps);
    for(auto &kv : std::vector<std::pair<const char *, double *>>{
          {"dt_catalyst_tagged", &dt_catalyst_tagged}, {"dt_catalyst_news", &dt_catalyst_news},
          {"dt_catalyst_earnings", &dt_catalyst_earnings}, {"dt_catalyst_max", &dt_catalyst_max},
          {"dt_setup_points", &dt_setup_points}, {"dt_setup_scale", &dt_setup_scale}, {"dt_small_float", &dt_small_float},
          {"dt_small_float_points", &dt_small_float_points}, {"dt_short_float", &dt_short_float},
          {"dt_short_points", &dt_short_points}, {"dt_squeeze_max", &dt_squeeze_max},
          {"dt_rsi_overbought", &dt_rsi_overbought}, {"dt_rsi_penalty", &dt_rsi_penalty}, {"dt_gap_adr_x", &dt_gap_adr_x},
          {"dt_gap_penalty", &dt_gap_penalty}, {"dt_ah_fade", &dt_ah_fade}, {"dt_ah_penalty", &dt_ah_penalty},
          {"dt_dilution_penalty", &dt_dilution_penalty}, {"dt_bearish_penalty", &dt_bearish_penalty},
          {"dt_high_risk_penalty", &dt_high_risk_penalty}, {"dt_high_risk_warnings", &dt_high_risk_warnings},
          {"dt_pre_market_ext", &dt_pre_market_ext}, {"dt_session_rvol", &dt_session_rvol},
          {"entry_full_score", &entry_full_score}, {"entry_full_rr", &entry_full_rr}, {"plan_add_atr", &plan_add_atr},
          {"plan_stop_atr", &plan_stop_atr}, {"plan_t1_atr", &plan_t1_atr}, {"plan_t_step_atr", &plan_t_step_atr},
          {"session_catalyst", &session_catalyst}, {"session_day_weight", &session_day_weight},
          {"session_news_weight", &session_news_weight}, {"sl_dip_share", &sl_dip_share}, {"sl_dip_fallback", &sl_dip_fallback},
          {"sl_swing_share", &sl_swing_share}, {"sl_swing_fallback", &sl_swing_fallback}, {"sl_dip_min", &sl_dip_min},
          {"sl_dip_max", &sl_dip_max}, {"sl_swing_min", &sl_swing_min}, {"sl_swing_max", &sl_swing_max},
          {"sl_stop_swing", &sl_stop_swing}, {"sl_stop_min", &sl_stop_min}, {"sl_add", &sl_add}}) num(kv.first, *kv.second);
    if(j.contains("dt_price_bands") && j["dt_price_bands"].is_array()) {
      std::vector<std::array<double, 3>> b;
      for(auto &x : j["dt_price_bands"]) if(x.is_array() && x.size() == 3) b.push_back({x[0].get<double>(), x[1].get<double>(), x[2].get<double>()});
      dt_price_bands = b;
    }
    auto tickers = [&](const char *k, std::vector<std::string> &v) {
      if(!j.contains(k) || !j[k].is_array()) return;
      std::vector<std::string> o;
      for(auto &t : j[k]) if(t.is_string()) { std::string u = etf_ticker(t.get<std::string>()); if(std::find(o.begin(), o.end(), u) == o.end()) o.push_back(u); }
      v = o;
    };
    tickers("etf_pool_3x", etf_pool_3x); tickers("etf_allowlist", etf_allowlist); tickers("etf_denylist", etf_denylist);
    num("etf_max_age_hours", etf_max_age_hours);
    if(j.contains("etf_list_rule") && j["etf_list_rule"].is_boolean()) etf_list_rule = j["etf_list_rule"].get<bool>();
    num("pick_slots", pick_slots); num("pick_min_score", pick_min_score);
    num("etf_spots", etf_spots); num("etf_spot_min_change", etf_spot_min_change);
    tickers("premium_seed", premium_seed); tickers("premium_allowlist", premium_allowlist);
    tickers("premium_denylist", premium_denylist);
    for(auto &kv : std::vector<std::pair<const char *, double *>>{
          {"premium_min_price", &premium_min_price}, {"premium_min_atr_usd", &premium_min_atr_usd},
          {"premium_min_dollar_volume", &premium_min_dollar_volume}, {"premium_min_market_cap", &premium_min_market_cap},
          {"premium_max_age_hours", &premium_max_age_hours}, {"premium_spots", &premium_spots},
          {"premium_vwap_closes", &premium_vwap_closes}, {"premium_range_points", &premium_range_points},
          {"premium_range_cap_usd", &premium_range_cap_usd}, {"price_tier_max", &price_tier_max},
          {"premium_spots_reserved", &premium_spots_reserved}, {"premium_min_room_usd", &premium_min_room_usd},
          {"premium_stop_atr", &premium_stop_atr}, {"premium_stop_daily_atr", &premium_stop_daily_atr},
          {"premium_regime_breadth", &premium_regime_breadth}, {"premium_regime_spy_crash", &premium_regime_spy_crash},
          {"premium_regime_group_crash", &premium_regime_group_crash},
          {"premium_regime_sync_share", &premium_regime_sync_share},
          {"premium_regime_sync_bars", &premium_regime_sync_bars}}) num(kv.first, *kv.second);
    tickers("premium_regime_symbols", premium_regime_symbols); tickers("premium_crowded", premium_crowded);
    if(j.contains("premium_regime") && j["premium_regime"].is_string()) premium_regime = j["premium_regime"].get<std::string>();
    if(j.contains("premium_regime_spy") && j["premium_regime_spy"].is_string()) premium_regime_spy = j["premium_regime_spy"].get<std::string>();
    if(j.contains("premium_start") && j["premium_start"].is_string()) premium_start = j["premium_start"].get<std::string>();
    if(j.contains("premium_from_universe") && j["premium_from_universe"].is_boolean()) premium_from_universe = j["premium_from_universe"].get<bool>();
    if(j.contains("price_tier_sessions") && j["price_tier_sessions"].is_string()) price_tier_sessions = j["price_tier_sessions"].get<std::string>();
    if(j.contains("price_tier_exempt") && j["price_tier_exempt"].is_string()) price_tier_exempt = j["price_tier_exempt"].get<std::string>();
    if(j.contains("toxicity_scoring") && j["toxicity_scoring"].is_string()) toxicity_scoring = j["toxicity_scoring"].get<std::string>();
    if(j.contains("open_gainer_carry") && j["open_gainer_carry"].is_boolean()) open_gainer_carry = j["open_gainer_carry"].get<bool>();
    if(j.contains("provisional_bar") && j["provisional_bar"].is_boolean()) provisional_bar = j["provisional_bar"].get<bool>();
    if(j.contains("sl_targets") && j["sl_targets"].is_array() && j["sl_targets"].size() == 4)
      for(int i = 0; i < 4; i++) sl_targets[i] = j["sl_targets"][i].get<double>();
  }
};
inline DTParams &DT() { static DTParams p; return p; }
// min(cap, v) as Python keeps it: v (an int when whole) under the cap, the (float) cap at it
inline json capped_num(double cap, double v) {
  if(v < cap) return v == std::floor(v) && std::fabs(v) < 9e15 ? json((int64_t)v) : json(v);
  return json(cap);
}

struct Clock {                      // the run's time, US Eastern
  double now_s = 0;                 // UTC seconds (with the fraction)
  int day = 0, minute = 0, wday = 0;
  int close = 16 * 60;              // A161: the day's close minute (780 on an early close day; 960 on a non-trading day)
  bool trading = true;              // A161: the day is a trading day (the market calendar)
  static Clock from(int64_t now_ns) {
    Clock c;
    c.now_s = (double)now_ns / 1e9;
    struct tm lt = local((int64_t)std::floor(c.now_s));
    c.day = ymd(lt); c.minute = lt.tm_hour * 60 + lt.tm_min; c.wday = weekday(c.day);
    c.trading = trading_day(c.day);
    c.close = c.trading ? close_min(c.day) : 16 * 60;
    return c;
  }
};

// A161: the regular session ends at the day's close (13:00 on 12/24), as sip_io.h session_phase
inline std::string session_phase_of(const Clock &c) {
  return c.minute < 9 * 60 + 30 ? "pre" : c.minute < c.close ? "regular" : "post";
}

// daytrade.next_session: (the plan's session day, 'today' / 'next session'); A161: "today" only on a trading day
// before its close, else the next trading day (never a holiday)
inline std::pair<int, std::string> next_session(const Clock &c) {
  if(c.wday < 5 && c.trading && c.minute < c.close) return {c.day, "today"};
  return {next_bday(c.day), "next session"};
}

inline std::string earnings_timing(const json &epoch_v, int session_day) {
  opt e = f(epoch_v);
  if(!e) return "";
  int64_t t = (int64_t)std::floor(*e);
  struct tm lt = local(t);
  int m = lt.tm_hour * 60 + lt.tm_min, d = ymd(lt);
  if(d == session_day) return m < 570 ? "before open" : m >= close_min(d) ? "after close" : "during the session";
  if(d == prev_bday(session_day) && m >= close_min(d)) return "yesterday after close";   // A161: that day's close
  return "";
}

inline json extended_hours(const Frame &bars) {
  json out = {{"AH_Last", NaN}, {"AH_Change", NaN}, {"PM_Last", NaN}, {"PM_Change", NaN}, {"PM_High", NaN},
              {"Last_Hour_Volume_Ratio", NaN}, {"Regular_Close", NaN}};
  if(bars.empty()) return out;
  // A276: the regular session to the day's close (13:00 on an early close day), the after hours from it
  Frame regular = where(bars, [](const IBar &b) { return b.minute >= 570 && b.minute < close_min(b.day); });
  if(regular.empty()) return out;
  int last_day = regular.back().day;
  Frame session = where(regular, [&](const IBar &b) { return b.day == last_day; });
  double close = session.back().c;
  out["Regular_Close"] = close;
  int last_close = close_min(last_day);
  Frame after = where(bars, [&](const IBar &b) { return b.day == last_day && b.minute >= last_close; });
  if(!after.empty()) { double ah = after.back().c; out["AH_Last"] = ah; out["AH_Change"] = ah / close - 1; }
  Frame later = where(bars, [&](const IBar &b) { return b.day > last_day && b.minute < 570; });
  if(!later.empty()) {
    double pm = later.back().c;
    out["PM_Last"] = pm; out["PM_High"] = max_high(later); out["PM_Change"] = pm / close - 1;
  }
  double hourly = vol_sum(session) / std::max((double)session.size() / 12, 1.0);
  double last_hour = vol_sum(where(session, [&](const IBar &b) { return b.minute >= last_close - 60; }));   // A276
  out["Last_Hour_Volume_Ratio"] = hourly ? last_hour / hourly : NaN;
  return out;
}

static const std::regex DILUTION_RE("offering|dilut|warrant|reverse split|shelf|at-the-market|\\bATM\\b|private placement",
                                    std::regex::icase | std::regex::ECMAScript);

inline opt ext_move_of(const Row &r) {
  opt a = f(r, "PM_Change"), b = f(r, "AH_Change");
  if(a && b) return std::max(*a, *b);
  return a ? a : b;
}

inline json dt_score(const Row &row) {
  opt ext = ext_move_of(row);
  double price = for_(row, "Reference_Price", for_(row, "Close", 0));
  std::string earnings = truthy(row, "Earnings_Timing") ? pystr(get(row, "Earnings_Timing")) : "";
  json parts = json::object();
  const DTParams &P = DT();
  parts["DT_Move"] = steps(f(row, "Runup_P70"), P.dt_move_steps);
  parts["DT_Volume"] = steps(f(row, "RVOL"), P.dt_volume_steps);
  // min(15.0, int) is the int under the cap, 15.0 at it (Python keeps the type: the CSV prints 10 or 15.0)
  auto capped = [](double cap, int v) { return v < cap ? json((int64_t)v) : json(cap); };
  (void)capped;
  parts["DT_Catalyst"] = capped_num(P.dt_catalyst_max, (truthy(row, "Tagged_News_Count") ? P.dt_catalyst_tagged :
                                                         truthy(row, "News_Count") ? P.dt_catalyst_news : 0) +
                                                        (earnings.empty() ? 0 : P.dt_catalyst_earnings));
  parts["DT_Momentum"] = (ext && *ext > 0) ? steps(ext, P.dt_momentum_ext_steps)
                                           : steps(f(row, "Close_Location"), P.dt_momentum_close_steps);
  parts["DT_Setup"] = str(row, "Side") == "Long" ? pyround(P.dt_setup_points * f0(row, "Setup_Score") / P.dt_setup_scale, 1) : 0.0;
  parts["DT_Squeeze"] = capped_num(P.dt_squeeze_max, (for_(row, "Float_Shares", 1e12) < P.dt_small_float ? P.dt_small_float_points : 0) +
                                                      (f0(row, "Short_Percent_Of_Float") >= P.dt_short_float ? P.dt_short_points : 0));
  {
    double pts = 0.0;
    for(auto &b : P.dt_price_bands) if(b[0] <= price && price < b[1]) { pts = b[2]; break; }
    parts["DT_Price"] = pts;
  }

  std::vector<std::string> warnings;
  double penalty = 0;
  if(auto rsi = f(row, "RSI_14"); rsi && *rsi >= P.dt_rsi_overbought) {
    warnings.push_back("Overbought (RSI " + fmtf(*rsi, 0) + "): it can reverse fast; take profits early"); penalty += P.dt_rsi_penalty;
  }
  opt adr = f(row, "ADR_Pct");
  if(ext && adr && *adr && *ext >= P.dt_gap_adr_x * *adr) {
    warnings.push_back("Gap of " + pct(*ext, 0, true) + " is more than two average days: gap-and-fade risk, do not chase the open");
    penalty += P.dt_gap_penalty;
  }
  opt ah = f(row, "AH_Change");
  if(ah && *ah <= P.dt_ah_fade && f0(row, "Change") > 0) {
    warnings.push_back("Fading after hours (" + pct(*ah, 1, true) + ") after an up day: buyers are leaving"); penalty += P.dt_ah_penalty;
  }
  std::string headline = (truthy(row, "Latest_News") ? pystr(get(row, "Latest_News")) : "") + " " +
                         (truthy(row, "News_Tags") ? pystr(get(row, "News_Tags")) : "");
  double tox_penalty = 0;    // the toxicity part (dilution / offering news): a note unless toxicity_scoring is "penalty"
  if(std::regex_search(headline, DILUTION_RE)) {
    warnings.push_back("Offering / dilution news: new shares usually push the price down - sell into strength"); tox_penalty += P.dt_dilution_penalty;
  }
  if(str(row, "Direction") == "Bearish") {
    warnings.push_back("The daily trend is bearish: only a quick bounce trade, no holding"); penalty += P.dt_bearish_penalty;
  }
  double risk_penalty = penalty + tox_penalty;    // the collapse risk note counts both, as before
  if(P.toxicity_scoring == "penalty") penalty += tox_penalty;
  double sum = 0;
  for(auto &p : parts) sum += p.get<double>();
  double total = std::max(0.0, sum - penalty);
  double news_pts = std::min(total, std::max(0.0, parts["DT_Catalyst"].get<double>() - (earnings.empty() ? 0 : P.dt_catalyst_earnings)));
  std::string risk = (risk_penalty >= P.dt_high_risk_penalty || (double)warnings.size() >= P.dt_high_risk_warnings) ? "High"
                     : !warnings.empty() ? "Moderate" : "Low";
  json sessions = json::array();
  if((ext && *ext >= P.dt_pre_market_ext) || earnings == "before open" || earnings == "yesterday after close") sessions.push_back("Pre-market");
  if((str(row, "Side") == "Long" && f0(row, "RVOL") >= P.dt_session_rvol) || str(row, "Breakout") == "Up" || earnings == "during the session" ||
     sessions.empty()) sessions.push_back("Market hours");
  if(earnings == "after close") sessions.push_back("After hours");
  json out = {{"Day_Trade_Score", pyround(total, 1)}, {"DT_Penalty", penalty}, {"DT_Tox_Penalty", tox_penalty}};
  out.update(parts);
  out["News_Points"] = pyround(news_pts, 1);
  out["Tech_Points"] = pyround(total - news_pts, 1);
  out["Collapse_Risk"] = risk;
  out["Warnings"] = warnings;
  out["Sessions"] = sessions;
  return out;
}

inline json entry_style(const Row &row, const Row &plan, const std::string &selloff = "") {
  opt buy1 = f(plan, "Buy_Start"), add = f(plan, "Add_Price"), stop = f(plan, "Stop_Exit");
  if(!buy1) return {{"Entry_Style", ""}, {"Entry_Style_Note", ""}};
  if(selloff == "Exhausted")
    return {{"Entry_Style", "Hold off"},
            {"Entry_Style_Note", "Sell-off looks exhausted: no bounce edge right now. Don't start a position - wait for sellers "
                                 "to dry up and a VWAP reclaim, or move on."}};
  double score = f0(row, "Day_Trade_Score");
  opt rr = f(row, "Reward_Risk");
  bool bearish = str(row, "Direction") == "Bearish";
  bool full = str(row, "Collapse_Risk") == "Low" && score >= DT().entry_full_score && !bearish && (!rr || *rr >= DT().entry_full_rr);
  if(selloff == "Bounce likely") full = true;
  auto s2 = [](opt v) { return v ? fmtf(*v, 2) : std::string("None"); };
  if(full)
    return {{"Entry_Style", "Full size"},
            {"Entry_Style_Note", "High-conviction bounce: take your full planned size at " + s2(buy1) + " in one entry, not a "
                                 "scale-in. If it loses " + s2(stop) + " exit in full and only re-enter lower on a fresh bounce "
                                 "- never add to a loser."}};
  return {{"Entry_Style", "Scale in"},
          {"Entry_Style_Note", "Uncertain bounce: scale in to remediate your cost per share. Buy a small first piece (about a "
                               "third) at " + s2(buy1) + ", add about a third at " + s2(add) + ", keep a third for a flush toward " +
                               s2(stop) + ". A small size chunked down lowers your average cost - cost-per-share remediation, "
                               "not averaging down a full position - and the whole position still exits at " + s2(stop) + "."}};
}

// The plan sanity guard (daytrade.py plan_problem): "" when a long plan can be traded - every level over 0 and
// Stop_Exit < Buy_Start < Sell_Target_1 <= Sell_Target_2 (the levels as written, at the order tick) - else the reason. stop_raw:
// the stop before the 0.01 floor (NaN: none), so a stop under zero is not hidden by the floor (11/07 WFF: ATR 36.70
// on a 1.31 price). A row with a problem gets no plan: never listed, never traded.
inline const std::vector<std::string> &plan_levels() {
  static const std::vector<std::string> k = {"Buy_Start", "Add_Price", "Stop_Exit", "Sell_Target_1", "Sell_Target_2",
                                             "Sell_Target_3", "Sell_Target_4"};
  return k;
}
inline std::string plan_problem(const json &lv, double stop_raw = NaN) {
  auto pt = [](double x) { return fmtf(x, std::fabs(x) < 1 ? 4 : 2); };   // daytrade._pt
  std::string missing;
  for(const char *k : {"Buy_Start", "Stop_Exit", "Sell_Target_1", "Sell_Target_2"})
    if(!f(lv, k)) missing += (missing.empty() ? "" : ", ") + std::string(k);
  if(!missing.empty()) return "no " + missing;
  std::vector<std::string> why;
  if(!std::isnan(stop_raw) && stop_raw <= 0) why.push_back("stop " + pt(stop_raw) + " at or under 0");
  std::string low;
  for(const auto &k : plan_levels()) {
    opt v = f(lv, k);
    if(v && *v <= 0) low += (low.empty() ? "" : ", ") + k + " " + pt(*v);
  }
  if(!low.empty()) why.push_back("at or under 0: " + low);
  double buy = *f(lv, "Buy_Start"), stop = *f(lv, "Stop_Exit"), t1 = *f(lv, "Sell_Target_1"), t2 = *f(lv, "Sell_Target_2");
  if(stop >= buy) why.push_back("stop " + pt(stop) + " at or above the buy " + pt(buy));
  if(t1 <= buy) why.push_back("Target 1 " + pt(t1) + " at or under the buy " + pt(buy));
  if(t2 < t1) why.push_back("Target 2 " + pt(t2) + " under Target 1 " + pt(t1));
  std::string out;
  for(size_t i = 0; i < why.size(); i++) out += (i ? "; " : "") + why[i];
  return out;
}
inline void no_plan_log(const Row &r, const std::string &where, const std::string &why) {
  std::cerr << "osa_sip_run: " << str(r, "Ticker") << ": no plan (" << where << "): " << why << "\n";
}
// daytrade.py no_plan: a bad plan (plan_problem, or dt_plan's own Plan_Problem) is taken off the row (no Buy_Start: no
// list, no trade), its reason kept in Plan_Problem and logged (stderr). True when dropped.
inline bool no_plan(Row &r, const std::string &where) {
  std::string why = str(r, "Plan_Problem");
  if(why.empty() && truthy(r, "Buy_Start")) why = plan_problem(r);
  if(why.empty()) return false;
  for(const auto &k : plan_levels()) r.erase(k);
  for(const char *k : {"Average_Entry", "Gain_To_Peak_Pct", "Gain_To_T2_From_Average_Pct", "Risk_From_Average_Pct",
                       "Reward_Risk", "Resistance", "Entry_Style", "Entry_Style_Note", "Exit_Rules"}) r.erase(k);
  r["Plan_Problem"] = why;
  no_plan_log(r, where, why);
  return true;
}

inline json dt_plan(const Row &row) {
  opt p0v = f(row, "Reference_Price");
  if(!p0v || !*p0v) p0v = f(row, "Close");
  double atr = f0(row, "ATR_14");
  auto g = [&](const std::string &k) { return std::max(f0(row, k), 0.0); };
  if(!p0v || !*p0v) return json::object();
  double p0 = *p0v;
  double buy1 = p0 * (1 - g("Dip_P40"));
  double add = std::min(p0 * (1 - g("Dip_P75")), buy1 - DT().plan_add_atr * atr);
  double stop = std::min(p0 * (1 - g("Dip_P90")), add - DT().plan_stop_atr * atr);
  double t[4];
  const char *ps[] = {"Runup_P50", "Runup_P70", "Runup_P85", "Runup_P95"};
  for(int i = 0; i < 4; i++) t[i] = p0 * (1 + g(ps[i]));
  t[0] = std::max(t[0], buy1 + DT().plan_t1_atr * atr);
  for(int i = 1; i < 4; i++) t[i] = std::max(t[i], t[i - 1] + DT().plan_t_step_atr * atr);
  double avg = (buy1 + add) / 2;
  std::vector<double> res;
  for(const char *k : {"High_20", "High_52W", "PM_High"}) {
    opt v = f(row, k);
    if(v && *v && t[0] < *v && *v < t[3]) res.push_back(*v);
  }
  std::sort(res.begin(), res.end());
  json out = {{"Reference_Price", r4or2(p0)}, {"Buy_Start", r4or2(buy1)}, {"Add_Price", r4or2(add)},
              {"Stop_Exit", r4or2(std::max(stop, 0.0001))}, {"Average_Entry", r4or2(avg)}};   // daytrade.tick_round (one tick floor)
  for(int i = 0; i < 4; i++) out["Sell_Target_" + std::to_string(i + 1)] = r4or2(t[i]);
  std::string why = plan_problem(out, stop);
  if(!why.empty()) return json{{"Plan_Problem", why}};
  out["Gain_To_Peak_Pct"] = pyround(t[3] / buy1 - 1, 4);
  out["Gain_To_T2_From_Average_Pct"] = pyround(t[1] / avg - 1, 4);
  out["Risk_From_Average_Pct"] = pyround(1 - stop / avg, 4);
  out["Resistance"] = res.empty() ? NaN : pyround(res[0], 2);
  double risk = avg - stop;
  out["Reward_Risk"] = risk > 0 ? pyround((t[1] - avg) / risk, 2) : NaN;
  out.update(entry_style(row, out));
  return out;
}

inline std::string day_text(int d) {                // f"{day:%a %b} {day.day}"
  struct tm t{};
  t.tm_year = d / 10000 - 1900; t.tm_mon = d / 100 % 100 - 1; t.tm_mday = d % 100; t.tm_wday = weekday(d) == 6 ? 0 : weekday(d) + 1;
  char b[32];
  strftime(b, sizeof(b), "%a %b", &t);
  return std::string(b) + " " + std::to_string(d % 100);
}

inline json exit_rules(const Row &row, int session_day) {
  json rules = json::array();
  rules.push_back("EXIT the whole position if it trades below " + fmtf(num_or_nan(get(row, "Stop_Exit")), 2) +
                  " - never add below it: " + fmtf(num_or_nan(get(row, "Add_Price")), 2) + " is the lowest cost-remediation add, "
                  "past the stop the trade is wrong, not cheaper.");
  rules.push_back("After Target 2 (" + fmtf(num_or_nan(get(row, "Sell_Target_2")), 2) + ") move the stop up to your blended "
                  "cost (" + fmtf(num_or_nan(get(row, "Average_Entry")), 2) + "): never let a winner turn into a loss.");
  if(auto r = f(row, "Resistance"); r && *r)
    rules.push_back("Expect sellers near " + fmtf(*r, 2) + " (recent high): take profits into it.");
  bool ah = false;
  const json &s = get(row, "Sessions");
  if(s.is_array()) for(auto &x : s) if(x == "After hours") ah = true;
  rules.push_back("It is a day trade: be out " + std::string(ah ? "by 7:55 PM (after hours)" : "by 3:55 PM") + " on " +
                  day_text(session_day) + ", win or lose.");
  return rules;
}

struct Pool {                                 // the rows of one list and their 5 minute bars
  std::vector<Row> rows;
  std::map<std::string, Frame> bars;          // by ticker; present = the row has bars (possibly empty)
  const Frame *bars_of(const Row &r) const {
    auto it = bars.find(str(r, "Ticker"));
    return it == bars.end() ? nullptr : &it->second;
  }
};

inline opt session_move(const Row &r, const std::string &phase, const Pool &P) {
  opt m = phase == "pre" ? f(r, "PM_Change") : phase == "post" ? f(r, "AH_Change") : std::nullopt;
  if(m) return m;
  const Frame *b = P.bars_of(r);
  if(phase == "post" && b && !b->empty()) return std::nullopt;
  return f(r, "Gainer_Change");
}

struct DTSettings {
  json st;
  double num(const char *k, double d) const { return jnum(st, k, d); }
  bool flag(const char *k, bool d) const { return jbool(st, k, d); }
  std::string text(const char *k, const std::string &d) const { return jstr(st, k, d); }
};

// daytrade.is_pick: Pick_Source text (a missing column is NaN: not a pick)
inline bool is_pick(const Row &r) { const json &v = get(r, "Pick_Source"); return v.is_string() && !v.get<std::string>().empty(); }

inline double price_floor(const Row &r, const DTSettings &S) {
  double fl = S.num("min_price", 0.0);
  if(S.flag("news_hot", true) && up_rating_of(r)) fl = std::min(fl, S.num("news_min_price", fl));
  if(f(r, "Gainer_Change") || is_pick(r)) fl = std::min(fl, S.num("gainers_min_price", fl));   // a pick: as a gainer
  return fl;
}
inline bool news_blocked(const Row &r, const DTSettings &S) {
  return S.flag("news_hot", true) && S.flag("news_hot_block_down", true) && down_rating_of(r);
}

using Ids = std::vector<size_t>;              // indices into Pool::rows (Python: the same dict objects)

inline void sort_by(Ids &v, const Pool &P, const std::string &key) {
  std::stable_sort(v.begin(), v.end(), [&](size_t a, size_t b) {
    double x = f0(P.rows[a], key), y = f0(P.rows[b], key);
    if(x != y) return x > y;
    return str(P.rows[a], "Ticker") < str(P.rows[b], "Ticker");
  });
}

// daytrade.session_gainer_slots: session_gainer_slots, or daytrade_gainer_slots when negative (the default)
inline int session_gainer_slots(const DTSettings &S) {
  double v = S.num("session_gainer_slots", -1);
  return v < 0 ? (int)S.num("daytrade_gainer_slots", 0) : (int)v;
}

// daytrade.hold_gainer_slots: the day list (slots = daytrade_gainer_slots, key Day_Trade_Score) and the
// pre-market / after-hours session lists (slots = session_gainer_slots, key Session_Score, min_move =
// session_gainer_min_move, gainers screen stocks only)
// daytrade.provisional_bar: today's daily bar so far from the 5 minute bars (US Eastern): open = today's first bar,
// high / low / close / volume through the latest bar (NaN skipped, as pandas)
struct ProvBar { std::string date; double o = NaN, h = NaN, l = NaN, c = NaN, v = 0; };
inline std::optional<ProvBar> provisional_bar(const Frame &bars, const Clock &c) {
  ProvBar pb;
  bool on = false;
  for(const IBar &b : bars) {
    if(b.day != c.day) continue;
    if(!on) { pb.o = b.o; on = true; }
    if(b.h == b.h && !(pb.h >= b.h)) pb.h = b.h;
    if(b.l == b.l && !(pb.l <= b.l)) pb.l = b.l;
    pb.c = b.c;
    if(b.v == b.v) pb.v += b.v;
  }
  if(!on) return std::nullopt;
  pb.date = ymd_iso(c.day);
  return pb;
}

// daytrade.open_carry_move: a regular-session run before any of today's regular bars is complete (the 9:30 run): the
// last price against the previous session's regular close; else none
inline opt open_carry_move(const Frame &bars, const Clock &c, int interval_min) {
  if(bars.empty() || c.minute < 570 || c.minute >= c.close) return std::nullopt;   // A276: the day's close
  bool on = false;
  double last = NaN, prev = NaN;
  for(const IBar &b : bars) {
    if(b.day == c.day) {
      on = true; last = b.c;
      if(b.minute >= 570 && b.minute + interval_min <= c.minute) return std::nullopt;
    } else if(b.day < c.day && b.minute >= 570 && b.minute < close_min(b.day)) prev = b.c;
  }
  if(!on || !(prev == prev)) return std::nullopt;
  if(!prev) return std::nullopt;
  return last / prev - 1;
}
inline int interval_minutes(const std::string &iv) {
  std::string d;
  for(char ch : iv) if(std::isdigit((unsigned char)ch)) d += ch;
  return d.empty() ? 5 : std::stoi(d);
}

inline Ids hold_gainer_slots(Ids keep, const Ids &pool, Pool &P, const std::string &phase, const DTSettings &S,
                             int slots = -1, const std::string &key = "Day_Trade_Score", double min_move = NaN,
                             bool screened_only = false) {
  if(slots < 0) slots = (int)S.num("daytrade_gainer_slots", 0);
  int top = (int)S.num("daytrade_top", 10);
  // the 9:30 run: the pre-market gainer spots carry over by the move to the open (_carry_move, open_gainer_carry)
  bool carry = phase == "regular" && DT().open_gainer_carry;
  if(slots <= 0 || (phase == "regular" && !carry)) return keep;
  auto move = [&](const Row &r) { return carry ? f(r, "_carry_move") : session_move(r, phase, P); };
  double floor = min_move == min_move ? min_move : S.num("movers_min_change", 0.02);
  Ids ranked;
  for(size_t i : pool)
    if(truthy(P.rows[i], "Buy_Start") && move(P.rows[i]).value_or(0) >= floor &&
       (!screened_only || f(P.rows[i], "Gainer_Change"))) ranked.push_back(i);
  std::stable_sort(ranked.begin(), ranked.end(), [&](size_t a, size_t b) {
    double x = *move(P.rows[a]), y = *move(P.rows[b]);
    if(x != y) return x > y;
    return str(P.rows[a], "Ticker") < str(P.rows[b], "Ticker");
  });
  Ids held(ranked.begin(), ranked.begin() + std::min<size_t>(ranked.size(), (size_t)std::min(slots, top)));
  if(held.empty()) return keep;
  std::string label = phase == "post" ? "After hours" : "Pre-market";
  for(size_t i : held) {
    Row &r = P.rows[i];
    r["Gainer_Slot"] = true;
    json s = json::array({label});
    if(r["Sessions"].is_array()) for(auto &x : r["Sessions"]) if(x != label) s.push_back(x);
    r["Sessions"] = s;
  }
  std::set<size_t> hs(held.begin(), held.end());
  Ids others;
  for(size_t i : keep) if(!hs.count(i)) others.push_back(i);
  sort_by(others, P, key);
  Ids out = held;
  for(size_t k = 0; k < others.size() && (int)k < std::max(0, top - (int)held.size()); k++) out.push_back(others[k]);
  sort_by(out, P, key);
  return out;
}

inline Ids hold_news_slots(Ids keep, const Ids &cands, Pool &P, const std::string &key, const DTSettings &S) {
  int slots = (int)S.num("daytrade_news_slots", 0), top = (int)S.num("daytrade_top", 10);
  if(slots <= 0 || !S.flag("news_hot", true)) return keep;
  double floor = S.num("news_hot_min_score", 35.0);
  Ids hot;
  for(size_t i : cands) {
    const Row &r = P.rows[i];
    if(up_rating_of(r) && truthy(r, "Buy_Start") && f0(r, key) >= floor && !news_blocked(r, S)) hot.push_back(i);
  }
  std::stable_sort(hot.begin(), hot.end(), [&](size_t a, size_t b) {
    int x = NEWS_SCORES.at(str(P.rows[a], "News_Hot_Rating")), y = NEWS_SCORES.at(str(P.rows[b], "News_Hot_Rating"));
    if(x != y) return x > y;
    double u = f0(P.rows[a], key), v = f0(P.rows[b], key);
    if(u != v) return u > v;
    return str(P.rows[a], "Ticker") < str(P.rows[b], "Ticker");
  });
  if((int)hot.size() > std::min(slots, top)) hot.resize((size_t)std::min(slots, top));
  if(hot.empty()) return keep;
  for(size_t i : hot) P.rows[i]["News_Slot"] = true;
  std::set<size_t> hs(hot.begin(), hot.end());
  Ids fixed, others;
  for(size_t i : keep) if(truthy(P.rows[i], "Gainer_Slot") && !hs.count(i)) fixed.push_back(i);
  for(size_t i : keep) if(!hs.count(i) && !truthy(P.rows[i], "Gainer_Slot")) others.push_back(i);
  sort_by(others, P, key);
  Ids out = hot;
  out.insert(out.end(), fixed.begin(), fixed.end());
  for(size_t k = 0; k < others.size() && (int)k < std::max(0, top - (int)hot.size() - (int)fixed.size()); k++) out.push_back(others[k]);
  if((int)out.size() > top) out.resize((size_t)top);
  sort_by(out, P, key);
  return out;
}

// daytrade.hold_pick_slots: up to sip.pick_slots hot picks NOT already on the list, with a plan that passed the gate,
// hold a spot (manual first, then priority, then score); each takes the place of the lowest scored pick holding no spot
inline Ids hold_pick_slots(Ids keep, const Ids &cands, Pool &P, const std::string &key, const DTSettings &S) {
  int slots = (int)DT().pick_slots, top = (int)S.num("daytrade_top", 10);
  if(slots <= 0) return keep;
  double floor = DT().pick_min_score;
  std::set<size_t> kept(keep.begin(), keep.end());
  Ids picks;
  for(size_t i : cands) {
    const Row &r = P.rows[i];
    if(is_pick(r) && !kept.count(i) && truthy(r, "Buy_Start") && f0(r, key) >= floor && !news_blocked(r, S)) picks.push_back(i);
  }
  auto manual = [&](size_t i) { return str(P.rows[i], "Pick_Source").rfind("manual:", 0) == 0; };
  std::stable_sort(picks.begin(), picks.end(), [&](size_t a, size_t b) {
    bool ma = manual(a), mb = manual(b);
    if(ma != mb) return ma;
    double x = f0(P.rows[a], "Pick_Priority"), y = f0(P.rows[b], "Pick_Priority");
    if(x != y) return x > y;
    double u = f0(P.rows[a], key), v = f0(P.rows[b], key);
    if(u != v) return u > v;
    return str(P.rows[a], "Ticker") < str(P.rows[b], "Ticker");
  });
  if((int)picks.size() > std::min(slots, top)) picks.resize((size_t)std::min(slots, top));
  if(picks.empty()) return keep;
  for(size_t i : picks) P.rows[i]["Pick_Slot"] = true;
  auto held = [&](size_t i) { return truthy(P.rows[i], "Gainer_Slot") || truthy(P.rows[i], "News_Slot") || truthy(P.rows[i], "Pick_Slot"); };
  Ids fixed, others;
  for(size_t i : keep) if(held(i)) fixed.push_back(i);
  for(size_t i : keep) if(!held(i)) others.push_back(i);
  sort_by(others, P, key);
  Ids out = picks;
  out.insert(out.end(), fixed.begin(), fixed.end());
  for(size_t k = 0; k < others.size() && (int)k < std::max(0, top - (int)picks.size() - (int)fixed.size()); k++) out.push_back(others[k]);
  if((int)out.size() > top) out.resize((size_t)top);
  sort_by(out, P, key);
  return out;
}

inline Ids tech_gate(const Ids &rows, Pool &P, const std::string &phase, const DTSettings &S, const TechSettings &ts,
                     const Clock &c) {
  Ids keep;
  for(size_t i : rows) {
    Row &r = P.rows[i];
    std::string tp = r.contains("_tech_phase") ? str(r, "_tech_phase") : phase;
    if(!r.contains("Tech_Pass") || tp != phase) {
      r.update(tech_evaluate(r, phase, ts, (int64_t)c.now_s, c.day, P.bars_of(r)));
      r["_tech_phase"] = phase;
    }
    if(truthy(r, "Tech_Pass") || !ts.gate) keep.push_back(i);
  }
  return keep;
}

inline json session_score(const Row &r, const std::string &phase, const Pool &P) {
  opt move = session_move(r, phase, P);
  std::string e = truthy(r, "Earnings_Timing") ? pystr(get(r, "Earnings_Timing")) : "";
  double mp = (move && *move > 0) ? steps(move, DT().session_move_steps) : 0.0;
  bool cat = phase == "pre" ? (e == "before open" || e == "yesterday after close") : e == "after close";
  const json &ds = r.contains("Day_Score") ? r["Day_Score"] : get(r, "Day_Trade_Score");
  double base = DT().session_day_weight * f(ds).value_or(0);
  double total = pyround(std::min(100.0, base + mp + (cat ? DT().session_catalyst : 0.0)), 1);
  double news = pyround(std::min(total, DT().session_news_weight * f0(r, "News_Points")), 1);
  return {{"Session_Score", total}, {"Session_Move", move ? json(*move) : json(nullptr)}, {"News_Points", news},
          {"Tech_Points", pyround(total - news, 1)}};
}

// x_score (settings, ticker -> 0..100; a core with sel_universe hourly_volume: 100 g / (g + 1) of each stock's hourly
// volume growth g, sip_hv_universe.h): the rank in place of the score; a stock it does not name ranks 0. Absent: the
// scores as they are.
inline void x_score(Row &r, const DTSettings &S, const char *key) {
  auto it = S.st.find("x_score");
  if(it == S.st.end() || !it->is_object()) return;
  auto v = it->find(str(r, "Ticker"));
  r[key] = v != it->end() && v->is_number() ? v->get<double>() : 0.0;
}

inline json session_levels(const Row &r, const std::string &phase) {
  std::string p = ext_prefix(phase);
  opt ref = f(r, p + "_Last");
  if(!ref || !*ref) return json::object();
  opt dip = f(r, p + "_Dip_Pct"), swing = f(r, p + "_Swing_Pct");
  bool learned = dip && swing;
  const DTParams &P = DT();
  double d = dip ? *dip : P.sl_dip_share * for_(r, "Dip_P40", P.sl_dip_fallback);
  double s = swing ? *swing : P.sl_swing_share * for_(r, "Runup_P50", P.sl_swing_fallback);
  d = std::min(std::max(d, P.sl_dip_min), P.sl_dip_max); s = std::min(std::max(s, P.sl_swing_min), P.sl_swing_max);
  double buy1 = *ref * (1 - d), stop = buy1 * (1 - std::max(P.sl_stop_swing * s, P.sl_stop_min)), add = buy1 - P.sl_add * (buy1 - stop);
  double t[4] = {buy1 * (1 + P.sl_targets[0] * s), buy1 * (1 + P.sl_targets[1] * s), buy1 * (1 + P.sl_targets[2] * s), buy1 * (1 + P.sl_targets[3] * s)};
  double avg = (buy1 + add) / 2;
  json out = {{"Reference_Price", r4or2(*ref)}, {"Reference_Source", lower(session_label(phase))},
              {"Buy_Start", r4or2(buy1)}, {"Add_Price", r4or2(add)}, {"Stop_Exit", r4or2(std::max(stop, 0.0001))},
              {"Average_Entry", r4or2(avg)}};                                                  // daytrade.tick_round
  for(int i = 0; i < 4; i++) out["Sell_Target_" + std::to_string(i + 1)] = r4or2(t[i]);
  out["Gain_To_Peak_Pct"] = pyround(t[3] / buy1 - 1, 4);
  out["Gain_To_T2_From_Average_Pct"] = pyround(t[1] / avg - 1, 4);
  out["Risk_From_Average_Pct"] = pyround(1 - stop / avg, 4);
  out["Session_Levels"] = learned ? "learned" : "daily";
  out["Reward_Risk"] = avg > stop ? pyround((t[1] - avg) / (avg - stop), 2) : NaN;
  std::string why = plan_problem(out, stop);
  return why.empty() ? out : json{{"Plan_Problem", why}};
}

inline json session_exit_rules(const Row &r, const std::string &phase) {
  return json::array({"EXIT if it trades below " + fmtf(num_or_nan(get(r, "Stop_Exit")), 2) + ". In " + lower(session_label(phase)) +
                      " trading brokers take limit orders only and a stop order does not trigger, so sell with a limit order "
                      "at or just under the bid.",
                      "After Target 2 (" + fmtf(num_or_nan(get(r, "Sell_Target_2")), 2) + ") raise your exit to your blended cost (" +
                      fmtf(num_or_nan(get(r, "Average_Entry")), 2) + ").",
                      "Spreads are wide and volume thin: never chase, and size smaller than in the regular session.",
                      "Be out by " + session_by(phase) + ", win or lose."});
}

inline void timing(Row &r, const Frame &bars, const DTSettings &S, const Clock &c) {
  r.update(intraday_analyze(bars, r, c.day, S.text("chase_mode", "halfway"), f(r, "ATR_14"),
                            (int)S.num("intraday_lookback_days", 10)));
  const json &so = get(r, "Selloff_Type");
  r.update(entry_style(r, r, so.is_string() ? so.get<std::string>() : ""));
}

// daytrade.session_list on the build's bar pool (copies of its rows)
// daytrade.etf_spot_set: the run's allowed 3x ETFs (etf_policy.allowed) when sip.etf_spots is on
inline std::set<std::string> etf_spot_set(const DTSettings &S) {
  if((int)DT().etf_spots <= 0) return {};
  EtfRule etf;
  etf.allowlist = DT().etf_allowlist; etf.denylist = DT().etf_denylist;
  etf.set_allowed(S.st.contains("etf_effective") ? S.st["etf_effective"] : json(nullptr), DT().etf_max_age_hours);
  return std::set<std::string>(etf.allow.begin(), etf.allow.end());
}
inline opt etf_move(const Row &r, const std::string &phase, const Pool &P) {
  return (phase == "pre" || phase == "post") ? session_move(r, phase, P) : f(r, "Change");
}
// daytrade.hold_etf_slots: up to sip.etf_spots allowed 3x ETFs NOT on the list, with a plan that passed the gate, no
// fresh down news, up at least sip.etf_spot_min_change this session, biggest move first; after the gainer / news /
// pick spots, never displacing one (Etf_Slot)
inline Ids hold_etf_slots(Ids keep, const Ids &cands, Pool &P, const std::string &key, const DTSettings &S,
                          const std::string &phase, const std::set<std::string> &etfs) {
  int slots = (int)DT().etf_spots, top = (int)S.num("daytrade_top", 10);
  if(slots <= 0 || etfs.empty()) return keep;
  double floor = DT().etf_spot_min_change;
  std::set<size_t> kept(keep.begin(), keep.end());
  Ids cand;
  for(size_t i : cands) {
    const Row &r = P.rows[i];
    if(etfs.count(str(r, "Ticker")) && !kept.count(i) && truthy(r, "Buy_Start") &&
       etf_move(r, phase, P).value_or(0) >= floor && !news_blocked(r, S)) cand.push_back(i);
  }
  std::stable_sort(cand.begin(), cand.end(), [&](size_t a, size_t b) {
    double x = *etf_move(P.rows[a], phase, P), y = *etf_move(P.rows[b], phase, P);
    if(x != y) return x > y;
    return str(P.rows[a], "Ticker") < str(P.rows[b], "Ticker");
  });
  auto held = [&](size_t i) { return truthy(P.rows[i], "Gainer_Slot") || truthy(P.rows[i], "News_Slot") ||
                                     truthy(P.rows[i], "Pick_Slot") || truthy(P.rows[i], "Etf_Slot"); };
  Ids out = keep;
  int placed = 0;
  for(size_t ci : cand) {
    if(placed >= std::min(slots, top)) break;
    double cm = *etf_move(P.rows[ci], phase, P);
    if((int)out.size() < top) out.push_back(ci);               // an open spot
    else {      // the lowest scored pick that holds no spot and moved less than the ETF (a runner is never cut)
      Ids ord;
      for(size_t i : out) if(!held(i)) ord.push_back(i);
      sort_by(ord, P, key);
      size_t victim = SIZE_MAX;
      for(auto it = ord.rbegin(); it != ord.rend(); ++it)
        if(etf_move(P.rows[*it], phase, P).value_or(0) < cm) { victim = *it; break; }
      if(victim == SIZE_MAX) continue;
      *std::find(out.begin(), out.end(), victim) = ci;
    }
    P.rows[ci]["Etf_Slot"] = true;
    placed++;
  }
  sort_by(out, P, key);
  return out;
}

// premium_policy.listed: the nightly file's list while fresh, else the seed list, + the allowlist - the denylist
inline std::set<std::string> premium_listed(const DTSettings &S) {
  const json rec = S.st.contains("premium_effective") ? S.st["premium_effective"] : json(nullptr);
  bool fresh = rec.is_object() && !rec.empty() && !truthy(get(rec, "error")) && get(rec, "age_hours").is_number() &&
               get(rec, "age_hours").get<double>() <= DT().premium_max_age_hours;
  std::vector<std::string> src;
  if(fresh) { if(get(rec, "selected").is_array()) for(auto &t : rec["selected"]) if(t.is_string()) src.push_back(t.get<std::string>()); }
  else src = DT().premium_seed;
  for(auto &t : DT().premium_allowlist) src.push_back(t);
  std::set<std::string> out;
  for(auto &t : src) if(!EtfRule::has(DT().premium_denylist, t)) out.insert(t);
  return out;
}
// premium_policy.row_passes: Close, ATR_14 ($), Avg_Volume_20 x Close and Market_Cap (sip.premium_from_universe)
inline bool premium_row_passes(const Row &r) {
  if(!DT().premium_from_universe || EtfRule::has(DT().premium_denylist, str(r, "Ticker"))) return false;
  opt cl = f(r, "Close"), atr = f(r, "ATR_14"), vol = f(r, "Avg_Volume_20"), cap = f(r, "Market_Cap");
  if(!cl || !atr || !vol || !cap) return false;
  return *cl >= DT().premium_min_price && *atr >= DT().premium_min_atr_usd &&
         *vol * *cl >= DT().premium_min_dollar_volume && *cap >= DT().premium_min_market_cap;
}
// daytrade.tier_exempt: the spots the price tier leaves alone (sip.price_tier_exempt "gainer,news,etf,pick")
inline std::set<std::string> tier_exempt() {
  std::set<std::string> out;
  std::string cur;
  for(char ch : DT().price_tier_exempt + ",") {
    if(ch == ',') {
      size_t a = cur.find_first_not_of(" \t"), b = cur.find_last_not_of(" \t");
      if(a != std::string::npos) out.insert(cur.substr(a, b - a + 1));
      cur.clear();
    } else cur += ch;
  }
  return out;
}
// daytrade.tier_active / tier_drop: over sip.price_tier_max premium only, the allowed 3x ETFs exempt ('etf')
inline bool tier_active(const std::string &phase) {
  return DT().price_tier_max > 0 && (DT().price_tier_sessions == "all" || phase == "pre");
}
inline Ids drop_tier(const Ids &rows, const Pool &P, const std::string &phase, const std::set<std::string> &etfs) {
  if(!tier_active(phase)) return rows;
  std::set<std::string> ex = tier_exempt();
  bool etf_ok = ex.count("etf") > 0;
  Ids out;
  for(size_t i : rows) {
    const Row &r = P.rows[i];
    opt price = f(r, "Reference_Price");
    bool drop = price && *price > DT().price_tier_max && !truthy(r, "_premium") && !(etf_ok && etfs.count(str(r, "Ticker")));
    // daytrade.tier_row_exempt: a gainers screen row, an up news hot pick or a hot pick (when its kind is exempt)
    if(drop && ((ex.count("gainer") && f(r, "Gainer_Change")) || (ex.count("news") && up_rating_of(r)) ||
                (ex.count("pick") && is_pick(r)))) drop = false;
    if(!drop) out.push_back(i);
  }
  return out;
}
// daytrade.vwap_reclaim: "" when the session's finished bars end with `need` closes above the running VWAP, lows
// rising over the last need + 1 bars and the reclaim bar on more volume than the bar before it
inline std::string vwap_reclaim(const Frame *bars, const std::string &phase, const Clock &c, int need) {
  SessionBars sb = session_bars(bars ? *bars : Frame(), phase, (int64_t)c.now_s, c.day);
  if(!sb.has_session || (int)sb.session.size() < need + 1) return "too few bars for a VWAP reclaim";
  const Frame &s = sb.session;
  size_t n = s.size();
  std::vector<double> vol(n);
  std::vector<bool> above(n);
  double cv = 0, pv = 0;
  for(size_t i = 0; i < n; i++) {
    vol[i] = s[i].v == s[i].v ? s[i].v : 0.0;
    cv += vol[i];
    pv += (s[i].h + s[i].l + s[i].c) / 3 * vol[i];
    above[i] = s[i].c > (cv > 0 ? pv / cv : s[i].c);
  }
  int streak = 0;
  for(size_t k = n; k-- > 0;) { if(!above[k]) break; streak++; }
  if(streak < need) return std::to_string(streak) + " of " + std::to_string(need) + " closes above VWAP";
  for(int k = 1; k <= need; k++) if(!(s[n - k].l > s[n - k - 1].l)) return "no higher lows";
  size_t i = n - (size_t)streak;
  if(i >= 1 && !(vol[i] > vol[i - 1])) return "reclaim bar volume not rising";
  return "";
}
inline std::string premium_refusal(const Row &r, const std::string &phase, const Pool &P, const Clock &c) {
  opt move = etf_move(r, phase, P);
  if(move && *move >= 0) return "";
  return vwap_reclaim(P.bars_of(r), phase, c, (int)DT().premium_vwap_closes);
}
inline double premium_rank(const Row &r, const std::string &key) {
  opt buy = f(r, "Buy_Start"), t1 = f(r, "Sell_Target_1");
  double rng = (buy && t1) ? std::max(0.0, *t1 - *buy) : 0.0;
  return f0(r, key) + DT().premium_range_points * std::min(rng, DT().premium_range_cap_usd);
}
static const char *PREMIUM_NOTE = "Premium long: VWAP reclaim on rising volume and higher lows; the stop is under the last higher low";
// daytrade.premium_long: up this session, the VWAP reclaim (vwap_reclaim), the plan's room to Target 1; the plan with
// the entry at the VWAP (the plan's dip entry when higher, never over the last close) and the stop under the last
// higher low by sip.premium_stop_atr x the bars' average range or premium_stop_daily_atr x ATR_14 (the wider), off a
// whole or half dollar
inline std::pair<std::string, json> premium_long(const Row &r, const std::string &phase, const Pool &P, const Clock &c,
                                                 bool day_list) {
  opt move = etf_move(r, phase, P);
  if(!move || *move <= 0) return {"not up this session", json::object()};
  std::string why = vwap_reclaim(P.bars_of(r), phase, c, (int)DT().premium_vwap_closes);
  if(!why.empty()) return {why, json::object()};
  const Frame *bp = P.bars_of(r);
  SessionBars sb = session_bars(bp ? *bp : Frame(), phase, (int64_t)c.now_s, c.day);
  const Frame &s = sb.session;
  size_t n = s.size();
  double cv = 0, pv = 0;
  for(size_t i = 0; i < n; i++) {
    double v = s[i].v == s[i].v ? s[i].v : 0.0;
    cv += v;
    pv += (s[i].h + s[i].l + s[i].c) / 3 * v;
  }
  double last = s[n - 1].c, vwap = cv > 0 ? pv / cv : last;
  json lv;
  if(day_list) {
    Row b = r;
    b["Reference_Price"] = last;
    lv = dt_plan(b);
    if(lv.empty()) return {"no plan", json::object()};
  } else {
    lv = json::object();
    for(const char *k : {"Sell_Target_1", "Sell_Target_2", "Sell_Target_3", "Sell_Target_4", "Buy_Start"}) lv[k] = get(r, k);
  }
  double t[4];
  for(int i = 0; i < 4; i++) {
    opt v = f(lv, "Sell_Target_" + std::to_string(i + 1));
    if(!v) return {"no plan", json::object()};
    t[i] = *v;
  }
  opt pb = f(lv, "Buy_Start");
  if(!pb) return {"no plan", json::object()};
  double buy = pyround(std::min(last, std::max(*pb, vwap)), 2);
  size_t k = std::min((size_t)12, n);
  double rng = 0;
  for(size_t i = n - k; i < n; i++) rng += s[i].h - s[i].l;
  double pad = std::max(DT().premium_stop_atr * (rng / (double)k), DT().premium_stop_daily_atr * f0(r, "ATR_14"));
  double stop = pyround(std::min(s[n - 2].l, buy) - pad, 2);
  double whole = std::floor(stop * 2 + 0.5) / 2;
  if(std::fabs(stop - whole) < 0.05) stop = pyround(whole - 0.07, 2);
  if(stop <= 0 || stop >= buy) return {"no room for an intraday stop", json::object()};
  double room = t[0] - buy;
  if(room < DT().premium_min_room_usd) return {fmtf(room, 2) + " dollars to Target 1", json::object()};
  double add = pyround(buy - DT().sl_add * (buy - stop), 2);
  double avg = pyround((buy + add) / 2, 2);
  json out = {{"Buy_Start", buy}, {"Add_Price", add}, {"Stop_Exit", stop}, {"Average_Entry", avg}};
  for(int i = 0; i < 4; i++) out["Sell_Target_" + std::to_string(i + 1)] = t[i];
  out["Gain_To_Peak_Pct"] = pyround(t[3] / buy - 1, 4);
  out["Gain_To_T2_From_Average_Pct"] = pyround(t[1] / avg - 1, 4);
  out["Risk_From_Average_Pct"] = pyround(1 - stop / avg, 4);
  out["Reward_Risk"] = avg > stop ? pyround((t[1] - avg) / (avg - stop), 2) : NaN;
  if(day_list) { out["Reference_Price"] = lv["Reference_Price"]; out["Resistance"] = lv["Resistance"]; }
  return {"", out};
}
// daytrade._regime_read: last close over the session VWAP, the move from the last regular close, the bars since the
// session low, the closes in a row over the VWAP
struct RegimeRead { bool above = false; opt move; int low_age = 0, low_i = 0, streak = 0; };
inline std::optional<RegimeRead> regime_read(const Frame *bars, const std::string &phase, const Clock &c) {
  SessionBars sb = session_bars(bars ? *bars : Frame(), phase, (int64_t)c.now_s, c.day);
  if(!sb.has_session || sb.session.empty()) return std::nullopt;
  const Frame &s = sb.session;
  size_t n = s.size(), low_i = 0;
  std::vector<bool> above(n);
  double cv = 0, pv = 0;
  for(size_t i = 0; i < n; i++) {
    double v = s[i].v == s[i].v ? s[i].v : 0.0;
    cv += v;
    pv += (s[i].h + s[i].l + s[i].c) / 3 * v;
    above[i] = s[i].c > (cv > 0 ? pv / cv : s[i].c);
    if(s[i].l < s[low_i].l) low_i = i;
  }
  RegimeRead r;
  for(size_t k = n; k-- > 0;) { if(!above[k]) break; r.streak++; }
  r.above = above[n - 1];
  if(sb.prev_close && *sb.prev_close) r.move = s[n - 1].c / *sb.prev_close - 1;
  r.low_age = (int)(n - 1 - low_i);
  r.low_i = (int)low_i;
  return r;
}
inline std::string regime_pct(opt v) { return v ? fmtpf(100 * *v, 2) + "%" : "n/a"; }
struct Regime { bool allowed = true; std::string text; };
// daytrade.OPENING_MINUTES / OPENING_READ: a session's first 5 minutes (04:00, 09:30, 16:00), before its first 5
// minute bar closes: the same day's session before it is read instead, and the text's note
static const int REGIME_OPENING_MINUTES = 5;
static const std::map<std::string, std::pair<std::string, std::string>> REGIME_OPENING_READ = {
  {"pre", {"", "(opening: no closed bar yet)"}}, {"regular", {"pre", "(opening: pre-market bars)"}},
  {"post", {"regular", "(opening: regular session bars)"}}};
// daytrade.premium_regime: SPY over VWAP, the premium names' breadth over VWAP, no crash day (or a group reclaim);
// the opening (no symbol with a closed bar of this session today, in its first 5 minutes): 09:30 reads this
// morning's pre-market, 16:00 today's regular session, 04:00 none; a symbol without bars there still reads none
// (a missing SPY feed: "SPY no bars")
inline Regime premium_regime(const std::map<std::string, Frame> &regime_bars, const Pool &P, const std::string &phase,
                             const Clock &c) {
  const DTParams &D = DT();
  std::map<std::string, std::optional<RegimeRead>> reads, prem;
  auto read_all = [&](const std::string &ph) {
    reads.clear(); prem.clear();
    for(auto &kv : regime_bars) reads[kv.first] = regime_read(&kv.second, ph, c);
    for(auto &r : P.rows) {
      std::string t = str(r, "Ticker");
      if(truthy(r, "_premium") && !prem.count(t)) prem[t] = regime_read(P.bars_of(r), ph, c);
    }
  };
  read_all(phase);
  std::string opening;
  auto oit = REGIME_OPENING_READ.find(phase);
  int since = oit != REGIME_OPENING_READ.end() ? c.minute - SPANS.at(phase).first : -1;
  bool none = true;
  for(auto &kv : reads) if(kv.second) none = false;
  for(auto &kv : prem) if(kv.second) none = false;
  if(since >= 0 && since < REGIME_OPENING_MINUTES && none) {
    opening = oit->second.second;
    if(!oit->second.first.empty()) read_all(oit->second.first);
  }
  std::vector<std::string> names;
  for(auto &kv : prem) if(kv.second) names.push_back(kv.first);
  std::optional<RegimeRead> spy = reads.count("SPY") ? reads["SPY"] : std::nullopt;
  int above_n = 0;
  for(auto &t : names) if(prem[t]->above) above_n++;
  opt breadth = names.empty() ? std::nullopt : opt((double)above_n / (double)names.size());
  std::map<std::string, RegimeRead> pool_reads;
  for(auto &kv : prem) if(kv.second) pool_reads[kv.first] = *kv.second;
  for(auto &kv : reads) if(kv.second) pool_reads[kv.first] = *kv.second;
  std::vector<std::string> crowd;
  for(auto &kv : pool_reads) if(std::find(D.premium_crowded.begin(), D.premium_crowded.end(), kv.first) != D.premium_crowded.end())
    crowd.push_back(kv.first);
  std::vector<double> moves;
  for(auto &t : crowd) if(pool_reads[t].move) moves.push_back(*pool_reads[t].move);
  std::sort(moves.begin(), moves.end());
  opt med;
  if(!moves.empty()) {
    size_t m = moves.size() / 2;
    med = moves.size() % 2 ? moves[m] : (moves[m - 1] + moves[m]) / 2;
  }
  int low_n = 0, reclaim_n = 0;
  for(auto &t : crowd) {
    // a synchronized low: in the last sync_bars bars AND after the session's first bar (the opening bar's low is not
    // a new low: 11/09 09:35 / 16:05 "lows 13, crash sync lows" on an up open)
    if(pool_reads[t].low_age < (int)D.premium_regime_sync_bars && pool_reads[t].low_i > 0) low_n++;
    if(pool_reads[t].streak >= (int)D.premium_vwap_closes) reclaim_n++;
  }
  double thr = D.premium_regime_breadth;
  std::vector<std::string> crash;
  if(spy && spy->move && *spy->move <= D.premium_regime_spy_crash) crash.push_back("SPY");
  if(med && *med <= D.premium_regime_group_crash) crash.push_back("group");
  if(crowd.size() >= 3 && (double)low_n / (double)crowd.size() >= D.premium_regime_sync_share) crash.push_back("sync lows");
  bool reclaim = !crowd.empty() && (double)reclaim_n / (double)crowd.size() >= thr;
  bool spy_ok = spy && (spy->above || (D.premium_regime_spy == "up_or_vwap" && spy->move && *spy->move > 0));
  bool ok = spy_ok && breadth && *breadth >= thr && (crash.empty() || reclaim);
  bool on = D.premium_regime == "on";
  Regime g;
  g.allowed = ok || !on;
  std::string cr;
  for(size_t i = 0; i < crash.size(); i++) cr += (i ? "+" : "") + crash[i];
  g.text = D.premium_regime + " " + (g.allowed ? "allowed" : "blocked") + " (" + (ok ? "pass" : "fail") + "): SPY " +
           (!spy ? std::string("no bars") : std::string(spy->above ? "over" : "under") + " VWAP " + regime_pct(spy->move)) +
           ", breadth " + std::to_string(above_n) + "/" + std::to_string(names.size()) + ", crowd " +
           std::to_string(crowd.size()) + " median " + regime_pct(med) + " lows " + std::to_string(low_n) + ", crash " +
           (cr.empty() ? std::string("no") : cr) +
           (!crash.empty() && reclaim ? " (group reclaim " + std::to_string(reclaim_n) + ")" : std::string()) +
           (opening.empty() ? std::string() : " " + opening);
  return g;
}
// daytrade.premium_open: no reserved premium spots before sip.premium_start (US Eastern HH:MM; "" = any time)
inline bool premium_open(const Clock &c) {
  const std::string &s = DT().premium_start;
  if(s.size() < 5) return true;
  return c.minute >= std::atoi(s.substr(0, 2).c_str()) * 60 + std::atoi(s.substr(3, 2).c_str());
}
// daytrade.premium_reserved: the Day and Pre-market lists' reserved premium spots (0 = the old rule)
inline int premium_reserved(const std::string &label) {
  return (label == "day" || label == "pre") ? (int)DT().premium_spots_reserved : 0;
}
// daytrade.hold_premium_slots: up to sip.premium_spots premium stocks NOT on the list, with a plan that passed the
// gate, no fresh down news, long only (premium_refusal), best premium_rank first; after the gainer / news / pick / ETF
// spots, the ETF spots' rule (an open spot, else the lowest scored unheld pick that moved less), Premium_Slot
// With sip.premium_spots_reserved > 0 (the Day and Pre-market lists): every premium row of `ungated` takes the premium
// long check instead of the gate and gets its plan; the first reserved ones take an open spot or the lowest scored
// unheld pick's place whatever it moved, the rest (up to premium_spots in all) the old rule
inline Ids hold_premium_slots(Ids keep, const Ids &cands, Pool &P, const std::string &key, const DTSettings &S,
                              const std::string &phase, const Clock &c, const std::string &label = "",
                              const Ids *ungated = nullptr, const Regime *regime = nullptr) {
  int slots = (int)DT().premium_spots, top = (int)S.num("daytrade_top", 10);
  int reserved = ungated ? premium_reserved(label) : 0;
  if(reserved > 0) {
    if(!premium_open(c)) return keep;                // none before sip.premium_start
    if(regime && !regime->allowed) return keep;      // the premium regime blocks the reserved mode
    int limit = std::min(std::max(slots, reserved), top);
    std::set<size_t> kept(keep.begin(), keep.end());
    struct Cand { size_t i; json lv; double rank; };
    std::vector<Cand> cand;
    for(size_t i : *ungated) {
      const Row &r = P.rows[i];
      if(!truthy(r, "_premium") || kept.count(i) || !truthy(r, "Buy_Start") || news_blocked(r, S)) continue;
      auto res = premium_long(r, phase, P, c, label == "day");
      if(!res.first.empty()) continue;
      Row m = r;
      m.update(res.second);
      cand.push_back({i, res.second, premium_rank(m, key)});
    }
    std::stable_sort(cand.begin(), cand.end(), [&](const Cand &a, const Cand &b) {
      if(a.rank != b.rank) return a.rank > b.rank;
      return str(P.rows[a.i], "Ticker") < str(P.rows[b.i], "Ticker");
    });
    auto held = [&](size_t i) { return truthy(P.rows[i], "Gainer_Slot") || truthy(P.rows[i], "News_Slot") ||
                                       truthy(P.rows[i], "Pick_Slot") || truthy(P.rows[i], "Etf_Slot") ||
                                       truthy(P.rows[i], "Premium_Slot"); };
    Ids out = keep;
    int placed = 0;
    for(auto &cd : cand) {
      if(placed >= limit) break;
      size_t ci = cd.i;
      double cm = etf_move(P.rows[ci], phase, P).value_or(0);
      if((int)out.size() < top) out.push_back(ci);               // an open spot
      else {    // a reserved spot: the lowest scored unheld pick; after them the old rule (moved less)
        Ids ord;
        for(size_t i : out) if(!held(i)) ord.push_back(i);
        sort_by(ord, P, key);
        size_t victim = SIZE_MAX;
        for(auto it = ord.rbegin(); it != ord.rend(); ++it)
          if(placed < reserved || etf_move(P.rows[*it], phase, P).value_or(0) < cm) { victim = *it; break; }
        if(victim == SIZE_MAX) continue;
        *std::find(out.begin(), out.end(), victim) = ci;
      }
      Row &r = P.rows[ci];
      r.update(cd.lv);
      json w = r.contains("Warnings") && r["Warnings"].is_array() ? r["Warnings"] : json::array();
      w.push_back(PREMIUM_NOTE);
      r["Warnings"] = w;
      r.update(entry_style(r, r));
      r["Premium_Slot"] = true;
      placed++;
    }
    sort_by(out, P, key);
    return out;
  }
  if(slots <= 0) return keep;
  std::set<size_t> kept(keep.begin(), keep.end());
  Ids cand;
  for(size_t i : cands) {
    const Row &r = P.rows[i];
    if(!truthy(r, "_premium") || kept.count(i) || !truthy(r, "Buy_Start") || news_blocked(r, S)) continue;
    if(!premium_refusal(r, phase, P, c).empty()) continue;
    cand.push_back(i);
  }
  std::stable_sort(cand.begin(), cand.end(), [&](size_t a, size_t b) {
    double x = premium_rank(P.rows[a], key), y = premium_rank(P.rows[b], key);
    if(x != y) return x > y;
    return str(P.rows[a], "Ticker") < str(P.rows[b], "Ticker");
  });
  auto held = [&](size_t i) { return truthy(P.rows[i], "Gainer_Slot") || truthy(P.rows[i], "News_Slot") ||
                                     truthy(P.rows[i], "Pick_Slot") || truthy(P.rows[i], "Etf_Slot") ||
                                     truthy(P.rows[i], "Premium_Slot"); };
  Ids out = keep;
  int placed = 0;
  for(size_t ci : cand) {
    if(placed >= std::min(slots, top)) break;
    double cm = etf_move(P.rows[ci], phase, P).value_or(0);
    if((int)out.size() < top) out.push_back(ci);               // an open spot
    else {
      Ids ord;
      for(size_t i : out) if(!held(i)) ord.push_back(i);
      sort_by(ord, P, key);
      size_t victim = SIZE_MAX;
      for(auto it = ord.rbegin(); it != ord.rend(); ++it)
        if(etf_move(P.rows[*it], phase, P).value_or(0) < cm) { victim = *it; break; }
      if(victim == SIZE_MAX) continue;
      *std::find(out.begin(), out.end(), victim) = ci;
    }
    P.rows[ci]["Premium_Slot"] = true;
    placed++;
  }
  sort_by(out, P, key);
  return out;
}

// daytrade.macro_tags / macro_pre_factor: the run's macro record (settings.macro_record, made by osa_sip_driver from the
// calendar at the run's time: cpp/osa_macro/macro.h run_record), copied as is, so both runs write the same strings
inline void macro_tags(Row &r, const DTSettings &S) {
  if(!S.flag("macro_tag", true)) return;
  auto it = S.st.find("macro_record");
  if(it == S.st.end() || !it->is_object()) return;
  std::string t = jstr(*it, "tag"), u = jstr(*it, "surprise");
  if(!t.empty()) r["Macro_Event"] = t;
  if(!u.empty()) r["Macro_Surprise"] = u;
}
inline double macro_pre_factor(const DTSettings &S) {
  auto it = S.st.find("macro_record");
  if(it == S.st.end() || !it->is_object()) return 1.0;
  auto f = it->find("pre_score_factor");
  if(f == it->end() || !f->is_number() || f->is_boolean()) return 1.0;
  double v = f->get<double>();
  return v > 0 && v < 1 ? v : 1.0;
}

// ---- Selection switches (docs/sip_plan.md "Selection switches") ----
// Per-core list settings (sel_*). Every default is today's list, byte for byte. Other
// default-off list settings go next to this block.
struct SelSwitches {
  std::string active_by = "avg_volume";   // sel_active_by: avg_volume | hourly_growth (which universe rows get bars)
  std::string order = "day_trade_score";  // sel_order: day_trade_score | hourly_growth | screen_rank
  double growth_pool = 150;                // sel_growth_pool: rows read for hourly growth
  bool score_floor = true;                 // sel_score_floor: the daytrade_min_score / session_min_score floor
  bool points_off = true;                  // sel_points_off: the warnings' points come off Day_Trade_Score
  bool price_tier = true;                  // sel_price_tier: the price tiers (sip.price_tier_max)
  bool held_places = true;                 // sel_held_places: the held spots (gainer, news, pick, ETF, premium)
  // the hourly volume source (sel_hv_*; off by default): stocks of the active pool whose last full hour traded far
  // over their own normal for that hour, from the bars the run already has (no request)
  std::string hv_source = "off";           // sel_hv_source: off | add (one more source) | replace (in place of the cut)
  double hv_min_rel = 3;                   // sel_hv_min_rel: the hour's shares / the same hour's mean of prior days
  double hv_lookback = 20;                 // sel_hv_lookback_days: prior days in that mean
  double hv_min_change = 0, hv_max_change = 0.10;   // sel_hv_min_change / sel_hv_max_change: the price from the last close
  double hv_min_price = 0, hv_max_price = 0;        // sel_hv_min_price / sel_hv_max_price (0: none)
  double hv_min_dollars = 50000;           // sel_hv_min_dollars: traded in that hour
  double hv_max = 10;                      // sel_hv_max: stocks per run, the highest hour-against-normal first
  double hv_min_growth = 0;                // sel_hv_min_growth: the hour's rel / the hour before's (0: not used)
  double hv_places = 0;                    // sel_hv_places: spots held for its stocks past the list's top (0: they rank)
  static SelSwitches of(const DTSettings &S) {
    SelSwitches w;
    w.active_by = S.text("sel_active_by", w.active_by);
    w.order = S.text("sel_order", w.order);
    w.growth_pool = S.num("sel_growth_pool", w.growth_pool);
    w.score_floor = S.flag("sel_score_floor", true);
    w.points_off = S.flag("sel_points_off", true);
    w.price_tier = S.flag("sel_price_tier", true);
    w.held_places = S.flag("sel_held_places", true);
    w.hv_source = S.text("sel_hv_source", w.hv_source);
    w.hv_min_rel = S.num("sel_hv_min_rel", w.hv_min_rel);
    w.hv_lookback = S.num("sel_hv_lookback_days", w.hv_lookback);
    w.hv_min_change = S.num("sel_hv_min_change", w.hv_min_change);
    w.hv_max_change = S.num("sel_hv_max_change", w.hv_max_change);
    w.hv_min_price = S.num("sel_hv_min_price", w.hv_min_price);
    w.hv_max_price = S.num("sel_hv_max_price", w.hv_max_price);
    w.hv_min_dollars = S.num("sel_hv_min_dollars", w.hv_min_dollars);
    w.hv_max = S.num("sel_hv_max", w.hv_max);
    w.hv_min_growth = S.num("sel_hv_min_growth", w.hv_min_growth);
    w.hv_places = S.num("sel_hv_places", w.hv_places);
    return w;
  }
  bool hv_on() const { return hv_source == "add" || hv_source == "replace"; }
  bool hourly() const { return active_by == "hourly_growth"; }
  bool needs_growth() const { return hourly() || order == "hourly_growth"; }
  bool screen() const { return order == "screen_rank"; }
  // the list's order key; "" = today's key for the list (Day_Trade_Score or Session_Score)
  std::string key(const std::string &today) const {
    if(order == "hourly_growth") return "Hourly_Volume_Growth";
    if(order == "screen_rank") return "Screen_Order";
    return today;
  }
};

// The hourly volume growth: H = today's volume in the last full hour, N = that hour's mean
// over up to 20 prior days, rel = H / N; growth = rel / the previous hour's rel. NaN when the
// bars do not cover both hours.
inline double hourly_volume_growth(const Frame &bars, const Clock &c, int lookback = 20) {
  int h = c.minute / 60 - 1;
  if(h < 5 || bars.empty()) return NaN;
  auto rel = [&](int hour) -> double {
    std::map<int, double> vol;               // day -> the hour's volume
    for(auto &b : bars) if(b.hour() == hour && b.v == b.v) vol[b.day] += b.v;
    auto t = vol.find(c.day);
    if(t == vol.end()) return NaN;
    std::vector<double> prior;
    for(auto &[d, v] : vol) if(d < c.day && v > 0) prior.push_back(v);
    if((int)prior.size() > lookback) prior.erase(prior.begin(), prior.end() - lookback);
    if(prior.empty()) return NaN;
    double n = 0;
    for(double v : prior) n += v;
    n /= (double)prior.size();
    return n > 0 ? t->second / n : NaN;
  };
  double a = rel(h), b = rel(h - 1);
  return (a == a && b == b && b > 0) ? a / b : NaN;
}

// The hourly volume source's reading of one stock's bars (NaN fields: the bars do not cover it). rel: the last full
// hour's shares / that hour's mean over up to `lookback` prior days; dollars: shares x close over that hour; price:
// the newest bar's close; change: price / the last regular close of a prior day - 1; growth: rel / the hour before's.
struct HourlyVolume { double rel = NaN, dollars = NaN, price = NaN, change = NaN, growth = NaN; };
inline HourlyVolume hourly_volume_of(const Frame &bars, const Clock &c, int lookback) {
  HourlyVolume o;
  int h = c.minute / 60 - 1;
  if(h < 4 || bars.empty()) return o;
  auto rel = [&](int hour, double *dollars) -> double {
    std::map<int, double> vol;
    double usd = 0;
    for(auto &b : bars)
      if(b.hour() == hour && b.v == b.v) {
        vol[b.day] += b.v;
        if(b.day == c.day && b.c == b.c) usd += b.v * b.c;
      }
    if(dollars) *dollars = usd;
    auto t = vol.find(c.day);
    if(t == vol.end()) return NaN;
    std::vector<double> prior;
    for(auto &[d, v] : vol) if(d < c.day && v > 0) prior.push_back(v);
    if((int)prior.size() > lookback) prior.erase(prior.begin(), prior.end() - lookback);
    if(prior.empty()) return NaN;
    double n = 0;
    for(double v : prior) n += v;
    n /= (double)prior.size();
    return n > 0 ? t->second / n : NaN;
  };
  double usd = NaN;
  o.rel = rel(h, &usd);
  o.dollars = usd;
  double before = h > 4 ? rel(h - 1, nullptr) : NaN;
  o.growth = (o.rel == o.rel && before == before && before > 0) ? o.rel / before : NaN;
  double prev = NaN;
  for(auto &b : bars) {
    if(b.day < c.day && b.minute >= 9 * 60 + 30 && b.minute < 16 * 60 && b.c == b.c) prev = b.c;
    if(b.day == c.day && b.minute < c.minute && b.c == b.c) o.price = b.c;
  }
  o.change = (prev == prev && prev > 0 && o.price == o.price) ? o.price / prev - 1 : NaN;
  return o;
}

inline Pool session_list(const Pool &src, const std::string &phase, const DTSettings &S, const TechSettings &ts,
                         const Clock &c, const json &corrections, Ids &order, const Regime *regime = nullptr) {
  Pool P;
  P.bars = src.bars;
  std::string p = ext_prefix(phase);
  for(auto &s : src.rows) {
    const Frame *b = src.bars_of(s);
    if(!b || b->empty() || !(f(s, p + "_Last") && *f(s, p + "_Last"))) continue;
    Row r = s;
    r["Session_Phase"] = phase;
    r["Day_Score"] = get(r, "Day_Trade_Score");
    r.erase("Gainer_Slot");                 // the day list's gainer spot: this list holds its own
    r.erase("Pick_Slot");                         // the day list's pick spot: this list holds its own
    r.erase("Etf_Slot");                          // the day list's ETF spot: this list holds its own
    r.erase("Premium_Slot");                      // the day list's premium spot: this list holds its own
    r.erase("Plan_Problem");                      // the day plan's guard reason: this list makes its own levels
    r.update(extended_profile(*b, c.day, phase, (int)S.num("intraday_lookback_days", 10)));
    json lv = session_levels(r, phase);
    if(lv.contains("Plan_Problem")) { no_plan_log(r, phase, str(lv, "Plan_Problem")); continue; }
    if(lv.empty() || !(f(lv, "Reference_Price").value_or(0) > 0) || f(lv, "Reference_Price").value_or(0) < price_floor(r, S)) continue;
    r.update(lv);
    r.update(session_score(r, phase, src));
    if(phase == "pre" && macro_pre_factor(S) != 1.0)   // a CPI 08:30 still ahead (off by default)
      r["Session_Score"] = r["Session_Score"].get<double>() * macro_pre_factor(S);
    x_score(r, S, "Session_Score");
    r["Day_Trade_Score"] = r["Session_Score"];
    if(truthy(corrections)) sip_row(r, corrections, phase);
    if(no_plan(r, phase)) continue;               // the corrected levels: the same guard
    std::string label = session_label(phase);
    json ss = json::array({label});
    if(r["Sessions"].is_array()) for(auto &x : r["Sessions"]) if(x != label) ss.push_back(x);
    r["Sessions"] = ss;
    json w = r.contains("Warnings") && r["Warnings"].is_array() ? r["Warnings"] : json::array();
    w.push_back(label + " trading: thin volume and wide spreads, limit orders only");
    r["Warnings"] = w;
    r["Exit_Rules"] = session_exit_rules(r, phase);
    r.update(entry_style(r, r));
    P.rows.push_back(r);
  }
  SelSwitches sw = SelSwitches::of(S);
  const std::string key = sw.key("Session_Score");
  double floor = sw.score_floor ? S.num("session_min_score", S.num("daytrade_min_score", 55)) : -HUGE_VAL;
  Ids cand;
  for(size_t i = 0; i < P.rows.size(); i++)
    if(!news_blocked(P.rows[i], S) && (!sw.screen() || f(P.rows[i], "Screen_Order"))) cand.push_back(i);   // screen_rank: picks only
  Ids rated = tech_gate(cand, P, phase, S, ts, c), tiered;
  {                                                  // price tiers: over sip.price_tier_max premium only (ETFs exempt)
    EtfRule etf;
    etf.allowlist = DT().etf_allowlist; etf.denylist = DT().etf_denylist;
    etf.set_allowed(S.st.contains("etf_effective") ? S.st["etf_effective"] : json(nullptr), DT().etf_max_age_hours);
    tiered = sw.price_tier ? drop_tier(rated, P, phase, std::set<std::string>(etf.allow.begin(), etf.allow.end())) : rated;
  }
  std::set<std::string> ex = tier_exempt();
  auto pick_ = [&](const char *kind) -> const Ids & { return ex.count(kind) ? rated : tiered; };
  Ids out;
  for(size_t i : tiered)
    if(f0(P.rows[i], "Session_Score") >= floor || truthy(P.rows[i], "Hourly_Volume_Source")) out.push_back(i);
  sort_by(out, P, key);
  int top = (int)S.num("daytrade_top", 10);
  if((int)out.size() > top) out.resize((size_t)top);
  if(sw.held_places) {
    out = hold_gainer_slots(out, pick_("gainer"), P, phase, S, session_gainer_slots(S), key,
                            S.num("session_gainer_min_move", 0.20), true);
    out = hold_news_slots(out, pick_("news"), P, key, S);
    out = hold_pick_slots(out, pick_("pick"), P, key, S);
    out = hold_etf_slots(out, pick_("etf"), P, key, S, phase, etf_spot_set(S));
    Ids ungated;                                     // every session row without fresh down news (premium_long)
    for(size_t i = 0; i < P.rows.size(); i++)
      if(!news_blocked(P.rows[i], S) && (!sw.screen() || f(P.rows[i], "Screen_Order"))) ungated.push_back(i);
    out = hold_premium_slots(out, tiered, P, key, S, phase, c, phase, &ungated, regime);
  }
  if(regime) for(size_t i : out) P.rows[i]["Premium_Regime"] = regime->text;
  if(premium_reserved(phase) > 0)
    for(size_t i : out) if(truthy(P.rows[i], "Premium_Slot")) P.rows[i]["Exit_Rules"] = session_exit_rules(P.rows[i], phase);
  int rank = 1;
  for(size_t i : out) {
    Row &r = P.rows[i];
    if(S.flag("intraday", true) && S.flag("intraday_timing", true)) {
      const Frame *b = P.bars_of(r);
      if(b) timing(r, *b, S, c);
    }
    r["DT_Rank"] = rank++;
    r["Session_Day"] = ymd_iso(c.day);
    macro_tags(r, S);
  }
  order = out;
  return P;
}

struct Lists {
  Pool day;                 // the bar pool (rows mutated as in Python)
  Ids keep;                 // the day list, in order
  Pool session;             // the session list's rows (pre / post), or the day list (regular)
  Ids session_order;
  bool has_session = false;
  int session_day = 0;
  std::string label, phase;
  json premium_regime;      // the premium regime's reading (daytrade.premium_regime), null when not read
};

// rows: the analyzed rows as the run's DataFrame gives them (frame_records, sorted by SIP_Score)
// bars_for(ticker, row) -> (has bars, frame, source, extrapolated): the intraday bars as quotes.resolve_bars gives them
template <class BarsFor>
inline Lists build(const std::vector<Row> &rows, const DTSettings &S, const TechSettings &ts, const Clock &c,
                   const json &corrections, BarsFor bars_for) {
  Lists L;
  auto ns = next_session(c);
  L.session_day = ns.first; L.label = ns.second;
  std::vector<Row> pool;
  EtfRule etf;                                     // only the fast 3x ETFs of the nightly list (sip_run_etf.h)
  etf.pool = DT().etf_pool_3x; etf.allowlist = DT().etf_allowlist; etf.denylist = DT().etf_denylist;
  etf.list_rule = DT().etf_list_rule;
  if(S.st.contains("etf_overrides") && S.st["etf_overrides"].is_object()) etf.overrides = S.st["etf_overrides"];
  etf.set_allowed(S.st.contains("etf_effective") ? S.st["etf_effective"] : json(nullptr), DT().etf_max_age_hours);
  std::set<std::string> premium = premium_listed(S);   // the premium list (premium_policy.py)
  SelSwitches sw = SelSwitches::of(S);
  const std::string key = sw.key("Day_Trade_Score");
  for(auto r : rows) {
    if(!etf.list_exclusion(r).empty()) continue;
    if(!(f0(r, "Close") > 0) || f0(r, "Close") < price_floor(r, S) || !(f(r, "Runup_P70") && *f(r, "Runup_P70"))) continue;
    const json &et = get(r, "Earnings_Timestamp");
    r["Earnings_Timing"] = earnings_timing(truthy(et) ? et : json(nullptr), L.session_day);
    opt cl = f(r, "Close");
    r["Reference_Price"] = cl ? json(*cl) : json(nullptr);
    r["First_Score"] = dt_score(r)["Day_Trade_Score"];
    x_score(r, S, "First_Score");
    r["_premium"] = premium.count(str(r, "Ticker")) > 0 || premium_row_passes(r);
    if(sw.screen()) { opt sr = f(r, "Screen_Rank"); if(sr && *sr == *sr && *sr > 0) r["Screen_Order"] = 1e6 - *sr; }
    pool.push_back(r);
  }
  std::stable_sort(pool.begin(), pool.end(), [](const Row &a, const Row &b) {
    double x = f0(a, "First_Score"), y = f0(b, "First_Score");
    if(x != y) return x > y;
    return str(a, "Ticker") < str(b, "Ticker");
  });
  size_t nc = std::min(pool.size(), (size_t)S.num("daytrade_candidates", 25));
  if(sw.hourly()) nc = std::min(pool.size(), (size_t)std::max(0.0, sw.growth_pool));   // cut by growth after the bars
  std::vector<size_t> chosen;
  std::set<size_t> in;
  for(size_t i = 0; i < nc; i++) { chosen.push_back(i); in.insert(i); }
  std::vector<size_t> movers;
  for(size_t i = 0; i < pool.size(); i++) if(lower(pystr(get(pool[i], "Source"))).find("mover") != std::string::npos) movers.push_back(i);
  auto mkey = [&](size_t i) { double v = for_(pool[i], "RVOL", NaN); if(v != v) v = for_(pool[i], "Pre_Score", 0); return v; };
  std::stable_sort(movers.begin(), movers.end(), [&](size_t a, size_t b) {
    double x = mkey(a), y = mkey(b);
    if(x != y) return x > y;
    return str(pool[a], "Ticker") < str(pool[b], "Ticker");
  });
  size_t nm = 0, mb = (size_t)S.num("daytrade_mover_bars", 0);
  for(size_t i : movers) { if(nm >= mb) break; if(!in.count(i)) { chosen.push_back(i); in.insert(i); nm++; } }
  for(size_t i = 0; i < pool.size(); i++) if(f(pool[i], "Gainer_Change") && !in.count(i)) { chosen.push_back(i); in.insert(i); }
  for(size_t i = 0; i < pool.size(); i++) if(up_rating_of(pool[i]) && !in.count(i)) { chosen.push_back(i); in.insert(i); }
  for(size_t i = 0; i < pool.size(); i++) if(is_pick(pool[i]) && !in.count(i)) { chosen.push_back(i); in.insert(i); }
  std::set<std::string> etfs = etf_spot_set(S);   // the ETFs that may hold an ETF spot get their bars too
  for(size_t i = 0; i < pool.size(); i++) if(etfs.count(str(pool[i], "Ticker")) && !in.count(i)) { chosen.push_back(i); in.insert(i); }
  if((int)DT().premium_spots > 0 || (int)DT().premium_spots_reserved > 0)   // the premium list gets its bars (hold_premium_slots)
    for(size_t i = 0; i < pool.size(); i++) if(premium.count(str(pool[i], "Ticker")) && !in.count(i)) { chosen.push_back(i); in.insert(i); }
  std::set<size_t> hv_only;                       // read for the hourly volume source alone (the active pool)
  if(sw.hv_on())
    for(size_t i = 0; i < pool.size() && i < (size_t)std::max(0.0, sw.growth_pool); i++)
      if(!in.count(i)) { chosen.push_back(i); in.insert(i); hv_only.insert(i); }
  Pool &P = L.day;
  for(size_t i : chosen) P.rows.push_back(pool[i]);
  std::vector<bool> by_score(P.rows.size(), false), hv_extra(P.rows.size(), false);
  for(size_t k = 0; k < chosen.size(); k++) {
    by_score[k] = chosen[k] < nc;                 // the rows that came in by the candidates cut alone
    hv_extra[k] = hv_only.count(chosen[k]) > 0;
  }

  for(auto &r : P.rows) {
    if(S.flag("intraday", true)) {
      Frame fr;
      std::string source;
      bool extrap = false;
      if(bars_for(str(r, "Ticker"), fr, source, extrap)) {
        P.bars[str(r, "Ticker")] = fr;
        r["Bars_Source"] = source;
        r["_extrapolated"] = extrap;
        if(!fr.empty()) {
          r.update(extended_hours(fr));
          opt cm = open_carry_move(fr, c, interval_minutes(S.text("intraday_interval", "5m")));
          r["_carry_move"] = cm ? json(*cm) : json(nullptr);
          if(DT().provisional_bar) {       // today's bar so far, when the daily bars end before today (pipeline.reanalyze)
            if(auto pb = provisional_bar(fr, c)) {
              json model = bars_for.reanalyze(str(r, "Ticker"), *pb);
              if(!model.is_null()) { r.update(model); r["_provisional"] = pb->date; }
            }
          }
        }
      }
    }
    opt pm = f(r, "PM_Last"), ah = f(r, "AH_Last");
    opt ref = (pm && *pm) ? pm : (ah && *ah) ? ah : std::nullopt;
    opt cl = f(r, "Close");
    r["Reference_Price"] = ref ? json(*ref) : cl ? json(*cl) : json(nullptr);
    r["Reference_Source"] = (pm && *pm) ? "pre-market" : (ah && *ah) ? "after hours" : "last close";
    r.update(dt_score(r));
    r.update(dt_plan(r));
    if(!sw.points_off) {                          // sel_points_off false: the parts' sum, no warning points off
      double sum = 0;
      for(const char *k : {"DT_Move", "DT_Volume", "DT_Catalyst", "DT_Momentum", "DT_Setup", "DT_Squeeze", "DT_Price"}) sum += f0(r, k);
      r["Day_Trade_Score"] = pyround(sum, 1);
    }
    x_score(r, S, "Day_Trade_Score");
    if(truthy(corrections) && truthy(r, "Buy_Start")) { sip_row(r, corrections, "regular"); r.update(entry_style(r, r)); }
    no_plan(r, "day");                            // the plan sanity guard: a bad plan is no plan
    r["Exit_Rules"] = truthy(r, "Buy_Start") ? exit_rules(r, L.session_day) : json::array();
  }
  if(sw.needs_growth())
    for(auto &r : P.rows) {
      const Frame *b = P.bars_of(r);
      double g = b ? hourly_volume_growth(*b, c) : NaN;
      r["Hourly_Volume_Growth"] = g == g ? json(pyround(g, 3)) : json(nullptr);
    }
  std::set<size_t> drop;
  if(sw.hourly()) {                               // the candidates cut by hourly volume growth, not First_Score
    Ids cand;
    for(size_t i = 0; i < P.rows.size(); i++) if(by_score[i]) cand.push_back(i);
    sort_by(cand, P, "Hourly_Volume_Growth");
    size_t n = std::min(cand.size(), (size_t)S.num("daytrade_candidates", 25));
    drop.insert(cand.begin() + (long)n, cand.end());
  }
  if(sw.hv_on()) {                                // the hourly volume source (sel_hv_*)
    Ids hits;
    for(size_t i = 0; i < P.rows.size(); i++) {
      const Frame *b = P.bars_of(P.rows[i]);
      if(!b) continue;
      HourlyVolume h = hourly_volume_of(*b, c, (int)sw.hv_lookback);
      if(!(h.rel >= sw.hv_min_rel) || !(h.dollars >= sw.hv_min_dollars) || !(h.price > 0) || !(h.price >= sw.hv_min_price) ||
         (sw.hv_max_price > 0 && !(h.price <= sw.hv_max_price)) || !(h.change >= sw.hv_min_change) || !(h.change <= sw.hv_max_change)) continue;
      if(sw.hv_min_growth > 0 && !(h.growth >= sw.hv_min_growth)) continue;
      P.rows[i]["Hourly_Rel_Volume"] = pyround(h.rel, 2);
      hits.push_back(i);
    }
    sort_by(hits, P, "Hourly_Rel_Volume");
    if(hits.size() > (size_t)std::max(0.0, sw.hv_max)) hits.resize((size_t)std::max(0.0, sw.hv_max));
    std::set<size_t> hit(hits.begin(), hits.end());
    for(size_t i = 0; i < P.rows.size(); i++) {
      if(hit.count(i)) { P.rows[i]["Hourly_Volume_Source"] = true; drop.erase(i); continue; }
      P.rows[i].erase("Hourly_Rel_Volume");
      if(hv_extra[i] || (sw.hv_source == "replace" && by_score[i])) drop.insert(i);
    }
  }
  if(!drop.empty()) {
    std::vector<Row> kept;
    for(size_t i = 0; i < P.rows.size(); i++) if(!drop.count(i)) kept.push_back(std::move(P.rows[i]));
    P.rows = std::move(kept);
  }
  // the premium regime (daytrade.premium_regime): SPY / QQQ / SOXX bars read as the pool's, and the pool's premium names
  std::optional<Regime> regime;
  if((int)DT().premium_spots_reserved > 0 && !DT().premium_regime_symbols.empty() && S.flag("intraday", true)) {
    std::map<std::string, Frame> rb;
    for(auto &sym : DT().premium_regime_symbols) {
      Frame fr;
      std::string source;
      bool extrap = false;
      if(bars_for(sym, fr, source, extrap)) rb[sym] = fr;
    }
    regime = premium_regime(rb, P, session_phase_of(c), c);
  }
  const Regime *rg = regime ? &*regime : nullptr;
  double minsc = sw.score_floor ? S.num("daytrade_min_score", 55) : -HUGE_VAL;
  Ids gate_in;
  for(size_t i = 0; i < P.rows.size(); i++) {
    const Row &r = P.rows[i];
    if(truthy(r, "Buy_Start") && (f0(r, "Day_Trade_Score") >= minsc || truthy(r, "News_Hot_Rating") ||
                                  !get(r, "Gainer_Change").is_null() || is_pick(r) || etfs.count(str(r, "Ticker")) ||
                                  truthy(r, "_premium") || truthy(r, "Hourly_Volume_Source"))) gate_in.push_back(i);
  }
  Ids listed = tech_gate(gate_in, P, "regular", S, ts, c);
  std::string phase = session_phase_of(c);
  std::set<size_t> every(listed.begin(), listed.end());       // price tiers: the ranked list and non-exempt spots
  Ids tiered = sw.price_tier ? drop_tier(listed, P, phase, std::set<std::string>(etf.allow.begin(), etf.allow.end())) : listed;
  std::set<size_t> okset(tiered.begin(), tiered.end());
  std::set<std::string> ex = tier_exempt();
  Ids keep, okpool, okall, xpool, xall;
  for(size_t i = 0; i < P.rows.size(); i++) {
    if(!every.count(i)) continue;
    if(sw.screen() && !f(P.rows[i], "Screen_Order")) continue;   // sel_order screen_rank: the screen's picks only
    xall.push_back(i);
    if(!news_blocked(P.rows[i], S)) xpool.push_back(i);
    if(!okset.count(i)) continue;
    okall.push_back(i);
    if(!news_blocked(P.rows[i], S)) okpool.push_back(i);
    if((f0(P.rows[i], "Day_Trade_Score") >= minsc || truthy(P.rows[i], "Hourly_Volume_Source")) && !news_blocked(P.rows[i], S))
      keep.push_back(i);
  }
  auto all_ = [&](const char *kind) -> const Ids & { return ex.count(kind) ? xall : okall; };
  sort_by(keep, P, key);
  int top = (int)S.num("daytrade_top", 10);
  if((int)keep.size() > top) keep.resize((size_t)top);
  if(sw.held_places) {
    keep = hold_gainer_slots(keep, ex.count("gainer") ? xpool : okpool, P, phase, S, -1, key);
    keep = hold_news_slots(keep, all_("news"), P, key, S);
    keep = hold_pick_slots(keep, all_("pick"), P, key, S);
    keep = hold_etf_slots(keep, all_("etf"), P, key, S, phase, etfs);
    Ids all_rows;
    for(size_t i = 0; i < P.rows.size(); i++) if(!sw.screen() || f(P.rows[i], "Screen_Order")) all_rows.push_back(i);
    keep = hold_premium_slots(keep, okall, P, key, S, phase, c, "day", &all_rows, rg);
  }
  if(sw.hv_on() && sw.hv_places > 0) {          // sel_hv_places: the hourly volume source's stocks not on the list,
                                                // after the held spots (they cut the list back to daytrade_top)
    std::set<size_t> on(keep.begin(), keep.end());
    Ids hv;
    for(size_t i : okpool) if(!on.count(i) && truthy(P.rows[i], "Hourly_Volume_Source")) hv.push_back(i);
    sort_by(hv, P, "Hourly_Rel_Volume");
    for(size_t k = 0; k < hv.size() && k < (size_t)sw.hv_places; k++) keep.push_back(hv[k]);
  }
  if(premium_reserved("day") > 0)
    for(size_t i : keep) if(truthy(P.rows[i], "Premium_Slot")) P.rows[i]["Exit_Rules"] = exit_rules(P.rows[i], L.session_day);
  if(S.flag("intraday", true) && S.flag("intraday_timing", true))
    for(size_t i : keep) { const Frame *b = P.bars_of(P.rows[i]); if(b && !b->empty()) timing(P.rows[i], *b, S, c); }
  int rank = 1;
  for(size_t i : keep) {
    Row &r = P.rows[i];
    if(rg) r["Premium_Regime"] = rg->text;
    r["DT_Rank"] = rank++;
    r["Session_Day"] = ymd_iso(L.session_day);
    r["Session_Phase"] = "regular";
    r["Day_Score"] = r["Day_Trade_Score"];
    macro_tags(r, S);
  }
  L.keep = keep;
  L.phase = phase;
  L.premium_regime = rg ? json(rg->text) : json(nullptr);
  bool weekday_ = c.wday < 5;
  if(phase != "regular" && weekday_ && S.flag("session_lists", true)) {
    L.session = session_list(P, phase, S, ts, c, corrections, L.session_order, rg);
    L.has_session = true;
  } else if(phase == "regular" && weekday_) {
    L.session = P; L.session_order = keep; L.has_session = true;
  }
  return L;
}

}  // namespace osa::sip

#endif
