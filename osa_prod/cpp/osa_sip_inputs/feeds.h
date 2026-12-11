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
// feeds.h: the gather's optional profile feeds (test feeds only, off unless
// feeds.on or OSA_SIP_INPUTS_FEEDS=on; no default feed). The registry
// $OSAvar/osa_sip_run_cpp/feeds.json lists feed scripts:
//
//   {"feeds": [{"name": "test_feed", "command": "<a feed script>",
//               "role": "fallback" | "test", "fields": ["longName", ...], "timeout": 6,
//               "enabled": true, "for": "missing_rows" | "missing_fields" | "all"}]}
//
// (no file: no feeds; osa_prod has no Python fallback feed, 11/20/2026). Each enabled feed runs as a child
// process (a .py command with the configured python, else the command
// itself; its own process group; the environment as the run has it, so
// keys reach it only through the environment the EPDB loader set; nothing
// in the argv but the script). stdin: one JSON request {role, symbols,
// missing {sym: [fields]}, now, now_ns, stamp, phase, settings (a subset),
// data, cache_write}; stdout: {"rows": {sym: {field: value}}}; stderr: log
// lines (the first 20 kept, 300 characters each). Past its time limit the
// whole group is killed; a crash, bad JSON or a timeout is logged and the
// feed skipped: a feed never fails or blocks the gather.
// ----------------------------------------------------------- //
#ifndef OSA_SIP_INPUTS_FEEDS_H
#define OSA_SIP_INPUTS_FEEDS_H

#include <fcntl.h>
#include <poll.h>
#include <signal.h>
#include <sys/wait.h>
#include <unistd.h>

#include <chrono>
#include <set>
#include <string>
#include <vector>

#include "news_db.h"

