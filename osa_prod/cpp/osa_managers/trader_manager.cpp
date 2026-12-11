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

// trader_manager.cpp - see trader_manager.h. The logic of python/osa_sip/osa_sip/trader_manager.py.
//
// NOTICE: Rules based automation from public market data. It is not financial advice.

#include "trader_manager.h"
#include "market_calendar.h"

#include <algorithm>
#include <chrono>
#include <cmath>
#include <csignal>
#include <cstring>
#include <fstream>

#include <fcntl.h>
#include <sys/stat.h>
#include <unistd.h>

namespace osam {
namespace trader {

static const std::map<std::string, int> PRIORITY{{"flatten", 0}, {"cycle", 1}, {"night", 1}, {"fast", 2}};

json default_config() {
  return json::parse(R"JSON({
    "fast_sec": 30, "cycle_min": 5, "cycle_offset_sec": 2, "day_start": "04:00", "last_cycle": "19:45",
    "flatten_times": ["15:55", "19:50"], "fast_end": "19:50", "new_list_gap_sec": 45, "bus_gap_sec": 120, "list_settle_sec": 3,
    "late_cycle_sec": 240, "late_flatten_sec": 300, "child_gap_sec": 2.5,
    "timeouts": {"cycle": 280, "fast": 120, "flatten": 660, "night": 200},
    "night_cycles": "auto", "night_min": 5, "night_fast_sec": 60, "fast_worker": "auto",
    "hang_sec": 120, "supervisor_grace_sec": 60, "gate": "auto", "gate_check_sec": 60, "gate_timeout_sec": 25,
    "gate_flatten_ahead_sec": 90})JSON");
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
    for (auto it = data.begin(); it != data.end(); ++it) {
      if (config[it.key()].is_object()) {
        if (!it.value().is_object()) throw ConfigError("setting " + it.key() + " must be an object");
        for (auto jt = it.value().begin(); jt != it.value().end(); ++jt) config[it.key()][jt.key()] = jt.value();
      } else {
        config[it.key()] = it.value();
      }
    }
  }
  check_config_types(default_config(), config);
  return config;
}

std::string unit_name(const std::string &mode, const std::string &api) {
  return api == "webull" ? mode : api + "_" + mode;
}

std::string default_root(const std::string &unit) {
  std::string d = getenv_or("OSA_TRADER_MANAGER_DIR");
  if (!d.empty()) return join(d, unit);
  return join(join(var_dir_from_env(), "osa_sip_trader_manager"), unit);
}

std::string hm(double ts) { return strftime_local(ts, "%H:%M:%S"); }

static std::string trim(const std::string &s) {
  size_t a = s.find_first_not_of(" \t\r\n\f\v");
  if (a == std::string::npos) return "";
  size_t b = s.find_last_not_of(" \t\r\n\f\v");
  return s.substr(a, b - a + 1);
}

std::string repo_head(const std::string &repo) {
  std::string git = join(repo, ".git");
  struct stat st;
  bool ok = false;
  if (stat(git.c_str(), &st) == 0 && S_ISREG(st.st_mode)) {
    std::string t = read_text(git, &ok);
    auto pos = t.find(':');
    if (!ok || pos == std::string::npos) return "";
    git = trim(t.substr(pos + 1));
    if (git.empty() || git[0] != '/') git = join(repo, git);
  }
  std::string head = trim(read_text(join(git, "HEAD"), &ok));
  if (!ok) return "";
  if (head.rfind("ref:", 0) != 0) return head;
  std::string ref = trim(head.substr(4));
  std::string common = git;
  if (exists(join(git, "commondir"))) {
    std::string cd = trim(read_text(join(git, "commondir"), &ok));
    common = cd[0] == '/' ? cd : realpath_or(join(git, cd));
  }
  for (auto &base : {git, common}) {
    std::string v = read_text(join(base, ref), &ok);
    if (ok) return trim(v);
  }
  std::ifstream in(join(common, "packed-refs"));
  std::string line;
  while (std::getline(in, line)) {
    std::istringstream ss(line);
    std::string a, b, c;
    ss >> a >> b;
    if (!(ss >> c) && !b.empty() && b == ref) return a;
  }
  return "";
}

static bool first4_digits(const std::string &line) {
  // Python line[:4].isdigit(): every char of the (up to 4 char) prefix is a digit, and it is not empty
  std::string p = line.substr(0, 4);
  if (p.empty()) return false;
  for (char c : p)
    if (!std::isdigit(static_cast<unsigned char>(c))) return false;
  return true;
}

static std::string keep_lines(const std::string &text) {
  std::vector<std::string> lines, keep;
  std::istringstream ss(text);
  std::string l;
  while (std::getline(ss, l)) {
    l = trim(l);
    if (!l.empty()) lines.push_back(l);
  }
  for (auto &x : lines)
    if (!first4_digits(x)) keep.push_back(x);
  std::string out;
  if (!keep.empty()) {
    for (size_t i = 0; i < keep.size(); ++i) out += (i ? " | " : "") + keep[i];
  } else {
    out = lines.empty() ? "" : lines.back();
  }
  return out.substr(0, 400);
}

std::string last_line(const std::string &path, long pos) {
  std::ifstream in(path, std::ios::binary);
  if (!in) return "";
  in.seekg(pos);
  std::stringstream ss;
  ss << in.rdbuf();
  return keep_lines(ss.str());
}

std::string summarize(const std::string &text) { return keep_lines(text); }

// ------------------------------------------------------------------------------------------------------------
bool Schedule::active(const Date &day) const {
  if (day.weekday() >= 5) return false;
  if (!holidays) return true;
  try {
    json days = holidays();
    if (!days.is_array()) return true;
    std::string iso = day.iso();
    for (auto &d : days)
      if (d.is_string() && d.get<std::string>() == iso) return false;
    return true;
  } catch (const std::exception &) {        // no holiday list: the weekdays decide
    return true;
  }
}

double Schedule::at(const Date &day, const std::string &hhmm) const {
  json ec;
  if (early_closes) {
    try {
      ec = early_closes();
    } catch (const std::exception &) {      // unreadable: the built-in list
    }
  }
  return at_time(day, osacal::shift_hhmm(hhmm, osacal::close_minute(day.iso(), osacal::merge(ec))));
}

