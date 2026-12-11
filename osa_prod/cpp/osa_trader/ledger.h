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

// ledger.h: one trading day's journal folded into the numbers the trader and the risk checks need.
//
// The C++ production version of the fold in python/osa_sip/osa_sip/broker/ledger.py (Holding, DayState,
// Ledger._fold / _apply_fill; the Python file stays the development version and the reference; tests:
// python/osa_sip/tests/test_trader_risk_cpp.py). The records are the ledger's JSON lines. In osa_prod the trader
// writes them as trade objects (Decision / Order / Fill / Trade) and this fold reads those; the record kinds and
// the folding rules are the same.

#ifndef OSA_TRADER_LEDGER_H
#define OSA_TRADER_LEDGER_H

#include <cstdio>
#include <cstdlib>
#include <filesystem>
#include <fstream>
#include <functional>
#include <sstream>
#include <map>
#include <set>
#include <tuple>

#include "trader_py.h"

namespace otr {
namespace ledger {

inline bool open_status(const std::string &s) {
    return s == "PLACED" || s == "SUBMITTED" || s == "PENDING" || s == "PARTIAL_FILLED";
}

// An insertion-ordered map (a Python dict)
template <class V>
struct OMap {
    std::vector<std::string> keys;
    std::map<std::string, V> m;
    V &operator[](const std::string &k) {
        auto it = m.find(k);
        if(it == m.end()) { keys.push_back(k); return m[k]; }
        return it->second;
    }
    V *find(const std::string &k) { auto it = m.find(k); return it == m.end() ? nullptr : &it->second; }
    const V *find(const std::string &k) const { auto it = m.find(k); return it == m.end() ? nullptr : &it->second; }
    bool has(const std::string &k) const { return m.count(k) > 0; }
    size_t size() const { return keys.size(); }
};

struct Holding {
    double bought = 0, cost = 0, sold = 0, proceeds = 0;
    long long rounds = 0;
    double closed = 0, r_bought = 0, r_cost = 0, r_sold = 0, r_proceeds = 0, carry_cost = 0;
    long long shares() const { return py_round_int(bought - sold); }
    double avg_cost() const { return r_bought != 0.0 ? r_cost / r_bought : 0.0; }
    double realized() const { return closed + r_proceeds - avg_cost() * r_sold; }
    void buy(double qty, double price) {
        if(rounds == 0 || (shares() <= 0 && r_sold > 0)) {
            closed = rounds ? realized() : 0.0;
            r_bought = r_cost = r_sold = r_proceeds = 0.0;
            rounds++;
        }
        bought += qty;
        cost += qty * price;
        r_bought += qty;
        r_cost += qty * price;
    }
    void sell(double qty, double price) {
        sold += qty;
        proceeds += qty * price;
        r_sold += qty;
        r_proceeds += qty * price;
    }
    J record() const {
        return {{"bought", bought}, {"cost", cost}, {"sold", sold}, {"proceeds", proceeds}, {"rounds", rounds},
                {"closed", closed}, {"r_bought", r_bought}, {"r_cost", r_cost}, {"r_sold", r_sold},
                {"r_proceeds", r_proceeds}, {"carry_cost", carry_cost}, {"shares", shares()}, {"avg_cost", avg_cost()},
                {"realized", realized()}};
    }
};

inline double fget(const J &o, const char *k, double d = 0.0) {
    Opt v = num(get(o, k));
    return v ? *v : d;
}
// float(x or 0)
inline double f_or0(const J &v) {
    if(!py_truthy(v)) return 0.0;
    return reg::to_float(v, "float");
}
// prices.get(t) or fallback
inline double price_or(const J &prices, const std::string &t, double fallback) {
    const J &p = get(prices, t);
    return py_truthy(p) ? fnum(p, "price") : fallback;
}

struct DayState {
    OMap<J> orders;                      // client_order_id -> order record
    OMap<Holding> holdings;              // ticker -> Holding
    OMap<J> entry_modes, exit_modes, exit_versions, stops;
    J start_cash;                        // null until the first cycle
    long long placed = 0, error_streak = 0;
    bool flattened = false;
    J rejects = J::array();
    OMap<J> fallbacks;                   // ticker -> [session, time]
    OMap<J> lockouts;                    // ticker -> session

