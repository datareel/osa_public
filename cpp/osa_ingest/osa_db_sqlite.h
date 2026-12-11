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
// osa_db_sqlite.h: the SQLite backend of the OSA realtime object
// database (osa_db_store.h), realtime/<day>/events.sqlite:
//
//   records   seq (the day's sequence, primary key), the header
//             fields (kind, event_us, seen_us, src_off, src_file,
//             rating, flags, n_symbols, id64, crc32) and the raw line
//             (payload, a BLOB); indexes (event_us, seq),
//             (rating, event_us, seq), (id64, seq)
//   tickers   (ticker, event_us, seq, subject): the by_ticker keys
//   sources   (source, event_us, seq): the by_source keys
//
// WAL journal: a batch is one transaction, so a crash loses at most
// an uncommitted batch and readers always see whole batches.
// synchronous FULL when DayStore::durable (NORMAL with --sqlite-sync
// normal, OFF with --no-sync). commit.bin is kept like the DataReel
// backend's, from the database at every open.
// ----------------------------------------------------------- //
#ifndef OSA_DB_SQLITE_H
#define OSA_DB_SQLITE_H

#include <atomic>
#include <chrono>
#include <cstring>
#include <filesystem>
#include <string>

#include "gxcrc32.h"
#include "osa_db_store.h"
#include "osa_platform.h"
#include "sqlite3.h"

namespace osadb {

class SqliteDay : public DayStore {
public:
  inline static std::string sync_mode = "full";   // full | normal (durable); off when not durable

  ~SqliteDay() override { close(); }
  const char *backend() const override { return "sqlite"; }

  bool open(const std::string &root, const std::string &d, bool write) override {
    day = d; dir = root + "/" + d; writer = write;
    std::string path = dir + "/events.sqlite";
    std::error_code ec;
    if(!write && !std::filesystem::exists(path, ec)) return false;
    if(write) std::filesystem::create_directories(dir, ec);
    int flags = write ? (SQLITE_OPEN_READWRITE | SQLITE_OPEN_CREATE) : SQLITE_OPEN_READONLY;
    if(sqlite3_open_v2(path.c_str(), &db_, flags | SQLITE_OPEN_NOMUTEX, nullptr) != SQLITE_OK) { close(); return false; }
    sqlite3_busy_timeout(db_, 2000);
    if(write) {
      std::string sync = durable ? (sync_mode == "normal" ? "NORMAL" : "FULL") : "OFF";
      if(!exec("PRAGMA journal_mode=WAL") || !exec(("PRAGMA synchronous=" + sync).c_str()) ||
         !exec("CREATE TABLE IF NOT EXISTS records(seq INTEGER PRIMARY KEY, kind INTEGER, event_us INTEGER, "
               "seen_us INTEGER, src_off INTEGER, src_file INTEGER, rating INTEGER, flags INTEGER, n_symbols INTEGER, "
               "id64 INTEGER, crc32 INTEGER, payload BLOB);"
               "CREATE INDEX IF NOT EXISTS records_time ON records(event_us, seq);"
               "CREATE INDEX IF NOT EXISTS records_rating ON records(rating, event_us, seq) WHERE rating != 0;"
               "CREATE INDEX IF NOT EXISTS records_id ON records(id64, seq);"
               "CREATE TABLE IF NOT EXISTS tickers(ticker TEXT, event_us INTEGER, seq INTEGER, subject INTEGER, "
               "PRIMARY KEY(ticker, event_us, seq)) WITHOUT ROWID;"
               "CREATE TABLE IF NOT EXISTS sources(source TEXT, event_us INTEGER, seq INTEGER, "
               "PRIMARY KEY(source, event_us, seq)) WITHOUT ROWID;")) { close(); return false; }
    }
    if(!open_commit(write)) { close(); return false; }
    if(write) {                             // the database is the truth: the commit block follows it
      seq_ = scalar("SELECT COALESCE(MAX(seq), 0) FROM records");
      commit_->generation += commit_->generation & 1;
      commit_->records = commit_->last_seq = seq_;
      commit_->heartbeat_us = now();
      commit_->writer_pid = (int32_t)osaplat::pid();
    }
    return true;
  }

  void close() override {
    if(writer && dirty) publish();
    for(auto *s : {&ins_rec_, &ins_tick_, &ins_src_}) if(*s) { sqlite3_finalize(*s); *s = nullptr; }
    if(db_) { sqlite3_close_v2(db_); db_ = nullptr; }
    commit_map_.close();
    commit_ = nullptr;
  }

