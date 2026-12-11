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

// pyjson.h: Path(p).read_text() + json.loads(...) exactly as CPython 3.12 does them, errors included.
//
// Some trader files record why a file could not be read (human.py: "unreadable (Expecting ',' delimiter: line 1
// column 50 (char 49))" goes into the ledger), so the C++ trader reads them with the same decoder: strict UTF-8 with
// Python's UnicodeDecodeError text, the json module's scanner (NaN / Infinity, any number, lone surrogates, last
// duplicate key wins in the first key's place) and its JSONDecodeError text, and OSError text ("[Errno 2] No such
// file or directory: '...'"). Tests: python/osa_sip/tests/test_trader_human_cpp.py fuzzes it against json.loads.

#ifndef OSA_TRADER_PYJSON_H
#define OSA_TRADER_PYJSON_H

#include <cerrno>
#include <cmath>
#include <cstdio>
#include <cstring>
#include <string>
#include <vector>

#include "trader_py.h"

namespace otr {
namespace pyjson {

struct PyError : std::runtime_error {
    std::string kind;               // OSError | UnicodeDecodeError | JSONDecodeError
    PyError(const std::string &k, const std::string &m) : std::runtime_error(m), kind(k) {}
};

inline std::string hex2(unsigned v) { char b[8]; std::snprintf(b, sizeof b, "0x%02x", v & 0xff); return b; }

// bytes.decode('utf-8') (strict): code points, or PyError with Python's message
inline std::vector<char32_t> decode_utf8(const std::string &in) {
    std::vector<char32_t> out;
    const unsigned char *s = (const unsigned char *)in.data();
    size_t n = in.size(), i = 0;
    auto fail = [&](size_t a, size_t b, const char *why) {
        std::string m = "'utf-8' codec can't decode ";
        if(b == a) m += "byte " + hex2(s[a]) + " in position " + std::to_string(a);
        else m += "bytes in position " + std::to_string(a) + "-" + std::to_string(b);
        throw PyError("UnicodeDecodeError", m + ": " + why);
    };
    while(i < n) {
        unsigned char c = s[i];
        if(c < 0x80) { out.push_back(c); i++; continue; }
        int need;
        unsigned char lo = 0x80, hi = 0xBF;
        if(c >= 0xC2 && c <= 0xDF) need = 1;
        else if(c == 0xE0) { need = 2; lo = 0xA0; }
        else if(c >= 0xE1 && c <= 0xEC) need = 2;
        else if(c == 0xED) { need = 2; hi = 0x9F; }
        else if(c >= 0xEE && c <= 0xEF) need = 2;
        else if(c == 0xF0) { need = 3; lo = 0x90; }
        else if(c >= 0xF1 && c <= 0xF3) need = 3;
        else if(c == 0xF4) { need = 3; hi = 0x8F; }
        else fail(i, i, "invalid start byte");
        char32_t cp = c & (need == 1 ? 0x1F : need == 2 ? 0x0F : 0x07);
        size_t j = i + 1;
        for(int k = 0; k < need; k++, j++) {
            if(j >= n) fail(i, j - 1, "unexpected end of data");
            unsigned char d = s[j];
            if(d < (k == 0 ? lo : 0x80) || d > (k == 0 ? hi : 0xBF)) fail(i, j - 1, "invalid continuation byte");
            cp = (cp << 6) | (d & 0x3F);
        }
        out.push_back(cp);
        i = j;
    }
    return out;
}

// a code point as UTF-8 (a lone surrogate as its 3 bytes, as Python's surrogatepass would)
inline void put_utf8(std::string &o, char32_t c) {
    if(c < 0x80) o += char(c);
    else if(c < 0x800) { o += char(0xC0 | (c >> 6)); o += char(0x80 | (c & 0x3F)); }
    else if(c < 0x10000) { o += char(0xE0 | (c >> 12)); o += char(0x80 | ((c >> 6) & 0x3F)); o += char(0x80 | (c & 0x3F)); }
    else { o += char(0xF0 | (c >> 18)); o += char(0x80 | ((c >> 12) & 0x3F)); o += char(0x80 | ((c >> 6) & 0x3F)); o += char(0x80 | (c & 0x3F)); }
}

// str.upper() of UTF-8 text: ASCII, Latin-1, Latin Extended-A, Greek and Cyrillic letters (tickers are ASCII; the
// rest keeps a stray accented key the same as Python's)
inline std::string py_upper(const std::string &text) {
    std::vector<char32_t> cps;
    try { cps = decode_utf8(text); } catch(const PyError &) { return text; }
    std::string o;
    for(char32_t c : cps) {
        if(c >= 'a' && c <= 'z') c -= 32;
        else if(c == 0xDF) { o += "SS"; continue; }
        else if(c == 0xB5) c = 0x39C;
        else if(c >= 0xE0 && c <= 0xFE && c != 0xF7) c -= 32;
        else if(c == 0xFF) c = 0x178;
        else if(c == 0x131) c = 'I';
        else if(c == 0x17F) c = 'S';
        else if(c == 0x149) { o += "\xCA\xBCN"; continue; }
        else if((c >= 0x139 && c <= 0x148) || (c >= 0x179 && c <= 0x17E)) { if(c % 2 == 0) c -= 1; }
        else if(c >= 0x100 && c <= 0x177 && c != 0x138) { if(c % 2 == 1) c -= 1; }
        else if(c == 0x3C2) c = 0x3A3;
        else if(c >= 0x3B1 && c <= 0x3C9) c -= 32;
        else if(c >= 0x430 && c <= 0x44F) c -= 32;
        else if(c >= 0x450 && c <= 0x45F) c -= 80;
        put_utf8(o, c);
    }
    return o;
}

class Decoder {
public:
    explicit Decoder(const std::vector<char32_t> &doc) : s_(doc), n_(doc.size()) {}

