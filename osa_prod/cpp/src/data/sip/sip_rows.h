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
// sip_run_rows.h: Python-like rows for the SIP run in C++.
//
// The Python run keeps a stock as a dict and passes the analyzed rows
// through a DataFrame (pd.DataFrame(rows) ... .to_dict('records')) before
// the day trade lists. These helpers keep the same semantics on json rows:
//   - a missing key becomes NaN (a float NaN: truthy in Python);
//   - in a column with numbers a None becomes NaN; a text column keeps None;
//   - truthy(): Python truthiness (NaN true; None, 0, '', [] false);
//   - f(): daytrade._f (a finite number, else none);
//   - Python's format rules for the few f-strings the lists use.
// ----------------------------------------------------------- //
#ifndef OSA_SIP_ROWS_H
#define OSA_SIP_ROWS_H

#include <cmath>
#include <cstdio>
#include <ctime>
#include <optional>
#include <string>
#include <vector>

#include "sip_io.h"

namespace osa::sip {

using Row = json;
using opt = std::optional<double>;

inline bool is_nan(const json &v) { return v.is_number_float() && std::isnan(v.get<double>()); }

inline bool truthy(const json &v) {
  if(v.is_null()) return false;
  if(v.is_boolean()) return v.get<bool>();
  if(v.is_number_float()) { double d = v.get<double>(); return d != 0 || std::isnan(d); }
  if(v.is_number()) return v.get<double>() != 0;
  if(v.is_string()) return !v.get<std::string>().empty();
  if(v.is_array() || v.is_object()) return !v.empty();
  return true;
}

inline const json &get(const Row &r, const std::string &k) {
  static const json none;
  auto it = r.find(k);
  return it == r.end() ? none : *it;
}
inline bool truthy(const Row &r, const std::string &k) { return truthy(get(r, k)); }

// daytrade._f: float(value) when finite (a numeric string too), else None
inline opt f(const json &v) {
  if(v.is_boolean()) return v.get<bool>() ? 1.0 : 0.0;
  if(v.is_number()) { double d = v.get<double>(); if(std::isfinite(d)) return d; return std::nullopt; }
  if(v.is_string()) {
    const std::string &s = v.get_ref<const std::string &>();
    char *end = nullptr;
    double d = std::strtod(s.c_str(), &end);
    if(end != s.c_str() && *end == 0 && std::isfinite(d)) return d;
  }
  return std::nullopt;
}
inline opt f(const Row &r, const std::string &k) { return f(get(r, k)); }
inline double f0(const Row &r, const std::string &k) { auto v = f(r, k); return v ? *v : 0.0; }   // `_f(x) or 0`
// `_f(x) or default`: 0 is falsy too
inline double for_(const Row &r, const std::string &k, double d) { auto v = f(r, k); return (v && *v != 0) ? *v : d; }

inline std::string str(const Row &r, const std::string &k) {
  const json &v = get(r, k);
  return v.is_string() ? v.get<std::string>() : std::string();
}
// str(value) as Python prints it, for the few places that format a value whatever its type
inline std::string pystr(const json &v) {
  if(v.is_string()) return v.get<std::string>();
  if(v.is_null()) return "None";
  if(is_nan(v)) return "nan";
  return v.dump();
}

inline json jnum(double v) { return json(v); }               // NaN kept as a float NaN (pandas)
inline double num_or_nan(const json &v) { auto x = f(v); return x ? *x : NaN; }

// pd.DataFrame(rows).to_dict('records'): every row gets every column; missing -> NaN; None -> NaN in a
// column holding numbers
inline std::vector<Row> frame_records(const std::vector<Row> &rows) {
  std::vector<std::string> cols;
  std::map<std::string, int> kind;       // 1 numbers seen, 2 text / other seen
  for(auto &r : rows)
    for(auto it = r.begin(); it != r.end(); ++it) {
      if(!kind.count(it.key())) { kind[it.key()] = 0; cols.push_back(it.key()); }
      if(it->is_number() && !it->is_boolean()) kind[it.key()] |= 1;
      else if(!it->is_null()) kind[it.key()] |= 2;
    }
  std::vector<Row> out;
  out.reserve(rows.size());
  for(auto &r : rows) {
    Row o = json::object();
    for(auto &c : cols) {
      auto it = r.find(c);
      if(it == r.end()) o[c] = NaN;
      else if(it->is_null() && kind[c] == 1) o[c] = NaN;
      else o[c] = *it;
    }
    out.push_back(o);
  }
  return out;
}

// -- Python formatting ------------------------------------------------------------------------------------------
inline std::string fmtf(double v, int dec) {                 // f"{v:.{dec}f}"
  char b[64];
  if(std::isnan(v)) return "nan";
  if(std::isinf(v)) return v > 0 ? "inf" : "-inf";
  snprintf(b, sizeof(b), "%.*f", dec, v);
  return b;
}
inline std::string fmtpf(double v, int dec) {                // f"{v:+.{dec}f}"
  std::string s = fmtf(v, dec);
  return (s[0] == '-' || std::isnan(v)) ? s : "+" + s;
}
inline std::string pct(double v, int dec, bool plus) {       // f"{v:.{dec}%}" / f"{v:+.{dec}%}"
  std::string s = plus ? fmtpf(v * 100, dec) : fmtf(v * 100, dec);
  return s + "%";
}
inline std::string fmtg(double v) {                          // f"{v:g}"
  char b[64];
  snprintf(b, sizeof(b), "%g", v);
  return b;
}
// Python round(x, n)
inline double pyround(double x, int n) {
  if(!std::isfinite(x)) return x;
  char b[64];
  snprintf(b, sizeof(b), "%.*f", n, x);
  return std::strtod(b, nullptr);
}

// -- US Eastern time, from the one calendar (no TZ variable, no tz database) ------------------------------------
inline struct tm local(int64_t t) {
  osa::cal::EtTime e = osa::cal::to_et((osa::Ts)t);
  struct tm lt{};
  lt.tm_year = e.date.y - 1900; lt.tm_mon = e.date.m - 1; lt.tm_mday = e.date.d;
  lt.tm_hour = e.minute / 60; lt.tm_min = e.minute % 60; lt.tm_sec = e.second;
  lt.tm_wday = osa::cal::weekday(e.date);
  return lt;
}
// str(naive US Eastern datetime)[:19]: "YYYY-MM-DD HH:MM:SS"
inline std::string et_local(int64_t t) {
  struct tm lt = local(t);
  char b[32];
  snprintf(b, sizeof(b), "%04d-%02d-%02d %02d:%02d:%02d", lt.tm_year + 1900, lt.tm_mon + 1, lt.tm_mday, lt.tm_hour,
           lt.tm_min, lt.tm_sec);
  return b;
}
inline int ymd(const struct tm &lt) { return (lt.tm_year + 1900) * 10000 + (lt.tm_mon + 1) * 100 + lt.tm_mday; }
inline std::string ymd_iso(int d) {
  char b[16];
  snprintf(b, sizeof(b), "%04d-%02d-%02d", d / 10000, d / 100 % 100, d % 100);
  return b;
}
// days since 1970-01-01 for a yyyymmdd (weekday arithmetic)
inline int64_t day_number(int d) {
  struct tm t{};
  t.tm_year = d / 10000 - 1900; t.tm_mon = d / 100 % 100 - 1; t.tm_mday = d % 100; t.tm_hour = 12;
  return (int64_t)timegm(&t) / 86400;
}
inline int from_day_number(int64_t n) {
  time_t x = (time_t)(n * 86400 + 43200);
  struct tm t;
  gmtime_r(&x, &t);
  return ymd(t);
}
inline int weekday(int d) { return (int)((day_number(d) + 3) % 7); }      // Monday 0 (1970-01-01 was a Thursday)
// a yyyymmdd as the market calendar's date, and the day's close minute (960, or 780 on an early close day)
inline osa::cal::Date cal_date(int d) { return osa::cal::Date{d / 10000, d / 100 % 100, d % 100}; }
inline bool trading_day(int d) { return osa::cal::is_trading_day(cal_date(d)); }
inline int close_min(int d) { return osa::cal::close_minute(cal_date(d)); }
// A161: the next / previous TRADING day (the market calendar: weekends and exchange holidays skipped). the old OSA's
// pd.offsets.BDay(1) skipped weekends only, so a plan written after the 12/24 close was stamped 12/25 (a holiday).
inline int next_bday(int d) {
  int64_t n = day_number(d);
  do { n++; } while(((n + 3) % 7) >= 5 || !trading_day(from_day_number(n)));
  return from_day_number(n);
}
inline int prev_bday(int d) {
  int64_t n = day_number(d);
  do { n--; } while(((n + 3) % 7) >= 5 || !trading_day(from_day_number(n)));
  return from_day_number(n);
}

}  // namespace osa::sip

#endif
