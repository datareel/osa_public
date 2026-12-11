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

// reg_py.h: the Python behavior the regression fits depend on, bit for bit
//
// The Python fits (python/osa_sip/osa_sip/regression/) are the reference. What has to match them:
//   json.loads    NaN / Infinity / -Infinity are numbers (learning.jsonl carries NaN features), ints stay
//                 ints, duplicate keys keep their first place and their last value, keys in file order
//   json.dumps    indent=1, sort_keys=True, ensure_ascii: float repr (shortest round trip, exponent below
//                 1e-4 and from 1e16), so a C++ corrections file can be byte for byte the Python one
//   sum()         CPython 3.12+ adds floats with Neumaier's compensated summation, not left to right
//   round(x, n)   correctly rounded, ties to even on the exact binary value (= printf's %.nf)
//   min / max     the first argument unless the second is strictly smaller / larger (NaN stays put)
//   format specs  .0%  +.1%  .1f  +.1f  .2f  .0f  .3f (printf's rounding is CPython's)
//   str.splitlines, truthiness, float(), datetime.fromisoformat
// Built with -ffp-contract=off: a fused multiply-add changes the last bit of an expression.

#ifndef OSA_REG_PY_H
#define OSA_REG_PY_H

#include <algorithm>
#include <charconv>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <ctime>
#include <stdexcept>
#include <string>
#include <utility>
#include <vector>

#include "nlohmann/json.hpp"

namespace reg {

using J = nlohmann::ordered_json;

struct FitError : std::runtime_error {
    using std::runtime_error::runtime_error;
};

// ------------------------------------------------------------------ json.loads
class Parser {
public:
    explicit Parser(const std::string &s) : s_(s) {}
    // Python json.loads: one value, whitespace around it, nothing else (else false)
    bool parse(J &out) {
        try {
            ws();
            out = value(0);
            ws();
            return i_ == s_.size();
        } catch(const std::exception &) {
            return false;
        }
    }

private:
    const std::string &s_;
    size_t i_ = 0;

