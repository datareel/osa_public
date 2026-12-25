// SPDX-License-Identifier: GPL-3.0-or-later
// hold_pool.h: the TAM / FAM stock pool (the old OSA cpp/osa_hold/hold_universe.h): the newest saved screener tables
// (overview joined with ownership, at most 96 hours old) under the old OSA's var/stock_market_data, else the screener chain's
// universe file (var/osa_screener/universe.csv, A444: its backup providers when Finviz is down), else the seed list;
// then the model's floors (price, market cap, dollar volume; a missing number passes), no funds, ranked (TAM: dollar
// volume, FAM: market cap), the first `pool`. No market-data call is made here: the old OSA's two network sources (the Finviz
// Elite export and the Nasdaq screener) are the market_screener job's.
#ifndef OSA_HDATA_HOLD_POOL_H
#define OSA_HDATA_HOLD_POOL_H

#include <functional>
#include <map>
#include <string>
#include <vector>

namespace osa::hdata {

struct PoolSettings {
  int pool = 150;
  std::string rank_by = "dollar_volume";   // or market_cap
  double min_price = 0.0, min_market_cap = 2e9, min_dollar_volume = 20e6, max_age_hours = 96.0;
  std::string source = "auto";              // auto (tables, screener, seed) | tables | screener | seed
};

struct PoolRow {
  std::string ticker, company, sector, industry;
  double market_cap, price, volume, avg_volume, dollar_volume;
  long rank = 0;
};

// universe.parse_number: 1.5, '-1.15%', '1.2M', '$3.40'; '-' / '' -> NaN (a plain number as pandas reads it)
double parse_number(const std::string &t);

using PoolLog = std::function<void(const std::string &level, const std::string &text)>;
// (the pool, the source used: "tables" | "screener" | "seed" | "" when none answered). now_s: the run's time (UTC seconds)
std::pair<std::vector<PoolRow>, std::string> stock_pool(const std::string &tables_dir, const std::string &seed_file,
                                                        const PoolSettings &s, double now_s, const PoolLog &log);

}  // namespace osa::hdata

#endif
