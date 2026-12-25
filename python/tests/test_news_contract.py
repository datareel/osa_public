# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The news files the options and trading-tool projects read, written by the twin byte for byte. The fixtures
(tests/fixtures/news/contract) are synthetic: invented companies, tickers and headlines in a store day file, the bus
(events.jsonl, wake), the halts alert file and watch.json. Their bytes, and each store line's id, rating and tags, are
the reference engine's own: make_goldens.sh writes every file again through the engine's functions."""
import json
import os
import time
import unittest

from osa.calendar import market as cal
from osa.core import json_io
from osa.data.news.contract import bus_line, export_contract, halts_alert_text, staging_root, wake_text
from osa.data.news.item import When, et_day, from_line, item_id, make_item, to_line
from osa.data.news.rating import rate, tag_text
from osa.data.news.source import Request
from osa.data.news.sources import make_source
from osa.data.news.store import Store
from tests.scen import REPO, scratch

FX = REPO + "/tests/fixtures/news/contract/"


def lines_of(path):
    t = json_io.read_text(path) or ""
    return [l for l in t.split("\n") if l]


def text(path):
    with open(path, "rb") as fh:
        return fh.read().decode("utf-8")


def code_in_parens(title):
    a = title.find("(")
    if a < 0:
        return ""
    for b in range(a + 1, len(title)):
        if title[b] in " )":
            return title[a + 1:b]
    return ""


def halt(now):
    return make_item("nasdaq_halts", "ABCD trading halted (H11 regulatory concern)", When.at(now - 120), ["ABCD"],
                     "https://example.invalid/halts", "Abcd Inc (NASDAQ)", "Nasdaq Trader", "halt", None, now,
                     {"reason": "H11", "resumed": ""})


class NewsContract(unittest.TestCase):
    def test_store_lines_round_trip_byte_for_byte(self):
        lines = lines_of(FX + "store_lines.jsonl")
        self.assertGreaterEqual(len(lines), 30)
        for l in lines:
            i = from_line(l)
            self.assertIsNotNone(i)
            self.assertEqual(to_line(i), l)

    def test_item_id_is_the_store_id(self):
        for l in lines_of(FX + "store_lines.jsonl"):
            i = from_line(l)
            self.assertEqual(item_id(i.title, i.time), i.id, i.title)

    def test_rating_matches(self):
        for l in lines_of(FX + "store_lines.jsonl"):
            i = from_line(l)
            r = i.copy()
            rate(r)
            self.assertEqual((r.rating, r.rating_rule, r.rating_conf), (i.rating, i.rating_rule, i.rating_conf), i.title)

    def test_tags_match_for_news_items(self):
        for l in lines_of(FX + "store_lines.jsonl"):
            i = from_line(l)
            if i.kind != "news" or len(i.apis) > 1:
                continue
            self.assertEqual(tag_text(i.title + " " + i.summary), i.tags, i.title)

    def test_bus_lines_are_the_same_bytes(self):
        lines = lines_of(FX + "bus_lines.jsonl")
        self.assertGreaterEqual(len(lines), 7)
        for l in lines:
            j = json.loads(l)
            self.assertEqual(bus_line(j["id"], j["time"], float(j["ts"]), j["kind"], j["symbols"], j["rating"], j["title"],
                                      j["source"], j["by"]), l)
        w = text(FX + "wake.json")
        j = json.loads(w)
        self.assertEqual(wake_text(float(j["time"]), j["id"], j["kind"], j["symbols"]), w)

    def test_halts_alert_file_is_the_same_bytes(self):
        t = text(FX + "halts_alert.json")
        j = json.loads(t)
        self.assertEqual(halts_alert_text(float(j["at"]), j["local"], j["reason"]), t)

    def test_watch_json_format(self):
        t = text(FX + "watch.json")
        j = json.loads(t)
        self.assertEqual(json.dumps(j, separators=(",", ":")), t)
        prod_root = scratch("nc_watch")
        st = prod_root + "/staging"
        json_io.atomic_write(prod_root + "/watch_in.json", t)
        r = export_contract(prod_root, st, prod_root + "/watch_in.json", 1797295904, "test-host")
        self.assertTrue(r.watch)
        ot = text(st + "/news/watch.json")
        out = json.loads(ot)
        self.assertEqual(json.dumps(out, separators=(",", ":")), ot)
        self.assertEqual(list(out), ["updated", "host", "symbols"])
        self.assertIsInstance(out["updated"], float)
        self.assertEqual(len(out["symbols"]), len(j["symbols"]))
        for k, v in j["symbols"].items():
            self.assertEqual(out["symbols"][k]["sources"], v["sources"])
            self.assertEqual(list(out["symbols"][k]), ["tier", "sources", "polled"])

    def test_staging_store_is_the_day_file(self):
        prod_root = scratch("nc_store")
        st = prod_root + "/staging"
        store = Store(prod_root)
        items = [i for i in map(from_line, lines_of(FX + "store_lines.jsonl")) if et_day(i.time) == "2026-12-11"]
        now = cal.from_et(cal.parse_date("2026-12-11"), 16 * 60)
        a = store.add(items, now)
        self.assertTrue(a.ok)
        self.assertGreater(a.new_items, 20)
        r = export_contract(prod_root, st, "", now)
        self.assertGreater(r.lines, 20)
        mine = text(store.day_path("2026-12-11"))
        staged = st + "/db/news/store/2026-12-11/news.jsonl"
        self.assertEqual(mine, text(staged))
        self.assertEqual(export_contract(prod_root, st, "", now + 60).lines, 0)
        self.assertEqual(mine, text(staged))
        last = {}
        for l in lines_of(staged):
            j = json.loads(l)
            self.assertTrue(isinstance(j["time"], str) and isinstance(j["title"], str) and isinstance(j["rating"], str)
                            and isinstance(j["symbols"], list))
            last[j["id"]] = j
        self.assertEqual(len(last), a.new_items)

    def test_bus_events_from_strong_items(self):
        prod_root = scratch("nc_bus")
        st = prod_root + "/staging"
        store = Store(prod_root)
        now = cal.from_et(cal.parse_date("2026-12-11"), 10 * 60)
        h = halt(now)
        n = make_item("sec", "424B5 Abcd Inc.", When.at(now - 60), ["ABCD"], "https://example.invalid/f", "", "SEC EDGAR",
                      "filing", None, now, {"form": "424B5", "role": "Filer"})
        weak = make_item("finnhub", "Abcd shares edge higher", When.at(now - 30), ["ABCD"], "https://example.invalid/w", "",
                         "X", "news", None, now)
        self.assertTrue(h and n and weak)
        self.assertEqual(h.rating, "down_lot")
        self.assertEqual(n.rating, "down_lot")
        store.add([h, n, weak], now)
        self.assertEqual(export_contract(prod_root, st, "", now).bus_events, 2)
        lines = lines_of(st + "/news/bus/events.jsonl")
        self.assertEqual(len(lines), 2)
        halts = 0
        for l in lines:
            j = json.loads(l)
            if j["kind"] == "halt":
                halts += 1
                self.assertEqual(code_in_parens(j["title"]), "H11")
                self.assertEqual(cal.et_iso(int(j["ts"]))[:10], "2026-12-11")
            self.assertTrue(j["source"].startswith("["))
        self.assertEqual(halts, 1)
        self.assertEqual(export_contract(prod_root, st, "", now + 60).bus_events, 0)
        self.assertIn('"symbols": ["ABCD"]', text(st + "/news/bus/wake"))

    def test_halt_title_keeps_the_code_in_parentheses(self):
        n = 0
        for l in lines_of(FX + "bus_lines.jsonl"):
            j = json.loads(l)
            if j["kind"] == "halt":
                n += 1
                self.assertIn(code_in_parens(j["title"]), ("H11", "T12"))
        self.assertGreaterEqual(n, 1)

        def rss(sym, code, resume):
            return ('<?xml version="1.0" encoding="utf-8"?><rss version="2.0" xmlns:ndaq="http://www.nasdaqtrader.com/">'
                    "<channel><item><title>" + sym + "</title><ndaq:HaltDate>12/11/2026</ndaq:HaltDate>"
                    "<ndaq:HaltTime>10:01:02.123</ndaq:HaltTime><ndaq:IssueSymbol>" + sym + "</ndaq:IssueSymbol>"
                    "<ndaq:IssueName>" + sym + " Inc</ndaq:IssueName><ndaq:Market>NASDAQ</ndaq:Market><ndaq:ReasonCode>" +
                    code + "</ndaq:ReasonCode><ndaq:ResumptionDate>" + ("12/11/2026" if resume else "") +
                    "</ndaq:ResumptionDate><ndaq:ResumptionTradeTime>" + resume +
                    "</ndaq:ResumptionTradeTime></item></channel></rss>")
        cases = [("ABCD", "H11", "", "ABCD trading halted (H11 regulatory concern)"),
                 ("EFGH", "LUDP", "10:06:02",
                  "EFGH trading halted (LUDP volatility pause (LULD)), resumed 12/11/2026 10:06:02 ET"),
                 ("IJKL", "ZZ9", "", "IJKL trading halted (ZZ9)")]
        now = cal.from_et(cal.parse_date("2026-12-11"), 10 * 60 + 2)
        items = []
        for sym, code, resume, title in cases:
            p = make_source("nasdaq_halts").parse(Request(), rss(sym, code, resume), now)
            self.assertTrue(p.ok and len(p.items) == 1, p.error)
            self.assertEqual(p.items[0].title, title)
            self.assertEqual(code_in_parens(p.items[0].title), code)
            items.append(p.items[0])
        prod_root = scratch("nc_halt_title")
        st = prod_root + "/staging"
        Store(prod_root).add(items, now)
        export_contract(prod_root, st, "", now)
        codes = set()
        for l in lines_of(st + "/news/bus/events.jsonl"):
            if '"halt"' in l and json.loads(l)["kind"] == "halt":
                codes.add(code_in_parens(json.loads(l)["title"]))
        self.assertIn("H11", codes)
        self.assertTrue(codes <= {"H11", "LUDP", "ZZ9"})

    def test_unchanged_file_keeps_its_mtime(self):
        prod_root = scratch("nc_mtime")
        st = prod_root + "/staging"
        now = cal.from_et(cal.parse_date("2026-12-11"), 10 * 60)
        Store(prod_root).add([halt(now)], now)
        r = export_contract(prod_root, st, "", now)
        self.assertEqual((r.lines, r.bus_events), (1, 1))
        day = st + "/db/news/store/2026-12-11/news.jsonl"
        bus = st + "/news/bus/events.jsonl"
        old = time.time() - 7200
        os.utime(day, (old, old))
        os.utime(bus, (old, old))
        r2 = export_contract(prod_root, st, "", now + 60)
        self.assertEqual((r2.lines, r2.bus_events), (0, 0))
        self.assertEqual(int(os.path.getmtime(day)), int(old))
        self.assertEqual(int(os.path.getmtime(bus)), int(old))

    def test_contract_paths_are_relative_paths_under_osa(self):
        prod_root = scratch("nc_paths")
        self.assertEqual(staging_root(prod_root), prod_root + "/staging/osa_data")


if __name__ == "__main__":
    unittest.main()
