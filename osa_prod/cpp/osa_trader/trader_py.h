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

// trader_py.h: the Python behavior the SIP trader's rules depend on (python/osa_sip/osa_sip/broker/)
//
// Builds on cpp/osa_regression_fit/reg_py.h (json.loads / dumps, float repr, round, sum, min / max, float()).
// What the trader adds:
//   strategy.num      float(value), None only for NaN (inf passes), None for what float() refuses
//   strategy.truthy   'true' / '1' / 'yes' strings, else bool(num(value))
//   str(value)        of the JSON value (a CSV cell read by pandas: str, float, int, bool or NaN)
//   format specs      :g  :.0f  :,.0f  (printf's rounding is CPython's)
//   getattr(settings, key, default) on a settings object passed as a JSON dict
// Built with -ffp-contract=off (the Python rules are plain double arithmetic).

#ifndef OSA_TRADER_PY_H
#define OSA_TRADER_PY_H

#include <algorithm>
#include <cmath>
#include <cstdio>
#include <optional>
#include <string>
#include <vector>

#include "reg_py.h"

namespace otr {

using J = reg::J;
using Opt = std::optional<double>;

struct RuleError : std::runtime_error {
    using std::runtime_error::runtime_error;
};
// a ledger line that could not be written: never caught per ticker or per book, it ends the run (review round 3 recheck)
struct LedgerWriteError : RuleError {
    using RuleError::RuleError;
};

inline const J &get(const J &d, const char *key) { return reg::get(d, key); }
inline const J &get(const J &d, const std::string &key) { return reg::get(d, key.c_str()); }

// strategy.num: float(value), None for missing / NaN / text (inf is a number)
inline Opt num(const J &v) {
    double f;
    switch(v.type()) {
    case J::value_t::boolean: f = v.get<bool>() ? 1.0 : 0.0; break;
    case J::value_t::number_integer: f = double(v.get<int64_t>()); break;
    case J::value_t::number_unsigned: f = double(v.get<uint64_t>()); break;
    case J::value_t::number_float: f = v.get<double>(); break;
    case J::value_t::string:
        if(!reg::py_float_str(v.get_ref<const std::string &>(), f)) return Opt();
        break;
    default: return Opt();
    }
    if(std::isnan(f)) return Opt();
    return Opt(f);
}

inline std::string py_str(const J &v) { return reg::py_str(v); }
inline std::string lower(std::string s) { return reg::lower(std::move(s)); }
inline std::string upper(std::string s) { return reg::upper(std::move(s)); }
inline std::string strip(const std::string &s) { return reg::strip(s); }
inline bool py_truthy(const J &v) { return reg::truthy(v); }

// strategy.truthy: CSV booleans come back as True / False, 'True' / 'False' or NaN
inline bool truthy(const J &v) {
    if(v.is_string()) {
        std::string s = lower(strip(v.get<std::string>()));
        return s == "true" || s == "1" || s == "yes";
    }
    Opt n = num(v);
    return n && *n != 0.0;
}

// row.get(key) == "text" (False for a non-string value)
inline bool eq(const J &row, const char *key, const char *text) {
    const J &v = get(row, key);
    return v.is_string() && v.get_ref<const std::string &>() == text;
}
inline bool eq(const J &row, const char *key, const std::string &text) {
    const J &v = get(row, key);
    return v.is_string() && v.get_ref<const std::string &>() == text;
}

// getattr(settings, key, default): the settings object is a JSON dict of its attributes
inline const J &attr(const J &settings, const char *key) {
    if(!settings.is_object()) throw RuleError(std::string("settings is not an object reading '") + key + "'");
    auto it = settings.find(key);
    if(it == settings.end()) throw RuleError(std::string("AttributeError '") + key + "'");
    return *it;
}
inline J attr_or(const J &settings, const char *key, const J &dflt) {
    if(settings.is_object()) {
        auto it = settings.find(key);
        if(it != settings.end()) return *it;
    }
    return dflt;
}
// a settings number (Python float(x) of an int / float / bool attribute)
inline double fnum(const J &v, const char *what) { return reg::to_float(v, what); }

// Python's min / max of two numbers, keeping the winner's JSON value (int stays int for str())
inline const J &jmin(const J &a, const J &b) { return fnum(b, "min") < fnum(a, "min") ? b : a; }

// ---------------------------------------------------------------- format specs
inline std::string fmt(const char *spec, double x) {
    char buf[512];
    std::snprintf(buf, sizeof(buf), spec, x);
    return buf;
}
inline std::string fmt_g(double x) { return fmt("%g", x); }
inline std::string fmt_0f(double x) { return fmt("%.0f", x); }
// :,.0f  thousands separators on the integer part
inline std::string fmt_commas_0f(double x) {
    std::string s = fmt("%.0f", x);
    if(!std::isfinite(x)) return s;
    std::string sign;
    if(!s.empty() && s[0] == '-') { sign = "-"; s.erase(0, 1); }
    std::string out;
    int n = int(s.size());
    for(int i = 0; i < n; ++i) {
        out += s[i];
        int left = n - 1 - i;
        if(left > 0 && left % 3 == 0) out += ',';
    }
    return sign + out;
}
// str(float) / repr(float)
inline std::string float_str(double x) { return py_str(J(x)); }
inline std::string opt_str(const Opt &x) { return x ? float_str(*x) : "None"; }

inline double py_round(double x, int nd) { return reg::py_round(x, nd); }
inline double py_min(double a, double b) { return reg::py_min(a, b); }
inline double py_max(double a, double b) { return reg::py_max(a, b); }
inline double py_sum(const std::vector<double> &v) { return reg::py_sum(v); }
// round(x) of a float to an int: ties to even
inline long long py_round_int(double x) { return (long long)std::nearbyint(x); }

inline J opt_json(const Opt &x) { return x ? J(*x) : J(); }

// json.dumps(v) with Python's defaults: ', ' and ': ' separators, keys in order, ensure_ascii, NaN / Infinity
inline void dump_compact(std::string &o, const J &v) {
    switch(v.type()) {
    case J::value_t::array: {
        o += '[';
        bool first = true;
        for(const auto &x : v) { if(!first) o += ", "; first = false; dump_compact(o, x); }
        o += ']';
        return;
    }
    case J::value_t::object: {
        o += '{';
        bool first = true;
        for(auto it = v.begin(); it != v.end(); ++it) {
            if(!first) o += ", ";
            first = false;
            reg::dump_string(o, it.key());
            o += ": ";
            dump_compact(o, it.value());
        }
        o += '}';
        return;
    }
    default: reg::dump_value(o, v, 0, false); return;
    }
}
// json.dumps(v, separators=(',', ':'))
inline void dump_tight(std::string &o, const J &v) {
    switch(v.type()) {
    case J::value_t::array: {
        o += '[';
        bool first = true;
        for(const auto &x : v) { if(!first) o += ","; first = false; dump_tight(o, x); }
        o += ']';
        return;
    }
    case J::value_t::object: {
        o += '{';
        bool first = true;
        for(auto it = v.begin(); it != v.end(); ++it) {
            if(!first) o += ",";
            first = false;
            reg::dump_string(o, it.key());
            o += ":";
            dump_tight(o, it.value());
        }
        o += '}';
        return;
    }
    default: reg::dump_value(o, v, 0, false); return;
    }
}
inline std::string dumps_tight(const J &v) {
    std::string o;
    dump_tight(o, v);
    return o;
}
// CPython's float floor division a // b (ZeroDivisionError on b == 0)
inline double py_floordiv(double a, double b) {
    if(b == 0) throw RuleError("ZeroDivisionError: float floor division by zero");
    double mod = std::fmod(a, b), div = (a - mod) / b, q;
    if(mod != 0 && ((b < 0) != (mod < 0))) { div -= 1.0; }
    if(div != 0) { q = std::floor(div); if(div - q > 0.5) q += 1.0; }
    else q = std::copysign(0.0, a / b);
    return q;
}
inline std::string dumps_compact(const J &v) {
    std::string o;
    dump_compact(o, v);
    return o;
}


// Python == of two JSON values: dicts compare without regard to key order, True == 1 == 1.0, NaN != NaN
inline bool py_eq(const J &a, const J &b) {
    auto numlike = [](const J &v) { return v.is_number() || v.is_boolean(); };
    if(numlike(a) && numlike(b)) {
        auto f = [](const J &v) -> long double {
            if(v.is_boolean()) return v.get<bool>() ? 1 : 0;
            if(v.is_number_unsigned()) return (long double)v.get<uint64_t>();
            if(v.is_number_integer()) return (long double)v.get<int64_t>();
            return (long double)v.get<double>();
        };
        return f(a) == f(b);
    }
    if(a.type() != b.type()) return false;
    if(a.is_array()) {
        if(a.size() != b.size()) return false;
        for(size_t i = 0; i < a.size(); i++) if(!py_eq(a[i], b[i])) return false;
        return true;
    }
    if(a.is_object()) {
        if(a.size() != b.size()) return false;
        for(auto it = a.begin(); it != a.end(); ++it) {
            auto f = b.find(it.key());
            if(f == b.end() || !py_eq(it.value(), *f)) return false;
        }
        return true;
    }
    return a == b;
}


// format(x, ',.Nf')
inline std::string fmt_commas(double x, int decimals) {
    std::string s = fmt(("%." + std::to_string(decimals) + "f").c_str(), x);
    if(!std::isfinite(x)) return s;
    std::string sign;
    if(!s.empty() && s[0] == '-') { sign = "-"; s.erase(0, 1); }
    size_t dot = s.find('.');
    std::string ip = dot == std::string::npos ? s : s.substr(0, dot), fp = dot == std::string::npos ? "" : s.substr(dot);
    std::string out;
    int n = int(ip.size());
    for(int i = 0; i < n; ++i) {
        out += ip[i];
        int left = n - 1 - i;
        if(left > 0 && left % 3 == 0) out += ',';
    }
    return sign + out + fp;
}

// repr() of a JSON value as Python prints it (str quotes, True / None, [..], {..})
inline std::string py_repr_str(const std::string &s) {
    bool sq = s.find('\'') != std::string::npos, dq = s.find('"') != std::string::npos;
    char q = (sq && !dq) ? '"' : '\'';
    std::string o(1, q);
    for(unsigned char c : s) {
        if(c == (unsigned char)q || c == '\\') { o += '\\'; o += char(c); }
        else if(c == '\n') o += "\\n";
        else if(c == '\t') o += "\\t";
        else if(c == '\r') o += "\\r";
        else if(c < 0x20 || c == 0x7f) { char b[8]; std::snprintf(b, sizeof b, "\\x%02x", c); o += b; }
        else o += char(c);
    }
    return o + q;
}
inline std::string py_repr(const J &v) {
    if(v.is_string()) return py_repr_str(v.get<std::string>());
    if(v.is_array()) {
        std::string o = "[";
        bool first = true;
        for(const auto &x : v) { if(!first) o += ", "; first = false; o += py_repr(x); }
        return o + "]";
    }
    if(v.is_object()) {
        std::string o = "{";
        bool first = true;
        for(auto it = v.begin(); it != v.end(); ++it) {
            if(!first) o += ", ";
            first = false;
            o += py_repr_str(it.key()) + ": " + py_repr(it.value());
        }
        return o + "}";
    }
    return py_str(v);
}

// list.sort() of CPython for n < 64 (count_run + binary insertion: the exact order even with NaN keys); longer lists
// a stable sort (the same order whenever the keys are totally ordered)
template <class T, class Lt>
void py_sort(std::vector<T> &v, Lt lt) {
    size_t n = v.size();
    if(n < 2) return;
    if(n >= 64) { std::stable_sort(v.begin(), v.end(), lt); return; }
    size_t run = 2;
    if(lt(v[1], v[0])) {
        while(run < n && lt(v[run], v[run - 1])) run++;
        std::reverse(v.begin(), v.begin() + long(run));
    } else {
        while(run < n && !lt(v[run], v[run - 1])) run++;
    }
    for(size_t start = run; start < n; start++) {
        T pivot = v[start];
        size_t l = 0, r = start;
        do {
            size_t p = l + ((r - l) >> 1);
            if(lt(pivot, v[p])) r = p; else l = p + 1;
        } while(l < r);
        for(size_t k = start; k > l; k--) v[k] = v[k - 1];
        v[l] = pivot;
    }
}

}  // namespace otr

#endif
