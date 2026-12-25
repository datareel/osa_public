// SPDX-License-Identifier: GPL-3.0-or-later
#include "hold_book.h"

#include "audit.h"

#include <algorithm>

namespace osa {

static J money(Money m) { return J(dollars(m)); }

static bool opens(Side s) { return s == Side::Buy || s == Side::Short; }

bool HoldPosition::target_sold() const {
  for(const std::string &l : filled)
    if(!l.empty() && l[0] == 't') return true;
  return false;
}

std::string hold_check(const HoldSettings &s, const HoldState &st, Money working_buys, Money cost, bool capped) {
  if(cost <= 0) return "no shares";
  Money held = 0;
  for(const auto &kv : st.positions) held += kv.second.cost;
  if(capped && held + working_buys + cost > px(s.max_exposure) + PX_SCALE / 100)
    return "max_exposure " + J(s.max_exposure).dump() + " (held " + money(held).dump() + " + working buys " +
           money(working_buys).dump() + " + this " + money(cost).dump() + ")";
  if(cost > st.cash - working_buys)
    return "cash " + money(st.cash - working_buys).dump() + " (after working buys) under " + money(cost).dump();
  return "";
}

HoldBook::HoldBook(const HoldSettings &s) : s_(s) { st_.cash = px(s.virtual_cash); }

void HoldBook::journal(J rec, Ts now) {
  if(journal_.empty()) return;
  rec["time"] = cal::et_iso(now);
  append_jsonl(journal_, rec);
  audit::journal_event("", false, rec, now);   // order / fill / cancel / stop level of the scope's core (docs/audit.md)
}

void HoldBook::apply_settings(const HoldSettings &s, Ts now) {
  J a = hold_settings_json(s_), b = hold_settings_json(s);
  if(a == b) return;
  J changes = J::array();
  for(auto it = b.begin(); it != b.end(); ++it)
    if(a[it.key()] != it.value()) changes.push_back(J{{"key", "hold." + it.key()}, {"old", a[it.key()]}, {"new", it.value()}});
  Money diff = px(s.virtual_cash) - px(s_.virtual_cash);
  st_.cash += diff;
  s_ = s;
  journal(J{{"type", "config"}, {"changes", changes}, {"cash_moved", money(diff)}}, now);
}

bool HoldBook::mine(const std::string &id) const {
  if(st_.positions.count(id) || st_.skipped.count(id)) return true;
  for(const ClosedHold &c : st_.closed)
    if(c.plan_id == id) return true;
  return false;
}

void HoldBook::adopt(const HoldPlan &p, Ts now) {
  HoldPosition pos;
  pos.plan = p;
  pos.stop = p.stop;
  pos.adopted = cal::iso(cal::to_et(now).date);
  st_.positions[p.id] = pos;
  J rec{{"type", "adopt"}, {"plan_id", p.id}, {"symbol", p.symbol}, {"entry_high", dollars(p.entry_high)},
        {"stop", dollars(p.stop)}, {"entry_by", cal::et_iso(p.entry_by)}, {"score", p.score}};
  if(p.is_short) rec["position"] = "short", rec["borrow"] = borrow_words(p.borrow);
  journal(rec, now);
}

void HoldBook::skip(const HoldPlan &p, const std::string &why, Ts now) {
  st_.skipped[p.id] = why;
  journal(J{{"type", "skip"}, {"plan_id", p.id}, {"symbol", p.symbol}, {"why", why}}, now);
}

void HoldBook::retire(const std::string &id, const std::string &why, Ts now) {
  auto it = st_.positions.find(id);
  if(it == st_.positions.end()) return;
  const HoldPosition &p = it->second;
  ClosedHold c{id, p.plan.symbol, p.adopted, cal::iso(cal::to_et(now).date), why, p.invested, p.realized};
  c.entered = p.entered;
  c.setup = p.plan.setup;
  c.ai = p.plan.ai;
  c.rating = p.plan.rating;
  c.score = p.plan.score;
  c.bought = p.bought;
  c.is_short = p.is_short();
  c.borrow = p.plan.borrow;
  c.risk = p.plan.stop > 0 && p.plan.entry_high > 0 ? p.invested - p.invested / p.plan.entry_high * p.plan.stop : 0;
  if(c.is_short) c.risk = -c.risk;   // its stop is over the entry
  J rec{{"type", "retire"}, {"plan_id", id}, {"symbol", c.symbol}, {"why", why}, {"invested", money(c.invested)}, {"realized", money(c.realized)}};
  if(c.is_short) rec["position"] = "short", rec["borrow"] = borrow_words(c.borrow);
  journal(rec, now);
  st_.closed.push_back(c);
  cancel_plan_orders(id, why, now);   // a plan that is over leaves no order working
  st_.positions.erase(it);
  while(st_.closed.size() > 1000) st_.closed.erase(st_.closed.begin());
}

void HoldBook::set_stop(const std::string &id, Px stop, const std::string &why, Ts now) {
  auto it = st_.positions.find(id);
  if(it == st_.positions.end()) return;
  journal(J{{"type", "stop_level"}, {"plan_id", id}, {"symbol", it->second.plan.symbol}, {"old", dollars(it->second.stop)},
            {"new", dollars(stop)}, {"why", why}},
          now);
  it->second.stop = stop;
}

void HoldBook::adjust(const std::string &id, const J &want, Ts now) {
  auto it = st_.positions.find(id);
  if(it == st_.positions.end() || !want.is_object()) return;
  HoldPosition &p = it->second;
  J done = J::object(), left = J::array();
  auto price = [&](const J &v, Px &out) {   // whole cents
    if(!v.is_number() || !std::isfinite(v.get<double>()) || v.get<double>() <= 0 || v.get<double>() > 1e6) return false;
    out = (px(v.get<double>()) + 50) / 100 * 100;
    return out > 0;
  };
  auto given = [&](const char *k) { return want.contains(k) && !want[k].is_null(); };
  if(given("stop")) {
    Px s = 0;
    const Px last = mark_of(p.plan.symbol);
    if(!price(want["stop"], s)) left.push_back("stop: not a price");
    else if(s <= p.stop) left.push_back("stop: not above the current one (a stop is never widened)");
    else if(last > 0 && s >= last) left.push_back("stop: not under the last price");
    else {
      done["stop"] = J{{"old", dollars(p.stop)}, {"new", dollars(s)}};
      p.stop = p.ai_stop = s;
    }
  }
  if(given("targets")) {
    if(!want["targets"].is_array()) left.push_back("targets: not a list of prices");
    else {
      const J &w = want["targets"];
      const bool first = p.plan.targets.empty();
      std::vector<Px> add;
      for(size_t i = 0; i < w.size(); i++) {
        const std::string name = "target " + std::to_string(i + 1);
        Px t = 0;
        if(w[i].is_null()) continue;   // this one stays
        if(!price(w[i], t)) left.push_back(name + ": not a price");
        else if(first) add.push_back(t);
        else if(i >= p.plan.targets.size()) left.push_back(name + ": the plan has no such target");
        else if(p.filled.count("t" + std::to_string(i + 1))) left.push_back(name + ": already sold");
        else if(t > p.plan.targets[i].price) left.push_back(name + ": over the plan's");
        else if(t < p.plan.targets[i].price) {
          done[name] = J{{"old", dollars(p.plan.targets[i].price)}, {"new", dollars(t)}};
          p.plan.targets[i].price = t;
        }
      }
      std::sort(add.begin(), add.end());
      for(size_t i = 0; i < add.size(); i++) {   // a plan without targets takes its first ones: equal parts
        p.plan.targets.push_back(HoldTarget{add[i], 1.0 / static_cast<double>(add.size() - i)});
        done["target " + std::to_string(i + 1)] = J{{"old", nullptr}, {"new", dollars(add[i])}};
      }
    }
  }
  if(given("max_hold")) {
    cal::Date d;
    if(!want["max_hold"].is_string() || !cal::parse_date(want["max_hold"].get<std::string>(), d)) left.push_back("max_hold: not a day (YYYY-MM-DD)");
    else {
      Ts t = cal::from_et(d, 960);
      if(p.plan.max_hold > 0 && t >= p.plan.max_hold) left.push_back("max_hold: not before the plan's");
      else {
        done["max_hold"] = J{{"old", p.plan.max_hold > 0 ? J(cal::et_iso(p.plan.max_hold)) : J(nullptr)}, {"new", cal::et_iso(t)}};
        p.plan.max_hold = t;
      }
    }
  }
  J rec{{"type", "adjust"}, {"plan_id", id}, {"symbol", p.plan.symbol}, {"changed", done}, {"not_taken", left}};
  if(given("reason") && want["reason"].is_string()) rec["reason"] = want["reason"];
  journal(rec, now);
}

J HoldBook::change(const std::string &id, const J &want, Ts now) {
  auto it = st_.positions.find(id);
  if(it == st_.positions.end() || !want.is_object()) return J();
  HoldPosition &p = it->second;
  J done = J::object(), left = J::array();
  auto price = [](const J &v, Px &out) {   // whole cents
    if(!v.is_number() || !std::isfinite(v.get<double>()) || v.get<double>() <= 0 || v.get<double>() > 1e6) return false;
    out = (px(v.get<double>()) + 50) / 100 * 100;
    return out > 0;
  };
  auto given = [&](const char *k) { return want.contains(k) && !want[k].is_null(); };
  auto none = [&](const char *k) { return want[k].is_string() && want[k].get_ref<const std::string &>() == "none"; };
  auto shown = [](Px x) { return x > 0 ? J(dollars(x)) : J(nullptr); };
  if(given("stop")) {
    Px s = 0;
    const Px last = mark_of(p.plan.symbol);
    if(!none("stop") && !price(want["stop"], s)) left.push_back("stop: not a price or \"none\"");
    else if(s > 0 && last > 0 && (p.is_short() ? s <= last : s >= last))
      left.push_back(p.is_short() ? "stop: the stop of a short has to be over the last price (\"exit\" covers now)"
                                  : "stop: a sell stop has to be under the last price (\"exit\" sells now)");
    else {
      done["stop"] = J{{"old", shown(p.stop)}, {"new", shown(s)}};
      p.stop = s;
      p.ai_stop = s > 0 ? s : kNoStop;
    }
  }
  if(given("stop_check")) {
    const std::string r = hold_stop_check(want["stop_check"]);
    if(r.empty()) left.push_back("stop_check: not \"every_bar\" or \"week_end\"");
    else if(r != p.plan.stop_rule) {
      done["stop_check"] = want["stop_check"];
      p.plan.stop_rule = r;
    }
  }
  if(given("targets")) {
    std::vector<HoldTarget> fresh;
    bool ok = want["targets"].is_array();
    if(!ok) left.push_back("targets: not a list");
    else
      for(const J &t : want["targets"]) {
        HoldTarget x;
        x.part = 0;
        if(t.is_object()) x.part = t.contains("part") && !t["part"].is_null() ? (t["part"].is_number() ? t["part"].get<double>() : -1) : 1.0;
        if(!price(t.is_object() ? t.value("price", J()) : t, x.price) || !(x.part >= 0 && x.part <= 1) || (t.is_object() && x.part == 0)) {
          left.push_back("targets: " + t.dump() + " is not a target; they stay as they were");
          ok = false;
          break;
        }
        fresh.push_back(x);
      }
    if(ok) {
      for(size_t i = 0; i < fresh.size(); i++)   // prices alone: equal parts
        if(fresh[i].part == 0) fresh[i].part = 1.0 / static_cast<double>(fresh.size() - i);
      J before = J::array(), after = J::array();
      std::vector<HoldTarget> tg;   // a sold target keeps its place (its fill names it by number); 0: no target there
      size_t next = 0;
      for(size_t i = 0; i < p.plan.targets.size(); i++) {
        if(p.filled.count("t" + std::to_string(i + 1))) {
          tg.push_back(p.plan.targets[i]);
          continue;
        }
        if(p.plan.targets[i].price > 0) before.push_back(dollars(p.plan.targets[i].price));
        tg.push_back(next < fresh.size() ? fresh[next++] : HoldTarget{0, 1.0});
      }
      while(next < fresh.size()) tg.push_back(fresh[next++]);
      for(const HoldTarget &x : fresh) after.push_back(J{{"price", dollars(x.price)}, {"part", x.part}});
      while(!tg.empty() && tg.back().price <= 0) tg.pop_back();
      p.plan.targets = tg;
      done["targets"] = J{{"old", before}, {"new", after}};
    }
  }
  if(given("max_hold")) {
    cal::Date d;
    const J old = p.plan.max_hold > 0 && p.plan.max_hold < hold_no_end() ? J(cal::et_iso(p.plan.max_hold)) : J(nullptr);
    if(none("max_hold")) {
      done["max_hold"] = J{{"old", old}, {"new", nullptr}};
      p.plan.max_hold = hold_no_end();
    } else if(!want["max_hold"].is_string() || !cal::parse_date(want["max_hold"].get<std::string>(), d))
      left.push_back("max_hold: not a day (YYYY-MM-DD) or \"none\"");
    else {
      p.plan.max_hold = cal::from_et(d, 960);
      done["max_hold"] = J{{"old", old}, {"new", cal::et_iso(p.plan.max_hold)}};
    }
  }
  J rec{{"type", "adjust"}, {"plan_id", id}, {"symbol", p.plan.symbol}, {"changed", done}, {"not_taken", left}};
  if(given("reason") && want["reason"].is_string()) rec["reason"] = want["reason"];
  journal(rec, now);
  return J{{"changed", done}, {"not_taken", left}};
}

void HoldBook::set_exit(const std::string &id, const std::string &why, Ts now, const std::string &at, Px limit) {
  auto it = st_.positions.find(id);
  if(it == st_.positions.end() || it->second.selling_at_market()) return;   // a sale at a limit gives way to a later exit
  it->second.exiting = why;
  it->second.exit_limit = limit;
  J rec{{"type", "exit"}, {"plan_id", id}, {"symbol", it->second.plan.symbol}, {"why", why},
        {"shares", it->second.shares}, {"at", at}};
  if(limit > 0) rec["limit"] = dollars(limit);
  journal(rec, now);
}

// A439: paid on the ex date (the price falls by it that morning) to the shares bought before it; part of the position's
// result, and once per date
int HoldBook::apply_dividends(const std::vector<Dividend> &list, const cal::Date &day, Ts now) {
  int paid = 0;
  const std::string today = cal::iso(day);
  for(const Dividend &d : list)
    for(auto &kv : st_.positions) {
      HoldPosition &p = kv.second;
      if(p.plan.symbol != d.symbol || !dividend_due(p, d, today)) continue;
      Money v = static_cast<Money>(std::llround(d.rate * PX_SCALE * static_cast<double>(p.shares)));
      if(p.is_short()) v = -v;   // the borrower pays it
      p.dividends.push_back(d.ex_date);
      p.proceeds += v;
      p.realized += v;
      st_.cash += v;
      paid++;
      journal(J{{"type", "dividend"}, {"plan_id", kv.first}, {"symbol", d.symbol}, {"ex_date", d.ex_date}, {"rate", d.rate},
                {"shares", p.shares}, {"amount", money(v)}, {"cash_after", money(st_.cash)}},
              now);
    }
  return paid;
}

bool dividend_due(const HoldPosition &p, const Dividend &d, const std::string &today) {
  return p.shares > 0 && !p.entered.empty() && p.entered < d.ex_date && d.ex_date <= today &&
         std::find(p.dividends.begin(), p.dividends.end(), d.ex_date) == p.dividends.end();
}

int HoldBook::apply_splits(const std::vector<Split> &splits, const cal::Date &day, Ts now) {
  int changed = 0;
  const std::string today = cal::iso(day);
  for(const Split &s : splits) {
    if(!s.ok() || s.ex_date > today) continue;
    Px mark = mark_of(s.symbol);   // the last close: of before the split when the ex date is after the last step's day
    const bool old_mark = mark > 0 && st_.last_open < s.ex_date;
    if(old_mark) mark = split_px(mark, s);
    bool any = false;
    for(auto &kv : st_.positions) {
      HoldPosition &p = kv.second;
      if(p.plan.symbol != s.symbol) continue;
      bool plan = split_hold_plan(p.plan, s);
      if(plan) p.stop = split_px(p.stop, s);
      if(plan && p.ai_stop > 0) p.ai_stop = split_px(p.ai_stop, s);
      if(plan && p.exit_limit > 0) p.exit_limit = split_px(p.exit_limit, s);
      bool shares = p.shares > 0 && !p.entered.empty() && p.entered < s.ex_date &&
                    std::find(p.splits.begin(), p.splits.end(), s.ex_date) == p.splits.end();
      if(!plan && !shares) continue;
      any = true;
      changed++;
      J rec{{"type", "split"}, {"plan_id", kv.first}, {"symbol", s.symbol}, {"ex_date", s.ex_date}, {"new_rate", s.new_rate},
            {"old_rate", s.old_rate}, {"stop", dollars(p.stop)}};
      if(shares) {
        const Qty had = p.shares;
        double frac = 0;
        p.shares = split_qty(had, s, &frac);
        p.bought = std::max<Qty>(split_qty(p.bought, s), p.shares);
        p.splits.push_back(s.ex_date);
        if(frac > 0) {   // cash in place of the part of a share: a sale of that part at the new price
          Px at = mark > 0 ? mark : split_px(p.cost / had, s);
          Money v = static_cast<Money>(std::llround(static_cast<double>(at) * frac));
          Money removed = p.shares == 0 ? p.cost
                                        : static_cast<Money>(std::llround(static_cast<double>(p.cost) * frac / (static_cast<double>(p.shares) + frac)));
          if(p.is_short()) v = 2 * removed - v;
          p.cost -= removed;
          p.proceeds += v;
          p.realized += v - removed;
          st_.cash += v;
          rec["cash_for_fraction"] = money(v);
          if(p.shares == 0) p.sold_by = "split";
        }
        rec["shares_before"] = had;
        rec["shares_after"] = p.shares;
      }
      journal(rec, now);
    }
    for(auto &kv : st_.tickets)
      if(split_hold_plan(kv.second, s)) {
        any = true;
        changed++;
        journal(J{{"type", "split"}, {"plan_id", kv.first}, {"symbol", s.symbol}, {"ex_date", s.ex_date}, {"new_rate", s.new_rate},
                  {"old_rate", s.old_rate}, {"ticket", true}, {"shares_after", kv.second.shares}},
                now);
      }
    if(any && old_mark) st_.marks[s.symbol] = mark;
  }
  return changed;
}

Money HoldBook::working_buys() const {
  Money w = 0;
  for(const Order *o : broker_.open_orders())
    if(opens(o->in.side)) w += o->in.limit * o->in.qty;
  return w;
}

bool HoldBook::buy(const std::string &id, const std::string &leg, Qty qty, Px limit, Ts now, bool capped) {
  auto it = st_.positions.find(id);
  if(it == st_.positions.end() || qty <= 0 || limit <= 0) return false;
  std::string why = it->second.plan.manual ? std::string() : st_.owner.holds(it->second.plan.symbol, now, false);   // A485
  if(why.empty()) why = hold_check(s_, st_, working_buys(), limit * qty, capped);
  if(!why.empty()) {
    journal_once("refused|" + id + "|" + leg,
                 J{{"type", "refused"}, {"plan_id", id}, {"symbol", it->second.plan.symbol}, {"leg", leg}, {"qty", qty},
                   {"limit", dollars(limit)}, {"why", why}},
                 now);
    return false;
  }
  OrderIntent in;
  in.symbol = it->second.plan.symbol;
  in.side = it->second.is_short() ? Side::Short : Side::Buy;
  in.type = OrderType::Limit;
  in.qty = qty;
  in.limit = limit;
  in.purpose = Purpose::Entry;
  in.tag = leg;
  in.risk_stop = it->second.stop;
  std::uint64_t oid = broker_.submit(in, now);
  order_plan_[oid] = id;
  journal(J{{"type", "order"}, {"id", oid}, {"plan_id", id}, {"symbol", in.symbol}, {"side", side_name(in.side)}, {"kind", "LIMIT"},
            {"qty", qty}, {"limit", dollars(limit)}, {"leg", leg}},
          now);
  return true;
}

bool HoldBook::sell(const std::string &id, const std::string &leg, OrderType type, Qty qty, Px price, Purpose purpose, Ts now) {
  auto it = st_.positions.find(id);
  if(it == st_.positions.end() || qty <= 0) return false;
  OrderIntent in;
  in.symbol = it->second.plan.symbol;
  in.side = it->second.is_short() ? Side::Cover : Side::Sell;
  in.type = type;
  in.qty = qty;
  if(type == OrderType::Limit) in.limit = price;
  if(type == OrderType::Stop) in.stop = price;
  in.purpose = purpose;
  in.tag = leg;
  std::uint64_t oid = broker_.submit(in, now);
  order_plan_[oid] = id;
  J rec{{"type", "order"}, {"id", oid}, {"plan_id", id}, {"symbol", in.symbol}, {"side", side_name(in.side)}, {"kind", order_type_name(type)},
        {"qty", qty}, {"leg", leg}};
  if(type != OrderType::Market) rec["price"] = dollars(price);
  journal(rec, now);
  return true;
}

void HoldBook::cancel_all(Ts now, const std::string &why) {
  int n = 0;
  for(const Order *o : broker_.open_orders()) {
    std::uint64_t id = o->id;
    if(broker_.cancel(id)) n++;
  }
  if(n) journal(J{{"type", "cancel"}, {"orders", n}, {"why", why}}, now);
  broker_ = VirtualBroker();   // DAY orders: the next day starts with a fresh order list
  order_plan_.clear();
  st_.said.clear();
}

void HoldBook::cancel_plan_orders(const std::string &id, const std::string &why, Ts now) {
  int n = 0;
  for(const Order *o : broker_.open_orders()) {
    auto op = order_plan_.find(o->id);
    if(op != order_plan_.end() && op->second == id && broker_.cancel(o->id)) n++;
  }
  if(n) journal(J{{"type", "cancel"}, {"plan_id", id}, {"orders", n}, {"why", why}}, now);
}

const Order *HoldBook::working(const std::string &id, const std::string &leg) const {
  for(const Order *o : broker_.open_orders()) {
    auto op = order_plan_.find(o->id);
    if(op != order_plan_.end() && op->second == id && o->in.tag == leg) return o;
  }
  return nullptr;
}

void HoldBook::cancel_plan_targets(const std::string &id, const std::string &why, Ts now) {
  int n = 0;
  for(const Order *o : broker_.open_orders()) {
    auto op = order_plan_.find(o->id);
    if(op != order_plan_.end() && op->second == id && o->in.purpose == Purpose::Target && broker_.cancel(o->id)) n++;
  }
  if(n) journal(J{{"type", "cancel"}, {"plan_id", id}, {"orders", n}, {"why", why}}, now);
}

void HoldBook::cancel_plan_stop(const std::string &id, const std::string &why, Ts now) {
  const Order *o = working(id, "sl");
  if(o && broker_.cancel(o->id)) journal(J{{"type", "cancel"}, {"plan_id", id}, {"orders", 1}, {"why", why}}, now);
}

void HoldBook::cancel_plan_buys(const std::string &id, const std::string &why, Ts now) {
  int n = 0;
  for(const Order *o : broker_.open_orders()) {
    auto op = order_plan_.find(o->id);
    if(op != order_plan_.end() && op->second == id && opens(o->in.side) && broker_.cancel(o->id)) n++;
  }
  if(n) journal(J{{"type", "cancel"}, {"plan_id", id}, {"orders", n}, {"why", why}}, now);
}

void HoldBook::replace_stop(const std::string &id, Px stop, Ts from, Qty qty) {
  for(const Order *o : broker_.open_orders()) {
    auto op = order_plan_.find(o->id);
    if(op == order_plan_.end() || op->second != id || o->in.type != OrderType::Stop || opens(o->in.side)) continue;
    OrderIntent in = o->in;
    broker_.cancel(o->id);
    order_plan_.erase(op);
    auto it = st_.positions.find(id);
    in.qty = it == st_.positions.end() ? in.qty : std::max<Qty>(it->second.shares, 1);
    if(qty > 0) in.qty = qty;
    in.stop = stop;
    std::uint64_t oid = broker_.submit(in, from);
    order_plan_[oid] = id;
    journal(J{{"type", "order"}, {"id", oid}, {"plan_id", id}, {"symbol", in.symbol}, {"side", side_name(in.side)}, {"kind", "STOP"},
              {"qty", in.qty}, {"price", dollars(stop)}, {"leg", in.tag}, {"replaces", o->id}},
            from);
    return;
  }
}

std::vector<HoldFill> HoldBook::on_bar(const std::string &symbol, const Bar &bar) {
  std::vector<HoldFill> out;
  broker_.set_fill_rules(fills_);
  for(Fill f : broker_.on_bar(symbol, bar)) {
    auto op = order_plan_.find(f.order_id);
    if(op == order_plan_.end()) continue;
    auto it = st_.positions.find(op->second);
    if(it == st_.positions.end()) continue;
    HoldPosition &p = it->second;
    Ts now = f.t;
    if(opens(f.side)) {   // bought, or sold short: the money is spent, or set aside
      Money v = f.price * f.qty;
      p.shares += f.qty;
      p.cost += v;
      p.invested += v;
      p.bought += f.qty;
      st_.cash -= v;
      if(!p.open) {
        p.open = true;
        p.entered = cal::iso(cal::to_et(f.t).date);
      }
      p.filled.insert(f.tag);
    } else {
      // a stop or market sell sells every share held; a target at most what is left
      Qty n = (f.purpose == Purpose::Stop || f.purpose == Purpose::Exit) ? p.shares : std::min(f.qty, p.shares);
      if(n <= 0) {
        journal(J{{"type", "fill_void"}, {"id", f.order_id}, {"plan_id", op->second}, {"symbol", symbol}, {"leg", f.tag},
                  {"why", "no shares left (sold by an earlier order on this bar)"}},
                now);
        continue;
      }
      Money removed = n == p.shares ? p.cost : p.cost * n / p.shares;
      Money v = p.is_short() ? 2 * removed - f.price * n : f.price * n;
      p.shares -= n;
      p.cost -= removed;
      p.proceeds += v;
      p.realized += v - removed;
      st_.cash += v;
      p.filled.insert(f.tag);
      f.qty = n;
      if(p.shares == 0) p.sold_by = f.tag;
    }
    journal(J{{"type", "fill"}, {"id", f.order_id}, {"plan_id", op->second}, {"symbol", symbol}, {"side", side_name(f.side)},
              {"qty", f.qty}, {"price", dollars(f.price)}, {"leg", f.tag}, {"shares_after", p.shares},
              {"cash_after", money(st_.cash)}},
            now);
    out.push_back(HoldFill{op->second, f});
  }
  return out;
}

Px HoldBook::mark_of(const std::string &symbol) const {
  auto it = st_.marks.find(symbol);
  return it == st_.marks.end() ? 0 : it->second;
}

Money HoldBook::holdings_value() const {
  Money v = 0;
  for(const auto &kv : st_.positions) {
    const HoldPosition &p = kv.second;
    if(p.shares <= 0) continue;
    Px m = mark_of(p.plan.symbol);
    v += m > 0 ? p.value_at(m) : p.cost;
  }
  return v;
}

Money HoldBook::realized() const {
  Money r = 0;
  for(const ClosedHold &c : st_.closed) r += c.realized;
  for(const auto &kv : st_.positions) r += kv.second.realized;
  return r;
}

J HoldBook::equity_json() const {
  int open = 0, waiting = 0;
  Money cost = 0;
  for(const auto &kv : st_.positions) {
    if(kv.second.shares > 0) open++;
    else waiting++;
    cost += kv.second.cost;
  }
  return J{{"cash", money(st_.cash)},        {"holdings_value", money(holdings_value())}, {"equity", money(equity())},
           {"held_cost", money(cost)},       {"unrealized", money(holdings_value() - cost)},
           {"realized", money(realized())},  {"positions_open", open}, {"positions_waiting", waiting},
           {"closed", st_.closed.size()}};
}

std::string borrow_words(const std::string &b) {
  return (b == "easy" ? "easy to borrow" : b == "hard" ? "hard to borrow" : b == "no" ? "not borrowable" : "borrow not checked") + std::string(", no fee charged");
}

J hold_position_json(const HoldPosition &p) {
  J j{{"plan", hold_plan_json(p.plan)}, {"open", p.open},          {"shares", p.shares},     {"cost", p.cost},
           {"invested", p.invested},          {"proceeds", p.proceeds},  {"realized", p.realized}, {"stop", p.stop},
           {"adopted", p.adopted},            {"entered", p.entered},    {"filled", p.filled},     {"exiting", p.exiting},
           {"sold_by", p.sold_by},            {"bought", p.bought}};
  if(!p.splits.empty()) j["splits"] = p.splits;
  if(!p.dividends.empty()) j["dividends"] = p.dividends;
  if(p.exit_limit > 0) j["exit_limit"] = p.exit_limit;
  if(p.ai_stop != 0) j["ai_stop"] = p.ai_stop;
  return j;
}

J HoldBook::to_json() const {
  J pos = J::object(), closed = J::array(), orders = J::array();
  for(const auto &kv : st_.positions) pos[kv.first] = hold_position_json(kv.second);
  for(const ClosedHold &c : st_.closed) {
    J x{{"plan_id", c.plan_id}, {"symbol", c.symbol}, {"adopted", c.adopted}, {"closed", c.closed},
        {"reason", c.reason}, {"invested", c.invested}, {"realized", c.realized}};
    if(c.is_short) x["side"] = "short", x["borrow"] = c.borrow;
    if(c.ai) x["ai"] = J{{"entered", c.entered}, {"setup", c.setup}, {"risk", c.risk}};
    if(c.bought > 0 || !c.rating.empty())
      x["memory"] = J{{"entered", c.entered}, {"rating", c.rating}, {"score", c.score}, {"bought", c.bought}, {"risk", c.risk}};
    closed.push_back(x);
  }
  for(const Order *o : broker_.open_orders()) {
    auto op = order_plan_.find(o->id);
    orders.push_back(J{{"id", o->id}, {"plan_id", op == order_plan_.end() ? "" : op->second}, {"symbol", o->in.symbol},
                       {"side", side_name(o->in.side)}, {"type", order_type_name(o->in.type)}, {"qty", o->in.qty},
                       {"limit", o->in.limit}, {"stop", o->in.stop}, {"purpose", purpose_name(o->in.purpose)},
                       {"tag", o->in.tag}, {"placed", o->placed}});
    if(broker_.triggered(o->id)) orders.back()["triggered"] = true;   // A488: a stop touched outside the session sells at the next bar
  }
  J marks = J::object(), tickets = J::object();
  for(const auto &kv : st_.marks) marks[kv.first] = kv.second;
  for(const auto &kv : st_.tickets) tickets[kv.first] = hold_plan_json(kv.second);
  J fed = J::object();
  for(const auto &kv : st_.fed) fed[kv.first] = J::array({kv.second.first, kv.second.second});
  // money in the book is in 1/10000 dollar (integers, exact); "summary" is the same in dollars for people
  J out{{"version", 1},          {"units", "1/10000 dollar"}, {"steps", st_.steps},     {"last_open", st_.last_open},
           {"last_close", st_.last_close}, {"cash", st_.cash},  {"settings", hold_settings_json(s_)},
           {"positions", pos},      {"closed", closed},          {"skipped", st_.skipped}, {"marks", marks},
           {"orders", orders},      {"summary", equity_json()}, {"ai_day", st_.ai_day}, {"ai_cost", st_.ai_cost},
           {"tickets", tickets},    {"last_start", st_.last_start}, {"last_bars", st_.last_bars}, {"last_trade", st_.last_trade},
           {"fed", fed},            {"weekly_done", st_.weekly_done}, {"said", st_.said}, {"next_order", broker_.next_id()}};
  if(!st_.owner.none()) out["owner"] = st_.owner.to_json();
  return out;
}

bool HoldBook::from_json(const J &j, std::string *why) {
  auto bad = [&](const std::string &w) {
    if(why) *why = w;
    return false;
  };
  try {
    if(!j.is_object() || j.value("version", 0) != 1) return bad("not a version 1 hold book");
    HoldState st;
    HoldSettings s;
    std::vector<std::string> errs;
    if(!load_hold_settings(j.at("settings"), s, errs)) return bad("settings: " + errs.front());
    st.steps = j.at("steps").get<long long>();
    st.last_open = j.at("last_open").get<std::string>();
    st.last_close = j.at("last_close").get<std::string>();
    st.cash = j.at("cash").get<Money>();
    st.ai_day = j.value("ai_day", std::string());
    st.ai_cost = j.value("ai_cost", 0.0);
    if(j.contains("owner")) st.owner = OwnerControls::from_json(j["owner"]);
    st.last_start = j.value("last_start", std::string());   // a book from before A467 has none of these
    st.last_bars = j.value("last_bars", Ts(0));
    st.last_trade = j.value("last_trade", Ts(0));
    if(j.contains("fed"))
      for(auto it = j["fed"].begin(); it != j["fed"].end(); ++it) st.fed[it.key()] = {it.value().at(0).get<Ts>(), it.value().at(1).get<Px>()};
    st.weekly_done = j.value("weekly_done", std::set<std::string>());
    st.said = j.value("said", std::set<std::string>());
    for(auto it = j.at("positions").begin(); it != j.at("positions").end(); ++it) {
      const J &x = it.value();
      HoldPosition p;
      std::string w;
      if(!parse_hold_plan(x.at("plan"), p.plan, &w)) return bad("position " + it.key() + ": " + w);
      p.open = x.at("open").get<bool>();
      p.shares = x.at("shares").get<Qty>();
      p.cost = x.at("cost").get<Money>();
      p.invested = x.at("invested").get<Money>();
      p.proceeds = x.at("proceeds").get<Money>();
      p.realized = x.at("realized").get<Money>();
      p.stop = x.at("stop").get<Px>();
      p.adopted = x.at("adopted").get<std::string>();
      p.entered = x.at("entered").get<std::string>();
      for(const J &l : x.at("filled")) p.filled.insert(l.get<std::string>());
      p.exiting = x.at("exiting").get<std::string>();
      p.exit_limit = x.value("exit_limit", Px(0));
      p.ai_stop = x.value("ai_stop", Px(0));
      if(x.contains("dividends") && x["dividends"].is_array())
        for(const J &d : x["dividends"]) p.dividends.push_back(d.get<std::string>());
      p.sold_by = x.at("sold_by").get<std::string>();
      p.bought = x.value("bought", Qty(0));
      if(x.contains("splits") && x["splits"].is_array())   // a book from before A433 has none
        for(const J &d : x["splits"]) p.splits.push_back(d.get<std::string>());
      st.positions[it.key()] = p;
    }
    for(const J &c : j.at("closed")) {
      st.closed.push_back(ClosedHold{c.at("plan_id"), c.at("symbol"), c.at("adopted"), c.at("closed"), c.at("reason"),
                                     c.at("invested").get<Money>(), c.at("realized").get<Money>()});
      st.closed.back().is_short = c.value("side", std::string()) == "short";
      st.closed.back().borrow = c.value("borrow", std::string());
      if(c.contains("ai") && c["ai"].is_object()) {
        st.closed.back().ai = true;
        st.closed.back().entered = c["ai"].value("entered", std::string());
        st.closed.back().setup = c["ai"].value("setup", std::string());
        st.closed.back().risk = c["ai"].value("risk", Money(0));
      }
      if(c.contains("memory") && c["memory"].is_object()) {
        ClosedHold &b = st.closed.back();
        b.entered = c["memory"].value("entered", b.entered);
        b.rating = c["memory"].value("rating", std::string());
        b.score = c["memory"].value("score", 0.0);
        b.bought = c["memory"].value("bought", Qty(0));
        b.risk = c["memory"].value("risk", b.risk);
      }
    }
    for(auto it = j.at("skipped").begin(); it != j.at("skipped").end(); ++it) st.skipped[it.key()] = it.value().get<std::string>();
    for(auto it = j.at("marks").begin(); it != j.at("marks").end(); ++it) st.marks[it.key()] = it.value().get<Px>();
    if(j.contains("tickets") && j["tickets"].is_object())   // a book written before manual buy tickets has none
      for(auto it = j["tickets"].begin(); it != j["tickets"].end(); ++it) {
        HoldPlan t;
        std::string w;
        if(!parse_hold_plan(it.value(), t, &w)) return bad("ticket " + it.key() + ": " + w);
        st.tickets[it.key()] = t;
      }
    VirtualBroker b;
    std::map<std::uint64_t, std::string> op;
    for(const J &o : j.at("orders")) {
      Order ord;
      ord.id = o.at("id").get<std::uint64_t>();
      ord.in.symbol = o.at("symbol").get<std::string>();
      ord.in.side = side_of(o.at("side").get<std::string>());
      std::string t = o.at("type").get<std::string>();
      ord.in.type = t == "MARKET" ? OrderType::Market : t == "STOP" ? OrderType::Stop : OrderType::Limit;
      ord.in.qty = o.at("qty").get<Qty>();
      ord.in.limit = o.at("limit").get<Px>();
      ord.in.stop = o.at("stop").get<Px>();
      std::string pu = o.at("purpose").get<std::string>();
      ord.in.purpose = pu == "target" ? Purpose::Target : pu == "stop" ? Purpose::Stop : pu == "exit" ? Purpose::Exit : Purpose::Entry;
      ord.in.tag = o.at("tag").get<std::string>();
      ord.placed = o.at("placed").get<Ts>();
      b.restore(ord);
      if(o.value("triggered", false)) b.set_triggered(ord.id);
      op[ord.id] = o.at("plan_id").get<std::string>();
    }
    b.set_next_id(j.value("next_order", std::uint64_t(1)));   // a book from before A482 has none
    s_ = s;
    st_ = st;
    broker_ = b;
    order_plan_ = op;
    return true;
  } catch(const std::exception &e) {
    return bad(std::string("not a hold book: ") + e.what());
  }
}

}  // namespace osa
