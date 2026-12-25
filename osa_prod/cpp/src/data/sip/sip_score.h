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
// sip_run_score.h: one row per analyzed stock (a port of
// pipeline.analyze_ticker + _finish_row + news_columns): the model part
// from osa_core_lib.h (model::analyze) on the run's daily bars and the
// profile / news inputs, then the run's own columns (news sources, age
// and rating, earnings, the screener's Company / Sector / Industry when
// the profile has none, Pre_Score, Source, Gainer_Change, TAM_Report).
// ----------------------------------------------------------- //
#ifndef OSA_SIP_SCORE_H
#define OSA_SIP_SCORE_H

#include <optional>

#include "sip_analyze.h"
#include "sip_select.h"

namespace osa::sip {

// bars.jsonl: the bars the run read, by request (symbol, period, interval)
struct RunBars {
  std::map<std::string, model::Bars> daily;              // "SYM|period|interval"
  std::map<std::string, std::vector<json>> minute;         // later stages
  json errors = json::object();                            // bar_errors.json

  bool load(const std::string &dir, std::string &err) {
    std::ifstream f(dir + "/bars.jsonl");
    if(!f) { err = "cannot read " + dir + "/bars.jsonl"; return false; }
    std::string line;
    auto num = [](const json &j, const char *k) {
      auto it = j.find(k);
      return (it != j.end() && it->is_number()) ? it->get<double>() : NaN;
    };
    while(std::getline(f, line)) {
      if(line.empty()) continue;
      json j;
      try { j = json::parse(line); } catch(...) { continue; }
      std::string key = jstr(j, "s") + "|" + jstr(j, "p") + "|" + jstr(j, "i");
      if(jstr(j, "k") == "d")
        daily[key].push(jstr(j, "d"), num(j, "o"), num(j, "h"), num(j, "l"), num(j, "c"), num(j, "v"));
      else minute[key].push_back(j);
    }
    std::string e2;
    if(!read_json(dir + "/bar_errors.json", errors, e2) || !errors.is_object()) errors = json::object();
    return true;
  }
};

inline std::optional<double> osacore_f(const json &r, const char *k) {
  auto it = r.find(k);
  if(it == r.end() || !it->is_number()) return std::nullopt;
  double v = it->get<double>();
  return std::isfinite(v) ? std::optional<double>(v) : std::nullopt;
}

inline json nan_null(double v) { return std::isfinite(v) ? json(v) : json(nullptr); }

// the score parts with the Python run's types (signals.score: a step's points are the int of its list, a missed
// step 0.0; Score_Squeeze = min(4.0, steps + small float)): the CSV prints 10 for an int, 10.0 for a float
inline void score_types(json &row) {
  auto as_int = [&](const char *k) { if(row[k].is_number()) row[k] = (int64_t)std::llround(row[k].get<double>()); };
  for(const char *k : {"Score_Catalyst", "Score_SAR", "Score_MACD", "Score_Trend", "Score_Breakout"}) as_int(k);
  for(const char *k : {"Score_Volume", "Score_Move", "Score_Range"})
    if(row[k].is_number() && row[k].get<double>() != 0) as_int(k);
  auto spf = osacore_f(row, "Short_Percent_Of_Float");
  if(spf && *spf >= 0.10 && row["Score_Squeeze"].is_number() && row["Score_Squeeze"].get<double>() < 4) as_int("Score_Squeeze");
}

// the old OSA's employees.py and crowdfunding.py columns (Employees*, Tiny_Staff, Tiny_Lab, Crowdfund*) are not ported:
// evidence only, never a refusal in 10 days, internal columns (never in the public CSV). See docs/sip_plan.md.

// One stock's row, or empty with `why` set (the Python run's DataError: skipped, in `failed`)
inline json score_row(const std::string &sym, const RunInputs &in, const RunBars &bars, const json &inputs,
                      const Selection &sel, const model::Params &p, int64_t now_ns, int64_t now_wall_ns,
                      std::string &why) {
  std::string period = jstr(in.settings, "history", "1y");
  auto it = bars.daily.find(sym + "|" + period + "|1d");
  if(it == bars.daily.end()) {
    auto e = bars.errors.find(sym);
    std::string k = period + "|1d|0";
    if(e != bars.errors.end() && e->contains(k)) why = (*e)[k].get<std::string>();
    else why = "no daily bars";
    return json();
  }
  if((int)it->second.size() < p.min_bars) {
    why = "only " + std::to_string(it->second.size()) + " bars returned, need at least " + std::to_string(p.min_bars);
    return json();
  }
  json entry = inputs.contains(sym) ? inputs[sym] : json::object();
  model::Inputs ti = model::Inputs::from_json(entry);
  json row = model::analyze(sym, it->second, ti, p, why);
  if(row.is_null()) return row;
  score_types(row);
  // pipeline.news_columns, after Reasons (the dict order of analyze_ticker's row)
  json model = row;
  row = json::object();
  for(auto it = model.begin(); it != model.end(); ++it) {
    row[it.key()] = it.value();
    if(it.key() == "Reasons") { row["News_Sources"] = nullptr; row["News_Age_Min"] = nullptr; row["News_Rating"] = nullptr; }
  }
  row["News_Sources"] = jstr(entry, "news_sources");
  auto nn = entry.find("news_newest_ns");
  bool naive = jbool(entry, "news_naive", false);
  int64_t ref = naive ? now_wall_ns : now_ns;
  if(nn != entry.end() && nn->is_number() && ref) {
    double sec = (double)(ref - nn->get<int64_t>()) / 1e9;
    row["News_Age_Min"] = model::py_round(std::max(0.0, sec / 60), 1);
  } else row["News_Age_Min"] = nullptr;
  row["News_Rating"] = jstr(entry, "news_rating");
  auto et = entry.find("earnings_ts");
  row["Earnings_Timestamp"] = et != entry.end() ? *et : json(nullptr);
  // _finish_row: the screener fills Company / Sector / Industry the profile has none of
  auto sc = sel.screened.find(sym);
  const Entry *se = sc != sel.screened.end() ? &sc->second : nullptr;
  const Table *tab = !se ? nullptr : se->origin == "universe" ? &in.universe : se->origin == "gainers" ? &in.gainers : nullptr;
  for(const char *k : {"Company", "Sector", "Industry"}) {
    bool empty = !row.contains(k) || row[k].is_null() || (row[k].is_string() && row[k].get<std::string>().empty());
    if(empty && tab && se->row >= 0) {
      const std::string &v = tab->cell((size_t)se->row, k);
      if(!v.empty()) row[k] = v;
    }
  }
  row["Pre_Score"] = (tab && se->row >= 0) ? nan_null(tab->num((size_t)se->row, "Pre_Score")) : json(nullptr);
  std::string source = se ? se->source : "";
  if(source.empty() && se && se->origin == "universe") row["Source"] = nullptr;   // NaN in the screen: kept (truthy)
  else row["Source"] = source.empty() ? "Requested" : source;
  row["Gainer_Change"] = se ? nan_null(se->gainer_change) : json(nullptr);
  row["TAM_Report"] = jstr(entry, "tam_report");
  return row;
}

inline model::Params params_from_settings(const json &st) {
  model::Params p;
  json j = json::object();
  // the model's live rules the run used (settings.model_params, model_params.py: the core's params file)
  if(st.contains("model_params") && st["model_params"].is_object())
    for(auto it = st["model_params"].begin(); it != st["model_params"].end(); ++it)
      if(it.key() != "sip") j[it.key()] = it.value();
  for(const char *k : {"fresh_bars", "min_score", "min_bars", "daytrade_lookback"})
    if(st.contains(k) && st[k].is_number()) j[k] = st[k];
  p.load(j);
  return p;
}

}  // namespace osa::sip

#endif
