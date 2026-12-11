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

// pandas_lite.h: the pandas / numpy behavior the SIP trader's bar rules depend on, bit for bit
//
// pandas 3.0 + numpy 1.26 without bottleneck (the OSA nodes):
//   Series.sum() / mean()     NaN filled with 0, then numpy's pairwise summation (8 accumulators, blocks of 128);
//                             mean = that sum / the count of non-NaN values
//   Series.cumsum()           left to right, NaN stays NaN at its place and is skipped
//   Series.ewm(adjust=False)  pandas' own loop (ignore_na=False, min_periods=0), as cpp/osa_core_eval/osa_core_lib.h
//   Series.diff(), clip()     NaN propagates
// A bar frame is the trader's 5 minute (or 1 minute) bars with a naive US Eastern index, as the rules see them.

#ifndef OSA_TRADER_PANDAS_LITE_H
#define OSA_TRADER_PANDAS_LITE_H

#include <algorithm>
#include <cmath>
#include <limits>
#include <string>
#include <vector>

#include "trader_py.h"

namespace otr {

using Col = std::vector<double>;
static const double NaN = std::numeric_limits<double>::quiet_NaN();

// numpy's pairwise sum of n doubles (n <= 8192: one reduce chunk)
inline double np_pairwise(const double *a, size_t n) {
    if(n < 8) {
        double res = 0.;
        for(size_t i = 0; i < n; i++) res += a[i];
        return res;
    }
    if(n <= 128) {
        double r[8];
        for(int j = 0; j < 8; j++) r[j] = a[j];
        size_t i;
        for(i = 8; i < n - (n % 8); i += 8)
            for(int j = 0; j < 8; j++) r[j] += a[i + j];
        double res = ((r[0] + r[1]) + (r[2] + r[3])) + ((r[4] + r[5]) + (r[6] + r[7]));
        for(; i < n; i++) res += a[i];
        return res;
    }
    size_t n2 = n / 2;
    n2 -= n2 % 8;
    return np_pairwise(a, n2) + np_pairwise(a + n2, n - n2);
}
// numpy add.reduce of a contiguous 1-D float64 array: one pairwise sum over the whole array
// numpy add.reduce of a contiguous 1-D float64 array: pairwise sums of 8192-element blocks (the ufunc buffer), added
// in order (checked against np.sum on 100,003 values; one pairwise sum over the whole array differs past 8192)
inline double np_sum(const Col &v) {
    if(v.size() <= 8192) return np_pairwise(v.data(), v.size());
    double s = 0.0;
    for(size_t i = 0; i < v.size(); i += 8192) s += np_pairwise(v.data() + i, std::min<size_t>(8192, v.size() - i));
    return s;
}
// Series.sum(): NaN as 0
inline double nansum(const Col &v) {
    Col f(v);
    for(auto &x : f) if(x != x) x = 0.0;
    return np_sum(f);
}
inline size_t count(const Col &v) {
    size_t n = 0;
    for(double x : v) if(x == x) n++;
    return n;
}
// Series.mean(): NaN skipped (NaN for an empty or all-NaN series)
inline double nanmean(const Col &v) {
    size_t n = count(v);
    return n ? nansum(v) / double(n) : NaN;
}
inline double nanmin(const Col &v) {
    double m = NaN;
    for(double x : v) if(x == x && (m != m || x < m)) m = x;
    return m;
}
inline Col cumsum(const Col &x) {
    Col out(x.size(), NaN);
    double s = 0.0;
    for(size_t i = 0; i < x.size(); i++) {
        if(x[i] != x[i]) continue;
        s += x[i];
        out[i] = s;
    }
    return out;
}
inline Col diff(const Col &x) {
    Col out(x.size(), NaN);
    for(size_t i = 1; i < x.size(); i++) out[i] = x[i] - x[i - 1];
    return out;
}
// Series.ewm(alpha=a, adjust=False).mean(), pandas' own loop
inline Col ewm(const Col &x, double alpha) {
    size_t n = x.size();
    Col out(n, NaN);
    if(!n) return out;
    double old_wt_factor = 1.0 - alpha, new_wt = alpha, old_wt = 1.0;
    double weighted = x[0];
    out[0] = weighted;
    for(size_t i = 1; i < n; i++) {
        double cur = x[i];
        bool obs = cur == cur;
        if(weighted == weighted) {
            old_wt *= old_wt_factor;
            if(obs) {
                if(weighted != cur) {
                    weighted = old_wt * weighted + new_wt * cur;
                    weighted /= (old_wt + new_wt);
                }
                old_wt = 1.0;
            }
        } else if(obs) {
            weighted = cur;
        }
        out[i] = weighted;
    }
    return out;
}
inline Col ewm_span(const Col &x, double span) { return ewm(x, 2.0 / (span + 1.0)); }

// Series.shift(1)
inline Col shift1(const Col &x) {
    Col out(x.size(), NaN);
    for(size_t i = 1; i < x.size(); i++) out[i] = x[i - 1];
    return out;
}

// Series.rolling(window, min_periods).mean(): pandas' roll_mean (window/aggregations.pyx): a running Kahan sum
// that adds the entering and removes the leaving values, the same-value run kept exact, and the sign clamps
inline Col roll_mean(const Col &x, size_t window, size_t minp) {
    size_t n = x.size();
    Col out(n, NaN);
    double sum_x = 0, comp_add = 0, comp_rem = 0, prev_value = 0;
    long long nobs = 0, neg_ct = 0, same = 0;
    auto add = [&](double val) {
        if(val != val) return;
        nobs++;
        double y = val - comp_add, t = sum_x + y;
        comp_add = t - sum_x - y;
        sum_x = t;
        if(std::signbit(val)) neg_ct++;
        if(val == prev_value) same++;
        else same = 1;
        prev_value = val;
    };
    auto rem = [&](double val) {
        if(val != val) return;
        nobs--;
        double y = -val - comp_rem, t = sum_x + y;
        comp_rem = t - sum_x - y;
        sum_x = t;
        if(std::signbit(val)) neg_ct--;
    };
    size_t prev_s = 0, prev_e = 0;
    for(size_t i = 0; i < n; i++) {
        size_t s = i + 1 >= window ? i + 1 - window : 0, e = i + 1;
        if(i == 0 || s >= prev_e) {
            prev_value = x[s];
            same = 0;
            sum_x = comp_add = comp_rem = 0;
            nobs = 0;
            neg_ct = 0;
            for(size_t j = s; j < e; j++) add(x[j]);
        } else {
            for(size_t j = prev_s; j < s; j++) rem(x[j]);
            for(size_t j = prev_e; j < e; j++) add(x[j]);
        }
        double result = NaN;
        if(nobs >= (long long)minp && nobs > 0) {
            result = sum_x / double(nobs);
            if(same >= nobs) result = prev_value;
            else if(neg_ct == 0 && result < 0) result = 0;
            else if(neg_ct == nobs && result > 0) result = 0;
        }
        out[i] = result;
        prev_s = s;
        prev_e = e;
    }
    return out;
}

// ---- dates (proleptic Gregorian, days since 1970-01-01)
// Series.rolling(window, min_periods=minp).sum(): pandas' online sum (Kahan add / remove, a run of one repeated value
// is value x count, nobs == 0 == minp gives 0)
inline Col roll_sum(const Col &x, size_t window, size_t minp) {
    size_t n = x.size();
    Col out(n, NaN);
    double sum_x = 0, comp_add = 0, comp_rem = 0, prev_value = 0;
    long long nobs = 0, same = 0;
    auto add = [&](double val) {
        if(val != val) return;
        nobs++;
        double y = val - comp_add, t = sum_x + y;
        comp_add = t - sum_x - y;
        sum_x = t;
        if(val == prev_value) same++;
        else same = 1;
        prev_value = val;
    };
    auto rem = [&](double val) {
        if(val != val) return;
        nobs--;
        double y = -val - comp_rem, t = sum_x + y;
        comp_rem = t - sum_x - y;
        sum_x = t;
    };
    size_t prev_s = 0, prev_e = 0;
    for(size_t i = 0; i < n; i++) {
        size_t s = i + 1 >= window ? i + 1 - window : 0, e = i + 1;
        if(i == 0 || s >= prev_e) {
            prev_value = x[s];
            same = 0;
            sum_x = comp_add = comp_rem = 0;
            nobs = 0;
            for(size_t j = s; j < e; j++) add(x[j]);
        } else {
            for(size_t j = prev_s; j < s; j++) rem(x[j]);
            for(size_t j = prev_e; j < e; j++) add(x[j]);
        }
        double result = NaN;
        if(nobs == 0 && minp == 0) result = 0;
        else if(nobs >= (long long)minp) result = same >= nobs ? prev_value * double(nobs) : sum_x;
        out[i] = result;
        prev_s = s;
        prev_e = e;
    }
    return out;
}

// Series.rolling(window, min_periods=minp).min() / .max() (NaN skipped)
inline Col roll_minmax(const Col &x, size_t window, size_t minp, bool is_max) {
    size_t n = x.size();
    Col out(n, NaN);
    for(size_t i = 0; i < n; i++) {
        size_t s = i + 1 >= window ? i + 1 - window : 0;
        size_t cnt = 0;
        double m = NaN;
        for(size_t k = s; k <= i; k++) {
            if(x[k] != x[k]) continue;
            if(!cnt || (is_max ? x[k] > m : x[k] < m)) m = x[k];
            cnt++;
        }
        if(cnt >= minp && cnt > 0) out[i] = m;
    }
    return out;
}

inline long long days_from_civil(int y, int m, int d) {
    y -= m <= 2;
    long long era = (y >= 0 ? y : y - 399) / 400;
    long long yoe = y - era * 400;
    long long doy = (153 * (m + (m > 2 ? -3 : 9)) + 2) / 5 + d - 1;
    return era * 146097 + yoe * 365 + yoe / 4 - yoe / 100 + doy - 719468;
}
inline void civil_from_days(long long days, int &y, int &m, int &d) {
    long long z = days + 719468, era = (z >= 0 ? z : z - 146096) / 146097, doe = z - era * 146097;
    long long yoe = (doe - doe / 1460 + doe / 36524 - doe / 146096) / 365;
    long long yy = yoe + era * 400, doy = doe - (365 * yoe + yoe / 4 - yoe / 100), mp = (5 * doy + 2) / 153;
    d = int(doy - (153 * mp + 2) / 5 + 1);
    m = int(mp < 10 ? mp + 3 : mp - 9);
    y = int(yy + (m <= 2));
}
inline int weekday_of(long long days) { return int(((days % 7) + 7 + 3) % 7); }   // 0 = Monday (1970-01-01: Thursday)
inline std::string civil_date(long long days) {
    int y, m, d;
    civil_from_days(days, y, m, d);
    char buf[16];
    snprintf(buf, sizeof(buf), "%04d-%02d-%02d", y, m, d);
    return buf;
}
// seconds -> "YYYY-MM-DDTHH:MM:SS" (isoformat(timespec='seconds'): the fraction dropped)
inline std::string secs_iso(double s) {
    double fl = std::floor(s);
    long long days = (long long)std::floor(fl / 86400.0);
    long long rem = (long long)(fl - days * 86400.0);
    char buf[48];
    snprintf(buf, sizeof(buf), "%sT%02lld:%02lld:%02lld", civil_date(days).c_str(), rem / 3600, (rem / 60) % 60, rem % 60);
    return buf;
}

// "YYYY-MM-DDTHH:MM:SS[.ffffff]" -> seconds since 1970-01-01 (naive: the clock time as written)
inline double iso_secs(const std::string &ts) {
    if(ts.size() < 19) throw RuleError("not an ISO time: " + ts);
    int y = std::stoi(ts.substr(0, 4)), m = std::stoi(ts.substr(5, 2)), d = std::stoi(ts.substr(8, 2));
    long long days = days_from_civil(y, m, d);
    double s = days * 86400.0 + std::stoi(ts.substr(11, 2)) * 3600.0 + std::stoi(ts.substr(14, 2)) * 60.0 +
               std::stoi(ts.substr(17, 2));
    if(ts.size() > 20 && ts[19] == '.') s += std::stod("0" + ts.substr(19, 7));
    return s;
}

// Bars with a naive US Eastern index: "YYYY-MM-DDTHH:MM:SS"
struct Frame {
    std::vector<std::string> t;
    Col o, h, l, c, v;
    bool has_volume = true;
    size_t size() const { return c.size(); }
    bool empty() const { return c.empty(); }
    void push(const std::string &ts, double O, double H, double L, double C, double V) {
        t.push_back(ts); o.push_back(O); h.push_back(H); l.push_back(L); c.push_back(C); v.push_back(V);
    }
    Frame slice(size_t s, size_t e) const {          // rows [s, e)
        Frame f;
        f.has_volume = has_volume;
        for(size_t i = s; i < e && i < size(); i++) f.push(t[i], o[i], h[i], l[i], c[i], v[i]);
        return f;
    }
    Frame tail(size_t n) const { return n >= size() ? *this : slice(size() - n, size()); }
    std::string date(size_t i) const { return t[i].substr(0, 10); }
    // [[ts, o, h, l, c, v], ...] (v may be null; a 5-element row has no volume column)
    static Frame from_json(const J &rows) {
        Frame f;
        if(!rows.is_array()) return f;
        for(const auto &r : rows) {
            if(!r.is_array() || r.size() < 5) continue;
            auto d = [&](size_t i) { Opt x = i < r.size() ? num(r[i]) : Opt(); return x ? *x : NaN; };
            if(r.size() < 6) f.has_volume = false;
            f.push(r[0].get<std::string>(), d(1), d(2), d(3), d(4), d(5));
        }
        return f;
    }
};

}  // namespace otr

#endif
