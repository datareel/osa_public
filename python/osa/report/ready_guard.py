# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""ready_guard: the readiness results as the manager, the daily report and the cockpit read them. `osa ready`
writes one file per run, $OSA_PUBLIC_DATA/var/ready/<day>_<HHMM>.json, and a copy as var/ready/latest.json (schema
ready/1). A284 (owner 12/23: readiness is only to say what is wrong): readiness never holds any core's entries,
production or not. A run file of an older build that says blocks_prod gives a SHADOW guard only (a decision record,
no refusal). Nothing here writes but the release's acknowledgement (osa ready release, A156)."""
import os
import re

from osa.calendar import market as cal
from osa.core import json_io
from osa.core.cnum import jvalue
from osa.trading.session import EntryGuard

_NAME = re.compile(r"^(\d{4}-\d{2}-\d{2})_(\d{4})\.json$")


class ReadySpan:
    """One hold of the production core's new entries: from a blocking run to a logged release (A156), or open"""

    def __init__(self):
        self.from_t = 0          # the blocking run's time
        self.until = 0           # the release's time; 0: still held
        self.run = ""            # the blocking run's HHMM
        self.why = ""            # one line: the failed checks
        self.released_by = ""    # the release's reason, when released


class ReadyBlock:
    """The day's readiness block: every hold of the day, by time. A blocking run opens a hold (while none is open); a
    release (var/ready/<day>_release.jsonl) closes the open hold from its time on; a later blocking run opens a new
    one. A release may waive named checks for the rest of its day. from_t / run / why are the first hold's."""

    def __init__(self):
        self.block = False       # the day had a hold
        self.held = False        # the last hold is still open
        self.from_t = 0
        self.run = ""
        self.why = ""
        self.spans = []
        self.waived = []         # the check ids waived by the day's releases so far


def read_ready_runs(prod_data, day):
    """Every run file of the day, by time (unreadable files skipped)"""
    d = os.path.join(prod_data, "var", "ready")
    try:
        names = os.listdir(d)
    except OSError:
        return []
    v = []
    for f in names:
        m = _NAME.match(f)
        if not m or m.group(1) != day:
            continue
        j, _ = json_io.read_json(os.path.join(d, f))
        if not isinstance(j, dict) or j.get("schema", "") != "ready/1":
            continue
        v.append((m.group(2), j))
    v.sort(key=lambda x: x[0])
    return [j for _, j in v]


def read_ready_latest(prod_data):
    j, _ = json_io.read_json(os.path.join(prod_data, "var", "ready", "latest.json"))
    if isinstance(j, dict) and j.get("schema", "") == "ready/1":
        return j
    return None


def read_ready_releases(prod_data, day):
    """The day's releases (var/ready/<day>_release.jsonl, schema ready_release/1; bad lines skipped), by time"""
    recs, _ = json_io.read_jsonl(os.path.join(prod_data, "var", "ready", day + "_release.jsonl"))
    out = [j for j in recs if isinstance(j, dict) and j.get("schema", "") == "ready_release/1" and j.get("day", "") == day
           and isinstance(j.get("ts"), (int, float)) and not isinstance(j.get("ts"), bool)]
    return sorted(out, key=lambda j: j["ts"])   # stable


def _blocking_fails(r, waived=()):
    return ", ".join(jvalue(c, "name", "") for c in (r.get("checks") or [])
                     if isinstance(c, dict) and jvalue(c, "blocks", False) and jvalue(c, "id", "") not in waived)


def _run_blocks(r, waived):
    if not jvalue(r, "blocks_prod", False):
        return False
    named = any(isinstance(c, dict) and jvalue(c, "blocks", False) for c in (r.get("checks") or []))
    return not named or bool(_blocking_fails(r, waived))


