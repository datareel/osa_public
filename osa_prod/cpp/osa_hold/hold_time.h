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

// hold_time.h: US Eastern times and NYSE trading days for the TAM / FAM hold plans (osa_public
// python/osa_hold/osa_hold/market_days.py and the pandas Timestamp forms the plan files keep). The process runs with
// TZ=America/New_York (hold::set_eastern()).
//
// A time is UTC microseconds (Ts). iso() is pandas' Timestamp.isoformat() of the US Eastern time
// ('2026-10-30T16:00:00-04:00', '.ffffff' when there are microseconds); parse() reads it back (a naive text is US
// Eastern, as et()). A day is a day number (days since 1970-01-01).
//
// NOTICE: Rules based estimate from public market data. It is not financial advice.

#ifndef OSA_HOLD_TIME_H
#define OSA_HOLD_TIME_H

#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <ctime>
#include <map>
#include <optional>
#include <set>
#include <string>

namespace hold {

using Ts = int64_t;                   // UTC microseconds
inline const Ts US = 1000000;
inline const Ts HOUR = 3600 * US, MINUTE = 60 * US, DAY_US = 86400 * US;

inline void set_eastern() { setenv("TZ", "America/New_York", 1); tzset(); }

// ---- civil days
inline int64_t days_from_civil(int y, int m, int d) {
  y -= m <= 2;
  const int64_t era = (y >= 0 ? y : y - 399) / 400;
  const unsigned yoe = (unsigned)(y - era * 400);
  const unsigned doy = (153 * (m + (m > 2 ? -3 : 9)) + 2) / 5 + d - 1;
  const unsigned doe = yoe * 365 + yoe / 4 - yoe / 100 + doy;
  return era * 146097 + (int64_t)doe - 719468;
}
inline void civil_from_days(int64_t z, int &y, int &m, int &d) {
  z += 719468;
  const int64_t era = (z >= 0 ? z : z - 146096) / 146097;
  const unsigned doe = (unsigned)(z - era * 146097);
  const unsigned yoe = (doe - doe / 1460 + doe / 36524 - doe / 146096) / 365;
  const int64_t yy = (int64_t)yoe + era * 400;
  const unsigned doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
  const unsigned mp = (5 * doy + 2) / 153;
  d = (int)(doy - (153 * mp + 2) / 5 + 1);
  m = (int)(mp < 10 ? mp + 3 : mp - 9);
  y = (int)(yy + (m <= 2));
}
inline int weekday(int64_t day) { return (int)(((day + 3) % 7 + 7) % 7); }      // Monday 0
inline std::string day_iso(int64_t day) {
  int y, m, d; civil_from_days(day, y, m, d);
  char b[16]; snprintf(b, sizeof b, "%04d-%02d-%02d", y, m, d); return b;
}
inline bool parse_day(const std::string &s, int64_t &day) {
  int y, m, d;
  if(s.size() < 10 || sscanf(s.c_str(), "%4d-%2d-%2d", &y, &m, &d) != 3) return false;
  day = days_from_civil(y, m, d);
  return true;
}

// ---- US Eastern wall time <-> UTC
struct Wall { int y, mo, d, H, M, S, us, off; int64_t day; };     // off: seconds east of UTC

inline Wall wall(Ts t) {
  int64_t s = t >= 0 ? t / US : -((-t + US - 1) / US);
  int us = (int)(t - s * US);
  time_t x = (time_t)s;
  struct tm l; localtime_r(&x, &l);
  Wall w{l.tm_year + 1900, l.tm_mon + 1, l.tm_mday, l.tm_hour, l.tm_min, l.tm_sec, us, (int)l.tm_gmtoff, 0};
  w.day = days_from_civil(w.y, w.mo, w.d);
  return w;
}
// a US Eastern wall time -> UTC (pandas tz_localize: the first of a repeated hour, a skipped hour moved forward)
inline Ts from_wall(int64_t day, int H, int M, int S = 0, int us = 0) {
  int y, m, d; civil_from_days(day, y, m, d);
  struct tm t{}; t.tm_year = y - 1900; t.tm_mon = m - 1; t.tm_mday = d; t.tm_hour = H; t.tm_min = M; t.tm_sec = S; t.tm_isdst = -1;
  time_t x = mktime(&t);
  return (Ts)x * US + us;
}
inline int64_t et_day(Ts t) { return wall(t).day; }

// pandas Timestamp.isoformat() of the US Eastern time
inline std::string iso(Ts t) {
  Wall w = wall(t);
  char b[48];
  int n = snprintf(b, sizeof b, "%04d-%02d-%02dT%02d:%02d:%02d", w.y, w.mo, w.d, w.H, w.M, w.S);
  if(w.us) n += snprintf(b + n, sizeof b - n, ".%06d", w.us);
  int off = w.off, a = off < 0 ? -off : off;
  snprintf(b + n, sizeof b - n, "%c%02d:%02d", off < 0 ? '-' : '+', a / 3600, a / 60 % 60);
  return b;
}

// pd.Timestamp(text) -> et(): an ISO time with an offset (or Z), or naive US Eastern; a bare date is its midnight
inline std::optional<Ts> parse(const std::string &s) {
  int y, mo, d, H = 0, M = 0, S = 0;
  if(s.size() < 10 || sscanf(s.c_str(), "%4d-%2d-%2d", &y, &mo, &d) != 3) return std::nullopt;
  size_t i = 10;
  long us = 0;
  bool has_off = false;
  int off = 0;
  if(i < s.size() && (s[i] == 'T' || s[i] == ' ')) {
    if(sscanf(s.c_str() + i + 1, "%2d:%2d", &H, &M) != 2) return std::nullopt;
    i += 6;
    if(i < s.size() && s[i] == ':') { S = atoi(s.c_str() + i + 1); i += 3; }
    if(i < s.size() && s[i] == '.') {
      size_t j = i + 1; std::string f;
      while(j < s.size() && isdigit((unsigned char)s[j])) f += s[j++];
      while(f.size() < 6) f += '0';
      us = std::stol(f.substr(0, 6));
      i = j;
    }
  }
  if(i < s.size()) {
    if(s[i] == 'Z') { has_off = true; off = 0; }
    else if(s[i] == '+' || s[i] == '-') {
      int oh = 0, om = 0;
      if(sscanf(s.c_str() + i + 1, "%2d:%2d", &oh, &om) < 1) return std::nullopt;
      off = (oh * 3600 + om * 60) * (s[i] == '-' ? -1 : 1);
      has_off = true;
    }
  }
  int64_t day = days_from_civil(y, mo, d);
  if(has_off) return (Ts)((day * 86400 + H * 3600 + M * 60 + S - off)) * US + us;
  return from_wall(day, H, M, S, (int)us);
}

// strftime of the US Eastern time (%a %b %d %Y %H:%M ...)
inline std::string strf(Ts t, const char *fmt) {
  int64_t s = t >= 0 ? t / US : -((-t + US - 1) / US);
  time_t x = (time_t)s; struct tm l; localtime_r(&x, &l);
  char b[96]; strftime(b, sizeof b, fmt, &l); return b;
}

// ---- NYSE trading days (market_days.holidays; $OSA_MARKET_CLOSED adds days)
inline int64_t nth_weekday(int y, int m, int wd, int n) {
  int64_t first = days_from_civil(y, m, 1);
  return first + ((wd - weekday(first)) % 7 + 7) % 7 + 7 * (n - 1);
}
inline int64_t last_weekday(int y, int m, int wd) {
  int64_t last = days_from_civil(y + (m == 12), m % 12 + 1, 1) - 1;
  return last - ((weekday(last) - wd) % 7 + 7) % 7;
}
inline int64_t observed(int64_t day) { int w = weekday(day); return w == 5 ? day - 1 : w == 6 ? day + 1 : day; }
inline int64_t easter(int year) {
  int a = year % 19, b = year / 100, c = year % 100, d = b / 4, e = b % 4, f = (b + 8) / 25, g = (b - f + 1) / 3;
  int h = (19 * a + b - d - g + 15) % 30, i = c / 4, k = c % 4, lv = (32 + 2 * e + 2 * i - h - k) % 7;
  int m = (a + 11 * h + 22 * lv) / 451, month = (h + lv - 7 * m + 114) / 31, day = (h + lv - 7 * m + 114) % 31 + 1;
  return days_from_civil(year, month, day);
}
inline const std::set<int64_t> &holidays(int year) {
  static std::map<int, std::set<int64_t>> cache;
  auto it = cache.find(year);
  if(it != cache.end()) return it->second;
  std::set<int64_t> h;
  int64_t ny = days_from_civil(year, 1, 1);
  if(weekday(ny) != 5) h.insert(observed(ny));
  h.insert(nth_weekday(year, 1, 0, 3)); h.insert(nth_weekday(year, 2, 0, 3)); h.insert(easter(year) - 2);
  h.insert(last_weekday(year, 5, 0));
  if(year >= 2022) h.insert(observed(days_from_civil(year, 6, 19)));
  h.insert(observed(days_from_civil(year, 7, 4))); h.insert(nth_weekday(year, 9, 0, 1)); h.insert(nth_weekday(year, 11, 3, 4));
  h.insert(observed(days_from_civil(year, 12, 25)));
  if(const char *e = std::getenv("OSA_MARKET_CLOSED")) {
    std::string s = e, cur;
    for(char c : s + ",") {
      if(c != ',') { cur += c; continue; }
      size_t a = cur.find_first_not_of(" \t"), b = cur.find_last_not_of(" \t");
      std::string t = a == std::string::npos ? "" : cur.substr(a, b - a + 1);
      int64_t d;
      int yy, mm, dd;
      if(t.size() == 10 && sscanf(t.c_str(), "%4d-%2d-%2d", &yy, &mm, &dd) == 3 && parse_day(t, d) && yy == year) h.insert(d);
      cur.clear();
    }
  }
  return cache[year] = h;
}
inline bool is_trading_day(int64_t day) {
  int y, m, d; civil_from_days(day, y, m, d);
  return weekday(day) < 5 && !holidays(y).count(day);
}
inline int64_t next_trading_day(int64_t day, int step = 1) {
  day += step;
  while(!is_trading_day(day)) day += step;
  return day;
}
inline Ts close_at(int64_t day) { return from_wall(day, 16, 0); }
// the daily close at or after now (+ days_ahead trading days)
inline Ts next_close(Ts now, int days_ahead = 0) {
  int64_t day = et_day(now);
  if(!is_trading_day(day) || now > close_at(day)) day = next_trading_day(day);
  for(int i = 0; i < days_ahead; i++) day = next_trading_day(day);
  return close_at(day);
}
inline Ts last_close(Ts now) {
  int64_t day = et_day(now);
  if(!is_trading_day(day) || now < close_at(day)) day = next_trading_day(day, -1);
  return close_at(day);
}
// trading days after start's date up to and including end's date
inline int trading_days_between(Ts start, Ts end) {
  int64_t a = et_day(start), b = et_day(end);
  int n = 0;
  while(a < b) { a = next_trading_day(a); if(a <= b) n++; }
  return n;
}
// data.bar_end: an hourly bar that starts at `start` ends an hour later, or 16:00 for the 15:30 bar
inline Ts bar_end(Ts start) { return std::min(start + HOUR, close_at(et_day(start))); }

}  // namespace hold

#endif
