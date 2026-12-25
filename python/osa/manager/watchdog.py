# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The manager's watchdog outside the manager (CHANGELOG A418), a port of the engine's watchdog.cpp. The engine's
`osa manager ensure` (cron, every minute) uses it: it restarts a manager whose loop has not returned for
loop_restart_sec (etc/health.json, default 900 s; 0 = never), once the same old status has been seen for 4 minutes,
at most one restart in 30 minutes and 3 in 24 hours; it alerts manager_crash_loop after 4 starts in 15 minutes; it
sends the phone alerts itself while the manager is hung or the alert_push job has not run for 5 minutes.
The twin has no `manager ensure` (it starts no background process): these are the pure rules and the state file
(var/manager_watch.json, manager_watch/1), kept for parity. A missing or broken file starts empty."""
import os
from dataclasses import dataclass, field

from osa.core import json_io

HUNG_SEEN_SEC = 240
RESTART_GAP_SEC = 1800
RESTARTS_PER_DAY = 3
CRASH_WINDOW_SEC = 900
CRASH_STARTS = 4
PUSH_STALE_SEC = 300


@dataclass
class WatchState:
    status_time: int = 0   # the status file's time when the loop was last seen hung (0: not hung)
    seen_since: int = 0    # since when that same time has been seen
    restarts: list = field(default_factory=list)   # restarts of a hung manager, the last 24 hours
    starts: list = field(default_factory=list)     # starts by ensure, the last 15 minutes


def _int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def _recent(v, now, keep):
    """The times of the last `keep` seconds (a time in the future, after a clock change, goes too)."""
    v[:] = [t for t in v if not (t > now or now - t >= keep)]


def load_watch(path):
    s = WatchState()
    j, _ = json_io.read_json(path)
    if not isinstance(j, dict):
        return s
    s.status_time = j["status_time"] if _int(j.get("status_time")) else 0
    s.seen_since = j["seen_since"] if _int(j.get("seen_since")) else 0
    for k in ("restarts", "starts"):
        if isinstance(j.get(k), list):
            setattr(s, k, [t for t in j[k] if _int(t)])
    return s


def save_watch(path, s):
    return json_io.atomic_write(path, json_io.dumps({"schema": "manager_watch/1", "status_time": s.status_time,
                                                     "seen_since": s.seen_since, "restarts": s.restarts,
                                                     "starts": s.starts}) + "\n")[0]


def hung_restart_due(s, status_time, hs, now):
    """The loop is hung (loop_hung_reason said so). status_time: the status file's time. True when it is to be
    restarted now; the restart is then counted in s."""
    if s.status_time != status_time or s.seen_since == 0 or s.seen_since > now:
        s.status_time = status_time
        s.seen_since = now
        return False
    if hs.loop_restart_sec <= 0 or now - status_time < hs.loop_restart_sec or now - s.seen_since < HUNG_SEEN_SEC:
        return False
    _recent(s.restarts, now, 86400)
    if len(s.restarts) >= RESTARTS_PER_DAY or (s.restarts and now - s.restarts[-1] < RESTART_GAP_SEC):
        return False
    s.restarts.append(now)
    s.status_time = s.seen_since = 0
    return True


def hung_over(s):
    """The loop answers again."""
    s.status_time = s.seen_since = 0


def crash_loop_on_start(s, now):
    """ensure starts the manager. True when it has had to too often: alert manager_crash_loop."""
    _recent(s.starts, now, CRASH_WINDOW_SEC)
    s.starts.append(now)
    return len(s.starts) >= CRASH_STARTS


def push_is_stale(state_time, now):
    """The alert_push job's last run (its state file's time, 0: none yet) is too old."""
    return state_time > 0 and now - state_time > PUSH_STALE_SEC


def surviving_groups(log_dir):
    """The process groups of the survive_restart runs in log_dir (<job>.run files): not to be stopped with a hung
    manager."""
    out = set()
    try:
        names = os.listdir(log_dir)
    except OSError:
        return out
    for n in names:
        if not n.endswith(".run"):
            continue
        t = json_io.read_text(os.path.join(log_dir, n))
        if t is None:
            continue
        w = t.split()
        try:
            p = int(w[0]) if w else 0
        except ValueError:
            p = 0
        if p > 1:
            out.add(p)
    return out
