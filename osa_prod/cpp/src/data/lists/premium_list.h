// SPDX-License-Identifier: GPL-3.0-or-later
// premium_list.h: the SIP premium list (var/osa_sip_run_cpp/premium_effective.json), the port of the old OSA's
// osa_premium_inputs + osa_premium_list. the old OSA's SIP plan producer and trader read it ("price tier: over $X, not
// premium"; 175 refusals in 10 days), and so does the level map.
//
// Candidates: the seed, then the allowlist, then the stocks of the old OSA's newest SIP run universe that pass the
// premium numbers on the screen (price, ATR $, dollar volume, market cap), not on the denylist and not a 3x pool ETF.
// Each gets its daily numbers (14 day ATR $, 20 day dollar volume); the passing ones are ranked seeds first, then by
// ATR %, then by ticker, and selected up to premium_max.
#ifndef OSA_LISTS_PREMIUM_LIST_H
#define OSA_LISTS_PREMIUM_LIST_H

#include <map>
#include <string>
#include <utility>
#include <vector>

#include "lists_common.h"
#include "lists_config.h"

namespace osa::lists {

// one row of the SIP run universe: [Ticker, Price, ATR, Avg_Volume, Market_Cap]
struct UniverseRow {
  std::string ticker;
  Opt price, atr, avg_volume, market_cap;
};
struct Universe {
  std::string snapshot;            // the driver run folder name ("" = none)
  bool have = false;
  std::vector<UniverseRow> rows;
};
// The newest finished SIP run (var/osa_sip_run_cpp/driver/<stamp> with inputs/universe.csv and gather.json, or
// the old OSA's out/lists.json), read only
Universe read_universe(const std::string &osa_data);
// calendar days from the run to today (YYYY-MM-DD); -1: no run
long universe_age_days(const Universe &u, const std::string &today);
Universe universe_from_csv(const std::string &snapshot, const std::string &csv_text);

struct Candidate { std::string ticker; Opt market_cap; };
// premium_policy.candidates_for: seed + allowlist + universe passes, in that order, once each
std::vector<Candidate> premium_candidates(const ListsConfig &cfg, const Universe &u,
                                          const std::map<std::string, ProfileRow> &profile);

struct PremiumMetrics {
  long sessions = 0;
  Opt last_close, atr_usd, atr_pct, dollar_volume;
  std::string last_day;
};
PremiumMetrics premium_metrics(const std::vector<DailyBar> &bars, long atr_days, long volume_days);
PremiumMetrics premium_metrics_from_json(const J &row);   // a row of a premium_effective.json (the parity test)

struct PremiumInputs {
  std::vector<Candidate> candidates;
  std::map<std::string, PremiumMetrics> metrics;   // a missing one = no bars
  std::string generated, source;                   // source: where the bars came from; "; universe <snapshot>" is added
  std::string snapshot;
  double generated_epoch = 0;
};
J build_premium_doc(const ListsConfig &cfg, const PremiumInputs &in);
std::string premium_file_text(const J &doc);   // json.dumps(indent=1, sort_keys=True) + "\n"

// the fetch window of both lists: the first day of a "Nmo" period ending today (pandas DateOffset(months=N) - 1 day)
std::string period_first_day(const std::string &today, long sessions_needed);

}  // namespace osa::lists

#endif
