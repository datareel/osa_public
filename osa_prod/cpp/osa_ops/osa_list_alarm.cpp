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
// osa_list_alarm: the stale-list alarm in C++ (the production twin of
// python/osa_sip/osa_sip/list_alarm.py). On a weekday (not a holiday of
// the SIP manager's config), in a session's hours (after its first list's
// grace), warns when the session's SIP list or the Alpaca gainers scan is
// older than 15 minutes, and when a SIP run log of the last 30 minutes has
// a traceback. Writes $OSAvar/osa_monitor/list_alarm.json ({time, ok,
// warnings}) and prints one WARN line each (exit 1 when any).
//
//   osa_list_alarm [--quiet]
// ----------------------------------------------------------- //
#include <dirent.h>
#include <sys/stat.h>

#include <algorithm>
#include <map>
#include <set>
#include <cmath>
#include <cstdio>
#include <ctime>
#include <fstream>
#include <iostream>
#include <sstream>
#include <string>
#include <vector>

#include "nlohmann/json.hpp"
#include "py_json.h"
#include "sip_run_csv.h"

std::string sipinputs::py_float_repr(double x) { return siprun::py_repr(x); }

namespace {
std::string env_or(const char *k, const std::string &d) { const char *v = getenv(k); return v && *v ? v : d; }
bool slurp(const std::string &p, std::string &out) {
  std::ifstream f(p, std::ios::binary);
  if(!f) return false;
  std::stringstream ss;
  ss << f.rdbuf();
  out = ss.str();
  return true;
}
}  // namespace

int main(int argc, char **argv) {
  setenv("TZ", "America/New_York", 1);
  tzset();
  bool quiet = argc > 1 && std::string(argv[1]) == "--quiet";
  std::string data = env_or("OSA_DATA", env_or("HOME", "") + "/osa_data");
  std::string var = env_or("OSAvar", data + "/var");
  time_t now = time(nullptr);
  struct tm l;
  localtime_r(&now, &l);
  char day[16], iso[32];
  strftime(day, sizeof day, "%Y-%m-%d", &l);
  strftime(iso, sizeof iso, "%Y-%m-%dT%H:%M:%S", &l);
  std::vector<std::string> warns;
  // holidays: etc/osa_sip_manager/config.json, else the old var/ one
  std::vector<std::string> holidays;
  {
    std::string etc = env_or("OSAetc", data + "/etc"), text;
    std::string cfg = etc + "/osa_sip_manager/config.json";
    struct stat st;
    if(stat(cfg.c_str(), &st) != 0) cfg = data + "/var/osa_sip_manager/config.json";
    if(slurp(cfg, text)) {
      try {
        auto j = nlohmann::json::parse(text);
        if(j.contains("holidays") && j["holidays"].is_array()) for(auto &h : j["holidays"]) if(h.is_string()) holidays.push_back(h);
      } catch(...) {}
    }
  }
  int wd = (l.tm_wday + 6) % 7;                         // Monday 0
  int m = l.tm_hour * 60 + l.tm_min;
  struct S { const char *name; int a, b; };
  const S sessions[] = {{"pre", 240, 570}, {"regular", 570, 960}, {"post", 960, 1200}};
  const S *ses = nullptr;
  for(auto &s : sessions) if(m >= s.a && m < s.b) ses = &s;
  bool holiday = std::find(holidays.begin(), holidays.end(), std::string(day)) != holidays.end();
  // after the session's start + the 12 minute grace (seconds count: now < start + 12 min)
  double start = 0;
  if(ses) {
    struct tm s0 = l;
    s0.tm_hour = ses->a / 60; s0.tm_min = ses->a % 60; s0.tm_sec = 0; s0.tm_isdst = -1;
    start = (double)mktime(&s0);
  }
  if(wd < 5 && !holiday && ses && (double)now >= start + 12 * 60) {
    std::string rep = data + "/screeners/sip/reports";
    std::vector<std::pair<std::string, std::string>> files = {
        {rep + "/sip_daytrade_top10_" + ses->name + ".csv", std::string("the ") + ses->name + " SIP list"},
        {data + "/screeners/sip/gainers/alpaca_gainers.json", "the Alpaca gainers scan"}};
    for(auto &f : files) {
      struct stat st;
      if(stat(f.first.c_str(), &st) != 0) { warns.push_back(f.second + " is missing (" + f.first + ")"); continue; }
      double mt = (double)st.st_mtim.tv_sec + st.st_mtim.tv_nsec / 1e9;
      double age = ((double)now - mt) / 60;               // naive now: whole seconds (now.replace in Python keeps micros)
      if(age > 15) {
        char b[64];
        snprintf(b, sizeof b, "%.0f", age);
        std::string name = f.first.substr(f.first.rfind('/') + 1);
        warns.push_back(f.second + " is " + b + " min old (over 15): " + name);
      }
    }
    // a SIP run log of the last 30 minutes with a traceback
    std::string logs = data + "/logs";
    std::vector<std::string> names;
    if(DIR *d = opendir(logs.c_str())) {
      while(dirent *e = readdir(d)) {
        std::string n = e->d_name;
        if(n.rfind("run_osa_sip_model_mgr_", 0) == 0 && n.size() > 4 && n.compare(n.size() - 4, 4, ".log") == 0) names.push_back(n);
      }
      closedir(d);
    }
    std::sort(names.begin(), names.end());
    for(auto &n : names) {
      struct stat st;
      if(stat((logs + "/" + n).c_str(), &st) != 0 || (double)st.st_mtime < (double)now - 30 * 60) continue;
      std::string text;
      if(slurp(logs + "/" + n, text) && (text.find("Traceback") != std::string::npos || text.find("NOTHING PUBLISHED") != std::string::npos))
        warns.push_back("a SIP run crashed in the last 30 min: " + n);
    }
  }
  nlohmann::ordered_json doc = nlohmann::ordered_json::object();
  doc["time"] = iso;
  doc["ok"] = warns.empty();
  doc["warnings"] = nlohmann::ordered_json::array();
  for(auto &w : warns) doc["warnings"].push_back(w);
  std::string dir = var + "/osa_monitor";
  mkdir(dir.c_str(), 0755);
  std::string tmp = dir + "/.list_alarm.json.tmp";
  {
    std::ofstream f(tmp);
    f << sipinputs::py_dumps(doc);
  }
  rename(tmp.c_str(), (dir + "/list_alarm.json").c_str());
  for(auto &w : warns) std::cout << "WARN  lists stale: " << w << "\n";
  if(warns.empty() && !quiet) std::cout << "PASS  SIP lists and the Alpaca gainers scan are fresh\n";
  return warns.empty() ? 0 : 1;
}
