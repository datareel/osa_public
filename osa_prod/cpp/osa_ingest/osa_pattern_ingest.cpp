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
// osa_pattern_ingest: the OSA pattern database - a DataReel 7
// object database of the pattern job's records (python/osa_sip/
// osa_sip/patterns: osa_patterns.sh collect), the feature store the
// learner and the regression models read by day, ticker, pattern,
// kind and timeframe without detecting again.
//
//   <patterns>/catalog.jsonl             kind 20 pattern definitions
//   <patterns>/detections/<day>.jsonl    kind 21 detections (ours and Finviz's): features + context
//   <patterns>/outcomes/<day>.jsonl      kind 22 labels: +3/5/7% before -3/5/10%, MFE/MAE, returns
//   <patterns>/candles/<day>.jsonl       kind 23 our own session candles (overnight, pre, regular, post, day)
// are the master copy (append only, every line has a unique 'key'). The database, one per node:
//   <var>/osa_patterns/patterns.gxd      records: the 64-byte RecordHeader + the raw JSONL line
//   by_day, by_ticker, by_tag, by_kind, by_id .btx   the indexes (KeyData on the standard key, osa_ingest_std_key.h)
//   commit.bin, patterns.jnl             the commit block (seqlock) and the write-through journal
//   sources.json                         how far each file was read
// The finished copy is PUBLISHED to $OSA_DATA/db/patterns ($OSAdb; install 2026-11-02n, the same way as
// osa_learn_ingest -> db/news_learn): after --once / --rebuild, every 10 minutes in --follow when it changed, at
// its exit, and by --publish (osa_db_paths.h PublishDir: copy, fsync, one folder swap). --query reads db/patterns,
// else var/osa_patterns, and reads again when a publish swapped the folder during its read.
// One writer (patterns.lock); readers read up to the committed point. A key is a record once (by_id first).
// by_tag: the pattern ('p'), the timeframe + pattern ('f': "1m:hammer"), the family ('y'), the source ('s':
// osa | finviz) and the session phase ('h'), each as its letter + the FNV-1a 64 hash of the lower-case text.
//
//   osa_pattern_ingest [--patterns DIR] [--var DIR] [--db DIR] [--no-publish] --once | --follow | --rebuild | --stats
//   osa_pattern_ingest --publish
//   osa_pattern_ingest --query [--ticker T] [--pattern P] [--tf TF] [--kind detection|outcome|candle|pattern]
//                      [--from DAY] [--to DAY] [--limit N]        (JSON lines, in the index's order)
// ----------------------------------------------------------- //
#include <atomic>
#include <csignal>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <ctime>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <map>
#include <memory>
#include <set>
#include <sstream>
#include <string>
#include <vector>
#include <thread>

#include <zlib.h>

#include "gxbtree.h"
#include "gxcrc32.h"
#include "gxdbase.h"
#include "gxdjrnl.h"
#include "nlohmann/json.hpp"
#include "osa_db_paths.h"
#include "osa_platform.h"
#include "osa_repl_copy.h"        // 11/10/2026: never open a gxrepl copy that is not whole
#include "osa_record.h"
#include "osa_ingest_std_key.h"   // 11/20/2026: the standard index key
#include "pattern_vector_spec.h"   // 11/19/2026: patterns/setup/v1, inside the replicated detections
#include "osa_repl_dbs.h"
#include "osa_realtime_repl.h"   // 11/19/2026: records on the gxObjRepl replication root (day 0 = the store)
static const uint64_t STORE_MARK_ID = 1;
// A pattern record as its replicated object, and the database it goes to: a detection (kind 21) carries its
// patterns/setup/v1 vector (database "detections"), every other kind goes to "records"
static const char *pattern_repl(const osadb::RecordHeader &h, const std::string &line, std::string &out) {
  if(h.kind == 21) {
    nlohmann::json j = nlohmann::json::parse(line, nullptr, false);
    if(j.is_object()) {
      std::vector<float> v = patvec::setup_vector(j);
      out = osart::encode(0, h, line, {}, {}, &v);
      return "detections";
    }
  }
  out = osart::encode(0, h, line, {}, {});
  return "records";
}   // the store's mark in "days" (gxObjRepl ids are never 0)

using namespace datareel;
using json = nlohmann::json;
namespace fs = std::filesystem;
using namespace osadb;

enum PatternKind : uint16_t {
  KIND_PATTERN = 20, KIND_DETECTION = 21, KIND_OUTCOME = 22, KIND_CANDLE = 23, KIND_OTHER = 29
};

static volatile sig_atomic_t g_stop = 0;
static void on_signal(int) { g_stop = 1; }

static int64_t now_us() {
  return (int64_t)std::chrono::duration_cast<std::chrono::microseconds>(
    std::chrono::system_clock::now().time_since_epoch()).count();
}

static int64_t iso_us(const std::string &s) {                 // 'YYYY-MM-DD[THH:MM:SS[.f]][Z|+HH:MM|-HH:MM]' -> UTC
  struct tm t = {};
  if(s.size() < 10 || sscanf(s.c_str(), "%4d-%2d-%2d", &t.tm_year, &t.tm_mon, &t.tm_mday) != 3) return 0;
  if(s.size() >= 19) sscanf(s.c_str() + 11, "%2d:%2d:%2d", &t.tm_hour, &t.tm_min, &t.tm_sec);
  t.tm_year -= 1900; t.tm_mon -= 1;
  int64_t us = (int64_t)timegm(&t) * 1000000;
  if(s.size() >= 25) {                                        // a +HH:MM / -HH:MM offset after the seconds
    size_t p = s.find_first_of("+-", 19);
    int oh = 0, om = 0;
    if(p != std::string::npos && sscanf(s.c_str() + p + 1, "%2d:%2d", &oh, &om) == 2) {
      int64_t off = ((int64_t)oh * 3600 + om * 60) * 1000000;
      us += s[p] == '-' ? off : -off;
    }
  }
  return us;
}

static uint64_t fnv64(const std::string &s) {
  uint64_t h = 1469598103934665603ULL;
  for(unsigned char c : s) { h ^= (uint64_t)tolower(c); h *= 1099511628211ULL; }
  return h;
}

static std::string jstr(const json &j, const char *k) {
  auto it = j.find(k);
  return it != j.end() && it->is_string() ? it->get<std::string>() : std::string();
}

// 11/20/2026 (the OCA change): the standard 40-byte key + the 8-byte address (osa_ingest_std_key.h, osa_std_key.h),
// so a pattern store's .btx is the one DataReel 7.5's Python datareel.BTree(path, 40) reads and writes
using IxKey = osadb::stdix::IxKey;

