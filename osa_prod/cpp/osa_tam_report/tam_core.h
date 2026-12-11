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

// tam_core.h: what the OSA TAM detailed reports (osa_public python/osa_tam) need from pandas and Python, in C++:
// pd.read_csv's column types (keep_default_na=False, na_values=['']: only an empty cell is missing), the frame as
// records, json.dumps(ensure_ascii=False) and the htmlkit helpers (badges, meters, the include fragment and the
// stand-alone page) with osa_tam's own text (tam_text.h, generated from the Python by gen_tam_text.py).
//
// NOTICE: Rules based estimate from public market data. It is not financial advice.

#ifndef OSA_TAM_CORE_H
#define OSA_TAM_CORE_H

#include <algorithm>
#include <map>
#include <set>
#include <vector>

#include "hold_fmt.h"
#include "hold_universe.h"
#include "tam_text.h"

namespace tam {

using hold::J;
namespace fs = std::filesystem;
using hold::esc;
using hold::fixed;
using hold::commas;
using hold::num;
using hold::py_repr;
using hold::py_str;
using hold::jget;

inline std::string stylesheet_text() { std::string s; for(const char **p = STYLESHEET_PARTS; *p; p++) s += *p; return s; }

// ---- a frame with pandas' column types
enum class Kind { INT, FLT, BOOL, OBJ };
struct Frame {
  std::vector<std::string> cols;
  std::vector<Kind> kind;
  std::vector<J> rows;           // objects keyed by column; a missing cell: null (NaN for a FLT column)
  bool has(const std::string &c) const { return std::find(cols.begin(), cols.end(), c) != cols.end(); }
  int index(const std::string &c) const { auto it = std::find(cols.begin(), cols.end(), c); return it == cols.end() ? -1 : (int)(it - cols.begin()); }
};

// pandas' C parser: an int64 column has only integers (an empty cell makes it float64)
inline bool parse_int(const std::string &s, long long &out) {
  if(s.empty()) return false;
  size_t i = 0;
  std::string t = s;
  // the tokenizer skips the spaces around a number
  size_t a = t.find_first_not_of(' '), b = t.find_last_not_of(' ');
  if(a == std::string::npos) return false;
  t = t.substr(a, b - a + 1);
  if(t[0] == '+' || t[0] == '-') i = 1;
  if(i >= t.size()) return false;
  for(size_t k = i; k < t.size(); k++) if(!std::isdigit((unsigned char)t[k])) return false;
  errno = 0;
  char *end = nullptr;
  out = std::strtoll(t.c_str(), &end, 10);
  return errno == 0;
}
inline bool parse_float(const std::string &s, double &out) {
  std::string t = s;
  size_t a = t.find_first_not_of(' '), b = t.find_last_not_of(' ');
  if(a == std::string::npos) return false;
  t = t.substr(a, b - a + 1);
  if(t == "inf" || t == "Inf" || t == "+inf" || t == "+Inf" || t == "Infinity" || t == "+Infinity") { out = INFINITY; return true; }
  if(t == "-inf" || t == "-Inf" || t == "-Infinity") { out = -INFINITY; return true; }
  if(t == "nan" || t == "NaN" || t == "-nan" || t == "+nan") { out = NAN; return true; }
  return hold::pandas_xstrtod(t, out);
}

// pd.read_csv(path, dtype={c: str for c in str_cols}, keep_default_na=False, na_values=[''])
inline Frame read_csv(const std::string &text, const std::set<std::string> &str_cols = {}) {
  Frame f;
  auto rows = hold::csv_rows(text);
  if(rows.empty()) return f;
  f.cols = rows[0];
  size_t n = f.cols.size();
  std::vector<std::vector<std::string>> body;
  std::vector<std::vector<bool>> missing;
  for(size_t r = 1; r < rows.size(); r++) {
    auto &row = rows[r];
    if(row.size() == 1 && row[0].empty() && n > 1) continue;          // a blank line
    std::vector<std::string> cells(n);
    std::vector<bool> miss(n, true);
    for(size_t c = 0; c < n && c < row.size(); c++) { cells[c] = row[c]; miss[c] = row[c].empty(); }
    body.push_back(cells);
    missing.push_back(miss);
  }
  f.kind.assign(n, Kind::OBJ);
  std::vector<bool> boolobj(n, false);                                   // bools with a gap: object True / False / NaN
  for(size_t c = 0; c < n; c++) {
    if(str_cols.count(f.cols[c])) { f.kind[c] = Kind::OBJ; continue; }
    bool any_missing = false, ints = true, floats = true, bools = true, any = false;
    for(size_t r = 0; r < body.size(); r++) {
      if(missing[r][c]) { any_missing = true; continue; }
      any = true;
      const std::string &s = body[r][c];
      long long iv; double dv;
      if(ints && !parse_int(s, iv)) ints = false;
      if(floats && !parse_float(s, dv)) floats = false;
      if(bools && !(s == "True" || s == "False" || s == "TRUE" || s == "FALSE" || s == "true" || s == "false")) bools = false;
    }
    if(!any) f.kind[c] = Kind::FLT;                                      // every cell empty: float64 NaN
    else if(ints) f.kind[c] = any_missing ? Kind::FLT : Kind::INT;
    else if(floats) f.kind[c] = Kind::FLT;
    else if(bools && !any_missing) f.kind[c] = Kind::BOOL;
    else { f.kind[c] = Kind::OBJ; boolobj[c] = bools; }
  }
  for(size_t r = 0; r < body.size(); r++) {
    J o = J::object();
    for(size_t c = 0; c < n; c++) {
      const std::string &s = body[r][c];
      if(missing[r][c]) { o[f.cols[c]] = f.kind[c] == Kind::OBJ || f.kind[c] == Kind::FLT ? J(NAN) : J(); continue; }
      switch(f.kind[c]) {
        case Kind::INT: { long long v; parse_int(s, v); o[f.cols[c]] = v; break; }
        case Kind::FLT: { double v; parse_float(s, v); o[f.cols[c]] = v; break; }
        case Kind::BOOL: o[f.cols[c]] = (s == "True" || s == "TRUE" || s == "true"); break;
        case Kind::OBJ: {
          if(boolobj[c]) o[f.cols[c]] = (s == "True" || s == "TRUE" || s == "true");
          else o[f.cols[c]] = s;
          break;
        }
      }
    }
    f.rows.push_back(o);
  }
  return f;
}

// a cell that pandas holds as NaN / None
inline bool missing(const J &v) { return v.is_null() || (v.is_number_float() && std::isnan(v.get<double>())); }

// ---- json.dumps(ensure_ascii=False, allow_nan=False, default=str) and htmlkit.json_for_script
inline void dump_str(std::string &out, const std::string &s) {
  static const char *hex = "0123456789abcdef";
  out += '"';
  for(unsigned char c : s) {
    switch(c) {
      case '"': out += "\\\""; break;
      case '\\': out += "\\\\"; break;
      case '\n': out += "\\n"; break;
      case '\r': out += "\\r"; break;
      case '\t': out += "\\t"; break;
      case '\b': out += "\\b"; break;
      case '\f': out += "\\f"; break;
      default:
        if(c < 0x20) { out += "\\u00"; out += hex[c >> 4]; out += hex[c & 15]; }
        else out += (char)c;
    }
  }
  out += '"';
}
inline void dump_into(std::string &out, const J &j) {
  switch(j.type()) {
    case J::value_t::null: out += "null"; return;
    case J::value_t::boolean: out += j.get<bool>() ? "true" : "false"; return;
    case J::value_t::number_integer: out += std::to_string(j.get<int64_t>()); return;
    case J::value_t::number_unsigned: out += std::to_string(j.get<uint64_t>()); return;
    case J::value_t::number_float: {
      double x = j.get<double>();
      if(!std::isfinite(x)) throw std::runtime_error("Out of range float values are not JSON compliant");
      out += py_repr(x);
      return;
    }
    case J::value_t::string: dump_str(out, j.get_ref<const std::string &>()); return;
    case J::value_t::array: {
      out += '[';
      bool first = true;
      for(auto &v : j) { if(!first) out += ", "; first = false; dump_into(out, v); }
      out += ']';
      return;
    }
    case J::value_t::object: {
      out += '{';
      bool first = true;
      for(auto it = j.begin(); it != j.end(); ++it) { if(!first) out += ", "; first = false; dump_str(out, it.key()); out += ": "; dump_into(out, it.value()); }
      out += '}';
      return;
    }
    default: out += "null";
  }
}
inline std::string json_for_script(const J &data) {
  std::string t;
  dump_into(t, data);
  std::string o;
  for(char c : t) {
    if(c == '<') o += "\\u003c";
    else if(c == '>') o += "\\u003e";
    else if(c == '&') o += "\\u0026";
    else o += c;
  }
  return o;
}

// ---- htmlkit.py
inline std::string escv(const J &v) { return v.is_null() ? "" : esc(py_str(v)); }       // esc(None) -> ''
inline std::string money(const J &v) { auto x = num(v); return x ? commas(fixed(*x, 2)) : "&ndash;"; }
inline std::string whole(const J &v) { auto x = num(v); return x ? commas(fixed(*x, 0)) : "&ndash;"; }
inline std::string pct(const J &v, int digits = 1) { auto x = num(v); return x ? hold::pctf(*x, digits) : "&ndash;"; }
inline std::string pct_from(const J &value, const J &close) {
  auto v = num(value), c = num(close);
  if(!v || !c || *c == 0) return "";
  double change = *v / *c - 1;
  std::string cls = change > 0 ? "osa-up" : change < 0 ? "osa-down" : "";
  return "<span class=\"" + cls + "\">" + hold::pctf(change, 1, true) + "</span>";
}
inline std::string badge(const std::string &text, const std::string &cls = "", bool big = false) {
  std::string classes = "osa-badge";
  if(!cls.empty()) classes += " " + cls;
  if(big) classes += " osa-big";
  return "<span class=\"" + classes + "\">" + esc(text) + "</span>";
}
// f"{v:g}"
inline std::string gnum(double v) { return hold::gfmt(v, 6); }
inline std::string meter(const J &value, double maximum, const std::string &label) {
  auto v = num(value);
  double width = !v ? 0 : std::max(0.0, std::min(100.0, 100 * *v / maximum));
  std::string text = !v ? "&ndash;" : gnum(*v) + "/" + gnum(maximum);
  return "<div class=\"osa-meter\" role=\"img\" aria-label=\"" + esc(label) + " " + text + "\"><div class=\"osa-meter-track\">"
         "<div class=\"osa-meter-fill\" style=\"width:" + fixed(width, 0) + "%\"></div></div><span>" + text + "</span></div>";
}
inline std::string crumbs(const std::vector<std::pair<std::string, std::string>> &items) {    // (text, href or '')
  std::string out = std::string("<nav class=\"osa-crumbs\" aria-label=\"Breadcrumb\"><a href=\"") + SITE_URL + "\">" + SITE_NAME + "</a>";
  for(auto &i : items) {
    out += "<span aria-hidden=\"true\">/</span>";
    out += i.second.empty() ? "<span>" + esc(i.first) + "</span>" : "<a href=\"" + esc(i.second) + "\">" + esc(i.first) + "</a>";
  }
  return out + "</nav>";
}
inline std::string fragment(const std::string &kind, const std::string &body) {
  return std::string("<!-- ") + PRODUCT + " report (" + kind + "), " + VENDOR + ". Include file: style with " + CSS_FILE + "; see " + SITE_URL +
         " -->\n<div class=\"osa osa-" + kind + "\">\n" + body + "\n<p class=\"osa-footer\"><a href=\"" + SITE_URL + "\">" + PRODUCT + "</a> (" +
         PRODUCT_LONG + ") by " + VENDOR + ". " + esc(DISCLAIMER) + "</p>\n</div>\n";
}
inline std::string standalone_page(const std::string &title, const std::string &frag, const std::string &css_href, const std::string &description) {
  return std::string("<!doctype html>\n<html lang=\"en\">\n<head>\n<meta charset=\"utf-8\">\n"
                     "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">\n<meta name=\"description\" content=\"") +
         esc(description) + "\">\n<meta name=\"robots\" content=\"noindex\">\n<meta name=\"author\" content=\"" + VENDOR + "\">\n"
         "<meta name=\"generator\" content=\"" + PRODUCT + "\">\n<link rel=\"icon\" href=\"" + ICON + "\">\n<link rel=\"stylesheet\" href=\"" +
         esc(css_href) + "\">\n<title>" + esc(title) + " | " + PRODUCT + "</title>\n</head>\n<body class=\"osa-standalone\" data-osa-theme=\"auto\">\n" +
         frag + "</body>\n</html>\n";
}

// os.path.relpath(target, start) on absolute paths, as a posix path
inline std::string relpath(const fs::path &target, const fs::path &start) {
  return target.lexically_relative(start).generic_string();
}
// urllib.parse.quote(s) (safe '/')
inline std::string quote(const std::string &s) {
  static const char *hex = "0123456789ABCDEF";
  std::string o;
  for(unsigned char c : s) {
    if(std::isalnum(c) || c == '_' || c == '.' || c == '-' || c == '~' || c == '/') o += (char)c;
    else { o += '%'; o += hex[c >> 4]; o += hex[c & 15]; }
  }
  return o;
}

}  // namespace tam

#endif
