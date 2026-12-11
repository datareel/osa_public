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
// validate_py.h: the Python / pandas behaviour the validation's files
// depend on (besides cpp/osa_sip_nextday/nextday_py.h and the SIP run's
// sip_run_csv.h / sip_run_html.h):
//   parse_py_json   json.loads with NaN / Infinity / -Infinity
//   read_frame      pd.read_csv(path[, dtype={'Ticker': str}]).to_dict('records'):
//                   per column int64 / float64 (pandas' xstrtod) / bool /
//                   text, the default missing words as NaN
//   py_sum          sum() of CPython 3.12 (Neumaier, int zeros skipped)
//   py_mean         statistics.mean (exact; an int when every value is an
//                   int and the mean is whole)
//   capitalize      str.capitalize
// ----------------------------------------------------------- //
#ifndef OSA_SIP_VALIDATE_PY_H
#define OSA_SIP_VALIDATE_PY_H

#include <regex>
#include <set>
#include <string>
#include <vector>

#include "finviz.h"            // osafetch::pandas_xstrtod, csv_rows
#include "nextday_py.h"
#include "sip_run_csv.h"

namespace sv {

using json = siprun::json;
using Row = siprun::Row;
static const double NaN = std::numeric_limits<double>::quiet_NaN();

// ------------------------------------------------------------------------------------------- json with NaN
static const double SENT_NAN = 1.2345678901234567e-310, SENT_INF = 2.3456789012345678e-310, SENT_NINF = 3.4567890123456789e-310;

inline void unsentinel(json &j) {
  if(j.is_number_float()) {
    double d = j.get<double>();
    if(d == SENT_NAN) j = NaN; else if(d == SENT_INF) j = HUGE_VAL; else if(d == SENT_NINF) j = -HUGE_VAL;
  } else if(j.is_array() || j.is_object()) {
    for(auto &x : j) unsentinel(x);
  }
}
inline json parse_py_json(const std::string &text) {
  std::string t;
  t.reserve(text.size());
  bool in_str = false;
  for(size_t i = 0; i < text.size(); i++) {
    char c = text[i];
    if(in_str) {
      t += c;
      if(c == '\\' && i + 1 < text.size()) { t += text[++i]; continue; }
      if(c == '"') in_str = false;
      continue;
    }
    if(c == '"') { in_str = true; t += c; continue; }
    if(text.compare(i, 3, "NaN") == 0) { t += "1.2345678901234567e-310"; i += 2; continue; }
    if(text.compare(i, 9, "-Infinity") == 0) { t += "3.4567890123456789e-310"; i += 8; continue; }
    if(text.compare(i, 8, "Infinity") == 0) { t += "2.3456789012345678e-310"; i += 7; continue; }
    t += c;
  }
  json j = json::parse(t);
  unsentinel(j);
  return j;
}

// ------------------------------------------------------------------------------------------- pd.read_csv
inline bool default_na(const std::string &s) {
  static const std::set<std::string> na = {"", "#N/A", "#N/A N/A", "#NA", "-1.#IND", "-1.#QNAN", "-NaN", "-nan",
                                           "1.#IND", "1.#QNAN", "<NA>", "N/A", "NA", "NULL", "NaN", "None", "n/a",
                                           "nan", "null"};
  return na.count(s) > 0;
}
inline bool is_int_text(const std::string &s) {
  static const std::regex re("^[+-]?[0-9]+$");
  return std::regex_match(s, re) && s.size() < 19;
}
inline int bool_text(const std::string &s) {                    // 1 true, 0 false, -1 neither (pandas' words)
  if(s == "True" || s == "TRUE" || s == "true") return 1;
  if(s == "False" || s == "FALSE" || s == "false") return 0;
  return -1;
}

struct Frame {
  std::vector<std::string> cols;
  std::vector<Row> rows;                                        // ordered as the columns, native values
};

// pd.read_csv(path, dtype={str_col: str}).to_dict(orient='records'); throws on an empty file (EmptyDataError)
inline Frame read_frame(const std::string &text, const std::string &str_col = "") {
  auto raw = osafetch::csv_rows(text);
  if(raw.empty()) throw std::runtime_error("No columns to parse from file");
  Frame f;
  f.cols = raw[0];
  size_t n = raw.size() - 1;
  for(size_t r = 1; r < raw.size(); r++)
    if(raw[r].size() > f.cols.size()) throw std::runtime_error("Error tokenizing data");
  std::vector<std::vector<json>> cells(f.cols.size(), std::vector<json>(n));
  for(size_t c = 0; c < f.cols.size(); c++) {
    std::vector<std::string> v(n);
    bool any = false, all_int = true, all_num = true, all_bool = true, has_na = false;
    for(size_t r = 0; r < n; r++) {
      v[r] = c < raw[r + 1].size() ? raw[r + 1][c] : "";
      if(default_na(v[r])) { has_na = true; continue; }
      any = true;
      if(!is_int_text(v[r])) all_int = false;
      if(std::isnan(osafetch::pandas_xstrtod(v[r]))) all_num = false;
      if(bool_text(v[r]) < 0) all_bool = false;
    }
    for(size_t r = 0; r < n; r++) {
      bool na = default_na(v[r]);
      if(f.cols[c] == str_col && !str_col.empty()) { cells[c][r] = na ? json(NaN) : json(v[r]); continue; }
      if(!any) cells[c][r] = NaN;                                // an empty column: float64 NaN
      else if(all_int && !has_na) cells[c][r] = (int64_t)std::stoll(v[r]);
      else if(all_num) cells[c][r] = na ? NaN : (all_int ? (double)std::stoll(v[r]) : osafetch::pandas_xstrtod(v[r]));
      else if(all_bool) cells[c][r] = na ? json(NaN) : json(bool_text(v[r]) == 1);
      else cells[c][r] = na ? json(NaN) : json(v[r]);
    }
  }
  for(size_t r = 0; r < n; r++) {
    Row row = json::object();
    for(size_t c = 0; c < f.cols.size(); c++) row[f.cols[c]] = cells[c][r];   // a repeated name: the last
    f.rows.push_back(row);
  }
  return f;
}

// ------------------------------------------------------------------------------------------- numbers
// sum() over Python values (ints and floats): the int zeros and ints before the first float add exactly
struct PySum {
  bool any_float = false;
  long long i = 0;
  std::vector<double> f;
  void add(const json &v) {
    if(v.is_number_float()) { if(!any_float) { f.push_back((double)i); any_float = true; } f.push_back(v.get<double>()); }
    else if(any_float) f.push_back((double)v.get<long long>());
    else i += v.get<long long>();
  }
  json value() const {
    if(!any_float) return (int64_t)i;
    std::vector<double> x = f;
    double r = 0.0 + x[0], c = 0.0;
    for(size_t k = 1; k < x.size(); k++) {
      double t = r + x[k];
      if(std::fabs(r) >= std::fabs(x[k])) c += (r - t) + x[k]; else c += (x[k] - t) + r;
      r = t;
    }
    if(c != 0.0 && std::isfinite(c)) r += c;
    return r;
  }
};

// statistics.mean of JSON numbers: (value, is_int)
inline json py_mean(const std::vector<json> &v) {
  if(v.empty()) throw std::runtime_error("mean requires at least one data point");
  bool all_int = true;
  std::vector<double> d;
  for(auto &x : v) { if(!(x.is_number_integer() || x.is_number_unsigned())) all_int = false; d.push_back(x.get<double>()); }
  if(all_int) {
    long long s = 0;
    for(auto &x : v) s += x.get<long long>();
    if(s % (long long)v.size() == 0) return (int64_t)(s / (long long)v.size());
  }
  return nextday::exact_mean(d);
}

// round(x, n) of a JSON number: an int stays an int
inline json py_round_j(const json &x, int n) {
  if(x.is_number_integer() || x.is_number_unsigned()) return x;
  return nextday::py_round(x.get<double>(), n);
}

inline std::string capitalize(const std::string &s) {
  std::string o = s;
  for(size_t i = 0; i < o.size(); i++) o[i] = (char)(i == 0 ? std::toupper((unsigned char)o[i]) : std::tolower((unsigned char)o[i]));
  return o;
}

// storage.public_text: <article> card markup as <div>
inline std::string public_text(const std::string &text) {
  static const std::regex re("<(/?)article\\b");
  return std::regex_replace(text, re, "<$1div");
}

}  // namespace sv

#endif
