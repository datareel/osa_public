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

// manual.h: manual trades, the tickets the owner enters in the manual trade window that the trader places and manages
// for them, outside the SIP trade plan: BUY (a ladder of buys with an optional stop and target ladder), SELL (a ladder
// of sells of shares already held, an optional stop for the rest), SHORT (a ladder of short sales with a required
// stop and optional cover targets, through short_trader::short_gate).
//
// The C++ production version of python/osa_sip/osa_sip/broker/manual.py (the Python file stays the development
// version and the reference; tests: python/osa_sip/tests/test_trader_manual_cpp.py: the same passes on the same
// broker give byte-identical manual ledgers, kill files and order-rate files).
//
// Files (<mode dir>/manual/): tickets/<stamp>_<id>.json (one per ticket), tickets/<stamp>_<id>.cancel (a cancel
// request), manual.jsonl (the manual ledger, every day in one file). Manual trades never count toward the trader's
// limits; buys warn about the capital reserve and unsettled cash, follow the kill switch; sells never touch the SIP
// trader's shares.

#ifndef OSA_TRADER_MANUAL_H
#define OSA_TRADER_MANUAL_H

#include <fcntl.h>
#include <unistd.h>

#include <algorithm>
#include <filesystem>
#include <functional>
#include <map>
#include <set>
#include <tuple>

#include "broker.h"
#include "carry.h"
#include "human.h"
#include "kill.h"
#include "ledger.h"
#include "market_calendar.h"
#include "news_gate.h"
#include "order_guard.h"
#include "planner.h"
#include "pyjson.h"
#include "risk.h"
#include "short_trader.h"
#include "trader_py.h"

namespace otr {
namespace manual {

namespace fs = std::filesystem;

inline const int MAX_TRANCHES = 9;
inline const int MAX_TICKET_ERRORS = 3;

struct TicketError : RuleError {
    explicit TicketError(const std::string &m) : RuleError(m) {}
};

inline double round_price(double p) { return p < 1 ? py_round(p, 4) : py_round(p, 2); }

// _price(value): None for None / '', else round_price(float(value)); None when it is no number
inline J price_of(const J &v) {
    if(v.is_null() || (v.is_string() && v.get<std::string>().empty())) return J();
    double f;
    if(v.is_number() || v.is_boolean()) f = reg::to_float(v, "price");
    else if(v.is_string()) { if(!reg::py_float_str(v.get<std::string>(), f)) return J(); }
    else return J();
    return round_price(f);
}

// int(x or 0) of a JSON value (Python int(): floats truncate, int strings parse, other text raises ValueError)
inline long long int_or0(const J &v) {
    if(!py_truthy(v)) return 0;
    if(v.is_number_integer()) return v.get<long long>();
    if(v.is_boolean()) return 1;
    if(v.is_number_float()) {
        double d = v.get<double>();
        if(!std::isfinite(d)) throw RuleError("ValueError: cannot convert float to integer");
        return (long long)d;
    }
    if(v.is_string()) {
        long long out;
        if(risk::py_int_str(v.get<std::string>(), out)) return out;
        throw RuleError("ValueError: invalid literal for int(): " + py_repr(v));
    }
    throw RuleError("TypeError: int() argument must be a string or a number");
}

// Python's min() of a list (the first unless a later one is smaller); throws on an empty one
inline double py_min_list(const std::vector<double> &v) {
    if(v.empty()) throw RuleError("ValueError: min() arg is an empty sequence");
    double m = v[0];
    for(size_t i = 1; i < v.size(); i++) if(v[i] < m) m = v[i];
    return m;
}
inline double py_max_list(const std::vector<double> &v) {
    if(v.empty()) throw RuleError("ValueError: max() arg is an empty sequence");
    double m = v[0];
    for(size_t i = 1; i < v.size(); i++) if(v[i] > m) m = v[i];
    return m;
}

struct Tranche { J price; long long shares = 0; };

struct Ticket {
    std::string ticker, side, order_type = "LIMIT";
    std::vector<Tranche> tranches, targets;
    J stop;                                  // a price or null
    J extended = false, duration = "day", note = "", mode = "paper", id = "", created = "", warnings = J::array();

    long long shares() const { long long n = 0; for(auto &t : tranches) n += t.shares; return n; }
    std::string ids() const { return py_str(id); }
    bool ext() const { return py_truthy(extended); }
    std::string dur() const { return duration.is_string() ? duration.get<std::string>() : "\x01"; }

    static bool symbol_ok(const std::string &t) {
        std::string x;
        for(char c : t) if(c != '.' && c != '-') x += c;
        if(x.empty()) return false;
        for(unsigned char c : x) if(!(std::isalnum(c) || c >= 0x80)) return false;
        return true;
    }

    std::vector<std::string> errors() const {
        std::vector<std::string> out;
        if(ticker.empty() || !symbol_ok(ticker)) out.push_back("ticker " + py_repr_str(ticker) + " is not a symbol");
        if(side != "BUY" && side != "SELL" && side != "SHORT") out.push_back("side " + py_repr_str(side) + " is not BUY, SELL or SHORT");
        if(order_type != "LIMIT" && order_type != "MARKET") out.push_back("order type " + py_repr_str(order_type) + " is not LIMIT or MARKET");
        std::string d = dur();
        if(d != "day" && d != "gtc") out.push_back("duration " + py_repr(duration) + " is not day or gtc");
        if(tranches.empty()) out.push_back("no shares to trade");
        if((int)tranches.size() > MAX_TRANCHES || (int)targets.size() > MAX_TRANCHES)
            out.push_back("at most " + std::to_string(MAX_TRANCHES) + " tranches and " + std::to_string(MAX_TRANCHES) + " targets");
        for(size_t i = 0; i < tranches.size(); i++) {
            const auto &t = tranches[i];
            if(t.shares <= 0) out.push_back("tranche " + std::to_string(i + 1) + ": shares must be 1 or more");
            if(order_type == "LIMIT" && !(py_truthy(t.price) && fnum(t.price, "p") > 0))
                out.push_back("tranche " + std::to_string(i + 1) + ": a limit order needs a price");
        }
        if(order_type == "MARKET") {
            if(tranches.size() != 1) out.push_back("a market order is one tranche (scale with limit orders)");
            if(ext()) out.push_back("market orders only trade 9:30-16:00: use limit orders for extended hours");
        }
        if(side == "SELL" && !targets.empty()) out.push_back("a sell ticket scales out with its own tranches: targets are for buys");
        for(size_t i = 0; i < targets.size(); i++) {
            const auto &t = targets[i];
            if(t.shares <= 0 || !(py_truthy(t.price) && fnum(t.price, "p") > 0))
                out.push_back("target " + std::to_string(i + 1) + ": needs a price and 1 or more shares");
        }
        if(!stop.is_null() && !(fnum(stop, "stop") > 0)) out.push_back("the stop must be a price above 0");
        long long tsum = 0;
        for(auto &t : targets) tsum += t.shares;
        if(side == "BUY" && !targets.empty() && tsum > shares()) out.push_back("the targets sell more shares than the buy tranches buy");
        std::vector<double> prices;
        for(auto &t : tranches) if(py_truthy(t.price)) prices.push_back(fnum(t.price, "p"));
        bool st = py_truthy(stop);
        double sv = st ? fnum(stop, "stop") : 0.0;
        if(side == "SHORT") {
            if(order_type != "LIMIT") out.push_back("a short sale is a limit order (pick the price)");
            if(!st) out.push_back("a short needs a stop (buy to cover): its loss has no ceiling without one");
            else if(!prices.empty() && sv <= py_max_list(prices))
                out.push_back("the stop " + fmt("%.2f", sv) + " is not over the highest short sale " + fmt("%.2f", py_max_list(prices)));
            if(!targets.empty() && tsum > shares()) out.push_back("the cover targets buy more shares than the short sales sell");
            std::vector<double> tp;
            for(auto &t : targets) if(py_truthy(t.price)) tp.push_back(fnum(t.price, "p"));
            if(!tp.empty() && !prices.empty() && py_max_list(tp) >= py_min_list(prices))
                out.push_back("the cover target " + fmt("%.2f", py_max_list(tp)) + " is not under the lowest short sale " +
                              fmt("%.2f", py_min_list(prices)));
            return out;
        }
        if(st && !prices.empty() && side == "BUY" && sv >= py_min_list(prices))
            out.push_back("the stop " + fmt("%.2f", sv) + " is not under the lowest buy " + fmt("%.2f", py_min_list(prices)));
        if(st && !targets.empty()) {
            std::vector<double> tp;
            for(auto &t : targets) if(py_truthy(t.price)) tp.push_back(fnum(t.price, "p"));
            if(sv >= py_min_list(tp)) out.push_back("the stop " + fmt("%.2f", sv) + " is not under the lowest target");
        }
        if(st && !prices.empty() && side == "SELL" && sv >= py_min_list(prices))
            out.push_back("the stop " + fmt("%.2f", sv) + " is not under the lowest sell " + fmt("%.2f", py_min_list(prices)));
        return out;
    }

