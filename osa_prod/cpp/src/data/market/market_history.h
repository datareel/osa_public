// SPDX-License-Identifier: GPL-3.0-or-later
// market_history.h: the TAM / FAM bar history (the old OSA osa_market_reader hold_history, recorded by the hold runs as
// var/osa_hold/<tam|fam>/bars_latest.json). Each symbol's bars from a start day, split and dividend adjusted
// (adjustment all), regular hours: daily bars dated by the US Eastern session day; hourly bars built from 30 minute
// bars the way Yahoo cuts the hours (9:30, 10:30, ..., 15:30).
//
// bars_latest.json: {"1d": {SYM: [["YYYY-MM-DD", o, h, l, c, v], ...]}, "60m": {SYM: [[UTC s, o, h, l, c, v], ...]}},
// symbols sorted, Python json.dumps, no newline at the end. OTT (hold cone), the hold agent and osa_prod's hold cores read it.
// The symbols and start days come from the hold model (its pool and plans): `osa_services market history` takes them.
#ifndef OSA_MARKET_HISTORY_H
#define OSA_MARKET_HISTORY_H

#include <map>
#include <string>
#include <vector>

#include "market_fetch.h"

namespace osa::market {

// interval "1d" or "60m"; start_day YYYY-MM-DD; the symbols, duplicates asked once
BarsResult fetch_history(news::Fetcher &f, const std::vector<std::string> &chain, const std::string &interval, const std::string &start_day,
                         const std::vector<std::string> &symbols, Ts now = 0);

struct HoldHistory {
  std::map<std::string, std::map<std::string, std::vector<RawBar>>> got;   // interval -> symbol -> bars
  void add(const std::string &interval, const BarSet &bars);
  std::string text() const;   // the bars_latest.json text
};

}  // namespace osa::market

#endif
