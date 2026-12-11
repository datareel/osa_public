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

// news_slots.h: news slots (extra positions for a confirmed news pick or a volume surge the full book would refuse),
// the NYSE trading day rules they count with, and the halt notice test.
//
// The C++ production versions of the pure parts of python/osa_sip/osa_sip/broker/news_slots.py, of
// osa_hold/market_days.py (holidays, is_trading_day) and of catalysts.is_halt_notice (the Python files stay the
// development versions and the reference; tests: python/osa_sip/tests/test_trader_news_slots_cpp.py). The bar fetch
// (Alpaca SIP, Yahoo fallback) and its day cache are the trader's I/O, not here. Bar times may carry a zone; they are
// compared as US Eastern wall times (entry_discipline::naive_et).

#ifndef OSA_TRADER_NEWS_SLOTS_H
#define OSA_TRADER_NEWS_SLOTS_H

#include <cstdlib>
#include <map>
#include <regex>
#include <set>

#include "entry_discipline.h"
#include "pandas_lite.h"
#include "strategy.h"

namespace otr {
namespace market_days {

inline long long easter(int y) {
    int a = y % 19, b = y / 100, c = y % 100, d = b / 4, e = b % 4, f = (b + 8) / 25, g = (b - f + 1) / 3;
    int h = (19 * a + b - d - g + 15) % 30, i = c / 4, k = c % 4, lv = (32 + 2 * e + 2 * i - h - k) % 7;
    int m = (a + 11 * h + 22 * lv) / 451, month = (h + lv - 7 * m + 114) / 31, day = (h + lv - 7 * m + 114) % 31 + 1;
    return days_from_civil(y, month, day);
}
inline long long nth_weekday(int y, int month, int wd, int n) {
    long long first = days_from_civil(y, month, 1);
    return first + ((wd - weekday_of(first)) % 7 + 7) % 7 + 7LL * (n - 1);
}
inline long long last_weekday(int y, int month, int wd) {
    long long last = days_from_civil(y + (month == 12), month % 12 + 1, 1) - 1;
    return last - ((weekday_of(last) - wd) % 7 + 7) % 7;
}
inline long long observed(long long d) {
    int w = weekday_of(d);
    return w == 5 ? d - 1 : w == 6 ? d + 1 : d;
}
inline std::set<long long> holidays(int y) {
    std::set<long long> s;
    long long ny = days_from_civil(y, 1, 1);
    if(weekday_of(ny) != 5) s.insert(observed(ny));
    s.insert(nth_weekday(y, 1, 0, 3));
    s.insert(nth_weekday(y, 2, 0, 3));
    s.insert(easter(y) - 2);
    s.insert(last_weekday(y, 5, 0));
    if(y >= 2022) s.insert(observed(days_from_civil(y, 6, 19)));
    s.insert(observed(days_from_civil(y, 7, 4)));
    s.insert(nth_weekday(y, 9, 0, 1));
    s.insert(nth_weekday(y, 11, 3, 4));
    s.insert(observed(days_from_civil(y, 12, 25)));
    const char *extra = std::getenv("OSA_MARKET_CLOSED");
    if(extra) {
        std::stringstream ss(extra);
        std::string item;
        static const std::regex re(R"(^\d{4}-\d{2}-\d{2}$)");
        while(std::getline(ss, item, ',')) {
            item = strip(item);
            if(!std::regex_match(item, re)) continue;
            int yy = std::stoi(item.substr(0, 4)), mm = std::stoi(item.substr(5, 2)), dd = std::stoi(item.substr(8, 2));
            if(yy == y && mm >= 1 && mm <= 12 && dd >= 1 && dd <= 31) s.insert(days_from_civil(yy, mm, dd));
        }
    }
    return s;
}
inline bool is_trading_day(long long d) {
    int y, m, dd;
    civil_from_days(d, y, m, dd);
    return weekday_of(d) < 5 && !holidays(y).count(d);
}

}  // namespace market_days

namespace news_slots {

inline double sf(const J &s, const char *k) { return fnum(attr(s, k), k); }

// catalysts.is_halt_notice(title): a headline that only reports a trading halt or resumption
inline bool is_halt_notice(const J &title) {
    static const std::regex re(
        R"(trading (?:halt|pause)|\b(?:trading|shares|stock) (?:was |were |is |are )?halted\b|circuit[- ]breaker|volatility (?:pause|halt)|\bLULD\b|\bLUDP\b|\bresum(?:e|es|ed|ing)\b[^.;]{0,20}\btrad(?:e|es|ed|ing)\b|resumption of trading)",
        std::regex::icase);
    std::string t = py_truthy(title) ? py_str(title) : "";
    return std::regex_search(t, re);
}

// The up rating that confirms the pick ('' when none)
inline std::string news_confirmed(const J &row) {
    for(const char *k : {"News_Hot_Rating", "News_Rating"}) {
        if(std::string(k) == "News_Hot_Rating" && is_halt_notice(get(row, "News_Hot_Title"))) continue;
        std::string r = strip(strategy::text_or_empty(get(row, k)));
        if(r == "explode" || r == "up_lot" || r == "up_little") return std::string(k) + " " + r;
    }
    return "";
}

struct Bar { double et; double v; };

// news_slots.FLOOR_SHARES: the volume test's base volume floor (the trader sets it from news_slot_floor_shares)
inline double &FLOOR_SHARES() { static double f = 2000.0; return f; }

// (ratio, current volume, baseline): the last window_min minutes against the same minutes of the last `days`
// trading days before today (missing bars count 0; the baseline floored at 2,000 shares)
inline std::tuple<double, double, double> volume_ratio(const std::vector<Bar> &bars, double now_et, long long window_min = 5,
                                                       long long days = 20) {
    double start = now_et - window_min * 60.0;
    std::vector<double> curv;
    for(auto &b : bars) if(start <= b.et && b.et < now_et) curv.push_back(b.v);
    double cur = curv.empty() ? 0.0 : py_sum(curv);
    auto sod = [](double s) { return s - std::floor(s / 86400.0) * 86400.0; };
    auto day_of = [](double s) { return (long long)std::floor(s / 86400.0); };
    double t0 = sod(start), t1 = sod(now_et);
    long long today = day_of(now_et);
    std::map<long long, double> per_day;
    for(auto &b : bars) {
        long long d = day_of(b.et);
        if(d >= today || !market_days::is_trading_day(d)) continue;
        double t = sod(b.et);
        bool in = t0 <= t1 ? (t0 <= t && t < t1) : (t >= t0 || t < t1);
        if(in) per_day[d] += b.v;              // dict.get(d, 0.0) + v, in bar order
    }
    long long first = today;
    for(auto &b : bars) first = std::min(first, day_of(b.et));
    std::vector<long long> trading;
    for(long long d = today - 1; d >= first && (long long)trading.size() < days; d--)
        if(market_days::is_trading_day(d)) trading.push_back(d);
    double base = 0.0;
    if(!trading.empty()) {
        std::vector<double> vs;
        for(long long d : trading) { auto it = per_day.find(d); vs.push_back(it == per_day.end() ? 0.0 : it->second); }
        base = py_sum(vs) / double(trading.size());
    }
    return {cur / py_max(base, FLOOR_SHARES()), cur, base};
}

inline Opt float_of(const J &row) {
    for(const char *k : {"Float_Shares", "Shares_Float", "Float"}) {
        const J &v = get(row, k);
        double f;
        if(v.is_number() || v.is_boolean()) f = reg::to_float(v, k);
        else if(v.is_string()) { if(!reg::py_float_str(v.get<std::string>(), f)) continue; }
        else continue;
        if(f > 0) return f;
    }
    return Opt();
}

// Why the pick can't take a slot whatever its volume ('' when the volume decides)
inline std::string precheck(const J &row, Opt price, const J &s) {
    if(!price) return "no price";
    if(!news_confirmed(row).empty()) {
        double mx = sf(s, "news_slot_max_price");
        if(*price >= mx) return "price " + float_str(*price) + " not under " + fmt_g(mx);
        return "";
    }
    Opt flt = float_of(row);
    double smx = sf(s, "news_slot_surge_max_price");
    if(*price >= smx) return "no up news, and price " + float_str(*price) + " not under " + fmt_g(smx) + " for a surge";
    double smf = sf(s, "news_slot_surge_max_float");
    if(!flt || *flt >= smf) return "no up news, and float " + opt_str(flt) + " not under " + fmt_g(smf) + " for a surge";
    return "";
}

// (True, info) when the pick may take a slot, else (False, why not)
inline std::pair<bool, J> qualifies(const J &row, Opt price, const J &s, const std::vector<Bar> &bars, double now_et,
                                    const std::string &source = "") {
    std::string why = precheck(row, price, s);
    std::string news = news_confirmed(row);
    J bigj = attr_or(s, "news_slot_large_min_dollars", J(0));
    double big = py_truthy(bigj) ? fnum(bigj, "news_slot_large_min_dollars") : 0.0;
    if(!why.empty() && !(!news.empty() && big > 0 && price && *price >= sf(s, "news_slot_max_price"))) return {false, why};
    auto vr = volume_ratio(bars, now_et, (long long)sf(s, "news_slot_window_min"));
    double ratio = std::get<0>(vr), cur = std::get<1>(vr), base = std::get<2>(vr);
    // news_slot_large_min_dollars (SIP review 12/07 rank 16): a news play over the price cap takes a slot when its
    // usual dollar volume in the window is at least this much (a liquid large cap: ABT, ARGX, RBLX)
    if(!why.empty() && base * *price < big)
        return {false, why + ", and its usual window dollar volume " + fmt("%.0f", base * *price) + " is under " + fmt("%.0f", big)};
    J need = attr(s, "news_slot_min_volume_ratio");
    Opt flt = float_of(row);
    if(!news.empty() && flt && *flt >= sf(s, "news_slot_low_float")) {
        if(need.is_number_integer()) need = need.get<long long>() * 2;
        else need = fnum(need, "need") * 2;
    }
    J info = {{"slot", news.empty() ? "surge" : "news"}, {"news", news}, {"ratio", py_round(ratio, 2)}, {"volume", cur},
              {"baseline", py_round_int(base)}, {"need", need}, {"float", opt_json(flt)}, {"source", source}};
    if(ratio < fnum(need, "need"))
        return {false, "volume " + fmt("%.1f", ratio) + "x the usual, under " + fmt_g(fnum(need, "need")) + "x (" + source + ")"};
    return {true, info};
}

// bars as [[time, volume], ...] (an aware or naive ISO time)
inline std::vector<Bar> bars_from_json(const J &rows) {
    std::vector<Bar> out;
    if(!rows.is_array()) return out;
    for(const auto &r : rows) out.push_back({entry_discipline::naive_et(py_str(r[0])), reg::to_float(r[1], "v")});
    return out;
}

}  // namespace news_slots
}  // namespace otr

#endif
