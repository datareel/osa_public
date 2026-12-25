// SPDX-License-Identifier: GPL-3.0-or-later
// market_runners.h: `osa_services market runners` (docs/edge_cores.md): just before the open, the list of the day for the
// runner_shorts core, each row with its borrow quote, from the newest whole-market snapshot file (nothing new is asked
// for the market). Which stocks make the list is a private rule: in this public copy runner_candidates is a PRIVATE
// CORE STUB that lists none. One list a day, never written again: the core's day replays from it.
#ifndef OSA_MARKET_RUNNERS_H
#define OSA_MARKET_RUNNERS_H

#include <map>
#include <string>
#include <vector>

#include "market_json.h"
#include "news_source.h"
#include "types.h"

namespace osa::market {

struct Runner {
  std::string symbol;
  double last_close = 0, day_before = 0, price = 0, change = 0, pre_dollars = 0;
  std::string borrow = "unknown";   // easy_to_borrow | quoted | the broker's reason
  double fee = 0;                   // dollars a share
  long long shares = 0;
};
// a common stock by its name and symbol (no fund, warrant, unit, right, preferred, blank check company)
bool common_stock(const std::string &symbol, const std::string &name);
// the candidates in a snapshots document at now (before the open), the biggest mover first
std::vector<Runner> runner_candidates(const J &snapshots, const std::map<std::string, std::string> &names, Ts now, size_t most = 60);
// one answer of the borrow quotes, put on the rows it names
bool parse_borrow_answer(const std::string &body, std::vector<Runner> &rows, std::string &why);

struct RunnersReport {
  bool ok = false;
  bool there = false;   // today's list was already written: kept
  size_t rows = 0, quoted = 0;
  std::vector<std::string> dropped;   // SYMBOL: why
  std::string file, error;
};
// snapshots: the folder of <epoch>.json files and assets.json's place (market/snapshots); file: the list to write
RunnersReport runners_cycle(news::Fetcher &f, const std::string &snapshots, const std::string &file, Ts now);

}  // namespace osa::market

#endif
