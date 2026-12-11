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

// virtual.h: the virtual broker in C++: a local simulated account the SIP trader trades in --mode virtual (a
// candidate core's default; the broker paper accounts stay with production). No broker API is ever called.
//
// The C++ production version of python/osa_sip/osa_sip/broker/virtual.py (the Python file stays the development
// version and the reference; its module notes describe the fill model in full). The account file, the order
// records, the fills and the 'virtual_miss' / 'virtual_edge_fill' / 'session_end_fill' ledger lines are the same
// byte for byte (cpp/osa_trader/virtual_parity.cpp drives both on the same scripts and bars).
//
//   account   trading/<api>/virtual/account.json: cash, unsettled (T+1), positions, shorts, margin, orders, last
//   fills     only from CLOSED 5 minute bars that started at or after the order was placed, stops and urgent exits
//             first; halt / reopen / low volume / wide spread / fast market / gap / limit queue (through or a seeded
//             touch) / volume participation / open-close factor / extended hours (session-ALL limits only, pessimistic)
//             / SSR; marketable orders pay half the spread proxy plus the slippage; a limit never fills past its price
//   the edge  an urgent exit no 5 minute bar of its session can fill fills on the 1 minute bars, and one still
//             working at its session's end fills at the last close less the slippage (never carried overnight)
//   refusals  at placement: a limit too far through the last price, over virtual_max_order_pct_adv of the average
//             daily volume, more than the cash, more than held, a short in a cash account / of a long / hard to borrow
//
//   holds     time_in_force DAY (the default: every SIP order) or GTC (works across days until filled, cancelled or
//             GTC_DAYS old); fill_from (a hold trader's watched stop fills from the bar that crossed it); one account per
//             TAM / FAM core (hold_account_path, the file's "owner" {model, core}: never opened by another owner or SIP)
//
// Times are naive US Eastern seconds (entry_discipline::naive_et); the clock is the trader's.

#ifndef OSA_TRADER_VIRTUAL_H
#define OSA_TRADER_VIRTUAL_H

#include <openssl/sha.h>
#include <unistd.h>

#include <cmath>
#include <cstdio>
#include <filesystem>
#include <fstream>
#include <functional>
#include <optional>
#include <set>
#include <sstream>
#include <string>
#include <vector>

#include "broker.h"
#include "mtf.h"
#include "pandas_lite.h"
#include "market_calendar.h"

namespace otr {
namespace virt {

namespace fs = std::filesystem;

inline const double BAR = 300, MINUTE = 60;
inline const double OPEN = 570 * 60, CLOSE = 960 * 60, EXT_END = 1200 * 60;     // seconds of the day
inline const double OPEN_BAR = 570 * 60, CLOSE_BAR = 955 * 60;
inline const double KEEP_DAYS = 10;
inline const double HALT_GAP = 15 * 60;
inline const int ATR_BARS = 14;
inline const double PRICE_BAND_PCT = 10.0;
inline const double GTC_DAYS = 90;          // a GTC order this many calendar days old is cancelled (expired)

// ---------------------------------------------------------------- times
inline long long day_of(double t) { return (long long)std::floor(t / 86400.0); }
inline double sod(double t) { return t - double(day_of(t)) * 86400.0; }
inline double at(long long day, double secs) { return double(day) * 86400.0 + secs; }
inline std::string iso_s(double t) { return secs_iso(t); }                       // isoformat(timespec='seconds')
inline std::string iso_m(double t) { return secs_iso(t).substr(0, 16); }         // isoformat(timespec='minutes')
inline std::string date_s(long long d) { return civil_date(d); }
// the day's regular close and extended end in seconds of the day: 16:00 / 20:00, or the early close (13:00 / 17:00)
// from the SIP manager's early_closes (market_calendar.h; review 11/20: a fixed 16:00 filled CORE orders after an
// early close as core bars)
inline const osacal::Closes &early_closes() { static const osacal::Closes c = osacal::from_env(); return c; }
inline double close_of(long long d) { return double(osacal::close_minute(date_s(d), early_closes())) * 60.0; }
inline double ext_end_of(long long d) { return close_of(d) + (EXT_END - CLOSE); }
inline bool in_core(double t) { double s = sod(t); return OPEN <= s && s < close_of(day_of(t)); }
inline double parse(const J &v) { return entry_discipline::naive_et(py_str(v)); }
inline int weekday(long long d) { return int(((d + 3) % 7 + 7) % 7); }          // Monday 0

inline double phase_end(double t) {
    long long d = day_of(t);
    double s = sod(t);
    if(s < OPEN) return at(d, OPEN);
    if(s < close_of(d)) return at(d, close_of(d));
    return at(d, ext_end_of(d));
}
inline double floor_bar(double t) {
    double f = std::floor(t);
    double minute = std::floor(f / 60.0);
    long long m = (long long)minute;
    return double(m - m % 5) * 60.0;
}
inline double ceil_bar(double t) {
    double f = floor_bar(t);
    return f == t ? f : f + BAR;
}
inline long long next_weekday(long long d) {
    d += 1;
    while(weekday(d) >= 5) d += 1;
    return d;
}
inline std::string session_of(const J &o) {
    return o.contains("support_trading_session") ? py_str(o["support_trading_session"]) : "CORE";
}
inline double session_end(double placed, const std::string &session) {
    long long d = day_of(placed);
    return at(d, session != "ALL" ? close_of(d) : ext_end_of(d));
}
// time_in_force(order): DAY (the default) or GTC
inline std::string time_in_force(const J &o) {
    std::string t = o.contains("time_in_force") && py_truthy(o["time_in_force"]) ? upper(py_str(o["time_in_force"])) : "DAY";
    return t == "GTC" ? "GTC" : "DAY";
}
// order_end: a DAY order expires at its session's end, a GTC one GTC_DAYS later (at that day's session end)
inline double order_end(const J &o) {
    double placed = parse(o["placed_at"]);
    if(time_in_force(o) == "GTC") return session_end(placed + GTC_DAYS * 86400.0, session_of(o));
    return session_end(placed, session_of(o));
}
// hold_account_path: a TAM / FAM core's own account, trading/<api>/virtual_<model>/account.json under the main root
// for the production core, trading/<api>/virtual/account.json under a dev core's root (cores/hold/<model>/<core>)
inline std::string hold_account_path(const std::string &root, const std::string &api, const std::string &model, bool production) {
    return root + "/trading/" + api + "/" + (production ? "virtual_" + model : std::string("virtual")) + "/account.json";
}
// Python's repr of an owner dict ({'model': 'tam', 'core': 'main'}) or 'SIP' for none
inline std::string owner_repr(const J &o) {
    if(!o.is_object() || o.empty()) return "SIP";
    std::string r = "{";
    bool first = true;
    for(auto it = o.begin(); it != o.end(); ++it) {
        r += (first ? "'" : ", '") + it.key() + "': " + (it->is_string() ? "'" + it->get<std::string>() + "'" : it->dump());
        first = false;
    }
    return r + "}";
}
inline bool same_owner(const J &a, const J &b) {
    bool an = !a.is_object() || a.empty(), bn = !b.is_object() || b.empty();
    if(an || bn) return an && bn;
    if(a.size() != b.size()) return false;
    for(auto it = a.begin(); it != a.end(); ++it) if(!b.contains(it.key()) || b[it.key()] != *it) return false;
    return true;
}

// _f: float(value) or None
inline Opt f_(const J &v) {
    if(v.is_number()) return v.get<double>();
    if(v.is_string()) { double d; if(reg::py_float_str(v.get<std::string>(), d)) return d; }
    return std::nullopt;
}
inline std::string cid_of(const J &o) { return o.contains("client_order_id") ? py_str(o["client_order_id"]) : ""; }
inline std::string side_of(const J &o) { return py_str(o["side"]); }

inline bool urgent_sell(const J &o) {
    std::string cid = cid_of(o);
    return side_of(o) == "SELL" && (cid.find("xsv") != std::string::npos || cid.find("flv") != std::string::npos);
}
inline bool urgent_cover(const J &o) {
    std::string cid = cid_of(o);
    return side_of(o) == "BUY" && (cid.find("xsv") != std::string::npos || cid.find("flv") != std::string::npos);
}
inline bool urgent(const J &o) { return urgent_sell(o) || urgent_cover(o); }
inline bool is_limit(const J &o) { return o.contains("order_type") && py_str(o["order_type"]) == "LIMIT"; }
inline bool sells(const J &o) { std::string s = side_of(o); return s == "SELL" || s == "SHORT"; }

inline double limit_clamp(const J &o, double price) {
    Opt limit = f_(get(o, "limit_price"));
    if(!is_limit(o) || !limit) return price;
    return sells(o) ? std::max(price, *limit) : std::min(price, *limit);
}
inline bool limit_reached(const J &o, double high, double low) {
    Opt limit = f_(get(o, "limit_price"));
    if(!is_limit(o) || !limit) return true;
    return sells(o) ? high >= *limit : low <= *limit;
}
inline double first_5m_bar(const J &o) {
    double placed = parse(o["placed_at"]);
    if(py_str(o["order_type"]) == "MARKET") return floor_bar(placed);
    double start = ceil_bar(placed);
    if(!in_core(start) && session_of(o) == "ALL" && urgent(o)) start += BAR;
    return start;
}
inline bool at_session_edge(const J &o) {
    double placed = parse(o["placed_at"]);
    double end = std::min(phase_end(placed), session_end(placed, session_of(o)));
    return urgent(o) && placed < end && first_5m_bar(o) >= end;
}

// chance: a deterministic draw in [0, 1) for one order and one bar (sha256 of "cid|isoformat")
inline double chance(const std::string &cid, double t) {
    std::string s = cid + "|" + iso_s(t);
    unsigned char d[SHA256_DIGEST_LENGTH];
    SHA256(reinterpret_cast<const unsigned char *>(s.data()), s.size(), d);
    unsigned long long v = 0;
    for(int i = 0; i < 8; i++) v = (v << 8) | d[i];
    return double(v) / 18446744073709551616.0;
}

// replay.price_rejection
inline std::string price_rejection(const J &o, const J &last_j, double band) {
    Opt limit = f_(get(o, "limit_price"));
    if(py_str(get(o, "order_type")) != "LIMIT" || !limit || !py_truthy(last_j) || band == 0) return "";
    double last = fnum(last_j, "last");
    char b[256], g[32];
    std::snprintf(g, sizeof g, "%g", band);
    std::string sym = py_str(get(o, "symbol"));
    if(py_str(o.at("side")) == "SELL" && *limit < last * (1 - band / 100)) {
        std::snprintf(b, sizeof b, "%s sell limit %.2f is more than %s%% under the last %.2f", sym.c_str(), *limit, g, last);
        return b;
    }
    if(py_str(o.at("side")) == "BUY" && *limit > last * (1 + band / 100)) {
        std::snprintf(b, sizeof b, "%s buy limit %.2f is more than %s%% over the last %.2f", sym.c_str(), *limit, g, last);
        return b;
    }
    return "";
}
// replay.ext_fill_price on the order as the virtual broker passes it (a SHORT as a SELL)
inline Opt ext_fill_price(const J &o, double bopen, long long bars_seen) {
    if(py_str(o["order_type"]) != "LIMIT" || session_of(o) != "ALL") return std::nullopt;
    Opt limit = f_(get(o, "limit_price"));
    if(!limit) return std::nullopt;
    if(urgent_sell(o)) return bars_seen >= 2 ? Opt(std::min(*limit, bopen)) : Opt();
    if(side_of(o) == "BUY") return bopen <= *limit ? Opt(*limit) : Opt();
    return bopen >= *limit ? Opt(*limit) : Opt();
}

// ---------------------------------------------------------------- the model's knobs (virtual_* trade settings)
struct Model {
    double slippage_pct = 0.05, fee_per_order = 0.0;
    bool margin = true;
    double short_margin_pct = 150.0, borrow_fee_pct = 3.0, participation_pct = 5.0, max_order_pct_adv = 1.0;
    double through_cents = 0.01, through_pct = 0.1, touch_fill_prob = 0.3, fast_range_atr = 2.0;
    double ext_liquidity_factor = 0.5, ext_slippage_mult = 2.0, spread_pct = 0.1, max_spread_pct = 3.0;
    double min_bar_volume = 100.0, open_close_factor = 0.5, ssr_drop_pct = 10.0;
    std::vector<std::string> hard_to_borrow;

