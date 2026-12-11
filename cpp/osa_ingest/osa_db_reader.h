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
// osa_db_reader.h: reads a day of the OSA realtime object database
// (osa_ingest, osa_record.h) for the monitor GUIs: every committed
// record in the order it was written, then the new ones as the
// writer commits them. Read only; header only (link DataReel).
//
//   osadb::DayReader r;
//   if(r.Open(var + "/osa_monitor/realtime", "2026-10-31"))
//     r.Poll([](const osadb::RecordHeader &h, const std::string &line) { ... });
//
// Poll() returns the records committed since the last call (none
// while the writer is inside a batch: the commit block's generation
// is odd), so it is cheap enough to call every 250 ms.
// 11/13/2026: a gxrepl copy (F7 staged fill) swaps a new commit in as
// new files: the old commit.bin it leaves is odd for good. A reader
// whose commit block stays odd checks commit.bin's inode and opens the
// day again when it changed, reading on after the last record it had.
// ----------------------------------------------------------- //
#ifndef OSA_DB_READER_H
#define OSA_DB_READER_H

#include <atomic>
#include <filesystem>
#include <functional>
#include <memory>
#include <string>
#include <unordered_set>

#include "gxcrc32.h"
#include "gxdbase.h"
#include "osa_db_paths.h"
#include "osa_db_sqlite.h"
#include "osa_platform.h"
#include "osa_record.h"

namespace osadb {

class DayReader {
public:
  ~DayReader() { Close(); }

  // root: <var>/osa_monitor/realtime. A closed day is read from its published copy <data>/db/realtime/<day>
  // (db_realtime; '' = osadb::RealtimeDbDir(root)), else from <var>/osa_monitor/archive/YYYY/MM/DD (before the
  // install 2026-11-02n migration copied it): osa_db_paths.h RealtimeDayDir.
  bool Open(const std::string &root, const std::string &day, const std::string &db_realtime = "") {
    root_ = root; day_ = day; db_realtime_ = db_realtime;
    last_seq_ = 0;
    seen_.clear();
    resync_ = false;
    return open_checked();
  }

  void Close() {
    if(sql_) { sql_->close(); sql_.reset(); }
    if(db_) { db_->Close(); db_.reset(); }
    commit_map_.close();
    commit_ = nullptr;
  }

  // How many times the day was opened again after its files were replaced (a gxrepl swap)
  unsigned Reopens() const { return reopens_; }

private:
  // 11/13/2026 (gxrepl F7): the day's files opened as one set (osaplat::FileIds: their ids noted before, checked
  // after; a swap in between: opened again), reading on after last_seq_
  bool open_checked() {
    std::string dir = RealtimeDayDir(root_, day_, db_realtime_);
    if(dir.empty()) dir = root_ + "/" + day_;
    for(int t = 0; t < 50; t++) {
      osaplat::FileIds before;
      before.note({dir + "/commit.bin", dir + "/events.gxd"});
      if(!open_dir(true)) return false;
      if(sql_ || !before.changed()) { ids_ = before; return true; }
      Close();
      osaplat::sleep_ms(10);
    }
    return false;
  }

  // keep: open again where the last Poll left off (same last_seq_)
  bool open_dir(bool keep) {
    Close();
    std::string dir = RealtimeDayDir(root_, day_, db_realtime_);
    std::string root = root_, day = day_;
    if(dir.empty()) dir = root + "/" + day;
    std::error_code ec;
    if(std::filesystem::exists(dir + "/events.sqlite", ec)) {     // the SQLite backend (osa_db_sqlite.h)
      size_t cut = dir.find_last_of('/');
      sql_.reset(new SqliteDay);
      if(!sql_->open(dir.substr(0, cut), dir.substr(cut + 1), false)) { Close(); return false; }
      if(!keep) last_seq_ = 0;
      return true;
    }
    dir_ = dir;
    commit_ = (const CommitBlock *)commit_map_.open(dir + "/commit.bin", 4096, false);
    if(!commit_) { Close(); return false; }
    if(commit_->magic != COMMIT_MAGIC) { Close(); return false; }
    db_.reset(new datareel::gxDatabase);
    if(db_->Open((dir + "/events.gxd").c_str(), datareel::gxDBASE_READONLY) != datareel::gxDBASE_NO_ERROR) {
      Close();
      return false;
    }
    last_addr_ = 0;
    if(!keep) last_seq_ = 0;
    return true;
  }

  // An odd commit block that is not this day's commit.bin any more (replaced): open the day again. True when it
  // was (and the new one opened).
  bool replaced() {
    if(sql_ || ids_.empty() || !ids_.changed()) return false;
    if(!open_checked()) return false;
    reopens_++;
    resync_ = true;                             // read on by record identity, not by sequence (11/13/2026)
    return true;
  }

public:

