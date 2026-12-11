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

// report.h: the trader page in C++ (python/osa_sip/osa_sip/broker/report.py, which stays the development version and
// the reference): the results from the trader's ledgers, for the website (screeners/sip/trader).
//
//   sip_trader.inc.html / sip_trader.html   goal progress, account, P&L curve, every week, day and trade, open now
//   sip_trader_public.inc.html              the open website's copy (no prices, costs, held positions, open orders)
//   sip_trader_trades.csv                   one row per ticker per day (the round trip)
//   sip_trader_days.csv                     one row per trading day
//   sip_trader.json                         the headline numbers (the site's data status page)
//
// Paper writes these names; another mode adds its name. The page reads the ledgers only: no broker call. Open
// positions count at their cost. The public page never names the broker. HTML with htmlkit's exact text and number
// formats (cpp/osa_sip_run/sip_run_html.h).

#ifndef OSA_TRADER_REPORT_H
#define OSA_TRADER_REPORT_H

#include <cmath>
#include <filesystem>
#include <map>
#include <optional>
#include <string>
#include <vector>

#include "../osa_sip_run/sip_run_select.h"
#include "../osa_sip_run/sip_run_html.h"
#include "fillcheck.h"
#include "ledger.h"
#include "risk.h"
#include "trader_py.h"