    static Model from_settings(const J &s) {
        Model m;
        auto d = [&](const char *k, double &x) { std::string n = std::string("virtual_") + k; if(s.contains(n) && f_(s[n])) x = *f_(s[n]); };
        d("slippage_pct", m.slippage_pct); d("fee_per_order", m.fee_per_order);
        if(s.contains("virtual_margin")) m.margin = py_truthy(s["virtual_margin"]);
        d("short_margin_pct", m.short_margin_pct); d("borrow_fee_pct", m.borrow_fee_pct);
        d("participation_pct", m.participation_pct); d("max_order_pct_adv", m.max_order_pct_adv);
        d("through_cents", m.through_cents); d("through_pct", m.through_pct); d("touch_fill_prob", m.touch_fill_prob);
        d("fast_range_atr", m.fast_range_atr); d("ext_liquidity_factor", m.ext_liquidity_factor);
        d("ext_slippage_mult", m.ext_slippage_mult); d("spread_pct", m.spread_pct); d("max_spread_pct", m.max_spread_pct);
        d("min_bar_volume", m.min_bar_volume); d("open_close_factor", m.open_close_factor); d("ssr_drop_pct", m.ssr_drop_pct);
        if(s.contains("virtual_hard_to_borrow") && s["virtual_hard_to_borrow"].is_array())
            for(const auto &x : s["virtual_hard_to_borrow"]) m.hard_to_borrow.push_back(py_str(x));
        return m;
    }
};

struct Ctx {
    double open = 0, high = 0, low = 0, close = 0, volume = 0;
    Opt prev_close;
    bool core = false, halt = false, volume_known = false, reopen = false, fast = false, ssr = false, up_bar = false;
    double factor = 1, spread_pct = 0;
    long long capacity = 0;
};

// a fill price, or no price yet, or a miss reason
struct Price {
    Opt price;
    std::string miss;
};

// ---------------------------------------------------------------- the broker
class VirtualBroker : public broker::Broker {
public:
    using Bars = std::function<std::optional<mtf::TB>(const std::string &)>;
    using Clock = std::function<double()>;          // naive US Eastern seconds

