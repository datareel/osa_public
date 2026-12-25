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
// sip_run_shorts.h: the short day trade list (shorts.py): the day
// trade top list mirrored for the short side, written only for a core
// whose settings carry short_top > 0 (core.json "lists": {"short_top":
// N}); 0 (the default) writes nothing, so every other core's outputs
// are exactly as before. The Python file stays the development
// version and the reference (osa_public python/osa_sip/osa_sip/
// shorts.py; parity: automate/tests/run_osa_sip_shorts_tests.sh).
//
// Levels, from the same daily profile the long plan uses, from the
// reference price (else the last close):
//   Short entry   reference x (1 + run-up 50th percentile)
//   Short add     reference x (1 + run-up 70th percentile)
//   Stop (cover)  reference x (1 + run-up 95th percentile), at least
//                 0.25 ATR over the add
//   Cover 1..4    reference x (1 - dip 40th / 75th / 90th percentile),
//                 the fourth 0.25 ATR under the third
// Short score (0-100): move 25, volume 15, catalyst 15, momentum 15,
// setup 10, fade 10, price 10, minus the squeeze and trend penalties.
// NOTICE: rules based automation from public market data, not
// financial advice.
// ----------------------------------------------------------- //
#ifndef OSA_SIP_SHORTS_H
#define OSA_SIP_SHORTS_H

#include <algorithm>
#include <cmath>
#include <regex>
#include <string>
#include <vector>

#include "sip_daytrade.h"
#include "sip_derived.h"
#include "sip_outputs.h"

