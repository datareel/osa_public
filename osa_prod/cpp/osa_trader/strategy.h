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

// strategy.h: trend reads -> how to buy (entry mode) and how to sell (exit mode). Pure functions, no I/O.
//
// The C++ production version of python/osa_sip/osa_sip/broker/strategy.py (the Python file stays the development
// version and the reference; tests: python/osa_sip/tests/test_trader_rules_cpp.py). Inputs are a day trade row
// (sip_daytrade_top10.csv as pandas reads it, passed as a JSON object) refreshed with the latest 5 minute bars.
//
// Entry modes: bottom (buy nothing while it falls; full size at the add price once the trend cycle bottoms),
// scale_in (thirds at Buy_Start, Add_Price and a flush level halfway to the stop), full (one buy at Buy_Start).
// Exit modes: split (half at Target 1, half at Target 2), target1 (all at Target 1).

#ifndef OSA_TRADER_STRATEGY_H
#define OSA_TRADER_STRATEGY_H

#include <regex>

#include "trader_py.h"

namespace otr {
namespace strategy {

inline const char *BOTTOM = "bottom", *SCALE_IN = "scale_in", *FULL = "full";
inline const char *SPLIT = "split", *TARGET1 = "target1";

// An order price at the broker's tick: 4 decimals under $1, 2 from $1 up
inline double px(double price) { return std::fabs(price) < 1 ? py_round(price, 4) : py_round(price, 2); }
inline Opt px(const Opt &price) { return price ? Opt(px(*price)) : Opt(); }

// The price step at this price: $0.0001 under $1, $0.01 from $1 up
inline double tick(const Opt &price) { return price && std::fabs(*price) < 1 ? 0.0001 : 0.01; }

// The last 5 minute bar's low is above the lowest low of the two bars before it
inline bool higher_low(const std::vector<double> &lows) {
    size_t n = lows.size();
    if(n < 3) return false;
    return lows[n - 1] > py_min(lows[n - 3], lows[n - 2]);
}

// 'strong' (likely to continue), 'bottoming' or 'none'
inline std::string downtrend(const J &row) {
    if(eq(row, "Selloff_Type", "Bounce likely") || (eq(row, "Selloff_Type", "Holding") && truthy(get(row, "Higher_Low"))))
        return "bottoming";
    if(eq(row, "Selloff_Type", "Exhausted") || eq(row, "Intraday_Trend", "Bearish") || eq(row, "Entry_Style", "Hold off"))
        return "strong";
    return "none";
}

inline std::string entry_mode(const J &row) {
    std::string trend = downtrend(row);
    if(trend == "strong") return BOTTOM;
    if(trend == "bottoming") return SCALE_IN;
    return eq(row, "Entry_Style", "Full size") ? FULL : SCALE_IN;
}

// For the bottom entry mode: price is at or under the add price, above the stop, and turning up
inline bool bottom_confirmed(const J &row) {
    Opt last = num(get(row, "Intraday_Last")), add = num(get(row, "Add_Price")), stop = num(get(row, "Stop_Exit"));
    if(!last || !add || !stop) return false;
    return *stop < *last && *last <= *add && downtrend(row) == "bottoming";
}

// Split when more upside is predicted, else everything at Target 1
inline std::string exit_mode(const J &row, double min_reward_risk = 1.5) {
    Opt rr = num(get(row, "Reward_Risk"));
    bool upside = eq(row, "Direction", "Bullish") && !eq(row, "Intraday_Trend", "Bearish") &&
                  !truthy(get(row, "Peak_Broken")) && !eq(row, "Selloff_Type", "Exhausted") && rr &&
                  *rr >= min_reward_risk;
    return upside ? SPLIT : TARGET1;
}

// A split trade loses its Target 2 once the peak is broken or the sell-off looks exhausted
inline bool weakened(const J &row) { return truthy(get(row, "Peak_Broken")) || eq(row, "Selloff_Type", "Exhausted"); }

// The buy limit prices of an entry mode (one per chunk)
inline std::vector<double> buy_levels(const J &row, const std::string &mode) {
    Opt buy1 = num(get(row, "Buy_Start")), add = num(get(row, "Add_Price")), stop = num(get(row, "Stop_Exit"));
    if(!buy1 || !add || !stop) return {};
    if(mode == FULL) return {px(*buy1)};
    if(mode == BOTTOM) return {px(*add)};
    double flush = *add - 0.5 * (*add - *stop);
    return {px(*buy1), px(*add), px(flush)};
}

// '7:05 AM–8:10 AM' -> (425, 490) minutes of the day, else none (not exactly two clock times)
inline bool parse_window(const std::string &text, double &a, double &b) {
    static const std::regex clock(R"((\d{1,2}):(\d{2})\s*([AP]M))");
    std::vector<double> mins;
    for(auto it = std::sregex_iterator(text.begin(), text.end(), clock); it != std::sregex_iterator(); ++it) {
        int h = std::stoi((*it)[1].str()), m = std::stoi((*it)[2].str());
        mins.push_back(double((h % 12 + ((*it)[3].str() == "PM" ? 12 : 0)) * 60 + m));
    }
    if(mins.size() != 2) return false;
    a = mins[0];
    b = mins[1];
    return true;
}
// str(text or '') of a row value
inline std::string text_or_empty(const J &v) { return py_truthy(v) ? py_str(v) : std::string(); }

// '' when a pre-market / after-hours pick may be bought at this minute of the day, else why not
inline std::string ext_window_reason(const J &row, const std::string &phase, double minute, const J &settings) {
    std::string prefix = phase == "pre" ? "PM" : "AH";
    Opt d = num(get(row, prefix + "_Timing_Days"));
    double days = d && *d != 0.0 ? *d : 0.0;
    J min_days = attr(settings, "ext_min_timing_days");
    if(days < fnum(min_days, "ext_min_timing_days")) {
        std::string name = phase == "pre" ? "pre-market" : "after-hours";
        return "only " + fmt_0f(days) + " days of " + name + " trading learned (needs " + py_str(min_days) + ")";
    }
    if(!py_truthy(attr(settings, "ext_require_window"))) return "";
    // the learned window in minutes (a list from the run), else parsed from the window text
    J wv = get(row, prefix + "_Buy_Window_Min");
    bool have = false;
    double w0 = 0, w1 = 0;
    if(wv.is_array() && wv.size() >= 2) {
        Opt a = num(wv[0]), b = num(wv[1]);
        bool fa = wv[0].is_number() || wv[0].is_boolean() || (wv[0].is_string() && a.has_value());
        bool fb = wv[1].is_number() || wv[1].is_boolean() || (wv[1].is_string() && b.has_value());
        if(fa && fb && a && b) { w0 = *a; w1 = *b; have = true; }  // a NaN end: no window
    }
    if(!have) have = parse_window(text_or_empty(get(row, prefix + "_Buy_Window")), w0, w1);
    if(!have) return "no learned buy window for this session";
    double slack = fnum(attr(settings, "ext_window_slack_min"), "ext_window_slack_min");
    if(!(w0 - slack <= minute && minute <= w1 + slack))
        return strip("outside its learned buy window " + text_or_empty(get(row, prefix + "_Buy_Window")));
    return "";
}

}  // namespace strategy
}  // namespace otr

#endif