    VirtualBroker(const std::string &path, double cash, Bars bars, Clock clock, Model model,
                  const std::string &ledger_dir = "", Bars bars1m = nullptr, double band = PRICE_BAND_PCT,
                  const J &owner = J())
        : path_(path), bars_fn_(std::move(bars)), bars1m_fn_(std::move(bars1m)), clock_(std::move(clock)),
          m_(std::move(model)), band_(band), ledger_dir_(ledger_dir) {
        slippage_ = m_.slippage_pct / 100;
        fee_ = m_.fee_per_order;
        short_margin_ = std::max(m_.short_margin_pct, 100.0) / 100;
        borrow_fee_ = m_.borrow_fee_pct / 100;
        std::error_code ec;
        if(fs::exists(path_, ec)) {
            std::ifstream f(path_);
            std::stringstream ss;
            ss << f.rdbuf();
            if(!reg::loads(ss.str(), st_) || !st_.is_object())
                throw broker::BrokerError("cannot read the virtual account " + path_ + ": not valid JSON");
        } else {
            st_ = J::object();
            st_["created"] = iso_s(now());
            st_["start_cash"] = double(cash);
            st_["cash"] = double(cash);
            st_["unsettled"] = J::array();
            st_["positions"] = J::object();
            st_["orders"] = J::object();
            st_["last"] = J::object();
            st_["margin"] = m_.margin;
            st_["shorts"] = J::object();
            if(owner.is_object() && !owner.empty()) st_["owner"] = owner;     // a hold core's account; SIP's carry no owner
            save();
        }
        J have = st_.contains("owner") ? st_["owner"] : J();
        if(!same_owner(have, owner))
            throw broker::BrokerError("virtual account " + path_ + " belongs to " + owner_repr(have) + ", not " + owner_repr(owner) +
                                      ": accounts are never pooled across cores and models");
        if(!st_.contains("margin")) st_["margin"] = m_.margin;
        if(!st_.contains("shorts")) st_["shorts"] = J::object();
    }

    J calls = J::array();
    const J &state() const { return st_; }
    void clear_bars() { bars_.clear(); }           // a new pass reads the bars again (the hold trader's replay)

    // ---- the broker interface ----
    J account_id() override { return "VIRTUAL (" + path_ + ")"; }
    J account_type() override { return py_truthy(st_["margin"]) ? "MARGIN" : "CASH"; }
    void update_prices(const J &prices) {
        if(prices.is_object()) for(auto it = prices.begin(); it != prices.end(); ++it) if(py_truthy(*it)) st_["last"][it.key()] = *it;
        sync();
    }
    J settled_cash() override {
        sync();
        return py_round(cash(), 2);
    }
    J cash_balances() override {
        sync();
        std::vector<double> amounts;
        for(const auto &u : st_["unsettled"]) amounts.push_back(fnum(u["amount"], "amount"));
        double unsettled = amounts.empty() ? 0.0 : py_round(reg::py_sum(amounts), 2);
        J r = J::object();
        r["settled"] = py_round(cash(), 2);
        r["unsettled"] = amounts.empty() ? J(0) : J(unsettled);      // round(sum([]), 2) is the int 0
        r["cash_balance"] = py_round(cash() + unsettled, 2);
        return r;
    }
    J positions() override {
        sync();
        J out = J::object();
        for(auto it = st_["positions"].begin(); it != st_["positions"].end(); ++it)
            if(fnum((*it)["shares"], "shares") > 0) out[it.key()] = (*it)["shares"];
        return out;
    }
    J short_positions() {
        sync();
        J out = J::object();
        for(auto it = st_["shorts"].begin(); it != st_["shorts"].end(); ++it)
            if(fnum((*it)["shares"], "shares") > 0) out[it.key()] = (*it)["shares"];
        return out;
    }
    J preview(const J &orders, const J &) override {
        J ids = J::array();
        for(const auto &o : orders) ids.push_back(o["client_order_id"]);
        calls.push_back(J::array({"preview", ids}));
        return {{"ok", true}};
    }
    J place(const J &orders, const J &combo) override {
        J ids = J::array();
        for(const auto &o : orders) ids.push_back(o["client_order_id"]);
        calls.push_back(J::array({"place", ids}));
        sync();
        double t = now();
        for(const auto &o : orders) {
            std::string cid = py_str(o["client_order_id"]), sym = py_str(o["symbol"]), side = side_of(o);
            if(st_["orders"].contains(cid))
                throw broker::BrokerError("place: duplicate client_order_id " + cid, J(417), "DUPLICATE");
            J as = o;
            if(side == "SHORT") as["side"] = "SELL";
            std::string reason = price_rejection(as, get(st_["last"], sym), band_);
            if(!reason.empty()) throw broker::BrokerError("place: " + reason, J(417), "OPENAPI_ORDER_RISK_RULE_PRICE_AGGRESSIVE");
            long long qty = (long long)fnum(o["quantity"], "quantity");
            if(m_.max_order_pct_adv > 0) {
                Opt adv = average_daily_volume(sym, day_of(t));
                if(adv && *adv != 0 && double(qty) > *adv * m_.max_order_pct_adv / 100)
                    throw broker::BrokerError("place: " + py_str(o["quantity"]) + " " + sym + " is over " + fmt_g(m_.max_order_pct_adv) +
                                              "% of its average daily volume " + fmt_commas_0f(*adv), J(417), "ORDER_SIZE_EXCEEDS_ADV");
            }
            if(side == "SHORT") {
                if(!py_truthy(st_["margin"]))
                    throw broker::BrokerError("place: short " + sym + ": the virtual account is a cash account (no margin, no shorts)", J(417), "SHORT_NOT_ALLOWED");
                for(const auto &h : m_.hard_to_borrow)
                    if(upper(h) == sym) throw broker::BrokerError("place: short " + sym + ": hard to borrow", J(417), "HARD_TO_BORROW");
                if(held_shares(sym) > 0)
                    throw broker::BrokerError("place: short " + sym + " while the account holds it long", J(417), "SHORT_NOT_ALLOWED");
            } else if(side == "BUY" && st_["shorts"].contains(sym)) {
                long long s = (long long)fnum(st_["shorts"][sym]["shares"], "shares");
                if(qty > s)
                    throw broker::BrokerError("place: cover " + py_str(o["quantity"]) + " " + sym + ", virtual account is short " + std::to_string(s), J(417), "INSUFFICIENT_POSITION");
            } else if(side == "SELL") {
                long long h = held_shares(sym);
                if(qty > h)
                    throw broker::BrokerError("place: sell " + py_str(o["quantity"]) + " " + sym + ", virtual account holds " + std::to_string(h), J(417), "INSUFFICIENT_POSITION");
            } else if(side != "BUY") {
                throw broker::BrokerError("place: unknown side " + side, J(417), "INVALID_SIDE");
            }
            if(o.contains("time_in_force") && py_truthy(o["time_in_force"])) {
                std::string tif = upper(py_str(o["time_in_force"]));
                if(tif != "DAY" && tif != "GTC")
                    throw broker::BrokerError("place: time_in_force " + py_str(o["time_in_force"]) + " is not DAY or GTC", J(417), "INVALID_TIME_IN_FORCE");
            }
        }
        std::vector<double> costs;
        for(const auto &o : orders) costs.push_back(cost(o));
        double needs = reg::py_sum(costs);
        if(needs != 0 && needs > cash() - reserved() + 1e-6)
            throw broker::BrokerError("place: virtual buying power " + fmt("%.2f", cash() - reserved()) + " under " + fmt("%.2f", needs),
                                      J(417), "INSUFFICIENT_BUYING_POWER");
        for(const auto &o : orders) {
            J r = o;
            r["combo"] = combo;
            r["status"] = "SUBMITTED";
            r["filled_qty"] = 0;
            r["filled_price"] = nullptr;
            r["placed_at"] = iso_s(t);
            double checked = py_str(o["order_type"]) == "MARKET" ? floor_bar(t) : ceil_bar(t);
            if(o.contains("fill_from") && py_truthy(o["fill_from"]))      // the hold trader's watched stop: from the bar that crossed it
                checked = std::min(checked, floor_bar(parse(J(py_str(o["fill_from"]).substr(0, 19)))));
            r["checked_from"] = iso_s(checked);
            st_["orders"][py_str(o["client_order_id"])] = r;
        }
        instant_fills(orders, t);
        save();
        std::string first = py_str(orders[0]["client_order_id"]);
        return {{"client_order_id", first}, {"order_id", "VIRT-" + first}};
    }
    J replace(const std::string &cid, const J &quantity, const J &limit_price, const J &stop_price) override {
        calls.push_back(J::array({"replace", cid}));
        sync();
        if(!st_["orders"].contains(cid) || !working(st_["orders"][cid]))
            throw broker::BrokerError("replace: order " + cid + " is not working", J(417), "ORDER_NOT_WORKING");
        J &o = st_["orders"][cid];
        if(!quantity.is_null()) o["quantity"] = std::to_string((long long)fnum(quantity, "quantity"));
        // under $1 to 4 decimals, as placement (planner::price_text) and broker.h's replace: %.2f moved a 0.4567 stop to 0.46
        auto ptxt = [](double v) { return fmt(std::fabs(v) < 1 ? "%.4f" : "%.2f", v); };
        if(!limit_price.is_null()) o["limit_price"] = ptxt(fnum(limit_price, "limit_price"));
        if(!stop_price.is_null()) o["stop_price"] = ptxt(fnum(stop_price, "stop_price"));
        std::string c = iso_s(ceil_bar(now()));
        if(c > py_str(o["checked_from"])) o["checked_from"] = c;
        save();
        return {{"client_order_id", cid}};
    }
    J cancel(const std::string &cid) override {
        calls.push_back(J::array({"cancel", cid}));
        sync();
        if(st_["orders"].contains(cid) && working(st_["orders"][cid])) {
            J &o = st_["orders"][cid];
            o["status"] = "CANCELLED";
            o["done_at"] = iso_s(now());
            save();
        }
        return {{"client_order_id", cid}};
    }
    J order(const std::string &cid) override {
        sync();
        if(!st_["orders"].contains(cid)) return J::object();
        return detail(cid, st_["orders"][cid]);
    }
    J open_order_map() {
        sync();
        J out = J::object();
        for(auto it = st_["orders"].begin(); it != st_["orders"].end(); ++it) if(working(*it)) out[it.key()] = detail(it.key(), *it);
        return out;
    }
    J check_lines(const std::string &) {
        J c = cash_balances();
        J held = positions(), shorts = short_positions();
        auto listing = [](const J &m) {
            std::vector<std::string> keys;
            for(auto it = m.begin(); it != m.end(); ++it) keys.push_back(it.key());
            std::sort(keys.begin(), keys.end());
            std::string s;
            for(auto &k : keys) s += (s.empty() ? "" : ", ") + k + " " + py_str(m[k]);
            return s.empty() ? std::string("-") : s;
        };
        return J::array({"  virtual account " + path_ + ": created " + py_str(st_["created"]) + ", start cash " +
                             fmt("%.2f", fnum(st_["start_cash"], "start_cash")) + ", " + (py_truthy(st_["margin"]) ? "margin" : "cash") + " account",
                         "  settled " + fmt("%.2f", fnum(c["settled"], "s")) + ", unsettled " + fmt("%.2f", fnum(c["unsettled"], "u")) + ", " +
                             std::to_string(held.size()) + " long: " + listing(held) + ", " + std::to_string(shorts.size()) + " short: " + listing(shorts)});
    }
    // the extras the trader reaches through call()
    J call(const std::string &name, const J &args) override {
        if(name == "has") {
            const J &n = get(args, "name");
            for(const char *k : {"update_prices", "open_order_map", "short_positions", "check_lines", "average_daily_volume", "model"})
                if(n == J(k)) return true;
            return false;
        }
        if(name == "update_prices") { update_prices(get(args, "prices")); return J(); }
        if(name == "open_order_map") return open_order_map();
        if(name == "short_positions") return short_positions();
        if(name == "check_lines") return check_lines(py_str(get(args, "mode")));
        if(name == "average_daily_volume") {          // (ticker | symbol, day | today as YYYY-MM-DD)
            std::string sym = args.contains("ticker") ? py_str(args["ticker"]) : py_str(get(args, "symbol"));
            std::string d = args.contains("day") ? py_str(args["day"]) : py_str(get(args, "today"));
            Opt a = average_daily_volume(sym, day_of(entry_discipline::naive_et(d.substr(0, 10) + "T12:00:00")));
            return a ? J(*a) : J();
        }
        if(name == "attr" && get(args, "name") == J("model")) {         // the knobs the trader reads (liquidity_reason)
            J m = J::object();
            m["max_order_pct_adv"] = m_.max_order_pct_adv;
            m["participation_pct"] = m_.participation_pct;
            m["margin"] = m_.margin;
            return m;
        }
        return Broker::call(name, args);
    }

