// SPDX-License-Identifier: GPL-3.0-or-later
#include "short_rules.h"
#include "plan_list.h"
#include "switches.h"

#include <algorithm>
#include <cmath>

namespace osa {

void ShortRulesStrategy::note(StrategyContext &ctx, const std::string &symbol, const std::string &result, const std::string &why) {
  std::string key = result + ": " + why;
  if(last_note_[symbol] == key) return;
  last_note_[symbol] = key;
  ctx.decide(J{{"symbol", symbol}, {"model", name()}, {"side", "short"}, {"result", result}, {"why", why}});
}

void ShortRulesStrategy::try_row(StrategyContext &ctx, const PlanRow &row) {
  const TradeSettings &s = ctx.settings();
  if(row.side != Dir::Short) {
    note(ctx, row.symbol, "refused", "a long row (plan_side short trades the short list)");
    return;
  }
  // the old OSA's short trader: a ticker once placed keeps its first levels all day (no re-pricing of a working entry)
  if(ex_.known(row.symbol)) {
    pending_.erase(row.symbol);
    if(ex_.working(row.symbol)) note(ctx, row.symbol, "kept", "working: the levels it was placed with are kept");
    return;
  }
  if(std::isfinite(row.score) && row.score < s.short_min_score) {
    pending_.erase(row.symbol);
    note(ctx, row.symbol, "refused", "Short_Score under short_min_score");
    return;
  }
  EntryPlan p;
  p.symbol = row.symbol;
  p.side = Dir::Short;
  p.buy = row.buy;
  p.add = row.add;
  p.stop = row.stop;
  p.t1 = row.t1;
  p.t2 = row.t2;
  p.source = "sip_short_plan";
  std::string why, trap;
  apply_short_trap(s, ctx.market().bars(row.symbol), ctx.now(), p, trap);   // A493
  if(!shape(ctx, row, p, why)) {
    pending_.erase(row.symbol);
    note(ctx, row.symbol, "refused", why);
    return;
  }
  memory_shadow(ctx, row);
  OfferResult r = ex_.offer(ctx, p);
  if(r.status == Offer::Placed) placed(ctx, row, p);
  if(r.status == Offer::Placed && mem_ && !entered_.count(row.symbol)) {
    Entered e;
    e.q = entry_features(ctx.config().name, name(), row, ctx.now());
    e.q.side = "short";
    e.q.options_lean = ctx.options_lean(row.symbol).lean;
    e.risk = trap.empty() ? dollars(row.stop - row.buy) : dollars(p.stop - p.buy);
    entered_[row.symbol] = e;
  }
  if(r.status == Offer::Retry) {
    pending_[row.symbol] = row;
    note(ctx, row.symbol, "waiting", r.reason);
    return;
  }
  pending_.erase(row.symbol);
  note(ctx, row.symbol, r.status == Offer::Placed ? "placed" : "refused", r.reason + (trap.empty() ? "" : "; " + trap));
}

void ShortRulesStrategy::on_plan(StrategyContext &ctx, const PlanRow &row) {
  if(list_.on) {   // A258: the list decides: a listed symbol's row is refreshed (on_minute tries it this minute); a row
    auto it = list_.rows.find(row.symbol);   // whose symbol is not on the list in effect is not traded
    if(it != list_.rows.end()) it->second = row;
    return;
  }
  try_row(ctx, row);
}

void ShortRulesStrategy::memory_shadow(StrategyContext &ctx, const PlanRow &row) {
  const MemorySettings &m = ctx.config().memory;
  if(!mem_ || !m.enabled || !looked_up_.insert(row.symbol).second) return;
  TradeRecord q = entry_features(ctx.config().name, name(), row, ctx.now());
  q.side = "short";
  if(std::find(m.keys.begin(), m.keys.end(), "options_lean") != m.keys.end()) q.options_lean = ctx.options_lean(row.symbol).lean;
  MemoryStats st = mem_->lookup(q, m.keys, ctx.day_date(), m.lookback_days);
  MemoryVerdict v = memory_verdict(m, st);
  v.applied = false;   // shadow only on the short side (settings refuse enforce here)
  lookups_++;
  if(v.verdict == "poor") poor_++;
  J keys = J::object();
  for(const std::string &k : m.keys) keys[k] = q.key(k);
  ctx.decide(J{{"type", "memory"}, {"symbol", row.symbol}, {"model", name()}, {"side", "short"}, {"mode", "shadow"},
               {"keys", keys}, {"stats", st.to_json()}, {"verdict", v.verdict}, {"action", v.action}, {"applied", false},
               {"lookback_days", m.lookback_days}, {"min_samples", m.min_samples}});
}

void ShortRulesStrategy::on_fill(StrategyContext &ctx, const Fill &f) {
  ex_.on_fill(ctx, f);
  if(f.side == Side::Short) {
    auto it = entered_.find(f.symbol);
    if(it != entered_.end()) it->second.sold += f.qty;
  }
  record_closed(ctx);
}

void ShortRulesStrategy::record_closed(StrategyContext &ctx) {
  const std::vector<ClosedTrade> &cl = ctx.day().closed;
  for(; closed_seen_ < cl.size(); closed_seen_++) {
    const ClosedTrade &c = cl[closed_seen_];
    if(!mem_ || c.side != Dir::Short) continue;
    TradeRecord r;
    auto it = entered_.find(c.symbol);
    if(it != entered_.end()) r = it->second.q;
    else {
      r.core = ctx.config().name;
      r.model = name();
      r.symbol = c.symbol;
      r.setup = "unknown";
      r.entry_bucket = r.price_band = r.gap_bucket = r.rvol_bucket = r.news = "unknown";
    }
    r.side = "short";
    r.day = cal::iso(ctx.day_date());
    if((r.regime.empty() || r.regime == "unknown") && !day_regime().empty()) r.regime = day_regime();
    r.closed = c.closed;
    r.hold_min = r.entered ? static_cast<int>((c.closed - r.entered) / 60) : 0;
    r.pnl = dollars(c.pnl);
    if(it != entered_.end() && it->second.risk > 0 && it->second.sold > 0)
      r.r_mult = r.pnl / (it->second.risk * static_cast<double>(it->second.sold));
    r.source = "osa";
    if(mem_->add(r)) recorded_++;
    entered_.erase(c.symbol);
  }
}

J ShortRulesStrategy::status() const {
  if(!mem_) return J();
  return J{{"memory", J{{"lookups", lookups_}, {"poor", poor_}, {"applied", 0}, {"recorded", recorded_}, {"mode", "shadow"}}}};
}

void ShortRulesStrategy::on_list(StrategyContext &ctx, const std::vector<PlanRow> &list) {
  for(const std::string &sym : list_.take(list, pending_)) note(ctx, sym, "dropped", "left the plan list (A258)");
  pending_.clear();   // the list is the state now (plan_list.h PlanListState): on_minute tries every listed row
}

void ShortRulesStrategy::on_minute(StrategyContext &ctx) {
  record_closed(ctx);
  std::vector<PlanRow> rows;
  if(list_.on) rows = list_.listed();   // A258: every listed row, every minute (a passing refusal is tried again)
  else
    for(const auto &kv : pending_) rows.push_back(kv.second);
  for(const PlanRow &r : rows) try_row(ctx, r);
}

}  // namespace osa
