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

// regression_manager.h - the OSA regression process manager in C++ (port of
// python/osa_sip/osa_sip/regression/manager.py, production core only). The fit is C++ too: it starts the same
// automate/osa_sip_regression.sh fit --model M child (cpp/bin/osa_regression_fit).
//
// NOTICE: Rules based automation from public market data. It is not financial advice.

#pragma once

#include "mgr_core.h"

namespace osam {
namespace regression {

json default_config();
json load_config(const std::string &path);
std::string config_file();
std::string default_root(const std::string &model);
std::string corrections_path(const std::string &model, const std::string &data);
std::string role(const json &config, const std::string &host);
std::vector<std::string> input_files(const std::string &model, const std::string &data);
json fingerprint(const std::vector<std::string> &files);

// The other node's manager of the same model, over ssh (the primary with placement backup only)
struct Peer {
  json *config;
  std::string model;
  std::function<std::pair<int, std::string>(const std::vector<std::string> &, double)> runner;   // rc, stdout
  json status();
  bool fetch(const std::string &dest);
};

class Manager {
 public:
  Manager(const Files &files, const std::string &model, const std::string &config_path, Clock &clock, Runner &runner,
          const std::string &repo = "", const std::string &data = "", const std::string &host = "");
  bool acquire();
  int serve();
  void tick(double now);
  void decide(double now);
  void decide_placement(double now);
  std::string due(double now);
  void launch(double now, const std::string &reason);
  void reap(double now);
  void read_commands();
  void write_state(double now, bool stopped = false);
  void apply_config(const json &c);

  Files files;
  std::string model, config_path;
  json config;
  Clock &clock;
  Runner &runner;
  std::string repo, data, host;
  Peer peer;
  std::function<bool(const std::string &)> marker_exists;
  GateRunner gate_runner;
  Gate gate;
  std::optional<double> gate_asked;          // decide(): the placement already asked the gate at this time
  struct ChildRun {
    std::shared_ptr<Child> proc;
    std::string reason, out_path;
    double start = 0;
    long pos = 0;
    int out_fd = -1;
    json prints;
    std::optional<double> killed;
  };
  std::optional<ChildRun> child;
  int lock_fd = -1;
  bool stop_requested = false, paused = false;
  double started = 0, next_check = 0;
  json fitted_print;                         // null = None
  json last_fit;
  std::optional<Date> last_night;
  double peer_ok_at = 0;
  json peer_state = json::object();
  bool active = false;
  std::string reason = "starting";
  bool wanted = false;
  Watcher config_watch;
  bool write_records = true;
};

std::string describe_status(const json &state, long pid, long sup, double now);

}  // namespace regression
}  // namespace osam
