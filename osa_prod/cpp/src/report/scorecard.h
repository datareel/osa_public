// SPDX-License-Identifier: GPL-3.0-or-later
// scorecard.h: how well a core is doing, judged by not losing every day (docs/reports.md). Read only: every
// function here reads a data root ($OSA_PROD_DATA) or the old OSA's ledgers and writes nothing.
//
// A core day's result comes from its day folder <prod_data>/cores/<core>/<day>/:
//   realized     summary.json "realized" (written at 20:00); a day still in progress: the journal rebuilt by the
//                Session's own recovery (the same arithmetic as the books)
//   ai cost      summary.json "ai_cost_usd" when there, else the "ai" records of inputs.jsonl (cost_usd), else the
//                ai/reply_*.json files (total_cost_usd). Only AI cores have any.
//   net          realized - ai cost (the day's P&L after costs)
// A day is green when net > 0, red when net < 0, flat otherwise; a day counts as traded when it closed a round
// trip or had a cost (an AI core that paid for its calls and traded nothing is a red day).
//
// Streaks run over the core's days in the data in date order: a flat day ends a red streak; a day the core did not
// run (no folder) is skipped. Weeks are Monday-Friday (key: the Monday); a week is complete once its last trading
// day is before the report day, or is the report day and that day is finished. Red weeks in a row count complete
// weeks only (newest back).
#ifndef OSA_SCORECARD_H
#define OSA_SCORECARD_H

#include <cmath>
#include <set>
#include <string>
#include <vector>

#include "json_io.h"

namespace osa {

struct DayResult {
  std::string day;
  double realized = 0, ai_cost = 0, net = 0;   // dollars
  int round_trips = 0, wins = 0, losses = 0;
  bool finished = false;                        // summary.json written (the day is over)
  J trades = J::array();                        // [{symbol, pnl, side?}]
  std::string color() const;                    // green | red | flat
  bool traded() const { return round_trips > 0 || color() != "flat"; }
  J to_json() const;
};

// One day folder (missing folder or files: a flat day with finished = false)
DayResult read_day_result(const std::string &folder, const std::string &day);
// The core's day folders up to and including `upto` (YYYY-MM-DD; "" = all), oldest first
std::vector<DayResult> read_core_days(const std::string &prod_data, const std::string &core, const std::string &upto = "");

// Calendar helpers (US trading days)
std::string week_of(const std::string &day);                        // the Monday of the day's week
std::string week_last_trading_day(const std::string &monday);       // "" when the week has no trading day
std::vector<std::string> trading_days_back(const std::string &asof, int n);   // the last n trading days <= asof, oldest first
std::string next_trading_day(const std::string &day);

struct WeekResult {
  std::string week;                 // the Monday
  double net = 0;
  int days = 0, traded = 0, green = 0, red = 0;
  bool complete = false;
  std::string color() const;        // green | red | flat (by net)
  J to_json() const;
};
std::vector<WeekResult> week_results(const std::vector<DayResult> &days, const std::string &asof);

// A window of days (rolling N): traded days, green %, net, worst day, red weeks inside it
struct WindowScore {
  int days = 0, traded = 0, green = 0, red = 0;
  double win_pct = NAN;             // green / traded x 100 (NaN: nothing traded)
  double net = 0, worst = 0;        // worst: the lowest day net (0 when no red day)
  std::string worst_day;
  int red_weeks = 0;                // weeks (Monday keys) of the window's days with a negative sum
  J to_json() const;
};
WindowScore window_score(const std::vector<DayResult> &days, const std::set<std::string> &window);

struct Scorecard {
  std::string core, model, asof;
  bool production = false;
  double max_daily_loss = NAN;      // the core's limit (NaN: none)
  int days = 0, traded = 0, green = 0, red = 0, flat = 0;
  double win_pct = NAN;             // over the run so far
  WindowScore r10;                  // the last 10 trading days
  int longest_red_streak = 0, red_streak = 0;   // red days in a row: the longest, and the one ending at the newest day
  double avg_green = NAN, avg_red = NAN;        // the average green day and red day (red: negative)
  double net = 0;                   // the run's net after costs
  double worst = 0;                 // the worst day net (0 when no red day)
  std::string worst_day;
  double worst_vs_limit_pct = NAN;  // -worst / max_daily_loss x 100
  bool have_today = false;
  DayResult today;                  // the asof day, when the core has it
  std::vector<WeekResult> weeks;
  int red_weeks = 0;                // complete red weeks in the run
  int red_weeks_in_row = 0;         // complete red weeks in a row, newest back
  J to_json() const;
  std::string line() const;         // one text line
};
Scorecard score_days(const std::string &core, const std::vector<DayResult> &days, const std::string &asof,
                     double max_daily_loss = NAN);

// the old OSA's results for the same days, read only from its ledgers (the FIFO of cores/trade_memory.cpp):
// osa_core "" = the production root's paper ledger, else that core's virtual ledger; <day>.jsonl and
// <day>_short.jsonl. A day is traded when it closed a round trip. No AI cost is known for the old OSA.
struct Baseline {
  std::string label, ledger;
  int days = 0, traded = 0, up = 0, down = 0;
  double net = 0;
  J by_day = J::object();           // day -> {pnl, trips}
  J to_json() const;
  std::string line() const;         // "PROD up 1 of 8 traded days, net ..."
};
Baseline old_osa_baseline(const std::string &osa_data, const std::string &osa_core, const std::vector<std::string> &days,
                           const std::string &label);

std::string fmt_dollars(double v);   // "+12.50" / "-3.00" / "0.00"
std::string fmt_pct(double v);       // "62%" / "-" for NaN

}  // namespace osa

#endif
