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

// tam_analyze.h: one ticker's OSA TAM analysis, as osa_public's python/osa_tam pipeline.analyze_ticker builds its
// summary row: the forecast (forecast.py), the options call / put summary and the gamma squeeze check (options.py),
// the short interest and short squeeze check and the squeeze-adjusted action (squeeze.py), the bullish score
// (scoring.py). Values keep Python's types (int / float / str / bool / NaN) so the CSV and the pages read the same.
// The option contracts, the catalysts, the polyfit slope and the Black-Scholes gamma come from tam_data.h (the raw
// Yahoo reads: python/osa_yahoo/ticker_serve.py).
//
// NOTICE: Rules based estimate from public market data. It is not financial advice.

#ifndef OSA_TAM_ANALYZE_H
#define OSA_TAM_ANALYZE_H

#include "tam_core.h"
#include "tam_ind.h"
#include "tam_watchlist.h"

namespace tam {

// config.INTRADAY_INTERVALS: bars shorter than a day get the session VWAP and time stamps
inline bool intraday_interval(const std::string &i) {
  return i == "1m" || i == "2m" || i == "5m" || i == "15m" || i == "30m" || i == "60m" || i == "90m" || i == "1h";
}

struct Settings {
  std::string interval = "1d", period;           // period '' = the default for the interval
  double adx_threshold = 20.0; int score_threshold = 3, confirm_bars = 3, fresh_bars = 5, horizon = 5, plot_bars = 300;
  int option_days = 45, max_expirations = 6, unusual_volume = 500; double bullish_pc = 0.7, bearish_pc = 1.0;
  int near_days = 14; double rate = 0.04; int news_days = 7, analyst_days = 30;
  int min_bars = 60, retries = 3; double retry_wait = 2.0, request_delay = 2.0, pause = 0.0; int keep_runs = 10;
  bool charts = true; std::string site_url = "https://ocacore.com/stocks/tam";
  bool intraday() const { return intraday_interval(interval); }
  // the history to download: 5y daily, 60d intraday (7d of 1m bars), or --period
  std::string history_period() const {
    if(!period.empty()) return period;
    if(interval == "1m") return "7d";
    return intraday() ? "60d" : "5y";
  }
  J to_json() const {
    return J{{"interval", interval}, {"period", period.empty() ? J() : J(period)}, {"adx_threshold", adx_threshold}, {"score_threshold", score_threshold}, {"confirm_bars", confirm_bars},
             {"fresh_bars", fresh_bars}, {"horizon", horizon}, {"plot_bars", plot_bars}, {"option_days", option_days},
             {"max_expirations", max_expirations}, {"unusual_volume", unusual_volume}, {"bullish_pc", bullish_pc}, {"bearish_pc", bearish_pc},
             {"near_days", near_days}, {"rate", rate}, {"news_days", news_days}, {"analyst_days", analyst_days}, {"min_bars", min_bars},
             {"retries", retries}, {"retry_wait", retry_wait}, {"request_delay", request_delay}, {"pause", pause}, {"keep_runs", keep_runs},
             {"charts", charts}, {"site_url", site_url}};
  }
};

inline J F(double x) { return J(x); }                          // a Python float (NaN included)
inline J I(long long x) { return J(x); }
inline bool isnum(const J &v) { return v.is_number() && !v.is_boolean(); }
inline double dget(const J &o, const char *k) { const J &v = jget(o, k); return isnum(v) ? v.get<double>() : NAN; }
inline std::string fmt0(double v) { return fixed(v, 0); }

// ---- forecast.py
struct Forecast { J f = J::object(); int bars = 0; };

inline Forecast forecast(const Bars &b, const Analysis &a, const Settings &s, double slope20) {
  size_t n = b.size();
  size_t L = n - 1;
  // project_duration
  std::string trend = a.trend[L];
  int age = a.trend_age[L];
  // past_run_lengths: the runs of the non-Warmup bars, without the first and the ongoing one
  std::vector<std::pair<std::string, int>> runs;
  for(size_t i = 0; i < n; i++) {
    if(a.trend[i] == "Warmup") continue;
    if(runs.empty() || runs.back().first != a.trend[i]) runs.push_back({a.trend[i], 1}); else runs.back().second++;
  }
  Col lengths;
  for(size_t k = 1; k + 1 < runs.size(); k++) if(runs[k].first == trend) lengths.push_back((double)runs[k].second);
  Col survivors;
  for(double x : lengths) if(x >= age) survivors.push_back(x);
  J dur = J::object();
  dur["Trend"] = trend; dur["Trend_Age_Bars"] = I(age); dur["Past_Runs"] = I((long long)lengths.size());
  dur["Comparable_Runs"] = I((long long)survivors.size());
  dur["Median_Run_Bars"] = F(lengths.empty() ? NAN : median(lengths));
  dur["Expected_Remaining_Bars"] = F(NAN); dur["Prob_Continue"] = F(NAN); dur["Horizon_Bars"] = I(s.horizon);
  if(survivors.size() >= 3) {
    dur["Expected_Remaining_Bars"] = F(std::max(median(survivors) - age, 0.0));
    double cnt = 0; for(double x : survivors) if(x >= age + s.horizon) cnt += 1;
    dur["Prob_Continue"] = F(py_round(cnt / (double)survivors.size(), 2));
  }
  dur["Confidence"] = survivors.size() >= 15 ? "High" : survivors.size() >= 8 ? "Medium" : "Low";

  // price_targets
  double close = b.c[L], atr = a.atr[L], psar = a.psar[L];
  double range_low = NAN, range_high = NAN;
  for(size_t i = n >= 20 ? n - 20 : 0; i < n; i++) {
    if(b.l[i] == b.l[i] && (range_low != range_low || b.l[i] < range_low)) range_low = b.l[i];
    if(b.h[i] == b.h[i] && (range_high != range_high || b.h[i] > range_high)) range_high = b.h[i];
  }
  J targets = J::object();
  auto pymin = [](double x, double y) { return y < x ? y : x; };     // min(x, y): the first unless y is smaller
  auto pymax = [](double x, double y) { return y > x ? y : x; };
  if(trend == "Bullish") {
    targets["Sell_Target_1"] = F(pymax(close + atr, range_high)); targets["Sell_Target_2"] = F(close + 2 * atr);
    targets["Sell_Target_3"] = F(close + 3 * atr); targets["Buy_Target_1"] = F(a.ema20[L]); targets["Buy_Target_2"] = F(NAN);
    targets["Buy_Target_3"] = F(NAN); targets["Stop"] = F(pymin(psar, close - 2 * atr));
  } else if(trend == "Bearish") {
    targets["Buy_Target_1"] = F(pymin(close - atr, range_low)); targets["Buy_Target_2"] = F(close - 2 * atr);
    targets["Buy_Target_3"] = F(close - 3 * atr); targets["Sell_Target_1"] = F(a.ema20[L]); targets["Sell_Target_2"] = F(NAN);
    targets["Sell_Target_3"] = F(NAN); targets["Stop"] = F(pymax(psar, close + 2 * atr));
  } else {
    targets["Buy_Target_1"] = F(range_low); targets["Buy_Target_2"] = F(range_low - atr); targets["Buy_Target_3"] = F(NAN);
    targets["Sell_Target_1"] = F(range_high); targets["Sell_Target_2"] = F(range_high + atr); targets["Sell_Target_3"] = F(NAN);
    targets["Stop"] = F(NAN);
  }

  // decide_action
  double remaining = dur["Expected_Remaining_Bars"].get<double>(), rsi = a.rsi[L];
  bool mature = remaining == remaining ? remaining <= 1 : (lengths.size() >= 3 && survivors.size() < 3);
  std::string action, reason;
  if(trend == "Bullish") {
    if(age <= s.fresh_bars) { action = "BUY"; reason = "new uptrend (" + std::to_string(age) + " bars old)"; }
    else if(mature) { action = "SELL"; reason = "uptrend has run longer than most past uptrends - take profit at the sell targets"; }
    else if(rsi >= 70) { action = "SELL"; reason = "uptrend is overbought (RSI " + fmt0(rsi) + ") - take profit at the sell targets"; }
    else { action = "HOLD"; reason = "uptrend still running - hold longs, sell into the sell targets, buy dips at the buy target"; }
  } else if(trend == "Bearish") {
    if(age <= s.fresh_bars) { action = "SHORT SELL"; reason = "new downtrend (" + std::to_string(age) + " bars old)"; }
    else if(mature) { action = "BUY"; reason = "downtrend has run longer than most past downtrends - buy at the buy targets / cover shorts"; }
    else if(rsi <= 30) { action = "BUY"; reason = "downtrend is oversold (RSI " + fmt0(rsi) + ") - buy at the buy targets / cover shorts"; }
    else { action = "SELL"; reason = "downtrend still running - stay out of longs, buy only at the buy targets"; }
  } else { action = "HOLD"; reason = "sideways range - buy near the range low, sell near the range high"; }

  double slope = slope20;
  int bars = remaining == remaining ? (int)remaining : 0;
  // future_index: the bars after the last one; daily and longer bars carry no time of day
  bool intra = s.intraday();
  auto bar_text = [&](const std::string &t) { return intra ? t.substr(0, 19) : t.substr(0, 10); };
  std::string expected_end;
  if(bars > 0) {
    std::vector<std::string> fut = future_index(b.index, bars, s.interval, intra);
    expected_end = bar_text(fut[(size_t)bars - 1]);
  }
  if(trend == "Bullish") slope = std::max(slope, 0.0);
  else if(trend == "Bearish") slope = std::min(slope, 0.0);
  else slope = 0.0;
  double limit = atr * std::sqrt((double)bars);
  double move = 0.0;
  if(bars > 0) { double m = slope * bars; move = m < -limit ? -limit : m > limit ? limit : m; }
  double adx_change = n > 6 ? a.adx[L] - a.adx[n - 6] : NAN;

  Forecast fc;
  J &f = fc.f;
  f["As_Of"] = bar_text(b.index[L]);
  f["Close"] = F(close); f["Action"] = action; f["Reason"] = reason;
  for(auto it = dur.begin(); it != dur.end(); ++it) f[it.key()] = it.value();
  f["Expected_End"] = expected_end;
  f["Slope_Per_Bar"] = F(slope);
  f["Projected_Price_At_End"] = F(bars > 0 ? close + move : NAN);
  f["ATR_14"] = F(atr); f["RSI_14"] = F(rsi); f["ADX_14"] = F(a.adx[L]); f["ADX_Change_5_Bars"] = F(adx_change);
  f["Score"] = I(a.score[L]);
  f["SMA_50"] = F(a.sma50[L]); f["SMA_200"] = F(a.sma200[L]); f["EMA_9"] = F(a.ema9[L]); f["EMA_20"] = F(a.ema20[L]);
  f["VWAP"] = F(a.vwap[L]); f["PSAR"] = F(a.psar[L]); f["MACD"] = F(a.macd[L]); f["MACD_Signal"] = F(a.macd_signal[L]);
  for(auto it = targets.begin(); it != targets.end(); ++it) f[it.key()] = it.value();
  fc.bars = bars;
  return fc;
}

// ---- the option contracts (tam_data.h: the Python's frame, Unusual / Gamma / GEX included)
struct Contracts {
  std::vector<std::string> cols, dtypes;
  std::vector<std::vector<J>> rows;
  bool empty() const { return rows.empty(); }
  int ci(const std::string &c) const { auto it = std::find(cols.begin(), cols.end(), c); return it == cols.end() ? -1 : (int)(it - cols.begin()); }
  double d(size_t r, int c) const { if(c < 0) return NAN; const J &v = rows[r][(size_t)c]; return isnum(v) ? v.get<double>() : v.is_boolean() ? (v.get<bool>() ? 1 : 0) : NAN; }
  std::string s(size_t r, int c) const { if(c < 0) return ""; const J &v = rows[r][(size_t)c]; return v.is_string() ? v.get<std::string>() : ""; }
};
inline Contracts contracts_of(const J &j) {
  Contracts c;
  if(!j.is_object()) return c;
  for(auto &x : j["columns"]) c.cols.push_back(x.get<std::string>());
  for(auto &x : j["dtypes"]) c.dtypes.push_back(x.get<std::string>());
  for(auto &r : j["rows"]) { std::vector<J> row; for(auto &v : r) row.push_back(v); c.rows.push_back(row); }
  return c;
}

// numpy pairwise sum of a float column
inline double np_sum(const Col &v) { return v.empty() ? 0.0 : osacore::pairwise_sum_np(v.data(), v.size()); }

inline int64_t day_of(const std::string &t) { int64_t d = 0; hold::parse_day(t.substr(0, 10), d); return d; }

// options.analyze_options (the summary, from the contracts) and confirm_with_options
inline J analyze_options(const Contracts &c, double price, const std::string &expirations_text, const std::string &today, const Settings &s,
                         const std::vector<long long> &atm_rows) {
  J out = J::object();
  if(c.empty() || expirations_text.empty()) { out["Options_Bias"] = "Unavailable"; return out; }
  std::vector<std::string> exps;
  { std::string t = expirations_text; size_t p; while((p = t.find(", ")) != std::string::npos) { exps.push_back(t.substr(0, p)); t = t.substr(p + 2); } exps.push_back(t); }
  int ty = c.ci("Type"), vo = c.ci("volume"), oi = c.ci("openInterest"), un = c.ci("Unusual"), iv = c.ci("impliedVolatility");
  Col cv, pv, coi, poi, ucv, upv;
  for(size_t r = 0; r < c.rows.size(); r++) {
    bool call = c.s(r, ty) == "Call";
    (call ? cv : pv).push_back(c.d(r, vo));
    (call ? coi : poi).push_back(c.d(r, oi));
    if(c.d(r, un) == 1) (call ? ucv : upv).push_back(c.d(r, vo));
  }
  double call_vol = np_sum(cv), put_vol = np_sum(pv), call_oi = np_sum(coi), put_oi = np_sum(poi);
  double pc_volume = call_vol ? put_vol / call_vol : NAN, pc_oi = call_oi ? put_oi / call_oi : NAN;
  double unusual_calls = np_sum(ucv), unusual_puts = np_sum(upv);
  // the at-the-money implied volatility: the four strikes nearest the price of the nearest expiration (numpy's argsort
  // picks them: tam_data.h gives the rows, ties in row order)
  double ivsum = 0; int ivn = 0;
  for(long long r : atm_rows) { double x = c.d((size_t)r, iv); if(x > 0) { ivsum += x; ivn++; } }
  double atm_iv = ivn ? ivsum / ivn : NAN;
  double days = std::max<double>((double)(day_of(exps[0]) - day_of(today)), 1.0);
  double implied_move = atm_iv == atm_iv ? price * atm_iv * std::sqrt(days / 365) : NAN;
  std::string bias;
  if(pc_volume != pc_volume) bias = "Unavailable";
  else if(pc_volume <= s.bullish_pc) bias = "Bullish";
  else if(pc_volume >= s.bearish_pc) bias = "Bearish";
  else if(unusual_calls > 2 * unusual_puts && unusual_calls > 0) bias = "Bullish";
  else if(unusual_puts > 2 * unusual_calls && unusual_puts > 0) bias = "Bearish";
  else bias = "Neutral";
  out["Options_Expirations"] = expirations_text;
  out["Call_Volume"] = I((long long)call_vol); out["Put_Volume"] = I((long long)put_vol);
  out["Call_Open_Interest"] = I((long long)call_oi); out["Put_Open_Interest"] = I((long long)put_oi);
  out["Put_Call_Volume_Ratio"] = F(pc_volume == pc_volume ? py_round(pc_volume, 3) : NAN);
  out["Put_Call_OI_Ratio"] = F(pc_oi == pc_oi ? py_round(pc_oi, 3) : NAN);
  out["Unusual_Call_Volume"] = I((long long)unusual_calls); out["Unusual_Put_Volume"] = I((long long)unusual_puts);
  out["ATM_Implied_Volatility"] = F(atm_iv == atm_iv ? py_round(atm_iv, 4) : NAN);
  out["Implied_Move"] = F(implied_move); out["Implied_Move_Expiration"] = exps[0];
  out["Options_Bias"] = bias;
  return out;
}

inline J confirm_with_options(const J &f, const J &options) {
  std::string trend = jget(f, "Trend").get<std::string>(), action = jget(f, "Action").get<std::string>();
  std::string bias = jget(options, "Options_Bias").is_string() ? jget(options, "Options_Bias").get<std::string>() : "Unavailable";
  std::string confirmation, note;
  if(trend == "Sideways") {
    confirmation = "N/A (sideways)";
    note = (bias == "Neutral" || bias == "Unavailable") ? "" : "options lean " + lower(bias) + " - watch for a breakout that way";
  } else if(bias == trend) { confirmation = "Confirmed"; note = "options flow agrees with the " + lower(trend) + " trend"; }
  else if(bias == "Bullish" || bias == "Bearish") { confirmation = "Conflicting"; note = "options flow is " + lower(bias) + " against a " + lower(trend) + " trend"; }
  else { confirmation = "Unconfirmed"; note = "options flow is " + lower(bias); }
  std::string final_ = action;
  if(confirmation == "Conflicting" && (action == "BUY" || action == "SHORT SELL")) { final_ = "HOLD"; note += " - " + action + " held back until options agree"; }
  return J{{"Technical_Action", action}, {"Options_Confirmation", confirmation}, {"Options_Action", final_}, {"Options_Note", note}};
}

// ---- options.analyze_gamma: the summary and the gamma by strike (pivot_table sum, Kahan per group as pandas' groupby)
struct ByStrike {
  std::vector<std::string> cols;               // Strike, then the pivot columns in pandas' order, Net_GEX
  std::vector<std::vector<J>> rows;
  bool empty() const { return rows.empty(); }
};

inline std::pair<J, ByStrike> analyze_gamma(const Contracts &c, const Bars &b, const std::string &trend, double price, const Settings &s,
                                            const std::string &today) {
  J out = J::object();
  ByStrike bs;
  if(c.empty()) { out["Gamma_Squeeze_Score"] = F(NAN); out["Gamma_Squeeze_Risk"] = "Unavailable"; return {out, bs}; }
  int ty = c.ci("Type"), ex = c.ci("Expiration"), st = c.ci("strike"), vo = c.ci("volume"), oi = c.ci("openInterest"), gx = c.ci("GEX");
  bool oi_int = oi >= 0 && c.dtypes[(size_t)oi].rfind("int", 0) == 0, vo_int = vo >= 0 && c.dtypes[(size_t)vo].rfind("int", 0) == 0;
  Col calls_vol, near, unus;
  int64_t td = day_of(today);
  // groups: strike -> type -> (Kahan sums of oi, volume, GEX)
  struct K { double sum = 0, comp = 0; long nobs = 0; void add(double v) { if(v != v) return; nobs++; double y = v - comp, t = sum + y; comp = t - sum - y; sum = t; } };
  std::map<double, std::map<std::string, std::array<K, 3>>> g;
  std::set<std::string> types;
  for(size_t r = 0; r < c.rows.size(); r++) {
    std::string t = c.s(r, ty);
    double strike = c.d(r, st), vol = c.d(r, vo), o = c.d(r, oi), gex = c.d(r, gx);
    double days = std::max<double>((double)(day_of(c.s(r, ex)) - td), 0.0);
    if(t == "Call") {
      calls_vol.push_back(vol);
      if(strike > price && days <= s.near_days) near.push_back(vol);
      if(vol > o) unus.push_back(vol);
    }
    auto &a = g[strike][t];
    a[0].add(o); a[1].add(vol); a[2].add(gex);
    types.insert(t);
  }
  Col puts_vol;
  for(size_t r = 0; r < c.rows.size(); r++) if(c.s(r, ty) == "Put") puts_vol.push_back(c.d(r, vo));
  double call_vol = np_sum(calls_vol), put_vol = np_sum(puts_vol), near_otm = np_sum(near), unusual_calls = np_sum(unus);

  // pivot columns: values sorted (GEX, openInterest, volume), types sorted
  std::vector<std::string> values = {"GEX", "openInterest", "volume"};
  std::vector<std::pair<std::string, std::string>> pcols;                       // (value, type)
  for(auto &v : values) for(auto &t : types) pcols.push_back({v, t});
  bs.cols.push_back("Strike");
  for(auto &p : pcols) bs.cols.push_back(p.second + "_" + p.first);
  for(const char *need : {"Call_openInterest", "Put_openInterest", "Call_volume", "Put_volume", "Call_GEX", "Put_GEX"})
    if(std::find(bs.cols.begin(), bs.cols.end(), need) == bs.cols.end()) bs.cols.push_back(need);
  bs.cols.push_back("Net_GEX");
  auto is_int_col = [&](const std::string &col) {
    if(col.size() > 13 && col.compare(col.size() - 12, 12, "openInterest") == 0) return oi_int;
    if(col.size() > 7 && col.compare(col.size() - 6, 6, "volume") == 0) return vo_int;
    return false;
  };
  std::map<std::string, size_t> pos;
  for(size_t i = 0; i < bs.cols.size(); i++) pos[bs.cols[i]] = i;
  for(auto &kv : g) {
    std::vector<J> row(bs.cols.size());
    row[0] = F(kv.first);
    for(auto &p : pcols) {
      size_t vi = p.first == "GEX" ? 2 : p.first == "openInterest" ? 0 : 1;
      auto it = kv.second.find(p.second);
      double v = it == kv.second.end() ? 0.0 : it->second[vi].sum;      // fill_value=0
      std::string col = p.second + "_" + p.first;
      row[pos[col]] = is_int_col(col) ? I((long long)v) : F(v);
    }
    for(const char *need : {"Call_openInterest", "Put_openInterest", "Call_volume", "Put_volume", "Call_GEX", "Put_GEX"})
      if(!types.count(std::string(need).substr(0, std::string(need).find('_')))) row[pos[need]] = F(0.0);
    double net = row[pos["Call_GEX"]].get<double>() + row[pos["Put_GEX"]].get<double>();
    row[pos["Net_GEX"]] = F(net);
    bs.rows.push_back(row);
  }
  // the walls
  auto col_d = [&](size_t r, const char *k) { const J &v = bs.rows[r][pos[k]]; return v.get<double>(); };
  double call_wall = NAN, put_wall = NAN, best = -INFINITY, bestp = -INFINITY;
  long cw = -1, pw = -1;
  for(size_t r = 0; r < bs.rows.size(); r++) {
    double k = col_d(r, "Strike");
    if(k > price) { double v = col_d(r, "Call_openInterest"); if(v > best) { best = v; cw = (long)r; } }
    if(k < price) { double v = col_d(r, "Put_openInterest"); if(v > bestp) { bestp = v; pw = (long)r; } }
  }
  if(cw >= 0 && best > 0) call_wall = col_d((size_t)cw, "Strike");
  if(pw >= 0 && bestp > 0) put_wall = col_d((size_t)pw, "Strike");
  Col netv, callv, putv;
  for(size_t r = 0; r < bs.rows.size(); r++) { netv.push_back(col_d(r, "Net_GEX")); callv.push_back(col_d(r, "Call_GEX")); putv.push_back(col_d(r, "Put_GEX")); }
  double net_gex = np_sum(netv), call_gex = np_sum(callv);
  double call_share = call_gex ? call_gex / (call_gex - np_sum(putv)) : 0.0;
  size_t n = b.size();
  double gain_5 = n > 6 ? b.c[n - 1] / b.c[n - 6] - 1 : 0;
  std::vector<std::pair<std::string, bool>> checks = {
      {"Calls dominate (call volume >= 2x puts)", call_vol >= 2 * std::max(put_vol, 1.0)},
      {"Short dated OTM calls >= 50% of call volume (<= " + std::to_string(s.near_days) + " days)", call_vol > 0 && near_otm / call_vol >= 0.5},
      {"Unusual call volume >= 25% of call volume", call_vol > 0 && unusual_calls / call_vol >= 0.25},
      {"Call wall within 10% above price", call_wall == call_wall && call_wall <= price * 1.10},
      {"Price moving up (bullish trend or 5 bar gain)", trend == "Bullish" || gain_5 > 0}};
  int score = 0;
  std::string passed;
  for(auto &ck : checks) if(ck.second) { score++; passed += (passed.empty() ? "" : "; ") + ck.first; }
  out["Gamma_Squeeze_Score"] = I(score);
  out["Gamma_Squeeze_Risk"] = score >= 4 ? "High" : score == 3 ? "Moderate" : "Low";
  out["Gamma_Checks_Passed"] = passed;
  out["Call_Wall"] = F(call_wall); out["Put_Wall"] = F(put_wall);
  out["Net_GEX"] = F(py_round(net_gex, 0)); out["Call_Gamma_Share"] = F(py_round(call_share, 3));
  out["Gamma_Concentration"] = call_share >= 0.6 ? "Call heavy" : call_share <= 0.4 ? "Put heavy" : "Balanced";
  out["Near_OTM_Call_Volume"] = I((long long)near_otm);
  return {out, bs};
}

// ---- squeeze.py
// _num: a float when the value is an int or float (not a bool) and not NaN
inline std::optional<double> info_num(const J &info, const char *k) {
  const J &e = jget(info, k);
  if(!e.is_object()) return std::nullopt;
  std::string t = py_str(jget(e, "t"));
  const J &v = jget(e, "v");
  if(t != "int" && t != "float" && t != "int64" && t != "float64") return std::nullopt;
  if(!isnum(v)) return std::nullopt;
  return v.get<double>();
}

inline std::string day_of_epoch(double secs) {
  int64_t s = (int64_t)std::floor(secs);
  int64_t d = s >= 0 ? s / 86400 : -((-s + 86399) / 86400);
  return hold::day_iso(d);
}

inline J analyze_short_interest(const J &info, const Bars &b, const Analysis &a, const std::string &trend, int news_count, int news_days) {
  J out = J::object();
  auto shares_short = info_num(info, "sharesShort"), prior = info_num(info, "sharesShortPriorMonth");
  auto float_shares = info_num(info, "floatShares"), avg_volume = info_num(info, "averageVolume");
  auto short_pct = info_num(info, "shortPercentOfFloat");
  if(!short_pct && shares_short && *shares_short && float_shares && *float_shares) short_pct = *shares_short / *float_shares;
  auto dtc = info_num(info, "shortRatio");
  if(!dtc && shares_short && *shares_short && avg_volume && *avg_volume) dtc = *shares_short / *avg_volume;
  std::optional<double> change;
  if(shares_short && *shares_short && prior && *prior) change = *shares_short / *prior - 1;
  std::string as_of;
  { const J &e = jget(info, "dateShortInterest"); const J &v = jget(e, "v"); std::string t = py_str(jget(e, "t"));
    if(isnum(v) && (t == "int" || t == "float")) as_of = day_of_epoch(v.get<double>()); }
  if(!short_pct) { out["Short_Squeeze_Score"] = F(NAN); out["Short_Squeeze_Risk"] = "Unavailable"; out["Short_Interest_Pattern"] = "Unavailable"; return out; }
  size_t n = b.size(), L = n - 1;
  double prior_high = NAN;
  Col vols;
  for(size_t i = n >= 21 ? n - 21 : 0; i + 1 < n; i++) {
    if(b.h[i] == b.h[i] && (prior_high != prior_high || b.h[i] > prior_high)) prior_high = b.h[i];
    vols.push_back(b.v[i]);
  }
  double avg20 = vols.empty() ? NAN : osacore::mean_pairwise_skipna(vols);
  double volume_ratio = (avg20 == avg20 && avg20 != 0) ? b.v[L] / avg20 : NAN;
  std::vector<std::pair<std::string, bool>> checks = {
      {"Short interest >= 15% of float", *short_pct >= 0.15},
      {"Short interest >= 25% of float", *short_pct >= 0.25},
      {"Days to cover >= 5", dtc && *dtc >= 5},
      {"Price breakout (above 20 bar high or new uptrend)", b.c[L] > prior_high || (trend == "Bullish" && a.trend_age[L] <= 5)},
      {"Volume spike (>= 1.5x 20 bar average)", volume_ratio == volume_ratio && volume_ratio >= 1.5},
      {"News catalyst in the last " + std::to_string(news_days) + " days", news_count > 0}};
  int score = 0;
  std::string passed;
  for(auto &ck : checks) if(ck.second) { score++; passed += (passed.empty() ? "" : "; ") + ck.first; }
  std::string pattern;
  if(!change) pattern = "No prior month data";
  else if(*change >= 0.05) pattern = trend == "Bullish" ? "Rising into uptrend (squeeze fuel)" : trend == "Bearish" ? "Rising (confirms downtrend)" : "Rising";
  else if(*change <= -0.05) pattern = trend == "Bullish" ? "Falling (short covering confirms uptrend)" : trend == "Bearish" ? "Falling (shorts taking profit)" : "Falling";
  else pattern = "Stable";
  out["Short_Squeeze_Score"] = I(score);
  out["Short_Squeeze_Risk"] = score >= 5 ? "High" : score >= 3 ? "Moderate" : "Low";
  out["Short_Checks_Passed"] = passed;
  out["Shares_Short"] = shares_short ? F(*shares_short) : J();
  out["Shares_Short_Prior_Month"] = prior ? F(*prior) : J();
  out["Short_Interest_Change"] = F(change ? py_round(*change, 4) : NAN);
  out["Short_Interest_Pattern"] = pattern;
  out["Short_Percent_Of_Float"] = F(py_round(*short_pct, 4));
  out["Days_To_Cover"] = F(dtc && *dtc ? py_round(*dtc, 2) : NAN);
  out["Float_Shares"] = float_shares ? F(*float_shares) : J();
  out["Short_Interest_Date"] = as_of;
  out["Volume_Ratio_20"] = F(volume_ratio == volume_ratio ? py_round(volume_ratio, 2) : NAN);
  out["Breakout_Level"] = F(prior_high);
  return out;
}

inline std::string short_confirmation(const std::string &trend, const J &shortj) {
  std::string pattern = jget(shortj, "Short_Interest_Pattern").is_string() ? jget(shortj, "Short_Interest_Pattern").get<std::string>() : "Unavailable";
  if(pattern == "Unavailable" || pattern == "No prior month data" || pattern == "Stable") return "Neutral";
  auto starts = [&](const char *p) { return pattern.rfind(p, 0) == 0; };
  if(trend == "Bullish") return (starts("Falling") || starts("Rising into")) ? "Confirms" : "Neutral";
  if(trend == "Bearish") return starts("Rising") ? "Confirms" : "Conflicts";
  return "Neutral";
}

inline J squeeze_adjust(const J &f, const std::string &options_action, const J &gamma, const J &shortj) {
  std::string action = options_action;
  std::vector<std::string> notes;
  std::string gr = py_str(jget(gamma, "Gamma_Squeeze_Risk")), sr = py_str(jget(shortj, "Short_Squeeze_Risk"));
  bool on = gr == "High" || sr == "High", watch = gr == "Moderate" || sr == "Moderate";
  std::string trend = jget(f, "Trend").get<std::string>();
  if(on && action == "SHORT SELL") { action = "HOLD"; notes.push_back("squeeze risk is high - shorting held back"); }
  else if(on && trend == "Bullish" && action == "SELL") { action = "HOLD"; notes.push_back("squeeze risk is high - hold for the squeeze targets instead of selling early"); }
  else if(on && trend == "Sideways") {
    double level = jget(shortj, "Breakout_Level").is_number() ? jget(shortj, "Breakout_Level").get<double>() : NAN;
    notes.push_back(level == level ? "squeeze risk is high - watch for a break above " + fixed(level, 2) : "squeeze risk is high - watch for an upside breakout");
  } else if(on) notes.push_back("squeeze risk is high - expect larger and faster moves than the targets suggest");
  else if(watch) notes.push_back("moderate squeeze risk");
  std::vector<double> targets;
  if(on || watch) {
    double close = dget(f, "Close");
    std::set<double> uniq;
    for(double t : {dget(gamma, "Call_Wall"), close + 3 * dget(f, "ATR_14")})
      if(t == t && t > close) uniq.insert(py_round(t, 2));
    targets.assign(uniq.begin(), uniq.end());
  }
  std::string note;
  for(size_t i = 0; i < notes.size(); i++) note += (i ? "; " : "") + notes[i];
  return J{{"Final_Action", action}, {"Squeeze_Note", note}, {"Squeeze_Target_1", F(targets.empty() ? NAN : targets[0])},
           {"Squeeze_Target_2", F(targets.size() > 1 ? targets[1] : NAN)}};
}

// ---- scoring.bullish_score
inline J bullish_score(const J &row) {
  auto numv = [&](const char *k) -> std::optional<double> {
    const J &v = jget(row, k);
    if(v.is_boolean()) return v.get<bool>() ? 1.0 : 0.0;
    if(isnum(v)) { double x = v.get<double>(); if(std::isnan(x)) return std::nullopt; return x; }
    if(v.is_string()) { double x; if(parse_float(v.get<std::string>(), x) && !std::isnan(x)) return x; }
    return std::nullopt;
  };
  auto sc = numv("Score");
  double score = sc && *sc ? *sc : 0;          // `_num(...) or 0`
  bool score_int = sc && *sc && jget(row, "Score").is_number_integer();
  std::string trend = py_str(jget(row, "Trend"));
  std::string sconf = jget(row, "Short_Confirmation").is_string() ? jget(row, "Short_Confirmation").get<std::string>() : "Neutral";
  hold::PyNum short_part;
  if(sconf == "Confirms") short_part = trend == "Bullish" ? hold::pn_f(5.0) : trend == "Bearish" ? hold::pn_f(0.0) : hold::pn_f(2.5);
  else if(sconf == "Conflicts") short_part = trend == "Bearish" ? hold::pn_f(5.0) : hold::pn_f(0.0);
  else short_part = hold::pn_f(2.5);
  auto gamma = numv("Gamma_Squeeze_Score"), shortv = numv("Short_Squeeze_Score");
  (void)score_int;
  std::vector<std::pair<std::string, hold::PyNum>> parts = {
      {"Score_Votes", hold::pn_f(45 * (score + 7) / 14)},
      {"Score_Trend", trend == "Bullish" ? hold::pn_int(15) : trend == "Sideways" ? hold::pn_f(7.5) : hold::pn_int(0)},
      {"Score_Options", py_str(jget(row, "Options_Bias")) == "Bullish" ? hold::pn_int(15) : py_str(jget(row, "Options_Bias")) == "Bearish" ? hold::pn_int(0) : hold::pn_f(7.5)},
      {"Score_Gamma", gamma ? hold::pn_f(10 * *gamma / 5) : hold::pn_int(5)},
      {"Score_Short", shortv ? hold::pn_f(10 * *shortv / 6) : hold::pn_int(5)},
      {"Score_Short_Pattern", short_part}};
  // Score_Votes: 45 * (int + 7) / 14 is a float either way
  std::vector<hold::PyNum> vals;
  J out = J::object();
  J partsj = J::object();
  for(auto &p : parts) {
    hold::PyNum r = p.second.is_int ? p.second : hold::pn_f(py_round(p.second.v, 1));
    partsj[p.first] = hold::pyjson(r);
    vals.push_back(r);
  }
  hold::PyNum total = hold::py_sum_nums(vals);
  out["Bullish_Score"] = total.is_int ? I((long long)total.v) : F(py_round(total.v, 1));
  for(auto it = partsj.begin(); it != partsj.end(); ++it) out[it.key()] = it.value();
  return out;
}

static const std::vector<std::string> LEAD_COLUMNS = {
    "Ticker", "Report", "Bullish_Score", "Final_Action", "Trend", "Close", "As_Of", "Generated", "Buy_Target_1", "Buy_Target_2", "Buy_Target_3",
    "Sell_Target_1", "Sell_Target_2", "Sell_Target_3", "Stop", "Squeeze_Target_1", "Squeeze_Target_2", "Trend_Age_Bars", "Expected_Remaining_Bars",
    "Expected_End", "Prob_Continue", "Projected_Price_At_End", "Technical_Action", "Options_Action", "Reason", "Options_Note", "Squeeze_Note"};

// {**a, **b}: a later key keeps the first key's place and takes the later value
inline void merge_into(J &row, const J &part) { for(auto it = part.begin(); it != part.end(); ++it) row[it.key()] = it.value(); }

inline J order_columns(const J &row) {
  J out = J::object();
  for(auto &k : LEAD_COLUMNS) if(row.contains(k)) out[k] = row[k];
  for(auto it = row.begin(); it != row.end(); ++it) if(!out.contains(it.key())) out[it.key()] = it.value();
  return out;
}

inline std::string ticker_dir_name(const std::string &symbol) {
  std::string o;
  for(char c : symbol) { if(c == '^') o += "IDX_"; else o += c; }
  return o;
}

}  // namespace tam

#endif
