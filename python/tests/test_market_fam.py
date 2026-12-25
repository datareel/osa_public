# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The FAM company fundamentals pieces (python/osa/data/market/fam_fund.py); the whole cycle is byte-checked against the
reference engine by python/tests/test_market_parity.py (market_chain_synth runs 11-14)."""
import json
import math
import unittest

from osa.data.market import fam_fund as ff


class Pieces(unittest.TestCase):
    def test_split_ratio_and_text(self):
        self.assertEqual(ff.split_ratio("1 : 20"), 0.05)
        self.assertEqual(ff.split_ratio("1-for-8"), 0.125)
        self.assertEqual(ff.split_ratio("3/2"), 1.5)
        self.assertIsNone(ff.split_ratio("0:1"))
        self.assertIsNone(ff.split_ratio("one for two"))
        self.assertEqual(ff._ratio_text(0.1), "1-for-10")
        self.assertEqual(ff._ratio_text(1.5), "1.5-for-1")
        self.assertEqual(ff.split_factor_text(0.25), "1:4")
        self.assertEqual(ff.split_factor_text(2), "2:1")

    def test_to_day(self):
        d = ff.days_from_civil(2026, 12, 8)
        self.assertEqual(ff.to_day("12/08/2026"), d)
        self.assertEqual(ff.to_day("2026-12-8"), d)
        self.assertEqual(ff.to_day(d * 86400 + 5), d)
        self.assertIsNone(ff.to_day("13/01/2026"))
        self.assertIsNone(ff.to_day(-5))

    def test_split_calendar_latest_reverse_only(self):
        today = ff.days_from_civil(2026, 12, 8)
        rows = [{"symbol": "qza", "ratio": "1:5", "executionDate": "01/02/2026"},
                {"symbol": "QZA", "ratio": "1:10", "executionDate": "06/02/2026"},
                {"symbol": "QZB", "ratio": "2:1", "executionDate": "06/02/2026"},
                {"symbol": "QZC", "ratio": "1:2", "executionDate": "01/02/2024"}]
        got = ff.split_calendar(rows, today)
        self.assertEqual(list(got), ["QZA"])
        self.assertEqual(got["QZA"], (ff.days_from_civil(2026, 6, 2), 0.1))

    def test_altman_z(self):
        bal = ff.statement_of({"index": ["Total Assets", "Total Liabilities", "Stockholders Equity", "Retained Earnings",
                                         "Current Assets", "Current Liabilities"],
                               "rows": [[100], [60], [40], [10], [50], [30]]})
        inc = ff.statement_of({"index": ["EBIT"], "rows": [[None, 8]]})
        self.assertEqual(ff.altman_z(bal, inc), round(6.56 * .2 + 3.26 * .1 + 6.72 * .08 + 1.05 * 40 / 60, 2))
        dup = ff.statement_of({"index": ["Total Assets", "Total Assets"], "rows": [[1], [2]]})
        self.assertIsNone(ff.altman_z(dup, inc))

    def test_score_and_coverage(self):
        f = {"Trailing_EPS": 2.0, "Forward_EPS": 2.5, "ROE": 0.2, "Profit_Margin": float("nan")}
        score, rows = ff.fam_score(f, 0.5)
        self.assertEqual(len(rows), 15)
        self.assertEqual(score["FAM_Points"], 18)
        self.assertEqual(score["FAM_Points_Available"], 18)
        self.assertEqual(score["FAM_Score"], 100.0)
        self.assertEqual(score["FAM_Rating"], "Limited data")
        self.assertTrue(math.isnan(score["Score_Valuation"]))
        self.assertEqual(rows[3]["Verdict"], "no data")

    def test_assess_toxic(self):
        today = ff.days_from_civil(2026, 12, 8)
        f = {"Price": 0.8, "Exchange": "NMS", "Book_Value": -1.0, "Current_Ratio": 0.5}
        fields, signals = ff.assess(f, {}, today, (today + 20, 0.1), ff.ToxicInputs())
        self.assertEqual(fields["Toxic_Status"], "Toxic")
        self.assertEqual(fields["Upcoming_Reverse_Split"], "1-for-10 on " + ff.iso_day(today + 20))
        self.assertIn("warning signs: Current ratio under 1", fields["Toxic_Reasons"])
        self.assertEqual(len(signals), 12)

    def test_company_tickers_first_wins(self):
        m = ff.parse_company_tickers({"0": {"cik_str": 11, "ticker": "qza"}, "1": {"cik_str": "22", "ticker": "QZA"},
                                      "2": {"cik_str": "0033", "ticker": "QZB"}, "3": {"ticker": "QZC"}})
        self.assertEqual(m, {"QZA": 11, "QZB": 33})

    def test_edgar_profile_ttm(self):
        def fact(start, end, val, form, filed):
            d = {"end": end, "val": val, "form": form, "filed": filed}
            if start:
                d["start"] = start
            return d
        flows = [fact("2025-01-01", "2025-12-31", 100, "10-K", "2026-02-01"),
                 fact("2026-01-01", "2026-06-30", 60, "10-Q", "2026-08-01"),
                 fact("2025-01-01", "2025-06-30", 40, "10-Q", "2025-08-01")]
        facts = {"facts": {"us-gaap": {"NetCashProvidedByUsedInOperatingActivities": {"units": {"USD": flows}},
                                       "LongTermDebt": {"units": {"USD": [fact("", "2026-06-30", 70, "10-Q", "2026-08-01")]}},
                                       "ShortTermBorrowings": {"units": {"USD": [fact("", "2026-06-30", 5, "10-Q", "2026-08-01")]}}}}}
        got = ff.edgar_profile(facts, ff.days_from_civil(2026, 12, 8))
        self.assertEqual(got, {"operatingCashflow": 120.0, "totalDebt": 75.0})
        self.assertEqual(ff.edgar_profile(facts, ff.days_from_civil(2028, 6, 1)), {})

    def test_entry_text_nan_null_and_cache_name(self):
        t = ff.entry_text(5, {"row": {"a": float("nan"), "b": 1.0}, "checks": [], "signals": []})
        self.assertEqual(json.loads(t), {"epoch": 5.0, "row": {"a": None, "b": 1.0}, "checks": [], "signals": []})
        self.assertEqual(ff.cache_name("^QZX"), "IDX_QZX")

    def test_key_fill(self):
        info = {"currentPrice": 3.0, "longName": "", "forwardPE": None}
        filled = ff.fill_profile_keys(info, {"shortName": "QZ Co", "forwardPE": 9.0, "pegRatio": 1.1, "beta": 2})
        self.assertEqual(filled, ["shortName", "forwardPE", "pegRatio"])
        self.assertNotIn("beta", info)


if __name__ == "__main__":
    unittest.main()
