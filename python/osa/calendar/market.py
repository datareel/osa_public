# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The ONE market calendar: US Eastern time (DST rules computed, no tz database), NYSE holidays and early closes by
rule, and the sessions of a day (pre 04:00, regular 09:30, post at the close, end 20:00; an early close day closes at
13:00 and its post session ends at 17:00). Times are UTC seconds; minutes are minutes of the US Eastern day.
"""
import enum
from dataclasses import dataclass


@dataclass(frozen=True, order=True)
class Date:
    y: int = 1970
    m: int = 1
    d: int = 1


def days_from_civil(dt):
    """Days since 1970-01-01 (H. Hinnant's algorithm)."""
    y = dt.y - (1 if dt.m <= 2 else 0)
    era = y // 400
    yoe = y - era * 400
    doy = (153 * (dt.m + (-3 if dt.m > 2 else 9)) + 2) // 5 + dt.d - 1
    doe = yoe * 365 + yoe // 4 - yoe // 100 + doy
    return era * 146097 + doe - 719468


def civil_from_days(z):
    z += 719468
    era = z // 146097
    doe = z - era * 146097
    yoe = (doe - doe // 1460 + doe // 36524 - doe // 146096) // 365
    y = yoe + era * 400
    doy = doe - (365 * yoe + yoe // 4 - yoe // 100)
    mp = (5 * doy + 2) // 153
    d = doy - (153 * mp + 2) // 5 + 1
    m = mp + 3 if mp < 10 else mp - 9
    return Date(y + (1 if m <= 2 else 0), m, d)


def weekday(d):
    """0 = Sunday .. 6 = Saturday."""
    return (days_from_civil(d) + 4) % 7


def iso(d):
    """YYYY-MM-DD (C printf %04d: a negative year keeps its sign)."""
    return "%04d-%02d-%02d" % (d.y, d.m, d.d)


def _scan_int(s, i, width):
    """C sscanf %<width>d at s[i]: leading white space skipped, an optional sign counted in the width, then digits.
    (value, next index) or (None, i)."""
    n = len(s)
    while i < n and s[i] in " \t\n\r\f\v":
        i += 1
    j, k = i, i
    if k < n and s[k] in "+-" and width > 1:
        k += 1
    start = k
    while k < n and k - j < width and s[k].isdigit() and s[k].isascii():
        k += 1
    if k == start:
        return None, i
    return int(s[j:k]), k


def _sscanf(s, widths, seps):
    """Values read by a format of %Nd fields separated by literal characters (seps[i] after field i)."""
    out, i = [], 0
    for f, w in enumerate(widths):
        v, i = _scan_int(s, i, w)
        if v is None:
            break
        out.append(v)
        if f < len(seps):
            if i < len(s) and s[i] == seps[f]:
                i += 1
            else:
                break
    return out


def parse_date(s):
    """A Date from "YYYY-MM-DD", or None."""
    if not isinstance(s, str) or len(s) < 10:
        return None
    v = _sscanf(s, (4, 2, 2), "--")
    if len(v) != 3:
        return None
    y, m, d = v
    if m < 1 or m > 12 or d < 1 or d > 31:
        return None
    out = Date(y, m, d)
    return out if civil_from_days(days_from_civil(out)) == out else None


def _nth_weekday(y, m, wd, n):
    """n-th (1..) weekday wd of a month; n = -1: the last."""
    if n > 0:
        off = (wd - weekday(Date(y, m, 1)) + 7) % 7
        return Date(y, m, 1 + off + 7 * (n - 1))
    nxt = Date(y + 1, 1, 1) if m == 12 else Date(y, m + 1, 1)
    last = civil_from_days(days_from_civil(nxt) - 1)
    off = (weekday(last) - wd + 7) % 7
    return Date(y, m, last.d - off)


def et_offset(utc):
    """US Eastern offset from UTC in seconds (-14400 in daylight time, -18000 otherwise), for a UTC time. DST: from
    the second Sunday of March 02:00 local to the first Sunday of November 02:00 local."""
    y = civil_from_days(utc // 86400).y
    start = days_from_civil(_nth_weekday(y, 3, 0, 2)) * 86400 + 7 * 3600    # 07:00 UTC
    end = days_from_civil(_nth_weekday(y, 11, 0, 1)) * 86400 + 6 * 3600     # 06:00 UTC
    return -4 * 3600 if start <= utc < end else -5 * 3600


@dataclass
class EtTime:
    date: Date
    minute: int = 0   # minute of the day, 0..1439
    second: int = 0


def to_et(utc):
    local = utc + et_offset(utc)
    days = local // 86400
    sec = local - days * 86400
    return EtTime(civil_from_days(days), sec // 60, sec % 60)


def from_et(d, minute, second=0):
    local = days_from_civil(d) * 86400 + minute * 60 + second
    as_standard = local + 5 * 3600   # standard time first; daylight time otherwise
    if et_offset(as_standard) == -5 * 3600:
        return as_standard
    return local + 4 * 3600


def parse_time(s):
    """"2026-12-11T09:35:10" (US Eastern, no zone) -> UTC seconds; "...Z" is read as UTC. None when not a time."""
    d = parse_date(s)
    if d is None or len(s) < 16 or s[10] not in "T ":
        return None
    v = _sscanf(s[11:], (2, 2, 2), "::")
    if len(v) < 2:
        return None
    hh, mm = v[0], v[1]
    ss = v[2] if len(v) == 3 else 0
    if hh > 23 or mm > 59 or ss > 60:
        return None
    if s[-1] == "Z":
        return days_from_civil(d) * 86400 + hh * 3600 + mm * 60 + ss
    return from_et(d, hh * 60 + mm, ss)


def et_iso(utc):
    """"2026-12-11T09:35:10" in US Eastern."""
    e = to_et(utc)
    return "%sT%02d:%02d:%02d" % (iso(e.date), e.minute // 60, e.minute % 60, e.second)


def parse_hhmm(s):
    """"HH:MM" -> minute of the day; -1 when not valid."""
    if not isinstance(s, str) or len(s) != 5 or s[2] != ":":
        return -1
    v = _sscanf(s, (2, 2), ":")
    if len(v) != 2:
        return -1
    h, m = v
    if h < 0 or h > 23 or m < 0 or m > 59:
        return -1
    return h * 60 + m


def hhmm(minute):
    return "%02d:%02d" % (minute // 60, minute % 60)


def _easter(y):
    """Anonymous Gregorian algorithm."""
    a, b, c = y % 19, y // 100, y % 100
    d, e, f = b // 4, b % 4, (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = c // 4, c % 4
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    return Date(y, (h + l - 7 * m + 114) // 31, (h + l - 7 * m + 114) % 31 + 1)


def _observed(d):
    """A fixed-date holiday observed on the Friday before (Saturday) or the Monday after (Sunday)."""
    w = weekday(d)
    if w == 6:
        return civil_from_days(days_from_civil(d) - 1)
    if w == 0:
        return civil_from_days(days_from_civil(d) + 1)
    return d


def is_holiday(d):
    """NYSE full-day holiday."""
    y = d.y
    ny = Date(y, 1, 1)
    # New Year's Day: a Saturday New Year is not observed on the Friday before (NYSE rule 7.2)
    if weekday(ny) == 0 and d == Date(y, 1, 2):
        return True
    if weekday(ny) not in (0, 6) and d == ny:
        return True
    if d == _nth_weekday(y, 1, 1, 3):                      # Martin Luther King Jr. Day
        return True
    if d == _nth_weekday(y, 2, 1, 3):                      # Washington's Birthday
        return True
    if d == civil_from_days(days_from_civil(_easter(y)) - 2):   # Good Friday
        return True
    if d == _nth_weekday(y, 5, 1, -1):                     # Memorial Day
        return True
    if y >= 2022 and d == _observed(Date(y, 6, 19)):       # Juneteenth
        return True
    if d == _observed(Date(y, 7, 4)):                      # Independence Day
        return True
    if d == _nth_weekday(y, 9, 1, 1):                      # Labor Day
        return True
    if d == _nth_weekday(y, 11, 4, 4):                     # Thanksgiving
        return True
    if d == _observed(Date(y, 12, 25)):                    # Christmas
        return True
    return False


def is_trading_day(d):
    """A weekday that is not a holiday."""
    return weekday(d) not in (0, 6) and not is_holiday(d)


def is_early_close(d):
    if not is_trading_day(d):
        return False
    w = weekday(d)
    if d == civil_from_days(days_from_civil(_nth_weekday(d.y, 11, 4, 4)) + 1):   # the day after Thanksgiving
        return True
    if d.m == 12 and d.d == 24 and 1 <= w <= 4:            # Christmas Eve, Monday-Thursday
        return True
    if d.m == 7 and d.d == 3 and 1 <= w <= 4:              # July 3, Monday-Thursday
        return True
    return False


def close_minute(d):
    """960 (16:00), or 780 (13:00) on an early close day."""
    return 780 if is_early_close(d) else 960


class Session(enum.Enum):
    Closed = "closed"
    Pre = "pre"
    Regular = "regular"
    Post = "post"


def session_name(s):
    return s.value


def session_end_minute(d, s):
    """The minute a session ends on that day."""
    close = close_minute(d)
    if s == Session.Pre:
        return 570
    if s == Session.Regular:
        return close
    if s == Session.Post:
        return 1200 if close == 960 else 1020
    return 0


def news_fresh_from(utc):
    """A273: when news at utc reaches the cores: utc itself from 04:00 to the post session's end of a trading day;
    news of the closed market (overnight, a weekend, a holiday) waits for the next trading day's 04:00 (12/25 news:
    04:00 on 12/26). Its age counts from there."""
    e = to_et(utc)
    if is_trading_day(e.date):
        if e.minute < 240:
            return from_et(e.date, 240)
        if e.minute < session_end_minute(e.date, Session.Post):
            return utc
    n = days_from_civil(e.date) + 1
    for _ in range(20):
        d = civil_from_days(n)
        if is_trading_day(d):
            return from_et(d, 240)
        n += 1
    return utc


def before_first_input(utc, data_ts, grace_min):
    """12/24: the first runs of the day (news_hot_minute, sip_fast_gainers at 04:00:15) ran before the day's first
    snapshot or scan. True when utc is in the first grace_min minutes of a trading day's pre-market (04:00 ET on) and
    data_ts (the newest input's time; 0 none) is from before that 04:00: the day's first input is not in yet, a wait.
    After the grace a stale input is a failure again."""
    e = to_et(utc)
    if not is_trading_day(e.date) or e.minute < 240 or e.minute >= 240 + grace_min:
        return False
    return data_ts < from_et(e.date, 240)


def session_at(utc):
    e = to_et(utc)
    if not is_trading_day(e.date):
        return Session.Closed
    close = close_minute(e.date)
    if 240 <= e.minute < 570:
        return Session.Pre
    if 570 <= e.minute < close:
        return Session.Regular
    if close <= e.minute < session_end_minute(e.date, Session.Post):
        return Session.Post
    return Session.Closed


# The overnight venue's session (Blue Ocean style, the "boats" feed): 20:00 ET on a day D whose next day D+1 is a
# trading day, to 04:00 ET on D+1. None from Friday 20:00 to Sunday 20:00, none the night before a market holiday.
OVERNIGHT_START_MIN, OVERNIGHT_END_MIN = 20 * 60, 4 * 60


def overnight_day(utc):
    """The trading day an overnight time belongs to (D+1 above), whether or not the session is open: for 20:00-23:59
    the next calendar day, for 00:00-03:59 the same day; for 04:00-19:59 the next day too (the coming night's)."""
    e = to_et(utc)
    return e.date if e.minute < OVERNIGHT_END_MIN else civil_from_days(days_from_civil(e.date) + 1)


def overnight_open(utc):
    m = to_et(utc).minute
    if OVERNIGHT_END_MIN <= m < OVERNIGHT_START_MIN:
        return False
    return is_trading_day(overnight_day(utc))
