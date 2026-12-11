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
// osa_bar_store.h: the OSA market bar store (DataReel 7 OODB).
//
// One store per folder:
//   $OSAvar/osa_market/daily/            every daily bar (all days)
//   $OSAvar/osa_market/minute/<day>/     that day's minute bars
// each with
//   bars.gxd      fixed 88-byte BarRecord objects (gxDatabase)
//   by_key.btx    (ticker, kind, time) -> record address (gxBtree)
//   bars.jnl      the write-ahead journal (gxdJournal, DataReel 7.2+):
//                 a batch is in the files whole or not at all
//   commit.bin    the commit block (a seqlock, like osa_ingest's):
//                 generation odd while a batch is written, even when
//                 the files are consistent; heartbeat; writer pid
//
// One writer (osa_market --follow) upserts: a bar already in the store
// (same ticker, kind, time) is overwritten in place, so the provisional
// bar of the day is updated every minute and a replay of the same feed
// lines changes nothing. Any number of readers (osa_core_eval, the
// Python reader through osa_market --export, the monitor GUIs) read
// without locks and retry when the generation moved under them.
// ----------------------------------------------------------- //
#ifndef OSA_BAR_STORE_H
#define OSA_BAR_STORE_H

#include <atomic>
#include <chrono>
#include <cstdint>
#include <cstring>
#include <filesystem>
#include <iostream>
#include <memory>
#include <string>
#include <vector>

#include "gxbtree.h"
#include "gxcrc32.h"
#include "gxdbase.h"
#include "gxdjrnl.h"
#include "osa_platform.h"
#include "osa_repl_copy.h"        // 11/10/2026: writers refuse a gxrepl copy that is not whole

namespace osamkt {

using namespace datareel;
namespace fs = std::filesystem;

const uint32_t BAR_MAGIC = 0x4241534F;      // 'OSAB'
const uint32_t MCOMMIT_MAGIC = 0x4B4D534F;  // 'OSMK'
const uint16_t BAR_VERSION = 1;

enum BarKind : uint8_t { KIND_DAILY = 1, KIND_MINUTE = 2 };
enum BarFlags : uint8_t { BAR_FINAL = 1 };

inline int64_t now_us() {
  return std::chrono::duration_cast<std::chrono::microseconds>(
    std::chrono::system_clock::now().time_since_epoch()).count();
}

#pragma pack(push, 1)
struct BarRecord {                 // 88 bytes, little endian
  uint32_t magic;                  // BAR_MAGIC
  uint16_t version;
  uint8_t kind;                    // BarKind
  uint8_t flags;                   // BarFlags (FINAL: the session is over, the bar will not change)
  char ticker[16];                 // NUL padded
  int64_t t;                       // daily: YYYYMMDD; minute: bar start, UTC seconds
  double o, h, l, c, v;
  int64_t updated_us;              // when the writer stored this version
  uint32_t crc32;                  // of the bytes before it
  uint32_t pad;
};

struct BarKey {                    // 40 bytes: ticker, kind, time (compared), address (not compared)
  char ticker[16];
  uint8_t kind;
  uint8_t pad[7];
  int64_t t;
  int64_t fau;
};

struct MarketCommit {              // commit.bin (4096 bytes mapped; this struct at its start)
  uint32_t magic;                  // MCOMMIT_MAGIC
  uint32_t version;
  volatile uint64_t generation;    // odd while the writer changes the files, even when consistent
  uint64_t records;                // bar objects in the store
  uint64_t upserts;                // bars written (new or updated) since the store was made
  int64_t heartbeat_us;            // the writer's last commit or idle beat
  int64_t last_bar_us;             // when the last bar was written
  int32_t writer_pid;
  char name[20];                   // 'daily' or the minute day
};
#pragma pack(pop)

static_assert(sizeof(BarRecord) == 88, "BarRecord must be 88 bytes");
static_assert(sizeof(BarKey) == 40, "BarKey must be 40 bytes");

inline uint32_t bar_crc(const BarRecord &r) {
  return (uint32_t)calcCRC32((const char *)&r, (unsigned)offsetof(BarRecord, crc32));
}

inline void put_ticker(char *dst, const std::string &t) {
  memset(dst, 0, 16);
  memcpy(dst, t.data(), std::min<size_t>(t.size(), 15));
}

inline std::string ticker_of(const char *src) { return std::string(src, strnlen(src, 16)); }

class BarKeyB : public DatabaseKeyB {
public:
  BarKeyB() : DatabaseKeyB(&d) { memset(&d, 0, sizeof(d)); }
  explicit BarKeyB(const BarKey &k) : DatabaseKeyB(&d) { d = k; }
  size_t KeySize() override { return sizeof(d); }
  int CompareKey(const DatabaseKeyB &key) const override {
    const BarKey *o = (const BarKey *)key.db_key;
    int c = memcmp(d.ticker, o->ticker, sizeof(d.ticker));
    if(c) return c < 0 ? -1 : 1;
    if(d.kind != o->kind) return d.kind < o->kind ? -1 : 1;
    if(d.t != o->t) return d.t < o->t ? -1 : 1;
    return 0;
  }
  int operator==(const DatabaseKeyB &key) const { return CompareKey(key) == 0; }
  int operator>(const DatabaseKeyB &key) const { return CompareKey(key) > 0; }
  BarKey d;
};

struct Bar {                        // what a reader gets
  int64_t t;
  double o, h, l, c, v;
  bool final;
};

// One store folder
class BarStore {
public:
  std::string dir, name;
  bool writer = false;
  inline static bool durable = true;   // Commit(1): the journal synced before Commit returns

