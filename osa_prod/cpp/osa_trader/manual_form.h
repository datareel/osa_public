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

// manual_form.h: the manual trade form, a ticket built from the fields the owner enters, its errors, warnings and
// preview, and ticket_history (a ticket as entered plus its manual ledger lines). The C++ production version of
// osa_public's python/osa_sip/osa_sip/broker/manual_form.py and manual.ticket_history, behind the osa_trader commands
// manual-check / manual-submit (JSON on stdin, JSON on stdout, as `osa_sip_manual_trade.py check` / `submit`) and
// manual-tickets / manual-history / manual-list / manual-show. Nothing here places, changes or cancels an order:
// a submit only writes the ticket file the trader works on its next run (manual::submit).
//
// The form fields (all strings, as typed):
//   side BUY | SELL | SHORT, ticker, order_type LIMIT | MARKET, amount, unit shares | dollars | % of free shares,
//   tranches, first, step, step_kind % | $, weight even | heavier, stop, targets, target_first, target_step,
//   target_kind % | $, target_weight even | heavier, extended (bool), duration day | gtc, note
// The account view is `osa_trader manual-status` (cash, positions, who holds what, kill switch, short gate).
// Tests: automate/tests/run_osa_manual_ops_tests.sh (recorded DEV outputs).

#ifndef OSA_TRADER_MANUAL_FORM_H
#define OSA_TRADER_MANUAL_FORM_H

#include <cctype>
#include <cmath>
#include <regex>

#include "manual.h"

