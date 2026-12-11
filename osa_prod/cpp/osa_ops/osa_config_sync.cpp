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
// osa_config_sync: the manual config sync between the two cluster nodes, in C++ (osa_prod loads no osa_public code:
// the owner 11/19). The production version of osa_public's python/osa_sip/osa_sip/config_sync.py: the same manifest
// (automate/osa_config_sync.manifest), commands, rows, refusals, staging / backup / rename and exit codes.
//
//   osa_config_sync [diff] [--from here|peer|workstation|aws] [--json] [--quiet]
//   osa_config_sync sync|push [--from ...] [--only GLOB]... [--run] [--force]
//
// The SOURCE is the active node (automate/drtrade_node_gate.sh says yes); --from overrides. sync is a dry run unless
// --run, refused 04:00-20:00 on weekdays (to 17:00 on a 13:00 early close) and in the no-switch windows of the market
// calendar (market_calendar.h: they move with an early close) unless --force, TARGET_NEWER files held unless
// --force; files go to the target as PATH.sync_new, the target's file is backed up to ~/backups/config_sync_<stamp>/,
// then each staged file is renamed over its target (a pair back to back). Only paths, sizes, md5s and times are
// printed or logged. Log: $OSAlogs/osa_config_sync.log. Exit: 0 same / sync ok, 1 differences or a failure,
// 3 refused, 64 usage. Tests: OSA_CONFIG_SYNC_HOME / OSA_CONFIG_SYNC_PEER_HOME (a local folder is the peer),
// OSA_CONFIG_SYNC_ACTIVE=here|peer|both|none, OSA_CONFIG_SYNC_NOW="YYYY-mm-dd HH:MM", OSA_CONFIG_SYNC_HOSTNAME.
// ----------------------------------------------------------- //
#include <fcntl.h>
#include <fnmatch.h>
#include <glob.h>
#include <poll.h>
#include <signal.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <unistd.h>

#include <algorithm>
#include <chrono>
#include <cstdio>
#include <cstring>
#include <ctime>
#include <fstream>
#include <iostream>
#include <map>
#include <set>
#include <sstream>
#include <string>
#include <vector>

#include "market_calendar.h"   // the day's no-switch windows and close (as osa_calendar no-switch)

static std::string env_or(const char *k, const std::string &d = "") { const char *v = getenv(k); return v && *v ? v : d; }
static std::string HOME_() { return env_or("OSA_CONFIG_SYNC_HOME", env_or("HOME")); }
static const char *PRIMARY_HOST = "primary-host";

static std::string this_host() {
  std::string h = env_or("OSA_CONFIG_SYNC_HOSTNAME");
  if(!h.empty()) return h;
  char b[256] = {0};
  gethostname(b, sizeof b - 1);
  std::string s = b;
  return s.substr(0, s.find('.'));
}
static std::string repo() {
  std::string r = env_or("OSA_REPO");
  if(!r.empty()) return r;
  char buf[4096];
  ssize_t n = readlink("/proc/self/exe", buf, sizeof buf - 1);
  if(n <= 0) return HOME_() + "/git/osa_prod";
  buf[n] = 0;
  std::string p = buf;
  for(int i = 0; i < 3; i++) p = p.substr(0, p.rfind('/'));
  return p;
}
static std::string shq(const std::string &s) {         // shlex.quote
  if(!s.empty() && s.find_first_not_of("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789@%+=:,./-_") == std::string::npos) return s;
  std::string o = "'";
  for(char c : s) { if(c == '\'') o += "'\"'\"'"; else o += c; }
  return o + "'";
}