    // What the buy tranches cost at their limits (a market tranche at the last price)
    double cost(Opt last = Opt()) const {
        std::vector<double> parts;
        for(auto &t : tranches) {
            double p = py_truthy(t.price) ? fnum(t.price, "p") : (last && *last != 0.0 ? *last : 0.0);
            parts.push_back(double(t.shares) * p);
        }
        return parts.empty() ? 0.0 : py_sum(parts);
    }

    static J tranches_json(const std::vector<Tranche> &v) {
        J a = J::array();
        for(auto &t : v) a.push_back(J{{"price", t.price}, {"shares", t.shares}});
        return a;
    }
    J to_dict() const {
        return J{{"ticker", ticker}, {"side", side}, {"tranches", tranches_json(tranches)}, {"order_type", order_type}, {"stop", stop},
                 {"targets", tranches_json(targets)}, {"extended", extended}, {"duration", duration}, {"note", note},
                 {"mode", mode}, {"id", id}, {"created", created}, {"warnings", warnings}};
    }

    // Ticket.from_dict: the known fields (ticker, side and tranches required), normalized
    static Ticket from_dict(const J &d) {
        if(!d.is_object()) throw RuleError("AttributeError: '" + human::type_name(d) + "' object has no attribute 'items'");
        for(const char *k : {"ticker", "side", "tranches"})
            if(!d.contains(k)) throw pyjson::PyError("TypeError", std::string("missing argument ") + k);
        Ticket t;
        t.ticker = pyjson::py_upper(strip(py_str(d.at("ticker"))));
        t.side = pyjson::py_upper(py_str(d.at("side")));
        if(d.contains("order_type")) t.order_type = pyjson::py_upper(py_str(d.at("order_type")));
        auto legs = [](const J &v) {
            std::vector<Tranche> out;
            if(!v.is_array()) {
                if(v.is_object() || v.is_string()) {
                    if(!v.empty()) throw RuleError("AttributeError: 'str' object has no attribute 'get'");
                    return out;
                }
                throw pyjson::PyError("TypeError", "'" + human::type_name(v) + "' object is not iterable");
            }
            for(const auto &x : v) {
                if(!x.is_object()) throw RuleError("AttributeError: '" + human::type_name(x) + "' object has no attribute 'get'");
                Tranche tr;
                tr.price = price_of(get(x, "price"));
                try { tr.shares = int_or0(get(x, "shares")); }
                catch(const RuleError &e) { throw pyjson::PyError("ValueError", e.what()); }
                out.push_back(tr);
            }
            return out;
        };
        t.tranches = legs(d.at("tranches"));
        if(d.contains("targets")) t.targets = legs(d.at("targets"));
        t.stop = price_of(d.contains("stop") ? d.at("stop") : J());
        for(const char *k : {"extended", "duration", "note", "mode", "id", "created", "warnings"}) {
            if(!d.contains(k)) continue;
            J &dst = std::string(k) == "extended" ? t.extended : std::string(k) == "duration" ? t.duration
                   : std::string(k) == "note" ? t.note : std::string(k) == "mode" ? t.mode : std::string(k) == "id" ? t.id
                   : std::string(k) == "created" ? t.created : t.warnings;
            dst = d.at(k);
        }
        return t;
    }
};

// A scale-in / scale-out ladder of count limit prices from first, each step (% or $) further from it
inline std::vector<long long> weighted_split(long long total, const std::vector<long long> &weights) {
    long long s = 0;
    for(auto w : weights) s += w;
    if(total <= 0 || s <= 0) return std::vector<long long>(weights.size(), 0);
    std::vector<long long> out;
    long long used = 0;
    for(auto w : weights) { long long q = news_gate::floordiv(total * w, s); out.push_back(q); used += q; }
    std::vector<size_t> order(weights.size());
    for(size_t i = 0; i < order.size(); i++) order[i] = i;
    std::stable_sort(order.begin(), order.end(), [&](size_t a, size_t b) { return weights[a] != weights[b] ? weights[a] > weights[b] : a < b; });
    long long extra = total - used;
    for(size_t k = 0; k < order.size() && (long long)k < extra; k++) out[order[k]] += 1;
    return out;
}

inline J ladder(double first, double step, long long count, long long total_shares, const std::string &side,
                const std::string &step_kind = "pct", const std::string &weighting = "even") {
    count = std::max(1LL, std::min(count, (long long)MAX_TRANCHES));
    double sign = side == "BUY" ? -1 : 1;
    std::vector<double> prices;
    for(long long i = 0; i < count; i++) {
        double p = step_kind == "pct" ? first * (1 + sign * step * double(i) / 100) : first + sign * step * double(i);
        double lo = first < 1 ? 0.0001 : 0.01;
        prices.push_back(round_price(lo > p ? lo : p));
    }
    std::vector<long long> w;
    for(long long i = 0; i < count; i++) w.push_back(weighting == "heavier" ? i + 1 : 1);
    auto q = weighted_split(total_shares, w);
    J out = J::array();
    for(size_t i = 0; i < prices.size(); i++) if(q[i] > 0) out.push_back(J{{"price", prices[i]}, {"shares", q[i]}});
    return out;
}

inline long long shares_for_dollars(double dollars, const std::vector<double> &prices_in) {
    std::vector<double> prices;
    for(double p : prices_in) if(p != 0.0) prices.push_back(p);
    if(prices.empty() || dollars <= 0) return 0;
    return (long long)py_floordiv(dollars, py_sum(prices) / double(prices.size()));
}

// ---- files

struct ManualPaths {
    std::string dir, tickets, ledger_file;
    explicit ManualPaths(const std::string &mode_dir)
        : dir((fs::path(mode_dir) / "manual").string()), tickets((fs::path(mode_dir) / "manual" / "tickets").string()),
          ledger_file((fs::path(mode_dir) / "manual" / "manual.jsonl").string()) {}
    std::vector<std::string> ticket_files() const {
        std::vector<std::string> out;
        std::error_code ec;
        if(!fs::exists(tickets, ec)) return out;
        for(const auto &e : fs::directory_iterator(tickets, ec)) {
            std::string n = e.path().filename().string();
            if(n.size() >= 5 && n.compare(n.size() - 5, 5, ".json") == 0) out.push_back(e.path().string());
        }
        std::sort(out.begin(), out.end());
        return out;
    }
    static std::string cancel_file(const std::string &ticket_file) {
        fs::path p(ticket_file);
        return (p.parent_path() / (p.stem().string() + ".cancel")).string();
    }
};

inline std::string new_id() {
    unsigned char b[3] = {0, 0, 0};
    int fd = ::open("/dev/urandom", O_RDONLY);
    if(fd >= 0) { ssize_t n = ::read(fd, b, 3); (void)n; ::close(fd); }
    char out[8];
    std::snprintf(out, sizeof out, "%02x%02x%02x", b[0], b[1], b[2]);
    return out;
}

// Write a new ticket for the trader to work (refuses a ticket with errors); now: naive ISO
inline std::string submit(const std::string &mode_dir, const std::string &mode, Ticket t, const std::string &now) {
    auto errs = t.errors();
    if(!errs.empty()) {
        std::string m;
        for(size_t i = 0; i < errs.size(); i++) m += (i ? "; " : "") + errs[i];
        throw TicketError(m);
    }
    ManualPaths mp(mode_dir);
    std::error_code ec;
    fs::create_directories(mp.tickets, ec);
    t.mode = mode;
    if(!py_truthy(t.id)) t.id = new_id();
    if(!py_truthy(t.created)) t.created = now.substr(0, 19);
    std::string stamp = now.substr(0, 4) + now.substr(5, 2) + now.substr(8, 2) + "_" + now.substr(11, 2) + now.substr(14, 2) + now.substr(17, 2);
    std::string path = (fs::path(mp.tickets) / (stamp + "_" + t.ids() + ".json")).string();
    std::string tmp = path.substr(0, path.size() - 5) + ".tmp";
    {
        std::ofstream f(tmp, std::ios::binary | std::ios::trunc);
        f << dumps_indent(t.to_dict(), 2) << "\n";
    }
    fs::rename(tmp, path);
    return path;
}

inline std::string request_cancel(const std::string &mode_dir, const std::string &ticket_id, const std::string &now) {
    ManualPaths mp(mode_dir);
    for(const auto &f : mp.ticket_files()) {
        std::string stem = fs::path(f).stem().string(), suf = "_" + ticket_id;
        if(stem.size() >= suf.size() && stem.compare(stem.size() - suf.size(), suf.size(), suf) == 0) {
            std::string path = ManualPaths::cancel_file(f);
            std::ofstream o(path, std::ios::binary | std::ios::trunc);
            o << dumps_compact(J{{"time", now.substr(0, 19)}}) << "\n";
            return path;
        }
    }
    throw TicketError("no ticket " + ticket_id);
}

inline std::string yymmdd(const std::string &day) { return day.substr(2, 2) + day.substr(5, 2) + day.substr(8, 2); }

inline std::string client_order_id(const std::string &day, const std::string &ticket_id, const std::string &leg, long long version) {
    std::string cid = "osm" + yymmdd(day) + ticket_id + leg + "v" + std::to_string(version);
    if(cid.size() > planner::MAX_CLIENT_ID) throw TicketError("client order id " + cid + " is too long");
    return cid;
}

// ---- the book: tickets + the manual ledger folded into each ticket's state

struct TicketState {
    Ticket ticket;
    std::string file;
    J status = "new", reason = "";
    J orders = J::object();                  // client_order_id -> order record
    double bought = 0, cost = 0, sold = 0, proceeds = 0;
    std::map<std::string, long long> versions;
    J first_day = "";
    bool cancel_requested = false;
    J blocked = "";
    long long errors = 0;
    bool warned = false;

