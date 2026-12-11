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
// sip_run_csv.h: a CSV file byte for byte as the Python run writes it:
// pd.DataFrame(rows[, columns]) (the dtype pandas infers per column),
// .round(4) (float64 columns only, numpy's rounding), the public file's
// scrub (storage.public_frame: news columns dropped, banned '; ' parts
// left out of text cells) and to_csv(index=False, lineterminator='\n')
// (floats as Python repr, NaN / None empty, bools True / False, csv
// module quoting).
// ----------------------------------------------------------- //
#ifndef OSA_SIP_RUN_CSV_H
#define OSA_SIP_RUN_CSV_H

#include <charconv>
#include <regex>

#include "sip_run_rows.h"

namespace siprun {

// repr(float): the shortest digits that read back the same, fixed for 1e-4 <= |x| < 1e16, else d.ddde+XX
inline std::string py_repr(double x) {
  if(std::isnan(x)) return "nan";
  if(std::isinf(x)) return x > 0 ? "inf" : "-inf";
  if(x == 0) return std::signbit(x) ? "-0.0" : "0.0";
  char buf[64];
  auto r = std::to_chars(buf, buf + sizeof(buf), x, std::chars_format::scientific);
  std::string s(buf, r.ptr);                       // [-]d[.ddd]e[+-]XX, shortest round trip
  bool neg = s[0] == '-';
  if(neg) s.erase(0, 1);
  size_t e = s.find('e');
  std::string mant = s.substr(0, e);
  int exp = std::stoi(s.substr(e + 1));
  std::string digits;
  for(char ch : mant) if(ch != '.') digits += ch;
  std::string out;
  if(exp >= -4 && exp < 16) {
    if(exp >= 0) {
      if((int)digits.size() <= exp + 1) out = digits + std::string((size_t)(exp + 1 - (int)digits.size()), '0') + ".0";
      else out = digits.substr(0, (size_t)exp + 1) + "." + digits.substr((size_t)exp + 1);
    } else out = "0." + std::string((size_t)(-exp - 1), '0') + digits;
  } else {
    out = digits.substr(0, 1);
    if(digits.size() > 1) out += "." + digits.substr(1);
    char eb[16];
    snprintf(eb, sizeof(eb), "e%c%02d", exp < 0 ? '-' : '+', std::abs(exp));
    out += eb;
  }
  return neg ? "-" + out : out;
}

// numpy round(x, 4): rint(x * 1e4) / 1e4
inline double np_round4(double x) { return std::isfinite(x) ? std::nearbyint(x * 10000.0) / 10000.0 : x; }

// str(value) of a cell (repr of a Python object for lists)
inline std::string py_obj_str(const json &v);
inline std::string py_list_repr(const json &a) {
  std::string s = "[";
  bool first = true;
  for(auto &x : a) {
    if(!first) s += ", ";
    first = false;
    if(x.is_string()) {
      std::string t = x.get<std::string>();
      bool sq = t.find('\'') != std::string::npos && t.find('"') == std::string::npos;
      char q = sq ? '"' : '\'';
      s += q;
      for(char ch : t) {
        if(ch == '\\') s += "\\\\";
        else if(ch == q) { s += '\\'; s += ch; }
        else if(ch == '\n') s += "\\n";
        else s += ch;
      }
      s += q;
    } else s += py_obj_str(x);
  }
  return s + "]";
}
inline std::string py_obj_str(const json &v) {
  if(v.is_string()) return v.get<std::string>();
  if(v.is_boolean()) return v.get<bool>() ? "True" : "False";
  if(v.is_number_integer()) return std::to_string(v.get<int64_t>());
  if(v.is_number_unsigned()) return std::to_string(v.get<uint64_t>());
  if(v.is_number_float()) return py_repr(v.get<double>());
  if(v.is_null()) return "None";
  if(v.is_array()) return py_list_repr(v);
  return v.dump();
}

enum class DType { Int, Float, Bool, Object };

struct Column {
  std::string name;
  DType dtype = DType::Object;
  std::vector<json> cells;                       // a missing key: NaN
};

struct Table2 {
  std::vector<Column> cols;
  size_t rows = 0;
};

// pd.DataFrame(list of dicts, columns=...): numbers (+ NaN / None) -> int64 or float64, bools -> bool (object with a
// missing value), anything with text -> object (None and NaN kept)
inline DType infer(const std::vector<json> &cells) {
  bool has_int = false, has_float = false, has_bool = false, has_other = false, has_none = false, has_nan = false;
  for(auto &c : cells) {
    if(c.is_null()) has_none = true;
    else if(c.is_boolean()) has_bool = true;
    else if(c.is_number_integer() || c.is_number_unsigned()) has_int = true;
    else if(c.is_number_float()) { if(std::isnan(c.get<double>())) has_nan = true; else has_float = true; }
    else has_other = true;
  }
  if(has_other) return DType::Object;
  if(has_bool) return (has_int || has_float || has_none || has_nan) ? DType::Object : DType::Bool;
  if(has_int || has_float) return (has_float || has_nan || has_none) ? DType::Float : DType::Int;
  if(has_nan && !has_none) return DType::Float;
  return DType::Object;                          // all None (or None and NaN)
}

inline Table2 make_table(const std::vector<Row> &rows, const std::vector<std::string> &columns) {
  Table2 t;
  t.rows = rows.size();
  for(auto &c : columns) {
    Column col;
    col.name = c;
    for(auto &r : rows) { auto it = r.find(c); col.cells.push_back(it == r.end() ? json(NaN) : *it); }
    col.dtype = infer(col.cells);
    t.cols.push_back(std::move(col));
  }
  return t;
}
// the columns of a list of dicts in the order pandas makes them (first seen first)
inline std::vector<std::string> columns_of(const std::vector<Row> &rows) {
  std::vector<std::string> out;
  std::set<std::string> seen;
  for(auto &r : rows) for(auto it = r.begin(); it != r.end(); ++it) if(seen.insert(it.key()).second) out.push_back(it.key());
  return out;
}

inline void round4(Table2 &t) {
  for(auto &c : t.cols)
    if(c.dtype == DType::Float)
      for(auto &v : c.cells) if(v.is_number()) v = np_round4(v.get<double>());
}

// storage.PUBLIC_BANNED: (?i)(?<![a-z])(news|headlines?|articles?)|up_lot|...|(?<![a-z])sources?:
inline bool public_banned(const std::string &s) {
  static const std::regex plain("up_lot|up_little|down_little|down_lot|dumped|explode|surge", std::regex::icase);
  static const std::regex word("(news|headlines?|articles?|sources?:)", std::regex::icase);
  if(std::regex_search(s, plain)) return true;
  for(std::sregex_iterator it(s.begin(), s.end(), word), end; it != end; ++it) {
    size_t p = (size_t)it->position(0);
    if(p == 0 || !std::isalpha((unsigned char)s[p - 1])) return true;      // (?i)(?<![a-z]): not after a letter
  }
  return false;
}
inline std::string public_cell(const std::string &v) {
  if(!public_banned(v)) return v;
  std::string out;
  size_t start = 0;
  bool first = true;
  while(true) {
    size_t e = v.find("; ", start);
    std::string part = v.substr(start, e == std::string::npos ? std::string::npos : e - start);
    if(!public_banned(part)) { if(!first) out += "; "; out += part; first = false; }
    if(e == std::string::npos) break;
    start = e + 2;
  }
  return out;
}

inline std::string csv_lower(std::string s) { for(auto &c : s) c = (char)std::tolower((unsigned char)c); return s; }

inline Table2 public_table(Table2 t) {
  Table2 o;
  o.rows = t.rows;
  std::vector<bool> keep(t.rows, true);
  for(auto &c : t.cols)
    if(c.name == "Type")
      for(size_t i = 0; i < t.rows; i++) {
        std::string s = csv_lower(py_obj_str(c.cells[i].is_number_float() && std::isnan(c.cells[i].get<double>()) ? json("nan") : c.cells[i]));
        if(s.rfind("news", 0) == 0) keep[i] = false;
      }
  for(auto &c : t.cols) {
    if(public_banned(c.name) || c.name.rfind("Pick_", 0) == 0 || c.name == "Etf_Slot" || c.name == "Premium_Slot" || c.name == "Premium_Regime") continue;   // hot pick columns stay internal
    if(c.name == "Employees" || c.name == "Employees_Source" || c.name == "Employees_As_Of" || c.name == "Tiny_Staff" || c.name == "Tiny_Lab") continue;   // employees.INTERNAL_COLUMNS
    if(c.name == "Crowdfunded_Origin" || c.name == "Crowdfunding_Forms" || c.name == "Crowdfunding_First" ||
       c.name == "Crowdfunding_Last" || c.name == "Crowdfunding_As_Of") continue;   // crowdfunding.INTERNAL_COLUMNS
    Column n = c;
    n.cells.clear();
    for(size_t i = 0; i < t.rows; i++) {
      if(!keep[i]) continue;
      json v = c.cells[i];
      if(c.dtype == DType::Object && v.is_string()) v = public_cell(v.get<std::string>());
      n.cells.push_back(v);
    }
    o.cols.push_back(std::move(n));
  }
  o.rows = 0;
  for(bool k : keep) o.rows += k;
  return o;
}

inline std::string csv_field(const std::string &s) {
  if(s.find_first_of(",\"\r\n") == std::string::npos) return s;
  std::string o = "\"";
  for(char ch : s) { if(ch == '"') o += "\"\""; else o += ch; }
  return o + "\"";
}

inline std::string cell_text(const Column &c, const json &v) {
  if(v.is_null()) return "";
  if(v.is_number_float() && std::isnan(v.get<double>())) return "";
  switch(c.dtype) {
    case DType::Float: return py_repr(v.get<double>());
    case DType::Int: return std::to_string(v.get<int64_t>());
    case DType::Bool: return v.get<bool>() ? "True" : "False";
    default: return py_obj_str(v);
  }
}

inline std::string to_csv(const Table2 &t) {
  std::string out;
  for(size_t i = 0; i < t.cols.size(); i++) out += (i ? "," : "") + csv_field(t.cols[i].name);
  out += "\n";
  for(size_t r = 0; r < t.rows; r++) {
    for(size_t i = 0; i < t.cols.size(); i++) out += (i ? "," : "") + csv_field(cell_text(t.cols[i], t.cols[i].cells[r]));
    out += "\n";
  }
  return out;
}

}  // namespace siprun

#endif
