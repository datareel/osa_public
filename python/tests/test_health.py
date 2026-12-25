# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The manager's health checks, each one for a failure that once went unnoticed for days: job failure streaks,
service heartbeats, a core with every entry refused, the contract files other programs read, the one alert path with
its daily cap, and the delivery outbox (no network). Everything runs on a simulated clock (12/11/2026, a Friday
trading day). The manager loop itself (sip_manager) is not in the twin; its tests stay with the engine."""
import json
import os
import unittest

from osa.calendar import market as cal
from osa.core import json_io
from osa.manager import health as hl
from osa.manager import notify as nt
from osa.manager import scheduler as sch
from osa.manager import watchdog as wd
from osa.manager.alerts import AlertLog
from tests import scen


def T(hh, mm, ss=0):
    return scen.at(hh, mm) + ss


def lines_with(path, key):
    return sum(1 for r in json_io.read_jsonl(path)[0] if r.get("key") == key)


def touch_at(p, t):
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "a"):
        pass
    os.utime(p, (t, t))


class Alerts(unittest.TestCase):
    def test_alerts_daily_cap_per_key(self):
        d = scen.scratch("hl_alerts")
        path = os.path.join(d, "var", "alerts.jsonl")
        a = AlertLog(path, 3)
        for i in range(5):   # the cap is 3 a day: 3 lines written, 2 counted as suppressed
            a.raise_("a", "warn", "x", T(10, 0, i))
        a.raise_("b", "warn", "y", T(10, 1))
        self.assertEqual(a.written_today("a"), 3)
        self.assertEqual(a.suppressed_today("a"), 2)
        self.assertEqual(a.written_today("b"), 1)
        self.assertEqual(len(json_io.read_jsonl(path)[0]), 4)
        # a restart the same day reads the counts back from the file
        a = AlertLog(path, 3)
        self.assertFalse(a.raise_("a", "warn", "x", T(11, 0)))
        self.assertTrue(a.raise_("b", "warn", "y", T(11, 0)))
        self.assertTrue(a.raise_("b", "warn", "y", T(11, 1)))
        self.assertFalse(a.raise_("b", "warn", "y", T(11, 2)))
        self.assertEqual(len(json_io.read_jsonl(path)[0]), 6)
        # the next US Eastern day starts a new count
        self.assertTrue(a.raise_("a", "warn", "x", cal.from_et(cal.parse_date("2026-12-12"), 0) + 30))
        self.assertEqual(lines_with(path, "a"), 4)
        # A414: past the cap a key is written again once its last line is 4 hours old, also after a restart
        p2 = os.path.join(d, "var", "alerts2.jsonl")
        a = AlertLog(p2, 3)
        for i in range(5):
            a.raise_("r", "error", "x", T(8, 0, i))
        a = AlertLog(p2, 3)
        self.assertFalse(a.raise_("r", "error", "x", T(12, 0)))   # 3:59:58 after the last line of 08:00:02
        self.assertTrue(a.raise_("r", "error", "x", T(12, 0, 2)))
        self.assertFalse(a.raise_("r", "error", "x", T(12, 1)))
        self.assertTrue(a.raise_("r", "error", "x", T(22, 0)))    # the evening's readiness FAIL is written
        self.assertEqual(lines_with(p2, "r"), 5)
        r = json_io.read_jsonl(path)[0][0]
        self.assertEqual(r["day"], "2026-12-11")
        self.assertEqual(r["time"], "2026-12-11T10:00:00")


class LoopWatchdog(unittest.TestCase):
    """A182 (the loop watchdog) and A418 (the watchdog outside the manager), the engine's test_health cases."""

    def test_loop_watch_notes_slow_cycles_and_alerts_stalls(self):
        d = scen.scratch("hl_loop")
        a = AlertLog(os.path.join(d, "var", "alerts.jsonl"), 3)
        hs = hl.HealthSettings()   # warn 30 s, alert 120 s
        w = hl.LoopWatch()
        notes = []
        w.tick(0.4, T(10, 0), hs, a, notes)
        self.assertEqual(notes, [])
        w.tick(31.0, T(10, 1), hs, a, notes)   # slow: a note, no alert
        self.assertEqual(len(notes), 1)
        self.assertEqual(lines_with(a.path(), "loop_stall"), 0)
        w.tick(305.0, T(10, 7), hs, a, notes)   # a stall: noted and alerted
        self.assertEqual(len(notes), 2)
        self.assertEqual(lines_with(a.path(), "loop_stall"), 1)
        s = w.status()
        self.assertEqual(s["slow_today"], 1)
        self.assertEqual(s["stalls_today"], 1)
        self.assertEqual(s["max_cycle_sec_today"], 305.0)
        self.assertEqual(s["last_cycle_sec"], 305.0)
        w.tick(0.2, T(10, 8) + 86400, hs, a, notes)   # the next day starts its own counts
        self.assertEqual(w.status()["stalls_today"], 0)

    def test_loop_hung_is_judged_from_the_status_age_after_the_start_grace(self):
        hs = hl.HealthSettings()   # alert 120 s, grace 900 s
        self.assertEqual(hl.loop_hung_reason(10, 5000, hs), "")     # a fresh status
        self.assertNotEqual(hl.loop_hung_reason(300, 5000, hs), "")   # a cycle that has not returned for 5 minutes
        self.assertEqual(hl.loop_hung_reason(300, 600, hs), "")      # the start replays the day: in the grace
        self.assertNotEqual(hl.loop_hung_reason(-1, 1000, hs), "")   # past the grace with no status ever written
        self.assertEqual(hl.loop_hung_reason(-1, -1, hs), "")        # nothing known: no alert
        s, errs = hl.load_health({"loop_warn_sec": 20, "loop_alert_sec": 60, "loop_start_grace_sec": 0})
        self.assertEqual(errs, [])
        self.assertTrue(s.loop_warn_sec == 20 and s.loop_alert_sec == 60 and s.loop_start_grace_sec == 0)
        self.assertNotEqual(hl.loop_hung_reason(61, 1, s), "")
        s, errs = hl.load_health({"loop_warn_sec": 90, "loop_alert_sec": 60})   # alert under warn
        self.assertIsNone(s)
        self.assertNotEqual(errs, [])

    def test_a_hung_manager_is_restarted_but_not_over_and_over(self):
        hs = hl.HealthSettings()
        s = wd.WatchState()
        st = T(10, 0)   # the status file's last change
        self.assertFalse(wd.hung_restart_due(s, st, hs, T(10, 16)))   # seen for the first time (the computer slept)
        self.assertFalse(wd.hung_restart_due(s, st, hs, T(10, 19)))   # seen for 3 minutes
        self.assertTrue(wd.hung_restart_due(s, st, hs, T(10, 20)))    # 4 minutes: restart
        st2 = T(10, 21)
        self.assertFalse(wd.hung_restart_due(s, st2, hs, T(10, 31)))
        self.assertFalse(wd.hung_restart_due(s, st2, hs, T(10, 35)))  # 14 minutes old: not yet loop_restart_sec
        self.assertFalse(wd.hung_restart_due(s, st2, hs, T(10, 40)))  # hung again, 20 minutes after the last restart
        self.assertTrue(wd.hung_restart_due(s, st2, hs, T(10, 51)))
        wd.hung_restart_due(s, T(11, 0), hs, T(11, 30))
        self.assertTrue(wd.hung_restart_due(s, T(11, 0), hs, T(11, 40)))   # the third
        wd.hung_restart_due(s, T(12, 0), hs, T(13, 0))
        self.assertFalse(wd.hung_restart_due(s, T(12, 0), hs, T(14, 0)))   # no fourth in 24 hours: only the alert
        self.assertEqual(len(s.restarts), 3)
        off = wd.WatchState()
        hs.loop_restart_sec = 0
        wd.hung_restart_due(off, st, hs, T(11, 0))
        self.assertFalse(wd.hung_restart_due(off, st, hs, T(12, 0)))

    def test_the_watch_state_is_kept_and_a_broken_file_starts_empty(self):
        d = scen.scratch("hl_watch")
        p = os.path.join(d, "manager_watch.json")
        s = wd.WatchState()
        self.assertFalse(wd.crash_loop_on_start(s, T(10, 0)))
        self.assertFalse(wd.crash_loop_on_start(s, T(10, 1)))
        self.assertFalse(wd.crash_loop_on_start(s, T(10, 2)))
        self.assertTrue(wd.save_watch(p, s))
        s = wd.load_watch(p)
        self.assertTrue(wd.crash_loop_on_start(s, T(10, 3)))     # the 4th start in 15 minutes
        self.assertFalse(wd.crash_loop_on_start(s, T(10, 40)))   # the old ones are forgotten
        self.assertEqual(len(s.starts), 1)
        with open(p, "w") as f:
            f.write("{broken")
        self.assertEqual(wd.load_watch(p).starts, [])
        self.assertFalse(wd.push_is_stale(0, T(10, 0)))   # the push job never ran here
        self.assertFalse(wd.push_is_stale(T(10, 0), T(10, 5)))
        self.assertTrue(wd.push_is_stale(T(10, 0), T(10, 6)))
        with open(os.path.join(d, "arch.run"), "w") as f:
            f.write("4321 1000 60 77\n")
        with open(os.path.join(d, "arch.log"), "w") as f:
            f.write("99\n")
        self.assertEqual(wd.surviving_groups(d), {4321})


