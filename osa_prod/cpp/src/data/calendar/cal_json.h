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

// ----------------------------------------------------------- //
// cal_json.h: the JSON pieces of osa_news_calendar that must match
// the DEV Python byte for byte: json.dumps (sort_keys, the compact
// and the default separators, ensure_ascii, float repr), Python's
// truthiness, float() of a value, round(x, n), str() of a value,
// and the text helpers (Unicode whitespace, html.unescape).
// ----------------------------------------------------------- //
#ifndef OSA_NEWS_CALENDAR_JSON_H
#define OSA_NEWS_CALENDAR_JSON_H

#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <optional>
#include <stdexcept>
#include <string>
#include <vector>

#include <nlohmann/json.hpp>

#include "html_entities.h"

namespace osa::newscal {

using json = nlohmann::json;
using ojson = nlohmann::ordered_json;

// A Python ValueError (a bad page or answer, a bad date): the source fails, the others go on
struct ValueErr : std::runtime_error { using std::runtime_error::runtime_error; };

// ---------------------------------------------------------------- float repr (Python's repr: shortest round trip)
inline std::string py_float(double v) {
  if(std::isnan(v)) return "NaN";
  if(std::isinf(v)) return v > 0 ? "Infinity" : "-Infinity";
  if(v == 0) return std::signbit(v) ? "-0.0" : "0.0";
  char buf[64];
  int prec = 1;
  for(; prec <= 17; prec++) {
    snprintf(buf, sizeof buf, "%.*e", prec - 1, v);
    if(strtod(buf, nullptr) == v) break;
  }
  // buf: [-]d.ddde[+-]XX -> digits and the decimal point position (value = 0.digits x 10^decpt)
  std::string s(buf);
  bool neg = s[0] == '-';
  if(neg) s = s.substr(1);
  size_t e = s.find('e');
  int exp10 = atoi(s.c_str() + e + 1);
  std::string digits;
  for(size_t i = 0; i < e; i++) if(s[i] != '.') digits += s[i];
  while(digits.size() > 1 && digits.back() == '0') digits.pop_back();
  int decpt = exp10 + 1;
  std::string out;
  if(decpt > -4 && decpt <= 16) {
    if(decpt <= 0) out = "0." + std::string(-decpt, '0') + digits;
    else if((size_t)decpt >= digits.size()) out = digits + std::string(decpt - digits.size(), '0') + ".0";
    else out = digits.substr(0, decpt) + "." + digits.substr(decpt);
  } else {
    out = digits.substr(0, 1);
    if(digits.size() > 1) out += "." + digits.substr(1);
    int x = decpt - 1;
    char eb[16];
    snprintf(eb, sizeof eb, "e%c%02d", x < 0 ? '-' : '+', x < 0 ? -x : x);
    out += eb;
  }
  return (neg ? "-" : "") + out;
}

// ---------------------------------------------------------------- json.dumps
inline void utf8_next(const std::string &s, size_t &i, uint32_t &cp) {
  unsigned char c = (unsigned char)s[i];
  int n = c < 0x80 ? 1 : (c >> 5) == 6 ? 2 : (c >> 4) == 14 ? 3 : (c >> 3) == 30 ? 4 : 1;
  if(n == 1 || i + n > s.size()) { cp = c; i += 1; return; }
  cp = n == 2 ? (c & 0x1f) : n == 3 ? (c & 0x0f) : (c & 0x07);
  for(int k = 1; k < n; k++) cp = (cp << 6) | ((unsigned char)s[i + k] & 0x3f);
  i += n;
}

inline std::string py_str_json(const std::string &s) {     // a JSON string, ensure_ascii as Python writes it
  std::string o = "\"";
  char b[16];
  for(size_t i = 0; i < s.size();) {
    uint32_t cp;
    utf8_next(s, i, cp);
    switch(cp) {
      case '"': o += "\\\""; break;
      case '\\': o += "\\\\"; break;
      case '\n': o += "\\n"; break;
      case '\r': o += "\\r"; break;
      case '\t': o += "\\t"; break;
      case '\b': o += "\\b"; break;
      case '\f': o += "\\f"; break;
      default:
        if(cp < 0x20 || (cp > 0x7e && cp != 0x7f)) {
          if(cp >= 0x10000) {
            uint32_t v = cp - 0x10000;
            snprintf(b, sizeof b, "\\u%04x\\u%04x", 0xd800 + (v >> 10), 0xdc00 + (v & 0x3ff));
          } else snprintf(b, sizeof b, "\\u%04x", cp);
          o += b;
        } else o += (char)cp;
    }
  }
  return o + "\"";
}

// json.dumps(v, sort_keys=sorted, separators=compact ? (',', ':') : (', ', ': ')); an ordered_json keeps its
// insertion order (a Python dict without sort_keys), a json is sorted by its std::map
template<class J>
inline void py_dump_to(const J &v, std::string &o, bool compact) {
  const char *item = compact ? "," : ", ", *kv = compact ? ":" : ": ";
  switch(v.type()) {
    case nlohmann::json::value_t::null: o += "null"; break;
    case nlohmann::json::value_t::boolean: o += v.template get<bool>() ? "true" : "false"; break;
    case nlohmann::json::value_t::number_integer: o += std::to_string(v.template get<int64_t>()); break;
    case nlohmann::json::value_t::number_unsigned: o += std::to_string(v.template get<uint64_t>()); break;
    case nlohmann::json::value_t::number_float: o += py_float(v.template get<double>()); break;
    case nlohmann::json::value_t::string: o += py_str_json(v.template get_ref<const std::string &>()); break;
    case nlohmann::json::value_t::array: {
      o += "[";
      bool first = true;
      for(auto &x : v) { if(!first) o += item; first = false; py_dump_to(x, o, compact); }
      o += "]";
      break;
    }
    case nlohmann::json::value_t::object: {
      o += "{";
      bool first = true;
      for(auto it = v.begin(); it != v.end(); ++it) {
        if(!first) o += item;
        first = false;
        o += py_str_json(it.key());
        o += kv;
        py_dump_to(it.value(), o, compact);
      }
      o += "}";
      break;
    }
    default: o += "null";
  }
}
template<class J> inline std::string py_dumps(const J &v, bool compact) { std::string o; py_dump_to(v, o, compact); return o; }

// ---------------------------------------------------------------- Python value helpers
inline bool truthy(const json &v) {
  switch(v.type()) {
    case json::value_t::null: return false;
    case json::value_t::boolean: return v.get<bool>();
    case json::value_t::number_integer: return v.get<int64_t>() != 0;
    case json::value_t::number_unsigned: return v.get<uint64_t>() != 0;
    case json::value_t::number_float: return v.get<double>() != 0;
    case json::value_t::string: return !v.get_ref<const std::string &>().empty();
    case json::value_t::array: case json::value_t::object: return !v.empty();
    default: return false;
  }
}
// d.get(k) (null when missing)
inline json get(const json &d, const char *k) {
  if(!d.is_object()) return nullptr;
  auto it = d.find(k);
  return it == d.end() ? json() : *it;
}
inline json get(const json &d, const std::string &k) { return get(d, k.c_str()); }
// d.get(k, default): the default only when the key is missing
inline json get_or(const json &d, const std::string &k, const json &dflt) {
  if(!d.is_object()) return dflt;
  auto it = d.find(k);
  return it == d.end() ? dflt : *it;
}
inline bool has(const json &d, const std::string &k) { return d.is_object() && d.find(k) != d.end(); }
// v in (None, '')
inline bool none_or_empty(const json &v) { return v.is_null() || (v.is_string() && v.get_ref<const std::string &>().empty()); }
// a string field ('' when missing or not a string); (d.get(k) or '') for a string value
inline std::string sget(const json &d, const std::string &k) {
  json v = get(d, k);
  return v.is_string() ? v.get<std::string>() : std::string();
}
inline bool is_num(const json &v) { return v.is_number(); }
inline double num(const json &v) { return v.get<double>(); }

inline bool py_isspace(uint32_t c) {
  return (c >= 9 && c <= 13) || (c >= 0x1c && c <= 0x20) || c == 0x85 || c == 0xa0 || c == 0x1680 ||
         (c >= 0x2000 && c <= 0x200a) || c == 0x2028 || c == 0x2029 || c == 0x202f || c == 0x205f || c == 0x3000;
}
// the length of the whitespace character at s[i] (0 when none)
inline size_t ws_at(const std::string &s, size_t i) {
  if(i >= s.size()) return 0;
  size_t j = i;
  uint32_t cp;
  utf8_next(s, j, cp);
  return py_isspace(cp) ? j - i : 0;
}
inline size_t skip_ws(const std::string &s, size_t i) { size_t n; while((n = ws_at(s, i))) i += n; return i; }
inline std::string py_strip(const std::string &s) {
  size_t a = skip_ws(s, 0);
  size_t b = a, end = a;
  while(b < s.size()) {
    size_t n = ws_at(s, b);
    if(n) b += n;
    else { uint32_t cp; utf8_next(s, b, cp); end = b; }
  }
  return s.substr(a, end - a);
}
inline std::string ascii_lower(std::string s) { for(auto &c : s) c = (char)std::tolower((unsigned char)c); return s; }
inline std::string ascii_upper(std::string s) { for(auto &c : s) c = (char)std::toupper((unsigned char)c); return s; }
inline bool isdig(char c) { return c >= '0' && c <= '9'; }
inline bool isalpha_a(char c) { return (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z'); }
inline bool starts_with(const std::string &s, const std::string &p, size_t at = 0) { return at <= s.size() && s.size() - at >= p.size() && s.compare(at, p.size(), p) == 0; }
inline bool ends_with(const std::string &s, const std::string &p) { return s.size() >= p.size() && s.compare(s.size() - p.size(), p.size(), p) == 0; }

// bytes decoded as body.decode('utf-8', 'ignore'): invalid UTF-8 sequences dropped
inline std::string utf8_ignore(const std::string &s) {
  std::string o;
  o.reserve(s.size());
  for(size_t i = 0; i < s.size();) {
    unsigned char c = (unsigned char)s[i];
    int n = c < 0x80 ? 1 : (c >= 0xc2 && c <= 0xdf) ? 2 : (c >= 0xe0 && c <= 0xef) ? 3 : (c >= 0xf0 && c <= 0xf4) ? 4 : 0;
    if(n == 0) { i++; continue; }
    if(i + n > s.size()) { i++; continue; }
    bool ok = true;
    for(int k = 1; k < n; k++) if(((unsigned char)s[i + k] & 0xc0) != 0x80) ok = false;
    if(ok && n == 3) {
      unsigned char c1 = (unsigned char)s[i + 1];
      if((c == 0xe0 && c1 < 0xa0) || (c == 0xed && c1 >= 0xa0)) ok = false;
    }
    if(ok && n == 4) {
      unsigned char c1 = (unsigned char)s[i + 1];
      if((c == 0xf0 && c1 < 0x90) || (c == 0xf4 && c1 >= 0x90)) ok = false;
    }
    if(!ok) { i++; continue; }
    o.append(s, i, n);
    i += n;
  }
  return o;
}

inline void utf8_put(std::string &o, uint32_t cp) {
  if(cp < 0x80) o += (char)cp;
  else if(cp < 0x800) { o += (char)(0xc0 | (cp >> 6)); o += (char)(0x80 | (cp & 0x3f)); }
  else if(cp < 0x10000) { o += (char)(0xe0 | (cp >> 12)); o += (char)(0x80 | ((cp >> 6) & 0x3f)); o += (char)(0x80 | (cp & 0x3f)); }
  else { o += (char)(0xf0 | (cp >> 18)); o += (char)(0x80 | ((cp >> 12) & 0x3f)); o += (char)(0x80 | ((cp >> 6) & 0x3f)); o += (char)(0x80 | (cp & 0x3f)); }
}

// ---------------------------------------------------------------- html.unescape (the HTML5 rules)
inline const char *html_entity(const std::string &name) {
  unsigned lo = 0, hi = HTML_ENTITY_COUNT;
  while(lo < hi) {
    unsigned mid = (lo + hi) / 2;
    int c = strcmp(HTML_ENTITIES[mid].name, name.c_str());
    if(c == 0) return HTML_ENTITIES[mid].value;
    if(c < 0) lo = mid + 1; else hi = mid;
  }
  return nullptr;
}

inline std::string html_unescape(const std::string &s) {
  if(s.find('&') == std::string::npos) return s;
  static const uint32_t cp1252[32] = {0x20ac, 0x81, 0x201a, 0x192, 0x201e, 0x2026, 0x2020, 0x2021, 0x2c6, 0x2030, 0x160,
                                      0x2039, 0x152, 0x8d, 0x17d, 0x8f, 0x90, 0x2018, 0x2019, 0x201c, 0x201d, 0x2022,
                                      0x2013, 0x2014, 0x2dc, 0x2122, 0x161, 0x203a, 0x153, 0x9d, 0x17e, 0x178};
  std::string o;
  size_t i = 0;
  while(i < s.size()) {
    if(s[i] != '&') { o += s[i++]; continue; }
    size_t j = i + 1;
    if(j < s.size() && s[j] == '#') {
      size_t k = j + 1;
      bool hex = k < s.size() && (s[k] == 'x' || s[k] == 'X');
      if(hex) k++;
      size_t d0 = k;
      while(k < s.size() && (hex ? std::isxdigit((unsigned char)s[k]) != 0 : isdig(s[k]))) k++;
      if(k > d0) {
        uint64_t num = 0;
        bool big = false;
        for(size_t q = d0; q < k; q++) {
          int dv = isdig(s[q]) ? s[q] - '0' : (std::tolower((unsigned char)s[q]) - 'a' + 10);
          num = num * (hex ? 16 : 10) + dv;
          if(num > 0x10ffffULL) big = true, num = 0x110000ULL;
        }
        if(k < s.size() && s[k] == ';') k++;
        if(big || num > 0x10ffff || (num >= 0xd800 && num <= 0xdfff)) utf8_put(o, 0xfffd);
        else if(num == 0) utf8_put(o, 0xfffd);
        else if(num == 13) o += '\r';
        else if(num >= 0x80 && num <= 0x9f) utf8_put(o, cp1252[num - 0x80]);
        else if((num >= 1 && num <= 8) || num == 11 || (num >= 14 && num <= 31) || num == 127 ||
                (num >= 0xfdd0 && num <= 0xfdef) || (num & 0xfffe) == 0xfffe) { /* invalid code point: '' */ }
        else utf8_put(o, (uint32_t)num);
        i = k;
        continue;
      }
      // '&#' without digits: '#' is not a name character; the '&' stays
      o += '&'; i++;
      continue;
    }
    // a name: 1 to 32 characters other than \t \n \f space < & # ;, then an optional ';'
    size_t k = j;
    int chars = 0;
    std::vector<size_t> ends;          // byte end of each character
    while(k < s.size() && chars < 32) {
      char c = s[k];
      if(c == '\t' || c == '\n' || c == '\f' || c == ' ' || c == '<' || c == '&' || c == '#' || c == ';') break;
      uint32_t cp;
      utf8_next(s, k, cp);
      chars++;
      ends.push_back(k);
    }
    if(chars == 0) { o += '&'; i++; continue; }
    bool semi = k < s.size() && s[k] == ';';
    std::string name = s.substr(j, k - j) + (semi ? ";" : "");
    size_t after = k + (semi ? 1 : 0);
    if(const char *v = html_entity(name)) { o += v; i = after; continue; }
    // the longest matching prefix (range(len(s)-1, 1, -1): lengths len-1 down to 2, counted in characters)
    std::vector<size_t> cend = ends;
    if(semi) cend.push_back(k + 1);
    bool done = false;
    for(int x = (int)cend.size() - 1; x >= 2; x--) {
      std::string pre = s.substr(j, cend[x - 1] - j);
      if(const char *v = html_entity(pre)) {
        o += v;
        o += s.substr(cend[x - 1], after - cend[x - 1]);
        i = after;
        done = true;
        break;
      }
    }
    if(done) continue;
    o += '&';
    o += s.substr(j, after - j);
    i = after;
  }
  return o;
}

// re.sub(r'\s+', ' ', s) on a str (Unicode whitespace)
inline std::string collapse_ws(const std::string &s) {
  std::string o;
  size_t i = 0;
  while(i < s.size()) {
    size_t n = ws_at(s, i);
    if(n) { o += ' '; i = skip_ws(s, i); }
    else { size_t j = i; uint32_t cp; utf8_next(s, j, cp); o.append(s, i, j - i); i = j; }
  }
  return o;
}

// sources._text: tags to spaces, unescape, whitespace runs to one space, stripped
inline std::string html_text(const std::string &fragment) {
  std::string t;
  size_t i = 0;
  while(i < fragment.size()) {
    if(fragment[i] == '<') {
      size_t j = i + 1;
      while(j < fragment.size() && fragment[j] != '>') j++;
      if(j < fragment.size() && j > i + 1) { t += ' '; i = j + 1; continue; }
    }
    t += fragment[i++];
  }
  return py_strip(collapse_ws(html_unescape(t)));
}

// float(v) for sources._num: a number, a bool, or a numeric string; nullopt for None, NaN and anything else
inline std::optional<double> py_num(const json &v) {
  double f;
  if(v.is_boolean()) f = v.get<bool>() ? 1.0 : 0.0;
  else if(v.is_number()) f = v.get<double>();
  else if(v.is_string()) {
    std::string s = py_strip(v.get<std::string>());
    std::string l = ascii_lower(s);
    std::string body = (!l.empty() && (l[0] == '+' || l[0] == '-')) ? l.substr(1) : l;
    if(body == "inf" || body == "infinity") f = (l[0] == '-') ? -INFINITY : INFINITY;
    else if(body == "nan") return std::nullopt;
    else {
      if(s.empty()) return std::nullopt;
      // digits, one '.', an exponent: what Python's float() takes (underscores aside); no hex, no inf spelled out
      size_t i = 0;
      if(s[i] == '+' || s[i] == '-') i++;
      size_t d = 0;
      while(i < s.size() && isdig(s[i])) i++, d++;
      if(i < s.size() && s[i] == '.') { i++; while(i < s.size() && isdig(s[i])) i++, d++; }
      if(d == 0) return std::nullopt;
      if(i < s.size() && (s[i] == 'e' || s[i] == 'E')) {
        size_t e = ++i;
        if(i < s.size() && (s[i] == '+' || s[i] == '-')) i++;
        size_t ed = i;
        while(i < s.size() && isdig(s[i])) i++;
        if(i == ed) { (void)e; return std::nullopt; }
      }
      if(i != s.size()) return std::nullopt;
      f = strtod(s.c_str(), nullptr);
    }
  } else return std::nullopt;
  if(f != f) return std::nullopt;
  return f;
}
inline json num_or_null(std::optional<double> v) { return v ? json(*v) : json(); }

// round(x, n) for a float: the correctly rounded decimal (glibc's printf), read back
inline double py_round(double x, int nd) {
  if(!std::isfinite(x)) return x;
  char buf[512];
  snprintf(buf, sizeof buf, "%.*f", nd, x);
  return strtod(buf, nullptr);
}

// str(v) as an f-string writes it
inline std::string py_strv(const json &v) {
  switch(v.type()) {
    case json::value_t::null: return "None";
    case json::value_t::boolean: return v.get<bool>() ? "True" : "False";
    case json::value_t::number_integer: return std::to_string(v.get<int64_t>());
    case json::value_t::number_unsigned: return std::to_string(v.get<uint64_t>());
    case json::value_t::number_float: {
      double d = v.get<double>();
      if(std::isinf(d)) return d > 0 ? "inf" : "-inf";
      if(std::isnan(d)) return "nan";
      return py_float(d);
    }
    case json::value_t::string: return v.get<std::string>();
    default: return py_dumps(v, false);
  }
}

}  // namespace osa::newscal

#endif
