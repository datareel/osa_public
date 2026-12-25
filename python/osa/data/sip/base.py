# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""base: the shared helpers of the SIP plan run (the engine's sip_io, sip_rows, sip_bars, sip_csv and sip_py_json).

Rows are dicts in insertion order with the run's Python semantics: a missing key is NaN, truthy() is Python's
truthiness (NaN true; None, 0, "", [] false), f() is a finite number or None. Numbers keep their JSON kind (an int
stays an int, a computed value is a float), because the CSV writer prints 10 for an int and 10.0 for a float.
Divisions use div() where a divisor can be 0 (IEEE results, as the engine gets them, never an exception)."""
import json
import math
import os
import re

from osa.calendar import market as cal
from osa.core import json_io
from osa.core import pandas_csv as pd

NAN = float("nan")
INF = float("inf")


# ---------------- numbers ----------------

def is_num(v):
    """A JSON number (not a bool)."""
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def isnan(v):
    return isinstance(v, float) and v != v


def div(a, b):
    """a / b with IEEE results (x / 0 = +-inf, 0 / 0 = nan)."""
    if b == 0:
        if a != a or a == 0:
            return NAN
        return math.copysign(INF, a) * math.copysign(1.0, b)
    return a / b


_STRTOD = re.compile(r"[ \t\n\v\f\r]*([+-]?(?:(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?|inf(?:inity)?|nan))", re.I)


def strtod(s):
    """(value, end index) as C strtod parses a decimal: (None, 0) when no number starts the text."""
    m = _STRTOD.match(s)
    if not m:
        return None, 0
    t = m.group(1).lower()
    try:
        v = float(t)
    except ValueError:
        return None, 0
    return v, m.end()


def strtod_whole(s):
    """strtod with the whole text a number, else None."""
    v, end = strtod(s)
    if v is None or end != len(s):
        return None
    return v


def strtod_value(s):
    """strtod's value of a text (0.0 when no number starts it)."""
    v, _ = strtod(s)
    return 0.0 if v is None else v


def py_round(x, n):
    """Python round(x, n) as the engine makes it: the correctly rounded decimal text read back."""
    if not math.isfinite(x):
        return x
    return float("%.*f" % (n, x))


pyround = py_round


def fmtf(v, dec):
    """f"{v:.{dec}f}" """
    if v != v:
        return "nan"
    if math.isinf(v):
        return "inf" if v > 0 else "-inf"
    return "%.*f" % (dec, v)


def fmtpf(v, dec):
    """f"{v:+.{dec}f}" """
    s = fmtf(v, dec)
    return s if (s[0] == "-" or v != v) else "+" + s


def pct(v, dec, plus):
    """f"{v:.{dec}%}" / f"{v:+.{dec}%}" """
    return (fmtpf(v * 100, dec) if plus else fmtf(v * 100, dec)) + "%"


def fmtg(v):
    return "%g" % v


def r4or2(x):
    return py_round(x, 4) if x < 1 else py_round(x, 2)


def clamp(x, lo, hi):
    return max(lo, min(hi, x))


def ascii_lower(s):
    return "".join(chr(ord(c) + 32) if "A" <= c <= "Z" else c for c in s)


def ascii_upper(s):
    return "".join(chr(ord(c) - 32) if "a" <= c <= "z" else c for c in s)


def cint(x):
    """C's (int) cast of a double (truncation toward zero)."""
    if x != x or math.isinf(x):
        return 0
    return int(x)


# ---------------- JSON ----------------

def _reject(c):
    raise ValueError("not JSON: " + c)


def loads(text):
    """json.loads as the engine's parser takes it: NaN / Infinity are not JSON."""
    return json.loads(text, parse_constant=_reject)


def read_file(path):
    t = json_io.read_text(path)
    return t


def read_json(path):
    """(value, "") or (None, why)."""
    t = json_io.read_text(path)
    if t is None:
        return None, "cannot read " + path
    try:
        return loads(t), ""
    except ValueError as e:
        return None, path + ": " + str(e)


def write_file(path, body):
    """The one atomic write (temp file, fsync, rename)."""
    return json_io.atomic_write(path, body)[0]


