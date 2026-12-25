// SPDX-License-Identifier: GPL-3.0-or-later
// yahoo.cpp: the Yahoo Finance endpoints the old OSA reached through the Python yfinance package (python/osa_yahoo:
// yf.download / .history -> the chart API, .info -> quoteSummary + quote, .option_chain -> options,
// yfinance.screen -> the predefined screens), called here directly over the same HTTP layer as every other source.
// The free backup of the quotes, screener, fundamentals and options chains. No key: Yahoo wants a session cookie
// and its crumb, which YahooGate (market_yahoo.h) gets once per run and fills in. Every job that runs these ships
// disabled, and none runs while the old OSA owns the feeds.
#include <stdexcept>

#include "sources.h"

namespace osa::market::sources {

namespace {
const char *UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125 Safari/537.36";
Request base(const std::string &source, const std::string &url) {
  Request r;
  r.source = source;
  r.label = "yahoo";
  r.url = url;
  r.headers = {{"User-Agent", UA}, {"Accept", "application/json"}};
  return r;
}
std::string join(const std::vector<std::string> &v) {
  std::string s;
  for(size_t i = 0; i < v.size(); i++) s += (i ? "," : "") + v[i];
  return s;
}
}  // namespace

bool is_yahoo(const Request &r) { return r.label == "yahoo" || r.label == "yahoo_session"; }

Request yahoo_cookie_request() {
  Request r = base("yfinance", "https://fc.yahoo.com/");   // public-endpoint: Yahoo Finance
  r.label = "yahoo_session";
  return r;
}

Request yahoo_crumb_request() {
  Request r = base("yfinance", "https://query1.finance.yahoo.com/v1/test/getcrumb");   // public-endpoint: Yahoo Finance
  r.label = "yahoo_session";
  return r;
}

Request yahoo_chart_request(const std::string &symbol, const std::string &interval, Ts period1, Ts period2, bool prepost) {
  Request r = base("yfinance", "https://query2.finance.yahoo.com/v8/finance/chart/" + symbol);   // public-endpoint: Yahoo Finance
  r.params = {{"period1", std::to_string(period1)}, {"period2", std::to_string(period2)}, {"interval", interval},
              {"includePrePost", prepost ? "true" : "false"}, {"events", "div,splits"}};
  r.symbols = {symbol};
  return r;
}

Request yahoo_quote_request(const std::vector<std::string> &symbols) {
  if(symbols.size() > 50) throw std::invalid_argument("at most 50 symbols in one Yahoo quote request");
  Request r = base("yfinance", "https://query1.finance.yahoo.com/v7/finance/quote");   // public-endpoint: Yahoo Finance
  r.params = {{"symbols", join(symbols)}, {"formatted", "false"}, {"lang", "en-US"}, {"region", "US"}, {"crumb", "{crumb}"}};
  r.symbols = symbols;
  return r;
}

Request yahoo_summary_request(const std::string &symbol, const std::string &modules) {
  Request r = base("yfinance", "https://query2.finance.yahoo.com/v10/finance/quoteSummary/" + symbol);   // public-endpoint: Yahoo Finance
  r.params = {{"modules", modules}, {"formatted", "false"}, {"lang", "en-US"}, {"region", "US"}, {"crumb", "{crumb}"}};
  r.symbols = {symbol};
  return r;
}

Request yahoo_options_request(const std::string &symbol, Ts date) {
  Request r = base("yfinance_options", "https://query2.finance.yahoo.com/v7/finance/options/" + symbol);   // public-endpoint: Yahoo Finance
  if(date > 0) r.params.push_back({"date", std::to_string(date)});
  r.params.push_back({"crumb", "{crumb}"});
  r.symbols = {symbol};
  return r;
}

Request yahoo_screen_request(const std::string &screen, int count) {
  Request r = base("yfinance_screens", "https://query1.finance.yahoo.com/v1/finance/screener/predefined/saved");   // public-endpoint: Yahoo Finance
  r.params = {{"scrIds", screen}, {"count", std::to_string(count)}, {"formatted", "false"}, {"lang", "en-US"}, {"region", "US"},
              {"crumb", "{crumb}"}};
  return r;
}

}  // namespace osa::market::sources
