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

// hold_run_cache_test: HoldData keeps each symbol's own hourly start (osa_public python/osa_hold tests HourlyCacheTests,
// release gate 12/11): X fetched from 12/08, then Y from 12/01; asking X from 12/03 fetches X again (one shared minimum
// start hid that gap: X's first bar was 12/08). Prints "ok" and exits 0, or the first bar's day and exits 1.
// Run by automate/tests/run_osa_hold_features_tests.sh (cache). Needs TZ=America/New_York (the test sets it).

#include <cstdlib>

#include "hold_run.h"

using namespace hold;

int main() {
  setenv("TZ", "America/New_York", 1);
  tzset();
  int64_t d1130 = days_from_civil(2026, 11, 30);
  RawRows rows;
  for(int k = 0; k < 10; k++)                      // 09:30-15:30 ET hourly bars, 11/30 to 12/09
    for(int h = 0; h < 7; h++) {
      Ts t = from_wall(d1130 + k, 9 + h, 30);
      rows.push_back({double(t / US), 10, 10, 10, 10, 1000});
    }
  int calls = 0;
  HoldData data;
  data.now = from_wall(days_from_civil(2026, 12, 9), 15, 0);
  data.fetch = [&](const std::vector<std::string> &syms, const std::string &, const std::string &start) {
    calls++;
    int64_t from = 0;
    parse_day(start, from);
    std::map<std::string, RawRows> out;
    for(auto &s : syms)
      for(auto &r : rows) if(et_day((Ts)r[0] * US) >= from) out[s].push_back(r);
    return out;
  };
  data.prefetch_hourly({"X"}, from_wall(days_from_civil(2026, 12, 8), 9, 0));
  data.prefetch_hourly({"Y"}, from_wall(days_from_civil(2026, 12, 1), 9, 0));
  auto got = data.hourly_since("X", from_wall(days_from_civil(2026, 12, 3), 9, 0));
  std::string first = got.empty() ? "none" : day_iso(et_day(got.front().t));
  if(first != "2026-12-03" || calls != 3) {
    std::cout << "FAIL: first bar " << first << " (want 2026-12-03), fetches " << calls << " (want 3)\n";
    return 1;
  }
  // a later start is served from the cache (no fetch)
  data.hourly_since("Y", from_wall(days_from_civil(2026, 12, 4), 9, 0));
  if(calls != 3) { std::cout << "FAIL: a later since fetched again (" << calls << " fetches)\n"; return 1; }
  std::cout << "ok\n";
  return 0;
}
