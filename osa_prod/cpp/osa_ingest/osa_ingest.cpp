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
// osa_ingest: the one writer of the OSA realtime object database
// on a node (DataReel 7 gxDatabase + gxBtree, osa_record.h).
//
// News first: it follows the news manager's append-only files
//   $OSA_DATA/db/news/store/<day>/news.jsonl -> KIND_NEWS_ITEM ($OSA_DATA/news/store until the
//                                            install 2026-11-02n migration copied it there)
//   $OSA_DATA/news/hot/events.jsonl         -> KIND_HOT_ENTRY / _EVENT
// and snapshots, each written when the file's content changes (compact JSON, at most SNAP_MAX bytes):
//   $OSA_DATA/news/hot/hot_list.json        -> KIND_HOT_STATE (whole) / KIND_HOT_DELTA (only what changed, 12/09)
//   $OSAvar/osa_news_manager/state.json     -> KIND_NEWS_STATUS
//   $OSA_DATA/news/hot/runners.json         -> KIND_RUNNERS
// and writes each new line, the moment it is written (osa_platform.h DirWatch),
// into $OSAvar/osa_monitor/realtime/<day>/: events.gxd plus the
// indexes by_time, by_ticker, by_rating, by_source and by_id .btx,
// then publishes the commit point in commit.bin (a seqlock: the
// generation is odd while it writes). The source files stay the
// raw record; nothing else ever writes these files.
//
//   osa_ingest --once                  catch up and exit
//   osa_ingest --once --now ISO        the same as of a fixed moment (replays, tests): the news gate table's
//                                      freshness, the days read and the heartbeat use it, not the wall clock
//   osa_ingest --follow                catch up, then follow (the service)
//   osa_ingest --rebuild DAY           make a day again from the source files
//   osa_ingest --compact-hot DAY       12/09: a past day again, its snapshots kept, the hot list's whole copies
//                                      turned into changes-only records (the old day kept in realtime_compacted/)
//   osa_ingest --recover               after a writer died inside a batch: today and
//                                      yesterday again, then follow on (--follow does it)
//   osa_ingest --dump DAY [--ticker T] [--rating R] [--source S]
//              [--id HEX] [--since HH:MM] [--limit N]
//                                      read through the indexes (JSONL out)
//   osa_ingest --stats DAY             counts and the commit block
//   osa_ingest --publish-archive DAY|all  publish archived day(s) to db/realtime/<day>
// A closed day (older than the gate's look-back) moves to $OSAvar/osa_monitor/archive/YYYY/MM/DD and is PUBLISHED to
// $OSA_DATA/db/realtime/<day> (install 2026-11-02n: var is processing space, db/ is backed up and DRCM mirrored;
// osa_db_paths.h PublishDir: copy, fsync, one rename, so a reader or rsync never sees half a day). Readers of a
// closed day open db/realtime/<day>, else the var archive (osa_db_paths.h RealtimeDayDir).
// Common: --data DIR (default $OSA_DATA or ~/osa_data),
//         --var DIR (default $OSAvar or DATA/var), --db DIR (default $OSAdb or DATA/db),
//         --backend datareel | sqlite (the store a day is written to, osa_db_store.h; default datareel; a followed
//         day kept by the other one is remade from the day files), --sqlite-sync full | normal, --no-sync,
//         --no-journal (DataReel: fdatasync each commit instead of the write-ahead journal),
//         --ship-log SET_ROOT (DataReel 7.3: each journal commit also goes to the gxrepl ship log of the
//         replication set at SET_ROOT, e.g. $OSAvar/osa_monitor/realtime (the realtime root), so gxrepl sends it at once; off by default).
//         --late-batch-sec N (--follow; default 900, or OSA_INGEST_LATE_BATCH_SEC; 0 = at once as before): a late
//         news line of a day other than today goes to the news gate at once, but is added to its day's database in
//         a batch every N s (11/13/2026: one commit per late line made the gxrepl copy rebuild that whole 1-2 GB
//         day's indexes about 30 times an hour). A crash loses nothing: the start reads each file on from its day's
//         records.
// ----------------------------------------------------------- //
#include <algorithm>
#include <atomic>
#include <cerrno>
#include <chrono>
#include <csignal>
#include <cstdio>
#include <cstdlib>
#include <ctime>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <map>
#include <memory>
#include <set>
#include <string>
#include <vector>
#include <thread>
#include <sstream>

#include "gxbtree.h"
#include "gxcrc32.h"
#include "gxdbase.h"
#include "gxdjrnl.h"
#include "nlohmann/json.hpp"
#include "osa_record.h"
#include "osa_gate_table.h"
#include "osa_hot_delta.h"     // 12/09/2026: the hot list's changes-only records
#include "osa_platform.h"
#include "osa_repl_copy.h"      // 11/10/2026: a gxrepl copy opened by its writer (a take over)
#include "osa_db_paths.h"
#include "osa_db_store.h"
#include "osa_db_sqlite.h"
#include "osa_realtime_repl.h"   // 11/19/2026: the gxObjRepl replication root
#include "setup_vector.h"
#include "osa_repl_dbs.h"        // 11/19/2026: realtime/trade/v1
#include "osa_bar_store.h"
#include "osa_index_keys.h"   // 11/14/2026: the index keys (shared with the gxrepl extractor)

using namespace datareel;
using json = nlohmann::json;
namespace fs = std::filesystem;
using namespace osadb;
using namespace osaidx;

static volatile sig_atomic_t g_stop = 0;
static void on_signal(int) { g_stop = 1; }

// The clock: the wall clock, or the fixed moment of --once --now ISO (a replay or test: the gate table, the days
// read and the heartbeat as of that moment). Every "now" of this program comes from here.
static int64_t g_fixed_now_us = 0;
static int64_t now_us() {
  if(g_fixed_now_us) return g_fixed_now_us;
  return std::chrono::duration_cast<std::chrono::microseconds>(
    std::chrono::system_clock::now().time_since_epoch()).count();
}

// 'YYYY-MM-DDTHH:MM:SS[.fff](Z|+00:00)' -> UTC microseconds, 0 when unreadable
static int64_t iso_us(const std::string &s) {
  if(s.size() < 19) return 0;
  struct tm t = {};
  if(sscanf(s.c_str(), "%4d-%2d-%2dT%2d:%2d:%2d", &t.tm_year, &t.tm_mon, &t.tm_mday,
            &t.tm_hour, &t.tm_min, &t.tm_sec) != 6) return 0;
  t.tm_year -= 1900; t.tm_mon -= 1;
  int64_t secs = (int64_t)osaplat::utc_mktime(&t);
  int64_t frac = 0;
  if(s.size() > 20 && s[19] == '.') {
    int64_t scale = 100000;
    for(size_t i = 20; i < s.size() && isdigit((unsigned char)s[i]) && scale; i++, scale /= 10)
      frac += (s[i] - '0') * scale;
  }
  // an explicit offset other than Z / +00:00
  size_t z = s.find_first_of("+-", 19);
  if(z != std::string::npos && z + 5 < s.size() + 1) {
    int hh = 0, mm = 0;
    if(sscanf(s.c_str() + z + 1, "%2d:%2d", &hh, &mm) == 2) {
      int64_t off = (hh * 3600 + mm * 60) * (s[z] == '+' ? 1 : -1);
      secs -= off;
    }
  }
  return secs * 1000000 + frac;
}

// A trader ledger time: 'YYYY-MM-DDTHH:MM:SS' is US Eastern local time (an explicit offset or Z is honoured)
static int64_t ledger_us(const std::string &s) {
  if(s.size() < 19) return 0;
  if(s.size() > 19 && s.find_first_of("Z+-", 19) != std::string::npos) return iso_us(s);
  struct tm t = {};
  if(sscanf(s.c_str(), "%4d-%2d-%2dT%2d:%2d:%2d", &t.tm_year, &t.tm_mon, &t.tm_mday,
            &t.tm_hour, &t.tm_min, &t.tm_sec) != 6) return 0;
  t.tm_year -= 1900; t.tm_mon -= 1; t.tm_isdst = -1;
  return (int64_t)mktime(&t) * 1000000;
}

// The US Eastern date of a UTC time (TZ=America/New_York)
static std::string et_day(int64_t us) {
  time_t t = (time_t)(us / 1000000);
  struct tm lt;
  osaplat::local_tm(t, lt);
  char buf[16];
  strftime(buf, sizeof(buf), "%Y-%m-%d", &lt);
  return buf;
}

static std::string today_et() { return et_day(now_us()); }

static std::string day_before(const std::string &day) {
  struct tm t = {};
  sscanf(day.c_str(), "%4d-%2d-%2d", &t.tm_year, &t.tm_mon, &t.tm_mday);
  t.tm_year -= 1900; t.tm_mon -= 1; t.tm_mday -= 1; t.tm_hour = 12;
  osaplat::utc_mktime(&t);
  char buf[16];
  strftime(buf, sizeof(buf), "%Y-%m-%d", &t);
  return buf;
}

static std::string day_after(const std::string &day) {
  struct tm t = {};
  sscanf(day.c_str(), "%4d-%2d-%2d", &t.tm_year, &t.tm_mon, &t.tm_mday);
  t.tm_year -= 1900; t.tm_mon -= 1; t.tm_mday += 1; t.tm_hour = 12;
  osaplat::utc_mktime(&t);
  char buf[16];
  strftime(buf, sizeof(buf), "%Y-%m-%d", &t);
  return buf;
}

// Where a day of the realtime database goes when it is archived: <osa_monitor>/archive/YYYY/MM/DD
static fs::path archive_dir(const std::string &monitor, const std::string &day) {
  return fs::path(monitor) / "archive" / day.substr(0, 4) / day.substr(5, 2) / day.substr(8, 2);
}

static uint64_t hex_id64(const std::string &id) {
  uint64_t v = 0;
  int n = 0;
  for(char c : id) {
    int d = isdigit((unsigned char)c) ? c - '0' : (c >= 'a' && c <= 'f') ? c - 'a' + 10 :
            (c >= 'A' && c <= 'F') ? c - 'A' + 10 : -1;
    if(d < 0) break;
    v = (v << 4) | (uint64_t)d;
    if(++n == 16) break;
  }
  return v;
}

// This node's id for RecordHeader.node (byte 45): $OSA_NODE_ID (1-255), else a hash of the host name (1-255), so
// a day's records say which node wrote them (realtime/ and archive/ are made on each node from the synced JSONL)
static uint8_t node_id() {
  static int id = -1;
  if(id < 0) {
    const char *env = getenv("OSA_NODE_ID");
    int v = env ? atoi(env) : 0;
    if(v < 1 || v > 255) {
      uint32_t h = 2166136261u;
      for(char c : osaplat::host_name()) { h ^= (uint8_t)c; h *= 16777619u; }
      v = 1 + (int)(h % 255);
    }
    id = v;
  }
  return (uint8_t)id;
}

// ----------------------------------------------------------- //
// One day's database: events.gxd, the indexes and commit.bin
// ----------------------------------------------------------- //
// 11/10/2026: osa_ingest --rebuild-index (below)
// 11/14/2026: what a rebuild does with a trade/losers record whose file sources.json does not list (its account or
// session key comes from that path): WAIT = exit 3, later (a gxrepl copy: sources.json arrives by its own scan), but
// only for OSA_REBUILD_UNLISTED_MAX_SEC (86400 s) per day, then as ALLOW with a WARN (sources.json can lose entries:
// an unreadable one is started again empty); ALLOW = build every other key of the record, make that one source
// key named "unlisted", WARN, and leave a marker (<realtime>/.osa_unlisted/<day>) that derived_problem reads (a take over: the primary
// is gone, so a missing entry never comes; the day opens).
enum UnlistedPolicy { UNLISTED_WAIT, UNLISTED_ALLOW };
static int rebuild_index(const std::string &dir_arg, unsigned long long stamp_lsn, UnlistedPolicy policy = UNLISTED_WAIT);
static std::string unlisted_marker(const std::string &dir) {
  fs::path p = fs::path(dir).lexically_normal();
  if(p.filename().empty()) p = p.parent_path();
  return (p.parent_path() / ".osa_unlisted" / p.filename()).string();
}

// 11/10/2026: why a gxrepl copy's derived indexes (by_*.btx, rebuilt on the copy) cannot be used, "" if they can:
// every index there, by_time holding one key per committed record, and the rebuild's stamp (derived.stamp: "gen G
// lsn L records N keys K") at the commit block's generation and at the ship log record the copy was sealed at
static std::string derived_problem(const std::string &dir) {
  osaplat::MappedFile cm;
  const CommitBlock *c = (const CommitBlock *)cm.open(dir + "/commit.bin", 4096, false);
  if(!c || c->magic != COMMIT_MAGIC) return "no commit block";
  uint64_t gen = c->generation, recs = c->records;
  for(int i = 0; i < IX_N; i++)
    if(!fs::exists(dir + "/" + INDEX_NAMES[i] + ".btx")) return std::string(INDEX_NAMES[i]) + ".btx is missing";
  {
    IxKey kt;
    gxBtree bt(kt, ORDER);
    if(bt.Open((dir + "/by_time.btx").c_str(), gxDBASE_READONLY) != gxDBASE_NO_ERROR) return "by_time.btx will not open";
    gxBtreeHeader h;
    bt.ReadBtreeHeader(h);
    bt.Close();
    if((uint64_t)h.n_keys != recs)
      return "by_time.btx holds " + std::to_string((uint64_t)h.n_keys) + " keys for " + std::to_string(recs) + " records";
  }
  std::ifstream sf(dir + "/derived.stamp");
  if(sf) {
    std::string w1, w2, w3, w4; unsigned long long g = 0, l = 0, n = 0, k = 0;
    if(!(sf >> w1 >> g >> w2 >> l >> w3 >> n >> w4 >> k)) return "a damaged derived.stamp";
    // 11/14/2026: made by other key rules: rebuilt (a stamp from before keys_version is version 1: review B1)
    {
      std::string rest;
      std::getline(sf, rest);
      unsigned kv = stamp_keys_version(rest);
      if(kv != OSA_INDEX_KEYS_VERSION)
        return "made with index keys version " + std::to_string(kv) + ", this osa_ingest makes " +
               std::to_string(OSA_INDEX_KEYS_VERSION);
    }
    if(g != gen) return "stamped at generation " + std::to_string(g) + ", the commit block is at " + std::to_string(gen);
    if(n != k) return "stamped with " + std::to_string(k) + " keys for " + std::to_string(n) + " records";
    // 11/14/2026 (seal per folder): compared with the record that last changed THIS folder, not the stream's
    // position (records of the stream's other folders, or a writer's open record, move that on)
    unsigned long long sl = osarepl::seal_changed_lsn(dir);
    if(sl && sl != l)
      return "stamped at ship log record " + std::to_string(l) + ", the folder last changed at " + std::to_string(sl);
  }
  // 11/14/2026: indexes built without the source keys of files sources.json did not list: once it lists them all,
  // the keys can be made whole (a rebuild); while it does not, the day is used as it is (the marker says so)
  {
    std::ifstream mk(unlisted_marker(dir));
    std::string w;
    std::vector<int> want;
    if(mk && mk >> w && w == "allowed") { std::string t; mk >> t; int ix; while(mk >> ix) want.push_back(ix); }
    if(!want.empty()) {
      std::set<int> listed;
      try {
        std::ifstream in((fs::path(dir).lexically_normal().parent_path() / "sources.json").string());
        json sj = json::parse(in);
        for(auto &e : sj.at("sources")) if(!e.value("path", std::string()).empty()) listed.insert(e.at("index").get<int>());
      } catch(...) {}
      bool all = true;
      for(int ix : want) if(!listed.count(ix)) all = false;
      if(all) return "built without the source keys of file(s) sources.json now lists";
    }
  }
  return "";
}

// 11/10/2026: the writer's open of a gxrepl copy (a take over): never a torn copy (exit 75 unless OSA_ACCEPT_TORN=1),
// and its derived indexes rebuilt first if they are missing or stale (a failed rebuild: exit 75 the same way)
static bool g_writer_process = false;   // --once / --follow / --recover / --rebuild: this process writes days
static bool g_in_takeover = false;      // the rebuild's own open (a verify) is not checked again
static void takeover_check(const std::string &dir) {
  if(!g_writer_process || g_in_takeover) return;
  std::string seal = osarepl::seal_of(dir);
  if(seal.empty()) return;
  osarepl::refuse_torn_copy(dir, "osa_ingest");
  std::string why = derived_problem(dir);
  if(why.empty()) return;
  std::cerr << "osa_ingest: " << dir << ": a gxrepl copy whose indexes cannot be used (" << why << "): rebuilding them\n";
  unsigned long long lsn = 0;
  lsn = osarepl::seal_changed_lsn(dir);   // 11/14/2026 (seal per folder): the folder's own last change
  g_in_takeover = true;
  int rrc = rebuild_index(dir, lsn, UNLISTED_ALLOW);   // 11/14/2026: a take over never waits for sources.json
  g_in_takeover = false;
  if(rrc == 0 && derived_problem(dir).empty()) return;
  const char *e = getenv("OSA_ACCEPT_TORN");
  if(e && strcmp(e, "1") == 0) { std::cerr << "osa_ingest: " << dir << ": WARNING: the rebuild failed, opened anyway (OSA_ACCEPT_TORN=1)\n"; return; }
  std::cerr << "osa_ingest: REFUSED: " << dir << ": a day whose derived indexes cannot be rebuilt (" << why
            << "); repair it (osa_ingest --rebuild-index DIR), or set OSA_ACCEPT_TORN=1\n";
  exit(75);
}

// 11/14/2026: whether a gxdJournal file holds a batch (committed or not) for Recover(): its 8-byte header magic is
// there (DataReel's jclear() zeroes it after a checkpoint). Read-only; false when the file is missing or short.
static bool journal_holds_a_batch(const std::string &jnl) {
  std::ifstream in(jnl, std::ios::binary);
  char m[8] = {0};
  if(!in.read(m, 8)) return false;
  return memcmp(m, "GXDWAL01", 8) == 0;
}

// 11/20/2026 (the OCA change): a day's index layout is its commit block's version (REALTIME_DAY_VERSION, osa_index_keys.h);
// 0 when there is no commit block. A day of the old layout (version 1, osadb::KeyData) is never read or written
// through the standard key: a writing process (--once / --follow / --recover / --rebuild) rebuilds its indexes from
// its events.gxd first (rebuild_index, as --rebuild-index DIR), the readers refuse it (--dump: exit 3), and its
// verify() says so (start() then makes it again from the day files).
static uint32_t day_version(const std::string &dir) {
  osaplat::MappedFile m;
  const CommitBlock *c = (const CommitBlock *)m.open(dir + "/commit.bin", 4096, false);
  return c && c->magic == COMMIT_MAGIC ? c->version : 0;
}
static bool g_in_upgrade = false;
static std::string g_sources_file;               // --sources FILE: --rebuild-index's sources.json ('' = <root>/sources.json)
static bool upgrade_day(const std::string &dir) {
  std::cerr << "osa_ingest: " << dir << ": index layout version " << day_version(dir) << ", this osa_ingest reads "
            << REALTIME_DAY_VERSION << ": rebuilding its indexes from events.gxd\n";
  std::string jnl = dir + "/news.jnl";             // committed batches into the files first (then the old indexes go)
  if(fs::exists(jnl) && journal_holds_a_batch(jnl)) { unsigned long r = 0; gxdJournal::Recover(jnl.c_str(), &r); }
  // 11/21/2026 (review prod-ops-stores LOW 4): an old writer that died inside a batch left the generation odd, and
  // rebuild_index refuses an odd day (3): the commit block follows the files first, as start() does for a sound
  // day (the files are the truth after the journal's Recover(): committed batches only). Only when every record of
  // events.gxd is whole (its header, seq order, CRC); else the day stays as it is (--rebuild DAY makes it again).
  {
    osaplat::MappedFile m;
    CommitBlock *c = (CommitBlock *)m.open(dir + "/commit.bin", 4096, true);
    if(c && c->magic == COMMIT_MAGIC && (c->generation & 1)) {
      gxDatabase db;
      bool opened = db.Open((dir + "/events.gxd").c_str(), gxDBASE_READONLY) == gxDBASE_NO_ERROR, sound = opened;
      uint64_t n = 0;
      std::string payload;
      for(FAU_t a = sound ? db.FindFirstObject() : 0; a && sound; a = db.FindNextObject(a)) {
        RecordHeader h;
        if(db.Read(&h, sizeof(h), a) != gxDBASE_NO_ERROR || h.magic != RECORD_MAGIC || h.seq != n + 1) { sound = false; break; }
        payload.resize(h.payload_len);
        if(h.payload_len && db.Read(&payload[0], h.payload_len, a + (FAU_t)sizeof(h)) != gxDBASE_NO_ERROR) { sound = false; break; }
        if((uint32_t)calcCRC32(payload.data(), (unsigned)payload.size()) != h.crc32) { sound = false; break; }
        n++;
      }
      if(opened) db.Close();
      if(sound) {
        uint64_t was = c->last_seq;
        c->records = c->last_seq = n;
        c->generation += 1;
        m.flush(4096, true);
        std::cerr << "osa_ingest: " << dir << ": left inside a batch (a writer died): commit block reset to the files' " << n
                  << " records (it said " << was << ") before the upgrade\n";
      } else {
        std::cerr << "osa_ingest: " << dir << ": left inside a batch and events.gxd is not whole: not reset\n";
      }
    }
  }
  g_in_upgrade = true;
  // UNLISTED_ALLOW, as takeover_check: a trade / losers file sources.json does not list gets the "unlisted" source
  // key and the marker (a later --rebuild-index makes its keys) instead of the day waiting up to
  // OSA_REBUILD_UNLISTED_MAX_SEC (a day long) with its writer refused (review prod-ops-stores LOW 4)
  int rc = rebuild_index(dir, 0, UNLISTED_ALLOW);
  g_in_upgrade = false;
  if(rc == 0 && day_version(dir) == REALTIME_DAY_VERSION) return true;
  std::cerr << "osa_ingest: " << dir << ": the old-layout indexes were not rebuilt (exit " << rc << "): the day is not "
            << "used until it is (osa_ingest --rebuild-index DIR, or --rebuild DAY)\n";
  return false;
}

