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

// short_trader.h: the SIP trader's short side. Trades a core's short day trade list beside the long trader, with its
// own ledger (<mode dir>/<day>_short.jsonl, every line side "short"); runs after the long cycle and at the flatten,
// only with the trade setting allow_short.
//
// The C++ production version of python/osa_sip/osa_sip/broker/short_trader.py (the Python file stays the development
// version and the reference; tests: python/osa_sip/tests/test_trader_short_cpp.py: the same cycles on the same
// broker give byte-identical ledgers, kill files and order-rate files).
//
// Gates (short_gate): allow_short, a MARGIN account, the kill switch, and on live the pattern day trader rule (equity
// under $25,000: no new short once the account made 3 day trades in 5 business days, both sides and the manual
// tickets counted). Orders: a SHORT limit entry at Short_Entry; exits an OCO target + stop in the regular session, a
// target and a watched stop outside it; at the flatten every short is covered.
// NOTICE: rules based automation from public market data, not financial advice.

#ifndef OSA_TRADER_SHORT_TRADER_H
#define OSA_TRADER_SHORT_TRADER_H

#include <filesystem>
#include <functional>
#include <map>
#include <set>

#include "broker.h"
#include "csv_frame.h"
#include "kill.h"
#include "ledger.h"
#include "market_calendar.h"
#include "news_gate.h"
#include "order_guard.h"
#include "planner.h"
#include "risk.h"
#include "strategy.h"
#include "runner.h"
#include "plan_rules.h"

