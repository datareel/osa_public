// SPDX-License-Identifier: GPL-3.0-or-later
// hold_plan.h: the TAM / FAM plan and the plan book (the old OSA cpp/osa_hold/hold_plans.h). A plan is kept as the JSON
// object the book holds, keys in their order, so the book written back is byte for byte the old OSA's: osa_prod's hold trader
// (cpp/src/hold/hold_plans.cpp), the old OSA's hold trader and the website read it. Prices are float dollars here, as in
// the file (a contract value, not a osa_prod order price: the trader turns them into Px when it reads the book).
//
// The life of a plan: issued (an entry fills at once when the price is in the zone) -> WAITING -> OPEN on the entry ->
// adds (only before Sell 1) -> sells at the targets (the stop moves to break-even after `breakeven_after`) -> ended:
// STOPPED, SOLD (a sell warning, the time stop, the max hold), CLOSED (every target sold, or no price for 10 trading
// days), EXPIRED (no entry by the buy-by time), CANCELLED (a SELL warning, or out of the top 10, before the entry).
#ifndef OSA_HDATA_HOLD_PLAN_H
#define OSA_HDATA_HOLD_PLAN_H

#include <optional>
#include <string>
#include <tuple>
#include <utility>
#include <vector>

#include "hold_py.h"
#include "hold_time.h"
#include "splits.h"

namespace osa::hdata {

constexpr double FEE = 0.0005;          // the break-even stop: average cost x (1 + 2 x FEE)
constexpr size_t KEEP_CLOSED = 300;     // the closed plans a book keeps

bool active(const J &plan);                       // WAITING or OPEN
Us when(const J &v);                              // a time field (0 when not a time)
std::optional<Us> when_opt(const J &v);
std::string fmt_time(const J &v, bool date_only = false);   // "Fri Oct 30 2026 16:00 ET"
std::string px(double v);                         // a price in the texts: 2 decimals with commas (4 under $1)

struct Levels {
  double entry_low = 0, entry_high = 0, entry_weight = 0.5, stop = 0;
  Us entry_by = 0, max_hold = 0;
  std::optional<Us> time_stop;
  std::vector<std::tuple<std::string, double, double>> adds;           // label, price, weight
  std::string stop_rule = "low", stop_text, time_stop_text;
  std::vector<std::tuple<std::string, double, double, Us>> targets;    // label, price, part, eta
  J runner;                                                            // text or null
  std::vector<Us> reviews;
  J breakeven_after;                                                   // target number or null
  std::vector<std::string> notes;
  J meta = J::object();
  double cooldown_days = 3;
  bool ok = true;
};

struct Warning {
  std::string code, level, text;   // level SELL | TRIM | WATCH
  std::optional<Us> time;
  std::optional<double> price;
};

struct HBar {
  Us t;
  double o, h, l, c, v;
};

std::optional<double> average_cost(const J &plan);
J result(const J &plan, std::optional<double> mark = std::nullopt);
bool any_hit(const J &plan);
void close(J &plan, const std::string &reason, std::optional<double> price, Us t, const std::string &status = "CLOSED");

J new_plan(const std::string &model, const std::string &product, Us now, double price, const J &row, const Levels &lv);
// one hourly bar; false once the plan is no longer active
bool one_bar(J &plan, Us t, double open, double high, double low);
// the hourly bars that end after the last check (the bar the plan was issued in is skipped)
void track(J &plan, const std::vector<HBar> &bars, Us now);
// the time from which the plan's bars are still to be read: "checked", or meta "bars_to" when the bars were behind (A441)
Us bars_since(const J &plan);
// FAM: the first weekly close under the stop after the entry ends the plan (weekly: (day, close), oldest first)
void weekly_stop(J &plan, const std::vector<std::pair<int64_t, double>> &weekly);
// the model's warnings now: the first SELL ends the plan
void apply_warnings(J &plan, const std::vector<Warning> &warnings, Us now, double price);
// buy-by, time stop, max hold
void time_checks(J &plan, Us now, double price);
// A433: a split of the plan's stock. split_due: issued before the ex date and not adjusted for it yet; split_plan puts
// every price of the plan (levels, cost, proceeds, the last price) at the new scale, notes the ex date ("splits") and
// adds an event
bool split_due(const J &plan, const Split &s);
void split_plan(J &plan, const Split &s, Us now);
// what to do now: (status label, text)
std::pair<std::string, std::string> action(const J &plan, std::optional<double> price);

// the plan book {"active": {product: plan}, "closed": [plan, newest first], "cooldown": {product: until}}
J load_book(const std::string &path, std::string *why = nullptr);
std::string book_text(J &book);                     // trims closed to KEEP_CLOSED; json.dumps(indent=1)
void retire(J &book, Us now);                       // ended plans -> closed, cooldowns set and pruned
bool cooling(const J &book, const std::string &product, Us now);

}  // namespace osa::hdata

#endif
