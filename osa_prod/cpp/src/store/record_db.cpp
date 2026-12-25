// SPDX-License-Identifier: GPL-3.0-or-later
// record_db.cpp: RecordDb on DataReel's POD (see record_db.h for the files and the rules).
#include "record_db.h"

#include "calendar.h"

#include <fcntl.h>
#include <sys/file.h>
#include <sys/stat.h>
#include <unistd.h>

#include <algorithm>
#include <cerrno>
#include <chrono>
#include <cstring>
#include <filesystem>
#include <map>
#include <memory>
#include <set>

#include "gxbtree.h"
#include "gxcrc32.h"
#include "gxdbase.h"
#include "gxdjrnl.h"
#include "pod.h"

namespace fs = std::filesystem;
using namespace datareel;

namespace osa {

namespace {

const uint32_t HEAD_MAGIC = 0x48443253;   // 'S2DH'
const uint32_t REC_MAGIC = 0x43523253;    // 'S2RC'
const uint32_t DB_VERSION = 1;
const uint32_t ROLE_PRIMARY = 1, ROLE_BACKUP = 2;
const FAU_t STATIC_SIZE = 512;
const BtreeNodeOrder_t ORDER = 64;
const uint32_t MAX_PART = 32u << 20;      // a key or a body is at most 32 MB
enum { IX_SEQ, IX_KEY, IX_N };
const char *INDEX_FILES[IX_N] = {"by_seq.btx", "by_key.btx"};

#pragma pack(push, 1)
struct Head {                 // the data file's static area
  uint32_t magic, version, role, pad;
  uint64_t count, last_seq;
  int64_t updated_us;
  char name[32];
};
struct RecHead {              // each record block starts with it
  uint32_t magic;
  uint16_t version, flags;
  uint64_t seq;
  uint32_t crc32;             // of key + body
  uint32_t key_len, body_len, pad;
  int64_t written_us;
};
#pragma pack(pop)
static_assert(sizeof(Head) <= STATIC_SIZE, "the head must fit the static area");
static_assert(sizeof(RecHead) == 40, "RecHead must be 40 bytes");

int64_t now_us() {
  return std::chrono::duration_cast<std::chrono::microseconds>(std::chrono::system_clock::now().time_since_epoch()).count();
}

bool fail(std::string *why, const std::string &w) {
  if(why) *why = w;
  return false;
}

// The index key: 16 bytes compared as bytes (a, b big endian), then the record's address (not compared)
class Key : public DatabaseKeyB {
public:
  Key() : DatabaseKeyB(raw) { std::memset(raw, 0, sizeof raw); }
  Key(uint64_t a, uint64_t b, FAU_t at = 0) : DatabaseKeyB(raw) { set(a, b, at); }
  void set(uint64_t a, uint64_t b, FAU_t at) {
    for(int i = 0; i < 8; i++) raw[i] = static_cast<uint8_t>(a >> (56 - 8 * i));
    for(int i = 0; i < 8; i++) raw[8 + i] = static_cast<uint8_t>(b >> (56 - 8 * i));
    int64_t f = static_cast<int64_t>(at);
    std::memcpy(raw + 16, &f, 8);
  }
  uint64_t a() const { return get(0); }
  uint64_t b() const { return get(8); }
  FAU_t at() const {
    int64_t f;
    std::memcpy(&f, raw + 16, 8);
    return static_cast<FAU_t>(f);
  }
  size_t KeySize() override { return sizeof raw; }
  int CompareKey(const DatabaseKeyB &key) const override {
    int c = std::memcmp(raw, key.db_key, 16);
    return c < 0 ? -1 : c > 0 ? 1 : 0;
  }
  uint8_t raw[24];

private:
  uint64_t get(int off) const {
    uint64_t v = 0;
    for(int i = 0; i < 8; i++) v = (v << 8) | raw[off + i];
    return v;
  }
};

// An flock on a file in the database folder, released (and the file closed) when it goes
class Flock {
public:
  bool take(const std::string &path, int how, bool create, std::string *why) {
    fd_ = ::open(path.c_str(), (create ? O_CREAT : 0) | O_RDWR | O_CLOEXEC, 0644);
    if(fd_ < 0) fd_ = ::open(path.c_str(), O_RDONLY | O_CLOEXEC);   // a read-only copy: a shared lock still works
    if(fd_ < 0) return fail(why, "cannot open " + path + ": " + std::strerror(errno));
    while(::flock(fd_, how) != 0) {
      if(errno == EINTR) continue;
      std::string e = std::strerror(errno);
      ::close(fd_);
      fd_ = -1;
      return fail(why, "cannot lock " + path + ": " + e);
    }
    return true;
  }
  ~Flock() {
    if(fd_ >= 0) {
      ::flock(fd_, LOCK_UN);
      ::close(fd_);
    }
  }

private:
  int fd_ = -1;
};

std::string file(const std::string &dir, const char *name) { return (fs::path(dir) / name).string(); }

bool nonempty(const std::string &p) {
  struct stat st;
  return ::stat(p.c_str(), &st) == 0 && st.st_size > 0;
}

std::string role_name(uint32_t r) { return r == ROLE_BACKUP ? "backup" : "primary"; }

// One open of the database's files for the length of one call
class Pod {
public:
  ~Pod() { close(); }

