// SPDX-License-Identifier: GPL-3.0-or-later
#include "executor.h"

#include "audit.h"

#include <algorithm>
#include <cmath>
#include <cstdio>
#include <set>

namespace osa {

bool Ema5::add(const Bar &b) {
  cal::EtTime e = cal::to_et(b.t);
  long bucket = static_cast<long>(cal::days_from_civil(e.date)) * 288 + e.minute / 5;
  bool finished = false;
  if(bucket_ >= 0 && bucket != bucket_) {
    finish(cur_close_);
    finished = true;
  }
  bucket_ = bucket;
  cur_close_ = dollars(b.c);
  if(e.minute % 5 == 4) {
    finish(cur_close_);
    bucket_ = -1;
    finished = true;
  }
  return finished;
}

void Ema5::finish(double close) {
  last_close_ = close;
  ema_ = n_ == 0 ? close : ema_ + (close - ema_) * (2.0 / 10.0);
  n_++;
}

bool Executor::working(const std::string &s) const {
  auto it = t_.find(s);
  return it != t_.end() && it->second.st == State::Working;
}

bool Executor::holding(const std::string &s) const {
  auto it = t_.find(s);
  return it != t_.end() && it->second.st == State::Holding;
}

J Executor::carry_info(const std::string &s) const {
  auto it = t_.find(s);
  if(it == t_.end() || it->second.st != State::Holding || it->second.plan.side != Dir::Long) return J::object();
  const Track &t = it->second;
  return J{{"buy", t.plan.buy},   {"stop", t.stop_px},       {"t1", t.plan.t1},     {"t2", t.plan.t2},
           {"risk", t.risk},      {"high", t.high},          {"trail", t.trail},    {"breakeven", t.breakeven},
           {"own_risk", t.plan.own_risk}, {"source", t.plan.source}};
}

void Executor::adopt(StrategyContext &ctx, const std::string &s, const J &info) {
  if(ctx.held(s) <= 0) return;
  auto num = [&](const char *k) -> Px { return info.is_object() && info.contains(k) && info[k].is_number_integer() ? info[k].get<Px>() : 0; };
  Track t;
  t.st = State::Holding;
  t.plan.symbol = s;
  t.plan.buy = num("buy");
  t.plan.stop = num("stop");
  t.plan.t1 = num("t1");
  t.plan.t2 = num("t2");
  t.plan.own_risk = info.is_object() && info.value("own_risk", false);
  t.plan.source = info.is_object() ? info.value("source", std::string("carried")) : std::string("carried");
  t.stop_px = t.plan.stop;
  t.risk = num("risk");
  t.high = num("high");
  t.trail = info.is_object() && info.value("trail", false);
  t.breakeven = info.is_object() && info.value("breakeven", false);
  t.entry_t = info.is_object() && info.contains("entry_t") && info["entry_t"].is_number_integer() ? info["entry_t"].get<Ts>() : 0;
  t.placed = ctx.now();
  Track &k = t_[s] = t;
  place_exits(ctx, k);
}

void Executor::restore_done(const std::string &symbol, Dir side, Px buy, Px stop, bool expired, bool halted) {
  if(t_.count(symbol)) return;   // an adopted position (or a track already known) stands
  Track t;
  t.st = State::Done;
  t.plan.symbol = symbol;
  t.plan.side = side;
  t.plan.buy = buy;
  t.plan.stop = stop;
  t.expired = expired;
  t.halted = halted;
  t_[symbol] = t;
}

void Executor::adopt_short(StrategyContext &ctx, const std::string &s, const J &info) {
  if(ctx.held_short(s) <= 0) return;
  auto num = [&](const char *k) -> Px { return info.is_object() && info.contains(k) && info[k].is_number_integer() ? info[k].get<Px>() : 0; };
  Track t;
  t.st = State::Holding;
  t.plan.symbol = s;
  t.plan.side = Dir::Short;
  t.plan.buy = num("buy");
  t.plan.stop = num("stop");
  t.plan.t1 = num("t1");
  t.plan.t2 = num("t2");
  t.plan.source = info.is_object() ? info.value("source", std::string("pinned")) : std::string("pinned");
  t.stop_px = t.plan.stop;
  t.risk = num("risk");
  t.low = num("low");
  t.trail = info.is_object() && info.value("trail", false);
  t.breakeven = info.is_object() && info.value("breakeven", false);
  t.entry_t = info.is_object() && info.contains("entry_t") && info["entry_t"].is_number_integer() ? info["entry_t"].get<Ts>() : 0;
  t.placed = ctx.now();
  if(t.risk <= 0 && t.plan.stop > t.plan.buy) t.risk = t.plan.stop - t.plan.buy;
  Track &k = t_[s] = t;
  place_exits_short(ctx, k);
}

Qty price_qty_cap(const TradeSettings &s, Px buy) {
  double avg = dollars(buy), best_p = -1;
  Qty best_q = -1;
  for(const auto &t : s.price_qty_tiers)
    if(avg >= t.first && t.first > best_p) {
      best_p = t.first;
      best_q = static_cast<Qty>(t.second);
    }
  return best_q;
}

// A189: the symbol's last bar traded at or under a long entry's stop
static bool under_stop_bar(const StrategyContext &ctx, const std::string &symbol, Px stop) {
  const std::vector<Bar> &b = ctx.market().bars(symbol);
  return stop > 0 && !b.empty() && b.back().l > 0 && b.back().l <= stop;
}

static bool retryable(const std::string &why) {
  for(const char *w : {"outside the entry window", "max_open_positions", "over max_total_exposure", "not enough cash",
                       "short_max_positions", "the last price is at or over the stop", "the short sale limit is more than",
                       "the last price is at or under the stop", "the last bar's low is at or under the stop"})
    if(why.rfind(w, 0) == 0) return true;
  return false;
}

// a working entry placed in the pre-market, offered new levels in the regular session
bool Executor::opened_on_premarket_levels(const Track &t, Ts now) {
  return t.placed > 0 && cal::session_at(t.placed) == cal::Session::Pre && cal::session_at(now) == cal::Session::Regular;
}

// 12/23 RETO: an ATR off the price's scale gave short_bias a short at 7.80 with its stop at 107.82 and target 1 at
// 0.01: the stop never protects and the target never fills. A level farther than max_level_distance_pct from the
// entry is set at that distance (virtual is not real: the row still trades), journaled once a day per symbol
// (decision levels_clamped, the old and new levels) and alerted (levels_clamped:<core>:<day>:<symbol>)
bool Executor::clamp_levels(StrategyContext &ctx, EntryPlan &p, bool is_short) {
  double d = ctx.settings().max_level_distance_pct;
  if(d <= 0 || p.buy <= 0) return true;
  const Px dist = static_cast<Px>(std::llround(static_cast<double>(p.buy) * d / 100.0));
  const EntryPlan was = p;
  std::vector<std::string> what;
  const Px far_t = is_short ? p.buy - dist : p.buy + dist;
  if(!is_short) {
    if(p.buy - p.stop > dist) p.stop = tick_round(p.buy - dist), what.push_back("stop");
    if(p.t1 - p.buy > dist) p.t1 = tick_round(far_t), what.push_back("target 1");
    if(p.t2 - p.buy > dist) p.t2 = std::max(p.t1, tick_round(far_t));
  } else {
    if(p.stop - p.buy > dist) p.stop = tick_round(p.buy + dist), what.push_back("stop");
    if(p.buy - p.t1 > dist) p.t1 = tick_round(far_t), what.push_back("target 1");
    if(p.buy - p.t2 > dist) p.t2 = std::min(p.t1, tick_round(far_t));
  }
  if(what.empty()) return true;
  bool sane = p.stop > 0 && p.t1 > 0 && (is_short ? (p.stop > p.buy && p.t1 < p.buy) : (p.stop < p.buy && p.t1 > p.buy));
  if(clamp_noted_.insert(p.symbol).second) {
    std::string list;
    for(size_t i = 0; i < what.size(); i++) list += (i ? " and " : "") + what[i];
    ctx.decide(J{{"symbol", p.symbol}, {"action", sane ? "levels_clamped" : "levels_refused"}, {"side", is_short ? "short" : "long"},
                 {"limit_pct", d}, {"clamped", list},
                 {"old", J{{"buy", dollars(was.buy)}, {"stop", dollars(was.stop)}, {"t1", dollars(was.t1)}, {"t2", dollars(was.t2)}}},
                 {"new", J{{"buy", dollars(p.buy)}, {"stop", dollars(p.stop)}, {"t1", dollars(p.t1)}, {"t2", dollars(p.t2)}}}});
    char text[300];
    std::snprintf(text, sizeof text, "%s %s: %s more than %.0f%% from the entry %.2f (stop %.2f, target 1 %.2f) %s (stop %.2f, target 1 %.2f)",
                  p.symbol.c_str(), is_short ? "short" : "long", list.c_str(), d, dollars(was.buy), dollars(was.stop), dollars(was.t1),
                  sane ? "clamped to" : "refused, no sane level from", dollars(p.stop), dollars(p.t1));
    ctx.flag("levels_clamped:" + p.symbol, text);
  }
  return sane;
}

// The manual switches (docs/manual_switches.md: entry_types_off, max_target_r, max_loss_r) act on a rules core's own
// entries only: never on an AI core's (it makes its own rules, even when one is set), never on a manual order
static bool manual_switches_apply(const StrategyContext &ctx, const EntryPlan &p) {
  return !is_ai_model(ctx.config().model) && p.source != "manual";
}

// entry_types_off: "" or why the entry is refused (its entry rule takes no new entries)
static std::string entry_type_off(const StrategyContext &ctx, const EntryPlan &p) {
  const std::vector<std::string> &off = ctx.settings().entry_types_off;
  if(off.empty() || !manual_switches_apply(ctx, p)) return "";
  if(std::find(off.begin(), off.end(), p.source) == off.end()) return "";
  return "entry type " + p.source + " off (entry_types_off)";
}

// max_target_r: a target farther than max_target_r R from the entry (R: the stop distance as placed) is pulled in to
// that distance; true when one was (why says how)
static bool cap_targets(const StrategyContext &ctx, EntryPlan &p, bool is_short, std::string &why) {
  const double n = ctx.settings().max_target_r;
  if(!(n > 0) || !manual_switches_apply(ctx, p)) return false;
  const Px risk = is_short ? p.stop - p.buy : p.buy - p.stop;
  if(risk <= 0) return false;
  const Px dist = static_cast<Px>(std::llround(n * static_cast<double>(risk)));
  const Px cap = tick_round(is_short ? p.buy - dist : p.buy + dist);
  if(cap <= 0) return false;
  const Px was = p.t1;
  bool moved = false;
  if(!is_short) {
    if(p.t1 > cap) p.t1 = cap, moved = true;
    if(p.t2 > cap) p.t2 = cap, moved = true;
    if(p.t2 < p.t1) p.t2 = p.t1;
  } else {
    if(p.t1 < cap) p.t1 = cap, moved = true;
    if(p.t2 > 0 && p.t2 < cap) p.t2 = cap, moved = true;
    if(p.t2 > p.t1) p.t2 = p.t1;
  }
  if(!moved) return false;
  char text[160];
  std::snprintf(text, sizeof text, "max_target_r: target 1 %.4g -> %.4g (%g R)", dollars(was), dollars(p.t1), n);
  why = text;
  return true;
}

// max_loss_r: "" or why a held position is closed: its open loss at the bar's close is max_loss_r times its planned
// risk or more (a stop gapped through, or not working outside the regular session)
static std::string loss_cap_hit(const StrategyContext &ctx, const EntryPlan &plan, Px risk, Px avg, Px close, bool is_short) {
  const double n = ctx.settings().max_loss_r;
  if(!(n > 0) || risk <= 0 || avg <= 0 || close <= 0 || !manual_switches_apply(ctx, plan)) return "";
  const double loss = static_cast<double>(is_short ? close - avg : avg - close);
  if(loss + 1e-9 < n * static_cast<double>(risk)) return "";
  char text[160];
  std::snprintf(text, sizeof text, "max_loss_r: the open loss %.2f R at %.4g is %g R or more", loss / static_cast<double>(risk),
                dollars(close), n);
  return text;
}

OfferResult Executor::offer(StrategyContext &ctx, const EntryPlan &in) {
  // A485: held by the owner: before anything of a working entry is touched; it waits, so a resume lets it go
  if(std::string why = ctx.owner().holds(in.symbol, ctx.now()); !why.empty()) return {Offer::Retry, why};
  // entry_types_off (a manual switch): refused before anything is touched (a working entry keeps working)
  if(std::string why = entry_type_off(ctx, in); !why.empty()) return {Offer::Refused, why};
  if(in.side == Dir::Short) return offer_short(ctx, in);
  const TradeSettings &s = ctx.settings();
  EntryPlan p = in;
  bool own = p.own_risk && gate_mode(ctx.config()) == GateMode::AiVirtualFree;   // D18: the AI's own risk (virtual)
  if(own) return offer_own(ctx, p);
  // one entry per position (D20): never a second entry into a position already held (no adding, no scaling in,
  // no averaging down), whatever opened it
  if(ctx.held(p.symbol) > 0 || ctx.held_short(p.symbol) > 0)
    return {Offer::Refused, "one entry per position: " + p.symbol + " is already held (no add, no averaging down)"};
  auto it = t_.find(p.symbol);
  if(it != t_.end() && reenter_ok(ctx, it->second, p.symbol)) {
    t_.erase(it);   // A285: the expired entry bought nothing: a new entry may be placed
    it = t_.end();
  }
  if(it != t_.end()) {
    Track &t = it->second;
    if(t.st != State::Working) return {Offer::Refused, "already entered today"};
    if(t.plan.buy == p.buy && t.plan.stop == p.stop && t.plan.t1 == p.t1 && t.plan.t2 == p.t2) return {Offer::Refused, "working"};
    // A258 (H1): new levels for a working entry keep the working order, its levels and its placed time (the old OSA's
    // rules trader never re-priced a working buy: trader_enter_main.inc skips a ticker traded today; its entry_levels
    // stay). Before, the order was cancelled and placed again at each new list, which reset the 15/30 minute entry
    // limits and chased the price up (12/21-12/22: 54-94 cancels a core a day, SMX placed 21 times).
    // One exception: an entry placed in the pre-market keeps working into the open on its pre-market levels; the
    // list's first regular-session levels replace it once (its new order is placed in the session, so never again)
    if(!opened_on_premarket_levels(t, ctx.now()))
      return {Offer::Refused, "working (keeps its levels and placed time; the list's new levels are not chased)"};
    cancel_ids(ctx, t.entries, "new levels at the open: the pre-market entry is cancelled for them");
    ctx.decide(J{{"symbol", p.symbol}, {"action", "premarket_entry_replaced"}, {"old_buy", t.plan.buy}, {"buy", p.buy}});
    t_.erase(it);
  }
  if(s.no_reentry_after_stop && ctx.day().lost.count(p.symbol)) return {Offer::Refused, "no_reentry_after_stop"};
  if(ctx.day().entered.count(p.symbol)) return {Offer::Refused, "already entered today"};
  if(p.buy <= 0 || p.stop <= 0) return {Offer::Refused, "no buy or stop"};
  if(p.stop >= p.buy) return {Offer::Refused, "the stop is not under the buy"};
  if(p.t1 <= p.buy) return {Offer::Refused, "target 1 is not over the buy"};
  if(p.t2 < p.t1) p.t2 = p.t1;
  if(!clamp_levels(ctx, p, false)) return {Offer::Refused, "levels far from the entry and none can be derived"};
  // the stop at least min_stop_pct under the buy (a wider stop is kept)
  if(s.min_stop_pct > 0) {
    Px floor_dist = static_cast<Px>(std::llround(p.buy * s.min_stop_pct / 100.0));
    if(p.buy - p.stop < floor_dist) p.stop = tick_round(p.buy - floor_dist);
  }
  // a stop rounded to the tick may meet the buy (a tiny min_stop_pct distance): no trade with no risk (and no / 0)
  if(p.stop >= p.buy || p.t1 <= p.buy) return {Offer::Refused, "the stop or target 1 rounds onto the buy"};
  // max_target_r (a manual switch): the targets pulled in before reward / risk is checked, so the check sees them
  std::string capped;
  if(cap_targets(ctx, p, false, capped) && p.t1 <= p.buy) return {Offer::Refused, "target 1 rounds onto the buy (max_target_r)"};
  double stop_pct = 100.0 * (p.buy - p.stop) / static_cast<double>(p.buy);
  if(s.max_stop_pct > 0 && stop_pct > s.max_stop_pct + 1e-9) return {Offer::Refused, "the stop is farther than max_stop_pct"};
  double rr = static_cast<double>(p.t1 - p.buy) / static_cast<double>(p.buy - p.stop);
  if(s.min_entry_reward_risk > 0 && rr + 1e-9 < s.min_entry_reward_risk) return {Offer::Refused, "reward/risk under min_entry_reward_risk"};
  // missed: the price already reached target 1
  Px last = ctx.last(p.symbol);
  // max_limit_drift_pct (the old OSA cpp/osa_trader/risk.h:188-199, check_entry): no buy limit more than this % over the
  // last price; the old OSA refused it that cycle and read the row again the next, so it waits here (CHANGELOG A55)
  if(s.max_limit_drift_pct > 0 && last > 0 &&
     static_cast<double>(p.buy) > static_cast<double>(last) * (1 + s.max_limit_drift_pct / 100.0))
    return {Offer::Retry, "the buy limit is more than max_limit_drift_pct over the last price"};
  // A163: no long entry while the last price is at or under its stop (it would fill under the stop and be stopped
  // out at once: ABSI, LIDR, EEIQ, KOD 12/15-12/16); it waits, as the short side does
  if(last > 0 && last <= p.stop) return {Offer::Retry, "the last price is at or under the stop"};
  // A189: nor while the last bar's low is at or under it (12/21 WIMI: last 2.30 over the 2.23 stop, but the bar's
  // low was 2.21: filled the next bar and stopped the bar after); it waits for a bar that stays over the stop
  if(under_stop_bar(ctx, p.symbol, p.stop)) return {Offer::Retry, "the last bar's low is at or under the stop"};
  if(last > 0 && last >= p.t1) {
    if(s.missed_entry == MissedEntry::Refuse) return {Offer::Refused, "missed: the price is at target 1"};
    if(s.missed_entry == MissedEntry::Half) p.size *= 0.5;
  }
  Px risk = p.buy - p.stop;
  Qty by_risk = static_cast<Qty>(static_cast<double>(px(s.max_risk_per_trade)) * p.size / (risk + p.gap_risk));
  Qty by_cost = static_cast<Qty>(static_cast<double>(px(s.max_position_dollars)) * p.size / p.buy);
  // what the cash left can pay for (cash less the working entry buys): a buy larger than the cash would only wait
  Money spendable = ctx.day().cash;
  for(const Order *w : ctx.open_orders()) {
    if(w->in.purpose != Purpose::Entry) continue;
    if(w->in.side == Side::Buy) spendable -= w->in.limit * w->in.qty;
    else if(w->in.side == Side::Short) spendable -= short_reserve(w->in.limit * w->in.qty, s.short_margin_pct);   // a working short's margin
  }
  Qty by_cash = spendable > 0 ? static_cast<Qty>(spendable / p.buy) : 0;
  Qty qty = std::min({by_risk, by_cost, by_cash, static_cast<Qty>(s.max_shares)});
  // price_qty_tiers (the old OSA cpp/osa_trader/planner.h:254-283, share_limit): the most shares at this buy price, the
  // tier with the highest PRICE at or under the buy (CHANGELOG A55)
  Qty tier = price_qty_cap(s, p.buy);
  if(tier >= 0) qty = std::min(qty, tier);
  if(p.shares > 0) qty = std::min(qty, p.shares);
  if(qty <= 0 && by_cash <= 0) return {Offer::Retry, "not enough cash"};
  if(qty <= 0) return {Offer::Refused, "sized to 0 shares"};
  qty = ctx.owner().sized(p.symbol, qty);   // A485
  // max_order_pct_adv (the old OSA's liquidity_reason): refused, as the old OSA did, not cut to the limit
  if(p.max_adv_qty > 0 && qty > p.max_adv_qty)
    return {Offer::Refused, "liquidity: " + std::to_string(qty) + " shares over " + p.adv_cap};
  std::vector<std::pair<Px, Qty>> legs = {{p.buy, qty}};   // one entry per position (D20): the plan's add price is not used
  Track t;
  t.plan = p;
  t.risk = risk;
  t.placed = ctx.now();
  int n = 0;
  for(size_t i = 0; i < legs.size(); i++) {
    OrderIntent o;
    o.symbol = p.symbol;
    o.side = Side::Buy;
    o.type = OrderType::Limit;
    o.limit = legs[i].first;
    o.qty = legs[i].second;
    o.purpose = Purpose::Entry;
    o.tag = "b" + std::to_string(i + 1);
    o.risk_stop = p.stop;
    SubmitResult r = ctx.submit(o);
    if(!r.ok) {
      if(n == 0) return {retryable(r.reason) ? Offer::Retry : Offer::Refused, r.reason};
      break;
    }
    t.entries.push_back(r.id);
    n++;
  }
  t_[p.symbol] = t;
  std::string placed = n == 1 ? "placed" : "placed in " + std::to_string(n) + " legs";
  return {Offer::Placed, capped.empty() ? placed : placed + "; " + capped};
}

// An AI plan in virtual (D18): the levels must make sense as a long (a stop under the buy, a target over it, either
// may be left out); everything else is the AI's choice. The size is the plan's own (refused when the cash left cannot
// pay it) or, with none, the core's default size capped by the cash. A ticker may be entered again once its earlier
// position is closed; one position per ticker at a time.
OfferResult Executor::offer_own(StrategyContext &ctx, EntryPlan p) {
  const TradeSettings &s = ctx.settings();
  p.ttl_min = 0;   // C8: no entry time limit in virtual (entry_ttl_min, ai.entry_ttl_min and the hard limit are off);
                   // the entry works until it fills, the AI cancels it or the day ends. Paper / live keep the limit.
  auto it = t_.find(p.symbol);
  if(it != t_.end()) {
    Track &t = it->second;
    if(t.st == State::Holding || ctx.held(p.symbol) > 0) return {Offer::Refused, "held: one position per ticker (exit it first)"};
    if(t.st == State::Working) {
      if(t.plan.buy == p.buy && t.plan.stop == p.stop && t.plan.t1 == p.t1 && t.plan.t2 == p.t2 && t.plan.shares == p.shares)
        return {Offer::Refused, "working"};
      cancel_ids(ctx, t.entries, "new levels");
    }
    t_.erase(it);   // a working entry with new levels, or a closed / cancelled one: the new plan replaces it
  }
  if(ctx.held(p.symbol) > 0) return {Offer::Refused, "held: one position per ticker (exit it first)"};
  if(p.buy <= 0) return {Offer::Refused, "no buy price"};
  if(p.stop > 0 && p.stop >= p.buy) return {Offer::Refused, "the stop is not under the buy"};
  if(p.t1 > 0 && p.t1 <= p.buy) return {Offer::Refused, "the target is not over the buy"};
  if(p.t1 <= 0) p.t2 = 0;
  else if(p.t2 < p.t1) p.t2 = p.t1;
  // A163: as offer(): not while the last price is at or under the plan's stop
  if(Px last = ctx.last(p.symbol); p.stop > 0 && last > 0 && last <= p.stop) return {Offer::Retry, "the last price is at or under the stop"};
  Money spendable = ctx.day().cash;
  for(const Order *w : ctx.open_orders()) {
    if(w->in.purpose != Purpose::Entry) continue;
    if(w->in.side == Side::Buy) spendable -= w->in.limit * w->in.qty;
    else if(w->in.side == Side::Short) spendable -= short_reserve(w->in.limit * w->in.qty, s.short_margin_pct);
  }
  Qty by_cash = spendable > 0 ? static_cast<Qty>(spendable / p.buy) : 0;
  Qty qty = 0;
  if(p.shares > 0) {
    if(p.shares > by_cash)
      return {Offer::Refused, "not enough cash: " + std::to_string(p.shares) + " shares need " + J(dollars(p.buy * p.shares)).dump() +
                                  ", the cash left is " + J(dollars(std::max<Money>(spendable, 0))).dump()};
    qty = p.shares;
  } else {
    // no size in the plan: the core's default size (not a ceiling), capped by the cash
    Qty by_cost = static_cast<Qty>(static_cast<double>(px(s.max_position_dollars)) / p.buy);
    qty = std::min(by_cost, by_cash);
    if(p.stop > 0) qty = std::min(qty, static_cast<Qty>(static_cast<double>(px(s.max_risk_per_trade)) / (p.buy - p.stop)));
    if(qty <= 0 && by_cash <= 0) return {Offer::Refused, "not enough cash"};
    if(qty <= 0) return {Offer::Refused, "sized to 0 shares"};
  }
  qty = ctx.owner().sized(p.symbol, qty);   // A485
  Track t;
  t.plan = p;
  t.risk = p.stop > 0 ? p.buy - p.stop : 0;
  t.placed = ctx.now();
  OrderIntent o;
  o.symbol = p.symbol;
  o.side = Side::Buy;
  o.type = OrderType::Limit;
  o.limit = p.buy;
  o.qty = qty;
  o.purpose = Purpose::Entry;
  o.tag = "b1";
  o.risk_stop = p.stop;
  SubmitResult r = ctx.submit(o);
  if(!r.ok) return {Offer::Refused, r.reason};
  t.entries.push_back(r.id);
  t_[p.symbol] = t;
  return {Offer::Placed, "placed"};
}

bool Executor::exit_position(StrategyContext &ctx, const std::string &symbol, const std::string &why) {
  auto it = t_.find(symbol);
  if(ctx.held(symbol) <= 0 && ctx.held_short(symbol) > 0) {   // a short (an AI core with allow_short): cover it
    if(it != t_.end()) {
      exit_all_short(ctx, symbol, it->second, why);
      it->second.st = State::Done;
      return true;
    }
    OrderIntent o;
    o.symbol = symbol;
    o.side = Side::Cover;
    o.type = OrderType::Market;
    o.qty = ctx.held_short(symbol);
    o.purpose = Purpose::Exit;
    o.tag = "x";
    ctx.submit(o);
    ctx.decide(J{{"symbol", symbol}, {"action", "exit"}, {"why", why}});
    return true;
  }
  if(ctx.held(symbol) <= 0) return false;
  if(it != t_.end()) {
    exit_all(ctx, symbol, it->second, why);
    it->second.st = State::Done;
    return true;
  }
  OrderIntent o;
  o.symbol = symbol;
  o.side = Side::Sell;
  o.type = OrderType::Market;
  o.qty = ctx.held(symbol);
  o.purpose = Purpose::Exit;
  o.tag = "x";
  ctx.submit(o);
  ctx.decide(J{{"symbol", symbol}, {"action", "exit"}, {"why", why}});
  return true;
}

void Executor::cancel_ids(StrategyContext &ctx, std::vector<std::uint64_t> &ids, const std::string &why) {
  for(std::uint64_t id : ids) ctx.cancel(id, why);
  ids.clear();
}

void Executor::cancel_entry(StrategyContext &ctx, const std::string &symbol, const std::string &why) {
  auto it = t_.find(symbol);
  if(it == t_.end() || it->second.st != State::Working) return;
  cancel_ids(ctx, it->second.entries, why);
  it->second.st = State::Done;
}

void Executor::cancel_halted(StrategyContext &ctx, const std::string &symbol, const std::string &why) {
  auto it = t_.find(symbol);
  if(it == t_.end() || it->second.plan.side == Dir::Short) return;
  Track &t = it->second;
  if(t.st == State::Working) {
    cancel_entry(ctx, symbol, why);
    t.halted = true;
  } else {   // bought in part: the rest is taken back, the shares keep their exits
    std::vector<std::uint64_t> rest = t.parts;
    if(rest.empty()) return;
    for(std::uint64_t id : rest) {
      ctx.cancel(id, why);
      const Order *o = ctx.order(id);
      if(!o || !o->open) entry_filled(ctx, t, id);
    }
  }
  ctx.decide(J{{"symbol", symbol}, {"action", "entry_halted"}, {"why", why}});
}

void Executor::cancel_all_entries(StrategyContext &ctx, const std::string &why) {
  for(auto &kv : t_)
    if(kv.second.st == State::Working) {
      cancel_ids(ctx, kv.second.entries, why);
      kv.second.st = State::Done;
    } else if(kv.second.st == State::Holding) {
      cancel_ids(ctx, kv.second.entries, why);   // an add leg not yet bought; the bought shares keep their exits
    }
}

void Executor::place_exits(StrategyContext &ctx, Track &t) {
  const TradeSettings &s = ctx.settings();
  const std::string &sym = t.plan.symbol;
  for(std::uint64_t id : t.targets) ctx.cancel(id, "resize");
  t.targets.clear();
  t.watched.clear();
  if(t.stop_id) ctx.cancel(t.stop_id, "resize");
  t.stop_id = 0;
  Qty held = ctx.held(sym);
  if(held <= 0) return;
  if(t.stop_px == 0) t.stop_px = t.plan.stop;
  if(t.stop_px > 0) {   // an AI plan in virtual may have no stop (D18): none is placed
    OrderIntent st;
    st.symbol = sym;
    st.side = Side::Sell;
    st.type = OrderType::Stop;
    st.stop = t.stop_px;
    st.qty = held;
    st.purpose = Purpose::Stop;
    st.tag = "sl";
    if(!place_stop(ctx, t, st, false, "protective stop") && t.st == State::Done) return;   // closed: no target
  }
  if(t.trail || t.plan.t1 <= 0) return;   // the trail took the targets off; or the plan has no target
  double rr = t.risk > 0 ? static_cast<double>(t.plan.t1 - t.plan.buy) / static_cast<double>(t.risk) : 0;
  std::vector<std::pair<Px, Qty>> tg;
  if(t.risk > 0 && rr + 1e-9 >= s.split_min_reward_risk && held >= 2 && t.plan.t2 > t.plan.t1) tg = {{t.plan.t1, held / 2}, {t.plan.t2, held - held / 2}};
  else tg = {{t.plan.t1, held}};
  for(size_t i = 0; i < tg.size(); i++) {
    OrderIntent o;
    o.symbol = sym;
    o.side = Side::Sell;
    o.type = OrderType::Limit;
    o.limit = tg[i].first;
    o.qty = tg[i].second;
    o.purpose = Purpose::Target;
    o.tag = "t" + std::to_string(i + 1);
    SubmitResult tr = ctx.submit(o);
    if(tr.ok) t.targets.push_back(tr.id);
    else {   // A460: a broker may hold the shares for the stop and refuse a second order: the target is watched here
      t.watched.push_back(tg[i]);
      ctx.decide(J{{"symbol", sym}, {"action", "target_watched"}, {"target", tg[i].first}, {"qty", tg[i].second}, {"reason", tr.reason}});
    }
  }
}

bool Executor::place_stop(StrategyContext &ctx, Track &t, const OrderIntent &st, bool moved, const std::string &why) {
  bool ai = ctx.config().model == ModelType::AiTrader;
  SubmitResult r = ctx.submit(st);
  if(r.ok) {
    t.stop_id = r.id;
    t.stop_retry = false;
    audit::stop(ctx.config().name, ai, moved, r.id, st.symbol, side_name(st.side), st.stop, st.qty, why, ctx.now());
    return true;
  }
  Qty working = 0;   // another stop of the position still at work (the old one, its cancel pending at the broker)
  for(const Order *w : ctx.open_orders(st.symbol))
    if(w->in.side == st.side && w->in.type == OrderType::Stop) working += w->in.qty;
  if(working > 0) {
    if(!t.stop_retry)
      ctx.decide(J{{"symbol", st.symbol}, {"action", "stop_retry"}, {"reason", r.reason}, {"working", working}, {"held", st.qty}});
    t.stop_retry = true;
    return false;
  }
  t.stop_retry = false;
  // The close is a market order in the Session's books in every session (the LiveGuard and the flatten read it as
  // "selling"). Outside the regular session no broker takes a market order: the PROD venue sends it as the
  // extended-hours exit limit and re-prices it on the ladder (prod_venue.cpp, ext_exit.h); the virtual broker fills
  // it at the next bar's open, its model of a marketable exit outside the session (broker.h). Follow-up 2026-12-15.
  bool ext = cal::session_at(ctx.now()) != cal::Session::Regular;
  std::string how = ext ? "closed with the extended-hours exit limit (re-priced on its ladder)" : "closed at the market";
  audit::stop_failed(ctx.config().name, ai, st.symbol, side_name(st.side), st.stop, st.qty, r.reason, ctx.now(), how);
  ctx.decide(J{{"symbol", st.symbol}, {"action", "stop_failed"}, {"reason", r.reason}, {"stop", st.stop}, {"qty", st.qty},
               {"close", ext ? "ext_limit" : "market"}});
  std::string w = "no protective stop could be placed (" + r.reason + "): " + how;
  if(st.side == Side::Cover) exit_all_short(ctx, st.symbol, t, w);
  else exit_all(ctx, st.symbol, t, w);
  t.st = State::Done;
  return false;
}

void Executor::retry_stop(StrategyContext &ctx, Track &t) {
  bool is_short = t.plan.side == Dir::Short;
  Qty held = is_short ? ctx.held_short(t.plan.symbol) : ctx.held(t.plan.symbol);
  if(held <= 0) return;
  OrderIntent st;
  st.symbol = t.plan.symbol;
  st.side = is_short ? Side::Cover : Side::Sell;
  st.type = OrderType::Stop;
  st.stop = t.stop_px;
  st.qty = held;
  st.purpose = Purpose::Stop;
  st.tag = "sl";
  place_stop(ctx, t, st, true, "protective stop placed again (the old one's cancel was pending)");
}

void Executor::move_stop(StrategyContext &ctx, Track &t, Px to, const std::string &why) {
  if(to <= t.stop_px) return;   // a stop is never lowered
  t.stop_px = to;
  if(t.stop_id) ctx.cancel(t.stop_id, why);
  t.stop_id = 0;
  Qty held = ctx.held(t.plan.symbol);
  if(held <= 0) return;
  OrderIntent st;
  st.symbol = t.plan.symbol;
  st.side = Side::Sell;
  st.type = OrderType::Stop;
  st.stop = to;
  st.qty = held;
  st.purpose = Purpose::Stop;
  st.tag = "sl";
  place_stop(ctx, t, st, true, why);
  ctx.decide(J{{"symbol", t.plan.symbol}, {"action", "stop_moved"}, {"to", to}, {"why", why}});
}

void Executor::exit_all(StrategyContext &ctx, const std::string &symbol, Track &t, const std::string &why) {
  cancel_ids(ctx, t.entries, why);
  cancel_ids(ctx, t.targets, why);
  if(t.stop_id) ctx.cancel(t.stop_id, why);
  t.stop_id = 0;
  Qty held = ctx.held(symbol);
  if(held > 0) {
    OrderIntent o;
    o.symbol = symbol;
    o.side = Side::Sell;
    o.type = OrderType::Market;
    o.qty = held;
    o.purpose = Purpose::Exit;
    o.tag = "x";
    ctx.submit(o);
  }
  ctx.decide(J{{"symbol", symbol}, {"action", "exit"}, {"why", why}});
}

namespace {
bool closed_order(StrategyContext &ctx, std::uint64_t id) {
  const Order *o = ctx.order(id);
  return !o || !o->open;
}
}  // namespace

void Executor::entry_filled(StrategyContext &ctx, Track &t, std::uint64_t id) {
  t.parts.erase(std::remove(t.parts.begin(), t.parts.end(), id), t.parts.end());
  if(closed_order(ctx, id)) t.entries.erase(std::remove(t.entries.begin(), t.entries.end(), id), t.entries.end());
  else t.parts.push_back(id);
}

bool Executor::watched_targets(StrategyContext &ctx, Track &t, const Bar &bar) {
  const bool is_short = t.plan.side == Dir::Short;
  for(size_t i = 0; i < t.watched.size(); i++) {
    const Px at = t.watched[i].first;
    if(is_short ? bar.l > at : bar.h < at) continue;
    const std::string sym = t.plan.symbol;
    const Qty held = is_short ? ctx.held_short(sym) : ctx.held(sym), qty = std::min(t.watched[i].second, held);
    t.watched.erase(t.watched.begin() + static_cast<long>(i));
    if(qty <= 0) return false;
    const std::string why = "target reached (watched here: the broker took no target order)";
    if(qty == held) {
      is_short ? exit_all_short(ctx, sym, t, why) : exit_all(ctx, sym, t, why);
      t.st = State::Done;
      return true;
    }
    // a part: the stop makes room for the sale; its fill puts a stop on the shares left (on_fill)
    if(t.stop_id) ctx.cancel(t.stop_id, why);
    t.stop_id = 0;
    OrderIntent o;
    o.symbol = sym;
    o.side = is_short ? Side::Cover : Side::Sell;
    o.type = OrderType::Market;
    o.qty = qty;
    o.purpose = Purpose::Exit;
    o.tag = "tw";
    ctx.submit(o);   // refused while the stop's cancel is pending: the session tries again each cycle (A458)
    ctx.decide(J{{"symbol", sym}, {"action", "target_sale"}, {"qty", qty}, {"target", at}});
    return true;
  }
  return false;
}

void Executor::on_fill(StrategyContext &ctx, const Fill &f) {
  auto it = t_.find(f.symbol);
  if(it == t_.end()) return;
  Track &t = it->second;
  if(t.plan.side == Dir::Short) {
    on_fill_short(ctx, t, f);
    return;
  }
  if(f.side == Side::Buy) {
    entry_filled(ctx, t, f.order_id);
    t.st = State::Holding;
    t.high = std::max(t.high, f.price);
    t.entry_t = std::max(t.entry_t, f.t);
    place_exits(ctx, t);
    return;
  }
  // a sell
  if(closed_order(ctx, f.order_id)) {   // A459: filled in part: the rest still works and stays tracked
    t.targets.erase(std::remove(t.targets.begin(), t.targets.end(), f.order_id), t.targets.end());
    if(f.order_id == t.stop_id) t.stop_id = 0;
    if(f.order_id == t.manual_id) t.manual_id = 0;
  }
  if(ctx.held(f.symbol) <= 0) {
    cancel_ids(ctx, t.entries, "position closed");
    cancel_ids(ctx, t.targets, "position closed");
    if(t.stop_id) ctx.cancel(t.stop_id, "position closed");
    t.stop_id = 0;
    if(t.manual_id) ctx.cancel(t.manual_id, "position closed (the stop filled before the manual sale, A261)");
    t.manual_id = 0;
    t.manual_exit = false;
    t.st = State::Done;
    return;
  }
  if(t.manual_exit && !t.manual_id) {   // a manual partial sale filled: the exits come back for the shares left
    t.manual_exit = false;
    place_exits(ctx, t);
    return;
  }
  if(t.st == State::Done || (t.manual_exit && !t.stop_id)) return;   // the closing sale filled in part: its rest works on
  // part sold (target 1): the stop covers what is left
  Px keep = t.stop_px;
  t.stop_px = 0;
  if(t.stop_id) ctx.cancel(t.stop_id, "resize");
  t.stop_id = 0;
  move_stop(ctx, t, keep, "resize after a partial sale");
}

// The entry time limit (entry_ttl_min with entry_ttl_away_pct, entry_ttl_hard_min; a plan's own ttl_min >= 0 replaces
// both, 0 = none). close: the last price (0: no price known since the entry, so the away test cannot keep it working;
// with a hard limit it then waits for that, else it expires at entry_ttl_min).
bool Executor::ttl_due(const TradeSettings &s, const Track &t, Ts now, Px close, int &age) {
  age = static_cast<int>((now - t.placed) / 60);
  int ttl = t.plan.ttl_min >= 0 ? t.plan.ttl_min : s.entry_ttl_min;
  bool hard = t.plan.ttl_min < 0 && s.entry_ttl_hard_min > 0;
  if(hard && age >= s.entry_ttl_hard_min) return true;
  if(ttl <= 0 || age < ttl) return false;
  if(s.entry_ttl_away_pct <= 0 || t.plan.ttl_min >= 0) return true;
  if(close <= 0) return !hard;
  double band = s.entry_ttl_away_pct / 100.0, buy = static_cast<double>(t.plan.buy), c = static_cast<double>(close);
  return t.plan.side == Dir::Short ? c < buy * (1.0 - band) : c > buy * (1.0 + band);
}

// A285 (owner 12/23): an entry that expired with nothing filled does not end the ticker's day (reenter_after_unfilled)
bool Executor::reenter_ok(StrategyContext &ctx, const Track &t, const std::string &symbol) {
  return t.st == State::Done && (t.halted || (t.expired && ctx.settings().reenter_after_unfilled)) && !ctx.day().entered.count(symbol) &&
         ctx.held(symbol) == 0 && ctx.held_short(symbol) == 0;
}

void Executor::expire(StrategyContext &ctx, const std::string &symbol, Track &t, int age) {
  bool bars = t.had_bar;
  bool is_short = t.plan.side == Dir::Short;
  cancel_entry(ctx, symbol, bars ? "entry expired" : "entry expired (no bars)");
  t.expired = t.st == State::Done;
  J d{{"symbol", symbol}, {"action", "entry_expired"}};
  if(is_short) d["side"] = "short";
  d["age_min"] = age;
  if(!bars) d["no_bars"] = true;
  ctx.decide(d);
}

// The day's last entry time passed (cancel_entries_at_cutoff_since): true in the regular session from
// regular_entry_end_minute on, in the post-market from post_entry_end_minute on (an extended-hours core)
static bool past_entry_cutoff(const TradeSettings &s, Ts now) {
  if(s.cancel_entries_at_cutoff_since.empty()) return false;
  Ts since = et_stamp(s.cancel_entries_at_cutoff_since);
  if(since <= 0 || now < since) return false;
  cal::EtTime et = cal::to_et(now);
  cal::Session ses = cal::session_at(now);
  if(ses == cal::Session::Regular) return et.minute >= regular_entry_end_minute(s, et.date);
  if(ses == cal::Session::Post) {
    int end = post_entry_end_minute(s, et.date);
    return end >= 0 && et.minute >= end;
  }
  return false;
}

void Executor::on_clock(StrategyContext &ctx) {
  if(gate_mode(ctx.config()) == GateMode::AiVirtualFree) return;   // C8: no entry time limit for an AI core in virtual
  const TradeSettings &s = ctx.settings();
  Ts now = ctx.now();
  // AI cores make their own rules; a live core only with cancel_entries_at_cutoff_live (the owner's call)
  const bool live_ok = ctx.config().run_mode != RunMode::Live || s.cancel_entries_at_cutoff_live;
  if(!is_ai_model(ctx.config().model) && live_ok && past_entry_cutoff(s, now)) {
    for(auto &kv : t_) {
      Track &t = kv.second;
      if(t.manual_exit) continue;
      if(!t.parts.empty()) {   // the rest of an entry filled in part
        std::vector<std::uint64_t> rest = t.parts;
        for(std::uint64_t id : rest) {
          ctx.cancel(id, "the last entry time passed: the rest of a part fill");
          if(closed_order(ctx, id)) entry_filled(ctx, t, id);
        }
      }
      if(t.st != State::Working) continue;
      bool is_short = t.plan.side == Dir::Short;
      cancel_entry(ctx, kv.first, "the last entry time passed");
      t.expired = t.st == State::Done;
      J d{{"symbol", kv.first}, {"action", "entry_cutoff"}, {"age_min", static_cast<int>((now - t.placed) / 60)}};
      if(is_short) d["side"] = "short";
      ctx.decide(d);
    }
    std::set<std::uint64_t> tracked;   // working entry orders no track knows of (not manual): cancelled too
    for(const auto &kv : t_) tracked.insert(kv.second.entries.begin(), kv.second.entries.end());
    std::vector<std::pair<std::uint64_t, std::string>> loose;
    for(const Order *o : ctx.open_orders())
      if(o->in.purpose == Purpose::Entry && o->in.tag != "manual" && !tracked.count(o->id)) loose.push_back({o->id, o->in.symbol});
    for(const auto &o : loose) {
      ctx.cancel(o.first, "the last entry time passed (no track)");
      ctx.decide(J{{"symbol", o.second}, {"action", "entry_cutoff"}, {"no_track", true}, {"order_id", o.first}});
    }
  }
  std::set<std::uint64_t> known_ids;
  for(auto &kv : t_) {
    Track &t = kv.second;
    known_ids.insert(t.entries.begin(), t.entries.end());
    if(!t.parts.empty() && s.entry_ttl_min > 0 && now - t.placed >= static_cast<Ts>(s.entry_ttl_min) * 60) {
      // A459: the rest of an entry filled in part has the same time limit; before, nobody knew of it and it could fill later
      std::vector<std::uint64_t> rest = t.parts;
      for(std::uint64_t id : rest) {
        ctx.cancel(id, "entry expired: the rest of a part fill");
        if(closed_order(ctx, id)) entry_filled(ctx, t, id);   // gone from the books; a cancel still pending is asked again
      }
    }
    if(t.st != State::Working || t.manual_exit) continue;
    int age = 0;
    if(ttl_due(s, t, now, ctx.last(kv.first), age)) expire(ctx, kv.first, t, age);
  }
  // working entry orders no track knows of (the track lost): nobody else ages them
  int limit = s.entry_ttl_hard_min > 0 ? s.entry_ttl_hard_min : s.entry_ttl_min;
  if(limit <= 0) return;
  std::vector<std::pair<std::uint64_t, std::string>> orphans;
  for(const Order *o : ctx.open_orders()) {
    if(o->in.purpose != Purpose::Entry || o->in.tag == "manual" || known_ids.count(o->id)) continue;
    int age = static_cast<int>((now - o->placed) / 60);
    if(age >= limit) orphans.push_back({o->id, o->in.symbol});
  }
  for(const auto &o : orphans) {
    int age = 0;
    if(const Order *w = ctx.order(o.first)) age = static_cast<int>((now - w->placed) / 60);
    ctx.cancel(o.first, "entry expired (no track)");
    ctx.decide(J{{"symbol", o.second}, {"action", "entry_expired"}, {"no_track", true}, {"order_id", o.first}, {"age_min", age}});
  }
}

void Executor::on_bar(StrategyContext &ctx, const std::string &symbol, const Bar &bar) {
  bool five_done = ema_[symbol].add(bar);
  auto it = t_.find(symbol);
  if(it == t_.end()) return;
  Track &t = it->second;
  if(t.manual_exit) return;   // a manual sale is working: no stop moves, no trail
  if(t.plan.side == Dir::Short) {
    on_bar_short(ctx, symbol, t, bar, five_done);
    return;
  }
  const TradeSettings &s = ctx.settings();
  if(t.st == State::Working) {
    if(bar.l <= t.plan.stop) {
      cancel_entry(ctx, symbol, "entry broken: traded at or under the stop before a fill");
      ctx.decide(J{{"symbol", symbol}, {"action", "entry_broken"}});
      return;
    }
    t.had_bar = true;
    int age = 0;
    if(ttl_due(s, t, ctx.now(), bar.c, age)) expire(ctx, symbol, t, age);
    return;
  }
  if(t.st != State::Holding || ctx.held(symbol) <= 0) return;
  if(t.stop_retry && !t.stop_id && t.stop_px > 0) {
    retry_stop(ctx, t);
    if(t.st != State::Holding) return;
  }
  // max_loss_r (a manual switch): an open loss of N R or more at this bar's close is closed at the market
  if(std::string why = loss_cap_hit(ctx, t.plan, t.risk, ctx.avg_cost(symbol), bar.c, false); !why.empty()) {
    exit_all(ctx, symbol, t, why);
    t.st = State::Done;
    return;
  }
  if(!t.trail && watched_targets(ctx, t, bar)) return;
  // A266: the bar of the fill may have made its high before the fill (MOBX: the trail began above the market and
  // sold a minute after the buy): only its close, which came after the fill, counts
  t.high = std::max(t.high, bar.t <= t.entry_t ? bar.c : bar.h);
  if(t.risk <= 0) return;   // no stop (an AI plan in virtual): no R, so no break-even or trail
  Px avg = ctx.avg_cost(symbol);
  if(s.breakeven_at_r > 0 && !t.breakeven &&
     static_cast<double>(t.high) >= static_cast<double>(avg) + s.breakeven_at_r * static_cast<double>(t.risk)) {
    t.breakeven = true;
    move_stop(ctx, t, tick_round(avg), "break-even at " + J(s.breakeven_at_r).dump() + "R");
  }
  if(s.exit_trail && !t.trail &&
     static_cast<double>(t.high) >= static_cast<double>(avg) + s.trail_activate_r * static_cast<double>(t.risk)) {
    t.trail = true;
    t.under = 0;
    cancel_ids(ctx, t.targets, "exit trail on");
    t.watched.clear();
    ctx.decide(J{{"symbol", symbol}, {"action", "trail_on"}, {"high", t.high}});
  }
  if(!t.trail) return;
  if(s.trail_stop_r > 0) {
    Px to = tick_round(t.high - static_cast<Px>(std::llround(s.trail_stop_r * static_cast<double>(t.risk))));
    move_stop(ctx, t, to, "trailing stop");
  }
  if(five_done) {
    const Ema5 &e = ema_[symbol];
    if(e.last_close() < e.ema() - 1e-9) t.under++;
    else t.under = 0;
    if(t.under >= s.trail_closes) {
      exit_all(ctx, symbol, t, std::to_string(t.under) + " 5m closes under the EMA9");
      t.st = State::Done;
    }
  }
}

// ---------------- manual orders ----------------

ManualResult Executor::manual_close(StrategyContext &ctx, const std::string &symbol, Qty qty, Px limit) {
  Qty lng = ctx.held(symbol), sht = ctx.held_short(symbol);
  if(lng <= 0 && sht <= 0) return {"refused", "no position in " + symbol};
  bool is_short = lng <= 0;
  Qty held = is_short ? sht : lng;
  if(qty <= 0 || qty > held) qty = held;
  auto it = t_.find(symbol);
  if(it == t_.end()) {   // a position this executor did not open: it is still closed, and known from now on
    Track t;
    t.st = State::Holding;
    t.plan.symbol = symbol;
    t.plan.side = is_short ? Dir::Short : Dir::Long;
    it = t_.emplace(symbol, t).first;
  }
  Track &t = it->second;
  // no orphaned orders: the entries, the targets and the stop go first (also any other open order of the ticker).
  // A261: a manual LIMIT sale keeps the protective stop working until the sale fills or is cancelled (the old OSA: the
  // position is never without its stop); a market sale fills at once and takes the stop off as before.
  bool keep_stop = limit > 0 && t.stop_id && t.st != State::Done;
  cancel_ids(ctx, t.entries, "manual close");
  cancel_ids(ctx, t.targets, "manual close");
  if(t.stop_id && !keep_stop) {
    ctx.cancel(t.stop_id, "manual close");
    t.stop_id = 0;
  }
  for(const Order *o : ctx.open_orders(symbol))
    if(!(keep_stop && o->id == t.stop_id)) ctx.cancel(o->id, "manual close");
  OrderIntent o;
  o.symbol = symbol;
  o.side = is_short ? Side::Cover : Side::Sell;
  o.type = limit > 0 ? OrderType::Limit : OrderType::Market;
  o.limit = limit;
  o.qty = qty;
  o.purpose = Purpose::Exit;
  o.tag = "manual";
  SubmitResult r = ctx.submit(o);
  if(!r.ok) {
    if(t.stop_px > 0 || t.plan.stop > 0) is_short ? place_exits_short(ctx, t) : place_exits(ctx, t);   // put them back
    return {"refused", r.reason};
  }
  t.manual_exit = true;   // until it fills: a full close then ends the track (held 0 -> Done), a partial gets its exits back
  t.manual_id = r.id;
  return {"placed", std::string(is_short ? "cover " : "sell ") + std::to_string(qty) + " of " + std::to_string(held) +
                        (limit > 0 ? " at a limit" : " at the market")};
}

ManualResult Executor::manual_cancel(StrategyContext &ctx, const std::string &symbol) {
  int n = 0;
  auto it = t_.find(symbol);
  if(it != t_.end()) {
    n += static_cast<int>(it->second.entries.size());
    cancel_ids(ctx, it->second.entries, "manual cancel");
    if(it->second.st == State::Working) it->second.st = State::Done;
  }
  for(const Order *o : ctx.open_orders(symbol))
    if(o->in.purpose == Purpose::Entry) {
      ctx.cancel(o->id, "manual cancel");
      n++;
    }
  int exits = 0;
  if(it != t_.end() && it->second.manual_exit && it->second.manual_id) {   // A261: a working manual sale is cancelled too
    Track &t = it->second;
    for(const Order *w : ctx.open_orders(symbol))
      if(w->id == t.manual_id) {
        ctx.cancel(w->id, "manual cancel");
        exits++;
        break;
      }
    t.manual_id = 0;
    t.manual_exit = false;
    // the position's own exits come back (the stop, kept under a limit sale, is placed again with the targets)
    if(t.stop_px > 0 || t.plan.stop > 0 || t.plan.t1 > 0) t.plan.side == Dir::Short ? place_exits_short(ctx, t) : place_exits(ctx, t);
  }
  if(exits) return {"done", "cancelled the working manual sale" + std::string(n ? " and " + std::to_string(n) + " working entry order(s)" : "") +
                                "; the position's stop and targets are back"};
  if(n == 0) {
    if(it == t_.end()) {   // nothing working: the ticker is still marked so the model does not enter it today
      Track t;
      t.st = State::Done;
      t.plan.symbol = symbol;
      t_.emplace(symbol, t);
    }
    return {"refused", "no working entry in " + symbol};
  }
  return {"done", "cancelled " + std::to_string(n) + " working entry order(s)"};
}

ManualResult Executor::manual_entry(StrategyContext &ctx, const EntryPlan &in) {
  const bool is_short = in.side == Dir::Short;
  const std::string word = is_short ? "short sale" : "buy";
  auto it = t_.find(in.symbol);
  if(it != t_.end() && it->second.st != State::Done) return {"refused", "the core already has " + in.symbol + " working or held: sell or cancel first"};
  if(ctx.held(in.symbol) > 0 || ctx.held_short(in.symbol) > 0) return {"refused", "a position in " + in.symbol + " is already open"};
  if(in.buy <= 0 || in.stop <= 0 || (is_short ? in.stop <= in.buy : in.stop >= in.buy))
    return {"refused", "a " + word + " needs a stop " + (is_short ? "over" : "under") + " its price"};
  if(in.t1 > 0 && (is_short ? in.t1 >= in.buy : in.t1 <= in.buy))
    return {"refused", "the target is not " + std::string(is_short ? "under the short sale" : "over the buy")};
  if(in.shares <= 0) return {"refused", "no shares"};
  Track t;
  t.plan = in;
  t.plan.ttl_min = 0;   // works until filled, cancelled or flattened
  t.risk = is_short ? in.stop - in.buy : in.buy - in.stop;
  t.placed = ctx.now();
  OrderIntent o;
  o.symbol = in.symbol;
  o.side = is_short ? Side::Short : Side::Buy;
  o.type = OrderType::Limit;
  o.limit = in.buy;
  o.qty = in.shares;
  o.purpose = Purpose::Entry;
  o.tag = "manual";
  o.risk_stop = in.stop;
  SubmitResult r = ctx.submit(o);   // the Session's risk gate decides (a short: allow_short, hard to borrow, margin)
  if(!r.ok) return {"refused", r.reason};
  t.entries.push_back(r.id);
  t_[in.symbol] = t;
  // the owner's order: the plan's entry rules (min stop, reward / risk, the filters, sizing) are not applied, on
  // purpose; said once in the decisions and in the answer, so a trade that broke them is not taken for a bug
  ctx.decide(J{{"symbol", in.symbol}, {"action", is_short ? "manual_short" : "manual_buy"}, {"order_id", r.id}, {"rules", "not applied"},
               {"why", "manual: rules not applied (the owner's order: only the risk gate checked it)"}});
  return {"placed", word + " " + std::to_string(in.shares) + " at a limit (manual: rules not applied)"};
}

ManualResult Executor::manual_levels(StrategyContext &ctx, const std::string &symbol, Px stop, Px target) {
  if(stop <= 0 && target <= 0) return {"refused", "no new stop or target"};
  auto it = t_.find(symbol);
  bool is_short = ctx.held_short(symbol) > 0;
  Qty held = is_short ? ctx.held_short(symbol) : ctx.held(symbol);
  if(it == t_.end() || it->second.st != State::Holding || held <= 0) return {"refused", "no position in " + symbol + " held by this core"};
  Track &t = it->second;
  if(t.manual_exit) return {"refused", "a manual sale of " + symbol + " is working: cancel or wait for it first"};
  if(target > 0 && t.trail) return {"refused", "the trailing stop has taken the targets off " + symbol + ": only the stop can be set"};
  Px last = ctx.last(symbol);
  stop = stop > 0 ? tick_round(stop) : 0;
  target = target > 0 ? tick_round(target) : 0;
  if(last > 0) {
    if(stop > 0 && (is_short ? stop <= last : stop >= last))
      return {"refused", std::string("the stop is ") + (is_short ? "at or under" : "at or over") + " the last price: " + (is_short ? "cover" : "sell") + " instead"};
    if(target > 0 && (is_short ? target >= last : target <= last))
      return {"refused", std::string("the target is ") + (is_short ? "at or over" : "at or under") + " the last price: " + (is_short ? "cover" : "sell") + " instead"};
  }
  Px old_stop = t.stop_px > 0 ? t.stop_px : t.plan.stop, old_t1 = t.plan.t1, old_t2 = t.plan.t2;
  bool loosened = false;
  if(stop > 0) {
    loosened = old_stop > 0 && (is_short ? stop > old_stop : stop < old_stop);
    t.stop_px = stop;
    t.plan.stop = stop;
  }
  if(target > 0) {
    t.plan.t1 = target;
    t.plan.t2 = 0;   // one target for the whole position
  }
  if(is_short) place_exits_short(ctx, t);
  else place_exits(ctx, t);
  J rec{{"symbol", symbol}, {"action", "manual_levels"}, {"side", is_short ? "short" : "long"}, {"held", held},
        {"old", {{"stop", old_stop}, {"t1", old_t1}, {"t2", old_t2}}}, {"new", {{"stop", t.stop_px}, {"t1", t.plan.t1}, {"t2", t.plan.t2}}},
        {"loosened", loosened}, {"why", "manual: the owner's levels"}};
  ctx.decide(rec);
  if(t.st == State::Done) return {"refused", "the new stop could not be placed: the position was closed (see stop_failed)"};
  std::string what;
  if(stop > 0) what += "stop " + J(dollars(stop)).dump();
  if(target > 0) what += std::string(what.empty() ? "" : ", ") + "target " + J(dollars(target)).dump();
  return {"done", what + " set for " + std::to_string(held) + " shares" + (loosened ? " (the stop is looser than before)" : "")};
}

// ---------------- the short side (mirrored) ----------------

OfferResult Executor::offer_short(StrategyContext &ctx, const EntryPlan &in) {
  const TradeSettings &s = ctx.settings();
  EntryPlan p = in;
  // one entry per position (D20, rules cores): never a second entry into a position already held (no adding, no scaling in,
  // no averaging down), whatever opened it
  bool own = p.own_risk && gate_mode(ctx.config()) == GateMode::AiVirtualFree;   // D18: an AI core's own call
  // ai.own_short_levels (shipped off, the owner's rule of 12/24): the AI short's own levels below (no stop or target
  // needed, no sale price band); off: an AI short needs both, as before
  bool own_levels = own && ctx.config().ai.own_short_levels;
  if(!own && (ctx.held(p.symbol) > 0 || ctx.held_short(p.symbol) > 0))
    return {Offer::Refused, "one entry per position: " + p.symbol + " is already held (no add, no averaging down)"};
  auto it = t_.find(p.symbol);
  if(it != t_.end() && own && it->second.st != State::Working) {
    // an AI short in virtual (D18, CHANGELOG A55): one position per ticker at a time; a closed one may be sold again
    if(ctx.held_short(p.symbol) > 0 || ctx.held(p.symbol) > 0) return {Offer::Refused, "held: one position per ticker (exit it first)"};
    t_.erase(it);
    it = t_.end();
  }
  if(it != t_.end() && !own && reenter_ok(ctx, it->second, p.symbol)) {
    t_.erase(it);   // A285: the expired short entry sold nothing: a new one may be placed
    it = t_.end();
  }
  if(it != t_.end()) {
    Track &t = it->second;
    if(t.st != State::Working) return {Offer::Refused, "already entered today"};
    if(t.plan.side == Dir::Short && t.plan.buy == p.buy && t.plan.stop == p.stop && t.plan.t1 == p.t1 && t.plan.t2 == p.t2)
      return {Offer::Refused, "working"};
    const bool at_open = !own && opened_on_premarket_levels(t, ctx.now());   // the long side's exception, mirrored
    if(!own && !at_open) return {Offer::Refused, "working (keeps its levels and placed time; the list's new levels are not chased)"};   // A258 (H1)
    if(ctx.held_short(p.symbol) > 0 || ctx.held(p.symbol) > 0) return {Offer::Refused, "part filled: levels kept"};
    cancel_ids(ctx, t.entries, at_open ? "new levels at the open: the pre-market entry is cancelled for them" : "new levels");
    if(at_open) ctx.decide(J{{"symbol", p.symbol}, {"action", "premarket_entry_replaced"}, {"old_buy", t.plan.buy}, {"buy", p.buy}});
    t_.erase(it);
  }
  if(!own && s.no_reentry_after_stop && ctx.day().lost.count(p.symbol)) return {Offer::Refused, "no_reentry_after_stop"};
  if(!own && ctx.day().entered.count(p.symbol)) return {Offer::Refused, "already entered today"};
  // D18 (the owner 12/23: "AI cores make their own rules"): an AI short in virtual needs only a sale price; a stop
  // and a target are placed when the plan gives them (a stop over the sale, a target under it), as on the long side
  if(own_levels) {
    if(p.buy <= 0) return {Offer::Refused, "no short sale price"};
    if(p.stop > 0 && p.stop <= p.buy) return {Offer::Refused, "the stop is not over the sale"};
    if(p.t1 > 0 && p.t1 >= p.buy) return {Offer::Refused, "target 1 is not under the sale"};
    if(p.stop < 0) p.stop = 0;
    if(p.t1 <= 0) p.t1 = p.t2 = 0;
    else if(p.t2 <= 0 || p.t2 > p.t1) p.t2 = p.t1;
  } else {
    if(p.buy <= 0 || p.stop <= 0) return {Offer::Refused, "no short sale price or stop"};
    if(p.stop <= p.buy) return {Offer::Refused, "the stop is not over the sale"};
    if(p.t1 <= 0 || p.t1 >= p.buy) return {Offer::Refused, "target 1 is not under the sale"};
    if(p.t2 <= 0 || p.t2 > p.t1) p.t2 = p.t1;
  }
  if(!own && !clamp_levels(ctx, p, true)) return {Offer::Refused, "levels far from the entry and none can be derived"};
  // the stop at least min_stop_pct over the sale (a wider stop is kept); an AI short in virtual sets its own (D18)
  if(!own && s.min_stop_pct > 0) {
    Px floor_dist = static_cast<Px>(std::llround(p.buy * s.min_stop_pct / 100.0));
    if(p.stop - p.buy < floor_dist) p.stop = tick_round(p.buy + floor_dist);
  }
  // a stop rounded to the tick may meet the sale price: no trade with no risk (and no / 0); an AI short in virtual
  // sets its own levels (it may have no stop)
  if(!own_levels && (p.stop <= p.buy || p.t1 >= p.buy)) return {Offer::Refused, "the stop or target 1 rounds onto the sale"};
  // max_target_r (a manual switch; never an AI short): the cover targets pulled in before reward / risk is checked
  std::string capped;
  if(!own && cap_targets(ctx, p, true, capped) && p.t1 >= p.buy) return {Offer::Refused, "target 1 rounds onto the sale (max_target_r)"};
  if(!own) {
    double stop_pct = 100.0 * (p.stop - p.buy) / static_cast<double>(p.buy);
    if(s.max_stop_pct > 0 && stop_pct > s.max_stop_pct + 1e-9) return {Offer::Refused, "the stop is farther than max_stop_pct"};
    double rr = static_cast<double>(p.buy - p.t1) / static_cast<double>(p.stop - p.buy);
    if(s.min_entry_reward_risk > 0 && rr + 1e-9 < s.min_entry_reward_risk) return {Offer::Refused, "reward/risk under min_entry_reward_risk"};
  }
  Px last = ctx.last(p.symbol);
  // the old OSA's short trader: no short sale while the last price is at or over the stop (it waits; it would be
  // stopped out at once); an AI short with no stop has nothing to wait for
  if(p.stop > 0 && last > 0 && last >= p.stop) return {Offer::Retry, "the last price is at or over the stop"};
  // the old OSA's virtual broker refused a sale limit more than 10% under the last price (PRICE_BAND_PCT); A285: the band
  // is short_limit_band_pct (default 15). Not for an AI short in virtual (D18): its sale price is its own call
  if(!own_levels && s.short_limit_band_pct > 0 && last > 0 && static_cast<double>(p.buy) < static_cast<double>(last) * (1 - s.short_limit_band_pct / 100.0))
    return {Offer::Retry, "the short sale limit is more than short_limit_band_pct under the last price"};
  // missed: the price already fell to target 1
  if(!own && last > 0 && last <= p.t1) {
    if(s.missed_entry == MissedEntry::Refuse) return {Offer::Refused, "missed: the price is at target 1"};
    if(s.missed_entry == MissedEntry::Half) p.size *= 0.5;
  }
  p.size *= s.short_size_factor;   // an AI short's own size (shares) is never cut by it: see below
  Px risk = p.stop > 0 ? p.stop - p.buy : 0;
  // no stop (an AI short in virtual): no R, so the default size is the position dollars and the cash only
  Qty by_risk = risk > 0 ? static_cast<Qty>(static_cast<double>(px(s.max_risk_per_trade)) * p.size / risk) : static_cast<Qty>(s.max_shares);
  Qty by_cost = static_cast<Qty>(static_cast<double>(px(s.max_position_dollars)) * p.size / p.buy);
  // the cash a short holds is its margin part (short_margin_pct - 100); the cash left after the working entries
  Money spendable = ctx.day().cash;
  for(const Order *w : ctx.open_orders()) {
    if(w->in.purpose != Purpose::Entry) continue;
    if(w->in.side == Side::Buy) spendable -= w->in.limit * w->in.qty;
    else if(w->in.side == Side::Short) spendable -= short_reserve(w->in.limit * w->in.qty, s.short_margin_pct);
  }
  Money per_share = short_reserve(p.buy, s.short_margin_pct);
  Qty by_cash = per_share <= 0 ? static_cast<Qty>(s.max_shares) : (spendable > 0 ? static_cast<Qty>(spendable / per_share) : 0);
  Qty qty = std::min({by_risk, by_cost, by_cash, static_cast<Qty>(s.max_shares)});
  if(own && p.shares > 0) {   // the AI's own size, as asked (D18): refused when the cash cannot hold it, never cut
    if(p.shares > by_cash) return {Offer::Refused, "not enough cash for the plan's size"};
    qty = p.shares;
  } else if(p.shares > 0) qty = std::min(qty, p.shares);
  if(qty <= 0 && by_cash <= 0) return {Offer::Retry, "not enough cash"};
  if(qty <= 0) return {Offer::Refused, "sized to 0 shares"};
  qty = ctx.owner().sized(p.symbol, qty);   // A485
  // max_order_pct_adv (the old OSA's liquidity_reason): refused, as the old OSA did, not cut to the limit
  if(p.max_adv_qty > 0 && qty > p.max_adv_qty)
    return {Offer::Refused, "liquidity: " + std::to_string(qty) + " shares over " + p.adv_cap};
  std::vector<std::pair<Px, Qty>> legs = {{p.buy, qty}};   // one entry per position (D20): the plan's add price is not used
  Track t;
  t.plan = p;
  t.risk = risk;
  t.placed = ctx.now();
  int n = 0;
  for(size_t i = 0; i < legs.size(); i++) {
    OrderIntent o;
    o.symbol = p.symbol;
    o.side = Side::Short;
    o.type = OrderType::Limit;
    o.limit = legs[i].first;
    o.qty = legs[i].second;
    o.purpose = Purpose::Entry;
    o.tag = "s" + std::to_string(i + 1);
    o.risk_stop = p.stop;
    SubmitResult r = ctx.submit(o);
    if(!r.ok) {
      if(n == 0) return {retryable(r.reason) ? Offer::Retry : Offer::Refused, r.reason};
      break;
    }
    t.entries.push_back(r.id);
    n++;
  }
  t_[p.symbol] = t;
  std::string placed = n == 1 ? "placed" : "placed in " + std::to_string(n) + " legs";
  return {Offer::Placed, capped.empty() ? placed : placed + "; " + capped};
}

void Executor::place_exits_short(StrategyContext &ctx, Track &t) {
  const TradeSettings &s = ctx.settings();
  const std::string &sym = t.plan.symbol;
  for(std::uint64_t id : t.targets) ctx.cancel(id, "resize");
  t.targets.clear();
  t.watched.clear();
  if(t.stop_id) ctx.cancel(t.stop_id, "resize");
  t.stop_id = 0;
  Qty held = ctx.held_short(sym);
  if(held <= 0) return;
  if(t.stop_px == 0) t.stop_px = t.plan.stop;
  if(t.stop_px > 0) {   // an AI short in virtual may have no stop (D18): none is placed
    OrderIntent st;
    st.symbol = sym;
    st.side = Side::Cover;
    st.type = OrderType::Stop;
    st.stop = t.stop_px;
    st.qty = held;
    st.purpose = Purpose::Stop;
    st.tag = "sl";
    if(!place_stop(ctx, t, st, false, "protective stop") && t.st == State::Done) return;   // covered: no target
  }
  if(t.trail || t.plan.t1 <= 0) return;   // the trail took the targets off; or no target known (a pinned short)
  double rr = t.risk > 0 ? static_cast<double>(t.plan.buy - t.plan.t1) / static_cast<double>(t.risk) : 0;
  std::vector<std::pair<Px, Qty>> tg;
  if(rr + 1e-9 >= s.split_min_reward_risk && held >= 2 && t.plan.t2 < t.plan.t1) tg = {{t.plan.t1, held / 2}, {t.plan.t2, held - held / 2}};
  else tg = {{t.plan.t1, held}};
  for(size_t i = 0; i < tg.size(); i++) {
    OrderIntent o;
    o.symbol = sym;
    o.side = Side::Cover;
    o.type = OrderType::Limit;
    o.limit = tg[i].first;
    o.qty = tg[i].second;
    o.purpose = Purpose::Target;
    o.tag = "t" + std::to_string(i + 1);
    SubmitResult tr = ctx.submit(o);
    if(tr.ok) t.targets.push_back(tr.id);
    else {   // A460: a broker may hold the shares for the stop and refuse a second order: the target is watched here
      t.watched.push_back(tg[i]);
      ctx.decide(J{{"symbol", sym}, {"action", "target_watched"}, {"target", tg[i].first}, {"qty", tg[i].second}, {"reason", tr.reason}});
    }
  }
}

void Executor::move_stop_short(StrategyContext &ctx, Track &t, Px to, const std::string &why) {
  if(t.stop_px != 0 && to >= t.stop_px) return;   // a short's stop is never raised
  t.stop_px = to;
  if(t.stop_id) ctx.cancel(t.stop_id, why);
  t.stop_id = 0;
  Qty held = ctx.held_short(t.plan.symbol);
  if(held <= 0) return;
  OrderIntent st;
  st.symbol = t.plan.symbol;
  st.side = Side::Cover;
  st.type = OrderType::Stop;
  st.stop = to;
  st.qty = held;
  st.purpose = Purpose::Stop;
  st.tag = "sl";
  place_stop(ctx, t, st, true, why);
  ctx.decide(J{{"symbol", t.plan.symbol}, {"action", "stop_moved"}, {"side", "short"}, {"to", to}, {"why", why}});
}

void Executor::exit_all_short(StrategyContext &ctx, const std::string &symbol, Track &t, const std::string &why) {
  cancel_ids(ctx, t.entries, why);
  cancel_ids(ctx, t.targets, why);
  if(t.stop_id) ctx.cancel(t.stop_id, why);
  t.stop_id = 0;
  Qty held = ctx.held_short(symbol);
  if(held > 0) {
    OrderIntent o;
    o.symbol = symbol;
    o.side = Side::Cover;
    o.type = OrderType::Market;
    o.qty = held;
    o.purpose = Purpose::Exit;
    o.tag = "x";
    ctx.submit(o);
  }
  ctx.decide(J{{"symbol", symbol}, {"action", "exit"}, {"side", "short"}, {"why", why}});
}

void Executor::on_fill_short(StrategyContext &ctx, Track &t, const Fill &f) {
  if(f.side == Side::Short) {
    entry_filled(ctx, t, f.order_id);
    t.st = State::Holding;
    t.low = t.low == 0 ? f.price : std::min(t.low, f.price);
    t.entry_t = std::max(t.entry_t, f.t);
    place_exits_short(ctx, t);
    return;
  }
  if(f.side != Side::Cover) return;
  if(closed_order(ctx, f.order_id)) {   // A459: filled in part: the rest still works and stays tracked
    t.targets.erase(std::remove(t.targets.begin(), t.targets.end(), f.order_id), t.targets.end());
    if(f.order_id == t.stop_id) t.stop_id = 0;
    if(f.order_id == t.manual_id) t.manual_id = 0;
  }
  if(ctx.held_short(f.symbol) <= 0) {
    cancel_ids(ctx, t.entries, "position closed");
    cancel_ids(ctx, t.targets, "position closed");
    if(t.stop_id) ctx.cancel(t.stop_id, "position closed");
    t.stop_id = 0;
    if(t.manual_id) ctx.cancel(t.manual_id, "position closed (the stop filled before the manual cover, A261)");
    t.manual_id = 0;
    t.manual_exit = false;
    t.st = State::Done;
    return;
  }
  if(t.manual_exit && !t.manual_id) {   // a manual partial cover filled: the exits come back for the shares left
    t.manual_exit = false;
    place_exits_short(ctx, t);
    return;
  }
  if(t.st == State::Done || (t.manual_exit && !t.stop_id)) return;   // the closing cover filled in part: its rest works on
  // part covered (target 1): the stop covers what is left
  Px keep = t.stop_px;
  t.stop_px = 0;
  if(t.stop_id) ctx.cancel(t.stop_id, "resize");
  t.stop_id = 0;
  move_stop_short(ctx, t, keep, "resize after a partial cover");
}

void Executor::on_bar_short(StrategyContext &ctx, const std::string &symbol, Track &t, const Bar &bar, bool five_done) {
  const TradeSettings &s = ctx.settings();
  if(t.st == State::Working) {
    if(t.plan.stop > 0 && bar.h >= t.plan.stop) {
      cancel_entry(ctx, symbol, "entry broken: traded at or over the stop before a fill");
      ctx.decide(J{{"symbol", symbol}, {"action", "entry_broken"}, {"side", "short"}});
      return;
    }
    t.had_bar = true;
    int age = 0;
    if(ttl_due(s, t, ctx.now(), bar.c, age)) expire(ctx, symbol, t, age);
    return;
  }
  if(t.st != State::Holding || ctx.held_short(symbol) <= 0) return;
  if(t.stop_retry && !t.stop_id && t.stop_px > 0) {
    retry_stop(ctx, t);
    if(t.st != State::Holding) return;
  }
  // max_loss_r (a manual switch), mirrored: the loss of a short is the close over its sale price
  if(std::string why = loss_cap_hit(ctx, t.plan, t.risk, ctx.avg_short(symbol), bar.c, true); !why.empty()) {
    exit_all_short(ctx, symbol, t, why);
    t.st = State::Done;
    return;
  }
  if(!t.trail && watched_targets(ctx, t, bar)) return;
  Px bar_low = bar.t <= t.entry_t ? bar.c : bar.l;   // A266: the fill's bar gives only its close (see on_bar)
  t.low = t.low == 0 ? bar_low : std::min(t.low, bar_low);
  if(t.risk <= 0) return;   // no stop (an AI short in virtual): no R, so no break-even or trail
  Px avg = ctx.avg_short(symbol);
  double risk = static_cast<double>(t.risk);
  if(s.breakeven_at_r > 0 && !t.breakeven && static_cast<double>(t.low) <= static_cast<double>(avg) - s.breakeven_at_r * risk) {
    t.breakeven = true;
    move_stop_short(ctx, t, tick_round(avg), "break-even at " + J(s.breakeven_at_r).dump() + "R");
  }
  if(s.exit_trail && !t.trail && static_cast<double>(t.low) <= static_cast<double>(avg) - s.trail_activate_r * risk) {
    t.trail = true;
    t.under = 0;
    cancel_ids(ctx, t.targets, "exit trail on");
    t.watched.clear();
    ctx.decide(J{{"symbol", symbol}, {"action", "trail_on"}, {"side", "short"}, {"low", t.low}});
  }
  if(!t.trail) return;
  if(s.trail_stop_r > 0) {
    Px to = tick_round(t.low + static_cast<Px>(std::llround(s.trail_stop_r * risk)));
    move_stop_short(ctx, t, to, "trailing stop");
  }
  if(five_done) {
    const Ema5 &e = ema_[symbol];
    if(e.last_close() > e.ema() + 1e-9) t.under++;   // a short: closes over the EMA9
    else t.under = 0;
    if(t.under >= s.trail_closes) {
      exit_all_short(ctx, symbol, t, std::to_string(t.under) + " 5m closes over the EMA9");
      t.st = State::Done;
    }
  }
}

}  // namespace osa
