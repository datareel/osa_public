# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""node_check (A473): a running manager asks the node gate again; stand-in gates (fake child handles), no process,
no cluster and no other computer."""
import io
import os
import unittest

from osa.cli.osa_cli import manager_files, manager_loop
from osa.core import json_io
from osa.manager.alerts import AlertLog
from osa.manager.node_check import NodeCheck
from tests import scen


class Child:
    def __init__(self, code, polls_running=0):
        self.code, self.left, self.killed = code, polls_running, False

    def poll(self):
        if self.left > 0:
            self.left -= 1
            return None
        return self.code

    def kill(self):
        self.killed = True


def gate(answer, seen=None):
    """spawn function: answer(argv) -> exit code, or a Child"""
    def spawn(argv):
        if seen is not None:
            seen.append(list(argv))
        a = answer(argv)
        return a if isinstance(a, Child) else Child(a)
    return spawn


def minutes(c, now, n):
    for _ in range(n):
        if c.must_stop(now[0]):
            return True
        now[0] += NodeCheck.EVERY_SEC
    return False


class NodeChecks(unittest.TestCase):
    def test_a_refused_computer_stops_after_three_answers(self):
        now = [1000000]
        c = NodeCheck("/gate", "osa_manager", spawn=gate(lambda a: 1))
        self.assertFalse(minutes(c, now, 3))   # asked three times, two answers read
        self.assertEqual(c.refusals(), 2)
        self.assertTrue(c.must_stop(now[0]))

    def test_a_yes_starts_the_count_again(self):
        state = {"no": True}
        now = [1000000]
        c = NodeCheck("/gate", "osa_manager", spawn=gate(lambda a: 1 if state["no"] else 0))
        self.assertFalse(minutes(c, now, 2))
        state["no"] = False
        self.assertFalse(minutes(c, now, 3))
        self.assertEqual(c.refusals(), 0)

    def test_no_answer_stops_nothing(self):
        now = [1000000]
        none = NodeCheck("", "osa_manager", spawn=gate(lambda a: 1))
        self.assertFalse(minutes(none, now, 6))
        self.assertEqual(none.no_answers(), 0)

        def cannot_run(argv):
            raise OSError("no such file")
        missing = NodeCheck("/nonexistent/gate.sh", "osa_manager", spawn=cannot_run)
        broken = NodeCheck("/gate", "osa_manager", spawn=gate(lambda a: 7))
        unspawned = NodeCheck("/gate", "osa_manager")   # the twin given no spawn: nothing is run
        self.assertFalse(minutes(missing, now, 6))
        self.assertFalse(minutes(broken, now, 6))
        self.assertFalse(minutes(unspawned, now, 6))
        self.assertTrue(missing.no_answers() >= 5 and broken.no_answers() >= 5 and broken.refusals() == 0)
        self.assertTrue(unspawned.no_answers() >= 5 and unspawned.refusals() == 0)

    def test_a_slow_gate_never_holds_the_manager(self):
        now = 1000000
        kids = []

        def slow(argv):
            kids.append(Child(1, polls_running=10 ** 6))
            return kids[-1]
        c = NodeCheck("/gate", "osa_manager", spawn=slow)
        self.assertFalse(c.must_stop(now))
        self.assertFalse(c.must_stop(now + 5))
        self.assertFalse(c.must_stop(now + NodeCheck.EVERY_SEC))   # too long: ended, asked again
        self.assertEqual(c.no_answers(), 1)
        self.assertTrue(kids[0].killed)
        self.assertEqual(len(kids), 2)

    def test_an_unreachable_backup_stops_nothing(self):
        # the gate says yes when it cannot reach the other computer (it only writes a warning)
        now = [1000000]
        c = NodeCheck("/gate", "osa_manager", spawn=gate(lambda a: 0))
        self.assertFalse(minutes(c, now, 6))
        self.assertTrue(c.refusals() == 0 and c.no_answers() == 0)

    def test_the_gate_gets_the_job_name(self):
        now = [1000000]
        seen = []
        c = NodeCheck("/gate", "osa_manager", spawn=gate(lambda a: 0 if a[1:] == ["osa_manager"] else 1, seen))
        self.assertFalse(minutes(c, now, 5))
        self.assertEqual(c.refusals(), 0)
        self.assertEqual(seen[0], ["/gate", "osa_manager"])


class FakeManager:
    def __init__(self, fail_at=()):
        self.cycles, self.ticks, self.fail_at = 0, 0, set(fail_at)

    def cycle(self, now):
        self.cycles += 1
        if self.cycles in self.fail_at:
            raise RuntimeError("bad file")
        return ["note %d" % self.cycles]

    def loop_tick(self, secs, now, notes):
        self.ticks += 1

    def status(self, now):
        return {"cycles": self.cycles}


class ManagerLoop(unittest.TestCase):
    def test_a_refused_node_ends_the_loop_and_alerts(self):
        prod_root = scen.scratch("nc_loop_prod_root")
        clock = [1000000]

        def now_fn():
            clock[0] += 60
            return clock[0]
        m, out = FakeManager(fail_at=[2]), io.StringIO()
        alerts = AlertLog(os.path.join(prod_root, "var/alerts.jsonl"))
        node = NodeCheck("/gate", "osa_manager", spawn=gate(lambda a: 1))
        status = manager_files(prod_root, False)["status"]
        n = manager_loop(m, node, status, out, {"now": False}, now_fn=now_fn, sleep_fn=lambda s: None, alerts=alerts)
        self.assertEqual(n, 3)   # asked at cycles 1..3; the third answer stops it before cycle 4
        self.assertIn("cycle failed: bad file", out.getvalue())   # A141: the next cycle ran
        self.assertEqual(m.ticks, 2)
        self.assertIn("node gate says this computer may not trade (3 answers in a row)", out.getvalue())
        keys = [r.get("key") for r in json_io.read_jsonl(os.path.join(prod_root, "var/alerts.jsonl"))[0]]
        self.assertEqual(keys, ["node_not_primary"])
        st, _ = json_io.read_json(status)
        self.assertEqual(st["cycles"], 3)

    def test_group_files(self):
        self.assertTrue(manager_files("/d", False)["lock"].endswith("/var/manager.lock"))
        f = manager_files("/d", True)
        self.assertEqual((f["pid"], f["status"], f["log"]),
                         ("/d/var/manager_ai.pid", "/d/var/manager_ai_status.json", "/d/logs/osa_manager_ai.log"))


if __name__ == "__main__":
    unittest.main()
