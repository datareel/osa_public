// SPDX-License-Identifier: GPL-3.0-or-later
// fam_fund.h: the FAM company fundamentals cache (the old OSA cpp/osa_hold/fam_fund.h, the reads of its per-ticker
// reader cpp/osa_ticker_reader and the two-reader client yahoo_serve.h), `osa_services market fam-fundamentals`.
//
// Each company's {"epoch", "row", "checks", "signals"} goes to <output root>/var/osa_fam/fundamentals/<T>.json (a
// '^' in the ticker written IDX_), the bytes the old OSA writes (json.dumps, NaN as null). The FAM model
// (cpp/src/data/hold/hold_models.cpp) and the company reports read it; after the takeover the output root is the osa
// data root, so they read what this writes.
//
// The data, through the fundamentals provider chain (etc/providers.json; docs/data_providers.md):
//   finviz_elite (paid)  the overview, valuation, financial and ownership exports (views 111, 121, 161, 131; every
//                        exchange, average volume over 50K, US) joined by ticker, and each company's whole Finviz
//                        row (view 152, columns 0-160) as yfinance .info keys (osa_ticker_reader's profile); the
//                        last split from Alpaca's corporate actions (the paid quotes provider)
//   yfinance (free)      the backup: quoteSummary as .info (the profile of each company), no export tables
//   sec_edgar            supplement, always asked: companyfacts for the trailing 12 months cash flows, EBITDA and
//                        total debt the Finviz row lacks, and the balance sheet / income statement of Altman Z''
//   nasdaq_splits        supplement (no paid alternative): the Nasdaq split calendar (upcoming reverse splits)
// A score key the paid answer still lacks after EDGAR is filled from one yfinance quoteSummary (the old OSA's key fill:
// only those keys; the paid values stay). A company whose Finviz row is missing is read from yfinance alone.
//
// NOTICE: Rules based estimate from public market data. It is not financial advice.
#ifndef OSA_MARKET_FAM_FUND_H
#define OSA_MARKET_FAM_FUND_H

#include <functional>
#include <map>
#include <optional>
#include <stdexcept>
#include <string>
#include <vector>

#include "market_json.h"
#include "news_source.h"
#include "provider_chain.h"
#include "types.h"

