// SPDX-License-Identifier: GPL-3.0-or-later
// sip_confidence.h: the SIP confidence model and the session scores from the plan outcome records
// (sip_outcomes.h; docs/sip_confidence.md). the old OSA's confidence level is kept exactly (its name, the 0-100 scale,
// the formula, the 20-trade provisional scaling, the labels); the learning database it read is replaced by the
// outcome store, and each pick of the current plan gets its own confidence from its setup / score band bucket.
//   screeners/sip/validation/sip_confidence.json, .inc.html, .html
//   screeners/sip/validation/sip_session_scores.json, .inc.html, _public.inc.html, .html
#ifndef OSA_SIP_CONFIDENCE_H
#define OSA_SIP_CONFIDENCE_H

#include <optional>
#include <string>
#include <vector>

#include "sip_outcomes.h"

namespace osa::sipconf {

inline constexpr int MIN_SAMPLE = 20;     // the old OSA's firm-read count (confidence.py MIN_SAMPLE)
inline constexpr int OWN_MIN = 100;       // osa_prod's own taken regular-session records before the seed is dropped
inline constexpr int HISTORY_DAYS = 30, SHOWN_DAYS = 10;

// The trade-outcome stats of a set of records (the old OSA validate rate(), plus the osa_prod outcome counts and R)
struct Stats {
  long long picks = 0, taken = 0, wins = 0, r_trades = 0;
  std::optional<double> win_rate, avg_win, avg_loss, expectancy, avg_dollars, avg_r, target_rate, stop_rate, flat_rate;
  bool min_sample = true;   // taken < min_samples
  J to_json() const;
};
Stats stats_of(const std::vector<const OutcomeRecord *> &rows, int min_samples = MIN_SAMPLE);

// the old OSA's confidence level (confidence_build): 55 win rate + 30 expectancy + 15/5 calibration, provisional under 20
struct Level {
  double score = 0;
  std::string label = "No data", basis = "No validated trades yet";
  long long sample = 0;
  bool provisional = true;
  J to_json() const;
};
struct Band {
  std::string band;
  Stats stats;
};
Level confidence_level(const Stats &overall, const std::vector<Band> &calibration, int min_samples = MIN_SAMPLE);
// the old OSA's session score formula on a set of trades: 55 win rate + 30 average result + 15 Target-1 rate; nullopt
// with no taken trade
std::optional<double> trade_score(const std::vector<const OutcomeRecord *> &rows);

// The pool the model reads: the seed and osa_prod's own records (own replaces seed on the same day, session and symbol);
// from own_min taken own regular-session records on, own only
struct Pool {
  std::vector<OutcomeRecord> records;
  std::string source = "seed";   // seed | seed+osa | osa
  long long own_taken = 0;
  int own_min = OWN_MIN;
};
Pool build_pool(const std::vector<DayOutcomes> &own, const std::vector<DayOutcomes> &seed, int own_min = OWN_MIN);

// A pick of the current plan (the input of the per-pick confidence)
struct PickIn {
  std::string session = "regular", symbol, setup = "unknown";
  int rank = 0;
  double score = NAN;
};
std::vector<PickIn> picks_from_csv(const std::vector<CsvRow> &rows);

// A SIP core's closed trade from osa_prod's trade memory (the "trader check" per setup)
struct TraderTrade {
  std::string setup;
  double r_mult = 0, pnl = 0;
};

struct ConfOptions {
  int lookback = 0;           // newest N session days of records (0: all, the old OSA's production setting)
  int min_samples = MIN_SAMPLE;
  std::string generated;      // "YYYY-MM-DD HH:MM:SS" (the page's Updated)
};

J build_confidence(const Pool &pool, const std::vector<PickIn> &picks, const std::vector<TraderTrade> &trader, const ConfOptions &o);
std::string render_confidence(const J &model, const std::string &generated);

// The session scores (the old OSA session_scores.inc): per day and session the summary of the records, the combined day,
// the averages over the newest 10 days. own wins over seed for a day's session that osa_prod replayed.
J build_session_scores(const std::vector<DayOutcomes> &own, const std::vector<DayOutcomes> &seed, const std::string &updated,
                       int shares = 1000);
std::string render_session_scores(const J &store, const std::string &generated, bool pub);

// Write the files under <data_root>/screeners/sip/validation; returns the relative names written
std::vector<std::string> write_confidence_files(const std::string &data_root, const J &model, const std::string &generated);
std::vector<std::string> write_session_score_files(const std::string &data_root, const J &store, const std::string &generated);

}  // namespace osa::sipconf

#endif
