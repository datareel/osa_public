// SPDX-License-Identifier: GPL-3.0-or-later
// market_snapshots.h: the live quote snapshots of every listed stock, for the news hot path (pm_triggers, ah_watch,
// gap_plan: `osa_services news hot minute|boats`), through the quotes chain as the service quotes_snapshots_<feed>
// (docs/market_data.md "Live snapshots").
//   alpaca_sip   every tradable US-listed stock (the asset list cached 20 hours in var/osa_sip/cache/alpaca_assets.json),
//                1000 symbols a request, feed sip or boats (the overnight venue)
//   yfinance     the free backup, partial: Yahoo's predefined screens (the day's most active, gainers, losers) and the
//                watch symbols' quotes, in the same shape; feed sip only (Yahoo has no overnight venue)
//   alpaca_iex   the IEX feed (feed sip only)
// The answer is Alpaca's snapshots document {SYM: {latestTrade{p,t}, dailyBar{t,c,v,vw}, prevDailyBar{c}}} plus
// "_source" (a string: a snapshots reader skips it), written to market/snapshots/<feed>/<epoch>.json under the output
// root; the names to market/snapshots/assets.json {SYM: name} when the asset list answered. The newest `keep` files are
// kept. The hot path reads the newest file at or before its minute (news_hot.h FileMarket, snaps_dir =
// <root>/market/snapshots).
#ifndef OSA_MARKET_SNAPSHOTS_H
#define OSA_MARKET_SNAPSHOTS_H

#include <string>
#include <vector>

#include "market_json.h"
#include "news_source.h"
#include "provider_chain.h"
#include "types.h"

namespace osa::market {

struct SnapshotsConfig {
  std::vector<std::string> yahoo_screens = {"most_actives", "day_gainers", "day_losers", "small_cap_gainers"};
  int yahoo_count = 100;       // rows a screen
  int yahoo_quote_max = 200;   // watch symbols quoted (50 a request)
  int keep = 30;               // files kept a feed
};

struct SnapshotsReport {
  data::CycleReport cycle;
  size_t symbols = 0;
  std::string file;   // the snapshots file written ("" when none)
};

// the service name of a feed's chain: quotes_snapshots_sip / quotes_snapshots_boats
std::string snapshots_service(const std::string &feed);
// why a feed's cycle at now asks nothing ("" = run it): sip outside 04:00-20:00 ET; boats when the overnight venue's
// session is closed (cal::overnight_open: 20:00 ET before a trading day to 04:00 ET of it; no session Friday 20:00 to
// Sunday 20:00 or the night before a holiday)
std::string snapshots_skip(const std::string &feed, Ts now);
// one Yahoo quote row -> one Alpaca-shaped snapshot (null when it has no price)
OJ yahoo_snapshot(const OJ &quote);
// one cycle at now for feed "sip" or "boats"; watch = symbols the backup quotes besides its screens
SnapshotsReport snapshots_cycle(data::ProviderChain &chain, news::Fetcher &f, const SnapshotsConfig &cfg, const std::string &out_root,
                                const std::string &feed, const std::vector<std::string> &watch, Ts now);

}  // namespace osa::market

#endif
