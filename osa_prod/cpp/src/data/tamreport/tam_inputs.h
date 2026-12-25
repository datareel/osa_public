// SPDX-License-Identifier: GPL-3.0-or-later
// tam_inputs.h: what the TAM technical report is made from, through osa_prod's provider chains (docs/market_data.md
// "TAM report"), and one report run (`osa_services market tam-report`). the old OSA's osa_tam_report read everything from
// Yahoo (yfinance through ticker_serve); here each kind of data comes from its chain in etc/providers.json:
//   bars          quotes chain (alpaca_sip, then yfinance): 5 years of daily bars, adjusted (adjustment all), the
//                 volume a whole number; index "YYYY-MM-DD 00:00:00", no zone (yfinance's daily download)
//   options       options chain (alpaca_contracts, OOA's shared files, then yfinance_options): the expirations within
//                 option_days (at most max_expirations) with yfinance's option_chain columns. A231: alpaca_contracts
//                 (tam_options_alpaca.h) is the old OSA's source: Alpaca's option contract list (the open interest) merged
//                 by OCC symbol with its option snapshots (quotes, volume, implied volatility), at most
//                 tam_options.max_symbols tickers a run (etc/market.json). OOA's shared files (schema
//                 ooa_shared_options/1) carry Alpaca snapshots with no open interest, and only during OOA's hours
//                 (the report runs at 03:05 and 20:35), so the OOA provider cannot answer the report. A ticker
//                 Alpaca does not serve, or past the symbol cap, goes on down the chain; landing on the free backup
//                 after an Alpaca failure is a FAIL (a fallback from a paid provider), which the owner sees.
//   fundamentals  fundamentals chain (finviz_elite, then yfinance): the Finviz profile table the fundamentals
//                 service saves (var/stock_market_data/finvizelite_profile_stock_table_*.csv, asked again only
//                 when none is younger than profile_max_age_h): float, short float, short ratio, earnings date;
//                 the backup: Yahoo quoteSummary per ticker
//   catalysts     osa_prod's news store (the news service's items of the last news_days days), the next earnings date and
//                 (A430) the analysts' upgrades and downgrades of the last analyst_days days and the ex-dividend date:
//                 one Yahoo quoteSummary a ticker, the old OSA's source. An extra, not a chain: a failed answer leaves the
//                 rows out, three in a row stop the asking for the run, and the report's result does not change.
// Tickers: every watch list under <profiles>/*/watchlists (the old OSA's osa_tam_watchlists.sh rules: "# PROC:NO"
// skips a list, archive folders skipped, comments and blanks dropped, a line may hold several tickers) and every
// ticker of screeners/tam/reports/tam_top10.csv and screeners/fam/reports/fam_top10.csv (the -x extra tickers).
#ifndef OSA_TAMR_TAM_INPUTS_H
#define OSA_TAMR_TAM_INPUTS_H

#include <map>
#include <string>
#include <vector>

#include "market_config.h"
#include "news_source.h"
#include "provider_chain.h"
#include "tam_analysis.h"
#include "types.h"

