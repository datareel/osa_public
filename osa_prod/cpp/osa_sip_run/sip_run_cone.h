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
// sip_run_cone.h: the forecast cone's hand-off (the owner 2026-11-04: the
// 11/10 C++ SIP run includes the forecast cone). After every list is
// written and published the run writes the cone's inputs and starts
// cpp/bin/osa_sip_cone detached (never waited for); the cone's own
// failure can never block or change the lists or the trader.
//
//   proc/osa_forecast/inputs/<stamp>/bars_5m.csv   every pick + SPY: the
//       run's intraday bars, today from 04:00 to the last closed bar and
//       the prior regular session (symbol,time_et,open,high,low,close,
//       volume,final; time_et = bar start, US Eastern). Internal: vendor
//       bars never go to the website, so not under screeners/.
//   proc/osa_forecast/inputs/<stamp>/windows.json  per pick and list: the
//       entry / peak / bounce windows (minutes) and the run-up / dip
//       percentiles (the typical path).
//
// Off unless OSA_SIP_CONE=on or the file <data>/var/osa_sip_run_cpp/
// cone.on exists (OSA_SIP_CONE=off wins); skipped when the binary is
// missing. The cone runs under `timeout 20`; a waiter process appends its
// exit code to <data>/logs/osa_sip_cone.log.
// ----------------------------------------------------------- //
#ifndef OSA_SIP_RUN_CONE_H
#define OSA_SIP_RUN_CONE_H

#include <sys/stat.h>
#include <sys/types.h>
#include <sys/wait.h>
#include <unistd.h>

#include <cstdlib>
#include <filesystem>
#include <fstream>
#include <map>
#include <set>
#include <string>
#include <vector>

#include "sip_run_rows.h"
#include "sip_run_score.h"