  // write: recover a journal left by a crash, create the files when new (with the given role), attach the journal
  bool open(const std::string &dir, bool write, uint32_t create_role, std::string *why) {
    dir_ = dir;
    write_ = write;
    std::string gxd = file(dir, "records.gxd"), jnl = file(dir, "records.jnl");
    std::string names[IX_N];
    const char *ifn[POD_MAX_INDEX];
    for(int i = 0; i < IX_N; i++) {
      names[i] = file(dir, INDEX_FILES[i]);
      ifn[i] = names[i].c_str();
    }
    bool fresh = !gxDatabase::Exists(gxd.c_str());
    if(!write) {
      if(fresh) return fail(why, "no database");
      if(nonempty(jnl)) return fail(why, "a write was interrupted (records.jnl holds a batch): the writer replays it at its next "
                                         "write, or run repair");
    }
    if(!fresh)
      for(int i = 0; i < IX_N; i++)
        if(!gxDatabase::Exists(ifn[i])) return fail(why, "damage: " + std::string(INDEX_FILES[i]) + " is missing (run repair)");
    if(write && nonempty(jnl)) {
      unsigned long n = 0;
      if(gxdJournal::Recover(jnl.c_str(), &n) != gxDBASE_NO_ERROR)
        return fail(why, std::string("the journal will not replay: ") + gxdJournal::RecoverError());
    }
    gxDatabaseError err = pod_.Open(gxd.c_str(), ifn, IX_N, key_, ORDER, write ? gxDBASE_READWRITE : gxDBASE_READONLY,
                                    fresh ? STATIC_SIZE : static_cast<FAU_t>(0));
    if(err != gxDBASE_NO_ERROR) return fail(why, "cannot open " + gxd + ": " + gxDatabaseExceptionMessage(err));
    open_ = true;
    head_at_ = pod_.OpenDataFile()->StaticArea();
    if(fresh) {
      std::memset(&head_, 0, sizeof head_);
      head_.magic = HEAD_MAGIC;
      head_.version = DB_VERSION;
      head_.role = create_role;
      std::string n = fs::path(dir).filename().string();
      std::strncpy(head_.name, n.c_str(), sizeof head_.name - 1);
      if(pod_.OpenDataFile()->Write(&head_, sizeof head_, head_at_) != gxDBASE_NO_ERROR) return fail(why, "cannot write the head");
      pod_.Flush();
    } else if(!read_head(why)) {
      return false;
    }
    if(write) {
      jrnl_.reset(new gxdJournal);
      if(jrnl_->Open(jnl.c_str()) != gxDBASE_NO_ERROR) {
        jrnl_.reset();
        return fail(why, "records.jnl will not open");
      }
      jrnl_->Attach(pod_.OpenDataFile());
      for(int i = 0; i < IX_N; i++) jrnl_->Attach(pod_.Index(i));
    }
    return true;
  }

  bool read_head(std::string *why) {
    if(pod_.OpenDataFile()->Read(&head_, sizeof head_, head_at_) != gxDBASE_NO_ERROR) return fail(why, "damage: the head is unreadable");
    if(head_.magic != HEAD_MAGIC) return fail(why, "damage: the head's magic is wrong (not a RecordDb, or overwritten)");
    if(head_.version != DB_VERSION) return fail(why, "the database is format version " + std::to_string(head_.version));
    return true;
  }

  void close() {
    if(jrnl_) {
      if(jrnl_->InTransaction()) jrnl_->Rollback();
      jrnl_->Close();
      jrnl_.reset();
    }
    if(open_) pod_.Close();
    open_ = false;
  }

  gxDatabase *f() { return pod_.OpenDataFile(); }
  gxBtree *ix(int i) { return pod_.Index(i); }
  Head &head() { return head_; }

