// SPDX-License-Identifier: GPL-3.0-or-later
// market_fetch.h: the guard every market fetch passes, and the paged bars fetch over the provider chain.
//
// Guard (owner rule: "we cannot duplicate the feeds or they will get capped"): one poller per provider. the old OSA polls
// the market-data providers until the takeover, so osa_prod fetches only when all three hold:
//   1. the command was given --live;
//   2. its job in the jobs file is enabled (every market job ships disabled);
//   3. osa_prod owns the feeds: $OSA_PROD_DATA/etc/feeds_owner.json {"schema": "feeds_owner/1", "owner": "osa"}, read by the
//      shared guard data::read_feeds_owner (provider_chain.h). A missing or bad file means the old OSA owns them and
//      every osa_prod fetch is refused.
#ifndef OSA_MARKET_FETCH_H
#define OSA_MARKET_FETCH_H

#include <map>
#include <string>
#include <vector>

#include "market_bars.h"
#include "news_source.h"
#include "provider_chain.h"

namespace osa::market {

bool osa_owns_feeds(const std::string &prod_data, std::string &why);
bool job_enabled(const std::string &jobs_json, const std::string &job);
// all three checks; why names the first that fails
bool live_allowed(const std::string &prod_data, const std::string &jobs_json, const std::string &job, bool live, std::string &why);

// Recorded answers (tests, replays): DIR/index.tsv lines "<file>\t<url with its {key:...} placeholders>", each file
// one body (status 200). A request with no recorded answer gets status 0 "no recorded answer". Every URL asked is kept.
class RecordedFetcher : public news::Fetcher {
public:
  bool load(const std::string &dir, std::string *why = nullptr);
  void add(const std::string &url, const std::string &body, int status = 200) { answers_[url] = {status, body}; }
  news::Response get(const news::Request &r) override;
  std::vector<std::string> asked;

private:
  std::map<std::string, std::pair<int, std::string>> answers_;
};

struct BarsQuery {
  std::vector<std::string> symbols;   // as the caller names them
  std::string timeframe = "1Min";     // 1Min 5Min 30Min 1Day
  Ts start = 0, end = 0;              // UTC s; end 0 = up to now
  std::string adjustment = "all";
  Frame frame = Frame::Minute;
  int lo = 240, hi = 1200;            // minute window (US Eastern)
  bool volume_int = true;
  size_t chunk = 100;                 // symbols per request
  Ts now = 0;                         // the poll's time (a Yahoo chart request needs an end: end, else now, else the clock)
};
struct BarsResult {
  BarSet bars;                        // caller symbol -> bars
  std::vector<std::string> missing;   // no bars (or not on the API, or their request failed)
  std::vector<std::string> invalid;   // the API called them invalid (an HTTP 400 "invalid symbol: X"; asked again without)
  std::string error;                  // the last failed request's error ("" = every request answered)
  int requests = 0, failed = 0;
  std::map<std::string, int> by_source;   // answered requests per source of the chain
  std::map<std::string, int> failed_by_source;          // chunks a source of the chain did not answer
  std::map<std::string, std::string> error_by_source;   // its last error
};

// What each source of the chain did over one cycle's fetches (many fetch_bars calls), for the provider chain's
// record (provider_chain.h): a source that failed any chunk did not answer the cycle
struct SourceTally {
  std::map<std::string, int> answered, failed;
  std::map<std::string, std::string> error;
  void add(const BarsResult &r);
  std::map<std::string, data::Attempt> attempts() const;
  bool any() const { return !answered.empty() || !failed.empty(); }
};
// Every page of every chunk; a source "yfinance" (the free backup, market_yahoo.h) is asked one chart per symbol,
// through the YahooGate the caller wraps the fetcher in. A chunk that fails at one source of the chain is asked of the next; a failed chunk costs
// only its own symbols
BarsResult fetch_bars(news::Fetcher &f, const std::vector<std::string> &chain, const BarsQuery &q);

}  // namespace osa::market

#endif
