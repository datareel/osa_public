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

// sip_manager.h - the OSA SIP process manager in C++ (port of python/osa_sip/osa_sip/manager.py, production
// core only: a dev core's manager - shadow runs, the agent, giving way to production - stays on Python).
//
// NOTICE: Rules based automation from public market data. It is not financial advice.

#pragma once

#include "mgr_core.h"

namespace osam {
namespace sip {

json default_config();
json load_config(const std::string &path);          // throws ConfigError (Python's ValueError / OSError)

std::string band(double ts);
std::optional<double> percentile(std::vector<double> values, double pct);

struct HistRun {
  double start = 0, duration = 0;
  std::string profile;
  json stages;
  std::optional<long long> gainer_cut;      // the run's --daytrade-gainers (None: a run before 11/06)
};

// The analyzer's gainer cut (config.Settings.daytrade_gainers) and the cut of history runs that do not record one
constexpr long long DEFAULT_GAINER_CUT = 40;
constexpr long long LEGACY_GAINER_CUT = 20;
extern const char *const WAKE_HELD;          // "gainer wake held: "
// manager.py _arg_int / gainer_cut: the --daytrade-gainers a run of `profile` gets
std::optional<long long> arg_int(const json &args, const std::string &name);
long long gainer_cut(const json &config, const std::string &profile, bool legacy = false);

class Estimator {
 public:
  Estimator(const json *config, const std::vector<json> &history);
  void add(const json &record);
  double seconds(const std::string &profile, std::optional<double> when) const;
  std::map<std::string, double> all(std::optional<double> when) const;
  std::optional<double> tail(const std::string &stage, const std::string &profile) const;
  const json *config;
  std::vector<HistRun> history;
 private:
  std::vector<double> samples(const std::string &profile, std::optional<double> when) const;
  double duration_at(const HistRun &h, long long cut) const;
  std::optional<double> measured(const std::string &profile, std::optional<double> when) const;
  mutable std::map<std::string, std::optional<double>> memo_;
};

struct Running {
  double start = 0;
  std::string profile, kind;
  bool external = false;
  long pid = 0;
  json to_json() const;
};

struct View {
  std::optional<Running> running;
  double last_ok_start = 0, last_end = 0;
  std::string last_result;                  // '' = None
  bool paused = false, draining = false;
  std::optional<json> request;              // {'profile': name or 'auto'}
  std::map<std::string, double> marks;
  double gainer_wake = 0;                   // mtime of fast_gainers/wake.json (0 = none)
  std::vector<double> wake_starts;          // start times of the gainer-wake runs (the last 24 h)
};

struct Decision {
  std::string action, reason, profile, kind, mark;
  json to_json() const;
};

struct Anchor {
  double t;
  json a;
};

class Planner {
 public:
  Planner(const json *config, Estimator *est) : config(config), est(est) {}
  bool active_day(const Date &day) const;
  std::vector<Anchor> anchors(const Date &day) const;
  double at(const Date &day, const json &hhmm) const;   // a window / anchor time, moved on an early close day
  std::optional<double> latest_slot(double now) const;
  std::optional<double> next_slot(double now) const;
  std::string wake_held(double now, const View &v) const;
  bool in_window(double now) const { return latest_slot(now).has_value(); }
  // (D, t, anchor): the next finish_before anchor today, D = its time minus the margin
  bool deadline(double now, double &D, double &t, json &a) const;
  std::string fitting(double now, std::optional<double> limit) const;
  std::string anchor_profile(double now, const json &anchor) const;
  Decision decide(double now, const View &v) const;
  std::optional<std::pair<double, Decision>> next_start(double now, const View &v, double horizon = 4 * 86400) const;
  const json *config;
  Estimator *est;
};

// The night list's window (manager.py night_window): may a pass start, evening, morning
struct NightWindow {
  bool inside;
  Date evening, morning;
};
NightWindow night_window(double now);

struct NightListJob {
  json cfg;                                  // enabled, every_min, timeout_sec, script
  std::string repo, data_dir, log_dir;
  std::shared_ptr<Child> proc;
  double started = 0, last = 0;
  void configure(const json &manager_config);
  std::string wake_file() const;
  bool busy(double now, Runner &runner);
  std::string due(double now, const std::function<bool(const Date &)> &active_day) const;
  std::string tick(double now, const std::function<bool(const Date &)> &active_day, Runner &runner);
};

// An ai_trader core's trade plan (manager.py AgentJobs.due_trade_plan, 11/24): automate/osa_core_agent.sh run
// --point trade_plan every TRADE_PLAN_EVERY seconds on a weekday inside the core's agent.windows (none: 04:00-20:00),
// one at a time with a time limit; only for a candidate whose core.json has agent.enabled and agent.own_trades
struct AiTradePlanJob {
  static constexpr double TRADE_PLAN_EVERY = 600;   // the default; agent.every_min sets it per core
  double every = TRADE_PLAN_EVERY;
  std::string repo, log_dir, core;
  std::string key_name;                      // the agent's key variable (ai_keys.h agent_key_name; "" = the CLI login)
  std::vector<std::pair<std::string, std::string>> windows;
  double timeout = 420;                      // agent.timeout_sec + 120
  std::shared_ptr<Child> proc;
  double started = 0, last = 0;
  bool self_tune = false;                    // agent.self_tune: the nightly review (nightly_tune) at 20:15 on a weekday
  std::string tuned_day;                     // the day it last ran
  // SIP review 12/07 rank 8: a news wake (<main data>/news/hot/trader_wake, written by the hot list on an up item)
  // runs the trade plan now instead of at the next every_min slot (at most one every wake_min_gap seconds)
  std::string wake_path;
  double wake_seen = -1, wake_min_gap = 60;
  // personal 12/07 (the event bus, cpp/osa_news_hot/bus.h): <main data>/news/bus/wake, rewritten on every bus event (news
  // up or down, halts, spikes, macro releases, the owner's manual / misc events), wakes the trade plan too
  std::string bus_wake_path;
  double bus_seen = -1;
  std::string wake_why;
  bool woken(double now);
  bool busy(double now, Runner &runner);
  bool due(double now) const;
  bool tick(double now, Runner &runner, const std::function<bool(const Date &)> &active_day = nullptr);
  bool spawn(double now, Runner &runner, const std::string &point);
};

// The daily jobs (config daily_jobs: [{name, at, script, args, timeout_sec}], manager.py DailyJobs, 11/24): each once
// a market day from its "at" for an hour, detached, with a time limit; the day it ran is kept in state_dir/<name>.json.
// A job with "every_min" (12/02/2026, the screener AI tick) runs every that many minutes instead of at "at", and
// "all_days": true runs it on every day, not only market days.
struct DailyJobs {
  struct Run { std::shared_ptr<Child> proc; double started = 0, timeout = 1800; std::string log; bool every = false; };
  json jobs = json::array();
  std::string repo, log_dir, state_dir;
  std::map<std::string, Run> procs;
  std::map<std::string, double> last_start;  // the every_min jobs' last start
  std::string log_prefix = "osa_sip_daily_", what = "daily job";
  bool marks = true;                         // false: no state_dir/<name>.json (the supervised jobs: every minute)
  void configure(const json &manager_config);
  void configure_supervised(bool enabled);   // supervised_jobs.h's list, every minute, all days (12/04/2026)
  std::string mark_path(const std::string &name) const;
  void tick(double now, const std::function<bool(const Date &)> &active_day, Runner &runner);
};

// The 5 minute gainer pickup's light passes (manager.py FastGainersJob)
struct FastGainersJob {
  json cfg;                                  // enabled, every_min, timeout_sec, args, script
  std::string repo, log_dir, out_dir;
  std::shared_ptr<Child> proc;
  double started = 0, last = 0;
  bool held_set = false;                     // _held_key (None until the first hold)
  double held_wake = 0;
  std::string held_kind;
  void configure(const json &manager_config);
  std::string wake_file() const;
  double wake_time() const;
  std::vector<std::pair<json, json>> wake_rows() const;
  void note_held(double now, const std::string &reason);
  void note_started(double now);
  bool busy(double now, Runner &runner);
  bool due(double now, bool in_window, double last_run_start) const;
  bool tick(double now, bool in_window, double last_run_start, Runner &runner);
};

// The production core's SIP manager keeps the dev cores' SIP managers running (manager.py DevCores)
struct DevCores {
  std::string kind, repo, log_dir, node;
  // osa_prod's repo: a core with cores/<name>/var/managers.cpp runs on its C++ managers (a production candidate);
  // a core without it is not started by PROD (its Python managers belong to osa_public)
  std::string cpp_repo;
  double interval = 60, last = 0;
  std::vector<std::shared_ptr<Child>> children;
  std::map<std::string, std::string> skipped;
  std::vector<std::string> tick(double now, const std::string &main, Runner &runner);
};

// The model's live rules file (model_params.py): its path and load (the same validation; a bad value refuses)
std::string params_file();
json load_params(const json &doc);                  // throws ConfigError
json read_params(const std::string &path, std::string &error);

class Manager {
 public:
  Manager(const Files &files, const std::string &config_path, Clock &clock, Runner &runner, const std::string &data_dir = "",
          const std::string &repo = "", const std::string *auth_file = nullptr, const std::string &log_dir = "");
  bool acquire();
  int serve();
  void tick(double now);
  void reload();
  void write_state(double now);
  void read_commands(double now);
  void follow_external();
  std::vector<std::string> command(const std::string &profile, const std::vector<std::string> &more = {}) const;
  void launch(double now, Decision d);
  void reap(double now);
  void finish(double now, int rc, const std::string &result = "");
  void stop_run(const std::string &reason);
  void stop_external(const std::string &reason);
  std::optional<double> eta(double now) const;
  bool gate_allows(double now);
  void hot_reload_tick(double now);
  void params_tick();
  void apply_config(const json &config);
  // the primary screener (personal 12/02/2026, python/osa_screener): the production core's runs use the args of
  // <data>/etc/osa_screeners/<primary>.json in place of the config's extra_args; re-read every tick (no restart)
  void refresh_screener();
  json config_extra;                        // the config file's own extra_args (used when there is no primary)
  std::string screener_name, screener_err;

