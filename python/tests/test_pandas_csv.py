# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""pandas_csv: the CSV writer matches pandas byte for byte (pd.DataFrame(rows, columns).round(4).to_csv(index=False,
lineterminator="\\n")), and the public scrub drops what the public file never carries. The pandas comparison runs only
where pandas is installed; the fixed expectations run everywhere."""
import math
import unittest

from osa.core import pandas_csv as pc

ROWS = [
    {"Ticker": "AAA", "Price": 1.23456789, "Qty": 100, "Ok": True, "Note": 'say "hi", ok', "Tags": ["a", "b's"], "Type": "gap"},
    {"Ticker": "BBB", "Price": 2, "Qty": 200, "Ok": False, "Note": None, "Tags": [1, None, 2.5], "Type": "News pick"},
    {"Ticker": "CCC", "Price": -0.00004, "Ok": True, "Note": "fine; news: x; also", "Type": "runner", "Pick_Hot": 1},
]
COLS = ["Ticker", "Price", "Qty", "Ok", "Note", "Tags", "Type", "Pick_Hot", "Missing"]


def ours(rows, cols, public=False):
    t = pc.make_table(rows, cols)
    pc.round4(t)
    return pc.to_csv(pc.public_table(t) if public else t)


class PandasCsv(unittest.TestCase):
    def test_fixed_expectation(self):
        self.assertEqual(ours(ROWS, COLS),
                         "Ticker,Price,Qty,Ok,Note,Tags,Type,Pick_Hot,Missing\n"
                         "AAA,1.2346,100.0,True,\"say \"\"hi\"\", ok\",\"['a', \"\"b's\"\"]\",gap,,\n"
                         "BBB,2.0,200.0,False,,\"[1, None, 2.5]\",News pick,,\n"
                         "CCC,-0.0,,True,fine; news: x; also,,runner,1.0,\n")

    def test_public_scrub(self):
        self.assertEqual(ours(ROWS, COLS, public=True),
                         "Ticker,Price,Qty,Ok,Note,Tags,Type,Missing\n"
                         "AAA,1.2346,100.0,True,\"say \"\"hi\"\", ok\",\"['a', \"\"b's\"\"]\",gap,\n"
                         "CCC,-0.0,,True,fine; also,,runner,\n")

    def test_dtypes(self):
        self.assertEqual(pc.infer([1, 2]), pc.INT)
        self.assertEqual(pc.infer([1, None]), pc.FLOAT)
        self.assertEqual(pc.infer([1, math.nan]), pc.FLOAT)
        self.assertEqual(pc.infer([True, False]), pc.BOOL)
        self.assertEqual(pc.infer([True, None]), pc.OBJECT)
        self.assertEqual(pc.infer([None, None]), pc.OBJECT)
        self.assertEqual(pc.infer([math.nan, math.nan]), pc.FLOAT)
        self.assertEqual(pc.infer(["a", 1]), pc.OBJECT)

    def test_rounding_halves_to_even(self):
        self.assertEqual(pc.np_round4(0.00005), 0.0)    # 0.5 -> 0
        self.assertEqual(pc.np_round4(0.00025), 0.0002)  # 2.5 -> 2
        self.assertEqual(pc.np_round4(0.00035), 0.0004)  # 3.5 -> 4
        self.assertEqual(repr(pc.np_round4(-0.00001)), "-0.0")
        self.assertTrue(math.isinf(pc.np_round4(1e308)))

    def test_banned_words(self):
        self.assertTrue(pc.public_banned("Headline"))
        self.assertTrue(pc.public_banned("big surge"))
        self.assertTrue(pc.public_banned("sources: x"))
        self.assertFalse(pc.public_banned("renews"))      # "news" after a letter
        self.assertFalse(pc.public_banned("source"))      # "source" without the colon

    def test_matches_pandas(self):
        try:
            import numpy as np
            import pandas as pd
        except ImportError:
            self.skipTest("pandas is not installed")
        rows = [
            {"a": 1, "b": 1.5, "c": "x,y", "d": True, "e": None, "f": 1e-05, "g": 123456789.123456, "h": 2},
            {"a": 2, "b": 0.1 + 0.2, "c": 'q"r', "d": False, "e": None, "f": 1e16, "g": -1.00005, "h": None},
            {"a": 3, "c": "line\nbreak", "d": True, "f": 0.30000000000000004, "g": 2.675},
        ]
        cols = list("abcdefgh") + ["z"]
        with np.errstate(all="ignore"):
            want = pd.DataFrame(rows, columns=cols).round(4).to_csv(index=False, lineterminator="\n")
        self.assertEqual(ours(rows, cols), want)


if __name__ == "__main__":
    unittest.main()
