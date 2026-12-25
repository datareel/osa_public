// SPDX-License-Identifier: GPL-3.0-or-later
// `osa jobs check` (CHANGELOG A419): did the day's jobs run when jobs.json says they should, and are the SIP lists fresh?
// the old OSA's process check and list alarm. The failure counts (health.h) only see a run that ended badly; a job that
// was never started, or that is skipped all day because its last run hangs, left no trace anywhere.
// It reads files only: etc/jobs.json, the manager's log (also the rotated ones of the day), the lists, the manager's
// status. It writes var/job_check/<day>.json (job_check/1) and .txt, and raises
//   job_check:<job>   warn: due and never started, skipped more often than run, or skipped while its run was past
//                     its timeout_sec (stuck). A slot skipped while the job's own run is still inside its timeout is
//                     counted (overlap) but is no failure: a poll that outlasts its 1-minute slot is busy, not broken
//   list_stale:<list> warn: the session's SIP list or the gainers scan is over 15 minutes old (missing: the same)
// each once while it lasts (the last file says what was told). Failed runs are not raised again: job_fail_streak has them.
#pragma once
#include <map>
#include <string>
#include <vector>

#include "alerts.h"
#include "calendar.h"
#include "scheduler.h"
#include "types.h"

namespace osa {

constexpr int kJobSlackMin = 3;       // a slot counts as due this long after its minute
constexpr int kListStaleMin = 15;     // the old OSA's limit
constexpr int kListGraceMin = 12;     // after a session's start
constexpr int kStuckSlackSec = 60;    // a skip this long past the run's timeout_sec: the timeout stop did not end it
constexpr const char *kJobCheckName = "job_check";   // the check's own job: its exit 1 means other rows failed

struct JobDay {
  std::string job, verdict;   // PASS | WARN | FAIL
  std::string text;
  int due = 0, ran = 0, ok = 0, failed = 0, skipped = 0, missed = 0, silent = 0, before_change = 0, last_exit = -1;
  int overlap = 0;   // skipped while the job's own run (start in the log) was inside its timeout: busy, not a failure
  int stuck = 0;     // skipped while that run was past its timeout: FAIL and job_check:<job>
  bool alert = false;         // not run / skipped: raise job_check:<job>
};

// The day's job lines of the manager's log -> one row per enabled scheduled job with a slot due by `now`. changed: the
// time jobs.json was last changed: a job with no line before it may not have been in the list then
std::vector<JobDay> check_job_day(const std::vector<JobSpec> &jobs, const std::vector<std::string> &log, const cal::Date &day, Ts now, Ts changed);

// The session's lists at now: name -> what is wrong. Empty outside the sessions and in a session's first 12 minutes
std::map<std::string, std::string> stale_lists(const std::string &osa_root, Ts now);

// The manager log's lines of a day: logs/osa_manager.log and logs/old/osa_manager.log.<day>.gz, <day + 1>.gz
std::vector<std::string> manager_log_of(const std::string &prod_data, const cal::Date &day);

struct JobCheckOptions {
  std::string prod_data, osa_root;   // osa_root: where the services write (output_root.h)
  Ts now = 0;
  std::string day;                // "": today, before 04:00 yesterday
  bool lists_only = false, print_only = false;
};
// exit 0 nothing wrong (WARN rows allowed), 1 a FAIL row or a stale list, 2 jobs.json or the log can't be read
int run_job_check(const JobCheckOptions &o, std::ostream &out);

}  // namespace osa
