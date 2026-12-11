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
// osa_premium_inputs: the premium list's inputs in C++ (the production
// twin of python -m osa_sip.premium_cpp inputs, which reads the newest
// input snapshot's pickled universe): the model params' premium keys, the
// default 3x ETF pool, and the newest published SIP run's universe as
// [Ticker, Price, ATR, Avg_Volume, Market_Cap] rows. The run is the newest
// C++ driver run folder ($OSAvar/osa_sip_run_cpp/driver/<stamp>, its
// inputs/universe.csv: the universe frame a Python snapshot pickles).
//
//   osa_premium_inputs [--data DIR]  ->  stdout: the JSON osa_premium_list --inputs reads
// ----------------------------------------------------------- //
#include <filesystem>
#include <iostream>

#include "sip_inputs.h"
#include "sip_run_csv.h"
#include "driver_records.h"

std::string sipinputs::py_float_repr(double x) { return siprun::py_repr(x); }

int main(int argc, char **argv) {
  setenv("TZ", "America/New_York", 1);
  tzset();
  namespace fs = std::filesystem;
  using sipdriver::ojson;
  std::string data;
  for(int i = 1; i < argc; i++) {
    std::string a = argv[i];
    if(a == "--data" && i + 1 < argc) data = argv[++i];
    else { std::cerr << "usage: osa_premium_inputs [--data DIR]\n"; return 64; }
  }
  if(data.empty()) { const char *d = getenv("OSA_DATA"); data = d && *d ? d : std::string(getenv("HOME")) + "/osa_data"; }
  const char *ov = getenv("OSAvar");
  std::string var = ov && *ov ? ov : data + "/var";
  sipdriver::ModelParams mp = sipdriver::read_model_params(sipdriver::params_file(var));
  static const ojson DEFAULTS = sipdriver::literal_json(osa_sip_driver::MODEL_DEFAULTS_JSON);
  ojson p = ojson::object();
  for(auto it = DEFAULTS["sip"].begin(); it != DEFAULTS["sip"].end(); ++it)
    if(it.key().rfind("premium_", 0) == 0 || it.key().rfind("price_tier_", 0) == 0)
      p[it.key()] = mp.params["sip"].contains(it.key()) ? mp.params["sip"][it.key()] : it.value();
  // the newest published driver run
  std::vector<std::string> runs;
  std::error_code ec;
  for(auto &e : fs::directory_iterator(var + "/osa_sip_run_cpp/driver", ec))
    if(e.is_directory() && fs::exists(e.path() / "out" / "lists.json") && fs::exists(e.path() / "inputs" / "universe.csv"))
      runs.push_back(e.path().filename().string());
  std::sort(runs.begin(), runs.end());
  ojson out = ojson::object();
  out["params"] = p;
  out["etf_pool_3x"] = DEFAULTS["sip"]["etf_pool_3x"];
  out["snapshot"] = runs.empty() ? "" : runs.back();
  if(runs.empty()) out["universe"] = nullptr;
  else {
    siprun::Table t;
    std::string err;
    if(!siprun::read_csv(var + "/osa_sip_run_cpp/driver/" + runs.back() + "/inputs/universe.csv", t, err) || t.size() == 0) out["universe"] = nullptr;
    else {
      ojson rows = ojson::array();
      auto num = [&](size_t r, const char *k) -> ojson {
        if(!t.has(k)) return nullptr;
        double x;
        std::string s = t.cell(r, k);
        if(!sipdriver::parse_float_text(s, x) || !std::isfinite(x)) return nullptr;
        return x;
      };
      for(size_t r = 0; r < t.size(); r++) {
        std::string tk = t.has("Ticker") ? sipdriver::upper(sipdriver::pstrip(t.cell(r, "Ticker"))) : "";
        rows.push_back(ojson::array({tk, num(r, "Price"), num(r, "ATR"), num(r, "Avg_Volume"), num(r, "Market_Cap")}));
      }
      out["universe"] = rows;
    }
  }
  std::cout << sipinputs::py_dumps(out) << "\n";
  return 0;
}
