// SPDX-License-Identifier: GPL-3.0-or-later
// simple_rules.h: model "simple_rules", the one small rule set every rules core can share. It trades the core's SIP
// plan rows through the same executor as sip_rules, with these rules (every threshold in the core.json "simple"
// block, see settings.h SimpleSettings):
//   entry:   reward/risk on target 1 >= min_reward_risk, buy >= min_price, the regular session only, no new long
//            after last_long_entry; longs only in long_regimes (the regime function, regime.h), or shadowed
//   brake:   max_losses_per_day losing round trips and the core is done for the day
//   manage:  the plan's stop placed at the broker and the size from it (about -1R when stopped), the stop to the
//            cost at +breakeven_r, half sold at +partial_r, the rest at the plan's last target capped at max_target_r
//   close:   flat at flatten_at (no carry); no exit trail (target 1 is always placed)
//   cross:   optional, at most max_cores_per_ticker simple cores in one ticker a day (a TickerBook the manager shares)
#ifndef OSA_SIMPLE_RULES_H
#define OSA_SIMPLE_RULES_H

#include <map>
#include <memory>
#include <mutex>
#include <set>
#include <string>

#include "models.h"
#include "regime.h"
#include "short_rules.h"

namespace osa {

// Which cores entered which ticker on a day (shared by the cores of one manager)
class TickerBook {
public:
  int others(const std::string &day, const std::string &symbol, const std::string &core) const;
  void add(const std::string &day, const std::string &symbol, const std::string &core);

private:
  mutable std::mutex mu_;
  std::map<std::string, std::set<std::string>> m_;   // day|symbol -> cores
};

class SimpleRulesStrategy : public SipRulesStrategy {
public:
  SimpleRulesStrategy(Regime regime, TradeMemory *memory = nullptr, TickerBook *book = nullptr)
      : SipRulesStrategy(memory), regime_(std::move(regime)), book_(book) {}
  std::string name() const override { return "simple_rules"; }
  J status() const override;
  const Regime &regime() const { return regime_; }

protected:
  bool shape(StrategyContext &ctx, const PlanRow &row, EntryPlan &p, std::string &why) override;
  void placed(StrategyContext &ctx, const PlanRow &row, const EntryPlan &p) override;
  std::string regime_tag() const override { return regime_name(regime_.label); }

private:
  Regime regime_;
  TickerBook *book_;
  std::set<std::string> regime_noted_;
  int shadow_would_refuse_ = 0, regime_refused_ = 0;
};

// The same rules mirrored for a short list core (simple_rules with plan_side short): R = stop - entry, reward/risk
// on cover target 1, half covered at -partial_r R, the rest at the plan's lowest target capped at -max_target_r R;
// shorts only in short_regimes. (The break-even, the brake, the time rules and the flatten are the shared settings.)
class SimpleShortStrategy : public ShortRulesStrategy {
public:
  SimpleShortStrategy(Regime regime, TickerBook *book = nullptr, std::map<std::string, DailyStats> daily = {})
      : regime_(std::move(regime)), book_(book), daily_(std::move(daily)) {}
  std::string name() const override { return "simple_rules"; }
  J status() const override;

protected:
  bool shape(StrategyContext &ctx, const PlanRow &row, EntryPlan &p, std::string &why) override;
  void placed(StrategyContext &ctx, const PlanRow &row, const EntryPlan &p) override;

private:
  bool own_levels(StrategyContext &ctx, const PlanRow &row, EntryPlan &p, std::string &why);
  Regime regime_;
  TickerBook *book_;
  std::map<std::string, DailyStats> daily_;
  std::set<std::string> regime_noted_;
  int shadow_would_refuse_ = 0, regime_refused_ = 0;
};

}  // namespace osa

#endif
