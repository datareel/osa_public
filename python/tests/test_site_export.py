# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""osa export site, with the engine's test cases (test_site_export): a scratch data folder with hand-written journals
is exported and compared field by field with a hand-written file; replayed days are never published; every key the
site reads is present; no AI name and no owner or core name reaches the file; the site rules fail closed; the
production trader page keeps the stock project's page structure (fixtures/trader_page) and the day window.

The engine's trader report tests (osa report trader) belong with the report module."""
import json
import math
import os
import unittest

from osa.calendar import market as cal
from osa.core import json_io
from osa.export import site_export as se
from tests import scen

NOW = 1797004800   # 2026-12-11T11:00:00 ET


def put(p, text):
    json_io.atomic_write(p, text)


def core_from_repo(prod_root, name):
    put(prod_root + "/cores/" + name + "/core.json", json_io.read_text(scen.REPO + "/cores/" + name + "/core.json"))


SITE_CFG = ('{"show_ai": true, "ai_core": "ai_trader", "private_words": ["owner"], '
            '"code_names": {"public": "phobos", "private_rules": "kestrel", "ai_trader": "deimos"}}')


def world(name):
    """The engine's scratch world (hand calculation in the engine's test): public is the production rules core,
    ai_trader the AI core, open_momentum has days but no code name, private_rules has a code name but is not the
    production core."""
    prod_root = scen.scratch(name)
    put(prod_root + "/cores/registry.json", '{"production": "public"}')
    for c in ("public", "ai_trader", "open_momentum", "private_rules"):
        core_from_repo(prod_root, c)
    put(prod_root + "/etc/ocacore_site.json", SITE_CFG)
    p10 = prod_root + "/cores/public/2026-12-10/"
    put(p10 + "journal.jsonl", "\n".join([
        '{"type":"order","id":1,"symbol":"AAA","side":"BUY","otype":"LIMIT","qty":100,"limit":100000,"stop":0,"purpose":"entry","tag":"b1","risk_stop":95000,"placed":0,"time":"2026-12-10T09:39:00"}',
        '{"type":"fill","id":1,"symbol":"AAA","side":"BUY","qty":100,"price":100000,"t":0,"purpose":"entry","tag":"b1","time":"2026-12-10T09:40:00"}',
        '{"type":"order","id":2,"symbol":"AAA","side":"SELL","otype":"STOP","qty":100,"limit":0,"stop":95000,"purpose":"stop","tag":"sl","risk_stop":0,"placed":0,"time":"2026-12-10T09:40:00"}',
        '{"type":"order","id":3,"symbol":"AAA","side":"SELL","otype":"LIMIT","qty":50,"limit":110000,"stop":0,"purpose":"target","tag":"t1","risk_stop":0,"placed":0,"time":"2026-12-10T09:40:00"}',
        '{"type":"fill","id":3,"symbol":"AAA","side":"SELL","qty":50,"price":110000,"t":0,"purpose":"target","tag":"t1","time":"2026-12-10T10:00:00"}',
        '{"type":"fill","id":2,"symbol":"AAA","side":"SELL","qty":50,"price":95000,"t":0,"purpose":"stop","tag":"sl","time":"2026-12-10T10:30:00"}',
        '{"type":"refused","symbol":"ZZZ","side":"BUY","purpose":"entry","qty":10,"reason":"max_open_positions reached","time":"2026-12-10T10:40:00"}',
        '{"type":"fill","id":4,"symbol":"BBB","side":"BUY","qty":200,"price":50000,"t":0,"purpose":"entry","tag":"b1","time":"2026-12-10T11:00:00"}',
        '{"type":"fill","id":5,"symbol":"BBB","side":"SELL","qty":200,"price":47000,"t":0,"purpose":"flatten","tag":"flat","time":"2026-12-10T15:56:00"}',
        '{"type":"snapshot","cash":249650000,"realized":-350000,"time":"2026-12-10T20:00:00"}']) + "\n")
    put(p10 + "summary.json", '{"core":"public","day":"2026-12-10","realized":-35.0,"round_trips":2}')
    p11 = prod_root + "/cores/public/2026-12-11/"
    put(p11 + "journal.jsonl", "\n".join([
        '{"type":"fill","id":6,"symbol":"CCC","side":"BUY","qty":100,"price":200000,"t":0,"purpose":"entry","tag":"b1","time":"2026-12-11T09:50:00"}',
        '{"type":"fill","id":7,"symbol":"CCC","side":"SELL","qty":100,"price":210000,"t":0,"purpose":"target","tag":"t1","time":"2026-12-11T10:10:00"}',
        '{"type":"order","id":8,"symbol":"DDD","side":"BUY","otype":"LIMIT","qty":50,"limit":80000,"stop":0,"purpose":"entry","tag":"b1","risk_stop":76000,"placed":0,"time":"2026-12-11T10:19:00"}',
        '{"type":"fill","id":8,"symbol":"DDD","side":"BUY","qty":50,"price":80000,"t":0,"purpose":"entry","tag":"b1","time":"2026-12-11T10:20:00"}',
        '{"type":"order","id":9,"symbol":"DDD","side":"SELL","otype":"STOP","qty":50,"limit":0,"stop":76000,"purpose":"stop","tag":"sl","risk_stop":0,"placed":0,"time":"2026-12-11T10:20:00"}',
        '{"type":"order","id":10,"symbol":"DDD","side":"SELL","otype":"LIMIT","qty":25,"limit":90000,"stop":0,"purpose":"target","tag":"t1","risk_stop":0,"placed":0,"time":"2026-12-11T10:20:00"}',
        '{"type":"order","id":11,"symbol":"DDD","side":"SELL","otype":"LIMIT","qty":25,"limit":95000,"stop":0,"purpose":"target","tag":"t2","risk_stop":0,"placed":0,"time":"2026-12-11T10:20:00"}',
        '{"type":"cancel","id":11,"why":"test","time":"2026-12-11T10:30:00"}']) + "\n")
    put(p11 + "inputs.jsonl",
        '{"type":"minute","m":640,"bars":[["DDD",0,82000,82000,82000,82000,100]],"rows":[]}\n'
        '{"type":"minute","m":658,"bars":[["DDD",0,84000,84000,84000,84000,100],["CCC",0,1,1,1,1,1]],"rows":[]}\n')
    a10 = prod_root + "/cores/ai_trader/2026-12-10/"
    put(a10 + "journal.jsonl", "\n".join([
        '{"type":"fill","id":1,"symbol":"EEE","side":"BUY","qty":10,"price":500000,"t":0,"purpose":"entry","tag":"b1","time":"2026-12-10T09:45:00"}',
        '{"type":"fill","id":2,"symbol":"EEE","side":"SELL","qty":10,"price":520000,"t":0,"purpose":"target","tag":"t1","time":"2026-12-10T10:15:00"}',
        '{"type":"fill","id":3,"symbol":"FFF","side":"BUY","qty":20,"price":100000,"t":0,"purpose":"entry","tag":"b1","time":"2026-12-10T11:00:00"}',
        '{"type":"fill","id":4,"symbol":"FFF","side":"SELL","qty":20,"price":98000,"t":0,"purpose":"stop","tag":"sl","time":"2026-12-10T11:30:00"}']) + "\n")
    put(a10 + "decisions.jsonl", "\n".join([
        '{"symbol":"EEE","model":"ai_trader","result":"placed","why":"placed","reason":"Mistral sees a momentum breakout","time":"2026-12-10T09:44:00"}',
        '{"symbol":"FFF","model":"ai_trader","result":"refused","why":"over max_risk_per_trade","reason":"too big","time":"2026-12-10T10:50:00"}',
        '{"symbol":"FFF","model":"ai_trader","result":"placed","why":"placed","reason":"VWAP reclaim on rising volume","time":"2026-12-10T10:59:00"}',
        '{"symbol":"EEE","model":"ai_trader","result":"placed","why":"placed","reason":"a later plan","time":"2026-12-10T12:00:00"}']) + "\n")
    put(a10 + "inputs.jsonl", '{"type":"ai","t":1,"ok":true,"cost_usd":1.25}\n{"type":"ai","t":2,"ok":true,"cost_usd":0.75}\n')
    put(a10 + "summary.json", '{"realized": 99.0}')
    put(prod_root + "/cores/open_momentum/2026-12-10/journal.jsonl",
        '{"type":"fill","id":1,"symbol":"OOO","side":"BUY","qty":1,"price":10000,"t":0,"purpose":"entry","tag":"b1","time":"2026-12-10T09:45:00"}\n')
    put(prod_root + "/var/manager_status.json", '{"time":"2026-12-11T10:59:00","cores":{"public":{"day":"2026-12-11"}}}')
    return prod_root