    std::string id() const { return ticket.ids(); }
    bool is(const char *s) const { return status.is_string() && status.get<std::string>() == s; }
    long long held() const {
        if(ticket.side == "BUY") return py_round_int(bought - sold);
        if(ticket.side == "SHORT") return py_round_int(sold - bought);
        return py_round_int(double(ticket.shares()) - sold);
    }
    std::vector<J *> open_orders(const char *purpose = nullptr) {
        std::vector<J *> out;
        for(auto &o : orders)
            if(ledger::open_status(py_str(get(o, "status"))) && (!purpose || eq(o, "purpose", purpose))) out.push_back(&o);
        return out;
    }
    double leg_filled(const std::string &leg) const {
        std::vector<double> v;
        for(const auto &o : orders) if(get(o, "leg") == J(leg)) { const J &q = get(o, "filled_qty"); v.push_back(py_truthy(q) ? fnum(q, "q") : 0.0); }
        return v.empty() ? 0.0 : py_sum(v);
    }
    J avg_buy() const { return bought != 0.0 ? J(py_round(cost / bought, 4)) : J(); }
    J avg_sell() const { return sold != 0.0 ? J(py_round(proceeds / sold, 4)) : J(); }
    double working_buy_cost() {
        std::vector<double> v;
        for(J *o : open_orders("manual_buy")) {
            const J &q = get(*o, "filled_qty"), &l = get(*o, "limit_price");
            v.push_back((fnum(get(*o, "quantity"), "quantity") - (py_truthy(q) ? fnum(q, "q") : 0.0)) * (py_truthy(l) ? fnum(l, "l") : 0.0));
        }
        return v.empty() ? 0.0 : py_sum(v);
    }
    J summary() {
        const Ticket &t = ticket;
        return J{{"id", t.id}, {"created", t.created}, {"side", t.side}, {"ticker", t.ticker}, {"shares", t.shares()},
                 {"status", status}, {"reason", reason}, {"bought", (long long)bought}, {"sold", (long long)sold},
                 {"avg_buy", avg_buy()}, {"avg_sell", avg_sell()}, {"held", held()}, {"open_orders", (long long)open_orders().size()},
                 {"duration", t.duration}, {"extended", t.extended}, {"note", t.note}, {"cancel_requested", cancel_requested}};
    }
};

// _apply_fill: book a status record's fill on the ticket and its order
inline void apply_fill(TicketState &st, J &o, const J &r) {
    const J &rq = get(r, "filled_qty");
    double new_qty = py_truthy(rq) ? fnum(rq, "filled_qty") : 0.0;
    J price = get(r, "filled_price");
    const J &oq = get(o, "filled_qty");
    double old = py_truthy(oq) ? fnum(oq, "filled_qty") : 0.0;
    double delta = new_qty - old;
    if(delta > 0 && !price.is_null()) {
        if(eq(o, "side", "BUY")) { st.bought += delta; st.cost += delta * fnum(price, "price"); }
        else { st.sold += delta; st.proceeds += delta * fnum(price, "price"); }
    }
    if(r.contains("status")) o["status"] = r.at("status");
    o["filled_qty"] = old > new_qty ? old : new_qty;                 // max(new_qty, old)
    o["filled_price"] = !price.is_null() ? price : get(o, "filled_price");
}

struct Book {
    std::vector<TicketState> states;
    std::unique_ptr<ledger::Writer> ledger;
};

// Every ticket with its state from the manual ledger, oldest first
inline Book load_book(const ManualPaths &mp, std::function<std::string()> clock) {
    Book b;
    b.ledger = std::make_unique<ledger::Writer>(mp.ledger_file, clock);
    std::map<std::string, size_t> by_id;
    for(const auto &f : mp.ticket_files()) {
        Ticket t;
        try {
            t = Ticket::from_dict(pyjson::read_json(f));
        } catch(const pyjson::PyError &) {
            continue;                               // OSError / ValueError / TypeError: skipped
        }
        TicketState st;
        st.ticket = t;
        st.file = f;
        std::error_code ec;
        st.cancel_requested = fs::exists(ManualPaths::cancel_file(f), ec);
        b.states.push_back(st);
        by_id[news_gate::idkey(t.id)] = b.states.size() - 1;   // a repeated id: the later ticket
    }
    for(const auto &r : b.ledger->records) {
        auto it = by_id.find(news_gate::idkey(get(r, "ticket")));
        if(it == by_id.end()) continue;
        TicketState &st = b.states[it->second];
        std::string ev = py_str(r.at("event"));
        if(ev == "ticket") {
            st.status = r.at("status");
            if(r.contains("reason")) st.reason = r.at("reason");
        } else if(ev == "placed") {
            J o = r.at("intent");
            o["status"] = "PLACED";
            o["filled_qty"] = 0;
            o["filled_price"] = nullptr;
            o["order_id"] = get(r, "order_id");
            o["placed_at"] = get(r, "time");
            o["day"] = get(r, "day");
            std::string leg = py_str(o.at("leg"));
            st.orders[py_str(o.at("client_order_id"))] = o;
            long long v = r.contains("version") ? r.at("version").get<long long>() : 1;
            auto vi = st.versions.find(leg);
            st.versions[leg] = vi == st.versions.end() ? std::max(0LL, v) : std::max(vi->second, v);
            if(!py_truthy(st.first_day)) st.first_day = r.contains("day") ? r.at("day") : J("");
        } else if(ev == "replaced") {
            std::string cid = py_str(r.at("client_order_id"));
            if(st.orders.contains(cid) && py_truthy(st.orders[cid]))
                for(auto x = r.begin(); x != r.end(); ++x)
                    if(x.key() == "limit_price" || x.key() == "stop_price" || x.key() == "quantity") st.orders[cid][x.key()] = x.value();
        } else if(ev == "status") {
            std::string cid = py_str(r.at("client_order_id"));
            if(st.orders.contains(cid) && py_truthy(st.orders[cid])) apply_fill(st, st.orders[cid], r);
        } else if(ev == "blocked") {
            st.blocked = r.contains("reason") ? r.at("reason") : J("");
        } else if(ev == "warning") {
            st.warned = true;
        } else if(ev == "error") {
            st.errors += 1;
        }
    }
    return b;
}

inline J summaries(const std::string &mode_dir) {
    Book b = load_book(ManualPaths(mode_dir), []() { return std::string("1970-01-01T00:00:00"); });
    J out = J::array();
    for(auto it = b.states.rbegin(); it != b.states.rend(); ++it) out.push_back(it->summary());
    return out;
}

// ---- cash and the capital reserve

inline double reserve_floor(const J &s) {
    return py_round(fnum(attr(s, "goal_base_capital"), "g") * fnum(attr(s, "goal_min_capital_pct"), "p") / 100, 2);
}

inline std::vector<std::string> buy_warnings(const J &s, const J &settled_cash, double cost, double auto_working = 0.0,
                                             double manual_working = 0.0) {
    std::vector<std::string> out;
    if(settled_cash.is_null()) return {"settled cash unknown: cannot check the capital reserve"};
    double free = fnum(settled_cash, "settled") - auto_working - manual_working;
    double after = free - cost, floor = reserve_floor(s);
    if(cost > free + 0.01)
        out.push_back("cost " + fmt_commas(cost, 2) + " is over the settled cash not already committed (" + fmt_commas(free, 2) +
                      "): it would spend unsettled cash (a good faith violation if sold before it settles) or be rejected");
    if(after < floor - 0.01)
        out.push_back("capital reserves low: settled cash after this buy " + fmt_commas(after, 2) + " is under the reserve " +
                      fmt_commas(floor, 2) + " (" + fmt_g(fnum(attr(s, "goal_min_capital_pct"), "p")) + "% of " +
                      fmt_commas(fnum(attr(s, "goal_base_capital"), "g"), 0) + ")");
    double mpd = fnum(attr(s, "max_position_dollars"), "max_position_dollars");
    if(after < mpd)
        out.push_back("leaves " + fmt_commas(after > 0 ? after : 0, 2) + ": under one SIP trader position (" + fmt_commas(mpd, 2) +
                      "), so the SIP trader opens smaller or no new positions");
    return out;
}

inline std::vector<std::string> limit_warnings(const Ticket &t, Opt last, double drift_pct = 5.0) {
    std::vector<std::string> out;
    if(!last || *last == 0.0) return out;
    double L = *last;
    for(auto &tr : t.tranches) {
        if(!py_truthy(tr.price)) continue;
        double p = fnum(tr.price, "p");
        if(std::fabs(p / L - 1) * 100 > std::max(drift_pct, 20.0))
            out.push_back("limit " + fmt("%.2f", p) + " is " + fmt("%.0f", std::fabs(p / L - 1) * 100) + "% from the last price " + fmt("%.2f", L));
    }
    std::vector<double> ps;
    for(auto &tr : t.tranches) if(py_truthy(tr.price)) ps.push_back(fnum(tr.price, "p"));
    if(t.side == "BUY" && t.order_type == "LIMIT") {
        double top = ps.empty() ? 0 : py_max_list(ps);
        if(top > L * (1 + drift_pct / 100))
            out.push_back("buy limit " + fmt("%.2f", top) + " is more than " + fmt_g(drift_pct) + "% over the last price " + fmt("%.2f", L) +
                          ": it fills at once, at the market");
    }
    if(t.side == "SHORT" && t.order_type == "LIMIT") {
        double low = ps.empty() ? 0 : py_min_list(ps);
        if(low != 0.0 && low < L * (1 - drift_pct / 100))
            out.push_back("short limit " + fmt("%.2f", low) + " is more than " + fmt_g(drift_pct) + "% under the last price " + fmt("%.2f", L) +
                          ": it fills at once, at the market");
    }
    return out;
}

inline std::vector<std::string> session_warnings(const Ticket &t, const std::string &now, const osacal::Closes &closes = osacal::builtin()) {
    std::string phase = risk::session_of(now, osacal::close_minute(now.substr(0, 10), closes));
    if(short_trader::weekday(now.substr(0, 10)) >= 5) return {"weekend: the orders go in on Monday"};
    if(phase == "regular") return {};
    if(!t.ext()) return {"outside 9:30-16:00: the orders go in at the open (allow extended hours to trade now)"};
    if(phase.empty()) return {"outside 4:00-20:00: the orders go in at 4:00"};
    return {};
}

// ---- working the tickets

class ManualTrader {
public:
    using Clock = std::function<std::string()>;
    using BarsLast = std::function<J(const std::string &)>;