static const BtreeNodeOrder_t ORDER = 64;
// The pattern database's own version (its commit block); another version is rebuilt from the JSONL. 2 (11/20/2026) =
// the standard index key (1: the old osadb::KeyData compare); the readers (--query) refuse another version
const uint16_t LEARN_DB_VERSION = 2;

static const char *IX_NAMES[] = {"by_day", "by_ticker", "by_tag", "by_kind", "by_id"};
enum { IX_DAY, IX_TICKER, IX_TAG, IX_SESSION, IX_ID, IX_N };            // IX_SESSION = by_kind (the record type)

static void text_prefix(KeyData &k, const std::string &s) {
  memset(k.prefix, 0, sizeof(k.prefix));
  memcpy(k.prefix, s.data(), std::min(s.size(), sizeof(k.prefix)));
}

static void hash_prefix(KeyData &k, char letter, const std::string &text) {
  memset(k.prefix, 0, sizeof(k.prefix));
  k.prefix[0] = (uint8_t)letter;
  uint64_t h = fnv64(text);
  for(int b = 0; b < 8; b++) k.prefix[1 + b] = (uint8_t)(h >> (56 - 8 * b));
}

static void id_prefix(KeyData &k, uint64_t id) {
  memset(k.prefix, 0, sizeof(k.prefix));
  for(int b = 0; b < 8; b++) k.prefix[b] = (uint8_t)(id >> (56 - 8 * b));
}

// What one pattern record is in the database: its kind, event time, id and keys
struct Keys {
  uint16_t kind = 0;
  int64_t event_us = 0;
  uint64_t id = 0;
  std::string day, ticker, session;                    // session = the record type (by_kind)
  std::vector<std::pair<char, std::string>> tags;     // ('p' pattern | 'f' tf:pattern | 'y' family | 's' source | 'h' phase)
};

static uint16_t kind_of(const std::string &type) {
  if(type == "pattern") return KIND_PATTERN;
  if(type == "detection") return KIND_DETECTION;
  if(type == "outcome") return KIND_OUTCOME;
  if(type == "candle") return KIND_CANDLE;
  return KIND_OTHER;
}

static Keys keys_of(const json &j, const std::string &line) {
  Keys k;
  std::string type = jstr(j, "type");
  k.kind = kind_of(type);
  k.day = jstr(j, "day");
  k.ticker = jstr(j, "ticker");
  k.session = type;
  std::string key = jstr(j, "key");
  k.id = fnv64(key.empty() ? line : key);              // keys are unique across days (they hold the day)
  std::string t = jstr(j, "time");
  k.event_us = !t.empty() ? iso_us(t) : iso_us(k.day);
  std::string pattern = jstr(j, "pattern"), tf = jstr(j, "tf");
  if(type == "pattern") pattern = jstr(j, "name");
  if(!pattern.empty()) {
    k.tags.push_back({'p', pattern});
    if(!tf.empty()) k.tags.push_back({'f', tf + ":" + pattern});
  }
  std::string family = jstr(j, "family"), source = jstr(j, "source");
  if(!family.empty()) k.tags.push_back({'y', family});
  if(!source.empty()) k.tags.push_back({'s', source});
  std::string phase;
  auto f = j.find("features");
  if(f != j.end() && f->is_object()) phase = jstr(*f, "phase");
  if(phase.empty()) phase = jstr(j, "session");
  if(!phase.empty()) k.tags.push_back({'h', phase});
  return k;
}

static size_t key_count(const Keys &k, int ix) {
  switch(ix) {
    case IX_DAY: case IX_ID: return 1;
    case IX_TICKER: return k.ticker.empty() ? 0 : 1;
    case IX_SESSION: return k.session.empty() ? 0 : 1;
    case IX_TAG: return k.tags.size();
  }
  return 0;
}

// ----------------------------------------------------------- //
// The database
// ----------------------------------------------------------- //
struct PatternDb {
  std::string dir;
  bool writer = false, dirty = false;
  std::unique_ptr<gxDatabase> db;
  IxKey key_type;
  std::unique_ptr<gxBtree> ix[IX_N];
  std::unique_ptr<gxdJournal> jrnl;
  CommitBlock *commit = nullptr;
  osaplat::MappedFile commit_map;
  uint64_t seq = 0, records = 0;
  std::set<uint64_t> batch_ids;              // ids appended in the open batch (not yet findable through by_id)
  // 11/19/2026: the replication root (db/objrepl/patterns): this batch's records go there after the commit
  inline static osaoodb::ReplRoot *repl = nullptr;
  std::vector<std::string> repl_pending;
  uint64_t repl_first = 0;

  ~PatternDb() { close(); }

  bool open(const std::string &d, bool write) {
    dir = d; writer = write;
    std::error_code ec;
    if(write) fs::create_directories(dir, ec);
    else if(!fs::exists(dir + "/patterns.gxd")) return false;
    if(write) {
      jrnl.reset(new gxdJournal);
      if(jrnl->Open((dir + "/patterns.jnl").c_str()) != gxDBASE_NO_ERROR) {
        std::cerr << "osa_pattern_ingest: " << dir << "/patterns.jnl will not open\n";
        return false;
      }
    }
    db.reset(new gxDatabase);
    std::string gxd = dir + "/patterns.gxd";
    gxDatabaseError err = write && !gxDatabase::Exists(gxd.c_str()) ? db->Create(gxd.c_str())
                          : db->Open(gxd.c_str(), write ? gxDBASE_READWRITE : gxDBASE_READONLY);
    if(err != gxDBASE_NO_ERROR) {
      std::cerr << "osa_pattern_ingest: " << gxd << ": " << gxDatabaseExceptionMessage(err) << "\n";
      return false;
    }
    for(int i = 0; i < IX_N; i++) {
      ix[i].reset(new gxBtree(key_type, ORDER));
      std::string f = dir + "/" + IX_NAMES[i] + ".btx";
      err = write && !gxDatabase::Exists(f.c_str()) ? ix[i]->Create(f.c_str())
            : ix[i]->Open(f.c_str(), write ? gxDBASE_READWRITE : gxDBASE_READONLY);
      if(err != gxDBASE_NO_ERROR) {
        std::cerr << "osa_pattern_ingest: " << f << ": " << gxDatabaseExceptionMessage(err) << "\n";
        return false;
      }
    }
    if(write) {
      jrnl->Attach(db.get());
      for(int i = 0; i < IX_N; i++) jrnl->Attach(ix[i].get());
    }
    commit = (CommitBlock *)commit_map.open(dir + "/commit.bin", 4096, write);
    if(!commit) return false;
    if(write) {
      if(commit->magic != COMMIT_MAGIC) {
        memset(commit, 0, sizeof(CommitBlock));
        commit->magic = COMMIT_MAGIC; commit->version = LEARN_DB_VERSION;
        strncpy(commit->day, "patterns", sizeof(commit->day) - 1);
      }
      seq = commit->last_seq; records = commit->records;
      commit->writer_pid = (int32_t)osaplat::pid();
      commit->heartbeat_us = now_us();
    }
    return true;
  }