    [[noreturn]] void fail() { throw std::runtime_error("json"); }
    void ws() {
        while(i_ < s_.size() && (s_[i_] == ' ' || s_[i_] == '\t' || s_[i_] == '\n' || s_[i_] == '\r')) ++i_;
    }
    bool lit(const char *w) {
        size_t n = std::strlen(w);
        if(s_.compare(i_, n, w) == 0) { i_ += n; return true; }
        return false;
    }
    J value(int depth) {
        if(depth > 900) fail();                         // Python's recursion limit, roughly
        if(i_ >= s_.size()) fail();
        char c = s_[i_];
        if(c == '{') return object(depth);
        if(c == '[') return array(depth);
        if(c == '"') return J(string());
        if(lit("null")) return J(nullptr);
        if(lit("true")) return J(true);
        if(lit("false")) return J(false);
        if(lit("NaN")) return J(std::nan(""));
        if(lit("Infinity")) return J(HUGE_VAL);
        if(lit("-Infinity")) return J(-HUGE_VAL);
        if(c == '-' || (c >= '0' && c <= '9')) return number();
        fail();
    }
    J object(int depth) {
        ++i_;
        J o = J::object();
        ws();
        if(i_ < s_.size() && s_[i_] == '}') { ++i_; return o; }
        while(true) {
            ws();
            if(i_ >= s_.size() || s_[i_] != '"') fail();
            std::string k = string();
            ws();
            if(i_ >= s_.size() || s_[i_] != ':') fail();
            ++i_;
            ws();
            o[k] = value(depth + 1);                    // a repeated key: first place, last value (dict)
            ws();
            if(i_ >= s_.size()) fail();
            if(s_[i_] == ',') { ++i_; continue; }
            if(s_[i_] == '}') { ++i_; return o; }
            fail();
        }
    }
    J array(int depth) {
        ++i_;
        J a = J::array();
        ws();
        if(i_ < s_.size() && s_[i_] == ']') { ++i_; return a; }
        while(true) {
            ws();
            a.push_back(value(depth + 1));
            ws();
            if(i_ >= s_.size()) fail();
            if(s_[i_] == ',') { ++i_; continue; }
            if(s_[i_] == ']') { ++i_; return a; }
            fail();
        }
    }
    static void utf8(std::string &o, uint32_t cp) {
        if(cp < 0x80) o += char(cp);
        else if(cp < 0x800) { o += char(0xC0 | (cp >> 6)); o += char(0x80 | (cp & 0x3F)); }
        else if(cp < 0x10000) {
            o += char(0xE0 | (cp >> 12)); o += char(0x80 | ((cp >> 6) & 0x3F)); o += char(0x80 | (cp & 0x3F));
        } else {
            o += char(0xF0 | (cp >> 18)); o += char(0x80 | ((cp >> 12) & 0x3F));
            o += char(0x80 | ((cp >> 6) & 0x3F)); o += char(0x80 | (cp & 0x3F));
        }
    }
    uint32_t hex4() {
        if(i_ + 4 > s_.size()) fail();
        uint32_t v = 0;
        for(int k = 0; k < 4; ++k) {
            char h = s_[i_++];
            v <<= 4;
            if(h >= '0' && h <= '9') v |= uint32_t(h - '0');
            else if(h >= 'a' && h <= 'f') v |= uint32_t(h - 'a' + 10);
            else if(h >= 'A' && h <= 'F') v |= uint32_t(h - 'A' + 10);
            else fail();
        }
        return v;
    }
    std::string string() {
        ++i_;
        std::string o;
        while(true) {
            if(i_ >= s_.size()) fail();
            unsigned char c = (unsigned char)s_[i_];
            if(c == '"') { ++i_; return o; }
            if(c < 0x20) fail();                        // strict: no raw control characters
            if(c != '\\') { o += char(c); ++i_; continue; }
            ++i_;
            if(i_ >= s_.size()) fail();
            char e = s_[i_++];
            switch(e) {
            case '"': o += '"'; break;
            case '\\': o += '\\'; break;
            case '/': o += '/'; break;
            case 'b': o += '\b'; break;
            case 'f': o += '\f'; break;
            case 'n': o += '\n'; break;
            case 'r': o += '\r'; break;
            case 't': o += '\t'; break;
            case 'u': {
                uint32_t cp = hex4();
                if(cp >= 0xD800 && cp <= 0xDBFF && i_ + 6 <= s_.size() && s_[i_] == '\\' && s_[i_ + 1] == 'u') {
                    size_t save = i_;
                    i_ += 2;
                    uint32_t lo = hex4();
                    if(lo >= 0xDC00 && lo <= 0xDFFF) cp = 0x10000 + ((cp - 0xD800) << 10) + (lo - 0xDC00);
                    else i_ = save;
                }
                utf8(o, cp);
                break;
            }
            default: fail();
            }
        }
    }
    J number() {
        size_t st = i_;
        if(s_[i_] == '-') ++i_;
        if(i_ >= s_.size()) fail();
        if(s_[i_] == '0') ++i_;
        else if(s_[i_] >= '1' && s_[i_] <= '9') { while(i_ < s_.size() && isdigit((unsigned char)s_[i_])) ++i_; }
        else fail();
        bool is_float = false;
        if(i_ < s_.size() && s_[i_] == '.' && i_ + 1 < s_.size() && isdigit((unsigned char)s_[i_ + 1])) {
            is_float = true;
            ++i_;
            while(i_ < s_.size() && isdigit((unsigned char)s_[i_])) ++i_;
        }
        if(i_ < s_.size() && (s_[i_] == 'e' || s_[i_] == 'E')) {
            size_t save = i_;
            ++i_;
            if(i_ < s_.size() && (s_[i_] == '+' || s_[i_] == '-')) ++i_;
            if(i_ < s_.size() && isdigit((unsigned char)s_[i_])) {
                is_float = true;
                while(i_ < s_.size() && isdigit((unsigned char)s_[i_])) ++i_;
            } else {
                i_ = save;                              // Python: "1e" is the number 1 then extra data
            }
        }
        std::string t = s_.substr(st, i_ - st);
        if(is_float) return J(std::strtod(t.c_str(), nullptr));
        errno = 0;
        char *end = nullptr;
        long long v = std::strtoll(t.c_str(), &end, 10);
        if(errno == ERANGE) return J(std::strtod(t.c_str(), nullptr));  // past int64: kept as a float (gap)
        return J(int64_t(v));
    }
};

inline bool loads(const std::string &text, J &out) { return Parser(text).parse(out); }

// ------------------------------------------------------------------ float repr / json.dumps
inline std::string float_repr(double v) {
    if(std::isnan(v)) return "nan";
    if(std::isinf(v)) return v > 0 ? "inf" : "-inf";
    char buf[64];
    auto r = std::to_chars(buf, buf + sizeof(buf), v, std::chars_format::scientific);  // shortest round trip
    std::string s(buf, r.ptr);
    std::string sign;
    if(!s.empty() && s[0] == '-') { sign = "-"; s.erase(0, 1); }
    size_t e = s.find('e');
    std::string mant = s.substr(0, e);
    int exp10 = std::atoi(s.c_str() + e + 1);
    std::string digits;
    for(char c : mant) if(c != '.') digits += c;
    while(digits.size() > 1 && digits.back() == '0') digits.pop_back();
    int decpt = exp10 + 1;                              // value = 0.d1d2... x 10^decpt (CPython's view)
    std::string out;
    if(decpt <= -4 || decpt > 16) {                     // CPython format_float_short, repr mode
        out = digits.substr(0, 1);
        if(digits.size() > 1) out += "." + digits.substr(1);
        char eb[16];
        std::snprintf(eb, sizeof(eb), "e%c%02d", exp10 < 0 ? '-' : '+', std::abs(exp10));
        out += eb;
    } else if(decpt <= 0) {
        out = "0." + std::string(size_t(-decpt), '0') + digits;
    } else if(size_t(decpt) >= digits.size()) {
        out = digits + std::string(size_t(decpt) - digits.size(), '0') + ".0";
    } else {
        out = digits.substr(0, size_t(decpt)) + "." + digits.substr(size_t(decpt));
    }
    return sign + out;
}

inline void dump_string(std::string &o, const std::string &s) {
    o += '"';
    size_t i = 0;
    while(i < s.size()) {
        unsigned char c = (unsigned char)s[i];
        uint32_t cp;
        size_t n = 1;
        if(c < 0x80) cp = c;
        else if((c >> 5) == 0x6 && i + 1 < s.size()) { cp = ((c & 0x1F) << 6) | (s[i + 1] & 0x3F); n = 2; }
        else if((c >> 4) == 0xE && i + 2 < s.size()) {
            cp = ((c & 0x0F) << 12) | ((s[i + 1] & 0x3F) << 6) | (s[i + 2] & 0x3F); n = 3;
        } else if((c >> 3) == 0x1E && i + 3 < s.size()) {
            cp = ((c & 0x07) << 18) | ((s[i + 1] & 0x3F) << 12) | ((s[i + 2] & 0x3F) << 6) | (s[i + 3] & 0x3F); n = 4;
        } else cp = 0xFFFD;
        i += n;
        char b[16];
        switch(cp) {
        case '"': o += "\\\""; continue;
        case '\\': o += "\\\\"; continue;
        case '\n': o += "\\n"; continue;
        case '\r': o += "\\r"; continue;
        case '\t': o += "\\t"; continue;
        case '\b': o += "\\b"; continue;
        case '\f': o += "\\f"; continue;
        default: break;
        }
        if(cp < 0x20 || (cp > 0x7E && cp < 0x10000)) {
            if(cp == 0x7F) { o += char(cp); continue; }
            std::snprintf(b, sizeof(b), "\\u%04x", cp);
            o += b;
        } else if(cp >= 0x10000) {
            uint32_t v = cp - 0x10000;
            std::snprintf(b, sizeof(b), "\\u%04x\\u%04x", 0xD800 + (v >> 10), 0xDC00 + (v & 0x3FF));
            o += b;
        } else {
            o += char(cp);
        }
    }
    o += '"';
}

inline void dump_value(std::string &o, const J &v, int level, bool sort_keys) {
    auto nl = [&](int lv) { o += '\n'; o.append(size_t(lv), ' '); };
    switch(v.type()) {
    case J::value_t::null: o += "null"; return;
    case J::value_t::boolean: o += v.get<bool>() ? "true" : "false"; return;
    case J::value_t::number_integer: o += std::to_string(v.get<int64_t>()); return;
    case J::value_t::number_unsigned: o += std::to_string(v.get<uint64_t>()); return;
    case J::value_t::number_float: {
        double d = v.get<double>();
        if(std::isnan(d)) o += "NaN";
        else if(std::isinf(d)) o += d > 0 ? "Infinity" : "-Infinity";
        else o += float_repr(d);
        return;
    }
    case J::value_t::string: dump_string(o, v.get_ref<const std::string &>()); return;
    case J::value_t::array: {
        if(v.empty()) { o += "[]"; return; }
        o += '[';
        bool first = true;
        for(const auto &x : v) {
            if(!first) o += ',';
            first = false;
            nl(level + 1);
            dump_value(o, x, level + 1, sort_keys);
        }
        nl(level);
        o += ']';
        return;
    }
    case J::value_t::object: {
        if(v.empty()) { o += "{}"; return; }
        std::vector<std::pair<std::string, const J *>> items;
        for(auto it = v.begin(); it != v.end(); ++it) items.emplace_back(it.key(), &it.value());
        if(sort_keys) std::stable_sort(items.begin(), items.end(),
                                       [](const auto &a, const auto &b) { return a.first < b.first; });
        o += '{';
        bool first = true;
        for(const auto &kv : items) {
            if(!first) o += ',';
            first = false;
            nl(level + 1);
            dump_string(o, kv.first);
            o += ": ";
            dump_value(o, *kv.second, level + 1, sort_keys);
        }
        nl(level);
        o += '}';
        return;
    }
    default: o += "null"; return;
    }
}

// json.dumps(doc, indent=1, sort_keys=True, default=str)
inline std::string dumps(const J &v) {
    std::string o;
    dump_value(o, v, 0, true);
    return o;
}

// ------------------------------------------------------------------ numbers
// CPython 3.12+ sum() of floats (start 0): Neumaier compensated summation, the compensation added last
inline double py_sum(const std::vector<double> &v) {
    if(v.empty()) return 0.0;
    double f = 0.0 + v[0], c = 0.0;
    for(size_t i = 1; i < v.size(); ++i) {
        double x = v[i];
        double t = f + x;
        if(std::fabs(f) >= std::fabs(x)) c += (f - t) + x;
        else c += (x - t) + f;
        f = t;
    }
    if(c != 0.0 && std::isfinite(c)) f += c;
    return f;
}

struct Opt {                                            // a float or None
    bool has = false;
    double v = 0.0;
    Opt() = default;
    Opt(double x) : has(true), v(x) {}
    explicit operator bool() const { return has; }
};

// store.mean: the known values' average, None without any
inline Opt mean(const std::vector<Opt> &values) {
    std::vector<double> k;
    for(const auto &o : values) if(o.has) k.push_back(o.v);
    if(k.empty()) return Opt();
    return Opt(py_sum(k) / double(k.size()));
}
inline Opt mean(const std::vector<double> &values) {
    if(values.empty()) return Opt();
    return Opt(py_sum(values) / double(values.size()));
}

inline double py_min(double a, double b) { return b < a ? b : a; }
inline double py_max(double a, double b) { return b > a ? b : a; }
inline double clamp(double x, double lo, double hi) { return py_max(lo, py_min(hi, x)); }
inline double shrink(int64_t n, double k) { return n > 0 ? double(n) / (double(n) + k) : 0.0; }

// round(x, nd): CPython rounds the exact binary value, ties to even, as glibc's printf does
inline double py_round(double x, int nd) {
    if(!std::isfinite(x)) return x;
    char buf[512];
    std::snprintf(buf, sizeof(buf), "%.*f", nd, x);
    return std::strtod(buf, nullptr);
}

// pow through a pointer: the compiler must not turn (v - mu) ** 2 into a multiply (libm's pow is Python's)
inline double py_pow(double a, double b) {
    double (*volatile p)(double, double) = std::pow;
    return p(a, b);
}
inline double py_log1p(double a) {
    double (*volatile p)(double) = std::log1p;
    return p(a);
}

// Python truthiness of a JSON value
inline bool truthy(const J &v) {
    switch(v.type()) {
    case J::value_t::null: return false;
    case J::value_t::boolean: return v.get<bool>();
    case J::value_t::number_integer: return v.get<int64_t>() != 0;
    case J::value_t::number_unsigned: return v.get<uint64_t>() != 0;
    case J::value_t::number_float: return v.get<double>() != 0.0;  // NaN is true
    case J::value_t::string: return !v.get_ref<const std::string &>().empty();
    case J::value_t::array:
    case J::value_t::object: return !v.empty();
    default: return false;
    }
}

inline const J &null_json() {
    static const J n;
    return n;
}
// d.get(key) of a dict (None when missing or d is not a dict)
inline const J &get(const J &d, const char *key) {
    if(!d.is_object()) return null_json();
    auto it = d.find(key);
    return it == d.end() ? null_json() : *it;
}
// d[key]: a missing key is Python's KeyError, so the fit fails as the Python fit does
inline const J &req(const J &d, const char *key) {
    if(!d.is_object()) throw FitError(std::string("not a dict reading '") + key + "'");
    auto it = d.find(key);
    if(it == d.end()) throw FitError(std::string("KeyError '") + key + "'");
    return *it;
}
// `x or {}` of a dict value
inline const J &or_obj(const J &v) {
    static const J empty = J::object();
    return truthy(v) ? v : empty;
}

inline bool is_space(unsigned char c) { return c == ' ' || (c >= 9 && c <= 13) || (c >= 0x1C && c <= 0x1F); }

// float(s) of a str: strip, underscores between digits, nan / inf / infinity in any case
inline bool py_float_str(const std::string &raw, double &out) {
    size_t a = 0, b = raw.size();
    while(a < b && is_space((unsigned char)raw[a])) ++a;
    while(b > a && is_space((unsigned char)raw[b - 1])) --b;
    std::string s = raw.substr(a, b - a);
    if(s.empty()) return false;
    std::string t;
    for(size_t i = 0; i < s.size(); ++i) {
        if(s[i] == '_') {
            if(i == 0 || i + 1 >= s.size() || !isdigit((unsigned char)s[i - 1]) || !isdigit((unsigned char)s[i + 1]))
                return false;
            continue;
        }
        t += s[i];
    }
    std::string low;
    for(char c : t) low += char(std::tolower((unsigned char)c));
    std::string body = low;
    double sign = 1.0;
    if(!body.empty() && (body[0] == '+' || body[0] == '-')) { sign = body[0] == '-' ? -1.0 : 1.0; body.erase(0, 1); }
    if(body == "nan") { out = std::copysign(std::nan(""), sign); return true; }
    if(body == "inf" || body == "infinity") { out = sign * HUGE_VAL; return true; }
    for(char c : body) if(!(isdigit((unsigned char)c) || c == '.' || c == 'e' || c == '+' || c == '-')) return false;
    if(body.find_first_of("0123456789") == std::string::npos) return false;
    char *end = nullptr;
    out = std::strtod(t.c_str(), &end);
    return end && *end == '\0';
}

// store.num: float(value), None for what float() refuses and for NaN / inf
inline Opt num(const J &v) {
    double f;
    switch(v.type()) {
    case J::value_t::boolean: f = v.get<bool>() ? 1.0 : 0.0; break;
    case J::value_t::number_integer: f = double(v.get<int64_t>()); break;
    case J::value_t::number_unsigned: f = double(v.get<uint64_t>()); break;
    case J::value_t::number_float: f = v.get<double>(); break;
    case J::value_t::string:
        if(!py_float_str(v.get_ref<const std::string &>(), f)) return Opt();
        break;
    default: return Opt();
    }
    if(std::isnan(f) || std::isinf(f)) return Opt();
    return Opt(f);
}

// float(value) that must work (Python raises otherwise)
inline double to_float(const J &v, const char *what) {
    double f;
    switch(v.type()) {
    case J::value_t::boolean: return v.get<bool>() ? 1.0 : 0.0;
    case J::value_t::number_integer: return double(v.get<int64_t>());
    case J::value_t::number_unsigned: return double(v.get<uint64_t>());
    case J::value_t::number_float: return v.get<double>();
    case J::value_t::string:
        if(py_float_str(v.get_ref<const std::string &>(), f)) return f;
        break;
    default: break;
    }
    throw FitError(std::string("float() of ") + what);
}

// A number as Python compares it (int, float or bool), for `x > WIN` and `x >= 1`
inline double cmp_number(const J &v, const char *what) {
    if(v.is_number() || v.is_boolean()) return to_float(v, what);
    throw FitError(std::string("TypeError: comparing ") + what);
}

// str(value).upper() and str(value) for the values the fits key on (tickers, states)
inline std::string py_str(const J &v) {
    switch(v.type()) {
    case J::value_t::null: return "None";
    case J::value_t::boolean: return v.get<bool>() ? "True" : "False";
    case J::value_t::number_integer: return std::to_string(v.get<int64_t>());
    case J::value_t::number_unsigned: return std::to_string(v.get<uint64_t>());
    case J::value_t::number_float: {
        double d = v.get<double>();
        if(std::isnan(d)) return "nan";
        if(std::isinf(d)) return d > 0 ? "inf" : "-inf";
        return float_repr(d);
    }
    case J::value_t::string: return v.get<std::string>();
    default: return v.dump();                           // a list / dict: not Python's repr (known gap, unused)
    }
}
inline std::string upper(std::string s) {
    for(auto &c : s) if(c >= 'a' && c <= 'z') c = char(c - 'a' + 'A');
    return s;
}
inline std::string lower(std::string s) {
    for(auto &c : s) if(c >= 'A' && c <= 'Z') c = char(c - 'A' + 'a');
    return s;
}
inline std::string capitalize(std::string s) {
    s = lower(s);
    if(!s.empty() && s[0] >= 'a' && s[0] <= 'z') s[0] = char(s[0] - 'a' + 'A');
    return s;
}

// str.splitlines (no ends): \n \r \r\n \v \f \x1c \x1d \x1e, and U+0085 U+2028 U+2029 in UTF-8
inline std::vector<std::string> splitlines(const std::string &t) {
    std::vector<std::string> out;
    std::string cur;
    size_t i = 0;
    bool open = false;
    while(i < t.size()) {
        unsigned char c = (unsigned char)t[i];
        size_t brk = 0;
        if(c == '\r') brk = (i + 1 < t.size() && t[i + 1] == '\n') ? 2 : 1;
        else if(c == '\n' || c == 0x0B || c == 0x0C || c == 0x1C || c == 0x1D || c == 0x1E) brk = 1;
        else if(c == 0xC2 && i + 1 < t.size() && (unsigned char)t[i + 1] == 0x85) brk = 2;
        else if(c == 0xE2 && i + 2 < t.size() && (unsigned char)t[i + 1] == 0x80 &&
                ((unsigned char)t[i + 2] == 0xA8 || (unsigned char)t[i + 2] == 0xA9)) brk = 3;
        if(brk) {
            out.push_back(cur);
            cur.clear();
            open = false;
            i += brk;
        } else {
            cur += char(c);
            open = true;
            ++i;
        }
    }
    if(open) out.push_back(cur);
    return out;
}

// str.strip() for the ASCII whitespace a JSONL line can carry
inline std::string strip(const std::string &s) {
    size_t a = 0, b = s.size();
    while(a < b && is_space((unsigned char)s[a])) ++a;
    while(b > a && is_space((unsigned char)s[b - 1])) --b;
    return s.substr(a, b - a);
}

// ------------------------------------------------------------------ format specs
inline std::string fixed(double x, int prec, bool plus = false) {
    char buf[512];
    std::snprintf(buf, sizeof(buf), plus ? "%+.*f" : "%.*f", prec, x);
    return buf;
}
// f"{x:.N%}": CPython multiplies by 100 (a double multiply) then formats fixed
inline std::string pct(double x, int prec, bool plus = false) { return fixed(x * 100.0, prec, plus) + "%"; }

// ------------------------------------------------------------------ datetime
struct IsoTime {
    int y = 0, mo = 0, d = 0, h = 0, mi = 0, s = 0, us = 0;
    bool has_tz = false;
    int offset = 0;                                     // seconds east of UTC
};

inline bool digits_at(const std::string &s, size_t p, size_t n, int &out) {
    if(p + n > s.size()) return false;
    int v = 0;
    for(size_t k = 0; k < n; ++k) {
        char c = s[p + k];
        if(c < '0' || c > '9') return false;
        v = v * 10 + (c - '0');
    }
    out = v;
    return true;
}
inline int days_in_month(int y, int m) {
    static const int d[] = {31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31};
    if(m == 2 && ((y % 4 == 0 && y % 100 != 0) || y % 400 == 0)) return 29;
    return d[m - 1];
}

// date.fromisoformat of a ledger name: YYYY-MM-DD or YYYYMMDD
inline bool parse_date(const std::string &s, int &y, int &mo, int &d) {
    if(s.size() == 10 && s[4] == '-' && s[7] == '-') {
        if(!digits_at(s, 0, 4, y) || !digits_at(s, 5, 2, mo) || !digits_at(s, 8, 2, d)) return false;
    } else if(s.size() == 8) {
        if(!digits_at(s, 0, 4, y) || !digits_at(s, 4, 2, mo) || !digits_at(s, 6, 2, d)) return false;
    } else {
        return false;
    }
    return y >= 1 && mo >= 1 && mo <= 12 && d >= 1 && d <= days_in_month(y, mo);
}

// datetime.fromisoformat for the stamps the OSA writes: YYYY-MM-DD[<sep>HH[:MM[:SS[.ffffff]]]][Z|+HH:MM[:SS]]
inline bool parse_iso(const std::string &s, IsoTime &t) {
    if(s.size() < 10 || !parse_date(s.substr(0, 10), t.y, t.mo, t.d)) return false;
    if(s.size() == 10) return true;
    size_t p = 11;                                      // any one separator character
    if(!digits_at(s, p, 2, t.h)) return false;
    p += 2;
    auto tz = [&](size_t q) -> bool {
        if(q == s.size()) return true;
        if(s[q] == 'Z') { t.has_tz = true; t.offset = 0; return q + 1 == s.size(); }
        if(s[q] != '+' && s[q] != '-') return false;
        int sign = s[q] == '-' ? -1 : 1, oh, om = 0, os = 0;
        size_t r = q + 1;
        if(!digits_at(s, r, 2, oh)) return false;
        r += 2;
        if(r < s.size()) {
            if(s[r] == ':') ++r;
            if(!digits_at(s, r, 2, om)) return false;
            r += 2;
            if(r < s.size()) {
                if(s[r] == ':') ++r;
                if(!digits_at(s, r, 2, os)) return false;
                r += 2;
            }
        }
        if(r != s.size() || oh > 23 || om > 59 || os > 59) return false;
        t.has_tz = true;
        t.offset = sign * (oh * 3600 + om * 60 + os);
        return true;
    };
    if(p < s.size() && s[p] == ':') {
        if(!digits_at(s, p + 1, 2, t.mi)) return false;
        p += 3;
        if(p < s.size() && s[p] == ':') {
            if(!digits_at(s, p + 1, 2, t.s)) return false;
            p += 3;
            if(p < s.size() && (s[p] == '.' || s[p] == ',')) {
                size_t q = p + 1, n = 0;
                std::string f;
                while(q < s.size() && isdigit((unsigned char)s[q])) { f += s[q]; ++q; ++n; }
                if(n == 0) return false;
                while(f.size() < 6) f += '0';
                t.us = std::atoi(f.substr(0, 6).c_str());
                p = q;
            }
        }
    }
    if(t.h > 23 || t.mi > 59 || t.s > 59) return false;
    return tz(p);
}

// broker.risk.session_of: the stamp's own wall clock time
inline const char *session_of(const IsoTime &t) {
    int m = t.h * 60 + t.mi;
    if(m >= 4 * 60 && m < 9 * 60 + 30) return "pre";
    if(m >= 9 * 60 + 30 && m < 16 * 60) return "regular";
    if(m >= 16 * 60 && m < 20 * 60) return "post";
    return nullptr;
}

inline std::string offset_text(int off) {
    char b[16];
    int a = std::abs(off);
    if(a % 60)
        std::snprintf(b, sizeof(b), "%c%02d:%02d:%02d", off < 0 ? '-' : '+', a / 3600, (a / 60) % 60, a % 60);
    else
        std::snprintf(b, sizeof(b), "%c%02d:%02d", off < 0 ? '-' : '+', a / 3600, (a / 60) % 60);
    return b;
}

// store.stamp_now: aware(now).isoformat(timespec='seconds'); a naive `now` is this machine's local time
inline std::string stamp(const IsoTime *now) {
    struct tm tmv{};
    char b[64];
    if(now && now->has_tz) {
        std::snprintf(b, sizeof(b), "%04d-%02d-%02dT%02d:%02d:%02d", now->y, now->mo, now->d, now->h, now->mi, now->s);
        return std::string(b) + offset_text(now->offset);
    }
    if(now) {
        tmv.tm_year = now->y - 1900; tmv.tm_mon = now->mo - 1; tmv.tm_mday = now->d;
        tmv.tm_hour = now->h; tmv.tm_min = now->mi; tmv.tm_sec = now->s; tmv.tm_isdst = -1;
        time_t tt = mktime(&tmv);
        localtime_r(&tt, &tmv);
    } else {
        time_t tt = time(nullptr);
        localtime_r(&tt, &tmv);
    }
    std::strftime(b, sizeof(b), "%Y-%m-%dT%H:%M:%S", &tmv);
    return std::string(b) + offset_text(int(tmv.tm_gmtoff));
}

// Seconds since the epoch of an aware or naive (local) stamp
inline double epoch_of(const IsoTime &t) {
    struct tm tmv{};
    tmv.tm_year = t.y - 1900; tmv.tm_mon = t.mo - 1; tmv.tm_mday = t.d;
    tmv.tm_hour = t.h; tmv.tm_min = t.mi; tmv.tm_sec = t.s; tmv.tm_isdst = -1;
    if(t.has_tz) return double(timegm(&tmv)) - t.offset + t.us / 1e6;
    return double(mktime(&tmv)) + t.us / 1e6;
}

}  // namespace reg

#endif
