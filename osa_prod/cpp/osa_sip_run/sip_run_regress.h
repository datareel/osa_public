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
// sip_run_regress.h: the SIP regression's corrections on a pick
// (regression/apply.py sip_row): score offset (+ feature points on the
// day list) and the buy / target / stop factors on the levels. The
// corrections document is a run input (corrections.json: the fit in
// effect at the run's time, with the human override applied) and the
// caps come with it.
// ----------------------------------------------------------- //
#ifndef OSA_SIP_RUN_REGRESS_H
#define OSA_SIP_RUN_REGRESS_H

#include "sip_run_rows.h"

namespace siprun {

inline double clamp(double x, double lo, double hi) { return std::max(lo, std::min(hi, x)); }
inline double r4or2(double x) { return x < 1 ? pyround(x, 4) : pyround(x, 2); }

inline opt feature_value(const std::string &name, const Row &r, double warning_count) {
  if(name == "RVOL") return std::log1p(std::max(f(r, "RVOL").value_or(0.0), 0.0));
  if(name == "Warning_Count") return warning_count;
  if(name == "High_Collapse_Risk") return str(r, "Collapse_Risk") == "High" ? 1.0 : 0.0;
  if(name == "ATR_Pct" || name == "Runup_P70" || name == "Gain_To_Peak_Pct" || name == "Reward_Risk" ||
     name == "PM_Change" || name == "AH_Change") return f(r, name);
  return std::nullopt;
}

inline double feature_points(const Row &row, const json &fit, const json &caps) {
  const json &feats = fit.contains("features") ? fit["features"] : json();
  if(!truthy(feats) || !truthy(get(fit, "features_active"))) return 0.0;
  const json &w = get(row, "Warnings");
  double count = 0;
  if(w.is_array()) count = (double)w.size();
  else {
    std::string s = truthy(w) ? pystr(w) : "";
    size_t start = 0;
    while(start <= s.size()) {
      size_t e = s.find(';', start);
      std::string part = s.substr(start, e == std::string::npos ? std::string::npos : e - start);
      if(part.find_first_not_of(" \t\n\r") != std::string::npos) count++;
      if(e == std::string::npos) break;
      start = e + 1;
    }
  }
  double each = jnum(caps, "feature_each", 4.0), tot = jnum(caps, "feature_total", 8.0), total = 0;
  for(auto it = feats.begin(); it != feats.end(); ++it) {
    const json &fe = *it;
    double sd = truthy(get(fe, "sd")) ? num_or_nan(fe["sd"]) : 0;
    if(!(sd > 0)) continue;
    opt v = feature_value(it.key(), row, count);
    if(!v) continue;
    double z = clamp((*v - num_or_nan(fe["mean"])) / sd, -3.0, 3.0);
    total += clamp(num_or_nan(fe["points_per_sd"]) * z, -each, each);
  }
  return clamp(total, -tot, tot);
}

inline void regress_levels(Row &row, double dip, double tgt, double stp, std::vector<std::string> &notes) {
  opt ref = f(row, "Reference_Price"), buy = f(row, "Buy_Start"), add = f(row, "Add_Price"), stop = f(row, "Stop_Exit");
  std::vector<opt> targets;
  for(int i = 1; i <= 4; i++) targets.push_back(f(row, "Sell_Target_" + std::to_string(i)));
  if(!buy || !*buy || !stop || !add || *stop >= *buy) return;
  for(auto &t : targets) if(!t) return;
  double nb = (ref && *ref && *ref > *buy) ? *ref - (*ref - *buy) * dip : *buy;
  double na = nb - (*buy - *add) * stp, ns = nb - (*buy - *stop) * stp;
  if(ns <= 0 || na <= ns) return;
  std::vector<double> nt;
  double prev = nb;
  for(auto &t : targets) { double x = std::max(nb + (*t - *buy) * tgt, prev * 1.001); nt.push_back(x); prev = x; }
  double avg = (nb + na) / 2;
  row["Buy_Start"] = r4or2(nb); row["Add_Price"] = r4or2(na); row["Stop_Exit"] = r4or2(std::max(ns, 0.01));
  row["Average_Entry"] = r4or2(avg);
  for(int i = 0; i < 4; i++) row["Sell_Target_" + std::to_string(i + 1)] = r4or2(nt[i]);
  row["Gain_To_Peak_Pct"] = pyround(nt[3] / nb - 1, 4);
  row["Gain_To_T2_From_Average_Pct"] = pyround(nt[1] / avg - 1, 4);
  row["Risk_From_Average_Pct"] = pyround(1 - ns / avg, 4);
  row["Reward_Risk"] = avg > ns ? pyround((nt[1] - avg) / (avg - ns), 2) : NaN;
  const char *names[] = {"buy", "targets", "stop"};
  double fs[] = {dip, tgt, stp};
  for(int i = 0; i < 3; i++) if(std::fabs(fs[i] - 1) >= 0.005) notes.push_back(std::string(names[i]) + " x" + fmtf(fs[i], 2));
}

// regression.sip_row: doc = {"phases": {...}, "caps": {...}} ({} = no corrections)
inline void sip_row(Row &row, const json &doc, const std::string &phase) {
  if(!doc.is_object() || !doc.contains("phases") || !doc["phases"].is_object()) return;
  const json &fit = doc["phases"].contains(phase) ? doc["phases"][phase] : json();
  if(!truthy(fit) || !truthy(row, "Buy_Start")) return;
  const json &caps = doc.contains("sip_caps") ? doc["sip_caps"] : json::object();
  std::vector<std::string> notes;
  std::string key = phase == "regular" ? "Day_Trade_Score" : "Session_Score";
  opt raw = f(row, key);
  if(raw) {
    double off = truthy(get(fit, "score_offset")) ? num_or_nan(fit["score_offset"]) : 0.0;
    double adj = clamp(off + (phase == "regular" ? feature_points(row, fit, caps) : 0.0), -jnum(caps, "total", 12.0),
                       jnum(caps, "total_up", 5.0));
    if(std::fabs(adj) >= 0.05) {
      double nv = pyround(clamp(*raw + adj, 0.0, 100.0), 1);
      row[key] = nv;
      if(phase != "regular") row["Day_Trade_Score"] = nv;
      notes.push_back("score " + fmtpf(adj, 1));
    }
    row["Regression_Adj"] = pyround(adj, 1);
  }
  auto factor = [&](const char *k) { return truthy(get(fit, k)) ? num_or_nan(fit[k]) : 1.0; };
  // each factor inside its sip_caps range (the fit's writer clamps; a hand-edited frozen.json did not; review 11/20)
  auto capped = [&](double v, const char *k, double lo, double hi) {
    if(v != v) return 1.0;
    if(caps.contains(k) && caps[k].is_array() && caps[k].size() == 2 && caps[k][0].is_number() && caps[k][1].is_number()) {
      lo = caps[k][0].get<double>();
      hi = caps[k][1].get<double>();
    }
    return clamp(v, lo, hi);
  };
  double dip = capped(factor("dip_factor"), "dip", 0.70, 1.15), tgt = capped(factor("target_factor"), "target", 0.80, 1.15),
         stp = capped(factor("stop_factor"), "stop", 0.90, 1.20);
  if(std::max({std::fabs(dip - 1), std::fabs(tgt - 1), std::fabs(stp - 1)}) >= 0.005) regress_levels(row, dip, tgt, stp, notes);
  if(!notes.empty()) {
    std::string s = "regression (" + phase + "): ";
    for(size_t i = 0; i < notes.size(); i++) s += (i ? ", " : "") + notes[i];
    row["Regression_Note"] = s;
  }
}

}  // namespace siprun

#endif
