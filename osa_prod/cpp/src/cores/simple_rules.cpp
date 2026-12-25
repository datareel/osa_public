// SPDX-License-Identifier: GPL-3.0-or-later
#include "simple_rules.h"

#include <algorithm>
#include <cmath>

namespace osa {

int TickerBook::others(const std::string &day, const std::string &symbol, const std::string &core) const {
  std::lock_guard<std::mutex> l(mu_);
  auto it = m_.find(day + "|" + symbol);
  if(it == m_.end()) return 0;
  return static_cast<int>(it->second.size()) - (it->second.count(core) ? 1 : 0);
}

void TickerBook::add(const std::string &day, const std::string &symbol, const std::string &core) {
  std::lock_guard<std::mutex> l(mu_);
  m_[day + "|" + symbol].insert(core);
}

static std::string fmt2(double x) {
  char b[32];
  snprintf(b, sizeof b, "%.2f", x);
  return b;
}

bool SimpleRulesStrategy::shape(StrategyContext &ctx, const PlanRow &row, EntryPlan &p, std::string &why) {
  const SimpleSettings &s = ctx.config().simple;
  Px risk = p.buy - p.stop;
  if(p.buy <= 0 || p.stop <= 0 || risk <= 0) {
    why = "simple: no risk (the stop is not under the buy)";
    return false;
  }
  if(p.t1 <= p.buy) {
    why = "simple: no target 1 over the buy";
    return false;
  }
  double rr = static_cast<double>(p.t1 - p.buy) / static_cast<double>(risk);
  if(rr + 1e-9 < s.min_reward_risk) {
    why = "simple: reward/risk " + fmt2(rr) + " under min_reward_risk " + fmt2(s.min_reward_risk);
    return false;
  }
  if(s.min_price > 0 && dollars(p.buy) + 1e-9 < s.min_price) {
    why = "simple: buy under min_price " + fmt2(s.min_price);
    return false;
  }
  // the regime filter (longs)
  std::string rg = regime_name(regime_.label);
  bool allowed = std::find(s.long_regimes.begin(), s.long_regimes.end(), rg) != s.long_regimes.end();
  bool shadow = s.regime_mode == RegimeMode::Shadow;
  if(!regime_noted_.count(row.symbol)) {
    regime_noted_.insert(row.symbol);
    ctx.decide(J{{"type", "regime"}, {"symbol", row.symbol}, {"model", name()}, {"side", "long"}, {"regime", rg},
                 {"mode", shadow ? "shadow" : "enforce"}, {"filter", allowed ? "allow" : "refuse"}, {"why", regime_.why}});
    if(!allowed) (shadow ? shadow_would_refuse_ : regime_refused_)++;
  }
  if(!allowed && !shadow) {
    why = "simple: regime " + rg + " (longs open only in the long_regimes)";
    return false;
  }
  if(book_ && s.max_cores_per_ticker > 0) {
    int n = book_->others(cal::iso(ctx.day_date()), row.symbol, ctx.config().name);
    if(n >= s.max_cores_per_ticker) {
      why = "simple: " + std::to_string(n) + " other core(s) entered this ticker today (max_cores_per_ticker)";
      return false;
    }
  }
  // the exits: half at partial_r, the rest at the plan's last target capped at max_target_r
  Px last = std::max(p.t1, p.t2);
  Px cap = p.buy + static_cast<Px>(std::llround(s.max_target_r * static_cast<double>(risk)));
  Px fin = tick_round(std::min(last, cap));
  Px half = tick_round(p.buy + static_cast<Px>(std::llround(s.partial_r * static_cast<double>(risk))));
  if(fin > half) {
    p.t1 = half;
    p.t2 = fin;
  } else {
    p.t1 = fin;
    p.t2 = 0;
  }
  p.source = "simple_rules";
  return true;
}

void SimpleRulesStrategy::placed(StrategyContext &ctx, const PlanRow &row, const EntryPlan &) {
  if(book_) book_->add(cal::iso(ctx.day_date()), row.symbol, ctx.config().name);
}

J SimpleRulesStrategy::status() const {
  J j = SipRulesStrategy::status();
  if(!j.is_object()) j = J::object();
  j["regime"] = J{{"regime", regime_name(regime_.label)}, {"asof", regime_.asof}, {"why", regime_.why},
                  {"shadow_would_refuse", shadow_would_refuse_}, {"refused", regime_refused_}};
  return j;
}

bool SimpleShortStrategy::own_levels(StrategyContext &ctx, const PlanRow &row, EntryPlan &p, std::string &why) {
  const SimpleSettings &s = ctx.config().simple;
  auto it = daily_.find(row.symbol);
  if(it == daily_.end() || it->second.atr <= 0) {
    why = "simple: own levels: no ATR(14) for " + row.symbol;
    return false;
  }
  const DailyStats &d = it->second;
  Px e = p.buy;
  Px stop = e + static_cast<Px>(std::llround(px(s.stop_atr_mult * d.atr)));
  Px hi = 0;
  if(s.stop_over_day_high) {
    for(const Bar &b : ctx.market().bars(row.symbol)) hi = std::max(hi, b.h);
    if(hi > 0) stop = std::max(stop, hi + static_cast<Px>(std::llround(px(s.stop_high_buffer_atr * d.atr))));
  }
  if(s.short_min_stop_pct > 0) stop = std::max(stop, e + static_cast<Px>(std::llround(static_cast<double>(e) * s.short_min_stop_pct / 100.0)));
  stop = tick_round(stop);
  if(stop <= e) stop = e + tick_round(static_cast<Px>(std::llround(px(0.01))));
  Px risk = stop - e;
  Px need = e - static_cast<Px>(std::llround(s.min_reward_risk * static_cast<double>(risk)));
  Px tgt = 0;
  std::string from;
  std::vector<std::pair<Px, std::string>> sup = {{row.t1, "plan cover target 1"}, {row.t2, "plan cover target 2"},
                                                 {px(d.prior_low), "prior session low"}, {px(d.prior_close), "prior session close"}};
  for(const auto &c : sup)
    if(c.first > 0 && c.first <= need && c.first > tgt) {
      tgt = c.first;
      from = c.second;
    }
  if(tgt == 0) {
    tgt = e - static_cast<Px>(std::llround(px(s.target_atr_mult * d.atr)));
    from = "ATR";
  }
  Px cap = e - static_cast<Px>(std::llround(s.max_target_r * static_cast<double>(risk)));
  if(tgt < cap) {
    tgt = cap;
    from += " (capped at max_target_r)";
  }
  tgt = tick_round(tgt);
  if(tgt <= 0) {
    why = "simple: own levels: no target over 0";
    return false;
  }
  p.stop = stop;
  p.t1 = tgt;
  p.t2 = 0;
  ctx.decide(J{{"type", "levels"}, {"symbol", row.symbol}, {"model", name()}, {"side", "short"}, {"entry", e}, {"stop", stop},
               {"target", tgt}, {"target_from", from}, {"atr", d.atr}, {"day_high", hi}, {"plan_stop", row.stop},
               {"plan_target", row.t1}});
  return true;
}

bool SimpleShortStrategy::shape(StrategyContext &ctx, const PlanRow &row, EntryPlan &p, std::string &why) {
  const SimpleSettings &s = ctx.config().simple;
  if(s.short_levels == "own" && !own_levels(ctx, row, p, why)) return false;
  Px risk = p.stop - p.buy;   // the short entry is p.buy
  if(p.buy <= 0 || p.stop <= 0 || risk <= 0) {
    why = "simple: no risk (the cover stop is not over the short entry)";
    return false;
  }
  if(p.t1 <= 0 || p.t1 >= p.buy) {
    why = "simple: no cover target 1 under the short entry";
    return false;
  }
  double rr = static_cast<double>(p.buy - p.t1) / static_cast<double>(risk);
  if(rr + 1e-9 < s.min_reward_risk) {
    why = "simple: reward/risk " + fmt2(rr) + " under min_reward_risk " + fmt2(s.min_reward_risk);
    return false;
  }
  if(s.min_price > 0 && dollars(p.buy) + 1e-9 < s.min_price) {
    why = "simple: short entry under min_price " + fmt2(s.min_price);
    return false;
  }
  std::string rg = regime_name(regime_.label);
  bool allowed = std::find(s.short_regimes.begin(), s.short_regimes.end(), rg) != s.short_regimes.end();
  bool shadow = s.regime_mode == RegimeMode::Shadow;
  if(!regime_noted_.count(row.symbol)) {
    regime_noted_.insert(row.symbol);
    ctx.decide(J{{"type", "regime"}, {"symbol", row.symbol}, {"model", name()}, {"side", "short"}, {"regime", rg},
                 {"mode", shadow ? "shadow" : "enforce"}, {"filter", allowed ? "allow" : "refuse"}, {"why", regime_.why}});
    if(!allowed) (shadow ? shadow_would_refuse_ : regime_refused_)++;
  }
  if(!allowed && !shadow) {
    why = "simple: regime " + rg + " (shorts open only in the short_regimes)";
    return false;
  }
  if(book_ && s.max_cores_per_ticker > 0) {
    int n = book_->others(cal::iso(ctx.day_date()), row.symbol, ctx.config().name);
    if(n >= s.max_cores_per_ticker) {
      why = "simple: " + std::to_string(n) + " other core(s) entered this ticker today (max_cores_per_ticker)";
      return false;
    }
  }
  Px last = p.t2 > 0 ? std::min(p.t1, p.t2) : p.t1;
  Px cap = p.buy - static_cast<Px>(std::llround(s.max_target_r * static_cast<double>(risk)));
  Px fin = tick_round(std::max(last, cap));
  Px half = tick_round(p.buy - static_cast<Px>(std::llround(s.partial_r * static_cast<double>(risk))));
  if(fin < half) {
    p.t1 = half;
    p.t2 = fin;
  } else {
    p.t1 = fin;
    p.t2 = 0;
  }
  if(s.short_low_price > 0 && dollars(p.buy) < s.short_low_price) p.size *= s.short_low_price_size;
  p.source = "simple_rules";
  return true;
}

void SimpleShortStrategy::placed(StrategyContext &ctx, const PlanRow &row, const EntryPlan &) {
  if(book_) book_->add(cal::iso(ctx.day_date()), row.symbol, ctx.config().name);
}

J SimpleShortStrategy::status() const {
  return J{{"regime", J{{"regime", regime_name(regime_.label)}, {"asof", regime_.asof}, {"why", regime_.why},
                        {"shadow_would_refuse", shadow_would_refuse_}, {"refused", regime_refused_}}}};
}

}  // namespace osa
