# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The frames of the TAM technical report CSV files: a frame with pandas' column types, pd.read_csv's types
(keep_default_na=False, only an empty cell is missing), pd.DataFrame(records), DataFrame.round, pd.concat, the file
names under all_stocks/<SYM>/, prune_runs and merge_summary. The CSV text itself is written by the one writer,
python/osa/core/pandas_csv.py (to_csv(index=False)).

Cells are JSON-like Python values; an int stays an int and a float a float (pandas' int64 / float64)."""
import math
import os
import re
import tempfile

from osa.core import pandas_csv as pcsv
from osa.data.hold_data.pyfmt import csv_rows, fixed, pandas_xstrtod, py_str, read_file

NAN = float("nan")
INT, FLT, BOOL, OBJ, DT = "INT", "FLT", "BOOL", "OBJ", "DT"


class Frame:
    def __init__(self, cols=None, kind=None, rows=None):
        self.cols = list(cols or [])
        self.kind = list(kind or [])
        self.rows = list(rows or [])     # dicts keyed by column; a missing cell None (NaN for a FLT column)

    def has(self, c):
        return c in self.cols

    def index(self, c):
        return self.cols.index(c) if c in self.cols else -1

    def copy(self):
        return Frame(self.cols, self.kind, [dict(r) for r in self.rows])


def jget(o, k):
    return o.get(k) if isinstance(o, dict) else None


def isnum(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def missing(v):
    return v is None or (isinstance(v, float) and math.isnan(v))


def num(v):
    """htmlkit.num: a finite float (or a number in text), else None"""
    if isinstance(v, bool):
        x = 1.0 if v else 0.0
    elif isinstance(v, (int, float)):
        x = float(v)
    elif isinstance(v, str):
        t = v.strip(" \t\n")
        if not t:
            return None
        x = _strtod_whole(t)
        if x is None:
            return None
    else:
        return None
    return x if math.isfinite(x) else None


_STRTOD = re.compile(r"[ \t\n\v\f\r]*[+-]?((\d+\.?\d*|\.\d+)([eE][+-]?\d+)?|inf|infinity|nan)", re.I)


def _strtod_whole(t):
    if not _STRTOD.fullmatch(t):
        return None
    return float(t.strip(" \t\n\v\f\r"))


def py_round(x, d):
    """round(x, d), the sign of zero kept"""
    if not math.isfinite(x):
        return x
    r = float("%.*f" % (d, x))
    if r == 0 and math.copysign(1.0, x) < 0:
        r = -0.0
    return r


def np_round(x, d):
    """numpy around: nearbyint(x * 10**d) / 10**d"""
    if not math.isfinite(x):
        return x
    f = math.pow(10.0, d)
    y = x * f
    if not math.isfinite(y):
        return y / f
    return math.copysign(float(round(y)), y) / f if round(y) == 0 else float(round(y)) / f


def lower(s):
    return "".join(c.lower() if "A" <= c <= "Z" else c for c in s)


def parse_int(s):
    t = s.strip(" ")
    if not t:
        return None
    i = 1 if t[0] in "+-" else 0
    if i >= len(t) or not all("0" <= ch <= "9" for ch in t[i:]):
        return None
    v = int(t)
    return v if -(1 << 63) <= v < (1 << 63) else None


def parse_float(s):
    t = s.strip(" ")
    if not t:
        return None
    if t in ("inf", "Inf", "+inf", "+Inf", "Infinity", "+Infinity"):
        return math.inf
    if t in ("-inf", "-Inf", "-Infinity"):
        return -math.inf
    if t in ("nan", "NaN", "-nan", "+nan"):
        return NAN
    return pandas_xstrtod(t)


_TRUE = ("True", "TRUE", "true")
_BOOLS = _TRUE + ("False", "FALSE", "false")


def read_csv(text, str_cols=()):
    """pd.read_csv(text, dtype={c: str for c in str_cols}, keep_default_na=False, na_values=[''])"""
    f = Frame()
    rows = csv_rows(text)
    if not rows:
        return f
    f.cols = list(rows[0])
    n = len(f.cols)
    body, miss_of = [], []
    for row in rows[1:]:
        if len(row) == 1 and row[0] == "" and n > 1:
            continue
        cells, miss = [""] * n, [True] * n
        for c in range(min(n, len(row))):
            cells[c] = row[c]
            miss[c] = row[c] == ""
        body.append(cells)
        miss_of.append(miss)
    f.kind = [OBJ] * n
    boolobj = [False] * n
    for c in range(n):
        if f.cols[c] in str_cols:
            continue
        any_missing = ints = floats = bools = True
        any_missing, anyv = False, False
        for r in range(len(body)):
            if miss_of[r][c]:
                any_missing = True
                continue
            anyv = True
            s = body[r][c]
            if ints and parse_int(s) is None:
                ints = False
            if floats and parse_float(s) is None:
                floats = False
            if bools and s not in _BOOLS:
                bools = False
        if not anyv:
            f.kind[c] = FLT
        elif ints:
            f.kind[c] = FLT if any_missing else INT
        elif floats:
            f.kind[c] = FLT
        elif bools and not any_missing:
            f.kind[c] = BOOL
        else:
            f.kind[c] = OBJ
            boolobj[c] = bools
    for r in range(len(body)):
        o = {}
        for c in range(n):
            s = body[r][c]
            k = f.kind[c]
            if miss_of[r][c]:
                o[f.cols[c]] = NAN if k in (OBJ, FLT) else None
            elif k == INT:
                o[f.cols[c]] = parse_int(s)
            elif k == FLT:
                v = parse_float(s)
                o[f.cols[c]] = float(int(v)) if isinstance(v, int) else v
            elif k == BOOL:
                o[f.cols[c]] = s in _TRUE
            else:
                o[f.cols[c]] = (s in _TRUE) if boolobj[c] else s
        f.rows.append(o)
    return f


def _is_int_v(v):
    return isinstance(v, int) and not isinstance(v, bool)


def frame_of(records):
    """pd.DataFrame(records): columns in order of first appearance, pandas' type per column"""
    f = Frame()
    seen = set()
    for r in records:
        for k in r:
            if k not in seen:
                seen.add(k)
                f.cols.append(k)
    for c in f.cols:
        anyv, all_int, all_num, all_bool, any_missing = False, True, True, True, False
        for r in records:
            v = r.get(c)
            if c not in r or missing(v):
                any_missing = True
                if isnum(v):
                    all_int = False
                    anyv = True
                continue
            anyv = True
            if not _is_int_v(v):
                all_int = False
            if not isnum(v):
                all_num = False
            if not isinstance(v, bool):
                all_bool = False
        if not anyv:
            k = OBJ
        elif all_num and all_int and not any_missing:
            k = INT
        elif all_num:
            k = FLT
        elif all_bool and not any_missing:
            k = BOOL
        else:
            k = OBJ
        if records and all(isinstance(r.get(c), float) and math.isnan(r.get(c)) for r in records):
            k = FLT
        f.kind.append(k)
    for r in records:
        o = {}
        for i, c in enumerate(f.cols):
            v = r.get(c)
            if f.kind[i] == FLT:
                o[c] = NAN if missing(v) else float(v)
            else:
                o[c] = v if c in r else NAN
        f.rows.append(o)
    return f


def round_numbers(f, d):
    """DataFrame.round(d) on the float columns"""
    f = f.copy()
    for i, c in enumerate(f.cols):
        if f.kind[i] == FLT:
            for r in f.rows:
                v = r.get(c)
                if isinstance(v, float):
                    r[c] = np_round(v, d)
    return f


_DTYPE = {INT: pcsv.INT, FLT: pcsv.FLOAT, BOOL: pcsv.BOOL}


def to_csv(f):
    """to_csv(index=False, lineterminator='\\n') through pandas_csv"""
    if not f.cols:
        return "\n"
    t = pcsv.Table(rows=len(f.rows))
    for i, c in enumerate(f.cols):
        dt = _DTYPE.get(f.kind[i], pcsv.OBJECT)
        cells = []
        for r in f.rows:
            v = r.get(c)
            if dt == pcsv.FLOAT and isnum(v):
                v = float(v)
            if dt == pcsv.INT and isinstance(v, float) and not math.isnan(v):
                v = int(v)
            cells.append(v)
        t.cols.append(pcsv.Column(c, dt, cells))
    out = pcsv.to_csv(t)
    if len(f.cols) == 1:   # the csv module quotes an empty field when it is the only column
        out = "".join(("\"\"" if line == "" else line) + "\n" for line in out[:-1].split("\n")) if out else out
    return out


def _common(a, b):
    if a == b:
        return a
    if {a, b} == {INT, FLT}:
        return FLT
    return OBJ


def _with_gap(k):
    return FLT if k == INT else OBJ if k == BOOL else k


def concat(a, b):
    """pd.concat([a, b], ignore_index=True, sort=False)"""
    if not a.cols and not a.rows:
        return b.copy()
    f = Frame(list(a.cols))
    for c in b.cols:
        if not a.has(c):
            f.cols.append(c)
    a_rows, b_rows = bool(a.rows), bool(b.rows)
    for c in f.cols:
        ia, ib = a.index(c), b.index(c)
        if ia >= 0 and ib >= 0:
            k = _common(a.kind[ia], b.kind[ib])
        elif ia >= 0:
            k = _with_gap(a.kind[ia]) if b_rows else a.kind[ia]
        else:
            k = _with_gap(b.kind[ib]) if a_rows else b.kind[ib]
        if ia >= 0 and ib >= 0 and not a_rows:
            k = b.kind[ib]
        if ia >= 0 and ib >= 0 and not b_rows:
            k = a.kind[ia]
        f.kind.append(k)
    for src in (a, b):
        for r in src.rows:
            o = {}
            for i, c in enumerate(f.cols):
                v = r[c] if c in r else NAN
                if f.kind[i] == FLT:
                    v = NAN if missing(v) else float(v)
                o[c] = v
            f.rows.append(o)
    return f


def ticker_dir_name(symbol):
    return symbol.replace("^", "IDX_")


def ticker_dir(root, symbol):
    return os.path.join(root, "all_stocks", ticker_dir_name(symbol))


def ticker_file(root, symbol, kind, stamp, ext):
    n = ticker_dir_name(symbol)
    return os.path.join(ticker_dir(root, symbol), n + "_" + kind + "_" + stamp + "." + ext)


def latest_page(root, symbol):
    n = ticker_dir_name(symbol)
    return os.path.join(ticker_dir(root, symbol), n + ".html")


_RUN = re.compile(r"_(\d{8}_\d{6})\.(csv|png|svg|html)$")   # the twin's charts are .svg


def prune_runs(d, keep):
    """the files of the newest `keep` run stamps stay; older runs' files move to <dir>/archive. Returns the files moved"""
    if keep <= 0 or not os.path.isdir(d):
        return 0
    by = {}
    for n in os.listdir(d):
        m = _RUN.search(n)
        if m and os.path.isfile(os.path.join(d, n)):
            by.setdefault(m.group(1), []).append(n)
    if len(by) <= keep:
        return 0
    store = os.path.join(d, "archive")
    os.makedirs(store, exist_ok=True)
    moved = 0
    for stamp in sorted(by)[:len(by) - keep]:
        for n in by[stamp]:
            try:
                os.rename(os.path.join(d, n), os.path.join(store, n))
                moved += 1
            except OSError:
                pass
    return moved


def _has_report(root, t):
    if os.path.exists(latest_page(root, t)):
        return True
    prefix = ticker_dir_name(t) + "_summary_"
    try:
        return any(n.startswith(prefix) for n in os.listdir(ticker_dir(root, t)))
    except OSError:
        return False


def _score_of(r):
    v = jget(r, "Bullish_Score")
    if isnum(v):
        x = float(v)
        return None if math.isnan(x) else x
    if isinstance(v, str):
        x = parse_float(v)
        if x is not None and not math.isnan(x):
            return float(x)
    return None


def _cmp_key(r):
    s = _score_of(r)
    return (0, -s, py_str(jget(r, "Ticker")).encode("utf-8", "surrogateescape")) if s is not None else \
        (1, 0.0, py_str(jget(r, "Ticker")).encode("utf-8", "surrogateescape"))


def merge_summary(root, rows, replace, warn):
    """storage.merge_summary: this run's rows over the old all_stocks_summary.csv (a ticker of this run replaces its old
    row; an old row stays while the ticker still has a report: its page or a summary CSV in its folder), most bullish
    first (blanks last, then Ticker), with a Rank column"""
    now = frame_of(rows)
    sp = os.path.join(root, "all_stocks", "summary_reports", "all_stocks_summary.csv")
    merged = now
    if not replace and os.path.exists(sp):
        text = read_file(sp)
        if text is None:
            warn("could not read " + sp + " (cannot read), starting a new summary")
        else:
            old = read_csv(text, {"Ticker"})
            fresh = {py_str(jget(r, "Ticker")) for r in rows}
            keep = Frame(old.cols, old.kind)
            if old.has("Ticker"):
                for r in old.rows:
                    t = py_str(jget(r, "Ticker"))
                    if t in fresh or not _has_report(root, t):
                        continue
                    keep.rows.append(r)
            if keep.rows:
                merged = concat(keep, now)
    merged = merged.copy()
    bi = merged.index("Bullish_Score")
    if bi >= 0 and merged.kind[bi] == OBJ:
        merged.kind[bi] = FLT
        for r in merged.rows:
            s = _score_of(r)
            r["Bullish_Score"] = s if s is not None else NAN
    # the stable sort: score descending, a score before none, then the ticker (a strict weak order as the engine's)
    merged.rows = _stable_sort(merged.rows)
    ri = merged.index("Rank")
    if ri >= 0:
        del merged.cols[ri]
        del merged.kind[ri]
        for r in merged.rows:
            r.pop("Rank", None)
    merged.cols.insert(0, "Rank")
    merged.kind.insert(0, INT)
    out = []
    for i, r in enumerate(merged.rows):
        o = {"Rank": i + 1}
        for k, v in r.items():
            o[k] = v
        out.append(o)
    merged.rows = out
    return merged


def _stable_sort(rows):
    import functools

    def cmp(a, b):
        sa, sb = _score_of(a), _score_of(b)

        def less(x, y, sx, sy):
            if sx is not None and sy is not None and sx != sy:
                return sx > sy
            if (sx is not None) != (sy is not None):
                return sx is not None
            return py_str(jget(x, "Ticker")).encode("utf-8", "surrogateescape") < \
                py_str(jget(y, "Ticker")).encode("utf-8", "surrogateescape")
        if less(a, b, sa, sb):
            return -1
        if less(b, a, sb, sa):
            return 1
        return 0
    return sorted(rows, key=functools.cmp_to_key(cmp))


def write_file(path, text):
    """atomic write (a dot temp file + rename); False on error"""
    d = os.path.dirname(path)
    try:
        os.makedirs(d, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix="." + os.path.basename(path) + ".", dir=d)
    except OSError:
        return False
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(text.encode("utf-8", "surrogateescape"))
        os.chmod(tmp, 0o644)
        os.rename(tmp, path)
    except OSError:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        return False
    return True


__all__ = ["Frame", "INT", "FLT", "BOOL", "OBJ", "DT", "fixed"]
