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

// supervised_jobs.h - the every-minute OSA jobs the production SIP manager runs in place of their crontab lines
// (personal 11/24/2026 and 12/04/2026: "fold the every-minute cron jobs into the SIP/TAM/FAM managers"; the workstation was
// spending ~700 process starts a minute on cron lines, all of them at the minute boundary).
//
// The production SIP manager (sip_manager.cpp, config "supervised_jobs": true) starts each one every minute, on its own
// time limit, while its node gate allows (the same drtrade_node_gate.sh the crontab lines asked, checked once a minute
// instead of once a line) and neither it nor osa_update.sh is paused. Each job's output goes to
// $OSAdata/logs/osa_sip_job_<name>.log. The SIP manager's state.json lists the needles it runs ("supervised"), so
// osa_ready, osa_scheduled_steps and the steps' preflight count a job there as active like its crontab line.
//
// Still on cron by design: the SIP manager's own ensure (the supervisor's watchdog), the paper trader's ensure
// (halt_paper.sh / resume_paper.sh halt paper trading by prefixing that line with #HALT_), the regression managers'
// ensures (not gated: each places itself on a node and checks its peer) and the replication hub (osa_ready check 16
// reads its flock).
//
// Header only: osa_ready and osa_scheduled_steps read the list without linking the managers.
#ifndef OSA_SUPERVISED_JOBS_H
#define OSA_SUPERVISED_JOBS_H

#include <string>
#include <vector>

namespace osam {

struct SupervisedJob {
  const char *name;       // the log and state name: logs/osa_sip_job_<name>.log
  const char *label;      // osa_ready's label (its ENSURE_LINES / MANAGERS labels)
  const char *needle;     // the text of its former crontab line (the checks look for it)
  std::vector<std::string> argv;   // "{repo}" = the manager's repo
  double timeout_sec;
};

inline const std::vector<SupervisedJob> &supervised_jobs() {
  // osa_sip_job.sh: --keys sources osa_keys.sh first (the hold managers' crontab lines did), --alert NAME LOG runs
  // osa_cron_alert.sh after the job like the crontab line did
  static const std::vector<SupervisedJob> jobs = {
      {"news_manager", "news manager", "osa_news_manager.sh ensure", {"{repo}/automate/osa_news_manager.sh", "ensure"}, 120},
      {"core_engine", "core engine", "osa_core_engine.sh ensure", {"{repo}/automate/osa_core_engine.sh", "ensure"}, 120},
      {"hold_tam", "hold tam", "osa_hold_manager.sh --model tam ensure",
       {"{repo}/automate/osa_sip_job.sh", "--keys", "--", "{repo}/automate/osa_hold_manager.sh", "--model", "tam", "ensure"}, 120},
      {"hold_fam", "hold fam", "osa_hold_manager.sh --model fam ensure",
       {"{repo}/automate/osa_sip_job.sh", "--keys", "--", "{repo}/automate/osa_hold_manager.sh", "--model", "fam", "ensure"}, 120},
      {"step_runner", "step runner", "osa_scheduled_steps.sh run", {"{repo}/automate/osa_scheduled_steps.sh", "run"}, 21600},   // each step has its own timeout; the runner waits
      {"core_promote", "core promote", "osa_core.sh promote-due",
       {"{repo}/automate/osa_sip_job.sh", "--alert", "osa_core_promote", "--", "{repo}/automate/osa_core.sh", "promote-due"}, 1800},   // waits up to 300 s for cores/promotions.lock
  };
  return jobs;
}

inline const SupervisedJob *supervised_job_for(const std::string &needle) {
  for (auto &j : supervised_jobs())
    if (needle == j.needle) return &j;
  return nullptr;
}

}  // namespace osam

#endif
