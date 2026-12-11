// ----------------------------------------------------------- //
// C++ Source Code File
// C++ Compiler Used: GNU
// Produced By: DataReel Software Development Team
// File Creation Date: 11/17/2026
// Date Last Modified: 11/17/2026
// Copyright (c) 2001-2026 DataReel Software Development
// ----------------------------------------------------------- //
/*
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
// osa_trader_rules: the SIP trader's pure rule functions in C++ (strategy.h, planner.h, plan_rules.h), one call per
// input line.
//
//   osa_trader_rules < calls.jsonl > results.jsonl
//
// Each input line is {"fn": "<module>.<function>", "args": {...}}; each output line is {"ok": true, "result": ...}
// or {"ok": false, "error": "..."}, in the same order. The parity test (python/osa_sip/tests/test_trader_rules_cpp.py)
// sends the same calls to the Python functions and compares every result. The trader cycle calls the headers
// directly; this program exists for the parity runs.
// ----------------------------------------------------------- //

#include <iostream>
#include <string>

#include "plan_rules.h"
#include "planner.h"
#include "pre_buy.h"
#include "entry_discipline.h"
#include "risk.h"
#include "agbrf.h"
#include "news.h"
#include "flatten_price.h"
#include "order_guard.h"
#include "setups.h"
#include "runner.h"
#include "explosive.h"
#include "news_slots.h"
#include "broker.h"
#include "news_gate.h"
#include "short_trader.h"
#include "carry.h"
#include "human.h"
#include "pyjson.h"
#include "personal_quota.h"
#include "cone_gate.h"
#include "china_timing.h"
#include "manual.h"
#include "settings.h"
#include "mtf.h"
#include "htf.h"
#include "techcheck.h"
#include "toxicity.h"
#include "bar_cache.h"
#include "tox_flags.h"
#include "facts.h"
#include "mtf_feed.h"
#include "corrections.h"
#include "evidence.h"
#include "etf_fast.h"
#include "regime.h"
#include "trader.h"
#include "patterns.h"
#include "strategy.h"
#include "report.h"
#include "manual_view.h"
#include "night.h"
#include "replay.h"
#include "fillcheck.h"

using namespace otr;
using reg::J;

static const J &arg(const J &args, const char *k) { return get(args, k); }
static std::string sarg(const J &args, const char *k, const std::string &dflt = "") {
    const J &v = arg(args, k);
    return v.is_string() ? v.get<std::string>() : dflt;
}
static Opt oarg(const J &args, const char *k) { return num(arg(args, k)); }
// a float argument that may be NaN (Python passes a NaN float through where None means "not given")
static Opt oarg_nan(const J &args, const char *k) {
    const J &v = arg(args, k);
    if(v.is_number_float() && std::isnan(v.get<double>())) return Opt(v.get<double>());
    return num(v);
}
static double darg(const J &args, const char *k, double dflt) {
    Opt v = num(arg(args, k));
    return v ? *v : dflt;
}
static long long iarg(const J &args, const char *k, long long dflt) {
    const J &v = arg(args, k);
    if(v.is_number_integer()) return v.get<long long>();
    Opt d = num(v);
    return d ? (long long)*d : dflt;
}
static J levels_json(const std::vector<double> &v) {
    J a = J::array();
    for(double x : v) a.push_back(x);
    return a;
}
static J intents_json(const std::vector<planner::OrderIntent> &v) {
    J a = J::array();
    for(const auto &o : v) a.push_back(o.record());
    return a;
}
static std::vector<planner::OrderIntent> intents_arg(const J &args, const char *k) {
    std::vector<planner::OrderIntent> out;
    const J &v = arg(args, k);
    if(v.is_array())
        for(const auto &r : v) out.push_back(planner::OrderIntent::from_record(r));
    return out;
}

static J call(const std::string &fn, const J &a) {
    const J &row = arg(a, "row");
    const J &settings = arg(a, "settings");
    // strategy
    if(fn == "strategy.px") { Opt p = oarg(a, "price"); return opt_json(strategy::px(p)); }
    if(fn == "strategy.tick") return strategy::tick(oarg(a, "price"));
    if(fn == "strategy.higher_low") {
        std::vector<double> lows;
        for(const auto &x : arg(a, "lows")) lows.push_back(reg::to_float(x, "low"));
        return strategy::higher_low(lows);
    }
    if(fn == "strategy.downtrend") return strategy::downtrend(row);
    if(fn == "strategy.entry_mode") return strategy::entry_mode(row);
    if(fn == "strategy.bottom_confirmed") return strategy::bottom_confirmed(row);
    if(fn == "strategy.exit_mode") return strategy::exit_mode(row, darg(a, "min_reward_risk", 1.5));
    if(fn == "strategy.weakened") return strategy::weakened(row);
    if(fn == "strategy.buy_levels") return levels_json(strategy::buy_levels(row, sarg(a, "mode")));
    if(fn == "strategy.parse_window") {
        double x, y;
        if(!strategy::parse_window(sarg(a, "text"), x, y)) return J();
        return J::array({x, y});
    }
    if(fn == "strategy.ext_window_reason")
        return strategy::ext_window_reason(row, sarg(a, "phase"), darg(a, "minute", 0), settings);
    // planner
    if(fn == "planner.price_text") return planner::price_text(darg(a, "price", 0));
    if(fn == "planner.client_order_id")
        return planner::client_order_id(sarg(a, "day"), sarg(a, "ticker"), sarg(a, "leg"));
    if(fn == "planner.news_pick") return planner::news_pick(row);
    if(fn == "planner.hot_pick") return planner::hot_pick(row);
    if(fn == "planner.pick_size_factor") return planner::pick_size_factor(row, settings);
    if(fn == "planner.eligible") return planner::eligible(row, settings, sarg(a, "etf_why"));
    if(fn == "planner.position_size") {
        std::vector<double> lv;
        for(const auto &x : arg(a, "levels")) lv.push_back(reg::to_float(x, "level"));
        return planner::position_size(lv, oarg(a, "stop"), settings);
    }
    if(fn == "planner.split") {
        J out = J::array();
        for(long long x : planner::split(iarg(a, "total", 0), iarg(a, "parts", 1))) out.push_back(x);
        return out;
    }
    if(fn == "planner.invalid_plan") return planner::invalid_plan(arg(a, "levels"), intents_arg(a, "intents"));
    if(fn == "planner.entry_intents")
        return intents_json(planner::entry_intents(row, sarg(a, "mode"), settings, sarg(a, "day"), sarg(a, "session", "CORE")));
    if(fn == "planner.exit_intents")
        return intents_json(planner::exit_intents(sarg(a, "ticker"), iarg(a, "shares", 0), row, sarg(a, "mode"),
                                                  sarg(a, "day"), iarg(a, "version", 1), oarg(a, "stop_price"),
                                                  oarg(a, "target_override"), darg(a, "first_frac", 1.0 / 3.0)));
    if(fn == "planner.ext_exit_intents")
        return intents_json(planner::ext_exit_intents(sarg(a, "ticker"), iarg(a, "shares", 0), row, sarg(a, "mode"),
                                                      sarg(a, "day"), iarg(a, "version", 1), oarg(a, "target_override"),
                                                      darg(a, "first_frac", 1.0 / 3.0)));
    if(fn == "planner.stop_out_intent")
        return planner::stop_out_intent(sarg(a, "ticker"), iarg(a, "shares", 0), darg(a, "last", 0),
                                        darg(a, "slippage_pct", 0), sarg(a, "day"), iarg(a, "version", 1)).record();
    if(fn == "planner.flatten_intent")
        return planner::flatten_intent(sarg(a, "ticker"), iarg(a, "shares", 0), sarg(a, "day"), iarg(a, "version", 1),
                                       oarg(a, "last"), oarg(a, "slippage_pct"), oarg(a, "limit")).record();
    if(fn == "planner.to_webull") return planner::to_webull(planner::OrderIntent::from_record(arg(a, "intent")));
    // plan_rules
    Frame bars = Frame::from_json(arg(a, "bars"));
    std::string now = sarg(a, "now");
    if(fn == "plan_rules.vwap") { J o = J::array(); for(double x : plan_rules::vwap(bars)) o.push_back(x); return o; }
    if(fn == "plan_rules.rsi") {
        Col c; for(const auto &x : arg(a, "close")) c.push_back(reg::to_float(x, "close"));
        J o = J::array(); for(double x : plan_rules::rsi(c)) o.push_back(x); return o;
    }
    if(fn == "plan_rules.uptrend") return plan_rules::uptrend(bars);
    if(fn == "plan_rules.entry_gate_reason") return plan_rules::entry_gate_reason(bars, now, oarg_nan(a, "last"), settings);
    if(fn == "plan_rules.buyer_pressure")
        return plan_rules::buyer_pressure(bars, iarg(a, "n", 6), iarg(a, "fade_votes", 2), darg(a, "volume_dry", 0.6),
                                          darg(a, "close_range", 0.4));
    if(fn == "plan_rules.pressure_exit")
        return plan_rules::pressure_exit(darg(a, "avg_cost", 0), oarg(a, "last"), oarg(a, "high"), bars, settings);
    if(fn == "plan_rules.ratchet_stop") return opt_json(plan_rules::ratchet_stop(darg(a, "avg_cost", 0), oarg(a, "high"), settings));
    if(fn == "plan_rules.position_cap") return opt_json(plan_rules::position_cap(settings, oarg(a, "capital")));
    if(fn == "plan_rules.runner_dollars")
        return plan_rules::runner_dollars(darg(a, "runner_position_dollars", 0), darg(a, "cut", 0), oarg(a, "cap"));
    if(fn == "plan_rules.round_lot") return plan_rules::round_lot(iarg(a, "shares", 0), iarg(a, "lot", 0));
    if(fn == "plan_rules.in_blackout") return plan_rules::in_blackout(arg(a, "start"), arg(a, "end"), now);
    if(fn == "plan_rules.has_news") return plan_rules::has_news(row);
    if(fn == "plan_rules.session_reason")
        return plan_rules::session_reason(row, sarg(a, "phase"), now, settings, iarg(a, "traded", 0));
    if(fn == "plan_rules.momentum_fade")
        return plan_rules::momentum_fade(bars, darg(a, "min_move_pct", 15.0), iarg(a, "decline_bars", 3));
    if(fn == "plan_rules.extended_wait")
        return plan_rules::extended_wait(bars, darg(a, "last", 0), darg(a, "max_ext_pct", 12.0), darg(a, "near_pct", 1.0));
    // conditions
    if(fn == "conditions.market_factor") return conditions::market_factor(sarg(a, "trend"), settings);
    if(fn == "conditions.score_factor") return conditions::score_factor(oarg(a, "score"), settings);
    if(fn == "conditions.position_slots") {
        auto sl = conditions::position_slots(settings, sarg(a, "trend"), oarg(a, "score"), sarg(a, "score_source"),
                                             iarg(a, "open_now", 0), oarg(a, "spendable"));
        J r = sl.record();
        r["why"] = sl.why();
        return r;
    }
    // pre_buy
    pre_buy::Limits lim = pre_buy::Limits::from_settings(settings.is_object() ? settings : J::object());
    if(fn == "pre_buy.spike_fade") return pre_buy::spike_fade(bars, oarg(a, "last"), lim);
    if(fn == "pre_buy.no_catalyst_reason")
        return pre_buy::no_catalyst_reason(arg(a, "info"), oarg(a, "price"), bars, oarg(a, "turnover_pct"), arg(a, "grid"), lim);
    if(fn == "pre_buy.profile_type") return pre_buy::profile_type(sarg(a, "entry_type"));
    if(fn == "pre_buy.components") {
        const J &hb = arg(a, "htf_block");
        return pre_buy::components(arg(a, "m"), row, arg(a, "info"), oarg(a, "price"),
                                   arg(a, "bars").is_null() ? nullptr : &bars, oarg(a, "turnover"),
                                   hb.is_null() ? -1 : (py_truthy(hb) ? 1 : 0), lim);
    }
    if(fn == "pre_buy.switch_context")
        return pre_buy::switch_context(arg(a, "m"), oarg(a, "price"), oarg(a, "turnover"), arg(a, "info"), row, lim);
    if(fn == "pre_buy.score") {
        auto sc = pre_buy::score(arg(a, "comps"), arg(a, "profile"), arg(a, "ctx"));
        J parts = J::array();
        for(const auto &p : sc.parts) parts.push_back(J::array({p.first, p.second}));
        return J::array({sc.total, sc.veto, parts});
    }
    if(fn == "pre_buy.score_reason") return pre_buy::score_reason(arg(a, "comps"), arg(a, "profile"), arg(a, "ctx"));
    if(fn == "pre_buy.shadow") return pre_buy::shadow(arg(a, "m"), oarg(a, "price"), oarg(a, "turnover"), lim);
    if(fn == "pre_buy.fuel_shadow") {
        const J &f = arg(a, "full");
        return pre_buy::fuel_shadow(bars, now, f.is_null() ? -1 : (py_truthy(f) ? 1 : 0), oarg(a, "max_stale_min"));
    }
    // entry_discipline
    if(fn == "entry_discipline.mode") return entry_discipline::mode(settings);
    if(fn == "entry_discipline.evaluate")
        return entry_discipline::evaluate(row, sarg(a, "phase"), arg(a, "price"), bars, now, settings);
    if(fn == "entry_discipline.refusal") return entry_discipline::refusal(arg(a, "verdicts"));
    if(fn == "entry_discipline.tags") { J o = J::array(); for(auto &t : entry_discipline::tags(arg(a, "verdict"))) o.push_back(t); return o; }
    // ledger + risk
    if(fn.rfind("ledger.", 0) == 0 || fn.rfind("risk.", 0) == 0) {
        ledger::DayState st = ledger::fold(arg(a, "records"));
        const J &prices = arg(a, "prices");
        if(fn == "ledger.fold") {
            J o = st.state_json();
            J held = J::array();
            for(auto &p : st.held()) held.push_back(p.first);
            o["held"] = held;
            o["working_buy_cost"] = st.working_buy_cost();
            o["bought_cost"] = st.bought_cost();
            o["exposure"] = st.exposure(prices);
            o["sold_proceeds"] = st.sold_proceeds();
            o["day_pnl"] = st.day_pnl(prices);
            o["entries"] = st.entries();
            J tt = J::array();
            for(const auto &t : st.tickers_traded()) tt.push_back(t);
            o["tickers_traded"] = tt;
            o["open_orders"] = (long long)st.open_orders().size();
            return o;
        }
        if(fn == "risk.spendable_cash") return risk::spendable_cash(st, oarg(a, "settled_cash"));
        // the similar-setups boost (planner::boost_intents) with the trader's re-run of risk::check_entry on the boosted
        // size (the ledger records / prices / settled_cash as risk.check_entry; personal 12/10 decision 3, C++ only)
        if(fn == "risk.boost_intents") {
            Opt cash = oarg(a, "settled_cash");
            auto fits = [&](const std::vector<planner::OrderIntent> &v) {
                return risk::check_entry(v, row, st, settings, cash, prices, nullptr, py_truthy(arg(a, "reentry"))).empty();
            };
            return intents_json(planner::boost_intents(intents_arg(a, "intents"), darg(a, "factor", 1.5), settings, oarg(a, "stop"),
                                                       darg(a, "gap_pct", 0), fits));
        }
        // an AI core's live entry against the owner's limit file (lim) with the core's settings (settings); review 12/10 M1
        if(fn == "risk.ai_limit_reasons") {
            J o = J::array();
            for(auto &r : risk::ai_limit_reasons(intents_arg(a, "intents"), row, st, arg(a, "limits"), settings, oarg(a, "settled_cash"), prices))
                o.push_back(r);
            return o;
        }
        // 12/11 D2: an AI core's live entry with no (or a bad) hard limits file: refused, no clamp
        if(fn == "risk.ai_live_entry_refusal")
            return J(risk::ai_live_entry_refusal(py_str(arg(a, "mode")), py_truthy(arg(a, "ai")), py_str(arg(a, "core")),
                                                 py_str(arg(a, "hard_path")), py_str(arg(a, "hard_state"))));
        if(fn == "risk.check_entry") {
            std::set<std::string> book;
            const J &bk = arg(a, "book");
            if(bk.is_array()) for(const auto &x : bk) book.insert(py_str(x));
            J o = J::array();
            for(auto &r : risk::check_entry(intents_arg(a, "intents"), row, st, settings, oarg(a, "settled_cash"), prices,
                                            bk.is_array() ? &book : nullptr, py_truthy(arg(a, "reentry"))))
                o.push_back(r);
            return o;
        }
        if(fn == "risk.auto_trip") {
            std::set<std::string> ex;
            const J &e = arg(a, "exclude");
            if(e.is_array()) for(const auto &x : e) ex.insert(py_str(x));
            auto r = risk::auto_trip(st, settings, prices, arg(a, "positions"), ex);
            return J::array({r.first, r.second});
        }
        if(fn == "risk.reject_storm") return risk::reject_storm(st, now, settings);
        if(fn == "risk.locked_out") return risk::locked_out(st, sarg(a, "ticker"), sarg(a, "session"));
    }
    if(fn == "risk.in_window") return risk::in_window(now, sarg(a, "start"), sarg(a, "end"));
    if(fn == "risk.session_of") { std::string r = risk::session_of(now, (int)iarg(a, "close", 960)); return r.empty() ? J() : J(r); }
    if(fn == "risk.entry_window") {
        auto w = risk::entry_window(settings, sarg(a, "phase"));
        return w.empty() ? J() : J::array({w[0], w[1]});
    }
    if(fn == "risk.bridge_open") return risk::bridge_open(settings, sarg(a, "phase"), now);
    if(fn == "risk.end_times") { auto w = risk::end_times(settings); return J::array({w[0], w[1]}); }
    if(fn == "risk.next_premarket") return risk::next_premarket(now);
    if(fn == "risk.band_pct") return risk::band_pct(settings, py_truthy(arg(a, "extended")));
    if(fn == "risk.check_order")
        return risk::check_order(planner::OrderIntent::from_record(arg(a, "intent")), oarg(a, "last"), oarg(a, "avg_cost"),
                                 darg(a, "band", 0));
    if(fn == "risk.safe_target")
        return risk::safe_target(darg(a, "price", 0), oarg(a, "last"), oarg(a, "avg_cost"), darg(a, "band", 0));
    // agbrf
    if(fn.rfind("agbrf.", 0) == 0) {
        auto day = [&](const char *k) { return agbrf::day_of(sarg(a, k)); };
        if(fn == "agbrf.trading_days") {
            J o = J::array();
            for(long long d : agbrf::trading_days(day("start"), day("end"))) o.push_back(agbrf::iso_of(d));
            return o;
        }
        if(fn == "agbrf.period_bounds") {
            auto pb = agbrf::period_bounds(day("day"), sarg(a, "period"));
            return J::array({agbrf::iso_of(pb.first), agbrf::iso_of(pb.second)});
        }
        if(fn == "agbrf.next_trading_day") return agbrf::iso_of(agbrf::next_trading_day(day("day")));
        if(fn == "agbrf.edge") return agbrf::edge(settings);
        if(fn == "agbrf.adjusted_goal") return agbrf::adjusted_goal(settings, darg(a, "capital", 0));
        if(fn == "agbrf.carry_out") return agbrf::carry_out(settings, darg(a, "pnl", 0), darg(a, "target", 0));
        if(fn == "agbrf.risk_cap") return agbrf::risk_cap(settings, darg(a, "capital", 0));
        if(fn == "agbrf.risk_for") {
            auto r = agbrf::risk_for(settings, darg(a, "need", 0), iarg(a, "entries_left", 0), darg(a, "capital", 0));
            return J::array({r.first, r.second});
        }
        if(fn == "agbrf.losses_to_floor") return agbrf::losses_to_floor(settings, darg(a, "capital", 0));
        if(fn == "agbrf.ledger_day_pnls") {
            J o = J::array();
            for(auto &kv : agbrf::ledger_day_pnls(sarg(a, "dir"), day("before"))) o.push_back(J::array({agbrf::iso_of(kv.first), kv.second}));
            return o;
        }
        agbrf::DayPnls pnls;
        if(arg(a, "pnls").is_array())
            for(const auto &x : arg(a, "pnls")) pnls[agbrf::day_of(py_str(x[0]))] = reg::to_float(x[1], "pnl");
        if(fn == "agbrf.fold") return agbrf::fold(pnls, day("today"), settings).record();
        agbrf::History h = agbrf::fold(pnls, day("today"), settings);
        if(fn == "agbrf.plan") {
            auto g = agbrf::plan(settings, day("today"), h, darg(a, "today_pnl", 0), iarg(a, "entries_today", 0),
                                 sarg(a, "session"), iarg(a, "session_entries", 0));
            J r = g.record();
            r["summary"] = g.summary();
            return r;
        }
        if(fn == "agbrf.projection") {
            J p = agbrf::projection(settings, day("today"), h, iarg(a, "steps", 7));
            J r = p;
            r["text"] = agbrf::format_projection(p);
            return r;
        }
    }
    // news book + news stops
    if(fn == "news_book.enabled") return news_book::enabled(settings);
    if(fn == "news_book.is_play") return news_book::is_play(row);
    if(fn == "news_book.limits") return news_book::limits(settings);
    if(fn == "news_book.tickers") { J o = J::array(); for(auto &t : news_book::tickers(arg(a, "records"))) o.push_back(t); return o; }
    if(fn == "news_book.pnl" || fn == "news_book.floor_breached") {
        ledger::DayState st = ledger::fold(arg(a, "records"));
        if(fn == "news_book.floor_breached") return news_book::floor_breached(st, arg(a, "prices"), settings);
        std::set<std::string> book;
        for(const auto &x : arg(a, "book")) book.insert(py_str(x));
        return news_book::pnl(st, arg(a, "prices"), book, py_truthy(arg(a, "inside")));
    }
    if(fn == "news_stop.atr") return opt_json(news_stop::atr(bars, (size_t)iarg(a, "n", 14)));
    if(fn == "news_stop.vwap") return opt_json(news_stop::vwap(bars));
    if(fn == "news_stop.closed") {
        Frame f = news_stop::closed(bars, now);
        J o = J::array();
        for(size_t i = 0; i < f.size(); i++) o.push_back(f.t[i]);
        return o;
    }
    if(fn == "news_stop.pre_news_base") return opt_json(news_stop::pre_news_base(bars, sarg(a, "published"), darg(a, "hours", 1.0)));
    if(fn == "news_stop.start_stop")
        return news_stop::start_stop(darg(a, "avg_cost", 0), oarg(a, "a"), oarg(a, "base"), settings);
    if(fn == "news_stop.ratchet")
        return news_stop::ratchet(darg(a, "stop", 0), darg(a, "avg_cost", 0), oarg(a, "high"), oarg(a, "a"), oarg(a, "v"), settings);
    if(fn == "news_stop.halted") return news_stop::halted(bars, now, py_truthy(arg(a, "halt_open")), darg(a, "gap_min", 10));
    if(fn == "news_stop.triggered") return news_stop::triggered(bars, darg(a, "stop", 0));
    // flatten price
    if(fn == "flatten_price.regular_close") return opt_json(flatten_price::regular_close(bars, now));
    if(fn == "flatten_price.assess" || fn == "flatten_price.ladder") {
        Frame m1 = Frame::from_json(arg(a, "bars1m"));
        auto fp = flatten_price::assess(sarg(a, "ticker"), now, settings, arg(a, "quote"),
                                        arg(a, "bars").is_null() ? nullptr : &bars, oarg(a, "dry_price"), oarg(a, "avg_cost"),
                                        oarg(a, "epoch_now"), oarg(a, "prior_close"), arg(a, "sip"),
                                        arg(a, "bars1m").is_null() ? nullptr : &m1);
        if(fn == "flatten_price.assess") return fp.record();
        J o = J::array();
        for(long long k = 0; k < 6; k++) {
            auto lp = flatten_price::ladder_price(fp, k, settings);
            o.push_back(J::array({opt_json(lp.first), lp.second}));
        }
        return o;
    }
    // order guard + tradable
    if(fn == "order_guard.caps") { auto c = order_guard::caps(settings, sarg(a, "mode")); return J::array({c.first, c.second}); }
    if(fn == "order_guard.position_cap") return order_guard::position_cap(settings, sarg(a, "mode"));
    if(fn == "order_guard.entry_buys_refusal")
        return order_guard::entry_buys_refusal(settings, sarg(a, "ticker"), iarg(a, "n", 1), arg(a, "ledger_open"));
    if(fn == "order_guard.check_buys") {
        std::vector<std::string> w;
        for(const auto &x : arg(a, "broker_working")) w.push_back(py_str(x));
        auto r = order_guard::check_buys(settings, sarg(a, "mode"), arg(a, "buys"), arg(a, "ledger_open"), arg(a, "held"), w,
                                         !arg(a, "per_ticker").is_boolean() || arg(a, "per_ticker").get<bool>(),
                                         sarg(a, "positions_error"));
        return J::array({r.first, r.second});
    }
    if(fn == "order_guard.admit") {
        double t = darg(a, "epoch", 0);
        order_guard::OrderRate rate(sarg(a, "folder"), settings, sarg(a, "mode"), [t] { return t; });
        J r = J::array();
        r.push_back(rate.admit(sarg(a, "kind"), iarg(a, "n", 1), py_truthy(arg(a, "reducing"))));
        r.push_back(rate.counts());
        return r;
    }
    if(fn == "tradable.classify") return tradable::classify(sarg(a, "status"));
    if(fn == "tradable.strict") return tradable::strict(sarg(a, "mode"));
    if(fn == "tradable.load") {
        J st, tr;
        tradable::load(sarg(a, "dir"), sarg(a, "day"), st, tr);
        return J::array({st, tr});
    }
    // low bounce, candles, overrides
    if(fn == "low_bounce.session5") { Frame f = low_bounce::session5(bars, now); J o = J::array(); for(auto &t : f.t) o.push_back(t); return o; }
    if(fn == "low_bounce.trigger") return low_bounce::trigger(low_bounce::session5(bars, now));
    if(fn == "low_bounce.rth_vwap") return opt_json(low_bounce::rth_vwap(low_bounce::session5(bars, now)));
    if(fn == "low_bounce.levels") return low_bounce::levels(darg(a, "last", 0), settings, oarg(a, "vwap"));
    if(fn == "candles.book_ref") return candles::book_ref(arg(a, "item"));
    if(fn == "candles.trigger") return opt_json(candles::trigger(arg(a, "item")));
    if(fn == "candles.pick") return candles::pick(arg(a, "items"), oarg(a, "last"), settings);
    if(fn == "candles.levels") return candles::levels(arg(a, "item"), darg(a, "last", 0), settings);
    if(fn == "candles.row")
        return candles::row(arg(a, "base"), sarg(a, "ticker"), arg(a, "item"), darg(a, "last", 0), settings, sarg(a, "day"), arg(a, "phase"));
    if(fn == "candles.in_range") return opt_json(candles::in_range(row, settings));
    if(fn == "candles.shares") return candles::shares(row, settings);
    if(fn == "candles.gainers") return candles::gainers(sarg(a, "dir"));
    if(fn == "overrides.load") return overrides::load(sarg(a, "mode_dir"), now);
    if(fn == "overrides.set")
        return overrides::set_override(sarg(a, "data_dir"), sarg(a, "mode_dir"), sarg(a, "ticker"), sarg(a, "action"),
                                       darg(a, "minutes", 0), sarg(a, "reason"), sarg(a, "actor", "personal"), now);
    if(fn == "overrides.clear")
        return overrides::clear(sarg(a, "data_dir"), sarg(a, "mode_dir"), sarg(a, "ticker"), sarg(a, "actor", "personal"), now);
    // runner
    if(fn.rfind("runner.", 0) == 0) {
        std::string phase = sarg(a, "phase");
        Frame full = Frame::from_json(arg(a, "full"));
        if(fn == "runner.session_gain") return opt_json(runner::session_gain(bars, now, phase));
        if(fn == "runner.volume_ok") return runner::volume_ok(bars, phase, row, settings);
        auto pair = [](const std::pair<J, std::string> &p) { return J::array({p.first, p.second}); };
        if(fn == "runner.pullback") return pair(runner::pullback(bars, full, settings));
        if(fn == "runner.hod_break") return pair(runner::hod_break(bars, settings));
        if(fn == "runner.vwap_hold") return pair(runner::vwap_hold(bars, settings));
        if(fn == "runner.session_vwap") return opt_json(runner::session_vwap(bars));
        if(fn == "runner.pullback_break") return pair(runner::pullback_break(bars));
        if(fn == "runner.first_pullback") return pair(runner::first_pullback(bars, darg(a, "ref", 0), settings));
        if(fn == "runner.first_pullback_levels") return pair(runner::first_pullback_levels(arg(a, "read"), settings));
        if(fn == "runner.first_pullback_mode") return runner::first_pullback_mode(settings);
        if(fn == "runner.failed_breakout") return pair(runner::failed_breakout(bars));
        if(fn == "runner.trap_short_levels") return runner::trap_short_levels(arg(a, "read"), settings);
        if(fn == "runner.confirm_levels") return runner::confirm_levels(arg(a, "read"), row, settings);
        if(fn == "runner.levels") return runner::levels(arg(a, "read"), settings);
        if(fn == "runner.hod_levels") return runner::hod_levels(arg(a, "read"), settings);
        if(fn == "runner.vwap_levels") return runner::vwap_levels(arg(a, "read"), settings);
        if(fn == "runner.upside_pct") return opt_json(runner::upside_pct(row));
        if(fn == "runner.strength") return runner::strength(row, settings, phase);
        if(fn == "runner.min_gain") return runner::min_gain(settings, phase);
        if(fn == "runner.ladder_shares") { auto r = runner::ladder_shares(row, settings, phase, oarg(a, "capital")); return J::array({r.first, r.second}); }
        if(fn == "runner.candidates") return runner::candidates(arg(a, "movers"), arg(a, "session_rows"));
        if(fn == "runner.plan_rows") {
            std::map<std::string, Frame> m;
            const J &bf = arg(a, "bars_for");
            if(bf.is_object()) for(auto it = bf.begin(); it != bf.end(); ++it) m[it.key()] = Frame::from_json(*it);
            auto r = runner::plan_rows(arg(a, "cands"), m, now, phase, settings, sarg(a, "day"));
            return J::array({r.first, r.second});
        }
    }
    // explosive
    if(fn.rfind("explosive.", 0) == 0) {
        Frame daily = Frame::from_json(arg(a, "daily"));
        if(fn == "explosive.prev_close") return opt_json(explosive::prev_close(bars, now));
        if(fn == "explosive.today") {
            auto d = explosive::today(bars, now);
            J o = J::array();
            for(size_t i = 0; i < d.size(); i++)
                o.push_back(J::array({d.f.t[i], d.ema9[i], d.vwap[i], d.hod[i], d.cumvol[i], d.cumdollar[i]}));
            return o;
        }
        if(fn == "explosive.daily_close") return opt_json(explosive::daily_close(daily, sarg(a, "day")));
        if(fn == "explosive.avg_daily_volume") return opt_json(explosive::avg_daily_volume(daily, sarg(a, "day"), (size_t)iarg(a, "n", 20)));
        if(fn == "explosive.features") return explosive::features(bars, now, oarg(a, "adv"), oarg(a, "ref_close"));
        if(fn == "explosive.misses")
            return explosive::misses(arg(a, "f"), settings, sarg(a, "phase"), py_truthy(arg(a, "etf")), py_truthy(arg(a, "news")));
        if(fn == "explosive.gain_pct") return opt_json(explosive::gain_pct(bars, now, row, oarg(a, "ref_close")));
        if(fn == "explosive.entry_price") return explosive::entry_price(darg(a, "last", 0), settings);
        if(fn == "explosive.stop_level") return explosive::stop_level(arg(a, "f"), darg(a, "entry", 0), settings);
        if(fn == "explosive.cap_level") return explosive::cap_level(darg(a, "entry", 0), settings);
        if(fn == "explosive.trail_due") return explosive::trail_due(bars, now, sarg(a, "since"), iarg(a, "n", 2));
        if(fn == "explosive.first_qty") return explosive::first_qty(iarg(a, "shares", 0), darg(a, "frac", 0));
        if(fn == "explosive.premium_names") { J o = J::array(); for(auto &t : explosive::premium_names(sarg(a, "dir"))) o.push_back(t); return o; }
        if(fn == "explosive.slot_mark") return explosive::slot_mark(row, sarg(a, "column"));
        if(fn == "explosive.premium_row") return explosive::premium_row(row);
        if(fn == "explosive.screen_origin") return explosive::screen_origin(row);
        if(fn == "explosive.exempt_slot") return explosive::exempt_slot(row, arg(a, "exempt"));
        if(fn == "explosive.vwap_guard") { auto r = explosive::vwap_guard(bars, now, settings); return J::array({r.first, r.second}); }
    }
    // news slots + market days
    if(fn == "market_days.holidays") {
        J o = J::array();
        for(long long d : market_days::holidays((int)iarg(a, "year", 2026))) o.push_back(civil_date(d));
        return o;
    }
    if(fn == "market_days.is_trading_day") return market_days::is_trading_day(agbrf::day_of(sarg(a, "day")));
    if(fn == "news_slots.is_halt_notice") return news_slots::is_halt_notice(arg(a, "title"));
    if(fn == "news_slots.news_confirmed") return news_slots::news_confirmed(row);
    if(fn == "news_slots.float_of") return opt_json(news_slots::float_of(row));
    if(fn == "news_slots.precheck") return news_slots::precheck(row, oarg(a, "price"), settings);
    if(fn == "news_slots.volume_ratio" || fn == "news_slots.qualifies") {
        auto b = news_slots::bars_from_json(arg(a, "vbars"));
        double t = entry_discipline::naive_et(now);
        if(fn == "news_slots.volume_ratio") {
            auto r = news_slots::volume_ratio(b, t, iarg(a, "window_min", 5), iarg(a, "days", 20));
            return J::array({std::get<0>(r), std::get<1>(r), std::get<2>(r)});
        }
        auto q = news_slots::qualifies(row, oarg(a, "price"), settings, b, t, sarg(a, "source"));
        return J::array({q.first, q.second});
    }
    // brokers: run a sequence of calls on one broker, each answer (or its error) in order
    if(fn == "broker.dryrun" || fn == "broker.bridge") {
        std::unique_ptr<broker::Broker> b;
        broker::DryRunBroker *dry = nullptr;
        if(fn == "broker.dryrun") {
            dry = new broker::DryRunBroker(darg(a, "cash", 10000), sarg(a, "state_file"));
            b.reset(dry);
        } else {
            std::vector<std::string> argv;
            for(const auto &x : arg(a, "argv")) argv.push_back(py_str(x));
            b.reset(new broker::BridgeBroker(argv, sarg(a, "pythonpath"), darg(a, "timeout", 60)));
        }
        J out = J::array();
        for(const auto &op : arg(a, "ops")) {
            std::string c = py_str(op[0]);
            const J &x = op.size() > 1 ? op[1] : J::object();
            try {
                J r;
                if(c == "update_prices") {
                    if(dry) { dry->update_prices(get(x, "prices"), sarg(x, "now")); r = nullptr; }
                    else r = b->call("update_prices", x);
                }
                else if(c == "account_id") r = b->account_id();
                else if(c == "settled_cash") r = b->settled_cash();
                else if(c == "cash_balances") r = b->cash_balances();
                else if(c == "positions") r = b->positions();
                else if(c == "preview") r = b->preview(get(x, "orders"), get(x, "combo_id"));
                else if(c == "place") r = b->place(get(x, "orders"), get(x, "combo_id"));
                else if(c == "replace") r = b->replace(sarg(x, "client_order_id"), get(x, "quantity"), get(x, "limit_price"), get(x, "stop_price"));
                else if(c == "cancel") r = b->cancel(sarg(x, "client_order_id"));
                else if(c == "order") r = b->order(sarg(x, "client_order_id"));
                else r = b->call(c, x);
                out.push_back({{"ok", true}, {"result", r}});
            } catch(const broker::BrokerError &e) {
                out.push_back({{"ok", false}, {"error", e.what()}, {"status", e.status}, {"code", e.code}, {"class", e.error_class()}});
            } catch(const std::exception &e) {
                out.push_back({{"ok", false}, {"error", e.what()}, {"status", nullptr}, {"code", ""}, {"class", "python"}});
            }
        }
        return out;
    }
    // the news gate: one gate (one moment, one cache) answering a sequence of calls
    if(fn == "news_gate.run") {
        const J &env = arg(a, "env");
        for(const char *k : {"OSA_CORE_MAIN_DATA", "OSA_NEWS_GATE_TABLE"}) {
            const J &v = get(env, k);
            if(v.is_string()) setenv(k, v.get<std::string>().c_str(), 1); else unsetenv(k);
        }
        news_gate::NewsGate g(sarg(a, "data_dir"), settings, news_gate::parse_now_us(sarg(a, "now")));
        J out = J::array();
        for(const auto &c : arg(a, "calls")) {
            std::string f = sarg(c, "fn");
            J r;
            try {
                if(f == "fresh") r = g.fresh(get(c, "ticker"));
                else if(f == "qualifying") r = g.qualifying(get(c, "ticker"), sarg(c, "side", "long"));
                else if(f == "reason") {
                    const J &no = get(c, "news_only");
                    r = g.reason(get(c, "ticker"), sarg(c, "side"), get(c, "phase"), no.is_null() ? true : py_truthy(no));
                } else if(f == "since") r = J::array({g.since(), g.now()});
                else throw RuleError("unknown news gate call " + f);
                out.push_back({{"ok", true}, {"result", r}, {"source", g.source}});
            } catch(const std::exception &e) {
                out.push_back({{"ok", false}, {"error", e.what()}, {"source", g.source}});
            }
        }
        return out;
    }
    // the short trader: a sequence of cycles / flattens (each a new ShortTrader at its own time, as cron runs them)
    // on one bridged broker; each answer (or the error) in order
    if(fn == "short_trader.run") {
        const J &br = arg(a, "bridge");
        std::vector<std::string> argv;
        for(const auto &x : get(br, "argv")) argv.push_back(py_str(x));
        broker::BridgeBroker b(argv, sarg(br, "pythonpath"), darg(br, "timeout", 60));
        const J &kj = arg(a, "kill");
        std::vector<std::string> also;
        for(const auto &x : get(kj, "also")) also.push_back(py_str(x));
        kill::KillSwitch ks(sarg(kj, "path"), also, sarg(kj, "off"), std::map<std::string, std::string>{});
        J out = J::array();
        for(const auto &op : arg(a, "ops")) {
            std::string kind = sarg(op, "op");
            std::string now = sarg(op, "now");
            try {
                if(kind == "update_prices") {
                    b.call("update_prices", J{{"prices", get(op, "prices")}, {"now", get(op, "now")}});
                    out.push_back({{"ok", true}, {"result", nullptr}});
                    continue;
                }
                J bars = get(op, "bars");
                auto bars_last = [bars](const std::string &t) -> J {
                    if(!bars.is_object() || !bars.contains(t)) return J();
                    const J &v = bars.at(t);
                    if(v.is_string() && v.get<std::string>() == "nan") return J(std::numeric_limits<double>::quiet_NaN());
                    return v.is_number() ? v : J();
                };
                short_trader::ShortTrader st(sarg(a, "mode"), settings, sarg(a, "data_dir"), sarg(a, "mode_dir"), b,
                                             [now]() { return now; }, &ks, bars_last, get(op, "extra_rows"));
                J r;
                if(kind == "cycle") r = st.cycle();
                else if(kind == "flatten") r = st.flatten(sarg(op, "reason", "end of day"));
                else if(kind == "gate") r = st.gate();
                else throw RuleError("unknown short op " + kind);
                out.push_back({{"ok", true}, {"result", r}});
            } catch(const std::exception &e) {
                out.push_back({{"ok", false}, {"error", e.what()}});
            }
        }
        return out;
    }
    // the overnight carry and the overnight session hours
    if(fn == "carry.snapshot") {
        J snap = carry::snapshot(ledger::fold(arg(a, "records")), arg(a, "positions"), arg(a, "refs"));
        return J::array({snap, carry::describe(snap)});
    }
    if(fn == "carry.write") {
        carry::write(sarg(a, "mode_dir"), sarg(a, "day"), sarg(a, "mode"), sarg(a, "stage"), arg(a, "snap"), sarg(a, "when"));
        return nullptr;
    }
    if(fn == "carry.read") return carry::read(sarg(a, "mode_dir"), sarg(a, "day"));
    if(fn == "carry.previous_day") { std::string d = carry::previous_day(sarg(a, "mode_dir"), sarg(a, "day")); return d.empty() ? J() : J(d); }
    if(fn == "carry.old_prefixes") { J o = J::array(); for(auto &x : carry::old_prefixes(arg(a, "records"))) o.push_back(x); return o; }
    if(fn == "night_hours.evening_of") return night_hours::evening_of(sarg(a, "now"));
    if(fn == "night_hours.in_night" || fn == "night_hours.night_ok") {
        std::vector<std::string> h;
        for(const auto &x : arg(a, "holidays")) h.push_back(py_str(x));
        return fn == "night_hours.in_night" ? night_hours::in_night(sarg(a, "now"), h) : night_hours::night_ok(sarg(a, "evening"), h);
    }
    if(fn == "night_hours.holidays_from") { J o = J::array(); for(auto &x : night_hours::holidays_from(sarg(a, "var_dir"))) o.push_back(x); return o; }
    if(fn == "night_hours.something_open") return night_hours::something_open(sarg(a, "mode_dir"), sarg(a, "now"));
    // Python's read_text + json.loads (the text as hex bytes): the value, or the error Python raises
    if(fn == "pyjson.loads") {
        std::string hex = sarg(a, "hex"), bytes;
        for(size_t i = 0; i + 1 < hex.size(); i += 2) bytes += char(std::stoi(hex.substr(i, 2), nullptr, 16));
        try { return J{{"value", pyjson::loads(bytes)}, {"nan", false}}; }
        catch(const pyjson::PyError &e) { return J{{"error", e.what()}, {"kind", e.kind}}; }
    }
    // human controls and commands
    if(fn == "human.load" || fn == "human.from_summary" || fn == "human.load_into") {
        human::HumanControls h;
        if(fn == "human.load") h = human::HumanControls::load(sarg(a, "mode_dir"), sarg(a, "day"));
        else if(fn == "human.from_summary") h = human::HumanControls::from_summary(arg(a, "summary"), sarg(a, "day"), sarg(a, "source"));
        else {
            std::string now = sarg(a, "now");
            ledger::Writer led(sarg(a, "ledger"), [now]() { return now; });
            h = human::load_into(led, sarg(a, "mode_dir"), sarg(a, "day"));
        }
        J paused = J::object(), per = J::object();
        for(const char *ph : {"", "pre", "regular", "post"}) paused[ph] = h.paused(ph);
        for(const auto &t : arg(a, "tickers")) {
            std::string tk = py_str(t);
            per[tk] = J{{"blocked", h.blocked(tk)}, {"size", h.size(tk)}, {"buy_price", opt_json(h.buy_price(tk, num(get(a, "price"))))}};
        }
        return J{{"summary", h.summary()}, {"source", h.source}, {"day", h.day}, {"active", h.active()}, {"paused", paused}, {"tickers", per}};
    }
    if(fn == "human.pending") {
        std::set<std::string> done;
        for(const auto &x : arg(a, "done")) done.insert(py_str(x));
        J out = J::array();
        for(const auto &c : human::pending_commands(sarg(a, "mode_dir"), done)) {
            J r = c.record();
            r["expired"] = c.expired(sarg(a, "now"), false);
            r["expired_started"] = c.expired(sarg(a, "now"), true);
            r["file"] = std::filesystem::path(c.path).filename().string();
            out.push_back(r);
            if(py_truthy(get(a, "archive"))) human::archive(c);
        }
        return out;
    }
    if(fn == "human.expired") {
        human::Command c;
        c.time = sarg(a, "time");
        return c.expired(sarg(a, "now"), false);
    }
    // the personal core's quota
    if(fn == "personal_quota.linear_schedule") return personal_quota::linear_schedule(iarg(a, "target", 25), sarg(a, "start", "10:00"), sarg(a, "end", "15:30"), (int)iarg(a, "step_min", 30));
    if(fn == "personal_quota.schedule_check") return personal_quota::schedule_check(arg(a, "value"));
    if(fn == "personal_quota.active") {
        std::map<std::string, std::string> env;
        for(auto it = arg(a, "env").begin(); it != arg(a, "env").end(); ++it) env[it.key()] = py_str(it.value());
        return personal_quota::active(settings, sarg(a, "mode"), &env);
    }
    if(fn == "personal_quota.required") return personal_quota::required(settings, sarg(a, "now"));
    if(fn == "personal_quota.cap") { auto c = personal_quota::cap(settings, sarg(a, "session")); return c ? J(*c) : J(); }
    if(fn == "personal_quota.session_entries") return personal_quota::session_entries(arg(a, "records"), ledger::fold(arg(a, "records")), sarg(a, "session"));
    if(fn == "personal_quota.tag") return personal_quota::tag(arg(a, "session"), py_truthy(arg(a, "forced")), sarg(a, "basis"), arg(a, "failed"), arg(a, "news"));
    if(fn == "personal_quota.news_info") return personal_quota::news_info(arg(a, "item"));
    if(fn == "personal_quota.ranked") return personal_quota::ranked(arg(a, "plan"), arg(a, "gainers"));
    if(fn == "personal_quota.forced_row") return personal_quota::forced_row(row, darg(a, "last", 0), settings);
    if(fn == "personal_quota.time_stop_reason")
        return personal_quota::time_stop_reason(settings, oarg(a, "held_min"), oarg(a, "avg_cost"), oarg(a, "buy"), oarg(a, "stop"), oarg_nan(a, "high"));
    if(fn == "personal_quota.scorecard") { J c = personal_quota::scorecard(arg(a, "trips")); return J::array({c, personal_quota::scorecard_text(c)}); }
    // the forecast cone's entry check
    if(fn == "cone_gate.read_doc") return cone_gate::read_doc(sarg(a, "path"));
    if(fn == "cone_gate.decide") {
        cone_gate::ConeDecision d = cone_gate::decide(arg(a, "doc"), sarg(a, "ticker"), row, arg(a, "entry"), settings,
                                                      sarg(a, "now"), sarg(a, "day"), sarg(a, "phase"), oarg(a, "plan_mtime"));
        std::string mode = sarg(a, "mode");
        auto ap = cone_gate::apply(d, intents_arg(a, "intents"), mode);
        return J{{"record", d.record(sarg(a, "ticker"), mode)}, {"apply", J::array({intents_json(ap.first), ap.second})},
                 {"apply_row", cone_gate::apply_row(d, row, arg(a, "entry"), mode)}};
    }
    if(fn == "cone_gate.validate") return cone_gate::validate(settings, sarg(a, "where"));
    // the China timing core (and the China small cap test, the row enrichment and the first spike it uses)
    if(fn == "toxicity.china_small_cap") return toxicity::china_small_cap(row);
    if(fn == "tox_flags.enrich") return tox_flags::enrich(row, arg(a, "finviz"), arg(a, "yahoo"));
    if(fn == "china_timing.call") {
        std::string f = sarg(a, "f");
        Frame m1 = Frame::from_json(arg(a, "m1"));
        if(f == "effective_dollars") return china_timing::effective_dollars(settings);
        if(f == "sizing_note") return china_timing::sizing_note(settings);
        if(f == "daily_cap") return china_timing::daily_cap(settings);
        if(f == "china_of") { auto r = china_timing::china_of(row, arg(a, "fx")); return J::array({r.first, r.second}); }
        if(f == "vwap") return opt_json(china_timing::vwap(m1));
        if(f == "aligned") return opt_json(china_timing::aligned(arg(a, "m")));
        if(f == "entry_reason") return china_timing::entry_reason(arg(a, "m"), oarg_nan(a, "last"), oarg(a, "vw"), settings);
        if(f == "session_room") return china_timing::session_room(sarg(a, "now"), sarg(a, "phase"), settings, arg(a, "ends"));
        if(f == "levels") return china_timing::levels(darg(a, "last", 0), settings);
        if(f == "row") return china_timing::row(arg(a, "base"), sarg(a, "ticker"), darg(a, "last", 0), settings, sarg(a, "day"), arg(a, "phase"), arg(a, "info"));
        if(f == "mental_stop") return china_timing::mental_stop(oarg(a, "avg_cost"), oarg_nan(a, "last"), settings);
        if(f == "reversal") return china_timing::reversal(m1, sarg(a, "since"), arg(a, "items"));
        if(f == "held_minutes") return opt_json(china_timing::held_minutes(arg(a, "fill_time"), sarg(a, "now")));
        if(f == "fresh_headline") return china_timing::fresh_headline(sarg(a, "news_root"), sarg(a, "ticker"), sarg(a, "now"), darg(a, "hours", 24));
        if(f == "spike") { long long k = china_timing::spike(m1, arg(a, "prev_close"), arg(a, "adv")); return k < 0 ? J() : J(m1.t[(size_t)k]); }
        if(f == "spike_kind") return china_timing::spike_kind(py_truthy(arg(a, "fresh")), arg(a, "tox"), settings);
        if(f == "short_row") return china_timing::short_row(sarg(a, "ticker"), m1, sarg(a, "at"), sarg(a, "now"), settings, sarg(a, "why"), arg(a, "info"));
        if(f == "graduation") {
            J g = china_timing::graduation(arg(a, "trips"), iarg(a, "min_trades", 100), darg(a, "min_win_pct", 90), darg(a, "slip", 0));
            return J::array({g, china_timing::graduation_text(g)});
        }
        throw RuleError("unknown china_timing call " + f);
    }
    // manual tickets: a sequence of passes (each a new ManualTrader at its own time) on one bridged broker
    if(fn == "manual.run") {
        const J &br = arg(a, "bridge");
        std::vector<std::string> argv;
        for(const auto &x : get(br, "argv")) argv.push_back(py_str(x));
        broker::BridgeBroker b(argv, sarg(br, "pythonpath"), darg(br, "timeout", 60));
        const J &kj = arg(a, "kill");
        std::vector<std::string> also;
        for(const auto &x : get(kj, "also")) also.push_back(py_str(x));
        kill::KillSwitch ks(sarg(kj, "path"), also, sarg(kj, "off"), std::map<std::string, std::string>{});
        J out = J::array();
        for(const auto &op : arg(a, "ops")) {
            std::string kind = sarg(op, "op"), now = sarg(op, "now");
            try {
                if(kind == "update_prices") {
                    b.call("update_prices", J{{"prices", get(op, "prices")}, {"now", get(op, "now")}});
                    out.push_back({{"ok", true}, {"result", nullptr}});
                    continue;
                }
                if(kind == "files") {               // write ticket / cancel files (the window's part)
                    for(auto it = get(op, "files").begin(); it != get(op, "files").end(); ++it) {
                        std::filesystem::path p = std::filesystem::path(sarg(a, "mode_dir")) / it.key();
                        std::filesystem::create_directories(p.parent_path());
                        std::ofstream f(p, std::ios::binary | std::ios::trunc);
                        f << py_str(it.value());
                    }
                    out.push_back({{"ok", true}, {"result", nullptr}});
                    continue;
                }
                if(kind == "status") {              // manual-status's view (the quotes given)
                    out.push_back({{"ok", true}, {"result", manual_view::status_view(sarg(a, "mode"), settings, sarg(a, "mode_dir"), b, now, &ks,
                                                                                    get(op, "quotes"))}});
                    continue;
                }
                J bars = get(op, "bars");
                auto bars_last = [bars](const std::string &t) -> J {
                    if(!bars.is_object() || !bars.contains(t)) return J();
                    const J &v = bars.at(t);
                    if(v.is_string() && v.get<std::string>() == "nan") return J(std::numeric_limits<double>::quiet_NaN());
                    return v.is_number() ? v : J();
                };
                manual::ManualTrader mt(sarg(a, "mode"), settings, sarg(a, "mode_dir"), b, [now]() { return now; }, &ks, bars_last);
                out.push_back({{"ok", true}, {"result", mt.run()}});
            } catch(const std::exception &e) {
                out.push_back({{"ok", false}, {"error", e.what()}});
            }
        }
        return out;
    }
    if(fn == "manual.helpers") {
        std::string f = sarg(a, "f");
        if(f == "ladder") return manual::ladder(darg(a, "first", 0), darg(a, "step", 0), iarg(a, "count", 1), iarg(a, "total", 0), sarg(a, "side"),
                                                sarg(a, "step_kind", "pct"), sarg(a, "weighting", "even"));
        if(f == "weighted_split") {
            std::vector<long long> w;
            for(const auto &x : arg(a, "weights")) w.push_back(x.get<long long>());
            J o = J::array();
            for(auto q : manual::weighted_split(iarg(a, "total", 0), w)) o.push_back(q);
            return o;
        }
        if(f == "shares_for_dollars") {
            std::vector<double> p;
            for(const auto &x : arg(a, "prices")) p.push_back(py_truthy(x) ? fnum(x, "p") : 0.0);
            return manual::shares_for_dollars(darg(a, "dollars", 0), p);
        }
        if(f == "ticket") {
            manual::Ticket t = manual::Ticket::from_dict(arg(a, "data"));
            J errs = J::array();
            for(auto &e : t.errors()) errs.push_back(e);
            J lw = J::array(), sw = J::array();
            for(auto &e : manual::limit_warnings(t, oarg(a, "last"), darg(a, "drift", 5.0))) lw.push_back(e);
            for(auto &e : manual::session_warnings(t, sarg(a, "now"))) sw.push_back(e);
            return J{{"dict", t.to_dict()}, {"errors", errs}, {"cost", t.cost(oarg(a, "last"))}, {"limit_warnings", lw}, {"session_warnings", sw}};
        }
        if(f == "buy_warnings") {
            J o = J::array();
            for(auto &e : manual::buy_warnings(settings, arg(a, "settled"), darg(a, "cost", 0), darg(a, "auto", 0), darg(a, "manual", 0))) o.push_back(e);
            return o;
        }
        if(f == "summaries") return manual::summaries(sarg(a, "mode_dir"));
        throw RuleError("unknown manual helper " + f);
    }
    // the trade settings
    if(fn == "settings.load" || fn == "settings.load_for_mode") {
        try {
            J s;
            if(fn == "settings.load") s = settings::load(sarg(a, "path"), py_truthy(arg(a, "own_file")), py_truthy(arg(a, "strict")));
            else {
                settings::TradePaths p{sarg(a, "data_dir"), sarg(a, "api", "webull")};
                s = settings::load_for_mode(p, sarg(a, "mode"), sarg(a, "path"));
            }
            return J{{"settings", s}};
        } catch(const settings::TradeConfigError &e) {
            return J{{"config_error", e.what()}};
        }
    }
    if(fn == "settings.defaults") return settings::defaults();
    if(fn == "leveraged.breadth_reason") {
        std::vector<int> v;
        for(const auto &x : arg(a, "votes")) v.push_back(x.is_null() ? -1 : (x.get<bool>() ? 1 : 0));
        return J(leveraged::breadth_reason(v, settings));
    }
    if(fn == "leveraged.sized_row") return leveraged::sized_row(row, settings);
    if(fn == "leveraged.agrees") {
        int g = leveraged::agrees(num(arg(a, "last")), num(arg(a, "prev")), num(arg(a, "vwap")), (int)fnum(arg(a, "dir"), "dir"));
        return g < 0 ? J() : J(g == 1);
    }
    if(fn == "similar.gate") {        // the 11/24 learning database gate: results (P&L % or null, one per nearest setup)
        std::vector<similar::Setup> near;
        for(const auto &v : arg(a, "results")) { similar::Setup x; if(!v.is_null()) x.result_pct = fnum(v, "result"); near.push_back(x); }
        auto g = similar::gate(near, (long long)fnum(arg(a, "min"), "min"), fnum(arg(a, "skip"), "skip"), fnum(arg(a, "half"), "half"),
                               arg(a, "boost").is_null() ? 0.0 : fnum(arg(a, "boost"), "boost"));
        return J::array({g.first, g.second});
    }
    if(fn == "settings.live") return J{{"live_settings", settings::live_settings(settings)}, {"live_rules", settings::live_rules(settings)}};
    if(fn == "settings.paths") {
        settings::TradePaths p{sarg(a, "data_dir"), sarg(a, "api", "webull")};
        std::string m = sarg(a, "mode"), d = sarg(a, "day");
        return J{{"root", p.root()}, {"own", p.own()}, {"settings_file", p.settings_file()}, {"mode_settings_file", p.mode_settings_file(m)},
                 {"settings_source", p.settings_source(m)}, {"kill_file", p.kill_file()}, {"mode_kill_file", p.mode_kill_file(m)},
                 {"lock_file", p.lock_file(m)}, {"mode_dir", p.mode_dir(m)}, {"ledger_file", p.ledger_file(m, d)},
                 {"night_dir", p.night_dir(m)}, {"night_ledger_file", p.night_ledger_file(m, d)}, {"token_dir", p.token_dir(m)}};
    }
    // the 9 x 4 indicator checklist
    if(fn == "mtf.matrix") {
        mtf::TB m1 = mtf::from_rows(arg(a, "m1")), m60 = mtf::from_rows(arg(a, "m60")), d = mtf::from_rows(arg(a, "daily"));
        double now = entry_discipline::naive_et(sarg(a, "now"));
        J m = mtf::matrix(m1, m60, now, py_truthy(arg(a, "values")), arg(a, "daily").is_null() ? nullptr : &d);
        return J{{"m", m}, {"text", mtf::text(m)}, {"grid", mtf::grid(m)}, {"compact", mtf::compact(m)},
                 {"gate", mtf::gate(m, iarg(a, "bear_tfs", 3), py_truthy(arg(a, "both")), iarg(a, "min_align", 0))}};
    }
    // the grid's bar reads (cache files + one canned Alpaca source)
    if(fn == "mtf_feed.for_ticker" || fn == "mtf_feed.htf_fetch" || fn == "mtf_feed.prior_m1") {
        J canned = arg(a, "canned"), calls = J::array();
        mtf_feed::BarsMany bars = [&](const mtf_feed::BarsQuery &q) -> J {
            J syms = J::array();
            for(auto &x : q.symbols) syms.push_back(x);
            calls.push_back(J{{"symbols", syms}, {"start", q.start}, {"end", q.end}, {"timeframe", q.timeframe}, {"adjustment", q.adjustment},
                              {"timeout", q.timeout}});
            if(py_truthy(arg(a, "fail"))) throw RuleError("ConnectionError: canned failure");
            J by = get(canned, q.timeframe);
            J out = J::object();
            for(auto &x : q.symbols) if(by.is_object() && by.contains(x)) out[x] = by.at(x);
            return out;
        };
        double wall = entry_discipline::naive_et(sarg(a, "wall", "2030-01-01T12:00:00"));
        mtf_feed::wall_et() = [wall] { return wall; };
        J res;
        try {
        if(fn == "mtf_feed.for_ticker") {
            if(py_truthy(arg(a, "clear"))) mtf_feed::memo().clear();
            res = mtf_feed::for_ticker(sarg(a, "symbol"), sarg(a, "now"), sarg(a, "data_dir"), bars, true);
            res.erase("ms");
        } else if(fn == "mtf_feed.prior_m1") {
            res = mtf_feed::prior_m1(sarg(a, "symbol"), sarg(a, "day"), sarg(a, "data_dir"), bars);
        } else {
            std::vector<std::string> syms;
            for(auto &x : arg(a, "symbols")) syms.push_back(py_str(x));
            res = J::object();
            for(auto &kv : mtf_feed::htf_fetch(syms, sarg(a, "day"), sarg(a, "data_dir"), bars)) res[kv.first] = J::array({mtf_feed::alpaca_rows(kv.second.first, true), mtf_feed::alpaca_rows(kv.second.second, true)});
        }
        } catch(const std::exception &e) {
            std::string w = e.what();
            res = J{{"raised", w.substr(0, w.find(':'))}};
        }
        return J{{"result", res}, {"calls", calls}};
    }
    // the SIP trader regression's corrections
    if(fn == "corrections.trader") {
        std::map<std::string, std::string> env;
        if(arg(a, "env").is_object()) for(auto it = arg(a, "env").begin(); it != arg(a, "env").end(); ++it) env[it.key()] = py_str(it.value());
        auto c = corrections::trader_corrections(sarg(a, "data_dir"), sarg(a, "mode"), sarg(a, "api", "webull"), Opt(), &env);
        J prices = J::array(), floors = J::array(), sizes = J::array();
        for(const auto &q : arg(a, "probes")) {
            std::string ph = py_str(get(q, "phase"));
            prices.push_back(opt_json(c.entry_price(num(get(q, "price")), num(get(q, "last")), ph)));
            J st2 = c.settings_for(get(q, "settings"), ph);
            floors.push_back(J::array({get(st2, "min_day_trade_score"), get(st2, "ext_min_session_score")}));
            sizes.push_back(c.phase(ph).size_factor);
        }
        return J{{"source", c.source}, {"summary", c.summary()}, {"prices", prices}, {"floors", floors}, {"sizes", sizes}};
    }
    // plain-data pickles and the entry line's evidence fields
    if(fn == "pickle.load") {
        J out = J::array();
        for(const auto &f : arg(a, "files")) {
            try { out.push_back(J{{"ok", true}, {"v", pickle::load_file(py_str(f))}}); }
            catch(const std::exception &e) { out.push_back(J{{"ok", false}, {"error", e.what()}}); }
        }
        return out;
    }
    if(fn == "evidence.table") {
        std::string d = sarg(a, "data");
        return J{{"employees", evidence::employees::load_table(d)}, {"crowdfunding", evidence::crowdfunding::table(d)}};
    }
    if(fn == "evidence.fields") {
        J out = J::array();
        J erec = arg(a, "employees_record"), crec = arg(a, "crowdfunding_record");
        for(const auto &c : arg(a, "calls"))
            out.push_back(J::array({evidence::employees::ledger_fields(get(c, "row"), get(c, "ticker").is_string() ? get(c, "ticker").get<std::string>() : std::string(), erec,
                                                                       evidence::employees::max_of(get(c, "settings"))),
                                    evidence::crowdfunding::ledger_fields(get(c, "row"), get(c, "ticker").is_string() ? get(c, "ticker").get<std::string>() : std::string(), crec)}));
        return out;
    }
    // the market regime, the model params and the fast 3x ETFs
    if(fn == "regime.read") {
        J rg;
        try { rg = regime::read(sarg(a, "root")); } catch(const std::exception &) { rg = J{{"raised", true}}; }
        return J{{"config", regime::read_config(sarg(a, "root"))}, {"regime", rg}};
    }
    if(fn == "model_params.load") {
        try { return J{{"ok", true}, {"params", model_params::load(arg(a, "doc"))}}; }
        catch(const RuleError &e) { return J{{"ok", false}, {"kind", "ValueError"}}; }
        catch(const std::exception &e) { return J{{"ok", false}, {"kind", "other"}}; }
    }
    if(fn == "etf_fast.fast_etfs") {
        auto s2 = etf_fast::fast_etfs(fnum(arg(a, "now_epoch"), "now"), sarg(a, "root"), sarg(a, "params_path"), -1);
        J o = J::array();
        for(auto &x : s2) o.push_back(x);
        return J{{"etfs", o}, {"record", etf_fast::read_record(sarg(a, "root"), fnum(arg(a, "now_epoch"), "now"))}};
    }
    if(fn == "planner.eligible_full") {          // planner.eligible with the trader's ETF guard (etf_policy.trader_exclusion)
        J out = J::array();
        for(const auto &c : arg(a, "calls")) {
            J st2 = get(c, "settings");
            std::string why = etf_fast::trader_exclusion(get(c, "row"), fnum(arg(a, "now_epoch"), "now"), sarg(a, "root"), sarg(a, "params_path"),
                                                         sarg(a, "overrides_path"), py_truthy(attr_or(st2, "etf_unnamed_refuse", J())), -1);
            out.push_back(J::array({why, planner::eligible(get(c, "row"), st2, why)}));
        }
        return out;
    }
    // whole trader passes (a new Trader each, as cron and the manager start it) on a dry run broker
    // the overnight news trader: a sequence of night passes (each a new NightTrader at its own time) on one bridged
    // fake overnight broker (tests/fake_night_broker.py); 'market' ops rewrite the broker's market file
    if(fn == "night.run") {
        J sett = arg(a, "settings"), out = J::array();
        std::string mode = sarg(a, "mode"), data = sarg(a, "data_dir");
        settings::TradePaths tp{data, sarg(a, "api", "webull")};
        const J &br = arg(a, "bridge");
        std::vector<std::string> argv;
        for(const auto &x : get(br, "argv")) argv.push_back(py_str(x));
        broker::BridgeBroker b(argv, sarg(br, "pythonpath"), darg(br, "timeout", 60));
        std::vector<std::string> hol;
        for(const auto &x : arg(a, "holidays")) hol.push_back(py_str(x));
        std::map<std::string, bool> has_cache;
        for(const auto &op : arg(a, "ops")) {
            std::string kind = sarg(op, "op"), now = sarg(op, "now", "");
            try {
                if(kind == "market") {
                    std::ofstream f(sarg(a, "market_file"), std::ios::binary | std::ios::trunc);
                    f << dumps_compact(get(op, "market"));
                    out.push_back(J{{"ok", true}, {"result", nullptr}});
                    continue;
                }
                if(kind == "update_prices") {
                    b.call("update_prices", J{{"prices", get(op, "prices")}, {"now", get(op, "now")}});
                    out.push_back(J{{"ok", true}, {"result", nullptr}});
                    continue;
                }
                trader::Io io;
                io.clock = [now] { return now; };
                io.broker_has = [&b, &has_cache](const std::string &n) {
                    auto it = has_cache.find(n);
                    if(it != has_cache.end()) return it->second;
                    bool v = false;
                    try { v = py_truthy(b.call("has", J{{"name", n}})); } catch(const std::exception &) { v = false; }
                    return has_cache[n] = v;
                };
                io.bars_many = [](const mtf_feed::BarsQuery &) -> J { throw RuleError("ConnectionError: no network in the parity run"); };
                kill::KillSwitch ks(tp.mode_kill_file(mode), {tp.kill_file()}, "", std::map<std::string, std::string>{});
                night::NightTrader nt(mode, sett, tp, b, sarg(a, "plan_file"), io, hol, &ks, 0);
                out.push_back(J{{"ok", true}, {"result", nt.night_cycle()}});
            } catch(const std::exception &e) {
                out.push_back(J{{"ok", false}, {"error", std::string("RAISED ") + e.what()}});
            }
        }
        return out;
    }
    // the trader replay of one real day (replay.h) on canned 5 minute bars {symbol: rows}, no network
    if(fn == "replay.day") {
        J bars = arg(a, "bars");
        replay::BarStore::Fetch fetch = [bars](const std::string &t) -> std::optional<mtf::TB> {
            if(!bars.contains(t)) return std::nullopt;
            return mtf::from_rows(bars.at(t));
        };
        trader::Io io;
        io.broker_has = [](const std::string &n) { return n == "update_prices" || n == "prices"; };
        io.bars_many = [](const mtf_feed::BarsQuery &) -> J { throw RuleError("ConnectionError: no network in the parity run"); };
        io.sip_quotes = [](const std::vector<std::string> &) { return J::object(); };
        io.slot_fetch = [](const std::string &, double, Opt, const std::string &) -> std::pair<J, std::string> { return {J::array(), "none (no network)"}; };
        long long n = replay::replay_day(sarg(a, "data_dir"), sarg(a, "day"), fetch, sarg(a, "mode", "paper"), arg(a, "settings"), sarg(a, "work_dir"), io,
                                         !arg(a, "honest_ext").is_boolean() || arg(a, "honest_ext").get<bool>());
        return J{{"cycles", n}};
    }
    if(fn == "trader.run") {
        J sett = arg(a, "settings"), bars = arg(a, "bars"), out = J::array();
        std::string mode = sarg(a, "mode"), data = sarg(a, "data_dir"), state = sarg(a, "broker_state");
        double cash = fnum(arg(a, "cash"), "cash");
        settings::TradePaths tp{data, sarg(a, "api", "webull")};
        for(const auto &p : arg(a, "passes")) {
            std::string now = py_str(p.at("now")), kind = py_str(p.at("kind"));
            broker::DryRunBroker brk(cash, state);
            trader::Io io;
            io.clock = [now] { return now; };
            double now_s = entry_discipline::naive_et(now);
            io.bars_loader = [bars, now_s](const std::string &t) -> std::optional<mtf::TB> {
                if(!bars.contains(t)) return std::nullopt;
                mtf::TB tb = mtf::from_rows(bars.at(t));
                return tb.where([&](size_t i) { return tb.t[i] + 300 <= now_s; });
            };
            io.broker_has = [](const std::string &n) { return n == "update_prices" || n == "prices"; };
            J alerts = J::array();
            io.alert = [&alerts](const std::string &m, const std::string &s1, const std::string &t1) { alerts.push_back(J::array({m, s1, t1})); };
            io.bars_many = [](const mtf_feed::BarsQuery &) -> J { throw RuleError("ConnectionError: no network in the parity run"); };
            // the news slots' 5 minute volumes from the run's own bars (UTC times), closed by now when open-ended
            io.slot_fetch = [bars, now_s](const std::string &t, double start_utc, Opt end_utc, const std::string &) -> std::pair<J, std::string> {
                J out = J::array();
                if(!bars.contains(t)) return {out, "none (no bars)"};
                double now_utc = flatten_price::et_to_utc(now_s);
                for(const auto &r : bars.at(t)) {
                    double u = htf::utc_secs(py_str(r[0]));
                    if(u < start_utc || (end_utc ? u >= *end_utc : u + 300 > now_utc)) continue;
                    std::string iso = secs_iso(u) + "+00:00";
                    out.push_back(J::array({iso, fnum(r[5], "v")}));
                }
                return {out, "alpaca_sip"};
            };
            std::string summary;
            try {
                trader::Trader tr(mode, sett, tp, brk, sarg(a, "plan_file"), io, nullptr, 0, py_truthy(arg(a, "session_plans")));
                if(kind == "cycle") summary = tr.cycle();
                else if(kind == "fast") summary = tr.fast_pass();
                else if(kind == "flatten") summary = tr.flatten();
                else if(kind == "scheduled_flatten") summary = tr.scheduled_flatten();
                else if(kind == "status") summary = dumps_compact(tr.status_json());
                else throw RuleError("ValueError: pass " + kind);
            } catch(const std::exception &e) {
                summary = std::string("RAISED ") + e.what();
            }
            out.push_back(J{{"summary", summary}, {"alerts", alerts}});
        }
        return out;
    }
    // the pattern detectors
    if(fn == "patterns.checks") {
        Frame f = Frame::from_json(arg(a, "bars"));
        J out = J::array();
        for(const auto &c : arg(a, "calls")) {
            Frame cut;
            double until = iso_secs(py_str(c.at("until")));
            for(size_t i = 0; i < f.size(); i++) if(iso_secs(f.t[i]) + 60 <= until) cut.push(f.t[i], f.o[i], f.h[i], f.l[i], f.c[i], f.v[i]);
            J pc = get(c, "prev_close");
            J items = patterns::pattern_checks(sarg(a, "ticker"), sarg(a, "day"), cut, c.at("tfs"), (int)fnum(c.at("lookback"), "lb"),
                                               pc.is_null() ? Opt() : Opt(fnum(pc, "pc")), Opt(), Opt(), sarg(a, "root"));
            J cc;
            try { cc = patterns::candle_checks(cut); } catch(const std::exception &e) { cc = J{{"raised", e.what()}}; }
            out.push_back(J{{"items", items}, {"candles", cc}});
        }
        return out;
    }
    // the bot toolkit's shadow engine
    // the trader page and the fill check (report.h, fillcheck.h): file outputs on scratch roots, canned bars
    if(fn == "manual_view.bars") {
        manual_view::Got g;
        g.source = sarg(a, "source", "");
        g.error = sarg(a, "error", "");
        if(arg(a, "bars").is_array()) g.bars = mtf::from_rows(arg(a, "bars"));
        return manual_view::manual_bars(sarg(a, "ticker"), sarg(a, "interval"), sarg(a, "now"), g);
    }
    if(fn == "manual_view.finviz") {
        auto fb = manual_view::finviz_bars(sarg(a, "data_dir"), sarg(a, "ticker"), sarg(a, "now"), iarg(a, "days", 1), iarg(a, "interval_min", 5));
        J rows = J::array();
        for(size_t i = 0; i < fb.bars.size(); i++) rows.push_back(J::array({secs_iso(fb.bars.t[i]), fb.bars.o[i], fb.bars.h[i], fb.bars.l[i], fb.bars.c[i], fb.bars.v[i]}));
        return J{{"bars", rows}, {"extrapolated", fb.extrapolated}};
    }
    if(fn == "report.write") {
        auto h = report::write(sarg(a, "data_dir"), sarg(a, "report_dir"), sarg(a, "mode"), sarg(a, "mode_dir"), sarg(a, "today"), arg(a, "settings"),
                               arg(a, "kill"), sarg(a, "generated"), sarg(a, "broker", ""), iarg(a, "css_up", 1));
        return h.json;
    }
    if(fn == "fillcheck.run") {
        J bars = arg(a, "bars");
        fillcheck::Fetch fetch = [&](const std::string &sym) -> std::optional<mtf::TB> {
            const J &rows = get(bars, sym);
            if(rows.is_string()) throw RuleError("RuntimeError: " + rows.get<std::string>());
            if(!rows.is_array()) return std::nullopt;
            return mtf::from_rows(rows);
        };
        std::vector<std::string> days;
        for(auto &d : arg(a, "days")) days.push_back(py_str(d));
        auto rows = fillcheck::run(sarg(a, "data_dir"), sarg(a, "report_dir"), sarg(a, "mode_dir"), sarg(a, "mode"), days, fetch);
        auto s = fillcheck::summary(rows);
        J out = J::array();
        for(auto &r : rows) out.push_back(r);
        return J{{"rows", out}, {"summary", J{{"fills", s.fills}, {"suspect", s.suspect}, {"gap", s.gap}, {"late", s.late},
                                              {"through_limit", s.through_limit}, {"out_of_range", s.out_of_range}}}};
    }
    if(fn == "bots.shadow") {
        std::vector<std::pair<std::string, std::vector<bots::Row>>> per;
        for(const auto &kv : arg(a, "per")) per.push_back({kv[0].get<std::string>(), bots::et_rows(kv[1])});
        bots::Engine eng(arg(a, "map"), bots::Params::from_settings(arg(a, "settings")));
        J out = J::array();
        try {
            for(auto &m : bots::minutes(per, iso_secs(sarg(a, "start")), iso_secs(sarg(a, "end"))))
                for(auto &x : eng.feed_minute(m.first, m.second)) out.push_back(x);
        } catch(const std::exception &e) { out.push_back(J::array({"RAISED", e.what()})); }
        return out;
    }
    // the setup analogs (osa_analogs/analogs.h) and the trader's analogs shadow (trader_enter.inc analogs_shadow_at):
    // bars are [[naive ET time, o, h, l, c, v], ...] (null: NaN), every row kept in order
    if(fn == "analogs.shadow_fields" || fn == "analogs.analogs_for") {
        patterns::Bars b;
        for(const auto &r : arg(a, "bars")) {
            auto d = [&](size_t i) { return i < r.size() && r[i].is_number() ? r[i].get<double>() : NaN; };
            b.t.push_back(iso_secs(py_str(r[0])));
            b.o.push_back(d(1)); b.h.push_back(d(2)); b.l.push_back(d(3)); b.c.push_back(d(4)); b.v.push_back(d(5));
        }
        Opt pc = oarg(a, "prev_close");
        if(fn == "analogs.analogs_for")
            return analogs::analogs_for(b, (size_t)iarg(a, "i", 0), sarg(a, "day"), sarg(a, "ticker"), pc, (int)iarg(a, "k", 50),
                                        (int)iarg(a, "lookback_days", 60), sarg(a, "pair", "t5_s3"));
        return analogs::shadow_fields(b, sarg(a, "day"), sarg(a, "ticker"), pc, (int)iarg(a, "k", 50), (int)iarg(a, "lookback_days", 20),
                                      (size_t)iarg(a, "max_rows", 300000));
    }
    if(fn == "analogs.history") {
        const analogs::History &h = analogs::history(sarg(a, "first"), sarg(a, "last"), (size_t)iarg(a, "max_rows", 0));
        J days = J::array(), tick = J::array(), minute = J::array();
        for(size_t r = 0; r < h.size(); r++) { days.push_back(h.data.day[r]); tick.push_back(h.data.ticker[r]); minute.push_back(h.data.minute[r]); }
        return J{{"n", h.size()}, {"day", days}, {"ticker", tick}, {"minute", minute}};
    }
    if(fn == "trader.analogs_shadow") {
        if(!analogs::shadow_enabled()) return J::object();
        return trader::Trader::analogs_shadow_at(sarg(a, "data_dir"), sarg(a, "ticker"), arg(a, "row"), sarg(a, "now"),
                                                 (size_t)iarg(a, "max_rows", 300000));
    }
    if(fn == "mtf_feed.prior_days") { J o = J::array(); for(auto &d : mtf_feed::prior_days(sarg(a, "day"), iarg(a, "n", 3))) o.push_back(d); return o; }
    if(fn == "mtf_feed.today_bars") {
        mtf::TB b = mtf_feed::today_bars(sarg(a, "data_dir"), sarg(a, "symbol"), sarg(a, "now"));
        J o = J::array();
        for(size_t i = 0; i < b.size(); i++) o.push_back(J::array({secs_iso(b.t[i]), b.o[i], b.h[i], b.l[i], b.c[i], b.v[i]}));
        return o;
    }
    if(fn == "mtf.gate") return mtf::gate(arg(a, "m"), iarg(a, "bear_tfs", 3), py_truthy(arg(a, "both")), iarg(a, "min_align", 0));
    if(fn == "mtf.text") return mtf::text(arg(a, "m"));
    if(fn == "mtf.turnover") return mtf::turnover_pct(mtf::from_rows(arg(a, "m1")), arg(a, "float"));
    if(fn == "pandas.rolling") {
        Col x;
        for(const auto &v : arg(a, "x")) x.push_back(v.is_null() ? NaN : v.get<double>());
        size_t w = (size_t)iarg(a, "w", 3), mp = (size_t)iarg(a, "minp", 3);
        Col r = sarg(a, "kind") == "sum" ? roll_sum(x, w, mp) : sarg(a, "kind") == "min" ? roll_minmax(x, w, mp, false)
              : sarg(a, "kind") == "max" ? roll_minmax(x, w, mp, true) : roll_mean(x, w, mp);
        J o = J::array();
        for(double v : r) o.push_back(v != v ? J() : J(v));
        return o;
    }
    // the higher-timeframe context
    if(fn == "htf.context_at") {
        htf::HB d = htf::from_bars(arg(a, "daily")), h = htf::from_bars(arg(a, "m60"));
        J ctx = htf::context_at(sarg(a, "ticker"), sarg(a, "now"), darg(a, "price", 0), d, h);
        return J{{"ctx", ctx}, {"blocks", htf::htf_blocks(ctx, darg(a, "pct", 5.0))}};
    }
    if(fn == "htf.to_4h") {
        htf::HB b = htf::to_4h(htf::from_bars(arg(a, "m60")));
        J o = J::array();
        for(size_t i = 0; i < b.size(); i++) o.push_back(J::array({secs_iso(entry_discipline::utc_to_et(b.t[i])), b.o[i], b.h[i], b.l[i], b.c[i], b.v[i]}));
        return o;
    }
    // the technical confirmation gate
    if(fn == "techcheck.evaluate") {
        mtf::TB bars = mtf::from_rows(arg(a, "bars"));
        std::vector<J> path;
        for(const auto &x : arg(a, "path")) path.push_back(x);
        return techcheck::evaluate(row, sarg(a, "phase"), settings, entry_discipline::naive_et(sarg(a, "now")), bars, oarg(a, "last"), path, oarg(a, "base"));
    }
    // the verdict on a detail of {check: [state, value]} (the trader's candle fill gives 'pass' / 'fail' with no value)
    if(fn == "techcheck.verdict") {
        std::map<std::string, techcheck::Check> detail;
        for(const auto &c : techcheck::CHECKS()) detail[c] = techcheck::Check();
        for(auto it = arg(a, "detail").begin(); it != arg(a, "detail").end(); ++it)
            detail[it.key()] = techcheck::Check{it.value().at(0).get<std::string>(), it.value().at(1)};
        return techcheck::verdict(detail, settings);
    }
    // the toxicity score
    if(fn == "toxicity.score") {
        long long today = agbrf::day_of(sarg(a, "today"));
        auto sc = toxicity::score(row, sarg(a, "text"), today, arg(a, "points"));
        J why = J::array();
        for(auto &w : sc.second) why.push_back(w);
        return J::array({sc.first, why});
    }
    if(fn == "toxicity.annotate") return toxicity::annotate(row, sarg(a, "text"), agbrf::day_of(sarg(a, "today")));
    if(fn == "toxicity.day_only") return toxicity::day_only(settings, arg(a, "tox"));
    if(fn == "toxicity.points_from") return toxicity::points_from(settings);
    if(fn == "toxicity.lookup") {
        std::vector<std::string> ps;
        for(const auto &x : arg(a, "paths")) ps.push_back(py_str(x));
        return toxicity::lookup(ps);
    }
    // the shared 1-minute bar cache
    if(fn == "bar_cache.run") {
        std::string d = sarg(a, "data_dir");
        J out = J::array();
        for(const auto &op : arg(a, "ops")) {
            std::string k = sarg(op, "op");
            J r;
            if(k == "put") r = bar_cache::put(d, sarg(op, "day"), sarg(op, "symbol"), get(op, "bars"));
            else if(k == "put_many") r = bar_cache::put_many(d, sarg(op, "day"), get(op, "bars"));
            else if(k == "read") r = bar_cache::read(d, sarg(op, "day"), sarg(op, "symbol"));
            else if(k == "refresh") {
                J answer = get(op, "answer");
                J seen = J::array();
                std::vector<std::string> syms;
                for(const auto &x : get(op, "symbols")) syms.push_back(py_truthy(x) ? py_str(x) : "");
                r = bar_cache::refresh(d, syms, sarg(op, "now"), [&](const std::vector<std::string> &due, double start) {
                    J ds = J::array();
                    for(auto &x : due) ds.push_back(x);
                    seen = J::array({ds, secs_iso(start) + "Z"});
                    if(answer.is_string() && answer.get<std::string>() == "raise") throw RuleError("fetch failed");
                    return answer;
                });
                r["fetched"] = seen;
            } else if(k == "frame") { auto f = bar_cache::frame(d, sarg(op, "symbol"), sarg(op, "now")); r = f ? bar_cache::tb_json(*f) : J(); }
            else if(k == "frame5") { auto f = bar_cache::frame5(d, sarg(op, "symbol"), sarg(op, "now")); r = f ? bar_cache::tb_json(*f) : J(); }
            else if(k == "prune") { J g = J::array(); for(auto &x : bar_cache::prune(d, (int)iarg(op, "keep", 3))) g.push_back(x); r = g; }
            else throw RuleError("unknown bar cache op " + k);
            out.push_back(r);
        }
        return out;
    }
    // the hard toxicity flags and the pre-buy check's step 1
    if(fn == "tox_flags.pure") {
        std::string f = sarg(a, "f"), t = sarg(a, "text");
        if(f == "headline_flags") { J o = J::array(); for(auto &x : tox_flags::headline_flags(t)) o.push_back(J::array({x.first, x.second})); return o; }
        if(f == "text_flags") { J o = J::array(); for(auto &x : tox_flags::text_flags(sarg(a, "form"), t)) o.push_back(x); return o; }
        if(f == "share_hit") return tox_flags::share_hit(t);
        if(f == "plain") return tox_flags::plain(t);
        if(f == "unescape") return tox_flags::html_unescape(t);
        if(f == "edgar_geo") return tox_flags::edgar_geo(arg(a, "data"));
        if(f == "evaluate") {
            return tox_flags::evaluate(sarg(a, "ticker"), agbrf::day_of(sarg(a, "today")), arg(a, "headlines"), arg(a, "filings"),
                                       py_truthy(arg(a, "edgar_ok")), tox_flags::str_list(arg(a, "names")));
        }
        if(f == "apply") return tox_flags::apply(row, arg(a, "flags"), py_truthy(arg(a, "unknown")), darg(a, "points", 60));
        if(f == "risky") return tox_flags::risky_when_unknown(row);
        if(f == "relevant") return tox_flags::relevant(arg(a, "item"), sarg(a, "ticker"), tox_flags::str_list(arg(a, "names")));
        if(f == "company_words") { J o = J::array(); for(auto &x : tox_flags::company_words(tox_flags::str_list(arg(a, "names")))) o.push_back(x); return o; }
        if(f == "merge_split") return tox_flags::merge_split(arg(a, "fund"), arg(a, "split"));
        if(f == "local_headlines") return tox_flags::local_headlines(sarg(a, "news_root"), sarg(a, "ticker"));
        throw RuleError("unknown tox_flags call " + f);
    }
    if(fn == "tox_flags.pre_buy") {
        std::string root = sarg(a, "news_root");
        const J &srcs = arg(a, "sources");
        std::vector<std::pair<std::string, tox_flags::Source>> sources;
        for(auto it = srcs.begin(); it != srcs.end(); ++it) {
            J val = it.value();
            sources.push_back({it.key(), [val](const std::string &tk, long long) -> J {
                if(val.is_string() && val.get<std::string>() == "raise") throw std::runtime_error("source failed for " + tk);
                return val;
            }});
        }
        double clock = darg(a, "clock", 1000.0);
        tox_flags::Checker chk(root, sources, 2.0, tox_flags::CACHE_SEC, [clock] { return clock; });
        J out = J::array();
        for(const auto &c : arg(a, "calls")) {
            tox_flags::PreBuyInputs in;
            in.news_root = root;
            in.chk = &chk;
            in.threshold = get(c, "threshold");
            in.night = py_truthy(get(c, "night"));
            in.points = get(c, "points");
            in.daily_bearish = get(c, "daily_bearish");
            in.is_long = !get(c, "long").is_boolean() || get(c, "long").get<bool>();
            in.china_no_long = py_truthy(get(c, "china_no_long"));
            J facts = get(c, "facts"), borrow = get(c, "borrow");
            in.facts_fn = [facts](const std::string &) { return facts.is_object() ? facts : J::object(); };
            in.borrow_fn = [borrow](const std::string &) { return borrow; };
            if(!get(c, "bars").is_null()) in.bars = Frame::from_json(get(c, "bars"));
            auto r = tox_flags::pre_buy_toxicity(sarg(c, "ticker"), get(c, "row"), sarg(c, "now"), in);
            out.push_back(J::array({r.first, r.second}));
        }
        return out;
    }
    // the stock facts
    if(fn == "facts.lookup") {
        J all = facts::load(sarg(a, "data"));
        J out = J::object();
        for(const auto &t : arg(a, "tickers")) {
            std::string tk = py_str(t);
            J f = get(all, pyjson::py_upper(tk));
            out[tk] = J{{"facts", f.is_object() ? f : J::object()}, {"finviz", facts::finviz_facts(all, tk)}};
        }
        J fl = J::array();
        for(auto &f : facts::files(sarg(a, "data"))) fl.push_back(f);
        return J{{"tickers", out}, {"files", fl}, {"count", (long long)all.size()}};
    }
    throw RuleError("unknown function " + fn);
}

int main() {
    std::ios::sync_with_stdio(false);
    std::string line;
    while(std::getline(std::cin, line)) {
        if(line.empty()) continue;
        J out = J::object();
        try {
            J req;
            if(!reg::loads(line, req)) throw RuleError("bad JSON line");
            out["ok"] = true;
            out["result"] = call(get(req, "fn").is_string() ? get(req, "fn").get<std::string>() : "", get(req, "args"));
        } catch(const std::exception &e) {
            out = J::object();
            out["ok"] = false;
            out["error"] = e.what();
        }
        std::cout << out.dump(-1, ' ', false, J::error_handler_t::replace) << "\n";
    }
    return 0;
}