// ---- a child process with stdin / stdout / stderr captured -------------------------------------------------------
struct Run { int rc = -1; std::string out, err; };
static Run run_argv(const std::vector<std::string> &argv, const std::string &input, double timeout, const std::vector<std::string> &env_set = {}) {
  Run r;
  int in[2], out[2], er[2];
  if(pipe(in) || pipe(out) || pipe(er)) return r;
  pid_t pid = fork();
  if(pid == 0) {
    dup2(in[0], 0); dup2(out[1], 1); dup2(er[1], 2);
    for(int fd : {in[0], in[1], out[0], out[1], er[0], er[1]}) close(fd);
    for(auto &e : env_set) putenv(const_cast<char *>(e.c_str()));
    std::vector<char *> a;
    for(auto &s : argv) a.push_back(const_cast<char *>(s.c_str()));
    a.push_back(nullptr);
    execvp(a[0], a.data());
    _exit(127);
  }
  close(in[0]); close(out[1]); close(er[1]);
  signal(SIGPIPE, SIG_IGN);
  size_t sent = 0;
  if(input.empty()) { close(in[1]); in[1] = -1; }
  else fcntl(in[1], F_SETFL, O_NONBLOCK);
  auto t0 = std::chrono::steady_clock::now();
  bool o_open = true, e_open = true;
  char buf[65536];
  while(o_open || e_open || in[1] >= 0) {
    std::vector<pollfd> p;
    if(o_open) p.push_back({out[0], POLLIN, 0});
    if(e_open) p.push_back({er[0], POLLIN, 0});
    if(in[1] >= 0) p.push_back({in[1], POLLOUT, 0});
    poll(p.data(), p.size(), 200);
    for(auto &x : p) {
      if(x.fd == in[1] && (x.revents & (POLLOUT | POLLERR | POLLHUP))) {
        ssize_t w = write(in[1], input.data() + sent, input.size() - sent);
        if(w > 0) sent += (size_t)w;
        if(w < 0 || sent >= input.size()) { close(in[1]); in[1] = -1; }
      } else if(x.revents & (POLLIN | POLLHUP | POLLERR)) {
        ssize_t n = read(x.fd, buf, sizeof buf);
        if(n <= 0) { if(x.fd == out[0]) o_open = false; else e_open = false; }
        else (x.fd == out[0] ? r.out : r.err).append(buf, (size_t)n);
      }
    }
    if(std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count() > timeout) { kill(pid, SIGKILL); break; }
  }
  if(in[1] >= 0) close(in[1]);
  close(out[0]); close(er[0]);
  int st = 0;
  waitpid(pid, &st, 0);
  r.rc = WIFEXITED(st) ? WEXITSTATUS(st) : -1;
  return r;
}

// ---- sides: here (this node) or peer (over ssh, or a local folder in tests) --------------------------------------
struct Side {
  std::string name, host, base;          // base: a local folder (here, or a test peer)
  bool local() const { return !base.empty(); }
  std::string label() const { return name == "here" ? "here (" + this_host() + ")" : "peer (" + (host.empty() ? base : host) + ")"; }
  Run run(const std::string &script, const std::vector<std::string> &args = {}, const std::string &input = "", double timeout = 300, bool env_home = true) const {
    if(local()) {
      std::vector<std::string> argv = {"bash", "-c", script, "osa_config_sync"};
      for(auto &a : args) argv.push_back(a);
      std::vector<std::string> env;
      if(env_home) env.push_back("HOME=" + base);
      return run_argv(argv, input, timeout, env);
    }
    std::string cmd = "bash -c " + shq(script) + " osa_config_sync";
    for(auto &a : args) cmd += " " + shq(a);
    return run_argv({"ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15", host, cmd}, input, timeout);
  }
};

static const char *STAT = R"SH(
cd "$HOME" || exit 1
while IFS= read -r p; do
    if [ -f "$p" ]; then
        printf '%s\t%s %s\n' "$p" "$(md5sum < "$p" | cut -d' ' -f1)" "$(stat -c '%s %Y %a' "$p")"
    else
        printf '%s\t-\n' "$p"
    fi
