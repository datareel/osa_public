# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The published macro events: $OSA_DATA/proc/macro/events.json, the contract the TAM / FAM hold side reads.

    {"schema_version": 1, "generated": "...", "calendar": "<path>", "events": [
      {"id": "2026-11-10/CPI", "date": "2026-11-10", "event": "CPI", "kind": "cpi", "time_et": "08:30",
       "consensus": {...} | null, "prior": {...} | null, "actual": {...} | null,
       "surprise": -2..2 | null, "label": "hot inflation" | "", "status": "upcoming" | "released",
       "source": "...", "confirmed": true,
       "reaction": {"SPY": {"1": %, "5": %, "15": %}, "QQQ": ..., "TLT": ..., "UUP": ...} | null,
       "reaction_surprise": -2..2 | null, "reaction_confidence": 0..1,
       "surprise_basis": "consensus" | "reaction" | "manual" | null}]}

surprise is the reading's step (+ = hot / hawkish): the data step when consensus and actual are recorded, else the
reaction, else a manual step (surprise_basis says which). build() makes it from the calendar and the readings (the
durable copy: db/macro/readings.json); write() replaces the file atomically (temp file in the same folder, fsync,
rename), so a reader never sees half a file; a stray temp file (.events.json.*.tmp) is never read.

Reader (osa_hold imports these): load(), on_day(day), upcoming(n_days, day=None), latest(kind).
"""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

from . import calendar_db as cdb

SCHEMA_VERSION = 1
NAME = 'events.json'


def events_path(root=None) -> Path:
    return Path(root or cdb.data_root()) / 'proc' / 'macro' / NAME


def _record(e: 'cdb.Event', readings: dict, now: dt.datetime) -> dict:
    rec = readings.get(e.id) or {}
    r = cdb.reading(e.date, e.event, readings=readings)
    react = rec.get('reaction') or {}
    released = now >= e.at
    return {'id': e.id, 'date': e.date.isoformat(), 'event': e.event, 'kind': e.kind, 'time_et': e.time,
            'group': e.group, 'enabled': e.enabled,
            'consensus': rec.get('consensus'), 'prior': rec.get('prior'),
            'actual': rec.get('actual') if released else None,
            'surprise': r.step if released else None,
            'label': cdb.scale.label_of(e.kind, r.step, long=True) if released and r.step is not None else '',
            'status': 'released' if released else 'upcoming',
            'source': rec.get('source') or e.source, 'confirmed': e.confirmed,
            'reaction': react.get('moves') or None,
            'reaction_surprise': react.get('step'), 'reaction_confidence': react.get('confidence') or 0.0,
            'surprise_basis': (r.basis if r.step is not None else None) if released else None}


def build(now: dt.datetime | None = None, cal: dict | None = None, readings: dict | None = None,
          since_days: int = 400) -> dict:
    now = now or dt.datetime.now()
    cal = cdb.load_calendar() if cal is None else cal
    readings = cdb.load_readings() if readings is None else readings
    d0 = now.date() - dt.timedelta(days=since_days)
    evs = [e for e in cdb.all_events(cal) if e.date >= d0]
    return {'schema_version': SCHEMA_VERSION, 'generated': now.isoformat(timespec='seconds'),
            'events': [_record(e, readings, now) for e in evs]}


def write(doc: dict | None = None, path=None, now: dt.datetime | None = None) -> Path:
    return cdb.atomic_write_json(Path(path) if path else events_path(), doc or build(now))


# ---- the reader ----

def load(path=None) -> dict | None:
    """The events document, or None when the file is missing, unreadable or of another schema_version."""
    p = Path(path) if path else events_path()
    try:
        doc = json.loads(p.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    if not isinstance(doc, dict) or doc.get('schema_version') != SCHEMA_VERSION or \
            not isinstance(doc.get('events'), list):
        return None
    return doc


def _events(doc):
    doc = load() if doc is None else doc
    return [e for e in (doc or {}).get('events') or [] if isinstance(e, dict)]


def on_day(day, doc: dict | None = None) -> list[dict]:
    d = (day if isinstance(day, dt.date) else dt.date.fromisoformat(str(day)[:10])).isoformat()
    return [e for e in _events(doc) if e.get('date') == d]


def upcoming(n_days: int, day=None, doc: dict | None = None, enabled_only: bool = True) -> list[dict]:
    """Events from day (today) through day + n_days that are not released yet (or are on day itself)."""
    d0 = day if isinstance(day, dt.date) else (dt.date.fromisoformat(str(day)[:10]) if day else dt.date.today())
    d1 = d0 + dt.timedelta(days=int(n_days))
    return [e for e in _events(doc) if d0.isoformat() <= str(e.get('date')) <= d1.isoformat()
            and (e.get('enabled') or not enabled_only)]


def latest(kind: str, doc: dict | None = None, released_only: bool = True) -> dict | None:
    """The newest released event of a kind (cpi, fomc, ...)."""
    got = [e for e in _events(doc) if e.get('kind') == kind and (e.get('status') == 'released' or not released_only)]
    return max(got, key=lambda e: (e.get('date', ''), e.get('time_et', '')), default=None)