struct DayDb : public DayStore {                // the DataReel backend (the default)
  std::unique_ptr<gxDatabase> db;
  IxKey key_type;
  std::unique_ptr<gxBtree> ix[IX_N];
  CommitBlock *commit = nullptr;
  osaplat::MappedFile commit_map;
  uint64_t seq = 0, records = 0;
  osaplat::FileSyncer syncers[1 + IX_N];   // without the journal: events.gxd and the indexes synced at each commit
  std::unique_ptr<gxdJournal> jrnl;       // the write-ahead journal (DataReel 7.2+), <day>/news.jnl
  uint64_t scanned = 0;                   // records verify() found in the files
  uint32_t layout = REALTIME_DAY_VERSION;  // 11/20/2026: the day's index layout (its commit block's version)
  inline static bool use_journal = true;  // --no-journal: the fdatasync commit instead
  // 11/19/2026: the replication root (osa_realtime_repl.h): each committed record goes there after the day's commit
  inline static osaoodb::ReplRoot *repl = nullptr;
  // 11/19/2026: realtime/trade/v1 (osa_oodb/setup_vector.h) for a trade event: true when VEC was made
  inline static std::function<bool(const RecordHeader &, const std::string &, std::vector<float> &)> trade_vec;
  std::vector<std::pair<std::string, std::string>> repl_pending;  // this batch's records: (class, encoded)
  uint64_t repl_first = 0;                // the day's first record's fingerprint (the day mark)

  ~DayDb() override { close(); }
  const char *backend() const override { return "datareel"; }

  bool open(const std::string &root, const std::string &d, bool write) override {
    day = d; dir = root + "/" + d; writer = write;
    std::error_code ec;
    // 11/10/2026: a gxrepl copy (a take over), on any open of a writing process (its read-only checks too:
    // a day that will not open is made again from its files, which must not happen to a torn copy unasked)
    if(fs::exists(dir + "/commit.bin")) takeover_check(dir);
    // 11/20/2026: an old index layout: a writing process rebuilds the indexes first; a write open of one that stays old
    // is refused (never new keys into old indexes); a read open says so (query() refuses, verify() reports)
    if(uint32_t v = fs::exists(dir + "/commit.bin") ? day_version(dir) : 0) {
      if(v != REALTIME_DAY_VERSION && g_writer_process && !g_in_upgrade) upgrade_day(dir);
      layout = day_version(dir);
      if(layout != REALTIME_DAY_VERSION && write) {
        std::cerr << "osa_ingest: " << dir << ": index layout version " << layout << ", not " << REALTIME_DAY_VERSION
                  << ": not opened for writing\n";
        return false;
      }
    }
    if(write) fs::create_directories(dir, ec);
    else if(!fs::exists(dir + "/events.gxd")) return false;
    if(write && use_journal) {         // the journal first: it replays committed batches into the files, then they open
      jrnl.reset(new gxdJournal);
      if(jrnl->Open((dir + "/news.jnl").c_str()) != gxDBASE_NO_ERROR) {
        std::cerr << "osa_ingest: " << dir << "/news.jnl will not open\n";
        jrnl.reset();
        return false;
      }
    }
    db.reset(new gxDatabase);
    std::string gxd = dir + "/events.gxd";
    gxDatabaseError err;
    if(write && !gxDatabase::Exists(gxd.c_str())) err = db->Create(gxd.c_str());
    else err = db->Open(gxd.c_str(), write ? gxDBASE_READWRITE : gxDBASE_READONLY);
    if(err != gxDBASE_NO_ERROR) {
      std::cerr << "osa_ingest: " << gxd << ": " << gxDatabaseExceptionMessage(err) << "\n";
      return false;
    }
    for(int i = 0; i < IX_N; i++) {
      ix[i].reset(new gxBtree(key_type, ORDER));
      std::string f = dir + "/" + INDEX_NAMES[i] + ".btx";
      if(write && !gxDatabase::Exists(f.c_str())) err = ix[i]->Create(f.c_str());
      else err = ix[i]->Open(f.c_str(), write ? gxDBASE_READWRITE : gxDBASE_READONLY);
      if(err != gxDBASE_NO_ERROR) {
        std::cerr << "osa_ingest: " << f << ": " << gxDatabaseExceptionMessage(err) << "\n";
        return false;
      }
    }
    if(write && jrnl) {                // every change to the files goes through the journal from here
      jrnl->Attach(db.get());
      for(int i = 0; i < IX_N; i++) jrnl->Attach(ix[i].get());
    } else if(write) {
      syncers[0].open(gxd);
      for(int i = 0; i < IX_N; i++) syncers[1 + i].open(dir + "/" + INDEX_NAMES[i] + ".btx");
    }
    commit = (CommitBlock *)commit_map.open(dir + "/commit.bin", 4096, write);
    if(!commit) return false;
    if(write) {
      if(commit->magic != COMMIT_MAGIC) {
        memset(commit, 0, sizeof(CommitBlock));
        commit->magic = COMMIT_MAGIC; commit->version = REALTIME_DAY_VERSION;   // 11/20/2026: the index layout
        strncpy(commit->day, d.c_str(), sizeof(commit->day) - 1);
        layout = REALTIME_DAY_VERSION;
      }
      seq = commit->last_seq; records = commit->records;
      torn = (commit->generation & 1) != 0;                // a writer died inside a batch
      commit->writer_pid = (int32_t)osaplat::pid();        // this writer, from the moment it has the day open
      commit->heartbeat_us = now_us();
      osarepl::forget_seal(dir);       // 11/10/2026: opened whole as its writer: live data now, not a gxrepl copy
    }
    return true;
  }

  void close() override {
    if(writer && dirty) publish();
    if(jrnl) { jrnl->Close(); jrnl.reset(); }   // a checkpoint into the files, before they close
    for(auto &i : ix) if(i) { i->Close(); i.reset(); }
    if(db) { db->Close(); db.reset(); }
    commit_map.close();
    commit = nullptr;
    for(auto &s : syncers) s.close();
  }

  // Appends one record and its keys (not yet committed)
  bool append(RecordHeader h, const std::string &payload, const Tickers &tickers, const Sources &sources) override {
    if(!dirty) {                       // the first write of a batch: busy (odd) until publish() commits it, so no
      commit->generation++;            // reader walks an index while its nodes change
      std::atomic_thread_fence(std::memory_order_seq_cst);
      dirty = true;
      if(jrnl) jrnl->Begin();          // the batch is one journal transaction
    }
    h.seq = ++seq;
    if(!h.node) h.node = node_id();
    h.payload_len = (uint32_t)payload.size();
    h.crc32 = (uint32_t)calcCRC32(payload.data(), (unsigned)payload.size());
    std::string buf((const char *)&h, sizeof(h));
    buf += payload;
    FAU_t addr = db->Alloc((__ULWORD__)buf.size());
    if(!addr || db->Write(buf.data(), (__ULWORD__)buf.size(), addr) != gxDBASE_NO_ERROR) return false;
    insert_keys(ix, h, addr, tickers, sources);
    records++;
    dirty = true;
    if(repl && repl->enabled()) {
      uint32_t dn = osart::day_number(day);
      if(dn) repl_pending.push_back(repl_object(dn, h, payload, tickers, sources));
      if(h.seq == 1) repl_first = osart::fingerprint(h, (uint64_t)now_us());
    }
    return true;
  }

  // A record as its replicated object: a trade event (kind 10) with its realtime/trade/v1 vector goes to class
  // "trades" (the vector at offset 20, each node's vector index), every other record to "records"
  static std::pair<std::string, std::string> repl_object(uint32_t dn, const RecordHeader &h, const std::string &payload,
                                                        const Tickers &t, const Sources &so) {
    std::vector<float> v;
    if(h.kind == KIND_TRADE_EVENT && trade_vec && trade_vec(h, payload, v)) return {"trades", osart::encode(dn, h, payload, t, so, &v)};
    return {"records", osart::encode(dn, h, payload, t, so)};
  }

  // After the day's commit: its records and the day mark to the replication root (one replication commit)
  void repl_send() {
    if(!repl || !repl->enabled() || repl_pending.empty()) { repl_pending.clear(); return; }
    uint32_t dn = osart::day_number(day);
    for(auto &e : repl_pending) {
      std::vector<unsigned char> b(e.second.begin(), e.second.end());
      uint32_t d2; RecordHeader h; std::string pl; Tickers t; Sources so;
      if(!osart::decode(b, d2, h, pl, t, so)) continue;
      repl->put(e.first, osart::rt_id(dn, h.seq), b.data(), (uint32_t)b.size());
    }
    repl_pending.clear();
    if(!repl_first) {                        // a day opened again: the fingerprint its last mark carried
      std::vector<unsigned char> b;
      if(repl->last_mark(dn, b) && b.size() == sizeof(osart::ReplDayMark)) {
        osart::ReplDayMark old;
        memcpy(&old, b.data(), sizeof old);
        repl_first = old.first;
      }
    }
    osart::ReplDayMark m{osart::RT_MARK_MAGIC, dn, seq, records, repl_first};
    repl->put("days", dn, &m, sizeof m);
    repl->commit();
    repl->pump();
  }

  // Tests only (OSA_INGEST_KILL_AFTER_COMMIT=N, 11/24/2026): SIGKILL right after the Nth batch's journal commit (or
  // file sync), before the commit block moves and before repl_send (the 11/23 15:41 watchdog kill in an fsync stall)
  static void kill_point() {
    static long left = []() { const char *e = getenv("OSA_INGEST_KILL_AFTER_COMMIT"); return e ? atol(e) : 0L; }();
    if(left > 0 && --left == 0) { std::cerr.flush(); kill(getpid(), SIGKILL); }
  }

  // The commit: flush the files, then move the published point (seqlock)
  void publish() override {
    db->Flush();                       // the headers too, inside the batch
    for(auto &i : ix) i->Flush();
    int64_t eof = (int64_t)db->GetEOF(), beat = now_us();
    if(jrnl) {                         // write-through journal: the batch synced in news.jnl, then written to the files
      int64_t t = now_us();            // (no file sync), so other processes read it once Commit returns
      jrnl->Commit(durable ? 1 : 0);
      sync_us += (uint64_t)(now_us() - t);
    } else if(durable) {               // no journal: the files synced before the batch counts as committed
      int64_t t = now_us();
      for(auto &s : syncers) s.sync();
      sync_us += (uint64_t)(now_us() - t);
    }
    kill_point();                      // tests only: SIGKILL here (the batch durable, its send not made)
    commits++;
    if(!(commit->generation & 1)) commit->generation++;     // odd (append already made it odd)
    std::atomic_thread_fence(std::memory_order_seq_cst);
    commit->records = records;
    commit->last_seq = seq;
    commit->gxd_eof = eof;             // the values the ship log record carries
    commit->heartbeat_us = beat;
    commit->writer_pid = (int32_t)osaplat::pid();
    std::atomic_thread_fence(std::memory_order_seq_cst);
    commit->generation++;              // even: consistent
    commit_map.flush(4096, durable);
    dirty = false;
    repl_send();                       // 11/19/2026: the committed records to the replication root
  }

  // Checks a day (read only) against what its commit block says: every record 1..last_seq there in order, whole
  // (magic, CRC), nothing past it, and every index holding exactly the keys those records make. '' when it is
  // sound, else why not. ends: for each source file index, where its last record's line ends (the resume offset).
  std::string verify(std::map<int, uint64_t> &ends) override {
    if(!commit || commit->magic != COMMIT_MAGIC) return "no commit block";
    if(commit->version != REALTIME_DAY_VERSION)       // 11/20/2026: another index layout
      return "index layout version " + std::to_string(commit->version) + ", this osa_ingest reads " +
             std::to_string(REALTIME_DAY_VERSION);
    // The files are the truth (after the journal's Recover(): committed batches only); commit.bin may be odd or one
    // batch behind (a crash between the commit and its update): start() resets it from what is found here
    uint64_t n = 0;
    uint64_t want[IX_N] = {0, 0, 0, 0, 0};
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
      n++;
      want[IX_TIME]++; want[IX_ID]++;
      want[IX_TICKER] += h.n_symbols;
      if(h.rating) want[IX_RATING]++;
      want[IX_SOURCE] += osadb::source_keys(h.kind, payload);
      uint64_t end = h.src_off + h.payload_len + 1;
      if(end > ends[h.src_file]) ends[h.src_file] = end;
    }
    scanned = n;
    for(int i = 0; i < IX_N; i++) {
      gxBtreeHeader hdr;
      if(ix[i]->ReadBtreeHeader(hdr) != gxDBASE_NO_ERROR) return std::string(INDEX_NAMES[i]) + " unreadable";
      if((uint64_t)hdr.n_keys != want[i])
        return std::string(INDEX_NAMES[i]) + " has " + std::to_string((uint64_t)hdr.n_keys) + " keys, " +
               std::to_string(want[i]) + " expected";
    }
    return "";
  }

  void beat() override { if(commit && writer) commit->heartbeat_us = now_us(); }

  size_t for_each(const std::function<void(const RecordHeader &, const std::string &)> &fn) override {
    uint64_t last = commit->last_seq;
    size_t n = 0;
    std::string payload;
    for(FAU_t a = db->FindFirstObject(); a; a = db->FindNextObject(a)) {
      RecordHeader h;
      if(db->Read(&h, sizeof(h), a) != gxDBASE_NO_ERROR || h.magic != RECORD_MAGIC || h.seq > last) continue;
      payload.resize(h.payload_len);
      if(h.payload_len && db->Read(&payload[0], h.payload_len, a + (FAU_t)sizeof(h)) != gxDBASE_NO_ERROR) continue;
      fn(h, payload);
      n++;
    }
    return n;
  }

  int query(const Query &q, std::vector<std::string> &out) override;
  void stats(std::ostream &os) override;
};

// Which backend keeps a day folder ('' when none)
static std::string day_backend(const std::string &dir) {
  if(fs::exists(dir + "/events.sqlite")) return "sqlite";
  if(fs::exists(dir + "/events.gxd")) return "datareel";
  return "";
}

static std::unique_ptr<DayStore> make_store(const std::string &backend) {
  if(backend == "sqlite") return nullptr;    // osa_prod: no SQLite backend (osa_db_sqlite.h is a stub)
  return std::unique_ptr<DayStore>(new DayDb);
}

// A day opened read only with the backend it was written with (realtime/<day>, else db/realtime/<day>, else
// archive/YYYY/MM/DD: osa_db_paths.h RealtimeDayDir)
static std::string g_db_root;                // the db root (main: --db, else <--var>/../db, else <--data>/db, else $OSAdb)
static std::string g_db_realtime;            // db/realtime ('' = derived from the realtime root)

static std::unique_ptr<DayStore> open_day(const std::string &realtime, const std::string &day) {
  std::string dir = osadb::RealtimeDayDir(realtime, day, g_db_realtime);
  if(dir.empty()) return nullptr;
  fs::path p(dir);
  std::string root = p.parent_path().string(), name = p.filename().string();
  std::string b = day_backend(dir);
  if(b.empty()) return nullptr;
  std::unique_ptr<DayStore> d = make_store(b);
  if(!d || !d->open(root, name, false)) return nullptr;
  return d;
}

// ----------------------------------------------------------- //
// The news gate table (osa_gate_table.h): per ticker the newest up
// and down item by gate rating, rebuilt from the last days' records
// at start and kept current as records come in.
// ----------------------------------------------------------- //
class GateTable {
public:
  ~GateTable() { file_.close(); }

  // news_dir: $OSA_DATA/news (its by_symbol files say which old items, stored before subjects, are about a ticker)
  // by_symbol_dir: where the by_symbol files are ('' = news_dir/by_symbol; db/news/by_symbol since install 2026-11-02n)
  bool open(const std::string &root, const std::string &news_dir = "", const std::string &by_symbol_dir = "") {
    news_dir_ = news_dir;
    by_symbol_dir_ = by_symbol_dir.empty() ? news_dir + "/by_symbol" : by_symbol_dir;
    bysym_.clear();
    hot_titles_.clear();
    hot_read_ = false;
    file_.close();                           // opened again (recover): from scratch
    map_ = nullptr;
    items_.clear(); checked_.clear(); by_ticker_.clear(); dirty_.clear(); pending_.clear();
    std::string path = root + "/news_gate.bin";
    size_ = sizeof(GateHeader) + (size_t)GATE_SLOTS * sizeof(GateSlot);
    map_ = file_.open(path, size_, true);
    if(!map_) return false;
    hdr()->generation |= 1;                  // busy while it is filled from scratch
    std::atomic_thread_fence(std::memory_order_seq_cst);
    memset(slots(), 0, (size_t)GATE_SLOTS * sizeof(GateSlot));
    GateHeader *h = hdr();
    h->magic = GATE_MAGIC; h->version = GATE_VERSION; h->slots = GATE_SLOTS; h->slot_size = sizeof(GateSlot);
    h->writer_pid = (int32_t)osaplat::pid(); h->used = 0;
    return true;
  }

  // A news item (its newest version wins)
  void on_item(const json &j) {
    uint64_t id = hex_id64(jstr(j, "id"));
    if(!id) return;
    Item &it = items_[id];
    it.event_us = iso_us(jstr(j, "time"));
    it.rating = rating_score(jstr(j, "rating").c_str());
    it.title = jstr(j, "title");
    // the store's per-symbol ratings (osa_news rating.symbol_ratings, 2026-11-11): a roundup's strong rating that
    // belongs to another company is not this ticker's (news_gate.py symbol_rating)
    it.sym_rating.clear();
    auto sr = j.find("symbol_ratings");
    if(sr != j.end() && sr->is_object())
      for(auto e = sr->begin(); e != sr->end(); ++e)
        if(e.value().is_string()) it.sym_rating[e.key()] = rating_score(e.value().get<std::string>().c_str());
    std::set<std::string> tick;
    auto sj = j.find("subjects");
    auto sy = j.find("symbols");
    if(sj != j.end() && sj->is_array()) {
      for(auto &s : *sj) if(s.is_string()) tick.insert(s.get<std::string>());
    } else if(sy != j.end() && sy->is_array()) {
      // stored before subjects: about a symbol exactly when the news gate's JSON read says so - the symbol's
      // by_symbol entry of the item has no subjects or lists it; an item its by_symbol file lacks is not seen
      for(auto &s : *sy)
        if(s.is_string() && (news_dir_.empty() || about(s.get<std::string>(), id))) tick.insert(s.get<std::string>());
    }
    for(auto &t : it.tickers) if(!tick.count(t)) { by_ticker_[t].erase(id); dirty_.insert(t); }
    it.tickers = tick;
    for(auto &t : tick) { by_ticker_[t].insert(id); dirty_.insert(t); }
  }

