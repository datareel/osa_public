# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
US stock market days and close times for the swing (TAM) and long hold (FAM) plans.

Every time is US Eastern. A trading day is a weekday that is not a New York Stock Exchange holiday; its
daily bar closes at 16:00 ET. Weekly bars close with the week's last trading day (usually Friday 16:00).
Early closes (13:00 on the day after Thanksgiving, Christmas Eve and some July 3rds) are treated as full
days: a plan's dates are estimates, and the hourly bars still show when a level traded.

NYSE holidays (rules, so no yearly list to keep up): New Year's Day (Sunday -> Monday; a Saturday New
Year's Day is not made up), Martin Luther King Jr. Day (third Monday of January), Washington's Birthday
(third Monday of February), Good Friday, Memorial Day (last Monday of May), Juneteenth (from 2022),
Independence Day, Labor Day (first Monday of September), Thanksgiving (fourth Thursday of November) and
Christmas. Juneteenth, Independence Day and Christmas move to Friday when they fall on a Saturday and to
Monday on a Sunday. Extra closed days (a national day of mourning) go in $OSA_MARKET_CLOSED, comma
separated YYYY-MM-DD dates.
"""

from __future__ import annotations

import datetime as dt
import functools
import os

import pandas as pd

MARKET_TZ = 'America/New_York'
CLOSE_HOUR = 16
OPEN_TIME = dt.time(9, 30)


def et(ts) -> pd.Timestamp:
    """Any time as a US Eastern timestamp (a naive time is taken as Eastern)."""
    ts = pd.Timestamp(ts)
    return ts.tz_localize(MARKET_TZ) if ts.tzinfo is None else ts.tz_convert(MARKET_TZ)


def _easter(year: int) -> dt.date:
    """Gregorian Easter Sunday (anonymous Gregorian algorithm)."""
    a, b, c = year % 19, year // 100, year % 100
    d, e = b // 4, b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = c // 4, c % 4
    lv = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * lv) // 451
    month = (h + lv - 7 * m + 114) // 31
    day = (h + lv - 7 * m + 114) % 31 + 1
    return dt.date(year, month, day)


def _nth_weekday(year: int, month: int, weekday: int, n: int) -> dt.date:
    first = dt.date(year, month, 1)
    return first + dt.timedelta(days=(weekday - first.weekday()) % 7 + 7 * (n - 1))


def _last_weekday(year: int, month: int, weekday: int) -> dt.date:
    last = dt.date(year + (month == 12), month % 12 + 1, 1) - dt.timedelta(days=1)
    return last - dt.timedelta(days=(last.weekday() - weekday) % 7)


def _observed(day: dt.date) -> dt.date:
    return day - dt.timedelta(days=1) if day.weekday() == 5 else day + dt.timedelta(days=1) if day.weekday() == 6 \
        else day


@functools.lru_cache(maxsize=64)
def holidays(year: int) -> frozenset:
    days = set()
    new_year = dt.date(year, 1, 1)
    if new_year.weekday() != 5:
        days.add(_observed(new_year))
    days.add(_nth_weekday(year, 1, 0, 3))                  # Martin Luther King Jr. Day
    days.add(_nth_weekday(year, 2, 0, 3))                  # Washington's Birthday
    days.add(_easter(year) - dt.timedelta(days=2))         # Good Friday
    days.add(_last_weekday(year, 5, 0))                    # Memorial Day
    if year >= 2022:
        days.add(_observed(dt.date(year, 6, 19)))          # Juneteenth
    days.add(_observed(dt.date(year, 7, 4)))               # Independence Day
    days.add(_nth_weekday(year, 9, 0, 1))                  # Labor Day
    days.add(_nth_weekday(year, 11, 3, 4))                 # Thanksgiving
    days.add(_observed(dt.date(year, 12, 25)))             # Christmas
    for text in (os.environ.get('OSA_MARKET_CLOSED') or '').split(','):
        try:
            extra = dt.date.fromisoformat(text.strip())
        except ValueError:
            continue
        if extra.year == year:
            days.add(extra)
    return frozenset(days)


def is_trading_day(day) -> bool:
    day = day.date() if isinstance(day, (dt.datetime, pd.Timestamp)) else day
    return day.weekday() < 5 and day not in holidays(day.year)


def next_trading_day(day: dt.date, step: int = 1) -> dt.date:
    """The next (step 1) or previous (step -1) trading day after `day`."""
    day += dt.timedelta(days=step)
    while not is_trading_day(day):
        day += dt.timedelta(days=step)
    return day


def close_at(day) -> pd.Timestamp:
    """16:00 ET of a day."""
    day = day.date() if isinstance(day, (dt.datetime, pd.Timestamp)) else day
    return pd.Timestamp(dt.datetime.combine(day, dt.time(CLOSE_HOUR)), tz=MARKET_TZ)


def close_time(bar_label) -> pd.Timestamp:
    """When a daily (or weekly) bar labelled with its date closes: that date at 16:00 ET."""
    return close_at(pd.Timestamp(bar_label).date())


def next_close(now, days_ahead: int = 0) -> pd.Timestamp:
    """The daily close at or after `now` (today's 16:00 on a trading day before the close, else the next
    trading day's), plus days_ahead trading days, in US Eastern time."""
    now = et(now)
    day = now.date()
    if not is_trading_day(day) or now > close_at(day):
        day = next_trading_day(day)
    for _ in range(int(days_ahead)):
        day = next_trading_day(day)
    return close_at(day)


def last_close(now) -> pd.Timestamp:
    """The latest daily close at or before `now`."""
    now = et(now)
    day = now.date()
    if not is_trading_day(day) or now < close_at(day):
        day = next_trading_day(day, -1)
    return close_at(day)


def is_open(now) -> bool:
    """True during the regular session, 9:30-16:00 ET on a trading day."""
    now = et(now)
    return is_trading_day(now.date()) and OPEN_TIME <= now.time() < dt.time(CLOSE_HOUR)


def trading_days_between(start, end) -> int:
    """Trading days after `start`'s date up to and including `end`'s date."""
    a, b = et(start).date(), et(end).date()
    n = 0
    while a < b:
        a = next_trading_day(a)
        n += a <= b
    return n
