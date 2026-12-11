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

// mtf.h: the owner's per-trade indicator checklist, 9 indicators on 4 timeframes (1m, 5m, 15m, 4h; the daily as a 5th
// for hold / carry), scored per timeframe, recorded on every entry and, with mtf_gate on, checked before any buy.
//
// The C++ production version of the pure part of python/osa_sip/osa_sip/mtf_matrix.py and the indicators it uses
// (indicators.calculate_indicators, stoch_rsi, adx_di) (the Python files stay the development versions and the
// reference; tests: python/osa_sip/tests/test_trader_mtf_cpp.py). The bars (the bar cache, the prior days, the 60
// minute history) are the trader's I/O, not here. Bar times are naive US Eastern seconds.

#ifndef OSA_TRADER_MTF_H
#define OSA_TRADER_MTF_H

#include <algorithm>
#include <climits>
#include <map>

#include "entry_discipline.h"
#include "news_gate.h"
#include "pandas_lite.h"
#include "trader_py.h"

namespace otr {
namespace mtf {

inline const std::vector<std::string> &TFS() { static const std::vector<std::string> v{"1m", "5m", "15m", "4h"}; return v; }
inline const std::vector<std::string> &CHECKS() {
    static const std::vector<std::string> v{"ema9", "ema20", "sma50", "sma200", "vwap", "sar", "macd", "stochrsi", "adx"};
    return v;
}
inline const int MIN_CHECKS = 5;
inline const int VERSION = 1;

// OHLCV bars on naive US Eastern seconds
struct TB {
    std::vector<double> t;
    Col o, h, l, c, v;
    size_t size() const { return t.size(); }
    bool empty() const { return t.empty(); }
    void push(double ts, double O, double H, double L, double C, double V) {
        t.push_back(ts); o.push_back(O); h.push_back(H); l.push_back(L); c.push_back(C); v.push_back(V);
    }
    TB where(const std::function<bool(size_t)> &keep) const {
        TB r;
        for(size_t i = 0; i < size(); i++) if(keep(i)) r.push(t[i], o[i], h[i], l[i], c[i], v[i]);
        return r;
    }
};

inline long long day_of(double secs) { return (long long)std::floor(secs / 86400.0); }
inline int minute_of_day(double secs) { double sod = secs - double(day_of(secs)) * 86400.0; return int(std::floor(sod / 60.0)); }

// _naive: duplicates keep the last, sorted by time; rows [[time, o, h, l, c, v], ...] (a zone converted to US Eastern)
inline TB from_rows(const J &rows) {
    std::map<double, std::array<double, 5>> m;
    if(rows.is_array())
        for(const auto &r : rows) {
            if(!r.is_array() || r.size() < 5) continue;
            auto d = [&](size_t i) { Opt x = i < r.size() ? num(r[i]) : Opt(); return x ? *x : NaN; };
            m[entry_discipline::naive_et(py_str(r[0]))] = {d(1), d(2), d(3), d(4), d(5)};
        }
    TB b;
    for(auto &kv : m) b.push(kv.first, kv.second[0], kv.second[1], kv.second[2], kv.second[3], kv.second[4]);
    return b;
}

// df.resample(f'{minutes}min', label='left', closed='left').agg(first / max / min / last / sum).dropna(Close)
inline TB resample_raw(const TB &m1, long long minutes) {
    TB out;
    double size = double(minutes) * 60;
    size_t i = 0, n = m1.size();
    while(i < n) {
        double bin = std::floor(m1.t[i] / size) * size;
        double O = NaN, H = NaN, L = NaN, C = NaN, sum = 0, comp = 0;
        for(; i < n && std::floor(m1.t[i] / size) * size == bin; i++) {
            if(O != O && m1.o[i] == m1.o[i]) O = m1.o[i];
            if(m1.h[i] == m1.h[i] && (H != H || m1.h[i] > H)) H = m1.h[i];
            if(m1.l[i] == m1.l[i] && (L != L || m1.l[i] < L)) L = m1.l[i];
            if(m1.c[i] == m1.c[i]) C = m1.c[i];
            double val = m1.v[i];
            if(val == val) { double y = val - comp, t = sum + y; comp = t - sum - y; sum = t; }
        }
        if(C == C) out.push(bin, O, H, L, C, sum);
    }
    return out;
}

// Closed bars of minutes from 1 minute bars: a bin still open at now is dropped
inline TB resample(const TB &m1, long long minutes, double now) {
    if(m1.empty()) return m1;
    TB b = resample_raw(m1, minutes);
    return b.where([&](size_t i) { return b.t[i] + double(minutes) * 60 <= now; });
}

inline std::map<std::string, TB> frames(const TB &m1_in, const TB &m60_in, double now) {
    TB m1 = m1_in.where([&](size_t i) { return m1_in.t[i] + 60 <= now; });
    TB h = m60_in.where([&](size_t i) { return m60_in.t[i] + 3600 <= now; });
    if(!m1.empty()) {
        TB h1 = resample_raw(m1, 60);
        if(h1.empty()) throw RuleError("IndexError: index 0 is out of bounds");
        TB keep = h.where([&](size_t i) { return h.t[i] < h1.t[0]; });
        for(size_t i = 0; i < h1.size(); i++) keep.push(h1.t[i], h1.o[i], h1.h[i], h1.l[i], h1.c[i], h1.v[i]);
        h = keep;
    }
    TB b4 = h.empty() ? h : resample_raw(h, 240);
    if(!b4.empty()) b4 = b4.where([&](size_t i) { return b4.t[i] + 4 * 3600 <= now; });
    return {{"1m", m1}, {"5m", resample(m1, 5, now)}, {"15m", resample(m1, 15, now)}, {"4h", b4}};
}

// ---- indicators

struct Ind { Col ema9, ema20, sma50, sma200, vwap, psar, macd, signal, hist; };

inline Ind indicators(const TB &b, bool intraday) {
    size_t n = b.size();
    Ind r;
    r.sma50 = roll_mean(b.c, 50, 50);
    r.sma200 = roll_mean(b.c, 200, 200);
    r.ema9 = ewm_span(b.c, 9);
    r.ema20 = ewm_span(b.c, 20);
    Col vol(n), tpv(n);
    for(size_t i = 0; i < n; i++) {
        vol[i] = b.v[i] == 0 ? NaN : b.v[i];
        tpv[i] = (b.h[i] + b.l[i] + b.c[i]) / 3 * vol[i];
    }
    r.vwap.assign(n, NaN);
    if(intraday) {
        // groupby(date).cumsum(): Kahan per day, a NaN row stays NaN (skipped by the sum)
        double s1 = 0, c1 = 0, s2 = 0, c2 = 0;
        long long day = LLONG_MIN;
        for(size_t i = 0; i < n; i++) {
            long long d = day_of(b.t[i]);
            if(d != day) { day = d; s1 = c1 = s2 = c2 = 0; }
            double a = NaN, q = NaN;
            if(tpv[i] == tpv[i]) { double y = tpv[i] - c1, t = s1 + y; c1 = t - s1 - y; s1 = t; a = s1; }
            if(vol[i] == vol[i]) { double y = vol[i] - c2, t = s2 + y; c2 = t - s2 - y; s2 = t; q = s2; }
            r.vwap[i] = a / q;
        }
    } else {
        Col num = roll_sum(tpv, 20, 1), den = roll_sum(vol, 20, 1);
        for(size_t i = 0; i < n; i++) r.vwap[i] = num[i] / den[i];
        for(size_t i = 0; i < n && i < 19; i++) r.vwap[i] = NaN;
    }
    Col fast = ewm_span(b.c, 12), slow = ewm_span(b.c, 26);
    r.macd.assign(n, NaN);
    for(size_t i = 0; i < n; i++) r.macd[i] = fast[i] - slow[i];
    r.signal = ewm_span(r.macd, 9);
    r.hist.assign(n, NaN);
    for(size_t i = 0; i < n; i++) r.hist[i] = r.macd[i] - r.signal[i];
    // calculate_psar
    r.psar.assign(n, NaN);
    if(n) {
        int trend = (n > 1 && b.c[1] >= b.c[0]) ? 1 : -1;
        double sar = trend == 1 ? b.l[0] : b.h[0], ep = trend == 1 ? b.h[0] : b.l[0], af = 0.02;
        r.psar[0] = sar;
        auto pmin = [](double a, double x) { return x < a ? x : a; };      // Python min(): the first unless smaller
        auto pmax = [](double a, double x) { return x > a ? x : a; };
        for(size_t i = 1; i < n; i++) {
            sar = sar + af * (ep - sar);
            if(trend == 1) {
                sar = pmin(pmin(sar, b.l[i - 1]), i >= 2 ? b.l[i - 2] : b.l[i - 1]);
                if(b.l[i] < sar) { trend = -1; sar = ep; ep = b.l[i]; af = 0.02; }
                else if(b.h[i] > ep) { ep = b.h[i]; af = pmin(af + 0.02, 0.2); }
            } else {
                sar = pmax(pmax(sar, b.h[i - 1]), i >= 2 ? b.h[i - 2] : b.h[i - 1]);
                if(b.h[i] > sar) { trend = 1; sar = ep; ep = b.h[i]; af = 0.02; }
                else if(b.l[i] < ep) { ep = b.l[i]; af = pmin(af + 0.02, 0.2); }
            }
            r.psar[i] = sar;
        }
    }
    for(size_t i = 0; i < n && i < 19; i++) r.ema20[i] = NaN;
    for(size_t i = 0; i < n && i < 33; i++) { r.macd[i] = NaN; r.signal[i] = NaN; r.hist[i] = NaN; }
    return r;
}

// numpy's mean of a slice (pairwise sum / count)
inline double np_mean(const Col &x, size_t a, size_t b) {
    Col s(x.begin() + long(a), x.begin() + long(b));
    return np_sum(s) / double(s.size());
}

// Wilder's RSI: the first average the simple mean of the first n changes, NaN for the first n bars
inline Col rsi_wilder(const Col &c, size_t n = 14) {
    size_t m = c.size();
    Col out(m, NaN), gain(m, NaN), loss(m, NaN);
    for(size_t i = 1; i < m; i++) {
        double d = c[i] - c[i - 1];
        gain[i] = d != d ? NaN : (d > 0 ? d : 0.0);
        loss[i] = d != d ? NaN : (d < 0 ? -d : 0.0);
    }
    if(m > n) {
        double ag = np_mean(gain, 1, n + 1), al = np_mean(loss, 1, n + 1);
        for(size_t i = n; i < m; i++) {
            if(i > n) { ag = (ag * double(n - 1) + gain[i]) / double(n); al = (al * double(n - 1) + loss[i]) / double(n); }
            out[i] = al == 0 ? 100.0 : 100 - 100 / (1 + ag / al);
        }
    }
    return out;
}

// StochRSI (14, 14, 3, 3): (K, D)
inline std::pair<Col, Col> stoch_rsi(const Col &close) {
    Col r = rsi_wilder(close, 14);
    Col lo = roll_minmax(r, 14, 14, false), hi = roll_minmax(r, 14, 14, true);
    size_t n = r.size();
    Col st(n, NaN);
    for(size_t i = 0; i < n; i++) {
        double rng = hi[i] - lo[i];
        double v = rng != 0 ? 100 * (r[i] - lo[i]) / rng : 50.0;    // where(rng != 0, 50); NaN != 0 keeps the NaN
        st[i] = hi[i] == hi[i] ? v : NaN;
    }
    Col k = roll_mean(st, 3, 3);
    return {k, roll_mean(k, 3, 3)};
}

// Wilder's ADX, +DI and -DI: (ADX, +DI, -DI)
inline std::tuple<Col, Col, Col> adx_di(const Col &h, const Col &l, const Col &c, size_t n = 14) {
    size_t m = c.size();
    Col pdi(m, NaN), mdi(m, NaN), adx(m, NaN);
    if(m <= n) return {adx, pdi, mdi};
    Col pdm(m, 0.0), mdm(m, 0.0), tr(m, NaN), dx(m, NaN);
    auto npmax = [](double a, double b) { return (a != a || b != b) ? NaN : std::max(a, b); };
    for(size_t i = 0; i < m; i++) {
        double up = i ? h[i] - h[i - 1] : NaN, dn = i ? -(l[i] - l[i - 1]) : NaN;
        pdm[i] = (up > dn && up > 0) ? up : 0.0;
        mdm[i] = (dn > up && dn > 0) ? dn : 0.0;
        double pc = c[i ? i - 1 : m - 1];                       // np.roll(c, 1)
        tr[i] = npmax(npmax(h[i] - l[i], std::fabs(h[i] - pc)), std::fabs(l[i] - pc));
    }
    Col t1(tr.begin() + 1, tr.begin() + long(n) + 1), p1(pdm.begin() + 1, pdm.begin() + long(n) + 1),
        m1(mdm.begin() + 1, mdm.begin() + long(n) + 1);
    double st = np_sum(t1), sp = np_sum(p1), sm = np_sum(m1);
    for(size_t i = n; i < m; i++) {
        if(i > n) { st = st - st / double(n) + tr[i]; sp = sp - sp / double(n) + pdm[i]; sm = sm - sm / double(n) + mdm[i]; }
        if(st > 0) {
            pdi[i] = 100 * sp / st;
            mdi[i] = 100 * sm / st;
            double tot = pdi[i] + mdi[i];
            dx[i] = tot == 0 ? 0.0 : 100 * std::fabs(pdi[i] - mdi[i]) / tot;
        }
    }
    size_t first = 2 * n - 1;
    if(m > first) {
        bool nan = false;
        for(size_t i = n; i <= first; i++) if(dx[i] != dx[i]) nan = true;
        if(!nan) {
            double a = np_mean(dx, n, first + 1);
            adx[first] = a;
            for(size_t i = first + 1; i < m; i++) { a = (a * double(n - 1) + (dx[i] != dx[i] ? 0.0 : dx[i])) / double(n); adx[i] = a; }
        }
    }
    return {adx, pdi, mdi};
}

// ---- the checks

inline J gt(double a, double b) { return (a != a || b != b) ? J() : J(a > b); }

struct TfChecks { J checks = J::object(), values = J::object(); size_t bars = 0; };

inline TfChecks tf_checks(const TB &b, bool intraday = true) {
    size_t n = b.size();
    TfChecks out;
    for(const auto &k : CHECKS()) out.checks[k] = nullptr;
    out.bars = n;
    if(n < 3) return out;
    Ind ind = indicators(b, intraday);
    size_t L = n - 1;
    double c = b.c[L];
    auto kd = stoch_rsi(b.c);
    auto ad = adx_di(b.h, b.l, b.c);
    std::vector<std::pair<std::string, double>> v = {
        {"close", c}, {"ema9", n >= 9 ? ind.ema9[L] : NaN}, {"ema20", ind.ema20[L]}, {"sma50", ind.sma50[L]}, {"sma200", ind.sma200[L]},
        {"vwap", ind.vwap[L]}, {"sar", n >= 5 ? ind.psar[L] : NaN}, {"macd", ind.macd[L]}, {"signal", ind.signal[L]},
        {"hist", ind.hist[L]}, {"hist_prev", ind.hist[L - 1]}, {"k", kd.first[L]}, {"d", kd.second[L]},
        {"adx", std::get<0>(ad)[L]}, {"pdi", std::get<1>(ad)[L]}, {"mdi", std::get<2>(ad)[L]}};
    auto val = [&](const char *k) { for(auto &p : v) if(p.first == k) return p.second; return NaN; };
    for(const char *k : {"ema9", "ema20", "sma50", "sma200", "vwap"}) out.checks[k] = gt(c, val(k));
    out.checks["sar"] = gt(c, val("sar"));
    J m = gt(val("macd"), val("signal")), h = gt(val("hist"), val("hist_prev"));
    out.checks["macd"] = (m.is_null() || h.is_null()) ? J() : J(m.get<bool>() && h.get<bool>());
    J kdv = gt(val("k"), val("d"));
    out.checks["stochrsi"] = kdv.is_null() ? J() : J(kdv.get<bool>() && val("k") <= 80);
    J a = gt(val("adx"), 20), di = gt(val("pdi"), val("mdi"));
    out.checks["adx"] = (a.is_null() || di.is_null()) ? J() : J(a.get<bool>() && di.get<bool>());
    for(auto &p : v) out.values[p.first] = p.second != p.second ? J() : J(py_round(p.second, 4));
    return out;
}

inline std::string label(long long score, long long counted) {
    if(counted < MIN_CHECKS) return "na";
    if(double(score) >= 2.0 / 3 * double(counted) - 1e-9) return "bull";
    if(double(score) <= 1.0 / 3 * double(counted) + 1e-9) return "bear";
    return "neutral";
}

inline J row_of(const TfChecks &r, bool values) {
    long long counted = 0, score = 0;
    std::string c;
    for(const auto &k : CHECKS()) {
        const J &x = r.checks.at(k);
        if(!x.is_null()) { counted++; if(x.get<bool>()) score++; }
        c += x.is_null() ? '-' : (x.get<bool>() ? '1' : '0');
    }
    J row = J{{"s", score}, {"n", counted}, {"l", label(score, counted)}, {"c", c}};
    if(values) row["val"] = r.values;
    return row;
}

inline std::string fmt_t(double now) {
    std::string s = secs_iso(std::floor(now));
    return s.substr(0, 16);
}

// The daily is bearish (close under the daily EMA20 AND the MA50, AND the SAR over it); null when unknown
inline J daily_bearish(const J &m) {
    const J &d = get(m, "D");
    const J &cj = py_truthy(d) ? get(d, "c") : J();
    if(!py_truthy(cj)) return J();
    std::string c = py_str(cj);
    if(c.size() < 6 || c[1] == '-' || c[2] == '-' || c[5] == '-') return J();
    return c[1] == '0' && c[2] == '0' && c[5] == '0';
}

// The 9 x 4 checklist at now
inline J matrix(const TB &m1, const TB &m60, double now, bool values = false, const TB *daily = nullptr) {
    auto fr = frames(m1, m60, now);
    J out = J{{"t", fmt_t(now)}, {"v", VERSION}};
    for(const auto &tf : TFS()) {
        TfChecks r;
        try { r = tf_checks(fr[tf]); }
        catch(const std::exception &) { r = TfChecks(); for(const auto &k : CHECKS()) r.checks[k] = nullptr; }
        out[tf] = row_of(r, values);
    }
    if(daily && !daily->empty()) {
        long long today = day_of(now);
        TB d = daily->where([&](size_t i) { return day_of(daily->t[i]) < today; });
        try { out["D"] = row_of(tf_checks(d, false), values); } catch(const std::exception &) {}
    }
    out["daily_bearish"] = daily_bearish(out);
    long long align = 0, bear = 0;
    for(const auto &tf : TFS()) { if(eq(out[tf], "l", "bull")) align++; if(eq(out[tf], "l", "bear")) bear++; }
    out["align"] = align;
    out["bear"] = bear;
    return out;
}

inline J compact(const J &m) {
    J out = J::object();
    if(!py_truthy(m)) return out;
    for(auto it = m.begin(); it != m.end(); ++it) {
        if(it.value().is_object()) {
            J x = J::object();
            for(auto k = it.value().begin(); k != it.value().end(); ++k) if(k.key() != "val") x[k.key()] = k.value();
            out[it.key()] = x;
        } else out[it.key()] = it.value();
    }
    return out;
}

inline J na(const std::string &reason = "") {
    std::string r = news_gate::cp_slice(reason, 0, 120);
    return J{{"na", r.empty() ? "no data" : r}, {"align", nullptr}, {"bear", nullptr}};
}

inline std::string text(const J &m) {
    if(!py_truthy(m)) return "-";
    if(py_truthy(get(m, "na"))) return "na (" + py_str(m.at("na")) + ")";
    std::string out;
    std::vector<std::string> tfs = TFS();
    tfs.push_back("D");
    for(const auto &tf : tfs) {
        if(!m.contains(tf)) continue;
        const J &x = m.at(tf);
        out += (out.empty() ? "" : " | ") + tf + " " + py_str(x.at("s")) + "/" + py_str(x.at("n")) + " " + py_str(x.at("l"));
    }
    out += " | align " + py_str(get(m, "align")) + "/" + std::to_string(m.contains("tfs") && m.at("tfs").is_array() ? m.at("tfs").size() : TFS().size());
    if(py_truthy(get(m, "daily_bearish"))) out += " | daily bearish";
    return out;
}

inline J grid(const J &m) {
    if(!py_truthy(m) || py_truthy(get(m, "na"))) return J::array();
    std::vector<std::string> tfs = TFS();
    if(m.contains("D")) tfs.push_back("D");
    J rows = J::array();
    J head = J::array({"check"});
    for(auto &tf : tfs) head.push_back(tf);
    rows.push_back(head);
    for(size_t i = 0; i < CHECKS().size(); i++) {
        J r = J::array({CHECKS()[i]});
        for(auto &tf : tfs) {
            if(!m.contains(tf)) { r.push_back("na"); continue; }
            char ch = py_str(m.at(tf).at("c"))[i];
            r.push_back(ch == '1' ? "Y" : ch == '0' ? "." : "na");
        }
        rows.push_back(r);
    }
    J sc = J::array({"score"}), lb = J::array({"label"});
    for(auto &tf : tfs) {
        sc.push_back(m.contains(tf) ? py_str(m.at(tf).at("s")) + "/" + py_str(m.at(tf).at("n")) : "-");
        lb.push_back(m.contains(tf) ? m.at(tf).at("l") : J("na"));
    }
    rows.push_back(sc);
    rows.push_back(lb);
    return rows;
}

// rescore (personal core 11/25: "only the following technicals": mtf_checks, mtf_gate_daily): the same matrix scored on
// only the named checks (empty: all 9), and with daily also the daily chart as a 5th gated timeframe. Each timeframe's
// s / n / l, align and bear are recounted from its check string c; "tfs" lists the gated timeframes. Unknown names are
// ignored; a matrix without data comes back unchanged
inline J rescore(const J &m, const std::vector<std::string> &checks, bool daily) {
    if(!py_truthy(m) || py_truthy(get(m, "na"))) return m;
    std::vector<size_t> idx;
    for(size_t i = 0; i < CHECKS().size(); i++)
        if(checks.empty() || std::find(checks.begin(), checks.end(), CHECKS()[i]) != checks.end()) idx.push_back(i);
    if(idx.empty()) return m;
    long long need = std::min<long long>(MIN_CHECKS, (long long)idx.size());
    std::vector<std::string> tfs = TFS();
    if(daily && m.contains("D")) tfs.push_back("D");
    J out = m;
    long long align = 0, bear = 0;
    for(const auto &tf : tfs) {
        if(!m.contains(tf) || !m.at(tf).is_object() || !m.at(tf).contains("c")) continue;
        std::string c = py_str(m.at(tf).at("c"));
        long long s = 0, n = 0;
        for(size_t i : idx) if(i < c.size() && c[i] != '-') { n++; if(c[i] == '1') s++; }
        std::string l = n < need ? "na" : double(s) >= 2.0 / 3 * double(n) - 1e-9 ? "bull" : double(s) <= 1.0 / 3 * double(n) + 1e-9 ? "bear" : "neutral";
        out[tf]["s"] = s;
        out[tf]["n"] = n;
        out[tf]["l"] = l;
        if(l == "bull") align++;
        if(l == "bear") bear++;
    }
    out["align"] = align;
    out["bear"] = bear;
    out["tfs"] = tfs;
    return out;
}

// '' or why the buy is refused
inline std::string gate(const J &m, long long bear_tfs = 3, bool both_4h_5m = true, long long min_align = 0) {
    if(!py_truthy(m) || py_truthy(get(m, "na"))) return "";
    long long scored = 0;
    std::vector<std::string> bears, tfs = TFS();
    if(m.contains("tfs") && m.at("tfs").is_array()) { tfs.clear(); for(const auto &x : m.at("tfs")) tfs.push_back(py_str(x)); }
    long long total = (long long)tfs.size();
    for(const auto &tf : tfs) {
        const J &x = get(m, tf);
        const J &l = py_truthy(x) ? get(x, "l") : J();
        if(!(l.is_null() || (l.is_string() && l.get<std::string>() == "na"))) scored++;
        if(l.is_string() && l.get<std::string>() == "bear") bears.push_back(tf);
    }
    const J &al = get(m, "align");
    long long align = py_truthy(al) ? al.get<long long>() : 0;
    std::string of = " of " + std::to_string(total) + " timeframes ";
    if(min_align && scored && align + (total - scored) < min_align)
        return "mtf gate: " + std::to_string(align) + of + "bullish (< " + std::to_string(min_align) + "): " + text(m);
    if(bear_tfs && (long long)bears.size() >= bear_tfs) {
        std::string b;
        for(size_t i = 0; i < bears.size(); i++) b += (i ? ", " : "") + bears[i];
        return "mtf gate: " + std::to_string(bears.size()) + of + "bearish (" + b + "): " + text(m);
    }
    bool b4 = std::find(bears.begin(), bears.end(), "4h") != bears.end(), b5 = std::find(bears.begin(), bears.end(), "5m") != bears.end();
    if(both_4h_5m && b4 && b5) return "mtf gate: 4h and 5m bearish: " + text(m);
    return "";
}

// 100 x today's volume / float; null when either is unknown
inline J turnover_pct(const TB &m1_today, const J &float_shares) {
    double f;
    if(float_shares.is_number() || float_shares.is_boolean()) f = reg::to_float(float_shares, "float");
    else if(float_shares.is_string()) { if(!reg::py_float_str(float_shares.get<std::string>(), f)) return J(); }
    else return J();
    if(f == 0 || f != f || f <= 0 || m1_today.empty()) return J();
    Col v = m1_today.v;
    for(auto &x : v) if(x != x) x = 0;
    return py_round(100 * np_sum(v) / f, 1);
}

}  // namespace mtf
}  // namespace otr

#endif