class JobStreaks(unittest.TestCase):
    def test_job_fail_streak_flags_once(self):
        h = hl.JobHealth()
        self.assertFalse(h.on_exit("fit", 1, 3))
        self.assertFalse(h.on_exit("fit", 1, 3))
        self.assertTrue(h.on_exit("fit", 1, 3))    # the 3rd failure in a row
        self.assertFalse(h.on_exit("fit", 1, 3))   # not again on the 4th
        self.assertEqual(h.get("fit").streak, 4)
        self.assertTrue(h.get("fit").flagged)
        self.assertEqual(h.flagged(), ["fit"])
        self.assertFalse(h.on_exit("fit", 0, 3))   # one good run clears it
        self.assertFalse(h.get("fit").flagged)
        self.assertEqual(h.get("fit").streak, 0)
        self.assertFalse(h.on_exit("fit", 2, 3))
        self.assertFalse(h.on_exit("fit", 2, 3))
        self.assertTrue(h.on_exit("fit", 2, 3))
        self.assertEqual(h.get("fit").runs, 8)
        self.assertEqual(h.get("fit").failures, 7)

    def test_job_fail_streak_clears_after_k_good_runs(self):
        # clear_after: a flagged job stays flagged until that many good runs in a row, and a failure in between
        # raises no new alert (a job that flaps: 3 failures, 1 good run, 3 failures ... an alert each time)
        h = hl.JobHealth()
        self.assertFalse(h.on_exit("l2", 1, 3, 3))
        self.assertFalse(h.on_exit("l2", 1, 3, 3))
        self.assertTrue(h.on_exit("l2", 1, 3, 3))    # the alert
        self.assertFalse(h.on_exit("l2", 0, 3, 3))
        self.assertTrue(h.get("l2").flagged)          # one good run: still flagged
        self.assertFalse(h.on_exit("l2", 1, 3, 3))
        self.assertFalse(h.on_exit("l2", 1, 3, 3))
        self.assertFalse(h.on_exit("l2", 1, 3, 3))   # the flap: no second alert
        self.assertTrue(h.get("l2").flagged)
        self.assertFalse(h.on_exit("l2", 0, 3, 3))
        self.assertFalse(h.on_exit("l2", 0, 3, 3))
        self.assertTrue(h.get("l2").flagged)
        self.assertFalse(h.on_exit("l2", 0, 3, 3))   # the third good run in a row clears it
        self.assertFalse(h.get("l2").flagged)
        self.assertFalse(h.on_exit("l2", 1, 3, 3))
        self.assertFalse(h.on_exit("l2", 1, 3, 3))
        self.assertTrue(h.on_exit("l2", 1, 3, 3))    # a new outage alerts again

    def test_jobs_json_health_keys_are_checked(self):
        def load(job):
            return sch.load_jobs({"jobs": [job]})[1]

        svc = {"name": "w", "command": ["x"], "kind": "service", "heartbeat_file": "var/w.beat", "stale_sec": 60}
        self.assertEqual(load(svc), [])
        a = dict(svc)
        del a["stale_sec"]
        self.assertTrue(load(a))   # heartbeat_file without stale_sec
        self.assertTrue(load(dict(svc, heartbeat_file="/tmp/w.beat")))   # outside the data folder
        self.assertTrue(load(dict(svc, heartbeat_file="../w.beat")))
        s = {"name": "s", "command": ["x"], "at": ["10:00"], "heartbeat_file": "var/s", "stale_sec": 5}
        self.assertTrue(load(s))   # a scheduled job has no heartbeat
        f = {"name": "f", "command": ["x"], "at": ["10:00"], "fail_alert_after": 0}
        self.assertTrue(load(f))   # 1..1000
        self.assertEqual(load(dict(f, fail_alert_after=5)), [])


