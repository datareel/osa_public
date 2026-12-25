// SPDX-License-Identifier: GPL-3.0-or-later
// calendar.h: the ONE market calendar of the C++ engine (osa_public cpp/): US Eastern time (DST rules computed, no tz database), NYSE
// holidays and early closes by rule, and the sessions of a day (pre 04:00, regular 09:30, post at the close, end
// 20:00; an early close day closes at 13:00 and its post session ends at 17:00).
#ifndef OSA_CALENDAR_H
#define OSA_CALENDAR_H

#include <string>

#include "types.h"

namespace osa::cal {

struct Date {
  int y = 1970, m = 1, d = 1;
  bool operator==(const Date &o) const { return y == o.y && m == o.m && d == o.d; }
  bool operator!=(const Date &o) const { return !(*this == o); }
  bool operator<(const Date &o) const { return y != o.y ? y < o.y : m != o.m ? m < o.m : d < o.d; }
};

long days_from_civil(const Date &d);   // days since 1970-01-01
Date civil_from_days(long z);
int weekday(const Date &d);            // 0 = Sunday .. 6 = Saturday
std::string iso(const Date &d);        // YYYY-MM-DD
bool parse_date(const std::string &s, Date &out);

// US Eastern offset from UTC, in seconds (-14400 in daylight time, -18000 otherwise), for a UTC time
int et_offset(Ts utc);
struct EtTime {
  Date date;
  int minute = 0;   // minute of the day, 0..1439
  int second = 0;
};
EtTime to_et(Ts utc);
Ts from_et(const Date &d, int minute, int second = 0);
// "2026-12-11T09:35:10" (US Eastern, no zone) -> UTC; "...Z" is read as UTC. false when not a time
bool parse_time(const std::string &s, Ts &out);
std::string et_iso(Ts utc);            // "2026-12-11T09:35:10" in US Eastern
// "HH:MM" -> minute of the day; -1 when not valid
int parse_hhmm(const std::string &s);
std::string hhmm(int minute);

bool is_holiday(const Date &d);        // NYSE full-day holiday
bool is_trading_day(const Date &d);    // a weekday that is not a holiday
int close_minute(const Date &d);       // 960 (16:00), or 780 (13:00) on an early close day
bool is_early_close(const Date &d);

enum class Session { Closed, Pre, Regular, Post };
const char *session_name(Session s);
Session session_at(Ts utc);
int session_end_minute(const Date &d, Session s);   // the minute a session ends on that day
// 12/24: the first runs of the day (news_hot_minute, sip_fast_gainers at 04:00:15) ran before the day's first
// snapshot or scan. True when utc is in the first grace_min minutes of a trading day's pre-market (04:00 ET on) and
// data_ts (the newest input's time; 0 none) is from before that 04:00: the day's first input is not in yet, a wait.
// After the grace a stale input is a failure again.
bool before_first_input(Ts utc, Ts data_ts, int grace_min);
// A273: when news at utc reaches the cores: utc itself from 04:00 to the post session's end of a trading day;
// news of the closed market (overnight, a weekend, a holiday) waits for the next trading day's 04:00 (12/25 news:
// 04:00 on 12/26). Its age counts from there.
Ts news_fresh_from(Ts utc);

// The overnight venue's session (Blue Ocean style, the "boats" feed): 20:00 ET on a day D whose next day D+1 is a
// trading day, to 04:00 ET on D+1. None from Friday 20:00 to Sunday 20:00, none the night before a market holiday.
constexpr int OVERNIGHT_START_MIN = 20 * 60, OVERNIGHT_END_MIN = 4 * 60;
bool overnight_open(Ts utc);
// the trading day an overnight time belongs to (D+1 above), whether or not the session is open: for 20:00-23:59 the
// next calendar day, for 00:00-03:59 the same day; for 04:00-19:59 the next day too (the coming night's)
Date overnight_day(Ts utc);

}  // namespace osa::cal

#endif
