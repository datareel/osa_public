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
// osa_sip_inputs: the SIP run's inputs gather in C++ (sip_inputs.h;
// docs/automation/osa_sip_run_cpp.md, "Inputs gather in C++").
//
//   osa_sip_inputs --request FILE --out DIR
//
// The request (JSON) names the run's time, phase, settings and the
// files to gather from (the screens, the bars feed lines, the news
// database, the hot list, the profile table, the OSA data folder for
// the regression corrections, the TAM reports). DIR gets the run inputs
// folder osa_sip_run reads (meta.json, universe.csv, gainers.csv,
// news_hot.json, bars.jsonl, bar_errors.json, bar_sources.json,
// corrections.json, inputs.json, *_dtypes.json). stdout: one JSON line
// (counts, seconds per step, the table / corrections file read). Exit 0
// written, 1 failed (stderr says why), 64 usage. No network.
// ----------------------------------------------------------- //
#include <cstdio>
#include <iostream>

#include "sip_inputs.h"
#include "sip_run_csv.h"

std::string sipinputs::py_float_repr(double x) { return siprun::py_repr(x); }

static int usage() {
  std::cerr << "osa_sip_inputs --request FILE --out DIR\n";
  return 64;
}

int main(int argc, char **argv) {
  setenv("TZ", "America/New_York", 1);         // the run's market clock, as the Python run's
  tzset();
  std::string request, out;
  for(int i = 1; i < argc; i++) {
    std::string a = argv[i];
    auto val = [&]() -> std::string { return i + 1 < argc ? argv[++i] : ""; };
    if(a == "--request") request = val();
    else if(a == "--out") out = val();
    else return usage();
  }
  if(request.empty() || out.empty()) return usage();
  sipinputs::ojson j;
  if(!osafetch::read_ojson(request, j)) { std::cerr << "osa_sip_inputs: unreadable request " << request << "\n"; return 1; }
  sipinputs::Request rq;
  std::string err;
  if(!sipinputs::parse_request(j, rq, err)) { std::cerr << "osa_sip_inputs: " << err << "\n"; return 1; }
  sipinputs::Gathered g;
  try { g = sipinputs::gather(rq, out); }
  catch(const std::exception &e) { g.error = e.what(); }
  if(!g.error.empty()) { std::cerr << "osa_sip_inputs: " << g.error << "\n"; return 1; }
  std::cout << g.summary.dump() << "\n";
  return 0;
}
