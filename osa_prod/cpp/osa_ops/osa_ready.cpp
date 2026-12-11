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

// ----------------------------------------------------------- //
// osa_ready: the READ-ONLY premarket readiness preflight of OSA in C++ for
// osa_prod (the production twin of python/osa_sip/osa_sip/premarket_ready.py,
// its checks pointed at osa_prod: the managers, programs, git checkout and
// tools of osa_prod; the core engine and the dev cores stay on
// osa_public). One PASS / WARN / FAIL row per check (19), a summary line;
// exit 0 when no FAIL, 1 a FAIL, 64 bad options. The result goes to
// $OSAproc/admin/premarket_ready.json + .txt (--no-write skips).
//
//   osa_ready [--json] [--no-write] [--no-remote] [--no-network] [--no-broker]
//   osa_ready --remedy [--dry-run]      a manager not alive gets its own crontab ensure line run once
//   osa_ready --record                  after each install: ~/.config/osa_ready/osa_prod_install_record.json
//
// Never prints a key, token or account id; never stops, starts or signals anything (--remedy: only a manager's own
// ensure line). Test hooks as the Python version: OSA_READY_NOW, OSA_READY_CALENDAR_NOW, OSA_READY_TRADER,
// OSA_READY_KEYS, OSA_READY_GXREPL, OSA_READY_PROC, OSA_READY_SSH_HOST, OSA_READY_HOSTNAME, OSA_READY_DRCM_CFG,
// OSA_READY_REMOTE, OSA_READY_URLS, OSA_READY_REMEDY_WAIT, OSA_READY_CORES_ON / _OFF (else <data>/etc/osa_ready/dev_cores), OSA_READY_RECORD.
// ----------------------------------------------------------- //
#include <dirent.h>
#include <fcntl.h>
#include <sys/file.h>
#include <csignal>
#include <cstdarg>
#include <array>
#include <glob.h>
#include <openssl/evp.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <unistd.h>

#include <algorithm>
#include <cmath>
#include <cstdio>
#include <ctime>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <map>
#include <regex>
#include <set>
#include <sstream>
#include <string>
#include <vector>

#include "nlohmann/json.hpp"
#include "py_json.h"
#include "sip_run_csv.h"
#include "market_calendar.h"
#include "supervised_jobs.h"

std::string sipinputs::py_float_repr(double x) { return siprun::py_repr(x); }

