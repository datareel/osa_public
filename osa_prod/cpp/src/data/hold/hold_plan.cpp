// SPDX-License-Identifier: GPL-3.0-or-later
#include "hold_plan.h"

#include <algorithm>
#include <cmath>
#include <map>

namespace osa::hdata {

bool active(const J &plan) {
  std::string s = sv(plan, "status");
  return s == "WAITING" || s == "OPEN";
}

Us when(const J &v) {
  if(!v.is_string()) return 0;
  auto t = parse(v.get<std::string>());
  return t ? *t : 0;
}

std::optional<Us> when_opt(const J &v) {
  if(!v.is_string() || v.get<std::string>().empty()) return std::nullopt;
  return parse(v.get<std::string>());
}

std::string fmt_time(const J &v, bool date_only) {
  auto t = when_opt(v);
  if(!t) return "";
  return date_only ? strf(*t, "%a %b %d %Y") : strf(*t, "%a %b %d %Y %H:%M ET");
}

std::string px(double v) { return std::fabs(v) >= 1 ? commas(fixed(v, 2)) : fixed(v, 4); }

namespace {
int level_rank(const std::string &lv) { return lv == "WATCH" ? 1 : lv == "TRIM" ? 2 : lv == "SELL" ? 3 : 0; }
double d(const J &plan, const char *k) { return plan[k].get<double>(); }

void event(J &plan, Us t, const std::string &kind, const std::string &text, std::optional<double> price = std::nullopt) {
  J e = J::object();
  e["time"] = iso(t);
  e["kind"] = kind;
  e["text"] = text;
  e["price"] = price ? J(*price) : J();
  plan["events"].push_back(e);
}

void fill(J &plan, const std::string &label, double price, double weight, Us t) {
  plan["cost"] = d(plan, "cost") + weight * price;
  plan["filled_weight"] = d(plan, "filled_weight") + weight;
  plan["held"] = d(plan, "held") + weight;
  if(sv(plan, "status") == "WAITING") {
    plan["status"] = "OPEN";
    plan["entered"] = iso(t);
  }
  event(plan, t, "buy", label + ": bought " + pctf(weight, 0) + " of the full size at " + px(price), price);
}

double sell(J &plan, const std::string &label, double price, double part, Us t) {
  double held = d(plan, "held");
  double qty = held * part;
  held -= qty;
  if(held < 1e-9) held = 0.0;
  plan["held"] = held;
  plan["proceeds"] = d(plan, "proceeds") + qty * price;
  event(plan, t, "sell", label + ": sold " + pctf(part, 0) + " of the holding (" + pctf(qty, 0) + " of the full size) at " + px(price), price);
  return qty;
}
}  // namespace

std::optional<double> average_cost(const J &plan) {
  double fw = d(plan, "filled_weight");
  if(fw > 0) return d(plan, "cost") / fw;
  return std::nullopt;
}

J result(const J &plan, std::optional<double> mark) {
  double cost = d(plan, "cost");
  if(cost <= 0) return J();
  double m;
  if(mark) m = *mark;
  else {
    const J &cp = plan["close_price"];
    m = cp.is_number() ? cp.get<double>() : 0.0;
  }
  return (d(plan, "proceeds") + d(plan, "held") * m) / cost - 1;
}

bool any_hit(const J &plan) {
  for(const auto &t : plan["targets"])
    if(!t["hit"].is_null() && truthy(t["hit"])) return true;
  return false;
}

void close(J &plan, const std::string &reason, std::optional<double> price, Us t, const std::string &status) {
  if(d(plan, "held") > 0 && price) sell(plan, reason, *price, 1.0, t);
  plan["status"] = status;
  plan["closed"] = iso(t);
  plan["close_reason"] = reason;
  plan["close_price"] = price ? J(*price) : J();
  plan["result_pct"] = price ? result(plan, price) : result(plan);
  event(plan, t, "close", reason, price);
}

J new_plan(const std::string &model, const std::string &product, Us now, double price, const J &row, const Levels &lv) {
  J p = J::object();
  p["id"] = model + "-" + product + "-" + strf(now, "%Y%m%d%H%M");
  p["model"] = model;
  p["product"] = product;
  p["name"] = truthy(jget(row, "Name")) ? row["Name"] : J("");
  p["issued"] = iso(now);
  p["issued_price"] = price;
  p["score"] = num_j(jget(row, "Score"));
  p["rating"] = truthy(jget(row, "Rating")) ? row["Rating"] : J("");
  p["reasons"] = truthy(jget(row, "Reasons")) ? row["Reasons"] : J("");
  p["entry_low"] = lv.entry_low;
  p["entry_high"] = lv.entry_high;
  p["entry_by"] = iso(lv.entry_by);
  p["entry_weight"] = lv.entry_weight;
  J adds = J::array();
  for(const auto &a : lv.adds)
    adds.push_back(J{{"label", std::get<0>(a)}, {"price", std::get<1>(a)}, {"weight", std::get<2>(a)}, {"filled", nullptr}});
  p["adds"] = adds;
  p["stop"] = lv.stop;
  p["stop_rule"] = lv.stop_rule;
  p["stop_text"] = lv.stop_text;
  J tg = J::array();
  for(const auto &t : lv.targets)
    tg.push_back(J{{"label", std::get<0>(t)}, {"price", std::get<1>(t)}, {"part", std::get<2>(t)}, {"eta", iso(std::get<3>(t))}, {"hit", nullptr}});
  p["targets"] = tg;
  p["runner"] = lv.runner;
  p["time_stop"] = lv.time_stop ? J(iso(*lv.time_stop)) : J();
  p["time_stop_text"] = lv.time_stop_text;
  p["max_hold"] = iso(lv.max_hold);
  J rv = J::array();
  for(Us r : lv.reviews) rv.push_back(iso(r));
  p["reviews"] = rv;
  p["breakeven_after"] = lv.breakeven_after;
  J nt = J::array();
  for(const auto &n : lv.notes) nt.push_back(n);
  p["notes"] = nt;
  p["meta"] = lv.meta;
  p["cooldown_days"] = lv.cooldown_days;
  p["status"] = "WAITING";
  p["entered"] = nullptr;
  p["current_stop"] = lv.stop;
  p["held"] = 0.0;
  p["filled_weight"] = 0.0;
  p["cost"] = 0.0;
  p["proceeds"] = 0.0;
  p["events"] = J::array();
  p["warnings"] = J::object();
  p["checked"] = iso(now);
  p["closed"] = nullptr;
  p["close_reason"] = "";
  p["close_price"] = nullptr;
  p["result_pct"] = nullptr;
  event(p, now, "issued", "Plan issued at " + px(price), price);
  if(price <= lv.entry_high) fill(p, "Entry", price, lv.entry_weight, now);
  return p;
}

bool one_bar(J &plan, Us t, double open, double high, double low) {
  if(sv(plan, "status") == "WAITING") {
    if(t > when(plan["entry_by"])) {
      close(plan, "Expired: the entry zone was not reached by the buy-by time", std::nullopt, when(plan["entry_by"]), "EXPIRED");
      return false;
    }
    if(low <= d(plan, "entry_high")) fill(plan, "Entry", std::min(d(plan, "entry_high"), open), d(plan, "entry_weight"), t);
  }
  if(sv(plan, "status") != "OPEN") return true;
  if(!any_hit(plan))
    for(auto &add : plan["adds"])
      if(add["filled"].is_null() && low <= add["price"].get<double>()) {
        add["filled"] = iso(t);
        fill(plan, add["label"].get<std::string>(), std::min(add["price"].get<double>(), open), add["weight"].get<double>(), t);
      }
  if(sv(plan, "stop_rule") == "low" && low <= d(plan, "current_stop")) {
    double cs = d(plan, "current_stop");
    close(plan, "Stop hit at " + px(cs), std::min(cs, open), t, "STOPPED");
    return false;
  }
  int i = 0;
  for(auto &target : plan["targets"]) {
    i++;
    if(target["hit"].is_null() && high >= target["price"].get<double>()) {
      target["hit"] = iso(t);
      sell(plan, target["label"].get<std::string>(), std::max(target["price"].get<double>(), open), target["part"].get<double>(), t);
      const J &be = plan["breakeven_after"];
      if(be.is_number() && be.get<double>() == i) {
        double stop = *average_cost(plan) * (1 + 2 * FEE);
        if(stop > d(plan, "current_stop")) {
          plan["current_stop"] = stop;
          event(plan, t, "stop", "Stop raised to break-even " + px(stop) + " after " + target["label"].get<std::string>(), stop);
        }
      }
    }
  }
  if(d(plan, "held") <= 0 && d(plan, "filled_weight") > 0) {
    close(plan, "Every sell point reached", std::nullopt, t, "CLOSED");
    return false;
  }
  return true;
}

namespace {
// the stock could trade in the regular session between a and b
bool session_between(Us a, Us b) {
  for(int64_t day = et_day(a); day <= et_day(b); day++)
    if(is_trading_day(day) && std::max(a, from_wall(day, 9, 30)) < std::min(b, close_at(day))) return true;
  return false;
}
}  // namespace

Us bars_since(const J &plan) {
  Us checked = when(plan["checked"]);
  const J &meta = jget(plan, "meta");
  auto to = meta.is_object() ? when_opt(jget(meta, "bars_to")) : std::nullopt;
  return to ? std::min(checked, *to) : checked;
}

void track(J &plan, const std::vector<HBar> &bars, Us now) {
  if(!active(plan)) return;
  Us checked = bars_since(plan), issued = when(plan["issued"]);
  // A441: the bars can be behind the clock (a late or failed read). "checked" moved to now all the same, and the hours
  // not read were never looked at: a stop or a target touched in them was not seen. The time the bars reach is kept
  // while they are behind, and the next run reads from there
  Us reach = checked;
  for(const auto &b : bars) reach = std::max(reach, bar_end(b.t));
  if(!plan.contains("meta") || !plan["meta"].is_object()) plan["meta"] = J::object();
  if(reach < now && session_between(reach, now)) plan["meta"]["bars_to"] = iso(reach);
  else plan["meta"].erase("bars_to");
  for(const auto &b : bars) {
    if(bar_end(b.t) <= checked || b.t < issued) continue;
    if(!one_bar(plan, b.t, b.o, b.h, b.l)) break;
  }
  plan["checked"] = iso(now);
}

void weekly_stop(J &plan, const std::vector<std::pair<int64_t, double>> &weekly) {
  if(sv(plan, "status") != "OPEN" || sv(plan, "stop_rule") != "weekly_close" || weekly.empty()) return;
  Us entered = when(plan["entered"]), checked = when(plan["checked"]);
  for(const auto &w : weekly) {
    Us t = close_at(w.first);
    if(t <= entered || t <= checked - 8 * DAY_US) continue;
    double cs = d(plan, "current_stop");
    if(w.second < cs) {
      close(plan, "Weekly close " + px(w.second) + " below the stop " + px(cs), w.second, t, "STOPPED");
      return;
    }
  }
}

void apply_warnings(J &plan, const std::vector<Warning> &warnings, Us now, double price) {
  if(!active(plan)) return;
  J old = plan.contains("warnings") && plan["warnings"].is_object() ? plan["warnings"] : J::object();
  J current = J::object();
  auto entered = when_opt(plan["entered"]);
  for(const auto &w : warnings) {
    if(sv(plan, "status") == "WAITING" && w.level == "TRIM") continue;
    if(entered && w.time && *w.time <= *entered) continue;
    std::string since;
    if(old.contains(w.code) && old[w.code].is_object() && truthy(jget(old[w.code], "since"))) since = old[w.code]["since"].get<std::string>();
    else since = iso(w.time ? *w.time : now);
    current[w.code] = J{{"level", w.level}, {"text", w.text}, {"since", since}};
    if(!old.contains(w.code)) event(plan, *parse(since), "warning", w.level + ": " + w.text, w.price);
  }
  plan["warnings"] = current;
  const J *sw = nullptr;
  std::string sw_code;
  for(auto it = current.begin(); it != current.end(); ++it)
    if(it.value()["level"] == "SELL") {
      sw = &it.value();
      sw_code = it.key();
      break;
    }
  if(!sw) return;
  std::string text = (*sw)["text"].get<std::string>();
  if(sv(plan, "status") == "WAITING") {
    close(plan, "Cancelled before the entry: " + text, std::nullopt, now, "CANCELLED");
    return;
  }
  std::optional<double> p;
  for(const auto &w : warnings)
    if(w.code == sw_code) {
      p = w.price;
      break;
    }
  if(p && !std::isfinite(*p)) p.reset();
  Us t = *parse((*sw)["since"].get<std::string>());
  Us last = t;
  bool any = false;
  for(const auto &e : plan["events"]) {
    Us et = when(e["time"]);
    if(!any || et > last) {
      last = et;
      any = true;
    }
  }
  if(!p || t < last) {
    t = now;
    p = price;
  }
  close(plan, "Sell signal: " + text, p, t, "SOLD");
}

void time_checks(J &plan, Us now, double price) {
  std::string st = sv(plan, "status");
  if(st == "WAITING" && now > when(plan["entry_by"])) {
    close(plan, "Expired: the entry zone was not reached by the buy-by time", std::nullopt, when(plan["entry_by"]), "EXPIRED");
  } else if(st == "OPEN") {
    auto stop_at = when_opt(plan["time_stop"]);
    if(stop_at && now >= *stop_at && !any_hit(plan))
      close(plan, "Time stop: " + plan["targets"][0]["label"].get<std::string>() + " not reached by " + fmt_time(plan["time_stop"]), price, now, "SOLD");
    else if(now >= when(plan["max_hold"]))
      close(plan, "Max hold reached (" + fmt_time(plan["max_hold"], true) + ")", price, now, "SOLD");
  }
}

bool split_due(const J &plan, const Split &s) {
  if(!s.ok() || !active(plan) || sv(plan, "product") != s.symbol || strf(when(plan["issued"]), "%Y-%m-%d") >= s.ex_date) return false;
  if(plan.contains("splits") && plan["splits"].is_array())
    for(const auto &d : plan["splits"])
      if(d == s.ex_date) return false;
  return true;
}

void split_plan(J &plan, const Split &s, Us now) {
  if(!split_due(plan, s)) return;
  auto scale = [&](J &o, const char *k) {
    if(o.contains(k) && o[k].is_number()) o[k] = split_price(o[k].get<double>(), s);
  };
  for(const char *k : {"issued_price", "entry_low", "entry_high", "stop", "current_stop", "cost", "proceeds"}) scale(plan, k);
  for(const char *k : {"adds", "targets"})
    if(plan.contains(k) && plan[k].is_array())
      for(auto &x : plan[k]) scale(x, "price");
  if(plan.contains("meta") && plan["meta"].is_object()) scale(plan["meta"], "last_price");
  if(!plan.contains("splits") || !plan["splits"].is_array()) plan["splits"] = J::array();
  plan["splits"].push_back(s.ex_date);
  event(plan, now, "split", "Stock split " + gfmt(s.new_rate) + " for " + gfmt(s.old_rate) + " on " + s.ex_date +
                                ": every price of the plan is at the new scale; earlier events keep the prices of their day");
}

std::pair<std::string, std::string> action(const J &plan, std::optional<double> price) {
  std::string st = sv(plan, "status");
  if(!(st == "WAITING" || st == "OPEN")) {
    const J &res = plan["result_pct"];
    std::string tail = res.is_number() ? " Result " + pctf(res.get<double>(), 1, true) + "." : "";
    return {st, plan["close_reason"].get<std::string>() + " (" + fmt_time(plan["closed"]) + ")." + tail};
  }
  std::string worst;
  int wr = -1;
  for(auto it = plan["warnings"].begin(); it != plan["warnings"].end(); ++it) {
    std::string lv = it.value()["level"].get<std::string>();
    if(level_rank(lv) > wr) {
      wr = level_rank(lv);
      worst = lv;
    }
  }
  if(st == "WAITING") {
    std::string zone = px(d(plan, "entry_low")) + " to " + px(d(plan, "entry_high"));
    if(price && *price <= d(plan, "entry_high"))
      return {"BUY NOW", "In the buy zone (" + zone + "): buy " + pctf(d(plan, "entry_weight"), 0) + " of the full size by " + fmt_time(plan["entry_by"]) + "."};
    return {"WAIT FOR ENTRY", "Buy " + pctf(d(plan, "entry_weight"), 0) + " of the full size in the zone " + zone + " by " + fmt_time(plan["entry_by"]) +
                                  "; skip the trade if it is not reached by then."};
  }
  const J *nxt = nullptr;
  for(const auto &t : plan["targets"])
    if(t["hit"].is_null()) {
      nxt = &t;
      break;
    }
  auto avg = average_cost(plan);
  std::string held = (avg && *avg != 0) ? "Holding " + pctf(d(plan, "held"), 0) + " of the full size at an average " + px(*avg) : "Holding";
  if(worst == "TRIM") return {"TRIM", held + ". Take some profit: sell about a third of what you hold now (see the warnings)."};
  std::string step;
  if(nxt)
    step = "next: sell " + pctf((*nxt)["part"].get<double>(), 0) + " of the holding at " + px((*nxt)["price"].get<double>()) + " (" +
           (*nxt)["label"].get<std::string>() + ", around " + fmt_time((*nxt)["eta"], true) + ")";
  else step = truthy(jget(plan, "runner")) ? "the rest rides: " + py_str(plan["runner"]) : "every sell point reached";
  std::string stop = "stop " + px(d(plan, "current_stop")) + (sv(plan, "stop_rule") == "weekly_close" ? " on a weekly close" : "");
  return {"HOLD", held + "; " + step + "; " + stop + "."};
}

J load_book(const std::string &path, std::string *why) {
  J book = J{{"active", J::object()}, {"closed", J::array()}, {"cooldown", J::object()}};
  std::string text;
  if(!read_file(path, text)) return book;
  try {
    J data = py_loads(text);
    if(!data.is_object() || !data.contains("active") || !data["active"].is_object()) throw std::runtime_error("no \"active\" plans");
    for(const char *k : {"active", "closed", "cooldown"})
      if(data.contains(k) && data[k].type() == book[k].type()) book[k] = data[k];
  } catch(const std::exception &e) {
    if(why) *why = std::string("unreadable plan book ") + path + ": " + e.what();
  }
  return book;
}

std::string book_text(J &book) {
  if(book["closed"].size() > KEEP_CLOSED) {
    J c = J::array();
    for(size_t i = 0; i < KEEP_CLOSED; i++) c.push_back(book["closed"][i]);
    book["closed"] = c;
  }
  return py_dumps(clean_for_json(book), 1);
}

void retire(J &book, Us now) {
  std::vector<std::string> done;
  for(auto it = book["active"].begin(); it != book["active"].end(); ++it)
    if(!active(it.value())) done.push_back(it.key());
  for(const auto &k : done) {
    J plan = book["active"][k];
    book["active"].erase(k);
    J closed = J::array();
    closed.push_back(plan);
    for(auto &c : book["closed"]) closed.push_back(c);
    book["closed"] = closed;
    std::string st = sv(plan, "status");
    if(st == "STOPPED" || st == "SOLD" || st == "CANCELLED") {
      double cd = plan.contains("cooldown_days") && plan["cooldown_days"].is_number() ? plan["cooldown_days"].get<double>() : 3.0;
      book["cooldown"][sv(plan, "product")] = iso(now + static_cast<Us>(std::llround(cd * 86400.0 * 1e6)));
    }
  }
  J keep = J::object();
  for(auto it = book["cooldown"].begin(); it != book["cooldown"].end(); ++it) {
    auto u = when_opt(it.value());
    if(u && *u > now) keep[it.key()] = it.value();
  }
  book["cooldown"] = keep;
}

bool cooling(const J &book, const std::string &product, Us now) {
  if(!book["cooldown"].contains(product)) return false;
  auto u = when_opt(book["cooldown"][product]);
  return u && *u > now;
}

}  // namespace osa::hdata