    ManualTrader(const std::string &mode, const J &settings, const std::string &mode_dir, broker::Broker &b, Clock clock,
                 kill::KillSwitch *k = nullptr, BarsLast bars_last = nullptr, const J *auto_held = nullptr, double auto_working = 0.0,
                 const osacal::Closes &closes = osacal::builtin())
        : mode_(mode), s_(settings), mode_dir_(mode_dir), b_(b), clock_(clock), now_(clock()), day_(now_.substr(0, 10)),
          phase_(risk::session_of(now_, osacal::close_minute(day_, closes))), mp_(mode_dir), kill_(k), bars_last_(std::move(bars_last)),
          auto_working_(auto_working),
          rate_(mode_dir, settings, mode, [clock]() { return double(news_gate::parse_now_us(clock())) / 1e6; }) {
        if(auto_held) auto_held_ = *auto_held;
        else {
            ledger::DayState st = ledger::fold(ledger::read_records((fs::path(mode_dir) / (day_ + ".jsonl")).string()));
            auto_working_ = st.working_buy_cost();
            auto_held_ = J::object();
            for(auto &h : st.held()) auto_held_[h.first] = h.second->shares();
        }
    }

    std::vector<std::string> notes;

    std::string run() {
        book_ = load_book(mp_, clock_);
        std::vector<TicketState *> live;
        for(auto &s : book_.states) if(s.is("new") || s.is("active")) live.push_back(&s);
        if(live.empty()) return "manual: no open tickets";
        try {
            std::set<std::string> tickers;
            for(auto *s : live) tickers.insert(s->ticket.ticker);
            J prices = this->prices(tickers);
            if(!prices.empty()) {
                try { b_.call("update_prices", J{{"prices", prices}, {"now", now_}}); }
                catch(const broker::BrokerError &e) { if(e.bridge_class != "bridge") throw; }   // a broker without it
            }
            for(auto *st : live) sync(*st);
            bool trading_day = short_trader::weekday(day_) < 5;
            std::optional<J> positions;
            for(auto *stp : live) {
                TicketState &st = *stp;
                if(st.is("new")) {
                    auto errs = st.ticket.errors();
                    std::string reason;
                    for(size_t i = 0; i < errs.size(); i++) reason += (i ? "; " : "") + errs[i];
                    if(!reason.empty()) { set_status(st, "refused", reason); continue; }
                    set_status(st, "active");
                }
                if(st.cancel_requested) { cancel_ticket(st); continue; }
                expire(st);
                if(!st.is("active")) continue;
                if(st.ticket.dur() == "day" && py_truthy(st.first_day) && py_str(st.first_day) < day_) {
                    long long h = st.held();
                    std::string r = "today-only ticket: its day " + py_str(st.first_day) + " is over";
                    if(h && st.ticket.side == "BUY") r += "; " + std::to_string(h) + " shares stay in the account";
                    if(h && st.ticket.side == "SHORT") r += "; " + std::to_string(h) + " shares stay short";
                    set_status(st, "ended", r);
                    continue;
                }
                if(!trading_day || !may_trade(st)) continue;
                try {
                    if(st.ticket.side == "SELL" && st.orders.empty()) {
                        if(!positions) positions = b_.positions();
                        std::string reason = sell_check(st, *positions);
                        if(!reason.empty()) { set_status(st, "refused", reason); continue; }
                    }
                    if(st.ticket.side == "SHORT" && st.orders.empty()) {
                        if(!positions) positions = b_.positions();
                        std::string reason = short_check(st, *positions);
                        if(!reason.empty()) { set_status(st, "refused", reason); continue; }
                    }
                    const J &lj = get(prices, st.ticket.ticker);
                    Opt last = lj.is_number() ? Opt(lj.get<double>()) : Opt();      // NaN kept, as Python keeps it
                    if(st.ticket.side == "BUY" || st.ticket.side == "SHORT") {
                        entries(st, last);
                        if(!st.is("active")) continue;
                    }
                    exits(st, last);
                    finish(st);
                } catch(const broker::BrokerError &e) {
                    if(e.auth_failure()) throw;
                    record("error", st, J{{"message", e.what()}, {"status", e.status}, {"code", e.code}});
                    st.errors += 1;
                    notes.push_back(st.id() + " broker error: " + e.what());
                    if(st.errors >= MAX_TICKET_ERRORS) {
                        for(J *o : st.open_orders()) {
                            try { cancel(st, *o, "too many broker errors"); } catch(const broker::BrokerError &) {}
                        }
                        set_status(st, "refused", std::to_string(st.errors) + " broker errors, the last: " + e.what());
                    }
                }
            }
        } catch(const broker::BrokerError &e) {
            book_.ledger->append("error", J{{"message", e.what()}, {"status", e.status}, {"code", e.code}});
            return std::string("manual: broker error: ") + e.what();
        }
        long long open_n = 0;
        for(auto *s : live) if(s->is("active")) open_n++;
        std::string out = "manual: " + std::to_string(open_n) + " open ticket(s)";
        if(!notes.empty()) { out += "; "; for(size_t i = 0; i < notes.size(); i++) out += (i ? "; " : "") + notes[i]; }
        return out;
    }

