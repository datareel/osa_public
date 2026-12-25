# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The TAM / FAM plan run's pieces (osa.data.hold_data): the Python file forms, the times, the plan engine, the params
table, the bars file, the watch list reader and the run's refusals."""
import io
import json
import math
import os
import time
import unittest

from osa.calendar import market as cal
from osa.core.pandas_csv import public_banned
from osa.core.splits import Split

from osa.data.hold_data import htime as ht
from osa.data.hold_data.models import FAM_PARAMS, TAM_PARAMS, HoldParams
from osa.data.hold_data.pages import public_text
from osa.data.hold_data.plan import HBar, Levels, active, bars_since, book_text, load_book, new_plan, split_due, \
    split_plan, track
from osa.data.hold_data.pool import PoolSettings, stock_pool
from osa.data.hold_data.pyfmt import clean_for_json, py_dumps, py_loads, py_repr, read_file, sv
from osa.data.hold_data.run import BarsFile, RunConfig, SymbolsConfig, add_late_hot, core_paths, freeze_hot, \
    freeze_period, hold_model_symbols, hold_symbols_file, hold_symbols_text, hot_freeze_file, read_hot_freeze, run_hold
from osa.data.hold_data.tools import ToolConfig, compare, promote

from .scen import REPO, scratch

FX = os.path.join(REPO, "tests", "fixtures", "hold_synth")


