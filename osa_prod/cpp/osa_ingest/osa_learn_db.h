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
// osa_learn_db.h: the OSA learning database's shared parts - its
// record kinds, version, index keys and a read-only reader - used by
// the writer (osa_learn_ingest.cpp) and the readers (osa_learn_ingest
// --query, the osa_learn window). Header only (link DataReel).
//
//   osadb::learn::Reader r;
//   osadb::learn::Query q; q.from = "2026-10-01"; q.to = "2026-10-30";
//   std::vector<std::string> lines; std::string why;
//   int rc = r.Run(var + "/osa_learn", q, lines, &why);   // 0 ok, 1 no database, 2 busy, 3 another version
//
// Read only and safe while the writer runs: the commit block's seqlock (generation odd = a batch is being
// written; a generation that changed during the read = read again) and records past the committed sequence
// are never returned; each record's payload is checked against its CRC.
//
// Where (install 2026-11-02n): osa_learn_ingest builds in $OSAvar/osa_learn and publishes the finished copy to
// $OSA_DATA/db/news_learn (osa_db_paths.h PublishDir: one folder swap). Readers open
// osadb::Pick(<db>/news_learn, <var>/osa_learn) (LearnReadDir below) and Run checks the folder's id
// before and after its read, so a publish during a read makes it read again, never mix two copies.
// ----------------------------------------------------------- //
#ifndef OSA_LEARN_DB_H
#define OSA_LEARN_DB_H

#include <atomic>
#include <cstring>
#include <filesystem>
#include <memory>
#include <string>
#include <vector>

#include "gxbtree.h"
#include "gxcrc32.h"
#include "gxdbase.h"
#include "nlohmann/json.hpp"
#include "osa_db_paths.h"
#include "osa_platform.h"
#include "osa_record.h"
#include "osa_ingest_std_key.h"   // 11/20/2026: the standard index key

namespace osadb {
namespace learn {

enum LearnKind : uint16_t {
  KIND_RUNNER = 10, KIND_SIGNAL = 11, KIND_MISS = 12, KIND_FALSE_ALARM = 13, KIND_PHRASE_HIT = 14,
  KIND_PHRASE_STAT = 15, KIND_ACTION = 16
};

// The learning database's own version (its commit block): 2 = a record's id is its day and key (1: the key alone,
// which kept only the first day of keys like "runner:SYM:session"); 3 (11/20/2026, the OCA change) = the same records
// with the standard index key (osa_std_key.h: 40 bytes compared as bytes + the address as the 8-byte value, the
// layout DataReel 7.5's Python datareel.BTree(path, 40) reads). Another version is rebuilt from the JSONL (the
// writer), and the readers refuse it (Run: 3), so an index of the old layout is never read with the new key.
const uint16_t LEARN_DB_VERSION = 3;

static const datareel::BtreeNodeOrder_t ORDER = 64;
static const char *const IX_NAMES[] = {"by_day", "by_ticker", "by_tag", "by_session", "by_id"};
enum { IX_DAY, IX_TICKER, IX_TAG, IX_SESSION, IX_ID, IX_N };

inline uint64_t fnv64(const std::string &s) {
  uint64_t h = 1469598103934665603ULL;
  for(unsigned char c : s) { h ^= (uint64_t)tolower(c); h *= 1099511628211ULL; }
  return h;
}

inline std::string jstr(const nlohmann::json &j, const char *k) {
  auto it = j.find(k);
  return it != j.end() && it->is_string() ? it->get<std::string>() : std::string();
}

// 11/20/2026: the standard key (osa_ingest_std_key.h); the code fills and reads KeyData as before
using IxKey = osadb::stdix::IxKey;

inline void text_prefix(KeyData &k, const std::string &s) {
  memset(k.prefix, 0, sizeof(k.prefix));
  memcpy(k.prefix, s.data(), std::min(s.size(), sizeof(k.prefix)));
}

inline void hash_prefix(KeyData &k, char letter, const std::string &text) {
  memset(k.prefix, 0, sizeof(k.prefix));
  k.prefix[0] = (uint8_t)letter;
  uint64_t h = fnv64(text);
  for(int b = 0; b < 8; b++) k.prefix[1 + b] = (uint8_t)(h >> (56 - 8 * b));
}

inline void id_prefix(KeyData &k, uint64_t id) {
  memset(k.prefix, 0, sizeof(k.prefix));
  for(int b = 0; b < 8; b++) k.prefix[b] = (uint8_t)(id >> (56 - 8 * b));
}

// A query: one index picked by the most selective filter (phrase, catalyst, reason, ticker, session, type, else
// the day range on by_day), the others checked on the record
struct Query {
  std::string ticker, type, session, catalyst, reason, phrase, from, to;
  long limit = 0;
};

inline bool keep(const nlohmann::json &j, const Query &q) {
  std::string day = jstr(j, "day");
  if(!q.from.empty() && day < q.from) return false;
  if(!q.to.empty() && day > q.to) return false;
  if(!q.type.empty() && jstr(j, "type") != q.type) return false;
  if(!q.session.empty() && jstr(j, "session") != q.session) return false;
  if(!q.ticker.empty() && jstr(j, "symbol") != q.ticker) return false;
  return true;
}

// The folder readers open: the published copy (db/news_learn_ingest), else the working one (var/osa_learn).
// 11/20/2026: its own folder: publishing it as db/news_learn swapped out osa_news_learn_db's oodb/ and export/ there
// (04:36-05:33 each day). A db/news_learn holding the old learn.gxd is read until the first new publish
inline std::string LearnReadDir(const std::string &db_root, const std::string &var) {
  std::string own = db_root + "/news_learn_ingest";
  if(osadb::Exists(own + "/learn.gxd")) return own;
  if(osadb::Exists(db_root + "/news_learn/learn.gxd")) return db_root + "/news_learn";
  return var + "/osa_learn";
}

// The database read only: learn.gxd, the .btx indexes and the commit block
class Reader {
public:
  ~Reader() { Close(); }