EXPECTED = {
    "schema": "ocacore-site/1", "project": "osa", "generated_utc": "2026-12-11T16:00:00Z", "generated_epoch": 1797004800,
    "public_names": True, "show_ai": True,
    "cores": [
        {"key": "sip_rules", "label": "SIP Rule Based Trader", "code_name": "phobos", "model": "SIP", "kind": "rules",
         "mode": "virtual", "status": "active", "running": True,
         "description": "Fixed rules, no AI: trades the SIP day trade top 10 on a virtual account with an entry, a stop and targets on every trade, flat by the end of the day.",
         "currency": "USD", "starting_cash": 25000, "started": "2026-12-10T04:00:00", "link": "/stocks/sip/trader.php",
         "score": {"equity": 25085, "pnl": 85, "realized": 65, "unrealized": 20, "today_pnl": 120, "win_rate": 66.7,
                   "wins": 2, "losses": 1, "closes": 3, "entries": 4, "max_drawdown": 35, "fees": 0},
         "days": [{"date": "2026-12-10", "equity": 24965, "pnl": -35, "realized": -35, "trades": 2}],
         "positions": [{"symbol": "DDD", "side": "long", "qty": 50, "entry": 8.0, "mark": 8.4, "stop": 7.6,
                        "targets": [9.0], "unrealized": 20, "unrealized_pct": 5.0, "opened": "2026-12-11T10:20:00"}],
         "trades": [
             {"symbol": "AAA", "side": "long", "qty": 100, "entry": 10.0, "exit": 10.25, "opened": "2026-12-10T09:40:00",
              "closed": "2026-12-10T10:30:00", "pnl": 25, "pnl_pct": 2.5, "reason": "SIP plan entry",
              "exit_reason": "target 1, then stop"},
             {"symbol": "BBB", "side": "long", "qty": 200, "entry": 5.0, "exit": 4.7, "opened": "2026-12-10T11:00:00",
              "closed": "2026-12-10T15:56:00", "pnl": -60, "pnl_pct": -6.0, "reason": "SIP plan entry",
              "exit_reason": "flatten"},
             {"symbol": "CCC", "side": "long", "qty": 100, "entry": 20.0, "exit": 21.0, "opened": "2026-12-11T09:50:00",
              "closed": "2026-12-11T10:10:00", "pnl": 100, "pnl_pct": 5.0, "reason": "SIP plan entry",
              "exit_reason": "target 1"}]},
        {"key": "sip_ai", "label": "SIP AI Trader", "code_name": "deimos", "model": "SIP", "kind": "ai",
         "mode": "virtual", "status": "active", "running": False,
         "description": "Fully AI, no fixed rules: plans its own day trades from the SIP stocks in play list, each with an entry, a stop and targets. Virtual account.",
         "currency": "USD", "starting_cash": 25000, "started": "2026-12-10T04:00:00", "link": "/stocks/",
         "score": {"equity": 25016, "pnl": 16, "realized": 16, "unrealized": 0, "today_pnl": 0, "win_rate": 50.0,
                   "wins": 1, "losses": 1, "closes": 2, "entries": 2, "max_drawdown": 0, "fees": 0,
                   "ai_cost": 2.0, "net_after_ai": 14.0},
         "days": [{"date": "2026-12-10", "equity": 25016, "pnl": 16, "realized": 16, "trades": 2}],
         "positions": [],
         "trades": [
             {"symbol": "EEE", "side": "long", "qty": 10, "entry": 50.0, "exit": 52.0, "opened": "2026-12-10T09:45:00",
              "closed": "2026-12-10T10:15:00", "pnl": 20, "pnl_pct": 4.0, "reason": "AI trade plan",
              "exit_reason": "target 1"},
             {"symbol": "FFF", "side": "long", "qty": 20, "entry": 10.0, "exit": 9.8, "opened": "2026-12-10T11:00:00",
              "closed": "2026-12-10T11:30:00", "pnl": -4, "pnl_pct": -2.0, "reason": "VWAP reclaim on rising volume",
              "exit_reason": "stop"}]}]}


def flatten(v, at, out):
    if isinstance(v, dict) and v:
        for k in v:
            flatten(v[k], at + "." + k, out)
    elif isinstance(v, list) and v:
        for i, x in enumerate(v):
            flatten(x, "%s[%d]" % (at, i), out)
    else:
        out[at] = v


def same(a, b):
    num = lambda x: isinstance(x, (int, float)) and not isinstance(x, bool)
    if num(a) and num(b):
        return abs(a - b) < 1e-9
    return a == b


def count_of(s, what):
    return s.count(what)


def all_of(s, open_, close):
    v = []
    i = s.find(open_)
    while i >= 0:
        a = i + len(open_)
        b = s.find(close, a)
        if b < 0:
            break
        v.append(s[a:b])
        i = s.find(open_, i + 1)
    return v


