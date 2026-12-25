# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""asset_names: the trader's ETF guard name cache (var/osa_sip_run_cpp/asset_names.json, {TICKER: name}). The trader
reads it to tell an ETF from a stock by its name ("no name for the ETF check" when a ticker is missing).

The names come from a broker's assets list (every active US equity and ETF), read from a saved answer: an answer
with fewer than asset_names_min names never counts. With no answer, the SIP gainers scan's asset day cache
(var/osa_sip/cache/alpaca_assets.json, read from the shared data) is merged over the last file; with nothing at all
the file is left as it is.
"""
import json
import re

from osa.core import json_io
from osa.data.lists.common import ascii_only, ascii_upper, py_dumps, py_float

_SYM = re.compile(r"[A-Z][A-Z0-9.\-/]{0,9}\Z")


def str_or_empty(v):
    """str(x or ''): a falsy value is ""; a number as Python writes it; a list or an object is not a name."""
    if v is None:
        return ""
    if isinstance(v, bool):
        return "True" if v else ""
    if isinstance(v, int):
        return str(v) if v else ""
    if isinstance(v, float):
        return "" if v == 0.0 else py_float(v)
    if isinstance(v, str):
        return v
    return ""


def names_from_assets(doc, force_active):
    """The names of an assets answer (a JSON array of {symbol, name, status}): symbol stripped and upper-cased, name
    stripped; kept when the name is not empty, the symbol is [A-Z][A-Z0-9.-/]{0,9} and the asset is active (no
    status = active; force_active: the day cache, which keeps no status). A later duplicate wins."""
    out = {}
    if not isinstance(doc, list):
        return out
    for a in doc:
        if not isinstance(a, dict):
            continue
        sym = str_or_empty(a.get("symbol"))
        if not ascii_only(sym):
            continue
        sym = ascii_upper(sym.strip())
        name = str_or_empty(a.get("name")).strip()
        active = force_active or "status" not in a or a["status"] == "active"
        if name and _SYM.match(sym) and active:
            out[sym] = name
    return dict(sorted(out.items()))


def read_names_file(path):
    """A names file; {} when missing or bad."""
    out = {}
    text = json_io.read_text(path)
    if text is None:
        return out
    try:
        doc = json.loads(text)
    except ValueError:
        return out
    if not isinstance(doc, dict):
        return out
    for k in sorted(doc):
        v = doc[k]
        if not ascii_only(k) or k.startswith("_") or not isinstance(v, str):
            continue
        if not v.strip():
            continue
        out[ascii_upper(k.strip())] = v
    return dict(sorted(out.items()))


def names_file_text(names):
    """json.dumps(names, indent=0, sort_keys=True) + "\\n"."""
    return py_dumps(dict(names), 0) + "\n"
