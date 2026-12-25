# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The scheduler's slots kept across a restart (A204), a job's first day counted from when it was added (A432), the
before_trading days (A205), the service back-off and the failure-alert default (A415), survive_restart (A416, the key
only: the twin starts no process), the news bus wakes (A250, A273), moved times and the spring-forward hour. The
cases of the engine's cpp/tests/test_scheduler.cpp, case for case."""
import json
import unittest

from osa.calendar import market as cal
from osa.manager import scheduler as sch
from osa.manager.scheduler import DayRule, JobKind, JobSpec, Restart, Scheduler


def D(s):
    return cal.parse_date(s)


def job(name, at, days=DayRule.Trading):
    return JobSpec(name=name, command=["true"], at=list(at), days=days)


def never_running(_):
    return False


def no_exit(_):
    return -1


def et_at(day, hh, mm, ss=0):
    return cal.from_et(D(day), hh * 60 + mm) + ss


def bus(t, kind, rating, sym="ACME"):
    return sch.wake_event_of({"id": "x", "ts": float(t), "kind": kind, "symbols": [sym], "rating": rating,
                              "title": sym + " news", "source": "[\"finviz\"]"})


def waker(name, every, gap):
    j = job(name, [])
    j.every_min, j.from_, j.to = every, "04:00", "20:00"
    j.wake_on = {"news_strong"}
    j.wake_gap_min = gap
    return j


def count(v, action):
    return sum(1 for a in v if a.action == action)


def load(extra):
    out, _ = sch.load_jobs(json.loads('{"jobs":[{"name":"a","command":["true"],' + extra + '}]}'))
    return out[0] if out else JobSpec()


