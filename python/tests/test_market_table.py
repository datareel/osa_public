# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The market table (A469): the snapshot as four files, what is not known left empty, a screener's list; and what an
AI core gets from the learning database (A472). The engine's test_market_table and test_learning_db cases, with
invented tickers."""
import json
import os
import unittest

from osa.calendar import market as cal
from osa.core.json_io import dumps, read_json
from osa.core.types import px
from osa.cores import ai_learning as L
from osa.cores import market_table as M

from . import scen


def AT(hh, mm):
    return cal.from_et(cal.Date(2026, 12, 8), hh * 60 + mm)


def stock(last, trade_t, o, c, v, bar_t, prev):
    return {"latestTrade": {"p": last, "t": trade_t}, "latestQuote": {"bp": last - 0.01, "ap": 0},
            "dailyBar": {"o": o, "h": o + 1, "l": o - 1, "c": c, "v": v, "t": bar_t},
            "prevDailyBar": {"c": prev, "v": 700}}


def put(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(text)


def lines(path):
    with open(path) as f:
        return f.read().splitlines()


class MarketTable(unittest.TestCase):
    def setUp(self):
        M._reset_for_tests()

    def test_a469_the_table_is_the_newest_snapshot_known(self):
        root = scen.scratch("trade_market_table")
        osa, prod_root = root + "/osa", root + "/prod_root"
        d = osa + "/market/snapshots"
        ok, why = M.refresh_market_table(osa, prod_root, AT(10, 0))
        self.assertFalse(ok)
        self.assertTrue(why)
        put(d + "/assets.json", '{"QZUP": "Up, \\"Inc\\"", "QZOL": "Old Co"}')
        all_ = {"QZUP": stock(12, "2026-12-08T14:58:30.5Z", 11, 12, 1000, "2026-12-08T05:00:00Z", 10),
                "QZDN": stock(9, "2026-12-08T14:59:00Z", 9.5, 9, 9000, "2026-12-08T05:00:00Z", 10),
                "QZOL": stock(5, "2026-12-07T20:00:00Z", 5, 5, 300, "2026-12-07T05:00:00Z", 4),
                "QZOD": {"latestTrade": "none", "dailyBar": None}, "QZBD": "text"}
        put(d + "/sip/%d.json" % AT(9, 59), json.dumps(all_))
        put(d + "/sip/%d.json" % AT(10, 0), '{"QZUP": {')
        put(d + "/sip/%d.json" % AT(11, 0), "{}")
        arch = osa + "/screeners/sip/reports/archive/"
        put(arch + "sip_universe_20261208_095000.csv",
            "Ticker,Company,Sector,Industry,Market_Cap,Avg_Volume,Rel_Volume,Float,Short_Float\n"
            'QZUP,Up,Energy,"Oil, Gas",1000000.0,500.0,2.0,,0.25\nQZDN,Down,Cut\n')
        put(osa + "/var/osa_sip/cache/alpaca_assets.json",
            '[{"symbol": "QZUP", "shortable": true, "easy_to_borrow": false}, '
            '{"symbol": "QZDN", "shortable": false, "easy_to_borrow": false}, {"symbol": "QZOL"}]')
        put(arch + "sip_universe_20261208_103000.csv", "Ticker,Sector\nQZUP,Later\n")
        ok, why = M.refresh_market_table(osa, prod_root, AT(10, 1))
        self.assertTrue(ok, why)
        t = M.market_table_dir(prod_root)
        v = lines(t + "/all.csv")
        self.assertEqual(len(v), 6)
        self.assertEqual(v[0], "# market_table/1 2026-12-08T09:59:00 rows=4 screener=2026-12-08T09:50:00")
        self.assertEqual(v[2], "QZDN,,9,-10,-5,9.5,10.5,8.5,9000,81000,10,700,8.99,,,,,,,,,no")
        self.assertEqual(v[3], "QZOD,,,,,,,,,,,,,,,,,,,,,")
        self.assertEqual(v[4], "QZOL,Old Co,5,0,,,,,,,5,300,4.99,,,,,,,,,")
        self.assertEqual(v[5], 'QZUP,"Up, ""Inc""",12,20,10,11,12,10,1000,12000,10,700,11.99,,Energy,"Oil, Gas",'
                               '1000000,,25,500,2,hard')

        def order(f):
            return " ".join(x.split(",")[0] for x in lines(t + "/" + f)
                            if not x.startswith("#") and not x.startswith("symbol,")) + " "
        self.assertEqual(order("by_change.csv"), "QZUP QZOL QZDN QZOD ")
        self.assertEqual(order("by_dollar_volume.csv"), "QZDN QZUP QZOD QZOL ")
        self.assertEqual(order("by_gap.csv"), "QZUP QZDN QZOD QZOL ")
        p, at = M.table_price("QZUP")
        self.assertEqual(p, px(12))
        self.assertEqual(cal.et_iso(at), "2026-12-08T09:58:30")
        self.assertEqual(M.table_price("QZOD"), (0, 0))
        self.assertEqual(M.market_table_time(), AT(9, 59))
        self.assertEqual(M.universe_themes(osa, AT(10, 1)), {"QZUP": "energy"})
        self.assertEqual(M.borrow_list(osa), {"QZUP": "hard", "QZDN": "no"})
        os.remove(t + "/all.csv")   # the same snapshot: nothing is written again
        self.assertTrue(M.refresh_market_table(osa, prod_root, AT(10, 2))[0])
        self.assertFalse(os.path.exists(t + "/all.csv"))

    def test_a469_a_screeners_list(self):
        prod_root = scen.scratch("trade_screen_file")
        picks, left = M.clean_screen_picks([
            {"ticker": "qzab", "side": "short", "score": 3, "reason": "r", "other": 1}, "QZB.B", 5, "",
            {"symbol": "../x"}, {"symbol": "QZAB"}, {"symbol": "D", "side": "up", "score": "x"}])
        self.assertEqual(dumps(picks), '[{"reason":"r","score":3,"side":"short","symbol":"QZAB"},'
                                       '{"symbol":"QZB.B"},{"symbol":"D"}]')
        self.assertEqual(left, 3)
        self.assertTrue(M.write_screen(prod_root, "one", AT(10, 0), AT(9, 59), picks, "why")[0])
        self.assertTrue(M.write_screen(prod_root, "one", AT(11, 0), 0, [], "")[0])
        j, _ = read_json(prod_root + "/screeners/one/screen.json")
        self.assertEqual((j["schema"], j["day"], j["picks"], j["table_time"]), ("screen/1", "2026-12-08", [], None))
        self.assertEqual(len(lines(prod_root + "/screeners/one/2026-12-08.jsonl")), 2)


