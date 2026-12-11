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

// replay.cpp - the clock replay: the C++ managers run on a fake clock with fake children, driven one JSON line
// at a time by python/osa_sip/osa_sip/manager_replay.py, which runs the Python managers on the same clock and
// the same fake children and compares the decisions second by second.
//
//   <manager binary> replay      (stdin / stdout, JSON lines)
//   {"op": "init", "manager": "sip|trader|regression", "dir": ..., "config": ..., "data": ..., "repo": ...,
//    "log_dir": ..., "now": T0, "rules": [...], "mode": ..., "api": ..., "model": ..., "host": ...}
//   {"op": "tick", "now": T}           -> {"t", "events": [spawn / signal ...], "decision" | "child" | ...}
//   {"op": "restart", "now": T}        the manager crashes and a new one starts from its files
//   {"op": "quit"}
// A rule: {"tag": "sip_run:full", "from": t, "to": t, "seconds": s, "rc": 0, "hang": false,
//          "ignore_sigint": false, "fail": false, "touch": ["relative/to/data"]} - the first rule matching the
// child's tag (a prefix) and its start time decides how long it runs and how it ends.
//
// Also: <manager binary> news-grid  (stdin: {"config", "var", "data", "times", "apis"} -> the news schedule values)
//
// NOTICE: Rules based automation from public market data. It is not financial advice.

#include "mgr_core.h"
#include "news_plan.h"
#include "regression_manager.h"
#include "sip_manager.h"
#include "trader_manager.h"

#include <cerrno>
#include <cmath>
#include <csignal>
#include <iostream>
#include <limits>

#include <fcntl.h>
#include <sys/stat.h>
#include <unistd.h>

namespace osam {
namespace replay {

namespace {

struct FakeClock : Clock {
  double t = 0;
  double now() override { return t; }
  void sleep(double s) override {
    if (s > 0) t += s;
  }
};

struct Rule {
  std::string tag;
  double from = -std::numeric_limits<double>::infinity(), to = std::numeric_limits<double>::infinity();
  double seconds = 1;
  int rc = 0;
  bool hang = false, ignore_sigint = false, fail = false;
  std::set<int> ignore;                  // signals the child ignores
  std::vector<std::string> touch;
};

struct FakeRunner;

struct FakeChild : Child {
  FakeRunner *r = nullptr;
  double start = 0, end_at = 0;
  int rc = 0;
  bool ignore_sigint = false;
  std::set<int> ignore;
  std::optional<int> sig_rc;
  bool done = false;
  std::vector<std::string> touch;
  std::optional<int> poll() override;
  int wait() override;
  void finish_touch(double t);
};

struct FakeRunner : Runner {
  FakeClock *clock = nullptr;
  std::string data;
  std::vector<Rule> rules;
  json events = json::array();
  long next_pid = 900001;
  std::map<long, std::shared_ptr<FakeChild>> kids;

