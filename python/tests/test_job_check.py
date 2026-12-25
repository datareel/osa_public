# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""`osa jobs check` (osa/manager/job_check.py, CHANGELOG A419), the engine's test_job_check cases: the day's job
slots against the manager's log, the lists' age by session (half day too), the alerts told once. The day is
2026-12-22 (a Tuesday) unless named."""
import io
import os
import unittest

from osa.calendar import market as cal
from osa.core import json_io
from osa.manager.job_check import JobCheckOptions, check_job_day, run_job_check, stale_lists
from osa.manager.scheduler import JobSpec

from .scen import scratch


def D(s):
    return cal.parse_date(s)


def at(day, hh, mm):
    return cal.from_et(D(day), hh * 60 + mm)


def daily(name, when):
    return JobSpec(name=name, command=["true"], at=[when])


def line(day, hhmm, job, what):
    return "%sT%s:02 job %s: %s" % (day, hhmm, job, what)


def row(v, job):
    for r in v:
        if r.job == job:
            return r
    return None


def put(p, text, t):
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w") as f:
        f.write(text)
    os.utime(p, (t, t))


class JobCheck(unittest.TestCase):
    def test_a_daily_job_that_did_not_run_is_a_fail(self):
        d = "2026-12-22"
        jobs = [daily("good", "09:00"), daily("silent", "09:00"), daily("bad", "09:00"), daily("later", "15:00"),
                daily("lost", "09:00"), daily("new", "09:00")]
        log = [line(d, "09:00", "good", "started (due 09:00)"), line(d, "09:01", "good", "exit 0"),
               line(d, "09:00", "bad", "started (due 09:00)"), line(d, "09:01", "bad", "exit 3"),
               line(d, "10:00", "lost", "missed due 09:00 (the manager was not running)"),
               "2026-12-22T09:00:00 health: x", "short"]
        v = check_job_day(jobs, log, D(d), at(d, 12, 0), at("2026-12-01", 0, 0))
        self.assertEqual(len(v), 5)   # "later" is not due yet
        self.assertEqual(row(v, "good").verdict, "PASS")
        self.assertEqual(row(v, "silent").verdict, "FAIL")
        self.assertTrue(row(v, "silent").alert)
        self.assertIn("1 of 1 not run (09:00)", row(v, "silent").text)
        self.assertTrue(row(v, "bad").verdict == "FAIL" and not row(v, "bad").alert)     # job_fail_streak tells it
        self.assertTrue(row(v, "lost").verdict == "FAIL" and not row(v, "lost").alert)   # jobs_missed tells it
        # the job list changed at 11:00: a job with no line at all may be new
        v = check_job_day(jobs, log, D(d), at(d, 12, 0), at(d, 11, 0))
        self.assertEqual(row(v, "new").verdict, "WARN")
        self.assertFalse(row(v, "new").alert)
        # a slot counts 3 minutes after its time
        self.assertEqual(check_job_day([daily("silent", "09:00")], [], D(d), at(d, 9, 2), 1), [])
        self.assertEqual(len(check_job_day([daily("silent", "09:00")], [], D(d), at(d, 9, 3), 1)), 1)
        # a day the job does not run on (a holiday), and a disabled one
        self.assertEqual(check_job_day([daily("silent", "09:00")], [], D("2026-12-25"), at("2026-12-25", 12, 0), 1), [])
        off = daily("off", "09:00")
        off.enabled = False
        self.assertEqual(check_job_day([off], [], D(d), at(d, 12, 0), 1), [])

    def test_a_frequent_job_may_miss_a_few(self):
        d = "2026-12-22"
        j = JobSpec(name="f", command=["true"], every_min=5, from_="10:00", to="11:35")   # 20 slots

        def run(skip_from, skip_to, lines_say_skipped):
            log = []
            for m in range(600, 696, 5):
                out = skip_from <= m < skip_to
                if not out:
                    log.append(line(d, cal.hhmm(m), "f", "started (due %s)" % cal.hhmm(m)))
                    log.append(line(d, cal.hhmm(m), "f", "exit 0"))
                elif lines_say_skipped:
                    log.append(line(d, cal.hhmm(m), "f", "skip_running due %s: the last run is still going" % cal.hhmm(m)))
            return check_job_day([j], log, D(d), at(d, 12, 0), 1)[0]

        self.assertEqual(run(0, 0, False).verdict, "PASS")
        self.assertEqual(run(630, 640, False).verdict, "WARN")   # 2 of 20
        r = run(630, 655, False)                                 # 5 of 20: over a fifth
        self.assertTrue(r.verdict == "FAIL" and r.alert and r.silent == 5)
        self.assertEqual(run(630, 635, True).verdict, "PASS")    # 1 skip
        self.assertEqual(run(630, 655, True).verdict, "WARN")
        r = run(605, 660, True)                                  # 11 of 20 skipped: the run before hangs
        self.assertTrue(r.verdict == "FAIL" and r.alert and r.skipped == 11)
        # a job that takes longer than its interval skips two slots of three, all day, and does its work: no alert
        sl = JobSpec(name="slow", command=["true"], every_min=1, from_="10:00", to="11:59")
        log = []
        for k, m in enumerate(range(600, 720)):
            log.append(line(d, cal.hhmm(m), "slow", "skip_running due %s: the last run is still going" % cal.hhmm(m)
                            if k % 3 else "started (due %s)" % cal.hhmm(m)))
        r = check_job_day([sl], log, D(d), at(d, 12, 30), 1)[0]
        # each skip falls inside the own run's timeout (the default hour): busy, not failing (12/24 news polls)
        self.assertTrue(r.verdict == "PASS" and not r.alert and r.overlap == 80 and r.skipped == 0)

    def test_a_skip_inside_the_own_timeout_is_no_failure_but_a_stuck_run_is(self):
        # 12/24: an every-minute news poll (timeout 540 s) skipped 02:07-02:10 while its 02:06 poll ran to 02:10:53. A
        # slot skipped while the job's own run is inside its timeout is no failure; a slot skipped while that run is
        # past its timeout (the stop did not end it) is a stuck run: FAIL with job_check:<job>. And the check's own
        # exit 1 (other rows failed) does not make its own row fail the next hour.
        from osa.manager.scheduler import DayRule
        d = "2026-12-24"
        j = JobSpec(name="news_source_qz", command=["true"], every_min=1, from_="02:00", to="02:59",
                    days=DayRule.Daily, timeout_sec=540)

        def jl(m, sec, what):
            return "%sT%s:%02d job %s: %s" % (d, cal.hhmm(m), sec, j.name, what)

        def day_log(long_run_min):   # every slot polls 5 s, but the 02:06 and the 02:36 polls take minutes
            log = []
            for m in range(120, 180):
                busy = 126 < m <= 130 or 156 < m < 156 + long_run_min
                if busy:
                    log.append(jl(m, 3, "skip_running due %s: the last run is still going" % cal.hhmm(m)))
                else:
                    log.append(jl(m, 2, "started (due %s)" % cal.hhmm(m)))
                    ln = 291 if m == 126 else long_run_min * 60 - 7 if m == 156 else 5
                    end = m * 60 + 2 + ln
                    log.append(jl(end // 60, end % 60, "exit 0"))
            return sorted(log)   # stable: the same order as the engine's stable_sort
        r = check_job_day([j], day_log(5), D(d), at(d, 3, 30), 1)[0]
        self.assertEqual(r.verdict, "PASS")
        self.assertFalse(r.alert)
        self.assertEqual(r.overlap, 8)
        self.assertEqual(r.skipped + r.stuck, 0)
        self.assertIn("within its timeout (not a failure)", r.text)
        # the 02:36 run hangs 12 minutes, past its 540 s timeout (+60 s slack): its last skips are a stuck run
        r = check_job_day([j], day_log(12), D(d), at(d, 3, 30), 1)[0]
        self.assertEqual(r.verdict, "FAIL")
        self.assertTrue(r.alert)
        self.assertGreaterEqual(r.stuck, 1)
        self.assertIn("past its 540 s timeout", r.text)
        # the hourly check itself: exit 1 (other rows failed) keeps its own row PASS; exit 2 (cannot read) still fails
        c = JobSpec(name="job_check", command=["true"], every_min=60, from_="00:07", to="23:07", days=DayRule.Daily)
        cl = []
        for h in range(4):
            cl.append(line(d, cal.hhmm(h * 60 + 7), "job_check", "started (due %s)" % cal.hhmm(h * 60 + 7)))
            cl.append(line(d, cal.hhmm(h * 60 + 7), "job_check", "exit 1"))
        r = check_job_day([c], cl, D(d), at(d, 3, 30), 1)[0]
        self.assertEqual(r.verdict, "PASS")
        self.assertEqual(r.failed, 0)
        cl[-1] = line(d, "03:07", "job_check", "exit 2")
        r = check_job_day([c], cl, D(d), at(d, 3, 30), 1)[0]
        self.assertEqual(r.verdict, "FAIL")

    def test_the_lists_are_checked_in_their_session(self):
        root = scratch("jc_lists")
        sip = root + "/screeners/sip/"
        d = "2026-12-22"

        def fresh(day, s, hh, mm):
            put(sip + "reports/sip_daytrade_top10_" + s + ".csv", "x", at(day, hh, mm))
            put(sip + "gainers/alpaca_gainers.json", "{}", at(day, hh, mm))

        self.assertEqual(stale_lists(root, at(d, 3, 0)), {})
        self.assertEqual(stale_lists(root, at(d, 4, 11)), {})       # the first 12 minutes
        self.assertEqual(len(stale_lists(root, at(d, 4, 12))), 2)   # both missing
        fresh(d, "regular", 11, 0)
        self.assertEqual(stale_lists(root, at(d, 11, 15)), {})
        v = stale_lists(root, at(d, 11, 16))
        self.assertEqual(len(v), 2)
        self.assertEqual(v["sip_regular"], "sip_daytrade_top10_regular.csv is 16 minutes old (limit 15)")
        # a half day: the post session from 13:00 to 17:00
        h = "2026-12-24"
        fresh(h, "post", 14, 0)
        self.assertEqual(stale_lists(root, at(h, 13, 5)), {})
        self.assertEqual(stale_lists(root, at(h, 14, 10)), {})
        self.assertEqual(len(stale_lists(root, at(h, 15, 0))), 2)
        self.assertEqual(stale_lists(root, at(h, 17, 1)), {})
        self.assertEqual(stale_lists(root, at("2026-12-25", 11, 0)), {})

    def test_each_problem_is_told_once_while_it_lasts(self):
        prod_root = scratch("jc_run")
        d = "2026-12-22"
        put(prod_root + "/etc/jobs.json", '{"jobs":[{"name":"nightly","command":["true"],"at":["10:00"]}]}',
            at("2026-12-01", 0, 0))
        put(prod_root + "/logs/osa_manager.log", line(d, "10:00", "other", "started (due 10:00)") + "\n", at(d, 10, 0))

        def lines(key):
            return sum(1 for r in json_io.read_jsonl(prod_root + "/var/alerts.jsonl")[0] if r.get("key") == key)

        o = JobCheckOptions(prod_data=prod_root, osa_root=prod_root + "/osa")
        out = io.StringIO()

        def lists(hh, mm):
            put(o.osa_root + "/screeners/sip/reports/sip_daytrade_top10_regular.csv", "x", at(d, hh, mm))
            put(o.osa_root + "/screeners/sip/gainers/alpaca_gainers.json", "{}", at(d, hh, mm))

        lists(11, 0)
        o.now = at(d, 11, 7)
        o.print_only = True
        self.assertEqual(run_job_check(o, out), 1)
        self.assertFalse(os.path.exists(prod_root + "/var"))   # --print writes nothing
        o.print_only = False
        self.assertEqual(run_job_check(o, out), 1)
        self.assertEqual(lines("job_check:nightly"), 1)
        o.now = at(d, 12, 7)
        run_job_check(o, out)   # an hour later: the same job is not told again, the stale lists are
        self.assertEqual(lines("job_check:nightly"), 1)
        self.assertEqual(lines("list_stale:sip_regular"), 1)
        o.lists_only = True
        o.now = at(d, 12, 10)
        run_job_check(o, out)
        self.assertEqual(lines("list_stale:sip_regular"), 1)
        lists(12, 14)
        o.now = at(d, 12, 15)
        self.assertEqual(run_job_check(o, out), 0)   # fresh again
        o.now = at(d, 12, 40)
        run_job_check(o, out)                        # and stale again: told again
        self.assertEqual(lines("list_stale:sip_regular"), 2)
        o.lists_only = False
        o.now = at(d, 13, 7)
        run_job_check(o, out)
        self.assertEqual(lines("job_check:nightly"), 1)   # the lists' runs did not forget it
        rep, _ = json_io.read_json(prod_root + "/var/job_check/2026-12-22.json")
        self.assertEqual(rep["jobs"][0]["verdict"], "FAIL")
        o.now = at("2026-12-23", 2, 7)                    # before 04:00: the day before
        out = io.StringIO()
        run_job_check(o, out)
        self.assertIn("jobs 2026-12-22:", out.getvalue())
        put(prod_root + "/etc/jobs.json", "{", at(d, 0, 0))
        self.assertEqual(run_job_check(o, out), 2)


if __name__ == "__main__":
    unittest.main()