namespace sipinputs {

using osafetch::ojson;

// the profile fields the run reads from info (engine.INFO_FIELDS + the earnings time)
inline const std::vector<std::string> &profile_fields() {
  static const std::vector<std::string> f = {"floatShares", "sharesShort", "shortPercentOfFloat", "shortRatio",
                                             "marketCap", "longName", "shortName", "sector", "industry",
                                             "earningsTimestamp", "earningsTimestampStart"};
  return f;
}

struct Feed {
  std::string name, command, role = "fallback", for_ = "missing_rows";
  std::vector<std::string> fields;
  double timeout = 6;
  bool enabled = true;
};


// the registry file, or the default when it is missing; a bad entry is skipped (why in `warn`)
inline std::vector<Feed> load_feeds(const std::string &file, std::vector<std::string> &warn) {
  struct stat st;
  if(file.empty() || stat(file.c_str(), &st) != 0) return {};
  ojson j;
  if(!osafetch::read_ojson(file, j) || !j.is_object() || !j.contains("feeds") || !j["feeds"].is_array()) {
    warn.push_back(file + ": not a feeds registry ({\"feeds\": [...]}): no feeds");
    return {};
  }
  std::vector<Feed> out;
  for(auto &e : j["feeds"]) {
    if(!e.is_object()) continue;
    Feed f;
    f.name = osafetch::jstr_of(e, "name");
    f.command = osafetch::jstr_of(e, "command");
    f.role = e.contains("role") && e["role"].is_string() ? e["role"].get<std::string>() : "fallback";
    f.for_ = e.contains("for") && e["for"].is_string() ? e["for"].get<std::string>() : "missing_rows";
    if(e.contains("timeout") && e["timeout"].is_number()) f.timeout = e["timeout"].get<double>();
    if(e.contains("enabled")) f.enabled = osafetch::truthy(e["enabled"]) && !(e["enabled"].is_string() &&
                                          (e["enabled"] == "off" || e["enabled"] == "false" || e["enabled"] == "no"));
    if(e.contains("fields") && e["fields"].is_array()) {
      for(auto &x : e["fields"]) if(x.is_string()) f.fields.push_back(x.get<std::string>());
    } else f.fields = profile_fields();
    if(f.name.empty() || f.command.empty() || (f.role != "fallback" && f.role != "test") ||
       (f.for_ != "missing_rows" && f.for_ != "missing_fields" && f.for_ != "all") || !(f.timeout > 0)) {
      warn.push_back("feed '" + f.name + "': needs a name, a command, role fallback|test, for missing_rows|"
                     "missing_fields|all and a timeout > 0: skipped");
      continue;
    }
    out.push_back(f);
  }
  return out;
}

struct FeedRun {
  ojson rows = ojson::object();
  std::string error;
  std::vector<std::string> log;
  double sec = 0;
  int exit_code = 0;
};

inline FeedRun run_feed(const Feed &f, const std::string &python, const std::string &repo, const std::string &input) {
  FeedRun r;
  auto t0 = std::chrono::steady_clock::now();
  std::string cmd = f.command[0] == '/' || repo.empty() ? f.command : repo + "/" + f.command;
  bool py = cmd.size() > 3 && cmd.compare(cmd.size() - 3, 3, ".py") == 0;
  std::string interp = python.empty() ? "python3" : python;
  int in[2], out[2], err[2];
  if(pipe(in) || pipe(out) || pipe(err)) { r.error = "pipe failed"; return r; }
  pid_t pid = fork();
  if(pid < 0) { r.error = "fork failed"; return r; }
  if(pid == 0) {
    setpgid(0, 0);
    dup2(in[0], 0); dup2(out[1], 1); dup2(err[1], 2);
    for(int fd : {in[0], in[1], out[0], out[1], err[0], err[1]}) close(fd);
    if(py) execlp(interp.c_str(), interp.c_str(), cmd.c_str(), (char *)nullptr);
    else execl(cmd.c_str(), cmd.c_str(), (char *)nullptr);
    _exit(127);
  }
  setpgid(pid, pid);
  close(in[0]); close(out[1]); close(err[1]);
  for(int fd : {in[1], out[0], err[0]}) fcntl(fd, F_SETFL, fcntl(fd, F_GETFL) | O_NONBLOCK);
  std::string so, se;
  size_t wrote = 0;
  bool in_open = true, out_open = true, err_open = true, killed = false;
  auto left_ms = [&]() {
    double used = std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count();
    return (int)std::max(0.0, (f.timeout - used) * 1000);
  };
  signal(SIGPIPE, SIG_IGN);
  while(out_open || err_open) {
    int ms = left_ms();
    if(ms <= 0) { killpg(pid, SIGKILL); killed = true; break; }
    struct pollfd p[3];
    int n = 0, io = -1, iout = -1, ierr = -1;
    if(in_open) { p[n] = {in[1], POLLOUT, 0}; io = n++; }
    if(out_open) { p[n] = {out[0], POLLIN, 0}; iout = n++; }
    if(err_open) { p[n] = {err[0], POLLIN, 0}; ierr = n++; }
    if(poll(p, n, std::min(ms, 200)) < 0) continue;
    if(io >= 0 && (p[io].revents & (POLLOUT | POLLERR | POLLHUP))) {
      ssize_t w = (p[io].revents & POLLOUT) ? write(in[1], input.data() + wrote, input.size() - wrote) : -1;
      if(w > 0) wrote += (size_t)w;
      if(w < 0 || wrote >= input.size()) { close(in[1]); in_open = false; }
    }
    char buf[65536];
    if(iout >= 0 && (p[iout].revents & (POLLIN | POLLHUP | POLLERR))) {
      ssize_t k = read(out[0], buf, sizeof(buf));
      if(k > 0) { so.append(buf, (size_t)k); if(so.size() > (64u << 20)) { killpg(pid, SIGKILL); killed = true; break; } }
      else if(k == 0 || errno != EAGAIN) { close(out[0]); out_open = false; }
    }
    if(ierr >= 0 && (p[ierr].revents & (POLLIN | POLLHUP | POLLERR))) {
      ssize_t k = read(err[0], buf, sizeof(buf));
      if(k > 0) { if(se.size() < 65536) se.append(buf, (size_t)k); }
      else if(k == 0 || errno != EAGAIN) { close(err[0]); err_open = false; }
    }
  }
  if(in_open) close(in[1]);
  if(out_open) close(out[0]);
  if(err_open) close(err[0]);
  int status = 0;
  if(!killed) {                                   // stdout closed: wait for the exit within what is left
    while(waitpid(pid, &status, WNOHANG) == 0) {
      if(left_ms() <= 0) { killpg(pid, SIGKILL); killed = true; break; }
      usleep(2000);
    }
  }
  if(killed) { waitpid(pid, &status, 0); killpg(pid, SIGKILL); }
  r.sec = std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count();
  std::stringstream ss(se);
  for(std::string line; std::getline(ss, line) && r.log.size() < 20;) if(!line.empty()) r.log.push_back(line.substr(0, 300));
  if(killed) { r.error = "past its " + osafetch::trim(std::to_string(f.timeout)) + " s time limit: stopped"; return r; }
  r.exit_code = WIFEXITED(status) ? WEXITSTATUS(status) : 128 + (WIFSIGNALED(status) ? WTERMSIG(status) : 0);
  if(r.exit_code != 0) { r.error = "exit " + std::to_string(r.exit_code); return r; }
  ojson j;
  try { j = ojson::parse(so); } catch(...) { r.error = "not JSON on stdout"; return r; }
  if(!j.is_object() || !j.contains("rows") || !j["rows"].is_object()) { r.error = "no {\"rows\": {...}} on stdout"; return r; }
  r.rows = j["rows"];
  return r;
}

}  // namespace sipinputs

#endif
