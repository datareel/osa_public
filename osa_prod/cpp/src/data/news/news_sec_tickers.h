// SPDX-License-Identifier: GPL-3.0-or-later
// news_sec_tickers.h: the refresh of the SEC's CIK -> ticker table, $OSA_PROD_DATA/news/sec/company_tickers.json, that
// the sec news source (sources/sec.cpp) and the e-mail source's listed tickers read (CHANGELOG A112). the old OSA
// fetched it again whenever the file was a day old (news_apis.cpp SecBase::cik_map); osa_prod had no writer, so the table
// aged from the takeover on and a new listing's filings got no symbol (dropped).
//
// `osa_services news sec-tickers --live [--max-age-hours H] [--force]`, the manager job news_sec_tickers (daily): one GET
// of www.sec.gov/files/company_tickers.json with the sec source's User-Agent (key store record news/sec, field
// user_agent) when the file is older than max_age_sec (default 20 h). The answer replaces the file only when it is
// JSON with at least min_rows rows of {cik_str, ticker} (a short or broken answer never replaces a good table);
// otherwise the old file stays and the run fails (exit 1: the job's failure streak alerts after 3 days). Refused
// unless --live, the job enabled, osa_prod owning the feeds and the feed news/sec enabled in etc/feeds.json.
#ifndef OSA_NEWS_SEC_TICKERS_H
#define OSA_NEWS_SEC_TICKERS_H

#include <string>

#include "news_source.h"

namespace osa::news {

struct SecTickersRefresh {
  bool fresh = false;     // the file was new enough: nothing asked
  bool fetched = false;   // a request was sent
  bool written = false;   // the file was replaced
  int status = 0;
  size_t rows = 0;        // the rows of the answer (written) or of the file kept (fresh)
  std::string error;
};

std::string sec_tickers_path(const std::string &prod_data);   // $OSA_PROD_DATA/news/sec/company_tickers.json
Request sec_tickers_request();
// The {cik_str, ticker} rows of a company_tickers.json text (object of rows or array); 0 when not JSON
size_t sec_tickers_rows(const std::string &text);
SecTickersRefresh refresh_sec_tickers(Fetcher &f, const std::string &prod_data, Ts now, int max_age_sec = 20 * 3600,
                                      size_t min_rows = 5000, bool force = false);

}  // namespace osa::news

#endif