    // The average volume of the full days before today in the loaded bars
    Opt average_daily_volume(const std::string &sym, long long today) {
        const mtf::TB &b = bars_for(sym);
        if(b.empty()) return std::nullopt;
        std::vector<long long> days;
        std::vector<double> sums;
        for(size_t i = 0; i < b.size(); i++) {
            long long d = day_of(b.t[i]);
            if(d >= today) continue;
            if(days.empty() || days.back() != d) {
                auto it = std::find(days.begin(), days.end(), d);
                if(it == days.end()) { days.push_back(d); sums.push_back(0.0); it = days.end() - 1; }
                size_t k = size_t(it - days.begin());
                if(b.v[i] == b.v[i]) sums[k] += b.v[i];
            } else if(b.v[i] == b.v[i]) {
                sums.back() += b.v[i];
            }
        }
        if(sums.empty()) return std::nullopt;
        return np_sum(sums) / double(sums.size());
    }

private:
    std::string path_;
    Bars bars_fn_, bars1m_fn_;
    Clock clock_;
    Model m_;
    double band_;
    std::string ledger_dir_;
    double slippage_ = 0, fee_ = 0, short_margin_ = 1.5, borrow_fee_ = 0.03;
    J st_;
    std::map<std::string, mtf::TB> bars_;

    double now() { return clock_ ? clock_() : 0.0; }
    double cash() const { return fnum(st_["cash"], "cash"); }
    static bool working(const J &o) { std::string s = py_str(o["status"]); return s == "SUBMITTED" || s == "PARTIAL_FILLED"; }
    long long held_shares(const std::string &sym) const {
        if(!st_["positions"].contains(sym)) return 0;
        const J &p = st_["positions"][sym];
        return p.contains("shares") ? (long long)fnum(p["shares"], "shares") : 0;
    }
    static long long qty_of(const J &o) { return (long long)fnum(o["quantity"], "quantity"); }
    static long long filled_of(const J &o) {
        const J &f = get(o, "filled_qty");
        return py_truthy(f) ? (long long)fnum(f, "filled_qty") : 0;
    }
public:     // the hold trader reads an order of the just-synced account (hold_trader.h)
    J detail(const std::string &cid, const J &o) const {
        J r = J::object();
        r["status"] = o["status"];
        r["filled_qty"] = o["filled_qty"];
        r["filled_price"] = o["filled_price"];
        r["order_id"] = "VIRT-" + cid;
        return r;
    }
private:

