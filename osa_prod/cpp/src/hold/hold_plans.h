// SPDX-License-Identifier: GPL-3.0-or-later
// hold_plans.h: the inputs of the TAM / FAM hold cores, read from the old OSA's files (read-only, no API call):
//   the plan book   <root>/screeners/<tam|fam>/reports/<m>_plans.json (the old OSA cpp/osa_hold, written by its full
//                   runs 20:30 / 03:00 TAM, 21:30 FAM and the hourly follow runs). <root> is <osa_data> for the main
//                   core and <osa_data>/cores/hold/<m>/<osa_core> for a dev core (private_rules ...).
//   daily bars      <osa_data>/var/osa_hold/<m>/bars_latest.json "1d" (the main core's run keeps the bars it read,
//                   about 400 days a symbol, today's bar after the 16:10 / 16:20 after-close run); a symbol it lacks
//                   (a dev core's own plan) from the newest <osa_data>/all_stocks/<SYM>/<SYM>_bars_<stamp>.csv
//   5-minute bars   <osa_data>/market/feed/<day>/bars.jsonl "k": "m" lines (the old OSA's market feed, appended all day;
//                   ts = the bar's start in UTC seconds; a later line for the same symbol and ts replaces an earlier
//                   one). Only the day's regular session [09:30, the close) is used, and only bars closed by the time
//                   asked. The feed follows a changing list of symbols, so a plan's symbol may have none that day: the
//                   hold core then uses the daily rule for it (CHANGELOG F14).
// The contract (fields osa_prod uses) is in docs/osa_inputs.md; the rules that use them in the hold models notes (internal: hold_models.md).
#ifndef OSA_HOLD_PLANS_H
#define OSA_HOLD_PLANS_H

#include <memory>
#include <map>
#include <set>
#include <string>
#include <vector>

#include "calendar.h"
#include "json_io.h"
#include "splits.h"
#include "types.h"

