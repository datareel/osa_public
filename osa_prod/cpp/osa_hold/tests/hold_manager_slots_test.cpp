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

// hold_manager_slots_test: the TAM / FAM manager's day slots with the hold trader off and on (osam::hold::day_slots,
// load_config, catch_up_key, timeout_key), printed for fixed days and configs so automate/tests/
// run_osa_hold_trader_tests.sh can compare them with osa_public's python/osa_hold/osa_hold/manager.py.
//
//   hold_manager_slots_test DIR     -> the lines (DIR: a scratch folder for the config files)
//
// NOTICE: Rules based automation from public market data. It is not financial advice.

#include <cstdio>
#include <cstdlib>
#include <string>

#include "hold_manager.h"

using namespace osam;

int main(int argc, char **argv) {
  if(argc != 2) { std::fprintf(stderr, "usage: hold_manager_slots_test DIR\n"); return 64; }
  std::string dir = argv[1];
  setenv("OSA_DATA", dir.c_str(), 1); setenv("OSAvar", (dir + "/var").c_str(), 1);
  const char *configs[] = {"{}", "{\"trader_mode\": \"virtual\"}", "{\"trader_mode\": \"dry_run\", \"trader_stops\": [\"10:00\"]}",
                           "{\"trader_mode\": \"paper\"}", "{\"trader_mode\": \"virtual\", \"trader_stops\": [], \"agent_points\": [[\"entry_review\", \"09:15\"], [\"pick_review\", \"20:45\"]]}", "{\"agent_points\": [[\"nope\", \"09:15\"]]}", "{\"trader_mode\": \"virtual\", \"trader_cycle\": [\"9:7x\"]}"};
  const char *days[] = {"2026-11-23", "2026-11-27"};       // a Monday; the day after Thanksgiving (13:00 close)
  for(const char *model : {"tam", "fam"}) {
    int n = 0;
    for(const char *c : configs) {
      std::string path = dir + "/c" + std::to_string(n++) + ".json";
      FILE *f = std::fopen(path.c_str(), "w");
      if(!f) return 1;
      std::fputs(c, f);
      std::fclose(f);
      json cfg;
      try { cfg = hold::load_config(model, path); }
      catch(const std::exception &e) { std::printf("%s %s: refused: %s\n", model, c, e.what()); continue; }
      std::printf("%s %s: mode %s\n", model, c, cfg["trader_mode"].get<std::string>().c_str());
      for(const char *d : days) {
        int y, m, dd;
        std::sscanf(d, "%d-%d-%d", &y, &m, &dd);
        std::string line;
        for(auto &s : hold::day_slots(cfg, Date{y, m, dd})) line += " " + s.kind + "@" + s.at;
        std::printf("  %s:%s\n", d, line.c_str());
      }
    }
    for(const char *k : {"full", "follow", "cycle", "stops", "agent:entry_review"})
      std::printf("%s %s: %s %s\n", model, k, hold::catch_up_key(k).c_str(), hold::timeout_key(k).c_str());
  }
  return 0;
}
