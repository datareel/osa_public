# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""sip_plan_settings: the SIP plan's file layout setting (docs/sip_plan.md "One entry: legacy_columns").

<data>/etc/sip_plan.json when it is there, else the repo's etc/sip_plan.json, else the defaults
{"schema": "sip_plan/1", "legacy_columns": true}.
legacy_columns true: the plan files carry the scale-in columns (Add_Price, Entry_Style, Entry_Style_Note) and texts
byte for byte (the parity tests need it). false: one entry per position: those three columns are not written, the
"Add zone" entry state is a "Buy window", and the exit rules no longer mention an add or a blended cost. Unknown keys,
a wrong schema or a wrong kind refuse the file (the run stops with the reason).
"""
import os
from dataclasses import dataclass

from osa.core import json_io

SCALE_IN_COLUMNS = ("Add_Price", "Entry_Style", "Entry_Style_Note")


@dataclass
class SipPlanSettings:
    legacy_columns: bool = True
    path: str = ""   # the file read ("" = none: the defaults)


def parse_sip_plan_settings(obj):
    """(SipPlanSettings, "") or (None, why)."""
    s = SipPlanSettings()
    if not isinstance(obj, dict):
        return None, "not a JSON object"
    for k in sorted(obj):
        v = obj[k]
        if k == "schema":
            if v != "sip_plan/1" or not isinstance(v, str):
                return None, 'schema must be "sip_plan/1"'
        elif k == "legacy_columns":
            if not isinstance(v, bool):
                return None, "legacy_columns must be true or false"
            s.legacy_columns = v
        elif k in ("comment", "note"):
            if not isinstance(v, str):
                return None, k + " must be text"
        else:
            return None, "unknown key " + k
    if "schema" not in obj:
        return None, 'schema must be "sip_plan/1"'
    return s, ""


def load_sip_plan_settings(prod_data, repo):
    """(SipPlanSettings, "") or (None, why). prod_data may be "" (then only the repo's file); repo may be "" (then only
    the data root's)."""
    tries = []
    if prod_data:
        tries.append(prod_data + "/etc/sip_plan.json")
    if repo:
        tries.append(repo + "/etc/sip_plan.json")
    for p in tries:
        if not os.path.exists(p):
            continue
        j, e = json_io.read_json(p)
        if j is None:
            return None, p + ": " + (e or "not JSON")
        s, e = parse_sip_plan_settings(j)
        if s is None:
            return None, p + ": " + e
        s.path = p
        return s, ""
    return SipPlanSettings(), ""


def scale_in_columns():
    return list(SCALE_IN_COLUMNS)


def without_scale_in(cols):
    """cols without the scale-in columns (order kept)."""
    return [c for c in cols if c not in SCALE_IN_COLUMNS]