  Files files;
  bool config_explicit = false;
  std::string config_path;
  json config;
  Clock &clock;
  Runner &runner;
  std::string data_dir, repo, auth_file, log_dir;
  std::unique_ptr<Estimator> est;
  int no_score_streak = 0;                 // SIP runs in a row that scored nothing (exit 5)
  std::unique_ptr<Planner> planner;
  View view;
  std::shared_ptr<Child> proc;
  json run;                                   // the current run (null when none)
  std::optional<double> stop_deadline;
  bool exit = false;
  std::optional<Decision> decision;
  double started = 0;
  int lock_fd = -1;
  std::string yielding;
  GateRunner gate_runner;
  Gate gate;
  std::unique_ptr<DevCores> dev_cores;
  std::unique_ptr<NightListJob> night_list;
  std::unique_ptr<FastGainersJob> fast_gainers;
  std::shared_ptr<Child> watchlist_proc;              // the Webull watchlist push of a core that names a list
  void push_watchlist();
  std::unique_ptr<DailyJobs> daily_jobs;             // the production core's daily jobs (scoreboard, bounce list)
  std::unique_ptr<DailyJobs> supervised;             // the production core's every-minute jobs (supervised_jobs.h)
  std::unique_ptr<AiTradePlanJob> ai_trade_plan;   // an ai_trader candidate's own trade plan (agent.own_trades)
  Watcher config_watch;
  bool write_records = true;
  std::string params_stamp = "unset";
  json params_last;
  // a production candidate's manager (cpp/osa_cores: OSA_CORE + OSA_CORE_MAIN_DATA, another data root): its core.json
  // analyzer options on every run; data_mode shadow = one --shadow-of run on each new production C++ run folder
  // (main var/osa_sip_run_cpp/driver/<stamp> with out/lists.json), no cadence; its managers.off stops it
  std::string core, main_data;
  bool shadow = false;
  std::string shadowed, shadow_next;
  std::vector<std::string> core_opts;
  bool candidate() const { return !core.empty(); }
  Decision shadow_decision(double now);
  void refresh_core_settings(bool first);
  std::string production_busy(double now) const;
};

// The `plan` command and the tests: a day with a fake clock
struct SimRun {
  double start, end_at, end = 0;
  std::string profile, kind, reason, outcome, stop_reason;
};
std::vector<SimRun> simulate(const json &config, const Date &day,
                             const std::function<double(double, const std::string &)> &duration,
                             const std::vector<json> &history, const std::string &start = "03:55",
                             const std::string &end = "20:45", double step = 5);
std::string format_runs(const std::vector<SimRun> &runs);

std::string describe_status(const json &state, long running_pid, double now);

}  // namespace sip
}  // namespace osam
