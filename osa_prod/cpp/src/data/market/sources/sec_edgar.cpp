// SPDX-License-Identifier: GPL-3.0-or-later
// sec_edgar.cpp: SEC EDGAR, the supplement of the fundamentals chain (the old OSA cpp/osa_ticker_reader's statements
// and trailing 12 month keys): the ticker -> CIK table and one company's XBRL company facts. Requests only; the
// fetch is the market service's (market_guard.h). The SEC wants a User-Agent naming a contact: the header is the key
// store record's user_agent field, filled at fetch time, so no osa_prod file holds a name or an address.
#include <cstdio>

#include "sources.h"

namespace osa::market::sources {

const char *const SEC_KEY_RECORD = "market/sec_edgar";

Request sec_company_tickers_request() {
  Request r;
  r.source = "sec_edgar";
  r.label = "sec_company_tickers";
  r.url = "https://www.sec.gov/files/company_tickers.json";   // public-endpoint: SEC EDGAR
  r.headers = {{"User-Agent", "{key:user_agent}"}, {"Accept", "application/json"}};
  r.key_record = SEC_KEY_RECORD;
  return r;
}

Request sec_companyfacts_request(long long cik) {
  char url[96];
  std::snprintf(url, sizeof url, "https://data.sec.gov/api/xbrl/companyfacts/CIK%010lld.json", cik);   // public-endpoint: SEC EDGAR
  Request r;
  r.source = "sec_edgar";
  r.label = "sec_companyfacts";
  r.url = url;
  r.headers = {{"User-Agent", "{key:user_agent}"}, {"Accept", "application/json"}};
  r.key_record = SEC_KEY_RECORD;
  return r;
}

}  // namespace osa::market::sources
