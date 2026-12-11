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
// osa_learn_ingest: the OSA learning database - a DataReel 7.3.1
// object database of the runner-learning job's records (python/
// osa_news/osa_news/learn: osa_news.sh learn), for fast queries by
// phrase, ticker, catalyst, miss reason, session and day (the C++
// monitors' post-analysis, the run-probability score).
//
//   <learn>/runners/<day>.jsonl          runner, news, surge, check, closed_item, action, miss, false_alarm
//   <learn>/phrases/items/<day>.jsonl    phrase_item (an item's phrases and what the stock did)
//   <learn>/archive/YYYY/MM/*.jsonl.gz   the same, archived (read by --rebuild)
// are the master copy (append only). The database, one per node:
//   <var>/osa_learn/learn.gxd            records: the 64-byte RecordHeader + the raw JSONL line
//   by_day, by_ticker, by_tag, by_session, by_id .btx   the indexes (KeyData on the standard key, osa_ingest_std_key.h)
//   commit.bin, learn.jnl                the commit block (seqlock) and the write-through journal
//   sources.json                         how far each file was read
// The finished copy is PUBLISHED to $OSA_DATA/db/news_learn_ingest (11/20/2026; was db/news_learn) ($OSAdb; install 2026-11-02n: var is processing
// space, db is backed up and DRCM mirrored): after --once / --rebuild, every 10 minutes in --follow when it
// changed, at its exit, and by --publish; osa_db_paths.h PublishDir copies it (learn.lock / learn.jnl left out),
// fsyncs and swaps the folder in with one rename, so a reader or the rsync mirror never sees half a copy.
// Readers (--query, the osa_learn window) open db/news_learn_ingest, else var/osa_learn.
// One writer (learn.lock); readers read up to the committed point. Each line is a record once: its key (the
// learn job's 'key') is looked up in by_id first, so reading a file again (a restart, a crash between the commit
// and sources.json) adds nothing.
//
// Record kinds (osa_record.h, 10 and up): 10 runner, 11 signal (news, surge, check, closed_item), 12 miss,
// 13 false alarm, 14 phrase hit (phrase_item), 16 action. by_tag holds the catalysts ('c': rule, news_rules),
// the miss reasons ('r'), the phrases ('p') and the record type ('t'), each as its letter + the FNV-1a 64 hash of
// the lower-case text; by_session the session (pre, regular, post, closed); by_day the record's ET day.
//
//   osa_learn_ingest [--learn DIR] [--var DIR] [--db DIR] [--no-publish] --once | --follow | --rebuild | --stats
//   osa_learn_ingest --publish
//   osa_learn_ingest --query [--ticker T] [--type T] [--session S] [--catalyst C] [--reason R] [--phrase P]
//                    [--from DAY] [--to DAY] [--limit N]          (JSON lines, in the index's order)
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

#include <zlib.h>

#include "gxbtree.h"
#include "gxcrc32.h"
#include "gxdbase.h"
#include "gxdjrnl.h"
#include "nlohmann/json.hpp"
#include "osa_db_paths.h"
#include "osa_learn_db.h"
#include "osa_platform.h"
#include "osa_record.h"

using namespace datareel;
using json = nlohmann::json;
namespace fs = std::filesystem;
using namespace osadb;
using namespace osadb::learn;

static volatile sig_atomic_t g_stop = 0;
static void on_signal(int) { g_stop = 1; }

static int64_t now_us() {
  return (int64_t)std::chrono::duration_cast<std::chrono::microseconds>(
    std::chrono::system_clock::now().time_since_epoch()).count();
}

static int64_t iso_us(const std::string &s) {                 // UTC 'YYYY-MM-DDTHH:MM:SS[.f][Z|+00:00]'
  struct tm t = {};
  if(s.size() < 10 || sscanf(s.c_str(), "%4d-%2d-%2d", &t.tm_year, &t.tm_mon, &t.tm_mday) != 3) return 0;
  if(s.size() >= 19) sscanf(s.c_str() + 11, "%2d:%2d:%2d", &t.tm_hour, &t.tm_min, &t.tm_sec);
  t.tm_year -= 1900; t.tm_mon -= 1;
  return (int64_t)timegm(&t) * 1000000;
}

