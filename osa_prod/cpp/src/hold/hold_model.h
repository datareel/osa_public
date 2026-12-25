// SPDX-License-Identifier: GPL-3.0-or-later
// hold_model.h: the hold models, the Strategy of a hold core. A model sees the book and the plan book and acts only
// through the HoldBook (orders through its money gate, the position changes journaled). Once a trading day:
//   on_open   the morning step (before 09:30): waiting plans past their buy-by are retired, new plans adopted,
//             the day's DAY orders placed (exits at the market, entries, the average-down legs, the stop, the targets)
//   on_fill   a fill of the day's bar (the evening step): TAM moves the stop to the cost after Sell 1
//   on_close  the evening step after the fills and marks: sold-out positions retired, and the exits decided for
//             the next open (the plan ended by the model, max hold, the time stop, FAM's weekly close under the stop)
// HoldRules is the old OSA's hold trader (cpp/osa_trader/hold_trader.h) on daily bars:
//   tam_rules  the stop is a DAY sell stop (a daily low at or under it sells everything); break-even after Sell 1
//   fam_rules  stop_rule "plan": checked on the week's last trading day, a close under it sells everything at the
//              next open; the default "disaster": a DAY sell stop disaster_stop_pct % under the last average-down level
// Both average down (hold.average_down, the owner 2026-12-15): the entry for entry_weight of plan_dollars, then each
// average-down level for its weight, never chased, until Sell 1 fills (the old OSA day_orders).
// The rules are in the hold models notes (internal: hold_models.md), with what is not ported.
#ifndef OSA_HOLD_MODEL_H
#define OSA_HOLD_MODEL_H

#include <memory>
#include <set>
#include <string>
#include <vector>

#include "hold_book.h"

