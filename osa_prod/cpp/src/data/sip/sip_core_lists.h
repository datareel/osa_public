// SPDX-License-Identifier: GPL-3.0-or-later
// sip_core_lists.h: each core's own SIP lists (docs/sip_plan.md "Each core's own lists"). A osa_prod SIP core with a non-empty
// osa_core trades <root>/cores/<osa_core>/screeners/sip/reports/sip_daytrade_top10.csv (and, plan_side short,
// sip_daytrade_short_top10[_<phase>].csv; sip_manager.cpp, market_source.cpp). the old OSA wrote those with one
// per-core run on each new production run (osa_sip_manager --core X, data_mode shadow: osa_sip_driver --shadow-of):
// production's run inputs (screens, bars, profiles, news, picks: no provider call) with the core's own analyzer
// options laid over production's settings record (core.json sip_settings and lists; e.g. short_bias --short-top 10),
// production's model params (no core has its own params file) and production's records (ETFs, premium list, regime).
// osa_prod does the same from its own production run (sip_gather's driver folder under the output root): one plan run per
// osa_core on the same inputs folder, read only, with that core's overlay from etc/sip_core_lists.json.
//
// etc/sip_core_lists.json ($OSA_PROD_DATA's, else the repo's):
//   {"schema": "sip_core_lists/1", "cores": {"<osa_core>": {"<settings key>": value, ...}, ...}}
// Each key must be a key of the SIP run settings (etc/sip_gather.json) with a value of the same kind; the run's
// records (etf_effective, premium_effective, employees_effective, crowdfunding_effective, macro_record,
// market_regime), model_params and extra are refused (production's, as in the old OSA's shadow run). A core not named
// gets production's settings as they are. A short-side core whose settings leave short_top at 0 gets short_top 10
// (the old OSA's --short-top 10 of short_bias), so its short list is written.
#ifndef OSA_SIP_CORE_LISTS_H
#define OSA_SIP_CORE_LISTS_H

#include <map>
#include <string>
#include <vector>

#include "nlohmann/json.hpp"
#include "sip_run.h"

namespace osa::sip {

using ojson = nlohmann::ordered_json;

struct CoreListsConfig {
  std::map<std::string, ojson> cores;   // osa_core -> the keys laid over production's settings record
  std::string path;                     // the file read ("" = none: every core gets production's settings)
};
// base: the SIP run settings the keys are checked against (etc/sip_gather.json, its "_comment" ignored)
bool parse_core_lists(const ojson &obj, const ojson &base, CoreListsConfig &out, std::string &why);
// $OSA_PROD_DATA/etc/sip_core_lists.json, else the repo's; the base from $OSA_PROD_DATA/etc/sip_gather.json, else the repo's
bool load_core_lists(const std::string &prod_data, const std::string &repo, CoreListsConfig &out, std::string &why);

// one list to write: an old OSA core name and the enabled osa_prod SIP cores that trade it
struct CoreListTarget {
  std::string osa_core;
  std::vector<std::string> cores;   // the osa_prod core names (cores/<name>/core.json)
  bool short_side = false;          // one of them trades the short list (plan_side short)
};
// The targets from $OSA_PROD_DATA/cores/*/core.json: enabled, not a hold core (TAM / FAM read their plan books), osa_core
// not empty; a core.json that is refused is skipped with a note. Sorted by osa_core.
std::vector<CoreListTarget> core_list_targets(const std::string &prod_data, std::vector<std::string> &notes);
// The keys laid over production's settings for one target (the file's, plus short_top for a short-side core)
ojson overlay_for(const CoreListsConfig &cfg, const CoreListTarget &t, const ojson &run_settings, std::string &note);

// A production run folder (<driver>/<stamp>) is complete: osa_prod's gather wrote gather.json without an error, or the old OSA's
// driver wrote out/lists.json; and inputs/meta.json is there
bool production_run_complete(const std::string &run_dir);
// The newest complete production run's inputs folder: the output root's driver folder first, then the old OSA's (read
// only; "" = not used); "" when none
std::string newest_production_inputs(const std::string &out_root, const std::string &osa_data);

struct CoreListsOptions {
  std::string inputs;       // the production run's inputs folder (read only: never written)
  std::string out_root;     // each core's files go to <out_root>/cores/<osa_core>
  std::vector<CoreListTarget> targets;
  CoreListsConfig config;
  bool legacy_columns = true;   // etc/sip_plan.json, as the production run
  long long now_utc = 0;
};
struct CoreListResult {
  std::string osa_core;
  std::string data_root;
  ojson overlay = ojson::object();
  std::string note;
  RunResult run;
};
// One plan run per target on the shared inputs (no fetch of any kind: the inputs are production's), each into its own
// root, with the CSV files and the site pages (no charts, no gainers file: those are production's)
std::vector<CoreListResult> run_core_lists(const CoreListsOptions &o);

// 12/24: public_hv (the hourly volume universe) scored nothing in its runs of 04:00-04:30 (rc 4, "no stock was
// scored"): its first hour of volume is not in yet. A core's rc 4 is "waiting for the first picks" (its old lists stay,
// the job does not fail) until it lasts kNoScoreFailRuns production runs in a row (an hour at one run each 5 minutes):
// then it is an outage, the core's row says FAIL and the job exits 1
constexpr int kNoScoreFailRuns = 12;
struct NoScoreStep {
  int runs = 0;        // the no-score runs in a row, this one included (0: it scored)
  bool fail = false;
  std::string text;    // "" when it scored
};
NoScoreStep no_score_step(int rc, int runs_before);

// `osa_services sip cores` (sip_cli.cpp)
int core_lists_main(const std::vector<std::string> &args, const char *repo_dir);

}  // namespace osa::sip

#endif