class Restart_(unittest.TestCase):
    def test_a_new_jobs_first_day_counts_from_when_it_was_added(self):   # A432
        d = D("2026-12-23")

        def at(m):
            return cal.from_et(d, m) + 5
        a, b = job("a", ["10:00"]), job("b", [])
        b.every_min, b.from_, b.to = 60, "00:07", "23:07"
        s = Scheduler()
        s.set_jobs([a])
        self.assertEqual(s.tick(at(540), never_running, no_exit), [])
        s.set_jobs([a, b])   # added at 09:30: its 10 earlier slots are not missed
        self.assertEqual(s.tick(at(570), never_running, no_exit), [])
        kept = s.done_state()
        v = s.tick(at(607), never_running, no_exit)   # 10:07; a's 10:00 passed unseen: missed
        self.assertEqual(len(v), 2)
        self.assertTrue(v[0].job == "a" and v[0].action == "missed" and v[1].job == "b" and v[1].action == "start")
        nxt = Scheduler()
        nxt.set_jobs([b])
        nxt.restore_done(json.loads(json.dumps(kept)))
        v = nxt.tick(at(690), never_running, no_exit)
        self.assertTrue(len(v) == 2 and v[0].action == "missed" and v[1].action == "missed")
        fresh = Scheduler()
        fresh.set_jobs([a, b, job("c", ["11:29"])])
        fresh.restore_done({"schema": "scheduler_done/1", "jobs": {"a": kept["jobs"]["a"]}})
        v = fresh.tick(at(690), never_running, no_exit)
        self.assertTrue(len(v) == 2 and v[0].job == "a" and v[0].action == "missed" and v[1].job == "c" and v[1].action == "start")
        off = JobSpec(**{**b.__dict__, "enabled": False})
        fresh.set_jobs([off])
        self.assertEqual(fresh.tick(at(700), never_running, no_exit), [])
        fresh.set_jobs([b])
        self.assertEqual(fresh.tick(at(860), never_running, no_exit), [])
        self.assertEqual(len(fresh.tick(at(907), never_running, no_exit)), 1)

    def test_a_restart_does_not_report_handled_slots_as_missed(self):   # A204
        j = job("j", [])
        j.every_min, j.from_, j.to = 1, "09:00", "16:00"
        d = D("2026-12-23")
        s = Scheduler()
        s.set_jobs([j])
        for m in range(540, 601):
            s.tick(cal.from_et(d, m) + 5, never_running, no_exit)
        self.assertTrue(s.done_changed())
        kept = s.done_state()
        self.assertEqual(kept["jobs"]["j"][1], 600)
        old = Scheduler()
        old.set_jobs([j])
        self.assertEqual(count(old.tick(cal.from_et(d, 615) + 5, never_running, no_exit), "missed"), 73)
        nxt = Scheduler()
        nxt.set_jobs([j])
        nxt.restore_done(json.loads(json.dumps(kept)))
        v = nxt.tick(cal.from_et(d, 615) + 5, never_running, no_exit)
        self.assertEqual(count(v, "missed"), 12)
        self.assertEqual(count(v, "start"), 3)
        self.assertIn("10:01", [a for a in v if a.action == "missed"][0].detail)
        bad = Scheduler()
        bad.restore_done({"schema": "other"})
        bad.restore_done(json.loads('{"schema": "scheduler_done/1", "jobs": {"j": "x"}}'))
        self.assertEqual(len(bad.done_state()["jobs"]), 0)

    def test_before_trading_runs_the_evening_before_a_trading_day(self):   # A205
        j = job("evening", ["22:00"], DayRule.BeforeTrading)
        self.assertEqual(sch.fire_minutes(j, D("2026-12-18")), [])
        self.assertEqual(len(sch.fire_minutes(j, D("2026-12-20"))), 1)
        self.assertEqual(len(sch.fire_minutes(j, D("2026-12-23"))), 1)
        self.assertEqual(sch.fire_minutes(j, D("2026-12-24")), [])
        self.assertEqual(len(sch.fire_minutes(j, D("2026-12-27"))), 1)
        out, errs = sch.load_jobs(json.loads('{"jobs": [{"name": "e", "command": ["true"], "days": "before_trading", "at": ["22:00"]}]}'))
        self.assertTrue(errs == [] and len(out) == 1 and out[0].days == DayRule.BeforeTrading)

    def test_a_service_that_keeps_ending_backs_off(self):   # A415
        sv = JobSpec(name="s", command=["true"], kind=JobKind.Service, restart=Restart.Always)
        s = Scheduler()
        s.set_jobs([sv])
        t = cal.from_et(D("2026-12-23"), 600)
        starts = [k for k in range(2000) if s.tick(t + k, never_running, lambda _: 1)]
        self.assertEqual(starts, [0, 1, 2, 3, 9, 20, 41, 82, 163, 324, 625, 926, 1227, 1528, 1829])
        up = [True]

        def running(_):
            return up[0]
        for k in range(2000, 2700):
            self.assertEqual(s.tick(t + k, running, lambda _: 1), [])
        up[0] = False
        self.assertEqual(len(s.tick(t + 2700, running, lambda _: 1)), 1)

    def test_fail_alert_default_follows_the_runs_a_day(self):   # A415, A416
        self.assertEqual(load('"at":["10:00"]').fail_alert_after, 1)
        self.assertEqual(load('"at":["10:00"],"days":["sat"]').fail_alert_after, 1)
        self.assertEqual(load('"every_min":60,"from":"10:00","to":"14:00"').fail_alert_after, 2)
        self.assertEqual(load('"every_min":5,"from":"10:00","to":"14:00"').fail_alert_after, 3)
        self.assertEqual(load('"at":["10:00"],"fail_alert_after":3').fail_alert_after, 3)
        self.assertEqual(load('"kind":"service"').fail_alert_after, 3)
        self.assertEqual(load('"at":["10:00"]').clear_after, 1)                     # the first good run clears
        self.assertEqual(load('"every_min":1,"clear_after":10').clear_after, 10)
        self.assertTrue(load('"at":["10:00"],"survive_restart":true').survive_restart)
        self.assertFalse(load('"at":["10:00"]').survive_restart)
        _, e = sch.load_jobs(json.loads('{"jobs":[{"name":"a","command":["t"],"kind":"service","survive_restart":true}]}'))
        self.assertTrue(e)
        _, e = sch.load_jobs(json.loads('{"jobs":[{"name":"a","command":["t"],"at":["10:00"],"survive_restart":"yes"}]}'))
        self.assertTrue(e)

    def test_stop_all_leaves_a_surviving_run(self):   # A416, the twin's half: no process is started or taken over
        class H:
            def __init__(self):
                self.termed = False

            def poll(self):
                return 0 if self.termed else None

            def terminate(self):
                self.termed = True

            def kill(self):
                self.termed = True
        hs = {}

        def spawn(argv, log, cwd):
            hs[argv[0]] = H()
            return hs[argv[0]]
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            r = sch.ProcessRunner(tmp, spawn=spawn)
            keep = JobSpec(name="arch", command=["arch"], at=["10:00"], survive_restart=True)
            plain = JobSpec(name="plain", command=["plain"], at=["10:00"])
            ok1, why1 = r.start(keep, 1000)
            ok2, _ = r.start(plain, 1000)
            if not (ok1 and ok2):
                self.skipTest("the log folder is not writable for the twin here: " + why1)
            r.stop_all()
            self.assertTrue(r.running("arch"))
            self.assertFalse(r.running("plain"))
            self.assertFalse(hs["arch"].termed)
            self.assertTrue(hs["plain"].termed)


