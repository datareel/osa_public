# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The TAM / FAM plan runs byte for byte against the reference engine.

SyntheticParity (always runs): tests/fixtures/hold_synth, invented tickers, bars, fundamentals and hot list
(make_inputs.py); expected/ is the reference engine's output for the same runs (make_goldens.sh). Every file each run
writes must be byte-equal, and no file may be missing or extra:
  tam_full     the TAM main core's full run (pool from the screener tables, plans issued, watch lists; rc 0: QZS0 has
               too few daily bars, A244)
  tam_follow   the follow run a day later on the hourly bars, from the full run's own files (fills, a stop, every
               sell point, event warnings, a cancelled watch list plan)
  fam          a FAM dev core's full run (params file, company reports, the fundamentals summary; a toxic and a limited
               data company)

RealDataParity (optional, local only): the engine's outputs of 12/14/2026 on real market data. The fixture is not in
the public tree: it lives in the git-ignored tests/local_fixtures/hold_2026-12-14 (copied from the reference engine's
cpp/tests/fixtures) and the test skips without it."""
import json
import os
import shutil
import unittest

from osa.data.hold_data import htime as ht
from osa.data.hold_data.cli import SEED_FILE
from osa.data.hold_data.pyfmt import read_file
from osa.data.hold_data.run import RunConfig, run_hold

from .scen import REPO, scratch

SYN = os.path.join(REPO, "tests", "fixtures", "hold_synth")
REAL = os.path.join(REPO, "tests", "local_fixtures", "hold_2026-12-14")


def T(s):
    return ht.parse(s)


def files_under(root):
    out = []
    for dp, _d, fns in os.walk(root):
        for fn in fns:
            if fn.startswith(".") and fn.endswith(".lock"):
                continue
            out.append(os.path.relpath(os.path.join(dp, fn), root))
    return sorted(out)


class _Same(unittest.TestCase):
    maxDiff = 4000

    def same(self, got, want, base):
        a, b = read_file(got), read_file(want)
        self.assertIsNotNone(a, "missing " + got)
        self.assertTrue(a == b, "differs: " + os.path.relpath(want, base))

    def same_tree(self, got, want):
        """every file byte-equal, none missing or extra"""
        self.assertEqual(files_under(got), files_under(want))
        for rel in files_under(want):
            with self.subTest(rel=rel):
                self.same(os.path.join(got, rel), os.path.join(want, rel), want)

    def one_run(self, root, files):
        t = [os.path.getmtime(os.path.join(root, f)) for f in files]
        self.assertLessEqual(max(t) - min(t), 300)


class SyntheticParity(_Same):
    osa = os.path.join(SYN, "osa")

    def cfg(self, **kw):
        base = dict(osa_root=self.osa, bars_file=self.osa + "/var/osa_hold/bars.json",
                    hot_file=self.osa + "/news/hot/hot_list.json", seed_file=SEED_FILE)
        base.update(kw)
        return RunConfig(**base)

    def tam_full(self, out):
        r = run_hold(self.cfg(model="tam", core_in=self.osa, out_root=out, now=T("2026-12-14T20:30:01.25-05:00")))
        # QZS0: only 30 daily bars; A244: the only failure is a too-short history, so the run succeeds with a warning
        self.assertEqual(r.rc, 0, r.error)
        self.assertEqual((r.failed, r.short_history), (1, 1))
        return r

    def test_tam_full_run_byte_equal(self):
        out = scratch("hold_synth_tam_full")
        r = self.tam_full(out)
        self.assertEqual(r.picks, ["QZN0", "QZG0", "QZE0"])
        self.assertEqual(r.failed, 1)
        self.same_tree(out, os.path.join(SYN, "expected", "tam_full"))
        self.assertTrue(read_file(out + "/screeners/tam/reports/tam_top10.csv").startswith("Ticker,"))
        self.one_run(out, r.written)

    def test_tam_follow_run_byte_equal(self):
        d = scratch("hold_synth_tam_follow")
        self.tam_full(d + "/full")
        core = d + "/core"
        shutil.copytree(d + "/full", core)
        shutil.copytree(self.osa + "/profiles", core + "/profiles", dirs_exist_ok=True)
        shutil.copytree(self.osa + "/etc", core + "/etc")
        r = run_hold(self.cfg(model="tam", mode=RunConfig.FOLLOW, core_in=core, out_root=d + "/out",
                              now=T("2026-12-15T17:05:02.5-05:00")))
        self.assertEqual(r.rc, 0, r.error)
        self.assertEqual(r.picks, ["QZN0"])
        self.same_tree(d + "/out", os.path.join(SYN, "expected", "tam_follow"))
        s = json.loads(read_file(d + "/out/screeners/tam/reports/tam_summary.json"))
        self.assertEqual((s["kind"], s["full_run"]), ("follow", "2026-12-14 20:30:01"))
        book = json.loads(read_file(d + "/out/screeners/tam/reports/tam_plans.json"))
        self.assertEqual(sorted(p["status"] for p in book["closed"]), ["CLOSED", "STOPPED"])
        self.assertIn("event_synth000", book["active"]["QZN0"]["warnings"])
        self.one_run(d + "/out", r.written)

    def test_fam_dev_core_full_run_byte_equal(self):
        out = scratch("hold_synth_fam")
        r = run_hold(self.cfg(model="fam", core="dev_a", core_in=self.osa + "/cores/hold/fam/dev_a", out_root=out,
                              params_file=self.osa + "/var/osa_hold/fam/dev_a/params.json",
                              now=T("2026-12-14T21:51:45.5-05:00"), watchlists=False))
        self.assertEqual(r.rc, 0, r.error)   # QZS0: fewer daily bars than the core's min_bars (A244: a warning)
        self.assertEqual(r.picks, ["QZC0", "QZH0", "QZB0", "QZF0", "QZA0", "QZM0"])
        self.same_tree(out, os.path.join(SYN, "expected", "fam"))
        self.assertFalse(os.path.exists(out + "/all_stocks/osa_fam_last_update.txt"))
        self.one_run(out, r.written)

    # ---- A240 / A245 / A244: the hot list freeze in a full run, and a stock without bars
    def _hot_with(self, d, sym, at):
        """the fixture's hot list plus one up name that is not in the pool and has no bars"""
        doc = json.loads(read_file(self.osa + "/news/hot/hot_list.json"))
        doc["items"].append({"id": "late0001", "symbol": sym, "rating": "explode", "published": at})
        path = d + "/hot_list.json"
        with open(path, "w", encoding="utf-8") as f:
            f.write(json.dumps(doc, indent=1) + "\n")
        return path

    @staticmethod
    def _freeze(path, model, day, slot=""):
        with open(path, "w", encoding="utf-8") as f:
            f.write('{"schema": "hold_hot_freeze/1", "model": "%s", "day": "%s", %s"frozen_at": "x", '
                    '"symbols": ["QZC0"], "carried": [], "late": []}\n' % (model, day, '"slot": "%s", ' % slot if slot else ""))

    def test_fam_full_run_uses_the_days_hot_freeze(self):
        d = scratch("hold_synth_fam_freeze")
        kw = dict(model="fam", core="dev_a", core_in=self.osa + "/cores/hold/fam/dev_a",
                  params_file=self.osa + "/var/osa_hold/fam/dev_a/params.json", now=T("2026-12-14T21:51:45.5-05:00"),
                  watchlists=False, hot_file=self._hot_with(d, "QZL9", "2026-12-14T21:00:00-05:00"),
                  hot_freeze_file=d + "/hold_hot_fam.json")
        self._freeze(kw["hot_freeze_file"], "fam", "2026-12-14")
        r = run_hold(self.cfg(out_root=d + "/out", **kw))
        self.assertEqual(r.rc, 0, r.error)
        self.assertEqual(r.late_hot, ["QZL9"])
        self.assertEqual(r.picks, ["QZC0", "QZH0", "QZB0", "QZF0", "QZA0", "QZM0"])
        self.assertEqual(r.failed, 1)   # QZS0 only (a too-short history)
        self.assertNotIn('"QZL9"', read_file(d + "/out/var/internal/screeners/fam/reports/fam_rows.json"))
        # another day's freeze: the live hot list; QZL9 has no bars and fails
        self._freeze(kw["hot_freeze_file"], "fam", "2026-12-13")
        r2 = run_hold(self.cfg(out_root=d + "/out2", **kw))
        self.assertEqual(r2.late_hot, [])
        self.assertEqual((r2.rc, r2.failed), (0, 2))   # 12/24: one stock missing data among many is a WARN
        self.assertEqual(r2.missing, ["QZL9"])

    def test_tam_full_run_uses_its_periods_hot_freeze(self):
        d = scratch("hold_synth_tam_freeze")
        kw = dict(model="tam", core_in=self.osa, now=T("2026-12-14T20:30:01.25-05:00"),
                  hot_file=self._hot_with(d, "QZL9", "2026-12-14T20:10:00-05:00"),
                  hot_freeze_file=d + "/hold_hot_tam.json")
        self._freeze(kw["hot_freeze_file"], "tam", "2026-12-14", "pm")
        r = run_hold(self.cfg(out_root=d + "/out", **kw))
        self.assertEqual(r.rc, 0, r.error)
        self.assertEqual(r.failed, 1)
        self.assertEqual(r.late_hot, ["QZL9"])
        self.assertEqual(r.picks, ["QZN0", "QZG0", "QZE0"])
        self.assertNotIn('"QZL9"', read_file(d + "/out/var/internal/screeners/tam/reports/tam_rows.json"))
        # the morning set's freeze: not this run's period, the live hot list; QZL9 has no bars and fails
        self._freeze(kw["hot_freeze_file"], "tam", "2026-12-14", "am")
        r2 = run_hold(self.cfg(out_root=d + "/out2", **kw))
        self.assertEqual(r2.late_hot, [])
        self.assertEqual((r2.rc, r2.failed), (0, 2))   # 12/24: one stock missing data among many is a WARN
        self.assertEqual(r2.missing, ["QZL9"])

    def test_tam_run_with_a_stock_without_bars_warns_then_fails_on_a_streak(self):
        # A244: a failure other than a too-short history (a stock with no daily bars at all) is named. 12/24: one such
        # stock among many is a WARN (exit 0); the same stock missing 3 full runs in a row is exit 2 (the streak in
        # miss_file), as is a run where many are missing (an outage)
        out = scratch("hold_synth_exit_tam")
        kw = dict(model="tam", core_in=self.osa, now=T("2026-12-14T20:30:01.25-05:00"), watchlists=False,
                  extra=["QZNB"], miss_file=out + "/var/hold/missing_tam_main.json")
        r = run_hold(self.cfg(out_root=out + "/out_1", **kw))
        self.assertEqual(r.rc, 0, r.error)
        self.assertEqual((r.failed, r.short_history, r.missing), (2, 1, ["QZNB"]))
        self.assertIn("QZNB", r.miss_text)
        self.assertEqual(run_hold(self.cfg(out_root=out + "/out_2", **kw)).rc, 0)   # the second in a row: a WARN
        third = run_hold(self.cfg(out_root=out + "/out_3", **kw))
        self.assertEqual(third.rc, 2)   # the third: a FAIL naming it
        self.assertIn("QZNB (3 runs)", third.miss_text)
        kw["extra"] = []   # analyzed again (not asked): the streak is gone
        self.assertEqual(run_hold(self.cfg(out_root=out + "/out_4", **kw)).rc, 0)
        kw["extra"] = ["QZNB"]
        self.assertEqual(run_hold(self.cfg(out_root=out + "/out_5", **kw)).rc, 0)

    def test_judge_missing_warns_on_a_few_and_fails_on_an_outage_or_a_streak(self):
        from osa.data.hold_data.run import hold_miss_warn_max, judge_missing
        v = judge_missing([], 229, {})
        self.assertTrue(v.rc == 0 and not v.text and not v.streaks)
        v = judge_missing(["QZSP"], 229, {})
        self.assertEqual(v.rc, 0)
        self.assertTrue(v.text.startswith("1 of 230 stocks not analyzed for missing data (a WARN"), v.text)
        self.assertIn("QZSP", v.text)
        self.assertEqual(v.streaks["QZSP"], 1)
        self.assertEqual(hold_miss_warn_max(229), 4)
        self.assertEqual(judge_missing(["QZA", "QZB", "QZC", "QZD"], 229, {}).rc, 0)
        v = judge_missing(["QZA", "QZB", "QZC", "QZD", "QZE"], 229, {})   # over 2%: an outage
        self.assertEqual(v.rc, 2)
        self.assertIn("an outage", v.text)
        self.assertEqual(judge_missing(["QZA", "QZB", "QZC"], 20, {}).rc, 2)   # a small pool: over 2
        v = judge_missing(["QZSP"], 229, {"QZSP": 2, "QZOLD": 5})
        self.assertEqual(v.rc, 2)
        self.assertNotIn("QZOLD", v.streaks)   # analyzed again: dropped


