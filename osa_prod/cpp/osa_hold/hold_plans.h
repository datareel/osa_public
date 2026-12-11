/*
Copyright (c) 2022-2026 DataReel Software Development

This program is free software: you can redistribute it and/or modify
it under the terms of the GNU General Public License as published by
the Free Software Foundation, either version 3 of the License, or
(at your option) any later version, with the additional terms in the
NOTICE file.

This program is distributed in the hope that it will be useful,
but WITHOUT ANY WARRANTY; without even the implied warranty of
MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the GNU
General Public License for more details.

You should have received a copy of the GNU General Public License
along with this program. If not, see <https://www.gnu.org/licenses/>.

NOT FINANCIAL ADVICE: for data analysis only; see NOTICE.
*/
// SPDX-License-Identifier: GPL-3.0-or-later

// hold_plans.h: the swing / long hold plans in C++ (osa_public python/osa_hold/osa_hold/plans.py; the Python stays
// the development version and the reference): creation, hour by hour tracking, warnings, time limits, the plan book.
// A plan is the same JSON object the Python keeps (key order included), so the plan books are byte for byte the
// same.
//
// NOTICE: Rules based estimate from public market data. It is not financial advice.

#ifndef OSA_HOLD_PLANS_H
#define OSA_HOLD_PLANS_H

#include <algorithm>
#include <functional>
#include <vector>

#include "hold_fmt.h"
#include "hold_time.h"