    J loads() {
        if(n_ && s_[0] == 0xFEFF) err("Unexpected UTF-8 BOM (decode using utf-8-sig)", 0);
        size_t i = ws(0);
        J v;
        size_t end;
        if(!scan(i, v, end)) err("Expecting value", end);
        end = ws(end);
        if(end != n_) err("Extra data", end);
        return v;
    }

private:
    const std::vector<char32_t> &s_;
    size_t n_;

    [[noreturn]] void err(const std::string &msg, size_t pos) const {
        size_t line = 1, last_nl = std::string::npos;
        for(size_t k = 0; k < pos && k < n_; k++) if(s_[k] == '\n') { line++; last_nl = k; }
        size_t col = last_nl == std::string::npos ? pos + 1 : pos - last_nl;
        throw PyError("JSONDecodeError", msg + ": line " + std::to_string(line) + " column " + std::to_string(col) +
                                             " (char " + std::to_string(pos) + ")");
    }
    size_t ws(size_t i) const {
        while(i < n_ && (s_[i] == ' ' || s_[i] == '\t' || s_[i] == '\n' || s_[i] == '\r')) i++;
        return i;
    }
    bool lit(size_t i, const char *w) const {
        size_t L = std::strlen(w);
        if(i + L > n_) return false;
        for(size_t k = 0; k < L; k++) if(s_[i + k] != (char32_t)(unsigned char)w[k]) return false;
        return true;
    }

