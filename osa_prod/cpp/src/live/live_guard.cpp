// SPDX-License-Identifier: GPL-3.0-or-later
#include "live_guard.h"

#include <filesystem>

#include "audit.h"
#include "broker_switches.h"
#include "calendar.h"

namespace fs = std::filesystem;

namespace osa {

LiveGuard::LiveGuard(GuardOptions o) : o_(std::move(o)) {
  if(!o_.root.empty()) alerts_ = std::make_unique<AlertLog>((fs::path(o_.root) / "var" / "alerts.jsonl").string());
  J j;
  if(!o_.state_path.empty() && read_json(o_.state_path, j) && j.is_object()) {   // a restart in the same day
    tripped_ = j.value("tripped", false);
    trip_why_ = j.value("trip_reason", "");
    trip_time_ = j.value("trip_time", "");
    peak_set_ = j.contains("peak");
    peak_ = j.value("peak", Money(0));
    if(j.contains("entry_stops") && j["entry_stops"].is_object())
      for(auto it = j["entry_stops"].begin(); it != j["entry_stops"].end(); ++it) entry_stop_[it.key()] = it.value().get<Px>();
  }
}

void LiveGuard::save() const {
  if(o_.state_path.empty()) return;
  J es = J::object();
  for(const auto &kv : entry_stop_) es[kv.first] = kv.second;
  J j{{"core", o_.core}, {"tripped", tripped_}, {"trip_reason", trip_why_}, {"trip_time", trip_time_}, {"entry_stops", es}};
  if(peak_set_) j["peak"] = peak_;
  atomic_write(o_.state_path, j.dump(1) + "\n");
}

void LiveGuard::alert(const std::string &key, const std::string &level, const std::string &text, Ts now) {
  if(alerts_) alerts_->raise("live:" + o_.core + ":" + key, level, o_.core + ": " + text, now);
}

void LiveGuard::block(const std::string &key, const std::string &why, Ts now) {
  auto it = blocks_.find(key);
  if(it != blocks_.end() && it->second == why) return;
  blocks_[key] = why;
  alert("block:" + key, "error", "new entries blocked: " + why, now);
}

void LiveGuard::unblock(const std::string &key, Ts now) {
  if(blocks_.erase(key)) alert("unblock:" + key, "info", "block cleared: " + key, now);
}

static bool lowers_risk(const OrderIntent &o) { return o.purpose != Purpose::Entry; }

std::string LiveGuard::check(const OrderIntent &o, const Session &s, Ts now) {
  std::string why;
  if(o.purpose == Purpose::Entry) {
    if(halt_on(o_.root, &why)) return "HALT is on (" + why + ")";
    if(tripped_) return "the breaker tripped (" + trip_why_ + "): no new entry today";
    if(!blocks_.empty()) return "new entries blocked: " + blocks_.begin()->second;
    if(o.risk_stop <= 0) return "an entry without a stop is refused in paper / live";
    Px price = o.type == OrderType::Limit ? o.limit : o.stop;
    if(o.type == OrderType::Market) return "a market entry is refused in paper / live (its risk is not known)";
    if(o.risk_stop >= price) return "the stop is not under the buy";
    if(!o_.stops_outside_regular && cal::session_at(now) != cal::Session::Regular)
      return "outside the regular session this broker can't hold a stop: no entry";
    // again, against the ceilings themselves (defense in depth: the session's settings already carry them)
    std::string r = risk_check(o_.limits.trade, o, s.day_state(), s.open_orders(), now);
    if(!r.empty()) return "live limits: " + r;
  }
  if(lowers_risk(o) && o.purpose != Purpose::Target) return "";   // stops, exits, flattens: never refused here
  SendCounts c = count_sends(o_.root, o_.account, now, cal::iso(cal::to_et(now).date));
  if(o_.limits.max_orders_per_minute > 0 && c.minute >= o_.limits.max_orders_per_minute)
    return "max_orders_per_minute reached (" + std::to_string(c.minute) + " on the account in 60 s)";
  if(o.purpose == Purpose::Entry && o_.limits.max_orders_per_day > 0 && c.day_open >= o_.limits.max_orders_per_day)
    return "max_orders_per_day reached (" + std::to_string(c.day_open) + " entries on the account today)";
  if(o.purpose == Purpose::Entry) {
    entry_stop_[o.symbol] = o.risk_stop;
    save();
  }
  return "";
}

bool LiveGuard::count_send(const std::string &what, const OrderIntent &o, const std::string &cid, Ts now) {
  J line{{"event", "attempt"},
         {"time", cal::et_iso(now)},
         {"ts", now},
         {"day", cal::iso(cal::to_et(now).date)},
         {"account", o_.account},
         {"core", o_.core},
         {"what", what},
         {"cid", cid},
         {"symbol", o.symbol},
         {"side", side_name(o.side)},
         {"purpose", purpose_name(o.purpose)},
         {"qty", o.qty},
         {"opening", what == "place" && o.purpose == Purpose::Entry}};
  return o_.root.empty() ? true : append_broker_log(o_.root, line);
}

void LiveGuard::sell(Session &s, const std::string &symbol, Ts now, const std::string &why) {
  for(const Order *w : s.open_orders(symbol))
    if(w->in.side == Side::Sell && w->in.type == OrderType::Market) return;   // already selling
  for(const Order *w : s.open_orders(symbol)) s.cancel(w->id, now, why);
  Qty h = s.held(symbol);
  if(h <= 0) return;
  OrderIntent o;
  o.symbol = symbol;
  o.side = Side::Sell;
  o.type = OrderType::Market;
  o.qty = h;
  o.purpose = Purpose::Exit;
  o.tag = "guard_x";
  s.submit(o, now);
}

void LiveGuard::trip(Session &s, Ts now, const std::string &why) {
  tripped_ = true;
  trip_why_ = why;
  trip_time_ = cal::et_iso(now);
  save();
  audit::breaker_trip(o_.core, why, now);
  alert("breaker", "error", "circuit breaker tripped: " + why + "; working orders cancelled, positions flattened, no new entry today", now);
  s.note(J{{"type", "breaker"}, {"reason", why}}, now);
  s.flatten(now, "breaker: " + why);
}

void LiveGuard::on_cycle(Session &s, Ts now, const std::map<std::string, Px> &last) {
  std::string day = cal::iso(cal::to_et(now).date);
  if(day_ != day) day_ = day;
  // the owner's live_limits again: a file that no longer loads blocks new entries (fail closed)
  if(!o_.root.empty()) {
    LiveLimits l;
    std::vector<std::string> errs;
    if(!load_live_limits(live_limits_path(o_.root), l, errs)) block("live_limits", errs.empty() ? "live_limits" : errs[0], now);
    else {
      unblock("live_limits", now);
      ProdLimits p = effective_limits(o_.cfg, l);
      // a lowered ceiling applies at once; a raised one waits for the core host's next load
      o_.limits.max_orders_per_minute = std::min(o_.limits.max_orders_per_minute, p.max_orders_per_minute);
      o_.limits.max_orders_per_day = std::min(o_.limits.max_orders_per_day, p.max_orders_per_day);
      o_.limits.max_drawdown_from_peak = std::min(o_.limits.max_drawdown_from_peak, p.max_drawdown_from_peak);
      o_.limits.trade.max_daily_loss = std::min(o_.limits.trade.max_daily_loss, p.trade.max_daily_loss);
    }
  }
  std::string hw;
  if(halt_on(o_.root, &hw))
    for(const Order *w : s.open_orders())
      if(w->in.purpose == Purpose::Entry) s.cancel(w->id, now, "HALT");
  // the day's equity: realized + the open shares at the last price
  const DayState &d = s.day_state();
  Money equity = d.realized;
  for(const auto &kv : d.positions)
    if(kv.second.qty > 0) {
      auto it = last.find(kv.first);
      Px p = it != last.end() && it->second > 0 ? it->second : kv.second.avg();
      equity += p * kv.second.qty - kv.second.cost;
    }
  if(!peak_set_ || equity > peak_) {
    peak_ = std::max<Money>(equity, 0);
    peak_set_ = true;
    save();
  }
  if(!tripped_) {
    if(equity <= -px(o_.limits.trade.max_daily_loss))
      trip(s, now, "max_daily_loss: the day is at " + J(dollars(equity)).dump());
    else if(o_.limits.max_drawdown_from_peak > 0 && peak_ - equity >= px(o_.limits.max_drawdown_from_peak))
      trip(s, now, "max_drawdown_from_peak: " + J(dollars(peak_ - equity)).dump() + " under the day's peak");
  } else {
    for(const auto &kv : d.positions)   // tripped: anything still held keeps being sold
      if(kv.second.qty > 0) sell(s, kv.first, now, "breaker");
  }
  // every position has a resting stop for all its shares; the risk at that stop within max_risk_per_trade
  std::vector<std::string> held;
  for(const auto &kv : d.positions)
    if(kv.second.qty > 0) held.push_back(kv.first);
  for(auto it = missing_stop_.begin(); it != missing_stop_.end();)
    it = s.held(it->first) > 0 ? std::next(it) : missing_stop_.erase(it);
  for(const std::string &sym : held) {
    Qty h = s.held(sym), covered = 0;
    Px lowest = 0;
    bool selling = false;
    for(const Order *w : s.open_orders(sym)) {
      if(w->in.side != Side::Sell) continue;
      if(w->in.type == OrderType::Market) selling = true;
      if(w->in.type == OrderType::Stop) {
        covered += w->in.qty;
        lowest = lowest == 0 ? w->in.stop : std::min(lowest, w->in.stop);
      }
    }
    if(selling) continue;
    if(covered < h) {
      auto ms = missing_stop_.find(sym);
      if(ms == missing_stop_.end()) {
        missing_stop_[sym] = now;   // the executor places it in this cycle; checked again in the next
        continue;
      }
      if(now - ms->second < 60) continue;
      auto es = entry_stop_.find(sym);
      bool placed = false;
      if(es != entry_stop_.end() && es->second > 0) {
        OrderIntent st;
        st.symbol = sym;
        st.side = Side::Sell;
        st.type = OrderType::Stop;
        st.stop = es->second;
        st.qty = h - covered;
        st.purpose = Purpose::Stop;
        st.tag = "guard_sl";
        placed = s.submit(st, now).ok;
      }
      alert("no_stop:" + sym, "error",
            sym + ": " + std::to_string(h - covered) + " shares without a resting stop at the broker; " +
                (placed ? "a protective stop was placed at the entry's stop" : "no stop could be placed: sold at the market"),
            now);
      if(!placed) sell(s, sym, now, "no resting stop");
      missing_stop_.erase(sym);
      continue;
    }
    missing_stop_.erase(sym);
    Money risk = (s.day_state().positions.at(sym).avg() - lowest) * h;
    if(risk > px(o_.limits.trade.max_risk_per_trade) + PX_SCALE && !over_risk_.count(sym)) {
      over_risk_.insert(sym);
      alert("over_risk:" + sym, "error",
            sym + ": the risk at the resting stop (" + J(dollars(risk)).dump() + ") is over max_risk_per_trade: sold", now);
      sell(s, sym, now, "risk at the resting stop over max_risk_per_trade");
    }
  }
}

J LiveGuard::status() const {
  J b = J::object();
  for(const auto &kv : blocks_) b[kv.first] = kv.second;
  return J{{"core", o_.core},  {"account", o_.account}, {"tripped", tripped_}, {"trip_reason", trip_why_},
           {"trip_time", trip_time_}, {"peak", J(dollars(peak_))}, {"blocks", b}};
}

}  // namespace osa