  // 0 open, 1 no database, 3 another version (the readers use the JSONL until the writer rebuilds it)
  int Open(const std::string &dir, std::string *why = nullptr) {
    Close();
    std::error_code ec;
    if(!std::filesystem::exists(dir + "/learn.gxd", ec) || !std::filesystem::exists(dir + "/commit.bin", ec)) {
      if(why) *why = "no learning database in " + dir;
      return 1;
    }
    commit_ = (const CommitBlock *)commit_map_.open(dir + "/commit.bin", 4096, false);
    if(!commit_ || commit_->magic != COMMIT_MAGIC) { Close(); if(why) *why = "no commit block in " + dir; return 1; }
    if(commit_->version != LEARN_DB_VERSION) {
      if(why) *why = "the database in " + dir + " is version " + std::to_string(commit_->version) + ", not " +
                     std::to_string(LEARN_DB_VERSION) + " (run osa_learn_ingest --once to rebuild it)";
      Close();
      return 3;
    }
    db_.reset(new datareel::gxDatabase);
    if(db_->Open((dir + "/learn.gxd").c_str(), datareel::gxDBASE_READONLY) != datareel::gxDBASE_NO_ERROR) {
      Close(); if(why) *why = "learn.gxd will not open"; return 1;
    }
    for(int i = 0; i < IX_N; i++) {
      ix_[i].reset(new datareel::gxBtree(key_type_, ORDER));
      if(ix_[i]->Open((dir + "/" + IX_NAMES[i] + ".btx").c_str(), datareel::gxDBASE_READONLY) != datareel::gxDBASE_NO_ERROR) {
        Close(); if(why) *why = std::string(IX_NAMES[i]) + ".btx will not open"; return 1;
      }
    }
    return 0;
  }

  void Close() {
    for(auto &t : ix_) { if(t) { t->Close(); t.reset(); } }
    if(db_) { db_->Close(); db_.reset(); }
    commit_map_.close();
    commit_ = nullptr;
  }