namespace {
using J = nlohmann::ordered_json;
namespace fs = std::filesystem;

const double GB = 1024.0 * 1024 * 1024;
const int DISK_MIN_GB = 10, RSS_MAX_MB = 600, TOKEN_MIN_HOURS = 24, HEARTBEAT_MAX = 180, LAG_MAX = 100, SET_OK_MAX = 600;
const char *BLOCK_BEGIN = "# >>> OSA crontab", *BLOCK_END = "# <<< OSA crontab";
const std::vector<std::pair<std::string, std::string>> ENSURE_LINES = {
    {"SIP manager", "osa_sip_manager.sh ensure"}, {"trader paper", "osa_trader_manager.sh --mode paper ensure"},
    {"news manager", "osa_news_manager.sh ensure"}, {"regression sip", "osa_sip_regression_manager.sh --model sip ensure"},
    {"regression sip_trader", "osa_sip_regression_manager.sh --model sip_trader ensure"},
    {"hold tam", "osa_hold_manager.sh --model tam ensure"}, {"hold fam", "osa_hold_manager.sh --model fam ensure"},
    {"core engine", "osa_core_engine.sh ensure"},
    {"step runner", "osa_scheduled_steps.sh run"}};          // gxrepl retired 11/19: replication is check 16 (gxObjRepl)
const std::vector<std::array<std::string, 3>> READY_LINES = {{"22:00", "0", "22"}, {"02:30", "30", "2"}, {"03:30", "30", "3"}};
const std::vector<std::string> READY_NEEDLES = {"osa_premarket_ready_cron.sh", "osa_premarket_ready.sh --alert"};
struct Mgr { std::string label, sub, needle, sw, ensure; };   // sw "": C++ only, no switch file (the hold managers)
const std::vector<Mgr> MANAGERS = {
    {"SIP manager", "osa_sip_manager", "osa_sip_manager", "osa_sip_manager", "SIP manager"},
    {"trader paper", "osa_sip_trader_manager/paper", "osa_sip_trader_manager", "osa_sip_trader_manager_paper", "trader paper"},
    {"news manager", "osa_news_manager", "osa_news_manager", "osa_news_manager", "news manager"},
    {"regression sip", "osa_regression_manager/sip", "osa_sip_regression_manager", "osa_sip_regression_manager_sip", "regression sip"},
    {"regression sip_trader", "osa_regression_manager/sip_trader", "osa_sip_regression_manager", "osa_sip_regression_manager_sip_trader",
     "regression sip_trader"},
    // the TAM / FAM process managers (osa_hold_manager.sh --model tam|fam ensure, 11/18): $OSAvar/osa_hold_manager/<model>
    {"hold tam", "osa_hold_manager/tam", "osa_hold_manager", "", "hold tam"},
    {"hold fam", "osa_hold_manager/fam", "osa_hold_manager", "", "hold fam"}};
const std::vector<std::string> ENGINE_PROCS = {"feed", "main", "market"};
const std::vector<std::string> ENGINE_NEEDLES = {"osa_market", "osa_core_eval", "market_feed"};
const std::vector<std::string> READ_ONLY_STEPS = {"report", "preflight", "premarket_ready"};

std::string env_or(const char *k, const std::string &d = "") { const char *v = getenv(k); return v ? std::string(v) : d; }
std::string envne(const char *k, const std::string &d = "") { const char *v = getenv(k); return v && *v ? std::string(v) : d; }
std::string home() { return env_or("HOME", ""); }
std::string data_dir() { return envne("OSA_DATA", envne("OSAdata", home() + "/osa_data")); }
std::string sub_dir(const char *env, const std::string &name) { return envne(env, data_dir() + "/" + name); }
std::string repo_dir() { return envne("OSA_REPO", home() + "/git/osa_prod"); }
// (osa_public is never read: the owner 11/19, the code bases are split; backup is compared with osa_prod's git-server/master)
std::string host_name() {
  char h[256] = {0};
  gethostname(h, sizeof h - 1);
  std::string s = h;
  return s.substr(0, s.find('.'));
}
std::string record_path() { return envne("OSA_READY_RECORD", home() + "/.config/osa_ready/osa_prod_install_record.json"); }

double strp(const std::string &t, bool &ok) {
  struct tm tm = {};
  const char *fmt = std::count(t.begin(), t.end(), ':') == 2 ? "%Y-%m-%d %H:%M:%S" : "%Y-%m-%d %H:%M";
  const char *e = strptime(t.c_str(), fmt, &tm);
  ok = e && *e == '\0';
  tm.tm_isdst = -1;
  return ok ? (double)mktime(&tm) : 0;
}
double real_now() { struct timespec t; clock_gettime(CLOCK_REALTIME, &t); return (double)t.tv_sec + t.tv_nsec / 1e9; }
double now_ts() {
  std::string t = envne("OSA_READY_NOW");
  if(!t.empty()) { bool ok; double v = strp(t, ok); if(ok) return v; }
  return real_now();
}
std::string fmt_local(double ts, const char *f) {
  time_t t = (time_t)std::floor(ts);
  struct tm l;
  localtime_r(&t, &l);
  char b[64];
  strftime(b, sizeof b, f, &l);
  return b;
}
std::string pf(const char *f, ...) {
  char b[2048];
  va_list ap;
  va_start(ap, f);
  vsnprintf(b, sizeof b, f, ap);
  va_end(ap);
  return b;
}
std::string slurp(const std::string &p, bool &ok) {
  std::ifstream f(p, std::ios::binary);
  ok = (bool)f;
  if(!ok) return "";
  std::stringstream ss;
  ss << f.rdbuf();
  return ss.str();
}
bool read_json(const std::string &p, J &out) {
  bool ok;
  std::string t = slurp(p, ok);
  if(!ok) return false;
  try { out = J::parse(t); } catch(...) { return false; }
  return true;
}
std::vector<J> read_jsonl(const std::string &p, size_t limit) {
  std::vector<std::string> lines;
  std::ifstream f(p);
  std::string l;
  while(std::getline(f, l)) lines.push_back(l);
  std::vector<J> out;
  size_t start = limit && lines.size() > limit ? lines.size() - limit : 0;
  for(size_t i = start; i < lines.size(); i++) { try { out.push_back(J::parse(lines[i])); } catch(...) {} }
  return out;
}
std::vector<std::string> split_lines(const std::string &t) {
  std::vector<std::string> out;
  std::stringstream ss(t);
  std::string l;
  while(std::getline(ss, l)) out.push_back(l);
  return out;
}
std::string strip(const std::string &s) {
  size_t a = s.find_first_not_of(" \t\r\n"), b = s.find_last_not_of(" \t\r\n");
  return a == std::string::npos ? "" : s.substr(a, b - a + 1);
}
std::string age_text(double sec, bool none = false) {
  if(none) return "-";
  long long s = (long long)sec;
  if(s < 120) return std::to_string(s) + "s";
  if(s < 7200) return std::to_string(s / 60) + "m";
  return pf("%.1fh", sec / 3600);
}
bool pid_alive(long long pid) { return pid > 0 && kill((pid_t)pid, 0) == 0; }
std::string proc_root() { return envne("OSA_READY_PROC", "/proc"); }
long long lock_file_pid(const std::string &path, const std::string &needle) {
  bool ok;
  std::string t = strip(slurp(path, ok));
  if(!ok || t.empty()) return 0;
  char *e;
  long long pid = strtoll(t.c_str(), &e, 10);
  if(*e || !pid || !pid_alive(pid)) return 0;
  std::string cmd = slurp("/proc/" + std::to_string(pid) + "/cmdline", ok);
  if(!ok || cmd.find(needle) == std::string::npos) return 0;
  return pid;
}
std::string proc_build(long long pid) {
  if(!pid) return "";
  char b[4096];
  ssize_t n = readlink(("/proc/" + std::to_string(pid) + "/exe").c_str(), b, sizeof b - 1);
  if(n <= 0) return "";
  std::string exe(b, (size_t)n);
  if(exe.find("/cpp/bin/osa_") != std::string::npos) return "cpp";
  std::string base = exe.substr(exe.rfind('/') + 1);
  return base.find("python") != std::string::npos ? "python" : "";
}
long long engine_pid(const std::string &engine, const std::string &name) {
  bool ok;
  std::string t = strip(slurp(engine + "/run/" + name + ".pid", ok));
  if(!ok || t.empty()) return 0;
  char *e;
  long long pid = strtoll(t.c_str(), &e, 10);
  if(*e || !pid || !pid_alive(pid)) return 0;
  std::string cmd = slurp("/proc/" + std::to_string(pid) + "/cmdline", ok);
  if(!ok) return 0;
  std::string st = slurp("/proc/" + std::to_string(pid) + "/status", ok);
  if(!ok || std::regex_search(st, std::regex("(^|\n)State:\\s*Z"))) return 0;
  for(auto &n : ENGINE_NEEDLES) if(cmd.find(n) != std::string::npos) return pid;
  return 0;
}

// a command: (rc, stdout + stderr); 124 on a timeout, 127 when it cannot start. stdin /dev/null.
std::pair<int, std::string> run(const std::vector<std::string> &argv, double timeout, const std::map<std::string, std::string> *env = nullptr) {
  int p[2];
  if(pipe(p) != 0) return {127, "pipe failed"};
  pid_t pid = fork();
  if(pid == 0) {
    setsid();
    dup2(p[1], 1); dup2(p[1], 2);
    close(p[0]); close(p[1]);
    int fi = open("/dev/null", O_RDONLY);
    if(fi >= 0) dup2(fi, 0);
    if(env) for(auto &kv : *env) setenv(kv.first.c_str(), kv.second.c_str(), 1);
    std::vector<char *> a;
    for(auto &s : argv) a.push_back(const_cast<char *>(s.c_str()));
    a.push_back(nullptr);
    execvp(a[0], a.data());
    _exit(127);
  }
  close(p[1]);
  std::string out;
  double t0 = real_now();
  int status = 0;
  bool done = false, to = false;
  fcntl(p[0], F_SETFL, O_NONBLOCK);
  char buf[65536];
  while(true) {
    ssize_t n = read(p[0], buf, sizeof buf);
    if(n > 0) { out.append(buf, (size_t)n); continue; }
    if(waitpid(pid, &status, WNOHANG) == pid) { done = true; while((n = read(p[0], buf, sizeof buf)) > 0) out.append(buf, (size_t)n); break; }
    if(real_now() - t0 > timeout) { to = true; kill(-pid, SIGKILL); waitpid(pid, &status, 0); break; }
    usleep(20000);
  }
  close(p[0]);
  if(to) return {124, ""};
  (void)done;
  return {WIFEXITED(status) ? WEXITSTATUS(status) : 127, out};
}

std::string scrub(const std::string &t) {
  static const std::regex rx(R"((token|secret|key|account|auth|password)[^ ,;:=]*\s*[=:]\s*\S+)", std::regex::icase);
  return std::regex_replace(t, rx, "$1=***");
}

struct Check {
  int num;
  std::string name;
  std::vector<std::string> fails, warns, notes;
  Check(int n, std::string s) : num(n), name(std::move(s)) {}
  void fail(const std::string &t) { fails.push_back(t); }
  void warn(const std::string &t) { warns.push_back(t); }
  void note(const std::string &t) { notes.push_back(t); }
  std::string level() const { return !fails.empty() ? "FAIL" : !warns.empty() ? "WARN" : "PASS"; }
  std::string detail() const {
    std::vector<std::string> all = fails;
    all.insert(all.end(), warns.begin(), warns.end());
    if(fails.empty() && warns.empty()) all.insert(all.end(), notes.begin(), notes.end());
    std::string s;
    for(size_t i = 0; i < all.size(); i++) s += (i ? "; " : "") + all[i];
    return scrub(s);
  }
  J as_dict() const {
    J d = J::object();
    d["num"] = num; d["check"] = name; d["level"] = level(); d["detail"] = detail();
    d["fails"] = fails; d["warns"] = warns;
    J n = J::array();
    for(auto &x : notes) n.push_back(scrub(x));
    d["notes"] = n;
    return d;
  }
};

// ---- 1 crontab ----
std::string active_ensure_line(const std::vector<std::string> &lines, const std::string &needle) {
  for(auto &l : lines) {
    std::string s = strip(l);
    if(s.rfind("* * * * *", 0) == 0 && s.find(needle) != std::string::npos) return s;
  }
  return "";
}
std::set<std::pair<std::string, std::string>> active_ready_times(const std::vector<std::string> &block) {
  std::set<std::pair<std::string, std::string>> out;
  for(auto &line : block) {
    std::string s = strip(line);
    std::vector<std::string> f;
    std::stringstream ss(s);
    std::string w;
    while(ss >> w) f.push_back(w);
    bool has = false;
    for(auto &n : READY_NEEDLES) if(s.find(n) != std::string::npos) has = true;
    if(s.empty() || s[0] == '#' || f.size() < 6 || !has) continue;
    auto norm = [](const std::string &x) { bool dig = !x.empty() && std::all_of(x.begin(), x.end(), ::isdigit); return dig ? std::to_string(std::stoll(x)) : x; };
    std::stringstream a(f[0]), b;
    std::string mm, hh;
    while(std::getline(a, mm, ',')) {
      std::stringstream bb(f[1]);
      while(std::getline(bb, hh, ',')) out.insert({norm(mm), norm(hh)});
    }
  }
  return out;
}
// 12/04/2026: the needles the production SIP manager runs in place of their crontab lines (its state.json "supervised",
// cpp/osa_managers/supervised_jobs.h): such an ensure counts as active without its line (the SIP manager's own is checked)
std::set<std::string> sip_supervised() {
  std::set<std::string> out;
  J st;
  if(read_json(sub_dir("OSAvar", "var") + "/osa_sip_manager/state.json", st) && st.is_object() && st.contains("supervised") &&
     st["supervised"].is_array())
    for(auto &n : st["supervised"]) if(n.is_string() && osam::supervised_job_for(n.get<std::string>())) out.insert(n.get<std::string>());
  return out;
}
std::string missing_ensures(const std::vector<std::string> &lines, size_t &by_sip) {
  static const std::set<std::string> sup = sip_supervised();
  std::string missing;
  by_sip = 0;
  for(auto &kv : ENSURE_LINES) {
    if(!active_ensure_line(lines, kv.second).empty()) continue;
    if(sup.count(kv.second)) { by_sip++; continue; }
    missing += (missing.empty() ? "" : ", ") + kv.first;
  }
  return missing;
}
Check check_crontab(const std::string *text, const std::string &failover_file = "") {
  Check c(1, "crontab");
  if(!text) { c.fail(failover_file.empty() ? "crontab -l failed" : "cannot read " + failover_file); return c; }
  auto lines = split_lines(*text);
  if(!failover_file.empty()) {
    // 11/29/2026: this node has taken over (the backup with <hub>/PROMOTED): its OSA jobs run from DRCM's failover crontab,
    // not datareel's own (which keeps only the replication copy lines), so the ensure lines are looked for there
    size_t by_sip = 0;
    std::string missing = missing_ensures(lines, by_sip);
    if(!missing.empty()) c.fail("ensure line not active in " + failover_file + ": " + missing);
    c.note(pf("taken over: %s, %zu ensure lines active (%zu run by the SIP manager)", failover_file.c_str(), ENSURE_LINES.size(), by_sip));
    auto times = active_ready_times(lines);
    std::string gone;
    for(auto &r : READY_LINES) if(!times.count({r[1], r[2]})) gone += (gone.empty() ? "" : ", ") + r[0];
    if(!gone.empty()) c.warn("readiness line not active in " + failover_file + ": " + gone);
    return c;
  }
  int halts = 0, paused = 0;
  for(auto &l : lines) { if(l.rfind("#HALT_", 0) == 0) halts++; if(l.rfind("#OSA_PAUSED#", 0) == 0) paused++; }
  if(halts) c.fail(std::to_string(halts) + " #HALT_ line(s)");
  if(paused) c.fail(std::to_string(paused) + " #OSA_PAUSED# line(s) (osa_update.sh stop?)");
  std::vector<size_t> b, e;
  for(size_t i = 0; i < lines.size(); i++) { if(lines[i].rfind(BLOCK_BEGIN, 0) == 0) b.push_back(i); if(lines[i].rfind(BLOCK_END, 0) == 0) e.push_back(i); }
  std::vector<std::string> block;
  if(b.size() != 1 || e.size() != 1 || b[0] > e[0]) {
    c.fail(pf("OSA block markers broken (%zu begin, %zu end)", b.size(), e.size()));
    block = lines;
  } else block.assign(lines.begin() + (long)b[0], lines.begin() + (long)e[0] + 1);
  size_t by_sip = 0;
  std::string missing = missing_ensures(block, by_sip);
  if(!missing.empty()) c.fail("ensure line not active: " + missing);
  c.note(pf("markers ok, %zu ensure lines active (%zu run by the SIP manager), no #HALT_ / #OSA_PAUSED#", ENSURE_LINES.size(), by_sip));
  auto times = active_ready_times(block);
  std::string gone;
  for(auto &r : READY_LINES) if(!times.count({r[1], r[2]})) gone += (gone.empty() ? "" : ", ") + r[0];
  if(!gone.empty()) c.warn("readiness line not active: " + gone + " (osa_premarket_ready_cron.sh in osa_models_prod.crontab)");
  return c;
}

// ---- 2 managers ----
double hb_age(const std::string &p, double now, bool &none) {
  struct stat st;
  if(stat(p.c_str(), &st) != 0) { none = true; return 0; }
  none = false;
  return now - ((double)st.st_mtim.tv_sec + st.st_mtim.tv_nsec / 1e9);
}
std::string first_word(const std::string &path, bool &ok) {
  std::string t = slurp(path, ok);
  if(!ok) return "";
  std::stringstream ss(t.substr(0, 200));
  std::string w;
  ss >> w;
  return w;
}
struct Item { std::string label; bool ok; std::string text; };
std::vector<Item> manager_items(double now) {
  std::string var = sub_dir("OSAvar", "var"), etc = sub_dir("OSAetc", "etc");
  std::vector<Item> out;
  for(auto &m : MANAGERS) {
    std::string d = var + "/" + m.sub;
    long long pid = lock_file_pid(d + "/manager.lock", m.needle);
    bool ok;
    std::string chosen = m.sw.empty() ? "" : first_word(etc + "/osa_manager/" + m.sw, ok);
    std::vector<std::string> problems;
    if(!pid) problems.push_back("not running");
    else {
      bool none;
      double age = hb_age(d + "/heartbeat", now, none);
      if(none || age > HEARTBEAT_MAX) problems.push_back("heartbeat " + age_text(age, none));
      std::string build = proc_build(pid);
      if(build != "cpp") problems.push_back("runs the " + (build.empty() ? std::string("unknown") : build) + " build");
    }
    if(!m.sw.empty() && chosen != "cpp") problems.push_back("switch file says " + (chosen.empty() ? std::string("nothing (Python)") : chosen));
    if(m.label == "news manager" && pid) {
      J kids;
      bool ing = false;
      if(read_json(d + "/children.json", kids) && kids.is_array())
        for(auto &k : kids)
          if(k.is_object() && k.value("tag", "") == "osa_ingest" && k.contains("pid") && k["pid"].is_number() && pid_alive(k["pid"].get<long long>())) ing = true;
      if(!ing) problems.push_back("no live osa_ingest child");
    }
    std::string pj;
    for(size_t i = 0; i < problems.size(); i++) pj += (i ? ", " : "") + problems[i];
    out.push_back({m.label, problems.empty(), problems.empty() ? m.label + " pid " + std::to_string(pid) : m.label + ": " + pj});
  }
  std::string engine = var + "/osa_core_engine";
  struct stat st;
  if(stat((engine + "/engine.off").c_str(), &st) == 0) out.push_back({"core engine", false, "core engine: engine.off is set"});
  else {
    std::vector<std::string> bad;
    for(auto &n : ENGINE_PROCS) {
      long long pid = engine_pid(engine, n);
      if(!pid) bad.push_back(n + " not running");
      else if(n == "main") {
        bool ok;
        std::string t = slurp(engine + "/main/heartbeat", ok);
        std::stringstream ss(t);
        double hb;
        bool have = ok && (ss >> hb);
        double age = have ? now - hb : 0;
        if(!have || age > HEARTBEAT_MAX) bad.push_back("main heartbeat " + age_text(age, !have));
      }
    }
    std::string bj;
    for(size_t i = 0; i < bad.size(); i++) bj += (i ? ", " : "") + bad[i];
    out.push_back({"core engine", bad.empty(), bad.empty() ? "core engine feed/main/market" : "core engine: " + bj});
  }
  std::vector<std::string> fb;
  glob_t g;
  if(glob((var + "/osa_manager/*.fallback").c_str(), 0, nullptr, &g) == 0) { for(size_t i = 0; i < g.gl_pathc; i++) fb.push_back(fs::path(g.gl_pathv[i]).filename().string()); }
  globfree(&g);
  std::sort(fb.begin(), fb.end());
  std::string fj;
  for(size_t i = 0; i < fb.size(); i++) fj += (i ? ", " : "") + fb[i];
  out.push_back({"fallback", fb.empty(), fb.empty() ? "no .fallback marker" : "C++ fallback marker(s): " + fj});
  return out;
}
Check check_managers(double now, std::vector<Item> *items_out = nullptr) {
  Check c(2, "managers");
  auto items = manager_items(now);
  for(auto &i : items) (i.ok ? c.notes : c.fails).push_back(i.text);
  if(c.fails.empty()) c.notes = {pf("%zu managers + core engine alive, C++, heartbeats fresh, no .fallback", MANAGERS.size())};
  if(items_out) *items_out = items;
  return c;
}

// ---- 3 binaries ----
std::string md5_file(const std::string &path) {
  std::ifstream f(path, std::ios::binary);
  EVP_MD_CTX *ctx = EVP_MD_CTX_new();
  EVP_DigestInit_ex(ctx, EVP_md5(), nullptr);
  char buf[1 << 16];
  while(f) { f.read(buf, sizeof buf); if(f.gcount() > 0) EVP_DigestUpdate(ctx, buf, (size_t)f.gcount()); }
  unsigned char md[16];
  unsigned int n;
  EVP_DigestFinal_ex(ctx, md, &n);
  EVP_MD_CTX_free(ctx);
  std::string out;
  for(unsigned i = 0; i < n; i++) out += pf("%02x", md[i]);
  return out;
}
J bin_md5s(const std::string &repo) {
  std::vector<std::string> names;
  std::error_code ec;
  for(auto &e : fs::directory_iterator(repo + "/cpp/bin", ec))
    if(e.is_regular_file() && !e.is_symlink()) names.push_back(e.path().filename().string());
  std::sort(names.begin(), names.end());
  J out = J::object();
  for(auto &n : names) out[n] = md5_file(repo + "/cpp/bin/" + n);
  return out;
}
std::string git(const std::string &repo, const std::vector<std::string> &args, double timeout = 30) {
  std::vector<std::string> a = {"git", "-C", repo};
  a.insert(a.end(), args.begin(), args.end());
  auto r = run(a, timeout);
  return r.first == 0 ? strip(r.second) : std::string("\x01");
}
// the git server's remote in REPO: OSA_READY_REMOTE, else "git-server" (the production git server, personal 12/02), else
// the older names "git-server-old" / "aws" (the same server) or "origin", whichever the checkout has
std::string server_remote(const std::string &repo) {
  std::string r = envne("OSA_READY_REMOTE");
  if(!r.empty()) return r;
  for(const char *n : {"git-server", "git-server-old", "aws", "origin"})
    if(git(repo, {"remote", "get-url", n}) != "\x01") return n;
  return "git-server";
}
void write_atomic(const std::string &path, const std::string &text) {
  std::error_code ec;
  fs::create_directories(fs::path(path).parent_path(), ec);
  std::string tmp = path + ".tmp." + std::to_string(getpid());
  { std::ofstream f(tmp); f << text; }
  rename(tmp.c_str(), path.c_str());
}
int do_record() {
  std::string repo = repo_dir();
  J files = bin_md5s(repo);
  if(files.empty()) { std::cout << "ERROR - no programs in " << repo << "/cpp/bin\n"; return 1; }
  std::string path = record_path();
  struct stat st;
  if(stat(path.c_str(), &st) == 0) {
    std::error_code ec;
    fs::create_directories(fs::path(path).parent_path() / "backups", ec);
    rename(path.c_str(), ((fs::path(path).parent_path() / "backups") / ("install_record." + fmt_local(real_now(), "%Y%m%d_%H%M%S") + ".json")).c_str());
  }
  std::string head = git(repo, {"rev-parse", "HEAD"});
  J rec = J::object();
  rec["about"] = "osa_premarket_ready.sh --record after an install: check 3 compares cpp/bin with this";
  rec["time"] = fmt_local(real_now(), "%Y-%m-%d %H:%M:%S"); rec["host"] = host_name(); rec["repo"] = repo;
  rec["git_head"] = head == "\x01" ? J(nullptr) : J(head);
  rec["files"] = files;
  write_atomic(path, sipinputs::py_dumps(rec, 1) + "\n");
  std::cout << "recorded " << files.size() << " programs of " << repo << "/cpp/bin at HEAD " << (head == "\x01" ? std::string("?") : head.substr(0, 7)) << " in " << path << "\n";
  return 0;
}
bool compare_record(const J &rec, const J &files, Check &c, bool level_fail = true) {
  J want = rec.value("files", J::object());
  std::vector<std::string> changed, gone, fresh;
  for(auto it = want.begin(); it != want.end(); ++it) {
    if(!files.contains(it.key())) gone.push_back(it.key());
    else if(files[it.key()] != it.value()) changed.push_back(it.key());
  }
  for(auto it = files.begin(); it != files.end(); ++it) if(!want.contains(it.key())) fresh.push_back(it.key());
  for(auto *v : {&changed, &gone, &fresh}) std::sort(v->begin(), v->end());
  auto head6 = [](const std::vector<std::string> &v) { std::string s; for(size_t i = 0; i < v.size() && i < 6; i++) s += (i ? ", " : "") + v[i]; return s; };
  auto rep = [&](const std::string &t) { level_fail ? c.fail(t) : c.warn(t); };
  if(!changed.empty()) rep(std::to_string(changed.size()) + " md5 differ: " + head6(changed));
  if(!gone.empty()) rep(std::to_string(gone.size()) + " missing: " + head6(gone));
  if(!fresh.empty()) c.warn(std::to_string(fresh.size()) + " not in the record: " + head6(fresh));
  return changed.empty() && gone.empty();
}
Check check_binaries(const std::string &repo) {
  Check c(3, "binaries");
  J rec;
  std::string path = record_path();
  if(!read_json(path, rec) || !rec.is_object() || !rec.contains("files") || rec["files"].empty() ||
     (rec.contains("host") && rec["host"].is_string() && rec["host"].get<std::string>() != host_name())) {
    c.fail("no install record of " + host_name() + " in " + path + " (run osa_premarket_ready.sh --record after the install)");
    return c;
  }
  compare_record(rec, bin_md5s(repo), c);
  std::string head = git(repo, {"rev-parse", "HEAD"});
  std::string rh = rec.contains("git_head") && rec["git_head"].is_string() ? rec["git_head"].get<std::string>() : "";
  if(!rh.empty() && head != "\x01" && rh != head)
    c.warn("recorded at " + rh.substr(0, 7) + " but HEAD is " + head.substr(0, 7) + " (re-run --record after an install)");
  c.note(std::to_string(rec["files"].size()) + " programs match the record of " + rec.value("time", "?"));
  return c;
}

// ---- 4 git: osa_prod's checkout == <remote>/master (and the newest osa-prod-* tag when there is one), clean ----
struct GitInfo { std::string head, main; };
Check check_git(const std::string &repo, GitInfo &gi) {
  Check c(4, "git");
  std::string remote = server_remote(repo);
  std::string head = git(repo, {"rev-parse", "HEAD"});
  if(head == "\x01" || head.empty()) { c.fail("not a git checkout: " + repo); return c; }
  auto r = run({"git", "-C", repo, "ls-remote", remote, "refs/heads/master", "refs/tags/osa-prod-*"}, 45);
  std::vector<std::string> lines;
  std::string main;
  if(r.first != 0) {
    c.warn("cannot reach " + remote + " (local refs used)");
    lines = split_lines(git(repo, {"show-ref", "-d"}));
    main = git(repo, {"rev-parse", remote + "/master"});
    if(main == "\x01") main = "";
  } else {
    lines = split_lines(r.second);
    for(auto &l : lines) if(l.size() > 17 && l.compare(l.size() - 17, 17, "refs/heads/master") == 0) main = l.substr(0, l.find_first_of(" \t"));
  }
  // the newest osa-prod-* tag (peeled), when osa_prod has one
  std::map<std::string, std::string> tags;
  for(auto &l : lines) {
    std::stringstream ss(l);
    std::string sha, ref;
    if(!(ss >> sha >> ref) || ref.rfind("refs/tags/osa-prod-", 0) != 0) continue;
    std::string name = ref.substr(10);
    if(name.size() > 3 && name.compare(name.size() - 3, 3, "^{}") == 0) tags[name.substr(0, name.size() - 3)] = sha;
    else tags.emplace(name, sha);
  }
  std::string tag_note;
  if(!tags.empty()) {
    auto key = [](const std::string &n) {
      std::vector<std::pair<int, std::string>> k;
      std::string cur;
      for(char ch : n + ".") { if(ch == '.' || ch == '-') { bool dig = !cur.empty() && std::all_of(cur.begin(), cur.end(), ::isdigit); k.push_back(dig ? std::make_pair(0, std::string(20 - std::min<size_t>(20, cur.size()), '0') + cur) : std::make_pair(1, cur)); cur.clear(); } else cur += ch; }
      return k;
    };
    std::string best = tags.begin()->first;
    for(auto &kv : tags) if(key(kv.first) > key(best)) best = kv.first;
    if(tags[best] != head) c.fail("HEAD " + head.substr(0, 7) + " != " + best + " (" + tags[best].substr(0, 7) + ")");
    tag_note = " == " + best;
  }
  if(main.empty()) c.fail("no " + remote + "/master");
  else if(main != head) c.fail("HEAD " + head.substr(0, 7) + " != " + remote + "/master " + main.substr(0, 7));
  std::string dirty = git(repo, {"status", "--porcelain", "-uno"});
  if(dirty == "\x01") c.fail("git status failed");
  else if(!dirty.empty()) c.fail(std::to_string(split_lines(dirty).size()) + " tracked file(s) changed");
  c.note("HEAD " + head.substr(0, 7) + tag_note + " == " + remote + "/master, clean");
  gi.head = head;
  gi.main = main;
  return c;
}

// ---- 5 dev cores, 6 paper config ----
std::vector<std::string> env_list(const char *name, const std::vector<std::string> &d) {
  const char *v = getenv(name);
  if(!v) return d;
  std::vector<std::string> out;
  std::stringstream ss(v);
  std::string w;
  while(ss >> w) out.push_back(w);
  std::sort(out.begin(), out.end());
  return out;
}
Check check_cores() {
  Check c(5, "dev cores");
  // the personal core's name from the data root's flags/quota_core (osa_prod personal_quota.h quota_core: the env,
  // else the flag, else "personal"), so no core name is written here
  std::string personal = envne("OSA_QUOTA_CORE", "");
  if(personal.empty()) {
    std::ifstream qf(data_dir() + "/flags/quota_core");
    std::string line;
    while(personal.empty() && std::getline(qf, line)) {
      line = line.substr(0, line.find('#'));
      std::istringstream w(line);
      w >> personal;
    }
  }
  if(personal.empty()) personal = "personal";
  // the expected lineup: the environment, else <data>/etc/osa_ready/dev_cores ("on: A B C" / "off: D E", '#' comments:
  // a new lineup is a data change), else the built-in one (premarket_ready.py lineup_file)
  auto lineup = [&](const std::string &name, const std::vector<std::string> &d) {
    std::ifstream lf(data_dir() + "/etc/osa_ready/dev_cores");
    std::string line;
    while(std::getline(lf, line)) {
      line = line.substr(0, line.find('#'));
      size_t a = line.find_first_not_of(" \t");
      if(a == std::string::npos || line.compare(a, name.size() + 1, name + ":") != 0) continue;
      std::istringstream w(line.substr(a + name.size() + 1));
      std::vector<std::string> v;
      for(std::string x; w >> x;) v.push_back(x);
      std::sort(v.begin(), v.end());
      if(!v.empty()) return v;
    }
    return d;
  };
  auto want_on = env_list("OSA_READY_CORES_ON", lineup("on", {"candles", personal, "news_trader"}));
  auto want_off = env_list("OSA_READY_CORES_OFF", lineup("off", {"china_timing", "claude_ai"}));
  std::string main = data_dir();
  J reg;
  std::vector<std::string> on, off;
  if(read_json(main + "/cores/registry.json", reg) && reg.is_object() && reg.contains("cores") && reg["cores"].is_object()) {
    std::string prod = reg.value("production", "public");
    std::vector<std::string> names;
    for(auto it = reg["cores"].begin(); it != reg["cores"].end(); ++it) names.push_back(it.key());
    std::sort(names.begin(), names.end());
    for(auto &n : names) {
      if(n == prod) continue;
      struct stat st;
      (stat((main + "/cores/" + n + "/var/managers.off").c_str(), &st) == 0 ? off : on).push_back(n);
    }
  }
  auto has = [](const std::vector<std::string> &v, const std::string &x) { return std::find(v.begin(), v.end(), x) != v.end(); };
  for(auto &n : want_on) if(!has(on, n)) c.fail(n + " is " + (has(off, n) ? "off" : "not in the registry"));
  for(auto &n : want_off) if(has(on, n)) c.fail(n + " is on (no managers.off)");
  std::string extra;
  for(auto &n : on) if(!has(want_on, n) && !has(want_off, n)) extra += (extra.empty() ? "" : ", ") + n;
  if(!extra.empty()) c.fail("unexpected core(s) on: " + extra);
  auto j = [](const std::vector<std::string> &v) { std::string s; for(size_t i = 0; i < v.size(); i++) s += (i ? ", " : "") + v[i]; return s.empty() ? std::string("none") : s; };
  c.note("on: " + j(on) + "; off: " + j(off));
  return c;
}
Check check_paper_config(const std::string &repo) {
  Check c(6, "paper config");
  (void)repo;
  // the live switches (12/10/2026: trading/live_switches.json; no compile-time flag): a live switch "on" is armed live
  std::string on;
  {
    J sw;
    if(read_json(data_dir() + "/trading/live_switches.json", sw) && sw.is_object() && sw.contains("switches") && sw["switches"].is_object())
      for(auto it = sw["switches"].begin(); it != sw["switches"].end(); ++it)
        if(it.value().is_object() && it.value().contains("live") && it.value()["live"] == J("on")) on += (on.empty() ? "" : " ") + it.key();
  }
  if(!on.empty()) c.fail("live switch on: " + on);
  // the paper settings file the trader loads (trade_settings_paper.json, else trade_settings.json) parses as JSON
  std::string dir = data_dir() + "/trading";
  std::string f = dir + "/trade_settings_paper.json";
  struct stat st;
  if(stat(f.c_str(), &st) != 0) f = dir + "/trade_settings.json";
  J doc;
  if(!read_json(f, doc) || !doc.is_object()) c.fail("paper settings do not load: " + f + " is not a JSON object");
  else c.note("no live switch on; " + fs::path(f).filename().string() + " loads");
  return c;
}

// ---- 7 Webull paper, 8 Finviz ----
std::string error_tail(const std::string &text) {
  std::vector<std::string> t;
  for(auto &l : split_lines(text)) if(!strip(l).empty()) t.push_back(strip(l));
  std::string out;
  static const std::regex id_rx(R"(\b(account|acct|id|user|app[ _]?key|token)\b[ :=#]*[\w-]+)", std::regex::icase);
  static const std::regex long_rx(R"(\b(?=[\w-]*\d)[\w-]{8,}\b)");
  for(size_t i = t.size() > 2 ? t.size() - 2 : 0; i < t.size(); i++)
    out += (out.empty() ? "" : " | ") + std::regex_replace(std::regex_replace(scrub(t[i]), id_rx, "$1 ***"), long_rx, "***");
  return out.substr(0, 200);
}
Check check_webull(const std::string &repo, double now, bool skip) {
  Check c(7, "Webull paper");
  if(skip) { c.warn("skipped (--no-broker)"); return c; }
  std::string trader = envne("OSA_READY_TRADER", repo + "/automate/osa_trader.sh");
  std::pair<int, std::string> r, first = {-1, ""};
  bool have_first = false;
  std::string pos_n, pos_kill;      // copies: a match into a loop's line would dangle
  std::regex pos_rx(R"(, (\d+) positions, kill switch (.*))");
  bool got = false;
  for(int attempt = 0; attempt < 2; attempt++) {
    r = run({trader, "check", "--mode", "paper"}, 180);
    for(auto &l : split_lines(r.second)) { std::smatch m; if(std::regex_search(l, m, pos_rx)) { pos_n = m[1].str(); pos_kill = m[2].str(); got = true; break; } }
    if(r.first == 0 && got) break;
    if(!have_first) {
      first = r; have_first = true;
      double wait = std::atof(envne("OSA_READY_TRADER_RETRY_SEC", "20").c_str());
      usleep((useconds_t)(wait * 1e6));
      got = false;
    }
  }
  std::smatch orders, tdir;
  bool ho = std::regex_search(r.second, orders, std::regex(R"(open orders at [A-Za-z]+: (\d+))"));
  bool ht = std::regex_search(r.second, tdir, std::regex(R"(token dir (\S+?),)"));
  if(r.first != 0 || !got) {
    std::string et = error_tail(first.second);
    c.fail(pf("check --mode paper failed twice (rc %d, then rc %d)", first.first, r.first) + (got ? "" : ", no account line") +
           "; first error: " + (et.empty() ? "no output" : et));
  } else {
    if(have_first) c.note(pf("the first check failed (rc %d), the retry passed", first.first));
    c.note("check ok: " + pos_n + " positions, " + (ho ? orders[1].str() : std::string("?")) + " open orders, kill switch " + strip(pos_kill).substr(0, 60));
  }
  // the 2FA token (12/10/2026: in OSA's encrypted key store, never a file): its expiry and status from the trader's
  // check line "2FA token: expires E status S" / "2FA token: off"; a plain token.txt left from before fails (it is
  // never read here) and names the one-time migration
  (void)ht; (void)tdir;
  std::string plain = data_dir() + "/trading/webull/paper/token/token.txt";
  struct stat pst;
  std::smatch tm;
  if(::lstat(plain.c_str(), &pst) == 0 || r.second.find("ERROR_PLAIN_TOKEN") != std::string::npos)
    c.fail("a plain text 2FA token file is at " + plain + ": run automate/osa_webull_2fa_migrate.sh --dry-run, then without --dry-run");
  else if(r.second.find("ERROR_LOAD_TOKEN") != std::string::npos)
    c.fail("the 2FA token store cannot be opened (osa_keys.sh osa-keys: OSA_KEYS_DB_PASSWORD; osa_keystore token status webull/paper/token)");
  else if(std::regex_search(r.second, tm, std::regex(R"(2FA token: off)")))
    c.note("2FA off for the paper app: nothing expires");
  else if(std::regex_search(r.second, tm, std::regex(R"(2FA token: expires (\S*) status (\S*))"))) {
    std::string exp = strip(tm[1].str()), status = strip(tm[2].str());
    double v = !exp.empty() && std::all_of(exp.begin(), exp.end(), ::isdigit) ? std::atof(exp.c_str()) : 0;
    double e = v > 1e11 ? v / 1000.0 : v;
    double left = (e - now) / 3600.0;
    if(!e) c.fail("the 2FA token has no expiry");
    else if(left <= TOKEN_MIN_HOURS) c.fail(pf("2FA token expires in %.1f h (status %s)", left, status.empty() ? "?" : status.c_str()));
    else c.note(pf("2FA token %.0f h left (status %s, in the encrypted key store)", left, status.empty() ? "?" : status.c_str()));
  } else if(r.first == 0 && got) {
    c.note("no 2FA token line in the trader's check (an older trader build)");
  }
  if(c.fails.empty() && !c.notes.empty()) {
    std::string j;
    for(size_t i = 0; i < c.notes.size(); i++) j += (i ? "; " : "") + c.notes[i];
    c.notes = {j};
  }
  return c;
}
Check check_finviz(const std::string &repo) {
  Check c(8, "Finviz token");
  std::string keys = envne("OSA_READY_KEYS", repo + "/automate/osa_keys.sh");
  std::string q = "'" + std::regex_replace(keys, std::regex("'"), "'\\''") + "'";
  std::string script = "( unset FINVIZ_AUTH_TOKEN; source " + q + " finviz > /dev/null 2>&1; [ -n \"${FINVIZ_AUTH_TOKEN}\" ] ) > /dev/null 2>&1";
  auto r = run({"bash", "-c", script}, 90);
  if(r.first != 0) c.fail(pf("FINVIZ_AUTH_TOKEN not loaded from the EPDB (osa_keys.sh finviz, rc %d)", r.first));
  else c.note("FINVIZ_AUTH_TOKEN loads from the EPDB (value not shown)");
  return c;
}

// ---- 9 calendar, 10 disk, 11 news worker, 12 step runner ----
Check check_calendar(double now) {
  Check c(9, "calendar");
  std::string cn = envne("OSA_READY_CALENDAR_NOW");
  if(!cn.empty()) { bool ok; double v = strp(cn, ok); if(ok) now = v; }
  std::string etc = sub_dir("OSAetc", "etc"), cfg = etc + "/osa_sip_manager/config.json";
  struct stat st;
  if(stat(cfg.c_str(), &st) != 0) cfg = sub_dir("OSAvar", "var") + "/osa_sip_manager/config.json";
  J conf = J::object();
  if(stat(cfg.c_str(), &st) == 0 && (!read_json(cfg, conf) || !conf.is_object())) { c.fail("SIP manager config: " + cfg + " is not a JSON object"); return c; }
  time_t t = (time_t)std::floor(now);
  struct tm l;
  localtime_r(&t, &l);
  if(l.tm_hour >= 12) { l.tm_mday += 1; l.tm_hour = 12; l.tm_isdst = -1; time_t t2 = mktime(&l); localtime_r(&t2, &l); }
  char day[16], dname[8];
  strftime(day, sizeof day, "%Y-%m-%d", &l);
  strftime(dname, sizeof dname, "%a", &l);
  std::vector<std::string> holidays;
  if(conf.contains("holidays") && conf["holidays"].is_array()) for(auto &h : conf["holidays"]) if(h.is_string()) holidays.push_back(h);
  std::sort(holidays.begin(), holidays.end());
  if(holidays.empty() || holidays.back() < day) c.fail("the holiday list ends " + (holidays.empty() ? std::string("empty") : holidays.back()) + " (before " + day + ")");
  osacal::Closes table = osacal::merge(conf.contains("early_closes") ? nlohmann::json::parse(conf["early_closes"].dump()) : nlohmann::json());
  std::vector<int> days = {0, 1, 2, 3, 4};
  if(conf.contains("days") && conf["days"].is_array()) { days.clear(); for(auto &d : conf["days"]) if(d.is_number()) days.push_back(d.get<int>()); }
  int wd = (l.tm_wday + 6) % 7;
  if(std::find(days.begin(), days.end(), wd) == days.end()) c.warn(std::string(day) + " " + dname + " is not a trading day (weekend)");
  else if(std::find(holidays.begin(), holidays.end(), std::string(day)) != holidays.end()) c.warn(std::string(day) + " " + dname + " is a market holiday");
  else {
    int close = osacal::close_minute(day, table), ext = osacal::extended_end_minute(day, table);
    if(close < osacal::REGULAR_CLOSE)
      c.note(pf("%s %s is a HALF day: close %02d:%02d, extended end %02d:%02d", day, dname, close / 60, close % 60, ext / 60, ext % 60));
    else c.note(std::string(day) + " " + dname + " is a full trading day (04:00-20:00)");
  }
  return c;
}
Check check_disk() {
  Check c(10, "disk");
  auto r = run({"df", "-Pk", data_dir()}, 20);
  auto ls = split_lines(strip(r.second));
  std::vector<std::string> f;
  if(!ls.empty()) { std::stringstream ss(ls.back()); std::string w; while(ss >> w) f.push_back(w); }
  if(f.size() < 4 || f[3].empty() || !std::all_of(f[3].begin(), f[3].end(), ::isdigit)) { c.fail(pf("df failed (rc %d)", r.first)); return c; }
  double gb = std::atof(f[3].c_str()) * 1024.0 / GB;
  std::string t = pf("%.1f GB free on the osa_data file system", gb) + (gb > DISK_MIN_GB ? "" : pf(" (need over %d GB)", DISK_MIN_GB));
  (gb > DISK_MIN_GB ? c.notes : c.fails).push_back(t);
  return c;
}
Check check_news_worker() {
  Check c(11, "news worker");
  J st;
  std::string var = sub_dir("OSAvar", "var");
  if(read_json(var + "/osa_news_manager/state.json", st) && st.is_object() && st.contains("news_db") && st["news_db"].is_object()) {
    J n = st["news_db"];
    bool enabled = !(n.contains("enabled") && n["enabled"].is_boolean() && !n["enabled"].get<bool>());
    bool running = n.contains("running") && n["running"].is_boolean() && n["running"].get<bool>();
    if(!n.empty() && enabled) {
      if(n.contains("last_exit") && n["last_exit"] == 4 && !running)
        c.warn("osa_news_db exited 4 (20 failed passes in a row): restarting with a backoff (does not block trading)");
      else if(!running) c.warn("osa_news_db not running (last exit " + (n.contains("last_exit") ? n["last_exit"].dump() : std::string("None")) + "): restarting (does not block trading)");
    }
  }
  // the news manager's hot worker: osa_prod's C++ cpp/bin/osa_news_hot worker (osa_public's cpp_worker.py before 11/18)
  std::vector<long long> pids;
  std::string proc = proc_root();
  auto r = run({"pgrep", "-f", "osa_news_hot worker|osa_news/cpp_worker.py"}, 20);
  { std::stringstream ss(r.second); std::string w; while(ss >> w) if(std::all_of(w.begin(), w.end(), ::isdigit)) pids.push_back(std::stoll(w)); }
  if(pids.empty()) { c.fail("the news hot worker (osa_news_hot worker) is not running"); return c; }
  for(auto pid : pids) {
    bool ok;
    std::string s = slurp(proc + "/" + std::to_string(pid) + "/status", ok);
    std::smatch m;
    if(!ok || !std::regex_search(s, m, std::regex(R"((^|\n)VmRSS:\s*(\d+)\s*kB)"))) continue;
    double mb = std::atof(m[2].str().c_str()) / 1024.0;
    std::string t = pf("news hot worker pid %lld RSS %.0f MB", pid, mb) + (mb < RSS_MAX_MB ? "" : pf(" (limit %d MB)", RSS_MAX_MB));
    (mb < RSS_MAX_MB ? c.notes : c.fails).push_back(t);
  }
  if(c.notes.empty() && c.fails.empty()) c.fail("the news hot worker's RSS not readable");
  return c;
}
Check check_steps() {
  Check c(12, "step runner");
  std::string sdir = envne("OSA_STEPS_DIR", sub_dir("OSAetc", "etc") + "/osa_steps");
  J q;
  bool ok;
  std::string t = slurp(sdir + "/steps.json", ok);
  if(!ok) q = J{{"steps", J::array()}};
  else { try { q = J::parse(t); } catch(...) { c.fail("queue not readable: " + sdir + "/steps.json is not a steps queue"); return c; } }
  if(!q.is_object() || !q.contains("steps") || !q["steps"].is_array()) { c.fail("queue not readable: " + sdir + "/steps.json is not a steps queue"); return c; }
  std::vector<J> pending;
  for(auto &s : q["steps"]) if(s.value("status", "") == "pending") pending.push_back(s);
  std::stable_sort(pending.begin(), pending.end(), [](const J &a, const J &b) { return a.value("ts", 0.0) < b.value("ts", 0.0); });
  for(auto &s : pending) {
    std::string hm = fmt_local(s.value("ts", 0.0), "%H:%M");
    static const osacal::Closes closes = osacal::from_env();       // the windows move with an early close (review round 3)
    std::string w = osacal::in_no_switch(fmt_local(s.value("ts", 0.0), "%Y-%m-%d"), hm, closes);
    std::string step = s.value("step", "");
    if(!w.empty() && std::find(READ_ONLY_STEPS.begin(), READ_ONLY_STEPS.end(), step) == READ_ONLY_STEPS.end())
      c.fail("step " + s["id"].dump() + " " + step + " at " + s.value("time", "") + " is inside " + w);
  }
  std::string list;
  for(size_t i = 0; i < pending.size() && i < 5; i++) list += (i ? ", " : "") + pending[i].value("step", "") + " " + pending[i].value("time", "").substr(11);
  c.note(std::to_string(pending.size()) + " pending, none inside a no-switch window" + (pending.empty() ? "" : ": " + list));
  return c;
}

// ---- 13 data feeds, 14 last runs, 15 kill switches ----
Check check_feeds(bool skip) {
  Check c(13, "data feeds");
  if(skip) { c.warn("skipped (--no-network)"); return c; }
  std::vector<std::pair<std::string, std::string>> urls = {{"Yahoo", "https://query1.finance.yahoo.com/"}, {"Finviz", "https://finviz.com/robots.txt"},
                                                          {"Alpaca", "https://data.alpaca.markets/"}};
  std::string v = envne("OSA_READY_URLS");
  if(!v.empty()) {
    urls.clear();
    std::stringstream ss(v);
    std::string w;
    while(ss >> w) { size_t e = w.find('='); urls.push_back({w.substr(0, e), e == std::string::npos ? "" : w.substr(e + 1)}); }
  }
  std::string got;
  for(auto &u : urls) {
    auto r = run({"curl", "-sS", "-I", "-o", "/dev/null", "-m", "10", "-w", "%{http_code}", u.second}, 20);
    auto ls = split_lines(strip(r.second));
    std::string last = ls.empty() ? "000" : ls.back();
    std::string code = last.size() >= 3 ? last.substr(last.size() - 3) : last;
    bool dig = !code.empty() && std::all_of(code.begin(), code.end(), ::isdigit);
    if(!dig || code == "000") c.fail(pf("%s not reachable (curl rc %d)", u.first.c_str(), r.first));
    else if(code == "429") c.warn(u.first + " HTTP 429 (rate limited)");
    else got += (got.empty() ? "" : ", ") + u.first + " " + code;
  }
  c.note("reachable: " + got);
  return c;
}
Check check_last_runs(double now) {
  Check c(14, "last runs");
  std::string var = sub_dir("OSAvar", "var");
  std::vector<J> sip, cyc;
  for(auto &h : read_jsonl(var + "/osa_sip_manager/history.jsonl", 400))
    if(h.is_object() && h.contains("kind") && !h["kind"].is_null() && h["kind"] != "" && h.contains("end") && !h["end"].is_null()) sip.push_back(h);
  for(auto &h : read_jsonl(var + "/osa_sip_trader_manager/paper/history.jsonl", 3000)) if(h.is_object() && h.value("kind", "") == "cycle") cyc.push_back(h);
  for(int k = 0; k < 2; k++) {
    auto &rows = k == 0 ? sip : cyc;
    std::string label = k == 0 ? "SIP run" : "trader cycle";
    if(rows.empty()) {
      // 11/29/2026: the run histories are each node's own (the DRCM rsync leaves var/osa_sip_*manager out), so a backup
      // that has just taken over has none until its first run there: expected, not a failure
      struct stat pst;
      std::string hub = envne("OSA_OBJREPL_HUB", home() + "/osa_objrepl_hub");
      if(stat((hub + "/PROMOTED").c_str(), &pst) == 0) c.warn("no " + label + " on this node yet since its takeover (" + fmt_local((double)pst.st_mtime, "%m-%d %H:%M") + ")");
      else c.fail("no " + label + " in the history");
      continue;
    }
    J last = rows.back();
    double start = last.contains("start") && last["start"].is_number() ? last["start"].get<double>() : 0;
    std::string when = fmt_local(start, "%m-%d %H:%M");
    bool ok = last.value("result", "") == "ok" && (k == 0 || (last.contains("rc") && last["rc"] == 0));
    auto txt = [](const J &v) { return v.is_string() ? v.get<std::string>() : v.is_null() ? std::string("None") : v.dump(); };
    std::string text = "last " + label + " " + when + " " + txt(last.value("kind", J(nullptr))) + " " + txt(last.value("result", J(nullptr)));
    if(!ok) c.fail(text + " (rc " + txt(last.value("rc", J(nullptr))) + ")");
    else {
      c.note(text);
      double end = last.contains("end") && last["end"].is_number() ? last["end"].get<double>() : 0;
      if(now - end > 26 * 3600) c.warn("the last " + label + " is over 26 h old");
    }
  }
  return c;
}
Check check_kill() {
  Check c(15, "kill switches");
  std::string trading = data_dir() + "/trading";
  for(const char *n : {"KILL", "KILL_paper"}) {
    struct stat st;
    std::string p = trading + "/" + n;
    if(stat(p.c_str(), &st) == 0) {
      J info;
      std::string why = "manual";
      if(read_json(p, info) && info.is_object()) {
        if(info.contains("reason") && info["reason"].is_string() && !info["reason"].get<std::string>().empty()) why = info["reason"];
        else if(info.contains("category") && info["category"].is_string() && !info["category"].get<std::string>().empty()) why = info["category"];
      }
      c.fail(std::string(n) + " tripped (" + why.substr(0, 80) + ")");
    }
  }
  c.note("trading/KILL and trading/KILL_paper clear");
  return c;
}

// ---- 16 replication (gxObjRepl since gxrepl retired 11/19), 17 C++ choice, 18 program files, 19 config sync ----
struct Remote {
  bool reached = false, norepo = false;
  std::string head, gxrepl, host;
  long long applies_paused = -1, applies_on = -1;     // the standby's objrepl apply cron lines (review round 3)
  long long dirty = 0;
  J md5 = J::object(), backup = J::object(), sw = J::object(), choice = J::object();
  std::vector<std::string> fallback;
  long long btime = 0, hz = 100;
  std::vector<std::map<std::string, std::string>> procs;
  std::vector<J> records;
};
std::string remote_script(const std::string &repo, const std::string &d) {
  std::string s =
      "cd {r} 2>/dev/null || { echo NOREPO; exit 0; }; echo \"HEAD $(git rev-parse HEAD)\"; "
      "echo \"DIRTY $(git status --porcelain -uno | wc -l)\"; echo \"GXREPL $(pgrep -x gxrepl | head -1)\"; "
      "for f in cpp/bin/*; do [ -f \"$f\" ] && [ ! -L \"$f\" ] && echo \"MD5 $(nice -n 19 md5sum < \"$f\" | cut -c1-32) "
      "${f#cpp/bin/}\"; done; B=$(ls -d ~/backups/aws_cpp_bin_* 2>/dev/null | tail -1); "
      "[ -n \"$B\" ] && for f in \"$B\"/*; do [ -f \"$f\" ] && echo \"BMD5 $(md5sum < \"$f\" | cut -c1-32) ${f##*/}\"; done; "
      "for f in {d}/etc/osa_manager/*; do [ -f \"$f\" ] && echo \"SW ${f##*/} $(head -c 40 \"$f\" | head -1)\"; done; "
      "for f in {d}/var/osa_manager/*.choice; do [ -f \"$f\" ] && echo \"CH ${f##*/} $(head -c 40 \"$f\" | head -1)\"; done; "
      "for f in {d}/var/osa_manager/*.fallback; do [ -e \"$f\" ] && echo \"FB ${f##*/}\"; done; "
      "echo \"BTIME $(awk '/^btime/ {print $2}' /proc/stat) $(getconf CLK_TCK)\"; "
      "pe() { [ -n \"$2\" ] && [ -r /proc/$2/stat ] && grep -qa \"$3\" /proc/$2/cmdline 2>/dev/null || return; "
      "echo \"EXE $1 $2 $(awk '{print $22}' /proc/$2/stat) $(stat -L -c %Z /proc/$2/exe 2>/dev/null || echo 0) "
      "$(readlink /proc/$2/exe)\"; }; "
      "for x in \"SIP_manager osa_sip_manager osa_sip_manager\" "
      "\"trader_paper osa_sip_trader_manager/paper osa_sip_trader_manager\" "
      "\"news_manager osa_news_manager osa_news_manager\" "
      "\"regression_sip osa_regression_manager/sip osa_sip_regression_manager\" "
      "\"regression_sip_trader osa_regression_manager/sip_trader osa_sip_regression_manager\" "
      "\"hold_tam osa_hold_manager/tam osa_hold_manager\" \"hold_fam osa_hold_manager/fam osa_hold_manager\"; do set -- $x; "
      "pe $1 \"$(cat {d}/var/$2/manager.lock 2>/dev/null)\" $3; done; "
      "for x in \"feed market_feed\" \"main osa_core_eval\" \"market osa_market\"; do set -- $x; "
      "pe engine_$1 \"$(cat {d}/var/osa_core_engine/run/$1.pid 2>/dev/null)\" $2; done; "
      "for p in $(pgrep -x osa_ingest); do pe osa_ingest $p osa_ingest; done; "
      "for p in $(pgrep -x gxrepl); do pe gxrepl $p gxrepl; done; "
      "echo \"HOST $(hostname -s)\"; "
      "echo \"APPLIES $(crontab -l 2>/dev/null | grep -c '^#.*osa_objrepl.sh apply') $(crontab -l 2>/dev/null | grep -v '^[[:space:]]*#' | grep -c 'osa_objrepl.sh apply')\"; "
      // the file --record writes there (record_path; the older install_record.json files are open_stock's)
      "for R in ~/.config/osa_ready/osa_prod_install_record.json; do "
      "[ -f \"$R\" ] && { echo \"RECORD $R\"; cat \"$R\"; echo; echo ENDRECORD; }; done; true";
  s = std::regex_replace(s, std::regex("\\{r\\}"), repo);
  return std::regex_replace(s, std::regex("\\{d\\}"), d);
}
Remote parse_remote(const std::string &text) {
  Remote r;
  auto lines = split_lines(text);
  for(size_t i = 0; i < lines.size(); i++) {
    const std::string &line = lines[i];
    std::stringstream ss(line);
    std::string tag;
    ss >> tag;
    if(line == "NOREPO") r.norepo = true;
    else if(tag == "SW" || tag == "CH") {
      std::string name, word;
      ss >> name;
      ss >> word;
      if(tag == "CH" && name.size() > 7 && name.compare(name.size() - 7, 7, ".choice") == 0) name = name.substr(0, name.size() - 7);
      (tag == "SW" ? r.sw : r.choice)[name] = word;
    } else if(tag == "BTIME") { ss >> r.btime >> r.hz; }
    else if(tag == "EXE") {
      std::string label, pid, ticks, ctime, exe;
      ss >> label >> pid >> ticks >> ctime;
      std::getline(ss, exe);
      exe = strip(exe);
      if(!exe.empty()) r.procs.push_back({{"label", label}, {"pid", pid}, {"ticks", ticks}, {"ctime", ctime}, {"exe", exe}});
    } else if(tag == "FB") r.fallback.push_back(strip(line.substr(3)));
    else if(tag == "HEAD") r.head = strip(line.substr(5));
    else if(tag == "DIRTY") r.dirty = std::atoll(strip(line.substr(6)).c_str());
    else if(line.rfind("GXREPL", 0) == 0) r.gxrepl = strip(line.substr(6));
    else if(tag == "MD5" || tag == "BMD5") { std::string h, n; ss >> h; std::getline(ss, n); n = strip(n); if(!n.empty()) (tag == "MD5" ? r.md5 : r.backup)[n] = h; }
    else if(tag == "HOST") r.host = strip(line.substr(5));
    else if(tag == "APPLIES") ss >> r.applies_paused >> r.applies_on;
    else if(line == "RECORD" || line.rfind("RECORD ", 0) == 0) {
      size_t end = i + 1;
      while(end < lines.size() && lines[end] != "ENDRECORD") end++;
      std::string body;
      for(size_t k = i + 1; k < end; k++) body += lines[k] + "\n";
      try { r.records.push_back(J::parse(body)); } catch(...) { r.records.push_back(J()); }
    }
  }
  return r;
}
std::string drcm_backup_host(const std::string &me) {
  std::string found;
  for(std::string path : {envne("OSA_READY_DRCM_CFG", "/etc/drcm/my_cluster_conf/my_cluster_info.sh"),
                          envne("OSA_READY_DRCM_INFO_DIR", "/etc/drcm/my_cluster_info") + "/" + me + ".sh"}) {
    std::ifstream f(path);
    std::string l;
    static const std::regex re(R"(^\s*(?:export\s+)?BACKUP_FILESYSTEMS_HOST=["']?([^"'\s]*))");
    while(std::getline(f, l)) { std::smatch m; if(std::regex_search(l, m, re)) { found = m[1].str(); found = found.substr(0, found.find('.')); } }
  }
  return found.empty() ? "backup-host" : found;   // 12/06: the backup node standby (AWS retired)
}
struct Rep { long long gx_pid = 0; bool have_remote = false; bool peer_restricted = false; Remote remote; };
Check check_replication(double now, const GitInfo &gi, bool skip_remote, Rep &rep) {
  Check c(16, "replication");
  // gxrepl retired 11/19 10:09 (the owner: "The old gxrepl goes away"): the production databases replicate on DataReel 7.4
  // gxObjRepl, each primary root in $OSA_DATA/db/objrepl/NAME, every stream through osa_repl_mux out (port 2073) to the
  // backup standby. Checked here: each listed database's root (`objrepl check ROOT`), the mux out and send cron lines and
  // their running mux, and the last check-remote (06:15) result.
  (void)gi;
  std::string me = envne("OSA_READY_HOSTNAME", host_name());
  me = me.substr(0, me.find('.'));
  bool on_backup = me == drcm_backup_host(me);
  std::string host = envne("OSA_READY_SSH_HOST", on_backup ? "primary-drcm" : "backup");
  std::string data = data_dir(), bin = envne("OSA_READY_OBJREPL", repo_dir() + "/cpp/bin/objrepl");
  // 11/19 evening: ONE hub node per host (cpp/osa_oodb/osa_repl_hub.cpp): every database's writer spools its commits
  // to db/objrepl/spool/NAME, `osa_repl_hub primary` puts them in db/objrepl/hub and streams that one node on 2073
  auto jn = [](const std::vector<std::string> &v) { std::string s; for(size_t i = 0; i < v.size(); i++) s += (i ? ", " : "") + v[i]; return s; };
  std::string hub = data + "/db/objrepl/hub", hub_note;
  // the standby keeps no primary hub node or spools (its copy is ~/osa_objrepl_hub): those rows are the primary's only
  if(!on_backup) {
    struct stat st;
    if(stat((hub + "/objrepl.conf").c_str(), &st) != 0) c.fail("no hub node (" + hub + "/objrepl.conf): nothing replicates");
    else {
      auto r = run({bin, "check", hub}, 30);
      std::string first = strip(r.second.substr(0, r.second.find('\n')));
      if(r.first == 0 && first.rfind("OK", 0) == 0) hub_note = "hub " + first.substr(3, 90);
      else if(first.rfind("WARN", 0) == 0) { c.warn("hub: " + first.substr(0, 120)); hub_note = "hub WARN"; }
      else c.fail("hub: " + (first.empty() ? pf("objrepl check rc %d", r.first) : first.substr(0, 120)));
    }
  }
  std::vector<std::string> no_spool;
  std::ifstream fl(on_backup ? std::string() : data + "/flags/replicate");
  std::string line;
  while(std::getline(fl, line)) {
    line = strip(line.substr(0, line.find('#')));
    if(line.rfind("db/", 0) != 0) continue;
    std::string name = line.substr(3);
    struct stat st;
    if(stat((data + "/db/objrepl/spool/" + name).c_str(), &st) != 0) no_spool.push_back(name);
  }
  if(!no_spool.empty()) c.warn("listed in flags/replicate without a spool yet: " + jn(no_spool));
  // the cron lines and the running hub (flock files of osa_objrepl.sh hub primary / send)
  auto cr = run({"crontab", "-l"}, 20);
  bool hub_line = false, send_line = false;
  for(auto &l : split_lines(cr.second)) {
    std::string t = strip(l);
    if(t.empty() || t[0] == '#') continue;
    if(t.find("osa_objrepl.sh hub primary") != std::string::npos) hub_line = true;
    if(t.find("osa_objrepl.sh send") != std::string::npos) send_line = true;
  }
  if(!on_backup) {
    if(!hub_line) c.fail("no active osa_objrepl.sh hub primary cron line: nothing reaches the standby");
    if(!send_line) c.fail("no active osa_objrepl.sh send cron line (learning / forecast days)");
    std::string hubdir = envne("OSA_OBJREPL_HUB", home() + "/osa_objrepl_hub");
    int lfd = ::open((hubdir + "/hub.lock").c_str(), O_RDONLY | O_CLOEXEC);
    bool held = false;
    if(lfd >= 0) { if(::flock(lfd, LOCK_EX | LOCK_NB) != 0) held = true; else ::flock(lfd, LOCK_UN); ::close(lfd); }
    if(hub_line && !held) c.fail("osa_repl_hub primary is not running (" + hubdir + "/hub.lock free)");
  }
  // the last check-remote: each database's dump on the standby against the primary's
  std::string last_check;
  std::error_code ec;
  for(auto &e : fs::directory_iterator(data + "/logs", ec)) {
    std::string n = e.path().filename().string();
    if(n.rfind("osa_objrepl_check_remote_", 0) == 0 && n.size() > 5 && n.compare(n.size() - 5, 5, ".json") == 0 && n > fs::path(last_check).filename().string())
      last_check = e.path().string();
  }
  std::string remote_note = "no check-remote result yet";
  J cj;
  if(!last_check.empty() && read_json(last_check, cj) && cj.is_object()) {
    std::vector<std::string> diff;
    for(auto &d : cj.value("databases", J::array())) if(d.is_object() && !d.value("equal", false)) diff.push_back(d.value("db", std::string("?")));
    std::string day = cj.value("day", std::string("?"));
    if(!diff.empty()) c.warn("check-remote " + day + ": standby differs for " + jn(diff));
    // a result older than two days: the daily check-remote is not running (review round 3: the newest was 11/18 on 11/20)
    {
      struct stat cst;
      if(stat(last_check.c_str(), &cst) == 0 && now - (double)cst.st_mtime > 2 * 86400)
        c.fail("check-remote: the newest result (" + day + ") is more than two days old: the standby comparison is not running");
    }
    remote_note = "check-remote " + day + (diff.empty() ? ": standby equal" : pf(": %zu differ", diff.size()));
  }
  c.note((hub_note.empty() ? std::string("hub ?") : hub_note) + ", hub primary " + (hub_line ? "on" : "off") + ", " + remote_note);
  if(skip_remote || host == "none") { c.warn("backup side skipped"); return c; }
  // backup runs osa_prod (the owner 11/19: all PROD is C++, no osa_public): its checkout is compared with osa_prod's git-server/master
  std::string aws_repo = envne("OSA_READY_BACKUP_REPO", "~/git/osa_prod"), aws_data = envne("OSA_READY_BACKUP_DATA", "~/osa_data");
  if(on_backup) {
    // 11/29/2026: the backup reaches the primary only with the DRCM sync key, whose forced command (drcm_sync_gate.sh)
    // allows the file sync's own commands and refuses any other by design: a refused script is not an unreachable
    // peer. `true` is one it allows: it answering is the link check; the side by side checks run from the primary.
    auto t = run({"ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15", host, "true"}, 30);
    if(t.first == 0) {
      rep.peer_restricted = true;
      c.note("peer " + host + " answers over the DRCM sync key (its forced command allows the sync only, by design): the side by side checks run from the primary");
    } else c.warn(pf("peer %s does not answer over ssh (rc %d): the primary is down, or the DRCM tunnel is", host.c_str(), t.first));
    return c;
  }
  auto rr = run({"ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15", host, remote_script(aws_repo, aws_data)}, 90);
  std::string who = on_backup ? "peer (" + host + ")" : "backup";
  Remote rm;
  bool parsed = rr.first == 0;
  if(parsed) rm = parse_remote(rr.second);
  if(!parsed || (rm.head.empty() && !rm.norepo)) {
    if(on_backup) c.warn(pf("peer %s unreachable (failover?) over ssh (rc %d)", host.c_str(), rr.first));
    else c.fail(pf("backup (%s) not reachable over ssh (rc %d)", host.c_str(), rr.first));
    return c;
  }
  if(rm.norepo) { c.fail(who + " has no checkout"); return c; }
  rep.have_remote = true;
  rep.remote = rm;
  // the standby applies what the hub streams: paused (commented) apply lines mean its databases are not updated
  // (review round 3: the stream was current while every apply had been paused since 11/19)
  if(!on_backup && rm.applies_paused > 0)
    c.fail(pf("%s: %lld database apply line(s) paused in its crontab (%lld active): the standby databases are not updated", who.c_str(), rm.applies_paused, rm.applies_on));
  else if(!on_backup && rm.applies_on == 0) c.fail(who + ": no active osa_objrepl.sh apply line: the standby databases are not updated");
  // the git-server/master ref goes stale when a clone pushes: fetch it (refs only) before comparing
  std::string srv = server_remote(repo_dir());
  run({"git", "-C", repo_dir(), "fetch", "-q", srv, "master"}, 45);
  std::string want = git(repo_dir(), {"rev-parse", srv + "/master"});
  if(want == "\x01") want = "";
  if(!want.empty() && rm.head != want) c.fail(who + " HEAD " + rm.head.substr(0, 7) + " != osa_prod " + srv + "/master " + want.substr(0, 7));
  if(rm.dirty) c.fail(pf("%s checkout: %lld tracked file(s) changed", who.c_str(), rm.dirty));
  J own;
  for(auto &rec : rm.records)
    if(rec.is_object() && rec.contains("files") && !rec["files"].empty() &&
       (rec.contains("host") && rec["host"].is_string() ? rec["host"].get<std::string>() : rm.host) == rm.host) { own = rec; break; }
  std::string what;
  if(!own.is_null()) {
    Check sub(0, "");
    compare_record(own, rm.md5, sub);
    for(auto &f : sub.fails) c.fail(who + " cpp/bin: " + f);
    for(auto &w : sub.warns) c.warn(who + " cpp/bin: " + w);
    what = "its install record";
  } else {
    std::vector<std::string> diff;
    for(auto it = rm.backup.begin(); it != rm.backup.end(); ++it) if(!rm.md5.contains(it.key()) || rm.md5[it.key()] != it.value()) diff.push_back(it.key());
    std::sort(diff.begin(), diff.end());
    if(!diff.empty()) { std::string d; for(size_t i = 0; i < diff.size() && i < 6; i++) d += (i ? ", " : "") + diff[i]; c.fail(who + " cpp/bin differs from its rebuilt backup: " + d); }
    std::vector<std::string> other;
    for(auto &rec : rm.records) if(rec.is_object() && rec.contains("host") && rec["host"].is_string()) other.push_back(rec["host"]);
    std::string oj;
    for(size_t i = 0; i < other.size(); i++) oj += (i ? ", " : "") + other[i];
    c.warn("no install record of backup (" + (rm.host.empty() ? std::string("?") : rm.host) + "): run osa_premarket_ready.sh --record on backup" +
           (other.empty() ? "" : " (ignored the mirrored record of " + oj + ")") + pf("; %zu rebuilt programs checked against ~/backups/aws_cpp_bin_*", rm.backup.size()));
    what = "its rebuilt backup";
  }
  c.note(who + ": HEAD " + (rm.head.empty() ? std::string("?") : rm.head.substr(0, 7)) + " clean" + pf(", %zu programs match ", rm.md5.size()) + what);
  return c;
}
std::vector<std::string> choice_problems(const J &sw, const J &ch, const std::vector<std::string> &fb) {
  std::vector<std::string> out;
  if(!fb.empty()) { std::string j; for(size_t i = 0; i < fb.size(); i++) j += (i ? ", " : "") + fb[i]; out.push_back(".fallback: " + j); }
  std::vector<std::string> names;
  for(auto it = sw.begin(); it != sw.end(); ++it) if(it.value() == "cpp") names.push_back(it.key());
  std::sort(names.begin(), names.end());
  for(auto &n : names) {
    // osa_prod's wrappers start only the C++ manager and write no .choice (the file was the Python era's selector,
    // open_stock's osa_manager_select.sh): a missing one is fine, a choice that is not cpp is a Python manager running
    if(!ch.contains(n)) continue;
    std::string w = ch[n].is_string() ? ch[n].get<std::string>() : "";
    if(w.rfind("cpp", 0) != 0) out.push_back(n + ".choice is " + (ch.contains(n) ? "'" + w + "'" : std::string("missing")) + " (switch says cpp)");
  }
  return out;
}
Check check_choice(const Rep &rep) {
  Check c(17, "C++ choice");
  std::string etc = sub_dir("OSAetc", "etc") + "/osa_manager", var = sub_dir("OSAvar", "var") + "/osa_manager";
  J sw = J::object(), ch = J::object();
  std::vector<std::string> fb;
  std::error_code ec;
  for(auto &e : fs::directory_iterator(etc, ec)) if(e.is_regular_file()) { bool ok; sw[e.path().filename().string()] = first_word(e.path().string(), ok); }
  for(auto &e : fs::directory_iterator(var, ec)) {
    std::string n = e.path().filename().string();
    if(n.size() > 7 && n.compare(n.size() - 7, 7, ".choice") == 0) { bool ok; ch[n.substr(0, n.size() - 7)] = first_word(e.path().string(), ok); }
    if(n.size() > 9 && n.compare(n.size() - 9, 9, ".fallback") == 0) fb.push_back(n);
  }
  std::sort(fb.begin(), fb.end());
  for(auto &p : choice_problems(sw, ch, fb)) c.fail("ws " + p);
  int n_ws = 0;
  for(auto it = sw.begin(); it != sw.end(); ++it) if(it.value() == "cpp") n_ws++;
  if(!n_ws) c.warn("ws: no manager switch file says cpp");
  if(!rep.have_remote) { if(!rep.peer_restricted) c.warn("backup side not read (see check 16)"); c.note(pf("this node: %d C++ managers chose cpp, no .fallback%s", n_ws, rep.peer_restricted ? " (the peer is compared from the primary)" : "")); return c; }
  for(auto &p : choice_problems(rep.remote.sw, rep.remote.choice, rep.remote.fallback)) c.fail("backup " + p);
  int n_aws = 0;
  for(auto it = rep.remote.sw.begin(); it != rep.remote.sw.end(); ++it) if(it.value() == "cpp") n_aws++;
  c.note(pf("ws %d / backup %d C++ managers chose cpp, no .fallback on either", n_ws, n_aws));
  return c;
}
std::string program_problem(const std::string &label, const std::string &pid, const std::string &ticks, double ctime, const std::string &exe, long long btime, long long hz) {
  if(exe.empty()) return "";
  if(exe.size() > 10 && exe.compare(exe.size() - 10, 10, " (deleted)") == 0)
    return label + " pid " + pid + ": " + fs::path(exe.substr(0, exe.size() - 10)).filename().string() + " replaced after start (deleted)";
  double start = (double)btime + std::atof(ticks.c_str()) / (double)(hz ? hz : 100);
  if(btime && ctime > start + 2.0)
    return label + " pid " + pid + ": " + fs::path(exe).filename().string() + " changed " + fmt_local(ctime, "%m/%d %H:%M:%S") + " after its start " + fmt_local(start, "%m/%d %H:%M:%S");
  return "";
}
Check check_programs(const Rep &rep) {
  Check c(18, "program files");
  long long btime = 0, hz = sysconf(_SC_CLK_TCK);
  {
    std::ifstream f("/proc/stat");
    std::string l;
    while(std::getline(f, l)) if(l.rfind("btime", 0) == 0) btime = std::atoll(l.substr(6).c_str());
  }
  std::string var = sub_dir("OSAvar", "var");
  std::vector<std::pair<std::string, long long>> procs;
  for(auto &m : MANAGERS) {
    long long pid = lock_file_pid(var + "/" + m.sub + "/manager.lock", m.needle);
    if(!pid) continue;
    procs.push_back({m.label, pid});
    if(m.label == "news manager") {
      J kids;
      if(read_json(var + "/" + m.sub + "/children.json", kids) && kids.is_array())
        for(auto &k : kids)
          if(k.is_object() && k.value("tag", "") == "osa_ingest" && k.contains("pid") && k["pid"].is_number() && pid_alive(k["pid"].get<long long>()))
            procs.push_back({"osa_ingest", k["pid"].get<long long>()});
    }
  }
  for(auto &n : ENGINE_PROCS) { long long pid = engine_pid(var + "/osa_core_engine", n); if(pid) procs.push_back({"engine " + n, pid}); }
  if(rep.gx_pid && pid_alive(rep.gx_pid)) procs.push_back({"gxrepl", rep.gx_pid});
  for(auto &p : procs) {
    std::string base = "/proc/" + std::to_string(p.second);
    bool ok;
    std::string stat_t = slurp(base + "/stat", ok);
    char b[4096];
    ssize_t n = readlink((base + "/exe").c_str(), b, sizeof b - 1);
    if(!ok || n <= 0) continue;
    std::string exe(b, (size_t)n);
    std::string after = stat_t.substr(stat_t.rfind(')') + 1);
    std::stringstream ss(after);
    std::vector<std::string> f;
    std::string w;
    while(ss >> w) f.push_back(w);
    if(f.size() < 20) continue;
    struct stat st;
    double ctime = stat((base + "/exe").c_str(), &st) == 0 ? (double)st.st_ctim.tv_sec + st.st_ctim.tv_nsec / 1e9 : 0;
    std::string pr = program_problem(p.first, std::to_string(p.second), f[19], ctime, exe, btime, hz);
    if(!pr.empty()) c.fail("ws " + pr);
  }
  if(!rep.have_remote) { if(!rep.peer_restricted) c.warn("backup side not read (see check 16)"); c.note(pf("this node: %zu processes run the program they started with%s", procs.size(), rep.peer_restricted ? " (the peer is compared from the primary)" : "")); return c; }
  size_t counted = 0;
  for(auto &x : rep.remote.procs) {
    std::string label = x.at("label"), exe = x.at("exe");
    bool osa = exe.find("osa_prod/cpp/bin/") != std::string::npos;
    if((label == "gxrepl" || label == "osa_ingest") && !osa) continue;
    counted++;
    std::string lb = label;
    std::replace(lb.begin(), lb.end(), '_', ' ');
    std::string pr = program_problem(lb, x.at("pid"), x.at("ticks"), std::atof(x.at("ctime").c_str()), exe, rep.remote.btime, rep.remote.hz);
    if(!pr.empty()) c.fail("backup " + pr);
  }
  if(!rep.remote.btime) c.warn("backup boot time not read");
  c.note(pf("ws %zu / backup %zu processes run the program they started with", procs.size(), counted));
  return c;
}
Check check_config_sync(bool skip_remote) {
  Check c(19, "config sync");
  if(skip_remote || env_or("OSA_READY_SSH_HOST") == "none") { c.note("skipped (no remote)"); return c; }
  {
    // the backup is never the sync's source (osa_config_sync.sh runs on the primary, which holds the master copies);
    // its peer key allows the DRCM file sync only (11/29/2026): the comparison is the primary's check 19
    std::string me = envne("OSA_READY_HOSTNAME", host_name());
    me = me.substr(0, me.find('.'));
    if(me == drcm_backup_host(me)) { c.note("the backup: config sync runs from the primary (the source), compared there"); return c; }
  }
  std::string cmd = envne("OSA_READY_CONFIG_SYNC", repo_dir() + "/cpp/bin/osa_config_sync");   // osa_prod's own (not osa_public's)
  struct stat st;
  if(stat(cmd.c_str(), &st) != 0) { c.warn(cmd + " missing"); return c; }
  auto r = run({cmd, "diff", "--quiet"}, 120);
  std::vector<std::string> last;
  for(auto &l : split_lines(r.second)) if(l.rfind("== ", 0) == 0) last.push_back(l);
  if(r.first == 0) c.note(last.empty() ? "all same" : last.back().substr(3));
  else if(r.first == 1 && !last.empty()) {
    std::vector<std::string> rows;
    for(auto &l : split_lines(r.second)) {
      std::stringstream ss(l);
      std::string a, b;
      if(ss >> a >> b && (a == "SOURCE_NEWER" || a == "TARGET_NEWER" || a == "MISSING_TARGET")) rows.push_back(b);
    }
    std::string j;
    for(size_t i = 0; i < rows.size() && i < 4; i++) j += (i ? ", " : "") + rows[i];
    c.warn(last.back().substr(3) + ": " + j + (rows.size() > 4 ? " ..." : "") + "; sync after 20:05: automate/osa_config_sync.sh sync --run");
  } else c.warn(pf("osa_config_sync.sh diff rc %d", r.first));
  return c;
}

