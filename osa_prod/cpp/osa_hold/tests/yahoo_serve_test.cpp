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

// yahoo_serve_test: drives hold::YahooServe (yahoo_serve.h) against fake children (automate/tests/run_yahoo_serve_tests.sh
// writes them): N requests of one op, one line out per request ("ok <symbol>[ <reader>]" or "error <message>"), then
// "restarts <n>".
//
//   yahoo_serve_test N [OP]   OSA_YAHOO_SERVE_MODULE / OSA_TICKER_READER / OSA_YAHOO_SOURCE / OSA_DATA_FEEDS /
//                             OSA_YAHOO_SERVE_TIMEOUT / PYTHONPATH as the test sets them

#include <fcntl.h>
#include <sys/stat.h>

#include <charconv>
#include <cmath>
#include <iostream>

#include "yahoo_serve.h"

namespace {
std::string repr_float(double x) {
  char b[64]; auto r = std::to_chars(b, b + sizeof b, x); return std::string(b, r.ptr);
}
}
std::string sipinputs::py_float_repr(double x) { return repr_float(x); }

int main(int argc, char **argv) {
  int n = argc > 1 ? std::atoi(argv[1]) : 3;
  std::string op = argc > 2 ? argv[2] : "info";
  hold::YahooServe y;
  if(!y.start("python3", 0, 0.1, 0.0, "OSA_TEST")) { std::cout << "start failed\n"; return 1; }
  for(int i = 0; i < n; i++) {
    try {
      hold::J a = y.ask(hold::J{{"op", op}, {"symbol", "T" + std::to_string(i)}});
      std::string src = a.value("src", "");
      std::string keys;                                        // YST_SHOW_KEYS=1: the info keys and their values
      if(std::getenv("YST_SHOW_KEYS") && a.contains("info") && a["info"].is_object())
        for(auto it = a["info"].begin(); it != a["info"].end(); ++it) keys += (keys.empty() ? " " : ",") + it.key() + "=" + it.value().dump();
      std::cout << "ok " << a.value("echo", "") << (src.empty() ? "" : " " + src) << keys << "\n";
    } catch(const std::exception &e) { std::cout << "error " << e.what() << "\n"; }
    // YST_FLIP=FILE: after the first request the feeds flag file says free (its mtime moved on, as an edit would)
    if(const char *flip = std::getenv("YST_FLIP"); flip && *flip && i == 0) {
      std::ofstream(flip) << "free\n";
      struct timespec ts[2]; clock_gettime(CLOCK_REALTIME, &ts[0]); ts[0].tv_sec += 5; ts[1] = ts[0];
      utimensat(AT_FDCWD, flip, ts, 0);
    }
  }
  std::cout << "restarts " << y.restarts << "\n";
  y.stop();
  return 0;
}
