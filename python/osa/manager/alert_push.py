# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""alert_push: `osa alerts push`, the FAIL alerts of the one alert path ($OSA_PUBLIC_DATA/var/alerts.jsonl)
handed to the phone sender; the twin of the engine's osa_prod/cpp/src/manager/alert_push.cpp (docs/health.md
"Phone alerts").

What is pushed (the severity filter): every alert of level "error" (provider_fallback, provider_down,
provider_failed, feeds_paid_disabled, feed_probe, ready_fail, stop_failed, ...: the filter is the level, not a list
of kinds); the warnings that a part of OSA has stopped working (A412: job_fail_streak, service_stale,
core_all_refused, jobs_missed, live, trade_report, job_check, list_stale), at normal priority; and the scorecard's
red alerts (red_day, red_days_3, red_week, review_core). Any other WARN stays in the file.

De-duplication and throttle: a key pushed in the last 30 minutes is quiet (logged, not pushed); at most 10 pushes an
hour, the rest counted and the next push says how many were held back (no push within the hour: one summary push
names them as soon as there is room, A413); an alert older than 120 minutes when read is logged, not pushed; a send
that failed is tried again after 1, 2, 4, 8, 16 and 32 minutes (A413), then given up.

The message: "OSA <host>: <LABEL> <HH:MM>: <alert text>", at most 250 characters, printable ASCII on one line.
Priority 1, 0 for red_day and the stopped-working warnings.

The switch: etc/notify.json "alerts_push", false when missing. Off: every alert that would be pushed is logged
"would push" and the read position still moves on.

The twin makes no network call and starts no process: its sender (OutboxAlertSender) appends each push as one JSON
line {"kind": "alert_push", "priority", "text"} to $OSA_PUBLIC_DATA/var/notify_outbox.jsonl, for any delivery
program the user runs on their own. Files: the read position and de-dup state var/alert_push/state.json (flock'ed:
one run at a time); the log logs/alert_push.log.

Exit: 0 done, 1 a send failed / etc/notify.json refused, 3 another run holds the lock."""
import fcntl
import json
import os

from osa.calendar import market as cal
from osa.core import json_io
from osa.manager.notify import OUTBOX

QUIET_MIN = 30
MAX_PER_HOUR = 10
MAX_AGE_MIN = 120
TRIES = 7   # a failed send is tried this many times in all, over about an hour (A413)
MAX_CHARS = 250

SCORECARD_KINDS = ("red_day", "red_days_3", "red_week", "review_core")
# A412: warnings that say a part of OSA has stopped working (as WARNs they reached only the alerts file)
STOPPED_KINDS = ("job_fail_streak", "service_stale", "core_all_refused", "jobs_missed", "live", "trade_report",
                 "job_check", "list_stale")


def _kind_of(key):
    return key.split(":", 1)[0]


def _one_line(s):
    o = []
    for c in s:
        if c in "\n\t\r":
            c = " "
        elif ord(c) < 32 or ord(c) > 126:
            continue
        if c == " " and (not o or o[-1] == " "):
            continue
        o.append(c)
    return "".join(o).rstrip(" ")


def _short_host():
    # the host name from uname (no socket module: network modules live only in osa.data.feeds)
    try:
        return os.uname().nodename.split(".", 1)[0] or "host"
    except (AttributeError, OSError):
        return "host"


def _label_of(kind):
    return {"provider_fallback": "FEED FALLBACK FAIL", "provider_down": "FEED DOWN FAIL",
            "provider_failed": "FEED SOURCE FAIL", "feeds_paid_disabled": "PAID FEEDS DISABLED FAIL",
            "feed_probe": "FEED CHECK FAIL", "ready_fail": "READINESS FAIL", "job_fail_streak": "JOB FAILING",
            "service_stale": "SERVICE HUNG", "core_all_refused": "CORE TRADES NOTHING", "jobs_missed": "JOBS MISSED",
            "job_check": "JOB NOT RUN", "list_stale": "LIST STALE", "live": "BROKER",
            "trade_report": "REPORT NOT SENT"}.get(
        kind, "SCORECARD RED" if kind in SCORECARD_KINDS else "FAIL " + kind)


def alert_pushable(rec):
    if not isinstance(rec, dict):
        return False
    if rec.get("level", "") == "error":
        return True
    key = str(rec.get("key", ""))
    kind = _kind_of(key)
    if key == "job_fail_streak:alert_push":   # the push job itself: its own push cannot tell it
        return False
    return kind in SCORECARD_KINDS or (rec.get("level", "") == "warn" and kind in STOPPED_KINDS)


def alert_push_priority(rec):
    kind = _kind_of(str(rec.get("key", "")))
    return 0 if kind == "red_day" or (rec.get("level", "") == "warn" and kind in STOPPED_KINDS) else 1


def alert_push_text(rec, host):
    t = str(rec.get("time", ""))
    hm = t[11:16] if len(t) >= 16 else "--:--"
    s = _one_line("OSA " + host + ": " + _label_of(_kind_of(str(rec.get("key", "")))) + " " + hm + ": " +
                  str(rec.get("text", "")))
    return s[:MAX_CHARS]


class AlertSender:
    def push(self, text, priority):
        """0 sent, 1 not sent, 2 not configured"""
        raise NotImplementedError


class OutboxAlertSender(AlertSender):
    """the twin's sender: one JSON line per push in <prod_data>/var/notify_outbox.jsonl (no network, no process)"""

    def __init__(self, prod_data, clock=None):
        self._path = os.path.join(prod_data, OUTBOX) if prod_data else ""
        self._clock = clock

    def push(self, text, priority):
        if not self._path:
            return 2
        import time as _time
        now = self._clock() if self._clock else int(_time.time())
        ok, _ = json_io.append_jsonl(self._path, {"time": cal.et_iso(now), "kind": "alert_push", "subject": "",
                                                  "priority": priority, "text": text})
        return 0 if ok else 1


