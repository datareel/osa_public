# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The SIP run inputs' pieces (python/osa/data/market/gather.py, screens.py) and the command's refusals. The whole runs are
byte-checked against the reference engine in test_sip_gather_parity.py."""
import io
import json
import math
import os
import unittest

from osa.cli import osa_services
from osa.data.market import gather as G
from osa.data.market import screens as S
from osa.data.market.bars import RawBar, et_day

from .scen import scratch


class Filters(unittest.TestCase):
    def test_codes(self):
        self.assertEqual(S.avg_volume_code("Over 500K"), "sh_avgvol_o500")
        self.assertEqual(S.avg_volume_code("Any"), "")
        with self.assertRaises(ValueError):
            S.avg_volume_code("Over 3 apples")
        self.assertEqual(S.rel_volume_filter(1.5), "sh_relvol_o1.5")
        self.assertEqual(S.rel_volume_filter(0), "")
        self.assertEqual(S.price_over_filter(2.0), "sh_price_o2")
        self.assertEqual(S.price_over_filter(0.5), "")
        self.assertEqual(S.change_up_filter(0.02), "ta_change_u2")
        self.assertEqual(S.change_up_filter(0), "ta_change_u")
        self.assertEqual(S.export_filters("NYSE", "Over 1M", "auto", ["sh_price_o2"]), "exch_nyse,sh_avgvol_o1000,sh_price_o2")
        self.assertEqual(S.export_filters("AMEX", "Any", "usa", []), "exch_amex,geo_usa")

    def test_numbers(self):
        self.assertTrue(math.isnan(S.parse_number("-")))
        self.assertEqual(S.parse_number("12.5%"), 0.125)
        self.assertEqual(S.parse_number("1.2M"), 1.2 * 1e6)
        self.assertEqual(S.parse_number("$1,234"), 1234.0)
        self.assertTrue(math.isnan(S.parse_number("12 %")))


class Frames(unittest.TestCase):
    def test_normalize_and_merge(self):
        t, why = S.raw_from_text('﻿No.,Ticker,Company,Market Cap,Change,Average Volume\r\n'
                                 '1,abc ,Acme,12.5,5.00%,300\r\n2,ABC,Again,1,1%,1\r\n3,b@d,Bad,1,1%,1\r\n4,XYZ,,,-,\r\n')
        self.assertEqual(why, "")
        d = S.normalize(t, True)
        self.assertEqual(d.cols, ["Ticker", "Company", "Market_Cap", "Change", "Avg_Volume"])
        self.assertEqual([r["Ticker"] for r in d.rows], ["ABC", "XYZ"])   # repeated and bad tickers out
        self.assertEqual(d.rows[0]["Market_Cap"], 12.5e6)
        self.assertEqual(d.rows[0]["Avg_Volume"], 300e3)
        self.assertEqual(d.rows[0]["Change"], 0.05)
        self.assertIsNone(d.rows[1]["Company"])
        self.assertIsNone(d.rows[1]["Change"])
        b = S.DFrame(["Ticker", "RSI"], [{"Ticker": "AAA", "RSI": 50.0}, {"Ticker": "XYZ", "RSI": 70.0}])
        m = S.merge_outer(d, b)
        self.assertEqual(m.cols[-1], "RSI")
        self.assertEqual([r["Ticker"] for r in m.rows], ["AAA", "ABC", "XYZ"])
        self.assertEqual(m.rows[0], {"Ticker": "AAA", "RSI": 50.0})
        self.assertNotIn("RSI", m.rows[1])
        self.assertEqual(S.raw_from_text("Name,Price\nA,1\n")[0], None)
        self.assertEqual(S.raw_from_text("  \n")[1], "empty Finviz export (no header row)")

    def test_prescreen_and_csv(self):
        st = S.Settings({"min_price": 2.0, "max_price": 100.0, "min_avg_volume": 1e6})
        df = S.DFrame(["Ticker", "Price", "Avg_Volume", "Rel_Volume", "Change", "Industry", "Source"], [
            {"Ticker": "BBB", "Price": 10.0, "Avg_Volume": 2e6, "Rel_Volume": 5.0, "Change": 0.15, "Industry": "X", "Source": "Finviz"},
            {"Ticker": "AAA", "Price": 10.0, "Avg_Volume": 2e6, "Rel_Volume": 5.0, "Change": 0.15, "Industry": "X", "Source": "Finviz"},
            {"Ticker": "LOW", "Price": 1.0, "Avg_Volume": 2e6, "Source": "Finviz"},
            {"Ticker": "BIG", "Price": 101.0, "Avg_Volume": 2e6, "Source": "Finviz"},
            {"Ticker": "THN", "Price": 5.0, "Avg_Volume": 1e5, "Source": "Finviz"},
            {"Ticker": "MOV", "Price": 5.0, "Avg_Volume": 1e5, "Rel_Volume": None, "Source": "Finviz movers"},
            {"Ticker": "ETF", "Price": 5.0, "Avg_Volume": 2e6, "Industry": "Exchange Traded Fund", "Source": "Finviz"}])
        out = S.prescreen(df, st)
        self.assertEqual([r["Ticker"] for r in out.rows], ["AAA", "BBB", "MOV"])   # best first, then the ticker
        self.assertEqual(out.rows[0]["Pre_Score"], 70.0)
        self.assertEqual(out.rows[2]["Pre_Score"], 0.0)   # 0 / 0 volumes: NaN, counted as 0
        csv, dt = S.frame_csv(out)
        self.assertTrue(csv.startswith("Ticker,Price,Avg_Volume,Rel_Volume,Change,Industry,Source,Pre_Score\n"))
        self.assertEqual(json.loads(dt)["Rel_Volume"], "float64")
        self.assertEqual(S.frame_csv(S.DFrame(["Ticker", "Pre_Score"])), ("Ticker,Pre_Score\n", '{"Ticker":"object","Pre_Score":"object"}\n'))
        self.assertEqual(S.frame_csv(S.DFrame())[0], "\n")

    def test_scan_rows_and_merge(self):
        scan = {"seen": [{"Ticker": "AAA", "Price": 1.0, "Dollar_Volume": 9e9},
                         {"Ticker": "BBB", "Price": 5.0, "Change": 0.4, "Dollar_Volume": 9e9},
                         {"Ticker": "CCC", "Price": 5.0, "Spread_Pct": 9.0, "Dollar_Volume": 9e9},
                         {"Ticker": "DDD", "Price": 5.0, "Dollar_Volume": 1.0, "Source": "scan (pre)"},
                         {"Ticker": "EEE", "Price": 5.0, "Dollar_Volume": 9e9}]}
        st = S.Settings({"alpaca_gainers_min_price": 2.0, "alpaca_gainers_max_spread_pct": 3.0,
                         "alpaca_gainers_min_dollar_volume": 1e6, "alpaca_gainers_top": 2})
        al = S.alpaca_rows(scan, st)
        self.assertEqual([r["Ticker"] for r in al.rows], ["BBB"])   # the price, spread, top and dollar floors
        self.assertEqual(al.rows[0]["Source"], "Alpaca SIP gainers")
        fv = S.DFrame(["Ticker", "Change"], [{"Ticker": "BBB", "Change": 0.1}, {"Ticker": "ZZZ", "Change": None}])
        m = S.merge_alpaca(fv, al)
        self.assertEqual(m.rows[0]["Change"], 0.4)   # the bigger scan move wins
        self.assertEqual(len(m.rows), 2)
        self.assertIs(S.merge_alpaca(S.DFrame(), al), al)


class Pieces(unittest.TestCase):
    def test_bar_line_headlines_earnings(self):
        b = RawBar(t=1797224400, o=10, h=11.5, l=9.25, c=11, v=1234567.9, rec={"vw": 10.5})
        b.day = et_day(b.t)
        self.assertEqual(G.bar_line(b, "ABC", "1y", "1d", False, False),
                         '{"k": "d", "s": "ABC", "d": "2026-12-14", "o": 10.0, "h": 11.5, "l": 9.25, "c": 11.0, '
                         '"v": 1234567.0, "f": 1, "p": "1y", "i": "1d"}')
        self.assertIn('"v": 1234567.9', G.bar_line(b, "ABC", "5d", "5m", True, True))
        self.assertEqual(G.tag_headline("Acme raises guidance after record quarter"), "Earnings, Guidance")
        self.assertEqual(G.tag_headline("Nothing to see"), "General")
        self.assertEqual(G.earnings_epoch("11/5/2026 4:30:00 PM"), 1793914200)   # 16:30 EST
        self.assertIsNone(G.earnings_epoch("13/5/2026"))
        self.assertIsNone(G.earnings_epoch("-"))
        self.assertEqual(G.info_row({"Company": " Acme ", "Market Cap": "1.5B", "Short Float": "-", "Earnings Date": "11/5/2026"}),
                         {"longName": "Acme", "shortName": "Acme", "marketCap": 1.5e9, "earningsTimestamp": 1793854800,
                          "profileSource": "finviz"})
        self.assertEqual(G.info_row({"Company": ""}), {})

    def test_news_fields(self):
        now_ns = 1796742601 * 1000000000
        items = [{"ts": 1796742000, "title": "Acme wins contract", "tags": [], "apis": ["finviz"], "rating": "up_little"},
                 {"ts": 1796700000, "title": "Acme trading halted", "tags": ["Halt"], "apis": ["nasdaq_halts"],
                  "rating": "explode"}]
        nf = G.news_fields(items, now_ns, 3, False)
        self.assertEqual(nf["news_count"], 2)
        self.assertEqual(nf["latest_news"], "Acme wins contract")
        self.assertEqual(nf["news_rating"], "up_little")   # the halt notice is not a catalyst
        self.assertEqual(nf["news_sources"], "finviz, nasdaq_halts")
        self.assertEqual(nf["news_tags"], "Halt, Product")
        self.assertIsNone(G.news_fields([], now_ns, 3, True)["news_newest_ns"])
        tie = G.news_fields([{"ts": 1796742000, "title": "A up", "rating": "up_lot"},
                             {"ts": 1796742000, "title": "A down", "rating": "down_lot"}], now_ns, 3, True)
        self.assertTrue(tie["tie"])
        self.assertTrue(G.news_seen_by(999, 1000))
        self.assertTrue(G.news_seen_by(1000, 1000))
        self.assertFalse(G.news_seen_by(1001, 1000))
        self.assertTrue(G.news_seen_by(0, 1000))
        self.assertEqual(G.about_symbol({"subjects": ["abc"]}, "ABC"), 1)
        self.assertEqual(G.about_symbol({"subjects": []}, "ABC"), 0)
        self.assertEqual(G.about_symbol({}, "ABC"), -1)

    def test_effective_lists_add_the_run_tickers(self):
        d = scratch("sip_gather_eff")
        with open(os.path.join(d, "etf.json"), "w") as f:
            f.write('{"selected": ["soxl", " TQQQ "], "generated_epoch": 1796741000, "generated": "x"}')
        rec = G.effective_record(d + "/etf.json", 1796742601)
        self.assertEqual(rec["selected"], ["SOXL", "TQQQ"])
        self.assertEqual(rec["age_hours"], 0.445)
        self.assertEqual(G.effective_record(d + "/none.json", 1796742601)["error"], "missing")
        with open(os.path.join(d, "bad.json"), "w") as f:
            f.write('{"selected": [], "generated_epoch": "soon"}')
        self.assertEqual(G.effective_record(d + "/bad.json", 1)["error"], "bad file")
        st = {"model_params": {"sip": {"etf_max_age_hours": 30, "etf_denylist": ["TQQQ"], "premium_max_age_hours": 30,
                                       "premium_allowlist": ["NVDA"]}},
              "etf_effective": rec, "premium_effective": G.effective_record(d + "/none.json", 1796742601)}
        self.assertEqual(G.run_tickers(st), ["SOXL", "NVDA"])

    def test_driver_runs_pruned_only_after_archiving(self):
        d = scratch("sip_gather_prune")

        def make(drv):
            for i in range(23):
                os.makedirs(os.path.join(drv, "20261211_10%02d00" % i))
        make(os.path.join(d, "off"))
        self.assertEqual(len(G.prune_driver_runs(os.path.join(d, "off"), 20, "")), 3)
        self.assertFalse(os.path.exists(os.path.join(d, "off", "20261211_100000")))
        self.assertTrue(os.path.exists(os.path.join(d, "off", "20261211_100300")))
        make(os.path.join(d, "on"))
        os.makedirs(os.path.join(d, "arch", "replay"))
        open(os.path.join(d, "on", "20261211_100100", ".archived"), "w").close()
        gone = G.prune_driver_runs(os.path.join(d, "on"), 20, os.path.join(d, "arch"))
        self.assertEqual(len(gone), 1)
        self.assertFalse(os.path.exists(os.path.join(d, "on", "20261211_100100")))
        self.assertTrue(os.path.exists(os.path.join(d, "on", "20261211_100000")))
        self.assertTrue(os.path.exists(os.path.join(d, "on", "20261211_100200")))


class PartialScreens(unittest.TestCase):
    def test_partial_finviz_screens_are_usable_all_failed_is_not(self):
        part = G.Screens()
        part.asked, part.failed = 12, 1
        part.universe.rows.append({})
        self.assertTrue(G.screens_usable(part))
        none = G.Screens()
        none.asked, none.failed = 12, 12
        none.universe.rows.append({})
        self.assertFalse(G.screens_usable(none))
        empty = G.Screens()
        empty.asked, empty.failed = 4, 1
        self.assertFalse(G.screens_usable(empty))
        t = G.ExportTally()
        self.assertEqual(G.exports_error(part, t), "1 of 12 exports failed")
        t.rate_limited, t.last_limited = 3, "rate limited: finviz blocked 60 s"
        self.assertEqual(G.exports_error(part, t), "1 of 12 exports failed (3 rate limited: rate limited: finviz blocked 60 s)")


class Command(unittest.TestCase):
    def setUp(self):
        self.d = scratch("sip_gather_cmd")
        self.env = os.environ.get("OSA_PUBLIC_DATA")
        os.environ["OSA_PUBLIC_DATA"] = self.d

    def tearDown(self):
        if self.env is None:
            os.environ.pop("OSA_PUBLIC_DATA", None)
        else:
            os.environ["OSA_PUBLIC_DATA"] = self.env

    def run_cmd(self, *argv):
        from osa.data.market import gather_cli
        o, e = io.StringIO(), io.StringIO()
        return gather_cli.main(list(argv), o, e), o.getvalue(), e.getvalue()

    def test_live_refused(self):
        rc, _o, e = self.run_cmd("--live")
        self.assertEqual(rc, 2)
        self.assertIn("sip gather is disabled", e)
        rc, _o, e = self.run_cmd("--live", "--out", os.path.join(self.d, "out"))
        self.assertEqual(rc, 2)

    def test_replay_needs_now_and_a_folder(self):
        rc, _o, e = self.run_cmd("--recorded", os.path.join(self.d, "none"))
        self.assertEqual(rc, 64)
        rc, _o, e = self.run_cmd("--recorded", os.path.join(self.d, "none"), "--now", "1796742601")
        self.assertEqual(rc, 64)
        self.assertIn("index.tsv", e)
        self.assertEqual(self.run_cmd("stray")[0], 64)

    def test_no_data_root(self):
        os.environ.pop("OSA_PUBLIC_DATA", None)
        self.assertEqual(self.run_cmd("--recorded", "x", "--now", "1")[0], 2)

    def test_dispatch(self):
        os.environ.pop("OSA_PUBLIC_DATA", None)
        self.assertEqual(osa_services.main(["sip", "gather", "--recorded", "x", "--now", "1"], io.StringIO()), 2)


if __name__ == "__main__":
    unittest.main()