// ---- remedy, output ----
std::vector<std::string> remedy(const std::vector<Item> &items, const std::string &ct, bool dry) {
  std::vector<std::string> done;
  std::vector<std::string> labels;
  for(auto &i : items) if(!i.ok) labels.push_back(i.label);
  if(labels.empty()) return done;
  struct stat st;
  if(stat((sub_dir("OSAvar", "var") + "/osa_update/paused").c_str(), &st) == 0) { done.push_back("remedy: osa_update.sh has cron paused: no ensure run"); return done; }
  std::map<std::string, std::string> env;
  static const std::regex envre(R"(^([A-Z_][A-Z0-9_]*)=(.*)$)");
  for(auto &l : split_lines(ct)) {
    std::smatch m;
    std::string s = strip(l);
    if(std::regex_match(s, m, envre)) { std::string v = strip(m[2].str()); if(v.size() >= 2 && v.front() == '"' && v.back() == '"') v = v.substr(1, v.size() - 2); env[m[1].str()] = v; }
  }
  std::map<std::string, std::string> ensure;
  for(auto &m : MANAGERS) ensure[m.label] = m.ensure;
  ensure["core engine"] = "core engine";
  std::map<std::string, std::string> needles(ENSURE_LINES.begin(), ENSURE_LINES.end());
  auto lines = split_lines(ct);
  for(auto &label : labels) {
    if(!ensure.count(label)) { done.push_back("remedy: " + label + ": nothing to run (only a manager gets its ensure)"); continue; }
    std::string line = active_ensure_line(lines, needles[ensure[label]]);
    const osam::SupervisedJob *sj = line.empty() ? osam::supervised_job_for(needles[ensure[label]]) : nullptr;
    if(sj && sip_supervised().count(sj->needle)) {   // 12/04/2026: run by the SIP manager: its own command, once now
      if(dry) { done.push_back("remedy: " + label + ": DRY RUN would run its ensure (a SIP manager job)"); continue; }
      std::vector<std::string> argv;
      for(auto a : sj->argv) { auto p = a.find("{repo}"); if(p != std::string::npos) a.replace(p, 6, repo_dir()); argv.push_back(a); }
      auto r = run(argv, 180, &env);
      done.push_back(pf("remedy: %s: ensure ran (rc %d, a SIP manager job)", label.c_str(), r.first));
      continue;
    }
    if(line.empty()) { done.push_back("remedy: " + label + ": no active crontab ensure line (halted on purpose?): not run"); continue; }
    std::stringstream ss(line);
    std::string w, cmd;
    for(int k = 0; k < 5; k++) ss >> w;
    std::getline(ss, cmd);
    cmd = strip(cmd);
    if(dry) { done.push_back("remedy: " + label + ": DRY RUN would run its crontab ensure line"); continue; }
    auto r = run({"bash", "-c", cmd}, 180, &env);
    done.push_back(pf("remedy: %s: ensure ran (rc %d)", label.c_str(), r.first));
  }
  return done;
}
std::string summary(const std::vector<Check> &checks) {
  int p = 0, w = 0, f = 0;
  for(auto &c : checks) { auto l = c.level(); if(l == "PASS") p++; else if(l == "WARN") w++; else f++; }
  return pf("== %s: %d pass, %d warn, %d fail", f ? "NOT READY" : "READY", p, w, f);
}
std::string render(const std::vector<Check> &checks, double now, const std::vector<std::string> &extra) {
  std::string out = "=== OSA premarket readiness " + fmt_local(now, "%Y-%m-%d %H:%M:%S") + " ET on " + host_name() + "\n";
  for(auto &c : checks) out += pf("%-4s  %2d %-14s ", c.level().c_str(), c.num, c.name.c_str()) + c.detail() + "\n";
  for(auto &e : extra) out += e + "\n";
  return out + summary(checks) + "\n";
}
J result_doc(const std::vector<Check> &checks, double now, const std::vector<std::string> &extra, const std::vector<Check> *before) {
  J d = J::object();
  int p = 0, w = 0, f = 0;
  for(auto &c : checks) { auto l = c.level(); if(l == "PASS") p++; else if(l == "WARN") w++; else f++; }
  d["time"] = fmt_local(now, "%Y-%m-%d %H:%M:%S"); d["ts"] = now; d["host"] = host_name(); d["ready"] = f == 0;
  d["summary"] = summary(checks);
  d["counts"] = J{{"PASS", p}, {"WARN", w}, {"FAIL", f}};
  d["checks"] = J::array();
  for(auto &c : checks) d["checks"].push_back(c.as_dict());
  d["remedy"] = extra;
  if(before) { d["before_remedy"] = J::array(); for(auto &c : *before) d["before_remedy"].push_back(c.as_dict()); }
  return d;
}
}  // namespace