def put(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


def T(s):
    t = ht.parse(s)
    assert t is not None, s
    return t


class TestHoldData(unittest.TestCase):
    def test_py_repr_matches_python(self):
        for x, s in ((0.1, "0.1"), (1.0, "1.0"), (1e16, "1e+16"), (123456789012345.0, "123456789012345.0"),
                     (1e-05, "1e-05"), (0.0001, "0.0001"), (-2.5, "-2.5"), (0.1 + 0.2, "0.30000000000000004")):
            self.assertEqual(py_repr(x), s)

    def test_py_dumps_matches_json_dumps(self):
        v = {"b": 1, "a": [1.5, None, True, "xé"], "e": {}, "f": []}
        self.assertEqual(py_dumps(v), '{"b": 1, "a": [1.5, null, true, "x\\u00e9"], "e": {}, "f": []}')
        self.assertEqual(py_dumps(v, 1), '{\n "b": 1,\n "a": [\n  1.5,\n  null,\n  true,\n  "x\\u00e9"\n ],\n'
                                         ' "e": {},\n "f": []\n}')
        n = py_loads('{"x": NaN, "y": -Infinity}')
        self.assertTrue(math.isnan(n["x"]))
        self.assertEqual(py_dumps(clean_for_json(n)), '{"x": null, "y": null}')

    def test_times_are_pandas_isoformat_in_eastern(self):
        t = T("2026-12-14T21:51:45.129095-05:00")
        self.assertEqual(ht.iso(t), "2026-12-14T21:51:45.129095-05:00")
        self.assertEqual(ht.iso(T("2026-07-01T16:00:00-04:00")), "2026-07-01T16:00:00-04:00")
        self.assertEqual(ht.iso(T("2026-07-01T20:00:00Z")), "2026-07-01T16:00:00-04:00")
        self.assertEqual(ht.strf(t, "%Y%m%d_%H%M%S"), "20261214_215145")
        # Friday 12/11 to Monday 12/14: one trading day after the start's date; Christmas is no trading day
        self.assertEqual(ht.trading_days_between(T("2026-12-11T12:00:00-05:00"), T("2026-12-14T12:00:00-05:00")), 1)
        xmas = ht.parse_day("2026-12-25")
        self.assertIsNotNone(xmas)
        self.assertFalse(ht.is_trading_day(xmas))
        self.assertEqual(ht.day_iso(ht.next_trading_day(xmas)), "2026-12-28")
        self.assertEqual(ht.iso(ht.close_at(xmas - 1)), "2026-12-24T13:00:00-05:00")   # A446: an early close
        self.assertEqual(ht.iso(ht.close_at(xmas - 2)), "2026-12-23T16:00:00-05:00")

    def test_params_file_is_refused_on_unknown_bad_or_out_of_range(self):
        d = scratch("hold_params")
        p, why = HoldParams.load(TAM_PARAMS, "")
        self.assertIsNotNone(p)
        self.assertEqual(p.geti("top"), 10)
        p, why = HoldParams.load(TAM_PARAMS, d + "/missing.json")
        self.assertIsNotNone(p)
        put(d + "/ok.json", '{"params": {"top": 5, "_note": "x"}}')
        p, why = HoldParams.load(TAM_PARAMS, d + "/ok.json")
        self.assertEqual(p.geti("top"), 5)
        put(d + "/unknown.json", '{"params": {"tops": 5}}')
        p, why = HoldParams.load(TAM_PARAMS, d + "/unknown.json")
        self.assertIsNone(p)
        self.assertIn("unknown parameter tops", why)
        for name, text, fields in (("range", '{"min_bars": 5}', TAM_PARAMS), ("text", '{"top": "5"}', FAM_PARAMS),
                                   ("whole", '{"top": 5.5}', FAM_PARAMS), ("bad", '{"top": ', FAM_PARAMS),
                                   ("flag", '{"top": true}', FAM_PARAMS)):
            put(d + "/" + name + ".json", text)
            p, why = HoldParams.load(fields, d + "/" + name + ".json")
            self.assertIsNone(p, name)
            self.assertTrue(why, name)

    def test_plan_book_round_trips_byte_for_byte(self):
        for rel in ("expected/fam/screeners/fam/reports/fam_plans.json",
                    "expected/tam_follow/screeners/tam/reports/tam_plans.json"):
            text = read_file(os.path.join(FX, rel))
            self.assertIsNotNone(text)
            book, why = load_book(os.path.join(FX, rel))
            self.assertEqual(why, "")
            self.assertEqual(book_text(book), text)
        d = scratch("hold_book")
        put(d + "/bad.json", '{"active": [')
        b, why = load_book(d + "/bad.json")
        self.assertTrue(why)
        self.assertEqual(b["active"], {})

    def test_plan_fills_and_stops_on_hourly_bars(self):
        now = T("2026-12-14T10:00:00-05:00")
        row = {"Product": "XYZ", "Name": "Xyz Inc", "Score": 80.0, "Rating": "BUY", "Price": 105.0}
        day = ht.et_day(now)
        lv = Levels()
        lv.entry_low, lv.entry_high, lv.stop, lv.stop_rule = 98.0, 101.0, 95.0, "low"
        lv.entry_by = ht.close_at(ht.next_trading_day(day, 3))
        lv.time_stop = ht.close_at(ht.next_trading_day(day, 20))
        lv.max_hold = lv.time_stop
        lv.targets = [("Sell 1", 110.0, 0.5, ht.close_at(ht.next_trading_day(day, 5))),
                      ("Sell 2", 120.0, 0.5, ht.close_at(ht.next_trading_day(day, 10)))]
        plan = new_plan("tam", "XYZ", now, 105.0, row, lv)
        self.assertEqual(sv(plan, "status"), "WAITING")
        t = T("2026-12-14T11:30:00-05:00")
        track(plan, [HBar(t, 100.5, 101.0, 99.5, 100.0, 1000)], T("2026-12-14T13:00:00-05:00"))
        self.assertEqual(sv(plan, "status"), "OPEN")
        t2 = T("2026-12-15T11:30:00-05:00")
        track(plan, [HBar(t2, 108.0, 111.0, 107.0, 110.5, 1000)], T("2026-12-15T13:00:00-05:00"))
        self.assertIsInstance(plan["targets"][0]["hit"], str)
        self.assertTrue(active(plan))

    def test_bars_file_reads_the_engine_form(self):
        d = scratch("hold_bars")
        put(d + "/b.json", '{"1d": {"AAA": [["2026-12-11", 1, 2, 0.5, 1.5, 100], ["bad", 1, 1, 1, 1, 1]]},'
                           ' "60m": {"AAA": [[1797287400, 1, 2, 0.5, NaN, 10]]}}')
        b = BarsFile()
        self.assertEqual(b.load(d + "/b.json"), "")
        self.assertEqual(len(b.daily["AAA"]), 1)
        self.assertEqual(b.daily["AAA"][0][4], 1.5)
        self.assertTrue(math.isnan(b.hourly["AAA"][0][4]))
        self.assertTrue(b.load(d + "/missing.json"))

    def test_run_refuses_bad_params_and_unknown_model(self):
        d = scratch("hold_refuse")
        self.assertEqual(run_hold(RunConfig(model="xam")).rc, 64)
        put(d + "/p.json", '{"nope": 1}')
        r = run_hold(RunConfig(model="tam", out_root=d + "/out", core_in=d + "/in", params_file=d + "/p.json"))
        self.assertEqual(r.rc, 1)
        self.assertIn("params refused", r.error)
        self.assertFalse(os.path.exists(d + "/out"))

    def test_watch_list_headers_and_bad_names(self):
        d = scratch("hold_wl")
        put(d + "/in/etc/profiles.dat", "# users\nuser1\n")
        put(d + "/in/profiles/user1/watchlists/my_list.txt",
            "# NAME: My List\nqza0, qzb0  bad$name\n# comment\nQZA0 qzc0\n")
        put(d + "/in/profiles/user1/watchlists/off.txt", "# PROC: no\nQZD0\n")
        put(d + "/b.json", '{"1d": {}, "60m": {}}')
        cfg = RunConfig(model="tam", mode=RunConfig.WATCHLISTS, core_in=d + "/in", osa_root=d + "/in",
                        out_root=d + "/out", bars_file=d + "/b.json", seed_file=d + "/none.txt",
                        now=T("2026-12-14T21:00:00-05:00"))
        r = run_hold(cfg)
        self.assertEqual(r.rc, 1)   # no stock has bars: nothing analyzed
        w = json.loads(read_file(d + "/out/profiles/user1/reports/tam/watchlists.json"))
        self.assertEqual(len(w["lists"]), 1)
        self.assertEqual(w["lists"][0]["name"], "My List")
        self.assertEqual(py_dumps(w["lists"][0]["tickers"]), '["QZA0", "QZB0", "QZC0"]')

    def test_writes_outside_the_allowed_folders_are_refused(self):
        r = run_hold(RunConfig(model="tam", out_root="/nonexistent_hold_root/out", core_in="/nonexistent_hold_root/in",
                               bars_file=os.path.join(FX, "osa", "var", "osa_hold", "bars.json"),
                               now=T("2026-12-14T21:00:00-05:00"), watchlists=False))
        self.assertEqual(r.rc, 1)
        self.assertIn("outside", r.error)
        self.assertFalse(os.path.exists("/nonexistent_hold_root"))


class TestHoldDataCfa(unittest.TestCase):
    """the engine's new hold cases (A101, A158, A240, A243, A245, A428, A433, A436, A441, A444, A446)"""

    def test_a446_an_early_close_day_ends_at_its_own_close(self):
        half, whole = ht.day_of(2026, 12, 24), ht.day_of(2026, 12, 23)
        self.assertEqual(ht.iso(ht.close_at(half))[11:16], "13:00")
        self.assertEqual(ht.iso(ht.close_at(whole))[11:16], "16:00")
        self.assertEqual(ht.iso(ht.bar_end(T("2026-12-24T12:30:00-05:00")))[11:16], "13:00")
        self.assertEqual(ht.iso(ht.next_close(T("2026-12-24T14:00:00-05:00")))[:16], "2026-12-28T16:00")

    def test_a444_the_pool_takes_the_screener_chains_file_before_the_seed_list(self):
        d = scratch("hold_pool_a444")
        seed = d + "/seed.txt"
        put(seed, "QZSD\n")
        uni = d + "/var/osa_screener/universe.csv"
        put(uni, "Ticker,Company,Price,Change,Volume,Market_Cap,Sector,Industry,Source\n"
                 "QZBG,Big Inc,50.0,0.01,9000000.0,90000000000.0,Technology,Software,Synthetic\n"
                 "QZTN,Thin Inc,50.0,0.01,100.0,90000000000.0,Technology,Software,Synthetic\n"
                 "QZNW,New Inc,20.0,0.01,8000000.0,,,,Synthetic\n")
        said = []
        rows, src = stock_pool(d + "/var/stock_market_data", seed, PoolSettings(), time.time(),
                               lambda lv, t: said.append(lv + " " + t))
        self.assertEqual(src, "screener")
        self.assertEqual(len(rows), 2)   # QZTN under the dollar volume floor; QZNW has no cap (a missing number passes)
        self.assertEqual(rows[0].ticker, "QZBG")
        self.assertEqual(rows[0].market_cap, 9e10)
        self.assertIn("tables source unavailable", "\n".join(said))
        old = time.time() - 97 * 3600   # older than the limit: not used
        os.utime(uni, (old, old))
        self.assertEqual(stock_pool(d + "/var/stock_market_data", seed, PoolSettings(), time.time())[1], "seed")

    def test_a441_an_hour_the_bars_were_behind_is_read_by_the_next_run(self):
        now = T("2026-12-14T09:45:00-05:00")
        row = {"Product": "QZXY", "Name": "Qzxy Inc", "Score": 80.0, "Rating": "BUY", "Price": 100.0}
        lv = Levels()
        lv.entry_low, lv.entry_high, lv.entry_weight, lv.stop, lv.stop_rule = 98.0, 101.0, 1.0, 95.0, "low"
        lv.entry_by = lv.max_hold = ht.close_at(ht.next_trading_day(ht.et_day(now), 20))
        lv.targets = [("Sell 1", 120.0, 1.0, lv.max_hold)]
        plan = new_plan("tam", "QZXY", now, 100.0, row, lv)
        self.assertEqual(sv(plan, "status"), "OPEN")
        first = HBar(T("2026-12-14T09:30:00-05:00"), 100, 101, 99, 100, 1000)
        late = HBar(T("2026-12-14T10:30:00-05:00"), 100, 100, 94, 99, 1000)
        last = HBar(T("2026-12-14T11:30:00-05:00"), 99, 100, 98.5, 99, 1000)
        track(plan, [first], T("2026-12-14T11:35:00-05:00"))
        self.assertEqual(sv(plan, "checked")[:16], "2026-12-14T11:35")
        self.assertEqual(ht.iso(bars_since(plan))[:16], "2026-12-14T10:30")
        track(plan, [first, late, last], T("2026-12-14T12:35:00-05:00"))
        self.assertEqual(sv(plan, "status"), "STOPPED")
        # bars up to date: nothing kept, and a night or a weekend is not "behind"
        ok = new_plan("tam", "QZXY", now, 100.0, row, lv)
        track(ok, [first, HBar(T("2026-12-14T15:30:00-05:00"), 100, 101, 99, 100, 1000)], T("2026-12-15T08:00:00-05:00"))
        self.assertNotIn("bars_to", ok["meta"])

    def test_a433_a_split_puts_a_recorded_plan_at_the_new_scale(self):
        book, why = load_book(FX + "/expected/fam/screeners/fam/reports/fam_plans.json")
        self.assertEqual(why, "")
        self.assertTrue(book["active"])
        now = T("2026-12-16T10:35:00-05:00")
        for plan in book["active"].values():
            was = json.loads(json.dumps(plan))
            s = Split(sv(plan, "product"), "2026-12-16", 4, 1)
            self.assertTrue(split_due(plan, s))
            split_plan(plan, s, now)
            for k in ("issued_price", "entry_low", "entry_high", "stop", "current_stop", "cost", "proceeds"):
                self.assertLess(abs(plan[k] * 4 - was[k]), 1e-6, k)
            for a, b in zip(plan["targets"], was["targets"]):
                self.assertLess(abs(a["price"] * 4 - b["price"]), 1e-6)
            self.assertEqual((plan["held"], plan["filled_weight"]), (was["held"], was["filled_weight"]))
            self.assertEqual(len(plan["events"]), len(was["events"]) + 1)
            self.assertFalse(split_due(plan, s))
            again = json.loads(json.dumps(plan))
            split_plan(again, s, now)
            self.assertEqual(again, plan)
            s.ex_date = was["issued"][:10]   # issued on the ex date: left alone
            self.assertFalse(split_due(was, s))
            s.symbol = "QZOT"
            self.assertFalse(split_due(was, s))

    def test_a433_bars_of_before_a_split_take_the_new_scale(self):
        d = scratch("hold_split_bars")
        put(d + "/b.json", '{"1d": {"QZRW": [["2026-12-15", 100, 106, 99, 104, 1000], ["2026-12-16", 26, 27, 25, 26.5, 5000]],'
                           ' "QZAJ": [["2026-12-15", 25, 26.5, 24.75, 26, 4000], ["2026-12-16", 26, 27, 25, 26.5, 5000]],'
                           ' "QZNE": [["2026-12-15", 100, 106, 99, 104, 1000]]}, "60m": {}}')
        b = BarsFile()
        self.assertEqual(b.load(d + "/b.json"), "")
        s = [Split(t, "2026-12-16", 4, 1) for t in ("QZRW", "QZAJ", "QZNE")]
        self.assertEqual(b.adjust(s), ["QZRW"])
        self.assertEqual(b.daily["QZRW"][0][4], 26.0)
        self.assertEqual(b.daily["QZRW"][0][5], 4000.0)
        self.assertEqual(b.daily["QZRW"][1][4], 26.5)
        self.assertEqual(b.daily["QZAJ"][0][4], 26.0)
        self.assertEqual(b.daily["QZNE"][0][4], 104.0)
        self.assertEqual(b.adjust(s), [])
        self.assertTrue(b.trades_since("QZRW", "2026-12-16"))
        self.assertFalse(b.trades_since("QZNE", "2026-12-16"))

    def test_a436_a_damaged_plan_book_is_never_read_as_empty(self):
        d = scratch("hold_damaged")
        put(d + "/cut.json", '{"active": {"QZAA": {"stat')
        put(d + "/other.json", '{"rows": []}')
        for f in ("/cut.json", "/other.json"):
            self.assertNotEqual(load_book(d + f)[1], "", f)
        self.assertEqual(load_book(d + "/none.json")[1], "")

    def test_model_symbols_cover_every_core_pool_plans_watch_lists_and_hot(self):
        d = scratch("hold_symbols")
        osa, outr, prod_root = d + "/osa", d + "/out", d + "/prod_root"
        put(d + "/seed.txt", "# seed\nQZAA QZBB\nQZCC\n")
        put(prod_root + "/etc/hold/tam/main/params.json", '{"params": {"pool": 2}}')        # osa_prod's params win for main
        put(osa + "/var/osa_hold/tam/main/params.json", '{"params": {"pool": 1}}')
        put(osa + "/var/osa_hold/tam/own/params.json", '{"params": {"pool": 3}}')    # own: its own pool
        # main: the stock project's book is replaced by the output root's
        put(osa + "/screeners/tam/reports/tam_plans.json", '{"active": {"QZOP": {}}, "closed": [], "cooldown": {}}')
        put(outr + "/screeners/tam/reports/tam_plans.json",
            '{"active": {"QZPL": {}}, "closed": [{"product": "QZGN"}], "cooldown": {"QZCL": "x"}}')
        put(osa + "/etc/profiles.dat", "user1\n")
        put(osa + "/profiles/user1/watchlists/w.txt", "# NAME: W\nqzw1, QZW2 bad$\n")
        put(osa + "/profiles/user1/watchlists/off.txt", "# PROC: no\nQZOF\n")
        put(outr + "/profiles/user1/reports/tam/w_plans.json", '{"active": {"QZWP": {}}}')
        # own: nothing in the output root yet: the stock project's books
        dg = osa + "/cores/hold/tam/own"
        put(dg + "/screeners/tam/reports/tam_plans.json", '{"active": {"QZDP": {}}}')
        put(dg + "/profiles/own/watchlists/d.txt", "QZDW\n")
        put(dg + "/profiles/own/reports/tam/d_plans.json", '{"active": {"QZDX": {}}}')
        put(osa + "/news/hot/hot_list.json",
            '{"items": [{"id": "a1", "symbol": "QZHU", "rating": "up_lot", "published": "2026-12-14T19:00:00-05:00"},'
            '{"id": "a2", "symbol": "QZHD", "rating": "dumped", "published": "2026-12-14T19:00:00-05:00"},'
            '{"id": "a3", "symbol": "QZHX", "rating": "explode", "published": "2026-12-12T19:00:00-05:00"}]}')
        c = SymbolsConfig(model="tam", prod_root=prod_root, osa_root=osa, output_root=outr, seed_file=d + "/seed.txt",
                          hot_file=osa + "/news/hot/hot_list.json", now=T("2026-12-14T20:30:00-05:00"),
                          cores=["main", "own", "ghost"])
        r = hold_model_symbols(c)
        self.assertEqual(" ".join(r.symbols), "QZAA QZBB QZCC QZDP QZDW QZDX QZHU QZPL QZW1 QZW2 QZWP SPY")
        self.assertEqual((r.pool, r.plans, r.watch, r.hot), (3, 4, 3, 1))
        self.assertEqual(r.pool_source, "seed")
        self.assertEqual(len(r.cores), 2)
        self.assertEqual(len(r.notes), 1)
        self.assertIn("ghost", r.notes[0])
        c.cores = ["main"]   # the main core alone: its own pool of 2
        m = hold_model_symbols(c)
        self.assertEqual(m.pool, 2)
        self.assertNotIn("QZDP", m.symbols)
        text = hold_symbols_text(r, "tam", c.now)
        self.assertTrue(text.startswith("# the tam bars file's symbols"))
        self.assertIn("\nQZAA\n", text)
        self.assertIn("\nQZWP\n", text)
        self.assertIn("# core ghost", text)
        self.assertEqual(hold_symbols_file("/prod_root", "fam"), "/prod_root/market/hold_symbols_fam.txt")
        p = core_paths(prod_root, osa, outr, "tam", "own")
        self.assertEqual(p.core_in, dg)
        self.assertEqual(p.out_root, outr + "/cores/hold/tam/own")
        self.assertEqual(p.params_file, osa + "/var/osa_hold/tam/own/params.json")
        self.assertEqual(core_paths(prod_root, osa, outr, "tam", "main").params_file, prod_root + "/etc/hold/tam/main/params.json")

    def test_model_symbols_cover_the_osa_hold_cores_held_symbols(self):
        d = scratch("hold_symbols_held")
        osa, outr, prod_root = d + "/osa", d + "/out", d + "/prod_root"
        put(d + "/seed.txt", "QZAA\n")
        put(prod_root + "/var/hold/hold_symbols.json",
            '{"schema": "hold_symbols/1", "symbols": ["QZFB", "QZHC", "QZFM"], "cores": {'
            '"tam_public": ["QZFB", "QZHC"], "tam_private": ["QZFB", 7], "fam_public": ["QZFM"]}}')
        c = SymbolsConfig(model="tam", prod_root=prod_root, osa_root=osa, output_root=outr, seed_file=d + "/seed.txt",
                          now=T("2026-12-21T03:00:00-05:00"), cores=["main"])
        r = hold_model_symbols(c)
        self.assertIn("QZFB", r.symbols)
        self.assertIn("QZHC", r.symbols)
        self.assertNotIn("QZFM", r.symbols)
        self.assertEqual(r.held, 2)
        self.assertIn(", held 2\n", hold_symbols_text(r, "tam", c.now))
        put(prod_root + "/var/hold/hold_symbols.json", "{not json")   # a bad file: nothing held, no failure
        b = hold_model_symbols(c)
        self.assertEqual(b.held, 0)
        self.assertIn("QZAA", b.symbols)

    def _freeze_env(self, name, model):
        d = scratch(name)
        osa, outr, prod_root = d + "/osa", d + "/out", d + "/prod_root"
        put(d + "/seed.txt", "QZAA\n")

        def hot(items):
            put(osa + "/news/hot/hot_list.json", '{"items": [' + items + ']}')
        c = SymbolsConfig(model=model, prod_root=prod_root, osa_root=osa, output_root=outr, seed_file=d + "/seed.txt",
                          hot_file=osa + "/news/hot/hot_list.json", cores=["main"])
        return prod_root, hot, c

    @staticmethod
    def _item(i, sym, at, rating="up_lot"):
        return '{"id": "%s", "symbol": "%s", "rating": "%s", "published": "%s"}' % (i, sym, rating, at)

    def test_hot_freeze_holds_for_its_day_and_carries_the_late_names(self):
        prod_root, hot, c = self._freeze_env("hold_hot_freeze", "fam")
        hot(self._item("a1", "QZHU", "2026-12-22T19:00:00-05:00"))
        c.now = T("2026-12-22T20:45:00-05:00")
        f = hot_freeze_file(prod_root, "fam")
        self.assertEqual(f, prod_root + "/market/hold_hot_fam.json")
        z, wrote, _ = freeze_hot(c, f)
        self.assertTrue(wrote)
        self.assertEqual(z.day, "2026-12-22")
        self.assertEqual(z.names(), ["QZHU"])
        # QZUS turns hot at 21:00: anything later that day keeps the frozen names
        hot(self._item("a1", "QZHU", "2026-12-22T19:00:00-05:00") + "," +
            self._item("a2", "QZUS", "2026-12-22T21:00:00-05:00", "explode"))
        c.now = T("2026-12-22T21:10:00-05:00")
        z, wrote, _ = freeze_hot(c, f)
        self.assertFalse(wrote)
        self.assertEqual(len(z.names()), 1)
        c.hot_freeze_file = f
        r = hold_model_symbols(c)
        self.assertTrue(r.hot_frozen)
        self.assertNotIn("QZUS", r.symbols)
        self.assertIn("QZHU", r.symbols)
        c.hot_freeze_file = ""   # without the freeze: the live list
        r = hold_model_symbols(c)
        self.assertFalse(r.hot_frozen)
        self.assertIn("QZUS", r.symbols)
        # the plan run's late name; another day's late names are not added
        self.assertTrue(add_late_hot(f, "2026-12-22", ["QZUS"])[0])
        self.assertFalse(add_late_hot(f, "2026-12-21", ["QZXX"])[0])
        self.assertEqual(len(read_hot_freeze(f).late), 1)
        # the next night: a new freeze; QZUS (no longer hot) is carried, once
        hot("")
        c.now = T("2026-12-23T20:45:00-05:00")
        c.hot_freeze_file = f
        self.assertFalse(hold_model_symbols(c).hot_frozen)   # the file is yesterday's
        z, wrote, _ = freeze_hot(c, f)
        self.assertTrue(wrote)
        self.assertEqual(z.day, "2026-12-23")
        self.assertEqual((z.symbols, z.carried), ([], ["QZUS"]))
        r = hold_model_symbols(c)
        self.assertTrue(r.hot_frozen)
        self.assertIn("QZUS", r.symbols)
        c.now = T("2026-12-24T20:45:00-05:00")
        z, _, _ = freeze_hot(c, f)
        self.assertEqual(z.carried, [])   # carried one night only
        put(f, "{not json")
        self.assertIsNone(read_hot_freeze(f))

    def test_tam_hot_freeze_has_a_morning_and_an_evening_set(self):
        prod_root, hot, c = self._freeze_env("hold_hot_freeze_tam", "tam")
        it = self._item
        f = hot_freeze_file(prod_root, "tam")
        self.assertEqual(f, prod_root + "/market/hold_hot_tam.json")
        self.assertEqual(freeze_period("tam", T("2026-12-22T02:25:00-05:00")), "2026-12-22 am")
        self.assertEqual(freeze_period("tam", T("2026-12-22T13:30:00-05:00")), "")
        self.assertEqual(freeze_period("tam", T("2026-12-22T19:55:00-05:00")), "2026-12-22 pm")
        self.assertEqual(freeze_period("fam", T("2026-12-22T13:30:00-05:00")), "2026-12-22")
        hot(it("a1", "QZMO", "2026-12-22T01:00:00-05:00"))   # the morning set
        c.now = T("2026-12-22T02:25:00-05:00")
        z, wrote, _ = freeze_hot(c, f)
        self.assertTrue(wrote)
        self.assertEqual(z.period(), "2026-12-22 am")
        # the trading day's hourly history: no freeze written, the live list
        hot(it("a1", "QZMO", "2026-12-22T01:00:00-05:00") + "," + it("a2", "QZMD", "2026-12-22T11:00:00-05:00"))
        c.now = T("2026-12-22T13:30:00-05:00")
        z, wrote, _ = freeze_hot(c, f)
        self.assertFalse(wrote)
        self.assertEqual(z.day, "")
        c.hot_freeze_file = f
        r = hold_model_symbols(c)
        self.assertFalse(r.hot_frozen)
        self.assertIn("QZMD", r.symbols)
        self.assertEqual(read_hot_freeze(f).period(), "2026-12-22 am")   # the morning file untouched
        # the evening set
        c.now = T("2026-12-22T19:55:00-05:00")
        c.hot_freeze_file = ""
        z, wrote, _ = freeze_hot(c, f)
        self.assertTrue(wrote)
        self.assertEqual((z.period(), z.slot), ("2026-12-22 pm", "pm"))
        self.assertIn("QZMD", z.symbols)
        self.assertEqual(z.carried, [])
        hot(it("a1", "QZMO", "2026-12-22T01:00:00-05:00") + "," + it("a2", "QZMD", "2026-12-22T11:00:00-05:00") + "," +
            it("a3", "QZLT", "2026-12-22T20:10:00-05:00"))
        c.now = T("2026-12-22T20:30:00-05:00")
        z, wrote, _ = freeze_hot(c, f)
        self.assertFalse(wrote)
        c.hot_freeze_file = f
        r = hold_model_symbols(c)
        self.assertTrue(r.hot_frozen)
        self.assertNotIn("QZLT", r.symbols)
        self.assertIn("QZMD", r.symbols)
        self.assertFalse(add_late_hot(f, "2026-12-22 am", ["QZXX"])[0])
        self.assertFalse(add_late_hot(f, "", ["QZXX"])[0])
        self.assertTrue(add_late_hot(f, freeze_period("tam", c.now), ["QZLT"])[0])
        # the next morning: a new freeze carrying QZLT, once
        hot("")
        c.now = T("2026-12-23T02:25:00-05:00")
        z, wrote, _ = freeze_hot(c, f)
        self.assertTrue(wrote)
        self.assertEqual((z.period(), z.carried), ("2026-12-23 am", ["QZLT"]))
        r = hold_model_symbols(c)
        self.assertTrue(r.hot_frozen)
        self.assertIn("QZLT", r.symbols)
        c.now = T("2026-12-23T19:55:00-05:00")
        z, wrote, _ = freeze_hot(c, f)
        self.assertTrue(wrote)
        self.assertEqual(z.carried, [])
        # a FAM freeze has no slot
        c.model = "fam"
        ff = hot_freeze_file(prod_root, "fam")
        z, wrote, _ = freeze_hot(c, ff)
        self.assertTrue(wrote)
        self.assertEqual(z.slot, "")
        self.assertNotIn('"slot"', read_file(ff))

    def test_public_word_filter_matches_whole_words(self):
        for ok in ("Surgery Partners (QZSG) beats", "surgical robots", "Resurgence of demand", "Insurgent", "Newsom signs",
                   "newsletter", "particles", "upload", "explosive", "explodent", "Source code", "resources: none",
                   "Headlinerx"):
            self.assertFalse(public_banned(ok), ok)
        for bad in ("Sales Surged 40%", "shares surge", "SURGES", "Surge", "Latest_News", "News_Title", "Headline",
                    "headlines", "an article", "rating up_lot", "explodes higher", "Exploded", "dumped", "source: wire",
                    "Sources: x", "(news)"):
            self.assertTrue(public_banned(bad), bad)
        text, w = public_text("<article>Surgery Partners</article>", "fam/QZSG/QZSG.inc.html")
        self.assertEqual((text, w), ("<div>Surgery Partners</div>", ""))
        _, w = public_text("<p>Surgery Partners: Sales Surged</p>", "fam/QZSG/QZSG.inc.html")
        self.assertEqual(w, "public file fam/QZSG/QZSG.inc.html: 'Surged' in a public page")
        _, w = public_text("x Source: y", "p")
        self.assertEqual(w, "public file p: 'Source:' in a public page")

    def test_compare_and_promote_a_test_core(self):
        d = scratch("hold_tools")
        osa, prod_root = d + "/osa", d + "/prod_root"
        rel = "/screeners/tam/reports/tam_"
        dev, test_params = osa + "/cores/hold/tam/dev1", osa + "/var/osa_hold/tam/dev1/params.json"
        put(osa + rel + "plans.json", '{"active":[{"status":"OPEN"},{"status":"WAIT"}],'
                                      '"closed":[{"result_pct":0.1},{"result_pct":-0.05},{"result_pct":null}]}')
        put(osa + rel + "summary.json", '{"generated":"2026-12-22 20:45:03","top10":["QZAA","QZBB"]}')
        put(dev + rel + "plans.json", '{"active":[],"closed":[]}')
        put(prod_root + "/cores/tam_dev/core.json", '{"model":"tam_rules","osa_core":"dev1"}')
        put(prod_root + "/cores/tam_dev/hold/book.json",
            '{"closed":[{"invested":100000,"realized":-25000},{"invested":0,"realized":0}]}')
        c = ToolConfig(prod_root=prod_root, osa_root=osa, output_root=osa, model="tam", core="dev1",
                       now=cal.from_et(cal.Date(2026, 12, 22), 12 * 60))
        out = io.StringIO()
        self.assertEqual(promote(c, out), 1)   # no parameter file to promote
        put(test_params, '{"params":{"top":7,"min_score":60.5}}')
        out = io.StringIO()
        self.assertEqual(compare(c, out), 0)
        t = out.getvalue()
        for want in ("top: QZAA QZBB",
                     "2 active (1 open), 3 closed; results of the closed: 2 trades, 1 wins (50%), average 2.5%",
                     "traded by tam_dev: 1 closed, 0 wins, -$2.50", "  top: 10 -> 7\n", "  min_score: 55.0 -> 60.5\n"):
            self.assertIn(want, t)
        mine = prod_root + "/etc/hold/tam/main/params.json"
        self.assertEqual(promote(c, out), 0)   # shown only
        self.assertFalse(os.path.exists(mine))
        c.apply = True
        self.assertEqual(promote(c, out), 1)   # Tuesday noon
        self.assertFalse(os.path.exists(mine))
        c.now = cal.from_et(cal.Date(2026, 12, 22), 21 * 60)
        self.assertEqual(promote(c, out), 0)
        prm, why = HoldParams.load(TAM_PARAMS, core_paths(prod_root, osa, osa, "tam", "main").params_file)
        self.assertEqual(why, "")
        self.assertEqual(prm.geti("top"), 7)
        self.assertFalse(os.path.exists(mine + ".prev_20261222210000"))   # main had no file: nothing to keep
        put(test_params, '{"top":8}')
        self.assertEqual(promote(c, out), 0)
        self.assertTrue(os.path.exists(mine + ".prev_20261222210000"))
        put(test_params, '{"nope":8}')
        self.assertEqual(promote(c, out), 1)   # the run would refuse it: so does this
        c.core = "main"
        self.assertEqual(compare(c, out), 1)
        c.core = "none"
        self.assertEqual(compare(c, out), 1)


if __name__ == "__main__":
    unittest.main()
