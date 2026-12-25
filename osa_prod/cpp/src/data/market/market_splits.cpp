// SPDX-License-Identifier: GPL-3.0-or-later
#include "market_splits.h"

#include <algorithm>
#include <filesystem>
#include <set>

#include "calendar.h"
#include "json_io.h"
#include "sources/sources.h"

namespace osa::market {

namespace {
std::string day_offset(Ts now, int days) {
  return cal::iso(cal::civil_from_days(cal::days_from_civil(cal::to_et(now).date) + days));
}
}  // namespace

bool parse_splits_answer(const std::string &body, const std::vector<std::pair<std::string, std::string>> &names, std::vector<Split> &out,
                         std::string &next_token, std::string &why) {
  osa::J d = osa::J::parse(body, nullptr, false);
  if(d.is_discarded() || !d.is_object() || !d.contains("corporate_actions") || !d["corporate_actions"].is_object()) {
    why = "corporate actions: not the answer's form";
    return false;
  }
  osa::J list = osa::J::array();
  for(const char *k : {"forward_splits", "reverse_splits"})
    if(d["corporate_actions"].contains(k) && d["corporate_actions"][k].is_array())
      for(const auto &x : d["corporate_actions"][k])
        if(x.is_object() && x.contains("symbol") && x["symbol"].is_string())
          for(const auto &n : names)
            if(n.first == x["symbol"].get<std::string>()) {
              osa::J y = x;
              y["symbol"] = n.second;
              list.push_back(y);
            }
  for(const Split &s : parse_splits(list)) out.push_back(s);
  next_token = d.contains("next_page_token") && d["next_page_token"].is_string() ? d["next_page_token"].get<std::string>() : "";
  return true;
}

std::vector<Dividend> dividends_of_answer(const std::string &body, const std::vector<std::pair<std::string, std::string>> &names) {
  osa::J d = osa::J::parse(body, nullptr, false), list = osa::J::array();
  if(d.is_object() && d.contains("corporate_actions") && d["corporate_actions"].is_object() && d["corporate_actions"].contains("cash_dividends") &&
     d["corporate_actions"]["cash_dividends"].is_array())
    for(const auto &x : d["corporate_actions"]["cash_dividends"])
      if(x.is_object() && x.contains("symbol") && x["symbol"].is_string())
        for(const auto &n : names)
          if(n.first == x["symbol"].get<std::string>()) {
            osa::J y = x;
            y["symbol"] = n.second;
            list.push_back(y);
          }
  return parse_dividends(list);
}

std::vector<std::string> held_symbols(const std::string &prod_root) {
  std::set<std::string> all;
  for(const char *dir : {"/var/hold", "/var/cores"}) {
    std::error_code ec;
    for(const auto &e : std::filesystem::directory_iterator(prod_root + dir, ec)) {
      const std::string n = e.path().filename().string();
      if((n.rfind("hold_symbols", 0) != 0 && n.rfind("day_symbols", 0) != 0) || e.path().extension() != ".json") continue;
      osa::J j;
      if(!read_json(e.path().string(), j) || !j.is_object() || !j.contains("symbols") || !j["symbols"].is_array()) continue;
      for(const auto &s : j["symbols"])
        if(s.is_string()) all.insert(s.get<std::string>());
    }
  }
  return {all.begin(), all.end()};
}

SplitsReport splits_cycle(news::Fetcher &f, const std::string &out, const std::vector<std::string> &symbols, Ts now, int days_back,
                          int days_ahead) {
  SplitsReport r;
  r.file = splits_path(out);
  const std::string from = day_offset(now, -days_back), to = day_offset(now, days_ahead);
  // (Alpaca's name, ours); an index or a foreign listing has none
  std::vector<std::pair<std::string, std::string>> names;
  std::set<std::string> asked;
  for(const auto &s : symbols) {
    news::Request q = sources::corporate_actions_request(s, from, to, "");
    if(q.url.empty() || !asked.insert(s).second) continue;
    names.push_back({q.params[0].second, s});
  }
  r.symbols = names.size();
  if(names.empty()) {
    r.error = "no symbols";
    return r;
  }
  std::vector<Split> got;
  osa::J paid = osa::J::array();   // the dividends of every page
  for(size_t i = 0; i < names.size(); i += 100) {
    std::vector<std::pair<std::string, std::string>> part(names.begin() + static_cast<long>(i),
                                                         names.begin() + static_cast<long>(std::min(names.size(), i + 100)));
    std::string list, token;
    for(const auto &n : part) list += (list.empty() ? "" : ",") + n.first;
    bool all_quality = true;   // Alpaca leaves a split it has not processed yet out unless asked for "all"
    for(int page = 0; page < 20; page++) {
      news::Request q = sources::corporate_actions_request(part[0].second, from, to, token);
      q.params[0].second = list;
      for(auto &p : q.params)
        if(p.first == "types") p.second += ",cash_dividend";
      if(all_quality) q.params.push_back({"data_quality", "all"});
      q.symbols.clear();
      for(const auto &n : part) q.symbols.push_back(n.second);
      news::Response a = f.get(q);
      r.requests++;
      if(a.status == 400 && all_quality && page == 0) {   // the parameter refused: the plain form
        all_quality = false;
        page--;
        continue;
      }
      if(a.status != 200) {
        r.error = "HTTP " + std::to_string(a.status) + (a.error.empty() ? "" : " " + a.error);
        return r;
      }
      if(!parse_splits_answer(a.body, part, got, token, r.error)) return r;
      for(const Dividend &x : dividends_of_answer(a.body, part)) paid.push_back(dividend_json(x));
      if(token.empty()) break;
      if(page == 19) {
        r.error = "more than 20 pages";
        return r;
      }
    }
  }
  std::vector<Split> known;
  load_splits(r.file, known);
  for(const Split &s : known)   // a stock that left the lists keeps its split while it is in the window
    if(!asked.count(s.symbol) && s.ex_date >= from) {
      got.push_back(s);
      r.kept++;
    }
  std::vector<Dividend> had;
  load_dividends(r.file, had);
  for(const Dividend &x : had)
    if(!asked.count(x.symbol) && x.ex_date >= from) paid.push_back(dividend_json(x));
  const std::vector<Dividend> divs = parse_dividends(paid);
  paid = osa::J::array();
  for(const Dividend &x : divs) paid.push_back(dividend_json(x));
  r.dividends = divs.size();
  osa::J list = osa::J::array();
  for(const Split &s : got) list.push_back(split_json(s));
  std::vector<Split> all = parse_splits(list);   // sorted, one a symbol and day
  list = osa::J::array();
  for(const Split &s : all) list.push_back(split_json(s));
  r.splits = all.size();
  osa::J doc{{"schema", "splits/1"}, {"updated", cal::et_iso(now)}, {"from", from}, {"to", to}, {"symbols", r.symbols}, {"splits", list}, {"dividends", paid}};
  r.ok = atomic_write(r.file, doc.dump(1) + "\n", &r.error);
  return r;
}

}  // namespace osa::market
