# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
A TAM / FAM core's live parameters (the osa_prod twin: cpp/osa_hold/hold_params.h): the model's settings and rule
numbers in $OSA_DATA/var/osa_hold/<model>/<core>/params.json ({"params": {name: number}} or the names at the top
level), read at the start of every run, so a change applies from the next run with nothing restarted.

A name left out keeps its built-in value. An unknown name or a value that is not a finite number refuses the whole
file (logged): the run goes on with the built-in values. Names starting with '_' (_comment, _changed ...) are
skipped. OSA_HOLD_PARAMS names another file (tests). The example files are params_tam.example.json and
params_fam.example.json next to this module; the built-in values are TAM_PARAM_DEFAULTS (osa_tam/swing.py) and
FAM_PARAM_DEFAULTS (osa_fam/longhold.py), the same names and numbers as osa_prod.

The settings fields among the names (pool, min_price, top, min_score, keep_runs ...) go into the model's
settings dataclass first; the command line's options go over them (osa_hold/cli.py).

NOTICE: Rules based estimate from public market data. It is not financial advice.
"""

from __future__ import annotations

import dataclasses
import json
import math
import os
from pathlib import Path


def llround(x: float) -> int:
    """C's llround: the nearest integer, halves away from zero (Python's round() rounds halves to even)."""
    return int(math.floor(x + 0.5)) if x >= 0 else -int(math.floor(-x + 0.5))


def _is_number(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


class Params:
    def __init__(self, defaults: dict):
        self.values = dict(defaults)    # name -> number (the built-in values, then the file's)
        self.file = ''                  # the file read ('' none)
        self.error = ''                 # why it was refused ('' ok)
        self.from_file = False

    def get(self, name: str) -> float:
        v = self.values.get(name)
        if not _is_number(v):
            raise KeyError(f"no parameter {name}")
        return float(v)

    def geti(self, name: str) -> int:
        return llround(self.get(name))

    __call__ = get

    @staticmethod
    def default_path(root, model: str, core: str = 'main') -> Path:
        env = os.environ.get('OSA_HOLD_PARAMS')
        if env:
            return Path(env)
        return Path(root) / 'var' / 'osa_hold' / model / core / 'params.json'

    @classmethod
    def load(cls, defaults: dict, path) -> 'Params':
        """The built-in values, then the file's (a bad file: the built-in values, error set)."""
        p = cls(defaults)
        if not path:
            return p
        p.file = str(path)
        try:
            text = Path(path).read_text(encoding='utf-8')
        except OSError:
            p.file = ''
            return p
        try:
            doc = json.loads(text)
        except ValueError as error:
            p.error = f"unreadable: {error}"
            return p
        if isinstance(doc, dict) and isinstance(doc.get('params'), dict):
            doc = doc['params']
        if not isinstance(doc, dict):
            p.error = 'not a JSON object'
            return p
        merged = dict(defaults)
        for k, v in doc.items():
            if k.startswith('_'):
                continue
            if k not in defaults:
                p.error = f"unknown parameter {k}"
                return p
            if not _is_number(v) or not math.isfinite(float(v)):
                p.error = f"parameter {k} is not a number"
                return p
            merged[k] = v
        p.values = merged
        p.from_file = True
        return p

    def describe(self) -> str:
        """What the run log says."""
        if self.error:
            return f"params {self.file} REFUSED ({self.error}): the built-in values"
        if not self.from_file:
            return 'params: the built-in values (no params file)'
        return f"params: {self.file}"

    def settings_over(self, settings):
        """The settings dataclass with every field that is also a parameter set from these values (an int field
        gets llround of the number, as osa_prod's geti)."""
        changes = {}
        for f in dataclasses.fields(settings):
            if f.name in self.values:
                cur = getattr(settings, f.name)
                changes[f.name] = self.geti(f.name) if isinstance(cur, int) and not isinstance(cur, bool) \
                    else self.get(f.name)
        return dataclasses.replace(settings, **changes)
