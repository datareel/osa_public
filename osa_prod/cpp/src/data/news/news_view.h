// SPDX-License-Identifier: GPL-3.0-or-later
// news_view.h: what a core asks about news before a long entry (the one news rule left in osa_prod, docs/
// subsystem_review.md "news slots, news_gate and news book"): is there fresh dilution / offering / bankruptcy /
// delisting news on this stock? The view reads the osa_prod day files (today and yesterday, US Eastern) and the service's
// status.json, and answers {veto, reason, stale}. It fails safe: when the news is stale (status.json missing, older
// than 15 min, or saying stale) the answer says stale with the reason, and news_gate() applies the core's typed
// news_stale_policy (block: refuse, allow: let it through, but the decision carries "news stale" in its reason).
// Never a silent pass.
//
// The veto rules (the old OSA rating rules that were right on the measured days: AUID, BNGO, CBIO, EZGO, 424B5s):
// rating_rule offering, ATM program, authorized share increase, bankruptcy, delisting / going concern; or an SEC
// filing whose form is 424B*, S-1, S-3, F-1 or F-3 (with /A).
#ifndef OSA_NEWS_VIEW_H
#define OSA_NEWS_VIEW_H

#include <map>
#include <string>
#include <vector>

#include "news_item.h"
#include "settings.h"

namespace osa::news {

struct NewsVerdict {
  bool veto = false;
  std::string reason;   // the veto's item ("offering: <title>"), or why the news is stale
  bool stale = false;
};

class NewsView {
public:
  explicit NewsView(std::string prod_data, int status_max_age_min = 15) : prod_data_(std::move(prod_data)), max_age_(status_max_age_min) {}
  // read what is new (the day files of now's day and the day before, status.json); cheap to call every cycle
  void refresh(Ts now);
  NewsVerdict check(const std::string &symbol, Ts now, int hours) const;
  bool stale() const { return stale_; }
  const std::string &stale_reason() const { return stale_reason_; }

private:
  std::string prod_data_;
  int max_age_;
  bool stale_ = true;
  std::string stale_reason_ = "news not read yet";
  std::map<std::string, std::vector<Item>> by_symbol_;   // veto items only
};

bool veto_item(const Item &i);

struct NewsGate {
  bool refuse = false;
  std::string reason;   // "" only when the veto is off, or the news is fresh and clean
};
// The core's decision from its settings and the verdict (news_veto off: never refuses, says nothing)
NewsGate news_gate(const TradeSettings &t, const NewsVerdict &v);

}  // namespace osa::news

#endif
