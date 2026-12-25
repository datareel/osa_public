// SPDX-License-Identifier: GPL-3.0-or-later
// memory_repl.h: replication of the memory databases (RecordDb, record_db.h) to the backup node (A26; prepared,
// DISABLED until the owner turns it on).
//
// What travels is committed records, never file pages: the primary reads its records past the backup's last seq
// and sends them as batches; the backup applies them in seq order through its own journal (RecordDb::apply), so the
// backup is a database in its own right with its own indexes. No hub process and no listener: every send is one
// short run of `osa memory repl send` (the manager's job memory_repl_send, every minute), which asks the backup
// where it is and sends what it lacks; the backup side is one short `osa memory repl apply` per batch.
//
//   * near real time: each committed record goes at the next send (a minute at most), in seq order;
//   * the backup copy is read-only (role backup: RecordDb::put refuses) until promote;
//   * a gap or a restart resumes by itself: the sender always starts from the backup's own last seq; a batch that
//     would leave a gap, or that differs from what the backup holds at a seq (another history), is refused whole;
//   * promote (on takeover, on the backup node): a consistent backup copy of each database FIRST, then role primary;
//   * the match check: record count, last seq and last key per database on both sides (standby check usable).
//
// The transport is a command (ReplTarget): for the backup node, an ssh to it that runs osa there (the node trust
// the DRCM file sync already uses; the exact config is etc/replication.example.json); for tests and a local copy,
// a folder (DirTarget). The far side names its own folder: a sender only names a database (letters, digits, _ -).
#ifndef OSA_STORE_MEMORY_REPL_H
#define OSA_STORE_MEMORY_REPL_H

#include <cstdint>
#include <memory>
#include <string>
#include <vector>

#include "json_io.h"
#include "record_db.h"

namespace osa {

bool valid_db_name(const std::string &n);

J state_json(const std::string &db, const DbState &s);
bool state_from_json(const J &j, DbState &s);

// A batch as text: a head line {"type":"batch","db":..,"primary_last_seq":..,"count":..} then one line per record
// {"seq":..,"key":..,"body":..,"check":fnv64(key + "\n" + body) as hex}. false (why) when a body is not UTF-8 text.
bool make_batch(const std::string &db, uint64_t primary_last, const std::vector<DbRecord> &recs, std::string &text,
                std::string *why = nullptr);
// Parses and checks a batch (every line, every check value); then RecordDb::apply. false (why) refuses it whole.
bool apply_batch(RecordDb &backup, const std::string &db, const std::string &text, std::string *why = nullptr);

// Where the backup copies are
class ReplTarget {
public:
  virtual ~ReplTarget() {}
  virtual bool status(const std::string &db, DbState &st, std::string *why) = 0;
  virtual bool apply(const std::string &db, const std::string &batch, std::string *why) = 0;
  virtual std::string describe() const = 0;
};

// A folder holding <db>.oodb backup copies (a local backup; the tests' second node)
class DirTarget : public ReplTarget {
public:
  explicit DirTarget(std::string root) : root_(std::move(root)) {}
  bool status(const std::string &db, DbState &st, std::string *why) override;
  bool apply(const std::string &db, const std::string &batch, std::string *why) override;
  std::string describe() const override { return "folder " + root_; }

private:
  std::string root_;
};

// A command that runs `osa memory repl` on the backup node: argv + {"status"|"apply", "--db", NAME}; apply reads
// the batch on stdin. Each run is stopped after timeout_sec.
class CmdTarget : public ReplTarget {
public:
  CmdTarget(std::vector<std::string> argv, int timeout_sec = 120) : argv_(std::move(argv)), timeout_(timeout_sec) {}
  bool status(const std::string &db, DbState &st, std::string *why) override;
  bool apply(const std::string &db, const std::string &batch, std::string *why) override;
  std::string describe() const override;

private:
  std::vector<std::string> argv_;
  int timeout_;
};

// Runs argv (no shell) with input on stdin; out = stdout. Exit code (-1: could not run, -2: timed out and killed)
int run_command(const std::vector<std::string> &argv, const std::string &input, std::string &out, int timeout_sec,
                std::string *err = nullptr);

struct SendResult {
  bool ok = false;
  std::string db, error;
  uint64_t primary_last = 0, backup_before = 0, backup_after = 0, sent = 0;
  J to_json() const;
};
// Sends what the backup lacks, in batches of at most batch records, until it has every record committed when the
// send began. The primary's database must have role primary.
SendResult repl_send(const RecordDb &primary, ReplTarget &target, size_t batch = 500);

// The match check of one database: 0 OK (count, last seq and last key equal), 1 WARN (the backup is behind on the
// same history, by at most max_lag records), 2 FAIL (more behind, ahead, another history, roles wrong, unreadable).
// key_at_backup_last: the primary's key at the backup's last seq ("" when not known).
struct MatchResult {
  int level = 2;
  std::string line;
};
MatchResult repl_match(const std::string &db, const DbState &primary, const DbState &backup, const std::string &key_at_backup_last,
                       uint64_t max_lag);

// Promote on takeover (on the backup node): a consistent copy of the database into backup_dir FIRST (refused when
// the copy fails), then role primary. A database already primary is left (true, said so).
bool repl_promote(RecordDb &db, const std::string &backup_dir, bool apply, std::string &report);

}  // namespace osa

#endif