    std::vector<const J *> open_orders(const std::string *ticker = nullptr, const std::string *purpose = nullptr) const {
        std::vector<const J *> out;
        for(const auto &k : orders.keys) {
            const J &o = *orders.find(k);
            if(!open_status(py_str(get(o, "status")))) continue;
            if(ticker && py_str(get(o, "ticker")) != *ticker) continue;
            if(purpose && py_str(get(o, "purpose")) != *purpose) continue;
            out.push_back(&o);
        }
        return out;
    }
    std::vector<std::pair<std::string, const Holding *>> held() const {
        std::vector<std::pair<std::string, const Holding *>> out;
        for(const auto &k : holdings.keys) {
            const Holding *h = holdings.find(k);
            if(h->shares() > 0) out.push_back({k, h});
        }
        return out;
    }
    double working_buy_cost() const {
        std::string entry = "entry";
        std::vector<double> parts;
        for(const J *o : open_orders(nullptr, &entry))
            parts.push_back((fnum(get(*o, "quantity"), "quantity") - fget(*o, "filled_qty", 0)) * price_or(*o, "limit_price", 0) +
                            0.0);
        return parts.empty() ? 0.0 : py_sum(parts);
    }
    double bought_cost() const {
        std::vector<double> parts;
        for(const auto &k : holdings.keys) { const Holding *h = holdings.find(k); parts.push_back(h->cost - h->carry_cost); }
        return parts.empty() ? 0.0 : py_sum(parts);
    }
    double exposure(const J &prices) const {
        std::vector<double> parts;
        for(auto &p : held()) parts.push_back(double(p.second->shares()) * price_or(prices, p.first, p.second->avg_cost()));
        double heldv = parts.empty() ? 0.0 : py_sum(parts);
        return heldv + working_buy_cost();
    }
    double sold_proceeds() const {
        std::vector<double> parts;
        for(const auto &k : holdings.keys) parts.push_back(holdings.find(k)->proceeds);
        return parts.empty() ? 0.0 : py_sum(parts);
    }
    double day_pnl(const J &prices) const {
        std::vector<double> r, u;
        for(const auto &k : holdings.keys) r.push_back(holdings.find(k)->realized());
        for(auto &p : held()) u.push_back(double(p.second->shares()) * (price_or(prices, p.first, p.second->avg_cost()) - p.second->avg_cost()));
        return (r.empty() ? 0.0 : py_sum(r)) + (u.empty() ? 0.0 : py_sum(u));
    }
    // the same sums as Python's sum(): the int 0 when nothing is summed
    J bought_cost_j() const { return holdings.keys.empty() ? J(0LL) : J(bought_cost()); }
    J sold_proceeds_j() const { return holdings.keys.empty() ? J(0LL) : J(sold_proceeds()); }
    J working_buy_cost_j() const {
        std::string entry = "entry";
        auto os = open_orders(nullptr, &entry);
        if(os.empty()) return J(0LL);
        bool all_int = true;
        for(const J *o : os) {
            const J &lp = get(*o, "limit_price"), &q = get(*o, "quantity");
            J fq = o->contains("filled_qty") ? o->at("filled_qty") : J(0);
            if(py_truthy(lp) || !q.is_number_integer() || !fq.is_number_integer()) all_int = false;
        }
        return all_int ? J(0LL) : J(working_buy_cost());
    }
    J day_pnl_j(const J &prices) const { return (holdings.keys.empty() && held().empty()) ? J(0LL) : J(day_pnl(prices)); }
    J entries() const {
        J out = J::object();
        for(const auto &k : orders.keys) {
            const J &o = *orders.find(k);
            if(py_str(get(o, "purpose")) != "entry") continue;
            std::string t = py_str(get(o, "ticker"));
            const Holding *h = holdings.find(t);
            if((h && h->bought > 0) || open_status(py_str(get(o, "status")))) {
                std::string at = py_truthy(get(o, "placed_at")) ? py_str(get(o, "placed_at")) : "";
                if(!out.contains(t) || at < out[t].get<std::string>()) out[t] = at;
            }
        }
        return out;
    }
    std::set<std::string> tickers_traded() const {
        std::set<std::string> s;
        for(const auto &k : orders.keys) {
            const J &o = *orders.find(k);
            if(py_str(get(o, "purpose")) == "entry") s.insert(py_str(get(o, "ticker")));
        }
        return s;
    }
    J state_json() const;
};

// reject_key: (ticker, side, order_type, round(price, 2) or None)
inline J reject_key(const J &r) {
    const J &p = get(r, "price");
    return J::array({get(r, "ticker"), get(r, "side"), get(r, "order_type"),
                     p.is_null() ? J() : J(py_round(reg::to_float(p, "price"), 2))});
}

inline void apply_fill(DayState &s, J &o, const J &r) {
    double new_qty = f_or0(get(r, "filled_qty"));
    const J &price = get(r, "filled_price");
    double delta = new_qty - f_or0(get(o, "filled_qty"));
    if(delta > 0 && !price.is_null()) {
        Holding &h = s.holdings[py_str(get(o, "ticker"))];
        double pr = reg::to_float(price, "filled_price");
        if(py_str(get(o, "side")) == "BUY") h.buy(delta, pr);
        else h.sell(delta, pr);
    }
    if(r.contains("status")) o["status"] = r["status"];
    o["filled_qty"] = py_max(new_qty, f_or0(get(o, "filled_qty")));
    if(!price.is_null()) o["filled_price"] = price;
}

inline DayState fold(const J &records) {
    DayState s;
    if(!records.is_array()) return s;
    for(const auto &r : records) {
        std::string ev = py_str(r.at("event"));
        if(ev == "start_of_day" && s.start_cash.is_null()) {
            s.start_cash = get(r, "settled_cash");
        } else if(ev == "entry_mode") {
            std::string t = py_str(r.at("ticker"));
            if(!s.entry_modes.has(t)) s.entry_modes[t] = r.at("mode");
        } else if(ev == "exit_mode") {
            s.exit_modes[py_str(r.at("ticker"))] = r.at("mode");
        } else if(ev == "placed") {
            J o = r.at("intent");
            o["status"] = "PLACED"; o["filled_qty"] = 0; o["filled_price"] = nullptr;
            o["order_id"] = get(r, "order_id"); o["placed_at"] = get(r, "time");
            std::string cid = py_str(o.at("client_order_id"));
            s.orders[cid] = o;
            s.placed++;
            if(py_str(o.at("purpose")) == "exit") {
                std::string t = py_str(o.at("ticker"));
                s.exit_versions[t] = r.contains("version") ? r["version"] : J(1);
                if(py_str(o.at("order_type")) == "STOP_LOSS") s.stops[t] = get(o, "stop_price");
            }
        } else if(ev == "replaced") {
            J *o = s.orders.find(py_str(r.at("client_order_id")));
            if(o) {
                for(const char *k : {"limit_price", "stop_price", "quantity"})
                    if(r.contains(k)) (*o)[k] = r[k];
                if(py_str(get(*o, "order_type")) == "STOP_LOSS" && !get(r, "stop_price").is_null())
                    s.stops[py_str(get(*o, "ticker"))] = r["stop_price"];
            }
            s.placed++;
        } else if(ev == "status") {
            J *o = s.orders.find(py_str(r.at("client_order_id")));
            if(o) apply_fill(s, *o, r);
        } else if(ev == "stop_level") {
            s.stops[py_str(r.at("ticker"))] = r.at("stop_price");
        } else if(ev == "error") {
            if(!r.contains("counts") || py_truthy(r["counts"])) s.error_streak++;
        } else if(ev == "reject") {
            if(!r.contains("counts") || py_truthy(r["counts"])) s.rejects.push_back(r);
        } else if(ev == "exit_fallback") {
            s.fallbacks[py_str(r.at("ticker"))] = J::array({get(r, "session"), py_truthy(get(r, "time")) ? get(r, "time") : J("")});
        } else if(ev == "lockout") {
            s.lockouts[py_str(r.at("ticker"))] = get(r, "session");
        } else if(ev == "cycle_ok") {
            s.error_streak = 0;
        } else if(ev == "flattened") {
            s.flattened = true;
        } else if(ev == "adopted_carry") {
            Holding &h = s.holdings[py_str(r.at("ticker"))];
            const J &mark = get(r, "mark");
            double cost = py_truthy(mark) ? reg::to_float(mark, "mark") : f_or0(get(r, "avg_cost"));
            double sh = f_or0(get(r, "shares"));
            h.buy(sh, cost);
            h.carry_cost += sh * cost;
        }
    }
    return s;
}

inline J DayState::state_json() const {
    J out = J::object();
    J o = J::object();
    for(const auto &k : orders.keys) o[k] = *orders.find(k);
    out["orders"] = o;
    J h = J::object();
    for(const auto &k : holdings.keys) h[k] = holdings.find(k)->record();
    out["holdings"] = h;
    auto dump = [](const OMap<J> &m) { J x = J::object(); for(const auto &k : m.keys) x[k] = *m.find(k); return x; };
    out["entry_modes"] = dump(entry_modes); out["exit_modes"] = dump(exit_modes);
    out["exit_versions"] = dump(exit_versions); out["stops"] = dump(stops);
    out["start_cash"] = start_cash; out["placed"] = placed; out["error_streak"] = error_streak;
    out["flattened"] = flattened; out["rejects"] = rejects;
    out["fallbacks"] = dump(fallbacks); out["lockouts"] = dump(lockouts);
    return out;
}

// DayState.reject_count / ticker_rejects / fallback_pending
inline long long reject_count(const DayState &st, const J &key) {
    long long n = 0;
    for(const auto &r : st.rejects) if(reject_key(r) == key) n++;
    return n;
}
inline std::vector<J> ticker_rejects(const DayState &st, const std::string &ticker, const std::string &session, const char *purpose = nullptr) {
    std::vector<J> out;
    std::string ses = session.empty() ? "closed" : session;
    for(const auto &r : st.rejects)
        if(get(r, "ticker") == J(ticker) && get(r, "session") == J(ses) && (!purpose || get(r, "purpose") == J(purpose))) out.push_back(r);
    return out;
}

// Read a ledger file: one JSON record a line; a torn line (a crash) is skipped
inline J read_records(const std::string &path) {
    J recs = J::array();
    std::ifstream f(path);
    std::string line;
    while(std::getline(f, line)) {
        std::string t = strip(line);
        if(t.empty()) continue;
        J r;
        if(reg::loads(t, r)) recs.push_back(r);
    }
    return recs;
}

// The day's journal for writing (ledger.Ledger): the records read at start (a torn line skipped) plus every append.
// append writes {time, event, **data} as json.dumps does (', ' / ': ', ensure_ascii), one line, ending a torn last
// line first. clock: the naive US Eastern now as ISO text (the record's time is its first 19 characters).
class Writer {
public:
    Writer(const std::string &path, std::function<std::string()> clock) : path_(path), clock_(std::move(clock)) {
        records = read_records_py(path);
    }
    J records = J::array();