    // on_place (personal 11/25: "a level 2 narrative for all trades"): called for each placed buy / sell that is not a
    // stop (ticker, side, shares); the trader writes the book read to the core's journal. Empty: nothing
    std::function<void(const std::string &, const std::string &, long long)> on_place;

private:
    std::string mode_;
    J s_;
    std::string mode_dir_;
    broker::Broker &b_;
    Clock clock_;
    std::string now_, day_, phase_;
    ManualPaths mp_;
    kill::KillSwitch *kill_;
    BarsLast bars_last_;
    J auto_held_ = J::object();
    double auto_working_;
    order_guard::OrderRate rate_;
    Book book_;

    void record(const std::string &event, TicketState &st, const J &data) {
        J d = J{{"ticket", st.ticket.id}, {"ticker", st.ticket.ticker}};
        for(auto it = data.begin(); it != data.end(); ++it) {
            if(it.key() == "ticket" || it.key() == "ticker" || it.key() == "event")
                throw RuleError("TypeError: got multiple values for keyword argument '" + it.key() + "'");
            d[it.key()] = it.value();
        }
        book_.ledger->append(event, d);
    }
    void set_status(TicketState &st, const std::string &status, const std::string &reason = "") {
        if(!(st.status == J(status) && st.reason == J(reason))) {
            record("ticket", st, J{{"status", status}, {"reason", reason}});
            st.status = status;
            st.reason = reason;
            notes.push_back(st.ticket.side + " " + st.ticket.ticker + " " + st.id() + ": " + status + (reason.empty() ? "" : " (" + reason + ")"));
        }
    }

    J prices(const std::set<std::string> &tickers) {
        J out = J::object();
        if(!bars_last_) return out;
        for(const auto &t : tickers) {            // sorted
            try {
                J v = bars_last_(t);
                if(v.is_number()) out[t] = v;
            } catch(...) {
            }
        }
        return out;
    }

    bool may_trade(const TicketState &st) const {
        if(phase_ == "regular") return true;
        return st.ticket.ext() && (phase_ == "pre" || phase_ == "post");
    }

    J status_rec(const J &d) {
        J rec = J::object();
        for(auto it = d.begin(); it != d.end(); ++it) if(it.key() != "client_order_id") rec[it.key()] = it.value();
        return rec;
    }

    void sync(TicketState &st) {
        for(J *o : st.open_orders()) {
            std::string cid = py_str(o->at("client_order_id"));
            J d = b_.order(cid);
            if(!py_truthy(d)) continue;
            const J &dq = get(d, "filled_qty"), &oq = get(*o, "filled_qty");
            if(!py_eq(get(d, "status"), get(*o, "status")) || !py_eq(py_truthy(dq) ? dq : J(0), py_truthy(oq) ? oq : J(0))) {
                J rec = status_rec(d);
                J data = J{{"client_order_id", cid}};
                for(auto it = rec.begin(); it != rec.end(); ++it) data[it.key()] = it.value();
                record("status", st, data);
                apply_fill(st, *o, rec);
            }
        }
    }

