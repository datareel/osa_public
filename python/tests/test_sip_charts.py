# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The SIP chart files (python/osa/charts/retention.py): the retention rule (dated copies by the date in the name, live
charts by file time, nothing else touched, a linked chart folder refused, a dry run removes nothing), the typed
etc/charts.json and the `charts prune` command. The drawing is tested in test_sip_charts_svg.py."""
import contextlib
import io
import json
import os
import unittest

from osa.calendar import market as cal
from osa.charts import retention
from osa.data.sip import cli

from .scen import REPO, scratch


def touch(p, mtime, body="png"):
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w") as f:
        f.write(body)
    os.utime(p, (mtime, mtime))


class Retention(unittest.TestCase):
    def test_removes_old_charts_only_inside_the_chart_folders(self):
        tmp = scratch("sip_retention")
        root = tmp + "/data"
        now = cal.from_et(cal.parse_date("2026-12-15"), 12 * 60)        # 12:00 ET
        live, arc = root + "/screeners/sip/reports/charts/", root + "/screeners/sip/reports/archive/charts/"
        touch(live + "OLD_intraday.png", now - 8 * 86400)               # not redrawn for 8 days: removed
        touch(live + "OLD_plan_pre_public.png", now - 30 * 86400)       # removed
        touch(live + "NEW_intraday.png", now - 3600)
        touch(live + "EDGE_intraday.png", now - 7 * 86400 + 60)         # 7 days less a minute: kept
        touch(live + "notes.txt", now - 90 * 86400)                     # not a chart
        touch(live + "sub/OLD2_intraday.png", now - 90 * 86400)         # a sub folder: not walked
        touch(arc + "AAA_intraday_20261207_200001.png", now)            # 12/07: 8 days before 12/15, removed
        touch(arc + "AAA_intraday_20261208_093000.png", now - 90 * 86400)   # 12/08 = 7 days: kept (by the name)
        touch(arc + "sip_daytrade_summary_20261101_200001.png", now)    # removed
        touch(arc + "AAA_intraday_20261214_200001.png", now)
        touch(root + "/screeners/sip/reports/sip_daytrade_top10.csv", now - 90 * 86400)   # a plan file
        touch(tmp + "/outside.png", now - 90 * 86400)
        os.symlink(tmp + "/outside.png", live + "LINK_intraday.png")    # a link: left alone, its target too
        dry = retention.prune_charts(root, 7, now, True)
        self.assertTrue(dry.ok)
        self.assertEqual(len(dry.removed), 4)
        self.assertTrue(os.path.exists(live + "OLD_intraday.png"))      # a dry run removes nothing
        r = retention.prune_charts(root, 7, now, False)
        self.assertTrue(r.ok)
        self.assertEqual(set(r.removed), {
            "screeners/sip/reports/charts/OLD_intraday.png", "screeners/sip/reports/charts/OLD_plan_pre_public.png",
            "screeners/sip/reports/archive/charts/AAA_intraday_20261207_200001.png",
            "screeners/sip/reports/archive/charts/sip_daytrade_summary_20261101_200001.png"})
        self.assertEqual(r.removed, sorted(r.removed))
        self.assertEqual(r.bytes, 4 * 3)
        for k in (live + "NEW_intraday.png", live + "EDGE_intraday.png", live + "notes.txt",
                  live + "sub/OLD2_intraday.png", arc + "AAA_intraday_20261208_093000.png",
                  arc + "AAA_intraday_20261214_200001.png", root + "/screeners/sip/reports/sip_daytrade_top10.csv",
                  tmp + "/outside.png"):
            self.assertTrue(os.path.exists(k), k)
        self.assertTrue(os.path.islink(live + "LINK_intraday.png"))
        # a chart folder that is a link (to a folder outside the data root): refused, nothing removed
        root2, elsewhere = tmp + "/data2", tmp + "/elsewhere"
        touch(elsewhere + "/OLD_intraday.png", now - 90 * 86400)
        os.makedirs(root2 + "/screeners/sip/reports")
        os.symlink(elsewhere, root2 + "/screeners/sip/reports/charts")
        bad = retention.prune_charts(root2, 7, now, False)
        self.assertFalse(bad.ok)
        self.assertIn("link", bad.error)
        self.assertTrue(os.path.exists(elsewhere + "/OLD_intraday.png"))
        # a linked folder higher up (reports -> elsewhere) is refused too
        root3, far = tmp + "/data3", tmp + "/far"
        touch(far + "/charts/OLD_intraday.png", now - 90 * 86400)
        os.makedirs(root3 + "/screeners/sip")
        os.symlink(far, root3 + "/screeners/sip/reports")
        self.assertFalse(retention.prune_charts(root3, 7, now, False).ok)
        self.assertTrue(os.path.exists(far + "/charts/OLD_intraday.png"))
        self.assertFalse(retention.prune_charts("", 7, now, False).ok)
        self.assertFalse(retention.prune_charts("/", 7, now, False).ok)
        self.assertFalse(retention.prune_charts(root, 0, now, False).ok)
        os.makedirs(tmp + "/empty")                                     # no chart folders yet: nothing to do
        e = retention.prune_charts(tmp + "/empty", 7, now, False)
        self.assertTrue(e.ok)
        self.assertEqual(e.removed, [])


class Config(unittest.TestCase):
    def test_charts_config_is_typed(self):
        c, why = retention.parse_charts_config({})
        self.assertEqual((c.retention_days, c.archive_copies, c.plan_charts, c.dpi), (7, True, True, 110))
        c, why = retention.parse_charts_config({"retention_days": 3, "archive_copies": False, "dpi": 96})
        self.assertEqual((c.retention_days, c.archive_copies, c.dpi), (3, False, 96))
        for bad in ({"retention_day": 3}, {"retention_days": 0}, {"retention_days": 91}, {"retention_days": 2.5},
                    {"retention_days": "7"}, {"archive_copies": 1}, {"dpi": 500}, [], {"retention_days": True},
                    {"comment": 5}):
            c, why = retention.parse_charts_config(bad)
            self.assertIsNone(c, bad)
            self.assertNotEqual(why, "")
        with open(os.path.join(REPO, "etc", "charts.json"), encoding="utf-8") as f:
            c, why = retention.parse_charts_config(json.load(f))           # the repo's file loads
        self.assertIsNotNone(c, why)
        tmp = scratch("sip_charts_cfg")
        c, why = retention.load_charts_config(tmp)                          # a missing file: the defaults
        self.assertEqual(c.retention_days, 7)
        os.makedirs(tmp + "/etc")
        with open(tmp + "/etc/charts.json", "w") as f:
            f.write('{"retention_days": "a week"}')
        c, why = retention.load_charts_config(tmp)
        self.assertIsNone(c)
        self.assertIn("retention_days", why)


class Command(unittest.TestCase):
    def run_cli(self, argv, env):
        old = {k: os.environ.get(k) for k in env}
        os.environ.update(env)
        out, err = io.StringIO(), io.StringIO()
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                rc = cli.main(argv)
        finally:
            for k, v in old.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
        return rc, out.getvalue()

    def test_charts_prune_command(self):
        tmp = scratch("sip_charts_cli")
        env = {"OSA_PUBLIC_DATA": tmp + "/prod_root", "OSA_PUBLIC_OSA_DATA": tmp + "/osa", "HOME": tmp + "/home"}
        now = cal.from_et(cal.parse_date("2026-12-15"), 12 * 60)
        live = tmp + "/prod_root/staging/osa_data/screeners/sip/reports/charts/"
        touch(live + "OLD_intraday.png", now - 8 * 86400)
        touch(live + "NEW_intraday.png", now - 3600)
        rc, out = self.run_cli(["charts", "prune", "--dry-run", "--now", str(now)], env)
        self.assertEqual(rc, 0)
        j = json.loads(out)
        self.assertEqual((j["days"], j["removed"], j["kept"], j["dry_run"]), (7, 1, 1, True))
        self.assertEqual(j["would_remove"], ["screeners/sip/reports/charts/OLD_intraday.png"])
        rc, out = self.run_cli(["charts", "prune", "--days", "1", "--now", str(now)], env)
        self.assertEqual((rc, json.loads(out)["removed"]), (0, 1))
        self.assertFalse(os.path.exists(live + "OLD_intraday.png"))
        self.assertEqual(self.run_cli(["charts", "prune", "--days", "91"], env)[0], 64)
        self.assertEqual(self.run_cli(["charts", "prune", "--days", "x"], env)[0], 64)
        self.assertEqual(self.run_cli(["charts", "list"], env)[0], 64)
        os.makedirs(tmp + "/osa")
        self.assertEqual(self.run_cli(["charts", "prune", "--data", tmp + "/osa"], env)[0], 2)


if __name__ == "__main__":
    unittest.main()