done
)SH";
static const char *GATE = R"SH(
G="$HOME/git/osa_prod/automate/drtrade_node_gate.sh"
[ -x "$G" ] || { echo unknown; exit 0; }
DRTRADE_GATE_LOG=/dev/null "$G" > /dev/null 2>&1 && echo active || echo standby
)SH";
static const char *TAR = R"SH(
cd "$HOME" || exit 1
exec tar -c -p -f - --transform 's/$/.sync_new/' "$@"
)SH";
static const char *APPLY = R"SH(
set -u
cd "$HOME" || exit 1
STAMP="$1"; shift
B="$HOME/backups/config_sync_$STAMP"
rc=0
mkdir -p "$B" && (umask 077; tar -x -p -f -) || exit 1
for g in "$@"; do
    IFS='|' read -r -a P <<< "$g"
    for p in "${P[@]}"; do
        [ -f "$p.sync_new" ] || { echo "MISSING_STAGED $p"; rc=1; continue 2; }
        if [ -f "$p" ]; then
            mkdir -p "$B/$(dirname "$p")" && cp -p "$p" "$B/$p" || { echo "BACKUP_FAILED $p"; rc=1; continue 2; }
        fi
    done
    for p in "${P[@]}"; do
        mkdir -p "$(dirname "$p")" && mv -f "$p.sync_new" "$p" && echo "SYNCED $p" || { echo "RENAME_FAILED $p"; rc=1; }
    done
done
echo "BACKUP $B"
exit $rc
)SH";
static const char *CHECK = R"SH(
D="$HOME/git/osa_prod/automate/drsecrets.sh"
[ -x "$D" ] || { echo "no drsecrets.sh"; exit 1; }
"$D" check 2>&1
)SH";

struct St { bool have = false; std::string md5, mode; long long size = 0, mtime = 0; };
static std::vector<std::string> lines(const std::string &t) {
  std::vector<std::string> o;
  std::istringstream is(t);
  std::string l;
  while(std::getline(is, l)) o.push_back(l);
  return o;
}
static std::string strip(std::string s) {
  size_t a = s.find_first_not_of(" \t\r\n");
  if(a == std::string::npos) return "";
  size_t b = s.find_last_not_of(" \t\r\n");
  return s.substr(a, b - a + 1);
}
static std::map<std::string, St> stats(const Side &side, const std::vector<std::string> &rels) {
  std::string in;
  for(auto &r : rels) in += r + "\n";
  Run p = side.run(STAT, {}, in, 120);
  if(p.rc != 0) throw std::runtime_error(side.label() + ": stat rc " + std::to_string(p.rc) + ": " + strip(p.err).substr(0, 200));
  std::map<std::string, St> out;
  for(auto &l : lines(p.out)) {
    size_t t = l.find('\t');
    if(t == std::string::npos) continue;
    std::string rel = l.substr(0, t), rest = l.substr(t + 1);
    St s;
    if(rest != "-" && !rest.empty()) {
      std::istringstream is(rest);
      is >> s.md5 >> s.size >> s.mtime >> s.mode;
      s.have = true;
    }
    out[rel] = s;
  }
  return out;
}
static std::string gate_state(const Side &side) {
  std::string forced = env_or("OSA_CONFIG_SYNC_ACTIVE");
  if(!forced.empty()) return (forced == side.name || forced == "both") ? "active" : "standby";
  Run p = side.run(GATE, {}, "", 60, false);
  std::string s = strip(p.out);
  return s.empty() ? "unknown" : s;
}

