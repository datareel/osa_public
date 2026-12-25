# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The manager's job list: calendar-aware times (holiday skip, early close shift), no overlapping runs, missed runs
not run late, services restarted by policy, the file reloaded without a restart. The process runner is driven
through a fake spawn: the twin starts no outside process."""
import os
import unittest

from osa.calendar import market as cal
from osa.core import json_io
from osa.manager import scheduler as sch
from osa.manager.scheduler import DayRule, JobKind, JobSpec, Restart
from tests import scen


def D(s):
    return cal.parse_date(s)


def job(name, at, days=DayRule.Trading):
    return JobSpec(name=name, command=["true"], at=list(at), days=days)


def never_running(_):
    return False


def no_exit(_):
    return -1


class FakeProc:
    """A run that ends when the test says so (or when terminated: 128 + 15, killed: 128 + 9)."""

    def __init__(self, argv, log, cwd):
        self.argv, self.log, self.cwd = argv, log, cwd
        self.code = None
        self.terms = 0
        self.kills = 0

    def poll(self):
        return self.code

    def terminate(self):
        self.terms += 1
        self.code = 128 + 15

    def kill(self):
        self.kills += 1
        self.code = 128 + 9


class Scheduling(unittest.TestCase):
    def test_holiday_skip(self):
        t = job("t", ["09:00"])
        self.assertEqual(sch.fire_minutes(t, D("2026-12-25")), [])   # Christmas (a Friday): no trading
        self.assertEqual(sch.fire_minutes(t, D("2026-12-26")), [])   # Saturday
        self.assertEqual(len(sch.fire_minutes(t, D("2026-12-28"))), 1)
        w = job("w", ["09:00"], DayRule.Weekdays)
        self.assertEqual(len(sch.fire_minutes(w, D("2026-12-25"))), 1)   # weekdays: a holiday still runs
        d = job("d", ["01:10"], DayRule.Daily)
        self.assertEqual(len(sch.fire_minutes(d, D("2026-12-26"))), 1)
        sat = job("s", ["17:17"], DayRule.List)
        sat.weekdays = {6}
        self.assertEqual(len(sch.fire_minutes(sat, D("2026-12-26"))), 1)
        self.assertEqual(sch.fire_minutes(sat, D("2026-12-28")), [])

    def test_early_close_shift(self):
        j = job("nextday_close", ["close+5", "post_end+10", "close-30"])
        self.assertEqual(sch.fire_minutes(j, D("2026-12-23")), [930, 965, 1210])   # 15:30, 16:05, 20:10
        self.assertEqual(sch.fire_minutes(j, D("2026-12-24")), [750, 785, 1030])   # on the half day
        self.assertEqual(sch.resolve_anchor("open+5", D("2026-12-23")), 575)
        self.assertEqual(sch.resolve_anchor("25:00", D("2026-12-23")), -1)
        self.assertEqual(sch.resolve_anchor("close+999", D("2026-12-23")), -1)

    def test_every_n_minutes_window(self):
        j = job("q", [])
        j.every_min, j.from_, j.to = 5, "04:00", "close"
        n, e = sch.fire_minutes(j, D("2026-12-23")), sch.fire_minutes(j, D("2026-12-24"))
        self.assertEqual(n[0], 240)
        self.assertEqual(n[-1], 960)
        self.assertEqual(e[-1], 780)   # stops at the early close

    def test_due_once_and_overlap_prevented(self):
        s = sch.Scheduler()
        s.set_jobs([job("j", ["10:00", "10:01"])])
        t0 = cal.from_et(D("2026-12-23"), 600)
        self.assertEqual(s.tick(t0 - 60, never_running, no_exit), [])
        a = s.tick(t0 + 5, never_running, no_exit)
        self.assertTrue(len(a) == 1 and a[0].action == "start")
        self.assertEqual(s.tick(t0 + 30, never_running, no_exit), [])   # the same minute again: nothing
        a = s.tick(t0 + 65, lambda _: True, no_exit)                     # 10:01 due while 10:00 still runs
        self.assertTrue(len(a) == 1 and a[0].action == "skip_running")

    def test_missed_runs_are_not_run_late(self):
        s = sch.Scheduler()
        s.set_jobs([job("j", ["10:00"])])
        a = s.tick(cal.from_et(D("2026-12-23"), 610), never_running, no_exit)   # the manager came up at 10:10
        self.assertTrue(len(a) == 1 and a[0].action == "missed")
        self.assertIn("due 10:00", a[0].detail)

    def test_service_restart_policy(self):
        always = JobSpec(name="a", command=["true"], kind=JobKind.Service, restart=Restart.Always)
        onf = JobSpec(name="f", command=["true"], kind=JobKind.Service, restart=Restart.OnFailure)
        never = JobSpec(name="n", command=["true"], kind=JobKind.Service, restart=Restart.Never)
        s = sch.Scheduler()
        s.set_jobs([always, onf, never])
        t = cal.from_et(D("2026-12-23"), 600)
        self.assertEqual(len(s.tick(t, never_running, no_exit)), 3)   # all start the first time
        a = s.tick(t + 60, never_running, lambda _: 0)                 # all ended with 0
        self.assertTrue(len(a) == 1 and a[0].job == "a")
        a = s.tick(t + 120, never_running, lambda _: 1)
        self.assertEqual(sorted(x.job for x in a), ["a", "f"])

    def test_disabled_jobs_do_nothing(self):
        s = sch.Scheduler()
        j = job("j", ["10:00"])
        j.enabled = False
        s.set_jobs([j])
        self.assertEqual(s.tick(cal.from_et(D("2026-12-23"), 600), never_running, no_exit), [])


class Runner(unittest.TestCase):
    def test_no_spawn_starts_nothing(self):
        r = sch.ProcessRunner(scen.scratch("sched_nospawn"))
        ok, why = r.start(job("j", ["10:00"]), 1000)
        self.assertFalse(ok)
        self.assertEqual(why, sch.NO_PROCESS)
        self.assertFalse(r.running("j"))

    def test_overlap_and_timeout(self):
        d = scen.scratch("sched_run")
        procs = {}

        def spawn(argv, log, cwd):
            p = FakeProc(argv, log, cwd)
            procs[os.path.basename(log)[:-4]] = p
            return p

        r = sch.ProcessRunner(d, spawn=spawn)
        slow = job("slow", ["10:00"])
        slow.command, slow.timeout_sec = ["sleep", "30"], 1
        now = 1000
        self.assertEqual(r.start(slow, now), (True, ""))
        self.assertEqual(procs["slow"].log, os.path.join(d, "slow.log"))
        self.assertEqual(r.start(slow, now), (False, "still running"))   # never twice at once
        self.assertTrue(r.running("slow"))
        self.assertEqual(r.started("slow"), now)
        procs["slow"].code = None
        procs["slow"].terminate = lambda: setattr(procs["slow"], "terms", procs["slow"].terms + 1)   # ignores TERM
        notes = r.poll(now + 2)   # past its timeout: TERM
        self.assertTrue(notes and "timeout" in notes[0])
        self.assertEqual(procs["slow"].terms, 1)
        r.poll(now + 5)
        self.assertEqual(procs["slow"].kills, 0)
        r.poll(now + 12)          # 10 s after the TERM: KILL
        self.assertEqual(procs["slow"].kills, 1)
        notes = r.poll(now + 13)
        self.assertFalse(r.running("slow"))
        self.assertEqual(r.last_exit("slow"), 128 + 9)
        self.assertEqual(notes, ["slow: exit 137 (stopped at its timeout)"])
        self.assertEqual(r.reaped(), [("slow", 137)])
        quick = job("quick", ["10:00"])
        self.assertTrue(r.start(quick, now)[0])
        self.assertEqual(r.last_exit("quick"), -1)
        procs["quick"].code = 3
        self.assertEqual(r.poll(now), ["quick: exit 3"])
        self.assertEqual(r.last_exit("quick"), 3)
        self.assertTrue(r.start(quick, now)[0])
        self.assertTrue(r.terminate("quick", now))
        self.assertFalse(r.terminate("nothing", now))
        r.stop_all()
        self.assertFalse(r.running("quick"))

    def test_log_folder_outside_the_data_folder_is_refused(self):
        r = sch.ProcessRunner("/proc/osa_not_allowed", spawn=lambda *a: FakeProc(*a))
        ok, why = r.start(job("j", ["10:00"]), 1)
        self.assertFalse(ok)
        self.assertIn("refused", why)


class JobFiles(unittest.TestCase):
    def test_job_file_reload_keeps_last_good(self):
        d = scen.scratch("sched_file")
        p = os.path.join(d, "jobs.json")

        def put(text):
            with open(p, "w") as f:
                f.write(text)

        put('{"jobs":[{"name":"a","command":["true"],"at":["10:00"]}]}')
        f = sch.JobFile(p)
        jobs = []
        self.assertTrue(f.reload(jobs)[0])
        self.assertEqual(len(jobs), 1)
        self.assertFalse(f.reload(jobs)[0])   # unchanged
        put('{"jobs":[{"name":"a","command":["true"],"at":["close+5"]},{"name":"b","command":["true"],"every_min":5}]}')
        self.assertTrue(f.reload(jobs)[0])
        self.assertEqual(len(jobs), 2)
        put('{"jobs":[{"name":"a","command":["true"],"at":["close+5"],"oops":1}]}')
        changed, why = f.reload(jobs)
        self.assertFalse(changed)
        self.assertIn("oops: unknown key", why)
        self.assertIn("keeps the last good job list", why)
        self.assertEqual(len(jobs), 2)   # the last good list
        put("{not json")
        self.assertIn("not valid JSON", f.reload(jobs)[1])
        os.remove(p)
        self.assertIn("cannot read", f.reload(jobs)[1])

    def test_load_jobs_checks(self):
        bad = {"jobs": [{"name": "A b", "command": [], "at": ["noon"]},
                        {"name": "x", "command": ["t"], "kind": "service", "at": ["10:00"]},
                        {"name": "y", "command": ["t"]},
                        {"name": "y", "command": ["t"], "at": ["10:00"], "days": ["funday"]},
                        {"name": "z", "command": ["t"], "at": ["10:00"], "timeout_sec": True, "enabled": 1}]}
        v, e = sch.load_jobs(bad)
        self.assertTrue(e)
        all_ = "\n".join(e)
        for want in ("name must be", "command must be", "at: not a time", "a service has no at", "needs at or every_min",
                     "used twice", "not a day name", "timeout_sec must be a whole number", "enabled must be true or false"):
            self.assertIn(want, all_)
        self.assertEqual(sch.load_jobs([])[1], ['the file must be {"jobs": [...]}'])
        self.assertIn("extra: unknown key", sch.load_jobs({"jobs": [], "extra": 1})[1])

    def test_repo_job_list_loads(self):
        j, why = json_io.read_json(os.path.join(scen.REPO, "etc", "jobs.json"))
        self.assertIsNotNone(j, why)
        v, e = sch.load_jobs(j)
        self.assertEqual(e, [])
        self.assertGreaterEqual(len(v), 20)
        self.assertFalse([x.name for x in v if x.enabled])   # the public list starts with every job off
        site = [x for x in v if x.name == "site_export"]
        self.assertEqual(len(site), 1)
        self.assertEqual(site[0].command[-2:], ["export", "site"])
        self.assertEqual(len(sch.fire_minutes(site[0], D("2026-12-11"))), 99)   # every 10 min 04:00-20:10 + 20:40


if __name__ == "__main__":
    unittest.main()