  ~BarStore() { close(); }

  // 11/13/2026 (gxrepl F7): a reader of a gxrepl copy opens the store's files as one set (osaplat::FileIds: their
  // ids noted before, checked after; a swap in between: opened again), and opens again when its odd commit block
  // was replaced by a swap (reopened())
  bool open(const std::string &folder, const std::string &store_name, bool write, std::string &err) {
    if(write) return open_once(folder, store_name, write, err);
    std::vector<std::string> paths{folder + "/commit.bin", folder + "/bars.gxd", folder + "/by_key.btx"};
    for(int t = 0; t < 50; t++) {
      osaplat::FileIds before;
      before.note(paths);
      if(!open_once(folder, store_name, false, err)) return false;
      if(!before.changed()) { ids_ = before; return true; }
      close();
      osaplat::sleep_ms(10);
    }
    err = "the files of " + folder + " kept changing while it opened (gxrepl swaps?)";
    return false;
  }

  unsigned Reopens() const { return reopens_; }

  bool open_once(const std::string &folder, const std::string &store_name, bool write, std::string &err) {
    close();
    dir = folder; name = store_name; writer = write;
    std::error_code ec;
    // 11/10/2026: never open a gxrepl copy that is not whole (before the journal replay changes it): stop
    if(write) osarepl::refuse_torn_copy(dir, "osa_market");
    if(write) fs::create_directories(dir, ec);
    else if(!fs::exists(dir + "/bars.gxd") || !fs::exists(dir + "/commit.bin")) { err = "no store in " + dir; return false; }
    if(write) {
      jrnl_.reset(new gxdJournal);
      if(jrnl_->Open((dir + "/bars.jnl").c_str()) != gxDBASE_NO_ERROR) { err = dir + "/bars.jnl will not open"; jrnl_.reset(); return false; }
    }
    db_.reset(new gxDatabase);
    std::string gxd = dir + "/bars.gxd", btx = dir + "/by_key.btx";
    gxDatabaseError e;
    if(write && !gxDatabase::Exists(gxd.c_str())) e = db_->Create(gxd.c_str());
    else e = db_->Open(gxd.c_str(), write ? gxDBASE_READWRITE : gxDBASE_READONLY);
    if(e != gxDBASE_NO_ERROR) { err = gxd + ": " + gxDatabaseExceptionMessage(e); return false; }
    ix_.reset(new gxBtree(key_type_, 64));
    if(write && !gxDatabase::Exists(btx.c_str())) e = ix_->Create(btx.c_str());
    else e = ix_->Open(btx.c_str(), write ? gxDBASE_READWRITE : gxDBASE_READONLY);
    if(e != gxDBASE_NO_ERROR) { err = btx + ": " + gxDatabaseExceptionMessage(e); return false; }
    if(write) { jrnl_->Attach(db_.get()); jrnl_->Attach(ix_.get()); }
    commit_ = (MarketCommit *)map_.open(dir + "/commit.bin", 4096, write);
    if(!commit_) { err = dir + "/commit.bin will not map"; return false; }
    if(write) {
      if(commit_->magic != MCOMMIT_MAGIC) {
        memset(commit_, 0, sizeof(MarketCommit));
        commit_->magic = MCOMMIT_MAGIC; commit_->version = BAR_VERSION;
        strncpy(commit_->name, name.c_str(), sizeof(commit_->name) - 1);
      }
      // the journal replayed any committed batch at Open: the files are the truth, the count follows them
      gxBtreeHeader hdr;
      ix_->ReadBtreeHeader(hdr);
      if(commit_->generation & 1) commit_->generation++;
      commit_->records = (uint64_t)hdr.n_keys;
      commit_->writer_pid = (int32_t)osaplat::pid();
      commit_->heartbeat_us = now_us();
      osarepl::forget_seal(dir);       // opened whole as its writer: live data now, not a gxrepl copy
    } else if(commit_->magic != MCOMMIT_MAGIC) { err = dir + "/commit.bin is not a bar store's"; return false; }
    return true;
  }

