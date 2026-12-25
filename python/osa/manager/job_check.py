# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""`osa jobs check` (CHANGELOG A419): did the day's jobs run when jobs.json says they should, and are the SIP lists
fresh? The failure counts (health.py) only see a run that ended badly; a job that was never started, or that is
skipped all day because its last run hangs, left no trace anywhere.
It reads files only: etc/jobs.json, the manager's log (also the rotated ones of the day), the lists, the manager's
status. It writes var/job_check/<day>.json (job_check/1) and .txt, and raises
  job_check:<job>   warn: due and never started, skipped more often than run, or skipped while its run was past
                    its timeout_sec (stuck). A slot skipped while the job's own run is still inside its timeout is
                    counted (overlap) but is no failure: a poll that outlasts its 1-minute slot is busy, not broken
  list_stale:<list> warn: the session's SIP list or the gainers scan is over 15 minutes old (missing: the same)
each once while it lasts (the last file says what was told). Failed runs are not raised again: job_fail_streak has
them. A port of the engine's job_check.cpp."""
import gzip
import os
from dataclasses import dataclass

from osa.calendar import market as cal
from osa.core import json_io
from osa.manager.alerts import AlertLog
from osa.manager.health import HealthFile, HealthSettings
from osa.manager.scheduler import JobKind, fire_minutes, load_jobs

JOB_SLACK_MIN = 3     # a slot counts as due this long after its minute
LIST_STALE_MIN = 15   # the old OSA's limit
LIST_GRACE_MIN = 12   # after a session's start
STUCK_SLACK_SEC = 60  # a skip this long past the run's timeout_sec: the timeout stop did not end it
JOB_CHECK_NAME = "job_check"   # the check's own job: its exit 1 means other rows failed

# Overlap: a slot skipped while the job's own run, started at a known time, was still inside its timeout_sec: the job
# is busy, not failing (a poll that outlasts its 1-minute slot). Stuck: skipped while that run was past its timeout
# (+ STUCK_SLACK_SEC): the manager's timeout stop did not end it. Skipped: the run's start is not in the log (a manager
# restart adopted it), judged as before by how many and how long in a row.
NONE, MISSED, OVERLAP, SKIPPED, STUCK, RAN = 0, 1, 2, 3, 4, 5


@dataclass
class JobDay:
    job: str = ""
    verdict: str = ""   # PASS | WARN | FAIL
    text: str = ""
    due: int = 0
    ran: int = 0
    ok: int = 0
    failed: int = 0
    skipped: int = 0
    missed: int = 0
    silent: int = 0
    before_change: int = 0
    last_exit: int = -1
    overlap: int = 0      # skipped while the job's own run (start in the log) was inside its timeout: not a failure
    stuck: int = 0        # skipped while that run was past its timeout: FAIL and job_check:<job>
    alert: bool = False   # not run / skipped: raise job_check:<job>


def _mtime(p):
    try:
        return int(os.stat(p).st_mtime)
    except OSError:
        return 0


def _due_of(s):
    """"... due HH:MM ..." -> the minute, -1 none."""
    p = s.find("due ")
    return -1 if p < 0 or len(s) < p + 9 else cal.parse_hhmm(s[p + 4:p + 9])


def _slots_text(v):
    t = ", ".join(cal.hhmm(m) for m in v[:4])
    return t + " and %d more" % (len(v) - 4) if len(v) > 4 else t


def _atoi(s):
    """C atoi: the leading whole number, 0 when there is none."""
    s = s.lstrip()
    i = 1 if s[:1] in "+-" else 0
    while i < len(s) and s[i].isdigit():
        i += 1
    try:
        return int(s[:i])
    except ValueError:
        return 0


class _Seen:
    def __init__(self):
        self.slots = {}
        self.ok = self.failed = 0
        self.last = -1
        self.open = False
        self.open_since = 0   # the open run's start from its "started" line; 0 unknown

    def mark(self, what, m):
        d = _due_of(what)
        if d >= 0:
            self.slots[d] = max(self.slots.get(d, NONE), m)