std::vector<double> Schedule::flatten_slots(const Date &day) const {
  std::vector<double> out;
  for (auto &t : (*c)["flatten_times"]) out.push_back(at(day, t.get<std::string>()));
  return out;
}

std::optional<double> Schedule::cycle_slot(double now) const {
  Date day = local_day(now);
  if (!active(day)) return std::nullopt;
  double first = at_time(day, (*c)["day_start"].get<std::string>());
  double last = at(day, (*c)["last_cycle"].get<std::string>());
  double step = (*c)["cycle_min"].get<double>() * 60;
  double off = (*c)["cycle_offset_sec"].get<double>();
  if (now < first + off) return std::nullopt;
  long long k = static_cast<long long>(py_floordiv(std::min(now, last + off) - first - off, step));
  double slot = first + k * step;
  auto flats = flatten_slots(day);
  while (std::find(flats.begin(), flats.end(), slot) != flats.end() && k > 0) {
    k -= 1;
    slot = first + k * step;
  }
  return slot + off;
}

std::optional<double> Schedule::next_cycle(double now) const {
  Date day = local_day(now);
  if (!active(day)) return std::nullopt;
  double first = at_time(day, (*c)["day_start"].get<std::string>());
  double last = at(day, (*c)["last_cycle"].get<std::string>());
  double step = (*c)["cycle_min"].get<double>() * 60;
  double slot = now < first ? first : first + (static_cast<long long>(py_floordiv(now - first, step)) + 1) * step;
  auto flats = flatten_slots(day);
  while (std::find(flats.begin(), flats.end(), slot) != flats.end()) slot += step;
  if (slot <= last) return slot + (*c)["cycle_offset_sec"].get<double>();
  return std::nullopt;
}

bool Schedule::fast_window(double now) const {
  Date day = local_day(now);
  return active(day) && at_time(day, (*c)["day_start"].get<std::string>()) <= now &&
         now < at(day, (*c)["fast_end"].get<std::string>());
}

// ------------------------------------------------------------------------------------------------------------
// The ledger fold (only held / working)
// ------------------------------------------------------------------------------------------------------------
static double fnum(const json &v) {
  if (v.is_null()) return 0;
  if (v.is_number()) return v.get<double>();
  if (v.is_boolean()) return v.get<bool>() ? 1 : 0;
  if (v.is_string()) return std::stod(v.get<std::string>());      // float('12') - a bad string throws
  throw std::runtime_error("not a number");
}

bool ledger_something_open(const std::string &path) {
  try {
    std::ifstream in(path);
    if (!in) return exists(path);                 // missing: an empty day; unreadable: let the trader look
    struct Order {
      std::string status, ticker, side;
      double filled = 0;
    };
    std::map<std::string, Order> orders;
    std::map<std::string, std::pair<double, double>> hold;   // ticker -> bought, sold
    std::string line;
    while (std::getline(in, line)) {
      line = trim(line);
      if (line.empty()) continue;
      json r;
      try {
        r = json::parse(line);
      } catch (const std::exception &) {
        continue;                                 // a torn last line
      }
      std::string ev = r.at("event").get<std::string>();
      if (ev == "placed") {
        const json &intent = r.at("intent");
        Order o;
        o.status = "PLACED";
        o.ticker = intent.at("ticker").get<std::string>();
        o.side = intent.value("side", json("")).is_string() ? intent.value("side", std::string()) : "";
        orders[intent.at("client_order_id").get<std::string>()] = o;
      } else if (ev == "status") {
        auto it = orders.find(r.at("client_order_id").get<std::string>());
        if (it == orders.end()) continue;
        Order &o = it->second;
        double new_qty = r.contains("filled_qty") && truthy(r["filled_qty"]) ? fnum(r["filled_qty"]) : 0;
        json price = r.value("filled_price", json());
        double delta = new_qty - o.filled;
        if (delta > 0 && !price.is_null()) {
          fnum(price);
          auto &h = hold[o.ticker];
          if (o.side == "BUY") h.first += delta;
          else h.second += delta;
        }
        if (r.contains("status")) o.status = r["status"].get<std::string>();
        o.filled = std::max(new_qty, o.filled);
      }
    }
    for (auto &kv : orders) {
      const std::string &s = kv.second.status;
      if (s == "PLACED" || s == "SUBMITTED" || s == "PENDING" || s == "PARTIAL_FILLED") return true;
    }
    for (auto &kv : hold) {
      double shares = std::nearbyint(kv.second.first - kv.second.second);   // int(round(...)): half even
      if (shares > 0) return true;
    }
    return false;
  } catch (const std::exception &) {
    return true;
  }
}

// ------------------------------------------------------------------------------------------------------------
// The fast worker (broker/fast_worker.py over stdin / stdout)
// ------------------------------------------------------------------------------------------------------------
long FastWorker::send() {
  sent += 1;
  std::string line = py_dumps(json{{"id", sent}}) + "\n";
  if (proc->in_fd >= 0) {
    ssize_t n = ::write(proc->in_fd, line.data(), line.size());
    if (n < 0) throw std::runtime_error(std::string("fast worker: ") + std::strerror(errno));
  }
  return sent;
}

std::optional<json> FastWorker::reply() {
  if (proc->out_fd >= 0) {
    char tmp[65536];
    while (true) {
      ssize_t n = ::read(proc->out_fd, tmp, sizeof tmp);
      if (n > 0) {
        buf.append(tmp, n);
        continue;
      }
      if (n < 0 && (errno == EAGAIN || errno == EINTR)) break;
      break;
    }
  }
  size_t pos;
  while ((pos = buf.find('\n')) != std::string::npos) {
    std::string line = buf.substr(0, pos);
    buf.erase(0, pos + 1);
    json rep;
    try {
      rep = json::parse(line);
    } catch (const std::exception &) {
      continue;
    }
    if (rep.is_object() && rep.value("id", json()) == json(sent)) return rep;
  }
  return std::nullopt;
}

