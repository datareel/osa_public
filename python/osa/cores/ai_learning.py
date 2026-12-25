# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""What an AI core gets from the learning database (CHANGELOG A472, docs/learning_db.md), the twin of
cpp/src/cores/ai_learning.*: the folder of its tables, to read or to ignore, and a place for the settings it
suggests. A suggestion is written down and never applied."""
import os

from osa.calendar import market as cal
from osa.core.json_io import append_jsonl, dumps, read_jsonl


def _text(o, k):
    v = o.get(k) if isinstance(o, dict) else None
    return v if isinstance(v, str) else ""


def cut_text(s, n):
    """Text cut to at most n UTF-8 bytes, never inside a character."""
    b = s.encode("utf-8", "surrogateescape")
    if len(b) <= n:
        return s
    while n > 0 and (b[n] & 0xC0) == 0x80:
        n -= 1
    return b[:n].decode("utf-8", "surrogateescape")


def learning_tables_dir(prod_data):
    """$OSA_PUBLIC_DATA/learning when the learning job has written its tables there, "" before."""
    d = os.path.join(prod_data, "learning")
    return d if prod_data and os.path.isfile(os.path.join(d, "brief.md")) else ""


def learning_context(prod_data):
    """The context's "learning": {"folder", "start_with", "files", "written"}; None before the first tables."""
    d = learning_tables_dir(prod_data)
    if not d:
        return None
    try:
        files = sorted(n for n in os.listdir(d) if n.endswith(".csv") and len(n) > 4)
    except OSError:
        files = []
    try:
        written = cal.et_iso(int(os.stat(os.path.join(d, "brief.md")).st_mtime))
    except OSError:
        written = None
    return {"folder": d, "start_with": "brief.md", "files": files, "written": written}


def clean_suggestions(lst):
    """(suggestions, left_out): a decision's "suggest": [{"setting", "value", "why"}]; one without a setting is left
    out alone; at most 20."""
    out, left = [], 0
    if isinstance(lst, list):
        for x in lst:
            setting = _text(x, "setting")
            if not setting or len(out) >= 20:
                left += 1
                continue
            value = x.get("value")
            out.append({"setting": cut_text(setting, 100),
                        "value": value if len(dumps(value).encode("utf-8")) <= 500 else "too long to keep",
                        "why": cut_text(_text(x, "why"), 1000)})
    return out, left


def suggestions_path(prod_data, core):
    return os.path.join(prod_data, "cores", core, "suggestions.jsonl")


def write_suggestions(prod_data, core, t, lst):
    """One line per suggestion. A day built again after a restart writes nothing twice: t not later than the last
    line's. (ok, why)."""
    f = suggestions_path(prod_data, core)
    time = cal.et_iso(t)
    if os.path.exists(f):
        for r in read_jsonl(f)[0]:
            if _text(r, "time") >= time:
                return True, ""
    for x in clean_suggestions(lst)[0]:
        x = dict(x, schema="suggestion/1", core=core, time=time)
        ok, why = append_jsonl(f, x)
        if not ok:
            return False, why
    return True, ""