namespace otr {
namespace short_trader {

namespace fs = std::filesystem;

inline const char *SIDE = "short";
inline const double PDT_EQUITY = 25000.0;
inline const long long PDT_MAX_DAY_TRADES = 3;

inline bool working(const J &status) {
    if(!status.is_string()) return false;
    const std::string &s = status.get_ref<const std::string &>();
    return s == "PLACED" || s == "SUBMITTED" || s == "PENDING" || s == "PARTIAL_FILLED";
}

inline std::string short_ledger_file(const std::string &mode_dir, const std::string &day) {
    return (fs::path(mode_dir) / (day + "_short.jsonl")).string();
}

// The session's short list (else the blended one), best first; [] when there is none
inline J read_list(const std::string &data_dir, const std::string &phase) {
    fs::path reports = fs::path(data_dir) / "screeners" / "sip" / "reports";
    std::vector<std::string> names;
    if(!phase.empty()) names.push_back("sip_daytrade_short_top10_" + phase + ".csv");
    names.push_back("sip_daytrade_short_top10.csv");
    for(const auto &name : names) {
        fs::path p = reports / name;
        std::error_code ec;
        if(!fs::exists(p, ec)) continue;
        std::string text;
        if(!csv::read_text(p.string(), text)) continue;
        try { return csv::records(text); } catch(const RuleError &) { continue; }
    }
    return J::array();
}

// The JSON lines of a file as Python's splitlines + json.loads (a bad line skipped; a non-object line raises)
inline J json_lines(const std::string &path) {
    J out = ledger::Writer::read_records_py(path);
    for(const auto &r : out) if(!r.is_object()) throw RuleError("AttributeError: a ledger line is not an object");
    return out;
}

inline std::string day_minus(const std::string &day, long long n) {
    return civil_date(days_from_civil(std::stoi(day.substr(0, 4)), std::stoi(day.substr(5, 2)), std::stoi(day.substr(8, 2))) - n);
}
inline int weekday(const std::string &day) {
    return weekday_of(days_from_civil(std::stoi(day.substr(0, 4)), std::stoi(day.substr(5, 2)), std::stoi(day.substr(8, 2))));
}

// {day: {ticker: sides filled}} of the manual tickets (manual/manual.jsonl, every day in one file)
inline std::map<std::string, std::map<std::string, std::set<std::string>>> manual_fills_by_day(const std::string &mode_dir) {
    std::map<std::string, std::map<std::string, std::set<std::string>>> out;
    fs::path p = fs::path(mode_dir) / "manual" / "manual.jsonl";
    std::error_code ec;
    if(!fs::exists(p, ec)) return out;
    std::map<std::string, J> placed;
    for(const auto &r : json_lines(p.string())) {
        if(eq(r, "event", "placed") && get(r, "intent").is_object()) {
            const J &it = r.at("intent");
            placed[news_gate::idkey(get(it, "client_order_id"))] = it;
        } else if(eq(r, "event", "status") && eq(r, "status", "FILLED")) {
            auto f = placed.find(news_gate::idkey(get(r, "client_order_id")));
            if(f == placed.end()) continue;
            std::string t = r.contains("time") ? py_str(r.at("time")) : "";
            out[news_gate::cp_slice(t, 0, 10)][news_gate::idkey(f->second.at("ticker"))].insert(news_gate::idkey(f->second.at("side")));
        }
    }
    return out;
}

// Day trades (a ticker bought and sold, or shorted and covered, the same day) in the last `days` business days,
// both sides, from the ledgers
inline long long day_trades(const std::string &mode_dir, const std::string &today, int days = 5) {
    long long count = 0;
    int seen = 0;
    std::string day = today;
    auto manual = manual_fills_by_day(mode_dir);
    while(seen < days) {
        if(weekday(day) < 5) {
            seen++;
            auto m = manual.find(day);
            if(m != manual.end()) for(auto &kv : m->second) if(kv.second.size() >= 2) count++;
            for(const auto &path : {(fs::path(mode_dir) / (day + ".jsonl")).string(), short_ledger_file(mode_dir, day)}) {
                std::error_code ec;
                if(!fs::exists(path, ec)) continue;
                std::map<std::string, J> placed;
                std::vector<std::string> order;
                std::map<std::string, std::set<std::string>> sides;
                for(const auto &r : json_lines(path)) {
                    if(eq(r, "event", "placed")) {
                        const J &it = r.at("intent");
                        placed[news_gate::idkey(it.at("client_order_id"))] = it;
                    } else if(eq(r, "event", "status") && eq(r, "status", "FILLED")) {
                        auto f = placed.find(news_gate::idkey(get(r, "client_order_id")));
                        if(f == placed.end()) continue;
                        sides[news_gate::idkey(f->second.at("ticker"))].insert(news_gate::idkey(f->second.at("side")));
                    }
                }
                for(auto &kv : sides) if(kv.second.size() >= 2) count++;
            }
        }
        day = day_minus(day, 1);
    }
    return count;
}

// '' when a new short sale may go in now, else why not (the short trader's gate, and the manual tickets': a manual
// short takes allow_short only, never the China timing core's switch)
inline std::string short_gate(const J &s, broker::Broker &b, const std::string &mode, const std::string &mode_dir,
                              const std::string &day, kill::KillSwitch *k = nullptr, bool manual = false) {
    bool china = py_truthy(attr_or(s, "china_timing_mode", J(false))) && py_truthy(attr_or(s, "china_timing_short", J(false)));
    if(!py_truthy(attr_or(s, "allow_short", J(false))) && (manual || !china)) return "allow_short is off";
    J kind;
    try { kind = b.account_type(); } catch(const broker::BrokerError &) { kind = J(); }
    if(!(kind.is_string() && kind.get<std::string>() == "MARGIN"))
        return "the account is " + (py_truthy(kind) ? py_str(kind) : std::string("of an unknown type")) +
               ": a cash account trades long only";
    if(k && k->tripped()) return "kill switch: " + k->reason();
    if(mode == "live") {
        double equity;
        try {
            J cash = b.cash_balances();
            if(!cash.is_object()) throw RuleError("AttributeError: cash_balances");
            const J &cb = get(cash, "cash_balance");
            J v = py_truthy(cb) ? cb : get(cash, "settled");
            equity = py_truthy(v) ? fnum(v, "equity") : 0.0;
        } catch(const broker::BrokerError &) {
            equity = 0.0;
        }
        if(equity < PDT_EQUITY) {
            long long trades = day_trades(mode_dir, day);
            if(trades >= PDT_MAX_DAY_TRADES)
                return "pattern day trader rule: " + std::to_string(trades) + " day trades in 5 business days with equity " +
                       fmt_commas_0f(equity) + " under " + fmt_commas_0f(PDT_EQUITY);
        }
    }
    return "";
}

class ShortTrader {
public:
    using Clock = std::function<std::string()>;           // the naive US Eastern now, ISO text
    using BarsLast = std::function<J(const std::string &)>; // the last bar close (null: no bars)
    std::function<std::optional<Frame>(const std::string &)> bars_frame;   // the 5 minute bars (short_trap); unset: no trap read