void FastWorker::close() {
  if (proc->in_fd >= 0) ::close(proc->in_fd);
  if (proc->out_fd >= 0) ::close(proc->out_fd);
  proc->in_fd = proc->out_fd = -1;
}

// ------------------------------------------------------------------------------------------------------------
// The manager
// ------------------------------------------------------------------------------------------------------------
Manager::Manager(const Files &f, const std::string &m, const std::string &cpath, Clock &c, Runner &r,
                 const std::string &rep, const std::string &logd, const std::string &d, const std::string &a)
    : files(f), mode(m), api(a), clock(c), runner(r) {
  unit = unit_name(mode, api);
  config_path = cpath.empty() ? files.config() : cpath;
  config = load_config(config_path);
  schedule = std::make_unique<Schedule>(&config, [this] { return market_holidays(); },
                                        [this] { return market_early_closes(); });
  // the repo the trader commands come from: osa_prod (OSA_REPO, else this binary's checkout)
  repo = !rep.empty() ? rep : prod_repo_dir();          // never osa_public
  log_dir = !logd.empty() ? logd : log_dir_from_env();
  data = !d.empty() ? d : data_dir_from_env();
  if (mode == "paper" && api == "webull" && getenv_or("OSA_CORE_MAIN_DATA").empty()) {
    dev_cores = std::make_unique<sip::DevCores>();
    dev_cores->kind = "trader";
    dev_cores->cpp_repo = prod_repo_dir();            // a candidate with var/managers.cpp: osa_prod's C++ manager + trader
    dev_cores->log_dir = log_dir;
    std::string node = getenv_or("DRTRADE_GATE_HOST", short_host());
    dev_cores->node = node.substr(0, node.find('.'));
  }
  started = clock.now();
  list_mtimes = list_mtimes_now();
  gate_runner = [this](const std::vector<std::string> &argv) {
    return run_gate(argv, config["gate_timeout_sec"].get<double>());
  };
  config_watch.source = "trader_manager_config";
  config_watch.process = "trader_manager:" + unit;
  config_watch.data_dir = data;
  config_watch.path_fn = [this] { return config_path; };
  config_watch.load = [](const std::string &p) { return load_config(p); };
  config_watch.apply = [this](const json &j) { apply_config(j); };
  env_file = getenv_or("WEBULL_ENV", join(getenv_or("DRSECRETS_DIR", expanduser("~/.drsecrets")), "drtrade_secrets.ehd"));
  resume_from_history(clock.now());
}

void Manager::apply_config(const json &c) { config = c; }

static json holidays_from(const std::string &var);
static json early_closes_from(const std::string &var);

json Manager::market_holidays() {
  double now = std::chrono::duration<double>(std::chrono::steady_clock::now().time_since_epoch()).count();
  if (holiday_checked != 0 && now - holiday_checked < 3600) return holiday_days;
  try {
    holiday_days = holidays_from(getenv_or("OSAvar", join(data, "var")));
    early_close_days = early_closes_from(getenv_or("OSAvar", join(data, "var")));
  } catch (const std::exception &) {        // no holiday list: the weekdays decide
    holiday_days = json::array();
  }
  holiday_checked = now;
  return holiday_days;
}

json Manager::market_early_closes() {
  market_holidays();
  return early_close_days;
}

void Manager::resume_from_history(double now) {
  Date day = local_day(now);
  std::vector<double> flats = schedule->active(day) ? schedule->flatten_slots(day) : std::vector<double>{};
  std::map<double, int> flatten_failed;      // per slot: the flatten runs in its window that did not end "ok"
  for (auto &h : read_history(files.history, 500)) {
    double start = h.value("start", 0.0);
    if (local_day(start) != day) continue;
    std::string kind = h.contains("kind") && h["kind"].is_string() ? h["kind"].get<std::string>() : "None";
    last[kind] = std::max(last.count(kind) ? last[kind] : 0.0, start);
    last_result = h;
    std::string reason = h.contains("reason") && h["reason"].is_string() ? h["reason"].get<std::string>() : "";
    if (kind == "cycle" && reason.rfind("cycle slot", 0) == 0) done_cycle_slot = schedule->cycle_slot(start);
    if (kind == "night" && reason.rfind("night slot", 0) == 0) {
      double step = config["night_min"].get<double>() * 60, off = config["cycle_offset_sec"].get<double>();
      done_night_slot = py_floordiv(start - off, step) * step + off;
    }
    // a flatten slot is done only by a flatten that ended "ok" (a record without a result: by its rc); a failed or
    // timed-out one runs again after a restart as reap() would have run it, at most twice more (review 11/20: a
    // restart after a failed 15:55 flatten marked the slot done, so it never ran again and the missed alert stayed off)
    if (kind == "flatten") {
      bool ok = h.contains("result") && h["result"].is_string() ? h["result"].get<std::string>() == "ok"
                                                                 : !(h.contains("rc") && h["rc"].is_number() && h["rc"].get<double>() != 0);
      for (double t : flats)
        if (t - 60 <= start && start <= t + config["late_flatten_sec"].get<double>()) {
          if (ok) done_flatten.insert(t);
          else flatten_failed[t]++;
        }
    }
  }
  for (auto &f : flatten_failed) {
    if (done_flatten.count(f.first)) continue;
    flatten_retries[f.first] = std::max(flatten_retries[f.first], std::min(f.second, 2));
    if (f.second >= 3) done_flatten.insert(f.first);      // tried 3 times: reap() alerted "not run again"
  }
  json fs_mark = read_json(join(files.root, "flatten_started.json"), json::object());
  // only while that flatten still runs: a flatten that is gone may run again (a second one finds nothing to sell)
  // the same process (pid and /proc start time: a reused pid is not it; review round 3)
  long fpid = fs_mark.is_object() && fs_mark.contains("pid") && fs_mark["pid"].is_number() ? fs_mark["pid"].get<long>() : 0;
  long long fstart = fs_mark.is_object() && fs_mark.contains("proc_start") && fs_mark["proc_start"].is_number() ? fs_mark["proc_start"].get<long long>() : -2;
  if (fpid > 0 && proc_start(fpid) == fstart && fs_mark.contains("slot") && fs_mark["slot"].is_number())
    for (double t : flats)
      if (std::fabs(t - fs_mark["slot"].get<double>()) < 1) done_flatten.insert(t);
}

