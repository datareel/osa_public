// SPDX-License-Identifier: GPL-3.0-or-later
// night_list.h: the SIP overnight list (docs/lists.md "Overnight list"): every 30 minutes from 20:00 to 04:00 on the
// nights before a trading day, the stocks to watch in the overnight session (8 PM - 4 AM ET), written as the old OSA
// writes them:
//
//   screeners/sip/reports/sip_daytrade_top10_night.csv     (+ its var/internal twin)   read by OTT
//   screeners/sip/reports/sip_daytrade_night.inc.html                                   read by the website
//   all_stocks/osa_sip_night_list_last_update.txt                                       read by the website
//
// Candidates: the news hot list's up-rated items fresh for the night and the evening's after-hours list and gainers;
// only stocks the broker trades overnight (its read-only overnight view); a plan from the after-hours bars; the
// night's technical check from tonight's quotes; ranked by the news run probability, the rating, the move.
//
// The reads come through a NightPlanner: the overnight view (which stocks trade overnight and their overnight quotes),
// the after-hours read of the 5 minute bars, the plan levels (the SIP plan producer's extended profile + session
// levels) and the daily reads (RSI, ADR, trend). D50: the overnight view comes from a data provider, not the broker
// (the old OSA asked the broker). The live planner (night_provider.h, A154) reads the overnight snapshots and the bar
// caches osa_prod already writes; the recorded one replays the old OSA's own night run, for parity; see docs/lists.md.
#ifndef OSA_LISTS_NIGHT_LIST_H
#define OSA_LISTS_NIGHT_LIST_H

#include <functional>
#include <map>
#include <string>
#include <vector>

#include "calendar.h"
#include "lists_common.h"
#include "lists_config.h"

