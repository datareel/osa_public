// SPDX-License-Identifier: GPL-3.0-or-later
// finviz.cpp: the table export requests (the old OSA cpp/osa_fetch/finviz.h export_url and cpp/osa_market_reader
// finviz_url): the quote poller's overview tables and the whole-market info table. Its jobs (market_quotes,
// market_info_table) ship disabled.
#include <map>
#include <stdexcept>

#include "sources.h"

namespace osa::market::sources {

const char *const TABLES_KEY_RECORD = "market/finviz";

namespace {
const char *URL = "https://elite.finviz.com/export";   // the old export.ashx answers 301 here (the old OSA, 11/04)   // public-endpoint: Finviz
const char *UA = "OSA market data (Finviz Elite export)";
}  // namespace

std::string exchange_filter(const std::string &exchange) {
  static const std::map<std::string, std::string> ex = {{"NASDAQ", "exch_nasd"}, {"NYSE", "exch_nyse"}, {"AMEX", "exch_amex"}};
  auto it = ex.find(exchange);
  if(it == ex.end()) throw std::invalid_argument("unknown exchange " + exchange);
  return it->second;
}

Request table_request(int view, const std::string &filters, const std::string &columns, const std::string &tickers) {
  Request r;
  r.source = "finviz";
  r.label = "finviz";
  r.url = URL;
  r.params = {{"v", std::to_string(view)}};
  if(!filters.empty()) r.params.push_back({"f", filters});
  if(!tickers.empty()) r.params.push_back({"t", tickers});
  if(!columns.empty() && view == 152) r.params.push_back({"c", columns});
  r.params.push_back({"auth", "{key:auth_token}"});
  if(!columns.empty() && view != 152) r.params.push_back({"c", columns});
  r.headers = {{"User-Agent", UA}};
  r.key_record = TABLES_KEY_RECORD;
  return r;
}

Request info_table_request() { return table_request(152, "", "1,2,3,4,5,6,11,16,24,25,30,31,63,65,67,74,76,81,84,134", ""); }

int view_code(const std::string &t) {
  static const std::map<std::string, int> m = {{"overview", 111}, {"valuation", 121}, {"ownership", 131}, {"performance", 141},
                                               {"financial", 161}, {"technical", 171}, {"afterhours", 152}, {"profile", 152}};
  auto it = m.find(t);
  return it == m.end() ? -1 : it->second;
}

Request export_request(int view, const std::string &filters, const std::string &columns, const std::string &sort) {
  Request r;
  r.source = "finviz_elite";
  r.label = "finviz";
  r.url = URL;
  r.params = {{"v", std::to_string(view)}, {"f", filters}, {"auth", "{key:auth_token}"}};
  if(!columns.empty()) r.params.push_back({"c", columns});
  if(!sort.empty()) r.params.push_back({"o", sort});
  r.headers = {{"User-Agent", UA}};
  r.key_record = TABLES_KEY_RECORD;
  return r;
}

Request ticker_export_request(const std::string &symbol) {
  std::string cols;
  for(int i = 0; i <= 160; i++) cols += (i ? "," : "") + std::to_string(i);
  Request r = table_request(152, "", cols, symbol);
  r.source = "finviz_elite";
  r.symbols = {symbol};
  return r;
}

Request profile_request() { return export_request(152, "", "1,2,3,4,6,25,30,31,68", ""); }

bool table_head_ok(const std::string &body) {
  size_t o = body.size() >= 3 && static_cast<unsigned char>(body[0]) == 0xef && static_cast<unsigned char>(body[1]) == 0xbb &&
                     static_cast<unsigned char>(body[2]) == 0xbf
                 ? 3
                 : 0;
  return body.compare(o, 9, "\"Ticker\",") == 0 || body.compare(o, 7, "Ticker,") == 0;
}

}  // namespace osa::market::sources
