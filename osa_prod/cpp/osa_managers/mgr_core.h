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

// mgr_core.h - what the four OSA process managers share (the C++ port of the shared parts of
// python/osa_sip/osa_sip/manager.py): local time helpers with Python's rounding, JSON files written the way
// Python writes them, the state folder (Files), flock locks, the heartbeat, history.jsonl, control files, the
// log, child processes, the DRCM node gate, the settings hot reload, the supervisor and the daemon.
//
// Everything that touches the clock or starts / signals a process goes through Clock and Runner, so the same
// manager code runs for real, in --plan-only (nothing is started) and under the clock replay (fake time, fake
// children).
//
// NOTICE: Rules based automation from public market data. It is not financial advice.

#pragma once

#include <csignal>
#include <cstdarg>
#include <cstdio>
#include <stdexcept>
#include <functional>
#include <map>
#include <memory>
#include <optional>
#include <set>
#include <string>
#include <vector>

#include <nlohmann/json.hpp>

namespace osam {

using json = nlohmann::json;

// ------------------------------------------------------------------------------------------------------------
// Time (local time = US Eastern: init_tz sets TZ=America/New_York when it is not set, as the Python mains do)
// ------------------------------------------------------------------------------------------------------------
void init_tz();

struct Date {
  int y = 1970, m = 1, d = 1;
  int weekday() const;                    // Python's: 0 = Monday
  std::string iso() const;                // YYYY-MM-DD
  Date add_days(int n) const;
  bool operator==(const Date &o) const { return y == o.y && m == o.m && d == o.d; }
  bool operator!=(const Date &o) const { return !(*this == o); }
  bool operator<(const Date &o) const { return iso() < o.iso(); }
  static std::optional<Date> parse(const std::string &iso);
};

// The broken-down local time of a Unix time the way Python's datetime.fromtimestamp sees it (microseconds
// rounded half-even, which can carry into the next second)
struct Local {
  Date date;
  int hour = 0, minute = 0, second = 0, usec = 0;
  int minutes() const { return hour * 60 + minute; }
};
Local local(double ts);
Date local_day(double ts);
double at_time(const Date &day, const std::string &hhmm);       // Unix time of HH:MM local on day (mktime)
double at_hms(const Date &day, int h, int m, int s = 0);
std::pair<int, int> parse_hhmm(const std::string &hhmm);
std::string strftime_local(double ts, const char *fmt);
std::string hms(double ts);                                     // HH:MM:SS, '-' for 0
std::string fmt_minutes(double sec);                            // "12.3 min"
double py_floordiv(double a, double b);                         // CPython float // exactly
double py_round(double x, int ndigits);                         // Python round(x, n)
double wall_now();

// ------------------------------------------------------------------------------------------------------------
// Clock and processes: real, or the replay's fake ones
// ------------------------------------------------------------------------------------------------------------
struct Clock {
  virtual ~Clock() = default;
  virtual double now() = 0;
  virtual void sleep(double sec) = 0;
};
struct RealClock : Clock {
  double now() override;
  void sleep(double sec) override;
};
Clock &real_clock();

struct Child {
  virtual ~Child() = default;
  long pid = 0;
  int in_fd = -1;                  // our end of its stdin (pipe_stdin)
  int out_fd = -1;                 // our end of its stdout (pipe_stdout)
  // nullopt while it runs, else its Python-style returncode (exit code, or -signal)
  virtual std::optional<int> poll() = 0;
  virtual int wait() = 0;
};

struct Spawn {
  std::vector<std::string> argv;
  std::map<std::string, std::string> env_set;     // added to / replacing this process's environment
  std::set<std::string> env_unset;
  bool env_clear = false;                          // start from env_set only
  std::string cwd;                                 // '' = ours
  std::string out_path;                            // stdout + stderr appended here ('' = /dev/null)
  int out_fd = -1;                                 // or this fd (kept open by the caller)
  bool new_session = true;
  bool keep_on_parent_death = false;               // no PR_SET_PDEATHSIG: a flatten finishes even if its manager dies
  bool pipe_stdin = false, pipe_stdout = false;
  std::string err_path;                            // with pipe_stdout: stderr appended here
  std::string tag;                                 // what it is (the replay's fake runner keys on it)
};

struct SpawnError : std::runtime_error {
  using std::runtime_error::runtime_error;
};

struct Runner {
  virtual ~Runner() = default;
  virtual std::shared_ptr<Child> spawn(const Spawn &s) = 0;     // throws SpawnError (Python's OSError)
  virtual int killpg(long pid, int sig) = 0;                     // 0, or -1 (errno set) like os.killpg
  virtual int kill(long pid, int sig) = 0;
  virtual bool alive(long pid) = 0;
};
Runner &real_runner();

// ------------------------------------------------------------------------------------------------------------
// JSON files
// ------------------------------------------------------------------------------------------------------------
std::string py_dumps(const json &j);                             // json.dumps(j, sort_keys=True): one line
json read_json(const std::string &path, const json &fallback = json());
bool read_json_checked(const std::string &path, json &out, std::string &error);
bool write_json(const std::string &path, const json &data, int indent = 1);   // tmp + rename
std::vector<json> read_history(const std::string &path, size_t limit = 2000);
void append_history(const std::string &path, const json &record, size_t keep = 2000);
bool exists(const std::string &path);
bool is_dir(const std::string &path);
bool makedirs(const std::string &path, int mode = 0777);
std::optional<double> mtime(const std::string &path);          // seconds (float)
std::string stat_sig(const std::string &path);                  // mtime_ns:size:inode, '' when missing
std::string expanduser(const std::string &path);
std::string join(const std::string &a, const std::string &b);
std::string dirname(const std::string &p);
std::string basename(const std::string &p);
std::string realpath_or(const std::string &p);
std::string getenv_or(const char *name, const std::string &fallback = "");
std::vector<std::string> listdir(const std::string &path);      // sorted names; empty on error
std::string short_host();
// osa_prod's own checkout: OSA_REPO (the wrappers set it), else the repo of this binary (<repo>/cpp/bin/X). PROD never
// loads osa_public (the owner 11/19: "All prod is on CPP"; the code bases are split)
std::string prod_repo_dir();
std::string read_text(const std::string &path, bool *ok = nullptr);

// ------------------------------------------------------------------------------------------------------------
// The state folder of one manager
// ------------------------------------------------------------------------------------------------------------
std::string etc_twin(const std::string &state_dir);             // '' when not a var/osa_* folder
std::string pick_path(const std::string &fresh, const std::string &old);
std::string state_config(const std::string &state_dir, const char *env_var = nullptr);

struct Files {
  std::string root, lock, state, history, control, progress, heartbeat, sup_lock, stopped;
  explicit Files(const std::string &r = "");
  std::string config() const { return state_config(root); }
  void create() const;
};

void send(const Files &files, const std::string &cmd, json kw = json::object());
std::vector<json> take_commands(const Files &files, bool only_json_suffix);

long lock_pid(const std::string &path);                          // pid in a held lock file, else 0
int take_lock(const std::string &path);                          // our flock fd, -1 when held (a shared
                                                                 // hold, gxrepl's, is waited out up to
                                                                 // OSA_MANAGER_LOCK_WAIT s, default 60)
bool lock_shared_only(const std::string &path);                  // held shared only (gxrepl), no manager
double lock_wait_sec();
constexpr int kLockBusyExit = 75;                                // a manager that did not get its lock
                                                                 // because gxrepl held it shared
int lock_busy_exit(const std::string &path);                     // kLockBusyExit for that, else 1
long sip_lock_holder(const std::string &data_dir);               // >0 pid, -1 held without pid, 0 free
void beat(const Files &files);
std::optional<double> heartbeat_age(const Files &files, double now);
// 11/23/2026: the threads of pid in uninterruptible sleep (state D: waiting on the disk), as "tid D (wchan-less)"
// words, "" when none ($OSA_PROC_ROOT, default /proc: the tests' fake). On 11/23 12:06-12:09 the root filesystem's
// XFS log stalled for more than 2 minutes (the kernel's hung task reports: xfsaild/dm-1, auditd, osa_news_db in
// fsync) and the supervisor killed the SIP manager as hung while it only waited on the disk.
std::string disk_wait(long pid);
bool pid_alive(long pid);

// ------------------------------------------------------------------------------------------------------------
// The log: Python's "%(asctime)s %(levelname)-7s %(message)s" lines, rotating like RotatingFileHandler
// ------------------------------------------------------------------------------------------------------------
class Log {
 public:
  void open(const std::string &path, long max_bytes, int backups, bool console);
  void close();
  void info(const char *fmt, ...) __attribute__((format(printf, 2, 3)));
  void warning(const char *fmt, ...) __attribute__((format(printf, 2, 3)));
  void error(const char *fmt, ...) __attribute__((format(printf, 2, 3)));
  void line(const char *level, const std::string &msg);
  std::vector<std::string> captured;                // the replay keeps the lines
  bool capture = false;
  Clock *clock = nullptr;                           // the replay's time stamps
 private:
  void vlog(const char *level, const char *fmt, va_list ap);
  void rotate();
  std::string path_;
  long max_bytes_ = 0;
  int backups_ = 0;
  bool console_ = false;
  FILE *fp_ = nullptr;
};
Log &log();
std::string sformat(const char *fmt, ...) __attribute__((format(printf, 1, 2)));

// ------------------------------------------------------------------------------------------------------------
// The DRCM node gate (automate/drtrade_node_gate.sh)
// ------------------------------------------------------------------------------------------------------------
struct Gate {
  bool ok = true;
  std::string reason = "not asked yet";
  std::optional<double> checked;
  json to_json() const;
  static Gate from_json(const json &j);
};
std::vector<std::string> gate_command(const std::string &gate, const std::string &repo);
// argv -> exit code; throws std::runtime_error when it does not answer (timeout, cannot start)
using GateRunner = std::function<int(const std::vector<std::string> &)>;
int run_gate(const std::vector<std::string> &argv, double timeout);
Gate ask_gate(const Gate &last, double now, const std::vector<std::string> &argv, const GateRunner &runner,
              double check_sec, const std::string &job);

// ------------------------------------------------------------------------------------------------------------
// Hot reload (osa_sip/hot_reload.py Watcher / FlagWatcher): an mtime check of a settings file each tick;
// a changed file is loaded with the manager's validating loader and applied, a bad one keeps the last good
// settings. Records go to <data>/var/hot_reload like Python's (write_records false in --plan-only).
// ------------------------------------------------------------------------------------------------------------
struct Watcher {
  std::string source, process, data_dir;
  std::function<std::string()> path_fn;
  std::function<json(const std::string &)> load;      // throws on a bad file
  std::function<void(const json &)> apply;
  std::string path, sig, bad_sig;
  json values;
  bool write_records = true;
  void init(const json &current);
  bool poll();
};
struct FlagWatcher {
  std::string path;
  bool there = false;
  void init(const std::string &p) { path = p; there = exists(p); }
  std::string poll();
};
json flat(const json &cfg);
void write_reload_record(const std::string &data_dir, const json &record);

// ------------------------------------------------------------------------------------------------------------
// Config helpers: Python's load_config semantics
// ------------------------------------------------------------------------------------------------------------
// a loaded config against its defaults (review 11/20): a setting whose default is a number must be a number, a
// boolean a boolean, a list a list, an object an object (recursively); strings are not checked (several take "auto"
// or a number). Throws ConfigError naming the setting, so a hot reload keeps the last good config.
void check_config_types(const nlohmann::json &defaults, const nlohmann::json &config, const std::string &where = "");
struct ConfigError : std::runtime_error {
  using std::runtime_error::runtime_error;
};
double num(const json &j, const char *key);
std::string str(const json &j, const char *key);
bool truthy(const json &v);                         // Python bool(v)

// ------------------------------------------------------------------------------------------------------------
// Supervisor, daemon and the shared command line
// ------------------------------------------------------------------------------------------------------------
// The backup node guard (11/12/2026 incident: DRCM's failback left the C++ managers running on the backup, idle
// behind the node gate but holding manager.lock and their stores open, so gxrepl copied nothing to backup for hours).
// On the DRCM backup node only (on_backup_node), for the managers the failover file starts (SIP, trader, news; not the
// regression managers, which run on both nodes all the time):
//   - start / ensure start nothing (exit 0, no lock taken) unless the node gate answers yes (fail closed: a refusal or
//     no answer within OSA_BACKUP_GATE_TIMEOUT s, default 60, both mean no; the next cron ensure asks again)
//   - the supervisor asks the gate every OSA_BACKUP_GATE_CHECK_SEC (60) and stops the manager and itself once the gate
//     has refused (an exit code, not a missing answer) for OSA_BACKUP_REFUSED_STOP_SEC (180) in a row
// The primary is never affected. argv empty = guard off.
struct BackupGuard {
  std::vector<std::string> argv;                    // the node gate command (gate_command), empty = off
  std::string job;                                  // the job name the gate logs
};
bool on_backup_node();                              // OSA_NODE_ROLE=backup|primary, else the DRCM cluster info
struct ManagerSpec {
  std::string name;                                 // "SIP manager", "trader manager (paper)" ...
  std::string log_file;                             // the manager's own log file (full path)
  Files files;
  std::function<double()> hang_sec;                 // read from the config each time
  std::function<int()> run_manager;                 // the manager in this (child) process: acquire + serve
  BackupGuard backup;                               // the backup node guard (above)
};
void setup_logging(const std::string &path, bool foreground, long max_bytes = 5 * 1024 * 1024);
std::string log_dir_from_env();
std::string data_dir_from_env();
std::string var_dir_from_env();
bool daemonize();                                   // false in the parent, true in the daemon
bool kill_hung(long pid, const Files &files, double wait = 10);
int supervise(ManagerSpec &spec, bool foreground);  // the supervisor loop (holds supervisor.lock)

// The `ensure` / `start` decision shared by the managers: returns -1 to go on starting, else the exit code
int ensure_or_start(ManagerSpec &spec, const std::string &cmd, double hang, double grace, bool foreground,
                    const std::string &label);
int stop_manager(const Files &files, double wait, const std::string &label, json kw = json::object(),
                 double extra_wait = 0);

// osa_prod has no Python fallback (11/19/2026: "All prod is on CPP", "there is no python fall back"; the code was
// removed 11/20/2026): a hang or a crash loop restarts the C++ manager and sends one alert (alert_trouble).
void alert_trouble(const Files &files, const std::string &reason, bool always = false,   // always: no 30 min limit
                   const std::string &quiet_file = "cpp_alert.json");                // its own quiet time (news content)
// a crash / non-zero exit / hang kill of the C++ manager: appended to <root>/cpp_exits.jsonl; returns how many are
// within the window (OSA_MANAGER_BAD_EXIT_MIN minutes, 10; including this one)
int record_bad_exit(const Files &files, const std::string &how);

// The children of a manager process: every child the real Runner starts (and the news manager's own pipes) is recorded
// in <state dir>/children.json (pid, process group, /proc start time, tag); each child also gets PR_SET_PDEATHSIG
// SIGTERM. When the manager crashes or is killed as hung, the supervisor (and ensure) stops the recorded children
// that are still the same processes (their whole process group: SIGTERM, then SIGKILL after `wait`) before a new
// manager starts, so no orphan keeps a lock (11/08: osa_ingest / osa_news_db kept theirs).
inline std::string children_registry(const Files &files) { return join(files.root, "children.json"); }
void set_child_registry(const std::string &path);      // the manager process (supervise sets it)
void register_child(long pid, long pgid, const std::string &tag);
// 11/24/2026: a store writer among them (store_writer_tag: osa_ingest, osa_news_db, ...) gets a longer grace
// (writer_stop_grace: $OSA_MANAGER_WRITER_GRACE_SEC, default 120 s, never under `wait`), so it rides out an fsync stall
// and finishes its commit and its replication send (11/23 15:41: osa_ingest was SIGKILLed after 30 s in an XFS stall,
// between its journal commit and its send). TICK runs every 0.2 s while it waits (the supervisor's heartbeat, so the
// cron ensure does not take the wait for a hang)
int kill_orphans(const std::string &path, double wait = 30, const std::function<void()> &tick = nullptr);
bool store_writer_tag(const std::string &tag);
double writer_stop_grace();
long long proc_start(long pid);                          // /proc/<pid>/stat start time, -1 when gone or a zombie

// signals: SIGTERM / SIGINT set term_flag, SIGHUP sets hup_flag
void install_signals(bool hup_reload);
extern volatile sig_atomic_t term_flag;
extern volatile sig_atomic_t hup_flag;

}  // namespace osam
