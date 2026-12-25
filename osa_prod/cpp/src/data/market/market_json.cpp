// SPDX-License-Identifier: GPL-3.0-or-later
#include "market_json.h"

#include <charconv>
#include <cmath>
#include <cstdio>
#include <cstdlib>

namespace osa::market {

std::string py_repr(double x) {
  if(std::isnan(x)) return "nan";
  if(std::isinf(x)) return x > 0 ? "inf" : "-inf";
  if(x == 0) return std::signbit(x) ? "-0.0" : "0.0";
  char buf[64];
  auto r = std::to_chars(buf, buf + sizeof(buf), x, std::chars_format::scientific);   // shortest round trip
  std::string s(buf, r.ptr);
  bool neg = s[0] == '-';
  if(neg) s.erase(0, 1);
  size_t e = s.find('e');
  std::string mant = s.substr(0, e);
  int exp = std::atoi(s.c_str() + e + 1);
  std::string digits;
  for(char ch : mant)
    if(ch != '.') digits += ch;
  std::string out;
  if(exp >= -4 && exp < 16) {
    if(exp >= 0) {
      if(static_cast<int>(digits.size()) <= exp + 1) out = digits + std::string(static_cast<size_t>(exp + 1 - static_cast<int>(digits.size())), '0') + ".0";
      else out = digits.substr(0, static_cast<size_t>(exp) + 1) + "." + digits.substr(static_cast<size_t>(exp) + 1);
    } else {
      out = "0." + std::string(static_cast<size_t>(-exp - 1), '0') + digits;
    }
  } else {
    out = digits.substr(0, 1);
    if(digits.size() > 1) out += "." + digits.substr(1);
    char eb[16];
    std::snprintf(eb, sizeof(eb), "e%c%02d", exp < 0 ? '-' : '+', std::abs(exp));
    out += eb;
  }
  return neg ? "-" + out : out;
}

namespace {
void put_u(std::string &o, unsigned v) {
  char b[8];
  std::snprintf(b, sizeof(b), "\\u%04x", v);
  o += b;
}

void dump(std::string &o, const OJ &v, int indent, int level) {
  auto nl = [&](int lv) {
    if(indent < 0) return;
    o += '\n';
    o.append(static_cast<size_t>(indent * lv), ' ');
  };
  switch(v.type()) {
    case OJ::value_t::null: o += "null"; return;
    case OJ::value_t::boolean: o += v.get<bool>() ? "true" : "false"; return;
    case OJ::value_t::number_integer: o += std::to_string(v.get<long long>()); return;
    case OJ::value_t::number_unsigned: o += std::to_string(v.get<unsigned long long>()); return;
    case OJ::value_t::number_float: {
      double d = v.get<double>();
      if(std::isnan(d)) o += "NaN";
      else if(std::isinf(d)) o += d > 0 ? "Infinity" : "-Infinity";
      else o += py_repr(d);
      return;
    }
    case OJ::value_t::string: o += py_str(v.get_ref<const std::string &>()); return;
    case OJ::value_t::array: {
      if(v.empty()) { o += "[]"; return; }
      o += '[';
      bool first = true;
      for(const auto &x : v) {
        if(!first) o += indent < 0 ? ", " : ",";
        first = false;
        nl(level + 1);
        dump(o, x, indent, level + 1);
      }
      nl(level);
      o += ']';
      return;
    }
    case OJ::value_t::object: {
      if(v.empty()) { o += "{}"; return; }
      o += '{';
      bool first = true;
      for(auto it = v.begin(); it != v.end(); ++it) {
        if(!first) o += indent < 0 ? ", " : ",";
        first = false;
        nl(level + 1);
        o += py_str(it.key());
        o += ": ";
        dump(o, it.value(), indent, level + 1);
      }
      nl(level);
      o += '}';
      return;
    }
    default: o += "null"; return;
  }
}
}  // namespace

std::string py_str(const std::string &s) {
  std::string o = "\"";
  for(size_t i = 0; i < s.size(); i++) {
    unsigned char c = static_cast<unsigned char>(s[i]);
    switch(c) {
      case '"': o += "\\\""; continue;
      case '\\': o += "\\\\"; continue;
      case '\n': o += "\\n"; continue;
      case '\r': o += "\\r"; continue;
      case '\t': o += "\\t"; continue;
      case '\b': o += "\\b"; continue;
      case '\f': o += "\\f"; continue;
      default: break;
    }
    if(c < 0x20) { put_u(o, c); continue; }
    if(c < 0x80) { o += static_cast<char>(c); continue; }
    // UTF-8 -> code point -> \uXXXX (a surrogate pair over U+FFFF); a broken sequence is written as U+FFFD
    unsigned cp = 0;
    int n = c >= 0xf0 ? 3 : c >= 0xe0 ? 2 : c >= 0xc0 ? 1 : -1;
    bool ok = n > 0 && i + static_cast<size_t>(n) < s.size();
    if(ok) {
      cp = c & (0x3f >> n);
      for(int k = 1; k <= n; k++) {
        unsigned char cc = static_cast<unsigned char>(s[i + static_cast<size_t>(k)]);
        if((cc & 0xc0) != 0x80) { ok = false; break; }
        cp = (cp << 6) | (cc & 0x3f);
      }
    }
    if(!ok) { put_u(o, 0xfffd); continue; }
    i += static_cast<size_t>(n);
    if(cp >= 0x10000) {
      cp -= 0x10000;
      put_u(o, 0xd800 + (cp >> 10));
      put_u(o, 0xdc00 + (cp & 0x3ff));
    } else {
      put_u(o, cp);
    }
  }
  return o + "\"";
}

std::string py_dumps(const OJ &v, int indent) {
  std::string o;
  dump(o, v, indent, 0);
  return o;
}

}  // namespace osa::market