namespace osa::market::famfund {

using J = OJ;

// ---- the scoring core (fundamentals.py, elite.py, scoring.py, toxic.py; byte for byte as the old OSA) ----
std::optional<double> number(const J &v);            // fundamentals.number
bool truthy_v(const J &v);
std::string pystr(const J &v);                       // str(value)
J extract(const J &info);                            // fundamentals.extract (.info -> the fundamentals)
bool is_fund(const J &f);                            // an ETF or other fund

// a raw export (header + rows; "No." left out)
struct RawTable {
  std::vector<std::string> cols;
  std::vector<std::vector<std::string>> rows;
};
struct Cell {
  bool text = false;
  std::string s;
  double x = 0;
};
using EliteRow = std::map<std::string, Cell>;
std::map<std::string, EliteRow> elite_frame(const RawTable &t);
J extract_elite(const EliteRow &row);
// the four tables (each every exchange, in that order) joined by ticker -> {TICKER: extract_elite}
std::map<std::string, J> elite_fundamentals(const std::vector<std::vector<RawTable>> &tables);
J merge_fundamentals(const J &base, const J &elite);

using Day = long long;                               // days since 1970-01-01
Day day_of_ymd(int y, int m, int d);
std::string iso_day(Day d);
std::optional<double> split_ratio(const J &text);
std::optional<Day> to_day(const J &v);
struct SplitEntry {
  Day date;
  double ratio;
};
std::map<std::string, SplitEntry> split_calendar(const J &rows, Day today);
J nasdaq_split_rows(const J &doc);

struct Statement {
  std::vector<std::string> index;
  std::vector<std::vector<J>> rows;
  bool empty() const { return index.empty(); }
};
Statement statement_of(const J &j);                  // {"index": [...], "rows": [[...]]}
std::optional<double> altman_z(const Statement &balance, const Statement &income);

J check_rows(const J &f);
std::pair<J, J> fam_score(const J &f, double min_coverage);
struct ToxicInputs {
  std::function<std::optional<std::vector<std::pair<std::string, J>>>()> splits;   // nullopt: unavailable
  std::function<std::optional<std::pair<Statement, Statement>>()> statements;
};
std::pair<J, J> assess(const J &f, const J &info, Day today, const std::optional<SplitEntry> &cal, const ToxicInputs &in);
J clean_json(const J &v);

struct Skipped {};                                                                  // an ETF or fund
struct NoProfile : std::runtime_error { using std::runtime_error::runtime_error; };   // no company profile

struct CompanyOptions {
  double min_coverage = 0.5;
  bool include_etfs = false;
};
// pipeline.company_fundamentals: {"row", "checks", "signals"} from the Elite fundamentals (null: none), the .info
// profile (null: unavailable; with no Elite row that is a NoProfile), the split calendar entry and the toxic reads
J company(const std::string &symbol, const J &elite, const J &info, Day today, const std::string &generated,
          const std::optional<SplitEntry> &cal, const ToxicInputs &in, const CompanyOptions &o);
// the cache entry text (json.dumps of {"epoch", "row", "checks", "signals"} with NaN as null)
std::string entry_text(double epoch, const J &company_answer);
std::string cache_name(const std::string &ticker);   // '^' -> IDX_

// ---- the sources' answers as the old OSA's readers gave them ----
// osa_ticker_reader's profile from one company's Finviz row (view 152): the .info keys (a key with no value left out)
J finviz_profile_info(const std::map<std::string, std::string> &row, const std::string &symbol);
// Alpaca corporate actions (forward and reverse splits): [(YYYY-MM-DD, ratio)] up to today; false when unreadable
bool parse_alpaca_splits(const std::string &body, std::vector<std::pair<std::string, double>> &out, std::string &next_token, std::string &why);
std::string split_factor_text(double ratio);         // yfinance lastSplitFactor: '4:1', '1:10'
// SEC EDGAR: the ticker -> CIK table, a company's statements (yfinance labels) and its trailing 12 month profile keys
std::map<std::string, long long> parse_company_tickers(const J &doc);
J edgar_statement(const J &facts, bool annual, Day today);   // {"statement": {...}} or {"statement": null}
J edgar_profile(const J &facts, Day today);
// yahoo_serve.h key fill: the profile score key groups every alias of which is missing; then the fill from a backup
std::vector<size_t> missing_profile_groups(const J &info);
std::vector<std::string> fill_profile_keys(J &info, const J &backup);   // the keys filled

// ---- the service ----
struct FamFundConfig {
  double max_age_h = 71.0;       // an entry older than this is read again (the FAM model takes 72 hours)
  int max_symbols = 300;         // companies read a cycle (A216: the FAM pool of 120 and the plan run's other symbols,
                                 // about 225 on 12/21; about 5.5 s a company, so 300 ends inside the job's 40 minutes)
  double min_coverage = 0.5;
  bool include_etfs = false;
  bool split_calendar = true;
  bool key_fill = true;          // the old OSA's yfinance fill of the score keys the paid answer lacks
  int fallback_max = 20;         // A241: companies missing from the paid answer asked of the next provider, a cycle
  bool osa_calc = true;          // A219 (fam_calc.h): OSA's own ratios (EDGAR raw items, OSA's daily bars of
                                 // <out_root>/var/osa_hold/fam/bars_latest.json) beside the score; false: none
  bool osa_drives = false;       // A411: the plans' score is the old OSA's; true: OSA's ratios replace it (A219)
  std::function<void(double)> pause;   // the waits between requests (Finviz exports 2 s, SEC 0.25 s); null: none
};
struct FamFundReport {
  data::CycleReport cycle;
  std::vector<std::string> files, log;
  int symbols = 0, fresh = 0, written = 0;
  J failed = J::object();        // ticker -> {"fund": true} | {"error": text}
  J partial;                     // A241: the paid answer's missing companies ({provider, backup, missing, answered, not_asked})
};
// One cycle at now for the symbols (the FAM pool): every company whose entry is missing or older than max_age_h is
// read and written under out_root. prod_data: where the SEC ticker table is kept a day (var/sec_edgar).
FamFundReport fam_fundamentals_cycle(data::ProviderChain &chain, news::Fetcher &f, const FamFundConfig &cfg, const std::string &out_root,
                                     const std::string &prod_data, const std::vector<std::string> &symbols, Ts now, double epoch);

}  // namespace osa::market::famfund

#endif
