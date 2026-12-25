// SPDX-License-Identifier: GPL-3.0-or-later
#include "hold_manager.h"

#include "hold_facts.h"

#include "manual_orders.h"
#include "ai_learning.h"
#include "market_table.h"
#include "json_get.h"
#include "audit.h"
#include "regime.h"

#include <algorithm>
#include <cmath>
#include <cstdio>
#include <cctype>
#include <filesystem>
#include <set>

namespace fs = std::filesystem;

namespace osa {

static cal::Date previous_trading_day(const cal::Date &d) {
  long z = cal::days_from_civil(d);
  for(long n = z - 1; n > z - 15; n--) {
    cal::Date x = cal::civil_from_days(n);
    if(cal::is_trading_day(x)) return x;
  }
  return cal::civil_from_days(z - 1);
}

static J bar_json(const Bar &b) { return J::array({b.t, b.o, b.h, b.l, b.c, b.v}); }
static Bar bar_from(const J &a) {
  return Bar{a[0].get<Ts>(), a[1].get<Px>(), a[2].get<Px>(), a[3].get<Px>(), a[4].get<Px>(), a[5].get<std::int64_t>()};
}

// a record that is a step of the book (counted: book.json names how many it has applied)
static bool is_step(const std::string &type) { return type == "open" || type == "close" || type == "start" || type == "intraday"; }

int hold_start_minute(const HoldSettings &h) { return h.extended_hours ? 240 : 570; }
int hold_end_minute(const HoldSettings &h, const cal::Date &d) {
  return h.extended_hours ? cal::session_end_minute(d, cal::Session::Post) : cal::close_minute(d);
}

std::vector<Ts> hold_pass_times(const std::string &book, const cal::Date &d, bool extended) {
  std::vector<Ts> out;
  const int last = extended ? cal::session_end_minute(d, cal::Session::Post) - 10 : std::min(950, cal::close_minute(d) - 10), every = book == "fam" ? 60 : 15;
  for(int m = (book == "fam" ? 635 : 590) - (extended ? (book == "fam" ? 360 : 330) : 0); m <= last; m += every) out.push_back(cal::from_et(d, m, 20));
  if(out.empty() || out.back() < cal::from_et(d, last, 20)) out.push_back(cal::from_et(d, last, 20));
  return out;
}

HoldCore::HoldCore(std::string name, std::string folder, const CoreConfig &cfg, HoldSource *src)
    : name_(std::move(name)), folder_(std::move(folder)), cfg_(cfg), src_(src), book_(cfg.hold) {
  std::error_code ec;
  fs::create_directories(folder_, ec);
  book_.set_journal((fs::path(folder_) / "journal.jsonl").string());
}

void HoldCore::save() {
  atomic_write((fs::path(folder_) / "book.json").string(), book_.to_json().dump(1) + "\n");
}

void HoldCore::load(std::vector<std::string> &notes) {
  std::string steps = (fs::path(folder_) / "steps.jsonl").string();
  long long n = 0;
  bool started = false;   // an ai_start whose answer is not read yet
  for(const J &r : read_jsonl(steps)) {
    if(is_step(r.value("type", ""))) n++;
    if(r.value("type", "") == "ai_start") {
      ai_started_day_ = r.value("day", std::string());   // A223
      ai_last_ = std::max(ai_last_, r.value("started", Ts(0)));
      ai_lost_day_ = r.value("later", false) ? ai_started_day_ : "";
      ai_count_call(ai_started_day_);
      started = true;
    } else if(r.contains("ai")) {
      ai_last_ = std::max(ai_last_, r.value("now", Ts(0)));
      ai_lost_day_.clear();
      const std::string got = r["ai"].is_object() ? r["ai"].value("result", std::string()) : "", day = r.value("day", std::string());
      if(!started && got != "skipped" && got != "stopped" && got != "lost") ai_count_call(day);
      started = false;
      cal::Date x;
      if(got == "ok" && cal::parse_date(day, x)) ai_choose_calls(x, r.value("now", Ts(0)), r["ai"].value("decision", J()));
    }
  }
  J j;
  std::string why;
  HoldBook b(cfg_.hold);
  if(read_json((fs::path(folder_) / "book.json").string(), j, &why) && b.from_json(j, &why) && b.state().steps == n) {
    b.set_journal((fs::path(folder_) / "journal.jsonl").string());
    book_ = b;
    notes.push_back(name_ + ": hold book loaded (" + std::to_string(n) + " steps, " +
                    std::to_string(book_.state().positions.size()) + " positions)");
    return;
  }
  if(n == 0) {
    notes.push_back(name_ + ": hold book started");
    return;
  }
  if(why.empty()) why = "book.json has " + std::to_string(b.state().steps) + " steps, steps.jsonl " + std::to_string(n);
  std::string w2;
  bool ok = rebuild(&w2);
  notes.push_back(name_ + ": hold book rebuilt from steps.jsonl (" + why + ")" + (ok ? "" : ": " + w2));
}

bool HoldCore::rebuild(std::string *why) {
  audit::Quiet quiet;   // steps applied again: their events were emitted the first time (docs/audit.md)
  std::vector<J> recs;
  for(const J &r : read_jsonl((fs::path(folder_) / "steps.jsonl").string()))
    if(is_step(r.value("type", "")) || r.value("type", "") == "manual" || r.value("type", "") == "ai_review")
      recs.push_back(r);
  HoldSettings first = cfg_.hold;
  std::vector<std::string> errs;
  for(const J &r : recs)
    if(r.contains("hold")) {
      load_hold_settings(r["hold"], first, errs);
      break;
    }
  std::string jpath = (fs::path(folder_) / "journal.jsonl").string(), tmp = jpath + ".rebuild";
  std::error_code ec;
  fs::remove(tmp, ec);
  book_ = HoldBook(first);
  book_.set_journal(tmp);
  try {
    for(const J &r : recs) apply(r);
  } catch(const std::exception &e) {
    if(why) *why = e.what();
    book_.set_journal(jpath);
    return false;
  }
  fs::rename(tmp, jpath, ec);
  book_.set_journal(jpath);
  save();
  return true;
}

J HoldCore::manual(const J &request, Ts now) {
  audit::ActorScope who(audit::kOwnerManual, name_);
  J allow{{"limit_sells", true}, {"manual_buys", cfg_.hold.manual_buys}, {"model", model_name(cfg_.model)},
          {"run_mode", cfg_.run_mode == RunMode::Virtual ? "virtual" : cfg_.run_mode == RunMode::Paper ? "paper" : "live"}};
  // while the market is open the next trading pass, made right after this, carries it out (A467)
  const cal::EtTime et = cal::to_et(now);
  if(open_done(et.date) && !close_done(et.date) && et.minute < hold_end_minute(cfg_.hold, et.date)) allow["market_open"] = true;
  J rec{{"type", "manual"}, {"now", now}, {"request", request}, {"allow", allow}};
  append_jsonl((fs::path(folder_) / "steps.jsonl").string(), rec);   // first the input, then the change
  J res = manual_apply(rec, now);
  audit::manual(name_, request, res.value("status", ""), res.value("reason", ""), now);
  save();
  if(is_owner_control(json_text(request, "action"))) write_owner_controls(fs::path(folder_).parent_path().string(), "", book_.state().owner);
  return res;
}

// The day `n` trading days after `d` (the old OSA osa_hold_manual.py add_days counts weekdays; osa_prod's calendar also skips
// the market holidays)
static cal::Date trading_days_after(const cal::Date &d, int n) {
  long z = cal::days_from_civil(d);
  cal::Date x = d;
  while(n > 0) {
    x = cal::civil_from_days(++z);
    if(cal::is_trading_day(x)) n--;
  }
  return x;
}

// The owner's manual buy ticket (the old OSA osa_hold_manual.py buy): SHARES at LIMIT, an optional stop under it and
// optional targets over it, a DAY limit each day for `days` trading days (default 5). Neither a stop nor a target:
// buy and hold. The next morning step adopts it like a plan of the book (hold_model.cpp adopt).
J HoldCore::manual_buy(const J &q, const J &allow, Ts now, const std::function<J(const std::string &, const std::string &)> &out) {
  std::string sym = json_text(q, "symbol"), model = json_text(allow, "model");   // typed reads: null is "" (A142)
  if(!json_flag(allow, "manual_buys"))
    return out("refused", "this core takes no manual buys (hold.manual_buys is false in its core.json)");
  if(model != "tam_rules" && model != "fam_rules") return out("refused", "manual buys are for tam_rules / fam_rules cores only");
  if(json_text(allow, "run_mode") != "virtual") return out("refused", "manual buys are virtual only");
  bool ok = !sym.empty() && sym.size() <= 12;
  for(char c : sym) ok = ok && ((c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9') || c == '.' || c == '-');
  if(!ok) return out("error", "symbol: must be a ticker (A-Z, 0-9, . -)");
  auto number = [&](const char *k, double &v) {   // absent or null: 0
    v = 0;
    if(!q.contains(k) || q[k].is_null()) return true;
    if(!q[k].is_number() || !std::isfinite(q[k].get<double>()) || q[k].get<double>() < 0) return false;
    v = q[k].get<double>();
    return true;
  };
  double dollars_in = 0, limit = 0, stop = 0, target = 0;
  if(!number("dollars", dollars_in) || !number("limit", limit) || !number("stop", stop) || !number("target", target))
    return out("error", "dollars, limit, stop and target must be numbers >= 0 or null");
  if(dollars_in > 0) return out("refused", "a hold core's manual buy is sized in shares");
  if(!q.contains("shares") || !q["shares"].is_number_integer() || q["shares"].get<long long>() < 1)
    return out("refused", "a hold core's manual buy needs whole shares >= 1");
  long long shares = q["shares"].get<long long>();
  if(shares > static_cast<long long>(kPlanMaxShares) || limit > kPlanMaxPrice || stop > kPlanMaxPrice || target > kPlanMaxPrice)
    return out("error", "shares or a price is over the sane maximum (shares 10,000,000, a price $1,000,000)");   // A142: no overflow
  if(limit <= 0) return out("refused", "a hold core's manual buy needs a limit (a DAY limit order each day)");
  if(stop > 0 && stop >= limit) return out("refused", "the stop must be under the limit");
  std::vector<double> tg;
  if(q.contains("targets") && !q["targets"].is_null()) {
    if(!q["targets"].is_array()) return out("error", "targets: must be a list of prices");
    for(const J &t : q["targets"]) {
      if(!t.is_number() || !std::isfinite(t.get<double>()) || t.get<double>() <= 0 || t.get<double>() > kPlanMaxPrice)
        return out("error", "targets: must be a list of prices");
      tg.push_back(t.get<double>());
    }
  }
  if(target > 0) tg.push_back(target);
  std::sort(tg.begin(), tg.end());
  if(!tg.empty() && tg.front() <= limit) return out("refused", "targets must be over the limit");
  int days = 5;
  if(q.contains("days") && !q["days"].is_null()) {
    if(!q["days"].is_number_integer() || q["days"].get<long long>() < 1 || q["days"].get<long long>() > 60)
      return out("error", "days: must be a whole number from 1 to 60");
    days = static_cast<int>(q["days"].get<long long>());
  }
  // one plan per ticker (the old OSA adopt: "the ticker is held by another plan"): no second ticket, and no ticket for a
  // ticker the core holds or waits to buy
  for(const auto &kv : book_.state().tickets)
    if(kv.second.symbol == sym) return out("refused", sym + " already has an open manual ticket (cancel it first): one plan per ticker");
  for(const auto &kv : book_.state().positions)
    if(kv.second.plan.symbol == sym)
      return out("refused", sym + " is already " + (kv.second.shares > 0 ? "held" : "waiting for its entry") + ": one plan per ticker");
  // the money gate now (the trader checks it again at every DAY order)
  std::string why = hold_check(book_.settings(), book_.state(), book_.working_buys(), px(limit) * shares, true);
  if(!why.empty()) return out("refused", why);
  cal::EtTime et = cal::to_et(now);
  char stamp[20];
  std::snprintf(stamp, sizeof stamp, "%04d%02d%02d%02d%02d%02d", et.date.y, et.date.m, et.date.d, et.minute / 60, et.minute % 60, et.second);
  std::string book = model == "fam_rules" ? "fam" : "tam";
  HoldPlan t;
  t.id = "manual-" + book + "-" + sym + "-" + stamp;
  if(book_.mine(t.id)) return out("refused", "a ticket " + t.id + " was already taken");
  t.model = book;
  t.symbol = sym;
  t.manual = true;
  t.issued = now;
  t.shares = shares;
  t.entry_low = t.entry_high = px(limit);
  t.entry_weight = 1.0;
  cal::Date by = trading_days_after(et.date, days);
  t.entry_by = cal::from_et(by, cal::close_minute(by));   // A276: 13:00 on an early close day
  t.stop = px(stop);
  t.stop_rule = book == "fam" ? "weekly_close" : "low";
  for(size_t i = 0; i < tg.size(); i++)   // the old OSA's parts: each target an equal share of what is left
    t.targets.push_back(HoldTarget{px(tg[i]), i + 1 == tg.size() ? 1.0 : 1.0 / static_cast<double>(tg.size() - i)});
  t.max_hold = hold_no_end();
  t.status = "WAITING";
  t.reason = "owner: manual buy";
  book_.state().tickets[t.id] = t;
  char msg[64];
  std::snprintf(msg, sizeof msg, "%.2f", limit);
  std::string levels = stop > 0 || !tg.empty() ? std::string() : " (buy and hold: it sells only on a manual sell)";
  return out("placed", "ticket " + t.id + ": buy " + std::to_string(shares) + " " + sym + " at " + msg + " by " +
                           cal::iso(trading_days_after(et.date, days)) + ", stop " + (stop > 0 ? J(stop).dump() : "none") +
                           ", targets " + (tg.empty() ? "none" : J(tg).dump()) + levels +
                           (json_flag(allow, "market_open") ? "; working now" : "; adopted at the next morning step"));
}

static bool owner_symbol(const std::string &s) {
  return !s.empty() && s.size() <= 12 &&
         std::all_of(s.begin(), s.end(), [](unsigned char c) { return (c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9') || c == '.' || c == '-'; });
}

// A485: the owner's new stop and / or target for a held position: the same change the AI cores can make (HoldBook::
// change), on any core. The stop replaces the plan's; one target replaces those not sold yet, for the whole position
J HoldCore::manual_levels(const J &q, Ts now, const std::function<J(const std::string &, const std::string &)> &out) {
  const std::string sym = json_text(q, "symbol");
  auto price = [&](const char *k, double &v) {
    v = 0;
    if(!q.contains(k) || q[k].is_null()) return true;
    if(!q[k].is_number() || !std::isfinite(q[k].get<double>()) || q[k].get<double>() < 0 || q[k].get<double>() > kPlanMaxPrice) return false;
    v = q[k].get<double>();
    return true;
  };
  double stop = 0, target = 0;
  if(!price("stop", stop) || !price("target", target)) return out("error", "stop and target must be prices or null");
  if(stop <= 0 && target <= 0) return out("refused", "no new stop or target");
  for(const auto &kv : book_.state().positions) {
    const HoldPosition &p = kv.second;
    if(p.plan.symbol != sym || p.shares <= 0) continue;
    if(p.selling_at_market()) return out("refused", sym + " is being sold already");
    const Px last = book_.mark_of(sym);
    if(target > 0 && last > 0 && (p.is_short() ? px(target) >= last : px(target) <= last))
      return out("refused", std::string("the target is ") + (p.is_short() ? "at or over" : "at or under") + " the last price: " + (p.is_short() ? "cover" : "sell") + " instead");
    J want{{"reason", "owner: manual levels"}};
    if(stop > 0) want["stop"] = stop;
    if(target > 0) want["targets"] = J::array({target});
    const std::string id = kv.first;
    const J r = book_.change(id, want, now);
    if(r["changed"].contains("targets")) book_.cancel_plan_targets(id, "the owner's new target", now);
    std::string words, no;
    if(r["changed"].contains("stop")) words = "stop " + J(stop).dump();
    if(r["changed"].contains("targets")) words += (words.empty() ? "" : ", ") + std::string("target ") + J(target).dump();
    for(const J &x : r["not_taken"]) no += (no.empty() ? "" : "; ") + x.get<std::string>();
    if(words.empty()) return out("refused", no);
    return out("done", words + " set for " + sym + (no.empty() ? "" : "; " + no) + "; the orders follow at the next trading pass");
  }
  return out("refused", "no position in " + sym);
}

J HoldCore::manual_apply(const J &rec, Ts now) {
  const J no = J::object();
  const J &q = rec.contains("request") ? rec["request"] : no;
  const J &allow = rec.contains("allow") && rec["allow"].is_object() ? rec["allow"] : no;
  auto out = [&](const std::string &status, const std::string &reason) {
    book_.journal(J{{"type", "manual"}, {"source", "manual"}, {"id", json_text(q, "id")}, {"action", json_text(q, "action")},
                    {"symbol", json_text(q, "symbol")}, {"result", status}, {"why", reason}},
                  now);
    return J{{"status", status}, {"reason", reason}, {"at", cal::et_iso(now)}};
  };
  if(!q.is_object() || json_text(q, "schema") != "manual_order/1") return out("error", "not a manual_order/1 request");
  std::string action = json_text(q, "action"), sym = json_text(q, "symbol");
  bool flat = action == "flatten";
  bool all = flat && sym.empty();   // A260: a flatten that names a ticker flattens that ticker only
  if(action == "buy") return manual_buy(q, allow, now, out);
  if(is_owner_control(action)) {   // A485: until the owner lifts it
    const std::string session = json_text(q, "session");
    if(!session.empty() && session != "all") return out("refused", "a TAM or FAM core has no sessions: pause it whole (all)");
    if((action == "block" || action == "unblock" || !sym.empty()) && !owner_symbol(sym)) return out("error", "symbol: must be a ticker (A-Z, 0-9, . -)");
    bool ok = false;
    const double part = q.contains("part") && q["part"].is_number() ? q["part"].get<double>() : 0;
    const std::string words = book_.state().owner.apply(action, sym, session, part, ok);
    return out(ok ? "done" : "refused", words + (ok && action != "resume" && action != "unblock" ? "; until you lift it" : ""));
  }
  if(action == "levels") return manual_levels(q, now, out);
  if(action != "sell" && action != "cancel" && !flat) return out("error", "action: must be buy, sell, flatten, cancel, levels, pause, resume, block, unblock or size");
  // no part of a hold position is sold (the old OSA's hold manual sell had none either): all of it or nothing
  if(action == "sell" && q.contains("shares") && q["shares"].is_number_integer() && q["shares"].get<long long>() > 0) {
    for(const auto &kv : book_.state().positions)
      if(kv.second.plan.symbol == sym && q["shares"].get<long long>() < kv.second.shares)
        return out("refused", "a part of a hold position cannot be sold (sell all of it)");
  }
  Px limit = 0;   // a record made before the limit was kept (no "limit_sells") sold at the market
  if(action == "sell" && json_flag(allow, "limit_sells") && q.contains("limit") && !q["limit"].is_null()) {
    if(!q["limit"].is_number() || !std::isfinite(q["limit"].get<double>()) || q["limit"].get<double>() < 0 || q["limit"].get<double>() > kPlanMaxPrice)
      return out("error", "limit: must be a price or null");
    limit = tick_round(px(q["limit"].get<double>()));
  }
  const bool now_open = json_flag(allow, "market_open");
  int sold = 0, cancelled = 0;
  std::vector<std::string> retire, drop;
  for(const auto &kv : book_.state().positions) {
    const HoldPosition &p = kv.second;
    if(!all && p.plan.symbol != sym) continue;
    if(p.shares > 0 && (action == "sell" || flat)) {
      book_.set_exit(kv.first, "manual sell", now, limit > 0 ? "its limit, each day until it fills" : now_open ? "now" : "the next open", limit);
      sold++;
    } else if(p.shares <= 0 && (action == "cancel" || flat)) {
      retire.push_back(kv.first);
    }
  }
  if(action == "cancel" || flat)   // the owner's tickets not adopted yet
    for(const auto &kv : book_.state().tickets)
      if(all || kv.second.symbol == sym) drop.push_back(kv.first);
  for(const std::string &id : retire) {
    book_.retire(id, "manual cancel", now);
    cancelled++;
  }
  for(const std::string &id : drop) {
    book_.journal(J{{"type", "ticket"}, {"plan_id", id}, {"symbol", book_.state().tickets[id].symbol}, {"why", "manual cancel"}}, now);
    book_.state().tickets.erase(id);
    cancelled++;
  }
  if(sold == 0 && cancelled == 0)
    return out("refused", all ? "nothing held or waiting"
                              : flat ? "nothing held or waiting in " + sym
                                     : "no " + std::string(action == "sell" ? "position" : "waiting plan or ticket") + " in " + sym);
  return out(action == "cancel" ? "done" : "placed",
             (sold ? std::to_string(sold) + (limit > 0 ? " position(s) offered at " + J(dollars(limit)).dump() + " from " + (now_open ? "now" : "the next open") + ", each day until sold; the stop stays"
                                                       : now_open ? " position(s) offered at the market now" : " position(s) sold at the next open")
                   : std::string()) +
                 (sold && cancelled ? ", " : "") + (cancelled ? std::to_string(cancelled) + " waiting plan(s) or ticket(s) cancelled" : std::string()));
}

void HoldCore::apply(const J &rec) {
  std::string type = rec.at("type").get<std::string>();
  Ts now = rec.at("now").get<Ts>();
  if(type == "manual") {
    manual_apply(rec, now);
    return;
  }
  if(type == "ai_review") {   // hold_ai's daily review: its cost counts against the day's AI cost cap
    std::string d = rec.value("day", std::string());
    if(book_.state().ai_day != d) {
      book_.state().ai_day = d;
      book_.state().ai_cost = 0;
    }
    book_.state().ai_cost += rec.value("cost_usd", 0.0);
    return;
  }
  cal::Date day;
  cal::parse_date(rec.at("day").get<std::string>(), day);
  HoldSettings s;
  std::vector<std::string> errs;
  if(load_hold_settings(rec.at("hold"), s, errs)) book_.apply_settings(s, now);
  // the step's own model (a model change in core.json applies at the next step, on the same book)
  std::string mn = rec.at("model").get<std::string>();
  std::unique_ptr<HoldModel> model = make_hold_model(mn, book_.settings().book);
  if(!model) model = make_hold_model("tam_rules");
  std::vector<HoldPlan> plans;
  if(rec.contains("plans"))
    for(const J &p : rec["plans"]) {
      HoldPlan x;
      if(parse_hold_plan(p, x)) plans.push_back(x);
    }
  if(rec.contains("plans_same"))   // plans of the book's own positions that are still open in the plan book (kept short)
    for(const J &id : rec["plans_same"]) {
      auto it = book_.state().positions.find(id.get<std::string>());
      if(it != book_.state().positions.end()) plans.push_back(it->second.plan);
    }
  HoldStep step;
  step.now = now;
  step.day = day;
  step.enabled = rec.at("enabled").get<bool>();
  step.plans_ok = rec.value("plans_ok", true);
  step.capped = rec.value("capped", true);
  step.rules = rec.value("rules", 1);
  if(rec.contains("ai") && rec["ai"].is_object()) {
    const J &a = rec["ai"];
    if(book_.state().ai_day != cal::iso(day)) {
      book_.state().ai_day = cal::iso(day);
      book_.state().ai_cost = 0;
    }
    book_.state().ai_cost += a.value("cost_usd", 0.0);
    if(a.value("result", "") == "ok" && a.contains("decision")) step.ai = a["decision"];
    if(a.contains("left_out"))
      for(const J &x : a["left_out"]) book_.journal(J{{"type", "ai_not_taken"}, {"entry", x.value("plan", J())}, {"why", x.value("why", std::string())}}, now);
  }
  // HALT (set_halt): the step's own record says from when (a rebuild gives the same book)
  Ts halt_from = 0;
  if(rec.contains("halt") && rec["halt"].is_object()) {
    halt_from = rec["halt"].value("from", Ts(0));
    J hj{{"type", "halt"}, {"step", type}, {"from", cal::et_iso(halt_from)}, {"why", rec["halt"].value("why", std::string())}};
    if(step.rules >= 3) book_.journal_once("halt|" + std::to_string(halt_from), hj, now);
    else book_.journal(hj, now);
  }
  const bool enabled = step.enabled;
  std::vector<FillRules> fills;   // A435: the step's own fill rules (none in a record made before them)
  std::string fills_why;
  if(rec.contains("fills")) parse_fill_rules(rec["fills"], fills, fills_why);
  book_.set_fill_rules(fills);
  HoldState &st = book_.state();
  const bool in_steps = step.rules >= 3;   // A467: the day in steps
  const J none = J::object();
  // the day's 5-minute bars where the feed has them (the stops and the FAM weekly close as the old OSA checks them,
  // CHANGELOG F14)
  const J &b5 = rec.contains("bars5") ? rec["bars5"] : none;
  // HALT: a symbol's working buys are cancelled before its first bar that ends after the HALT's time, and no buy
  // is placed from then on (the bars before it work as usual)
  auto halt_buys = [&](const std::string &sym) {
    step.enabled = false;
    for(const auto &kv : book_.state().positions)
      if(kv.second.plan.symbol == sym) book_.cancel_plan_buys(kv.first, "HALT: no entry or average-down buy", now);
  };
  // the 5-minute bars through the book, each once
  auto feed = [&]() {
    const Ts check_t = model->weekly_check_at(day);
    step.intraday = true;
    for(auto it = b5.begin(); it != b5.end(); ++it) {
      const std::string &sym = it.key();
      Px last = 0;
      Ts done = 0;
      if(in_steps && st.fed.count(sym)) {
        done = st.fed[sym].first;
        last = st.fed[sym].second;
      }
      bool checked = done && done + 300 > check_t;
      bool halted = false;
      step.enabled = enabled;
      for(const J &a : it.value()) {
        Bar b = bar_from(a);
        if(done && b.t <= done) continue;
        if(halt_from && !halted && b.t + 300 > halt_from) {
          halted = true;
          halt_buys(sym);
        }
        if(check_t && !checked && b.t + 300 > check_t) {   // the bar still open at the check: decide on the last close
          checked = true;
          if(last > 0) {
            model->weekly_check(book_, step, sym, last, check_t);
            step.weekly_done.insert(sym);
          }
        }
        for(const HoldFill &f : book_.on_bar(sym, b)) model->on_fill(book_, step, f);
        last = b.c;
        if(in_steps) {
          st.fed[sym] = {b.t, b.c};
          book_.mark(sym, b.c);
        }
      }
    }
    step.intraday = false;
    step.enabled = enabled;
    if(in_steps) st.weekly_done.insert(step.weekly_done.begin(), step.weekly_done.end());
  };
  // a trading pass: the plan book's plans and the owner's manual tickets (from the manual records before this step)
  auto trade = [&]() {
    if(halt_from && halt_from <= now) step.enabled = false;   // no plan adopted, no entry or average-down buy
    for(auto it = rec.at("marks").begin(); it != rec.at("marks").end(); ++it) book_.mark(it.key(), it.value().get<Px>());
    for(const auto &kv : book_.state().tickets) plans.push_back(kv.second);
    model->on_open(book_, step, plans);
    std::vector<std::string> gone;
    for(const auto &kv : book_.state().tickets) {
      if(book_.mine(kv.first)) gone.push_back(kv.first);   // adopted (or skipped, journaled with why)
      else if(now > kv.second.entry_by) {
        book_.journal(J{{"type", "ticket"}, {"plan_id", kv.first}, {"symbol", kv.second.symbol}, {"why", "buy-by passed before it was adopted"}}, now);
        gone.push_back(kv.first);
      }
    }
    for(const std::string &id : gone) book_.state().tickets.erase(id);
    if(in_steps) st.last_trade = now;
  };
  auto new_day = [&]() {
    book_.cancel_all(now, "the DAY orders of an earlier day expire");
    st.fed.clear();
    st.weekly_done.clear();
    if(rec.contains("dividends")) book_.apply_dividends(parse_dividends(rec["dividends"]), day, now);   // A439
    if(rec.contains("splits")) book_.apply_splits(parse_splits(rec["splits"]), day, now);   // A433: before the marks and orders
  };
  if(type == "start") {
    new_day();
    for(auto it = rec.at("marks").begin(); it != rec.at("marks").end(); ++it) book_.mark(it.key(), it.value().get<Px>());
    step.start = true;
    model->on_start(book_, step);
    st.last_start = cal::iso(day);
    st.last_bars = st.last_trade = 0;
  } else if(type == "open") {
    if(!in_steps) new_day();
    feed();
    trade();
    st.last_open = cal::iso(day);
    if(in_steps && !b5.empty()) st.last_bars = now;
  } else if(type == "intraday") {
    feed();
    if(rec.value("trade", false)) trade();
    st.last_bars = now;
  } else {
    feed();
    // a daily bar can't say when in the day it traded: a HALT before the close holds every buy of the day
    bool halt_day = halt_from && halt_from < cal::from_et(day, cal::close_minute(day));
    step.enabled = enabled;
    for(auto it = rec.at("bars").begin(); it != rec.at("bars").end(); ++it) {
      if(b5.contains(it.key()) || st.fed.count(it.key())) continue;
      if(halt_day) halt_buys(it.key());
      Bar b = bar_from(it.value());
      // one daily bar works on every order of the day, whenever the morning step placed it
      const Ts morning = cal::from_et(day, std::max(book_.settings().open_at, book_.settings().extended_hours ? 570 : 0), 20);
      bool later = false;
      for(const Order *o : book_.open_orders(it.key())) {
        if(in_steps && o->placed > morning) later = true;
        else b.t = std::max(b.t, o->placed);
      }
      for(const HoldFill &f : book_.on_bar(it.key(), b)) model->on_fill(book_, step, f);
      // the orders placed after the morning step (rules 3): the day's bar does not say what traded after them, its close does
      if(later) {
        b.o = b.h = b.l = b.c;
        b.t = cal::from_et(day, cal::close_minute(day)) - 1;
        for(const HoldFill &f : book_.on_bar(it.key(), b)) model->on_fill(book_, step, f);
      }
    }
    book_.cancel_all(now, "the day is over: its DAY orders are cancelled");
    for(auto it = rec.at("bars").begin(); it != rec.at("bars").end(); ++it) book_.mark(it.key(), bar_from(it.value()).c);
    for(auto it = b5.begin(); it != b5.end(); ++it)   // no daily bar yet: the last 5-minute close
      if(!rec.at("bars").contains(it.key()) && !it.value().empty()) book_.mark(it.key(), bar_from(it.value().back()).c);
    step.enabled = enabled && !(halt_from && halt_from <= now);
    step.weekly_done.insert(st.weekly_done.begin(), st.weekly_done.end());
    model->on_close(book_, step, plans);
    J eq = book_.equity_json();
    eq["type"] = "equity";
    eq["day"] = cal::iso(day);
    if(fill_rules_at(fills, now)) eq["fills"] = "realistic";
    book_.journal(eq, now);
    book_.state().last_close = cal::iso(day);
  }
  book_.state().steps++;
}

// The plans a step needs: those that may still be adopted (issued by now, not closed) and those the book holds
static std::vector<HoldPlan> step_plans(const std::vector<HoldPlan> &all, const HoldBook &book, Ts now) {
  std::vector<HoldPlan> out;
  for(const HoldPlan &p : all)
    if(book.state().positions.count(p.id) || (p.issued <= now && !p.closed_at(now) && now <= p.entry_by)) out.push_back(p);
  return out;
}

// A433: the splits whose ex date has come, of the stocks this book holds, waits for or may buy. The plan book's plans take
// the new scale here (a plan the plan run already changed says so); the book's own positions in apply()
std::vector<Split> HoldCore::book_splits(const std::string &day, std::vector<HoldPlan> &all, std::map<std::string, Px> &before) {
  std::vector<Split> splits, known;
  src_->splits(known, nullptr);
  const HoldState &st = book_.state();
  for(const Split &s : known) {
    if(s.ex_date > day) continue;
    bool ours = false;
    auto see = [&](const HoldPlan &p) {
      if(p.symbol != s.symbol || cal::iso(cal::to_et(p.issued).date) >= s.ex_date) return;
      ours = true;
      if(std::find(p.splits.begin(), p.splits.end(), s.ex_date) == p.splits.end()) before.emplace(s.symbol, p.entry_high);
    };
    if(book_.mark_of(s.symbol) > 0 && std::max(st.last_open, st.last_start) < s.ex_date) before[s.symbol] = book_.mark_of(s.symbol);
    for(const auto &kv : st.positions) see(kv.second.plan);
    for(const auto &kv : st.tickets) see(kv.second);
    for(HoldPlan &p : all) {
      see(p);
      split_hold_plan(p, s);
    }
    if(ours) splits.push_back(s);
  }
  return splits;
}

void HoldCore::mark_symbol(const std::string &s, const cal::Date &d, Ts now, const std::vector<Split> &splits,
                           const std::map<std::string, Px> &before, J &marks, J &from) {
  if(marks.contains(s)) return;
  std::vector<Bar> five;
  Bar b;
  const cal::Date prev = previous_trading_day(d);
  if(day_bars(s, d, now, false, five)) {
    marks[s] = five.back().c;
    from[s] = "5m " + cal::et_iso(five.back().t).substr(11, 5);
    return;
  }
  bool ours = false;   // a stock of the book has the price the start step gave it
  for(const auto &kv : book_.state().positions) ours = ours || kv.second.plan.symbol == s;
  for(const auto &kv : book_.state().tickets) ours = ours || kv.second.symbol == s;
  if(ours && book_.state().last_start == cal::iso(d) && book_.mark_of(s) > 0) {
    marks[s] = book_.mark_of(s);
    from[s] = "book";
    return;
  }
  // A469: a stock the feed does not carry yet: its last trade in the market table, to plan with; its orders fill only
  // on the feed's own bars (the book's symbols go to the feed at the end of this cycle)
  Ts at = 0;
  const Px seen = cfg_.model == ModelType::HoldAi && !osa_data_.empty() ? table_price(s, &at) : 0;
  if(seen > 0 && at <= now && cal::to_et(at).date == d) {
    marks[s] = seen;
    from[s] = "table " + cal::et_iso(at).substr(11, 5);
  } else if(src_->bar(s, prev, b)) {
    Px c = b.c;
    // the last close of before a split's ex date, not adjusted yet by the bar provider: at the new scale
    for(const Split &x : splits)
      if(x.symbol == s && cal::iso(prev) < x.ex_date && before.count(s) &&
         before_split_scale(static_cast<double>(c), static_cast<double>(before.at(s)), x))
        c = split_px(c, x);
    marks[s] = c;
    from[s] = "daily " + cal::iso(prev);
  }
}

std::set<std::string> HoldCore::book_symbols() const {
  std::set<std::string> syms;
  for(const auto &kv : book_.state().positions) syms.insert(kv.second.plan.symbol);
  for(const Order *o : book_.open_orders()) syms.insert(o->in.symbol);
  return syms;
}

bool HoldCore::day_bars(const std::string &s, const cal::Date &d, Ts until, bool final_only, std::vector<Bar> &out) {
  if(!(final_only ? src_->bars5_final(s, d, until, out) : src_->bars5(s, d, until, out))) return false;
  const Ts from = cal::from_et(d, hold_start_minute(cfg_.hold)), to = cal::from_et(d, hold_end_minute(cfg_.hold, d));
  out.erase(std::remove_if(out.begin(), out.end(), [&](const Bar &b) { return b.t < from || b.t >= to; }), out.end());
  return !out.empty();
}

J HoldCore::new_bars(const cal::Date &d, Ts until) {
  J out = J::object();
  for(const std::string &s : book_symbols()) {
    std::vector<Bar> five;
    if(!day_bars(s, d, until, true, five)) continue;
    auto it = book_.state().fed.find(s);
    J a = J::array();
    for(const Bar &x : five)
      if(it == book_.state().fed.end() || x.t > it->second.first) a.push_back(bar_json(x));
    if(!a.empty()) out[s] = a;
  }
  return out;
}

void HoldCore::add_fills(J &rec, Ts now, std::vector<std::string> &notes) {
  std::vector<FillRules> fills;
  std::string why;
  const std::string repo = prompt_dir_.empty() ? std::string() : fs::path(prompt_dir_).parent_path().parent_path().string();
  if(!load_fill_rules(fill_rules_path(prod_data_, repo), fills, why)) notes.push_back(name_ + ": virtual_fills.json refused, simple fills: " + why);
  for(FillRules &r : fills) r.order_delay_sec = 0;   // the SIP manager's lag only: a hold step's orders are written when dated
  if(!fills.empty() && fills.front().since <= now) rec["fills"] = fill_rules_json(fills);
}

void HoldCore::add_halt(J &rec, Ts now) const {
  J hr = halt_record(now);
  if(!hr.is_null()) rec["halt"] = hr;
}

void HoldCore::write_status(Ts now) { atomic_write((fs::path(folder_) / "status.json").string(), status(now).dump(1) + "\n"); }

void HoldCore::start_step(const cal::Date &d, std::vector<std::string> &notes) {
  audit::ActorScope scope(audit::kManager, name_);
  const std::string day = cal::iso(d);
  const Ts now = cal::from_et(d, hold_start_minute(cfg_.hold));
  std::vector<HoldPlan> none;
  std::map<std::string, Px> before;
  const std::vector<Split> splits = book_splits(day, none, before);
  J dividends = J::array();   // A439: owed to a position today
  std::vector<Dividend> known;
  src_->dividends(known);
  for(const Dividend &x : known)
    for(const auto &kv : book_.state().positions)
      if(kv.second.plan.symbol == x.symbol && dividend_due(kv.second, x, day)) {
        dividends.push_back(dividend_json(x));
        break;
      }
  J marks = J::object(), from = J::object();
  for(const auto &kv : book_.state().positions) mark_symbol(kv.second.plan.symbol, d, now, splits, before, marks, from);
  for(const auto &kv : book_.state().tickets) mark_symbol(kv.second.symbol, d, now, splits, before, marks, from);
  J rec{{"type", "start"}, {"day", day}, {"now", now}, {"model", model_name(cfg_.model)}, {"rules", kHoldRules}, {"enabled", cfg_.enabled},
        {"hold", hold_settings_json(cfg_.hold)}, {"marks", marks}, {"marks_from", from},
        {"capped", hold_capped(cfg_.model, cfg_.run_mode, cfg_.production)}};
  if(!dividends.empty()) rec["dividends"] = dividends;
  if(!splits.empty()) {
    rec["splits"] = J::array();
    for(const Split &s : splits) rec["splits"].push_back(split_json(s));
  }
  append_jsonl((fs::path(folder_) / "steps.jsonl").string(), rec);
  apply(rec);
  save();
  if(!book_.open_orders().empty())
    notes.push_back(name_ + ": hold day " + day + " started: " + std::to_string(book_.open_orders().size()) + " orders of the shares held");
}

bool HoldCore::intraday_step(const cal::Date &d, Ts now, bool trade, std::vector<std::string> &notes) {
  audit::ActorScope scope(audit::kManager, name_);
  const std::string day = cal::iso(d);
  J bars = new_bars(d, now);
  const bool decided = !ai_rec_.is_null();
  if(!trade && !decided) {
    if(bars.empty()) return false;
    const Ts ended = now / 300 * 300;   // the bar that ended last
    if(now < ended + kBarWait) {
      for(const std::string &s : book_symbols())
        if(!bars.contains(s) || bars[s].back()[0].get<Ts>() + 300 < ended) return false;   // still to come
    }
  }
  J rec{{"type", "intraday"}, {"day", day}, {"now", now}, {"trade", trade}, {"model", model_name(cfg_.model)}, {"rules", kHoldRules},
        {"enabled", cfg_.enabled}, {"hold", hold_settings_json(cfg_.hold)}, {"bars5", bars},
        {"capped", hold_capped(cfg_.model, cfg_.run_mode, cfg_.production)}};
  std::string why;
  bool ok = true;
  if(trade) {
    const bool ai = cfg_.model == ModelType::HoldAi;   // the AI's own plans only: no call here
    std::vector<HoldPlan> all;
    ok = src_->plans(all, &why);
    std::map<std::string, Px> before;
    const std::vector<Split> splits = book_splits(day, all, before);
    J pj = J::array(), same = J::array(), marks = J::object(), from = J::object();
    auto mark = [&](const std::string &s) { mark_symbol(s, d, now, splits, before, marks, from); };
    if(ai)
      for(const auto &kv : book_.state().positions) same.push_back(kv.first);
    else if(ok)
      for(const HoldPlan &p : step_plans(all, book_, now)) {
        if(book_.state().positions.count(p.id) && !p.closed_at(now)) same.push_back(p.id);
        else if(book_.state().positions.count(p.id) || !book_.mine(p.id) || book_.state().skipped.count(p.id)) pj.push_back(hold_plan_json(p));
        else continue;
        mark(p.symbol);
      }
    for(const auto &kv : book_.state().positions) mark(kv.second.plan.symbol);
    for(const auto &kv : book_.state().tickets) mark(kv.second.symbol);
    if(ai && decided)
      for(const HoldPlan &p : ai_new_) {
        pj.push_back(hold_plan_json(p));
        mark(p.symbol);
      }
    rec["plans_ok"] = ai || ok;
    if(!ok && !ai) rec["plans_error"] = why;
    rec["plans"] = pj;
    rec["plans_same"] = same;
    rec["marks"] = marks;
  }
  if(decided) {
    rec["ai"] = ai_rec_;
    notes.push_back(name_ + ": the AI's call of " + cal::hhmm(cal::to_et(now).minute) + ": " + ai_rec_.value("result", std::string()) + ", " + ai_rec_.value("why", std::string()));
    ai_rec_ = J();
    ai_new_.clear();
  }
  add_fills(rec, now, notes);
  add_halt(rec, now);
  append_jsonl((fs::path(folder_) / "steps.jsonl").string(), rec);
  std::set<std::string> had;
  for(const auto &kv : book_.state().positions) had.insert(kv.first);
  apply(rec);
  save();
  write_status(now);
  if(!trade) return true;
  if(trade_memory_on()) memory_lookups(d, now, had);
  size_t fresh = 0;
  for(const auto &kv : book_.state().positions) fresh += had.count(kv.first) ? 0 : 1;
  if(fresh || !ok)
    notes.push_back(name_ + ": hold pass " + cal::hhmm(cal::to_et(now).minute) + ": " + std::to_string(fresh) + " new plans" + (ok ? "" : " (plan book: " + why + ")"));
  return true;
}

void HoldCore::open_step(const cal::Date &d, Ts now, std::vector<std::string> &notes, Ts cycle_now) {
  audit::ActorScope scope(audit::kManager, name_);   // the hold book's orders and fills name this core
  if(cycle_now < now) cycle_now = now;
  const std::string day = cal::iso(d);
  bool ai = cfg_.model == ModelType::HoldAi;
  if(!start_done(d)) start_step(d, notes);
  // the step's time: its own (open_at:20) while no 5-minute bar has begun since then; run later (the manager was down, or
  // the AI's call took longer), the real time: no order fills on a bar already gone by (A467)
  const Ts at = cycle_now - now <= 300 - now % 300 ? now : std::min(cycle_now, cal::from_et(d, hold_end_minute(cfg_.hold, d)));
  // A223: hold_ai's morning call, never waited on (the later ones: ai_later). A call that is running is only polled; its step is made
  // at the first cycle after it ends, at the time `at` above, with the marks the AI was shown when that is the step's
  // own time. A call still running at the close is stopped. A call cut by a restart (an ai_start in steps.jsonl, no live
  // call) is not asked again: the step is made without it ("lost").
  // A233: no call is started once the day's call window has passed (ai_latest_start: the close less ai.timeout_sec,
  // the last start that can run its full time before the close): a core enabled, first seen or first cycled later
  // (after the close, or too near it) makes the step "skipped", no process, no cost, and calls the next trading day.
  J ai_rec;
  bool ai_have = false;
  std::vector<HoldPlan> mine;
  if(ai && ai_wait_.active && ai_wait_.day != day) {   // a call left from an earlier day: stopped, no plan
    ai_model()->abandon();
    ai_wait_ = AiWait();
  }
  if(ai && ai_wait_.active) {
    ModelReply rep;
    if(!ai_call_ended(d, cycle_now, rep)) return;
    ai_rec = ai_finish(ai_wait_.rec, rep, d, at, mine);
    ai_have = true;
  } else if(ai && ai_started_day_ == day) {
    ai_rec = J{{"result", "lost"}, {"why", "the AI call was cut by a restart: not asked again today"},
               {"cost_usd", cfg_.ai.timeout_cost_usd}, {"cost_estimated", true}};
    ai_have = true;
  }
  std::vector<HoldPlan> all;
  std::string why;
  bool ok = src_->plans(all, &why);
  std::map<std::string, Px> before_split;
  const std::vector<Split> splits = book_splits(day, all, before_split);
  std::vector<HoldPlan> plans;
  if(!ai) plans = ok ? step_plans(all, book_, at) : std::vector<HoldPlan>();
  else
    for(const auto &kv : book_.state().positions) plans.push_back(kv.second.plan);   // the AI adds its own below
  // the price each symbol is entered and sized at: the last 5-minute close by now (the old OSA's 09:40 trader cycle,
  // hold_trader.h last_price), else the previous trading day's close (the daily rule)
  J marks = J::object(), from = J::object(), pj = J::array();
  if(ai_have && ai_wait_.active && at == now) {   // the prices the AI was shown at its start (a longer call: today's now)
    marks = ai_wait_.marks;
    from = ai_wait_.from;
  }
  ai_wait_ = AiWait();
  auto mark = [&](const std::string &s) { mark_symbol(s, d, at, splits, before_split, marks, from); };
  for(const HoldPlan &p : plans) mark(p.symbol);
  for(const auto &kv : book_.state().positions) mark(kv.second.plan.symbol);
  for(const auto &kv : book_.state().tickets) mark(kv.second.symbol);   // the owner's manual tickets
  if(ai) {
    if(!ai_have) {
      std::vector<HoldPlan> ideas = ok ? step_plans(all, book_, at) : std::vector<HoldPlan>();
      for(const HoldPlan &p : ideas) mark(p.symbol);
      J r, c;
      std::string prompt, folder;
      Ts latest = ai_latest_start(d);
      if(cfg_.enabled && cycle_now >= latest)
        ai_rec = J{{"result", "skipped"},
                   {"why", "too late for today's AI call: the call window ended at " + cal::et_iso(latest).substr(11, 5) +
                               " ET (the close less ai.timeout_sec); the next trading day's morning step calls"},
                   {"cost_usd", 0.0}, {"checked_at", cycle_now}};
      else if(!ai_prepare(d, at, ideas, marks, ok, r, prompt, c, folder)) ai_rec = r;
      else {
        AiModel *model = ai_model();
        ModelReply rep;
        if(model->can_start() && model->start(prompt, c, folder, now, rep)) {
          // running: recorded first (so a restart never asks again today), then polled by the next cycles
          append_jsonl((fs::path(folder_) / "steps.jsonl").string(),
                       J{{"type", "ai_start"}, {"day", day}, {"now", now}, {"started", cycle_now}});
          ai_started_day_ = day;
          ai_count_call(day);
          ai_last_ = cycle_now;
          ai_wait_.active = true;
          ai_wait_.day = day;
          ai_wait_.started = cycle_now;
          ai_wait_.rec = r;
          ai_wait_.marks = marks;
          ai_wait_.from = from;
          notes.push_back(name_ + ": hold morning " + day + ": AI call started (polled, never waited on)");
          return;
        }
        if(!model->can_start()) rep = model->decide(prompt, c, folder, now);   // a stub or a recorded reply: at once
        ai_count_call(day);
        ai_rec = ai_finish(r, rep, d, at, mine);
      }
    }
    for(const HoldPlan &p : mine) {
      if(book_.mine(p.id)) continue;
      plans.push_back(p);
      mark(p.symbol);
    }
  }
  for(const HoldPlan &p : plans) pj.push_back(hold_plan_json(p));
  bool capped = hold_capped(cfg_.model, cfg_.run_mode, cfg_.production);
  J rec{{"type", "open"},     {"day", cal::iso(d)},     {"now", at},           {"model", model_name(cfg_.model)}, {"rules", kHoldRules},
        {"enabled", cfg_.enabled}, {"hold", hold_settings_json(cfg_.hold)}, {"plans_ok", ai ? true : ok}, {"plans", pj},
        {"marks", marks}, {"marks_from", from}, {"capped", capped}};
  J bars = new_bars(d, at);
  if(!bars.empty()) rec["bars5"] = bars;
  add_fills(rec, at, notes);
  if(!ok) rec["plans_error"] = why;
  if(ai) {
    rec["ai"] = ai_rec;
    ai_last_ = std::max(ai_last_, at);
  }
  add_halt(rec, at);
  append_jsonl((fs::path(folder_) / "steps.jsonl").string(), rec);   // first the inputs, then the step
  std::set<std::string> before;
  for(const auto &kv : book_.state().positions) before.insert(kv.first);
  apply(rec);
  save();
  if(trade_memory_on()) memory_lookups(d, at, before);   // shadow: after the step, never part of it (a rebuild is the same)
  notes.push_back(name_ + ": hold morning " + cal::iso(d) + ": " + std::to_string(book_.state().positions.size()) +
                  " positions, " + std::to_string(book_.open_orders().size()) + " orders" + (ok ? "" : " (plan book: " + why + ")") +
                  (ai ? ", AI " + ai_rec.value("result", std::string()) : ""));
}

bool HoldCore::ai_call_ended(const cal::Date &d, Ts now, ModelReply &rep) {
  if(now < cal::from_et(d, hold_end_minute(cfg_.hold, d))) return ai_model()->poll(now, rep);
  ai_model()->abandon();
  rep.error = "the AI call was still running at the close: stopped";
  rep.cost_usd = cfg_.ai.timeout_cost_usd;
  rep.cost_estimated = true;
  return true;
}

std::vector<Ts> HoldCore::ai_planned_times(const cal::Date &d) const {
  std::vector<Ts> out;
  if(!cfg_.ai.hold_call_times.empty()) {   // A488: the times named, after the morning step
    out.push_back(cal::from_et(d, cfg_.hold.open_at, 20));
    for(int m : cfg_.ai.hold_call_times)
      if(m > cfg_.hold.open_at && cal::from_et(d, m, 20) < ai_latest_start(d)) out.push_back(cal::from_et(d, m, 20));
    return out;
  }
  const int every = cfg_.ai.hold_every_min > 0 ? cfg_.ai.hold_every_min : hold_book_of(cfg_) == "fam" ? 355 : 60;
  for(Ts t = cal::from_et(d, cfg_.hold.open_at, 20); t < ai_latest_start(d); t += every * 60) out.push_back(t);
  return out;
}

// A488: the AI may choose the times of its calls still to come today ("next_calls"), as many as are left of the day's
std::vector<Ts> HoldCore::ai_call_times(const cal::Date &d) const {
  return ai_chosen_day_ == cal::iso(d) ? ai_chosen_ : ai_planned_times(d);
}

int HoldCore::ai_calls_left(const cal::Date &d) const {
  const int used = ai_used_day_ == cal::iso(d) ? ai_used_ : 0;
  return std::max(0, static_cast<int>(ai_planned_times(d).size()) - used);
}

void HoldCore::ai_count_call(const std::string &day) {
  if(ai_used_day_ != day) ai_used_ = 0;
  ai_used_day_ = day;
  ai_used_++;
}

void HoldCore::ai_choose_calls(const cal::Date &d, Ts now, const J &decision) {
  if(!decision.is_object() || !decision.contains("next_calls") || !decision["next_calls"].is_array()) return;
  std::set<Ts> times;
  const J &asked = decision["next_calls"];
  for(const J &x : asked) {
    int h = 0, m = 0;
    char more = 0;
    if(!x.is_string() || std::sscanf(x.get<std::string>().c_str(), "%2d:%2d%c", &h, &m, &more) != 2 || h < 0 || h > 23 || m < 0 || m > 59) continue;
    const Ts t = cal::from_et(d, h * 60 + m, 20);
    if(t > now && t < ai_latest_start(d)) times.insert(t);
  }
  if(times.empty() && !asked.empty()) return;   // none of them can be kept: the times stay as they were
  ai_chosen_day_ = cal::iso(d);
  ai_chosen_.assign(times.begin(), times.end());
  const size_t left = static_cast<size_t>(ai_calls_left(d));
  if(ai_chosen_.size() > left) ai_chosen_.resize(left);
}

// A call that fails (an error, a limit of the AI's provider) is not repeated: the core waits for the next call's time
bool HoldCore::ai_later(const cal::Date &d, Ts now, std::vector<std::string> &notes) {
  if(cfg_.model != ModelType::HoldAi) return false;
  const std::string day = cal::iso(d);
  if(ai_wait_.active) {
    ModelReply rep;
    if(ai_wait_.day != day) {   // left from an earlier day
      ai_model()->abandon();
      ai_wait_ = AiWait();
      return false;
    }
    if(!ai_call_ended(d, now, rep)) return false;
    ai_new_.clear();
    ai_rec_ = ai_finish(ai_wait_.rec, rep, d, now, ai_new_);
    ai_wait_ = AiWait();
    return true;
  }
  if(!ai_lost_day_.empty()) {
    const bool today = ai_lost_day_ == day;
    ai_lost_day_.clear();
    if(today) {
      ai_rec_ = J{{"result", "lost"}, {"why", "the AI call was cut by a restart: the next one is at its own time"},
                  {"cost_usd", cfg_.ai.timeout_cost_usd}, {"cost_estimated", true}};
      return true;
    }
  }
  if(!cfg_.enabled || now >= ai_latest_start(d) || (halt_from_ && halt_from_ <= now)) return false;
  // A486: a late call (the manager was down at its time) also takes the place of a call that is due right after it
  const std::vector<Ts> times = ai_call_times(d);
  Ts near = 0;
  if(ai_chosen_day_ != day)   // the AI's own times are kept as they are
    for(size_t i = 1; i < times.size(); i++) near = i == 1 ? (times[i] - times[i - 1]) / 2 : std::min(near, (times[i] - times[i - 1]) / 2);
  bool due = false;
  for(Ts t : times) due = due || (t <= now && t > ai_last_ && t - ai_last_ >= near);
  if(!due || ai_calls_left(d) == 0) return false;
  ai_last_ = now;
  audit::ActorScope scope(audit::kManager, name_);
  std::vector<HoldPlan> all;
  const bool ok = src_->plans(all, nullptr);
  std::map<std::string, Px> before;
  const std::vector<Split> splits = book_splits(day, all, before);
  const std::vector<HoldPlan> ideas = ok ? step_plans(all, book_, now) : std::vector<HoldPlan>();
  J marks = J::object(), from = J::object(), r, c;
  for(const HoldPlan &p : ideas) mark_symbol(p.symbol, d, now, splits, before, marks, from);
  for(const auto &kv : book_.state().positions) mark_symbol(kv.second.plan.symbol, d, now, splits, before, marks, from);
  std::string prompt, folder;
  if(!ai_prepare(d, now, ideas, marks, ok, r, prompt, c, folder)) {
    notes.push_back(name_ + ": no AI call at " + cal::hhmm(cal::to_et(now).minute) + ": " + r.value("why", std::string()));
    return false;
  }
  AiModel *model = ai_model();
  ModelReply rep;
  if(model->can_start() && model->start(prompt, c, folder, now, rep)) {
    append_jsonl((fs::path(folder_) / "steps.jsonl").string(), J{{"type", "ai_start"}, {"day", day}, {"now", now}, {"started", now}, {"later", true}});
    ai_started_day_ = day;
    ai_count_call(day);
    ai_wait_.active = true;
    ai_wait_.day = day;
    ai_wait_.started = now;
    ai_wait_.rec = r;
    return false;
  }
  if(!model->can_start()) rep = model->decide(prompt, c, folder, now);   // a stub or a recorded reply: at once
  ai_count_call(day);
  ai_new_.clear();
  ai_rec_ = ai_finish(r, rep, d, now, ai_new_);
  return true;
}

Ts HoldCore::ai_latest_start(const cal::Date &d) const {
  return cal::from_et(d, hold_end_minute(cfg_.hold, d)) - static_cast<Ts>(cfg_.ai.timeout_sec);
}

double HoldCore::ai_cost_today(const cal::Date &d) const {
  return book_.state().ai_day == cal::iso(d) ? book_.state().ai_cost : 0.0;
}

AiModel *HoldCore::ai_model() {
  if(ai_ext_) return ai_ext_;
  std::string key = std::to_string(static_cast<int>(cfg_.ai.backend)) + "|" + cfg_.ai.model + "|" + std::to_string(cfg_.ai.timeout_sec) + "|" +
                    std::to_string(cfg_.ai.timeout_cost_usd);
  if(!ai_own_ || key != ai_own_key_) {
    ai_own_key_ = key;
    if(cfg_.ai.backend == AiBackend::Live) ai_own_ = std::make_unique<CliModel>(cfg_.ai.model, cfg_.ai.timeout_sec, nullptr, cfg_.ai.timeout_cost_usd);
    else if(cfg_.ai.backend == AiBackend::Recorded) ai_own_ = std::make_unique<RecordedModel>(std::vector<RecordedDecision>());
    else ai_own_ = std::make_unique<StubModel>(J{{"schema", "hold_plan/1"}, {"plans", J::array()}});
  }
  return ai_own_.get();
}

// the core's own AI memory (docs/ai_cores.md "Memory"), and the memories its ai.memory_share_from names (read only);
// opened again when those settings change (the next step uses them, no restart)
void HoldCore::ai_memory_open() {
  std::string key = cfg_.ai.memory ? "on" : "off";
  for(const std::string &o : cfg_.ai.memory_share_from) key += "|" + o;
  key += "|" + std::to_string(cfg_.ai.max_notes_kb) + "|" + std::to_string(cfg_.ai.max_setups_kb);
  if(key == mem_key_) return;
  mem_key_ = key;
  mem_.reset();
  shared_.clear();
  if(!cfg_.ai.memory || prod_data_.empty()) return;
  mem_ = open_ai_memory(prod_data_, name_, memory_caps(cfg_.ai));
  for(const std::string &o : cfg_.ai.memory_share_from)
    if(o != name_) shared_.push_back(open_ai_memory(prod_data_, o, memory_caps(cfg_.ai), true));
}

bool HoldCore::ai_prepare(const cal::Date &d, Ts now, const std::vector<HoldPlan> &ideas, const J &marks, bool ideas_ok, J &r,
                          std::string &prompt, J &c, std::string &folder) {
  const AiSettings &ai = cfg_.ai;
  double cost = ai_cost_today(d);
  r = J{{"result", ""}, {"why", ""}, {"cost_usd", 0.0}};
  auto done = [&](const std::string &result, const std::string &why) {
    r["result"] = result;
    r["why"] = why;
    return false;
  };
  if(!cfg_.enabled) return done("skipped", "the core is disabled");
  if(ai.max_cost_usd_per_day > 0 && cost >= ai.max_cost_usd_per_day)   // the daily AI cost cap (kept in virtual, D18)
    return done("stopped", "max_cost_usd_per_day reached: no AI call today");
  if(prompt_dir_.empty() || !read_text((fs::path(prompt_dir_) / ai.prompt_file).string(), prompt) || prompt.empty())
    return done("error", "no prompt file " + ai.prompt_file);
  ai_memory_open();
  AiModel *model = ai_model();
  std::vector<std::string> read;
  if(mem_ && !mem_->folder().empty()) read.push_back(mem_->folder());
  for(const auto &m : shared_)
    if(!m->folder().empty()) read.push_back(m->folder());
  std::string no_table;
  const bool have_table = refresh_market_table(osa_data_, prod_data_, now, &no_table);
  if(have_table) read.push_back(market_table_dir(prod_data_));
  const J learning = learning_context(prod_data_);   // A472
  if(!learning.is_null()) read.push_back(learning_tables_dir(prod_data_));
  model->set_read_paths(read);
  // the context: the plan book's plans as ideas, the book, the money and the caps that apply
  std::string book = hold_book_of(cfg_);
  J ij = J::array(), pos = J::array();
  for(const HoldPlan &p : ideas) {
    J t = J::array();
    for(const HoldTarget &x : p.targets) t.push_back(J{{"price", dollars(x.price)}, {"part", x.part}});
    ij.push_back(J{{"ticker", p.symbol}, {"plan_id", p.id}, {"score", p.score}, {"entry_high", dollars(p.entry_high)},
                   {"stop", dollars(p.stop)}, {"targets", t}, {"max_hold", cal::et_iso(p.max_hold)},
                   {"last", marks.contains(p.symbol) ? J(dollars(marks[p.symbol].get<Px>())) : J(nullptr)}});
  }
  for(const auto &kv : book_.state().positions) {
    const HoldPosition &p = kv.second;
    Px m = marks.contains(p.plan.symbol) ? marks[p.plan.symbol].get<Px>() : book_.mark_of(p.plan.symbol);
    J t = J::array();
    for(size_t i = 0; i < p.plan.targets.size(); i++)
      if(p.plan.targets[i].price > 0) t.push_back(J{{"price", dollars(p.plan.targets[i].price)}, {"part", p.plan.targets[i].part},
                    {"sold", p.filled.count("t" + std::to_string(i + 1)) > 0}});
    pos.push_back(J{{"ticker", p.plan.symbol}, {"plan_id", kv.first}, {"own_plan", p.plan.ai}, {"side", p.is_short() ? "short" : "long"}, {"shares", p.shares},
                    {"targets", t}, {"max_hold", p.plan.max_hold < hold_no_end() ? J(cal::et_iso(p.plan.max_hold)) : J(nullptr)},
                    {"stop_check", p.plan.stop_rule == "weekly_close" ? "week_end" : "every_bar"}, {p.is_short() ? "sell" : "buy", dollars(p.plan.entry_high)},
                    {"good_until", p.open ? J(nullptr) : J(cal::et_iso(p.plan.entry_by).substr(0, 10))}, {"setup", p.plan.setup}, {"reason", p.plan.reason},
                    {"avg", dollars(p.avg())}, {"stop", dollars(p.stop)}, {"waiting", !p.open}, {"adopted", p.adopted},
                    {"last", m > 0 ? J(dollars(m)) : J(nullptr)}, {"exiting", p.exiting}});
  }
  // A462: the news and the facts of every stock in the ideas and the book, with each AI call
  std::set<std::string> syms;
  for(const HoldPlan &p : ideas) syms.insert(p.symbol);
  for(const auto &kv : book_.state().positions) syms.insert(kv.second.plan.symbol);
  J facts = src_->facts(syms), news = hold_news(prod_data_, syms, d, now);
  for(const std::string &s : syms) {
    J pf = hold_price_facts([&](const cal::Date &x, Bar &b) { return src_->bar(s, x, b); }, d,
                            marks.contains(s) ? marks[s].get<Px>() : book_.mark_of(s));
    if(!pf.is_null()) facts[s]["price"] = pf;
    if(news.contains(s)) facts[s]["news"] = news[s];
  }
  Money spendable = book_.state().cash - book_.working_buys();
  c = J{{"schema", "hold_context/1"},
      {"core", name_},
      {"day", cal::iso(d)},
      {"now", cal::et_iso(now)},
      {"book", book},
      {"ideas", ij},
      {"ideas_ok", ideas_ok},
      {"positions", pos},
      {"facts", facts},
      {"news_days", kHoldNewsDays},
      {"cash", dollars(book_.state().cash)}};
  if(have_table)
    c["market_table"] = J{{"folder", market_table_dir(prod_data_)}, {"files", {"by_change.csv", "by_dollar_volume.csv", "by_gap.csv", "all.csv"}},
                          {"time", cal::et_iso(market_table_time())}, {"age_sec", now - market_table_time()}};
  else c["market_table"] = J{{"missing", no_table}};
  if(!learning.is_null()) c["learning"] = learning;
  c["calls"] = J::array();
  for(Ts t : ai_call_times(d)) c["calls"].push_back(cal::hhmm(cal::to_et(t).minute));
  c["calls_left"] = std::max(0, ai_calls_left(d) - 1);   // after this one
  c["session"] = J{{"from", cal::hhmm(hold_start_minute(cfg_.hold))}, {"to", cal::hhmm(hold_end_minute(cfg_.hold, d))}};
  if(!hold_capped(cfg_.model, cfg_.run_mode, cfg_.production)) {
    c["risk"] = J{{"mode", "own"},
                  {"cash", dollars(book_.state().cash)},
                  {"equity", dollars(book_.equity())},
                  {"buying_power", dollars(std::max<Money>(spendable, 0))},
                  {"default_size_dollars", cfg_.hold.plan_dollars},
                  {"ai_cost_today_usd", cost},
                  {"max_cost_usd_per_day", ai.max_cost_usd_per_day}};
  } else {
    c["risk"] = J{{"mode", "rules"}};
    c["limits"] = hold_settings_json(cfg_.hold);
  }
  if(mem_) {
    c["memory"] = mem_->read_context(ai.memory_trades_in_context);
    if(!shared_.empty()) {
      J sh = J::array();
      for(const auto &m : shared_) sh.push_back(m->read_context(0));
      c["shared_memory"] = sh;
    }
  }
  folder = (fs::path(folder_) / "ai" / cal::iso(d)).string();
  std::error_code ec;
  fs::create_directories(folder, ec);
  return true;
}

J HoldCore::ai_finish(J r, const ModelReply &rep, const cal::Date &d, Ts now, std::vector<HoldPlan> &out) {
  auto done = [&](const std::string &result, const std::string &why) {
    r["result"] = result;
    r["why"] = why;
    return r;
  };
  std::string book = hold_book_of(cfg_);
  r["cost_usd"] = rep.cost_usd;
  if(rep.cost_estimated) r["cost_estimated"] = true;   // a timed-out AI CLI call: ai.timeout_cost_usd (A143)
  if(!rep.ok) return done("error", rep.error);
  if(!rep.fresh) return done("none", "no new decision");
  std::string bad = validate_hold_plan(rep.decision);
  r["decision"] = rep.decision;
  ai_choose_calls(d, now, rep.decision);
  if(!bad.empty()) return done("rejected", "malformed hold_plan/1: " + bad);
  if(rep.decision.contains("screen") && rep.decision["screen"].is_array() && !prod_data_.empty()) {   // A469: its list of stocks
    int bad_picks = 0;
    const J picks = clean_screen_picks(rep.decision["screen"], &bad_picks);
    std::string why;
    if(write_screen(prod_data_, name_, now, market_table_time(), picks, json_text(rep.decision, "screen_why"), &why))
      r["screen"] = J{{"picks", picks.size()}, {"left_out", bad_picks}};
    else r["screen"] = J{{"error", why}};
  }
  if(rep.decision.contains("suggest") && rep.decision["suggest"].is_array() && !prod_data_.empty()) {   // A472: written down, never applied
    int bad_ones = 0;
    const J list = clean_suggestions(rep.decision["suggest"], &bad_ones);
    std::string why;
    if(write_suggestions(prod_data_, name_, now, list, &why)) r["suggest"] = J{{"kept", list.size()}, {"left_out", bad_ones}};
    else r["suggest"] = J{{"error", why}};
  }
  refresh_market_table(osa_data_, prod_data_, now);   // the first prices of the stocks it chose: of now, not of the call's start
  J left = J::array();
  out = hold_ai_plans(rep.decision, d, now, book, &left, cfg_.hold.extended_hours);
  if(std::any_of(out.begin(), out.end(), [](const HoldPlan &p) { return p.is_short; })) {   // A470: written with the trade
    const std::map<std::string, std::string> borrow = borrow_list(osa_data_);
    for(HoldPlan &p : out)
      if(p.is_short && borrow.count(p.symbol)) p.borrow = borrow.at(p.symbol);
  }
  std::set<std::string> ids;   // a stock named again by a later call of the day is a new plan
  for(HoldPlan &p : out) {
    const std::string first = "ai-" + cal::iso(d) + "-" + p.symbol;
    for(int n = 2; book_.mine(p.id) || ids.count(p.id); n++) p.id = first + "-" + std::to_string(n);
    ids.insert(p.id);
  }
  if(!left.empty()) r["left_out"] = left;
  return done("ok", std::to_string(out.size()) + " plans" + (left.empty() ? "" : ", " + std::to_string(left.size()) + " not an order"));
}

void HoldCore::ai_after_close(const cal::Date &d, Ts now, std::vector<std::string> &notes, bool again) {
  ai_memory_open();
  if(!mem_) return;
  std::string day = cal::iso(d);
  double realized = 0;
  for(const ClosedHold &c : book_.state().closed) {   // the AI plans closed today, once each (by the record id)
    if(!c.ai || c.closed != day) continue;
    realized += dollars(c.realized);
    if(c.invested <= 0) continue;
    TradeRecord t;
    t.core = name_;
    t.model = "hold_ai";
    t.day = day;
    t.symbol = c.symbol;
    t.setup = c.setup.empty() ? "untagged" : c.setup;
    t.side = c.is_short ? "short" : "long";
    t.entry_bucket = "open";
    t.price_band = "unknown";
    t.gap_bucket = t.rvol_bucket = t.news = "unknown";
    cal::Date ed;
    t.entered = cal::parse_date(c.entered, ed) ? cal::from_et(ed, 570) : 0;
    t.closed = now;
    t.hold_min = t.entered ? static_cast<int>((now - t.entered) / 60) : 0;
    t.pnl = dollars(c.realized);
    if(c.risk > 0) t.r_mult = static_cast<double>(c.realized) / static_cast<double>(c.risk);
    t.source = "osa";
    std::string why;
    mem_->add_trade(t, &why);
  }
  if(!cfg_.ai.memory) return;
  // A490: every call of the day, what became of its plans, and the fills. The review was told of the morning call only, and
  // of no fill, order or refusal: on 12/23 both AI cores noted "no fills" on a day they bought six stocks
  int proposals = 0;
  MemoryReviewInput in;
  for(const J &r : read_jsonl((fs::path(folder_) / "steps.jsonl").string())) {
    if(r.value("day", "") != day || !r.contains("ai") || !r["ai"].is_object()) continue;
    const J &ai = r["ai"];
    J x{{"time", cal::et_iso(r.value("now", Ts(0)))}, {"result", ai.value("result", "")}, {"why", ai.value("why", "")}};
    if(ai.contains("decision")) {
      x["decision"] = ai["decision"];
      if(ai["decision"].is_object() && ai["decision"].contains("plans") && ai["decision"]["plans"].is_array())
        proposals += static_cast<int>(ai["decision"]["plans"].size());
    }
    if(ai.contains("left_out")) x["left_out"] = ai["left_out"];
    in.decisions.push_back(x);
  }
  for(const J &r : read_jsonl((fs::path(folder_) / "journal.jsonl").string())) {
    if(r.value("time", std::string()).substr(0, 10) != day) continue;
    const std::string type = r.value("type", "");
    if(type == "fill") in.fills.push_back(r);
    else if(type == "refused" || type == "skip" || type == "wait" || type == "ai_not_taken") in.refused.push_back(r);
  }
  std::string review;
  if(prompt_dir_.empty() || !read_text((fs::path(prompt_dir_) / cfg_.ai.review_prompt_file).string(), review)) return;
  in.core = name_;
  in.again = again;
  in.day = day;
  in.now = now;
  in.realized_today = realized;
  in.proposals = proposals;
  in.cost_today = ai_cost_today(d);
  for(const auto &kv : book_.state().positions)   // A281 (H19): the holds still open at the review
    if(kv.second.open && kv.second.shares > 0)
      in.holding.push_back(J{{"symbol", kv.second.plan.symbol}, {"side", kv.second.is_short() ? "short" : "long"}, {"qty", kv.second.shares},
                             {"avg", dollars(kv.second.cost) / static_cast<double>(kv.second.shares)},
                             {"last", dollars(book_.mark_of(kv.second.plan.symbol))}, {"stop", dollars(kv.second.stop)},
                             {"entered", kv.second.entered}, {"setup", kv.second.plan.setup}, {"reason", kv.second.plan.reason}});
  // A223 (as A181): the review is started, never waited on, where the model can (the AI CLI); ai_poll polls it
  if(begin_memory_review(*ai_model(), *mem_, shared_, review, cfg_.ai, in, review_job_)) {
    review_wait_ = true;
    review_day_ = day;
    review_started_ = cal::iso(cal::to_et(now).date);
    notes.push_back(name_ + ": AI memory review " + day + " started (polled, never waited on)");
    return;
  }
  ai_review_done(d, now, review_job_.out, notes);
}

std::string review_again_path(const std::string &prod_data, const std::string &core) {
  return (fs::path(prod_data) / "cores" / core / "hold" / "review_again.json").string();
}

void HoldCore::ai_review_again(Ts now, std::vector<std::string> &notes) {
  const std::string path = (fs::path(folder_) / "review_again.json").string();
  std::error_code ec;
  if(ai_running() || !fs::exists(path, ec)) return;   // one at a time: it waits for a call or a review that is running
  fs::remove(path, ec);
  const HoldState &st = book_.state();
  cal::Date d;
  const bool open_day = std::max(st.last_open, st.last_start) > st.last_close;
  if(cfg_.model != ModelType::HoldAi || !cfg_.ai.memory || open_day || !cal::parse_date(st.last_close, d)) {
    notes.push_back(name_ + ": AI memory review not run again: " +
                    (open_day ? "the trading day has begun" : cfg_.model != ModelType::HoldAi || !cfg_.ai.memory ? "no AI memory" : "no closed day"));
    return;
  }
  ai_after_close(d, now, notes, true);
}

void HoldCore::ai_poll(Ts now, std::vector<std::string> &notes) {
  if(!review_wait_) return;
  cal::Date d;
  cal::parse_date(review_day_, d);
  ModelReply r;
  if(cal::iso(cal::to_et(now).date) != review_started_) {   // still running at the day end: stopped and logged as the day's review
    ai_model()->abandon();
    r.error = "the review was still running at the day end: stopped";
  } else if(!ai_model()->poll_review(now, r)) {
    return;
  }
  review_wait_ = false;
  if(!mem_) return;
  ai_review_done(d, now, end_memory_review(*mem_, review_job_, r), notes);
}

void HoldCore::ai_review_done(const cal::Date &d, Ts now, const MemoryReviewResult &res, std::vector<std::string> &notes) {
  std::string day = cal::iso(d);
  if(res.already) return;
  J rec{{"type", "ai_review"}, {"day", day}, {"now", now}, {"result", res.result}, {"why", res.why}, {"cost_usd", res.cost_usd}};
  if(!res.version.empty()) rec["version"] = res.version;
  append_jsonl((fs::path(folder_) / "steps.jsonl").string(), rec);
  apply(rec);
  book_.journal(J{{"type", "ai_review"}, {"result", res.result}, {"why", res.why}, {"cost_usd", res.cost_usd}}, now);
  save();
  notes.push_back(name_ + ": AI memory review " + day + ": " + res.result);
}

bool HoldCore::close_step(const cal::Date &d, Ts now, bool force, std::vector<std::string> &notes) {
  audit::ActorScope scope(audit::kManager, name_);
  const std::set<std::string> syms = book_symbols();
  J bars = J::object(), bars5 = new_bars(d, now), fallback = J::array();
  bool any = false;
  for(const std::string &s : syms) {
    Bar b;
    if(src_->bar(s, d, b)) bars[s] = bar_json(b);
    const bool five = bars5.contains(s) || book_.state().fed.count(s);
    if(!five) fallback.push_back(s);   // no 5-minute bars in the feed today: the daily rule (F14)
    any = any || five || bars.contains(s);
  }
  if(!syms.empty() && !any && !force) return false;   // the day's bars are not there yet
  std::vector<HoldPlan> all;
  std::string why;
  bool ok = src_->plans(all, &why);
  J pj = J::array();
  if(ok)
    for(const HoldPlan &p : step_plans(all, book_, now)) pj.push_back(hold_plan_json(p));
  J rec{{"type", "close"},    {"day", cal::iso(d)},     {"now", now},           {"model", model_name(cfg_.model)}, {"rules", kHoldRules},
        {"enabled", cfg_.enabled}, {"hold", hold_settings_json(cfg_.hold)}, {"plans_ok", ok}, {"plans", pj},
        {"bars", bars},       {"bars5", bars5},         {"daily_fallback", fallback},
        {"symbols_without_bar", static_cast<int>(syms.size() - bars.size())}};
  if(!ok) rec["plans_error"] = why;
  add_fills(rec, now, notes);
  add_halt(rec, now);
  append_jsonl((fs::path(folder_) / "steps.jsonl").string(), rec);
  apply(rec);
  no_bar_.clear();
  no_bar_day_ = cal::iso(d);
  for(const std::string &s : syms)
    if(!bars.contains(s) && !bars5.contains(s) && !book_.state().fed.count(s)) no_bar_.push_back(s);
  fallback_day_ = cal::iso(d);
  fallback_.clear();
  for(const J &x : fallback) fallback_.push_back(x.get<std::string>());
  save();
  if(trade_memory_on()) memory_record(now);
  if(cfg_.model == ModelType::HoldAi) ai_after_close(d, now, notes);
  write_status(now);
  notes.push_back(name_ + ": hold evening " + cal::iso(d) + ": equity " + J(dollars(book_.equity())).dump() + ", " +
                  std::to_string(book_.state().positions.size()) + " positions" +
                  (syms.size() > bars.size() ? ", " + std::to_string(syms.size() - bars.size()) + " symbols without a bar" : "") +
                  (fallback.empty() ? "" : ", " + std::to_string(fallback.size()) + " on the daily rule (no 5-minute bars)"));
  return true;
}

J HoldCore::halt_record(Ts now) const {
  if(!halt_from_ || halt_from_ > now) return J();
  return J{{"from", halt_from_}, {"why", halt_why_}};
}

J HoldCore::status(Ts now) const {
  J s = book_.equity_json();
  s["core"] = name_;
  s["model"] = model_name(cfg_.model);
  s["enabled"] = cfg_.enabled;
  s["last_open"] = book_.state().last_open;
  s["last_close"] = book_.state().last_close;
  if(book_.state().last_bars) s["last_bars"] = cal::et_iso(book_.state().last_bars);     // the 5-minute bars were read
  if(book_.state().last_trade) s["last_pass"] = cal::et_iso(book_.state().last_trade);   // the last trading pass
  s["steps"] = book_.state().steps;
  s["checked_at"] = cal::et_iso(now);
  if(cfg_.model == ModelType::HoldAi) s["ai_running"] = ai_running();   // A223
  if(halt_from_) s["halt"] = J{{"from", cal::et_iso(halt_from_)}, {"why", halt_why_}};
  // the symbols of the last evening step that had no 5-minute bars in the old OSA's feed (the daily rule): a WARN
  // line in the takeover's ready checks when not 0 (F14)
  s["daily_fallback_day"] = fallback_day_;
  s["daily_fallback_count"] = static_cast<int>(fallback_.size());
  s["daily_fallback"] = fallback_;
  if(trade_memory_on())
    s["memory"] = J{{"mode", "shadow"}, {"day", mem_day_}, {"lookups", mem_lookups_}, {"poor", mem_poor_}, {"applied", 0},
                    {"recorded", mem_recorded_}};
  return s;
}

// ---------------- trade_memory (shadow) ----------------

bool HoldCore::trade_memory_on() const {
  return tmem_ && cfg_.memory.enabled && (cfg_.model == ModelType::TamRules || cfg_.model == ModelType::FamRules);
}

static std::string lower_text(std::string s) {
  for(char &c : s) c = static_cast<char>(std::tolower(static_cast<unsigned char>(c)));
  return s;
}

void HoldCore::memory_lookups(const cal::Date &d, Ts now, const std::set<std::string> &before) {
  const MemorySettings &m = cfg_.memory;
  std::string day = cal::iso(d);
  if(mem_day_ != day) {
    mem_day_ = day;
    mem_lookups_ = mem_poor_ = 0;
  }
  std::string regime;
  for(const auto &kv : book_.state().positions) {
    const HoldPosition &p = kv.second;
    if(before.count(kv.first) || p.adopted != day) continue;
    if(regime.empty()) regime = regime_ ? regime_(day) : "unknown";
    if(regime.empty()) regime = "unknown";
    TradeRecord q;
    q.core = name_;
    q.model = model_name(cfg_.model);
    q.symbol = p.plan.symbol;
    q.plan_id = kv.first;
    q.setup = p.plan.rating.empty() ? "unknown" : lower_text(p.plan.rating);
    q.score_band = score_band(p.plan.score);
    q.entry_bucket = "open";
    q.price_band = price_band(dollars(p.plan.entry_high));
    q.gap_bucket = q.rvol_bucket = q.news = "unknown";
    q.regime = regime;
    q.entry_day = day;
    MemoryStats st = tmem_->lookup(q, m.keys, d, m.lookback_days);   // closed holds of earlier days only
    MemoryVerdict v = memory_verdict(m, st);
    v.applied = false;   // shadow only on a hold core: the plan, its orders and its size stay as they are
    mem_lookups_++;
    if(v.verdict == "poor") mem_poor_++;
    J keys = J::object();
    for(const std::string &k : m.keys) keys[k] = q.key(k);
    append_jsonl((fs::path(folder_) / "decisions.jsonl").string(),
                 J{{"type", "memory"}, {"day", day}, {"time", cal::et_iso(now)}, {"plan_id", kv.first}, {"symbol", q.symbol},
                   {"model", q.model}, {"mode", "shadow"}, {"keys", keys}, {"stats", st.to_json()}, {"verdict", v.verdict},
                   {"action", v.action}, {"applied", false}, {"lookback_days", m.lookback_days}, {"min_samples", m.min_samples}});
  }
}

void HoldCore::memory_record(Ts) {
  for(const ClosedHold &c : book_.state().closed) {
    if(c.ai || c.invested <= 0) continue;   // never bought: nothing to learn from (hold_ai: its own memory)
    cal::Date cd, ed;
    if(!cal::parse_date(c.closed, cd)) continue;
    TradeRecord r;
    r.core = name_;
    r.model = model_name(cfg_.model);
    r.day = c.closed;
    r.symbol = c.symbol;
    r.plan_id = c.plan_id;
    r.closed = cal::from_et(cd, cal::close_minute(cd));   // the close of its day: the same id on every scan
    if(tmem_->has(r.id())) continue;
    bool have_entry = cal::parse_date(c.entered, ed);
    r.entry_day = have_entry ? c.entered : "unknown";
    r.setup = c.rating.empty() ? "unknown" : lower_text(c.rating);
    r.score_band = score_band(c.score);
    r.entry_bucket = "open";
    r.price_band = c.bought > 0 ? price_band(dollars(c.invested) / static_cast<double>(c.bought)) : "unknown";
    r.gap_bucket = r.rvol_bucket = r.news = "unknown";
    r.regime = have_entry && regime_ ? regime_(c.entered) : "unknown";
    if(r.regime.empty()) r.regime = "unknown";
    r.entered = have_entry ? cal::from_et(ed, 570) : 0;
    r.hold_min = r.entered ? static_cast<int>((r.closed - r.entered) / 60) : 0;
    r.hold_days = have_entry ? static_cast<int>(cal::days_from_civil(cd) - cal::days_from_civil(ed)) : -1;
    r.pnl = dollars(c.realized);
    r.r_mult = c.risk > 0 ? static_cast<double>(c.realized) / static_cast<double>(c.risk) : 0;
    r.exit_reason = c.reason.empty() ? "unknown" : c.reason;
    r.source = "osa";
    std::string why;
    if(tmem_->add(r, &why)) mem_recorded_++;
  }
}

bool HoldManager::wants_trade_memory() const {
  for(const auto &kv : host_.cores()) {
    const CoreState &st = kv.second;
    if(st.good && (st.cfg.model == ModelType::TamRules || st.cfg.model == ModelType::FamRules) && st.cfg.memory.enabled &&
       mine(kv.first, st))
      return true;
  }
  return false;
}

std::vector<std::string> HoldManager::cycle(Ts now, bool begin_host_cycle) {
  std::vector<std::string> notes;
  if(begin_host_cycle)
    for(const CoreHost::Change &c : host_.begin_cycle(now, "hold"))
      notes.push_back(c.core + ": " + c.action + (c.detail.empty() ? "" : " - " + c.detail));
  cal::EtTime et = cal::to_et(now);
  std::set<std::string> seen;
  std::string prod = host_.production();
  failed_.clear();
  warnings_.clear();
  for(const auto &kv : host_.cores()) {
    const CoreState &st = kv.second;
    if(!st.good || !is_hold_model(st.cfg.model)) continue;
    if(!mine(kv.first, st)) continue;   // A210: the other group's manager steps it
    const std::string &name = kv.first;
    seen.insert(name);
    // A183: each hold core's step is contained: an exception (a bad file, a source that throws) is that core's,
    // noted and retried next cycle; the cores after it still run (before, it ended the whole hold cycle every time)
    try {
    std::string m = hold_book_of(st.cfg);
    auto &slot = cores_[name];
    HoldSource *src = sources_.count(name) ? sources_[name] : nullptr;
    if(!src) {
      auto &own = own_[name];
      OsaHoldSource want(o_.osa_data, m, st.cfg.osa_core);
      auto *have = dynamic_cast<OsaHoldSource *>(own.get());
      if(!have || have->plan_path() != want.plan_path()) own = std::make_unique<OsaHoldSource>(o_.osa_data, m, st.cfg.osa_core);
      src = own.get();
    }
    if(!slot) {
      slot = std::make_unique<HoldCore>(name, (fs::path(o_.prod_data) / "cores" / name / "hold").string(), st.cfg, src);
      slot->set_ai_env(o_.prod_data, o_.repo.empty() ? std::string() : (fs::path(o_.repo) / "osa_prod" / "cpp" / "prompts").string(), o_.osa_data);
      slot->load(notes);
    }
    HoldCore &c = *slot;
    c.set_config(st.cfg);   // the newest good core.json, every cycle (a model or book change: the next step)
    c.set_production(name == prod);   // the registry's production core, every cycle (as the SIP manager's update_guards)
    c.set_halt(halt_from_, halt_why_);
    c.set_source(src);
    if(ai_models_.count(name)) c.set_ai_model(ai_models_[name]);
    if(tmem_) {
      RegimeOfDay rg = regime_;
      if(!rg) {
        std::string od = o_.osa_data, prod_root = o_.prod_data;
        rg = [od, prod_root](const std::string &day) {
          cal::Date x;
          return cal::parse_date(day, x) ? std::string(regime_name(market_regime(od, prod_root, x).label)) : std::string("unknown");
        };
      }
      c.set_trade_memory(tmem_, rg);
    } else {
      c.set_trade_memory(nullptr, nullptr);
    }
    // A436: a day whose evening step never ran (the manager was down past midnight) is closed first: its orders fill on
    // its own bars, before the next morning step throws them away
    cal::Date open_day;
    const std::string last_open = std::max(c.book().state().last_open, c.book().state().last_start);
    if(!last_open.empty() && last_open < cal::iso(et.date) && c.book().state().last_close < last_open && cal::parse_date(last_open, open_day)) {
      c.close_step(open_day, cal::from_et(open_day, hold_end_minute(st.cfg.hold, open_day) + st.cfg.hold.close_delay_min), true, notes);
      notes.push_back(name + ": the evening of " + last_open + " was missed: closed now on its own bars");
    }
    const cal::Date &d = et.date;
    const bool trading = cal::is_trading_day(d);
    // the shares held: their stops, targets and exits work from the open (before a manual order of today is read)
    if(trading && c.active() && !c.start_done(d) && now >= cal::from_et(d, hold_start_minute(st.cfg.hold))) c.start_step(d, notes);
    bool asked = false;
    {   // the owner's manual orders, in id order (a hold core takes them any time: while the market is
        // open the trading pass right after them carries them out, else the next morning step)
      std::string core_dir = (fs::path(o_.prod_data) / "cores" / name).string();
      for(const std::string &f : manual_request_files(core_dir)) {
        J q;
        std::string why;
        J res = read_json(f, q, &why) ? c.manual(q, now) : J{{"status", "error"}, {"reason", why}};
        answer_manual_request(core_dir, f, q, res);
        asked = true;
        notes.push_back(name + ": manual " + json_text(q, "action", "?") + " " + json_text(q, "symbol") + ": " + json_text(res, "status"));
      }
    }
    if(!c.no_bar().empty()) {
      std::string list;
      for(const std::string &s : c.no_bar()) list += (list.empty() ? "" : ", ") + s;
      warnings_[name] = {c.no_bar_day(), "no price bar on " + c.no_bar_day() + " for " + list + ": its orders, stop and targets were not checked that day"};
    }
    c.ai_review_again(now, notes);
    c.ai_poll(now, notes);   // A223: a hold_ai review that is running: polled, never waited on
    if(!trading || !c.active()) continue;
    // the morning step at open_at:20, like the old OSA's trader cycle (09:40:20): its orders work from the next
    // 5-minute bar, and the price it reads is the last bar closed by then
    Ts open_t = cal::from_et(d, st.cfg.hold.open_at, 20);
    Ts close_t = cal::from_et(d, hold_end_minute(st.cfg.hold, d) + st.cfg.hold.close_delay_min);
    if(now >= open_t && !c.open_done(d)) c.open_step(d, open_t, notes, now);
    if(c.start_done(d) && !c.close_done(d) && now < close_t) {
      bool pass = false;
      const bool ai = c.open_done(d) && c.ai_later(d, now, notes);
      if(c.open_done(d) && now < cal::from_et(d, hold_end_minute(st.cfg.hold, d))) {
        pass = asked;
        pass = ai || pass;
        for(Ts t : hold_pass_times(m, d, st.cfg.hold.extended_hours)) pass = pass || (t <= now && t > std::max(c.book().state().last_trade, open_t));
      }
      c.intraday_step(d, now, pass, notes);
    }
    if(now >= close_t && c.open_done(d) && !c.close_done(d)) {
      bool force = now >= cal::from_et(d, 20 * 60);
      if(c.close_step(d, close_t, force, notes)) waiting_.erase(name);
      else if(waiting_[name] != cal::iso(d)) {
        waiting_[name] = cal::iso(d);
        notes.push_back(name + ": hold evening " + cal::iso(d) + " waits for the day's bars (at 20:00 it runs with what is there)");
      }
    }
    } catch(const std::exception &e) {
      failed_[name] = e.what();
      notes.push_back(name + ": hold step failed (" + std::string(e.what()) + "): retried next cycle");
    }
  }
  for(auto it = cores_.begin(); it != cores_.end();)
    if(!seen.count(it->first)) it = cores_.erase(it);
    else ++it;
  write_hold_symbols();
  return notes;
}

J HoldManager::hold_symbols() const {
  std::set<std::string> all;
  J per = J::object();
  for(const auto &kv : cores_) {
    std::set<std::string> mine;
    for(const auto &p : kv.second->book().state().positions) mine.insert(p.second.plan.symbol);   // held or adopted
    per[kv.first] = J(std::vector<std::string>(mine.begin(), mine.end()));
    all.insert(mine.begin(), mine.end());
  }
  return J{{"schema", "hold_symbols/1"}, {"symbols", std::vector<std::string>(all.begin(), all.end())}, {"cores", per}};
}

std::string hold_symbols_path(const std::string &prod_data, const std::string &suffix) {
  return prod_data + "/var/hold/hold_symbols" + suffix + ".json";
}

// D45: the hold books' symbols for the market feed's one 5-minute feed (cpp/src/data/market reads this file); written
// only when it changes
void HoldManager::write_hold_symbols() {
  if(o_.prod_data.empty()) return;
  std::string text = hold_symbols().dump(1) + "\n";
  if(text == symbols_written_) return;
  std::string path = hold_symbols_path(o_.prod_data, suffix_), have;
  if(read_text(path, have) && have == text) {
    symbols_written_ = text;
    return;
  }
  std::error_code ec;
  fs::create_directories(fs::path(path).parent_path(), ec);
  if(atomic_write(path, text)) symbols_written_ = text;
}

J HoldManager::status(Ts now) const {
  J s = J::object();
  for(const auto &kv : cores_) s[kv.first] = kv.second->status(now);
  return s;
}

}  // namespace osa
