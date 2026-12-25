// SPDX-License-Identifier: GPL-3.0-or-later
// sip_run.h: one SIP plan run (docs/sip_plan.md). From a run inputs folder (the screens, the bars, the profile and
// news inputs and the run's settings, as the old OSA's driver records them in
// var/osa_sip_run_cpp/driver/<stamp>/inputs) to the plan files every SIP core trades:
//   screeners/sip/reports/sip_daytrade_top10.csv            the day list (the trader's plan rows)
//   screeners/sip/reports/sip_daytrade_top10_<phase>.csv    the session list (pre / regular / post)
//   screeners/sip/reports/sip_movers_<phase>.csv            the session's gainers
//   screeners/sip/reports/sip_candidates.csv                every analyzed stock
//   screeners/sip/reports/sip_daytrade_short_top10[_<phase>].csv   the short list (a core with short_top > 0)
//   var/internal/screeners/sip/reports/...                  the full internal twin of each public CSV
//   screeners/sip/reports/archive/<name>_<stamp>.csv        the archive copies (osa_sip_validate replays them)
//   screeners/sip/gainers/alpaca_gainers.json (+ history)    from the run's recorded gainers scan (sip_gainers.h)
//   all_stocks/osa_sip_last_update.txt                      the epoch of the last published run (the website)
// under `data_root` (a staging root until the takeover, never the old OSA's data root). No network, no clock: the
// run's time is the one the inputs recorded, so a replay of a folder gives the same files byte for byte (the only
// clock values: alpaca_gainers.json "at" and the update stamp, the write time as in the old OSA; RunOptions.now_utc).
#ifndef OSA_SIP_RUN_H
#define OSA_SIP_RUN_H

#include <string>
#include <vector>

#include "nlohmann/json.hpp"

namespace osa::sip {

struct RunOptions {
  std::string inputs;      // the run inputs folder (meta.json, universe.csv, gainers.csv, bars.jsonl, ...)
  std::string data_root;   // where the files go (screeners/sip/... below it)
  std::string work;        // optional: the run's work files (selection.json, rows.jsonl, daytrade.jsonl, ...)
  std::string corrections; // replay only: the old OSA's regression corrections file of a recorded run (the parity
                           // tests). "" (osa_prod's own runs): no corrections, the folder's corrections.json is ignored
  bool archive = true;     // the archive copies (and their pruning to keep_runs)
  std::string scan;        // optional: the recorded gainers scan (default: <inputs>/../screens_gainers/out/alpaca_scan.json,
                           // else <inputs>/../screens/out/alpaca_scan.json); none = no gainers file
  bool gainers = true;     // false: no gainers file from the scan (a core's own lists: the gainers are production's)
  long long now_utc = 0;   // the write time for alpaca_gainers.json "at" and the update stamp (0 = the clock)
  // the per-ticker charts (cpp/src/charts, docs/sip_charts.md): drawn before the CSV files, which then carry each
  // pick's Chart name. Off by default (the parity tests); `osa_services sip run --charts` turns them on.
  bool charts = false;
  double chart_dpi = 110;
  bool chart_archive = true;   // the dated copy of each card chart (archive/charts/<T>_intraday_<stamp>.png)
  bool plan_charts = true;     // the <T>_plan_<list>_public.png charts
  // the pool stage (the old OSA's `osa_sip_run --stage pool`): when set, the run stops before any file is written and
  // fills this with the symbols whose intraday bars the lists would read, in the order the lists ask for them (the
  // inputs gather then fetches exactly those; sip_gather.h)
  std::vector<std::string> *pool_requests = nullptr;
  // the site pages and the watch list (sip_pages.h: sip_report.inc.html, sip_daytrade_<phase>.inc.html,
  // sip_movers_<phase>.inc.html, the stand-alone report and its archive copy, osa_sip.css, watchlists/
  // sip_daytrade_top10.txt), written after the CSV files as the old OSA's run does. On by default; off only for a test
  // that checks the CSV files alone.
  bool pages = true;
  // a core's own list settings laid over the run's settings record (meta.json "settings") after the inputs are read:
  // the per-core lists of one production run (sip_core_lists.h; the old OSA's shadow run, osa_sip_driver --shadow-of).
  // Each key replaces the run's value; {} (the default) = the run's settings as recorded.
  nlohmann::ordered_json settings_overlay = nlohmann::ordered_json::object();
  bool legacy_columns = true;   // etc/sip_plan.json (sip_plan_settings.h): true = the old OSA's scale-in columns and
                                // texts (parity); false = one entry per position: no Add_Price / Entry_Style /
                                // Entry_Style_Note, no "Add zone" state, no add in the exit rules (CHANGELOG D20)
};

struct RunResult {
  int rc = 0;              // 0 ok, 1 failed (nothing written), 4 no stock scored (nothing published)
  std::string error;
  std::string stamp, phase, session_day;
  size_t scored = 0, failed = 0, day_picks = 0, session_picks = 0, short_picks = 0;
  bool shorts_written = false;
  std::string corrections;          // the corrections file applied ("" = none: every osa_prod run)
  int charts_intraday = 0, charts_plan = 0, charts_failed = 0, charts_summary = 0;   // picks drawn (RunOptions.charts)
  std::vector<std::string> files;   // written, relative to data_root
};

RunResult run_plan(const RunOptions &o);

// etc/sip_plan.json (sip_plan_settings.h: $OSA_PROD_DATA's file, else the repo's) into o.legacy_columns. Every program
// that runs the plan to write its files calls it (`osa_services sip run`, `osa_services sip gather --run`); false with why
// when the file is refused (the caller stops: no files written).
bool apply_plan_settings(RunOptions &o, const std::string &prod_data, const std::string &repo, std::string &why);

// Compare a CSV the old OSA wrote with ours: byte for byte, or byte for byte with every Chart field empty (a run without
// --charts leaves the Chart column empty; docs/sip_plan.md). "" when equal, else the first difference.
std::string compare_plan_csv(const std::string &expected_text, const std::string &got_text);

}  // namespace osa::sip

#endif
