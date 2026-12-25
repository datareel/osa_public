# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The one macro events calendar (docs/core_settings.md "Pause on major events").

One simple file, etc/macro_calendar.json (the reviewed copy in the repo; <data>/etc/macro_calendar.json, when present,
is used instead), schema macro_calendar/1:

  {"schema": "macro_calendar/1",
   "events": [{"date": "2026-12-16", "time": "14:00", "name": "FOMC decision", "major": true}, ...]}

date YYYY-MM-DD, time HH:MM US Eastern wall clock, name 1-80 characters, major true / false. Loaded strictly: an
unknown key (top level or in an event), a wrong kind, a bad date or time, or a missing field refuses the whole file
(no event is used, the reason is reported; a refused or missing calendar never blocks trading). A core with
`pause_on_major_event` takes no new entry from `pause_window_min` minutes (core.json, default 15) before a major event
to the same number of minutes after it (exits always run).
"""
import os
from dataclasses import dataclass

from osa.calendar import market as cal
from osa.core import json_io

MACRO_PAUSE_WINDOW_MIN_DEFAULT = 15


@dataclass
class MacroEvent:
    date: str = ""    # YYYY-MM-DD
    time: str = ""    # HH:MM US Eastern
    name: str = ""
    major: bool = False
    at: int = 0       # the event's time (UTC seconds)

    def to_json(self):
        return {"date": self.date, "time": self.time, "name": self.name, "major": self.major}


def load_macro_calendar(doc):
    """(events in time order, []) or ([], every reason) for a macro_calendar/1 document."""
    errors = []
    v = []
    if not isinstance(doc, dict):
        return [], ["not a JSON object"]
    for k in sorted(doc):
        if k not in ("schema", "events"):
            errors.append(k + ": unknown key")
    if doc.get("schema") != "macro_calendar/1":
        errors.append('schema: must be "macro_calendar/1"')
    events = doc.get("events")
    if not isinstance(events, list):
        errors.append("events: must be a list")
    elif len(events) > 5000:
        errors.append("events: more than 5000")
    else:
        for i, e in enumerate(events):
            at = "events[%d]" % i
            if not isinstance(e, dict):
                errors.append(at + ": must be an object")
                continue
            for k in sorted(e):
                if k not in ("date", "time", "name", "major"):
                    errors.append(at + "." + k + ": unknown key")
            m = MacroEvent()
            date = e.get("date")
            d = cal.parse_date(date) if isinstance(date, str) and len(date) == 10 else None
            if d is None:
                errors.append(at + '.date: must be "YYYY-MM-DD"')
            else:
                m.date = date
            t = e.get("time")
            minute = cal.parse_hhmm(t) if isinstance(t, str) else -1
            if minute < 0:
                errors.append(at + '.time: must be "HH:MM" (US Eastern)')
            else:
                m.time = t
            name = e.get("name")
            if not isinstance(name, str) or not name or len(name.encode("utf-8")) > 80:
                errors.append(at + ".name: must be 1 to 80 characters")
            else:
                m.name = name
            major = e.get("major")
            if not isinstance(major, bool):
                errors.append(at + ".major: must be true or false")
            else:
                m.major = major
            if m.date and minute >= 0:
                m.at = cal.from_et(d, minute)
            v.append(m)
    if errors:
        return [], errors
    v.sort(key=lambda x: x.at)   # stable
    return v, []


def load_macro_calendar_file(path):
    doc, why = json_io.read_json(path)
    if doc is None:
        return [], [path + ": " + (why or "cannot read")]
    return load_macro_calendar(doc)


def macro_calendar_path(prod_data, repo):
    """The calendar file a data root uses: <prod_data>/etc/macro_calendar.json when it exists, else the repo's."""
    own = os.path.join(prod_data, "etc/macro_calendar.json")
    if prod_data and os.path.exists(own):
        return own
    return os.path.join(repo, "etc/macro_calendar.json")


def major_events_on(all_events, day):
    """The major events of one day (the pause list a day's Session gets), in time order."""
    d = cal.iso(day)
    return [e for e in all_events if e.major and e.date == d]


def macro_pause_at(major, t, window_min=MACRO_PAUSE_WINDOW_MIN_DEFAULT):
    """The major event whose pause window (window_min minutes either side) holds t (None: none)."""
    for e in major:
        if e.major and e.at - window_min * 60 <= t < e.at + window_min * 60:
            return e
    return None


def macro_events_json(v):
    """A day's events as a JSON list (the manager records them in the day's inputs)."""
    return [e.to_json() for e in v]


def macro_events_from_json(a):
    v, _ = load_macro_calendar({"schema": "macro_calendar/1", "events": a if isinstance(a, list) else []})
    return v
