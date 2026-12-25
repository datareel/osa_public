// SPDX-License-Identifier: GPL-3.0-or-later
#include "news_view.h"

#include <regex>
#include <set>

#include "calendar.h"
#include "json_io.h"
#include "news_store.h"

namespace osa::news {

bool veto_item(const Item &i) {
  static const std::set<std::string> rules = {"offering", "ATM program", "authorized share increase", "bankruptcy",
                                              "delisting / going concern"};
  static const std::regex form(R"(^(424B\d?|S-1|S-3|F-1|F-3)(/A)?$)", std::regex::icase);
  if(rules.count(i.rating_rule)) return true;
  if(i.kind == "filing" && i.extra.is_object() && i.extra.contains("form") && i.extra["form"].is_string())
    return std::regex_match(i.extra["form"].get<std::string>(), form);
  return false;
}

void NewsView::refresh(Ts now) {
  J st;
  if(!read_json(prod_data_ + "/news/status.json", st) || !st.is_object() || !st.contains("time")) {
    stale_ = true;
    stale_reason_ = "news status missing (" + prod_data_ + "/news/status.json)";
  } else if(now - st.value("time", Ts(0)) > static_cast<Ts>(max_age_) * 60) {
    stale_ = true;
    stale_reason_ = "news status is " + std::to_string((now - st.value("time", Ts(0))) / 60) + " min old (the news check is not running)";
  } else if(st.value("stale", true)) {
    stale_ = true;
    stale_reason_ = "news is stale: " + st.value("reason", std::string("?"));
  } else {
    stale_ = false;
    stale_reason_.clear();
  }
  by_symbol_.clear();
  Store store(prod_data_);
  for(Ts d : {now - 86400, now}) {
    for(const auto &i : store.day_items(et_day(d))) {
      if(!veto_item(i)) continue;
      for(const auto &s : i.symbols) by_symbol_[s].push_back(i);
    }
  }
}

NewsVerdict NewsView::check(const std::string &symbol, Ts now, int hours) const {
  NewsVerdict v;
  v.stale = stale_;
  auto it = by_symbol_.find(upper(symbol));
  if(it != by_symbol_.end())
    for(const auto &i : it->second)
      if(i.time >= now - static_cast<Ts>(hours) * 3600 && i.time <= now + 600) {
        v.veto = true;
        v.reason = i.rating_rule + ": " + i.title.substr(0, 120) + " (" + i.api + ", " + cal::et_iso(i.time) + " ET)";
        break;
      }
  if(!v.veto && v.stale) v.reason = stale_reason_;
  return v;
}

NewsGate news_gate(const TradeSettings &t, const NewsVerdict &v) {
  NewsGate g;
  if(!t.news_veto) return g;
  if(v.veto) {
    g.refuse = true;
    g.reason = "news veto: " + v.reason;
    return g;
  }
  if(v.stale) {
    g.refuse = t.news_stale_policy != NewsStalePolicy::Allow;   // Unset never loads with the veto on; refuse if it did
    g.reason = std::string(g.refuse ? "news stale, entry blocked (news_stale_policy block): " : "news stale, entry allowed (news_stale_policy allow): ") +
               v.reason;
  }
  return g;
}

}  // namespace osa::news
