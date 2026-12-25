// SPDX-License-Identifier: GPL-3.0-or-later
// pandas_csv.h: the ONE writer of CSV files byte for byte as the old OSA's Python wrote them:
// pd.DataFrame(rows, columns=...) (the dtype pandas infers per column; a missing key is NaN), .round(4) (float64
// columns only, numpy's rounding), the public file's scrub (storage.public_frame: news columns, hot pick and other
// internal columns dropped, rows whose Type starts with "news" dropped, banned "; " parts left out of text cells) and
// to_csv(index=False, lineterminator='\n') (floats as Python repr, NaN / None empty, bools True / False, csv module
// quoting). Used by the SIP plan producer (data/sip/sip_csv.h) and the overnight list (data/lists/night_list.cpp).
// Header only and templated on the JSON type: the SIP port keeps key order (nlohmann::ordered_json), the lists use J.
#ifndef OSA_CORE_PANDAS_CSV_H
#define OSA_CORE_PANDAS_CSV_H

#include <cctype>
#include <charconv>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <limits>
#include <regex>
#include <string>
#include <vector>

namespace osa::pandas {

// repr(float): the shortest digits that read back the same, fixed for 1e-4 <= |x| < 1e16, else d.ddde+XX
inline std::string py_repr(double x) {
  if(std::isnan(x)) return "nan";
  if(std::isinf(x)) return x > 0 ? "inf" : "-inf";
  if(x == 0) return std::signbit(x) ? "-0.0" : "0.0";
  char buf[64];
  auto r = std::to_chars(buf, buf + sizeof(buf), x, std::chars_format::scientific);
  std::string s(buf, r.ptr);   // [-]d[.ddd]e[+-]XX, shortest round trip
  bool neg = s[0] == '-';
  if(neg) s.erase(0, 1);
  size_t e = s.find('e');
  std::string mant = s.substr(0, e);
  int exp = std::stoi(s.substr(e + 1));
  std::string digits;
  for(char ch : mant)
    if(ch != '.') digits += ch;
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
    std::snprintf(eb, sizeof(eb), "e%c%02d", exp < 0 ? '-' : '+', std::abs(exp));
    out += eb;
  }
  return neg ? "-" + out : out;
}

// numpy round(x, 4): rint(x * 1e4) / 1e4
inline double np_round4(double x) { return std::isfinite(x) ? std::nearbyint(x * 10000.0) / 10000.0 : x; }

template <class Json> std::string py_obj_str(const Json &v);

// repr() of a Python list of cells
template <class Json> std::string py_list_repr(const Json &a) {
  std::string s = "[";
  bool first = true;
  for(auto &x : a) {
    if(!first) s += ", ";
    first = false;
    if(x.is_string()) {
      std::string t = x.template get<std::string>();
      bool sq = t.find('\'') != std::string::npos && t.find('"') == std::string::npos;
      char q = sq ? '"' : '\'';
      s += q;
      for(char ch : t) {
        if(ch == '\\') s += "\\\\";
        else if(ch == q) {
          s += '\\';
          s += ch;
        } else if(ch == '\n') s += "\\n";
        else s += ch;
      }
      s += q;
    } else s += py_obj_str(x);
  }
  return s + "]";
}

// str(value) of a cell (None -> "None", NaN -> "nan", a list as its repr)
template <class Json> std::string py_obj_str(const Json &v) {
  if(v.is_string()) return v.template get<std::string>();
  if(v.is_boolean()) return v.template get<bool>() ? "True" : "False";
  if(v.is_number_unsigned()) return std::to_string(v.template get<uint64_t>());
  if(v.is_number_integer()) return std::to_string(v.template get<int64_t>());
  if(v.is_number_float()) return py_repr(v.template get<double>());
  if(v.is_null()) return "None";
  if(v.is_array()) return py_list_repr(v);
  return v.dump();
}

enum class DType { Int, Float, Bool, Object };

template <class Json> struct Column {
  std::string name;
  DType dtype = DType::Object;
  std::vector<Json> cells;   // a missing key: NaN
};

template <class Json> struct Table {
  std::vector<Column<Json>> cols;
  size_t rows = 0;
};

// pd.DataFrame(list of dicts, columns=...): numbers (+ NaN / None) -> int64 or float64, bools -> bool (object with a
// missing value), anything with text -> object (None and NaN kept)
template <class Json> DType infer(const std::vector<Json> &cells) {
  bool has_int = false, has_float = false, has_bool = false, has_other = false, has_none = false, has_nan = false;
  for(auto &c : cells) {
    if(c.is_null()) has_none = true;
    else if(c.is_boolean()) has_bool = true;
    else if(c.is_number_integer()) has_int = true;   // signed and unsigned
    else if(c.is_number_float()) (std::isnan(c.template get<double>()) ? has_nan : has_float) = true;
    else has_other = true;
  }
  if(has_other) return DType::Object;
  if(has_bool) return (has_int || has_float || has_none || has_nan) ? DType::Object : DType::Bool;
  if(has_int || has_float) return (has_float || has_nan || has_none) ? DType::Float : DType::Int;
  if(has_nan && !has_none) return DType::Float;
  return DType::Object;   // all None (or None and NaN)
}

// {c: row.get(c)} for each row, as pandas builds the frame: a missing key is NaN
template <class Json> Table<Json> make_table(const std::vector<Json> &rows, const std::vector<std::string> &columns) {
  Table<Json> t;
  t.rows = rows.size();
  for(auto &c : columns) {
    Column<Json> col;
    col.name = c;
    for(auto &r : rows) {
      auto it = r.find(c);
      col.cells.push_back(it == r.end() ? Json(std::numeric_limits<double>::quiet_NaN()) : *it);
    }
    col.dtype = infer(col.cells);
    t.cols.push_back(std::move(col));
  }
  return t;
}

