# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The facts cache (news facts): the facts.json format (record keys and order, _from / _as_of, the float fill marks),
the universe (recent SIP gainers first, the cache, the watch list; large companies out), the FAM cache before the
chain, the provider chain `fundamentals` (the table file; a fallback is a FAIL with an alert), the feeds-owner guard
and the output root. Files only: nothing here touches the network."""
import io
import json
import os
import time
import unittest

from osa.core import json_io
from osa.data.news.facts import FactsOptions, build_facts, facts_main, finviz_info
from tests.scen import REPO, scratch

TABLE = ('"Ticker","Company","Sector","Industry","Country","Market Cap","P/B","EPS (ttm)","Shares Outstanding",'
         '"Shares Float","Short Float","Short Ratio","Average Volume","Price","Volume","Cash/sh","Employees",'
         '"Prev Close","Short Interest","52-Week Range"\n'
         '"ABC","Abc Inc","Technology","Software","USA","50.00","1.2","-0.5","20.00","12.34","12.50%","2.1",'
         '"350.00","2.50","100000","0.50","15","2.40","1.54","1.00 - 5.00"\n'
         '"BIG","Big Corp","Energy","Oil","USA","5000.00","1","1","100.00","90.00","1.00%","1","900.00",'
         '"50.00","1","1","9000","50","0.9","40 - 60"\n')


def set_owner(prod_root, owner):
    json_io.atomic_write(prod_root + "/etc/feeds_owner.json", json_io.dumps({"schema": "feeds_owner/1", "owner": owner}) + "\n")


def age(p, hours):
    t = time.time() - hours * 3600
    os.utime(p, (t, t))


def osa_files(inp, table=True):
    if table:
        json_io.atomic_write(inp + "/var/osa_market_reader/finviz_info.csv", TABLE)
    json_io.atomic_write(inp + "/screeners/sip/gainers/history/2026-12-14/sip_gainers.json",
                         json_io.dumps({"rows": [{"Ticker": "abc"}, {"Ticker": "NEW"}, {"Ticker": "BIG"}]}))
    json_io.atomic_write(inp + "/var/osa_fam/fundamentals/FAMX.json", json_io.dumps(
        {"row": {"Total_Cash": 1000000, "Operating_Cash_Flow": -120000, "Float_Shares": 3000000, "Employees": 7}}))
    json_io.atomic_write(inp + "/news/watch.json", json_io.dumps({"symbols": {"FAMX": {}}}))
    now = time.time()
    json_io.atomic_write(inp + "/news/facts/facts.json",
                         '{"updated": 1.0, "symbols": {"OLD": {"market_cap": 1000, "_from": "yahoo", "_as_of": %f}, '
                         '"FILLONLY": {"float_shares": 5.0, "float_from": "finviz_profile"}}}' % (now - 3600))
    json_io.atomic_write(inp + "/var/stock_market_data/finvizelite_profile_stock_table_20261214_1.csv",
                         "Ticker,Company,Shares Float\nNEW,New Co,4.5M\nABC,Abc Inc,99\n")


def opts(out, inp):
    return FactsOptions(out=out, inp=inp, now=int(time.time()))


def roots(name):
    r = scratch(name)
    return r + "/prod_root", r + "/osa", r + "/out"


class Facts(unittest.TestCase):
    def test_held_while_the_feeds_are_not_owned(self):
        prod_root, inp, out = roots("facts_held")
        osa_files(inp)
        st = build_facts(prod_root, REPO, opts(out, inp))
        self.assertTrue(st.held)
        self.assertFalse(st.written)
        self.assertFalse(os.path.exists(out + "/news/facts/facts.json"))
        s, _ = json_io.read_json(prod_root + "/services/fundamentals_facts/status.json")
        self.assertEqual(s.get("last_error"), "old_osa owns the feeds (one poller per provider)")

    def test_facts_from_the_table_fam_and_float_fill(self):
        prod_root, inp, out = roots("facts_ok")
        set_owner(prod_root, "osa")
        osa_files(inp)
        st = build_facts(prod_root, REPO, opts(out, inp))
        self.assertTrue(st.written)
        self.assertEqual(st.error, "")
        self.assertEqual((st.gainers, st.large, st.fresh, st.fam, st.read, st.failed), (3, 1, 1, 1, 1, 1))
        self.assertEqual((st.provider, st.level), ("finviz_elite", "PASS"))
        text = json_io.read_text(out + "/news/facts/facts.json")
        self.assertTrue(text.startswith('{"updated": '))
        f = json.loads(text)
        abc = f["symbols"]["ABC"]
        self.assertEqual(next(iter(abc)), "total_cash")
        self.assertEqual(abc["total_cash"], 10000000)
        self.assertEqual(abc["float_shares"], 12340000)
        self.assertEqual(abc["short_float"], 0.125)
        self.assertEqual(abc["market_cap"], 50000000)
        self.assertEqual(abc["avg_volume"], 350000)
        self.assertEqual(abc["employees"], 15)
        self.assertIsNone(abc["runway_months"])
        self.assertEqual((abc["_from"], abc["employees_from"], abc["float_from"], abc["source"]),
                         ("yahoo", "yahoo", "yahoo", "finviz_elite"))
        famx = f["symbols"]["FAMX"]
        self.assertEqual((famx["_from"], famx["float_from"]), ("fam", "fam"))
        nw = f["symbols"]["NEW"]
        self.assertEqual(nw["float_shares"], 4500000.0)
        self.assertEqual(nw["float_from"], "finviz_profile")
        self.assertNotIn("_from", nw)
        self.assertNotIn("BIG", f["symbols"])
        self.assertEqual(f["symbols"]["OLD"]["market_cap"], 1000)
        s, _ = json_io.read_json(prod_root + "/services/fundamentals_facts/status.json")
        self.assertEqual(s.get("provider"), "finviz_elite")
        self.assertFalse(os.path.exists(inp + "/news/facts/facts.lock"))

    def test_no_table_is_a_fail_with_an_alert_and_the_rest_still_written(self):
        prod_root, inp, out = roots("facts_fail")
        set_owner(prod_root, "osa")
        osa_files(inp, False)
        st = build_facts(prod_root, REPO, opts(out, inp))
        self.assertTrue(st.written)
        self.assertEqual((st.level, st.fam), ("FAIL", 1))
        self.assertIn("provider_down:fundamentals_facts", json_io.read_text(prod_root + "/var/alerts.jsonl") or "")
        prod_root, inp, out = roots("facts_old")
        set_owner(prod_root, "osa")
        osa_files(inp)
        age(inp + "/var/osa_market_reader/finviz_info.csv", 80)
        st2 = build_facts(prod_root, REPO, opts(out, inp))
        self.assertEqual((st2.read, st2.level), (0, "FAIL"))

    def test_table_row_as_info_keys(self):
        i = finviz_info(["Ticker", "Sector", "Market Cap", "Shares Float", "Short Float", "Employees", "Cash/sh",
                         "Shares Outstanding"], ["X", "-", "1.5", "-", "3.30%", "1,200", "2", "10"])
        self.assertNotIn("sector", i)
        self.assertEqual(i["marketCap"], 1500000)
        self.assertNotIn("floatShares", i)
        self.assertEqual(i["shortPercentOfFloat"], 0.033)
        self.assertEqual(i["fullTimeEmployees"], 1200)
        self.assertEqual(i["totalCash"], 20000000)

    def test_cli_refusals(self):
        r = scratch("facts_cli")
        prod_root, inp = r + "/prod_root", r + "/osa"
        set_owner(prod_root, "osa")
        osa_files(inp)
        env = {k: os.environ.get(k) for k in ("OSA_PUBLIC_DATA", "OSA_PUBLIC_OSA_DATA")}
        os.environ["OSA_PUBLIC_DATA"] = prod_root
        os.environ["OSA_PUBLIC_OSA_DATA"] = inp
        try:
            e = io.StringIO()
            self.assertEqual(facts_main(["--live"], REPO, io.StringIO(), e), 2)
            self.assertEqual(facts_main(["--out", inp], REPO, io.StringIO(), e), 2)
            self.assertFalse(os.path.exists(inp + "/news/facts/facts.lock"))
            self.assertEqual(facts_main(["--max", "x"], REPO, io.StringIO(), e), 64)
        finally:
            for k, v in env.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v


if __name__ == "__main__":
    unittest.main()
