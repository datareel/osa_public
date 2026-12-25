// SPDX-License-Identifier: GPL-3.0-or-later
// plan_list.h (A258): a core's waiting rows against the whole plan list of a new file version. the old OSA's trader read
// the plan list every cycle and entered only rows still on it (trader_cycle.inc todays_plan / enter); osa_prod handed a core
// only the new rows, and a row waiting in the core (max_open_positions, a switch, the drift rule) was retried every
// minute until placed or refused, after it had left the list (12/21-12/22: 9 fills of rows on neither of the two
// newest lists). With the list: a waiting row that is not on it stops waiting; one that is takes the list's newest row
// in full (score, direction, entry state, the switch inputs). A working (placed) entry is not touched: the old OSA did not
// cancel one either.
#ifndef OSA_PLAN_LIST_H
#define OSA_PLAN_LIST_H

#include <map>
#include <string>
#include <vector>

#include "market_source.h"

namespace osa {

// pending: symbol -> the waiting row. Returns the symbols that stopped waiting (left the list).
inline std::vector<std::string> apply_plan_list(std::map<std::string, PlanRow> &pending, const std::vector<PlanRow> &list) {
  std::vector<std::string> dropped;
  for(auto it = pending.begin(); it != pending.end();) {
    const PlanRow *now = nullptr;
    for(const PlanRow &r : list)
      if(r.symbol == it->first && r.side == it->second.side) now = &r;   // the last row of the symbol wins (as the file)
    if(!now) {
      dropped.push_back(it->first);
      it = pending.erase(it);
      continue;
    }
    it->second = *now;
    ++it;
  }
  return dropped;
}

// A258 (the state-based reader, the old OSA trader_cycle.inc cycle_: todays_plan() then enter(plan) every cycle): once a
// list has come (a live day), the core's rows ARE the newest list. Each minute every listed row is tried again, so a
// row refused for a reason that passes (readiness, the liquidity floor, a halt, the macro pause, max_open_positions)
// is entered when it clears while it is still listed, and a row that left the list is never entered. Before any
// list (a replay of a day recorded before A258): off, the core keeps its rows as before.
struct PlanListState {
  bool on = false;
  std::map<std::string, PlanRow> rows;   // symbol -> the listed row (the last one of the symbol in the file)
  // the new list; returns the symbols that were listed or waiting before and are not now
  std::vector<std::string> take(const std::vector<PlanRow> &list, const std::map<std::string, PlanRow> &waiting) {
    std::map<std::string, PlanRow> next;
    for(const PlanRow &r : list) next[r.symbol] = r;
    std::vector<std::string> gone;
    for(const auto &kv : rows)
      if(!next.count(kv.first)) gone.push_back(kv.first);
    for(const auto &kv : waiting)
      if(!next.count(kv.first) && !rows.count(kv.first)) gone.push_back(kv.first);
    rows.swap(next);
    on = true;
    return gone;
  }
  std::vector<PlanRow> listed() const {
    std::vector<PlanRow> v;
    for(const auto &kv : rows) v.push_back(kv.second);
    return v;
  }
};

}  // namespace osa

#endif