    ShortTrader(const std::string &mode, const J &settings, const std::string &data_dir, const std::string &mode_dir,
                broker::Broker &b, Clock clock, kill::KillSwitch *k = nullptr, BarsLast bars_last = nullptr,
                J extra_rows = J::array(), const osacal::Closes &closes = osacal::builtin())
        : mode_(mode), s_(settings), data_dir_(data_dir), mode_dir_(mode_dir), b_(b), kill_(k),
          bars_last_(std::move(bars_last)), extra_rows_(extra_rows.is_array() ? extra_rows : J::array()),
          now_(clock()), day_(now_.substr(0, 10)),
          phase_(risk::session_of(now_, osacal::close_minute(day_, closes))),
          ledger_(short_ledger_file(mode_dir, day_), clock),
          rate_(mode_dir, settings, mode, [clock]() { return double(news_gate::parse_now_us(clock())) / 1e6; }) {}

    ledger::Writer &ledger() { return ledger_; }
    const std::string &phase() const { return phase_; }

    // {client_order_id: the order} from the short ledger
    J orders() const {
        J out = J::object();
        std::map<std::string, std::string> keys;            // idkey -> the out key
        for(const auto &r : ledger_.records) {
            const J &ev = r.at("event");
            if(ev == J("placed")) {
                J o = r.at("intent");
                o["status"] = "PLACED";
                o["filled_qty"] = 0.0;
                const J &cid = r.at("intent").at("client_order_id");
                std::string k = py_str(cid);
                keys[news_gate::idkey(cid)] = k;
                out[k] = o;
            } else if(ev == J("status")) {
                auto f = keys.find(news_gate::idkey(get(r, "client_order_id")));
                if(f == keys.end()) continue;
                J &o = out[f->second];
                o["status"] = r.contains("status") ? r.at("status") : o["status"];
                const J &q = get(r, "filled_qty");
                o["filled_qty"] = py_truthy(q) ? fnum(q, "filled_qty") : 0.0;
                o["filled_price"] = get(r, "filled_price");
            }
        }
        return out;
    }

    // [(ticker, shares short now)] from the fills
    static std::vector<std::pair<std::string, long long>> shorts(const J &orders) {
        std::vector<std::string> order;
        std::map<std::string, double> held;
        for(const auto &o : orders) {
            const J &qj = get(o, "filled_qty");
            double q = py_truthy(qj) ? fnum(qj, "filled_qty") : 0.0;
            if(!py_truthy(qj)) continue;
            std::string t = py_str(o.at("ticker"));
            if(!held.count(t)) { order.push_back(t); held[t] = 0.0; }
            held[t] = held[t] + (eq(o, "side", "SHORT") ? q : eq(o, "side", "BUY") ? -q : 0.0);
        }
        std::vector<std::pair<std::string, long long>> out;
        for(const auto &t : order) if(held[t] > 0) out.push_back({t, (long long)held[t]});
        return out;
    }

    std::string gate() { return short_gate(s_, b_, mode_, mode_dir_, day_, kill_); }