// ---- manifest ---------------------------------------------------------------------------------------------------
struct Entry { std::string kind; std::vector<std::string> paths; };
static void parse_manifest(const std::string &path, std::vector<Entry> &entries, std::vector<std::string> &never) {
  std::ifstream f(path);
  if(!f) throw std::runtime_error("[Errno 2] No such file or directory: '" + path + "'");
  std::string line;
  int n = 0;
  while(std::getline(f, line)) {
    n++;
    line = strip(line.substr(0, line.find('#')));
    if(line.empty()) continue;
    std::istringstream is(line);
    std::vector<std::string> w;
    std::string x;
    while(is >> x) w.push_back(x);
    if(w[0] == "never" && w.size() == 2) never.push_back(w[1]);
    else if(w[0] == "file" && w.size() == 2) entries.push_back({"file", {w[1]}});
    else if(w[0] == "pair" && w.size() == 3) entries.push_back({"pair", {w[1], w[2]}});
    else throw std::runtime_error(path + " line " + std::to_string(n) + ": bad entry");
  }
}
static bool is_never(const std::string &rel, const std::vector<std::string> &never) {
  for(auto &g : never) if(fnmatch(g.c_str(), rel.c_str(), 0) == 0) return true;
  return false;
}
static std::vector<std::string> list_glob(const Side &side, const std::string &pattern) {
  std::vector<std::string> out;
  if(side.local()) {
    glob_t g;
    if(glob((side.base + "/" + pattern).c_str(), 0, nullptr, &g) == 0) {
      for(size_t i = 0; i < g.gl_pathc; i++) {
        struct stat st;
        if(stat(g.gl_pathv[i], &st) == 0 && S_ISREG(st.st_mode)) out.push_back(std::string(g.gl_pathv[i]).substr(side.base.size() + 1));
      }
      globfree(&g);
    }
    std::sort(out.begin(), out.end());
    return out;
  }
  Run p = side.run("cd \"$HOME\" && for f in " + pattern + "; do [ -f \"$f\" ] && echo \"$f\"; done; true", {}, "", 60);
  for(auto &l : lines(p.out)) if(!l.empty()) out.push_back(l);
  std::sort(out.begin(), out.end());
  return out;
}
static void expand(const std::vector<Entry> &entries, const std::vector<std::string> &never, const Side &source, const Side &target,
                   std::vector<Entry> &groups, std::vector<std::string> &refused) {
  for(auto &e : entries) {
    if(e.kind == "pair") {
      bool bad = false;
      for(auto &p : e.paths) if(is_never(p, never)) bad = true;
      if(bad) for(auto &p : e.paths) refused.push_back(p);
      else groups.push_back(e);
      continue;
    }
    const std::string &p = e.paths[0];
    std::vector<std::string> rels;
    if(p.find_first_of("*?[") != std::string::npos) {
      std::set<std::string> u;
      for(auto &x : list_glob(source, p)) u.insert(x);
      for(auto &x : list_glob(target, p)) u.insert(x);
      rels.assign(u.begin(), u.end());
    } else rels = {p};
    for(auto &rel : rels) { if(is_never(rel, never)) refused.push_back(rel); else groups.push_back({"file", {rel}}); }
  }
  std::sort(refused.begin(), refused.end());
  refused.erase(std::unique(refused.begin(), refused.end()), refused.end());
}

