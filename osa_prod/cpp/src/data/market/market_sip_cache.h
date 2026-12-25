// SPDX-License-Identifier: GPL-3.0-or-later
// market_sip_cache.h: the trader's prior-days and higher-timeframe bar caches (the old OSA cpp/osa_trader/mtf_feed.h
// prior_m1 and htf_fetch), written by the market feed since osa_prod runs no trader. OTT (its "Osa" provider) reads them,
// so the paths and bytes stay the old OSA's (an OTT contract, docs/market_data.md; the forecast cone is dropped):
//
//   var/osa_sip/cache/mtf/<day>/<SYM>.json   the raw provider 1 minute records of the 3 weekdays before <day>
//       (04:00 ET of the first to 00:00 ET of <day>, adjustment raw): [{"c", "h", "l", "n", "o", "t", "v", "vw"}, ...]
//   var/osa_sip/cache/htf/<day>/<SYM>.json   {"daily": [1Day records, <day> - 430 to <day> + 1],
//       "m60": [1Hour records, <day> - 95 to <day> + 1]} (adjustment split)
//
// Python json.dumps text (", " and ": "), no newline; a symbol the provider has no bars for is written as [] (mtf) or
// empty lists (htf), a failed request writes nothing (asked again next poll). An mtf file is written once; today's
// htf file again when older than htf_refresh_sec (the trader's 30 minute TTL). Day folders kept keep_days.
#ifndef OSA_MARKET_SIP_CACHE_H
#define OSA_MARKET_SIP_CACHE_H

#include <string>
#include <vector>

#include "market_bars.h"
#include "news_source.h"

namespace osa::market {

// mtf_feed._prior_days: the n weekdays before day (holidays included), oldest first
std::vector<long> prior_weekdays(long day, int n = 3);

std::string mtf_path(const std::string &out_root, long day, const std::string &sym);
std::string htf_path(const std::string &out_root, long day, const std::string &sym);
// the file texts from the provider's records
std::string mtf_text(const std::vector<OJ> &records);
std::string htf_text(const std::vector<OJ> &daily, const std::vector<OJ> &m60);

struct SipCacheReport {
  int mtf = 0, htf = 0, requests = 0, failed = 0;
  std::string error;
};
// Write what is missing for symbols on day today_et(now), and today's htf files older than htf_refresh_sec (0: never
// again); a file's age is now - its modification time, so a replay at a past now writes only what is missing
SipCacheReport sip_cache_poll(news::Fetcher &f, const std::vector<std::string> &chain, const std::string &out_root,
                              const std::vector<std::string> &symbols, Ts now, int htf_refresh_sec);

}  // namespace osa::market

#endif
