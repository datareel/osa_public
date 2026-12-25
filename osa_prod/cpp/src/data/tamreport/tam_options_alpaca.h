// SPDX-License-Identifier: GPL-3.0-or-later
// tam_options_alpaca.h: the TAM report's Alpaca option chains (A231, provider alpaca_contracts of the options chain;
// docs/market_data.md "TAM report", docs/data_providers.md). the old OSA's osa_ticker_reader read the same two lists:
//   contracts   the trading API's read-only option contract list of an underlying (status active, expirations within
//               option_days, limit 10000 a page, page_token): the OCC symbol, type, strike, expiration and the
//               open interest (open_interest, open_interest_date: the previous session's count). The live trading
//               host first; on 401 / 403 (a paper key) the paper host.
//   snapshots   the option snapshots of the chosen expirations (the paid options feed, else the indicative one on 401 / 403; limit 1000 a
//               page): the latest quote (bid, ask), the latest trade (last price, time), the daily bars (volume,
//               change) and the implied volatility
// merged by OCC symbol into yfinance's option_chain frames (yahoo_contracts), so the report writes
// all_stocks/<T>/<T>_options_<stamp>.csv as the old OSA did (openInterest column 12, the file OOA's open interest import
// reads). A snapshot list that cannot be read leaves the quotes, volume and implied volatility blank: the open
// interest is still written (and logged as a WARNING).
//
// Limits (etc/market.json "tam_options", market_config.h TamOptionsConfig): every request waits its slot
// (rate_per_min, contracts and snapshots together), carries connect / total timeouts, and is never started past the
// job's deadline ($OSA_JOB_DEADLINE). A 429 waits Retry-After (else backoff_base_sec doubled per retry, at most
// backoff_cap_sec) and is sent again at most max_retries times; a transport error or a 5xx likewise. A provider
// failure (still failing after the retries, 401 / 403 on both hosts, an answer that is not the list, the deadline)
// stops Alpaca for the rest of the run: the remaining tickers go on down the chain (the free backup). 400 / 404 / 422
// for one underlying is that ticker not served (no failure). Nothing here names a host: the requests come from
// market/sources (alpaca.cpp); the key is the market/alpaca record of the key store, filled by the fetcher.
#ifndef OSA_TAMR_TAM_OPTIONS_CONTRACTS_H
#define OSA_TAMR_TAM_OPTIONS_CONTRACTS_H

#include <functional>
#include <string>
#include <utility>
#include <vector>

#include "market_config.h"
#include "news_source.h"
#include "tam_analysis.h"

namespace osa::tamr {

// one contract of the list and its snapshot (null / {} when none) -> one yfinance option_chain row (the 14 columns of
// yahoo_contracts). session: the newest daily bar day of the snapshots (a contract's volume and change count only on
// that day, as the old OSA's); spot: the underlying's price (inTheMoney; NaN = false)
J alpaca_contract_row(const J &contract, const J &snapshot, const std::string &session, double spot);
// A234: when the row (alpaca_contract_row) has no implied volatility (none in the snapshot, or 0) but a usable price,
// the IV OSA computes (implied_vol, tam_analysis.h): the quote's mid when bid > 0 and ask >= bid, else the last trade
// (> 0); spot the report's price, rate Settings::rate, q = 0, the years as the gamma counts them (option_years),
// rounded to 4 places as Alpaca's. Not for an adjusted contract (an OCC root ending in a digit, e.g. BLNK1, or a
// contract size other than 100: its deliverable is not 100 shares of the underlying). true: written to the row's
// impliedVolatility; else the row is left as it was (no solution: blank, as before)
bool osa_implied_vol(J &row, const J &contract, const std::string &today, double spot, double rate);
// the newest "dailyBar" day (YYYY-MM-DD) among the snapshots; "" when none
std::string snapshot_session(const J &snapshots);

class AlpacaOptions {
public:
  using Clock = std::function<double()>;       // UTC seconds (tests: a fake clock)
  using Sleep = std::function<void(double)>;   // waits that many seconds (tests: moves the fake clock)
  AlpacaOptions(news::Fetcher &f, market::TamOptionsConfig cfg, double deadline = 0, Clock clock = nullptr, Sleep sleep = nullptr);

  enum class Outcome { Ok, NotServed, Failed };
  struct Chain {
    Outcome outcome = Outcome::Failed;
    std::string error;                              // NotServed / Failed: why
    std::string warning;                            // Ok: what was left out (no contracts, no snapshots, a page cap)
    std::vector<std::string> expirations;           // the chosen expirations, oldest first
    std::vector<std::pair<Raw, Raw>> chains;        // calls / puts of each expiration
    size_t contracts = 0, quoted = 0;               // contracts written, those with a snapshot
    size_t iv_computed = 0;                         // A234: contracts whose IV OSA computed (Alpaca gave none)
    std::string oi_date;                            // the newest open_interest_date
  };
  // one ticker: its contracts (expirations today..today + option_days, the first max_expirations), then their snapshots;
  // rate: the IV OSA computes where Alpaca gives none (A234, osa_implied_vol)
  Chain fetch(const std::string &symbol, const std::string &today, int option_days, int max_expirations, double spot, double rate = 0.04);

  bool down() const { return !down_.empty(); }       // Alpaca stopped for the rest of the run
  const std::string &down_reason() const { return down_; }
  int requests() const { return requests_; }
  int retries() const { return retries_; }
  double waited() const { return waited_; }

private:
  news::Response send(news::Request q);
  bool pages(const std::function<news::Request(const std::string &)> &make, const std::function<bool(const J &)> &take, news::Response &last,
             std::string &why, bool &capped);
  news::Fetcher &f_;
  market::TamOptionsConfig cfg_;
  double deadline_;
  Clock clock_;
  Sleep sleep_;
  double next_at_ = 0, waited_ = 0;
  int requests_ = 0, retries_ = 0;
  std::string down_, snapshots_down_;
};

}  // namespace osa::tamr

#endif
