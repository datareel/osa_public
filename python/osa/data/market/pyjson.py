# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The text form of the market contract files. The engine writes them the way Python's json.dumps does (", " and ": "
separators, ensure_ascii, float repr: the shortest text that reads back to the same double, "13.0" for a whole float),
keeping the key order it built. Other projects and the site read these files, so the twin writes the same bytes. Here
that is Python's own json module: a dict keeps its insertion order, an int stays an int, a float is written by repr.
The provider's numbers are kept as given from the answer to the file (no rounding to Px)."""
import json
import math


def py_repr(x):
    """repr(float): "nan", "inf", "-0.0", "13.0", "1e-05", "1e+16"."""
    return repr(float(x))


def py_str(s):
    """A JSON string literal as json.dumps writes it (ensure_ascii; a broken UTF-8 byte reads as U+FFFD)."""
    if isinstance(s, bytes):
        s = s.decode("utf-8", "replace")
    return json.dumps(s)


def py_dumps(v, indent=None):
    """json.dumps(v) (indent None) or json.dumps(v, indent=n): ensure_ascii, NaN / Infinity for non-finite floats."""
    return json.dumps(v, indent=indent)


def loads(text):
    """A provider answer or a contract file as Python values (int stays int, float stays float); None when not JSON."""
    try:
        if isinstance(text, bytes):
            text = text.decode("utf-8", "replace")
        return json.loads(text)
    except (ValueError, TypeError, RecursionError):
        return None


def is_number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def num(r, k, dflt=0.0):
    """r[k] as a float when it is a number, else dflt."""
    v = r.get(k) if isinstance(r, dict) else None
    return float(v) if is_number(v) else dflt


def finite(x):
    return isinstance(x, float) and math.isfinite(x) or (isinstance(x, int) and not isinstance(x, bool))


def compact(v):
    """nlohmann's dump(): no spaces, UTF-8 as is."""
    return json.dumps(v, separators=(",", ":"), ensure_ascii=False)