class Heartbeats(unittest.TestCase):
    def test_heartbeat_age_and_stale(self):
        self.assertEqual(hl.heartbeat_age(1000, -1, 1020), 20)   # no file: from the start
        self.assertFalse(hl.heartbeat_stale(1000, -1, 30, 1030))   # 30 is not over 30
        self.assertTrue(hl.heartbeat_stale(1000, -1, 30, 1031))
        self.assertEqual(hl.heartbeat_age(1000, 1025, 1050), 25)
        self.assertFalse(hl.heartbeat_stale(1000, 1025, 30, 1050))
        self.assertTrue(hl.heartbeat_stale(1000, 1025, 30, 1056))
        self.assertEqual(hl.heartbeat_age(1000, 900, 1010), 10)   # a file older than the start: from the start
        self.assertFalse(hl.heartbeat_stale(1000, 900, 0, 99999))   # stale_sec 0 = no heartbeat check


class Refusals(unittest.TestCase):
    def test_core_watch_flags_at_the_check_time(self):
        s = hl.HealthSettings()   # 11:00, 20 refusals
        w = hl.CoreWatch()
        self.assertFalse(w.check("n", "d", 10 * 60 + 59, 25, 0, s))   # before the check time
        self.assertFalse(w.check("n", "d", 11 * 60, 19, 0, s))        # 19 < 20
        self.assertTrue(w.check("n", "d", 11 * 60 + 1, 20, 0, s))     # 20 refusals, 0 placed: flagged
        self.assertFalse(w.check("n", "d", 11 * 60 + 2, 21, 0, s))    # once
        self.assertTrue(w.flagged("n", "d"))
        self.assertFalse(w.check("p", "d", 12 * 60, 300, 1, s))       # one placed entry: the core is trading
        self.assertTrue(w.check("n", "d2", 11 * 60, 20, 0, s))        # a new day is a new check
        self.assertEqual(w.status("n", "d"), {"refusals": 21, "placed_entries": 0, "all_refused": True})
        self.assertEqual(w.status("x", "d"), {"refusals": 0, "placed_entries": 0, "all_refused": False})

    def test_count_refusals_from_day_files(self):
        d = scen.scratch("hl_count")
        for r in ("refused", "refused", "placed", "refused"):
            json_io.append_jsonl(os.path.join(d, "decisions.jsonl"), {"result": r})
        j = os.path.join(d, "journal.jsonl")
        for rec in ({"type": "refused", "purpose": "entry"}, {"type": "refused", "purpose": "entry"},
                    {"type": "refused", "purpose": "target"}, {"type": "order", "purpose": "entry"},
                    {"type": "order", "purpose": "stop"}):
            json_io.append_jsonl(j, rec)
        self.assertEqual(hl.count_refusals(d), (3, 1))   # max(3 decided, 2 gate), 1 placed entry
        self.assertEqual(hl.count_refusals(os.path.join(d, "missing")), (0, 0))


