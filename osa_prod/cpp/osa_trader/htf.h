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

// htf.h: the higher-timeframe context: the 4 hour bias (SAR, EMA20 / MA50, a big volume bar), the daily trend and
// the nearest resistance / support, for the news / runner entry rule htf_resistance_block.
//
// The C++ production version of the pure part of python/osa_sip/osa_sip/htf_context.py (to_4h, bias_4h,
// daily_trend, levels, htf_context, htf_blocks, clip, context_at; the Python file stays the development version and
// the reference; tests: python/osa_sip/tests/test_trader_htf_cpp.py). The daily and 60 minute bars (fetch: Alpaca,
// cached per day) are the trader's I/O. Bars carry UTC seconds: pandas resamples the US Eastern (zone-aware) 60
// minute bars on 4 hour steps from the first bar's local midnight in absolute time, so after a DST change the bins
// move an hour on the wall clock, exactly as Python's do.

#ifndef OSA_TRADER_HTF_H
#define OSA_TRADER_HTF_H

#include <algorithm>
#include <array>
#include <functional>
#include <regex>
#include <set>

#include "entry_discipline.h"
#include "flatten_price.h"
#include "pandas_lite.h"
#include "trader_py.h"

namespace otr {
namespace htf {

inline const double CLUSTER_PCT = 1.5, BREAKOUT_PCT = 1.0;
inline const int LOOKBACK_DAYS = 60;

struct HB {                     // OHLCV on UTC seconds (an ET zone-aware index in Python)
    std::vector<double> t;
    Col o, h, l, c, v;
    size_t size() const { return t.size(); }
    bool empty() const { return t.empty(); }
    void push(double ts, double O, double H, double L, double C, double V) {
        t.push_back(ts); o.push_back(O); h.push_back(H); l.push_back(L); c.push_back(C); v.push_back(V);
    }
    HB tail(size_t n) const {
        HB r;
        for(size_t i = size() > n ? size() - n : 0; i < size(); i++) r.push(t[i], o[i], h[i], l[i], c[i], v[i]);
        return r;
    }
    HB where(const std::function<bool(size_t)> &keep) const {
        HB r;
        for(size_t i = 0; i < size(); i++) if(keep(i)) r.push(t[i], o[i], h[i], l[i], c[i], v[i]);
        return r;
    }
};

inline long long et_day(double utc) { return (long long)std::floor(entry_discipline::utc_to_et(utc) / 86400.0); }

// pd.to_datetime(text, utc=True): UTC seconds (a naive time is UTC)
inline double utc_secs(const std::string &text) {
    static const std::regex re(
        R"(^\s*(\d{4})-(\d{2})-(\d{2})(?:[T ](\d{2}):(\d{2})(?::(\d{2})(?:\.(\d{1,9}))?)?)?\s*(Z|[+-]\d{2}:?\d{2})?\s*$)");
    std::smatch m;
    if(!std::regex_match(text, m, re)) throw RuleError("ValueError: could not parse a time: " + text);
    double secs = days_from_civil(std::stoi(m[1]), std::stoi(m[2]), std::stoi(m[3])) * 86400.0 +
                  (m[4].matched ? std::stoi(m[4]) * 3600.0 : 0) + (m[5].matched ? std::stoi(m[5]) * 60.0 : 0) + (m[6].matched ? std::stoi(m[6]) : 0);
    if(m[7].matched) secs += std::stod("0." + m[7].str());
    if(m[8].matched && m[8].str() != "Z") {
        std::string dg;
        for(char ch : m[8].str()) if(std::isdigit((unsigned char)ch)) dg += ch;
        double off = std::stoi(dg.substr(0, 2)) * 3600.0 + std::stoi(dg.substr(2, 2)) * 60.0;
        secs -= m[8].str()[0] == '-' ? -off : off;
    }
    return secs;
}

// _frame: Alpaca bars [{t, o, h, l, c, v}] (UTC times), duplicates dropped (the first kept), sorted
inline HB from_bars(const J &bars) {
    std::vector<std::pair<double, std::array<double, 5>>> rows;
    std::set<double> seen;
    if(bars.is_array())
        for(const auto &b : bars) {
            double t = utc_secs(py_str(get(b, "t")));
            if(seen.count(t)) continue;
            seen.insert(t);
            auto d = [&](const char *k) { Opt x = num(get(b, k)); return x ? *x : NaN; };
            rows.push_back({t, {d("o"), d("h"), d("l"), d("c"), d("v")}});
        }
    std::stable_sort(rows.begin(), rows.end(), [](const auto &a, const auto &b) { return a.first < b.first; });
    HB out;
    for(auto &r : rows) out.push(r.first, r.second[0], r.second[1], r.second[2], r.second[3], r.second[4]);
    return out;
}

// to_4h: 4 hour bins from the first bar's local midnight in absolute time (first / max / min / last / sum)
inline HB to_4h(const HB &m60) {
    HB out;
    if(m60.empty()) return out;
    double origin = flatten_price::et_to_utc(double(et_day(m60.t[0])) * 86400.0);
    const double size = 4 * 3600.0;
    size_t i = 0, n = m60.size();
    while(i < n) {
        double bin = origin + std::floor((m60.t[i] - origin) / size) * size;
        double O = NaN, H = NaN, L = NaN, C = NaN, sum = 0, comp = 0;
        for(; i < n && origin + std::floor((m60.t[i] - origin) / size) * size == bin; i++) {
            if(O != O && m60.o[i] == m60.o[i]) O = m60.o[i];
            if(m60.h[i] == m60.h[i] && (H != H || m60.h[i] > H)) H = m60.h[i];
            if(m60.l[i] == m60.l[i] && (L != L || m60.l[i] < L)) L = m60.l[i];
            if(m60.c[i] == m60.c[i]) C = m60.c[i];
            double val = m60.v[i];
            if(val == val) { double y = val - comp, t = sum + y; comp = t - sum - y; sum = t; }
        }
        if(C == C) out.push(bin, O, H, L, C, sum);
    }
    return out;
}

inline J r_(double x, int n = 4) { return x != x ? J() : J(py_round(x, n)); }

// (sar, up) of the last bar (Wilder's Parabolic SAR, starting up)
inline std::pair<double, int> psar(const HB &b) {
    if(b.size() < 3) return {NaN, 0};
    bool up = true;
    double af = 0.02, ep = b.h[0], sar = b.l[0];
    auto pmin = [](double a, double x) { return x < a ? x : a; };
    auto pmax = [](double a, double x) { return x > a ? x : a; };
    for(size_t i = 1; i < b.size(); i++) {
        sar = sar + af * (ep - sar);
        if(up) {
            sar = pmin(pmin(sar, b.l[i - 1]), i > 1 ? b.l[i - 2] : b.l[i - 1]);
            if(b.l[i] < sar) { up = false; sar = ep; ep = b.l[i]; af = 0.02; }
            else if(b.h[i] > ep) { ep = b.h[i]; af = pmin(0.2, af + 0.02); }
        } else {
            sar = pmax(pmax(sar, b.h[i - 1]), i > 1 ? b.h[i - 2] : b.h[i - 1]);
            if(b.h[i] > sar) { up = true; sar = ep; ep = b.h[i]; af = 0.02; }
            else if(b.l[i] < ep) { ep = b.l[i]; af = pmin(0.2, af + 0.02); }
        }
    }
    return {sar, up ? 1 : -1};
}

// Series.mean() of a slice: NaN skipped (pairwise sum of the values / their count)
inline double pd_mean(const Col &x, size_t a, size_t b) {
    Col v;
    size_t cnt = 0;
    for(size_t i = a; i < b; i++) { v.push_back(x[i] == x[i] ? x[i] : 0.0); if(x[i] == x[i]) cnt++; }   // NaN as 0, then / count
    return cnt == 0 ? NaN : np_sum(v) / double(cnt);
}

inline J bias_4h(const HB &b4) {
    if(b4.size() < 5) return J{{"bias", "unknown"}, {"bars", (long long)b4.size()}};
    size_t n = b4.size();
    double last = b4.c[n - 1];
    auto ps = psar(b4.tail(120));
    double ema20 = ewm_span(b4.c, 20)[n - 1];
    double ma50 = pd_mean(b4.c, n > 50 ? n - 50 : 0, n);
    double avg = n > 1 ? pd_mean(b4.v, n > 21 ? n - 21 : 0, n - 1) : 0.0;
    bool big = avg > 0 && b4.v[n - 1] >= 2 * avg;
    bool up_bar = b4.c[n - 1] > b4.o[n - 1], down_bar = b4.c[n - 1] < b4.o[n - 1];
    bool sb = ps.second == 1, sa = ps.second == -1;
    bool am = last > ema20 && last > ma50, bm = last < ema20 && last < ma50;
    bool vu = big && up_bar, vd = big && down_bar;
    int bull = sb + am + vu, bear = sa + bm + vd;
    std::string bias = bull >= 2 ? "bullish" : bear >= 2 ? "bearish" : "neutral";
    return J{{"bias", bias}, {"sar_below", sb}, {"above_mas", am}, {"vol_up", vu}, {"sar_above", sa}, {"below_mas", bm},
             {"vol_down", vd}, {"sar", r_(ps.first)}, {"ema20", r_(ema20)}, {"ma50", r_(ma50)}, {"close", r_(last)},
             {"vol_ratio", (avg != 0 && avg == avg) ? r_(b4.v[n - 1] / avg, 2) : J()}, {"bars", (long long)n}};
}

inline J daily_trend(const HB &d, double price) {
    if(d.size() < 5) return J{{"trend", "unknown"}};
    J out = J::object();
    for(size_t n : {(size_t)50, (size_t)200}) {
        if(d.size() < n) continue;
        Col sma = roll_mean(d.c, n, n);
        double now = sma.back();
        size_t nn = 0;
        for(double x : sma) if(x == x) nn++;
        double before = nn > 5 ? sma[sma.size() - 6] : NaN;
        std::string k = std::to_string(n);
        out["sma" + k] = r_(now);
        out["sma" + k + "_slope_pct"] = (before != 0.0 && before == before) ? r_((now / before - 1) * 100, 2) : J();
        out["above_sma" + k] = price > now;
    }
    auto has = [&](const char *k) { return out.contains(k) && !out[k].is_null(); };
    auto slope = [&](const char *k) { return out.contains(k) && !out[k].is_null() ? out[k].get<double>() : 0.0; };
    auto above = [&](const char *k) { return out.contains(k) && py_truthy(out[k]); };
    bool down = (has("sma50") && !above("above_sma50") && slope("sma50_slope_pct") < 0) ||
                (has("sma200") && !above("above_sma200") && slope("sma200_slope_pct") < 0);
    bool up = above("above_sma50") && slope("sma50_slope_pct") > 0;
    out["trend"] = down ? "down" : up ? "up" : "flat";
    return out;
}

// builtin max / min over a list (the first unless a later one is larger / smaller)
inline double lmax(const Col &x, size_t a, size_t b) { double m = x[a]; for(size_t i = a + 1; i < b; i++) if(x[i] > m) m = x[i]; return m; }
inline double lmin(const Col &x, size_t a, size_t b) { double m = x[a]; for(size_t i = a + 1; i < b; i++) if(x[i] < m) m = x[i]; return m; }

inline std::pair<Col, Col> swings(const HB &b, size_t k = 2) {
    Col highs, lows;
    for(size_t i = k; i + k < b.size(); i++) {
        if(b.h[i] == lmax(b.h, i - k, i + k + 1) && b.h[i] > std::max(lmax(b.h, i - k, i), lmax(b.h, i + 1, i + k + 1)))
            highs.push_back(b.h[i]);
        if(b.l[i] == lmin(b.l, i - k, i + k + 1) && b.l[i] < std::min(lmin(b.l, i - k, i), lmin(b.l, i + 1, i + k + 1)))
            lows.push_back(b.l[i]);
    }
    return {highs, lows};
}

inline Col clusters(const Col &values, double pct = CLUSTER_PCT, size_t need = 3) {
    Col vs;
    for(double v : values) if(v != 0.0 && v > 0) vs.push_back(v);
    std::stable_sort(vs.begin(), vs.end());
    Col out;
    size_t i = 0;
    while(i < vs.size()) {
        size_t j = i;
        while(j + 1 < vs.size() && vs[j + 1] <= vs[i] * (1 + pct / 100)) j++;
        if(j - i + 1 >= need) {
            Col part(vs.begin() + long(i), vs.begin() + long(j) + 1);
            out.push_back(py_sum(part) / double(j - i + 1));
            i = j + 1;
        } else i++;
    }
    return out;
}

inline J levels(const HB &d, const HB &b4, double price) {
    std::vector<std::pair<double, std::string>> cand;
    for(int w = 0; w < 2; w++) {
        const HB &b = w == 0 ? d : b4;
        std::string name = w == 0 ? "daily" : "4h";
        if(b.empty()) continue;
        HB x = b.tail(w == 0 ? LOOKBACK_DAYS : LOOKBACK_DAYS * 4);
        auto sw = swings(x);
        for(double v : sw.first) cand.push_back({v, name + " swing high"});
        for(double v : sw.second) cand.push_back({v, name + " swing low"});
        Col hl = x.h;
        hl.insert(hl.end(), x.l.begin(), x.l.end());
        for(double v : clusters(hl)) cand.push_back({v, name + " congestion"});
    }
    double edge = price * (1 - BREAKOUT_PCT / 100);
    const std::pair<double, std::string> *res = nullptr, *sup = nullptr;
    for(const auto &c : cand) {
        if(c.first >= edge) { if(!res || c.first < res->first) res = &c; }
        else if(c.first < edge) { if(!sup || c.first > sup->first) sup = &c; }
    }
    return J{{"resistance", res ? r_(res->first) : J()}, {"resistance_kind", res ? J(res->second) : J()},
             {"resistance_pct", res ? r_((res->first / price - 1) * 100, 2) : J()}, {"support", sup ? r_(sup->first) : J()},
             {"support_kind", sup ? J(sup->second) : J()}, {"support_pct", sup ? r_((sup->first / price - 1) * 100, 2) : J()}};
}

// str(now)[:19] of the trader's datetime
inline std::string at_text(const std::string &now) {
    std::string s = now;
    if(s.size() > 10 && s[10] == 'T') s[10] = ' ';
    return s.substr(0, 19);
}

inline J htf_context(const std::string &ticker, const std::string &now, const HB &daily, const HB &b4, double price) {
    J out = J{{"ticker", ticker}, {"at", at_text(now)}, {"price", r_(price)}, {"4h", bias_4h(b4)}, {"daily", daily_trend(daily, price)}};
    J lv = levels(daily, b4, price);
    for(auto it = lv.begin(); it != lv.end(); ++it) out[it.key()] = it.value();
    return out;
}

// '' or why: a bearish 4h with the price within pct % under the nearest resistance (or less than 1 % over it)
inline std::string htf_blocks(const J &ctx, double pct = 5.0) {
    if(!py_truthy(ctx)) return "";
    const J &h4 = get(ctx, "4h");
    if(!(py_truthy(h4) && eq(h4, "bias", "bearish"))) return "";
    const J &dj = get(ctx, "resistance_pct");
    if(dj.is_null()) return "";
    double d = fnum(dj, "resistance_pct");
    if(d > pct) return "";
    std::string where = d >= 0 ? fmt("%.1f", d) + "% under" : fmt("%.1f", -d) + "% over (unconfirmed)";
    std::string s = "4h bearish (" + std::string(py_truthy(get(h4, "sar_above")) ? "SAR over" : "") +
                    (py_truthy(get(h4, "below_mas")) ? ", under EMA20/MA50" : "") + (py_truthy(get(h4, "vol_down")) ? ", volume down bar" : "") +
                    ") and " + where + " the " + py_str(get(ctx, "resistance_kind")) + " " + py_str(get(ctx, "resistance"));
    size_t p = s.find("(, ");
    while(p != std::string::npos) { s.replace(p, 3, "("); p = s.find("(, "); }
    return s;
}

// clip: no look-ahead: the daily bars before today plus today's partial, and the 4 hour bars closed by now
inline std::pair<HB, HB> clip(const HB &daily, const HB &m60, const std::string &now_text) {
    double now = flatten_price::et_to_utc(entry_discipline::naive_et(now_text));
    long long today = et_day(now);
    HB h = m60.where([&](size_t i) { return m60.t[i] + 3600 <= now; });
    HB b4 = to_4h(h);
    if(!b4.empty()) b4 = b4.where([&](size_t i) { return b4.t[i] + 4 * 3600 <= now; });
    HB d = daily.where([&](size_t i) { return et_day(daily.t[i]) < today; });
    HB td = h.where([&](size_t i) { return et_day(h.t[i]) == today; });
    if(!td.empty()) {
        double H = NaN, L = NaN;
        Col vol;
        for(size_t i = 0; i < td.size(); i++) {
            if(td.h[i] == td.h[i] && (H != H || td.h[i] > H)) H = td.h[i];
            if(td.l[i] == td.l[i] && (L != L || td.l[i] < L)) L = td.l[i];
            vol.push_back(td.v[i] == td.v[i] ? td.v[i] : 0.0);
        }
        d.push(flatten_price::et_to_utc(double(today) * 86400.0), td.o[0], H, L, td.c.back(), np_sum(vol));
    }
    return {d, b4};
}

inline J context_at(const std::string &ticker, const std::string &now, double price, const HB &daily, const HB &m60) {
    auto dc = clip(daily, m60, now);
    return htf_context(ticker, now, dc.first, dc.second, price);
}

}  // namespace htf
}  // namespace otr

#endif
