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

// hold_manager_holiday_test: the TAM / FAM manager's run-day check (osam::hold::Manager::due): a market holiday by the
// NYSE rules (hold_time.h) or in the SIP manager's "holidays" list is not a run day; a normal weekday after the slot
// is. Run with OSA_DATA / OSAvar pointing at a scratch folder (automate/tests/run_osa_hold_features_tests.sh).
//
//   hold_manager_holiday_test DIR     -> one line per check, exit 0 when every check passed
//
// NOTICE: Rules based automation from public market data. It is not financial advice.

#include <cstdio>
#include <cstdlib>
#include <ctime>
#include <string>

#include "hold_manager.h"

using namespace osam;

static double local_ts(int y, int m, int d, int H, int M) {
  struct tm t{};
  t.tm_year = y - 1900; t.tm_mon = m - 1; t.tm_mday = d; t.tm_hour = H; t.tm_min = M; t.tm_isdst = -1;
  return (double)mktime(&t);
}

int main(int argc, char **argv) {
  if(argc != 2) { std::fprintf(stderr, "usage: hold_manager_holiday_test DIR\n"); return 64; }
  setenv("TZ", "America/New_York", 1);
  tzset();
  std::string dir = argv[1];
  // every path inside the scratch folder (never the live data)
  setenv("OSA_DATA", dir.c_str(), 1); setenv("OSAdata", dir.c_str(), 1);
  setenv("OSAvar", (dir + "/var").c_str(), 1); setenv("OSAetc", (dir + "/etc").c_str(), 1); setenv("OSAlogs", (dir + "/logs").c_str(), 1);
  unsetenv("OSA_MARKET_CLOSED");
  int bad = 0;
  struct Case { const char *what; int y, m, d, H, M; bool want_due; const char *want_reason; };
  const Case cases[] = {
    {"Wednesday 2026-11-25 20:45 (a normal day, after the 20:30 full run)", 2026, 11, 25, 20, 45, true, ""},
    {"Thanksgiving 2026-11-26 20:45 (NYSE rule, not in the SIP list)", 2026, 11, 26, 20, 45, false, "a market holiday"},
    {"Good Friday 2027-03-26 20:45 (NYSE rule)", 2027, 3, 26, 20, 45, false, "a market holiday"},
    {"Christmas observed 2027-12-24 20:45 (NYSE rule)", 2027, 12, 24, 20, 45, false, "a market holiday"},
    {"Saturday 2026-11-28 20:45 (not a run day)", 2026, 11, 28, 20, 45, false, "not a run day"},
    {"Tuesday 2026-12-01 20:45 (in the SIP manager's holidays list)", 2026, 12, 1, 20, 45, false, "a market holiday"},
  };
  // the SIP manager's config with one made-up holiday (the list check is still used)
  std::string var = dir + "/var";
  std::string sip = var + "/osa_sip_manager";
  std::string cmd = "mkdir -p '" + sip + "' '" + dir + "/hold'";
  if(std::system(cmd.c_str()) != 0) return 1;
  FILE *f = std::fopen((sip + "/config.json").c_str(), "w");
  if(!f) return 1;
  std::fputs("{\"holidays\": [\"2026-12-01\"]}\n", f);
  std::fclose(f);
  for(const Case &c : cases) {
    Files files(dir + "/hold");
    hold::Manager m(files, "tam", dir + "/hold/none.json", real_clock(), real_runner());
    double t = local_ts(c.y, c.m, c.d, c.H, c.M);
    auto d = m.due(t);
    bool ok = c.want_due ? (bool)d : (!d && m.reason == c.want_reason);
    std::printf("%s %s: %s%s\n", ok ? "ok  " : "FAIL", c.what, d ? "due " : "not due, ", d ? d->first.kind.c_str() : m.reason.c_str());
    if(!ok) bad++;
  }
  return bad ? 1 : 0;
}