    std::string cycle() {
        if(weekday(day_) >= 5) return "short: weekend";
        J orders = this->orders();
        sync(orders);
        orders = this->orders();
        J listed = py_truthy(attr_or(s_, "china_timing_mode", J(false))) ? extra_rows_ : read_list(data_dir_, phase_);
        J rows = J::object();
        for(const auto &r : listed) {
            std::string t = upper(py_str(get(r, "Ticker")));
            rows[t] = r;
        }
        auto held = shorts(orders);
        manage_exits(orders, held, rows);
        std::string why = gate();
        log_gate(why);
        if(!why.empty() || !window())
            return "short: " + std::to_string(held.size()) + " held; " +
                   (!why.empty() ? "no entries: " + why : std::string("outside the entry window"));
        std::set<std::string> entered, workingt, busy;
        for(const auto &o : orders) {
            if(!eq(o, "purpose", "entry")) continue;
            entered.insert(py_str(o.at("ticker")));
            if(working(get(o, "status"))) workingt.insert(py_str(o.at("ticker")));
        }
        for(auto &h : held) busy.insert(h.first);
        for(auto &t : workingt) busy.insert(t);
        long long slots = (long long)fnum(attr_or(s_, "short_max_positions", J(3)), "short_max_positions") - (long long)busy.size();
        std::vector<std::string> placed;
        news_gate::NewsGate ng(data_dir_, s_, news_gate::parse_now_us(now_));
        double min_score = fnum(attr_or(s_, "short_min_score", J(40.0)), "short_min_score");
        for(auto it = rows.begin(); it != rows.end(); ++it) {
            if(slots <= 0) break;
            const std::string &t = it.key();
            const J &r0 = it.value();
            const J &sc = get(r0, "Short_Score");
            if(entered.count(t) || (py_truthy(sc) ? fnum(sc, "Short_Score") : 0.0) < min_score) continue;
            std::string nwhy;
            try { nwhy = ng.reason(J(t), "short", phase_j()); } catch(...) { nwhy = ""; }
            if(!nwhy.empty()) {
                bool seen = false;
                for(const auto &x : ledger_.records)
                    if(eq(x, "event", "refused") && get(x, "ticker") == J(t) && get(x, "reason") == J(nwhy)) { seen = true; break; }
                if(!seen) ledger_.append("refused", J{{"ticker", t}, {"reason", nwhy}, {"side", SIDE}});
                continue;
            }
            J r = trap_row(t, it.value());
            std::optional<planner::OrderIntent> intent = entry(t, r);
            if(intent) {
                J d = J{{"ticker", t}, {"Short_Entry", get(r, "Short_Entry")}, {"Stop_Cover", get(r, "Stop_Cover")},
                        {"Cover_Target_1", get(r, "Cover_Target_1")}, {"side", SIDE}};
                if(eq(r, "Model", "trap_short")) {
                    d["model"] = r.at("Model");
                    d["entry_type"] = "trap_short";
                    d["trap_level"] = get(r, "Trap_Level");
                } else if(py_truthy(get(r, "Model"))) {
                    d["model"] = r.at("Model");
                    d["entry_type"] = "china_timing_short";
                    d["spike_at"] = get(r, "Spike_At");
                    d["spike_why"] = get(r, "Spike_Why");
                    d["china"] = get(r, "China_Info");
                }
                ledger_.append("short_levels", d);
                place({*intent});
                placed.push_back(t);
                slots--;
            }
        }
        std::string names;
        for(size_t i = 0; i < placed.size(); i++) names += (i ? ", " : "") + placed[i];
        return "short: " + std::to_string(held.size()) + " held, entries " + (names.empty() ? "none" : names);
    }

    std::string flatten(const std::string &reason = "end of day") {
        J orders = this->orders();
        sync(orders);
        orders = this->orders();
        for(const auto &o : orders) if(working(get(o, "status"))) cancel(o);
        auto held = shorts(orders);
        for(const auto &h : held) {
            const std::string &t = h.first;
            long long n = 0;
            for(const auto &o : orders) if(get(o, "ticker") == J(t)) n++;
            std::string leg = "sflv" + std::to_string(n + 1);
            planner::OrderIntent i = intent(t, leg, "BUY", phase_ == "regular" ? "MARKET" : "LIMIT", h.second, "flatten");
            if(phase_ != "regular") {
                Opt last = this->last(t, J());
                double l = (last && py_truthy(J(*last))) ? *last : 0.0;
                if(l <= 0) continue;          // no price outside the regular session: never a BUY LIMIT at 0 (review 11/20); the carry check reports it
                i.limit_price = strategy::px(l * (1 + sf("ext_flatten_slippage_pct") / 100));
                i.session = "ALL";
            }
            place({i});
        }
        J covered = J::object();
        for(const auto &h : held) covered[h.first] = h.second;
        ledger_.append("flattened", J{{"reason", reason}, {"covered", covered}, {"side", SIDE}});
        std::string text;
        for(size_t k = 0; k < held.size(); k++) text += (k ? ", " : "") + held[k].first + " " + std::to_string(held[k].second);
        return "short flatten: covering " + (text.empty() ? std::string("nothing") : text);
    }

private:
    std::string mode_;
    J s_;
    std::string data_dir_, mode_dir_;
    broker::Broker &b_;
    kill::KillSwitch *kill_;
    BarsLast bars_last_;
    J extra_rows_;
    std::string now_, day_, phase_;
    ledger::Writer ledger_;
    order_guard::OrderRate rate_;