  void close() {
    if(writer && dirty) publish();
    if(jrnl) { jrnl->Close(); jrnl.reset(); }
    for(auto &i : ix) if(i) { i->Close(); i.reset(); }
    if(db) { db->Close(); db.reset(); }
    commit_map.close();
    commit = nullptr;
  }

  bool has(uint64_t id) {
    if(batch_ids.count(id)) return true;
    KeyData k;
    memset(&k, 0, sizeof(k));
    id_prefix(k, id);
    IxKey key(k), cmp;
    if(!ix[IX_ID]->PartialFind(key, cmp)) return false;
    return memcmp(key.kd().prefix, k.prefix, 16) == 0;
  }

  // GIVEN: the primary's header (the replication copy appends the records as the primary wrote them)
  bool append(const Keys &kk, const std::string &payload, const RecordHeader *given = nullptr) {
    if(!dirty) {
      commit->generation++;
      std::atomic_thread_fence(std::memory_order_seq_cst);
      dirty = true;
      jrnl->Begin();
    }
    RecordHeader h;
    memset(&h, 0, sizeof(h));
    h.magic = RECORD_MAGIC; h.version = SCHEMA_VERSION; h.kind = kk.kind;
    h.event_us = kk.event_us; h.seen_us = now_us(); h.seq = ++seq; h.id64 = kk.id;
    h.n_symbols = kk.ticker.empty() ? 0 : 1;
    if(given) { uint64_t sq = h.seq; h = *given; h.seq = sq; }
    h.payload_len = (uint32_t)payload.size();
    h.crc32 = (uint32_t)calcCRC32(payload.data(), (unsigned)payload.size());
    std::string buf((const char *)&h, sizeof(h));
    buf += payload;
    FAU_t addr = db->Alloc((__ULWORD__)buf.size());
    if(!addr || db->Write(buf.data(), (__ULWORD__)buf.size(), addr) != gxDBASE_NO_ERROR) return false;
    KeyData k;
    memset(&k, 0, sizeof(k));
    k.event_us = h.event_us; k.seq = h.seq; k.fau = (int64_t)addr;
    auto insert = [&](int i) { IxKey key(k), cmp; ix[i]->Insert(key, cmp); };
    text_prefix(k, kk.day); insert(IX_DAY);
    if(!kk.ticker.empty()) { text_prefix(k, kk.ticker); insert(IX_TICKER); }
    if(!kk.session.empty()) { text_prefix(k, kk.session); insert(IX_SESSION); }
    for(auto &t : kk.tags) { hash_prefix(k, t.first, t.second); insert(IX_TAG); }
    id_prefix(k, kk.id); insert(IX_ID);
    records++;
    batch_ids.insert(kk.id);
    if(repl && repl->enabled()) {
      std::string b;
      const char *db = pattern_repl(h, payload, b);                   // the copy makes the keys from the line
      repl_pending.push_back(std::string(db) + '\0' + b);
      if(h.seq == 1) repl_first = osart::fingerprint(h, (uint64_t)now_us());
    }
    return true;
  }

  void repl_send() {
    if(!repl || !repl->enabled() || repl_pending.empty()) { repl_pending.clear(); return; }
    for(auto &e : repl_pending) {
      size_t z = e.find('\0');
      std::string db = e.substr(0, z);
      std::vector<unsigned char> b(e.begin() + z + 1, e.end());
      uint32_t dn; RecordHeader h; std::string p; Tickers t; Sources so;
      if(!osart::decode(b, dn, h, p, t, so)) continue;
      repl->put(db, osart::rt_id(0, h.seq), b.data(), (uint32_t)b.size());
    }
    repl_pending.clear();
    if(!repl_first) {
      std::vector<unsigned char> b;
      if(repl->last_mark(STORE_MARK_ID, b) && b.size() == sizeof(osart::ReplDayMark)) {
        osart::ReplDayMark old; memcpy(&old, b.data(), sizeof old); repl_first = old.first;
      }
    }
    osart::ReplDayMark m{osart::RT_MARK_MAGIC, 0, seq, records, repl_first};
    repl->put("days", STORE_MARK_ID, &m, sizeof m);
    repl->commit();
    repl->pump();
  }

  // Tests only (OSA_PATTERN_INGEST_KILL_AFTER_COMMIT=N, 11/24/2026): SIGKILL right after the Nth journal commit,
  // before the commit block moves and before repl_send
  static void kill_point() {
    static long left = []() { const char *e = getenv("OSA_PATTERN_INGEST_KILL_AFTER_COMMIT"); return e ? atol(e) : 0L; }();
    if(left > 0 && --left == 0) { std::cerr.flush(); kill(getpid(), SIGKILL); }
  }

  void publish() {
    db->Flush();
    for(auto &i : ix) i->Flush();
    jrnl->Commit(1);
    kill_point();                            // tests only: SIGKILL here (the batch durable, its send not made)
    if(!(commit->generation & 1)) commit->generation++;
    std::atomic_thread_fence(std::memory_order_seq_cst);
    commit->records = records;
    commit->last_seq = seq;
    commit->gxd_eof = (int64_t)db->GetEOF();
    commit->heartbeat_us = now_us();
    commit->writer_pid = (int32_t)osaplat::pid();
    std::atomic_thread_fence(std::memory_order_seq_cst);
    commit->generation++;
    commit_map.flush(4096, true);
    dirty = false;
    batch_ids.clear();
    repl_send();
  }

  void beat() { if(commit && writer) commit->heartbeat_us = now_us(); }

