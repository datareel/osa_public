// SPDX-License-Identifier: GPL-3.0-or-later
// hold_time.h: the times of the TAM / FAM plan books. A time is UTC microseconds (the plan books keep the run's
// microseconds: "2026-12-14T20:30:02.491150-05:00"). Written as pandas' Timestamp.isoformat() of the US Eastern time;
// a naive text is US Eastern. Trading days come from the one calendar (cpp/src/calendar). The plans' dates are the
// nominal 16:00 close of a trading day, also on an early close day, as the old OSA's plan books have them (its plan
// engine knows no early close; the website and osa_prod's hold trader read these times as written).
#ifndef OSA_HDATA_HOLD_TIME_H
#define OSA_HDATA_HOLD_TIME_H

#include <cstdint>
#include <optional>
#include <string>

namespace osa::hdata {

using Us = int64_t;   // UTC microseconds
constexpr Us US = 1000000, MINUTE_US = 60 * US, HOUR_US = 3600 * US, DAY_US = 86400 * US;

// day numbers (days since 1970-01-01)
int64_t day_of(int y, int m, int d);
std::string day_iso(int64_t day);
bool parse_day(const std::string &s, int64_t &day);
int weekday_mon0(int64_t day);   // Monday 0 .. Sunday 6

struct Wall {
  int y, mo, d, H, M, S, us, off;   // off: seconds east of UTC
  int64_t day;
};
Wall wall(Us t);
Us from_wall(int64_t day, int H, int M, int S = 0, int us = 0);
int64_t et_day(Us t);

std::string iso(Us t);                         // "2026-10-30T16:00:00-04:00" (".ffffff" when there are microseconds)
std::optional<Us> parse(const std::string &s);  // an ISO time with an offset or Z, or naive US Eastern; a date = its midnight
// strftime of the US Eastern time; supports %a %b %d %m %Y %H %M %S %%
std::string strf(Us t, const char *fmt);

bool is_trading_day(int64_t day);
int64_t next_trading_day(int64_t day, int step = 1);
Us close_at(int64_t day);                       // the close of that day: 16:00 ET, 13:00 on an early close day
Us next_close(Us now, int days_ahead = 0);       // the close at or after now (+ trading days)
int trading_days_between(Us start, Us end);      // trading days after start's date up to and including end's date
Us bar_end(Us start);                            // an hourly bar ends an hour later, or at the close

}  // namespace osa::hdata

#endif