    void expire(TicketState &st) {
        for(J *o : st.open_orders()) {
            const J &dj = get(*o, "day");
            std::string d = py_truthy(dj) ? py_str(dj) : day_;
            if(d < day_) {
                const J &q = get(*o, "filled_qty");
                J rec = J{{"status", "EXPIRED"}, {"filled_qty", py_truthy(q) ? q : J(0)}, {"filled_price", get(*o, "filled_price")}};
                J data = J{{"client_order_id", o->at("client_order_id")}};
                for(auto it = rec.begin(); it != rec.end(); ++it) data[it.key()] = it.value();
                record("status", st, data);
                apply_fill(st, *o, rec);
            }
        }
    }

    long long pos_int(const J &positions, const std::string &t) const {
        const J &v = get(positions, t);
        return py_truthy(v) ? (long long)fnum(v, "position") : 0;
    }

    std::string sell_check(TicketState &st, const J &positions) {
        const std::string &t = st.ticket.ticker;
        long long others = 0;
        for(auto &s : book_.states)
            if(&s != &st && s.is("active") && s.ticket.ticker == t && s.ticket.side != "SHORT" &&
               (s.ticket.side == "SELL" || !s.ticket.targets.empty() || py_truthy(s.ticket.stop)))
                others += s.held();
        long long acct = pos_int(positions, t), auto_h = pos_int(auto_held_, t);
        long long free = acct - auto_h - others;
        if(st.ticket.shares() > free)
            return "sells " + std::to_string(st.ticket.shares()) + " " + t + " but only " + std::to_string(std::max(free, 0LL)) +
                   " are free (account " + std::to_string(acct) + ", SIP trader " + std::to_string(auto_h) + ", other tickets " +
                   std::to_string(others) + ")";
        return "";
    }

    std::string short_check(TicketState &st, const J &positions) {
        const std::string &t = st.ticket.ticker;
        long long held = pos_int(positions, t), auto_h = pos_int(auto_held_, t);
        if(held > 0 || auto_h > 0)
            return "the account holds " + std::to_string(held) + " " + t + " long (SIP trader " + std::to_string(auto_h) +
                   "): sell those shares, a short sale would sell them";
        return "";
    }

    void cancel_ticket(TicketState &st) {
        for(J *o : st.open_orders()) cancel(st, *o, "ticket cancelled");
        if(st.open_orders().empty()) {
            std::string held = st.ticket.side == "BUY" && st.held() ? "; " + std::to_string(st.held()) + " shares stay in the account" : "";
            if(st.ticket.side == "SHORT" && st.held()) held = "; " + std::to_string(st.held()) + " shares stay short (cover them by hand)";
            set_status(st, "cancelled", "cancelled by request" + held);
        }
    }

    planner::OrderIntent intent(const std::string &ticker, const std::string &leg, const std::string &side, const std::string &type,
                                long long qty, const std::string &cid, const std::string &purpose) const {
        planner::OrderIntent i;
        i.ticker = ticker; i.leg = leg; i.side = side; i.order_type = type; i.quantity = qty; i.client_order_id = cid; i.purpose = purpose;
        return i;
    }

    void block(TicketState &st, const std::string &reason) {
        if(!(st.blocked == J(reason))) {
            record("blocked", st, J{{"reason", reason}});
            st.blocked = reason;
        }
    }

    void entries(TicketState &st, Opt last) {
        const Ticket &t = st.ticket;
        bool shrt = t.side == "SHORT";
        const char *purpose = shrt ? "manual_short" : "manual_buy";
        struct Todo { std::string leg; long long qty; J price; };
        std::vector<Todo> todo;
        for(size_t i = 0; i < t.tranches.size(); i++) {
            std::string leg = "b" + std::to_string(i + 1);
            long long left = t.tranches[i].shares - py_round_int(st.leg_filled(leg));
            bool working = false;
            for(J *o : st.open_orders(purpose)) if(get(*o, "leg") == J(leg)) working = true;
            if(left <= 0 || working) continue;
            bool placed_today = false;
            for(const auto &o : st.orders) if(get(o, "leg") == J(leg) && get(o, "day") == J(day_)) placed_today = true;
            if(placed_today) continue;
            if(t.dur() == "day" && py_truthy(st.first_day) && !(st.first_day == J(day_))) continue;
            if(phase_ != "regular" && t.order_type == "MARKET") continue;
            todo.push_back({leg, left, t.tranches[i].price});
        }
        if(todo.empty()) return;
        if(kill_ && kill_->tripped()) {
            block(st, "kill switch: " + kill_->reason() + " (no new manual " + (shrt ? "short sales" : "buys") +
                          "; cancel the ticket or clear the switch)");
            return;
        }
        if(shrt) {
            std::string why = short_trader::short_gate(s_, b_, mode_, mode_dir_, day_, nullptr, true);
            if(!why.empty() && st.orders.empty()) { set_status(st, "refused", "sell short not available: " + why); return; }
            if(!why.empty()) { block(st, "sell short not available now: " + why); return; }
            for(auto &x : todo) {
                long long version = (st.versions.count(x.leg) ? st.versions[x.leg] : 0) + 1;
                planner::OrderIntent i = intent(t.ticker, x.leg, "SHORT", "LIMIT", x.qty, client_order_id(day_, st.id(), x.leg, version), purpose);
                i.limit_price = num(x.price);
                i.session = t.ext() ? "ALL" : "CORE";
                place(st, {i}, version);
            }
            return;
        }
        std::vector<double> parts;
        for(auto &x : todo) {
            double p = py_truthy(x.price) ? fnum(x.price, "p") : (last && *last != 0.0 ? *last : 0.0);
            parts.push_back(double(x.qty) * p);
        }
        double cost = parts.empty() ? 0.0 : py_sum(parts);
        std::vector<double> mw;
        for(auto &s : book_.states) if(s.is("active")) mw.push_back(s.working_buy_cost());
        double manual_working = mw.empty() ? 0.0 : py_sum(mw);
        J settled;
        try { settled = b_.settled_cash(); } catch(const broker::BrokerError &) { settled = J(); }
        for(const auto &w : buy_warnings(s_, settled, cost, auto_working_, manual_working)) record("warning", st, J{{"message", w}});
        std::string session = t.ext() ? "ALL" : "CORE";
        for(auto &x : todo) {
            long long version = (st.versions.count(x.leg) ? st.versions[x.leg] : 0) + 1;
            planner::OrderIntent i = intent(t.ticker, x.leg, "BUY", t.order_type, x.qty, client_order_id(day_, st.id(), x.leg, version), "manual_buy");
            if(t.order_type == "LIMIT") i.limit_price = num(x.price);
            i.session = t.order_type == "LIMIT" ? session : "CORE";
            place(st, {i}, version);
        }
    }

