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
// learn_store.h: one day of the learning object database,
// <root>/YYYY/MM/DD/ (a DataReel 7 POD, the news database's layout):
//
//   objects.gxd    the POD data file: the LearnHead in its static
//                  area, then the persistent objects (learn_objects.h),
//                  each a gxObjectHeader + NewsLinks + typed body,
//                  written by the object's own gxPersistent Write
//                  (news_store.h: the object layer is shared)
//   by_event.btx   POD index 0: event id (FNV-64) -> object; a
//                  Decision's alias (the run's decision id) too
//   by_ticker.btx  POD index 1: ticker -> picks, decisions, snapshots,
//                  orders, fills, trades, reviews (a finding aid)
//   by_class.btx   POD index 2: class id -> its objects in time order
//   commit.bin     the seqlock commit block the readers check
//   learn.jnl      the write-ahead journal (one batch = one transaction)
//
// The batch / seqlock / DayHead-reconcile rules are the news
// database's (FORMAT.md there): the head is written inside the journal
// transaction and the writer's open moves commit.bin to it. Header only.
//
// 11/20/2026 (version 2): the three indexes use the STANDARD key
// (cpp/osa_ingest/osa_std_key.h: 40 key bytes compared as bytes, big
// endian time and seq, + the object's address as the 8-byte value), so
// DataReel 7.5's Python datareel.BTree(path, 40) reads and writes them
// as they are. A day of version 1 (the old osadb::KeyData compare) is
// refused by every open, never read with this key: it is made again
// (--build DAY --rebuild, or --import its export).
// ----------------------------------------------------------- //
#ifndef OSA_LEARN_STORE_H
#define OSA_LEARN_STORE_H

#include "news_store.h"            // the object layer: Object Write / Read / Rewrite, IxKey, NewsLinks, keys
#include "learn_objects.h"
#include "osa_std_key.h"         // the standard index key (version 2)

namespace learndb {

using IxKey = osakey::Key;        // 11/20/2026: the standard key (osa_std_key.h), not newsdb::IxKey
using newsdb::OFF_FIRST;
using newsdb::OFF_LAST;
using newsdb::OFF_NEXT;

const uint32_t LEARN_COMMIT_MAGIC = 0x434C534F;   // 'OSLC'
const uint32_t LEARN_HEAD_MAGIC = 0x484C534F;     // 'OSLH'
const uint32_t LEARN_DB_VERSION = 2;            // 2 = the standard index key (11/20/2026); 1 = osadb::KeyData

#pragma pack(push, 1)
struct LearnHead {                 // the data file's static area
  uint32_t magic, version;
  uint64_t objects, last_seq;
  int64_t root, sessions[5];
  char day[12];
};
struct LearnCommit {               // commit.bin (4096 bytes mapped)
  uint32_t magic, version;
  volatile uint64_t generation;    // odd while the writer changes the files
  uint64_t objects, last_seq;
  int64_t gxd_eof, heartbeat_us;
  int32_t writer_pid;
  char day[12];
  int64_t root, sessions[5];
};
#pragma pack(pop)

enum { IX_EVENT, IX_TICKER, IX_CLASS, IX_N };
static const char *INDEX_NAMES[IX_N] = {"by_event", "by_ticker", "by_class"};

// The index prefixes (key bytes 0-15), as version 1 made them: an event id's FNV-64 big endian, a ticker's bytes, a
// class id (2 bytes, big endian)
inline void id_prefix(osakey::StdKey &k, uint64_t id) {
  unsigned char p[8];
  osakey::put_be64(p, id);
  osakey::set_prefix(k, p, 8);
}
inline bool symbol_prefix(osakey::StdKey &k, const std::string &t) {
  if(t.empty() || t.size() > newsdb::SYMBOL_KEY_MAX) return false;
  osakey::set_prefix(k, t);
  return true;
}
inline void class_prefix(osakey::StdKey &k, int cls) {
  unsigned char p[2] = {(unsigned char)(cls >> 8), (unsigned char)cls};
  osakey::set_prefix(k, p, 2);
}

// The why of a day whose head or commit block is another version (an old index layout): refused, never read
inline std::string old_layout(uint32_t v) {
  return "the day is version " + std::to_string(v) + " (" + (v == 1 ? "the old osadb::KeyData index key" : "unknown") +
         "), this program reads version " + std::to_string(LEARN_DB_VERSION) +
         " (the standard key): make it again (osa_learn_db --build DAY --rebuild, or --import its export)";
}

inline int class_at(datareel::POD &db, int64_t at) {
  datareel::gxObjectHeader oh;
  if(!at || db.OpenDataFile()->Read(&oh, sizeof(oh), (datareel::FAU_t)at) != datareel::gxDBASE_NO_ERROR) return 0;
  __LLWORD__ c = (__LLWORD__)oh.ClassID;
  return c >= CLS_FIRST && c <= CLS_LAST ? (int)c : 0;
}

inline std::unique_ptr<Object> read_object(datareel::POD &db, int64_t at) {
  std::unique_ptr<Object> o = make_object(class_at(db, at));
  if(!o) return nullptr;
  o->Bind(&db);
  if(o->Read((datareel::FAU)at) != datareel::gxDBASE_NO_ERROR) return nullptr;
  return o;
}

class LearnStore {
public:
  std::string dir, day;
  bool writer = false, dirty = false;
  uint8_t node = 0;
  LearnCommit *commit = nullptr;
  std::string reconciled;

