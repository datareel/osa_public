// SPDX-License-Identifier: GPL-3.0-or-later
#include "hold_model.h"

#include "json_get.h"
#include "models.h"   // kPlanMaxPrice / kPlanMaxShares / kPlanMaxDollars

#include <algorithm>
#include <cmath>
#include <map>

namespace osa {

namespace {

std::map<std::string, const HoldPlan *> by_id(const std::vector<HoldPlan> &plans) {
  std::map<std::string, const HoldPlan *> m;
  for(const HoldPlan &p : plans) m[p.id] = &p;
  return m;
}

std::string usd(Px p) {
  char b[32];
  std::snprintf(b, sizeof b, "%.2f", dollars(p));
  return b;
}

// p moved by pct percent (up for a positive pct), whole cents
Px padded(Px p, double pct) { return cents(p + static_cast<Px>(std::llround(static_cast<double>(p) * pct / 100.0))); }

// shares a part of plan_dollars buys at limit (whole shares, rounded down)
Qty shares_for(double plan_dollars, double weight, Px limit) {
  if(limit <= 0) return 0;
  return px(plan_dollars * weight) / limit;
}

}  // namespace

HoldStopRule hold_stop_rule(const HoldSettings &s, bool weekly_book, const HoldPlan &p) {
  if(p.ai || p.manual) return HoldStopRule::Plan;   // hold_ai's and the owner's own stop
  if(s.stop_rule == "plan") return HoldStopRule::Plan;
  if(s.stop_rule == "wider") return HoldStopRule::Wider;
  if(s.stop_rule == "disaster") return HoldStopRule::Disaster;
  return weekly_book ? HoldStopRule::Disaster : HoldStopRule::Plan;   // "": the book's own (owner 2026-12-15)
}

Px last_average_down_level(const HoldPlan &p) {
  Px l = p.entry_high;
  for(const HoldAdd &a : p.adds)
    if(a.price > 0 && a.price < l) l = a.price;
  return l;
}

Px hold_rule_stop(const HoldSettings &s, bool weekly_book, const HoldPlan &p) {
  Px l = last_average_down_level(p);
  switch(hold_stop_rule(s, weekly_book, p)) {
  case HoldStopRule::Plan: return p.stop;
  case HoldStopRule::Wider:
    if(p.stop <= 0 || l <= p.stop) return p.stop;
    return cents(l - static_cast<Px>(std::llround(static_cast<double>(l - p.stop) * s.stop_wider_mult)));
  case HoldStopRule::Disaster: return cents(static_cast<Px>(std::llround(static_cast<double>(l) * (1.0 - s.disaster_stop_pct / 100.0))));
  }
  return p.stop;
}

bool last_trading_day_of_week(const cal::Date &d) {
  long z = cal::days_from_civil(d);
  int wd = cal::weekday(d);
  for(long n = z + 1; n < z + 15; n++) {
    cal::Date x = cal::civil_from_days(n);
    if(!cal::is_trading_day(x)) continue;
    int xw = cal::weekday(x);
    return !(xw > wd && n - z < 7);   // the next trading day is later in the same week: not the last
  }
  return true;
}

std::unique_ptr<HoldModel> make_hold_model(const std::string &name, const std::string &book) {
  if(name == "tam_rules") return std::make_unique<HoldRules>("tam_rules", HoldRules::StopRule::DailyLow, true);
  if(name == "fam_rules") return std::make_unique<HoldRules>("fam_rules", HoldRules::StopRule::WeeklyClose, false);
  if(name == "hold_ai")
    return std::make_unique<HoldAi>(book == "fam" ? HoldRules::StopRule::WeeklyClose : HoldRules::StopRule::DailyLow);
  return nullptr;
}

std::unique_ptr<HoldModel> make_hold_model(ModelType m) {
  if(!is_hold_model(m)) return nullptr;
  return make_hold_model(model_name(m), "");
}

static bool ticker_ok(const J &t) {
  if(!t.is_string()) return false;
  const std::string &s = t.get_ref<const std::string &>();
  if(s.empty() || s.size() > 10) return false;
  for(char c : s)
    if(!((c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9') || c == '.' || c == '-')) return false;
  return true;
}

static bool given(const J &j, const char *k) { return j.contains(k) && !j[k].is_null(); }

std::string validate_hold_plan(const J &d) {
  if(!d.is_object()) return "not a JSON object";
  if(d.value("schema", J()) != "hold_plan/1") return "schema is not hold_plan/1";
  for(const char *k : {"exit", "cancel"}) {
    if(!given(d, k)) continue;
    if(!d[k].is_array()) return std::string(k) + " is not a list";
  }
  if(!given(d, "plans")) return "";
  if(!d["plans"].is_array()) return "plans is not a list";
  return "";
}

std::string hold_plan_error(const J &e, const cal::Date &day) {
  if(!e.is_object()) return "not an object";
  if(!ticker_ok(e.value("ticker", J()))) return "no valid ticker";
  for(const char *k : {"buy", "sell", "stop", "target", "shares", "dollars", "max_hold_days"}) {
    if(!given(e, k)) continue;
    if(!e[k].is_number() || !std::isfinite(e[k].get<double>()) || e[k].get<double>() < 0) return std::string(k) + " is not a number >= 0";
    // sane maxima (A141): a huge number would overflow the price / share conversions
    std::string n = k;
    double cap = n == "shares" ? kPlanMaxShares : n == "dollars" ? kPlanMaxDollars : n == "max_hold_days" ? 36500 : kPlanMaxPrice;
    if(e[k].get<double>() > cap) return n + " is over " + J(cap).dump();
  }
  if(given(e, "side") && e["side"] != "long" && e["side"] != "short") return "side is not \"long\" or \"short\"";
  const bool is_short = given(e, "side") && e["side"] == "short";
  const char *entry = is_short && given(e, "sell") ? "sell" : "buy";
  if(!given(e, entry) || px(e[entry].get<double>()) <= 0) return is_short ? "a short has no sell price" : "no buy price";
  if(!is_short && given(e, "stop") && e["stop"].get<double>() >= e["buy"].get<double>()) return "the stop is not under the buy: it would sell at once";
  if(is_short && given(e, "stop") && e["stop"].get<double>() > 0 && px(e["stop"].get<double>()) <= px(e[entry].get<double>()))
    return "the stop of a short is not over its sell price: it would cover at once";
  if(given(e, "stop_check") && hold_stop_check(e["stop_check"]).empty()) return "stop_check is not \"every_bar\" or \"week_end\"";
  if(given(e, "good_until")) {
    cal::Date x;
    if(!e["good_until"].is_string() || !cal::parse_date(e["good_until"].get<std::string>(), x) || cal::iso(x) < cal::iso(day))
      return "good_until is not a day from today on (YYYY-MM-DD)";
  }
  if(given(e, "targets")) {
    if(!e["targets"].is_array()) return "targets is not a list";
    for(const J &t : e["targets"]) {
      if(!t.is_object() || !t.contains("price") || !t["price"].is_number() || px(t["price"].get<double>()) <= 0) return "a target has no price";
      if(t["price"].get<double>() > kPlanMaxPrice) return "a target price is over " + J(kPlanMaxPrice).dump();
      if(given(t, "part") && (!t["part"].is_number() || !(t["part"].get<double>() > 0 && t["part"].get<double>() <= 1)))
        return "a target part is not over 0 and at most 1";
    }
  }
  for(const char *k : {"setup", "reason"})
    if(given(e, k) && !e[k].is_string()) return std::string(k) + " is not text";
  return "";
}

std::vector<HoldPlan> hold_ai_plans(const J &d, const cal::Date &day, Ts now, const std::string &, J *left_out, bool extended) {
  std::vector<HoldPlan> out;
  if(!d.contains("plans") || !d["plans"].is_array()) return out;
  std::map<std::string, int> seen;
  for(const J &e : d["plans"]) {
    const std::string bad = hold_plan_error(e, day);
    if(!bad.empty()) {   // this plan only: the others stand
      if(left_out) left_out->push_back(J{{"plan", e}, {"why", bad}});
      continue;
    }
    auto num = [&](const char *k) { return e.contains(k) && e[k].is_number() ? e[k].get<double>() : 0.0; };
    HoldPlan p;
    p.ai = true;
    p.symbol = e["ticker"].get<std::string>();
    int n = ++seen[p.symbol];
    p.id = "ai-" + cal::iso(day) + "-" + p.symbol + (n > 1 ? "-" + std::to_string(n) : "");
    p.model = "hold_ai";
    p.issued = now;
    p.is_short = given(e, "side") && e["side"] == "short";
    p.entry_high = px(p.is_short && num("sell") > 0 ? num("sell") : num("buy"));
    p.stop = px(num("stop"));
    p.entry_weight = 1.0;
    cal::Date until = day;
    if(given(e, "good_until")) cal::parse_date(e["good_until"].get<std::string>(), until);
    p.entry_by = cal::from_et(until, extended ? cal::session_end_minute(until, cal::Session::Post) : cal::close_minute(until));
    p.max_hold = num("max_hold_days") >= 1   // none given: no last day
                     ? std::min(hold_no_end(), cal::from_et(cal::civil_from_days(cal::days_from_civil(day) + static_cast<long>(num("max_hold_days"))), 960))
                     : hold_no_end();
    if(e.contains("targets") && e["targets"].is_array()) {
      for(const J &t : e["targets"]) p.targets.push_back(HoldTarget{px(json_number(t, "price")), json_number(t, "part", 1.0)});   // null part: 1.0 (A141)
    } else if(num("target") > 0) {
      p.targets.push_back(HoldTarget{px(num("target")), 1.0});
    }
    p.stop_rule = given(e, "stop_check") ? hold_stop_check(e["stop_check"]) : "low";
    p.shares = num("shares") > 0 ? static_cast<Qty>(std::min(num("shares"), 1e9)) : 0;
    p.dollars_size = num("dollars");
    p.setup = e.contains("setup") && e["setup"].is_string() ? e["setup"].get<std::string>() : "";
    p.reason = e.contains("reason") && e["reason"].is_string() ? e["reason"].get<std::string>() : "";
    p.status = "OPEN";
    out.push_back(p);
  }
  return out;
}

// A463: the decision's "adjust" list on the positions held (the old OSA's plan_adjust). A bad entry is written down and the rest
// of the decision stands: it never costs the day's plans
void HoldAi::adjust(HoldBook &book, const HoldStep &step) {
  if(!step.ai.contains("adjust") || step.ai["adjust"].is_null()) return;
  auto refuse = [&](const J &e, const std::string &why) {
    book.journal(J{{"type", "adjust"}, {"entry", e}, {"changed", J::object()}, {"not_taken", J::array({why})}}, step.now);
  };
  if(!step.ai["adjust"].is_array()) return refuse(step.ai["adjust"], "adjust is not a list");
  for(const J &e : step.ai["adjust"]) {
    if(!e.is_object() || !ticker_ok(e.value("ticker", J()))) {
      refuse(e, "no valid ticker");
      continue;
    }
    std::vector<std::string> ids;
    for(const auto &kv : book.state().positions) {
      const HoldPosition &p = kv.second;
      if(p.plan.symbol == e["ticker"].get<std::string>() && p.shares > 0 && !p.plan.manual && !p.selling_at_market()) ids.push_back(kv.first);
    }
    if(ids.empty()) refuse(e, "no position of the core's own to change");   // never the owner's manual ticket
    for(const std::string &id : ids) {
      if(step.rules >= 4) book.change(id, e, step.now);
      else book.adjust(id, e, step.now);
      // its targets are working since the open: placed again at the prices they have now (the stop: orders())
      if(step.rules >= 3) book.cancel_plan_targets(id, "the AI changed the position", step.now);
    }
  }
}

void HoldAi::sell_part(HoldBook &book, const HoldStep &step, const J &t) {
  auto num = [&](const char *k) { return t.contains(k) && t[k].is_number() && std::isfinite(t[k].get<double>()) ? t[k].get<double>() : 0.0; };
  auto refuse = [&](const std::string &why) { book.journal(J{{"type", "ai_not_taken"}, {"entry", t}, {"why", why}}, step.now); };
  if(!t.is_object() || !ticker_ok(t.value("ticker", J()))) return refuse("exit: no valid ticker");
  const bool shares = num("shares") > 0, part = num("part") > 0;
  if(!shares && !part && (given(t, "shares") || given(t, "part"))) return refuse("exit: shares or part is not a number over 0");
  double want = std::min(num("shares"), 1e9);
  std::vector<std::pair<std::string, Qty>> sell;
  for(const auto &kv : book.state().positions) {
    const HoldPosition &p = kv.second;
    if(p.plan.symbol != t["ticker"].get<std::string>() || p.shares <= 0 || p.selling_at_market()) continue;
    Qty n = p.shares;
    if(shares) n = std::min<Qty>(p.shares, static_cast<Qty>(want));
    else if(part) n = std::min<Qty>(p.shares, static_cast<Qty>(std::llround(std::min(num("part"), 1.0) * static_cast<double>(p.shares))));
    if(n < 1) continue;
    want -= static_cast<double>(n);
    sell.push_back({kv.first, n});
  }
  if(sell.empty()) return refuse("exit: nothing of it is held to sell");
  for(const auto &x : sell) {
    if(x.second >= book.state().positions.at(x.first).shares) book.set_exit(x.first, "the AI exited it", step.now, "now");
    else book.sell(x.first, "p" + std::to_string(step.now), OrderType::Market, x.second, 0, Purpose::Target, step.now);
  }
}

void HoldAi::on_open(HoldBook &book, const HoldStep &step, const std::vector<HoldPlan> &plans) {
  if(step.ai.is_object()) {
    std::set<std::string> exit, cancel;
    std::vector<J> sales;   // {"ticker", "shares" | "part"}: a part of a position
    if(step.ai.contains("exit") && step.ai["exit"].is_array())
      for(const J &t : step.ai["exit"]) {
        if(t.is_string()) exit.insert(t.get<std::string>());
        else if(step.rules >= 4) sales.push_back(t);
      }
    if(step.ai.contains("cancel") && step.ai["cancel"].is_array())
      for(const J &t : step.ai["cancel"])
        if(t.is_string()) cancel.insert(t.get<std::string>());
    std::vector<std::string> sell, drop;
    for(const auto &kv : book.state().positions) {
      const HoldPosition &p = kv.second;
      if(p.shares > 0 && exit.count(p.plan.symbol)) sell.push_back(kv.first);
      else if(!p.open && (exit.count(p.plan.symbol) || cancel.count(p.plan.symbol))) drop.push_back(kv.first);
    }
    for(const std::string &id : sell) book.set_exit(id, "the AI exited it", step.now, "now");
    for(const std::string &id : drop) book.retire(id, "the AI cancelled it", step.now);
    adjust(book, step);
    for(const J &t : sales) sell_part(book, step, t);
  }
  HoldRules::on_open(book, step, plans);
}

void HoldRules::on_open(HoldBook &book, const HoldStep &step, const std::vector<HoldPlan> &plans) {
  if(step.rules >= 3) return pass(book, step, plans);
  auto plan = by_id(plans);
  // waiting plans that can no longer be entered
  std::vector<std::pair<std::string, std::string>> retire;
  for(const auto &kv : book.state().positions) {
    const HoldPosition &p = kv.second;
    if(p.open) continue;
    auto it = plan.find(kv.first);
    if(step.plans_ok && it == plan.end()) {
      if(!p.plan.ai && !p.plan.manual) retire.push_back({kv.first, "the plan is gone from the model book"});
      else if(step.now > p.plan.entry_by) retire.push_back({kv.first, "buy-by passed"});
    } else if(step.plans_ok && it->second->closed_at(step.now))
      retire.push_back({kv.first, "the model closed the plan before the entry: " + it->second->close_reason});
    else if(step.now > p.plan.entry_by) retire.push_back({kv.first, "buy-by passed"});
  }
  for(auto &r : retire) book.retire(r.first, r.second, step.now);
  if(step.enabled) adopt(book, step, plans);   // an unreadable plan book: the owner's manual tickets only
  std::vector<std::string> ids;
  for(const auto &kv : book.state().positions) ids.push_back(kv.first);
  // A434: a plan the model ended since the last step (the night's plan run) buys no more, and what it held is sold
  // today, not a day later
  HoldStep today = step;
  if(step.rules >= 2 && step.plans_ok)
    for(const std::string &id : ids) {
      const HoldPosition &p = book.state().positions.at(id);
      auto it = plan.find(id);
      if(!p.open || p.plan.ai || p.plan.manual || it == plan.end() || !it->second->closed_at(step.now)) continue;
      today.no_adds.insert(id);
      if(p.shares > 0 && !p.selling_at_market() && sells_on_end(book.settings(), step, p, *it->second))
        book.set_exit(id, "the model ended the plan: " + it->second->close_reason, step.now, "now");
    }
  apply_stop_rule(book, step, ids);
  for(const std::string &id : ids) orders(book, today, id);
}

// The stop rule of the core's settings (read at this step): a waiting plan and a held one take it, until TAM's break-even
// move after Sell 1 owns the stop
void HoldRules::apply_stop_rule(HoldBook &book, const HoldStep &step, const std::vector<std::string> &ids) {
  for(const std::string &id : ids) {
    const HoldPosition &p = book.state().positions.at(id);
    if(breakeven_ && p.target_sold()) continue;
    const Px rule = hold_rule_stop(book.settings(), rule_ == StopRule::WeeklyClose, p.plan);
    Px want = step.rules >= 4 && p.ai_stop != 0 ? std::max<Px>(p.ai_stop, 0) : std::max(rule, p.ai_stop);
    if(want > 0 && want != p.stop)
      book.set_stop(id, want, std::string("stop_rule ") + stop_rule_name(hold_stop_rule(book.settings(), rule_ == StopRule::WeeklyClose, p.plan)),
                    step.now);
  }
}

void HoldRules::on_start(HoldBook &book, const HoldStep &step) {
  std::vector<std::string> ids;
  for(const auto &kv : book.state().positions)
    if(kv.second.shares > 0) ids.push_back(kv.first);
  apply_stop_rule(book, step, ids);
  for(const std::string &id : ids) orders(book, step, id);
}

// a price at or past the plan's stop: a new position would end at once
static bool stop_passed(const HoldPlan &p, Px price) {
  return p.stop > 0 && price > 0 && (p.is_short ? price >= p.stop : price <= p.stop);
}

// a weekly close past the stop (at the stop is not past it)
static bool past_stop(const HoldPosition &p, Px close) {
  return p.is_short() ? p.stop > 0 && close > p.stop : close < p.stop;
}

// why a position whose shares are all sold is over
static std::string sold_reason(const HoldPosition &p) {
  return !p.sold_by.empty() && p.sold_by[0] == 'p' ? std::string("the AI sold it in parts")
         : p.sold_by == "sl" ? "stop " + usd(p.stop) + " hit"
         : p.sold_by == "x" ? p.exiting
         : p.sold_by == "split" ? std::string("a reverse split left no whole share: paid in cash")
                                : "every target sold";
}

void HoldRules::pass(HoldBook &book, const HoldStep &step, const std::vector<HoldPlan> &plans) {
  auto plan = by_id(plans);
  std::vector<std::pair<std::string, std::string>> retire, exits;
  HoldStep today = step;
  for(const auto &kv : book.state().positions) {
    const HoldPosition &p = kv.second;
    auto it = plan.find(kv.first);
    const HoldPlan *bp = it == plan.end() ? nullptr : it->second;
    if(p.open && p.shares == 0) {
      retire.push_back({kv.first, sold_reason(p)});
    } else if(!p.open) {
      if(step.now > p.plan.entry_by) retire.push_back({kv.first, "buy-by passed"});
      else if(step.plans_ok && !p.plan.ai && !p.plan.manual && (!bp || bp->closed_at(step.now)))
        retire.push_back({kv.first, bp ? "the model closed the plan before the entry: " + bp->close_reason : "the plan is gone from the model book"});
    } else {
      if(step.plans_ok && bp && !p.plan.ai && !p.plan.manual && bp->closed_at(step.now)) today.no_adds.insert(kv.first);
      if(p.selling_at_market()) continue;
      std::string why = exit_reason(book, step, p, bp);
      if(!why.empty()) exits.push_back({kv.first, why});
    }
  }
  for(auto &r : retire) book.retire(r.first, r.second, step.now);
  for(auto &e : exits) book.set_exit(e.first, e.second, step.now, "now");
  for(const std::string &id : today.no_adds) book.cancel_plan_buys(id, "the model ended the plan: no more averaging down", step.now);
  if(step.enabled) adopt(book, step, plans);
  std::vector<std::string> ids;
  for(const auto &kv : book.state().positions) ids.push_back(kv.first);
  if(!step.enabled)
    for(const std::string &id : ids) book.cancel_plan_buys(id, "the core is off or halted: no entry or average-down buy", step.now);
  apply_stop_rule(book, step, ids);
  for(const std::string &id : ids) orders(book, today, id);
}

void HoldRules::adopt(HoldBook &book, const HoldStep &step, const std::vector<HoldPlan> &plans) {
  cal::Date start;
  bool has_start = !book.settings().start_day.empty() && cal::parse_date(book.settings().start_day, start);
  std::vector<const HoldPlan *> fresh;
  // A434: a plan that found every slot taken waits for one until its own buy-by time, also one an earlier version
  // skipped for good
  auto slot_skip = [&](const std::string &id) {
    auto it = book.state().skipped.find(id);
    const std::string end = " plans open already";
    return step.rules >= 2 && it != book.state().skipped.end() && it->second.size() > end.size() &&
           it->second.compare(it->second.size() - end.size(), end.size(), end) == 0;
  };
  for(const HoldPlan &p : plans)
    if(!book.mine(p.id) || (!p.ai && slot_skip(p.id))) fresh.push_back(&p);
  // oldest issue first, the higher score first on the same issue time (the old OSA adopt)
  std::stable_sort(fresh.begin(), fresh.end(), [](const HoldPlan *a, const HoldPlan *b) {
    return a->issued != b->issued ? a->issued < b->issued : a->score > b->score;
  });
  for(const HoldPlan *p : fresh) {
    if(!step.plans_ok && !p->manual) continue;
    if(p->issued > step.now || p->closed_at(step.now) || step.now > p->entry_by) continue;   // not (yet / any more) a plan to adopt
    if(has_start && !p->manual && cal::to_et(p->issued).date < start) continue;           // before the core's start
    // the owner's ticket is never held back by the plan count (the old OSA hold_trader.h adopt)
    if(step.capped && !p->manual && book.open_count() >= book.settings().max_open_plans) {
      const std::string why = std::to_string(book.settings().max_open_plans) + " plans open already";
      if(step.rules >= 2 && !p->ai)
        book.journal_once("wait|" + p->id, J{{"type", "wait"}, {"plan_id", p->id}, {"symbol", p->symbol}, {"why", why}, {"until", cal::et_iso(p->entry_by)}}, step.now);
      else book.skip(*p, why, step.now);   // an AI plan is for its day only
      continue;
    }
    if(step.rules >= 2 && stop_passed(*p, book.mark_of(p->symbol))) {   // broken: no slot for it
      if(own_rules(step, *p))
        book.journal_once("under|" + p->id, J{{"type", "ai_not_taken"}, {"plan_id", p->id}, {"symbol", p->symbol}, {"why", "the last price " + usd(book.mark_of(p->symbol)) + (p->is_short ? " is not under the plan's stop " : " is not over the plan's stop ") + usd(p->stop) + (p->is_short ? ": a short would be covered at once" : ": a buy would be sold at once")}}, step.now);
      continue;
    }
    bool held = false;
    for(const auto &kv : book.state().positions)
      if(kv.second.plan.symbol == p->symbol) held = true;
    if(held && step.capped) {   // one plan per ticker (the old OSA adopt); hold_ai in virtual makes its own calls (D18)
      book.skip(*p, "the ticker is held by another plan", step.now);
      continue;
    }
    book.state().skipped.erase(p->id);
    book.adopt(*p, step.now);
  }
}

void HoldRules::orders(HoldBook &book, const HoldStep &step, const std::string &id) {
  const HoldPosition &p = book.state().positions.at(id);
  const HoldSettings &s = book.settings();
  const std::string sym = p.plan.symbol;
  Px mark = book.mark_of(sym);
  // (rules 3: the day's orders are working already; only what is missing or changed is placed)
  if(!p.exiting.empty()) {
    if(const Order *x = book.working(id, "x")) {
      if(x->in.type == (p.exit_limit > 0 ? OrderType::Limit : OrderType::Market) && x->in.limit == p.exit_limit) return;
    }
    if(step.rules >= 3) book.cancel_plan_orders(id, "it sells: " + p.exiting, step.now);
    if(p.shares > 0 && p.exit_limit > 0) {   // the owner's limit sale: the stop protects the shares until it fills
      if(resting_stop(s, p.plan) && p.stop > 0) book.sell(id, "sl", OrderType::Stop, p.shares, p.stop, Purpose::Stop, step.now);
      book.sell(id, "x", OrderType::Limit, p.shares, p.exit_limit, Purpose::Exit, step.now);
    } else if(p.shares > 0) book.sell(id, "x", OrderType::Market, p.shares, 0, Purpose::Exit, step.now);
    return;
  }
  if(!p.open) {
    // under the plan's own stop the plan is broken: no entry (the old OSA: the position's stop at adoption)
    if(step.start || book.working(id, "e")) return;
    const bool own = own_rules(step, p.plan);
    if(!step.enabled || (mark <= 0 && !own) || (step.capped && s.min_price > 0 && mark < px(s.min_price)) || stop_passed(p.plan, mark)) return;
    // the AI's own limit as it gave it, also for a stock with no price here yet: it fills on the stock's own bars
    Px limit = own ? cents(p.plan.entry_high) : std::min(cents(p.plan.entry_high), padded(mark, s.buy_pad_pct));
    // the size: the AI plan's own (shares, else dollars); a rules plan averaging down: entry_weight of plan_dollars
    // (the old OSA hold_trader.h day_orders: the adds buy the rest); one entry only: the full plan_dollars (D44)
    double w = s.average_down && !p.plan.ai && !p.plan.manual ? p.plan.entry_weight : 1.0;
    Qty q = p.plan.shares > 0 ? p.plan.shares
            : p.plan.dollars_size > 0 ? shares_for(p.plan.dollars_size, 1.0, limit)
                                      : shares_for(s.plan_dollars, w, limit);
    q = book.sized(p.plan, q);
    if(q < 1) return;
    if(book.buy(id, "e", q, limit, step.now, step.capped) && resting_stop(s, p.plan) && p.stop > 0)
      book.sell(id, "sl", OrderType::Stop, q, p.stop, Purpose::Stop, step.now);
    return;
  }
  if(p.shares <= 0) return;
  // averaging down (the old OSA hold_trader.h day_orders): each add leg not filled yet is a DAY limit buy at its price
  // for its weight of plan_dollars, until Sell 1 fills; a level already far over the last price is not chased (the
  // limit over the last + buy_pad_pct). Off (average_down false): one entry per position.
  Qty pending = add_orders(book, step, id, mark, step.now);
  if(resting_stop(s, p.plan) && p.stop > 0) {
    // a stop that moved watches the 5-minute bar still open too, as the old OSA's (it reads the bars closed since its last look)
    if(const Order *o = book.working(id, "sl")) {
      if(o->in.stop != p.stop || o->in.qty < p.shares + pending) book.replace_stop(id, p.stop, step.now / 300 * 300, p.shares + pending);
    } else book.sell(id, "sl", OrderType::Stop, p.shares + pending, p.stop, Purpose::Stop, step.now);
  } else if(own_rules(step, p.plan)) book.cancel_plan_stop(id, "the AI has no resting stop on it", step.now);
  target_orders(book, step, id, mark, step.now);
}

void HoldRules::target_orders(HoldBook &book, const HoldStep &step, const std::string &id, Px mark, Ts from) {
  const HoldPosition &p = book.state().positions.at(id);
  const HoldSettings &s = book.settings();
  Qty left = p.shares;
  const auto &tg = p.plan.targets;
  const bool own = own_rules(step, p.plan);   // the AI's parts and prices as it gave them: its last target need not sell the rest
  for(size_t i = 0; i < tg.size(); i++) {
    std::string leg = "t" + std::to_string(i + 1);
    if(p.filled.count(leg) || tg[i].price <= 0) continue;
    if(const Order *o = book.working(id, leg)) {
      left -= o->in.qty;
      continue;
    }
    bool last = true;
    for(size_t j = i + 1; j < tg.size(); j++)
      if(!p.filled.count("t" + std::to_string(j + 1)) && tg[j].price > 0) last = false;
    if(own && tg[i].part < 1) last = false;
    Qty q = last ? left : static_cast<Qty>(std::llround(static_cast<double>(left) * tg[i].part));
    if(q < 1) continue;
    Px limit = cents(tg[i].price);
    if(mark > 0 && !own) limit = std::max(limit, padded(mark, -s.sell_pad_pct));   // already over it: sell near the last close
    if(book.sell(id, leg, OrderType::Limit, q, limit, Purpose::Target, from)) left -= q;
  }
}

Qty HoldRules::add_orders(HoldBook &book, const HoldStep &step, const std::string &id, Px last, Ts from) {
  const HoldPosition &p = book.state().positions.at(id);
  const HoldSettings &s = book.settings();
  Qty pending = 0;
  if(!step.enabled || step.start || step.no_adds.count(id) || !s.average_down || p.target_sold() || p.plan.ai || p.plan.manual || !p.exiting.empty()) return 0;
  for(size_t i = 0; i < p.plan.adds.size(); i++) {
    std::string leg = "a" + std::to_string(i + 1);
    if(p.filled.count(leg)) continue;
    bool working = false;
    for(const Order *o : book.open_orders(p.plan.symbol))
      if(o->in.side == Side::Buy && o->in.tag == leg) working = true;
    if(working) continue;
    Px limit = cents(p.plan.adds[i].price);
    if(last > 0 && limit > padded(last, s.buy_pad_pct)) continue;   // already far under it: no chase (the old OSA)
    Qty q = shares_for(s.plan_dollars, p.plan.adds[i].weight, limit);
    q = book.sized(p.plan, q);
    if(q >= 1 && book.buy(id, leg, q, limit, from, step.capped)) pending += q;
  }
  return pending;
}

// The model ended a held position's plan: does the position sell? A434 (H6): not when the plan was stopped on its own,
// tighter stop while the position works on the wider or disaster stop the core's settings chose: it keeps that stop,
// its targets and its time limits
bool HoldRules::sells_on_end(const HoldSettings &s, const HoldStep &step, const HoldPosition &pos, const HoldPlan &book_plan) const {
  if(!book_plan.ended_at(step.now)) return false;
  if(step.rules < 2 || book_plan.status != "STOPPED" || pos.plan.ai || pos.plan.manual) return true;
  return hold_stop_rule(s, rule_ == StopRule::WeeklyClose, pos.plan) == HoldStopRule::Plan;
}

bool HoldRules::resting_stop(const HoldSettings &s, const HoldPlan &p) const {
  if(p.ai) return p.stop_rule != "weekly_close";   // the AI's own choice (A468; before: its book's, written in the plan too)
  HoldStopRule r = hold_stop_rule(s, rule_ == StopRule::WeeklyClose, p);
  return rule_ == StopRule::DailyLow || r != HoldStopRule::Plan;   // FAM on its plan stop: the weekly close instead
}

void HoldRules::on_fill(HoldBook &book, const HoldStep &step, const HoldFill &f) {
  // Sell 1 filled: no more average-down buys (the old OSA: "Sell 1 filled: no more adds")
  const bool bought = f.fill.side == Side::Buy || f.fill.side == Side::Short;   // the entry, of a short its sale
  if(!bought && f.fill.tag == "t1") book.cancel_plan_buys(f.plan_id, "Sell 1 filled: no more averaging down", f.fill.t);
  if(step.rules >= 3 && step.intraday) {
    auto at = book.state().positions.find(f.plan_id);
    if(at == book.state().positions.end()) return;
    if(at->second.shares <= 0) {   // all of it is sold: nothing of the plan works on
      book.cancel_plan_orders(f.plan_id, "every share is sold", f.fill.t);
      return;
    }
    // shares bought: the targets work from the next bar, the entry's own day too, for all the shares held (the old OSA's
    // next trader cycle)
    if(bought && at->second.exiting.empty()) {
      book.cancel_plan_targets(f.plan_id, "more shares are held: the targets are placed again", f.fill.t);
      target_orders(book, step, f.plan_id, f.fill.price, f.fill.t + 300);
    }
  }
  // the entry filled on a 5-minute bar: its average-down legs work from the next bar (the old OSA places them at its next
  // trader cycle, the same day; on a daily bar they wait for the next morning). No chase: against the fill price.
  if(f.fill.side == Side::Buy && f.fill.tag == "e" && step.intraday && book.state().positions.count(f.plan_id))
    add_orders(book, step, f.plan_id, f.fill.price, f.fill.t + 300);
  if(!breakeven_ || f.fill.side != Side::Sell || f.fill.tag != "t1") return;
  auto it = book.state().positions.find(f.plan_id);
  if(it == book.state().positions.end() || it->second.shares <= 0 || !it->second.plan.breakeven_after) return;
  // the stop a hair over the average cost (the old OSA FEE 0.0005), up to the next cent
  Px avg = it->second.avg();
  Px be = cents_up(avg + (avg * 5 + 9999) / 10000);
  if(be > it->second.stop) {
    book.set_stop(f.plan_id, be, "Sell 1 filled: the stop to the cost", step.now);
    // the working stop order follows from the next bar (the old OSA's watch uses the new stop from its next pass)
    book.replace_stop(f.plan_id, be, f.fill.t + 300);
  }
}

// the old OSA's FAM check runs in its 15:50 trader cycle (hold_manager.cpp trader_cycle "15:50", hold_trader.h
// fam_stop_at "15:50"); its cycle starts at :20 seconds. On an early close day: 10 minutes before the close.
Ts HoldRules::weekly_check_at(const cal::Date &day) const {
  if(!weekly() || !last_trading_day_of_week(day)) return 0;
  return cal::from_et(day, std::min(950, cal::close_minute(day) - 10), 20);
}

void HoldRules::weekly_check(HoldBook &book, const HoldStep &, const std::string &symbol, Px last, Ts t) {
  std::vector<std::pair<std::string, Px>> hit;
  for(const auto &kv : book.state().positions) {
    const HoldPosition &p = kv.second;
    if(p.plan.symbol == symbol && p.open && p.shares > 0 && !p.selling_at_market() && last > 0 && past_stop(p, last) &&
       !resting_stop(book.settings(), p.plan))
      hit.push_back({kv.first, p.stop});
  }
  for(const auto &h : hit) {
    Qty n = book.state().positions.at(h.first).shares;
    book.cancel_plan_orders(h.first, "weekly close under the stop", t);
    book.set_exit(h.first, "weekly close " + usd(last) + (book.state().positions.at(h.first).is_short() ? " over the stop " : " under the stop ") + usd(h.second) + " (" + cal::hhmm(cal::to_et(t).minute) +
                               ", 5-minute bars)", t, "now");
    book.sell(h.first, "x", OrderType::Market, n, 0, Purpose::Exit, t);
  }
}

std::string HoldRules::exit_reason(const HoldBook &book, const HoldStep &step, const HoldPosition &p, const HoldPlan *bp) const {
  // out of the model's book (its top 10): sold (the old OSA), or kept on its own levels
  bool gone = step.plans_ok && !bp && !p.plan.ai && !p.plan.manual;
  if(gone && book.settings().sell_on_drop) return "the plan is gone from the model book";
  if(!gone && step.plans_ok && bp && sells_on_end(book.settings(), step, p, *bp)) return "the model ended the plan: " + bp->close_reason;
  if(step.now >= p.plan.max_hold) return "max hold " + cal::iso(cal::to_et(p.plan.max_hold).date) + " reached";
  if(p.plan.time_stop > 0 && step.now >= p.plan.time_stop && !p.target_sold())
    return "time stop " + cal::iso(cal::to_et(p.plan.time_stop).date) + ": no target sold";
  return "";
}

void HoldRules::on_close(HoldBook &book, const HoldStep &step, const std::vector<HoldPlan> &plans) {
  auto plan = by_id(plans);
  std::vector<std::pair<std::string, std::string>> retire, exits;
  for(const auto &kv : book.state().positions) {
    const HoldPosition &p = kv.second;
    auto it = plan.find(kv.first);
    if(p.open && p.shares == 0) {
      retire.push_back({kv.first, sold_reason(p)});
      continue;
    }
    if(!p.open) {
      if(step.now >= p.plan.entry_by) retire.push_back({kv.first, "buy-by passed"});
      else if(step.plans_ok && !p.plan.ai && !p.plan.manual && (it == plan.end() || it->second->closed_at(step.now)))
        retire.push_back({kv.first, it == plan.end() ? "the plan is gone from the model book"
                                                     : "the model closed the plan before the entry: " + it->second->close_reason});
      continue;
    }
    if(p.selling_at_market()) continue;
    std::string why = exit_reason(book, step, p, it == plan.end() ? nullptr : it->second);
    Px mark = book.mark_of(p.plan.symbol);
    if(why.empty() && weekly() && !resting_stop(book.settings(), p.plan) && !step.weekly_done.count(p.plan.symbol) &&
       last_trading_day_of_week(step.day) && mark > 0 && past_stop(p, mark))
      why = "weekly close " + usd(mark) + (p.is_short() ? " over the stop " : " under the stop ") + usd(p.stop);
    if(!why.empty()) exits.push_back({kv.first, why});
  }
  for(auto &r : retire) book.retire(r.first, r.second, step.now);
  for(auto &e : exits) book.set_exit(e.first, e.second, step.now);
}

}  // namespace osa