class HealthFile(unittest.TestCase):
    def test_health_json_is_checked(self):
        s, e = hl.load_health({"refusal_check_at": "10:30", "refusal_min": 5, "alert_daily_cap": 2})
        self.assertEqual(e, [])
        self.assertEqual((s.refusal_check_minute, s.refusal_min, s.alert_daily_cap), (630, 5, 2))
        self.assertIn("typo: unknown key", hl.load_health({"refusal_min": 5, "typo": 1})[1])
        self.assertTrue(hl.load_health({"refusal_check_at": "25:00"})[1])
        self.assertTrue(hl.load_health({"refusal_check_at": "03:59"})[1])
        self.assertTrue(hl.load_health({"alert_daily_cap": 0})[1])
        self.assertTrue(hl.load_health({"refusal_min": True})[1])
        self.assertIsNone(hl.load_health([])[0])
        # the file: missing = defaults; a bad edit keeps the last good settings and says why
        d = scen.scratch("hl_hfile")
        p = os.path.join(d, "health.json")
        f = hl.HealthFile(p)
        changed, cur = f.reload(hl.HealthSettings(refusal_min=99))
        self.assertTrue(changed)
        self.assertEqual(cur.refusal_min, 20)
        self.assertFalse(f.reload(cur)[0])   # still missing: no change
        with open(p, "w") as fh:
            fh.write('{"refusal_min": 7}')
        changed, cur = f.reload(cur)
        self.assertTrue(changed)
        self.assertEqual(cur.refusal_min, 7)
        with open(p, "w") as fh:
            fh.write('{"refusal_min": -1}')
        changed, cur = f.reload(cur)
        self.assertFalse(changed)
        self.assertEqual(cur.refusal_min, 7)
        self.assertIn("keeps the last good health settings", f.error())
        with open(p, "w") as fh:
            fh.write("{oops")
        self.assertFalse(f.reload(cur)[0])
        self.assertIn("not valid JSON", f.error())
        # the repo's reviewed copy loads
        repo, why = json_io.read_json(os.path.join(scen.REPO, "etc", "health.json"))
        self.assertIsNotNone(repo, why)
        self.assertEqual(hl.load_health(repo)[1], [])


