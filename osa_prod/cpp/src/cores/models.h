// SPDX-License-Identifier: GPL-3.0-or-later
// models.h: the core models. A core = a Strategy built from its core.json:
//   SipRulesStrategy  model "sip_rules": the SIP day trade plan rows as fixed rules (open_momentum, private_rules, public)
//   AiTraderStrategy  model "ai_trader": an AiModel decides trade_plan/1 entries (ai_trader); the same executor and
//                     risk gate apply them
// Both hand EntryPlans to the shared Executor; neither places an order any other way.
#ifndef OSA_MODELS_H
#define OSA_MODELS_H

#include <sys/types.h>

#include <chrono>
#include <functional>
#include <map>
#include <memory>
#include <set>
#include <string>
#include <vector>

#include "ai_memory.h"
#include "executor.h"
#include "regime.h"
#include "tech_checks.h"
#include "plan_list.h"
#include "trade_memory.h"

namespace osa {

class SipRulesStrategy : public Strategy {
public:
  // memory: the shared trade_memory store (nullptr: no lookups, no records; replays of recorded days)
  // daily: each symbol's levels before the day (regime.h; the previous close for big_day_gain_pct; empty: not known)
  explicit SipRulesStrategy(TradeMemory *memory = nullptr, std::map<std::string, DailyStats> daily = {})
      : mem_(memory), daily_(std::move(daily)) {}
  std::string name() const override { return "sip_rules"; }
  bool wants_daily(const std::string &symbol) const override { return !daily_.count(symbol); }   // A277
  void add_daily(const std::string &symbol, const DailyStats &d) override { daily_.emplace(symbol, d); }
  bool wants_tech(const std::string &symbol) const override { return !tech_.count(symbol); }
  void add_tech(const std::string &symbol, const J &bars) override { tech_.emplace(symbol, tech::history_from_json(bars)); }
  bool wants_adv20(const std::string &symbol) const override {
    auto d = daily_.find(symbol);
    return !adv20_store_.count(symbol) && (d == daily_.end() || !(d->second.adv20 > 0));
  }
  void add_adv20(const std::string &symbol, double v) override { adv20_store_.emplace(symbol, v); }
  // A493 (max_positions_per_theme): a stock's theme ("fund", or its sector; "": not known, never counted)
  void set_themes(std::function<std::string(const std::string &)> f) { theme_ = std::move(f); }
  void on_plan(StrategyContext &ctx, const PlanRow &row) override;
  void on_list(StrategyContext &ctx, const std::vector<PlanRow> &list) override;   // A258
  void on_bar(StrategyContext &ctx, const std::string &symbol, const Bar &bar) override { ex_.on_bar(ctx, symbol, bar); }
  void on_fill(StrategyContext &ctx, const Fill &f) override;
  void on_minute(StrategyContext &ctx) override;
  void on_disable(StrategyContext &ctx) override {
    pending_.clear();
    list_.rows.clear();
    ex_.cancel_all_entries(ctx, "core disabled");
  }
  void on_day_end(StrategyContext &ctx) override { record_closed(ctx); }
  J status() const override;
  Executor *executor() override { return &ex_; }

protected:
  // A model built on these rules reshapes or refuses a plan row before the memory lookup (false: refused, why says so)
  virtual bool shape(StrategyContext &, const PlanRow &, EntryPlan &, std::string &) { return true; }
  virtual void placed(StrategyContext &, const PlanRow &, const EntryPlan &) {}   // the entry was placed
  virtual std::string regime_tag() const { return day_regime(); }   // the regime recorded with the trade ("": unknown)

private:
  void try_row(StrategyContext &ctx, const PlanRow &row);
  // trade_memory: the lookup before an entry (once per symbol and day); false = enforce skips the entry
  bool memory_check(StrategyContext &ctx, const PlanRow &row, EntryPlan &p);
  void record_closed(StrategyContext &ctx);   // new round trips -> the store
  TradeMemory *mem_;
  struct Entered {
    TradeRecord q;
    double risk = 0;   // dollars per share (buy - stop)
    Qty bought = 0;
  };
  std::map<std::string, Entered> entered_;
  std::map<std::string, std::pair<bool, std::string>> memo_;   // symbol -> (enforced skip, verdict) today
  size_t closed_seen_ = 0;
  int lookups_ = 0, poor_ = 0, applied_ = 0, recorded_ = 0;
  void note(StrategyContext &ctx, const std::string &symbol, const std::string &result, const std::string &why);
  Executor ex_;
  std::map<std::string, PlanRow> pending_;          // the latest row per symbol not yet placed
  PlanListState list_;                              // A258: the newest plan list (plan_list.h)
  // the ported the old OSA core switches (cpp/src/cores/switches.h): "" = go on; else the row waits (why)
  std::string switches(StrategyContext &ctx, const PlanRow &row, EntryPlan &p, std::string &applied);
  void cancel_halted(StrategyContext &ctx);                              // A493: halt_cancel
  std::string room_reason(StrategyContext &ctx, const std::string &symbol);   // A493: the weak market and theme limits
  std::function<std::string(const std::string &)> theme_;
  std::map<std::string, DailyStats> daily_;
  std::map<std::string, double> adv20_store_;   // adv20 from the hourly bar store (wants_adv20)
  std::map<std::string, tech::History> tech_;   // the technical checks' bars before the day (tech_checks.h)
  std::set<std::string> confirmed_;                 // entries placed at confirmation levels (kept, not re-leveled)
  std::map<std::string, std::string> last_note_;    // the last decision logged per symbol (no repeats)
};

// ---- AI models (modeled on ooa_prod cpp/src/agents/ai_model.h) ----
struct ModelReply {
  bool ok = false;
  bool fresh = false;      // a new decision (false: nothing new since the last call)
  J decision;              // trade_plan/1
  double cost_usd = 0;
  bool cost_estimated = false;   // cost_usd is an estimate (a timed-out AI CLI call: ai.timeout_cost_usd, A143)
  std::string error;
  bool limited = false;    // the agent's login is rate limited / overloaded (ai_limits.h): the call was skipped or refused
};

class AiModel {
public:
  virtual ~AiModel() = default;
  // context: what the model decides from; folder: the run's folder (the context and decision files go there)
  virtual ModelReply decide(const std::string &prompt, const J &context, const std::string &folder, Ts now) = 0;
  // The daily memory review (docs/ai_cores.md "Memory"): the model may edit only notes.md and setups.json in
  // `staging` (the code checks and saves them). ok = the run finished; cost_usd counts against the daily cost cap.
  // A model without a review (recorded replays) answers not ok, at no cost.
  virtual ModelReply review(const std::string &prompt, const J &context, const std::string &staging, Ts now);
  virtual bool can_review() const { return false; }
  // A165: an asynchronous decision, so the manager's one loop never waits on a model. start(): true = a call is
  // now running (poll it on later minutes); false = it finished at once (r holds the reply: an error, a gated call,
  // or a model with no async call, which answers here through decide()). poll(): true once finished (r = the
  // reply), never blocks. abandon(): stop a running call (day end, the strategy replaced); no reply follows.
  virtual bool can_start() const { return false; }
  virtual bool start(const std::string &prompt, const J &context, const std::string &folder, Ts now, ModelReply &r) {
    r = decide(prompt, context, folder, now);
    return false;
  }
  virtual bool poll(Ts now, ModelReply &r) {
    (void)now;
    (void)r;
    return true;
  }
  virtual void abandon() {}
  // A181: the daily review without waiting, as start() / poll(): start_review() true = running (poll_review() on
  // later minutes until true); false = finished at once (r = the reply; a model with no async review answers here
  // through review()). abandon() also stops a running review.
  virtual bool start_review(const std::string &prompt, const J &context, const std::string &staging, Ts now, ModelReply &r) {
    r = review(prompt, context, staging, now);
    return false;
  }
  virtual bool poll_review(Ts now, ModelReply &r) {
    (void)now;
    (void)r;
    return true;
  }
  // Folders the model may also read (the core's memory folder and the memory folders shared with it)
  virtual void set_read_paths(std::vector<std::string> paths) { read_paths_ = std::move(paths); }
  const std::vector<std::string> &read_paths() const { return read_paths_; }

protected:
  std::vector<std::string> read_paths_;
};

// A fixed answer (tests). set_review: what its review writes to the staging folder (notes; setups "" = leave the
// staged setups.json as it is) and what the review costs
class StubModel : public AiModel {
public:
  explicit StubModel(J decision) : d_(std::move(decision)) {}
  ModelReply decide(const std::string &, const J &, const std::string &, Ts) override;
  ModelReply review(const std::string &prompt, const J &context, const std::string &staging, Ts now) override;
  bool can_review() const override { return rv_set_; }
  void set_review(std::string notes, std::string setups_text, double cost_usd = 0) {
    rv_notes_ = std::move(notes);
    rv_setups_ = std::move(setups_text);
    rv_cost_ = cost_usd;
    rv_set_ = true;
  }
  int reviews = 0;
  J last_review_context;

private:
  J d_;
  bool given_ = false;
  bool rv_set_ = false;
  std::string rv_notes_, rv_setups_;
  double rv_cost_ = 0;
};

// Recorded decisions in time order (replays of a recorded day: the decision written at or before now)
class RecordedModel : public AiModel {
public:
  explicit RecordedModel(std::vector<RecordedDecision> d) : d_(std::move(d)) {}
  ModelReply decide(const std::string &, const J &, const std::string &, Ts now) override;

private:
  std::vector<RecordedDecision> d_;
  size_t next_ = 0;
};

// The AI command-line tool (the program named by OSA_AI_CLI), run as a child with a time limit (never a shell);
// the decision is the file the context names.
// `blocked` (the manager hands ai_halt_gate, api_live.h): while it answers a reason no CLI is started and no file is
// written (A87: no AI call under HALT, as the api backend)
class CliModel : public AiModel {
public:
  // timeout_cost_usd: what a timed-out call counts toward the daily cost cap (its real cost is never reported, A143)
  CliModel(std::string model, int timeout_sec, std::function<std::string()> blocked = nullptr, double timeout_cost_usd = 0.5)
      : model_(std::move(model)), timeout_(timeout_sec), blocked_(std::move(blocked)), timeout_cost_(timeout_cost_usd) {}
  ~CliModel() override { abandon(); }
  CliModel(const CliModel &) = delete;
  CliModel &operator=(const CliModel &) = delete;
  ModelReply decide(const std::string &prompt, const J &context, const std::string &folder, Ts now) override;
  ModelReply review(const std::string &prompt, const J &context, const std::string &staging, Ts now) override;
  bool can_review() const override { return true; }
  // A165: the decision call without waiting (the manager's ai_trader cores use these; decide() is start + wait)
  bool can_start() const override { return true; }
  bool start(const std::string &prompt, const J &context, const std::string &folder, Ts now, ModelReply &r) override;
  bool poll(Ts now, ModelReply &r) override;
  bool start_review(const std::string &prompt, const J &context, const std::string &staging, Ts now, ModelReply &r) override;
  bool poll_review(Ts now, ModelReply &r) override;
  void abandon() override;
  bool running() const { return child_.pid > 0; }
  // A157: seconds between SIGTERM and SIGKILL of a timed-out call (a test sets it short)
  void set_kill_grace_sec(int s) { kill_grace_sec_ = s; }

private:
  // One AI CLI child: started by spawn(), advanced by step() without blocking
  struct Child {
    pid_t pid = -1;
    std::chrono::steady_clock::time_point until, kill_at;
    bool termed = false;
    std::string out_file, dec_file;   // dec_file "" = a review (no decision file to read)
  };
  // the AI CLI (-p) with Read on `read` folders and Edit / Write on the `write` files only; the reply JSON to out_file
  bool spawn(const std::string &full_prompt, const std::string &cwd, const std::vector<std::string> &read,
             const std::vector<std::string> &write, const std::string &out_file, ModelReply &r);
  // true once the child ended (r: cost, exit error, "timed out"); never blocks
  bool step(ModelReply &r);
  // spawn + step until done (the blocking form: the review and hold_ai)
  bool run(const std::string &full_prompt, const std::string &cwd, const std::vector<std::string> &read,
           const std::vector<std::string> &write, const std::string &out_file, ModelReply &r);
  // the decision file after a finished decide call
  void read_decision(ModelReply &r) const;
  bool gated(ModelReply &r) const;   // true (with r.error) while blocked_ answers a reason
  std::string model_;
  int timeout_;
  std::function<std::string()> blocked_;
  double timeout_cost_;
  int kill_grace_sec_ = 5;
  Child child_;
};

struct ApiDeps;
// The model of an ai_trader core's ai.backend. `api`: an ApiModel (api_model.h) with `api` as its transport, key and
// kill switch; without them (replays, tests, and this public build: no vendor transport is shipped) it makes no call
// and reads no key. `blocked`: the live (CLI) backend's kill switch gate (CliModel)
std::unique_ptr<AiModel> make_model(const CoreConfig &cfg, const std::vector<RecordedDecision> &recorded,
                                    const ApiDeps *api = nullptr, std::function<std::string()> blocked = nullptr);

// The largest numbers a trade_plan/1 entry may give (A141): a price (buy, stop, target) in dollars, shares, dollars
// kPlanMaxPrice is an overflow bound, not a price rule: kPlanMaxShares x kPlanMaxPrice in 1/10000 dollar (1e18)
// stays under int64
constexpr double kPlanMaxPrice = 1e7;
constexpr double kPlanMaxShares = 1e7;
constexpr double kPlanMaxDollars = 1e9;

// The plan check (D18 keeps it in virtual): "" when `d` is a well-formed trade_plan/1, else the first reason.
// Required: an object, "schema": "trade_plan/1". Optional (null = left out): "entries" (a list of objects, each with a
// "ticker" of 1-10 capital letters, digits, "." or "-"; "buy" a number > 0 unless "entry" is "marketable"; "stop",
// "target", "shares", "dollars" numbers >= 0 and at most kPlanMaxPrice / kPlanMaxShares / kPlanMaxDollars; "side" long|short; "entry" limit|marketable; "setup" and "reason"
// text), "cancel" and "exit" (lists of tickers), "cancel_all" (true / false), "side" (long|short|both). Other keys are allowed (notes for the
// log). A plan that fails is rejected whole and logged with the reason; nothing of it is applied.
std::string validate_trade_plan(const J &d);

// The daily memory review (docs/ai_cores.md "Memory"), one place for every AI core (ai_trader and hold_ai). A day
// already in the review log is not run again (already = true, its logged cost returned). Otherwise the review is
// logged with its result: skipped (no review model, the cost cap, nothing new), error, refused, unchanged or saved
// (version = the new version). cost_usd counts against the core's daily AI cost cap.
struct MemoryReviewInput {
  std::string core, day;
  Ts now = 0;
  double realized_today = 0;
  int proposals = 0;          // entries / plans the AI proposed today
  double cost_today = 0;      // the day's AI cost before the review
  std::string day_folder;     // the core's day folder (decisions.jsonl, journal.jsonl) for the day's context (A29); "" = none
  J decisions = J::array(), refused = J::array(), fills = J::array();   // A490: the day of a core without a day folder (hold_ai)
  bool again = false;         // A490: a second review of a day reviewed before
  J holding = J::array();     // A281 (H19): what the core still holds at the review: [{symbol, side, qty, avg}]
};
struct MemoryReviewResult {
  bool already = false;
  std::string result, why, version;
  double cost_usd = 0;
};
MemoryReviewResult run_memory_review(AiModel &model, AiMemory &mem, const std::vector<std::unique_ptr<AiMemory>> &shared,
                                     const std::string &prompt, const AiSettings &ai, const MemoryReviewInput &in);
// A181: the same review in two halves, so the manager's loop never waits on it. begin: true = the model's review is
// running (poll the model's poll_review() on later minutes, then end_memory_review() with its reply); false = done
// at once (job.out holds the result: already, skipped, error, ...). run_memory_review = begin + wait + end.
struct MemoryReviewJob {
  J rec;
  std::string day;
  Ts now = 0;
  MemoryReviewResult out;
  bool done = false;
};
bool begin_memory_review(AiModel &model, AiMemory &mem, const std::vector<std::unique_ptr<AiMemory>> &shared,
                         const std::string &prompt, const AiSettings &ai, const MemoryReviewInput &in, MemoryReviewJob &job);
MemoryReviewResult end_memory_review(AiMemory &mem, MemoryReviewJob &job, const ModelReply &r);

// A476: the whole market for a day AI core, as for the hold AI (A469): files it may read, and its own list of stocks.
// Given by the manager on a live day only; a replay has neither.
struct AiMarket {
  std::string folder;                                                       // the table's folder (the AI may read it)
  std::function<J()> table;                                                 // the context's "market_table"
  std::function<bool(Ts t, const J &picks, const std::string &why)> screen;   // keeps a list the AI made at t
  // A472: the learning database's tables (the folder it may read, the context's "learning") and the settings it suggests
  std::string learning_folder;
  std::function<J()> learning;
  std::function<bool(Ts t, const J &list)> suggest;
};

class AiTraderStrategy : public Strategy {
public:
  AiTraderStrategy(std::unique_ptr<AiModel> model, std::string prompt, std::string folder)
      : model_(std::move(model)), prompt_(std::move(prompt)), folder_(std::move(folder)) {}
  std::string name() const override { return "ai_trader"; }
  void on_plan(StrategyContext &, const PlanRow &row) override { candidates_[row.symbol] = row; }
  void on_news_wake(StrategyContext &, const std::string &detail) override { wake_ = detail; }   // A250b
  // A258: the candidates shown to the model are the list's (a row that left it is no longer one; a symbol with a
  // working entry stays, so "cancel all" still reaches it); each takes the list's newest row
  void on_list(StrategyContext &ctx, const std::vector<PlanRow> &list) override;
  void on_bar(StrategyContext &ctx, const std::string &symbol, const Bar &bar) override { ex_.on_bar(ctx, symbol, bar); }
  void on_fill(StrategyContext &ctx, const Fill &f) override;
  void on_minute(StrategyContext &ctx) override;
  void on_disable(StrategyContext &ctx) override { ex_.cancel_all_entries(ctx, "core disabled"); }
  void on_day_end(StrategyContext &ctx) override;
  J status() const override;
  double cost_today() const { return cost_; }
  Executor *executor() override { return &ex_; }
  // D47: a position held overnight in virtual keeps its levels and its trade record's entry facts
  J carry_info(const std::string &symbol) override;
  bool on_carry_in(StrategyContext &ctx, const Carry &c) override;
  void on_carried_exit(StrategyContext &ctx, const Carry &c) override { take_carried_record(ctx, c); }
  // Apply one trade_plan/1 decision (public for tests)
  void apply(StrategyContext &ctx, const J &decision);
  // What the model decides from (public for tests)
  J context(StrategyContext &ctx) const;