  // A hot list event: 'checked' (the rating after the instant check), 'requeued' (fresh from the open)
  void on_event(const json &j) {
    std::string ev = jstr(j, "event"), key = jstr(j, "key");
    uint64_t id = hex_id64(key.substr(0, key.find(':')));
    if(!id) return;
    std::string sym = jstr(j, "symbol");
    if(sym.empty() && key.find(':') != std::string::npos) sym = key.substr(key.find(':') + 1);
    for(char &c : sym) c = (char)toupper((unsigned char)c);
    int8_t after = rating_score(jstr(j, "rating_after").c_str());
    // checked per hot list entry (id, symbol): one company's checked rating is not another's (news_gate.py hot())
    if(ev == "checked" && after) checked_[{id, sym}] = after;
    else if(ev == "requeued") {
      Item &it = items_[id];
      int64_t fresh = iso_us(jstr(j, "fresh_at"));
      if(fresh > it.fresh_us) it.fresh_us = fresh;
      if(fresh > now_us()) pending_[fresh].insert(sym);     // counts from fresh_at (the 4:00:00 open), not before
      if(!it.rating) it.rating = rating_score(jstr(j, "rating").c_str());
      if(!it.event_us) it.event_us = iso_us(jstr(j, "published"));
      if(it.title.empty()) it.title = hot_title(key);     // an item older than the days read: the hot list has it
      if(after) checked_[{id, sym}] = after;
      if(!sym.empty() && !it.tickers.count(sym)) { it.tickers.insert(sym); by_ticker_[sym].insert(id); }
    } else return;
    auto it = items_.find(id);
    if(it != items_.end()) for(auto &t : it->second.tickers) dirty_.insert(t);
  }

  // Writes the changed tickers' slots (a seqlock)
  void publish() {
    if(!map_ || (dirty_.empty() && !(hdr()->generation & 1))) return;
    GateHeader *h = hdr();
    if(!(h->generation & 1)) h->generation++;
    std::atomic_thread_fence(std::memory_order_seq_cst);
    int64_t old = now_us() - (int64_t)80 * 3600 * 1000000;     // longer than any news_gate_hours (72)
    for(auto &t : dirty_) write_slot(t, old);
    dirty_.clear();
    h->heartbeat_us = now_us();
    std::atomic_thread_fence(std::memory_order_seq_cst);
    h->generation++;
    file_.flush(sizeof(GateHeader), false);
  }

  // The heartbeat; a requeued item whose fresh_at came (the open) has its tickers written again first
  void beat() {
    if(!map_) return;
    int64_t now = now_us();
    bool due = false;
    while(!pending_.empty() && pending_.begin()->first <= now) {
      for(auto &t : pending_.begin()->second) dirty_.insert(t);
      pending_.erase(pending_.begin());
      due = true;
    }
    if(due) publish();
    else hdr()->heartbeat_us = now;
  }

  // Items of the last `days` day databases, oldest first, in the order they were written
  void load(const std::string &root, int days) {
    std::string day = today_et();
    std::vector<std::string> list;
    for(int i = 0; i < days; i++) { list.insert(list.begin(), day); day = day_before(day); }
    size_t n = 0;
    for(auto &d : list) {
      std::unique_ptr<DayStore> db = open_day(root, d);
      if(!db) continue;
      db->for_each([&](const RecordHeader &h, const std::string &payload) {
        try {
          if(h.kind != KIND_NEWS_ITEM && h.kind != KIND_HOT_EVENT) return;   // snapshots and other kinds: not read
          json j = json::parse(payload);
          if(h.kind == KIND_NEWS_ITEM) on_item(j);
          else on_event(j);
          n++;
        } catch(...) {}
      });
    }
    publish();
    std::cerr << "osa_ingest: news gate table from " << n << " records of " << days << " days, "
              << hdr()->used << " tickers\n";
  }

private:
  // Is the item about the symbol per the symbol's by_symbol file (news_gate.py fresh()): read once per symbol
  bool about(const std::string &sym, uint64_t id) {
    auto it = bysym_.find(sym);
    if(it == bysym_.end()) {
      std::map<uint64_t, bool> m;
      std::string name;
      for(char c : sym) {
        char u = (char)toupper((unsigned char)c);
        name += (isalnum((unsigned char)u) || u == '.' || u == '-' || u == '^') ? u : '_';
      }
      std::ifstream in(by_symbol_dir_ + "/" + name + ".json");
      if(in) {
        try {
          json doc; in >> doc;
          std::string up = name;
          for(char &c : up) c = (char)toupper((unsigned char)c);
          for(auto &e : doc.value("items", json::array())) {
            if(!e.is_object()) continue;
            uint64_t eid = hex_id64(jstr(e, "id"));
            auto subs = e.find("subjects");
            bool yes = subs == e.end() || subs->is_null();
            if(!yes && subs->is_array())
              for(auto &x : *subs) if(x.is_string() && x.get<std::string>() == sym) { yes = true; break; }
            m[eid] = yes;
          }
        } catch(...) { m.clear(); }
      }
      it = bysym_.emplace(sym, std::move(m)).first;
    }
    auto f = it->second.find(id);
    return f != it->second.end() && f->second;
  }

  // The title of a hot list entry (its key: id:symbol), '' when unknown; hot_list.json read once per load
  std::string hot_title(const std::string &key) {
    if(!hot_read_ && !news_dir_.empty()) {
      hot_read_ = true;
      std::ifstream in(news_dir_ + "/hot/hot_list.json");
      try {
        json doc; in >> doc;
        for(auto &e : doc.value("items", json::array()))
          if(e.is_object()) hot_titles_[jstr(e, "key")] = jstr(e, "title");
      } catch(...) {}
    }
    auto f = hot_titles_.find(key);
    return f == hot_titles_.end() ? std::string() : f->second;
  }

  std::string news_dir_, by_symbol_dir_;
  std::map<std::string, std::map<uint64_t, bool>> bysym_;
  std::map<std::string, std::string> hot_titles_;
  bool hot_read_ = false;

  struct Item {
    int64_t event_us = 0, fresh_us = 0;
    int8_t rating = 0;
    std::string title;
    std::set<std::string> tickers;
    std::map<std::string, int8_t> sym_rating;
  };

  GateHeader *hdr() { return (GateHeader *)map_; }
  GateSlot *slots() { return (GateSlot *)((char *)map_ + sizeof(GateHeader)); }

  GateSlot *slot_for(const std::string &t, bool create) {
    if(t.empty() || t.size() > 15) return nullptr;
    uint32_t i = gate_hash(t.c_str());
    for(uint32_t n = 0; n < GATE_SLOTS; n++, i = (i + 1) % GATE_SLOTS) {
      GateSlot *s = &slots()[i];
      if(!s->ticker[0]) {
        if(!create) return nullptr;
        if(hdr()->used >= GATE_SLOTS * 3 / 4) return nullptr;   // keep probes short: past 75% new tickers wait
        strncpy(s->ticker, t.c_str(), sizeof(s->ticker) - 1);
        hdr()->used++;
        return s;
      }
      if(!strncmp(s->ticker, t.c_str(), sizeof(s->ticker))) return s;
    }
    return nullptr;
  }

  static void fill(GateItem &g, int64_t when, uint64_t id, int8_t r, const std::string &title) {
    memset(&g, 0, sizeof(g));
    g.event_us = when; g.id64 = id; g.rating = r;
    size_t n = std::min(title.size(), (size_t)GATE_TITLE - 1);
    while(n > 0 && n < title.size() && ((unsigned char)title[n] & 0xC0) == 0x80) n--;   // no cut UTF-8 character
    memcpy(g.title, title.data(), n);
  }

  void write_slot(const std::string &t, int64_t old) {
    int64_t now = now_us();
    auto bt = by_ticker_.find(t);
    int64_t up_t = 0, down_t = 0;
    uint64_t up_id = 0, down_id = 0;
    if(bt != by_ticker_.end()) {
      for(auto id : bt->second) {
        auto it = items_.find(id);
        if(it == items_.end()) continue;
        const Item &x = it->second;
        int64_t when = std::max(x.event_us, x.fresh_us <= now ? x.fresh_us : 0);   // not fresh before fresh_at
        int8_t r = rating_for(id, x, t);
        if(when < old) continue;
        if(r >= 2 && when > up_t) { up_t = when; up_id = id; }
        if(r <= -2 && when > down_t) { down_t = when; down_id = id; }
      }
    }
    GateSlot *s = slot_for(t, up_id || down_id);
    if(!s) return;
    auto put = [&](GateItem &g, uint64_t id, int64_t when) {
      if(!id) { memset(&g, 0, sizeof(g)); return; }
      const Item &x = items_[id];
      fill(g, when, id, rating_for(id, x, t), x.title);
    };
    put(s->up, up_id, up_t);
    put(s->down, down_id, down_t);
  }

  void *map_ = nullptr;
  size_t size_ = 0;
  osaplat::MappedFile file_;
  std::map<uint64_t, Item> items_;
  std::map<std::pair<uint64_t, std::string>, int8_t> checked_;

  // the item's gate rating for the ticker: the checked rating of its hot list entry, else its symbol_ratings entry,
  // else its rating (news_gate.py fresh())
  int8_t rating_for(uint64_t id, const Item &x, const std::string &t) const {
    auto c = checked_.find({id, t});
    if(c == checked_.end()) c = checked_.find({id, std::string()});   // an entry without a symbol: any symbol
    if(c != checked_.end()) return c->second;
    auto s = x.sym_rating.find(t);
    return s != x.sym_rating.end() ? s->second : x.rating;
  }
  std::map<std::string, std::set<uint64_t>> by_ticker_;
  std::set<std::string> dirty_;
  std::map<int64_t, std::set<std::string>> pending_;   // fresh_at still to come -> the tickers to write then
};

// ----------------------------------------------------------- //
// Sources: the files followed and how far they were read
// ----------------------------------------------------------- //
struct Source {
  std::string path;
  uint64_t inode = 0;
  uint64_t offset = 0;
  int index = 0;            // its index in sources.json (RecordHeader.src_file)
  bool sure = true;         // false: an older day's store file whose read offset comes from its day's records,
                            // found the first time the file grows (late_offset)
};

static int repl_fill_days(const std::string &root, const std::string &from, const std::string &to, osaoodb::ReplRoot &repl,
                          bool trades_only = false);
static std::map<int, std::string> source_paths(const std::string &root);

class Ingest {
public:
  Ingest(const std::string &data, const std::string &var, const std::string &backend = "datareel")
    : data_(data), var_(var), backend_(backend) {
    root_ = var + "/osa_monitor/realtime";
    state_path_ = root_ + "/sources.json";
    // The news store: db/news/store, else news/store (the migration copies it while the news manager and this
    // writer are stopped). Chosen once at start: a running writer never changes stores in the middle.
    std::string db = g_db_root.empty() ? osadb::DbRoot(data) : g_db_root;
    old_store_ = data + "/news/store";
    store_ = osadb::Pick(db + "/news/store", old_store_);
    by_symbol_ = osadb::Pick(db + "/news/by_symbol", data + "/news/by_symbol");
    db_realtime_ = g_db_realtime.empty() ? db + "/realtime" : g_db_realtime;
  }

  const std::string &store() const { return store_; }

  bool lock() {
    std::error_code ec;
    fs::create_directories(root_, ec);
    if(!osarepl::lock_waiting_for_gxrepl([&]() { return lock_.try_lock(root_ + "/ingest.lock"); }, root_ + "/ingest.lock", "osa_ingest")) {
      std::cerr << "osa_ingest: " << osarepl::lock_busy_reason(root_ + "/ingest.lock") << "\n";
      return false;
    }
    return true;
  }

  void load_state() {
    std::ifstream in(state_path_);
    if(!in) return;
    try {
      json j; in >> j;
      for(auto &s : j["sources"]) {
        Source src;
        src.path = s.value("path", ""); src.inode = s.value("inode", 0ULL); src.offset = s.value("offset", 0ULL);
        src.index = s.value("index", 0);
        // A store file followed in news/store before the migration is the same file (a byte copy) in
        // db/news/store: it keeps its index, so the records' ends still say how far it was read (no line twice)
        if(store_ != old_store_ && src.path.compare(0, old_store_.size() + 1, old_store_ + "/") == 0)
          src.path = store_ + src.path.substr(old_store_.size());
        sources_[src.path] = src;
        next_index_ = std::max(next_index_, src.index + 1);
      }
    } catch(...) { sources_.clear(); }
  }

  // sources.json: each file's index (what the records name) and, for a look, how far it was read; the resume
  // offsets themselves come from the database (start)
  void save_state(bool durable = false) {
    // review 3: never past a line still waiting in the late queue
    std::map<std::string, uint64_t> queued;
    for(auto &l : late_queue_) {
      auto it = queued.find(l.path);
      if(it == queued.end() || l.off < it->second) queued[l.path] = l.off;
    }
    auto saved_offset = [&](const Source &src) {
      auto it = queued.find(src.path);
      return it != queued.end() && it->second < src.offset ? it->second : src.offset;
    };
    json j; j["sources"] = json::array();
    for(auto &kv : sources_)
      j["sources"].push_back({{"path", kv.second.path}, {"inode", kv.second.inode}, {"offset", saved_offset(kv.second)},
                              {"index", kv.second.index}});
    std::string tmp = state_path_ + ".tmp";
    {
      std::ofstream out(tmp); out << j.dump(1) << "\n";
    }
    if(durable) osaplat::durable_replace(tmp, state_path_, root_);
    else { std::error_code ec; fs::rename(tmp, state_path_, ec); }
  }

  // The files to follow now: every store day file that can still grow, the hot events log, and today's and
  // yesterday's trader ledgers. The news store appends an item to the day it was published, up to its keep_days
  // (90) back: a late item, or a merged line with a new symbol, lands in an older day's file. A day file is closed
  // once its day is older than STORE_KEEP_DAYS (the store refuses such items and archives the day).
  std::vector<std::string> wanted() {
    std::string today = today_et(), yesterday = day_before(today);
    std::vector<std::string> out;
    for(auto &d : store_days()) if(d != today && d != yesterday) out.push_back(store_ + "/" + d + "/news.jsonl");
    for(auto &d : {yesterday, today}) out.push_back(store_ + "/" + d + "/news.jsonl");
    out.push_back(data_ + "/news/hot/events.jsonl");
    for(auto &d : {yesterday, today}) for(auto &p : ledgers(d)) out.push_back(p);
    for(auto &d : {yesterday, today}) {        // the loss review (osa_sip loss_review.py), when it was written
      std::error_code ec;
      std::string f = data_ + "/journal/losses/" + d + ".jsonl";
      if(fs::exists(f, ec)) out.push_back(f);
    }
    return out;
  }

  static const int STORE_KEEP_DAYS = 90;   // python/osa_news store.py keep_days

  // The store's open day folders (oldest first), the closed ones left out
  std::vector<std::string> store_days() {
    std::string first = today_et();
    for(int i = 1; i < STORE_KEEP_DAYS; i++) first = day_before(first);
    std::vector<std::string> out;
    std::error_code ec;
    for(auto &e : fs::directory_iterator(store_, ec)) {
      std::string d = e.path().filename().string();
      if(d.size() == 10 && d[4] == '-' && d[7] == '-' && d >= first && e.is_directory(ec) &&
         fs::exists(e.path() / "news.jsonl", ec)) out.push_back(d);
    }
    std::sort(out.begin(), out.end());
    return out;
  }

  // The oldest day the start checks and keeps open in realtime/ (GATE_DAYS back)
  std::string oldest_followed() {
    std::string d = today_et();
    for(int i = 1; i < GATE_DAYS; i++) d = day_before(d);
    return d;
  }

  bool is_store_file(const std::string &path) const {
    return path.compare(0, store_.size() + 1, store_ + "/") == 0;
  }

  // An older day's store file that grew: how far its day's database already has it (the end of its last record),
  // from realtime/<day> or the archive. A day osa_ingest never held (before it ran) is not started from a late line:
  // -1 (its lines stay out; --rebuild DAY makes the whole day).
  int64_t late_offset(const Source &src, const std::string &day) {
    std::error_code ec;
    if(!fs::exists(root_ + "/" + day, ec) && !reopen_day(day)) return -1;    // archived: back to realtime/ first
    std::string kept = day_backend(root_ + "/" + day);
    if(kept.empty()) return -1;
    auto open = days_.find(day);
    if(open != days_.end()) { open->second->close(); days_.erase(open); }
    std::unique_ptr<DayStore> d = make_store(kept);
    if(!d->open(root_, day, false)) return -1;
    std::map<int, uint64_t> ends;
    std::string why = d->verify(ends);
    d->close();
    if(!why.empty()) { std::cerr << "osa_ingest: " << day << ": " << why << ": late lines not added\n"; return -1; }
    auto e = ends.find(src.index);
    return e == ends.end() ? 0 : (int64_t)e->second;
  }

  // An archived day that gets late lines comes back to realtime/ (one rename) inside the late pass, which archives
  // and publishes it again right after (late_pass)
  // back and publishes it to db/realtime again
  bool reopen_day(const std::string &day) {
    std::error_code ec;
    if(fs::exists(root_ + "/" + day, ec)) return true;
    fs::path a = archive_dir(fs::path(root_).parent_path().string(), day);
    if(!fs::exists(a, ec)) return false;
    fs::rename(a, root_ + "/" + day, ec);
    if(ec) { std::cerr << "osa_ingest: " << day << " not reopened: " << ec.message() << "\n"; return false; }
    std::cerr << "osa_ingest: " << day << " reopened from the archive for late lines\n";
    return true;
  }

  // A day's trader ledgers: trading/<api>/<mode>/<day>.jsonl, the night ledger trading/<api>/paper/night/<day>.jsonl
  // and each dev core's cores/<name>/trading/<api>/<mode>/<day>.jsonl (those that exist)
  std::vector<std::string> ledgers(const std::string &day) {
    std::vector<std::string> out;
    std::error_code ec;
    auto modes = [&](const fs::path &trading) {
      if(!fs::is_directory(trading, ec)) return;
      for(auto &api : fs::directory_iterator(trading, ec)) {
        if(!api.is_directory(ec)) continue;
        for(const char *m : {"paper", "live", "dry_run", "virtual"}) {
          fs::path f = api.path() / m / (day + ".jsonl");
          if(fs::exists(f, ec)) out.push_back(f.string());
        }
        fs::path night = api.path() / "paper" / "night" / (day + ".jsonl");
        if(fs::exists(night, ec)) out.push_back(night.string());
      }
    };
    modes(fs::path(data_) / "trading");
    if(fs::is_directory(data_ + "/cores", ec))
      for(auto &c : fs::directory_iterator(data_ + "/cores", ec)) if(c.is_directory(ec)) modes(c.path() / "trading");
    return out;
  }

  // The account a ledger belongs to (its by_source key, at most 16 bytes): paper, live, paper-night, core:<name>
  // (another broker API than webull: <api>:<mode>)
  std::string account(const std::string &path) const { return ledger_account(path); }


  static bool is_ledger(const std::string &path) { return path.find("/trading/") != std::string::npos; }
  static bool is_loss(const std::string &path) { return path.find("/journal/losses/") != std::string::npos; }

  // Reads what is new in one source; returns the records written
  size_t read_source(const std::string &path, const std::set<std::string> &only_days = {}) {
    return read_from(source(path), only_days);
  }