def jnum(j, k, d):
    v = j.get(k) if isinstance(j, dict) else None
    return float(v) if is_num(v) else d


def jbool(j, k, d):
    if not isinstance(j, dict) or k not in j:
        return d
    v = j[k]
    if isinstance(v, bool):
        return v
    if is_num(v):
        return v != 0
    return d


def jstr(j, k, d=""):
    v = j.get(k) if isinstance(j, dict) else None
    return v if isinstance(v, str) else d


def _py_str(s):
    out = ['"']
    for ch in s:
        c = ord(ch)
        if c < 0x80:
            if ch == '"':
                out.append('\\"')
            elif ch == "\\":
                out.append("\\\\")
            elif ch == "\n":
                out.append("\\n")
            elif ch == "\r":
                out.append("\\r")
            elif ch == "\t":
                out.append("\\t")
            elif ch == "\b":
                out.append("\\b")
            elif ch == "\f":
                out.append("\\f")
            elif c < 0x20:
                out.append("\\u%04x" % c)
            else:
                out.append(ch)
        elif c >= 0x10000:
            c -= 0x10000
            out.append("\\u%04x\\u%04x" % (0xd800 + (c >> 10), 0xdc00 + (c & 0x3ff)))
        else:
            out.append("\\u%04x" % c)
    out.append('"')
    return "".join(out)


def _py_dump(out, j, indent, level):
    def nl(lv):
        out.append("\n" + " " * (indent * lv))
    if j is None:
        out.append("null")
    elif isinstance(j, bool):
        out.append("true" if j else "false")
    elif isinstance(j, int):
        out.append(str(j))
    elif isinstance(j, float):
        if j != j:
            out.append("NaN")
        elif math.isinf(j):
            out.append("Infinity" if j > 0 else "-Infinity")
        else:
            out.append(repr(j))
    elif isinstance(j, str):
        out.append(_py_str(j))
    elif isinstance(j, (list, tuple)):
        if not j:
            out.append("[]")
            return
        out.append("[")
        for i, v in enumerate(j):
            if i:
                out.append("," if indent >= 0 else ", ")
            if indent >= 0:
                nl(level + 1)
            _py_dump(out, v, indent, level + 1)
        if indent >= 0:
            nl(level)
        out.append("]")
    elif isinstance(j, dict):
        if not j:
            out.append("{}")
            return
        out.append("{")
        for i, (k, v) in enumerate(j.items()):
            if i:
                out.append("," if indent >= 0 else ", ")
            if indent >= 0:
                nl(level + 1)
            out.append(_py_str(k))
            out.append(": ")
            _py_dump(out, v, indent, level + 1)
        if indent >= 0:
            nl(level)
        out.append("}")
    else:
        out.append("null")


def py_dumps(j, indent=-1):
    """Python's json.dumps(j) (indent < 0) or json.dumps(j, indent=N), byte for byte, keys in insertion order."""
    out = []
    _py_dump(out, j, indent, 0)
    return "".join(out)


def jdump(j):
    """The engine's compact dump (keys in insertion order, no spaces), for the work files."""
    return json.dumps(j, separators=(",", ":"), ensure_ascii=False, allow_nan=True)


# ---------------- a CSV table as pandas wrote it ----------------

class Table:
    def __init__(self):
        self.columns = []
        self.rows = []
        self.index = {}

    def has(self, c):
        return c in self.index

    def size(self):
        return len(self.rows)

    def empty(self):
        return not self.rows

    def cell(self, r, c):
        i = self.index.get(c)
        if i is None or i >= len(self.rows[r]):
            return ""
        return self.rows[r][i]

    def num(self, r, c):
        """pd.to_numeric(errors='coerce')"""
        s = self.cell(r, c)
        if not s:
            return NAN
        v, end = strtod(s)
        if v is None:
            return NAN
        while end < len(s) and s[end] == " ":
            end += 1
        return NAN if end < len(s) else v


