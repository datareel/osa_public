# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The replay archive (osa.archive.replay) on the invented scene of tests/fixtures/replay_archive_synth.

The dry runs (the default) print what the reference engine's script prints with --dry-run, byte for byte
(expected/: made by make_goldens.sh from the engine's script, dry runs only) and change nothing. With --run: runs
copies the ported cores' sets with SHA256SUMS, .done and the archived lists, marks the twin's own stamps, waits for
a fresh one and hard-links identical files; trim keeps each tier's sets (decisions, the 30-minute buckets, the last
set) and logs every removal; pack makes tar.gz files that read back, with a manifest line, and keeps a day whose sums
fail; cap repacks by age, removes tier 3, and over the cap thins the oldest days but never the last 20 trading days.
Every folder outside the archive is refused."""
import fcntl
import gzip
import io
import json
import os
import tarfile
import unittest

from osa.archive import replay as ra
from tests import scen

FX = os.path.join(scen.REPO, "tests", "fixtures", "replay_archive_synth")
CASES = {"runs": ["runs"], "trim": ["trim"], "trim_open": ["trim", "--day", "2026-12-15"],
         "trim_missing": ["trim", "--day", "20261299"], "pack": ["pack"], "cap": ["cap"]}


def make_scene(name):
    root = scen.scratch("replay_archive_" + name)
    import importlib.util
    spec = importlib.util.spec_from_file_location("ra_make_inputs", os.path.join(FX, "make_inputs.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod.main(root, "gz")
    os.makedirs(root + "/home", exist_ok=True)
    return root


def env_of(root, **kw):
    e = {"OSA_PUBLIC_OSA_DATA": root + "/osa", "OSA_PUBLIC_DATA": root + "/v2",
         "OSA_PUBLIC_ARCHIVE": root + "/arc", "HOME": root + "/home", "OSA_PUBLIC_ARCHIVE_TODAY": "2026-12-15",
         "OSA_PUBLIC_ARCHIVE_NOW": "15:00", "OSA_PUBLIC_ARCHIVE_MIN_FREE_GB": "0"}
    e.update(kw)
    return e


def run(root, args, **kw):
    out, err = io.StringIO(), io.StringIO()
    rc = ra.main(list(args), out, err, env_of(root, **kw))
    return rc, out.getvalue(), err.getvalue()


def snapshot(root):
    snap = {}
    for dp, dns, fns in os.walk(root):
        for n in dns + fns:
            p = os.path.join(dp, n)
            st = os.lstat(p)
            snap[p] = (st.st_mode, st.st_size, st.st_mtime_ns, st.st_ino)
    return snap


def read(p):
    with open(p, encoding="utf-8") as f:
        return f.read()


class DryRunParity(unittest.TestCase):
    def test_each_dry_run_is_the_engines_text(self):
        for name, args in CASES.items():
            root = make_scene("dry_" + name)
            before = snapshot(root)
            rc, out, _ = run(root, args)
            self.assertEqual(out.replace(root, "@TMP@"), read(os.path.join(FX, "expected", name + ".out")), name)
            self.assertEqual(rc, int(read(os.path.join(FX, "expected", name + ".rc"))), name)
            self.assertEqual(snapshot(root), before, name + ": a dry run changed something")

    def test_the_dry_run_is_the_default_and_dry_run_is_accepted(self):
        root = make_scene("dry_default")
        rc1, out1, _ = run(root, ["trim"])
        rc2, out2, _ = run(root, ["trim", "--dry-run"])
        self.assertEqual((rc1, out1), (rc2, out2))
        self.assertIn("would remove", out1)
        self.assertFalse(os.path.exists(root + "/arc/replay/copy.log"))


class Rules(unittest.TestCase):
    def test_keepset(self):
        st = ["20261211_%s" % t for t in ("093000", "093500", "094000", "100500", "101000", "155000")]
        self.assertEqual(ra.keepset(3, st, ["100000"], 30), [])
        self.assertEqual(ra.keepset(2, st, [], 30), ["20261211_155000"])
        # a decision at 10:07: the newest set at or before (10:05) and the one before (09:40)
        self.assertEqual(ra.keepset(2, st, ["100700", "bad"], 30),
                         ["20261211_094000", "20261211_100500", "20261211_155000"])
        # tier 1: the first set of each 30-minute bucket too (09:30, 10:05, 15:50)
        self.assertEqual(ra.keepset(1, st, [], 30), ["20261211_093000", "20261211_100500", "20261211_155000"])
        self.assertEqual(ra.keepset(1, [], ["100000"], 30), [])

    def test_ages_count_weekdays(self):
        self.assertEqual(ra.bdays("20261211", "2026-12-15"), 2)       # Fri -> Mon, Tue
        self.assertEqual(ra.bdays("20261215", "2026-12-15"), 0)
        self.assertEqual(ra.bdays("20261212", "2026-12-14"), 1)       # Sat -> Sun, Mon
        self.assertEqual(ra.bdays("20261124", "2026-12-15"), 15)      # Thanksgiving counted, as the engine counts
        a = ra.Archive("trim", env={})
        a.today, a.R = "2026-12-15", ra.load_retention("/nonexistent/retention.json")
        self.assertEqual(a.tier_of("20261103"), 1)                    # 30 weekdays
        self.assertEqual(a.tier_of("20261102"), 2)                    # 31
        self.assertEqual(a.tier_of("20251226"), 2)                    # 252
        self.assertEqual(a.tier_of("20251225"), 3)                    # 253

    def test_retention_file(self):
        d = scen.scratch("replay_archive_ret")
        p = d + "/retention.json"
        r = ra.load_retention(p)
        self.assertEqual((r["spacing_min"], r["tier1_trading_days"], r["tier2_trading_days"], r["cap_gb"],
                          r["protect_trading_days"], r["close_after"]), (30, 30, 252, 150, 20, "20:10"))
        for bad in ({"schema": "replay_retention/2"}, {"schema": "replay_retention/1", "extra": 1},
                    {"schema": "replay_retention/1", "spacing_min": 0},
                    {"schema": "replay_retention/1", "cap_gb": 1.5},
                    {"schema": "replay_retention/1", "extra_cores": ["a-b"]},
                    {"schema": "replay_retention/1", "tier1_trading_days": 40, "tier2_trading_days": 30}):
            with open(p, "w") as f:
                json.dump(bad, f)
            with self.assertRaises(ra.Refused, msg=bad):
                ra.load_retention(p)
        with open(p, "w") as f:
            json.dump({"schema": "replay_retention/1", "spacing_min": 15, "decision_events": ["fill"]}, f)
        r = ra.load_retention(p)
        self.assertEqual((r["spacing_min"], r["decision_events"]), (15, ["fill"]))


class Runs(unittest.TestCase):
    def test_runs_copies_marks_waits_and_links(self):
        root = make_scene("runs")
        osa_before = snapshot(root + "/osa")
        rc, out, err = run(root, ["runs", "--run"])
        self.assertEqual(rc, 0, err)
        self.assertEqual(out.splitlines(), [l.replace("would copy", "copied")
                                            for l in read(os.path.join(FX, "expected", "runs.out")).splitlines()])
        arc = root + "/arc/replay/sip_run_inputs/20261214"
        s = arc + "/production/20261214_093000"
        self.assertTrue(os.path.isfile(s + "/.done"))
        self.assertEqual(read(s + "/expected/sip_daytrade_regular_20261214_093000.csv"), "Ticker,Score\nQZAA,81\n")
        sums = read(s + "/SHA256SUMS").splitlines()
        self.assertEqual([l.split("  ")[1] for l in sums],
                         ["./bars.jsonl", "./expected/sip_daytrade_regular_20261214_093000.csv", "./inputs.json",
                          "./screens/gainers.csv"])
        self.assertFalse(os.path.exists(arc + "/qzrogue"))                     # not ported
        self.assertFalse(os.path.exists(arc + "/production/20261214_101500"))  # fresh: waits
        self.assertEqual(os.stat(s + "/inputs.json").st_mode & 0o222, 0)       # read only
        g1, g2 = os.stat(s + "/screens/gainers.csv"), os.stat(arc + "/v2/20261214_100000/screens/gainers.csv")
        self.assertEqual(g1.st_ino, g2.st_ino)                                 # identical files linked
        for st in ("20261214_100000", "20261214_101000", "20261211_150000"):
            self.assertTrue(os.path.exists(root + "/v2/var/osa_sip_run_cpp/driver/%s/.archived" % st), st)
        self.assertTrue(os.path.exists(root + "/v2/cores/qz/var/osa_sip_run_cpp/driver/20261214_100500/.archived"))
        self.assertEqual(snapshot(root + "/osa"), osa_before)                  # the stock data is never touched
        self.assertTrue(ra.Archive("pack", env={})._check_sums is not None)
        rc, out, _ = run(root, ["runs", "--run"])
        self.assertEqual((rc, out), (0, ""))

    def test_links_in_a_source_are_never_followed(self):
        root = make_scene("runs_links")
        outside = scen.scratch("replay_archive_outside")
        with open(outside + "/secret.txt", "w") as f:
            f.write("x\n")
        drv = root + "/osa/var/osa_sip_run_cpp/driver"
        os.symlink(outside, drv + "/20261214_120000")
        os.symlink(outside + "/secret.txt", drv + "/20261214_093000/linked.txt")
        os.utime(drv + "/20261214_093000", (ra.time.time() - 3600,) * 2)
        rc, out, _ = run(root, ["runs", "--run"])
        self.assertNotIn("20261214_120000", out)
        self.assertFalse(os.path.exists(root + "/arc/replay/sip_run_inputs/20261214/production/20261214_093000/linked.txt"))


class TrimPackCap(unittest.TestCase):
    def test_trim_then_pack(self):
        root = make_scene("trim")
        dry = read(os.path.join(FX, "expected", "trim.out"))
        rc, out, err = run(root, ["trim", "--run"])
        self.assertEqual(rc, 0, err)
        gone = [l.split("would remove ")[1] for l in dry.splitlines() if "would remove" in l]
        base = root + "/arc/replay/sip_run_inputs/"
        for g in gone:
            self.assertFalse(os.path.exists(base + g), g)
        self.assertTrue(os.path.isdir(base + "20261211/production/20261211_155000"))
        logged = [l.split(" ", 1)[1] for l in read(root + "/arc/replay/copy.log").splitlines()]
        self.assertEqual(sorted(l.split(" (")[0] for l in logged), sorted("trim removed sip_run_inputs/" + g for g in gone))
        self.assertIn("trim removed sip_run_inputs/20260918/qzrogue/20260918_093000 (no osa_prod core ports qzrogue)", logged)
        self.assertTrue(read(base + "20261211/.trimmed").startswith("tier=1 "))
        self.assertTrue(read(base + "20251020/.trimmed").startswith("tier=3 "))
        dec = root + "/arc/replay/2026/12/11/sip_run_inputs/"
        self.assertEqual(read(dec + "production.decisions.txt"), "100530\n155500\n")
        self.assertEqual(read(dec + "short_bias.decisions.txt"), "101500\n")
        self.assertTrue(os.path.isdir(base + "20261215/production/20261215_093000"))   # open day kept whole
        rc, out, _ = run(root, ["trim", "--run"])
        self.assertNotIn("would remove", out)
        # pack: 20261208 packs; 20261209's sums fail (the day kept, exit 1)
        rc, out, err = run(root, ["pack", "--day", "20261208", "--run"])
        self.assertEqual(rc, 0, err)
        t = root + "/arc/replay/2026/12/08/sip_run_inputs/production.t1.tar.gz"
        with tarfile.open(t, "r:gz") as tf:
            names = [m.name for m in tf.getmembers() if not m.isdir()]
        self.assertIn("production/20261208_093000/inputs.json", names)
        self.assertEqual(len(names), 2 * 5)   # 3 files, SHA256SUMS and .done a set
        self.assertIn("packed 20261208/production: 10 files, ", out)
        man = read(root + "/arc/replay/2026/12/08/MANIFEST.tsv").splitlines()
        self.assertEqual(len(man), 2)
        f = man[0].split("\t")
        self.assertEqual((f[2], f[3], f[4], f[6]), ("2026/12/08/sip_run_inputs/production.t1.tar.gz",
                                                    "files=10 tier=1", "sip_run_inputs/20261208/production",
                                                    ra._version(scen.REPO)))
        self.assertEqual(f[0], ra._sha_file(t))
        self.assertFalse(os.path.exists(base + "20261208"))
        rc, out, err = run(root, ["pack", "--day", "20261209", "--run"])
        self.assertEqual(rc, 1)
        self.assertIn("./bars.jsonl: FAILED", out)
        self.assertIn("checksum failed: sip_run_inputs/20261209/production/20261209_093000/SHA256SUMS", err)
        self.assertTrue(os.path.isdir(base + "20261209"))

    def _packed(self, root, day, core, stamps, tier):
        a = ra.Archive("cap", env=env_of(root))
        a.setup()
        work = scen.scratch("replay_archive_pk_" + day + core)
        for st in stamps:
            os.makedirs("%s/%s/%s" % (work, core, st))
            with open("%s/%s/%s/inputs.json" % (work, core, st), "w") as f:
                f.write("{}\n")
        dd = "%s/%s/%s/%s/sip_run_inputs" % (a.arc, day[:4], day[4:6], day[6:8])
        os.makedirs(dd, exist_ok=True)
        self.assertEqual(a.packone(work, core, "%s/%s.t%d.tar.gz" % (dd, core, tier)), len(stamps))
        return dd

    def test_cap_by_age_and_over_the_cap(self):
        root = scen.scratch("replay_archive_cap")
        for d in ("osa", "v2", "arc", "home"):
            os.makedirs(root + "/" + d)
        dd = self._packed(root, "20260901", "production",
                          ["20260901_093000", "20260901_101000", "20260901_102000", "20260901_150000"], 1)
        with open(dd + "/production.decisions.txt", "w") as f:
            f.write("101500\n")   # kept: 10:10 (at or before), 09:30 (the one before), 15:00 (the last)
        old = self._packed(root, "20250106", "production", ["20250106_093000"], 2)
        new = self._packed(root, "20261210", "production", ["20261210_093000"], 1)
        rc, out, err = run(root, ["cap", "--run"])
        self.assertEqual(rc, 0, err)
        self.assertIn("removed 2025/01/06/sip_run_inputs/production.t2.tar.gz", out)
        self.assertIn("repacked 2026/09/01/sip_run_inputs/production.t1.tar.gz -> production.t2.tar.gz (3 files)", out)
        with tarfile.open(dd + "/production.t2.tar.gz", "r:gz") as tf:
            kept = sorted({m.name.split("/")[1] for m in tf.getmembers() if m.name.count("/") >= 1})
        self.assertEqual(kept, ["20260901_093000", "20260901_101000", "20260901_150000"])
        self.assertFalse(os.path.exists(dd + "/production.t1.tar.gz"))
        self.assertFalse(os.path.exists(old + "/production.t2.tar.gz"))
        self.assertTrue(os.path.exists(new + "/production.t1.tar.gz"))
        self.assertFalse(os.path.exists(root + "/arc/replay/.work/20260901.production"))
        log = read(root + "/arc/replay/copy.log")
        self.assertIn("cap removed 20260901/production/20260901_102000 (age tier 2: tier 2)", log)
        self.assertIn("within the cap (150 GB)", out)
        # over the cap: the oldest days first, never the last 20 trading days
        sizes = iter([10 ** 15, 10 ** 15, 1])
        orig = ra.Archive.archive_size
        ra.Archive.archive_size = lambda self: next(sizes)
        try:
            rc, out, err = run(root, ["cap", "--run"])
        finally:
            ra.Archive.archive_size = orig
        self.assertEqual(rc, 0, err)
        self.assertIn("over the cap (150 GB): thinning the oldest days (never the last 20 trading days)", out)
        self.assertIn("removed 2026/09/01/sip_run_inputs/production.t2.tar.gz", out)
        self.assertIn("under the cap: 0 MB", out)
        self.assertTrue(os.path.exists(new + "/production.t1.tar.gz"))       # protected
        self.assertIn("over the cap", read(root + "/arc/replay/CAP_HIT"))
        self.assertIn("CAP_HIT archive", read(root + "/arc/replay/copy.log"))

    def test_nightly_and_status(self):
        root = make_scene("nightly")
        rc, out, _ = run(root, ["nightly"])
        self.assertEqual(rc, 1)                                               # the bad sums of 20261209
        self.assertTrue(out.startswith("nightly: 20251020 production: 2 sets"))
        rc, out, _ = run(root, ["status"])
        self.assertEqual(rc, 0)
        self.assertIn("ported cores: ", out)
        self.assertIn("qzextra", out)
        self.assertIn("unpacked 20261211: 27 stamps", out)


class Refusals(unittest.TestCase):
    def test_folders(self):
        root = make_scene("refuse")
        cases = [({"OSA_PUBLIC_ARCHIVE": ""}, "OSA_PUBLIC_ARCHIVE is not set"),
                 ({"OSA_PUBLIC_ARCHIVE": "rel/arc"}, "must be an absolute path"),
                 ({"OSA_PUBLIC_ARCHIVE": root + "/v2/arc"}, "is inside a data root"),
                 ({"OSA_PUBLIC_ARCHIVE": root + "/osa"}, "is inside a data root"),
                 ({"OSA_PUBLIC_DATA": root + "/arc/replay/x"}, "is inside the archive"),
                 ({"OSA_PUBLIC_OSA_DATA": root + "/nope"}, "is not a folder"),
                 ({"OSA_PUBLIC_ARCHIVE_TODAY": "2026-13-01"}, "bad OSA_PUBLIC_ARCHIVE_TODAY")]
        os.makedirs(root + "/arc/replay/x")
        for kw, why in cases:
            before = snapshot(root)
            rc, out, err = run(root, ["trim", "--run"], **kw)
            self.assertEqual(rc, 2, kw)
            self.assertIn(why, err, kw)
            self.assertEqual(snapshot(root), before, kw)
        os.makedirs(root + "/hd/replay")      # the archive would be the home folder itself
        rc, _, err = run(root, ["trim", "--run"], OSA_PUBLIC_ARCHIVE=root + "/hd",
                         HOME=root + "/hd" + "/replay")
        self.assertEqual(rc, 2)
        self.assertIn("bad archive folder", err)
        for args in (["bogus"], ["trim", "--now"], ["runs", "--min-age-min", "x"], []):
            self.assertEqual(run(root, args)[0], 2, args)
        with open(root + "/arc/replay/retention.json", "w") as f:
            f.write('{"schema": "replay_retention/1", "cap_gb": 0}')
        rc, _, err = run(root, ["trim"])
        self.assertEqual(rc, 2)
        self.assertIn("not a valid replay_retention/1 file", err)

    def test_removal_only_inside_the_archive(self):
        root = make_scene("arm")
        a = ra.Archive("trim", dry=False, env=env_of(root), err=io.StringIO())
        a.setup()
        os.makedirs(root + "/arc/replay/2026x/y")
        for p in (root + "/v2/var", root + "/arc/replay/retention.json", root + "/arc/replay/2026x",
                  root + "/arc/replay/sip_run_inputs"):
            self.assertFalse(a.arm(p), p)
            self.assertTrue(os.path.exists(p), p)
        link = root + "/arc/replay/sip_run_inputs/20261211/escape"
        os.symlink(root + "/v2/var", link)
        self.assertFalse(a.arm(link))                        # resolves outside: refused
        self.assertTrue(os.path.isdir(root + "/v2/var"))

    def test_low_disk_and_lock(self):
        root = make_scene("disk")
        rc, _, err = run(root, ["runs", "--run"], OSA_PUBLIC_ARCHIVE_MIN_FREE_GB="99999")
        self.assertEqual(rc, 1)
        self.assertIn("PAUSED", err)
        self.assertTrue(os.path.exists(root + "/arc/replay/PAUSED_LOW_DISK"))
        self.assertFalse(os.path.exists(root + "/arc/replay/sip_run_inputs/20261214"))
        with open(root + "/arc/replay/.lock", "w") as f:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            rc, _, err = run(root, ["runs", "--run"])
        self.assertEqual(rc, 2)
        self.assertIn("another archive run holds", err)
        rc, _, _ = run(root, ["runs", "--run"])
        self.assertEqual(rc, 0)
        self.assertFalse(os.path.exists(root + "/arc/replay/PAUSED_LOW_DISK"))


class Jobs(unittest.TestCase):
    def test_both_jobs_ship_disabled(self):
        from osa.core import json_io
        from osa.manager import scheduler as sch
        f, _ = json_io.read_json(os.path.join(scen.REPO, "etc", "jobs.json"))
        jobs = {j.name: j for j in sch.load_jobs(f)[0]}
        self.assertEqual(jobs["replay_archive_runs"].command, ["osa_prod/automate/osa_replay_archive.sh", "runs"])
        self.assertEqual(jobs["replay_archive_nightly"].command, ["osa_prod/automate/osa_replay_archive.sh", "nightly"])
        self.assertFalse(jobs["replay_archive_runs"].enabled or jobs["replay_archive_nightly"].enabled)

    def test_osa_data_dispatches_archive(self):
        from osa.cli import osa_services
        out = io.StringIO()
        self.assertEqual(osa_services.main(["help"], out), 0)
        self.assertIn("archive", out.getvalue())


if __name__ == "__main__":
    unittest.main()
