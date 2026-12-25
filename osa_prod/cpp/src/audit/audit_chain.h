// SPDX-License-Identifier: GPL-3.0-or-later
// audit_chain.h: the default AuditSink (docs/audit.md), used until the shared audit code of the ocacore projects
// exists. One append-only JSON-lines file per US Eastern day, $OSA_PROD_DATA/audit/<YYYY-MM-DD>.jsonl, each record
// one line:
//   {"actor":..,"core":..,"day":..,"epoch":..,"payload":{..},"prev":"<sha256>","seq":N,"time":..,"type":..,"v":1,"hash":"<sha256>"}
// The canonical line of a record is its compact JSON (keys sorted) without "hash"; "hash" is the SHA-256 of that
// canonical line, written as the line's last field, and "prev" is the previous record's "hash". The first record of
// a day chains to the last record of the previous day file (64 zeros for the very first record). The day a record
// goes to is the US Eastern day of the write (the event's own time is in "time" / "epoch"). Before the first
// record of a day the last earlier day is sealed: a "day_seal" record {records, last_hash} closes its file.
//
// Writes: under an exclusive flock of the day file (the manager and the owner's commands may both write; the lock
// keeps one writer at a time and the chain whole), waiting at most lock_wait_ms; one write() of the line, fsync.
// A failure (no folder, no lock, a short write) raises ONE alert through AlertLog ("audit:write_failed") until a
// write succeeds again; the event is dropped and the caller goes on (trading is never stopped by the audit trail).
#ifndef OSA_AUDIT_CHAIN_H
#define OSA_AUDIT_CHAIN_H

#include <functional>
#include <memory>
#include <mutex>
#include <string>

#include "alerts.h"
#include "audit.h"

namespace osa::audit {

// SHA-256 of bytes, lower-case hex (OpenSSL's, which the build already links through DataReel)
std::string sha256_hex(const std::string &bytes);
extern const char *const kGenesis;   // 64 zeros: the "prev" of the first record ever

// The canonical line of a record (no "hash") and the full line written (canonical + "hash")
std::string canonical_line(const J &record_without_hash);
std::string chained_line(const std::string &canonical, std::string *hash_out = nullptr);

struct ChainOptions {
  std::string dir;           // $OSA_PROD_DATA/audit
  std::string alerts_path;   // $OSA_PROD_DATA/var/alerts.jsonl ("" = no alert, tests)
  int lock_wait_ms = 1000;
  std::function<Ts()> clock;   // the write time (default: the system clock)
};

class JsonlChainSink : public AuditSink {
public:
  explicit JsonlChainSink(ChainOptions o);
  void emit(const AuditEvent &e) noexcept override;
  void tick(Ts now) noexcept override;
  // Seal every day file before `day` whose last record is not a seal; false with why when one could not be sealed
  bool seal_before(const std::string &day, std::string *why = nullptr);
  const std::string &dir() const { return o_.dir; }
  int failures() const { return failures_; }   // events dropped since start
  bool alerted() const { return alerted_; }

private:
  bool append(const std::string &day, J rec, std::string *why);   // rec without seq / prev / hash
  void fail(const std::string &why, Ts now);
  ChainOptions o_;
  std::unique_ptr<AlertLog> alerts_;
  std::mutex mu_;
  std::string sealed_through_;   // days before this one are known sealed
  int failures_ = 0;
  bool alerted_ = false;
};

// osa audit verify: the chain of one day (and its link to the day before) or of every day file
struct VerifyResult {
  bool ok = true;
  int days = 0, records = 0;
  std::string file;   // the first broken file ("" when ok)
  int line = 0;       // its line (1-based; 0 = the file as a whole)
  std::string why;
  std::string text() const;   // "OK: ..." or "BROKEN <file>:<line>: <why>"
};
VerifyResult verify_day(const std::string &dir, const std::string &day);
VerifyResult verify_all(const std::string &dir);
// The day files in dir, oldest first (YYYY-MM-DD)
std::vector<std::string> audit_days(const std::string &dir);

}  // namespace osa::audit

#endif
