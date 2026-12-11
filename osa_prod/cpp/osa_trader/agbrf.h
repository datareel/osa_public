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

// agbrf.h: AGBRF, the adjustable goal based risk factor (risk per trade from an earnings goal for a period).
//
// The C++ production version of python/osa_sip/osa_sip/broker/agbrf.py (the Python file stays the development
// version and the reference; tests: python/osa_sip/tests/test_trader_agbrf_cpp.py). Dates are 'YYYY-MM-DD' strings;
// day_pnls is a list of [date, P/L]. Trading days are weekdays (holidays are not known here, as in Python).

#ifndef OSA_TRADER_AGBRF_H
#define OSA_TRADER_AGBRF_H

#include <algorithm>
#include <filesystem>
#include <map>
#include <regex>

#include "ledger.h"
#include "pandas_lite.h"
#include "strategy.h"
#include "news_slots.h"

namespace otr {
namespace agbrf {

struct GoalConfigError : RuleError {
    using RuleError::RuleError;
};

inline double sf(const J &s, const char *k) { return fnum(attr(s, k), k); }
inline std::string ss(const J &s, const char *k) { return py_str(attr(s, k)); }

inline std::string period_name(const std::string &p) {
    if(p == "daily") return "day";
    if(p == "weekly") return "week";
    if(p == "monthly") return "month";
    if(p == "yearly") return "year";
    throw RuleError("KeyError '" + p + "'");
}
inline std::string session_name(const std::string &s) {
    if(s == "pre") return "pre-market";
    if(s == "regular") return "regular session";
    if(s == "post") return "after-hours";
    throw RuleError("KeyError '" + s + "'");
}

// ---- dates as day numbers
inline long long day_of(const std::string &iso) {
    if(iso.size() < 10) throw RuleError("ValueError: not a date " + iso);
    return days_from_civil(std::stoi(iso.substr(0, 4)), std::stoi(iso.substr(5, 2)), std::stoi(iso.substr(8, 2)));
}
inline std::string iso_of(long long d) { return civil_date(d); }

// New entries allowed in a session (none outside the sessions)
inline J session_entry_limit(const J &s, const std::string &session) {
    if(session == "pre") return attr(s, "goal_trades_pre");
    if(session == "regular") return attr(s, "goal_trades_regular");
    if(session == "post") return attr(s, "goal_trades_post");
    return J();
}

inline std::vector<long long> trading_days(long long start, long long end) {
    std::vector<long long> out;
    // market holidays are not trading days (review 11/20: Thanksgiving counted as a day left)
    for(long long d = start; d <= end; d++) if(market_days::is_trading_day(d)) out.push_back(d);
    return out;
}

inline std::pair<long long, long long> period_bounds(long long day, const std::string &period) {
    if(period == "daily") return {day, day};
    if(period == "weekly") { long long s = day - weekday_of(day); return {s, s + 6}; }
    int y, m, d;
    civil_from_days(day, y, m, d);
    if(period == "monthly") {
        long long s = days_from_civil(y, m, 1);
        int ny, nm, nd;
        civil_from_days(s + 32, ny, nm, nd);
        return {s, days_from_civil(ny, nm, 1) - 1};
    }
    if(period == "yearly") return {days_from_civil(y, 1, 1), days_from_civil(y, 12, 31)};
    throw GoalConfigError("unknown goal period '" + period + "' (use daily, weekly, monthly, yearly)");
}

inline long long next_trading_day(long long day) {
    long long d = day + 1;
    while(weekday_of(d) >= 5) d++;
    return d;
}

// ---- the rules
inline double edge(const J &s) {
    double w = sf(s, "goal_win_rate");
    return w * sf(s, "goal_reward_risk") - (1 - w);
}
inline double adjusted_goal(const J &s, double capital) {
    double base = sf(s, "goal_base_capital");
    double ratio = base > 0 ? py_min(1.0, capital / base) : 1.0;
    return sf(s, "goal_amount") * py_max(0.0, ratio);
}
inline double carry_out(const J &s, double pnl, double target) {
    double cap = sf(s, "goal_amount") * sf(s, "goal_max_carryover_pct") / 100;
    return py_max(0.0, py_min(pnl - target, cap));
}
inline double risk_cap(const J &s, double capital) {
    return py_max(0.0, py_min(sf(s, "max_risk_per_trade"), capital * sf(s, "goal_max_risk_pct") / 100));
}
inline std::pair<double, std::string> risk_for(const J &s, double need, long long entries_left, double capital) {
    double cap = risk_cap(s, capital);
    double den = need > 0 ? double(std::max(1LL, entries_left)) * edge(s) : 1.0;
    if(den == 0.0) throw RuleError("ZeroDivisionError: float division by zero");   // no edge, as Python
    double raw = need > 0 ? need / den : 0.0;
    if(raw > cap) return {py_round(cap, 2), "capped"};
    double mn = sf(s, "goal_min_risk");
    if(raw < mn) return {py_round(py_min(mn, cap), 2), "floor"};
    return {py_round(raw, 2), ""};
}

struct Period { std::string start; double goal, carry_in, target, pnl, carry_out; };
struct History {
    double capital = 0, carry_in = 0, period_pnl = 0;
    std::vector<Period> periods;
    J record() const {
        J ps = J::array();
        for(const auto &p : periods)
            ps.push_back({{"start", p.start}, {"goal", p.goal}, {"carry_in", p.carry_in}, {"target", p.target},
                          {"pnl", p.pnl}, {"carry_out", p.carry_out}});
        return {{"capital", capital}, {"carry_in", carry_in}, {"period_pnl", period_pnl}, {"periods", ps}};
    }
    static History from_json(const J &j) {
        History h;
        h.capital = fnum(get(j, "capital"), "capital");
        h.carry_in = fnum(get(j, "carry_in"), "carry_in");
        h.period_pnl = fnum(get(j, "period_pnl"), "period_pnl");
        return h;
    }
};

using DayPnls = std::map<long long, double>;

inline long long start_day(const J &s, const DayPnls &pnls, long long today) {
    J gs = attr(s, "goal_start");
    if(py_truthy(gs)) return day_of(py_str(gs));
    long long mn = today;
    bool any = false;
    for(auto &kv : pnls) if(kv.first < today && (!any || kv.first < mn)) { mn = kv.first; any = true; }
    return any ? mn : today;
}

// Fold past day P/L (days before today only) into the goal history
inline History fold(const DayPnls &pnls, long long today, const J &s) {
    long long start = start_day(s, pnls, today);
    std::string per = ss(s, "goal_period");
    double capital = sf(s, "goal_base_capital"), carry = 0.0, period_pnl = 0.0;
    std::vector<Period> periods;
    long long current = period_bounds(today, per).first;
    bool have_open = false;
    long long open_start = 0;
    double goal = adjusted_goal(s, capital);
    auto close = [&](long long p_start) {
        double target = py_max(0.0, goal - carry);
        double out = carry_out(s, period_pnl, target);
        periods.push_back({iso_of(p_start), py_round(goal, 2), py_round(carry, 2), py_round(target, 2), py_round(period_pnl, 2),
                           py_round(out, 2)});
        carry = out;
        period_pnl = 0.0;
    };
    for(long long d : trading_days(start, today - 1)) {
        long long p_start = period_bounds(d, per).first;
        if(have_open && p_start != open_start) close(open_start);
        open_start = p_start;
        have_open = true;
        goal = adjusted_goal(s, capital);
        auto it = pnls.find(d);
        double v = it == pnls.end() ? 0.0 : it->second;
        capital += v;
        period_pnl += v;
    }
    if(have_open && open_start != current) close(open_start);
    History h;
    h.capital = py_round(capital, 2);
    h.carry_in = py_round(carry, 2);
    h.period_pnl = py_round(period_pnl, 2);
    h.periods = periods;
    return h;
}

// date -> the day P/L of each past day's ledger in a mode directory (YYYY-MM-DD.jsonl)
inline DayPnls ledger_day_pnls(const std::string &mode_dir, long long before) {
    DayPnls out;
    namespace fs = std::filesystem;
    std::error_code ec;
    if(!fs::is_directory(mode_dir, ec)) return out;
    std::vector<fs::path> files;
    for(auto &e : fs::directory_iterator(mode_dir, ec)) if(e.path().extension() == ".jsonl") files.push_back(e.path());
    std::sort(files.begin(), files.end());
    for(auto &p : files) {
        std::string stem = p.stem().string();
        static const std::regex re(R"(^\d{4}-\d{2}-\d{2}$)");
        if(!std::regex_match(stem, re)) continue;
        long long d = day_of(stem);
        if(d < before) out[d] = ledger::fold(ledger::read_records(p.string())).day_pnl(J::object());
    }
    return out;
}

struct GoalPlan {
    std::string period, period_start;
    double goal_amount = 0, capital = 0, goal = 0, carry_in = 0, target = 0, period_pnl = 0, remaining = 0;
    long long days_left = 0;
    double day_target = 0, today_pnl = 0;
    bool today_pnl_int = false;             // Python's sum() of no positions: the int 0
    long long entries_today = 0, entries_left = 0;
    double risk_per_trade = 0;
    std::string risk_bound, stop, stop_kind, session;
    long long session_entries = 0;
    J session_limit;
    J record() const {
        return {{"period", period}, {"period_start", period_start}, {"goal_amount", goal_amount}, {"capital", capital},
                {"goal", goal}, {"carry_in", carry_in}, {"target", target}, {"period_pnl", period_pnl},
                {"remaining", remaining}, {"days_left", days_left}, {"day_target", day_target}, {"today_pnl", today_pnl_int ? J((long long)today_pnl) : J(today_pnl)},
                {"entries_today", entries_today}, {"entries_left", entries_left}, {"risk_per_trade", risk_per_trade},
                {"risk_bound", risk_bound}, {"stop", stop}, {"stop_kind", stop_kind}, {"session", session},
                {"session_entries", session_entries}, {"session_limit", session_limit}};
    }
    std::string summary() const {
        std::string name = period_name(period);
        std::string head = "AGBRF " + name + " goal " + fmt("%.2f", goal) + " (target " + fmt("%.2f", target) + " after " +
                           fmt("%.2f", carry_in) + " carried), " + name + " P/L " + fmt("%.2f", period_pnl) + ", " +
                           fmt("%.2f", remaining) + " to go in " + std::to_string(days_left) + " day(s); today " +
                           fmt("%.2f", today_pnl) + " of " + fmt("%.2f", day_target);
        if(!stop.empty()) return head + "; no new trades: " + stop;
        std::string bound = risk_bound.empty() ? "" : " (" + risk_bound + ")";
        std::string left;
        if(!session_limit.is_null())
            left = ", " + session_name(session) + " entries " + std::to_string(session_entries) + " of " + py_str(session_limit);
        return head + "; risk " + fmt("%.2f", risk_per_trade) + "/trade" + bound + left;
    }
};

// Today's share of what the period still needs, and the trading days left (today included)
inline std::pair<double, long long> day_target(const J &s, double goal, double remaining_at_open, long long today) {
    auto pb = period_bounds(today, ss(s, "goal_period"));
    long long left = (long long)trading_days(today, pb.second).size();
    if(left == 0) left = 1;
    if(remaining_at_open <= 0) return {0.0, left};
    double even = goal / double(std::max<long long>(1, (long long)trading_days(pb.first, pb.second).size()));
    return {py_min(remaining_at_open / double(left), even * sf(s, "goal_max_day_multiple")), left};
}

inline GoalPlan plan(const J &s, long long today, const History &hist, double today_pnl = 0.0, long long entries_today = 0,
                     const std::string &session = "", long long session_entries = 0) {
    std::string per = ss(s, "goal_period");
    if(per != "daily" && per != "weekly" && per != "monthly" && per != "yearly")
        throw GoalConfigError("unknown goal period '" + per + "' (use daily, weekly, monthly, yearly)");
    if(edge(s) <= 0)
        throw GoalConfigError("win rate " + ss(s, "goal_win_rate") + " with reward:risk " + ss(s, "goal_reward_risk") +
                              " has no edge: every trade loses on average, so no risk can reach a goal");
    double capital = hist.capital;
    double goal = adjusted_goal(s, capital);
    double target = py_max(0.0, goal - hist.carry_in);
    double remaining_open = target - hist.period_pnl;
    auto dt = day_target(s, goal, remaining_open, today);
    double share = dt.first;
    long long left = dt.second;
    double remaining = remaining_open - today_pnl;
    long long entries_left = std::max(0LL, (long long)sf(s, "goal_trades_per_day") - entries_today);
    auto rf = risk_for(s, share - today_pnl, entries_left, capital + today_pnl);
    std::string name = period_name(per);
    long long p_end = period_bounds(today, per).second;
    std::string stop, kind;
    J limit = session_entry_limit(s, session);
    double floor = sf(s, "goal_base_capital") * sf(s, "goal_min_capital_pct") / 100;
    if(capital + today_pnl < floor) {
        kind = "capital";
        stop = "capital " + fmt("%.2f", capital + today_pnl) + " is under the floor " + fmt("%.2f", floor) + " (" +
               fmt_0f(sf(s, "goal_min_capital_pct")) + "% of " + fmt("%.2f", sf(s, "goal_base_capital")) + ")";
    } else if(remaining <= 0) {
        kind = "goal";
        stop = name + " goal met; trading resumes " + iso_of(next_trading_day(p_end));
    } else if(per != "daily" && py_truthy(attr(s, "goal_stop_on_day_target")) && today_pnl >= share) {
        kind = "day_target";
        stop = "today's target " + fmt("%.2f", share) + " met; trading resumes " + iso_of(next_trading_day(today));
    } else if(!limit.is_null() && double(session_entries) >= fnum(limit, "limit")) {
        kind = "entries";
        stop = py_str(limit) + " " + session_name(session) + " entries (overtrading guard)";
    }
    GoalPlan g;
    g.period = per;
    g.period_start = iso_of(period_bounds(today, per).first);
    g.goal_amount = sf(s, "goal_amount");
    g.capital = py_round(capital + today_pnl, 2);
    g.goal = py_round(goal, 2);
    g.carry_in = hist.carry_in;
    g.target = py_round(target, 2);
    g.period_pnl = py_round(hist.period_pnl + today_pnl, 2);
    g.remaining = py_round(remaining, 2);
    g.days_left = left;
    g.day_target = py_round(share, 2);
    g.today_pnl = py_round(today_pnl, 2);
    g.entries_today = entries_today;
    g.entries_left = entries_left;
    g.risk_per_trade = stop.empty() ? rf.first : 0.0;
    g.risk_bound = stop.empty() ? rf.second : "";
    g.stop = stop;
    g.stop_kind = kind;
    g.session = session;
    g.session_entries = session_entries;
    g.session_limit = limit;
    return g;
}

// ---- projections
inline std::vector<long long> projection_days(const J &s, long long today) {
    std::string per = ss(s, "goal_period");
    auto pb = period_bounds(today, per);
    std::vector<long long> days = trading_days(pb.first, pb.second);
    if(per == "yearly") {
        std::map<int, long long> firsts;
        for(long long d : days) { int y, m, dd; civil_from_days(d, y, m, dd); if(!firsts.count(m)) firsts[m] = d; }
        days.clear();
        for(auto &kv : firsts) days.push_back(kv.second);
        std::sort(days.begin(), days.end());
    }
    return days;
}

inline long long losses_to_floor(const J &s, double capital) {
    double floor = sf(s, "goal_base_capital") * sf(s, "goal_min_capital_pct") / 100;
    long long n = 0;
    while(capital > floor && n < 1000 && risk_cap(s, capital) > 0) {
        capital -= risk_cap(s, capital);
        n++;
    }
    return n;
}

inline std::string weekday_abbr(long long d) {
    static const char *names[] = {"Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"};
    return names[weekday_of(d)];
}

inline J projection(const J &s, long long today, const History &hist, long long steps = 7) {
    double goal = adjusted_goal(s, hist.capital);
    double target = py_max(0.0, goal - hist.carry_in);
    std::vector<double> points;
    if(steps > 1)
        for(long long i = 0; i < steps; i++) points.push_back(py_round(target * (-1 + 2.0 * double(i) / double(steps - 1)), 2));
    else points.push_back(0.0);
    J rows = J::array();
    long long tpd = (long long)sf(s, "goal_trades_per_day");
    for(long long d : projection_days(s, today)) {
        J cells = J::array();
        for(double pnl : points) {
            double capital = hist.capital + pnl;
            double cell_target = py_max(0.0, adjusted_goal(s, capital) - hist.carry_in);
            auto dtg = day_target(s, adjusted_goal(s, capital), cell_target - pnl, d);
            if(cell_target - pnl <= 0) cells.push_back(nullptr);
            else cells.push_back(risk_for(s, dtg.first, tpd, capital).first);
        }
        rows.push_back({{"day", iso_of(d)}, {"weekday", weekday_abbr(d)}, {"risk", cells}});
    }
    double cap = risk_cap(s, hist.capital);
    auto pb = period_bounds(today, ss(s, "goal_period"));
    double n_days = double(trading_days(pb.first, pb.second).size());
    double expected = cap * edge(s) * sf(s, "goal_trades_per_day") * n_days;
    J pts = J::array();
    for(double p : points) pts.push_back(p);
    return {{"period", ss(s, "goal_period")}, {"goal", py_round(goal, 2)}, {"carry_in", hist.carry_in},
            {"target", py_round(target, 2)}, {"capital", hist.capital}, {"edge", py_round(edge(s), 3)},
            {"risk_cap", py_round(cap, 2)}, {"period_pnl_columns", pts}, {"rows", rows},
            {"expected_at_cap", py_round(expected, 2)}, {"reachable", expected >= target},
            {"losing_trades_to_floor", losses_to_floor(s, hist.capital)}};
}

inline std::string format_projection(const J &p) {
    std::string name = period_name(py_str(p["period"]));
    std::vector<std::string> lines;
    lines.push_back("AGBRF " + name + " goal " + fmt("%.2f", fnum(p["goal"], "g")) + ", carried in " +
                    fmt("%.2f", fnum(p["carry_in"], "c")) + ", target " + fmt("%.2f", fnum(p["target"], "t")) + "; capital " +
                    fmt("%.2f", fnum(p["capital"], "c")) + ", risk cap " + fmt("%.2f", fnum(p["risk_cap"], "r")) +
                    "/trade, edge " + fmt("%.2f", fnum(p["edge"], "e")) + " per $ risked");
    lines.push_back("Risk per trade at the open, by " + name + " P/L so far:");
    std::string head = "            ";
    for(const auto &c : p["period_pnl_columns"]) head += fmt("%10.0f", fnum(c, "c"));
    lines.push_back(head);
    for(const auto &r : p["rows"]) {
        std::string cells;
        for(const auto &v : r["risk"]) cells += v.is_null() ? std::string("      stop") : fmt("%10.2f", fnum(v, "v"));
        lines.push_back(py_str(r["weekday"]) + " " + py_str(r["day"]) + cells);
    }
    std::string verdict = py_truthy(p["reachable"]) ? "reachable" : "NOT reachable at the risk cap";
    lines.push_back("At the cap every trade, the " + name + " is expected to make " + fmt("%.2f", fnum(p["expected_at_cap"], "x")) +
                    ": the target is " + verdict + ". " + py_str(p["losing_trades_to_floor"]) +
                    " full-risk losses in a row reach the capital floor.");
    std::string out;
    for(size_t i = 0; i < lines.size(); i++) out += (i ? "\n" : "") + lines[i];
    return out;
}

}  // namespace agbrf
}  // namespace otr

#endif
