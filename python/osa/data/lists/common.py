# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""lists common: what every list builder of `lists` shares (docs/lists.md).

The list files are read by the SIP plan producer and trader, so each is written byte for byte as the engine writes
it: json.dumps with indent and sort_keys, floats as repr, and the float statistics computed in the same order with
the same sums (CPython 3.12's sum() of floats is a compensated sum; py_fsum spells it out so the result does not
depend on the Python version). Daily bars keep the provider's float prices.
"""
import json
import math
import os
import re
import time
from dataclasses import dataclass

from osa.calendar import market as cal
from osa.core import json_io


# ---------------- Python number and text formatting ----------------

def py_float(v):
    """repr(float)."""
    return repr(float(v))


def py_fsum(v):
    """CPython 3.12 sum() of floats: Neumaier's compensated sum, the compensation added last."""
    if not v:
        return 0.0
    f, c = 0.0 + v[0], 0.0
    for x in v[1:]:
        t = f + x
        if abs(f) >= abs(x):
            c += (f - t) + x
        else:
            c += (x - t) + f
        f = t
    if c != 0.0 and math.isfinite(c):
        f += c
    return f


def fmt(f, v):
    """printf of one value ("%.2f", "%g", ...)."""
    return f % v


def py_round(v, digits):
    """round(v, digits): the exact binary value rounded half to even, read back."""
    if not math.isfinite(v):
        return v
    return float("%.*f" % (digits, v))


def py_round2(v):
    return py_round(v, 2)


def commas0(v):
    """f"{v:,.0f}"."""
    s = "%.0f" % v
    sign = ""
    if s.startswith("-"):
        sign, s = "-", s[1:]
    if not s.isdigit():
        return sign + s
    o = ""
    for i, ch in enumerate(s):
        if i and (len(s) - i) % 3 == 0:
            o += ","
        o += ch
    return sign + o


def py_strip(s):
    return s.strip()


def ascii_upper(s):
    return "".join(chr(ord(c) - 32) if "a" <= c <= "z" else c for c in s)


def ascii_only(s):
    return all(ord(c) < 0x80 for c in s)


def py_dumps(v, indent):
    """json.dumps(v, indent=indent, sort_keys=True) (indent < 0: one line with ", " and ": "); ensure_ascii."""
    return json.dumps(v, indent=None if indent < 0 else indent, sort_keys=True)


def py_dumps_ordered(v, indent):
    """The same in insertion order."""
    return json.dumps(v, indent=None if indent < 0 else indent)


# ---------------- CSV ----------------

class Csv:
    """Python's csv module: quoted fields, "" in quotes, any line end; empty rows skipped."""

    def __init__(self):
        self.header = []
        self.rows = []

    def col(self, name):
        try:
            return self.header.index(name)
        except ValueError:
            return -1

    def cell(self, r, c):
        if c < 0 or r >= len(self.rows) or c >= len(self.rows[r]):
            return ""
        return self.rows[r][c]


def parse_csv(text):
    allrows, rec, f = [], [], []
    q = field = False
    i, n = 0, len(text)

    def end_row():
        nonlocal rec, f, field
        if field or rec:
            rec.append("".join(f))
            allrows.append(rec)
        rec, f, field = [], [], False

    while i < n:
        c = text[i]
        if q:
            if c == '"':
                if i + 1 < n and text[i + 1] == '"':
                    f.append('"')
                    i += 1
                else:
                    q = False
            else:
                f.append(c)
            i += 1
            continue
        if c == '"' and not f:
            q = field = True
        elif c == ",":
            rec.append("".join(f))
            f = []
            field = True
        elif c in "\n\r":
            if c == "\r" and i + 1 < n and text[i + 1] == "\n":
                i += 1
            end_row()
        else:
            f.append(c)
            field = True
        i += 1
    end_row()
    out = Csv()
    if allrows:
        out.header = allrows[0]
        out.rows = allrows[1:]
    return out


_FLOAT_TEXT = re.compile(r"[+-]?((\d+\.?\d*|\.\d+)([eE][+-]?\d+)?|0[xX][0-9a-fA-F]+)\Z")


def parse_float_text(s):
    """float(s) on a whole, finite number (strtod's text); None otherwise."""
    t = s.strip()
    if not t or not _FLOAT_TEXT.match(t):
        return None
    try:
        x = float(t) if not t.lstrip("+-").lower().startswith("0x") else float.fromhex(t)
    except ValueError:
        return None
    return x if math.isfinite(x) else None


# ---------------- daily bars ----------------

@dataclass
class DailyBar:
    day: str = ""   # US Eastern session day YYYY-MM-DD
    o: float = 0.0
    h: float = 0.0
    l: float = 0.0
    c: float = 0.0
    v: float = 0.0


def _num(j, k):
    v = j.get(k)
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    x = float(v)
    return x if math.isfinite(x) else None