bool Manager::acquire() {
  files.create();
  lock_fd = take_lock(files.lock);
  if (lock_fd < 0) return false;
  config_watch.write_records = write_records;
  config_watch.init(config);
  return true;
}

bool Manager::worker_wanted() const {
  if (cpp_trader()) return false;            // the C++ trader starts fast: each fast pass is its own run
  json v = config.value("fast_worker", json("auto"));
  if (v.is_string() && v.get<std::string>() == "auto") return mode == "paper";
  return truthy(v);
}

void Manager::stop_worker(const std::string &why) {
  if (!worker) return;
  auto w = std::move(worker);
  log().info("fast worker pid %ld stopped: %s", w->proc->pid, why.c_str());
  w->close();
  if (w->alive()) {
    runner.killpg(w->proc->pid, SIGTERM);
    dying.push_back({w->proc, clock.now()});
  }
}

void Manager::reap_dying(double now) {
  std::vector<std::pair<std::shared_ptr<Child>, double>> keep;
  for (auto &ps : dying) {
    if (!ps.first->poll()) {
      if (now - ps.second > 15) runner.killpg(ps.first->pid, SIGKILL);
      keep.push_back(ps);
    }
  }
  dying = keep;
}

FastWorker &Manager::fast_worker(double now, int out_fd) {
  Date day = local_day(now);
  std::string head = repo_head(repo);
  if (worker) {
    std::string sig = stat_sig(env_file);
    std::string why = !worker->alive() ? "it exited"
                      : worker->day != day ? "a new day"
                      : worker->head != head ? "the code changed"
                      : sig != worker->env_sig ? "the broker credentials file changed" : "";
    if (!why.empty()) stop_worker(why);
  }
  if (!worker) {
    Spawn s;
    s.argv = {wrapper(), "fast-worker", "--mode", mode};
    if (api != "webull") {
      s.argv.push_back("--api");
      s.argv.push_back(api);
    }
    s.pipe_stdin = s.pipe_stdout = true;
    s.out_fd = out_fd;                        // stderr goes to the day's command log
    s.env_set = {{"OSA_NODE_GATED", "1"}};
    s.tag = "trader:fast-worker";
    worker = std::make_unique<FastWorker>();
    worker->proc = runner.spawn(s);
    worker->day = day;
    worker->head = head;
    worker->env_sig = stat_sig(env_file);
    log().info("fast worker started, pid %ld", worker->proc->pid);
  }
  return *worker;
}

bool Manager::gate_allows(double now) {
  gate = ask_gate(gate, now, gate_command(str(config, "gate"), repo), gate_runner, config["gate_check_sec"].get<double>(),
                  "osa_sip_trader_manager_" + unit);
  return gate.ok;
}

bool Manager::flatten_ahead(double now) {
  Date day = local_day(now);
  double ahead = config["gate_flatten_ahead_sec"].get<double>();
  if (!schedule->active(day)) return false;
  for (double t : schedule->flatten_slots(day))
    if (0 < t - now && t - now <= ahead && !done_flatten.count(t)) return true;
  return false;
}

std::vector<std::string> Manager::list_files() const {
  std::string reports = join(data, "screeners/sip/reports");
  return {join(reports, "sip_daytrade_top10.csv"), join(reports, "sip_daytrade_top10_pre.csv"),
          join(reports, "sip_daytrade_top10_regular.csv"), join(reports, "sip_daytrade_top10_post.csv"),
          join(data, "news/hot/trader_wake")};
}

std::map<std::string, std::optional<double>> Manager::list_mtimes_now() const {
  std::map<std::string, std::optional<double>> out;
  for (auto &p : list_files()) out[p] = mtime(p);
  return out;
}

bool Manager::something_open(double now) {
  std::string path = join(join(join(data, "trading"), api), mode) + "/" + local_day(now).iso() + ".jsonl";
  return ledger_something_open(path);
}

bool Manager::new_list(double now) {
  bool changed = false;
  for (auto &kv : list_mtimes) {
    auto mt = mtime(kv.first);
    if (!mt) continue;
    if (mt != kv.second && now - *mt >= config["list_settle_sec"].get<double>()) {
      bool had = kv.second.has_value();
      kv.second = mt;
      changed = changed || had;
    }
  }
  return changed;
}

// 12/08 premarket runner study (fix 4): the long SIP trader reads the event bus (news/bus/wake: every catalyst, halt,
// spike, 1-minute trigger and 04:00 gap plan), not only trader_wake's up news: a new event under 10 minutes old asks
// for a cycle, at most one every bus_gap_sec (0 = off)
bool Manager::bus_event(double now) {
  double gap = config.contains("bus_gap_sec") ? config["bus_gap_sec"].get<double>() : 120;
  auto mt = mtime(join(data, "news/bus/wake"));
  if (!bus_seen) {
    bus_seen = true;
    bus_mtime = mt;
    return false;
  }
  if (!mt || mt == bus_mtime || gap <= 0) return false;
  double lc = last.count("cycle") ? last["cycle"] : 0;
  if (now - lc < gap) return false;
  bus_mtime = mt;
  return now - *mt < 600;
}

bool Manager::settings_changed(double now) {
  if (!settings_change_cycles) return false;
  // TradePaths(data, api).settings_source(mode): the mode's own file when it exists, else the shared one
  std::string own = api == "webull" ? join(data, "trading") : join(join(data, "trading"), api);
  std::string path = join(own, mode == "live" ? "trade_settings_live.json" : "trade_settings_paper.json");
  if (!exists(path)) path = join(own, "trade_settings.json");
  auto mt = mtime(path);
  if (!mt) return false;
  if (!settings_mtime) {
    settings_mtime = mt;
    return false;
  }
  if (*mt != *settings_mtime && now - *mt >= config["list_settle_sec"].get<double>()) {
    settings_mtime = mt;
    log().info("trade settings changed (%s): a cycle now", path.c_str());
    return true;
  }
  return false;
}

