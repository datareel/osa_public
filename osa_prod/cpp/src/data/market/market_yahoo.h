// SPDX-License-Identifier: GPL-3.0-or-later
// market_yahoo.h: Yahoo Finance as the free backup (the provider names yfinance, yfinance_screens,
// yfinance_options in etc/providers.json). the old OSA reached Yahoo through the Python yfinance package
// (python/osa_yahoo); osa_prod calls the same endpoints over its one HTTP layer (sources/yahoo.cpp builds the requests).
//
// YahooGate wraps the fetcher: every Yahoo request goes through it, other requests pass untouched.
//   - pacing: gap_sec between two Yahoo requests (2 s, the old OSA's request_delay);
//   - a cap: at most max_requests Yahoo requests per cycle (reset() starts a cycle), so a backup can never turn
//     into a flood of one request per symbol (the old OSA 12/06: about 300 per poll until Yahoo blocked the node);
//   - a stop: after an HTTP 429 no more Yahoo request is sent until reset() (the chain's backoff rests it);
//   - the session: Yahoo's quote, quoteSummary, options and screener endpoints want a crumb tied to a cookie. The
//     gate gets both once (the live fetcher keeps the cookie) and fills "{crumb}" in the request's parameters.
// The parsers turn Yahoo's answers into the forms the services already use: chart bars as Alpaca-shaped records
// ({"t", "o", "h", "l", "c", "v"}, so to_bars, the feed and the caches take them unchanged), quote rows, the info
// fields of quoteSummary (flattened like yfinance's .info), screen rows and option chains.
#ifndef OSA_MARKET_YAHOO_H
#define OSA_MARKET_YAHOO_H

#include <functional>
#include <string>
#include <vector>

#include "market_json.h"
#include "news_source.h"
#include "types.h"

namespace osa::market {

struct YahooLimits {
  double gap_sec = 2.0;     // between two Yahoo requests
  int max_requests = 60;    // per cycle
};

class YahooGate : public news::Fetcher {
public:
  // sleep: called with the seconds to wait before a Yahoo request (tests count, never wait)
  YahooGate(news::Fetcher &inner, YahooLimits lim = {}, std::function<void(double)> sleep = nullptr);
  news::Response get(const news::Request &r) override;
  void reset();                       // a new cycle: the cap and a 429 stop are cleared (the crumb is kept)
  int requests() const { return requests_; }
  bool stopped() const { return !stop_.empty(); }
  const std::string &stop_reason() const { return stop_; }

private:
  bool session(std::string &why);
  news::Response send(const news::Request &r);
  news::Fetcher &inner_;
  YahooLimits lim_;
  std::function<void(double)> sleep_;
  int requests_ = 0;
  bool any_ = false;
  std::string crumb_, stop_;
};

// Yahoo interval of an Alpaca timeframe (1Min 1m, 5Min 5m, 15Min 15m, 30Min 30m, 1Hour 60m, 1Day 1d); "" unknown
std::string yahoo_interval(const std::string &timeframe);
// chart -> Alpaca-shaped records, oldest first. adjustment all: open, high, low and close times adjclose / close
// (yfinance auto_adjust); split and raw: the chart's prices (split adjusted). daily: "t" is the US Eastern midnight
// of the bar's day, as Alpaca dates daily bars. A row with a missing price is skipped.
bool parse_chart(const std::string &body, const std::string &adjustment, bool daily, std::vector<OJ> &records, std::string &why);
// v7 quote -> the result rows (each Yahoo's quote object, as given)
bool parse_quotes(const std::string &body, std::vector<OJ> &rows, std::string &why);
// quoteSummary -> one flat object (every module's fields; {"raw": x} values taken as x), as yfinance's .info
bool parse_summary(const std::string &body, OJ &info, std::string &why);
// predefined screen -> its quote rows
bool parse_screen(const std::string &body, std::vector<OJ> &quotes, std::string &why);
// options -> {"expirations": [UTC s], "calls": [...], "puts": [...]} of the answer's expiry
bool parse_options(const std::string &body, OJ &chain, std::string &why);

}  // namespace osa::market

#endif
