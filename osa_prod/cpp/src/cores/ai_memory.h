// SPDX-License-Identifier: GPL-3.0-or-later
// ai_memory.h: an AI core's own learning store (docs/ai_cores.md "Memory"; CHANGELOG A23). Each AI core keeps
//   (a) its own trade records: its closed trades and their outcomes, the TradeRecord shape of trade_memory.h, this
//       core's only;
//   (b) notes: lessons the AI writes itself (markdown text);
//   (c) setups: an optional JSON document the AI maintains (setups it likes / avoids, its own fields).
// Notes and setups change only through the daily review (the AI writes them to a staging area, the code checks them
// and saves them as a new version). Every version is kept (id "<YYYY-MM-DD>_<n>"), one is current; a rollback saves
// an old version again as the newest. A version over a size cap (or setups that are not JSON) is refused and the
// current one stays.
//
// The interface is narrow on purpose: two backends implement the same calls, the files backend (FilesAiMemory, the
// default) and the OODB backend (OodbAiMemory, DataReel's object database through RecordDb, src/store/record_db.h;
// CHANGELOG A60). cores/<core>/memory/store.json chooses one per core (below). What a backend must keep:
//   * trades: add_trade is idempotent by TradeRecord::id(); trades() returns them oldest first; only records with
//     core == core() are accepted.
//   * versions: append-only; write_notes_version validates first, then stores notes + setups + a version record and
//     moves the current pointer, all or nothing; versions() oldest first; current_version() "" before the first.
//   * reviews: an append-only log, one record per daily review (log_review / reviews()); the AI trader reads it on a
//     restart so a day is reviewed once and its cost counted once.
//   * staging: stage() gives a folder holding the current notes.md / setups.json for the review run to edit (the only
//     place the AI writes); read_stage() reads them back.
//   * read_only: a store opened for another core's shared notes refuses every write.
// Layout of the files backend, $OSA_PROD_DATA/cores/<core>/memory/:
//   trades.jsonl            (a) one TradeRecord per closed trade
//   notes.md, setups.json   the current version (what the AI reads)
//   notes/<id>.md           (b) every version of the notes
//   setups/<id>.json        (c) every version of the setups ("null" when the core has none)
//   versions.jsonl          one record per version: id, day, source (review | rollback | manual | the old OSA seed), saved, bytes, note
//   current.json            {"version": "<id>"}
//   reviews.jsonl           the daily review log
//   staging/                the review run's notes.md and setups.json (cleared before each run)
// The folder stays with the core: a core promoted to production keeps its memory (it is keyed by the core's name).
//
// The OODB backend (A60) keeps everything in ONE database per core, $OSA_PROD_DATA/memory/ai_<core>.oodb (next to
// trade_memory's trades.oodb, so the nightly backup and the record replication take it as they take trades), with
// these keys in commit order:
//   trade|<TradeRecord id>   the TradeRecord JSON
//   version|<id>             {"version": <MemoryVersion>, "notes": <text>, "setups": <setups.json text, "null\n" = none>}
//                            (one put: the notes, the setups and the version record are stored all or nothing)
//   review|<n>               one review record (n = 1, 2, ...)
// The current version is the newest version record (a rollback saves an old one again as the newest). The rules
// are trade_memory's (A12, D19): one writer process per database (writer.lock; a second writer opens it read-only and
// its writes are refused with the reason; within one process every open shares the claim), a reader stops at the
// first sign of damage and reports it (error(): the store then reads as empty and refuses writes until repaired).
// The writer keeps a read view of the current state in the core's folder, the same files the AI reads on the files
// backend (notes.md, setups.json, trades.jsonl, versions.jsonl, current.json), rewritten from the database at each
// open and after each write; the code never reads it back. folder() and read_context() are the same as on files.
#ifndef OSA_AI_MEMORY_H
#define OSA_AI_MEMORY_H

#include <map>
#include <memory>
#include <set>
#include <string>
#include <vector>

#include "trade_memory.h"

