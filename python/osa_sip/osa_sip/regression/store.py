# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The corrections files: where they live, how they are written (whole, atomically, with a history copy)
and read back (refused when stale or malformed), and the small statistics helpers both models share.

    $OSA_DATA/var/osa_regression/<model>/corrections.json     what SIP / the SIP trader apply
    $OSA_DATA/var/osa_regression/<model>/history/<stamp>.json  every earlier fit (HISTORY_KEEP kept)
    $OSA_DATA/etc/osa_regression/config.json                   placement and peer settings (manager.py; was var/)
    $OSA_DATA/db/regression/<model>/{human,frozen}.json        the owner's overrides (human.py; were var/)
"""

from __future__ import annotations

import datetime
import json
import logging
import math
import os
import socket
from pathlib import Path

log = logging.getLogger('osa_sip.regression')

SCHEMA = 1
MAX_AGE_HOURS = 36.0        # an older file is ignored: SIP and the trader run uncorrected
HISTORY_KEEP = 200
PHASES = ('pre', 'regular', 'post')


def default_data_dir() -> Path:
    return Path(os.environ.get('OSA_DATA') or os.path.expanduser('~/osa_data'))


def root(data_dir=None) -> Path:
    return Path(data_dir or default_data_dir()) / 'var' / 'osa_regression'


def model_dir(model: str, data_dir=None) -> Path:
    return root(data_dir) / model


def override_file(model: str, name: str, data_dir=None) -> Path:
    """The owner's override files (human.json, frozen.json): $OSA_DATA/db/regression/<model>/<name> (install
    2026-11-02n: permanent owner input, backed up and mirrored; var/ is node-only), else the old
    var/osa_regression/<model>/<name> until the migration copied it, else the db/ path (a new override)."""
    new = Path(data_dir or default_data_dir()) / 'db' / 'regression' / model / name
    old = model_dir(model, data_dir) / name
    if new.exists() or not old.exists():
        return new
    return old


def corrections_file(model: str, data_dir=None) -> Path:
    return model_dir(model, data_dir) / 'corrections.json'


def host() -> str:
    return socket.gethostname().split('.')[0]


def write(model: str, doc: dict, data_dir=None) -> Path:
    """Write a fit's corrections (and a history copy) whole: readers never see half a file."""
    doc = {'schema': SCHEMA, 'model': model, 'host': host(), **doc}
    folder = model_dir(model, data_dir)
    (folder / 'history').mkdir(parents=True, exist_ok=True)
    text = json.dumps(doc, indent=1, sort_keys=True, default=str)
    path = folder / 'corrections.json'
    tmp = folder / f".corrections.{os.getpid()}.tmp"
    tmp.write_text(text, encoding='utf-8')
    os.replace(tmp, path)
    stamp = str(doc.get('generated', '')).replace(':', '').replace('-', '').replace('T', '_')[:15] or 'fit'
    # the history copy whole too (temp + rename): a SIP run reads the newest history copy first (PROD write_whole)
    hist = folder / 'history' / f"{stamp}.json"
    htmp = folder / 'history' / f".{stamp}.{os.getpid()}.tmp"
    htmp.write_text(text, encoding='utf-8')
    os.replace(htmp, hist)
    old = sorted((folder / 'history').glob('*.json'))
    for p in old[:-HISTORY_KEEP]:
        try:
            p.unlink()
        except OSError:
            pass
    return path


def read(model: str, data_dir=None, now: datetime.datetime | None = None,
         max_age_hours: float = MAX_AGE_HOURS) -> tuple[dict, str]:
    """(corrections, '') or ({}, why not): missing, unreadable, another schema, or older than max_age_hours."""
    return read_path(corrections_file(model, data_dir), model, now, max_age_hours)


def read_path(path: Path, model: str, now: datetime.datetime | None = None,
              max_age_hours: float = MAX_AGE_HOURS) -> tuple[dict, str]:
    """store.read of any corrections file (the current fit, or a frozen copy of one)."""
    try:
        doc = json.loads(path.read_text(encoding='utf-8'))
    except FileNotFoundError:
        return {}, 'no corrections file yet'
    except (OSError, ValueError) as error:
        return {}, f"unreadable corrections file: {error}"
    if not isinstance(doc, dict) or doc.get('schema') != SCHEMA or doc.get('model') != model:
        return {}, 'corrections file of another schema or model'
    try:
        made = aware(datetime.datetime.fromisoformat(str(doc.get('generated'))))
    except ValueError:
        return {}, 'corrections file without a time'
    now = aware(now or datetime.datetime.now())
    age = (now - made).total_seconds() / 3600
    if age > max_age_hours:
        return {}, f"corrections are {age:.0f} h old (over {max_age_hours:.0f} h): not used"
    if age < -1:
        return {}, 'corrections file from the future (clock?)'
    return doc, ''


def aware(t: datetime.datetime) -> datetime.datetime:
    """A time with its UTC offset (a naive time is this machine's local time): the nodes run in
    different time zones (the workstation US Eastern, AWS UTC), so file times always carry theirs."""
    return t if t.tzinfo else t.astimezone()


def stamp_now(now: datetime.datetime | None = None) -> str:
    return aware(now or datetime.datetime.now()).isoformat(timespec='seconds')


# ---- statistics ----

def shrink(n: int, k: float) -> float:
    """How much of a measured error to trust with n results: n / (n + k), 0 with none."""
    return n / (n + k) if n > 0 else 0.0


def clamp(x: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, x))


def num(value):
    try:
        f = float(value)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(f) or math.isinf(f) else f


def mean(values) -> float | None:
    values = [v for v in values if v is not None]
    return sum(values) / len(values) if values else None


def ridge(rows: list[list[float]], y: list[float], lam: float) -> list[float]:
    """Ridge regression coefficients (no intercept: center y and standardize the columns first), solved
    with Gaussian elimination: a handful of columns, so no numpy needed."""
    k = len(rows[0]) if rows else 0
    if not k:
        return []
    a = [[sum(r[i] * r[j] for r in rows) + (lam if i == j else 0.0) for j in range(k)] for i in range(k)]
    b = [sum(r[i] * t for r, t in zip(rows, y)) for i in range(k)]
    for c in range(k):                                  # elimination with partial pivoting
        p = max(range(c, k), key=lambda i: abs(a[i][c]))
        if abs(a[p][c]) < 1e-12:
            return [0.0] * k
        a[c], a[p], b[c], b[p] = a[p], a[c], b[p], b[c]
        for i in range(c + 1, k):
            f = a[i][c] / a[c][c]
            for j in range(c, k):
                a[i][j] -= f * a[c][j]
            b[i] -= f * b[c]
    x = [0.0] * k
    for i in range(k - 1, -1, -1):
        x[i] = (b[i] - sum(a[i][j] * x[j] for j in range(i + 1, k))) / a[i][i]
    return x


def finding(severity: str, area: str, text: str, **numbers) -> dict:
    """One line of the 'what to do better' report: severity high / medium / low / info."""
    return {'severity': severity, 'area': area, 'text': text, **numbers}