    void save() {
        double t = now();
        J &orders = st_["orders"];
        std::vector<std::string> drop;
        for(auto it = orders.begin(); it != orders.end(); ++it)
            if(!working(*it) && t - parse((*it)["placed_at"]) > KEEP_DAYS * 86400.0) drop.push_back(it.key());
        for(auto &k : drop) orders.erase(k);
        fs::path p(path_);
        fs::create_directories(p.parent_path());
        std::string tmpl = (p.parent_path() / ".account.XXXXXX.tmp").string();
        std::vector<char> buf(tmpl.begin(), tmpl.end());
        buf.push_back(0);
        int fd = mkstemps(buf.data(), 4);
        if(fd < 0) throw broker::BrokerError("cannot write the virtual account " + path_);
        std::string text;
        reg::dump_value(text, st_, 0, false);       // json.dump(state, indent=1)
        size_t done = 0;
        while(done < text.size()) {
            ssize_t n = ::write(fd, text.data() + done, text.size() - done);
            if(n <= 0) { ::close(fd); ::unlink(buf.data()); throw broker::BrokerError("cannot write the virtual account " + path_); }
            done += size_t(n);
        }
        ::close(fd);
        if(::rename(buf.data(), path_.c_str()) != 0) { ::unlink(buf.data()); throw broker::BrokerError("cannot write the virtual account " + path_); }
    }

    void ledger_line(const std::string &event, double t, const J &fields) {
        if(ledger_dir_.empty()) return;
        try {
            std::string path = ledger_dir_ + "/" + date_s(day_of(t)) + ".jsonl";
            J rec = J::object();
            rec["time"] = iso_s(now());
            rec["event"] = event;
            for(auto it = fields.begin(); it != fields.end(); ++it) rec[it.key()] = it.value();
            fs::create_directories(fs::path(path).parent_path());
            std::string line = dumps_compact(rec) + "\n";
            FILE *f = std::fopen(path.c_str(), "a+b");
            if(!f) return;
            if(std::fseek(f, 0, SEEK_END) == 0 && std::ftell(f) > 0) {
                std::fseek(f, -1, SEEK_END);
                if(std::fgetc(f) != '\n') line = "\n" + line;
                std::fseek(f, 0, SEEK_END);
            }
            std::fwrite(line.data(), 1, line.size(), f);
            std::fclose(f);
        } catch(const std::exception &) {
        }
    }

    void charge_borrow(double t) {
        for(auto it = st_["shorts"].begin(); it != st_["shorts"].end(); ++it) {
            J &s = *it;
            long long nights = day_of(t) - day_of(entry_discipline::naive_et(py_str(s["charged"]) + "T00:00:00"));
            if(nights > 0) {
                const J &lp = get(st_["last"], it.key());
                double price = py_truthy(lp) ? fnum(lp, "last") : fnum(s["proceeds"], "p") / fnum(s["shares"], "s");
                double fee = py_round(borrow_fee_ / 360 * fnum(s["shares"], "s") * price * double(nights), 2);
                st_["cash"] = py_round(cash() - fee, 2);
                double prior = s.contains("borrow_fees") ? fnum(s["borrow_fees"], "b") : 0.0;
                s["borrow_fees"] = py_round(prior + fee, 2);
                s["charged"] = date_s(day_of(t));
            }
        }
    }
    void settle(double t) {
        charge_borrow(t);
        J keep = J::array();
        for(const auto &u : st_["unsettled"]) {
            if(day_of(entry_discipline::naive_et(py_str(u["settles"]) + "T00:00:00")) <= day_of(t))
                st_["cash"] = py_round(cash() + fnum(u["amount"], "amount"), 2);
            else
                keep.push_back(u);
        }
        st_["unsettled"] = keep;
    }

    const mtf::TB &bars_for(const std::string &sym) {
        auto it = bars_.find(sym);
        if(it != bars_.end()) return it->second;
        mtf::TB keep;
        if(bars_fn_) {
            try {
                auto got = bars_fn_(sym);
                if(got && !got->empty()) keep = sorted(*got);
            } catch(const std::exception &) {
            }
        }
        return bars_[sym] = keep;
    }
    mtf::TB bars1m(const std::string &sym) {
        if(!bars1m_fn_) return mtf::TB();
        try {
            auto got = bars1m_fn_(sym);
            if(got && !got->empty()) return sorted(*got);
        } catch(const std::exception &) {
        }
        return mtf::TB();
    }
    static mtf::TB sorted(const mtf::TB &b) {
        std::vector<size_t> idx(b.size());
        for(size_t i = 0; i < idx.size(); i++) idx[i] = i;
        std::stable_sort(idx.begin(), idx.end(), [&](size_t x, size_t y) { return b.t[x] < b.t[y]; });
        mtf::TB r;
        for(size_t i : idx) r.push(b.t[i], b.o[i], b.h[i], b.l[i], b.c[i], b.v[i]);
        return r;
    }

    void miss(J &o, const std::string &reason, double t) {
        if(!o.contains("misses") || !o["misses"].is_object()) o["misses"] = J::object();
        J &ms = o["misses"];
        bool first = !ms.contains(reason);
        ms[reason] = (first ? 0LL : ms[reason].get<long long>()) + 1;
        if(first)
            ledger_line("virtual_miss", t, J{{"client_order_id", o["client_order_id"]}, {"ticker", o["symbol"]}, {"reason", reason}, {"bar", iso_m(t)}});
    }

    std::vector<std::string> order_keys() const {
        std::vector<std::string> k;
        for(auto it = st_["orders"].begin(); it != st_["orders"].end(); ++it) k.push_back(it.key());
        return k;
    }

    // ---- the fill pass ----
    void sync() {
        double t = now();
        settle(t);
        std::set<std::string> syms;
        for(auto it = st_["orders"].begin(); it != st_["orders"].end(); ++it) if(working(*it)) syms.insert(py_str((*it)["symbol"]));
        for(const auto &s : syms) fill_symbol(s, t);
        for(const auto &k : order_keys()) {
            J &o = st_["orders"][k];
            if(!working(o)) continue;
            double placed = parse(o["placed_at"]);
            double end = order_end(o);
            if(t >= end) {
                if(urgent(o) && placed < end && session_end_fill(o, end)) continue;
                o["status"] = "CANCELLED";
                o["done_at"] = iso_s(end);
                o["note"] = time_in_force(o) == "GTC" ? "expired (GTC)" : "expired (DAY)";
            }
        }
        save();
    }