  // Every record whole, in order, and each index holding exactly the keys the records make ('' = sound)
  std::string verify() {
    if(commit->version != LEARN_DB_VERSION) return "a database of an older id scheme (version " + std::to_string(commit->version) + ")";
    uint64_t n = 0, want[IX_N] = {0, 0, 0, 0, 0};
    std::string payload;
    for(FAU_t a = db->FindFirstObject(); a; a = db->FindNextObject(a)) {
      RecordHeader h;
      if(db->Read(&h, sizeof(h), a) != gxDBASE_NO_ERROR || h.magic != RECORD_MAGIC) return "a record without its header";
      if(h.seq != n + 1) return "record " + std::to_string(h.seq) + " where " + std::to_string(n + 1) + " belongs";
      payload.resize(h.payload_len);
      if(h.payload_len && db->Read(&payload[0], h.payload_len, a + (FAU_t)sizeof(h)) != gxDBASE_NO_ERROR)
        return "record " + std::to_string(h.seq) + " cut short";
      if((uint32_t)calcCRC32(payload.data(), (unsigned)payload.size()) != h.crc32)
        return "record " + std::to_string(h.seq) + " fails its CRC";
      json j;
      try { j = json::parse(payload); } catch(...) { return "record " + std::to_string(h.seq) + " is not JSON"; }
      Keys kk = keys_of(j, payload);
      for(int i = 0; i < IX_N; i++) want[i] += key_count(kk, i);
      n++;
    }
    for(int i = 0; i < IX_N; i++) {
      gxBtreeHeader hdr;
      if(ix[i]->ReadBtreeHeader(hdr) != gxDBASE_NO_ERROR) return std::string(IX_NAMES[i]) + " unreadable";
      if((uint64_t)hdr.n_keys != want[i])
        return std::string(IX_NAMES[i]) + " has " + std::to_string((uint64_t)hdr.n_keys) + " keys, " +
               std::to_string(want[i]) + " expected";
    }
    if(writer) {                              // the files are the truth: the commit block follows them
      seq = records = n;
      commit->generation += (commit->generation & 1) ? 1 : 2;
      commit->records = n; commit->last_seq = n; commit->gxd_eof = (int64_t)db->GetEOF();
      commit_map.flush(4096, true);
    }
    return "";
  }

  bool read(FAU_t addr, std::string &payload) {
    RecordHeader h;
    if(db->Read(&h, sizeof(h), addr) != gxDBASE_NO_ERROR || h.magic != RECORD_MAGIC) return false;
    payload.resize(h.payload_len);
    if(h.payload_len && db->Read(&payload[0], h.payload_len, addr + (FAU_t)sizeof(h)) != gxDBASE_NO_ERROR) return false;
    return (uint32_t)calcCRC32(payload.data(), (unsigned)payload.size()) == h.crc32;
  }
};

// The store's records past AFTER, in file order, to the replication root (the copy makes the keys from each line).
// FIRST: record 1's fingerprint (salted with the store file's id, as --repl-fill always did) when it is among them
static uint64_t repl_put_records(PatternDb &d, osaoodb::ReplRoot &repl, uint64_t after, uint64_t &first) {
  uint64_t n = 0;
  std::string buf;
  for(FAU_t x = d.db->FindFirstObject(); x; x = d.db->FindNextObject(x)) {
    __ULWORD__ len = d.db->ObjectLength(x);
    buf.resize(len);
    if(d.db->Read(&buf[0], len, x) != gxDBASE_NO_ERROR || len < sizeof(RecordHeader)) continue;
    RecordHeader h;
    memcpy(&h, buf.data(), sizeof h);
    if(h.seq <= after) continue;
    std::string b;
    const char *db = pattern_repl(h, buf.substr(sizeof h), b);
    repl.put(db, osart::rt_id(0, h.seq), b.data(), (uint32_t)b.size());
    if(h.seq == 1) first = osart::fingerprint(h, osaplat::file_id(d.dir + "/patterns.gxd"));
    if(++n % 2000 == 0) repl.commit();
  }
  return n;
}

// 11/24/2026 (the osa_ingest 11/23 gap): a writer killed between a batch's journal commit and its send left records
// durable here and never spooled; the standby then waits past the gap. At the writer's open, after the journal replay
// and verify() (the commit block follows the files), the records past the root's last mark are sent, then a mark
// that keeps the old mark's first fingerprint (the standby must not take the store as made again); a store with
// records and no mark at all is sent whole. Only committed records are ever sent.
static void repl_catch_up(PatternDb &d) {
  osaoodb::ReplRoot *r = PatternDb::repl;
  if(!r || !r->enabled() || !d.commit || !d.commit->last_seq) return;
  uint64_t last = d.commit->last_seq, recs = d.commit->records, first = 0, after = 0;
  std::vector<unsigned char> b;
  bool have = r->last_mark(STORE_MARK_ID, b) && b.size() == sizeof(osart::ReplDayMark);
  osart::ReplDayMark old{};
  if(have) {
    memcpy(&old, b.data(), sizeof old);
    if(last <= old.last_seq) return;
    after = old.last_seq; first = old.first;
  }
  uint64_t n = repl_put_records(d, *r, after, first);
  osart::ReplDayMark m{osart::RT_MARK_MAGIC, 0, last, recs, first};
  r->put("days", STORE_MARK_ID, &m, sizeof m);
  bool ok = r->commit();
  r->pump();
  if(have)
    std::cerr << "osa_pattern_ingest: records " << after + 1 << ".." << last << " were committed but never sent (a writer "
              << "killed after its commit): " << n << " sent now" << (ok ? "" : " (spool write failed)") << "\n";
  else
    std::cerr << "osa_pattern_ingest: " << last << " records and no mark in the replication root: sent whole (" << n
              << ")" << (ok ? "" : " (spool write failed)") << "\n";
}

// ----------------------------------------------------------- //
// The files and the writer
// ----------------------------------------------------------- //
static std::string g_patterns, g_var, g_db;

static std::string db_dir() { return g_var + "/osa_patterns"; }                    // the working copy
static std::string publish_dir() { return g_db + "/patterns"; }                     // the published copy
static std::string read_dir() { return osadb::Pick(publish_dir(), db_dir()); }      // readers: db/, else var/

// Every pattern JSONL file: the catalog first, then each day's detections, outcomes and candles in day order
static std::vector<std::string> learn_files(bool) {
  std::vector<std::string> out;
  std::error_code ec;
  if(fs::exists(g_patterns + "/catalog.jsonl", ec)) out.push_back(g_patterns + "/catalog.jsonl");
  std::vector<std::string> days;
  for(const char *sub : {"/detections", "/outcomes", "/candles"})
    if(fs::exists(g_patterns + sub, ec))
      for(auto &e : fs::directory_iterator(g_patterns + sub, ec))
        if(e.is_regular_file() && e.path().extension() == ".jsonl") days.push_back(e.path().string());
  std::sort(days.begin(), days.end(), [](const std::string &a, const std::string &b) {
    std::string da = fs::path(a).filename().string(), db = fs::path(b).filename().string();
    return da != db ? da < db : a < b;
  });
  out.insert(out.end(), days.begin(), days.end());
  return out;
}

class Writer {
public:
  PatternDb db;
  std::map<std::string, std::pair<uint64_t, uint64_t>> offsets;   // file -> (file id, offset)
  uint64_t added = 0, skipped = 0;