def parse_csv(text):
    recs, rec, field = [], [], []
    quoted = any_ = False
    i, n = 0, len(text)
    while i < n:
        ch = text[i]
        if quoted:
            if ch == '"':
                if i + 1 < n and text[i + 1] == '"':
                    field.append('"')
                    i += 1
                else:
                    quoted = False
            else:
                field.append(ch)
            i += 1
            continue
        if ch == '"':
            quoted = any_ = True
        elif ch == ",":
            rec.append("".join(field))
            field = []
            any_ = True
        elif ch == "\r":
            pass
        elif ch == "\n":
            rec.append("".join(field))
            field = []
            recs.append(rec)
            rec = []
            any_ = False
        else:
            field.append(ch)
            any_ = True
        i += 1
    if any_ or field or rec:
        rec.append("".join(field))
        recs.append(rec)
    t = Table()
    if not recs or (len(recs) == 1 and len(recs[0]) == 1 and recs[0][0] == ""):
        return t
    t.columns = recs[0]
    for k, c in enumerate(t.columns):
        t.index[c] = k
    t.rows = recs[1:]
    return t


def read_csv(path):
    text = json_io.read_text(path)
    if text is None:
        return None, "cannot read " + path
    return parse_csv(text), ""


# ---------------- the run inputs folder ----------------

class RunInputs:
    def __init__(self):
        self.dir = ""
        self.meta = {}
        self.settings = {}
        self.news_hot = []
        self.picks = []
        self.screen = None      # the active AI screener's screen/1 (screen.json), None when none
        self.hv_picks = None    # the hourly volume picks (hv_picks.json, hv_picks/1), None when none
        self.universe = Table()
        self.gainers = Table()
        self.stamp = self.now = self.phase = ""

    def load(self, d):
        """"" or why."""
        self.dir = d
        self.meta, err = read_json(d + "/meta.json")
        if self.meta is None:
            return err
        st = self.meta.get("settings", {}) if isinstance(self.meta, dict) else {}
        self.settings = st if isinstance(st, dict) else {}
        self.stamp = jstr(self.meta, "stamp")
        self.now = jstr(self.meta, "now")
        self.phase = jstr(self.meta, "phase")
        self.universe, err = read_csv(d + "/universe.csv")
        if self.universe is None:
            return err
        self.gainers, err = read_csv(d + "/gainers.csv")
        if self.gainers is None:
            return err
        nh, _ = read_json(d + "/news_hot.json")
        self.news_hot = nh if isinstance(nh, list) else []
        pk, _ = read_json(d + "/picks.json")
        self.picks = pk if isinstance(pk, list) else []
        sc, _ = read_json(d + "/screen.json")
        self.screen = sc if isinstance(sc, dict) else None
        hv, _ = read_json(d + "/hv_picks.json")
        self.hv_picks = hv if isinstance(hv, dict) else None
        return ""


def session_phase(now_iso):
    """'pre' before 9:30, 'regular' to the close (13:00 on an early close day), then 'post' (clock time, US Eastern)."""
    if len(now_iso) < 16:
        return "regular"
    hh, mm = _atoi(now_iso[11:13]), _atoi(now_iso[14:16])
    m = hh * 60 + mm
    d = cal.parse_date(now_iso[:10])
    close = cal.close_minute(d) if d is not None else 960
    return "pre" if m < 570 else "regular" if m < close else "post"


def _atoi(s):
    m = re.match(r"\s*([+-]?\d+)", s)
    return int(m.group(1)) if m else 0


atoi = _atoi


# ---------------- rows ----------------

def truthy(v):
    if v is None:
        return False
    if isinstance(v, bool):
        return v
    if isinstance(v, float):
        return v != 0 or v != v
    if isinstance(v, int):
        return v != 0
    if isinstance(v, (str, list, dict)):
        return len(v) > 0
    return True


def get(r, k):
    return r.get(k) if isinstance(r, dict) else None


def rtruthy(r, k):
    return truthy(get(r, k))


def f(v):
    """daytrade._f: float(value) when finite (a numeric text too), else None."""
    if isinstance(v, bool):
        return 1.0 if v else 0.0
    if isinstance(v, (int, float)):
        d = float(v)
        return d if math.isfinite(d) else None
    if isinstance(v, str):
        d = strtod_whole(v)
        if d is not None and math.isfinite(d):
            return d
    return None