class Learning(unittest.TestCase):
    def test_a472_an_ai_core_reads_the_tables_and_suggests(self):
        root = scen.scratch("trade_learn_ai")
        self.assertIsNone(L.learning_context(root))
        self.assertEqual(L.learning_tables_dir(root), "")
        lst = [{"setting": "max_open_positions", "value": 5, "why": "refused twice, both rose"}, "x", {"value": 1}]
        out, left = L.clean_suggestions(lst)
        self.assertEqual((len(out), left), (1, 2))
        self.assertTrue(L.write_suggestions(root, "alpha", AT(10, 45), lst)[0])
        self.assertTrue(L.write_suggestions(root, "alpha", AT(10, 45), lst)[0])   # the day built again
        self.assertEqual(len(lines(L.suggestions_path(root, "alpha"))), 1)
        put(root + "/learning/brief.md", "# brief\n")
        put(root + "/learning/news.csv", "a\n")
        c = L.learning_context(root)
        self.assertEqual((c["folder"], c["files"], c["start_with"]), (root + "/learning", ["news.csv"], "brief.md"))
        self.assertIsInstance(c["written"], str)
        self.assertEqual(L.cut_text("aéz", 2), "a")
        self.assertEqual(L.cut_text("aéz", 3), "aé")


if __name__ == "__main__":
    unittest.main()