  bool open() {
    std::string dir = db_dir();
    std::error_code ec;
    fs::create_directories(dir, ec);
    if(!osarepl::lock_waiting_for_gxrepl([&]() { return lock_.try_lock(dir + "/patterns.lock"); }, dir + "/patterns.lock", "osa_pattern_ingest")) {
      std::cerr << "osa_pattern_ingest: " << osarepl::lock_busy_reason(dir + "/patterns.lock") << "\n";
      return false;
    }
    // 11/10/2026: a gxrepl copy that is not whole (patterns_study on AWS) is never opened, journal replay included:
    // exit 75 (OSA_ACCEPT_TORN=1 opens it anyway; --rebuild remakes it from the JSONL)
    osarepl::refuse_torn_copy(dir, "osa_pattern_ingest");
    unsigned long replayed = 0;
    std::string jnl = dir + "/patterns.jnl";
    if(fs::exists(jnl, ec) && gxdJournal::Recover(jnl.c_str(), &replayed) == gxDBASE_NO_ERROR && replayed)
      std::cerr << "osa_pattern_ingest: journal replayed " << replayed << " batch(es)\n";
    if(!db.open(dir, true)) return false;
    std::string why = db.verify();
    if(!why.empty()) {                       // not sound: made again from the files (they are the master copy)
      std::cerr << "osa_pattern_ingest: " << why << ": rebuilding from the JSONL\n";
      db.close();
      for(const char *f : {"patterns.gxd", "by_day.btx", "by_ticker.btx", "by_tag.btx", "by_kind.btx", "by_id.btx",
                           "commit.bin", "patterns.jnl", "sources.json"}) fs::remove(dir + "/" + f, ec);
      if(!db.open(dir, true)) return false;
      offsets.clear();
      return true;
    }
    load_offsets();
    osarepl::forget_seal(dir);                 // 11/10/2026: opened whole as its writer: live data, not a copy
    repl_catch_up(db);                         // 11/24/2026: what a killed writer committed and never sent
    return true;
  }

  void load_offsets() {
    std::ifstream in(db_dir() + "/sources.json");
    if(!in) return;
    try {
      json j; in >> j;
      for(auto &s : j["files"]) offsets[s.value("path", "")] = {s.value("id", 0ULL), s.value("offset", 0ULL)};
    } catch(...) { offsets.clear(); }
  }

  void save_offsets() {
    json j; j["files"] = json::array();
    for(auto &kv : offsets) j["files"].push_back({{"path", kv.first}, {"id", kv.second.first}, {"offset", kv.second.second}});
    std::string p = db_dir() + "/sources.json", tmp = p + ".tmp";
    { std::ofstream out(tmp); out << j.dump(1) << "\n"; }
    osaplat::durable_replace(tmp, p, db_dir());
  }

  // One line: a record unless its key is in already
  void line(const std::string &l) {
    if(l.empty()) return;
    json j;
    try { j = json::parse(l); } catch(...) { return; }
    if(!j.is_object()) return;
    Keys k = keys_of(j, l);
    if(db.has(k.id)) { skipped++; return; }
    if(db.append(k, l)) added++;
    if(db.dirty && db.batch_ids.size() >= 2000) db.publish();      // big files: batches of 2,000 records
  }

  // What is new in a file (a .gz is read whole, once)
  void read(const std::string &path) {
    std::error_code ec;
    uint64_t id = osaplat::file_id(path), size = (uint64_t)fs::file_size(path, ec);
    auto &o = offsets[path];
    if(o.first != id || size < o.second) o = {id, 0};
    if(size == o.second) return;
    if(fs::path(path).extension() == ".gz") {
      gzFile gz = gzopen(path.c_str(), "rb");
      if(!gz) return;
      std::string buf, cur;
      char chunk[65536];
      int n;
      while((n = gzread(gz, chunk, sizeof(chunk))) > 0) {
        cur.append(chunk, n);
        size_t p;
        while((p = cur.find('\n')) != std::string::npos) { line(cur.substr(0, p)); cur.erase(0, p + 1); }
      }
      gzclose(gz);
      o.second = size;
      return;
    }
    std::ifstream in(path, std::ios::binary);
    in.seekg((std::streamoff)o.second);
    std::string l;
    uint64_t pos = o.second;
    while(std::getline(in, l)) {
      if(in.eof()) break;                    // a line without its newline yet
      pos += l.size() + 1;
      line(l);
    }
    o.second = pos;
  }

  void pass(bool with_archive) {
    for(auto &f : learn_files(with_archive)) {
      read(f);
      if(g_stop) break;
    }
    if(db.dirty) db.publish();
    save_offsets();
  }

private:
  osaplat::ProcessLock lock_;
};

// ----------------------------------------------------------- //
// Queries
// ----------------------------------------------------------- //
struct Q {
  std::string ticker, type, session, catalyst, reason, phrase, from, to;   // phrase = pattern, catalyst = tf:pattern
  long limit = 0;
};

static bool keep(const json &j, const Q &q) {
  std::string day = jstr(j, "day");
  if(!q.from.empty() && day < q.from) return false;
  if(!q.to.empty() && day > q.to) return false;
  if(!q.type.empty() && jstr(j, "type") != q.type) return false;
  if(!q.phrase.empty() && jstr(j, "pattern") != q.phrase && jstr(j, "name") != q.phrase) return false;
  if(!q.reason.empty() && jstr(j, "tf") != q.reason) return false;
  if(!q.ticker.empty() && jstr(j, "ticker") != q.ticker) return false;
  return true;
}