  ~LearnStore() { close(); }

  // 11/13/2026 (gxrepl F7): a reader of a gxrepl copy opens the day's files as one set: their ids noted before,
  // checked after (osaplat::FileIds); a swap in between: closed and opened again
  bool open_reader(const std::string &d, const std::string &date, const std::function<bool()> &once) {
    std::vector<std::string> paths{d + "/commit.bin", d + "/objects.gxd"};
    for(int i = 0; i < IX_N; i++) paths.push_back(d + "/" + INDEX_NAMES[i] + ".btx");
    for(int t = 0; t < 50; t++) {
      osaplat::FileIds before;
      before.note(paths);
      if(!once()) return false;
      if(!before.changed()) { ids_ = before; return true; }
      close();
      osaplat::sleep_ms(10);
    }
    (void)date;
    return fail("the files of " + d + " kept changing while it opened (gxrepl swaps?)");
  }

  // 11/13/2026 (gxrepl F7): an odd commit block that is not the day's commit.bin any more (a gxrepl swap
  // replaced the files): open the day again. True when it did.
  bool reopened() {
    if(writer || ids_.empty() || !ids_.changed()) return false;
    std::string d = dir, dy = day;
    close();
    // a swap renames whole files, so the day opens again at once; a few tries for a transient error (round 3, 5b:
    // a reader whose reopen fails is left closed: callers check commit, consistent() returns false)
    for(int t = 0; t < 20; t++) {
      if(open(d, dy, false)) { reopens_++; return true; }
      osaplat::sleep_ms(50);
    }
    return false;
  }

  unsigned Reopens() const { return reopens_; }

  bool open(const std::string &d, const std::string &date, bool write) {
    if(write) return open_once(d, date, write);
    return open_reader(d, date, [&]() { return open_once(d, date, false); });
  }