  size_t read_from(Source &src, const std::set<std::string> &only_days = {}) {
    const std::string &path = src.path;
    std::error_code ec;
    uint64_t size = (uint64_t)fs::file_size(path, ec);
    if(ec) return 0;
    uint64_t id = osaplat::file_id(path);
    if(!src.sure) {                           // an older day's file: unchanged since the start, or read on from its records
      if(src.inode == id && size == src.offset) return 0;
      std::string day = fs::path(path).parent_path().filename().string();
      if(!late_pass_ && !fs::exists(root_ + "/" + day, ec)) {   // archived: noted; tonight's late pass adds the lines
        late_days_.insert(day);
        return 0;
      }
      int64_t at = late_offset(src, day);
      if(at < 0) { src.inode = id; src.offset = size; return 0; }   // no such day here: its lines stay out
      src.offset = (uint64_t)at; src.inode = id; src.sure = true;
    }
    if(src.inode != id || size < src.offset) { src.inode = id; src.offset = 0; }
    if(size == src.offset) return 0;
    std::ifstream in(path, std::ios::binary);
    in.seekg((std::streamoff)src.offset);
    std::string line;
    size_t n = 0;
    uint64_t pos = src.offset;
    bool news = path.compare(0, store_.size() + 1, store_ + "/") == 0 || path.find("/news/store/") != std::string::npos;
    bool ledger = is_ledger(path), loss = is_loss(path);
    std::string store_day = news ? fs::path(path).parent_path().filename().string()
                                 : (ledger || loss) ? fs::path(path).stem().string() : "";
    std::string acct = ledger ? account(path) : "";
    while(std::getline(in, line)) {
      if(in.eof()) break;                     // a line without its newline yet: read it next time
      uint64_t here = pos;
      pos += line.size() + 1;
      if(line.empty()) continue;
      json j;
      try { j = json::parse(line); } catch(...) { continue; }
      if(!j.is_object()) continue;
      if(news && defer_late(store_day)) {       // 11/13/2026: a late line: the gate now, its day's database later
        if(gate_on_ && store_day >= oldest_followed()) { gate_.on_item(j); gate_dirty_ = true; }   // published at once (review 1)
        late_queue_.push_back({path, here, store_day, line});
        late_bytes_ += line.size();
        if(late_bytes_ >= late_max_bytes()) break;   // review 4: the rest of the file is read after the batch
        continue;
      }
      n += news ? news_item(j, line, src, here, store_day)
                : ledger ? trade_event(j, line, src, here, store_day, acct)
                : loss ? loss_review(j, line, src, here, store_day)
                       : hot_event(j, line, src, here, only_days);
    }
    src.offset = pos;
    return n;
  }

  size_t news_item(const json &j, const std::string &line, const Source &src, uint64_t off, const std::string &day,
                   bool feed_gate = true) {
    RecordHeader h;
    memset(&h, 0, sizeof(h));
    h.magic = RECORD_MAGIC; h.version = SCHEMA_VERSION; h.kind = KIND_NEWS_ITEM;
    h.event_us = iso_us(jstr(j, "time"));
    h.seen_us = iso_us(jstr(j, "fetched"));
    if(!h.seen_us) h.seen_us = now_us();
    h.src_off = off; h.src_file = (uint16_t)src.index;
    h.rating = rating_score(jstr(j, "rating").c_str());
    std::string kind = jstr(j, "kind");
    if(kind == "halt") h.flags |= FLAG_HALT;
    if(kind == "filing") h.flags |= FLAG_FILING;
    std::set<std::string> subjects;
    auto sj = j.find("subjects");
    if(sj != j.end() && sj->is_array()) {
      h.flags |= FLAG_HAS_SUBJECTS;
      for(auto &s : *sj) if(s.is_string()) subjects.insert(s.get<std::string>());
    }
    std::vector<std::pair<std::string, int>> tickers;
    auto sy = j.find("symbols");
    if(sy != j.end() && sy->is_array())
    {
      std::set<std::string> seen;                            // a ticker once (a duplicate makes no second key)
      for(auto &s : *sy)
        if(s.is_string() && tickers.size() < 255 && key_ticker(s.get<std::string>()) &&
           seen.insert(s.get<std::string>()).second)                                        // n_symbols: the keys
          tickers.push_back({s.get<std::string>(), subjects.count(s.get<std::string>()) ? 1 : 0});
    }
    h.n_symbols = (uint8_t)tickers.size();
    h.id64 = hex_id64(jstr(j, "id"));
    std::vector<std::string> apis;
    auto ap = j.find("apis");
    if(ap != j.end() && ap->is_array())
      for(auto &a : *ap)
        if(a.is_string() && std::find(apis.begin(), apis.end(), a.get<std::string>()) == apis.end())
          apis.push_back(a.get<std::string>());
    if(apis.empty() && !jstr(j, "api").empty()) apis.push_back(jstr(j, "api"));
    DayStore *db = day_db(day);
    if(!db || !db->append(h, line, tickers, apis)) return 0;
    if(feed_gate && gate_on_ && day >= oldest_followed()) gate_.on_item(j);   // a late line of an older day: past the gate
    return 1;
  }

  size_t hot_event(const json &j, const std::string &line, const Source &src, uint64_t off,
                   const std::set<std::string> &only_days) {
    std::string ev = jstr(j, "event");
    const char *when_key = ev == "hot" ? "seen" : ev == "checked" ? "checked" : ev == "ordered" ? "ordered" :
                           ev == "requeued" ? "fresh_at" : "seen";
    int64_t when = iso_us(jstr(j, when_key));
    if(!when) when = now_us();
    std::string day = et_day(when);
    if(!only_days.empty() && !only_days.count(day)) return 0;
    RecordHeader h;
    memset(&h, 0, sizeof(h));
    h.magic = RECORD_MAGIC; h.version = SCHEMA_VERSION;
    h.kind = ev == "hot" ? KIND_HOT_ENTRY : KIND_HOT_EVENT;
    h.event_us = ev == "hot" ? iso_us(jstr(j, "published")) : when;
    if(!h.event_us) h.event_us = when;
    h.seen_us = when;
    h.src_off = off; h.src_file = (uint16_t)src.index;
    std::string r = jstr(j, "rating_after");
    h.rating = rating_score((r.empty() ? jstr(j, "rating") : r).c_str());
    h.flags = FLAG_HOT | (j.contains("fresh_at") ? FLAG_QUEUED : 0);
    std::string key = jstr(j, "key");
    h.id64 = hex_id64(key.substr(0, key.find(':')));
    std::string sym = jstr(j, "symbol");
    std::vector<std::pair<std::string, int>> tickers;
    if(!sym.empty() && key_ticker(sym)) tickers.push_back({sym, 1});
    h.n_symbols = (uint8_t)tickers.size();
    DayStore *db = day_db(day);
    if(!db || !db->append(h, line, tickers, {"hot:" + (ev.empty() ? std::string("event") : ev)})) return 0;
    if(gate_on_) gate_.on_event(j);
    return 1;
  }

  // A trader ledger line into its file's day (the ledger's day, as the trader names it): the account and the event
  // as by_source keys, its ticker(s) as by_ticker keys, the order's client id hashed as its id
  size_t trade_event(const json &j, const std::string &line, const Source &src, uint64_t off, const std::string &day,
                     const std::string &acct) {
    std::string ev = jstr(j, "event");
    // Webull order book data is non-display (Level 2 terms): the old depth lines (before 11/04) are never copied,
    // and an old entry line's shadow is copied without the book / quote fields (python broker/depth.py scrub_record)
    if(ev == "depth_sample" || ev == "depth_wall") return 0;
    std::string scrubbed;
    auto sh = j.find("shadow");
    if(sh != j.end() && sh->is_object()) {
      static const char *keys[] = {
        "spread_pct", "spread_trend", "top_of_book_imbalance", "spread_wide", "spread_widening", "tob_ask_heavy",
        "depth_levels", "ask_wall", "ask_wall_price", "ask_wall_x", "bid_stack_depth", "depth_liquidity_shares",
        "thin_stop_liquidity", "wall_absorbed", "wall_pulled", "spoof_suspect_ask", "spoof_suspect_bid",
        "pulled_walls_10m", "wall_cancel_ratio", "book_reliability", "book_unreliable" };
      static const char *tape[] = { "tape_avg_size", "tape_odd_lot_share", "tape_prints_per_min", "tape_burst",
                                    "tape_odd_lot_heavy", "tape_source" };
      json c = *sh;
      size_t n = 0;
      for(const char *k : keys) n += c.erase(k);
      if(jstr(c, "tape_source") != "alpaca") for(const char *k : tape) n += c.erase(k);
      if(n) { json copy = j; copy["shadow"] = c; scrubbed = copy.dump(); }
    }
    const std::string &text = scrubbed.empty() ? line : scrubbed;
    RecordHeader h;
    memset(&h, 0, sizeof(h));
    h.magic = RECORD_MAGIC; h.version = SCHEMA_VERSION; h.kind = KIND_TRADE_EVENT;
    h.event_us = ledger_us(jstr(j, "time"));
    h.seen_us = now_us();
    if(!h.event_us) h.event_us = h.seen_us;
    h.src_off = off; h.src_file = (uint16_t)src.index;
    std::set<std::string> seen;
    std::vector<std::pair<std::string, int>> tickers;
    auto add = [&](const std::string &t) {
      if(!t.empty() && tickers.size() < 255 && key_ticker(t) && seen.insert(t).second) tickers.push_back({t, 1});
    };
    add(jstr(j, "ticker"));
    auto in = j.find("intent");
    if(in != j.end() && in->is_object()) add(jstr(*in, "ticker"));
    auto sold = j.find("sold");                // flattened: ["CYPH 610", ...]
    if(sold != j.end() && sold->is_array())
      for(auto &x : *sold) if(x.is_string()) add(x.get<std::string>().substr(0, x.get<std::string>().find(' ')));
    h.n_symbols = (uint8_t)tickers.size();
    std::string coid = jstr(j, "client_order_id");
    if(coid.empty() && in != j.end() && in->is_object()) coid = jstr(*in, "client_order_id");
    h.id64 = coid.empty() ? 0 : fnv(coid);
    DayStore *db = day_db(day);
    if(!db || !db->append(h, text, tickers, {acct, ("ev:" + ev).substr(0, 16)})) return 0;
    return 1;
  }

  // A loss review line (one losing round trip; a later line of its id is its newer version) into its day: the
  // ticker as the by_ticker key, loss:<account> as the by_source key, the id hashed as the record id, the event
  // time the last exit's
  size_t loss_review(const json &j, const std::string &line, const Source &src, uint64_t off, const std::string &day) {
    RecordHeader h;
    memset(&h, 0, sizeof(h));
    h.magic = RECORD_MAGIC; h.version = SCHEMA_VERSION; h.kind = KIND_LOSS_REVIEW;
    std::string when;
    auto ex = j.find("exits");
    if(ex != j.end() && ex->is_array() && !ex->empty() && ex->back().is_object()) when = jstr(ex->back(), "time");
    h.event_us = ledger_us(when);
    h.seen_us = now_us();
    if(!h.event_us) h.event_us = h.seen_us;
    h.src_off = off; h.src_file = (uint16_t)src.index;
    std::vector<std::pair<std::string, int>> tickers;
    std::string tk = jstr(j, "ticker");
    if(!tk.empty() && key_ticker(tk)) tickers.push_back({tk, 1});
    h.n_symbols = (uint8_t)tickers.size();
    std::string id = jstr(j, "id");
    h.id64 = id.empty() ? 0 : fnv(id);
    DayStore *db = day_db(day);
    if(!db || !db->append(h, line, tickers, {("loss:" + jstr(j, "account")).substr(0, 16)})) return 0;
    return 1;
  }

  // 11/13/2026: the late lines (news of a day other than today, while following) wait here for the batch commit
  struct LateLine { std::string path; uint64_t off; std::string day; std::string line; };
  std::vector<LateLine> late_queue_;
  bool following_ = false;
  int64_t late_flushed_us_ = 0;
  static int late_batch_sec() {
    if(late_batch_set_ >= 0) return late_batch_set_;
    const char *e = getenv("OSA_INGEST_LATE_BATCH_SEC");
    return e && *e ? std::max(0, atoi(e)) : 900;
  }
  static int late_batch_set_;
  static const size_t LATE_QUEUE_MAX = 20000;   // a flood of late lines is committed at once, not held

  // review 3: only a followed day (inside the gate's look-back) waits for the batch; an older day's line (it reopens
  // an archived day) goes in at once, as before
  bool defer_late(const std::string &day) {
    return following_ && !late_pass_ && late_batch_sec() > 0 && day != today_et() && day >= oldest_followed();
  }
  bool gate_dirty_ = false;                // review 1: the gate took a deferred line: published this round
  size_t late_bytes_ = 0;
  // review 4: the queue is committed at once past this many bytes (OSA_INGEST_LATE_MAX_BYTES, default 64 MB)
  static size_t late_max_bytes() {
    const char *e = getenv("OSA_INGEST_LATE_MAX_BYTES");
    return e && *e ? (size_t)std::max(1LL, atoll(e)) : (size_t)64 * 1024 * 1024;
  }
  // review 3: save_state never saves a source's offset past a line still waiting in the queue (a kill -9 then a
  // restart that no longer follows the day reads it again from there)

  // The batch: every queued late line added to its day (in the order read), each day committed once
  size_t flush_late() {
    if(late_queue_.empty()) { late_flushed_us_ = now_us(); return 0; }
    size_t n = 0;
    std::set<std::string> days;
    std::vector<LateLine> q;
    q.swap(late_queue_);
    late_bytes_ = 0;
    // review 2: day by day (each day's lines in the order read): with 3 day databases open at most, read order
    // would close and commit a day at every switch
    std::stable_sort(q.begin(), q.end(), [](const LateLine &a, const LateLine &b) { return a.day < b.day; });
    for(auto &l : q) {
      json j;
      try { j = json::parse(l.line); } catch(...) { continue; }
      size_t k = news_item(j, l.line, source(l.path), l.off, l.day, false);   // the gate had it when it was read
      n += k;
      if(k) days.insert(l.day);
    }
    publish_all();
    save_state();
    late_flushed_us_ = now_us();
    std::cerr << "osa_ingest: late batch: " << n << " line(s) into " << days.size() << " day(s)\n";
    return n;
  }

  DayStore *day_db(const std::string &day) {
    auto it = days_.find(day);
    if(it != days_.end()) return it->second.get();
    if(days_.size() >= 3) {                    // keep the latest three days open
      days_.begin()->second->close();
      days_.erase(days_.begin());
    }
    if(day < oldest_followed()) reopen_day(day);   // a late line for an archived day
    std::string kept = day_backend(root_ + "/" + day);
    if(!kept.empty() && kept != backend_) {   // kept by the other backend (start() remakes the followed days)
      std::cerr << "osa_ingest: " << day << " is kept by the " << kept << " backend, not " << backend_ << "\n";
      return nullptr;
    }
    std::unique_ptr<DayStore> db = make_store(backend_);
    if(!db->open(root_, day, true)) return nullptr;
    if(db->torn) {                          // start() made every followed day sound: only a day nobody checked
      std::cerr << "osa_ingest: " << day << " was left inside a batch (a writer died): run osa_ingest --recover\n";
      torn_ = true;
      return nullptr;
    }
    DayStore *p = db.get();
    days_[day] = std::move(db);
    return p;
  }

  void publish_all() {
    for(auto &kv : days_) if(kv.second->dirty) kv.second->publish();
    if(gate_on_) gate_.publish();
  }

  void beat_all() {
    for(auto &kv : days_) kv.second->beat();
    if(gate_on_) gate_.beat();
  }

  // Start: every day of the gate's look-back (GATE_DAYS) checked against its commit block (verify); a day that is
  // not sound - a writer died inside a batch, a crash lost what the disk had not written, a bad record or index - is
  // made again from its day files, and so is a missing older day (a first start, a node that was down). Then each
  // followed file is read on from where its last record in the database ends, so nothing the database lost is
  // skipped and nothing it has is written twice: the database, not sources.json, says how far each file was read.
  void start() {
    for(auto it = days_.begin(); it != days_.end();) { it->second->close(); it = days_.erase(it); }
    std::map<int, uint64_t> ends;
    std::string day = today_et();
    for(int i = 0; i < GATE_DAYS; i++, day = day_before(day)) {
      std::string kept = day_backend(root_ + "/" + day);
      std::string jnl = root_ + "/" + day + "/news.jnl";
      // 11/14/2026: a journal holding a batch (its header magic is there; a clean checkpoint zeroes it) is replayed
      // only through the day's own write open: the journal's Open() recovers, then EnableShipLog() writes the
      // stream's open record, so a gxrepl copy verifies the day (the recovered pages have no ship log record: a
      // writer killed between its journal commit and its ship log append). A bare gxdJournal::Recover() here put
      // those pages into the files with no record at all, and an older day not opened again kept its copy stale.
      if(fs::exists(jnl) && journal_holds_a_batch(jnl)) {
        unsigned long replayed = 0;
        bool via_open = false;
        if(backend_ == "datareel" && (kept.empty() || kept == "datareel") && DayDb::use_journal) {
          DayDb w;
          if(w.open(root_, day, true)) {
            replayed = w.jrnl ? w.jrnl->Recovered() : 0;
            via_open = true;
          }
          w.close();
        }
        if(!via_open) {                     // no write open (another backend, --no-journal, a failed open): as before
          gxdJournal::Recover(jnl.c_str(), &replayed);
        }
        if(replayed)
          std::cerr << "osa_ingest: " << day << ": the journal replayed " << replayed << " committed batch(es)"
                    << (via_open ? " (through the day's ship log open)" : "") << "\n";
      }
      std::string why;
      if(!kept.empty()) {
        if(kept != backend_) why = "kept by the " + kept + " backend (now " + backend_ + ")";
        else {
          std::unique_ptr<DayStore> d = make_store(kept);
          why = d->open(root_, day, false) ? d->verify(ends) : "will not open";
          DayDb *dd = dynamic_cast<DayDb *>(d.get());
          if(why.empty() && dd && ((dd->commit->generation & 1) || dd->commit->last_seq != dd->scanned ||
                                   dd->commit->records != dd->scanned)) {
            uint64_t n = dd->scanned, was = dd->commit->last_seq;
            bool odd = dd->commit->generation & 1;
            d->close();
            osaplat::MappedFile m;            // the commit block follows the (sound) files
            if(CommitBlock *c = (CommitBlock *)m.open(root_ + "/" + day + "/commit.bin", 4096, true)) {
              c->records = c->last_seq = n;
              c->generation += c->generation & 1;
              m.flush(4096, true);
            }
            std::cerr << "osa_ingest: " << day << ": commit block reset to the files' " << n << " records (it said "
                      << was << (odd ? ", left inside a batch" : "") << "): recovered, no rebuild\n";
          }
        }
        if(why.empty()) continue;
        std::cerr << "osa_ingest: " << day << ": " << why << ": made again from the day files\n";
      } else if(i < 2 || !fs::exists(store_ + "/" + day + "/news.jsonl")) {
        continue;                           // today / yesterday: the catch-up makes them
      }
      rebuild(day);
      std::unique_ptr<DayStore> d = make_store(backend_);   // the remade day's ends
      if(d->open(root_, day, false)) {
        std::string again = d->verify(ends);
        if(!again.empty()) std::cerr << "osa_ingest: " << day << " still not sound after a rebuild: " << again << "\n";
      }
    }
    // 11/14/2026 (review H0): a source index the open days' records name is never handed to a new file, even when
    // sources.json lacks it (a copy's sources.json lagging at a take over, or one started again empty): two files
    // under one index would mix their resume offsets and their keys
    for(auto &e : ends) next_index_ = std::max(next_index_, e.first + 1);
    for(auto &kv : sources_) {
      auto e = ends.find(kv.second.index);
      kv.second.sure = true;
      if(e == ends.end() && is_store_file(kv.second.path) &&
         fs::path(kv.second.path).parent_path().filename().string() < oldest_followed()) {
        // an older day: sources.json's size and file id say only whether the file grew; when it did, its day's
        // records say how far it was read (late_offset), so a stale sources.json adds nothing twice
        kv.second.sure = false;
        continue;
      }
      kv.second.offset = e == ends.end() ? 0 : e->second;
      std::error_code ec;
      uint64_t size = (uint64_t)fs::file_size(kv.second.path, ec);
      kv.second.inode = ec ? 0 : osaplat::file_id(kv.second.path);
      if(kv.second.inode && size < kv.second.offset) kv.second.offset = 0;   // replaced: from its start
    }
    torn_ = false;
    repl_catch_up();
  }

