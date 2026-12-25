# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The engine's new SIP cases (test_sip_plan / test_sip_pages): A161 the plan clock on the calendar, A276 / A492 the
half day, A446 osa_prod's own last run, A445 the losers files, A226 the derived copies, the hourly volume universe and the
screen ranks. Invented tickers and numbers."""
import json
import os
import unittest

from osa.calendar import market as cal
from osa.core.json_io import atomic_write
from osa.data.sip import base as B
from osa.data.sip import daytrade as dtm
from osa.data.sip import tech
from osa.data.sip.derived import derived_name, derived_rows, vendor_column, vendor_free_text
from osa.data.sip.gainers import last_driver_run, write_losers
from osa.data.sip.hv_universe import apply_hv_universe
from osa.data.sip.select import run_picks

from .scen import scratch


def clock_at(y, m, d, hh, mm):
    return dtm.Clock.from_ns(cal.from_et(cal.Date(y, m, d), hh * 60 + mm) * 1000000000)


def ibar(day, minute, c=10.0, v=100.0):
    b = B.IBar()
    b.day, b.minute = day, minute
    b.o = b.h = b.l = b.c = c
    b.v = v
    b.ts = cal.from_et(cal.Date(day // 10000, day // 100 % 100, day % 100), minute)
    return b


class PlanClock(unittest.TestCase):
    def test_plan_clock_follows_the_calendar_early_close_and_holidays(self):
        self.assertEqual(dtm.session_phase_of(clock_at(2026, 12, 24, 12, 59)), "regular")
        self.assertEqual(dtm.session_phase_of(clock_at(2026, 12, 24, 13, 0)), "post")
        self.assertEqual(dtm.session_phase_of(clock_at(2026, 12, 23, 15, 59)), "regular")
        self.assertEqual(dtm.next_session(clock_at(2026, 12, 24, 12, 0)), (20261224, "today"))
        self.assertEqual(dtm.next_session(clock_at(2026, 12, 24, 13, 30)), (20261228, "next session"))
        self.assertEqual(dtm.next_session(clock_at(2026, 12, 25, 10, 0))[0], 20261228)
        self.assertEqual(dtm.next_session(clock_at(2026, 12, 23, 16, 30))[0], 20261224)
        self.assertEqual(B.prev_bday(20261228), 20261224)
        self.assertEqual(B.next_bday(20261231), 20270104)
        rel = float(cal.from_et(cal.Date(2026, 12, 24), 14 * 60))
        self.assertEqual(dtm.earnings_timing(rel, 20261224), "after close")
        self.assertEqual(dtm.earnings_timing(rel, 20261228), "yesterday after close")


class HalfDay(unittest.TestCase):
    def test_a276_plan_extended_hours_on_the_half_day(self):
        bars = [ibar(20261223, 959, 8.0), ibar(20261224, 600, 9.0), ibar(20261224, 779, 10.0),
                ibar(20261224, 780, 10.5), ibar(20261224, 900, 11.0)]
        x = dtm.extended_hours(bars)
        self.assertEqual(x["Regular_Close"], 10.0)
        self.assertEqual(x["AH_Last"], 11.0)
        self.assertEqual(x["AH_Change"], 11.0 / 10.0 - 1)
        y = dtm.extended_hours([ibar(20261222, 959, 8.0), ibar(20261222, 960, 8.8)])
        self.assertEqual(y["Regular_Close"], 8.0)
        self.assertEqual(y["AH_Last"], 8.8)

    def test_a492_after_hours_checks_on_the_half_day(self):
        bars = []
        for day in (20261222, 20261223):
            for m in range(780, 1080, 5):
                bars.append(ibar(day, m, 10.0, 5000 if m < 960 else 100))
        for m in range(780, 840, 5):
            bars.append(ibar(20261224, m, 10.0, 300))
        now = cal.from_et(cal.Date(2026, 12, 24), 840)
        sb = tech.session_bars(bars, "post", now, 20261224)
        self.assertEqual(len(sb.session), 12)
        self.assertEqual(tech.tech_rvol(sb.session, sb.all, "post"), 3.0)
        full = [ibar(20261224, 780, 10.0, 50), ibar(20261224, 960, 10.0, 7000), ibar(20261228, 960, 10.0, 100)]
        self.assertEqual(tech.tech_rvol([full[2]], full, "post"), 2.0)


class Gainers(unittest.TestCase):
    def test_a446_fast_gainers_compares_with_osas_own_last_run(self):
        d = scratch("fastv2") + "/driver/"
        atomic_write(d + "20261223_093001/gather.json", '{"symbols": 1}')
        atomic_write(d + "20261223_093001/inputs/inputs.json", '{"QZOL": {}}')
        atomic_write(d + "20261223_093501/gather.json", '{"symbols": 2, "screens": {}}')
        atomic_write(d + "20261223_093501/inputs/inputs.json", '{"QZCA": {}, "qzmc": {}}')
        atomic_write(d + "20261223_094001/gather.json", '{"error": "the universe is empty"}')
        os.makedirs(d + "20261223_094501/inputs", exist_ok=True)
        self.assertEqual(last_driver_run(d[:-1]), ("20261223_093501", {"QZCA", "QZMC"}))

    def test_a445_losers_files(self):
        tmp = scratch("losers")
        scan = {"scanned": 900, "losers": [{"Ticker": "QZDN", "Company": "QZ Down Corp", "Price": 0.5, "Change": -0.4,
                                            "Rank": 1, "Market_Cap": 4e6, "Extra": "x"}, "junk"]}
        files = write_losers(tmp, scan, "post", "2026-12-14T20:00:01-05:00", 1e6, 1797296428)
        self.assertEqual(files, ["screeners/sip/losers/alpaca_losers_post.json",
                                 "screeners/sip/losers/history/2026-12-14/alpaca_losers_post.json"])
        with open(tmp + "/" + files[0]) as fh:
            doc = json.load(fh)
        self.assertEqual(list(doc), ["at", "local", "phase", "session", "side", "scanned", "min_dollar_volume", "rows"])
        self.assertEqual(doc["local"], "2026-12-14 20:00:01")
        self.assertEqual(doc["side"], "losers")
        r = doc["rows"][0]
        self.assertEqual(list(r)[:5], ["Rank", "Ticker", "Company", "Price", "Change"])
        self.assertEqual(r["Session"], "post")
        self.assertGreater(r["Toxicity"], 0)
        self.assertEqual(write_losers(tmp + "/b", {"error": "HTTP 429"}, "post", "2026-12-14T20:00:01", 1.0, 1), [])
        self.assertEqual(write_losers(tmp + "/c", {"losers": []}, "closed", "2026-12-14T20:00:01", 1.0, 1), [])


class Derived(unittest.TestCase):
    def test_a226_vendor_free_text_drops_only_the_quoted_vendor_values(self):
        v = vendor_free_text
        self.assertEqual(v("gapped -3.3%; moved +3.1%; short interest 22% of float"), "gapped -3.3%; moved +3.1%")
        self.assertEqual(v("short interest 31% of float; fresh MACD cross"), "fresh MACD cross")
        self.assertEqual(v("toxicity 25 (price under $1, market cap under $50M, short float 31%)"),
                         "toxicity 25 (price under $1, market cap under $50M)")
        self.assertEqual(v("RSI ok; toxicity 5 (short float 40%)"), "RSI ok; toxicity 5")
        self.assertEqual(v("short float 31%"), "")
        self.assertEqual(v("market cap under $300M; float under 2M"), "market cap under $300M; float under 2M")
        self.assertEqual(v("China small cap (Country CN; market cap $12M)"), "China small cap (Country CN)")
        self.assertEqual(v("Squeeze risk (short interest 31% of the float, float 12M): a short can be run over fast"),
                         "Squeeze risk: a short can be run over fast")
        for c in ("Market_Cap", "Float_Shares", "Short_Float", "PE"):
            self.assertTrue(vendor_column(c), c)
        for c in ("Close", "RVOL", "Rel_Volume", "DT_Squeeze", "Toxicity"):
            self.assertFalse(vendor_column(c), c)
        self.assertEqual(derived_name("screeners/sip/reports/sip_report.inc.html"),
                         "screeners/sip/reports/sip_report_derived.inc.html")
        self.assertEqual(derived_name("sip_candidates.csv"), "sip_candidates_derived.csv")
        self.assertEqual(derived_rows([{"Ticker": "QZAA", "Market_Cap": 5, "Reasons": ["short float 3%", "x"]}]),
                         [{"Ticker": "QZAA", "Reasons": ["x"]}])


class HvUniverse(unittest.TestCase):
    def inputs(self, settings):
        inp = B.RunInputs()
        inp.settings = settings
        inp.universe.columns = ["Ticker", "Price", "Source"]
        inp.universe.index = {c: i for i, c in enumerate(inp.universe.columns)}
        inp.universe.rows = [["QZUN", "5.0", "Screener"]]
        inp.gainers.columns = ["Ticker", "Change"]
        inp.gainers.index = {"Ticker": 0, "Change": 1}
        inp.gainers.rows = [["QZHV", "0.3"], ["QZNW", "0.2"], ["QZXX", "0.1"]]
        inp.news_hot = [{"symbol": "QZNW", "rating": "explode"}, {"symbol": "QZXX", "rating": "down"}]
        inp.hv_picks = {"picks": [{"symbol": "QZHV", "price": 2, "change": 0.25, "day_volume": 3000,
                                   "avg_volume": 1000}, {"symbol": "QZHV"}, {"symbol": "QZH2", "price": 1.5}],
                        "x_score": {"key": "growth"}}
        return inp

    def test_screener_universe_changes_nothing(self):
        inp = self.inputs({})
        self.assertEqual(apply_hv_universe(inp), -1)
        self.assertEqual(inp.universe.rows, [["QZUN", "5.0", "Screener"]])

    def test_hourly_volume_universe(self):
        inp = self.inputs({"sel_universe": "hourly_volume"})
        self.assertEqual(apply_hv_universe(inp), 2)
        u = inp.universe
        self.assertEqual(u.columns, ["Ticker", "Price", "Source", "Change", "Volume", "Avg_Volume", "Rel_Volume",
                                     "Pre_Score"])
        self.assertEqual(u.rows[0], ["QZHV", "2.0", "Hourly volume", "0.25", "3000.0", "1000.0", "3.0", "100.0"])
        self.assertEqual(u.rows[1][:3], ["QZH2", "1.5", "Hourly volume"])
        self.assertEqual([r[0] for r in inp.gainers.rows], ["QZHV", "QZNW"])
        self.assertEqual(inp.settings["candidates"], 2.0)
        self.assertEqual(inp.settings["x_score"], {"key": "growth"})
        inp = self.inputs({"sel_universe": "hourly_volume", "sel_hv_x_score": False})
        apply_hv_universe(inp)
        self.assertNotIn("x_score", inp.settings)
        inp = self.inputs({"sel_universe": "hourly_volume"})
        inp.hv_picks = None
        self.assertEqual(apply_hv_universe(inp), 0)
        self.assertEqual(inp.universe.rows, [])

    def test_run_picks_take_the_settings(self):
        self.assertEqual(run_picks([], "regular", {}), [])


if __name__ == "__main__":
    unittest.main()