namespace otr {
namespace report {

namespace fs = std::filesystem;
using siprun::Col3;

inline const char *TITLE = "SIP trader";
inline const char *DESCRIPTION = "The OSA SIP trader: paper trading results of the SIP day trade top 10";

inline std::string mode_name(const std::string &m) {
    static const std::map<std::string, std::string> M = {{"paper", "Paper trading"}, {"dry_run", "Dry run"},
                                                         {"virtual", "Virtual (simulated account)"}, {"live", "Live"}};
    auto it = M.find(m);
    return it == M.end() ? m : it->second;
}
inline std::string session_name(const std::string &s) {
    static const std::map<std::string, std::string> M = {{"pre", "Pre-market"}, {"regular", "Day"}, {"post", "After hours"}};
    auto it = M.find(s);
    return it == M.end() ? "" : it->second;
}

inline const std::vector<Col3> &TRADE_TABLE() {
    static const std::vector<Col3> v = {{"Day", "Day", "date"}, {"Ticker", "Ticker", "ticker"}, {"Session", "Session", "text"},
                                        {"Entry", "Entry", "text"}, {"Exit_Mode", "Exit plan", "text"}, {"Result", "Result", "badge"},
                                        {"Net", "Net $", "money"}, {"Net_Pct", "Net %", "spct"}, {"Shares", "Shares", "int"},
                                        {"Cost", "Bought $", "money"}, {"Avg_Buy", "Avg buy", "dec2"}, {"Avg_Sell", "Avg sell", "dec2"},
                                        {"Exits", "Exits", "text"}};
    return v;
}
inline const std::vector<Col3> &PUBLIC_TRADE_TABLE() {
    static const std::vector<Col3> v = [] {
        std::vector<Col3> o;
        for(const auto &c : TRADE_TABLE())
            if(c.key != "Shares" && c.key != "Cost" && c.key != "Avg_Buy" && c.key != "Avg_Sell" && c.key != "Exits" && c.key != "Entry") o.push_back(c);
        return o;
    }();
    return v;
}
inline const std::vector<Col3> &DAY_TABLE() {
    static const std::vector<Col3> v = {{"Day", "Day", "date"}, {"Trades", "Trades", "int"}, {"Wins", "Wins", "int"}, {"Win_Rate", "Win rate", "pct"},
                                        {"Net", "Net $", "money"}, {"Goal", "Goal $", "money"}, {"Goal_Pct", "Of goal", "pct"},
                                        {"Cumulative", "Cumulative $", "money"}, {"Orders", "Orders", "int"}, {"Note", "Note", "text"}};
    return v;
}
inline const std::vector<Col3> &WEEK_TABLE() {
    static const std::vector<Col3> v = {{"Week", "Week of", "date"}, {"Days", "Days", "int"}, {"Trades", "Trades", "int"}, {"Wins", "Wins", "int"},
                                        {"Net", "Net $", "money"}, {"Goal", "Goal $", "money"}, {"Goal_Pct", "Of goal", "pct"}};
    return v;
}
inline const std::vector<Col3> &OPEN_TABLE() {
    static const std::vector<Col3> v = {{"Ticker", "Ticker", "ticker"}, {"What", "Order", "text"}, {"Shares", "Shares", "int"},
                                        {"Limit", "Limit", "dec2"}, {"Stop", "Stop", "dec2"}, {"Status", "Status", "text"}};
    return v;
}
inline const std::vector<Col3> &HELD_TABLE() {
    static const std::vector<Col3> v = {{"Ticker", "Ticker", "ticker"}, {"Shares", "Shares", "int"}, {"Avg_Buy", "Avg buy", "dec2"},
                                        {"Cost", "Cost $", "money"}, {"Stop", "Stop", "dec2"}};
    return v;
}
inline const std::vector<Col3> &FILL_TABLE() {
    static const std::vector<Col3> v = {{"Day", "Day", "text"}, {"Ticker", "Ticker", "ticker"}, {"Leg", "Leg", "text"},
                                        {"Session", "Session", "text"}, {"Placed", "Placed", "text"}, {"Seen", "Fill seen", "text"},
                                        {"Shares", "Shares", "int"}, {"Order_Price", "Order price", "dec2"}, {"Fill_Price", "Fill", "dec2"},
                                        {"Bar_Low", "Bars low", "dec2"}, {"Bar_High", "Bars high", "dec2"},
                                        {"Minutes_Late", "Min late", "dec2"}, {"Gap_Dollars", "Gap $", "money"}, {"Flags", "Why", "text"}};
    return v;
}
inline std::vector<std::string> keys_of(const std::vector<Col3> &t) { std::vector<std::string> o; for(auto &c : t) o.push_back(c.key); return o; }

inline std::string report_name(const std::string &mode) { return mode == "paper" ? "sip_trader" : "sip_trader_" + mode; }

// (daily goal, weekly goal) from the AGBRF goal_amount / goal_period, or (None, None) when goals are off
inline std::pair<J, J> goals(const J &s) {
    if(s.is_null() || !py_truthy(s.contains("goal_enabled") ? s.at("goal_enabled") : J(true))) return {J(), J()};
    static const std::map<std::string, int> PD = {{"daily", 1}, {"weekly", 5}, {"monthly", 21}, {"yearly", 252}};
    auto it = PD.find(py_str(get(s, "goal_period")));
    int days = it == PD.end() ? 5 : it->second;
    double daily = reg::to_float(s.at("goal_amount"), "goal_amount") / days;
    return {J(py_round(daily, 2)), J(py_round(daily * 5, 2))};
}

// ---- the Exits labels ----

inline const double BREAKEVEN_BAND = 0.005;
inline bool starts(const std::string &s, const char *p) { return s.rfind(p, 0) == 0; }

inline std::optional<double> pyfloat(const J &v) {
    if(v.is_null() || v.is_boolean()) { if(v.is_boolean()) return v.get<bool>() ? 1.0 : 0.0; return std::nullopt; }
    if(v.is_number()) return v.get<double>();
    if(v.is_string()) { try { return reg::to_float(v, "f"); } catch(...) { return std::nullopt; } }
    return std::nullopt;
}

inline std::string stop_kind(const J &stop_v, const J &avg_v, const std::string &note) {
    if(starts(note, "explosive runner trail")) return "explosive_trail";
    if(starts(note, "exit trail")) return "trail";
    if(starts(note, "breakeven") || starts(note, "Target 1 filled: stop to cost")) return "breakeven";
    if(!starts(note, "plan: stop raised")) return "stop";
    auto stop = pyfloat(stop_v), avg = pyfloat(avg_v);
    if(!stop || !avg) return "stop";
    if(*avg <= 0 || *stop < *avg * (1 - BREAKEVEN_BAND)) return "stop";
    return *stop <= *avg * (1 + BREAKEVEN_BAND) ? "breakeven" : "trail";
}

inline std::string rtime(const J &r) { const J &t = get(r, "time"); return py_truthy(t) ? py_str(t) : ""; }

inline std::pair<std::string, J> stop_note(const J &records, const std::string &ticker, const J &until, const J &stop) {
    for(auto it = records.rbegin(); it != records.rend(); ++it) {
        const J &r = *it;
        if(!eq(r, "event", "stop_level") || !(get(r, "ticker") == J(ticker))) continue;
        if(py_truthy(until) && rtime(r) > py_str(until)) continue;
        if(!stop.is_null()) {
            auto a = pyfloat(get(r, "stop_price")), b = pyfloat(stop);
            if(!a || !b) continue;
            if(std::fabs(*a - *b) > 0.0051) continue;
        }
        return {py_truthy(get(r, "note")) ? py_str(r.at("note")) : "", get(r, "time")};
    }
    return {"", J()};
}

inline J avg_cost_at(const ledger::DayState &st, const J &records, const std::string &ticker, const J &until) {
    double shares = 0, cost = 0;
    std::map<std::string, double> seen;
    for(const auto &r : records) {
        if(!eq(r, "event", "status") || !(get(r, "ticker") == J(ticker)) || (py_truthy(until) && rtime(r) >= py_str(until))) continue;
        const J *o = st.orders.find(py_str(get(r, "client_order_id")));
        if(!o) continue;
        double q = py_truthy(get(r, "filled_qty")) ? reg::to_float(r.at("filled_qty"), "q") : 0.0;
        std::string cid = py_str(o->at("client_order_id"));
        double nw = q - (seen.count(cid) ? seen[cid] : 0.0);
        if(nw <= 0) continue;
        seen[cid] = q;
        if(py_str(o->at("side")) == "BUY") {
            J p = py_truthy(get(r, "filled_price")) ? r.at("filled_price") : (py_truthy(get(*o, "limit_price")) ? o->at("limit_price") : J(0));
            shares += nw;
            cost += nw * reg::to_float(p, "p");
        } else {
            double avg = shares ? cost / shares : 0.0;
            shares = std::max(0.0, shares - nw);
            cost = avg * shares;
        }
    }
    return shares > 0 ? J(cost / shares) : J();
}

inline std::string sold_stop(const ledger::DayState &st, const J &records, const std::string &ticker, const J &stop, const J &when, const J &avg) {
    auto ns = stop_note(records, ticker, when, stop);
    J a = avg_cost_at(st, records, ticker, py_truthy(ns.second) ? ns.second : when);
    return stop_kind(stop, py_truthy(a) ? a : avg, ns.first);
}

inline bool stop_sell_trigger(const J &r) {
    std::string ev = py_str(get(r, "event"));
    return ev == "plan_exit" || ev == "toxic_loss_exit" || ev == "session_only_exit" || ev == "ext_stop" || ev == "exit_fallback";
}

inline std::string trigger_label(const J &rec, const ledger::DayState &st, const J &records, const J &avg) {
    std::string ev = py_str(get(rec, "event"));
    if(ev == "toxic_loss_exit") return "toxic";
    if(ev == "session_only_exit") return starts(py_truthy(get(rec, "reason")) ? py_str(rec.at("reason")) : "", "toxic_loss_exit") ? "toxic" : "session_end";
    if(ev == "exit_fallback") return "fallback";
    if(ev == "ext_stop") return sold_stop(st, records, py_str(get(rec, "ticker")), get(rec, "stop"), get(rec, "time"), avg);
    std::string plan = py_truthy(get(rec, "exit_plan")) ? py_str(rec.at("exit_plan")) : "", model = py_truthy(get(rec, "model")) ? py_str(rec.at("model")) : "";
    if(plan == "exit_trail") return "trail";
    if(plan == "runner" || plan == "partial") return "explosive_trail";
    if(model == "runner_hod" || model == "low_bounce" || model == "forced" ||
       (py_truthy(get(rec, "reason")) ? py_str(rec.at("reason")) : "").find("time stop") != std::string::npos)
        return "time_stop";
    return "plan";
}

inline std::vector<std::string> exit_labels(const ledger::DayState &st, const std::string &ticker, const J &records) {
    const ledger::Holding *h = st.holdings.find(ticker);
    J avg = h ? J(h->avg_cost()) : J();
    std::map<std::string, J> filled_at;
    for(const auto &r : records)
        if(eq(r, "event", "status") && eq(r, "status", "FILLED")) {
            std::string cid = py_str(get(r, "client_order_id"));
            if(!filled_at.count(cid)) filled_at[cid] = get(r, "time");
        }
    std::vector<std::string> out;
    bool has_records = records.is_array() && !records.empty();
    for(const auto &k : st.orders.keys) {
        const J &o = *st.orders.find(k);
        if(py_str(o.at("ticker")) != ticker || py_str(o.at("side")) != "SELL" || py_str(o.at("status")) != "FILLED") continue;
        std::string leg = py_str(o.at("leg"));
        if(py_str(o.at("purpose")) == "flatten") out.push_back("flatten");
        else if(!leg.empty() && leg.back() == 't') out.push_back("T" + leg.substr(1, leg.size() - 2));
        else if(!has_records) out.push_back("stop");
        else if(py_str(o.at("order_type")) == "STOP_LOSS") {
            std::string cid = py_str(o.at("client_order_id"));
            out.push_back(sold_stop(st, records, ticker, get(o, "stop_price"), filled_at.count(cid) ? filled_at[cid] : J(), avg));
        } else {
            std::string placed = py_truthy(get(o, "placed_at")) ? py_str(o.at("placed_at")) : "";
            const J *rec = nullptr;
            for(auto it = records.rbegin(); it != records.rend(); ++it)
                if(stop_sell_trigger(*it) && get(*it, "ticker") == J(ticker) && rtime(*it) <= placed) { rec = &*it; break; }
            if(rec && eq(*rec, "event", "session_only_exit")) {
                for(auto it = records.rbegin(); it != records.rend(); ++it)
                    if(eq(*it, "event", "toxic_loss_exit") && get(*it, "ticker") == J(ticker) && get(*it, "time") == get(*rec, "time")) { rec = &*it; break; }
            }
            out.push_back(rec ? trigger_label(*rec, st, records, avg) : "stop");
        }
    }
    return out;
}

inline std::string exits(const ledger::DayState &st, const std::string &ticker, const J &records) {
    auto l = exit_labels(st, ticker, records);
    std::string s;
    for(size_t i = 0; i < l.size(); i++) s += (i ? ", " : "") + l[i];
    return s;
}

inline std::string entry_session(const ledger::DayState &st, const std::string &ticker, const osacal::Closes &closes) {
    std::vector<std::string> times;
    for(const auto &k : st.orders.keys) {
        const J &o = *st.orders.find(k);
        if(py_str(o.at("ticker")) != ticker || py_str(o.at("purpose")) != "entry") continue;
        J fq = get(o, "filled_qty");
        if(!(py_truthy(fq) && fnum(fq, "q") > 0)) continue;
        if(py_truthy(get(o, "placed_at"))) times.push_back(py_str(o.at("placed_at")));
    }
    if(times.empty()) return "";
    std::sort(times.begin(), times.end());
    return session_name(risk::session_of(times[0], osacal::close_minute(times[0].substr(0, 10), closes)));
}

inline J rnd(double x, int nd) { return J(py_round(x, nd)); }

struct DayOut { std::vector<J> trades; J total; };

inline DayOut day_trades(const std::string &day, const J &records, const J &daily_goal, const osacal::Closes &closes) {
    ledger::DayState st = ledger::fold(records);
    DayOut d;
    for(const auto &t : st.holdings.keys) {
        const ledger::Holding &h = *st.holdings.find(t);
        if(h.bought <= 0) continue;
        double net = h.realized();
        J row = J::object();
        row["Day"] = day;
        row["Ticker"] = t;
        row["Session"] = entry_session(st, t, closes);
        row["Entry"] = st.entry_modes.has(t) ? *st.entry_modes.find(t) : J("");
        row["Exit_Mode"] = st.exit_modes.has(t) ? *st.exit_modes.find(t) : J("");
        row["Result"] = h.shares() ? "Open" : net > 0 ? "Win" : "Loss";
        row["Net"] = py_round(net, 2);
        row["Net_Pct"] = h.cost ? rnd(net / h.cost, 5) : J();
        row["Shares"] = (long long)py_round_int(h.bought);
        row["Cost"] = py_round(h.cost, 2);
        row["Avg_Buy"] = py_round(h.avg_cost(), 4);
        row["Avg_Sell"] = h.sold ? rnd(h.proceeds / h.sold, 4) : J();
        row["Exits"] = exits(st, t, records);
        d.trades.push_back(row);
    }
    long long closed = 0, wins = 0;
    std::vector<double> nets;
    for(const auto &t : d.trades) {
        if(t.at("Result") != J("Open")) { closed++; if(t.at("Result") == J("Win")) wins++; }
        nets.push_back(t.at("Net").get<double>());
    }
    J net = nets.empty() ? J(0LL) : J(py_round(py_sum(nets), 2));
    std::vector<J> kills;
    for(const auto &r : records) if(eq(r, "event", "kill")) kills.push_back(get(r, "reason"));
    const J *stop = nullptr;
    for(auto it = records.rbegin(); it != records.rend(); ++it) if(eq(*it, "event", "goal") && py_truthy(get(*it, "stop"))) { stop = &*it; break; }
    std::vector<std::string> parts;
    if(!kills.empty()) parts.push_back("kill switch: " + py_str(kills.back()));
    if(stop) parts.push_back("AGBRF: " + py_str(stop->at("stop")));
    if(st.flattened) parts.push_back("flattened");
    std::string note;
    for(size_t i = 0; i < parts.size(); i++) note += (i ? "; " : "") + parts[i];
    double netv = net.get<double>();
    J total = J::object();
    total["Day"] = day;
    total["Trades"] = (long long)d.trades.size();
    total["Wins"] = wins;
    total["Win_Rate"] = closed ? J(double(wins) / double(closed)) : J();
    total["Net"] = net;
    total["Goal"] = daily_goal;
    total["Goal_Pct"] = py_truthy(daily_goal) ? J(netv / daily_goal.get<double>()) : J();
    total["Orders"] = st.placed;
    total["Note"] = note;
    d.total = total;
    return d;
}

inline std::vector<std::pair<std::string, std::string>> ledger_days(const std::string &mode_dir) {
    std::vector<std::string> paths;
    std::error_code ec;
    if(fs::is_directory(mode_dir, ec))
        for(const auto &e : fs::directory_iterator(mode_dir, ec))
            if(e.path().extension() == ".jsonl") paths.push_back(e.path().string());
    std::sort(paths.begin(), paths.end());
    std::vector<std::pair<std::string, std::string>> out;
    static const std::regex day_rx(R"(^\d{4}-\d{2}-\d{2}$)");
    for(auto &p : paths) {
        std::string stem = fs::path(p).stem().string();
        long long us;
        if(std::regex_match(stem, day_rx) && human::from_iso(stem, us, false)) out.push_back({stem, p});
    }
    return out;
}

struct Collected { std::vector<J> trades, days; };

inline Collected collect(const std::string &mode_dir, const J &daily_goal, const osacal::Closes &closes) {
    Collected c;
    double cum = 0.0;
    for(auto &dp : ledger_days(mode_dir)) {
        auto d = day_trades(dp.first, ledger::Writer::read_records_py(dp.second), daily_goal, closes);
        cum += d.total.at("Net").get<double>();
        d.total["Cumulative"] = py_round(cum, 2);
        for(auto &t : d.trades) c.trades.push_back(t);
        c.days.push_back(d.total);
    }
    return c;
}

inline std::vector<J> weeks(const std::vector<J> &days, const J &weekly_goal) {
    std::vector<std::string> order;
    std::map<std::string, J> out;
    for(const auto &d : days) {
        std::string ds = py_str(d.at("Day"));
        long long dn = mtf::day_of(entry_discipline::naive_et(ds + "T12:00:00"));
        int wd = (int)((dn % 7 + 7 + 3) % 7);          // Monday 0 (1970-01-01 was a Thursday)
        std::string key = civil_date(dn - wd);
        if(!out.count(key)) {
            order.push_back(key);
            out[key] = J{{"Week", key}, {"Days", 0LL}, {"Trades", 0LL}, {"Wins", 0LL}, {"Net", 0.0}, {"Goal", weekly_goal}};
        }
        J &w = out[key];
        w["Days"] = w["Days"].get<long long>() + 1;
        w["Trades"] = w["Trades"].get<long long>() + d.at("Trades").get<long long>();
        w["Wins"] = w["Wins"].get<long long>() + d.at("Wins").get<long long>();
        w["Net"] = py_round(w["Net"].get<double>() + d.at("Net").get<double>(), 2);
    }
    std::vector<J> rows;
    for(auto &k : order) {
        J w = out[k];
        w["Goal_Pct"] = py_truthy(weekly_goal) ? J(w["Net"].get<double>() / weekly_goal.get<double>()) : J();
        rows.push_back(w);
    }
    return rows;
}

inline std::string lowercase(std::string s) { return lower(std::move(s)); }

inline J today_status(const J &records, const J &kill_reason) {
    ledger::DayState st = ledger::fold(records);
    auto last = [&](const char *ev) -> J {
        for(auto it = records.rbegin(); it != records.rend(); ++it) if(eq(*it, "event", ev)) return *it;
        return J();
    };
    J open_rows = J::array();
    for(const J *o : st.open_orders()) {
        J fq = py_truthy(get(*o, "filled_qty")) ? o->at("filled_qty") : J(0LL);
        const J &q = o->at("quantity");
        J sh = (q.is_number_integer() && fq.is_number_integer()) ? J(q.get<long long>() - fq.get<long long>()) : J(q.get<double>() - fq.get<double>());
        open_rows.push_back(J{{"Ticker", o->at("ticker")},
                              {"What", py_str(o->at("leg")) + " " + lowercase(py_str(o->at("side"))) + " " + lowercase(py_str(o->at("order_type")))},
                              {"Shares", sh}, {"Limit", get(*o, "limit_price")}, {"Stop", get(*o, "stop_price")}, {"Status", o->at("status")}});
    }
    J held = J::array();
    for(auto &p : st.held())
        held.push_back(J{{"Ticker", p.first}, {"Shares", p.second->shares()}, {"Avg_Buy", p.second->avg_cost()},
                         {"Cost", py_round(double(p.second->shares()) * p.second->avg_cost(), 2)},
                         {"Stop", st.stops.has(p.first) ? *st.stops.find(p.first) : J()}});
    J cycle;
    for(auto it = records.rbegin(); it != records.rend(); ++it)
        if(eq(*it, "event", "cycle_ok") || eq(*it, "event", "flattened")) { cycle = it->at("time"); break; }
    J dp = st.day_pnl_j(J::object());
    return J{{"open_orders", open_rows}, {"held", held}, {"day_pnl", dp.is_number_integer() ? dp : J(py_round(dp.get<double>(), 2))},
             {"start_cash", st.start_cash}, {"goal", last("goal")}, {"cash", last("cash")}, {"last_cycle", cycle},
             {"kill", py_truthy(kill_reason) ? kill_reason : J("clear")}, {"orders_today", st.placed}};
}

// sum(d['Net'] for d in days) rounded: the int 0 while every Net is an int (Python's sum stays an int)
inline J net_sum(const std::vector<J> &days) {
    std::vector<double> dn;
    bool all_int = true;
    for(auto &d : days) { const J &v = d.at("Net"); if(!v.is_number_integer()) all_int = false; dn.push_back(fnum(v, "n")); }
    if(all_int) { long long s = 0; for(auto &d : days) s += d.at("Net").get<long long>(); return J(s); }
    return J(py_round(py_sum(dn), 2));
}

// ---- the HTML ----

inline std::string f1(double v) { return siprun::fmtf(v, 1); }
inline std::string esc_s(const std::string &s) { return siprun::esc_s(s); }
inline std::string esc(const J &v) { return siprun::esc(v); }
inline std::string money(const J &v) { return siprun::money(v); }
inline std::string pct(const J &v, int d = 1) { return siprun::hpct(v, d, false); }
inline std::string badge(const std::string &text, const char *cls) { return siprun::badge(J(text), cls); }

inline std::string crumbs2(const std::string &back, const std::string &href, const std::string &title) {
    std::string sep = "<span aria-hidden=\"true\">/</span>";
    return std::string("<nav class=\"osa-crumbs\" aria-label=\"Breadcrumb\"><a href=\"") + siprun::SITE_URL + "\">" + siprun::SITE_NAME + "</a>" + sep +
           "<a href=\"" + esc_s(href) + "\">" + esc_s(back) + "</a>" + sep + "<span>" + esc_s(title) + "</span></nav>";
}

inline std::string pnl_svg(const std::vector<J> &days, const J &daily_goal) {
    if(days.empty()) return "";
    std::vector<double> values = {0.0};
    for(auto &d : days) values.push_back(d.at("Cumulative").get<double>());
    std::vector<double> pace;
    if(py_truthy(daily_goal)) for(size_t i = 0; i < values.size(); i++) pace.push_back(daily_goal.get<double>() * double(i));
    std::vector<std::string> labels = {"start"};
    for(auto &d : days) labels.push_back(py_str(d.at("Day")).substr(5));
    double w = 760, h = 220, left = 64, right = 12, top = 12, bottom = 28;
    std::vector<double> all = values;
    all.insert(all.end(), pace.begin(), pace.end());
    double lo = *std::min_element(all.begin(), all.end()), hi = *std::max_element(all.begin(), all.end());
    double pad = std::max((hi - lo) * 0.1, 10.0);
    lo -= pad;
    hi += pad;
    auto x = [&](size_t i) { return left + (w - left - right) * double(i) / double(std::max<size_t>(values.size() - 1, 1)); };
    auto y = [&](double v) { return top + (h - top - bottom) * (hi - v) / (hi - lo); };
    auto line = [&](const std::vector<double> &vs) {
        std::string s;
        for(size_t i = 0; i < vs.size(); i++) s += (i ? " " : "") + f1(x(i)) + "," + f1(y(vs[i]));
        return s;
    };
    size_t step = std::max<size_t>(1, labels.size() / 8);
    auto anchor = [&](size_t i) { return i == 0 ? "start" : i == labels.size() - 1 ? "end" : "middle"; };
    std::string ticks;
    for(size_t i = 0; i < labels.size(); i++)
        if(i % step == 0 || i == labels.size() - 1)
            ticks += "<text class=\"osa-eq-label\" x=\"" + f1(x(i)) + "\" y=\"212\" text-anchor=\"" + anchor(i) + "\">" + esc_s(labels[i]) + "</text>";
    std::string grid;
    for(int k = 0; k < 4; k++) {
        double v = lo + (hi - lo) * k / 3;
        grid += "<line class=\"osa-eq-grid\" x1=\"64\" x2=\"748\" y1=\"" + f1(y(v)) + "\" y2=\"" + f1(y(v)) + "\"/>"
                "<text class=\"osa-eq-label\" x=\"58\" y=\"" + f1(y(v) + 4) + "\" text-anchor=\"end\">" + siprun::commas(siprun::fmtf(v, 0)) + "</text>";
    }
    std::string zero = "<line class=\"osa-eq-zero\" x1=\"64\" x2=\"748\" y1=\"" + f1(y(0)) + "\" y2=\"" + f1(y(0)) + "\"/>";
    std::string goal = pace.empty() ? "" : "<polyline class=\"osa-eq-goal\" points=\"" + line(pace) + "\"/>";
    std::string dots;
    for(size_t i = 0; i < values.size(); i++) dots += "<circle class=\"osa-eq-dot\" cx=\"" + f1(x(i)) + "\" cy=\"" + f1(y(values[i])) + "\" r=\"3\"/>";
    return "<svg class=\"osa-eq\" viewBox=\"0 0 760 220\" role=\"img\" aria-label=\"Cumulative net P&amp;L by day "
           "against the goal pace\">" + grid + zero + goal + "<polyline class=\"osa-eq-pnl\" points=\"" + line(values) + "\"/>" + dots + ticks + "</svg>";
}

inline std::string goal_meter(const std::string &label, const J &value, const J &goal) {
    if(!py_truthy(goal)) return "<dt>" + esc_s(label) + "</dt><dd>" + money(value) + "</dd>";
    double v = fnum(value, "v"), g = goal.get<double>();
    double share = v / g;
    double width = std::max(0.0, std::min(100.0, 100 * share));
    std::string cls = v >= g ? "osa-up" : v < 0 ? "osa-down" : "";
    return "<div class=\"osa-goal\"><div class=\"osa-goal-head\"><span>" + esc_s(label) + "</span><span class=\"" + cls + "\">" + money(value) +
           " of " + money(goal) + " (" + pct(J(share), 0) + ")</span></div><div class=\"osa-meter-track\" role=\"img\" aria-label=\"" + esc_s(label) +
           ": " + siprun::pct(share, 0, false) + " of the goal\"><div class=\"osa-meter-fill" + (v >= g ? " osa-goal-met" : "") + "\" style=\"width:" +
           siprun::fmtf(width, 0) + "%\"></div></div></div>";
}

inline std::string live_tables(const J &status) {
    auto rows = [](const J &a) { std::vector<siprun::Row> v; if(a.is_array()) for(auto &x : a) v.push_back(x); return v; };
    return "<h2 style=\"margin-top:22px\">Holding now</h2>\n" +
           siprun::sortable_table("osa-trader-held", HELD_TABLE(), rows(get(status, "held")), "Ticker", false, false, "Nothing held.") +
           "\n<h2 style=\"margin-top:22px\">Open orders</h2>\n" +
           siprun::sortable_table("osa-trader-open", OPEN_TABLE(), rows(get(status, "open_orders")), "Ticker", false, false, "No open orders.");
}

inline std::string fill_section(const std::vector<J> &fills) {
    if(fills.empty()) return "";
    std::vector<siprun::Row> suspect;
    std::vector<double> g;
    for(const auto &f : fills) {
        if(lower(py_str(get(f, "Suspect"))) == "true") suspect.push_back(f);
        const J &gd = get(f, "Gap_Dollars");
        g.push_back(py_truthy(gd) ? reg::to_float(gd, "g") : 0.0);
    }
    double gap = g.empty() ? 0.0 : py_sum(g);
    std::string stats = badge(std::to_string(fills.size()) + " fills checked", "") +
                        badge(std::to_string(suspect.size()) + " suspect", suspect.empty() ? "osa-buy" : "osa-sell") + badge("gap " + money(J(gap)), "");
    std::reverse(suspect.begin(), suspect.end());
    return "<h2 style=\"margin-top:22px\">Fill check</h2>\n<div class=\"osa-badges\">" + stats + "</div>\n" +
           siprun::sortable_table("osa-trader-fills", FILL_TABLE(), suspect, "Day", true, true, "No suspect fills.") +
           "\n<p class=\"osa-note\">Each fill the broker reported, held against the 5 minute bars from the order to the cycle that saw\n"
           "the fill. Suspect: a buy limit filled over its limit or a sell limit under it, a fill outside the bars' range, or a fill\n"
           "seen more than 15 minutes after the price first went through the order's price (cycles run every 5 minutes, so up to a\n"
           "cycle of that is ours). Gap: what the fill cost against the order's price or the bars. Checked by the validation and by\n"
           "<code>osa_sip_trader.py fillcheck</code>; it never changes an order.</p>";
}

inline std::string render(const std::string &mode, const std::vector<J> &trades, const std::vector<J> &days, const std::vector<J> &week_rows,
                          const J &status, const J &daily_goal, const J &weekly_goal, const std::string &generated, bool pub,
                          const std::vector<J> &fills) {
    long long closed = 0, wins = 0;
    for(auto &t : trades) if(t.at("Result") != J("Open")) { closed++; if(t.at("Result") == J("Win")) wins++; }
    J net = net_sum(days);
    double netv = fnum(net, "n");
    std::string na = "&ndash;";
    const J *today = days.empty() ? nullptr : &days.back();
    const J *this_week = week_rows.empty() ? nullptr : &week_rows.back();
    bool is_today = today && py_str(today->at("Day")) == generated.substr(0, 10);
    J day_net = is_today ? today->at("Net") : J(0.0);
    long long gd = mtf::day_of(entry_discipline::naive_et(generated.substr(0, 10) + "T12:00:00"));
    std::string week_start = civil_date(gd - (int)((gd % 7 + 7 + 3) % 7));
    J week_net = (this_week && py_str(this_week->at("Week")) == week_start) ? this_week->at("Net") : J(0.0);
    std::string kill = py_truthy(get(status, "kill")) ? py_str(status.at("kill")) : "clear";
    std::string cls = netv > 0 ? "osa-up" : netv < 0 ? "osa-down" : "";
    std::string stats = badge(mode_name(mode), "osa-hold") +
                        badge(kill == "clear" ? "Kill switch clear" : "Kill switch: " + kill, kill == "clear" ? "osa-buy" : "osa-sell");
    J goal_rec = py_truthy(get(status, "goal")) ? status.at("goal") : J::object();
    J cash = py_truthy(get(status, "cash")) ? status.at("cash") : J::object();
    std::string agbrf;
    if(py_truthy(goal_rec)) {
        agbrf = "AGBRF today: target " + money(get(goal_rec, "day_target")) + ", risk " + money(get(goal_rec, "risk_per_trade")) + " per trade, " +
                esc(goal_rec.contains("entries_left") ? goal_rec.at("entries_left") : J(na)) + " entries left" +
                (py_truthy(get(goal_rec, "stop")) ? "; no new trades: " + esc(goal_rec.at("stop")) : "");
    }
    std::string goal_text = py_truthy(daily_goal) ? "The goal is " + money(daily_goal) + " a day (" + money(weekly_goal) + " a week)." : "AGBRF goals are off.";
    std::string cash_rows;
    if(py_truthy(cash)) {
        J uns = !get(cash, "unsettled").is_null() ? cash.at("unsettled") : get(cash, "sold_today");
        cash_rows = "<dt>Settled cash</dt><dd>" + money(get(cash, "settled")) + "</dd><dt>Unsettled (sales, T+1)</dt><dd>" + money(uns) +
                    "</dd><dt>Spendable now</dt><dd>" + money(get(cash, "spendable")) + "</dd>";
    }
    std::string holding;
    if(py_truthy(get(status, "held")))
        for(size_t i = 0; i < status.at("held").size(); i++) holding += (i ? ", " : "") + py_str(status.at("held")[i].at("Ticker"));
    const J &lc = get(status, "last_cycle");
    std::string last_cycle = py_truthy(lc) ? esc_s(std::regex_replace(py_str(lc), std::regex("T"), " ")) : na;
    long long at_goal = 0;
    for(auto &d : days) if(py_truthy(daily_goal) && fnum(d.at("Net"), "n") >= daily_goal.get<double>()) at_goal++;
    std::string best = na, worst = na;
    if(!days.empty()) {
        const J *b = &days[0], *wv = &days[0];
        for(auto &d : days) {
            if(fnum(d.at("Net"), "n") > fnum(b->at("Net"), "n")) b = &d;
            if(fnum(d.at("Net"), "n") < fnum(wv->at("Net"), "n")) wv = &d;
        }
        best = money(b->at("Net"));
        worst = money(wv->at("Net"));
    }
    std::vector<siprun::Row> wr(week_rows.rbegin(), week_rows.rend()), dr(days.rbegin(), days.rend()), tr(trades.rbegin(), trades.rend());
    std::string chart = days.empty() ? "" :
        "<section class=\"osa-card osa-wide\" style=\"margin-top:16px\"><h2>Net P&amp;L against the goal</h2>" + pnl_svg(days, daily_goal) +
        "<p class=\"osa-small\"><span class=\"osa-eq-key osa-eq-key-pnl\"></span> cumulative net <span class=\"osa-eq-key osa-eq-key-goal\"></span> goal pace (" +
        money(daily_goal) + " a day)</p></section>";
    std::string body = crumbs2("Stocks in play", "../reports/sip_report.inc.html", TITLE) +
        "\n<section class=\"osa-hero\">\n<div>\n<h1>" + esc_s(TITLE) + ": " + esc_s(lower(mode_name(mode))) + "</h1>\n<div class=\"osa-badges\">" + stats +
        "</div>\n<p class=\"osa-why\">The trader takes the SIP day trade top 10 of each session (pre-market, day, after\n"
        "hours) with the SIP risk rules: scale-in limit buys at the plan's levels, exits at the targets with a stop,\n"
        "everything sold by the day's flatten time, and the AGBRF goal sets the risk per trade. " + goal_text + "\n" +
        (mode == "paper" ? "Paper trading: orders and fills on a paper account; no real money." : "") + "</p>\n</div>\n<div class=\"osa-hero-side\">\n"
        "<span class=\"osa-dt-total " + cls + "\">Net " + money(net) + "</span>\n<span class=\"osa-muted\">Updated " + esc_s(generated) + " ET</span>\n"
        "</div></section>\n<div class=\"osa-grid\" style=\"margin-top:16px\">\n<section class=\"osa-card\"><h2>Goal</h2>\n" +
        goal_meter("Today", day_net, daily_goal) + "\n" + goal_meter("This week", week_net, weekly_goal) + "\n<p class=\"osa-small\">" + agbrf +
        "</p></section>\n<section class=\"osa-card\"><h2>Today</h2><dl class=\"osa-kv\">\n<dt>Day P&amp;L</dt><dd>" + money(get(status, "day_pnl")) +
        "</dd>\n<dt>Holding</dt><dd>" + esc_s(holding.empty() ? "nothing" : holding) + "</dd>\n<dt>Open orders</dt><dd>" +
        std::to_string(py_truthy(get(status, "open_orders")) ? status.at("open_orders").size() : 0) + "</dd>\n<dt>Orders placed</dt><dd>" +
        esc(status.contains("orders_today") ? status.at("orders_today") : J(0)) + "</dd>\n" + cash_rows + "\n<dt>Last trader cycle</dt><dd>" + last_cycle +
        "</dd>\n</dl></section>\n<section class=\"osa-card\"><h2>Since the start</h2><dl class=\"osa-kv\">\n<dt>Net</dt><dd>" + money(net) +
        "</dd>\n<dt>Trades</dt><dd>" + std::to_string(trades.size()) + " (" + std::to_string(closed) + " closed)</dd>\n<dt>Win rate</dt><dd>" +
        (closed ? pct(J(double(wins) / double(closed)), 0) : na) + "</dd>\n<dt>Trading days</dt><dd>" + std::to_string(days.size()) +
        "</dd>\n<dt>Days at the goal</dt><dd>" + std::to_string(at_goal) + " of " + std::to_string(days.size()) + "</dd>\n<dt>Best day</dt><dd>" + best +
        "</dd>\n<dt>Worst day</dt><dd>" + worst + "</dd>\n</dl></section>\n</div>\n" + chart + "\n" + (pub ? "" : live_tables(status)) +
        "\n<h2 style=\"margin-top:22px\">Week by week</h2>\n" +
        siprun::sortable_table("osa-trader-weeks", WEEK_TABLE(), wr, "Week", true, false, "No trading weeks yet.") +
        "\n<h2 style=\"margin-top:22px\">Day by day</h2>\n" +
        siprun::sortable_table("osa-trader-days", DAY_TABLE(), dr, "Day", true, false, "No trading days yet.") + "\n" + (pub ? "" : fill_section(fills)) +
        "\n<h2 style=\"margin-top:22px\">Every trade</h2>\n" +
        siprun::sortable_table("osa-trader-trades", pub ? PUBLIC_TRADE_TABLE() : TRADE_TABLE(), tr, "Day", true, true, "No trades yet.") +
        "\n<p class=\"osa-note\">One row per ticker per day: every buy and sell of the ticker that day. Net is realized\n"
        "(no commissions); shares still held count at their cost until they are sold. The session is\n"
        "the one of the first entry buy that filled. The page is rebuilt every 15 minutes from the trader's own\n"
        "ledger. Rules based automation from public market data, not financial advice.</p>\n" + siprun::TABLE_SCRIPT;
    return siprun::fragment("trader", body);
}

// json.dumps(head, indent=1) + '\n'
inline std::string head_json(const J &head) {
    std::string s = "{\n";
    size_t i = 0;
    for(auto it = head.begin(); it != head.end(); ++it, ++i)
        s += " " + dumps_compact(J(it.key())) + ": " + dumps_compact(it.value()) +
             (i + 1 < head.size() ? ",\n" : "\n");
    return s + "}\n";
}

inline void write_text(const std::string &path, const std::string &text) { siprun::write_file(path, siprun::public_text(text)); }

struct Head { long long trades = 0, days = 0; double net = 0; J json; };

// write: every trader page file; the headline numbers
inline Head write(const std::string &data_dir, const std::string &report_dir, const std::string &mode, const std::string &mode_dir, const std::string &today,
                  const J &settings, const J &kill_reason, const std::string &generated, const std::string &broker = "", int css_up = 1,
                  const osacal::Closes &closes = osacal::builtin()) {
    std::string title = broker.empty() ? std::string(TITLE) : std::string(TITLE) + " (" + broker + ")";
    auto g = goals(settings);
    Collected c = collect(mode_dir, g.first, closes);
    std::vector<J> week_rows = weeks(c.days, g.second);
    std::string lp = (fs::path(mode_dir) / (today + ".jsonl")).string();
    J status = today_status(ledger::Writer::read_records_py(lp), kill_reason);
    std::string html = render(mode, c.trades, c.days, week_rows, status, g.first, g.second, generated, false, fillcheck::read_all(report_dir, mode));
    std::string name = report_name(mode);
    fs::create_directories(report_dir);
    write_text((fs::path(report_dir) / (name + ".inc.html")).string(), html);
    const char *pf = std::getenv("OSA_PUBLIC_FRAGMENTS");
    std::string pfv = lower(strip(pf ? pf : "on"));
    if(!(pfv == "off" || pfv == "0" || pfv == "no" || pfv == "false"))
        write_text((fs::path(report_dir) / (name + "_public.inc.html")).string(),
                   render(mode, c.trades, c.days, week_rows, status, g.first, g.second, generated, true, {}));
    std::string up;
    for(int i = 0; i < css_up; i++) up += "../";
    write_text((fs::path(report_dir) / (name + ".html")).string(), siprun::standalone_page(title, html, up + "css/" + siprun::CSS_FILE, DESCRIPTION));
    fillcheck::write_csv_twin(data_dir, (fs::path(report_dir) / (name + "_trades.csv")).string(), siprun::make_table(c.trades, keys_of(TRADE_TABLE())));
    fillcheck::write_csv_twin(data_dir, (fs::path(report_dir) / (name + "_days.csv")).string(), siprun::make_table(c.days, keys_of(DAY_TABLE())));
    long long closed = 0, wins = 0;
    for(auto &t : c.trades) if(t.at("Result") != J("Open")) { closed++; if(t.at("Result") == J("Win")) wins++; }
    J net = net_sum(c.days);
    J head = J::object();
    head["mode"] = mode;
    head["generated"] = generated;
    head["days"] = (long long)c.days.size();
    head["trades"] = (long long)c.trades.size();
    head["wins"] = wins;
    head["closed"] = closed;
    head["net"] = net;
    head["daily_goal"] = g.first;
    head["weekly_goal"] = g.second;
    head["kill"] = status.at("kill");
    write_text((fs::path(report_dir) / (name + ".json")).string(), head_json(head));
    Head h;
    h.trades = (long long)c.trades.size();
    h.days = (long long)c.days.size();
    h.net = fnum(net, "n");
    h.json = head;
    return h;
}

}  // namespace report
}  // namespace otr

#endif
