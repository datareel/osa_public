# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""Numbers as the stock engine's Python read them from tables: pandas' CSV float parser, Python's float(text) and the
table's number text ("1,234", "$5", "12%", "1.5M"). NaN when not a number."""
import math

NAN = float("nan")
_E = [1.0] + [float("1e%d" % i) for i in range(1, 309)]
_WS = " \t\n\v\f\r"
# pandas read_csv's default missing values
DEFAULT_NA = {"", "#N/A", "#N/A N/A", "#NA", "-1.#IND", "-1.#QNAN", "-NaN", "-nan", "1.#IND", "1.#QNAN", "<NA>", "N/A",
              "NA", "NULL", "NaN", "None", "n/a", "nan", "null"}


def default_na(s):
    return s in DEFAULT_NA


def keep_na(s):
    return s == ""


def trim(s):
    return s.strip(_WS)


def pandas_xstrtod(text):
    """pandas' CSV float parser (17 digits summed in a double, one multiply or divide by a power of ten)."""
    s, p = text, 0
    n = len(s)
    while p < n and s[p] in " \t":
        p += 1
    neg = False
    if p < n and s[p] == "-":
        neg, p = True, p + 1
    elif p < n and s[p] == "+":
        p += 1
    number, exponent, digits, decimals = 0.0, 0, 0, 0
    while p < n and "0" <= s[p] <= "9":
        if digits < 17:
            number = number * 10.0 + (ord(s[p]) - 48)
            digits += 1
        else:
            exponent += 1
        p += 1
    if p < n and s[p] == ".":
        p += 1
        while digits < 17 and p < n and "0" <= s[p] <= "9":
            number = number * 10.0 + (ord(s[p]) - 48)
            p, digits, decimals = p + 1, digits + 1, decimals + 1
        if digits >= 17:
            while p < n and "0" <= s[p] <= "9":
                p += 1
        exponent -= decimals
    if digits == 0:
        return NAN
    if neg:
        number = -number
    if p < n and s[p] in "eE":
        p += 1
        en = False
        if p < n and s[p] == "-":
            en, p = True, p + 1
        elif p < n and s[p] == "+":
            p += 1
        if not (p < n and "0" <= s[p] <= "9"):
            return NAN
        v = 0
        while p < n and "0" <= s[p] <= "9":
            v = v * 10 + (ord(s[p]) - 48)
            p += 1
        exponent += -v if en else v
    while p < n and s[p] in " \t":
        p += 1
    if p < n:
        return NAN
    if exponent > 308:
        return -math.inf if neg else math.inf
    if exponent > 0:
        number *= _E[exponent]
    elif exponent < -308:
        if exponent < -616:
            number = 0.0
        else:
            number /= _E[-308 - exponent]
            number /= _E[308]
    elif exponent < 0:
        number /= _E[-exponent]
    return number


def _strtod_all(s):
    """C strtod over the whole text (None when it stops early)"""
    t = s.lstrip(_WS)
    if not t:
        return None
    try:
        low = t.lower()
        b = low[1:] if low[0] in "+-" else low
        if b in ("inf", "infinity", "nan"):
            return float(t)
        if any(c not in "0123456789.eE+-" for c in b) or "_" in t:
            return None
        return float(t)
    except ValueError:
        return None


def py_float(text):
    """Python float(text); None when it raises."""
    s = trim(text)
    if not s:
        return None
    low = s.lower()
    b = low[1:] if low[0] in "+-" else low
    if b == "nan":
        return NAN
    if b in ("inf", "infinity"):
        return -math.inf if low[0] == "-" else math.inf
    if any(not (c.isdigit() and c.isascii() or c in ".e+-") for c in b):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def parse_number(text):
    """The table's number text: "1,234", "$5", "12%" (a fraction), "1.5M"."""
    o = "".join(c for c in trim(text) if c not in ",$")
    if o in ("", "-", "--", "N/A", "NA", "nan", "NaN", "None"):
        return NAN
    scale = 1.0
    if o[-1] == "%":
        o, scale = o[:-1], 0.01
    elif o[-1] in "KMBT":
        scale = {"K": 1e3, "M": 1e6, "B": 1e9, "T": 1e12}[o[-1]]
        o = o[:-1]
    v = _strtod_all(o) if o else None
    return NAN if v is None else v * scale