  // 11/24/2026: a writer killed between a batch's journal commit and its send (repl_send) left records durable here
  // that were never spooled (11/02; 11/23 15:41, the news manager's SIGKILL during an XFS fsync stall): the standby's
  // apply then waits past the gap for good. After the journal replay and the commit block reset above, each gated
  // day's records past the root's last day mark are sent, then a day mark that keeps the old mark's first-record
  // fingerprint (the standby must not take the day as made again); a day with records and no mark at all is sent
  // whole (repl_fill_days). Only committed records are sent (never ahead of the journal commit: a batch the primary
  // rolls back is never shipped); one sent twice (the mark file lagging its spool commit) is the same by crc there.
  void repl_catch_up() {
    if(!DayDb::repl || !DayDb::repl->enabled()) return;
    osaoodb::ReplRoot &r = *DayDb::repl;
    std::map<int, std::string> paths;
    bool have_paths = false;
    std::string day = today_et();
    for(int i = 0; i < GATE_DAYS && !g_stop; i++, day = day_before(day)) {
      uint32_t dn = osart::day_number(day);
      std::unique_ptr<DayStore> st = dn ? open_day(root_, day) : nullptr;
      DayDb *dd = st ? dynamic_cast<DayDb *>(st.get()) : nullptr;
      if(!dd || !dd->commit || !dd->commit->last_seq) continue;
      uint64_t last = dd->commit->last_seq, recs = dd->commit->records;
      std::vector<unsigned char> b;
      if(!r.last_mark(dn, b) || b.size() != sizeof(osart::ReplDayMark)) {
        st.reset();
        std::ostringstream log;
        std::streambuf *old = std::cout.rdbuf(log.rdbuf());
        int rc = repl_fill_days(root_, day, day, r);
        std::cout.rdbuf(old);
        std::cerr << "osa_ingest: " << day << ": " << last << " records and no day mark in the replication root: sent "
                  << "whole (rc " << rc << "): " << log.str();
        continue;
      }
      osart::ReplDayMark mk;
      memcpy(&mk, b.data(), sizeof mk);
      if(last <= mk.last_seq) continue;
      if(!have_paths) { paths = source_paths(root_); have_paths = true; }
      size_t k = 0, unknown = 0;
      st->for_each([&](const RecordHeader &h, const std::string &payload) {
        if(h.seq <= mk.last_seq) return;
        Tickers t; Sources so;
        auto p = paths.find(h.src_file);
        if(!record_keys(h, payload, p == paths.end() ? std::string() : p->second, t, so)) { unknown++; return; }
        auto ob = DayDb::repl_object(dn, h, payload, t, so);
        r.put(ob.first, osart::rt_id(dn, h.seq), ob.second.data(), (uint32_t)ob.second.size());
        if(++k % 2000 == 0) r.commit();
      });
      osart::ReplDayMark m{osart::RT_MARK_MAGIC, dn, last, recs, mk.first};
      r.put("days", dn, &m, sizeof m);
      bool ok = r.commit();
      r.pump();
      std::cerr << "osa_ingest: " << day << ": records " << mk.last_seq + 1 << ".." << last << " were committed but never "
                << "sent (a writer killed after its commit): " << k << " sent now" << (ok ? "" : " (spool write failed)")
                << (unknown ? ", " + std::to_string(unknown) + " of a kind without keys" : std::string()) << "\n";
    }
  }

  // The news gate table: filled from the last GATE_DAYS days' records, then kept current
  void start_gate() {
    if(!gate_.open(root_, data_ + "/news", by_symbol_)) { std::cerr << "osa_ingest: news_gate.bin not opened: no gate table\n"; return; }
    gate_.load(root_, GATE_DAYS);
    gate_on_ = true;
  }

  // The snapshots (hot list, news manager status, runners): a file whose content changed since the day's last
  // snapshot of its kind is written whole into today's day database (event time = the file's time)
  // The news manager's status rewrites state.json about once a second with its timings and counters (VOLATILE):
  // those alone give a snapshot at most every STATUS_EVERY_US (by the file's time); any other change at once.
  struct Snap {
    std::string path; uint16_t kind; const char *tag; int64_t every_us = 0; int64_t min_gap_us = 0;
    int64_t mtime = -1, written_mtime = 0; uint64_t hash = 0, stable = 0; bool big = false;
  };
  static const size_t SNAP_MAX = 4u << 20;
  static const int64_t STATUS_EVERY_US = 60LL * 1000000;
  // 12/08: the hot list grew to 2.5 MB (1,100 items) and changed every few seconds: 13 GB of snapshots in a day (the
  // cockpit took minutes to start). One snapshot a minute at most (OSA_INGEST_HOT_GAP_SEC, 0 = every change); the
  // file is always the live copy. 12/09: one a minute was still ~160 MB an hour as whole copies (about 4 GB a trading
  // day, against ~150 MB for a whole day before the hot list grew): the changes-only records below.
  static int64_t hot_gap_us() {
    const char *e = std::getenv("OSA_INGEST_HOT_GAP_SEC");
    long long s = e && *e ? std::atoll(e) : 60;
    return s > 0 ? s * 1000000LL : 0;
  }
  // 12/09: between whole copies of the hot list only what changed is written (KIND_HOT_DELTA, osa_hot_delta.h): a whole
  // copy at the day's first write, after a restart, and at most every OSA_INGEST_HOT_FULL_SEC (default 1800 s; 0 = never
  // a delta); about 8 MB an hour in place of ~160 MB, so the hot list is written once a minute again
  static int64_t hot_full_us() {
    const char *e = std::getenv("OSA_INGEST_HOT_FULL_SEC");
    long long s = e && *e ? std::atoll(e) : 1800;
    return s > 0 ? s * 1000000LL : 0;
  }

  static bool volatile_key(const std::string &k) {
    static const std::set<std::string> keys = {
      "now", "last_start", "last_end", "last_success", "last_duration", "next_due", "running", "running_since",
      "checked", "lag_sec", "last_message", "messages", "items", "new", "polls_today", "items_today", "new_today",
      "last_items", "last_merged", "last_new", "last_requests", "last_partial_errors", "last_write", "today_items",
      "connects", "errors_today", "last_error_time", "day", "named"};      // counters and per-poll dates too
                                                                      // (failures and last_error stay: real changes)
    return keys.count(k) > 0;
  }

  // The document without its volatile fields (any depth), for the "did anything that matters change" hash
  static json stable_part(const json &j) {
    if(j.is_object()) {
      json out = json::object();
      for(auto it = j.begin(); it != j.end(); ++it) if(!volatile_key(it.key())) out[it.key()] = stable_part(it.value());
      return out;
    }
    if(j.is_array()) {
      json out = json::array();
      for(auto &x : j) out.push_back(stable_part(x));
      return out;
    }
    return j;
  }

  std::vector<Snap> &snaps() {
    if(snaps_.empty())
      snaps_ = {{data_ + "/news/hot/hot_list.json", KIND_HOT_STATE, "snapshot:hot_list", 0, hot_gap_us()},
                {var_ + "/osa_news_manager/state.json", KIND_NEWS_STATUS, "snapshot:news_status", STATUS_EVERY_US},
                {data_ + "/news/hot/runners.json", KIND_RUNNERS, "snapshot:runners"},
                {data_ + "/screeners/sip/validation/sip_session_scores.json", KIND_PICK_REPLAY, "snapshot:replay"},
                {data_ + "/screeners/sip/gainers/alpaca_gainers.json", KIND_SCAN_GAINERS, "snapshot:gainers"},
                {data_ + "/screeners/sip/losers/alpaca_losers_pre.json", KIND_SCAN_LOSERS, "losers:pre"},
                {data_ + "/screeners/sip/losers/alpaca_losers_regular.json", KIND_SCAN_LOSERS, "losers:regular"},
                {data_ + "/screeners/sip/losers/alpaca_losers_post.json", KIND_SCAN_LOSERS, "losers:post"},
                {data_ + "/screeners/sip/losers/alpaca_losers_overnight.json", KIND_SCAN_LOSERS, "losers:overnight"}};
    return snaps_;
  }

  static uint64_t fnv(const std::string &s) {
    uint64_t h = 1469598103934665603ULL;
    for(unsigned char c : s) { h ^= c; h *= 1099511628211ULL; }
    return h;
  }

  // 12/09: the last snapshot of each kind is kept in realtime/snap_state.json ({"day", "snaps": {tag: state}}), written
  // after every snapshot, so a start reads one small file instead of the whole day database. On 12/08 18:39 the old
  // full scan read a 27.6 GB day (93 GB of reads in 5 minutes) and froze the workstation.
  std::string snap_state_path() const { return root_ + "/snap_state.json"; }

  void save_snap_state(const std::string &day) {
    json j; j["day"] = day; j["snaps"] = json::object();
    for(Snap &s : snaps())
      j["snaps"][s.tag] = {{"hash", s.hash}, {"stable", s.stable}, {"written_mtime", s.written_mtime}};
    std::string tmp = snap_state_path() + ".tmp";
    {
      std::ofstream out(tmp);
      out << j.dump() << "\n";
      if(!out) return;
    }
    std::error_code ec;
    fs::rename(tmp, snap_state_path(), ec);
  }

  // today's snapshot state from snap_state.json; false when the file is missing, unreadable or of another day
  bool load_snap_state(const std::string &day) {
    std::ifstream in(snap_state_path());
    if(!in) return false;
    json j = json::parse(in, nullptr, false);
    if(j.is_discarded() || !j.is_object() || j.value("day", std::string()) != day || !j.contains("snaps") || !j["snaps"].is_object()) return false;
    const json &m = j["snaps"];
    for(Snap &s : snaps()) {
      auto it = m.find(s.tag);
      if(it == m.end() || !it->is_object()) continue;
      s.hash = it->value("hash", (uint64_t)0);
      s.stable = it->value("stable", (uint64_t)0);
      s.written_mtime = it->value("written_mtime", (int64_t)0);
    }
    return true;
  }

  // the largest day database the start still scans when snap_state.json can't be used (OSA_INGEST_SEED_SCAN_MAX_MB,
  // default 256 MB; 0 or less: never); a bigger day is not scanned: at most one repeated snapshot of each kind instead of a long read
  static uint64_t seed_scan_max_bytes() {
    const char *e = std::getenv("OSA_INGEST_SEED_SCAN_MAX_MB");
    long long mb = e && *e ? std::atoll(e) : 256;
    return mb > 0 ? (uint64_t)mb << 20 : 0;
  }
  static uint64_t dir_bytes(const std::string &dir) {
    std::error_code ec;
    uint64_t n = 0;
    for(auto it = fs::directory_iterator(dir, ec); !ec && it != fs::directory_iterator(); it.increment(ec)) {
      std::error_code e2;
      if(it->is_regular_file(e2)) { uint64_t z = (uint64_t)it->file_size(e2); if(!e2) n += z; }
    }
    return n;
  }

  // The last snapshot of each kind already in today's database (after a restart nothing is written twice)
  void seed_snapshots() {
    std::string day = today_et();
    std::string dir = osadb::RealtimeDayDir(root_, day, g_db_realtime);
    if(dir.empty()) return;                   // no day database yet: nothing written today (a stale state file is ignored)
    if(load_snap_state(day)) return;
    uint64_t bytes = dir_bytes(dir), mx = seed_scan_max_bytes();
    if(bytes > mx) {
      std::cerr << "osa_ingest: today's day database is " << (bytes >> 20) << " MB (over " << (mx >> 20)
                << " MB) and has no snap_state.json: not scanned, the first snapshots may repeat the last ones\n";
      return;
    }
    std::unique_ptr<DayStore> db = open_day(root_, day);
    if(!db) return;
    db->for_each([&](const RecordHeader &h, const std::string &payload) {
      for(Snap &s : snaps()) {
        if(h.kind != s.kind) continue;
        s.hash = fnv(payload);
        s.written_mtime = h.event_us;
        if(s.every_us) {
          json j = json::parse(payload, nullptr, false);
          if(!j.is_discarded()) s.stable = fnv(stable_part(j).dump());
        }
      }
    });
  }

  size_t snapshot_all(bool force = false) {
    if(!seeded_) { seed_snapshots(); seeded_ = true; }      // once a run: what today already has
    size_t n = 0;
    for(Snap &s : snaps()) {
      std::error_code ec;
      int64_t mt = osaplat::file_mtime_us(s.path);
      if(mt < 0) continue;
      if(mt == s.mtime && !force) continue;
      if(s.min_gap_us && !force && s.written_mtime && now_us() - s.written_mtime < s.min_gap_us) continue;   // retried later
      uint64_t size = (uint64_t)fs::file_size(s.path, ec);
      if(ec) continue;
      if(size > SNAP_MAX) {
        if(!s.big) std::cerr << "osa_ingest: " << s.path << " is " << size << " bytes (over " << SNAP_MAX << "): no snapshot\n";
        s.big = true; s.mtime = mt;
        continue;
      }
      s.big = false;
      std::ifstream in(s.path, std::ios::binary);
      std::string text((std::istreambuf_iterator<char>(in)), std::istreambuf_iterator<char>());
      s.mtime = mt;                           // read once per change of the file (a bad file is not parsed again)
      json j = json::parse(text, nullptr, false);
      if(j.is_discarded()) continue;          // not JSON (yet): the next time the file changes
      std::string payload = j.dump();
      uint64_t h64 = fnv(payload);
      if(h64 == s.hash && !force) continue;   // the same content: nothing to write
      uint64_t stable = s.every_us ? fnv(stable_part(j).dump()) : 0;
      if(s.every_us && !force && stable == s.stable && mt - s.written_mtime < s.every_us)
        continue;                             // only timings changed, and the last snapshot is recent
      uint16_t kind = s.kind;
      const char *tag = s.tag;
      std::string body = payload;
      std::string day = today_et();
      bool hot = s.kind == KIND_HOT_STATE;
      if(hot && !force && hot_base_ok_ && hot_base_day_ == day && hot_full_us() && now_us() - hot_full_at_ < hot_full_us()) {
        json d = osahot::hot_delta(hot_base_, j);
        if(!d.is_null()) {
          std::string dp = d.dump();
          if(dp.size() < payload.size() / 2) { kind = KIND_HOT_DELTA; tag = "snapshot:hot_delta"; body.swap(dp); }
        }
      }
      RecordHeader h;
      memset(&h, 0, sizeof(h));
      h.magic = RECORD_MAGIC; h.version = SCHEMA_VERSION; h.kind = kind;
      h.event_us = mt; h.seen_us = now_us();
      Source &src = source(s.path);
      h.src_file = (uint16_t)src.index; h.src_off = 0;
      h.id64 = kind;
      DayStore *db = day_db(day);
      if(!db || !db->append(h, body, {}, {tag})) continue;
      if(hot) {                               // the next delta is from this state
        hot_base_ = std::move(j);
        hot_base_ok_ = true;
        hot_base_day_ = day;
        if(kind == KIND_HOT_STATE) hot_full_at_ = now_us();
      }
      s.hash = h64;
      s.stable = stable;
      s.written_mtime = mt;
      n++;
    }
    if(n) save_snap_state(today_et());
    return n;
  }

  size_t catch_up() {
    size_t n = 0;
    for(auto &p : wanted()) n += read_source(p);
    n += snapshot_all();
    publish_all();
    save_state();
    return n;
  }

  // Follow: the news folders watched (DirWatch), a batch commit at most every 100 ms, a beat every second
  int follow() {
    osaplat::DirWatch watch;
    auto rewatch = [&]() {
      for(auto &p : wanted()) {
        std::string d = fs::path(p).parent_path().string();
        if(!watch.watching(d) && fs::exists(d)) watch.add(d);
      }
      std::string store = store_;
      if(!watch.watching(store) && fs::exists(store)) watch.add(store);
    };
    rewatch();
    start();
    start_gate();
    load_late_done();
    catch_up();
    archive_old(true);
    int64_t last_archive = now_us();
    std::string open_day = today_et();
    day_db(open_day);                          // today open from the start: its commit block beats and its journal
                                               // exists before the first new line (readers and proc_check see it)
    std::cerr << "osa_ingest: following " << data_ << "/news into " << root_ << "\n";
    following_ = true;                         // from here late lines are batched (--late-batch-sec)
    late_flushed_us_ = now_us();
    int64_t last_beat = 0, last_scan = 0, last_fill = 0;
    while(!g_stop) {
      int r = watch.wait(1000) ? 1 : 0;
      if(r > 0) osaplat::sleep_ms(20);         // let the writer finish its line
      int64_t t = now_us();
      size_t n = 0;
      if(r > 0 || t - last_scan > 5000000) {    // an event, or a scan every 5 s (a missed event, a new day)
        rewatch();
        for(auto &p : wanted()) n += read_source(p);
        n += snapshot_all();
        last_scan = t;
      }
      if(n || gate_dirty_) { publish_all(); save_state(); gate_dirty_ = false; }   // at once: the busy window stays short
      if(!late_queue_.empty() && (late_queue_.size() >= LATE_QUEUE_MAX || late_bytes_ >= late_max_bytes() ||
                                  t - late_flushed_us_ >= (int64_t)late_batch_sec() * 1000000))
        flush_late();                          // the late lines' batch (every --late-batch-sec)
      if(t - last_beat > 1000000) { beat_all(); last_beat = t; }
      if(t - last_archive > archive_every_us()) {   // every 10 minutes (archive_old acts after 20:30)
        if(after_close()) flush_late();        // review 5: the batch before an archive, not every 10 minutes all day
        archive_old(); last_archive = t;
      }
      if(r == 0 && after_close() && late_done_ != today_et()) { flush_late(); late_pass(); }   // once a night, after 20:30
      if(today_et() != open_day) { flush_late(); open_day = today_et(); day_db(open_day); }   // the new day, at midnight ET
      if(DayDb::repl && DayDb::repl->enabled() && t - last_fill > 1000000) { last_fill = t; serve_fill(); }
    }
    flush_late();
    publish_all();
    save_state();
    return 0;
  }

  // 11/19/2026: the replication root's first fill, served by this writer (it holds the root): ROOT/fill.request lists
  // days (YYYY-MM-DD, one a line); one day a call is sent whole (every record and its keys, then the day mark), the
  // rest written back; ROOT/fill.done gets a line per day (osa_objrepl.sh fill writes the request)
  void serve_fill() {
    std::error_code ec;
    std::string fr = DayDb::repl->root() + "/fill.request";
    if(!fs::exists(fr, ec)) return;
    std::vector<std::string> days;
    // a line "YYYY-MM-DD trades" sends only the day's trade events (their realtime/trade/v1 vectors, 11/19/2026)
    { std::ifstream in(fr); std::string d; while(std::getline(in, d)) if(d.size() >= 10) days.push_back(d.find("trades") != std::string::npos ? d.substr(0, 10) + " trades" : d.substr(0, 10)); }
    if(!days.empty()) {
      flush_late();
      publish_all();                         // every open day committed (and its new records sent) first
      std::string d = days.front().substr(0, 10);
      bool trades = days.front().size() > 10;
      std::ostringstream log;
      std::streambuf *old = std::cout.rdbuf(log.rdbuf());
      int rc = repl_fill_days(root_, d, d, *DayDb::repl, trades);
      std::cout.rdbuf(old);
      { std::ofstream o(DayDb::repl->root() + "/fill.done", std::ios::app); o << d << " rc " << rc << " " << log.str(); }
      std::cerr << "osa_ingest: fill " << d << ": " << log.str();
      days.erase(days.begin());
    }
    if(days.empty()) fs::remove(fr, ec);
    else {
      { std::ofstream o(fr + ".tmp"); for(auto &d : days) o << d << "\n"; }
      fs::rename(fr + ".tmp", fr, ec);
    }
  }

