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

// test_setup_vector.cpp: realtime/trade/v1 (setup_vector.h) on synthetic bars: the values it measures, the missing
// flags, the slots. Prints one line per check; exit 0 when all pass.
#include "setup_vector.h"
#include <cstdio>
#include <cstdlib>
#include <string>
static int fails = 0, checks = 0;
static void check(bool ok, const std::string &w) { checks++; if(!ok) fails++; printf("%s %s\n", ok ? "ok  " : "FAIL", w.c_str()); }
static bool near(double a, double b) { return std::fabs(a - b) < 1e-4; }
int main() {
  setenv("TZ", "America/New_York", 1); tzset();
  struct tm t{}; t.tm_year = 126; t.tm_mon = 10; t.tm_mday = 19; t.tm_hour = 9; t.tm_min = 30; t.tm_isdst = -1;
  int64_t t930 = (int64_t)mktime(&t);
  std::vector<osavec::DailyBar> d;
  for(int i = 0; i < 20; i++) d.push_back({20261020 + i - 40, 10, 11, 9, 10, 1000});   // ymd < day: 20 earlier days
  d.back().c = 10.0;
  std::vector<osavec::MinuteBar> m;
  for(int i = 0; i < 20; i++) m.push_back({t930 + 60 * i, 11.0 + 0.1 * i, 11.2 + 0.1 * i, 10.9 + 0.1 * i, 11.0 + 0.1 * i, 100});
  int64_t ev = t930 + 60 * 20;                         // 09:50: all 20 bars closed before it
  auto v = osavec::trade_setup_vector(m, d, 20261119, ev, 12.0, 1);
  check(v.size() == 43, "43 floats");
  check(near(v[0], 20.0) && v[1] == 0, "atr_pct = 2 / 10 = 20%");
  check(near(v[2], 590.0 / 1440.0), "bar_min 09:50 / 1440");
  check(near(v[4], (12.9 / 10.0 - 1) * 100), "day_chg from the prior close");
  check(near(v[10], (11.0 / 10.0 - 1) * 100) && v[11] == 0, "gap: the 09:30 open against the prior close");
  check(near(v[12], 1.0), "rsi_14 = 1.0 on a rising run");
  check(near(v[14], 2000.0 / 1000.0), "rvol = 2000 / 1000");
  check(near(v[16], 1.0), "trend up");
  check(v[21] == 1.0f && v[20] == 0 && v[22] == 0, "phase regular");
  check(v[25] == 1.0f && v[36] == 1.0f && v[39] == 1.0f, "tf 1m, direction BUY, price band 5-20");
  auto e = osavec::trade_setup_vector({}, {}, 20261119, t930 - 3 * 3600, NAN, -1);
  check(e[1] == 1 && e[5] == 1 && e[11] == 1 && e[15] == 1 && e[3] == 0 && e[42] == 1.0f && e[34] == 1.0f && e[20] == 1.0f,
        "no bars: every bar value missing (bar_min known), 06:30 is pre-market, direction SELL, price missing");
  printf("%d checks, %d failed\n", checks, fails);
  return fails ? 1 : 0;
}
