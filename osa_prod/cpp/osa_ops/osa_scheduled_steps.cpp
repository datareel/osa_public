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
// osa_scheduled_steps: one-shot OSA operations steps run by the system
// crontab, in C++ (the production twin of
// python/osa_sip/osa_sip/scheduled_steps.py: the same queue file, results,
// runner log, locks, rules and output; docs: automate/osa_scheduled_steps.sh).
//
//   osa_scheduled_steps add --at "YYYY-MM-DD HH:MM" --step NAME [--args "..."] [--note TEXT] [--late-ok MIN]
//                           [--timeout SEC] [--by NAME] [--allow-duplicate] [--dry-run]
//   osa_scheduled_steps list [--all] [--json]
//   osa_scheduled_steps cancel ID [--by NAME]
//   osa_scheduled_steps status [--json]
//   osa_scheduled_steps run [--dry-run]           cron, every minute
//   osa_scheduled_steps steps                     the step library
//
// Files: $OSAetc/osa_steps/steps.json (the queue), results/<id>.json|.log, runner.log; the locks in
// $OSAvar/osa_steps (steps.lock, run.lock); the step library <repo>/automate/osa_steps. OSA_STEPS_DIR /
// OSA_STEPS_VAR / OSA_STEPS_LIBRARY / OSA_STEPS_NOW / OSA_STEPS_BY as in the Python version.
// ----------------------------------------------------------- //
#include <dirent.h>
#include <fcntl.h>
#include <signal.h>
#include <sys/file.h>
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

#include "../osa_managers/market_calendar.h"
#include "nlohmann/json.hpp"
#include "py_json.h"
#include "sip_run_csv.h"

std::string sipinputs::py_float_repr(double x) { return siprun::py_repr(x); }