bool Manager::night_wanted(double /*now*/) {
  json v = config.value("night_cycles", json("auto"));
  if ((v.is_boolean() && !v.get<bool>()) || (mode != "paper" && mode != "live")) return false;
  // Live: the night slot needs the broker's live switch on and live_night (osa_trader night.h live_night_refusal).
  // This manager never starts a live night slot (12/10/2026: unchanged; the trader refuses one too while the live
  // switch is not on); turning it on needs this port changed too.
  if (mode == "live") return false;
  std::string own = api == "webull" ? join(data, "trading") : join(join(data, "trading"), api);
  std::string path = join(own, "trade_settings_paper.json");
  if (!exists(path)) path = join(own, "trade_settings.json");
  std::string sig = path + "|" + stat_sig(path);
  if (!night_has || sig != night_sig) {
    json doc;
    std::string err;
    json value;
    if (!exists(path)) {
      value = json{{"live_ok", false}, {"news_overnight", false}};      // the defaults
    } else if (read_json_checked(path, doc, err) && doc.is_object()) {
      value = json{{"live_ok", false}, {"news_overnight", truthy(doc.value("news_overnight", json(false)))}};
    } else {
      value = night_has ? night_value : json(nullptr);
      log().error("night check: %s not loaded (%s) - keeping news_overnight %s", path.c_str(), err.c_str(),
                  value.is_object() ? (truthy(value["news_overnight"]) ? "True" : "False") : "None");
    }
    night_value = value;
    night_sig = sig;
    night_has = true;
  }
  if (!night_value.is_object()) return false;
  return (v.is_boolean() && v.get<bool>()) || truthy(night_value["news_overnight"]);
}

static json early_closes_from(const std::string &var) {
  json doc = read_json(state_config(join(var, "osa_sip_manager")), json());
  return doc.is_object() && doc.contains("early_closes") ? doc["early_closes"] : json();
}

static json holidays_from(const std::string &var) {
  json out = json::array();
  json doc = read_json(state_config(join(var, "osa_sip_manager")), json());
  if (doc.is_object() && doc.contains("holidays") && doc["holidays"].is_array())
    for (auto &d : doc["holidays"]) out.push_back(d.is_string() ? d.get<std::string>() : d.dump());
  return out;
}

static Date evening_of(double now) {
  Local l = local(now);
  return l.hour >= 20 ? l.date : l.date.add_days(-1);
}

static bool in_night(double now, const json &holidays) {
  Local l = local(now);
  if (!(l.hour >= 20 || l.hour < 4)) return false;
  Date ev = evening_of(now);
  int w = ev.weekday();
  if (!(w == 6 || w == 0 || w == 1 || w == 2 || w == 3)) return false;
  std::string morning = ev.add_days(1).iso();
  for (auto &h : holidays)
    if (h == morning) return false;
  return true;
}

std::vector<Candidate> Manager::night_due(double now) {
  if (!night_wanted(now)) return {};
  auto cached = [&](const std::string &key, double ttl, const std::function<json()> &fn) {
    auto it = night_cache.find(key);
    if (it == night_cache.end() || now - it->second.first >= ttl) {
      json v;
      try {
        v = fn();
      } catch (const std::exception &e) {
        log().warning("night check %s failed: %s", key.c_str(), e.what());
        v = false;
      }
      night_cache[key] = {now, v};
      return v;
    }
    return it->second.second;
  };
  json holidays = cached("holidays", 3600, [&] { return holidays_from(getenv_or("OSAvar", join(data, "var"))); });
  bool is_night = in_night(now, holidays.is_array() ? holidays : json::array());
  json busy = cached("open", 20, [&] {
    std::string p = join(join(join(join(data, "trading"), api), mode), "night") + "/" + evening_of(now).iso() + ".jsonl";
    return json(ledger_something_open(p));
  });
  if (is_night) {
    std::string wake = join(data, "news/hot/trader_wake");
    auto wmt = mtime(wake);
    if (!night_wake_seen) {
      night_wake_seen = true;
      night_wake_mtime = wmt;
    } else if (wmt && wmt != night_wake_mtime) {
      night_wake_mtime = wmt;
      if (now - *wmt < 600) return {{"night", "news wake", std::nullopt}};
    }
    double start = at_time(evening_of(now), "20:00");
    double step = config["night_min"].get<double>() * 60;
    double slot = start + static_cast<long long>(py_floordiv(now - start, step)) * step + config["cycle_offset_sec"].get<double>();
    if (slot <= now && (!done_night_slot || slot != *done_night_slot) &&
        now - slot <= config["late_cycle_sec"].get<double>())
      return {{"night", "night slot " + hm(slot), slot}};
  }
  double lastn = last.count("night") ? last["night"] : 0;
  if (truthy(busy) && now - lastn >= config["night_fast_sec"].get<double>())
    return {{"night", "night position held or working", std::nullopt}};
  return {};
}

std::optional<Candidate> Manager::due(double now) {
  Date day = local_day(now);
  const json &c = config;
  std::vector<std::pair<Candidate, int>> cand;
  auto add = [&](const Candidate &x) { cand.push_back({x, PRIORITY.at(x.kind)}); };
  if (schedule->active(day)) {
    for (double t : schedule->flatten_slots(day))
      if (t <= now && now < t + c["late_flatten_sec"].get<double>() && !done_flatten.count(t))
        add({"flatten", "flatten at " + hm(t), t});
    auto slot = schedule->cycle_slot(now);
    if (slot && (!done_cycle_slot || *slot != *done_cycle_slot) && now - *slot <= c["late_cycle_sec"].get<double>())
      add({"cycle", "cycle slot " + hm(*slot), *slot});
    if (new_list(now)) {
      auto nxt = schedule->next_cycle(now);
      bool recent = now - (last.count("cycle") ? last["cycle"] : 0) < c["new_list_gap_sec"].get<double>();
      bool soon = nxt && *nxt - now < c["new_list_gap_sec"].get<double>();
      if (schedule->cycle_slot(now) && !recent && !soon) add({"cycle", "new SIP list", std::nullopt});
    }
    if (settings_changed(now) && schedule->cycle_slot(now)) add({"cycle", "trade settings changed", std::nullopt});
    if (schedule->cycle_slot(now) && bus_event(now)) add({"cycle", "event bus", std::nullopt});
  }
  for (auto &x : night_due(now)) add(x);
  for (auto &w : wanted) add({w.first, w.second, std::nullopt});
  if (cand.empty() && schedule->fast_window(now)) {
    double lf = last.count("fast") ? last["fast"] : 0, lc = last.count("cycle") ? last["cycle"] : 0;
    if (now - std::max(lf, lc) >= c["fast_sec"].get<double>()) {
      auto nxt = schedule->next_cycle(now);
      if ((!nxt || *nxt - now > 10) && something_open(now)) add({"fast", "something held or working", std::nullopt});
    }
  }
  if (cand.empty()) return std::nullopt;
  std::stable_sort(cand.begin(), cand.end(), [](auto &a, auto &b) { return a.second < b.second; });
  return cand.front().first;
}