  bool open_once(const std::string &d, const std::string &date, bool write) {
    dir = d; day = date; writer = write;
    std::error_code ec;
    // 11/10/2026: never open a gxrepl copy that is not whole (before the journal replay changes it): stop
    if(write) osarepl::refuse_torn_copy(dir, "osa_learn_db");
    if(write) std::filesystem::create_directories(dir, ec);
    else if(!std::filesystem::exists(dir + "/objects.gxd")) return false;
    std::string jnl = dir + "/learn.jnl";
    unsigned long replayed = 0;
    if(write && std::filesystem::exists(jnl) &&
       datareel::gxdJournal::Recover(jnl.c_str(), &replayed) == datareel::gxDBASE_NO_ERROR && replayed)
      std::cerr << "osa_learn_db: " << date << ": the journal replayed " << replayed << " committed batch(es)\n";
    std::string gxd = dir + "/objects.gxd";
    bool fresh = !datareel::gxDatabase::Exists(gxd.c_str());
    if(!write && fresh) return false;
    std::string names[IX_N];
    const char *ifn[datareel::POD_MAX_INDEX];
    for(int i = 0; i < IX_N; i++) {
      names[i] = dir + "/" + INDEX_NAMES[i] + ".btx";
      ifn[i] = names[i].c_str();
      if(!fresh && !datareel::gxDatabase::Exists(ifn[i])) return fail(names[i] + " is missing: --import the day again");
    }
    datareel::gxDatabaseError err = pod_.Open(gxd.c_str(), ifn, IX_N, key_type_, newsdb::ORDER,
                                              write ? datareel::gxDBASE_READWRITE : datareel::gxDBASE_READONLY,
                                              fresh ? newsdb::STATIC_SIZE : (datareel::FAU_t)0);
    if(err != datareel::gxDBASE_NO_ERROR) return fail(gxd + ": " + datareel::gxDatabaseExceptionMessage(err));
    head_at_ = pod_.OpenDataFile()->StaticArea();
    if(!fresh) {                       // 11/20/2026: another version's indexes are never read with this key
      LearnHead h;
      if(read_head(h) && h.version != LEARN_DB_VERSION) return fail(old_layout(h.version));
    }
    if(fresh) {
      LearnHead h;
      memset(&h, 0, sizeof(h));
      h.magic = LEARN_HEAD_MAGIC; h.version = LEARN_DB_VERSION;
      strncpy(h.day, date.c_str(), sizeof(h.day) - 1);
      if(pod_.OpenDataFile()->Write(&h, sizeof(h), head_at_) != datareel::gxDBASE_NO_ERROR) return fail("no day head");
      pod_.Flush();
    }
    if(write) {
      jrnl_.reset(new datareel::gxdJournal);
      if(jrnl_->Open(jnl.c_str()) != datareel::gxDBASE_NO_ERROR) { jrnl_.reset(); return fail("learn.jnl will not open"); }
      jrnl_->Attach(pod_.OpenDataFile());
      for(int i = 0; i < IX_N; i++) jrnl_->Attach(pod_.Index(i));
    }
    commit = (LearnCommit *)map_.open(dir + "/commit.bin", 4096, write);
    if(!commit) return fail("commit.bin will not open");
    if(write) {
      if(commit->magic != LEARN_COMMIT_MAGIC) {
        memset(commit, 0, sizeof(LearnCommit));
        commit->magic = LEARN_COMMIT_MAGIC; commit->version = LEARN_DB_VERSION;
        strncpy(commit->day, date.c_str(), sizeof(commit->day) - 1);
      }
      else if(commit->version != LEARN_DB_VERSION) return fail(old_layout(commit->version));
      if(!reconcile()) return fail("the day head is unreadable");
      seq_ = commit->last_seq; objects_ = commit->objects;
      commit->writer_pid = (int32_t)osaplat::pid();
      commit->heartbeat_us = newsdb::now_us();
      osarepl::forget_seal(dir);       // opened whole as its writer: live data now, not a gxrepl copy
    } else if(commit->magic != LEARN_COMMIT_MAGIC) return fail("no commit block");
    else if(commit->version != LEARN_DB_VERSION) return fail(old_layout(commit->version));
    return true;
  }

  void close() {
    if(writer && dirty && commit) commit_batch();
    if(jrnl_) { jrnl_->Close(); jrnl_.reset(); }
    pod_.Close();
    map_.close();
    commit = nullptr;
  }

  uint64_t objects() const { return objects_; }
  datareel::POD &pod() { return pod_; }

  void begin() {
    if(dirty) return;
    commit->generation++;
    std::atomic_thread_fence(std::memory_order_seq_cst);
    dirty = true;
    if(jrnl_) jrnl_->Begin();
  }

