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

// osa_db_paths_sweep_test DIR: PublishDir() removes every retired copy (.<name>.tmp-old-<ns>) in the folder past the
// 2 minute grace, whatever its name, and leaves live data, recent copies and half-made copies (12/04/2026)
#include "osa_db_paths.h"
#include <cstdio>
#include <fstream>
namespace fs = std::filesystem;
int main(int, char **argv) {
  fs::path d = argv[1]; fs::remove_all(d); fs::create_directories(d);
  int64_t now = osadb::NowNs(), old = now - 600LL * 1000000000LL;
  auto mk = [&](const std::string &n) { fs::create_directories(d / n); std::ofstream(d / n / "f") << "x"; };
  mk(".2026-11-17.tmp-old-" + std::to_string(old));          // another name, old: goes
  mk(".patterns.tmp-old-" + std::to_string(old));            // old: goes
  mk(".x.tmp-old-" + std::to_string(now));                   // inside the grace: stays
  mk(".y.tmp-old-12abc");                                    // not a timestamp: stays
  mk("2026-11-17"); mk(".z.tmp-123");                        // live data, a half-made copy: stay
  mk("src"); mk("dst");
  std::string why;
  bool ok = osadb::PublishDir((d / "src").string(), (d / "dst").string(), &why);
  int n = 0; for(auto &e : fs::directory_iterator(d)) { (void)e; n++; }
  bool good = ok && !fs::exists(d / (".2026-11-17.tmp-old-" + std::to_string(old))) && !fs::exists(d / (".patterns.tmp-old-" + std::to_string(old))) &&
              fs::exists(d / (".x.tmp-old-" + std::to_string(now))) && fs::exists(d / ".y.tmp-old-12abc") && fs::exists(d / "2026-11-17") && fs::exists(d / ".z.tmp-123");
  printf("%s publish=%d entries=%d %s\n", good ? "PASS" : "FAIL", ok, n, why.c_str());
  for(auto &e : fs::directory_iterator(d)) printf("  %s\n", e.path().filename().c_str());
  return good ? 0 : 1;
}
