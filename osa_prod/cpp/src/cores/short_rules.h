// SPDX-License-Identifier: GPL-3.0-or-later
// short_rules.h: the short side of the SIP rules model. A sip_rules core with plan_side "short" (the short_bias
// core) trades the old OSA's short day trade list (sip_daytrade_short_top10*.csv) as fixed rules: each short row is an
// EntryPlan with side Short for the shared Executor (a short sale limit at Short_Entry, a cover stop at Stop_Cover,
// cover targets at Cover_Target_1 / _2), through the same Session and risk gate as the long cores.
// Ported from the old OSA's short trader (cpp/osa_trader/short_trader.h): a row with a Short_Score under
// short_min_score is not traded (an unknown score is not a refusal reason); a ticker gets one short entry a day and
// keeps the levels it was placed with (a later row with new levels does not move a working entry); an entry the
// gate refuses for a reason that can pass (the window, a slot, the cash, the price over the stop) waits and is
// offered again each minute.
// trade_memory (CHANGELOG A12; docs/memory_store.md): with the shared store and the core's memory block enabled, the
// first offer of a ticker each day looks up the short round trips of earlier days that match it on memory.keys
// (short records only) and logs the verdict to decisions.jsonl; SHADOW ONLY: the entry is never skipped or resized.
// Each closed short round trip is recorded (side "short").
#ifndef OSA_SHORT_RULES_H
#define OSA_SHORT_RULES_H

#include <map>
#include <set>
#include <string>

#include "executor.h"
#include "plan_list.h"
#include "trade_memory.h"

namespace osa {

class ShortRulesStrategy : public Strategy {
public:
  // memory: the shared trade_memory store (nullptr: no lookups, no records)
  explicit ShortRulesStrategy(TradeMemory *memory = nullptr) : mem_(memory) {}
  std::string name() const override { return "sip_rules"; }
  ~ShortRulesStrategy() override = default;
  Executor *executor() override { return &ex_; }
  void on_plan(StrategyContext &ctx, const PlanRow &row) override;
  void on_list(StrategyContext &ctx, const std::vector<PlanRow> &list) override;   // A258 (plan_list.h)
  void on_bar(StrategyContext &ctx, const std::string &symbol, const Bar &bar) override { ex_.on_bar(ctx, symbol, bar); }
  void on_fill(StrategyContext &ctx, const Fill &f) override;
  void on_minute(StrategyContext &ctx) override;
  void on_day_end(StrategyContext &ctx) override { record_closed(ctx); }
  J status() const override;
  void on_disable(StrategyContext &ctx) override {
    pending_.clear();
    list_.rows.clear();
    ex_.cancel_all_entries(ctx, "core disabled");
  }

protected:
  // A model built on these rules reshapes or refuses a short plan before it is offered (false: refused, why says so)
  virtual bool shape(StrategyContext &, const PlanRow &, EntryPlan &, std::string &) { return true; }
  virtual void placed(StrategyContext &, const PlanRow &, const EntryPlan &) {}

private:
  void try_row(StrategyContext &ctx, const PlanRow &row);
  void note(StrategyContext &ctx, const std::string &symbol, const std::string &result, const std::string &why);
  void memory_shadow(StrategyContext &ctx, const PlanRow &row);   // the lookup, logged only
  void record_closed(StrategyContext &ctx);                       // new short round trips -> the store
  TradeMemory *mem_;
  struct Entered {
    TradeRecord q;
    double risk = 0;   // dollars per share (stop - entry)
    Qty sold = 0;      // shares sold short
  };
  std::map<std::string, Entered> entered_;
  std::set<std::string> looked_up_;   // symbols looked up today
  size_t closed_seen_ = 0;
  int lookups_ = 0, poor_ = 0, recorded_ = 0;
  Executor ex_;
  std::map<std::string, PlanRow> pending_;          // the latest row per symbol not yet placed
  PlanListState list_;                              // A258: the newest plan list (plan_list.h)
  std::map<std::string, std::string> last_note_;    // the last decision logged per symbol (no repeats)
};

}  // namespace osa

#endif