  bool append(RecordHeader h, const std::string &payload, const Tickers &tickers, const Sources &sources) override {
    if(!dirty) {
      if(!exec("BEGIN")) return false;
      commit_->generation += 1 - (commit_->generation & 1);    // odd: inside a batch
      std::atomic_thread_fence(std::memory_order_seq_cst);
      dirty = true;
    }
    if(!ins_rec_ && !prepare()) return false;
    h.seq = ++seq_;
    h.crc32 = (uint32_t)datareel::calcCRC32(payload.data(), (unsigned)payload.size());
    sqlite3_reset(ins_rec_);
    sqlite3_bind_int64(ins_rec_, 1, (sqlite3_int64)h.seq);
    sqlite3_bind_int(ins_rec_, 2, h.kind);
    sqlite3_bind_int64(ins_rec_, 3, h.event_us);
    sqlite3_bind_int64(ins_rec_, 4, h.seen_us);
    sqlite3_bind_int64(ins_rec_, 5, (sqlite3_int64)h.src_off);
    sqlite3_bind_int(ins_rec_, 6, h.src_file);
    sqlite3_bind_int(ins_rec_, 7, h.rating);
    sqlite3_bind_int(ins_rec_, 8, h.flags);
    sqlite3_bind_int(ins_rec_, 9, (int)tickers.size());
    sqlite3_bind_int64(ins_rec_, 10, (sqlite3_int64)h.id64);
    sqlite3_bind_int64(ins_rec_, 11, (sqlite3_int64)h.crc32);
    sqlite3_bind_blob(ins_rec_, 12, payload.data(), (int)payload.size(), SQLITE_STATIC);
    if(sqlite3_step(ins_rec_) != SQLITE_DONE) return false;
    for(auto &t : tickers) {
      sqlite3_reset(ins_tick_);
      sqlite3_bind_text(ins_tick_, 1, t.first.substr(0, 12).c_str(), -1, SQLITE_TRANSIENT);
      sqlite3_bind_int64(ins_tick_, 2, h.event_us);
      sqlite3_bind_int64(ins_tick_, 3, (sqlite3_int64)h.seq);
      sqlite3_bind_int(ins_tick_, 4, t.second);
      if(sqlite3_step(ins_tick_) != SQLITE_DONE) return false;
    }
    for(auto &s : sources) {
      sqlite3_reset(ins_src_);
      sqlite3_bind_text(ins_src_, 1, s.substr(0, 16).c_str(), -1, SQLITE_TRANSIENT);
      sqlite3_bind_int64(ins_src_, 2, h.event_us);
      sqlite3_bind_int64(ins_src_, 3, (sqlite3_int64)h.seq);
      if(sqlite3_step(ins_src_) != SQLITE_DONE) return false;
    }
    return true;
  }

  void publish() override {
    if(!dirty) return;
    int64_t t = now();
    exec("COMMIT");
    if(durable) sync_us += (uint64_t)(now() - t);
    commits++;
    if(!(commit_->generation & 1)) commit_->generation++;
    std::atomic_thread_fence(std::memory_order_seq_cst);
    commit_->records = commit_->last_seq = seq_;
    commit_->heartbeat_us = now();
    commit_->writer_pid = (int32_t)osaplat::pid();
    std::atomic_thread_fence(std::memory_order_seq_cst);
    commit_->generation++;
    commit_map_.flush(4096, durable);
    dirty = false;
  }

  void beat() override { if(commit_ && writer) commit_->heartbeat_us = now(); }

  std::string verify(std::map<int, uint64_t> &ends) override {
    std::string ok = text("PRAGMA quick_check");
    if(ok != "ok") return "quick_check: " + ok;
    uint64_t n = scalar("SELECT COUNT(*) FROM records"), top = scalar("SELECT COALESCE(MAX(seq), 0) FROM records");
    if(n != top) return std::to_string(n) + " records, the last is " + std::to_string(top) + ": a gap";
    uint64_t want_tickers = 0, want_sources = 0, bad = 0;
    sqlite3_stmt *st = nullptr;
    sqlite3_prepare_v2(db_, "SELECT seq, kind, n_symbols, crc32, src_file, src_off, payload FROM records ORDER BY seq",
                       -1, &st, nullptr);
    while(st && sqlite3_step(st) == SQLITE_ROW) {
      std::string payload((const char *)sqlite3_column_blob(st, 6), (size_t)sqlite3_column_bytes(st, 6));
      if((uint32_t)datareel::calcCRC32(payload.data(), (unsigned)payload.size()) != (uint32_t)sqlite3_column_int64(st, 3))
        bad++;
      want_tickers += (uint64_t)sqlite3_column_int(st, 2);
      want_sources += source_keys(sqlite3_column_int(st, 1), payload);
      uint64_t end = (uint64_t)sqlite3_column_int64(st, 5) + payload.size() + 1;
      int f = sqlite3_column_int(st, 4);
      if(end > ends[f]) ends[f] = end;
    }
    sqlite3_finalize(st);
    if(bad) return std::to_string(bad) + " record(s) fail their CRC";
    uint64_t t = scalar("SELECT COUNT(*) FROM tickers"), s = scalar("SELECT COUNT(*) FROM sources");
    if(t != want_tickers) return "tickers has " + std::to_string(t) + " keys, " + std::to_string(want_tickers) + " expected";
    if(s != want_sources) return "sources has " + std::to_string(s) + " keys, " + std::to_string(want_sources) + " expected";
    return "";
  }

