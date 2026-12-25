# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""C number helpers the engine's arithmetic needs: JSON number tests as the engine's JSON library makes them (a bool
is not a number), C round (halves away from zero) on doubles, and integer division that truncates toward zero."""
import math


def is_num(v):
    """A JSON number (int or float; true / false are not numbers)."""
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def cround(x):
    """C round(): halves away from zero, as a float."""
    if not math.isfinite(x):
        return x
    a = abs(x)
    f = math.floor(a)
    r = f + 1.0 if a - f >= 0.5 else float(f)
    return math.copysign(r, x)


def cdiv(a, b):
    """C integer division: truncates toward zero."""
    q = abs(a) // abs(b)
    return q if (a >= 0) == (b >= 0) else -q


def cmod(a, b):
    return a - cdiv(a, b) * b


def strtod_all(s):
    """C strtod over the whole string: a float, or None when nothing was read or anything is left over."""
    t = s.lstrip(" \t\n\r\f\v")
    if not t or t != t.rstrip() or "_" in t:
        return None
    try:
        return float(t)
    except ValueError:
        return None


def jvalue(j, key, default):
    """The engine's JSON j.value(key, default): the default when the key is missing (or j is no object), else the
    value converted to the default's type as the JSON library converts it: a string only from a string, a bool only
    from a bool, a number from a number or a bool (an int truncates). Raises TypeError where the library throws."""
    if not isinstance(j, dict) or key not in j:
        return default
    v = j[key]
    if isinstance(default, bool):
        if isinstance(v, bool):
            return v
        raise TypeError("%s: not a boolean" % key)
    if isinstance(default, str):
        if isinstance(v, str):
            return v
        raise TypeError("%s: not a string" % key)
    if isinstance(default, int):
        if isinstance(v, (bool, int)):
            return int(v)
        if isinstance(v, float):
            if not math.isfinite(v):
                raise TypeError("%s: not a finite number" % key)
            return int(v)
        raise TypeError("%s: not a number" % key)
    if isinstance(default, float):
        if isinstance(v, (bool, int, float)):
            return float(v)
        raise TypeError("%s: not a number" % key)
    return v