def fk(r, k):
    return f(get(r, k))


def f0(r, k):
    v = fk(r, k)
    return v if v is not None else 0.0


def for_(r, k, d):
    """`_f(x) or default`: 0 is falsy too."""
    v = fk(r, k)
    return v if (v is not None and v != 0) else d


def rstr(r, k):
    v = get(r, k)
    return v if isinstance(v, str) else ""


def nlohmann_float(x):
    return repr(x)


def pystr(v):
    """str(value) as Python prints it, for the few places that format a value whatever its type."""
    if isinstance(v, str):
        return v
    if v is None:
        return "None"
    if isnan(v):
        return "nan"
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, float):
        return nlohmann_float(v)
    return jdump(v)


def num_or_nan(v):
    x = f(v)
    return x if x is not None else NAN


def frame_records(rows):
    """pd.DataFrame(rows).to_dict('records'): every row gets every column; missing -> NaN; None -> NaN in a column
    holding numbers."""
    cols, kind = [], {}
    for r in rows:
        for k, v in r.items():
            if k not in kind:
                kind[k] = 0
                cols.append(k)
            if is_num(v):
                kind[k] |= 1
            elif v is not None:
                kind[k] |= 2
    out = []
    for r in rows:
        o = {}
        for c in cols:
            if c not in r:
                o[c] = NAN
            elif r[c] is None and kind[c] == 1:
                o[c] = NAN
            else:
                o[c] = r[c]
        out.append(o)
    return out


def columns_of(rows):
    out, seen = [], set()
    for r in rows:
        for k in r:
            if k not in seen:
                seen.add(k)
                out.append(k)
    return out


# ---------------- US Eastern time ----------------

class Local:
    __slots__ = ("y", "m", "d", "hour", "minute", "second", "wday")


def local(t):
    """The US Eastern broken-down time of UTC seconds t (wday: 0 = Sunday, as struct tm)."""
    e = cal.to_et(int(t))
    lt = Local()
    lt.y, lt.m, lt.d = e.date.y, e.date.m, e.date.d
    lt.hour, lt.minute, lt.second = e.minute // 60, e.minute % 60, e.second
    lt.wday = cal.weekday(e.date)
    return lt


def et_local(t):
    lt = local(t)
    return "%04d-%02d-%02d %02d:%02d:%02d" % (lt.y, lt.m, lt.d, lt.hour, lt.minute, lt.second)


def ymd(lt):
    return lt.y * 10000 + lt.m * 100 + lt.d


