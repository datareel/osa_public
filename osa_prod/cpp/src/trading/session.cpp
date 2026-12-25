// SPDX-License-Identifier: GPL-3.0-or-later
#include "session.h"

#include "audit.h"

#include <algorithm>
#include <cmath>
#include <cstdio>
#include <filesystem>

namespace fs = std::filesystem;

namespace osa {

static std::string fmt_money(Money m) { return J(dollars(m)).dump(); }

Money short_reserve(Money value, double margin_pct) {
  return static_cast<Money>(std::llround(static_cast<double>(value) * (margin_pct - 100.0) / 100.0));
}

GateMode gate_mode(const CoreConfig &c) {
  // D18: an AI core is unrestricted in virtual except cash, plan validation and the cost cap. Paper / live: the
  // ceilings (and, from the live build, its live_limits) apply. The production core is on the rules gate even in
  // virtual: once in PROD it can trade live, so its own settings and the one-entry rule hold (D55).
  if(c.model == ModelType::AiTrader && c.run_mode == RunMode::Virtual && !c.production) return GateMode::AiVirtualFree;
  return GateMode::Rules;
}

const char *gate_mode_name(GateMode m) { return m == GateMode::AiVirtualFree ? "ai_virtual_free" : "rules"; }

// The cash a new entry needs on top of what the working entries already hold (day.cash already paid for what is
// held and holds the shorts' margin; a working short sale holds its margin part)
static Money cash_needed(const TradeSettings &t, const OrderIntent &o, Money cost, const std::vector<const Order *> &open_orders) {
  Money working = 0, short_working = 0;
  for(const Order *w : open_orders) {
    if(w->in.purpose != Purpose::Entry) continue;
    Money v = (w->in.type == OrderType::Limit ? w->in.limit : w->in.stop) * w->in.qty;
    if(w->in.side == Side::Buy) working += v;
    else if(w->in.side == Side::Short) short_working += v;
  }
  bool is_short = o.side == Side::Short;
  return working + short_reserve(short_working, t.short_margin_pct) + (is_short ? short_reserve(cost, t.short_margin_pct) : cost);
}

int regular_flatten_minute(const TradeSettings &t, const cal::Date &day) {
  // every core, extended hours or not, is flattened before the bell (owner 12/20: "flatten at 3:55 PM"; A122 undone)
  (void)t.extended_hours;
  return std::min(t.flatten_at, cal::close_minute(day) - 5);
}

int post_flatten_minute(const TradeSettings &t, const cal::Date &day) {
  if(!t.extended_hours) return -1;
  int end = cal::session_end_minute(day, cal::Session::Post);   // 20:00, or 17:00 on an early close day
  int lead = std::max(1, 1200 - t.post_flatten_at);
  return std::max(cal::close_minute(day) + 1, end - lead);
}

int regular_entry_end_minute(const TradeSettings &t, const cal::Date &day) {
  int flat = regular_flatten_minute(t, day);
  if(!cal::is_early_close(day)) return std::min({t.entry_end, t.flatten_at, flat});
  return std::min(t.entry_end, flat - std::clamp(t.flatten_at - t.entry_end, 0, 30));
}

int post_entry_end_minute(const TradeSettings &t, const cal::Date &day) {
  if(!t.extended_hours) return -1;
  int flat = post_flatten_minute(t, day);
  if(!cal::is_early_close(day)) return std::min(t.post_entry_end, flat);
  return std::min(t.post_entry_end, flat - std::clamp(t.post_flatten_at - t.post_entry_end, 0, 30));
}

std::string risk_check(const TradeSettings &t, const OrderIntent &o, const DayState &day,
                       const std::vector<const Order *> &open_orders, Ts now, GateMode mode) {
  bool is_short = o.side == Side::Short;
  if((o.side != Side::Buy && !is_short) || o.purpose != Purpose::Entry) return "the risk gate checks entry buys and short sales only";
  if(is_short) {
    // the old OSA's virtual account: shorts only in a margin account (allow_short), never a hard to borrow ticker,
    // never a ticker the account holds long (the sale would sell those shares)
    if(!t.allow_short) return "allow_short is off";
    if(std::find(t.hard_to_borrow.begin(), t.hard_to_borrow.end(), o.symbol) != t.hard_to_borrow.end()) return "hard to borrow";
    auto lp = day.positions.find(o.symbol);
    if(lp != day.positions.end() && lp->second.qty > 0) return "held long: a short sale would sell those shares";
  } else {
    auto sp = day.shorts.find(o.symbol);
    if(sp != day.shorts.end() && sp->second.qty > 0) return "held short: a buy would cover it";
  }
  if(o.qty <= 0) return "no shares (the risk or the position limit sizes it to 0)";
  Px price = o.type == OrderType::Limit ? o.limit : o.stop;
  if(mode == GateMode::AiVirtualFree) {
    // the AI's own risk (D18): no ceilings, windows or day limits; the market open and the cash only
    if(price <= 0) return "no price";
    if(cal::session_at(now) == cal::Session::Closed) return "the market is closed";
    if(cash_needed(t, o, price * o.qty, open_orders) > day.cash) return "not enough cash";
    return "";
  }
  // one entry per position (D20, rules cores): the gate itself refuses a second opening order on the same side while
  // the core holds the position or has an entry working, whoever submits it (no add, no scaling in, no averaging
  // down). Exits are not entries and never come here; a re-entry after a flat close is not held back here.
  {
    const auto &book = is_short ? day.shorts : day.positions;
    auto held = book.find(o.symbol);
    if(held != book.end() && held->second.qty > 0)
      return "one entry per position: " + o.symbol + " is already held (no add, no averaging down)";
    for(const Order *w : open_orders)
      if(w->in.purpose == Purpose::Entry && w->in.symbol == o.symbol && w->in.side == o.side)
        return "one entry per position: " + o.symbol + " already has a working entry (no add, no scaling in)";
  }
  if(o.qty > t.max_shares) return "over max_shares";
  if(price <= 0) return "no price";
  if(t.min_price > 0 && price < px(t.min_price)) return "price under min_price";
  if(t.max_price > 0 && price > px(t.max_price)) return "price over max_price";
  // when
  cal::EtTime et = cal::to_et(now);
  cal::Session ses = cal::session_at(now);
  int m = et.minute;
  bool window = false;
  // no entry at or after the day's flatten (A125: on an early close day a regular-hours core flattens at 12:55, so an
  // entry after it would be held to the day's end; an extended-hours core's post window ends at its post flatten)
  if(ses == cal::Session::Regular)
    window = m >= t.regular_entry_not_before && m < regular_entry_end_minute(t, et.date);
  else if(ses == cal::Session::Pre) window = t.extended_hours && m >= t.pre_entry_not_before && m < t.pre_entry_end;
  else if(ses == cal::Session::Post) window = t.extended_hours && m < post_entry_end_minute(t, et.date);
  if(!window) return std::string("outside the entry window (") + cal::session_name(ses) + ")";   // no clock: a retry repeats it
  // the day
  if(day.realized <= -px(t.max_daily_loss)) return "max_daily_loss reached (" + fmt_money(day.realized) + ")";
  if(t.max_losses_per_day > 0 && day.losses >= t.max_losses_per_day) return "max_losses_per_day reached";
  if(t.max_trades_per_day > 0 && day.entries >= t.max_trades_per_day) return "max_trades_per_day reached";
  // size and risk
  Money cost = price * o.qty;
  if(cost > px(t.max_position_dollars) + PX_SCALE) return "over max_position_dollars";
  if(o.risk_stop > 0) {
    if(!is_short && o.risk_stop >= price) return "the stop is not under the buy";
    if(is_short && o.risk_stop <= price) return "the stop is not over the sale";
    Money risk = (is_short ? o.risk_stop - price : price - o.risk_stop) * o.qty;
    if(risk > px(t.max_risk_per_trade) + PX_SCALE) return "over max_risk_per_trade";
  }
  // open positions, exposure and cash (held + working entries, both sides)
  std::set<std::string> names, short_names;
  Money held_cost = 0, working = 0, short_value = 0, short_working = 0;
  for(const auto &kv : day.positions)
    if(kv.second.qty > 0) {
      names.insert(kv.first);
      held_cost += kv.second.cost;
    }
  for(const auto &kv : day.shorts)
    if(kv.second.qty > 0) {
      short_names.insert(kv.first);
      short_value += kv.second.cost;
    }
  for(const Order *w : open_orders) {
    if(w->in.purpose != Purpose::Entry) continue;
    Money v = (w->in.type == OrderType::Limit ? w->in.limit : w->in.stop) * w->in.qty;
    if(w->in.side == Side::Buy) {
      names.insert(w->in.symbol);
      working += v;
    } else if(w->in.side == Side::Short) {
      short_names.insert(w->in.symbol);
      short_working += v;
    }
  }
  if(!is_short && !names.count(o.symbol) && static_cast<int>(names.size()) >= t.max_open_positions) return "max_open_positions reached";
  if(is_short && !short_names.count(o.symbol) && static_cast<int>(short_names.size()) >= t.short_max_positions)
    return "short_max_positions reached";
  if(held_cost + working + short_value + short_working + cost > px(t.max_total_exposure) + PX_SCALE) return "over max_total_exposure";
  if(cash_needed(t, o, cost, open_orders) > day.cash) return "not enough cash";
  return "";
}

Session::Session(const CoreConfig &cfg, std::string folder, cal::Date day) : cfg_(cfg), folder_(std::move(folder)), day_(day) {
  st_.cash = px(cfg.trade.virtual_cash);
}

std::string Session::journal_path() const { return folder_.empty() ? "" : (fs::path(folder_) / "journal.jsonl").string(); }

void Session::journal(J rec, Ts now) {
  rec["time"] = cal::et_iso(now);
  if(!origin_.empty()) rec["origin"] = origin_;
  if(!folder_.empty()) append_jsonl(journal_path(), rec);
  audit::journal_event(cfg_.name, cfg_.model == ModelType::AiTrader, rec, now);   // order / fill / cancel (docs/audit.md)
}

void Session::decision(const J &record, Ts now) {
  if(folder_.empty()) return;
  J r = record;
  r["time"] = cal::et_iso(now);
  if(!origin_.empty()) r["origin"] = origin_;
  append_jsonl((fs::path(folder_) / "decisions.jsonl").string(), r);
}

Qty Session::held(const std::string &s) const {
  auto it = st_.positions.find(s);
  return it == st_.positions.end() ? 0 : it->second.qty;
}

Qty Session::held_short(const std::string &s) const {
  auto it = st_.shorts.find(s);
  return it == st_.shorts.end() ? 0 : it->second.qty;
}

J order_json(const Order &o) {
  return J{{"type", "order"},     {"id", o.id},          {"symbol", o.in.symbol},  {"side", side_name(o.in.side)},
           {"otype", order_type_name(o.in.type)},      {"qty", o.in.qty},       {"limit", o.in.limit},
           {"stop", o.in.stop},   {"purpose", purpose_name(o.in.purpose)},      {"tag", o.in.tag},
           {"risk_stop", o.in.risk_stop}, {"placed", o.placed}};
}

J fill_json(const Fill &f) {
  return J{{"type", "fill"}, {"id", f.order_id}, {"symbol", f.symbol}, {"side", side_name(f.side)}, {"qty", f.qty},
           {"price", f.price}, {"t", f.t}, {"purpose", purpose_name(f.purpose)}, {"tag", f.tag}};
}

SubmitResult Session::submit(const OrderIntent &o, Ts now) {
  SubmitResult r;
  if(o.side == Side::Buy || o.side == Side::Short) {
    if(o.purpose == Purpose::Entry)
      for(const EntryGuard &g : guards_) {
        if(now < g.from || (g.until && now >= g.until)) continue;
        if(guard_noted_.insert(g.kind + "|" + o.symbol).second)
          decision(J{{"type", "entry_guard"}, {"kind", g.kind}, {"symbol", o.symbol}, {"side", side_name(o.side)},
                     {"mode", g.enforce ? "enforce" : "shadow"}, {"filter", g.enforce ? "refuse" : "shadow_would_refuse"},
                     {"why", g.why}},
                   now);
        if(g.enforce && r.reason.empty()) r.reason = g.kind + ": " + g.why;
      }
    if(o.purpose == Purpose::Entry && r.reason.empty() && o.tag != "manual") r.reason = owner_.holds(o.symbol, now);   // A485
    if(o.purpose == Purpose::Entry && r.reason.empty() && cfg_.trade.pause_on_major_event)
      if(const MacroEvent *e = macro_pause_at(macro_, now, cfg_.trade.pause_window_min))
        r.reason = "macro_pause: " + e->name + " at " + e->time + " ET (no new entry " + std::to_string(cfg_.trade.pause_window_min) +
                   " min before to " + std::to_string(cfg_.trade.pause_window_min) + " min after)";
    // the broker's borrow facts (BorrowList): written for every core from shortable_check_since (nothing before that
    // time, so earlier days replay byte for byte). A rules core's short is refused only when the day's list says the
    // stock is not shortable (a broker fact); a missing or stale list is "unknown" and passes (AGENTS.md rule 11: a
    // missing input never refuses an entry by itself; the manager raises one WARN after borrow_list_warn_after)
    const Ts borrow_since = cfg_.trade.shortable_check_since.empty() ? 0 : et_stamp(cfg_.trade.shortable_check_since);
    if(o.side == Side::Short && o.purpose == Purpose::Entry && r.reason.empty() && borrow_ && borrow_since > 0 && now >= borrow_since) {
      const std::string st = borrow_->status(o.symbol, now);
      const BorrowList *bl = borrow_->at(now);
      const std::string asof = bl ? bl->asof : std::string();
      const bool exempt = is_ai_model(cfg_.model);   // AI cores: written, not refused (owner 12/24; flip here)
      std::string why;
      if(!exempt) {
        if(st == "not_shortable" && !cfg_.trade.allow_locate_shorts) why = "not shortable at the broker (asset list " + asof + ")";
      }
      if(borrow_noted_.insert(o.symbol + "|" + st).second)
        decision(J{{"type", "borrow"}, {"symbol", o.symbol}, {"status", st}, {"asof", asof},
                   {"filter", why.empty() ? "pass" : "refuse"}, {"why", why}},
                 now);
      if(!why.empty()) r.reason = why;
    }
    if(o.purpose == Purpose::Entry && r.reason.empty() && cfg_.trade.options_lean_filter && lean_) {
      OptionsLean l = lean_->get(o.symbol, now);
      if((o.side == Side::Buy && l.lean == "bearish") || (o.side == Side::Short && l.lean == "bullish"))
        r.reason = "options_lean: " + l.lean + " (" + l.why + ")";
    }
    if(r.reason.empty()) r.reason = risk_check(cfg_.trade, o, st_, broker_.open_orders(), now, gate_mode(cfg_));
    // max_daily_loss counts closed trades only. A virtual core also checks the open positions' P/L at their last bar,
    // log only (owner 12/23: virtual is not real, it trades and is logged): the first entry of the day past the
    // limit that way writes a decision, and the manager alerts it. Paper and live are unchanged.
    if(o.purpose == Purpose::Entry && r.reason.empty() && cfg_.run_mode == RunMode::Virtual && cfg_.trade.max_daily_loss > 0 &&
       open_loss_.is_null()) {
      Money open = 0;
      for(const auto &kv : st_.positions) {
        auto mk = marks_.find(kv.first);
        if(kv.second.qty > 0 && mk != marks_.end()) open += mk->second * kv.second.qty - kv.second.cost;
      }
      for(const auto &kv : st_.shorts) {
        auto mk = marks_.find(kv.first);
        if(kv.second.qty > 0 && mk != marks_.end()) open += kv.second.cost - mk->second * kv.second.qty;
      }
      Money total = st_.realized + open;
      if(open < 0 && total <= -px(cfg_.trade.max_daily_loss)) {
        open_loss_ = J{{"symbol", o.symbol}, {"realized", dollars(st_.realized)}, {"open", dollars(open)}, {"total", dollars(total)},
                       {"limit", cfg_.trade.max_daily_loss}, {"at", cal::et_iso(now)}};
        J d = open_loss_;
        d["type"] = "daily_loss_open";
        d["mode"] = "shadow";
        d["filter"] = "shadow_would_refuse";
        d["why"] = "max_daily_loss reached with the open positions' P/L (virtual: logged, not refused)";
        decision(d, now);
      }
    }
    // the per-ticker cap across cores (ticker_cap.h): rules cores only (an AI core sets its own risk)
    if(o.purpose == Purpose::Entry && r.reason.empty() && cap_ && !is_ai_model(cfg_.model) &&
       cap_->settings().mode != TickerCapMode::Off) {
      const TickerCapSettings &cs = cap_->settings();
      Money add = (o.type == OrderType::Limit ? o.limit : o.stop) * o.qty;
      Money own = exposure(o.symbol);
      TickerHolders others = cap_->others(o.symbol, now);
      std::string over = ticker_cap_over(cs, others, own, add);
      if(!over.empty()) {
        bool enforce = cs.mode == TickerCapMode::Enforce;
        if(cap_noted_.insert(o.symbol).second) {
          decision(J{{"type", "ticker_cap"}, {"symbol", o.symbol}, {"side", side_name(o.side)}, {"mode", ticker_cap_mode_name(cs.mode)},
                     {"filter", enforce ? "refuse" : "shadow_would_refuse"}, {"why", over}, {"order_dollars", dollars(add)},
                     {"own_dollars", dollars(own)}, {"others_dollars", dollars(others.dollars)}, {"others", others.cores},
                     {"settings", ticker_cap_json(cs)}},
                   now);
          (enforce ? cap_refused_ : cap_shadow_)++;
        }
        if(enforce) r.reason = "ticker_cap: " + over;
      }
    }
    // A214: the liquidity floor (rules cores only): a symbol the 1 minute cache shows trading too thinly
    if(o.purpose == Purpose::Entry && r.reason.empty() && liq_ && cfg_.trade.liquidity_floor && !is_ai_model(cfg_.model)) {
      Ts from = 0, to = 0;
      int win = liquidity_window(cfg_.trade, now, from, to);
      Liquidity l = liq_->get(o.symbol, from, to);
      std::string why = liquidity_floor_check(cfg_.trade, l, win);
      if(!why.empty()) {
        bool refuse = cfg_.trade.liquidity_floor_refuse;   // A285: logged only unless liquidity_floor_refuse
        if(liq_noted_.insert(o.symbol).second)
          decision(J{{"type", "liquidity_floor"}, {"symbol", o.symbol}, {"side", side_name(o.side)},
                     {"filter", refuse ? "refuse" : "shadow_would_refuse"}, {"why", why},
                     {"bars", l.bars}, {"dollars", dollars(l.dollars)}, {"window_min", win},
                     {"settings", J{{"liquidity_window_min", cfg_.trade.liquidity_window_min},
                                    {"liquidity_min_bars", cfg_.trade.liquidity_min_bars},
                                    {"liquidity_min_dollars", cfg_.trade.liquidity_min_dollars}}}},
                   now);
        if(refuse) r.reason = "liquidity_floor: " + why;
      }
    }
    // Level 2 (docs/level2.md): the book check, rules cores only (an AI core gets the book as data, never a rule)
    if(o.purpose == Purpose::Entry && r.reason.empty() && l2_ && !is_ai_model(cfg_.model) && cfg_.trade.level2_mode != "off") {
      BookRead b = l2_->get(o.symbol, now, cfg_.trade.level2_max_age_sec);
      std::string why = level2_check(cfg_.trade, o.side, b);
      const std::string &mode = cfg_.trade.level2_mode;
      bool refuse = !why.empty() && (mode == "enforce" || mode == "require_buyers_strong");
      std::string verdict = !why.empty() ? (refuse ? "refuse" : "shadow_would_refuse") : b.known ? "pass" : "no_level2";
      if(l2_noted_.insert(o.symbol + "|" + verdict).second)
        decision(J{{"type", "level2"}, {"symbol", o.symbol}, {"side", side_name(o.side)}, {"mode", mode}, {"filter", verdict},
                   {"why", why.empty() ? b.why : why}, {"book", book_read_json(b)},
                   {"settings", J{{"level2_max_age_sec", cfg_.trade.level2_max_age_sec},
                                  {"level2_min_bid_ask_ratio", cfg_.trade.level2_min_bid_ask_ratio}}}},
                 now);
      if(refuse) r.reason = "level2: " + why;
      if(refuse && !b.known) l2_->want(o.symbol, now);   // the wanted list (off unless the depth job's wanted_list is on)
    }
    // H18: the news veto (off by default): a long entry with fresh dilution / offering / bankruptcy / delisting news,
    // or (news_stale_policy block) while the news is stale. Before, the setting loaded and nothing read it
    if(o.purpose == Purpose::Entry && o.side == Side::Buy && r.reason.empty() && news_ && cfg_.trade.news_veto) {
      NewsAnswer a = news_->check(o.symbol, now, cfg_.trade);
      if(!a.why.empty() && news_noted_.insert(o.symbol + (a.refuse ? "|r" : "|a")).second)
        decision(J{{"type", "news_veto"}, {"symbol", o.symbol}, {"filter", a.refuse ? "refuse" : "allow"}, {"why", a.why},
                   {"settings", J{{"news_veto_hours", cfg_.trade.news_veto_hours}}}},
                 now);
      if(a.refuse) r.reason = "news_veto: " + a.why;
    }
  } else if(o.side == Side::Cover) {
    Qty covering = 0;
    for(const Order *w : broker_.open_orders(o.symbol))
      if(w->in.side == Side::Cover && w->in.type == o.type) covering += w->in.qty;
    if(o.qty <= 0) r.reason = "no shares to cover";
    else if(o.qty > held_short(o.symbol)) r.reason = "covering more than sold short";
    else if(o.type != OrderType::Market && covering + o.qty > held_short(o.symbol)) r.reason = "the same kind of cover already covers the shares";
  } else {
    Qty selling = 0;
    for(const Order *w : broker_.open_orders(o.symbol))
      if(w->in.side == Side::Sell && w->in.type == o.type) selling += w->in.qty;
    if(o.qty <= 0) r.reason = "no shares to sell";
    else if(o.qty > held(o.symbol)) r.reason = "selling more than held";
    else if(o.type != OrderType::Market && selling + o.qty > held(o.symbol)) r.reason = "the same kind of sell already covers the shares";
  }
  if(r.reason.empty() && venue_) r.reason = venue_->pre_submit(o, *this, now);   // PROD: the live protection
  if(!r.reason.empty()) {
    refuse(o, r.reason, now);
    return r;
  }
  r.ok = true;
  r.id = broker_.submit(o, now);
  journal(order_json(*broker_.order(r.id)), now);
  // Level 2: the book as it was at each entry placed (every core with a source; a decision, the journal unchanged)
  if(l2_ && o.purpose == Purpose::Entry && cfg_.trade.level2_mode != "off")
    decision(J{{"type", "level2_at_entry"}, {"symbol", o.symbol}, {"side", side_name(o.side)}, {"id", r.id},
               {"book", book_read_json(l2_->get(o.symbol, now, cfg_.trade.level2_max_age_sec))}},
             now);
  if(venue_) {   // PROD: booked first (the journal knows it), then sent; a send that fails closes it
    std::string why = venue_->send(*broker_.order(r.id), *this, now);
    if(!why.empty()) {
      broker_.cancel(r.id);
      journal(J{{"type", "cancel"}, {"id", r.id}, {"why", "not sent: " + why}, {"broker", true}}, now);
      refuse(o, why, now);
      must_close(o, why, now);
      r.ok = false;
      r.reason = why;
    }
  }
  return r;
}

void Session::cancel_guarded_entries(Ts now) {
  for(const EntryGuard &g : guards_) {
    if(!g.enforce || !g.cancel_working || now < g.from || (g.until && now >= g.until)) continue;
    for(const Order *o : broker_.open_orders())
      if(o->in.purpose == Purpose::Entry) cancel(o->id, now, g.kind + ": " + g.why);
    return;
  }
}

Money Session::exposure(const std::string &symbol) const {
  Money m = 0;
  auto lp = st_.positions.find(symbol);
  if(lp != st_.positions.end() && lp->second.qty > 0) m += lp->second.cost;
  auto sp = st_.shorts.find(symbol);
  if(sp != st_.shorts.end() && sp->second.qty > 0) m += sp->second.cost;
  for(const Order *w : broker_.open_orders(symbol))
    if(w->in.purpose == Purpose::Entry) m += (w->in.type == OrderType::Limit ? w->in.limit : w->in.stop) * w->in.qty;
  return m;
}

J Session::ticker_cap_status() const {
  return J{{"mode", cap_ ? ticker_cap_mode_name(cap_->settings().mode) : "none"}, {"shadow_would_refuse", cap_shadow_},
           {"refused", cap_refused_}, {"checked", cap_ != nullptr && !is_ai_model(cfg_.model)}};
}

OptionsLean Session::options_lean(const std::string &symbol, Ts now) const {
  if(!lean_) {
    OptionsLean l;
    l.why = "no options lean source";
    return l;
  }
  return lean_->get(symbol, now);
}

bool Session::refuse(const OrderIntent &o, const std::string &reason, Ts now) {
  // a retried entry refused for the same reason again is journaled once (a retry every minute is not news)
  std::string key = o.symbol + "|" + purpose_name(o.purpose);
  auto lr = last_refusal_.find(key);
  if(lr != last_refusal_.end() && lr->second == reason) return false;
  last_refusal_[key] = reason;
  refusals_++;
  journal(J{{"type", "refused"}, {"symbol", o.symbol}, {"side", side_name(o.side)}, {"purpose", purpose_name(o.purpose)},
            {"qty", o.qty}, {"reason", reason}},
          now);
  return true;
}

std::vector<Fill> Session::cycle(Ts now, const std::map<std::string, Px> &last) {
  if(!venue_) return {};
  std::vector<Fill> fills = venue_->poll(*this, now, last);
  retry_closes(now);
  return fills;
}

// A458 (review L1, L4). A sale at the market is refused while the broker still holds the shares for a stop or target whose
// cancel is pending. The refusal was only written down: the stop gone, the position kept. (The owner's manual sale is
// not repeated: the ticket's answer says it was refused and its stop is put back.)
void Session::must_close(const OrderIntent &o, const std::string &why, Ts now) {
  if(!venue_ || o.type != OrderType::Market || o.tag == "manual") return;
  if(o.purpose != Purpose::Exit && o.purpose != Purpose::Flatten) return;
  MustClose &m = must_close_[o.symbol];
  m.o = o;
  m.tries++;
  journal(J{{"type", "close_retry"}, {"symbol", o.symbol}, {"tries", m.tries}, {"why", why}}, now);
  if(m.tries == 3)
    audit::stop_failed(cfg_.name, is_ai_model(cfg_.model), o.symbol, side_name(o.side), 0, o.qty, why, now,
                       "the broker refused to close it " + std::to_string(m.tries) + " times: still tried every minute, check it by hand");
}

void Session::retry_closes(Ts now) {
  std::map<std::string, MustClose> todo = must_close_;
  for(auto &kv : todo) {
    OrderIntent o = kv.second.o;
    const Qty have = o.side == Side::Cover ? held_short(o.symbol) : held(o.symbol);
    bool working = false;
    for(const Order *w : broker_.open_orders(o.symbol))
      if(w->in.side == o.side && w->in.type == OrderType::Market) working = true;
    if(have <= 0) must_close_.erase(kv.first);
    if(have <= 0 || working) continue;
    for(const Order *w : broker_.open_orders(o.symbol))
      if(w->in.side == o.side) cancel(w->id, now, "closing the position (tried again)");
    o.qty = std::min(o.qty, have);
    if(submit(o, now).ok) must_close_.erase(kv.first);   // refused again: must_close counts it, the next cycle tries again
  }
}

Fill Session::external_fill(std::uint64_t id, Qty qty, Px price, Ts t, bool final, bool *ok) {
  if(ok) *ok = false;
  const Order *o = broker_.order(id);
  if(!o || qty <= 0) return Fill{};
  Fill f{id, o->in.symbol, o->in.side, qty, price, t, o->in.purpose, o->in.tag};
  if(f.side == Side::Sell) f.qty = std::min(f.qty, held(f.symbol));   // more than held: the reconcile reports it
  if(final) broker_.cancel(id);
  if(f.qty <= 0) return Fill{};
  apply_fill(f);
  J rec = fill_json(f);
  rec["broker"] = true;
  rec["final"] = final;
  journal(rec, t);
  if(ok) *ok = true;
  return f;
}

void Session::external_end(std::uint64_t id, const std::string &why, Ts now) {
  const Order *w = broker_.order(id);
  const OrderIntent in = w ? w->in : OrderIntent();
  if(!broker_.cancel(id)) return;
  journal(J{{"type", "cancel"}, {"id", id}, {"why", why}, {"broker", true}}, now);
  // A458: a closing sale the broker took and then ended (rejected, expired) with shares still held
  if((in.side == Side::Cover ? held_short(in.symbol) : held(in.symbol)) > 0) must_close(in, why, now);
}

void Session::apply_config(const CoreConfig &c, const J &changes, Ts now, const std::string &detail) {
  st_.cash += px(c.trade.virtual_cash) - px(cfg_.trade.virtual_cash);
  bool prod = cfg_.production;   // set by the manager, not by core.json
  cfg_ = c;
  cfg_.production = prod;
  J rec{{"type", "config"}, {"changes", changes}, {"enabled", c.enabled}};
  if(!detail.empty()) rec["detail"] = detail;
  journal(rec, now);
}

bool Session::cancel(std::uint64_t id, Ts now, const std::string &why) {
  if(venue_) {   // PROD: the broker first; an order it can't cancel (filled meanwhile) stays booked until its fill
    const Order *o = broker_.order(id);
    if(!o || !o->open) return false;
    if(!venue_->cancel(*o, *this, now)) {
      journal(J{{"type", "cancel_failed"}, {"id", id}, {"why", why}}, now);
      return false;
    }
  }
  if(!broker_.cancel(id)) return false;
  journal(J{{"type", "cancel"}, {"id", id}, {"why", why}}, now);
  return true;
}

void Session::apply_fill(Fill f) {
  if(f.side == Side::Short || f.side == Side::Cover) {
    apply_short_fill(f);
    return;
  }
  Position &p = st_.positions[f.symbol];
  if(f.side == Side::Buy) {
    if(p.qty == 0) {
      p.realized = 0;
      if(f.purpose == Purpose::Entry) st_.entries++;
    }
    p.qty += f.qty;
    p.cost += f.price * f.qty;
    st_.cash -= f.price * f.qty;
    st_.entered.insert(f.symbol);
    return;
  }
  Qty q = std::min(f.qty, p.qty);
  if(q <= 0) return;
  Money basis = p.cost * q / p.qty;
  Money pnl = f.price * q - basis;
  p.qty -= q;
  p.cost -= basis;
  p.realized += pnl;
  st_.cash += f.price * q;
  st_.sold += f.price * q;
  st_.realized += pnl;
  if(p.qty == 0) {
    st_.carried.erase(f.symbol);   // A222: a carried long sold: no longer carried
    st_.closed.push_back(ClosedTrade{f.symbol, p.realized, f.t});
    if(p.realized < 0) {
      st_.losses++;
      st_.lost.insert(f.symbol);
    }
    p.cost = 0;
  }
}

// the old OSA's virtual account (virtual.h fill_short): a short sale takes (margin - 1) x its value from the cash and
// holds margin x its value; a cover gives back its part of what is held less what the cover pays. Net: a short sold
// at S and covered at C makes (S - C) per share.
void Session::apply_short_fill(const Fill &f) {
  Position &p = st_.shorts[f.symbol];
  Money value = f.price * f.qty;
  if(f.side == Side::Short) {
    if(p.qty == 0) {
      p.realized = 0;
      if(f.purpose == Purpose::Entry) st_.entries++;
    }
    Money reserve = short_reserve(value, cfg_.trade.short_margin_pct);
    p.qty += f.qty;
    p.cost += value;
    p.held += value + reserve;
    st_.cash -= reserve;
    st_.entered.insert(f.symbol);
    return;
  }
  Qty q = std::min(f.qty, p.qty);
  if(q <= 0) return;
  Money basis = p.cost * q / p.qty;      // what these shares were sold for
  Money release = p.held * q / p.qty;    // the cash held for them
  Money pnl = basis - f.price * q;
  p.qty -= q;
  p.cost -= basis;
  p.held -= release;
  p.realized += pnl;
  st_.cash += release - f.price * q;
  st_.realized += pnl;
  if(p.qty == 0) {
    st_.carried_short.erase(f.symbol);   // a carried short covered: no longer carried
    st_.closed.push_back(ClosedTrade{f.symbol, p.realized, f.t, Dir::Short});
    if(p.realized < 0) {
      st_.losses++;
      st_.lost.insert(f.symbol);
    }
    p.cost = 0;
    p.held = 0;
  }
}

std::vector<Fill> Session::on_bar(const std::string &symbol, const Bar &bar) {
  if(bar.c > 0) marks_[symbol] = bar.c;   // the open positions' P/L (the virtual daily loss log)
  if(venue_) return {};   // PROD: fills come from the broker (cycle), never from bars
  return take_fills(symbol, bar, broker_.on_bar(symbol, bar), nullptr);
}

std::vector<Fill> Session::stops_on_fill_bar(const std::string &symbol, const Bar &bar) {
  if(venue_) return {};
  return take_fills(symbol, bar, broker_.stops_on_fill_bar(symbol, bar),
                    "the stop placed for an entry that filled in this bar: the bar traded through it (A191)");
}

std::vector<Fill> Session::exits_on_late_bar(const std::string &symbol, const Bar &bar) {
  if(venue_) return {};
  return take_fills(symbol, bar, broker_.exits_on_late_bar(symbol, bar),
                    "a bar that landed after its minute was traded: an exit it reached (A199)");
}

std::vector<Fill> Session::exits_on_quote(const Quote &q, Ts start, std::vector<Fill> *would) {
  Ts now = start + 60;
  J quote{{"bid", q.bid}, {"ask", q.ask}, {"t", q.t}, {"seen", q.seen}};
  auto via = [this](const Fill &f) {
    const Order *o = broker_.order(f.order_id);
    if(o && o->in.type == OrderType::Market) return "quote_carried";   // A222: a carried position's next-bar exit
    return o && o->in.type == OrderType::Stop ? "quote_stop" : "quote_target";
  };
  if(venue_) {   // PROD: the broker holds the orders; nothing is filled here
    std::vector<Fill> hits = broker_.exits_on_quote(q, start, false);
    for(const Fill &f : hits)
      journal(J{{"type", "quote_exit_alert"}, {"id", f.order_id}, {"symbol", q.symbol}, {"exit_via", via(f)}, {"price", f.price},
                {"quote", quote}, {"why", "no 1 minute bar: the quote reached this exit; a PROD core's exits are its broker's (alert only, A214)"}},
              now);
    decision(J{{"type", "quote_check"}, {"symbol", q.symbol}, {"quote", quote}, {"result", hits.empty() ? "none" : "alert_only"}}, now);
    if(would) *would = hits;
    return {};
  }
  std::vector<Fill> out;
  std::string result = "none";
  for(Fill f : broker_.exits_on_quote(q, start, true)) {
    Qty h = f.side == Side::Sell ? held(q.symbol) : held_short(q.symbol);
    if(h <= 0) {   // an earlier exit of this check took the shares
      journal(J{{"type", "cancel"}, {"id", f.order_id}, {"why", f.side == Side::Sell ? "nothing held when it filled" : "nothing short when it filled"}}, now);
      continue;
    }
    f.qty = std::min(f.qty, h);
    std::string v = via(f);
    apply_fill(f);
    J fj = fill_json(f);
    fj["exit_via"] = v;
    fj["quote"] = quote;
    fj["why"] = v == std::string("quote_carried")
                    ? (f.side == Side::Cover ? "a short carried past its day end with no 1 minute bar: covered at the first usable ask"
                                             : "a long carried past its day end (A201) with no 1 minute bar: sold at the first usable bid (A222)")
                    : "no 1 minute bar this minute: the exit checked against the bid / ask quote (A214)";
    journal(fj, now);
    if(result == "none") result = v;
    out.push_back(f);
  }
  decision(J{{"type", "quote_check"}, {"symbol", q.symbol}, {"quote", quote}, {"result", result}}, now);
  return out;
}

int liquidity_window(const TradeSettings &t, Ts now, Ts &from, Ts &to) {
  to = now;
  from = now - static_cast<Ts>(t.liquidity_window_min) * 60;
  cal::EtTime et = cal::to_et(now - 60);   // the minute that just ended
  cal::Session ses = cal::session_at(now - 60);
  int open = ses == cal::Session::Regular ? 570 : ses == cal::Session::Post ? cal::close_minute(et.date) : 240;
  Ts start = cal::from_et(et.date, open);
  if(from < start) from = start;
  if(from > to) from = to;
  return static_cast<int>((to - from) / 60);
}

J book_read_json(const BookRead &b) {
  if(!b.known) return J{{"missing", b.why.empty() ? std::string("no book read") : b.why}};
  auto r4 = [](double v) { return std::round(v * 10000) / 10000; };
  return J{{"t", b.t},          {"age_sec", b.age_sec},   {"ratio", r4(b.ratio)},       {"near_ratio", r4(b.near_ratio)},
           {"spread_pct", r4(b.spread_pct)}, {"full_book", b.full_book}, {"imbalance", b.imbalance}, {"spread", b.spread},
           {"wall_above", b.wall_above}, {"wall_below", b.wall_below}};
}

BookRead book_read_from_json(const J &j) {
  BookRead b;
  if(!j.is_object() || j.contains("missing")) {
    b.why = j.is_object() ? j.value("missing", std::string("no book read")) : std::string("no book read");
    return b;
  }
  b.known = true;
  b.t = j.value("t", Ts(0));
  b.age_sec = j.value("age_sec", 0);
  b.ratio = j.value("ratio", 0.0);
  b.near_ratio = j.value("near_ratio", 0.0);
  b.spread_pct = j.value("spread_pct", 0.0);
  b.full_book = j.value("full_book", std::string("unknown"));
  b.imbalance = j.value("imbalance", std::string("unknown"));
  b.spread = j.value("spread", std::string("unknown"));
  b.wall_above = j.value("wall_above", false);
  b.wall_below = j.value("wall_below", false);
  return b;
}

std::string level2_check(const TradeSettings &t, Side side, const BookRead &b) {
  const std::string &mode = t.level2_mode;
  if(mode == "off") return "";
  bool buy = side == Side::Buy;
  char ratio[32];
  std::snprintf(ratio, sizeof ratio, "%.2f", b.ratio);
  if(mode == "require_buyers_strong") {
    char need[32];
    double min = t.level2_min_bid_ask_ratio;
    if(!b.known) return "no fresh book (" + b.why + ")";
    if(b.ratio <= 0) return "the book has no bid / ask ratio (" + b.full_book + ")";
    if(buy && b.ratio < min) {
      std::snprintf(need, sizeof need, "%.2f", min);
      return std::string("bid / ask ratio ") + ratio + " under " + need;
    }
    if(!buy && b.ratio > 1 / min) {
      std::snprintf(need, sizeof need, "%.2f", 1 / min);
      return std::string("bid / ask ratio ") + ratio + " over " + need + " for a short";
    }
    return "";
  }
  if(!b.known) return "";   // shadow / enforce: no fresh book trades as before (no_level2)
  if(buy && (b.full_book == "sellers_lead" || b.full_book == "sellers_strong"))
    return "sellers lead the book (" + b.full_book + ", bid / ask ratio " + ratio + ")";
  if(!buy && (b.full_book == "buyers_lead" || b.full_book == "buyers_strong"))
    return "buyers lead the book (" + b.full_book + ", bid / ask ratio " + ratio + ")";
  return "";
}

std::string liquidity_floor_check(const TradeSettings &t, const Liquidity &l, int window_min) {
  if(!l.known || t.liquidity_window_min <= 0 || window_min <= 0) return "";
  double part = std::min(1.0, static_cast<double>(window_min) / t.liquidity_window_min);
  int need_bars = static_cast<int>(std::ceil(t.liquidity_min_bars * part - 1e-9));
  double need_dollars = t.liquidity_min_dollars * part;
  bool few = t.liquidity_min_bars > 0 && l.bars < need_bars;
  bool thin = t.liquidity_min_dollars > 0 && dollars(l.dollars) < need_dollars;
  if(!few && !thin) return "";
  char b[200];
  std::snprintf(b, sizeof b, "%d bars and $%.0f in the last %d min (floor %d bars, $%.0f)", l.bars, dollars(l.dollars), window_min,
                need_bars, need_dollars);
  return b;
}

std::vector<Fill> Session::take_fills(const std::string &symbol, const Bar &bar, std::vector<Fill> raw, const char *note) {
  std::vector<Fill> out;
  for(std::uint64_t id : broker_.take_triggered()) {   // an exit stop traded through outside the regular session
    const Order *o = broker_.order(id);
    journal(J{{"type", "stop_watch"}, {"id", id}, {"symbol", symbol}, {"stop", o ? o->in.stop : 0}, {"bar_t", bar.t},
              {"why", "the stop traded through outside the regular session: a marketable exit at the next bar's open "
                      "(no broker rests a stop there)"}},
            bar.t + 60);
  }
  for(Fill f : raw) {
    if(f.side == Side::Sell) {
      Qty h = held(symbol);
      if(h <= 0) {   // its shares already went (an earlier sell in this bar): nothing to fill
        journal(J{{"type", "cancel"}, {"id", f.order_id}, {"why", "nothing held when it filled"}}, bar.t + 60);
        continue;
      }
      f.qty = std::min(f.qty, h);
    } else if(f.side == Side::Cover) {
      Qty h = held_short(symbol);
      if(h <= 0) {   // already covered (an earlier cover in this bar): nothing to fill
        journal(J{{"type", "cancel"}, {"id", f.order_id}, {"why", "nothing short when it filled"}}, bar.t + 60);
        continue;
      }
      f.qty = std::min(f.qty, h);
    }
    apply_fill(f);
    J fj = fill_json(f);
    if(note) fj["why"] = note;
    journal(fj, bar.t + 60);
    out.push_back(f);
  }
  return out;
}

void Session::flatten(Ts now, const std::string &why) {
  for(const Order *o : broker_.open_orders()) cancel(o->id, now, why);
  for(const auto &kv : st_.positions)
    if(kv.second.qty > 0) {
      OrderIntent o;
      o.symbol = kv.first;
      o.side = Side::Sell;
      o.type = OrderType::Market;
      o.qty = kv.second.qty;
      o.purpose = Purpose::Flatten;
      o.tag = "flat";
      submit(o, now);
    }
  for(const auto &kv : st_.shorts)
    if(kv.second.qty > 0) {
      OrderIntent o;
      o.symbol = kv.first;
      o.side = Side::Cover;
      o.type = OrderType::Market;
      o.qty = kv.second.qty;
      o.purpose = Purpose::Flatten;
      o.tag = "flat";
      submit(o, now);
    }
}

J Carry::to_json() const {
  J j{{"symbol", symbol}, {"qty", qty}, {"cost", cost}, {"realized", realized}, {"last", last}, {"from_day", from_day}};
  if(!plan.is_null()) j["plan"] = plan;
  if(side == Dir::Short) {
    j["side"] = "short";
    j["held"] = held;
  }
  return j;
}

bool Carry::from_json(const J &j, Carry &c) {
  if(!j.is_object() || !j.contains("symbol") || !j["symbol"].is_string() || !j.contains("qty") || !j["qty"].is_number_integer() ||
     !j.contains("cost") || !j["cost"].is_number_integer())
    return false;
  c.symbol = j["symbol"].get<std::string>();
  c.qty = j["qty"].get<Qty>();
  c.cost = j["cost"].get<Money>();
  c.realized = j.value("realized", Money(0));
  c.last = j.value("last", Px(0));
  c.from_day = j.value("from_day", std::string());
  c.plan = j.value("plan", J());
  std::string sd = j.contains("side") && j["side"].is_string() ? j["side"].get<std::string>() : j.contains("side") ? "?" : "long";
  if(sd != "long" && sd != "short") return false;   // never a guess on which side it is
  c.side = sd == "short" ? Dir::Short : Dir::Long;
  c.held = c.side == Dir::Short && j.contains("held") && j["held"].is_number_integer() ? j["held"].get<Money>() : 0;
  return c.qty > 0 && c.cost > 0;
}

bool carried_for_next_bar(const Carry &c) { return c.plan.is_object() && c.plan.value("exit", "") == "next_bar"; }

int carried_days(const Carry &c) {
  if(!c.plan.is_object() || !c.plan.contains("carried") || !c.plan["carried"].is_number_integer()) return 1;
  return std::max(1, c.plan["carried"].get<int>());
}

std::vector<Carry> carried_out(const std::string &day_folder) {
  std::vector<Carry> out;
  bool finished = false;
  for(const J &r : read_jsonl((fs::path(day_folder) / "journal.jsonl").string())) {
    std::string type = r.value("type", "");
    Carry c;
    // only the first day end's: a restart after the close wrote them again before (the next day multiplied them)
    if(type == "carry_out" && !finished && Carry::from_json(r, c)) out.push_back(c);
    if(type == "snapshot") finished = true;
  }
  if(!finished) out.clear();   // a day that did not finish carried nothing out
  return out;
}

// The day starts with its own virtual_cash: a long's cost is paid again; a short takes what is held against it beyond
// its own proceeds, as the sale did (apply_short_fill), so its cover gives the same cash as on the day it was sold
void Session::book_carry(const Carry &c) {
  bool sh = c.side == Dir::Short;
  Position &p = (sh ? st_.shorts : st_.positions)[c.symbol];
  if(p.qty == 0) p.realized = c.realized;
  p.qty += c.qty;
  p.cost += c.cost;
  if(sh) {
    Money held = c.held > 0 ? c.held : c.cost + short_reserve(c.cost, cfg_.trade.short_margin_pct);
    p.held += held;
    st_.cash -= held - c.cost;
  } else {
    st_.cash -= c.cost;
  }
  if(carried_for_next_bar(c)) (sh ? st_.carried_short : st_.carried)[c.symbol] = carried_days(c);
}

void Session::carry_in(const std::vector<Carry> &in, Ts now) {
  for(const Carry &c : in) {
    book_carry(c);
    J rec = c.to_json();
    rec["type"] = "carry_in";
    journal(rec, now);
  }
}

void Session::end_of_day(Ts now, const std::map<std::string, Px> &last, const std::map<std::string, J> &plans) {
  for(const Order *o : broker_.open_orders()) cancel(o->id, now, "day end");
  // a restart after the day's end (the journal it recovered holds the snapshot): the day end is written once; again,
  // its carry_out records were read twice into the next session (each restart multiplied the carried positions)
  if(day_ended_) return;
  day_ended_ = true;
  std::vector<std::string> held_syms;
  for(const auto &kv : st_.positions)
    if(kv.second.qty > 0) held_syms.push_back(kv.first);
  // D47: an AI core in virtual holds overnight (owner rule: no limits in virtual); paper / live keep the day-end sale
  bool carry = !venue_ && gate_mode(cfg_) == GateMode::AiVirtualFree;
  for(const std::string &s : held_syms) {
    if(venue_) {   // PROD: no made-up fill; the shares are still at the broker (the reconcile and an alert report it)
      journal(J{{"type", "held_at_day_end"}, {"symbol", s}, {"qty", st_.positions[s].qty}}, now);
      continue;
    }
    if(carry) {
      const Position &p = st_.positions[s];
      auto it = last.find(s);
      auto pl = plans.find(s);
      Carry c{s, p.qty, p.cost, p.realized, it != last.end() ? it->second : p.avg(), cal::iso(day_), pl != plans.end() ? pl->second : J(), Dir::Long, 0};
      J rec = c.to_json();
      rec["type"] = "carry_out";
      journal(rec, now);
      continue;
    }
    // A201 (owner 12/21: "Carry it as held at day end"): a rules core in virtual whose day-end flatten found no bar
    // (no trade after it) keeps the shares, as PROD does: held_at_day_end, carried out to the next session and sold
    // there at the next real bar's open, so the P&L has only real prices. Before, a sale at the last price was booked
    // at 20:00 with no bar (ocacore_sim note 7).
    // A222: a long carried in this way and still held (no bar and no usable quote all day) is carried again, its
    // days counted in the plan ("carried": 2 on the second day; the first carry has no count), so the manager
    // escalates it (carried_again)
    const Position &p = st_.positions[s];
    auto it = last.find(s);
    auto was = st_.carried.find(s);
    int days = was != st_.carried.end() ? was->second + 1 : 1;
    J plan{{"exit", "next_bar"}};
    if(days > 1) plan["carried"] = days;
    journal(J{{"type", "held_at_day_end"}, {"symbol", s}, {"qty", p.qty},
              {"why", days > 1 ? "the day-end flatten found no bar again: carried for day " + std::to_string(days) +
                                     ", sold at the next session's first bar or usable quote (A222)"
                               : std::string("the day-end flatten found no bar: held overnight and sold at the next real bar's open (A201)")}},
            now);
    Carry c{s, p.qty, p.cost, p.realized, it != last.end() ? it->second : p.avg(), cal::iso(day_), plan, Dir::Long, 0};
    J rec = c.to_json();
    rec["type"] = "carry_out";
    journal(rec, now);
  }
  std::vector<std::string> short_syms;
  for(const auto &kv : st_.shorts)
    if(kv.second.qty > 0) short_syms.push_back(kv.first);
  for(const std::string &s : short_syms) {
    if(venue_) {   // PROD: no made-up cover either; the short is still at the broker (outside review 2026-12-15)
      journal(J{{"type", "held_at_day_end"}, {"symbol", s}, {"qty", st_.shorts[s].qty}, {"side", "short"}}, now);
      continue;
    }
    // owner 12/25: a short left in virtual (the day-end flatten found no bar, or an AI core's short) is carried and
    // covered at the next session's first real price, as a long is (A201, A222). Before, a cover at the last price was
    // booked at 20:00, at a price that could be hours old
    const Position &p = st_.shorts[s];
    auto it = last.find(s);
    auto was = st_.carried_short.find(s);
    int days = was != st_.carried_short.end() ? was->second + 1 : 1;
    J plan{{"exit", "next_bar"}};
    if(days > 1) plan["carried"] = days;
    auto pl = plans.find(s);   // the entry facts of an AI core's trade record, for the day the cover closes it
    if(pl != plans.end() && pl->second.is_object() && pl->second.contains("memory")) plan["memory"] = pl->second["memory"];
    journal(J{{"type", "held_at_day_end"}, {"symbol", s}, {"qty", p.qty}, {"side", "short"},
              {"why", days > 1 ? "no bar and no usable quote all day: carried for day " + std::to_string(days) +
                                     ", covered at the next session's first bar or usable quote"
                               : std::string("a short still held at the day's end: held overnight and covered at the next session's first bar or usable quote")}},
            now);
    Carry c{s, p.qty, p.cost, p.realized, it != last.end() ? it->second : p.avg(), cal::iso(day_), plan, Dir::Short, p.held};
    J rec = c.to_json();
    rec["type"] = "carry_out";
    journal(rec, now);
  }
  J pos = J::object();
  for(const auto &kv : st_.positions)
    if(kv.second.qty > 0) pos[kv.first] = J{{"qty", kv.second.qty}, {"cost", kv.second.cost}};
  J snap{{"type", "snapshot"}, {"cash", st_.cash}, {"realized", st_.realized}, {"entries", st_.entries},
         {"losses", st_.losses}, {"closed", static_cast<int>(st_.closed.size())}, {"positions", pos}};
  bool any_short = false;
  for(const ClosedTrade &c : st_.closed) any_short = any_short || c.side == Dir::Short;
  J sh = J::object();   // the shorts still held (held_at_day_end): at the broker in PROD, carried out in virtual
  for(const auto &kv : st_.shorts)
    if(kv.second.qty > 0) sh[kv.first] = J{{"qty", kv.second.qty}, {"cost", kv.second.cost}};
  if(!venue_ && fill_rules_at(broker_.fill_rules(), now - 1)) snap["fills"] = "realistic";   // A435: marks the change in the results
  if(any_short || !sh.empty()) snap["shorts"] = sh;   // a day with shorts: their book
  journal(snap, now);
}

bool Session::recover(std::string *why) {
  std::string path = journal_path();
  if(path.empty() || !fs::exists(path)) return true;   // nothing yet: a fresh day
  int bad = 0;
  std::vector<J> recs = read_jsonl(path, &bad);
  if(bad > 0) {
    if(why) *why = std::to_string(bad) + " bad line(s) in " + path;
    return false;
  }
  st_ = DayState();
  st_.cash = px(cfg_.trade.virtual_cash);
  std::vector<FillRules> fills = broker_.fill_rules();
  broker_ = VirtualBroker();
  broker_.set_fill_rules(std::move(fills));
  refusals_ = 0;
  last_refusal_.clear();
  auto purpose_of = [](const std::string &s) {
    if(s == "target") return Purpose::Target;
    if(s == "stop") return Purpose::Stop;
    if(s == "exit") return Purpose::Exit;
    if(s == "flatten") return Purpose::Flatten;
    return Purpose::Entry;
  };
  for(const J &r : recs) {
    std::string type = r.value("type", "");
    if(type == "order") {
      Order o;
      o.id = r.at("id").get<std::uint64_t>();
      o.in.symbol = r.at("symbol").get<std::string>();
      o.in.side = side_of(r.at("side").get<std::string>());
      std::string ot = r.at("otype").get<std::string>();
      o.in.type = ot == "MARKET" ? OrderType::Market : ot == "STOP" ? OrderType::Stop : OrderType::Limit;
      o.in.qty = r.at("qty").get<Qty>();
      o.in.limit = r.at("limit").get<Px>();
      o.in.stop = r.at("stop").get<Px>();
      o.in.purpose = purpose_of(r.at("purpose").get<std::string>());
      o.in.tag = r.value("tag", "");
      o.in.risk_stop = r.value("risk_stop", Px(0));
      o.placed = r.at("placed").get<Ts>();
      broker_.restore(o);
    } else if(type == "stop_watch") {
      broker_.set_triggered(r.at("id").get<std::uint64_t>());
    } else if(type == "cancel") {
      broker_.cancel(r.at("id").get<std::uint64_t>());
    } else if(type == "fill") {
      Fill f;
      f.order_id = r.at("id").get<std::uint64_t>();
      f.symbol = r.at("symbol").get<std::string>();
      f.side = side_of(r.at("side").get<std::string>());
      f.qty = r.at("qty").get<Qty>();
      f.price = r.at("price").get<Px>();
      f.t = r.at("t").get<Ts>();
      f.purpose = purpose_of(r.at("purpose").get<std::string>());
      f.tag = r.value("tag", "");
      if(f.order_id && r.value("final", true)) broker_.cancel(f.order_id);   // a filled order is closed (a broker's partial fill: not yet)
      apply_fill(f);
    } else if(type == "carry_in") {   // D47: a position carried in from the last session
      Carry c;
      if(Carry::from_json(r, c)) book_carry(c);
    } else if(type == "snapshot") {   // the day end is in the journal already
      day_ended_ = true;
    } else if(type == "refused") {
      refusals_++;
      last_refusal_[r.value("symbol", "") + "|" + r.value("purpose", "")] = r.value("reason", "");
    }
  }
  return true;
}

}  // namespace osa
