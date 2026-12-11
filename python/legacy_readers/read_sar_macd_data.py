#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Python 3 twin of cpp/read_sar_macd_data/read_sar_macd_data.cpp (version 3.00).

Reads the SAR and MACD values from the per bar CSV files written by the
Python trend scripts (<TICKER>_<name>_<YYYYMMDD_HHMMSS>.csv, newest file per
ticker) or the older combined report (sar_csv1: and macd_csv1: lines), and
writes CSV (default), an aligned text table (--text), an HTML page (--html)
or the HTML table block (--html_fragment).

Same command line, same stdout/stderr text, same exit codes and the same
output bytes as the C++ program on the same inputs. Standard library only.

Notes on parity:
  - All text is handled as bytes decoded as latin-1, so any byte value goes
    through unchanged and lengths/padding count bytes like std::string.
  - The C++ row sort is an insertion sort (stable, not std::sort); rows have
    unique tickers and the comparator falls back to the ticker, so the
    order is fully determined. Python's stable sort gives the same order.
  - Folder entries are taken in readdir order (os.listdir does not sort),
    which is what the C++ ScanFolder sees on the same filesystem.
  - The HTML "generated" stamp is the local time, like the C++ program.
"""

import functools
import os
import re
import sys
import time

VERSION_STRING = "3.00"
PROGRAM_DESCRIPTION = "Read SAR and MACD Data file"
PRODUCED_BY = "DataReel Software Development"
SERVICE_NAME = "sar_macd_read"
PROGRAM_NAME = SERVICE_NAME

(SORT_TICKER, SORT_BUY, SORT_SELL, SORT_VOLUME, SORT_CHANGE, SORT_CLOSE,
 SORT_MACD, SORT_HIST, SORT_RSI, SORT_ADX, SORT_SCORE) = range(11)
OUT_CSV, OUT_TEXT, OUT_HTML, OUT_HTML_FRAGMENT = range(4)

LONG_MIN = -(1 << 63)
LONG_MAX = (1 << 63) - 1


class Config(object):
    def __init__(self):
        self.num_command_line_args = 0
        self.sortby = SORT_TICKER
        self.reverse_sort = 0
        self.get_top_buy_signals = 0
        self.get_top_sell_signals = 0
        self.top_n = 0
        self.output_format = OUT_CSV
        self.html_table_title = ""
        self.html_table_date = ""
        self.quote_link = "https://finviz.com/quote.ashx?t="
        self.use_quote_link = 0
        self.verbose = 0
        self.debug = 0
        self.debug_level = 1


cfg = Config()

_out_parts = []


def out(s):
    """Buffered stdout write (latin-1 text)."""
    _out_parts.append(s)


def flush_out():
    if _out_parts:
        data = "".join(_out_parts).encode("latin-1")
        del _out_parts[:]
        sys.stdout.buffer.write(data)
        sys.stdout.buffer.flush()


def err(s):
    """Unbuffered stderr write, like std::cerr."""
    flush_out()   # keep the relative order when both go to one terminal
    sys.stderr.buffer.write(s.encode("latin-1"))
    sys.stderr.buffer.flush()


def cstr(s):
    """What a C string sees: the text up to the first NUL."""
    i = s.find("\0")
    return s if i < 0 else s[:i]


def strcmp(a, b):
    a, b = cstr(a), cstr(b)
    return -1 if a < b else (1 if a > b else 0)


def fs(s):
    """latin-1 text to a filesystem path (bytes)."""
    return s.encode("latin-1")


_UPPER = {c: c - 32 for c in range(ord("a"), ord("z") + 1)}
_LOWER = {c: c + 32 for c in range(ord("A"), ord("Z") + 1)}


def to_upper(s):
    return s.translate(_UPPER)


def to_lower(s):
    return s.translate(_LOWER)


def trim_leading_char(s, c):
    return s.lstrip(c)


def trim_trailing_char(s, c):
    return s.rstrip(c)


def filter_string(s, p):
    """Remove every p, the search restarting one character past each removal."""
    if not p:
        return s
    offset = 0
    while True:
        offset = s.find(p, offset)
        if offset < 0:
            return s
        s = s[:offset] + s[offset + len(p):]
        offset += 1


def split_equal_arg(arg):
    """Returns (name, value) like SplitEqualArg; value is '' without '='."""
    eq = arg.find("=")
    if eq < 0:
        return arg, ""
    value = arg[eq + 1:]
    arg = arg[:eq]
    value = value.lstrip(" ").rstrip(" ")
    value = value.lstrip('"').rstrip('"')
    value = value.lstrip("'").rstrip("'")
    return arg, value


def _wrap32(v):
    v &= 0xFFFFFFFF
    return v - (1 << 32) if v >= (1 << 31) else v


_C_SPACE = " \t\n\v\f\r"
_INT_RE = re.compile(r"[+-]?[0-9]+")


def to_int(s):
    """atoi(): strtol to long, then the int conversion."""
    s = cstr(s)
    i = 0
    while i < len(s) and s[i] in _C_SPACE:
        i += 1
    m = _INT_RE.match(s, i)
    if not m:
        return 0
    v = int(m.group(0))
    v = max(LONG_MIN, min(LONG_MAX, v))
    return _wrap32(v)


_DEC_RE = re.compile(r"[+-]?(?:[0-9]+\.?[0-9]*|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")
_HEX_RE = re.compile(r"([+-]?)0[xX]((?:[0-9a-fA-F]+\.?[0-9a-fA-F]*|\.[0-9a-fA-F]+)(?:[pP][+-]?[0-9]+)?)")
_NUM_WS = " \t\r\n"


def number(s):
    """Number(): a finite strtod value with only blanks around it, else None."""
    p = cstr(s)
    i = 0
    while i < len(p) and p[i] in _NUM_WS:
        i += 1
    if i >= len(p):
        return None
    # strtod itself skips any isspace() character
    while i < len(p) and p[i] in _C_SPACE:
        i += 1
    rest = p[i:]
    j = len(rest)
    while j > 0 and rest[j - 1] in _NUM_WS:
        j -= 1
    body = rest[:j]
    m = _HEX_RE.fullmatch(body)
    if m:
        h = m.group(2)
        if "p" not in h and "P" not in h:
            h += "p0"
        try:
            v = float.fromhex(m.group(1) + "0x" + h)
        except OverflowError:
            return None
    else:
        if not _DEC_RE.fullmatch(body):
            return None   # also inf, nan and anything strtod stops early on
        v = float(body)
    if v != v or v in (float("inf"), float("-inf")):
        return None
    return v


def c_long(v):
    """(long)v for a double: truncation, x86-64 gives LONG_MIN when out of range."""
    if v != v or v >= 9223372036854775808.0 or v < -9223372036854775808.0:
        return LONG_MIN
    return int(v)


def _scan_int(s, i):
    """One %d conversion: returns (value, new index) or (None, i)."""
    n = len(s)
    while i < n and s[i] in _C_SPACE:
        i += 1
    m = _INT_RE.match(s, i)
    if not m:
        return None, i
    v = int(m.group(0))
    v = max(LONG_MIN, min(LONG_MAX, v))
    return _wrap32(v), m.end()


def _sscanf3(s, sep):
    """sscanf(s, "%d<sep>%d<sep>%d") -> (count, [values])."""
    vals = []
    i = 0
    for k in range(3):
        if k > 0:
            if i < len(s) and s[i] == sep:
                i += 1
            else:
                break
        v, i = _scan_int(s, i)
        if v is None:
            break
        vals.append(v)
    return len(vals), vals


def _cdiv(a, b):
    q = abs(a) // abs(b)
    return q if (a >= 0) == (b >= 0) else -q


def day_number(date):
    p = cstr(date).lstrip(" ")
    cnt, vals = _sscanf3(p, "-")
    y = m = d = 0
    if cnt == 3:
        y, m, d = vals
    if cnt != 3 or y < 1000:
        cnt2, vals2 = _sscanf3(p, "/")
        if cnt2 != 3:
            return -1
        m, d, y = vals2
    if m < 1 or m > 12 or d < 1 or d > 31:
        return -1
    if m <= 2:
        y -= 1
    era = _cdiv(y if y >= 0 else y - 399, 400)
    yoe = y - era * 400
    doy = _cdiv(153 * (m + (-3 if m > 2 else 9)) + 2, 5) + d - 1
    doe = yoe * 365 + _cdiv(yoe, 4) - _cdiv(yoe, 100) + doy
    return era * 146097 + doe - 719468


def days_between(a_date, b_date):
    a, b = day_number(a_date), day_number(b_date)
    if a < 0 or b < 0 or b < a:
        return -1
    return b - a


# ----------------------------------------------------------- #
# Files
# ----------------------------------------------------------- #

def is_file(name):
    try:
        return os.path.exists(fs(name)) and not os.path.isdir(fs(name))
    except (OSError, ValueError):
        return False


def is_folder(name):
    try:
        return os.path.isdir(fs(name))
    except (OSError, ValueError):
        return False


def read_whole_file(name):
    if not is_file(name):
        return None
    try:
        f = open(fs(name), "rb")
    except OSError:
        err("ERROR - Cannot open file " + name + "\n")
        return None
    try:
        with f:
            data = f.read()
    except OSError:
        err("ERROR - Cannot read file " + name + "\n")
        return None
    return data.decode("latin-1")


def read_first_line(name):
    try:
        with open(fs(name), "rb") as f:
            try:
                line = f.readline()
            except OSError:
                line = b""
    except OSError:
        return None
    line = line.decode("latin-1")
    if line.endswith("\n"):
        line = line[:-1]
    cr = line.find("\r")
    if cr >= 0:
        line = line[:cr]
    if len(line) > 8191:
        line = line[:8191]
    return line


def join_path(d, name):
    if not d:
        return name
    if d[-1] != "/":
        d += "/"
    return d + name


def base_name(path):
    i = path.rfind("/")
    return path if i < 0 else path[i + 1:]


def parse_bar_file_name(name):
    """Returns (ticker, stamp) for <TICKER>_<name>_<YYYYMMDD_HHMMSS>.csv, else None."""
    p = cstr(name)
    n = len(p)
    if n < 23:
        return None
    if p[n - 4:] != ".csv":
        return None
    s = n - 4 - 15
    for i in range(15):
        c = p[s + i]
        if i == 8:
            if c != "_":
                return None
        elif c < "0" or c > "9":
            return None
    if p[s - 1] != "_":
        return None
    u = p.find("_")
    if u < 0 or u == 0 or u >= s - 1:
        return None
    return to_upper(p[:u]), p[s:s + 15]


def parse_csv(text):
    """RFC 4180 records: quoted fields, doubled quotes, line breaks in quotes."""
    records = []
    n = len(text)
    i = 3 if text[:3] == "\xef\xbb\xbf" else 0
    record = []
    field = []
    in_quotes = False
    field_started = False
    special = re.compile(r'[",\r\n]')
    qspecial = re.compile(r'"')
    while i < n:
        if in_quotes:
            m = qspecial.search(text, i)
            if not m:
                field.append(text[i:])
                i = n
                break
            j = m.start()
            if j > i:
                field.append(text[i:j])
            i = j
            if i + 1 < n and text[i + 1] == '"':
                field.append('"')
                i += 2
                continue
            in_quotes = False
            i += 1
            continue
        m = special.search(text, i)
        j = m.start() if m else n
        if j > i:
            field.append(text[i:j])
            field_started = True
            i = j
            if i >= n:
                break
        c = text[i]
        if c == '"':
            in_quotes = True
            field_started = True
            i += 1
            continue
        if c == ",":
            record.append("".join(field))
            field = []
            field_started = False
            i += 1
            continue
        # \r or \n
        if c == "\r" and i + 1 < n and text[i + 1] == "\n":
            i += 1
        i += 1
        f = "".join(field)
        if record or field_started or f:
            record.append(f)
            records.append(record)
        record = []
        field = []
        field_started = False
    f = "".join(field)
    if record or field_started or f:
        record.append(f)
        records.append(record)
    return records


def at(rec, i):
    if i < 0 or i >= len(rec):
        return ""
    return rec[i]


def index(rec, name):
    try:
        return rec.index(name)
    except ValueError:
        return -1


REQUIRED_COLUMNS = ("Date", "Close", "PSAR", "SAR_Trend", "MACD", "MACD_Signal", "MACD_Hist")


def is_bar_header(header):
    for c in REQUIRED_COLUMNS:
        if index(header, c) < 0:
            return False
    return index(header, "Ticker") < 0


def is_bar_file(path):
    line = read_first_line(path)
    if line is None:
        return False
    records = parse_csv(line)
    if not records:
        return False
    return is_bar_header(records[0])


def hour_minute(t):
    return t[:5]


def bar_when(rec, c_date, c_time, intraday):
    when = at(rec, c_date)
    t = at(rec, c_time)
    if intraday and len(t) >= 5:
        when += " " + hour_minute(t)
    return when


# ----------------------------------------------------------- #
# Rows
# ----------------------------------------------------------- #

class Row(object):
    def __init__(self):
        self.clear()

    def clear(self):
        self.ticker = self.date = self.time = self.stamp = self.source_file = ""
        self.trend = self.action = ""
        self.buy_date = self.sell_date = self.cross_date = ""
        self.open = self.high = self.low = self.close = self.volume = self.prev_close = 0.0
        self.psar = self.macd = self.signal = self.hist = 0.0
        self.rsi = self.adx = self.score = self.trend_age = 0.0
        self.has_ohlc = self.has_volume = self.has_prev_close = self.has_psar = 0
        self.has_macd = self.has_hist = 0
        self.has_rsi = self.has_adx = self.has_score = self.has_trend_age = 0
        self.sar_trend = 0
        self.cross = 0
        self.buy_days = self.sell_days = self.cross_days = -1
        self.buy_bars = self.sell_bars = self.cross_bars = -1
        self.intraday = 0
        self.legacy = 0

    def copy_from(self, o):
        self.__dict__.update(o.__dict__)

    def sar_state(self):
        return self.sar_trend

    def macd_state(self):
        if not self.has_macd:
            return 0
        return 1 if self.macd > self.signal else (-1 if self.macd < self.signal else 0)

    def combined(self):
        s, m = self.sar_state(), self.macd_state()
        if s > 0 and m > 0:
            return 1
        if s < 0 and m < 0:
            return -1
        return 0


def read_bar_file(path, ticker, stamp):
    text = read_whole_file(path)
    if text is None:
        return None
    records = parse_csv(text)
    if not records or not is_bar_header(records[0]):
        err("WARNING - Not a trend bar CSV file (needs Date, Close, PSAR, SAR_Trend, MACD, MACD_Signal, MACD_Hist): "
            + path + "\n")
        return None
    h = records[0]
    c_date, c_time = index(h, "Date"), index(h, "Time")
    c_open, c_high, c_low, c_close = index(h, "Open"), index(h, "High"), index(h, "Low"), index(h, "Close")
    c_vol, c_psar, c_sar = index(h, "Volume"), index(h, "PSAR"), index(h, "SAR_Trend")
    c_macd, c_sig, c_hist = index(h, "MACD"), index(h, "MACD_Signal"), index(h, "MACD_Hist")
    c_rsi, c_adx, c_score = index(h, "RSI_14"), index(h, "ADX_14"), index(h, "Score")
    c_trend, c_age, c_action = index(h, "Trend"), index(h, "Trend_Age"), index(h, "Action")

    bars = []
    intraday = 0
    for r in records[1:]:
        if at(r, c_date) == "" or number(at(r, c_close)) is None:
            continue
        t = at(r, c_time)
        if t != "" and t != "00:00:00":
            intraday = 1
        bars.append(r)
    nb = len(bars)
    if nb == 0:
        return None

    buy_i = sell_i = cross_i = -1
    cross_dir = 0
    prev_sar = prev_diff = 0.0
    has_prev_sar = has_prev_diff = False
    for i in range(nb):
        s = number(at(bars[i], c_sar))
        if s is not None:
            if has_prev_sar:
                if prev_sar < 0 and s > 0:
                    buy_i = i
                if prev_sar > 0 and s < 0:
                    sell_i = i
            prev_sar = s
            has_prev_sar = True
        m = number(at(bars[i], c_macd))
        g = number(at(bars[i], c_sig)) if m is not None else None
        if m is not None and g is not None:
            diff = m - g
            if has_prev_diff:
                if prev_diff <= 0 and diff > 0:
                    cross_i, cross_dir = i, 1
                if prev_diff >= 0 and diff < 0:
                    cross_i, cross_dir = i, -1
            prev_diff = diff
            has_prev_diff = True
        else:
            has_prev_diff = False

    last = bars[nb - 1]
    row = Row()
    row.ticker = ticker
    row.stamp = stamp
    row.source_file = base_name(path)
    row.intraday = intraday
    row.date = at(last, c_date)
    if intraday:
        row.time = at(last, c_time)

    row.close = number(at(last, c_close))
    o = number(at(last, c_open))
    hi = number(at(last, c_high)) if o is not None else None
    lo = number(at(last, c_low)) if hi is not None else None
    if lo is not None:
        row.open, row.high, row.low, row.has_ohlc = o, hi, lo, 1
    v = number(at(last, c_vol))
    if v is not None:
        row.volume, row.has_volume = v, 1
    if nb > 1:
        v = number(at(bars[nb - 2], c_close))
        if v is not None:
            row.prev_close, row.has_prev_close = v, 1
    v = number(at(last, c_psar))
    if v is not None:
        row.psar, row.has_psar = v, 1
    v = number(at(last, c_sar))
    if v is not None:
        row.sar_trend = 1 if v > 0 else (-1 if v < 0 else 0)
    m = number(at(last, c_macd))
    g = number(at(last, c_sig)) if m is not None else None
    if m is not None and g is not None:
        row.macd, row.signal, row.has_macd = m, g, 1
    v = number(at(last, c_hist))
    if v is not None:
        row.hist, row.has_hist = v, 1
    elif row.has_macd:
        row.hist, row.has_hist = row.macd - row.signal, 1
    v = number(at(last, c_rsi))
    if v is not None:
        row.rsi, row.has_rsi = v, 1
    v = number(at(last, c_adx))
    if v is not None:
        row.adx, row.has_adx = v, 1
    v = number(at(last, c_score))
    if v is not None:
        row.score, row.has_score = v, 1
    v = number(at(last, c_age))
    if v is not None:
        row.trend_age, row.has_trend_age = v, 1
    row.trend = at(last, c_trend)
    row.action = at(last, c_action)

    if buy_i >= 0:
        row.buy_date = bar_when(bars[buy_i], c_date, c_time, intraday)
        row.buy_days = days_between(at(bars[buy_i], c_date), row.date)
        row.buy_bars = nb - 1 - buy_i
    if sell_i >= 0:
        row.sell_date = bar_when(bars[sell_i], c_date, c_time, intraday)
        row.sell_days = days_between(at(bars[sell_i], c_date), row.date)
        row.sell_bars = nb - 1 - sell_i
    if cross_i >= 0:
        row.cross = cross_dir
        row.cross_date = bar_when(bars[cross_i], c_date, c_time, intraday)
        row.cross_days = days_between(at(bars[cross_i], c_date), row.date)
        row.cross_bars = nb - 1 - cross_i
    return row


def find_ticker(rows, ticker):
    for r in rows:
        if r.ticker == ticker:
            return r
    return None


def read_legacy_file(path, rows):
    text = read_whole_file(path)
    if text is None:
        return False
    line_number = 0
    found = 0
    for line in parse_csv(text):
        line_number += 1
        rec = list(line)
        if not rec:
            continue
        first = rec[0]
        is_sar = "sar_csv1:" in first
        is_macd = "macd_csv1:" in first
        if not is_sar and not is_macd:
            continue
        first = filter_string(first, "sar_csv1:" if is_sar else "macd_csv1:")
        first = first.lstrip(" ").rstrip(" ")
        rec[0] = first
        if (is_sar and len(rec) != 6) or (is_macd and len(rec) != 10):
            err("ERROR - " + ("SAR" if is_sar else "MACD") + " parse error on line " + str(line_number) + "\n")
            continue
        ticker = to_upper(rec[0])
        row = find_ticker(rows, ticker)
        if row is None:
            row = Row()
            row.ticker = ticker
            row.legacy = 1
            row.source_file = base_name(path)
            rows.append(row)
        row.date = rec[1]
        if is_sar:
            row.buy_date = rec[2]
            v = number(rec[3])
            row.buy_days = c_long(v) if v is not None else -1
            row.sell_date = rec[4]
            v = number(rec[5])
            row.sell_days = c_long(v) if v is not None else -1
            row.buy_bars = row.buy_days
            row.sell_bars = row.sell_days
            if row.buy_days >= 0 and row.sell_days >= 0:
                row.sar_trend = 1 if row.buy_days < row.sell_days else (-1 if row.sell_days < row.buy_days else 0)
        else:
            m = number(rec[2])
            s = number(rec[4]) if m is not None else None
            if m is not None and s is not None:
                row.macd, row.signal, row.has_macd = m, s, 1
            h = number(rec[3])
            if h is not None:
                row.hist, row.has_hist = h, 1
            v = number(rec[5])
            if v is not None:
                row.volume, row.has_volume = v, 1
            o = number(rec[6])
            c = number(rec[7]) if o is not None else None
            lo = number(rec[8]) if c is not None else None
            hi = number(rec[9]) if lo is not None else None
            if hi is not None:
                row.open, row.close, row.low, row.high, row.has_ohlc = o, c, lo, hi, 1
        found += 1
    return found > 0


class BarFile(object):
    __slots__ = ("path", "ticker", "stamp")

    def __init__(self, path, ticker, stamp):
        self.path, self.ticker, self.stamp = path, ticker, stamp


def add_bar_file(files, path, ticker, stamp):
    """Keeps the list newest first; equal stamps keep their arrival order."""
    pos = len(files)
    for k, node in enumerate(files):
        if node.path == path:
            return
        if strcmp(node.stamp, stamp) < 0:
            pos = k
            break
    else:
        pos = len(files)
    files.insert(pos, BarFile(path, ticker, stamp))


def scan_folder(files, d):
    try:
        names = os.listdir(fs(d))
    except OSError:
        err("ERROR - Cannot open folder " + cstr(d) + "\n")
        return
    for raw in names:
        name = raw.decode("latin-1")
        parsed = parse_bar_file_name(name)
        if parsed:
            add_bar_file(files, join_path(d, name), parsed[0], parsed[1])


# ----------------------------------------------------------- #
# Formatting helpers
# ----------------------------------------------------------- #

_ESC = {ord("&"): "&amp;", ord("<"): "&lt;", ord(">"): "&gt;", ord('"'): "&quot;", ord("'"): "&#x27;"}


def esc(s):
    return s.translate(_ESC)


def fixed(v, decimals, thousands=0, plus=0):
    fmt = ("%%+.%df" if plus else "%%.%df") % decimals
    buf = fmt % v
    if buf in ("-0.00", "-0.0", "-0"):
        buf = fmt % 0.0
    if not thousands:
        return buf
    i = 0
    sign = ""
    if buf[:1] in ("-", "+"):
        sign = buf[0]
        i = 1
    j = i
    while j < len(buf) and "0" <= buf[j] <= "9":
        j += 1
    digits, rest = buf[i:j], buf[j:]
    grouped = []
    ln = len(digits)
    for k in range(ln):
        grouped.append(digits[k])
        left = ln - k - 1
        if left > 0 and left % 3 == 0:
            grouped.append(",")
    return sign + "".join(grouped) + rest


def raw(v):
    return "%.10g" % v


def price(v):
    return fixed(v, 4 if abs(v) < 1 else 2, 1)


def indicator(v):
    a = abs(v)
    return fixed(v, 4 if a < 0.1 else (3 if a < 1 else 2))


def compact_volume(v):
    if v >= 1e9:
        return fixed(v / 1e9, 2) + "B"
    if v >= 1e6:
        return fixed(v / 1e6, 2) + "M"
    if v >= 1e3:
        return fixed(v / 1e3, 1) + "K"
    return fixed(v, 0)


def has_change(r):
    return r.has_prev_close and r.prev_close != 0


def change_pct(r):
    return (r.close / r.prev_close - 1) * 100


def has_open_close(r):
    return r.has_ohlc and r.open != 0


def open_close_pct(r):
    return (r.close - r.open) / r.open * 100


def has_high_low(r):
    return r.has_ohlc and r.high != 0


def high_low_pct(r):
    return (r.high - r.low) / r.high * 100


def open_high_pct(r):
    return (r.high - r.open) / r.high * 100


def sar_text(s):
    return "Buy" if s > 0 else ("Sell" if s < 0 else "Neutral")


def combined_text(c):
    return "Bullish" if c > 0 else ("Bearish" if c < 0 else "Mixed")


def when(r):
    w = r.date
    if r.intraday and len(r.time) >= 5:
        w += " " + hour_minute(r.time)
    return w


def ago(r, days, bars):
    if r.intraday:
        if bars < 0:
            return ""
        if bars == 0:
            return "this bar"
        return str(bars) + (" bar ago" if bars == 1 else " bars ago")
    if days < 0:
        return ""
    if days == 0:
        return "today"
    return str(days) + "d ago"


# ----------------------------------------------------------- #
# Sorting and filtering
# ----------------------------------------------------------- #

def sort_key(r):
    sb = cfg.sortby
    if sb == SORT_BUY:
        return r.buy_bars >= 0, float(r.buy_bars)
    if sb == SORT_SELL:
        return r.sell_bars >= 0, float(r.sell_bars)
    if sb == SORT_VOLUME:
        return bool(r.has_volume), r.volume
    if sb == SORT_CHANGE:
        h = bool(has_change(r))
        return h, (change_pct(r) if h else 0.0)
    if sb == SORT_CLOSE:
        return bool(r.has_ohlc or r.close != 0), r.close
    if sb == SORT_MACD:
        return bool(r.has_macd), r.macd
    if sb == SORT_HIST:
        return bool(r.has_hist), r.hist
    if sb == SORT_RSI:
        return bool(r.has_rsi), r.rsi
    if sb == SORT_ADX:
        return bool(r.has_adx), r.adx
    if sb == SORT_SCORE:
        return bool(r.has_score), r.score
    return True, 0.0


def default_ascending():
    return cfg.sortby in (SORT_TICKER, SORT_BUY, SORT_SELL)


def compare_rows(a, b):
    result = 0
    if cfg.sortby != SORT_TICKER:
        ha, ka = sort_key(a)
        hb, kb = sort_key(b)
        if ha != hb:
            return -1 if ha else 1
        if ha:
            result = -1 if ka < kb else (1 if ka > kb else 0)
            if not default_ascending():
                result = -result
            if cfg.reverse_sort:
                result = -result
    if result == 0:
        result = strcmp(a.ticker, b.ticker)
        if cfg.sortby == SORT_TICKER and cfg.reverse_sort:
            result = -result
    return result


def selected(r):
    if cfg.get_top_buy_signals:
        return r.sar_state() > 0 and r.has_macd and r.macd >= r.signal
    if cfg.get_top_sell_signals:
        return r.sar_state() < 0 and r.has_macd and r.signal > r.macd
    return True


# ----------------------------------------------------------- #
# CSV and text output
# ----------------------------------------------------------- #

def csv_field(s):
    if not any(c in s for c in ',"\n\r'):
        return s
    return '"' + s.replace('"', '""') + '"'


def opt(has, v):
    return raw(v) if has else ""


def opt_long(v):
    return str(v) if v >= 0 else ""


def print_csv(rows):
    out("Ticker,Date,Time,Close,Change_Pct,Volume,Open,High,Low,PSAR,SAR_Trend,SAR_Signal,"
        "SAR_Buy_Date,SAR_Buy_Days,SAR_Buy_Bars,SAR_Sell_Date,SAR_Sell_Days,SAR_Sell_Bars,"
        "MACD,MACD_Signal,MACD_Hist,MACD_Cross,MACD_Cross_Date,MACD_Cross_Days,MACD_Cross_Bars,"
        "Combined_Signal,RSI_14,ADX_14,Score,Trend,Trend_Age,Action,"
        "Open_Close_Pct,High_Low_Pct,Open_High_Pct,Source_File\n")
    for r in rows:
        sar = str(r.sar_trend) if r.sar_trend != 0 else ""
        hc, hoc, hhl = has_change(r), has_open_close(r), has_high_low(r)
        fields = [
            csv_field(r.ticker), csv_field(r.date), csv_field(r.time),
            opt(r.has_ohlc or r.close != 0, r.close), opt(hc, change_pct(r) if hc else 0),
            opt(r.has_volume, r.volume),
            opt(r.has_ohlc, r.open), opt(r.has_ohlc, r.high), opt(r.has_ohlc, r.low),
            opt(r.has_psar, r.psar), sar, sar_text(r.sar_trend),
            csv_field(r.buy_date), opt_long(r.buy_days), opt_long(r.buy_bars),
            csv_field(r.sell_date), opt_long(r.sell_days), opt_long(r.sell_bars),
            opt(r.has_macd, r.macd), opt(r.has_macd, r.signal), opt(r.has_hist, r.hist),
            ("Up" if r.cross > 0 else ("Down" if r.cross < 0 else "")), csv_field(r.cross_date),
            opt_long(r.cross_days), opt_long(r.cross_bars),
            combined_text(r.combined()), opt(r.has_rsi, r.rsi), opt(r.has_adx, r.adx),
            opt(r.has_score, r.score), csv_field(r.trend), opt(r.has_trend_age, r.trend_age),
            csv_field(r.action),
            opt(hoc, open_close_pct(r) if hoc else 0),
            opt(hhl, high_low_pct(r) if hhl else 0),
            opt(hhl, open_high_pct(r) if hhl else 0),
            csv_field(r.source_file),
        ]
        out(cstr(",".join(fields)) + "\n")


def pad(s, width, right=0):
    if len(s) >= width:
        return s
    return s.rjust(width) if right else s.ljust(width)


def dash(has, s):
    return s if has else "-"


def print_text(rows):
    line = (pad("Ticker", 8) + pad("Date", 17) + pad("Close", 11, 1) + pad("Chg%", 8, 1) + pad("Volume", 9, 1)
            + "  " + pad("SAR", 8) + pad("Buy ago", 12) + pad("Sell ago", 12)
            + pad("MACD", 10, 1) + pad("Signal", 10, 1) + pad("Hist", 10, 1) + "  " + pad("Cross", 16)
            + pad("RSI", 6, 1) + pad("ADX", 6, 1) + pad("Score", 6, 1) + "  " + pad("Trend", 9) + "Signal")
    out(line + "\n")
    for r in rows:
        cross = ""
        if r.cross:
            cross = ("Up " if r.cross > 0 else "Down ") + ago(r, r.cross_days, r.cross_bars)
        hc = has_change(r)
        line = (pad(r.ticker, 8) + pad(when(r), 17) + pad(price(r.close), 11, 1)
                + pad(dash(hc, fixed(change_pct(r), 2, 0, 1) if hc else ""), 8, 1)
                + pad(dash(r.has_volume, compact_volume(r.volume)), 9, 1) + "  "
                + pad(sar_text(r.sar_trend), 8)
                + pad(dash(r.buy_bars >= 0, ago(r, r.buy_days, r.buy_bars)), 12)
                + pad(dash(r.sell_bars >= 0, ago(r, r.sell_days, r.sell_bars)), 12)
                + pad(dash(r.has_macd, indicator(r.macd)), 10, 1) + pad(dash(r.has_macd, indicator(r.signal)), 10, 1)
                + pad(dash(r.has_hist, indicator(r.hist)), 10, 1) + "  " + pad(dash(r.cross != 0, cross), 16)
                + pad(dash(r.has_rsi, fixed(r.rsi, 1)), 6, 1) + pad(dash(r.has_adx, fixed(r.adx, 1)), 6, 1)
                + pad(dash(r.has_score, fixed(r.score, 0, 0, 1)), 6, 1) + "  "
                + pad(dash(r.trend != "", r.trend), 9) + combined_text(r.combined()))
        out(cstr(line) + "\n")


# ----------------------------------------------------------- #
# HTML output
# ----------------------------------------------------------- #

(COL_TICKER, COL_SIGNAL, COL_CLOSE, COL_CHANGE, COL_VOLUME, COL_SAR, COL_BUY, COL_SELL,
 COL_MACD, COL_MACD_SIGNAL, COL_HIST, COL_CROSS, COL_RSI, COL_ADX, COL_SCORE, COL_TREND,
 COL_RANGE, COL_OPEN_CLOSE, COL_COUNT) = range(19)

# label, tip, numeric, first_ascending
HTML_COLS = (
    ("Ticker", "Ticker symbol", 0, 1),
    ("Signal", "Bullish when SAR is below price and MACD is above its signal line, bearish when both are the other way, mixed otherwise", 1, 0),
    ("Close", "Last close", 1, 0),
    ("Chg %", "Change from the previous bar's close", 1, 0),
    ("Volume", "Volume of the last bar", 1, 0),
    ("SAR", "Parabolic SAR: Buy when the SAR dot is below price, Sell when above. The number is the SAR level", 1, 0),
    ("SAR buy", "Last SAR buy flip (dots moved below price)", 1, 1),
    ("SAR sell", "Last SAR sell flip (dots moved above price)", 1, 1),
    ("MACD", "MACD (12, 26); green above its signal line, red below", 1, 0),
    ("Signal line", "MACD signal line (9)", 1, 0),
    ("Histogram", "MACD minus its signal line", 1, 0),
    ("MACD cross", "Last time MACD crossed its signal line", 1, 1),
    ("RSI", "RSI (14)", 1, 0),
    ("ADX", "ADX (14) trend strength; below 20 is a weak trend", 1, 0),
    ("Score", "Trend score: sum of 7 indicator votes, -7 to +7", 1, 0),
    ("Trend", "Confirmed trend from the trend script", 0, 0),
    ("Day range %", "High to low range as a percent of the high", 1, 0),
    ("Open/Close %", "Open to close move of the last bar", 1, 0),
)


def cell(sort_value, content, cls=""):
    o = "<td"
    if cls:
        o += ' class="' + cls + '"'
    return o + ' data-v="' + esc(sort_value) + '">' + content + "</td>"


def blank():
    return '<td data-v=""><span class="na">&ndash;</span></td>'


def badge(text, cls):
    return '<span class="badge ' + cls + '">' + cstr(text) + "</span>"


def signed_span(v, text):
    return '<span class="' + ("up" if v > 0 else ("down" if v < 0 else "flat")) + '">' + text + "</span>"


def signal_ago(r, date, days, bars):
    if bars < 0:
        return blank()
    content = '<span class="ago">' + esc(ago(r, days, bars)) + '</span><span class="sub">' + esc(date) + "</span>"
    return cell(str(bars), content, "num")


def hist_cell(r, max_abs_hist):
    if not r.has_hist:
        return blank()
    width = abs(r.hist) / max_abs_hist * 100 if max_abs_hist > 0 else 0.0
    if width > 100:
        width = 100.0
    content = ('<span class="hist"><span class="hbar ' + ("pos" if r.hist >= 0 else "neg") + '"><i style="width:'
               + fixed(width, 0) + '%"></i></span>' + signed_span(r.hist, indicator(r.hist)) + "</span>")
    return cell(raw(r.hist), content, "num")


def html_row(r, show, max_abs_hist):
    combined = r.combined()
    parts = ['<tr data-sig="', ("bull" if combined > 0 else ("bear" if combined < 0 else "mixed")), '" data-sar="',
             ("buy" if r.sar_trend > 0 else ("sell" if r.sar_trend < 0 else "none")), '" data-t="', esc(r.ticker), '"']
    if r.macd_state() > 0:
        parts.append(' data-macdup="1"')
    parts.append(">")
    for c in range(COL_COUNT):
        if not show[c]:
            continue
        if c == COL_TICKER:
            if cfg.use_quote_link:
                content = ('<a href="' + esc(cfg.quote_link) + esc(r.ticker) + '" target="_blank" rel="noopener">'
                           + esc(r.ticker) + "</a>")
            else:
                content = esc(r.ticker)
            content += '<span class="sub">' + esc(when(r)) + "</span>"
            parts.append(cell(r.ticker, content, "tk"))
        elif c == COL_SIGNAL:
            parts.append(cell(str(combined), badge(combined_text(combined),
                                                   "bull" if combined > 0 else ("bear" if combined < 0 else "mixed"))))
        elif c == COL_CLOSE:
            if not (r.has_ohlc or r.close != 0):
                parts.append(blank())
            else:
                parts.append(cell(raw(r.close), price(r.close), "num"))
        elif c == COL_CHANGE:
            if not has_change(r):
                parts.append(blank())
            else:
                cp = change_pct(r)
                parts.append(cell(raw(cp), signed_span(cp, fixed(cp, 2, 0, 1) + "%"), "num"))
        elif c == COL_VOLUME:
            if not r.has_volume:
                parts.append(blank())
            else:
                content = '<span title="' + fixed(r.volume, 0, 1) + '">' + compact_volume(r.volume) + "</span>"
                parts.append(cell(raw(r.volume), content, "num"))
        elif c == COL_SAR:
            content = badge(sar_text(r.sar_trend), "bull" if r.sar_trend > 0 else ("bear" if r.sar_trend < 0 else "mixed"))
            if r.has_psar:
                content += '<span class="sub">' + price(r.psar) + "</span>"
            parts.append(cell(str(r.sar_trend), content))
        elif c == COL_BUY:
            parts.append(signal_ago(r, r.buy_date, r.buy_days, r.buy_bars))
        elif c == COL_SELL:
            parts.append(signal_ago(r, r.sell_date, r.sell_days, r.sell_bars))
        elif c == COL_MACD:
            if not r.has_macd:
                parts.append(blank())
            else:
                parts.append(cell(raw(r.macd), signed_span(r.macd_state(), indicator(r.macd)), "num"))
        elif c == COL_MACD_SIGNAL:
            if not r.has_macd:
                parts.append(blank())
            else:
                parts.append(cell(raw(r.signal), indicator(r.signal), "num"))
        elif c == COL_HIST:
            parts.append(hist_cell(r, max_abs_hist))
        elif c == COL_CROSS:
            if not r.cross:
                parts.append(blank())
            else:
                content = (badge("Up" if r.cross > 0 else "Down", "bull" if r.cross > 0 else "bear")
                           + ' <span class="ago">' + esc(ago(r, r.cross_days, r.cross_bars)) + "</span>"
                           + '<span class="sub">' + esc(r.cross_date) + "</span>")
                parts.append(cell(str(r.cross_bars), content, "num"))
        elif c == COL_RSI:
            if not r.has_rsi:
                parts.append(blank())
            else:
                cls = "num hot" if r.rsi >= 70 else ("num cold" if r.rsi <= 30 else "num")
                parts.append(cell(raw(r.rsi), fixed(r.rsi, 1), cls))
        elif c == COL_ADX:
            if not r.has_adx:
                parts.append(blank())
            else:
                parts.append(cell(raw(r.adx), fixed(r.adx, 1), "num weak" if r.adx < 20 else "num"))
        elif c == COL_SCORE:
            if not r.has_score:
                parts.append(blank())
            else:
                parts.append(cell(raw(r.score), signed_span(r.score, fixed(r.score, 0, 0, 1)), "num"))
        elif c == COL_TREND:
            if r.trend == "":
                parts.append(blank())
            else:
                cls = "bull" if r.trend == "Bullish" else ("bear" if r.trend == "Bearish" else "mixed")
                content = badge(esc(r.trend), cls)
                if r.has_trend_age:
                    content += '<span class="sub">' + fixed(r.trend_age, 0) + " bars</span>"
                if r.action != "":
                    content += '<span class="sub">' + esc(r.action) + "</span>"
                parts.append(cell(r.trend, content))
        elif c == COL_RANGE:
            if not has_high_low(r):
                parts.append(blank())
            else:
                hl = high_low_pct(r)
                parts.append(cell(raw(hl), fixed(hl, 2) + "%", "num"))
        elif c == COL_OPEN_CLOSE:
            if not has_open_close(r):
                parts.append(blank())
            else:
                oc = open_close_pct(r)
                parts.append(cell(raw(oc), signed_span(oc, fixed(oc, 2, 0, 1) + "%"), "num"))
    parts.append("</tr>\n")
    return "".join(parts)


def sorted_column():
    return {SORT_BUY: COL_BUY, SORT_SELL: COL_SELL, SORT_VOLUME: COL_VOLUME, SORT_CHANGE: COL_CHANGE,
            SORT_CLOSE: COL_CLOSE, SORT_MACD: COL_MACD, SORT_HIST: COL_HIST, SORT_RSI: COL_RSI,
            SORT_ADX: COL_ADX, SORT_SCORE: COL_SCORE}.get(cfg.sortby, COL_TICKER)


def stat(label, count, total, cls, flt):
    o = ('<button type="button" class="stat ' + cls + '" data-f="' + flt + '"><span class="label">'
         + label + '</span><span class="value">' + str(count) + "</span>")
    if total > 0:
        o += '<span class="of">of ' + str(total) + "</span>"
    return o + "</button>"


def html_table(rows):
    n = len(rows)
    show = [0] * COL_COUNT
    show[COL_TICKER] = show[COL_SIGNAL] = show[COL_SAR] = 1
    max_abs_hist = 0.0
    bull = bear = sar_buy = sar_sell = macd_up = 0
    newest = ""
    for r in rows:
        if r.has_ohlc or r.close != 0:
            show[COL_CLOSE] = 1
        if has_change(r):
            show[COL_CHANGE] = 1
        if r.has_volume:
            show[COL_VOLUME] = 1
        if r.buy_bars >= 0:
            show[COL_BUY] = 1
        if r.sell_bars >= 0:
            show[COL_SELL] = 1
        if r.has_macd:
            show[COL_MACD] = show[COL_MACD_SIGNAL] = 1
        if r.has_hist:
            show[COL_HIST] = 1
            if abs(r.hist) > max_abs_hist:
                max_abs_hist = abs(r.hist)
        if r.cross:
            show[COL_CROSS] = 1
        if r.has_rsi:
            show[COL_RSI] = 1
        if r.has_adx:
            show[COL_ADX] = 1
        if r.has_score:
            show[COL_SCORE] = 1
        if r.trend != "":
            show[COL_TREND] = 1
        if has_high_low(r):
            show[COL_RANGE] = 1
        if has_open_close(r):
            show[COL_OPEN_CLOSE] = 1
        c = r.combined()
        if c > 0:
            bull += 1
        if c < 0:
            bear += 1
        if r.sar_trend > 0:
            sar_buy += 1
        if r.sar_trend < 0:
            sar_sell += 1
        if r.macd_state() > 0:
            macd_up += 1
        w = when(r)
        dw, dn = day_number(w), day_number(newest)
        if dw > dn or (dw == dn and strcmp(w, newest) > 0):
            newest = w

    title = cfg.html_table_title if cfg.html_table_title else "SAR and MACD Signals"
    generated = time.strftime("%Y-%m-%d %H:%M", time.localtime())

    o = ['<div class="osa-sm">\n<style>', HTML_CSS, "</style>\n", '<header class="sm-head">\n  <h1>', esc(title)]
    if cfg.html_table_date:
        o.append(' <span class="date">' + esc(cfg.html_table_date) + "</span>")
    o.append("</h1>\n  <p>" + str(n) + " ticker" + ("" if n == 1 else "s"))
    if newest:
        o.append(" &middot; data as of " + esc(newest))
    o.append(" &middot; generated " + generated + "</p>\n</header>\n")

    o.append('<div class="stats">'
             + stat("Bullish", bull, n, "bull", "bull")
             + stat("Bearish", bear, n, "bear", "bear")
             + stat("SAR buy", sar_buy, n, "bull", "sarbuy")
             + stat("SAR sell", sar_sell, n, "bear", "sarsell")
             + stat("MACD above signal", macd_up, n, "", "macdup")
             + "</div>\n")

    o.append('<div class="toolbar">\n'
             '  <input type="search" class="find" placeholder="Find ticker" aria-label="Find ticker">\n'
             '  <div class="chips" role="group" aria-label="Show">'
             '<button type="button" data-f="all" aria-pressed="true">All</button>'
             '<button type="button" data-f="bull" aria-pressed="false">Bullish</button>'
             '<button type="button" data-f="bear" aria-pressed="false">Bearish</button>'
             '<button type="button" data-f="mixed" aria-pressed="false">Mixed</button>'
             '</div>\n  <span class="count" aria-live="polite"></span>\n</div>\n')

    srt = sorted_column()
    ascending = default_ascending()
    if cfg.reverse_sort:
        ascending = not ascending
    o.append('<div class="tbl-wrap">\n<table>\n<thead><tr>')
    for c in range(COL_COUNT):
        if not show[c]:
            continue
        label, tip, numeric, first_asc = HTML_COLS[c]
        o.append('<th scope="col" data-type="' + ("num" if numeric else "text") + '"')
        if numeric and c != COL_SIGNAL and c != COL_SAR:
            o.append(' class="num"')
        o.append(' data-first="' + ("ascending" if first_asc else "descending") + '"')
        if c == srt:
            o.append(' aria-sort="' + ("ascending" if ascending else "descending") + '"')
        o.append('><button type="button" title="' + esc(tip) + '">' + label
                 + '<span class="arrow" aria-hidden="true"></span></button></th>')
    o.append("</tr></thead>\n<tbody>\n")
    for r in rows:
        o.append(html_row(r, show, max_abs_hist))
    o.append("</tbody>\n</table>\n")
    if n == 0:
        o.append('<p class="empty">No tickers matched.</p>\n')
    o.append('<p class="empty none-shown" hidden>No tickers match the filter.</p>\n</div>\n')

    o.append('<footer class="sm-foot">\n'
             '  <p><b>Signal</b>: <span class="badge bull">Bullish</span> SAR below price and MACD above its signal line; '
             '<span class="badge bear">Bearish</span> SAR above price and MACD below its signal line; '
             '<span class="badge mixed">Mixed</span> the two disagree. '
             'SAR buy and sell show the last flip of the Parabolic SAR; MACD cross shows the last time MACD crossed its signal line. '
             'Click a column title to sort; click again to reverse.</p>\n'
             '  <p>Rules based readings from public market data. Not financial advice.</p>\n'
             '</footer>\n'
             '<script>' + HTML_JS + '</script>\n</div>\n')
    return "".join(o)


def print_html(rows, fragment):
    table = html_table(rows)
    if fragment:
        out(cstr(table))
        return
    title = cfg.html_table_title if cfg.html_table_title else "SAR and MACD Signals"
    out('<!DOCTYPE html>\n<html lang="en">\n<head>\n<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        "<title>" + cstr(esc(title)) + "</title>\n"
        "<style>html,body{margin:0;background:#f6f5f1}"
        '@media (prefers-color-scheme: dark){html:not([data-theme="light"]),html:not([data-theme="light"]) body{background:#121211}}'
        'html[data-theme="dark"],html[data-theme="dark"] body{background:#121211}</style>\n'
        "</head>\n<body>\n" + cstr(table) + "</body>\n</html>\n")


# ----------------------------------------------------------- #
# Command line
# ----------------------------------------------------------- #

def version_message():
    out("\n")
    out(PROGRAM_DESCRIPTION + " version " + VERSION_STRING + "\n")
    out("Produced by: " + PRODUCED_BY + "\n")
    out("\n")


def help_message(short_help_menu=0):
    if short_help_menu:
        if cfg.num_command_line_args > 0:
            out("Starting program with command line arguments.\n")
        else:
            out("Starting program using default arguments.\n")
        out("Run with the --help argument for list of switches.\n")
        out("\n")
        return
    out("Usage: " + PROGRAM_NAME + " [args] folder|file [folder|file ...]\n")
    out("Reads the <TICKER>_<name>_YYYYMMDD_HHMMSS.csv bar files written by the Python trend\n")
    out("scripts (newest file per ticker) or an older sar_csv1/macd_csv1 combined report.\n")
    out("args: \n")
    out("     --help                Print help message and exit\n")
    out("     --version             Print version number and exit\n")
    out("     --debug               Enable debug mode default level --debug=1\n")
    out("     --verbose             Turn on verbose messaging to stderr\n")
    out("     --buy_signals         Only SAR buy with MACD at or above its signal line\n")
    out("     --sell_signals        Only SAR sell with MACD below its signal line\n")
    out("     --sortby=KEY          ticker (default), buy, sell, volume, change, close,\n")
    out("                           macd, hist, rsi, adx, score\n")
    out("                           (buy/sell: most recent signal first; numbers: largest first)\n")
    out("     --reverse             Reverse the sort order\n")
    out("     --top=N               Only list the first N rows\n")
    out("     --text                Output a text table instead of CSV\n")
    out("     --html                Output an HTML page with a sortable table instead of CSV\n")
    out("     --html_fragment       Output only the HTML table block, to add to another page\n")
    out("     --html_title          Title string for HTML table\n")
    out("     --html_date           Date string for HTML table\n")
    out("     --quote_link          Use default quote link or provide custom link\n")
    out("\n")


SORT_KEYS = ("ticker", "buy", "sell", "volume", "change", "close", "macd", "hist", "rsi", "adx", "score")


def process_dash_dash_arg(arg):
    arg, equal_arg = split_equal_arg(arg)
    arg = to_lower(arg)
    has_valid_args = 0
    if arg == "help" or arg == "?":
        help_message()
        return 0
    if arg == "version" or arg == "ver":
        version_message()
        return 0
    if arg == "debug":
        cfg.debug = 1
        if equal_arg:
            cfg.debug_level = to_int(equal_arg)
        has_valid_args = 1
    if arg == "verbose":
        cfg.verbose = 1
        has_valid_args = 1
    if arg == "buy_signals":
        cfg.get_top_buy_signals = 1
        has_valid_args = 1
    if arg == "sell_signals":
        cfg.get_top_sell_signals = 1
        has_valid_args = 1
    if arg == "text":
        has_valid_args = 1
        cfg.output_format = OUT_TEXT
    if arg == "html":
        has_valid_args = 1
        cfg.output_format = OUT_HTML
    if arg == "html_fragment":
        has_valid_args = 1
        cfg.output_format = OUT_HTML_FRAGMENT
    if arg == "reverse":
        cfg.reverse_sort = 1
        has_valid_args = 1
    if arg in ("html_title", "html_date", "top"):
        if not equal_arg:
            out("ERROR - The " + cstr(arg) + " switch requires an input argument\n")
            return 0
        if arg == "html_title":
            cfg.html_table_title = equal_arg
        if arg == "html_date":
            cfg.html_table_date = equal_arg
        if arg == "top":
            cfg.top_n = to_int(equal_arg)
        has_valid_args = 1
    if arg == "quote_link":
        if equal_arg:
            cfg.quote_link = equal_arg
        cfg.use_quote_link = 1
        has_valid_args = 1
    if arg == "sortby":
        if not equal_arg:
            out("ERROR - The sortby switch requires an input argument\n")
            return 0
        equal_arg = to_lower(equal_arg)
        if equal_arg in SORT_KEYS:
            cfg.sortby = SORT_KEYS.index(equal_arg)
        else:
            out("ERROR - Unknown sortby input argument\n")
            return 0
        has_valid_args = 1
    if not has_valid_args:
        out("Error unknown command line switch --" + arg + "\n")
    return has_valid_args


def process_args(argv):
    cfg.num_command_line_args = 0
    for a in argv[1:]:
        if a[:1] == "-":
            sw = a[1:2]
            if sw == "?":
                help_message()
                return 0
            if sw == "-":
                if not process_dash_dash_arg(a[2:].lstrip("-")):
                    return 0
            else:
                out("Error unknown command line switch " + a + "\n")
                return 0
            cfg.num_command_line_args += 1
    return 1


def run(argv):
    inputs = []
    args_done = False
    for a in argv[1:]:
        if a == "":
            continue
        if a[0] == "-":
            # The C++ program reruns the whole parse for every switch; the
            # result is the same every time, so once is enough.
            if not args_done:
                if not process_args(argv):
                    return 1
                args_done = True
        else:
            inputs.append(a)

    if not inputs:
        err("ERROR - You must input a trend CSV file or folder\n")
        version_message()
        help_message(1)
        return 1

    if cfg.verbose == 1:
        err("Verbose mode is on\n")
    if cfg.debug == 1:
        err("Debug mode is on, debug_level = " + str(cfg.debug_level) + "\n")

    files = []
    rows = []
    error_level = 0
    for path in inputs:
        if is_folder(path):
            scan_folder(files, path)
            continue
        if not is_file(path):
            err("ERROR - No such file or folder: " + path + "\n")
            error_level = 1
            continue
        if is_bar_file(path):
            parsed = parse_bar_file_name(base_name(path))
            if parsed:
                ticker, stamp = parsed
            else:
                ticker = base_name(path)
                cut = ticker.find("_")
                if cut < 0:
                    cut = ticker.find(".")
                if cut > 0:
                    ticker = ticker[:cut]
                ticker = to_upper(ticker)
                stamp = ""
            add_bar_file(files, path, ticker, stamp)
            continue
        err("INFO - Reading SAR/MACD report " + path + "\n")
        if not read_legacy_file(path, rows):
            err("ERROR - No trend bars or sar_csv1/macd_csv1 lines in " + path + "\n")
            error_level = 1

    num_files = 0
    for f in files:
        have = find_ticker(rows, f.ticker)
        if have is not None and not have.legacy and strcmp(have.stamp, f.stamp) >= 0:
            continue
        if not is_bar_file(f.path):
            continue
        row = read_bar_file(f.path, f.ticker, f.stamp)
        if row is None:
            continue
        num_files += 1
        if cfg.verbose:
            err("Read " + cstr(f.path) + "\n")
        if have is not None:
            have.copy_from(row)
        else:
            rows.append(row)
    if files:
        err("INFO - Read " + str(num_files) + " trend CSV file" + ("" if num_files == 1 else "s") + "\n")
    if not rows:
        err("ERROR - No SAR and MACD data found\n")
        return 1

    ptrs = [r for r in rows if selected(r)]
    ptrs.sort(key=functools.cmp_to_key(compare_rows))
    n = len(ptrs)
    if 0 < cfg.top_n < n:
        n = cfg.top_n
    ptrs = ptrs[:n]

    if cfg.output_format == OUT_TEXT:
        print_text(ptrs)
    elif cfg.output_format == OUT_HTML:
        print_html(ptrs, 0)
    elif cfg.output_format == OUT_HTML_FRAGMENT:
        print_html(ptrs, 1)
    else:
        print_csv(ptrs)
    return error_level


def main():
    argv = [os.fsencode(a).decode("latin-1") for a in sys.argv]
    try:
        rc = run(argv)
        flush_out()
    except BrokenPipeError:
        try:
            sys.stdout = None
        except Exception:
            pass
        os._exit(1)
    return rc


# ----------------------------------------------------------- #
# HTML style sheet and script, copied byte for byte from the C++ source
# ----------------------------------------------------------- #
HTML_CSS = r'''
.osa-sm {
  color-scheme: light;
  --bg: #f6f5f1; --surface: #fcfcfb; --surface-2: #f0efea; --border: #e2e0d8; --row-alt: #f8f7f3; --row-hover: #eef3fb;
  --text: #0b0b0b; --text-2: #52514e; --muted: #8a8880; --accent: #2a78d6;
  --up: #0b7a0b; --down: #c0392b;
  --bull-bg: #e3f4e3; --bull-fg: #0b6b0b; --bear-bg: #fbe5e3; --bear-fg: #b03228;
  --mixed-bg: #fdf0d5; --mixed-fg: #8a5a00; --bar-pos: #3fa34d; --bar-neg: #d0574a; --bar-track: #e6e4dd;
  background: var(--bg); color: var(--text);
  font: 14px/1.45 -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
  padding: 20px 16px 32px; max-width: 1500px; margin: 0 auto; box-sizing: border-box;
}
@media (prefers-color-scheme: dark) {
  :root:not([data-theme="light"]) .osa-sm {
    color-scheme: dark;
    --bg: #121211; --surface: #1a1a19; --surface-2: #232321; --border: #33322f; --row-alt: #1e1e1d; --row-hover: #1f2836;
    --text: #f0efec; --text-2: #c3c2b7; --muted: #8f8e86; --accent: #5b9ef0;
    --up: #4cc04c; --down: #ef6b5e;
    --bull-bg: #163a16; --bull-fg: #7fdc7f; --bear-bg: #42201c; --bear-fg: #f19a90;
    --mixed-bg: #3f3115; --mixed-fg: #f0c060; --bar-pos: #4cc04c; --bar-neg: #ef6b5e; --bar-track: #33322f;
  }
}
:root[data-theme="dark"] .osa-sm {
  color-scheme: dark;
  --bg: #121211; --surface: #1a1a19; --surface-2: #232321; --border: #33322f; --row-alt: #1e1e1d; --row-hover: #1f2836;
  --text: #f0efec; --text-2: #c3c2b7; --muted: #8f8e86; --accent: #5b9ef0;
  --up: #4cc04c; --down: #ef6b5e;
  --bull-bg: #163a16; --bull-fg: #7fdc7f; --bear-bg: #42201c; --bear-fg: #f19a90;
  --mixed-bg: #3f3115; --mixed-fg: #f0c060; --bar-pos: #4cc04c; --bar-neg: #ef6b5e; --bar-track: #33322f;
}
.osa-sm *, .osa-sm *::before, .osa-sm *::after { box-sizing: border-box; }
.osa-sm a { color: var(--accent); text-decoration: none; font-weight: 600; }
.osa-sm a:hover { text-decoration: underline; }
.osa-sm .sm-head h1 { margin: 0 0 4px; font-size: 24px; line-height: 1.2; }
.osa-sm .sm-head h1 .date { color: var(--text-2); font-weight: 400; font-size: 18px; }
.osa-sm .sm-head p { margin: 0; color: var(--text-2); }
.osa-sm .stats { display: grid; grid-template-columns: repeat(auto-fit, minmax(140px, 1fr)); gap: 10px; margin: 16px 0 12px; }
.osa-sm .stat { display: flex; flex-direction: column; align-items: flex-start; gap: 2px; text-align: left; cursor: pointer;
  background: var(--surface); border: 1px solid var(--border); border-left: 4px solid var(--border);
  border-radius: 10px; padding: 10px 12px; color: inherit; font: inherit; }
.osa-sm .stat:hover { border-color: var(--accent); }
.osa-sm .stat.bull { border-left-color: var(--bar-pos); }
.osa-sm .stat.bear { border-left-color: var(--bar-neg); }
.osa-sm .stat .label { color: var(--muted); font-size: 12px; text-transform: uppercase; letter-spacing: .04em; }
.osa-sm .stat .value { font-size: 22px; font-weight: 650; font-variant-numeric: tabular-nums; line-height: 1.2; }
.osa-sm .stat .of { color: var(--muted); font-size: 12px; }
.osa-sm .toolbar { display: flex; flex-wrap: wrap; gap: 10px 14px; align-items: center; margin: 0 0 10px; }
.osa-sm .find { flex: 0 1 220px; min-width: 140px; padding: 7px 10px; border: 1px solid var(--border); border-radius: 8px;
  background: var(--surface); color: var(--text); font: inherit; }
.osa-sm .find:focus, .osa-sm button:focus-visible { outline: 2px solid var(--accent); outline-offset: 1px; }
.osa-sm .chips { display: inline-flex; border: 1px solid var(--border); border-radius: 8px; overflow: hidden; }
.osa-sm .chips button { border: 0; border-right: 1px solid var(--border); background: var(--surface); color: var(--text-2);
  padding: 6px 12px; font: inherit; cursor: pointer; }
.osa-sm .chips button:last-child { border-right: 0; }
.osa-sm .chips button[aria-pressed="true"] { background: var(--accent); color: #fff; }
.osa-sm .count { color: var(--muted); font-size: 13px; }
.osa-sm .tbl-wrap { overflow: auto; max-height: 78vh; background: var(--surface); border: 1px solid var(--border); border-radius: 12px; }
.osa-sm table { border-collapse: separate; border-spacing: 0; width: 100%; font-variant-numeric: tabular-nums; }
.osa-sm th, .osa-sm td { padding: 7px 10px; text-align: left; border-bottom: 1px solid var(--border); white-space: nowrap; vertical-align: middle; }
.osa-sm thead th { position: sticky; top: 0; z-index: 2; background: var(--surface-2); padding: 0; }
.osa-sm thead th button { display: flex; align-items: center; gap: 4px; width: 100%; padding: 9px 10px; border: 0; background: none;
  color: var(--text-2); font: inherit; font-size: 12px; font-weight: 650; text-transform: uppercase; letter-spacing: .03em; cursor: pointer; }
.osa-sm thead th.num button { justify-content: flex-end; }
.osa-sm thead th button:hover { color: var(--text); }
.osa-sm thead th[aria-sort] button { color: var(--accent); }
.osa-sm .arrow::after { content: "\2195"; opacity: .35; font-size: 11px; }
.osa-sm th[aria-sort="ascending"] .arrow::after { content: "\25B2"; opacity: 1; }
.osa-sm th[aria-sort="descending"] .arrow::after { content: "\25BC"; opacity: 1; }
.osa-sm th:first-child, .osa-sm td:first-child { position: sticky; left: 0; z-index: 1; background: inherit; }
.osa-sm thead th:first-child { z-index: 3; }
.osa-sm tbody tr { background: var(--surface); }
.osa-sm tbody tr:nth-child(even of :not([hidden])) { background: var(--row-alt); }
.osa-sm tbody tr:hover { background: var(--row-hover); }
.osa-sm tbody tr:last-child td { border-bottom: 0; }
.osa-sm td.num { text-align: right; }
.osa-sm td.tk a, .osa-sm td.tk { font-weight: 650; }
.osa-sm .sub { display: block; color: var(--muted); font-size: 12px; font-weight: 400; }
.osa-sm .ago { font-weight: 600; }
.osa-sm .na { color: var(--muted); }
.osa-sm .up { color: var(--up); } .osa-sm .down { color: var(--down); }
.osa-sm .hot { color: var(--down); font-weight: 600; } .osa-sm .cold { color: var(--up); font-weight: 600; }
.osa-sm .weak { color: var(--muted); }
.osa-sm .badge { display: inline-block; padding: 1px 9px; border-radius: 999px; font-size: 12px; font-weight: 650; }
.osa-sm .badge.bull { background: var(--bull-bg); color: var(--bull-fg); }
.osa-sm .badge.bear { background: var(--bear-bg); color: var(--bear-fg); }
.osa-sm .badge.mixed { background: var(--mixed-bg); color: var(--mixed-fg); }
.osa-sm .hist { display: inline-flex; align-items: center; gap: 8px; }
.osa-sm .hbar { display: inline-block; width: 54px; height: 6px; background: var(--bar-track); border-radius: 3px; overflow: hidden; }
.osa-sm .hbar i { display: block; height: 100%; border-radius: 3px; }
.osa-sm .hbar.pos i { background: var(--bar-pos); }
.osa-sm .hbar.neg i { background: var(--bar-neg); margin-left: auto; }
.osa-sm .empty { padding: 16px; margin: 0; color: var(--muted); }
.osa-sm .sm-foot { color: var(--muted); font-size: 12.5px; margin-top: 14px; }
.osa-sm .sm-foot p { margin: 6px 0; }
.osa-sm .sm-foot .badge { font-size: 11px; }
@media (max-width: 640px) {
  .osa-sm { padding: 14px 16px 24px; }
  .osa-sm .sm-head h1 { font-size: 20px; }
  .osa-sm .stat .value { font-size: 19px; }
  .osa-sm .find { flex: 1 1 100%; }
  .osa-sm th, .osa-sm td { padding: 6px 8px; }
}
'''

HTML_JS = r'''
(function () {
  var root = document.currentScript && document.currentScript.closest('.osa-sm');
  if (!root) return;
  var table = root.querySelector('table'), tbody = table.tBodies[0];
  var heads = Array.prototype.slice.call(table.tHead.rows[0].cells);
  var rows = Array.prototype.slice.call(tbody.rows);
  var find = root.querySelector('.find'), count = root.querySelector('.count');
  var none = root.querySelector('.none-shown'), filter = 'all';

  function value(row, col, numeric) {
    var v = row.cells[col].getAttribute('data-v');
    if (v === null || v === '') return null;
    if (!numeric) return v.toLowerCase();
    var n = parseFloat(v);
    return isNaN(n) ? null : n;
  }

  function sortBy(col, dir) {
    var numeric = heads[col].getAttribute('data-type') === 'num';
    var keyed = rows.map(function (r, i) { return { r: r, i: i, v: value(r, col, numeric) }; });
    keyed.sort(function (a, b) {
      if (a.v === null || b.v === null) return a.v === b.v ? a.i - b.i : (a.v === null ? 1 : -1);
      var c = numeric ? a.v - b.v : (a.v < b.v ? -1 : (a.v > b.v ? 1 : 0));
      return c !== 0 ? (dir === 'ascending' ? c : -c) : a.i - b.i;
    });
    rows = keyed.map(function (k) { return k.r; });
    rows.forEach(function (r) { tbody.appendChild(r); });
    heads.forEach(function (h, i) {
      if (i === col) h.setAttribute('aria-sort', dir); else h.removeAttribute('aria-sort');
    });
  }

  heads.forEach(function (h, col) {
    h.querySelector('button').addEventListener('click', function () {
      var cur = h.getAttribute('aria-sort');
      var dir = cur ? (cur === 'ascending' ? 'descending' : 'ascending') : h.getAttribute('data-first');
      sortBy(col, dir);
    });
  });

  function matches(r) {
    var q = find.value.trim().toUpperCase();
    if (q && (r.getAttribute('data-t') || '').toUpperCase().indexOf(q) === -1) return false;
    var sig = r.getAttribute('data-sig'), sar = r.getAttribute('data-sar');
    switch (filter) {
      case 'bull': return sig === 'bull';
      case 'bear': return sig === 'bear';
      case 'mixed': return sig === 'mixed';
      case 'sarbuy': return sar === 'buy';
      case 'sarsell': return sar === 'sell';
      case 'macdup': return r.hasAttribute('data-macdup');
      default: return true;
    }
  }

  function apply() {
    var shown = 0;
    rows.forEach(function (r) { var ok = matches(r); r.hidden = !ok; if (ok) shown++; });
    count.textContent = 'Showing ' + shown + ' of ' + rows.length;
    if (none) none.hidden = shown !== 0 || rows.length === 0;
    root.querySelectorAll('.chips button').forEach(function (b) {
      b.setAttribute('aria-pressed', b.getAttribute('data-f') === filter ? 'true' : 'false');
    });
  }

  root.querySelectorAll('[data-f]').forEach(function (b) {
    b.addEventListener('click', function () {
      var f = b.getAttribute('data-f');
      filter = (filter === f && !b.closest('.chips')) ? 'all' : f;
      apply();
    });
  });
  find.addEventListener('input', apply);
  apply();
})();
'''


if __name__ == "__main__":
    sys.exit(main())