namespace otr {
namespace manual_form {

struct FormError : RuleError {
    explicit FormError(const std::string &m) : RuleError(m) {}
};

inline const J &FORM_DEFAULTS() {
    static const J d = {{"side", "BUY"}, {"ticker", ""}, {"order_type", "LIMIT"}, {"amount", "100"}, {"unit", "shares"},
                        {"tranches", "1"}, {"first", ""}, {"step", "1"}, {"step_kind", "%"}, {"weight", "even"}, {"stop", ""},
                        {"targets", "0"}, {"target_first", ""}, {"target_step", "2"}, {"target_kind", "%"},
                        {"target_weight", "even"}, {"extended", false}, {"duration", "day"}, {"note", ""}};
    return d;
}

// num(text): a number from what was typed ('' or junk: None); $ and commas are allowed (Python float() syntax)
inline Opt num(const J &v) {
    if(v.is_null()) return Opt();
    if(v.is_boolean()) return Opt(v.get<bool>() ? 1.0 : 0.0);
    if(v.is_number()) return Opt(v.get<double>());
    if(!v.is_string()) return Opt();
    std::string t;
    for(char c : strip(v.get<std::string>())) if(c != ',' && c != '$') t += c;
    t = strip(t);
    if(t.empty()) return Opt();
    // Python float(): underscores only between digits, then decimal / exponent / inf / nan
    std::string u;
    for(size_t i = 0; i < t.size(); i++) {
        if(t[i] == '_') {
            if(i == 0 || i + 1 >= t.size() || !std::isdigit((unsigned char)t[i - 1]) || !std::isdigit((unsigned char)t[i + 1])) return Opt();
            continue;
        }
        u += t[i];
    }
    static const std::regex rx(R"(^[+-]?((\d+\.?\d*|\.\d+)([eE][+-]?\d+)?|inf|infinity|nan)$)", std::regex::icase);
    if(!std::regex_match(u, rx)) return Opt();
    std::string low;
    for(char c : u) low += (char)std::tolower((unsigned char)c);
    bool neg = !low.empty() && low[0] == '-';
    std::string body = (!low.empty() && (low[0] == '-' || low[0] == '+')) ? low.substr(1) : low;
    if(body == "inf" || body == "infinity") return Opt(neg ? -INFINITY : INFINITY);
    if(body == "nan") return Opt(NAN);
    return Opt(std::strtod(u.c_str(), nullptr));
}

inline bool truthy_opt(const Opt &o) { return o && *o != 0.0; }

// int(x) of a float (ValueError on NaN, OverflowError on inf: both readable errors here)
inline long long py_int(double x) {
    if(std::isnan(x)) throw FormError("cannot convert float NaN to integer");
    if(std::isinf(x)) throw FormError("cannot convert float infinity to integer");
    if(std::fabs(x) > 9.0e18) throw FormError("the number " + fmt("%.0f", x) + " is too large");
    return (long long)std::trunc(x);
}

inline long long int_of(const J &v) {
    if(v.is_null()) return 0;
    if(v.is_boolean()) return v.get<bool>() ? 1 : 0;
    if(v.is_number_integer()) return v.get<long long>();
    if(v.is_number()) return py_int(v.get<double>());
    if(v.is_string()) {
        std::string s = strip(v.get<std::string>());
        static const std::regex irx(R"(^[+-]?\d+$)");
        if(!std::regex_match(s, irx)) throw FormError("invalid literal for int() with base 10: " + pyjson::py_repr(v.get<std::string>()));
        return std::stoll(s);
    }
    throw FormError("int() argument must be a string, a bytes-like object or a real number, not '" + human::type_name(v) + "'");
}

struct Free { long long pos = 0, autoh = 0, tickets = 0, free = 0; };

inline J obj_get(const J &o, const std::string &k, const J &dflt = J()) {
    if(!o.is_object()) return dflt;
    auto it = o.find(k);
    return it == o.end() ? dflt : *it;
}

// free_shares(view, ticker): (account position, SIP trader shares, other tickets' shares, free to sell); none without a view
inline std::optional<Free> free_shares(const J &view, const std::string &ticker) {
    if(!py_truthy(view)) return std::nullopt;
    auto part = [&](const char *k) {
        J m = obj_get(view, k);
        if(!py_truthy(m)) m = J::object();
        return int_of(obj_get(m, ticker, 0));
    };
    Free f;
    f.pos = part("positions");
    f.autoh = part("auto_held");
    f.tickets = part("tickets_selling");
    f.free = std::max(f.pos - f.autoh - f.tickets, 0LL);
    return f;
}

inline std::string sval(const J &v) { return py_str(v); }

inline std::vector<manual::Tranche> tranches_of(const J &ladder) {
    std::vector<manual::Tranche> out;
    for(const auto &x : ladder) {
        manual::Tranche t;
        t.price = x.at("price");
        t.shares = x.at("shares").get<long long>();
        out.push_back(t);
    }
    return out;
}

// build(form, last, view, mode): the ticket from the form (FormError with a readable message)
inline manual::Ticket build(const J &form, Opt last, const J &view, const std::string &mode) {
    J v = FORM_DEFAULTS();
    if(form.is_object()) for(auto it = form.begin(); it != form.end(); ++it) v[it.key()] = it.value();
    std::string side = pyjson::py_upper(sval(v["side"])), kind = pyjson::py_upper(sval(v["order_type"]));
    std::string ticker = pyjson::py_upper(strip(sval(v["ticker"])));
    long long count = 1;
    if(kind != "MARKET") { Opt n = num(v["tranches"]); count = truthy_opt(n) ? py_int(*n) : 1; }
    Opt first = kind == "LIMIT" ? num(v["first"]) : Opt();
    if(kind == "LIMIT" && !truthy_opt(first)) throw FormError("enter the first limit price (or Use last price)");
    Opt stepo = num(v["step"]);
    double step = truthy_opt(stepo) ? *stepo : 0.0;
    std::string step_kind = sval(v["step_kind"]) == "%" ? "pct" : "usd";
    Opt amo = num(v["amount"]);
    double amount = truthy_opt(amo) ? *amo : 0.0;
    std::string w = sval(v["weight"]);
    std::string weight = (v["weight"].is_string() && (w == "heavier" || w == "more at better prices")) ? "heavier" : "even";
    std::string unit = sval(v["unit"]);
    long long shares;
    if(v["unit"].is_string() && unit == "dollars") {
        double f0 = truthy_opt(first) ? *first : truthy_opt(last) ? *last : 0.0;
        J probe = manual::ladder(f0, step, count, count, side, step_kind);
        std::vector<double> prices;
        bool all = true;
        if(kind == "LIMIT") {
            for(auto &t : probe) { double p = t["price"].get<double>(); prices.push_back(p); if(p == 0.0) all = false; }
        } else {
            if(!truthy_opt(last)) all = false;
            else prices.push_back(*last);
        }
        if(!all) throw FormError("a size in dollars needs a price: Quote the ticker first");
        shares = manual::shares_for_dollars(amount, prices);
    } else if(unit.rfind("%", 0) == 0) {
        if(side == "SHORT") throw FormError("a short is sized in shares or dollars (a % of the free shares is for a sell)");
        auto held = free_shares(view, ticker);
        if(!held) throw FormError("a size in % of the free shares needs the account: Refresh account");
        shares = py_int(double(held->free) * amount / 100);
    } else {
        shares = py_int(amount);
    }
    if(shares <= 0) throw FormError("the size comes to 0 shares");
    manual::Ticket t;
    if(kind == "MARKET") {
        manual::Tranche tr;
        tr.price = J();
        tr.shares = shares;
        t.tranches.push_back(tr);
    } else {
        if(kind != "LIMIT")       // ladder(None, ...): Python's TypeError on the first price
            throw FormError(step_kind == "pct" ? "unsupported operand type(s) for *: 'NoneType' and 'float'"
                                               : "unsupported operand type(s) for +: 'NoneType' and 'float'");
        t.tranches = tranches_of(manual::ladder(*first, step, count, shares, side, step_kind, weight));
    }
    Opt ntar = num(v["targets"]);
    long long ntargets = truthy_opt(ntar) ? py_int(*ntar) : 0;
    if((side == "BUY" || side == "SHORT") && ntargets > 0) {
        Opt tf = num(v["target_first"]);
        if(!truthy_opt(tf)) throw FormError("enter the first target price (or set the targets to 0)");
        long long filled = 0;
        for(auto &x : t.tranches) filled += x.shares;
        std::string tw = sval(v["target_weight"]);
        std::string tweight = (v["target_weight"].is_string() && (tw == "heavier" || tw == "more at better prices")) ? "heavier" : "even";
        Opt ts = num(v["target_step"]);
        // a long's targets climb (sells); a short's step down (buys to cover)
        t.targets = tranches_of(manual::ladder(*tf, truthy_opt(ts) ? *ts : 0.0, ntargets, filled, side == "SHORT" ? "BUY" : "SELL",
                                               sval(v["target_kind"]) == "%" ? "pct" : "usd", tweight));
    }
    std::string dur = sval(v["duration"]);
    t.ticker = ticker;
    t.side = side;
    t.order_type = kind;
    Opt stop = num(v["stop"]);
    t.stop = stop ? J(*stop) : J();
    t.extended = py_truthy(v["extended"]);
    t.duration = (v["duration"].is_string() && (dur == "gtc" || dur == "until cancelled")) ? "gtc" : "day";
    t.note = strip(sval(v["note"]));
    t.mode = mode;
    return t;
}

// short_errors(t, view): why a short ticket can't go (empty: it can); not a short: none
inline std::vector<std::string> short_errors(const manual::Ticket &t, const J &view) {
    if(t.side != "SHORT") return {};
    if(!py_truthy(view)) return {"account not read yet: whether this account may sell short is unknown"};
    J gate = obj_get(view, "short");
    if(!gate.is_object()) return {"this account view has no short gate (an older trader): sell short is not available"};
    std::vector<std::string> out;
    if(!py_truthy(obj_get(gate, "allowed"))) {
        J why = obj_get(gate, "why");
        out.push_back("sell short not available: " + (py_truthy(why) ? py_str(why) : std::string("refused")));
    }
    auto held = free_shares(view, t.ticker);
    if(held && (held->pos > 0 || held->autoh > 0))
        out.push_back("the account holds " + std::to_string(held->pos) + " " + t.ticker + " long (SIP trader " + std::to_string(held->autoh) +
                      "): a short sale would sell those shares");
    return out;
}

inline double num_or0(const J &v) {
    if(!py_truthy(v)) return 0.0;
    return fnum(v, "number");
}

// warnings: what to watch before sending: live, the kill switch, the session, cash and reserves, free shares, limits
inline std::vector<std::string> warnings(const manual::Ticket &t, const std::string &mode, const J &view, const J &settings, Opt last,
                                         const std::string &now) {
    std::vector<std::string> out;
    if(mode == "live") out.push_back("LIVE account: real money");
    J kill = obj_get(view, "kill");
    if(py_truthy(kill))
        out.push_back("kill switch is on (" + py_str(kill) + "): " + (t.side == "BUY" ? "buys wait until it is cleared" : "sells still go in"));
    for(auto &w : manual::session_warnings(t, now)) out.push_back(w);
    if(t.side == "BUY") {
        if(py_truthy(view)) {
            J cash = obj_get(view, "cash");
            if(!py_truthy(cash)) cash = J::object();
            J settled = obj_get(cash, "settled");
            for(auto &w : manual::buy_warnings(settings, settled, t.cost(last), num_or0(obj_get(view, "auto_working_buys")),
                                               num_or0(obj_get(view, "manual_working_buys"))))
                out.push_back(w);
        } else {
            out.push_back("account not read yet: cannot check the capital reserve");
        }
        if(!py_truthy(t.stop)) out.push_back("no stop: nothing sells these shares if the trade goes against you");
    } else if(t.side == "SHORT") {
        out.push_back("sell short: borrowed shares, the loss grows as the price rises (the stop buys them back)");
        if(t.targets.empty())
            out.push_back("no cover target: only the stop (or you) buys the shares back; manual shorts are never covered at the end of the day");
    } else {
        auto held = free_shares(view, t.ticker);
        if(!held) out.push_back("account not read yet: the shares free to sell are unknown");
        else if(t.shares() > held->free)
            out.push_back("sells " + std::to_string(t.shares()) + " but only " + std::to_string(held->free) + " " + t.ticker +
                          " are free: the trader will refuse it");
    }
    for(auto &w : manual::limit_warnings(t, last, fnum(attr(settings, "max_limit_drift_pct"), "max_limit_drift_pct"))) out.push_back(w);
    return out;
}

// a Python sum of shares * (price or last or 0): an int 0 when every term is (no price and no last)
struct Sum { double v = 0; bool is_int = true; };
inline Sum leg_sum(const std::vector<manual::Tranche> &v, Opt last) {
    Sum s;
    for(auto &x : v) {
        if(py_truthy(x.price)) { s.v += double(x.shares) * fnum(x.price, "p"); s.is_int = false; }
        else if(truthy_opt(last)) { s.v += double(x.shares) * *last; s.is_int = false; }
    }
    return s;
}
inline J rounded(const Sum &s, int nd) { return s.is_int ? J((long long)s.v) : J(py_round(s.v, nd)); }

// preview(t, last): each order with its value, targets with their gain, the stop's risk (a buy, a short) or the proceeds
inline J preview(const manual::Ticket &t, Opt last) {
    J orders = J::array();
    for(auto &tr : t.tranches) {
        J price = py_truthy(tr.price) ? tr.price : (last ? J(*last) : J());
        J value = py_truthy(price) ? J(py_round(double(tr.shares) * fnum(price, "p"), 2)) : J();
        orders.push_back(J{{"shares", tr.shares}, {"price", tr.price}, {"value", value}});
    }
    J out = J{{"side", t.side}, {"ticker", t.ticker}, {"shares", t.shares()}, {"order_type", t.order_type}, {"extended", t.extended},
              {"duration", t.duration}, {"orders", orders}, {"stop", t.stop}};
    long long n = t.shares();
    auto targets = [&](Opt avg, bool shortside) {
        J a = J::array();
        for(auto &x : t.targets) {
            J gain;
            if(truthy_opt(avg)) {
                double p = fnum(x.price, "p");
                gain = py_round((shortside ? *avg - p : p - *avg) * double(x.shares), 2);
            }
            a.push_back(J{{"shares", x.shares}, {"price", x.price}, {"gain", gain}});
        }
        return a;
    };
    bool stop = py_truthy(t.stop);
    double sv = stop ? fnum(t.stop, "stop") : 0.0;
    if(t.side == "SHORT") {
        Sum p = leg_sum(t.tranches, last);
        J proceeds = rounded(p, 2);
        double pv = p.is_int ? p.v : py_round(p.v, 2);
        Opt avg = (n && pv != 0.0) ? Opt(pv / double(n)) : Opt();
        out["proceeds"] = proceeds;
        out["average"] = truthy_opt(avg) ? J(py_round(*avg, 4)) : J();
        out["targets"] = targets(avg, true);
        out["risk"] = (truthy_opt(avg) && stop) ? J(py_round((sv - *avg) * double(n), 2)) : J();
    } else if(t.side == "BUY") {
        Sum c = leg_sum(t.tranches, last);
        bool any_price = false;
        for(auto &x : t.tranches) if(py_truthy(x.price) || truthy_opt(last)) any_price = true;
        Opt avg = (n && any_price) ? Opt(c.v / double(n)) : Opt();
        out["cost"] = rounded(c, 2);
        out["average"] = truthy_opt(avg) ? J(py_round(*avg, 4)) : J();
        out["targets"] = targets(avg, false);
        out["risk"] = (truthy_opt(avg) && stop) ? J(py_round((*avg - sv) * double(n), 2)) : J();
    } else {
        out["proceeds"] = rounded(leg_sum(t.tranches, last), 2);
    }
    return out;
}

// manual.ticket_history: a ticket as entered (null when there is none) and its manual ledger lines
inline std::pair<J, J> ticket_history(const std::string &mode_dir, const std::string &ticket_id) {
    manual::Book b = manual::load_book(manual::ManualPaths(mode_dir), []() { return std::string("1970-01-01T00:00:00"); });
    J ticket;
    for(auto &s : b.states) if(py_str(s.ticket.id) == ticket_id && s.ticket.id.is_string()) { ticket = s.ticket.to_dict(); break; }
    J lines = J::array();
    for(const auto &r : b.ledger->records) {
        J tk = obj_get(r, "ticket");
        if(tk.is_string() && tk.get<std::string>() == ticket_id) lines.push_back(r);
    }
    return {ticket, lines};
}

inline const std::set<std::string> &FINAL() {
    static const std::set<std::string> f = {"done", "ended", "cancelled", "refused"};
    return f;
}

}  // namespace manual_form
}  // namespace otr

#endif