  // Reads the record at an address (check: magic, lengths inside the file, CRC)
  bool read_rec(FAU_t at, DbRecord &r, std::string *why) {
    RecHead h;
    FAU_t eof = static_cast<FAU_t>(f()->GetEOF());
    if(at <= 0 || at + static_cast<FAU_t>(sizeof h) > eof) return fail(why, "an address outside the data file");
    if(f()->Read(&h, sizeof h, at) != gxDBASE_NO_ERROR) return fail(why, "a record head is unreadable");
    if(h.magic != REC_MAGIC) return fail(why, "a record's magic is wrong");
    if(h.key_len > MAX_PART || h.body_len > MAX_PART ||
       at + static_cast<FAU_t>(sizeof h + h.key_len + h.body_len) > eof)
      return fail(why, "a record's length runs past the data file");
    std::string buf(h.key_len + h.body_len, '\0');
    if(!buf.empty() && f()->Read(&buf[0], static_cast<__ULWORD__>(buf.size()), at + static_cast<FAU_t>(sizeof h)) != gxDBASE_NO_ERROR)
      return fail(why, "a record is unreadable");
    if(static_cast<uint32_t>(calcCRC32(buf.data(), static_cast<unsigned>(buf.size()))) != h.crc32)
      return fail(why, "a record's CRC does not match (seq " + std::to_string(h.seq) + ")");
    r.seq = h.seq;
    r.key = buf.substr(0, h.key_len);
    r.body = buf.substr(h.key_len);
    return true;
  }

  // Appends one record as seq inside the open transaction; the head is updated in memory and written
  bool append(uint64_t seq, const std::string &key, const std::string &body, std::string *why) {
    RecHead h;
    std::memset(&h, 0, sizeof h);
    h.magic = REC_MAGIC;
    h.version = 1;
    h.seq = seq;
    h.key_len = static_cast<uint32_t>(key.size());
    h.body_len = static_cast<uint32_t>(body.size());
    h.written_us = now_us();
    std::string kb = key + body;
    h.crc32 = static_cast<uint32_t>(calcCRC32(kb.data(), static_cast<unsigned>(kb.size())));
    std::string blk(reinterpret_cast<const char *>(&h), sizeof h);
    blk += kb;
    FAU_t at = f()->Alloc(static_cast<__ULWORD__>(blk.size()));
    if(!at) return fail(why, "cannot allocate a record");
    if(f()->Write(blk.data(), static_cast<__ULWORD__>(blk.size()), at) != gxDBASE_NO_ERROR) return fail(why, "cannot write a record");
    Key ks(seq, 0, at), kk(fnv64(key), 0, at), cmp;
    if(!ix(IX_SEQ)->Insert(ks, cmp)) return fail(why, "cannot index seq " + std::to_string(seq));
    if(!ix(IX_KEY)->Insert(kk, cmp)) return fail(why, "cannot index the key of seq " + std::to_string(seq));
    head_.count++;
    head_.last_seq = seq;
    head_.updated_us = h.written_us;
    return write_head(why);
  }

  bool write_head(std::string *why) {
    if(f()->Write(&head_, sizeof head_, head_at_) != gxDBASE_NO_ERROR) return fail(why, "cannot write the head");
    return true;
  }

  // 1 stored (r), 0 not, -1 error
  int find_key(const std::string &key, DbRecord &r, std::string *why) {
    Key k(fnv64(key), 0), cmp;
    if(!ix(IX_KEY)->Find(k, cmp)) return 0;
    if(!read_rec(k.at(), r, why)) {
      if(why) *why = "damage: by_key names a bad record: " + *why;
      return -1;
    }
    if(r.key != key) {
      if(why) *why = "two keys share one FNV-64 hash: " + key + " and " + r.key;
      return -1;
    }
    return 1;
  }

