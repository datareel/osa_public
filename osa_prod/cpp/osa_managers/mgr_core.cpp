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

// mgr_core.cpp - see mgr_core.h
//
// NOTICE: Rules based automation from public market data. It is not financial advice.

#include "mgr_core.h"

#include <algorithm>
#include <cctype>
#include <cerrno>
#include <cmath>
#include <cstdlib>
#include <cstring>
#include <ctime>
#include <fstream>
#include <iterator>
#include <iostream>
#include <sstream>

#include <dirent.h>
#include <fcntl.h>
#include <limits.h>
#include <pwd.h>
#include <sys/file.h>
#include <sys/prctl.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <sys/wait.h>
#include <unistd.h>

extern char **environ;

namespace osam {

volatile sig_atomic_t term_flag = 0;
volatile sig_atomic_t hup_flag = 0;

// ============================================================================================================
// Time
// ============================================================================================================
void init_tz() {
  const char *tz = std::getenv("TZ");
  if (!tz || !*tz) setenv("TZ", "America/New_York", 1);
  tzset();
}

static long days_from_civil(int y, int m, int d) {
  y -= m <= 2;
  const long era = (y >= 0 ? y : y - 399) / 400;
  const unsigned yoe = static_cast<unsigned>(y - era * 400);
  const unsigned doy = (153 * (m + (m > 2 ? -3 : 9)) + 2) / 5 + d - 1;
  const unsigned doe = yoe * 365 + yoe / 4 - yoe / 100 + doy;
  return era * 146097 + static_cast<long>(doe) - 719468;
}

static Date civil_from_days(long z) {
  z += 719468;
  const long era = (z >= 0 ? z : z - 146096) / 146097;
  const unsigned doe = static_cast<unsigned>(z - era * 146097);
  const unsigned yoe = (doe - doe / 1460 + doe / 36524 - doe / 146096) / 365;
  const long y = static_cast<long>(yoe) + era * 400;
  const unsigned doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
  const unsigned mp = (5 * doy + 2) / 153;
  const unsigned d = doy - (153 * mp + 2) / 5 + 1;
  const unsigned m = mp + (mp < 10 ? 3 : -9);
  Date out;
  out.y = static_cast<int>(y + (m <= 2));
  out.m = static_cast<int>(m);
  out.d = static_cast<int>(d);
  return out;
}

int Date::weekday() const {
  long z = days_from_civil(y, m, d);          // 1970-01-01 was a Thursday (Python weekday 3)
  long w = (z + 3) % 7;
  return static_cast<int>(w < 0 ? w + 7 : w);
}

std::string Date::iso() const {
  char buf[16];
  std::snprintf(buf, sizeof buf, "%04d-%02d-%02d", y, m, d);
  return buf;
}

Date Date::add_days(int n) const { return civil_from_days(days_from_civil(y, m, d) + n); }

std::optional<Date> Date::parse(const std::string &iso) {
  Date out;
  if (std::sscanf(iso.c_str(), "%d-%d-%d", &out.y, &out.m, &out.d) != 3) return std::nullopt;
  return out;
}

Local local(double ts) {
  // datetime.fromtimestamp: frac = round_half_even(ts fraction, 6 digits), carry into the seconds
  double fl = std::floor(ts);
  double frac = ts - fl;
  double us = std::nearbyint(frac * 1e6);     // the default rounding mode is to nearest, ties to even
  time_t sec = static_cast<time_t>(fl);
  if (us >= 1e6) {
    sec += 1;
    us -= 1e6;
  }
  struct tm tmv;
  localtime_r(&sec, &tmv);
  Local out;
  out.date.y = tmv.tm_year + 1900;
  out.date.m = tmv.tm_mon + 1;
  out.date.d = tmv.tm_mday;
  out.hour = tmv.tm_hour;
  out.minute = tmv.tm_min;
  out.second = tmv.tm_sec;
  out.usec = static_cast<int>(us);
  return out;
}

Date local_day(double ts) { return local(ts).date; }

std::pair<int, int> parse_hhmm(const std::string &hhmm) {
  int h = 0, m = 0;
  if (std::sscanf(hhmm.c_str(), "%d:%d", &h, &m) != 2) throw ConfigError("bad time " + hhmm + " (HH:MM)");
  return {h, m};
}

double at_hms(const Date &day, int h, int m, int s) {
  struct tm tmv;
  std::memset(&tmv, 0, sizeof tmv);
  tmv.tm_year = day.y - 1900;
  tmv.tm_mon = day.m - 1;
  tmv.tm_mday = day.d;
  tmv.tm_hour = h;
  tmv.tm_min = m;
  tmv.tm_sec = s;
  tmv.tm_isdst = -1;                          // Python's timetuple() of a naive datetime
  return static_cast<double>(mktime(&tmv));
}

double at_time(const Date &day, const std::string &hhmm) {
  static std::map<std::pair<std::string, std::string>, double> memo;   // a replayed day asks the same few times
  auto key = std::make_pair(day.iso(), hhmm);
  auto it = memo.find(key);
  if (it != memo.end()) return it->second;
  auto hm = parse_hhmm(hhmm);
  double t = at_hms(day, hm.first, hm.second, 0);
  if (memo.size() > 20000) memo.clear();
  memo[key] = t;
  return t;
}

std::string strftime_local(double ts, const char *fmt) {
  Local l = local(ts);
  struct tm tmv;
  std::memset(&tmv, 0, sizeof tmv);
  tmv.tm_year = l.date.y - 1900;
  tmv.tm_mon = l.date.m - 1;
  tmv.tm_mday = l.date.d;
  tmv.tm_hour = l.hour;
  tmv.tm_min = l.minute;
  tmv.tm_sec = l.second;
  tmv.tm_isdst = -1;
  char buf[128];
  size_t n = std::strftime(buf, sizeof buf, fmt, &tmv);
  return std::string(buf, n);
}

std::string hms(double ts) { return ts ? strftime_local(ts, "%H:%M:%S") : "-"; }

std::string fmt_minutes(double sec) { return sformat("%.1f min", sec / 60.0); }

double py_floordiv(double vx, double wx) {
  // CPython float_floor_div (Objects/floatobject.c: _float_div_mod)
  double mod = std::fmod(vx, wx);
  double div = (vx - mod) / wx;
  if (mod) {
    if ((wx < 0) != (mod < 0)) {
      mod += wx;
      div -= 1.0;
    }
  }
  double floordiv;
  if (div) {
    floordiv = std::floor(div);
    if (div - floordiv > 0.5) floordiv += 1.0;
  } else {
    floordiv = std::copysign(0.0, vx / wx);
  }
  return floordiv;
}

double py_round(double x, int nd) {
  if (!std::isfinite(x)) return x;
  char buf[64];
  std::snprintf(buf, sizeof buf, "%.*f", nd, x);   // glibc rounds the exact binary value, half even: Python's
  return std::strtod(buf, nullptr);
}

double wall_now() {
  struct timespec t;
  clock_gettime(CLOCK_REALTIME, &t);
  return t.tv_sec + t.tv_nsec / 1e9;
}

double RealClock::now() { return wall_now(); }
void RealClock::sleep(double sec) {
  if (sec <= 0) return;
  struct timespec t;
  t.tv_sec = static_cast<time_t>(sec);
  t.tv_nsec = static_cast<long>((sec - t.tv_sec) * 1e9);
  nanosleep(&t, nullptr);           // a signal ends it early; the loops look at their flags
}
Clock &real_clock() {
  static RealClock c;
  return c;
}

// ============================================================================================================
// Processes
// ============================================================================================================
// ------------------------------------------------------------------------------------------------------------
// The children of a manager process (see mgr_core.h: child registry, orphans)
// ------------------------------------------------------------------------------------------------------------
static std::string g_child_registry;

void set_child_registry(const std::string &path) { g_child_registry = path; }

// field 22 of /proc/<pid>/stat (the start time in clock ticks): a pid reused by another process has another one
long long proc_start(long pid) {
  std::ifstream in("/proc/" + std::to_string(pid) + "/stat");
  std::string all((std::istreambuf_iterator<char>(in)), std::istreambuf_iterator<char>());
  auto rp = all.rfind(')');
  if (rp == std::string::npos) return -1;
  std::istringstream ss(all.substr(rp + 2));
  std::string f;
  std::string state;
  ss >> state;                                   // field 3
  if (state == "Z") return -1;                   // a zombie is gone
  for (int i = 4; i <= 22; ++i) {
    if (!(ss >> f)) return -1;
    if (i == 22) return std::atoll(f.c_str());
  }
  return -1;
}

static std::vector<json> read_registry(const std::string &path) {
  std::vector<json> out;
  json doc = read_json(path, json::array());
  if (doc.is_array())
    for (auto &e : doc)
      if (e.is_object() && e.contains("pid") && e.contains("start")) out.push_back(e);
  return out;
}

void register_child(long pid, long pgid, const std::string &tag) {
  if (g_child_registry.empty() || pid <= 0) return;
  json keep = json::array();
  for (auto &e : read_registry(g_child_registry))
    if (proc_start(e["pid"].get<long>()) == e["start"].get<long long>()) keep.push_back(e);
  keep.push_back(json{{"pid", pid}, {"pgid", pgid}, {"start", proc_start(pid)}, {"tag", tag},
                      {"manager", static_cast<long>(getpid())}});
  write_json(g_child_registry, keep, -1);
}

// the live members of a recorded child's process group: processes whose group is pgid and that started no earlier
// than the recorded child (a leader killed by PR_SET_PDEATHSIG leaves its group behind: a shell's background jobs)
static std::vector<long> group_members(long pgid, long long since) {
  std::vector<long> out;
  // the group number was reused: a live process with that pid and another start time leads a new group (review round
  // 3: a later manager's cycle / flatten could be killed as an orphan)
  long long lead = proc_start(pgid);
  if (lead >= 0 && lead != since) return out;
  for (auto &name : listdir("/proc")) {
    if (name.empty() || !std::isdigit(static_cast<unsigned char>(name[0]))) continue;
    std::ifstream in("/proc/" + name + "/stat");
    std::string all((std::istreambuf_iterator<char>(in)), std::istreambuf_iterator<char>());
    auto rp = all.rfind(')');
    if (rp == std::string::npos) continue;
    std::istringstream ss(all.substr(rp + 2));
    std::vector<std::string> f(1);
    std::string x;
    while (ss >> x) f.push_back(x);              // f[1] = field 3 (state), f[3] = field 5 (pgrp), f[20] = field 22
    if (f.size() < 21 || f[1] == "Z") continue;
    if (std::atol(f[3].c_str()) == pgid && std::atoll(f[20].c_str()) >= since) out.push_back(std::atol(name.c_str()));
  }
  return out;
}

bool store_writer_tag(const std::string &tag) {
  static const std::set<std::string> writers = {"osa_ingest", "osa_news_db", "osa_news_learn_db", "osa_pattern_ingest",
                                                "osa_learn_ingest", "osa_learn_db", "osa_forecast_db"};
  std::string t = basename(tag);                 // a tag is a name, a path (argv[0]) or "kind:name"
  size_t c = t.rfind(':');
  if (c != std::string::npos) t = t.substr(c + 1);
  return writers.count(t) > 0;
}

double writer_stop_grace() {
  const char *v = getenv("OSA_MANAGER_WRITER_GRACE_SEC");
  char *end = nullptr;
  double d = v && *v ? std::strtod(v, &end) : 0;
  return end && *end == '\0' && d > 0 ? d : 120;
}

int kill_orphans(const std::string &path, double wait, const std::function<void()> &tick) {
  struct Kid { long pid, pgid; long long start; std::string tag; bool writer; };
  std::vector<Kid> live;
  for (auto &e : read_registry(path)) {
    Kid k{e["pid"].get<long>(), e.value("pgid", 0L), e["start"].get<long long>(), e.value("tag", std::string("?")), false};
    if (k.start < 0) continue;
    bool leader = proc_start(k.pid) == k.start;
    bool group = k.pgid == k.pid && !group_members(k.pgid, k.start).empty();
    if ((leader || group) && k.tag == "trader:flatten") {      // a flatten is never stopped by a manager restart (review
      log().warning("the dead manager's flatten pid %ld keeps running: it finishes on its own", k.pid);   // 11/20)
      continue;
    }
    k.writer = store_writer_tag(k.tag);
    if (leader || group) live.push_back(k);
  }
  ::unlink(path.c_str());
  if (live.empty()) return 0;
  auto signal_kid = [&](const Kid &k, int sig) {
    if (proc_start(k.pid) == k.start) ::kill(static_cast<pid_t>(k.pid), sig);
    if (k.pgid == k.pid)
      for (long m : group_members(k.pgid, k.start)) ::kill(static_cast<pid_t>(m), sig);
  };
  auto kid_alive = [&](const Kid &k) {
    return proc_start(k.pid) == k.start || (k.pgid == k.pid && !group_members(k.pgid, k.start).empty());
  };
  auto any_alive = [&](int which) {             // 0 the others, 1 the store writers, 2 any
    for (auto &k : live)
      if ((which == 2 || k.writer == (which == 1)) && kid_alive(k)) return true;
    return false;
  };
  double writer_wait = std::max(wait, writer_stop_grace());
  for (auto &k : live) {
    if (k.writer)
      log().warning("stopping the dead manager's child pid %ld (%s, a store writer: up to %.0fs to finish its commit) "
                    "and its process group", k.pid, k.tag.c_str(), writer_wait);
    else
      log().warning("stopping the dead manager's child pid %ld (%s) and its process group", k.pid, k.tag.c_str());
  }
  for (auto &k : live) signal_kid(k, SIGTERM);
  double t0 = wall_now();
  bool others_killed = false, writers_killed = false;
  while (any_alive(2)) {
    double waited = wall_now() - t0;
    if (!others_killed && waited >= wait && any_alive(0)) {
      log().warning("the dead manager's children ignored SIGTERM for %.0fs: SIGKILL", wait);
      for (auto &k : live) if (!k.writer) signal_kid(k, SIGKILL);
      others_killed = true;
    }
    if (!writers_killed && waited >= writer_wait && any_alive(1)) {
      log().warning("the dead manager's store writer(s) ignored SIGTERM for %.0fs: SIGKILL", writer_wait);
      for (auto &k : live) if (k.writer) signal_kid(k, SIGKILL);
      writers_killed = true;
    }
    // every live child SIGKILLed: up to 5 s more for them to go
    bool done = (others_killed || !any_alive(0)) && (writers_killed || !any_alive(1));
    if (done && waited >= std::max(others_killed ? wait : 0.0, writers_killed ? writer_wait : 0.0) + 5) break;
    if (tick) tick();
    real_clock().sleep(0.2);
  }
  return static_cast<int>(live.size());
}


namespace {

struct RealChild : Child {
  std::optional<int> rc;
  std::optional<int> poll() override {
    if (rc) return rc;
    int status = 0;
    pid_t r = waitpid(static_cast<pid_t>(pid), &status, WNOHANG);
    if (r == 0) return std::nullopt;
    if (r < 0) {
      rc = 0;          // not ours any more (Python: ChildProcessError -> 0)
      return rc;
    }
    rc = WIFSIGNALED(status) ? -WTERMSIG(status) : WEXITSTATUS(status);
    return rc;
  }
  int wait() override {
    while (!rc) {
      int status = 0;
      pid_t r = waitpid(static_cast<pid_t>(pid), &status, 0);
      if (r < 0 && errno == EINTR) continue;
      if (r < 0) {
        rc = 0;
        break;
      }
      rc = WIFSIGNALED(status) ? -WTERMSIG(status) : WEXITSTATUS(status);
    }
    return *rc;
  }
  ~RealChild() override {
    if (in_fd >= 0) ::close(in_fd);
    if (out_fd >= 0) ::close(out_fd);
  }
};


struct RealRunner : Runner {
  std::shared_ptr<Child> spawn(const Spawn &s) override {
    if (s.argv.empty()) throw SpawnError("empty command");
    int out = s.out_fd;
    bool close_out = false;
    if (out < 0) {
      std::string p = s.out_path.empty() ? "/dev/null" : s.out_path;
      out = ::open(p.c_str(), O_WRONLY | O_CREAT | O_APPEND | O_CLOEXEC, 0666);
      if (out < 0) throw SpawnError(p + ": " + std::strerror(errno));
      close_out = true;
    }
    int err = -1;
    if (!s.err_path.empty()) {
      err = ::open(s.err_path.c_str(), O_WRONLY | O_CREAT | O_APPEND | O_CLOEXEC, 0666);
    }
    int in_pipe[2] = {-1, -1}, out_pipe[2] = {-1, -1}, exec_pipe[2] = {-1, -1};
    if (s.pipe_stdin && pipe2(in_pipe, O_CLOEXEC) != 0) throw SpawnError(std::strerror(errno));
    if (s.pipe_stdout && pipe2(out_pipe, O_CLOEXEC) != 0) throw SpawnError(std::strerror(errno));
    if (pipe2(exec_pipe, O_CLOEXEC) != 0) throw SpawnError(std::strerror(errno));

    // the environment
    std::map<std::string, std::string> env;
    if (!s.env_clear) {
      for (char **e = environ; e && *e; ++e) {
        const char *eq = std::strchr(*e, '=');
        if (eq) env[std::string(*e, eq - *e)] = eq + 1;
      }
    }
    for (auto &k : s.env_unset) env.erase(k);
    for (auto &kv : s.env_set) env[kv.first] = kv.second;
    std::vector<std::string> envs;
    for (auto &kv : env) envs.push_back(kv.first + "=" + kv.second);
    std::vector<char *> envp, argv;
    for (auto &e : envs) envp.push_back(const_cast<char *>(e.c_str()));
    envp.push_back(nullptr);
    for (auto &a : s.argv) argv.push_back(const_cast<char *>(a.c_str()));
    argv.push_back(nullptr);

    pid_t parent = getpid();
    pid_t pid = fork();
    if (pid < 0) throw SpawnError(std::strerror(errno));
    if (pid == 0) {
      if (s.new_session) setsid();
      // the backstop for a manager that dies without stopping its children (a crash): SIGTERM when it goes
      if (!s.keep_on_parent_death) prctl(PR_SET_PDEATHSIG, SIGTERM);
      if (!s.keep_on_parent_death && getppid() != parent) _exit(1);            // it died before the prctl
      sigset_t none;
      sigemptyset(&none);
      sigprocmask(SIG_SETMASK, &none, nullptr);
      for (int sig : {SIGTERM, SIGINT, SIGHUP, SIGPIPE, SIGCHLD}) signal(sig, SIG_DFL);
      int devnull = ::open("/dev/null", O_RDWR);
      dup2(s.pipe_stdin ? in_pipe[0] : devnull, 0);
      dup2(s.pipe_stdout ? out_pipe[1] : out, 1);
      dup2(s.pipe_stdout ? (err >= 0 ? err : out) : out, 2);
      if (!s.cwd.empty() && chdir(s.cwd.c_str()) != 0) {
        int e = errno;
        (void)!write(exec_pipe[1], &e, sizeof e);
        _exit(127);
      }
      execvpe(argv[0], argv.data(), envp.data());
      int e = errno;
      (void)!write(exec_pipe[1], &e, sizeof e);
      _exit(127);
    }
    ::close(exec_pipe[1]);
    int child_errno = 0;
    ssize_t n;
    do {
      n = read(exec_pipe[0], &child_errno, sizeof child_errno);
    } while (n < 0 && errno == EINTR);
    ::close(exec_pipe[0]);
    if (close_out) ::close(out);
    if (err >= 0) ::close(err);
    if (s.pipe_stdin) ::close(in_pipe[0]);
    if (s.pipe_stdout) ::close(out_pipe[1]);
    if (n > 0) {
      int status;
      waitpid(pid, &status, 0);
      if (s.pipe_stdin) ::close(in_pipe[1]);
      if (s.pipe_stdout) ::close(out_pipe[0]);
      throw SpawnError(std::string("[Errno ") + std::to_string(child_errno) + "] " + std::strerror(child_errno) +
                       ": '" + s.argv[0] + "'");
    }
    register_child(pid, s.new_session ? pid : static_cast<long>(getpgid(pid)), s.tag.empty() ? s.argv[0] : s.tag);
    auto c = std::make_shared<RealChild>();
    c->pid = pid;
    if (s.pipe_stdin) c->in_fd = in_pipe[1];
    if (s.pipe_stdout) {
      c->out_fd = out_pipe[0];
      fcntl(c->out_fd, F_SETFL, fcntl(c->out_fd, F_GETFL) | O_NONBLOCK);
    }
    return c;
  }
  int killpg(long pid, int sig) override { return ::killpg(static_cast<pid_t>(pid), sig); }
  int kill(long pid, int sig) override { return ::kill(static_cast<pid_t>(pid), sig); }
  bool alive(long pid) override { return pid_alive(pid); }
};

}  // namespace

Runner &real_runner() {
  static RealRunner r;
  return r;
}

bool pid_alive(long pid) {
  if (pid <= 0) return false;
  if (::kill(static_cast<pid_t>(pid), 0) == 0) return true;
  return errno == EPERM;
}

// ============================================================================================================
// JSON and files
// ============================================================================================================
static void dump_py(const json &j, std::string &out) {
  if (j.is_object()) {
    out += '{';
    bool first = true;
    for (auto it = j.begin(); it != j.end(); ++it) {     // std::map order = sort_keys for ASCII keys
      if (!first) out += ", ";
      first = false;
      out += json(it.key()).dump(-1, ' ', true);
      out += ": ";
      dump_py(it.value(), out);
    }
    out += '}';
  } else if (j.is_array()) {
    out += '[';
    bool first = true;
    for (auto &v : j) {
      if (!first) out += ", ";
      first = false;
      dump_py(v, out);
    }
    out += ']';
  } else if (j.is_number_float()) {
    double v = j.get<double>();
    if (std::isnan(v)) out += "NaN";
    else if (std::isinf(v)) out += v > 0 ? "Infinity" : "-Infinity";
    else {
      std::string s = j.dump();
      // Python repr: 1e+16 -> 1e+16, 1.5e-07 -> 1.5e-07; nlohmann prints 1e+16 too. Python keeps ".0" on integral
      // values below 1e16 (nlohmann does as well).
      out += s;
    }
  } else {
    out += j.dump(-1, ' ', true);
  }
}

std::string py_dumps(const json &j) {
  std::string out;
  dump_py(j, out);
  return out;
}

std::string read_text(const std::string &path, bool *ok) {
  std::ifstream in(path, std::ios::binary);
  if (!in) {
    if (ok) *ok = false;
    return "";
  }
  std::stringstream ss;
  ss << in.rdbuf();
  if (ok) *ok = true;
  return ss.str();
}

bool read_json_checked(const std::string &path, json &out, std::string &error) {
  bool ok = false;
  std::string text = read_text(path, &ok);
  if (!ok) {
    error = std::string("[Errno ") + std::to_string(errno) + "] " + std::strerror(errno) + ": '" + path + "'";
    return false;
  }
  try {
    out = json::parse(text);
  } catch (const std::exception &e) {
    error = e.what();
    return false;
  }
  return true;
}

json read_json(const std::string &path, const json &fallback) {
  json out;
  std::string err;
  return read_json_checked(path, out, err) ? out : fallback;
}

bool write_json(const std::string &path, const json &data, int indent) {
  std::string tmp = path + "." + std::to_string(getpid()) + ".tmp";
  {
    std::ofstream o(tmp, std::ios::binary | std::ios::trunc);
    if (!o) return false;
    o << (indent >= 0 ? data.dump(indent, ' ', true) : py_dumps(data));
    if (!o) return false;
  }
  return std::rename(tmp.c_str(), path.c_str()) == 0;
}

std::vector<json> read_history(const std::string &path, size_t limit) {
  std::vector<json> out;
  std::ifstream in(path);
  std::string line;
  while (std::getline(in, line)) {
    try {
      out.push_back(json::parse(line));
    } catch (const std::exception &) {
    }
  }
  if (out.size() > limit) out.erase(out.begin(), out.end() - static_cast<long>(limit));
  return out;
}

void append_history(const std::string &path, const json &record, size_t keep) {
  {
    std::ofstream o(path, std::ios::app | std::ios::binary);
    o << py_dumps(record) << '\n';
  }
  struct stat st;
  if (stat(path.c_str(), &st) == 0 && static_cast<size_t>(st.st_size) > keep * 600) {
    auto lines = read_history(path, keep / 2);
    std::string tmp = path + ".tmp";
    {
      std::ofstream o(tmp, std::ios::trunc | std::ios::binary);
      for (auto &r : lines) o << py_dumps(r) << '\n';
    }
    std::rename(tmp.c_str(), path.c_str());
  }
}

bool exists(const std::string &path) {
  struct stat st;
  return stat(path.c_str(), &st) == 0;
}

bool is_dir(const std::string &path) {
  struct stat st;
  return stat(path.c_str(), &st) == 0 && S_ISDIR(st.st_mode);
}

bool makedirs(const std::string &path, int mode) {
  if (path.empty() || is_dir(path)) return true;
  std::string parent = dirname(path);
  if (parent != path && !parent.empty()) makedirs(parent, mode);
  return ::mkdir(path.c_str(), static_cast<mode_t>(mode)) == 0 || is_dir(path);
}

std::optional<double> mtime(const std::string &path) {
  struct stat st;
  if (stat(path.c_str(), &st) != 0) return std::nullopt;
  return st.st_mtim.tv_sec + st.st_mtim.tv_nsec / 1e9;
}

std::string stat_sig(const std::string &path) {
  struct stat st;
  if (stat(path.c_str(), &st) != 0) return "";
  long long ns = static_cast<long long>(st.st_mtim.tv_sec) * 1000000000LL + st.st_mtim.tv_nsec;
  return std::to_string(ns) + ":" + std::to_string(st.st_size) + ":" + std::to_string(st.st_ino);
}

std::string getenv_or(const char *name, const std::string &fallback) {
  const char *v = std::getenv(name);
  return v && *v ? std::string(v) : fallback;
}

std::string expanduser(const std::string &path) {
  if (path.empty() || path[0] != '~') return path;
  std::string home = getenv_or("HOME");
  if (home.empty()) {
    struct passwd *pw = getpwuid(getuid());
    if (pw) home = pw->pw_dir;
  }
  if (path.size() == 1) return home;
  if (path[1] == '/') return home + path.substr(1);
  return path;
}

std::string join(const std::string &a, const std::string &b) {
  if (!b.empty() && b[0] == '/') return b;
  if (a.empty()) return b;
  return a.back() == '/' ? a + b : a + "/" + b;
}

std::string dirname(const std::string &p) {
  auto pos = p.find_last_of('/');
  if (pos == std::string::npos) return "";
  if (pos == 0) return "/";
  return p.substr(0, pos);
}

std::string basename(const std::string &p) {
  auto pos = p.find_last_of('/');
  return pos == std::string::npos ? p : p.substr(pos + 1);
}

std::string realpath_or(const std::string &p) {
  char buf[PATH_MAX];
  return ::realpath(p.c_str(), buf) ? std::string(buf) : p;
}

std::vector<std::string> listdir(const std::string &path) {
  std::vector<std::string> out;
  DIR *d = opendir(path.c_str());
  if (!d) return out;
  while (struct dirent *e = readdir(d)) {
    std::string n = e->d_name;
    if (n != "." && n != "..") out.push_back(n);
  }
  closedir(d);
  std::sort(out.begin(), out.end());
  return out;
}

std::string short_host() {
  char buf[256] = {0};
  gethostname(buf, sizeof buf - 1);
  std::string h = buf;
  auto pos = h.find('.');
  return pos == std::string::npos ? h : h.substr(0, pos);
}

// ============================================================================================================
// State folder
// ============================================================================================================
static std::string normpath(const std::string &p) {
  bool abs = !p.empty() && p[0] == '/';
  std::vector<std::string> parts;
  std::stringstream ss(p);
  std::string part;
  while (std::getline(ss, part, '/')) {
    if (part.empty() || part == ".") continue;
    if (part == "..") {
      if (!parts.empty() && parts.back() != "..") parts.pop_back();
      else if (!abs) parts.push_back("..");
      continue;
    }
    parts.push_back(part);
  }
  std::string out = abs ? "/" : "";
  for (size_t i = 0; i < parts.size(); ++i) out += (i ? "/" : "") + parts[i];
  return out.empty() ? "." : out;
}

std::string etc_twin(const std::string &state_dir) {
  std::string n = normpath(expanduser(state_dir));
  std::vector<std::string> parts;
  {
    // Python: str.split(os.sep) keeps the leading '' of an absolute path
    size_t start = 0;
    while (true) {
      size_t pos = n.find('/', start);
      parts.push_back(n.substr(start, pos == std::string::npos ? std::string::npos : pos - start));
      if (pos == std::string::npos) break;
      start = pos + 1;
    }
  }
  for (long i = static_cast<long>(parts.size()) - 2; i >= 0; --i) {
    if (parts[i] == "var" && parts[i + 1].rfind("osa_", 0) == 0) {
      std::string out;
      std::vector<std::string> np(parts.begin(), parts.begin() + i);
      np.push_back("etc");
      np.insert(np.end(), parts.begin() + i + 1, parts.end());
      for (size_t k = 0; k < np.size(); ++k) out += (k ? "/" : "") + np[k];
      return out.empty() ? "/" : out;
    }
  }
  return "";
}

std::string pick_path(const std::string &fresh, const std::string &old) {
  if (exists(fresh)) return fresh;
  if (exists(old)) return old;
  return fresh;
}

std::string state_config(const std::string &state_dir, const char *env_var) {
  if (env_var && *env_var && !getenv_or(env_var).empty()) return expanduser(getenv_or(env_var));
  std::string old = join(state_dir, "config.json");
  std::string twin = etc_twin(state_dir);
  return twin.empty() ? old : pick_path(join(twin, "config.json"), old);
}

Files::Files(const std::string &r)
    : root(r),
      lock(join(r, "manager.lock")),
      state(join(r, "state.json")),
      history(join(r, "history.jsonl")),
      control(join(r, "control")),
      progress(join(r, "progress.json")),
      heartbeat(join(r, "heartbeat")),
      sup_lock(join(r, "supervisor.lock")),
      stopped(join(r, "stopped")) {}

void Files::create() const {
  for (auto &d : {root, control}) {
    makedirs(d);
    chmod(d.c_str(), 0700);
  }
}

void send(const Files &files, const std::string &cmd, json kw) {
  makedirs(files.control);
  kw["cmd"] = cmd;
  char name[96];
  std::snprintf(name, sizeof name, "%.6f_%d.json", wall_now(), static_cast<int>(getpid()));
  std::string tmp = join(files.control, std::string(".") + name);
  {
    std::ofstream o(tmp, std::ios::trunc);
    o << py_dumps(kw);
  }
  std::rename(tmp.c_str(), join(files.control, name).c_str());
}

std::vector<json> take_commands(const Files &files, bool only_json_suffix) {
  std::vector<json> out;
  for (auto &n : listdir(files.control)) {
    if (n.empty() || n[0] == '.') continue;
    if (only_json_suffix && (n.size() < 5 || n.substr(n.size() - 5) != ".json")) continue;
    std::string path = join(files.control, n);
    json cmd = read_json(path, json::object());
    if (!cmd.is_object()) cmd = json::object();
    ::unlink(path.c_str());
    out.push_back(cmd);
  }
  return out;
}

long lock_pid(const std::string &path) {
  // like manager.py lock_pid (a non-blocking flock attempt), with a shared lock as osa_ensure does
  int fd = ::open(path.c_str(), O_RDONLY | O_CLOEXEC);
  if (fd < 0) return 0;
  long pid = 0;
  if (flock(fd, LOCK_SH | LOCK_NB) != 0) {
    char buf[32] = {0};
    ssize_t n = read(fd, buf, sizeof buf - 1);
    if (n > 0) pid = std::strtol(buf, nullptr, 10);
    if (pid < 0) pid = 0;
  } else {
    flock(fd, LOCK_UN);
  }
  ::close(fd);
  return pid;
}

// true when path is locked only shared (gxrepl's hold of a set's writer locks across a copy or a derived
// index rebuild, docs/automation/gxrepl_install.md: manager.lock is in the var sets' writer_lock lists, or
// another process's lock_pid probe): no other manager runs, the lock is just busy for a moment
bool lock_shared_only(const std::string &path) {
  int fd = ::open(path.c_str(), O_RDONLY | O_CLOEXEC);
  if (fd < 0) return false;
  bool shared = false;
  if (flock(fd, LOCK_EX | LOCK_NB) != 0 && flock(fd, LOCK_SH | LOCK_NB) == 0) {
    shared = true;
    flock(fd, LOCK_UN);
  }
  ::close(fd);
  return shared;
}

double lock_wait_sec() {
  const char *v = getenv("OSA_MANAGER_LOCK_WAIT");
  char *end = nullptr;
  double d = v && *v ? std::strtod(v, &end) : 0;
  return end && *end == '\0' && d > 0 ? d : 60;
}

int take_lock(const std::string &path) {
  int fd = ::open(path.c_str(), O_RDWR | O_CREAT | O_CLOEXEC, 0664);
  if (fd < 0) return -1;
  double deadline = 0;
  bool told = false;
  while (flock(fd, LOCK_EX | LOCK_NB) != 0) {
    // an exclusive holder (another manager) refuses at once; shared holders only (gxrepl) are waited for
    if (flock(fd, LOCK_SH | LOCK_NB) != 0) {
      ::close(fd);
      return -1;
    }
    flock(fd, LOCK_UN);
    double now = wall_now();
    if (!deadline) deadline = now + lock_wait_sec();
    if (now >= deadline) {
      log().warning("%s is still held shared (gxrepl) after %.0fs: not taken", path.c_str(), lock_wait_sec());
      ::close(fd);
      return -1;
    }
    if (!told) {
      log().info("%s is held shared (gxrepl copy or index rebuild): waiting up to %.0fs", path.c_str(),
                 lock_wait_sec());
      told = true;
    }
    real_clock().sleep(0.2);
  }
  if (ftruncate(fd, 0) != 0) {
  }
  std::string pid = std::to_string(getpid());
  if (pwrite(fd, pid.data(), pid.size(), 0) < 0) {
  }
  return fd;
}

long sip_lock_holder(const std::string &data_dir) {
  std::string path = join(data_dir, "screeners/sip/.osa_sip.lock");
  int fd = ::open(path.c_str(), O_RDONLY | O_CLOEXEC);
  if (fd < 0) return 0;
  long out = 0;
  if (flock(fd, LOCK_SH | LOCK_NB) != 0) {
    char buf[32] = {0};
    ssize_t n = read(fd, buf, sizeof buf - 1);
    char *end = nullptr;
    long v = n > 0 ? std::strtol(buf, &end, 10) : 0;
    out = v > 0 ? v : -1;
  } else {
    flock(fd, LOCK_UN);
  }
  ::close(fd);
  return out;
}

void beat(const Files &files) {
  int fd = ::open(files.heartbeat.c_str(), O_WRONLY | O_CREAT | O_APPEND | O_CLOEXEC, 0664);
  if (fd >= 0) {
    futimens(fd, nullptr);
    ::close(fd);
  }
}

std::string disk_wait(long pid) {
  std::string root = getenv_or("OSA_PROC_ROOT", "/proc");
  std::string dir = root + "/" + std::to_string(pid) + "/task";
  std::string out;
  DIR *d = opendir(dir.c_str());
  if (!d) return out;
  while (struct dirent *e = readdir(d)) {
    if (e->d_name[0] < '0' || e->d_name[0] > '9') continue;
    std::ifstream f(dir + "/" + e->d_name + "/stat");
    std::string text((std::istreambuf_iterator<char>(f)), std::istreambuf_iterator<char>());
    size_t rp = text.rfind(')');
    if (rp == std::string::npos || rp + 2 >= text.size()) continue;
    if (text[rp + 2] == 'D') out += (out.empty() ? "" : " ") + std::string(e->d_name);
  }
  closedir(d);
  return out;
}

std::optional<double> heartbeat_age(const Files &files, double now) {
  auto t = mtime(files.heartbeat);
  if (!t) return std::nullopt;
  return now - *t;
}

// ============================================================================================================
// Log
// ============================================================================================================
Log &log() {
  static Log l;
  return l;
}

std::string sformat(const char *fmt, ...) {
  va_list ap;
  va_start(ap, fmt);
  char buf[4096];
  int n = std::vsnprintf(buf, sizeof buf, fmt, ap);
  va_end(ap);
  if (n < 0) return "";
  if (static_cast<size_t>(n) < sizeof buf) return std::string(buf, n);
  std::string big(n + 1, '\0');
  va_start(ap, fmt);
  std::vsnprintf(&big[0], big.size(), fmt, ap);
  va_end(ap);
  big.resize(n);
  return big;
}

void Log::open(const std::string &path, long max_bytes, int backups, bool console) {
  close();
  path_ = path;
  max_bytes_ = max_bytes;
  backups_ = backups;
  console_ = console;
  if (!path.empty()) {
    makedirs(dirname(path));
    fp_ = std::fopen(path.c_str(), "a");
  }
}

void Log::close() {
  if (fp_) std::fclose(fp_);
  fp_ = nullptr;
}

void Log::rotate() {
  if (!fp_ || max_bytes_ <= 0) return;
  long size = std::ftell(fp_);
  if (size < max_bytes_) return;
  std::fclose(fp_);
  for (int i = backups_ - 1; i >= 1; --i) {
    std::string a = path_ + "." + std::to_string(i), b = path_ + "." + std::to_string(i + 1);
    if (exists(a)) std::rename(a.c_str(), b.c_str());
  }
  if (backups_ > 0) std::rename(path_.c_str(), (path_ + ".1").c_str());
  fp_ = std::fopen(path_.c_str(), "a");
}

void Log::line(const char *level, const std::string &msg) {
  double t = clock ? clock->now() : wall_now();
  std::string text = sformat("%s %-7s %s", strftime_local(t, "%Y-%m-%d %H:%M:%S").c_str(), level, msg.c_str());
  if (capture) captured.push_back(text);
  if (fp_) {
    std::fprintf(fp_, "%s\n", text.c_str());
    std::fflush(fp_);
    rotate();
  }
  if (console_) std::fprintf(stderr, "%s\n", text.c_str());
}

void Log::vlog(const char *level, const char *fmt, va_list ap) {
  char buf[4096];
  std::vsnprintf(buf, sizeof buf, fmt, ap);
  line(level, buf);
}

void Log::info(const char *fmt, ...) {
  va_list ap;
  va_start(ap, fmt);
  vlog("INFO", fmt, ap);
  va_end(ap);
}
void Log::warning(const char *fmt, ...) {
  va_list ap;
  va_start(ap, fmt);
  vlog("WARNING", fmt, ap);
  va_end(ap);
}
void Log::error(const char *fmt, ...) {
  va_list ap;
  va_start(ap, fmt);
  vlog("ERROR", fmt, ap);
  va_end(ap);
}

// ============================================================================================================
// Node gate
// ============================================================================================================
json Gate::to_json() const {
  return json{{"ok", ok}, {"reason", reason}, {"checked", checked ? json(*checked) : json(nullptr)}};
}

Gate Gate::from_json(const json &j) {
  Gate g;
  if (!j.is_object()) return g;
  g.ok = truthy(j.value("ok", json(true)));
  if (j.contains("reason") && j["reason"].is_string()) g.reason = j["reason"].get<std::string>();
  if (j.contains("checked") && j["checked"].is_number()) g.checked = j["checked"].get<double>();
  return g;
}

std::vector<std::string> gate_command(const std::string &gate, const std::string &repo) {
  if (gate == "auto") {
    std::string g = join(repo, "automate/drtrade_node_gate.sh");
    if (exists(g)) return {g};
    // a DRCM node without its gate script (a partial checkout): the missing script is still asked, so the gate fails
    // closed ("no answer") instead of "no node gate" (review round 3)
    if (exists("/etc/drcm/my_cluster_conf/my_cluster_info.sh")) return {g};
    return {};
  }
  if (gate.empty()) return {};
  return {gate};
}

int run_gate(const std::vector<std::string> &argv, double timeout) {
  Spawn s;
  s.argv = argv;
  s.new_session = false;
  auto child = real_runner().spawn(s);           // throws SpawnError: "no answer"
  double deadline = wall_now() + timeout;
  while (true) {
    auto rc = child->poll();
    if (rc) return *rc;
    if (wall_now() >= deadline) {
      ::kill(static_cast<pid_t>(child->pid), SIGKILL);
      child->wait();
      std::string cmd = "[";
      for (size_t i = 0; i < argv.size(); ++i) cmd += (i ? ", '" : "'") + argv[i] + "'";
      cmd += "]";
      throw std::runtime_error(sformat("Command '%s' timed out after %g seconds", cmd.c_str(), timeout));
    }
    real_clock().sleep(0.05);
  }
}

Gate ask_gate(const Gate &last, double now, const std::vector<std::string> &argv, const GateRunner &runner,
              double check_sec, const std::string &job) {
  if (last.checked && now - *last.checked < check_sec) return last;
  Gate g;
  if (argv.empty()) {
    g.ok = true;
    g.reason = "no node gate";
  } else {
    try {
      std::vector<std::string> a = argv;
      a.push_back(job);
      int rc = runner(a);
      g.ok = rc == 0;
      g.reason = g.ok ? "allowed" : sformat("refused (exit %d): see the node gate log", rc);
    } catch (const std::exception &e) {
      g.ok = false;
      g.reason = std::string("no answer: ") + e.what();
    }
  }
  if (g.ok != last.ok || !last.checked) {
    if (g.ok) log().info("node gate: %s", g.reason.c_str());
    else log().warning("node gate: %s", g.reason.c_str());
  }
  g.checked = now;
  return g;
}

// ============================================================================================================
// Hot reload
// ============================================================================================================
json flat(const json &cfg) {
  json out = json::object();
  if (!cfg.is_object()) return out;
  for (auto it = cfg.begin(); it != cfg.end(); ++it)
    if (it.key().empty() || it.key()[0] != '_') out[it.key()] = it.value();
  return out;
}

static json diff_values(const json &a, const json &b) {
  json out = json::object();
  std::set<std::string> keys;
  for (auto it = a.begin(); it != a.end(); ++it) keys.insert(it.key());
  for (auto it = b.begin(); it != b.end(); ++it) keys.insert(it.key());
  for (auto &k : keys) {
    json x = a.contains(k) ? a[k] : json("(default)");
    json y = b.contains(k) ? b[k] : json("(default)");
    if (py_dumps(x) != py_dumps(y)) out[k] = json::array({x, y});
  }
  return out;
}

static std::string sha16(const std::string &path) {
  // the Python record has a sha256 prefix; without a crypto library here the C++ manager records the
  // content's FNV-1a hash (the field is informational: the hot reload checks compare the values, not it)
  bool ok = false;
  std::string text = read_text(path, &ok);
  if (!ok) return "";
  unsigned long long h = 1469598103934665603ULL;
  for (unsigned char c : text) {
    h ^= c;
    h *= 1099511628211ULL;
  }
  char buf[20];
  std::snprintf(buf, sizeof buf, "%016llx", h);
  return buf;
}

static std::string slug(const std::string &text) {
  std::string out;
  bool under = false;
  for (char c : text) {
    bool okc = std::isalnum(static_cast<unsigned char>(c)) || c == '_' || c == '.' || c == '-';
    if (okc) {
      out += c;
      under = false;
    } else if (!under) {
      out += '_';
      under = true;
    }
  }
  while (!out.empty() && out.front() == '_') out.erase(out.begin());
  while (!out.empty() && out.back() == '_') out.pop_back();
  if (out.size() > 120) out.resize(120);
  return out.empty() ? "x" : out;
}

void write_reload_record(const std::string &data_dir, const json &record) {
  std::string d = join(data_dir, "var/hot_reload");
  if (!makedirs(d)) return;
  {
    std::ofstream o(join(d, "loads.jsonl"), std::ios::app);
    o << py_dumps(record) << '\n';
  }
  std::string sd = join(d, "state");
  makedirs(sd);
  write_json(join(sd, slug(record.value("process", "") + "__" + record.value("file", "")) + ".json"), record, -1);
}

static json make_record(const std::string &source, const std::string &path, const std::string &process, bool ok,
                        const json &values, const json &changed, const std::string &error, bool start) {
  double now = wall_now();
  return json{{"ts", py_round(now, 3)},
              {"at", strftime_local(now, "%Y-%m-%d %H:%M:%S")},
              {"pid", getpid()},
              {"process", process},
              {"source", source},
              {"file", realpath_or(path)},
              {"sha", sha16(path)},
              {"ok", ok},
              {"start", start},
              {"changed", changed.is_null() ? json::object() : changed},
              {"error", error},
              {"values", values.is_null() ? json::object() : values}};
}

void Watcher::init(const json &current) {
  path = path_fn();
  sig = stat_sig(path);
  values = flat(current);
  if (write_records)
    write_reload_record(data_dir, make_record(source, path, process, true, values, json::object(), "", true));
}

bool Watcher::poll() {
  std::string p = path_fn();
  std::string s = stat_sig(p);
  if (p == path && s == sig) return false;
  if (!s.empty() && s == bad_sig) return false;
  json fresh;
  try {
    fresh = load(p);
  } catch (const std::exception &e) {
    bad_sig = s;
    log().error("settings NOT reloaded (%s, %s): %s - the last good configuration stays", source.c_str(), p.c_str(),
                e.what());
    if (write_records)
      write_reload_record(data_dir,
                          make_record(source, p, process, false, values, json::object(),
                                      std::string(e.what()).substr(0, 500), false));
    return false;
  }
  json vals = flat(fresh);
  json changed = diff_values(values, vals);
  apply(fresh);
  path = p;
  sig = s;
  bad_sig.clear();
  values = vals;
  std::string desc;
  int n = 0;
  for (auto it = changed.begin(); it != changed.end(); ++it) {
    if (n++ >= 12) break;
    desc += (desc.empty() ? "" : "; ") + it.key() + " " + py_dumps(it.value()[0]) + " -> " + py_dumps(it.value()[1]);
  }
  log().warning("settings reloaded (%s, %s) by %s pid %d: %s", source.c_str(), p.c_str(), process.c_str(),
                static_cast<int>(getpid()), desc.empty() ? "no value changed" : desc.c_str());
  if (write_records) write_reload_record(data_dir, make_record(source, p, process, true, vals, changed, "", false));
  return true;
}

std::string FlagWatcher::poll() {
  bool now = exists(path);
  if (now == there) return "";
  there = now;
  return now ? "appeared" : "gone";
}

// ============================================================================================================
// Config helpers
// ============================================================================================================
double num(const json &j, const char *key) {
  auto it = j.find(key);
  if (it == j.end() || it->is_null()) throw ConfigError(std::string("setting ") + key + " is missing");
  if (it->is_boolean()) return it->get<bool>() ? 1.0 : 0.0;
  if (!it->is_number()) throw ConfigError(std::string("setting ") + key + " must be a number");
  return it->get<double>();
}

std::string str(const json &j, const char *key) {
  auto it = j.find(key);
  if (it == j.end() || it->is_null()) return "";
  if (it->is_string()) return it->get<std::string>();
  return it->dump();
}

bool truthy(const json &v) {
  if (v.is_null()) return false;
  if (v.is_boolean()) return v.get<bool>();
  if (v.is_number()) return v.get<double>() != 0;
  if (v.is_string()) return !v.get<std::string>().empty();
  if (v.is_array() || v.is_object()) return !v.empty();
  return true;
}

// ============================================================================================================
// Supervisor, daemon, command line
// ============================================================================================================
std::string data_dir_from_env() { return getenv_or("OSA_DATA", expanduser("~/osa_data")); }
std::string var_dir_from_env() { return getenv_or("OSAvar", join(data_dir_from_env(), "var")); }
std::string log_dir_from_env() { return getenv_or("OSAlogs", join(data_dir_from_env(), "logs")); }

void setup_logging(const std::string &path, bool foreground, long max_bytes) {
  log().open(path, max_bytes, 5, foreground);
}

extern "C" void osam_on_term(int) { term_flag = 1; }
extern "C" void osam_on_hup(int) { hup_flag = 1; }

void install_signals(bool hup_reload) {
  struct sigaction sa;
  std::memset(&sa, 0, sizeof sa);
  sa.sa_handler = osam_on_term;
  sigaction(SIGTERM, &sa, nullptr);
  sigaction(SIGINT, &sa, nullptr);
  struct sigaction sh;
  std::memset(&sh, 0, sizeof sh);
  sh.sa_handler = hup_reload ? osam_on_hup : SIG_IGN;
  sigaction(SIGHUP, &sh, nullptr);
  signal(SIGPIPE, SIG_IGN);
}

bool daemonize() {
  pid_t p = fork();
  if (p > 0) return false;
  setsid();
  if (fork() > 0) _exit(0);
  int devnull = ::open("/dev/null", O_RDWR);
  for (int fd = 0; fd < 3; ++fd) dup2(devnull, fd);
  if (chdir(expanduser("~").c_str()) != 0) {
  }
  return true;
}

// ------------------------------------------------------------------------------------------------------------
// osa_prod has no Python fallback (11/19/2026: "All prod is on CPP", "there is no python fall back"): a hung or
// crash-looping C++ manager is restarted in C++ and an alert goes out (alert_trouble below). The fallback code was
// removed 11/20/2026.
// ------------------------------------------------------------------------------------------------------------

void check_config_types(const json &defaults, const json &config, const std::string &where) {
  if (!defaults.is_object() || !config.is_object()) return;
  for (auto it = defaults.begin(); it != defaults.end(); ++it) {
    if (!config.contains(it.key())) continue;
    const json &d = it.value(), &v = config[it.key()];
    std::string name = where.empty() ? it.key() : where + "." + it.key();
    bool bad = (d.is_number() && !v.is_number()) || (d.is_boolean() && !v.is_boolean()) || (d.is_array() && !v.is_array()) ||
               (d.is_object() && !v.is_object());
    if (bad) throw ConfigError("setting " + name + " must be " + (d.is_number() ? "a number" : d.is_boolean() ? "true or false" :
                                                                 d.is_array() ? "a list" : "an object") + ", not " + v.dump());
    if (d.is_object()) check_config_types(d, v, name);
  }
}

std::string prod_repo_dir() {
  std::string r = getenv_or("OSA_REPO");
  if (!r.empty()) return r;
  char buf[4096];
  ssize_t n = ::readlink("/proc/self/exe", buf, sizeof buf - 1);
  if (n <= 0) return expanduser("~/git/osa_prod");
  buf[n] = 0;
  return dirname(dirname(dirname(std::string(buf))));
}

// one alert (mail + short text + phone push, automate/osa_alert_mail.sh / osa_alert_push.sh) when a manager was hung
// or crashed twice within 10 minutes; at most one per manager every 30 minutes (<root>/cpp_alert.json)
void alert_trouble(const Files &files, const std::string &reason, bool always, const std::string &quiet_file) {
  std::string path = join(files.root, quiet_file);
  double now = wall_now();
  json last = read_json(path, json::object());
  if (!always && last.is_object() && last.value("at", 0.0) > now - 1800) return;
  std::string repo = getenv_or("OSA_REPO", expanduser("~/git/osa_prod"));
  std::string host = short_host();
  std::string subject = "OSA PROD manager trouble on " + host;
  std::string body = reason + "\n\nState folder: " + files.root + "\nosa_prod has no Python fallback: a hung or crashed manager is "
                     "restarted in C++." + (always ? "\n" : " This is the only alert of this kind for the next 30 minutes.\n");
  std::string shortt = subject + ": " + reason.substr(0, 90);
  auto q = [](const std::string &x) { std::string o = "'"; for(char c : x) { if(c == '\'') o += "'\\''"; else o += c; } return o + "'"; };
  std::string mail = getenv_or("OSA_ALERT_MAIL_CMD", repo + "/automate/osa_alert_mail.sh");
  std::string push = getenv_or("OSA_ALERT_PUSH_CMD", repo + "/automate/osa_alert_push.sh");
  std::string cmd = "( printf %s " + q(body) + " | timeout 120 " + q(mail) + " " + q(subject) + "; printf %s " + q(shortt) + " | timeout 120 " + q(mail) +
                    " --sms; printf %s " + q(shortt) + " | timeout 120 " + q(push) + " ) > /dev/null 2>&1 &";
  int rc = std::system(cmd.c_str());
  (void)rc;
  // an always alert (a flatten problem) does not start the 30 min quiet time of the hang / crash alerts (recheck 11/20)
  if (!always) write_json(path, json{{"at", py_round(now, 1)}, {"local", strftime_local(now, "%Y-%m-%dT%H:%M:%S")}, {"reason", reason}});
  log().error("ALERT sent: %s", reason.c_str());
}

static double env_num(const char *name, double fallback) {
  std::string v = getenv_or(name);
  if (v.empty()) return fallback;
  char *end = nullptr;
  double d = std::strtod(v.c_str(), &end);
  return end && *end == '\0' && d > 0 ? d : fallback;
}

int lock_busy_exit(const std::string &path) {
  if (!lock_shared_only(path)) return 1;
  log().warning("(%s is held shared by gxrepl, not by a manager: exit %d, not a bad exit)", path.c_str(),
                kLockBusyExit);
  return kLockBusyExit;
}

int record_bad_exit(const Files &files, const std::string &how) {
  std::string path = join(files.root, "cpp_exits.jsonl");
  double now = wall_now(), window = 60 * env_num("OSA_MANAGER_BAD_EXIT_MIN", 10);
  json rec{{"t", py_round(now, 1)}, {"how", how}, {"local", strftime_local(now, "%Y-%m-%dT%H:%M:%S")}};
  append_history(path, rec, 200);
  int n = 0;
  for (auto &h : read_history(path, 200))
    if (h.is_object() && h.value("t", 0.0) > now - window) ++n;
  return n;
}

bool kill_hung(long pid, const Files &files, double wait) {
  for (int sig : {SIGTERM, SIGKILL}) {
    if (::kill(static_cast<pid_t>(pid), sig) != 0) break;
    double deadline = wall_now() + wait;
    while (wall_now() < deadline && lock_pid(files.lock)) real_clock().sleep(0.2);
    if (!lock_pid(files.lock)) return true;
  }
  return !lock_pid(files.lock);
}

static double env_sec(const char *name, double fallback) {
  const char *v = getenv(name);
  char *end = nullptr;
  double d = v && *v ? std::strtod(v, &end) : 0;
  return end && *end == '\0' && d > 0 ? d : fallback;
}

bool on_backup_node() {
  std::string role = getenv_or("OSA_NODE_ROLE");
  if (role == "backup") return true;
  if (role == "primary") return false;
  std::string info = getenv_or("DRTRADE_CLUSTER_INFO");
  if (info.empty()) info = "/etc/drcm/my_cluster_conf/my_cluster_info.sh";
  if (access(info.c_str(), R_OK) != 0) return false;   // not a DRCM node (or unreadable: the node gate refuses then)
  // the file is a bash include (it sources a per-host override): read it as the node gate does
  std::string cmd = "bash -c '. \"$0\" > /dev/null 2>&1; printf %s \"$BACKUP_FILESYSTEMS_HOST\"' '" + info + "' 2> /dev/null";
  std::string backup;
  if (FILE *p = popen(cmd.c_str(), "r")) {
    char buf[256];
    while (fgets(buf, sizeof buf, p)) backup += buf;
    pclose(p);
  }
  backup.erase(std::remove_if(backup.begin(), backup.end(), [](char c) { return isspace(static_cast<unsigned char>(c)); }),
               backup.end());
  if (backup.empty()) return false;
  char hn[256] = {0};
  if (gethostname(hn, sizeof hn - 1) != 0) return false;
  std::string host = hn;
  auto shortname = [](const std::string &x) { return x.substr(0, x.find('.')); };
  return shortname(host) == shortname(backup);
}

// The guard runs its commands like run_gate, with OSA_GATE_ASKER=backup_guard in their environment (the real gate
// ignores it; the tests count the guard's calls by it). The exit code, or throws when there is no answer.
static int run_guard_cmd(const std::vector<std::string> &argv, double timeout) {
  Spawn s;
  s.argv = argv;
  s.new_session = false;
  s.env_set["OSA_GATE_ASKER"] = "backup_guard";
  auto child = real_runner().spawn(s);
  double deadline = wall_now() + timeout;
  while (true) {
    auto rc = child->poll();
    if (rc) return *rc;
    if (wall_now() >= deadline) {
      ::kill(static_cast<pid_t>(child->pid), SIGKILL);
      child->wait();
      throw std::runtime_error(sformat("%s timed out after %g seconds", argv[0].c_str(), timeout));
    }
    real_clock().sleep(0.05);
  }
}

static std::string cluster_info_path() {
  std::string info = getenv_or("DRTRADE_CLUSTER_INFO");
  return info.empty() ? std::string("/etc/drcm/my_cluster_conf/my_cluster_info.sh") : info;
}

// The guard's gate call: 0 = yes, else the exit code; -1 = no answer (time out, cannot start)
static int backup_gate(const BackupGuard &g, std::string &why) {
  std::vector<std::string> a = g.argv;
  a.push_back(g.job);
  try {
    int rc = run_guard_cmd(a, env_sec("OSA_BACKUP_GATE_TIMEOUT", 60));
    why = rc == 0 ? "allowed" : sformat("refused (exit %d): see the node gate log", rc);
    return rc;
  } catch (const std::exception &e) {
    why = std::string("no answer: ") + e.what();
    return -1;
  }
}

// May a manager start on the backup? The gate's yes starts it, its refusal never does (it refuses only when DRCM has
// not failed over, or the primary still answers ssh: the primary is known alive). A gate with no answer (on a real
// failover its own steps wait for the dead primary: cm_stat, fs_has_failedover's pings, the ssh probe) falls back to
// two bounded checks of the same evidence: DRCM's local state (it installed the failover crontab,
// OSA_BACKUP_FAILOVER_FILE, default /etc/cron.d/osa_oca_failover) AND the primary not answering ssh within
// OSA_BACKUP_PROBE_TIMEOUT (25 s; the probe is the gate's: timeout 20 ssh ... -o ConnectTimeout=10 the primary's
// PRIMARY_FILESYSTEMS_IP, or OSA_BACKUP_PRIMARY_PROBE in the tests). Both: start. Otherwise: not.
static bool backup_start_allowed(const BackupGuard &g, std::string &why) {
  int rc = backup_gate(g, why);
  if (rc == 0) return true;
  if (rc > 0) return false;
  std::string ff = getenv_or("OSA_BACKUP_FAILOVER_FILE");
  if (ff.empty()) ff = "/etc/cron.d/osa_oca_failover";
  if (!exists(ff)) {
    why += "; DRCM has not failed over (no " + ff + ")";
    return false;
  }
  std::string probe = getenv_or("OSA_BACKUP_PRIMARY_PROBE");
  if (probe.empty())
    probe = ". \"$0\" > /dev/null 2>&1; [ -n \"${PRIMARY_FILESYSTEMS_IP}\" ] || exit 0; "
            "timeout 20 ${SSH:-ssh} ${DRCM_SSH_OPTS} -n -o BatchMode=yes -o ConnectTimeout=10 "
            "\"${PRIMARY_FILESYSTEMS_IP}\" true > /dev/null 2>&1";
  int prc = -1;
  try {
    prc = run_guard_cmd({"bash", "-c", probe, cluster_info_path()}, env_sec("OSA_BACKUP_PROBE_TIMEOUT", 25));
  } catch (const std::exception &) {
    prc = -1;                           // the probe itself hung: the primary did not answer
  }
  if (prc == 0) {
    why += "; the primary still answers ssh";
    return false;
  }
  why += "; DRCM failed over (" + ff + ") and the primary does not answer ssh: starting";
  return true;
}

int supervise(ManagerSpec &spec, bool foreground) {
  const Files &files = spec.files;
  files.create();
  int sup_fd = take_lock(files.sup_lock);
  if (sup_fd < 0) {
    log().error("another %s supervisor is running", spec.name.c_str());
    return 1;
  }
  term_flag = 0;
  install_signals(false);
  log().info("OSA %s supervisor started, pid %d", spec.name.c_str(), static_cast<int>(getpid()));
  pid_t child = 0;
  long watched = 0;
  double since = 0;
  bool killed = false;
  double backoff = 0, next_spawn = 0;
  std::optional<double> term_sent;
  std::string last_how;
  ::unlink(files.stopped.c_str());
  bool guard = !spec.backup.argv.empty() && on_backup_node();
  // the start / ensure that launched this supervisor has just asked the gate (backup_start_allowed): the first
  // guard call comes one check period later, so a gate with no answer (up to OSA_BACKUP_GATE_TIMEOUT) does not
  // hold back the manager's first spawn past the parent's 5 s wait ("did not start" while it was starting)
  double next_gate = guard ? wall_now() + env_sec("OSA_BACKUP_GATE_CHECK_SEC", 60) : 0;
  std::optional<double> refused_since;
  // 11/23/2026: a manager that waits on the disk (a thread in state D) or a supervisor that itself did not get to
  // run for 5 s (the filesystem stalled for both) is not hung: it gets up to OSA_MANAGER_DISK_GRACE_SEC (600) more
  // before the kill (killing it does not help: the new one waits on the same disk, and SIGKILL waits for the I/O)
  double last_disk = 0;
  bool disk_logged = false;
  if (guard) log().info("backup node guard on (DRCM backup): the node gate is asked every %.0fs",
                        env_sec("OSA_BACKUP_GATE_CHECK_SEC", 60));
  while (true) {
    if (child) {
      int status = 0;
      pid_t r = waitpid(child, &status, WNOHANG);
      if (r < 0) r = child, status = 0;
      if (r) {
        std::string how = WIFSIGNALED(status) ? sformat("signal %d", WTERMSIG(status))
                                              : sformat("exit %d", WEXITSTATUS(status));
        log().info("manager pid %d ended (%s)", static_cast<int>(child), how.c_str());
        last_how = how;
        child = 0;
      }
    }
    double now = wall_now();
    if (guard && !term_flag && now >= next_gate) {
      std::string why;
      int rc = backup_gate(spec.backup, why);
      next_gate = wall_now() + env_sec("OSA_BACKUP_GATE_CHECK_SEC", 60);
      if (rc == 0) {
        if (refused_since) log().info("backup node gate: %s again", why.c_str());
        refused_since.reset();
      } else if (rc > 0) {
        if (!refused_since) {
          refused_since = now;
          log().warning("backup node gate: %s; the %s stops in %.0fs unless it allows again", why.c_str(),
                        spec.name.c_str(), env_sec("OSA_BACKUP_REFUSED_STOP_SEC", 180));
        } else if (now - *refused_since >= env_sec("OSA_BACKUP_REFUSED_STOP_SEC", 180)) {
          log().error("backup node gate: refused for %.0fs on the DRCM backup (the primary is back): stopping the %s "
                      "and its supervisor, so this node holds no manager lock or store open (gxrepl copies resume)",
                      now - *refused_since, spec.name.c_str());
          term_flag = 1;                    // the normal stop below: SIGTERM, the manager stops its children
        }
      } else {
        log().warning("backup node gate: %s (not counted)", why.c_str());
      }
    }
    long pid = lock_pid(files.lock);
    if (term_flag) {
      if (!pid && !child) break;
      std::set<long> targets;
      if (pid) targets.insert(pid);
      if (child) targets.insert(child);
      if (!term_sent) {
        log().info("supervisor stopping: stopping the manager pid %ld", pid ? pid : static_cast<long>(child));
        for (long t : targets) ::kill(static_cast<pid_t>(t), SIGTERM);
        term_sent = now;
      } else if (now - *term_sent > 60) {
        for (long t : targets) ::kill(static_cast<pid_t>(t), SIGKILL);
      }
      real_clock().sleep(0.2);
      continue;
    }
    if (pid) {
      if (watched != pid) {
        if (!child) log().info("watching the running %s pid %ld", spec.name.c_str(), pid);
        watched = pid;
        since = now;
      }
      auto age = heartbeat_age(files, now);
      double hang = spec.hang_sec();
      if (age && *age > hang / 2) {
        std::string dw = disk_wait(pid);
        if (!dw.empty()) last_disk = now;
      }
      double disk_grace = env_sec("OSA_MANAGER_DISK_GRACE_SEC", 600);
      bool disk = age && *age > hang && now - since > hang && now - last_disk < 15 && *age <= hang + disk_grace;
      if (disk && !disk_logged) {
        log().warning("manager pid %ld: no heartbeat for %.0fs, but it waits on the disk (a thread in state D, or this "
                      "supervisor was held up too): not killed, up to %.0fs more", pid, *age, disk_grace);
        disk_logged = true;
      } else if (disk_logged && age && *age < hang) {
        log().info("manager pid %ld: the heartbeat is back after the disk wait", pid);
        disk_logged = false;
      }
      if (!disk && age && *age > hang && now - since > hang) {
        disk_logged = false;
        log().error("manager pid %ld is hung (no heartbeat for %.0fs): killing and restarting it", pid, *age);
        killed = true;
        kill_hung(pid, files);
        kill_orphans(children_registry(files), 30, [&] { beat(files); });   // its children too, before a new manager starts
        record_bad_exit(files, "hung");
        alert_trouble(files, sformat("the C++ %s was hung (no heartbeat for %.0fs): killed and restarted", spec.name.c_str(), *age));
        beat(files);       // the supervisor is restarting it: cron ensure must not take that for a second hang (review round 3)
        continue;
      }
    } else if (watched && !child) {
      if (exists(files.stopped) && !killed) {
        log().info("the manager stopped on request; the supervisor exits");
        break;
      }
      double lived = now - since;
      // the dead manager's children (a crash leaves osa_ingest, a SIP run, a trader command ... running, holding
      // their locks): stopped before a new manager starts their twins. A manager that stopped on request stopped
      // its own (the registry then names no live process).
      if (!exists(files.stopped) || killed) kill_orphans(children_registry(files), 30, [&] { beat(files); });
      bool lock_busy = last_how == sformat("exit %d", kLockBusyExit);
      if (lock_busy)
        log().warning("the %s did not get %s (held shared by gxrepl): not a bad exit, trying again",
                      spec.name.c_str(), files.lock.c_str());
      if (!killed && !lock_busy) {
        int n = record_bad_exit(files, last_how.empty() ? "gone" : last_how);
        if (n >= 2)
          alert_trouble(files, sformat("the C++ %s exited %d times in %.0f min (last: %s): restarting it", spec.name.c_str(), n,
                                       env_num("OSA_MANAGER_BAD_EXIT_MIN", 10), last_how.empty() ? "gone" : last_how.c_str()));
      }
      last_how.clear();
      backoff = (lived > 120 || backoff == 0) ? 2.0 : std::min(backoff * 2, 60.0);
      log().warning("manager pid %ld is gone after %s (%s); restarting it in %.0fs", watched,
                    fmt_minutes(lived).c_str(), killed ? "killed as hung" : "crashed or killed", backoff);
      watched = 0;
      killed = false;
      next_spawn = now + backoff;
    }
    if (!pid && !child && !watched && now >= next_spawn) {
      ::unlink(files.stopped.c_str());
      pid_t p = fork();
      if (p == 0) {
        for (int sig : {SIGTERM, SIGINT, SIGHUP}) signal(sig, SIG_DFL);
        ::close(sup_fd);
        term_flag = 0;
        set_child_registry(children_registry(files));
        setup_logging(spec.log_file, foreground);
        int code = 1;
        try {
          code = spec.run_manager();
        } catch (const std::exception &e) {
          log().error("the %s failed: %s", spec.name.c_str(), e.what());
          code = 1;
        }
        log().close();
        _exit(code);
      }
      if (p > 0) {
        child = p;
        watched = p;
        since = now;
        beat(files);       // a fresh heartbeat for the new manager's start (lock wait, settings) (review round 3)
        log().info("started the %s, pid %d", spec.name.c_str(), static_cast<int>(p));
      }
    }
    double slept = wall_now();
    real_clock().sleep(1.0);
    if (wall_now() - slept > 5) last_disk = wall_now();        // a 1 s sleep took 5 s or more: the box stalled
  }
  log().info("OSA %s supervisor stopped", spec.name.c_str());
  ::close(sup_fd);
  return 0;
}

int ensure_or_start(ManagerSpec &spec, const std::string &cmd, double hang, double grace, bool foreground,
                    const std::string &label) {
  const Files &files = spec.files;
  long sup = lock_pid(files.sup_lock);
  long pid = lock_pid(files.lock);
  auto age = heartbeat_age(files, wall_now());
  bool stale = age && *age > hang;
  if (cmd == "ensure" && ((sup && stale && *age > hang + grace) || (!sup && pid && stale))) {
    setup_logging(spec.log_file, false);
    log().error("process check: no manager heartbeat for %.0fs (supervisor %s, manager %s); restarting", *age,
                sup ? std::to_string(sup).c_str() : "-", pid ? std::to_string(pid).c_str() : "-");
    std::printf("The %s is hung (no heartbeat for %.0fs) - restarting it\n", label.c_str(), *age);
    if (sup) ::kill(static_cast<pid_t>(sup), SIGKILL);
    if (pid && !kill_hung(pid, files)) {
      std::printf("ERROR - could not stop the hung %s (pid %ld)\n", label.c_str(), pid);
      return 1;
    }
    kill_orphans(children_registry(files), 30, [&] { beat(files); });
    record_bad_exit(files, "hung (ensure)");
    alert_trouble(files, sformat("process check: the C++ %s had no heartbeat for %.0fs: restarted", label.c_str(), *age));
    log().close();
    sup = pid = 0;
  }
  if (sup) {
    if (cmd == "start")
      std::printf("The %s is already running (supervisor %ld, manager %s)\n", label.c_str(), sup,
                  pid ? std::to_string(pid).c_str() : "-");
    return 0;
  }
  if (!spec.backup.argv.empty() && on_backup_node()) {
    std::string why;
    bool allowed = backup_start_allowed(spec.backup, why);
    if (allowed && why != "allowed") {
      setup_logging(spec.log_file, false);
      log().warning("backup node gate: %s", why.c_str());
      log().close();
    }
    if (!allowed) {
      // fail closed on the backup: no supervisor, no lock; exit 0 (not a failed start: no Python fallback)
      if (cmd == "start") std::printf("The %s is not started: this node is the DRCM backup and the node gate %s\n",
                                      label.c_str(), why.c_str());
      return 0;
    }
  }
  bool fg = cmd == "start" && foreground;
  if (!fg) {
    std::fflush(stdout);
    if (!daemonize()) {
      // 5 s, longer while the new manager waits out a shared gxrepl hold of its lock (take_lock)
      double until = wall_now() + 5, longest = wall_now() + lock_wait_sec() + 10;
      while (true) {
        real_clock().sleep(0.1);
        pid = lock_pid(files.lock);
        if (pid && lock_pid(files.sup_lock)) break;
        double now = wall_now();
        if (now >= until) {
          if (now < longest && lock_pid(files.sup_lock) && lock_shared_only(files.lock)) continue;
          break;
        }
      }
      if (!pid && lock_pid(files.sup_lock) && lock_shared_only(files.lock)) {
        // the supervisor runs and its manager waits on gxrepl's shared hold: not a failed start (no fallback)
        std::printf("The %s supervisor is running; %s is held shared (gxrepl), the manager starts when it "
                    "is released\n", label.c_str(), files.lock.c_str());
        return kLockBusyExit;
      }
      if (cmd == "start") {
        if (pid)
          std::printf("Started the %s, pid %ld, supervisor %ld\n", label.c_str(), pid, lock_pid(files.sup_lock));
        else
          std::printf("ERROR - the %s did not start (see its log)\n", label.c_str());
      }
      return pid ? 0 : 1;
    }
  }
  setup_logging(spec.log_file, fg);
  int rc = supervise(spec, fg);
  if (!fg) _exit(rc);
  return rc;
}

int stop_manager(const Files &files, double wait, const std::string &label, json kw, double extra_wait) {
  long pid = lock_pid(files.lock), sup = lock_pid(files.sup_lock);
  if (!pid && !sup) {
    std::printf("The %s is not running\n", label.c_str());
    return 0;
  }
  send(files, "stop", kw);
  auto up = [&] { return lock_pid(files.lock) || lock_pid(files.sup_lock); };
  double deadline = wall_now() + wait + extra_wait;
  while (wall_now() < deadline && up()) real_clock().sleep(0.5);
  for (long t : {lock_pid(files.sup_lock), lock_pid(files.lock)})
    if (t) ::kill(static_cast<pid_t>(t), SIGTERM);
  for (int i = 0; i < 60 && up(); ++i) real_clock().sleep(0.5);
  if (up()) {
    std::printf("ERROR - the %s did not stop (supervisor %ld, manager %ld)\n", label.c_str(),
                lock_pid(files.sup_lock), lock_pid(files.lock));
    return 1;
  }
  // a child the manager left running (it was killed after `wait`, or it crashed earlier): stopped too
  int n = kill_orphans(children_registry(files));
  if (n) std::printf("Stopped %d child process(es) the %s left running\n", n, label.c_str());
  std::printf("Stopped the %s\n", label.c_str());
  return 0;
}

}  // namespace osam