static int query(const Q &q) {
  for(int attempt = 0; attempt < 500; attempt++) {
    PatternDb db;
    std::string dir = read_dir();
    uint64_t dir_id = osadb::DirId(dir);      // a publish swaps the folder: the same id after = one copy read
    if(!db.open(dir, false)) { std::cerr << "osa_pattern_ingest: no pattern database in " << dir << "\n"; return 1; }
    if(db.commit->version != LEARN_DB_VERSION) {     // an older id scheme: the readers use the JSONL until the writer rebuilds
      std::cerr << "osa_pattern_ingest: the database in " << dir << " is version " << db.commit->version << ", not "
                << LEARN_DB_VERSION << " (run --once to rebuild it)\n";
      return 3;
    }
    uint64_t gen = db.commit->generation;
    if(gen & 1) { db.close(); osaplat::sleep_ms(2); continue; }
    std::atomic_thread_fence(std::memory_order_seq_cst);
    uint64_t last = db.commit->last_seq;
    KeyData start;
    memset(&start, 0, sizeof(start));
    int which = IX_DAY;
    bool exact = true;                        // the prefix must match (else a day range on by_day)
    if(!q.catalyst.empty()) { which = IX_TAG; hash_prefix(start, 'f', q.catalyst); }
    else if(!q.phrase.empty()) { which = IX_TAG; hash_prefix(start, 'p', q.phrase); }
    else if(!q.ticker.empty()) { which = IX_TICKER; text_prefix(start, q.ticker); }
    else if(!q.type.empty()) { which = IX_SESSION; text_prefix(start, q.type); }
    else { exact = false; text_prefix(start, q.from); }
    std::string want((char *)start.prefix, 16);
    std::vector<std::string> out;
    IxKey key(start), cmp;
    gxBtree *t = db.ix[which].get();
    int found = t->PartialFind(key, cmp);
    std::string payload;
    while(found) {
      const KeyData k = key.kd();
      if(exact && memcmp(k.prefix, want.data(), 16) != 0) break;
      if(!exact && !q.to.empty() && std::string((char *)k.prefix, 10) > q.to) break;
      if(k.seq <= last && db.read((FAU_t)k.fau, payload)) {
        json j;
        try { j = json::parse(payload); } catch(...) { j = json(); }
        if(j.is_object() && keep(j, q)) {
          out.push_back(payload);
          if(q.limit && (long)out.size() >= q.limit) break;
        }
      }
      found = t->FindNext(key, cmp);
    }
    std::atomic_thread_fence(std::memory_order_seq_cst);
    if(db.commit->generation != gen) { db.close(); continue; }
    if(osadb::DirId(dir) != dir_id) { db.close(); continue; }      // published meanwhile: read the new copy
    for(auto &s : out) std::cout << s << "\n";
    return 0;
  }
  std::cerr << "osa_pattern_ingest: the writer kept the database busy; try again\n";
  return 2;
}

static int stats() {
  PatternDb db;
  if(!db.open(db_dir(), false)) { std::cerr << "osa_pattern_ingest: no pattern database in " << db_dir() << "\n"; return 1; }
  std::cout << "patterns: " << db.commit->records << " records, last seq " << db.commit->last_seq << ", writer pid "
            << db.commit->writer_pid << ", beat " << (now_us() - db.commit->heartbeat_us) / 1000000 << " s ago\n";
  for(int i = 0; i < IX_N; i++) {
    gxBtreeHeader hdr;
    db.ix[i]->ReadBtreeHeader(hdr);
    std::cout << "  " << IX_NAMES[i] << ": " << (long)hdr.n_keys << " keys, " << (long)hdr.n_nodes << " nodes\n";
  }
  return 0;
}

// Publish the working database to db/patterns (see osa_learn_ingest.cpp publish_learn: the same rules)
static bool publish_patterns(std::string *why) {
  std::string dir = db_dir();
  std::error_code ec;
  if(!fs::exists(dir + "/patterns.gxd", ec) || !fs::exists(dir + "/commit.bin", ec)) {
    if(why) *why = "no pattern database in " + dir;
    return false;
  }
  for(int attempt = 0; attempt < 50; attempt++) {
    osaplat::MappedFile m;
    const CommitBlock *c = (const CommitBlock *)m.open(dir + "/commit.bin", 4096, false);
    if(!c || c->magic != COMMIT_MAGIC) { if(why) *why = "no commit block in " + dir; return false; }
    uint64_t gen = c->generation;
    if(gen & 1) { m.close(); osaplat::sleep_ms(20); continue; }
    std::string w;
    bool ok = osadb::PublishDir(dir, publish_dir(), &w, [&]() { return c->generation == gen; });
    m.close();
    if(ok) return true;
    if(w.find("changed while") == std::string::npos) { if(why) *why = w; return false; }
    osaplat::sleep_ms(50);
  }
  if(why) *why = "the writer kept " + dir + " busy";
  return false;
}



// 11/19/2026 (one node per host): the standby's apply from its IN spool (osa_repl_hub copy) into the store at INTO
static int repl_apply_spool(const std::string &spool, const std::string &into, int secs) {
  osart::SeqApplyOps ops;
  ops.prog = "osa_pattern_ingest";
  ops.seq = [&](uint32_t) -> uint64_t {
    if(!fs::exists(into + "/patterns.gxd")) return 0;
    PatternDb d;
    if(!d.open(into, false)) return 0;
    if(d.commit && d.commit->version != LEARN_DB_VERSION) return 0;   // 11/20/2026: an older layout counts as none
    uint64_t q = d.commit ? d.commit->last_seq : 0;
    d.close();
    return q;
  };
  ops.remake = [&](uint32_t) {
    std::error_code ec;
    for(const char *f : {"patterns.gxd", "by_day.btx", "by_ticker.btx", "by_tag.btx", "by_kind.btx", "by_id.btx",
                         "commit.bin", "patterns.jnl"}) fs::remove(into + "/" + f, ec);
  };
  ops.append = [&](uint32_t, const std::vector<std::vector<unsigned char>> &recs) {
    {                                          // 11/20/2026: a copy of an older version (seq() said 0): made again
      osaplat::MappedFile m;
      const CommitBlock *c = (const CommitBlock *)m.open(into + "/commit.bin", 4096, false);
      bool old = c && c->magic == COMMIT_MAGIC && c->version != LEARN_DB_VERSION;
      m.close();
      if(old) {
        std::cerr << "osa_pattern_ingest apply: " << into << ": an older version: made again from the records\n";
        ops.remake(0);
      }
    }
    PatternDb d;
    if(!d.open(into, true)) return false;
    size_t n = 0;
    for(auto &b : recs) {
      uint32_t dn; RecordHeader h; std::string payload; Tickers t; Sources so;
      if(!osart::decode(b, dn, h, payload, t, so) || h.seq != d.seq + 1) break;
      json j = json::parse(payload, nullptr, false);
      if(!j.is_object() || !d.append(keys_of(j, payload), payload, &h)) { d.close(); return false; }
      if(++n % 2000 == 0) d.publish();
    }
    if(d.dirty) d.publish();
    d.close();
    return true;
  };
  std::error_code ec;
  fs::create_directories(into, ec);
  return osart::seq_apply_spool(spool, into, ops, secs, g_stop);
}

