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
// sip_run_select.h: which stocks a SIP run analyzes (a port of the
// first part of pipeline.run): the requested tickers, the universe's
// best `candidates` (all of a seed list), the top daytrade_gainers of
// the gainers screen by change, the news hot list's up-rated picks (then
// every other hot stock, personal 12/07) and
// the hot picks of the run's session (picks.py run_picks / add_picks).
// ----------------------------------------------------------- //
#ifndef OSA_SIP_RUN_SELECT_H
#define OSA_SIP_RUN_SELECT_H

#include <algorithm>
#include <numeric>
#include <set>

#include "sip_run_io.h"

namespace siprun {

// news_source.UP_RATINGS
inline bool up_rating(const std::string &r) { return r == "explode" || r == "up_lot"; }

// pipeline.hot_rating: the instant check's rating after, else the news rating
inline std::string hot_rating(const json &e) {
  std::string a = e.contains("rating_after") && e["rating_after"].is_string() ? e["rating_after"].get<std::string>() : "";
  if(!a.empty()) return a;
  return e.contains("rating") && e["rating"].is_string() ? e["rating"].get<std::string>() : "";
}

// picks.order_key: manual first, then priority (high first), then the oldest, then the ticker
inline bool pick_before(const json &a, const json &b) {
  auto manual = [](const json &p) { return jstr(p, "source").rfind("manual:", 0) == 0; };
  bool ma = manual(a), mb = manual(b);
  if(ma != mb) return ma;
  double pa = jnum(a, "priority", 0), pb = jnum(b, "priority", 0);
  if(pa != pb) return pa > pb;
  std::string ca = jstr(a, "created"), cb = jstr(b, "created");
  if(ca != cb) return ca < cb;
  return jstr(a, "ticker") < jstr(b, "ticker");
}

// picks.run_picks: the picks a run uses (side long, the run's session among the pick's sessions, one per ticker)
inline std::vector<json> run_picks(const json &entries, const std::string &phase) {
  std::vector<json> all, out;
  if(entries.is_array()) for(auto &e : entries) if(e.is_object()) all.push_back(e);
  std::stable_sort(all.begin(), all.end(), pick_before);
  std::set<std::string> seen;
  for(auto &p : all) {
    std::string t = jstr(p, "ticker");
    if(t.empty() || seen.count(t) || jstr(p, "side", "long") != "long") continue;
    bool in = true;
    if(p.contains("sessions") && p["sessions"].is_array() && !p["sessions"].empty()) {
      in = false;
      for(auto &x : p["sessions"]) if(x.is_string() && x.get<std::string>() == phase) in = true;
    }
    if(!in) continue;
    seen.insert(t);
    out.push_back(p);
  }
  return out;
}

struct Entry {                  // a stock's screen entry (pipeline.run's `screened`)
  std::string origin;           // universe | gainers | news_hot | picks | (empty: requested only)
  long row = -1;                // its row in the universe or the gainers table
  std::string source;
  double gainer_change = NaN;   // set when it is one of the top gainers
};

struct Selection {
  std::vector<std::string> symbols;
  std::map<std::string, Entry> screened;
  std::vector<std::string> added_gainers, added_news_hot, added_picks, top_gainers;
  size_t limit = 0;
};

inline Selection select(const RunInputs &in) {
  Selection s;
  const json &st = in.settings;
  std::set<std::string> seen;
  auto add = [&](const std::string &t) {
    if(t.empty() || seen.count(t)) return false;
    seen.insert(t);
    s.symbols.push_back(t);
    return true;
  };
  const Table &u = in.universe;
  for(size_t r = 0; r < u.size(); r++) {
    const std::string &t = u.cell(r, "Ticker");
    if(t.empty() || s.screened.count(t)) continue;   // to_dict + dict: the last row of a ticker wins
    s.screened[t] = Entry();
  }
  for(size_t r = 0; r < u.size(); r++) {
    const std::string &t = u.cell(r, "Ticker");
    if(t.empty()) continue;
    Entry &e = s.screened[t];
    e.origin = "universe"; e.row = (long)r; e.source = u.cell(r, "Source");
  }
  s.limit = jstr(st, "source") == "seed" ? u.size() : (size_t)std::max(0.0, jnum(st, "candidates", 50));
  if(in.meta.contains("tickers") && in.meta["tickers"].is_array())
    for(auto &t : in.meta["tickers"]) if(t.is_string()) add(t.get<std::string>());
  for(size_t r = 0; r < u.size() && r < s.limit; r++) add(u.cell(r, "Ticker"));

  // the top gainers by change, biggest first (NaN last); ties keep the screen's order
  const Table &g = in.gainers;
  int ng = (int)jnum(st, "daytrade_gainers", 40);    // = Settings.daytrade_gainers (the run records it)
  if(!g.empty() && ng > 0 && g.has("Change")) {
    std::vector<size_t> ix(g.size());
    std::iota(ix.begin(), ix.end(), 0);
    std::vector<double> chg(g.size());
    for(size_t r = 0; r < g.size(); r++) chg[r] = g.num(r, "Change");
    std::stable_sort(ix.begin(), ix.end(), [&](size_t a, size_t b) {
      bool na = std::isnan(chg[a]), nb = std::isnan(chg[b]);
      if(na || nb) return !na && nb;
      return chg[a] > chg[b];
    });
    for(size_t k = 0; k < ix.size() && (int)k < ng; k++) {
      size_t r = ix[k];
      std::string t = g.cell(r, "Ticker");
      s.top_gainers.push_back(t);
      auto it = s.screened.find(t);
      if(it == s.screened.end()) {
        Entry e;
        e.origin = "gainers"; e.row = (long)r;
        e.source = g.cell(r, "Source").empty() ? "Finviz gainers" : g.cell(r, "Source");
        it = s.screened.emplace(t, e).first;
      }
      it->second.gainer_change = chg[r];
      if(add(t)) s.added_gainers.push_back(t);
    }
  }

  // the news hot list's up-rated stocks (pipeline.add_news_hot)
  if(jbool(st, "news_hot", true)) {
    for(auto &e : in.news_hot) {
      if(!e.is_object() || !e.contains("symbol") || !e["symbol"].is_string()) continue;
      std::string t = e["symbol"].get<std::string>();
      if(t.empty() || !up_rating(hot_rating(e))) continue;
      if(!s.screened.count(t)) { Entry x; x.origin = "news_hot"; x.source = "News hot"; s.screened[t] = x; }
      if(add(t)) s.added_news_hot.push_back(t);
    }
    // personal 12/07 ("You can rate the news but send it all to all cores"): every other hot stock, whatever its
    // rating, joins the analysis after the up-rated ones, so every core sees its technicals; the rating stays on the
    // row (News_Hot_Rating) for the lists and gates. news_hot_all_max: 0 = all
    if(jbool(st, "news_hot_all", true)) {
      int room = (int)jnum(st, "news_hot_all_max", 0), n = 0;
      for(auto &e : in.news_hot) {
        if(!e.is_object() || !e.contains("symbol") || !e["symbol"].is_string()) continue;
        std::string t = e["symbol"].get<std::string>();
        if(t.empty()) continue;
        if(room > 0 && n >= room) break;
        if(!s.screened.count(t)) { Entry x; x.origin = "news_hot"; x.source = "News hot"; s.screened[t] = x; }
        if(add(t)) { s.added_news_hot.push_back(t); n++; }
      }
    }
  }

  // the hot picks of the run's session (picks.add_picks)
  for(auto &p : run_picks(in.picks, in.phase.empty() ? session_phase(in.now) : in.phase)) {
    std::string t = jstr(p, "ticker");
    if(!s.screened.count(t)) { Entry x; x.origin = "picks"; x.source = "Hot pick"; s.screened[t] = x; }
    if(add(t)) s.added_picks.push_back(t);
  }
  return s;
}

inline json selection_json(const RunInputs &in, const Selection &s) {
  json out = json::object();
  out["stamp"] = in.stamp;
  out["phase"] = session_phase(in.now);
  out["limit"] = s.limit;
  out["symbols"] = s.symbols;
  out["top_gainers"] = s.top_gainers;
  out["added_gainers"] = s.added_gainers;
  out["added_news_hot"] = s.added_news_hot;
  out["added_picks"] = s.added_picks;
  json ent = json::object();
  for(auto &t : s.symbols) {
    auto it = s.screened.find(t);
    json e = json::object();
    if(it != s.screened.end()) {
      e["origin"] = it->second.origin;
      e["source"] = it->second.source;
      if(!std::isnan(it->second.gainer_change)) e["gainer_change"] = it->second.gainer_change;
    } else e["origin"] = "";
    ent[t] = e;
  }
  out["entries"] = ent;
  return out;
}

}  // namespace siprun

#endif
