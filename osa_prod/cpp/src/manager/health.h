// SPDX-License-Identifier: GPL-3.0-or-later
// health.h: the manager's health checks. Each one exists because the old OSA failed that way for days unnoticed
// (docs/subsystem_review.md "Live problems found"; docs/health.md maps problem -> check -> test):
//   JobHealth    a job that fails `fail_alert_after` runs in a row (jobs.json, default 3) is flagged in the status
//                and alerted once; a good run clears it (the regression fit failed ~280 times a day for 10 days)
//   heartbeats   a service with `heartbeat_file` + `stale_sec` whose file stops changing is flagged, alerted once
//                and stopped so its restart policy starts it again (the news_db writer hung 6-24 h, alert "OK")
//   CoreWatch    a running core with >= refusal_min refusals and 0 placed entries by refusal_check_at is flagged
//                and alerted once a day (news_trader made 0 trades for 3 weeks, every entry refused)
// Settings: $OSA_PROD_DATA/etc/health.json (optional; the reviewed copy is the repo's etc/health.json), checked on
// load like every osa_prod file (unknown keys and out-of-range values refused), re-read each cycle by content hash.
#ifndef OSA_HEALTH_H
#define OSA_HEALTH_H

#include <cstdint>
#include <map>
#include <string>
#include <vector>

#include "alerts.h"
#include "json_io.h"
#include "types.h"

namespace osa {

struct HealthSettings {
  int refusal_check_minute = 11 * 60;   // "refusal_check_at": "11:00" US Eastern
  int refusal_min = 20;                 // refusals that, with 0 placed entries, flag a core
  int alert_daily_cap = 3;              // alerts.jsonl: lines per key per day
  // A182: the loop watchdog (nothing may freeze virtual trading): a cycle longer than loop_warn_sec is noted and
  // counted, one longer than loop_alert_sec is alerted (loop_stall); `osa manager ensure` (cron, every minute)
  // alerts loop_hung when the running manager's status file is older than loop_alert_sec (a cycle that never
  // returns), except in its first loop_start_grace_sec (the start replays the day)
  int loop_warn_sec = 30;
  int loop_alert_sec = 120;
  int loop_start_grace_sec = 900;
  int loop_restart_sec = 900;   // A418: `ensure` restarts a manager hung for this long (watchdog.h); 0 = never
  // A199: bars that landed after their minute was traded, alerted (warn) once a core and day from this many; a held
  // symbol with no bar for this many regular-session minutes is alerted (error) once a symbol and day
  int late_bars_alert = 5;
  int held_no_bar_min = 15;
};

bool load_health(const J &file, HealthSettings &out, std::vector<std::string> &errs);

// etc/health.json, re-read each cycle: a missing file = the defaults; a bad file keeps the last good settings
class HealthFile {
public:
  explicit HealthFile(std::string path) : path_(std::move(path)) {}
  // true when the settings changed this cycle
  bool reload(HealthSettings &s);
  const std::string &error() const { return error_; }

private:
  std::string path_, error_;
  std::uint64_t seen_ = 1;   // 1: never read (0 is "the file is missing")
};

// ---- A182: the loop watchdog ----
// The manager loop's cycle times: tick() after each cycle (seconds it took). A slow cycle is a note; a stall is
// alerted (loop_stall, the alert log's daily cap applies). status(): last, worst today (and when), slow and stall
// counts today.
class LoopWatch {
public:
  void tick(double secs, Ts now, const HealthSettings &hs, AlertLog &alerts, std::vector<std::string> &notes);
  J status() const;

private:
  std::string day_;
  double last_ = 0, max_ = 0;
  Ts max_at_ = 0;
  int slow_ = 0, stalls_ = 0;
};
// For `osa manager ensure`: the reason to alert loop_hung, or "" (not hung, or still in the start grace).
// status_age: seconds since the status file last changed (-1: none); running_for: seconds since the manager
// started (its pid file), -1 unknown.
std::string loop_hung_reason(long status_age, long running_for, const HealthSettings &hs);

// ---- (1) failure streaks ----
struct JobHealthState {
  int streak = 0;          // failed runs in a row
  int last_exit = -1;
  bool flagged = false;    // streak reached the job's fail_alert_after
  int good = 0;            // good runs in a row since the job was flagged (clear_after)
  int runs = 0, failures = 0;
};

class JobHealth {
public:
  // A run ended with `code` (0 = good). True only on the run that makes the streak reach fail_after: raise the
  // alert then (once); a good run clears the streak, and the flag after clear_after good runs in a row (1: the
  // first good run). A failure while still flagged counts in the streak but raises nothing new.
  bool on_exit(const std::string &job, int code, int fail_after, int clear_after = 1);
  const JobHealthState *get(const std::string &job) const;
  std::vector<std::string> flagged() const;
  J status() const;

private:
  std::map<std::string, JobHealthState> st_;
};

// ---- (2) heartbeats ----
// The heartbeat's age at `now`: from its last change, or from the service's start when the file is older than the
// start or missing (mtime < 0), so a freshly started service gets stale_sec to write its first beat.
long heartbeat_age(Ts started, Ts mtime, Ts now);
inline bool heartbeat_stale(Ts started, Ts mtime, int stale_sec, Ts now) {
  return stale_sec > 0 && heartbeat_age(started, mtime, now) > stale_sec;
}

// ---- (3) a core with every entry refused ----
// The refusals and the placed entry orders of one core day, from its files: refusals = the larger of the model's
// "refused" decisions (decisions.jsonl) and the risk gate's "refused" journal records (the executor's refusals
// are only in decisions, the gate's are in both: the larger avoids counting one twice); placed = journal
// "order" records with purpose entry.
void count_refusals(const std::string &day_folder, int &refusals, int &placed);
// The check itself (pure): true when this core day is newly flagged
class CoreWatch {
public:
  bool check(const std::string &core, const std::string &day, int minute, int refusals, int placed, const HealthSettings &s);
  bool flagged(const std::string &core, const std::string &day) const;
  J status(const std::string &core, const std::string &day) const;

private:
  struct Seen {
    int refusals = 0, placed = 0;
    bool flagged = false;
  };
  std::map<std::string, Seen> st_;   // core|day
};

// ---- (4) the files other programs read from OSA (the contract files) ----
// OTT (and OOA) read some OSA files by path and judge them by their mtime: a missing or too old file makes the
// reader fall back to its own fetch silently (a second feed). `osa check --contracts [ROOT]` reports each listed
// file under ROOT (the old OSA's data root, or osa_prod's staging copy) that is missing or older than its reader's limit.
struct ContractFile {
  std::string path;     // relative to the data root
  long max_age_sec = 0; // 0: only that it exists
  std::string reader;   // who reads it and why (for the report line)
};
const std::vector<ContractFile> &contract_files();   // the default list (the limits the readers use)
// One line per problem ("missing: PATH (READER)" / "stale: PATH is N min old, the limit is M min (READER)"); none
// when every file is present and fresh. A file with max_age_sec is stale when its mtime is more than that before now.
std::vector<std::string> contract_file_problems(const std::string &root, Ts now,
                                                const std::vector<ContractFile> &files = contract_files());

}  // namespace osa

#endif