void Manager::launch(double now, const Candidate &cd) {
  std::vector<std::string> argv{wrapper(), cd.kind, "--mode", mode};
  if (api != "webull") {
    argv.push_back("--api");
    argv.push_back(api);
  }
  if (cd.kind == "flatten") argv.insert(argv.begin() + 2, "--scheduled");
  makedirs(log_dir);
  std::string out_path = join(log_dir, "osa_sip_trader_mgr_" + unit + "_" + strftime_local(now, "%Y%m%d") + ".log");
  int out = ::open(out_path.c_str(), O_WRONLY | O_CREAT | O_APPEND | O_CLOEXEC, 0666);
  if (out < 0) throw std::runtime_error(out_path + ": " + std::strerror(errno));
  bool use_worker = cd.kind == "fast" && worker_wanted();
  std::string head = "--- " + strftime_local(now, "%H:%M:%S") + " " + cd.kind + " (" + cd.reason + ")" +
                     (use_worker ? " [worker]" : "") + "\n";
  if (::write(out, head.data(), head.size()) < 0) {
  }
  ChildRun ch;
  ch.mark = cd.mark;
  ch.kind = cd.kind;
  ch.reason = cd.reason;
  ch.start = now;
  ch.out_fd = out;
  ch.out_path = out_path;
  ch.pos = static_cast<long>(lseek(out, 0, SEEK_END));
  try {
    if (use_worker) {
      FastWorker &w = fast_worker(now, out);
      w.send();
      ch.proc = w.proc;
      ch.worker = true;
    } else {
      Spawn s;
      s.argv = argv;
      s.out_fd = out;
      s.env_set = {{"OSA_NODE_GATED", "1"}};
      s.tag = "trader:" + cd.kind;
      s.keep_on_parent_death = cd.kind == "flatten";      // a stop / crash of this manager never ends a flatten (review 11/20)
      ch.proc = runner.spawn(s);
    }
  } catch (...) {
    ::close(out);
    throw;
  }
  child = ch;
  last[cd.kind] = now;
  if (cd.kind == "cycle" && cd.mark) done_cycle_slot = cd.mark;
  if (cd.kind == "flatten" && cd.mark) {
    done_flatten.insert(*cd.mark);
    // the slot is marked started on disk: a manager that restarts while this flatten still runs (it outlives a
    // crash, keep_on_parent_death) does not start a second one for the same slot (review 11/20)
    long fp = ch.proc ? ch.proc->pid : 0L;
    write_json(join(files.root, "flatten_started.json"), json{{"slot", *cd.mark}, {"start", now}, {"pid", fp}, {"proc_start", fp ? proc_start(fp) : -1LL}});
  }
  if (cd.kind == "night") {
    if (cd.mark) done_night_slot = cd.mark;
    night_cache.erase("open");
  }
  std::vector<std::pair<std::string, std::string>> keep;
  for (auto &w : wanted)
    if (w.first != cd.kind) keep.push_back(w);
  wanted = keep;
  log().info("started %s (%s), pid %ld", cd.kind.c_str(), cd.reason.c_str(), ch.proc->pid);
}

void Manager::reap(double now) {
  reap_dying(now);
  if (!child) return;
  if (child->worker) {
    reap_worker(now);
    return;
  }
  ChildRun &c = *child;
  auto rc = c.proc->poll();
  double limit = config["timeouts"].contains(c.kind) ? config["timeouts"][c.kind].get<double>() : 280;
  if (!rc && now - c.start > limit && !c.killed) {
    log().error("%s pid %ld passed its %.0fs limit: stopping it", c.kind.c_str(), c.proc->pid, limit);
    c.killed = now;
    runner.killpg(c.proc->pid, SIGTERM);
  } else if (!rc && c.killed && now - *c.killed > 15) {
    runner.killpg(c.proc->pid, SIGKILL);
  }
  if (!rc) return;
  ::close(c.out_fd);
  std::string summary = last_line(c.out_path, c.pos);
  std::string result = c.killed ? "timeout" : (*rc == 0 ? "ok" : sformat("exit %d", *rc));
  json record{{"kind", c.kind}, {"reason", c.reason}, {"start", c.start}, {"end", now},
              {"duration", py_round(now - c.start, 1)}, {"rc", *rc}, {"result", result}, {"summary", summary}};
  append_history(files.history, record);
  last_result = record;
  last_end = now;
  if (*rc == 0) log().info("%s %s in %.1fs: %s", c.kind.c_str(), result.c_str(), now - c.start, summary.c_str());
  else log().warning("%s %s in %.1fs: %s", c.kind.c_str(), result.c_str(), now - c.start, summary.c_str());
  if (c.kind == "flatten") {
    ::unlink(join(files.root, "flatten_started.json").c_str());
    // a flatten that failed or timed out: one alert, and it runs again while its window is open, at most twice more
    // (review round 3: the slot was marked done at the start, so a failed flatten never ran again and nobody knew)
    if (result != "ok" && c.mark) {
      int &tries = flatten_retries[*c.mark];
      bool again = now < *c.mark + config["late_flatten_sec"].get<double>() && tries < 2;
      if (again) {
        tries++;
        done_flatten.erase(*c.mark);
      }
      log().error("the flatten at %s ended %s: %s", hm(*c.mark).c_str(), result.c_str(), again ? "running it again" : "not run again (window over or tried 3 times)");
      alert_trouble(files, "trader " + mode + ": the flatten at " + hm(*c.mark) + " ended " + result + " (" + summary.substr(0, 120) + ")" +
                    (again ? "; running it again" : "; positions may carry overnight"), true);
    }
  }
  child.reset();
}

