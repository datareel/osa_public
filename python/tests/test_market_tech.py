# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The technical checks' bars before the day (osa.data.market.tech, the engine's market_tech.h): the file of one stock
(each frame before the day, capped; a daily bar dated 09:30 ET of its day; read back by the core), the symbols of the
day, and the job's pass on a scripted bars fetcher (invented tickers QZAA and the like)."""
import json
import os
import shutil
import tempfile
import unittest

from osa.calendar import market as cal
from osa.core import json_io
from osa.cores.tech_checks import history_from_json, history_to_json
from osa.data.market import tech as T
from osa.data.market.bars import RawBar
from osa.data.market.hourly import hv_picks_dir
from osa.data.news.source import Fetcher, Response
from osa.settings.tech_names import tech_bars_path

DAY, PREV = cal.parse_date("2026-12-11"), cal.parse_date("2026-12-10")


def et(d, h, m):
    return cal.from_et(d, h * 60 + m)


class Bars(Fetcher):
    """one 1 minute bar of the day before and one daily bar per stock asked; status: the answer's HTTP status"""

    def __init__(self, status=200):
        self.asked, self.status = [], status

    def get(self, req):
        p = dict(req.params)
        self.asked.append(p)
        if self.status != 200:
            return Response(self.status, "", "down")
        syms = p["symbols"].split(",")
        if p["timeframe"] == "1Day":
            bars = [{"t": "2026-12-10T05:00:00Z", "o": 2, "h": 3, "l": 1, "c": 2.5, "v": 1000}]
        else:
            bars = [{"t": "2026-12-10T15:00:00Z", "o": 2, "h": 2, "l": 2, "c": 2, "v": 10}]
        return Response(200, json.dumps({"bars": {s: bars for s in syms}, "next_page_token": None}))


class TechBars(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.d)

    def test_tech_bars_file(self):
        m1 = []
        for i in range(300):
            m1.append(RawBar(et(PREV, 10, 0) + 60 * i, cal.days_from_civil(PREV), 1.0 + i, 1.0 + i, 1.0 + i, 1.0 + i, 10.0))
        m1.append(RawBar(et(DAY, 4, 0), cal.days_from_civil(DAY)))   # the day's own: left out
        d1 = [RawBar(cal.from_et(PREV, 0), cal.days_from_civil(PREV), c=7.0)]
        doc = T.tech_bars_doc("QZAA", DAY, 1, m1, [], [], [], d1)
        self.assertEqual(doc["schema"], "tech_bars/1")
        self.assertEqual(len(doc["bars"]["1m"]), 260)
        self.assertEqual(doc["bars"]["1m"][259][4], 300.0)
        self.assertEqual(doc["bars"]["1d"][0][0], et(PREV, 9, 30))
        h = history_from_json(doc["bars"])
        self.assertEqual((len(h.m1), len(h.d1)), (260, 1))
        self.assertAlmostEqual(h.d1[0].c, 7)
        self.assertEqual(history_to_json(history_from_json(history_to_json(h))), history_to_json(h))
        self.assertEqual(tech_bars_path("/prod_root", "2026-12-11", "QZAA"), "/prod_root/market/tech_bars/2026-12-11/QZAA.json")
        self.assertTrue(T.jdump(doc).startswith('{"adjustment":"split","bars":{"15m":[],"1d":[[%d,0.0,0.0,0.0,7.0,0.0]]'
                                                % et(PREV, 9, 30)))
        self.assertEqual(T.days_back(DAY, 1), PREV)
        self.assertEqual(T.days_back(cal.parse_date("2026-12-14"), 1), PREV.__class__(2026, 12, 11))   # over a weekend

    def test_symbols_of_the_day(self):
        lst = self.d + "/sip_daytrade_top10.csv"
        json_io.atomic_write(lst, "Ticker,Score\nqzaa,1\nQZBB,2\n")
        pd = hv_picks_dir(self.d, "2026-12-11")
        os.makedirs(pd)
        json_io.atomic_write(pd + "/1000.json", json.dumps({"schema": "hv_picks/1", "picks": [{"symbol": "QZCC"}, {"x": 1}]}))
        cfg = T.TechBarsConfig()
        cfg.list_files, cfg.symbols = [lst], ["QZDD", "qz bad", "QZAA"]
        self.assertEqual(T.tech_symbols(self.d, DAY, cfg), ["QZAA", "QZBB", "QZCC", "QZDD"])
        cfg.hv_picks = False
        self.assertNotIn("QZCC", T.tech_symbols(self.d, DAY, cfg))

    def test_cycle_writes_each_new_stock_once(self):
        old = self.d + "/market/tech_bars/2026-12-01"
        os.makedirs(old)
        keep = self.d + "/market/tech_bars/2026-12-08"
        os.makedirs(keep)
        cfg = T.TechBarsConfig()
        cfg.symbols, cfg.chunk = ["QZAA", "QZBB", "QZCC"], 2
        f = Bars()
        now = et(DAY, 9, 0)
        r = T.tech_bars_cycle(f, self.d, now, cfg)
        self.assertEqual((r.error, r.wanted, r.written, r.failed, r.requests), ("", 3, ["QZAA", "QZBB", "QZCC"], [], 10))
        self.assertFalse(os.path.exists(old))
        self.assertTrue(os.path.exists(keep))
        self.assertEqual([a["timeframe"] for a in f.asked[:5]], ["1Min", "5Min", "15Min", "1Hour", "1Day"])
        self.assertEqual(f.asked[0]["adjustment"], "split")
        self.assertEqual(f.asked[0]["symbols"], "QZAA,QZBB")
        doc = json_io.read_json(tech_bars_path(self.d, "2026-12-11", "QZAA"))[0]
        self.assertEqual((doc["made"], doc["day"], doc["symbol"]), (now, "2026-12-11", "QZAA"))
        self.assertEqual(doc["bars"]["1m"], [[cal.parse_time("2026-12-10T15:00:00Z"), 2.0, 2.0, 2.0, 2.0, 10.0]])
        self.assertEqual(doc["bars"]["1d"], [[et(PREV, 9, 30), 2.0, 3.0, 1.0, 2.5, 1000.0]])
        r2 = T.tech_bars_cycle(f, self.d, now + 60, cfg)
        self.assertEqual((r2.wanted, r2.requests), (0, 0))
        self.assertEqual(T.tech_bars_cycle(f, self.d, et(cal.parse_date("2026-12-12"), 9, 0), cfg).skipped,
                         "not a trading day")

    def test_a_failed_request_writes_nothing(self):
        cfg = T.TechBarsConfig()
        cfg.symbols = ["QZAA"]
        r = T.tech_bars_cycle(Bars(500), self.d, et(DAY, 9, 0), cfg)
        self.assertEqual((r.written, r.failed), ([], ["QZAA"]))
        self.assertTrue(r.error.startswith("1Min: 1 requests failed: "), r.error)
        self.assertFalse(os.path.exists(tech_bars_path(self.d, "2026-12-11", "QZAA")))


if __name__ == "__main__":
    unittest.main()
