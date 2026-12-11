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

// mains.cpp - the command lines of the four C++ managers (the same commands, options and messages as the Python
// ones), plus:
//   replay                           the clock replay (replay.cpp), driven by osa_sip/manager_replay.py
//   news-grid                        (news) the schedule values for a list of times
//
// Built five times (cpp/CMakeLists.txt): OSAM_KIND = 1 SIP, 2 trader, 3 regression, 4 news, 5 TAM / FAM (hold).
//
// NOTICE: Rules based automation from public market data. It is not financial advice.

#include "mgr_core.h"
#include "ai_keys.h"
#include "news_plan.h"
#if OSAM_KIND == 4
#include "news_manager.h"
#endif
#include "regression_manager.h"
#include "hold_manager.h"
#include "sip_manager.h"
#include "trader_manager.h"
#if OSAM_KIND == 1 || OSAM_KIND == 2
#include "cores.h"
#endif

#include <cstring>
#include <iostream>

#include <unistd.h>

namespace osam {
namespace replay {
int main_replay();
int main_news_grid();
}  // namespace replay

namespace {

struct Args {
  std::map<std::string, std::string> opt;      // --name value
  std::set<std::string> flags;                 // --name
  std::vector<std::string> pos;
  bool has(const std::string &k) const { return opt.count(k) || flags.count(k); }
  std::string get(const std::string &k, const std::string &d = "") const {
    auto it = opt.find(k);
    return it == opt.end() ? d : it->second;
  }
};

Args parse(int argc, char **argv, const std::set<std::string> &with_value) {
  Args a;
  for (int i = 1; i < argc; ++i) {
    std::string s = argv[i];
    if (s.size() > 1 && s[0] == '-' && !(s.size() > 1 && std::isdigit(static_cast<unsigned char>(s[1])))) {
      auto eq = s.find('=');
      if (eq != std::string::npos) {
        a.opt[s.substr(0, eq)] = s.substr(eq + 1);
      } else if (with_value.count(s) && i + 1 < argc) {
        a.opt[s] = argv[++i];
      } else {
        a.flags.insert(s);
      }
    } else {
      a.pos.push_back(s);
    }
  }
  return a;
}

// The C++ managers run the production core; a dev core's managers stay on Python (shadow runs, the agent, yielding)
std::string dev_core_refusal(const std::string &core_arg) {
  std::string main = getenv_or("OSA_CORE_MAIN_DATA", getenv_or("OSA_DATA", getenv_or("OSAdata", expanduser("~/osa_data"))));
  std::string name = !core_arg.empty() ? core_arg : getenv_or("OSA_CORE");
  std::string md = getenv_or("OSA_CORE_MAIN_DATA");
  if (!md.empty() && realpath_or(md) != realpath_or(getenv_or("OSA_DATA", md)))
    return "OSA_CORE_MAIN_DATA names another data root: a dev core (the C++ managers run the production core only)";
  if (name.empty()) return "";
  std::string production = "public";
  json reg = read_json(join(main, "cores/registry.json"), json());
  if (reg.is_object() && reg.contains("production") && reg["production"].is_string()) production = reg["production"].get<std::string>();
  if (name == production) return "";
  return "core " + name + " is a dev core: its managers stay on Python (the C++ managers run the production core only)";
}

#if OSAM_KIND == 1 || OSAM_KIND == 2
// The SIP and trader managers run every core: the production core as before, a production candidate (cpp/osa_cores/cores.h)
// with its environment activated (its cores/<name> root: OSA_TRADER_MANAGER_DIR, OSAlogs, OSA_DATA, ...; broker
// variables scrubbed), so its files and every trader command land under the core. A candidate is never live.
std::string core_activate(const std::string &core_arg, const std::string &mode, const std::string &cmd) {
  std::string name = !core_arg.empty() ? core_arg : getenv_or("OSA_CORE");
  if (name.empty() || name == "main") return dev_core_refusal("");
  try {
    osacore::Core c = osacore::resolve(name);
    if (c.production) return dev_core_refusal("");
    if (mode == "live") return "core " + name + " is a production candidate: no live trader manager (only the production core trades live)";
    std::string off = c.root + "/var/managers.off";
    struct stat st;
    if ((cmd == "start" || cmd == "ensure") && ::stat(off.c_str(), &st) == 0) return "core " + name + " is turned off (" + off + ")";
    osacore::activate(name);
  } catch (const osacore::CoreError &e) {
    return e.what();
  }
  return "";
}
#endif

std::string pystr(const json &v) { return v.is_string() ? v.get<std::string>() : v.dump(); }

// ------------------------------------------------------------------------------------------------------------
int sip_main(int argc, char **argv) {
  Args a = parse(argc, argv, {"--dir", "--config", "--core", "--wait", "-n", "--date", "--minutes", "--slow",
                              "--tick", "--now"});
  std::string cmd = a.pos.empty() ? "status" : a.pos[0];
  if (cmd == "replay") return replay::main_replay();
#if OSAM_KIND == 1
  std::string why = core_activate(a.get("--core"), "", cmd);
#else
  std::string why = dev_core_refusal(a.get("--core"));
#endif
  if (!why.empty()) {
    std::printf("ERROR - %s\n", why.c_str());
    return 64;
  }
  Files files(a.has("--dir") ? a.get("--dir")
                             : getenv_or("OSA_SIP_MANAGER_DIR", join(var_dir_from_env(), "osa_sip_manager")));
  std::string config_path = a.has("--config") ? a.get("--config") : files.config();
  long pid = lock_pid(files.lock);
  if (cmd == "start" || cmd == "ensure") {
    json config;
    try {
      config = sip::load_config(config_path);
    } catch (const std::exception &e) {
      std::printf("ERROR - bad config %s: %s\n", config_path.c_str(), e.what());
      return 1;
    }
    bool alone = cmd == "start" && a.has("--no-supervisor");
    bool fg = cmd == "start" && a.has("--foreground");
    std::string explicit_config = a.get("--config");
    auto run_manager = [files, explicit_config]() {
      sip::Manager m(files, explicit_config, real_clock(), real_runner());
      if (!m.acquire()) {
        log().error("another SIP manager holds %s", files.lock.c_str());
        return lock_busy_exit(files.lock);
      }
      return m.serve();
    };
    if (alone) {
      if (pid) {
        std::printf("The SIP manager is already running (supervisor -, manager %ld)\n", pid);
        return 0;
      }
      if (!fg && !daemonize()) {
        for (int i = 0; i < 50 && !lock_pid(files.lock); ++i) real_clock().sleep(0.1);
        std::printf(lock_pid(files.lock) ? "Started the SIP manager, pid %ld\n" : "ERROR - the SIP manager did not start (see its log)%ld\n",
                    lock_pid(files.lock));
        return lock_pid(files.lock) ? 0 : 1;
      }
      setup_logging(join(log_dir_from_env(), "osa_sip_manager.log"), fg);
      int rc = run_manager();
      if (!fg) _exit(rc);
      return rc;
    }
    ManagerSpec spec;
    spec.name = "SIP manager";
    spec.log_file = join(log_dir_from_env(), "osa_sip_manager.log");
    spec.files = files;
    spec.hang_sec = [config_path]() {
      try {
        return sip::load_config(config_path)["hang_sec"].get<double>();
      } catch (const std::exception &) {
        return sip::default_config()["hang_sec"].get<double>();
      }
    };
    spec.run_manager = run_manager;
    spec.backup = {gate_command(str(config, "gate"),
                                prod_repo_dir()), "osa_sip_manager"};
    return ensure_or_start(spec, cmd, config["hang_sec"].get<double>(), config["supervisor_grace_sec"].get<double>(), fg,
                           "SIP manager");
  }
  if (cmd == "stop") {
    double wait = a.has("--wait") ? std::atof(a.get("--wait").c_str()) : 0;
    return stop_manager(files, wait, "SIP manager", json{{"wait", wait}}, 60);
  }
  if (cmd == "status") {
    json state = read_json(files.state, json::object());
    if (!state.is_object()) state = json::object();
    long sup = lock_pid(files.sup_lock);
    if (a.has("--json")) {
      state["manager_running"] = pid != 0;
      state["supervisor_pid"] = sup ? json(sup) : json(nullptr);
      std::printf("%s\n", state.dump(1).c_str());
    } else {
      std::printf("%s\n", sip::describe_status(state, pid, wall_now()).c_str());
      if (sup) std::printf("Supervisor: pid %ld (restarts the manager if it crashes or hangs)\n", sup);
      else if (pid) std::printf("Supervisor: NOT RUNNING (the cron 'ensure' check starts one)\n");
      else std::printf("Supervisor: not running\n");
      auto age = heartbeat_age(files, wall_now());
      double hang = 120;
      try {
        hang = sip::load_config(config_path)["hang_sec"].get<double>();
      } catch (const std::exception &) {
      }
      if (pid && age && *age > hang)
        std::printf("WARNING: no heartbeat for %.0fs - the manager looks hung (the cron 'ensure' check restarts it)\n", *age);
    }
    return pid || sup ? 0 : 3;
  }
  if (cmd == "run" || cmd == "pause" || cmd == "resume" || cmd == "drain" || cmd == "stop-run" || cmd == "reload") {
    if (!pid && !lock_pid(files.sup_lock)) {
      std::printf("ERROR - the SIP manager is not running (start it with: osa_sip_manager.sh start)\n");
      return 1;
    }
    if (cmd == "run") {
      std::string profile = a.pos.size() > 1 ? a.pos[1] : "auto";
      json config = sip::load_config(config_path);
      if (profile != "auto" && !config["profiles"].contains(profile)) {
        std::string names;
        for (auto &p : config["profile_order"]) names += ", " + p.get<std::string>();
        std::printf("ERROR - unknown profile %s (one of: auto%s)\n", profile.c_str(), names.c_str());
        return 64;
      }
      send(files, "run", json{{"profile", profile}});
    } else {
      send(files, cmd);
    }
    std::printf("Sent '%s' to the SIP manager (pid %s)\n", cmd.c_str(), pid ? std::to_string(pid).c_str() : "restarting");
    return 0;
  }
  if (cmd == "config") {
    std::printf("%s\n", sip::load_config(config_path).dump(1).c_str());
    return 0;
  }
  if (cmd == "history") {
    size_t n = a.has("-n") ? static_cast<size_t>(std::atoi(a.get("-n").c_str())) : 20;
    for (auto &h : read_history(files.history, n))
      std::printf("%s-%s %9s %-5s %-20s %s (exit %s)\n", strftime_local(h["start"].get<double>(), "%m/%d %H:%M:%S").c_str(),
                  hms(h["end"].get<double>()).c_str(), fmt_minutes(h["duration"].get<double>()).c_str(),
                  pystr(h["profile"]).c_str(), pystr(h["kind"]).c_str(), pystr(h["result"]).c_str(), pystr(h["rc"]).c_str());
    return 0;
  }
  if (cmd == "plan") {
    json config = sip::load_config(config_path);
    Date day = a.has("--date") ? Date::parse(a.get("--date")).value_or(local_day(wall_now())) : local_day(wall_now());
    auto history = read_history(files.history);
    sip::Estimator est(&config, history);
    std::map<std::string, double> fixed;
    std::vector<std::tuple<std::string, std::string, double>> slow;
    std::stringstream mm(a.get("--minutes"));
    std::string item;
    while (std::getline(mm, item, ','))
      if (!item.empty() && item.find('=') != std::string::npos)
        fixed[item.substr(0, item.find('='))] = std::atof(item.substr(item.find('=') + 1).c_str());
    std::stringstream ss(a.get("--slow"));
    while (std::getline(ss, item, ',')) {
      auto eq = item.find('='), dash = item.find('-');
      if (eq == std::string::npos || dash == std::string::npos) continue;
      slow.emplace_back(item.substr(0, dash), item.substr(dash + 1, eq - dash - 1), std::atof(item.substr(eq + 1).c_str()));
    }
    auto duration = [&](double start, const std::string &profile) {
      for (auto &s : slow)
        if (at_time(day, std::get<0>(s)) <= start && start < at_time(day, std::get<1>(s))) return std::get<2>(s) * 60;
      if (fixed.count(profile)) return fixed[profile] * 60;
      return est.seconds(profile, start);
    };
    // stepped like the real loop (tick_sec), so a one-tick window such as the pre-open start shows as it will run
    auto runs = sip::simulate(config, day, duration, history, "03:55", "20:45", config["tick_sec"].get<double>());
    std::printf("Simulated SIP schedule for %s (%zu runs):\n%s\n", day.iso().c_str(), runs.size(),
                sip::format_runs(runs).c_str());
    return 0;
  }
  return 64;
}

// ------------------------------------------------------------------------------------------------------------
int trader_main(int argc, char **argv) {
  Args a = parse(argc, argv, {"--mode", "--api", "--dir", "--config", "--core", "--wait", "-n",
                              "--tick", "--now"});
  std::string cmd = a.pos.empty() ? "status" : a.pos[0];
  if (cmd == "replay") return replay::main_replay();
  std::string mode = a.get("--mode"), api = a.get("--api", "webull");
  static const std::set<std::string> MODES{"paper", "live", "dry_run", "virtual"};
  static const std::set<std::string> APIS{"webull", "alpaca", "ibkr", "schwab", "tradier"};
  if (!MODES.count(mode)) {
    std::fprintf(stderr, "osa_sip_trader_manager: --mode paper|live|dry_run|virtual is required\n");
    return 2;
  }
  if (!APIS.count(api)) {
    std::fprintf(stderr, "osa_sip_trader_manager: --api must be one of webull, alpaca, ibkr, schwab, tradier\n");
    return 2;
  }
#if OSAM_KIND == 2
  std::string why = core_activate(a.get("--core"), mode, cmd);
#else
  std::string why = dev_core_refusal(a.get("--core"));
#endif
  if (!why.empty()) {
    std::printf("ERROR - %s\n", why.c_str());
    return 64;
  }
  std::string unit = trader::unit_name(mode, api);
  std::string label = "trader manager (" + unit + ")";
  Files files(a.has("--dir") ? a.get("--dir") : trader::default_root(unit));
  std::string config_path = a.has("--config") ? a.get("--config") : files.config();
  long pid = lock_pid(files.lock);
  json config;
  try {
    config = trader::load_config(config_path);
  } catch (const std::exception &e) {
    std::printf("ERROR - bad config %s: %s\n", config_path.c_str(), e.what());
    return 1;
  }
  if (cmd == "start" || cmd == "ensure") {
    if (api != "webull" && api != "alpaca") {           // broker.apis.implemented
      std::printf("ERROR - the %s API is a framework only (not built yet): no trader manager for it\n", api.c_str());
      return 1;
    }
    bool fg = cmd == "start" && a.has("--foreground");
    ManagerSpec spec;
    spec.name = label;
    spec.log_file = join(log_dir_from_env(), "osa_sip_trader_manager_" + unit + ".log");
    spec.files = files;
    spec.hang_sec = [config_path]() {
      try {
        return trader::load_config(config_path)["hang_sec"].get<double>();
      } catch (const std::exception &) {
        return trader::default_config()["hang_sec"].get<double>();
      }
    };
    spec.run_manager = [files, mode, config_path, api]() {
      trader::Manager m(files, mode, config_path, real_clock(), real_runner(), "", "", "", api);
      if (!m.acquire()) {
        log().error("another trader manager (%s) holds %s", mode.c_str(), files.lock.c_str());
        return lock_busy_exit(files.lock);
      }
      return m.serve();
    };
    spec.backup = {gate_command(str(config, "gate"), prod_repo_dir()),
                   "osa_sip_trader_manager_" + unit};
    return ensure_or_start(spec, cmd, config["hang_sec"].get<double>(), config["supervisor_grace_sec"].get<double>(), fg,
                           label);
  }
  if (cmd == "stop") return stop_manager(files, a.has("--wait") ? std::atof(a.get("--wait").c_str()) : 300, label);
  if (cmd == "status") {
    json state = read_json(files.state, json::object());
    if (!state.is_object()) state = json::object();
    if (!state.contains("mode")) state["mode"] = mode;
    long sup = lock_pid(files.sup_lock);
    if (a.has("--json")) {
      state["manager_running"] = pid != 0;
      state["supervisor_pid"] = sup ? json(sup) : json(nullptr);
      std::printf("%s\n", state.dump(1).c_str());
    } else {
      std::printf("%s\n", trader::describe_status(state, pid, sup, wall_now()).c_str());
      auto age = heartbeat_age(files, wall_now());
      if (pid && age && *age > config["hang_sec"].get<double>())
        std::printf("WARNING: no heartbeat for %.0fs - the manager looks hung\n", *age);
    }
    return pid || sup ? 0 : 3;
  }
  if (cmd == "run" || cmd == "pause" || cmd == "resume" || cmd == "drain" || cmd == "reload") {
    if (!pid && !lock_pid(files.sup_lock)) {
      std::printf("ERROR - the %s is not running\n", label.c_str());
      return 1;
    }
    if (cmd == "run") {
      std::string kind = a.pos.size() > 1 ? a.pos[1] : "";
      if (kind != "cycle" && kind != "fast" && kind != "flatten" && kind != "night") {
        std::fprintf(stderr, "run: kind must be one of cycle, fast, flatten, night\n");
        return 2;
      }
      send(files, "run", json{{"kind", kind}});
    } else {
      send(files, cmd);
    }
    std::printf("Sent '%s' to the %s\n", cmd.c_str(), label.c_str());
    return 0;
  }
  if (cmd == "config") {
    std::printf("%s\n", config.dump(1).c_str());
    return 0;
  }
  if (cmd == "history") {
    size_t n = a.has("-n") ? static_cast<size_t>(std::atoi(a.get("-n").c_str())) : 20;
    for (auto &h : read_history(files.history, n))
      std::printf("%s %6.1fs %-8s %-8s %s\n", strftime_local(h["start"].get<double>(), "%m/%d %H:%M:%S").c_str(),
                  h["duration"].get<double>(), pystr(h["kind"]).c_str(), pystr(h["result"]).c_str(),
                  h.value("summary", std::string()).c_str());
    return 0;
  }
  return 64;
}

// ------------------------------------------------------------------------------------------------------------
int regression_main(int argc, char **argv) {
  Args a = parse(argc, argv, {"--model", "--dir", "--config", "--core", "--wait", "-n", "--tick",
                              "--now"});
  std::string cmd = a.pos.empty() ? "status" : a.pos[0];
  if (cmd == "replay") return replay::main_replay();
  std::string model = a.get("--model");
  if (model != "sip" && model != "sip_trader") {
    std::fprintf(stderr, "osa_sip_regression_manager: --model sip|sip_trader is required\n");
    return 2;
  }
  std::string why = dev_core_refusal(a.get("--core"));
  if (!why.empty()) {
    std::printf("ERROR - %s\n", why.c_str());
    return 64;
  }
  std::string label = "regression manager (" + model + ")";
  Files files(a.has("--dir") ? a.get("--dir") : regression::default_root(model));
  std::string config_path = a.has("--config") ? a.get("--config") : regression::config_file();
  long pid = lock_pid(files.lock);
  json config;
  try {
    config = regression::load_config(config_path);
  } catch (const std::exception &e) {
    std::printf("ERROR - bad config %s: %s\n", config_path.c_str(), e.what());
    return 1;
  }
  if (cmd == "start" || cmd == "ensure") {
    bool fg = cmd == "start" && a.has("--foreground");
    ManagerSpec spec;
    spec.name = label;
    spec.log_file = join(log_dir_from_env(), "osa_sip_regression_manager_" + model + ".log");
    spec.files = files;
    spec.hang_sec = [config_path]() {
      try {
        return regression::load_config(config_path)["hang_sec"].get<double>();
      } catch (const std::exception &) {
        return regression::default_config()["hang_sec"].get<double>();
      }
    };
    spec.run_manager = [files, model, config_path]() {
      regression::Manager m(files, model, config_path, real_clock(), real_runner());
      if (!m.acquire()) {
        log().error("another regression manager (%s) holds %s", model.c_str(), files.lock.c_str());
        return lock_busy_exit(files.lock);
      }
      return m.serve();
    };
    return ensure_or_start(spec, cmd, config["hang_sec"].get<double>(), config["supervisor_grace_sec"].get<double>(), fg,
                           label);
  }
  if (cmd == "stop") return stop_manager(files, a.has("--wait") ? std::atof(a.get("--wait").c_str()) : 120, label);
  if (cmd == "status") {
    json state = read_json(files.state, json::object());
    if (!state.is_object()) state = json::object();
    if (!state.contains("model")) state["model"] = model;
    if (!state.contains("host")) state["host"] = short_host();
    long sup = lock_pid(files.sup_lock);
    if (a.has("--json")) {
      state["manager_running"] = pid != 0;
      state["supervisor_pid"] = sup ? json(sup) : json(nullptr);
      std::printf("%s\n", state.dump(1).c_str());
    } else {
      std::printf("%s\n", regression::describe_status(state, pid, sup, wall_now()).c_str());
    }
    return pid || sup ? 0 : 3;
  }
  if (cmd == "run" || cmd == "pause" || cmd == "resume" || cmd == "drain" || cmd == "reload") {
    if (!pid && !lock_pid(files.sup_lock)) {
      std::printf("ERROR - the %s is not running\n", label.c_str());
      return 1;
    }
    send(files, cmd);
    std::printf("Sent '%s' to the %s\n", cmd.c_str(), label.c_str());
    return 0;
  }
  if (cmd == "config") {
    json c = config;
    c["this_host"] = short_host();
    c["this_role"] = regression::role(config, short_host());
    std::printf("%s\n", c.dump(1).c_str());
    return 0;
  }
  if (cmd == "history") {
    size_t n = a.has("-n") ? static_cast<size_t>(std::atoi(a.get("-n").c_str())) : 20;
    for (auto &h : read_history(files.history, n))
      std::printf("%s %6.1fs %-8s %s: %s\n", strftime_local(h["start"].get<double>(), "%m/%d %H:%M:%S").c_str(),
                  h["duration"].get<double>(), pystr(h["result"]).c_str(), pystr(h["reason"]).c_str(),
                  h.value("summary", std::string()).c_str());
    return 0;
  }
  return 64;
}

// ------------------------------------------------------------------------------------------------------------
// the TAM / FAM manager (hold_manager.h): osa_hold_manager --model tam|fam COMMAND
int hold_main(int argc, char **argv) {
  Args a = parse(argc, argv, {"--model", "--dir", "--config", "--wait", "-n", "--core"});
  std::string cmd = a.pos.empty() ? "status" : a.pos[0];
  std::string model = a.get("--model");
  if (model != "tam" && model != "fam") {
    std::fprintf(stderr, "osa_hold_manager: --model tam|fam is required\n");
    return 2;
  }
  std::string label = model + " manager";
  Files files(a.has("--dir") ? a.get("--dir") : hold::default_root(model));
  std::string config_path = a.has("--config") ? a.get("--config") : hold::config_file(model);
  long pid = lock_pid(files.lock);
  json config;
  try {
    config = hold::load_config(model, config_path);
  } catch (const std::exception &e) {
    std::printf("ERROR - bad config %s: %s\n", config_path.c_str(), e.what());
    return 1;
  }
  if (cmd == "start" || cmd == "ensure") {
    bool fg = cmd == "start" && a.has("--foreground");
    ManagerSpec spec;
    spec.name = label;
    spec.log_file = join(log_dir_from_env(), "osa_hold_manager_" + model + ".log");
    spec.files = files;
    spec.hang_sec = [model, config_path]() {
      try { return hold::load_config(model, config_path)["hang_sec"].get<double>(); }
      catch (const std::exception &) { return hold::default_config(model)["hang_sec"].get<double>(); }
    };
    spec.run_manager = [files, model, config_path]() {
      hold::Manager m(files, model, config_path, real_clock(), real_runner());
      if (!m.acquire()) {
        log().error("another %s manager holds %s", model.c_str(), files.lock.c_str());
        return lock_busy_exit(files.lock);
      }
      return m.serve();
    };
    return ensure_or_start(spec, cmd, config["hang_sec"].get<double>(), config["supervisor_grace_sec"].get<double>(), fg, label);
  }
  if (cmd == "stop") return stop_manager(files, a.has("--wait") ? std::atof(a.get("--wait").c_str()) : 600, label);
  if (cmd == "status") {
    json state = read_json(files.state, json::object());
    if (!state.is_object()) state = json::object();
    if (!state.contains("model")) state["model"] = model;
    long sup = lock_pid(files.sup_lock);
    if (a.has("--json")) {
      state["manager_running"] = pid != 0;
      state["supervisor_pid"] = sup ? json(sup) : json(nullptr);
      std::printf("%s\n", state.dump(1).c_str());
    } else {
      std::printf("%s\n", hold::describe_status(state, pid, sup, wall_now()).c_str());
    }
    return pid || sup ? 0 : 3;
  }
  if (cmd == "run" || cmd == "follow" || cmd == "pause" || cmd == "resume" || cmd == "drain" || cmd == "reload") {
    if (!pid && !lock_pid(files.sup_lock)) {
      std::printf("ERROR - the %s is not running\n", label.c_str());
      return 1;
    }
    json kw = json::object();
    if (a.has("--core")) kw["core"] = a.get("--core");
    send(files, cmd, kw);
    std::printf("Sent '%s' to the %s\n", cmd.c_str(), label.c_str());
    return 0;
  }
  if (cmd == "config") { std::printf("%s\n", config.dump(1).c_str()); return 0; }
  if (cmd == "schedule") {
    Date day = local_day(wall_now());
    for (auto &s : hold::day_slots(config, day)) std::printf("%s %s\n", s.at.c_str(), s.kind.c_str());
    return 0;
  }
  if (cmd == "history") {
    size_t n = a.has("-n") ? static_cast<size_t>(std::atoi(a.get("-n").c_str())) : 20;
    for (auto &h : read_history(files.history, n))
      std::printf("%s %-6s %s %-6s %7.1fs %-8s %s\n", strftime_local(h["start"].get<double>(), "%m/%d %H:%M:%S").c_str(), pystr(h["kind"]).c_str(),
                  pystr(h["at"]).c_str(), pystr(h["core"]).c_str(), h["duration"].get<double>(), pystr(h["result"]).c_str(), h.value("summary", std::string()).c_str());
    return 0;
  }
  return 64;
}

// ------------------------------------------------------------------------------------------------------------
int news_main(int argc, char **argv) {
  Args a = parse(argc, argv, {"--dir", "--config", "--tick", "--now", "--wait", "-n", "--api"});
  std::string cmd = a.pos.empty() ? "status" : a.pos[0];
  if (cmd == "news-grid") return replay::main_news_grid();
#if OSAM_KIND == 4
  return newsmgr::main(argc, argv);         // the real C++ news manager (news_manager.h)
#else
  return 64;
#endif
}

}  // namespace
}  // namespace osam

#ifndef OSAM_KIND
#define OSAM_KIND 1
#endif

int main(int argc, char **argv) {
  if (argc == 2 && std::strcmp(argv[1], "--version-check") == 0) return 0;   // the wrappers: does it run here?
  // the AI agents' keys (D3, ai_keys.h): out of this process's environment before any child starts; only the agent
  // jobs that need one get it (aikeys::inject)
  osam::aikeys::take();
  osam::init_tz();
  try {
#if OSAM_KIND == 1
    return osam::sip_main(argc, argv);
#elif OSAM_KIND == 2
    return osam::trader_main(argc, argv);
#elif OSAM_KIND == 3
    return osam::regression_main(argc, argv);
#elif OSAM_KIND == 5
    return osam::hold_main(argc, argv);
#else
    return osam::news_main(argc, argv);
#endif
  } catch (const std::exception &e) {
    std::fprintf(stderr, "ERROR - %s\n", e.what());
    return 1;
  }
}