struct Row { std::string path, kind, state; std::vector<std::string> group; St source, target; };
static std::vector<Row> compare(const Side &source, const Side &target, const std::vector<Entry> &groups) {
  std::vector<std::string> rels;
  for(auto &g : groups) for(auto &r : g.paths) rels.push_back(r);
  auto s = stats(source, rels), t = stats(target, rels);
  std::vector<Row> rows;
  for(auto &g : groups)
    for(auto &r : g.paths) {
      St a = s[r], b = t[r];
      if(!a.have && !b.have) continue;
      std::string st = !a.have ? "MISSING_SOURCE" : !b.have ? "MISSING_TARGET" : a.md5 == b.md5 ? "SAME" : b.mtime > a.mtime ? "TARGET_NEWER" : "SOURCE_NEWER";
      rows.push_back({r, g.kind, st, g.paths, a, b});
    }
  for(auto &r : rows)                      // a pair is as new as its newest file
    if(r.kind == "pair" && r.state == "SOURCE_NEWER")
      for(auto &x : rows) if(x.group == r.group && x.state == "TARGET_NEWER") { r.state = "TARGET_NEWER"; break; }
  return rows;
}
static std::string fmt_t(long long t) {
  if(!t) return "-";
  time_t x = (time_t)t;
  struct tm l;
  localtime_r(&x, &l);
  char b[32];
  strftime(b, sizeof b, "%m-%d %H:%M", &l);
  return b;
}
static void print_rows(const std::vector<Row> &rows, bool quiet) {
  for(auto &r : rows) {
    if(quiet && r.state == "SAME") continue;
    auto sz = [](const St &x) { return x.have ? std::to_string(x.size) : std::string("-"); };
    auto md = [](const St &x) { return x.have ? x.md5.substr(0, 8) : std::string("-"); };
    std::printf("%-14s %-56s source %7s %s %s  target %7s %s %s\n", r.state.c_str(), r.path.c_str(), sz(r.source).c_str(), md(r.source).c_str(),
                fmt_t(r.source.have ? r.source.mtime : 0).c_str(), sz(r.target).c_str(), md(r.target).c_str(), fmt_t(r.target.have ? r.target.mtime : 0).c_str());
  }
}
static void logline(const std::string &l) {
  std::string d = env_or("OSAlogs", HOME_() + "/osa_data/logs");
  mkdir(d.c_str(), 0755);
  std::ofstream f(d + "/osa_config_sync.log", std::ios::app);
  time_t t = time(nullptr);
  struct tm lt;
  localtime_r(&t, &lt);
  char b[32];
  strftime(b, sizeof b, "%Y-%m-%d %H:%M:%S", &lt);
  if(f) f << b << " " << l << "\n";
}
// The refusal windows follow the market calendar (market_calendar.h, as osa_calendar no-switch and the trader manager):
// the day's no-switch windows (03:50-04:15, 09:25-09:35, 15:50-16:05, 19:45-20:05; on an early close day the close and
// after-hours ones move with the close: 12:50-13:05 and 16:45-17:05 on a 13:00 close), and on a weekday the trading
// hours from 04:00 to the end of after hours (20:00, or 17:00 on a 13:00 close). The early closes: the built-in NYSE
// list with the SIP manager config's "early_closes" over it (osacal::from_env).
static std::string window_refusal() {
  struct tm t{};
  std::string s = env_or("OSA_CONFIG_SYNC_NOW");
  if(!s.empty()) {
    strptime(s.c_str(), "%Y-%m-%d %H:%M", &t);
    t.tm_isdst = -1;
    time_t x = mktime(&t);
    localtime_r(&x, &t);
  } else {
    time_t x = time(nullptr);
    localtime_r(&x, &t);
  }
  int wd = (t.tm_wday + 6) % 7, hm = t.tm_hour * 60 + t.tm_min;
  char day[16], now[8];
  std::snprintf(day, sizeof day, "%04d-%02d-%02d", t.tm_year + 1900, t.tm_mon + 1, t.tm_mday);
  std::snprintf(now, sizeof now, "%02d:%02d", t.tm_hour, t.tm_min);
  osacal::Closes closes = osacal::from_env();
  std::string w = osacal::in_no_switch(day, now, closes);
  if(!w.empty()) return "inside the no-switch window " + w;
  int end = osacal::extended_end_minute(day, closes);
  if(wd < 5 && hm >= 240 && hm < end) {
    char b[96];
    std::snprintf(b, sizeof b, "inside trading hours (04:00-%02d:%02d on a weekday)", end / 60, end % 60);
    return b;
  }
  return "";
}
static std::string join(const std::vector<std::string> &v, const std::string &sep) {
  std::string o;
  for(size_t i = 0; i < v.size(); i++) o += (i ? sep : "") + v[i];
  return o;
}