  std::shared_ptr<Child> spawn(const Spawn &s) override {
    double now = clock->now();
    const Rule *hit = nullptr;
    for (auto &r : rules)
      if (s.tag.rfind(r.tag, 0) == 0 && r.from <= now && now < r.to) {
        hit = &r;
        break;
      }
    Rule def;
    if (!hit) hit = &def;
    if (hit->fail) {
      events.push_back(json{{"type", "spawn_failed"}, {"t", now}, {"tag", s.tag}});
      throw SpawnError("[Errno 2] No such file or directory (replay rule)");
    }
    auto c = std::make_shared<FakeChild>();
    c->r = this;
    c->pid = next_pid++;
    c->start = now;
    c->end_at = hit->hang ? std::numeric_limits<double>::infinity() : now + hit->seconds;
    c->rc = hit->rc;
    c->ignore_sigint = hit->ignore_sigint;
    c->ignore = hit->ignore;
    c->touch = hit->touch;
    kids[c->pid] = c;
    json ev{{"type", "spawn"}, {"t", now}, {"tag", s.tag}, {"pid", c->pid}};
    // the SIP manager's children carry their command line (the harness compares it, as Python's Popen argv)
    for (const char *p : {"sip_run", "night_list", "dev_core", "other:"})
      if (s.tag.rfind(p, 0) == 0) {
        ev["argv"] = s.argv;
        break;
      }
    events.push_back(ev);
    return c;
  }
  int deliver(long pid, int sig) {
    auto it = kids.find(pid);
    if (it == kids.end() || it->second->poll()) {
      errno = ESRCH;
      return -1;
    }
    if (sig == 0) return 0;                     // a liveness probe
    events.push_back(json{{"type", "signal"}, {"t", clock->now()}, {"pid", pid}, {"sig", sig}});
    if (sig == SIGINT && it->second->ignore_sigint) return 0;
    if (it->second->ignore.count(sig)) return 0;
    it->second->sig_rc = -sig;
    return 0;
  }
  int killpg(long pid, int sig) override { return deliver(pid, sig); }
  int kill(long pid, int sig) override { return deliver(pid, sig); }
  bool alive(long pid) override {
    auto it = kids.find(pid);
    return it != kids.end() && !it->second->poll();
  }
};

void FakeChild::finish_touch(double t) {
  if (done) return;
  done = true;
  for (auto &rel : touch) {
    std::string p = join(r->data, rel);
    makedirs(dirname(p));
    FILE *fp = std::fopen(p.c_str(), "a");
    if (fp) std::fclose(fp);
    struct timespec ts[2];
    ts[0].tv_sec = ts[1].tv_sec = static_cast<time_t>(std::floor(t));
    ts[0].tv_nsec = ts[1].tv_nsec = static_cast<long>((t - std::floor(t)) * 1e9);
    utimensat(AT_FDCWD, p.c_str(), ts, 0);
  }
}

std::optional<int> FakeChild::poll() {
  if (sig_rc) return sig_rc;
  if (r->clock->now() >= end_at) {
    finish_touch(end_at);
    return rc;
  }
  return std::nullopt;
}

int FakeChild::wait() {
  if (sig_rc) return *sig_rc;
  if (std::isfinite(end_at) && r->clock->now() < end_at) r->clock->t = end_at;
  auto x = poll();
  return x ? *x : -9;
}

std::vector<Rule> parse_rules(const json &j) {
  std::vector<Rule> out;
  if (!j.is_array()) return out;
  for (auto &x : j) {
    Rule r;
    r.tag = x.value("tag", std::string());
    if (x.contains("from") && x["from"].is_number()) r.from = x["from"].get<double>();
    if (x.contains("to") && x["to"].is_number()) r.to = x["to"].get<double>();
    r.seconds = x.value("seconds", 1.0);
    r.rc = x.value("rc", 0);
    r.hang = x.value("hang", false);
    r.ignore_sigint = x.value("ignore_sigint", false);
    r.fail = x.value("fail", false);
    if (x.contains("ignore"))
      for (auto &g : x["ignore"]) r.ignore.insert(g.get<int>());
    if (x.contains("touch"))
      for (auto &p : x["touch"]) r.touch.push_back(p.get<std::string>());
    out.push_back(r);
  }
  return out;
}

json decision_json(const std::optional<sip::Decision> &d) {
  if (!d) return nullptr;
  return d->to_json();
}

}  // namespace

int main_replay() {
  FakeClock clock;
  FakeRunner runner;
  runner.clock = &clock;
  log().capture = false;
  log().clock = &clock;
  json init;
  std::unique_ptr<sip::Manager> sm;
  std::unique_ptr<trader::Manager> tm;
  std::unique_ptr<regression::Manager> rm;
  std::string kind;
  auto build = [&]() {
    Files files(init["dir"].get<std::string>());
    std::string cfg = init.value("config", std::string());
    if (kind == "sip") {
      if (sm && sm->lock_fd >= 0) ::close(sm->lock_fd);
      std::string auth;
      sm = std::make_unique<sip::Manager>(files, cfg, clock, runner, init["data"].get<std::string>(),
                                          init["repo"].get<std::string>(), &auth, init["log_dir"].get<std::string>());
      sm->write_records = false;
      sm->gate_runner = [](const std::vector<std::string> &) { return 0; };
      if (!sm->acquire()) throw std::runtime_error("lock held");
    } else if (kind == "trader") {
      if (tm && tm->lock_fd >= 0) ::close(tm->lock_fd);
      tm = std::make_unique<trader::Manager>(files, init.value("mode", std::string("paper")), cfg, clock, runner,
                                             init["repo"].get<std::string>(), init["log_dir"].get<std::string>(),
                                             init["data"].get<std::string>(), init.value("api", std::string("webull")));
      tm->write_records = false;
      tm->settings_change_cycles = init.value("settings_change_cycles", true);
      tm->gate_runner = [](const std::vector<std::string> &) { return 0; };
      if (!tm->acquire()) throw std::runtime_error("lock held");
    } else if (kind == "regression") {
      if (rm && rm->lock_fd >= 0) ::close(rm->lock_fd);
      rm = std::make_unique<regression::Manager>(files, init.value("model", std::string("sip")), cfg, clock, runner,
                                                 init["repo"].get<std::string>(), init["data"].get<std::string>(),
                                                 init.value("host", std::string("primary-host")));
      rm->write_records = false;
      bool marker = init.value("failover_marker", false);
      rm->marker_exists = [marker](const std::string &) { return marker; };
      if (init.contains("gate_refuse") && init["gate_refuse"].is_array()) {
        // the node gate refuses (1) inside the windows, else allows (0); every call is an event (gate:<job>:<rc>)
        json windows = init["gate_refuse"];
        rm->gate_runner = [windows, &clock, &runner](const std::vector<std::string> &argv) {
          double now = clock.now();
          int rc = 0;
          for (auto &w : windows)
            if (w.is_array() && w.size() == 2 && w[0].get<double>() <= now && now < w[1].get<double>()) rc = 1;
          runner.events.push_back(json{{"type", "gate"}, {"t", now},
                                       {"tag", "gate:" + (argv.empty() ? std::string() : argv.back()) + ":" +
                                                   std::to_string(rc)}});
          return rc;
        };
      } else {
        rm->gate_runner = [](const std::vector<std::string> &) { return 0; };
      }
      if (!rm->acquire()) throw std::runtime_error("lock held");
    } else {
      throw std::runtime_error("unknown manager " + kind);
    }
  };
  std::string line;
  while (std::getline(std::cin, line)) {
    json msg, out = json::object();
    try {
      msg = json::parse(line);
      std::string op = msg.value("op", std::string());
      if (msg.contains("now")) clock.t = std::max(clock.t, msg["now"].get<double>());
      if (op == "init") {
        init = msg;
        kind = msg["manager"].get<std::string>();
        clock.t = msg["now"].get<double>();
        runner.rules = parse_rules(msg.value("rules", json::array()));
        runner.data = msg["data"].get<std::string>();
        json env = msg.value("env", json::object());
        for (auto it = env.begin(); it != env.end(); ++it) setenv(it.key().c_str(), it.value().get<std::string>().c_str(), 1);
        // 11/23/2026: "log_file": the manager's log lines (fake clock stamps) into that file (the tests read them)
        if (msg.contains("log_file") && msg["log_file"].is_string()) log().open(msg["log_file"].get<std::string>(), 0, 0, false);
        build();
        out["ok"] = true;
      } else if (op == "restart") {
        build();
        out["ok"] = true;
      } else if (op == "tick") {
        if (kind == "sip") {
          beat(sm->files);
          try {
            sm->tick(clock.now());
          } catch (const std::exception &e) {
            log().error("manager tick failed: %s", e.what());
            out["tick_error"] = e.what();
          }
          out["decision"] = decision_json(sm->decision);
          out["running"] = sm->view.running ? sm->view.running->to_json() : json(nullptr);
        } else if (kind == "trader") {
          tm->tick(clock.now());
          out["child"] = tm->child ? json{{"kind", tm->child->kind}, {"reason", tm->child->reason},
                                          {"start", tm->child->start}}
                                   : json(nullptr);
        } else {
          rm->tick(clock.now());
          out["active"] = rm->active;
          out["reason"] = rm->reason;
          out["child"] = rm->child ? json{{"reason", rm->child->reason}, {"start", rm->child->start}} : json(nullptr);
        }
      } else if (op == "quit") {
        break;
      } else {
        out["error"] = "unknown op " + op;
      }
    } catch (const std::exception &e) {
      out["error"] = e.what();
    }
    out["t"] = clock.now();
    out["events"] = runner.events;
    runner.events = json::array();
    std::cout << py_dumps(out) << std::endl;
  }
  return 0;
}

// The news schedule for a list of times (compared with osa_news/manager.py's functions by the harness)
int main_news_grid() {
  std::stringstream ss;
  ss << std::cin.rdbuf();
  json in = json::parse(ss.str());
  if (in.contains("env"))
    for (auto it = in["env"].begin(); it != in["env"].end(); ++it)
      setenv(it.key().c_str(), it.value().get<std::string>().c_str(), 1);
  news::Calendar cal;
  cal.config = news::load_config(in.value("config", std::string()));
  cal.var_dir = in["var"].get<std::string>();
  cal.data_dir = in["data"].get<std::string>();
  json out = json::array();
  for (auto &t : in["times"]) {
    double ts = t.get<double>();
    json row{{"t", ts}, {"trading_day", cal.trading_day(ts)}, {"fast_window", cal.in_fast_window(ts)},
             {"night", cal.in_night(ts)}, {"poll_fast", cal.poll_fast(ts)}};
    json iv = json::object();
    for (auto it = in["apis"].begin(); it != in["apis"].end(); ++it) {
      bool fast = cal.poll_fast(ts);
      iv[it.key()] = json::array({cal.interval(it.key(), it.value(), fast), cal.backoff(it.key(), it.value(), fast, 1),
                                  cal.backoff(it.key(), it.value(), fast, 4)});
    }
    row["interval"] = iv;
    out.push_back(row);
  }
  std::cout << py_dumps(out) << std::endl;
  return 0;
}

}  // namespace replay
}  // namespace osam