namespace osa {

struct HoldAdd {
  Px price = 0;
  double weight = 0;   // a part of plan_dollars
};
struct HoldTarget {
  Px price = 0;
  double part = 0;     // a part of the shares held when it is placed (the last target: all that is left)
};

// One plan of the model's plan book (the old OSA hold_plans.h), the fields the trader reads
struct HoldPlan {
  std::string id, model, symbol;     // symbol = "product"
  Ts issued = 0;
  double score = 0;
  std::string rating;                // the model's rating (TAM BUY | PULLBACK, FAM BUY | ACCUMULATE; "" not given): trade_memory's setup
  Px entry_low = 0, entry_high = 0, stop = 0;
  Ts entry_by = 0;                   // no entry after this
  double entry_weight = 0.5;
  std::vector<HoldAdd> adds;
  std::vector<HoldTarget> targets;
  std::string stop_rule;             // "low" (TAM) | "weekly_close" (FAM): informative, the core's model decides; an AI plan's own choice
  Ts time_stop = 0;                  // 0: none. Sell everything if no target has sold by then (TAM)
  Ts max_hold = 0;                   // sell everything at this time
  bool breakeven_after = false;      // the stop to the cost after Sell 1 (TAM)
  std::string status;                // OPEN WAITING (active) | STOPPED SOLD CANCELLED EXPIRED CLOSED (closed)
  Ts closed = 0;                     // when the model closed it (0: active)
  std::string close_reason;
  // an AI hold core's own plan (hold_ai, "source": "ai"): its stop (0: none) and targets (none: held until the AI
  // exits it or max hold) are optional, and it may name its size; it is never "gone from the book"
  bool ai = false;
  bool is_short = false;             // an AI plan that sells borrowed shares (A470): entry_high is the lowest price it sells at, the stop is over it
  std::string borrow;                // a short: "easy" | "hard" | "no" when it was planned; "" = not checked. Told, never a reason to refuse; no fee is charged
  Qty shares = 0;                    // > 0: the size the AI (or the owner's manual ticket) asked for
  double dollars_size = 0;           // > 0: the size in dollars (when no shares)
  std::string setup, reason;
  // the owner's manual buy ticket ("manual": true, a manual_order/1 buy on a core with hold.manual_buys): its own
  // shares, a DAY limit at entry_high until it fills or entry_by passes; the stop (0: none) and the targets (none)
  // are optional (neither = buy and hold: it sells only on a manual sell); never "gone from the book", never held
  // back by max_open_plans; the money gate (cash, max_exposure) still applies
  bool manual = false;
  // the ex dates of the stock splits its prices (and shares) already carry (A433; none: the key is not written)
  std::vector<std::string> splits;
  // closed by the model at `now` with a status that ends the trade (the old OSA hold_trader.h plan_exits: STOPPED,
  // SOLD, CANCELLED, EXPIRED; CLOSED = every sell point reached, the trader's own sells handle that)
  bool ended_at(Ts now) const {
    return closed > 0 && closed <= now &&
           (status == "STOPPED" || status == "SOLD" || status == "CANCELLED" || status == "EXPIRED");
  }
  bool closed_at(Ts now) const { return closed > 0 && closed <= now; }
};

// "No last day": a max_hold this far away never sells (a manual ticket, an AI plan that names none)
Ts hold_no_end();
// The AI's "stop_check" as the plan's stop_rule: "every_bar" -> "low", "week_end" -> "weekly_close", else ""
std::string hold_stop_check(const J &v);

// One plan from its JSON (the old OSA's shape); false with why when a field osa_prod needs is missing or wrong
bool parse_hold_plan(const J &j, HoldPlan &out, std::string *why = nullptr);
// The same shape back (for the cycle record; parse_hold_plan reads it again to the same plan)
J hold_plan_json(const HoldPlan &p);
// Every plan of a plan book ({"active": {id: plan}, "closed": [plan]}); a bad plan is skipped and its reason kept
std::vector<HoldPlan> parse_plan_book(const J &book, std::vector<std::string> *errors = nullptr);

// One daily bar: t = 09:30 US Eastern of its day (so an order placed before the open works on it)
Bar daily_bar(const cal::Date &d, double o, double h, double l, double c, std::int64_t v);
// bars_latest.json's "1d" rows of one symbol ([["YYYY-MM-DD", o, h, l, c, v], ...]) by day
std::map<std::string, Bar> parse_daily_rows(const J &rows);
// An all_stocks bars CSV (Date,Time,Timezone,Open,High,Low,Close,Volume,...) by day
std::map<std::string, Bar> parse_daily_csv(const std::string &text);

// A split of the plan's stock (A433): every price divided by the ratio, the shares it asks for multiplied by it, the ex
// date noted. false (nothing changed) when the plan is another stock's, was issued on or after the ex date, or
// already carries this split
bool split_hold_plan(HoldPlan &p, const Split &s);

// Where a hold core's inputs come from (the old OSA's files live; a test's memory)
class HoldSource {
public:
  virtual ~HoldSource() = default;
  // the plan book now; false when it cannot be read (the step then adopts nothing and ends nothing by the book)
  virtual bool plans(std::vector<HoldPlan> &out, std::string *why) = 0;
  // the daily bar of a symbol on a day; false when there is none (yet)
  virtual bool bar(const std::string &symbol, const cal::Date &day, Bar &out) = 0;
  // the day's 5-minute bars of a symbol that closed by `until`, 04:00 to 20:00 (oldest first); false when none. A core
  // without hold.extended_hours leaves out those outside the regular session (HoldCore::day_bars)
  virtual bool bars5(const std::string &, const cal::Date &, Ts, std::vector<Bar> &) { return false; }
  // the same, without a bar the feed may still change (A467: a bar is given to the book once)
  virtual bool bars5_final(const std::string &symbol, const cal::Date &day, Ts until, std::vector<Bar> &out) {
    return bars5(symbol, day, until, out);
  }
  // what the files say about these stocks (A462, hold_facts.h hold_file_facts): for the hold AI's context only
  virtual J facts(const std::set<std::string> &) { return J::object(); }
  // the known cash dividends (A439); false when there is no file
  virtual bool dividends(std::vector<Dividend> &out) {
    out.clear();
    return false;
  }
  // the known stock splits (A433); false when there is no file (nothing is adjusted)
  virtual bool splits(std::vector<Split> &out, std::string *why) {
    out.clear();
    if(why) *why = "no splits source";
    return false;
  }
};

// the old OSA's market feed file of a day, read as it grows (only the bytes appended since the last read are parsed)
class FeedBars {
public:
  explicit FeedBars(std::string osa_data) : osa_(std::move(osa_data)) {}
  // final_only: the bars the feed says are done (its "f": 1), and any that ended kBarSettled seconds before `until`
  bool bars5(const std::string &symbol, const cal::Date &day, Ts until, std::vector<Bar> &out, bool final_only = false);
  static constexpr Ts kBarSettled = 600;

private:
  void refresh(const cal::Date &day);
  std::string osa_, day_;
  long long offset_ = 0;
  std::map<std::string, std::map<Ts, Bar>> bars_;   // symbol -> bar start -> bar (04:00 to 20:00)
  std::map<std::string, std::set<Ts>> forming_;     // ... and the starts of those last written before they ended
};
// One feed line ({"k": "m", "s", "ts", "o", "h", "l", "c", "v", "f"}) as a bar of `day`, 04:00 to 20:00; false for
// any other line (daily rows, another day, outside those hours, a bad price)
bool parse_feed_line(const std::string &line, const cal::Date &day, std::string &symbol, Bar &out, bool *final = nullptr);

class OsaHoldSource : public HoldSource {
public:
  // model "tam" | "fam"; osa_core "" = the main root
  OsaHoldSource(std::string osa_data, std::string model, std::string osa_core);
  bool plans(std::vector<HoldPlan> &out, std::string *why) override;
  bool bar(const std::string &symbol, const cal::Date &day, Bar &out) override;
  bool bars5(const std::string &symbol, const cal::Date &day, Ts until, std::vector<Bar> &out) override {
    return feed_->bars5(symbol, day, until, out);
  }
  bool bars5_final(const std::string &symbol, const cal::Date &day, Ts until, std::vector<Bar> &out) override {
    return feed_->bars5(symbol, day, until, out, true);
  }
  bool dividends(std::vector<Dividend> &out) override { return load_dividends(splits_path(osa_), out); }
  bool splits(std::vector<Split> &out, std::string *why) override { return load_splits(splits_path(osa_), out, why); }
  J facts(const std::set<std::string> &symbols) override;
  std::string plan_path() const { return plans_; }

private:
  void load_latest();
  std::string osa_, model_, plans_;
  long long latest_mtime_ = -2;
  std::map<std::string, std::map<std::string, Bar>> latest_;   // symbol -> day -> bar
  std::map<std::string, std::pair<std::string, std::map<std::string, Bar>>> csv_;   // symbol -> (file, bars)
  std::shared_ptr<FeedBars> feed_;   // one reader for every hold core of the process: the day's file is parsed once (A467)
};

}  // namespace osa

#endif