void Manager::reap_worker(double now) {
  ChildRun &c = *child;
  FastWorker *w = worker.get();
  std::optional<json> rep = w ? w->reply() : std::nullopt;
  double limit = config["timeouts"].contains("fast") ? config["timeouts"]["fast"].get<double>() : 120;
  int rc = 0;
  std::string result, summary;
  long wpid = c.proc->pid;
  if (!rep) {
    auto prc = c.proc->poll();
    if (!prc) {
      if (now - c.start > limit && !c.killed) {
        log().error("fast pass in worker pid %ld passed its %.0fs limit: stopping the worker", wpid, limit);
        c.killed = now;
        if (w) w->close();
        runner.killpg(wpid, SIGTERM);
      } else if (c.killed && now - *c.killed > 15) {
        runner.killpg(wpid, SIGKILL);
      }
      return;
    }
    rc = *prc;
    if (c.killed) {
      result = "timeout";
      summary = sformat("stopped after %.0fs (the next pass starts a new worker)", limit);
    } else {
      result = sformat("exit %d", rc);
      summary = sformat("the fast worker exited (%d) before answering", rc);
    }
    worker.reset();
    log().info("fast worker pid %ld gone: %s", wpid, result.c_str());
  } else {
    json r = rep->value("rc", json());
    rc = r.is_number_integer() ? r.get<int>() : 1;
    result = rc == 0 ? "ok" : sformat("exit %d", rc);
    json o = rep->value("out", json(""));
    summary = summarize(o.is_string() ? o.get<std::string>() : "");
    if (rc != 0) stop_worker("pass " + result);
  }
  ::close(c.out_fd);
  json record{{"kind", "fast"}, {"reason", c.reason}, {"start", c.start}, {"end", now},
              {"duration", py_round(now - c.start, 1)}, {"rc", rc}, {"result", result}, {"summary", summary},
              {"worker", wpid}};
  if (rep && rep->contains("cpu") && !(*rep)["cpu"].is_null()) record["cpu"] = (*rep)["cpu"];
  append_history(files.history, record);
  last_result = record;
  last_end = now;
  if (rc == 0) log().info("fast %s in %.1fs (worker): %s", result.c_str(), now - c.start, summary.c_str());
  else log().warning("fast %s in %.1fs (worker): %s", result.c_str(), now - c.start, summary.c_str());
  child.reset();
}