    std::vector<planner::OrderIntent> exit_plan(TicketState &st, const std::vector<Tranche> &targets, long long held, bool extended) {
        const Ticket &t = st.ticket;
        bool shrt = t.side == "SHORT";
        std::string side = shrt ? "BUY" : "SELL", purpose = shrt ? "manual_cover" : "manual_sell";
        std::string session = t.ext() ? "ALL" : "CORE";
        struct Leg { long long i, qty; J price; };
        std::vector<Leg> legs;
        long long covered = 0;
        if(!targets.empty()) {
            std::vector<Leg> left;
            for(size_t i = 0; i < targets.size(); i++) {
                long long q = targets[i].shares - py_round_int(st.leg_filled("t" + std::to_string(i + 1)));
                if(q > 0) left.push_back({(long long)i + 1, q, targets[i].price});
            }
            if(left.empty()) left.push_back({(long long)targets.size(), held, targets.back().price});
            std::vector<long long> w;
            for(auto &l : left) w.push_back(l.qty);
            auto split = weighted_split(held, w);
            for(size_t k = 0; k < left.size() && k < split.size(); k++) if(split[k] > 0) legs.push_back({left[k].i, split[k], left[k].price});
            for(auto &l : legs) covered += l.qty;
        }
        std::vector<planner::OrderIntent> out;
        auto ver = [&](const std::string &leg) { return (st.versions.count(leg) ? st.versions[leg] : 0) + 1; };
        bool stop = py_truthy(t.stop);
        for(auto &l : legs) {
            std::string leg = "t" + std::to_string(l.i);
            long long v = ver(leg);
            if(t.order_type == "MARKET" && t.side == "SELL") {
                if(extended) continue;
                out.push_back(intent(t.ticker, leg, "SELL", "MARKET", l.qty, client_order_id(day_, st.id(), leg, v), "manual_sell"));
                continue;
            }
            if(stop && !extended) {
                std::string combo = client_order_id(day_, st.id(), "c" + std::to_string(l.i), v);
                planner::OrderIntent a = intent(t.ticker, leg, side, "LIMIT", l.qty, client_order_id(day_, st.id(), leg, v), purpose);
                a.limit_price = num(l.price); a.combo_type = "OCO"; a.combo_id = combo;
                std::string sl = "s" + std::to_string(l.i);
                planner::OrderIntent b = intent(t.ticker, sl, side, "STOP_LOSS", l.qty, client_order_id(day_, st.id(), sl, v), purpose);
                b.stop_price = num(t.stop); b.combo_type = "OCO"; b.combo_id = combo;
                out.push_back(a);
                out.push_back(b);
            } else {
                planner::OrderIntent a = intent(t.ticker, leg, side, "LIMIT", l.qty, client_order_id(day_, st.id(), leg, v), purpose);
                a.limit_price = num(l.price); a.session = session;
                out.push_back(a);
            }
        }
        long long rest = held - covered;
        if(rest > 0 && stop && !extended) {
            long long v = ver("sx");
            planner::OrderIntent a = intent(t.ticker, "sx", side, "STOP_LOSS", rest, client_order_id(day_, st.id(), "sx", v), purpose);
            a.stop_price = num(t.stop);
            out.push_back(a);
        }
        if(extended && !t.ext()) return {};
        return out;
    }

    void exits(TicketState &st, Opt last) {
        const Ticket &t = st.ticket;
        bool shrt = t.side == "SHORT";
        std::string side = shrt ? "BUY" : "SELL";
        const char *purpose = shrt ? "manual_cover" : "manual_sell";
        double slip = fnum(attr(s_, "ext_stop_slippage_pct"), "ext_stop_slippage_pct") / 100;
        long long held = st.held();
        const std::vector<Tranche> &targets = t.side == "SELL" ? t.tranches : t.targets;
        std::vector<J *> open_exits = st.open_orders(purpose), stopping;
        for(J *o : open_exits) if(get(*o, "leg") == J("ws")) stopping.push_back(o);
        auto lp = [](const J *o) { const J &l = get(*o, "limit_price"); return py_truthy(l) ? fnum(l, "l") : 0.0; };
        if(!stopping.empty()) {
            if(last && *last != 0.0) {
                for(J *o : stopping) {
                    if(shrt) {
                        double price = py_round(*last * (1 + slip), 2);
                        if(lp(o) < price - 0.005) replace(st, *o, J{{"limit_price", price}});
                    } else {
                        double price = py_round(*last * (1 - slip), 2);
                        if(lp(o) > price + 0.005) replace(st, *o, J{{"limit_price", price > 0.01 ? price : 0.01}});
                    }
                }
            }
            return;
        }
        if(held <= 0) {
            for(J *o : open_exits) cancel(st, *o, shrt ? "nothing left to cover" : "nothing left to sell");
            return;
        }
        if(targets.empty() && !py_truthy(t.stop)) return;
        bool extended = phase_ != "regular";
        bool hit = last && py_truthy(t.stop) && (shrt ? *last >= fnum(t.stop, "stop") : *last <= fnum(t.stop, "stop"));
        if(extended && hit) {
            for(J *o : open_exits)
                cancel(st, *o, "watched stop " + fmt("%.2f", fnum(t.stop, "stop")) + ": last " + fmt("%.2f", *last));
            if(!st.open_orders(purpose).empty()) return;
            long long version = (st.versions.count("ws") ? st.versions["ws"] : 0) + 1;
            record("ext_stop", st, J{{"last", *last}, {"stop", t.stop}, {"session", phase_.empty() ? J() : J(phase_)}});
            double price = shrt ? py_round(*last * (1 + slip), 2) : std::max(py_round(*last * (1 - slip), 2), 0.01);
            planner::OrderIntent i = intent(t.ticker, "ws", side, "LIMIT", held, client_order_id(day_, st.id(), "ws", version), purpose);
            i.limit_price = price;
            i.session = "ALL";
            place(st, {i}, version);
            return;
        }
        auto want = exit_plan(st, targets, held, extended);
        using K = std::tuple<std::string, long long, std::string>;
        std::vector<K> have, wantk;
        for(J *o : open_exits) {
            const J &q = get(*o, "filled_qty");
            have.push_back(K(py_str(o->at("leg")), (long long)(fnum(o->at("quantity"), "q") - (py_truthy(q) ? fnum(q, "q") : 0.0)),
                             py_str(o->at("order_type"))));
        }
        for(auto &i : want) wantk.push_back(K(i.leg, i.quantity, i.order_type));
        std::sort(have.begin(), have.end());
        std::sort(wantk.begin(), wantk.end());
        if(have == wantk) return;
        if(!open_exits.empty()) {
            for(J *o : open_exits)
                cancel(st, *o, std::string("re-place the ") + (shrt ? "covers" : "sells") + " for " + std::to_string(held) + " shares (" +
                                   (phase_.empty() ? "closed" : phase_) + " session)");
            if(!st.open_orders(purpose).empty()) return;
            want = exit_plan(st, targets, held, extended);
        }
        std::vector<std::string> order;
        std::map<std::string, std::vector<planner::OrderIntent>> groups;
        for(auto &i : want) {
            std::string k = !i.combo_id.empty() ? i.combo_id : i.client_order_id;
            if(!groups.count(k)) order.push_back(k);
            groups[k].push_back(i);
        }
        for(auto &k : order) {
            auto &g = groups[k];
            const std::string &cid = g[0].client_order_id;
            place(st, g, std::stoll(cid.substr(cid.rfind('v') + 1)));
        }
    }