namespace osa {

struct MemoryVersion {
  std::string id;       // "<YYYY-MM-DD>_<n>"
  std::string day;
  std::string source;   // review | rollback | manual | the old OSA seed
  std::string saved;    // US Eastern time it was saved
  long notes_bytes = 0, setups_bytes = 0;
  std::string note;     // e.g. "rollback of 2026-12-14_1"
  J to_json() const;
  static bool from_json(const J &j, MemoryVersion &v);
};

struct MemoryCaps {
  long max_notes_bytes = 16 * 1024;
  long max_setups_bytes = 16 * 1024;
};
MemoryCaps memory_caps(const AiSettings &ai);

class AiMemory {
public:
  virtual ~AiMemory() = default;
  virtual const std::string &core() const = 0;
  // (a) trades
  virtual bool add_trade(const TradeRecord &r, std::string *why = nullptr) = 0;
  virtual std::vector<TradeRecord> trades() const = 0;
  // (b) + (c): the current version ("" / null when none)
  virtual std::string notes() const = 0;
  virtual J setups() const = 0;
  virtual std::string current_version() const = 0;
  // A new version of `day` from the notes text and the setups text ("" = no setups); false with why when refused
  // (over a cap, empty notes, setups that are not a JSON object or list, a read-only store): the current one stays
  virtual bool write_notes_version(const std::string &day, const std::string &notes, const std::string &setups_text,
                                   const std::string &source, Ts now, std::string &id, std::string *why = nullptr) = 0;
  virtual std::vector<MemoryVersion> versions() const = 0;
  // Save version `id` again as the newest (current); false with why when it does not exist or is refused
  virtual bool rollback(const std::string &id, Ts now, std::string *why = nullptr) = 0;
  // the daily review log
  virtual bool log_review(const J &rec) = 0;
  virtual std::vector<J> reviews() const = 0;
  // the review run's staging area: prepared with the current notes / setups; its path ("" with why on failure)
  virtual std::string stage(std::string *why = nullptr) = 0;
  // the staged files read back (setups_text "" when the file is absent)
  virtual bool read_stage(std::string &notes, std::string &setups_text, std::string *why = nullptr) const = 0;
  // the folder the AI may read ("" when the backend has no folder: then the context carries everything)
  virtual std::string folder() const = 0;
  virtual const MemoryCaps &caps() const = 0;
  // a stored version's notes and setups text as saved ("null\n" when it had none); false when there is no such version
  virtual bool read_version(const std::string &id, std::string &notes, std::string &setups_text) const = 0;