int main(int argc, char **argv) {
  if(envne("TZ").empty()) setenv("TZ", "America/New_York", 1);
  tzset();
  std::set<std::string> a;
  for(int i = 1; i < argc; i++) {
    std::string x = argv[i];
    static const std::set<std::string> ok = {"--json", "--record", "--remedy", "--dry-run", "--no-write", "--no-remote", "--no-network", "--no-broker"};
    if(x == "-h" || x == "--help") { std::cout << "usage: osa_premarket_ready.sh [--json] [--record] [--remedy] [--dry-run] [--no-write] [--no-remote] [--no-network] [--no-broker]\n"; return 0; }
    if(!ok.count(x)) { std::cerr << "osa_premarket_ready.sh: error: unrecognized arguments: " << x << "\n"; return 64; }
    a.insert(x);
  }
  if(a.count("--record")) return do_record();
  double now = now_ts();
  std::string repo = repo_dir();
  auto ct = run({"crontab", "-l"}, 20);
  std::string cts = ct.second;
  std::vector<Item> items;
  GitInfo gi;
  Rep rep;
  std::vector<Check> checks;
  {
    // a backup that has taken over (DRCM osaoca on this node: the copy hub's PROMOTED mark and the failover crontab)
    std::string hub = envne("OSA_OBJREPL_HUB", home() + "/osa_objrepl_hub");
    std::string ff = envne("OSA_READY_FAILOVER_CRONTAB", "/etc/cron.d/osa_oca_failover");
    struct stat pst, fst;
    if(stat((hub + "/PROMOTED").c_str(), &pst) == 0 && stat(ff.c_str(), &fst) == 0) {
      bool ok = false;
      std::string ftext = slurp(ff, ok);
      // the regression managers and the copy lines stay in datareel's own crontab on the backup: both are looked at
      if(ok && ct.first == 0) ftext += "\n" + cts;
      checks.push_back(check_crontab(ok ? &ftext : nullptr, ff + " + crontab -l"));
    } else {
      checks.push_back(check_crontab(ct.first == 0 ? &cts : nullptr));
    }
  }
  checks.push_back(check_managers(now, &items));
  checks.push_back(check_binaries(repo));
  checks.push_back(check_git(repo, gi));
  checks.push_back(check_cores());
  checks.push_back(check_paper_config(repo));
  checks.push_back(check_webull(repo, now, a.count("--no-broker") > 0));
  checks.push_back(check_finviz(repo));
  checks.push_back(check_calendar(now));
  checks.push_back(check_disk());
  checks.push_back(check_news_worker());
  checks.push_back(check_steps());
  checks.push_back(check_feeds(a.count("--no-network") > 0));
  checks.push_back(check_last_runs(now));
  checks.push_back(check_kill());
  checks.push_back(check_replication(now, gi, a.count("--no-remote") > 0, rep));
  checks.push_back(check_choice(rep));
  checks.push_back(check_programs(rep));
  checks.push_back(check_config_sync(a.count("--no-remote") > 0));
  std::vector<std::string> extra;
  std::vector<Check> before;
  bool have_before = false;
  if(a.count("--remedy")) {
    if(checks[1].level() == "FAIL") {
      extra = remedy(items, ct.first == 0 ? cts : "", a.count("--dry-run") > 0);
      bool ran = false;
      for(auto &e : extra) if(e.find("ensure ran") != std::string::npos) ran = true;
      if(ran) {
        double wait = std::atof(envne("OSA_READY_REMEDY_WAIT", "45").c_str()), deadline = real_now() + wait;
        Check again = check_managers(now_ts());
        while(again.level() == "FAIL" && real_now() < deadline) { sleep(3); again = check_managers(now_ts()); }
        before = checks;
        have_before = true;
        checks[1] = again;
        extra.push_back("remedy: check 2 before " + before[1].level() + " (" + before[1].detail() + "), after " + again.level());
      }
    } else extra = {"remedy: check 2 " + checks[1].level() + ": nothing to do"};
  }
  std::string text = render(checks, now, extra);
  J doc = result_doc(checks, now, extra, have_before ? &before : nullptr);
  if(!a.count("--no-write")) {
    std::string admin = sub_dir("OSAproc", "proc") + "/admin";
    write_atomic(admin + "/premarket_ready.json", sipinputs::py_dumps(doc, 1) + "\n");
    write_atomic(admin + "/premarket_ready.txt", text);
  }
  std::cout << (a.count("--json") ? sipinputs::py_dumps(doc, 1) + "\n" : text);
  return doc["ready"].get<bool>() ? 0 : 1;
}