template <class Json> void round4(Table<Json> &t) {
  for(auto &c : t.cols)
    if(c.dtype == DType::Float)
      for(auto &v : c.cells)
        if(v.is_number()) v = np_round4(v.template get<double>());
}

// storage.PUBLIC_BANNED (the old OSA's rule: no news wording on a public page): news, headline(s), article(s) and the
// news rating codes up_lot, up_little, down_little, down_lot, dumped, explode(s|d), surge(s|d) (the rating rule
// "surge"), any case, and "source(s):" (a catalyst's source). The one copy: the TAM / FAM pages (hdata::public_text,
// public_banned) and the SIP and TAM report CSV files use it.
// A243: whole words only, so a word that merely starts with one ("Surgery Partners", "Newsom", "Insurgent") is not
// news wording; the inflections the rule matched before ("Sales Surged", "explodes") still match. Underscores are
// word breaks, so the news columns (Latest_News, News_Title, Headline) are still banned.
inline const std::regex &public_banned_re() {
  static const std::regex re(
      R"((^|[^a-zA-Z])(?:(news|headlines?|articles?|up_lot|up_little|down_little|down_lot|dumped|explode[sd]?|surge[sd]?)(?![a-zA-Z])|(sources?:)))",
      std::regex::icase);
  return re;
}
inline bool public_banned(const std::string &s) { return std::regex_search(s, public_banned_re()); }
// the first banned word of s as written ("" when none)
inline std::string public_banned_word(const std::string &s) {
  std::smatch m;
  if(!std::regex_search(s, m, public_banned_re())) return "";
  return m[2].matched ? m[2].str() : m[3].str();
}

// a text cell with its banned "; " parts left out
inline std::string public_cell(const std::string &v) {
  if(!public_banned(v)) return v;
  std::string out;
  size_t start = 0;
  bool first = true;
  while(true) {
    size_t e = v.find("; ", start);
    std::string part = v.substr(start, e == std::string::npos ? std::string::npos : e - start);
    if(!public_banned(part)) {
      if(!first) out += "; ";
      out += part;
      first = false;
    }
    if(e == std::string::npos) break;
    start = e + 2;
  }
  return out;
}

// columns that stay in the internal file only: the hot picks (Pick_*), the slots and regime of the SIP list,
// employees.INTERNAL_COLUMNS and crowdfunding.INTERNAL_COLUMNS
inline bool internal_column(const std::string &n) {
  static const char *const fixed[] = {"Etf_Slot", "Premium_Slot", "Premium_Regime", "Employees", "Employees_Source",
                                      "Employees_As_Of", "Tiny_Staff", "Tiny_Lab", "Crowdfunded_Origin",
                                      "Crowdfunding_Forms", "Crowdfunding_First", "Crowdfunding_Last",
                                      "Crowdfunding_As_Of"};
  if(n.rfind("Pick_", 0) == 0) return true;
  for(const char *f : fixed)
    if(n == f) return true;
  return false;
}

// storage.public_frame
template <class Json> Table<Json> public_table(const Table<Json> &t) {
  std::vector<bool> keep(t.rows, true);
  for(auto &c : t.cols)
    if(c.name == "Type")
      for(size_t i = 0; i < t.rows; i++) {
        const Json &v = c.cells[i];
        std::string s = (v.is_number_float() && std::isnan(v.template get<double>())) ? "nan" : py_obj_str(v);
        for(auto &ch : s) ch = (char)std::tolower((unsigned char)ch);
        if(s.rfind("news", 0) == 0) keep[i] = false;
      }
  Table<Json> o;
  for(auto &c : t.cols) {
    if(public_banned(c.name) || internal_column(c.name)) continue;
    Column<Json> n;
    n.name = c.name;
    n.dtype = c.dtype;
    for(size_t i = 0; i < t.rows; i++) {
      if(!keep[i]) continue;
      Json v = c.cells[i];
      if(c.dtype == DType::Object && v.is_string()) v = public_cell(v.template get<std::string>());
      n.cells.push_back(std::move(v));
    }
    o.cols.push_back(std::move(n));
  }
  for(bool k : keep) o.rows += k;
  return o;
}

// the csv module's QUOTE_MINIMAL field
inline std::string csv_field(const std::string &s) {
  if(s.find_first_of(",\"\r\n") == std::string::npos) return s;
  std::string o = "\"";
  for(char ch : s) {
    if(ch == '"') o += "\"\"";
    else o += ch;
  }
  return o + "\"";
}

template <class Json> std::string cell_text(const Column<Json> &c, const Json &v) {
  if(v.is_null()) return "";
  if(v.is_number_float() && std::isnan(v.template get<double>())) return "";
  switch(c.dtype) {
    case DType::Float: return py_repr(v.template get<double>());
    case DType::Int: return std::to_string(v.template get<int64_t>());
    case DType::Bool: return v.template get<bool>() ? "True" : "False";
    default: return py_obj_str(v);
  }
}

template <class Json> std::string to_csv(const Table<Json> &t) {
  std::string out;
  for(size_t i = 0; i < t.cols.size(); i++) out += (i ? "," : "") + csv_field(t.cols[i].name);
  out += "\n";
  for(size_t r = 0; r < t.rows; r++) {
    for(size_t i = 0; i < t.cols.size(); i++) out += (i ? "," : "") + csv_field(cell_text(t.cols[i], t.cols[i].cells[r]));
    out += "\n";
  }
  return out;
}

}  // namespace osa::pandas

#endif
