# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The times of the TAM / FAM plan books. A time is UTC microseconds (the plan books keep the run's microseconds:
"2026-12-14T20:30:02.491150-05:00"), written as pandas' Timestamp.isoformat() of the US Eastern time; a naive text is
US Eastern. Trading days come from the one calendar. The plans' dates are the nominal 16:00 close of a trading day,
also on an early close day, as the plan books have them."""
import re

from osa.calendar import market as cal

US = 1000000
MINUTE_US = 60 * US
HOUR_US = 3600 * US
DAY_US = 86400 * US


def day_of(y, m, d):
    return cal.days_from_civil(cal.Date(y, m, d))


def day_iso(day):
    return cal.iso(cal.civil_from_days(day))


_DAY = re.compile(r"^\s*([+-]?\d{1,4})-\s*([+-]?\d{1,2})-\s*([+-]?\d{1,2})")


def parse_day(s):
    """"YYYY-MM-DD..." -> the day number, or None."""
    if not isinstance(s, str) or len(s) < 10:
        return None
    m = _DAY.match(s)
    if not m:
        return None
    return day_of(int(m.group(1)), int(m.group(2)), int(m.group(3)))


def weekday_mon0(day):
    """Monday 0 .. Sunday 6"""
    return (day + 3) % 7


class Wall:
    __slots__ = ("y", "mo", "d", "H", "M", "S", "us", "off", "day")


def wall(t):
    s = t // US
    us = t - s * US
    off = cal.et_offset(s)
    local = s + off
    days = local // 86400
    sec = local - days * 86400
    d = cal.civil_from_days(days)
    w = Wall()
    w.y, w.mo, w.d, w.H, w.M, w.S, w.us, w.off, w.day = d.y, d.m, d.d, sec // 3600, sec // 60 % 60, sec % 60, us, off, days
    return w


def from_wall(day, H, M, S=0, us=0):
    return cal.from_et(cal.civil_from_days(day), H * 60 + M, S) * US + us


def et_day(t):
    return wall(t).day


def iso(t):
    """"2026-10-30T16:00:00-04:00" (".ffffff" when there are microseconds)"""
    w = wall(t)
    b = "%04d-%02d-%02dT%02d:%02d:%02d" % (w.y, w.mo, w.d, w.H, w.M, w.S)
    if w.us:
        b += ".%06d" % w.us
    a = -w.off if w.off < 0 else w.off
    return b + "%s%02d:%02d" % ("-" if w.off < 0 else "+", a // 3600, a // 60 % 60)


def _scan2(s, i):
    """C sscanf %2d at s[i] (white space skipped, a sign counted in the width): (value, next) or (None, i)."""
    n = len(s)
    while i < n and s[i] in " \t\n\r\f\v":
        i += 1
    j = i
    if j < n and s[j] in "+-":
        j += 1
    k = j
    while k < n and k - i < 2 and s[k].isdigit() and s[k].isascii():
        k += 1
    if k == j:
        return None, i
    return int(s[i:k]), k


def _atoi(s):
    m = re.match(r"\s*([+-]?\d+)", s)
    return int(m.group(1)) if m else 0


def parse(s):
    """An ISO time with an offset or Z, or naive US Eastern; a date = its midnight. None when not a time."""
    if not isinstance(s, str) or len(s) < 10:
        return None
    m = _DAY.match(s)
    if not m:
        return None
    y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
    H = M = S = 0
    i = 10
    us = 0
    has_off = False
    off = 0
    if i < len(s) and s[i] in "T ":
        H, j = _scan2(s, i + 1)
        if H is None or j >= len(s) or s[j] != ":":
            return None
        M, j = _scan2(s, j + 1)
        if M is None:
            return None
        i += 6
        if i < len(s) and s[i] == ":":
            S = _atoi(s[i + 1:])
            i += 3
        if i < len(s) and s[i] == ".":
            j = i + 1
            f = ""
            while j < len(s) and s[j].isdigit() and s[j].isascii():
                f += s[j]
                j += 1
            f = (f + "000000")[:6]
            us = int(f)
            i = j
    if i < len(s):
        if s[i] == "Z":
            has_off = True
        elif s[i] in "+-":
            oh, j = _scan2(s, i + 1)
            if oh is None:
                return None
            om = 0
            if j < len(s) and s[j] == ":":
                v, _ = _scan2(s, j + 1)
                if v is not None:
                    om = v
            off = (oh * 3600 + om * 60) * (-1 if s[i] == "-" else 1)
            has_off = True
    day = day_of(y, mo, d)
    if has_off:
        return (day * 86400 + H * 3600 + M * 60 + S - off) * US + us
    return from_wall(day, H, M, S, us)


_DAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
_MONS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def strf(t, fmt):
    """strftime of the US Eastern time; supports %a %b %d %m %Y %H %M %S %%"""
    w = wall(t)
    out = []
    i, n = 0, len(fmt)
    while i < n:
        c = fmt[i]
        if c != "%" or i + 1 >= n:
            out.append(c)
            i += 1
            continue
        k = fmt[i + 1]
        i += 2
        if k == "a":
            out.append(_DAYS[weekday_mon0(w.day)])
        elif k == "b":
            out.append(_MONS[w.mo - 1])
        elif k == "d":
            out.append("%02d" % w.d)
        elif k == "m":
            out.append("%02d" % w.mo)
        elif k == "Y":
            out.append("%04d" % w.y)
        elif k == "H":
            out.append("%02d" % w.H)
        elif k == "M":
            out.append("%02d" % w.M)
        elif k == "S":
            out.append("%02d" % w.S)
        elif k == "%":
            out.append("%")
        else:
            out.append("%" + k)
    return "".join(out)


def is_trading_day(day):
    return cal.is_trading_day(cal.civil_from_days(day))


def next_trading_day(day, step=1):
    day += step
    while not is_trading_day(day):
        day += step
    return day


def close_at(day):
    """the close of that day: 16:00 ET, 13:00 on an early close day (A446: it was always 16:00)"""
    m = cal.close_minute(cal.civil_from_days(int(day)))
    return from_wall(day, m // 60, m % 60)


def next_close(now, days_ahead=0):
    """the close at or after now (+ trading days)"""
    day = et_day(now)
    if not is_trading_day(day) or now > close_at(day):
        day = next_trading_day(day)
    for _ in range(days_ahead):
        day = next_trading_day(day)
    return close_at(day)


def trading_days_between(start, end):
    """trading days after start's date up to and including end's date"""
    a, b = et_day(start), et_day(end)
    n = 0
    while a < b:
        a = next_trading_day(a)
        if a <= b:
            n += 1
    return n


def bar_end(start):
    """an hourly bar ends an hour later, or at 16:00"""
    return min(start + HOUR_US, close_at(et_day(start)))
