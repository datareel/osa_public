// SPDX-License-Identifier: GPL-3.0-or-later
// sip_hv_universe.h: a core's universe from the hourly volume picks (sel_universe "hourly_volume"; docs/sip_plan.md
// "Hourly volume universe").
//
// The run's inputs carry the newest picks (hv_picks.json, market_hourly.h hv_picks/1; the SIP gather got their bars).
// With sel_universe "hourly_volume" a core's run lists from them alone:
//   - the universe is the picks, in their order (the highest hourly volume growth first): Source "Hourly volume",
//     Pre_Score 100, Price / Change / Volume / Avg_Volume from the picks; candidates = the picks' count;
//   - the gainers are kept only when they are picks or have strong news (explode / up_lot in the news hot list);
//   - sel_hv_x_score (default true): each stock's rank is 100 g / (g + 1) of its growth g (x_score), in place of the
//     scores, so the list keeps the picks' order; a stock with no growth reading ranks 0.
// Without picks the universe is empty (the core lists nothing rather than another screen). The default
// ("screener") changes nothing.
#ifndef OSA_SIP_HV_UNIVERSE_H
#define OSA_SIP_HV_UNIVERSE_H

#include <algorithm>
#include <set>
#include <string>

#include "sip_io.h"
#include "sip_select.h"

namespace osa::sip {

inline std::string hv_cell(const json &v) {
  if(v.is_string()) return v.get<std::string>();
  if(v.is_number_integer()) return std::to_string(v.get<long long>()) + ".0";
  if(v.is_number()) return v.dump();
  return "";
}

// in place; returns the number of picks used, -1 when the core's universe is not "hourly_volume"
inline int apply_hv_universe(RunInputs &in) {
  if(jstr(in.settings, "sel_universe", "screener") != "hourly_volume") return -1;
  const json picks = in.hv_picks.is_object() && in.hv_picks.contains("picks") && in.hv_picks["picks"].is_array()
                     ? in.hv_picks["picks"] : json::array();
  Table u;
  u.columns = in.universe.columns;
  for(const char *c : {"Ticker", "Price", "Change", "Volume", "Avg_Volume", "Rel_Volume", "Source", "Pre_Score"})
    if(std::find(u.columns.begin(), u.columns.end(), c) == u.columns.end()) u.columns.push_back(c);
  for(size_t i = 0; i < u.columns.size(); i++) u.index[u.columns[i]] = i;
  std::set<std::string> keep;
  for(const json &p : picks) {
    if(!p.is_object()) continue;
    std::string t = jstr(p, "symbol");
    if(t.empty() || keep.count(t)) continue;
    keep.insert(t);
    std::vector<std::string> row(u.columns.size());
    auto set = [&](const char *c, const std::string &v) { row[u.index[c]] = v; };
    set("Ticker", t);
    set("Price", hv_cell(p.value("price", json())));
    set("Change", hv_cell(p.value("change", json())));
    json dv = p.value("day_volume", json()), av = p.value("avg_volume", json());
    set("Volume", hv_cell(dv));
    set("Avg_Volume", hv_cell(av));
    if(dv.is_number() && av.is_number() && av.get<double>() > 0) set("Rel_Volume", json(dv.get<double>() / av.get<double>()).dump());
    set("Source", "Hourly volume");
    set("Pre_Score", "100.0");
    u.rows.push_back(row);
  }
  // the gainers: the picks and the stocks with strong news
  for(const json &e : in.news_hot)
    if(e.is_object() && e.contains("symbol") && e["symbol"].is_string() && up_rating(hot_rating(e))) keep.insert(e["symbol"].get<std::string>());
  Table g;
  g.columns = in.gainers.columns;
  g.index = in.gainers.index;
  for(size_t r = 0; r < in.gainers.size(); r++)
    if(keep.count(in.gainers.cell(r, "Ticker"))) g.rows.push_back(in.gainers.rows[r]);
  in.universe = u;
  in.gainers = g;
  in.settings["candidates"] = static_cast<double>(u.rows.size());
  if(jbool(in.settings, "sel_hv_x_score", true) && in.hv_picks.is_object() && in.hv_picks.contains("x_score") &&
     in.hv_picks["x_score"].is_object())
    in.settings["x_score"] = in.hv_picks["x_score"];
  return static_cast<int>(u.rows.size());
}

}  // namespace osa::sip

#endif