// What one learn record is in the database: its kind, event time, id and keys
struct Keys {
  uint16_t kind = 0;
  int64_t event_us = 0;
  uint64_t id = 0;
  std::string day, ticker, session;
  std::vector<std::pair<char, std::string>> tags;     // ('c' catalyst | 'r' reason | 'p' phrase | 't' type, text)
};

static uint16_t kind_of(const std::string &type) {
  if(type == "runner") return KIND_RUNNER;
  if(type == "news" || type == "surge" || type == "check" || type == "closed_item") return KIND_SIGNAL;
  if(type == "miss") return KIND_MISS;
  if(type == "false_alarm") return KIND_FALSE_ALARM;
  if(type == "phrase_item") return KIND_PHRASE_HIT;
  if(type == "phrase_stat") return KIND_PHRASE_STAT;
  return KIND_ACTION;
}

static Keys keys_of(const json &j, const std::string &line) {
  Keys k;
  std::string type = jstr(j, "type");
  k.kind = kind_of(type);
  k.day = jstr(j, "day");
  k.ticker = jstr(j, "symbol");
  k.session = jstr(j, "session");
  std::string key = jstr(j, "key");
  k.id = fnv64(key.empty() ? line : k.day + "|" + key);    // a key is unique within its day ("runner:SYM:session")
  for(const char *f : {"time", "first5", "published", "checked"}) {
    std::string t = jstr(j, f);
    if(!t.empty()) { k.event_us = iso_us(t); break; }
  }
  if(!k.event_us) k.event_us = iso_us(k.day);
  if(!type.empty()) k.tags.push_back({'t', type});
  std::set<std::string> cats;
  for(const char *f : {"rule", "rating_rule", "catalyst"}) { std::string c = jstr(j, f); if(!c.empty()) cats.insert(c); }
  auto nr = j.find("news_rules");
  if(nr != j.end() && nr->is_array()) for(auto &x : *nr) if(x.is_string()) cats.insert(x.get<std::string>());
  for(auto &c : cats) k.tags.push_back({'c', c});
  std::string reason = jstr(j, "reason");
  if(!reason.empty()) k.tags.push_back({'r', reason});
  auto ph = j.find("phrases");
  if(ph != j.end() && ph->is_array()) {
    std::set<std::string> seen;
    for(auto &x : *ph) if(x.is_string() && seen.insert(x.get<std::string>()).second) k.tags.push_back({'p', x.get<std::string>()});
  }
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

struct LearnDb {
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

  ~LearnDb() { close(); }

  bool open(const std::string &d, bool write) {
    dir = d; writer = write;
    std::error_code ec;
    if(write) fs::create_directories(dir, ec);
    else if(!fs::exists(dir + "/learn.gxd")) return false;
    if(write) {
      jrnl.reset(new gxdJournal);
      if(jrnl->Open((dir + "/learn.jnl").c_str()) != gxDBASE_NO_ERROR) {
        std::cerr << "osa_learn_ingest: " << dir << "/learn.jnl will not open\n";
        return false;
      }
    }
    db.reset(new gxDatabase);
    std::string gxd = dir + "/learn.gxd";
    gxDatabaseError err = write && !gxDatabase::Exists(gxd.c_str()) ? db->Create(gxd.c_str())
                          : db->Open(gxd.c_str(), write ? gxDBASE_READWRITE : gxDBASE_READONLY);
    if(err != gxDBASE_NO_ERROR) {
      std::cerr << "osa_learn_ingest: " << gxd << ": " << gxDatabaseExceptionMessage(err) << "\n";
      return false;
    }
    for(int i = 0; i < IX_N; i++) {
      ix[i].reset(new gxBtree(key_type, ORDER));
      std::string f = dir + "/" + IX_NAMES[i] + ".btx";
      err = write && !gxDatabase::Exists(f.c_str()) ? ix[i]->Create(f.c_str())
            : ix[i]->Open(f.c_str(), write ? gxDBASE_READWRITE : gxDBASE_READONLY);
      if(err != gxDBASE_NO_ERROR) {
        std::cerr << "osa_learn_ingest: " << f << ": " << gxDatabaseExceptionMessage(err) << "\n";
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
        strncpy(commit->day, "learn", sizeof(commit->day) - 1);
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

  bool append(const Keys &kk, const std::string &payload) {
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
    return true;
  }

  void publish() {
    db->Flush();
    for(auto &i : ix) i->Flush();
    jrnl->Commit(1);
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

// ----------------------------------------------------------- //
// The files and the writer
// ----------------------------------------------------------- //
static std::string g_learn, g_var, g_db;

static std::string db_dir() { return g_var + "/osa_learn"; }                 // the working copy (this writer)
// the finished, published copy: its own folder (11/20/2026: a swap of db/news_learn took osa_news_learn_db's oodb/ and
// export/ with it); the old learn files left in db/news_learn are removed after the first publish here
static std::string publish_dir() { return g_db + "/news_learn_ingest"; }
static std::string read_dir() { return osadb::learn::LearnReadDir(g_db, g_var); }   // readers: db/, else var/

// Publish the working database to db/news_learn_ingest (osa_db_paths.h PublishDir: copy, fsync, one folder swap).
// Called by the writer itself between batches (nothing is being written), or by --publish from another process:
// then the commit generation must be even and the same after the copy as before it, else the copy is dropped
// and tried again.
static bool publish_learn(std::string *why) {
  std::string dir = db_dir();
  std::error_code ec;
  if(!fs::exists(dir + "/learn.gxd", ec) || !fs::exists(dir + "/commit.bin", ec)) {
    if(why) *why = "no learning database in " + dir;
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
    if(ok) {
      // the learn files an older publish left in db/news_learn (osa_news_learn_db's oodb/ and export/ stay)
      std::error_code e2;
      std::string old = g_db + "/news_learn";
      for(const char *n : {"learn.gxd", "by_day.btx", "by_id.btx", "by_session.btx", "by_tag.btx", "by_ticker.btx",
                           "commit.bin", "sources.json"})
        if(fs::exists(old + "/" + n, e2)) fs::remove(old + "/" + n, e2);
      return true;
    }
    if(w.find("changed while") == std::string::npos) { if(why) *why = w; return false; }
    osaplat::sleep_ms(50);
  }
  if(why) *why = "the writer kept " + dir + " busy";
  return false;
}

// Every learn JSONL file in day order: archived (.gz) days first, then the live runners and phrase items
static std::vector<std::string> learn_files(bool with_archive) {
  std::vector<std::string> out;
  std::error_code ec;
  if(with_archive && fs::exists(g_learn + "/archive", ec))
    for(auto &e : fs::recursive_directory_iterator(g_learn + "/archive", ec))
      if(e.is_regular_file() && (e.path().string().size() > 9) &&
         (e.path().extension() == ".gz" || e.path().extension() == ".jsonl")) out.push_back(e.path().string());
  for(const char *sub : {"/runners", "/phrases/items"})
    if(fs::exists(g_learn + sub, ec))
      for(auto &e : fs::directory_iterator(g_learn + sub, ec))
        if(e.is_regular_file() && e.path().extension() == ".jsonl") out.push_back(e.path().string());
  std::sort(out.begin(), out.end(), [](const std::string &a, const std::string &b) {
    std::string da = fs::path(a).filename().string(), db = fs::path(b).filename().string();
    return da != db ? da < db : a < b;
  });
  return out;
}

class Writer {
public:
  LearnDb db;
  std::map<std::string, std::pair<uint64_t, uint64_t>> offsets;   // file -> (file id, offset)
  uint64_t added = 0, skipped = 0;

  bool open() {
    std::string dir = db_dir();
    std::error_code ec;
    fs::create_directories(dir, ec);
    if(!lock_.try_lock(dir + "/learn.lock")) {
      std::cerr << "osa_learn_ingest: another osa_learn_ingest holds " << dir << "/learn.lock\n";
      return false;
    }
    unsigned long replayed = 0;
    std::string jnl = dir + "/learn.jnl";
    if(fs::exists(jnl, ec) && gxdJournal::Recover(jnl.c_str(), &replayed) == gxDBASE_NO_ERROR && replayed)
      std::cerr << "osa_learn_ingest: journal replayed " << replayed << " batch(es)\n";
    if(!db.open(dir, true)) return false;
    std::string why = db.verify();
    if(!why.empty()) {                       // not sound: made again from the files (they are the master copy)
      std::cerr << "osa_learn_ingest: " << why << ": rebuilding from the JSONL\n";
      db.close();
      for(const char *f : {"learn.gxd", "by_day.btx", "by_ticker.btx", "by_tag.btx", "by_session.btx", "by_id.btx",
                           "commit.bin", "learn.jnl", "sources.json"}) fs::remove(dir + "/" + f, ec);
      if(!db.open(dir, true)) return false;
      offsets.clear();
      return true;
    }
    load_offsets();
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
static int query(const Query &q) {
  Reader r;
  std::vector<std::string> out;
  std::string why;
  int rc = r.Run(read_dir(), q, out, &why);
  if(rc) {
    std::cerr << "osa_learn_ingest: " << why << "\n";
    return rc;
  }
  for(auto &line : out) std::cout << line << "\n";
  return 0;
}

static int stats() {
  LearnDb db;
  if(!db.open(db_dir(), false)) { std::cerr << "osa_learn_ingest: no learning database in " << db_dir() << "\n"; return 1; }
  std::cout << "learn: " << db.commit->records << " records, last seq " << db.commit->last_seq << ", writer pid "
            << db.commit->writer_pid << ", beat " << (now_us() - db.commit->heartbeat_us) / 1000000 << " s ago\n";
  for(int i = 0; i < IX_N; i++) {
    gxBtreeHeader hdr;
    db.ix[i]->ReadBtreeHeader(hdr);
    std::cout << "  " << IX_NAMES[i] << ": " << (long)hdr.n_keys << " keys, " << (long)hdr.n_nodes << " nodes\n";
  }
  return 0;
}

static void usage() {
  std::cout << "osa_learn_ingest: the OSA learning database (DataReel 7.3.1 OODB) from the learn job's JSONL\n"
               "  --learn DIR   the learn output (default $OSA_LEARN_OUT, else $OSA_DATA/learn)\n"
               "  --var DIR     the working database's parent (default $OSAvar, else $OSA_DATA/var): DIR/osa_learn\n"
               "  --db DIR      the published databases (default <--var>/../db, else $OSAdb, else $OSA_DATA/db): DIR/news_learn, what\n"
               "                --query reads (the var copy until the first publish)\n"
               "  --publish     publish the working database to DIR/news_learn now, then exit (also done after\n"
               "                --once / --rebuild, and by --follow every 10 minutes when it changed, and at its exit)\n"
               "  --no-publish  never publish (tests)\n"
               "  --once        read what is new in every file, then exit\n"
               "  --follow      the same every 2 seconds until stopped\n"
               "  --rebuild     make the database again from scratch from every live and archived file\n"
               "  --stats       records, keys and the writer's heartbeat\n"
               "                (e.g. $OSAvar/osa_learn), so gxrepl sends it at once (off by default)\n"
               "  --query [--ticker T] [--type T] [--session S] [--catalyst C] [--reason R] [--phrase P]\n"
               "          [--from DAY] [--to DAY] [--limit N]   the matching records as JSON lines\n";
}

int main(int argc, char **argv) {
  const char *home = getenv("HOME");
  std::string data = getenv("OSA_DATA") ? getenv("OSA_DATA") : std::string(home ? home : ".") + "/osa_data";
  g_learn = getenv("OSA_LEARN_OUT") ? getenv("OSA_LEARN_OUT") : data + "/learn";
  g_var = getenv("OSAvar") ? getenv("OSAvar") : data + "/var";
  std::string db_arg, var_arg;
  bool no_publish = false;
  std::string mode;
  Query q;
  for(int i = 1; i < argc; i++) {
    std::string a = argv[i];
    auto val = [&](std::string &dst) { if(i + 1 < argc) dst = argv[++i]; };
    if(a == "--learn") val(g_learn);
    else if(a == "--var") { val(g_var); var_arg = g_var; }
    else if(a == "--db") val(db_arg);
    else if(a == "--no-publish") no_publish = true;
    else if(a == "--once" || a == "--follow" || a == "--rebuild" || a == "--stats" || a == "--query" ||
            a == "--publish") mode = a;
    else if(a == "--ticker") val(q.ticker);
    else if(a == "--type") val(q.type);
    else if(a == "--session") val(q.session);
    else if(a == "--catalyst") val(q.catalyst);
    else if(a == "--reason") val(q.reason);
    else if(a == "--phrase") val(q.phrase);
    else if(a == "--from") val(q.from);
    else if(a == "--to") val(q.to);
    else if(a == "--limit") { std::string v; val(v); q.limit = atol(v.c_str()); }
    else if(a == "--help" || a == "-h") { usage(); return 0; }
    else { std::cerr << "osa_learn_ingest: unknown option " << a << "\n"; usage(); return 64; }
  }
  g_db = osadb::DbRootFor(db_arg, var_arg, "", data);   // --db, else <--var>/../db, else $OSAdb / <data>/db
  if(mode == "--stats") return stats();
  if(mode == "--query") return query(q);
  if(mode == "--publish") {
    std::string why;
    if(!publish_learn(&why)) { std::cerr << "osa_learn_ingest: publish: " << why << "\n"; return 1; }
    std::cerr << "osa_learn_ingest: published " << db_dir() << " to " << publish_dir() << "\n";
    return 0;
  }
  if(mode.empty()) { usage(); return 64; }
  signal(SIGINT, on_signal);
  signal(SIGTERM, on_signal);
  if(mode == "--rebuild") {
    std::error_code ec;
    std::string dir = db_dir();
    for(const char *f : {"learn.gxd", "by_day.btx", "by_ticker.btx", "by_tag.btx", "by_session.btx", "by_id.btx",
                         "commit.bin", "learn.jnl", "sources.json"}) fs::remove(dir + "/" + f, ec);
  }
  Writer w;
  if(!w.open()) return 1;
  auto t0 = std::chrono::steady_clock::now();
  w.pass(mode == "--rebuild" || w.db.records == 0);
  double secs = std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count();
  std::cerr << "osa_learn_ingest: " << w.added << " records added (" << w.skipped << " already in), "
            << w.db.records << " in the database, " << secs << " s\n";
  // Publish: after the first pass when it added anything or db/ has no copy yet, then (--follow) at most every
  // 10 minutes when the commit generation moved, and once more at the exit
  uint64_t published_gen = 0;
  auto last_publish = std::chrono::steady_clock::now();
  auto publish = [&](const char *when) {
    if(no_publish) return;
    std::string why;
    if(publish_learn(&why)) {
      published_gen = w.db.commit->generation;
      last_publish = std::chrono::steady_clock::now();
      std::cerr << "osa_learn_ingest: published to " << publish_dir() << " (" << when << ")\n";
    } else std::cerr << "osa_learn_ingest: publish (" << when << "): " << why << "\n";
  };
  std::error_code pec;
  if(w.added || mode == "--rebuild" || !fs::exists(publish_dir() + "/learn.gxd", pec)) publish("pass");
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