class FakeAlertSender(AlertSender):
    def __init__(self, rc=0):
        self.rc = rc
        self.sent = []   # (text, priority)

    def push(self, text, priority):
        self.sent.append((text, priority))
        return self.rc


class AlertPushOptions:
    def __init__(self, prod_data="", now=0, print_only=False, host=""):
        self.prod_data, self.now, self.print_only, self.host = prod_data, now, print_only, host


def _load_state(p):
    s = {"fresh": True, "ino": 0, "off": 0, "last": {}, "last_would": {}, "sent_times": [], "held_back": 0,
         "held_kinds": [], "held_priority": 0, "retry": []}
    j, _ = json_io.read_json(p)
    if not isinstance(j, dict):
        return s
    s["fresh"] = False
    for k in ("ino", "off", "held_back", "held_priority"):
        v = j.get(k, 0)
        s[k] = v if isinstance(v, int) and not isinstance(v, bool) else 0
    for k in ("last", "last_would"):
        if isinstance(j.get(k), dict):
            s[k] = dict(j[k])
    s["sent_times"] = [t for t in j.get("sent_times", []) if isinstance(t, int) and not isinstance(t, bool)]
    if isinstance(j.get("held_kinds"), list):
        s["held_kinds"] = list(j["held_kinds"])
    if isinstance(j.get("retry"), list):
        s["retry"] = list(j["retry"])
    return s


def _state_json(s):
    return {"schema": "alert_push/1", "ino": s["ino"], "off": s["off"], "last": s["last"],
            "last_would": s["last_would"], "sent_times": s["sent_times"], "held_back": s["held_back"],
            "held_kinds": s["held_kinds"], "held_priority": s["held_priority"], "retry": s["retry"]}


def _prune(m, now):
    for k in list(m):
        v = m[k]
        if not isinstance(v, int) or isinstance(v, bool) or now - v > 86400:
            del m[k]


def _quiet(m, key, now):
    v = m.get(key)
    return isinstance(v, int) and not isinstance(v, bool) and now - v < QUIET_MIN * 60


