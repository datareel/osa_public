// SPDX-License-Identifier: GPL-3.0-or-later
// hold_manager.h: the daily cycle of the hold cores (tam_rules / fam_rules), run from the osa_prod manager (SipManager
// calls HoldManager::cycle every manager cycle; tests run it alone). The same reload-each-cycle rule as SIP: the
// core.json files are read at the start of every manager cycle (CoreHost::begin_cycle) and a hold core uses its
// newest good config at its next step, never a restart (docs/core_settings.md).
//
// A hold core's trading day is made of steps (A467, the owner's choice of 2026-12-23: as the old OSA, not two steps a day):
//   start     09:30 (04:00 with hold.extended_hours, A488: its day ends at 20:00, the times below move with it): the DAY orders of an earlier day expire, splits and dividends; the stops, targets and exits of
//             the shares held work from the open on. It is stamped 09:30 also when it runs late: they are resting
//             orders, decided the evening before, and the bars missed are read (the old OSA's stop watch did that)
//   open      open_at (09:40): the first trading pass (HoldModel::on_open), with hold_ai's first AI call of the day
//   intraday  every 5 minutes the new 5-minute bars fill the orders (stops, targets, entries, FAM's weekly close);
//             TAM every 15 minutes and FAM every hour (hold_pass_times) it is a trading pass too: the plan book is
//             read again, an ended or dropped plan is sold at once, new plans are bought, missing orders placed.
//             hold_ai: a call that ended makes a pass (HoldCore::ai_later)
//   close     the close + close_delay_min (16:40, 13:40 on an early close): the bars not read yet, or the daily bar
//             of a symbol without 5-minute bars; the DAY orders are cancelled, every position is marked at its close;
//             HoldModel::on_close retires and decides the next open's exits; the equity is journaled
// An order works from the real time of its pass: a pass that runs late never fills on a bar already gone by.
// A step's inputs (the plans, the bars, the settings) are appended to steps.jsonl BEFORE the step is applied, so
// the book can always be rebuilt by applying steps.jsonl again to a fresh book (the same code, the same answer).
// On start, book.json is used when it is readable and has applied every step; else the book (and journal.jsonl)
// is rebuilt from steps.jsonl. A step missed by a whole day (the manager was down) is not made up later.
//
// Files (<data>/cores/<name>/hold/): steps.jsonl, book.json, journal.jsonl, status.json
#ifndef OSA_HOLD_MANAGER_H
#define OSA_HOLD_MANAGER_H

#include <functional>
#include <map>
#include <memory>
#include <set>
#include <string>
#include <vector>

#include "core_host.h"
#include "hold_model.h"
#include "models.h"

namespace osa {

class HoldCore {
public:
  // src: where the plans and bars come from (not owned)
  HoldCore(std::string name, std::string folder, const CoreConfig &cfg, HoldSource *src);
  // load book.json, or rebuild it from steps.jsonl; notes say which
  void load(std::vector<std::string> &notes);
  void set_config(const CoreConfig &cfg) {
    bool prod = cfg_.production;   // the manager's flag (set_production), not a core.json key
    cfg_ = cfg;
    cfg_.production = prod;
  }
  // Whether this core is the production core (cores/registry.json, read every cycle): a production hold_ai core is
  // capped even in virtual (hold_capped, D55)
  void set_production(bool p) { cfg_.production = p; }
  void set_source(HoldSource *src) { src_ = src; }
  const CoreConfig &config() const { return cfg_; }
  // HALT (osa broker halt; the SipManager reads it every cycle): from `from` on, no new plan is adopted and no entry
  // or average-down buy is placed or filled; held shares keep their stops, targets and exits. A step at or after
  // `from` records it ("halt" in steps.jsonl, so a rebuild gives the same book); the evening step cancels a
  // symbol's working buys at its first 5-minute bar that ends after `from` (a daily bar: when `from` is before the
  // close). 0 = no HALT. Follow-up of the outside review 2026-12-15.
  void set_halt(Ts from, std::string why) {
    halt_from_ = from;
    halt_why_ = std::move(why);
  }