  void close() {
    if(writer && dirty_) publish();
    if(jrnl_) { jrnl_->Close(); jrnl_.reset(); }
    if(ix_) { ix_->Close(); ix_.reset(); }
    if(db_) { db_->Close(); db_.reset(); }
    map_.close();
    commit_ = nullptr;
  }

  const MarketCommit *commit() const { return commit_; }

  // Writes one bar (new, or over the stored version of the same ticker / kind / time). Not visible until publish().
  bool upsert(const std::string &ticker, uint8_t kind, int64_t t, double o, double h, double l, double c, double v,
              bool final) {
    if(!dirty_) {
      commit_->generation++;            // odd: busy
      std::atomic_thread_fence(std::memory_order_seq_cst);
      dirty_ = true;
      jrnl_->Begin();
    }
    BarRecord r;
    memset(&r, 0, sizeof(r));
    r.magic = BAR_MAGIC; r.version = BAR_VERSION; r.kind = kind; r.flags = final ? BAR_FINAL : 0;
    put_ticker(r.ticker, ticker);
    r.t = t; r.o = o; r.h = h; r.l = l; r.c = c; r.v = v; r.updated_us = now_us();
    r.crc32 = bar_crc(r);
    BarKey k;
    memset(&k, 0, sizeof(k));
    put_ticker(k.ticker, ticker); k.kind = kind; k.t = t;
    BarKeyB key(k), cmp;
    if(ix_->Find(key, cmp)) {           // there: overwrite in place (fixed size)
      BarRecord old;
      memset(&old, 0, sizeof(old));
      if(db_->Read(&old, sizeof(old), (FAU_t)key.d.fau) == gxDBASE_NO_ERROR && old.magic == BAR_MAGIC &&
         (old.flags & BAR_FINAL) && !final)
        return true;                    // a provisional bar never replaces a final one
      if(old.magic == BAR_MAGIC && old.flags == r.flags && old.o == o && old.h == h && old.l == l && old.c == c &&
         old.v == v)
        return true;                    // unchanged: nothing to write
      if(db_->Write(&r, sizeof(r), (FAU_t)key.d.fau) != gxDBASE_NO_ERROR) return false;
    } else {
      FAU_t addr = db_->Alloc((__ULWORD__)sizeof(r));
      if(!addr || db_->Write(&r, sizeof(r), addr) != gxDBASE_NO_ERROR) return false;
      k.fau = (int64_t)addr;
      BarKeyB ins(k), c2;
      if(!ix_->Insert(ins, c2)) return false;
      records_added_++;
    }
    upserts_++;
    return true;
  }

  // Commits the batch: one journal transaction, then the seqlock moves on
  void publish() {
    if(!dirty_) return;
    db_->Flush();
    ix_->Flush();
    jrnl_->Commit(durable ? 1 : 0);
    if(!(commit_->generation & 1)) commit_->generation++;
    std::atomic_thread_fence(std::memory_order_seq_cst);
    commit_->records += records_added_;
    commit_->upserts += upserts_;
    commit_->last_bar_us = now_us();
    commit_->heartbeat_us = commit_->last_bar_us;
    commit_->writer_pid = (int32_t)osaplat::pid();
    std::atomic_thread_fence(std::memory_order_seq_cst);
    commit_->generation++;
    map_.flush(4096, false);
    records_added_ = upserts_ = 0;
    dirty_ = false;
  }

  void rollback() {
    if(!dirty_) return;
    jrnl_->Rollback();
    commit_->generation++;
    records_added_ = upserts_ = 0;
    dirty_ = false;
  }

  void beat() { if(commit_ && writer) { commit_->heartbeat_us = now_us(); map_.flush(4096, false); } }