    // scan_once: false = StopIteration(stop) (no value at i)
    bool scan(size_t i, J &v, size_t &end) {
        if(i >= n_) { end = i; return false; }
        char32_t c = s_[i];
        if(c == '"') { std::string t; end = str(i + 1, t); v = t; return true; }
        if(c == '{') { obj(i + 1, v, end); return true; }
        if(c == '[') { arr(i + 1, v, end); return true; }
        if(c == 'n' && lit(i, "null")) { v = nullptr; end = i + 4; return true; }
        if(c == 't' && lit(i, "true")) { v = true; end = i + 4; return true; }
        if(c == 'f' && lit(i, "false")) { v = false; end = i + 5; return true; }
        if(c == 'N' && lit(i, "NaN")) { v = std::numeric_limits<double>::quiet_NaN(); end = i + 3; return true; }
        if(c == 'I' && lit(i, "Infinity")) { v = HUGE_VAL; end = i + 8; return true; }
        if(c == '-' && lit(i, "-Infinity")) { v = -HUGE_VAL; end = i + 9; return true; }
        return number(i, v, end);
    }

    bool number(size_t i, J &v, size_t &end) {
        size_t k = i;
        if(k < n_ && s_[k] == '-') k++;
        if(k >= n_ || s_[k] < '0' || s_[k] > '9') { end = i; return false; }
        if(s_[k] == '0') k++;
        else while(k < n_ && s_[k] >= '0' && s_[k] <= '9') k++;
        bool is_float = false;
        if(k + 1 < n_ && s_[k] == '.' && s_[k + 1] >= '0' && s_[k + 1] <= '9') {
            k += 2;
            while(k < n_ && s_[k] >= '0' && s_[k] <= '9') k++;
            is_float = true;
        }
        if(k < n_ && (s_[k] == 'e' || s_[k] == 'E')) {
            size_t e = k + 1;
            if(e < n_ && (s_[e] == '+' || s_[e] == '-')) e++;
            if(e < n_ && s_[e] >= '0' && s_[e] <= '9') {
                while(e < n_ && s_[e] >= '0' && s_[e] <= '9') e++;
                k = e;
                is_float = true;
            }
        }
        std::string text;
        for(size_t x = i; x < k; x++) text += char(s_[x]);
        end = k;
        if(is_float) { v = std::strtod(text.c_str(), nullptr); return true; }
        errno = 0;
        long long ll = std::strtoll(text.c_str(), nullptr, 10);
        if(errno == 0) { v = ll; return true; }
        errno = 0;
        unsigned long long ull = std::strtoull(text.c_str(), nullptr, 10);
        if(errno == 0 && text[0] != '-') { v = ull; return true; }
        v = std::strtod(text.c_str(), nullptr);         // beyond 64 bits: Python keeps the int exactly
        return true;
    }

    // scanstring from just after the opening quote: the end (after the closing quote)
    size_t str(size_t i, std::string &out) {
        size_t begin = i - 1;
        while(true) {
            if(i >= n_) err("Unterminated string starting at", begin);
            char32_t c = s_[i];
            if(c == '"') return i + 1;
            if(c < 0x20) err("Invalid control character at", i);
            if(c != '\\') { put_utf8(out, c); i++; continue; }
            i++;
            if(i >= n_) err("Unterminated string starting at", begin);
            c = s_[i];
            if(c != 'u') {
                char32_t r;
                switch(c) {
                case '"': r = '"'; break;
                case '\\': r = '\\'; break;
                case '/': r = '/'; break;
                case 'b': r = '\b'; break;
                case 'f': r = '\f'; break;
                case 'n': r = '\n'; break;
                case 'r': r = '\r'; break;
                case 't': r = '\t'; break;
                default: err("Invalid \\escape", i - 1);
                }
                put_utf8(out, r);
                i++;
                continue;
            }
            char32_t u;
            if(!hex4(i + 1, u)) err("Invalid \\uXXXX escape", i);
            size_t next = i + 5;
            if(u >= 0xD800 && u <= 0xDBFF && next + 6 < n_ && s_[next] == '\\' && s_[next + 1] == 'u') {
                char32_t u2;
                if(!hex4(next + 2, u2)) err("Invalid \\uXXXX escape", next + 1);
                if(u2 >= 0xDC00 && u2 <= 0xDFFF) {
                    u = 0x10000 + (((u - 0xD800) << 10) | (u2 - 0xDC00));
                    next += 6;
                }
            }
            put_utf8(out, u);
            i = next;
        }
    }
    // four hex digits at p (and a character after them, as the C scanner needs: end >= len refuses)
    bool hex4(size_t p, char32_t &u) const {
        if(p + 4 >= n_) return false;
        u = 0;
        for(size_t k = p; k < p + 4; k++) {
            char32_t c = s_[k];
            int d = (c >= '0' && c <= '9') ? int(c - '0') : (c >= 'a' && c <= 'f') ? int(c - 'a' + 10)
                  : (c >= 'A' && c <= 'F') ? int(c - 'A' + 10) : -1;
            if(d < 0) return false;
            u = (u << 4) | char32_t(d);
        }
        return true;
    }

