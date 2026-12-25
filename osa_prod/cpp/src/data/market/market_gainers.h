// SPDX-License-Identifier: GPL-3.0-or-later
// market_gainers.h: the gainers scan (the old OSA cpp/osa_fetch/alpaca_gainers.h), through the quotes chain as the
// service quotes_gainers (alpaca_sip -> yfinance -> alpaca_iex; docs/market_data.md "Gainers scan").
//   alpaca_sip / alpaca_iex  every tradable US-listed stock's snapshot (the asset list cached 20 hours in
//                            var/osa_sip/cache/alpaca_assets.json, 1000 symbols a request), its move against the
//                            session's reference close, the price floor and quote spread, the best `top` by move with
//                            their session dollar volume from 1 minute bars; the losers the same way down
//   yfinance                 Yahoo's day_gainers and day_losers screens (no spread, no bars: dollar volume = price x
//                            volume; every row Passed)
// The answer is the old OSA's scan document, {"scanned", "seen", "losers", "bars", "error", "source"}, written to
// var/osa_sip/scan/alpaca_scan.json under the output root. The SIP fast gainers pass and the gainers file OOA reads
// (screeners/sip/gainers/alpaca_gainers.json, sip_gainers.h) are made from it.
#ifndef OSA_MARKET_GAINERS_H
#define OSA_MARKET_GAINERS_H

#include <map>
#include <string>

#include "market_json.h"
#include "news_source.h"
#include "provider_chain.h"
#include "types.h"

namespace osa::market {

struct GainersConfig {
  double min_price = 0, max_spread_pct = 5, min_change = 0.02, min_dollar_volume = 0;
  int top = 40;
  int pool = 0;   // A278 (market_config.h GainersSettings): 0, the top movers by change; > top, the top that pass
                  // pool_min_price and pool_min_dollar_volume first, of this many
  double pool_min_price = 0, pool_min_dollar_volume = 500000;
  bool losers = true;
};

struct GainersReport {
  data::CycleReport cycle;
  OJ scan;                 // the scan document (null when nothing answered)
  std::string file;        // the scan file written ("" when none)
};

// the session phase at now: pre (04:00-09:30), regular, post (16:00-20:00), closed
std::string scan_phase(Ts now);
// the tradable US-listed stocks (symbol -> name), the cache (younger than 20 h) or the trading API (filtered as
// the old OSA filters it; the cache rewritten); false with why when neither answered
bool tradable_assets(news::Fetcher &f, const std::string &cache, std::map<std::string, std::string> &names, std::string &why);
// one scan at now
GainersReport gainers_cycle(data::ProviderChain &chain, news::Fetcher &f, const GainersConfig &cfg, const std::string &out_root, Ts now);

}  // namespace osa::market

#endif