namespace osa {

constexpr int kHoldRules = 4;

// What a step knows besides the book
struct HoldStep {
  Ts now = 0;            // the step's time (the morning step: open_at; the evening step: close + close_delay_min)
  cal::Date day;
  bool enabled = true;   // false: no new plan and no buy; held shares keep their stops, targets and exits
  bool plans_ok = true;  // false: the plan book could not be read (nothing adopted, nothing ended by the book)
  // the evening step: the symbols whose FAM weekly-close check already ran on the day's 5-minute bars (at about
  // 15:50, like the old OSA); the others get the daily rule in on_close
  std::set<std::string> weekly_done;
  // the money gate's caps (settings.h hold_capped: false only for hold_ai in virtual)
  bool capped = true;
  // the evening step: true while the fills come from a symbol's 5-minute bars (an entry filled there gets its
  // average-down legs from the next bar, the old OSA's next trader cycle); false on a daily bar (the next morning)
  bool intraday = false;
  // the rules this step was made under (the step record's "rules", 1 when it names none), so a rebuild from
  // steps.jsonl gives an old day's own result: 2 = a plan found no free slot waits for one, and a plan the model
  // stopped on the plan's own stop does not sell a position on the wide stop (A434)
  // 3 = the day in steps (A467, hold_manager.h): the held shares' orders work from the open, and on_open runs again in
  // every trading pass, on the orders that are working
  // 4 = the hold AI's own rules (A468): its prices, parts, stops, targets and days as it gives them
  int rules = kHoldRules;
  bool start = false;   // the start step (09:30): the held shares' stops, targets and exits only, no buy
  std::set<std::string> no_adds;   // the morning step: positions whose plan the model closed (no average-down buy)
  // hold_ai, the morning step: the AI's recorded decision (hold_plan/1, checked) or null
  J ai;
};

// the plan is the AI's own and is traded on its own rules
inline bool own_rules(const HoldStep &step, const HoldPlan &p) { return p.ai && step.rules >= 4; }

// The stop of a rules plan by the core's settings (HoldSettings stop_rule; hold_ai's and manual tickets: their own)
enum class HoldStopRule { Plan, Wider, Disaster };
inline const char *stop_rule_name(HoldStopRule r) {
  return r == HoldStopRule::Plan ? "plan" : r == HoldStopRule::Wider ? "wider" : "disaster";
}
HoldStopRule hold_stop_rule(const HoldSettings &s, bool weekly_book, const HoldPlan &p);
// the plan's last (lowest) average-down level; its entry_high when it has none
Px last_average_down_level(const HoldPlan &p);
// the stop price the rule gives (whole cents): plan = the plan's; wider = L - stop_wider_mult x (L - the plan's
// stop); disaster = L x (1 - disaster_stop_pct / 100), L = last_average_down_level
Px hold_rule_stop(const HoldSettings &s, bool weekly_book, const HoldPlan &p);

class HoldModel {
public:
  virtual ~HoldModel() = default;
  virtual std::string name() const = 0;
  // the start of the day (rules 3): the orders of the shares held, which work from the open on
  virtual void on_start(HoldBook &, const HoldStep &) {}
  // the morning step; from rules 3 on also every later trading pass of the day
  virtual void on_open(HoldBook &book, const HoldStep &step, const std::vector<HoldPlan> &plans) = 0;
  virtual void on_fill(HoldBook &, const HoldStep &, const HoldFill &) {}
  virtual void on_close(HoldBook &book, const HoldStep &step, const std::vector<HoldPlan> &plans) = 0;
  // FAM's weekly close on 5-minute bars: the time of the check on `day` (0: none that day), and the check itself
  // with the last 5-minute close by then (the old OSA hold_trader.h stop_watch: a market sell of every share)
  virtual Ts weekly_check_at(const cal::Date &) const { return 0; }
  virtual void weekly_check(HoldBook &, const HoldStep &, const std::string &, Px, Ts) {}
};

class HoldRules : public HoldModel {
public:
  enum class StopRule { DailyLow, WeeklyClose };
  HoldRules(std::string name, StopRule rule, bool breakeven) : name_(std::move(name)), rule_(rule), breakeven_(breakeven) {}
  std::string name() const override { return name_; }
  void on_start(HoldBook &book, const HoldStep &step) override;
  void on_open(HoldBook &book, const HoldStep &step, const std::vector<HoldPlan> &plans) override;
  void on_fill(HoldBook &book, const HoldStep &step, const HoldFill &f) override;
  void on_close(HoldBook &book, const HoldStep &step, const std::vector<HoldPlan> &plans) override;
  Ts weekly_check_at(const cal::Date &day) const override;
  void weekly_check(HoldBook &book, const HoldStep &step, const std::string &symbol, Px last, Ts t) override;

protected:
  // a stop may be one that is checked at the week's end
  virtual bool weekly() const { return rule_ == StopRule::WeeklyClose; }

private:
  void adopt(HoldBook &book, const HoldStep &step, const std::vector<HoldPlan> &plans);
  void orders(HoldBook &book, const HoldStep &step, const std::string &id);
  // a trading pass (rules 3): what ended or ran out of time is sold at once, new plans are adopted, and each order
  // that is missing is placed (those working stay as they are)
  void pass(HoldBook &book, const HoldStep &step, const std::vector<HoldPlan> &plans);
  // the target legs not sold and not working yet, for the shares held, from `from` (mark: the last price)
  void target_orders(HoldBook &book, const HoldStep &step, const std::string &id, Px mark, Ts from);
  // the stop rule of the core's settings on every position (until TAM's break-even move owns the stop)
  void apply_stop_rule(HoldBook &book, const HoldStep &step, const std::vector<std::string> &ids);
  // why a held position is sold by the plan book or the time ("" = kept); p: its plan in the plan book, or nullptr
  std::string exit_reason(const HoldBook &book, const HoldStep &step, const HoldPosition &pos, const HoldPlan *p) const;
  // the plan's average-down legs not filled yet as DAY limit buys from `from` (the no-chase check against `last`);
  // the shares they ask for
  Qty add_orders(HoldBook &book, const HoldStep &step, const std::string &id, Px last, Ts from);
  bool sells_on_end(const HoldSettings &s, const HoldStep &step, const HoldPosition &pos, const HoldPlan &book_plan) const;
  // the stop is a resting stop order (TAM, or any book on the wider / disaster rule), not FAM's weekly close
  bool resting_stop(const HoldSettings &s, const HoldPlan &p) const;
  std::string name_;
  StopRule rule_;
  bool breakeven_;
};

// hold_ai (CHANGELOG A32): the AI's own plans (made from its hold_plan/1 decision by the hold core, recorded in the
// step as its plans) on the same book. The AI makes its own rules (A468, the owner 2026-12-23): its prices, sizes, stops,
// targets, parts and days are used as it gives them, changed either way or taken away; nothing is added by the core.
// Its "exit" sells at the next bar, its "cancel" drops a waiting plan; an AI plan is never "gone from the book". In virtual (hold_capped false) no max_exposure,
// max_open_plans, min_price or one-entry-per-position: only the cash (and the AI cost cap, in the hold core).
class HoldAi : public HoldRules {
public:
  explicit HoldAi(StopRule rule) : HoldRules("hold_ai", rule, false) {}
  void on_open(HoldBook &book, const HoldStep &step, const std::vector<HoldPlan> &plans) override;

protected:
  bool weekly() const override { return true; }   // on either book, for a plan that asks for it

private:
  void adjust(HoldBook &book, const HoldStep &step);
  // an "exit" entry that names shares or a part: that many are sold at the market, the position stays
  void sell_part(HoldBook &book, const HoldStep &step, const J &t);
};

// A model by its name: tam_rules | fam_rules | hold_ai (book: "tam" | "fam", hold_ai's stop rule); nullptr otherwise
std::unique_ptr<HoldModel> make_hold_model(const std::string &name, const std::string &book = "");
std::unique_ptr<HoldModel> make_hold_model(ModelType m);

// hold_plan/1 (the hold AI's decision): "" when well formed, else the first reason. Required: an object with
// "schema": "hold_plan/1". Optional (null = left out): "plans" (objects: "ticker" 1-10 capital letters, digits, . or -;
// "buy" > 0; "good_until" a day from today on; "stop" under the buy; "stop_check" every_bar | week_end; "targets"
// [{"price", "part" over 0 to 1}] or "target"; "shares", "dollars" >= 0; "max_hold_days"; "setup", "reason" text),
// "exit" (tickers, or {"ticker", "shares" | "part"}), "cancel" (tickers), "adjust" (HoldBook::change). Other keys are
// allowed and ignored. This checks the frame only: an entry that cannot be an order is left out alone and written down
std::string validate_hold_plan(const J &d);
// why one entry of "plans" cannot be an order ("" = it can)
std::string hold_plan_error(const J &entry, const cal::Date &day);
// The decision's plans as hold plans issued at `now` (buy-by: the close of good_until, else of today; no max_hold_days:
// no last day; the stop at every bar unless it asks for the week's end). Ids "ai-<day>-<ticker>[-n]". left_out: [{"plan", "why"}]
std::vector<HoldPlan> hold_ai_plans(const J &decision, const cal::Date &day, Ts now, const std::string &book, J *left_out = nullptr,
                                    bool extended = false);   // extended: "today" lasts to the end of the late session (A488)

// Prices: whole cents (round half up), and up to the next cent, at $1 and over; under $1 the 1/10000 tick is kept
// (no price rule: a sub-dollar price must not round to 0)
inline Px cents(Px p) { return p >= PX_SCALE ? ((p + 50) / 100) * 100 : p; }
inline Px cents_up(Px p) { return p >= PX_SCALE ? ((p + 99) / 100) * 100 : p; }
// The day is its week's last trading day (the next trading day is in a later Monday-Sunday week)
bool last_trading_day_of_week(const cal::Date &d);

}  // namespace osa

#endif
