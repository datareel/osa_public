# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""health: the manager's health checks. Each one exists because a job, a service or a core once failed quietly for
days:
  JobHealth    a job that fails `fail_alert_after` runs in a row (jobs.json, default 3) is flagged in the status and
               alerted once; a good run clears the streak, and the flag after the job's `clear_after` good runs in a
               row (default 1: the first good run)
  heartbeats   a service with `heartbeat_file` + `stale_sec` whose file stops changing is flagged, alerted once and
               stopped so its restart policy starts it again
  CoreWatch    a running core with >= refusal_min refusals and 0 placed entries by refusal_check_at is flagged and
               alerted once a day
  contracts    the files other programs read from OSA by path, reported when missing or too old
Settings: $OSA_PUBLIC_DATA/etc/health.json (optional; the reviewed copy is the repo's etc/health.json), checked on load
(unknown keys and out-of-range values refused), re-read each cycle by content hash."""
import os
from dataclasses import dataclass

from osa.calendar import market as cal
from osa.core import json_io
from osa.cores.ai_memory import strict_loads
from osa.cores.core_host import content_hash


@dataclass
class HealthSettings:
    refusal_check_minute: int = 11 * 60   # "refusal_check_at": "11:00" US Eastern
    refusal_min: int = 20                 # refusals that, with 0 placed entries, flag a core
    alert_daily_cap: int = 3              # alerts.jsonl: lines per key per day
    # A182: the loop watchdog (nothing may freeze virtual trading): a cycle longer than loop_warn_sec is noted and
    # counted, one longer than loop_alert_sec is alerted (loop_stall); `osa manager ensure` alerts loop_hung when the
    # running manager's status file is older than loop_alert_sec, except in its first loop_start_grace_sec
    loop_warn_sec: int = 30
    loop_alert_sec: int = 120
    loop_start_grace_sec: int = 900
    loop_restart_sec: int = 900   # A418: `ensure` restarts a manager hung for this long (watchdog.py); 0 = never
    # A199: bars that landed after their minute was traded, alerted (warn) once a core and day from this many; a held
    # symbol with no bar for this many regular-session minutes is alerted (error) once a symbol and day
    late_bars_alert: int = 5
    held_no_bar_min: int = 15


def _is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


_WHOLE = {"loop_warn_sec": (1, 3600), "loop_alert_sec": (5, 7200), "loop_start_grace_sec": (0, 7200),
          "loop_restart_sec": (0, 86400), "late_bars_alert": (1, 100000), "held_no_bar_min": (2, 390)}


def load_health(file):
    """-> (settings, errs); settings is None when errs is not empty."""
    s = HealthSettings()
    errs = []
    if not isinstance(file, dict):
        return None, ["health.json must be an object"]

    def whole(k, v, lo, hi):
        if not _is_int(v) or v < lo or v > hi:
            errs.append("%s must be a whole number %d..%d" % (k, lo, hi))
            return None
        return v

    for k, v in file.items():
        if k == "description":
            continue
        if k == "refusal_min":
            x = whole(k, v, 1, 100000)
            if x is not None:
                s.refusal_min = x
        elif k == "alert_daily_cap":
            x = whole(k, v, 1, 1000)
            if x is not None:
                s.alert_daily_cap = x
        elif k in _WHOLE:
            lo, hi = _WHOLE[k]
            x = whole(k, v, lo, hi)
            if x is not None:
                setattr(s, k, x)
        elif k == "refusal_check_at":
            m = cal.parse_hhmm(v) if isinstance(v, str) else -1
            if m < 4 * 60 or m > 20 * 60:
                errs.append('refusal_check_at must be "HH:MM" from 04:00 to 20:00')
            else:
                s.refusal_check_minute = m
        else:
            errs.append(k + ": unknown key")
    if s.loop_alert_sec < s.loop_warn_sec:
        errs.append("loop_alert_sec must be at least loop_warn_sec")
    if s.loop_restart_sec > 0 and s.loop_restart_sec < s.loop_alert_sec:
        errs.append("loop_restart_sec must be 0 or at least loop_alert_sec")
    if errs:
        return None, errs
    return s, []


class HealthFile:
    """etc/health.json, re-read each cycle: a missing file = the defaults; a bad file keeps the last good settings."""

    def __init__(self, path):
        self.path = path
        self._error = ""
        self._seen = 1   # 1: never read (0 is "the file is missing")

    def error(self):
        return self._error

    def reload(self, current):
        """-> (changed, settings): the new settings when changed, else `current`."""
        try:
            with open(self.path, "rb") as f:
                data = f.read()
            h = content_hash(data)
        except OSError:
            data, h = None, 0
        if h == self._seen:
            return False, current
        self._seen = h
        if h == 0:
            self._error = ""
            return True, HealthSettings()
        try:
            j = strict_loads(data.decode("utf-8"))
            nxt, errs = load_health(j)
        except (ValueError, UnicodeDecodeError):
            nxt, errs = None, ["health.json is not valid JSON"]
        if errs:
            self._error = "; ".join(errs) + " (keeps the last good health settings)"
            return False, current
        self._error = ""
        return True, nxt


# ---- A182: the loop watchdog ----
class LoopWatch:
    """The manager loop's cycle times: tick() after each cycle (seconds it took). A slow cycle is a note; a stall is
    alerted (loop_stall, the alert log's daily cap applies). status(): last, worst today (and when), slow and stall
    counts today."""

    def __init__(self):
        self._day = ""
        self._last = self._max = 0.0
        self._max_at = 0
        self._slow = self._stalls = 0

    def tick(self, secs, now, hs, alerts, notes):
        day = cal.iso(cal.to_et(now).date)
        if day != self._day:
            self._day = day
            self._max, self._max_at = 0.0, 0
            self._slow = self._stalls = 0
        self._last = secs
        if secs > self._max:
            self._max, self._max_at = secs, now
        txt = "%.1f" % secs
        if secs >= hs.loop_alert_sec:
            self._stalls += 1
            text = ("the manager loop was held %s s in one cycle (every core waited; alert at %d s)"
                    % (txt, hs.loop_alert_sec))
            alerts.raise_("loop_stall", "error", text, now)
            notes.append("health: " + text)
        elif secs >= hs.loop_warn_sec:
            self._slow += 1
            notes.append("health: slow cycle %s s (warn at %d s)" % (txt, hs.loop_warn_sec))

    def status(self):
        return {"last_cycle_sec": self._last, "max_cycle_sec_today": self._max,
                "max_at": cal.et_iso(self._max_at) if self._max_at else "", "slow_today": self._slow,
                "stalls_today": self._stalls}


def loop_hung_reason(status_age, running_for, hs):
    """For `osa manager ensure`: the reason to alert loop_hung, or "" (not hung, or still in the start grace).
    status_age: seconds since the status file last changed (-1: none); running_for: seconds since the manager started
    (its pid file), -1 unknown."""
    if 0 <= running_for < hs.loop_start_grace_sec:
        return ""
    if status_age < 0:
        if running_for < 0:
            return ""
        return "the running manager has written no status in %d s" % running_for
    if status_age <= hs.loop_alert_sec:
        return ""
    return ("the running manager's status is %d s old (a cycle has not returned; alert at %d s): every core is waiting"
            % (status_age, hs.loop_alert_sec))


# ---- (1) failure streaks ----
@dataclass
class JobHealthState:
    streak: int = 0        # failed runs in a row
    last_exit: int = -1
    flagged: bool = False  # streak reached the job's fail_alert_after
    good: int = 0          # good runs in a row since the job was flagged (clear_after)
    runs: int = 0
    failures: int = 0


class JobHealth:
    def __init__(self):
        self._st = {}

    def on_exit(self, job, code, fail_after, clear_after=1):
        """A run ended with `code` (0 = good). True only on the run that makes the streak reach fail_after: raise the
        alert then (once); a good run clears the streak, and the flag after clear_after good runs in a row (1: the
        first good run). A failure while still flagged counts in the streak but raises nothing new."""
        s = self._st.setdefault(job, JobHealthState())
        s.runs += 1
        s.last_exit = code
        if code == 0:
            s.streak = 0
            if s.flagged:
                s.good += 1
                if s.good < max(1, clear_after):
                    return False   # still flagged until clear_after good runs
            s.flagged = False
            s.good = 0
            return False
        s.failures += 1
        s.streak += 1
        s.good = 0
        if not s.flagged and s.streak >= max(1, fail_after):
            s.flagged = True
            return True
        return False

    def get(self, job):
        return self._st.get(job)

    def flagged(self):
        return [k for k in sorted(self._st) if self._st[k].flagged]

    def status(self):
        return {k: {"fail_streak": v.streak, "flagged": v.flagged, "last_exit": v.last_exit, "runs": v.runs,
                    "failures": v.failures} for k, v in sorted(self._st.items())}


# ---- (2) heartbeats ----
def heartbeat_age(started, mtime, now):
    """The heartbeat's age at `now`: from its last change, or from the service's start when the file is older than
    the start or missing (mtime < 0), so a freshly started service gets stale_sec to write its first beat."""
    return int(now - max(started, mtime))


def heartbeat_stale(started, mtime, stale_sec, now):
    return stale_sec > 0 and heartbeat_age(started, mtime, now) > stale_sec


# ---- (3) a core with every entry refused ----
def count_refusals(day_folder):
    """-> (refusals, placed) of one core day: refusals = the larger of the model's "refused" decisions
    (decisions.jsonl) and the risk gate's "refused" entry records (journal.jsonl); placed = journal "order" records
    with purpose entry."""
    decided = gate = placed = 0
    for r in json_io.read_jsonl(os.path.join(day_folder, "decisions.jsonl"))[0]:
        if isinstance(r, dict) and r.get("result") == "refused":   # typed reads: never a throw in the cycle (A141)
            decided += 1
    for r in json_io.read_jsonl(os.path.join(day_folder, "journal.jsonl"))[0]:
        if not isinstance(r, dict) or r.get("purpose") != "entry":
            continue
        if r.get("type") == "refused":
            gate += 1
        elif r.get("type") == "order":
            placed += 1
    return max(decided, gate), placed


class CoreWatch:
    """The check itself (pure): check() is true when this core day is newly flagged."""

    def __init__(self):
        self._st = {}   # core|day -> [refusals, placed, flagged]

    def check(self, core, day, minute, refusals, placed, s):
        x = self._st.setdefault(core + "|" + day, [0, 0, False])
        x[0], x[1] = refusals, placed
        if x[2] or minute < s.refusal_check_minute:
            return False
        if refusals >= s.refusal_min and placed == 0:
            x[2] = True
            return True
        return False

    def flagged(self, core, day):
        x = self._st.get(core + "|" + day)
        return bool(x and x[2])

    def status(self, core, day):
        x = self._st.get(core + "|" + day)
        if x is None:
            return {"refusals": 0, "placed_entries": 0, "all_refused": False}
        return {"refusals": x[0], "placed_entries": x[1], "all_refused": x[2]}


# ---- (4) the files other programs read from OSA (the contract files) ----
@dataclass
class ContractFile:
    path: str             # relative to the data root
    max_age_sec: int = 0  # 0: only that it exists
    reader: str = ""      # who reads it and why (for the report line)


_CONTRACT_FILES = (
    ContractFile("screeners/sip/reports/sip_candidates.csv", 0, "OTT finds OSA by this file"),
    ContractFile("screeners/tam/reports/tam_top10.csv", 26 * 3600, "OTT hold list"),
    ContractFile("screeners/fam/reports/fam_top10.csv", 26 * 3600, "OTT hold list"),
    ContractFile("market/inputs/inputs.json", 26 * 3600, "OTT and OOA short interest and float"),
)


def contract_files():
    """The default list (the limits the readers use)."""
    return list(_CONTRACT_FILES)


def _age_words(sec):
    return "%d h" % (sec // 3600) if sec >= 7200 else "%d min" % (sec // 60)


def contract_file_problems(root, now, files=None):
    """One line per problem ("missing: PATH (READER)" / "stale: PATH is N min old, the limit is M min (READER)");
    none when every file is present and fresh."""
    out = []
    for f in (contract_files() if files is None else files):
        try:
            mtime = int(os.stat(root + "/" + f.path).st_mtime)
        except OSError:
            out.append("missing: %s (%s)" % (f.path, f.reader))
            continue
        age = int(now - mtime)
        if f.max_age_sec > 0 and age > f.max_age_sec:
            out.append("stale: %s is %s old, the limit is %s (%s)" % (f.path, _age_words(age),
                                                                       _age_words(f.max_age_sec), f.reader))
    return out