  // What a decision reads (built from the calls above, the same for every backend): the current notes and setups,
  // their sizes against the caps, the newest `max_trades` own trades and the results by setup over all of them
  J read_context(int max_trades) const;
};

// The files backend; read_only: another core's memory opened for its shared notes (every write refused)
class FilesAiMemory : public AiMemory {
public:
  FilesAiMemory(std::string folder, std::string core, MemoryCaps caps, bool read_only = false);
  const std::string &core() const override { return core_; }
  bool add_trade(const TradeRecord &r, std::string *why = nullptr) override;
  std::vector<TradeRecord> trades() const override { return trades_.records(); }
  std::string notes() const override;
  J setups() const override;
  std::string current_version() const override;
  bool write_notes_version(const std::string &day, const std::string &notes, const std::string &setups_text,
                           const std::string &source, Ts now, std::string &id, std::string *why = nullptr) override;
  std::vector<MemoryVersion> versions() const override;
  bool rollback(const std::string &id, Ts now, std::string *why = nullptr) override;
  bool log_review(const J &rec) override;
  std::vector<J> reviews() const override;
  std::string stage(std::string *why = nullptr) override;
  bool read_stage(std::string &notes, std::string &setups_text, std::string *why = nullptr) const override;
  std::string folder() const override { return dir_; }
  const MemoryCaps &caps() const override { return caps_; }
  bool read_version(const std::string &id, std::string &notes, std::string &setups_text) const override;

private:
  std::string path(const std::string &rel) const;
  std::string dir_, core_;
  MemoryCaps caps_;
  bool ro_;
  TradeMemory trades_;
};

// The seed from the old OSA (CHANGELOG A29; `osa ai memory seed CORE`), read only. From the old OSA data root
// `osa_data` and the core's `osa_core`: cores/<osa_core>/agent/playbook.md, notes.md and lessons.md (markdown, each
// whole or left out), cores/<osa_core>/agent/setups.json (a JSON object or list within max_setups_kb) and the
// newest lessons of that core in var/osa_agent_learning/lessons.jsonl (kind "lesson", each text once) while the
// notes stay within 3/4 of max_notes_kb (room for the AI's own). `current_notes` (the core's current notes, "" for a
// new memory) are kept first; when they already hold the same the old OSA sections, notes = current_notes (seeded
// already). notes "" with why: nothing to import. Nothing is written anywhere.
struct MemorySeed {
  std::string notes, setups_text;   // the new version's notes and setups ("" = none)
  J sources = J::array();           // [{path, bytes, what, used, note}]
  int lessons_found = 0, lessons_used = 0;
  std::string why;
};
MemorySeed build_old_osa_seed(const std::string &osa_data, const std::string &osa_core, const MemoryCaps &caps,
                               const std::string &day, const std::string &current_notes = "");

// The OODB backend (A60). db_dir: the database folder; folder: the core's memory folder (staging, the read view).
// read_only: another core's shared notes, a CLI read, or (writer refused) a second writer: every write is refused.
class OodbAiMemory : public AiMemory, public ReplayHeldStore {
public:
  OodbAiMemory(std::string db_dir, std::string folder, std::string core, MemoryCaps caps, bool read_only = false);
  const std::string &core() const override { return core_; }
  bool add_trade(const TradeRecord &r, std::string *why = nullptr) override;
  std::vector<TradeRecord> trades() const override;
  std::string notes() const override;
  J setups() const override;
  std::string current_version() const override;
  bool write_notes_version(const std::string &day, const std::string &notes, const std::string &setups_text,
                           const std::string &source, Ts now, std::string &id, std::string *why = nullptr) override;
  std::vector<MemoryVersion> versions() const override;
  bool rollback(const std::string &id, Ts now, std::string *why = nullptr) override;
  bool log_review(const J &rec) override;
  std::vector<J> reviews() const override;
  std::string stage(std::string *why = nullptr) override;
  bool read_stage(std::string &notes, std::string &setups_text, std::string *why = nullptr) const override;
  std::string folder() const override { return dir_; }
  const MemoryCaps &caps() const override { return caps_; }
  bool read_version(const std::string &id, std::string &notes, std::string &setups_text) const override;
  const std::string &db_dir() const { return db_; }
  bool writer() const { return claim_ != nullptr; }
  // "" when the store reads; else why: damage found by the reader ("damage: ..."), or "read-only: <why>" when the
  // writer claim was refused (another process is the writer)
  std::string error() const;
  // rewrites the read view in the folder from the database (the writer only; false with why)
  bool write_view(std::string *why = nullptr) const;
  // a restart's replay of this core (trade_memory.h hold_replay_records): its trades held, then written or dropped
  void replay_commit(const std::string &core) override;
  void replay_drop(const std::string &core) override;

private:
  std::vector<TradeRecord> held_;
  struct Cache {
    bool loaded = false;
    uint64_t seq = 0, count = 0;
    std::string last_key, damage;
    std::vector<TradeRecord> trades;
    std::set<std::string> trade_ids;
    std::vector<MemoryVersion> versions;
    std::map<std::string, std::pair<std::string, std::string>> texts;   // id -> notes, setups text
    std::vector<J> reviews;
  };
  void refresh() const;
  bool can_write(std::string *why) const;
  bool put_version(const std::string &day, const std::string &notes, const std::string &setups_text, const std::string &source,
                   const std::string &note, Ts now, std::string &id, std::string *why);
  std::string db_, dir_, core_;
  MemoryCaps caps_;
  bool ro_;
  std::string claim_error_;
  std::shared_ptr<WriterClaim> claim_;
  mutable Cache c_;
};

// The backend of a core's memory (A60): cores/<core>/memory/store.json {"backend": "files" | "oodb"} (and an
// optional "description"), written by `osa memory ai-migrate`. No file means files. A file with another key, another
// backend or that is not JSON is refused: false with why, and b stays files (as trade_memory's store.json, A25).
enum class AiMemoryBackend { Files, Oodb };
const char *ai_memory_backend_name(AiMemoryBackend b);
bool parse_ai_memory_backend(const std::string &s, AiMemoryBackend &b);
bool load_ai_memory_backend(const std::string &prod_data, const std::string &core, AiMemoryBackend &b, std::string *why = nullptr);
std::string ai_memory_store_json(const std::string &prod_data, const std::string &core);
// the database: name ai_<core> (memory_repl's database name), folder $OSA_PROD_DATA/memory/ai_<core>.oodb
std::string ai_memory_db_name(const std::string &core);
std::string ai_memory_db_path(const std::string &prod_data, const std::string &core);
// true when the folder holds the files backend's own data (version history notes/ or setups/, reviews.jsonl): an
// oodb store.json is then not followed until ai-migrate has moved that data into the database
bool ai_memory_files_data(const std::string &folder);

// $OSA_PROD_DATA/cores/<core>/memory
std::string ai_memory_folder(const std::string &prod_data, const std::string &core);
// The core's memory on the backend store.json names (notes: a refused store.json, the OODB backend, a read error)
std::unique_ptr<AiMemory> open_ai_memory(const std::string &prod_data, const std::string &core, const MemoryCaps &caps,
                                         bool read_only = false, std::vector<std::string> *notes = nullptr);

// Two memories hold the same: read_context over every trade byte for byte, the versions, each version's text, the
// reviews. false with what differs first.
bool same_ai_memory(const AiMemory &a, const AiMemory &b, std::string *why = nullptr);

// osa memory ai-migrate CORE --to oodb|files (A60; the manager stopped). Copies the core's memory from its current
// backend to the other, checks that both read the same (same_ai_memory), writes store.json, then moves the old
// backend's data into $OSA_PROD_DATA/backup/memory/ai-<core>-<files|oodb>-<stamp>/ (kept, never deleted). A memory
// with no data yet becomes an empty database (or empty files). Refused (nothing switched) on any error.
struct AiMigrateResult {
  bool ok = false;
  std::string core, from, to, backup, error;
  long trades = 0, versions = 0, reviews = 0;
  J to_json() const;
};
AiMigrateResult migrate_ai_memory(const std::string &prod_data, const std::string &core, const MemoryCaps &caps,
                                  AiMemoryBackend to, const std::string &stamp);

}  // namespace osa

#endif