def check_job_day(jobs, log, day, now, changed):
    """The day's job lines of the manager's log -> one JobDay per enabled scheduled job with a slot due by `now`.
    changed: the time jobs.json was last changed: a job with no line before it may not have been in the list then."""
    seen = {}
    timeout_of = {j.name: j.timeout_sec for j in jobs}
    for l in log:   # 2026-12-23T02:25:02 job NAME: started (due 02:25)
        if len(l) < 25 or l[19:24] != " job ":
            continue
        c = l.find(": ", 24)
        if c < 0:
            continue
        what, name = l[c + 2:], l[24:c]
        s = seen.setdefault(name, _Seen())
        lm = cal.parse_hhmm(l[11:16])
        lt = 0 if lm is None or lm < 0 else cal.from_et(day, lm) + _atoi(l[17:])
        if what.startswith("started (asked"):   # A250: a wake run is no slot (its text may say "due")
            s.open = True
            s.open_since = lt
        elif what.startswith("started"):
            s.mark(what, RAN)
            s.open = True
            s.open_since = lt
        elif what.startswith("covered"):        # A250: a slot the wake run in progress did
            s.mark(what, RAN)
        elif what.startswith("skip_running"):
            limit = timeout_of.get(name, 0)
            if not s.open or s.open_since == 0 or lt == 0 or lt < s.open_since:
                s.mark(what, SKIPPED)
            elif limit > 0 and lt - s.open_since > limit + STUCK_SLACK_SEC:
                s.mark(what, STUCK)
            else:
                s.mark(what, OVERLAP)
        elif what.startswith("missed"):
            s.mark(what, MISSED)
        elif what.startswith("exit "):
            s.last = _atoi(what[5:])
            s.open = False
            s.open_since = 0
            # the check's own exit 1 only says other rows failed (each is its own row): not a failure of the check
            # itself. Its exit 2 (jobs.json or the log unreadable) still is.
            if s.last == 0 or (name == JOB_CHECK_NAME and s.last == 1):
                s.ok += 1
            else:
                s.failed += 1
    out = []
    for j in jobs:
        if not j.enabled or j.kind != JobKind.Scheduled:
            continue
        r = JobDay(job=j.name)
        s = seen.setdefault(j.name, _Seen())
        gone, stuck_at = [], []
        in_a_row = longest = 0   # skipped slots whose run's start is unknown
        first_slot = min(s.slots) if s.slots else None
        for m in fire_minutes(j, day):
            if cal.from_et(day, m) + JOB_SLACK_MIN * 60 > now:
                break
            r.due += 1
            k = s.slots.get(m, NONE)
            in_a_row = in_a_row + 1 if k == SKIPPED else 0
            longest = max(longest, in_a_row)
            if k == RAN:
                r.ran += 1
            elif k == OVERLAP:
                r.overlap += 1
            elif k == SKIPPED:
                r.skipped += 1
            elif k == STUCK:
                r.stuck += 1
                stuck_at.append(m)
            elif k == MISSED:
                r.missed += 1
                gone.append(m)
            elif cal.from_et(day, m) < changed and (first_slot is None or first_slot > m):
                r.before_change += 1
            else:
                r.silent += 1
                gone.append(m)
        if r.due == 0:
            continue
        r.ok, r.failed, r.last_exit = s.ok, s.failed, s.last
        rare = r.due <= 8
        not_run = r.missed + r.silent
        often = not_run >= 3 and not_run * 5 > r.due
        # a run that hangs skips slot after slot. A job that takes longer than its interval skips every other one
        stuck = r.stuck > 0 or (r.due >= 5 and (longest * 2 > r.due or longest >= 30))
        parts = []
        if gone:
            parts.append("%d of %d not run (%s)" % (len(gone), r.due, _slots_text(gone)))
        if r.stuck:
            parts.append("%d skipped while its run was past its %d s timeout (%s)" % (r.stuck, j.timeout_sec,
                                                                                   _slots_text(stuck_at)))
        if r.skipped:
            parts.append("%d skipped, the run before still going" % r.skipped)
        if r.overlap:
            parts.append("%d skipped while its own run was still going, within its timeout (not a failure)" % r.overlap)
        if r.failed:
            parts.append("%d failed, last exit %d" % (r.failed, r.last_exit))
        if r.before_change:
            parts.append("%d due before the job list last changed" % r.before_change)
        if s.open:
            parts.append("running now")
        if ((not_run > 0 and (rare or often)) or stuck or
                (rare and r.failed > 0 and r.last_exit != 0 and not (j.name == JOB_CHECK_NAME and r.last_exit == 1))):
            r.verdict = "FAIL"
        elif not_run or r.skipped * 10 > r.due or r.failed or r.before_change:
            r.verdict = "WARN"
        else:
            r.verdict = "PASS"
        r.alert = r.verdict == "FAIL" and (stuck or (r.silent > 0 and (rare or often)))   # missed: jobs_missed told it
        r.text = "; ".join(parts) if parts else "%d of %d run" % (r.ran, r.due)
        out.append(r)
    return out


