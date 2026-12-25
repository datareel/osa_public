// SPDX-License-Identifier: GPL-3.0-or-later
// market_config.h: the market data service's typed settings, one Field table, read from $OSA_PROD_DATA/etc/market.json
// (else the repo's etc/market.json, else the defaults). Unknown keys, wrong kinds, out-of-range values, unknown
// sources and anything that looks like a credential are refused: the loader keeps the defaults and says why.
#ifndef OSA_MARKET_CONFIG_H
#define OSA_MARKET_CONFIG_H

#include <string>
#include <vector>

#include "json_io.h"

namespace osa::market {

struct FeedConfig {
  int every_sec = 60;                 // the feed service's poll interval
  int recent_days = 5;                // daily bars asked again each poll (calendar days back)
  std::string history_period = "1y";  // the daily backfill, once a day per symbol
  std::string prior_period = "5d";    // the earlier days' 5 minute bars on the day's first poll
  std::vector<std::string> index_symbols = {"SPY", "QQQ", "SOXX"};
  std::vector<std::string> bars_chain = {"alpaca_sip"};   // paid primary first
  int bars1m_keep_days = 30;         // day folders kept of var/osa_sip/cache/bars1m, mtf and htf
  bool sip_cache = true;              // write the trader's mtf / htf caches (OTT reads them)
  std::string sip_cache_symbols = "candidates";   // D51: candidates (sip_candidates.csv) | listed (every listed symbol)
  int htf_refresh_sec = 1800;         // today's htf file asked again when older (0: once a day)
  int alert_after_failed_polls = 3;
};
struct QuotesConfig {
  double band_pad = 0.25;             // the narrowed export's price band: [low x (1 - pad), high x (1 + pad)]
  int keep_days = 15;                 // quote day files kept
  std::string avg_volume_filter = "sh_avgvol_o2000";
  int retries = 3;
};
// A231: the TAM report's Alpaca option contracts (provider alpaca_contracts of the options chain): the open interest
// of each contract, merged by OCC symbol with the quotes and implied volatility of the option snapshots. Once per
// TAM report run (job market_tam_report, its own process), read only.
struct TamOptionsConfig {
  int max_symbols = 200;              // the most tickers a run asks Alpaca about (the rest go on down the chain)
  int rate_per_min = 150;             // the most Alpaca requests a minute (contracts and snapshots together)
  int connect_timeout_sec = 10;       // each request's connect
  int request_timeout_sec = 30;       // each request, connect included
  int max_retries = 3;                // a 429, a transport error or a 5xx is sent again at most this often
  int backoff_base_sec = 5;           // the wait after such an answer with no Retry-After, doubled per retry
  int backoff_cap_sec = 120;          // the longest wait (a Retry-After longer than this stops Alpaca for the run)
  int max_pages = 50;                 // the most pages of one list (contracts limit 10000, snapshots limit 1000 a page)
  std::string snapshot_feed = "paid"; // paid (the paid options feed; indicative when the key has none: 401 / 403) | indicative | none
};
// A278: the gainers scan. the old OSA (and osa_prod until A278) kept the top 40 movers by change before the dollar volume
// limit, so thin penny names took the places; pool > 0 ranks that many movers, reads their session bars, and keeps
// the top 40 of those at pool_min_price or more with pool_min_dollar_volume or more in the session first (then the
// rest). 0: the old OSA's way (the default)
struct GainersSettings {
  int pool = 0;
  double pool_min_price = 0, pool_min_dollar_volume = 500000;
};
struct MarketConfig {
  GainersSettings gainers;
  FeedConfig feed;
  QuotesConfig quotes;
  TamOptionsConfig tam_options;
};

// parse a config object; false with why (the defaults stay in out for what was not applied)
bool parse_config(const J &j, MarketConfig &out, std::string &why);
// the config file in use and its values (defaults when there is none); why says what was refused
MarketConfig load_config(const std::string &prod_data, const std::string &repo_dir, std::string &why);

}  // namespace osa::market

#endif
