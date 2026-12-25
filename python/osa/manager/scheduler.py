# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""scheduler: the osa_prod manager's job list. The crontab holds only the line that starts / ensures the manager; every
scheduled job is a job here instead.

One JSON file ($OSA_PUBLIC_DATA/etc/jobs.json; the reviewed copy is the repo's etc/jobs.json):
  {"jobs": [ {"name": "sip_plan", "command": ["cpp/bin/osa_services", "sip", "run", "--latest"], "days": "trading",
              "every_min": 5, "from": "04:00", "to": "20:05", "timeout_sec": 600}, ... ]}
Times are US Eastern and know the market calendar:
  days       "trading" (default: weekdays that are not NYSE holidays) | "weekdays" | "daily" | ["mon", "sat", ...]
             | "before_trading" (the evening before a trading day: the next calendar day trades; A205)
  at         ["HH:MM", "open+5", "close+5", "close-10", "post_end+10"]: open = 09:30, close = the day's close
             (16:00, or 13:00 on an early close), post_end = the after-hours end (20:00, or 17:00)
  every_min  N with from / to (each "HH:MM" or an anchor): every N minutes from `from` through `to`
  kind       "scheduled" (default) or "service" (kept running; restart "always" | "on_failure" | "never")
  timeout_sec  a scheduled run is stopped after this; 0 = no limit (services)
  fail_alert_after  N failed runs in a row flag the job and raise one alert; default by how often it runs (A415):
             1 for a job with 1 or 2 runs a day, 2 for up to 8 runs, else 3
  clear_after  a flagged job is cleared after this many good runs in a row (default 1: the first good run); a failure
             in between raises no new alert
  survive_restart  true: a run in progress goes on when the manager stops or restarts (A416; the engine's next manager
             takes it over from its .run file; the twin keeps the key and leaves such a run alone in stop_all)
  heartbeat_file + stale_sec  services: a hung service (its file older than stale_sec) is flagged and restarted
  wake_on    A250: the news bus events that run the job at once, besides its slots: "news_strong" (a news event rated
             explode, up_lot, down_lot or dumped), "news", "spike", "halt", "gap_plan", "macro", "owner", "any". An
             event under 10 minutes old wakes the job on its days from wake_from to wake_to (default 04:00 to 20:00), at
             most once every wake_gap_min (default 15) and never while it runs. A wake run neither takes nor moves a
             slot; a slot due during it is logged "covered". A273: closed-market news is queued to the next trading
             day's 04:00 (calendar news_fresh_from), unless older than wake_closed_max_h (default 96; 0: not queued).
A run never overlaps itself: a job still running when it is due again is skipped (and the skip logged).
A due minute missed by more than `catchup_min` (default 2; the manager was down) is logged as missed, not run.
The slots handled are kept across a restart (A204, done_state / restore_done): a slot handled before the restart is
not logged again; a slot that passed while the manager was down is logged missed once. A job's first day counts from
when it was added or switched on (A432).
The file is re-read every manager cycle: a good change applies at once, a bad file keeps the last good list.

The public twin starts no outside process by itself: ProcessRunner takes a `spawn` function from the caller (see
ProcessRunner); without one every start is refused with NO_PROCESS."""
import enum
import os
import re
from dataclasses import dataclass, field

from osa.calendar import market as cal
from osa.core import json_io
from osa.cores.ai_memory import strict_loads
from osa.cores.core_host import content_hash

NO_PROCESS = "the public twin starts no outside process (pass a spawn function)"


class JobKind(enum.Enum):
    Scheduled = "scheduled"
    Service = "service"


class Restart(enum.Enum):
    Never = "never"
    OnFailure = "on_failure"
    Always = "always"


class DayRule(enum.Enum):
    Trading = "trading"
    Weekdays = "weekdays"
    Daily = "daily"
    List = "list"
    BeforeTrading = "before_trading"


@dataclass
class JobSpec:
    name: str = ""
    description: str = ""
    command: list = field(default_factory=list)
    kind: JobKind = JobKind.Scheduled
    days: DayRule = DayRule.Trading
    weekdays: set = field(default_factory=set)   # DayRule.List: 0 = Sunday .. 6
    at: list = field(default_factory=list)        # anchors as written
    every_min: int = 0
    from_: str = ""
    to: str = ""
    timeout_sec: int = 3600
    catchup_min: int = 2
    restart: Restart = Restart.Never
    enabled: bool = True
    old_cron: str = ""        # the old crontab line(s) this replaces (documentation)
    fail_alert_after: int = 3      # health: flag + alert after this many failed runs in a row
    clear_after: int = 1           # health: a flagged job is cleared after this many good runs in a row (1: the first)
    survive_restart: bool = False  # A416
    heartbeat_file: str = ""       # services: relative to $OSA_PUBLIC_DATA; older than stale_sec = hung
    stale_sec: int = 0
    not_in_build: str = ""         # why this build has no such command; the job is refused by name, never started
    wake_on: set = field(default_factory=set)   # A250
    wake_gap_min: int = 15
    wake_from: str = "04:00"
    wake_to: str = "20:00"
    wake_closed_max_h: int = 96    # A273


_ANCHOR_RX = re.compile(r"^(open|close|post_end)([+-][0-9]{1,3})?$")


def resolve_anchor(s, day):
    """"HH:MM" | open|close|post_end [+-N] -> the minute of that day; -1 when not valid."""
    m = cal.parse_hhmm(s)
    if m >= 0:
        return m
    mm = _ANCHOR_RX.match(s) if isinstance(s, str) else None
    if not mm:
        return -1
    if mm.group(1) == "open":
        base = 570
    elif mm.group(1) == "close":
        base = cal.close_minute(day)
    else:
        base = cal.session_end_minute(day, cal.Session.Post)
    r = base + (int(mm.group(2)) if mm.group(2) else 0)
    return r if 0 <= r < 1440 else -1


def day_matches(j, day):
    wd = cal.weekday(day)
    if j.days == DayRule.Trading:
        return cal.is_trading_day(day)
    if j.days == DayRule.Weekdays:
        return 1 <= wd <= 5
    if j.days == DayRule.Daily:
        return True
    if j.days == DayRule.BeforeTrading:
        return cal.is_trading_day(cal.civil_from_days(cal.days_from_civil(day) + 1))
    return wd in j.weekdays


def fire_minutes(j, day):
    """The minutes of the day a scheduled job is due (sorted, unique); empty when the day does not match."""
    if j.kind != JobKind.Scheduled or not day_matches(j, day):
        return []
    out = set()
    for a in j.at:
        m = resolve_anchor(a, day)
        if m >= 0:
            out.add(m)
    if j.every_min > 0:
        a = 0 if not j.from_ else resolve_anchor(j.from_, day)
        b = 1439 if not j.to else resolve_anchor(j.to, day)
        if a >= 0 and b >= 0:
            out.update(range(a, b + 1, j.every_min))
    return sorted(out)


_DAYS = {"sun": 0, "mon": 1, "tue": 2, "wed": 3, "thu": 4, "fri": 5, "sat": 6}
_KEYS = {"name", "description", "command", "kind", "days", "at", "every_min", "from", "to", "timeout_sec",
         "catchup_min", "restart", "enabled", "old_cron", "fail_alert_after", "clear_after", "survive_restart", "heartbeat_file",
         "stale_sec", "wake_on", "wake_gap_min", "wake_from", "wake_to", "wake_closed_max_h", "not_in_build"}
_WAKE_WORDS = ("news_strong", "news", "spike", "halt", "gap_plan", "macro", "owner", "any")
_NAME_RX = re.compile(r"^[a-z0-9_]{1,64}$")


def _is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def load_jobs(file):
    """-> (jobs, errs); the list is good only when errs is empty."""
    out, errs = [], []
    if not isinstance(file, dict) or not isinstance(file.get("jobs"), list):
        return out, ['the file must be {"jobs": [...]}']
    for k in file:
        if k not in ("jobs", "description"):
            errs.append(k + ": unknown key")
    names = set()
    probe = cal.parse_date("2026-12-24")   # an early close day: anchors must resolve there too
    for j in file["jobs"]:
        s = JobSpec()
        if not isinstance(j, dict):
            errs.append("a job is not an object")
            continue
        if isinstance(j.get("name"), str):
            s.name = j["name"]
        where = "job " + (s.name or "?")
        if not _NAME_RX.match(s.name):
            errs.append(where + ": name must be [a-z0-9_]+")
        if s.name in names:
            errs.append(where + ": the name is used twice")
        names.add(s.name)
        for k in j:
            if k not in _KEYS:
                errs.append(where + ": " + k + ": unknown key")

        def string(k, default):
            if k not in j:
                return default
            if isinstance(j[k], str):
                return j[k]
            errs.append(where + ": " + k + " must be a string")
            return default

        def num(k, default, lo, hi):
            if k not in j:
                return default
            v = j[k]
            if not _is_int(v) or v < lo or v > hi:
                errs.append("%s: %s must be a whole number %d..%d" % (where, k, lo, hi))
                return default
            return v

        s.description = string("description", s.description)
        s.old_cron = string("old_cron", s.old_cron)
        cmd = j.get("command")
        if not isinstance(cmd, list) or not cmd:
            errs.append(where + ": command must be a list of words")
        else:
            for w in cmd:
                if isinstance(w, str):
                    s.command.append(w)
                else:
                    errs.append(where + ": command words must be strings")
        kind = string("kind", "scheduled")
        if kind == "service":
            s.kind, s.restart, s.timeout_sec = JobKind.Service, Restart.Always, 0
        elif kind != "scheduled":
            errs.append(where + ": kind must be scheduled or service")
        restart = string("restart", "")
        if restart:
            try:
                s.restart = Restart(restart)
            except ValueError:
                errs.append(where + ": restart must be never, on_failure or always")
        if isinstance(j.get("days"), list):
            s.days = DayRule.List
            for d in j["days"]:
                if isinstance(d, str) and d in _DAYS:
                    s.weekdays.add(_DAYS[d])
                else:
                    errs.append(where + ": days: not a day name")
        else:
            days = string("days", "trading")
            if days in ("trading", "weekdays", "daily", "before_trading"):
                s.days = DayRule(days)
            else:
                errs.append(where + ": days must be trading, weekdays, daily, before_trading or a list of day names")
        if "at" in j:
            if not isinstance(j["at"], list):
                errs.append(where + ": at must be a list")
            else:
                for a in j["at"]:
                    if not isinstance(a, str) or resolve_anchor(a, probe) < 0:
                        errs.append(where + ": at: not a time (" + json_io.dumps(a) + ")")
                    else:
                        s.at.append(a)
        s.every_min = num("every_min", s.every_min, 1, 1440)
        s.from_ = string("from", s.from_)
        s.to = string("to", s.to)
        if s.from_ and resolve_anchor(s.from_, probe) < 0:
            errs.append(where + ": from: not a time")
        if s.to and resolve_anchor(s.to, probe) < 0:
            errs.append(where + ": to: not a time")
        s.timeout_sec = num("timeout_sec", s.timeout_sec, 0, 86400)
        s.catchup_min = num("catchup_min", s.catchup_min, 0, 120)
        if s.kind == JobKind.Scheduled:   # A415: a job that runs once a day must not fail three days before it is told
            every = JobSpec(kind=s.kind, days=DayRule.Daily, at=list(s.at), every_min=s.every_min, from_=s.from_, to=s.to)
            n = len(fire_minutes(every, probe))
            s.fail_alert_after = 1 if n <= 2 else 2 if n <= 8 else 3
        s.fail_alert_after = num("fail_alert_after", s.fail_alert_after, 1, 1000)
        s.clear_after = num("clear_after", s.clear_after, 1, 1000)
        if "survive_restart" in j:
            if not isinstance(j["survive_restart"], bool):
                errs.append(where + ": survive_restart must be true or false")
            elif s.kind == JobKind.Service:
                errs.append(where + ": survive_restart is for scheduled jobs")
            else:
                s.survive_restart = j["survive_restart"]
        s.heartbeat_file = string("heartbeat_file", s.heartbeat_file)
        s.stale_sec = num("stale_sec", s.stale_sec, 1, 86400)
        if s.heartbeat_file and (s.heartbeat_file[0] == "/" or ".." in s.heartbeat_file):
            errs.append(where + ": heartbeat_file must be a path under $OSA_PUBLIC_DATA (relative, no ..)")
        if (not s.heartbeat_file) != (s.stale_sec == 0):
            errs.append(where + ": heartbeat_file and stale_sec go together")
        if s.heartbeat_file and kind != "service":
            errs.append(where + ": heartbeat_file is for services")
        if "wake_on" in j:   # A250: the news bus wakes
            if not isinstance(j["wake_on"], list):
                errs.append(where + ": wake_on must be a list")
            else:
                for w in j["wake_on"]:
                    if not isinstance(w, str) or w not in _WAKE_WORDS:
                        errs.append(where + ": wake_on: one of news_strong, news, spike, halt, gap_plan, macro, owner, any")
                    else:
                        s.wake_on.add(w)
            if s.wake_on and kind == "service":
                errs.append(where + ": wake_on is for scheduled jobs")
        s.wake_gap_min = num("wake_gap_min", s.wake_gap_min, 1, 1440)
        s.wake_closed_max_h = num("wake_closed_max_h", s.wake_closed_max_h, 0, 336)   # A273
        s.wake_from = string("wake_from", s.wake_from)
        s.wake_to = string("wake_to", s.wake_to)
        if resolve_anchor(s.wake_from, probe) < 0 or resolve_anchor(s.wake_to, probe) < 0:
            errs.append(where + ": wake_from / wake_to must be HH:MM or an anchor")
        if "enabled" in j:
            if isinstance(j["enabled"], bool):
                s.enabled = j["enabled"]
            else:
                errs.append(where + ": enabled must be true or false")
        s.not_in_build = string("not_in_build", s.not_in_build)
        if "not_in_build" in j and not s.not_in_build.strip():
            errs.append(where + ": not_in_build must say why")
        if s.not_in_build and s.enabled:
            errs.append(where + ": not in this build (" + s.not_in_build + "): it must stay enabled false")
        if s.kind == JobKind.Scheduled and not s.at and s.every_min == 0:
            errs.append(where + ": a scheduled job needs at or every_min")
        if s.kind == JobKind.Service and (s.at or s.every_min):
            errs.append(where + ": a service has no at / every_min")
        out.append(s)
    return out, errs


@dataclass
class JobAction:
    job: str
    action: str      # start | skip_running | missed | wake (A250: start, not a slot) | covered
    detail: str
    minute: int = -1


_WAKE_MAX_AGE_SEC = 600   # the old OSA: an event over 10 minutes old wakes nothing


@dataclass
class WakeEvent:
    """A250: a news bus event as the scheduler sees it: its time and the wake_on words it matches."""
    time: int = 0
    fresh: int = 0                                  # A273: when it reaches the jobs (news_fresh_from(time))
    matches: set = field(default_factory=set)       # e.g. {"any", "news", "news_strong"}
    detail: str = ""                                # "news up_lot ACME: <title>"


def wake_event_of(b):
    """The wake_on words of a bus line (news/bus/events.jsonl): kind news -> "news" (+ "news_strong" when its rating is
    explode, up_lot, down_lot or dumped); spike, halt, gap_plan, macro by kind; an event the owner sent "owner" (A475);
    every event "any"."""
    e = WakeEvent()
    if not isinstance(b, dict):
        return e
    ts = b.get("ts")
    ts_ok = isinstance(ts, (int, float)) and not isinstance(ts, bool)
    if ts_ok:
        e.time = int(ts)
    kind = b.get("kind") if isinstance(b.get("kind"), str) else ""
    rating = b.get("rating") if isinstance(b.get("rating"), str) else ""
    if not ts_ok or not kind:
        return e
    e.fresh = cal.news_fresh_from(e.time)   # A273
    e.matches.add("any")
    if kind == "news":
        e.matches.add("news")
        if rating in ("explode", "up_lot", "down_lot", "dumped"):
            e.matches.add("news_strong")
    elif kind in ("spike", "halt", "gap_plan", "macro"):
        e.matches.add(kind)
    if b.get("source") == "owner":
        e.matches.add("owner")   # A475
    syms = ",".join(x for x in b.get("symbols", []) if isinstance(x, str)) if isinstance(b.get("symbols"), list) else ""
    title = b.get("title") if isinstance(b.get("title"), str) else ""
    title = title.encode("utf-8")[:80].decode("utf-8", "ignore")
    e.detail = kind + (" " + rating if rating else "") + (" " + syms if syms else "") + (": " + title if title else "")
    e.detail = e.detail.replace("\n", " ").replace("\r", " ")
    return e


def _times_of(j):
    return "%d|%s|%d|%s|%s|%s" % (list(DayRule).index(j.days), "".join(str(w) for w in sorted(j.weekdays)),
                                  j.every_min, j.from_, j.to, "".join(a + "," for a in j.at))


class _Quick:
    """A415: a service that keeps ending soon after its start waits before the next one (3 at once, then 5 s doubling
    to 5 minutes); a run of 10 minutes clears it."""

    def __init__(self):
        self.started = self.next = self.ends = 0
        self.up = False


class Scheduler:
    """The pure scheduling logic (no processes): tests drive it with any clock."""

    def __init__(self):
        self._jobs = []
        self._done = {}             # job -> {(day number, minute)} handled
        self._last = {}             # job -> the last (day number, minute) handled (A204)
        self._changed = False
        self._known = False         # an earlier look or a restored record: a job without one is new (A432)
        self._off = set()           # jobs seen disabled
        self._times = {}            # each job's times as last set (set_jobs)
        self._service_started = set()
        self._quick = {}
        self._wake_wait = {}        # A250: the newest waiting event per job
        self._wake_last = {}        # the last wake run's start per job
        self._wake_running = set()  # the jobs whose current run is a wake run

    def set_jobs(self, jobs):
        """A job whose times changed (at, every_min, from, to, days) is taken as switched on now (A432): a slot moved to
        an earlier time that has passed is not "missed"."""
        for j in jobs:
            t = _times_of(j)
            if j.name in self._times and self._times[j.name] != t:
                self._off.add(j.name)
            self._times[j.name] = t
        self._jobs = list(jobs)

    def jobs(self):
        return self._jobs

    def wake(self, e):
        """A250: a news bus event; the jobs whose wake_on it matches run on a later tick."""
        for j in self._jobs:
            if not j.enabled or j.kind != JobKind.Scheduled or not j.wake_on:
                continue
            if not any(w in e.matches for w in j.wake_on):
                continue
            if e.fresh > e.time and (j.wake_closed_max_h <= 0 or e.fresh - e.time > j.wake_closed_max_h * 3600):
                continue   # A273: closed-market news not queued for this job, or too old by the next session's start
            cur = self._wake_wait.get(j.name)
            if cur is None or cur.time <= e.time:
                self._wake_wait[j.name] = e   # the newest event waits

    def done_state(self):
        """A204: the last slot handled per job, {"schema": "scheduler_done/1", "jobs": {"<job>": [day number, minute]}}."""
        return {"schema": "scheduler_done/1", "jobs": {k: [v[0], v[1]] for k, v in self._last.items()}}

    def restore_done(self, state):
        """Takes done_state back after a restart (a bad or missing record: nothing restored)."""
        if not isinstance(state, dict) or state.get("schema") != "scheduler_done/1" or not isinstance(state.get("jobs"), dict):
            return
        for k, v in state["jobs"].items():
            if not isinstance(v, list) or len(v) != 2 or not _is_int(v[0]) or not _is_int(v[1]):
                continue
            p = (v[0], v[1])
            if p > self._last.get(k, (0, 0)):
                self._last[k] = p
            self._known = True

    def done_changed(self):
        c, self._changed = self._changed, False
        return c

    @staticmethod
    def _started_this_tick(out, job):
        return any(a.job == job and a.action == "start" for a in out)

    def tick(self, now, running, last_exit):
        """What to do at `now`. running(name): the job has a live process. last_exit(name): -1 never ran / running,
        else the exit status of its last run (services' restart policy)."""
        out = []
        et = cal.to_et(now)
        dayno = cal.days_from_civil(et.date)
        for j in self._jobs:
            if not j.enabled:
                self._off.add(j.name)
                self._wake_wait.pop(j.name, None)
                continue
            # A250: the wake run that ended is a wake run no more
            if j.name in self._wake_running and not running(j.name):
                self._wake_running.discard(j.name)
            if j.kind == JobKind.Service:
                q = self._quick.setdefault(j.name, _Quick())
                if running(j.name):
                    if not q.up:
                        q.started = now
                    q.up = True
                    if now - q.started >= 600:
                        q.ends = 0
                    continue
                first = j.name not in self._service_started
                ex = last_exit(j.name)
                go = first or j.restart == Restart.Always or (j.restart == Restart.OnFailure and ex != 0)
                if q.up:   # it ended since the last look
                    q.up = False
                    q.ends += 1
                    q.next = now if q.ends <= 3 else now + min(300, 5 << min(q.ends - 4, 6))
                if not first and now < q.next:
                    continue
                if go:
                    self._service_started.add(j.name)
                    q.up = True   # also for one that ends before the next look: that is the one that must back off
                    q.started = now
                    out.append(JobAction(j.name, "start", "service" if first else "restart (exit %d)" % ex, et.minute))
                continue
            done = self._done.setdefault(j.name, set())
            # A432: a job added or switched on while the others are known has no slots before this moment
            was_off = j.name in self._off
            self._off.discard(j.name)
            if was_off or j.name not in self._last:
                frm = (dayno, et.minute - j.catchup_min - 1)
                if self._known and (j.name not in self._last or self._last[j.name] < frm):
                    self._last[j.name] = frm
                    self._changed = True
            fm = fire_minutes(j, et.date)
            for m in fm:
                if m > et.minute:
                    break
                if (dayno, m) in done:
                    continue
                done.add((dayno, m))
                # A204: handled before a restart (the record names a later or the same slot): not reported again
                if j.name in self._last and (dayno, m) <= self._last[j.name]:
                    continue
                self._last[j.name] = (dayno, m)
                self._changed = True
                # the spring-forward hour (02:00-02:59 does not exist that day): run once, at 03:00, never "missed"
                if cal.to_et(cal.from_et(et.date, m)).minute != m:
                    eff = 3 * 60
                    if eff in fm:
                        continue   # its own 03:00 slot does the run
                    if et.minute - eff > j.catchup_min:
                        out.append(JobAction(j.name, "missed", "due " + cal.hhmm(m) +
                                             " (the spring-forward hour; the manager was not running at 03:00)", m))
                    elif not running(j.name) and not self._started_this_tick(out, j.name):
                        out.append(JobAction(j.name, "start", "due " + cal.hhmm(m) + " (the spring-forward hour: run at 03:00)", m))
                        self._wake_wait.pop(j.name, None)
                        self._wake_running.discard(j.name)
                    continue
                if et.minute - m > j.catchup_min:
                    out.append(JobAction(j.name, "missed", "due " + cal.hhmm(m) + " (the manager was not running)", m))
                elif running(j.name) and j.name in self._wake_running:   # A250: the wake run does the slot's work
                    out.append(JobAction(j.name, "covered", "due " + cal.hhmm(m) + ": the wake run in progress does it", m))
                elif running(j.name):
                    out.append(JobAction(j.name, "skip_running", "due " + cal.hhmm(m) + ": the last run is still going", m))
                else:
                    out.append(JobAction(j.name, "start", "due " + cal.hhmm(m), m))
                    self._wake_wait.pop(j.name, None)   # A250: the slot's run sees the event too
                    self._wake_running.discard(j.name)
            # A250: a waiting news wake (never a slot: done and last are not touched)
            w = self._wake_wait.get(j.name)
            if w is not None:
                fresh = max(w.fresh, w.time)
                if fresh > w.time:   # A273: closed-market news reaches the job at its wake_from of that day
                    fd = cal.to_et(fresh).date
                    wf = resolve_anchor(j.wake_from, fd)
                    if wf > 0:
                        fresh = max(fresh, cal.from_et(fd, wf))
                if now < fresh:
                    pass   # A273: queued until then
                elif now - fresh > _WAKE_MAX_AGE_SEC or not day_matches(j, et.date):
                    del self._wake_wait[j.name]
                elif not running(j.name) and not self._started_this_tick(out, j.name):
                    frm, to = resolve_anchor(j.wake_from, et.date), resolve_anchor(j.wake_to, et.date)
                    lw = self._wake_last.get(j.name)
                    gap_ok = lw is None or now - lw >= j.wake_gap_min * 60
                    if et.minute < frm or et.minute >= to:
                        del self._wake_wait[j.name]
                    elif gap_ok:
                        out.append(JobAction(j.name, "wake", "asked: " + w.detail, et.minute))
                        self._wake_last[j.name] = now
                        self._wake_running.add(j.name)
                        del self._wake_wait[j.name]
            if j.name not in self._last:   # the first look of all: nothing was due yet
                self._last[j.name] = (dayno, et.minute)
                self._changed = True
            for k in [k for k in done if k[0] < dayno - 1]:   # forget old days
                done.discard(k)
        self._known = True
        return out


class JobFile:
    """The job file, re-read each cycle (content hash): a good change applies, a bad file keeps the last good list."""

    def __init__(self, path):
        self.path = path
        self._error = ""
        self._seen = 0
        self._good = 0

    def error(self):
        return self._error

    def reload(self, jobs):
        """-> (changed, why). On a change `jobs` (a list) is replaced in place; why = the refusal when bad."""
        try:
            with open(self.path, "rb") as f:
                data = f.read()
        except OSError:
            self._error = "cannot read " + self.path
            return False, self._error
        h = content_hash(data)
        if h == self._seen:
            return False, self._error
        self._seen = h
        if h == self._good:
            self._error = ""
            return False, ""
        try:
            j = strict_loads(data.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            j = None
        if j is None:
            nxt, errs = [], ["jobs.json is not valid JSON"]
        else:
            nxt, errs = load_jobs(j)
        if errs:
            self._error = "; ".join(errs)
            return False, self._error + " (keeps the last good job list)"
        self._error = ""
        self._good = h
        jobs[:] = nxt
        return True, ""


class ProcessRunner:
    """Runs jobs as child processes, output to <log_dir>/<name>.log, a run past its timeout stopped (terminate, then
    kill 10 s later). The public twin starts no process itself: `spawn(argv, log_path, cwd)` comes from the caller
    and returns a handle with poll() -> None while running else the exit status (128 + signal when killed),
    terminate() and kill(). Without spawn every start is refused with NO_PROCESS."""

    def __init__(self, log_dir, cwd="", spawn=None):
        self.log_dir = log_dir
        self.cwd = cwd
        self._spawn = spawn
        self._procs = {}     # name -> dict(handle, started, timeout, termed, term_at)
        self._exits = {}
        self._reaped = []

    def start(self, j, now):
        """-> (ok, why)."""
        if j.not_in_build:
            return False, "refused: " + j.name + " is not in this build (" + j.not_in_build + ")"
        if j.name in self._procs:
            return False, "still running"
        if self._spawn is None:
            return False, NO_PROCESS
        log = os.path.join(self.log_dir, j.name + ".log")
        if not json_io.write_allowed(log):
            return False, "refused: the log folder is outside the twin's data folder"
        try:
            os.makedirs(self.log_dir, exist_ok=True)
            h = self._spawn(list(j.command), log, self.cwd)
        except OSError as e:
            return False, "spawn: " + str(e)
        self._procs[j.name] = {"h": h, "started": now, "timeout": j.timeout_sec, "termed": False, "term_at": 0,
                               "survives": j.survive_restart}
        self._exits.pop(j.name, None)
        return True, ""

    def running(self, name):
        return name in self._procs

    def last_exit(self, name):
        return self._exits.get(name, -1)

    def started(self, name):
        p = self._procs.get(name)
        return p["started"] if p else 0

    def reaped(self):
        """The runs the last poll() reaped: [(name, exit status)]."""
        return self._reaped

    def terminate(self, name, now):
        p = self._procs.get(name)
        if p is None:
            return False
        if not p["termed"]:
            p["h"].terminate()
            p["termed"], p["term_at"] = True, now
        return True

    def poll(self, now):
        """Reap finished runs and stop runs past their timeout; returns "name: exit N" / "name: timeout" notes."""
        notes = []
        self._reaped = []
        for name in list(self._procs):
            p = self._procs[name]
            code = p["h"].poll()
            if code is not None:
                self._exits[name] = code
                self._reaped.append((name, code))
                notes.append("%s: exit %d%s" % (name, code, " (stopped at its timeout)" if p["termed"] else ""))
                del self._procs[name]
                continue
            if p["timeout"] > 0 and not p["termed"] and now - p["started"] >= p["timeout"]:
                p["h"].terminate()
                p["termed"], p["term_at"] = True, now
                notes.append("%s: timeout after %d s" % (name, p["timeout"]))
            elif p["termed"] and now - p["term_at"] >= 10:
                p["h"].kill()
        return notes

    def stop_all(self):
        """Stops every run but a survive_restart one (A416: the engine's next manager takes it over; the twin, which
        starts no process of its own, only leaves it alone)."""
        stop = {n: p for n, p in self._procs.items() if not p.get("survives")}
        for p in stop.values():
            p["h"].terminate()
        for p in stop.values():
            if p["h"].poll() is None:
                p["h"].kill()
        for n in stop:
            del self._procs[n]
