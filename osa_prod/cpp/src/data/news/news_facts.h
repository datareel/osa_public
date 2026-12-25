// SPDX-License-Identifier: GPL-3.0-or-later
// news_facts.h: `osa_services news facts`, the nightly facts cache (CHANGELOG A58; docs/news_service.md "The facts cache").
// The port of the old OSA's facts job (its 02:40 cron line): news/facts/facts.json, {"updated": T, "symbols": {SYM: {...}}},
// the same record keys in the same order (total_cash, operating_cash_flow, float_shares, short_float, market_cap,
// avg_volume, shares_outstanding, sector, industry, employees, runway_months, _from, _as_of, employees_as_of /
// employees_from, float_from / float_as_of), read by the old OSA's SIP inputs gather (news facts per symbol in inputs.json)
// and its trader evidence, and kept for osa_prod's own inputs gather.
//
// What it does, as the old OSA: the symbols are the SIP gainers of the last N sessions first, then the symbols the cache
// already has (not the ones the float fill alone put there), then the news watch list; large companies (market cap
// >= --runway-max-cap) are left out and the list is cut to --max. A symbol read in the last --fresh-hours is kept as it
// is. For the others: the FAM fundamentals cache when it is younger than 72 h, else the provider chain `fundamentals`
// (etc/providers.json, service status `fundamentals_facts`): finviz_elite (paid) answers from the Finviz Elite table
// the market data service already keeps (var/osa_market_reader/finviz_info.csv, every listing, younger than
// --table-max-age-hours; no request of its own, as the old OSA's market reader), the free backup only when it fails (a
// FAIL with an alert). Then the float fill: float_shares from the newest Finviz Elite profile table, then a record's
// shares_outstanding (marked as such). Not ported (owner's review, 12/14): the crowdfunding cache, and the yfinance
// reader of the free backup (osa_prod's yfinance reader belongs to the market data service: until it is there the backup
// answers "no reader" and the cycle is a FAIL with an alert).
//
//   osa_services news facts [--live] [--now T] [--symbols A,B] [--max N] [--fresh-hours H] [--gainer-days N]
//                        [--runway-max-cap C] [--fam-max-age-hours H] [--table-max-age-hours H]
//                        [--profile-max-age-hours H] [--float-fill 0|1] [--out DIR] [--in DIR]
//
// A run needs --live AND the job news_facts enabled in the jobs file (or --out DIR for a test), and the feeds owner osa_prod:
// while the old OSA owns the feeds nothing is read or written (exit 2, status HELD). Files are read from the output root
// first, then from the old OSA's data ($OSA_DATA or --in, read only); facts.json is written to the output root
// (staging until the takeover). Exit: 0 written, 1 not written, 2 refused, 3 another run holds the lock, 64 bad options.
#ifndef OSA_NEWS_FACTS_H
#define OSA_NEWS_FACTS_H

#include <functional>
#include <string>
#include <vector>

#include "json_io.h"
#include "types.h"

namespace osa::news {

struct FactsOptions {
  std::string out;                    // the output root (facts.json goes to <out>/news/facts/facts.json)
  std::string in;                     // the old OSA's data root (read only), "" none
  std::vector<std::string> symbols;   // --symbols (then no universe)
  int max_symbols = 1500, gainer_days = 10;
  double fresh_hours = 20, runway_max_cap = 2e9, fam_max_age_h = 72, table_max_age_h = 72, profile_max_age_h = 96;
  bool float_fill = true;
  Ts now = 0;
};
struct FactsStats {
  int symbols = 0, gainers = 0, large = 0, fresh = 0, fam = 0, read = 0, failed = 0;
  std::string provider;   // who answered the chain ("" none)
  std::string level;      // the chain's level (PASS / WARN / FAIL / HELD)
  bool held = false, written = false;
  int with_float = 0, cached = 0;
  J float_fill;
  std::string error;
};

// The Finviz Elite table row of a symbol as the info keys (the old OSA's market reader info_of): exposed for the tests
J finviz_info(const std::vector<std::string> &header, const std::vector<std::string> &row);

// osa_prod (medium 7): the facts of these symbols from the Finviz Elite table only (no request: the market reader's file,
// out first, then in; not older than max_age_h), {SYM: record} for the symbols it lists; why: the table's problem
nlohmann::ordered_json table_facts(const std::string &out, const std::string &in, const std::vector<std::string> &symbols, Ts now,
               double max_age_h = 72, std::string *why = nullptr);

// One run (the chain's feeds-owner guard included). prod_data: $OSA_PROD_DATA (status, alerts, providers).
FactsStats build_facts(const std::string &prod_data, const std::string &repo_dir, const FactsOptions &o);

int facts_main(int argc, char **argv, const char *repo_dir);

}  // namespace osa::news

#endif
