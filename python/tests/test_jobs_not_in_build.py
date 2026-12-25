# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""Jobs whose command this build does not have: etc/jobs.json marks each with not_in_build (why). Such a job cannot
be enabled (the file is refused, naming the job) and the process runner refuses it by name even with a spawn. Each
marked command still answers usage (64) here, so a port that adds the command must also drop the mark."""
import contextlib
import io
import os
import unittest

from osa.core import json_io
from osa.manager import scheduler as sch
from tests import scen

MISSING = {"premarket_ready",
           # the live feed probe: the twin judges saved answers only (providers check --probe --answers DIR)
           "feed_probe",
           # the engine's jobs (etc/jobs.json serves both code bases); the Level 2 shadow read is a broker call
           "news_source_email", "memory_repl_send", "memory_backup", "webull_depth_shadow",
           # engine only in this release: the learning database, the loss review, the hot list job, the runners (a
           # borrow quote is a broker call)
           "learning_update", "loss_review", "news_hot_list", "market_runners",
           # the cfa9c35 sync: the standby computer's script, the Webull watch list (a broker call)
           "standby_settings", "standby_check", "webull_watchlist"}


def shipped():
    f, why = json_io.read_json(os.path.join(scen.REPO, "etc/jobs.json"))
    assert why == "", why
    return f


class NotInBuild(unittest.TestCase):
    def test_shipped_marks(self):
        jobs, errs = sch.load_jobs(shipped())
        self.assertEqual(errs, [])
        self.assertEqual({j.name for j in jobs if j.not_in_build}, MISSING)
        for j in jobs:
            if j.not_in_build:
                self.assertFalse(j.enabled, j.name)

    def test_enabling_a_marked_job_refuses_the_file_by_name(self):
        f = shipped()
        for j in f["jobs"]:
            if j["name"] == "market_runners":
                j["enabled"] = True
        jobs, errs = sch.load_jobs(f)
        self.assertEqual(len(errs), 1)
        self.assertIn("job market_runners: not in this build", errs[0])
        f = {"jobs": [{"name": "x", "command": ["true"], "at": ["09:00"], "enabled": False, "not_in_build": " "}]}
        self.assertIn("job x: not_in_build must say why", sch.load_jobs(f)[1])

    def test_runner_refuses_by_name(self):
        started = []
        r = sch.ProcessRunner(scen.scratch("not_in_build") + "/logs", spawn=lambda *a: started.append(a))
        j = sch.JobSpec(name="market_runners", command=["osa_services", "market", "runners", "--live"], not_in_build="not ported")
        ok, why = r.start(j, 0)
        self.assertFalse(ok)
        self.assertEqual(why, "refused: market_runners is not in this build (not ported)")
        self.assertEqual(started, [])

    def test_marked_commands_are_still_missing(self):
        from osa.cli import osa_cli, osa_services
        mains = {"osa": osa_cli.main, "osa_services": osa_services.main}
        jobs, _ = sch.load_jobs(shipped())
        for j in jobs:
            if not j.not_in_build or j.command[0] not in mains:   # a script under automate/: the engine's
                continue
            argv = [w for w in j.command[1:] if w != "--live"]
            err = io.StringIO()
            env = os.environ.get("OSA_PUBLIC_DATA")
            os.environ["OSA_PUBLIC_DATA"] = scen.scratch("not_in_build_cmds")   # a data root: only usage is left
            try:
                with contextlib.redirect_stderr(err):
                    rc = mains[j.command[0]](argv, io.StringIO())
            finally:
                if env is None:
                    os.environ.pop("OSA_PUBLIC_DATA", None)
                else:
                    os.environ["OSA_PUBLIC_DATA"] = env
            self.assertEqual(rc, 64, "%s: %s now exists: drop its not_in_build mark" % (j.name, " ".join(argv)))


if __name__ == "__main__":
    unittest.main()
