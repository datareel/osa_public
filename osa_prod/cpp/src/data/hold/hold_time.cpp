// SPDX-License-Identifier: GPL-3.0-or-later
#include "hold_time.h"

#include <algorithm>
#include <cctype>
#include <cstdio>
#include <cstdlib>

#include "calendar.h"

namespace osa::hdata {

int64_t day_of(int y, int m, int d) { return cal::days_from_civil(cal::Date{y, m, d}); }

std::string day_iso(int64_t day) { return cal::iso(cal::civil_from_days(static_cast<long>(day))); }

bool parse_day(const std::string &s, int64_t &day) {
  int y, m, d;
  if(s.size() < 10 || std::sscanf(s.c_str(), "%4d-%2d-%2d", &y, &m, &d) != 3) return false;
  day = day_of(y, m, d);
  return true;
}

int weekday_mon0(int64_t day) { return static_cast<int>(((day + 3) % 7 + 7) % 7); }

Wall wall(Us t) {
  int64_t s = t >= 0 ? t / US : -((-t + US - 1) / US);
  int us = static_cast<int>(t - s * US);
  int off = cal::et_offset(s);
  int64_t local = s + off;
  int64_t days = local >= 0 ? local / 86400 : (local - 86399) / 86400;
  int64_t sec = local - days * 86400;
  cal::Date d = cal::civil_from_days(static_cast<long>(days));
  return Wall{d.y, d.m, d.d, static_cast<int>(sec / 3600), static_cast<int>(sec / 60 % 60), static_cast<int>(sec % 60), us, off, days};
}

Us from_wall(int64_t day, int H, int M, int S, int us) {
  return static_cast<Us>(cal::from_et(cal::civil_from_days(static_cast<long>(day)), H * 60 + M, S)) * US + us;
}

int64_t et_day(Us t) { return wall(t).day; }

std::string iso(Us t) {
  Wall w = wall(t);
  char b[48];
  int n = std::snprintf(b, sizeof b, "%04d-%02d-%02dT%02d:%02d:%02d", w.y, w.mo, w.d, w.H, w.M, w.S);
  if(w.us) n += std::snprintf(b + n, sizeof b - static_cast<size_t>(n), ".%06d", w.us);
  int a = w.off < 0 ? -w.off : w.off;
  std::snprintf(b + n, sizeof b - static_cast<size_t>(n), "%c%02d:%02d", w.off < 0 ? '-' : '+', a / 3600, a / 60 % 60);
  return b;
}

std::optional<Us> parse(const std::string &s) {
  int y, mo, d, H = 0, M = 0, S = 0;
  if(s.size() < 10 || std::sscanf(s.c_str(), "%4d-%2d-%2d", &y, &mo, &d) != 3) return std::nullopt;
  size_t i = 10;
  long us = 0;
  bool has_off = false;
  int off = 0;
  if(i < s.size() && (s[i] == 'T' || s[i] == ' ')) {
    if(std::sscanf(s.c_str() + i + 1, "%2d:%2d", &H, &M) != 2) return std::nullopt;
    i += 6;
    if(i < s.size() && s[i] == ':') {
      S = std::atoi(s.c_str() + i + 1);
      i += 3;
    }
    if(i < s.size() && s[i] == '.') {
      size_t j = i + 1;
      std::string f;
      while(j < s.size() && std::isdigit(static_cast<unsigned char>(s[j]))) f += s[j++];
      while(f.size() < 6) f += '0';
      us = std::stol(f.substr(0, 6));
      i = j;
    }
  }
  if(i < s.size()) {
    if(s[i] == 'Z') has_off = true;
    else if(s[i] == '+' || s[i] == '-') {
      int oh = 0, om = 0;
      if(std::sscanf(s.c_str() + i + 1, "%2d:%2d", &oh, &om) < 1) return std::nullopt;
      off = (oh * 3600 + om * 60) * (s[i] == '-' ? -1 : 1);
      has_off = true;
    }
  }
  int64_t day = day_of(y, mo, d);
  if(has_off) return static_cast<Us>(day * 86400 + H * 3600 + M * 60 + S - off) * US + us;
  return from_wall(day, H, M, S, static_cast<int>(us));
}

std::string strf(Us t, const char *fmt) {
  static const char *DAYS[] = {"Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"};
  static const char *MONS[] = {"Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"};
  Wall w = wall(t);
  std::string out;
  char b[16];
  for(const char *p = fmt; *p; p++) {
    if(*p != '%' || !p[1]) {
      out += *p;
      continue;
    }
    switch(*++p) {
      case 'a': out += DAYS[weekday_mon0(w.day)]; break;
      case 'b': out += MONS[w.mo - 1]; break;
      case 'd': std::snprintf(b, sizeof b, "%02d", w.d); out += b; break;
      case 'm': std::snprintf(b, sizeof b, "%02d", w.mo); out += b; break;
      case 'Y': std::snprintf(b, sizeof b, "%04d", w.y); out += b; break;
      case 'H': std::snprintf(b, sizeof b, "%02d", w.H); out += b; break;
      case 'M': std::snprintf(b, sizeof b, "%02d", w.M); out += b; break;
      case 'S': std::snprintf(b, sizeof b, "%02d", w.S); out += b; break;
      case '%': out += '%'; break;
      default: out += '%'; out += *p;
    }
  }
  return out;
}

bool is_trading_day(int64_t day) { return cal::is_trading_day(cal::civil_from_days(static_cast<long>(day))); }

int64_t next_trading_day(int64_t day, int step) {
  day += step;
  while(!is_trading_day(day)) day += step;
  return day;
}

Us close_at(int64_t day) {   // A446: 13:00 on an early close day (it was always 16:00)
  int m = cal::close_minute(cal::civil_from_days(static_cast<long>(day)));
  return from_wall(day, m / 60, m % 60);
}

Us next_close(Us now, int days_ahead) {
  int64_t day = et_day(now);
  if(!is_trading_day(day) || now > close_at(day)) day = next_trading_day(day);
  for(int i = 0; i < days_ahead; i++) day = next_trading_day(day);
  return close_at(day);
}

int trading_days_between(Us start, Us end) {
  int64_t a = et_day(start), b = et_day(end);
  int n = 0;
  while(a < b) {
    a = next_trading_day(a);
    if(a <= b) n++;
  }
  return n;
}

Us bar_end(Us start) { return std::min(start + HOUR_US, close_at(et_day(start))); }

}  // namespace osa::hdata