class Contracts(unittest.TestCase):
    def test_contract_file_missing_or_stale_is_reported(self):
        root = scen.scratch("contracts")
        now = T(10, 0)

        def touch(rel, mtime):
            p = os.path.join(root, rel)
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "w") as f:
                f.write("x\n")
            os.utime(p, (mtime, mtime))

        bad = hl.contract_file_problems(root, now)
        self.assertEqual(len(bad), len(hl.contract_files()))
        self.assertTrue(all(b.startswith("missing: ") for b in bad))
        touch("screeners/sip/reports/sip_candidates.csv", now - 3 * 86400)   # no age limit
        touch("screeners/tam/reports/tam_top10.csv", now - 3600)
        touch("screeners/fam/reports/fam_top10.csv", now - 26 * 3600)       # exactly at the limit: still fresh
        touch("market/inputs/inputs.json", now - 60)
        self.assertEqual(hl.contract_file_problems(root, now), [])
        touch("screeners/tam/reports/tam_top10.csv", now - 30 * 3600)
        os.remove(os.path.join(root, "market/inputs/inputs.json"))
        bad = hl.contract_file_problems(root, now)
        self.assertEqual(len(bad), 2)
        self.assertEqual(bad[0], "stale: screeners/tam/reports/tam_top10.csv is 30 h old, the limit is 26 h (OTT hold list)")
        self.assertTrue(bad[1].startswith("missing: market/inputs/inputs.json"))
        touch("news/watch.json", now - 600)
        self.assertEqual(len(hl.contract_file_problems(root, now, [hl.ContractFile("news/watch.json", 300, "OTT news")])), 1)
        self.assertEqual(hl.contract_file_problems(root, now, [hl.ContractFile("news/watch.json", 900, "OTT news")]), [])
        self.assertIn("is 10 min old", hl.contract_file_problems(root, now, [hl.ContractFile("news/watch.json", 300, "r")])[0])