    J phase_j() const { return phase_.empty() ? J() : J(phase_); }
    double sf(const char *k) const { return fnum(attr(s_, k), k); }

    planner::OrderIntent intent(const std::string &t, const std::string &leg, const std::string &side,
                                const std::string &type, long long qty, const std::string &purpose) const {
        planner::OrderIntent i;
        i.ticker = t;
        i.leg = leg;
        i.side = side;
        i.order_type = type;
        i.quantity = qty;
        i.client_order_id = planner::client_order_id(day_, t, leg);
        i.purpose = purpose;
        return i;
    }

    void log_gate(const std::string &why) {
        const J *last = nullptr;
        for(auto it = ledger_.records.rbegin(); it != ledger_.records.rend(); ++it)
            if(it->at("event") == J("short_gate")) { last = &*it; break; }
        J prev = last ? get(*last, "why") : J();
        if(prev != J(why)) ledger_.append("short_gate", J{{"why", why}, {"side", SIDE}});
    }

    // the last price: the bars' last close (may be NaN), else the row's Close (NaN or missing: none)
    Opt last(const std::string &t, const J &row) const {
        if(bars_last_) {
            try {
                J v = bars_last_(t);
                if(v.is_number()) return Opt(v.get<double>());
            } catch(...) {
            }
        }
        const J &v = row.is_object() ? get(row, "Close") : J();
        if(v.is_null()) return Opt();
        double d = fnum(v, "Close");
        if(std::isnan(d)) return Opt();
        return Opt(d);
    }

    // the order-rate cap before a short order: true when refused (the kill switch tripped)
    bool guard(const std::string &kind, long long n, bool reducing, const std::string &ticker) {
        std::string why = rate_.admit(kind, n, reducing);
        if(!why.empty()) {
            ledger_.append("order_guard", J{{"ticker", ticker}, {"action", kind}, {"reason", why}, {"trip", true}, {"side", SIDE}});
            kill::trip_kill(kill_, why, mode_, now_);
        }
        return !why.empty();
    }

    void place(const std::vector<planner::OrderIntent> &intents, const J &combo = J()) {
        bool all_buy = true;
        for(const auto &i : intents) if(i.side != "BUY") all_buy = false;
        if(guard("place", (long long)intents.size(), all_buy, intents[0].ticker)) return;
        try {
            J orders = J::array();
            for(const auto &i : intents) orders.push_back(planner::to_webull(i));
            J res = b_.place(orders, combo);
            J oid = res.is_object() ? get(res, "order_id") : J();
            for(const auto &i : intents) ledger_.append("placed", J{{"intent", i.record()}, {"order_id", oid}, {"side", SIDE}});
        } catch(const broker::BrokerError &e) {
            for(const auto &i : intents)
                ledger_.append("refused", J{{"ticker", i.ticker}, {"client_order_id", i.client_order_id}, {"reason", e.what()},
                                            {"code", e.code}, {"side", SIDE}});
        }
    }

    void sync(const J &orders) {
        for(auto it = orders.begin(); it != orders.end(); ++it) {
            const J &o = it.value();
            if(!working(get(o, "status"))) continue;
            J d;
            try { d = b_.order(it.key()); } catch(const broker::BrokerError &) { continue; }
            if(!py_truthy(d)) continue;
            const J &dq = get(d, "filled_qty"), &oq = get(o, "filled_qty");
            J a = py_truthy(dq) ? dq : J(0), c = py_truthy(oq) ? oq : J(0);
            if(get(d, "status") != get(o, "status") || a != c) {
                for(const char *k : {"event", "client_order_id", "ticker", "side"})
                    if(d.contains(k)) throw RuleError(std::string("TypeError: multiple values for keyword argument '") + k + "'");
                J data = J{{"client_order_id", it.key()}, {"ticker", o.at("ticker")}, {"side", SIDE}};
                for(auto x = d.begin(); x != d.end(); ++x) data[x.key()] = x.value();
                ledger_.append("status", data);
            }
        }
    }

