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

// exact_mean.h: statistics.mean of floats exactly as CPython computes it: every float is an exact binary fraction,
// their sum is exact (a Fraction), and the mean (sum / n) is rounded once to the nearest float, ties to even
// (Fraction.__float__ = int / int true division). A plain double sum would differ in the last bit.
//
// NOTICE: Rules based automation from public market data. It is not financial advice.

#ifndef OSA_NEWS_HOT_EXACT_MEAN_H
#define OSA_NEWS_HOT_EXACT_MEAN_H

#include <cmath>
#include <cstdint>
#include <stdexcept>
#include <vector>

namespace nh {

// an unsigned big integer, 32 bit limbs, little end first
struct Big {
    std::vector<uint32_t> d;
    bool zero() const { for(auto x : d) if(x) return false; return true; }
    void trim() { while(!d.empty() && d.back() == 0) d.pop_back(); }
    size_t bits() const {
        for(size_t i = d.size(); i-- > 0;) if(d[i]) { size_t b = 0; uint32_t x = d[i]; while(x) { b++; x >>= 1; } return i * 32 + b; }
        return 0;
    }
    bool bit(size_t k) const { size_t i = k / 32; return i < d.size() && ((d[i] >> (k % 32)) & 1u); }
    bool any_below(size_t k) const {                     // a set bit under bit k
        for(size_t i = 0; i < k / 32 && i < d.size(); i++) if(d[i]) return true;
        if(k / 32 < d.size() && (d[k / 32] & ((1u << (k % 32)) - 1u))) return true;
        return false;
    }
};
inline int cmp(const Big &a, const Big &b) {
    size_t n = std::max(a.d.size(), b.d.size());
    for(size_t i = n; i-- > 0;) {
        uint32_t x = i < a.d.size() ? a.d[i] : 0, y = i < b.d.size() ? b.d[i] : 0;
        if(x != y) return x < y ? -1 : 1;
    }
    return 0;
}
inline void add_to(Big &a, const Big &b) {
    if(a.d.size() < b.d.size()) a.d.resize(b.d.size(), 0);
    uint64_t c = 0;
    for(size_t i = 0; i < a.d.size(); i++) {
        uint64_t s = uint64_t(a.d[i]) + (i < b.d.size() ? b.d[i] : 0) + c;
        a.d[i] = uint32_t(s);
        c = s >> 32;
    }
    if(c) a.d.push_back(uint32_t(c));
}
inline void sub_from(Big &a, const Big &b) {             // a -= b, a >= b
    int64_t br = 0;
    for(size_t i = 0; i < a.d.size(); i++) {
        int64_t s = int64_t(a.d[i]) - (i < b.d.size() ? b.d[i] : 0) - br;
        br = s < 0;
        a.d[i] = uint32_t(s + (br ? (int64_t(1) << 32) : 0));
    }
    a.trim();
}
inline Big shl(uint64_t m, size_t k) {
    Big r;
    r.d.assign(k / 32 + 3, 0);
    unsigned s = unsigned(k % 32);
    unsigned __int128 v = (unsigned __int128)m << s;
    for(size_t i = 0; i < 3; i++) r.d[k / 32 + i] = uint32_t(v >> (32 * i));
    r.trim();
    return r;
}
inline Big shl(const Big &a, size_t k) {
    Big r;
    r.d.assign(a.d.size() + k / 32 + 1, 0);
    unsigned s = unsigned(k % 32);
    for(size_t i = 0; i < a.d.size(); i++) {
        uint64_t v = uint64_t(a.d[i]) << s;
        r.d[i + k / 32] |= uint32_t(v);
        r.d[i + k / 32 + 1] |= uint32_t(v >> 32);
    }
    r.trim();
    return r;
}
// a / n (n < 2^32 or not: 64 bit divisor through 128 bit steps), remainder out
inline Big divmod(const Big &a, uint64_t n, uint64_t &rem) {
    Big q;
    q.d.assign(a.d.size(), 0);
    unsigned __int128 r = 0;
    for(size_t i = a.d.size(); i-- > 0;) {
        r = (r << 32) | a.d[i];
        q.d[i] = uint32_t(r / n);
        r %= n;
    }
    rem = uint64_t(r);
    q.trim();
    return q;
}

// statistics.mean(values) of floats (StatisticsError on an empty list)
inline double exact_mean(const std::vector<double> &vals) {
    if(vals.empty()) throw std::runtime_error("StatisticsError: mean requires at least one data point");
    const int BIAS = 1100;                               // every finite double is a multiple of 2^-1074
    Big pos, neg;
    for(double v : vals) {
        if(!std::isfinite(v)) {
            double s = 0;
            for(double x : vals) s += x;                 // inf / nan: Python returns the float result
            return s / double(vals.size());
        }
        if(v == 0) continue;
        int e;
        double m = std::frexp(std::fabs(v), &e);         // |v| = m * 2^e, m in [0.5, 1)
        uint64_t mi = uint64_t(std::ldexp(m, 53));       // |v| = mi * 2^(e - 53)
        long sh = long(e) - 53 + BIAS;
        Big t = shl(mi, size_t(sh));
        add_to(v > 0 ? pos : neg, t);
    }
    bool negative = cmp(neg, pos) > 0;
    Big a = negative ? neg : pos;
    sub_from(a, negative ? pos : neg);
    a.trim();
    if(a.zero()) return 0.0;
    uint64_t n = vals.size();
    // q = floor(a * 2^s / n) with at least 64 significant bits; value = q * 2^(-BIAS - s), sticky = remainder
    size_t nb = 0;
    for(uint64_t x = n; x; x >>= 1) nb++;
    size_t ab = a.bits();
    size_t s = ab < 64 + nb ? 64 + nb - ab : 0;
    uint64_t rem;
    Big q = divmod(shl(a, s), n, rem);
    size_t qb = q.bits();
    // keep the top 53 bits of q, round half even on the rest and the remainder
    size_t drop = qb > 53 ? qb - 53 : 0;
    uint64_t top = 0;
    for(size_t k = qb; k-- > drop;) top = (top << 1) | (q.bit(k) ? 1u : 0u);
    bool half = drop > 0 && q.bit(drop - 1);
    bool sticky = rem != 0 || (drop > 1 && q.any_below(drop - 1));
    if(half && (sticky || (top & 1u))) top += 1;
    double r = std::ldexp(double(top), int(drop) - BIAS - int(s));
    return negative ? -r : r;
}

}  // namespace nh

#endif