namespace osa::sip {
namespace shorts {

static const std::vector<std::string> CSV_COLUMNS = {
    "ST_Rank", "Side", "Session_Day", "Session_Phase", "Ticker", "Company", "Short_Score", "Squeeze_Risk",
    "Short_Entry", "Short_Add", "Stop_Cover", "Average_Short", "Cover_Target_1", "Cover_Target_2",
    "Cover_Target_3", "Cover_Target_4", "Reward_Risk", "Risk_From_Average_Pct", "Reference_Price",
    "Close", "Change", "RVOL", "ATR_Pct", "ATR_14", "RSI_14", "Direction", "Short_Warnings", "Reasons",
    "ST_Move", "ST_Volume", "ST_Catalyst", "ST_Momentum", "ST_Setup", "ST_Fade", "ST_Price", "ST_Penalty"};

// `_f(x) or d`: Python's `or` also replaces a 0
inline double f_or(const Row &r, const std::string &k, double d) {
  opt v = f(r, k);
  return (v && *v != 0) ? *v : d;
}

// f"{value or ''}" of a row cell
inline std::string text_of(const json &v) {
  if(!truthy(v)) return "";
  if(is_nan(v)) return "nan";
  return py_obj_str(v);
}

inline bool eq_text(const Row &r, const std::string &k, const std::string &s) {
  const json &v = get(r, k);
  return v.is_string() && v.get<std::string>() == s;
}

// shorts.short_score: the score parts, the penalty and the warnings
inline void short_score(Row &r) {
  std::vector<double> ext;
  for(const char *k : {"PM_Change", "AH_Change"}) if(opt v = f(r, k)) ext.push_back(*v);
  opt drop;
  if(!ext.empty()) drop = *std::min_element(ext.begin(), ext.end());
  double price = f_or(r, "Reference_Price", f_or(r, "Close", 0.0));
  std::string headline = text_of(get(r, "Latest_News")) + " " + text_of(get(r, "News_Tags"));
  opt rsi = f(r, "RSI_14"), adr = f(r, "ADR_Pct");
  std::vector<double> ups = ext;
  if(opt c = f(r, "Change")) ups.push_back(*c);
  opt up_move;
  if(!ups.empty()) up_move = *std::max_element(ups.begin(), ups.end());

  double st_move = steps(f(r, "Dip_P75"), {{0.10, 25}, {0.07, 20}, {0.05, 14}, {0.03, 8}, {0, 3}});
  double st_volume = steps(f(r, "RVOL"), {{5, 15}, {3, 12}, {2, 9}, {1.5, 5}});
  double st_catalyst = std::regex_search(headline, DILUTION_RE) ? 15.0 : (truthy(get(r, "News_Count")) ? 6.0 : 0.0);
  double st_momentum;
  if(drop && *drop < 0) st_momentum = steps(opt(-*drop), {{0.05, 15}, {0.02, 10}, {0.000001, 5}});
  else {
    double cl = f_or(r, "Close_Location", 1.0);
    st_momentum = cl <= 0.2 ? 8.0 : cl <= 0.4 ? 4.0 : 0.0;
  }
  double st_setup = eq_text(r, "Side", "Short") ? pyround(10 * f_or(r, "Setup_Score", 0.0) / 40, 1) : 0.0;
  double st_fade = (rsi && *rsi >= 75 ? 5.0 : 0.0) + (up_move && adr && *adr != 0 && *up_move >= 2 * *adr ? 5.0 : 0.0);
  double st_price = (1 <= price && price < 10) ? 10.0 : (10 <= price && price < 20) ? 7.0 : (20 <= price && price < 50) ? 3.0 : 0.0;

  std::vector<std::string> warnings;
  double penalty = 0;
  double si = f_or(r, "Short_Percent_Of_Float", 0.0);
  double flt = f_or(r, "Float_Shares", 1e12);
  if(si >= 0.20 || flt < 10e6) {
    char b[256];
    std::snprintf(b, sizeof(b), "Squeeze risk (short interest %.0f%% of the float, float %.0fM): a short can "
                  "be run over fast; small size, firm stop", si * 100, flt / 1e6);
    warnings.push_back(b);
    penalty += 12;
  }
  if(eq_text(r, "Direction", "Bullish")) {
    warnings.push_back("The daily trend is bullish: only a quick fade, no holding");
    penalty += 10;
  }
  double total = std::max(0.0, st_move + st_volume + st_catalyst + st_momentum + st_setup + st_fade + st_price - penalty);
  std::string risk = (penalty >= 12 || warnings.size() >= 2) ? "High" : !warnings.empty() ? "Moderate" : "Low";
  r["Short_Score"] = pyround(total, 1);
  r["ST_Penalty"] = penalty;
  r["ST_Move"] = st_move; r["ST_Volume"] = st_volume; r["ST_Catalyst"] = st_catalyst; r["ST_Momentum"] = st_momentum;
  r["ST_Setup"] = st_setup; r["ST_Fade"] = st_fade; r["ST_Price"] = st_price;
  r["Squeeze_Risk"] = risk;
  r["Short_Warnings"] = warnings;
}

// shorts.short_plan: short entry, add, cover stop and the four cover targets; false without a price
inline bool short_plan(Row &r) {
  double p0 = f_or(r, "Reference_Price", f_or(r, "Close", 0.0));
  if(p0 == 0) return false;
  double atr = f_or(r, "ATR_14", 0.0);
  auto g = [&](const char *k) { return std::max(f_or(r, k, 0.0), 0.0); };
  double entry = p0 * (1 + g("Runup_P50"));
  double add = std::max(p0 * (1 + g("Runup_P70")), entry + 0.1 * atr);
  double stop = std::max(p0 * (1 + g("Runup_P95")), add + 0.25 * atr);
  double cv[4] = {p0 * (1 - g("Dip_P40")), p0 * (1 - g("Dip_P75")), p0 * (1 - g("Dip_P90")), 0};
  cv[0] = std::min(cv[0], entry - 0.25 * atr);
  for(int i : {1, 2}) cv[i] = std::min(cv[i], cv[i - 1] - 0.1 * atr);
  cv[3] = cv[2] - 0.25 * atr;
  for(double &c : cv) c = std::max(c, 0.01);
  double avg = (entry + add) / 2, risk = stop - avg;
  r["Reference_Price"] = r4or2(p0);
  r["Short_Entry"] = r4or2(entry);
  r["Short_Add"] = r4or2(add);
  r["Stop_Cover"] = r4or2(stop);
  r["Average_Short"] = r4or2(avg);
  for(int i = 0; i < 4; i++) r["Cover_Target_" + std::to_string(i + 1)] = r4or2(cv[i]);
  r["Risk_From_Average_Pct"] = avg != 0 ? pyround(stop / avg - 1, 4) : NaN;
  r["Reward_Risk"] = risk > 0 ? pyround((avg - cv[1]) / risk, 2) : NaN;
  return true;
}

// shorts.build: the short_top best with Short_Score short_min_score or more, best first; [] when short_top is 0
inline std::vector<Row> build(const std::vector<Row> &rows, const DTSettings &S, const Clock &c, const std::string &phase) {
  int top = (int)S.num("short_top", 0);
  if(top <= 0) return {};
  double floor = S.num("short_min_score", 40.0), min_price = S.num("min_price", 0.0);
  int session_day = next_session(c).first;
  std::vector<Row> out;
  for(const Row &src : rows) {
    double price = f_or(src, "Reference_Price", f_or(src, "Close", 0.0));
    if(!(price > 0) || price < min_price) continue;   // no price: bad data
    Row r = json::object();
    for(auto it = src.begin(); it != src.end(); ++it) if(it.key().empty() || it.key()[0] != '_') r[it.key()] = *it;
    short_score(r);
    if(!short_plan(r)) continue;
    if(!truthy(get(r, "Short_Entry")) || f0(r, "Short_Score") < floor) continue;
    out.push_back(std::move(r));
  }
  std::stable_sort(out.begin(), out.end(), [](const Row &a, const Row &b) {
    double sa = f0(a, "Short_Score"), sb = f0(b, "Short_Score");
    if(sa != sb) return sa > sb;
    const json &ta = get(a, "Ticker"), &tb = get(b, "Ticker");
    return (ta.is_string() ? ta.get<std::string>() : "") < (tb.is_string() ? tb.get<std::string>() : "");
  });
  if((int)out.size() > top) out.resize((size_t)top);
  for(size_t i = 0; i < out.size(); i++) {
    out[i]["ST_Rank"] = (int64_t)(i + 1);
    out[i]["Side"] = "short";
    out[i]["Session_Day"] = ymd_iso(session_day);
    out[i]["Session_Phase"] = phase;
  }
  return out;
}

// shorts.to_frame (+ the pipeline's .round(4)): the CSV columns present, the warnings joined with " | "
inline Table2 frame(const std::vector<Row> &rows) {
  if(rows.empty()) return make_table({}, CSV_COLUMNS);
  std::vector<Row> rs;
  std::set<std::string> present;
  for(const Row &r : rows) {
    Row o = r;
    const json &w = get(r, "Short_Warnings");
    if(w.is_array()) {
      std::string j;
      for(size_t i = 0; i < w.size(); i++) j += (i ? " | " : "") + w[i].get<std::string>();
      o["Short_Warnings"] = j;
    }
    for(auto it = o.begin(); it != o.end(); ++it) present.insert(it.key());
    rs.push_back(std::move(o));
  }
  std::vector<std::string> cols;
  for(auto &c : CSV_COLUMNS) if(present.count(c)) cols.push_back(c);
  Table2 t = make_table(rs, cols);
  round4(t);
  return t;
}

// the pipeline's writes: reports/sip_daytrade_short_top10.csv and _<phase>.csv, and their archive copies
inline bool write(const std::string &data, const std::vector<Row> &rows, const std::string &phase, const std::string &stamp,
                  bool archive = true) {
  Table2 t = frame(rows);
  std::string body = to_csv(t), derived = to_csv(derived_table(t));   // A226: the derived-only copy (sip_derived.h)
  bool ok = true;
  for(const std::string &name : {std::string("sip_daytrade_short_top10"), "sip_daytrade_short_top10_" + phase}) {
    ok &= write_file(data + "/screeners/sip/reports/" + name + ".csv", body);
    ok &= write_file(data + "/screeners/sip/reports/" + name + "_derived.csv", derived);
    if(archive) ok &= write_file(data + "/screeners/sip/reports/archive/" + name + "_" + stamp + ".csv", body);
  }
  return ok;
}

}  // namespace shorts
}  // namespace osa::sip

#endif