def stale_lists(osa_root, now):
    """The session's lists at now: name -> what is wrong. Empty outside the sessions and in a session's first 12
    minutes."""
    out = {}
    et = cal.to_et(now)
    s = cal.session_at(now)
    if s == cal.Session.Closed:
        return out
    start = 240 if s == cal.Session.Pre else 570 if s == cal.Session.Regular else cal.close_minute(et.date)
    if et.minute < start + LIST_GRACE_MIN:
        return out
    sip = osa_root + "/screeners/sip/"
    name = "pre" if s == cal.Session.Pre else "regular" if s == cal.Session.Regular else "post"
    for key, path in (("sip_" + name, sip + "reports/sip_daytrade_top10_" + name + ".csv"),
                      ("gainers", sip + "gainers/alpaca_gainers.json")):
        t = _mtime(path)
        f = os.path.basename(path)
        if t == 0:
            out[key] = f + " is missing"
        elif now - t > LIST_STALE_MIN * 60:
            out[key] = "%s is %d minutes old (limit %d)" % (f, (now - t) // 60, LIST_STALE_MIN)
    return out


def manager_log_of(prod_data, day):
    """The manager log's lines of a day: logs/osa_manager.log and logs/old/osa_manager.log.<day>.gz, <day + 1>.gz."""
    out = []
    d = cal.iso(day)
    nxt = cal.iso(cal.civil_from_days(cal.days_from_civil(day) + 1))
    old = prod_data + "/logs/old/osa_manager.log."
    for p in (old + d + ".gz", old + nxt + ".gz", prod_data + "/logs/osa_manager.log"):
        try:
            with open(p, "rb") as f:
                head = f.read(2)
            opener = gzip.open if head == b"\x1f\x8b" else open   # gzread reads plain files too
            with opener(p, "rb") as f:
                data = f.read()
        except (OSError, EOFError):
            continue
        lines = data.decode("utf-8", "surrogateescape").split("\n")
        for line in lines[:-1]:   # a last line with no newline is not read (the engine's gzgets loop)
            if line[:10] == d:
                out.append(line)
    return out


@dataclass
class JobCheckOptions:
    prod_data: str = ""
    osa_root: str = ""   # where the services write
    now: int = 0
    day: str = ""        # "": today, before 04:00 yesterday
    lists_only: bool = False
    print_only: bool = False


def run_job_check(o, out):
    """exit 0 nothing wrong (WARN rows allowed), 1 a FAIL row or a stale list, 2 jobs.json or the log can't be read."""
    et = cal.to_et(o.now)
    day = et.date
    if o.day:
        day = cal.parse_date(o.day)
        if day is None:
            out.write("jobs check: not a day: %s\n" % o.day)
            return 2
    elif et.minute < 240 and not o.lists_only:
        day = cal.civil_from_days(cal.days_from_civil(day) - 1)
    d = o.prod_data + "/var/job_check"
    iso = cal.iso(day)
    report = {"schema": "job_check/1", "time": cal.et_iso(o.now), "day": iso, "jobs": [], "lists": {}}
    tell = {}   # alert key -> text
    fails = warns = passes = 0
    txt = []
    if not o.lists_only:
        jp = o.prod_data + "/etc/jobs.json"
        file, why = json_io.read_json(jp)
        jobs, errs = load_jobs(file) if file is not None else ([], [])
        if file is None or errs:
            out.write("jobs check: %s: %s\n" % (jp, errs[0] if errs else why))
            return 2
        log = manager_log_of(o.prod_data, day)
        if not log:
            txt.append("FAIL  the manager wrote no log line on %s\n" % iso)
            fails += 1
        for r in check_job_day(jobs, log, day, o.now, _mtime(jp)):
            report["jobs"].append({"job": r.job, "verdict": r.verdict, "text": r.text, "due": r.due, "ran": r.ran,
                                   "ok": r.ok, "failed": r.failed, "skipped": r.skipped, "overlap": r.overlap,
                                   "stuck": r.stuck, "missed": r.missed, "silent": r.silent})
            if r.verdict == "PASS":
                passes += 1
                continue
            if r.verdict == "FAIL":
                fails += 1
            else:
                warns += 1
            txt.append("%s  %s: %s\n" % (r.verdict, r.job, r.text))
            if r.alert:
                tell["job_check:" + r.job] = "%s job %s: %s" % (iso, r.job, r.text)
    if day == et.date:
        for k, v in sorted(stale_lists(o.osa_root, o.now).items()):
            report["lists"][k] = v
            tell["list_stale:" + k] = v
            txt.append("FAIL  list %s: %s\n" % (k, v))
            fails += 1
    txt.append("%s%s: %d PASS, %d WARN, %d FAIL\n" % ("lists " if o.lists_only else "jobs ", iso, passes, warns, fails))
    text = "".join(txt)
    out.write(text)
    if o.print_only:
        return 1 if fails else 0
    # what is told once while it lasts: told.json holds the keys now wrong; one that clears is told again when back
    tp = d + "/told.json"
    told, _ = json_io.read_json(tp)
    if not isinstance(told, dict):
        told = {}
    keep = {}
    _, hs = HealthFile(o.prod_data + "/etc/health.json").reload(HealthSettings())
    alerts = AlertLog(o.prod_data + "/var/alerts.jsonl", hs.alert_daily_cap)
    alerts.set_source("osa_jobs_check")
    for k in sorted(tell):
        mark = iso if k.startswith("job_check:") else "now"
        if told.get(k) != mark:
            alerts.raise_(k, "warn", tell[k], o.now)
        keep[k] = mark
    for k, v in told.items():   # the other kind of check knows nothing about these
        if o.lists_only and k.startswith("job_check:"):
            keep[k] = v
    os.makedirs(d, exist_ok=True)
    json_io.atomic_write(tp, json_io.dumps(keep) + "\n")
    if not o.lists_only:
        json_io.atomic_write(d + "/" + iso + ".json", json_io.dump1(report) + "\n")
        json_io.atomic_write(d + "/" + iso + ".txt", text)
    return 1 if fails else 0
