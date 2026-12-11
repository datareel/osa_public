#!/usr/bin/env python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""osa_news_db_alert.py - one alert when the news object database writer (cpp/bin/osa_news_db --follow) is down, and
one "recovered" message when it is healthy again (the vet's request, 11/13/2026).

  osa_news_db_alert.py [--alert] [--state FILE] [--manager-state FILE] [--stable-sec 600] [--down-sec 600]

The writer exits with code 4 after 20 failed passes in a row (a line that always fails); the news manager restarts it
with a backoff (news_db_restart_sec 30 s doubling to news_db_restart_max_sec 600 s, reset after news_db_stable_sec of
a healthy run). This reads the news manager's state (osa_data/var/osa_news_manager/state.json, "news_db") and says:
  DOWN       the last exit was 4 and the writer has not run news_db_stable_sec since (a poison line: it would exit
             again), or it has not been running for --down-sec (any other reason)
  OK         running (after an exit 4: for --stable-sec without exiting again), or restarting within --down-sec
  OFF        news_db_enabled false, or the news manager reports no writer
--alert: ONE email + short text (osa_alert_mail.sh, --sms) + phone push (osa_alert_push.sh) when an outage starts,
nothing more while it lasts (the manager's restarts are not alerts), and ONE "recovered" message when it is OK again.
An alert or recovered message is recorded in the state only when at least one sender returned 0 (else the next run
tries again). State: osa_data/var/osa_news_db/alert.json. Read only otherwise: it never starts or stops anything.
It does not block trading: proc_check shows a FAIL row for an exit 4, the pre-market readiness a WARN.
Cron (OSA block): every 5 min. Tests: python/osa_news/tests/test_news_db_alert.py (OSA_NEWS_DB_ALERT_NOW,
OSA_ALERT_MAIL_CMD / OSA_ALERT_PUSH_CMD).
Exit 0 OK / OFF, 1 DOWN, 64 usage.
"""
import argparse
import json
import os
import shlex
import socket
import subprocess
import sys
import time

HOME = os.path.expanduser("~")
REPO = os.environ.get("OSA_PUBLIC_REPO", os.path.join(HOME, "git/osa_public"))
DATA = os.environ.get("OSAdata") or os.environ.get("OSA_DATA") or os.path.join(HOME, "osa_data")
VAR = os.environ.get("OSAvar") or os.path.join(DATA, "var")
POISON_EXIT = 4


def now():
    return float(os.environ.get("OSA_NEWS_DB_ALERT_NOW") or time.time())


def hm(t):
    return time.strftime("%H:%M", time.localtime(t)) if t else "never"


def assess(ndb, t, stable_sec=600.0, down_sec=600.0):
    """(DOWN | OK | OFF, why) from the news manager's news_db state at time t."""
    if not ndb:
        return "OFF", "the news manager reports no osa_news_db"
    if ndb.get("enabled") is False:
        return "OFF", "news_db_enabled is false"
    last_exit, t_exit = ndb.get("last_exit"), ndb.get("last_exit_time") or 0
    started = ndb.get("started") or 0
    if ndb.get("running"):
        up = t - started if started else 0
        if last_exit == POISON_EXIT and up < stable_sec:      # it may exit 4 again: healthy after stable_sec up
            return "DOWN", ("restarted %s after exit 4 (20 failed passes in a row), not stable yet (%.0f of %.0f s)"
                            % (hm(started), up, stable_sec))
        return "OK", "pid %s running since %s" % (ndb.get("pid"), hm(started))
    if last_exit == POISON_EXIT:
        return "DOWN", ("exited 4 at %s: 20 failed passes in a row (a line that always fails); the news manager "
                        "restarts it with a backoff, next start %s" % (hm(t_exit), hm(ndb.get("next_start"))))
    if t_exit and t - t_exit >= down_sec:
        return "DOWN", "not running since %s (last exit %s)" % (hm(t_exit), last_exit)
    return "OK", "restarting (exit %s at %s, next start %s)" % (last_exit, hm(t_exit), hm(ndb.get("next_start")))


def read_json(path, default):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def save_state(path, state):
    try:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(state, f, indent=1)
        os.replace(tmp, path)
    except OSError as e:
        print("cannot write %s: %s" % (path, e), file=sys.stderr)


def send(subject, body, short):
    mail = os.environ.get("OSA_ALERT_MAIL_CMD", os.path.join(REPO, "automate/osa_alert_mail.sh"))
    push = os.environ.get("OSA_ALERT_PUSH_CMD", os.path.join(REPO, "automate/osa_alert_push.sh"))
    sent = []
    for argv, text in ((shlex.split(mail) + [subject], body), (shlex.split(mail) + ["--sms"], short),
                       (shlex.split(push), short)):
        try:
            p = subprocess.run(argv, input=text, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                               universal_newlines=True, timeout=120)
            sent.append(p.returncode)
        except (OSError, subprocess.TimeoutExpired):
            sent.append(-1)
    return sent


def main(argv=None):
    ap = argparse.ArgumentParser(add_help=True)
    ap.add_argument("--alert", action="store_true")
    ap.add_argument("--state", default=os.path.join(VAR, "osa_news_db", "alert.json"))
    ap.add_argument("--manager-state", default=os.path.join(VAR, "osa_news_manager", "state.json"))
    ap.add_argument("--stable-sec", type=float, default=600)
    ap.add_argument("--down-sec", type=float, default=600)
    a = ap.parse_args(argv)
    t = now()
    ms = read_json(a.manager_state, {}) or {}
    level, why = assess(ms.get("news_db"), t, a.stable_sec, a.down_sec)
    print("%s osa_news_db writer: %s" % (level, why))
    if not a.alert:
        return 1 if level == "DOWN" else 0
    state = read_json(a.state, {}) or {}
    outage = state.get("outage")
    host = socket.gethostname().split(".")[0]
    if level == "DOWN":
        if outage and outage.get("alerted"):
            print("outage since %s: alerted at %s (one alert per outage)" % (hm(outage.get("since")),
                                                                           hm(outage.get("alerted"))))
            return 1
        outage = outage or {"since": t}
        rcs = send("OSA news DB writer DOWN on %s" % host,
                   "osa_news_db (the news object database writer) on %s: %s\n\nIt does not block trading. The news "
                   "manager keeps restarting it with a backoff; its log: osa_data/logs/osa_news_db.log.\n"
                   "This is the only alert for this outage; a recovered message follows when it is healthy.\n"
                   % (host, why), "OSA news DB writer DOWN on %s: %s" % (host, why[:80]))
        if any(rc == 0 for rc in rcs):
            outage["alerted"] = t
            print("alert sent (mail/sms/push exit %s)" % rcs)
        else:
            print("alert NOT sent (mail/sms/push exit %s): the next run tries again" % rcs)
        state["outage"] = outage
        state["checked"] = t
        save_state(a.state, state)
        return 1
    if level == "OK" and outage:
        if not outage.get("alerted"):
            print("ok again; no alert was sent for it, so no recovered message")
            state.pop("outage", None)
        else:
            rcs = send("OSA news DB writer recovered on %s" % host,
                       "osa_news_db on %s is healthy again: %s (down since %s).\n" % (host, why, hm(outage.get("since"))),
                       "OSA news DB writer recovered on %s (down since %s)" % (host, hm(outage.get("since"))))
            if any(rc == 0 for rc in rcs):
                print("recovered message sent (mail/sms/push exit %s)" % rcs)
                state.pop("outage", None)
            else:
                print("recovered message NOT sent (exit %s): the next run tries again" % rcs)
    state["checked"] = t
    save_state(a.state, state)
    return 0


if __name__ == "__main__":
    sys.exit(main())
