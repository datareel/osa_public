// SPDX-License-Identifier: GPL-3.0-or-later
// scheduler.h: the osa_prod manager's job list. Owner rule (12/14): the crontab holds only the line that starts / ensures
// the osa_prod manager (and its @reboot); every scheduled job the old OSA ran from cron is a job here instead.
//
// One JSON file ($OSA_PROD_DATA/etc/jobs.json; the reviewed copy is the repo's etc/jobs.json):
//   {"jobs": [ {"name": "sip_plan", "command": ["osa_services", "sip", "run", "--latest"], "days": "trading",
//               "every_min": 5, "from": "04:00", "to": "20:05", "timeout_sec": 600}, ... ]}
// Times are US Eastern and know the market calendar:
//   days       "trading" (default: weekdays that are not NYSE holidays) | "weekdays" | "daily" | ["mon", "sat", ...]
//              | "before_trading" (the evening before a trading day: the next calendar day trades; A205)
//   at         ["HH:MM", "open+5", "close+5", "close-10", "post_end+10"]: open = 09:30, close = the day's close
//              (16:00, or 13:00 on an early close), post_end = the after-hours end (20:00, or 17:00)
//   every_min  N with from / to (each "HH:MM" or an anchor): every N minutes from `from` through `to`
//   kind       "scheduled" (default) or "service" (kept running; restart "always" | "on_failure" | "never")
//   timeout_sec  a scheduled run is stopped (TERM, then KILL) after this; 0 = no limit (services)
//   fail_alert_after  N failed runs in a row flag the job and raise one alert (docs/health.md); default by how often
//              it runs (A415): 1 for a job with 1 or 2 runs a day, 2 for up to 8 runs, else 3
//   survive_restart  true: a run in progress goes on when the manager stops or restarts, and the next manager takes it
//              over (its log, its timeout and its exit status as for its own runs; A416). For long jobs that run once
//              a day: a restart used to kill them, and nothing ran them again
//   heartbeat_file + stale_sec  services: a hung service (its file older than stale_sec) is flagged and restarted
//   wake_on    A250: the news bus events that run the job at once, besides its slots: "news_strong" (a news event
//              rated explode, up_lot, down_lot or dumped), "news" (any news event), "spike", "halt", "gap_plan", "any".
//              An event under 10 minutes old wakes the job on its days from wake_from to wake_to (default 04:00 to
//              20:00), at most once every wake_gap_min (default 15) and never while it runs (the wake waits, while
//              under 10 minutes old). A wake run neither takes nor moves a slot; a slot that comes due during it is
//              logged "covered" (it ran), not skipped. the old OSA: the trader's bus wake, the hold manager's event_wake.
//              A273: an event of the closed market (20:00-04:00, a weekend, a holiday) is queued: it wakes the job at
//              the next trading day's 04:00 (calendar.h news_fresh_from; its 10 minutes count from there), unless it
//              is older than wake_closed_max_h (default 96; 0: not queued) then. One wake per job, however many.
// A run never overlaps itself: a job still running when it is due again is skipped (and the skip logged).
// A due minute missed by more than `catchup_min` (default 2; the manager was down) is logged as missed, not run.
// The slots handled are kept across a restart (A204, $OSA_PROD_DATA/var/scheduler_done.json): a slot handled before the
// restart is not logged again; a slot that passed while the manager was down is logged missed once. A job's first day
// counts from when it was added or switched on (A432).
// The file is re-read every manager cycle like a core.json (docs/core_settings.md): a good change applies at once,
// a bad file keeps the last good list and is reported. See docs/manager_jobs.md.
#ifndef OSA_SCHEDULER_H
#define OSA_SCHEDULER_H

#include <sys/types.h>

#include <cstdint>
#include <functional>
#include <map>
#include <set>
#include <string>
#include <vector>

#include "calendar.h"
#include "json_io.h"
#include "types.h"