  bool IsOpen() const { return sql_ != nullptr || (commit_ != nullptr && db_ != nullptr); }

  const char *Backend() const { return sql_ ? "sqlite" : "datareel"; }

  // The writer's last commit or beat, microseconds since the epoch (0 when closed)
  int64_t Heartbeat() const {
    if(sql_) return sql_->commit() ? sql_->commit()->heartbeat_us : 0;
    return commit_ ? commit_->heartbeat_us : 0;
  }

  // Waits (up to ms) while the writer is inside a batch, so a first read is never empty only because it came
  // mid-batch; false when it was still busy
  bool WaitIdle(int ms = 2000) {
    if(!IsOpen() || sql_) return IsOpen();
    for(int waited = 0; commit_->generation & 1; waited += 2) {
      if(waited % 100 == 0) {                  // a gxrepl swap replaced the files (11/13/2026)
        bool again = replaced();
        if(!IsOpen()) return false;
        if(again) continue;
      }
      if(waited >= ms) return false;
      osaplat::sleep_ms(2);
    }
    return true;
  }

  // Calls fn for each record committed since the last Poll; returns how many
  size_t Poll(const std::function<void(const RecordHeader &, const std::string &)> &fn) {
    if(!IsOpen() && (root_.empty() || !open_checked())) return 0;   // a reopen after a swap that could not open
    if(sql_) {                                  // WAL: every read sees whole transactions
      size_t n = 0;
      last_seq_ = sql_->poll(last_seq_, [&](const RecordHeader &h, const std::string &p) { fn(h, p); n++; });
      return n;
    }
    uint64_t gen = commit_->generation;
    if(gen & 1) {                               // a gxrepl swap replaced the day's files (11/13/2026)
      bool again = replaced();
      if(!IsOpen()) return 0;
      if(again) gen = commit_->generation;
    }
    if(gen & 1) return 0;                       // the writer is inside a batch: next time
    std::atomic_thread_fence(std::memory_order_seq_cst);
    uint64_t upto = commit_->last_seq;
    int64_t eof = commit_->gxd_eof;
    if(!resync_ && upto <= last_seq_) return 0;
    db_->TestFileHeader();                      // the file grew since it was opened
    size_t n = 0;
    datareel::FAU_t a = last_addr_ ? db_->FindNextObject(last_addr_) : db_->FindFirstObject();
    std::string payload;
    for(; a && (int64_t)a < eof; a = db_->FindNextObject(a)) {
      RecordHeader h;
      if(db_->Read(&h, sizeof(h), a) != datareel::gxDBASE_NO_ERROR || h.magic != RECORD_MAGIC) break;
      if(h.seq > upto) break;                   // past the committed point
      // 11/13/2026: after the day was opened again (a gxrepl swap, or a dead writer's day rebuilt by --recover,
      // which may number its records differently) the records are matched by identity, not by sequence: each
      // record is given once, none is skipped
      uint64_t key = identity(h);
      if(resync_ && seen_.count(key)) { last_addr_ = a; last_seq_ = h.seq; continue; }
      payload.resize(h.payload_len);
      if(h.payload_len &&
         db_->Read(&payload[0], h.payload_len, a + (datareel::FAU_t)sizeof(h)) != datareel::gxDBASE_NO_ERROR) break;
      if((uint32_t)datareel::calcCRC32(payload.data(), (unsigned)payload.size()) != h.crc32) break;
      last_addr_ = a;
      last_seq_ = h.seq;
      seen_.insert(key);
      fn(h, payload);
      n++;
    }
    if(resync_ && last_seq_ >= upto) resync_ = false;   // caught up: by position again
    return n;
  }

private:
  // A record's identity across a rebuild: its payload's CRC, its item id and its two times (not its sequence)
  static uint64_t identity(const RecordHeader &h) {
    uint64_t k = ((uint64_t)h.crc32 << 32) ^ h.id64;
    k ^= (uint64_t)h.event_us * 0x9E3779B97F4A7C15ULL;
    k ^= ((uint64_t)h.seen_us << 17) | ((uint64_t)h.seen_us >> 47);
    return k;
  }
  std::unordered_set<uint64_t> seen_;          // the records given (their identities)
  bool resync_ = false;
  std::string root_, day_, db_realtime_, dir_;
  osaplat::FileIds ids_;
  unsigned reopens_ = 0;
  osaplat::MappedFile commit_map_;
  const CommitBlock *commit_ = nullptr;
  std::unique_ptr<datareel::gxDatabase> db_;
  std::unique_ptr<SqliteDay> sql_;
  datareel::FAU_t last_addr_ = 0;
  uint64_t last_seq_ = 0;
};

} // namespace osadb

#endif
