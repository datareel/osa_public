# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
US market early closes (half days): the one reader for Python. cpp/osa_managers/market_calendar.h is the C++ twin,
same list, same rules (keep them in step).

The list lives next to the market holidays in the SIP manager's config ($OSAetc/osa_sip_manager/config.json, else
the old $OSAvar/osa_sip_manager/config.json):

    "early_closes": {"2026-11-27": "13:00", "2026-12-24": "13:00"}

merged over EARLY_CLOSES below (a day set to null or "" in the config is a normal day). Source of the built-in
list: NYSE holidays and trading hours, https://www.nyse.com/markets/hours-calendars (read 2026-11-11): "Each
market will close early at 1:00 p.m. ... on Friday, November 27, 2026, Friday, November 26, 2027, and Friday,
November 24, 2028 (the day after Thanksgiving)", "... on Thursday, December 24, 2026", "... on Monday, July 3,
2028"; the late trading sessions close at 5:00 p.m. on those days. No July 2 2027 or Christmas Eve 2027 early
close is listed (2027-12-24 is the observed Christmas holiday).

On an early close day every time of day keyed to the 16:00 close or the 20:00 extended end moves (shift_minute):
  * 15:00-20:00 moves back by (16:00 - close): 15:55 -> 12:55, 16:05 -> 13:05, 19:55 -> 16:55, 20:00 -> 17:00
  * a time after the hour before the early close and before 15:00 (12:00-15:00 for a 13:00 close) becomes
    that hour (12:00): a window [10:30, 15:00] ends at 12:00 and the [15:00, 16:00] one becomes [12:00, 13:00]
  * the rest (before 12:00, after 20:00) is unchanged
Normal days are untouched.
"""

from __future__ import annotations

import datetime
import json
import os
from pathlib import Path

REGULAR_CLOSE = 16 * 60
EXTENDED_END = 20 * 60
CLOSE_HOUR_BEFORE = 15 * 60

EARLY_CLOSES = {
    '2026-11-27': '13:00',      # day after Thanksgiving
    '2026-12-24': '13:00',      # Christmas Eve
    '2027-11-26': '13:00',      # day after Thanksgiving
    '2028-07-03': '13:00',      # before Independence Day
    '2028-11-24': '13:00',      # day after Thanksgiving
}

_cache: dict = {}               # var dir -> (checked at, closes)


def _minutes(text) -> int | None:
    try:
        h, m = str(text).split(':')
        v = int(h) * 60 + int(m)
        return v if 0 < v < REGULAR_CLOSE else None
    except Exception:                       # noqa: BLE001
        return None


def merge(user) -> dict:
    """EARLY_CLOSES with a config's "early_closes" object over it: {'YYYY-MM-DD': minutes of the close}."""
    out = {d: _minutes(t) for d, t in EARLY_CLOSES.items()}
    if isinstance(user, dict):
        for d, t in user.items():
            if str(d).startswith('_'):
                continue
            out[str(d)] = _minutes(t) if t else None
    return {d: m for d, m in out.items() if m}


def default_var() -> str:
    return os.environ.get('OSAvar') or os.path.join(os.environ.get('OSAdata') or os.environ.get('OSA_DATA')
                                                    or os.path.expanduser('~/osa_data'), 'var')


def early_closes_from(var_dir=None) -> dict:
    """The early closes ({'YYYY-MM-DD': close minute}) from the SIP manager's config, the built-in list when
    the config is unreadable or has none."""
    try:
        from .manager import state_config
        path = state_config(Path(var_dir or default_var()) / 'osa_sip_manager')
        doc = json.loads(Path(path).read_text(encoding='utf-8')) if os.path.exists(path) else {}
        return merge(doc.get('early_closes') if isinstance(doc, dict) else None)
    except Exception:                       # noqa: BLE001 - no config: the built-in list
        return merge(None)


def closes(var_dir=None, max_age=3600.0) -> dict:
    """early_closes_from, re-read at most once an hour."""
    import time
    key = str(var_dir or default_var())
    hit = _cache.get(key)
    now = time.monotonic()
    if hit is None or now - hit[0] > max_age:
        hit = (now, early_closes_from(var_dir))
        _cache[key] = hit
    return hit[1]


def close_minute(day, table=None) -> int:
    """The regular session's close on `day` (minutes after midnight, US Eastern): 960, or the early close."""
    iso = day.isoformat() if hasattr(day, 'isoformat') else str(day)[:10]
    iso = iso[:10]
    return (closes() if table is None else table).get(iso) or REGULAR_CLOSE


def extended_end_minute(day, table=None) -> int:
    """The end of the after-hours session: 20:00, or the early close + 4 h (17:00 on a 13:00 close)."""
    return close_minute(day, table) + (EXTENDED_END - REGULAR_CLOSE)


def is_early_close(day, table=None) -> bool:
    return close_minute(day, table) != REGULAR_CLOSE


def shift_minute(m: int, close: int) -> int:
    """A time of day (minutes) moved for a day closing at `close` (see the module doc)."""
    if not close or close >= REGULAR_CLOSE:
        return m
    if CLOSE_HOUR_BEFORE <= m <= EXTENDED_END:
        return m - (REGULAR_CLOSE - close)
    if close - 60 < m < CLOSE_HOUR_BEFORE:
        return close - 60
    return m