  // The steps of a day, each at most once (now = the step's own time: the record and the orders use it)
  bool open_done(const cal::Date &d) const { return book_.state().last_open == cal::iso(d); }
  bool start_done(const cal::Date &d) const { return book_.state().last_start == cal::iso(d) || open_done(d); }
  bool close_done(const cal::Date &d) const { return book_.state().last_close == cal::iso(d); }
  // cycle_now (A223): the manager cycle's own time (0 = now). A hold_ai core on a model that can start a call
  // without waiting (live, A165 / A157) starts its one AI call of the day at `now` and returns; each later
  // cycle only polls it, and the step is made at the first cycle after the call ends, at `now` (the same record
  // and book as the blocking form given the same reply). So the manager's loop, and every rules core in it, never
  // waits on the AI.
  void open_step(const cal::Date &d, Ts now, std::vector<std::string> &notes, Ts cycle_now = 0);
  void start_step(const cal::Date &d, std::vector<std::string> &notes);
  // The 5-minute bars not given to the book yet and, with `trade`, a trading pass. Without it a record is made only when
  // there is a new bar: once every symbol has the bar that just ended, or kBarWait seconds after its end
  bool intraday_step(const cal::Date &d, Ts now, bool trade, std::vector<std::string> &notes);
  static constexpr Ts kBarWait = 90;
  // A468: the AI's later calls of the day (ai_call_times). Started, then polled by the next cycles; true: one has ended and
  // its decision goes into the trading pass made now (after the close: its cost only)
  bool ai_later(const cal::Date &d, Ts now, std::vector<std::string> &notes);
  std::vector<Ts> ai_call_times(const cal::Date &d) const;   // today's: the AI's own choice, else the planned ones
  int ai_calls_left(const cal::Date &d) const;               // the day has as many calls as planned times, no more
  // A223: a hold_ai call or review still running (polled by open_step / ai_poll, never waited on)
  bool ai_running() const { return ai_wait_.active || review_wait_; }
  // A223: the evening review started by close_step: polled each cycle (the manager calls this every cycle)
  void ai_poll(Ts now, std::vector<std::string> &notes);
  // A490: the owner asked for the last day's review again (review_again_path; `osa ai memory review CORE`)
  void ai_review_again(Ts now, std::vector<std::string> &notes);
  // false: no bar for the day yet (waits, unless force)
  bool close_step(const cal::Date &d, Ts now, bool force, std::vector<std::string> &notes);
  // the core has anything to look after (a disabled core with nothing held makes no step)
  bool active() const { return cfg_.enabled || !book_.state().positions.empty(); }

  // Apply one step record to the book (the live steps and the rebuild both come here)
  void apply(const J &rec);
  // A manual order request (manual_order/1, cpp/src/cores/manual_orders.h): recorded in steps.jsonl (with what the
  // core allowed then: hold.manual_buys, the model, the run mode, so a rebuild answers the same), applied, the result
  // returned. buy (a ticket the next morning step adopts: tam_rules / fam_rules with hold.manual_buys, virtual only)
  // / sell (the whole position, sold at the next open) / cancel (a ticket or a plan still waiting) / flatten.
  J manual(const J &request, Ts now);
  // Rebuild book.json and journal.jsonl from steps.jsonl
  bool rebuild(std::string *why = nullptr);

  const HoldBook &book() const { return book_; }
  std::string folder() const { return folder_; }
  // the symbols of the last evening step that had neither a daily nor a 5-minute bar, and its day
  const std::vector<std::string> &no_bar() const { return no_bar_; }
  const std::string &no_bar_day() const { return no_bar_day_; }
  J status(Ts now) const;