namespace osa {

enum class JobKind { Scheduled, Service };
enum class Restart { Never, OnFailure, Always };
enum class DayRule { Trading, Weekdays, Daily, List, BeforeTrading };

struct JobSpec {
  std::string name, description;
  std::vector<std::string> command;
  JobKind kind = JobKind::Scheduled;
  DayRule days = DayRule::Trading;
  std::set<int> weekdays;            // DayRule::List: 0 = Sunday .. 6
  std::vector<std::string> at;       // anchors as written
  int every_min = 0;
  std::string from, to;
  int timeout_sec = 3600;
  int catchup_min = 2;
  Restart restart = Restart::Never;
  bool enabled = true;
  std::string old_cron;         // the old OSA crontab line(s) this replaces (documentation)
  // health (cpp/src/manager/health.h): flag + alert after this many failed runs in a row
  int fail_alert_after = 3;
  int clear_after = 1;   // a flagged job is cleared after this many good runs in a row (1: the first)
  bool survive_restart = false;   // A416
  // services: a file the service touches while it works (relative to $OSA_PROD_DATA); older than stale_sec = hung
  std::string heartbeat_file;
  int stale_sec = 0;
  // A250: woken by the news bus (see wake_on above)
  std::set<std::string> wake_on;
  int wake_gap_min = 15;
  std::string wake_from = "04:00", wake_to = "20:00";
  int wake_closed_max_h = 96;   // A273: closed-market news older than this at the next session's start wakes nothing
};

// A250: a news bus event as the scheduler sees it: its time and the wake_on words it matches
struct WakeEvent {
  Ts time = 0;
  Ts fresh = 0;                    // A273: when it reaches the jobs (news_fresh_from(time): later for the closed market)
  std::set<std::string> matches;   // e.g. {"any", "news", "news_strong"}
  std::string detail;              // "news up_lot ACME: <title>"
};
// the wake_on words of a bus line (news/bus/events.jsonl): kind news -> "news" (+ "news_strong" when its rating is
// explode, up_lot, down_lot or dumped); spike, halt, gap_plan, macro by kind; an event the owner sent "owner"
// (A475); every event "any"
WakeEvent wake_event_of(const J &bus_line);

// "HH:MM" | open|close|post_end [+-N] -> the minute of that day; -1 when not valid
int resolve_anchor(const std::string &s, const cal::Date &day);
bool day_matches(const JobSpec &j, const cal::Date &day);
// The minutes of the day a scheduled job is due (sorted, unique); empty when the day does not match
std::vector<int> fire_minutes(const JobSpec &j, const cal::Date &day);

bool load_jobs(const J &file, std::vector<JobSpec> &out, std::vector<std::string> &errs);

struct JobAction {
  std::string job, action, detail;   // action: start | skip_running | missed | wake (A250: start, not a slot) | covered
  int minute = -1;
};

// The pure scheduling logic (no processes): tests drive it with any clock
class Scheduler {
public:
  // A job whose times changed (at, every_min, from, to, days) is taken as switched on now (A432): a slot moved to an
  // earlier time that has passed is not "missed"
  void set_jobs(const std::vector<JobSpec> &jobs);
  const std::vector<JobSpec> &jobs() const { return jobs_; }
  // What to do at `now`. running(name): the job has a live process. last_exit(name): -1 never ran / running, else
  // the exit status of its last run (services' restart policy)
  std::vector<JobAction> tick(Ts now, const std::function<bool(const std::string &)> &running,
                              const std::function<int(const std::string &)> &last_exit);
  // A204: the last slot handled per job, {"schema": "scheduler_done/1", "jobs": {"<job>": [day number, minute]}}.
  // restore_done takes it back after a restart (a bad or missing record: nothing restored); every slot at or before
  // a job's last one counts as handled and is not reported again.
  // A250: a news bus event; the jobs whose wake_on it matches run on a later tick (see wake_on above)
  void wake(const WakeEvent &e);
  J done_state() const;
  void restore_done(const J &state);
  bool done_changed() {
    bool c = changed_;
    changed_ = false;
    return c;
  }

private:
  std::vector<JobSpec> jobs_;
  std::map<std::string, std::set<std::pair<long, int>>> done_;   // job -> (day, minute) handled
  std::map<std::string, std::pair<long, int>> last_;              // job -> the last (day, minute) handled (A204)
  bool changed_ = false;
  bool known_ = false;           // an earlier look or a restored record: a job without one is new (A432)
  std::set<std::string> off_;    // jobs seen disabled
  std::map<std::string, std::string> times_;   // each job's times as last set (set_jobs)
  std::set<std::string> service_started_;
  // A415: a service that keeps ending soon after its start waits before the next one (3 at once, then 5 s doubling to
  // 5 minutes); a run of 10 minutes clears it
  struct Quick {
    Ts started = 0, next = 0;
    int ends = 0;
    bool up = false;
  };
  std::map<std::string, Quick> quick_;
  // A250: the newest waiting event per job, the last wake run's start, and the jobs whose current run is a wake run
  std::map<std::string, WakeEvent> wake_wait_;
  std::map<std::string, Ts> wake_last_;
  std::set<std::string> wake_running_;
};

// The job file, re-read each cycle (content hash): a good change applies, a bad file keeps the last good list
class JobFile {
public:
  explicit JobFile(std::string path) : path_(std::move(path)) {}
  // true when the list changed this cycle; *why = the refusal when the file is bad
  bool reload(std::vector<JobSpec> &jobs, std::string *why = nullptr);
  const std::string &error() const { return error_; }

private:
  std::string path_, error_;
  std::uint64_t seen_ = 0, good_ = 0;
};

// A215: jobs inherit the manager's environment. The roots the manager uses go to its jobs when the environment lacks
// them: OSA_PROD_DATA = prod_data, OSA_OOA_DATA = ooa_data (not when ""); a variable already set is left as it is.
// OSA_DATA is never set here (unset means "no the old OSA input" to the market jobs).
void export_job_roots(const std::string &prod_data, const std::string &ooa_data);

// Runs jobs as child processes (fork + execvp, never a shell), own process group, output to a log file.
// A survive_restart job (A416) runs under a small parent of its own (sh, same process group) that writes the exit status to
// <log_dir>/<job>.exit; <job>.run names the process, its start and its timeout, and a new ProcessRunner on the same
// log_dir takes the run over from it. stop_all() leaves such a run alone.
class ProcessRunner {
public:
  explicit ProcessRunner(std::string log_dir, std::string cwd = "");
  ~ProcessRunner();
  bool start(const JobSpec &j, Ts now, std::string *why = nullptr);
  bool running(const std::string &name) const { return procs_.count(name) > 0; }
  int last_exit(const std::string &name) const;
  // Reap finished children and stop runs past their timeout; returns "name: exit N" / "name: timeout" notes
  std::vector<std::string> poll(Ts now);
  // The runs the last poll() reaped (name, exit status: 128 + signal when killed)
  const std::vector<std::pair<std::string, int>> &reaped() const { return reaped_; }
  // When the live run of `name` started (0 = not running)
  Ts started(const std::string &name) const;
  // Stop a live run now (TERM to its process group, KILL 10 s later as for a timeout); false when not running
  bool terminate(const std::string &name, Ts now);
  void stop_all();

private:
  struct Proc {
    pid_t pid = 0;
    Ts started = 0;
    int timeout = 0;
    bool termed = false;
    Ts term_at = 0;
    bool survives = false;        // A416: not stopped by stop_all
    bool adopted = false;         // not our child: watched through /proc and its .exit file
    unsigned long long born = 0;  // the kernel's start time of pid (a reused pid is another process)
  };
  std::string run_file(const std::string &job) const { return log_dir_ + "/" + job + ".run"; }
  std::string exit_file(const std::string &job) const { return log_dir_ + "/" + job + ".exit"; }
  std::string log_dir_, cwd_;
  std::map<std::string, Proc> procs_;
  std::map<std::string, int> exits_;
  std::vector<std::pair<std::string, int>> reaped_;
};

}  // namespace osa

#endif
