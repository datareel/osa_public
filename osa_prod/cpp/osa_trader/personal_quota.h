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

// personal_quota.h: the per-session trade quota of the personal core (VIRTUAL money only: it acts only as the personal core in
// virtual or dry_run mode; live and paper never run it). Pre-market: up to personal_quota_pre_max news-based entries;
// regular: personal_quota_regular_target entries, forced on the pacing schedule; after hours: news-only, no quota.
//
// The C++ production version of python/osa_sip/osa_sip/broker/personal_quota.py (the Python file stays the development
// version and the reference; tests: python/osa_sip/tests/test_trader_personal_quota_cpp.py).
// NOTICE: rules based automation from public market data, not financial advice.

#ifndef OSA_TRADER_PERSONAL_QUOTA_H
#define OSA_TRADER_PERSONAL_QUOTA_H

#include <cstdlib>
#include <fstream>
#include <string>
#include <map>
#include <optional>
#include <regex>
#include <set>

#include "human.h"
#include "ledger.h"
#include "market_calendar.h"
#include "news_gate.h"
#include "risk.h"
#include "strategy.h"
#include "trader_py.h"

namespace otr {
namespace personal_quota {

inline const char *QUOTA_CORE = "personal";              // the default core the quota acts in (OSA_CORE=personal, as DEV)
// the core the quota acts in, the same for every caller (cron, a shell, the cockpit, the journal): OSA_QUOTA_CORE when
// set, else the first word of the MAIN data root's flags/quota_core (OSA_CORE_MAIN_DATA, which a dev core's
// environment sets while its OSA_DATA is the core's own root; else OSA_DATA, else OSAdata, else ~/osa_data; a site
// whose personal core has another name writes it there), else QUOTA_CORE
inline std::string trim_ws(std::string v) {
    v.erase(0, v.find_first_not_of(" \t\r\n"));
    v.erase(v.find_last_not_of(" \t\r\n") + 1);
    return v;
}
inline std::string quota_core() {
    const char *e = std::getenv("OSA_QUOTA_CORE");
    std::string v = trim_ws(e ? e : "");
    if(!v.empty()) return v;
    std::string root;
    for(const char *k : {"OSA_CORE_MAIN_DATA", "OSA_DATA", "OSAdata"}) {
        const char *d = std::getenv(k);
        if(d && *d) { root = d; break; }
    }
    if(root.empty()) {
        const char *h = std::getenv("HOME");
        root = std::string(h ? h : "") + "/osa_data";
    }
    std::ifstream f(root + "/flags/quota_core");
    std::string line;
    while(f && std::getline(f, line)) {
        line = trim_ws(line.substr(0, line.find('#')));
        if(line.empty()) continue;
        return line.substr(0, line.find_first_of(" \t"));
    }
    return QUOTA_CORE;
}
inline const char *FORCED_TYPE = "quota_forced";
inline const char *TIME_STOP = "quota_time_stop";
inline const int QUOTE_MAX_AGE_SEC = 90;
inline const double HALT_RESUME_MIN = 5.0;

// {"HH:MM": cumulative minimum}: every step_min from start to end, linear, the last one the target
inline J linear_schedule(long long target = 25, const std::string &start = "10:00", const std::string &end = "15:30",
                         int step_min = 30) {
    int s = std::stoi(start.substr(0, 2)) * 60 + std::stoi(start.substr(3, 2));
    int e = std::stoi(end.substr(0, 2)) * 60 + std::stoi(end.substr(3, 2));
    std::vector<std::string> points;
    for(int m = s; m <= e; m += step_min) {
        char b[8];
        std::snprintf(b, sizeof b, "%02d:%02d", (m / 60) % 24, m % 60);
        points.push_back(b);
    }
    long long n = (long long)points.size();
    J out = J::object();
    for(long long i = 0; i < n; i++) out[points[(size_t)i]] = i == n - 1 ? target : news_gate::floordiv(target * (i + 1), n);
    return out;
}

// '' or why a personal_quota_schedule is not usable
inline std::string schedule_check(const J &value) {
    if(!value.is_object()) return "must be an object {\"HH:MM\": cumulative entries}";
    static const std::regex hhmm(R"(^([01]\d|2[0-3]):[0-5]\d)");
    std::vector<std::string> keys;
    for(auto it = value.begin(); it != value.end(); ++it) keys.push_back(it.key());
    std::sort(keys.begin(), keys.end());
    long long last = -1;
    for(const auto &k : keys) {
        const J &v = value.at(k);
        // re.match with $: the end, or a final newline
        bool ok = std::regex_search(k, hhmm, std::regex_constants::match_continuous) &&
                  (k.size() == 5 || (k.size() == 6 && k[5] == '\n'));
        if(!ok || !("09:30" <= k && k < "16:00"))
            return py_repr_str(k) + " is not a time HH:MM in the regular session (09:30-16:00)";
        if(v.is_boolean() || !(v.is_number_integer()) || (v.is_number_integer() && !v.is_number_unsigned() && v.get<long long>() < 0))
            return k + ": " + py_repr(v) + " is not a whole number of entries";
        long long x = v.get<long long>();
        if(x < last) return k + ": " + std::to_string(x) + " is under the " + std::to_string(last) + " due earlier (the minimums are cumulative)";
        last = x;
    }
    return "";
}

// The quota acts: personal_quota on, the trader running as the personal core (OSA_CORE=personal), virtual or dry_run
inline bool active(const J &s, const std::string &mode, const std::map<std::string, std::string> *env = nullptr) {
    std::string core;
    if(env) { auto it = env->find("OSA_CORE"); if(it != env->end()) core = it->second; }
    else { const char *e = std::getenv("OSA_CORE"); if(e) core = e; }
    return py_truthy(attr_or(s, "personal_quota", J(false))) && (mode == "virtual" || mode == "dry_run") && strip(core) == quota_core();
}

// int(x) of a setting (Python int(): floats truncated, numeric strings parsed)
inline long long py_int(const J &v, const char *what) {
    if(v.is_number_integer()) return v.get<long long>();
    if(v.is_boolean()) return v.get<bool>() ? 1 : 0;
    if(v.is_number_float()) {
        double d = v.get<double>();
        if(!std::isfinite(d)) throw RuleError(std::string("cannot convert float to integer: ") + what);
        return (long long)d;
    }
    if(v.is_string()) {
        long long out;
        if(risk::py_int_str(v.get<std::string>(), out)) return out;
        throw RuleError(std::string("invalid literal for int(): ") + what);
    }
    throw RuleError(std::string("int() argument: ") + what);
}
inline long long setting_int(const J &s, const char *k, long long dflt) {
    J v = attr_or(s, k, J(dflt));
    return py_truthy(v) ? py_int(v, k) : 0;
}

// The cumulative regular-session minimum due at now (HH:MM), never over the target
inline long long required(const J &s, const std::string &now) {
    long long target = setting_int(s, "personal_quota_regular_target", 25);
    J sched = attr_or(s, "personal_quota_schedule", J());
    if(!py_truthy(sched)) sched = linear_schedule(target);
    std::string t = now.substr(11, 5);
    bool any = false;
    long long mx = 0;
    for(auto it = sched.begin(); it != sched.end(); ++it) {
        if(!(it.key() <= t)) continue;
        long long v = py_int(it.value(), "schedule");
        if(!any || v > mx) mx = v;
        any = true;
    }
    return any ? std::min(target, mx) : 0;
}

// The session's entry cap: pre personal_quota_pre_max, regular the target, post none
inline std::optional<long long> cap(const J &s, const std::string &session) {
    if(session == "pre") return setting_int(s, "personal_quota_pre_max", 10);
    if(session == "regular") return setting_int(s, "personal_quota_regular_target", 25);
    return std::nullopt;
}

// risk.session_of(datetime.fromisoformat(text)) ('' when it is no time)
inline std::string session_of_text(const J &time, const osacal::Closes &closes) {
    std::string t = py_str(time);
    long long us;
    if(!human::from_iso(t, us, false)) return "";
    long long secs = (long long)std::floor(double(us) / 1e6);
    long long day = (long long)std::floor(double(secs) / 86400.0);
    int minute = int((secs - day * 86400) / 60);
    return risk::session_of_minute(minute, osacal::close_minute(civil_date(day), closes));
}

// The session's entries today, each {ticker, time, forced, basis}: an entry_levels line with a buy that filled or
// still works (a buy cancelled unfilled gives the entry back)
inline J session_entries(const J &records, const ledger::DayState &st, const std::string &session,
                         const osacal::Closes &closes = osacal::builtin()) {
    std::vector<const J *> lines;
    for(const auto &r : records) if(eq(r, "event", "entry_levels")) lines.push_back(&r);
    J out = J::array();
    for(size_t i = 0; i < lines.size(); i++) {
        const J &r = *lines[i];
        J q = py_truthy(get(r, "quota")) ? get(r, "quota") : J::object();
        J qs = get(q, "session");
        std::string ses = py_truthy(qs) ? py_str(qs) : session_of_text(get(r, "time"), closes);
        if(!py_truthy(qs)) {
            if(ses != session) continue;
        } else if(!(qs.is_string() && qs.get<std::string>() == session)) continue;
        const J &t = get(r, "ticker");
        std::string start = py_truthy(get(r, "time")) ? py_str(get(r, "time")) : "";
        std::optional<std::string> nxt;
        for(size_t k = i + 1; k < lines.size(); k++)
            if(py_eq(get(*lines[k], "ticker"), t)) { nxt = py_truthy(get(*lines[k], "time")) ? py_str(get(*lines[k], "time")) : ""; break; }
        bool ok = false;
        for(const auto &key : st.orders.keys) {
            const J &o = *st.orders.find(key);
            if(!py_eq(get(o, "ticker"), t) || !eq(o, "purpose", "entry")) continue;
            std::string at = py_truthy(get(o, "placed_at")) ? py_str(get(o, "placed_at")) : "";
            if(at < start || (nxt && at >= *nxt && *nxt != start)) continue;
            const J &fq = get(o, "filled_qty");
            if((py_truthy(fq) ? fnum(fq, "filled_qty") : 0.0) > 0 || ledger::open_status(py_str(get(o, "status")))) { ok = true; break; }
        }
        if(ok) {
            J b = get(q, "basis");
            out.push_back(J{{"ticker", t}, {"time", start}, {"forced", py_truthy(get(q, "forced"))},
                            {"basis", py_truthy(b) ? b : J("organic")}});
        }
    }
    return out;
}

// The entry line's 'quota' field
inline J tag(const J &session, bool forced, const std::string &basis, const J &failed = J::array(), const J &news = J()) {
    J f = J::array();
    if(py_truthy(failed)) for(const auto &x : failed) f.push_back(x);
    J out = J{{"session", session}, {"forced", forced}, {"basis", basis}, {"failed_gates", f}};
    if(py_truthy(news)) out["news"] = news;
    return out;
}

inline J news_info(const J &item) {
    if(!py_truthy(item)) return J();
    const J &g = get(item, "gate_rating");
    const J &tt = get(item, "title");
    std::string title = py_truthy(tt) ? py_str(tt) : "";
    return J{{"rating", py_truthy(g) ? g : get(item, "rating")}, {"time", get(item, "time")},
             {"title", news_gate::cp_slice(title, 0, 160)}};
}

// The forced candidates, best first: the session list's rows by Day_Trade_Score, then the Alpaca SIP gainers not on
// the list in their scan order
inline J ranked(const J &plan, const J &gainers) {
    auto score = [](const J &r) -> double {
        const J &v = get(r, "Day_Trade_Score");
        double f;
        if(v.is_number() || v.is_boolean()) return reg::to_float(v, "score");
        if(v.is_string() && reg::py_float_str(v.get<std::string>(), f)) return f;
        return -HUGE_VAL;
    };
    std::vector<std::pair<double, J>> rows;
    if(plan.is_array())
        for(const auto &r : plan) if(py_truthy(get(r, "Ticker"))) rows.push_back({-score(r), r});
    py_sort(rows, [](const std::pair<double, J> &a, const std::pair<double, J> &b) { return a.first < b.first; });
    std::set<std::string> seen;
    J out = J::array();
    for(auto &r : rows) { seen.insert(pyjson::py_upper(py_str(r.second.at("Ticker")))); out.push_back(r.second); }
    long long i = 0;
    if(py_truthy(gainers))
        for(const auto &x : gainers) {
            i++;
            const J &tv = get(x, "Ticker");
            std::string t = pyjson::py_upper(py_truthy(tv) ? py_str(tv) : "");
            if(t.empty() || seen.count(t)) continue;
            seen.insert(t);
            const J &p = get(x, "Price");
            out.push_back(J{{"Ticker", t}, {"Close", p}, {"Reference_Price", p}, {"Intraday_Last", p},
                            {"Gainer_Change", get(x, "Change")}, {"Gainer_Rank", i}, {"Source", "Alpaca SIP gainers"},
                            {"Direction", "Bullish"}});
        }
    return out;
}

// The plan row of a forced buy: a marketable limit personal_quota_entry_pad_pct over the last price; the list's stop and
// targets when they still bracket it, else a stop min_stop_pct (3 % without one) under the buy, targets at 2R / 3R
inline J forced_row(const J &row, double last, const J &s) {
    J padj = attr_or(s, "personal_quota_entry_pad_pct", J(0.3));
    double pad = py_truthy(padj) ? fnum(padj, "pad") : 0.0;
    double buy = strategy::px(last * (1 + pad / 100));
    Opt stop = num(get(row, "Stop_Exit")), t1 = num(get(row, "Sell_Target_1")), t2 = num(get(row, "Sell_Target_2"));
    if(!(stop && *stop != 0.0 && t1 && *t1 != 0.0 && *stop < buy && buy < *t1)) {
        J mj = attr_or(s, "min_stop_pct", J(0));
        double pct = py_truthy(mj) ? fnum(mj, "min_stop_pct") : 0.0;
        if(pct == 0.0) pct = 3.0;
        stop = strategy::px(buy * (1 - pct / 100));
        t1 = strategy::px(buy + 2 * (buy - *stop));
        t2 = strategy::px(buy + 3 * (buy - *stop));
    }
    if(!t2 || *t2 == 0.0 || *t2 < *t1) t2 = t1;
    J out = row.is_object() ? row : J::object();
    out["Buy_Start"] = buy;
    out["Add_Price"] = buy;
    out["Stop_Exit"] = *stop;
    out["Sell_Target_1"] = *t1;
    out["Sell_Target_2"] = *t2;
    out["Reward_Risk"] = buy > *stop ? J(py_round((*t1 - buy) / (buy - *stop), 2)) : J();
    out["Entry_Style"] = "Full size";
    out["Intraday_Last"] = last;
    return out;
}

// personal_quota_forced_time_stop_min (0 = off): '' or why a forced position is sold to free its slot
inline std::string time_stop_reason(const J &s, Opt held_min, Opt avg_cost, Opt buy, Opt stop, Opt high) {
    long long limit = setting_int(s, "personal_quota_forced_time_stop_min", 0);
    if(limit <= 0 || !held_min || *held_min < double(limit) || !avg_cost || *avg_cost == 0.0) return "";
    double r = (buy && *buy != 0.0 && stop && *buy > *stop) ? *buy - *stop : 0.03 * ((buy && *buy != 0.0) ? *buy : *avg_cost);
    double goal = *avg_cost + r;
    if(high && *high >= goal - 1e-9) return "";
    return std::string(TIME_STOP) + ": held " + fmt("%.0f", *held_min) + " min, high " +
           (high ? fmt("%.4g", *high) : std::string("nan")) + " never reached +1R " + fmt("%.4g", goal) +
           " (personal_quota_forced_time_stop_min " + std::to_string(limit) + ")";
}

// ---- the scorecard (journal.py)

inline J stats(const std::vector<const J *> &trips) {
    std::vector<const J *> closed;
    for(const J *t : trips) if(eq(*t, "result", "Win") || eq(*t, "result", "Loss")) closed.push_back(t);
    long long n = (long long)closed.size(), wins = 0;
    std::vector<double> nets;
    for(const J *t : closed) {
        if(eq(*t, "result", "Win")) wins++;
        const J &v = get(*t, "net");
        nets.push_back(py_truthy(v) ? fnum(v, "net") : 0.0);
    }
    double net = py_round(nets.empty() ? 0.0 : py_sum(nets), 2);
    return J{{"n", n}, {"open", (long long)trips.size() - n}, {"wins", wins},
             {"win_pct", n ? J(py_round(100.0 * double(wins) / double(n), 1)) : J()}, {"pnl", net},
             {"expectancy", n ? J(py_round(net / double(n), 2)) : J()}};
}

inline J scorecard(const J &trips) {
    J out = J::object();
    for(const char *ses : {"pre", "regular", "post", "all"}) {
        std::vector<const J *> mine, forced, organic;
        for(const auto &t : trips)
            if(std::string(ses) == "all" || eq(t, "session", ses)) mine.push_back(&t);
        for(const J *t : mine) (py_truthy(get(*t, "forced")) ? forced : organic).push_back(t);
        out[ses] = J{{"forced", stats(forced)}, {"organic", stats(organic)}, {"all", stats(mine)}};
    }
    return out;
}

inline std::string scorecard_text(const J &card) {
    auto one = [](const J &x) {
        return "n " + py_str(x.at("n")) + ", win " + (x.at("win_pct").is_null() ? std::string("-") : py_str(x.at("win_pct"))) +
               "%, P&L $" + fmt_commas(fnum(x.at("pnl"), "pnl"), 2) + ", exp " +
               (x.at("expectancy").is_null() ? std::string("-") : "$" + fmt_commas(fnum(x.at("expectancy"), "exp"), 2));
    };
    std::string out;
    for(const char *ses : {"pre", "regular", "post"}) {
        const J &c = card.at(ses);
        if(!(py_truthy(c.at("all").at("n")) || py_truthy(c.at("all").at("open")))) continue;
        if(!out.empty()) out += "; ";
        out += std::string(ses) + " forced: " + one(c.at("forced")) + " | organic: " + one(c.at("organic"));
    }
    return out;
}

}  // namespace personal_quota
}  // namespace otr

#endif