void Manager::read_commands() {
  for (auto &cmd : take_commands(files, false)) {
    json w = cmd.value("cmd", json());
    std::string what = w.is_string() ? w.get<std::string>() : "";
    log().info("command: %s", w.is_null() ? "None" : what.c_str());
    if (what == "stop") {
      stop_requested = true;
    } else if (what == "pause" || what == "drain") {
      paused = paused || what == "pause";
      draining = draining || what == "drain";
    } else if (what == "resume") {
      paused = draining = false;
    } else if (what == "run" && cmd.contains("kind") && cmd["kind"].is_string() &&
               PRIORITY.count(cmd["kind"].get<std::string>())) {
      wanted.push_back({cmd["kind"].get<std::string>(), "asked for by hand"});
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
  // a production candidate turned off (cores/<name>/var/managers.off): stop after the running command
  if (!getenv_or("OSA_CORE_MAIN_DATA").empty() && !stop_requested && exists(join(join(data, "var"), "managers.off"))) {
    log().warning("managers.off appeared (%s): the core is turned off - stopping after the running command", data.c_str());
    stop_requested = true;
  }
  // a candidate's core.json run_mode is a setting: when it names the other mode (virtual <-> paper), this manager ends
  // after the running command and the production manager starts the one for the new mode
  if (!getenv_or("OSA_CORE_MAIN_DATA").empty() && !stop_requested && (mode == "virtual" || mode == "paper")) {
    json m = read_json(join(data, "core.json"), json());
    std::string rm = m.is_object() ? m.value("run_mode", std::string()) : "";
    if ((rm == "virtual" || rm == "paper") && rm != mode) {
      log().warning("core.json run_mode is %s now: this %s manager stops after the running command (the %s one takes over)",
                    rm.c_str(), mode.c_str(), rm.c_str());
      stop_requested = true;
    }
  }
  try {
    config_watch.poll();
  } catch (const std::exception &e) {
    log().error("settings reload failed: %s", e.what());
  }
  reap(now);
  // a due flatten never waits for a running cycle / night run (review round 3: a cycle started at 15:54:50 could hold
  // the flatten past its window): the run is stopped (TERM, then KILL after 15 s) and the flatten starts after it
  if (child && !child->worker && child->kind != "flatten" && !child->killed) {
    Date day = local_day(now);
    if (schedule->active(day))
      for (double t : schedule->flatten_slots(day))
        // 2 min into the slot (a normal cycle ends in seconds; review round 3 recheck: a TERM in the middle of a place
        // could leave an order with no ledger line, so only a run stuck past that is stopped)
        if (t + 120 <= now && now < t + config["late_flatten_sec"].get<double>() && !done_flatten.count(t)) {
          log().warning("the flatten at %s is due: stopping the running %s (pid %ld)", hm(t).c_str(), child->kind.c_str(), child->proc->pid);
          child->killed = now;
          runner.killpg(child->proc->pid, SIGTERM);
          break;
        }
  }
  if (worker && !child && (paused || draining || stop_requested || !worker_wanted()))
    stop_worker(paused ? "paused" : draining ? "draining" : stop_requested ? "stopping" : "fast_worker is off");
  if (dev_cores && !(paused || draining || stop_requested) && now - dev_cores->last >= dev_cores->interval &&
      gate_allows(now)) {
    try {
      dev_cores->tick(now, data, runner);
    } catch (const std::exception &e) {
      log().error("dev cores: ensure failed: %s", e.what());
      dev_cores->last = now;
    }
  }
  if (!child && !stop_requested && now - last_end >= config["child_gap_sec"].get<double>()) {
    auto d = due(now);
    // paused / draining: no new cycles, but a due flatten still runs (closing what is held never waits: review 11/20)
    if (d && (paused || draining) && d->kind != "flatten") d.reset();
    if (d && gate_allows(now)) launch(now, *d);
    else if (d && d->kind == "flatten" && !flatten_alerted.count(*d->mark)) {
      flatten_alerted.insert(*d->mark);
      log().error("the %s is due but the node gate refuses it (or did not answer): not started", d->reason.c_str());
      alert_trouble(files, "trader " + mode + ": the " + d->reason + " is due but the node gate refuses it (or did not answer)", true);
    } else if (!d && !paused && !draining && flatten_ahead(now)) gate_allows(now);
  }
  // a flatten slot whose window passed without a flatten: one error line and one alert (review 11/20: it used to
  // drop silently and the positions carried overnight)
  {
    Date day = local_day(now);
    if (schedule->active(day))
      for (double t : schedule->flatten_slots(day))
        if (now >= t + config["late_flatten_sec"].get<double>() && now < t + 3600 && !done_flatten.count(t) && !flatten_missed.count(t)) {
          flatten_missed.insert(t);
          log().error("the flatten at %s did not run in its window: positions may carry overnight", hm(t).c_str());
          alert_trouble(files, "trader " + mode + ": the flatten at " + hm(t) + " did not run in its window (positions may carry overnight)", true);
        }
  }
  write_state(now);
}

int Manager::serve() {
  install_signals(false);
  signal(SIGHUP, SIG_DFL);                  // as in Python: the trader manager installs no SIGHUP handler
  log().info("OSA trader manager (%s) started, pid %d", mode.c_str(), static_cast<int>(getpid()));
  while (!(stop_requested && !child)) {
    if (term_flag) stop_requested = true;
    tick(clock.now());
    if (term_flag) stop_requested = true;
    clock.sleep(1.0);
  }
  if (child && !child->worker)
    log().warning("stopping: %s pid %ld still running, letting it finish (its own lock protects it)",
                  child->kind.c_str(), child->proc->pid);
  if (worker) {
    log().info("fast worker pid %ld: input closed (the manager is stopping)", worker->proc->pid);
    worker->close();
    worker.reset();
  }
  if (stop_requested) {
    FILE *fp = std::fopen(files.stopped.c_str(), "w");
    if (fp) {
      std::fprintf(fp, "%.0f\n", wall_now());
      std::fclose(fp);
    }
  }
  write_state(clock.now(), true);
  log().info("OSA trader manager (%s) stopped", mode.c_str());
  return 0;
}

void Manager::write_state(double now, bool stopped) {
  auto nxt = schedule->next_cycle(now);
  json last_start = json::object();
  for (auto &kv : last) last_start[kv.first] = kv.second;
  json state{{"mode", mode}, {"api", api}, {"pid", getpid()}, {"started", started}, {"now", now},
             {"paused", paused}, {"draining", draining}, {"stopped", stopped},
             {"child", child ? json{{"kind", child->kind}, {"reason", child->reason}, {"start", child->start},
                                    {"pid", child->proc->pid}}
                             : json(nullptr)},
             {"next_cycle", nxt ? json(*nxt) : json(nullptr)}, {"last", last_result}, {"last_start", last_start},
             {"gate", gate.to_json()},
             {"fast_worker", worker ? json{{"pid", worker->proc->pid}, {"day", worker->day.iso()}, {"passes", worker->sent}}
                                    : json(nullptr)}};
  write_json(files.state, state);
}

std::string describe_status(const json &state, long pid, long sup, double now) {
  std::vector<std::string> lines;
  std::string mode = state.value("mode", json("?")).is_string() ? state.value("mode", std::string("?")) : "?";
  if (!pid) {
    lines.push_back("Trader manager (" + mode + "): NOT RUNNING");
  } else {
    std::string flags = std::string(truthy(state.value("paused", json(false))) ? " PAUSED" : "") +
                        (truthy(state.value("draining", json(false))) ? " DRAINING" : "");
    lines.push_back(sformat("Trader manager (%s): running, pid %ld, since %s%s", mode.c_str(), pid,
                            strftime_local(state.value("started", now), "%m/%d %H:%M").c_str(), flags.c_str()));
  }
  json c = state.value("child", json());
  if (c.is_object() && pid)
    lines.push_back(sformat("Now:     %s (%s), pid %s, up %.0fs", c["kind"].get<std::string>().c_str(),
                            c["reason"].get<std::string>().c_str(), c["pid"].dump().c_str(), now - c["start"].get<double>()));
  else if (pid)
    lines.push_back("Now:     waiting");
  json g = state.value("gate", json::object());
  if (pid && g.is_object() && !truthy(g.value("ok", json(true))))
    lines.push_back("Gate:    NOT TRADING ON THIS NODE: " + g.value("reason", std::string()) + " (asked " +
                    (g.value("checked", json()).is_number() ? hm(g["checked"].get<double>()) : "?") + ")");
  if (state.value("next_cycle", json()).is_number() && pid)
    lines.push_back("Next:    cycle at " + hm(state["next_cycle"].get<double>()));
  json l = state.value("last", json());
  if (l.is_object())
    lines.push_back(sformat("Last:    %s %s %s in %ss: %s", l.value("kind", std::string()).c_str(),
                            hm(l.value("start", 0.0)).c_str(), l.value("result", std::string()).c_str(),
                            l.value("duration", json(0)).dump().c_str(), l.value("summary", std::string()).c_str()));
  lines.push_back(sup ? sformat("Supervisor: pid %ld", sup) : "Supervisor: not running");
  std::string out;
  for (size_t i = 0; i < lines.size(); ++i) out += (i ? "\n" : "") + lines[i];
  return out;
}

}  // namespace trader
}  // namespace osam
