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

// hold_manager.cpp - see hold_manager.h.
//
// NOTICE: Rules based estimate from public market data. It is not financial advice.

#include "hold_manager.h"

#include "market_calendar.h"
#include "trader_manager.h"     // last_line
#include "ai_keys.h"
#include "../osa_hold/hold_time.h"   // the NYSE trading days by rule (::hold::is_trading_day)

#include <algorithm>
#include <csignal>
#include <cstring>

#include <fcntl.h>
#include <sys/resource.h>
#include <sys/stat.h>
#include <unistd.h>

namespace osam {
namespace hold {

json default_config(const std::string &model) {
  json c = json::parse(R"JSON({
    "cores": ["main"], "days": [0, 1, 2, 3, 4], "full_catch_up_min": 180, "follow_catch_up_min": 30,
    "full_timeout_sec": 5400, "follow_timeout_sec": 900, "gate": "auto", "gate_timeout_sec": 25, "gate_check_sec": 60,
    "hang_sec": 180, "supervisor_grace_sec": 60, "early_closes": {},
    "trader_mode": "off", "trader_main": true, "trader_catch_up_min": 10, "trader_timeout_sec": 300, "agent_points": [],
    "yield_windows": [["09:25", "09:40"], ["15:55", "16:05"]], "sip_lock_wait": true, "upload_min": 15,
    "upload_timeout_sec": 300, "event_wake": true, "event_wake_gap_min": 15})JSON");
  if (model == "fam") {
    c["full"] = json::array({"21:30"});
    c["follow"] = json::array({"10:50", "11:50", "12:50", "13:50", "14:50", "15:50"});
    c["after_close_follow"] = json::array({"16:20"});
    c["trader_cycle"] = json::array({"09:40"});
    for (int m = 10 * 60 + 35; m <= 15 * 60 + 35; m += 60) c["trader_cycle"].push_back(sformat("%02d:%02d", m / 60, m % 60));
    c["trader_cycle"].push_back("15:50");
    c["trader_stops"] = json::array({"15:51"});
  } else {
    c["full"] = json::array({"03:00", "20:30"});
    c["follow"] = json::array({"10:35", "11:35", "12:35", "13:35", "14:35", "15:35"});
    c["after_close_follow"] = json::array({"16:10"});
    c["trader_cycle"] = json::array({"09:40"});
    for (int m = 9 * 60 + 50; m <= 15 * 60 + 50; m += 15) c["trader_cycle"].push_back(sformat("%02d:%02d", m / 60, m % 60));
    c["trader_stops"] = json::array();
    for (int m = 9 * 60 + 35; m <= 16 * 60; m += 5) c["trader_stops"].push_back(sformat("%02d:%02d", m / 60, m % 60));
  }
  return c;
}

static bool hhmm_list(const json &v) {
  if (!v.is_array()) return false;
  for (auto &x : v) if (!x.is_string() || osacal::hhmm_minutes(x.get<std::string>()) < 0) return false;
  return true;
}

json load_config(const std::string &model, const std::string &path) {
  json config = default_config(model);
  if (!path.empty() && exists(path)) {
    json data;
    std::string err;
    if (!read_json_checked(path, data, err)) throw ConfigError(err);
    if (!data.is_object()) throw ConfigError(path + " must hold a JSON object");
    std::vector<std::string> unknown;
    for (auto it = data.begin(); it != data.end(); ++it)
      if (!config.contains(it.key()) && (it.key().empty() || it.key()[0] != '_')) unknown.push_back(it.key());
    if (!unknown.empty()) {
      std::string n;
      for (size_t i = 0; i < unknown.size(); ++i) n += (i ? ", " : "") + unknown[i];
      throw ConfigError("unknown settings: " + n);
    }
    for (auto it = data.begin(); it != data.end(); ++it) if (it.key().empty() || it.key()[0] != '_') config[it.key()] = it.value();
  }
  for (const char *k : {"full", "follow", "after_close_follow", "trader_cycle", "trader_stops"})
    if (!hhmm_list(config[k])) throw ConfigError(std::string(k) + " must be a list of HH:MM times");
  if (!config["cores"].is_array() || config["cores"].empty()) throw ConfigError("cores must be a list of core names (main first)");
  for (auto &c : config["cores"]) {
    std::string n = c.is_string() ? c.get<std::string>() : "";
    if (n.empty() || n.find_first_not_of("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-") != std::string::npos)
      throw ConfigError("bad core name " + c.dump());
  }
  check_config_types(default_config(model), config);
  static const std::set<std::string> points = {"pick_review", "entry_review", "warning_review", "plan_adjust", "nightly_tune", "trade_plan"};
  for (auto &it : config["agent_points"])
    if (!it.is_array() || it.size() != 2 || !it[0].is_string() || !points.count(it[0].get<std::string>()) || !it[1].is_string() ||
        osacal::hhmm_minutes(it[1].get<std::string>()) < 0)
      throw ConfigError("agent_points must be [[point, HH:MM], ...] with a point of pick_review, entry_review, warning_review, plan_adjust, nightly_tune, trade_plan");
  for (auto &w : config["yield_windows"])
    if (!w.is_array() || w.size() != 2 || !w[0].is_string() || !w[1].is_string() || osacal::hhmm_minutes(w[0].get<std::string>()) < 0 ||
        osacal::hhmm_minutes(w[1].get<std::string>()) < 0)
      throw ConfigError("yield_windows must be [[HH:MM, HH:MM], ...]");
  std::string tm = config["trader_mode"].is_string() ? config["trader_mode"].get<std::string>() : "";
  if (tm != "off" && tm != "dry_run" && tm != "virtual")
    throw ConfigError("trader_mode must be one of off, dry_run, virtual (paper and live are refused for holds)");
  return config;
}

std::string default_root(const std::string &model) { return join(join(var_dir_from_env(), "osa_hold_manager"), model); }

std::string config_file(const std::string &model) {
  std::string env = getenv_or("OSA_HOLD_MANAGER_CONFIG");
  if (!env.empty()) return expanduser(env);
  std::string etc = getenv_or("OSAetc", join(data_dir_from_env(), "etc"));
  return join(join(etc, "osa_hold_manager"), model + ".json");
}

std::vector<Slot> day_slots(const json &config, const Date &day) {
  std::vector<Slot> out;
  osacal::Closes closes = osacal::merge(config.value("early_closes", json::object()));
  int close = osacal::close_minute(day.iso(), closes);
  for (auto &t : config["full"]) out.push_back({"full", t.get<std::string>()});
  for (auto &t : config["follow"]) out.push_back({"follow", t.get<std::string>()});
  for (auto &t : config["after_close_follow"]) out.push_back({"follow", osacal::shift_hhmm(t.get<std::string>(), close), true});
  // the hold trader's passes (automate/osa_hold_trader.sh), only when a trader mode is set
  if (config.value("trader_mode", std::string("off")) != "off") {
    for (auto &t : config["trader_cycle"]) out.push_back({"cycle", t.get<std::string>()});
    for (auto &t : config["trader_stops"]) out.push_back({"stops", t.get<std::string>()});
    for (auto &a : config["agent_points"]) out.push_back({"agent:" + a[0].get<std::string>(), a[1].get<std::string>()});
  }
  std::stable_sort(out.begin(), out.end(), [](const Slot &a, const Slot &b) { return a.at < b.at; });
  return out;
}

static bool agent_kind(const std::string &k) { return k.compare(0, 6, "agent:") == 0; }
static bool trader_kind(const std::string &k) { return k == "cycle" || k == "stops" || agent_kind(k); }
std::string catch_up_key(const std::string &k) { return k == "full" ? "full_catch_up_min" : trader_kind(k) ? "trader_catch_up_min" : "follow_catch_up_min"; }
std::string timeout_key(const std::string &k) {
  return k == "full" ? "full_timeout_sec" : k == "upload" ? "upload_timeout_sec" : trader_kind(k) ? "trader_timeout_sec" : "follow_timeout_sec";
}
static bool light_kind(const std::string &k) { return k == "stops" || k == "upload"; }

static bool in_yield(const json &config, double now) {
  Local l = local(now);
  int t = l.hour * 60 + l.minute;
  for (auto &w : config["yield_windows"])
    if (osacal::hhmm_minutes(w[0].get<std::string>()) <= t && t < osacal::hhmm_minutes(w[1].get<std::string>())) return true;
  return false;
}
static std::string core_root(const std::string &model, const std::string &core) {
  return core == "main" ? data_dir_from_env() : join(join(join(join(data_dir_from_env(), "cores"), "hold"), model), core);
}
// a Claude_AI hold core: a dev core whose hold settings turn the agent on
static bool agent_on(const std::string &model, const std::string &core) {
  if (core == "main") return false;
  json doc = read_json(join(join(core_root(model, core), "trading"), "hold_settings_" + model + ".json"), json::object());
  return doc.is_object() && doc.contains("agent") && doc["agent"].is_object() && doc["agent"].contains("enabled") &&
         doc["agent"]["enabled"].is_boolean() && doc["agent"]["enabled"].get<bool>();
}
// an ai_trader hold core (11/24): its agent writes its own plans (agent.own_trades), a trade_plan after each full run
static bool own_trades(const std::string &model, const std::string &core) {
  if (!agent_on(model, core)) return false;
  json doc = read_json(join(join(core_root(model, core), "trading"), "hold_settings_" + model + ".json"), json::object());
  return doc["agent"].contains("own_trades") && doc["agent"]["own_trades"].is_boolean() && doc["agent"]["own_trades"].get<bool>();
}
// does a plan the core's trader holds carry a WATCH / TRIM / SELL warning in the model's plan book?
static bool held_warnings(const std::string &model, const std::string &core, const std::string &mode) {
  std::string root = core_root(model, core);
  json book = read_json(root + "/trading/webull/" + mode + "/hold_" + model + "/book.json", json::object());
  std::set<std::string> held;
  if (book.is_object() && book.contains("positions") && book["positions"].is_object())
    for (auto &p : book["positions"])
      if (p.is_object() && p.value("shares", json(0)).is_number() && p.value("shares", json(0)).get<double>() > 0 && p.contains("plan_id"))
        held.insert(p["plan_id"].is_string() ? p["plan_id"].get<std::string>() : p["plan_id"].dump());
  json plans = read_json(root + "/screeners/" + model + "/reports/" + model + "_plans.json", json::object());
  if (!plans.is_object() || !plans.contains("active") || !plans["active"].is_object()) return false;
  for (auto &p : plans["active"])
    if (p.is_object() && p.contains("id") && p["id"].is_string() && held.count(p["id"].get<std::string>()) && truthy(p.value("warnings", json())))
      return true;
  return false;
}

static std::string slot_key(const Date &day, const Slot &s, const std::string &core) { return day.iso() + " " + s.kind + " " + s.at + " " + core; }

Manager::Manager(const Files &f, const std::string &m, const std::string &cpath, Clock &c, Runner &r, const std::string &rep)
    : files(f), model(m), clock(c), runner(r) {
  config_path = cpath.empty() ? config_file(model) : cpath;
  config = load_config(model, config_path);
  repo = !rep.empty() ? rep : getenv_or("OSA_REPO", expanduser("~/git/osa_prod"));
  gate_runner = [this](const std::vector<std::string> &argv) { return run_gate(argv, config["gate_timeout_sec"].get<double>()); };
  started = clock.now();
  config_watch.source = "hold_manager_config";
  config_watch.process = "hold_manager:" + model;
  config_watch.data_dir = data_dir_from_env();
  config_watch.path_fn = [this] { return config_path; };
  config_watch.load = [this](const std::string &p) { return load_config(model, p); };
  config_watch.apply = [this](const json &j) { config = j; };
  sip_lock = [] { return sip_lock_holder(data_dir_from_env()) != 0; };
}

bool Manager::acquire() {
  files.create();
  lock_fd = take_lock(files.lock);
  if (lock_fd < 0) return false;
  config_watch.init(config);
  // today's runs already done (a restart picks up where the last manager stopped)
  std::string today = local_day(clock.now()).iso();
  for (auto &h : read_history(files.history, 500))
    if (h.value("day", std::string()) == today) done.insert(today + " " + h.value("kind", std::string()) + " " + h.value("at", std::string()) + " " + h.value("core", std::string()));
  return true;
}

std::optional<std::pair<Slot, std::string>> Manager::due(double now, bool light_only) {
  Date day = local_day(now);
  if (!wanted.empty() && !light_only) {
    auto w = wanted.front();
    return std::make_pair(Slot{w.first, "by hand"}, w.second);
  }
  bool weekday = false;
  for (auto &d : config["days"]) if (d.is_number() && d.get<int>() == day.weekday()) weekday = true;
  if (!weekday) { reason = "not a run day"; return std::nullopt; }
  // a market holiday is not a run day, and on an early close day no follow run starts after the close (review round 3:
  // TAM / FAM ran on Thanksgiving and their 12:35-15:50 follow runs ran after a 13:00 close)
  {
    json cfg = read_json(state_config(join(getenv_or("OSAvar", join(data_dir_from_env(), "var")), "osa_sip_manager")), json());
    if (cfg.is_object() && cfg.contains("holidays") && cfg["holidays"].is_array())
      for (auto &h : cfg["holidays"])
        if (h.is_string() && h.get<std::string>() == day.iso()) { reason = "a market holiday"; return std::nullopt; }
    // and the built-in NYSE rules of the hold plans (cpp/osa_hold/hold_time.h, market_days.py; OSA_MARKET_CLOSED adds
    // days), so a holiday missing from the SIP manager's list does not run either
    if (!::hold::is_trading_day(::hold::days_from_civil(day.y, day.m, day.d))) { reason = "a market holiday"; return std::nullopt; }
  }
  static const osacal::Closes closes = osacal::from_env();
  int close = osacal::close_minute(day.iso(), closes);
  for (auto &s : day_slots(config, day)) {
    double at = at_time(day, s.at);
    if (now < at) continue;
    if (light_kind(s.kind) != light_only) continue;
    // no follow run (nor trader pass) at or after an early close; the after-close follow runs were moved past it on
    // purpose (day_slots) and run (else the 16:10 / 16:20 run, shifted to 13:10 / 13:20, never ran on a 13:00 close)
    if (s.kind != "full" && !s.after_close && close < osacal::REGULAR_CLOSE) {
      int hh = 0, mm = 0;
      if (std::sscanf(s.at.c_str(), "%d:%d", &hh, &mm) == 2 && hh * 60 + mm >= close) continue;
    }
    for (auto &c : config["cores"]) {
      std::string core = c.get<std::string>();
      if (agent_kind(s.kind) && core == "main") continue;      // the agent runs on a dev hold core only
      // trader_main false (personal 11/30/2026: the Claude AI hold cores trade, main stays as it was): main gets no trader pass
      if (core == "main" && (s.kind == "cycle" || s.kind == "stops") && !config["trader_main"].get<bool>()) continue;
      std::string key = slot_key(day, s, core);
      if (done.count(key)) continue;
      double window = config[catch_up_key(s.kind)].get<double>() * 60;
      if (now - at > window) {
        done.insert(key);
        log().warning("%s %s %s (%s) skipped: %.0f min late, past its catch-up window", model.c_str(), s.kind.c_str(), s.at.c_str(), core.c_str(), (now - at) / 60);
        continue;
      }
      return std::make_pair(s, core);
    }
  }
  if (!light_only) reason = "waiting for the next slot";
  return std::nullopt;
}

void Manager::launch(double now, const Slot &slot, const std::string &core, const std::string &why) {
  std::vector<std::string> argv{join(repo, "automate/run_osa_" + model + "_model.sh")};
  if (slot.kind == "upload") argv = {join(repo, "automate/osa_admin_upload.sh"), "osa_hold_trader"};
  else if (agent_kind(slot.kind)) argv = {join(repo, "automate/osa_hold_trader.sh"), "agent", "--model", model, "--mode", str(config, "trader_mode"), "--point", slot.kind.substr(6)};
  else if (trader_kind(slot.kind)) argv = {join(repo, "automate/osa_hold_trader.sh"), slot.kind, "--model", model, "--mode", str(config, "trader_mode")};
  if (slot.kind == "follow") argv.push_back("--follow");
  if (core != "main") { argv.push_back("--core"); argv.push_back(core); }
  std::string log_dir = log_dir_from_env();
  makedirs(log_dir);
  std::string out_path = join(log_dir, "osa_hold_mgr_" + model + "_" + strftime_local(now, "%Y%m%d") + ".log");
  int out = ::open(out_path.c_str(), O_WRONLY | O_CREAT | O_APPEND | O_CLOEXEC, 0666);
  if (out < 0) throw std::runtime_error(out_path + ": " + std::strerror(errno));
  std::string head = "--- " + hms(now) + " " + slot.kind + " " + slot.at + " core " + core + " (" + why + ")\n";
  if (::write(out, head.data(), head.size()) < 0) {
  }
  ChildRun c;
  c.slot = slot; c.core = core; c.why = why; c.start = now; c.out_fd = out; c.out_path = out_path;
  c.pos = static_cast<long>(lseek(out, 0, SEEK_END));
  Spawn s;
  s.argv = argv;
  s.out_fd = out;
  s.env_set["OSA_REPO"] = repo;
  if (agent_kind(slot.kind) && agent_on(model, core)) {     // D3: the hold agent's key to its agent job only
    json doc = read_json(join(join(core_root(model, core), "trading"), "hold_settings_" + model + ".json"), json::object());
    aikeys::inject(s, aikeys::agent_key_name(doc.is_object() ? doc.value("agent", json::object()) : json::object()));
  }
  s.tag = slot.kind;
  try {
    c.proc = runner.spawn(s);
  } catch (...) {
    ::close(out);
    throw;
  }
  if (light_kind(slot.kind)) light = c;
  else child = c;
  log().info("%s %s %s (core %s) started: %s", model.c_str(), slot.kind.c_str(), slot.at.c_str(), core.c_str(), why.c_str());
}

void Manager::reap(double now) {
  reap_one(now, child);
  reap_one(now, light);
}

void Manager::reap_one(double now, std::optional<ChildRun> &slot) {
  if (!slot) return;
  ChildRun &c = *slot;
  auto rc = c.proc->poll();
  double limit = config[timeout_key(c.slot.kind)].get<double>();
  if (!rc && now - c.start > limit && !c.killed) {
    log().error("%s %s pid %ld passed its %.0fs limit: stopping it", model.c_str(), c.slot.kind.c_str(), c.proc->pid, limit);
    c.killed = now;
    runner.killpg(c.proc->pid, SIGTERM);
  } else if (!rc && c.killed && now - *c.killed > 15) {
    runner.killpg(c.proc->pid, SIGKILL);
  }
  if (!rc) return;
  ::close(c.out_fd);
  std::string summary = trader::last_line(c.out_path, c.pos);
  // the wrappers: 0 done, 2 done with failed stocks, 3 another run active
  std::string result = c.killed ? "timeout" : (*rc == 0 || *rc == 2) ? "ok" : *rc == 3 ? "busy" : sformat("exit %d", *rc);
  json record{{"day", local_day(c.start).iso()}, {"kind", c.slot.kind}, {"at", c.slot.at}, {"core", c.core}, {"why", c.why},
              {"start", c.start}, {"end", now}, {"duration", py_round(now - c.start, 1)}, {"rc", *rc}, {"result", result}, {"summary", summary}};
  append_history(files.history, record);
  last_run = record;
  if (result == "ok") log().info("%s %s %s (core %s) %s in %.1fs: %s", model.c_str(), c.slot.kind.c_str(), c.slot.at.c_str(), c.core.c_str(), result.c_str(), now - c.start, summary.c_str());
  else log().warning("%s %s %s (core %s) %s in %.1fs: %s", model.c_str(), c.slot.kind.c_str(), c.slot.at.c_str(), c.core.c_str(), result.c_str(), now - c.start, summary.c_str());
  std::string kind = c.slot.kind, core = c.core;
  double start = c.start;
  int code = *rc;
  slot.reset();
  if ((kind == "cycle" || kind == "stops" || agent_kind(kind)) && code == 0) upload_due = true;
  if (kind == "upload") last_upload = start;
  if (result == "ok" && (kind == "full" || kind == "follow") && core == "main") class_cone(now);    // follow: hourly, the sale-day book reads
  if (result == "ok" && str(config, "trader_mode") != "off" && agent_on(model, core)) {
    std::string point = kind == "full" ? (own_trades(model, core) ? "trade_plan" : "pick_review") : (kind == "follow" && held_warnings(model, core, str(config, "trader_mode"))) ? "warning_review" : "";
    if (!point.empty() && std::find(agent_queue.begin(), agent_queue.end(), std::make_pair(point, core)) == agent_queue.end())
      agent_queue.push_back({point, core});
  }
}

// The TAM / FAM class forecast cone of the new top 10 (personal 11/25: "lets produce 3 cone classes SIP, TAM, and
// FAM"; automate/osa_class_cone.sh, python/osa_forecast_classes/hold_cone.py): one at a time, never waited for
void Manager::class_cone(double now) {
  if (cone_proc && !cone_proc->poll()) return;
  cone_proc.reset();
  Spawn s;
  s.argv = {join(repo, "automate/osa_class_cone.sh"), model};
  std::string log_dir = log_dir_from_env();
  makedirs(log_dir);
  s.out_path = join(log_dir, "osa_class_cone_" + model + "_" + strftime_local(now, "%Y%m%d") + ".log");
  s.env_set["OSA_REPO"] = repo;
  s.tag = "other:osa_class_cone.sh";
  try {
    cone_proc = runner.spawn(s);
    log().info("%s class cone started", model.c_str());
  } catch (const std::exception &e) {
    log().error("%s class cone could not start: %s", model.c_str(), e.what());
  }
}

bool Manager::uploads() const {
  double m = config["upload_min"].is_number() ? config["upload_min"].get<double>() : 0;
  return m > 0 && getenv_or("OSA_UPLOAD", "1") != "0";
}

// ask the node gate and launch; false when the gate refuses
bool Manager::start(double now, const Slot &slot, const std::string &core, const std::string &why) {
  gate = ask_gate(gate, now, gate_command(str(config, "gate"), repo), gate_runner, config["gate_check_sec"].get<double>(), "osa_hold_manager_" + model);
  if (!gate.ok) { reason = "node gate: " + gate.reason; return false; }
  try {
    launch(now, slot, core, why);
    reason = "running " + slot.kind + " (core " + core + ")";
  } catch (const std::exception &e) {
    log().error("%s %s could not start: %s", model.c_str(), slot.kind.c_str(), e.what());
  }
  return true;
}

// the light jobs beside the heavy one: an upload after trader passes, the stop watch
// personal 12/07 (the event bus, cpp/osa_news_hot/bus.h): a new event on <data>/news/bus/wake (news up or down, halts,
// spikes, macro releases, the owner's manual / misc events) runs each ai_trader hold core's agent trade plan at once
// and then its trader cycle (by hand: no SIP yield window), at most once every event_wake_gap_min, weekdays 04:00-20:00
void Manager::event_wake(double now) {
  if (!truthy(config.value("event_wake", json(true)))) return;
  struct stat st;
  std::string p = join(join(join(data_dir_from_env(), "news"), "bus"), "wake");
  if (::stat(p.c_str(), &st) != 0) return;
  double m = double(st.st_mtime);
  if (bus_seen < 0) { bus_seen = m; return; }               // the first look: an old event is not news
  if (m <= bus_seen) return;
  if (now - m > 600) { bus_seen = m; return; }
  Date day = local_day(now);
  if (day.weekday() >= 5 || now < at_time(day, "04:00") || now >= at_time(day, "20:00")) { bus_seen = m; return; }
  double gap = 60 * (config.value("event_wake_gap_min", json(15)).is_number() ? config["event_wake_gap_min"].get<double>() : 15.0);
  if (now - last_event_wake < gap) return;                  // kept: it runs when the gap ends (if still under 10 min old)
  bus_seen = m;
  int n = 0;
  for (auto &c : config["cores"]) {
    if (!c.is_string()) continue;
    std::string core = c.get<std::string>();
    if (core == "main" || !own_trades(model, core)) continue;
    for (const char *k : {"agent:trade_plan", "cycle"})
      if (std::find(wanted.begin(), wanted.end(), std::make_pair(std::string(k), core)) == wanted.end()) wanted.push_back({k, core});
    n++;
  }
  if (n) {
    last_event_wake = now;
    log().info("%s: a bus event: the AI cores' trade plan and trader cycle run now (%d cores)", model.c_str(), n);
  }
}

void Manager::light_tick(double now) {
  if (light) return;
  if (upload_due && uploads() && now - last_upload >= 60 * config["upload_min"].get<double>()) {
    upload_due = false;
    start(now, Slot{"upload", "after a pass"}, "main", "the hold trader page");
    return;
  }
  auto d = due(now, true);
  if (d && !(child && child->slot.kind == "cycle"))
    if (start(now, d->first, d->second, "scheduled " + d->first.at)) done.insert(slot_key(local_day(now), d->first, d->second));
}

void Manager::read_commands() {
  for (auto &cmd : take_commands(files, false)) {
    json w = cmd.value("cmd", json());
    std::string what = w.is_string() ? w.get<std::string>() : "";
    log().info("command: %s", w.is_null() ? "None" : what.c_str());
    if (what == "stop" || what == "drain") { stop_requested = stop_requested || what == "stop"; paused = true; }
    else if (what == "pause") paused = true;
    else if (what == "resume") paused = false;
    else if (what == "run" || what == "follow") {
      std::string core = cmd.value("core", json("main")).is_string() ? cmd.value("core", std::string("main")) : "main";
      wanted.push_back({what == "run" ? "full" : "follow", core});
    } else if (what == "reload") {
      try { config = load_config(model, config_path); }
      catch (const std::exception &e) { log().error("config not reloaded: %s - the last good config stays", e.what()); }
    }
  }
}

void Manager::tick(double now) {
  beat(files);
  read_commands();
  try { config_watch.poll(); } catch (const std::exception &e) { log().error("config reload failed: %s", e.what()); }
  reap(now);
  // a new day: yesterday's slots are forgotten
  std::string today = local_day(now).iso();
  for (auto it = done.begin(); it != done.end();) { if (it->compare(0, 10, today) != 0) it = done.erase(it); else ++it; }
  if (!stop_requested && !paused && str(config, "trader_mode") != "off") light_tick(now);
  if (!stop_requested && !paused && str(config, "trader_mode") != "off") event_wake(now);
  if (!child && !stop_requested && !paused) {
    auto d = due(now);
    if (!d && !agent_queue.empty() && str(config, "trader_mode") != "off")
      d = std::make_pair(Slot{"agent:" + agent_queue.front().first, "after a run"}, agent_queue.front().second);
    if (d && d->first.at != "by hand" && in_yield(config, now)) {
      reason = "SIP's open / close: heavy runs wait";
    } else if (d && d->first.kind == "full" && truthy(config["sip_lock_wait"]) && sip_lock && sip_lock()) {
      reason = "waiting for SIP's run lock";
    } else if (d && d->first.kind == "cycle" && light) {
      reason = "waiting for the stop watch";
    } else if (d && d->first.at == "after a run") {
      if (start(now, d->first, d->second, "asked for by a finished run")) agent_queue.erase(agent_queue.begin());
    } else if (d) {
      gate = ask_gate(gate, now, gate_command(str(config, "gate"), repo), gate_runner, config["gate_check_sec"].get<double>(), "osa_hold_manager_" + model);
      if (!gate.ok) {
        reason = "node gate: " + gate.reason;
      } else {
        bool by_hand = d->first.at == "by hand";
        if (by_hand) wanted.erase(wanted.begin());
        else done.insert(slot_key(local_day(now), d->first, d->second));
        try {
          launch(now, d->first, d->second, by_hand ? "asked for by hand" : "scheduled " + d->first.at);
          reason = "running " + d->first.kind + " (core " + d->second + ")";
        } catch (const std::exception &e) {
          log().error("%s %s could not start: %s", model.c_str(), d->first.kind.c_str(), e.what());
        }
      }
    }
  } else if (paused) {
    reason = "paused";
  }
  write_state(now);
}

int Manager::serve() {
  install_signals(false);
  signal(SIGHUP, SIG_DFL);
  if (setpriority(PRIO_PROCESS, 0, getpriority(PRIO_PROCESS, 0) + 10) != 0) {
  }
  log().info("OSA %s manager started on %s, pid %d, cores %s", model.c_str(), short_host().c_str(), static_cast<int>(getpid()), config["cores"].dump().c_str());
  while (!(stop_requested && !child && !light)) {
    if (term_flag) stop_requested = true;
    tick(clock.now());
    if (term_flag) stop_requested = true;
    clock.sleep(1.0);
  }
  if (stop_requested) {
    FILE *fp = std::fopen(files.stopped.c_str(), "w");
    if (fp) { std::fprintf(fp, "%.0f\n", wall_now()); std::fclose(fp); }
  }
  write_state(clock.now(), true);
  log().info("OSA %s manager stopped", model.c_str());
  return 0;
}

void Manager::write_state(double now, bool stopped) {
  Date day = local_day(now);
  json next = nullptr;
  for (auto &s : day_slots(config, day)) {
    bool all = true;
    for (auto &c : config["cores"])
      if (!(agent_kind(s.kind) && c.get<std::string>() == "main") && !done.count(slot_key(day, s, c.get<std::string>()))) all = false;
    if (!all) { next = json{{"kind", s.kind}, {"at", s.at}}; break; }
  }
  json state{{"model", model}, {"host", short_host()}, {"pid", getpid()}, {"started", started}, {"now", now}, {"reason", reason},
             {"paused", paused}, {"stopped", stopped}, {"cores", config["cores"]},
             {"child", child ? json{{"kind", child->slot.kind}, {"at", child->slot.at}, {"core", child->core}, {"start", child->start}, {"pid", child->proc->pid}}
                             : json(nullptr)},
             {"next", next}, {"last_run", last_run}, {"gate", gate.to_json()}};
  if (str(config, "trader_mode") != "off") {     // the light job and the agent queue (none while the trader is off)
    state["light"] = light ? json{{"kind", light->slot.kind}, {"at", light->slot.at}, {"core", light->core}, {"start", light->start}, {"pid", light->proc->pid}}
                           : json(nullptr);
    json q = json::array();
    for (auto &x : agent_queue) q.push_back(json::array({x.first, x.second}));
    state["agent_queue"] = q;
  }
  write_json(files.state, state);
}

std::string describe_status(const json &state, long pid, long sup, double now) {
  std::vector<std::string> lines;
  std::string model = state.value("model", std::string("?"));
  if (!pid) lines.push_back("Hold manager (" + model + "): not running");
  else {
    lines.push_back(sformat("Hold manager (%s) on %s: running, pid %ld%s, cores %s", model.c_str(), state.value("host", std::string("?")).c_str(), pid,
                            truthy(state.value("paused", json(false))) ? " PAUSED" : "", state.value("cores", json::array()).dump().c_str()));
    lines.push_back("Now:     " + state.value("reason", std::string()));
  }
  json c = state.value("child", json());
  if (c.is_object() && pid)
    lines.push_back(sformat("Running: %s %s (core %s), pid %s, up %.0fs", c["kind"].get<std::string>().c_str(), c["at"].get<std::string>().c_str(),
                            c["core"].get<std::string>().c_str(), c["pid"].dump().c_str(), now - c["start"].get<double>()));
  json n = state.value("next", json());
  if (n.is_object()) lines.push_back("Next:    " + n["kind"].get<std::string>() + " at " + n["at"].get<std::string>());
  json l = state.value("last_run", json());
  if (l.is_object())
    lines.push_back(sformat("Last:    %s %s %s (core %s) %s in %ss: %s", strftime_local(l["start"].get<double>(), "%m/%d %H:%M").c_str(),
                            l.value("kind", std::string()).c_str(), l.value("at", std::string()).c_str(), l.value("core", std::string()).c_str(),
                            l.value("result", std::string()).c_str(), l.value("duration", json(0)).dump().c_str(), l.value("summary", std::string()).c_str()));
  lines.push_back(sup ? sformat("Supervisor: pid %ld", sup) : "Supervisor: not running");
  std::string out;
  for (size_t i = 0; i < lines.size(); ++i) out += (i ? "\n" : "") + lines[i];
  return out;
}

}  // namespace hold
}  // namespace osam