namespace {
using J = nlohmann::ordered_json;
namespace fs = std::filesystem;

const int GRACE_MIN = 10, DEFAULT_TIMEOUT = 600, WARN_DUE_MIN = 15;
const std::string RUNNER_LINE = "osa_scheduled_steps.sh run";

std::string env_or(const char *k, const std::string &d = "") { const char *v = getenv(k); return v && *v ? v : d; }
std::string home() { return env_or("HOME", ""); }
std::string repo_dir() { return env_or("OSA_REPO", home() + "/git/osa_prod"); }        // never osa_public
std::string data_dir() { return env_or("OSAdata", env_or("OSA_DATA", home() + "/osa_data")); }
std::string steps_dir() {
  if(!env_or("OSA_STEPS_DIR").empty()) return env_or("OSA_STEPS_DIR");
  std::string etc = env_or("OSAetc");
  return (etc.empty() ? data_dir() + "/etc" : etc) + "/osa_steps";
}
std::string var_dir() { return env_or("OSA_STEPS_VAR", env_or("OSAvar", data_dir() + "/var") + "/osa_steps"); }
std::string library_dir() { return env_or("OSA_STEPS_LIBRARY", repo_dir() + "/automate/osa_steps"); }

double strp(const std::string &text, const char *fmt, bool &ok) {
  struct tm t = {};
  const char *e = strptime(text.c_str(), fmt, &t);
  ok = e && *e == '\0';
  if(!ok) return 0;
  t.tm_isdst = -1;
  return (double)mktime(&t);
}
double now_ts() {
  std::string fake = env_or("OSA_STEPS_NOW");
  if(!fake.empty()) {
    bool ok;
    double t = strp(fake, "%Y-%m-%d %H:%M:%S", ok);
    if(ok) return t;
    t = strp(fake, "%Y-%m-%d %H:%M", ok);
    if(ok) return t;
    std::cout << "ERROR - OSA_STEPS_NOW is not YYYY-MM-DD HH:MM[:SS]: " << fake << "\n";
    exit(1);
  }
  struct timespec ts;
  clock_gettime(CLOCK_REALTIME, &ts);
  return (double)ts.tv_sec + ts.tv_nsec / 1e9;
}
std::string fmt_ts(double ts, bool seconds = false) {
  time_t t = (time_t)std::floor(ts);
  struct tm l;
  localtime_r(&t, &l);
  char b[32];
  strftime(b, sizeof b, seconds ? "%Y-%m-%d %H:%M:%S" : "%Y-%m-%d %H:%M", &l);
  return b;
}
J fmt_or_null(const J &ts, bool seconds) { return ts.is_number() ? J(fmt_ts(ts.get<double>(), seconds)) : J(nullptr); }
std::string in_no_switch(double ts) {          // the windows move with an early close (market_calendar.h; review round 3)
  static const osacal::Closes closes = osacal::from_env();
  std::string t = fmt_ts(ts);
  return osacal::in_no_switch(t.substr(0, 10), t.substr(11, 5), closes);
}
std::string pfmt(double x, int dec) { char b[64]; snprintf(b, sizeof b, "%.*f", dec, x); return b; }

// ---- the step library ----
std::vector<std::string> step_names() {
  std::vector<std::string> out;
  if(DIR *d = opendir(library_dir().c_str())) {
    while(dirent *e = readdir(d)) {
      std::string n = e->d_name;
      if(n.size() > 3 && n.compare(n.size() - 3, 3, ".sh") == 0 && n[0] != '_') out.push_back(n.substr(0, n.size() - 3));
    }
    closedir(d);
  }
  std::sort(out.begin(), out.end());
  return out;
}
struct Meta { long long late_ok = 0, timeout = DEFAULT_TIMEOUT, no_switch = 0; std::string about; bool ok = false; };
Meta step_meta(const std::string &name) {
  Meta m;
  std::ifstream f(library_dir() + "/" + name + ".sh");
  if(!f) return m;
  m.ok = true;
  static const std::regex re(R"(^# STEP_([A-Z_]+)=(.*)$)");
  std::string line;
  while(std::getline(f, line)) {
    std::smatch mm;
    if(!std::regex_match(line, mm, re)) continue;
    std::string key = mm[1].str(), v = mm[2].str();
    for(auto &c : key) c = (char)std::tolower((unsigned char)c);
    size_t a = v.find_first_not_of(" \t"), b = v.find_last_not_of(" \t");
    v = a == std::string::npos ? "" : v.substr(a, b - a + 1);
    if(key == "late_ok" || key == "timeout" || key == "no_switch") {
      char *end;
      long long x = strtoll(v.c_str(), &end, 10);
      if(!v.empty() && *end == '\0') (key == "late_ok" ? m.late_ok : key == "timeout" ? m.timeout : m.no_switch) = x;
    } else if(key == "about") m.about = v;
  }
  return m;
}

// ---- the queue ----
struct Locked {
  int fd = -1;
  bool held = false;
  Locked(const std::string &name, bool block) {
    std::error_code ec;
    fs::create_directories(var_dir(), ec);
    std::string p = var_dir() + "/" + name;
    fd = open(p.c_str(), O_RDWR | O_CREAT | O_APPEND, 0644);
    if(fd < 0) return;
    if(flock(fd, LOCK_EX | (block ? 0 : LOCK_NB)) != 0) { close(fd); fd = -1; return; }
    held = true;
    if(ftruncate(fd, 0) == 0) {
      std::string s = std::to_string(getpid()) + " " + fmt_ts((double)time(nullptr), true) + "\n";
      if(write(fd, s.c_str(), s.size()) < 0) {}
    }
  }
  ~Locked() { if(fd >= 0) { flock(fd, LOCK_UN); close(fd); } }
};

std::string queue_path(const std::string &sdir) { return sdir + "/steps.json"; }
bool load_queue(const std::string &sdir, J &q, std::string &err) {
  std::string path = queue_path(sdir);
  std::ifstream f(path);
  if(!f) { q = J{{"version", 1}, {"next_id", 1}, {"steps", J::array()}}; return true; }
  std::stringstream ss;
  ss << f.rdbuf();
  try { q = J::parse(ss.str()); } catch(...) { err = path + " is not a steps queue"; return false; }
  if(!q.is_object() || !q.contains("steps") || !q["steps"].is_array()) { err = path + " is not a steps queue"; return false; }
  if(!q.contains("next_id")) {
    long long m = 0;
    for(auto &s : q["steps"]) m = std::max(m, s.value("id", 0LL));
    q["next_id"] = 1 + m;
  }
  return true;
}
void write_json(const std::string &path, const J &data) {
  std::error_code ec;
  fs::create_directories(fs::path(path).parent_path(), ec);
  std::string tmp = path + ".tmp." + std::to_string(getpid());
  int fd = open(tmp.c_str(), O_WRONLY | O_CREAT | O_TRUNC, 0644);
  if(fd < 0) return;
  std::string text = sipinputs::py_dumps(data, 1) + "\n";
  if(write(fd, text.c_str(), text.size()) < 0) {}
  fsync(fd);
  close(fd);
  rename(tmp.c_str(), path.c_str());
}
void save_queue(const J &q, const std::string &sdir) { write_json(queue_path(sdir), q); }
void event(const std::string &text, const std::string &sdir) {
  std::string line = fmt_ts(now_ts(), true) + " " + text;
  std::cout << line << "\n" << std::flush;
  std::error_code ec;
  fs::create_directories(sdir, ec);
  FILE *h = fopen((sdir + "/runner.log").c_str(), "a");
  if(h) { fputs((line + "\n").c_str(), h); fclose(h); }
}
J *find(J &q, const std::string &sid) {
  for(auto &s : q["steps"]) if(s.contains("id") && (s["id"].is_string() ? s["id"].get<std::string>() : s["id"].dump()) == sid) return &s;
  return nullptr;
}
std::string who() { return env_or("OSA_STEPS_BY", env_or("SUDO_USER", env_or("USER", "unknown"))); }
std::string join_args(const J &a) {
  std::string o;
  if(a.is_array()) for(auto &x : a) o += (o.empty() ? "" : " ") + (x.is_string() ? x.get<std::string>() : x.dump());
  return o;
}
std::string sstr(const J &s, const char *k) { return s.contains(k) && s[k].is_string() ? s[k].get<std::string>() : ""; }
double sts(const J &s) { return s.contains("ts") && s["ts"].is_number() ? s["ts"].get<double>() : 0; }

// shlex.split (POSIX): quotes and backslashes
bool shlex_split(const std::string &s, std::vector<std::string> &out, std::string &err) {
  std::string cur;
  bool in = false;
  char q = 0;
  for(size_t i = 0; i < s.size(); i++) {
    char c = s[i];
    if(q == '\'') { if(c == '\'') q = 0; else cur += c; continue; }
    if(q == '"') {
      if(c == '"') q = 0;
      else if(c == '\\' && i + 1 < s.size() && (s[i + 1] == '"' || s[i + 1] == '\\' || s[i + 1] == '$' || s[i + 1] == '`')) cur += s[++i];
      else cur += c;
      continue;
    }
    if(c == '\'' || c == '"') { q = c; in = true; continue; }
    if(c == '\\') { if(i + 1 < s.size()) { cur += s[++i]; in = true; } else { err = "No escaped character"; return false; } continue; }
    if(std::isspace((unsigned char)c)) { if(in) { out.push_back(cur); cur.clear(); in = false; } continue; }
    cur += c;
    in = true;
  }
  if(q) { err = "No closing quotation"; return false; }
  if(in) out.push_back(cur);
  return true;
}

void print_table(const std::vector<J> &steps) {
  printf("%4s  %-16s  %-13s  %-9s  %-10s  %s\n", "ID", "TIME (ET)", "STEP", "STATUS", "BY", "ARGS / NOTE");
  for(auto &s : steps) {
    std::string extra = join_args(s.value("args", J::array()));
    std::string note = sstr(s, "note"), reason = sstr(s, "reason");
    if(!note.empty()) extra = (extra.empty() ? "# " : extra + "  # ") + note;
    if(!reason.empty()) extra += "  [" + reason + "]";
    std::string id = s["id"].is_string() ? s["id"].get<std::string>() : s["id"].dump();
    printf("%4s  %-16s  %-13s  %-9s  %-10s  %s\n", id.c_str(), sstr(s, "time").c_str(), sstr(s, "step").c_str(),
           sstr(s, "status").c_str(), sstr(s, "added_by").substr(0, 10).c_str(), extra.c_str());
  }
  if(steps.empty()) printf("(no steps)\n");
  fflush(stdout);
}

std::string read_crontab(bool &ok) {
  ok = false;
  FILE *p = popen("crontab -l 2>/dev/null", "r");
  if(!p) return "";
  std::string out;
  char buf[4096];
  size_t n;
  while((n = fread(buf, 1, sizeof buf, p)) > 0) out.append(buf, n);
  pclose(p);
  ok = true;
  return out;
}
// 12/04/2026: the production SIP manager runs the runner every minute in place of its crontab line
// (cpp/osa_managers/supervised_jobs.h): its state.json "supervised" names it then
bool runner_by_sip_manager() {
  std::ifstream in(env_or("OSAvar", data_dir() + "/var") + "/osa_sip_manager/state.json");
  if(!in) return false;
  J st = J::parse(in, nullptr, false);
  if(!st.is_object() || !st.contains("supervised") || !st["supervised"].is_array()) return false;
  for(auto &n : st["supervised"]) if(n.is_string() && n.get<std::string>() == RUNNER_LINE) return true;
  return false;
}
bool runner_line_active(const std::string &ct) {
  std::stringstream ss(ct);
  std::string l;
  while(std::getline(ss, l)) {
    size_t a = l.find_first_not_of(" \t");
    if(l.find(RUNNER_LINE) != std::string::npos && !(a != std::string::npos && l[a] == '#')) return true;
  }
  return runner_by_sip_manager();
}

std::vector<std::string> preconditions(const J &s, const std::string *ct, const std::string &data) {
  std::vector<std::string> p;
  Meta m = step_meta(sstr(s, "step"));
  if(!m.ok) return {"the step script " + sstr(s, "step") + ".sh is not in " + library_dir()};
  std::string w = in_no_switch(sts(s));
  if(m.no_switch && !w.empty()) p.push_back("its time is inside the no-switch window " + w + " (it will refuse)");
  struct stat st;
  if(stat((env_or("OSAvar", data + "/var") + "/osa_update/paused").c_str(), &st) == 0) p.push_back("osa_update.sh has cron paused (the runner line will not run)");
  if(ct) {
    if(!runner_line_active(*ct)) p.push_back("no active \"" + RUNNER_LINE + "\" crontab line (and the SIP manager does not run it)");
    std::vector<std::string> args;
    for(auto &x : s.value("args", J::array())) args.push_back(x.is_string() ? x.get<std::string>() : x.dump());
    std::string tag = "all";
    auto it = std::find(args.begin(), args.end(), "--tag");
    if(it != args.end() && it + 1 != args.end()) tag = *(it + 1);
    std::regex halt_re(std::string("^#HALT_") + (tag == "all" ? std::string("[A-Za-z0-9_]+") : std::regex_replace(tag, std::regex(R"([.^$|()\[\]{}*+?\\])"), "\\$&")) + "# ");
    bool halted = false, ensure = false;
    std::stringstream ss(*ct);
    std::string l;
    while(std::getline(ss, l)) {
      if(std::regex_search(l, halt_re, std::regex_constants::match_continuous)) halted = true;
      size_t a = l.find_first_not_of(" \t");
      if(l.find("osa_sip_trader_manager.sh --mode paper ensure") != std::string::npos && !(a != std::string::npos && l[a] == '#')) ensure = true;
      if(l.find("osa_trader_manager.sh --mode paper ensure") != std::string::npos && !(a != std::string::npos && l[a] == '#')) ensure = true;
    }
    if(sstr(s, "step") == "resume_paper" && !halted)
      p.push_back("no #HALT_" + (tag == "all" ? std::string("<tag>") : tag) + "# crontab line to remove (already resumed?)");
    if(sstr(s, "step") == "halt_paper" && !ensure) p.push_back("no active paper trader ensure line to halt (already halted?)");
  }
  return p;
}

struct Row { std::string level, check, detail; };
std::vector<Row> status_rows(double now, const std::string *ct) {
  std::string data = data_dir(), sdir = steps_dir();
  std::vector<Row> rows;
  J q;
  std::string err;
  if(!load_queue(sdir, q, err)) return {{"WARN", "scheduled steps: queue not readable", err}};
  std::vector<J> pending;
  for(auto &s : q["steps"]) if(sstr(s, "status") == "pending") pending.push_back(s);
  std::stable_sort(pending.begin(), pending.end(), [](const J &a, const J &b) { return sts(a) < sts(b); });
  for(auto &s : pending) {
    double mins = (sts(s) - now) / 60.0;
    std::string when = mins >= 0 ? "in " + pfmt(mins, 0) + " min" : pfmt(-mins, 0) + " min late";
    std::string id = s["id"].dump();
    rows.push_back({"INFO", "scheduled step " + id + " " + sstr(s, "step") + " at " + sstr(s, "time") + " ET (" + when + ")", sstr(s, "note")});
    if(mins <= WARN_DUE_MIN) {
      auto p = preconditions(s, ct, data);
      if(!p.empty()) {
        std::string d;
        for(size_t i = 0; i < p.size(); i++) d += (i ? "; " : "") + p[i];
        rows.push_back({"WARN", "scheduled step " + id + " " + sstr(s, "step") + " due " + when + ": preconditions", d});
      }
    }
  }
  if(!pending.empty() && ct && !runner_line_active(*ct))
    rows.push_back({"WARN", "scheduled steps: " + std::to_string(pending.size()) + " pending, no active \"" + RUNNER_LINE + "\" crontab line",
                    "nothing will run them: merge automate/osa_models_prod.crontab (osa_update.sh --crontab)"});
  for(auto &s : q["steps"])
    if(sstr(s, "status") == "running") {
      double started = s.contains("start_ts") && s["start_ts"].is_number() ? s["start_ts"].get<double>() : sts(s);
      long long to = s.contains("timeout") && s["timeout"].is_number() && s["timeout"].get<double>() ? (long long)s["timeout"].get<double>() : DEFAULT_TIMEOUT;
      if(now - started > to + 300)
        rows.push_back({"WARN", "scheduled step " + s["id"].dump() + " " + sstr(s, "step") + " running for " + pfmt((now - started) / 60.0, 0) + " min",
                        "past its timeout: a stuck runner?"});
    }
  std::vector<J> bad;
  for(auto &s : q["steps"]) {
    std::string st = sstr(s, "status");
    double e = s.contains("end_ts") && s["end_ts"].is_number() && s["end_ts"].get<double>() ? s["end_ts"].get<double>() : sts(s);
    if((st == "missed" || st == "failed") && e >= now - 86400) bad.push_back(s);
  }
  std::stable_sort(bad.begin(), bad.end(), [](const J &a, const J &b) { return sts(a) < sts(b); });
  for(auto &s : bad)
    rows.push_back({"FAIL", "scheduled step " + s["id"].dump() + " " + sstr(s, "step") + " " + sstr(s, "status") + " (at " + sstr(s, "time") + " ET)",
                    sstr(s, "reason") + " - " + sdir + "/results/" + s["id"].dump() + ".log"});
  if(bad.empty()) rows.push_back({"PASS", "scheduled steps: none missed or failed in 24 h", std::to_string(pending.size()) + " pending"});
  return rows;
}

// ---- running a step ----
struct Exec { int rc; std::string status, reason; double start, end; };
Exec execute(const J &s, const std::string &sdir) {
  std::string step = sstr(s, "step"), script = library_dir() + "/" + step + ".sh", results = sdir + "/results";
  std::error_code ec;
  fs::create_directories(results, ec);
  std::string id = s["id"].dump();
  std::string log_path = results + "/" + id + ".log";
  auto real_now = []() { struct timespec t; clock_gettime(CLOCK_REALTIME, &t); return (double)t.tv_sec + t.tv_nsec / 1e9; };
  double start = real_now();                         // time.time(): the real clock, as the Python runner
  long long timeout = s.contains("timeout") && s["timeout"].is_number() && s["timeout"].get<double>() ? (long long)s["timeout"].get<double>() : DEFAULT_TIMEOUT;
  FILE *log = fopen(log_path.c_str(), "a");
  if(!log) return {126, "failed", "cannot open the log", start, real_now()};
  fprintf(log, "=== step %s %s %s (queued for %s ET by %s) start %s timeout %lld s\n", id.c_str(), step.c_str(), join_args(s.value("args", J::array())).c_str(),
          sstr(s, "time").c_str(), s.contains("added_by") && s["added_by"].is_string() ? s["added_by"].get<std::string>().c_str() : "None",
          fmt_ts(start, true).c_str(), timeout);
  fflush(log);
  struct stat st;
  if(stat(script.c_str(), &st) != 0 || !S_ISREG(st.st_mode)) {
    fprintf(log, "ERROR - no step script %s\n", script.c_str());
    fclose(log);
    return {127, "failed", "no step script", start, real_now()};
  }
  pid_t pid = fork();
  if(pid == 0) {
    setsid();
    int fd = fileno(log);
    dup2(fd, 1); dup2(fd, 2);
    int fi = open("/dev/null", O_RDONLY);
    if(fi >= 0) dup2(fi, 0);
    setenv("OSA_STEP_ID", id.c_str(), 1); setenv("OSA_STEP_NAME", step.c_str(), 1);
    setenv("OSA_STEP_RESULTS", results.c_str(), 1); setenv("OSA_STEP_TIME", sstr(s, "time").c_str(), 1);
    std::vector<std::string> argv = {"bash", script};
    for(auto &a : s.value("args", J::array())) argv.push_back(a.is_string() ? a.get<std::string>() : a.dump());
    std::vector<char *> a;
    for(auto &x : argv) a.push_back(const_cast<char *>(x.c_str()));
    a.push_back(nullptr);
    execvp("bash", a.data());
    _exit(126);
  }
  if(pid < 0) { fprintf(log, "ERROR - cannot start %s: fork failed\n", script.c_str()); fclose(log); return {126, "failed", "cannot start: fork failed", start, real_now()}; }
  int status = 0, rc;
  std::string reason;
  double t0 = real_now();
  bool timed_out = false;
  while(true) {
    pid_t r = waitpid(pid, &status, WNOHANG);
    if(r == pid) break;
    if(real_now() - t0 >= (double)timeout) { timed_out = true; break; }
    usleep(20000);
  }
  if(timed_out) {
    for(auto sw : std::vector<std::pair<int, int>>{{SIGTERM, 15}, {SIGKILL, 5}}) {
      kill(-pid, sw.first);
      bool gone = false;
      for(int i = 0; i < sw.second * 5; i++) { if(waitpid(pid, &status, WNOHANG) == pid) { gone = true; break; } usleep(200000); }
      if(gone) break;
    }
    rc = 124;
    reason = "timeout after " + std::to_string(timeout) + " s";
  } else {
    rc = WIFEXITED(status) ? WEXITSTATUS(status) : -WTERMSIG(status);
    reason = rc == 0 ? "" : "exit " + std::to_string(rc);
  }
  double end = real_now();
  fprintf(log, "=== step %s end %s rc %d (%.0f s)\n", id.c_str(), fmt_ts(end, true).c_str(), rc, end - start);
  fclose(log);
  return {rc, rc == 0 ? "done" : "failed", reason, start, end};
}

void write_result(const J &s, const std::string &sdir, const J &rc, const J &start, const J &end) {
  std::string results = sdir + "/results", id = s["id"].dump();
  J summary = nullptr;
  std::ifstream f(results + "/" + id + ".summary.txt");
  if(f) { std::stringstream ss; ss << f.rdbuf(); summary = ss.str(); }
  char host[256] = {0};
  gethostname(host, sizeof host - 1);
  std::string h = host;
  h = h.substr(0, h.find('.'));
  J r = J::object();
  r["id"] = s["id"]; r["step"] = s["step"]; r["args"] = s.value("args", J::array()); r["time"] = s["time"]; r["note"] = s.value("note", J(""));
  r["added_by"] = s.value("added_by", J(nullptr)); r["status"] = s["status"]; r["reason"] = s.value("reason", J("")); r["rc"] = rc;
  r["start"] = start.is_number() && start.get<double>() ? fmt_or_null(start, true) : J(nullptr);
  r["end"] = end.is_number() && end.get<double>() ? fmt_or_null(end, true) : J(nullptr);
  r["host"] = h; r["log"] = results + "/" + id + ".log"; r["summary"] = summary;
  write_json(results + "/" + id + ".json", r);
}

std::string host_short() { char host[256] = {0}; gethostname(host, sizeof host - 1); std::string h = host; return h.substr(0, h.find('.')); }

int cmd_run(bool dry) {
  std::string sdir = steps_dir();
  Locked run("run.lock", false);
  if(!run.held) {
    std::cout << fmt_ts(now_ts(), true) << " another runner holds " << var_dir() << "/run.lock: nothing done this minute\n";
    return 0;
  }
  int failures = 0;
  std::set<std::string> done_ids;
  while(true) {
    double now = now_ts();
    J step;
    bool have = false;
    {
      Locked lk("steps.lock", true);
      J q;
      std::string err;
      if(!load_queue(sdir, q, err)) { std::cout << "ERROR - " << err << "\n"; return 1; }
      bool changed = false;
      for(auto &s : q["steps"])
        if(sstr(s, "status") == "running" && !dry) {
          s["status"] = "failed"; s["reason"] = "interrupted (the runner stopped while it ran; not re-run)";
          s["end"] = fmt_ts(now, true); s["end_ts"] = now;
          write_result(s, sdir, nullptr, s.value("start_ts", J(nullptr)), now);
          event("failed " + s["id"].dump() + " " + sstr(s, "step") + ": " + sstr(s, "reason"), sdir);
          changed = true;
          failures++;
        }
      std::vector<J *> order;
      for(auto &s : q["steps"]) order.push_back(&s);
      std::stable_sort(order.begin(), order.end(), [](J *a, J *b) {
        if(sts(*a) != sts(*b)) return sts(*a) < sts(*b);
        return (*a)["id"].get<long long>() < (*b)["id"].get<long long>();
      });
      std::vector<J *> due;
      for(J *sp : order) {
        J &s = *sp;
        if(sstr(s, "status") != "pending" || sts(s) > now || done_ids.count(s["id"].dump())) continue;
        double late = (now - sts(s)) / 60.0;
        long long allowed = GRACE_MIN + (s.contains("late_ok") && s["late_ok"].is_number() ? (long long)s["late_ok"].get<double>() : 0);
        if(late > (double)allowed) {
          if(dry) {
            std::cout << "DRY RUN - would mark step " << s["id"].dump() << " " << sstr(s, "step") << " (at " << sstr(s, "time") << ") missed: "
                      << pfmt(late, 0) << " min late, window " << allowed << " min\n";
            continue;
          }
          s["status"] = "missed";
          s["reason"] = "not started within " + std::to_string(allowed) + " min of " + sstr(s, "time") + " ET (" + pfmt(late, 0) + " min late): not run late";
          s["end"] = fmt_ts(now, true); s["end_ts"] = now;
          write_result(s, sdir, nullptr, nullptr, nullptr);
          event("missed " + s["id"].dump() + " " + sstr(s, "step") + ": " + sstr(s, "reason"), sdir);
          changed = true;
          failures++;
        } else due.push_back(sp);
      }
      if(dry) {
        for(J *sp : due) {
          J &s = *sp;
          std::cout << "DRY RUN - would run step " << s["id"].dump() << " " << sstr(s, "step") << " " << join_args(s.value("args", J::array()))
                    << " (at " << sstr(s, "time") << " ET, " << pfmt((now - sts(s)) / 60.0, 0) << " min late, timeout " << s.value("timeout", J(nullptr)).dump() << " s)\n";
        }
        if(due.empty()) std::cout << "DRY RUN - no step due at " << fmt_ts(now) << " ET\n";
        return 0;
      }
      if(!due.empty()) {
        J &s = *due[0];
        s["status"] = "running";
        s["start"] = fmt_ts(now, true); s["start_ts"] = now;
        s["pid"] = (long long)getpid(); s["host"] = host_short();
        step = s;
        have = true;
        changed = true;
      }
      if(changed) save_queue(q, sdir);
    }
    if(!have) return failures ? 1 : 0;
    event("running " + step["id"].dump() + " " + sstr(step, "step") + " " + join_args(step.value("args", J::array())) + " (queued for " + sstr(step, "time") +
          " ET by " + (step.contains("added_by") && step["added_by"].is_string() ? step["added_by"].get<std::string>() : "None") + ")", sdir);
    Exec r = execute(step, sdir);
    done_ids.insert(step["id"].dump());
    J s;
    {
      Locked lk("steps.lock", true);
      J q;
      std::string err;
      if(!load_queue(sdir, q, err)) { std::cout << "ERROR - " << err << "\n"; return 1; }
      J *p = find(q, step["id"].dump());
      if(!p) return 1;
      (*p)["status"] = r.status; (*p)["reason"] = r.reason; (*p)["rc"] = r.rc;
      (*p)["end"] = fmt_ts(r.end, true); (*p)["end_ts"] = r.end;
      p->erase("pid");
      s = *p;
      save_queue(q, sdir);
    }
    write_result(s, sdir, r.rc, r.start, r.end);
    event(r.status + " " + s["id"].dump() + " " + sstr(s, "step") + " rc " + std::to_string(r.rc) + " (" + pfmt(r.end - r.start, 0) + " s)" +
          (r.reason.empty() ? "" : ": " + r.reason), sdir);
    if(r.status != "done") failures++;
  }
}

int usage() {
  std::cout << "usage: osa_scheduled_steps.sh {add,list,cancel,status,run,steps} ...\n";
  return 64;
}
}  // namespace

