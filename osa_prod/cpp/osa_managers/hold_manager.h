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

// hold_manager.h - the OSA TAM / FAM process manager (osa_prod, C++ only; the TAM and FAM models with cores,
// 2026-11-18). One manager per model runs the model's schedule for every core of its cores list, one child at a time:
// the full runs (TAM 03:00 and 20:30, FAM 21:30) and the follow runs (every hour of the session, the after-close one
// moved on an early-close day), each the model's wrapper (automate/run_osa_tam_model.sh / run_osa_fam_model.sh
// [--follow] [--core NAME]). A slot runs once a day per core; a slot missed by more than its catch-up window is skipped
// (logged). The node gate is asked before each run. Cron keeps only `ensure` (the old cron lines stay as the fallback).
// The hold trader (cpp/bin/osa_hold_trader, automate/osa_hold_trader.sh) is off unless trader_mode is dry_run or virtual:
// then every core also runs `cycle` at trader_cycle and the stop watch `stops` at trader_stops (catch-up
// trader_catch_up_min 10, limit trader_timeout_sec 300, none at or after an early close) and, for the dev cores, a Claude_AI hold
// core's agent_points (osa_hold_trader.sh agent --point P); off, the schedule is as before.
// SIP first: no heavy run (full, follow, cycle, agent) starts inside yield_windows (09:25-09:40, 15:55-16:05) and with
// sip_lock_wait a full run waits for SIP's run lock; the light jobs (the stop watch, the upload of the website's status
// files: osa_admin_upload.sh osa_hold_trader at most every upload_min) run beside a heavy one. A Claude_AI dev core gets a
// pick_review after its full runs and a warning_review after a follow run that leaves a warning on a held plan.
//
// Files: $OSAvar/osa_hold_manager/<model>/ (lock, state.json, history.jsonl, control, heartbeat, supervisor.lock),
// config $OSAetc/osa_hold_manager/<model>.json (hot reload), log $OSAlogs/osa_hold_manager_<model>.log, each run's
// output $OSAlogs/osa_hold_mgr_<model>_<YYYYmmdd>.log.
//
// NOTICE: Rules based estimate from public market data. It is not financial advice.

#pragma once

#include "mgr_core.h"

namespace osam {
namespace hold {

json default_config(const std::string &model);
json load_config(const std::string &model, const std::string &path);
std::string config_file(const std::string &model);
std::string default_root(const std::string &model);

struct Slot {                                // kind full | follow; at HH:MM (already moved for an early close)
  std::string kind, at;
  bool after_close = false;                  // an after_close_follow run: kept on an early close (moved past it)
};

// the config keys of a slot kind's catch-up window and time limit (full, follow, and the trader's cycle / stops)
std::string catch_up_key(const std::string &kind);
std::string timeout_key(const std::string &kind);

// the day's slots of a config (early-close days move the after-close follow runs)
std::vector<Slot> day_slots(const json &config, const Date &day);

class Manager {
 public:
  Manager(const Files &files, const std::string &model, const std::string &config_path, Clock &clock, Runner &runner,
          const std::string &repo = "");
  bool acquire();
  int serve();
  void tick(double now);
  // the next (slot, core) due now, or none
  std::optional<std::pair<Slot, std::string>> due(double now, bool light = false);
  void light_tick(double now);
  bool start(double now, const Slot &slot, const std::string &core, const std::string &why);   // false: the gate refused
  bool uploads() const;
  void launch(double now, const Slot &slot, const std::string &core, const std::string &why);
  void reap(double now);
  void read_commands();
  void write_state(double now, bool stopped = false);

  Files files;
  std::string model, config_path, repo;
  json config;
  Clock &clock;
  Runner &runner;
  GateRunner gate_runner;
  Gate gate;
  struct ChildRun {
    std::shared_ptr<Child> proc;
    Slot slot;
    std::string core, out_path, why;
    double start = 0;
    long pos = 0;
    int out_fd = -1;
    std::optional<double> killed;
  };
  std::optional<ChildRun> child;
  std::optional<ChildRun> light;                              // the stop watch or an upload, beside the heavy child
  std::shared_ptr<Child> cone_proc;                           // the class forecast cone after a full run (osa_class_cone.sh)
  void class_cone(double now);
  std::vector<std::pair<std::string, std::string>> agent_queue; // (point, core) asked for by a finished run
  bool upload_due = false;
  double last_upload = 0;
  std::function<bool()> sip_lock;                             // SIP's run lock is held (default: sip_lock_holder)
  void reap_one(double now, std::optional<ChildRun> &c);
  int lock_fd = -1;
  bool stop_requested = false, paused = false;
  double started = 0;
  void event_wake(double now);                // the event bus (news/bus/wake): the AI cores' trade plan at once
  double bus_seen = -1, last_event_wake = 0;
  std::set<std::string> done;                // "<YYYY-MM-DD> <kind> <HH:MM> <core>" run (or skipped) today
  std::vector<std::pair<std::string, std::string>> wanted;   // by hand: (kind, core)
  json last_run;
  std::string reason = "starting";
  Watcher config_watch;
};

std::string describe_status(const json &state, long pid, long sup, double now);

}  // namespace hold
}  // namespace osam