  size_t for_each(const std::function<void(const RecordHeader &, const std::string &)> &fn) override {
    return rows("SELECT seq, kind, event_us, seen_us, src_off, src_file, rating, flags, n_symbols, id64, crc32, payload "
                "FROM records ORDER BY seq", {}, 0, fn);
  }

  int query(const Query &q, std::vector<std::string> &out) override {
    std::string cols = "r.seq, r.kind, r.event_us, r.seen_us, r.src_off, r.src_file, r.rating, r.flags, r.n_symbols, "
                       "r.id64, r.crc32, r.payload";
    std::string sql;
    std::vector<std::string> args;
    if(!q.ticker.empty() && !key_ticker(q.ticker)) return 0;   // no key holds it: nothing found (never truncated)
    if(!q.ticker.empty()) {
      sql = "SELECT " + cols + " FROM tickers k JOIN records r ON r.seq = k.seq WHERE k.ticker = ?1 AND "
            "k.event_us >= ?2 ORDER BY k.event_us, k.seq";
      args = {q.ticker};
    } else if(!q.rating.empty()) {
      sql = "SELECT " + cols + " FROM records r WHERE r.rating = ?1 AND r.event_us >= ?2 ORDER BY r.event_us, r.seq";
      args = {std::to_string(rating_score(q.rating.c_str()))};
    } else if(!q.source.empty()) {
      sql = "SELECT " + cols + " FROM sources k JOIN records r ON r.seq = k.seq WHERE k.source = ?1 AND "
            "k.event_us >= ?2 ORDER BY k.event_us, k.seq";
      args = {q.source.substr(0, 16)};
    } else if(!q.id.empty()) {
      sql = "SELECT " + cols + " FROM records r WHERE r.id64 = ?1 ORDER BY r.seq";
      args = {"#id"};
    } else {
      sql = "SELECT " + cols + " FROM records r WHERE r.event_us >= ?2 ORDER BY r.event_us, r.seq";
    }
    if(q.limit) sql += " LIMIT " + std::to_string(q.limit);
    exec("BEGIN");                           // one snapshot for the whole read (WAL)
    rows(sql, args, q.since_us, [&](const RecordHeader &, const std::string &p) { out.push_back(p); }, &q);
    exec("COMMIT");
    return 0;
  }

  void stats(std::ostream &os) override {
    os << "day " << day << " (sqlite): " << scalar("SELECT COUNT(*) FROM records") << " records, last seq "
       << scalar("SELECT COALESCE(MAX(seq), 0) FROM records") << ", writer pid " << (commit_ ? commit_->writer_pid : 0)
       << ", beat " << (commit_ ? (now() - commit_->heartbeat_us) / 1000000 : -1) << " s ago\n"
       << "  by_time: " << scalar("SELECT COUNT(*) FROM records") << " keys\n"
       << "  by_ticker: " << scalar("SELECT COUNT(*) FROM tickers") << " keys\n"
       << "  by_rating: " << scalar("SELECT COUNT(*) FROM records WHERE rating != 0") << " keys\n"
       << "  by_source: " << scalar("SELECT COUNT(*) FROM sources") << " keys\n"
       << "  by_id: " << scalar("SELECT COUNT(*) FROM records") << " keys\n";
  }

  const CommitBlock *commit() const { return commit_; }

  // Records with seq > after, in order (the GUIs' poll); returns the last seq seen
  uint64_t poll(uint64_t after, const std::function<void(const RecordHeader &, const std::string &)> &fn) {
    uint64_t last = after;
    rows("SELECT seq, kind, event_us, seen_us, src_off, src_file, rating, flags, n_symbols, id64, crc32, payload "
         "FROM records WHERE seq > " + std::to_string(after) + " ORDER BY seq", {}, 0,
         [&](const RecordHeader &h, const std::string &p) { last = h.seq; fn(h, p); });
    return last;
  }

private:
  static int64_t now() {
    return std::chrono::duration_cast<std::chrono::microseconds>(
      std::chrono::system_clock::now().time_since_epoch()).count();
  }

  bool open_commit(bool write) {
    commit_ = (CommitBlock *)commit_map_.open(dir + "/commit.bin", 4096, write);
    if(!commit_) return false;
    if(write && commit_->magic != COMMIT_MAGIC) {
      memset(commit_, 0, sizeof(CommitBlock));
      commit_->magic = COMMIT_MAGIC; commit_->version = SCHEMA_VERSION;
      strncpy(commit_->day, day.c_str(), sizeof(commit_->day) - 1);
    }
    return true;
  }

