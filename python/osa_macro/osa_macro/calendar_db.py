# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The macro calendar (input) and the readings (durable), read by every trader.

Calendar  $OSA_DATA/etc/macro_calendar.json (OSA_MACRO_CALENDAR overrides; the repo template data/macro_calendar.json
          when there is none): "types" {CPI: {label, enabled, group, kind, session}, ...} and "events"
          [{date, event, time (HH:MM US Eastern), ref, source, confirmed}]. An event of a type the file does not
          define is ignored (a warning from validate()).
Readings  $OSA_DATA/db/macro/readings.json (OSA_MACRO_READINGS overrides): {"schema_version": 1, "readings":
          {"<date>/<EVENT>": {consensus, prior, actual, data_step, manual_step, reaction: {moves, step, score,
          confidence}, source, updated}}}. db/ is the durable area (proc/ is temporary): osa_macro.sh set / react
          write it; published.py rebuilds proc/macro/events.json from both files.

Times are US Eastern wall clock. Every comparison is against a naive US Eastern datetime (the trader's clock), so a
DST change never moves an event: 08:30 is 08:30 ET on both sides of it.
"""

from __future__ import annotations

import contextlib
import dataclasses
import datetime as dt
import json
import os
import re
import tempfile
from pathlib import Path

from . import scale

TEMPLATE = Path(__file__).resolve().parent / 'data' / 'macro_calendar.json'
KINDS = ('cpi', 'core_cpi', 'fomc', 'ppi', 'jobs', 'pce')
_memo: dict = {}


def data_root() -> Path:
    for name in ('OSA_DATA', 'OSAdata'):
        if os.environ.get(name):
            return Path(os.environ[name])
    return Path.home() / 'osa_data'


def calendar_path(root=None) -> Path:
    """The runtime calendar: OSA_MACRO_CALENDAR, else <root>/etc/macro_calendar.json, else the repo template."""
    if root is None and os.environ.get('OSA_MACRO_CALENDAR'):
        return Path(os.environ['OSA_MACRO_CALENDAR'])
    p = Path(root or data_root()) / 'etc' / 'macro_calendar.json'
    return p if p.exists() else TEMPLATE


def readings_path(root=None) -> Path:
    if root is None and os.environ.get('OSA_MACRO_READINGS'):
        return Path(os.environ['OSA_MACRO_READINGS'])
    return Path(root or data_root()) / 'db' / 'macro' / 'readings.json'


def _read_json(path: Path):
    """The file's JSON, memoized on (path, mtime, size); None when missing or unreadable."""
    try:
        st = path.stat()
    except OSError:
        return None
    key = (str(path), st.st_mtime_ns, st.st_size)
    if _memo.get(str(path), (None,))[0] == key:
        return _memo[str(path)][1]
    try:
        doc = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        doc = None
    _memo[str(path)] = (key, doc)
    return doc


def load_calendar(path=None) -> dict:
    """The calendar document ({} when missing or unreadable)."""
    doc = _read_json(Path(path) if path else calendar_path())
    return doc if isinstance(doc, dict) else {}


def load_readings(path=None) -> dict:
    doc = _read_json(Path(path) if path else readings_path())
    if not isinstance(doc, dict) or not isinstance(doc.get('readings'), dict):
        return {}
    return doc['readings']


@dataclasses.dataclass
class Event:
    date: dt.date
    event: str                  # the type: CPI, FOMC, FOMC_PRESS, PPI, NFP, PCE, FOMC_MINUTES
    time: str                   # HH:MM US Eastern
    kind: str                   # the contract kind: cpi | core_cpi | fomc | ppi | jobs | pce
    group: str                  # the rule group: FOMC_PRESS belongs to FOMC
    label: str
    session: str
    enabled: bool
    confirmed: bool = True
    source: str = ''
    ref: str = ''

    @property
    def id(self) -> str:
        return f"{self.date.isoformat()}/{self.event}"

    @property
    def at(self) -> dt.datetime:
        """The release as a naive US Eastern datetime."""
        h, m = (int(x) for x in self.time.split(':'))
        return dt.datetime.combine(self.date, dt.time(h, m))

    def tag(self) -> str:
        return f"{self.event} {self.time}"


def _day(v) -> dt.date:
    if isinstance(v, dt.datetime):
        return v.date()
    if isinstance(v, dt.date):
        return v
    return dt.date.fromisoformat(str(v)[:10])


def _wanted(types, tdefs: dict):
    """The set of event types a selection means: None / True / 'enabled' = the calendar's enabled types; 'all' =
    every type; else names or groups ('CPI,FOMC' -> CPI, FOMC, FOMC_PRESS). Unknown names are ignored."""
    if types is None or types is True or str(types).strip().lower() in ('', 'true', 'enabled', 'on', 'default'):
        return {k for k, t in tdefs.items() if t.get('enabled')}
    if types is False or str(types).strip().lower() in ('false', 'off', 'none'):
        return set()
    if str(types).strip().lower() == 'all':
        return set(tdefs)
    names = [str(x).strip().upper() for x in (types.split(',') if isinstance(types, str) else types) if str(x).strip()]
    out = set()
    for k, t in tdefs.items():
        if k in names or str(t.get('group', k)).upper() in names:
            out.add(k)
    return out


def all_events(cal: dict | None = None) -> list[Event]:
    """Every event of a known type in the calendar, sorted by time (bad rows skipped: validate() names them)."""
    cal = load_calendar() if cal is None else cal
    tdefs = cal.get('types') or {}
    out = []
    for e in cal.get('events') or []:
        try:
            name = str(e['event']).upper()
            t = tdefs.get(name)
            if not t or not re.fullmatch(r'\d\d:\d\d', str(e.get('time') or t.get('time') or '')):
                continue
            out.append(Event(date=_day(e['date']), event=name, time=str(e.get('time') or t.get('time')),
                             kind=str(t.get('kind', 'cpi')), group=str(t.get('group', name)).upper(),
                             label=str(t.get('label', name)), session=str(t.get('session', '')),
                             enabled=bool(t.get('enabled')), confirmed=bool(e.get('confirmed', True)),
                             source=str(e.get('source', '')), ref=str(e.get('ref', ''))))
        except (KeyError, ValueError, TypeError):
            continue
    out.sort(key=lambda x: (x.date, x.time, x.event))
    return out


def events(day, types=None, cal: dict | None = None) -> list[Event]:
    """The day's events of the selected types (see _wanted)."""
    cal = load_calendar() if cal is None else cal
    want = _wanted(types, cal.get('types') or {})
    d = _day(day)
    return [e for e in all_events(cal) if e.date == d and e.event in want]


def upcoming(day, n_days: int, types=None, cal: dict | None = None) -> list[Event]:
    """Events from `day` through day + n_days calendar days (inclusive)."""
    cal = load_calendar() if cal is None else cal
    want = _wanted(types, cal.get('types') or {})
    d0 = _day(day)
    d1 = d0 + dt.timedelta(days=int(n_days))
    return [e for e in all_events(cal) if d0 <= e.date <= d1 and e.event in want]


def group_of(event: str, cal: dict | None = None) -> str:
    cal = load_calendar() if cal is None else cal
    t = (cal.get('types') or {}).get(str(event).upper()) or {}
    return str(t.get('group', event)).upper()


def reading(day, event: str, readings: dict | None = None, cal: dict | None = None,
            cpi_steps=(0.1, 0.2), fomc_steps=(5.0, 15.0)) -> scale.Reading:
    """The event's reading from the readings file: manual > consensus vs actual > the market reaction."""
    readings = load_readings() if readings is None else readings
    cal = load_calendar() if cal is None else cal
    name = str(event).upper()
    t = (cal.get('types') or {}).get(name) or {}
    kind = str(t.get('kind', 'fomc' if name.startswith('FOMC') else 'cpi'))
    rec = readings.get(f"{_day(day).isoformat()}/{name}") or \
        readings.get(f"{_day(day).isoformat()}/{str(t.get('group', name)).upper()}") or {}   # FOMC_PRESS: FOMC's
    data = rec.get('data_step')
    if data is None:
        data = data_step(kind, rec, cpi_steps, fomc_steps)
    re_ = rec.get('reaction') or {}
    react = (re_.get('step'), re_.get('score'), re_.get('confidence') or 0.0) if re_.get('step') is not None else None
    manual = rec.get('manual_step')
    return scale.combine(name, kind, data, react, manual if manual in scale.STEPS else None)


def data_step(kind: str, rec: dict, cpi_steps=(0.1, 0.2), fomc_steps=(5.0, 15.0)):
    """The data surprise step from a reading record: CPI (and PPI / PCE) core MoM actual vs consensus; FOMC the
    decision vs the expected change (bp) plus the tone; jobs: payrolls (thousands) vs consensus, 50k / 100k steps."""
    a, c = rec.get('actual') or {}, rec.get('consensus') or {}
    if scale.kind_family(kind) == 'fomc':
        return scale.fomc_step(a.get('change_bp'), c.get('expected_bp'), *fomc_steps, tone=a.get('tone'))
    if kind == 'jobs':
        s = scale.cpi_step(_div(a.get('payrolls_k'), 50), _div(c.get('payrolls_k'), 50), 1.0, 2.0)
        return s
    key = 'core_mom' if a.get('core_mom') is not None and c.get('core_mom') is not None else 'mom'
    return scale.cpi_step(a.get(key), c.get(key), *cpi_steps)


def _div(v, d):
    try:
        return float(v) / d
    except (TypeError, ValueError):
        return None


@dataclasses.dataclass
class Window:
    """An entry blackout around one group's events of a day: [start, end), naive US Eastern."""
    group: str
    start: dt.datetime
    end: dt.datetime
    first: dt.datetime          # the group's first release time that day
    last: dt.datetime           # ... and its last (FOMC: the press conference)
    events: list

    def contains(self, now: dt.datetime) -> bool:
        return self.start <= now < self.end

    def tag(self) -> str:
        return '; '.join(e.tag() for e in self.events)


def windows(day, types=None, before_min: float = 15.0, after_min: float = 15.0, after_by_group: dict | None = None,
            cal: dict | None = None) -> list[Window]:
    """One window per group of the day's selected events: from before_min before the group's first release to
    after_min (after_by_group[group] when set: FOMC 30) after its last."""
    by: dict = {}
    for e in events(day, types, cal):
        by.setdefault(e.group, []).append(e)
    out = []
    for g, evs in by.items():
        first, last = min(e.at for e in evs), max(e.at for e in evs)
        after = float((after_by_group or {}).get(g, after_min))
        out.append(Window(g, first - dt.timedelta(minutes=float(before_min)), last + dt.timedelta(minutes=after),
                          first, last, evs))
    out.sort(key=lambda w: w.start)
    return out


def validate(cal: dict) -> tuple[list, list]:
    """(errors, warnings) of a calendar document: errors make it unusable (no types, bad dates / times), warnings
    are rows that are ignored (an unknown type) or unconfirmed."""
    errors, warns = [], []
    if not isinstance(cal, dict):
        return ['not a JSON object'], []
    tdefs = cal.get('types')
    if not isinstance(tdefs, dict) or not tdefs:
        errors.append('no "types"')
        tdefs = {}
    for k, t in tdefs.items():
        if not isinstance(t, dict):
            errors.append(f"type {k}: not an object")
            continue
        if str(t.get('kind', '')) not in KINDS:
            errors.append(f"type {k}: kind {t.get('kind')!r} is not one of {', '.join(KINDS)}")
        if not isinstance(t.get('enabled', False), bool):
            errors.append(f"type {k}: enabled must be true or false")
    evs = cal.get('events')
    if not isinstance(evs, list):
        errors.append('no "events" list')
        evs = []
    seen = set()
    for i, e in enumerate(evs):
        where = f"event {i + 1}"
        if not isinstance(e, dict):
            errors.append(f"{where}: not an object")
            continue
        try:
            d = dt.date.fromisoformat(str(e.get('date')))
        except ValueError:
            errors.append(f"{where}: date {e.get('date')!r} is not YYYY-MM-DD")
            continue
        name = str(e.get('event', '')).upper()
        where = f"{d} {name}"
        if name not in tdefs:
            warns.append(f"{where}: unknown event type (ignored)")
            continue
        tm = str(e.get('time', ''))
        if not re.fullmatch(r'([01]\d|2[0-3]):[0-5]\d', tm):
            errors.append(f"{where}: time {tm!r} is not HH:MM")
        if d.weekday() >= 5:
            errors.append(f"{where}: a weekend day")
        if (d, name) in seen:
            errors.append(f"{where}: listed twice")
        seen.add((d, name))
        if not e.get('source'):
            warns.append(f"{where}: no source")
        if e.get('confirmed') is False:
            warns.append(f"{where}: not confirmed ({e.get('note') or 'tentative'})")
    return errors, warns


def atomic_write_json(path: Path, doc) -> Path:
    """A temp file in the same folder, fsync, rename: a reader never sees half a file."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f'.{path.name}.', suffix='.tmp', dir=path.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            f.write(json.dumps(doc, indent=1, sort_keys=False, default=str) + '\n')
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise
    return path


def update_reading(day, event: str, path=None, **fields) -> dict:
    """Merge fields into one event's reading record (None values are dropped) and write the file atomically."""
    p = Path(path) if path else readings_path()
    doc = _read_json(p) if p.exists() else None
    if not isinstance(doc, dict) or not isinstance(doc.get('readings'), dict):
        doc = {'schema_version': 1, 'readings': {}}
    key = f"{_day(day).isoformat()}/{str(event).upper()}"
    rec = dict(doc['readings'].get(key) or {})
    for k, v in fields.items():
        if v is None:
            continue
        if isinstance(v, dict) and isinstance(rec.get(k), dict):
            rec[k] = {**rec[k], **v}
        else:
            rec[k] = v
    rec['updated'] = dt.datetime.now().isoformat(timespec='seconds')
    doc['readings'][key] = rec
    atomic_write_json(p, doc)
    _memo.pop(str(p), None)
    return rec


def for_run(now: dt.datetime, types=None, cal: dict | None = None, readings: dict | None = None) -> dict:
    """The SIP run's macro record (settings.macro_record, recorded in snapshots and the C++ run inputs, so the C++
    run tags its rows from the same strings): {'day', 'events': [{event, time, group}], 'tag': 'CPI 08:30; ...',
    'surprise': 'CPI hot (+1, consensus); ...' (groups released by now with a reading), 'pre_event': the first
    event time HH:MM of a pre-market release still ahead of now ('' when none), 'error'}."""
    out = {'day': now.date().isoformat(), 'events': [], 'tag': '', 'surprise': '', 'pre_event': '', 'error': ''}
    try:
        cal = load_calendar() if cal is None else cal
        evs = events(now.date(), types, cal)
        out['events'] = [{'event': e.event, 'time': e.time, 'group': e.group} for e in evs]
        out['tag'] = '; '.join(e.tag() for e in evs)
        texts, seen = [], set()
        for e in evs:
            if e.group in seen or now < e.at:
                continue
            r = reading(e.date, e.group, readings, cal)
            if r.step is not None:
                texts.append(r.text())
                seen.add(e.group)
        out['surprise'] = '; '.join(texts)
        pre = [e for e in evs if e.session == 'pre' and now < e.at]
        out['pre_event'] = min(e.time for e in pre) if pre else ''
    except Exception as error:      # noqa: BLE001 - the macro record never fails a run
        out['error'] = f"{type(error).__name__}: {error}"[:200]
    return out