class Notify(unittest.TestCase):
    def put(self, prod_root, obj):
        os.makedirs(os.path.join(prod_root, "etc"), exist_ok=True)
        with open(os.path.join(prod_root, "etc", "notify.json"), "w") as f:
            f.write(obj if isinstance(obj, str) else json.dumps(obj))

    def test_load_notify_is_strict(self):
        prod_root = scen.scratch("nt_load")
        c = nt.load_notify(prod_root)
        self.assertFalse(c.configured)
        self.assertEqual(c.error, "")   # no file = not configured, no error
        self.put(prod_root, {"schema": "notify/1", "push": ["/usr/local/bin/push_sender"], "trade_report": False})
        c = nt.load_notify(prod_root)
        self.assertTrue(c.configured)
        self.assertEqual(c.push, ["/usr/local/bin/push_sender"])
        self.assertEqual(c.mail, [])
        self.assertFalse(c.trade_report)
        for bad, why in (({"schema": "notify/1", "api_token": "x"}, "keys never go in a file"),
                         ({"schema": "notify/1", "User": "x"}, "keys never go in a file"),
                         ({"schema": "notify/1", "extra": 1}, "unknown key extra"),
                         ({"push": ["/bin/x"]}, "needs schema notify/1"),
                         ({"schema": "notify/1", "trade_report": "yes"}, "trade_report must be true or false"),
                         ({"schema": "notify/1", "push": ["relative/sender"]}, "needs an absolute path"),
                         ({"schema": "notify/1", "mail": "/bin/x"}, "must be a list"),
                         ({"schema": "notify/1", "mail": ["/bin/x", 3]}, "every word is text"),
                         ("[1]", "not a JSON object")):
            self.put(prod_root, bad)
            c = nt.load_notify(prod_root)
            self.assertFalse(c.configured, bad)
            self.assertIn(why, c.error)

    def test_outbox_sender_writes_a_file_only(self):
        prod_root = scen.scratch("nt_outbox")
        cfg = nt.NotifyConfig(push=["/usr/local/bin/push_sender"], configured=True)
        s = nt.OutboxSender(cfg, prod_root, clock=lambda: T(9, 45))
        self.assertEqual(s.push("3 fills"), 0)
        self.assertEqual(s.mail("subject", "body"), 2)   # no mail sender configured
        rows = json_io.read_jsonl(s.path())[0]
        self.assertEqual(rows, [{"time": "2026-12-11T09:45:00", "kind": "push", "subject": "", "text": "3 fills"}])
        self.assertEqual(nt.OutboxSender(cfg, "").push("x"), 2)   # no data folder: not configured
        f = nt.FakeSender(push_rc=1)
        self.assertEqual(f.push("a"), 1)
        self.assertEqual(f.mail("s", "b"), 0)
        self.assertEqual(f.sent, [("push", "", "a"), ("mail", "s", "b")])


if __name__ == "__main__":
    unittest.main()
