# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""Trading days and sessions in US Eastern time."""

from __future__ import annotations

import datetime
import json
import os

from ..items import _et

PRE, REGULAR, POST, CLOSED = 'pre', 'regular', 'post', 'closed'
T_PRE, T_OPEN, T_CLOSE, T_END = datetime.time(4, 0), datetime.time(9, 30), datetime.time(16, 0), datetime.time(20, 0)

# NYSE full-day holidays (the SIP manager's list only starts late 2026)
HOLIDAYS = {'2026-01-01', '2026-01-19', '2026-02-16', '2026-04-03', '2026-05-25', '2026-06-19', '2026-07-03',
            '2026-09-07', '2026-11-26', '2026-12-25'}


def holidays(data: str | None = None) -> set:
    out = set(HOLIDAYS)
    if data:
        from ..config_paths import state_config        # etc/<manager>/config.json, else the old var/ one
        for path in (state_config(os.path.join(data, 'var', 'osa_sip_manager')),
                     state_config(os.path.join(data, 'var', 'osa_news_manager'))):
            try:
                with open(path, encoding='utf-8') as handle:
                    out |= set(json.load(handle).get('holidays') or [])
            except (OSError, ValueError):
                pass
    return out


def is_trading_day(day: str, hol: set) -> bool:
    return datetime.date.fromisoformat(day).weekday() < 5 and day not in hol


def trading_days(start: str, end: str, hol: set) -> list:
    d, last, out = datetime.date.fromisoformat(start), datetime.date.fromisoformat(end), []
    while d <= last:
        if is_trading_day(d.isoformat(), hol):
            out.append(d.isoformat())
        d += datetime.timedelta(days=1)
    return out


def prev_trading_days(day: str, n: int, hol: set) -> list:
    """The n trading days before day, oldest first."""
    d, out = datetime.date.fromisoformat(day), []
    while len(out) < n:
        d -= datetime.timedelta(days=1)
        if is_trading_day(d.isoformat(), hol):
            out.append(d.isoformat())
    return out[::-1]


def next_trading_day(day: str, hol: set) -> str:
    d = datetime.date.fromisoformat(day)
    while True:
        d += datetime.timedelta(days=1)
        if is_trading_day(d.isoformat(), hol):
            return d.isoformat()


def et(ts: datetime.datetime) -> datetime.datetime:
    return ts.astimezone(_et())


def at(day: str, t: datetime.time) -> datetime.datetime:
    """An ET wall time on day as an aware UTC datetime."""
    d = datetime.date.fromisoformat(day)
    return datetime.datetime.combine(d, t, tzinfo=_et()).astimezone(datetime.timezone.utc)


def epoch(day: str, t: datetime.time) -> int:
    return int(at(day, t).timestamp())


def session_of(ts: datetime.datetime, hol: set) -> tuple:
    """(ET day, session): pre / regular / post on a trading day, else closed."""
    t = et(ts)
    day = t.date().isoformat()
    if not is_trading_day(day, hol):
        return day, CLOSED
    tt = t.time()
    if T_PRE <= tt < T_OPEN:
        return day, PRE
    if T_OPEN <= tt < T_CLOSE:
        return day, REGULAR
    if T_CLOSE <= tt < T_END:
        return day, POST
    return day, CLOSED


def next_session_day(ts: datetime.datetime, hol: set) -> str:
    """The trading day whose 4:00 pre-market is the first after ts."""
    t = et(ts)
    day = t.date().isoformat()
    if is_trading_day(day, hol) and t.time() < T_PRE:
        return day
    return next_trading_day(day, hol)


def bounds(day: str) -> dict:
    """Epoch seconds of the session edges of day."""
    return {'pre': epoch(day, T_PRE), 'open': epoch(day, T_OPEN), 'close': epoch(day, T_CLOSE),
            'end': epoch(day, T_END)}


def price_bucket(price) -> str:
    if price is None:
        return 'unknown'
    if price < 1:
        return '<1'
    if price < 5:
        return '1-5'
    if price < 20:
        return '5-20'
    return '>20'