def run_alert_push(o, nc, sender, out):
    alerts = o.prod_data + "/var/alerts.jsonl"
    d = o.prod_data + "/var/alert_push"
    statep = d + "/state.json"
    logp = o.prod_data + "/logs/alert_push.log"
    now = o.now
    host = o.host or _short_host()
    lockp = statep + ".lock"
    if not json_io.write_allowed(lockp):   # the write guard: only the data folder (or the temp folder)
        out.write("alert push: refused: %s is outside the twin's data folder ($OSA_PUBLIC_DATA)\n" % lockp)
        return 1
    try:
        os.makedirs(os.path.dirname(lockp), exist_ok=True)
        lfd = os.open(lockp, os.O_CREAT | os.O_RDWR | os.O_CLOEXEC, 0o644)
    except OSError:
        out.write("alert push: another run holds " + lockp + "\n")
        return 3
    try:
        try:
            fcntl.flock(lfd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            out.write("alert push: another run holds " + lockp + "\n")
            return 3
        return _run_locked(o, nc, sender, out, alerts, statep, logp, now, host)
    finally:
        os.close(lfd)


def _run_locked(o, nc, sender, out, alerts, statep, logp, now, host):
    log_lines = []

    def note(what):
        line = cal.et_iso(now) + " " + what
        if o.print_only:
            out.write(line + "\n")
        else:
            log_lines.append(line)

    on = nc.configured and not nc.error and nc.alerts_push
    rc = 0
    if nc.error:
        note("ERROR " + nc.error + " (nothing is pushed; would push only)")
        out.write("alert push: " + nc.error + "\n")
        rc = 1
    off_why = ("etc/notify.json refused" if nc.error else "no etc/notify.json" if not nc.configured
               else "etc/notify.json alerts_push false")
    st = _load_state(statep)
    _prune(st["last"], now)
    _prune(st["last_would"], now)
    st["sent_times"] = [t for t in st["sent_times"] if now - t < 3600]
    n = dict(new=0, pushed=0, would=0, quiet=0, held=0, old=0, failed=0, skip=0, bad=0)

    def send(key, text, prio):
        """(rc, throttled)"""
        if len(st["sent_times"]) >= MAX_PER_HOUR:
            st["held_back"] += 1
            st["held_priority"] = max(st["held_priority"], prio)
            label = _label_of(_kind_of(key))
            if label not in st["held_kinds"]:   # the labels, for the summary push (A413)
                st["held_kinds"].append(label)
            n["held"] += 1
            note("held back (%d pushes in the last hour) %s: %s" % (MAX_PER_HOUR, key, text))
            return 0, True
        if st["held_back"] > 0:
            tail = " (+%d held back: var/alerts.jsonl)" % st["held_back"]
            if len(text) + len(tail) > MAX_CHARS:
                text = text[:MAX_CHARS - len(tail)]
            text += tail
        r = sender.push(text, prio)
        if r == 0:
            st["last"][key] = now
            st["sent_times"].append(now)
            st["held_back"] = 0
            st["held_kinds"] = []
            st["held_priority"] = 0
            n["pushed"] += 1
            note("sent " + key + ": " + text)
        elif r == 2:
            n["failed"] += 1
            note("ERROR not sent " + key + ": the push is not configured (no sender)")
        else:
            n["failed"] += 1
            note("ERROR not sent %s (sender exit %d)" % (key, r))
        return r, False

    # 1. the sends that failed before
    if not o.print_only:
        keep = []
        for r in st["retry"]:
            if not isinstance(r, dict):
                continue
            key = str(r.get("key", ""))
            if not on:
                note("dropped retry " + key + " (" + off_why + ")")
                continue
            t = r.get("t", 0)
            if now - (t if isinstance(t, int) else 0) > MAX_AGE_MIN * 60:
                note("gave up %s (older than %d min)" % (key, MAX_AGE_MIN))
                continue
            nxt = r.get("next", 0)
            if now < (nxt if isinstance(nxt, int) and not isinstance(nxt, bool) else 0):   # A413: not time yet
                keep.append(r)
                continue
            if len(st["sent_times"]) >= MAX_PER_HOUR:   # it waits, it is not held back
                keep.append(r)
                continue
            x, thr = send(key, str(r.get("text", "")), r.get("priority", 1))
            if x == 0:
                continue
            rc = 1
            tries = (r.get("tries", 1) if isinstance(r.get("tries"), int) else 1) + 1
            r["tries"] = tries
            r["next"] = now + 60 * (1 << min(tries - 1, 5))   # 2, 4, 8, 16, 32 minutes
            if x == 2 or tries >= TRIES:
                note("gave up %s after %d tries" % (key, tries))
            else:
                keep.append(r)
        st["retry"] = keep

    # 2. the alerts written since the last run (complete lines only; a replaced or shorter file from the start)
    try:
        sb = os.stat(alerts)
    except OSError:
        sb = None
    if sb is not None:
        if not st["fresh"] and st["ino"] and (sb.st_ino != st["ino"] or sb.st_size < st["off"]):
            note("var/alerts.jsonl was replaced or cut: read from its start")
            st["off"] = 0
        if st["fresh"] or not st["ino"]:
            st["off"] = 0
        st["ino"] = sb.st_ino
        try:
            with open(alerts, "rb") as fh:
                fh.seek(st["off"])
                buf = fh.read()
        except OSError:
            buf = b""
        end = buf.rfind(b"\n") + 1
        for raw in buf[:end].split(b"\n"):
            line = raw.decode("utf-8", "replace")
            if not line.strip(" \t\r"):
                continue
            try:
                rec = json.loads(line)
            except ValueError:
                rec = None
            if not isinstance(rec, dict):
                n["bad"] += 1
                continue
            n["new"] += 1
            if not alert_pushable(rec):
                n["skip"] += 1
                continue
            key = str(rec.get("key", ""))
            t = cal.parse_time(str(rec.get("time", "")))
            if t is None or now - t > MAX_AGE_MIN * 60:
                n["old"] += 1
                if not st["fresh"]:
                    note("too old to push " + key + " (" + str(rec.get("time", "?")) + ")")
                continue
            text = alert_push_text(rec, host)
            prio = alert_push_priority(rec)
            if not on:
                if _quiet(st["last_would"], key, now):
                    n["quiet"] += 1
                    note("quiet (would push, %d min) %s" % (QUIET_MIN, key))
                    continue
                st["last_would"][key] = now
                n["would"] += 1
                note("would push (" + off_why + ") " + key + ": " + text)
                continue
            if _quiet(st["last"], key, now):
                n["quiet"] += 1
                note("quiet (pushed in the last %d min) %s" % (QUIET_MIN, key))
                continue
            if o.print_only:
                n["would"] += 1
                note("would push " + key + ": " + text)
                continue
            x, thr = send(key, text, prio)
            if thr or x == 0:
                continue
            rc = 1
            if x != 2:
                st["retry"].append({"key": key, "text": text, "priority": prio, "tries": 1, "t": t})
        st["off"] += end
        if st["fresh"] and n["old"]:
            note("first run: %d alerts older than %d min not pushed" % (n["old"], MAX_AGE_MIN))
    st["fresh"] = False

    # 3. A413: alerts held back by the hourly limit, and no push since to say so: one summary as soon as there is room
    if not o.print_only and on and st["held_back"] > 0 and len(st["sent_times"]) < MAX_PER_HOUR:
        what = ", ".join(k for k in st["held_kinds"] if isinstance(k, str))
        text = ("OSA " + host + ": %d alerts held back in the last hours" % st["held_back"] +
                (": " + what if what else "") + " (var/alerts.jsonl)")[:MAX_CHARS]
        held = st["held_back"]
        st["held_back"] = 0   # the text says it: no "(+N held back)" tail
        x, _ = send("held_back", text, st["held_priority"])
        if x != 0:   # not sent: the count stays for the next run
            rc = 1
            st["held_back"] = held

    if not o.print_only:
        for line in log_lines:
            try:
                os.makedirs(os.path.dirname(logp), exist_ok=True)
                with open(logp, "a") as fh:
                    fh.write(line + "\n")
            except OSError:
                break
        ok, why = json_io.atomic_write(statep, json.dumps(_state_json(st), separators=(",", ":")) + "\n")
        if not ok:
            out.write("alert push: state not written: " + why + "\n")
            rc = 1
    out.write("alert push (%s): %d new, %d pushed, %d would push, %d quiet, %d held back, %d too old, %d not sent, "
              "%d not for the phone%s\n" % ("on" if on else "off: " + off_why, n["new"], n["pushed"], n["would"],
                                            n["quiet"], n["held"], n["old"], n["failed"], n["skip"],
                                            ", %d bad lines" % n["bad"] if n["bad"] else ""))
    return rc