  // Appends o as the last child of parent (0 = the root) through its own gxPersistent Write; keys its event id (and a
  // Decision's alias), its ticker and its class. Returns the address, 0 on failure.
  int64_t append(Object &o, int64_t parent) {
    begin();
    o.Bind(&pod_);
    o.node = o.node ? o.node : node;
    o.seq = ++seq_;
    o.parent = parent; o.next = o.first_child = o.last_child = 0;
    if(o.Write() != datareel::gxDBASE_NO_ERROR) { seq_--; return 0; }
    int64_t at = o.addr;
    if(parent) {
      int64_t last = 0;
      read_i64(parent + OFF_LAST, last);
      if(last) write_i64(last + OFF_NEXT, at);
      else write_i64(parent + OFF_FIRST, at);
      write_i64(parent + OFF_LAST, at);
    }
    osakey::StdKey k = osakey::make("", 0, 0, o.seq, 0, (uint64_t)at);   // the event keys: time 0
    id_prefix(k, osaid::fnv64(o.event_id)); insert(IX_EVENT, k);
    if(o.cls == CLS_DECISION && !((Decision &)o).alias.empty()) {
      id_prefix(k, osaid::fnv64(((Decision &)o).alias)); insert(IX_EVENT, k);
    }
    osakey::set_time(k, o.time_us);
    std::string t = ticker_of(o);
    if(!t.empty() && symbol_prefix(k, t)) { osakey::set_subject(k, (uint8_t)o.cls); insert(IX_TICKER, k); }
    osakey::set_subject(k, 0);
    class_prefix(k, o.cls);
    insert(IX_CLASS, k);
    objects_++;
    return at;
  }

  bool rewrite(Object &o) {
    if(!o.addr) return false;
    o.Bind(&pod_);
    begin();
    return o.Rewrite();
  }

  void set_root(int64_t root, const int64_t sessions[5]) {
    begin();
    pending_root_ = root;
    for(int i = 0; i < 5; i++) pending_sessions_[i] = sessions[i];
    have_root_ = true;
  }

  void commit_batch() {
    if(!dirty) return;
    LearnHead h;
    read_head(h);
    h.magic = LEARN_HEAD_MAGIC; h.version = LEARN_DB_VERSION;
    h.objects = objects_; h.last_seq = seq_;
    if(have_root_) { h.root = pending_root_; for(int i = 0; i < 5; i++) h.sessions[i] = pending_sessions_[i]; }
    pod_.OpenDataFile()->Write(&h, sizeof(h), head_at_);
    pod_.Flush();
    if(jrnl_) jrnl_->Commit(1);
    if(!(commit->generation & 1)) commit->generation++;
    std::atomic_thread_fence(std::memory_order_seq_cst);
    commit->objects = objects_; commit->last_seq = seq_;
    commit->gxd_eof = (int64_t)pod_.OpenDataFile()->GetEOF();
    commit->root = h.root;
    for(int i = 0; i < 5; i++) commit->sessions[i] = h.sessions[i];
    have_root_ = false;
    commit->heartbeat_us = newsdb::now_us();
    commit->writer_pid = (int32_t)osaplat::pid();
    std::atomic_thread_fence(std::memory_order_seq_cst);
    commit->generation++;
    map_.flush(4096, true);
    dirty = false;
  }

  std::unique_ptr<Object> read(int64_t addr) { return read_object(pod_, addr); }

  // The object with this event id (or a Decision with this alias), 0 when none
  int64_t find(const std::string &id) {
    osakey::StdKey k = osakey::make("", 0, 0, 0, 0, 0);
    id_prefix(k, osaid::fnv64(id));
    std::string want((char *)k.k, 16);
    IxKey key(k), cmp;
    datareel::gxBtree *ix = pod_.Index(IX_EVENT);
    for(int f = ix->PartialFind(key, cmp); f; f = ix->FindNext(key, cmp)) {
      if(memcmp(key.d.k, want.data(), 16) != 0) break;
      if(!visible(key.d)) continue;
      std::unique_ptr<Object> o = read((int64_t)osakey::value_of(key.d));
      if(!o) continue;
      if(o->event_id == id || (o->cls == CLS_DECISION && ((Decision *)o.get())->alias == id)) return o->addr;
    }
    return 0;
  }

