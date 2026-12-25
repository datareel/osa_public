// SPDX-License-Identifier: GPL-3.0-or-later
// record_db.h: RecordDb, the one object database store of osa_prod's memories (trade_memory now; the AI memory can use the
// same API later). It is DataReel's OODB (POD: a gxDatabase data file and two gxBtree indexes, every change through
// a gxdJournal), in one folder per database:
//
//   records.gxd    the records, in the order they were committed. Each is one block: a fixed head (magic, seq,
//                  CRC-32 of key + body, lengths, write time), the key, the body (for trade_memory: the JSON line).
//                  The static area holds the database head: role (primary | backup), count, last seq, last key.
//   by_seq.btx     index 0: seq -> record (the commit order; readers walk it)
//   by_key.btx     index 1: FNV-64 of the key -> record (a put of a stored key is a no-op)
//   records.jnl    the write-ahead journal: a put (record + both index keys + head) is durable as a whole or not
//                  at all; the next write replays a committed batch left by a crash
//   db.lock        flock: exclusive for every write, shared for every read. Every call opens the files, does its
//                  work and closes them before it returns (no handle is kept between calls).
//   writer.lock    flock held for its whole life by the ONE writer process (the manager): a second writer, a
//                  migrate or a repair is refused while it is held. Readers never take it.
//
// The lessons from OTT's damaged bar cache index and the old OSA's object stores (internal notes):
//   * a reader stops at the first sign of damage (an index key that goes backwards or skips a seq, a record whose
//     seq, magic or CRC does not match, a count that differs from the head) and reports it: no loop, no guess;
//   * check() compares the index with a walk of the data file; repair() rebuilds the database from the records in
//     the data file into a new folder and MOVES the old files aside to <dir>/old/<stamp>/ (never deletes);
//   * backup_to() copies the files under the shared lock (a consistent copy) for the nightly backup and for the
//     backup-first step of a promote.
//   * a backup copy (role backup) refuses put(): only apply() (replication) writes to it, until promote().
#ifndef OSA_STORE_RECORD_DB_H
#define OSA_STORE_RECORD_DB_H

#include <cstdint>
#include <string>
#include <vector>

namespace osa {

struct DbRecord {
  uint64_t seq = 0;
  std::string key, body;
};

struct DbState {
  bool exists = false;            // records.gxd is there
  std::string role = "primary";   // primary | backup
  uint64_t count = 0, last_seq = 0;
  std::string last_key;
  int64_t updated_us = 0;         // the last commit (UTC microseconds)
  bool journal_pending = false;   // a crash left a journal: the next write (or repair) replays it
};

struct DbCheck {
  bool ok = true;
  uint64_t head_count = 0, index_records = 0, data_records = 0, bad_blocks = 0;
  std::vector<std::string> problems;
  std::string summary() const;
};

// FNV-1a 64 of a string (the by_key index key)
uint64_t fnv64(const std::string &s);

class RecordDb {
public:
  // dir: the database folder (created by the first write). No file is opened here.
  explicit RecordDb(std::string dir);
  const std::string &dir() const { return dir_; }
  std::string name() const;   // the folder's name without ".oodb"

  // ---- writes (exclusive db.lock; the journal makes each one atomic) ----
  enum class Put { Added, Exists, Failed };
  // Appends key -> body as the next seq. Exists (nothing written) when the key is stored. Refused on a backup copy.
  Put put(const std::string &key, const std::string &body, std::string *why = nullptr);
  // Replays a journal a crash left (the writer calls it when it starts). true when there was nothing to do too.
  bool recover(std::string *why = nullptr);

  // ---- reads (shared db.lock; files opened for the call) ----
  bool state(DbState &s, std::string *why = nullptr) const;
  // Records with seq > after in seq order, at most limit (0: all). false with why on damage: the walk stops at once
  // ("damage: ..."), and out holds what was read before it.
  bool read_after(uint64_t after, size_t limit, std::vector<DbRecord> &out, std::string *why = nullptr) const;
  bool read_all(std::vector<DbRecord> &out, std::string *why = nullptr) const { return read_after(0, 0, out, why); }
  // 1 found, 0 not stored, -1 error (why)
  int get(const std::string &key, DbRecord &r, std::string *why = nullptr) const;

  // ---- maintenance ----
  DbCheck check() const;
  // Rebuilds from the records in the data file (valid magic + CRC, the first record of each key, in seq order,
  // renumbered 1..n when seqs were lost) and moves the old files to <dir>/old/<stamp>/. Refused while a writer holds
  // writer.lock. dry_run: report only. report: what was found and done.
  bool repair(const std::string &stamp, bool dry_run, std::string &report);
  // A consistent copy of the database files into dest (created; must not hold a database already)
  bool backup_to(const std::string &dest, std::string *why = nullptr) const;

  // ---- replication (memory_repl.h) ----
  // Backup side: records with seq last_seq+1, +2, ... (seq <= last_seq with the same key are skipped: a resend).
  // A gap, a different key at a stored seq, or a primary database refuses the whole batch.
  bool apply(const std::vector<DbRecord> &recs, std::string *why = nullptr);
  // Creates an empty database with this role, or changes the role of an existing one (promote: backup -> primary)
  bool set_role(const std::string &role, std::string *why = nullptr);

private:
  std::string dir_;
};

// The ONE writer of a database: writer.lock held (flock, non-blocking) for the life of this object.
class WriterClaim {
public:
  WriterClaim() = default;
  ~WriterClaim();
  WriterClaim(const WriterClaim &) = delete;
  WriterClaim &operator=(const WriterClaim &) = delete;
  bool claim(const std::string &dir, std::string *why = nullptr);
  bool held() const { return fd_ >= 0; }
  void release();

private:
  int fd_ = -1;
};

// true when some process holds the database's writer.lock now
bool writer_running(const std::string &dir);

// The retention of the dated backups, $OSA_PROD_DATA/backup/memory/<YYYY-MM-DD>/ (CHANGELOG A30; the one place of the
// rule: `osa memory backup --prune`, which automate/osa_maint.sh backup and the job memory_backup run):
//   * a backup at most `keep_days` days old (today - keep_days .. today, and any later date) is kept;
//   * the last backup of each calendar month (its month-end copy) is kept for good;
//   * every other dated backup may be deleted.
// Only names that are a valid YYYY-MM-DD are looked at (promote-<stamp>/, .<day>.partial/ and the rest never are).
struct BackupRetention {
  std::vector<std::string> recent, month_end, drop;   // each sorted oldest first
};
BackupRetention backup_retention(const std::vector<std::string> &days, const std::string &today, int keep_days = 30);
// The rule on the folders of `dir`: lines say what is kept and why, and what would be (purge: is) deleted. Links and
// anything not directly inside dir are never deleted. false: something could not be deleted (said in lines).
bool prune_backups(const std::string &dir, const std::string &today, int keep_days, bool purge, std::vector<std::string> &lines);

}  // namespace osa

#endif