  // The late pass, once a night (the first archive pass after 20:30; --once every time): the late lines of archived
  // days (the store appends late items and merged lines to the day they were published, up to 90 days back) are
  // added to their days, and each changed day is archived and published to db/realtime once. During the day an
  // archived day's file that grew is only noted (late_days_): no reopen, no copy.
  // The late window (late_days, default 14; --late-days N / OSA_INGEST_LATE_DAYS): an archived day older than that
  // takes no more late lines here. They are counted and logged (late_pass.json: skipped_days, skipped_lines) and stay
  // in the store JSONL and in the news object database (osa_news_db follows every open day), so the day is not
  // published again for a few lines (each republished day goes over the DRCM mirror whole).
  static int late_days() {
    if(late_days_set_ >= 0) return late_days_set_;
    const char *e = getenv("OSA_INGEST_LATE_DAYS");
    return e && *e ? std::max(0, atoi(e)) : 14;
  }
  static int late_days_set_;

  // Lines a file grew by past its noted size (only when it is the same file; else nothing is counted)
  static size_t count_new_lines(const std::string &path, const Source &src, uint64_t size, uint64_t id) {
    if(src.inode != id || size <= src.offset) return 0;
    std::ifstream in(path, std::ios::binary);
    in.seekg((std::streamoff)src.offset);
    size_t n = 0;
    char buf[65536];
    while(in) {
      in.read(buf, sizeof(buf));
      n += (size_t)std::count(buf, buf + in.gcount(), '\n');
    }
    return n;
  }

  size_t late_pass() {
    late_pass_ = true;
    size_t n = 0, skipped_lines = 0;
    std::set<std::string> days, skipped_days;
    std::error_code ec;
    std::string first = today_et();
    for(int i = 0; i < late_days(); i++) first = day_before(first);   // the oldest day still taking late lines
    for(auto &p : wanted()) {
      if(!is_store_file(p)) continue;
      std::string day = fs::path(p).parent_path().filename().string();
      if(day >= oldest_followed()) continue;
      Source &src = source(p);
      if(src.sure) continue;
      if(day < first) {                        // past the late window: counted, not added
        uint64_t size = (uint64_t)fs::file_size(p, ec);
        if(ec) { ec.clear(); continue; }
        uint64_t id = osaplat::file_id(p);
        if(src.inode == id && size == src.offset) continue;
        bool held = fs::exists(root_ + "/" + day, ec) ||
                    fs::exists(archive_dir(fs::path(root_).parent_path().string(), day), ec);
        size_t k = held ? count_new_lines(p, src, size, id) : 0;
        if(k) { skipped_lines += k; skipped_days.insert(day); }
        src.inode = id; src.offset = size;     // noted: tomorrow counts only what comes after
        continue;
      }
      size_t k = read_from(src);
      if(k) { n += k; days.insert(day); }
    }
    publish_all();
    save_state(true);
    LastCopy() = osadb::CopyStats();
    size_t moved = archive_old(true);
    for(auto &kv : sources_) {                 // the older days' files go back to being only noted
      if(!is_store_file(kv.second.path)) continue;
      if(fs::path(kv.second.path).parent_path().filename().string() < oldest_followed()) kv.second.sure = false;
    }
    save_state(true);
    late_pass_ = false;
    late_days_.clear();
    osadb::CopyStats cs = LastCopy();
    json r = {{"date", today_et()}, {"days", json(std::vector<std::string>(days.begin(), days.end()))}, {"lines", n},
              {"late_days", late_days()},
              {"skipped_days", json(std::vector<std::string>(skipped_days.begin(), skipped_days.end()))},
              {"skipped_lines", skipped_lines},
              {"archived", moved}, {"published_bytes_copied", cs.copied}, {"published_bytes_cloned", cs.cloned}};
    late_done_ = today_et();
    {
      std::string f = root_ + "/../late_pass.json", tmp = f + ".tmp";
      std::ofstream o(tmp); o << r.dump(1) << "\n";
      o.close();
      fs::rename(tmp, f, ec);
    }
    if(skipped_lines)
      std::cerr << "osa_ingest: late pass: " << skipped_lines << " late line(s) of " << skipped_days.size()
                << " day(s) older than " << late_days() << " days not added (they stay in the store JSONL and the news"
                << " object database)\n";
    std::cerr << "osa_ingest: late pass: " << n << " late lines into " << days.size() << " archived day(s), "
              << moved << " archived, " << cs.copied << " bytes copied and " << cs.cloned << " cloned to db/realtime\n";
    return n;
  }

  // The late pass's last date (late_pass.json), so a restart does it at most once a night
  void load_late_done() {
    std::ifstream in(root_ + "/../late_pass.json");
    json j = json::parse(in, nullptr, false);
    if(j.is_object()) late_done_ = j.value("date", "");
  }

  // The archive check's period: 10 minutes (tests: OSA_INGEST_ARCHIVE_SEC)
  static int64_t archive_every_us() {
    const char *e = getenv("OSA_INGEST_ARCHIVE_SEC");
    return (int64_t)(e && *e ? std::max(1, atoi(e)) : 600) * 1000000;
  }

  // After 20:30 ET (tests: OSA_INGEST_LATE_PASS_AT=HHMM)
  static bool after_close() {
    time_t t = (time_t)(now_us() / 1000000);
    struct tm lt;
    osaplat::local_tm(t, lt);
    int at = 20 * 60 + 30;
    if(const char *e = getenv("OSA_INGEST_LATE_PASS_AT")) { int v = atoi(e); at = v / 100 * 60 + v % 100; }
    return lt.tm_hour * 60 + lt.tm_min >= at;
  }

  // Day folders older than the gate's look-back move to <var>/osa_monitor/archive/YYYY/MM/DD (after 20:30 ET, the
  // day's close, and at start); the readers find a day in either place
  size_t archive_old(bool any_time = false) {
    if(!any_time) {
      time_t t = (time_t)(now_us() / 1000000);
      struct tm lt;
      osaplat::local_tm(t, lt);
      if(lt.tm_hour * 60 + lt.tm_min < 20 * 60 + 30) return 0;
    }
    std::string keep = today_et();
    for(int i = 1; i < GATE_DAYS; i++) keep = day_before(keep);     // the oldest day kept here
    size_t n = 0;
    std::error_code ec;
    std::vector<fs::path> old;
    for(auto &e : fs::directory_iterator(root_, ec)) {
      std::string d = e.path().filename().string();
      if(e.is_directory() && d.size() == 10 && d[4] == '-' && d[7] == '-' && d < keep) old.push_back(e.path());
    }
    for(auto &from : old) {
      std::string d = from.filename().string();
      auto open = days_.find(d);
      if(open != days_.end()) { open->second->close(); days_.erase(open); }
      fs::path to = archive_dir(fs::path(root_).parent_path().string(), d);
      fs::create_directories(to.parent_path(), ec);
      if(fs::exists(to)) fs::remove_all(to, ec);                     // remade later: the newer copy wins
      fs::rename(from, to, ec);
      if(ec) { std::cerr << "osa_ingest: " << d << " not archived: " << ec.message() << "\n"; ec.clear(); continue; }
      n++;
      publish_day(d);                                                // the closed day's permanent copy in db/
    }
    if(n) std::cerr << "osa_ingest: " << n << " day folder(s) archived\n";
    return n;
  }

  // Publish an archived (closed) day to db/realtime/<day>: copy, fsync, one rename (osa_db_paths.h PublishDir).
  // The archive copy is closed (nothing writes it), so the copy is consistent.
  bool publish_day(const std::string &d) {
    if(no_publish) return true;
    fs::path from = archive_dir(fs::path(root_).parent_path().string(), d);
    std::string why;
    if(!osadb::PublishDir(from.string(), db_realtime_ + "/" + d, &why)) {
      std::cerr << "osa_ingest: " << d << " not published: " << why << "\n";
      return false;
    }
    std::cerr << "osa_ingest: " << d << " published to " << db_realtime_ << "/" << d << "\n";
    return true;
  }

  // --publish-archive DAY|all: publish archived days (all: each archived day db/realtime does not have yet)
  int publish_archive(const std::string &which) {
    std::error_code ec;
    std::string arc = fs::path(root_).parent_path().string() + "/archive";
    std::vector<std::string> days;
    if(which != "all") days.push_back(which);
    else
      for(auto &e : fs::recursive_directory_iterator(arc, ec)) {
        if(!e.is_directory() || e.path().filename().string().size() != 2) continue;
        fs::path p = e.path();
        if(p.parent_path().parent_path().parent_path() != fs::path(arc)) continue;
        std::string d = p.parent_path().parent_path().filename().string() + "-" +
                        p.parent_path().filename().string() + "-" + p.filename().string();
        if(day_backend(p.string()).empty() || osadb::HasDay(db_realtime_ + "/" + d)) continue;
        days.push_back(d);
      }
    std::sort(days.begin(), days.end());
    int bad = 0;
    for(auto &d : days) {
      if(day_backend(archive_dir(fs::path(root_).parent_path().string(), d).string()).empty()) {
        std::cerr << "osa_ingest: " << d << " is not archived\n"; bad++; continue;
      }
      if(!publish_day(d)) bad++;
    }
    std::cerr << "osa_ingest: " << days.size() - bad << " of " << days.size() << " archived day(s) published\n";
    return bad ? 1 : 0;
  }

  static bool no_publish;

  // A day made again from its day file and the events log's lines of that day (the follow offsets untouched)
  int rebuild(const std::string &day) {
    for(auto it = days_.begin(); it != days_.end();) { it->second->close(); it = days_.erase(it); }
    std::error_code ec;
    fs::remove_all(root_ + "/" + day, ec);
    size_t n = rebuild_sources(day);
    if(day == today_et()) {                   // today's snapshots again (an older day's can't be: only today's files)
      for(Snap &s : snaps()) { s.mtime = -1; s.hash = 0; s.stable = 0; s.written_mtime = 0; }
      seeded_ = true;                         // the day was just removed: nothing to seed from
      n += snapshot_all(true);
    }
    publish_all();
    for(auto it = days_.begin(); it != days_.end();) { it->second->close(); it = days_.erase(it); }
    save_state();
    std::cout << "rebuilt " << day << ": " << n << " records\n";
    return 0;
  }

  static bool snapshot_kind(uint16_t k) {
    return k == KIND_HOT_STATE || k == KIND_HOT_DELTA || k == KIND_NEWS_STATUS || k == KIND_RUNNERS ||
           k == KIND_SCAN_GAINERS || k == KIND_PICK_REPLAY || k == KIND_PICK_REPLAY_V1 || k == KIND_SCAN_LOSERS;
  }

  // 12/09/2026: --compact-hot DAY: a past day in realtime/ made again from the old day itself, every record copied in
  // its order with the same header and payload (the index keys made again as --rebuild-index makes them), except the
  // hot list's whole copies after the first in each OSA_INGEST_HOT_FULL_SEC (by the snapshots' own times), which become
  // changes-only records (KIND_HOT_DELTA). (A first version remade the news from the files like --rebuild: on 12/07
  // that gave 43 records fewer than the day had, so the copy is from the day, never the files.) 12/08 was 27 GB, almost all whole hot list copies. The old
  // day stays at <var>/osa_monitor/realtime_compacted/<day> (removed by hand once the new day is checked). The writer lock is needed:
  // stop the following osa_ingest first. Exit 0 done, 1 failed (the old day is put back), 2 not a past day.
  int compact_hot(const std::string &day) {
    if(day.size() != 10 || day >= today_et()) { std::cerr << "osa_ingest: --compact-hot: " << day << " is not a past day\n"; return 2; }
    std::string dir = root_ + "/" + day, aside_root = fs::path(root_).parent_path().string() + "/realtime_compacted",
                aside = aside_root + "/" + day;  // outside the realtime root (its replication set)
    std::string b = day_backend(dir);
    if(b.empty()) { std::cerr << "osa_ingest: --compact-hot: no day " << dir << "\n"; return 2; }
    std::error_code ec;
    if(fs::exists(aside, ec)) { std::cerr << "osa_ingest: --compact-hot: " << aside << " is there already (remove it first)\n"; return 1; }
    for(auto it = days_.begin(); it != days_.end();) { it->second->close(); it = days_.erase(it); }
    fs::create_directories(aside_root, ec);
    fs::rename(dir, aside, ec);
    if(ec) { std::cerr << "osa_ingest: --compact-hot: cannot move " << dir << " aside: " << ec.message() << "\n"; return 1; }
    auto put_back = [&](const char *why) {
      for(auto it = days_.begin(); it != days_.end();) { it->second->close(); it = days_.erase(it); }
      std::error_code e2;
      fs::remove_all(dir, e2);
      fs::rename(aside, dir, e2);
      std::cerr << "osa_ingest: --compact-hot: " << day << ": " << why << ": the old day is back"
                << (e2 ? " NOT (" + e2.message() + "): it is at " + aside : std::string()) << "\n";
      return 1;
    };
    std::unique_ptr<DayStore> old = make_store(b);
    if(!old || !old->open(aside_root, day, false)) return put_back("the old day will not open");
    size_t n = 0;                             // the records that are not snapshots, copied as they are
    std::map<int, std::string> paths;
    for(auto &kv : sources_) paths[kv.second.index] = kv.second.path;
    DayStore *db = day_db(day);
    if(!db) { old->close(); return put_back("the new day will not open"); }
    json base;
    bool have = false, bad = false;
    int64_t full_at = 0;
    const int64_t full_us = hot_full_us();
    size_t whole = 0, deltas = 0, others = 0, in_bytes = 0, out_bytes = 0, batch = 0;
    old->for_each([&](const RecordHeader &h, const std::string &payload) {
      if(bad) return;
      RecordHeader nh = h;
      std::string body = payload;
      if(h.kind == KIND_HOT_STATE) {
        json j = json::parse(payload, nullptr, false);
        if(!j.is_discarded()) {
          if(have && full_us && h.event_us - full_at < full_us) {
            json d = osahot::hot_delta(base, j);
            if(!d.is_null()) {
              std::string dp = d.dump();
              if(dp.size() < payload.size() / 2) { nh.kind = KIND_HOT_DELTA; nh.id64 = KIND_HOT_DELTA; body.swap(dp); }
            }
          }
          if(nh.kind == KIND_HOT_STATE) full_at = h.event_us;
          base = std::move(j);
          have = true;
        }
        if(nh.kind == KIND_HOT_STATE) whole++; else deltas++;
      } else if(h.kind == KIND_HOT_DELTA) {   // already a delta (a day this writer made): on the base as it was
        json d = json::parse(payload, nullptr, false);
        if(!have || d.is_discarded() || !osahot::hot_apply(base, d)) { have = false; }
        deltas++;
      } else if(snapshot_kind(h.kind)) others++;
      else n++;
      Tickers tickers; Sources sources;
      auto p = paths.find(h.src_file);
      record_keys(nh, body, p == paths.end() ? std::string() : p->second, tickers, sources);
      in_bytes += payload.size(); out_bytes += body.size();
      if(!db->append(nh, body, tickers, sources)) { bad = true; return; }
      if(++batch % 500 == 0) publish_all();
    });
    old->close();
    if(bad) return put_back("a record did not append");
    publish_all();
    for(auto it = days_.begin(); it != days_.end();) { it->second->close(); it = days_.erase(it); }
    save_state();
    std::cout << "compacted " << day << ": " << n << " records copied, snapshots " << whole + deltas + others << " (hot list " << whole << " whole + " << deltas
              << " changes-only, " << others << " others), snapshot bytes " << in_bytes << " -> " << out_bytes
              << "; the old day is at " << aside << "\n";
    return 0;
  }

  // the day's records from its source files (the news day file, the events log's lines of that day, the trader
  // ledgers and the loss review), into the day as it is now (a rebuild removes it first)
  size_t rebuild_sources(const std::string &day) {
    std::error_code ec;
    Source news = source(store_ + "/" + day + "/news.jsonl");
    Source events = source(data_ + "/news/hot/events.jsonl");
    news.offset = news.inode = 0; news.sure = true;   // a rebuild reads the whole day file
    events.offset = events.inode = 0;
    size_t n = read_from(news) + read_from(events, {day});
    for(auto &p : ledgers(day)) {             // the day's trader ledgers from their start
      Source l = source(p);
      l.offset = l.inode = 0;
      n += read_from(l);
    }
    std::string lr = data_ + "/journal/losses/" + day + ".jsonl";
    if(fs::exists(lr, ec)) {                  // the day's loss review
      Source l = source(lr);
      l.offset = l.inode = 0;
      n += read_from(l);
    }
    return n;
  }

  // After a writer died inside a batch: today and yesterday made again from the source files, and every followed
  // file read to its end (the events log only for those two days), so following goes on from a consistent point
  int recover() {
    std::string today = today_et(), yesterday = day_before(today);
    std::error_code ec;
    for(auto &d : {yesterday, today}) fs::remove_all(root_ + "/" + d, ec);
    start();                                // today and yesterday: from the day files from their start
    start_gate();
    size_t n = catch_up();
    std::cerr << "osa_ingest: recovered " << yesterday << " and " << today << ": " << n << " records\n";
    return torn_ ? 1 : 0;
  }

  bool torn() const { return torn_; }

private:
  Source &source(const std::string &path) {
    auto it = sources_.find(path);
    if(it == sources_.end()) {
      Source s; s.path = path; s.index = next_index_++;
      if(is_store_file(path) && fs::path(path).parent_path().filename().string() < oldest_followed())
        s.sure = false;                     // an older day first seen now: only a day held here takes its lines
      it = sources_.emplace(path, s).first;
      save_state(true);                     // the file -> index map must survive a crash (records name the index)
    }
    return it->second;
  }

  std::set<std::string> late_days_;     // archived days whose store file grew since the last late pass
  bool late_pass_ = false;
  std::string late_done_;               // the date of the last late pass
  std::string data_, var_, backend_, root_, state_path_;
  std::string store_, old_store_, by_symbol_, db_realtime_;
  std::vector<Snap> snaps_;
  json hot_base_;                             // the hot list as last written (whole or by delta) this run
  bool hot_base_ok_ = false;                  // false: the next hot list record is a whole copy
  std::string hot_base_day_;
  int64_t hot_full_at_ = 0;
  bool seeded_ = false;
  std::map<std::string, Source> sources_;
  std::map<std::string, std::unique_ptr<DayStore>> days_;
  int next_index_ = 0;
  osaplat::ProcessLock lock_;
  bool torn_ = false;
  GateTable gate_;
  bool gate_on_ = false;
  static const int GATE_DAYS = 4;          // news_gate_hours is at most 72
};

// ----------------------------------------------------------- //
// Readers: through the indexes, up to the committed point
// ----------------------------------------------------------- //

static bool read_record(gxDatabase *db, FAU_t addr, RecordHeader &h, std::string &payload) {
  if(db->Read(&h, sizeof(h), addr) != gxDBASE_NO_ERROR || h.magic != RECORD_MAGIC) return false;
  payload.resize(h.payload_len);
  if(h.payload_len && db->Read(&payload[0], h.payload_len, addr + (FAU_t)sizeof(h)) != gxDBASE_NO_ERROR) return false;
  return (uint32_t)calcCRC32(payload.data(), (unsigned)payload.size()) == h.crc32;
}

// The DataReel backend's reads through its indexes, up to the committed point: 1 when the writer committed while
// it read (the caller asks again)
int DayDb::query(const Query &q, std::vector<std::string> &out) {
  if(commit->version != REALTIME_DAY_VERSION) return 3;     // 11/20/2026: another index layout: refused, never misread
  uint64_t gen = commit->generation;
  if(gen & 1) return 1;
  std::atomic_thread_fence(std::memory_order_seq_cst);
  uint64_t last_seq = commit->last_seq;
  int which = IX_TIME;
  KeyData start;
  memset(&start, 0, sizeof(start));
  std::string want;
  if(!q.ticker.empty() && !key_ticker(q.ticker)) return 0;   // no key holds it: nothing found (never a truncated match)
  if(!q.ticker.empty()) { which = IX_TICKER; put_prefix(start, q.ticker, 12); want = std::string((char *)start.prefix, 16); }
  else if(!q.rating.empty()) {
    which = IX_RATING; start.prefix[0] = (uint8_t)(rating_score(q.rating.c_str()) + 128);
    want = std::string((char *)start.prefix, 16);
  }
  else if(!q.source.empty()) { which = IX_SOURCE; put_prefix(start, q.source); want = std::string((char *)start.prefix, 16); }
  else if(!q.id.empty()) {
    which = IX_ID;
    uint64_t id = hex_id64(q.id);
    for(int b = 0; b < 8; b++) start.prefix[b] = (uint8_t)(id >> (56 - 8 * b));
    want = std::string((char *)start.prefix, 16);
  }
  if(which != IX_ID) start.event_us = q.since_us;
  IxKey key(start), cmp;
  gxBtree *t = ix[which].get();
  int found = t->PartialFind(key, cmp);     // the first key at or after the start
  while(found) {
    const KeyData k = key.kd();
    if(!want.empty() && memcmp(k.prefix, want.data(), 16) != 0) break;
    if(k.seq <= last_seq) {
      RecordHeader h; std::string payload;
      if(read_record(db.get(), (FAU_t)k.fau, h, payload)) out.push_back(payload);
      if(q.limit && (long)out.size() >= q.limit) break;
    }
    found = t->FindNext(key, cmp);
  }
  std::atomic_thread_fence(std::memory_order_seq_cst);
  if(commit->generation != gen) { out.clear(); return 1; }
  return 0;
}

