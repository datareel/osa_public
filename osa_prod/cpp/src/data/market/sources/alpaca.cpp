// SPDX-License-Identifier: GPL-3.0-or-later
// alpaca.cpp: the bars API requests (the old OSA cpp/osa_fetch/alpaca_bars.h and cpp/osa_trader/alpaca_data.h): the one
// endpoint osa_prod would call for bars. Its job (market_feed, market_history) ships disabled. A231: the option contracts
// (open interest) and option snapshots of the TAM report (the old OSA cpp/osa_ticker_reader), read only.
#include <algorithm>
#include <cctype>
#include <stdexcept>

#include "market_bars.h"
#include "sources.h"

namespace osa::market::sources {

const char *const BARS_KEY_RECORD = "market/alpaca";

const std::vector<std::string> &bar_source_names() {
  static const std::vector<std::string> n = {"alpaca_sip", "alpaca_iex", "yfinance"};   // yfinance: market_yahoo.h
  return n;
}

Request bars_request(const std::string &source, const std::vector<std::string> &symbols, const std::string &timeframe, Ts start,
                     Ts end, const std::string &adjustment, const std::string &page_token) {
  if(source != "alpaca_sip" && source != "alpaca_iex") throw std::invalid_argument("unknown bar source " + source);
  Request r;
  r.source = source;
  r.label = source;
  r.url = "https://data.alpaca.markets/v2/stocks/bars";   // public-endpoint: Alpaca
  std::string syms;
  for(size_t i = 0; i < symbols.size(); i++) syms += (i ? "," : "") + symbols[i];
  r.params = {{"symbols", syms}, {"timeframe", timeframe}, {"start", iso_utc(start)}};
  if(end > 0) r.params.push_back({"end", iso_utc(end)});
  r.params.insert(r.params.end(), {{"limit", "10000"}, {"feed", source == "alpaca_iex" ? "iex" : "sip"}, {"adjustment", adjustment},
                                   {"sort", "asc"}});
  if(!page_token.empty()) r.params.push_back({"page_token", page_token});
  r.headers = {{"APCA-API-KEY-ID", "{key:key_id}"}, {"APCA-API-SECRET-KEY", "{key:secret_key}"}, {"Accept", "application/json"}};   // guard-ok: the broker's public header names, no key
  r.key_record = BARS_KEY_RECORD;
  r.symbols = symbols;
  return r;
}

Request assets_request() {
  Request r;
  r.source = "alpaca_sip";
  r.label = "alpaca_assets";
  r.url = "https://api.alpaca.markets/v2/assets";   // public-endpoint: Alpaca
  r.params = {{"status", "active"}, {"asset_class", "us_equity"}};
  r.headers = {{"APCA-API-KEY-ID", "{key:key_id}"}, {"APCA-API-SECRET-KEY", "{key:secret_key}"}, {"Accept", "application/json"}};   // guard-ok: the broker's public header names, no key
  r.key_record = BARS_KEY_RECORD;
  return r;
}

Request snapshots_request(const std::string &source, const std::vector<std::string> &symbols, const std::string &feed) {
  if(source != "alpaca_sip" && source != "alpaca_iex") throw std::invalid_argument("unknown snapshot source " + source);
  if(!feed.empty() && feed != "sip" && feed != "boats") throw std::invalid_argument("unknown snapshot feed " + feed);
  Request r;
  r.source = source;
  r.label = source;
  r.url = "https://data.alpaca.markets/v2/stocks/snapshots";   // public-endpoint: Alpaca
  std::string syms;
  for(size_t i = 0; i < symbols.size(); i++) syms += (i ? "," : "") + symbols[i];
  r.params = {{"symbols", syms}, {"feed", source == "alpaca_iex" ? "iex" : feed.empty() ? "sip" : feed}};
  r.headers = {{"APCA-API-KEY-ID", "{key:key_id}"}, {"APCA-API-SECRET-KEY", "{key:secret_key}"}, {"Accept", "application/json"}};   // guard-ok: the broker's public header names, no key
  r.key_record = BARS_KEY_RECORD;
  r.symbols = symbols;
  return r;
}

Request corporate_actions_request(const std::string &symbol, const std::string &start, const std::string &end, const std::string &page_token) {
  // the old OSA's alpaca_symbol: no index / foreign / class-slash symbols; '-' as '.'
  std::string a = symbol;
  if(a.empty() || a.size() > 10) a.clear();
  for(auto &c : a) {
    if(c == '-') c = '.';
    c = static_cast<char>(std::toupper(static_cast<unsigned char>(c)));
    if(!std::isalnum(static_cast<unsigned char>(c)) && c != '.') {
      a.clear();
      break;
    }
  }
  size_t dot = a.rfind('.');
  if(!a.empty() && dot != std::string::npos && a.size() - dot - 1 >= 1 && a.size() - dot - 1 <= 3) {
    bool alpha = true;
    for(size_t i = dot + 1; i < a.size(); i++) alpha &= std::isupper(static_cast<unsigned char>(a[i])) != 0;
    if(alpha && symbol.find('.') != std::string::npos) a.clear();   // a foreign listing (the old OSA refuses ".XX" as given)
  }
  Request r;
  r.source = "alpaca_sip";
  r.label = "alpaca_corporate_actions";
  r.url = a.empty() ? "" : "https://data.alpaca.markets/v1/corporate-actions";   // public-endpoint: Alpaca
  r.params = {{"symbols", a}, {"types", "forward_split,reverse_split"}, {"start", start}, {"end", end}, {"limit", "1000"}};
  if(!page_token.empty()) r.params.push_back({"page_token", page_token});
  r.headers = {{"APCA-API-KEY-ID", "{key:key_id}"}, {"APCA-API-SECRET-KEY", "{key:secret_key}"}, {"Accept", "application/json"}};   // guard-ok: the broker's public header names, no key
  r.key_record = BARS_KEY_RECORD;
  r.symbols = {symbol};
  return r;
}

Request borrow_quotes_request(const std::vector<std::string> &symbols) {
  Request r;
  r.source = "alpaca_sip";
  r.label = "alpaca_borrow_quotes";
  r.url = "https://api.alpaca.markets/v1/locates/quotes";   // public-endpoint: Alpaca
  std::string syms;
  for(size_t i = 0; i < symbols.size(); i++) syms += (i ? "," : "") + symbols[i];
  r.params = {{"symbols", syms}};
  r.headers = {{"APCA-API-KEY-ID", "{key:key_id}"}, {"APCA-API-SECRET-KEY", "{key:secret_key}"}, {"Accept", "application/json"}};   // guard-ok: the broker's public header names, no key
  r.key_record = BARS_KEY_RECORD;
  r.symbols = symbols;
  return r;
}

std::string alpaca_underlying(const std::string &symbol) {
  std::string a = symbol;
  if(a.empty() || a.size() > 10) return "";
  int dots = 0;
  for(auto &c : a) {
    if(c == '-') c = '.';
    c = static_cast<char>(std::toupper(static_cast<unsigned char>(c)));
    if(c == '.') dots++;
    else if(!std::isalnum(static_cast<unsigned char>(c))) return "";
  }
  if(dots > 1 || a.front() == '.' || a.back() == '.') return "";
  size_t dot = a.find('.');
  if(dot != std::string::npos && symbol.find('.') != std::string::npos && a.size() - dot - 1 >= 2) return "";   // "X.TO": a foreign listing
  return a;
}

static const char *const kTradingHosts[2] = {"https://api.alpaca.markets/v2/options/contracts", "https://paper-api.alpaca.markets/v2/options/contracts"};   // public-endpoint: Alpaca

Request option_contracts_request(int host, const std::string &underlying, const std::string &from, const std::string &to, int limit,
                                 const std::string &page_token) {
  if(host < 0 || host > 1) throw std::invalid_argument("option contracts: host 0 (live) or 1 (paper)");
  Request r;
  r.source = "alpaca_contracts";
  r.label = host == 0 ? "alpaca_contracts" : "alpaca_contracts_paper";
  r.url = kTradingHosts[host];
  r.params = {{"underlying_symbols", underlying}, {"status", "active"}, {"expiration_date_gte", from}, {"expiration_date_lte", to},
              {"limit", std::to_string(std::clamp(limit, 1, 10000))}};
  if(!page_token.empty()) r.params.push_back({"page_token", page_token});
  r.headers = {{"APCA-API-KEY-ID", "{key:key_id}"}, {"APCA-API-SECRET-KEY", "{key:secret_key}"}, {"Accept", "application/json"}};   // guard-ok: the broker's public header names, no key
  r.key_record = BARS_KEY_RECORD;
  r.symbols = {underlying};
  return r;
}

Request option_snapshots_request(const std::string &underlying, const std::string &feed, const std::string &from, const std::string &to, int limit,
                                 const std::string &page_token) {
  if(feed != "paid" && feed != "indicative") throw std::invalid_argument("unknown option snapshot feed " + feed);
  Request r;
  r.source = "alpaca_contracts";
  r.label = "alpaca_option_snapshots";
  r.url = "https://data.alpaca.markets/v1beta1/options/snapshots/" + underlying;   // public-endpoint: Alpaca
  r.params = {{"feed", feed == "paid" ? "opra" : "indicative"}};   // no-feeds-ok: Alpaca's feed parameter value (no host)
  r.params.insert(r.params.end(), {{"expiration_date_gte", from}, {"expiration_date_lte", to}, {"limit", std::to_string(std::clamp(limit, 1, 1000))}});
  if(!page_token.empty()) r.params.push_back({"page_token", page_token});
  r.headers = {{"APCA-API-KEY-ID", "{key:key_id}"}, {"APCA-API-SECRET-KEY", "{key:secret_key}"}, {"Accept", "application/json"}};   // guard-ok: the broker's public header names, no key
  r.key_record = BARS_KEY_RECORD;
  r.symbols = {underlying};
  return r;
}

}
