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

// hold_pool_test: one stock pool (hold_universe.h stock_pool with the hold_pool_sources.h sources) as JSON on stdout,
// for automate/tests/run_osa_hold_features_tests.sh (recorded answers: OSA_HOLD_POOL_REPLAY=DIR).
//
//   hold_pool_test ROOT SOURCE RANK_BY POOL SEED_FILE
//   -> {"source": "...", "rows": [{"ticker", "rank", "market_cap", "dollar_volume", "price", "company", "sector"}]}
//
// NOTICE: Rules based estimate from public market data. It is not financial advice.

#include <charconv>
#include <iostream>

#include "hold_pool_sources.h"

static std::string repr_float(double x) {
  char b[64];
  auto r = std::to_chars(b, b + sizeof b, x);
  return std::string(b, r.ptr);
}
std::string sipinputs::py_float_repr(double x) { return repr_float(x); }

int main(int argc, char **argv) {
  if(argc != 6) { std::cerr << "usage: hold_pool_test ROOT SOURCE RANK_BY POOL SEED_FILE\n"; return 64; }
  hold::PoolSettings s;
  s.source = argv[2]; s.rank_by = argv[3]; s.pool = std::atoi(argv[4]);
  auto log = [](const std::string &lv, const std::string &m) { std::cerr << lv << " [osa_hold.universe] " << m << "\n"; };
  hold::use_pool_sources(log);
  auto pool = hold::stock_pool(argv[1], s, argv[5], log);
  nlohmann::json rows = nlohmann::json::array();
  auto num = [](double v) { return v == v ? nlohmann::json(v) : nlohmann::json(); };
  for(auto &r : pool.first)
    rows.push_back({{"ticker", r.ticker}, {"rank", r.rank}, {"market_cap", num(r.market_cap)}, {"dollar_volume", num(r.dollar_volume)},
                    {"price", num(r.price)}, {"company", r.company}, {"sector", r.sector}});
  std::cout << nlohmann::json{{"source", pool.second}, {"rows", rows}}.dump() << "\n";
  return 0;
}
