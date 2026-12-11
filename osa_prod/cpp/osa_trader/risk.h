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

// risk.h: safety limits, cash account rules and the kill switch.
//
// The C++ production version of python/osa_sip/osa_sip/broker/risk.py (the Python file stays the development
// version and the reference; tests: python/osa_sip/tests/test_trader_risk_cpp.py). session_of takes the day's close
// minute (the market calendar, cpp/osa_managers/market_calendar.h) instead of reading it.

#ifndef OSA_TRADER_RISK_H
#define OSA_TRADER_RISK_H

#include <cstdio>
#include <functional>
#include <filesystem>
#include <fstream>
#include <sstream>

#include "ledger.h"
#include "pandas_lite.h"
#include "planner.h"

namespace otr {
namespace risk {

using ledger::DayState;
using planner::OrderIntent;

inline double sf(const J &s, const char *k) { return fnum(attr(s, k), k); }
inline std::string ss(const J &s, const char *k) { return py_str(attr(s, k)); }

// int(text) of a str: whitespace, a sign, digits with single underscores between them
inline bool py_int_str(const std::string &raw, long long &out) {
    std::string t = strip(raw);
    size_t i = 0;
    bool neg = false;
    if(i < t.size() && (t[i] == '+' || t[i] == '-')) { neg = t[i] == '-'; i++; }
    if(i >= t.size()) return false;
    long long v = 0;
    bool prev_digit = false;
    for(; i < t.size(); i++) {
        char c = t[i];
        if(c == '_') { if(!prev_digit || i + 1 >= t.size() || !isdigit((unsigned char)t[i + 1])) return false; prev_digit = false; continue; }
        if(!isdigit((unsigned char)c)) return false;
        v = v * 10 + (c - '0');
        prev_digit = true;
    }
    out = neg ? -v : v;
    return true;
}
// "HH:MM" -> minutes (text.split(':') into exactly two, int() each, datetime.time()'s range check)
inline int hhmm(const std::string &text) {
    auto p = text.find(':');
    if(p == std::string::npos || text.find(':', p + 1) != std::string::npos) throw RuleError("ValueError: hhmm " + text);
    long long h, m;
    if(!py_int_str(text.substr(0, p), h) || !py_int_str(text.substr(p + 1), m)) throw RuleError("ValueError: hhmm " + text);
    if(h < 0 || h > 23 || m < 0 || m > 59) throw RuleError("ValueError: hour or minute out of range " + text);
    return int(h * 60 + m);
}
inline double now_secs_of_day(const std::string &now) {
    double s = std::stoi(now.substr(11, 2)) * 3600.0 + std::stoi(now.substr(14, 2)) * 60.0 + std::stoi(now.substr(17, 2));
    if(now.size() > 20 && now[19] == '.') s += std::stod("0" + now.substr(19));
    return s;
}
inline bool in_window(const std::string &now, const std::string &start, const std::string &end) {
    double t = now_secs_of_day(now);
    return hhmm(start) * 60.0 <= t && t < hhmm(end) * 60.0;
}

// 'pre' 4:00-9:30, 'regular' 9:30-close, 'post' close to close + 4 h, else ''
inline std::string session_of_minute(int m, int close = 960) {
    if(240 <= m && m < 570) return "pre";
    if(570 <= m && m < close) return "regular";
    if(close <= m && m < close + 240) return "post";
    return "";
}
inline std::string session_of(const std::string &now, int close_minute) {
    return session_of_minute(std::stoi(now.substr(11, 2)) * 60 + std::stoi(now.substr(14, 2)), close_minute);
}

// The new-entry window of a session (empty when that session takes no new entries)
inline std::vector<std::string> entry_window(const J &s, const std::string &phase) {
    bool ext = py_truthy(attr(s, "extended_hours"));
    if(phase == "regular") return {ss(s, "entry_start"), ss(s, "entry_end")};
    if(ext && phase == "pre")
        return {ss(s, "pre_entry_start"), py_truthy(attr_or(s, "open_bridge", J(false))) ? "09:30" : ss(s, "pre_entry_end")};
    if(ext && phase == "post") return {ss(s, "post_entry_start"), ss(s, "post_entry_end")};
    return {};
}

inline bool bridge_open(const J &s, const std::string &phase, const std::string &now) {
    return py_truthy(attr_or(s, "open_bridge", J(false))) && py_truthy(attr(s, "extended_hours")) && phase == "regular" &&
           in_window(now, "09:30", ss(s, "entry_start"));
}

inline std::vector<std::string> end_times(const J &s) {
    if(py_truthy(attr(s, "extended_hours"))) return {ss(s, "ext_manage_end"), ss(s, "ext_flatten_at")};
    return {ss(s, "manage_end"), ss(s, "flatten_at")};
}

// Cash a new buy may use in a cash account (settled only, never today's sale proceeds)
inline double spendable_cash(const DayState &st, Opt settled_cash) {
    double start = !st.start_cash.is_null() ? reg::to_float(st.start_cash, "start_cash")
                                            : (settled_cash && *settled_cash != 0.0 ? *settled_cash : 0.0);
    double from_ledger = start - st.bought_cost() - st.working_buy_cost();
    return py_max(0.0, py_min(from_ledger, settled_cash ? *settled_cash : from_ledger));
}

// Reasons to refuse a new position (empty: it may be placed). book: when given, count only those tickers.
// scope: the tickers the check counts (news_book.scope: a book's tickers or everything else); empty = every ticker
inline std::vector<std::string> check_entry_scoped(const std::vector<OrderIntent> &intents, const J &row, const DayState &st,
                                                   const J &s, Opt settled_cash, const J &prices,
                                                   const std::function<bool(const std::string &)> &scope, bool reentry = false);
inline std::vector<std::string> check_entry(const std::vector<OrderIntent> &intents, const J &row, const DayState &st,
                                            const J &s, Opt settled_cash, const J &prices,
                                            const std::set<std::string> *book = nullptr, bool reentry = false) {
    std::function<bool(const std::string &)> scope;
    if(book) scope = [book](const std::string &t) { return book->count(t) > 0; };
    return check_entry_scoped(intents, row, st, s, settled_cash, prices, scope, reentry);
}
inline std::vector<std::string> check_entry_scoped(const std::vector<OrderIntent> &intents, const J &row, const DayState &st,
                                                   const J &s, Opt settled_cash, const J &prices,
                                                   const std::function<bool(const std::string &)> &scope, bool reentry) {
    (void)row;
    const bool book = bool(scope);
    std::vector<std::string> reasons;
    if(intents.empty()) return {"position size rounds to 0 shares"};
    std::string ticker = intents[0].ticker;
    std::vector<double> cs;
    for(const auto &i : intents) cs.push_back(double(i.quantity) * (i.limit_price && *i.limit_price != 0.0 ? *i.limit_price : 0.0));
    double cost = py_sum(cs);
    auto mine = [&](const std::string &t) { return !book || scope(t); };
    if(st.tickers_traded().count(ticker) && !reentry) reasons.push_back("already traded today");
    size_t held = 0;
    for(auto &p : st.held()) if(mine(p.first)) held++;
    std::set<std::string> working;
    std::string entry = "entry";
    for(const J *o : st.open_orders(nullptr, &entry)) if(mine(py_str((*o)["ticker"]))) working.insert(py_str((*o)["ticker"]));
    long long placed = st.placed;
    if(book) {
        placed = 0;
        for(const auto &k : st.orders.keys) if(mine(py_str((*st.orders.find(k))["ticker"]))) placed++;
    }
    if(double(held + working.size()) >= sf(s, "max_open_positions"))
        reasons.push_back(ss(s, "max_open_positions") + " positions already open or working");
    if(double(placed + (long long)intents.size()) > sf(s, "max_orders_per_day"))
        reasons.push_back("would pass " + ss(s, "max_orders_per_day") + " orders today");
    if(cost > sf(s, "max_position_dollars") + 0.01)
        reasons.push_back("cost " + fmt("%.2f", cost) + " over the " + fmt("%.2f", sf(s, "max_position_dollars")) + " position limit");
    double cap = sf(s, "max_total_exposure");
    if(!st.start_cash.is_null()) cap = py_min(cap, reg::to_float(st.start_cash, "start_cash"));
    double exposure;
    if(!book) exposure = st.exposure(prices);
    else {
        std::vector<double> a, b;
        for(auto &p : st.held())
            if(mine(p.first)) a.push_back(double(p.second->shares()) * ledger::price_or(prices, p.first, p.second->avg_cost()));
        for(const J *o : st.open_orders(nullptr, &entry))
            if(mine(py_str((*o)["ticker"])))
                b.push_back((ledger::f_or0(get(*o, "quantity")) - ledger::f_or0(get(*o, "filled_qty"))) * ledger::f_or0(get(*o, "limit_price")));
        exposure = (a.empty() ? 0.0 : py_sum(a)) + (b.empty() ? 0.0 : py_sum(b));
    }
    if(exposure + cost > cap + 0.01) reasons.push_back("exposure would pass " + fmt("%.2f", cap));
    double cash = spendable_cash(st, settled_cash);
    if(cost > cash + 0.01)
        reasons.push_back("cost " + fmt("%.2f", cost) + " over the settled cash available today " + fmt("%.2f", cash));
    const J &lastj = get(prices, ticker);
    double top = 0;
    bool first = true;
    for(const auto &i : intents) {
        double v = i.limit_price && *i.limit_price != 0.0 ? *i.limit_price : 0.0;
        if(first || v > top) top = v;
        first = false;
    }
    if(py_truthy(lastj)) {
        double last = fnum(lastj, "last");
        double drift = sf(s, "max_limit_drift_pct");
        if(top > last * (1 + drift / 100))
            reasons.push_back("buy limit " + fmt("%.2f", top) + " is more than " + ss(s, "max_limit_drift_pct") +
                              "% above the last price " + fmt("%.2f", last));
    }
    return reasons;
}

// An ai_trader core's live entry against the owner's limit file (trader_enter_main.inc ai_live_limits; personal 12/07):
// lim holds max_position_dollars, max_total_exposure, max_open_positions, max_orders_per_day, max_risk_per_trade
// (a missing one: no limit). The check also reads the core's own max_limit_drift_pct (core: the core's settings,
// default 3): review 12/10 M1, a limits-only object threw on it for every row with a price and failed the live cycle.
inline std::vector<std::string> ai_limit_reasons(const std::vector<OrderIntent> &intents, const J &row, const DayState &st,
                                                 const J &lim, const J &core, Opt cash, const J &px) {
    J s = J{{"max_position_dollars", 1e12}, {"max_total_exposure", 1e12}, {"max_open_positions", 1e9}, {"max_orders_per_day", 1e9},
            {"max_limit_drift_pct", attr_or(core, "max_limit_drift_pct", J(3.0))}};
    if(lim.is_object())
        for(auto it = lim.begin(); it != lim.end(); ++it)
            if(it.value().is_number() && s.contains(it.key()) && it.key() != "max_limit_drift_pct") s[it.key()] = it.value();
    std::vector<std::string> out = check_entry_scoped(intents, row, st, s, cash, px, {}, true);
    const J &mr = get(lim, "max_risk_per_trade");
    Opt stop = num(get(row, "Stop_Exit"));
    if(mr.is_number() && stop) {
        double r = 0;
        for(auto &i : intents) r += double(i.quantity) * std::max(0.0, (i.limit_price ? *i.limit_price : 0.0) - *stop);
        if(r > mr.get<double>() + 0.01) out.push_back("risk " + fmt("%.2f", r) + " over the " + fmt("%.2f", mr.get<double>()) + " risk per trade limit");
    }
    return out;
}

// 12/11 decision D2 (replaces the review 12/10 M2 clamp): an ai_trader core in LIVE trades only under the owner's hard
// limits file. With no file (hard_state "missing") or a file that is not a JSON object ("unreadable") every live ENTRY
// of the core is refused, nothing is clamped; exits, stops, cancels and closing orders never come here and still go.
// Virtual, paper and dry_run never refuse here (the AI trades free there, personal 12/07). "" = the entry may go on to the
// limits check. core: the core's name for the message; hard_path: the file it looked for.
inline std::string ai_live_entry_refusal(const std::string &mode, bool ai, const std::string &core, const std::string &hard_path,
                                         const std::string &hard_state) {
    if(!ai || mode != "live" || hard_state == "ok") return "";
    std::string what = hard_state == "unreadable" ? "is not a JSON object of limits" : "is missing";
    return "AI core " + core + ": live entry refused, the hard limits file " + hard_path + " " + what +
           " (no clamp: every live entry of an AI core waits for that file; exits, stops and cancels still go). Create it, "
           "owner-only, with your own caps, e.g. {\"max_position_dollars\": 1000, \"max_total_exposure\": 5000, "
           "\"max_open_positions\": 5, \"max_orders_per_day\": 20, \"max_risk_per_trade\": 50} (docs/safeguards.md)";
}

const char *INFRA = "infra", *AUTH = "auth", *REJECT_STORM = "reject_storm", *DAILY_LOSS = "daily_loss",
           *MISMATCH = "position_mismatch", *MANUAL = "manual", *ORDER_CAP = "order_cap";

inline std::vector<std::string> auto_reset_categories(const std::string &mode) {
    if(mode == "paper" || mode == "dry_run" || mode == "virtual") return {INFRA, REJECT_STORM, DAILY_LOSS, ORDER_CAP};
    return {INFRA, REJECT_STORM};       // live, and any other mode
}

// (reason, category) the kill switch should trip on its own, or ("", ""). exclude: the news book's tickers
inline std::pair<std::string, std::string> auto_trip(const DayState &st, const J &s, const J &prices, const J &positions,
                                                     const std::set<std::string> &exclude = {}) {
    double pnl = st.day_pnl(prices);
    if(!exclude.empty()) {
        std::vector<double> parts;
        for(const auto &k : st.holdings.keys) {
            if(exclude.count(k)) continue;
            const auto *h = st.holdings.find(k);
            double u = h->shares() > 0 ? double(h->shares()) * (ledger::price_or(prices, k, h->avg_cost()) - h->avg_cost()) : 0;
            parts.push_back(h->realized() + u);
        }
        pnl = parts.empty() ? 0.0 : py_sum(parts);
    }
    double mdl = sf(s, "max_daily_loss");
    if(pnl <= -std::fabs(mdl))
        return {"daily loss " + fmt("%.2f", pnl) + " reached the " + fmt("%.2f", mdl) + " limit", DAILY_LOSS};
    if(double(st.error_streak) >= sf(s, "max_api_errors"))
        return {std::to_string(st.error_streak) + " broker errors in a row", INFRA};
    if(positions.is_object()) {
        for(auto &p : st.held()) {
            const J &pv = get(positions, p.first);
            double have = positions.contains(p.first) ? fnum(pv, "position") : 0.0;
            if(have + 1e-9 < double(p.second->shares()))
                return {"position mismatch: the ledger holds " + std::to_string(p.second->shares()) + " " + p.first +
                            ", the broker shows " + (positions.contains(p.first) ? py_str(pv) : std::string("0")),
                        MISMATCH};
        }
    }
    return {"", ""};
}

// The next pre-market session start after now: 04:00 on the next weekday (holidays not known)
inline std::string next_premarket(const std::string &now) {
    int y = std::stoi(now.substr(0, 4)), m = std::stoi(now.substr(5, 2)), d = std::stoi(now.substr(8, 2));
    long long days = days_from_civil(y, m, d);
    if(now_secs_of_day(now) >= 4 * 3600) days += 1;
    while(weekday_of(days) >= 5) days += 1;
    return civil_date(days) + "T04:00:00";
}

inline std::string band_text(double b) { return fmt_g(b); }

inline double band_pct(const J &s, bool extended) { return extended ? sf(s, "ext_limit_band_pct") : sf(s, "limit_band_pct"); }

// Why a LIMIT order must not go out as it is, or ''
inline std::string check_order(const OrderIntent &i, Opt last, Opt avg_cost, double band) {
    if(i.order_type != "LIMIT" || !i.limit_price || *i.limit_price == 0.0) return "";
    double price = *i.limit_price;
    double half = strategy::tick(price) / 2;
    bool target_leg = !i.leg.empty() && i.leg.back() == 't';
    if(i.purpose == "exit" && i.side == "SELL" && target_leg && avg_cost && *avg_cost != 0.0 &&
       price < strategy::px(*avg_cost) - half)
        return i.ticker + " target " + fmt("%.2f", price) + " is under the average cost " + fmt("%.2f", *avg_cost);
    if(last && *last != 0.0) {
        if(i.side == "SELL" && price < *last * (1 - band / 100) - half)
            return i.ticker + " sell limit " + fmt("%.2f", price) + " is more than " + band_text(band) +
                   "% under the last price " + fmt("%.2f", *last);
        if(i.side == "BUY" && price > *last * (1 + band / 100) + half)
            return i.ticker + " buy limit " + fmt("%.2f", price) + " is more than " + band_text(band) +
                   "% over the last price " + fmt("%.2f", *last);
    }
    return "";
}

// A target sell limit moved up to the average cost and to no more than band % under the last price
inline double safe_target(double price, Opt last, Opt avg_cost, double band) {
    // each floor rounded up at its own tick (a $0.95 target under a $1.0049 average cost: 1.01, not 1.0049 -> px 1.00)
    std::vector<double> floor = {price};
    auto up = [](double v) { double step = 1 / strategy::tick(v); return std::ceil(py_round(v * step, 6)) / step; };
    if(avg_cost && *avg_cost != 0.0) floor.push_back(up(*avg_cost));
    if(last && *last != 0.0) floor.push_back(up(*last * (1 - band / 100)));
    double mx = floor[0];
    for(double x : floor) if(x > mx) mx = x;
    return strategy::px(mx);
}

// Refusals on reject_storm_tickers distinct tickers within reject_storm_minutes: the reason, or ''
inline std::string reject_storm(const DayState &st, const std::string &now, const J &s) {
    double mins = sf(s, "reject_storm_minutes");
    std::string since = secs_iso(iso_secs(now) - mins * 60);
    std::set<std::string> tickers;
    for(const auto &r : st.rejects) {
        std::string t = py_truthy(get(r, "time")) ? py_str(get(r, "time")) : "";
        if(t >= since && py_truthy(get(r, "ticker"))) tickers.insert(py_str(get(r, "ticker")));
    }
    if(double(tickers.size()) >= sf(s, "reject_storm_tickers")) {
        std::string list;
        for(const auto &t : tickers) list += (list.empty() ? "" : ", ") + t;
        return "broker refused orders on " + std::to_string(tickers.size()) + " tickers in " + ss(s, "reject_storm_minutes") +
               " min (" + list + ")";
    }
    return "";
}

inline bool locked_out(const DayState &st, const std::string &ticker, const std::string &session) {
    const J *v = st.lockouts.find(ticker);
    if(!v) return false;
    return v->is_string() && v->get<std::string>() == (session.empty() ? "closed" : session);
}

}  // namespace risk
}  // namespace otr

#endif