  // The finder: objects keyed under a ticker (cls 0 = every class), oldest first
  std::vector<int64_t> find_ticker(const std::string &ticker, int cls = 0) {
    std::vector<int64_t> out;
    osakey::StdKey k = osakey::make("", 0, 0, 0, 0, 0);     // from time 0, as version 1
    if(!symbol_prefix(k, ticker)) return out;
    std::string want((char *)k.k, 16);
    IxKey key(k), cmp;
    datareel::gxBtree *ix = pod_.Index(IX_TICKER);
    for(int f = ix->PartialFind(key, cmp); f; f = ix->FindNext(key, cmp)) {
      if(memcmp(key.d.k, want.data(), 16) != 0) break;
      if(!visible(key.d) || (cls && osakey::subject_of(key.d) != cls)) continue;
      out.push_back((int64_t)osakey::value_of(key.d));
    }
    return out;
  }

  // Every object of a class, in time order
  std::vector<int64_t> find_class(int cls) {
    std::vector<int64_t> out;
    osakey::StdKey k = osakey::make("", 0, INT64_MIN, 0, 0, 0);
    class_prefix(k, cls);
    std::string want((char *)k.k, 16);
    IxKey key(k), cmp;
    datareel::gxBtree *ix = pod_.Index(IX_CLASS);
    for(int f = ix->PartialFind(key, cmp); f; f = ix->FindNext(key, cmp)) {
      if(memcmp(key.d.k, want.data(), 16) != 0) break;
      if(visible(key.d)) out.push_back((int64_t)osakey::value_of(key.d));
    }
    return out;
  }

  // --keys: every entry of index i in the index's own order (the cross-language test compares Python's walk with it)
  void each_key(int i, const std::function<void(const osakey::StdKey &)> &fn) {
    IxKey key, cmp;
    datareel::gxBtree *ix = pod_.Index(i);
    for(int f = ix->FindFirst(key); f; f = ix->FindNext(key, cmp)) fn(key.d);
  }

  void walk(const std::function<void(Object &, int)> &fn, int64_t addr = 0) {
    if(!addr) addr = writer ? (have_root_ ? pending_root_ : commit->root) : commit->root;
    walk_from(addr, 0, fn);
  }

  bool consistent(const std::function<void()> &fn) {
    for(int i = 0; i < 500; i++) {
      if(!commit && (writer || !open(dir, day, false))) return false;   // a reopen after a swap that could not open
      uint64_t g = commit->generation;
      if(g & 1) {
        if(i % 25 == 24 && reopened()) continue;   // a gxrepl swap (11/13/2026)
        osaplat::sleep_ms(2);
        continue;
      }
      std::atomic_thread_fence(std::memory_order_seq_cst);
      pod_.OpenDataFile()->TestFileHeader();
      for(int x = 0; x < IX_N; x++) pod_.Index(x)->ReadBtreeHeader();
      fn();
      std::atomic_thread_fence(std::memory_order_seq_cst);
      if(commit->generation == g) return true;
    }
    return false;
  }

  // --check: '' when sound. The tree reads through every class, sequences unique and <= last_seq, the tree's count is
  // the commit's, every event key finds its own object, every in-day reference points at an object with its event id,
  // the class index holds every object, commit.bin = the head
  std::string check() {
    std::string why;
    bool ok = consistent([&]() {
      why.clear();
      LearnHead h;
      if(!read_head(h)) { why = "no day head"; return; }
      if(h.objects != commit->objects || h.last_seq != commit->last_seq || h.root != commit->root)
        why = "commit.bin (" + std::to_string(commit->objects) + " objects) is not the day head (" +
              std::to_string(h.objects) + ")";
      std::set<uint64_t> seqs;
      uint64_t n = 0, by_class = 0;
      std::vector<std::pair<std::string, Ref>> refs;
      walk([&](Object &o, int) {
        n++;
        if(!seqs.insert(o.seq).second && why.empty()) why = "sequence " + std::to_string(o.seq) + " used twice";
        if(o.seq > commit->last_seq && why.empty()) why = "sequence " + std::to_string(o.seq) + " past the commit";
        if(why.empty() && find(o.event_id) != o.addr) why = o.event_id + ": its event key finds another object";
        struct RefList : Visitor {
          std::vector<std::pair<std::string, Ref>> &out; std::string id;
          RefList(std::vector<std::pair<std::string, Ref>> &o, const std::string &i) : out(o), id(i) {}
          void i64(const char *, int64_t &) override {} void f64(const char *, double &) override {}
          void str(const char *, std::string &) override {} void strs(const char *, std::vector<std::string> &) override {}
          void f64s(const char *, std::vector<double> &) override {}   // the news DB's number lists (none here)
          void ref(const char *, Ref &r) override { if(r.addr) out.push_back({id, r}); }
        } rl(refs, o.event_id);
        o.members(rl);
      });
      for(int c = CLS_FIRST; c <= CLS_LAST; c++) by_class += find_class(c).size();
      for(auto &r : refs) {
        if(!why.empty()) break;
        std::unique_ptr<Object> t = read(r.second.addr);
        if(!t || t->event_id != r.second.id) why = r.first + ": a reference to " + r.second.id + " points elsewhere";
      }
      if(why.empty() && n != commit->objects)
        why = "the tree holds " + std::to_string(n) + " objects, the commit says " + std::to_string(commit->objects);
      if(why.empty() && by_class != n)
        why = "the class index holds " + std::to_string(by_class) + " objects, the tree " + std::to_string(n);
    });
    if(!ok) return "the writer kept the day busy";
    return why;
  }

private:
  osaplat::FileIds ids_;               // a reader: the files it opened (open_reader)
  unsigned reopens_ = 0;