    // Instant fills (<core data root>/etc/virtual_instant_fill.on, personal 11/25: "if this is virtual there should be no
    // delay"): a marketable order (MARKET, a buy limit at or over the last price, a sell limit at or under it) fills
    // when it is placed, at the last price with the spread and slippage, instead of on the next closed 5 minute bar.
    // Other orders (a dip limit, a stop) still fill on the bars. No file: unchanged.
    static bool instant_fill_on() {
        const char *d = std::getenv("OSAdata");
        struct stat st;
        return d && ::stat((std::string(d) + "/etc/virtual_instant_fill.on").c_str(), &st) == 0;
    }
    void instant_fills(const J &orders, double t) {
        if(!instant_fill_on()) return;
        for(const auto &o0 : orders) {
            std::string cid = py_str(o0["client_order_id"]), sym = py_str(o0["symbol"]);
            if(!st_["orders"].contains(cid)) continue;
            Opt last = f_(get(st_["last"], sym));
            if(!last || *last <= 0) continue;
            std::string kind = py_str(o0["order_type"]), side = side_of(o0);
            Opt limit = f_(get(o0, "limit_price"));
            bool buy = side == "BUY";
            bool marketable = kind == "MARKET" || (kind == "LIMIT" && limit && (buy ? *limit >= *last : *limit <= *last));
            if(!marketable) continue;
            bool core = in_core(t);
            double w = worse(core);
            double price = buy ? *last * (1 + w) : *last * (1 - w);
            if(limit && kind == "LIMIT") price = buy ? std::min(price, *limit) : std::max(price, *limit);
            price = py_round(price, *last < 1 ? 4 : 2);
            long long qty = (long long)fnum(o0["quantity"], "quantity");
            bool cover = buy && st_["shorts"].contains(sym);
            J &o = st_["orders"][cid];
            fill(o, qty, price, t, cover);
            o["note"] = "instant fill at the last price";
        }
        for(auto &bo : pending_brackets_) {
            std::string bcid = py_str(bo["client_order_id"]);
            if(st_["orders"].contains(bcid) && working(st_["orders"][bcid])) st_["orders"][bcid]["quantity"] = bo["quantity"];
            else st_["orders"][bcid] = bo;
        }
        pending_brackets_.clear();
    }
    std::vector<J> pending_brackets_;           // bracket stops queued by fill() for the current bar
    void fill_symbol(const std::string &symbol, double t_now) {
        for(const auto &k : order_keys()) {
            J &o = st_["orders"][k];
            if(py_str(o["symbol"]) == symbol && working(o) && at_session_edge(o)) edge_fill(o, t_now);
        }
        std::vector<std::string> mine;
        for(const auto &k : order_keys()) {
            const J &o = st_["orders"][k];
            if(py_str(o["symbol"]) == symbol && working(o)) mine.push_back(k);
        }
        const mtf::TB &bars = bars_for(symbol);
        if(bars.empty() || mine.empty()) return;
        double first = 1e300;
        for(auto &k : mine) first = std::min(first, parse(st_["orders"][k]["checked_from"]));
        std::vector<size_t> closed;
        for(size_t i = 0; i < bars.size(); i++) if(bars.t[i] >= first && bars.t[i] + BAR <= t_now) closed.push_back(i);
        Opt pc = prior_close(bars, day_of(t_now));
        for(size_t i : closed) {
            double t = bars.t[i];
            std::vector<std::string> live;
            for(const auto &k : order_keys()) {
                const J &o = st_["orders"][k];
                if(py_str(o["symbol"]) == symbol && working(o) && parse(o["checked_from"]) <= t &&
                   t < order_end(o))
                    live.push_back(k);
            }
            if(live.empty()) continue;
            Ctx ctx = bar_context(bars, i, pc);
            long long capacity = ctx.capacity;
            std::vector<std::string> ordered = live;
            std::stable_sort(ordered.begin(), ordered.end(), [&](const std::string &x, const std::string &y) {
                auto key = [&](const std::string &c) {
                    const J &o = st_["orders"][c];
                    return py_str(o["order_type"]) != "STOP_LOSS" && !urgent_sell(o) && !urgent_cover(o);
                };
                return !key(x) && key(y);
            });
            for(const auto &k : ordered) {
                J &o = st_["orders"][k];
                if(working(o)) try_fill(o, ctx, t, capacity);
            }
            for(auto &bo : pending_brackets_) {       // the bracket stops of this bar's entry fills (a new fill: its size)
                std::string bcid = py_str(bo["client_order_id"]);
                if(st_["orders"].contains(bcid) && working(st_["orders"][bcid])) st_["orders"][bcid]["quantity"] = bo["quantity"];
                else st_["orders"][bcid] = bo;
            }
            pending_brackets_.clear();
            for(const auto &k : live) {
                J &o = st_["orders"][k];
                if(working(o)) o["checked_from"] = iso_s(t + BAR);
            }
        }
        for(auto &bo : pending_brackets_) {           // an edge fill's bracket stop (no closed bar after it yet)
            std::string bcid = py_str(bo["client_order_id"]);
            if(st_["orders"].contains(bcid) && working(st_["orders"][bcid])) st_["orders"][bcid]["quantity"] = bo["quantity"];
            else st_["orders"][bcid] = bo;
        }
        pending_brackets_.clear();
    }

    double worse(bool core) const { return m_.spread_pct / 2 / 100 + slippage_ * (core ? 1.0 : m_.ext_slippage_mult); }

    double edge_price(const J &o, double base, bool core, bool limit_bound = true) const {
        Opt limit = f_(get(o, "limit_price"));
        bool s = sells(o);
        if(limit_bound && limit && is_limit(o)) base = s ? std::min(*limit, base) : std::max(*limit, base);
        double w = worse(core);
        double price = s ? base * (1 - w) : base * (1 + w);
        return py_round(limit_bound ? limit_clamp(o, price) : price, 4);
    }

    bool edge_fill(J &o, double t_now) {
        mtf::TB m1 = bars1m(py_str(o["symbol"]));
        if(m1.empty()) return false;
        double placed = parse(o["placed_at"]);
        double end = std::min(phase_end(placed), session_end(placed, session_of(o)));
        double first = (std::floor(placed) == placed && std::fmod(placed, 60.0) == 0) ? placed : std::floor(placed / 60.0) * 60.0 + MINUTE;
        for(size_t i = 0; i < m1.size(); i++) {
            double t = m1.t[i];
            if(t < first || t + MINUTE > t_now || t >= end) continue;
            bool core = in_core(t);
            if(core && m1.v[i] <= 0) continue;
            if(!limit_reached(o, m1.h[i], m1.l[i])) continue;
            long long qty = qty_of(o) - filled_of(o);
            double price = edge_price(o, m1.o[i], core);
            std::string sym = py_str(o["symbol"]);
            fill(o, qty, price, t, side_of(o) == "BUY" && st_["shorts"].contains(sym));
            o["done_at"] = iso_s(t + MINUTE);
            o["note"] = "session edge: 1 minute fill";
            ledger_line("virtual_edge_fill", t, J{{"client_order_id", o["client_order_id"]}, {"ticker", o["symbol"]}, {"source", "1m"},
                                                  {"bar", iso_m(t)}, {"price", price}, {"shares", qty}});
            return true;
        }
        return false;
    }

    bool session_end_fill(J &o, double end) {
        Opt base;
        std::string source;
        Opt bar;
        std::string sym = py_str(o["symbol"]);
        mtf::TB m1 = bars1m(sym);
        const mtf::TB &m5 = bars_for(sym);
        for(int pass = 0; pass < 2 && !base; pass++) {
            const mtf::TB &frame = pass == 0 ? m1 : m5;
            if(frame.empty()) continue;
            Opt last_close, last_t;
            for(size_t i = 0; i < frame.size(); i++)
                if(frame.t[i] < end && day_of(frame.t[i]) == day_of(end)) { last_close = frame.c[i]; last_t = frame.t[i]; }
            if(last_close) { base = *last_close; source = pass == 0 ? "1m" : "5m"; bar = last_t; }
        }
        if(!base && py_truthy(get(st_["last"], sym))) { base = fnum(st_["last"][sym], "last"); source = "last price"; }
        if(!base || *base == 0) return false;
        double price = edge_price(o, *base, in_core(end - MINUTE), false);
        long long qty = qty_of(o) - filled_of(o);
        fill(o, qty, price, end - BAR, side_of(o) == "BUY" && st_["shorts"].contains(sym));
        std::string stt = py_str(o["status"]);
        if(!working(o) && stt != "CANCELLED") {
            o["done_at"] = iso_s(end);
            o["note"] = "session_end_fill";
        }
        ledger_line("session_end_fill", end - MINUTE, J{{"client_order_id", o["client_order_id"]}, {"ticker", o["symbol"]}, {"source", source},
                                                       {"base", *base}, {"price", price}, {"shares", qty},
                                                       {"bar", bar ? J(iso_m(*bar)) : J()}, {"session_end", iso_m(end)}});
        std::fprintf(stderr, "%s: %s still working at the session end %s: filled at %.4f (last %s close %.4f less slippage)\n",
                     sym.c_str(), py_str(o["client_order_id"]).c_str(), iso_m(end).substr(11).c_str(), price, source.c_str(), *base);
        return true;
    }

