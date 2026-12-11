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

// trader_manager.h - the OSA SIP trader process manager in C++ (port of python/osa_sip/osa_sip/trader_manager.py,
// production core only). The trader itself stays Python: every command it starts is the same osa_sip_trader.sh
// command (cycle / fast / flatten --scheduled / night, and the persistent fast-worker), so the trader's own
// lock, ledger, kill switch and live refusals are unchanged.
//
// NOTICE: Rules based automation from public market data. It is not financial advice.

#pragma once

#include <sys/stat.h>

#include "mgr_core.h"
#include "sip_manager.h"

namespace osam {
namespace trader {

json default_config();
json load_config(const std::string &path);
std::string unit_name(const std::string &mode, const std::string &api);
std::string default_root(const std::string &unit);
std::string repo_head(const std::string &repo);
std::string last_line(const std::string &path, long pos);
std::string summarize(const std::string &text);
std::string hm(double ts);

class Schedule {
 public:
  // holidays: () -> the market holidays (a JSON array of 'YYYY-MM-DD', the SIP manager's list); empty = none
  // early_closes: () -> the SIP manager's "early_closes" object (market_calendar.h merges it over the built-in
  // NYSE list); on an early close day the flattens, last cycle and fast end move (15:55 -> 12:55, 19:50 -> 16:50)
  explicit Schedule(const json *c, std::function<json()> holidays = {}, std::function<json()> early_closes = {})
      : c(c), holidays(std::move(holidays)), early_closes(std::move(early_closes)) {}
  double at(const Date &day, const std::string &hhmm) const;     // HH:MM on day, moved on an early close day
  // A weekday that is not a market holiday (no cycles, fast passes or flattens on a closed market); a list that
  // cannot be read leaves the weekdays to decide (trader_manager.py Schedule.active, 3522265).
  bool active(const Date &day) const;
  std::vector<double> flatten_slots(const Date &day) const;
  std::optional<double> cycle_slot(double now) const;
  std::optional<double> next_cycle(double now) const;
  bool fast_window(double now) const;
  const json *c;
  std::function<json()> holidays;
  std::function<json()> early_closes;
};

// The trader's day ledger, folded only as far as the manager needs it: is anything held or working?
// (broker/ledger.py DayState.held() / open_orders()). Unreadable = true (let the trader look), as in Python.
bool ledger_something_open(const std::string &path);

struct Candidate {
  std::string kind, reason;
  std::optional<double> mark;
};

struct FastWorker {
  std::shared_ptr<Child> proc;
  Date day;
  std::string head, env_sig;
  std::string buf;
  long sent = 0;
  bool alive() { return !proc->poll(); }
  long send();
  std::optional<json> reply();
  void close();
};

class Manager {
 public:
  Manager(const Files &files, const std::string &mode, const std::string &config_path, Clock &clock, Runner &runner,
          const std::string &repo = "", const std::string &log_dir = "", const std::string &data = "",
          const std::string &api = "webull");
  bool acquire();
  int serve();
  void tick(double now);
  std::optional<Candidate> due(double now);
  std::vector<Candidate> night_due(double now);
  bool night_wanted(double now);
  bool something_open(double now);
  bool new_list(double now);
  bool settings_changed(double now);
  void launch(double now, const Candidate &c);
  void reap(double now);
  void reap_worker(double now);
  void reap_dying(double now);
  void stop_worker(const std::string &why);
  FastWorker &fast_worker(double now, int out_fd);
  bool worker_wanted() const;
  bool gate_allows(double now);
  bool flatten_ahead(double now);
  void read_commands();
  void write_state(double now, bool stopped = false);
  void resume_from_history(double now);
  std::map<std::string, std::optional<double>> list_mtimes_now() const;
  std::vector<std::string> list_files() const;
  // osa_prod's C++ trader (automate/osa_trader.sh) when the repo has it, else osa_public's osa_sip_trader.sh
  bool cpp_trader() const { struct stat st; return ::stat(join(repo, "automate/osa_trader.sh").c_str(), &st) == 0; }
  std::string wrapper() const { return join(repo, cpp_trader() ? "automate/osa_trader.sh" : "automate/osa_sip_trader.sh"); }
  void apply_config(const json &c);
  json market_holidays();
  json market_early_closes();      // the SIP manager's "early_closes" (null when none), with the holidays' cache

  Files files;
  std::string mode, api, unit, config_path;
  json config;
  std::unique_ptr<Schedule> schedule;
  Clock &clock;
  Runner &runner;
  std::string repo, log_dir, data;
  std::unique_ptr<sip::DevCores> dev_cores;
  struct ChildRun {
    std::shared_ptr<Child> proc;
    std::string kind, reason, out_path;
    double start = 0;
    long pos = 0;
    int out_fd = -1;
    std::optional<double> killed;
    bool worker = false;
    std::optional<double> mark;            // the cycle / flatten slot it runs
  };
  std::optional<ChildRun> child;
  int lock_fd = -1;
  bool stop_requested = false, paused = false, draining = false;
  double started = 0;
  std::map<std::string, double> last;
  std::optional<double> done_cycle_slot;
  std::set<double> done_flatten, flatten_alerted, flatten_missed;
  std::map<double, int> flatten_retries;      // the re-runs of a failed flatten, per slot
  std::map<std::string, std::optional<double>> list_mtimes;
  double last_end = 0;
  std::vector<std::pair<std::string, std::string>> wanted;
  json last_result;
  GateRunner gate_runner;
  Gate gate;
  std::unique_ptr<FastWorker> worker;
  std::vector<std::pair<std::shared_ptr<Child>, double>> dying;
  std::optional<double> done_night_slot;
  std::map<std::string, std::pair<double, json>> night_cache;
  // the night settings (trade settings' news_overnight), re-read when the file changes
  bool night_has = false;
  std::string night_sig;
  json night_value;
  bool night_wake_seen = false;
  std::optional<double> night_wake_mtime;
  std::optional<double> settings_mtime;
  std::optional<double> bus_mtime;          // news/bus/wake as last seen (bus_event)
  bool bus_seen = false;
  bool bus_event(double now);
  // "trade settings changed -> a cycle now" (trader_manager.py _settings_changed; it fires since 6fec17a, which
  // fixed the missing Path import). Off only in a replay that asks for it.
  bool settings_change_cycles = true;
  std::string env_file;
  Watcher config_watch;
  bool write_records = true;
  // the SIP manager's market holidays, re-read once an hour (monotonic seconds, as Python's _holiday_cache)
  double holiday_checked = 0;
  json holiday_days = json::array();
  json early_close_days;
};

std::string describe_status(const json &state, long pid, long sup, double now);

}  // namespace trader
}  // namespace osam