  bool fail(const std::string &why) {
    std::cerr << "osa_learn_db: " << dir << ": " << why << "\n";
    close();
    return false;
  }
  bool read_head(LearnHead &h) {
    return pod_.OpenDataFile()->Read(&h, sizeof(h), head_at_) == datareel::gxDBASE_NO_ERROR &&
           h.magic == LEARN_HEAD_MAGIC;
  }
  bool reconcile() {
    LearnHead h;
    if(!read_head(h)) return false;
    bool odd = commit->generation & 1;
    if(odd || h.objects != commit->objects || h.last_seq != commit->last_seq || h.root != commit->root) {
      reconciled = "commit block moved to the day head: " + std::to_string(h.objects) + " objects";
      std::cerr << "osa_learn_db: " << day << ": " << reconciled << "\n";
      if(!odd) commit->generation++;
      std::atomic_thread_fence(std::memory_order_seq_cst);
      commit->objects = h.objects; commit->last_seq = h.last_seq; commit->root = h.root;
      for(int i = 0; i < 5; i++) commit->sessions[i] = h.sessions[i];
      commit->gxd_eof = (int64_t)pod_.OpenDataFile()->GetEOF();
      std::atomic_thread_fence(std::memory_order_seq_cst);
      commit->generation++;
      map_.flush(4096, true);
    }
    return true;
  }
  bool visible(const osakey::StdKey &k) const { return writer || osakey::seq_of(k) <= commit->last_seq; }
  void insert(int i, const osakey::StdKey &k) { IxKey key(k), cmp; pod_.Index(i)->Insert(key, cmp); }
  bool read_i64(int64_t at, int64_t &v) {
    return pod_.OpenDataFile()->Read(&v, 8, (datareel::FAU_t)at) == datareel::gxDBASE_NO_ERROR;
  }
  bool write_i64(int64_t at, int64_t v) {
    return pod_.OpenDataFile()->Write(&v, 8, (datareel::FAU_t)at) == datareel::gxDBASE_NO_ERROR;
  }
  void walk_from(int64_t addr, int depth, const std::function<void(Object &, int)> &fn) {
    while(addr) {
      std::unique_ptr<Object> o = read(addr);
      if(!o) return;
      if(!writer && o->seq > commit->last_seq) return;
      fn(*o, depth);
      if(o->first_child) walk_from(o->first_child, depth + 1, fn);
      addr = depth == 0 ? 0 : o->next;
    }
  }

  std::unique_ptr<datareel::gxdJournal> jrnl_;
  datareel::POD pod_;
  IxKey key_type_;
  datareel::FAU_t head_at_ = 0;
  osaplat::MappedFile map_;
  uint64_t seq_ = 0, objects_ = 0;
  int64_t pending_root_ = 0, pending_sessions_[5] = {0, 0, 0, 0, 0};
  bool have_root_ = false;
};

} // namespace learndb

#endif
