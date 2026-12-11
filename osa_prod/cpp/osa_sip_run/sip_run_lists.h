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
// sip_run_lists.h: from the scored rows to the day trade lists, as
// pipeline.run does it: mark_news_hot, the results DataFrame (sorted
// by SIP_Score, then Ticker), daytrade.build with the intraday bars as
// quotes.resolve_bars reads them (bars_source yahoo | auto | finviz).
// ----------------------------------------------------------- //
#ifndef OSA_SIP_RUN_LISTS_H
#define OSA_SIP_RUN_LISTS_H

#include "sip_run_daytrade.h"
#include "sip_run_score.h"

namespace siprun {

// pipeline.mark_news_hot: the stock's strongest hot entry (newest first on ties)
inline void mark_news_hot(Row &row, const json &entries) {
  const json *best = nullptr;
  int bs = -1;
  std::string bp;
  for(auto &e : entries) {
    if(!e.is_object() || !e.contains("symbol") || e["symbol"] != row["Ticker"]) continue;
    auto it = NEWS_SCORES.find(hot_rating(e));
    int sc = it == NEWS_SCORES.end() ? 0 : std::abs(it->second);
    std::string pub = e.contains("published") && truthy(e["published"]) && e["published"].is_string() ? e["published"].get<std::string>() : "";
    if(!best || sc > bs || (sc == bs && pub > bp)) { best = &e; bs = sc; bp = pub; }
  }
  if(!best) return;
  auto val = [&](const char *k) { return best->contains(k) ? (*best)[k] : json(""); };
  row["News_Hot_Rating"] = hot_rating(*best);
  row["News_Hot_Title"] = val("title");
  row["News_Hot_Time"] = val("published");
  row["News_Hot_Rule"] = val("rule");
}

// picks.mark_pick: Pick_Id / _Source / _Reason / _Size_Factor / _Priority on a row that is one of the run's picks
inline void mark_pick(Row &row, const std::vector<json> &picks) {
  for(auto &p : picks) {
    if(jstr(p, "ticker") != str(row, "Ticker")) continue;
    double sf = jnum(p, "size_factor", 1.0), pr = jnum(p, "priority", 0);
    row["Pick_Id"] = jstr(p, "id");
    row["Pick_Source"] = jstr(p, "source");
    row["Pick_Reason"] = jstr(p, "reason");
    row["Pick_Size_Factor"] = sf != 0 ? sf : 1.0;
    row["Pick_Priority"] = pr;
    return;
  }
}

inline std::vector<Row> results_rows(std::vector<Row> rows) {
  rows = frame_records(rows);
  std::stable_sort(rows.begin(), rows.end(), [](const Row &a, const Row &b) {
    opt x = f(a, "SIP_Score"), y = f(b, "SIP_Score");
    if(x.has_value() != y.has_value()) return x.has_value();        // NaN last
    if(x && y && *x != *y) return *x > *y;
    return str(a, "Ticker") < str(b, "Ticker");
  });
  return rows;
}

struct BarsReader {
  const RunBars &bars;
  json sources;
  std::string mode, period, interval;
  const json *inputs = nullptr;             // inputs.json and the model's rules: reanalyze
  const osacore::Params *params = nullptr;
  std::string daily_period = "1y";
  // pipeline.reanalyze: the model part of the row (no Ticker / Company / Sector / Industry) on the daily bars plus
  // today's provisional bar, or null when the daily bars already reach that day
  json reanalyze(const std::string &sym, const ProvBar &pb) const {
    if(!inputs || !params) return json();
    auto it = bars.daily.find(sym + "|" + daily_period + "|1d");
    if(it == bars.daily.end() || it->second.size() == 0 || it->second.date.back() >= pb.date) return json();
    osacore::Bars b = it->second;
    b.push(pb.date, pb.o, pb.h, pb.l, pb.c, pb.v);
    json entry = inputs->contains(sym) ? (*inputs)[sym] : json::object();
    std::string why;
    json row = osacore::analyze(sym, b, osacore::Inputs::from_json(entry), *params, why);
    if(row.is_null()) return row;
    score_types(row);
    for(const char *k : {"Ticker", "Company", "Sector", "Industry"}) row.erase(k);
    return row;
  }
  bool operator()(const std::string &sym, Frame &fr, std::string &source, bool &extrap) const {
    extrap = false;
    std::string key = sym + "|" + period + "|" + interval;
    bool answered = sources.contains(key);
    if(mode == "yahoo" || mode == "auto") {
      if(answered) {
        auto it = bars.minute.find(key);
        fr = it == bars.minute.end() ? Frame() : frame_from_lines(it->second);
        if(!fr.empty()) { source = truthy(sources[key]) ? sources[key].get<std::string>() : "yahoo"; return true; }
        if(mode == "yahoo") { source = "yahoo"; return true; }
      } else if(mode == "yahoo") return false;             // the error stops the bars (the list goes on)
    }
    // the Finviz quote store (quotes.finviz_bars): the run inputs carry its bars as "SYM|finviz|<interval>"
    std::string fk = sym + "|finviz|" + interval;
    auto it = bars.minute.find(fk);
    fr = it == bars.minute.end() ? Frame() : frame_from_lines(it->second);
    source = "finviz";
    if(!fr.empty() && sources.contains(fk) && sources[fk].is_string()) source = sources[fk].get<std::string>();
    extrap = source == "finviz (extrapolated)";
    return true;
  }
};

inline void strip_private(Row &r) {
  for(auto it = r.begin(); it != r.end();) {
    if(!it.key().empty() && it.key()[0] == '_') it = r.erase(it);
    else ++it;
  }
}

}  // namespace siprun

#endif
