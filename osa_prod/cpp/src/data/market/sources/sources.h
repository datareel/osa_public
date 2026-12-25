// SPDX-License-Identifier: GPL-3.0-or-later
// sources.h: the market-data requests osa_prod would send, one file per provider (alpaca.cpp, finviz.cpp). A source only
// builds requests; it never fetches. The fetch is a news::Fetcher (DisabledFetcher by default, a recorded one in
// tests, the live CurlFetcher only for `--live` with the job enabled AND osa_prod the feeds owner: market_guard.h). Keys
// are placeholders ({key:<field>}) filled from the key store record named here; osa_prod files never hold a key.
//
// The provider chain, paid primary first (etc/market.json "bars_chain"): alpaca_sip (the paid SIP feed), then
// alpaca_iex (the free feed: its volumes are a part of the market's, so it is not in the default chain).
#ifndef OSA_MARKET_SOURCES_H
#define OSA_MARKET_SOURCES_H

#include <string>
#include <vector>

#include "news_source.h"
#include "types.h"

namespace osa::market::sources {

using news::Request;

// The key store records (drsecrets / EPDB) and their fields; docs/market_data.md names the old OSA's matching keys
extern const char *const BARS_KEY_RECORD;     // fields key_id, secret_key
extern const char *const TABLES_KEY_RECORD;   // field auth_token

// The bar sources of the chain, in the order given; unknown names are refused by the config loader
const std::vector<std::string> &bar_source_names();

// One page of the bars API: symbols (API form, at most 100), timeframe 1Min / 5Min / 30Min / 1Day, start (UTC s),
// end (0 = none), adjustment all / split / raw, page_token ("" = the first page)
Request bars_request(const std::string &source, const std::vector<std::string> &symbols, const std::string &timeframe, Ts start,
                     Ts end, const std::string &adjustment, const std::string &page_token);

// The table export: view (111 overview, 152 custom), filters (f=...: exchange, average volume, country, price band),
// columns (c=...), tickers (t=...); "" leaves a part out. Parameters in the old OSA's order.
Request table_request(int view, const std::string &filters, const std::string &columns, const std::string &tickers);
// the exchange filter codes of the table export
std::string exchange_filter(const std::string &exchange);   // NASDAQ, NYSE, AMEX
// the whole-market table behind var/osa_market_reader/finviz_info.csv (view 152, the old OSA's 20 columns)
Request info_table_request();
// The screener / profile exports as the old OSA's osa_fetch asks them (cpp/osa_fetch/finviz.h export_url): parameters
// v, f, auth, then c (when given) and o (the sort, when given)
Request export_request(int view, const std::string &filters, const std::string &columns, const std::string &sort);
// the view code of a table name: overview 111, valuation 121, ownership 131, performance 141, financial 161,
// technical 171, profile / afterhours 152; -1 when unknown
int view_code(const std::string &table);
// the profile table behind var/stock_market_data/finvizelite_profile_*: every listing (no filter), 9 columns
Request profile_request();
// one company's whole row (view 152, columns 0-160, t=SYMBOL): the old OSA's per-ticker profile read (FAM fundamentals)
Request ticker_export_request(const std::string &symbol);
// a table body is taken only when its first line is the header (Ticker first, quoted or not; a UTF-8 BOM allowed)
bool table_head_ok(const std::string &body);

// ---- Alpaca: the gainers scan (the old OSA cpp/osa_fetch/alpaca_gainers.h) ----
// the active US equities (the trading API's asset list; the scan caches it 20 hours)
Request assets_request();
// one snapshot request: at most 1000 symbols, feed sip (alpaca_sip) or iex (alpaca_iex)
// feed: "" = the source's own (sip / iex); "boats" = the overnight venue (alpaca_sip only)
Request snapshots_request(const std::string &source, const std::vector<std::string> &symbols, const std::string &feed = "");

// what borrowing these stocks costs now (at most 50): a quote only; it reserves nothing and costs nothing
Request borrow_quotes_request(const std::vector<std::string> &symbols);

// one page of a symbol's forward and reverse splits (corporate actions, start..end YYYY-MM-DD; the FAM fundamentals'
// last split and split history); "" when the symbol is not an Alpaca symbol
Request corporate_actions_request(const std::string &symbol, const std::string &start, const std::string &end, const std::string &page_token);

// ---- Alpaca options (A231, provider alpaca_contracts of the options chain; the TAM report only) ----
// The underlying in Alpaca's form ("BRK-B" -> "BRK.B"); "" when it is not an Alpaca symbol (an index "^VIX", a
// foreign listing "X.TO", anything but letters, digits and one class dot)
std::string alpaca_underlying(const std::string &symbol);
// One page of an underlying's option contracts (the trading API's read-only contract list, as the old OSA's
// osa_ticker_reader asked it: open_interest and open_interest_date per contract). host 0 = the live trading host,
// 1 = the paper trading host (asked only when the live one answers 401 / 403: a paper key). status active,
// expirations from..to (YYYY-MM-DD), limit 1..10000, page_token "" = the first page. A GET: nothing is placed.
Request option_contracts_request(int host, const std::string &underlying, const std::string &from, const std::string &to, int limit,
                                 const std::string &page_token);
// One page of an underlying's option snapshots (quote, last trade, daily bars, implied volatility): feed "paid" (the
// paid options feed) or "indicative" (the free one), expirations from..to, limit 1..1000
Request option_snapshots_request(const std::string &underlying, const std::string &feed, const std::string &from, const std::string &to, int limit,
                                 const std::string &page_token);

// ---- Nasdaq: the free screener (every listed stock: last sale, change, volume, market cap) ----
Request nasdaq_screener_request();
// the split calendar (announced and recent splits: the FAM fundamentals' upcoming reverse splits; supplement nasdaq_splits)
Request nasdaq_split_calendar_request();

// ---- SEC EDGAR (sec_edgar.cpp; supplement sec_edgar): the ticker -> CIK table and one company's XBRL facts. The SEC
// asks for a User-Agent naming a contact: it comes from the key store record (never in a osa_prod file); at most 4 a second
extern const char *const SEC_KEY_RECORD;      // field user_agent
Request sec_company_tickers_request();
Request sec_companyfacts_request(long long cik);

// ---- Yahoo (yfinance's endpoints, called directly; the free backup of every chain) ----
// A Yahoo request carries "{crumb}" where Yahoo wants the session crumb; YahooGate (market_yahoo.h) fills it and
// paces every Yahoo request. Sources: yfinance (quotes, fundamentals), yfinance_screens, yfinance_options.
Request yahoo_cookie_request();                     // the session cookie (any answer sets it)
Request yahoo_crumb_request();                      // the crumb for that cookie (the body is the crumb)
// bars: interval 1m 5m 30m 60m 1d; period1 / period2 UTC s (period2 0 = now); pre / post market when prepost
Request yahoo_chart_request(const std::string &symbol, const std::string &interval, Ts period1, Ts period2, bool prepost);
// the quote of up to 50 symbols (price, volume, market cap, float, short ratio ...)
Request yahoo_quote_request(const std::vector<std::string> &symbols);
// a symbol's quoteSummary modules (yfinance .info: defaultKeyStatistics, summaryDetail, price, assetProfile)
Request yahoo_summary_request(const std::string &symbol, const std::string &modules);
// a symbol's option chain (date 0: the nearest expiry, and the list of expiries)
Request yahoo_options_request(const std::string &symbol, Ts date);
// a predefined screen (day_gainers, most_actives, small_cap_gainers, day_losers)
Request yahoo_screen_request(const std::string &screen, int count);
bool is_yahoo(const Request &r);

}  // namespace osa::market::sources

#endif
