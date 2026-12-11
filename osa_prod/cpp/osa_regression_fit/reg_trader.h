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

// reg_trader.h: the SIP trader regression fit (python/osa_sip/osa_sip/regression/trader_model.py)
//
// Inputs: the trader ledgers trading/<api>/<mode>/<day>.jsonl (the last 30 days) and the validation's results
// of the same picks. Folds each ledger as broker/ledger.py does (only what the fit reads: the orders' purpose,
// ticker, side, fills and placement time, and the holdings), the day's round trips as broker/report.day_trades,
// the entry types as broker/trader.entry_types, and fits per session the buy-limit offset (missed winners),
// the size factor and the score floor raise (losing sessions), with the same caps and float order.

#ifndef OSA_REG_TRADER_H
#define OSA_REG_TRADER_H

#include <filesystem>
#include <map>
#include <unordered_map>

#include "reg_sip.h"

namespace reg {
namespace trader {

const double K = 20.0;
const size_t LOOKBACK_DAYS = 30;
const int64_t MIN_TRADES_ACTIVE = 5;
const int64_t MIN_ATTEMPTS_OFFSET = 10;
const double MISSED_TARGET = 0.15;
const double WIN = 0.002;
const double OFF_LO = 0.0, OFF_HI = 0.5, SIZE_LO = 0.5, SIZE_HI = 1.0, FLOOR_LO = 0.0, FLOOR_HI = 10.0;
const char *const MODES[] = {"paper", "live"};
const char *const OWN_RULES_TYPES[] = {"runner_hod", "list_runner_hod", "runner_pullback", "candle"};

inline bool own_rules(const std::string &k) {
    for(const char *t : OWN_RULES_TYPES) if(k == t) return true;
    return false;
}
inline const char *phase_words(const std::string &p) {
    return p == "pre" ? "pre-market" : p == "regular" ? "day" : "after-hours";
}

inline J caps() {                                       // apply.TRADER_CAPS
    J c = J::object();
    c["entry_offset_pct"] = J::array({OFF_LO, OFF_HI});
    c["size_factor"] = J::array({SIZE_LO, SIZE_HI});
    c["floor_raise"] = J::array({FLOOR_LO, FLOOR_HI});
    return c;
}

// A dict that keeps its insertion order, with Python's "assign keeps the place"
template <class V> struct ODict {
    std::vector<std::pair<std::string, V>> items;
    std::unordered_map<std::string, size_t> at;
    V *find(const std::string &k) {
        auto it = at.find(k);
        return it == at.end() ? nullptr : &items[it->second].second;
    }
    V &setdefault(const std::string &k, V v = V()) {
        auto it = at.find(k);
        if(it != at.end()) return items[it->second].second;
        at[k] = items.size();
        items.emplace_back(k, std::move(v));
        return items.back().second;
    }
    void set(const std::string &k, V v) { setdefault(k) = std::move(v); }
};

// A JSON value as a dict key: strings as they are, anything else tagged (None keys never meet a string key)
inline std::string key_of(const J &v) {
    if(v.is_string()) return v.get<std::string>();
    return std::string("\x01") + v.dump();
}

// ------------------------------------------------------------------ the ledger (broker/ledger.py)
struct Holding {
    double bought = 0, cost = 0, sold = 0, proceeds = 0;
    int64_t rounds = 0;
    double closed = 0, r_bought = 0, r_cost = 0, r_sold = 0, r_proceeds = 0;
    int64_t shares() const { return int64_t(std::nearbyint(bought - sold)); }   // int(round(x)): ties to even
    double avg_cost() const { return r_bought != 0.0 ? r_cost / r_bought : 0.0; }
    double realized() const { return closed + r_proceeds - avg_cost() * r_sold; }
    void buy(double qty, double price) {
        if(rounds == 0 || (shares() <= 0 && r_sold > 0)) {
            closed = rounds ? realized() : 0.0;
            r_bought = r_cost = r_sold = r_proceeds = 0.0;
            rounds += 1;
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
};

struct Order {
    std::string ticker;                                 // key_of(o['ticker'])
    J purpose, side;
    J filled_qty = J(int64_t(0));
    J placed_at;                                        // r.get('time')
};

struct DayState {
    ODict<Order> orders;
    ODict<Holding> holdings;
};

struct Ledger {
    std::vector<J> records;
    DayState state;
};

inline double float_or0(const J &v, const char *what) { return truthy(v) ? to_float(v, what) : 0.0; }

inline void apply_fill(DayState &s, Order &o, const J &r) {
    double new_qty = float_or0(get(r, "filled_qty"), "filled_qty");
    const J &price = get(r, "filled_price");
    double delta = new_qty - float_or0(o.filled_qty, "filled_qty");
    if(delta > 0 && !price.is_null()) {
        if(o.ticker == "\x02missing") throw FitError("KeyError 'ticker'");
        Holding &h = s.holdings.setdefault(o.ticker);
        double p = to_float(price, "filled_price");
        const J &side = o.side;
        if(side.is_string() && side.get<std::string>() == "\x02missing") throw FitError("KeyError 'side'");
        if(side.is_string() && side.get<std::string>() == "BUY") h.buy(delta, p);
        else h.sell(delta, p);
    }
    double old = float_or0(o.filled_qty, "filled_qty");
    o.filled_qty = J(py_max(new_qty, old));
}

// Ledger(path) + state(): a torn or bad line is skipped; a record without the keys the fold reads fails
// the fit (Python's KeyError)
inline Ledger read_ledger(const std::string &path) {
    Ledger L;
    std::string text;
    if(sip::read_file(path, text)) {
        for(const auto &raw : splitlines(text)) {
            std::string line = strip(raw);
            if(line.empty()) continue;
            J r;
            if(loads(line, r)) L.records.push_back(std::move(r));
        }
    }
    DayState &s = L.state;
    for(const auto &r : L.records) {
        const J &evj = req(r, "event");
        std::string ev = evj.is_string() ? evj.get<std::string>() : "";
        if(ev == "entry_mode" || ev == "exit_mode") {
            req(r, "ticker");
            req(r, "mode");
        } else if(ev == "placed") {
            const J &intent = req(r, "intent");
            if(!intent.is_object()) throw FitError("placed: intent is not a dict");
            Order o;
            std::string id = key_of(req(intent, "client_order_id"));
            const J &purpose = req(intent, "purpose");
            if(purpose.is_string() && purpose.get<std::string>() == "exit") {
                req(intent, "ticker");
                req(intent, "order_type");
            }
            o.purpose = purpose;
            o.ticker = intent.contains("ticker") ? key_of(intent["ticker"]) : std::string("\x02missing");
            o.side = intent.contains("side") ? intent["side"] : J("\x02missing");
            o.placed_at = get(r, "time");
            s.orders.set(id, std::move(o));
        } else if(ev == "replaced") {
            Order *o = s.orders.find(key_of(req(r, "client_order_id")));
            (void)o;                                    // limit / stop / quantity: not read by the fit
        } else if(ev == "status") {
            Order *o = s.orders.find(key_of(req(r, "client_order_id")));
            if(o) apply_fill(s, *o, r);
        } else if(ev == "stop_level") {
            req(r, "ticker");
            req(r, "stop_price");
        } else if(ev == "exit_fallback" || ev == "lockout") {
            req(r, "ticker");
        }
    }
    return L;
}

// report.ledger_days: (day, path) of every <date>.jsonl, in path order
inline std::vector<std::pair<std::string, std::string>> ledger_days(const std::string &mode_dir) {
    namespace fs = std::filesystem;
    std::vector<std::string> paths;
    std::error_code ec;
    for(fs::directory_iterator it(mode_dir, ec), end; !ec && it != end; it.increment(ec)) {
        std::string name = it->path().filename().string();
        if(name.size() > 6 && name.compare(name.size() - 6, 6, ".jsonl") == 0) paths.push_back(it->path().string());
    }
    std::sort(paths.begin(), paths.end());
    std::vector<std::pair<std::string, std::string>> out;
    for(const auto &p : paths) {
        std::string stem = fs::path(p).stem().string();
        int y, mo, d;
        if(!parse_date(stem, y, mo, d)) continue;
        char b[16];
        std::snprintf(b, sizeof(b), "%04d-%02d-%02d", y, mo, d);
        out.emplace_back(b, p);
    }
    return out;
}

// trader.entry_types: {ticker: entry_type} of a day's records
inline std::map<std::string, std::string> entry_types(const std::vector<J> &records) {
    std::map<std::string, std::string> state, news, slot, out;
    auto sget = [](const J &v) { return v.is_string() ? v.get<std::string>() : std::string(); };
    for(const auto &r : records) {
        std::string ev = sget(get(r, "event"));
        std::string t = key_of(get(r, "ticker"));
        if(ev == "entry_mode") {
            const J &es = get(or_obj(get(r, "reads")), "Entry_State");
            state[t] = truthy(es) ? py_str(es) : std::string();
        } else if(ev == "news_entry") {
            if(truthy(get(r, "night")) || sget(get(r, "entry_type")) == "night_news") {
                out[t] = "night_news";
                continue;
            }
            news[t] = sget(get(r, "book")) == "news" ? "news_play" : "news_pick";
        } else if(ev == "slot_entry") {
            slot[t] = sget(get(r, "slot")) == "surge" ? "surge_slot" : "news_slot";
        } else if(ev == "entry_levels") {
            const J &et = get(r, "entry_type");
            if(truthy(et)) {
                out[t] = py_str(et);
                continue;
            }
            std::string st = state.count(t) ? state[t] : std::string();
            std::string model = sget(get(r, "model"));
            std::string lmodel = sget(get(or_obj(get(r, "levels")), "Model"));
            bool is_model = get(r, "model").is_string();
            if(is_model && model == "candle") out[t] = "candle";
            else if(is_model && model == "china_timing") out[t] = "china_timing";
            else if((is_model && model == "runner_hod") || (get(or_obj(get(r, "levels")), "Model").is_string() &&
                                                           lmodel == "runner_hod"))
                out[t] = st.rfind("List runner", 0) == 0 ? "list_runner_hod" : "runner_hod";
            else if(st.rfind("Runner pullback", 0) == 0) out[t] = "runner_pullback";
            else if(slot.count(t)) out[t] = slot[t];
            else if(news.count(t)) out[t] = news[t];
            else if(st.find("(list runner:") != std::string::npos) out[t] = "list_runner_wide";
            else out[t] = "plan_limit";
        }
    }
    return out;
}

inline bool parse_stamp(const J &v, IsoTime &t) { return v.is_string() && parse_iso(v.get<std::string>(), t); }

// report.day_trades, the fields the fit reads: (ticker, session key, result open?, Net_Pct)
struct Trip {
    std::string ticker;
    std::string session;                                // 'Pre-market', 'Day', 'After hours' or ''
    bool open = false;
    Opt net_pct;
};

inline std::string py_str_lt(const J &a) { return a.is_string() ? a.get<std::string>() : py_str(a); }

inline std::vector<Trip> day_trades(const DayState &s) {
    std::vector<Trip> out;
    for(const auto &kv : s.holdings.items) {
        const Holding &h = kv.second;
        if(h.bought <= 0) continue;
        Trip t;
        t.ticker = kv.first;
        std::vector<std::string> times;                 // _entry_session: the first filled entry's session
        for(const auto &ov : s.orders.items) {
            const Order &o = ov.second;
            if(o.ticker == "\x02missing") throw FitError("KeyError 'ticker'");
            if(o.ticker != kv.first || !(o.purpose.is_string() && o.purpose.get<std::string>() == "entry")) continue;
            if(!(truthy(o.filled_qty) && to_float(o.filled_qty, "filled_qty") > 0)) continue;
            if(truthy(o.placed_at)) {
                if(!o.placed_at.is_string()) throw FitError("placed_at is not a str");
                times.push_back(o.placed_at.get<std::string>());
            }
        }
        std::sort(times.begin(), times.end());
        if(!times.empty()) {
            IsoTime it;
            if(!parse_iso(times[0], it)) throw FitError("fromisoformat: " + times[0]);
            const char *ph = session_of(it);
            t.session = !ph ? "" : std::string(ph) == "pre" ? "Pre-market" : std::string(ph) == "regular" ? "Day"
                                                                                                           : "After hours";
        }
        double net = h.realized();
        t.open = h.shares() != 0;
        if(h.cost != 0.0) t.net_pct = Opt(py_round(net / h.cost, 5));
        out.push_back(std::move(t));
    }
    return out;
}

// The first 'Code: XYZ' of a broker error message
inline bool error_code(const std::string &m, std::string &code) {
    size_t p = 0;
    while((p = m.find("Code: ", p)) != std::string::npos) {
        size_t q = p + 6;
        std::string c;
        while(q < m.size() && ((m[q] >= 'A' && m[q] <= 'Z') || m[q] == '_')) c += m[q++];
        if(!c.empty()) { code = c; return true; }
        ++p;
    }
    return false;
}

using Outcomes = std::map<std::tuple<std::string, std::string, std::string>, bool>;

// sip_outcomes: {(day, phase, ticker): won?} from the validation of the lists the trader traded
inline Outcomes sip_outcomes(const std::string &data_dir) {
    Outcomes out;
    std::string v = data_dir + "/screeners/sip/validation", text;
    if(sip::read_file(v + "/learning.jsonl", text)) {
        for(const auto &line : splitlines(text)) {
            J r;
            if(!loads(line, r)) continue;
            if(!r.is_object()) throw FitError("learning record is not a dict");
            if(truthy(get(r, "entered")) && !get(r, "net_pct").is_null()) {
                double net = cmp_number(req(r, "net_pct"), "net_pct");
                out[{key_of(req(r, "session_day")), "regular", upper(py_str(req(r, "ticker")))}] = net > WIN;
            }
        }
    }
    J doc;
    if(sip::read_file(v + "/sip_session_scores.json", text) && loads(text, doc)) {
        if(!doc.is_object()) throw FitError("sip_session_scores.json is not a dict");
        const J &days = or_obj(get(doc, "days"));
        for(auto it = days.begin(); it != days.end(); ++it) {
            for(const char *phase : {"pre", "post"}) {
                const J &trades = get(or_obj(get(or_obj(get(it.value(), "sessions")), phase)), "trades");
                if(!truthy(trades)) continue;
                for(const auto &t : trades) {
                    if(truthy(get(t, "Entered")) && !get(t, "Net_Pct").is_null()) {
                        Opt n = num(req(t, "Net_Pct"));
                        if(!n) throw FitError("TypeError: Net_Pct is not a number");
                        out[{it.key(), phase, upper(py_str(get(t, "Ticker")))}] = n.v > WIN;
                    }
                }
            }
        }
    }
    return out;
}

inline J opt_json(const Opt &o) { return o.has ? J(o.v) : J(nullptr); }

struct ModeFit {
    J doc;
    std::vector<std::pair<std::string, int64_t>> codes;  // most_common(10) order, for the findings
};

inline ModeFit fit_mode(const std::string &mode_dir, const Outcomes &outcomes) {
    auto all = ledger_days(mode_dir);
    std::vector<std::pair<std::string, std::string>> days(
        all.size() > LOOKBACK_DAYS ? all.end() - LOOKBACK_DAYS : all.begin(), all.end());
    struct Attempt { bool filled, missed_winner; };
    std::map<std::string, std::vector<Attempt>> attempts;
    std::map<std::string, std::vector<double>> trades, by_type;
    ODict<int64_t> codes;
    for(const auto &dp : days) {
        Ledger L = read_ledger(dp.second);
        const DayState &s = L.state;
        struct First { J placed_at; bool filled = false; };
        ODict<First> first;
        for(const auto &ov : s.orders.items) {
            const Order &o = ov.second;
            if(!(o.purpose.is_string() && o.purpose.get<std::string>() == "entry")) continue;
            if(o.ticker == "\x02missing") throw FitError("KeyError 'ticker'");
            First *a = first.find(o.ticker);
            if(!a) {
                First f;
                f.placed_at = o.placed_at;
                a = &first.setdefault(o.ticker, f);
            }
            a->filled = a->filled || (truthy(o.filled_qty) && to_float(o.filled_qty, "filled_qty") > 0);
            if(truthy(o.placed_at) && (!truthy(a->placed_at) || py_str_lt(o.placed_at) < py_str_lt(a->placed_at)))
                a->placed_at = o.placed_at;
        }
        for(const auto &fv : first.items) {
            IsoTime it;
            const char *phase = truthy(fv.second.placed_at) && parse_stamp(fv.second.placed_at, it) ? session_of(it)
                                                                                                    : nullptr;
            if(!phase) continue;
            std::string t = fv.first;
            if(t.empty() || t[0] != '\x01') t = upper(t);
            else throw FitError("ticker is not a str");
            auto w = outcomes.find({dp.first, phase, t});
            bool won = w != outcomes.end() && w->second;
            attempts[phase].push_back({fv.second.filled, (!fv.second.filled) && won});
        }
        auto types = entry_types(L.records);
        for(const auto &r : day_trades(s)) {
            std::string phase = r.session == "Pre-market" ? "pre" : r.session == "Day" ? "regular"
                                : r.session == "After hours" ? "post" : "";
            if(!phase.empty() && !r.open && r.net_pct.has) {
                auto ti = types.find(r.ticker);
                std::string kind = ti == types.end() ? "plan_limit" : ti->second;
                by_type[kind].push_back(r.net_pct.v);
                if(!own_rules(kind)) trades[phase].push_back(r.net_pct.v);
            }
        }
        for(const auto &r : L.records) {
            const J &ev = req(r, "event");
            if(!(ev.is_string() && ev.get<std::string>() == "error")) continue;
            const J &m = get(r, "message");
            std::string ms = r.is_object() && r.contains("message") ? py_str(m) : std::string();
            std::string code;
            if(!error_code(ms, code)) code = py_str(m).find("Connection") != std::string::npos ? "connection" : "other";
            codes.setdefault(code, 0) += 1;
        }
    }
    J phases = J::object();
    int64_t closed = 0;
    for(const char *phase : {"pre", "regular", "post"}) {
        const auto &att = attempts[phase];
        const auto &nets = trades[phase];
        int64_t n_att = int64_t(att.size()), n_tr = int64_t(nets.size());
        int64_t n_missed = 0, n_fill = 0;
        for(const auto &a : att) { n_missed += a.missed_winner; n_fill += a.filled; }
        Opt missed = n_att ? Opt(double(n_missed) / double(n_att)) : Opt();
        Opt fill = n_att ? Opt(double(n_fill) / double(n_att)) : Opt();
        Opt avg = mean(nets);
        double off = 0.0;
        if(n_att >= MIN_ATTEMPTS_OFFSET && missed)
            off = clamp(shrink(n_att, K) * (missed.v - MISSED_TARGET) * 2.0, OFF_LO, OFF_HI);
        double size = 1.0, floor = 0.0;
        if(n_tr && avg && avg.v < 0) {
            double w = shrink(n_tr, K);
            size = clamp(1 + w * avg.v * 10, SIZE_LO, SIZE_HI);
            floor = clamp(w * 10 * py_min(1.0, -avg.v / 0.02), FLOOR_LO, FLOOR_HI);
        }
        std::vector<double> wins;
        for(double x : nets) wins.push_back(x > WIN ? 1.0 : 0.0);
        J p = J::object();
        p["attempts"] = n_att;
        p["fill_rate"] = opt_json(fill);
        p["missed_winner_rate"] = opt_json(missed);
        p["trades"] = n_tr;
        p["win_rate"] = opt_json(mean(wins));
        p["avg_net_pct"] = opt_json(avg);
        p["entry_offset_pct"] = py_round(off, 3);
        p["size_factor"] = py_round(size, 3);
        p["floor_raise"] = py_round(floor, 1);
        phases[phase] = p;
        closed += n_tr;
    }
    J types = J::object();
    for(const auto &kv : by_type) {                     // sorted(by_type.items())
        std::vector<double> wins;
        for(double x : kv.second) wins.push_back(x > WIN ? 1.0 : 0.0);
        J t = J::object();
        t["trades"] = int64_t(kv.second.size());
        t["win_rate"] = opt_json(mean(wins));
        t["avg_net_pct"] = opt_json(mean(kv.second));
        t["own_rules"] = own_rules(kv.first);
        types[kv.first] = t;
    }
    ModeFit mf;
    mf.codes = codes.items;                             // Counter.most_common(10): count down, ties first seen
    std::stable_sort(mf.codes.begin(), mf.codes.end(), [](const auto &a, const auto &b) { return a.second > b.second; });
    if(mf.codes.size() > 10) mf.codes.resize(10);
    J ec = J::object();
    for(const auto &kv : mf.codes) ec[kv.first] = kv.second;
    J doc = J::object();
    doc["days"] = int64_t(days.size());
    doc["closed_trades"] = closed;
    doc["active"] = closed >= MIN_TRADES_ACTIVE;
    doc["phases"] = phases;
    doc["by_type"] = types;
    doc["error_codes"] = ec;
    mf.doc = doc;
    return mf;
}

using sip::finding;
using sip::jnum;
using sip::jopt;
using sip::jint;

inline J findings(const J &apis, const std::map<std::string, std::vector<std::pair<std::string, int64_t>>> &codes) {
    J out = J::array();
    for(auto ai = apis.begin(); ai != apis.end(); ++ai) {
        for(auto mi = ai.value().begin(); mi != ai.value().end(); ++mi) {
            const std::string api = ai.key(), mode = mi.key();
            const J &m = mi.value();
            std::string area = "SIP trader " + mode + " (" + api + ")";
            if(!truthy(get(m, "days"))) {
                out.push_back(finding("info", area, "No " + mode + " trading days yet: no corrections."));
                continue;
            }
            if(!truthy(get(m, "active")))
                out.push_back(finding("info", area, jint(get(m, "closed_trades")) + " closed " + mode +
                                                        " trades: corrections start at " +
                                                        std::to_string(MIN_TRADES_ACTIVE) + "."));
            const J &ph = get(m, "phases");
            for(auto pi = ph.begin(); pi != ph.end(); ++pi) {
                const J &p = pi.value();
                std::string words = phase_words(pi.key());
                Opt missed = jopt(get(p, "missed_winner_rate")), avg = jopt(get(p, "avg_net_pct"));
                double off = jnum(get(p, "entry_offset_pct"));
                if(missed && missed.v > MISSED_TARGET)
                    out.push_back(finding("medium", area, pct(missed.v, 0) + " of " + words +
                                                              " entries went unfilled on picks that won (" +
                                                              jint(get(p, "attempts")) + " attempts): " +
                                                              (off != 0.0 ? "buy limits +" + fixed(off, 2) + "%."
                                                                          : "no change until " +
                                                                                std::to_string(MIN_ATTEMPTS_OFFSET) +
                                                                                " attempts.")));
                if(avg && avg.v < 0) {
                    out.push_back(finding(avg.v < -0.01 ? "high" : "medium", area,
                                          capitalize(words) + " trades average " + pct(avg.v, 1, true) + " (" +
                                              jint(get(p, "trades")) + " closed, " + pct(jnum(get(p, "win_rate")), 0) +
                                              " won): size x" + fixed(jnum(get(p, "size_factor")), 2) +
                                              ", score floor +" + fixed(jnum(get(p, "floor_raise")), 0) + "."));
                } else if(avg) {
                    out.push_back(finding("low", area, capitalize(words) + " trades average " + pct(avg.v, 1, true) +
                                                           " (" + jint(get(p, "trades")) + " closed, " +
                                                           pct(jnum(get(p, "win_rate")), 0) + " won)."));
                }
            }
            const J &bt = get(m, "by_type");
            for(auto ti = bt.begin(); ti != bt.end(); ++ti) {
                const J &t = ti.value();
                Opt avg = jopt(get(t, "avg_net_pct"));
                if(truthy(get(t, "trades")) && avg)
                    out.push_back(finding(avg.v < 0 ? "medium" : "low", area,
                                          "Entry type " + ti.key() + ": " + jint(get(t, "trades")) + " closed, " +
                                              pct(jnum(get(t, "win_rate")), 0) + " won, average " + pct(avg.v, 1, true) +
                                              (truthy(get(t, "own_rules")) ? " (its own rules: not in the session corrections)."
                                                                           : ".")));
            }
            auto ci = codes.find(api + "\n" + mode);
            if(ci != codes.end() && !ci->second.empty()) {
                std::string top;
                int64_t total = 0;
                for(size_t q = 0; q < ci->second.size(); ++q) {
                    total += ci->second[q].second;
                    if(q < 3) top += (q ? ", " : "") + ci->second[q].first + " x" + std::to_string(ci->second[q].second);
                }
                out.push_back(finding(total >= 10 ? "medium" : "low", area,
                                      "Broker errors in " + jint(get(m, "days")) + " days: " + top + "."));
            }
        }
    }
    return out;
}

inline J fit(const std::string &data_dir, const std::string &generated, const std::vector<std::string> &apis) {
    namespace fs = std::filesystem;
    Outcomes outcomes = sip_outcomes(data_dir);
    J result = J::object();
    std::map<std::string, std::vector<std::pair<std::string, int64_t>>> codes;
    for(const auto &api : apis) {
        result[api] = J::object();
        for(const char *mode : MODES) {
            std::string mode_dir = data_dir + "/trading/" + api + "/" + mode;
            std::error_code ec;
            if(fs::exists(mode_dir, ec)) {
                ModeFit mf = fit_mode(mode_dir, outcomes);
                result[api][mode] = mf.doc;
                codes[api + "\n" + mode] = mf.codes;
            } else {
                J d = J::object();
                d["days"] = int64_t(0);
                d["closed_trades"] = int64_t(0);
                d["active"] = false;
                d["phases"] = J::object();
                d["by_type"] = J::object();
                d["error_codes"] = J::object();
                result[api][mode] = d;
            }
        }
    }
    J doc = J::object();
    doc["generated"] = generated;
    doc["caps"] = caps();
    doc["apis"] = result;
    doc["findings"] = findings(result, codes);
    return doc;
}

}  // namespace trader
}  // namespace reg

#endif
