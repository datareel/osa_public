# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The windows' model code with no display (python/osa/gui/model.py): hand-made scratch data dirs. A refused settings edit
leaves core.json as it was and returns the loader's reason; a valid edit is written atomically and the manager's
CoreHost picks it up on its next cycle; readers skip a torn last line; missing files are "no data", not errors; manual
order requests are checked before anything is written. The launcher's tiles are not part of the twin (they start
programs)."""
import json
import math
import os
import unittest

from osa.calendar import market as cal
from osa.core import json_io
from osa.core.types import dollars
from osa.cores.core_host import CoreHost
from osa.gui import model as g
from osa.report.gate import GateStatus, write_gate
from osa.settings.settings import load_core_config
from osa.trading.session import Session
from tests import scen

DAY = "2026-12-11"


def put(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(text)


def get(path):
    return json_io.read_text(path)


def make_data(name):
    """A data dir with one SIP core "alpha" (the repo's public core file, renamed)."""
    d = scen.scratch("gui_" + name)
    j, _ = json_io.read_json(os.path.join(scen.REPO, "cores", "public", "core.json"))
    j["name"] = "alpha"
    put(g.core_file(d, "alpha"), json.dumps(j, indent=2) + "\n")
    put(os.path.join(d, "cores", "registry.json"), '{"production": "alpha"}\n')
    return d


def at(minute):
    return cal.from_et(cal.parse_date(DAY), minute)


def order(id_, sym, side, otype, qty, limit, stop, purpose, minute):
    return {"type": "order", "id": id_, "symbol": sym, "side": side, "otype": otype, "qty": qty, "limit": limit,
            "stop": stop, "purpose": purpose, "tag": "", "risk_stop": 0, "placed": at(minute),
            "time": cal.et_iso(at(minute))}


def fill(id_, sym, side, qty, price, purpose, minute):
    return {"type": "fill", "id": id_, "symbol": sym, "side": side, "qty": qty, "price": price, "t": at(minute),
            "purpose": purpose, "tag": "", "time": cal.et_iso(at(minute))}


def journal(data, recs, tail=""):
    put(os.path.join(g.day_folder(data, "alpha", DAY), "journal.jsonl"),
        "".join(g.jdump(r) + "\n" for r in recs) + tail)


class GuiModels(unittest.TestCase):
    def test_missing_files_are_no_data(self):
        d = scen.scratch("gui_empty")
        self.assertEqual(g.list_cores(d), [])
        m = g.read_manager(d, at(600))
        self.assertFalse(m.have)
        self.assertIn("no manager status", m.note)
        self.assertEqual(g.read_alerts(d), [])
        self.assertEqual(g.read_manual(d, "nope"), [])
        t = g.read_day_trades(os.path.join(d, "cores", "nope", DAY))
        self.assertTrue(not t.fills and t.note)
        self.assertEqual(g.read_core_journal(d, "nope", DAY), [])
        self.assertEqual(g.read_plan_rows(d, "nope", DAY), [])
        c = g.read_csv_table(os.path.join(d, "none.csv"))
        self.assertTrue(not c.rows and c.note.startswith("no file"))
        self.assertEqual(g.validation_days(os.path.join(d, "none")), [])
        d2 = make_data("cardonly")
        card = g.read_core_card(d2, "alpha", "", g.read_manager(d2, at(600)))
        self.assertEqual(card.note, "no trading day yet")
        self.assertFalse(card.has_day)
        self.assertTrue(card.enabled)
        self.assertEqual(card.model, "sip_rules")
        self.assertIn("no status yet", card.config_status)
        self.assertEqual(len(g.list_cores(d2)), 1)

    def test_card_and_trades_from_the_journal(self):
        d = make_data("card")
        # ABC: bought 100 at 10.00, sold at 10.50 (target); XYZ: bought 50 at 4.00, still held with its stop working
        journal(d, [order(1, "ABC", "BUY", "LIMIT", 100, 100000, 0, "entry", 600),
                    fill(1, "ABC", "BUY", 100, 100000, "entry", 601),
                    order(2, "ABC", "SELL", "LIMIT", 100, 105000, 0, "target", 601),
                    fill(2, "ABC", "SELL", 100, 105000, "target", 620),
                    order(3, "XYZ", "BUY", "LIMIT", 50, 40000, 0, "entry", 630),
                    fill(3, "XYZ", "BUY", 50, 40000, "entry", 631),
                    order(4, "XYZ", "SELL", "STOP", 50, 0, 38000, "stop", 631),
                    {"type": "refused", "symbol": "QQQ", "side": "BUY", "purpose": "entry", "qty": 10,
                     "reason": "over max_shares", "time": cal.et_iso(at(640))}])
        c = g.read_core_card(d, "alpha", "", g.read_manager(d, at(700)))
        self.assertTrue(c.has_day)
        self.assertEqual(c.day, DAY)
        self.assertEqual(c.realized, 50.0)
        self.assertEqual(c.cash, 25000.0 + 50.0 - 200.0)
        self.assertEqual((c.round_trips, c.wins, c.fills, c.refusals), (1, 1, 3, 1))
        self.assertEqual(len(c.positions), 1)
        self.assertEqual(c.positions[0].symbol, "XYZ")
        self.assertEqual(c.positions[0].stop, 3.8)
        self.assertEqual(len(c.working), 1)
        self.assertEqual(c.working[0].purpose, "stop")
        t = g.read_day_trades(g.day_folder(d, "alpha", DAY))
        self.assertEqual(len(t.fills), 3)
        self.assertEqual(len(t.trips), 2)
        self.assertEqual(t.trips[0].pnl, 50.0)
        self.assertEqual(t.trips[0].exit, "target")
        self.assertEqual(t.trips[0].avg_sell, 10.5)
        self.assertTrue(t.trips[1].open)
        # the same realized as the Session's own recovery
        cfg, why = g.load_core(d, "alpha")
        self.assertIsNotNone(cfg, why)
        s = Session(cfg, g.day_folder(d, "alpha", DAY), cal.parse_date(DAY))
        self.assertTrue(s.recover().ok)
        self.assertEqual(dollars(s.day_state().realized), t.realized)

    def test_readers_skip_a_torn_last_line(self):
        d = make_data("torn")
        journal(d, [order(1, "ABC", "BUY", "LIMIT", 100, 100000, 0, "entry", 600),
                    fill(1, "ABC", "BUY", 100, 100000, "entry", 601)],
                '{"type":"fill","id":2,"symbol":"ABC","side":"SE')
        t = g.read_day_trades(g.day_folder(d, "alpha", DAY))
        self.assertEqual(len(t.fills), 1)
        c = g.read_core_card(d, "alpha", DAY, g.read_manager(d, at(700)))
        self.assertEqual(c.note, "")
        self.assertEqual(len(c.positions), 1)
        put(os.path.join(d, "var", "alerts.jsonl"),
            '{"time":"2026-12-11T10:00:00","level":"warn","key":"k","text":"one"}\n{"time":"2026-')
        self.assertEqual(len(g.read_alerts(d)), 1)
        self.assertEqual(len(g.read_core_journal(d, "alpha", DAY)), 2)

    def test_refused_settings_edit_leaves_the_file_unchanged(self):
        d = make_data("refused")
        path = g.core_file(d, "alpha")
        before = get(path)
        j = json.loads(before)
        j["settings"]["max_risk_per_trade"] = -5
        s = g.save_core_text(d, "alpha", json.dumps(j, indent=2), before)
        self.assertFalse(s.ok)
        self.assertTrue(s.errors)
        cfg, loader = load_core_config(j)
        self.assertIsNone(cfg)
        self.assertEqual(s.errors, loader)
        self.assertEqual(get(path), before)
        for k, v in (("run_mode", "live"), ("run_mode", "paper"), ("api_key", "x")):
            x = json.loads(before)
            x[k] = v
            self.assertFalse(g.save_core_text(d, "alpha", json.dumps(x), before).ok, k + " " + v)
        bad = g.save_core_text(d, "alpha", "{ not json", before)
        self.assertFalse(bad.ok)
        self.assertEqual(bad.errors[0], "core.json is not valid JSON")
        other = json.loads(before)
        other["name"] = "beta"
        nm = g.save_core_text(d, "alpha", json.dumps(other), before)
        self.assertFalse(nm.ok)
        self.assertIn("folder name", nm.errors[0])
        self.assertEqual(get(path), before)
        # a form value that is not a number never reaches the loader
        f = g.form_fields(json.loads(before))
        for x in f:
            if x.key == "settings.max_shares":
                x.value = "lots"
        out, errs = g.apply_form(json.loads(before), f)
        self.assertIsNone(out)
        self.assertEqual(len(errs), 1)
        self.assertTrue(errs[0].startswith("settings.max_shares"))

    def test_valid_settings_edit_is_written_atomically_and_picked_up_next_cycle(self):
        d = make_data("valid")
        host = CoreHost(d, False)
        host.begin_cycle(at(600), "test")
        self.assertEqual(host.core("alpha").cfg.trade.max_risk_per_trade, 250.0)
        path = g.core_file(d, "alpha")
        before = get(path)
        f = g.form_fields(json.loads(before))
        found = False
        for x in f:
            self.assertNotEqual(x.key, "name")
            if x.key == "settings.max_risk_per_trade":
                self.assertEqual(x.kind, g.NUMBER)
                x.value = "100"
                found = True
            if x.key == "settings.trail_activate_r":
                x.value = "0.75"
        self.assertTrue(found)
        out, errs = g.apply_form(json.loads(before), f)
        self.assertEqual(errs, [])
        self.assertIsInstance(out["settings"]["max_risk_per_trade"], int)
        s = g.save_core_text(d, "alpha", json.dumps(out, indent=2), before)
        self.assertTrue(s.ok, s.errors)
        cfg, _ = g.load_core(d, "alpha")
        self.assertEqual(cfg.trade.max_risk_per_trade, 100.0)
        self.assertEqual(cfg.trade.trail_activate_r, 0.75)
        for n in os.listdir(os.path.dirname(path)):
            self.assertNotIn(".tmp.", n)
        ch = host.begin_cycle(at(601), "test")
        self.assertEqual(len(ch), 1)
        self.assertEqual(ch[0].action, "updated")
        self.assertEqual(host.core("alpha").cfg.trade.max_risk_per_trade, 100.0)
        stale = g.save_core_text(d, "alpha", before, before)
        self.assertFalse(stale.ok)
        self.assertIn("changed on disk", stale.errors[0])

    def test_config_status_shows_pending_and_refused(self):
        d = make_data("status")
        host = CoreHost(d, True)
        host.begin_cycle(at(600), "test")
        c = g.read_core_card(d, "alpha", "", g.read_manager(d, at(600)))
        self.assertTrue(c.config_status.startswith("ok, applied"), c.config_status)
        self.assertFalse(c.pending or c.config_bad)
        self.assertTrue(g.set_core_enabled(d, "alpha", False).ok)
        c = g.read_core_card(d, "alpha", "", g.read_manager(d, at(600)))
        self.assertTrue(c.pending)
        self.assertFalse(c.enabled)
        host.begin_cycle(at(601), "test")
        c = g.read_core_card(d, "alpha", "", g.read_manager(d, at(601)))
        self.assertFalse(c.pending)
        self.assertFalse(host.core("alpha").cfg.enabled)
        self.assertTrue(g.set_core_enabled(d, "alpha", True).ok)
        put(g.core_file(d, "alpha"), '{"name": "alpha", "bogus": 1}\n')
        c = g.read_core_card(d, "alpha", "", g.read_manager(d, at(602)))
        self.assertTrue(c.config_bad)
        host.begin_cycle(at(602), "test")
        c = g.read_core_card(d, "alpha", "", g.read_manager(d, at(602)))
        self.assertTrue(c.config_bad)
        self.assertTrue(c.config_status.startswith("REFUSED"), c.config_status)

    def test_journal_merges_decisions_and_config_by_time(self):
        d = make_data("journal")
        journal(d, [fill(1, "ABC", "BUY", 100, 100000, "entry", 601)])
        put(os.path.join(g.day_folder(d, "alpha", DAY), "decisions.jsonl"),
            '{"time":"2026-12-11T09:55:00","symbol":"ABC","model":"sip_rules","result":"refused",'
            '"why":"Day_Trade_Score under min_day_trade_score"}\n'
            '{"time":"2026-12-11T10:05:00","type":"memory","symbol":"ABC","note":"lost twice on this setup"}\n')
        put(os.path.join(d, "cores", "alpha", "var", "config_journal.jsonl"),
            '{"type":"config","time":"2026-12-10T09:00:00","action":"started","changes":[]}\n'
            '{"type":"config","time":"2026-12-11T09:50:00","action":"updated","changes":'
            '[{"key":"settings.max_risk_per_trade","old":250,"new":100}]}\n')
        rows = g.read_core_journal(d, "alpha", DAY)
        self.assertEqual(len(rows), 4)
        self.assertEqual(rows[0].source, "config")
        self.assertIn("settings.max_risk_per_trade 250 -> 100", rows[0].text)
        self.assertEqual(rows[1].kind, "refused")
        self.assertEqual(rows[2].source, "journal")
        self.assertTrue(rows[2].text.startswith("BUY 100 at 10.0000"), rows[2].text)
        self.assertEqual(rows[3].source, "memory")

    def test_plan_rows_with_their_outcome(self):
        d = make_data("plan")
        folder = g.day_folder(d, "alpha", DAY)
        rows = [{"time": at(600) + 30, "ticker": "ABC", "buy": 100000, "add": 0, "stop": 95000, "t1": 105000,
                 "t2": 110000, "rr": 2.0, "score": 80.5, "direction": "Bullish", "entry_style": "Breakout"},
                {"time": at(600) + 30, "ticker": "DEF", "buy": 20000, "add": 0, "stop": 19000, "t1": 22000,
                 "t2": 23000, "rr": None, "score": None, "direction": "Bearish", "entry_style": ""}]
        put(os.path.join(folder, "inputs.jsonl"),
            g.jdump({"type": "minute", "m": 600, "bars": [["ABC", at(600), 99000, 101000, 98000, 100500, 1000]],
                     "rows": rows}) + "\n" +
            g.jdump({"type": "minute", "m": 601, "bars": [["ABC", at(601), 100500, 102000, 100000, 101500, 900]],
                     "rows": []}) + "\n")
        put(os.path.join(folder, "decisions.jsonl"),
            '{"time":"2026-12-11T10:01:00","symbol":"DEF","model":"sip_rules","result":"refused",'
            '"why":"direction Bearish (longs only)"}\n')
        journal(d, [fill(1, "ABC", "BUY", 100, 100000, "entry", 601), fill(2, "ABC", "SELL", 100, 105000, "target", 620)])
        p = g.read_plan_rows(d, "alpha", DAY)
        self.assertEqual(len(p), 2)
        self.assertEqual(p[0].ticker, "ABC")
        self.assertEqual(p[0].buy, 10.0)
        self.assertTrue(p[0].entered)
        self.assertEqual(p[0].pnl, 50.0)
        self.assertEqual(p[1].outcome, "refused")
        self.assertTrue(math.isnan(p[1].score))
        self.assertEqual(g.last_price(d, "alpha", DAY, "ABC"), 10.15)
        self.assertEqual(g.last_price(d, "alpha", DAY, "ZZZ"), 0.0)

    def test_osa_report_csv_and_validation_days(self):
        osa = scen.scratch("gui_osa")
        rep = g.sip_reports_dir(osa, "")
        self.assertEqual(rep, osa + "/screeners/sip/reports")
        self.assertEqual(g.sip_reports_dir(osa, "x"), osa + "/cores/x/screeners/sip/reports")
        put(rep + "/sip_daytrade_top10.csv", 'DT_Rank,Ticker,Warnings\n1,ABC,"a, b"\n2,DEF,\n')
        t = g.read_csv_table(rep + "/sip_daytrade_top10.csv")
        self.assertEqual(len(t.rows), 2)
        self.assertEqual(t.get(0, "Warnings"), "a, b")
        self.assertEqual(t.get(1, "Ticker"), "DEF")
        self.assertEqual(t.get(1, "Nope"), "")
        val = g.sip_validation_dir(osa, "")
        for n in ("sip_validation_2026-12-10.csv", "sip_validation_2026-12-11.csv", "sip_validation_2026-12-11_trader.csv"):
            put(os.path.join(val, n), "x\n")
        self.assertEqual(g.validation_days(val), ["2026-12-11", "2026-12-10"])

    def test_a485_control_requests(self):
        d = make_data("controls")

        def build(action, **kw):
            o = g.ManualOrder(core="alpha", action=action, **kw)
            return g.build_manual_request(d, o, at(600), 1)[0]
        self.assertEqual(build("pause")["session"], "all")
        self.assertIsNone(build("pause", session="lunch"))
        self.assertIsNone(build("pause", symbol="ABC"))
        self.assertIsNone(build("block"))
        self.assertEqual(build("block", symbol="ABC")["action"], "block")
        self.assertEqual(build("size", percent=50)["part"], 0.5)
        self.assertIsNone(build("size", percent=150))
        self.assertIsNone(build("levels", symbol="ABC"))
        lv = build("levels", symbol="ABC", stop=9.5)
        self.assertTrue(lv["stop"] == 9.5 and lv["target"] is None)
        self.assertEqual(g.build_manual_request(d, g.ManualOrder(core="alpha", action="levels", symbol="ABC",
                                                                 targets=[11, 12]), at(600), 1)[1],
                         ["one new target: it replaces those not sold yet"])
        self.assertEqual(g.build_manual_request(d, g.ManualOrder(core="alpha", action="nope"), at(600), 1)[1],
                         ["action must be buy, short, sell, flatten, cancel, levels, pause, resume, block, unblock or "
                          "size"])
        self.assertEqual(g.read_controls(d, "alpha", at(600)), [])
        from osa.trading.owner_controls import OwnerControls, write_owner_controls
        c = OwnerControls()
        c.size[""] = 0.5
        c.blocked.add("XYZ")
        write_owner_controls(d + "/cores/alpha", "", c)
        self.assertEqual(g.read_controls(d, "alpha", at(600)), ["blocked: XYZ", "size 50%: every stock"])
        # the rows of a size and a pause request
        for req in (build("size", percent=50), build("pause", session="pre")):
            put(d + "/cores/alpha/manual/requests/%s.json" % req["id"].replace("-0001", "-%s" % req["action"]),
                g.jdump(dict(req, id=req["id"] + req["action"])))
        sizes = sorted(r.size for r in g.read_manual(d, "alpha"))
        self.assertEqual(sizes, ["50%", "pre"])

    def test_manual_requests_are_checked_before_anything_is_written(self):
        d = make_data("manual")

        def build(o):
            j, errs = g.build_manual_request(d, o, at(600), 0xbeef)
            return j, errs
        b = g.ManualOrder(core="alpha", action="buy", symbol="ABC", shares=100, limit=10)
        _, errs = build(b)
        self.assertEqual(errs, ["a buy needs a stop"])
        b.stop = 10.5
        _, errs = build(b)
        self.assertEqual(len(errs), 1)
        self.assertIn("stop must be under the limit", errs[0])
        b.stop, b.dollars = 9.5, 500
        _, errs = build(b)
        self.assertEqual(len(errs), 1)
        self.assertIn("shares or dollars", errs[0])
        b.dollars = 0
        u = g.ManualOrder(**{**b.__dict__, "core": "nope"})
        _, errs = build(u)
        self.assertTrue(errs and errs[0].startswith("unknown core"))
        m = g.ManualOrder(**{**b.__dict__, "limit": 0})
        _, errs = build(m)
        self.assertEqual(len(errs), 1)
        self.assertIn("last price", errs[0])
        m.last, m.target = 10.2, 11
        mj, errs = build(m)
        self.assertEqual(errs, [])
        self.assertIsNone(mj["limit"])
        self.assertEqual(mj["target"], 11.0)
        _, errs = build(g.ManualOrder(**{**b.__dict__, "shares": 0}))
        self.assertTrue(errs)
        _, errs = build(g.ManualOrder(**{**b.__dict__, "symbol": "ab c"}))
        self.assertTrue(errs)
        self.assertFalse(os.path.exists(os.path.join(d, "cores", "alpha", "manual")))
        # A450: outside 04:00-20:00 ET (25 minutes early is still fresh at 04:00) a day core would only refuse it as
        # stale
        for minute in (100, 1199, 1290):
            late, errs = g.build_manual_request(d, b, at(minute), 1)
            self.assertIsNone(late)
            self.assertEqual(len(errs), 1)
            self.assertIn("from 04:00 to 20:00 ET", errs[0])
        for minute in (216, 1198):
            self.assertIsNotNone(g.build_manual_request(d, b, at(minute), 1)[0])
        j, errs = build(b)
        self.assertEqual(errs, [])
        self.assertEqual(j["schema"], "manual_order/1")
        self.assertEqual(j["id"], "20261211T100000-beef")
        self.assertEqual(j["created"], "2026-12-11T10:00:00")
        self.assertEqual(j["shares"], 100)
        self.assertNotIn("dollars", j)
        self.assertEqual(j["stop"], 9.5)
        self.assertIsNone(j["target"])
        ok, path, why = g.write_manual_request(d, j)
        self.assertTrue(ok, why)
        self.assertEqual(path, d + "/cores/alpha/manual/requests/20261211T100000-beef.json")
        back, _ = json_io.read_json(path)
        self.assertEqual(back, j)
        self.assertFalse(g.write_manual_request(d, j)[0])   # never over an existing request
        sj, errs = build(g.ManualOrder(core="alpha", action="sell", symbol="ABC"))
        self.assertEqual(errs, [])
        self.assertNotIn("shares", sj)
        self.assertIsNone(sj["limit"])
        self.assertNotIn("stop", sj)
        fj, errs = build(g.ManualOrder(core="alpha", action="flatten"))
        self.assertEqual(errs, [])
        self.assertEqual(fj["symbol"], "")
        _, errs = build(g.ManualOrder(core="alpha", action="short"))
        self.assertTrue(errs)
        done = dict(j)
        done["id"] = "20261211T095000-0001"
        done["result"] = {"status": "refused", "reason": "over max_risk_per_trade", "at": "2026-12-11T09:51:00"}
        put(d + "/cores/alpha/manual/done/20261211T095000-0001.json", g.jdump(done))
        put(d + "/cores/alpha/manual/requests/x.json.tmp.123", "{")
        rows = g.read_manual(d, "alpha")
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0].status, "pending")
        self.assertEqual(rows[1].status, "refused")
        self.assertEqual(rows[1].reason, "over max_risk_per_trade")
        put(g.core_file(d, "alpha"), '{"name": "alpha", "run_mode": "paper"}\n')
        _, errs = build(b)
        self.assertTrue(errs and "refused" in errs[0], errs)

    def test_manager_view_flags_and_pid(self):
        d = scen.scratch("gui_mgr")
        put(d + "/var/manager_status.json",
            g.jdump({"time": "2026-12-11T10:00:00", "cores": {}, "jobs_error": "",
                     "health": {"flags": ["core alpha: every entry refused", "job x: failed 3 runs in a row"]}}))
        put(d + "/var/manager.pid", "999999999\n")
        m = g.read_manager(d, at(601))
        self.assertTrue(m.have)
        self.assertEqual(m.age_sec, 60)
        self.assertEqual(len(m.flags), 2)
        self.assertFalse(m.running)
        put(d + "/var/manager.pid", "%d\n" % os.getpid())
        self.assertTrue(g.read_manager(d, at(601)).running)

    def test_hold_core_card_from_its_book(self):
        d = scen.scratch("gui_hold")
        j, _ = json_io.read_json(os.path.join(scen.REPO, "cores", "tam_public", "core.json"))
        j["name"] = "tamx"
        put(d + "/cores/tamx/core.json", json.dumps(j, indent=2))
        empty = g.read_core_card(d, "tamx", "", g.read_manager(d, at(600)))
        self.assertTrue(empty.hold and not empty.has_day)
        self.assertEqual(empty.note, "no hold book yet")
        put(d + "/cores/tamx/hold/status.json",
            '{"cash":24000.0,"equity":25100.0,"realized":12.5,"unrealized":100.0,"last_open":"2026-12-11",'
            '"last_close":"2026-12-10"}')
        put(d + "/cores/tamx/hold/book.json",
            '{"positions":{"p1":{"plan":{"product":"ABC"},"open":true,"shares":100,"cost":10000000,"stop":95000}},'
            '"orders":[{"id":7,"symbol":"ABC","side":"SELL","type":"LIMIT","qty":50,"limit":110000,"stop":0,'
            '"purpose":"target","tag":"t1"}],"closed":[{"plan_id":"p0","symbol":"DEF","realized":125000}]}')
        put(d + "/cores/tamx/hold/journal.jsonl",
            '{"type":"fill","id":1,"plan_id":"p1","symbol":"ABC","side":"BUY","qty":100,"price":10.0,"leg":"e",'
            '"time":"2026-12-10T16:40:00"}\n')
        c = g.read_core_card(d, "tamx", "", g.read_manager(d, at(600)))
        self.assertTrue(c.hold and c.has_day)
        self.assertEqual(c.day, "2026-12-10")
        self.assertEqual(c.equity, 25100.0)
        self.assertEqual(len(c.positions), 1)
        self.assertEqual(c.positions[0].symbol, "ABC")
        self.assertEqual(c.positions[0].avg, 10.0)
        self.assertEqual(c.positions[0].stop, 9.5)
        self.assertEqual(len(c.working), 1)
        self.assertEqual(c.working[0].limit, 11.0)
        self.assertEqual((c.round_trips, c.wins, c.fills), (1, 1, 1))
        t = g.read_day_trades(d + "/cores/tamx/hold", True)
        self.assertEqual(len(t.fills), 1)
        self.assertEqual(t.fills[0].price, 10.0)
        self.assertEqual(t.fills[0].purpose, "e")
        self.assertEqual(len(g.read_core_journal(d, "tamx", "hold")), 1)

    def test_number_formats(self):
        self.assertEqual(g.money(1234.5), "1,234.50")
        self.assertEqual(g.money(-12.3), "-12.30")
        self.assertEqual(g.money(-0.001), "0.00")
        self.assertEqual(g.num(float("nan"), 2), "-")

    def test_cockpit_readiness_line(self):
        d = make_data("ready")
        now = cal.from_et(cal.Date(2026, 12, 11), 9 * 60 + 5)
        none = g.read_ready(d, now)
        self.assertFalse(none.have)
        self.assertIn("no run yet", none.line)
        run = {"schema": "ready/1", "day": "2026-12-11", "run": "0900", "ts": now - 300, "verdict": "FAIL",
               "blocks_prod": True, "counts": {"pass": 20, "warn": 2, "fail": 1, "skip": 9},
               "checks": [{"name": "bars cache", "status": "FAIL", "blocks": True}]}
        put(d + "/var/ready/2026-12-11_0900.json", g.jdump(run))
        put(d + "/var/ready/latest.json", g.jdump(run))
        v = g.read_ready(d, now)
        self.assertTrue(v.have and v.blocks_prod)
        self.assertEqual(v.verdict, "FAIL")
        # the engine's line (test_gui_models.cpp): the run's own block says no more; "PROD new entries held since"
        # is only for a block of an earlier run of the day
        self.assertIn("Readiness: 2026-12-11 09:00 FAIL (20 pass, 2 warn, 1 fail, 9 skip): bars cache", v.line)

    def test_core_card_scorecard(self):
        d = make_data("score")

        def summary(day, realized):
            put(os.path.join(g.day_folder(d, "alpha", day), "summary.json"),
                g.jdump({"realized": realized, "round_trips": 1, "wins": 1 if realized > 0 else 0,
                         "losses": 1 if realized < 0 else 0}))
        summary("2026-12-07", 20)
        summary("2026-12-08", -10)
        summary("2026-12-09", -5)
        summary("2026-12-10", -5)
        journal(d, [fill(0, "ABC", "BUY", 100, 100000, "entry", 600), fill(0, "ABC", "SELL", 100, 98000, "stop", 610)])
        gs = GateStatus()
        gs.core, gs.day, gs.status = "alpha", "2026-12-10", "fail"
        gs.reasons = ["2 red weeks in a row (review this core)"]
        gs.red_weeks_in_row = 2
        self.assertTrue(write_gate(d, gs)[0])
        v = g.read_core_card(d, "alpha", "", g.read_manager(d, at(700))).score
        self.assertTrue(v.have and v.production)
        self.assertEqual(v.day_net, -20.0)
        self.assertEqual(v.day_color, "red")
        self.assertFalse(v.day_finished)
        self.assertEqual((v.traded, v.green), (5, 1))
        self.assertEqual(v.win_pct, 20.0)
        self.assertEqual(v.week, "2026-12-07")
        self.assertEqual(v.week_net, -20.0)
        self.assertEqual(v.week_color, "red")
        self.assertFalse(v.week_complete)
        self.assertEqual((v.red_streak, v.longest_red_streak), (4, 4))
        self.assertEqual(v.gate_status, "fail")
        self.assertEqual(v.lines(), ["day -20.00 red (so far); win 20% 1/5; 10d 20%",
                                     "week of 2026-12-07: -20.00 red (open)",
                                     "red streak 4 days (max 4), 0 weeks",
                                     "PROD gate: FAIL (2026-12-10): 2 red weeks in a row (review this core)"])
        none = g.read_core_score(d, "nobody", "2026-12-11")
        self.assertFalse(none.have)
        self.assertEqual(none.lines()[0], "score: no day to score yet")
        self.assertEqual(none.lines()[-1], "gate: not scored yet")


if __name__ == "__main__":
    unittest.main()