    bool window() const {
        auto w = risk::entry_window(s_, phase_);
        return !w.empty() && risk::in_window(now_, w[0], w[1]);
    }

    std::optional<planner::OrderIntent> entry(const std::string &t, const J &row) {
        auto fl = [&](const char *k) { const J &v = get(row, k); return py_truthy(v) ? fnum(v, k) : 0.0; };
        double e = fl("Short_Entry"), stop = fl("Stop_Cover");
        Opt l = last(t, row);
        if(e <= 0 || stop <= e || (l && *l >= stop)) return std::nullopt;
        double factor = fnum(attr_or(s_, "short_size_factor", J(1.0)), "short_size_factor") *
                        (phase_ != "regular" ? sf("ext_size_factor") : 1.0);
        double a = sf("max_position_dollars") * factor / e, b = sf("max_risk_per_trade") * factor / (stop - e);
        double m = b < a ? b : a;
        if(std::isnan(m) || std::isinf(m)) throw RuleError("cannot convert float NaN/inf to integer");
        long long qty = (long long)m;
        const J &pd = get(row, "Position_Dollars");
        if(py_truthy(pd)) {
            double q = fnum(pd, "Position_Dollars") / e;
            if(std::isnan(q) || std::isinf(q)) throw RuleError("cannot convert float NaN/inf to integer");
            qty = (long long)q;
        }
        if(qty < 1) return std::nullopt;
        planner::OrderIntent i = intent(t, "sb1", "SHORT", "LIMIT", qty, "entry");
        i.limit_price = strategy::px(e);
        i.session = phase_ != "regular" ? "ALL" : "CORE";
        return i;
    }

    // short_trap 'on' (_trap_row): the row with the trap short's levels when its session-high break failed, else the row
    J trap_row(const std::string &t, const J &row) {
        if(attr_or(s_, "short_trap", J("off")) != J("on") || phase_ != "regular" || !bars_frame) return row;
        try {
            auto b = bars_frame(t);
            Frame full = plan_rules::bars_to(b ? *b : Frame(), now_);
            Frame td;
            td.has_volume = full.has_volume;
            for(size_t i = 0; i < full.size(); i++) if(full.t[i].substr(0, 10) == now_.substr(0, 10)) td.push(full.t[i], full.o[i], full.h[i], full.l[i], full.c[i], full.v[i]);
            auto fb = runner::failed_breakout(runner::phase_bars(td, phase_));
            if(!fb.second.empty()) return row;
            J out = row;
            J lv = runner::trap_short_levels(fb.first, s_);
            for(auto it = lv.begin(); it != lv.end(); ++it) out[it.key()] = it.value();
            return out;
        } catch(const std::exception &) {
            return row;
        }
    }

    // the levels a short was entered with (its short_levels ledger line), when the list moved on
    J entry_row(const std::string &t) const {
        for(auto it = ledger_.records.rbegin(); it != ledger_.records.rend(); ++it)
            if(it->at("event") == J("short_levels") && get(*it, "ticker") == J(t)) return *it;
        return J::object();
    }

    void cancel(const J &o) {
        std::string t = o.contains("ticker") ? py_str(o.at("ticker")) : "";
        if(guard("cancel", 1, true, t)) return;
        std::string cid = py_str(o.at("client_order_id"));
        try {
            b_.cancel(cid);
            ledger_.append("cancel_requested", J{{"client_order_id", cid}, {"ticker", o.at("ticker")}, {"side", SIDE}});
        } catch(const broker::BrokerError &) {
        }
    }