class Export(unittest.TestCase):
    def assertSameDoc(self, doc):
        got, want = {}, {}
        flatten(doc, "", got)
        flatten(EXPECTED, "", want)
        for k, v in want.items():
            self.assertIn(k, got)
            self.assertTrue(same(got[k], v), "%s: got %r, want %r" % (k, got[k], v))
        self.assertEqual(sorted(set(got) - set(want)), [])

    def test_golden_export_matches_the_hand_written_file(self):
        prod_root = world("site_golden")
        ex = se.build_site_export(prod_root, NOW)
        self.assertTrue(ex.ok, ex.error)
        self.assertSameDoc(ex.doc)
        self.assertIn("summary.json realized 99.0 differs", "\n".join(ex.notes))
        self.assertEqual(len(ex.doc["cores"]), 2)

    def test_replay_marked_days_are_never_published(self):
        prod_root = world("site_no_replay")
        r9 = prod_root + "/cores/public/2026-12-09/"
        put(r9 + "journal.jsonl",
            '{"type":"fill","id":1,"symbol":"RPLY","side":"BUY","qty":1000,"price":100000,"t":0,"purpose":"entry","tag":"b1","origin":"replay","time":"2026-12-09T09:40:00"}\n'
            '{"type":"fill","id":2,"symbol":"RPLY","side":"SELL","qty":1000,"price":150000,"t":0,"purpose":"target","tag":"t1","origin":"replay","time":"2026-12-09T10:40:00"}\n'
            '{"type":"snapshot","cash":255000000,"realized":50000000,"origin":"replay","time":"2026-12-09T20:00:00"}\n')
        a9 = prod_root + "/cores/ai_trader/2026-12-09/"
        put(a9 + "journal.jsonl",
            '{"type":"fill","id":1,"symbol":"RPLZ","side":"BUY","qty":10,"price":100000,"t":0,"purpose":"entry","tag":"b1","time":"2026-12-09T09:40:00"}\n'
            '{"type":"fill","id":2,"symbol":"RPLZ","side":"SELL","qty":10,"price":200000,"t":0,"purpose":"target","tag":"t1","time":"2026-12-09T10:40:00"}\n')
        put(a9 + "decisions.jsonl",
            '{"symbol":"RPLZ","model":"ai_trader","result":"placed","why":"placed","reason":"x","origin":"replay","time":"2026-12-09T09:39:00"}\n')
        self.assertEqual(se.day_origin(r9), "replay")
        self.assertEqual(se.day_origin(a9), "replay")
        self.assertEqual(se.day_origin(prod_root + "/cores/public/2026-12-10/"), "")
        ex = se.build_site_export(prod_root, NOW)
        self.assertTrue(ex.ok)
        self.assertSameDoc(ex.doc)
        text = json.dumps(ex.doc)
        for bad in ("RPLY", "RPLZ", "2026-12-09"):
            self.assertNotIn(bad, text)
        notes = "\n".join(ex.notes)
        self.assertIn("public 2026-12-09: replay records", notes)
        self.assertIn("ai_trader 2026-12-09: replay records", notes)
        p = se.build_trader_page(prod_root, NOW)
        self.assertTrue(p.ok)
        self.assertEqual(p.days, 2)
        self.assertNotIn("RPLY", p.html)
        self.assertNotIn("2026-12-09", p.html)
        self.assertTrue(any("public 2026-12-09: replay records" in n for n in p.notes))

    def test_export_has_every_key_the_site_reads(self):
        ex = se.build_site_export(world("site_schema"), NOW)
        self.assertTrue(ex.ok)
        d = ex.doc
        self.assertEqual((d["schema"], d["project"], d["public_names"]), ("ocacore-site/1", "osa", True))
        self.assertIsInstance(d["generated_epoch"], int)
        self.assertTrue(d["generated_utc"].endswith("Z"))
        self.assertIsInstance(d["show_ai"], bool)
        self.assertLessEqual(len(d["cores"]), 12)
        for c in d["cores"]:
            for k in ("key", "label", "model", "kind", "mode", "status", "description", "currency", "started", "link",
                      "code_name"):
                self.assertIsInstance(c[k], str)
            self.assertIsInstance(c["running"], bool)
            self.assertIn(c["mode"], ("virtual", "paper", "live"))
            self.assertTrue(c["link"].startswith("/stocks/"))
            self.assertIn(c["kind"], ("rules", "ai"))
            self.assertEqual(se.valid_code_name(c["code_name"], set()), c["code_name"])
            self.assertLessEqual(len(c["description"]), 300)
            for k in ("equity", "pnl", "realized", "unrealized", "today_pnl", "wins", "losses", "closes", "entries",
                      "max_drawdown", "fees"):
                self.assertIsInstance(c["score"][k], (int, float))
            if c["kind"] == "ai":
                self.assertIsInstance(c["score"]["ai_cost"], float)
            for x in c["days"]:
                self.assertEqual((len(x["date"]), x["date"][4], x["date"][7]), (10, "-", "-"))
            for x in c["trades"]:
                self.assertEqual(len(x["opened"]), 19)
                self.assertLessEqual(len(x["reason"]), 300)

    def test_no_ai_or_owner_name_in_the_export(self):
        prod_root = world("site_names")
        a9 = prod_root + "/cores/ai_trader/2026-12-09/"
        put(a9 + "journal.jsonl",
            '{"type":"fill","id":1,"symbol":"GGG","side":"BUY","qty":1,"price":100000,"t":0,"purpose":"entry","tag":"b1","time":"2026-12-09T10:00:00"}\n'
            '{"type":"fill","id":2,"symbol":"GGG","side":"SELL","qty":1,"price":100000,"t":0,"purpose":"exit","tag":"x","time":"2026-12-09T10:05:00"}\n')
        put(a9 + "decisions.jsonl",
            '{"symbol":"GGG","result":"placed","reason":"owner\'s rule, as Llama and DeepSeek agree","time":"2026-12-09T09:59:00"}\n')
        ex = se.build_site_export(prod_root, NOW)
        self.assertTrue(ex.ok)
        text = json.dumps(ex.doc).lower()
        for bad in ("mistral", "llama", "deepseek", "owner", "kestrel", "open_momentum", "private_rules",
                    "ai_trader"):
            self.assertNotIn(bad, text)
        self.assertNotIn('"public"', text)
        self.assertIn('"ai trade plan"', text)
        self.assertEqual(se.forbidden_text(ex.doc, {"owner", "public", "ai_trader"}), [])

    def test_the_last_check_finds_names_anywhere_but_tickers(self):
        doc = {"cores": [{"description": "a Mistral plan", "symbol": "GROK", "label": "kestrel core"}]}
        self.assertEqual(len(se.forbidden_text(doc, {"kestrel"})), 2)
        self.assertEqual(se.forbidden_text({"public_names": True, "x": "the publications"}, {"public"}), [])
        self.assertEqual(se.valid_code_name("deimos", set()), "deimos")
        self.assertEqual(se.valid_code_name("Llama 2", set()), "")
        self.assertEqual(se.valid_code_name("public", {"public"}), "")
        self.assertEqual(se.valid_code_name("-x", set()), "")
        self.assertEqual(se.valid_code_name("a-very-long-code-name-of-25", set()), "")

    def test_site_rules_fail_closed(self):
        prod_root = world("site_noai")
        put(prod_root + "/etc/ocacore_site.json",
            '{"show_ai": false, "ai_core": "ai_trader", "code_names": {"public": "phobos", "ai_trader": "deimos"}}')
        ex = se.build_site_export(prod_root, NOW)
        self.assertTrue(ex.ok)
        self.assertFalse(ex.doc["show_ai"])
        self.assertEqual([c["key"] for c in ex.doc["cores"]], ["sip_rules"])
        prod_root = world("site_badname")
        put(prod_root + "/etc/ocacore_site.json",
            '{"ai_core": "ai_trader", "code_names": {"public": "open_momentum", "ai_trader": "Mistral"}}')
        self.assertEqual(se.build_site_export(prod_root, NOW).doc["cores"], [])
        prod_root = world("site_aiprod")
        put(prod_root + "/cores/registry.json", '{"production": "ai_trader"}')
        self.assertEqual(se.build_site_export(prod_root, NOW).doc["cores"], [])
        prod_root = world("site_badcfg")
        put(prod_root + "/etc/ocacore_site.json", '{"show_ai": true, "code_name": {"public": "phobos"}}')
        ok, ex, why = se.write_site_export(prod_root, NOW)
        self.assertFalse(ok)
        self.assertIn("unknown key: code_name", why)
        self.assertFalse(os.path.exists(se.site_export_path(prod_root)))
        os.remove(prod_root + "/etc/ocacore_site.json")
        ok, ex, why = se.write_site_export(prod_root, NOW)
        self.assertFalse(ok)
        self.assertIn("no site config", why)
        prod_root = world("site_stale")
        put(prod_root + "/var/manager_status.json", '{"time":"2026-12-11T10:49:00","cores":{"public":{}}}')
        self.assertFalse(se.build_site_export(prod_root, NOW).doc["cores"][0]["running"])

    def test_write_puts_one_file_in_the_staging_folder(self):
        prod_root = world("site_write")
        ok, ex, why = se.write_site_export(prod_root, NOW)
        self.assertTrue(ok, why)
        p = se.site_export_path(prod_root)
        self.assertEqual(p, prod_root + "/website/staging/ocacore/osa_cores.json")
        self.assertEqual(json_io.read_json(p)[0], ex.doc)
        files = [f for _, _, fs in os.walk(prod_root + "/website") for f in fs]
        self.assertEqual(files, ["osa_cores.json"])
        self.assertEqual(se.site_export_valid(ex.doc), (True, ""))
        self.assertFalse(se.site_export_valid({"schema": "x"})[0])

    def test_site_config_copy(self):
        prod_root = world("site_cfg_copy")
        ok, ex, why = se.write_site_export(prod_root, NOW)
        self.assertTrue(ok)
        self.assertEqual(se.site_config_copy_path(prod_root), prod_root + "/staging/osa_data/etc/ocacore_site.json")
        cfg = json_io.read_text(prod_root + "/etc/ocacore_site.json")
        self.assertEqual(json_io.read_text(se.site_config_copy_path(prod_root)), cfg)
        put(prod_root + "/etc/ocacore_site.json", '{"show_ai": true, "code_name": {"public": "phobos"}}')
        self.assertFalse(se.copy_site_config(prod_root)[0])
        self.assertEqual(json_io.read_text(se.site_config_copy_path(prod_root)), cfg)
        osa = prod_root + "/handed_over"
        os.makedirs(osa)
        put(prod_root + "/etc/output_root.json", '{"schema": "output_root/1", "root": "' + osa + '"}')
        put(prod_root + "/etc/ocacore_site.json", cfg)
        self.assertTrue(se.copy_site_config(prod_root)[0])
        self.assertEqual(json_io.read_text(osa + "/etc/ocacore_site.json"), cfg)

    def test_repo_site_config(self):
        sc, e = se.load_site_config(json_io.read_json(scen.REPO + "/etc/ocacore_site.json")[0])
        self.assertEqual(e, [])
        self.assertEqual(sc.ai_core, "ai_trader")
        self.assertEqual(sc.code_names["public"], "phobos")