// ---- 11/19/2026: the replication root's copy side (osa_realtime_repl.h, day 0 = the store) ----
static bool load_conf(const std::string &conf, datareel::gxObjReplConfig &cfg) {
  if(conf.empty()) return true;
  std::ifstream in(conf);
  if(!in) { std::cerr << "osa_pattern_ingest: " << conf << ": cannot read\n"; return false; }
  std::string line; int no = 0;
  while(std::getline(in, line)) {
    no++;
    size_t h = line.find('#');
    if(h != std::string::npos) line.erase(h);
    std::istringstream ss(line);
    std::string k, v, w;
    if(!(ss >> k)) continue;
    std::getline(ss, v);
    size_t a = v.find_first_not_of(" \t"), e = v.find_last_not_of(" \t\r");
    v = a == std::string::npos ? "" : v.substr(a, e - a + 1);
    if(!cfg.Set(k, v, &w)) { std::cerr << "osa_pattern_ingest: " << conf << " line " << no << ": " << w << "\n"; return false; }
  }
  return true;
}

// The nightly check: this node's store against the copy's in INTO (every record the same bytes, the copy sound)
static int repl_check(const std::string &into) {
  PatternDb a, b;
  json j;
  if(!a.open(db_dir(), false) || !b.open(into, false)) { j["error"] = "a store will not open"; std::cout << j.dump() << "\n"; return 1; }
  auto all = [](PatternDb &d) {
    std::vector<std::string> v;
    std::string buf;
    for(FAU_t x = d.db->FindFirstObject(); x; x = d.db->FindNextObject(x)) {
      __ULWORD__ n = d.db->ObjectLength(x);
      buf.resize(n);
      if(d.db->Read(&buf[0], n, x) == gxDBASE_NO_ERROR) v.push_back(buf);
    }
    return v;
  };
  std::vector<std::string> ra = all(a), rb = all(b);
  size_t diff = 0;
  for(size_t i = 0; i < std::min(ra.size(), rb.size()); i++) if(ra[i] != rb[i]) diff++;
  std::string v = b.verify();
  bool ok = ra.size() == rb.size() && !diff && v.empty();
  j = {{"primary", ra.size()}, {"copy", rb.size()}, {"different", diff}, {"copy_sound", v.empty() ? json(true) : json(v)}, {"equal", ok}};
  std::cout << j.dump() << "\n";
  return ok ? 0 : 1;
}


// The K detections nearest a detection's setup vector, from a root no process holds (a stopped copy, or the
// primary's root while no writer runs): JSON lines {seq, distance, ticker, pattern, tf, day}, nearest first
static int repl_similar(const std::string &root, const std::string &conf, uint64_t seq, unsigned k) {
  datareel::gxObjReplConfig cfg;
  if(!load_conf(conf, cfg)) return 2;
  // the host's one node (osa_repl_hub: "patterns-detections", index "patterns_pat_setup") or a pattern-only root
  if(cfg.index.empty()) cfg.index = osaoodb::node_index_config();
  cfg.log = [](const std::string &) {};
  datareel::gxObjRepl node;
  int rc = node.Open(root, cfg, datareel::gxObjRepl::COPY);
  if(rc == 4) rc = node.Open(root, cfg, datareel::gxObjRepl::PRIMARY);
  if(rc != 0) { std::cerr << "osa_pattern_ingest: " << node.Error() << "\n"; return 2; }
  const std::string DET = osaoodb::node_db("patterns", "detections"), IXN = "patterns_pat_setup";
  std::vector<unsigned char> b;
  uint32_t dn; RecordHeader h; std::string line; Tickers t; Sources so; std::vector<float> v;
  if(node.Get(DET, osart::rt_id(0, seq), b) != 0 || !osart::decode(b, dn, h, line, t, so, &v) || v.empty()) {
    std::cerr << "osa_pattern_ingest: record " << seq << " is not a detection with a vector\n"; return 1;
  }
  std::vector<datareel::gxObjReplHit> hits;
  if(node.Nearest(IXN, v.data(), k, hits) != 0) { std::cerr << "osa_pattern_ingest: " << node.Error() << "\n"; return 1; }
  for(auto &x : hits) {
    std::vector<unsigned char> r;
    if(node.Get(DET, x.id, r) != 0 || !osart::decode(r, dn, h, line, t, so)) continue;
    json j = json::parse(line, nullptr, false);
    json o = {{"seq", h.seq}, {"distance", x.distance}};
    if(j.is_object()) for(const char *f : {"ticker", "pattern", "tf", "day"}) if(j.contains(f)) o[f] = j[f];
    std::cout << o.dump() << "\n";
  }
  node.Close();
  return 0;
}

static void usage() {
  std::cerr << "osa_pattern_ingest --repl-apply-spool IN --into DIR [--apply-secs N] | --repl-check --into DIR"
               " | --repl-fill | --repl-similar SEQ --repl-root R [--k N]   (the gxObjRepl replication root, osa_realtime_repl.h;"
               " detections carry patterns/setup/v1, pattern_vector_spec.h)\n";
  std::cout << "osa_pattern_ingest: the OSA pattern database (DataReel 7 OODB) from the pattern job's JSONL\n"
               "  --patterns DIR  the pattern store (default $OSA_PATTERNS_DIR, else $OSA_DATA/patterns)\n"
               "  --var DIR       the working database's parent (default $OSAvar, else $OSA_DATA/var): DIR/osa_patterns\n"
               "  --db DIR        the published databases (default <--var>/../db, else $OSAdb, else $OSA_DATA/db): DIR/patterns,\n"
               "                  what\n"
               "                  --query reads (the var copy until the first publish)\n"
               "  --publish       publish the working database to DIR/patterns now, then exit (also done after --once /\n"
               "                  --rebuild, by --follow every 10 minutes when it changed, and at its exit)\n"
               "  --no-publish    never publish (tests)\n"
               "  --once          read what is new in every file, then exit\n"
               "  --follow        the same every 2 seconds until stopped\n"
               "  --rebuild       make the database again from scratch from every file\n"
               "  --stats         records, keys and the writer's heartbeat\n"
               "  --query [--ticker T] [--pattern P] [--tf TF] [--kind detection|outcome|candle|pattern]\n"
               "          [--from DAY] [--to DAY] [--limit N]   the matching records as JSON lines\n";
}