  const CommitBlock *Commit() const { return commit_; }
  datareel::gxBtree *Index(int i) { return ix_[i].get(); }

  bool Read(datareel::FAU_t addr, std::string &payload) {
    RecordHeader h;
    if(db_->Read(&h, sizeof(h), addr) != datareel::gxDBASE_NO_ERROR || h.magic != RECORD_MAGIC) return false;
    payload.resize(h.payload_len);
    if(h.payload_len && db_->Read(&payload[0], h.payload_len, addr + (datareel::FAU_t)sizeof(h)) != datareel::gxDBASE_NO_ERROR)
      return false;
    return (uint32_t)datareel::calcCRC32(payload.data(), (unsigned)payload.size()) == h.crc32;
  }

  // The committed records that match, in the index's order (raw JSON lines). 0 ok, 1 no database, 2 the writer
  // kept it busy (500 tries), 3 another version.
  int Run(const std::string &dir, const Query &q, std::vector<std::string> &out, std::string *why = nullptr) {
    for(int attempt = 0; attempt < 500; attempt++) {
      uint64_t dir_id = osadb::DirId(dir);    // a publish (db/news_learn) swaps the folder: same id after = one copy
      int rc = Open(dir, why);
      if(rc && osadb::DirId(dir) != dir_id) { osaplat::sleep_ms(2); continue; }   // swapped while opening
      if(rc) return rc;
      uint64_t gen = commit_->generation;
      if(gen & 1) { Close(); osaplat::sleep_ms(2); continue; }
      std::atomic_thread_fence(std::memory_order_seq_cst);
      uint64_t last = commit_->last_seq;
      KeyData start;
      memset(&start, 0, sizeof(start));
      int which = IX_DAY;
      bool exact = true;                        // the prefix must match (else a day range on by_day)
      if(!q.phrase.empty()) { which = IX_TAG; hash_prefix(start, 'p', q.phrase); }
      else if(!q.catalyst.empty()) { which = IX_TAG; hash_prefix(start, 'c', q.catalyst); }
      else if(!q.reason.empty()) { which = IX_TAG; hash_prefix(start, 'r', q.reason); }
      else if(!q.ticker.empty()) { which = IX_TICKER; text_prefix(start, q.ticker); }
      else if(!q.session.empty()) { which = IX_SESSION; text_prefix(start, q.session); }
      else if(!q.type.empty()) { which = IX_TAG; hash_prefix(start, 't', q.type); }
      else { exact = false; text_prefix(start, q.from); }
      std::string want((char *)start.prefix, 16);
      std::vector<std::string> got;
      IxKey key(start), cmp;
      datareel::gxBtree *t = ix_[which].get();
      int found = t->PartialFind(key, cmp);
      std::string payload;
      while(found) {
        const KeyData k = key.kd();
        if(exact && memcmp(k.prefix, want.data(), 16) != 0) break;
        if(!exact && !q.to.empty() && std::string((char *)k.prefix, 10) > q.to) break;
        if(k.seq <= last && Read((datareel::FAU_t)k.fau, payload)) {
          nlohmann::json j = nlohmann::json::parse(payload, nullptr, false);
          if(j.is_object() && keep(j, q)) {
            got.push_back(payload);
            if(q.limit && (long)got.size() >= q.limit) break;
          }
        }
        found = t->FindNext(key, cmp);
      }
      std::atomic_thread_fence(std::memory_order_seq_cst);
      if(commit_->generation != gen) { Close(); continue; }     // the writer committed meanwhile: read again
      if(osadb::DirId(dir) != dir_id) { Close(); continue; }    // a publish swapped the folder meanwhile
      out.swap(got);
      Close();
      return 0;
    }
    if(why) *why = "the writer kept the database busy";
    return 2;
  }

private:
  osaplat::MappedFile commit_map_;
  const CommitBlock *commit_ = nullptr;
  std::unique_ptr<datareel::gxDatabase> db_;
  IxKey key_type_;
  std::unique_ptr<datareel::gxBtree> ix_[IX_N];
};

} // namespace learn
} // namespace osadb

#endif