static int do_sync(const Side &source, const Side &target, const std::vector<Row> &rows, bool run, bool force, const std::string &stamp,
                   std::vector<std::vector<std::string>> &groups) {
  std::set<std::vector<std::string>> seen;
  std::vector<std::string> held;
  for(auto &r : rows) {
    if(seen.count(r.group)) continue;
    if(r.state == "TARGET_NEWER" && !force) { held.push_back(join(r.group, " + ")); seen.insert(r.group); continue; }
    if(r.state == "SOURCE_NEWER" || r.state == "TARGET_NEWER" || r.state == "MISSING_TARGET") {
      seen.insert(r.group);
      std::vector<std::string> have;
      for(auto &p : r.group)
        for(auto &x : rows) if(x.path == p && x.source.have) { have.push_back(p); break; }
      if(have.size() == r.group.size()) groups.push_back(have);
      else held.push_back(join(r.group, " + ") + " (incomplete on the source)");
    }
  }
  for(auto &h : held) std::printf("%s\n", (h.find("incomplete") == std::string::npos ? "HELD (target is newer, --force to overwrite) " + h : "HELD " + h).c_str());
  if(groups.empty()) {
    std::printf("nothing to sync from %s to %s\n", source.label().c_str(), target.label().c_str());
    return (!held.empty() && run) ? 1 : 0;
  }
  for(auto &g : groups) std::printf("%s %s\n", run ? "SYNC" : "WOULD SYNC", join(g, " + ").c_str());
  if(!run) {
    std::printf("dry run: add --run to sync %zu group(s) from %s to %s\n", groups.size(), source.label().c_str(), target.label().c_str());
    return 0;
  }
  std::vector<std::string> files;
  for(auto &g : groups) for(auto &p : g) files.push_back(p);
  Run t = source.run(TAR, files, "", 300);
  std::vector<std::string> args = {stamp};
  for(auto &g : groups) args.push_back(join(g, "|"));
  Run p = target.run(APPLY, args, t.out, 300);
  for(auto &l : lines(p.out)) {
    std::printf("%s\n", l.c_str());
    logline("sync " + source.label() + " -> " + target.label() + ": " + l);
  }
  if(p.rc != 0 || t.rc != 0) {
    std::printf("sync FAILED (tar rc %d, apply rc %d)\n", t.rc, p.rc);
    logline("sync " + source.label() + " -> " + target.label() + ": FAILED tar " + std::to_string(t.rc) + " apply " + std::to_string(p.rc));
    return 1;
  }
  return held.empty() ? 0 : 1;
}

static bool check_states(const Side &side, std::map<std::pair<std::string, std::string>, std::string> &out) {
  Run p = side.run(CHECK, {}, "", 120, false);
  if(p.rc != 0) return false;
  for(auto &l : lines(p.out)) {
    std::istringstream is(l);
    std::vector<std::string> w;
    std::string x;
    while(is >> x) w.push_back(x);
    if(w.size() >= 3 && (w.back() == "set" || w.back() == "missing" || w.back() == "none")) out[{w[0], w[1]}] = w.back();
  }
  return true;
}
static int drsecrets_check(const Side &target, const Side &source) {
  if(!env_or("OSA_CONFIG_SYNC_PEER_HOME").empty()) return 0;
  std::map<std::pair<std::string, std::string>, std::string> t, s;
  if(!check_states(target, t)) {
    std::printf("target drsecrets check: PROBLEM (drsecrets.sh check failed)\n");
    logline("drsecrets check " + target.label() + ": failed");
    return 1;
  }
  check_states(source, s);
  std::vector<std::string> bad, both;
  int n_set = 0;
  for(auto &kv : t) {
    if(kv.second == "set") { n_set++; continue; }
    std::string k = kv.first.first + " " + kv.first.second;
    auto it = s.find(kv.first);
    (it != s.end() && it->second == "set" ? bad : both).push_back(k);
  }
  std::sort(bad.begin(), bad.end());
  std::sort(both.begin(), both.end());
  std::string line = std::to_string(n_set) + " variables set on the target" + (both.empty() ? "" : "; missing on both nodes (never stored): " + join(both, ", ")) +
                     (bad.empty() ? "" : "; MISSING on the target only: " + join(bad, ", "));
  std::printf("target drsecrets check: %s (%s)\n", bad.empty() ? "OK" : "PROBLEM", line.c_str());
  logline("drsecrets check " + target.label() + ": " + (bad.empty() ? "OK" : "PROBLEM") + " " + line);
  return bad.empty() ? 0 : 1;
}

