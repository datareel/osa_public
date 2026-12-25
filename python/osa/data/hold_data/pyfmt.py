# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The Python forms the TAM / FAM contract files are written in (the website, OTT and the hold trader read them):
json.dumps (key order kept, ensure_ascii, floats as repr, NaN as Python writes it, indent 1 or compact), json.loads
with NaN / Infinity, Python's number formats, html.escape, the csv module's reader and the pandas read_csv float
parser. One place for these in the hold data service."""
import json
import math
import re


def py_repr(v):
    return repr(float(v))


def py_dumps(v, indent=None):
    """json.dumps(v) or json.dumps(v, indent=N)."""
    return json.dumps(v, indent=indent)


def py_loads(text):
    """json.loads: NaN, Infinity and -Infinity are read as floats. Raises ValueError on bad JSON."""
    return json.loads(text)


def py_str(v):
    """str(v) as Python prints it (None, True, repr of floats, the text of a string, json.dumps of the rest)."""
    if v is None:
        return "None"
    if isinstance(v, bool):
        return "True" if v else "False"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        return py_repr(v)
    if isinstance(v, str):
        return v
    return py_dumps(v)


def jget(o, k):
    """A key's value, or None."""
    if not isinstance(o, dict):
        return None
    return o.get(k)


def truthy(v):
    return bool(v)


def sv(o, k):
    """A string field, or ""."""
    v = jget(o, k)
    return v if isinstance(v, str) else ""


_NUM = re.compile(r"^[+-]?(\d+\.?\d*([eE][+-]?\d+)?|\.\d+([eE][+-]?\d+)?|inf(inity)?|nan)$", re.I)


def num(v):
    """float(v) when it is a finite number (or a number in text), else None."""
    if isinstance(v, bool):
        x = 1.0 if v else 0.0
    elif isinstance(v, (int, float)):
        x = float(v)
    elif isinstance(v, str):
        t = v.strip(" \t\n")
        if not t or not _NUM.match(t):
            return None
        x = float(t)
    else:
        return None
    return x if math.isfinite(x) else None


def clean_for_json(v):
    """NaN and infinities -> None, everywhere."""
    if isinstance(v, dict):
        return {k: clean_for_json(x) for k, x in v.items()}
    if isinstance(v, list):
        return [clean_for_json(x) for x in v]
    if isinstance(v, float) and not math.isfinite(v):
        return None
    return v


def fixed(v, dec):
    """f"{v:.{dec}f}" """
    return "%.*f" % (dec, v)


def commas(f):
    """"-1234.50" -> "-1,234.50" """
    start = 1 if f[:1] in ("-", "+") else 0
    dot = f.find(".")
    if dot < 0:
        dot = len(f)
    ip = f[start:dot]
    o = ""
    k = 0
    for i in range(len(ip) - 1, -1, -1):
        o = ip[i] + o
        k += 1
        if k % 3 == 0 and i > 0:
            o = "," + o
    return f[:start] + o + f[dot:]


def pctf(v, dec, sign=False):
    """f"{v:.{dec}%}" / f"{v:+.{dec}%}" """
    return ("%+.*f%%" if sign else "%.*f%%") % (dec, v * 100.0)


def gfmt(v, prec=6):
    return "%.*g" % (prec, v)


def esc(s):
    """html.escape(quote=True)"""
    return (s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")
            .replace("'", "&#x27;"))


def csv_rows(text):
    """The csv module's reader ("" quoting)."""
    out, row, f = [], [], []
    q = any_ = False
    i, n = 0, len(text)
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
        if c == '"':
            q = any_ = True
        elif c == ",":
            row.append("".join(f))
            f = []
            any_ = True
        elif c in "\n\r":
            if c == "\r" and i + 1 < n and text[i + 1] == "\n":
                i += 1
            if any_ or f or row:
                row.append("".join(f))
                out.append(row)
            row, f, any_ = [], [], False
        else:
            f.append(c)
            any_ = True
        i += 1
    if any_ or f or row:
        row.append("".join(f))
        out.append(row)
    return out


_E = [float("1e%d" % i) for i in range(309)]


def pandas_xstrtod(s):
    """pandas read_csv's float parser (17 digits, one scale); None when the text is not a plain number."""
    p, n = 0, len(s)
    while p < n and s[p] in " \t":
        p += 1
    neg = False
    if p < n and s[p] == "-":
        neg = True
        p += 1
    elif p < n and s[p] == "+":
        p += 1
    number = 0.0
    exponent = num_digits = num_decimals = 0
    max_digits = 17
    while p < n and "0" <= s[p] <= "9":
        if num_digits < max_digits:
            number = number * 10.0 + (ord(s[p]) - 48)
            num_digits += 1
        else:
            exponent += 1
        p += 1
    if p < n and s[p] == ".":
        p += 1
        while num_digits < max_digits and p < n and "0" <= s[p] <= "9":
            number = number * 10.0 + (ord(s[p]) - 48)
            p += 1
            num_digits += 1
            num_decimals += 1
        if num_digits >= max_digits:
            while p < n and "0" <= s[p] <= "9":
                p += 1
        exponent -= num_decimals
    if num_digits == 0:
        return None
    if neg:
        number = -number
    if p < n and s[p] in "eE":
        en = False
        p += 1
        if p < n and s[p] == "-":
            en = True
            p += 1
        elif p < n and s[p] == "+":
            p += 1
        nd = v = 0
        while nd < max_digits and p < n and "0" <= s[p] <= "9":
            v = v * 10 + (ord(s[p]) - 48)
            nd += 1
            p += 1
        exponent += -v if en else v
        if nd == 0:
            p -= 1
    if exponent > 308:
        return None
    if exponent > 0:
        number *= _E[exponent]
    elif exponent < -308:
        if exponent < -616:
            number = 0.0
        else:
            number /= _E[-308 - exponent]
            number /= _E[308]
    else:
        number /= _E[-exponent]
    while p < n and s[p] in " \t":
        p += 1
    if p < n:
        return None
    return number


def read_file(path):
    """The file's text (utf-8, bytes kept), or None."""
    try:
        with open(path, "rb") as f:
            return f.read().decode("utf-8", "surrogateescape")
    except OSError:
        return None
