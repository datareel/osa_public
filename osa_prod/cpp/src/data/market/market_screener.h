// SPDX-License-Identifier: GPL-3.0-or-later
// market_screener.h: the screener and fundamentals tables, through the provider chain (docs/data_providers.md,
// docs/market_data.md "Screener and fundamentals").
//
// screener (chain finviz_elite -> nasdaq_screener -> yfinance_screens), `osa_services market screener`:
//   finviz_elite      the overview, technical, performance and ownership tables (one export per exchange, NASDAQ,
//                     NYSE, AMEX, average volume over 2M), each saved as the old OSA's SIP run saves it:
//                     var/stock_market_data/finvizelite_<table>_stock_table_<YYYYMMDD>_<HHMMSS>_<epoch>.csv ("No."
//                     left out, Market Cap / Shares Outstanding / Shares Float x 1e6 and Average Volume x 1e3 as
//                     Python floats; US Eastern stamp). A table saved less than max_age_h ago is not asked again.
//   nasdaq_screener   every listed stock (last sale, change, volume, market cap, sector, industry)
//   yfinance_screens  the predefined screens (most_actives, day_gainers, day_losers, small_cap_gainers)
//   Each answer also writes the one universe file of the chain, var/osa_screener/universe.csv (Ticker, Company,
//   Price, Change (a fraction), Volume, Market_Cap, Sector, Industry, Source: the old OSA's universe columns) and
//   universe.json ({"provider", "updated", "rows"}). The backups never write the Finviz table files: readers that
//   want Finviz's columns keep the last good ones (their age shows), and the chain status says FAIL.
//
// fundamentals (chain finviz_elite -> yfinance), `osa_services market fundamentals`:
//   finviz_elite      the profile table (every listing, one export, 9 columns) saved as
//                     var/stock_market_data/finvizelite_profile_stock_table_<stamp>_<epoch>.csv, then
//                     market/inputs/inputs.json from it
//   yfinance          quoteSummary per symbol (at most max_symbols a cycle, paced by YahooGate) -> inputs.json
//   inputs.json is the old OSA's (osa_market_feed): {"updated": US Eastern time, "symbols": {SYM: {floatShares,
//   sharesShort, shortPercentOfFloat, shortRatio, marketCap, longName, shortName, sector, industry, news_count,
//   tagged_news_count, latest_news, news_tags, source}}}, symbols = the feed's (SIP lists, extra_symbols, --symbols;
//   no index fund). A symbol the cycle could not answer keeps its last entry. OTT and OOA read the short interest
//   and float fields.
#ifndef OSA_MARKET_SCREENER_H
#define OSA_MARKET_SCREENER_H

#include <string>
#include <vector>

#include "market_json.h"
#include "news_source.h"
#include "provider_chain.h"
#include "types.h"

namespace osa::market {

struct ScreenerConfig {
  std::vector<std::string> tables = {"overview", "technical", "performance", "ownership"};
  std::string avg_volume_filter = "sh_avgvol_o2000";
  // A259 (H9): a saved table is downloaded again past 20 minutes (the old OSA's SIP run read 0.5 h): the job runs every 30
  // minutes, so the gather (finviz_max_age 0.5 h) always finds a fresh one
  double max_age_h = 1.0 / 3;
  std::vector<std::string> yahoo_screens = {"most_actives", "day_gainers", "day_losers", "small_cap_gainers"};
  int yahoo_count = 100;
};
struct FundamentalsConfig {
  double profile_max_age_h = 1.0 / 3;   // A259: as max_age_h
  int max_symbols = 40;     // Yahoo quoteSummary requests a cycle (the backup)
  int news_days = 3;
};

// a table export: the header and the rows as text ("No." left out)
struct TextTable {
  std::vector<std::string> cols;
  std::vector<std::vector<std::string>> rows;
  int col(const std::string &name) const;
};
bool parse_export(const std::string &body, TextTable &t, std::string &why);
// the screener job's one table export (one table, one exchange, the average-volume filter): the job asks it per
// exchange; the daily feed probe asks the overview of NASDAQ with the same request and checks it with parse_export
// (the overview export starts with "No.", not "Ticker": CHANGELOG A227)
news::Request screener_export_request(const std::string &table, const std::string &exchange, const std::string &avg_volume_filter);
// the old OSA write_table_file: the table text (magnitude columns scaled) and the saved name
std::string table_file_text(const TextTable &t);
std::string table_file_name(const std::string &table, Ts now);
// the newest saved table of a kind at most max_age_h old ("" when none)
std::string latest_table(const std::string &dir, const std::string &table, double max_age_h, Ts now);

struct ScreenerReport {
  data::CycleReport cycle;
  std::vector<std::string> files, log;
  int rows = 0;
};
// one screener cycle at now; out_root: the output root (the old OSA's layout). Nothing is fetched while the old OSA owns
// the feeds (the chain writes HELD).
ScreenerReport screener_cycle(data::ProviderChain &chain, news::Fetcher &f, const ScreenerConfig &cfg, const std::string &out_root, Ts now);

struct FundamentalsReport {
  data::CycleReport cycle;
  std::vector<std::string> files, log;
  int symbols = 0, answered = 0;
};
// one fundamentals cycle for symbols (the feed's); prod_data: the news store is read from it for the news fields
FundamentalsReport fundamentals_cycle(data::ProviderChain &chain, news::Fetcher &f, const FundamentalsConfig &cfg, const std::string &out_root,
                                      const std::string &prod_data, const std::vector<std::string> &symbols, Ts now);

}  // namespace osa::market

#endif