def bars_from_lines(text):
    """The engine's feed lines ({"k": "d", "s": SYM, "d": day, "o", "h", "l", "c", "v"}): daily bars per symbol, oldest
    first (a stable sort by day). A line that is not JSON, not "k": "d", has no symbol or a field that is not a number
    is skipped. A dict symbol -> [DailyBar], keys in sorted order."""
    out = {}
    for line in text.split("\n"):
        if not line.strip():
            continue
        try:
            j = json.loads(line)
        except ValueError:
            continue
        if not isinstance(j, dict) or j.get("k") != "d" or not isinstance(j.get("s"), str):
            continue
        s = j["s"]
        if not s or not isinstance(j.get("d"), str):
            continue
        vals = [_num(j, k) for k in ("o", "h", "l", "c", "v")]
        if any(x is None for x in vals):
            continue
        out.setdefault(s, []).append(DailyBar(j["d"], *vals))
    for k in out:
        out[k].sort(key=lambda b: b.day)
    return {k: out[k] for k in sorted(out)}


def bars_to_lines(bars):
    o = []
    for s in sorted(bars):
        for b in bars[s]:
            o.append('{"k": "d", "s": %s, "d": %s, "o": %s, "h": %s, "l": %s, "c": %s, "v": %s}\n' % (
                json.dumps(s), json.dumps(b.day), py_float(b.o), py_float(b.h), py_float(b.l), py_float(b.c),
                py_float(b.v)))
    return "".join(o)


# ---------------- the screener's profile table ----------------

def newest_profile_table(osa_data):
    """var/stock_market_data/finvizelite_profile_stock_table_*.csv, the newest by name; "" when there is none."""
    d = os.path.join(osa_data, "var", "stock_market_data")
    try:
        names = os.listdir(d)
    except OSError:
        return ""
    files = sorted(os.path.join(d, n) for n in names
                   if n.startswith("finvizelite_profile_stock_table_") and len(n) > 4 and n.endswith(".csv"))
    return files[-1] if files else ""


@dataclass
class ProfileRow:
    company: str = ""
    market_cap: float = None


def read_profile_table(path):
    """Ticker (stripped, upper case) -> ProfileRow (Company as written, Market Cap float or None)."""
    out = {}
    text = json_io.read_text(path) if path else None
    if text is None:
        return out
    t = parse_csv(text)
    tc, cc, mc = t.col("Ticker"), t.col("Company"), t.col("Market Cap")
    if tc < 0:
        return out
    for r in range(len(t.rows)):
        tk = ascii_upper(t.cell(r, tc).strip())
        if not tk:
            continue
        cap = parse_float_text(t.cell(r, mc)) if mc >= 0 else None
        out[tk] = ProfileRow(t.cell(r, cc), cap)
    return dict(sorted(out.items()))


# ---------------- time ----------------

@dataclass
class IsoTime:
    wall: int = 0       # the clock's seconds counted as if UTC (fractions dropped)
    aware: bool = False
    offset: int = 0     # seconds east of UTC


def parse_iso_time(text):
    """datetime.fromisoformat's text: YYYY-MM-DD[(T| )HH[:MM[:SS[.ffffff]]]][Z|+hh[:mm]|-hh[:mm]]. IsoTime or None."""
    if not isinstance(text, str) or len(text) < 10:
        return None
    d = cal.parse_date(text[:10])
    if d is None:
        return None
    out = IsoTime()
    secs = 0
    i, n = 10, len(text)

    def two():
        nonlocal i
        if i + 2 > n or not text[i].isdigit() or not text[i + 1].isdigit() or not text[i:i + 2].isascii():
            return None
        v = int(text[i:i + 2])
        i += 2
        return v

    if i < n:
        if text[i] not in "T ":
            return None
        i += 1
        mm = ss = 0
        hh = two()
        if hh is None:
            return None
        if i < n and text[i] == ":":
            i += 1
            mm = two()
            if mm is None:
                return None
            if i < n and text[i] == ":":
                i += 1
                ss = two()
                if ss is None:
                    return None
                if i < n and text[i] in ".,":
                    j = i + 1
                    while j < n and "0" <= text[j] <= "9":
                        j += 1
                    if j == i + 1:
                        return None
                    i = j
        if hh > 23 or mm > 59 or ss > 59:
            return None
        secs = hh * 3600 + mm * 60 + ss
        if i < n:
            if text[i] == "Z" and i + 1 == n:
                out.aware = True
            elif text[i] in "+-":
                sign = -1 if text[i] == "-" else 1
                i += 1
                oh = two()
                if oh is None:
                    return None
                om = 0
                if i < n and text[i] == ":":
                    i += 1
                if i < n:
                    om = two()
                    if om is None:
                        return None
                if i != n or oh > 23 or om > 59:
                    return None
                out.aware = True
                out.offset = sign * (oh * 3600 + om * 60)
            else:
                return None
    out.wall = cal.days_from_civil(d) * 86400 + secs
    return out


def generated_iso(t):
    """datetime.now().astimezone().isoformat(timespec='seconds') in US Eastern: 2026-12-14T20:30:03-05:00."""
    off = cal.et_offset(t)
    a = abs(off)
    return cal.et_iso(t) + "%s%02d:%02d" % ("-" if off < 0 else "+", a // 3600, a % 3600 // 60)


def now_epoch():
    """time.time(): seconds with microseconds."""
    return round(time.time(), 6)

