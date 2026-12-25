# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""output_root: where the data services write the files others read (docs/osa_outputs.md).

Every service writes the staging root <data>/staging/osa_data and refuses the shared data root it reads. The engine's
takeover writes <data>/etc/output_root.json {"schema": "output_root/1", "root": "/abs/path"}, and from then on the
services write that root. The twin reads the same file, with one more rule: a handed-over root must be inside the
twin's own data folder, so the twin never writes the shared data.
"""
import os
from dataclasses import dataclass

from osa.core import json_io

KEYS = ("schema", "root", "since", "note")


@dataclass
class OutputRoot:
    root: str = ""            # where the services write (the staging root unless handed over)
    handed_over: bool = False  # etc/output_root.json names a root
    error: str = ""           # why a file that is there was not taken (then: staging)


def staging_output_root(prod_data):
    return prod_data + "/staging/osa_data"


def read_output_root(prod_data):
    o = OutputRoot(root=staging_output_root(prod_data))
    p = prod_data + "/etc/output_root.json"
    if not prod_data or not os.path.exists(p):
        return o
    j, why = json_io.read_json(p)
    if j is None or not isinstance(j, dict):
        o.error = "etc/output_root.json: " + (why or "not a JSON object") + " (writing staging)"
        return o
    for k in sorted(j):
        if k not in KEYS:
            o.error = "etc/output_root.json: unknown key " + k + " (writing staging)"
            return o
    root = j.get("root", "")
    if j.get("schema", "") != "output_root/1" or not isinstance(root, str) or not root or root[0] != "/":
        o.error = "etc/output_root.json: needs schema output_root/1 and an absolute root (writing staging)"
        return o
    if not os.path.isdir(root):
        o.error = "etc/output_root.json: " + root + " is not a folder (writing staging)"
        return o
    if not json_io.inside(root, prod_data):
        o.error = "etc/output_root.json: " + root + " is outside the twin's data folder (writing staging)"
        return o
    o.root = root
    o.handed_over = True
    return o


def output_allowed(prod_data, target, protected_root):
    """True when target may be written: it is not inside protected_root (the shared data), or a root was handed over
    and target is inside it."""
    if not json_io.inside(target, protected_root):
        return True
    o = read_output_root(prod_data)
    return o.handed_over and json_io.inside(target, o.root)