int main(int argc, char **argv) {
  const char *home = getenv("HOME");
  std::string data = getenv("OSA_DATA") ? getenv("OSA_DATA") : std::string(home ? home : ".") + "/osa_data";
  g_patterns = getenv("OSA_PATTERNS_DIR") ? getenv("OSA_PATTERNS_DIR") : data + "/patterns";
  g_var = getenv("OSAvar") ? getenv("OSAvar") : data + "/var";
  std::string db_arg, var_arg;
  bool no_publish = false;
  std::string mode, repl_root, repl_conf, repl_into;
  int repl_secs = 2;
  uint64_t repl_seq = 0;
  unsigned repl_k = 10;
  Q q;
  for(int i = 1; i < argc; i++) {
    std::string a = argv[i];
    auto val = [&](std::string &dst) { if(i + 1 < argc) dst = argv[++i]; };
    if(a == "--patterns") val(g_patterns);
    else if(a == "--var") { val(g_var); var_arg = g_var; }
    else if(a == "--db") val(db_arg);
    else if(a == "--no-publish") no_publish = true;
    else if(a == "--once" || a == "--follow" || a == "--rebuild" || a == "--stats" || a == "--query" ||
            a == "--publish") mode = a;
    else if(a == "--ticker") val(q.ticker);
    else if(a == "--kind") val(q.type);
    else if(a == "--pattern") val(q.phrase);
    else if(a == "--tf") val(q.reason);
    else if(a == "--from") val(q.from);
    else if(a == "--to") val(q.to);
    else if(a == "--limit") { std::string v; val(v); q.limit = atol(v.c_str()); }
    else if(a == "--repl-check" || a == "--repl-fill") mode = a;    // 11/19/2026
    else if(a == "--repl-apply-spool") { mode = a; val(repl_root); }
    else if(a == "--repl-similar") { mode = a; std::string v; val(v); repl_seq = strtoull(v.c_str(), 0, 10); }
    else if(a == "--k") { std::string v; val(v); repl_k = (unsigned)std::max(1, atoi(v.c_str())); }
    else if(a == "--repl-root") val(repl_root);
    else if(a == "--repl-conf") val(repl_conf);
    else if(a == "--into") val(repl_into);
    else if(a == "--apply-secs") { std::string v; val(v); repl_secs = std::max(1, atoi(v.c_str())); }
    else if(a == "--help" || a == "-h") { usage(); return 0; }
    else { std::cerr << "osa_pattern_ingest: unknown option " << a << "\n"; usage(); return 64; }
  }
  if(!q.reason.empty() && !q.phrase.empty()) q.catalyst = q.reason + ":" + q.phrase;    // by_tag 'f' tf:pattern
  g_db = osadb::DbRootFor(db_arg, var_arg, "", data);   // --db, else <--var>/../db, else $OSAdb / <data>/db
  if(mode == "--repl-apply-spool") {
    if(repl_root.empty() || repl_into.empty()) { usage(); return 64; }
    signal(SIGINT, on_signal);
    signal(SIGTERM, on_signal);
    return repl_apply_spool(repl_root, repl_into, repl_secs);
  }
  if(mode == "--repl-similar") {
    if(repl_root.empty() || !repl_seq) { usage(); return 64; }
    return repl_similar(repl_root, repl_conf, repl_seq, repl_k);
  }
  if(mode == "--repl-check") {
    if(repl_into.empty()) { usage(); return 64; }
    return repl_check(repl_into);
  }
  // the replication root: only when flags/replicate lists db/patterns and objrepl.conf names the copy
  osaoodb::ReplRoot repl;
  if(mode == "--once" || mode == "--follow" || mode == "--rebuild" || mode == "--repl-fill") {
    repl.log = [](const std::string &m) { std::cerr << m << "\n"; };
    if(repl.open(data, "patterns", g_db, osart::pattern_index_config())) PatternDb::repl = &repl;
  }
  if(mode == "--repl-fill") {                 // the first fill: every record of the store
    if(!PatternDb::repl) { std::cerr << "osa_pattern_ingest: no replication root: " << repl.why() << "\n"; return 2; }
    PatternDb d;
    if(!d.open(db_dir(), false)) { std::cerr << "osa_pattern_ingest: no store in " << db_dir() << "\n"; return 2; }
    uint64_t first = 0;
    uint64_t n = repl_put_records(d, repl, 0, first);
    osart::ReplDayMark m{osart::RT_MARK_MAGIC, 0, (uint64_t)d.commit->last_seq, (uint64_t)d.commit->records, first};   // a read open keeps seq 0
    repl.put("days", STORE_MARK_ID, &m, sizeof m);
    repl.commit();
    int pr = repl.pump();
    std::cout << "osa_pattern_ingest: " << n << " records in " << repl.root() << " (pump " << pr << ")\n";
    return repl.errors() ? 1 : 0;
  }
  if(mode == "--stats") return stats();
  if(mode == "--query") return query(q);
  if(mode == "--publish") {
    std::string why;
    if(!publish_patterns(&why)) { std::cerr << "osa_pattern_ingest: publish: " << why << "\n"; return 1; }
    std::cerr << "osa_pattern_ingest: published " << db_dir() << " to " << publish_dir() << "\n";
    return 0;
  }
  if(mode.empty()) { usage(); return 64; }
  signal(SIGINT, on_signal);
  signal(SIGTERM, on_signal);
  if(mode == "--rebuild") {
    std::error_code ec;
    std::string dir = db_dir();
    for(const char *f : {"patterns.gxd", "by_day.btx", "by_ticker.btx", "by_tag.btx", "by_kind.btx", "by_id.btx",
                         "commit.bin", "patterns.jnl", "sources.json"}) fs::remove(dir + "/" + f, ec);
    osarepl::forget_seal(dir);                 // 11/10/2026: remade from the JSONL: not a gxrepl copy any more
  }
  Writer w;
  if(!w.open()) return 1;
  auto t0 = std::chrono::steady_clock::now();
  w.pass(mode == "--rebuild" || w.db.records == 0);
  double secs = std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count();
  std::cerr << "osa_pattern_ingest: " << w.added << " records added (" << w.skipped << " already in), "
            << w.db.records << " in the database, " << secs << " s\n";
  uint64_t published_gen = 0;
  auto last_publish = std::chrono::steady_clock::now();
  auto publish = [&](const char *when) {
    if(no_publish) return;
    std::string why;
    if(publish_patterns(&why)) {
      published_gen = w.db.commit->generation;
      last_publish = std::chrono::steady_clock::now();
      std::cerr << "osa_pattern_ingest: published to " << publish_dir() << " (" << when << ")\n";
    } else std::cerr << "osa_pattern_ingest: publish (" << when << "): " << why << "\n";
  };
  std::error_code pec;
  if(w.added || mode == "--rebuild" || !fs::exists(publish_dir() + "/patterns.gxd", pec)) publish("pass");
  else published_gen = w.db.commit->generation;
  while(mode == "--follow" && !g_stop) {
    for(int k = 0; k < 20 && !g_stop; k++) { osaplat::sleep_ms(100); w.db.beat(); }
    w.pass(false);
    if(w.db.commit->generation != published_gen &&
       std::chrono::steady_clock::now() - last_publish >= std::chrono::minutes(10)) publish("follow");
  }
  if(mode == "--follow" && w.db.commit->generation != published_gen) publish("exit");
  w.db.close();
  return 0;
}
