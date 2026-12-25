// SPDX-License-Identifier: GPL-3.0-or-later
// market_tech.h: the technical entry checks' bars before the day (job market_tech_bars, off as shipped; the checks:
// cpp/src/cores/tech_checks.h, docs/tech_checks.md).
//
// Once a day per stock: when a stock first shows up on a list of the day (a SIP list CSV of a core, or the hourly
// volume picks), its bars before the day are asked of the Alpaca bars API (alpaca_sip, split adjusted, through the
// "alpaca-data" limiter of the hourly jobs) and kept for the day:
//   $OSA_PROD_DATA/market/tech_bars/<YYYY-MM-DD>/<SYM>.json   (schema tech_bars/1)
//   {"schema", "symbol", "day", "made", "bars": {"1m": [[t, o, h, l, c, v], ...], "5m", "15m", "1h", "1d"}}
// 1m: the trading day before (04:00-20:00 ET, at most 260 bars); 5m: the 10 trading days before, 15m: 25, 1h: 120
// (04:00-20:00 ET; the trader makes the 4 hour bars of them), each at most 300 bars; 1d: the regular sessions' daily
// bars of about 300 trading days, t = 09:30 ET of the day. The day's own bars come from the trader's 1 minute bars,
// so nothing is asked again in the day. Days older than keep_days are removed.
#ifndef OSA_MARKET_TECH_H
#define OSA_MARKET_TECH_H

#include <string>
#include <vector>

#include "calendar.h"
#include "json_io.h"
#include "market_bars.h"
#include "news_source.h"
#include "types.h"

namespace osa::market {

struct TechBarsConfig {
  std::vector<std::string> list_files;   // SIP list CSVs (their Ticker column)
  bool hv_picks = true;                  // and every hourly volume pick of the day
  std::vector<std::string> symbols;      // and these
  int max_new = 200;                     // stocks fetched by one run (the rest next run)
  size_t chunk = 50;                     // stocks per request
  int keep_days = 5;
};
struct TechBarsReport {
  std::string day, skipped, error;
  std::vector<std::string> written, failed;
  int wanted = 0, requests = 0;
};
// the symbols of the day: the lists' tickers, the day's picks and cfg.symbols (valid tickers, sorted, once each)
std::vector<std::string> tech_symbols(const std::string &prod_data, const cal::Date &day, const TechBarsConfig &cfg);
// one pass: fetches the stocks of tech_symbols that have no file of the day yet. f: the paced fetcher.
TechBarsReport tech_bars_cycle(news::Fetcher &f, const std::string &prod_data, Ts now, const TechBarsConfig &cfg = {},
                               double deadline = 0);
// one stock's file from the fetched bars (each frame cut and capped as above); exposed for the tests
J tech_bars_doc(const std::string &symbol, const cal::Date &day, Ts made, const std::vector<RawBar> &m1,
                const std::vector<RawBar> &m5, const std::vector<RawBar> &m15, const std::vector<RawBar> &h1,
                const std::vector<RawBar> &d1);

}  // namespace osa::market

#endif