  // hold_ai (CHANGELOG A32): where its prompts and its memory are (prod_data "" = no memory), and for tests a model of
  // its own (not owned; else the core.json ai block's backend: live, recorded or stub)
  // osa_data (A469): where the market table's inputs are ("" = no table)
  void set_ai_env(std::string prod_data, std::string prompt_dir, std::string osa_data = "") {
    osa_data_ = std::move(osa_data);
    prod_data_ = std::move(prod_data);
    prompt_dir_ = std::move(prompt_dir);
  }
  void set_ai_model(AiModel *m) { ai_ext_ = m; }
  AiMemory *ai_memory() const { return mem_.get(); }

  // trade_memory (CHANGELOG A12, docs/hold_plans.md "Trade memory"): a tam_rules / fam_rules core with its memory
  // block enabled looks up each plan it adopts in the shared store (closed holds of EARLIER days only) and logs the
  // verdict to hold/decisions.jsonl; SHADOW ONLY, no order is changed. Each closed hold that bought shares is recorded
  // after the evening step. regime: the market regime of a day (nullptr: "unknown"). m nullptr: off.
  void set_trade_memory(TradeMemory *m, RegimeOfDay regime) {
    tmem_ = m;
    regime_ = std::move(regime);
  }

private:
  void save();
  void write_status(Ts now);
  // the splits of `day` or before it that concern this book; the plan book's plans take the new scale; before: a price
  // of each stock at the scale from before its split
  std::vector<Split> book_splits(const std::string &day, std::vector<HoldPlan> &all, std::map<std::string, Px> &before);
  // the price of a symbol at `now` into marks / from: the last 5-minute close, else the previous daily close
  void mark_symbol(const std::string &s, const cal::Date &d, Ts now, const std::vector<Split> &splits,
                   const std::map<std::string, Px> &before, J &marks, J &from);
  std::set<std::string> book_symbols() const;   // of every position and working order
  // the source's 5-minute bars within the core's day (hold.extended_hours)
  bool day_bars(const std::string &s, const cal::Date &d, Ts until, bool final_only, std::vector<Bar> &out);
  J new_bars(const cal::Date &d, Ts until);     // symbol -> its 5-minute bars the book has not had yet
  void add_fills(J &rec, Ts now, std::vector<std::string> &notes);   // the fill rules in force, into the record
  void add_halt(J &rec, Ts now) const;
  // the AI's decision for the morning step (A223: in two halves, so an AI CLI call is started, not waited on).
  // prepare: false = no call (r holds the result: skipped, stopped, error);
  // true = prompt, context and folder are ready. finish: the record of a finished call (r from prepare)
  bool ai_prepare(const cal::Date &d, Ts now, const std::vector<HoldPlan> &ideas, const J &marks, bool ideas_ok, J &r,
                  std::string &prompt, J &context, std::string &folder);
  J ai_finish(J r, const ModelReply &rep, const cal::Date &d, Ts now, std::vector<HoldPlan> &out);
  bool ai_call_ended(const cal::Date &d, Ts now, ModelReply &rep);   // the running call: polled, stopped at the close
  // A233: the last time of day d the morning call may start: the close less ai.timeout_sec (a call started later
  // could not run its full time before the close). At or after it no call starts: the step is "skipped", no cost.
  Ts ai_latest_start(const cal::Date &d) const;
  // the review's record (an ai_review step), from close_step or ai_poll
  void ai_review_done(const cal::Date &d, Ts now, const MemoryReviewResult &res, std::vector<std::string> &notes);
  AiModel *ai_model();
  void ai_memory_open();
  // after the evening step: its closed trades to its memory, then the daily review (recorded as an ai_review step)
  void ai_after_close(const cal::Date &d, Ts now, std::vector<std::string> &notes, bool again = false);
  double ai_cost_today(const cal::Date &d) const;
  // rec: the steps.jsonl record {"request", "allow": {"manual_buys", "model", "run_mode"}} (no "allow": no buys)
  J manual_apply(const J &rec, Ts now);
  J manual_buy(const J &request, const J &allow, Ts now, const std::function<J(const std::string &, const std::string &)> &out);
  J manual_levels(const J &request, Ts now, const std::function<J(const std::string &, const std::string &)> &out);   // A485
  bool trade_memory_on() const;
  // the shadow lookup of the plans adopted by the day's morning step (ids not in `before`)
  void memory_lookups(const cal::Date &d, Ts now, const std::set<std::string> &before);
  void memory_record(Ts now);   // closed holds -> the store (by record id: once each)
  J halt_record(Ts now) const;   // the step's "halt" (null: none at the step's time)
  std::string name_, folder_;
  CoreConfig cfg_;
  HoldSource *src_;
  Ts halt_from_ = 0;
  std::string halt_why_;
  HoldBook book_;
  std::string fallback_day_;            // the last evening step's day ...
  std::vector<std::string> fallback_;   // ... and its symbols on the daily rule (no 5-minute bars)
  // hold_ai
  std::vector<std::string> no_bar_;
  std::string no_bar_day_;
  std::string prod_data_, prompt_dir_, osa_data_;
  AiModel *ai_ext_ = nullptr;
  std::unique_ptr<AiModel> ai_own_;
  std::string ai_own_key_;              // the backend / model it was made for (a change makes a new one)
  std::unique_ptr<AiMemory> mem_;
  std::vector<std::unique_ptr<AiMemory>> shared_;
  std::string mem_key_;
  // A223: the morning call while it runs (its inputs as at its start: the marks the AI was shown)
  struct AiWait {
    bool active = false;
    std::string day;
    Ts started = 0;
    J rec, marks, from;
  };
  AiWait ai_wait_;
  std::string ai_started_day_;   // the day of the last ai_start in steps.jsonl (a call cut by a restart is not repeated)
  // the later calls (A468): when the last one was started or passed over, one cut by a restart, and what the next pass takes
  Ts ai_last_ = 0;
  std::string ai_lost_day_;
  // A488: the calls made on ai_used_day_, and the times the AI chose for the rest of ai_chosen_day_
  std::vector<Ts> ai_planned_times(const cal::Date &d) const;
  void ai_count_call(const std::string &day);
  void ai_choose_calls(const cal::Date &d, Ts now, const J &decision);
  std::string ai_used_day_, ai_chosen_day_;
  int ai_used_ = 0;
  std::vector<Ts> ai_chosen_;
  J ai_rec_;
  std::vector<HoldPlan> ai_new_;
  bool review_wait_ = false;
  MemoryReviewJob review_job_;
  std::string review_day_, review_started_;   // the day reviewed, and the day the review was started on
  // trade_memory
  TradeMemory *tmem_ = nullptr;
  RegimeOfDay regime_;
  std::string mem_day_;                       // the day of the counts below
  int mem_lookups_ = 0, mem_poor_ = 0, mem_recorded_ = 0;
};

// <prod_data>/cores/<core>/hold/review_again.json: taken by the manager's next cycle
std::string review_again_path(const std::string &prod_data, const std::string &core);
// The trading passes of a day after the morning step (the old OSA's: TAM 09:50 and every 15 minutes to 15:50, FAM 10:35 and
// every hour to 15:35, then 15:50), none in the last 10 minutes of an early close day
std::vector<Ts> hold_pass_times(const std::string &book, const cal::Date &d, bool extended = false);
// The core's day in minutes (ET): the regular session, or 04:00 to the end of the late one (hold.extended_hours, A488)
int hold_start_minute(const HoldSettings &h);
int hold_end_minute(const HoldSettings &h, const cal::Date &d);

// $OSA_PROD_DATA/var/hold/hold_symbols.json (D45)
// A210: suffix "_ai": the ai group's manager's file (hold_symbols_ai.json); the market feed reads both
std::string hold_symbols_path(const std::string &prod_data, const std::string &suffix = "");

struct HoldManagerOptions {
  std::string prod_data;     // $OSA_PROD_DATA
  std::string osa_data;   // $OSA_DATA (read-only)
  std::string repo;       // the repo (hold_ai's prompts: <repo>/osa_prod/cpp/prompts); "" = no prompt, no AI call
};

class HoldManager {
public:
  HoldManager(CoreHost &host, HoldManagerOptions o) : host_(host), o_(std::move(o)) {}
  // One manager cycle at `now`. begin_host_cycle: read the core.json files first (false when the caller, the
  // SipManager, has just done it this cycle)
  std::vector<std::string> cycle(Ts now, bool begin_host_cycle = true);
  const std::map<std::string, std::unique_ptr<HoldCore>> &cores() const { return cores_; }
  J status(Ts now) const;
  // HALT for every hold core from `from` (0 = none): HoldCore::set_halt. The SipManager sets it every cycle.
  void set_halt(Ts from, std::string why) {
    halt_from_ = from;
    halt_why_ = std::move(why);
  }
  // For tests: hand a core its source (else the core reads the old OSA's files under osa_data)
  void set_source(const std::string &core, HoldSource *src) { sources_[core] = src; }
  // For tests: a hold_ai core's AI model (a stub or recorded model; never a real call)
  void set_ai_model(const std::string &core, AiModel *m) { ai_models_[core] = m; }
  // trade_memory's shared store for the rules hold cores (nullptr: none); the SipManager hands its own store over.
  // regime: the market regime of a day (nullptr: market_regime on the old OSA's feed, kept in <prod_data>/regime)
  void set_trade_memory(TradeMemory *m, RegimeOfDay regime = nullptr) {
    tmem_ = m;
    regime_ = std::move(regime);
  }
  // A210: a group manager steps only the hold cores it owns (unset: every one) and writes its own symbols file
  // (hold_symbols_path(prod_data, suffix))
  void set_owner(CoreHost::Owner owner, std::string symbols_suffix) {
    owner_ = std::move(owner);
    suffix_ = std::move(symbols_suffix);
  }
  // a good tam_rules / fam_rules core has its memory block enabled (the store is needed)
  bool wants_trade_memory() const;
  // D45: every hold book's open-position and adopted-plan symbols ({"schema": "hold_symbols/1", "symbols": [...],
  // "cores": {core: [...]}}), written to hold_symbols_path() after each cycle when it changed. The market feed adds
  // them to its one 5-minute feed (docs/market_data.md); nothing fetches before the takeover.
  J hold_symbols() const;
  // A183: the hold cores whose step threw this cycle: core -> the error. One core's exception no longer stops the
  // cores after it (each is retried next cycle); the SipManager alerts each once a day.
  const std::map<std::string, std::string> &failed() const { return failed_; }
  // A436: core -> (the day, what its last evening step could not check: symbols it holds or works with no price bar)
  const std::map<std::string, std::pair<std::string, std::string>> &warnings() const { return warnings_; }

private:
  std::map<std::string, std::string> failed_;   // A183
  std::map<std::string, std::pair<std::string, std::string>> warnings_;
  void write_hold_symbols();
  std::string symbols_written_;
  CoreHost &host_;
  HoldManagerOptions o_;
  std::map<std::string, std::unique_ptr<HoldCore>> cores_;
  std::map<std::string, std::unique_ptr<HoldSource>> own_;
  std::map<std::string, HoldSource *> sources_;
  std::map<std::string, AiModel *> ai_models_;
  std::map<std::string, std::string> waiting_;   // core -> the day its evening step is waiting for bars (one note)
  TradeMemory *tmem_ = nullptr;
  RegimeOfDay regime_;
  Ts halt_from_ = 0;
  std::string halt_why_;
  CoreHost::Owner owner_;   // A210
  std::string suffix_;
  bool mine(const std::string &name, const CoreState &st) const { return !owner_ || owner_(name, st); }
};

}  // namespace osa

#endif