namespace osa::tamr {

struct TamRunConfig {
  Settings s;
  double profile_max_age_h = 24;   // a Finviz profile table younger than this is read, not asked again
  int max_tickers = 600;           // a run never asks for more
  std::string ooa_data;            // OOA's data root (read only), for the OOA provider; "" = not set
  market::TamOptionsConfig alpaca; // A231: provider alpaca_contracts (etc/market.json "tam_options")
  double deadline = 0;             // the job's deadline (UTC s, $OSA_JOB_DEADLINE): no Alpaca request after it; 0 none
  bool analyst_events = true;      // A430: the analyst and ex-dividend rows (one Yahoo request a ticker)
  std::function<double()> clock;   // the Alpaca pacing's clock and sleep (nullptr: the real ones; tests: a fake)
  std::function<void(double)> sleep;
};

// OOA's data root for a run (A215): the --ooa-data value, else $OSA_OOA_DATA, else <home>/ooa_data (as the manager,
// `osa ready` and the feed probe take it); "" only when all three are empty
std::string ooa_data_root(const std::string &given, const std::string &env_value, const std::string &home);

// osa_tam_watchlists.sh: the watch list tickers in file order (first seen first), then the extra files' tickers
std::vector<std::string> watchlist_tickers(const std::string &profiles_dir, std::vector<std::string> *log = nullptr);
std::vector<std::string> extra_tickers(const std::vector<std::string> &files, std::vector<std::string> *log = nullptr);
// the run's tickers (osa_tam_watchlists.sh -x): every watch list ticker (profiles: "" = the output root's profiles,
// else the old OSA's), the extra files' tickers (none given: tam_top10.csv and fam_top10.csv of the output root) and
// (A218) every TAM and FAM card's symbol (hdata::card_symbols: the plan books' active plans), in that order
std::vector<std::string> report_tickers(const std::string &out, const std::string &in, const std::string &profiles, const std::vector<std::string> &extra,
                                        std::vector<std::string> *log = nullptr);
bool ticker_ok(const std::string &t);   // ^[A-Z0-9][A-Z0-9.=^-]{0,19}$

// The data of one run: each chain asked as the report asks it. The chains record their cycle (status, events,
// alerts) after the run; nothing is fetched while the old OSA owns the feeds.
struct Chains {
  data::ProviderChain &quotes, &options, &fundamentals;
};
struct TamRunReport {
  std::map<std::string, data::CycleReport> chains;   // quotes, options, fundamentals
  bool held = false;
  int tickers = 0, written = 0, failed = 0;
  std::vector<std::string> files, log;
  bool ok() const;                                    // something written and no chain FAIL / NONE answer
};

// The pieces, public for the tests
// Yahoo's option chain answer (market_yahoo.h parse_options) -> yfinance's calls / puts frames
Raw yahoo_contracts(const J &rows);
// the Finviz profile row of a ticker -> ticker_serve's info ({key: {"t", "v"}}) and the next earnings day
J profile_info_of(const std::vector<std::string> &cols, const std::vector<std::string> &row, const std::string &today, std::string &next_earnings);
// A430: a quoteSummary answer (upgradeDowngradeHistory, calendarEvents)
struct StockEvents {
  struct Grade {
    Ts t = 0;
    std::string firm, action, from, to;   // action: up, down, main, init, reit
  };
  std::vector<Grade> grades;
  std::string earnings, ex_dividend;      // YYYY-MM-DD, "" none. earnings: the first one today or later
};
bool parse_events(const std::string &body, const std::string &today, StockEvents &out, std::string &why);
// the catalysts frame, oldest first: news items of the symbol within news_days of now, the analysts' grades within
// analyst_days, the upcoming earnings, an ex-dividend date within 30 days either way
Frame catalysts_of(const std::vector<news::Item> &items, const std::string &symbol, const std::string &next_earnings, Ts now, int news_days,
                   const StockEvents &events = {}, int analyst_days = 30);
std::string tag_headline(const std::string &title);

// One run at now: tickers (in order), the data through the chains, the reports under out_root (all_stocks/...), the
// summary files. reset: called before each ticker's requests (the Yahoo gate's per-cycle cap starts again).
TamRunReport tam_report_run(Chains &chains, news::Fetcher &f, const TamRunConfig &cfg, const std::string &out_root, const std::string &prod_data,
                            const std::vector<std::string> &tickers, Ts now, const std::function<void()> &reset);

// A437: all_stocks/osa_tam_last_update.txt, the TAM update time the website shows (epoch seconds). Written after a
// whole run (not --symbols) that wrote at least half of its tickers; a run on a backup source counts, as in the old OSA.
// "" = not due, else the file's path under out_root; a failed write is a line of rep.log.
std::string stamp_tam_update(const std::string &out_root, TamRunReport &rep, bool whole_run, Ts at);

}  // namespace osa::tamr

#endif