    static Opt prior_close(const mtf::TB &b, long long day) {
        Opt out;
        for(size_t i = 0; i < b.size(); i++) {
            if(day_of(b.t[i]) < day && in_core(b.t[i])) out = b.c[i];
        }
        return out;
    }

    Ctx bar_context(const mtf::TB &b, size_t i, Opt pc) const {
        Ctx c;
        double t = b.t[i];
        c.open = b.o[i]; c.high = b.h[i]; c.low = b.l[i]; c.close = b.c[i];
        double v = b.v[i];
        c.volume = v;
        double s = sod(t);
        c.core = in_core(t);
        bool same_session = false;
        Opt prev_v;
        double prev_t = 0;
        if(i > 0) {
            prev_t = b.t[i - 1];
            prev_v = b.v[i - 1];
            c.prev_close = b.c[i - 1];
            same_session = day_of(prev_t) == day_of(t) && (in_core(prev_t) == c.core);
        }
        c.reopen = c.core && ((prev_v && *prev_v == 0 && v > 0 && same_session) || (same_session && t - prev_t >= HALT_GAP));
        std::vector<double> ranges;
        for(size_t j = i > size_t(ATR_BARS) ? i - ATR_BARS : 0; j < i; j++) ranges.push_back(b.h[j] - b.l[j]);
        Opt atr;
        if(ranges.size() >= 5) {
            Col r;
            for(double x : ranges) if(x == x) r.push_back(x);
            atr = r.empty() ? NaN : np_sum(r) / double(r.size());
        }
        double rng = c.high - c.low;
        c.factor = (c.core ? 1.0 : m_.ext_liquidity_factor) * ((s == OPEN_BAR || s == close_of(day_of(t)) - BAR) ? m_.open_close_factor : 1.0);
        bool known = c.core || v > 0;
        c.volume_known = known;
        if(known) {
            c.capacity = (long long)std::floor(v * m_.participation_pct / 100 * c.factor);
        } else {
            std::vector<double> reg;
            for(size_t j = 0; j < b.size(); j++) {
                if(in_core(b.t[j]) && b.v[j] > 0) reg.push_back(b.v[j]);
            }
            if(reg.empty()) c.capacity = 1000000000LL;
            else {
                std::sort(reg.begin(), reg.end());
                size_t n = reg.size();
                double med = n % 2 ? reg[n / 2] : (reg[n / 2 - 1] + reg[n / 2]) / 2.0;
                c.capacity = (long long)std::floor(med * m_.participation_pct / 100 * c.factor);
            }
        }
        bool thin = known && v < m_.min_bar_volume * 5;
        c.spread_pct = (thin && c.close != 0) ? rng / c.close * 100 : m_.spread_pct;
        double day_low = NaN;
        for(size_t j = 0; j <= i; j++)
            if(day_of(b.t[j]) == day_of(t) && b.l[j] == b.l[j]) day_low = (day_low != day_low) ? b.l[j] : std::min(day_low, b.l[j]);
        c.ssr = pc && day_low <= *pc * (1 - m_.ssr_drop_pct / 100);
        c.up_bar = c.close > c.open;
        c.halt = known && v <= 0;
        c.fast = atr && *atr > 0 && rng > m_.fast_range_atr * *atr;
        return c;
    }

    double through(double price) const { return std::max(m_.through_cents, price * m_.through_pct / 100); }

    void try_fill(J &o, const Ctx &ctx, double t, long long &capacity) {
        std::string kind = py_str(o["order_type"]), side = side_of(o), sym = py_str(o["symbol"]);
        bool cover = side == "BUY" && st_["shorts"].contains(sym);
        bool marketable = kind == "MARKET" || kind == "STOP_LOSS" || urgent_sell(o) || urgent_cover(o);
        bool entry = (side == "BUY" && !cover) || side == "SHORT";
        if(!ctx.core) o["_ext_bars"] = (o.contains("_ext_bars") ? o["_ext_bars"].get<long long>() : 0LL) + 1;
        if(ctx.halt) return miss(o, "halt", t);
        if(ctx.volume_known && ctx.volume < m_.min_bar_volume) return miss(o, "low_volume", t);
        if(!marketable && ctx.reopen) return miss(o, "reopen", t);
        Price p = price_for(o, ctx, t, kind, side, entry, marketable);
        if(!p.miss.empty()) return miss(o, p.miss, t);
        if(!p.price) return;
        double price = *p.price;
        long long remaining = qty_of(o) - filled_of(o);
        long long qty = std::min(remaining, capacity);
        if(qty <= 0) return miss(o, "volume_cap", t);
        capacity -= qty;
        if(marketable) {
            double w = ctx.spread_pct / 2 / 100 + slippage_ * (ctx.core ? 1.0 : m_.ext_slippage_mult);
            price = side == "BUY" ? price * (1 + w) : price * (1 - w);
        }
        price = limit_clamp(o, price);
        fill(o, qty, py_round(price, 4), t, cover);
        if(py_str(o["status"]) == "PARTIAL_FILLED") miss(o, "volume_cap", t);
    }

    Price price_for(const J &o, const Ctx &ctx, double t, const std::string &kind, const std::string &side, bool entry, bool marketable) const {
        double bopen = ctx.open, high = ctx.high, low = ctx.low;
        Opt limit = f_(get(o, "limit_price")), stop = f_(get(o, "stop_price"));
        bool s = side == "SELL" || side == "SHORT";
        long long ext_bars = o.contains("_ext_bars") ? o["_ext_bars"].get<long long>() : 0;
        if(!ctx.core) {
            if(kind != "LIMIT" || session_of(o) != "ALL") return {};
            if(urgent_cover(o)) return {(limit && ext_bars >= 2 && bopen <= *limit) ? limit : Opt(), ""};
            J as_long = o;
            if(side == "SHORT") as_long["side"] = "SELL";
            Opt price = ext_fill_price(as_long, bopen, ext_bars);
            if(!price) return {};
            if(limit && (s ? *price < *limit : *price > *limit)) return {};
            if(!marketable && ctx.spread_pct > m_.max_spread_pct) return {Opt(), "wide_spread"};
            if(side == "SHORT" && ctx.ssr && !ctx.up_bar) return {Opt(), "ssr"};
            return {price, ""};
        }
        if(kind == "MARKET") {
            double placed = parse(o["placed_at"]);
            if(t < placed && o.contains("fill_from") && py_truthy(o["fill_from"])) return {bopen, ""};   // a watched stop (hold trader)
            return {t < placed ? ctx.close : bopen, ""};
        }
        if(kind == "STOP_LOSS") {
            if(!stop) return {};
            if(s && low <= *stop) return {bopen < *stop ? bopen : (ctx.fast ? low : *stop), ""};
            if(!s && high >= *stop) return {bopen > *stop ? bopen : (ctx.fast ? high : *stop), ""};
            return {};
        }
        if(!limit) return {};
        double th = through(*limit);
        const Opt &prev = ctx.prev_close;
        bool reached, past, gapped;
        if(s) {
            reached = high >= *limit; past = high >= *limit + th;
            gapped = bopen > *limit && (!prev || *prev <= *limit);
        } else {
            reached = low <= *limit; past = low <= *limit - th;
            gapped = bopen < *limit && (!prev || *prev >= *limit);
        }
        if(!reached) return {};
        if(ctx.spread_pct > m_.max_spread_pct) return {Opt(), "wide_spread"};
        if(entry && ctx.fast) return {Opt(), "fast_market"};
        if(entry && gapped) return {Opt(), "gap"};
        if(side == "SHORT" && ctx.ssr && !ctx.up_bar) return {Opt(), "ssr"};
        if(!past && chance(cid_of(o), t) >= m_.touch_fill_prob * ctx.factor) return {Opt(), "touch_miss"};
        return {s ? std::max(*limit, bopen) : std::min(*limit, bopen), ""};
    }

