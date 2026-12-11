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

// regression_manager.cpp - see regression_manager.h. The logic of python/osa_sip/osa_sip/regression/manager.py.
//
// NOTICE: Rules based automation from public market data. It is not financial advice.

#include "regression_manager.h"

#include "trader_manager.h"     // last_line

#include <algorithm>
#include <csignal>
#include <cstring>

#include <fcntl.h>
#include <sys/resource.h>
#include <sys/stat.h>
#include <unistd.h>

namespace osam {
namespace regression {

json default_config() {
  return json::parse(R"JSON({
    "placement": "primary", "primary_host": "primary-host", "peer_ssh": "backup", "peer_repo": "~/git/osa_prod",
    "peer_data": "~/osa_data", "peer_timeout_sec": 30, "failover_marker": "/etc/cron.d/osa_oca_failover",
    "check_sec": 300, "refit_hours": 6, "nightly": "02:30", "takeover_sec": 600, "fit_timeout_sec": 600,
    "gate": "auto", "gate_timeout_sec": 25, "hang_sec": 180, "supervisor_grace_sec": 60})JSON");
}

json load_config(const std::string &path) {
  json config = default_config();
  if (!path.empty() && exists(path)) {
    json data;
    std::string err;
    if (!read_json_checked(path, data, err)) throw ConfigError(err);
    if (!data.is_object()) throw ConfigError(path + " must hold a JSON object");
    std::vector<std::string> unknown;
    for (auto it = data.begin(); it != data.end(); ++it)
      if (!config.contains(it.key())) unknown.push_back(it.key());
    if (!unknown.empty()) {
      std::string n;
      for (size_t i = 0; i < unknown.size(); ++i) n += (i ? ", " : "") + unknown[i];
      throw ConfigError("unknown settings: " + n);
    }
    json pl = data.value("placement", json("primary"));
    if (!(pl == json("primary") || pl == json("backup"))) throw ConfigError("placement must be primary or backup");
    for (auto it = data.begin(); it != data.end(); ++it) config[it.key()] = it.value();
  }
  check_config_types(default_config(), config);
  return config;
}

static std::string data_dir() { return data_dir_from_env(); }
static std::string var_dir() { return var_dir_from_env(); }

std::string default_root(const std::string &model) { return join(join(var_dir(), "osa_regression_manager"), model); }

std::string config_file() {
  std::string env = getenv_or("OSA_REGRESSION_CONFIG");
  if (!env.empty()) return expanduser(env);
  std::string old = join(join(var_dir(), "osa_regression"), "config.json");
  std::string etc = getenv_or("OSAetc", join(data_dir(), "etc"));
  return pick_path(join(join(etc, "osa_regression"), "config.json"), old);
}

std::string corrections_path(const std::string &model, const std::string &data) {
  return join(join(join(join(data, "var"), "osa_regression"), model), "corrections.json");
}

std::string role(const json &config, const std::string &host) {
  return host == config["primary_host"].get<std::string>() ? "primary" : "backup";
}

std::vector<std::string> input_files(const std::string &model, const std::string &data) {
  std::string v = join(data, "screeners/sip/validation");
  std::vector<std::string> files{join(v, "learning.jsonl"), join(v, "sip_session_scores.json")};
  if (model == "sip_trader") {
    std::string trading = join(data, "trading");
    // os.listdir order (not sorted) in Python: listdir() here sorts, which only changes the order of the
    // fingerprint entries - the same order every time, so a comparison with the last fit stays exact
    for (auto &a : listdir(trading)) {
      if (!is_dir(join(trading, a))) continue;
      for (auto mode : {"paper", "live"}) {
        std::string d = join(join(trading, a), mode);
        if (!is_dir(d)) continue;
        std::vector<std::string> js;
        for (auto &n : listdir(d))
          if (n.size() > 6 && n.substr(n.size() - 6) == ".jsonl") js.push_back(join(d, n));
        size_t from = js.size() > 3 ? js.size() - 3 : 0;
        for (size_t i = from; i < js.size(); ++i) files.push_back(js[i]);
      }
    }
  }
  return files;
}

json fingerprint(const std::vector<std::string> &files) {
  json out = json::array();
  for (auto &f : files) {
    struct stat st;
    if (stat(f.c_str(), &st) == 0)
      out.push_back(json::array({f, static_cast<long long>(st.st_mtim.tv_sec), static_cast<long long>(st.st_size)}));
    else
      out.push_back(json::array({f, 0, 0}));
  }
  return out;
}

static std::string shlex_quote(const std::string &s) {
  if (!s.empty() && s.find_first_not_of("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789@%+=:,./-_") ==
                        std::string::npos)
    return s;
  std::string out = "'";
  for (char c : s) out += c == '\'' ? std::string("'\"'\"'") : std::string(1, c);
  return out + "'";
}

static std::pair<int, std::string> run_capture(const std::vector<std::string> &argv, double timeout) {
  int fds[2];
  if (pipe2(fds, O_CLOEXEC) != 0) throw std::runtime_error(std::strerror(errno));
  Spawn s;
  s.argv = argv;
  s.out_fd = fds[1];
  s.new_session = false;
  std::shared_ptr<Child> c;
  try {
    c = real_runner().spawn(s);
  } catch (...) {
    ::close(fds[0]);
    ::close(fds[1]);
    throw;
  }
  ::close(fds[1]);
  fcntl(fds[0], F_SETFL, fcntl(fds[0], F_GETFL) | O_NONBLOCK);
  std::string out;
  double deadline = wall_now() + timeout;
  while (true) {
    char buf[8192];
    ssize_t n = read(fds[0], buf, sizeof buf);
    if (n > 0) {
      out.append(buf, n);
      continue;
    }
    auto rc = c->poll();
    if (rc && n == 0) {
      ::close(fds[0]);
      return {*rc, out};
    }
    if (wall_now() > deadline) {
      ::kill(static_cast<pid_t>(c->pid), SIGKILL);
      c->wait();
      ::close(fds[0]);
      throw std::runtime_error(sformat("Command timed out after %g seconds", timeout));
    }
    real_clock().sleep(0.05);
  }
}

json Peer::status() {
  const json &c = *config;
  std::string script = c["peer_repo"].get<std::string>() + "/automate/osa_sip_regression_manager.sh";
  std::pair<int, std::string> res;
  try {
    res = runner({"ssh", "-o", "BatchMode=yes", "-o",
                  sformat("ConnectTimeout=%d", static_cast<int>(c["peer_timeout_sec"].get<double>())),
                  c["peer_ssh"].get<std::string>(), script + " --model " + shlex_quote(model) + " status --json"},
                 c["peer_timeout_sec"].get<double>() + 10);
  } catch (const std::exception &e) {
    return json{{"error", std::string("ssh: ") + e.what()}};
  }
  try {
    json j = json::parse(res.second);
    if (j.is_object()) return j;
  } catch (const std::exception &) {
  }
  std::string t = res.second;
  while (!t.empty() && std::isspace(static_cast<unsigned char>(t.back()))) t.pop_back();
  return json{{"error", sformat("ssh exit %d: %s", res.first, t.substr(0, 200).c_str())}};
}

bool Peer::fetch(const std::string &dest) {
  const json &c = *config;
  std::string src = c["peer_data"].get<std::string>() + "/var/osa_regression/" + model + "/corrections.json";
  std::string tmp = dest + ".peer.tmp";
  makedirs(dirname(dest));
  std::pair<int, std::string> res;
  try {
    res = runner({"ssh", "-o", "BatchMode=yes", "-o",
                  sformat("ConnectTimeout=%d", static_cast<int>(c["peer_timeout_sec"].get<double>())),
                  c["peer_ssh"].get<std::string>(), "cat " + src},
                 c["peer_timeout_sec"].get<double>() + 10);
  } catch (const std::exception &e) {
    log().warning("peer corrections: ssh %s", e.what());
    return false;
  }
  json doc;
  try {
    doc = json::parse(res.second);
  } catch (const std::exception &) {
    log().warning("peer corrections unreadable (exit %d)", res.first);
    return false;
  }
  if (!doc.is_object() || doc.value("model", json()) != json(model)) return false;
  {
    FILE *fp = std::fopen(tmp.c_str(), "w");
    if (!fp) return false;
    std::fwrite(res.second.data(), 1, res.second.size(), fp);
    std::fclose(fp);
  }
  return std::rename(tmp.c_str(), dest.c_str()) == 0;
}

Manager::Manager(const Files &f, const std::string &m, const std::string &cpath, Clock &c, Runner &r,
                 const std::string &rep, const std::string &d, const std::string &h)
    : files(f), model(m), clock(c), runner(r) {
  config_path = cpath.empty() ? config_file() : cpath;
  config = load_config(config_path);
  repo = !rep.empty() ? rep : prod_repo_dir();          // never osa_public
  data = !d.empty() ? d : data_dir();
  host = !h.empty() ? h : short_host();
  peer.config = &config;
  peer.model = model;
  peer.runner = [](const std::vector<std::string> &argv, double timeout) { return run_capture(argv, timeout); };
  marker_exists = [](const std::string &p) { return exists(p); };
  gate_runner = [this](const std::vector<std::string> &argv) {
    return run_gate(argv, config["gate_timeout_sec"].get<double>());
  };
  started = clock.now();
  peer_ok_at = started;
  config_watch.source = "regression_manager_config";
  config_watch.process = "regression_manager:" + model;
  config_watch.data_dir = data;
  config_watch.path_fn = [this] { return config_path; };
  config_watch.load = [](const std::string &p) { return load_config(p); };
  config_watch.apply = [this](const json &j) { apply_config(j); };
}

void Manager::apply_config(const json &c) {
  config = c;
  next_check = 0;
}

bool Manager::acquire() {
  files.create();
  lock_fd = take_lock(files.lock);
  if (lock_fd < 0) return false;
  config_watch.write_records = write_records;
  config_watch.init(config);
  return true;
}

void Manager::decide(double now) {
  gate_asked.reset();
  decide_placement(now);
  if (active && !(gate_asked && *gate_asked == now) &&
      !(role(config, host) == "backup" && config["placement"] == json("backup"))) {
    gate = ask_gate(gate, now, gate_command(str(config, "gate"), repo), gate_runner, 0,
                    "osa_sip_regression_manager_" + model);
    if (!gate.ok) {
      active = false;
      reason = "node gate: " + gate.reason;
    }
  }
}

void Manager::decide_placement(double now) {
  const json &c = config;
  std::string me = role(c, host);
  std::string placement = c["placement"].get<std::string>();
  if (me == placement) {
    active = true;
    reason = me + " node (placement " + placement + ")";
    return;
  }
  if (me == "backup") {
    if (marker_exists(c["failover_marker"].get<std::string>())) {
      active = true;
      reason = "primary down: DRCM failed over to this node";
      return;
    }
    // The node gate is the failover signal every other OSA job follows (DRCM failed over with the primary
    // unreachable, or the primary in DRCM standby): a planned standby creates no marker file (manager.py 4855240).
    auto argv = gate_command(str(c, "gate"), repo);
    if (!argv.empty()) {
      gate = ask_gate(gate, now, argv, gate_runner, 0, "osa_sip_regression_manager_" + model);
      gate_asked = now;
      if (gate.ok) {
        active = true;
        reason = "the node gate allows this node: the services failed over here";
        return;
      }
    }
    active = false;
    reason = "standby: the primary fits (placement primary)";
    return;
  }
  if (!truthy(c["peer_ssh"])) {
    active = true;
    reason = "placement backup but no peer_ssh: fitting here";
    return;
  }
  json st = peer.status();
  peer_state = json{{"checked", now}};
  for (auto k : {"error", "host", "active", "reason", "last_fit", "now", "manager_running"})
    peer_state[k] = st.contains(k) ? st[k] : json(nullptr);
  double pnow = st.contains("now") && st["now"].is_number() ? st["now"].get<double>() : 0;
  bool fresh = !truthy(st.value("error", json())) && truthy(st.value("manager_running", json())) &&
               truthy(st.value("active", json())) && std::abs(now - pnow) < c["takeover_sec"].get<double>();
  auto sv = [&](const char *k) { return st.contains(k) && st[k].is_string() ? st[k].get<std::string>() : ""; };
  if (fresh) {
    peer_ok_at = now;
    active = false;
    reason = "the backup (" + (st.contains("host") ? (st["host"].is_string() ? sv("host") : st["host"].dump()) : "None") +
             ") fits (placement backup)";
    double peer_fit = 0;
    json lf = st.value("last_fit", json());
    if (lf.is_object() && lf.value("end", json()).is_number()) peer_fit = lf["end"].get<double>();
    std::string dest = corrections_path(model, data);
    double mine = mtime(dest).value_or(0);
    if (peer_fit && peer_fit > mine && peer.fetch(dest))
      log().info("copied the backup's %s corrections (fit %s)", model.c_str(), hms(peer_fit).c_str());
  } else if (now - peer_ok_at >= c["takeover_sec"].get<double>()) {
    std::string why = !sv("error").empty() ? sv("error") : !sv("reason").empty() ? sv("reason") : "not fitting";
    active = true;
    reason = sformat("backup silent for %.0fs (%s): fitting here", now - peer_ok_at, why.c_str());
  } else {
    std::string why = !sv("error").empty() ? sv("error") : "stale";
    active = false;
    reason = sformat("backup not answering (%s), taking over after %ss", why.c_str(), c["takeover_sec"].dump().c_str());
  }
}

std::string Manager::due(double now) {
  if (wanted) return "asked for by hand";
  json prints = fingerprint(input_files(model, data));
  if (prints != fitted_print) return fitted_print.is_null() ? "first fit" : "inputs changed";
  auto mt = mtime(corrections_path(model, data));
  if (!mt) return "no corrections file";
  double age = now - *mt;
  if (age > config["refit_hours"].get<double>() * 3600) return sformat("corrections %.0f h old", age / 3600);
  Date day = local_day(now);
  auto hmn = parse_hhmm(config["nightly"].get<std::string>());
  Local l = local(now);
  bool after = l.hour * 3600 + l.minute * 60 + l.second + l.usec / 1e6 >= hmn.first * 3600 + hmn.second * 60;
  double night_at = at_hms(day, hmn.first, hmn.second, 0);
  double lf_start = last_fit.is_object() && last_fit.value("start", json()).is_number() ? last_fit["start"].get<double>() : 0;
  if ((!last_night || *last_night != day) && after && lf_start < night_at) {
    last_night = day;
    return "nightly";
  }
  return "";
}

void Manager::launch(double now, const std::string &why) {
  std::vector<std::string> argv{join(repo, "automate/osa_sip_regression.sh"), "fit", "--model", model};
  std::string log_dir = log_dir_from_env();
  makedirs(log_dir);
  std::string out_path = join(log_dir, "osa_sip_regression_mgr_" + model + "_" + strftime_local(now, "%Y%m%d") + ".log");
  int out = ::open(out_path.c_str(), O_WRONLY | O_CREAT | O_APPEND | O_CLOEXEC, 0666);
  if (out < 0) throw std::runtime_error(out_path + ": " + std::strerror(errno));
  std::string head = "--- " + hms(now) + " fit (" + why + ")\n";
  if (::write(out, head.data(), head.size()) < 0) {
  }
  ChildRun c;
  c.prints = fingerprint(input_files(model, data));
  c.reason = why;
  c.start = now;
  c.out_fd = out;
  c.out_path = out_path;
  c.pos = static_cast<long>(lseek(out, 0, SEEK_END));
  Spawn s;
  s.argv = argv;
  s.out_fd = out;
  s.tag = "fit";
  try {
    c.proc = runner.spawn(s);
  } catch (...) {
    ::close(out);
    throw;
  }
  child = c;
  wanted = false;
  log().info("fit %s started (%s)", model.c_str(), why.c_str());
}

void Manager::reap(double now) {
  if (!child) return;
  ChildRun &c = *child;
  auto rc = c.proc->poll();
  double limit = config["fit_timeout_sec"].get<double>();
  if (!rc && now - c.start > limit && !c.killed) {
    log().error("fit pid %ld passed its %.0fs limit: stopping it", c.proc->pid, limit);
    c.killed = now;
    runner.killpg(c.proc->pid, SIGTERM);
  } else if (!rc && c.killed && now - *c.killed > 15) {
    runner.killpg(c.proc->pid, SIGKILL);
  }
  if (!rc) return;
  ::close(c.out_fd);
  std::string summary = trader::last_line(c.out_path, c.pos);
  std::string result = c.killed ? "timeout" : (*rc == 0 ? "ok" : sformat("exit %d", *rc));
  json record{{"kind", "fit"}, {"reason", c.reason}, {"start", c.start}, {"end", now},
              {"duration", py_round(now - c.start, 1)}, {"rc", *rc}, {"result", result}, {"summary", summary}};
  append_history(files.history, record);
  last_fit = record;
  if (*rc == 0) fitted_print = c.prints;
  if (*rc == 0) log().info("fit %s %s in %.1fs: %s", model.c_str(), result.c_str(), now - c.start, summary.c_str());
  else log().warning("fit %s %s in %.1fs: %s", model.c_str(), result.c_str(), now - c.start, summary.c_str());
  child.reset();
}

void Manager::read_commands() {
  for (auto &cmd : take_commands(files, false)) {
    json w = cmd.value("cmd", json());
    std::string what = w.is_string() ? w.get<std::string>() : "";
    log().info("command: %s", w.is_null() ? "None" : what.c_str());
    if (what == "stop" || what == "drain") {
      stop_requested = stop_requested || what == "stop";
      paused = true;
    } else if (what == "pause") {
      paused = true;
    } else if (what == "resume") {
      paused = false;
    } else if (what == "run") {
      wanted = true;
      next_check = 0;
    } else if (what == "reload") {
      try {
        apply_config(load_config(config_path));
      } catch (const std::exception &e) {
        log().error("config not reloaded: %s - the last good config stays", e.what());
      }
    }
  }
}

void Manager::tick(double now) {
  beat(files);
  read_commands();
  try {
    config_watch.poll();
  } catch (const std::exception &e) {
    log().error("config reload failed: %s", e.what());
  }
  reap(now);
  if (!child && !stop_requested && now >= next_check) {
    next_check = now + config["check_sec"].get<double>();
    decide(now);
    if (active && !paused) {
      std::string why = due(now);
      if (!why.empty()) launch(now, why);
    }
  }
  write_state(now);
}

int Manager::serve() {
  install_signals(false);
  signal(SIGHUP, SIG_DFL);
  if (setpriority(PRIO_PROCESS, 0, getpriority(PRIO_PROCESS, 0) + 10) != 0) {
  }
  log().info("OSA regression manager (%s) started on %s, pid %d", model.c_str(), host.c_str(), static_cast<int>(getpid()));
  while (!(stop_requested && !child)) {
    if (term_flag) stop_requested = true;
    tick(clock.now());
    if (term_flag) stop_requested = true;
    clock.sleep(1.0);
  }
  if (stop_requested) {
    FILE *fp = std::fopen(files.stopped.c_str(), "w");
    if (fp) {
      std::fprintf(fp, "%.0f\n", wall_now());
      std::fclose(fp);
    }
  }
  write_state(clock.now(), true);
  log().info("OSA regression manager (%s) stopped", model.c_str());
  return 0;
}

void Manager::write_state(double now, bool stopped) {
  json state{{"model", model}, {"host", host}, {"role", role(config, host)}, {"placement", config["placement"]},
             {"pid", getpid()}, {"started", started}, {"now", now}, {"active", active}, {"reason", reason},
             {"paused", paused}, {"stopped", stopped},
             {"child", child ? json{{"reason", child->reason}, {"start", child->start}, {"pid", child->proc->pid}}
                             : json(nullptr)},
             {"next_check", next_check}, {"last_fit", last_fit}, {"peer", peer_state}, {"gate", gate.to_json()}};
  write_json(files.state, state);
}

std::string describe_status(const json &state, long pid, long sup, double now) {
  std::vector<std::string> lines;
  std::string model = state.value("model", json("None")).is_string() ? state.value("model", std::string()) : "None";
  if (!pid) {
    lines.push_back("Regression manager (" + model + "): not running");
  } else {
    lines.push_back(sformat("Regression manager (%s) on %s (%s, placement %s): running, pid %ld%s", model.c_str(),
                            state.value("host", std::string("?")).c_str(), state.value("role", std::string("?")).c_str(),
                            state.value("placement", std::string("?")).c_str(), pid,
                            truthy(state.value("paused", json(false))) ? " PAUSED" : ""));
    lines.push_back(std::string("Fitting: ") + (truthy(state.value("active", json(false))) ? "yes" : "no") + " - " +
                    state.value("reason", std::string()));
  }
  json c = state.value("child", json());
  if (c.is_object() && pid)
    lines.push_back(sformat("Now:     fit (%s), pid %s, up %.0fs", c["reason"].get<std::string>().c_str(),
                            c["pid"].dump().c_str(), now - c["start"].get<double>()));
  json l = state.value("last_fit", json());
  if (l.is_object())
    lines.push_back(sformat("Last fit: %s %s in %ss: %s", strftime_local(l["start"].get<double>(), "%m/%d %H:%M").c_str(),
                            l.value("result", std::string()).c_str(), l.value("duration", json(0)).dump().c_str(),
                            l.value("summary", std::string()).c_str()));
  json p = state.value("peer", json::object());
  if (p.is_object() && !p.empty()) {
    std::string e = p.value("error", json()).is_string() && !p["error"].get<std::string>().empty() ? p["error"].get<std::string>() : "";
    lines.push_back("Peer:    " + (!e.empty() ? e : (p.value("host", json()).is_string() ? p["host"].get<std::string>() : p.value("host", json()).dump()) +
                                                    ": " + (p.value("reason", json()).is_string() ? p["reason"].get<std::string>() : p.value("reason", json()).dump())));
  }
  lines.push_back(sup ? sformat("Supervisor: pid %ld", sup) : "Supervisor: not running");
  std::string out;
  for (size_t i = 0; i < lines.size(); ++i) out += (i ? "\n" : "") + lines[i];
  return out;
}

}  // namespace regression
}  // namespace osam
