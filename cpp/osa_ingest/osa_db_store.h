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
// osa_db_store.h: the storage backend interface of the OSA realtime
// object database (osa_ingest). A day's records - the 64-byte
// RecordHeader fields plus the raw source line - and the five ways
// to find them (time, ticker, rating, source, id) live in one
// backend per day folder:
//
//   datareel  events.gxd + by_*.btx (DataReel 7 gxDatabase / gxBtree;
//             the default, osa_ingest.cpp DayDb)
//   sqlite    events.sqlite (WAL; osa_db_sqlite.h SqliteDay)
//
// Both keep commit.bin (CommitBlock) current, so the heartbeat,
// proc_check and the gate table do not depend on the backend. The
// JSONL day files stay the source of truth: switching backends
// remakes the days from them (osa_ingest --backend X).
// ----------------------------------------------------------- //
#ifndef OSA_DB_STORE_H
#define OSA_DB_STORE_H

#include <algorithm>
#include <atomic>
#include <mutex>
#include <cstdint>
#include <functional>
#include <map>
#include <iostream>
#include <ostream>
#include <set>
#include <string>
#include <utility>
#include <vector>

#include "nlohmann/json.hpp"
#include "osa_record.h"

namespace osadb {

struct Query {
  std::string ticker, rating, source, id;
  int64_t since_us = 0;
  long limit = 0;
};

using Tickers = std::vector<std::pair<std::string, int>>;   // ticker, 1 = the item is ABOUT it
using Sources = std::vector<std::string>;

class DayStore {
public:
  std::string day, dir;
  bool writer = false, dirty = false;
  bool torn = false;                        // left inside a batch: the day must be remade (start() does it)
  inline static bool durable = true;        // make each commit durable (fdatasync / synchronous FULL)
  inline static uint64_t commits = 0, sync_us = 0;   // commits and the time their syncs took

  virtual ~DayStore() {}
  virtual const char *backend() const = 0;
  virtual bool open(const std::string &root, const std::string &d, bool write) = 0;
  virtual void close() = 0;
  // one record and its keys (not committed until publish)
  virtual bool append(RecordHeader h, const std::string &payload, const Tickers &tickers, const Sources &sources) = 0;
  virtual void publish() = 0;               // commit the batch
  virtual void beat() = 0;                  // the heartbeat in commit.bin
  // '' when the day is sound, else why not; ends: per source file index, where its last record's line ends
  virtual std::string verify(std::map<int, uint64_t> &ends) = 0;
  // every committed record in sequence order
  virtual size_t for_each(const std::function<void(const RecordHeader &, const std::string &)> &fn) = 0;
  // the payloads a query finds, in index order: 0 done, 1 busy (the writer was committing: ask again)
  virtual int query(const Query &q, std::vector<std::string> &out) = 0;
  virtual void stats(std::ostream &os) = 0;
};

// A by_ticker key holds 12 bytes: a longer ticker gets no key (refused, never truncated into another ticker's), and
// is logged once
const size_t TICKER_KEY_MAX = 12;
// 11/14/2026: thread safe (gxrepl's apply threads call it through the extractor), and quiet there
// (key_ticker_quiet: the extractor runs inside gxrepl, whose log is not osa_ingest's)
inline std::atomic<bool> key_ticker_quiet{false};
inline bool key_ticker(const std::string &t) {
  if(t.size() <= TICKER_KEY_MAX) return true;
  if(key_ticker_quiet.load()) return false;
  static std::mutex m;
  static std::set<std::string> told;
  std::lock_guard<std::mutex> g(m);
  if(told.insert(t).second)
    std::cerr << "osa_ingest: ticker '" << t << "' is over " << TICKER_KEY_MAX << " characters: no by_ticker key\n";
  return false;
}

// The by_source keys a news item makes (its apis without duplicates, else its api): the same for both backends
inline uint64_t source_count(const std::string &payload) {
  try {
    nlohmann::json j = nlohmann::json::parse(payload);
    std::vector<std::string> seen;
    auto ap = j.find("apis");
    if(ap != j.end() && ap->is_array())
      for(auto &a : *ap)
        if(a.is_string() && std::find(seen.begin(), seen.end(), a.get<std::string>()) == seen.end())
          seen.push_back(a.get<std::string>());
    auto one = j.find("api");
    if(seen.empty() && one != j.end() && one->is_string() && !one->get<std::string>().empty()) return 1;
    return seen.size();
  } catch(...) { return 0; }
}

// The by_source keys any record makes: a news item its apis, a trader ledger line two (the account and ev:<event>),
// the others one
inline uint64_t source_keys(int kind, const std::string &payload) {
  return kind == KIND_NEWS_ITEM ? source_count(payload) : kind == KIND_TRADE_EVENT ? 2 : 1;
}

} // namespace osadb

#endif
