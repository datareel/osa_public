# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""OSA's own company ratios, the EPS context flag and the A219 FAM score (osa.data.market.fam_calc) on synthetic
companies: 8 quarters (oldest first) of net income, revenue, operating cash flow, operating income and EPS, quarterly
capex, one balance sheet (values in millions). The whole cache entry is checked byte for byte against the reference
engine by tests/test_market_parity.py (market_chain_synth, the fam-fundamentals runs)."""
import copy
import math
import unittest

from osa.data.market.fam_calc import CalcInputs, apply_osa, osa_calc, osa_check_rows
from osa.data.market.fam_fund import days_from_civil

TODAY = days_from_civil(2026, 12, 21)
ENDS = ["2024-12-31", "2025-03-31", "2025-06-30", "2025-09-30", "2025-12-31", "2026-03-31", "2026-06-30", "2026-09-30"]
STARTS = ["2024-10-01", "2025-01-01", "2025-04-01", "2025-07-01", "2025-10-01", "2026-01-01", "2026-04-01", "2026-07-01"]


def synth(ni, rev, ocf, op, eps, capex=1, cash=1000, debt=0, equity=2000, cur_a=2000, cur_l=500, assets=4000, impair=0):
    return dict(ni=ni, rev=rev, ocf=ocf, op=op, eps=eps, capex=capex, cash=cash, debt=debt, equity=equity, cur_a=cur_a,
                cur_l=cur_l, assets=assets, impair=impair)


def synth_facts(s):
    g = {}

    def dur(tag, q, unit="USD", scale=1e6):
        g.setdefault(tag, {"units": {}})["units"][unit] = [
            {"start": STARTS[i], "end": ENDS[i], "val": q[i] * scale, "form": "10-Q", "filed": "2026-11-01"}
            for i in range(len(q))]

    def inst(tag, x):
        g[tag] = {"units": {"USD": [{"end": "2026-09-30", "val": x * 1e6, "form": "10-Q", "filed": "2026-11-01"}]}}
    dur("NetIncomeLoss", s["ni"])
    dur("Revenues", s["rev"])
    dur("NetCashProvidedByUsedInOperatingActivities", s["ocf"])
    dur("OperatingIncomeLoss", s["op"])
    dur("EarningsPerShareDiluted", s["eps"], "USD/shares", 1)
    dur("PaymentsToAcquirePropertyPlantAndEquipment", [s["capex"]] * 8)
    dur("AssetImpairmentCharges", [0, 0, 0, 0, 0, 0, 0, s["impair"]])
    inst("CashAndCashEquivalentsAtCarryingValue", s["cash"])
    inst("LongTermDebt", s["debt"])
    inst("StockholdersEquity", s["equity"])
    inst("AssetsCurrent", s["cur_a"])
    inst("LiabilitiesCurrent", s["cur_l"])
    inst("Assets", s["assets"])
    return {"cik": 1, "facts": {"us-gaap": g}}


def synth_calc(s, edit=None):
    f = synth_facts(s)
    c = CalcInputs()
    c.facts, c.today, c.price, c.price_from, c.profile_shares = f, TODAY, 10.0, "OSA daily bars", 100e6
    if edit:
        edit(f, c)
    return osa_calc(c)


PROFIT = synth([100, 100, 100, 100, 110, 110, 110, 110], [1000, 1000, 1000, 1000, 1100, 1100, 1100, 1100], [150] * 8,
               [120, 120, 120, 120, 140, 140, 140, 140], [1, 1, 1, 1, 1.1, 1.1, 1.1, 1.1])


def val(c, k):
    return c["values"].get(k, math.nan)


class FamCalc(unittest.TestCase):
    def near(self, a, b, tol=1e-9):
        self.assertLessEqual(abs(a - b), tol, "%r vs %r" % (a, b))

    def test_negative_equity_ratios_na(self):
        s = synth([-50, -50, -50, -50, -40, -40, -40, -40], [100] * 8, [-10] * 8, [-30] * 8,
                  [-.5, -.5, -.5, -.5, -.4, -.4, -.4, -.4], equity=-500, debt=800)
        c = synth_calc(s)
        for k in ("OSA_Debt_To_Equity", "OSA_ROE", "OSA_PB"):
            self.assertEqual(c["texts"][k], "n/a (negative equity)")
        rows = osa_check_rows(c, {})
        de = [r for r in rows if r["Check"] == "Debt / equity"][0]
        self.assertEqual(de["OSA_Calc"], "n/a (negative equity)")
        self.assertFalse(de["Applies"])

    def test_eps_flag_cash_positive(self):
        c = synth_calc(synth([-10] * 8, [100] * 8, [20] * 8, [-5] * 8, [-.1] * 8))
        self.assertEqual((c["eps"]["flag"], c["eps"]["points"]), ("loss, cash positive", 4))

    def test_eps_flag_one_time_charge(self):
        c = synth_calc(synth([10] * 7 + [-200], [100] * 8, [-5] * 8, [12] * 8, [.1] * 7 + [-2], impair=190))
        self.assertEqual(c["eps"]["flag"], "one-time charge")
        self.assertGreaterEqual(c["eps"]["points"], 2)

    def test_eps_flag_growth_stage_funded(self):
        c = synth_calc(synth([-20] * 8, [50, 55, 60, 65, 80, 90, 100, 110], [-10] * 8, [-20] * 8, [-.2] * 8, cash=2000))
        self.assertEqual((c["eps"]["flag"], c["eps"]["points"]), ("growth stage, funded", 3))

    def test_eps_flag_burning_cash_and_deteriorating(self):
        c = synth_calc(synth([-10, -10, -10, -10, -20, -30, -40, -50], [100, 100, 100, 100, 90, 80, 70, 60], [-30] * 8,
                             [-10, -10, -10, -10, -20, -30, -40, -50], [-.1, -.1, -.1, -.1, -.2, -.3, -.4, -.5], cash=100))
        self.assertEqual((c["eps"]["flag"], c["eps"]["trend"], c["eps"]["points"]),
                         ("loss, burning cash", "deteriorating", 0))

    def test_eps_flag_turning_profitable(self):
        c = synth_calc(synth([-30, -30, -30, -30, -30, -20, 5, 8], [100] * 8, [-10] * 8, [-30, -30, -30, -30, -30, -20, 5, 8],
                             [-.3, -.3, -.3, -.3, -.3, -.2, .05, .08]))
        self.assertEqual((c["eps"]["trend"], c["eps"]["flag"], c["eps"]["points"]), ("turning profitable", "loss, funded", 4))
        self.assertEqual(c["eps"]["label"], "loss, funded; turning profitable")

    def test_profitable_has_no_flag(self):
        c = synth_calc(synth([10, 10, 10, 10, 12, 12, 12, 12], [100, 100, 100, 100, 110, 110, 110, 110], [15] * 8,
                             [12, 12, 12, 12, 14, 14, 14, 14], [.1, .1, .1, .1, .12, .12, .12, .12]))
        self.assertEqual(c["eps"]["label"], "")
        self.assertEqual(c["eps"]["points"], 5)
        self.near(c["values"]["OSA_EPS_Growth"], 0.2)
        self.near(c["values"]["OSA_PE"], 10 / 0.48)

    def test_split_after_the_filings_is_applied(self):
        def edit(f, c):
            f["facts"]["dei"] = {"EntityCommonStockSharesOutstanding": {"units": {"shares": [
                {"end": "2026-10-25", "val": 100e6, "form": "10-Q", "filed": "2026-11-01", "accn": "a"}]}}}
            c.splits = [("2020-01-02", 2.0), ("2026-11-15", 4.0)]
        c = synth_calc(PROFIT, edit)
        self.near(val(c, "OSA_EPS_TTM"), 1.1)
        self.near(val(c, "OSA_PE"), 10 / 1.1)
        self.assertEqual(val(c, "OSA_Shares"), 400e6)
        self.near(val(c, "OSA_EPS_Growth"), 0.1)

    def test_split_between_the_filings_is_applied_to_the_old_ones(self):
        s = copy.deepcopy(PROFIT)
        s["eps"][6] = s["eps"][7] = 0.11

        def edit(f, c):
            rows = f["facts"]["us-gaap"]["EarningsPerShareDiluted"]["units"]["USD/shares"]
            for i in range(6):
                rows[i]["filed"] = "2026-05-01"
            c.splits = [("2026-06-10", 10.0)]
        c = synth_calc(s, edit)
        self.near(val(c, "OSA_EPS_TTM"), 0.44)
        self.near(val(c, "OSA_EPS_Growth"), 0.1)

    def test_depositary_share_uses_the_us_share_count(self):
        def edit(f, c):
            for tag in f["facts"]["us-gaap"].values():
                for rows in tag["units"].values():
                    for r in rows:
                        r["form"] = "20-F"
            f["facts"]["dei"] = {"EntityCommonStockSharesOutstanding": {"units": {"shares": [
                {"end": "2026-10-25", "val": 400e6, "form": "20-F", "filed": "2026-11-01", "accn": "a"}]}}}
        c = synth_calc(PROFIT, edit)
        self.assertEqual(val(c, "OSA_Shares"), 100e6)
        self.near(val(c, "OSA_EPS_TTM"), 4.4)
        self.near(val(c, "OSA_Market_Cap"), 1e9, 1)
        self.assertNotIn("OSA_EPS_Growth", c["values"])

        def none(f, c):
            edit(f, c)
            c.profile_shares = None
        n = synth_calc(PROFIT, none)
        self.assertNotIn("OSA_PE", n["values"])
        self.assertNotIn("OSA_Market_Cap", n["values"])
        self.assertIn("no count of US listed shares", n["not_computable"]["OSA_EPS_TTM"])

    def test_last_years_result_is_not_the_trailing_one(self):
        def edit(f, c):
            g = f["facts"]["us-gaap"]
            for t in ("NetIncomeLoss", "Revenues", "NetCashProvidedByUsedInOperatingActivities", "OperatingIncomeLoss"):
                g[t]["units"]["USD"] = [{"start": "2025-01-01", "end": "2025-12-31", "val": 1e6, "form": "10-K",
                                         "filed": "2026-02-20"}]
            g["EarningsPerShareDiluted"]["units"]["USD/shares"] = [
                {"start": "2025-01-01", "end": "2025-12-31", "val": 0.02, "form": "10-K", "filed": "2026-02-20"}]
        c = synth_calc(PROFIT, edit)
        for k in ("OSA_EPS_TTM", "OSA_PE", "OSA_Revenue_TTM", "OSA_Net_Income_TTM", "OSA_Operating_Margin"):
            self.assertNotIn(k, c["values"])

    def test_growth_never_mixes_the_profile_with_a_filing(self):
        def edit(f, c):
            g = f["facts"]["us-gaap"]
            for t in ("NetIncomeLoss", "Revenues"):
                del g[t]["units"]["USD"][5:8]
            del g["EarningsPerShareDiluted"]["units"]["USD/shares"][5:8]
            c.profile_net_income, c.profile_revenue = 2000e6, 9000e6
        c = synth_calc(PROFIT, edit)
        self.near(val(c, "OSA_EPS_TTM"), 20)
        self.assertNotIn("OSA_EPS_Growth", c["values"])
        self.assertNotIn("OSA_Revenue_Growth", c["values"])

    def test_a_bank_is_not_scored_on_cash_flow(self):
        s = copy.deepcopy(PROFIT)
        s["ocf"], s["debt"] = [-5000] * 8, 9000

        def edit(f, c):
            c.industry = "Banks - Diversified"
        c = synth_calc(s, edit)
        self.assertNotIn("OSA_Free_Cash_Flow_TTM", c["values"])
        self.assertNotIn("OSA_Debt_To_Equity", c["values"])
        na = sum(1 for r in osa_check_rows(c, {}) if r["Check"] in ("Free cash flow", "Debt / equity")
                 and r.get("Applies", True) is False and r["OSA_Calc"] == "n/a (a bank)")
        self.assertEqual(na, 2)

    def test_the_profile_score_drives_the_plans_by_default(self):
        row = {"Ticker": "QZAA", "FAM_Score": 61.0, "FAM_Rating": "Fair", "Coverage": 0.9, "Toxic_Status": "",
               "Toxic_Reasons": "", "Price": 10.0}
        checks = [{"Category": "Growth", "Check": "Revenue growth", "Value": "10.0%", "Points": 5, "Max": 8,
                   "Verdict": "steady (5%+)"}]
        f = synth_facts(PROFIT)
        c = CalcInputs()
        c.facts, c.today, c.price, c.price_from, c.profile_shares = f, TODAY, 10.0, "OSA daily bars", 100e6
        ans = {"row": dict(row), "checks": copy.deepcopy(checks), "signals": []}
        apply_osa(ans, c, 0.5, False)
        self.assertEqual((ans["row"]["FAM_Score"], ans["row"]["FAM_Rating"]), (61.0, "Fair"))
        self.assertEqual(ans["row"]["FAM_Confidence"], "normal")
        self.assertEqual(ans["checks"][0]["Points"], 5)
        self.assertEqual(ans["checks"][0]["OSA_Calc"], "10.0%")
        self.assertFalse(ans["osa_calc"]["drives"])
        self.assertIn("FAM_Score", ans["osa_calc"]["score"])
        self.assertNotIn("OSA_Target_Upside_Hidden", ans["row"])
        drv = {"row": dict(row), "checks": copy.deepcopy(checks), "signals": []}
        apply_osa(drv, c, 0.5, True)
        self.assertEqual(drv["row"]["FAM_Score"], ans["osa_calc"]["score"]["FAM_Score"])
        self.assertEqual(len(drv["checks"]), 15)


if __name__ == "__main__":
    unittest.main()
