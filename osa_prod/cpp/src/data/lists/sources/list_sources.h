// SPDX-License-Identifier: GPL-3.0-or-later
// list_sources.h: the provider calls of the list builders (docs/lists.md). The only place in osa_prod outside the news sources
// where a provider host may be named (CTest no_market_data_feeds), and only while every lists_* job in etc/jobs.json
// is disabled. A source builds its requests and parses the answers; it never fetches. The fetch is a Fetcher
// (news_source.h): DisabledFetcher by default, DirFetcher for recorded answers (tests, replays), the live one only
// when the feeds-owner guard says osa_prod owns the feeds and the list's job is enabled.
#ifndef OSA_LISTS_LIST_SOURCES_H
#define OSA_LISTS_LIST_SOURCES_H

#include <map>
#include <string>
#include <vector>

#include "asset_names.h"
#include "lists_common.h"
#include "news_source.h"

namespace osa::lists {

using osa::news::Fetcher;
using osa::news::Request;
using osa::news::Response;

// Recorded answers: the k-th request of a label is answered by DIR/<label>.<k>.json (k from 1). A missing file
// answers status 0 "no recorded answer". (A file DIR/<label>.<k>.status may hold another HTTP status.)
class DirFetcher : public Fetcher {
public:
  explicit DirFetcher(std::string dir) : dir_(std::move(dir)) {}
  Response get(const Request &r) override;
  std::vector<Request> asked;   // every request, in order (tests)
private:
  std::string dir_;
  std::map<std::string, int> seq_;
};

// ---- daily bars (Alpaca stock bars, 1Day, split and dividend adjusted, SIP feed) ----
struct DailyFetch {
  BarsBySymbol bars;
  std::vector<std::string> missing;   // asked, no bars (or not an Alpaca symbol)
  std::vector<std::string> invalid;   // Alpaca called it invalid (also missing)
  std::string error;                  // the last request's failure ("" = every request answered)
  int requests = 0, failed = 0;
};
// The bars of symbols from first_day (US Eastern midnight) on, 100 symbols a request, every page; a request that
// fails leaves its symbols missing; an "invalid symbol: X" answer asks again without X.
DailyFetch fetch_daily_bars(Fetcher &f, const std::vector<std::string> &symbols, const std::string &first_day,
                            const std::string &key_record);
// one page of an answer: {"bars": {SYM: [{"t", "o", "h", "l", "c", "v"}]}, "next_page_token"}; false with why
bool parse_daily_page(const std::string &body, std::map<std::string, std::vector<DailyBar>> &out, std::string &next_token,
                      std::string &why);
std::string alpaca_symbol(const std::string &s);   // "" when Alpaca cannot be asked about it

// ---- the assets list (Alpaca trading API /v2/assets: names, no prices) ----
struct AssetsFetch {
  Names names;
  std::string source;   // what answered, or why nothing did
  bool ok = false;      // an answer with at least min_names names
};
AssetsFetch fetch_asset_names(Fetcher &f, const std::string &key_record, long min_names);

}  // namespace osa::lists

#endif
