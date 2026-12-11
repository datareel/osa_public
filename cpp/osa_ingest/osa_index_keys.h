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
// osa_index_keys.h: the five index keys of a realtime day (events.gxd -> by_time, by_ticker, by_rating,
// by_source, by_id .btx), made from a stored record. One place for them: osa_ingest's append() and
// --rebuild-index. (11/21/2026: gxrepl's per-object extractor "osa_realtime", osa_realtime_extractor.cpp, and its
// check tool osa_realtime_check are retired with gxrepl; osa_prod's stores use osa_std_key.h.)
//
// 11/14/2026: moved here from osa_ingest.cpp unchanged (osa-realtime-extractor), plus index_keys().
// ----------------------------------------------------------- //
#ifndef OSA_INDEX_KEYS_H
#define OSA_INDEX_KEYS_H

#include <algorithm>
#include <cstring>
#include <filesystem>
#include <memory>
#include <set>
#include <string>
#include <vector>

#include "gxbtree.h"
#include "nlohmann/json.hpp"
#include "osa_record.h"
#include "osa_db_store.h"
#include "osa_ingest_std_key.h"   // 11/20/2026: the standard index key

namespace osaidx {

// 11/14/2026 (review 1): the version of the key rules below. Raise it with ANY change to what a record's keys are
// (record_keys, index_keys, put_prefix, ledger_account, key_ticker). --rebuild-index writes it into derived.stamp
// ("keys_version N" after "keys K"); gxrepl keeps those trailing fields when it applies object by object; the
// extractor refuses a folder whose stamp says another version (the folder is rebuilt), and a take over's open
// rebuilds one too. So a copy never keeps indexes made by other key rules than the ones it would make.
// 11/20/2026: 2 = the standard index key (osa_std_key.h: bytes compared as bytes, the address the value); 1 = the old
// osadb::KeyData compare. The day's commit block carries it too (REALTIME_DAY_VERSION): a day of another version is
// rebuilt (--rebuild-index DIR from its events.gxd, else --rebuild DAY from the JSONL), never read with this key.
inline const unsigned OSA_INDEX_KEYS_VERSION = 2;
// The realtime day's commit block version (CommitBlock.version): its index layout. Days written before 11/20/2026 say
// 1 (osa_record.h SCHEMA_VERSION was written there): the old KeyData layout.
inline const uint32_t REALTIME_DAY_VERSION = OSA_INDEX_KEYS_VERSION;

// "keys_version N" of a derived.stamp's text. A stamp from before the field reads as version 1 (review B1): version 1
// is the key rules as they were before they were versioned, moved here unchanged, so those indexes are version 1
// (a take over never rebuilds every quiet sealed day for a field it lacks).
inline unsigned stamp_keys_version(const std::string &text) {
  size_t at = text.find(" keys_version ");
  return at == std::string::npos ? 1u : (unsigned)strtoul(text.c_str() + at + 14, 0, 10);
}

using namespace datareel;
using json = nlohmann::json;
namespace fs = std::filesystem;
using namespace osadb;      // osa_record.h, osa_db_store.h

inline std::string jstr(const json &j, const char *k) {
  auto it = j.find(k);
  return (it != j.end() && it->is_string()) ? it->get<std::string>() : std::string();
}

// ----------------------------------------------------------- //
// The index key: one layout for the five indexes (osa_record.h)
// ----------------------------------------------------------- //
// 11/20/2026 (the OCA change): the standard 40-byte key + the 8-byte address (osa_ingest_std_key.h, osa_std_key.h);
// the code fills and reads KeyData as before (stdix::IxKey(k), key.kd())
using IxKey = osadb::stdix::IxKey;

inline const BtreeNodeOrder_t ORDER = 64;
inline const char *INDEX_NAMES[] = {"by_time", "by_ticker", "by_rating", "by_source", "by_id"};
enum { IX_TIME, IX_TICKER, IX_RATING, IX_SOURCE, IX_ID, IX_N };

inline void put_prefix(KeyData &k, const std::string &s, size_t n = 16) {
  memset(k.prefix, 0, sizeof(k.prefix));
  memcpy(k.prefix, s.data(), std::min(s.size(), n));
}

// 11/10/2026: One record's index keys, in one place: append() and --rebuild-index both use it, so a rebuilt index
// is key for key the one the writer made
inline void index_keys(int which, const RecordHeader &h, int64_t addr, const Tickers &tickers, const Sources &sources,
                       std::vector<KeyData> &out);

// 11/14/2026: made from index_keys(), the keys the extractor uses too
inline bool insert_keys(std::unique_ptr<gxBtree> *ix, const RecordHeader &h, FAU_t addr, const Tickers &tickers,
                        const Sources &sources) {
  bool ok = true;
  std::vector<KeyData> keys;
  for(int i = 0; i < IX_N; i++) {
    index_keys(i, h, (int64_t)addr, tickers, sources, keys);
    for(auto &k : keys) { IxKey key(k), cmp; if(!ix[i]->Insert(key, cmp)) ok = false; }
  }
  return ok;
}

// A trader ledger file's account, from its path (trading/<api>/<mode>/<day>.jsonl, .../night/, cores/<name>/...)
inline std::string ledger_account(const std::string &path) {

  fs::path p(path);
  std::string mode = p.parent_path().filename().string();
  bool night = mode == "night";
  if(night) mode = p.parent_path().parent_path().filename().string() + "-night";
  fs::path api_dir = night ? p.parent_path().parent_path().parent_path() : p.parent_path().parent_path();
  std::string api = api_dir.filename().string();
  fs::path trading = api_dir.parent_path();
  std::string out = api == "webull" ? mode : api + ":" + mode;
  if(trading.parent_path().parent_path().filename() == "cores")
    out = "core:" + trading.parent_path().filename().string() + (mode == "virtual" ? "" : ":" + mode);
  return out.substr(0, 16);
}

// 11/10/2026: A stored record's index keys, made again from the record (its header, its payload and the path of the
// file it came from, sources.json): the same as each ingest path makes them. false: a kind it cannot remake.
inline bool record_keys(const RecordHeader &h, const std::string &payload, const std::string &path, Tickers &tickers,
                        Sources &sources) {
  tickers.clear(); sources.clear();
  switch(h.kind) {
  case KIND_HOT_STATE: sources.push_back("snapshot:hot_list"); return true;
  case KIND_HOT_DELTA: sources.push_back("snapshot:hot_delta"); return true;
  case KIND_NEWS_STATUS: sources.push_back("snapshot:news_status"); return true;
  case KIND_RUNNERS: sources.push_back("snapshot:runners"); return true;
  case KIND_PICK_REPLAY: sources.push_back("snapshot:replay"); return true;
  // 11/20/2026: days before the ingest-review install hold kind 11 records that are pick replays (osa_record.h: "read
  // them as 15"); the writer keyed them as snapshot:replay, so a rebuild makes the same key (11/02's 4 records)
  case KIND_TRADER_MANAGER: sources.push_back("snapshot:replay"); return true;
  case KIND_SCAN_GAINERS: sources.push_back("snapshot:gainers"); return true;
  case KIND_SCAN_LOSERS: {                                 // alpaca_losers_<session>.json -> losers:<session>
    std::string b = fs::path(path).stem().string();
    if(b.rfind("alpaca_losers_", 0) != 0) return false;
    sources.push_back("losers:" + b.substr(14));
    return true;
  }
  default: break;
  }
  json j;
  try { j = json::parse(payload); } catch(...) { return false; }
  if(h.kind == KIND_NEWS_ITEM) {
    std::set<std::string> subjects;
    auto sj = j.find("subjects");
    if(sj != j.end() && sj->is_array()) for(auto &s : *sj) if(s.is_string()) subjects.insert(s.get<std::string>());
    auto sy = j.find("symbols");
    if(sy != j.end() && sy->is_array()) {
      std::set<std::string> seen;
      for(auto &s : *sy)
        if(s.is_string() && tickers.size() < 255 && key_ticker(s.get<std::string>()) &&
           seen.insert(s.get<std::string>()).second)
          tickers.push_back({s.get<std::string>(), subjects.count(s.get<std::string>()) ? 1 : 0});
    }
    auto ap = j.find("apis");
    if(ap != j.end() && ap->is_array())
      for(auto &a : *ap)
        if(a.is_string() && std::find(sources.begin(), sources.end(), a.get<std::string>()) == sources.end())
          sources.push_back(a.get<std::string>());
    if(sources.empty() && !jstr(j, "api").empty()) sources.push_back(jstr(j, "api"));
    return true;
  }
  if(h.kind == KIND_HOT_ENTRY || h.kind == KIND_HOT_EVENT) {
    std::string sym = jstr(j, "symbol"), ev = jstr(j, "event");
    if(!sym.empty() && key_ticker(sym)) tickers.push_back({sym, 1});
    sources.push_back("hot:" + (ev.empty() ? std::string("event") : ev));
    return true;
  }
  if(h.kind == KIND_TRADE_EVENT) {
    std::set<std::string> seen;
    auto add = [&](const std::string &t) {
      if(!t.empty() && tickers.size() < 255 && key_ticker(t) && seen.insert(t).second) tickers.push_back({t, 1});
    };
    add(jstr(j, "ticker"));
    auto in = j.find("intent");
    if(in != j.end() && in->is_object()) add(jstr(*in, "ticker"));
    auto sold = j.find("sold");
    if(sold != j.end() && sold->is_array())
      for(auto &x : *sold) if(x.is_string()) add(x.get<std::string>().substr(0, x.get<std::string>().find(' ')));
    sources.push_back(ledger_account(path));
    sources.push_back(("ev:" + jstr(j, "event")).substr(0, 16));
    return true;
  }
  if(h.kind == KIND_LOSS_REVIEW) {
    std::string tk = jstr(j, "ticker");
    if(!tk.empty() && key_ticker(tk)) tickers.push_back({tk, 1});
    sources.push_back(("loss:" + jstr(j, "account")).substr(0, 16));
    return true;
  }
  return false;
}


// 11/14/2026: the keys one record gives one index (IX_TIME ... IX_ID), in the order insert_keys() inserts them
inline void index_keys(int which, const RecordHeader &h, int64_t addr, const Tickers &tickers, const Sources &sources,
                       std::vector<KeyData> &out) {
  out.clear();
  KeyData k;
  memset(&k, 0, sizeof(k));
  k.event_us = h.event_us; k.seq = h.seq; k.fau = addr;
  switch(which) {
  case IX_TIME: out.push_back(k); break;
  case IX_TICKER:
    for(auto &t : tickers) { put_prefix(k, t.first, 12); k.subject = (uint8_t)t.second; out.push_back(k); }
    break;
  case IX_RATING:
    if(h.rating) { k.prefix[0] = (uint8_t)(h.rating + 128); out.push_back(k); }
    break;
  case IX_SOURCE:
    for(auto &s : sources) { put_prefix(k, s); out.push_back(k); }
    break;
  case IX_ID:
    for(int b = 0; b < 8; b++) k.prefix[b] = (uint8_t)(h.id64 >> (56 - 8 * b));
    k.event_us = 0;
    out.push_back(k);
    break;
  default: break;
  }
}

} // namespace osaidx

#endif
