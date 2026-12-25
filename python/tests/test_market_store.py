# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The osa_market reader (python/osa/data/market/store.py): byte parity with the reference engine's osa_market on the
synthetic feed files of tests/fixtures/market_store_synth (every run's output, errors and exit status), and the
heartbeat fallback when there is no writer.json."""
import io
import json
import os
import shutil
import unittest

from osa.data.market import store

from .scen import REPO, scratch

FIX = os.path.join(REPO, "tests/fixtures/market_store_synth")


def read(path):
    with open(path, "rb") as f:
        return f.read().decode()


class StoreParity(unittest.TestCase):
    """runs.json: --export (all, --tickers with repeats and --bars, --tickers-file with --since, the = forms and the
    ignored --var / --no-sync), --dump daily (all, --since), --dump --minute (a day, a ticker with no bars on a day
    that has bars, a day without bars, not a day), a missing data folder, the writer modes, the usage, an unknown
    argument"""
    maxDiff = 4000

    def test_runs_byte_equal(self):
        data = os.path.join(FIX, "data")
        with open(os.path.join(FIX, "runs.json")) as f:
            runs = json.load(f)
        for i, run in enumerate(runs):
            argv = [a.replace("{data}", data).replace("{here}", FIX) for a in run]
            o, e = io.StringIO(), io.StringIO()
            rc = store.main(argv, o, e)
            want = os.path.join(FIX, "expected", "%02d" % i)
            self.assertEqual(str(rc), read(want + ".rc").strip(), "run %02d rc: %s" % (i, e.getvalue()))
            for got, ext in ((o, ".out"), (e, ".err")):
                self.assertEqual(got.getvalue().replace(data, "{data}").replace(FIX, "{here}"), read(want + ext),
                                 "run %02d %s" % (i, ext))


class Beat(unittest.TestCase):
    def test_no_writer_json_uses_newest_feed_file(self):
        tmp = scratch("market_store_beat")
        shutil.copytree(os.path.join(FIX, "data"), os.path.join(tmp, "data"))
        os.remove(os.path.join(tmp, "data/market/feed/writer.json"))
        for day, t in (("2026-12-04", 1796400000), ("2026-12-09", 1796800000), ("2026-12-08", 1796700000), ("2026-12-07", 1796600000)):
            p = os.path.join(tmp, "data/market/feed", day, "bars.jsonl")
            os.utime(p, (t, t))
        self.assertEqual(store.beat_of(os.path.join(tmp, "data")), (1796800000000000, 1796800000000000, 0))

    def test_no_data_folder_is_not_guessed(self):
        env = os.environ.pop("OSA_PUBLIC_DATA", None)
        try:
            e = io.StringIO()
            self.assertEqual(store.main(["--export"], io.StringIO(), e), 2)
            self.assertIn("--data", e.getvalue())
        finally:
            if env is not None:
                os.environ["OSA_PUBLIC_DATA"] = env


if __name__ == "__main__":
    unittest.main()
