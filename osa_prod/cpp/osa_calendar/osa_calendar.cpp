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
// osa_calendar: US market early closes (half days) for cron lines, in C++
// (the production twin of osa_public's market_calendar.py as
// automate/osa_early_close.sh asks it: market_calendar.h, the built-in
// NYSE list merged with "early_closes" in the SIP manager's config.json).
//
//   osa_calendar kind [YYYY-MM-DD]   prints early or normal
//   osa_calendar show [YYYY-MM-DD]   prints "<day> HH:MM HH:MM" (the close, the after-hours end)
//   osa_calendar list                prints the early close list
// ----------------------------------------------------------- //
#include <cstdio>
#include <ctime>
#include <fstream>
#include <iostream>
#include <sstream>
#include <string>

#include "nlohmann/json.hpp"
#include "market_calendar.h"

int main(int argc, char **argv) {
  setenv("TZ", "America/New_York", 1);
  tzset();
  std::string cmd = argc > 1 ? argv[1] : "show", day;
  if(argc > 2) day = argv[2];
  else {
    time_t t = time(nullptr);
    struct tm l;
    localtime_r(&t, &l);
    char b[16];
    strftime(b, sizeof b, "%Y-%m-%d", &l);
    day = b;
  }
  osacal::Closes table = osacal::from_env();
  auto hm = [](int m) { char b[8]; snprintf(b, sizeof b, "%02d:%02d", m / 60, m % 60); return std::string(b); };
  if(cmd == "list") {
    for(auto &kv : table) std::cout << kv.first << " " << hm(kv.second) << "\n";
    return 0;
  }
  int c = osacal::close_minute(day, table), e = osacal::extended_end_minute(day, table);
  if(cmd == "show") { std::cout << day << " " << hm(c) << " " << hm(e) << "\n"; return 0; }
  if(cmd == "no-switch") {           // the day's no-switch windows, HHMM-HHMM (automate/osa_steps/_lib.sh)
    std::string s;
    for(auto &w : osacal::no_switch_windows(day, table)) {
      std::string a = w.first, b = w.second;
      s += (s.empty() ? "" : " ") + a.substr(0, 2) + a.substr(3, 2) + "-" + b.substr(0, 2) + b.substr(3, 2);
    }
    std::cout << s << "\n";
    return 0;
  }
  if(cmd == "kind") { std::cout << (c != osacal::REGULAR_CLOSE ? "early" : "normal") << "\n"; return 0; }
  std::cerr << "usage: osa_calendar kind|show|no-switch [YYYY-MM-DD] | list\n";
  return 64;
}
