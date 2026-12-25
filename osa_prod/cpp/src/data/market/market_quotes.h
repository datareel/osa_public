// SPDX-License-Identifier: GPL-3.0-or-later
// market_quotes.h: osa_prod's port of the old OSA's SIP quote poller (cpp/osa_sip_quotes, automate/osa_sip_quote_poller.sh;
// every 5 minutes 04:00-20:55 on trading days). The day trade picks (in_root's screeners/sip/reports/
// sip_daytrade_top10.csv and today's _pre / _regular / _post lists, read only), one table export per exchange
// (NASDAQ, NYSE, AMEX) narrowed to the picks' price band (the broad table when the band misses a pick), and one tick
// per pick appended to the output root's screeners/sip/quotes/<ET day>.csv:
//
//   Time,Ticker,Price,Volume
//   2026-12-14T04:00:02.616739-05:00,AVGO,350.8,59660256.0
//
// exactly as the old OSA appends it (pandas to_csv: Price round(x, 4) and Volume as Python floats); day files kept
// keep_days. The SIP plan producer's fallback bars and the trade report read the quote files.
#ifndef OSA_MARKET_QUOTES_H
#define OSA_MARKET_QUOTES_H

#include <functional>
#include <string>
#include <vector>

#include "market_config.h"
#include "news_source.h"
#include "types.h"

namespace osa::market {

struct Pick {
  std::string ticker;
  bool has_price = false;
  double price = 0;
};
// the picks of in_root's reports for an ET day (the session lists only when one of their Session_Day is that day)
std::vector<Pick> read_picks(const std::string &reports_dir, const std::string &day);

struct QuotesReport {
  int rc = 0;               // 0 done (ticks written, or nothing to write), 3 the append failed
  int picks = 0, wrote = 0, requests = 0;
  std::string note;         // what happened, one line
  std::string missing;      // picks with no tick
};
// One poll at now (UTC s) + usec (the stamp's microseconds); pause: called between two exchanges' exports (live: 2 s)
QuotesReport quotes_poll(news::Fetcher &f, const QuotesConfig &cfg, const std::string &in_root, const std::string &out_root, Ts now,
                         long usec, const std::function<void()> &pause = nullptr);

// the stamp, as pandas writes Timestamp(now).tz_localize('America/New_York').isoformat()
std::string market_iso(Ts now, long usec);
// pandas' CSV float parser (17 digits summed in a double, one multiply or divide by a power of ten): NaN when not a number
double pandas_xstrtod(const std::string &text);
// Finviz's number text: "1,234", "$5", "12%" (a fraction), "1.5M"; NaN when not a number
double parse_number(const std::string &text);

}  // namespace osa::market

#endif