def ymd_iso(d):
    return "%04d-%02d-%02d" % (d // 10000, d // 100 % 100, d % 100)


def day_number(d):
    return cal.days_from_civil(cal.Date(d // 10000, d // 100 % 100, d % 100))


def from_day_number(n):
    x = cal.civil_from_days(n)
    return x.y * 10000 + x.m * 100 + x.d


def weekday(d):
    """Monday 0"""
    return (day_number(d) + 3) % 7


def cal_date(d):
    """a yyyymmdd as the market calendar's date"""
    return cal.Date(d // 10000, d // 100 % 100, d % 100)


def trading_day(d):
    return cal.is_trading_day(cal_date(d))


def close_min(d):
    """the day's close minute (960, or 780 on an early close day)"""
    return cal.close_minute(cal_date(d))


def next_bday(d):
    """A161: the next TRADING day (weekends and exchange holidays skipped)"""
    n = day_number(d)
    while True:
        n += 1
        if (n + 3) % 7 < 5 and trading_day(from_day_number(n)):
            return from_day_number(n)


def prev_bday(d):
    n = day_number(d)
    while True:
        n -= 1
        if (n + 3) % 7 < 5 and trading_day(from_day_number(n)):
            return from_day_number(n)


# ---------------- intraday bars ----------------

class IBar:
    __slots__ = ("ts", "o", "h", "l", "c", "v", "minute", "day")

    def __init__(self):
        self.ts = 0
        self.o = self.h = self.l = self.c = self.v = NAN
        self.minute = 0
        self.day = 0

    def hour(self):
        return self.minute // 60


def _bnum(j, k):
    v = j.get(k)
    return float(v) if is_num(v) else NAN


def frame_from_lines(lines):
    out = []
    for j in lines:
        b = IBar()
        ts = j.get("ts", 0)
        b.ts = int(ts) if is_num(ts) else 0
        b.o, b.h, b.l, b.c, b.v = _bnum(j, "o"), _bnum(j, "h"), _bnum(j, "l"), _bnum(j, "c"), _bnum(j, "v")
        lt = local(b.ts)
        b.minute = lt.hour * 60 + lt.minute
        b.day = ymd(lt)
        out.append(b)
    return out


def where(frame, keep):
    return [b for b in frame if keep(b)]


def vol_sum(frame):
    s = 0.0
    for b in frame:
        if b.v == b.v:
            s += b.v
    return s


def max_high(frame):
    m = NAN
    for b in frame:
        if b.h == b.h and not (b.h <= m):
            m = b.h
    return m


def min_low(frame):
    m = NAN
    for b in frame:
        if b.l == b.l and not (b.l >= m):
            m = b.l
    return m


def mean_skipna(v):
    s, n = 0.0, 0
    for x in v:
        if x == x:
            s += x
            n += 1
    return s / n if n else NAN


def argmax(v):
    k = 0
    for i, x in enumerate(v):
        if x != x:
            return i
        if x > v[k]:
            k = i
    return k


def argmin(v):
    k = 0
    for i, x in enumerate(v):
        if x != x:
            return i
        if x < v[k]:
            k = i
    return k


def np_percentile(v, q_pct):
    if not v:
        return NAN
    for x in v:
        if x != x:
            return NAN
    v = sorted(v)
    q = q_pct / 100.0
    pos = q * float(len(v) - 1)
    lo = math.floor(pos)
    i = int(lo)
    j = min(i + 1, len(v) - 1)
    t = pos - lo
    a, b = v[i], v[j]
    d = b - a
    return b - d * (1 - t) if t >= 0.5 else a + d * t


def np_median(v):
    if not v:
        return NAN
    for x in v:
        if x != x:
            return NAN
    v = sorted(v)
    n = len(v)
    return v[n // 2] if n % 2 else (v[n // 2 - 1] + v[n // 2]) / 2.0


def fmt_clock(minutes):
    """570 -> '9:30 AM' (round half to even)"""
    if minutes != minutes:
        return ""
    m = int(round(minutes))
    h, mm = m // 60, m % 60
    suffix = "AM" if h < 12 else "PM"
    h12 = h % 12 if h % 12 else 12
    return "%d:%02d %s" % (h12, mm, suffix)


def pair_json(a, b):
    return [float(a), float(b)]


def np_pairwise_sum(a, lo=0, n=None):
    """numpy's float64 add.reduce (pairwise_sum_DOUBLE)."""
    if n is None:
        n = len(a) - lo
    if n < 8:
        r = 0.0
        for i in range(n):
            r += a[lo + i]
        return r
    if n <= 128:
        r = [a[lo + j] for j in range(8)]
        i = 8
        end = n - (n % 8)
        while i < end:
            for j in range(8):
                r[j] += a[lo + i + j]
            i += 8
        res = ((r[0] + r[1]) + (r[2] + r[3])) + ((r[4] + r[5]) + (r[6] + r[7]))
        while i < n:
            res += a[lo + i]
            i += 1
        return res
    n2 = n // 2
    n2 -= n2 % 8
    return np_pairwise_sum(a, lo, n2) + np_pairwise_sum(a, lo + n2, n - n2)


# ---------------- the CSV writer (osa.core.pandas_csv) ----------------

def make_table(rows, columns):
    return pd.make_table(rows, columns)


def round4(t):
    pd.round4(t)


def public_table(t):
    return pd.public_table(t)


def to_csv(t):
    return pd.to_csv(t)


csv_field = pd.csv_field
py_obj_str = pd.py_obj_str


def exists(p):
    return os.path.exists(p)