void DayDb::stats(std::ostream &os) {
  if(commit->version != REALTIME_DAY_VERSION)
    os << "day " << day << ": index layout version " << commit->version << " (this osa_ingest reads " << REALTIME_DAY_VERSION
       << "): rebuild it (osa_ingest --rebuild-index DIR, or --rebuild DAY)\n";
  os << "day " << day << ": " << commit->records << " records, last seq " << commit->last_seq
     << ", writer pid " << commit->writer_pid << ", beat " << (now_us() - commit->heartbeat_us) / 1000000 << " s ago\n";
  for(int i = 0; i < IX_N; i++) {
    gxBtreeHeader hdr;
    ix[i]->ReadBtreeHeader(hdr);
    os << "  " << INDEX_NAMES[i] << ": " << (long)hdr.n_keys << " keys, " << (long)hdr.n_nodes << " nodes\n";
  }
}

bool Ingest::no_publish = false;
int Ingest::late_days_set_ = -1;
int Ingest::late_batch_set_ = -1;

// --busy-wait SECONDS (11/13/2026): how long a read waits while the writer holds a batch (it is busy only while it
// writes one): default 10 s, 0 = one try. Was a fixed 500 quick tries (a second or two), which a loaded box ran out of.
// Only dump() reads it, for --dump (--stats answers at once, without the generation check): the writer modes and --rebuild-index never wait (--rebuild-index answers 3
// at once on a batch, since gxrepl runs it under its apply lock). 11/14: the deadline is on the steady clock (a wall
// clock step never stretches or cuts the wait), and the value is 0..86400 (a bad one is refused, exit 64).
static double g_busy_wait_s = 10;
static const double BUSY_WAIT_MAX_S = 86400;
static int64_t mono_us() {
  return std::chrono::duration_cast<std::chrono::microseconds>(
    std::chrono::steady_clock::now().time_since_epoch()).count();
}

static int dump(const std::string &realtime, const std::string &day, const Query &q, bool stats_only) {
  int64_t end = mono_us() + (int64_t)(g_busy_wait_s * 1000000);
  for(int attempt = 0;; attempt++) {
    std::unique_ptr<DayStore> d = open_day(realtime, day);
    if(!d) { std::cerr << "osa_ingest: no database for " << day << "\n"; return 1; }
    if(stats_only) { d->stats(std::cout); return 0; }
    std::vector<std::string> out;
    int qrc = d->query(q, out);
    if(qrc == 3) {                                       // 11/20/2026: an old index layout: no rows, never wrong ones
      std::cerr << "osa_ingest: " << day << " keeps an older index layout: rebuild it (osa_ingest --rebuild-index DIR, "
                   "or --rebuild DAY)\n";
      return 3;
    }
    if(qrc) {
      d->close();
      if(mono_us() >= end) break;
      osaplat::sleep_ms(attempt < 500 ? 1 : 20);       // quick first (a batch takes milliseconds), then gently
      continue;
    }
    for(auto &s : out) std::cout << s << "\n";
    return 0;
  }
  std::cerr << "osa_ingest: the writer kept the database busy for " << g_busy_wait_s << " s; try again\n";
  return 2;
}

// 11/10/2026: --rebuild-index DIR: the five indexes of one day folder (DIR = <realtime>/<day>) made again from its
// events.gxd, each record's keys remade the way the writer made them (record_keys, insert_keys), the source paths
// from <realtime>/sources.json. events.gxd and commit.bin are only read. The new indexes are written beside the old
// ones and renamed in, then the day is checked (verify()). gxrepl runs it on a copy whose indexes it does not ship
// (derived = by_*.btx). Exit 0 rebuilt and sound, 1 a failure, 3 the day is in a batch (odd generation): later.
// 11/14/2026: also 3 (later, nothing replaced or stamped) when a record whose keys come from its file's path (a trade
// ledger's account, a losers file's session) names a file sources.json does not list yet: on a gxrepl copy
// sources.json arrives by its own scan and can lag the first batch of a new ledger file. Before, the path was
// taken as "" and a trade got the by_source key ":" (not paper/live) in indexes stamped as sound.
static int rebuild_index(const std::string &dir_arg, unsigned long long stamp_lsn, UnlistedPolicy policy) {
  std::string dir = fs::path(dir_arg).lexically_normal().string();
  while(dir.size() > 1 && dir.back() == '/') dir.pop_back();
  std::string root = fs::path(dir).parent_path().string(), day = fs::path(dir).filename().string();
  std::map<int, std::string> paths;
  try {
    std::ifstream in(g_sources_file.empty() ? root + "/sources.json" : g_sources_file);   // 11/20/2026: --sources FILE
    json s = json::parse(in);
    for(auto &e : s.at("sources")) paths[e.at("index").get<int>()] = e.at("path").get<std::string>();
  } catch(...) {
    std::cerr << "osa_ingest: --rebuild-index: no readable "
              << (g_sources_file.empty() ? root + "/sources.json" : g_sources_file) << "\n";
    return 1;
  }
  // 11/14/2026: a day that waited for sources.json past OSA_REBUILD_UNLISTED_MAX_SEC is built without those keys
  std::string marker = unlisted_marker(dir);
  std::set<int> allowed_before;                         // 11/14/2026 (review M1): files a capped wait already let go
  {
    std::ifstream mk(marker);
    std::string w; long long t = 0; int f;
    if(mk >> w >> t && w == "allowed") while(mk >> f) allowed_before.insert(f);
  }
  if(policy == UNLISTED_WAIT) {
    std::ifstream mk(marker);
    std::string w; long long since = 0;
    double max_s = 86400;
    if(const char *e = getenv("OSA_REBUILD_UNLISTED_MAX_SEC")) max_s = atof(e);
    if(mk >> w >> since && w == "waiting" && (double)(time(0) - since) >= max_s) {
      std::cerr << "osa_ingest: --rebuild-index: WARNING: " << dir << ": waited " << (time(0) - since) << " s for "
                << root << "/sources.json to list its trade/losers files: built without their source keys\n";
      policy = UNLISTED_ALLOW;
    }
  }
  osaplat::MappedFile cmap;
  const CommitBlock *commit = (const CommitBlock *)cmap.open(dir + "/commit.bin", 4096, false);
  if(!commit || commit->magic != COMMIT_MAGIC) { std::cerr << "osa_ingest: --rebuild-index: no commit block in " << dir << "\n"; return 1; }
  uint64_t gen = commit->generation;
  if(gen & 1) { std::cerr << "osa_ingest: --rebuild-index: " << dir << " is in a batch (generation " << gen << ")\n"; return 3; }
  gxDatabase db;
  if(db.Open((dir + "/events.gxd").c_str(), gxDBASE_READONLY) != gxDBASE_NO_ERROR) {
    std::cerr << "osa_ingest: --rebuild-index: cannot open " << dir << "/events.gxd\n"; return 1;
  }
  IxKey key_type;
  std::unique_ptr<gxBtree> ix[IX_N];
  for(int i = 0; i < IX_N; i++) {
    std::string tmp = dir + "/." + INDEX_NAMES[i] + ".btx.rebuild";
    std::error_code ec;
    fs::remove(tmp, ec);
    ix[i].reset(new gxBtree(key_type, ORDER));
    if(ix[i]->Create(tmp.c_str()) != gxDBASE_NO_ERROR) { std::cerr << "osa_ingest: --rebuild-index: cannot create " << tmp << "\n"; return 1; }
  }
  uint64_t n = 0, unknown = 0, unlisted = 0;
  std::set<int> unlisted_files;
  bool wait_now = false;
  std::string payload;
  for(FAU_t a = db.FindFirstObject(); a; a = db.FindNextObject(a)) {
    RecordHeader h;
    if(db.Read(&h, sizeof(h), a) != gxDBASE_NO_ERROR || h.magic != RECORD_MAGIC) { std::cerr << "osa_ingest: --rebuild-index: a record without its header\n"; return 1; }
    if(h.seq > commit->last_seq) break;                 // past the commit block: not committed
    payload.resize(h.payload_len);
    if(h.payload_len && db.Read(&payload[0], h.payload_len, a + (FAU_t)sizeof(h)) != gxDBASE_NO_ERROR) return 1;
    Tickers tickers; Sources sources;
    auto p = paths.find(h.src_file);
    if((h.kind == KIND_TRADE_EVENT || h.kind == KIND_SCAN_LOSERS) && (p == paths.end() || p->second.empty())) {
      unlisted++;                                       // 11/14/2026: its account/session key needs its file's path
      unlisted_files.insert(h.src_file);
      // later anyway: stop reading (the apply lock is held); a file a capped wait already let go is not waited for
      // again (each new batch would otherwise wait another OSA_REBUILD_UNLISTED_MAX_SEC)
      if(policy == UNLISTED_WAIT && !allowed_before.count(h.src_file)) { wait_now = true; break; }
      // ALLOW: every other key; the path's source key is "unlisted" (never ":", never paper/live): the commit
      // block counts one key per source, so the key stays, named for what it is (osa_ingest --dump --source unlisted)
      if(h.kind == KIND_SCAN_LOSERS) { tickers.clear(); sources.assign(1, "unlisted"); }
      else {
        if(!record_keys(h, payload, std::string(), tickers, sources)) { unknown++; continue; }
        if(!sources.empty()) sources[0] = "unlisted";         // ledger_account(""): the account key
      }
      if(!insert_keys(ix, h, a, tickers, sources)) { std::cerr << "osa_ingest: --rebuild-index: an index insert failed\n"; return 1; }
      n++;
      continue;
    }
    if(!record_keys(h, payload, p == paths.end() ? std::string() : p->second, tickers, sources)) { unknown++; continue; }
    if(!insert_keys(ix, h, a, tickers, sources)) { std::cerr << "osa_ingest: --rebuild-index: an index insert failed\n"; return 1; }
    n++;
  }
  auto write_marker = [&](const std::string &body) {
    std::error_code ec;
    fs::create_directories(fs::path(marker).parent_path(), ec);
    std::string tmp = marker + ".tmp";
    { std::ofstream o(tmp, std::ios::trunc); o << body; }
    fs::rename(tmp, marker, ec);
  };
  if(unknown) { std::cerr << "osa_ingest: --rebuild-index: " << unknown << " record(s) of a kind it cannot remake keys for\n"; return 1; }   // before a wait: a real failure is never hidden as "later"
  if(wait_now) {                                        // 11/14/2026: nothing replaced, nothing stamped
    for(int i = 0; i < IX_N; i++) { ix[i]->Close(); ix[i].reset(); std::error_code ec; fs::remove(dir + "/." + INDEX_NAMES[i] + ".btx.rebuild", ec); }
    std::ifstream mk(marker);
    std::string w; long long since = 0;
    if(!(mk >> w >> since) || w != "waiting") write_marker("waiting " + std::to_string((long long)time(0)) + "\n");
    std::cerr << "osa_ingest: --rebuild-index: " << dir << ": " << unlisted << " record(s) name a source file "
              << root << "/sources.json does not list yet (it lags the records on a copy): later (built without that key after "
              << "OSA_REBUILD_UNLISTED_MAX_SEC)\n";
    return 3;
  }

  for(int i = 0; i < IX_N; i++) { ix[i]->Flush(); ix[i]->Close(); ix[i].reset(); }
  db.Close();
  osaplat::MappedFile cmap2;
  const CommitBlock *c2 = (const CommitBlock *)cmap2.open(dir + "/commit.bin", 4096, false);
  if(!c2 || c2->generation != gen) {
    std::cerr << "osa_ingest: --rebuild-index: " << dir << " changed while it was read\n"; return 3;
  }
  // 11/10/2026: each rebuilt index is on disk (fsync) before it replaces the old one, and the
  // folder is synced after the rename (osaplat::durable_replace): a power cut leaves whole indexes
  for(int i = 0; i < IX_N; i++) {
    std::string tmp = dir + "/." + INDEX_NAMES[i] + ".btx.rebuild", dst = dir + "/" + INDEX_NAMES[i] + ".btx";
    if(!osaplat::durable_replace(tmp, dst, dir)) { std::cerr << "osa_ingest: --rebuild-index: cannot replace " << dst << "\n"; return 1; }
  }
  // 11/20/2026: the indexes are the standard layout now: the commit block says so (its version, REALTIME_DAY_VERSION)
  if(c2->version != REALTIME_DAY_VERSION) {
    osaplat::MappedFile cw;
    CommitBlock *w = (CommitBlock *)cw.open(dir + "/commit.bin", 4096, true);
    if(!w || w->magic != COMMIT_MAGIC) { std::cerr << "osa_ingest: --rebuild-index: cannot mark " << dir << "/commit.bin\n"; return 1; }
    w->version = REALTIME_DAY_VERSION;
    cw.flush(4096, true);
  }
  DayDb d;
  if(!d.open(root, day, false)) { std::cerr << "osa_ingest: --rebuild-index: the rebuilt day will not open\n"; return 1; }
  std::map<int, uint64_t> ends;
  std::string why = d.verify(ends);
  if(!why.empty()) { std::cerr << "osa_ingest: --rebuild-index: " << dir << ": " << why << "\n"; return 1; }
  // 11/10/2026: the stamp gxrepl's promote-check and a take over's open check: "gen G lsn L records N keys K"
  {
    IxKey kt;
    gxBtree bt(kt, ORDER);
    uint64_t keys = 0;
    if(bt.Open((dir + "/by_time.btx").c_str(), gxDBASE_READONLY) == gxDBASE_NO_ERROR) {
      gxBtreeHeader h; bt.ReadBtreeHeader(h); keys = (uint64_t)h.n_keys; bt.Close();
    }
    if(keys != c2->records) {
      std::cerr << "osa_ingest: --rebuild-index: " << dir << ": by_time holds " << keys << " keys for " << c2->records << " records\n";
      return 1;
    }
    std::string tmp = dir + "/.derived.stamp.tmp";
    {
      std::ofstream o(tmp, std::ios::trunc);
      // 11/14/2026: keys_version: the key rules these indexes were made with (osa_index_keys.h)
      o << "gen " << gen << " lsn " << stamp_lsn << " records " << c2->records << " keys " << keys
        << " keys_version " << OSA_INDEX_KEYS_VERSION << "\n";
      if(!o) { std::cerr << "osa_ingest: --rebuild-index: cannot write " << tmp << "\n"; return 1; }
    }
    if(!osaplat::durable_replace(tmp, dir + "/derived.stamp", dir)) { std::cerr << "osa_ingest: --rebuild-index: cannot stamp " << dir << "\n"; return 1; }
  }
  // 11/14/2026: the marker: "allowed <time> <src_file...>" when keys were left out, else none
  if(unlisted) {
    std::string body = "allowed " + std::to_string((long long)time(0));
    for(int f : unlisted_files) body += " " + std::to_string(f);
    write_marker(body + "\n");
    std::cerr << "osa_ingest: --rebuild-index: WARNING: " << dir << ": " << unlisted << " trade/losers record(s) of source "
              << "file(s)";
    for(int f : unlisted_files) std::cerr << " #" << f;
    std::cerr << " (not in " << root << "/sources.json, so their path is unknown) indexed with the source key \"unlisted\" "
              << "instead of their account/session; a rebuild once sources.json lists them makes those keys (marker " << marker << ")\n";
  } else {
    std::error_code ec;
    fs::remove(marker, ec);
  }
  std::cout << "rebuilt " << dir << ": " << n << " records, generation " << gen << ", ship log record " << stamp_lsn << "\n";
  return 0;
}



// 11/19/2026 (one node per host): the standby's apply from its IN spool (osa_repl_hub copy), into the realtime root INTO
static int repl_apply_spool(const std::string &spool, const std::string &into, int secs) {
  osart::SeqApplyOps ops;
  ops.prog = "osa_ingest";
  ops.seq = [&](uint32_t d) -> uint64_t {
    std::string day = osart::day_text(d);
    if(!fs::exists(into + "/" + day + "/events.gxd")) return 0;
    if(day_version(into + "/" + day) != REALTIME_DAY_VERSION) return 0;   // 11/20/2026: an old layout counts as none
    DayDb x;
    if(!x.open(into, day, false)) return 0;
    uint64_t q = x.commit ? x.commit->last_seq : 0;
    x.close();
    return q;
  };
  ops.remake = [&](uint32_t d) { std::error_code ec; fs::remove_all(into + "/" + osart::day_text(d), ec); };
  ops.append = [&](uint32_t d, const std::vector<std::vector<unsigned char>> &recs) {
    // 11/20/2026: a copy day of the old index layout (seq() said 0, so RECS start at seq 1): made again from them
    std::string dd = into + "/" + osart::day_text(d);
    if(fs::exists(dd + "/commit.bin") && day_version(dd) != REALTIME_DAY_VERSION) {
      std::cerr << "osa_ingest apply: " << dd << ": an older index layout: made again from the records\n";
      std::error_code ec; fs::remove_all(dd, ec);
    }
    DayDb x;
    if(!x.open(into, osart::day_text(d), true)) return false;
    size_t n = 0;
    for(auto &b : recs) {
      uint32_t dn; RecordHeader h; std::string payload; Tickers t; Sources so;
      if(!osart::decode(b, dn, h, payload, t, so) || h.seq != x.seq + 1) break;
      if(!x.append(h, payload, t, so)) { x.close(); return false; }
      if(++n % 2000 == 0 && n < recs.size()) x.publish();
    }
    // 11/20/2026 (review): the batch's last publish is durable even with --no-sync (OSA_APPLY_FAST): the apply
    // position saved after it never points past records a crash could lose (no silent seq gap)
    bool keep = DayStore::durable;
    DayStore::durable = true;
    if(x.dirty) x.publish();
    DayStore::durable = keep;
    x.close();
    return true;
  };
  std::error_code ec;
  fs::create_directories(into, ec);
  return osart::seq_apply_spool(spool, into, ops, secs, g_stop);
}

// ---- 11/19/2026: the replication's checks and fills (osa_realtime_repl.h) ----
// The nightly check: the primary's day (ROOT, else db/realtime, else the archive) against the copy's in INTO -
// every record the same bytes in the same order, and the copy's indexes sound (verify())
static int repl_check(const std::string &root, const std::string &into, const std::string &day) {
  std::unique_ptr<DayStore> a = open_day(root, day);
  DayDb b;
  json j = {{"day", day}};
  if(!a) { j["error"] = "no primary day"; std::cout << j.dump() << "\n"; return 1; }
  if(!b.open(into, day, false)) { j["error"] = "no copy day"; std::cout << j.dump() << "\n"; return 1; }
  std::vector<std::string> ra, rb;
  a->for_each([&](const RecordHeader &h, const std::string &p) { ra.push_back(std::string((const char *)&h, sizeof h) + p); });
  b.for_each([&](const RecordHeader &h, const std::string &p) { rb.push_back(std::string((const char *)&h, sizeof h) + p); });
  std::map<int, uint64_t> ends;
  std::string v = b.verify(ends);
  size_t diff = 0;
  for(size_t i = 0; i < std::min(ra.size(), rb.size()); i++) if(ra[i] != rb[i]) diff++;
  bool ok = ra.size() == rb.size() && diff == 0 && v.empty();
  j["primary"] = ra.size(); j["copy"] = rb.size(); j["different"] = diff; j["copy_sound"] = v.empty() ? json(true) : json(v);
  j["equal"] = ok;
  std::cout << j.dump() << "\n";
  return ok ? 0 : 1;
}