    void finish(TicketState &st) {
        const Ticket &t = st.ticket;
        auto entries_left = [&]() {
            for(size_t i = 0; i < t.tranches.size(); i++)
                if(t.tranches[i].shares - py_round_int(st.leg_filled("b" + std::to_string(i + 1))) > 0) return true;
            return false;
        };
        auto avg = [](const J &v) { return fmt("%.2f", py_truthy(v) ? fnum(v, "a") : 0.0); };
        if(t.side == "SHORT") {
            if(entries_left() || !st.open_orders("manual_short").empty() || st.held() > 0 || !st.open_orders().empty()) return;
            std::string what = "sold short " + std::to_string((long long)st.sold) + " at " + avg(st.avg_sell());
            if(st.bought != 0.0) what += ", covered " + std::to_string((long long)st.bought) + " at " + avg(st.avg_buy());
            set_status(st, "done", what);
            return;
        }
        if(t.side == "SELL") {
            if(st.held() <= 0 && st.open_orders().empty())
                set_status(st, "done", "sold " + std::to_string((long long)st.sold) + " at " + avg(st.avg_sell()));
            return;
        }
        if(entries_left() || !st.open_orders("manual_buy").empty()) return;
        if((!t.targets.empty() || py_truthy(t.stop)) && st.held() > 0) return;
        if(st.open_orders().empty()) {
            std::string what = "bought " + std::to_string((long long)st.bought) + " at " + avg(st.avg_buy());
            if(st.sold != 0.0) what += ", sold " + std::to_string((long long)st.sold) + " at " + avg(st.avg_sell());
            set_status(st, "done", what);
        }
    }

    // ---- broker calls, each a manual ledger line

    std::set<std::string> manual_held() {
        std::set<std::string> out;
        try {
            J p = b_.positions();
            if(p.is_object()) for(auto it = p.begin(); it != p.end(); ++it) if((py_truthy(*it) ? fnum(*it, "q") : 0.0) > 0) out.insert(it.key());
        } catch(const broker::BrokerError &) {
        }
        return out;
    }

    void guard(const std::string &kind, const std::vector<planner::OrderIntent> &intents, bool reducing) {
        J buys = J::array();
        std::vector<std::string> order;
        std::map<std::string, long long> count;
        for(const auto &i : intents) {
            if(upper(i.side) == "BUY" && !manual_held().count(i.ticker)) {
                if(!count.count(i.ticker)) order.push_back(i.ticker);
                count[i.ticker]++;
            }
        }
        for(auto &t : order) buys.push_back(J::array({t, count[t]}));
        if(!buys.empty()) {
            std::pair<std::string, bool> r{"", false};
            // check_buys: the per-ticker rule first, then (with a position cap) the broker's positions and working buys
            for(const auto &b : buys) {
                std::string why = order_guard::entry_buys_refusal(s_, py_str(b[0]), b[1].get<long long>(), J::array());
                if(!why.empty()) { r = {why, false}; break; }
            }
            if(r.first.empty() && order_guard::position_cap(s_, mode_)) {
                J held;
                std::string perr;
                try { held = b_.positions(); } catch(const std::exception &e) { perr = e.what(); }
                std::vector<std::string> working;
                if(perr.empty()) {
                    try {
                        J d = b_.call("open_order_details", J::object());
                        if(d.is_object())
                            for(auto it = d.begin(); it != d.end(); ++it) {
                                const J &x = *it;
                                std::string side = upper(py_truthy(get(x, "side")) ? py_str(get(x, "side")) : "");
                                if(side == "BUY" && py_truthy(get(x, "symbol"))) working.push_back(py_str(get(x, "symbol")));
                            }
                    } catch(const std::exception &) {
                    }
                }
                r = order_guard::check_buys(s_, mode_, buys, J::array(), held, working, false, perr);
            }
            if(!r.first.empty()) {
                if(r.second) kill::trip_kill(kill_, r.first, mode_, now_);
                throw broker::BrokerError(r.first, J(400), "ORDER_GUARD_REFUSED");
            }
        }
        std::string why = rate_.admit(kind, intents.empty() ? 1 : (long long)intents.size(), reducing);
        if(!why.empty()) {
            kill::trip_kill(kill_, why, mode_, now_);
            throw broker::BrokerError(why, J(400), "ORDER_GUARD_REFUSED");
        }
    }

    void place(TicketState &st, const std::vector<planner::OrderIntent> &intents, long long version) {
        bool all_sell = true;
        for(auto &i : intents) if(upper(i.side) != "SELL") all_sell = false;
        guard("place", intents, all_sell);
        J orders = J::array();
        for(auto &i : intents) orders.push_back(planner::to_webull(i));
        J combo = intents[0].combo_type == "OCO" ? J(intents[0].combo_id) : J();
        if(combo.is_null()) b_.preview(orders, J());
        else for(const auto &o : orders) { J x = o; x["combo_type"] = "NORMAL"; b_.preview(J::array({x}), J()); }
        J res = b_.place(orders, combo);
        for(auto &i : intents) {
            record("placed", st, J{{"intent", i.record()}, {"order_id", res.is_object() ? get(res, "order_id") : J()}, {"version", version},
                                   {"day", day_}});
            J o = i.record();
            o["status"] = "PLACED";
            o["filled_qty"] = 0;
            o["filled_price"] = nullptr;
            o["day"] = day_;
            st.orders[i.client_order_id] = o;
            st.versions[i.leg] = std::max(st.versions.count(i.leg) ? st.versions[i.leg] : 0LL, version);
            if(!py_truthy(st.first_day)) st.first_day = day_;
            Opt x = (i.limit_price && *i.limit_price != 0.0) ? i.limit_price : i.stop_price;   // limit_price or stop_price
            notes.push_back(st.id() + " placed " + i.side + " " + i.ticker + " " + i.leg + " " + i.order_type + " x" +
                            std::to_string(i.quantity) + ((x && *x != 0.0) ? " @ " + float_str(*x) : ""));
        }
        if(on_place)
            for(auto &i : intents)
                if(upper(i.order_type).find("STOP") == std::string::npos) {
                    try { on_place(i.ticker, upper(i.side), (long long)i.quantity); } catch(const std::exception &) {}
                }
        for(auto &i : intents) {
            if(i.order_type != "MARKET") continue;
            J d = b_.order(i.client_order_id);
            J &o = st.orders[i.client_order_id];
            const J &dq = get(d, "filled_qty"), &oq = get(o, "filled_qty");
            if(py_truthy(d) && (!py_eq(get(d, "status"), get(o, "status")) || !py_eq(py_truthy(dq) ? dq : J(0), py_truthy(oq) ? oq : J(0)))) {
                J rec = status_rec(d);
                J data = J{{"client_order_id", i.client_order_id}};
                for(auto it = rec.begin(); it != rec.end(); ++it) data[it.key()] = it.value();
                record("status", st, data);
                apply_fill(st, o, rec);
            }
        }
    }

    void replace(TicketState &st, J &o, const J &change) {
        guard("replace", {}, false);
        std::string cid = py_str(o.at("client_order_id"));
        b_.replace(cid, get(change, "quantity"), get(change, "limit_price"), get(change, "stop_price"));
        J data = J{{"client_order_id", cid}};
        for(auto it = change.begin(); it != change.end(); ++it) data[it.key()] = it.value();
        record("replaced", st, data);
        for(auto it = change.begin(); it != change.end(); ++it) o[it.key()] = it.value();
    }

    void cancel(TicketState &st, J &o, const std::string &reason) {
        guard("cancel", {}, true);
        std::string cid = py_str(o.at("client_order_id"));
        b_.cancel(cid);
        record("cancel_requested", st, J{{"client_order_id", cid}, {"reason", reason}});
        J d = b_.order(cid);
        if(py_truthy(d) && !py_eq(get(d, "status"), get(o, "status"))) {
            J rec = status_rec(d);
            J data = J{{"client_order_id", cid}};
            for(auto it = rec.begin(); it != rec.end(); ++it) data[it.key()] = it.value();
            record("status", st, data);
            apply_fill(st, o, rec);
        }
    }
};

}  // namespace manual
}  // namespace otr

#endif