class TraderPage(unittest.TestCase):
    def test_trader_page_for_the_production_core_matches_the_page_structure(self):
        prod_root = world("trader_page")
        ref, _ = json_io.read_json(scen.REPO + "/tests/fixtures/trader_page/old_osa_structure.json")
        ok, p, why = se.write_trader_page(prod_root, NOW)
        self.assertTrue(ok, why)
        self.assertEqual((p.core, p.days, p.trades), ("public", 2, 4))
        html = json_io.read_text(se.trader_page_path(prod_root))
        self.assertEqual(html, p.html)
        self.assertEqual(se.trader_page_path(prod_root), prod_root + "/staging/osa_data/screeners/sip/trader/sip_trader.inc.html")
        self.assertEqual(html[:html.find("\n")], ref["first_line"])
        want = [h for h in ref["headings"] if h != "Fill check"]
        got = [h[h.find(">") + 1:] for h in all_of(html, "<h2", "</h2>")]
        self.assertEqual(got, want)
        n = 0
        for t in ref["tables"]:
            tid = t["id"]
            if tid == "osa-trader-fills":
                continue
            n += 1
            open_ = '<table class="' + t["class"] + '" id="' + tid + ("-" if tid == "osa-trader-trades" else '"><thead><tr>')
            at = html.find(open_)
            self.assertGreaterEqual(at, 0, tid)
            head = html[at:html.find("</thead>", at)]
            keys = all_of(head, 'data-k="', '"')
            num = [th[8:th.find('"', 8)] for th in all_of(head, "<th ", ">") if 'class="osa-num"' in th]
            self.assertEqual(keys, t["keys"])
            self.assertEqual(num, t["num"])
        self.assertEqual(n, 5)
        known = {"osa-wl", "osa-wl-body", "osa-wl-name", "osa-wl-count", "osa-wl-tools", "osa-trader-sec",
                 "osa-trader-day", "osa-trader-daylist", "osa-trader-daytools", "osa-trader-day-net", "osa-trader-day-r",
                 "osa-trader-window", "osa-trader-window-note", "osa-win", "osa-win-short", "osa-win-long", "osa-old"}
        known.update(ref["classes"])
        for g in all_of(html, 'class="', '"'):
            for c in g.split(" "):
                if c:
                    self.assertIn(c, known)
        self.assertIn(ref["script"], html)
        self.assertIn('data-v="AAA"', html)
        self.assertIn("target 1, then stop", html)
        self.assertIn('<td class="osa-tick" data-v="DDD">DDD</td>', html)
        self.assertIn(">Net 65.00</span>", html)
        self.assertNotIn("No trades yet.", html)
        self.assertIn("Tables show the last 60 trading days; totals since the start.", html)
        self.assertNotIn("osa-win", html)
        self.assertNotIn("osa-old", html)
        self.assertEqual(count_of(html, '<details class="osa-wl osa-trader-sec"><summary><h2>'), 3)
        self.assertNotIn(" open>", html)
        self.assertIn('<details class="osa-wl osa-trader-day" data-day="2026-12-11"><summary><span class="osa-wl-name">'
                      'Fri 2026-12-11</span><span class="osa-wl-count">2 trades (1 open), 1 win / 0 losses</span>'
                      '<span class="osa-trader-day-net osa-up">Net 100.00</span></summary>', html)
        self.assertIn('<details class="osa-wl osa-trader-day" data-day="2026-12-10"><summary><span class="osa-wl-name">'
                      'Thu 2026-12-10</span><span class="osa-wl-count">2 trades, 1 win / 1 loss</span>'
                      '<span class="osa-trader-day-net osa-down">Net -35.00</span>'
                      '<span class="osa-trader-day-r">Net +0.50 R (1 of 2 trades)</span></summary>', html)
        self.assertNotIn("data-osa-filter=", html)
        self.assertIn("data-osa-day-filter", html)
        self.assertEqual((p.window_days, p.window_shown), (60, 30))
        t0 = os.stat(se.trader_page_path(prod_root)).st_mtime_ns
        self.assertTrue(se.write_trader_page(prod_root, NOW)[0])
        self.assertEqual(os.stat(se.trader_page_path(prod_root)).st_mtime_ns, t0)

    def test_report_trader_writes_every_file_once(self):
        # A71: the page, its public copy, the standalone page, the CSV twins and the headline JSON; unchanged text is
        # not written again; a dry run has its own names
        from osa.report.trader_report import TraderReportOptions, trader_report_name, write_trader_report
        prod_root = world("trader_report")
        root = os.path.join(prod_root, "out")
        r = write_trader_report(TraderReportOptions(prod_data=prod_root, root=root, now=NOW, kill="test halt"))
        self.assertTrue(r.ok, r.error)
        self.assertEqual((r.core, r.days, r.trades), ("public", 2, 4))
        d = root + "/screeners/sip/trader/"
        for f in ("sip_trader.inc.html", "sip_trader_public.inc.html", "sip_trader.html", "sip_trader_trades.csv",
                  "sip_trader_days.csv", "sip_trader.json"):
            self.assertTrue(os.path.exists(d + f), f)
        for f in ("sip_trader_trades.csv", "sip_trader_days.csv"):
            self.assertTrue(os.path.exists(root + "/var/internal/screeners/sip/trader/" + f), f)
        self.assertEqual(len(r.written), 8)
        head = json_io.read_text(d + "sip_trader.json")
        self.assertTrue(head.startswith('{\n "mode": '), head)
        j = json.loads(head)
        self.assertEqual((j["days"], j["trades"], j["kill"], j["daily_goal"]), (2, 4, "test halt", None))
        self.assertTrue(json_io.read_text(d + "sip_trader.html").startswith("<!doctype html>"))
        self.assertTrue(json_io.read_text(d + "sip_trader_trades.csv").startswith("Day,Ticker,Session,"))
        again = write_trader_report(TraderReportOptions(prod_data=prod_root, root=root, now=NOW, kill="test halt"))
        self.assertEqual(again.written, [])
        self.assertEqual(trader_report_name("dry_run"), "sip_trader_dry_run")
        self.assertFalse(write_trader_report(TraderReportOptions(prod_data=prod_root, root=root, mode="live")).ok)

    def test_trader_page_is_never_empty(self):
        prod_root = scen.scratch("trader_page_empty")
        put(prod_root + "/cores/registry.json", '{"production": "public"}')
        core_from_repo(prod_root, "public")
        ok, p, why = se.write_trader_page(prod_root, NOW)
        self.assertTrue(ok)
        self.assertIn("No trades yet.", p.html)
        self.assertIn('id="osa-trader-days"', p.html)
        v3 = scen.scratch("trader_page_none")
        put(v3 + "/cores/registry.json", '{"production": ""}')
        ok, p, why = se.write_trader_page(v3, NOW)
        self.assertFalse(ok)
        self.assertTrue(why)
        self.assertFalse(os.path.exists(se.trader_page_path(v3)))

    @staticmethod
    def window_world(name, ndays):
        prod_root = scen.scratch(name)
        put(prod_root + "/cores/registry.json", '{"production": "public"}')
        core_from_repo(prod_root, "public")
        z = cal.days_from_civil(cal.parse_date("2026-08-03"))
        n = 0
        while n < ndays:
            x = cal.civil_from_days(z)
            z += 1
            if cal.weekday(x) in (0, 6):
                continue
            day = cal.iso(x)
            sell = "105000" if n % 2 == 0 else "95000"
            s = "T%d" % n
            put(prod_root + "/cores/public/" + day + "/journal.jsonl",
                '{"type":"order","id":1,"symbol":"' + s + '","side":"BUY","otype":"LIMIT","qty":100,"limit":100000,'
                '"stop":0,"purpose":"entry","tag":"b1","risk_stop":95000,"placed":0,"time":"' + day + 'T09:39:00"}\n'
                '{"type":"fill","id":1,"symbol":"' + s + '","side":"BUY","qty":100,"price":100000,"t":0,'
                '"purpose":"entry","tag":"b1","time":"' + day + 'T09:40:00"}\n'
                '{"type":"fill","id":2,"symbol":"' + s + '","side":"SELL","qty":100,"price":' + sell + ',"t":0,'
                '"purpose":"target","tag":"t1","time":"' + day + 'T10:40:00"}\n')
            n += 1
        return prod_root

    def test_trader_page_shows_the_last_60_trading_days_and_totals_since_the_start(self):
        prod_root = self.window_world("trader_page_window", 70)
        p = se.build_trader_page(prod_root, NOW)
        self.assertTrue(p.ok)
        self.assertEqual(p.notes, [])
        html = p.html
        self.assertEqual((p.days, p.trades, len(p.trade_rows), len(p.day_rows)), (70, 70, 70, 70))
        self.assertIn("<dt>Trading days</dt><dd>70</dd>", html)
        self.assertIn("<dt>Trades</dt><dd>70 (70 closed)</dd>", html)
        self.assertEqual(count_of(html, '<details class="osa-wl osa-trader-day'), 60)
        self.assertEqual(count_of(html, '<details class="osa-wl osa-trader-day osa-old"'), 30)
        self.assertNotIn(" open>", html)
        newest, oldest_kept = p.day_rows[-1]["Day"], p.day_rows[10]["Day"]
        self.assertIn('data-day="' + newest + '"><summary>', html)
        self.assertIn('data-day="' + oldest_kept + '"', html)
        self.assertNotIn('data-day="' + p.day_rows[9]["Day"] + '"', html)
        self.assertNotIn('id="osa-trader-trades-' + p.day_rows[9]["Day"] + '"', html)
        self.assertIn('1 trade, 0 wins / 1 loss</span><span class="osa-trader-day-net osa-down">Net -50.00</span>'
                      '<span class="osa-trader-day-r">Net -1.00 R</span>', html)
        a = html.find('id="osa-trader-days"')
        dt = html[a:html.find("</table>", a)]
        self.assertEqual(count_of(dt, "<tr"), 61)
        self.assertEqual(count_of(dt, '<tr class="osa-old">'), 30)
        r = html.find('<input type="radio" class="osa-win osa-win-short" name="osa-trader-window" '
                      'id="osa-trader-win-short" checked>')
        self.assertGreaterEqual(r, 0)
        self.assertLess(r, html.find("<h2>Week by week</h2>"))
        self.assertIn('<label for="osa-trader-win-short">Last 30 days</label><label for="osa-trader-win-long">Last 60 '
                      'days</label>', html)
        q = se.build_trader_page(prod_root, NOW, se.TraderPageOptions(days=10, shown=5))
        self.assertEqual(count_of(q.html, '<details class="osa-wl osa-trader-day'), 10)
        self.assertEqual(count_of(q.html, '<details class="osa-wl osa-trader-day osa-old"'), 5)
        put(prod_root + "/etc/trader_page.json", '{"days": 20, "shown": 20}')
        q = se.build_trader_page(prod_root, NOW)
        self.assertEqual(count_of(q.html, '<details class="osa-wl osa-trader-day'), 20)
        self.assertNotIn("osa-win", q.html)
        self.assertIn("Tables show the last 20 trading days", q.html)
        for bad in ('{"days": 20, "shown": 30}', '{"days": 0}', '{"days": 60, "show": 30}', '{"days": "60"}', "[1]"):
            put(prod_root + "/etc/trader_page.json", bad)
            w, why = se.load_trader_page_window(prod_root)
            self.assertTrue(why)
            self.assertEqual((w.days, w.shown), (60, 30))
            q = se.build_trader_page(prod_root, NOW)
            self.assertEqual(len(q.notes), 1)
            self.assertEqual(count_of(q.html, '<details class="osa-wl osa-trader-day'), 60)
        os.remove(prod_root + "/etc/trader_page.json")
        v3 = self.window_world("trader_page_window_short", 12)
        s3 = se.build_trader_page(v3, NOW)
        self.assertEqual(count_of(s3.html, '<details class="osa-wl osa-trader-day'), 12)
        self.assertNotIn("osa-old", s3.html)
        self.assertNotIn("osa-win", s3.html)

    def test_public_copy_has_no_live_tables_or_prices(self):
        p = se.build_trader_page(world("trader_page_public"), NOW, se.TraderPageOptions(public_copy=True))
        self.assertNotIn("osa-trader-held", p.html)
        self.assertNotIn("osa-trader-open", p.html)
        self.assertNotIn('data-k="Avg_Buy"', p.html)
        self.assertIn('data-v="CCC"', p.html)


