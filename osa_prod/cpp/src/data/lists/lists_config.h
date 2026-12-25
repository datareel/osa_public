// SPDX-License-Identifier: GPL-3.0-or-later
// lists_config.h: the list builders' typed settings ($OSA_PROD_DATA/etc/lists.json; every key optional, the defaults
// are the old OSA's values on 2026-12-14). Unknown keys, wrong kinds and out-of-range values are refused on load.
//
// The ETF and premium list files copy their settings into a "params" block. A key's kind (whole number or float) is
// part of that file's text (the old OSA writes "etf_lookback": 10 but "etf_min_atr_pct": 4.0), so each field has one
// declared kind and is written with it.
#ifndef OSA_LISTS_CONFIG_H
#define OSA_LISTS_CONFIG_H

#include <string>
#include <vector>

#include "json_io.h"

namespace osa::lists {

struct ListsConfig {
  // ETF list (etf_effective.json): the 3x pool ranked by speed
  std::vector<std::string> etf_pool_3x, etf_allowlist, etf_denylist;
  long etf_lookback = 10, etf_norm_lookback = 20, etf_max = 6, etf_max_age_hours = 36;
  double etf_min_atr_pct = 4.0, etf_min_intraday_range_pct = 3.5;
  long etf_min_avg_volume = 1000000, etf_min_dollar_volume = 100000000;
  bool etf_add_to_run = true;
  // premium list (premium_effective.json)
  std::vector<std::string> premium_seed, premium_allowlist, premium_denylist;
  long premium_max = 20, premium_atr_days = 14, premium_volume_days = 20;
  double premium_min_price = 20.0, premium_min_atr_usd = 4.0, premium_min_dollar_volume = 500000000.0,
         premium_min_market_cap = 2000000000.0, premium_max_age_hours = 84.0;
  // asset names (asset_names.json): an answer with fewer names never counts
  long asset_names_min = 5000;
  // overnight list (sip_daytrade_night.inc.html): the old OSA's SIP settings of the same names without "night_"
  // (news_min_price, min_price, daytrade_top, tech_gate, tech_max_adr, tech_max_rsi, tech_min_hold, tech_low_slack,
  // tech_min_bars, tech_min_data)
  double night_news_min_price = 0, night_min_price = 0;
  long night_top = 10;
  bool night_tech_gate = true;
  double night_max_adr = 5.0, night_max_rsi = 85.0, night_min_hold = 0.5, night_low_slack = 0.002;
  long night_min_bars = 6, night_min_data = 3;
  // the key store record the Alpaca requests name (fields key_id, secret); never a key value
  std::string alpaca_key_record = "lists/alpaca";

  ListsConfig();   // the old OSA's defaults (the pools and the seed)
  J etf_params() const;       // the "params" block of etf_effective.json
  J premium_params() const;   // the "params" block of premium_effective.json
};

// Read $prod_data/etc/lists.json (a missing file = the defaults). false with why on a bad file (nothing applied).
bool load_lists_config(const std::string &prod_data, ListsConfig &out, std::string &why);
bool parse_lists_config(const J &obj, ListsConfig &out, std::string &why);

}  // namespace osa::lists

#endif