  bool exec(const char *sql) { return sqlite3_exec(db_, sql, nullptr, nullptr, nullptr) == SQLITE_OK; }

  uint64_t scalar(const char *sql) {
    sqlite3_stmt *st = nullptr;
    uint64_t v = 0;
    if(sqlite3_prepare_v2(db_, sql, -1, &st, nullptr) == SQLITE_OK && sqlite3_step(st) == SQLITE_ROW)
      v = (uint64_t)sqlite3_column_int64(st, 0);
    sqlite3_finalize(st);
    return v;
  }

  std::string text(const char *sql) {
    sqlite3_stmt *st = nullptr;
    std::string v;
    if(sqlite3_prepare_v2(db_, sql, -1, &st, nullptr) == SQLITE_OK && sqlite3_step(st) == SQLITE_ROW &&
       sqlite3_column_text(st, 0))
      v = (const char *)sqlite3_column_text(st, 0);
    sqlite3_finalize(st);
    return v;
  }

  bool prepare() {
    return sqlite3_prepare_v2(db_, "INSERT INTO records VALUES(?,?,?,?,?,?,?,?,?,?,?,?)", -1, &ins_rec_, nullptr) ==
             SQLITE_OK &&
           sqlite3_prepare_v2(db_, "INSERT OR IGNORE INTO tickers VALUES(?,?,?,?)", -1, &ins_tick_, nullptr) ==
             SQLITE_OK &&
           sqlite3_prepare_v2(db_, "INSERT OR IGNORE INTO sources VALUES(?,?,?)", -1, &ins_src_, nullptr) ==
             SQLITE_OK;
  }

  size_t rows(const std::string &sql, const std::vector<std::string> &args, int64_t since,
              const std::function<void(const RecordHeader &, const std::string &)> &fn, const Query *q = nullptr) {
    sqlite3_stmt *st = nullptr;
    if(sqlite3_prepare_v2(db_, sql.c_str(), -1, &st, nullptr) != SQLITE_OK) return 0;
    if(!args.empty()) {
      if(args[0] == "#id") {
        uint64_t v = 0;
        for(char c : q->id) {
          int d = isdigit((unsigned char)c) ? c - '0' : (c >= 'a' && c <= 'f') ? c - 'a' + 10 :
                  (c >= 'A' && c <= 'F') ? c - 'A' + 10 : -1;
          if(d < 0) break;
          v = (v << 4) | (uint64_t)d;
        }
        sqlite3_bind_int64(st, 1, (sqlite3_int64)v);
      } else if(!q || q->rating.empty() || !q->ticker.empty() || !q->source.empty()) {
        sqlite3_bind_text(st, 1, args[0].c_str(), -1, SQLITE_TRANSIENT);
      } else {
        sqlite3_bind_int(st, 1, atoi(args[0].c_str()));
      }
    }
    if(sqlite3_bind_parameter_count(st) >= 2) sqlite3_bind_int64(st, 2, since);
    size_t n = 0;
    while(sqlite3_step(st) == SQLITE_ROW) {
      RecordHeader h;
      memset(&h, 0, sizeof(h));
      h.magic = RECORD_MAGIC; h.version = SCHEMA_VERSION;
      h.seq = (uint64_t)sqlite3_column_int64(st, 0);
      h.kind = (uint16_t)sqlite3_column_int(st, 1);
      h.event_us = sqlite3_column_int64(st, 2);
      h.seen_us = sqlite3_column_int64(st, 3);
      h.src_off = (uint64_t)sqlite3_column_int64(st, 4);
      h.src_file = (uint16_t)sqlite3_column_int(st, 5);
      h.rating = (int8_t)sqlite3_column_int(st, 6);
      h.flags = (uint8_t)sqlite3_column_int(st, 7);
      h.n_symbols = (uint8_t)sqlite3_column_int(st, 8);
      h.id64 = (uint64_t)sqlite3_column_int64(st, 9);
      h.crc32 = (uint32_t)sqlite3_column_int64(st, 10);
      std::string payload((const char *)sqlite3_column_blob(st, 11), (size_t)sqlite3_column_bytes(st, 11));
      h.payload_len = (uint32_t)payload.size();
      fn(h, payload);
      n++;
    }
    sqlite3_finalize(st);
    return n;
  }

  sqlite3 *db_ = nullptr;
  sqlite3_stmt *ins_rec_ = nullptr, *ins_tick_ = nullptr, *ins_src_ = nullptr;
  CommitBlock *commit_ = nullptr;
  osaplat::MappedFile commit_map_;
  uint64_t seq_ = 0;
};

} // namespace osadb

#endif
