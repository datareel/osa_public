# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""pandas_csv: the ONE writer of CSV files byte for byte as pandas writes them, with no pandas needed:
pd.DataFrame(rows, columns=...) (the dtype pandas infers per column; a missing key is NaN), .round(4) (float64
columns only, numpy's rounding), the public file's scrub (news columns, hot pick and other internal columns dropped,
rows whose Type starts with "news" dropped, banned "; " parts left out of text cells) and
to_csv(index=False, lineterminator='\\n') (floats as Python repr, NaN / None empty, bools True / False, csv module
quoting).

Cells are JSON-like Python values: str, bool, int, float, None, list, dict. A missing key becomes float("nan").
A dict cell is written as compact JSON in its own key order.
"""
import json
import math
import re

INT, FLOAT, BOOL, OBJECT = "int64", "float64", "bool", "object"
NAN = float("nan")


def py_repr(x):
    """repr(float)."""
    return repr(float(x))


def np_round4(x):
    """numpy round(x, 4): rint(x * 1e4) / 1e4 (halves to even; the sign of zero kept)."""
    if not math.isfinite(x):
        return x
    y = x * 10000.0
    if not math.isfinite(y):
        return y / 10000.0
    r = round(y) / 10000.0
    if r == 0 and math.copysign(1.0, x) < 0:
        return -0.0
    return r


def _is_nan(v):
    return isinstance(v, float) and math.isnan(v)


def py_list_repr(a):
    """repr() of a Python list of cells."""
    parts = []
    for x in a:
        if isinstance(x, str):
            q = '"' if ("'" in x and '"' not in x) else "'"
            s = q
            for ch in x:
                if ch == "\\":
                    s += "\\\\"
                elif ch == q:
                    s += "\\" + ch
                elif ch == "\n":
                    s += "\\n"
                else:
                    s += ch
            parts.append(s + q)
        else:
            parts.append(py_obj_str(x))
    return "[" + ", ".join(parts) + "]"


def py_obj_str(v):
    """str(value) of a cell (None -> "None", NaN -> "nan", a list as its repr)."""
    if isinstance(v, str):
        return v
    if isinstance(v, bool):
        return "True" if v else "False"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        return py_repr(v)
    if v is None:
        return "None"
    if isinstance(v, (list, tuple)):
        return py_list_repr(v)
    return json.dumps(v, separators=(",", ":"), ensure_ascii=False)


def infer(cells):
    """The dtype pandas gives a column: numbers (+ NaN / None) -> int64 or float64, bools -> bool (object with a
    missing value), anything with text -> object (None and NaN kept)."""
    has_int = has_float = has_bool = has_other = has_none = has_nan = False
    for c in cells:
        if c is None:
            has_none = True
        elif isinstance(c, bool):
            has_bool = True
        elif isinstance(c, int):
            has_int = True
        elif isinstance(c, float):
            if math.isnan(c):
                has_nan = True
            else:
                has_float = True
        else:
            has_other = True
    if has_other:
        return OBJECT
    if has_bool:
        return OBJECT if (has_int or has_float or has_none or has_nan) else BOOL
    if has_int or has_float:
        return FLOAT if (has_float or has_nan or has_none) else INT
    if has_nan and not has_none:
        return FLOAT
    return OBJECT


class Column:
    def __init__(self, name, dtype=OBJECT, cells=None):
        self.name = name
        self.dtype = dtype
        self.cells = cells if cells is not None else []


class Table:
    def __init__(self, cols=None, rows=0):
        self.cols = cols if cols is not None else []
        self.rows = rows


def make_table(rows, columns):
    """{c: row.get(c)} for each row, as pandas builds the frame: a missing key is NaN."""
    t = Table(rows=len(rows))
    for c in columns:
        cells = [r[c] if c in r else NAN for r in rows]
        t.cols.append(Column(c, infer(cells), cells))
    return t


def round4(t):
    for c in t.cols:
        if c.dtype == FLOAT:
            c.cells = [np_round4(float(v)) if (isinstance(v, (int, float)) and not isinstance(v, bool)) else v for v in c.cells]


# storage.PUBLIC_BANNED (no news wording on a public page): news, headline(s), article(s) and the news rating codes
# up_lot, up_little, down_little, down_lot, dumped, explode(s|d), surge(s|d), any case, and "source(s):".
# A243: whole words only, so a word that merely starts with one ("Surgery Partners", "Newsom", "Insurgent") is not news
# wording; the inflections ("Sales Surged", "explodes") still match. Underscores are word breaks, so the news columns
# (Latest_News, News_Title, Headline) are still banned.
PUBLIC_BANNED_RE = re.compile(r"(^|[^a-zA-Z])(?:(news|headlines?|articles?|up_lot|up_little|down_little|down_lot|"
                              r"dumped|explode[sd]?|surge[sd]?)(?![a-zA-Z])|(sources?:))", re.I | re.A)


def public_banned(s):
    return PUBLIC_BANNED_RE.search(s) is not None


def public_banned_word(s):
    """the first banned word of s as written ("" when none)"""
    m = PUBLIC_BANNED_RE.search(s)
    if not m:
        return ""
    return m.group(2) if m.group(2) is not None else m.group(3)


def public_cell(v):
    """A text cell with its banned "; " parts left out."""
    if not public_banned(v):
        return v
    return "; ".join(part for part in v.split("; ") if not public_banned(part))


_INTERNAL = {"Etf_Slot", "Premium_Slot", "Premium_Regime", "Employees", "Employees_Source", "Employees_As_Of",
             "Tiny_Staff", "Tiny_Lab", "Crowdfunded_Origin", "Crowdfunding_Forms", "Crowdfunding_First",
             "Crowdfunding_Last", "Crowdfunding_As_Of"}


def internal_column(n):
    """Columns that stay in the internal file only: the hot picks (Pick_*), the slots and regime of the SIP list, the
    employee and crowdfunding columns."""
    return n.startswith("Pick_") or n in _INTERNAL


def _ascii_lower(s):
    return "".join(chr(ord(c) + 32) if "A" <= c <= "Z" else c for c in s)


def public_table(t):
    """The public file's frame."""
    keep = [True] * t.rows
    for c in t.cols:
        if c.name == "Type":
            for i in range(t.rows):
                v = c.cells[i]
                s = "nan" if _is_nan(v) else py_obj_str(v)
                if _ascii_lower(s).startswith("news"):
                    keep[i] = False
    o = Table()
    for c in t.cols:
        if public_banned(c.name) or internal_column(c.name):
            continue
        cells = []
        for i in range(t.rows):
            if not keep[i]:
                continue
            v = c.cells[i]
            if c.dtype == OBJECT and isinstance(v, str):
                v = public_cell(v)
            cells.append(v)
        o.cols.append(Column(c.name, c.dtype, cells))
    o.rows = sum(keep)
    return o


def csv_field(s):
    """The csv module's QUOTE_MINIMAL field."""
    if not any(ch in s for ch in ',"\r\n'):
        return s
    return '"' + s.replace('"', '""') + '"'


def cell_text(c, v):
    if v is None or _is_nan(v):
        return ""
    if c.dtype == FLOAT:
        return py_repr(float(v))
    if c.dtype == INT:
        return str(int(v))
    if c.dtype == BOOL:
        return "True" if v else "False"
    return py_obj_str(v)


def to_csv(t):
    out = ",".join(csv_field(c.name) for c in t.cols) + "\n"
    for r in range(t.rows):
        out += ",".join(csv_field(cell_text(c, c.cells[r])) for c in t.cols) + "\n"
    return out