    void manage_exits(const J &orders, const std::vector<std::pair<std::string, long long>> &held, const J &rows) {
        for(const auto &h : held) {
            const std::string &t = h.first;
            long long qty = h.second;
            std::vector<J> exits;
            long long n = 1;
            for(const auto &o : orders) {
                if(get(o, "ticker") != J(t) || !eq(o, "purpose", "exit")) continue;
                n++;
                if(working(get(o, "status"))) exits.push_back(o);
            }
            J lv = entry_row(t);
            J row = eq(lv, "model", "trap_short") ? lv : (rows.contains(t) && py_truthy(rows.at(t)) ? rows.at(t) : lv);   // a trap short keeps its levels
            auto fl = [&](const char *k) { const J &v = get(row, k); return py_truthy(v) ? fnum(v, k) : 0.0; };
            double target = fl("Cover_Target_1"), stop = fl("Stop_Cover");
            std::string ns = std::to_string(n);
            // the working exits must match what is short now and the session, as the long side's "resize exits"
            // (trader_exits.inc): a pre-market target LIMIT (session ALL, DAY) still working at 9:30 left the short with
            // no stop all day (the OCO pair is only placed when there are no exits), and exits placed for a partial fill
            // never grew with the later fills. Cancel them (not a watched-stop cover in progress); the next cycle
            // re-places them for the shares held (an OCO target + stop pair in the regular session).
            bool covering = false, has_stop = false;
            double covered = 0;
            for(const auto &o : exits) {
                if(py_str(o.at("client_order_id")).find("xsv") != std::string::npos) covering = true;
                double rest = fnum(o.at("quantity"), "q") - (py_truthy(get(o, "filled_qty")) ? fnum(o.at("filled_qty"), "f") : 0);
                if(eq(o, "order_type", "LIMIT")) covered += rest;
                if(eq(o, "order_type", "STOP_LOSS")) has_stop = true;
            }
            bool regular = phase_ == "regular";
            Opt l = regular ? Opt() : last(t, row);
            bool breached = !regular && l && stop != 0.0 && *l >= stop;   // outside 9:30-16:00 the watched stop goes first
            bool can_replace = target != 0.0 && (!regular || stop != 0.0);   // what the branches below would place
            if(!exits.empty() && !covering && !breached && can_replace && (covered != double(qty) || has_stop != regular)) {
                for(const auto &o : exits) cancel(o);
                ledger_.append("short_exits_resize", J{{"ticker", t}, {"shares", qty}, {"covered", covered}, {"phase", phase_}, {"side", SIDE}});
                continue;
            }
            if(regular) {
                if(exits.empty() && target != 0.0 && stop != 0.0) {
                    std::string combo = planner::client_order_id(day_, t, "sx" + ns);
                    planner::OrderIntent a = intent(t, "sx" + ns + "t", "BUY", "LIMIT", qty, "exit");
                    a.limit_price = strategy::px(target);
                    a.combo_type = "OCO";
                    a.combo_id = combo;
                    planner::OrderIntent b = intent(t, "sx" + ns + "s", "BUY", "STOP_LOSS", qty, "exit");
                    b.stop_price = strategy::px(stop);
                    b.combo_type = "OCO";
                    b.combo_id = combo;
                    place({a, b}, J(combo));
                }
                continue;
            }
            if(breached) {                                 // the watched stop: cover now
                bool have = false;
                for(const auto &o : exits) {
                    if(py_str(o.at("client_order_id")).find("xsv") == std::string::npos) cancel(o);
                    else have = true;
                }
                if(!have) {
                    planner::OrderIntent i = intent(t, "xsv" + ns, "BUY", "LIMIT", qty, "exit");
                    i.limit_price = strategy::px(*l * (1 + sf("ext_stop_slippage_pct") / 100));
                    i.session = "ALL";
                    place({i});
                    ledger_.append("short_stop", J{{"ticker", t}, {"last", *l}, {"stop", stop}, {"side", SIDE}});
                }
            } else if(exits.empty() && target != 0.0) {
                planner::OrderIntent i = intent(t, "sx" + ns + "t", "BUY", "LIMIT", qty, "exit");
                i.limit_price = strategy::px(target);
                i.session = "ALL";
                place({i});
            }
        }
    }
};

}  // namespace short_trader
}  // namespace otr

#endif