    void obj(size_t i, J &v, size_t &end) {
        v = J::object();
        i = ws(i);
        if(i < n_ && s_[i] == '}') { end = i + 1; return; }
        while(true) {
            if(i >= n_ || s_[i] != '"') err("Expecting property name enclosed in double quotes", i);
            std::string key;
            i = str(i + 1, key);
            i = ws(i);
            if(i >= n_ || s_[i] != ':') err("Expecting ':' delimiter", i);
            i = ws(i + 1);
            J val;
            size_t e;
            if(!scan(i, val, e)) err("Expecting value", e);
            v[key] = val;
            i = ws(e);
            if(i < n_ && s_[i] == '}') { end = i + 1; return; }
            if(i >= n_ || s_[i] != ',') err("Expecting ',' delimiter", i);
            i = ws(i + 1);
        }
    }

    void arr(size_t i, J &v, size_t &end) {
        v = J::array();
        i = ws(i);
        if(i < n_ && s_[i] == ']') { end = i + 1; return; }
        while(true) {
            J val;
            size_t e;
            if(!scan(i, val, e)) err("Expecting value", e);
            v.push_back(val);
            i = ws(e);
            if(i < n_ && s_[i] == ']') { end = i + 1; return; }
            if(i >= n_ || s_[i] != ',') err("Expecting ',' delimiter", i);
            i = ws(i + 1);
        }
    }
};

// json.loads(text) of UTF-8 bytes (decoded strictly first, as read_text() does)
inline J loads(const std::string &bytes) {
    auto doc = decode_utf8(bytes);
    return Decoder(doc).loads();
}

// repr() of a str path (ASCII paths: single quotes unless the text has one and no double quote)
inline std::string py_repr(const std::string &s) {
    bool sq = s.find('\'') != std::string::npos, dq = s.find('"') != std::string::npos;
    char q = (sq && !dq) ? '"' : '\'';
    std::string o(1, q);
    for(char c : s) {
        if(c == q || c == '\\') { o += '\\'; o += c; }
        else if(c == '\n') o += "\\n";
        else if(c == '\t') o += "\\t";
        else if(c == '\r') o += "\\r";
        else o += c;
    }
    return o + q;
}

// Path(p).read_text(): the bytes, or PyError OSError "[Errno N] <strerror>: '<path>'"
inline std::string read_bytes(const std::string &path) {
    FILE *f = std::fopen(path.c_str(), "rb");
    if(!f) {
        int e = errno;
        throw PyError("OSError", "[Errno " + std::to_string(e) + "] " + std::strerror(e) + ": " + py_repr(path));
    }
    std::string out;
    char buf[65536];
    size_t n;
    while((n = std::fread(buf, 1, sizeof buf, f)) > 0) out.append(buf, n);
    bool bad = std::ferror(f);
    int e = errno;
    std::fclose(f);
    if(bad) throw PyError("OSError", "[Errno " + std::to_string(e) + "] " + std::strerror(e));
    return out;
}

inline J read_json(const std::string &path) { return loads(read_bytes(path)); }

}  // namespace pyjson
}  // namespace otr

#endif