int main(int argc, char **argv) {
  if(env_or("TZ").empty()) setenv("TZ", "America/New_York", 1);
  tzset();
  if(argc < 2) return usage();
  std::string cmd = argv[1];
  std::map<std::string, std::string> opt;
  std::set<std::string> flags;
  std::vector<std::string> pos;
  for(int i = 2; i < argc; i++) {
    std::string a = argv[i];
    if(a == "--all" || a == "--json" || a == "--dry-run" || a == "--allow-duplicate") flags.insert(a);
    else if(a.rfind("--", 0) == 0) {
      size_t eq = a.find('=');
      if(eq != std::string::npos) opt[a.substr(0, eq)] = a.substr(eq + 1);
      else if(i + 1 < argc) opt[a] = argv[++i];
      else return usage();
    } else pos.push_back(a);
  }
  std::string sdir = steps_dir();
  if(cmd == "add") {
    if(!opt.count("--at") || !opt.count("--step")) return usage();
    auto names = step_names();
    std::string step = opt["--step"];
    if(std::find(names.begin(), names.end(), step) == names.end()) {
      std::string l;
      for(auto &n : names) l += (l.empty() ? "" : ", ") + n;
      std::cout << "ERROR - no step " << step << " in " << library_dir() << " (steps: " << (l.empty() ? "none" : l) << ")\n";
      return 64;
    }
    bool ok;
    std::string at = opt["--at"];
    size_t a0 = at.find_first_not_of(" \t"), a1 = at.find_last_not_of(" \t");
    double ts = strp(a0 == std::string::npos ? "" : at.substr(a0, a1 - a0 + 1), "%Y-%m-%d %H:%M", ok);
    if(!ok) { std::cout << "ERROR - --at must be \"YYYY-MM-DD HH:MM\" (US Eastern): " << at << "\n"; return 64; }
    Meta m = step_meta(step);
    double now = now_ts();
    if(ts < now - 60) { std::cout << "ERROR - " << at << " is in the past (now " << fmt_ts(now) << "); a step is never queued to run late\n"; return 1; }
    std::string w = in_no_switch(ts);
    if(m.no_switch && !w.empty()) {
      std::cout << "ERROR - " << step << " at " << at << " is inside the no-switch window " << w << " ET; the step would refuse. Pick another time.\n";
      return 1;
    }
    std::vector<std::string> sa;
    std::string err;
    if(!shlex_split(opt.count("--args") ? opt["--args"] : "", sa, err)) { std::cout << "ERROR - --args: " << err << "\n"; return 64; }
    if(std::find(sa.begin(), sa.end(), "--dry-run") != sa.end()) std::cout << "NOTE  - the step gets --dry-run: it will only show what it would do\n";
    J rec = J::object();
    rec["id"] = nullptr; rec["time"] = fmt_ts(ts); rec["ts"] = ts; rec["step"] = step;
    rec["args"] = J::array();
    for(auto &x : sa) rec["args"].push_back(x);
    rec["note"] = opt.count("--note") ? opt["--note"] : "";
    rec["added_by"] = opt.count("--by") && !opt["--by"].empty() ? opt["--by"] : who();
    rec["added"] = fmt_ts(now, true);
    rec["late_ok"] = opt.count("--late-ok") ? std::atoll(opt["--late-ok"].c_str()) : m.late_ok;
    rec["timeout"] = opt.count("--timeout") ? std::atoll(opt["--timeout"].c_str()) : m.timeout;
    rec["status"] = "pending";
    {
      Locked lk("steps.lock", true);
      J q;
      if(!load_queue(sdir, q, err)) { std::cout << "ERROR - " << err << "\n"; return 1; }
      for(auto &s : q["steps"])
        if(sstr(s, "status") == "pending" && sstr(s, "step") == step && std::fabs(sts(s) - ts) < 60 && s.value("args", J::array()) == rec["args"] &&
           !flags.count("--allow-duplicate")) {
          std::cout << "ERROR - the same step is already queued: id " << s["id"].dump() << " at " << sstr(s, "time") << " (--allow-duplicate to add it anyway)\n";
          return 1;
        }
      rec["id"] = q["next_id"];
      if(flags.count("--dry-run")) { std::cout << "DRY RUN - would queue:\n" << sipinputs::py_dumps(rec, 1) << "\n"; return 0; }
      q["next_id"] = q["next_id"].get<long long>() + 1;
      q["steps"].push_back(rec);
      save_queue(q, sdir);
    }
    std::string args_txt = join_args(rec["args"]);
    event("added " + rec["id"].dump() + " " + step + " at " + rec["time"].get<std::string>() + " ET by " + rec["added_by"].get<std::string>() +
          (args_txt.empty() ? "" : " args " + args_txt) + (rec["note"].get<std::string>().empty() ? "" : " note: " + rec["note"].get<std::string>()), sdir);
    std::cout << "queued step " << rec["id"].dump() << ": " << step << " at " << rec["time"].get<std::string>() << " ET (missed if not started by "
              << fmt_ts(ts + 60 * (GRACE_MIN + rec["late_ok"].get<long long>())) << " ET)\n";
    return 0;
  }
  if(cmd == "cancel") {
    if(pos.empty()) return usage();
    J s;
    {
      Locked lk("steps.lock", true);
      J q;
      std::string err;
      if(!load_queue(sdir, q, err)) { std::cout << "ERROR - " << err << "\n"; return 1; }
      J *p = find(q, pos[0]);
      if(!p) { std::cout << "ERROR - no step " << pos[0] << "\n"; return 1; }
      if(sstr(*p, "status") != "pending") { std::cout << "ERROR - step " << pos[0] << " is " << sstr(*p, "status") << ": only a pending step can be cancelled\n"; return 1; }
      (*p)["status"] = "cancelled";
      (*p)["cancelled"] = fmt_ts(now_ts(), true);
      (*p)["cancelled_by"] = opt.count("--by") && !opt["--by"].empty() ? opt["--by"] : who();
      s = *p;
      save_queue(q, sdir);
    }
    event("cancelled " + s["id"].dump() + " " + sstr(s, "step") + " (was at " + sstr(s, "time") + ") by " + sstr(s, "cancelled_by"), sdir);
    return 0;
  }
  if(cmd == "list") {
    J q;
    std::string err;
    if(!load_queue(sdir, q, err)) { std::cout << "ERROR - " << err << "\n"; return 1; }
    double now = now_ts();
    std::vector<J> steps;
    for(auto &s : q["steps"])
      if(flags.count("--all") || sstr(s, "status") == "pending" || sstr(s, "status") == "running" || sts(s) >= now - 7 * 86400) steps.push_back(s);
    std::stable_sort(steps.begin(), steps.end(), [](const J &a, const J &b) {
      if(sts(a) != sts(b)) return sts(a) < sts(b);
      return a["id"].get<long long>() < b["id"].get<long long>();
    });
    if(flags.count("--json")) {
      J a = J::array();
      for(auto &s : steps) a.push_back(s);
      std::cout << sipinputs::py_dumps(a, 1) << "\n";
    } else print_table(steps);
    return 0;
  }
  if(cmd == "status") {
    double now = now_ts();
    J q;
    std::string err;
    if(!load_queue(sdir, q, err)) { std::cout << "ERROR - " << err << "\n"; return 1; }
    bool ok;
    std::string ct = read_crontab(ok);
    auto rows = status_rows(now, ok ? &ct : nullptr);
    std::vector<J> pending, recent;
    for(auto &s : q["steps"]) {
      if(sstr(s, "status") == "pending") pending.push_back(s);
      else if(sts(s) >= now - 86400) recent.push_back(s);
    }
    auto by_ts = [](const J &a, const J &b) { return sts(a) < sts(b); };
    std::stable_sort(pending.begin(), pending.end(), by_ts);
    std::stable_sort(recent.begin(), recent.end(), by_ts);
    if(flags.count("--json")) {
      J d = J::object();
      d["now"] = fmt_ts(now, true); d["dir"] = sdir;
      d["pending"] = J::array(); for(auto &s : pending) d["pending"].push_back(s);
      d["last_24h"] = J::array(); for(auto &s : recent) d["last_24h"].push_back(s);
      d["rows"] = J::array();
      for(auto &r : rows) d["rows"].push_back(J{{"level", r.level}, {"check", r.check}, {"detail", r.detail}});
      std::cout << sipinputs::py_dumps(d, 1) << "\n";
    } else {
      std::cout << "queue " << queue_path(sdir) << " (now " << fmt_ts(now, true) << " ET)\n-- pending\n" << std::flush;
      print_table(pending);
      std::cout << "-- last 24 h\n" << std::flush;
      print_table(recent);
      std::cout << "-- check\n";
      for(auto &r : rows) {
        char b[8];
        snprintf(b, sizeof b, "%-4s", r.level.c_str());
        std::cout << b << "  " << r.check << ((!r.detail.empty() && (r.level == "WARN" || r.level == "FAIL")) ? ": " + r.detail : "") << "\n";
      }
    }
    for(auto &r : rows) if(r.level == "WARN" || r.level == "FAIL") return 1;
    return 0;
  }
  if(cmd == "run") return cmd_run(flags.count("--dry-run") > 0);
  if(cmd == "steps") {
    for(auto &n : step_names()) {
      Meta m = step_meta(n);
      printf("%-14s late_ok %3lld min  timeout %5lld s  %s%s\n", n.c_str(), m.late_ok, m.timeout, m.no_switch ? "no-switch windows  " : "", m.about.c_str());
    }
    return 0;
  }
  return usage();
}