namespace hold {

inline const double FEE = 0.0005;
inline const size_t KEEP_CLOSED = 300;
inline int level_rank(const std::string &lv) { return lv == "WATCH" ? 1 : lv == "TRIM" ? 2 : lv == "SELL" ? 3 : 0; }
inline bool active(const J &plan) { std::string s = sv(plan, "status"); return s == "WAITING" || s == "OPEN"; }

inline Ts when(const J &v) { auto t = parse(v.get<std::string>()); return t ? *t : 0; }
inline std::optional<Ts> when_opt(const J &v) {
  if(!v.is_string() || v.get<std::string>().empty()) return std::nullopt;
  return parse(v.get<std::string>());
}
// '2026-10-30T16:00:00-04:00' -> 'Fri Oct 30 2026 16:00 ET'
inline std::string fmt_time(const J &v, bool date_only = false) {
  auto t = when_opt(v);
  if(!t) return "";
  return date_only ? strf(*t, "%a %b %d %Y") : strf(*t, "%a %b %d %Y %H:%M ET");
}
// a price in the plan texts: 2 decimals (4 under $1)
inline std::string px(double v) { return std::fabs(v) >= 1 ? commas(fixed(v, 2)) : fixed(v, 4); }

// ---- levels (from the model)
struct Levels {
  double entry_low = 0, entry_high = 0, entry_weight = 0.5, stop = 0;
  Ts entry_by = 0, max_hold = 0;
  std::optional<Ts> time_stop;
  std::vector<std::tuple<std::string, double, double>> adds;              // label, price, weight
  std::string stop_rule = "low", stop_text, time_stop_text;
  std::vector<std::tuple<std::string, double, double, Ts>> targets;      // label, price, part, eta
  J runner;                                                               // text or null
  std::vector<Ts> reviews;
  J breakeven_after;                                                      // sell point number or null
  std::vector<std::string> notes;
  J meta = J::object();
  double cooldown_days = 3;
  bool ok = true;
};

inline void event(J &plan, Ts t, const std::string &kind, const std::string &text, std::optional<double> price = std::nullopt) {
  J e = J::object();
  e["time"] = iso(t); e["kind"] = kind; e["text"] = text; e["price"] = price ? J(*price) : J();
  plan["events"].push_back(e);
}

inline std::optional<double> average_cost(const J &plan) {
  double fw = plan["filled_weight"].get<double>();
  if(fw > 0) return plan["cost"].get<double>() / fw;
  return std::nullopt;
}

// gain on the dollars put in: realized sales plus what is held at mark (the close price if closed)
inline J result(const J &plan, std::optional<double> mark = std::nullopt) {
  double cost = plan["cost"].get<double>();
  if(cost <= 0) return J();
  double m;
  if(mark) m = *mark;
  else { const J &cp = plan["close_price"]; m = cp.is_number() ? cp.get<double>() : 0.0; }   // mark or 0.0
  double held_value = plan["held"].get<double>() * m;
  return (plan["proceeds"].get<double>() + held_value) / cost - 1;
}

inline void fill(J &plan, const std::string &label, double price, double weight, Ts t) {
  plan["cost"] = plan["cost"].get<double>() + weight * price;
  plan["filled_weight"] = plan["filled_weight"].get<double>() + weight;
  plan["held"] = plan["held"].get<double>() + weight;
  if(sv(plan, "status") == "WAITING") { plan["status"] = "OPEN"; plan["entered"] = iso(t); }
  event(plan, t, "buy", label + ": bought " + pctf(weight, 0) + " of the full size at " + px(price), price);
}

inline double sell(J &plan, const std::string &label, double price, double part, Ts t) {
  double held = plan["held"].get<double>();
  double qty = held * part;
  held -= qty;
  if(held < 1e-9) held = 0.0;
  plan["held"] = held;
  plan["proceeds"] = plan["proceeds"].get<double>() + qty * price;
  event(plan, t, "sell", label + ": sold " + pctf(part, 0) + " of the holding (" + pctf(qty, 0) + " of the full size) at " + px(price), price);
  return qty;
}

// ends the plan; whatever is still held is sold at price
inline void close(J &plan, const std::string &reason, std::optional<double> price, Ts t, const std::string &status = "CLOSED") {
  if(plan["held"].get<double>() > 0 && price) sell(plan, reason, *price, 1.0, t);
  plan["status"] = status;
  plan["closed"] = iso(t);
  plan["close_reason"] = reason;
  plan["close_price"] = price ? J(*price) : J();
  plan["result_pct"] = price ? result(plan, price) : result(plan);
  event(plan, t, "close", reason, price);
}

// ---- creation
inline J new_plan(const std::string &model, const std::string &product, Ts now, double price, const J &row, const Levels &lv) {
  J p = J::object();
  p["id"] = model + "-" + product + "-" + strf(now, "%Y%m%d%H%M");
  p["model"] = model; p["product"] = product;
  p["name"] = truthy(jget(row, "Name")) ? row["Name"] : J("");
  p["issued"] = iso(now); p["issued_price"] = price;
  p["score"] = fnum_j(jget(row, "Score"));
  p["rating"] = truthy(jget(row, "Rating")) ? row["Rating"] : J("");
  p["reasons"] = truthy(jget(row, "Reasons")) ? row["Reasons"] : J("");
  p["entry_low"] = lv.entry_low; p["entry_high"] = lv.entry_high; p["entry_by"] = iso(lv.entry_by); p["entry_weight"] = lv.entry_weight;
  J adds = J::array();
  for(auto &a : lv.adds) adds.push_back(J{{"label", std::get<0>(a)}, {"price", std::get<1>(a)}, {"weight", std::get<2>(a)}, {"filled", nullptr}});
  p["adds"] = adds;
  p["stop"] = lv.stop; p["stop_rule"] = lv.stop_rule; p["stop_text"] = lv.stop_text;
  J tg = J::array();
  for(auto &t : lv.targets)
    tg.push_back(J{{"label", std::get<0>(t)}, {"price", std::get<1>(t)}, {"part", std::get<2>(t)}, {"eta", iso(std::get<3>(t))}, {"hit", nullptr}});
  p["targets"] = tg;
  p["runner"] = lv.runner;
  p["time_stop"] = lv.time_stop ? J(iso(*lv.time_stop)) : J();
  p["time_stop_text"] = lv.time_stop_text;
  p["max_hold"] = iso(lv.max_hold);
  J rv = J::array();
  for(auto r : lv.reviews) rv.push_back(iso(r));
  p["reviews"] = rv;
  p["breakeven_after"] = lv.breakeven_after;
  J nt = J::array();
  for(auto &n : lv.notes) nt.push_back(n);
  p["notes"] = nt;
  p["meta"] = lv.meta;
  p["cooldown_days"] = lv.cooldown_days;
  p["status"] = "WAITING"; p["entered"] = nullptr; p["current_stop"] = lv.stop;
  p["held"] = 0.0; p["filled_weight"] = 0.0; p["cost"] = 0.0; p["proceeds"] = 0.0;
  p["events"] = J::array(); p["warnings"] = J::object(); p["checked"] = iso(now);
  p["closed"] = nullptr; p["close_reason"] = ""; p["close_price"] = nullptr; p["result_pct"] = nullptr;
  event(p, now, "issued", "Plan issued at " + px(price), price);
  if(price <= lv.entry_high) fill(p, "Entry", price, lv.entry_weight, now);
  return p;
}

inline bool any_hit(const J &plan) { for(auto &t : plan["targets"]) if(!t["hit"].is_null() && truthy(t["hit"])) return true; return false; }

// one hourly bar; false once the plan is no longer active
inline bool one_bar(J &plan, Ts t, double open_, double high, double low) {
  if(sv(plan, "status") == "WAITING") {
    if(t > when(plan["entry_by"])) {
      close(plan, "Expired: the entry zone was not reached by the buy-by time", std::nullopt, when(plan["entry_by"]), "EXPIRED");
      return false;
    }
    if(low <= plan["entry_high"].get<double>()) fill(plan, "Entry", std::min(plan["entry_high"].get<double>(), open_), plan["entry_weight"].get<double>(), t);
  }
  if(sv(plan, "status") != "OPEN") return true;
  if(!any_hit(plan))
    for(auto &add : plan["adds"])
      if(add["filled"].is_null() && low <= add["price"].get<double>()) {
        add["filled"] = iso(t);
        fill(plan, add["label"].get<std::string>(), std::min(add["price"].get<double>(), open_), add["weight"].get<double>(), t);
      }
  if(sv(plan, "stop_rule") == "low" && low <= plan["current_stop"].get<double>()) {
    double cs = plan["current_stop"].get<double>();
    close(plan, "Stop hit at " + px(cs), std::min(cs, open_), t, "STOPPED");
    return false;
  }
  int i = 0;
  for(auto &target : plan["targets"]) {
    i++;
    if(target["hit"].is_null() && high >= target["price"].get<double>()) {
      target["hit"] = iso(t);
      sell(plan, target["label"].get<std::string>(), std::max(target["price"].get<double>(), open_), target["part"].get<double>(), t);
      const J &be = plan["breakeven_after"];
      if(be.is_number() && be.get<double>() == i) {
        double stop = *average_cost(plan) * (1 + 2 * FEE);
        if(stop > plan["current_stop"].get<double>()) {
          plan["current_stop"] = stop;
          event(plan, t, "stop", "Stop raised to break-even " + px(stop) + " after " + target["label"].get<std::string>(), stop);
        }
      }
    }
  }
  if(plan["held"].get<double>() <= 0 && plan["filled_weight"].get<double>() > 0) {
    close(plan, "Every sell point reached", std::nullopt, t, "CLOSED");
    return false;
  }
  return true;
}

struct HBar { Ts t; double o, h, l, c, v; };

// replays hourly bars that end after the last check; the bar the plan was issued in is skipped
inline void track(J &plan, const std::vector<HBar> &bars, Ts now) {
  if(!active(plan)) return;
  Ts checked = when(plan["checked"]), issued = when(plan["issued"]);
  for(auto &b : bars) {
    if(bar_end(b.t) <= checked || b.t < issued) continue;
    if(!one_bar(plan, b.t, b.o, b.h, b.l)) break;
  }
  plan["checked"] = iso(now);
}

// FAM: closes the plan at the first weekly close under the stop after the entry (weekly: (day, close) oldest first)
inline void weekly_stop(J &plan, const std::vector<std::pair<int64_t, double>> &weekly) {
  if(sv(plan, "status") != "OPEN" || sv(plan, "stop_rule") != "weekly_close" || weekly.empty()) return;
  Ts entered = when(plan["entered"]), checked = when(plan["checked"]);
  for(auto &w : weekly) {
    Ts t = close_at(w.first);
    if(t <= entered || t <= checked - 8 * DAY_US) continue;
    double cs = plan["current_stop"].get<double>();
    if(w.second < cs) { close(plan, "Weekly close " + px(w.second) + " below the stop " + px(cs), w.second, t, "STOPPED"); return; }
  }
}

struct Warning { std::string code, level, text; std::optional<Ts> time; std::optional<double> price; };

// the model's warnings now: a SELL closes an open plan (at its time and price unless the plan moved later)
inline void apply_warnings(J &plan, const std::vector<Warning> &warnings, Ts now, double price) {
  if(!active(plan)) return;
  J old = plan.contains("warnings") && plan["warnings"].is_object() ? plan["warnings"] : J::object();
  J current = J::object();
  auto entered = when_opt(plan["entered"]);
  for(auto &w : warnings) {
    if(sv(plan, "status") == "WAITING" && w.level == "TRIM") continue;
    if(entered && w.time && *w.time <= *entered) continue;
    std::string since;
    if(old.contains(w.code) && old[w.code].is_object() && truthy(jget(old[w.code], "since"))) since = old[w.code]["since"].get<std::string>();
    else since = iso(w.time ? *w.time : now);
    current[w.code] = J{{"level", w.level}, {"text", w.text}, {"since", since}};
    if(!old.contains(w.code)) event(plan, *parse(since), "warning", w.level + ": " + w.text, w.price);
  }
  plan["warnings"] = current;
  // the first SELL of the current warnings (their order)
  const J *sw = nullptr;
  std::string sw_code;
  for(auto it = current.begin(); it != current.end(); ++it) if(it.value()["level"] == "SELL") { sw = &it.value(); sw_code = it.key(); break; }
  if(!sw) return;
  std::string text = (*sw)["text"].get<std::string>();
  if(sv(plan, "status") == "WAITING") {
    close(plan, "Cancelled before the entry: " + text, std::nullopt, now, "CANCELLED");
    return;
  }
  std::optional<double> p;
  for(auto &w : warnings) if(w.code == sw_code) { p = w.price; break; }
  if(p && !std::isfinite(*p)) p.reset();
  Ts t = *parse((*sw)["since"].get<std::string>());
  Ts last = t;
  bool any = false;
  for(auto &e : plan["events"]) { Ts et_ = when(e["time"]); if(!any || et_ > last) { last = et_; any = true; } }
  if(!p || t < last) { t = now; p = price; }
  close(plan, "Sell signal: " + text, p, t, "SOLD");
}

// buy-by, time stop and max hold
inline void time_checks(J &plan, Ts now, double price) {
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

// ---- what to do now: (status label, text)
inline std::string status_badge(const std::string &s) {
  static const std::map<std::string, std::string> M = {{"BUY NOW", "osa-buy"}, {"WAIT FOR ENTRY", ""}, {"HOLD", "osa-hold"}, {"TRIM", "osa-warn"},
    {"SELL", "osa-sell"}, {"STOPPED", "osa-sell"}, {"SOLD", ""}, {"CLOSED", "osa-buy"}, {"EXPIRED", ""}, {"CANCELLED", ""}};
  auto it = M.find(s); return it == M.end() ? "" : it->second;
}

inline std::pair<std::string, std::string> action(const J &plan, std::optional<double> price) {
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
    if(level_rank(lv) > wr) { wr = level_rank(lv); worst = lv; }       // max: the first of the highest rank
  }
  if(st == "WAITING") {
    std::string zone = px(plan["entry_low"].get<double>()) + " to " + px(plan["entry_high"].get<double>());
    if(price && *price <= plan["entry_high"].get<double>())
      return {"BUY NOW", "In the buy zone (" + zone + "): buy " + pctf(plan["entry_weight"].get<double>(), 0) + " of the full size by " + fmt_time(plan["entry_by"]) + "."};
    return {"WAIT FOR ENTRY", "Buy " + pctf(plan["entry_weight"].get<double>(), 0) + " of the full size in the zone " + zone + " by " +
                              fmt_time(plan["entry_by"]) + "; skip the trade if it is not reached by then."};
  }
  const J *nxt = nullptr;
  for(auto &t : plan["targets"]) if(t["hit"].is_null()) { nxt = &t; break; }
  auto avg = average_cost(plan);
  std::string held = (avg && *avg != 0) ? "Holding " + pctf(plan["held"].get<double>(), 0) + " of the full size at an average " + px(*avg) : "Holding";
  if(worst == "TRIM") return {"TRIM", held + ". Take some profit: sell about a third of what you hold now (see the warnings)."};
  std::string step;
  if(nxt) step = "next: sell " + pctf((*nxt)["part"].get<double>(), 0) + " of the holding at " + px((*nxt)["price"].get<double>()) + " (" +
                 (*nxt)["label"].get<std::string>() + ", around " + fmt_time((*nxt)["eta"], true) + ")";
  else step = truthy(jget(plan, "runner")) ? "the rest rides: " + py_str(plan["runner"]) : "every sell point reached";
  std::string stop = "stop " + px(plan["current_stop"].get<double>()) + (sv(plan, "stop_rule") == "weekly_close" ? " on a weekly close" : "");
  return {"HOLD", held + "; " + step + "; " + stop + "."};
}

// ---- the plan book
inline J load_book(const std::string &path) {
  J book = J{{"active", J::object()}, {"closed", J::array()}, {"cooldown", J::object()}};
  std::string text;
  if(!read_file(path, text)) return book;
  try {
    J data = loads(text);
    for(const char *k : {"active", "closed", "cooldown"})
      if(data.contains(k) && data[k].type() == book[k].type()) book[k] = data[k];
  } catch(const std::exception &e) {
    std::rename(path.c_str(), (path.substr(0, path.size() - 5) + ".json.bad").c_str());
  }
  return book;
}

inline void save_book(const std::string &path, J &book) {
  if(book["closed"].size() > KEEP_CLOSED) { J c = J::array(); for(size_t i = 0; i < KEEP_CLOSED; i++) c.push_back(book["closed"][i]); book["closed"] = c; }
  atomic_write(path, dumps(clean_for_json(book), 1));
}

// moves the plans that closed this run to the closed list (newest first) and sets the cooldowns
inline void retire(J &book, Ts now) {
  std::vector<std::string> done;
  for(auto it = book["active"].begin(); it != book["active"].end(); ++it) if(!active(it.value())) done.push_back(it.key());
  for(auto &k : done) {
    J plan = book["active"][k];
    book["active"].erase(k);
    J closed = J::array();
    closed.push_back(plan);
    for(auto &c : book["closed"]) closed.push_back(c);
    book["closed"] = closed;
    std::string st = sv(plan, "status");
    if(st == "STOPPED" || st == "SOLD" || st == "CANCELLED") {
      double cd = plan.contains("cooldown_days") && plan["cooldown_days"].is_number() ? plan["cooldown_days"].get<double>() : 3.0;
      book["cooldown"][sv(plan, "product")] = iso(now + (Ts)std::llround(cd * 86400.0 * 1e6));
    }
  }
  J keep = J::object();
  for(auto it = book["cooldown"].begin(); it != book["cooldown"].end(); ++it) {
    auto u = when_opt(it.value());
    if(u && *u > now) keep[it.key()] = it.value();
  }
  book["cooldown"] = keep;
}

inline bool cooling(const J &book, const std::string &product, Ts now) {
  if(!book["cooldown"].contains(product)) return false;
  auto u = when_opt(book["cooldown"][product]);
  return u && *u > now;
}

}  // namespace hold

#endif