  bool begin(std::string *why) { return jrnl_->Begin() == gxDBASE_NO_ERROR ? true : fail(why, "cannot begin a journal batch"); }
  bool commit(std::string *why) {
    if(jrnl_->Commit(1) != gxDBASE_NO_ERROR) {
      jrnl_->Rollback();
      return fail(why, "the journal commit failed (rolled back)");
    }
    return true;
  }
  void rollback() {
    if(jrnl_ && jrnl_->InTransaction()) jrnl_->Rollback();
  }

private:
  std::string dir_;
  bool write_ = false, open_ = false;
  POD pod_;
  Key key_;
  std::unique_ptr<gxdJournal> jrnl_;
  FAU_t head_at_ = 0;
  Head head_{};
};

// Walks by_seq from seq > after: every key one more than the last, each record's seq the key's, the count the head's
bool walk(Pod &p, uint64_t after, size_t limit, std::vector<DbRecord> &out, std::string *why) {
  const Head &h = p.head();
  gxBtree *ix = p.ix(IX_SEQ);
  Key k, cmp;
  int found;
  if(after == 0) {
    found = ix->FindFirst(k);
  } else {
    k.set(after, 0, 0);
    if(!ix->Find(k, cmp)) {
      if(after >= h.last_seq) return true;   // nothing newer
      return fail(why, "damage: by_seq has no key for seq " + std::to_string(after));
    }
    found = ix->FindNext(k, cmp);
  }
  uint64_t prev = after, n = 0;
  uint64_t cap = h.count + 2;   // never more steps than the head's count: a damaged index cannot loop
  while(found) {
    uint64_t seq = k.a();
    if(seq <= prev) return fail(why, "damage: by_seq goes backwards (seq " + std::to_string(seq) + " after " + std::to_string(prev) + ")");
    if(seq != prev + 1) return fail(why, "damage: by_seq skips from seq " + std::to_string(prev) + " to " + std::to_string(seq));
    if(seq > h.last_seq) return fail(why, "damage: by_seq has seq " + std::to_string(seq) + " past the head's last " + std::to_string(h.last_seq));
    if(++n > cap) return fail(why, "damage: by_seq has more keys than the head's count");
    DbRecord r;
    std::string w;
    if(!p.read_rec(k.at(), r, &w)) return fail(why, "damage at seq " + std::to_string(seq) + ": " + w);
    if(r.seq != seq) return fail(why, "damage: by_seq key " + std::to_string(seq) + " points at the record of seq " + std::to_string(r.seq));
    out.push_back(std::move(r));
    prev = seq;
    if(limit && out.size() >= limit) return true;
    found = ix->FindNext(k, cmp);
  }
  if(prev != h.last_seq) return fail(why, "damage: by_seq ends at seq " + std::to_string(prev) + ", the head says " + std::to_string(h.last_seq));
  return true;
}

// Every valid record block of the data file (the repair's source), in file order
void scan_blocks(Pod &p, std::vector<DbRecord> &recs, uint64_t &bad) {
  gxDatabase *f = p.f();
  FAU_t eof = static_cast<FAU_t>(f->GetEOF());
  uint64_t steps = 0;
  for(FAU_t at = f->FindFirstObject(); at && at < eof; at = f->FindNextObject(at)) {
    if(++steps > (1ull << 32)) break;
    DbRecord r;
    if(p.read_rec(at, r, nullptr)) recs.push_back(std::move(r));
    else bad++;
  }
}

}  // namespace

uint64_t fnv64(const std::string &s) {
  uint64_t h = 1469598103934665603ull;
  for(unsigned char c : s) {
    h ^= c;
    h *= 1099511628211ull;
  }
  return h;
}

std::string DbCheck::summary() const {
  std::string s = ok ? "ok" : "DAMAGED";
  s += ": head " + std::to_string(head_count) + ", index " + std::to_string(index_records) + ", data file " +
       std::to_string(data_records) + " records";
  if(bad_blocks) s += ", " + std::to_string(bad_blocks) + " bad blocks";
  for(const std::string &p : problems) s += "\n  " + p;
  return s;
}

RecordDb::RecordDb(std::string dir) : dir_(std::move(dir)) {}

std::string RecordDb::name() const {
  std::string n = fs::path(dir_).filename().string();
  if(n.size() > 5 && n.substr(n.size() - 5) == ".oodb") n.resize(n.size() - 5);
  return n;
}

RecordDb::Put RecordDb::put(const std::string &key, const std::string &body, std::string *why) {
  if(key.empty()) return fail(why, "an empty key"), Put::Failed;
  std::error_code ec;
  fs::create_directories(dir_, ec);
  Flock lk;
  if(!lk.take(file(dir_, "db.lock"), LOCK_EX, true, why)) return Put::Failed;
  Pod p;
  if(!p.open(dir_, true, ROLE_PRIMARY, why)) return Put::Failed;
  if(p.head().role != ROLE_PRIMARY) return fail(why, "a backup copy is read-only (promote it first)"), Put::Failed;
  DbRecord old;
  int f = p.find_key(key, old, why);
  if(f < 0) return Put::Failed;
  if(f == 1) return Put::Exists;
  if(!p.begin(why)) return Put::Failed;
  if(!p.append(p.head().last_seq + 1, key, body, why)) {
    p.rollback();
    return Put::Failed;
  }
  return p.commit(why) ? Put::Added : Put::Failed;
}

bool RecordDb::recover(std::string *why) {
  if(!fs::exists(file(dir_, "records.gxd"))) return true;
  Flock lk;
  if(!lk.take(file(dir_, "db.lock"), LOCK_EX, true, why)) return false;
  if(!nonempty(file(dir_, "records.jnl"))) return true;
  Pod p;
  return p.open(dir_, true, ROLE_PRIMARY, why);   // the open replays the journal
}

bool RecordDb::state(DbState &s, std::string *why) const {
  s = DbState();
  if(!fs::exists(file(dir_, "records.gxd"))) return true;
  s.exists = true;
  Flock lk;
  if(!lk.take(file(dir_, "db.lock"), LOCK_SH, true, why)) return false;
  s.journal_pending = nonempty(file(dir_, "records.jnl"));
  Pod p;
  if(!p.open(dir_, false, 0, why)) return false;
  s.role = role_name(p.head().role);
  s.count = p.head().count;
  s.last_seq = p.head().last_seq;
  s.updated_us = p.head().updated_us;
  if(s.last_seq) {
    Key k(s.last_seq, 0), cmp;
    DbRecord r;
    std::string w;
    if(!p.ix(IX_SEQ)->Find(k, cmp) || !p.read_rec(k.at(), r, &w))
      return fail(why, "damage: the last record (seq " + std::to_string(s.last_seq) + ") cannot be read" + (w.empty() ? "" : ": " + w));
    s.last_key = r.key;
  }
  return true;
}

bool RecordDb::read_after(uint64_t after, size_t limit, std::vector<DbRecord> &out, std::string *why) const {
  if(!fs::exists(file(dir_, "records.gxd"))) return true;
  Flock lk;
  if(!lk.take(file(dir_, "db.lock"), LOCK_SH, true, why)) return false;
  Pod p;
  if(!p.open(dir_, false, 0, why)) return false;
  return walk(p, after, limit, out, why);
}

int RecordDb::get(const std::string &key, DbRecord &r, std::string *why) const {
  if(!fs::exists(file(dir_, "records.gxd"))) return 0;
  Flock lk;
  if(!lk.take(file(dir_, "db.lock"), LOCK_SH, true, why)) return -1;
  Pod p;
  if(!p.open(dir_, false, 0, why)) return -1;
  return p.find_key(key, r, why);
}

DbCheck RecordDb::check() const {
  DbCheck c;
  if(!fs::exists(file(dir_, "records.gxd"))) {
    c.problems.push_back("no database at " + dir_);
    c.ok = false;
    return c;
  }
  std::string why;
  Flock lk;
  if(!lk.take(file(dir_, "db.lock"), LOCK_SH, true, &why)) {
    c.ok = false;
    c.problems.push_back(why);
    return c;
  }
  Pod p;
  if(!p.open(dir_, false, 0, &why)) {
    c.ok = false;
    c.problems.push_back(why);
    return c;
  }
  c.head_count = p.head().count;
  std::vector<DbRecord> by_index;
  if(!walk(p, 0, 0, by_index, &why)) {
    c.ok = false;
    c.problems.push_back(why);
  }
  c.index_records = by_index.size();
  std::vector<DbRecord> blocks;
  scan_blocks(p, blocks, c.bad_blocks);
  c.data_records = blocks.size();
  if(c.bad_blocks) {
    c.ok = false;
    c.problems.push_back(std::to_string(c.bad_blocks) + " data blocks are not valid records");
  }
  if(c.data_records != c.head_count) {
    c.ok = false;
    c.problems.push_back("the data file holds " + std::to_string(c.data_records) + " records, the head says " + std::to_string(c.head_count));
  }
  // every key in by_key, and by_key no bigger than the head
  if(p.ix(IX_KEY)->NumKeys() != static_cast<BtreeSize_t>(c.head_count)) {
    c.ok = false;
    c.problems.push_back("by_key has " + std::to_string(static_cast<uint64_t>(p.ix(IX_KEY)->NumKeys())) + " keys, the head says " +
                         std::to_string(c.head_count));
  }
  std::set<std::string> keys;
  for(const DbRecord &r : blocks)
    if(!keys.insert(r.key).second) {
      c.ok = false;
      c.problems.push_back("key stored twice: " + r.key);
    }
  return c;
}

bool RecordDb::repair(const std::string &stamp, bool dry_run, std::string &report) {
  report.clear();
  auto say = [&](const std::string &s) { report += s + "\n"; };
  if(!fs::exists(file(dir_, "records.gxd"))) {
    say("no database at " + dir_ + ": nothing to repair");
    return false;
  }
  if(writer_running(dir_)) {
    say("refused: a writer holds " + file(dir_, "writer.lock") + " (stop the manager first)");
    return false;
  }
  if(!dry_run && fs::exists(fs::path(dir_) / "old" / stamp / "records.gxd")) {
    say("refused: " + (fs::path(dir_) / "old" / stamp).string() + " holds old files already (use another stamp)");
    return false;
  }
  std::string why;
  Flock lk;
  if(!lk.take(file(dir_, "db.lock"), LOCK_EX, true, &why)) {
    say(why);
    return false;
  }
  // the source: every valid record block (the head and the indexes are not trusted)
  std::vector<DbRecord> blocks;
  uint64_t bad = 0;
  uint32_t role = ROLE_PRIMARY;
  {
    std::string jnl = file(dir_, "records.jnl");
    if(nonempty(jnl)) {
      say("a journal batch is pending: replayed first (it is copied aside with the old files)");
      if(!dry_run) {
        std::error_code ec;
        fs::create_directories(fs::path(dir_) / "old" / stamp, ec);
        fs::copy_file(jnl, fs::path(dir_) / "old" / stamp / "records.jnl.before-replay", ec);
        unsigned long n = 0;
        if(gxdJournal::Recover(jnl.c_str(), &n) != gxDBASE_NO_ERROR) say("the journal would not replay: the records are read as they are");
      }
    }
    gxDatabase f;
    std::string gxd = file(dir_, "records.gxd");
    if(f.Open(gxd.c_str(), gxDBASE_READONLY) != gxDBASE_NO_ERROR) {
      say("refused: the data file will not open: " + gxd);
      return false;
    }
    Head h;
    if(f.Read(&h, sizeof h, f.StaticArea()) == gxDBASE_NO_ERROR && h.magic == HEAD_MAGIC) role = h.role;
    else say("the head is unreadable: the role is set to primary");
    // scan_blocks needs a Pod; walk the gxDatabase directly with the same checks
    FAU_t eof = static_cast<FAU_t>(f.GetEOF());
    for(FAU_t at = f.FindFirstObject(); at && at < eof; at = f.FindNextObject(at)) {
      RecHead rh;
      if(f.Read(&rh, sizeof rh, at) != gxDBASE_NO_ERROR || rh.magic != REC_MAGIC || rh.key_len > MAX_PART || rh.body_len > MAX_PART ||
         at + static_cast<FAU_t>(sizeof rh + rh.key_len + rh.body_len) > eof) {
        bad++;
        continue;
      }
      std::string buf(rh.key_len + rh.body_len, '\0');
      if((!buf.empty() && f.Read(&buf[0], static_cast<__ULWORD__>(buf.size()), at + static_cast<FAU_t>(sizeof rh)) != gxDBASE_NO_ERROR) ||
         static_cast<uint32_t>(calcCRC32(buf.data(), static_cast<unsigned>(buf.size()))) != rh.crc32) {
        bad++;
        continue;
      }
      DbRecord r;
      r.seq = rh.seq;
      r.key = buf.substr(0, rh.key_len);
      r.body = buf.substr(rh.key_len);
      blocks.push_back(std::move(r));
    }
    f.Close();
  }
  std::stable_sort(blocks.begin(), blocks.end(), [](const DbRecord &a, const DbRecord &b) { return a.seq < b.seq; });
  std::vector<DbRecord> keep;
  std::set<std::string> keys;
  uint64_t dups = 0;
  for(DbRecord &r : blocks) {
    if(!keys.insert(r.key).second) {
      dups++;
      continue;
    }
    keep.push_back(std::move(r));
  }
  bool renumbered = false;
  for(size_t i = 0; i < keep.size(); i++)
    if(keep[i].seq != i + 1) renumbered = true;
  say("records found in the data file: " + std::to_string(keep.size()) + " (" + std::to_string(bad) + " bad blocks skipped, " +
      std::to_string(dups) + " repeated keys skipped)");
  if(renumbered) say("seqs were not 1..n: renumbered (a backup copy of this database needs a full resend)");
  if(dry_run) {
    say("dry run: nothing changed");
    return true;
  }
  // the new database beside the old one, then the old files aside and the new ones in
  fs::path fresh = fs::path(dir_) / ("repair-" + stamp);
  std::error_code ec;
  fs::remove_all(fresh, ec);   // a leftover of a repair that stopped: our own scratch folder
  fs::create_directories(fresh, ec);
  {
    Pod p;
    if(!p.open(fresh.string(), true, role, &why)) {
      say("cannot make the new database: " + why);
      return false;
    }
    if(!p.begin(&why)) {
      say(why);
      return false;
    }
    for(size_t i = 0; i < keep.size(); i++)
      if(!p.append(i + 1, keep[i].key, keep[i].body, &why)) {
        p.rollback();
        say("cannot write the new database: " + why);
        return false;
      }
    if(!p.commit(&why)) {
      say(why);
      return false;
    }
  }
  fs::path aside = fs::path(dir_) / "old" / stamp;
  fs::create_directories(aside, ec);
  for(const char *n : {"records.gxd", "by_seq.btx", "by_key.btx", "records.jnl"}) {
    fs::path src = fs::path(dir_) / n;
    if(!fs::exists(src)) continue;
    fs::rename(src, aside / n, ec);
    if(ec) {
      say("cannot move " + src.string() + " aside: " + ec.message());
      return false;
    }
  }
  for(const char *n : {"records.gxd", "by_seq.btx", "by_key.btx"}) {
    fs::rename(fresh / n, fs::path(dir_) / n, ec);
    if(ec) {
      say("cannot move the new " + std::string(n) + " in: " + ec.message() + " (the old files are in " + aside.string() + ")");
      return false;
    }
  }
  fs::remove_all(fresh, ec);   // only the empty scratch folder (and its empty journal) is left
  say("rebuilt " + std::to_string(keep.size()) + " records; the old files are in " + aside.string());
  return true;
}

bool RecordDb::backup_to(const std::string &dest, std::string *why) const {
  if(!fs::exists(file(dir_, "records.gxd"))) return fail(why, "no database at " + dir_);
  std::error_code ec;
  if(fs::exists(fs::path(dest) / "records.gxd")) return fail(why, dest + " already holds a database");
  fs::create_directories(dest, ec);
  if(ec) return fail(why, "cannot create " + dest + ": " + ec.message());
  Flock lk;
  if(!lk.take(file(dir_, "db.lock"), LOCK_SH, true, why)) return false;
  if(nonempty(file(dir_, "records.jnl"))) return fail(why, "a write was interrupted (records.jnl): no backup of a half-replayed database");
  for(const char *n : {"records.gxd", "by_seq.btx", "by_key.btx"}) {
    fs::copy_file(fs::path(dir_) / n, fs::path(dest) / n, fs::copy_options::none, ec);
    if(ec) return fail(why, "cannot copy " + std::string(n) + ": " + ec.message());
  }
  return true;
}

bool RecordDb::apply(const std::vector<DbRecord> &recs, std::string *why) {
  std::error_code ec;
  fs::create_directories(dir_, ec);
  Flock lk;
  if(!lk.take(file(dir_, "db.lock"), LOCK_EX, true, why)) return false;
  Pod p;
  if(!p.open(dir_, true, ROLE_BACKUP, why)) return false;
  if(p.head().role != ROLE_BACKUP) return fail(why, "refused: " + dir_ + " is a primary (only a backup copy takes replicated records)");
  // check the whole batch first: a resend of stored seqs must match; then no gap
  uint64_t last = p.head().last_seq;
  std::vector<const DbRecord *> todo;
  for(const DbRecord &r : recs) {
    if(r.seq == 0) return fail(why, "refused: a record with seq 0");
    if(r.seq <= last) {
      DbRecord have;
      Key k(r.seq, 0), cmp;
      if(!p.ix(IX_SEQ)->Find(k, cmp) || !p.read_rec(k.at(), have, why)) return fail(why, "refused: stored seq " + std::to_string(r.seq) + " cannot be read");
      if(have.key != r.key || have.body != r.body)
        return fail(why, "refused: seq " + std::to_string(r.seq) + " differs from the stored one (the histories differ: resend in full)");
      continue;
    }
    uint64_t want = todo.empty() ? last + 1 : todo.back()->seq + 1;
    if(r.seq != want) return fail(why, "refused: gap: the backup is at seq " + std::to_string(todo.empty() ? last : todo.back()->seq) +
                                           ", the batch goes on at " + std::to_string(r.seq));
    todo.push_back(&r);
  }
  if(todo.empty()) return true;
  if(!p.begin(why)) return false;
  for(const DbRecord *r : todo) {
    DbRecord dup;
    if(p.find_key(r->key, dup, nullptr) == 1) {
      p.rollback();
      return fail(why, "refused: key " + r->key + " is stored already (seq " + std::to_string(dup.seq) + ")");
    }
    if(!p.append(r->seq, r->key, r->body, why)) {
      p.rollback();
      return false;
    }
  }
  return p.commit(why);
}

bool RecordDb::set_role(const std::string &role, std::string *why) {
  uint32_t r = role == "primary" ? ROLE_PRIMARY : role == "backup" ? ROLE_BACKUP : 0;
  if(!r) return fail(why, "role must be primary or backup");
  std::error_code ec;
  fs::create_directories(dir_, ec);
  Flock lk;
  if(!lk.take(file(dir_, "db.lock"), LOCK_EX, true, why)) return false;
  Pod p;
  if(!p.open(dir_, true, r, why)) return false;
  if(p.head().role == r) return true;
  if(!p.begin(why)) return false;
  p.head().role = r;
  if(!p.write_head(why)) {
    p.rollback();
    return false;
  }
  return p.commit(why);
}

// ---------------- the one writer ----------------

WriterClaim::~WriterClaim() { release(); }

void WriterClaim::release() {
  if(fd_ >= 0) {
    ::flock(fd_, LOCK_UN);
    ::close(fd_);
  }
  fd_ = -1;
}

bool WriterClaim::claim(const std::string &dir, std::string *why) {
  release();
  std::error_code ec;
  fs::create_directories(dir, ec);
  std::string p = file(dir, "writer.lock");
  int fd = ::open(p.c_str(), O_CREAT | O_RDWR | O_CLOEXEC, 0644);
  if(fd < 0) return fail(why, "cannot open " + p + ": " + std::strerror(errno));
  if(::flock(fd, LOCK_EX | LOCK_NB) != 0) {
    ::close(fd);
    return fail(why, "another process is the writer of " + dir + " (it holds writer.lock)");
  }
  std::string pid = std::to_string(::getpid()) + "\n";
  if(::ftruncate(fd, 0) == 0 && ::write(fd, pid.data(), pid.size()) < 0) {
    // the pid is only a hint for people; the lock is what counts
  }
  fd_ = fd;
  return true;
}

bool writer_running(const std::string &dir) {
  std::string p = file(dir, "writer.lock");
  int fd = ::open(p.c_str(), O_RDONLY | O_CLOEXEC);
  if(fd < 0) return false;
  bool busy = ::flock(fd, LOCK_SH | LOCK_NB) != 0;
  ::flock(fd, LOCK_UN);
  ::close(fd);
  return busy;
}

// ---- A30: the retention of the dated backups ----

BackupRetention backup_retention(const std::vector<std::string> &days, const std::string &today, int keep_days) {
  BackupRetention r;
  cal::Date t;
  if(!cal::parse_date(today, t)) return r;
  long now = static_cast<long>(cal::days_from_civil(t));
  std::vector<std::string> v;
  for(const std::string &d : days) {
    cal::Date x;
    if(d.size() == 10 && cal::parse_date(d, x) && cal::iso(x) == d) v.push_back(d);   // only YYYY-MM-DD names
  }
  std::sort(v.begin(), v.end());
  v.erase(std::unique(v.begin(), v.end()), v.end());
  for(size_t i = 0; i < v.size(); i++) {
    cal::Date x;
    cal::parse_date(v[i], x);
    long age = now - static_cast<long>(cal::days_from_civil(x));
    bool last_of_month = i + 1 == v.size() || v[i + 1].compare(0, 7, v[i], 0, 7) != 0;
    if(age <= keep_days) r.recent.push_back(v[i]);   // includes a date after today (a clock moved back): kept
    else if(last_of_month) r.month_end.push_back(v[i]);
    else r.drop.push_back(v[i]);
  }
  return r;
}

bool prune_backups(const std::string &dir, const std::string &today, int keep_days, bool purge, std::vector<std::string> &lines) {
  std::error_code ec;
  std::vector<std::string> names;
  if(!fs::is_directory(dir, ec)) {
    lines.push_back("no backup folder " + dir + ": nothing to prune");
    return true;
  }
  for(const auto &e : fs::directory_iterator(dir, ec))
    if(e.is_directory(ec) && !e.is_symlink(ec)) names.push_back(e.path().filename().string());
  BackupRetention r = backup_retention(names, today, keep_days);
  for(const std::string &d : r.recent) lines.push_back("keep " + d + " (within " + std::to_string(keep_days) + " days)");
  for(const std::string &d : r.month_end) lines.push_back("keep " + d + " (month-end, kept for good)");
  bool ok = true;
  fs::path base = fs::canonical(dir, ec);
  for(const std::string &d : r.drop) {
    fs::path p = fs::path(dir) / d;
    if(fs::is_symlink(p, ec) || fs::canonical(p, ec).parent_path() != base) {
      lines.push_back("skipped " + d + " (a link, or not inside " + dir + ")");
      ok = false;
      continue;
    }
    if(!purge) {
      lines.push_back("would delete " + d + " (older than " + std::to_string(keep_days) + " days, not a month-end; --purge deletes)");
      continue;
    }
    fs::remove_all(p, ec);
    if(ec) {
      lines.push_back("cannot delete " + d + ": " + ec.message());
      ok = false;
    } else {
      lines.push_back("deleted " + d);
    }
  }
  return ok;
}

}  // namespace osa
