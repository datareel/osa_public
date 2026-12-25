# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""`osa_services market splits` (A433/A439, osa.data.market.splits) on a scripted fetcher with invented tickers: the
data_quality=all retry on a 400, the renamed class shares, a kept split of a stock no longer asked for, the dividends
of one day summed, a failed request keeping the previous file whole."""
import json
import os
import shutil
import tempfile
import unittest

from osa.calendar import market as cal
from osa.data.market.splits import held_symbols, parse_splits_answer, splits_cycle


class Ans:
    def __init__(self, status, body="", error=""):
        self.status, self.body, self.error = status, body, error


class Script:
    def __init__(self, answers):
        self.answers, self.asked = list(answers), []

    def get(self, q):
        self.asked.append(dict(q.params))
        return self.answers.pop(0)


NOW = cal.from_et(cal.parse_date("2026-12-21"), 600)   # 10:00 ET

BODY = json.dumps({"corporate_actions": {
    "forward_splits": [{"symbol": "QZAA", "ex_date": "2026-12-18", "new_rate": 4, "old_rate": 1}],
    "reverse_splits": [{"symbol": "QZB.B", "ex_date": "2026-12-23", "new_rate": 1, "old_rate": 10}],
    "cash_dividends": [{"symbol": "QZAA", "ex_date": "2026-12-15", "rate": 0.25},
                       {"symbol": "QZAA", "ex_date": "2026-12-15", "rate": 1.0},
                       {"symbol": "QZZZ", "ex_date": "2026-12-15", "rate": 9.0}]},
    "next_page_token": None})


class MarketSplits(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.d)

    def test_parse_answer(self):
        out = []
        ok, token, why = parse_splits_answer(BODY, [("QZAA", "QZAA"), ("QZB.B", "QZB-B")], out)
        self.assertEqual((ok, token, why), (True, "", ""))
        self.assertEqual(sorted(s.symbol for s in out), ["QZAA", "QZB-B"])
        self.assertEqual(parse_splits_answer("[]", [], [])[0], False)

    def test_cycle_retry_kept_and_dividends(self):
        os.makedirs(os.path.join(self.d, "market"), exist_ok=True)
        old = {"schema": "splits/1", "splits": [
            {"symbol": "QZCC", "ex_date": "2026-12-10", "new_rate": 2, "old_rate": 1},
            {"symbol": "QZDD", "ex_date": "2026-01-10", "new_rate": 2, "old_rate": 1}], "dividends": []}
        f = Script([Ans(400, "", "bad parameter"), Ans(200, BODY)])
        from osa.core.splits import splits_path
        with open(splits_path(self.d), "w") as fh:
            json.dump(old, fh)
        r = splits_cycle(f, self.d, ["QZAA", "QZB-B", "QZAA", "QZX.TO"], NOW)
        self.assertTrue(r.ok, r.error)
        self.assertEqual((r.symbols, r.requests, r.splits, r.kept, r.dividends), (2, 2, 3, 1, 1))
        self.assertEqual(f.asked[0].get("data_quality"), "all")
        self.assertNotIn("data_quality", f.asked[1])
        self.assertEqual(f.asked[1]["symbols"], "QZAA,QZB.B")
        self.assertEqual(f.asked[1]["types"], "forward_split,reverse_split,cash_dividend")
        with open(r.file) as fh:
            j = json.load(fh)
        self.assertEqual(j["schema"], "splits/1")
        self.assertEqual([s["symbol"] for s in j["splits"]], ["QZCC", "QZAA", "QZB-B"])
        self.assertEqual(j["dividends"], [{"symbol": "QZAA", "ex_date": "2026-12-15", "rate": 1.25}])

    def test_failed_request_keeps_the_file(self):
        f = Script([Ans(200, BODY.replace('"next_page_token": null', '"next_page_token": "p2"')), Ans(500, "", "down")])
        r = splits_cycle(f, self.d, ["QZAA"], NOW)
        self.assertFalse(r.ok)
        self.assertEqual(r.error, "HTTP 500 down")
        self.assertFalse(os.path.exists(r.file))
        self.assertEqual(splits_cycle(Script([]), self.d, ["^QZ"], NOW).error, "no symbols")

    def test_held_symbols(self):
        for sub, n, syms in (("var/hold", "hold_symbols_tam.json", ["QZAA", "QZBB"]),
                             ("var/cores", "day_symbols.json", ["QZBB", "QZCC"]), ("var/cores", "other.json", ["QZZZ"])):
            os.makedirs(os.path.join(self.d, sub), exist_ok=True)
            with open(os.path.join(self.d, sub, n), "w") as fh:
                json.dump({"symbols": syms}, fh)
        self.assertEqual(held_symbols(self.d), ["QZAA", "QZBB", "QZCC"])


if __name__ == "__main__":
    unittest.main()