class Wake(unittest.TestCase):
    def test_repo_jobs_wake_words(self):
        import os
        here = os.path.dirname(os.path.abspath(__file__))
        with open(os.path.join(here, "..", "..", "etc", "jobs.json")) as f:
            v, e = sch.load_jobs(json.load(f))
        self.assertEqual(e, [])
        want = {"sip_gather": 2, "hold_tam_follow": 15, "hold_fam_follow": 15}
        found = 0
        for x in v:
            if x.name in want:
                found += 1
                self.assertIn("news_strong", x.wake_on)
                self.assertEqual(x.wake_gap_min, want[x.name])
        self.assertEqual(found, 3)

    def test_a250_bus_line_words(self):
        e = bus(100, "news", "up_lot")
        self.assertEqual(e.matches, {"any", "news", "news_strong"})
        self.assertEqual(e.time, 100)
        self.assertTrue(e.detail.startswith("news up_lot ACME"))
        self.assertEqual(bus(100, "news", "up_little").matches, {"any", "news"})
        self.assertEqual(bus(100, "spike", "runner").matches, {"any", "spike"})
        self.assertEqual(bus(100, "macro", "").matches, {"any", "macro"})
        self.assertEqual(sch.wake_event_of({"ts": 100.0, "kind": "manual", "source": "owner", "title": "x"}).matches, {"any", "owner"})
        self.assertEqual(sch.wake_event_of({"kind": "news"}).matches, set())
        self.assertEqual(sch.wake_event_of("not a line").matches, set())
        out, errs = sch.load_jobs(json.loads('{"jobs": [{"name": "a", "command": ["true"], "every_min": 5, "from": "04:00", "to": "20:00", '
                                             '"wake_on": ["news_strong", "halt"], "wake_gap_min": 2}]}'))
        self.assertEqual(errs, [])
        self.assertTrue(out[0].wake_on == {"news_strong", "halt"} and out[0].wake_gap_min == 2 and out[0].wake_from == "04:00")
        for bad in ('{"jobs": [{"name": "a", "command": ["true"], "at": ["09:00"], "wake_on": ["earthquake"]}]}',
                    '{"jobs": [{"name": "a", "command": ["true"], "kind": "service", "wake_on": ["news"]}]}',
                    '{"jobs": [{"name": "a", "command": ["true"], "at": ["09:00"], "wake_to": "late"}]}'):
            self.assertTrue(sch.load_jobs(json.loads(bad))[1])

    def test_a250_a_wake_runs_at_once_and_takes_no_slot(self):
        d = "2026-12-22"
        s = Scheduler()
        s.set_jobs([waker("hold_ai", 60, 15)])
        s.tick(et_at(d, 10, 2), never_running, no_exit)
        self.assertEqual(s.tick(et_at(d, 10, 2, 30), never_running, no_exit), [])
        before = s.done_state()
        s.wake(bus(et_at(d, 10, 3), "news", "up_little"))
        self.assertEqual(s.tick(et_at(d, 10, 3, 30), never_running, no_exit), [])
        s.wake(bus(et_at(d, 10, 4), "news", "dumped"))
        a = s.tick(et_at(d, 10, 4, 5), never_running, no_exit)
        self.assertEqual(count(a, "wake"), 1)
        self.assertTrue(a[0].detail.startswith("asked: news dumped ACME"))
        self.assertEqual(s.done_state(), before)
        s.wake(bus(et_at(d, 10, 10), "news", "explode"))
        self.assertEqual(s.tick(et_at(d, 10, 10, 5), never_running, no_exit), [])
        self.assertEqual(count(s.tick(et_at(d, 10, 19, 5), never_running, no_exit), "wake"), 1)
        s.wake(bus(et_at(d, 10, 25), "news", "explode"))
        self.assertEqual(s.tick(et_at(d, 10, 30), never_running, no_exit), [])
        self.assertEqual(s.tick(et_at(d, 10, 35, 1), never_running, no_exit), [])
        self.assertEqual(s.tick(et_at(d, 10, 40), never_running, no_exit), [])
        b = s.tick(et_at(d, 11, 0, 10), never_running, no_exit)
        self.assertEqual(count(b, "start"), 1)
        self.assertEqual(b[0].detail, "due 11:00")

    def test_a250_a_wake_waits_for_a_running_job_and_keeps_the_window(self):
        d = "2026-12-22"
        s = Scheduler()
        s.set_jobs([waker("sip", 5, 2)])
        s.tick(et_at(d, 9, 0, 10), never_running, no_exit)
        busy = [True]

        def run(_):
            return busy[0]
        s.wake(bus(et_at(d, 9, 1), "news", "up_lot"))
        self.assertEqual(s.tick(et_at(d, 9, 1, 5), run, no_exit), [])
        busy[0] = False
        self.assertEqual(count(s.tick(et_at(d, 9, 3), run, no_exit), "wake"), 1)
        night = Scheduler()
        night.set_jobs([waker("sip", 5, 2)])
        night.tick(et_at(d, 3, 0), never_running, no_exit)
        night.wake(bus(et_at(d, 3, 1), "news", "up_lot"))
        self.assertEqual(night.tick(et_at(d, 3, 1, 5), never_running, no_exit), [])
        self.assertLessEqual(len(night.tick(et_at(d, 4, 0, 5), never_running, no_exit)), 1)
        night.wake(bus(et_at(d, 20, 30), "news", "up_lot"))
        self.assertEqual(count(night.tick(et_at(d, 20, 30, 5), never_running, no_exit), "wake"), 0)
        xmas = Scheduler()
        xmas.set_jobs([waker("sip", 5, 2)])
        xmas.tick(et_at("2026-12-25", 9, 0), never_running, no_exit)
        xmas.wake(bus(et_at("2026-12-25", 9, 1), "news", "up_lot"))
        self.assertEqual(xmas.tick(et_at("2026-12-25", 9, 1, 5), never_running, no_exit), [])

    def test_a273_closed_market_news_wakes_at_the_next_session(self):
        f = cal.news_fresh_from
        self.assertEqual(f(et_at("2026-12-24", 18, 0)), et_at("2026-12-28", 4, 0))
        self.assertEqual(f(et_at("2026-12-25", 10, 0)), et_at("2026-12-28", 4, 0))
        self.assertEqual(f(et_at("2026-12-24", 16, 59)), et_at("2026-12-24", 16, 59))
        self.assertEqual(f(et_at("2026-12-22", 3, 10)), et_at("2026-12-22", 4, 0))
        self.assertEqual(f(et_at("2026-12-22", 20, 0)), et_at("2026-12-23", 4, 0))
        self.assertEqual(f(et_at("2026-12-22", 12, 0)), et_at("2026-12-22", 12, 0))
        s = Scheduler()
        s.set_jobs([waker("sip", 60, 2)])
        s.tick(et_at("2026-12-24", 17, 30), never_running, no_exit)
        s.wake(bus(et_at("2026-12-24", 18, 0), "news", "up_lot", "AAA"))
        s.wake(bus(et_at("2026-12-25", 10, 0), "news", "dumped", "BBB"))
        s.wake(bus(et_at("2026-12-25", 11, 0), "news", "up_little", "CCC"))
        for d in ("2026-12-25", "2026-12-26", "2026-12-27"):
            self.assertEqual(count(s.tick(et_at(d, 12, 0), never_running, no_exit), "wake"), 0)
        self.assertEqual(count(s.tick(et_at("2026-12-28", 3, 59, 30), never_running, no_exit), "wake"), 0)
        a = s.tick(et_at("2026-12-28", 4, 0, 20), never_running, no_exit)
        wakes, starts = count(a, "wake"), count(a, "start")
        self.assertEqual(wakes + starts, 1)
        if wakes:
            self.assertIn("BBB", a[0].detail)
        self.assertEqual(count(s.tick(et_at("2026-12-28", 4, 30), never_running, no_exit), "wake"), 0)
        late = waker("hold", 600, 15)
        late.every_min, late.wake_from = 0, "07:00"
        strict = waker("tam", 600, 15)
        strict.every_min, strict.wake_closed_max_h = 0, 24
        t = Scheduler()
        t.set_jobs([late, strict])
        t.tick(et_at("2026-12-24", 17, 30), never_running, no_exit)
        t.wake(bus(et_at("2026-12-24", 18, 0), "news", "up_lot", "AAA"))
        self.assertEqual(count(t.tick(et_at("2026-12-28", 4, 0, 20), never_running, no_exit), "wake"), 0)
        c = t.tick(et_at("2026-12-28", 7, 0, 20), never_running, no_exit)
        self.assertEqual(count(c, "wake"), 1)
        self.assertEqual(c[0].job, "hold")
        got, errs = sch.load_jobs({"jobs": [{"name": "x", "command": ["true"], "days": "daily", "every_min": 5,
                                             "wake_on": ["news_strong"], "wake_closed_max_h": 48}]})
        self.assertTrue(errs == [] and got[0].wake_closed_max_h == 48)
        _, errs = sch.load_jobs({"jobs": [{"name": "x", "command": ["true"], "days": "daily", "every_min": 5, "wake_closed_max_h": 400}]})
        self.assertTrue(errs)

    def test_a250_wake_runs_are_covered_never_skipped(self):
        d = "2026-12-22"
        s = Scheduler()
        s.set_jobs([waker("sip", 5, 1)])
        busy = [False]

        def run(_):
            return busy[0]
        covered = skipped = woke = 0
        for m in range(4 * 60, 20 * 60 + 1):
            t = cal.from_et(D(d), m) + 1
            if m % 5 == 4:
                s.wake(bus(t - 1, "news", "up_lot"))
            for a in s.tick(t, run, no_exit):
                covered += a.action == "covered"
                skipped += a.action == "skip_running"
                woke += a.action == "wake"
                if a.action in ("start", "wake"):
                    busy[0] = True
            if m % 5 == 1:
                busy[0] = False
        self.assertGreater(woke, 100)
        self.assertGreater(covered, 100)
        self.assertEqual(skipped, 0)

    def test_a250_old_features_of_the_wake_rules(self):
        d = "2026-12-22"
        for gap in (15, 2):
            s = Scheduler()
            s.set_jobs([waker("j", 60, gap)])
            s.tick(et_at(d, 12, 0, 5), never_running, no_exit)
            runs = 0
            for sec in range(0, 3600, 5):
                t = et_at(d, 12, 1) + sec
                if sec % 60 == 0:
                    s.wake(bus(t, "news", "down_lot"))
                runs += count(s.tick(t + 1, never_running, no_exit), "wake")
            self.assertEqual(runs, 60 // gap)


class Times(unittest.TestCase):
    def test_a_moved_time_is_counted_from_the_change(self):
        d = D("2026-12-23")

        def at(m):
            return cal.from_et(d, m) + 5
        s = Scheduler()
        s.set_jobs([job("a", ["10:00"]), job("b", ["12:00"])])
        self.assertEqual(s.tick(at(540), never_running, no_exit), [])
        s.set_jobs([job("a", ["09:00"]), job("b", ["12:00"])])
        self.assertEqual(s.tick(at(570), never_running, no_exit), [])
        self.assertEqual(s.tick(at(600), never_running, no_exit), [])
        s.set_jobs([job("a", ["09:00"]), job("b", ["13:00"])])
        self.assertEqual(s.tick(at(720), never_running, no_exit), [])
        v = s.tick(at(780), never_running, no_exit)
        self.assertTrue(len(v) == 1 and v[0].job == "b" and v[0].action == "start")
        s.set_jobs([job("a", ["09:00", "14:00"]), job("b", ["13:00"])])
        self.assertEqual(s.tick(at(781), never_running, no_exit), [])
        s.set_jobs([job("a", ["09:00", "14:00"]), job("b", ["13:00"])])
        v = s.tick(at(14 * 60 + 30), never_running, no_exit)
        self.assertTrue(len(v) == 1 and v[0].job == "a" and v[0].action == "missed")

    def test_the_spring_forward_hour_runs_once_at_three(self):
        d = D("2027-03-14")
        j = job("x", [], DayRule.Daily)
        j.every_min, j.from_, j.to = 20, "01:10", "04:00"
        s = Scheduler()
        s.set_jobs([j])
        t0 = cal.from_et(d, 60) + 5
        acts = []
        for t in range(t0, t0 + 3 * 3600, 60):
            acts += s.tick(t, never_running, no_exit)
        self.assertEqual(count(acts, "missed"), 0)
        self.assertEqual(sum(1 for a in acts if "spring-forward" in a.detail), 1)
        self.assertEqual(count(acts, "start"), 7)
        s2 = Scheduler()
        s2.set_jobs([job("y", ["02:30", "03:00"], DayRule.Daily)])
        y = []
        for t in range(t0, t0 + 3 * 3600, 60):
            y += s2.tick(t, never_running, no_exit)
        self.assertTrue(all(a.action == "start" for a in y))
        self.assertEqual(len(y), 1)


if __name__ == "__main__":
    unittest.main()
