// SPDX-License-Identifier: GPL-3.0-or-later
#include "lists_common.h"

#include <cctype>

#include <sys/time.h>

#include <algorithm>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <filesystem>

#include "calendar.h"
#include "news_item.h"   // py_float: the one repr(float) of osa_prod

namespace osa::lists {

namespace fs = std::filesystem;

std::string py_float(double v) { return osa::news::py_float(v); }

double py_fsum(const std::vector<double> &v) {
  if(v.empty()) return 0.0;
  double f = 0.0 + v[0], c = 0.0;
  for(size_t i = 1; i < v.size(); ++i) {
    double x = v[i], t = f + x;
    if(std::fabs(f) >= std::fabs(x)) c += (f - t) + x;
    else c += (x - t) + f;
    f = t;
  }
  if(c != 0.0 && std::isfinite(c)) f += c;
  return f;
}

std::string fmt(const char *f, double v) {
  char b[128];
  std::snprintf(b, sizeof b, f, v);
  return b;
}

// round(x, 2): Python rounds the exact binary value half to even, as glibc's printf does; read back
double py_round(double v, int digits) {
  if(!std::isfinite(v)) return v;
  char b[64];
  std::snprintf(b, sizeof b, "%.*f", digits, v);
  return std::strtod(b, nullptr);
}

double py_round2(double v) { return std::isfinite(v) ? std::strtod(fmt("%.2f", v).c_str(), nullptr) : v; }

std::string commas0(double v) {
  std::string s = fmt("%.0f", v), sign;
  if(!s.empty() && s[0] == '-') { sign = "-"; s.erase(0, 1); }
  if(s.find_first_not_of("0123456789") != std::string::npos) return sign + s;   // inf / nan
  std::string o;
  for(size_t i = 0; i < s.size(); i++) {
    if(i && (s.size() - i) % 3 == 0) o += ',';
    o += s[i];
  }
  return sign + o;
}

namespace {
// one UTF-8 code point at i; its length
size_t cp_at(const std::string &s, size_t i, unsigned &cp) {
  unsigned char c = (unsigned char)s[i];
  if(c < 0x80) { cp = c; return 1; }
  int n = c >= 0xf0 ? 3 : c >= 0xe0 ? 2 : 1;
  cp = c & (n == 3 ? 0x07 : n == 2 ? 0x0f : 0x1f);
  for(int k = 1; k <= n && i + k < s.size(); k++) cp = (cp << 6) | ((unsigned char)s[i + k] & 0x3f);
  return (size_t)n + 1;
}
bool py_space(unsigned cp) {   // str.isspace
  return (cp >= 0x09 && cp <= 0x0d) || (cp >= 0x1c && cp <= 0x20) || cp == 0x85 || cp == 0xa0 || cp == 0x1680 ||
         (cp >= 0x2000 && cp <= 0x200a) || cp == 0x2028 || cp == 0x2029 || cp == 0x202f || cp == 0x205f || cp == 0x3000;
}
}  // namespace

std::string py_strip(const std::string &s) {
  std::vector<std::pair<size_t, unsigned>> cps;
  for(size_t i = 0; i < s.size();) {
    unsigned cp;
    size_t n = cp_at(s, i, cp);
    cps.push_back({i, cp});
    i += n;
  }
  size_t a = 0, b = cps.size();
  while(a < b && py_space(cps[a].second)) a++;
  while(b > a && py_space(cps[b - 1].second)) b--;
  if(a == b) return "";
  size_t from = cps[a].first, to = b < cps.size() ? cps[b].first : s.size();
  return s.substr(from, to - from);
}

std::string ascii_upper(std::string s) {
  for(auto &c : s)
    if(c >= 'a' && c <= 'z') c = (char)(c - 32);
  return s;
}

bool ascii_only(const std::string &s) {
  for(unsigned char c : s)
    if(c >= 0x80) return false;
  return true;
}

namespace {
template <class JT>
void dump_to(const JT &v, int indent, int depth, std::string &o) {
  auto nl = [&](int d) {
    o += '\n';
    o.append((size_t)(indent * d), ' ');
  };
  if(v.is_object()) {
    if(v.empty()) { o += "{}"; return; }
    o += '{';
    bool first = true;
    for(auto it = v.begin(); it != v.end(); ++it) {
      if(!first) o += indent >= 0 ? "," : ", ";
      first = false;
      if(indent >= 0) nl(depth + 1);
      o += JT(it.key()).dump(-1, ' ', true, JT::error_handler_t::replace);
      o += ": ";
      dump_to(it.value(), indent, depth + 1, o);
    }
    if(indent >= 0) nl(depth);
    o += '}';
  } else if(v.is_array()) {
    if(v.empty()) { o += "[]"; return; }
    o += '[';
    for(size_t i = 0; i < v.size(); i++) {
      if(i) o += indent >= 0 ? "," : ", ";
      if(indent >= 0) nl(depth + 1);
      dump_to(v[i], indent, depth + 1, o);
    }
    if(indent >= 0) nl(depth);
    o += ']';
  } else if(v.is_number_float()) {
    o += py_float(v.template get<double>());
  } else if(v.is_boolean()) {
    o += v.template get<bool>() ? "true" : "false";
  } else if(v.is_null()) {
    o += "null";
  } else {
    o += v.dump(-1, ' ', true, JT::error_handler_t::replace);   // ints, strings (ensure_ascii, lower-case hex)
  }
}
}  // namespace

std::string py_dumps(const J &v, int indent) {
  std::string o;
  dump_to(v, indent, 0, o);
  return o;
}

std::string py_dumps_ordered(const OJ &v, int indent) {
  std::string o;
  dump_to(v, indent, 0, o);
  return o;
}

int Csv::col(const std::string &name) const {
  for(size_t i = 0; i < header.size(); i++)
    if(header[i] == name) return (int)i;
  return -1;
}

std::string Csv::cell(size_t r, int c) const {
  if(c < 0 || r >= rows.size() || (size_t)c >= rows[r].size()) return "";
  return rows[r][(size_t)c];
}

Csv parse_csv(const std::string &text) {
  std::vector<std::vector<std::string>> all;
  std::vector<std::string> rec;
  std::string f;
  bool q = false, field = false;
  auto end_row = [&]() {
    if(field || !rec.empty()) {
      rec.push_back(f);
      all.push_back(rec);
    }
    rec.clear();
    f.clear();
    field = false;
  };
  for(size_t i = 0; i < text.size(); i++) {
    char c = text[i];
    if(q) {
      if(c == '"') {
        if(i + 1 < text.size() && text[i + 1] == '"') { f += '"'; i++; }
        else q = false;
      } else f += c;
      continue;
    }
    if(c == '"' && f.empty()) { q = true; field = true; }
    else if(c == ',') { rec.push_back(f); f.clear(); field = true; }
    else if(c == '\n' || c == '\r') {
      if(c == '\r' && i + 1 < text.size() && text[i + 1] == '\n') i++;
      end_row();
    } else { f += c; field = true; }
  }
  end_row();
  Csv out;
  if(all.empty()) return out;
  out.header = all[0];
  out.rows.assign(all.begin() + 1, all.end());
  return out;
}

bool parse_float_text(const std::string &s, double &out) {
  std::string t = py_strip(s);
  if(t.empty()) return false;
  char *end = nullptr;
  double x = std::strtod(t.c_str(), &end);
  if(end != t.c_str() + t.size() || !std::isfinite(x)) return false;
  out = x;
  return true;
}

namespace {
bool num_field(const J &j, const char *k, double &x) {
  if(!j.contains(k)) return false;
  const J &v = j[k];
  if(!v.is_number()) return false;
  x = v.template get<double>();
  return std::isfinite(x);
}
}  // namespace

BarsBySymbol bars_from_lines(const std::string &text) {
  BarsBySymbol out;
  size_t a = 0;
  while(a < text.size()) {
    size_t b = text.find('\n', a);
    if(b == std::string::npos) b = text.size();
    std::string line = text.substr(a, b - a);
    a = b + 1;
    if(py_strip(line).empty()) continue;
    J j = J::parse(line, nullptr, false);
    if(j.is_discarded() || !j.is_object() || j.value("k", "") != "d" || !j.contains("s") || !j["s"].is_string()) continue;
    std::string s = j["s"].get<std::string>();
    if(s.empty() || !j.contains("d") || !j["d"].is_string()) continue;
    DailyBar bar;
    bar.day = j["d"].get<std::string>();
    if(!num_field(j, "o", bar.o) || !num_field(j, "h", bar.h) || !num_field(j, "l", bar.l) || !num_field(j, "c", bar.c) ||
       !num_field(j, "v", bar.v))
      continue;
    out[s].push_back(bar);
  }
  for(auto &kv : out)
    std::stable_sort(kv.second.begin(), kv.second.end(), [](const DailyBar &x, const DailyBar &y) { return x.day < y.day; });
  return out;
}

std::string bars_to_lines(const BarsBySymbol &bars) {
  std::string o;
  for(auto &kv : bars)
    for(auto &b : kv.second) {
      o += "{\"k\": \"d\", \"s\": " + J(kv.first).dump() + ", \"d\": " + J(b.day).dump() + ", \"o\": " + py_float(b.o) +
           ", \"h\": " + py_float(b.h) + ", \"l\": " + py_float(b.l) + ", \"c\": " + py_float(b.c) + ", \"v\": " +
           py_float(b.v) + "}\n";
    }
  return o;
}

std::string newest_profile_table(const std::string &osa_data) {
  std::error_code ec;
  std::vector<std::string> files;
  for(auto &e : fs::directory_iterator(fs::path(osa_data) / "var" / "stock_market_data", ec)) {
    std::string n = e.path().filename().string();
    if(n.rfind("finvizelite_profile_stock_table_", 0) == 0 && n.size() > 4 && n.compare(n.size() - 4, 4, ".csv") == 0)
      files.push_back(e.path().string());
  }
  if(files.empty()) return "";
  std::sort(files.begin(), files.end());
  return files.back();
}

std::map<std::string, ProfileRow> read_profile_table(const std::string &path) {
  std::map<std::string, ProfileRow> out;
  std::string text;
  if(path.empty() || !read_text(path, text)) return out;
  Csv t = parse_csv(text);
  int tc = t.col("Ticker"), cc = t.col("Company"), mc = t.col("Market Cap");
  if(tc < 0) return out;
  for(size_t r = 0; r < t.rows.size(); r++) {
    std::string tk = ascii_upper(py_strip(t.cell(r, tc)));
    if(tk.empty()) continue;
    ProfileRow row;
    row.company = t.cell(r, cc);
    double cap;
    if(mc >= 0 && parse_float_text(t.cell(r, mc), cap)) row.market_cap = cap;
    out[tk] = row;
  }
  return out;
}

bool parse_iso_time(const std::string &text, IsoTime &out) {
  cal::Date d;
  if(text.size() < 10 || !cal::parse_date(text.substr(0, 10), d)) return false;
  out = IsoTime();
  long long secs = 0;
  size_t i = 10;
  auto two = [&](int &v) {
    if(i + 2 > text.size() || !std::isdigit((unsigned char)text[i]) || !std::isdigit((unsigned char)text[i + 1])) return false;
    v = (text[i] - '0') * 10 + (text[i + 1] - '0');
    i += 2;
    return true;
  };
  if(i < text.size()) {
    if(text[i] != 'T' && text[i] != ' ') return false;
    i++;
    int hh = 0, mm = 0, ss = 0;
    if(!two(hh)) return false;
    if(i < text.size() && text[i] == ':') {
      i++;
      if(!two(mm)) return false;
      if(i < text.size() && text[i] == ':') {
        i++;
        if(!two(ss)) return false;
        if(i < text.size() && (text[i] == '.' || text[i] == ',')) {
          size_t j = i + 1;
          while(j < text.size() && std::isdigit((unsigned char)text[j])) j++;
          if(j == i + 1) return false;
          i = j;
        }
      }
    }
    if(hh > 23 || mm > 59 || ss > 59) return false;
    secs = hh * 3600 + mm * 60 + ss;
    if(i < text.size()) {
      if(text[i] == 'Z' && i + 1 == text.size()) {
        out.aware = true;
      } else if(text[i] == '+' || text[i] == '-') {
        int sign = text[i] == '-' ? -1 : 1, oh = 0, om = 0;
        i++;
        if(!two(oh)) return false;
        if(i < text.size() && text[i] == ':') i++;
        if(i < text.size() && !two(om)) return false;
        if(i != text.size() || oh > 23 || om > 59) return false;
        out.aware = true;
        out.offset = sign * (oh * 3600LL + om * 60LL);
      } else return false;
    }
  }
  out.wall = (long long)cal::days_from_civil(d) * 86400 + secs;
  return true;
}

std::string generated_iso(Ts t) {
  int off = cal::et_offset(t);
  char b[16];
  std::snprintf(b, sizeof b, "%c%02d:%02d", off < 0 ? '-' : '+', std::abs(off) / 3600, std::abs(off) % 3600 / 60);
  return cal::et_iso(t) + b;
}

double now_epoch() {
  struct timeval tv;
  gettimeofday(&tv, nullptr);
  return (double)((long long)tv.tv_sec * 1000000LL + tv.tv_usec) / 1e6;
}

}  // namespace osa::lists
