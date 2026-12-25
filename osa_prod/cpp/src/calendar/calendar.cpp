// SPDX-License-Identifier: GPL-3.0-or-later
#include "calendar.h"

#include <cstdio>

namespace osa::cal {

long days_from_civil(const Date &dt) {   // H. Hinnant's algorithm
  int y = dt.y - (dt.m <= 2);
  long era = (y >= 0 ? y : y - 399) / 400;
  unsigned yoe = static_cast<unsigned>(y - era * 400);
  unsigned doy = (153 * (dt.m + (dt.m > 2 ? -3 : 9)) + 2) / 5 + dt.d - 1;
  unsigned doe = yoe * 365 + yoe / 4 - yoe / 100 + doy;
  return era * 146097 + static_cast<long>(doe) - 719468;
}

Date civil_from_days(long z) {
  z += 719468;
  long era = (z >= 0 ? z : z - 146096) / 146097;
  unsigned doe = static_cast<unsigned>(z - era * 146097);
  unsigned yoe = (doe - doe / 1460 + doe / 36524 - doe / 146096) / 365;
  long y = static_cast<long>(yoe) + era * 400;
  unsigned doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
  unsigned mp = (5 * doy + 2) / 153;
  unsigned d = doy - (153 * mp + 2) / 5 + 1;
  unsigned m = mp < 10 ? mp + 3 : mp - 9;
  return Date{static_cast<int>(y + (m <= 2)), static_cast<int>(m), static_cast<int>(d)};
}

int weekday(const Date &d) {
  long z = days_from_civil(d);
  return static_cast<int>(z >= -4 ? (z + 4) % 7 : (z + 5) % 7 + 6);
}

std::string iso(const Date &d) {
  char b[16];
  std::snprintf(b, sizeof b, "%04d-%02d-%02d", d.y, d.m, d.d);
  return b;
}

bool parse_date(const std::string &s, Date &out) {
  int y, m, d;
  if(s.size() < 10 || std::sscanf(s.c_str(), "%4d-%2d-%2d", &y, &m, &d) != 3) return false;
  if(m < 1 || m > 12 || d < 1 || d > 31) return false;
  out = Date{y, m, d};
  return iso(civil_from_days(days_from_civil(out))) == iso(out);
}

static Date nth_weekday(int y, int m, int wd, int n) {   // n-th (1..) weekday wd of a month; n = -1: the last
  if(n > 0) {
    Date first{y, m, 1};
    int off = (wd - weekday(first) + 7) % 7;
    return Date{y, m, 1 + off + 7 * (n - 1)};
  }
  Date next = m == 12 ? Date{y + 1, 1, 1} : Date{y, m + 1, 1};
  Date last = civil_from_days(days_from_civil(next) - 1);
  int off = (weekday(last) - wd + 7) % 7;
  return Date{y, m, last.d - off};
}

// DST: from the second Sunday of March 02:00 local to the first Sunday of November 02:00 local
int et_offset(Ts utc) {
  long days = static_cast<long>(utc >= 0 ? utc / 86400 : (utc - 86399) / 86400);
  int y = civil_from_days(days).y;
  Ts start = static_cast<Ts>(days_from_civil(nth_weekday(y, 3, 0, 2))) * 86400 + 2 * 3600 + 5 * 3600;   // 07:00 UTC
  Ts end = static_cast<Ts>(days_from_civil(nth_weekday(y, 11, 0, 1))) * 86400 + 2 * 3600 + 4 * 3600;   // 06:00 UTC
  return (utc >= start && utc < end) ? -4 * 3600 : -5 * 3600;
}

EtTime to_et(Ts utc) {
  Ts local = utc + et_offset(utc);
  long days = static_cast<long>(local >= 0 ? local / 86400 : (local - 86399) / 86400);
  long sec = static_cast<long>(local - static_cast<Ts>(days) * 86400);
  return EtTime{civil_from_days(days), static_cast<int>(sec / 60), static_cast<int>(sec % 60)};
}

Ts from_et(const Date &d, int minute, int second) {
  Ts local = static_cast<Ts>(days_from_civil(d)) * 86400 + minute * 60 + second;
  Ts as_standard = local + 5 * 3600;   // standard time first; daylight time otherwise
  if(et_offset(as_standard) == -5 * 3600) return as_standard;
  return local + 4 * 3600;
}

bool parse_time(const std::string &s, Ts &out) {
  Date d;
  int hh = 0, mm = 0, ss = 0;
  if(!parse_date(s, d) || s.size() < 16 || (s[10] != 'T' && s[10] != ' ')) return false;
  int n = std::sscanf(s.c_str() + 11, "%2d:%2d:%2d", &hh, &mm, &ss);
  if(n < 2 || hh > 23 || mm > 59 || ss > 60) return false;
  if(n == 2) ss = 0;
  if(s.back() == 'Z') out = static_cast<Ts>(days_from_civil(d)) * 86400 + hh * 3600 + mm * 60 + ss;
  else out = from_et(d, hh * 60 + mm, ss);
  return true;
}

std::string et_iso(Ts utc) {
  EtTime e = to_et(utc);
  char b[32];
  std::snprintf(b, sizeof b, "%sT%02d:%02d:%02d", iso(e.date).c_str(), e.minute / 60, e.minute % 60, e.second);
  return b;
}

int parse_hhmm(const std::string &s) {
  int h, m;
  if(s.size() != 5 || s[2] != ':' || std::sscanf(s.c_str(), "%2d:%2d", &h, &m) != 2) return -1;
  if(h < 0 || h > 23 || m < 0 || m > 59) return -1;
  return h * 60 + m;
}

std::string hhmm(int minute) {
  char b[16];
  std::snprintf(b, sizeof b, "%02d:%02d", minute / 60, minute % 60);
  return b;
}

static Date easter(int y) {   // anonymous Gregorian algorithm
  int a = y % 19, b = y / 100, c = y % 100, d = b / 4, e = b % 4, f = (b + 8) / 25, g = (b - f + 1) / 3;
  int h = (19 * a + b - d - g + 15) % 30, i = c / 4, k = c % 4, l = (32 + 2 * e + 2 * i - h - k) % 7;
  int m = (a + 11 * h + 22 * l) / 451, mo = (h + l - 7 * m + 114) / 31, da = (h + l - 7 * m + 114) % 31 + 1;
  return Date{y, mo, da};
}

// A fixed-date holiday observed on the Friday before (Saturday) or the Monday after (Sunday)
static Date observed(const Date &d) {
  int w = weekday(d);
  if(w == 6) return civil_from_days(days_from_civil(d) - 1);
  if(w == 0) return civil_from_days(days_from_civil(d) + 1);
  return d;
}

bool is_holiday(const Date &d) {
  int y = d.y;
  // New Year's Day: a Saturday New Year is not observed on the Friday before (NYSE rule 7.2)
  Date ny{y, 1, 1};
  if(weekday(ny) == 0 && d == Date{y, 1, 2}) return true;
  if(weekday(ny) != 0 && weekday(ny) != 6 && d == ny) return true;
  if(d == nth_weekday(y, 1, 1, 3)) return true;                      // Martin Luther King Jr. Day
  if(d == nth_weekday(y, 2, 1, 3)) return true;                      // Washington's Birthday
  Date good_friday = civil_from_days(days_from_civil(easter(y)) - 2);
  if(d == good_friday) return true;
  if(d == nth_weekday(y, 5, 1, -1)) return true;                     // Memorial Day
  if(y >= 2022 && d == observed(Date{y, 6, 19})) return true;        // Juneteenth
  if(d == observed(Date{y, 7, 4})) return true;                      // Independence Day
  if(d == nth_weekday(y, 9, 1, 1)) return true;                      // Labor Day
  if(d == nth_weekday(y, 11, 4, 4)) return true;                     // Thanksgiving
  if(d == observed(Date{y, 12, 25})) return true;                    // Christmas
  return false;
}

bool is_trading_day(const Date &d) {
  int w = weekday(d);
  return w != 0 && w != 6 && !is_holiday(d);
}

bool is_early_close(const Date &d) {
  if(!is_trading_day(d)) return false;
  int w = weekday(d);
  Date thanksgiving = nth_weekday(d.y, 11, 4, 4);
  if(d == civil_from_days(days_from_civil(thanksgiving) + 1)) return true;   // the day after Thanksgiving
  if(d.m == 12 && d.d == 24 && w >= 1 && w <= 4) return true;               // Christmas Eve, Monday-Thursday
  if(d.m == 7 && d.d == 3 && w >= 1 && w <= 4) return true;                 // July 3, Monday-Thursday
  return false;
}

int close_minute(const Date &d) { return is_early_close(d) ? 780 : 960; }

const char *session_name(Session s) {
  switch(s) {
    case Session::Pre: return "pre";
    case Session::Regular: return "regular";
    case Session::Post: return "post";
    default: return "closed";
  }
}

int session_end_minute(const Date &d, Session s) {
  int close = close_minute(d);
  switch(s) {
    case Session::Pre: return 570;
    case Session::Regular: return close;
    case Session::Post: return close == 960 ? 1200 : 1020;
    default: return 0;
  }
}

Ts news_fresh_from(Ts utc) {
  EtTime e = to_et(utc);
  if(is_trading_day(e.date)) {
    if(e.minute < 240) return from_et(e.date, 240);
    if(e.minute < session_end_minute(e.date, Session::Post)) return utc;
  }
  long n = days_from_civil(e.date) + 1;
  for(int i = 0; i < 20; i++, n++) {
    Date d = civil_from_days(n);
    if(is_trading_day(d)) return from_et(d, 240);
  }
  return utc;
}

bool before_first_input(Ts utc, Ts data_ts, int grace_min) {
  EtTime et = to_et(utc);
  if(!is_trading_day(et.date) || et.minute < 240 || et.minute >= 240 + grace_min) return false;
  return data_ts < from_et(et.date, 240);
}

Session session_at(Ts utc) {
  EtTime e = to_et(utc);
  if(!is_trading_day(e.date)) return Session::Closed;
  int close = close_minute(e.date);
  if(e.minute >= 240 && e.minute < 570) return Session::Pre;
  if(e.minute >= 570 && e.minute < close) return Session::Regular;
  if(e.minute >= close && e.minute < session_end_minute(e.date, Session::Post)) return Session::Post;
  return Session::Closed;
}

Date overnight_day(Ts utc) {
  EtTime e = to_et(utc);
  return e.minute < OVERNIGHT_END_MIN ? e.date : civil_from_days(days_from_civil(e.date) + 1);
}

bool overnight_open(Ts utc) {
  int m = to_et(utc).minute;
  if(m >= OVERNIGHT_END_MIN && m < OVERNIGHT_START_MIN) return false;
  return is_trading_day(overnight_day(utc));
}

}  // namespace osa::cal