    // data: an object whose keys follow time and event in order (a 'time' or 'event' key replaces those values)
    const J &append(const std::string &event, const J &data = J::object()) {
        J rec = J::object();
        rec["time"] = clock_().substr(0, 19);
        rec["event"] = event;
        if(data.is_object()) for(auto it = data.begin(); it != data.end(); ++it) rec[it.key()] = it.value();
        std::error_code ec;
        std::filesystem::create_directories(std::filesystem::path(path_).parent_path(), ec);
        std::string line = dumps_compact(rec) + "\n";
        FILE *f = std::fopen(path_.c_str(), "a+b");
        if(!f) throw RuleError("ledger " + path_ + ": cannot open");
        if(std::fseek(f, 0, SEEK_END) == 0 && std::ftell(f) > 0) {
            std::fseek(f, -1, SEEK_END);
            int c = std::fgetc(f);
            if(c != '\n') line = "\n" + line;
            std::fseek(f, 0, SEEK_END);
        }
        // tests only: OSA_TEST_LEDGER_FAIL_EVENT=EVENT fails that event's write as a full disk would (never set in production)
        const char *fail_ev = std::getenv("OSA_TEST_LEDGER_FAIL_EVENT");
        bool test_fail = fail_ev && *fail_ev && event == fail_ev;
        bool ok = !test_fail && std::fwrite(line.data(), 1, line.size(), f) == line.size();
        ok = std::fflush(f) == 0 && ok;
        ok = std::fclose(f) == 0 && ok;
        // a ledger line that could not be written (disk full) ends the run loudly: an order whose "placed" line is lost
        // would be an unseen position (review round 3)
        if(!ok) throw LedgerWriteError("ledger " + path_ + ": write failed (" + event + ")");
        records.push_back(rec);
        return records.back();
    }

    // Path.read_text().splitlines(), each stripped line json.loads'ed (a bad one skipped)
    static J read_records_py(const std::string &path) {
        J recs = J::array();
        std::ifstream f(path, std::ios::binary);
        if(!f) return recs;
        std::stringstream ss;
        ss << f.rdbuf();
        std::string text = ss.str(), cur;
        auto flush = [&]() {
            std::string t = strip(cur);
            cur.clear();
            if(t.empty()) return;
            J r;
            if(reg::loads(t, r)) recs.push_back(r);
        };
        for(size_t i = 0; i < text.size(); i++) {
            char c = text[i];
            if(c == '\n' || c == '\r' || c == '\v' || c == '\f' || c == '\x1c' || c == '\x1d' || c == '\x1e') {
                if(c == '\r' && i + 1 < text.size() && text[i + 1] == '\n') i++;
                flush();
            } else cur += c;
        }
        flush();
        return recs;
    }

private:
    std::string path_;
    std::function<std::string()> clock_;
};

}  // namespace ledger
}  // namespace otr

#endif