    void fill(J &o, long long qty, double price, double t, bool cover) {
        std::string side = side_of(o), sym = py_str(o["symbol"]);
        if(side == "SHORT" || cover) {
            qty = fill_short(o, side, qty, price);
        } else {
            J &positions = st_["positions"];
            if(!positions.contains(sym)) positions[sym] = J{{"shares", 0}, {"cost", 0.0}};
            J &pos = positions[sym];
            long long shares = (long long)fnum(pos["shares"], "shares");
            if(side == "BUY") {
                st_["cash"] = py_round(cash() - double(qty) * price, 2);
                pos["cost"] = py_round(fnum(pos["cost"], "cost") + double(qty) * price, 4);
                pos["shares"] = shares + qty;
            } else {
                qty = std::min(qty, shares);
                if(qty > 0) {
                    double c = fnum(pos["cost"], "cost");
                    double avg = shares ? c / double(shares) : 0.0;
                    shares -= qty;
                    pos["shares"] = shares;
                    pos["cost"] = shares ? py_round(c - avg * double(qty), 4) : 0.0;
                    st_["unsettled"].push_back(J{{"amount", py_round(double(qty) * price, 2)}, {"settles", date_s(next_weekday(day_of(t)))}});
                }
            }
            if((long long)fnum(positions[sym]["shares"], "shares") == 0) positions.erase(sym);
        }
        if(qty <= 0) {
            o["status"] = "CANCELLED";
            o["done_at"] = iso_s(t);
            o["note"] = "nothing held";
            return;
        }
        long long done = filled_of(o);
        const J &fp = get(o, "filled_price");
        double prior = py_truthy(fp) ? fnum(fp, "filled_price") : 0.0;
        double avg = (prior * double(done) + price * double(qty)) / double(done + qty);
        if(!done) st_["cash"] = py_round(cash() - fee_, 2);
        bool full = done + qty >= qty_of(o);
        o["status"] = full ? "FILLED" : "PARTIAL_FILLED";
        o["filled_qty"] = double(done + qty);
        o["filled_price"] = py_round(avg, 4);
        o["done_at"] = iso_s(t + BAR);
        // a bracket entry (osa_bracket_stop, the personal core 11/25): its protective stop works from the bar after the
        // fill, for everything filled so far, until the trader places its own exits and cancels it
        if(side == "BUY" && !cover && o.contains("osa_bracket_stop") && py_truthy(o["osa_bracket_stop"])) {
            // queued: added to the orders after this bar's fills (no insert while an order reference is held)
            pending_brackets_.push_back(J{{"client_order_id", py_str(o["client_order_id"]) + "bs"}, {"symbol", sym}, {"side", "SELL"},
                                          {"order_type", "STOP_LOSS"}, {"stop_price", o["osa_bracket_stop"]}, {"time_in_force", "DAY"},
                                          {"support_trading_session", get(o, "support_trading_session")}, {"combo", nullptr},
                                          {"status", "SUBMITTED"}, {"filled_qty", 0}, {"filled_price", nullptr},
                                          {"placed_at", iso_s(t + BAR)}, {"checked_from", iso_s(t + BAR)}, {"note", "bracket"},
                                          {"quantity", std::to_string(done + qty)}});
        }
        if(py_truthy(get(o, "combo"))) {
            std::string me = py_str(o["client_order_id"]);
            for(auto it = st_["orders"].begin(); it != st_["orders"].end(); ++it) {
                J &other = *it;
                if(&other != &o && get(other, "combo") == o["combo"] && working(other)) {
                    other["status"] = "CANCELLED";
                    other["done_at"] = iso_s(t + BAR);
                    other["note"] = "OCO";
                }
            }
            (void)me;
        }
    }

    long long fill_short(J &o, const std::string &side, long long qty, double price) {
        J &shorts = st_["shorts"];
        std::string sym = py_str(o["symbol"]);
        double t = now();
        if(side == "SHORT") {
            if(!shorts.contains(sym))
                shorts[sym] = J{{"shares", 0}, {"proceeds", 0.0}, {"held", 0.0}, {"borrow_fees", 0.0},
                                {"opened", iso_s(t)}, {"charged", date_s(day_of(t))}};
            J &s = shorts[sym];
            double value = double(qty) * price;
            st_["cash"] = py_round(cash() - (short_margin_ - 1) * value, 2);
            s["shares"] = (long long)fnum(s["shares"], "shares") + qty;
            s["proceeds"] = py_round(fnum(s["proceeds"], "p") + value, 4);
            s["held"] = py_round(fnum(s["held"], "h") + short_margin_ * value, 4);
            return qty;
        }
        if(!shorts.contains(sym)) return 0;
        J &s = shorts[sym];
        long long have = (long long)fnum(s["shares"], "shares");
        qty = std::min(qty, have);
        if(qty <= 0) return 0;
        double part = double(qty) / double(have);
        double release = fnum(s["held"], "h") * part;
        st_["cash"] = py_round(cash() + release - double(qty) * price, 2);
        s["held"] = py_round(fnum(s["held"], "h") - release, 4);
        s["proceeds"] = py_round(fnum(s["proceeds"], "p") * (1 - part), 4);
        s["shares"] = have - qty;
        if(have - qty == 0) shorts.erase(sym);
        return qty;
    }

    double cost(const J &o) const {
        Opt lp = f_(get(o, "limit_price"));
        double price = 0;
        std::string sym = py_str(o["symbol"]);
        if(lp && *lp != 0) price = *lp;
        else if(py_truthy(get(st_["last"], sym))) price = fnum(st_["last"][sym], "last");
        long long qty = qty_of(o) - filled_of(o);
        std::string side = side_of(o);
        if(side == "SHORT") return (short_margin_ - 1) * double(qty) * price + fee_;
        if(side == "BUY" && !st_["shorts"].contains(sym)) return double(qty) * price + fee_;
        return 0.0;
    }
    double reserved() const {
        std::vector<double> c;
        for(auto it = st_["orders"].begin(); it != st_["orders"].end(); ++it) if(working(*it)) c.push_back(cost(*it));
        return reg::py_sum(c);
    }
};

}  // namespace virt
}  // namespace otr

#endif