def ready_block(runs, releases=()):
    b = ReadyBlock()
    ev = [(jvalue(r, "ts", 0), 0, r) for r in runs] + [(jvalue(x, "ts", 0), 1, x) for x in releases]
    ev.sort(key=lambda e: (e[0], e[1]))   # a release at the same second as a run comes after it
    is_open = False
    waived = set()
    for t, order, j in ev:
        if order == 0:
            if is_open or not _run_blocks(j, waived):
                continue
            s = ReadySpan()
            s.from_t = t
            s.run = jvalue(j, "run", "")
            s.why = ("readiness check " + s.run + " failed (" + _blocking_fails(j, waived) + "): no new entries until "
                     "the checks pass and the hold is released (osa ready release); exits still run")
            b.spans.append(s)
            is_open = True
        else:
            for w in j.get("waive") or []:
                if isinstance(w, str) and w not in waived:
                    waived.add(w)
                    b.waived.append(w)
            if is_open:
                b.spans[-1].until = t
                b.spans[-1].released_by = jvalue(j, "reason", "")
                is_open = False
    if b.spans:
        b.block = True
        b.held = is_open
        b.from_t, b.run, b.why = b.spans[0].from_t, b.spans[0].run, b.spans[0].why
    return b


def read_ready_block(prod_data, day):
    return ready_block(read_ready_runs(prod_data, day), read_ready_releases(prod_data, day))


def release_ready_hold(prod_data, day, now, reason, waive=()):
    """A156, A284: osa ready release, kept so scripts that call it still work. Nothing is held any more: it appends
    one line to var/ready/<day>_release.jsonl (the reason and any waive ids, as given) and succeeds; refused only
    without a reason or when the line cannot be written. (ok, text)."""
    if not reason.strip():
        return False, "a reason is required (--why TEXT)"
    runs = read_ready_runs(prod_data, day)
    b = ready_block(runs, read_ready_releases(prod_data, day))
    released = b.spans[-1].run if b.held else ""
    last = runs[-1] if runs else {}
    rec = {"schema": "ready_release/1", "day": day, "ts": now, "time": cal.et_iso(now), "released_run": released,
           "passing_run": jvalue(last, "run", ""), "passing_verdict": jvalue(last, "verdict", ""), "reason": reason,
           "waive": list(waive)}
    ok, why = json_io.append_jsonl(os.path.join(prod_data, "var", "ready", day + "_release.jsonl"), rec)
    if not ok:
        return False, "not written: " + why
    return True, ("acknowledged: readiness never holds entries (every core keeps trading)" +
                  ("; the old hold from the " + released + " run is closed at " + cal.et_iso(now) if released else "") +
                  ("; noted for the day: " + ", ".join(waive) if waive else "") + "; reason: " + reason)


def ready_guards_for(production, b, virtual_mode=False):
    """The entry guards of a readiness block (old run files only), one per hold: A284: always a SHADOW record, on
    every core (never enforced); none when the day has no blocking run"""
    return [EntryGuard("ready_guard", False, s.why + " (readiness alerts only: the core keeps trading: shadow)",
                       s.from_t, s.until) for s in b.spans]


def ready_line(r):
    """"2026-12-11 03:30 FAIL (5 pass, 1 warn, 2 fail, 0 skip): keys, manager" or "no readiness run" """
    if not isinstance(r, dict):
        return "no readiness run"
    c = r.get("counts") if isinstance(r.get("counts"), dict) else {}
    run = jvalue(r, "run", "")
    s = "%s %s:%s %s (%d pass, %d warn, %d fail, %d skip)" % (
        jvalue(r, "day", ""), run[:2], run[min(2, len(run)):], jvalue(r, "verdict", "?"), jvalue(c, "pass", 0),
        jvalue(c, "warn", 0), jvalue(c, "fail", 0), jvalue(c, "skip", 0))
    fails = [jvalue(x, "name", "") for x in (r.get("checks") or []) if jvalue(x, "status", "") == "FAIL"]
    if fails:
        s += ": " + ", ".join(fails)
    return s