static std::string jstr(const std::string &s) {
  std::string o = "\"";
  for(unsigned char c : s) {
    if(c == '"') o += "\\\""; else if(c == '\\') o += "\\\\"; else if(c < 0x20) { char b[8]; std::snprintf(b, sizeof b, "\\u%04x", c); o += b; } else o += (char)c;
  }
  return o + "\"";
}
static std::string jst(const St &s) {
  if(!s.have) return "null";
  return "{\"md5\": " + jstr(s.md5) + ", \"size\": " + std::to_string(s.size) + ", \"mtime\": " + std::to_string(s.mtime) + ", \"mode\": " + jstr(s.mode) + "}";
}

int main(int argc, char **argv) {
  setenv("TZ", "America/New_York", 0);
  tzset();
  std::string command = "diff", src, peer_host, manifest = env_or("OSA_CONFIG_SYNC_MANIFEST", repo() + "/automate/osa_config_sync.manifest");
  peer_host = env_or("OSA_CONFIG_SYNC_PEER", this_host() == PRIMARY_HOST ? "backup" : "primary-drcm");
  std::vector<std::string> only;
  bool run = false, force = false, as_json = false, quiet = false;
  for(int i = 1; i < argc; i++) {
    std::string a = argv[i];
    auto val = [&]() -> std::string { if(i + 1 >= argc) { std::fprintf(stderr, "%s needs a value\n", a.c_str()); exit(64); } return argv[++i]; };
    if(a == "diff" || a == "sync" || a == "push") command = a;
    else if(a == "--from") { src = val(); if(src != "here" && src != "peer" && src != "workstation" && src != "aws") { std::fprintf(stderr, "bad --from %s\n", src.c_str()); return 64; } }
    else if(a == "--peer") peer_host = val();
    else if(a == "--manifest") manifest = val();
    else if(a == "--only") only.push_back(val());
    else if(a == "--run") run = true;
    else if(a == "--force") force = true;
    else if(a == "--json") as_json = true;
    else if(a == "--quiet") quiet = true;
    else { std::fprintf(stderr, "usage: osa_config_sync [diff|sync|push] [--from here|peer|workstation|aws] [--only GLOB] [--run] [--force] [--json] [--quiet]\n"); return 64; }
  }
  Side here{"here", "", HOME_()};
  std::string ph = env_or("OSA_CONFIG_SYNC_PEER_HOME");
  Side peer = ph.empty() ? Side{"peer", peer_host, ""} : Side{"peer", "", ph};
  std::map<std::string, std::string> states = {{"here", gate_state(here)}, {"peer", gate_state(peer)}};
  std::vector<std::string> active;
  for(auto &kv : states) if(kv.second == "active") active.push_back(kv.first);
  if(src == "workstation" || src == "aws") src = ((this_host() == PRIMARY_HOST) == (src == "workstation")) ? "here" : "peer";
  if(src.empty()) {
    if(active.size() != 1) {
      std::fprintf(stderr, "osa_config_sync: cannot tell the active node (here %s, peer %s): give --from\n", states["here"].c_str(), states["peer"].c_str());
      return 3;
    }
    src = active[0];
  }
  const Side &source = src == "here" ? here : peer, &target = src == "here" ? peer : here;
  std::printf("source %s [%s] -> target %s [%s]\n", source.label().c_str(), states[source.name].c_str(), target.label().c_str(), states[target.name].c_str());
  std::vector<Entry> entries, groups;
  std::vector<std::string> never, refused;
  std::vector<Row> rows;
  try {
    parse_manifest(manifest, entries, never);
    expand(entries, never, source, target, groups, refused);
    if(!only.empty()) {
      std::vector<Entry> g2;
      for(auto &g : groups) {
        bool hit = false;
        for(auto &p : g.paths) for(auto &o : only) if(fnmatch(o.c_str(), p.c_str(), 0) == 0) hit = true;
        if(hit) g2.push_back(g);
      }
      groups = g2;
    }
    rows = compare(source, target, groups);
  } catch(const std::exception &e) {
    std::fprintf(stderr, "osa_config_sync: %s\n", e.what());
    return 1;
  }
  std::map<std::string, int> c;
  for(auto &r : rows) c[r.state]++;
  char line[512];
  std::snprintf(line, sizeof line, "%zu files: %d same, %d newer on the source, %d newer on the target, %d missing on the target, %d only on the target",
                rows.size(), c["SAME"], c["SOURCE_NEWER"], c["TARGET_NEWER"], c["MISSING_TARGET"], c["MISSING_SOURCE"]);
  int changed = c["SOURCE_NEWER"] + c["TARGET_NEWER"] + c["MISSING_TARGET"];
  if(command == "diff") {
    if(as_json) {
      std::string o = "{\"source\": " + jstr(source.label()) + ", \"target\": " + jstr(target.label()) + ", \"states\": {\"here\": " + jstr(states["here"]) +
                      ", \"peer\": " + jstr(states["peer"]) + "}, \"counts\": {";
      bool f = true;
      for(auto &kv : c) { if(!kv.second) continue; o += (f ? "" : ", ") + jstr(kv.first) + ": " + std::to_string(kv.second); f = false; }
      o += "}, \"rows\": [";
      for(size_t i = 0; i < rows.size(); i++) {
        auto &r = rows[i];
        std::string g;
        for(size_t k = 0; k < r.group.size(); k++) g += (k ? ", " : "") + jstr(r.group[k]);
        o += (i ? ", " : "") + std::string("{\"path\": ") + jstr(r.path) + ", \"kind\": " + jstr(r.kind) + ", \"group\": [" + g + "], \"state\": " + jstr(r.state) +
             ", \"source\": " + jst(r.source) + ", \"target\": " + jst(r.target) + "}";
      }
      o += "], \"never\": [";
      for(size_t i = 0; i < refused.size(); i++) o += (i ? ", " : "") + jstr(refused[i]);
      std::printf("%s]}\n", o.c_str());
    } else {
      print_rows(rows, quiet);
      if(!refused.empty()) std::printf("node-specific (never synced): %s\n", join(refused, ", ").c_str());
      std::printf("== %s\n", line);
    }
    return changed == 0 ? 0 : 1;
  }
  if(!force) {
    std::string why = window_refusal();
    if(!why.empty()) { std::printf("REFUSED - sync %s; run it after 20:05 or on the weekend, or add --force\n", why.c_str()); return 3; }
    if(states[source.name] != "active" && states[target.name] == "active") {
      std::printf("REFUSED - the source is the standby and the target is the active node; add --force\n");
      return 3;
    }
  }
  print_rows(rows, true);
  time_t now = time(nullptr);
  struct tm lt;
  localtime_r(&now, &lt);
  char stamp[32];
  strftime(stamp, sizeof stamp, "%Y%m%d_%H%M%S", &lt);
  std::vector<std::vector<std::string>> done;
  int rc = do_sync(source, target, rows, run, force, stamp, done);
  if(run) {
    logline("sync " + source.label() + " -> " + target.label() + " by " + env_or("USER", "?") + ": " + std::to_string(done.size()) + " group(s), rc " + std::to_string(rc));
    bool secrets = false;
    for(auto &g : done) for(auto &p : g) if(p.rfind(".drsecrets/", 0) == 0) secrets = true;
    if(!done.empty() && secrets) { int r2 = drsecrets_check(target, source); if(r2) rc = r2; }
  }
  return rc;
}
