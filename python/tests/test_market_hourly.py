# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The whole market's volume by the hour (osa.data.market.hourly, the engine's market_hourly.h): the hour marks and
their volume basis, the common stock rule, the hourly volume picks, the newest picks and the half hour bar store, on
synthetic snapshots and a scripted bars fetcher (invented tickers QZ00..QZ11 and the like)."""
import json
import math
import os
import shutil
import tempfile
import unittest

from osa.calendar import market as cal
from osa.core import json_io
from osa.data.market import hourly as H
from osa.data.news.source import Fetcher, Response

DAY = cal.parse_date("2026-12-22")   # a Tuesday
NAN = float("nan")


def et(d, minute, sec=0):
    return cal.from_et(cal.parse_date(d) if isinstance(d, str) else d, minute, sec)


def snapshot(bar_day, vol_base):
    """12 stocks QZ00..QZ11: day volume vol_base x (i + 1), price 10 + i, last close 9 + i; daily bar of bar_day"""
    s = {}
    for i in range(12):
        s["QZ%02d" % i] = {"dailyBar": {"t": bar_day + "T05:00:00Z", "c": 10 + i, "v": vol_base * (i + 1)},
                           "latestTrade": {"p": 10 + i, "t": "x"}, "prevDailyBar": {"c": 9 + i, "v": 1000000}}
    s["QZNP"] = {"dailyBar": {"t": bar_day + "T05:00:00Z", "v": 5}}   # no last trade: left out
    s["_source"] = "alpaca_sip"
    return s


def put(d, t, snap):
    json_io.atomic_write(d + "/%d.json" % t, json.dumps(snap))


def read(p):
    return json_io.read_json(p)[0]


class Base(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.d)


class HourMarks(Base):
    def test_take_the_nearest_snapshot_and_test_the_basis(self):
        snaps, marks = self.d + "/snaps", self.d + "/marks"
        os.makedirs(snaps)
        put(snaps, et(DAY, 240, 30), snapshot("2026-12-21", 7))
        put(snaps, et(DAY, 298), snapshot("2026-12-22", 1))   # 04:58: 2 minutes off
        put(snaps, et(DAY, 303), snapshot("2026-12-22", 2))   # 05:03: 3 minutes off
        for m, v in ((480, 50), (540, 100), (600, 1000), (660, 1500), (960, 5000), (1020, 5100), (1080, 5200)):
            put(snaps, et(DAY, m), snapshot("2026-12-22", v))
        self.assertTrue(H.hour_marks_cycle(snaps, marks, et(DAY, 241)).skipped)
        r = H.hour_marks_cycle(snaps, marks, et(DAY, 18 * 60 + 5))
        self.assertEqual(r.error, "")
        self.assertEqual(r.marked, [4, 5, 8, 9, 10, 11, 16, 17, 18])
        self.assertEqual(r.missed, [6, 7, 12, 13, 14, 15])
        text = json_io.read_text(marks + "/2026-12-22.json")
        self.assertTrue(text.startswith('{"day":"2026-12-22","marks":{"04":{'))   # the engine's sorted compact JSON
        doc = json.loads(text)
        m = doc["marks"]
        self.assertEqual(doc["schema"], "hour_marks/1")
        self.assertEqual(m["05"]["snapshot"], et(DAY, 298))
        self.assertEqual(m["05"]["snapshot_et"], "2026-12-22T04:58:00")
        self.assertEqual(m["04"]["values"]["QZ00"], [0, 10.0, 10.0])   # a stale daily bar: its close is the last close
        self.assertEqual(m["04"]["volume_basis"], "regular_only")
        self.assertEqual(m["05"]["volume_basis"], "incl_ext")
        self.assertNotIn("QZNP", m["05"]["values"])
        self.assertNotIn("_source", m["05"]["values"])
        self.assertEqual(m["10"]["values"]["QZ01"], [2000, 11.0, 10.0])
        self.assertIn('"QZ01":[2000,11.0,10.0]', text)
        self.assertEqual((doc["premarket_test"]["result"], doc["premarket_test"]["hour"]), ("incl_ext", 5))
        self.assertEqual((doc["postmarket_test"]["result"], doc["postmarket_test"]["grew"]), ("incl_ext", 12))
        self.assertEqual((m["10"]["volume_basis"], m["17"]["volume_basis"], m["17"]["provider"]),
                         ("incl_ext", "incl_ext", "alpaca_sip"))
        r2 = H.hour_marks_cycle(snaps, marks, et(DAY, 18 * 60 + 10))
        self.assertEqual((r2.marked, r2.file), ([], ""))
        self.assertTrue(H.hour_marks_cycle(snaps, marks, et("2026-12-26", 600)).skipped)

    def test_premarket_without_volume_is_regular_only(self):
        snaps, marks = self.d + "/snaps", self.d + "/marks"
        os.makedirs(snaps)
        for h in range(4, 10):
            put(snaps, et(DAY, h * 60), snapshot("2026-12-21", 9))
        H.hour_marks_cycle(snaps, marks, et(DAY, 8 * 60 + 5))
        self.assertEqual(read(marks + "/2026-12-22.json")["premarket_test"]["result"], "pending")
        H.hour_marks_cycle(snaps, marks, et(DAY, 9 * 60 + 5))
        doc = read(marks + "/2026-12-22.json")
        self.assertEqual(doc["premarket_test"]["result"], "regular_only")
        self.assertEqual(doc["marks"]["09"]["values"]["QZ03"][0], 0)


class StockKind(Base):
    def test_keeps_the_common_stocks(self):
        for sym, name, ex, k in (("QZAA", "Qz Aa Inc. Common Stock", "NASDAQ", 0),
                                 ("QZB.B", "Qz Holdings Inc. Class B", "NYSE", 0),
                                 ("QZSP", "QZ S&P 500 ETF Trust", "ARCA", 1),
                                 ("QZXY", "Something Income Trust", "NYSE", 1),
                                 ("QZAB", "QZ Holdings", "BATS", 1),
                                 ("QZABW", "QZ Holdings Warrants", "NASDAQ", 2),
                                 ("QZABU", "QZ Holdings", "NASDAQ", 2),
                                 ("QZA.WS", "QZ Holdings", "NYSE", 2),
                                 ("QZAC", "QZ Ventures Acquisition Corp. II", "NYSE", 2),
                                 ("QZBLX", "QZ Bull 2X Shares", "NASDAQ", 1)):
            self.assertEqual(H.stock_kind(sym, name, ex), k, sym)
        json_io.atomic_write(self.d + "/assets.json", json.dumps([
            {"symbol": "QZAA", "name": "Qz Aa Inc.", "exchange": "NASDAQ"},
            {"symbol": "QZSP", "name": "QZ S&P 500 ETF Trust", "exchange": "ARCA"}]))
        k, why = H.stock_kinds(self.d + "/assets.json")
        self.assertEqual(k, {"QZAA": 0, "QZSP": 1})
        self.assertEqual(H.stock_kinds(self.d + "/none.json")[0], {})


def hv_day(vol):
    return {"schema": "halfhour_bars/1", "symbols": {s: [v] * H.SLOTS for s, v in vol.items()}}


class HvPicks(Base):
    def test_rank_the_last_hour_by_its_growth(self):
        base = {s: 2000 for s in ("QZAA", "QZBB", "QZCC", "QZDD", "QZFN")}
        base["QZLO"] = 1
        days = [hv_day(base)] * 20
        kinds = {"QZAA": 0, "QZBB": 0, "QZCC": 0, "QZDD": 0, "QZFN": 1, "QZLO": 0}
        td = H.HvToday()

        def put_t(s, v, close):
            v = v + [0] * (H.SLOTS - len(v))
            td.vol[s] = [float(x) for x in v]
            td.close[s] = [close if x > 0 else NAN for x in v]
        put_t("QZAA", [2000, 2000, 10000, 10000], 10.5)   # rel 5, relp 1: growth 5
        put_t("QZBB", [0, 0, 8000, 8000], 10.2)           # rel 4, relp 0: growth 80
        put_t("QZCC", [2000, 2000, 4000, 4000], 10.0)     # rel 2: not picked
        put_t("QZDD", [2000, 2000, 18000, 18000], 12.0)   # change 20%: not picked
        put_t("QZFN", [0, 0, 9000, 9000], 10.0)           # a fund
        put_t("QZLO", [0, 0, 9000, 9000], 10.0)           # mean day volume 32
        pc = {s: 10.0 for s in kinds}
        o = H.hv_picks_compute(td, 4, days, pc, {"QZAA": 12000}, kinds)
        self.assertEqual((o["schema"], o["store_days"], o["universe"], len(o["picks"])), ("hv_picks/1", 20, 4, 2))
        self.assertEqual((o["picks"][0]["symbol"], o["picks"][0]["growth"], o["picks"][0]["rank"]), ("QZBB", 80.0, 1))
        a = o["picks"][1]
        self.assertEqual(a["symbol"], "QZAA")
        for k, x in (("shares", 20000), ("normal", 4000.0), ("rel", 5.0), ("rel_prev", 1.0), ("change", 0.05),
                     ("dollars", 210000), ("avg_volume", 64000), ("day_volume", 12000)):
            self.assertEqual(a[k], x, k)
        self.assertIsInstance(a["shares"], int)
        self.assertEqual(o["x_score"]["QZAA"], 83.333333)
        self.assertIn("QZDD", o["x_score"])
        self.assertNotIn("QZFN", o["x_score"])
        self.assertNotIn("QZLO", o["x_score"])
        self.assertEqual(len(H.hv_picks_compute(td, 1, days, pc, {}, kinds)["picks"]), 0)
        o2 = H.hv_picks_compute(td, 4, days[:5], pc, {}, kinds)
        self.assertEqual((o2["picks"], o2["why"]), ([], "the bar store has 5 days (needs 20)"))
        c = H.HvPicksConfig()
        c.min_days, c.min_avg_volume = 1, 0
        t2 = H.HvToday()
        for s in ("QZZZ", "QZMM"):
            t2.vol[s] = [0.0] * H.SLOTS
            t2.vol[s][3] = 8000.0
            t2.close[s] = [10.0] * H.SLOTS
        o3 = H.hv_picks_compute(t2, 4, [hv_day({"QZZZ": 1000, "QZMM": 1000})], {"QZZZ": 10, "QZMM": 10}, {},
                                {"QZZZ": 0, "QZMM": 0}, c)
        self.assertEqual([p["symbol"] for p in o3["picks"]], ["QZMM", "QZZZ"])
        self.assertEqual(H.hv_picks_compute(t2, 0, [], {}, {}, {})["why"], "no finished slot")

    def test_newest_reads_the_last_half_hour(self):
        d = H.hv_picks_dir(self.d, "2026-12-22")
        os.makedirs(d)
        for at in ("10:00", "10:30"):
            json_io.atomic_write(d + "/" + at.replace(":", "") + ".json",
                                 json.dumps({"schema": "hv_picks/1", "at": at, "picks": []}))
        self.assertEqual(H.newest_hv_picks(self.d, et(DAY, 640))["at"], "10:30")
        self.assertEqual(H.newest_hv_picks(self.d, et(DAY, 620))["at"], "10:00")
        self.assertIsNone(H.newest_hv_picks(self.d, et(DAY, 700)))
        self.assertIsNone(H.newest_hv_picks(self.d, et("2026-12-23", 640)))


class BarsFetcher(Fetcher):
    """every stock asked gets one 09:30 ET bar of 2026-12-22 and one of 19:30 ET"""

    def __init__(self, body=None):
        self.urls = []
        self.body = body or json.dumps({"bars": {"QZ00": [
            {"t": "2026-12-22T14:30:00Z", "o": 1, "h": 1, "l": 1, "c": 1, "v": 100},
            {"t": "2026-12-23T00:30:00Z", "o": 1, "h": 1, "l": 1, "c": 1, "v": 40}]}, "next_page_token": None})

    def get(self, req):
        self.urls.append("".join(k + "=" + v + "&" for k, v in req.params))
        return Response(200, self.body)


def assets(path, n=12, fund=11):
    json_io.atomic_write(path, json.dumps([{"symbol": "QZ%02d" % i, "name": "Stock QZ%02d" % i,
                                            "exchange": "ARCA" if i == fund else "NYSE"} for i in range(n)]))


class HourlyBars(Base):
    def test_store_fills_whole_days_outside_the_session(self):
        snaps = self.d + "/snaps"
        os.makedirs(snaps)
        put(snaps, et(DAY, 600), snapshot("2026-12-22", 10))
        f = BarsFetcher()
        cfg = H.HourlyBarsConfig()
        cfg.days = 2
        assets(self.d + "/assets.json")
        cfg.assets_file = self.d + "/assets.json"
        s = H.hourly_bars_cycle(f, snaps, H.hourly_bars_dir(self.d), et("2026-12-23", 600), cfg)
        self.assertTrue(s.skipped)
        self.assertEqual(f.urls, [])
        r = H.hourly_bars_cycle(f, snaps, H.hourly_bars_dir(self.d), et("2026-12-23", 480), cfg)
        self.assertEqual(r.error, "")
        self.assertEqual(r.symbols, 11)
        self.assertEqual(r.filled, ["2026-12-21", "2026-12-22"])
        self.assertEqual(len(f.urls), 2)
        self.assertIn("timeframe=30Min", f.urls[0])
        self.assertIn("QZ00", f.urls[0])
        text = json_io.read_text(H.hourly_bars_dir(self.d) + "/2026-12-22.json")
        d = json.loads(text)
        self.assertEqual((d["schema"], d["asked"]), ("halfhour_bars/1", 11))
        self.assertEqual(d["closes"]["QZ00"][11], 1.0)
        self.assertIsNone(d["closes"]["QZ00"][12])
        self.assertEqual((d["symbols"]["QZ00"][11], d["symbols"]["QZ00"][31], len(d["symbols"]["QZ00"])), (100, 40, 32))
        self.assertTrue(text.startswith('{"asked":11,"closes":{"QZ00":[null,'))
        self.assertEqual(read(H.hourly_bars_dir(self.d) + "/2026-12-21.json")["symbols"], {})
        r2 = H.hourly_bars_cycle(f, snaps, H.hourly_bars_dir(self.d), et("2026-12-23", 490), cfg)
        self.assertEqual(len(f.urls), 2)
        self.assertTrue(r2.skipped)
        self.assertEqual([H.slot_of_minute(m) for m in (239, 240, 1199, 1200)], [-1, 0, 31, -1])


class HvPicksCycle(Base):
    """the job's pass: the stored days, the newest snapshot's prior closes (split-adjusted), today's bars"""

    def test_cycle_writes_the_half_hours_picks_once(self):
        out_root = self.d + "/out"
        bdir = H.hourly_bars_dir(self.d)
        os.makedirs(bdir)
        day = cal.days_from_civil(DAY)
        n = 0
        while n < 20:
            day -= 1
            x = cal.civil_from_days(day)
            if cal.is_trading_day(x):
                json_io.atomic_write(bdir + "/" + cal.iso(x) + ".json", json.dumps(hv_day({"QZ00": 2000, "QZ01": 2000})))
                n += 1
        assets(out_root + "/var/osa_sip/cache/alpaca_assets.json")
        now = et(DAY, 6 * 60 + 2)
        os.makedirs(out_root + "/market/snapshots/sip")
        put(out_root + "/market/snapshots/sip", now - 60, snapshot("2026-12-22", 10))
        json_io.atomic_write(out_root + "/market/splits.json", json.dumps({"schema": "splits/1", "splits": [
            {"symbol": "QZ01", "ex_date": "2026-12-22", "new_rate": 2, "old_rate": 1}]}))
        body = json.dumps({"bars": {s: [{"t": _utc(et(DAY, m)), "o": 1, "h": 1, "l": 1,
                                         "c": c, "v": v} for m, v in ((300, 2000), (330, 2000))]
                                    for s, c in (("QZ00", 9.3), ("QZ01", 5.0))}, "next_page_token": None})
        f = BarsFetcher(body)
        r = H.hv_picks_cycle(f, self.d, out_root, now)
        self.assertEqual(r.error, "")
        self.assertEqual((r.universe, r.requests), (2, 1))
        self.assertIn("timeframe=30Min", f.urls[0])
        self.assertTrue(r.file.endswith("/market/hourly/picks/2026-12-22/0600.json"))
        doc = read(r.file)
        self.assertEqual((doc["at"], doc["slot"], doc["asked"], doc["with_bars"], doc["day"]), ("06:00", 4, 2, 2, "2026-12-22"))
        self.assertEqual(doc["made"], cal.et_iso(now))
        # QZ00: hour 4000 / normal 4000 = rel 1: no pick; QZ01's prior close 10 halved by the split: 5 -> change 0
        self.assertEqual(doc["picks"], [])
        self.assertEqual(sorted(doc["x_score"]), [])
        self.assertTrue(H.hv_picks_cycle(f, self.d, out_root, now + 30).skipped.endswith("is made"))
        self.assertTrue(H.hv_picks_cycle(f, self.d, out_root, et(DAY, 6 * 60 + 56, 30)).skipped.endswith("(more than 25 minutes)"))
        self.assertTrue(H.hv_picks_cycle(f, self.d, out_root, et(DAY, 4 * 60 + 20)).skipped.startswith("before"))
        self.assertIsNotNone(H.newest_hv_picks(self.d, now + 60))
        p = H.hv_picks_from_store(self.d, "2026-12-21", 600, {"QZ00": 10.0}, {"QZ00": 0})
        self.assertEqual((p["at"], p["day"]), ("10:00", "2026-12-21"))
        self.assertEqual(p["store_days"], 19)
        self.assertEqual(H.hv_picks_from_store(self.d, "2026-12-22", 600, {}, {})["why"], "no stored day 2026-12-22")


def _utc(t):
    import time
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))


if __name__ == "__main__":
    unittest.main()
