// SPDX-License-Identifier: GPL-3.0-or-later
// The manager's watchdog outside the manager (CHANGELOG A418), used by `osa manager ensure` (cron, every minute).
// The manager can say nothing when its own loop hangs or when it dies at each start, and the phone alerts are one of its
// jobs, so they stop with it. `ensure` is another process: it
//   - restarts a manager whose loop has not returned for loop_restart_sec (etc/health.json, default 900 s; 0 = never).
//     The same old status must have been seen for 4 minutes, so a computer that slept or a clock that jumped is no
//     reason. At most one restart in 30 minutes and 3 in 24 hours; after that it only alerts. inputs.jsonl lets the new
//     manager rebuild the day, as after any stop; jobs with survive_restart go on
//   - alerts manager_crash_loop when it had to start the manager 4 times in 15 minutes
//   - sends the phone alerts itself (the run of `osa alerts push`, with its lock, switch and read position) while the
//     manager is hung or keeps ending, or when the alert_push job has not run for 5 minutes
// State: $OSA_PROD_DATA/var/manager_watch.json (manager_ai_watch.json for the ai group). A missing or broken file starts
// empty. No program is started and no network call made here: the caller does both.
#pragma once
#include <set>
#include <string>
#include <sys/types.h>
#include <vector>

#include "health.h"
#include "types.h"

namespace osa {

constexpr long kHungSeenSec = 240;
constexpr long kRestartGapSec = 1800;
constexpr size_t kRestartsPerDay = 3;
constexpr long kCrashWindowSec = 900;
constexpr size_t kCrashStarts = 4;
constexpr long kPushStaleSec = 300;

struct WatchState {
  Ts status_time = 0;            // the status file's time when the loop was last seen hung (0: not hung)
  Ts seen_since = 0;             // since when that same time has been seen
  std::vector<Ts> restarts;      // restarts of a hung manager, the last 24 hours
  std::vector<Ts> starts;        // starts by ensure, the last 15 minutes
};

WatchState load_watch(const std::string &path);
bool save_watch(const std::string &path, const WatchState &s);

// The loop is hung (loop_hung_reason said so). status_time: the status file's time (the pid file's when there is no
// status). True when it is to be restarted now; the restart is then counted in s
bool hung_restart_due(WatchState &s, Ts status_time, const HealthSettings &hs, Ts now);
// The loop answers again
void hung_over(WatchState &s);
// ensure starts the manager. True when it has had to too often: alert manager_crash_loop
bool crash_loop_on_start(WatchState &s, Ts now);
// The alert_push job's last run (its state file's time, 0: none yet) is too old
bool push_is_stale(Ts state_time, Ts now);

// The process groups of the survive_restart runs in log_dir (<job>.run files, scheduler.h): not to be stopped with
// a hung manager
std::set<pid_t> surviving_groups(const std::string &log_dir);

}  // namespace osa