@unittest.skipUnless(os.path.isdir(REAL), "real-data fixture not present (tests/local_fixtures/hold_2026-12-14)")
class RealDataParity(_Same):
    """The engine's 12/14/2026 runs: the FAM dev core's full run, the TAM main core's full run (rows and issued plans
    field for field), the TAM follow run (the contract files)."""

    def test_fam_dev_core_full_run(self):
        out = scratch("hold_real_fam")
        osa = os.path.join(REAL, "fam", "osa")
        r = run_hold(RunConfig(model="fam", core="dev_a", osa_root=osa, core_in=osa + "/cores/hold/fam/dev_a",
                               out_root=out, bars_file=osa + "/var/osa_hold/fam/bars_latest.json",
                               hot_file=osa + "/news/hot/hot_list.json",
                               params_file=osa + "/var/osa_hold/fam/dev_a/params.json", seed_file=SEED_FILE,
                               now=T("2026-12-14T21:51:45.129095-05:00"), watchlists=False))
        self.assertEqual(r.rc, 0, r.error)
        self.assertEqual(len(r.picks), 10)
        ex = REAL + "/fam/expected"
        self.same(out + "/screeners/fam/reports/fam_plans.json", ex + "/fam_plans.json", REAL)
        self.same(out + "/screeners/fam/reports/fam_top10.csv", ex + "/fam_top10.csv", REAL)
        files = files_under(ex + "/fam")
        for rel in files:
            with self.subTest(rel=rel):
                self.same(os.path.join(out, "fam", rel), os.path.join(ex, "fam", rel), REAL)
        self.assertEqual(len(files), 26)

    def test_tam_full_run_rows_and_issued_plans(self):
        out = scratch("hold_real_tam")
        osa = os.path.join(REAL, "tam", "osa")
        r = run_hold(RunConfig(model="tam", osa_root=osa, core_in=out + "/none", out_root=out + "/out",
                               bars_file=osa + "/var/osa_hold/tam/bars_latest.json",
                               hot_file=osa + "/news/hot/hot_list.json", seed_file=SEED_FILE,
                               now=T("2026-12-14T20:30:01.212553-05:00"), watchlists=False))
        self.assertEqual(r.rc, 0, r.error)   # A244: the one failure is a recent listing
        self.assertEqual((r.failed, r.short_history), (1, 1))
        self.assertEqual(len(r.picks), 10)
        rows = json.loads(read_file(out + "/out/var/internal/screeners/tam/reports/tam_rows.json"))
        want = json.loads(read_file(REAL + "/tam/expected/tam_rows.json"))
        self.assertEqual(len(rows), len(want))
        for k, exp in want.items():
            with self.subTest(row=k):
                got = rows.get(k)
                if isinstance(got, dict) and k != "_ctx":
                    if "Pool_Rank" in exp:
                        got["Pool_Rank"] = exp["Pool_Rank"]
                    else:
                        got.pop("Pool_Rank", None)
                self.assertEqual(list(got.items()), list(exp.items()))
        book = json.loads(read_file(out + "/out/screeners/tam/reports/tam_plans.json"))
        issued = json.loads(read_file(REAL + "/tam/expected/tam_issued.json"))
        for k, b in issued.items():
            with self.subTest(plan=k):
                a, b = dict(book["active"][k]), dict(b)
                for x in ("checked", "meta"):
                    a.pop(x, None)
                    b.pop(x, None)
                self.assertEqual(a, b)

    def test_tam_follow_contract_files(self):
        d = scratch("hold_real_follow")
        core = d + "/core"
        shutil.copytree(REAL + "/tam_follow/core", core)
        for p in (read_file(REAL + "/tam_follow/report_pages.txt") or "").split("\n"):
            if p:
                os.makedirs(os.path.dirname(os.path.join(core, p)), exist_ok=True)
                open(os.path.join(core, p), "w").close()
        r = run_hold(RunConfig(model="tam", mode=RunConfig.FOLLOW, osa_root=d + "/osa", core_in=core,
                               out_root=d + "/out", bars_file=REAL + "/tam_follow/bars.json", seed_file=SEED_FILE,
                               only_user="openstock", now=T("2026-12-14T21:29:57.663427-05:00")))
        self.assertIn(r.rc, (0, 2), r.error)
        ex = REAL + "/tam_follow/expected"
        files = files_under(ex)
        for rel in files:
            with self.subTest(rel=rel):
                self.same(os.path.join(d, "out", rel), os.path.join(ex, rel), REAL)
        self.assertEqual(len(files), 23)
        for rel in files_under(core):
            if rel.endswith("_plans.json"):
                with self.subTest(book=rel):
                    self.same(os.path.join(d, "out", rel), os.path.join(core, rel), REAL)


if __name__ == "__main__":
    unittest.main()
