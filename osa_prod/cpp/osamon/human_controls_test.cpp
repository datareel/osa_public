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

// Writes human controls and commands the way the control panel does, for tests/test_human.py's C++ check:
//   osamon_human_test HUMAN_DIR DAY
// and the owner's files that left var/ (install 2026-11-02n), for tests/test_paths_config_overrides.py:
//   osamon_human_test --paths ROOT      prints human=<file> actions=<file> and appends one action record
#include "human_controls.h"
#include <cstdio>
#include <string>
using namespace osamon;
int main(int argc, char **argv)
{
  if(argc == 3 && std::string(argv[1]) == "--paths") {
    std::string root = argv[2];
    printf("human=%s\nactions=%s\n", RegressionOverrideFile(root, "sip", "human.json").c_str(),
           HumanActionsFile(root).c_str());
    return AppendHumanAction(root, { {"action", "test"}, {"by", "osamon_human_test"} }) ? 0 : 1;
  }
  if(argc != 3) { fprintf(stderr, "usage: osamon_human_test HUMAN_DIR DAY\n"); return 2; }
  std::string dir = argv[1], day = argv[2], error, id;
  nlohmann::json doc = LoadHumanControls(dir, day);
  doc["pause_entries"]["post"] = true;
  doc["tickers"]["RUN"] = { {"block", true}, {"size_factor", 0.5}, {"buy_offset_pct", -1.0}, {"reason", "c++ test"} };
  if(!SaveHumanControls(dir, doc, error)) { fprintf(stderr, "%s\n", error.c_str()); return 1; }
  if(!WriteHumanCommand(dir, "RUN", "cancel_buys", "c++ test", id, error)) { fprintf(stderr, "%s\n", error.c_str()); return 1; }
  std::string id2;
  if(!WriteHumanCommand(dir, "RUN", "reprice_buy", "c++ test", id2, error,
                        { {"order", "osa261021RUNb2"}, {"price", 9.55} })) { fprintf(stderr, "%s\n", error.c_str()); return 1; }
  printf("%s\n%s\n%s\n", id.c_str(), id2.c_str(), HumanSummary(LoadHumanControls(dir, day)).c_str());
  return 0;
}
