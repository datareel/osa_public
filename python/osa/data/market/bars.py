# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""Bars from a provider's answer, and the pieces every market file is built from:
  - the ticker guard: a symbol is A-Z 0-9 . -, 1-10 characters, a letter or digit first; a watch list file's words
    ('#' to the end of a line is a comment);
  - the provider's bar records ({"t", "o", "h", "l", "c", "v", "n", "vw"}) kept as given next to the numbers the twin
    computes with;
  - the session window (04:00-20:00 US Eastern with extended hours, else 09:30-16:00) and the daily key (the US Eastern
    session day of the bar's time);
  - the aggregations: N-minute bars on the UTC grid and the hours as Yahoo cuts them (60 minutes from 30 minute bars:
    9:30, 10:30, ...).
Duplicates of one time keep the last record; every list is oldest first."""
import calendar
import math
import re
import time

from osa.calendar import market as cal

from .pyjson import is_number, loads

MINUTE, DAILY = "minute", "daily"


def valid_symbol(s):
    if not s or len(s) > 10 or not (s[0].isascii() and s[0].isalnum()):
        return False
    return all(c.isdigit() and c.isascii() or "A" <= c <= "Z" or c in ".-" for c in s)


def _isspace(ch):
    return ch in " \t\n\v\f\r"


def list_words(text):
    out, w, comment = [], [], False

    def flush():
        if w:
            out.append("".join(w))
        w.clear()
    for ch in text:
        if ch in "\n\r":
            flush()
            comment = False
            continue
        if comment:
            continue
        if ch == "#":
            flush()
            comment = True
            continue
        if _isspace(ch) or ch == ",":
            flush()
            continue
        w.append(ch.upper() if ch.isascii() else ch)
    flush()
    return out


def keep_valid(items, dropped):
    """The valid symbols in order (duplicates kept); each word that is not a ticker once in dropped (a list)."""
    out = []
    seen = set(dropped)
    for s in items:
        if valid_symbol(s):
            out.append(s)
        elif s not in seen:
            seen.add(s)
            dropped.append(s)
    return out


_BAD = re.compile(r"[\^=/]")
_FOREIGN = re.compile(r"\.[A-Z]{1,3}$")


def api_symbol(s):
    """A symbol as the bars API takes it ("" = not there: an index ^X, a pair X=F, a foreign .XX suffix); '-' -> '.'"""
    if not s or len(s) > 10 or _BAD.search(s) or _FOREIGN.search(s):
        return ""
    o = []
    for c in s:
        if c == "-":
            c = "."
        c = c.upper() if c.isascii() else c
        if not (c.isascii() and c.isalnum()) and c != ".":
            return ""
        o.append(c)
    return "".join(o)


class RawBar:
    __slots__ = ("t", "day", "o", "h", "l", "c", "v", "rec")

    def __init__(self, t=0, day=0, o=0.0, h=0.0, l=0.0, c=0.0, v=0.0, rec=None):
        self.t, self.day, self.o, self.h, self.l, self.c, self.v, self.rec = t, day, o, h, l, c, v, rec

    def copy(self):
        return RawBar(self.t, self.day, self.o, self.h, self.l, self.c, self.v, self.rec)

    def __repr__(self):
        return "RawBar(%d, %s, %s, %s, %s, %s)" % (self.t, self.o, self.h, self.l, self.c, self.v)


def parse_bars_page(body, raw):
    """One page of the bars API: {"bars": {SYM: [records]}, "next_page_token": ...}. Records are appended to raw (per
    API symbol). -> (ok, next token "" = last page, why)."""
    doc = loads(body)
    if not isinstance(doc, dict):
        return False, "", "not a JSON object"
    if "bars" not in doc:
        return False, "", "no bars in the answer"
    b = doc["bars"]
    if isinstance(b, dict):
        for k, v in b.items():
            if isinstance(v, list):
                raw.setdefault(k, []).extend(v)
    nxt = doc.get("next_page_token")
    return True, nxt if isinstance(nxt, str) else "", ""


_T = re.compile(r"^(\d{4})-(\d{1,2})-(\d{1,2})T(\d{1,2}):(\d{1,2}):(\d{1,2})")


def parse_t(s):
    """"YYYY-MM-DDTHH:MM:SS..." as UTC seconds (the rest ignored, as strptime); None when not a time."""
    m = _T.match(s)
    if not m:
        return None
    y, mo, d, hh, mi, ss = (int(x) for x in m.groups())
    if not (1 <= mo <= 12 and 1 <= d <= 31 and hh <= 23 and mi <= 59 and ss <= 61):
        return None
    return cal.days_from_civil(cal.Date(y, mo, d)) * 86400 + hh * 3600 + mi * 60 + ss


def et_day(t):
    """The US Eastern day number of a UTC time."""
    return cal.days_from_civil(cal.to_et(t).date)


def day_iso(day):
    return cal.iso(cal.civil_from_days(day))


def today_et(now):
    return et_day(now)


def iso_utc(t):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))


_PERIOD = re.compile(r"^(\d+)(d|wk|mo|y)$")


def period_first_day(period, now):
    """The first day of a yfinance period at now ("5d": the fifth trading day back counting today when it trades, "1y":
    one year back less one day, "Nwk", "Nmo", "ytd"); -1 when not a period."""
    today = today_et(now)
    td = cal.civil_from_days(today)
    if period == "ytd":
        return cal.days_from_civil(cal.Date(td.y, 1, 1))
    m = _PERIOD.match(period)
    if not m:
        return -1
    n, unit = int(m.group(1)), m.group(2)
    if unit == "d":
        d, got = today, 0
        while True:
            if cal.is_trading_day(cal.civil_from_days(d)):
                got += 1
                if got >= n:
                    return d
            d -= 1
    if unit == "wk":
        return today - 7 * n
    months = n if unit == "mo" else 12 * n
    total = td.y * 12 + (td.m - 1) - months
    ny, nm = total // 12, total % 12 + 1
    lim = calendar.monthrange(ny, nm)[1]
    return cal.days_from_civil(cal.Date(ny, nm, min(td.d, lim))) - 1


def _int_part(v):
    """static_cast<long long>(double): toward zero."""
    if math.isnan(v) or math.isinf(v):
        return 0.0
    return float(int(v))


def to_bars(records, frame=MINUTE, lo=240, hi=1200, volume_int=True):
    """Records -> bars: minute bars inside the window [lo, hi) (minutes of the US Eastern day), daily bars keyed by
    their US Eastern day. volume_int: the volume read as a whole number."""
    keyed = {}
    for r in records:
        if not isinstance(r, dict) or not isinstance(r.get("t"), str):
            continue
        t = parse_t(r["t"])
        if t is None:
            continue
        b = RawBar(t)
        for k in ("o", "h", "l", "c"):
            v = r.get(k)
            setattr(b, k, float(v) if is_number(v) else 0.0)
        v = r.get("v")
        v = float(v) if is_number(v) else 0.0
        b.v = _int_part(v) if volume_int else v
        b.day = et_day(t)
        b.rec = r
        if frame == DAILY:
            keyed[b.day] = b
            continue
        et = cal.to_et(t)
        m = et.minute
        # A276: a window that ends at the regular close (960) ends at the day's close (13:00 on an early close day)
        end = cal.close_minute(et.date) if hi == 960 else hi
        if lo <= m < end:
            keyed[t] = b
    return [keyed[k] for k in sorted(keyed)]


def aggregate(bars, step_sec):
    """N-second bars on the UTC grid (t - t % step): open of the first, high max, low min, close of the last, volume
    summed."""
    out = []
    for b in bars:
        bt = b.t - (b.t % step_sec)
        if out and out[-1].t == bt:
            a = out[-1]
            a.h = max(a.h, b.h)
            a.l = min(a.l, b.l)
            a.c = b.c
            a.v += b.v
            continue
        a = b.copy()
        a.t = bt
        a.day = et_day(bt)
        a.rec = None
        out.append(a)
    return out


def yahoo_hours(m30, agg=60):
    """The hours of 30 minute bars as Yahoo cuts them: pre-market on clock hours (a bucket never crosses 9:30), the
    regular session from 9:30 in agg-minute steps, post-market from 16:00."""
    keyed = {}
    for b in m30:
        et = cal.to_et(b.t)
        m, close = et.minute, cal.close_minute(et.date)   # A276: 13:00 on an early close day
        if m < 570:
            bucket = m // 60 * 60
        elif m < close:
            bucket = 570 + (m - 570) // agg * agg
        else:
            bucket = close + (m - close) // agg * agg
        if m < 570 and bucket + 60 > 570:
            bucket = min(bucket, 570 - 30)
        bt = b.t - (m - bucket) * 60
        a = keyed.get(bt)
        if a is None:
            a = b.copy()
            a.t = bt
            a.rec = None
            keyed[bt] = a
        else:
            a.h = max(a.h, b.h)
            a.l = min(a.l, b.l)
            a.c = b.c
            a.v += b.v
    return [keyed[k] for k in sorted(keyed)]
