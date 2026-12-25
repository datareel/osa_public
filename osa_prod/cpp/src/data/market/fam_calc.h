// SPDX-License-Identifier: GPL-3.0-or-later
// fam_calc.h: OSA's own company ratios and the EPS context flag (CHANGELOG A219, docs/market_data.md "OSA-calculated
// ratios"). The owner (12/21): "We can post derived stats or state projects, just not 1 for 1. We can calculate our
// own EPS and ROE and other ratios as well and post our calculated results."
//
// Every value here is computed from RAW items only: the statement lines of the SEC EDGAR XBRL company facts (income,
// revenue, operating cash flow, capital spending, D&A, stock comp, impairment, equity, debt, cash, shares) and OSA's
// own daily bars (the price, the 52 week range), plus the raw counts of the company profile (shares outstanding,
// revenue, net income). A vendor's pre-computed ratio (P/E, P/B, ROE, margins, growth, D/E, current ratio, per-share
// values, EV / EBITDA, P/FCF) is never read, not even as an input: CalcInputs has no field for one. Vendor ESTIMATES
// (the forward EPS, the analyst target and recommendation) may feed a derived flag or score but are never shown.
//
// The A219 FAM score (osa_score) replaces the old_osa-parity score of fam_fund.cpp in the cache entries the service
// writes; the parity functions (check_rows, fam_score, assess, company) stay as they were and their tests with them.
//
// NOTICE: Rules based estimate from public market data. It is not financial advice.
#ifndef OSA_MARKET_FAM_CALC_H
#define OSA_MARKET_FAM_CALC_H

#include <cmath>
#include <map>
#include <optional>
#include <string>
#include <vector>

#include "fam_fund.h"

namespace osa::market::famfund {

// ---- the XBRL company facts readers (defined in fam_fund.cpp; one reader of the facts) ----
namespace xbrl {
struct Fact {
  std::string start, end, filed;
  double val;
};
struct Ttm {
  double value = std::nan("");
  std::string end;
};
bool report_form(const std::string &form);                 // 10-Q, 10-K, 20-F, 40-F (and their amendments)
long long day_num(const std::string &iso);                  // YYYY-MM-DD -> days since 1970-01-01 (0: unreadable)
std::map<std::string, double> tag_values(const J &facts, const std::string &tag, bool annual, bool usd_only = false);
std::vector<Fact> duration_facts(const J &facts, const std::string &tag, const std::string &unit = "USD");
Ttm ttm_of_tag(const J &facts, const std::string &tag);
Ttm latest_instant(const J &facts, const std::vector<std::string> &tags, const std::string &stale);
double instant_at(const J &facts, const std::vector<std::string> &tags, const std::string &end);
}  // namespace xbrl

// One quarter of a duration item (3 months), from a 3 month fact or the difference of two year-to-date facts
struct Quarter {
  std::string end;
  double val;
};
// The quarters of the first tag that has any (sorted by end; the newest filing of a period wins)
std::vector<Quarter> quarters_of(const J &facts, const std::vector<std::string> &tags, const std::string &unit = "USD");
// The sum of the 4 consecutive quarters ending `back` quarters before the newest (0: the newest); NaN without 4
// consecutive quarters (ends 80-100 days apart). A filer with annual reports only: its newest annual value (back 0).
double ttm_back(const J &facts, const std::vector<std::string> &tags, int back, std::string *end = nullptr, const std::string &unit = "USD");

// ---- the inputs (raw items only) ----
struct CalcInputs {
  const J *facts = nullptr;                    // the EDGAR companyfacts answer (null: none)
  Day today = 0;
  std::optional<double> price;                 // OSA's last daily close (else the profile's last price)
  std::string price_from;                      // "OSA daily bars" | "company profile"
  std::optional<double> high_52w, low_52w;     // from OSA's daily bars (up to 252 sessions)
  int bar_days = 0;                            // sessions in OSA's daily bars
  std::vector<std::pair<std::string, double>> splits;   // (ex date, new shares per old), oldest first; empty: none known
  std::string industry;                        // the profile's industry ("Banks - Diversified")
  std::optional<double> profile_shares;        // raw counts of the company profile
  std::optional<double> profile_revenue;
  std::optional<double> profile_net_income;
  // vendor / analyst ESTIMATES: used inside a derived flag or score only, never shown
  std::optional<double> forward_eps_estimate;
  std::optional<double> target_mean_estimate;
  std::optional<double> recommendation_estimate;
};
// The inputs of one company: OSA's daily bars [[date, o, h, l, c, v], ...] (null: none), the raw keys of the profile
// (.info: sharesOutstanding, totalRevenue, netIncomeToCommon, currentPrice; the forward EPS only when the profile
// carries it as a number, never price / forward P/E) and the estimates of the cache row (Target_Mean,
// Recommendation_Mean, Forward_EPS: flag / score inputs only)
CalcInputs calc_inputs(const J *facts, Day today, const J &bars_1d, const J &info, const J &row);

// ---- the values ----
// {"values": {OSA_*: number}, "texts": {key: words}, "inputs": [what was read], "not_computable": {ratio: why},
//  "eps": {"flag", "trend", "badges": [...], "points", "why"}}
J osa_calc(const CalcInputs &in);

// The A219 checks (the parity check rows' categories and maxima; Value = the vendor's value of that check as the
// cache row has it, for the internal page only; OSA_Calc = OSA's value, the column the open site shows)
J osa_check_rows(const J &calc, const J &vendor_row);
// The score of those checks: n/a checks (P/E and PEG of a loss, ratios of negative equity) count as covered and
// earn nothing and lose nothing; FAM_Confidence "low" under 70% coverage
std::pair<J, J> osa_score(const J &calc, const J &vendor_row, double min_coverage);
// The toxic signals re-graded (A219): Altman Z'' and negative equity count as severe only with leverage (D/E 0.1+ or
// debt above the market cap), weak liquidity (current ratio under 1) or a short runway (under 24 months); otherwise
// the signal is a "Watch" (Hit false, Watch true) and the status, with no other hit, is "Watch"
std::pair<J, J> osa_toxic(const J &signals, const J &calc, const J &vendor_row);
// The cache entry of a company rewritten on OSA's values: row (scores, EPS_Flag, FAM_Confidence, OSA_* values,
// Toxic_*), checks, signals, and "osa_calc" (the calc answer). The parity answer of company() goes in, unchanged
// fields stay.
// drives (A411): false, the default of the cycle: the row keeps the score, rating, points and coverage company() gave it
// (the plans read them) and its checks gain the OSA_Calc column; OSA's own score is in osa_calc.score. true: OSA's score
// replaces them. The toxic re-grade, the EPS flag and the OSA_* values are written either way.
void apply_osa(J &answer, const CalcInputs &in, double min_coverage, bool drives);

// The vendor ratio fields of a cache row (the columns the open site never shows 1 for 1)
const std::vector<std::string> &vendor_ratio_fields();

}  // namespace osa::market::famfund

#endif
