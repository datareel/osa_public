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

// patterns.h: the candlestick, chart and day-trading setup detectors on one ticker's bars, and the trader's two
// calls on them: pattern_checks (every pattern on the last bars with its verdict from the edge allowlist and the
// book levels) and candle_checks (VWAP / hold / RVOL / higher-lows from our own candles). Read only; no fetch.
//
// The C++ production version of python/osa_sip/osa_sip/patterns/context.py (frame_context, FeatureTable),
// candles.py, setups.py, chart.py, detect.py (detect_frame, recent), book.py (levels), bars.py (resample),
// catalog.py (generated patterns_catalog.h) and signal.py (pattern_checks, candle_checks, _verdicts) - the Python
// files stay the development versions and the reference; tests: python/osa_sip/tests/test_trader_patterns_cpp.py.
// The trader reads intraday frames; daily frames (tf 1d) are for the nightly collect (cpp/osa_patterns). The book references are read at run time from
// $OSA_DATA/patterns/book_refs.json (gen_patterns_catalog.py --refs), never compiled in.

#ifndef OSA_TRADER_PATTERNS_H
#define OSA_TRADER_PATTERNS_H

#include <algorithm>
#include <climits>
#include <cmath>
#include <limits>
#include <filesystem>
#include <map>
#include <set>

#include "pandas_lite.h"
#include "patterns_catalog.h"
#include "pyjson.h"
#include "trader_py.h"

