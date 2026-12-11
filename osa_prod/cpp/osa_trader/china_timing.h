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

// china_timing.h: the China small cap timing core (VIRTUAL money only: its own dev core; live and paper never run
// it). Longs: quick scalps (3 of 4 grid timeframes bullish and the last price at or over the VWAP), fixed dollars
// capped by the halt risk, T1 all out, a 3 % hard stop, a time stop and the first reversal out. Shorts: the
// first_spike_short. Plus the China small cap test (toxicity.china_small_cap), the row enrichment and the first
// spike (tox_flags.enrich / first_spike) it needs.
//
// The C++ production version of python/osa_sip/osa_sip/broker/china_timing.py and those parts of toxicity.py /
// tox_flags.py (the Python files stay the development versions and the reference; tests:
// python/osa_sip/tests/test_trader_china_timing_cpp.py). Bars are naive US Eastern Frames (pandas_lite.h); the facts
// (osa_news Facts) and the mtf grid come in as inputs.
// NOTICE: rules based automation from public market data, not financial advice.

#ifndef OSA_TRADER_CHINA_TIMING_H
#define OSA_TRADER_CHINA_TIMING_H

#include <regex>
#include <set>

#include "entry_discipline.h"
#include "flatten_price.h"
#include "human.h"
#include "news_gate.h"
#include "pandas_lite.h"
#include "pyjson.h"
#include "strategy.h"
#include "tox_flags_base.h"
#include "toxicity.h"
#include "trader_py.h"

