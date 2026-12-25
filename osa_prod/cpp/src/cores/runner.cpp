// SPDX-License-Identifier: GPL-3.0-or-later
#include "runner.h"

#include "audit.h"

#include "manual_orders.h"
#include "edge_rules.h"
#include "simple_rules.h"

#include <algorithm>
#include <cctype>
#include <filesystem>
#include <set>

#include "short_rules.h"

namespace fs = std::filesystem;

namespace osa {

J DaySummary::to_json() const {
  J j{{"core", core}, {"day", day}, {"fills", fills}, {"round_trips", round_trips}, {"wins", wins}, {"losses", losses},
      {"refusals", refusals}, {"realized", J(dollars(realized))}, {"trades", trades}};
  if(!carried.empty()) j["carried"] = carried;
  return j;
}

std::unique_ptr<Strategy> make_strategy(const CoreConfig &cfg, MarketSource &src, const cal::Date &day,
                                        const std::string &folder, const std::string &prompt_dir) {
  if(cfg.model == ModelType::SipRules && cfg.trade.plan_side == "short") return std::make_unique<ShortRulesStrategy>();
  if(cfg.model == ModelType::SimpleRules && cfg.trade.plan_side == "short") {
    J r = src.regime_info(day);
    return std::make_unique<SimpleShortStrategy>(r.is_object() ? Regime::from_json(r) : Regime(), nullptr,
                                                 daily_stats_from_json(src.daily_info(day)));
  }
  if(cfg.model == ModelType::SipRules) return std::make_unique<SipRulesStrategy>(nullptr, daily_stats_from_json(src.daily_info(day)));
  if(cfg.model == ModelType::SimpleRules) {
    J r = src.regime_info(day);
    return std::make_unique<SimpleRulesStrategy>(r.is_object() ? Regime::from_json(r) : Regime());
  }
  if(cfg.model == ModelType::EdgeRules) return make_edge_strategy(cfg.edge_setup, folder, cal::iso(day));
  std::string prompt;
  if(!prompt_dir.empty()) read_text((fs::path(prompt_dir) / cfg.ai.prompt_file).string(), prompt);
  if(!prompt.empty() && !cfg.ai.prompt_note.empty()) prompt += "\n" + cfg.ai.prompt_note + "\n";   // the operators' note
  std::string ai_folder = folder.empty() ? std::string() : (fs::path(folder) / "ai").string();
  if(!ai_folder.empty()) {
    std::error_code ec;
    fs::create_directories(ai_folder, ec);
  }
  return std::make_unique<AiTraderStrategy>(make_model(cfg, src.decisions(day)), prompt, ai_folder);
}

bool HostConfigFeed::poll(Ts now, CoreConfig &cfg, J &changes) {
  bool got = false;
  for(const CoreHost::Change &c : host_.begin_cycle(now, cycle_)) {
    if(c.core != core_ || c.action == "refused") continue;
    const CoreState *st = host_.core(core_);
    if(!st) continue;   // removed: the day goes on with the config it has
    cfg = st->cfg;
    changes = c.changes;
    got = true;
  }
  return got;
}

DayRunner::DayRunner(const CoreConfig &cfg, const cal::Date &day, const std::string &folder, Strategy *st,
                     ConfigFeed *feed, bool fresh)
    : session_(cfg, folder, day), st_(st), feed_(feed), day_(day), enabled_(cfg.enabled || !feed) {
  sum_.core = cfg.name;
  sum_.day = cal::iso(day);
  if(fresh && !folder.empty()) {
    std::error_code ec;
    fs::remove(fs::path(folder) / "journal.jsonl", ec);
    fs::remove(fs::path(folder) / "decisions.jsonl", ec);
  }
}

void DayRunner::news_wake(int m, const std::string &detail) {
  if(!enabled_) return;
  StrategyContext ctx(session_, book_, cal::from_et(day_, m));
  st_->on_news_wake(ctx, detail);
}

void DayRunner::hold_entries(bool held, int m, const std::string &why) {
  if(held == held_) return;
  Ts now = cal::from_et(day_, m);
  StrategyContext ctx(session_, book_, now);
  if(held && enabled_) st_->on_disable(ctx);   // the working entries are cancelled; exits stay
  held_ = held;
  session_.decision(J{{"type", "entries_held"}, {"held", held}, {"why", why}}, now);
}

void DayRunner::history(const std::vector<std::pair<std::string, Bar>> &bars) {
  for(const auto &sb : bars) book_.add(sb.first, sb.second);   // A282: the strategy's view only (no order, no fill)
}

int DayRunner::late_bars(int m, const std::vector<std::pair<std::string, Bar>> &bars) {
  Ts now = cal::from_et(day_, m) + 60;
  int n = 0;
  for(const auto &sb : bars) {
    std::vector<Fill> fills = session_.exits_on_late_bar(sb.first, sb.second);
    StrategyContext ctx(session_, book_, now);
    for(const Fill &f : fills) {
      sum_.fills++;
      n++;
      st_->on_fill(ctx, f);
    }
  }
  return n;
}

int DayRunner::quote_exits(int m, const std::vector<Quote> &quotes, std::vector<Fill> *would) {
  Ts start = cal::from_et(day_, m), now = start + 60;
  int n = 0;
  for(const Quote &q : quotes) {
    std::vector<Fill> w;
    std::vector<Fill> fills = session_.exits_on_quote(q, start, &w);
    if(would) would->insert(would->end(), w.begin(), w.end());
    StrategyContext ctx(session_, book_, now);
    for(const Fill &f : fills) {
      sum_.fills++;
      n++;
      st_->on_fill(ctx, f);
    }
  }
  return n;
}

void DayRunner::minute(int m, const std::vector<std::pair<std::string, Bar>> &bars, const std::vector<PlanRow> &rows,
                       const std::vector<PlanRow> *list) {
  Ts start = cal::from_et(day_, m);
  Ts now = start + 60;
  if(feed_) {   // the start of the model cycle: a changed core.json applies now
    CoreConfig next;
    J changes;
    if(feed_->poll(now, next, changes)) {
      std::string detail;
      // the model / plan side: another Strategy, swapped in on this cycle when the core is flat (else pending)
      {
        const CoreConfig &cur = session_.config();
        bool differs = next.model != cur.model || next.trade.plan_side != cur.trade.plan_side;
        if(!differs) {
          if(pending_model_) detail = "the pending model change is withdrawn (the file is back to " + std::string(model_name(cur.model)) + ")";
          pending_model_.reset();
        } else if(!on_model_change_) {
          detail = "the model / plan_side change waits for the next day's start (this day keeps " + std::string(model_name(cur.model)) +
                   " / " + cur.trade.plan_side + ")";
          next.model = cur.model;
          next.trade.plan_side = cur.trade.plan_side;
        } else if(flat()) {
          Strategy *ns = on_model_change_(next);
          pending_model_.reset();
          if(ns) {
            st_ = ns;
            detail = std::string("model now ") + model_name(next.model) + " / " + next.trade.plan_side + " (the core was flat)";
          } else {
            detail = "the model change was refused (the old model stays)";
            next.model = cur.model;
            next.trade.plan_side = cur.trade.plan_side;
          }
        } else {
          pending_model_ = next;
          detail = std::string("model ") + model_name(next.model) + " / " + next.trade.plan_side +
                   " pending until the core is flat (keeps " + model_name(cur.model) + " / " + cur.trade.plan_side + ")";
          next.model = cur.model;
          next.trade.plan_side = cur.trade.plan_side;
        }
      }
      // the broker account / run mode: only while the core is flat (no shares, no working order); else pending
      const CoreConfig &cur = session_.config();
      if(next.broker != cur.broker || next.run_mode != cur.run_mode) {
        if(flat()) {
          if(on_broker_change_) on_broker_change_(next);
          pending_broker_.reset();
        } else {
          pending_broker_ = next;
          detail += std::string(detail.empty() ? "" : "; ") + "broker " + broker_name(next.broker) + " / run_mode " +
                    run_mode_name(next.run_mode) + " pending until the core is flat (keeps " + broker_name(cur.broker) + " / " +
                    run_mode_name(cur.run_mode) + ")";
          next.broker = cur.broker;
          next.run_mode = cur.run_mode;
        }
      }
      session_.apply_config(next, changes, now, detail);
      StrategyContext ctx(session_, book_, now);
      if(enabled_ && !next.enabled) st_->on_disable(ctx);
      enabled_ = next.enabled;
    }
  }
  if(pending_broker_ && flat()) {   // a broker / run mode change that waited for the core to be flat
    CoreConfig c = session_.config();
    J ch = J::array({J{{"key", "broker"}, {"old", broker_name(c.broker)}, {"new", broker_name(pending_broker_->broker)}},
                     J{{"key", "run_mode"}, {"old", run_mode_name(c.run_mode)}, {"new", run_mode_name(pending_broker_->run_mode)}}});
    c.broker = pending_broker_->broker;
    c.run_mode = pending_broker_->run_mode;
    c.live = pending_broker_->live;
    c.trade = pending_broker_->trade;
    if(on_broker_change_) on_broker_change_(c);
    session_.apply_config(c, ch, now, "the pending broker / run_mode change applied: the core is flat");
    audit::config_pending_applied(c.name, ch, "the pending broker / run_mode change applied: the core is flat", now);
    pending_broker_.reset();
  }
  if(pending_model_ && flat() && on_model_change_) {   // a model change that waited for the core to be flat
    CoreConfig c = session_.config();
    J ch = J::array({J{{"key", "model"}, {"old", model_name(c.model)}, {"new", model_name(pending_model_->model)}},
                     J{{"key", "settings.plan_side"}, {"old", c.trade.plan_side}, {"new", pending_model_->trade.plan_side}}});
    c.model = pending_model_->model;
    c.trade.plan_side = pending_model_->trade.plan_side;
    pending_model_.reset();
    if(Strategy *ns = on_model_change_(c)) {
      st_ = ns;
      session_.apply_config(c, ch, now, "the pending model change applied: the core is flat");
      audit::config_pending_applied(c.name, ch, "the pending model change applied: the core is flat", now);
    }
  }
  if(session_.venue()) {   // PROD: the broker's fills and the live protection's checks (order_venue.h)
    std::vector<Fill> fills = session_.cycle(now, book_.lasts());
    StrategyContext ctx(session_, book_, now);
    for(const Fill &f : fills) {
      sum_.fills++;
      st_->on_fill(ctx, f);
    }
  }
  // HALT (an entry guard with cancel_working): a virtual core's working entries are cancelled too; PROD: the LiveGuard
  if(!session_.venue()) session_.cancel_guarded_entries(now);
  const TradeSettings &t = session_.config().trade;   // this cycle's settings
  // every core is flattened at min(flatten_at, close - 5) (owner 12/20: flatten at 3:55 PM); an extended-hours core is
  // flattened again at post_flatten_at (its post-session entries), kept before the post end on an early close day
  int post_flat = post_flatten_minute(t, day_);
  int reg_flat = regular_flatten_minute(t, day_);
  for(const auto &sb : bars) {
    book_.add(sb.first, sb.second);
    std::vector<Fill> fills = session_.on_bar(sb.first, sb.second);
    StrategyContext ctx(session_, book_, now);
    bool entered = false;
    for(const Fill &f : fills) {
      sum_.fills++;
      if(f.purpose == Purpose::Entry) entered = true;
      st_->on_fill(ctx, f);
    }
    // A191: the stop of an entry that filled in this bar works on this bar too (no minute without a stop)
    if(entered)
      for(const Fill &f : session_.stops_on_fill_bar(sb.first, sb.second)) {
        sum_.fills++;
        st_->on_fill(ctx, f);
      }
    st_->on_bar(ctx, sb.first, sb.second);
  }
  StrategyContext ctx(session_, book_, now);
  // the entry time limit every minute, a bar or not (CHANGELOG A97): before the rows, so a freed slot is used this minute
  if(Executor *ex = st_->executor()) ex->on_clock(ctx);
  if(list && enabled_ && !held_) st_->on_list(ctx, *list);   // A258: rows that left the list stop waiting; waiting rows refreshed
  for(const PlanRow &r : rows)
    if(enabled_ && !held_) st_->on_plan(ctx, r);   // a disabled core lets the rows go by (A268: a held one too)
  if(enabled_ && !held_) st_->on_minute(ctx);
  int nm = m + 1;   // the minute that starts now
  // C8: an AI core in virtual (gate mode AiVirtualFree) is never flattened at flatten_at / post_flatten_at: it
  // holds until it exits or its stop or target fills, overnight too (D47: carried into the next session at 20:00).
  // Paper / live AI cores and every rules core are flattened as always.
  bool no_flatten = gate_mode(session_.config()) == GateMode::AiVirtualFree;
  // a window, not one minute: the first minute at or past it flattens (once a day each), so a flatten_at
  // moved behind the clock by a settings change, or a minute that never came, still sells
  for(int i = 0; i < 2; i++) {
    int at = i == 0 ? reg_flat : post_flat;
    bool &done = i == 0 ? reg_flat_done_ : post_flat_done_;
    if(at <= 0 || nm < at || done) continue;
    done = true;
    std::string why = (i == 0 ? "flatten_at " : "post_flatten_at ") + cal::hhmm(at);
    if(nm > at) why += " (late, at " + cal::hhmm(nm) + ": its minute was missed)";
    if(no_flatten) session_.decision(J{{"action", "flatten_skipped"}, {"why", why + ": an AI core in virtual is not flattened (C8)"}}, now);
    else session_.flatten(now, why);
  }
  last_minute_ = m;
}

bool DayRunner::flat() const {
  for(const auto &kv : session_.day_state().positions)
    if(kv.second.qty != 0) return false;
  for(const auto &kv : session_.day_state().shorts)
    if(kv.second.qty != 0) return false;
  return session_.open_orders().empty();
}

J DayRunner::manual(int m, const J &request) {
  audit::ActorScope who(audit::kOwnerManual);   // the orders it places are the owner's (docs/audit.md)
  StrategyContext ctx(session_, book_, cal::from_et(day_, m));
  ManualRequest r;
  std::string why;
  if(!parse_manual_request(request, r, why)) {
    ctx.decide(J{{"type", "manual"}, {"source", "manual"}, {"result", "error"}, {"why", why}});
    return J{{"status", "error"}, {"reason", why}, {"at", cal::et_iso(ctx.now())}};
  }
  return apply_manual_request(*st_, ctx, r);
}

void DayRunner::carry_in(const std::vector<Carry> &in) {
  if(in.empty()) return;
  Ts now = cal::from_et(day_, 240);
  session_.carry_in(in, now);
  StrategyContext ctx(session_, book_, now);
  for(const Carry &c : in) {
    if(carried_for_next_bar(c)) {   // A201: a rules core's day end without a bar
      OrderIntent o;
      o.symbol = c.symbol;
      o.side = c.side == Dir::Short ? Side::Cover : Side::Sell;
      o.type = OrderType::Market;
      o.qty = c.qty;
      o.purpose = Purpose::Flatten;
      o.tag = "carried";
      session_.submit(o, now);   // fills at the symbol's first bar of this session (its open); A222: or, with no bar,
                                 // at the bid of its first usable quote (the manager's quote path); a short's
                                 // cover: at the ask
      st_->on_carried_exit(ctx, c);
      continue;
    }
    if(!st_->on_carry_in(ctx, c) && st_->executor()) st_->executor()->adopt(ctx, c.symbol, c.plan);
  }
}

bool DayRunner::pin_to_journal(const std::string &prev, std::string &why) {
  std::string cur = session_.journal_path();
  if(cur.empty()) {
    why = "the day has no journal on disk";
    return false;
  }
  int bad = 0;
  std::vector<J> recs = read_jsonl(prev, &bad);
  if(bad > 0) {
    why = std::to_string(bad) + " bad line(s) in " + prev;
    return false;
  }
  std::error_code ec;
  fs::copy_file(prev, cur, fs::copy_options::overwrite_existing, ec);
  if(ec) {
    why = "cannot copy " + prev + ": " + ec.message();
    return false;
  }
  if(!session_.recover(&why)) return false;
  Ts now = cal::from_et(day_, last_minute_ + 1);
  // the levels of each held long, from its working exit orders
  std::map<std::string, Px> stops, cover_stops;   // high-severity 12/23: shorts are pinned too (RETO, short_bias)
  std::map<std::string, std::vector<Px>> targets, cover_targets;
  std::vector<std::uint64_t> ids;
  Executor *ex = st_->executor();
  // a core with no executor (the edge cores: runner_shorts, tqqq_trend) has nothing that places its exits again, so
  // its working exits (the protective stops) are kept as the journal has them; only its entries are cancelled. Before,
  // they were cancelled too and the positions were left with no stop
  J kept_exits = J::array();
  std::set<std::string> carried_covers;
  for(const Order *o : session_.open_orders()) {
    bool sell = o->in.side == Side::Sell, cover = o->in.side == Side::Cover;
    if(!ex && (sell || cover)) {
      kept_exits.push_back(J{{"id", o->id}, {"symbol", o->in.symbol}, {"purpose", purpose_name(o->in.purpose)}});
      continue;
    }
    if(cover && o->in.type == OrderType::Market && o->in.tag == "carried") {   // a carried short's cover still waiting for
      kept_exits.push_back(J{{"id", o->id}, {"symbol", o->in.symbol}, {"purpose", purpose_name(o->in.purpose)}});   // its first
      carried_covers.insert(o->in.symbol);   // bar or quote: it stays, and no executor takes the position over
      continue;
    }
    ids.push_back(o->id);
    if(!sell && !cover) continue;
    if(o->in.purpose == Purpose::Stop) (sell ? stops : cover_stops)[o->in.symbol] = o->in.stop;
    if(o->in.purpose == Purpose::Target) (sell ? targets : cover_targets)[o->in.symbol].push_back(o->in.limit);
  }
  for(std::uint64_t id : ids) session_.cancel(id, now, "a restart pinned to the journal (A187): placed again");
  if(ex) ex->reset();
  StrategyContext ctx(session_, book_, now);
  J adopted = J::array();
  // each held long's entry, from the journal: its plan's buy and stop (the order's limit and risk_stop) and the last
  // entry fill's time. The risk is the plan's, not the working stop's distance: a stop already moved to break-even or
  // trailing over the buy left the position with no R, so the trail stopped where the restart found it
  std::map<std::uint64_t, std::pair<Px, Px>> entry_orders;   // id -> (limit, risk_stop)
  std::map<std::string, std::pair<Px, Px>> entry_plan;       // symbol -> (buy, stop) of the last filled entry
  std::map<std::string, Ts> entry_t;
  std::map<std::string, std::pair<Px, Px>> short_plan;   // symbol -> (sale price, stop) of the last filled short entry
  std::map<std::string, Ts> short_t;
  for(const J &r : recs) {
    std::string type = r.value("type", ""), side = r.value("side", "");
    if(type == "order" && r.value("purpose", "") == "entry" && (side == "BUY" || side == "SHORT"))
      entry_orders[r.value("id", std::uint64_t(0))] = {r.value("limit", Px(0)), r.value("risk_stop", Px(0))};
    if(type == "fill" && r.value("purpose", "") == "entry" && (side == "BUY" || side == "SHORT")) {
      std::string sym = r.value("symbol", "");
      auto o = entry_orders.find(r.value("id", std::uint64_t(0)));
      if(o != entry_orders.end()) (side == "BUY" ? entry_plan : short_plan)[sym] = o->second;
      Ts &et = (side == "BUY" ? entry_t : short_t)[sym];
      et = std::max(et, r.value("t", Ts(0)));
    }
  }
  const TradeSettings &ts = session_.config().trade;
  for(const auto &kv : session_.day_state().positions) {
    if(kv.second.qty <= 0 || !ex) continue;
    Px avg = kv.second.avg();
    J info{{"buy", avg}, {"source", "pinned"}};
    auto s = stops.find(kv.first);
    if(s != stops.end()) {
      info["stop"] = s->second;
      if(avg > s->second) info["risk"] = avg - s->second;
    }
    auto ep = entry_plan.find(kv.first);
    if(ep != entry_plan.end() && ep->second.second > 0) {
      Px buy = ep->second.first > 0 ? ep->second.first : avg;
      if(buy > ep->second.second) {
        Px risk = buy - ep->second.second;
        info["buy"] = buy;
        info["risk"] = risk;
        // the high since the entry, as the executor counts it (A266: the fill's bar gives its close), and the
        // break-even and trail it had turned on from that high
        Ts et = entry_t.count(kv.first) ? entry_t[kv.first] : 0;
        Px high = avg;
        for(const Bar &b : book_.bars(kv.first))
          if(et > 0 && b.t + 60 > et) high = std::max(high, b.t <= et ? b.c : b.h);
        info["high"] = high;
        info["entry_t"] = et;
        double h = static_cast<double>(high), a = static_cast<double>(avg), r = static_cast<double>(risk);
        info["breakeven"] = ts.breakeven_at_r > 0 && h >= a + ts.breakeven_at_r * r;
        info["trail"] = ts.exit_trail && h >= a + ts.trail_activate_r * r;
      }
    }
    auto t = targets.find(kv.first);
    if(t != targets.end() && !t->second.empty()) {
      std::sort(t->second.begin(), t->second.end());
      info["t1"] = t->second.front();
      info["t2"] = t->second.back();
    }
    ex->adopt(ctx, kv.first, info);
    adopted.push_back(kv.first);
  }
  // the held shorts, mirrored: the entry's sale price and stop, the low since the entry (A266: the fill's bar gives its
  // close), break-even and trail as on_bar_short turns them on, the working cover stop and targets. A replay never
  // changes a short's size: the journal's position stands (12/23: RETO's SHORT 2 was replayed as SHORT 64)
  for(const auto &kv : session_.day_state().shorts) {
    if(kv.second.qty <= 0 || !ex || carried_covers.count(kv.first)) continue;
    Px avg = kv.second.avg();
    J info{{"buy", avg}, {"source", "pinned"}};
    auto s = cover_stops.find(kv.first);
    if(s != cover_stops.end()) {
      info["stop"] = s->second;
      if(s->second > avg) info["risk"] = s->second - avg;
    }
    auto sp = short_plan.find(kv.first);
    if(sp != short_plan.end() && sp->second.second > 0) {
      Px sale = sp->second.first > 0 ? sp->second.first : avg;
      if(sp->second.second > sale) {
        Px risk = sp->second.second - sale;
        info["buy"] = sale;
        info["risk"] = risk;
        if(!info.contains("stop")) info["stop"] = sp->second.second;
        Ts et = short_t.count(kv.first) ? short_t[kv.first] : 0;
        Px low = avg;
        for(const Bar &b : book_.bars(kv.first))
          if(et > 0 && b.t + 60 > et) low = std::min(low, b.t <= et ? b.c : b.l);
        info["low"] = low;
        info["entry_t"] = et;
        double l = static_cast<double>(low), a = static_cast<double>(avg), r = static_cast<double>(risk);
        info["breakeven"] = ts.breakeven_at_r > 0 && l <= a - ts.breakeven_at_r * r;
        info["trail"] = ts.exit_trail && l <= a - ts.trail_activate_r * r;
      }
    }
    auto t = cover_targets.find(kv.first);
    if(t != cover_targets.end() && !t->second.empty()) {
      std::sort(t->second.begin(), t->second.end());
      info["t1"] = t->second.back();    // a short's first target is the higher price
      info["t2"] = t->second.front();
    }
    ex->adopt_short(ctx, kv.first, info);
    adopted.push_back(kv.first);
  }
  // A ticker whose last executor entry ended unfilled before the restart keeps that end (T6): reset() forgot its
  // done track, so with reenter_after_unfilled false the list's next row placed the entry again. The end is the
  // journal's cancel of that entry: expired (its time limit or the last entry time), halted (halt_cancel), or any
  // other (broken, a broker end) that kept the ticker done. Not kept: an entry still working at this restart (it is
  // cancelled above to be placed again), one cancelled by an earlier pinned restart or for the open's new levels (the
  // executor forgot those itself), one never sent (no track), and the owner's manual entries.
  J kept = J::array();
  if(ex) {
    std::set<std::uint64_t> open_now(ids.begin(), ids.end());
    struct LastEntry {
      std::uint64_t id = 0;
      Dir side = Dir::Long;
      Px buy = 0, stop = 0;
    };
    std::map<std::string, LastEntry> last_entry;
    std::map<std::uint64_t, std::string> cancel_why;
    std::set<std::uint64_t> filled;
    for(const J &r : recs) {
      std::string type = r.value("type", "");
      if(type == "order" && r.value("purpose", "") == "entry") {
        std::string side = r.value("side", ""), tag = r.value("tag", "");
        bool ours = tag.size() >= 2 && (tag[0] == 'b' || tag[0] == 's') && std::isdigit(static_cast<unsigned char>(tag[1]));
        if(!ours || (side != "BUY" && side != "SHORT")) continue;
        LastEntry &e = last_entry[r.value("symbol", "")];
        e.id = r.value("id", std::uint64_t(0));
        e.side = side == "SHORT" ? Dir::Short : Dir::Long;
        e.buy = r.value("limit", Px(0));
        e.stop = r.value("risk_stop", Px(0));
      } else if(type == "cancel") {
        cancel_why[r.value("id", std::uint64_t(0))] = r.value("why", "");
      } else if(type == "fill") {
        filled.insert(r.value("id", std::uint64_t(0)));
      }
    }
    auto starts = [](const std::string &s, const char *p) { return s.rfind(p, 0) == 0; };
    for(const auto &kv : last_entry) {
      const LastEntry &e = kv.second;
      if(kv.first.empty() || e.id == 0 || open_now.count(e.id)) continue;
      if(session_.day_state().positions.count(kv.first) && session_.day_state().positions.at(kv.first).qty > 0) continue;
      if(session_.day_state().shorts.count(kv.first) && session_.day_state().shorts.at(kv.first).qty > 0) continue;
      auto c = cancel_why.find(e.id);
      std::string w = c != cancel_why.end() ? c->second : std::string();
      if(c != cancel_why.end() && (starts(w, "not sent: ") || starts(w, "a restart pinned to the journal") || starts(w, "new levels")))
        continue;
      bool unfilled = !filled.count(e.id);
      bool expired = unfilled && (starts(w, "entry expired") || starts(w, "the last entry time passed"));
      bool halted = unfilled && starts(w, "halt_cancel");
      ex->restore_done(kv.first, e.side, e.buy, e.stop, expired, halted);
      kept.push_back(J{{"symbol", kv.first}, {"expired", expired}, {"halted", halted}});
    }
  }
  // A451: the day's fill count is the journal's, not the discarded replay's
  sum_.fills = static_cast<int>(std::count_if(recs.begin(), recs.end(), [](const J &r) { return r.value("type", "") == "fill"; }));
  J pinned{{"type", "replay_pinned"}, {"from", fs::path(prev).filename().string()}, {"adopted", adopted}};
  if(!kept_exits.empty()) pinned["kept_exits"] = kept_exits;
  if(!kept.empty()) pinned["done"] = kept;
  session_.note(pinned, now);
  return true;
}

DaySummary DayRunner::finish() {
  std::map<std::string, J> plans;   // D47: the model's levels of what an AI core in virtual carries
  for(const auto &kv : session_.day_state().positions) {
    if(kv.second.qty <= 0) continue;
    J info = st_->carry_info(kv.first);
    if(info.is_null() && st_->executor()) info = st_->executor()->carry_info(kv.first);
    plans[kv.first] = info;
  }
  for(const auto &kv : session_.day_state().shorts)   // a short is carried for its next-bar cover: only its trade record's facts
    if(kv.second.qty > 0 && !plans.count(kv.first)) plans[kv.first] = st_->carry_info(kv.first);
  session_.end_of_day(cal::from_et(day_, 1200), book_.lasts(), plans);
  {
    StrategyContext ctx(session_, book_, cal::from_et(day_, 1200));
    st_->on_day_end(ctx);
  }
  const DayState &d = session_.day_state();
  sum_.realized = d.realized;
  sum_.refusals = session_.refusals();
  for(const ClosedTrade &c : d.closed) {
    sum_.round_trips++;
    if(c.pnl > 0) sum_.wins++;
    if(c.pnl < 0) sum_.losses++;
    J tr{{"symbol", c.symbol}, {"pnl", J(dollars(c.pnl))}};
    if(c.side == Dir::Short) tr["side"] = "short";
    sum_.trades.push_back(tr);
  }
  for(const Carry &c : carried_out(session_.folder())) {
    sum_.carried.push_back(J{{"symbol", c.symbol}, {"qty", c.qty}, {"cost", J(dollars(c.cost))}, {"last", J(dollars(c.last))}});
    if(c.side == Dir::Short) sum_.carried.back()["side"] = "short";
  }
  if(session_.folder().empty()) {   // nothing on disk (tests): what the books still hold
    for(const auto &kv : d.positions)
      if(kv.second.qty > 0) sum_.carried.push_back(J{{"symbol", kv.first}, {"qty", kv.second.qty}, {"cost", J(dollars(kv.second.cost))}});
    for(const auto &kv : d.shorts)
      if(kv.second.qty > 0) sum_.carried.push_back(J{{"symbol", kv.first}, {"qty", kv.second.qty}, {"cost", J(dollars(kv.second.cost))}, {"side", "short"}});
  }
  return sum_;
}

DaySummary run_day(const CoreConfig &cfg, MarketSource &src, const cal::Date &day, const std::string &folder,
                   const std::string &prompt_dir, Strategy *given, ConfigFeed *feed) {
  std::unique_ptr<Strategy> own;
  Strategy *st = given;
  if(!st) {
    own = make_strategy(cfg, src, day, folder, prompt_dir);
    st = own.get();
  }
  DayRunner run(cfg, day, folder, st, feed, true);
  run.session().set_origin("replay");   // a replay: every record says so, and the site export never publishes it
  // the day's bars, by minute
  std::map<Ts, std::vector<std::pair<std::string, Bar>>> by_min;
  for(const std::string &s : src.symbols(day))
    for(const Bar &b : src.bars(s, day)) by_min[b.t].push_back({s, b});
  std::vector<PlanRow> plan = src.plan(day);
  size_t next_row = 0;
  static const std::vector<std::pair<std::string, Bar>> none;
  for(int m = 240; m < 1200; m++) {
    Ts start = cal::from_et(day, m);
    auto it = by_min.find(start);
    std::vector<PlanRow> rows;
    while(next_row < plan.size() && plan[next_row].time <= start + 60) rows.push_back(plan[next_row++]);
    run.minute(m, it != by_min.end() ? it->second : none, rows);
  }
  return run.finish();
}

}  // namespace osa
