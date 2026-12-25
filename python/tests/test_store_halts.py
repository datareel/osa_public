# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The halt store (the engine's store/halts, test_switches a493_halts_come_from_the_news_store) and the plan row's
A489/A258 fields (store/market_source): invented tickers and items."""
import json
import math
import os
import unittest

from osa.calendar import market as cal
from osa.store import (FileHaltSource, FixedHaltSource, Halt, PlanRow, add_news_ratings, is_fund_name, long_plan_csv,
                       parse_plan_csv, plan_row_from_json, plan_twin_path, session_list_rows)
from tests import scen


class Halts(unittest.TestCase):
    def test_a493_halts_come_from_the_news_store(self):
        prod_root = scen.scratch("sw_halt_store")
        f, rec = prod_root + "/news/items/2026-12-23.jsonl", prod_root + "/inputs.jsonl"
        os.makedirs(prod_root + "/news/items", exist_ok=True)

        def line(sym, time, fetched, resumed):
            with open(f, "a") as fh:
                fh.write(json.dumps({"id": "x", "symbols": [sym], "time": time, "title": sym + " trading halted (LUDP)",
                                     "kind": "halt", "fetched": fetched,
                                     "extra": {"reason": "LUDP", "resumed": resumed}}) + "\n")
        day = cal.Date(2026, 12, 23)

        def at(m):
            return cal.from_et(day, m)
        line("QZBL", "2026-12-23T14:30:37Z", "2026-12-23T14:31:02Z", "12/23/2026")
        with open(f, "a") as fh:
            fh.write('{"id":"n","kind":"news","symbols":["QZBL"],"title":"no \\"halt\\" item"}\n')
        s = FileHaltSource(prod_root, day, rec)
        self.assertEqual(s.get("QZBL", at(571)).halted, 0)        # fetched at 9:31:02
        h = s.get("QZBL", at(572))
        self.assertEqual(h.halted, at(570) + 37)
        self.assertEqual(h.resumed, 0)                            # only the date is said
        self.assertEqual(s.get("QZAA", at(572)).halted, 0)
        line("QZBL", "2026-12-23T14:30:37Z", "2026-12-23T14:41:01Z", "12/23/2026 09:40:37")
        self.assertEqual(s.get("QZBL", at(581)).resumed, 0)
        self.assertEqual(s.get("QZBL", at(583)).resumed, at(580) + 37)   # first asked at 9:43, known at 9:41:01
        again = FileHaltSource(prod_root, day, rec)                     # a restart sees each at the same minute
        self.assertEqual(again.get("QZBL", at(572)).resumed, 0)
        self.assertEqual(again.get("QZBL", at(582)).resumed, 0)
        self.assertEqual(again.get("QZBL", at(583)).resumed, at(580) + 37)
        self.assertEqual(FileHaltSource(prod_root + "/none", day).get("QZBL", at(583)).halted, 0)

    def test_fixed_source(self):
        s = FixedHaltSource({"QZAA": [(100, Halt(90, 0, "a")), (200, Halt(90, 300, "b"))]})
        self.assertEqual(s.get("QZAA", 50).halted, 0)
        self.assertEqual(s.get("QZAA", 150).text, "a")
        self.assertEqual(s.get("QZAA", 250).resumed, 300)


class PlanRowFields(unittest.TestCase):
    def test_fund_names(self):
        for name in ("QZ Bull 3X Shares ETF", "ProShares UltraPro QZ", "iShares QZ Trust", "SPDR QZ Fund", "QZ ETNs"):
            self.assertTrue(is_fund_name(name), name)
        for name in ("Qzetfo Inc", "QZ Holdings", ""):
            self.assertFalse(is_fund_name(name), name)

    def test_csv_and_json_fields(self):
        text = ("Ticker,Company,Buy_Start,Stop_Exit,Entry_State,Session_Phase,Session_Day,Toxicity,Toxicity_Reasons\n"
                "QZAA,QZ Bull ETF,10,9,Missed,pre,2026-12-23,35,price under $1\n"
                "QZBB,QZ Corp,5,4.5,,pre,2026-12-24,,\n")
        rows = parse_plan_csv(text, 7)
        self.assertEqual([r.symbol for r in rows], ["QZAA", "QZBB"])
        a, b = rows
        self.assertEqual((a.entry_state, a.session_phase, a.toxicity, a.toxicity_why, a.fund),
                         ("Missed", "pre", 35.0, "price under $1", True))
        self.assertTrue(math.isnan(b.toxicity))
        self.assertFalse(b.fund)
        self.assertEqual([r.symbol for r in session_list_rows(rows, "pre", "2026-12-23")], ["QZAA"])
        self.assertEqual(session_list_rows(rows, "post", "2026-12-23"), [])
        add_news_ratings(rows, "Ticker,News_Hot_Rating,News_Hot_Time\nQZBB,up_lot,2026-12-23T13:00:00Z\nQZAA,,\n")
        self.assertEqual((a.news_rating, b.news_rating, b.news_time), ("", "up_lot", "2026-12-23T13:00:00Z"))
        j = plan_row_from_json({"ticker": "QZCC", "entry_state": "Below stop", "toxicity": 12, "toxicity_why": "x",
                                "fund": True, "news_rating": "explode", "news_time": "t"})
        self.assertEqual((j.entry_state, j.toxicity, j.toxicity_why, j.fund, j.news_rating, j.news_time),
                         ("Below stop", 12.0, "x", True, "explode", "t"))
        self.assertFalse(plan_row_from_json({"fund": 1}).fund)
        self.assertEqual(PlanRow().session_phase, "")

    def test_paths(self):
        root = scen.scratch("plan_paths")
        rep = os.path.join(root, "screeners", "sip", "reports")
        os.makedirs(rep, exist_ok=True)
        self.assertEqual(long_plan_csv(root, "pre", False), os.path.join(rep, "sip_daytrade_top10.csv"))
        self.assertEqual(long_plan_csv(root, "pre", True), os.path.join(rep, "sip_daytrade_top10_pre.csv"))
        self.assertEqual(long_plan_csv(root, "regular", True), os.path.join(rep, "sip_daytrade_top10.csv"))
        open(os.path.join(rep, "sip_daytrade_top10_regular.csv"), "w").close()
        self.assertEqual(long_plan_csv(root, "regular", True), os.path.join(rep, "sip_daytrade_top10_regular.csv"))
        self.assertEqual(long_plan_csv(root, "closed", True), os.path.join(rep, "sip_daytrade_top10.csv"))
        self.assertEqual(plan_twin_path(os.path.join(rep, "a.csv")),
                         os.path.join(root, "var", "internal", "screeners", "sip", "reports", "a.csv"))
        self.assertEqual(plan_twin_path(os.path.join(root, "a.csv")), "")


if __name__ == "__main__":
    unittest.main()
