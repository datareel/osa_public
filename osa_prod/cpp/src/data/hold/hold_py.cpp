// SPDX-License-Identifier: GPL-3.0-or-later
#include "hold_py.h"

#include <charconv>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <fstream>
#include <functional>
#include <sstream>

namespace osa::hdata {

std::string py_repr(double v) {
  if(std::isnan(v)) return "nan";
  if(std::isinf(v)) return v > 0 ? "inf" : "-inf";
  if(v == 0) return std::signbit(v) ? "-0.0" : "0.0";
  char buf[64];
  auto r = std::to_chars(buf, buf + sizeof buf, v, std::chars_format::scientific);   // shortest round trip
  std::string sci(buf, r.ptr);
  bool neg = sci[0] == '-';
  if(neg) sci.erase(0, 1);
  size_t e = sci.find('e');
  std::string mant = sci.substr(0, e), dig;
  int exp = std::atoi(sci.c_str() + e + 1);
  for(char c : mant)
    if(c != '.') dig.push_back(c);
  std::string out;
  if(exp >= -4 && exp < 16) {
    if(exp >= 0) {
      if(static_cast<int>(dig.size()) <= exp + 1) out = dig + std::string(static_cast<size_t>(exp + 1) - dig.size(), '0') + ".0";
      else out = dig.substr(0, static_cast<size_t>(exp + 1)) + "." + dig.substr(static_cast<size_t>(exp + 1));
    } else out = "0." + std::string(static_cast<size_t>(-exp - 1), '0') + dig;
  } else {
    char eb[16];
    std::snprintf(eb, sizeof eb, "e%c%02d", exp < 0 ? '-' : '+', std::abs(exp));
    out = dig.substr(0, 1) + (dig.size() > 1 ? "." + dig.substr(1) : "") + eb;
  }
  return (neg ? "-" : "") + out;
}

namespace {
void put_str(std::string &out, const std::string &s) {
  static const char *hex = "0123456789abcdef";
  auto u4 = [&](unsigned v) {
    out += "\\u";
    out += hex[(v >> 12) & 15];
    out += hex[(v >> 8) & 15];
    out += hex[(v >> 4) & 15];
    out += hex[v & 15];
  };
  out += '"';
  for(size_t i = 0; i < s.size();) {
    unsigned char c = static_cast<unsigned char>(s[i]);
    if(c < 0x80) {
      switch(c) {
        case '"': out += "\\\""; break;
        case '\\': out += "\\\\"; break;
        case '\n': out += "\\n"; break;
        case '\r': out += "\\r"; break;
        case '\t': out += "\\t"; break;
        case '\b': out += "\\b"; break;
        case '\f': out += "\\f"; break;
        default:
          if(c < 0x20) u4(c);
          else out += static_cast<char>(c);
      }
      i++;
      continue;
    }
    int n = c >= 0xf0 ? 3 : c >= 0xe0 ? 2 : 1;
    unsigned cp = c & (n == 3 ? 0x07u : n == 2 ? 0x0fu : 0x1fu);
    for(int k = 1; k <= n && i + static_cast<size_t>(k) < s.size(); k++)
      cp = (cp << 6) | (static_cast<unsigned char>(s[i + static_cast<size_t>(k)]) & 0x3fu);
    i += static_cast<size_t>(n) + 1;
    if(cp >= 0x10000) {
      cp -= 0x10000;
      u4(0xd800 + (cp >> 10));
      u4(0xdc00 + (cp & 0x3ff));
    } else u4(cp);
  }
  out += '"';
}

void dump_into(std::string &out, const J &j, int indent, int level) {
  auto nl = [&](int lv) {
    out += '\n';
    out.append(static_cast<size_t>(indent * lv), ' ');
  };
  switch(j.type()) {
    case J::value_t::null: out += "null"; return;
    case J::value_t::boolean: out += j.get<bool>() ? "true" : "false"; return;
    case J::value_t::number_integer: out += std::to_string(j.get<int64_t>()); return;
    case J::value_t::number_unsigned: out += std::to_string(j.get<uint64_t>()); return;
    case J::value_t::number_float: {
      double x = j.get<double>();
      if(std::isnan(x)) out += "NaN";
      else if(std::isinf(x)) out += x > 0 ? "Infinity" : "-Infinity";
      else out += py_repr(x);
      return;
    }
    case J::value_t::string: put_str(out, j.get_ref<const std::string &>()); return;
    case J::value_t::array: {
      if(j.empty()) {
        out += "[]";
        return;
      }
      out += '[';
      bool first = true;
      for(const auto &v : j) {
        if(!first) out += indent >= 0 ? "," : ", ";
        first = false;
        if(indent >= 0) nl(level + 1);
        dump_into(out, v, indent, level + 1);
      }
      if(indent >= 0) nl(level);
      out += ']';
      return;
    }
    case J::value_t::object: {
      if(j.empty()) {
        out += "{}";
        return;
      }
      out += '{';
      bool first = true;
      for(auto it = j.begin(); it != j.end(); ++it) {
        if(!first) out += indent >= 0 ? "," : ", ";
        first = false;
        if(indent >= 0) nl(level + 1);
        put_str(out, it.key());
        out += ": ";
        dump_into(out, it.value(), indent, level + 1);
      }
      if(indent >= 0) nl(level);
      out += '}';
      return;
    }
    default: out += "null"; return;
  }
}
}  // namespace

std::string py_dumps(const J &v, int indent) {
  std::string out;
  dump_into(out, v, indent, 0);
  return out;
}

J py_loads(const std::string &text) {
  std::string t;
  t.reserve(text.size());
  bool in_str = false, escp = false;
  for(size_t i = 0; i < text.size(); i++) {
    char c = text[i];
    if(in_str) {
      t += c;
      if(escp) escp = false;
      else if(c == '\\') escp = true;
      else if(c == '"') in_str = false;
      continue;
    }
    if(c == '"') {
      in_str = true;
      t += c;
      continue;
    }
    if(text.compare(i, 3, "NaN") == 0) {
      t += "\"\\u0000NaN\"";
      i += 2;
      continue;
    }
    if(text.compare(i, 9, "-Infinity") == 0) {
      t += "\"\\u0000-Inf\"";
      i += 8;
      continue;
    }
    if(text.compare(i, 8, "Infinity") == 0) {
      t += "\"\\u0000Inf\"";
      i += 7;
      continue;
    }
    t += c;
  }
  J j = J::parse(t);
  std::function<void(J &)> fix = [&](J &x) {
    if(x.is_string()) {
      const std::string &s = x.get_ref<const std::string &>();
      if(!s.empty() && s[0] == '\0') {
        if(s == std::string("\0NaN", 4)) x = std::nan("");
        else if(s == std::string("\0Inf", 4)) x = INFINITY;
        else if(s == std::string("\0-Inf", 5)) x = -INFINITY;
      }
    } else if(x.is_structured())
      for(auto &y : x) fix(y);
  };
  fix(j);
  return j;
}

std::string py_str(const J &v) {
  if(v.is_null()) return "None";
  if(v.is_boolean()) return v.get<bool>() ? "True" : "False";
  if(v.is_number_integer()) return std::to_string(v.get<long long>());
  if(v.is_number_unsigned()) return std::to_string(v.get<unsigned long long>());
  if(v.is_number_float()) return py_repr(v.get<double>());
  if(v.is_string()) return v.get<std::string>();
  return py_dumps(v);
}

const J &jget(const J &o, const char *k) {
  static const J none;
  if(!o.is_object()) return none;
  auto it = o.find(k);
  return it == o.end() ? none : *it;
}

bool truthy(const J &v) {
  if(v.is_null()) return false;
  if(v.is_boolean()) return v.get<bool>();
  if(v.is_number()) return v.get<double>() != 0;
  if(v.is_string()) return !v.get_ref<const std::string &>().empty();
  return !v.empty();
}

std::string sv(const J &o, const char *k) {
  const J &v = jget(o, k);
  return v.is_string() ? v.get<std::string>() : "";
}

std::optional<double> num(const J &v) {
  double x;
  if(v.is_boolean()) x = v.get<bool>() ? 1.0 : 0.0;
  else if(v.is_number()) x = v.get<double>();
  else if(v.is_string()) {
    std::string t = v.get<std::string>();
    size_t a = t.find_first_not_of(" \t\n"), b = t.find_last_not_of(" \t\n");
    if(a == std::string::npos) return std::nullopt;
    t = t.substr(a, b - a + 1);
    char *end = nullptr;
    x = std::strtod(t.c_str(), &end);
    if(!end || *end) return std::nullopt;
  } else return std::nullopt;
  if(!std::isfinite(x)) return std::nullopt;
  return x;
}

J num_j(const J &v) {
  auto x = num(v);
  return x ? J(*x) : J();
}

J clean_for_json(const J &v) {
  if(v.is_object()) {
    J o = J::object();
    for(auto it = v.begin(); it != v.end(); ++it) o[it.key()] = clean_for_json(it.value());
    return o;
  }
  if(v.is_array()) {
    J a = J::array();
    for(const auto &x : v) a.push_back(clean_for_json(x));
    return a;
  }
  if(v.is_number_float() && !std::isfinite(v.get<double>())) return J();
  return v;
}

std::string fixed(double v, int dec) {
  char b[64];
  std::snprintf(b, sizeof b, "%.*f", dec, v);
  return b;
}

std::string commas(const std::string &f) {
  size_t start = (!f.empty() && (f[0] == '-' || f[0] == '+')) ? 1 : 0, dot = f.find('.');
  if(dot == std::string::npos) dot = f.size();
  std::string ip = f.substr(start, dot - start), o;
  int k = 0;
  for(int i = static_cast<int>(ip.size()) - 1; i >= 0; i--) {
    o.insert(o.begin(), ip[static_cast<size_t>(i)]);
    if(++k % 3 == 0 && i > 0) o.insert(o.begin(), ',');
  }
  return f.substr(0, start) + o + f.substr(dot);
}

std::string pctf(double v, int dec, bool sign) {
  char b[64];
  std::snprintf(b, sizeof b, sign ? "%+.*f%%" : "%.*f%%", dec, v * 100.0);
  return b;
}

std::string gfmt(double v, int prec) {
  char b[64];
  std::snprintf(b, sizeof b, "%.*g", prec, v);
  return b;
}

std::string esc(const std::string &s) {
  std::string o;
  for(char c : s) {
    switch(c) {
      case '&': o += "&amp;"; break;
      case '<': o += "&lt;"; break;
      case '>': o += "&gt;"; break;
      case '"': o += "&quot;"; break;
      case '\'': o += "&#x27;"; break;
      default: o += c;
    }
  }
  return o;
}

double py_round(double x, int n) {
  if(!std::isfinite(x)) return x;
  char buf[64];
  std::snprintf(buf, sizeof buf, "%.*f", n, x);
  return std::strtod(buf, nullptr);
}

std::vector<std::vector<std::string>> csv_rows(const std::string &text) {
  std::vector<std::vector<std::string>> out;
  std::vector<std::string> row;
  std::string f;
  bool q = false, any = false;
  for(size_t i = 0; i < text.size(); i++) {
    char c = text[i];
    if(q) {
      if(c == '"') {
        if(i + 1 < text.size() && text[i + 1] == '"') {
          f += '"';
          i++;
        } else q = false;
      } else f += c;
      continue;
    }
    if(c == '"') {
      q = true;
      any = true;
    } else if(c == ',') {
      row.push_back(f);
      f.clear();
      any = true;
    } else if(c == '\n' || c == '\r') {
      if(c == '\r' && i + 1 < text.size() && text[i + 1] == '\n') i++;
      if(any || !f.empty() || !row.empty()) {
        row.push_back(f);
        out.push_back(row);
      }
      row.clear();
      f.clear();
      any = false;
    } else {
      f += c;
      any = true;
    }
  }
  if(any || !f.empty() || !row.empty()) {
    row.push_back(f);
    out.push_back(row);
  }
  return out;
}

std::string csv_field(const std::string &s, bool only) {
  bool q = s.find_first_of(",\"\n\r") != std::string::npos || (only && s.empty());
  if(!q) return s;
  std::string o = "\"";
  for(char c : s) {
    if(c == '"') o += "\"\"";
    else o += c;
  }
  return o + "\"";
}

bool pandas_xstrtod(const std::string &s, double &out) {
  static double e[309];
  static bool init = false;
  if(!init) {
    for(int i = 0; i <= 308; i++) e[i] = std::strtod(("1e" + std::to_string(i)).c_str(), nullptr);
    init = true;
  }
  const char *p = s.c_str();
  while(*p == ' ' || *p == '\t') p++;
  bool neg = false;
  if(*p == '-') {
    neg = true;
    p++;
  } else if(*p == '+') p++;
  double number = 0.;
  int exponent = 0, num_digits = 0, num_decimals = 0;
  const int max_digits = 17;
  while(*p >= '0' && *p <= '9') {
    if(num_digits < max_digits) {
      number = number * 10. + (*p - '0');
      num_digits++;
    } else ++exponent;
    p++;
  }
  if(*p == '.') {
    p++;
    while(num_digits < max_digits && *p >= '0' && *p <= '9') {
      number = number * 10. + (*p - '0');
      p++;
      num_digits++;
      num_decimals++;
    }
    if(num_digits >= max_digits)
      while(*p >= '0' && *p <= '9') ++p;
    exponent -= num_decimals;
  }
  if(num_digits == 0) return false;
  if(neg) number = -number;
  if(*p == 'e' || *p == 'E') {
    bool en = false;
    ++p;
    if(*p == '-') {
      en = true;
      p++;
    } else if(*p == '+') p++;
    int nd = 0, n = 0;
    while(nd < max_digits && *p >= '0' && *p <= '9') {
      n = n * 10 + (*p - '0');
      nd++;
      p++;
    }
    exponent += en ? -n : n;
    if(nd == 0) p--;
  }
  if(exponent > 308) return false;
  else if(exponent > 0) number *= e[exponent];
  else if(exponent < -308) {
    if(exponent < -616) number = 0.;
    else {
      number /= e[-308 - exponent];
      number /= e[308];
    }
  } else number /= e[-exponent];
  while(*p == ' ' || *p == '\t') p++;
  if(*p) return false;
  out = number;
  return true;
}

bool read_file(const std::string &path, std::string &out) {
  std::ifstream f(path, std::ios::binary);
  if(!f) return false;
  std::stringstream ss;
  ss << f.rdbuf();
  out = ss.str();
  return true;
}

}  // namespace osa::hdata