namespace otr {



namespace china_timing {

inline const char *CHINA = "china_timing";
inline const int SESSION_END_LEAD_MIN = 5;
inline const std::set<std::string> &REVERSAL_PATTERNS() {
    static const std::set<std::string> s{
        "bear_engulfing", "dark_cloud_cover", "tweezer_top", "bear_kicker", "bear_counterattack", "evening_star",
        "evening_doji_star", "bear_abandoned_baby", "three_black_crows", "three_inside_down", "three_outside_down",
        "abcd_bear_reversal", "top_reversal", "vwap_rejection", "green_to_red", "resistance_reject", "ema9_loss"};
    return s;
}

inline double f0(const J &s, const char *k, double dflt) { J v = attr_or(s, k, J(dflt)); return py_truthy(v) ? fnum(v, k) : 0.0; }
inline double fa(const J &s, const char *k) { return fnum(attr(s, k), k); }
inline double fa0(const J &s, const char *k) { const J &v = attr(s, k); return py_truthy(v) ? fnum(v, k) : 0.0; }

// ---- sizing

inline double effective_dollars(const J &s) {
    double size = std::max(0.0, f0(s, "china_timing_position_dollars", 1000.0));
    double cap = std::fabs(f0(s, "china_timing_daily_loss_cap", 100.0));
    double gap = f0(s, "china_timing_gap_pct", 90.0) / 100;
    if(cap > 0 && gap > 0) { double c = cap / gap; if(c < size) size = c; }
    return py_round(size, 2);
}

inline std::string sizing_note(const J &s) {
    double want = fa(s, "china_timing_position_dollars"), cap = std::fabs(fa(s, "china_timing_daily_loss_cap"));
    double gap = fa(s, "china_timing_gap_pct"), eff = effective_dollars(s);
    if(eff < want)
        return "$" + fmt_commas(eff, 2) + " (halt risk: a " + fmt_g(gap) + "% gap on $" + fmt_commas(want, 0) + " would lose $" +
               fmt_commas(want * gap / 100, 0) + ", over the $" + fmt_commas(cap, 0) + " daily cap; $" + fmt_commas(cap, 0) + " / " +
               fmt_g(gap / 100) + " = $" + fmt_commas(eff, 2) + ")";
    return "$" + fmt_commas(eff, 2) + " (a " + fmt_g(gap) + "% gap loses $" + fmt_commas(eff * gap / 100, 2) + ", within the $" +
           fmt_commas(cap, 0) + " daily cap)";
}

inline double daily_cap(const J &s) {
    double cap = std::fabs(fa0(s, "china_timing_daily_loss_cap")), md = std::fabs(fa0(s, "max_daily_loss"));
    if(!(cap != 0.0 || md != 0.0)) return 0.0;
    std::vector<double> xs;
    for(double x : {cap, md}) if(x > 0) xs.push_back(x);
    if(xs.empty()) throw RuleError("ValueError: min() arg is an empty sequence");
    return *std::min_element(xs.begin(), xs.end());
}

// ---- the universe

inline std::pair<std::string, J> china_of(const J &row, const J &fx) {
    J full = tox_flags::enrich(row, fx, J::object());
    return {toxicity::china_small_cap(full), full};
}

// ---- the entry gate

// The day's VWAP of the 1 minute bars (the last bar's day), none without volume
inline Opt vwap(const Frame &m1) {
    if(m1.empty()) return Opt();
    std::string day = m1.date(m1.size() - 1);
    Col v, tv;
    for(size_t i = 0; i < m1.size(); i++) {
        if(m1.date(i) != day) continue;
        double vol = m1.v[i];
        v.push_back(vol == vol ? vol : 0.0);
        double tp = (m1.h[i] + m1.l[i] + m1.c[i]) / 3;
        double p = tp * vol;
        tv.push_back(p == p ? p : 0.0);
    }
    double vs = np_sum(v);
    if(vs <= 0) return Opt();
    return np_sum(tv) / vs;
}

inline Opt aligned(const J &m) {
    if(!py_truthy(m) || py_truthy(get(m, "na"))) return Opt();
    int n = 0;
    for(const char *tf : {"1m", "5m", "15m", "4h"}) {
        const J &x = get(m, tf);
        if(py_truthy(x) && eq(x, "l", "bull")) n++;
    }
    return double(n);
}

inline std::string entry_reason(const J &m, Opt last, Opt vw, const J &s) {
    J nj = attr(s, "china_timing_min_aligned");
    long long need = py_truthy(nj) ? (long long)fnum(nj, "need") : 0;
    Opt n = aligned(m);
    if(need && (!n || *n < double(need)))
        return "china_timing: " + (n ? std::to_string((long long)*n) : std::string("no grid,")) + " of 4 timeframes aligned (< " +
               std::to_string(need) + ")";
    if(!last) return "china_timing: no last price";
    if(vw && *last < *vw) return "china_timing: last " + fmt("%.4g", *last) + " under the VWAP " + fmt("%.4g", *vw);
    return "";
}

// '' when a new long can still be sold by its time stop before its session's end
inline std::string session_room(const std::string &now, const std::string &phase, const J &s, const J &session_ends) {
    if(phase.empty() || !session_ends.contains(phase)) return "china_timing: outside the sessions";
    std::string e = py_str(session_ends.at(phase));
    size_t c = e.find(':');
    int hh = std::stoi(e.substr(0, c)), mm = std::stoi(e.substr(c + 1));
    long long nus;
    human::from_iso(now, nus, false);
    long long day = news_gate::floordiv(nus, 86400000000LL);
    double end = double(day) * 86400.0 + hh * 3600 + mm * 60;
    double room_min = fa0(s, "china_timing_max_hold_min") + SESSION_END_LEAD_MIN;
    double room_us = std::nearbyint(room_min * 60e6);         // timedelta(minutes=x): microseconds, half to even
    if(double(nus) >= end * 1e6 - room_us)
        return "china_timing: the " + phase + " session ends at " + e + ": no new entry within " + fmt_g(room_us / 1e6 / 60) +
               " min of it (session only, never carried)";
    return "";
}

inline J levels(double last, const J &s) {
    double buy = strategy::px(last * (1 + fa0(s, "china_timing_entry_pad_pct") / 100));
    double stop_pct = fa(s, "china_timing_max_loss_pct") + fa0(s, "china_timing_disaster_extra_pct");
    double stop = strategy::px(buy * (1 - stop_pct / 100));
    double target = strategy::px(buy * (1 + fa(s, "china_timing_target_pct") / 100));
    return J{{"Buy_Start", buy}, {"Add_Price", buy}, {"Stop_Exit", stop}, {"Sell_Target_1", target}, {"Sell_Target_2", target},
             {"Reward_Risk", buy > stop ? J(py_round((target - buy) / (buy - stop), 2)) : J()}};
}

inline J row(const J &base, const std::string &ticker, double last, const J &s, const std::string &day, const J &phase, const J &info) {
    J out = py_truthy(base) ? base : J::object();
    J lv = levels(last, s);
    for(auto it = lv.begin(); it != lv.end(); ++it) out[it.key()] = it.value();
    const J &rp = get(base, "Reference_Price"), &cl = get(base, "Close");
    J add = J{{"Ticker", ticker}, {"Model", CHINA}, {"Session_Day", day}, {"Session_Phase", phase}, {"Day_Trade_Score", 100.0},
              {"Session_Score", 100.0}, {"Direction", "Bullish"}, {"Intraday_Trend", "Bullish"}, {"Entry_Style", "Full size"},
              {"Entry_State", "China timing: " + py_str(get(info, "aligned")) + "/4 aligned"}, {"Peak_Broken", false},
              {"Higher_Low", true}, {"Intraday_Last", last}, {"Reference_Price", py_truthy(rp) ? rp : J(last)},
              {"Close", py_truthy(cl) ? cl : J(last)}, {"China_Info", info}};
    for(auto it = add.begin(); it != add.end(); ++it) out[it.key()] = it.value();
    return out;
}

// ---- the exits

inline std::string mental_stop(Opt avg_cost, Opt last, const J &s) {
    if(!last || *last == 0.0 || !avg_cost || *avg_cost == 0.0) return "";
    double pct = fa(s, "china_timing_max_loss_pct");
    double floor = *avg_cost * (1 - pct / 100);
    if(*last <= floor)
        return "china_timing hard stop: last " + fmt("%.4g", *last) + " at or under " + fmt("%.4g", floor) + " (" + fmt_g(pct) +
               "% under the cost " + fmt("%.4g", *avg_cost) + ")";
    return "";
}

inline std::string hhmm(double secs) {
    long long s = (long long)std::floor(secs);
    long long sod = s - news_gate::floordiv(s, 86400) * 86400;
    char b[32];
    std::snprintf(b, sizeof b, "%02lld:%02lld", sod / 3600, sod / 60 % 60);
    return b;
}

// '' or the first confirmed reversal after the fill (a 1 minute bearish reversal pattern, or a closed 1 minute bar back
// under the day's VWAP)
inline std::string reversal(const Frame &m1, const std::string &since, const J &items) {
    double start = std::floor(entry_discipline::naive_et(since) / 60.0) * 60.0;
    if(py_truthy(items))
        for(const auto &i : items) {
            if(!eq(i, "tf", "1m") || !eq(i, "direction", "short")) continue;
            const J &nm = get(i, "name");
            if(!nm.is_string() || !REVERSAL_PATTERNS().count(nm.get<std::string>())) continue;
            double t;
            try { t = entry_discipline::naive_et(py_str(get(i, "time"))); } catch(...) { continue; }
            if(t >= start) return "china_timing reversal: " + nm.get<std::string>() + "@1m " + hhmm(t);
        }
    if(!m1.empty()) {
        Opt vw = vwap(m1);
        long long last = -1;
        for(size_t k = 0; k < m1.size(); k++) if(iso_secs(m1.t[k]) >= start) last = (long long)k;
        if(vw && last >= 0 && m1.c[(size_t)last] < *vw)
            return "china_timing reversal: 1m close " + fmt("%.4g", m1.c[(size_t)last]) + " back under the VWAP " + fmt("%.4g", *vw) +
                   " (" + hhmm(iso_secs(m1.t[(size_t)last])) + ")";
    }
    return "";
}

// (now - fromisoformat(fill_time)) in minutes; none when it is no time or carries a zone (naive - aware: TypeError)
inline Opt held_minutes(const J &fill_time, const std::string &now) {
    std::string t = py_str(fill_time);
    static const std::regex tz(R"((Z|[+-]\d{2}(:?\d{2}(:?\d{2})?)?)$)");
    long long fu, nu;
    if(!human::from_iso(t, fu, false)) return Opt();
    if(t.size() > 10 && std::regex_search(t.substr(10), tz)) return Opt();
    human::from_iso(now, nu, false);
    return double(nu - fu) / 1e6 / 60;
}

// ---- the first spike

// UTC seconds of a pd.Timestamp text (naive = UTC)
inline double utc_of(const std::string &text) {
    double et = entry_discipline::naive_et(text);           // aware texts come back in US Eastern
    static const std::regex tz(R"((Z|[+-]\d{2}:?\d{2})\s*$)");
    if(std::regex_search(text, tz)) return flatten_price::et_to_utc(et);
    return et;
}

// A headline of the ticker in the news database within hours (a halt is not news)
inline bool fresh_headline(const std::string &news_root, const std::string &ticker, const std::string &now, double hours = 24.0) {
    try {
        std::string t = pyjson::py_upper(ticker), name;
        for(char c : t) name += ((c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9') || c == '.' || c == '-' || c == '^') ? c : '_';
        J doc = pyjson::read_json((news_gate::news_tree(news_root, "by_symbol") / (name + ".json")).string());
        static const std::regex tz(R"((Z|[+-]\d{2}:?\d{2})\s*$)");
        double now_utc = std::regex_search(now, tz) ? flatten_price::et_to_utc(entry_discipline::naive_et(now))
                                                    : flatten_price::et_to_utc(entry_discipline::naive_et(now));
        const J &items = get(doc, "items");
        if(!py_truthy(items)) return false;
        for(const auto &i : items) {
            if(!i.is_object() || eq(i, "kind", "halt")) continue;
            double ts;
            try { ts = utc_of(py_str(get(i, "time"))); } catch(...) { continue; }
            if(now_utc - hours * 3600 <= ts && ts <= now_utc + 300) return true;
        }
    } catch(...) {
        return false;
    }
    return false;
}

inline long long spike(const Frame &m1, const J &prev_close = J(), const J &adv = J()) {
    if(m1.empty()) return -1;
    std::string day = m1.date(m1.size() - 1);
    size_t first = 0;
    while(first < m1.size() && m1.date(first) != day) first++;
    // the day's rows (index order: they are the last block when the frame is sorted)
    Frame d;
    std::vector<size_t> idx;
    for(size_t i = 0; i < m1.size(); i++) if(m1.date(i) == day) { d.push(m1.t[i], m1.o[i], m1.h[i], m1.l[i], m1.c[i], m1.v[i]); idx.push_back(i); }
    long long k = tox_flags::first_spike(d, prev_close, adv);
    return k < 0 ? -1 : (long long)idx[(size_t)k];
}

inline std::string spike_kind(bool fresh, const J &tox, const J &s) {
    if(!fresh) return "no catalyst (no headline in 24 h)";
    try {
        if(!tox.is_null()) {
            double t = fnum(tox, "toxicity"), th = fnum(attr(s, "toxicity_threshold"), "toxicity_threshold");
            if(t >= th) return "toxic (" + fmt_g(t) + " >= " + fmt_g(th) + ")";
        }
    } catch(const std::exception &) {
    }
    return "";
}

// str(pd.Timestamp): 'YYYY-MM-DD HH:MM:SS'
inline std::string ts_str(double secs) {
    std::string s = secs_iso(secs);
    if(s.size() > 10 && s[10] == 'T') s[10] = ' ';
    return s;
}

inline J short_row(const std::string &ticker, const Frame &m1, const std::string &at, const std::string &now, const J &s,
                   const std::string &why, const J &info) {
    double t = entry_discipline::naive_et(at);
    double n = entry_discipline::naive_et(now);
    double window = fa0(s, "china_timing_short_window_min");
    if(n - t > window * 60) return J();
    long long last_i = -1;
    bool got = false;
    double high = std::numeric_limits<double>::quiet_NaN();
    for(size_t k = 0; k < m1.size(); k++) {
        if(iso_secs(m1.t[k]) < t) continue;
        last_i = (long long)k;
        if(m1.h[k] == m1.h[k]) { high = got ? std::max(high, m1.h[k]) : m1.h[k]; got = true; }   // max() skips NaN
    }
    if(last_i < 0) return J();
    double last = m1.c[(size_t)last_i];
    if(last >= high) return J();
    double entry = strategy::px(last);
    double stop = strategy::px(high * (1 + fa(s, "china_timing_short_stop_pct") / 100));
    double target = strategy::px(entry * (1 - fa(s, "china_timing_short_target_pct") / 100));
    double dollars = fa0(s, "china_timing_short_dollars");
    if(dollars == 0.0) dollars = effective_dollars(s);
    return J{{"Ticker", ticker}, {"Short_Entry", entry}, {"Stop_Cover", stop}, {"Cover_Target_1", target}, {"Short_Score", 100.0},
             {"Position_Dollars", dollars}, {"Model", CHINA}, {"Spike_At", ts_str(t)}, {"Spike_Why", why}, {"China_Info", info},
             {"Close", last}};
}

// ---- the graduation report

inline J graduation(const J &trips, long long min_trades = 100, double min_win_pct = 90.0, double extra_slippage_pct = 0.0) {
    std::vector<double> nets;
    long long total = 0;
    for(const auto &t : trips) {
        total++;
        if(!(eq(t, "result", "Win") || eq(t, "result", "Loss"))) continue;
        const J &nv = get(t, "net"), &cv = get(t, "cost");
        double net = py_truthy(nv) ? fnum(nv, "net") : 0.0, cost = py_truthy(cv) ? fnum(cv, "cost") : 0.0;
        nets.push_back(net - 2 * cost * extra_slippage_pct / 100);
    }
    long long n = (long long)nets.size(), wins = 0;
    std::vector<double> w, l;
    for(double x : nets) { if(x > 0) { wins++; w.push_back(x); } else l.push_back(x); }
    J win_pct = n ? J(py_round(100.0 * double(wins) / double(n), 1)) : J();
    double sum_all = nets.empty() ? 0.0 : py_sum(nets);
    J exp = n ? J(py_round(sum_all / double(n), 2)) : J();
    J avg_w = wins ? J(py_round((w.empty() ? 0.0 : py_sum(w)) / double(wins), 2)) : J();
    J avg_l = (n - wins) ? J(py_round((l.empty() ? 0.0 : py_sum(l)) / double(n - wins), 2)) : J();
    J checks = J{{"trades", n >= min_trades}, {"win_rate", !win_pct.is_null() && win_pct.get<double>() >= min_win_pct},
                 {"expectancy", !exp.is_null() && exp.get<double>() > 0}};
    bool all = checks["trades"].get<bool>() && checks["win_rate"].get<bool>() && checks["expectancy"].get<bool>();
    return J{{"core", CHINA}, {"entry_type", CHINA}, {"trades", n}, {"open", total - n}, {"wins", wins}, {"win_pct", win_pct},
             {"expectancy", exp}, {"avg_win", avg_w}, {"avg_loss", avg_l}, {"net", py_round(sum_all, 2)},
             {"extra_slippage_pct", extra_slippage_pct},
             {"bar", J{{"min_trades", min_trades}, {"min_win_pct", min_win_pct}, {"expectancy", "> 0"}}}, {"checks", checks},
             {"graduated", all ? "yes" : "no"}};
}

inline std::string graduation_text(const J &g) {
    return "china_timing graduation: n " + py_str(g.at("trades")) + " (>= " + py_str(g.at("bar").at("min_trades")) + "), win " +
           (g.at("win_pct").is_null() ? std::string("-") : py_str(g.at("win_pct"))) + "% (>= " +
           fmt_g(fnum(g.at("bar").at("min_win_pct"), "w")) + "%), expectancy " +
           (g.at("expectancy").is_null() ? std::string("-") : "$" + fmt_commas(fnum(g.at("expectancy"), "e"), 2)) +
           " after slippage (> 0): graduated: " + py_str(g.at("graduated"));
}

}  // namespace china_timing
}  // namespace otr

#endif
