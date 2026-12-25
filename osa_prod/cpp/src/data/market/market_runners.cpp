// SPDX-License-Identifier: GPL-3.0-or-later
#include "market_runners.h"

#include <algorithm>
#include <cstdlib>
#include <filesystem>
#include <regex>
#include <set>

#include "calendar.h"
#include "json_get.h"
#include "json_io.h"
#include "market_splits.h"
#include "sources/sources.h"

namespace fs = std::filesystem;

namespace osa::market {

namespace {
const osa::J &part(const osa::J &o, const char *k) {
  static const osa::J none = osa::J::object();
  return o.is_object() && o.contains(k) && o[k].is_object() ? o[k] : none;
}
double text_number(const osa::J &o, const char *k) {   // the quotes give their numbers as text
  if(!o.is_object() || !o.contains(k)) return 0;
  return o[k].is_string() ? std::atof(o[k].get<std::string>().c_str()) : o[k].is_number() ? o[k].get<double>() : 0;
}
std::string trading_day_before(const cal::Date &d) {
  long long n = cal::days_from_civil(d) - 1;
  while(!cal::is_trading_day(cal::civil_from_days(n))) n--;
  return cal::iso(cal::civil_from_days(n));
}
std::string failure(const news::Response &a) { return "HTTP " + std::to_string(a.status) + (a.error.empty() ? "" : " " + a.error); }
}  // namespace

bool common_stock(const std::string &symbol, const std::string &name) {
  static const std::regex fund(R"(\b(ETF|ETN|Fund|Funds|ProShares|iShares|Direxion|SPDR|Vanguard|Index|Portfolio|Strategy Shares|Notes|Shares Trust|Trust Units|VelocityShares|GraniteShares|Bull|Bear|2X|3X|1X|Income Trust|Municipal|Closed)\b)",
                               std::regex::icase | std::regex::optimize);
  static const std::regex other(R"(\b(Warrants?|Rights?|Units?|Preferred|Preference|Depositary Shares, each|Debentures?|Senior Notes|Acquisition Corp)\b)",
                                std::regex::icase | std::regex::optimize);
  if(symbol.empty()) return false;
  char last = symbol.back();
  if(symbol.find('.') != std::string::npos && last != 'A' && last != 'B') return false;
  if(symbol.size() == 5 && std::string("WRUPZ").find(last) != std::string::npos) return false;
  return !std::regex_search(name, fund) && !std::regex_search(name, other);
}

// PRIVATE CORE STUB: which stocks make the list is the private edge core's rule (cores/edge_rules.h); this public copy
// lists none, so the runner_shorts stub core gets an empty list
std::vector<Runner> runner_candidates(const osa::J &, const std::map<std::string, std::string> &, Ts, size_t) { return {}; }

bool parse_borrow_answer(const std::string &body, std::vector<Runner> &rows, std::string &why) {
  osa::J j = osa::J::parse(body, nullptr, false);
  if(!j.is_object() || (!j.contains("quotes") && !j.contains("errors"))) {
    why = "borrow quotes: not the answer's form";
    return false;
  }
  auto each = [&](const char *k, auto &&fn) {
    if(j.contains(k) && j[k].is_array())
      for(const osa::J &x : j[k])
        for(Runner &r : rows)
          if(r.symbol == json_text(x, "symbol")) fn(r, x);
  };
  each("quotes", [](Runner &r, const osa::J &x) {
    r.borrow = "quoted";
    r.fee = text_number(x, "price");
    r.shares = static_cast<long long>(text_number(x, "available_qty"));
  });
  each("errors", [](Runner &r, const osa::J &x) { r.borrow = json_text(x, "code", "refused"); });
  return true;
}

RunnersReport runners_cycle(news::Fetcher &f, const std::string &snapshots, const std::string &file, Ts now) {
  RunnersReport r;
  r.file = file;
  cal::EtTime et = cal::to_et(now);
  std::string day = cal::iso(et.date);
  osa::J had;
  if(read_json(file, had) && json_text(had, "day") == day) {
    r.ok = r.there = true;
    return r;
  }
  if(!cal::is_trading_day(et.date) || et.minute < 480 || et.minute >= 570) {
    r.error = "the list is made from 08:00 to 09:30 ET on a trading day";
    return r;
  }
  // the newest snapshot of the last 10 minutes
  Ts best = 0;
  std::error_code ec;
  for(const auto &e : fs::directory_iterator(snapshots + "/sip", ec)) {
    Ts t = std::atoll(e.path().filename().string().c_str());
    if(e.path().extension() == ".json" && t <= now && t > best) best = t;
  }
  osa::J doc, assets;
  if(best < now - 600 || !read_json(snapshots + "/sip/" + std::to_string(best) + ".json", doc)) {
    r.error = "no whole-market snapshot of the last 10 minutes";
    return r;
  }
  std::map<std::string, std::string> names;
  if(read_json(snapshots + "/assets.json", assets) && assets.is_object())
    for(auto it = assets.begin(); it != assets.end(); ++it)
      if(it->is_string()) names[it.key()] = it->get<std::string>();
  if(names.empty()) {   // without the names a fund or a warrant would pass
    r.error = "no asset names";
    return r;
  }
  std::vector<Runner> rows = runner_candidates(doc, names, now);
  if(!rows.empty()) {
    std::vector<std::string> syms;
    std::vector<std::pair<std::string, std::string>> pairs;
    std::string list;
    for(const Runner &x : rows) {
      syms.push_back(x.symbol);
      pairs.push_back({x.symbol, x.symbol});
      list += (list.empty() ? "" : ",") + x.symbol;
    }
    // 1. a split from the day before to today: its gap is not a move. No answer: no list (the next run tries again)
    news::Request q = sources::corporate_actions_request(rows[0].symbol, trading_day_before(et.date), day, "");
    q.params[0].second = list;
    q.params.push_back({"data_quality", "all"});
    q.symbols = syms;
    news::Response a = f.get(q);
    if(a.status == 400) {   // the parameter refused: the plain form (as splits_cycle)
      q.params.pop_back();
      a = f.get(q);
    }
    std::vector<Split> splits;
    std::string token, why;
    if(a.status != 200 || !parse_splits_answer(a.body, pairs, splits, token, why)) {
      r.error = "corporate actions: " + (why.empty() ? failure(a) : why);
      return r;
    }
    std::set<std::string> split;
    for(const Split &s : splits) split.insert(s.symbol);
    for(const std::string &s : split) r.dropped.push_back(s + ": a split");
    rows.erase(std::remove_if(rows.begin(), rows.end(), [&](const Runner &x) { return split.count(x.symbol) > 0; }), rows.end());
    // 2. the dollars traded since 04:00 (missing: the core counts them from its own bars)
    Ts from = cal::from_et(et.date, 240);
    token.clear();
    for(int page = 0; page < 10; page++) {
      news::Response b = f.get(sources::bars_request("alpaca_sip", syms, "1Min", from, now, "raw", token));
      osa::J j = b.status == 200 ? osa::J::parse(b.body, nullptr, false) : osa::J();
      if(!j.is_object()) {
        r.dropped.push_back("the 1 minute bars: " + failure(b));
        break;
      }
      for(Runner &x : rows)
        if(j.contains("bars") && j["bars"].is_object() && j["bars"].contains(x.symbol) && j["bars"][x.symbol].is_array())
          for(const osa::J &m : j["bars"][x.symbol])
            x.pre_dollars += (json_number(m, "h") + json_number(m, "l") + json_number(m, "c")) / 3 * json_number(m, "v");
      token = json_text(j, "next_page_token");
      if(token.empty()) break;
    }
    // 3. the borrow quotes, 50 at a time (no answer: "unknown", written down and not traded)
    for(size_t i = 0; i < rows.size(); i += 50) {
      std::vector<std::string> ask;
      for(size_t k = i; k < std::min(rows.size(), i + 50); k++) ask.push_back(rows[k].symbol);
      news::Response b = f.get(sources::borrow_quotes_request(ask));
      if(b.status != 200 || !parse_borrow_answer(b.body, rows, why)) r.dropped.push_back("borrow quotes: " + (b.status == 200 ? why : failure(b)));
    }
  }
  osa::J out = osa::J::array();
  for(const Runner &x : rows) {
    r.quoted += x.borrow != "unknown";
    out.push_back(osa::J{{"symbol", x.symbol}, {"last_close", x.last_close}, {"day_before", x.day_before}, {"price", x.price},
                          {"change", x.change}, {"pre_dollars", x.pre_dollars},
                          {"borrow", osa::J{{"status", x.borrow}, {"fee", x.fee}, {"shares", x.shares}}}});
  }
  r.rows = rows.size();
  fs::create_directories(fs::path(file).parent_path(), ec);
  r.ok = atomic_write(file, osa::J{{"schema", "runner_candidates/1"}, {"day", day}, {"made", cal::et_iso(now)}, {"snapshot", best},
                                    {"rows", out}, {"dropped", r.dropped}}.dump(1) + "\n", &r.error);
  return r;
}

}  // namespace osa::market
