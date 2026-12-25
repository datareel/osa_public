// SPDX-License-Identifier: GPL-3.0-or-later
// daily_report.h: `osa report daily` (docs/reports.md). Built read only from a data root ($OSA_PROD_DATA) and
// the old OSA's ledgers ($OSA_DATA): every day core's scorecard (sip_rules, simple_rules, ai_trader; the hold
// cores are listed as not scored), the scorecard of all cores together, and the old OSA's baseline for the same days.
// build_daily_report writes nothing; apply_daily_report / run_daily_scoring write where they are told to.
#ifndef OSA_DAILY_REPORT_H
#define OSA_DAILY_REPORT_H

#include <string>
#include <vector>

#include "json_io.h"
#include "alerts.h"
#include "gate.h"
#include "regime.h"
#include "scorecard.h"
#include "settings.h"

namespace osa {

struct ReportOptions {
  std::string prod_data;     // the data root (read only here)
  std::string osa_data;   // the old OSA's data (read only)
  std::string day;        // the report day (YYYY-MM-DD); "" = the newest day folder of any core
  Ts now = 0;             // the time stamped on the gate statuses (0: the clock)
};

// A core of the data root as the report sees it
struct ReportCore {
  std::string name;
  CoreConfig cfg;
  bool config_ok = false;
  std::string config_error;
  bool production = false;
  std::vector<DayResult> days;   // up to the report day
  Scorecard card;
};

// The report day for a data root: the newest YYYY-MM-DD day folder of any core ("" when none)
std::string newest_report_day(const std::string &prod_data);
// The data root's day cores (hold cores skipped) with their days and scorecards up to `day`
std::vector<ReportCore> load_report_cores(const std::string &prod_data, const std::string &day, std::vector<std::string> *notes = nullptr, J *holds = nullptr);
// Every core's days summed by day (the "all cores" line)
std::vector<DayResult> sum_days(const std::vector<ReportCore> &cores);

J build_daily_report(const ReportOptions &o);

// The PROD candidate section: the dev cores whose declared regime matches `current` (and whose gate does not fail)
// ranked on their last 10 trading days: winning-day % (cores with fewer than kCandidateMinDays traded days after
// the others), then net after costs, then the worst day, then red weeks, then the name. The recommendation is the
// best ranked core with enough days, a positive net and a better winning-day % or net than the production core (or
// any such core when the production core's own regime does not match or its gate fails). Promotion stays an owner
// command: nothing is promoted here.
constexpr int kCandidateMinDays = 5;
J prod_candidates(const std::vector<ReportCore> &cores, const std::string &day, const Regime &current, const J &gates);

// AI vs rules: the ai_trader cores against the rules cores (sip_rules, simple_rules) on rolling 5, 10 and 20
// trading-day windows: core days pooled per group (traded, green, winning-day %, net after AI costs, the worst core
// day, red weeks = core weeks with a negative sum inside the window), and each core's own window score.
J ai_vs_rules(const std::vector<ReportCore> &cores, const std::string &day);
std::string render_report_text(const J &report);

// Apply a built report: each core's gate status to <gate_root>/cores/<core>/var/gate.json, and the production
// core's alerts to `alerts` (the one alert path; each key once). gate_root "" or alerts null: that part skipped.
// The dev cores' alerts are never pushed (they are report lines).
struct ApplyResult {
  int gates = 0, pushed = 0, report_only = 0;
  std::vector<std::string> notes;
};
ApplyResult apply_daily_report(const J &report, const std::string &gate_root, AlertLog *alerts, Ts now);
// The manager's day end: build the report for `day`, write <prod_data>/reports/report_<day>.{json,txt}, apply it
// (gates into the data root, PROD alerts into `alerts`)
ApplyResult run_daily_scoring(const ReportOptions &o, AlertLog *alerts);

}  // namespace osa

#endif
