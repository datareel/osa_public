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

// news.h: the news book (its own limits, P&L, kill switch and the account-wide emergency floor) and the news book's
// volatility stops.
//
// The C++ production versions of python/osa_sip/osa_sip/broker/news_book.py and news_stop.py (the Python files stay
// the development versions and the reference; tests: python/osa_sip/tests/test_trader_news_cpp.py). Bars are a naive
// US Eastern Frame (pandas_lite.h); a news time with a zone is converted the way entry_discipline.h converts it.

#ifndef OSA_TRADER_NEWS_H
#define OSA_TRADER_NEWS_H

#include "entry_discipline.h"
#include "ledger.h"
#include "pandas_lite.h"
#include "planner.h"

namespace otr {
namespace news_book {

inline bool enabled(const J &s) { return py_truthy(attr_or(s, "news_book", J(false))); }

// A news play: an explode / up_lot news pick, or a news runner detector runner
inline bool is_play(const J &row) {
    if(planner::news_pick(row)) return true;
    const J &v = get(row, "Runner_Score");
    return row.contains("Runner_Score") && !v.is_null() && !(v.is_string() && v.get<std::string>().empty());
}

// The settings a news play is checked and sized with: the news book's own limits in the normal names
inline J limits(const J &s) {
    static const char *MAP[][2] = {{"max_position_dollars", "news_max_position_dollars"},
                                   {"max_risk_per_trade", "news_max_risk_per_trade"},
                                   {"max_total_exposure", "news_max_total_exposure"},
                                   {"max_open_positions", "news_max_open_positions"},
                                   {"max_orders_per_day", "news_max_orders_per_day"},
                                   {"max_trades_per_day", "news_max_trades_per_day"},
                                   {"max_daily_loss", "news_max_daily_loss"}};
    J out = s;
    for(auto &kv : MAP) out[kv[0]] = attr(s, kv[1]);
    out["dynamic_positions"] = false;
    out["position_pct_of_capital"] = 0.0;
    return out;
}

// The tickers booked to the news book today ('news_entry' ledger lines)
inline std::set<std::string> tickers(const J &records) {
    std::set<std::string> out;
    if(records.is_array())
        for(const auto &r : records)
            if(eq(r, "event", "news_entry")) out.insert(py_str(r.at("ticker")));
    return out;
}

// Day P&L of the tickers in book (inside) or of all the others
inline double pnl(const ledger::DayState &st, const J &prices, const std::set<std::string> &book, bool inside) {
    double total = 0.0;
    for(const auto &k : st.holdings.keys) {
        if((book.count(k) > 0) != inside) continue;
        const auto *h = st.holdings.find(k);
        total += h->realized();
        if(h->shares() > 0) total += double(h->shares()) * (ledger::price_or(prices, k, h->avg_cost()) - h->avg_cost());
    }
    return total;
}

// Why the account-wide emergency floor trips, or ''
inline std::string floor_breached(const ledger::DayState &st, const J &prices, const J &s) {
    J pv = attr_or(s, "account_floor_pct", J(0));
    double pct = py_truthy(pv) ? fnum(pv, "account_floor_pct") : 0.0;
    if(pct <= 0 || !py_truthy(st.start_cash)) return "";
    double total = st.day_pnl(prices);
    double limit = reg::to_float(st.start_cash, "start_cash") * pct / 100;
    if(total <= -limit)
        return "emergency floor: the day's P&L " + fmt("%.2f", total) + " reached -" + fmt_g(pct) + "% of the account (" +
               fmt("%.2f", limit) + ")";
    return "";
}

}  // namespace news_book

namespace news_stop {

inline double sf(const J &s, const char *k) { return fnum(attr(s, k), k); }

// ATR(n) of 5 minute bars (the mean of the last n true ranges), else none
inline Opt atr(const Frame &b, size_t n = 14) {
    if(b.size() < 2) return Opt();
    Col tr(b.size());
    for(size_t i = 0; i < b.size(); i++) {
        double a = b.h[i] - b.l[i];
        double pc = i ? b.c[i - 1] : NaN;
        double x = std::fabs(b.h[i] - pc), y = std::fabs(b.l[i] - pc);
        // DataFrame.max(axis=1): NaN skipped, NaN when all are NaN
        double m = NaN;
        for(double v : {a, x, y}) if(v == v && (m != m || v > m)) m = v;
        tr[i] = m;
    }
    Col last(tr.end() - std::min(n, tr.size()), tr.end());
    double v = nanmean(last);
    return v == v && v > 0 ? Opt(v) : Opt();
}

inline Opt vwap(const Frame &b) {
    if(b.empty() || !b.has_volume) return Opt();
    Col vol(b.size()), tv(b.size());
    for(size_t i = 0; i < b.size(); i++) vol[i] = b.v[i] == b.v[i] ? b.v[i] : 0.0;
    double vs = nansum(vol);
    if(vs <= 0) return Opt();
    for(size_t i = 0; i < b.size(); i++) tv[i] = (b.h[i] + b.l[i] + b.c[i]) / 3 * vol[i];
    return nansum(tv) / vs;
}

// The bars closed by now (a 5 minute bar closes 5 minutes after its stamp)
inline Frame closed(const Frame &b, const std::string &now) {
    Frame f;
    f.has_volume = b.has_volume;
    double t = iso_secs(now);
    for(size_t i = 0; i < b.size(); i++)
        if(iso_secs(b.t[i]) + 300 <= t) f.push(b.t[i], b.o[i], b.h[i], b.l[i], b.c[i], b.v[i]);
    return f;
}

// The lowest low of the hour before the headline (NaN when that hour's lows are all NaN, as pandas)
inline Opt pre_news_base(const Frame &b, const std::string &published, double hours = 1.0) {
    if(b.empty() || published.empty()) return Opt();
    double t = entry_discipline::naive_et(published);
    Col lows;
    for(size_t i = 0; i < b.size(); i++) {
        double s = iso_secs(b.t[i]);
        if(s >= t - hours * 3600 && s < t) lows.push_back(b.l[i]);
    }
    if(lows.empty()) return Opt();
    return nanmin(lows);
}

inline double start_stop(double avg_cost, Opt a, Opt base, const J &s, Opt plan_stop = Opt()) {
    double lo = avg_cost * (1 - sf(s, "news_stop_max_pct") / 100);
    double hi = avg_cost * (1 - sf(s, "news_stop_min_pct") / 100);
    double stop = a && *a != 0.0 ? avg_cost - sf(s, "news_stop_atr") * *a : hi;
    if(base && *base < avg_cost) stop = py_max(stop, *base);
    stop = py_min(py_max(stop, lo), hi);
    // news_stop_plan_floor (SIP review 12/07): never wider than the plan's stop (one under the cost)
    if(py_truthy(attr_or(s, "news_stop_plan_floor", J(false))) && plan_stop && *plan_stop > 0 && *plan_stop < avg_cost)
        stop = py_max(stop, *plan_stop);
    return stop;
}

inline double ratchet(double stop, double avg_cost, Opt high, Opt a, Opt v, const J &s) {
    if(!high || !a || *a == 0.0 || *high < avg_cost + sf(s, "news_trail_from_atr") * *a) return stop;
    double trail = *high - sf(s, "news_trail_atr") * *a;
    if(v) trail = py_min(trail, *v);
    return py_max(stop, trail);
}

inline bool halted(const Frame &b, const std::string &now, bool halt_open, double gap_min = 10) {
    if(halt_open) return true;
    if(b.empty()) return false;
    return (iso_secs(now) - iso_secs(b.t.back())) > (gap_min + 5) * 60;
}

inline bool triggered(const Frame &closed_bars, double stop) { return !closed_bars.empty() && closed_bars.c.back() <= stop; }

}  // namespace news_stop
}  // namespace otr

#endif