namespace siprun {

inline bool cone_enabled(const std::string &data_root) {
  const char *e = std::getenv("OSA_SIP_CONE");
  std::string v = e ? e : "";
  for(auto &ch : v) ch = (char)std::tolower((unsigned char)ch);
  if(v == "off" || v == "0" || v == "no") return false;
  if(v == "on" || v == "1" || v == "yes") return true;
  std::error_code ec;
  return std::filesystem::exists(data_root + "/var/osa_sip_run_cpp/cone.on", ec);
}

struct ConePick { std::string list; const Row *row; };

inline std::string cone_num(const json &v) {
  if(!v.is_number()) return "";
  char b[40];
  snprintf(b, sizeof(b), "%.10g", v.get<double>());
  return b;
}

// The two files above; false (and why) on a write error. interval: the run's intraday interval ("5m")
inline bool write_cone_inputs(const std::string &data_root, const std::string &stamp, const std::vector<ConePick> &picks,
                              const RunBars &bars, const std::string &interval, double now_s, std::string &why) {
  namespace fs = std::filesystem;
  std::string dir = data_root + "/proc/osa_forecast/inputs/" + stamp;
  std::error_code ec;
  fs::create_directories(dir, ec);
  if(ec) { why = "cannot create " + dir; return false; }
  ::chmod((data_root + "/proc/osa_forecast").c_str(), 0700);
  std::set<std::string> want{"SPY"};
  for(auto &p : picks) want.insert(str(*p.row, "Ticker"));
  int step = 300;
  { int n = std::atoi(interval.c_str()); if(n > 0) step = n * (interval.find('h') != std::string::npos ? 3600 : 60); }
  struct Bar { int64_t ts; double o, h, l, c, v; int f; };
  std::map<std::string, std::map<int64_t, Bar>> by;
  for(auto &kv : bars.minute) {
    std::string key = kv.first;
    size_t a = key.find('|'), b = key.rfind('|');
    if(a == std::string::npos || b == a) continue;
    std::string sym = key.substr(0, a), iv = key.substr(b + 1);
    if(iv != interval || !want.count(sym)) continue;
    for(auto &j : kv.second) {
      auto it = j.find("ts");
      if(it == j.end() || !it->is_number()) continue;
      auto num = [&](const char *k) { auto x = j.find(k); return (x != j.end() && x->is_number()) ? x->get<double>() : NaN; };
      Bar br{it->get<int64_t>(), num("o"), num("h"), num("l"), num("c"), num("v"), j.value("f", 1)};
      by[sym][br.ts] = br;
    }
  }
  Clock c = Clock::from((int64_t)(now_s * 1e9));
  std::string csv = "symbol,time_et,open,high,low,close,volume,final\n";
  auto cell = [](double x) { if(std::isnan(x)) return std::string(); char b[40]; snprintf(b, sizeof(b), "%.10g", x); return std::string(b); };
  for(auto &s : by) {
    int prior = 0;
    for(auto &kv : s.second) {
      struct tm lt = local(kv.first);
      int d = ymd(lt), m = lt.tm_hour * 60 + lt.tm_min;
      if(d < c.day && m >= 570 && m < 960 && d > prior) prior = d;
    }
    for(auto &kv : s.second) {
      struct tm lt = local(kv.first);
      int d = ymd(lt), m = lt.tm_hour * 60 + lt.tm_min;
      bool today = d == c.day && m >= 240 && (double)(kv.first + step) <= now_s;
      bool before = prior && d == prior && m >= 570 && m < 960;
      if(!today && !before) continue;
      char t[24];
      snprintf(t, sizeof(t), "%s %02d:%02d", ymd_iso(d).c_str(), lt.tm_hour, lt.tm_min);
      const Bar &br = kv.second;
      csv += s.first + "," + t + "," + cell(br.o) + "," + cell(br.h) + "," + cell(br.l) + "," + cell(br.c) + "," +
             cell(br.v) + "," + std::to_string(br.f) + "\n";
    }
  }
  json w = json::array();
  const char *keys[] = {"Entry_Window_Min", "Peak_Window_Min", "Bounce_Window_Min", "Runup_P50", "Runup_P70",
                        "Runup_P85", "Runup_P95", "Dip_P40", "Dip_P75", "Dip_P90", "Profile_Days", "Session_Phase"};
  for(auto &p : picks) {
    json o = json::object();
    o["Ticker"] = str(*p.row, "Ticker");
    o["List"] = p.list;
    for(auto k : keys) { auto it = p.row->find(k); o[k] = it == p.row->end() ? json(nullptr) : *it; }
    w.push_back(o);
  }
  auto put = [&](const std::string &name, const std::string &body) {
    std::string path = dir + "/" + name, tmp = path + ".tmp";
    std::ofstream f(tmp, std::ios::binary);
    f << body;
    f.close();
    if(!f) return false;
    fs::rename(tmp, path, ec);
    return !ec;
  };
  if(!put("bars_5m.csv", csv) || !put("windows.json", w.dump(1, ' ', false, json::error_handler_t::replace) + "\n")) {
    why = "cannot write " + dir;
    return false;
  }
  return true;
}

// Starts the cone detached: a waiter child (its own session) runs `timeout 20 osa_sip_cone ...`, logs the exit code
// and exits; the run only waits for the short-lived first fork. Never throws, never blocks the run.
inline void spawn_cone(const std::string &binary, const std::string &stamp, const std::string &phase,
                       const std::string &data_root) {
  pid_t p = fork();
  if(p < 0) return;
  if(p > 0) { int st; waitpid(p, &st, 0); return; }
  // first child: detach and fork the waiter, then exit at once
  setsid();
  pid_t w = fork();
  if(w != 0) _exit(0);
  pid_t k = fork();
  if(k == 0) {
    std::string lg = data_root + "/logs/osa_sip_cone.out";
    FILE *o = freopen(lg.c_str(), "a", stdout);
    FILE *e = freopen(lg.c_str(), "a", stderr);
    (void)o; (void)e;
    execl("/usr/bin/timeout", "timeout", "20", binary.c_str(), "--stamp", stamp.c_str(), "--phase", phase.c_str(),
          "--data", data_root.c_str(), (char *)nullptr);
    _exit(127);
  }
  int st = 0;
  if(k > 0) waitpid(k, &st, 0);
  std::ofstream lf(data_root + "/logs/osa_sip_cone.log", std::ios::app);
  int rc = k < 0 ? -1 : WIFEXITED(st) ? WEXITSTATUS(st) : 128 + WTERMSIG(st);
  lf << stamp << " " << phase << " exit " << rc << (rc == 124 ? " (timed out at 20 s)" : "") << "\n";
  lf.close();                               // _exit skips the destructors: flush first
  _exit(0);
}

inline std::string self_dir() {
  char b[4096];
  ssize_t n = readlink("/proc/self/exe", b, sizeof(b) - 1);
  if(n <= 0) return "";
  std::string p(b, (size_t)n);
  return p.substr(0, p.rfind('/'));
}

// The whole hand-off, after the run's outputs: never changes the run's exit code
inline void forecast_cone(const std::string &data_root, const std::string &stamp, const std::string &phase,
                          const std::vector<ConePick> &picks, const RunBars &bars, const std::string &interval,
                          double now_s) {
  if(!cone_enabled(data_root)) return;
  std::string why;
  if(!write_cone_inputs(data_root, stamp, picks, bars, interval, now_s, why)) {
    std::cerr << "osa_sip_run: forecast cone inputs not written: " << why << "\n";
    return;
  }
  std::string bin = self_dir() + "/osa_sip_cone";
  if(::access(bin.c_str(), X_OK) != 0) {
    std::cerr << "osa_sip_run: forecast cone inputs written; " << bin << " not built, not started\n";
    return;
  }
  spawn_cone(bin, stamp, phase, data_root);
}

}  // namespace siprun

#endif  // OSA_SIP_RUN_CONE_H