  // The core's own memory (docs/ai_cores.md "Memory"): read in each decision's context, its closed trades recorded,
  // reviewed once a day at ai.review_at with review_prompt. shared: other AI cores' memories this core may read
  // (ai.memory_share_from; opened read-only). Without it (replays) none of this happens.
  void set_memory(std::unique_ptr<AiMemory> own, std::vector<std::unique_ptr<AiMemory>> shared, std::string review_prompt);
  AiMemory *memory() const { return mem_.get(); }
  void set_market(AiMarket m);   // A476
  // The daily review now (public for tests; on_minute runs it at ai.review_at)
  void review(StrategyContext &ctx);

  bool waiting() const { return pending_ || reviewing_; }   // A165/A181: a model call or the review is running (this core waits; no other core does)

private:
  void give_read_paths();
  AiMarket market_;
  void record_closed(StrategyContext &ctx);
  void take_reply(StrategyContext &ctx, const ModelReply &r);   // record, count and apply one model reply
  void review_done(StrategyContext &ctx, const MemoryReviewResult &r);   // A181: count and log a finished review
  bool reviewing_ = false;   // A181: the day's review is running (started, polled each minute)
  MemoryReviewJob review_job_;
  std::unique_ptr<AiModel> model_;
  bool pending_ = false;     // A165: a started model call not yet answered
  Ts pending_since_ = 0;
  std::string prompt_, folder_;
  Executor ex_;
  std::map<std::string, PlanRow> candidates_;
  Ts last_run_ = 0;
  std::string wake_;         // A250b: a strong news item not yet decided on (the next decision is its)
  double cost_ = 0;
  bool cap_noted_ = false;   // the cost cap stop logged once a day
  // memory
  std::unique_ptr<AiMemory> mem_;
  std::vector<std::unique_ptr<AiMemory>> shared_;
  std::string review_prompt_;
  bool reviewed_ = false;
  int proposals_ = 0;        // entries the AI proposed today
  struct Entered {
    TradeRecord q;
    double risk = 0;         // dollars per share (buy - stop); 0: no stop
    Qty bought = 0;
  };
  std::map<std::string, Entered> entered_;
  void take_carried_record(StrategyContext &ctx, const Carry &c);   // the entry facts kept in the carry's plan
  size_t closed_seen_ = 0;
  int recorded_ = 0;
  std::string last_review_;   // the result of today's review (status)
};

}  // namespace osa

#endif