namespace otr {
namespace patterns {

namespace fs = std::filesystem;

inline const int PRE_START = 240, REG_START = 570, REG_END = 960, POST_END = 1200;
inline const int DETECTOR_VERSION = 1;

// ---------------------------------------------------------------- the catalog
struct Pat { std::string name, family; int direction = 0, bars = 1; };
inline const J &catalog_doc() { static const J d = J::parse(CATALOG_JSON); return d; }
inline const std::vector<Pat> &PATTERNS() {
    static const std::vector<Pat> v = [] {
        std::vector<Pat> o;
        for(const auto &p : catalog_doc().at("patterns")) o.push_back(Pat{p[0].get<std::string>(), p[1].get<std::string>(), p[2].get<int>(), p[3].get<int>()});
        return o;
    }();
    return v;
}
inline const Pat *by_name(const std::string &n) {
    static const std::map<std::string, size_t> idx = [] {
        std::map<std::string, size_t> m;
        for(size_t i = 0; i < PATTERNS().size(); i++) m[PATTERNS()[i].name] = i;
        return m;
    }();
    auto it = idx.find(n);
    return it == idx.end() ? nullptr : &PATTERNS()[it->second];
}
inline int direction_of(const std::string &n) { const Pat *p = by_name(n); return p ? p->direction : 0; }

// ---------------------------------------------------------------- bars (naive US Eastern)
struct Bars {
    std::vector<double> t;          // naive ET seconds
    Col o, h, l, c, v;
    size_t size() const { return t.size(); }
    int minute(size_t i) const { double s = t[i] - std::floor(t[i] / 86400.0) * 86400.0; return int(std::floor(s / 60.0)); }
    long long day(size_t i) const { return (long long)std::floor(t[i] / 86400.0); }
};

inline Bars from_frame(const Frame &f) {
    Bars b;
    for(size_t i = 0; i < f.size(); i++) {
        if(std::isnan(f.o[i]) || std::isnan(f.h[i]) || std::isnan(f.l[i]) || std::isnan(f.c[i])) continue;   // dropna(subset=OHLC)
        b.t.push_back(iso_secs(f.t[i]));
        b.o.push_back(f.o[i]); b.h.push_back(f.h[i]); b.l.push_back(f.l[i]); b.c.push_back(f.c[i]);
        b.v.push_back(f.has_volume ? f.v[i] : 0.0);
    }
    return b;
}

// bars.resample: N minute candles on the clock grid (first / max / min / last / Kahan sum of the volume)
inline Bars resample(const Bars &b, int minutes) {
    Bars o;
    size_t i = 0, n = b.size();
    while(i < n) {
        double key = std::floor(b.t[i] / (minutes * 60.0)) * minutes * 60.0;
        double op = NaN, hi = NaN, lo = NaN, cl = NaN, s = 0, comp = 0;
        bool any_v = false;
        size_t j = i;
        // group by the floor key (the frame is time-sorted)
        for(; j < n && std::floor(b.t[j] / (minutes * 60.0)) * minutes * 60.0 == key; j++) {
            if(std::isnan(op) && !std::isnan(b.o[j])) op = b.o[j];
            if(!std::isnan(b.h[j]) && (std::isnan(hi) || b.h[j] > hi)) hi = b.h[j];
            if(!std::isnan(b.l[j]) && (std::isnan(lo) || b.l[j] < lo)) lo = b.l[j];
            if(!std::isnan(b.c[j])) cl = b.c[j];
            if(!std::isnan(b.v[j])) { double y = b.v[j] - comp, t2 = s + y; comp = t2 - s - y; s = t2; any_v = true; }
        }
        (void)any_v;
        o.t.push_back(key); o.o.push_back(op); o.h.push_back(hi); o.l.push_back(lo); o.c.push_back(cl); o.v.push_back(s);
        i = j;
    }
    return o;
}

// ---------------------------------------------------------------- context (one frame, nothing reads a later bar)
struct Ctx {
    Col ema9, ema20, trend, rsi, atr, atr_pct, rvol, vwap, hod, lod, vwap_dist, from_hod, from_lod, day_chg, gap, bar_min;
    std::vector<std::string> phase;
};

inline std::string phase_of(int m) {
    if(m < PRE_START || m >= POST_END) return "overnight";
    if(m < REG_START) return "pre";
    if(m < REG_END) return "regular";
    return "post";
}

inline Ctx frame_context(const Bars &b, Opt prev_close, bool intraday = true) {
    size_t n = b.size();
    Ctx x;
    x.ema9 = ewm_span(b.c, 9);
    x.ema20 = ewm_span(b.c, 20);
    x.trend.resize(n);
    for(size_t i = 0; i < n; i++) {
        double d = x.ema9[i] - x.ema20[i];
        double sg = d > 0 ? 1 : d < 0 ? -1 : 0;           // np.sign(NaN) = NaN -> astype(int): never NaN here (no NaN closes)
        x.trend[i] = sg * (std::fabs(b.c[i] - x.ema20[i]) > 0 ? 1 : 0) + 0.0;   // an int column in pandas: never -0.0
    }
    Col delta = diff(b.c), gain(n), loss(n);
    for(size_t i = 0; i < n; i++) {
        gain[i] = std::isnan(delta[i]) ? NaN : std::max(delta[i], 0.0);
        loss[i] = std::isnan(delta[i]) ? NaN : -std::min(delta[i], 0.0);
    }
    Col ga = ewm(gain, 1.0 / 14), la = ewm(loss, 1.0 / 14);
    x.rsi.resize(n);
    for(size_t i = 0; i < n; i++) {
        double lz = la[i] == 0 ? NaN : la[i];
        double r = 100 - 100 / (1 + ga[i] / lz);
        x.rsi[i] = la[i] != 0 ? r : 100.0;
    }
    Col tr(n);
    for(size_t i = 0; i < n; i++) {
        double m = b.h[i] - b.l[i];
        if(i) {
            double a1 = std::fabs(b.h[i] - b.c[i - 1]), a2 = std::fabs(b.l[i] - b.c[i - 1]);
            if(!std::isnan(a1) && (std::isnan(m) || a1 > m)) m = a1;
            if(!std::isnan(a2) && (std::isnan(m) || a2 > m)) m = a2;
        }
        tr[i] = m;
    }
    x.atr = ewm(tr, 1.0 / 14);
    x.atr_pct.resize(n);
    for(size_t i = 0; i < n; i++) x.atr_pct[i] = x.atr[i] / b.c[i] * 100;
    Col av = shift1(roll_mean(b.v, 20, 3));
    x.rvol.resize(n);
    for(size_t i = 0; i < n; i++) x.rvol[i] = b.v[i] / (av[i] == 0 ? NaN : av[i]);
    x.bar_min.resize(n);
    x.vwap.assign(n, NaN);
    x.hod.assign(n, NaN);
    x.lod.assign(n, NaN);
    if(!intraday) {                 // daily bars: a 20 bar VWAP and high / low, the change and gap from the bar before
        Col pv(n);
        for(size_t i = 0; i < n; i++) pv[i] = (b.h[i] + b.l[i] + b.c[i]) / 3 * b.v[i];
        Col sp = roll_sum(pv, 20, 1), sv = roll_sum(b.v, 20, 1), hh = roll_minmax(b.h, 20, 1, true), ll = roll_minmax(b.l, 20, 1, false);
        x.day_chg.assign(n, NaN);
        x.gap.assign(n, NaN);
        x.vwap_dist.resize(n); x.from_hod.resize(n); x.from_lod.resize(n);
        for(size_t i = 0; i < n; i++) {
            x.bar_min[i] = 0;
            x.phase.push_back("daily");
            x.vwap[i] = sp[i] / (sv[i] == 0 ? NaN : sv[i]);
            x.hod[i] = hh[i];
            x.lod[i] = ll[i];
            x.vwap_dist[i] = (b.c[i] / x.vwap[i] - 1) * 100;
            x.from_hod[i] = (b.c[i] / x.hod[i] - 1) * 100;
            x.from_lod[i] = (b.c[i] / x.lod[i] - 1) * 100;
            if(i) { x.day_chg[i] = (b.c[i] / b.c[i - 1] - 1) * 100; x.gap[i] = (b.o[i] / b.c[i - 1] - 1) * 100; }
        }
        return x;
    }
    double s1 = 0, c1 = 0, s2 = 0, c2 = 0, hm = NaN, lm = NaN;
    long long day = LLONG_MIN;
    for(size_t i = 0; i < n; i++) {
        int m = b.minute(i);
        x.bar_min[i] = m;
        x.phase.push_back(phase_of(m));
        bool part = m >= PRE_START && m < POST_END;
        long long d = b.day(i);
        if(d != day) { day = d; s1 = c1 = s2 = c2 = 0; hm = NaN; lm = NaN; }
        double typical = (b.h[i] + b.l[i] + b.c[i]) / 3;
        double pv = part ? typical * b.v[i] : 0.0, vv = part ? b.v[i] : 0.0;
        double a = NaN, q = NaN;
        if(!std::isnan(pv)) { double y = pv - c1, t2 = s1 + y; c1 = t2 - s1 - y; s1 = t2; a = s1; }
        if(!std::isnan(vv)) { double y = vv - c2, t2 = s2 + y; c2 = t2 - s2 - y; s2 = t2; q = s2; }
        if(part) x.vwap[i] = a / (q == 0 ? NaN : q);
        if(part) {
            if(!std::isnan(b.h[i]) && (std::isnan(hm) || b.h[i] > hm)) hm = b.h[i];
            if(!std::isnan(b.l[i]) && (std::isnan(lm) || b.l[i] < lm)) lm = b.l[i];
            x.hod[i] = std::isnan(b.h[i]) ? NaN : hm;
            x.lod[i] = std::isnan(b.l[i]) ? NaN : lm;
        }
    }
    x.vwap_dist.resize(n); x.from_hod.resize(n); x.from_lod.resize(n);
    for(size_t i = 0; i < n; i++) {
        x.vwap_dist[i] = (b.c[i] / x.vwap[i] - 1) * 100;
        x.from_hod[i] = (b.c[i] / x.hod[i] - 1) * 100;
        x.from_lod[i] = (b.c[i] / x.lod[i] - 1) * 100;
    }
    x.day_chg.assign(n, NaN);
    x.gap.assign(n, NaN);
    if(prev_close && *prev_close > 0) {
        for(size_t i = 0; i < n; i++) x.day_chg[i] = (b.c[i] / *prev_close - 1) * 100;
        for(size_t i = 0; i < n; i++) {
            int m = b.minute(i);
            if(m >= REG_START && m < REG_END) {
                double g = (b.o[i] / *prev_close - 1) * 100;
                for(size_t k = i; k < n; k++) x.gap[k] = g;
                break;
            }
        }
    }
    return x;
}

// FeatureTable.at: the context of bar i as plain floats (None for missing), rounded
inline J features_at(const Ctx &x, size_t i) {
    auto f = [](double v) { return std::isfinite(v) ? J(py_round(v, 4)) : J(); };
    return J{{"atr_pct", f(x.atr_pct[i])}, {"rvol", f(x.rvol[i])}, {"rsi_14", f(x.rsi[i])}, {"vwap_dist", f(x.vwap_dist[i])}, {"trend", f(x.trend[i])},
             {"day_chg", f(x.day_chg[i])}, {"gap", f(x.gap[i])}, {"from_hod", f(x.from_hod[i])}, {"from_lod", f(x.from_lod[i])}, {"bar_min", f(x.bar_min[i])},
             {"phase", x.phase[i]}};
}

// ---------------------------------------------------------------- candles
using Mask = std::vector<char>;

inline Col shiftc(const Col &a, size_t k) {
    Col o(a.size(), NaN);
    for(size_t i = k; i < a.size(); i++) o[i] = a[i - k];
    return o;
}
inline Mask shiftm(const Mask &a, size_t k) {
    Mask o(a.size(), 0);
    for(size_t i = k; i < a.size(); i++) o[i] = a[i - k];
    return o;
}

inline std::vector<std::pair<std::string, Mask>> candle_detect(const Bars &df) {
    size_t n = df.size();
    std::vector<std::pair<std::string, Mask>> out;
    if(!n) return out;
    const Col &o = df.o, &h = df.h, &l = df.l, &c = df.c, &v = df.v;
    Col body(n), rng(n), top(n), bot(n), upper(n), lower(n);
    Mask green(n), red(n);
    for(size_t i = 0; i < n; i++) {
        body[i] = std::fabs(c[i] - o[i]); rng[i] = h[i] - l[i];
        top[i] = std::max(o[i], c[i]); bot[i] = std::min(o[i], c[i]);
        upper[i] = h[i] - top[i]; lower[i] = bot[i] - l[i];
        green[i] = c[i] > o[i]; red[i] = c[i] < o[i];
    }
    Col avg_body = shiftc(roll_mean(body, 10, 5), 1), avg_rng = shiftc(roll_mean(rng, 10, 5), 1);
    Mask has_range(n), doji(n), small(n), lng(n), down_before(n), up_before(n);
    Col m5 = shiftc(roll_mean(c, 5, 5), 1), cc1 = shiftc(c, 1), c6 = shiftc(c, 6);
    for(size_t i = 0; i < n; i++) {
        double ar = std::isnan(avg_rng[i]) ? 0.0 : avg_rng[i];
        has_range[i] = rng[i] > 0 && rng[i] >= 0.3 * ar;
        doji[i] = has_range[i] && body[i] <= 0.1 * rng[i];
        small[i] = has_range[i] && body[i] <= 0.3 * rng[i];
        lng[i] = has_range[i] && body[i] >= 0.6 * rng[i] && body[i] >= 1.2 * avg_body[i];
        down_before[i] = cc1[i] < c6[i] && cc1[i] < m5[i];
        up_before[i] = cc1[i] > c6[i] && cc1[i] > m5[i];
    }
    (void)v;
    auto add = [&](const char *name, const std::function<bool(size_t)> &f) {
        Mask m(n);
        for(size_t i = 0; i < n; i++) m[i] = f(i);
        out.push_back({name, m});
    };
    auto get = [&](const std::string &k) -> const Mask & {
        for(auto &p : out) if(p.first == k) return p.second;
        throw RuleError("KeyError " + k);
    };
    // one bar
    add("doji", [&](size_t i) { double t = 0.1 * rng[i]; return doji[i] && upper[i] > t && lower[i] > t; });
    add("long_legged_doji", [&](size_t i) { return doji[i] && upper[i] >= 0.35 * rng[i] && lower[i] >= 0.35 * rng[i]; });
    add("dragonfly_doji", [&](size_t i) { return doji[i] && upper[i] <= 0.1 * rng[i] && lower[i] >= 0.6 * rng[i] && down_before[i]; });
    add("gravestone_doji", [&](size_t i) { return doji[i] && lower[i] <= 0.1 * rng[i] && upper[i] >= 0.6 * rng[i] && up_before[i]; });
    auto hammer_shape = [&](size_t i) { return has_range[i] && !doji[i] && lower[i] >= 2 * body[i] && upper[i] <= 0.15 * rng[i] && body[i] <= 0.35 * rng[i]; };
    auto inv_shape = [&](size_t i) { return has_range[i] && !doji[i] && upper[i] >= 2 * body[i] && lower[i] <= 0.15 * rng[i] && body[i] <= 0.35 * rng[i]; };
    add("hammer", [&](size_t i) { return hammer_shape(i) && down_before[i]; });
    add("hanging_man", [&](size_t i) { return hammer_shape(i) && up_before[i]; });
    add("inverted_hammer", [&](size_t i) { return inv_shape(i) && down_before[i]; });
    add("shooting_star", [&](size_t i) { return inv_shape(i) && up_before[i]; });
    add("spinning_top", [&](size_t i) { return small[i] && !doji[i] && upper[i] > body[i] && lower[i] > body[i]; });
    auto maru = [&](size_t i) { return lng[i] && upper[i] <= 0.05 * rng[i] && lower[i] <= 0.05 * rng[i]; };
    add("bull_marubozu", [&](size_t i) { return maru(i) && green[i]; });
    add("bear_marubozu", [&](size_t i) { return maru(i) && red[i]; });
    add("bull_belt_hold", [&](size_t i) { return lng[i] && green[i] && lower[i] <= 0.03 * rng[i] && down_before[i]; });
    add("bear_belt_hold", [&](size_t i) { return lng[i] && red[i] && upper[i] <= 0.03 * rng[i] && up_before[i]; });
    add("long_lower_shadow", [&](size_t i) { return has_range[i] && lower[i] >= 2.0 / 3 * rng[i]; });
    add("long_upper_shadow", [&](size_t i) { return has_range[i] && upper[i] >= 2.0 / 3 * rng[i]; });
    auto wide = [&](size_t i) { return has_range[i] && rng[i] >= 2 * avg_rng[i]; };
    add("wide_range_bull", [&](size_t i) { return wide(i) && green[i] && c[i] >= h[i] - 0.25 * rng[i]; });
    add("wide_range_bear", [&](size_t i) { return wide(i) && red[i] && c[i] <= l[i] + 0.25 * rng[i]; });
    // two bars
    Col o1 = shiftc(o, 1), h1 = shiftc(h, 1), l1 = shiftc(l, 1), c1 = shiftc(c, 1), top1 = shiftc(top, 1), bot1 = shiftc(bot, 1), body1 = shiftc(body, 1), r1 = shiftc(rng, 1);
    Mask green1 = shiftm(green, 1), red1 = shiftm(red, 1), long1 = shiftm(lng, 1), doji1 = shiftm(doji, 1);
    Mask dn1 = shiftm(down_before, 1), up1 = shiftm(up_before, 1);
    add("bull_engulfing", [&](size_t i) { return red1[i] && green[i] && o[i] <= c1[i] && c[i] >= o1[i] && body[i] > body1[i] && dn1[i]; });
    add("bear_engulfing", [&](size_t i) { return green1[i] && red[i] && o[i] >= c1[i] && c[i] <= o1[i] && body[i] > body1[i] && up1[i]; });
    auto inside_body = [&](size_t i) { return top[i] <= top1[i] && bot[i] >= bot1[i]; };
    add("bull_harami", [&](size_t i) { return red1[i] && long1[i] && green[i] && inside_body(i) && body[i] <= 0.5 * body1[i] && dn1[i]; });
    add("bear_harami", [&](size_t i) { return green1[i] && long1[i] && red[i] && inside_body(i) && body[i] <= 0.5 * body1[i] && up1[i]; });
    add("bull_harami_cross", [&](size_t i) { return red1[i] && long1[i] && doji[i] && inside_body(i) && dn1[i]; });
    add("bear_harami_cross", [&](size_t i) { return green1[i] && long1[i] && doji[i] && inside_body(i) && up1[i]; });
    add("piercing_line", [&](size_t i) { double mid1 = (o1[i] + c1[i]) / 2; return red1[i] && long1[i] && green[i] && o[i] < l1[i] && c[i] > mid1 && c[i] < o1[i] && dn1[i]; });
    add("dark_cloud_cover", [&](size_t i) { double mid1 = (o1[i] + c1[i]) / 2; return green1[i] && long1[i] && red[i] && o[i] > h1[i] && c[i] < mid1 && c[i] > o1[i] && up1[i]; });
    auto npmax = [](double a, double b2) { return (std::isnan(a) || std::isnan(b2)) ? NaN : std::max(a, b2); };    // np.maximum propagates NaN
    add("tweezer_bottom", [&](size_t i) { double tol = 0.05 * npmax(rng[i], r1[i]); return has_range[i] && std::fabs(l[i] - l1[i]) <= tol && red1[i] && green[i] && dn1[i]; });
    add("tweezer_top", [&](size_t i) { double tol = 0.05 * npmax(rng[i], r1[i]); return has_range[i] && std::fabs(h[i] - h1[i]) <= tol && green1[i] && red[i] && up1[i]; });
    add("bull_kicker", [&](size_t i) { return red1[i] && long1[i] && green[i] && lng[i] && o[i] > o1[i] && l[i] > o1[i]; });
    add("bear_kicker", [&](size_t i) { return green1[i] && long1[i] && red[i] && lng[i] && o[i] < o1[i] && h[i] < o1[i]; });
    add("bull_counterattack", [&](size_t i) { double near = 0.05 * npmax(rng[i], r1[i]); return red1[i] && long1[i] && green[i] && lng[i] && std::fabs(c[i] - c1[i]) <= near && dn1[i]; });
    add("bear_counterattack", [&](size_t i) { double near = 0.05 * npmax(rng[i], r1[i]); return green1[i] && long1[i] && red[i] && lng[i] && std::fabs(c[i] - c1[i]) <= near && up1[i]; });
    add("on_neck", [&](size_t i) { double near = 0.05 * npmax(rng[i], r1[i]); return red1[i] && long1[i] && green[i] && small[i] && o[i] < l1[i] && std::fabs(c[i] - l1[i]) <= near && dn1[i]; });
    add("inside_bar", [&](size_t i) { return has_range[i] && h[i] < h1[i] && l[i] > l1[i]; });
    {
        const Mask &be = get("bull_engulfing"), &se = get("bear_engulfing");
        Mask ob(n);
        for(size_t i = 0; i < n; i++) ob[i] = has_range[i] && h[i] > h1[i] && l[i] < l1[i] && !be[i] && !se[i];
        out.push_back({"outside_bar", ob});
    }
    // three bars
    Col o2 = shiftc(o, 2), c2 = shiftc(c, 2), h2 = shiftc(h, 2), l2 = shiftc(l, 2), top2 = shiftc(top, 2), bot2 = shiftc(bot, 2), body2 = shiftc(body, 2);
    Mask green2 = shiftm(green, 2), red2 = shiftm(red, 2), long2 = shiftm(lng, 2), small1 = shiftm(small, 1);
    Mask dn2 = shiftm(down_before, 2), upt2 = shiftm(up_before, 2);
    auto mid2 = [&](size_t i) { return (o2[i] + c2[i]) / 2; };
    auto star_down = [&](size_t i) { return top1[i] <= bot2[i]; };
    auto star_up = [&](size_t i) { return bot1[i] >= top2[i]; };
    add("morning_star", [&](size_t i) { return red2[i] && long2[i] && small1[i] && !doji1[i] && star_down(i) && green[i] && c[i] > mid2(i) && dn2[i]; });
    add("evening_star", [&](size_t i) { return green2[i] && long2[i] && small1[i] && !doji1[i] && star_up(i) && red[i] && c[i] < mid2(i) && upt2[i]; });
    add("morning_doji_star", [&](size_t i) { return red2[i] && long2[i] && doji1[i] && star_down(i) && green[i] && c[i] > mid2(i) && dn2[i]; });
    add("evening_doji_star", [&](size_t i) { return green2[i] && long2[i] && doji1[i] && star_up(i) && red[i] && c[i] < mid2(i) && upt2[i]; });
    add("bull_abandoned_baby", [&](size_t i) { return red2[i] && doji1[i] && h1[i] < l2[i] && green[i] && l[i] > h1[i] && dn2[i]; });
    add("bear_abandoned_baby", [&](size_t i) { return green2[i] && doji1[i] && l1[i] > h2[i] && red[i] && h[i] < l1[i] && upt2[i]; });
    add("three_white_soldiers", [&](size_t i) {
        return green2[i] && long2[i] && green1[i] && long1[i] && green[i] && lng[i] && o1[i] > o2[i] && o1[i] <= c2[i] && o[i] > o1[i] && o[i] <= c1[i] &&
               c1[i] > c2[i] && c[i] > c1[i] && upper[i] <= 0.25 * rng[i]; });
    add("three_black_crows", [&](size_t i) {
        return red2[i] && long2[i] && red1[i] && long1[i] && red[i] && lng[i] && o1[i] < o2[i] && o1[i] >= c2[i] && o[i] < o1[i] && o[i] >= c1[i] &&
               c1[i] < c2[i] && c[i] < c1[i] && lower[i] <= 0.25 * rng[i]; });
    auto harami_bull_prev = [&](size_t i) { return green1[i] && red2[i] && long2[i] && top1[i] <= top2[i] && bot1[i] >= bot2[i] && dn2[i]; };
    auto harami_bear_prev = [&](size_t i) { return red1[i] && green2[i] && long2[i] && top1[i] <= top2[i] && bot1[i] >= bot2[i] && upt2[i]; };
    add("three_inside_up", [&](size_t i) { return harami_bull_prev(i) && green[i] && c[i] > o2[i]; });
    add("three_inside_down", [&](size_t i) { return harami_bear_prev(i) && red[i] && c[i] < o2[i]; });
    auto eng_bull_prev = [&](size_t i) { return red2[i] && green1[i] && o1[i] <= c2[i] && c1[i] >= o2[i] && body1[i] > body2[i] && dn2[i]; };
    auto eng_bear_prev = [&](size_t i) { return green2[i] && red1[i] && o1[i] >= c2[i] && c1[i] <= o2[i] && body1[i] > body2[i] && upt2[i]; };
    add("three_outside_up", [&](size_t i) { return eng_bull_prev(i) && green[i] && c[i] > c1[i]; });
    add("three_outside_down", [&](size_t i) { return eng_bear_prev(i) && red[i] && c[i] < c1[i]; });
    add("upside_tasuki_gap", [&](size_t i) { return green2[i] && green1[i] && l1[i] > h2[i] && red[i] && o[i] > bot1[i] && o[i] < top1[i] && c[i] < bot1[i] && c[i] > h2[i]; });
    add("downside_tasuki_gap", [&](size_t i) { return red2[i] && red1[i] && h1[i] < l2[i] && green[i] && o[i] > bot1[i] && o[i] < top1[i] && c[i] > top1[i] && c[i] < l2[i]; });
    // five bars
    Col c4 = shiftc(c, 4), h4 = shiftc(h, 4), l4 = shiftc(l, 4), body4 = shiftc(body, 4);
    Mask long4 = shiftm(lng, 4), green4 = shiftm(green, 4), red4 = shiftm(red, 4);
    Col hk[4], lk[4], bk[4];
    for(size_t k = 1; k <= 3; k++) { hk[k] = shiftc(h, k); lk[k] = shiftc(l, k); bk[k] = shiftc(body, k); }
    auto inside3 = [&](size_t i) {
        for(size_t k = 1; k <= 3; k++) if(!(hk[k][i] <= h4[i] && lk[k][i] >= l4[i] && bk[k][i] <= 0.6 * body4[i])) return false;
        return true;
    };
    add("rising_three_methods", [&](size_t i) { return long4[i] && green4[i] && inside3(i) && green[i] && lng[i] && c[i] > c4[i]; });
    add("falling_three_methods", [&](size_t i) { return long4[i] && red4[i] && inside3(i) && red[i] && lng[i] && c[i] < c4[i]; });
    return out;
}

// ---------------------------------------------------------------- setups and chart patterns
struct Hit { long long i; std::string name; double level, stop, target; };

inline double nanmin_range(const Col &a, long long s, long long e) {      // np.nanmin(a[s:e]) (a Python slice)
    long long n = (long long)a.size();
    if(s < 0) s += n;
    if(e < 0) e += n;
    s = std::max(0LL, std::min(s, n)); e = std::max(0LL, std::min(e, n));
    double m = NaN;
    for(long long i = s; i < e; i++) if(!std::isnan(a[i]) && (std::isnan(m) || a[i] < m)) m = a[i];
    if(s >= e) throw RuleError("ValueError: zero-size array to reduction operation fmin which has no identity");
    return m;
}
inline double nanmax_range(const Col &a, long long s, long long e) {
    long long n = (long long)a.size();
    if(s < 0) s += n;
    if(e < 0) e += n;
    s = std::max(0LL, std::min(s, n)); e = std::max(0LL, std::min(e, n));
    double m = NaN;
    for(long long i = s; i < e; i++) if(!std::isnan(a[i]) && (std::isnan(m) || a[i] > m)) m = a[i];
    if(s >= e) throw RuleError("ValueError: zero-size array to reduction operation fmax which has no identity");
    return m;
}
inline double npmin_range(const Col &a, size_t s, size_t e) {    // a[s:e].min(): NaN propagates
    double m = a[s];
    for(size_t i = s; i < e; i++) { if(std::isnan(a[i])) return NaN; if(a[i] < m) m = a[i]; }
    return m;
}
inline double npmax_range(const Col &a, size_t s, size_t e) {
    double m = a[s];
    for(size_t i = s; i < e; i++) { if(std::isnan(a[i])) return NaN; if(a[i] > m) m = a[i]; }
    return m;
}
inline double npmean_range(const Col &a, size_t s, size_t e) { return np_pairwise(a.data() + s, e - s) / double(e - s); }
inline size_t npargmax(const Col &a, size_t s, size_t e) { size_t k = s; for(size_t i = s; i < e; i++) { if(std::isnan(a[i])) return i - s; if(a[i] > a[k]) k = i; } return k - s; }
inline size_t npargmin(const Col &a, size_t s, size_t e) { size_t k = s; for(size_t i = s; i < e; i++) { if(std::isnan(a[i])) return i - s; if(a[i] < a[k]) k = i; } return k - s; }

inline std::vector<Hit> setups_detect(const Bars &df, const Ctx &x, int bar_minutes, Opt prev_close, Opt prev_high, Opt prev_low) {
    long long n = (long long)df.size();
    std::vector<Hit> hits;
    if(n < 3) return hits;
    const Col &o = df.o, &h = df.h, &l = df.l, &c = df.c, &v = df.v;
    const Col &vwap = x.vwap, &ema9 = x.ema9, &ema20 = x.ema20, &rsi = x.rsi, &atr = x.atr;
    std::vector<int> m(n);
    Mask day(n), reg(n), pre(n), green(n), red(n);
    Col rng(n);
    for(long long i = 0; i < n; i++) {
        m[i] = df.minute(i);
        day[i] = m[i] >= PRE_START && m[i] < POST_END;
        reg[i] = m[i] >= REG_START && m[i] < REG_END;
        pre[i] = m[i] >= PRE_START && m[i] < REG_START;
        green[i] = c[i] > o[i]; red[i] = c[i] < o[i];
        rng[i] = h[i] - l[i];
    }
    Col avg_v = shiftc(roll_mean(v, 20, 3), 1);
    long long k10 = std::max(2LL, (long long)std::nearbyint(10 / std::sqrt(double(std::max(bar_minutes, 1)))));
    long long k5 = std::max(2LL, k10 / 2);
    auto add = [&](long long i, const char *name, double level, double stop, double target = NaN) { hits.push_back(Hit{i, name, level, stop, target}); };
    // VWAP reclaim / rejection / bounce
    Mask below(n), above(n);
    for(long long i = 0; i < n; i++) { below[i] = c[i] < vwap[i]; above[i] = c[i] > vwap[i]; }
    for(long long i = k5 + 1; i < n; i++) {
        if(!day[i] || !std::isfinite(vwap[i])) continue;
        bool all_below = true, all_above = true;
        for(long long j = i - k5; j < i; j++) { if(!below[j]) all_below = false; if(!above[j]) all_above = false; }
        if(above[i] && all_below) add(i, "vwap_reclaim", vwap[i], npmin_range(l, i - k5, i + 1), c[i] + 2 * (c[i] - vwap[i]) + atr[i]);
        if(below[i] && all_above) add(i, "vwap_rejection", vwap[i], npmax_range(h, i - k5, i + 1));
        if(above[i - 2] && above[i - 1] && green[i] && l[i] <= vwap[i] * 1.002 && c[i] > vwap[i]) add(i, "vwap_bounce", vwap[i], std::min(l[i], vwap[i] * 0.99));
    }
    // red to green / green to red
    if(prev_close && *prev_close > 0) {
        double pc = *prev_close;
        bool r2g = false, g2r = false;
        for(long long i = 1; i < n; i++) {
            if(!reg[i]) continue;
            if(!r2g && c[i - 1] < pc && pc <= c[i] && c[i] > pc) {
                r2g = true;
                double mn = NaN;
                for(long long j = 0; j <= i; j++) if(reg[j] && !std::isnan(l[j]) && (std::isnan(mn) || l[j] < mn)) mn = l[j];
                add(i, "red_to_green", pc, std::min(l[i], mn));
            }
            if(!g2r && c[i - 1] > pc && pc >= c[i] && c[i] < pc) {
                g2r = true;
                double mx = NaN;
                for(long long j = 0; j <= i; j++) if(reg[j] && !std::isnan(h[j]) && (std::isnan(mx) || h[j] > mx)) mx = h[j];
                add(i, "green_to_red", pc, std::max(h[i], mx));
            }
        }
    }
    // pre-market high / gap and go / gap fade / opening range / prior day high
    long long first_reg = -1;
    for(long long i = 0; i < n; i++) if(reg[i]) { first_reg = i; break; }
    double pmh = NaN, pml = NaN;
    if(first_reg >= 0) {
        bool any_pre = false;
        for(long long i = 0; i < n; i++) if(pre[i]) {
            any_pre = true;
            if(!std::isnan(h[i]) && (std::isnan(pmh) || h[i] > pmh)) pmh = h[i];
            if(!std::isnan(l[i]) && (std::isnan(pml) || l[i] < pml)) pml = l[i];
        }
        if(!any_pre) { pmh = NaN; pml = NaN; }
        double gap = (prev_close && *prev_close) ? (o[first_reg] / *prev_close - 1) * 100 : NaN;
        if(std::isfinite(pmh))
            for(long long i = first_reg; i < n; i++)
                if(reg[i] && c[i] > pmh) {
                    add(i, "premarket_high_break", pmh, std::max(l[i], pmh - 2 * atr[i]));
                    if(std::isfinite(gap) && gap >= 4 && m[i] < REG_START + 30) add(i, "gap_and_go", pmh, nanmin_range(l, first_reg, i + 1));
                    break;
                }
        int or_end = REG_START + 15;
        bool any_orb = false;
        double orh = NaN, orl = NaN;
        for(long long i = 0; i < n; i++) if(reg[i] && m[i] < or_end) {
            any_orb = true;
            if(!std::isnan(h[i]) && (std::isnan(orh) || h[i] > orh)) orh = h[i];
            if(!std::isnan(l[i]) && (std::isnan(orl) || l[i] < orl)) orl = l[i];
        }
        if(any_orb) {
            bool up = false, down = false;
            for(long long i = 0; i < n; i++) {
                if(!reg[i] || m[i] < or_end) continue;
                if(!up && c[i] > orh) { up = true; add(i, "orb_break_up", orh, orl, orh + (orh - orl)); }
                if(!down && c[i] < orl) { down = true; add(i, "orb_break_down", orl, orh, orl - (orh - orl)); }
            }
            if(std::isfinite(gap) && gap >= 4) {
                bool any5 = false;
                double f_low = NaN;
                for(long long i = 0; i < n; i++) if(reg[i] && m[i] < REG_START + 5) { any5 = true; if(!std::isnan(l[i]) && (std::isnan(f_low) || l[i] < f_low)) f_low = l[i]; }
                if(!any5) f_low = orl;
                for(long long i = first_reg; i < n; i++) {
                    if(m[i] >= REG_START + 30) break;
                    if(m[i] >= REG_START + 5 && c[i] < f_low) { add(i, "gap_fade", f_low, nanmax_range(h, first_reg, i + 1)); break; }
                }
            }
        }
        if(prev_high && *prev_high)
            for(long long i = 0; i < n; i++)
                if(day[i] && c[i] > *prev_high && (i == 0 || c[i - 1] <= *prev_high)) { add(i, "prior_high_break", *prev_high, std::min(l[i], *prev_high * 0.98)); break; }
    }
    // HOD / LOD breaks
    long long hod_i = -1, lod_i = -1;
    for(long long i = 0; i < n; i++) {
        if(!day[i]) continue;
        if(hod_i < 0) { hod_i = lod_i = i; continue; }
        if(c[i] > h[hod_i] && i - hod_i >= k10) add(i, "hod_break", h[hod_i], std::max(nanmin_range(l, hod_i, i + 1), h[hod_i] - 2 * atr[i]));
        if(c[i] < l[lod_i] && i - lod_i >= k10) add(i, "lod_break", l[lod_i], std::min(nanmax_range(h, lod_i, i + 1), l[lod_i] + 2 * atr[i]));
        if(h[i] >= h[hod_i]) hod_i = i;
        if(l[i] <= l[lod_i]) lod_i = i;
    }
    // volume surges
    for(long long i = 0; i < n; i++) {
        bool surge = day[i] && v[i] >= 5 * avg_v[i] && avg_v[i] > 0 && rng[i] > 0;
        if(surge && green[i] && c[i] >= h[i] - rng[i] / 3) add(i, "volume_surge_up", h[i], l[i]);
    }
    for(long long i = 0; i < n; i++) {
        bool surge = day[i] && v[i] >= 5 * avg_v[i] && avg_v[i] > 0 && rng[i] > 0;
        if(surge && red[i] && c[i] <= l[i] + rng[i] / 3) add(i, "volume_surge_down", l[i], h[i]);
    }
    // flags and pennants
    long long last_flag = -99;
    Col hh = shiftc(roll_minmax(h, 20, 1, true), 1), ll = shiftc(roll_minmax(l, 20, 1, false), 1);
    for(long long i = 6; i < n; i++) {
        if(!day[i] || i - last_flag < 3) continue;
        double span = hh[i] - ll[i];
        double amin = nanmin_range(atr, std::max(0LL, i - 20), i);
        if(!(span / ll[i] >= 0.03 || span >= 3 * amin)) continue;
        bool found = false;
        double a_i = std::isfinite(atr[i - 1]) ? atr[i - 1] : 0.0;
        for(long long f = 3; f < 11; f++) {
            long long fs = i - f;
            if(fs < 3) break;
            double fh = npmax_range(h, fs, i), fl = npmin_range(l, fs, i);
            bool bull_break = c[i] > fh && green[i], bear_break = c[i] < fl && red[i];
            if(!(bull_break || bear_break)) continue;
            for(long long p = 3; p < 11; p++) {
                long long ps = fs - p;
                if(ps < 0) break;
                double pl = npmin_range(l, ps, fs), ph = npmax_range(h, ps, fs);
                double move = ph - pl;
                if(move <= 0 || !(move / pl >= 0.03 || move >= 3 * a_i)) continue;
                long long amax = (long long)npargmax(h, ps, fs), amin2 = (long long)npargmin(l, ps, fs);
                if(bull_break && fh <= ph * 1.001 && fl >= ph - 0.5 * move && amax >= p - 3 && amin2 <= p / 2 && npmean_range(v, fs, i) < npmean_range(v, ps, fs)) {
                    long long half = f / 2;
                    bool narrowing = f >= 4 && npmax_range(rng, fs + half, i) < 0.7 * npmax_range(rng, fs, fs + half);
                    add(i, narrowing ? "bull_pennant" : "bull_flag", fh, fl, fh + move);
                    found = true;
                } else if(bear_break && fl >= pl * 0.999 && fh <= pl + 0.5 * move && amin2 >= p - 3 && amax <= p / 2 && npmean_range(v, fs, i) < npmean_range(v, ps, fs)) {
                    add(i, "bear_flag", fl, fh, fl - move);
                    found = true;
                }
                if(found) break;
            }
            if(found) { last_flag = i; break; }
        }
    }
    // micro pullback
    for(long long i = 8; i < n; i++) {
        if(!day[i]) continue;
        for(long long k = 1; k <= 3; k++) {
            double run_lo = nanmin_range(l, i - k - 5, i - k);
            double run_hi = i - k - 5 >= 0 ? nanmax_range(h, i - k - 5, i - k) : NaN;
            if(!std::isfinite(run_hi) || run_hi <= run_lo) continue;
            bool strong = (run_hi / run_lo - 1 >= 0.02) || (run_hi - run_lo >= 3 * atr[i]);
            bool pulled = true;
            double prev = run_hi;
            for(long long j = i - k; j < i; j++) {
                if(!(h[j] <= run_hi)) pulled = false;
                if(!(red[j] || (h[j] - prev) < 0)) pulled = false;
                prev = h[j];
            }
            bool shallow = nanmin_range(l, i - k, i) >= run_hi - 0.5 * (run_hi - run_lo);
            if(strong && pulled && shallow && c[i] > h[i - 1] && green[i]) { add(i, "micro_pullback", h[i - 1], nanmin_range(l, i - k, i)); break; }
        }
    }
    // bottom / top reversals
    for(long long i = 7; i < n; i++) {
        if(!day[i]) continue;
        long long j = i - 1;
        double body_j = std::fabs(c[j] - o[j]);
        bool indecision = rng[j] > 0 && body_j <= 0.35 * rng[j];
        if(!indecision) continue;
        bool all_red = true, all_green = true;
        for(long long q = j - 5; q < j; q++) { if(!red[q]) all_red = false; if(!green[q]) all_green = false; }
        if(all_red && nanmin_range(rsi, j - 5, j + 1) < 20 && c[i] > h[j])
            add(i, "bottom_reversal", h[j], std::min(l[j], l[i]), c[i] + (nanmax_range(h, j - 5, j) - c[i]) / 2);
        if(all_green && nanmax_range(rsi, j - 5, j + 1) > 80 && c[i] < l[j]) add(i, "top_reversal", l[j], std::max(h[j], h[i]));
    }
    // moving average trend
    Mask uptrend(n);
    for(long long i = 0; i < n; i++) uptrend[i] = ema9[i] > ema20[i] && (i > 0 && ema9[i] > ema9[i - 1]);
    for(long long i = 10; i < n; i++) {
        if(!day[i] || !uptrend[i - 1]) continue;
        if(green[i] && c[i] > ema9[i]) {
            if(l[i] <= ema9[i] && l[i] > ema20[i]) add(i, "ema9_pullback", ema9[i], std::min(l[i], ema20[i]));
            else if(l[i] <= ema20[i]) add(i, "ema20_pullback", ema20[i], l[i] - 0.5 * atr[i]);
        }
        bool all = true;
        for(long long q = i - 10; q < i; q++) if(!(c[q] > ema9[q])) all = false;
        if(c[i] < ema9[i] && all) add(i, "ema9_loss", ema9[i], h[i]);
    }
    // support / resistance
    std::vector<double> levels;
    for(const Opt &x2 : {prev_high, prev_low, Opt(pmh), Opt(pml)}) if(x2 && *x2 && std::isfinite(*x2)) levels.push_back(*x2);
    for(long long i = 2; i < n; i++) {
        if(!day[i] || c[i] <= 0) continue;
        double near = 0.005 * c[i];
        double half = c[i] >= 2 ? std::nearbyint(c[i] * 2) / 2 : NaN;
        std::vector<double> lv = levels;
        if(std::isfinite(half)) lv.push_back(half);
        for(double x2 : lv) if(green[i] && std::fabs(l[i] - x2) <= near && c[i] > x2 && l[i - 1] > x2 - near) { add(i, "support_bounce", x2, std::min(l[i], x2 - near)); break; }
        for(double x2 : lv) if(red[i] && std::fabs(h[i] - x2) <= near && c[i] < x2 && h[i - 1] < x2 + near) { add(i, "resistance_reject", x2, std::max(h[i], x2 + near)); break; }
    }
    return hits;
}

struct Pivot { long long i; double price; char kind; long long confirmed; };

inline std::vector<Pivot> zigzag(const Col &h, const Col &l, const Col &atr_pct, double min_pct, double atr_mult) {
    long long n = (long long)h.size();
    std::vector<Pivot> piv;
    if(n < 2) return piv;
    int dir = 0;
    long long hi_i = 0, lo_i = 0;
    for(long long t = 1; t < n; t++) {
        double th = std::max(min_pct, atr_mult * (std::isfinite(atr_pct[t]) ? atr_pct[t] : 0)) / 100;
        if(dir >= 0) {
            if(h[t] >= h[hi_i]) hi_i = t;
            if(dir == 0 && l[t] <= l[lo_i]) lo_i = t;
        }
        if(dir <= 0) {
            if(l[t] <= l[lo_i]) lo_i = t;
            if(dir == 0 && h[t] >= h[hi_i]) hi_i = t;
        }
        if(dir >= 0 && l[t] <= h[hi_i] * (1 - th) && hi_i < t) {
            if(dir == 0 && lo_i < hi_i) piv.push_back(Pivot{lo_i, l[lo_i], 'L', t});
            piv.push_back(Pivot{hi_i, h[hi_i], 'H', t});
            dir = -1;
            lo_i = t;
        } else if(dir <= 0 && h[t] >= l[lo_i] * (1 + th) && lo_i < t) {
            if(dir == 0 && hi_i < lo_i) piv.push_back(Pivot{hi_i, h[hi_i], 'H', t});
            piv.push_back(Pivot{lo_i, l[lo_i], 'L', t});
            dir = 1;
            hi_i = t;
        }
    }
    return piv;
}
inline double line_at(const Pivot &a, const Pivot &b, long long t) { return b.i == a.i ? b.price : a.price + (b.price - a.price) * double(t - a.i) / double(b.i - a.i); }
inline double slope_of(const Pivot &a, const Pivot &b) { return (b.price - a.price) / double(std::max(1LL, b.i - a.i)); }

inline std::vector<Hit> chart_detect(const Bars &df, const Ctx &x, const std::string &tf, long long emit_from) {
    const Col &h = df.h, &l = df.l, &c = df.c, &o = df.o;
    long long n = (long long)df.size();
    std::vector<Hit> hits;
    if(n < 10) return hits;
    double min_pct = 1.5, mult = 2.0;
    if(tf == "1m") { min_pct = 0.8; mult = 2.0; } else if(tf == "15m") { min_pct = 2.0; mult = 1.8; } else if(tf == "1d") { min_pct = 4.0; mult = 1.5; }
    auto piv = zigzag(h, l, x.atr_pct, min_pct, mult);
    std::set<std::string> fired;
    size_t k = 0;
    std::vector<Pivot> known;
    auto keyof = [](std::initializer_list<long long> v) { std::string s; for(long long q : v) s += std::to_string(q) + ","; return s; };
    auto add = [&](long long t, const char *name, const std::string &key, double level, double stop, double target = NaN) {
        std::string fk = std::string(name) + "|" + key;
        if(fired.count(fk)) return;
        fired.insert(fk);
        if(t >= emit_from) hits.push_back(Hit{t, name, level, stop, target});
    };
    for(long long t = 1; t < n; t++) {
        while(k < piv.size() && piv[k].confirmed <= t) known.push_back(piv[k++]);
        if(known.size() < 3) continue;
        double tol = std::max(std::isfinite(x.atr[t]) ? 0.4 * x.atr[t] : 0.0, 0.006 * c[t]);
        std::vector<Pivot> last(known.end() - std::min<size_t>(6, known.size()), known.end()), lows, highs;
        for(auto &p : last) (p.kind == 'L' ? lows : highs).push_back(p);
        auto up_cross = [&](double lvl) { return c[t] > lvl && c[t - 1] <= lvl; };
        auto dn_cross = [&](double lvl) { return c[t] < lvl && c[t - 1] >= lvl; };
        std::vector<Pivot> p3(known.end() - 3, known.end());
        std::string k3 = {p3[0].kind, p3[1].kind, p3[2].kind};
        if(k3 == "LHL") {
            const Pivot &a = p3[0], &b = p3[1], &d = p3[2];
            if(std::fabs(a.price - d.price) <= tol && b.price - std::max(a.price, d.price) >= 2 * tol && up_cross(b.price))
                add(t, "double_bottom", keyof({a.i, d.i}), b.price, std::min(a.price, d.price), b.price + (b.price - std::min(a.price, d.price)));
        }
        if(k3 == "HLH") {
            const Pivot &a = p3[0], &b = p3[1], &d = p3[2];
            if(std::fabs(a.price - d.price) <= tol && std::min(a.price, d.price) - b.price >= 2 * tol && dn_cross(b.price))
                add(t, "double_top", keyof({a.i, d.i}), b.price, std::max(a.price, d.price), b.price - (std::max(a.price, d.price) - b.price));
        }
        if(known.size() >= 5) {
            std::vector<Pivot> p5(known.end() - 5, known.end());
            std::string kinds;
            for(auto &p : p5) kinds += p.kind;
            if(kinds == "LHLHL") {
                const Pivot &l1 = p5[0], &h1 = p5[1], &l2 = p5[2], &h2 = p5[3], &l3 = p5[4];
                double lo_mx = std::max({l1.price, l2.price, l3.price}), lo_mn = std::min({l1.price, l2.price, l3.price});
                double neck = std::max(h1.price, h2.price);
                if(lo_mx - lo_mn <= 1.5 * tol && up_cross(neck)) add(t, "triple_bottom", keyof({l1.i, l3.i}), neck, lo_mn, neck + (neck - lo_mn));
                if(l2.price < l1.price - tol && l2.price < l3.price - tol && std::fabs(l1.price - l3.price) <= 2 * tol) {
                    double neck_t = line_at(h1, h2, t);
                    if(up_cross(neck_t)) add(t, "inverse_head_shoulders", keyof({l1.i, l3.i}), neck_t, l3.price, neck_t + (neck_t - l2.price));
                }
            }
            if(kinds == "HLHLH") {
                const Pivot &h1 = p5[0], &l1 = p5[1], &h2 = p5[2], &l2 = p5[3], &h3 = p5[4];
                double hi_mx = std::max({h1.price, h2.price, h3.price}), hi_mn = std::min({h1.price, h2.price, h3.price});
                double neck = std::min(l1.price, l2.price);
                if(hi_mx - hi_mn <= 1.5 * tol && dn_cross(neck)) add(t, "triple_top", keyof({h1.i, h3.i}), neck, hi_mx, neck - (hi_mx - neck));
                if(h2.price > h1.price + tol && h2.price > h3.price + tol && std::fabs(h1.price - h3.price) <= 2 * tol) {
                    double neck_t = line_at(l1, l2, t);
                    if(dn_cross(neck_t)) add(t, "head_shoulders", keyof({h1.i, h3.i}), neck_t, h3.price, neck_t - (h2.price - neck_t));
                }
            }
        }
        if(highs.size() >= 2 && lows.size() >= 2) {
            const Pivot &ha = highs[highs.size() - 2], &hb = highs.back(), &la = lows[lows.size() - 2], &lb = lows.back();
            std::string key = keyof({ha.i, hb.i, la.i, lb.i});
            double upper = line_at(ha, hb, t), lower = line_at(la, lb, t), sh = slope_of(ha, hb), sl = slope_of(la, lb);
            bool flat_h = std::fabs(hb.price - ha.price) <= tol, flat_l = std::fabs(lb.price - la.price) <= tol;
            bool rising_l = lb.price > la.price + tol, falling_h = hb.price < ha.price - tol;
            double height = std::max(ha.price, hb.price) - std::min(la.price, lb.price);
            if(upper > lower) {
                if(flat_h && rising_l && up_cross(std::max(ha.price, hb.price))) add(t, "ascending_triangle", key, std::max(ha.price, hb.price), lb.price, std::max(ha.price, hb.price) + height);
                else if(flat_l && falling_h && dn_cross(std::min(la.price, lb.price))) add(t, "descending_triangle", key, std::min(la.price, lb.price), hb.price, std::min(la.price, lb.price) - height);
                else if(falling_h && rising_l) {
                    if(up_cross(upper)) add(t, "symmetric_triangle_up", key, upper, lb.price, upper + height);
                    else if(dn_cross(lower)) add(t, "symmetric_triangle_down", key, lower, hb.price, lower - height);
                } else if(sh > 0 && sl > 0 && sl > 1.3 * sh && dn_cross(lower)) add(t, "rising_wedge", key, lower, hb.price, la.price);
                else if(sh < 0 && sl < 0 && sh < 1.3 * sl && up_cross(upper)) add(t, "falling_wedge", key, upper, lb.price, ha.price);
                else if(sh * sl > 0 && 0.7 <= sh / sl && sh / sl <= 1.3) {
                    if(sh > 0 && up_cross(upper)) add(t, "channel_up_break", key, upper, lower, upper + (upper - lower));
                    else if(sh > 0 && dn_cross(lower)) add(t, "channel_up_breakdown", key, lower, upper, lower - (upper - lower));
                    else if(sh < 0 && up_cross(upper)) add(t, "channel_down_break", key, upper, lower, upper + (upper - lower));
                }
            }
        }
        if(known.size() >= 4) {
            std::vector<Pivot> p4(known.end() - 4, known.end());
            std::string k4 = {p4[0].kind, p4[1].kind, p4[2].kind, p4[3].kind};
            if(k4 == "HLHL") {
                const Pivot &r1 = p4[0], &cup = p4[1], &r2 = p4[2], &hd = p4[3];
                double depth = std::max(r1.price, r2.price) - cup.price;
                if(std::fabs(r1.price - r2.price) <= 2 * tol && depth >= 3 * tol && cup.i - r1.i >= 5 && r2.i - cup.i >= 5 && hd.price >= r2.price - 0.5 * depth &&
                   double(hd.i - r2.i) <= double(r2.i - r1.i) / 2) {
                    double rim = std::max(r1.price, r2.price);
                    if(up_cross(rim)) add(t, "cup_handle", keyof({r1.i, hd.i}), rim, hd.price, rim + depth);
                }
            }
        }
        {
            const Pivot &a = p3[0], &b = p3[1], &cc = p3[2];
            auto reversal = [&](int direction) {
                if(t <= cc.i + 1) return;
                if(direction < 0) {
                    double ab = b.price - a.price, bc = b.price - cc.price;
                    long long d_i = cc.i + (long long)npargmax(h, cc.i, t + 1);
                    double cd = h[d_i] - cc.price;
                    bool in_zone = (1.0 <= cd / ab && cd / ab <= 1.618) || (bc > 0 && 1.27 <= cd / bc && cd / bc <= 1.618);
                    if(in_zone && h[d_i] > b.price && t - d_i <= 3 && c[t] < o[t] && c[t] < l[t - 1])
                        add(t, "abcd_bear_reversal", keyof({a.i, b.i, cc.i}), h[d_i], h[d_i], h[d_i] - 0.618 * cd);
                } else {
                    double ab = a.price - b.price, bc = cc.price - b.price;
                    long long d_i = cc.i + (long long)npargmin(l, cc.i, t + 1);
                    double cd = cc.price - l[d_i];
                    bool in_zone = (1.0 <= cd / ab && cd / ab <= 1.618) || (bc > 0 && 1.27 <= cd / bc && cd / bc <= 1.618);
                    if(in_zone && l[d_i] < b.price && t - d_i <= 3 && c[t] > o[t] && c[t] > h[t - 1])
                        add(t, "abcd_bull_reversal", keyof({a.i, b.i, cc.i}), l[d_i], l[d_i], l[d_i] + 0.618 * cd);
                }
            };
            if(k3 == "LHL") {
                double ab = b.price - a.price, retr = ab > 0 ? (b.price - cc.price) / ab : 0;
                if(ab > 0 && 0.382 <= retr && retr <= 0.786) {
                    if(up_cross(b.price)) add(t, "abcd_bull", keyof({a.i, b.i, cc.i}), b.price, cc.price, cc.price + ab);
                    reversal(-1);
                }
            }
            if(k3 == "HLH") {
                double ab = a.price - b.price, retr = ab > 0 ? (cc.price - b.price) / ab : 0;
                if(ab > 0 && 0.382 <= retr && retr <= 0.786) {
                    if(dn_cross(b.price)) add(t, "abcd_bear", keyof({a.i, b.i, cc.i}), b.price, cc.price, cc.price - ab);
                    reversal(1);
                }
            }
        }
    }
    return hits;
}

// ---------------------------------------------------------------- detection records (detect.detect_frame / recent)
struct Rec { long long bar; std::string pattern, time; int direction; J price, level, stop, target; double strength; J features; };

inline J num6(double x) { return std::isfinite(x) ? J(py_round(x, 6)) : J(); }

inline int tf_minutes(const std::string &tf) {
    if(tf == "1m") return 1; if(tf == "5m") return 5; if(tf == "15m") return 15; if(tf == "30m") return 30; if(tf == "1h") return 60; if(tf == "1d") return 390;
    return 1;
}

inline std::vector<Rec> detect_frame(const Bars &df, const std::string &tf, long long day, Opt prev_close, Opt prev_high, Opt prev_low) {
    std::vector<Rec> out;
    size_t n = df.size();
    if(!n) return out;
    bool intraday = tf != "1d";     // daily: the bars up to and including `day` (midnight times), only day's bar emitted
    Ctx x = frame_context(df, prev_close, intraday);
    Mask emit(n);
    bool any = false;
    long long first = -1;
    for(size_t i = 0; i < n; i++) {
        int m = df.minute(i);
        emit[i] = intraday ? (m >= PRE_START && m < POST_END && df.day(i) == day) : df.day(i) == day;
        if(emit[i]) { any = true; if(first < 0) first = (long long)i; }
    }
    if(!any) return out;
    struct F { long long i; std::string name; double level, stop, target; };
    std::vector<F> found;
    for(auto &p : candle_detect(df)) {
        int d = direction_of(p.first);
        for(size_t i = 0; i < n; i++)
            if(p.second[i] && emit[i]) found.push_back(F{(long long)i, p.first, d >= 0 ? df.h[i] : df.l[i], d >= 0 ? df.l[i] : df.h[i], NaN});
    }
    if(intraday) for(auto &hh : setups_detect(df, x, tf_minutes(tf), prev_close, prev_high, prev_low)) if(emit[hh.i]) found.push_back(F{hh.i, hh.name, hh.level, hh.stop, hh.target});
    for(auto &hh : chart_detect(df, x, tf, first)) if(emit[hh.i]) found.push_back(F{hh.i, hh.name, hh.level, hh.stop, hh.target});
    std::stable_sort(found.begin(), found.end(), [](const F &a, const F &b) { return a.i != b.i ? a.i < b.i : a.name < b.name; });
    Col rng(n);
    for(size_t i = 0; i < n; i++) rng[i] = df.h[i] - df.l[i];
    for(auto &f : found) {
        size_t i = (size_t)f.i;
        double rv = x.rvol[i], r = rng[i];
        double avg = i ? npmean_range(rng, i >= 10 ? i - 10 : 0, i) : NaN;
        double a = std::isfinite(rv) ? std::min(rv, 5.0) / 5 : 0.0;
        double bq = (avg && std::isfinite(avg) && avg > 0) ? std::min(r / avg, 3.0) / 3 : 0.0;
        Rec rc;
        rc.bar = f.i;
        rc.pattern = f.name;
        rc.time = secs_iso(df.t[i]);
        rc.direction = direction_of(f.name);
        rc.price = num6(df.c[i]); rc.level = num6(f.level); rc.stop = num6(f.stop); rc.target = num6(f.target);
        rc.strength = py_round(0.5 * a + 0.5 * bq, 3);
        rc.features = features_at(x, i);
        out.push_back(rc);
    }
    return out;
}

// ---------------------------------------------------------------- the book levels
inline std::string patterns_root() {
    const char *e = std::getenv("OSA_PATTERNS_DIR");
    if(e && *e) {
        std::string s = e;
        if(s.rfind("~", 0) == 0) { const char *home = std::getenv("HOME"); s = std::string(home ? home : "") + s.substr(1); }
        return s;
    }
    const char *d = std::getenv("OSA_DATA");
    std::string data = (d && *d) ? d : (std::string(std::getenv("HOME") ? std::getenv("HOME") : "") + "/osa_data");
    return (fs::path(data) / "patterns").string();
}

inline const J &book_refs() {
    static std::map<std::string, J> cache;
    std::string root = patterns_root();
    auto it = cache.find(root);
    if(it != cache.end()) return it->second;
    J doc;
    try { doc = pyjson::read_json((fs::path(root) / "book_refs.json").string()); } catch(const std::exception &) { doc = J::object(); }
    return cache[root] = doc;
}

inline bool general_by_env() {
    const char *e = std::getenv("OSA_PATTERN_GENERAL_RULES");
    std::string v = lower(strip(e ? e : "off"));
    return v == "on" || v == "1" || v == "yes" || v == "true";
}

inline J rr4(double x) { return std::isfinite(x) ? J(py_round(x, 4)) : J(); }

inline J book_levels(const Rec &rec, const J &pattern_stop, const J &pattern_target, int pattern_bars, const Col &h, const Col &l, size_t i) {
    const J &rules = catalog_doc().at("rules"), &general = catalog_doc().at("general");
    J rule;
    std::string rule_set = "book";
    if(rules.contains(rec.pattern)) rule = rules.at(rec.pattern);
    else if(general_by_env() && general.contains(rec.pattern)) { rule = general.at(rec.pattern); rule_set = "general"; }
    J out = J{{"rule_set", nullptr}, {"book_ref", ""}, {"entry", nullptr}, {"entry_rule", nullptr}, {"stop", nullptr}, {"stop_rule", nullptr},
              {"target", nullptr}, {"target_rule", nullptr}, {"reward_risk", nullptr}, {"rule_source", nullptr}, {"exit_trigger", nullptr}};
    double price = (rec.price.is_null() || rec.price.get<double>() == 0) ? NaN : rec.price.get<double>();
    double t = (std::isfinite(price) ? price : 1.0) >= 1 ? 0.01 : 0.0001;
    if(rec.direction < 0) out["exit_trigger"] = rr4(l[i] - t);
    if(rule.is_null()) return out;
    const J &refs = book_refs();
    J ref = get(get(refs, rule_set == "book" ? "rules" : "general"), rec.pattern);
    out["book_ref"] = ref.is_string() ? ref : J("");
    out["rule_set"] = rule_set;
    std::string src = rule[3].get<std::string>();
    auto bg = [](char ch) { return std::string(ch == 'b' ? "book" : "general"); };
    out["rule_source"] = src == "bbb" ? J("book") : src == "ggg" ? J("general") : J("entry " + bg(src[0]) + ", stop " + bg(src[1]) + ", target " + bg(src[2]));
    if(rule[0].is_null()) return out;
    std::string e_rule = rule[0].get<std::string>(), s_rule = rule[1].is_null() ? "" : rule[1].get<std::string>(), g_rule = rule[2].is_null() ? "" : rule[2].get<std::string>();
    int nb = std::max(1, pattern_bars ? pattern_bars : 1);
    double entry;
    if(e_rule == "break_high") entry = h[i] + t;
    else if(e_rule == "break_level" && !rec.level.is_null()) entry = std::isfinite(price) ? std::max(rec.level.get<double>() + t, price) : rec.level.get<double>() + t;
    else entry = price;
    Opt vwap;
    const J &vd = get(rec.features, "vwap_dist");
    if(!vd.is_null() && std::isfinite(price)) vwap = price / (1 + vd.get<double>() / 100);
    J stop;
    if(s_rule == "bar_low") stop = l[i] - t;
    else if(s_rule == "pattern_low") stop = npmin_range(l, i + 1 >= (size_t)nb ? i + 1 - nb : 0, i + 1) - t;
    else if(s_rule == "pattern_stop" || s_rule == "ema20") stop = pattern_stop;
    else if(s_rule == "vwap" && vwap) stop = std::min(*vwap - t, npmin_range(l, i >= 2 ? i - 2 : 0, i + 1) - t);
    std::string used_s = s_rule;
    if(stop.is_null() || !std::isfinite(entry) || stop.get<double>() >= entry) {
        if(l[i] - t < entry) { stop = l[i] - t; used_s = "bar_low"; } else { stop = J(); used_s = ""; }
    }
    out["entry"] = rr4(entry);
    out["entry_rule"] = e_rule;
    out["stop"] = stop.is_null() ? J() : rr4(stop.get<double>());
    out["stop_rule"] = used_s.empty() ? J() : J(used_s);
    if(stop.is_null()) return out;
    double risk = entry - stop.get<double>();
    J target;
    if(g_rule == "measured") target = pattern_target;
    else if(g_rule == "prior_high") {
        long long a = std::max(0LL, (long long)i - 30), e = std::max(0LL, (long long)i - nb + 1);
        if((long long)i - nb + 1 > 0) target = npmax_range(h, (size_t)a, (size_t)e);
    } else if(g_rule == "vwap") target = vwap ? J(*vwap) : J();
    std::string used = g_rule;
    if(target.is_null() || !std::isfinite(target.get<double>()) || target.get<double>() < entry + risk) { target = entry + 2 * risk; used = "2r"; }
    out["target"] = rr4(target.get<double>());
    out["target_rule"] = used;
    out["reward_risk"] = risk > 0 ? rr4((target.get<double>() - entry) / risk) : J();
    return out;
}

// ---------------------------------------------------------------- the trader's calls (signal.py)
struct Verdicts { std::map<std::string, J> edge; std::set<std::string> tested; };

inline std::string vkey(const std::string &p, const std::string &tf, int d, const std::string &ph) { return p + "|" + tf + "|" + std::to_string(d) + "|" + ph; }

inline Verdicts verdicts(const std::string &root) {
    Verdicts v;
    try {
        J doc = pyjson::read_json((fs::path(root) / "edge_patterns.json").string());
        std::map<std::string, J> e;
        for(const auto &r : doc.at("patterns")) e[vkey(r.at("pattern").get<std::string>(), r.at("tf").get<std::string>(), (int)fnum(r.at("direction"), "d"), r.at("phase").get<std::string>())] = r;
        v.edge = e;
    } catch(const std::exception &) {}
    try {
        J doc = pyjson::read_json((fs::path(root) / "edges.json").string());
        std::set<std::string> t;
        for(const auto &r : doc.at("rows"))
            if(r.contains("verdict") && (r.at("verdict") == J("edge") || r.at("verdict") == J("no_edge")))
                t.insert(vkey(r.at("pattern").get<std::string>(), r.at("tf").get<std::string>(), (int)fnum(r.at("direction"), "d"), r.at("phase").get<std::string>()));
        v.tested = t;
    } catch(const std::exception &) {}
    return v;
}

// pattern_checks(ticker, day, bars=frame, tfs, lookback): never raises ([] on any error)
// at_secs (naive ET seconds, NaN = none): signal.pattern_checks(at=...): the 1 minute bars up to `at`, and each
// resampled frame without the bar still forming at `at` (the loss review passes it; the trader slices its own bars)
inline J pattern_checks(const std::string &ticker, const std::string &day, const Frame &bars_in, const J &tfs, int lookback = 3,
                        Opt prev_close = Opt(), Opt prev_high = Opt(), Opt prev_low = Opt(), const std::string &root_in = "",
                        double at_secs = std::numeric_limits<double>::quiet_NaN()) {
    try {
        (void)ticker;
        Bars df = from_frame(bars_in);
        if(at_secs == at_secs) {
            Bars cut;
            for(size_t i = 0; i < df.size(); i++)
                if(df.t[i] <= at_secs) { cut.t.push_back(df.t[i]); cut.o.push_back(df.o[i]); cut.h.push_back(df.h[i]); cut.l.push_back(df.l[i]); cut.c.push_back(df.c[i]); cut.v.push_back(df.v[i]); }
            df = cut;
        }
        if(df.size() < 3) return J::array();
        std::string root = root_in.empty() ? patterns_root() : root_in;
        Verdicts vd = verdicts(root);
        long long dnum = (long long)std::floor(iso_secs(day + "T00:00:00") / 86400.0);
        J out = J::array();
        for(const auto &tfj : tfs) {
            std::string tf = tfj.get<std::string>();
            Bars frame = tf == "1m" ? df : resample(df, std::stoi(tf.substr(0, tf.size() - 1)));
            if(tf != "1m" && at_secs == at_secs) {
                double span = std::stoi(tf.substr(0, tf.size() - 1)) * 60.0;
                Bars cut;
                for(size_t i = 0; i < frame.size(); i++)
                    if(frame.t[i] + span <= at_secs + 60) { cut.t.push_back(frame.t[i]); cut.o.push_back(frame.o[i]); cut.h.push_back(frame.h[i]); cut.l.push_back(frame.l[i]); cut.c.push_back(frame.c[i]); cut.v.push_back(frame.v[i]); }
                frame = cut;
            }
            if(frame.size() < 3) continue;
            auto recs = detect_frame(frame, tf, dnum, prev_close, prev_high, prev_low);
            long long nb = (long long)frame.size();
            for(auto &r : recs) {
                if(r.bar < nb - lookback) continue;
                int d = r.direction;
                std::string phase = py_str(get(r.features, "phase"));
                int key_dir = d ? d : 1;
                J row;
                auto it = vd.edge.find(vkey(r.pattern, tf, key_dir, phase));
                if(it == vd.edge.end()) it = vd.edge.find(vkey(r.pattern, tf, key_dir, "all"));
                if(it != vd.edge.end()) row = it->second;
                std::string verdict;
                double score;
                if(!row.is_null()) {
                    verdict = "EDGE";
                    double lift = py_truthy(get(row, "test_ev_lift")) ? fnum(row.at("test_ev_lift"), "lift") : 0.0;
                    score = (key_dir > 0 ? 1 : -1) * std::min(1.0, std::max(0.0, lift / 2)) * (0.5 + 0.5 * r.strength);
                } else {
                    verdict = (vd.tested.count(vkey(r.pattern, tf, key_dir, phase)) || vd.tested.count(vkey(r.pattern, tf, key_dir, "all"))) ? "NEUTRAL" : "UNTESTED";
                    score = 0.5 * d * (0.5 + 0.5 * r.strength);
                }
                const Pat *pat = by_name(r.pattern);
                J lv = book_levels(r, r.stop, r.target, pat ? pat->bars : 1, frame.h, frame.l, (size_t)r.bar);
                J item = J{{"name", r.pattern}, {"tf", tf}, {"direction", d > 0 ? "long" : d < 0 ? "short" : "neutral"}, {"score", py_round(score, 3)},
                           {"level", r.level}, {"price", r.price}, {"time", r.time}, {"phase", phase}, {"strength", r.strength}, {"verdict", verdict},
                           {"use", row.is_null() ? J() : get(row, "use")}, {"edge", row.is_null() ? J() : row}, {"pattern_stop", r.stop}, {"pattern_target", r.target}};
                for(auto lt = lv.begin(); lt != lv.end(); ++lt) item[lt.key()] = lt.value();
                out.push_back(item);
            }
        }
        return out;
    } catch(const std::exception &) {
        return J::array();
    }
}

// candle_checks: 'pass' / 'fail' / 'na' for vwap, hold, rvol, higher_lows, and the reasons
inline J candle_checks(const Frame &bars_in, double rvol_min = 2.0) {
    J res = J{{"vwap", "na"}, {"hold", "na"}, {"rvol", "na"}, {"higher_lows", "na"}, {"reasons", J::array()}};
    if(bars_in.size() < 3) return res;
    Bars df;
    for(size_t i = 0; i < bars_in.size(); i++) {
        df.t.push_back(iso_secs(bars_in.t[i]));
        df.o.push_back(bars_in.o[i]); df.h.push_back(bars_in.h[i]); df.l.push_back(bars_in.l[i]); df.c.push_back(bars_in.c[i]);
        df.v.push_back(bars_in.has_volume ? bars_in.v[i] : NaN);
    }
    if(!bars_in.has_volume) throw RuleError("KeyError: \"['Volume'] not in index\"");
    Ctx x = frame_context(df, Opt());
    size_t n = df.size();
    double vw = x.vwap[n - 1], last = df.c[n - 1];
    if(std::isfinite(vw)) {
        res["vwap"] = last > vw ? "pass" : "fail";
        res["reasons"].push_back("candles: close " + fmt("%.4g", last) + " " + (last > vw ? ">" : "<=") + " VWAP " + fmt("%.4g", vw));
    }
    size_t k = std::min<size_t>(5, n);
    double first_low;
    if(k >= 4) {
        long long s = (long long)n - (long long)k, e = (long long)n + (long long)std::floor(-double(k) / 2);   // [-k : (-k)//2]
        double mn = NaN;
        for(long long i = s; i < e; i++) if(!std::isnan(df.l[i]) && (std::isnan(mn) || df.l[i] < mn)) mn = df.l[i];
        first_low = mn;
    } else first_low = df.l[0];
    res["hold"] = last > first_low ? "pass" : "fail";
    if(n >= 4) {
        Col head(df.v.begin(), df.v.end() - 1);
        double m1 = nanmean(head);
        if(m1 > 0) {
            Col win(df.v.begin() + (n > 21 ? n - 21 : 0), df.v.end() - 1);
            double rv = df.v[n - 1] / nanmean(win);
            res["rvol"] = rv >= rvol_min ? "pass" : "fail";
            res["reasons"].push_back("candles: last bar RVOL " + fmt("%.1f", rv) + "x");
        }
    }
    if(n >= 9) {
        double w[3];
        for(int q = 0; q < 3; q++) w[q] = npmin_range(df.l, n - 9 + 3 * q, n - 9 + 3 * q + 3);
        res["higher_lows"] = (w[0] < w[1] && w[1] < w[2]) ? "pass" : "fail";
    } else if(n >= 3) {
        res["higher_lows"] = (df.l[n - 3] < df.l[n - 2] && df.l[n - 2] < df.l[n - 1]) ? "pass" : "fail";
    }
    return res;
}

}  // namespace patterns
}  // namespace otr

#endif
