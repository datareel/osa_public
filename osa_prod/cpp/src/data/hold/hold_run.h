// SPDX-License-Identifier: GPL-3.0-or-later
// hold_run.h: one TAM or FAM plan run (the old OSA cpp/osa_hold/hold_run.h Runner and the osa_tam_swing / osa_fam_hold
// programs): the full run (the stock pool scored, the top 10 plans issued and followed, every watch list, the pages,
// the CSV files, the summary, the rows) and the follow run (the open plans moved on the hourly bars since their last
// check, every page written again; the scores and the top 10 stay those of the last full run).
//
// Inputs are files only (osa_prod makes no market-data calls): the daily and hourly bars of a bars file in the old OSA's
// bars_latest.json form, the saved screener tables, the earnings summary, the fundamentals cache and the news hot
// list under the old OSA's data root (read only), the watch lists of the core's root. Outputs go under the output root
// (the staging root until the takeover), in the old OSA's layout relative to its data root.
#ifndef OSA_HDATA_HOLD_RUN_H
#define OSA_HDATA_HOLD_RUN_H

#include <algorithm>
#include <array>
#include <filesystem>
#include <functional>
#include <map>
#include <string>
#include <utility>
#include <vector>

#include "hold_pages.h"
#include "splits.h"

namespace osa::hdata {

struct RunConfig {
  std::string model;          // tam | fam
  std::string core = "main";  // main, or a dev core's name
  std::string osa_root;       // the old OSA's data root (read only): tables, earnings, fundamentals, hot list
  std::string core_in;        // the core's root under the old OSA (read only): watch lists, the previous books, rows, summary
  std::string out_root;       // where this core's files are written (staging)
  std::string bars_file;      // {"1d": {SYM: [[day, o, h, l, c, v]]}, "60m": {SYM: [[UTC s, o, h, l, c, v]]}}
  std::string hot_file;       // news/hot/hot_list.json ("" = none)
  std::string params_file;    // the core's params ("" = the built-in values)
  std::string seed_file;      // the seed pool list
  std::string log_file;       // the run log ("" = stderr only)
  Us now = 0;
  enum Mode { Full, Follow, WatchlistsOnly } mode = Full;
  bool watchlists = true;
  std::string only_user;
  std::vector<std::string> extra;   // extra tickers for the pool (the command line's)
  // A240: the day's frozen news hot up names (hot_freeze_file(), written by the model's first nightly data job: `market
  // fam-fundamentals` for FAM, A245 `market history --model tam` for TAM): a full run whose file is for its own freeze
  // period (freeze_period()) takes its hot candidates from it, not from the live hot list, so it analyzes no stock the
  // data jobs never saw; "" = the live hot list (tests, replays)
  std::string hot_freeze_file;
  std::string splits_file;    // A433: market/splits.json ("" = none: tests, replays; no split is applied)
  // 12/24: the stocks a full run could not analyze for missing data (not a too-short history), with how many full runs
  // in a row each was missing ($OSA_PROD_DATA/var/hold/missing_<model>_<core>.json; "" = no streak kept: tests, replays)
  std::string miss_file;
};

// 12/24 (229 of 230 analyzed, SPRS with no daily bars: exit 2 every night). A few stocks missing among many is a WARN
// naming them (exit 0); it is still a FAIL (exit 2) when it looks like an outage: more than kHoldMissWarnMax(analyzed)
// stocks missing in one run (max(2, 2% of those analyzed)), or one stock missing kHoldMissFailRuns full runs in a row
// (2 full runs a night: about a day and a half)
constexpr int kHoldMissFailRuns = 3;
inline size_t kHoldMissWarnMax(size_t analyzed) { return std::max<size_t>(2, analyzed / 50); }
struct MissVerdict {
  int rc = 0;                                // 0 none or a WARN, 2 a FAIL
  std::string text;                          // the WARN / FAIL line ("" none missing)
  std::map<std::string, int> streaks;        // each missing stock: full runs in a row (the next state)
};
MissVerdict judge_missing(const std::vector<std::string> &missing, size_t analyzed, const std::map<std::string, int> &before);

struct RunResult {
  int rc = 0;                       // 0 ok (A244: also when every stock not analyzed has too short a history; 12/24: or a few
                                    // missing data, a WARN), 2 an outage (judge_missing), 1 failed, 3 another run holds the lock, 64 usage
  std::string error;
  size_t analyzed = 0, failed = 0;
  std::vector<std::string> picks, written;   // the top 10, the files written (relative to out_root)
  std::vector<std::string> late_hot;          // A240: hot up names that joined after the freeze (not analyzed; next night)
  size_t short_history = 0;                   // A244: of `failed`, those with too short a history (recent listings)
  std::vector<std::string> missing;           // 12/24: of `failed`, those missing data (named in the WARN / FAIL)
  std::string miss_text;                      // judge_missing's line
};

RunResult run_hold(const RunConfig &cfg);

// ---- the symbols a model's bars file must cover (CHANGELOG A101)
// the old OSA's bars_latest.json held every symbol its runs fetched (12/18: 276 TAM, 260 FAM). `osa_services market history`
// fetches the bars for this set: SPY (the model's context), then for each core (main and the owner's private_rules core by
// default): its stock pool (stock_pool() with that core's params), the active plans of its plan book, every watch
// list ticker and the active plans of every watch list book; then the news hot list's up names (explode / up_lot,
// fresh within the model's news_hot_hours). Files only, no network.
struct CorePaths {
  std::string core_in, out_root, params_file;   // the core's root under the old OSA's data root, its output root, its params
};
// The paths of a core as `osa_services hold` takes them by default: main = the roots themselves, a dev core =
// cores/hold/<model>/<core> under each; the params: $OSA_PROD_DATA/etc/hold/<model>/<core>/params.json, else the old OSA's
// var/osa_hold/<model>/<core>/params.json
CorePaths core_paths(const std::string &prod_root, const std::string &osa_root, const std::string &output_root, const std::string &model,
                     const std::string &core);

struct SymbolsConfig {
  std::string model;          // tam | fam
  std::string prod_root;             // $OSA_PROD_DATA (params)
  std::string osa_root;       // the old OSA's data root (read only): tables, watch lists, the books osa_prod starts from
  std::string output_root;    // the output root (the books osa_prod writes)
  std::string seed_file;      // the seed pool list
  std::string hot_file;       // news/hot/hot_list.json ("" = none)
  std::vector<std::string> cores = {"main", "private_rules"};
  Us now = 0;
  std::string hot_freeze_file;   // A240: when its freeze is for now's freeze period, its names replace the live hot names
};
struct SymbolsResult {
  std::vector<std::string> symbols;            // sorted, unique, upper case
  size_t pool = 0, plans = 0, watch = 0, hot = 0, held = 0;   // the distinct symbols each part gave (overlapping); held: A158
  std::string pool_source;                     // the main core's pool source: tables | seed | ""
  std::vector<std::string> cores, notes;       // the cores read; what was skipped and why
  std::vector<std::string> hot_names;          // A240: the hot up names used (sorted)
  bool hot_frozen = false;                     // A240: they came from the period's freeze
};
SymbolsResult hold_model_symbols(const SymbolsConfig &c);
// A218: the symbols on a model's cards (its top page shows the picks and every other active plan): the active plans
// of the model's main plan book, screeners/<model>/reports/<model>_plans.json under the output root, else under
// the old OSA's root, in book order. The TAM report run (`market tam-report`), the FAM fundamentals job (`market
// fam-fundamentals`) and the FAM company reports cover the TAM cards' symbols, so every TAM card links both reports.
std::vector<std::string> card_symbols(const std::string &output_root, const std::string &osa_root, const std::string &model);
// a card's links to its stock's detailed reports when their pages exist under the output root (out) or the old OSA's
// root (in): ("Technical report", all_stocks/<T>/<T>.html), ("Fundamentals report", fam/<T>/<T>.html), relative to folder
std::vector<std::pair<std::string, std::string>> report_links(const std::filesystem::path &out, const std::filesystem::path &in,
                                                              const std::filesystem::path &folder, const std::string &ticker);
// $OSA_PROD_DATA/market/hold_symbols_<model>.txt, the list `market history` reads (one symbol a line, # comments)
std::string hold_symbols_file(const std::string &prod_root, const std::string &model);
std::string hold_symbols_text(const SymbolsResult &r, const std::string &model, Us now);

// ---- A240 / A245: the hold hot list freeze (FAM, TAM)
// The nightly FAM data jobs (market fam-fundamentals 20:45, market history --model fam 20:55) and the plan runs (21:30,
// 21:45) read the news hot list at different times; a stock that turned hot in between was analyzed without its bars
// or fundamentals and failed (USAR, TARA on 12/22). The first of them, `market fam-fundamentals`, freezes the hot up
// names in $OSA_PROD_DATA/market/hold_hot_<model>.json; the history job and the plan runs of that freeze period use the
// frozen names. A name that turns hot later is listed in the file's "late" (by the plan run) and carried into the next
// freeze, so it is analyzed then, with its data, and never failed.
// A245: TAM the same, frozen by its only data job, `market history --model tam` (02:25 for the 03:00 / 03:15 runs,
// 19:55 for the 20:30 / 20:45 runs). TAM has two nightly sets a day, so its freeze period is the US Eastern day and a
// slot: "am" (before 09:30) or "pm" (from 17:00); the same history command runs hourly in the trading day before the
// follow runs (market_history_tam_follow): that time has no freeze period, so it neither writes nor uses a freeze.
struct HotFreeze {
  std::string model;
  std::string day, frozen_at;                     // the US Eastern day (YYYY-MM-DD), the time of the freeze
  std::string slot;                               // A245: "" (FAM: the whole day), "am" or "pm" (TAM)
  std::vector<std::string> symbols, carried, late;   // the frozen hot up names, the last freeze's late ones, today's late ones
  std::vector<std::string> names() const;         // symbols + carried, unique
  std::string period() const;                     // day, or "day slot"
};
std::string hot_freeze_file(const std::string &prod_root, const std::string &model);
std::string freeze_day(Us now);                    // now's US Eastern day, YYYY-MM-DD
// A245: the freeze period of a model at now: FAM its US Eastern day; TAM "YYYY-MM-DD am" before 09:30, "YYYY-MM-DD pm"
// from 17:00, "" in between (no freeze: the live hot list); "" for any other model
std::string freeze_period(const std::string &model, Us now);
bool read_hot_freeze(const std::string &path, HotFreeze &out);
// the freeze of c.now's period (c.model): the file's when it is for that period, else a new one (the live hot up
// names, plus the late names of an earlier freeze at most 4 days older) written to path; wrote tells which. No period
// (TAM in the trading day): nothing written, an empty freeze returned
HotFreeze freeze_hot(const SymbolsConfig &c, const std::string &path, bool &wrote, std::string &why);
// the plan run's late names added to the freeze of `period` (nothing when the file is for another period)
bool add_late_hot(const std::string &path, const std::string &period, const std::vector<std::string> &late, std::string &why);

// the bars file (the old OSA bars_latest.json): rows by interval and symbol
struct BarsFile {
  std::map<std::string, std::vector<std::array<double, 6>>> daily, hourly;   // [time, o, h, l, c, v]: day number / UTC s
  bool load(const std::string &path, std::string &why);
  // A433: a split whose ex date has bars: when the bars of before it are still at the old scale (the provider had not
  // adjusted them), they are put at the new one. The symbols changed
  std::vector<std::string> adjust(const std::vector<Split> &splits);
  // a daily or hourly bar of the symbol on or after the day (YYYY-MM-DD)
  bool trades_since(const std::string &symbol, const std::string &day) const;
};

}  // namespace osa::hdata

#endif