namespace osa::lists::night {

constexpr int START_MIN = 20 * 60, END_MIN = 4 * 60, FRESH_HOURS = 24, MOVERS_TAKE = 10, HISTORY_DAYS = 30;

struct Settings {
  double news_min_price = 0, min_price = 0;
  int top = 10;
  bool gate = true;
  double max_adr = 5.0, max_rsi = 85.0, min_hold = 0.5, low_slack = 0.002;
  int min_bars = 6, min_data = 3;
};
Settings settings_of(const ListsConfig &c);

// ---- the clock ----
long evening_of(Ts now);       // the day number of the evening a night belongs to (before 04:00: the day before)
long session_day(Ts now);      // the trading day after the evening
// 20:00-04:00 of an evening whose next day is a trading day (the broker's overnight session)
bool in_night(Ts now);

// ---- inputs ----
// A ticker the list takes: ^[A-Z0-9.^=-]{1,12}$ (vendor text becomes a file name and a request argument)
bool ticker_ok(const std::string &t);
// news/hot/hot_list.json's up-rated items fresh at now: {TICKER: {News_Hot_*, Run_Prob, Float_Shares, Avg_Volume,
// News_Price}} (the latest published item per ticker)
J hot_candidates(const J &hot_doc, Ts now);
// the evening's sip_daytrade_top10_post.csv and sip_movers_post.csv (only when written that evening): the first 10
// rows' tickers -> their source labels ("after-hours list", "after-hours gainer")
std::map<std::string, std::vector<std::string>> mover_candidates(const std::string &reports_dir, long evening);

// 5 minute bars (US Eastern day number and minute) and their after-hours read
struct IntradayBar {
  long day = 0;
  int minute = 0;
  double o = 0, h = 0, l = 0, c = 0, v = 0;
};
// night_list.after_hours: the last after-hours session (16:00-20:00) in the bars: AH_Last, AH_Day, AH_Volume,
// AH_Change (against that day's last regular bar), Regular_Close; {} without after-hours bars
J after_hours_from_bars(const std::vector<IntradayBar> &bars);

struct View {   // from the overnight data provider (D50)
  std::map<std::string, bool> supported;   // a ticker missing here is "unknown" and left out
  std::map<std::string, double> quotes;    // the overnight last price
};

struct NightPlanner {
  std::function<View(const std::vector<std::string> &)> view;
  std::function<J(const std::string &)> after_hours;   // after_hours_from_bars + Bars_Source; {} without bars
  // the plan of a row whose AH_Last is the reference price: Reference_Price, Buy_Start, Add_Price, Stop_Exit,
  // Average_Entry, Sell_Target_1..4, Reward_Risk, Session_Levels; {"Plan_Problem": text}; {} for no plan
  std::function<J(const J &row)> levels;
  std::function<J(const std::string &)> daily;          // RSI_14, Direction, ADR_Pct (each only when known)
};

// ---- the night's technical check ----
struct Check {
  std::string state = "na";   // pass | fail | na
  J value;
};
using Checks = std::map<std::string, Check>;   // vwap, hold, rvol, higher_lows, extension, rsi, trend
const std::vector<std::string> &check_names();
// techcheck.evaluate for the night: tonight's quotes (path) and the 8 PM close (base)
Checks night_checks(const J &row, const Settings &s, const std::vector<double> &path, const J &base);
// techcheck verdict: Tech_Pass, Tech_Passed, Tech_Checks, Tech_Reasons, Tech_Refusal
J verdict(const Checks &d, const Settings &s);

// ---- build ----
double move_points(const J &move);
struct Build {
  std::vector<J> rows;            // ranked, at most top
  std::vector<std::string> log;   // what was left out and why
};
// history: tonight's earlier quote lines ({"time", "quotes": {T: {"q", "base"}}})
// extra: more candidates and their source labels (A154: the overnight scan's movers), merged with the after-hours lists'
Build build(const J &hot_doc, const std::string &reports_dir, const std::vector<J> &history, const Settings &s,
            const NightPlanner &p, Ts now, const std::map<std::string, std::vector<std::string>> &extra = {});

// ---- write ----
const std::vector<std::string> &columns();            // the public CSV
const std::vector<std::string> &internal_columns();   // the full CSV (internal)
// legacy (etc/sip_plan.json legacy_columns, sip_plan_settings.h): true = the old OSA's columns; false = without
// Add_Price (one entry per position, CHANGELOG D20). The full CSV keeps every column (osa_prod's own lists/night folder).
std::string public_csv(const std::vector<J> &rows, bool legacy = true);    // the public file (news words scrubbed)
std::string internal_csv(const std::vector<J> &rows, bool legacy = true);  // its var/internal twin
std::string full_csv(const std::vector<J> &rows);
std::string generated_text(Ts now);                    // "Mon Dec 14, 2026 10:30 PM ET"
// the run stamp + the SIP fragment; chart: the night chart exists (charts/sip_daytrade_summary_night.png next to the
// fragment): only then is its <img> in the fragment (D50)
std::string html(const std::vector<J> &rows, Ts now, bool chart = false);
// The same fragment from the list's published CSV (sip_daytrade_top10_night.csv, public or internal columns): the
// website preview of a list already published (docs/sip_pages.md; D60, the list is not built again). now: the run's
// time (its archive stamp); "" with why when the text is not the night list.
std::string html_from_csv(const std::string &csv_text, Ts now, bool chart, std::string &why);
// the per-run archive (D50): screeners/sip/reports/archive/sip_daytrade_top10_night_<YYYYMMDD_HHMMSS ET>.csv, as
// the old OSA names it; archive_name is the file name of a run at now
std::string archive_name(Ts now);
// tonight's quote line ({"time", "quotes"}) or "" when no row has an overnight quote
std::string history_line(const std::vector<J> &rows, Ts now);

// ---- the recorded planner: the old OSA's own night run ----
// From the old OSA's sip_daytrade_top10_night_full.csv: every ticker in it is supported overnight with its Night_Last
// as the quote; its after-hours, level and daily columns are the reads. false with why when it is not that file.
bool recorded_planner(const std::string &full_csv_text, NightPlanner &out, std::string &why);

}  // namespace osa::lists::night

#endif