  // One ticker's bars of a kind, oldest first, from `since` (0 = all). 0 done, 1 busy (the writer committed while it
  // read: ask again), 2 error.
  int read(const std::string &ticker, uint8_t kind, int64_t since, std::vector<Bar> &out) {
    out.clear();
    if(!commit_ && !again()) return 2;        // a reopen after a swap that could not open (11/13/2026)
    uint64_t gen = commit_->generation;
    if((gen & 1) && reopened()) gen = commit_->generation;   // a gxrepl swap replaced the files (11/13/2026)
    if(gen & 1) return 1;
    std::atomic_thread_fence(std::memory_order_seq_cst);
    if(!writer) { ix_->ReadBtreeHeader(); db_->TestFileHeader(); }
    BarKey k;
    memset(&k, 0, sizeof(k));
    put_ticker(k.ticker, ticker); k.kind = kind; k.t = since;
    BarKeyB key(k), cmp;
    int found = ix_->PartialFind(key, cmp);
    while(found) {
      if(memcmp(key.d.ticker, k.ticker, 16) != 0 || key.d.kind != kind) break;
      BarRecord r;
      if(db_->Read(&r, sizeof(r), (FAU_t)key.d.fau) != gxDBASE_NO_ERROR || r.magic != BAR_MAGIC || bar_crc(r) != r.crc32)
        break;                          // mid-write: the generation check below sends the caller round again
      if(r.t >= since) out.push_back({r.t, r.o, r.h, r.l, r.c, r.v, (r.flags & BAR_FINAL) != 0});
      found = ix_->FindNext(key, cmp);
    }
    std::atomic_thread_fence(std::memory_order_seq_cst);
    if(commit_->generation != gen) { out.clear(); return 1; }
    return 0;
  }

  // Every ticker in the store that has bars of a kind
  int tickers(uint8_t kind, std::vector<std::string> &out) {
    out.clear();
    if(!commit_ && !again()) return 2;        // a reopen after a swap that could not open (11/13/2026)
    uint64_t gen = commit_->generation;
    if((gen & 1) && reopened()) gen = commit_->generation;   // a gxrepl swap replaced the files (11/13/2026)
    if(gen & 1) return 1;
    if(!writer) { ix_->ReadBtreeHeader(); db_->TestFileHeader(); }
    BarKeyB key, cmp;
    int found = ix_->FindFirst(key);
    std::string last;
    while(found) {
      if(key.d.kind == kind) {
        std::string t = ticker_of(key.d.ticker);
        if(t != last) { out.push_back(t); last = t; }
      }
      found = ix_->FindNext(key, cmp);
    }
    if(commit_->generation != gen) { out.clear(); return 1; }
    return 0;
  }

  uint64_t key_count() {
    gxBtreeHeader hdr;
    if(ix_->ReadBtreeHeader(hdr) != gxDBASE_NO_ERROR) return 0;
    return (uint64_t)hdr.n_keys;
  }

private:
  bool again() {
    if(writer || dir.empty()) return false;
    std::string d = dir, n = name, err;
    return open(d, n, false, err);
  }

  bool reopened() {
    if(writer || ids_.empty() || !ids_.changed()) return false;
    std::string d = dir, n = name, err;
    close();
    if(!open(d, n, false, err)) return false;
    reopens_++;
    return commit_ != nullptr;
  }

  osaplat::FileIds ids_;
  unsigned reopens_ = 0;
  std::unique_ptr<gxDatabase> db_;
  std::unique_ptr<gxBtree> ix_;
  std::unique_ptr<gxdJournal> jrnl_;
  BarKeyB key_type_;
  osaplat::MappedFile map_;
  MarketCommit *commit_ = nullptr;
  bool dirty_ = false;
  uint64_t records_added_ = 0, upserts_ = 0;
};

// Reads with retries while the writer commits (a batch takes milliseconds)
inline int read_retry(BarStore &s, const std::string &ticker, uint8_t kind, int64_t since, std::vector<Bar> &out) {
  for(int i = 0; i < 2000; i++) {
    int r = s.read(ticker, kind, since, out);
    if(r != 1) return r;
    osaplat::sleep_ms(1);
  }
  return 1;
}

inline int64_t ymd_int(const std::string &d) {     // 'YYYY-MM-DD' -> YYYYMMDD
  if(d.size() < 10) return 0;
  return std::stoll(d.substr(0, 4)) * 10000 + std::stoll(d.substr(5, 2)) * 100 + std::stoll(d.substr(8, 2));
}

inline std::string ymd_str(int64_t v) {
  char b[16];
  snprintf(b, sizeof(b), "%04d-%02d-%02d", (int)(v / 10000), (int)(v / 100 % 100), (int)(v % 100));
  return b;
}

} // namespace osamkt

#endif