class SyncCfa9c35(unittest.TestCase):
    """The engine's cfa9c35 tests of the export: A425 private text, A404/A405/A132 shorts and carried positions,
    A442 deposits, A134 the kill switch badge, A208 hold rows (synthetic books)."""

    def test_private_text_in_a_reason_is_replaced(self):
        d = scen.scratch("site_private")
        put(d + "/prompts/plan.md", "Always sell half of the shares at the first target, then trail the rest.")
        put(d + "/cores/x/core.json", '{"settings":{"max_stop_pct":5.3,"stop":1},"description":"Buys only what the '
                                     'morning list has ranked in the first three rows."}')
        put(d + "/etc/core_presets/p.json", '{"set":{"settings":{"secret_knob":1}}}')
        pt = se.load_private_text(d, d + "/prompts")
        self.assertTrue(pt.quoted("Plan: SELL half of the shares, at the first target; then wait"))
        self.assertFalse(pt.quoted("sell half of the shares at the open"))   # 5 words
        self.assertTrue(pt.quoted("it buys only what the morning list has ranked"))
        self.assertEqual(pt.without_keys("stop tightened to 5.3% to meet max_stop_pct"),
                         "stop tightened to 5.3% to meet its limit")
        self.assertEqual(pt.without_keys("Secret_Knob, stop"), "its limit, stop")
        prod_root = world("site_private_export")
        a9 = prod_root + "/cores/ai_trader/2026-12-09/"
        put(a9 + "journal.jsonl",
            '{"type":"fill","id":1,"symbol":"GGG","side":"BUY","qty":1,"price":100000,"t":0,"purpose":"entry","tag":"b1","time":"2026-12-09T10:00:00"}\n'
            '{"type":"fill","id":2,"symbol":"GGG","side":"SELL","qty":1,"price":100000,"t":0,"purpose":"exit","tag":"x","time":"2026-12-09T10:05:00"}\n')
        put(a9 + "decisions.jsonl",
            '{"symbol":"GGG","result":"placed","reason":"size cut to meet run_mode","time":"2026-12-09T09:59:00"}\n')
        text = json.dumps(se.build_site_export(prod_root, NOW).doc)
        self.assertNotIn("run_mode", text)
        self.assertIn("size cut to meet its limit", text)

    def test_shorts_and_overnight_positions(self):
        prod_root = scen.scratch("site_shorts")
        put(prod_root + "/cores/registry.json", '{"production": "public"}')
        for c in ("public", "ai_trader"):
            core_from_repo(prod_root, c)
        put(prod_root + "/etc/ocacore_site.json", SITE_CFG)
        c = prod_root + "/cores/ai_trader/"
        put(c + "2026-12-09/journal.jsonl",
            '{"type":"order","id":1,"symbol":"SSS","side":"SHORT","otype":"LIMIT","qty":100,"limit":100000,"stop":0,"purpose":"entry","tag":"s1","risk_stop":105000,"placed":0,"time":"2026-12-09T09:39:00"}\n'
            '{"type":"fill","id":1,"symbol":"SSS","side":"SHORT","qty":100,"price":100000,"t":0,"purpose":"entry","tag":"s1","time":"2026-12-09T09:40:00"}\n'
            '{"type":"fill","id":2,"symbol":"SSS","side":"COVER","qty":100,"price":90000,"t":0,"purpose":"target","tag":"t1","time":"2026-12-09T10:40:00"}\n'
            '{"type":"fill","id":3,"symbol":"AAA","side":"BUY","qty":100,"price":200000,"t":0,"purpose":"entry","tag":"b1","time":"2026-12-09T10:00:00"}\n'
            '{"type":"carry_out","symbol":"AAA","qty":100,"cost":20000000,"realized":0,"last":210000,"from_day":"2026-12-09","plan":{"stop":190000,"t1":220000,"t2":230000},"time":"2026-12-09T20:00:00"}\n')
        put(c + "2026-12-09/decisions.jsonl",
            '{"symbol":"AAA","result":"placed","reason":"gap and go","time":"2026-12-09T09:59:00"}\n')
        carry = ('{"type":"carry_in","symbol":"AAA","qty":100,"cost":20000000,"realized":0,"last":210000,"from_day":"2026-12-09",'
                 '"plan":{"stop":190000,"t1":220000,"t2":230000},"time":"2026-12-10T04:00:00"}\n')
        put(c + "2026-12-10/journal.jsonl", carry +
            '{"type":"carry_out","symbol":"AAA","qty":100,"cost":20000000,"realized":0,"last":205000,"from_day":"2026-12-10","plan":{"stop":190000,"t1":220000,"t2":230000},"time":"2026-12-10T20:00:00"}\n')

        def ai_of(now):
            ex = se.build_site_export(prod_root, now)
            self.assertTrue(ex.ok, ex.error)
            for n in ex.notes:
                self.assertNotIn("carry records say", n)
            return [x for x in ex.doc["cores"] if x["key"] == "sip_ai"][0]
        a = ai_of(NOW)   # before today's session: the carried position with its levels and its real entry time
        self.assertEqual((a["days"][0]["pnl"], a["days"][0]["realized"]), (200.0, 100.0))
        self.assertEqual((a["days"][1]["pnl"], a["days"][1]["equity"]), (-50.0, 25150.0))
        self.assertEqual(len(a["positions"]), 1)
        self.assertEqual(a["positions"][0]["stop"], 19.0)
        self.assertEqual(a["positions"][0]["targets"], [22.0, 23.0])
        self.assertEqual(a["positions"][0]["opened"], "2026-12-09T10:00:00")
        self.assertEqual(a["score"]["today_pnl"], 0.0)
        self.assertEqual(a["score"]["entries"], 2)
        self.assertEqual(len(a["trades"]), 1)
        t = a["trades"][0]
        self.assertEqual((t["side"], t["entry"], t["exit"], t["pnl"], t["pnl_pct"]), ("short", 10.0, 9.0, 100.0, 10.0))
        put(c + "2026-12-11/journal.jsonl", carry +
            '{"type":"order","id":5,"symbol":"TTT","side":"SHORT","otype":"LIMIT","qty":50,"limit":80000,"stop":0,"purpose":"entry","tag":"s1","risk_stop":84000,"placed":0,"time":"2026-12-11T09:49:00"}\n'
            '{"type":"fill","id":5,"symbol":"TTT","side":"SHORT","qty":50,"price":80000,"t":0,"purpose":"entry","tag":"s1","time":"2026-12-11T09:50:00"}\n'
            '{"type":"order","id":6,"symbol":"TTT","side":"COVER","otype":"STOP","qty":50,"limit":0,"stop":84000,"purpose":"stop","tag":"sl","risk_stop":0,"placed":0,"time":"2026-12-11T09:50:00"}\n'
            '{"type":"order","id":7,"symbol":"TTT","side":"COVER","otype":"LIMIT","qty":50,"limit":70000,"stop":0,"purpose":"target","tag":"t1","risk_stop":0,"placed":0,"time":"2026-12-11T09:50:00"}\n')
        put(c + "2026-12-11/inputs.jsonl",
            '{"type":"minute","m":658,"bars":[["TTT",0,76000,76000,76000,76000,100],["AAA",0,215000,215000,215000,215000,1]],"rows":[]}\n')
        a = ai_of(NOW)   # today: a short opened, the carried long marked at the last bar
        self.assertEqual((a["score"]["equity"], a["score"]["unrealized"], a["score"]["today_pnl"]), (25270.0, 170.0, 120.0))
        self.assertEqual(len(a["positions"]), 2)
        t = a["positions"][1]
        self.assertEqual((t["side"], t["stop"], t["targets"], t["unrealized"]), ("short", 8.4, [7.0], 20.0))
        p = se.build_trader_page(prod_root, NOW, se.TraderPageOptions(core="ai_trader"))
        self.assertTrue(p.ok, p.error)
        self.assertEqual((p.trade_rows[0]["Avg_Sell"], p.trade_rows[0]["Avg_Buy"]), (10.0, 9.0))
        self.assertEqual(p.day_rows[0]["Net"], 100.0)

    def test_a_carried_short_counts_open_then_closed(self):
        # 12/25, $25,000: 12/10 SSS short 100 @10.00 carried out at 10.40 (-40 open, 24,960); 12/11 covered at 10.60:
        # -60 realized, 24,940, today -20
        prod_root = scen.scratch("site_carried_short")
        put(prod_root + "/cores/registry.json", '{"production": "public"}')
        for c in ("public", "ai_trader"):
            core_from_repo(prod_root, c)
        put(prod_root + "/etc/ocacore_site.json", SITE_CFG)
        c = prod_root + "/cores/ai_trader/"
        rec = {"symbol": "SSS", "qty": 100, "cost": 10000000, "realized": 0, "last": 104000, "from_day": "2026-12-10",
               "plan": {"exit": "next_bar"}, "side": "short", "held": 25000000}
        f = {"type": "fill", "id": 1, "symbol": "SSS", "side": "SHORT", "qty": 100, "price": 100000, "t": 0,
             "purpose": "entry", "tag": "s1", "time": "2026-12-10T09:40:00"}
        put(c + "2026-12-10/journal.jsonl", json.dumps(f) + "\n" +
            json.dumps(dict(rec, type="carry_out", time="2026-12-10T20:00:00")) + "\n")

        def ai_now():
            ex = se.build_site_export(prod_root, NOW)
            self.assertTrue(ex.ok, ex.error)
            for n in ex.notes:
                self.assertNotIn("carry records say", n)
                self.assertNotIn("still held", n)
            return [x for x in ex.doc["cores"] if x["key"] == "sip_ai"][0]
        a = ai_now()
        self.assertEqual((a["days"][0]["equity"], a["score"]["equity"]), (24960.0, 24960.0))
        self.assertEqual([(p["side"], p["unrealized"]) for p in a["positions"]], [("short", -40.0)])
        put(c + "2026-12-11/journal.jsonl", json.dumps(dict(rec, type="carry_in", time="2026-12-11T04:00:00")) + "\n" +
            json.dumps(dict(f, side="COVER", price=106000, purpose="flatten", tag="carried", time="2026-12-11T09:30:00")) + "\n")
        a = ai_now()
        self.assertEqual((len(a["positions"]), a["score"]["equity"], a["score"]["today_pnl"]), (0, 24940.0, -20.0))
        self.assertEqual([(t["side"], t["pnl"], t["opened"]) for t in a["trades"]],
                         [("short", -60.0, "2026-12-10T09:40:00")])

    def test_a442_a_deposit_leaves_the_past_days_and_is_no_profit(self):
        prod_root = scen.scratch("site_deposit")
        put(prod_root + "/cores/registry.json", '{"production": "public"}')
        for c in ("public", "ai_trader"):
            core_from_repo(prod_root, c)
        put(prod_root + "/etc/ocacore_site.json", SITE_CFG)

        def trade(day, out):
            a = {"type": "fill", "id": 1, "symbol": "ZZZ", "side": "BUY", "qty": 100, "price": 100000, "t": 0,
                 "purpose": "entry", "tag": "b1", "time": day + "T09:40:00"}
            b = dict(a, id=2, side="SELL", purpose="exit", price=int(out * 10000), time=day + "T10:40:00")
            put(prod_root + "/cores/public/" + day + "/journal.jsonl", json.dumps(a) + "\n" + json.dumps(b) + "\n")
        trade("2026-12-09", 7.5)
        trade("2026-12-10", 11)
        trade("2026-12-11", 1.75)
        put(prod_root + "/cores/public/etc/cash_flows.json", '{"schema": "cash_flows/1", "starting_cash": 25000, "flows": '
            '[{"day": "2026-12-11", "amount": 57500, "note": "a note for the owner"}]}')
        ex = se.build_site_export(prod_root, NOW)
        self.assertTrue(ex.ok, ex.error)
        p = [c for c in ex.doc["cores"] if c["key"] == "sip_rules"][0]
        self.assertEqual([x["equity"] for x in p["days"]], [24750.0, 24850.0])
        self.assertEqual(p["days"][1]["pnl"], 100.0)
        sc = p["score"]
        self.assertEqual((sc["equity"], sc["pnl"], sc["today_pnl"], sc["max_drawdown"]), (81525.0, -975.0, -825.0, 975.0))
        self.assertEqual(sc["return_pct"], -1.6)
        self.assertEqual(p["starting_cash"], 25000.0)
        self.assertEqual(p["deposits"], [{"date": "2026-12-11", "amount": 57500.0}])
        self.assertNotIn("a note for", json.dumps(ex.doc))   # the note stays private
        put(prod_root + "/cores/public/etc/cash_flows.json", "{broken")
        bad = se.build_site_export(prod_root, NOW)
        self.assertTrue(bad.ok)
        self.assertTrue(any("cash_flows.json not used" in n for n in bad.notes), bad.notes)

    def test_kill_switch_badge_and_run_mode(self):
        prod_root = world("site_kill")
        self.assertIn("Kill switch not checked", se.build_trader_page(prod_root, NOW).html)
        self.assertIn("Kill switch clear", se.build_trader_page(prod_root, NOW, se.TraderPageOptions(kill="")).html)
        p = se.build_trader_page(prod_root, NOW, se.TraderPageOptions(kill="test halt"))
        self.assertIn("Kill switch on", p.html)
        self.assertNotIn("test halt", p.html)
        self.assertEqual(p.run_mode, "virtual")
        self.assertIn("Virtual trading: a simulated account; no real money.", p.html)

    def test_hold_exit_reasons_and_core_names(self):
        self.assertEqual(se.hold_core_for("public", "tam"), "tam_public")
        self.assertEqual(se.hold_core_for("", "tam"), "")
        for why, want in (("the model ended the plan: time stop after 20 days", "time exit"), ("stop hit", "stop"),
                          ("target 2 filled", "target 2"), ("target1", "target 1"), ("sold at target", "target"),
                          ("manual sell", "manual"), ("", "exit"), ("x" * 100, "x" * 77 + "...")):
            self.assertEqual(se.hold_exit_reason(why), want)

    def test_hold_rows_fail_closed_without_a_book(self):
        prod_root = world("site_hold_none")
        ex = se.build_site_export(prod_root, NOW)
        self.assertTrue(ex.ok, ex.error)
        self.assertFalse([c for c in ex.doc["cores"] if c["key"] in ("tam_rules", "fam_rules")])
        self.assertTrue(any(n.startswith("tam_rules: core tam_public") for n in ex.notes), ex.notes)

    def test_hold_row_from_a_synthetic_book(self):
        # A208: tam_public (the production core public's TAM book) under public's code name; one closed hold of 100
        # QZAA bought at 10.00 and sold at 12.10 (+210), two evening steps before today
        from osa.hold.book import ClosedHold, HoldBook
        from osa.settings.settings import load_core_file
        from osa.core.types import px
        prod_root = world("site_hold_row")
        core_from_repo(prod_root, "tam_public")
        cfg, errs = load_core_file(prod_root + "/cores/tam_public/core.json")
        self.assertIsNotNone(cfg, errs)
        b = HoldBook(cfg.hold)
        st = b.state()
        st.cash = px(cfg.hold.virtual_cash) + px(210)
        st.closed.append(ClosedHold("tam-QZAA-1", "QZAA", "2026-12-08", "2026-12-10", "target 1 filled",
                                    px(1000), px(210)))
        h = prod_root + "/cores/tam_public/hold/"
        put(h + "book.json", json.dumps(b.to_json()))
        put(h + "journal.jsonl",
            '{"type":"fill","plan_id":"tam-QZAA-1","symbol":"QZAA","side":"BUY","qty":100,"price":10.0,"time":"2026-12-09T09:45:00"}\n'
            '{"type":"equity","day":"2026-12-09","equity":%s,"realized":0,"unrealized":50}\n'
            '{"type":"fill","plan_id":"tam-QZAA-1","symbol":"QZAA","side":"SELL","qty":100,"price":12.1,"time":"2026-12-10T10:00:00"}\n'
            '{"type":"equity","day":"2026-12-10","equity":%s,"realized":210,"unrealized":0}\n'
            % (cfg.hold.virtual_cash + 50, cfg.hold.virtual_cash + 210))
        ex = se.build_site_export(prod_root, NOW)
        self.assertTrue(ex.ok, ex.error)
        rows = [c for c in ex.doc["cores"] if c["key"] == "tam_rules"]
        self.assertEqual(len(rows), 1, ex.notes)
        r = rows[0]
        self.assertEqual((r["model"], r["code_name"], r["kind"]), ("TAM", "phobos", "rules"))
        self.assertEqual(r["started"], "2026-12-09T09:45:00")
        self.assertEqual(len(r["days"]), 2)
        t = r["trades"][0]
        self.assertEqual((t["symbol"], t["qty"], t["entry"], t["exit"], t["pnl"], t["exit_reason"]),
                         ("QZAA", 100, 10.0, 12.1, 210.0, "target 1"))
        self.assertEqual((t["opened"], t["closed"]), ("2026-12-09T09:45:00", "2026-12-10T10:00:00"))
        self.assertEqual((r["score"]["wins"], r["score"]["pnl"], r["score"]["today_pnl"]), (1, 210.0, 0.0))

    def test_company_names_are_stock_data(self):
        # A220: a stock's company name holding a private word is not one of our traders' names; the same word in
        # our own text still is
        prod_root = scen.scratch("site_company")
        put(prod_root + "/news/sec/company_tickers.json", '{"0": {"cik_str": 1, "ticker": "QZAA", "title": "Kestrel Mining Corp"}}')
        co = se.load_company_names(prod_root)
        self.assertEqual(co.of("qzaa"), {"kestrel mining corp"})
        doc = {"cores": [{"label": "x", "trades": [{"symbol": "QZAA", "company": "Kestrel Mining Corp",
                                                     "reason": "Kestrel Mining Corp gapped up"}]}]}
        self.assertEqual(se.forbidden_text(doc, {"kestrel"}, co), [])
        doc["cores"][0]["trades"][0]["reason"] = "kestrel liked Kestrel Mining Corp"
        self.assertEqual(len(se.forbidden_text(doc, {"kestrel"}, co)), 1)
        doc["cores"][0]["label"] = "kestrel"
        self.assertEqual(len(se.forbidden_text(doc, {"kestrel"}, co)), 2)


if __name__ == "__main__":
    unittest.main()