def shift_hhmm(text: str, close: int) -> str:
    """'HH:MM' moved for a day closing at `close`; text that is not HH:MM comes back as it is."""
    try:
        h, mm = str(text).split(':')
        m = int(h) * 60 + int(mm)
    except Exception:                       # noqa: BLE001
        return text
    s = shift_minute(m, close)
    return text if s == m else f"{s // 60:02d}:{s % 60:02d}"


def shift_for(day, text: str, table=None) -> str:
    """'HH:MM' as it applies on `day`."""
    return shift_hhmm(text, close_minute(day, table))


def session_of_minute(m: int, close: int = REGULAR_CLOSE) -> str | None:
    """'pre' 4:00-9:30, 'regular' 9:30-close, 'post' close to close+4 h, else None."""
    if 240 <= m < 570:
        return 'pre'
    if 570 <= m < close:
        return 'regular'
    if close <= m < close + (EXTENDED_END - REGULAR_CLOSE):
        return 'post'
    return None


def phase_of(now: datetime.datetime, table=None) -> str:
    """The SIP list phase of a time (report_movers.session_phase): 'pre' < 9:30, 'regular' to the day's close,
    'post' after it."""
    m = now.hour * 60 + now.minute
    return 'pre' if m < 570 else 'regular' if m < close_minute(now.date(), table) else 'post'


def shift_settings(settings, day, table=None):
    """A copy of a dataclass of settings with every 'HH:MM' str field moved for `day` (the trader's entry_end,
    manage_end, flatten_at, post_entry_*, ext_*); the same object on a normal day."""
    close = close_minute(day, table)
    if close == REGULAR_CLOSE:
        return settings
    import dataclasses
    changes = {}
    for f in dataclasses.fields(settings):
        v = getattr(settings, f.name)
        if isinstance(v, str) and len(v) == 5 and v[2] == ':' and v.replace(':', '').isdigit():
            s = shift_hhmm(v, close)
            if s != v:
                changes[f.name] = s
    return dataclasses.replace(settings, **changes) if changes else settings


# The no-switch windows (no trading switch at the opens, closes and flattens; scheduled steps, readiness check 12,
# automate/osa_steps/_lib.sh): 03:50-04:15 and 09:25-09:35 stay, the close (15:50-16:05) and the 19:50 flatten
# (19:45-20:05) windows move back with an early close (13:00: 12:50-13:05 and 16:45-17:05). The C++ twin is
# osacal::no_switch_windows in osa_prod's market_calendar.h (`osa_calendar no-switch DAY`).
NO_SWITCH_FIXED = ((230, 255), (565, 575))
NO_SWITCH_CLOSE = ((950, 965), (1185, 1205))


def _hm(m: int) -> str:
    return f"{m // 60:02d}:{m % 60:02d}"


def no_switch_windows(day, table=None) -> list:
    """The day's no-switch windows [('HH:MM', 'HH:MM'), ...], start inclusive, end exclusive."""
    close = close_minute(day, table)
    shift = REGULAR_CLOSE - close if 0 < close < REGULAR_CLOSE else 0
    return ([(_hm(a), _hm(b)) for a, b in NO_SWITCH_FIXED] +
            [(_hm(a - shift), _hm(b - shift)) for a, b in NO_SWITCH_CLOSE])


def in_no_switch(day, hm: str, table=None) -> str:
    """The no-switch window ('HH:MM-HH:MM') that 'HH:MM' on `day` is in, or ''."""
    for a, b in no_switch_windows(day, table):
        if a <= hm < b:
            return f"{a}-{b}"
    return ''


def main(argv=None) -> int:
    """python3 -m osa_sip.market_calendar no-switch [YYYY-MM-DD]: the day's windows as HHMM-HHMM (one line,
    space separated, for automate/osa_steps/_lib.sh); kind|show [DAY]; list."""
    import sys
    argv = list(sys.argv[1:] if argv is None else argv)
    cmd = argv[0] if argv else 'show'
    day = argv[1] if len(argv) > 1 else datetime.datetime.now(_et()).date().isoformat()
    try:
        datetime.date.fromisoformat(day)
    except ValueError:
        print(f"bad day {day} (YYYY-MM-DD)", file=sys.stderr)
        return 64
    table = early_closes_from()
    if cmd == 'no-switch':
        print(' '.join(a.replace(':', '') + '-' + b.replace(':', '') for a, b in no_switch_windows(day, table)))
    elif cmd == 'list':
        for d in sorted(table):
            print(d, _hm(table[d]))
    elif cmd == 'show':
        print(day, _hm(close_minute(day, table)), _hm(extended_end_minute(day, table)))
    elif cmd == 'kind':
        print('early' if is_early_close(day, table) else 'normal')
    else:
        print('usage: market_calendar kind|show|no-switch [YYYY-MM-DD] | list', file=sys.stderr)
        return 64
    return 0


def _et():
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo('America/New_York')
    except Exception:                       # noqa: BLE001
        return None


if __name__ == '__main__':
    raise SystemExit(main())