// The source file paths by index (ROOT/sources.json), for record_keys
static std::map<int, std::string> source_paths(const std::string &root) {
  std::map<int, std::string> paths;
  std::ifstream in(root + "/sources.json");
  json s = in ? json::parse(in, nullptr, false) : json();
  if(s.is_object() && s.contains("sources"))
    for(auto &e : s["sources"]) if(e.contains("index") && e.contains("path")) paths[e["index"].get<int>()] = e["path"].get<std::string>();
  return paths;
}

// The first fill of the root: every record of FROM..TO (the keys made again from each record, as --rebuild-index)
static int repl_fill_days(const std::string &root, const std::string &from, const std::string &to, osaoodb::ReplRoot &repl,
                          bool trades_only) {
  std::map<int, std::string> paths = source_paths(root);
  size_t n = 0, days = 0, unknown = 0;
  for(std::string d = from; d <= to && !g_stop; d = day_after(d)) {
    uint32_t dn = osart::day_number(d);
    std::unique_ptr<DayStore> st = open_day(root, d);
    if(!st || !dn) continue;
    uint64_t last = 0, recs = 0, first = 0;
    size_t k = 0;
    st->for_each([&](const RecordHeader &h, const std::string &payload) {
      Tickers t; Sources so;
      auto p = paths.find(h.src_file);
      if(!record_keys(h, payload, p == paths.end() ? std::string() : p->second, t, so)) { unknown++; return; }
      if(trades_only && h.kind != KIND_TRADE_EVENT) return;
      auto ob = DayDb::repl_object(dn, h, payload, t, so);
      repl.put(ob.first, osart::rt_id(dn, h.seq), ob.second.data(), (uint32_t)ob.second.size());
      if(h.seq == 1) first = osart::fingerprint(h, osaplat::file_id(st->dir + "/events.gxd"));
      last = h.seq; recs++;
      if(++k % 2000 == 0) repl.commit();
    });
    // 11/20/2026 (review): a trades-only fill sends no day mark: its count and first record are not the day's (the
    // standby would take the day as made again and drop it); the trade objects are records it already has by seq
    if(!trades_only) {
      osart::ReplDayMark m{osart::RT_MARK_MAGIC, dn, last, recs, first};
      repl.put("days", dn, &m, sizeof m);
    }
    repl.commit();
    n += k; days++;
  }
  int pr = repl.pump();
  std::cout << "osa_ingest: " << n << " records of " << days << " days in " << repl.root() << " (pump " << pr << ")"
            << (unknown ? ", " + std::to_string(unknown) + " of a kind without keys" : std::string()) << "\n";
  return repl.errors() || unknown ? 1 : 0;
}

static bool g_ship_log_ignored = false;


// 11/19/2026: realtime/trade/v1 for a trade event (osa_oodb/setup_vector.h), from the market bar store at VAR/osa_market
// (read only): a placed entry or a refusal, with its ticker, side and time. The bars are read once per ticker and day
// and kept for the process (a few tickers a day)
static std::function<bool(const RecordHeader &, const std::string &, std::vector<float> &)> make_trade_vec(const std::string &mroot) {
  // 11/20/2026 (review): the minute bars are read again at every event (a trade event is rare: tens a day), so a
  // later event sees the bars that closed since; only the event day's minute store stays open (another day's is
  // closed); a store that is not there yet is tried again a minute later; the daily bars per ticker are kept for the
  // event's day only (earlier days do not change during it)
  struct Cache {
    std::string root;
    std::string mday;
    std::unique_ptr<osamkt::BarStore> minute;
    time_t minute_tried = 0;
    std::unique_ptr<osamkt::BarStore> daily;
    time_t daily_tried = 0;
    std::string dday;
    std::map<std::string, std::vector<osavec::DailyBar>> d;
  };
  auto c = std::make_shared<Cache>();
  c->root = mroot;
  return [c](const RecordHeader &h, const std::string &payload, std::vector<float> &out) {
    json j = json::parse(payload, nullptr, false);
    if(!j.is_object()) return false;
    std::string ev = jstr(j, "event");
    const json *in = j.contains("intent") && j["intent"].is_object() ? &j["intent"] : &j;
    std::string ticker = jstr(*in, "ticker"), side = jstr(*in, "side"), purpose = jstr(*in, "purpose");
    if(ticker.empty() || !((ev == "placed" && (purpose.empty() || purpose == "entry")) || ev == "refused")) return false;
    int64_t t = h.event_us / 1000000;
    if(t <= 0) return false;
    time_t tt = (time_t)t;
    struct tm et{};
    localtime_r(&tt, &et);
    char dbuf[16];
    strftime(dbuf, sizeof(dbuf), "%Y-%m-%d", &et);
    std::string day = dbuf;
    std::error_code ec;
    time_t now = time(nullptr);
    if(c->mday != day) { c->minute.reset(); c->mday = day; c->minute_tried = 0; }
    if(!c->minute && now - c->minute_tried >= 60) {
      c->minute_tried = now;
      auto st = std::make_unique<osamkt::BarStore>();
      std::string err;
      if(fs::exists(c->root + "/minute/" + day + "/bars.gxd", ec) && st->open(c->root + "/minute/" + day, day, false, err)) c->minute = std::move(st);
    }
    std::vector<osavec::MinuteBar> mv;
    {
      std::vector<osamkt::Bar> v;
      if(c->minute && osamkt::read_retry(*c->minute, ticker, osamkt::KIND_MINUTE, 0, v) == 0)
        for(auto &b : v) mv.push_back({b.t, b.o, b.h, b.l, b.c, b.v});
    }
    if(c->dday != day) { c->d.clear(); c->dday = day; }
    if(!c->daily && now - c->daily_tried >= 60) {
      c->daily_tried = now;
      auto st = std::make_unique<osamkt::BarStore>();
      std::string err;
      if(fs::exists(c->root + "/daily/bars.gxd", ec) && st->open(c->root + "/daily", "daily", false, err)) c->daily = std::move(st);
    }
    if(!c->d.count(ticker) && c->daily) {
      std::vector<osavec::DailyBar> dv;
      std::vector<osamkt::Bar> v;
      if(osamkt::read_retry(*c->daily, ticker, osamkt::KIND_DAILY, 0, v) == 0)
        for(auto &b : v) dv.push_back({b.t, b.o, b.h, b.l, b.c, b.v});
      c->d[ticker] = std::move(dv);
    }
    static const std::vector<osavec::DailyBar> none;
    auto di = c->d.find(ticker);
    double price = std::nan("");
    if(in->contains("limit_price") && (*in)["limit_price"].is_number()) price = (*in)["limit_price"].get<double>();
    else if(j.contains("price") && j["price"].is_number()) price = j["price"].get<double>();
    int dir = side == "BUY" ? 1 : side == "SELL" || side == "SHORT" ? -1 : 0;
    out = osavec::trade_setup_vector(mv, di == c->d.end() ? none : di->second, osamkt::ymd_int(day), t, price, dir);
    return true;
  };
}


// The K trade events nearest a trade event's realtime/trade/v1 vector (DAY, SEQ), from a node no process holds (the
// standby's stopped copy hub, or a primary hub while it is stopped): JSON lines {day, seq, distance, ticker, event}
static int repl_similar_trade(const std::string &root, const std::string &conf, const std::string &day, uint64_t seq,
                              unsigned k) {
  datareel::gxObjReplConfig cfg;
  if(!conf.empty()) {
    std::ifstream in(conf);
    std::string line;
    while(std::getline(in, line)) {
      std::istringstream ss(line);
      std::string a, b;
      if(ss >> a) { std::getline(ss, b); size_t x = b.find_first_not_of(" \t"); cfg.Set(a, x == std::string::npos ? "" : b.substr(x)); }
    }
  }
  if(cfg.index.empty()) cfg.index = osaoodb::node_index_config();
  cfg.log = [](const std::string &) {};
  datareel::gxObjRepl node;
  int rc = node.Open(root, cfg, datareel::gxObjRepl::COPY);
  if(rc == 4) rc = node.Open(root, cfg, datareel::gxObjRepl::PRIMARY);
  if(rc != 0) { std::cerr << "osa_ingest: " << node.Error() << "\n"; return 2; }
  const std::string DB = osaoodb::node_db("realtime", "trades");
  std::vector<unsigned char> b;
  uint32_t dn; RecordHeader h; std::string line; Tickers t; Sources so; std::vector<float> v;
  if(node.Get(DB, osart::rt_id(osart::day_number(day), seq), b) != 0 || !osart::decode(b, dn, h, line, t, so, &v) || v.empty()) {
    std::cerr << "osa_ingest: " << day << " seq " << seq << " is not a trade event with a vector\n"; return 1;
  }
  std::vector<datareel::gxObjReplHit> hits;
  if(node.Nearest("realtime_trade_vec", v.data(), k, hits) != 0) { std::cerr << "osa_ingest: " << node.Error() << "\n"; return 1; }
  for(auto &x : hits) {
    std::vector<unsigned char> r;
    if(node.Get(DB, x.id, r) != 0 || !osart::decode(r, dn, h, line, t, so)) continue;
    json j = json::parse(line, nullptr, false);
    json o = {{"day", osart::day_text(dn)}, {"seq", h.seq}, {"distance", x.distance}};
    if(j.is_object()) {
      o["event"] = jstr(j, "event");
      const json &in = j.contains("intent") && j["intent"].is_object() ? j["intent"] : j;
      o["ticker"] = jstr(in, "ticker");
    }
    std::cout << o.dump() << "\n";
  }
  node.Close();
  return 0;
}

int main(int argc, char **argv) {
  osaplat::set_eastern_tz();
  std::string mode, day, data, var, db_arg, backend = "datareel";
  unsigned long long stamp_lsn = 0;
  std::string repl_root, repl_conf, repl_into, repl_to;
  bool repl_trades_only = false;
  uint64_t repl_seq = 0;
  unsigned repl_k = 10;
  int repl_secs = 2;
  Query q;
  for(int i = 1; i < argc; i++) {
    std::string a = argv[i];
    auto val = [&]() -> std::string {
      size_t eq = a.find('=');
      if(eq != std::string::npos) return a.substr(eq + 1);
      return i + 1 < argc ? std::string(argv[++i]) : std::string();
    };
    std::string name = a.substr(0, a.find('='));
    if(name == "--once" || name == "--follow" || name == "--recover") { mode = name.substr(2); g_writer_process = true; }
    else if(name == "--rebuild" || name == "--dump" || name == "--stats" || name == "--publish-archive" || name == "--compact-hot") {
      mode = name.substr(2); day = val();
      if(mode == "rebuild" || mode == "compact-hot") g_writer_process = true;
    }
    else if(name == "--rebuild-index") { mode = "rebuild-index"; day = val(); }   // 11/10/2026
    else if(name == "--sources") g_sources_file = val();   // 11/20/2026: --rebuild-index's sources.json (a published day)
    else if(name == "--stamp-lsn") stamp_lsn = strtoull(val().c_str(), 0, 10);   // 11/10/2026: for derived.stamp
    else if(name == "--db") db_arg = val();
    else if(name == "--no-publish") Ingest::no_publish = true;
    else if(name == "--late-days") Ingest::late_days_set_ = std::max(0, atoi(val().c_str()));
    else if(name == "--late-batch-sec") Ingest::late_batch_set_ = std::max(0, atoi(val().c_str()));
    else if(name == "--busy-wait") {                // 11/14/2026: a number of seconds 0..86400, else exit 64
      std::string v = val(); char *e = 0;
      double w = v.empty() ? -1 : strtod(v.c_str(), &e);
      if(v.empty() || !e || *e || !(w >= 0 && w <= BUSY_WAIT_MAX_S)) {
        std::cerr << "osa_ingest: --busy-wait SECONDS (0 to 86400)\n"; return 64;
      }
      g_busy_wait_s = w;
    }
    else if(name == "--data") data = val();
    else if(name == "--no-sync") DayStore::durable = false;
    else if(name == "--no-journal") DayDb::use_journal = false;
    else if(name == "--backend") backend = val();
    else if(name == "--var") var = val();
    else if(name == "--ticker") q.ticker = val();
    else if(name == "--rating") q.rating = val();
    else if(name == "--source") q.source = val();
    else if(name == "--id") q.id = val();
    else if(name == "--limit") q.limit = atol(val().c_str());
    else if(name == "--since") {
      std::string hm = val();
      struct tm t = {};
      sscanf(day.c_str(), "%4d-%2d-%2d", &t.tm_year, &t.tm_mon, &t.tm_mday);
      t.tm_year -= 1900; t.tm_mon -= 1; t.tm_isdst = -1;
      sscanf(hm.c_str(), "%2d:%2d", &t.tm_hour, &t.tm_min);
      q.since_us = (int64_t)mktime(&t) * 1000000;
    }
    else if(name == "--now") {
      std::string v = val();
      g_fixed_now_us = iso_us(v);
      if(!g_fixed_now_us) { std::cerr << "osa_ingest: --now YYYY-MM-DDTHH:MM:SSZ\n"; return 64; }
    }
    // 11/19/2026: the gxrepl ship log is gone (DataReel 7.4); a manager config that still names it is ignored, once
    else if(name == "--ship-log" || name == "--ship-log-derived") { val(); g_ship_log_ignored = true; }
    else if(name == "--ship-objects") g_ship_log_ignored = true;
    else if(name == "--repl-apply-spool") { mode = "repl-apply-spool"; repl_root = val(); }   // one node per host
    else if(name == "--repl-check") { mode = "repl-check"; day = val(); }
    else if(name == "--repl-fill") { mode = "repl-fill"; day = val(); }
    else if(name == "--repl-similar-trade") { mode = "repl-similar-trade"; day = val(); repl_seq = strtoull(val().c_str(), 0, 10); }
    else if(name == "--k") repl_k = (unsigned)std::max(1, atoi(val().c_str()));
    else if(name == "--repl-fill-trades") { mode = "repl-fill"; day = val(); repl_trades_only = true; }   // their vectors
    else if(name == "--repl-to") repl_to = val();
    else if(name == "--repl-root") repl_root = val();
    else if(name == "--repl-conf") repl_conf = val();
    else if(name == "--into") repl_into = val();
    else if(name == "--apply-secs") repl_secs = std::max(1, atoi(val().c_str()));
    else if(name == "-h" || name == "--help") { mode = "help"; }
    else { std::cerr << "osa_ingest: unknown argument " << a << "\n"; return 64; }
  }
  if(g_ship_log_ignored)
    std::cerr << "osa_ingest: --ship-log / --ship-log-derived / --ship-objects ignored: the gxrepl ship log is gone in "
                 "DataReel 7.4; the replication is the gxObjRepl root (db/objrepl/realtime)\n";
  std::string data_arg = data, var_arg = var;
  if(data.empty()) data = getenv("OSA_DATA") ? getenv("OSA_DATA") : osaplat::home() + "/osa_data";
  if(var.empty()) var = getenv("OSAvar") ? getenv("OSAvar") : data + "/var";
  // --db, else <--var>/../db, else <--data>/db, else $OSAdb / <data>/db (a test's own var or data never reaches the
  // live db/). The news store's db root follows --data when it is given (dev cores: the main data root).
  g_db_root = osadb::DbRootFor(db_arg, data_arg.empty() ? var_arg : "", data_arg, data);
  std::string root = var + "/osa_monitor/realtime";
  g_db_realtime = g_db_root + "/realtime";
  if(mode == "repl-similar-trade") {
    if(repl_root.empty() || !repl_seq) { std::cerr << "osa_ingest: --repl-similar-trade DAY SEQ --repl-root R [--repl-conf F] [--k N]\n"; return 64; }
    return repl_similar_trade(repl_root, repl_conf, day, repl_seq, repl_k);
  }
  if(mode == "repl-apply-spool") {
    if(repl_root.empty() || repl_into.empty()) { std::cerr << "osa_ingest: --repl-apply-spool SPOOL --into DIR\n"; return 64; }
    signal(SIGTERM, on_signal);
    signal(SIGINT, on_signal);
    return repl_apply_spool(repl_root, repl_into, repl_secs);
  }
  if(mode == "repl-check") {
    if(repl_into.empty()) { std::cerr << "osa_ingest: --repl-check DAY --into DIR\n"; return 64; }
    return repl_check(root, repl_into, day);
  }
  // the replication root (osa_realtime_repl.h): only when flags/replicate lists db/realtime and its objrepl.conf names
  // the copy; every writing mode sends its commits there (a failure there never stops the ingest)
  osaoodb::ReplRoot repl;
  if(g_writer_process || mode == "repl-fill") {
    repl.log = [](const std::string &m) { std::cerr << m << "\n"; };
    if(repl.open(data, "realtime", g_db_root, osart::index_config())) DayDb::repl = &repl;
    DayDb::trade_vec = make_trade_vec(var + "/osa_market");
  }
  if(mode == "repl-fill") {
    if(!DayDb::repl) { std::cerr << "osa_ingest: no replication root: " << repl.why() << "\n"; return 2; }
    return repl_fill_days(root, day, repl_to.empty() ? day : repl_to, repl, repl_trades_only);
  }
  if(mode == "rebuild-index") {                 // 11/10/2026: one folder, no ingest state
    int rc = rebuild_index(day, stamp_lsn);
    // 11/14/2026: a folder that went away while it was rebuilt (osa_ingest's late pass archives a day it reopened for
    // late lines again, a rename of the whole folder) is "later" (3), not a failure: gxrepl tries again next pass, and
    // its dead-folder sweep removes the copy's seal once the source's folder is gone
    if(rc == 1) {
      std::error_code ec;
      if(!fs::exists(fs::path(day).lexically_normal(), ec)) {
        std::cerr << "osa_ingest: --rebuild-index: " << day << " is gone (moved while it was rebuilt): later\n";
        return 3;
      }
    }
    return rc;
  }
  if(mode.empty() || mode == "help") {
    std::cout << "osa_ingest [--backend datareel|sqlite] --once | --follow | --recover | --rebuild DAY | --dump DAY [--ticker T] [--rating R] [--source S]"
                 " [--id HEX] [--since HH:MM] [--limit N] | --stats DAY | --publish-archive DAY|all | --rebuild-index DIR [--sources FILE]"
                 " | --repl-apply-spool IN --into DIR [--apply-secs N] | --repl-check DAY --into DIR"
                 " | --repl-fill DAY [--repl-to DAY]"
                 "   [--once --now ISO] [--data DIR] [--var DIR] [--db DIR] [--no-publish] [--late-days N] [--late-batch-sec N] [--busy-wait SEC]\n";
    return mode.empty() ? 64 : 0;
  }
  if(g_fixed_now_us && mode != "once") { std::cerr << "osa_ingest: --now goes with --once only\n"; return 64; }
  if(mode == "dump" || mode == "stats") return dump(root, day, q, mode == "stats");
  signal(SIGTERM, on_signal);
  signal(SIGINT, on_signal);
  if(backend != "datareel") { std::cerr << "osa_ingest: osa_prod writes the DataReel backend only (--backend datareel)\n"; return 64; }
  Ingest in(data, var, backend);
  if(!in.lock()) return 3;
  in.load_state();
  if(mode == "once") {
    in.start();
    in.start_gate();
    size_t n = in.catch_up();
    n += in.late_pass();                      // archive_old inside
    std::cout << "ingested " << n << " records\n";
    if(DayStore::commits)
      std::cerr << "osa_ingest: " << DayStore::commits << " commits, sync " << DayStore::sync_us / DayStore::commits
                << " us each\n";
    return in.torn() ? 4 : 0;
  }
  if(mode == "recover") return in.recover();
  if(mode == "follow") return in.follow();
  if(mode == "rebuild") return in.rebuild(day);
  if(mode == "compact-hot") return in.compact_hot(day);
  if(mode == "publish-archive") return in.publish_archive(day.empty() ? "all" : day);
  return 64;
}
