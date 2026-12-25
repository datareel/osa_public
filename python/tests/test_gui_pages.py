# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The cockpit's Hold, Confidence, Report, System and Memory pages and the news window, their model code with no
display (python/osa/gui/pages.py), and the manual trade tickets (python/osa/gui/model.py) on hand-made scratch data dirs: missing
files are notes, not errors; each page reads its file through the module that owns it; the news tail reads only what
was appended, waits for a torn last line and marks the hot list's items. The Picks page writes exactly what `lists picks` writes."""
import json
import os
import unittest

from osa.audit.chain import ChainOptions, JsonlChainSink
from osa.audit.events import OWNER_MANUAL, AuditEvent
from osa.calendar import market as cal
from osa.core import json_io
from osa.cores.ai_memory import FilesAiMemory, MemoryCaps, ai_memory_folder
from osa.gui import model as g
from osa.gui import pages as pg
from osa.hold.plans import HoldAdd, HoldPlan, HoldTarget, hold_plan_json
from tests import scen

DAY = "2026-12-11"


def put(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(text)


def append(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "a") as f:
        f.write(text)


def at(minute):
    return cal.from_et(cal.parse_date(DAY), minute)


def core_from(d, repo_core, name):
    j, _ = json_io.read_json(os.path.join(scen.REPO, "cores", repo_core, "core.json"))
    j["name"] = name
    put(os.path.join(d, "cores", name, "core.json"), json.dumps(j, indent=2) + "\n")
    return j


def news_item():
    try:
        from osa.data.news import item
        return item
    except ImportError:
        return None


def item_line(title, t, sym, api):
    it = news_item()
    i = it.make_item(api, title, it.When.at(t), [sym], "https://example.com/" + sym, "a summary", "Wire", "news", None, t)
    return it.to_line(i) + "\n" if i is not None else ""


class GuiPages(unittest.TestCase):
    def test_every_page_on_an_empty_data_dir_is_a_note(self):
        d = scen.scratch("pages_empty")
        osa = d + "/osa"
        now = at(600)
        self.assertEqual(pg.hold_cores(d), [])
        h = pg.read_hold(d, osa, "nothing")
        self.assertFalse(h.have)
        self.assertEqual(len(h.positions.rows), 1)
        p = pg.read_picks(d, now)
        self.assertEqual(len(p.rows), 1)
        self.assertTrue(p.note.startswith("0 active"))
        self.assertEqual(pg.report_days(d), [])
        r = pg.read_report(d, "")
        self.assertFalse(r.have)
        self.assertTrue(r.head.startswith("no daily report"))
        self.assertTrue(pg.read_readiness(d, now).rows[0][2].startswith("no readiness run"))
        self.assertTrue(pg.read_services(d).rows)
        self.assertEqual(pg.read_alert_table(d).rows[0][3], "no alerts")
        self.assertEqual(pg.audit_day_list(d), [])
        self.assertTrue(pg.audit_verify(d).startswith("no audit files"))
        self.assertEqual(pg.memory_cores(d), [])
        self.assertTrue(pg.read_memory_versions(d, "x").note.startswith("no AI memory"))
        t = pg.NewsTail()
        t.open(d, osa, DAY)
        self.assertFalse(t.refresh())
        self.assertEqual((t.items(), t.source()), ([], ""))
        self.assertEqual(pg.news_days(d, osa), [])
        self.assertIn("no check yet", pg.read_news_sources(d, now).note)
        files = sum(len(fs) for _, _, fs in os.walk(d))
        self.assertEqual(files, 0)   # nothing was written by any reader

    def test_hold_page_book_plans_and_daily_fallback(self):
        d = scen.scratch("pages_hold")
        osa = d + "/osa"
        core_from(d, "tam_public", "tamx")
        core_from(d, "public", "alpha")
        self.assertEqual(pg.hold_cores(d), ["tamx"])
        pl = HoldPlan(id="tam-ABC-1", model="tam", symbol="ABC", issued=at(500), entry_by=at(500) + 5 * 86400,
                      max_hold=at(500) + 20 * 86400, entry_high=100000, stop=95000,
                      targets=[HoldTarget(110000, 0.5), HoldTarget(120000, 1.0)],
                      adds=[HoldAdd(97000, 0.25), HoldAdd(96000, 0.25)], status="OPEN", score=77)
        p2 = HoldPlan(**{**pl.__dict__, "id": "tam-DEF-1", "symbol": "DEF"})
        pb = {"active": {"ABC": hold_plan_json(pl), "DEF": hold_plan_json(p2)}, "closed": [], "cooldown": {}}
        put(osa + "/screeners/tam/reports/tam_plans.json", json_io.dump1(pb))
        put(d + "/cores/tamx/hold/status.json",
            '{"cash":24000.0,"equity":25100.0,"realized":12.5,"unrealized":100.0,"last_open":"2026-12-11",'
            '"last_close":"2026-12-10","daily_fallback_day":"2026-12-10","daily_fallback_count":1,'
            '"daily_fallback":["ABC"]}')
        pos = {"plan": hold_plan_json(pl), "open": True, "shares": 100, "cost": 10000000, "stop": 95000,
               "adopted": "2026-12-09", "filled": ["e", "t1"], "exiting": ""}
        book = {"positions": {"tam-ABC-1": pos},
                "orders": [{"id": 7, "plan_id": "tam-ABC-1", "symbol": "ABC", "side": "SELL", "type": "LIMIT",
                            "qty": 50, "limit": 120000, "stop": 0, "purpose": "target"}],
                "closed": [{"plan_id": "tam-XYZ-0", "symbol": "XYZ", "adopted": "2026-12-01", "closed": "2026-12-05",
                            "reason": "target", "invested": 50000000, "realized": 2500000}]}
        put(d + "/cores/tamx/hold/book.json", json_io.dump1(book))
        h = pg.read_hold(d, osa, "tamx")
        self.assertTrue(h.have)
        self.assertIn("equity 25,100.00", h.head)
        self.assertEqual(h.fallback, "daily fallback 2026-12-10: ABC (no 5-minute bars: the daily rule)")
        self.assertEqual(len(h.positions.rows), 1)
        row = h.positions.rows[0]
        self.assertEqual((row[1], row[4], row[5], row[6], row[7], row[10]),
                         ("ABC", "10.0000", "9.50", "11.00 12.00", "e t1", "9.70 9.60"))
        self.assertEqual(h.positions.cols[-1][0], "<Average down")
        self.assertEqual(h.orders.rows[0][5], "12.00")
        self.assertEqual(h.closed.rows[0][6], "250.00")
        self.assertEqual(len(h.plans.rows), 2, h.plans.note)
        self.assertFalse(h.plans.warn)
        self.assertEqual(sum(r[8] == "in book" for r in h.plans.rows), 1)
        for r in h.plans.rows:
            self.assertEqual(r[9], "9.70 9.60")
        os.remove(osa + "/screeners/tam/reports/tam_plans.json")
        h2 = pg.read_hold(d, osa, "tamx")
        self.assertTrue(h2.plans.warn)
        self.assertTrue(h2.plans.note.startswith("no plan book"))
        self.assertEqual(len(h2.positions.rows), 1)

    def test_picks_page_writes_what_the_picks_command_writes(self):
        from osa.data.lists import picks as lp
        d = scen.scratch("pages_picks")
        now = at(600)
        a = pg.PickAsk(ticker="qzc1", reason="gui test", user="tester")
        ok, msg = pg.picks_add(d, a, now)
        self.assertTrue(ok, msg)
        self.assertTrue(msg.startswith("added QZC1 (manual:tester"))
        t = pg.read_picks(d, now)
        self.assertEqual(len(t.rows), 1)
        self.assertEqual(t.rows[0][0], "QZC1")
        self.assertEqual(t.rows[0][2], "manual:tester")
        self.assertEqual(t.rows[0][3], "5")
        self.assertEqual(t.rows[0][4], "1.0")
        self.assertIn('"ticker": "QZC1"', t.details[0])
        # the same files the command's module reads: requests.jsonl and active.json under staging/osa_data/picks
        folder = d + "/staging/osa_data/picks"
        self.assertTrue(os.path.exists(folder + "/requests.jsonl") and os.path.exists(folder + "/active.json"))
        self.assertEqual(len(lp.read_requests(folder)), 1)
        # a bad ticker writes nothing
        ok, msg = pg.picks_add(d, pg.PickAsk(ticker="not a ticker!"), now)
        self.assertFalse(ok)
        self.assertTrue(msg.startswith("not written"))
        self.assertEqual(len(lp.read_requests(folder)), 1)
        ok, msg = pg.picks_remove(d, a, now + 60)
        self.assertTrue(ok, msg)
        t2 = pg.read_picks(d, now + 60)
        self.assertTrue(len(t2.rows) == 1 and t2.rows[0][2] == "no active picks")
        self.assertIn("kept out of the feeds: QZC1", t2.note)

    def test_report_page_reads_the_daily_report(self):
        d = scen.scratch("pages_report")
        rep = {"schema": "osa_report/1", "day": DAY, "production": "alpha",
               "all": {"line": "all cores: green"}, "regime": {"current": "bull"}, "alerts": [],
               "cores": {"alpha": {"line": "alpha: green", "gate": {"status": "pass"},
                                   "regime": {"declared": "bull", "match": True}, "alerts": []},
                         "beta": {"line": "beta: green", "gate": {"status": "fail"},
                                  "regime": {"declared": "bear", "current": "bull", "match": False}, "alerts": ["x"]}}}
        put(d + "/reports/report_" + DAY + ".json", json_io.dump1(rep))
        put(d + "/reports/report_" + DAY + ".txt", "the report text\n")
        put(d + "/reports/report_2026-12-10.json", "{}")
        days = pg.report_days(d)
        self.assertEqual(len(days), 2)
        self.assertEqual(days[0], DAY)
        r = pg.read_report(d, DAY)
        self.assertTrue(r.have)
        self.assertIn("production alpha", r.head)
        self.assertIn("regime bull", r.head)
        self.assertEqual(len(r.cores.rows), 3)
        self.assertEqual(r.cores.rows[0][0], "(all cores)")
        self.assertEqual(r.cores.details[0], "the report text\n")
        self.assertEqual(r.cores.rows[2][2:5], ["fail", "bear (not bull)", "1"])

    def test_system_page_readiness_alerts_and_audit_verify(self):
        d = scen.scratch("pages_system")
        now = at(600)
        run = {"schema": "ready/1", "day": DAY, "run": "0900", "verdict": "FAIL", "blocks_prod": True,
               "checks": [{"check": 1, "id": "manager", "name": "manager", "status": "PASS", "reason": "running",
                           "scope": "system", "blocks": False},
                          {"check": 11, "id": "keys", "name": "keys", "status": "FAIL", "reason": "missing x",
                           "scope": "system", "blocks": True}]}
        put(d + "/var/ready/latest.json", json_io.dump1(run))
        rd = pg.read_readiness(d, now)
        self.assertEqual(len(rd.rows), 2)
        self.assertEqual(rd.rows[1][1], "FAIL")
        self.assertEqual(rd.rows[1][4], "yes")
        self.assertTrue(rd.warn)
        append(d + "/var/alerts.jsonl", '{"time":"2026-12-11T09:00:00","level":"warn","key":"a","text":"first"}\n')
        append(d + "/var/alerts.jsonl",
               '{"time":"2026-12-11T09:05:00","level":"error","key":"b","text":"second"}\n{"time":')
        al = pg.read_alert_table(d)
        self.assertEqual(len(al.rows), 2)
        self.assertEqual(al.rows[0][3], "second")
        sink = JsonlChainSink(ChainOptions(dir=d + "/audit", clock=lambda: now))
        for i in range(3):
            sink.emit(AuditEvent(type="halt", epoch=now + i, actor=OWNER_MANUAL, payload={"reason": "test %d" % i}))
        self.assertEqual(pg.audit_day_list(d), [DAY])
        au = pg.read_audit(d, DAY)
        self.assertEqual(len(au.rows), 3)
        self.assertEqual(au.rows[0][0], "3")   # newest first
        self.assertTrue(pg.audit_verify(d).startswith("OK"), pg.audit_verify(d))
        p = d + "/audit/" + DAY + ".jsonl"
        text = json_io.read_text(p)
        k = text.find("test 1")
        self.assertGreaterEqual(k, 0)
        put(p, text[:k + 5] + "9" + text[k + 6:])
        self.assertTrue(pg.audit_verify(d).startswith("BROKEN"))

    def test_memory_page_lists_versions_read_only(self):
        d = scen.scratch("pages_memory")
        core_from(d, "ai_trader", "aix")
        folder = ai_memory_folder(d, "aix")
        m = FilesAiMemory(folder, "aix", MemoryCaps())
        self.assertTrue(m.write_notes_version(DAY, "first lesson\n", "", "review", at(1000))[0])
        self.assertTrue(m.write_notes_version(DAY, "second lesson\n", "", "review", at(1010))[0])
        del m
        self.assertEqual(pg.memory_cores(d), ["aix"])

        def listing():
            out = []
            for root, _, fs in os.walk(folder):
                for f in sorted(fs):
                    p = os.path.join(root, f)
                    out.append("%s:%d" % (p, os.path.getsize(p)))
            return sorted(out)
        before = listing()
        t = pg.read_memory_versions(d, "aix")
        self.assertEqual(len(t.rows), 2)
        self.assertEqual(t.rows[0][1], "*")
        self.assertEqual(t.details, ["second lesson\n", "first lesson\n"])
        self.assertIn("osa ai memory rollback aix VERSION", t.note)
        self.assertEqual(listing(), before)   # read only

    @unittest.skipIf(news_item() is None, "the news item module is not here")
    def test_news_window_tail_filters_and_hot_list(self):
        d = scen.scratch("pages_news")
        osa = d + "/osa"
        osa_store = osa + "/db/news/store/" + DAY + "/news.jsonl"
        put(osa_store, item_line("ABC wins a large contract", at(8 * 60), "ABC", "finviz") +
            item_line("DEF prices an offering", at(11 * 60), "DEF", "alpaca"))
        t = pg.NewsTail()
        t.open(d, osa, DAY)
        self.assertTrue(t.source().startswith("old_osa"))
        self.assertTrue(t.refresh())
        self.assertEqual(len(t.items()), 2)
        self.assertFalse(t.refresh())
        third = item_line("GHI halted", at(17 * 60), "GHI", "nasdaq_halts")
        append(osa_store, third[:20])
        self.assertFalse(t.refresh())
        append(osa_store, third[20:])
        self.assertTrue(t.refresh())
        self.assertEqual(len(t.items()), 3)
        self.assertEqual(t.bad_lines(), 0)
        hot = {"items": [{"id": t.items()[0].id, "symbol": "ABC", "rating": "up_lot",
                          "check": {"verdict": "pass", "rating_after": "up_lot"}}]}
        put(osa + "/news/hot/hot_list.json", g.jdump(hot))
        self.assertTrue(t.refresh_hot(osa))
        self.assertFalse(t.refresh_hot(osa))
        self.assertTrue(t.items()[0].hot)
        self.assertEqual(t.items()[0].hot_verdict, "pass")
        self.assertIn("HOT: check pass", pg.news_detail(t.items()[0]))
        al = pg.filter_news(t.items(), pg.NewsFilter())
        self.assertEqual(len(al), 3)
        self.assertEqual(al[0].symbols[0], "GHI")
        self.assertEqual(len(pg.filter_news(t.items(), pg.NewsFilter(hot_only=True))), 1)
        self.assertEqual(len(pg.filter_news(t.items(), pg.NewsFilter(ticker="DEF"))), 1)
        pre = pg.filter_news(t.items(), pg.NewsFilter(session="pre"))
        self.assertEqual(len(pre), 1)
        self.assertEqual(pre[0].symbols[0], "ABC")
        self.assertEqual(len(pg.filter_news(t.items(), pg.NewsFilter(session="after"))), 1)
        self.assertEqual(len(pg.filter_news(t.items(), pg.NewsFilter(api="alpaca"))), 1)
        self.assertEqual(pg.news_session(at(3 * 60)), "overnight")
        put(d + "/news/items/" + DAY + ".jsonl", item_line("JKL news", at(12 * 60), "JKL", "finviz"))
        t.open(d, osa, DAY)
        self.assertEqual(t.source(), "osa_prod news store")
        self.assertTrue(t.refresh())
        self.assertEqual(len(t.items()), 1)
        self.assertEqual(pg.news_days(d, osa), [DAY])
        put(d + "/news/status/finviz.json", '{"source":"finviz","last_success":%d,"failures_in_row":0,'
            '"items_today":5,"new_today":2,"last_error":""}' % at(600))
        put(d + "/news/status.json", '{"time":%d,"time_et":"2026-12-11T10:00:00","stale":false,'
            '"sources":{"finviz":{"stale":false,"failing":false}}}' % at(600))
        s = pg.read_news_sources(d, at(602))
        self.assertEqual(len(s.rows), 1)
        self.assertEqual(s.rows[0][1], "ok")
        self.assertEqual(s.rows[0][6], "5 / 2")
        self.assertFalse(s.warn)
        self.assertTrue(pg.read_news_sources(d, at(640)).warn)   # checked 40 minutes ago

    def test_a481_manual_short_ticket(self):
        # A481: a short ticket: its stop over the price and its target under it, on a core that may sell short
        d = scen.scratch("pages_short_ticket")
        core_from(d, "short_bias", "shorts")
        core_from(d, "public", "longs")
        core_from(d, "tam_public", "holds")
        o = g.ManualOrder(core="shorts", action="short", symbol="QZS", shares=100, limit=10, stop=10.5, target=9)
        j, errs = g.build_manual_request(d, o, at(600), 1)
        self.assertEqual(errs, [])
        self.assertEqual((j["action"], j["stop"], j["target"], j["shares"], j["limit"]),
                         ("short", 10.5, 9.0, 100, 10.0))
        o.stop, o.target = 9.5, 11
        j, errs = g.build_manual_request(d, o, at(600), 1)
        self.assertIsNone(j)
        self.assertEqual(errs, ["the stop must be over the limit", "the target must be under the limit"])
        o.stop, o.target = 10.5, 0
        for core in ("longs", "holds"):
            o.core = core
            j, errs = g.build_manual_request(d, o, at(600), 1)
            self.assertIsNone(j)
            self.assertEqual(len(errs), 1)
            self.assertIn("nothing short", errs[0])

    def test_manual_ticket_of_a_hold_core(self):
        d = scen.scratch("pages_hold_manual")
        core_from(d, "tam_public", "tamx")
        o = g.ManualOrder(core="tamx", action="buy", symbol="ABC", shares=10, limit=10, stop=9)
        j, errs = g.build_manual_request(d, o, at(600), 1)
        self.assertIsNone(j)   # hold.manual_buys is false (the default)
        self.assertEqual(len(errs), 1)
        self.assertTrue(errs[0].startswith("this core takes no manual buys"), errs)
        self.assertFalse(g.read_core_card(d, "tamx", "", g.ManagerView()).manual_buys)
        o.action, o.stop, o.limit = "sell", 0, 0
        j, errs = g.build_manual_request(d, o, at(600), 1)
        self.assertIsNone(j)
        self.assertEqual(len(errs), 1)
        self.assertIn("whole position", errs[0])
        o.shares = 0
        j, errs = g.build_manual_request(d, o, at(600), 1)
        self.assertEqual(j["action"], "sell")
        o.action = "cancel"
        self.assertIsNotNone(g.build_manual_request(d, o, at(600), 1)[0])
        o.action, o.symbol = "flatten", ""
        self.assertIsNotNone(g.build_manual_request(d, o, at(600), 1)[0])

    def test_manual_buy_ticket_of_a_hold_core(self):
        d = scen.scratch("pages_hold_buy")
        cj = core_from(d, "tam_public", "tamd")
        cj["hold"]["manual_buys"] = True
        put(d + "/cores/tamd/core.json", json.dumps(cj, indent=2) + "\n")
        self.assertEqual(g.hold_buy_refusal(d, "tamd"), "")
        self.assertTrue(g.core_manual_buys(d, "tamd"))
        o = g.ManualOrder(core="tamd", action="buy", symbol="ABC", shares=20, limit=10, targets=[13, 12], days=3)
        j, errs = g.build_manual_request(d, o, at(600), 7)
        self.assertEqual(errs, [])   # no stop: allowed
        self.assertEqual(j["schema"], "manual_order/1")
        self.assertEqual((j["shares"], j["limit"], j["stop"], j["targets"], j["days"]), (20, 10.0, None, [12.0, 13.0], 3))
        self.assertNotIn("target", j)
        o.targets, o.target, o.days, o.stop = [], 11, 0, 9
        j, errs = g.build_manual_request(d, o, at(600), 7)
        self.assertEqual((j["targets"], j["days"], j["stop"]), ([11.0], 5, 9.0))
        o.stop, o.target, o.days = 10.5, 9.5, 61
        j, errs = g.build_manual_request(d, o, at(600), 7)
        self.assertIsNone(j)
        self.assertEqual(errs, ["the stop must be under the limit", "targets must be over the limit",
                                "days: must be a whole number from 1 to 60"])
        m = g.ManualOrder(core="tamd", action="buy", symbol="ABC", dollars=500)
        _, errs = g.build_manual_request(d, m, at(600), 7)
        self.assertIn("a hold core's manual buy is sized in shares", errs)
        self.assertIn("a hold core's manual buy needs a limit (a DAY limit order each day)", errs)
        s = g.ManualOrder(core="tamd", action="sell", symbol="ABC", shares=5)
        self.assertIsNone(g.build_manual_request(d, s, at(600), 7)[0])
        s.shares = 0
        self.assertIsNotNone(g.build_manual_request(d, s, at(600), 7)[0])
        cj["run_mode"] = "paper"
        put(d + "/cores/tamd/core.json", json.dumps(cj, indent=2) + "\n")
        self.assertNotEqual(g.hold_buy_refusal(d, "tamd"), "")
        self.assertEqual(g.parse_prices(" 12.5 14,16 "), [12.5, 14, 16])
        self.assertIsNone(g.parse_prices("12 x"))
        cj["run_mode"] = "virtual"
        put(d + "/cores/tamd/core.json", json.dumps(cj, indent=2) + "\n")
        book = {"positions": {"manual-tam-XYZ-20261214100000": {"open": True, "shares": 10, "cost": 100000,
                                                                 "plan": {"product": "XYZ", "manual": True}}},
                "orders": [], "closed": [],
                "tickets": {"manual-tam-ABC-20261215100000": {
                    "id": "manual-tam-ABC-20261215100000", "product": "ABC", "manual": True, "shares": 20,
                    "entry_high": 10.0, "entry_low": 10.0, "stop": 0.0,
                    "targets": [{"price": 12.0, "part": 0.5}, {"price": 13.0, "part": 1.0}],
                    "entry_by": "2026-12-18T16:00:00-05:00"}}}
        put(d + "/cores/tamd/hold/book.json", json_io.dump1(book))
        c = g.read_core_card(d, "tamd", "", g.ManagerView())
        self.assertTrue(c.manual_buys)
        self.assertEqual(len(c.positions), 1)
        self.assertTrue(c.positions[0].manual)
        self.assertEqual(len(c.tickets), 1)
        tk = c.tickets[0]
        self.assertEqual((tk.symbol, tk.shares, tk.limit, tk.targets), ("ABC", 20, 10.0, [12.0, 13.0]))
        put(d + "/cores/tamd/manual/done/20261215T100000-0007.json",
            g.jdump({"id": "20261215T100000-0007", "action": "buy", "symbol": "ABC", "shares": 20, "limit": 10.0,
                     "targets": [12.0], "days": 5,
                     "result": {"status": "refused",
                                "reason": "ABC already has an open manual ticket (cancel it first)"}}))
        rows = g.read_manual(d, "tamd")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].status, "refused")
        self.assertIn("already has an open manual ticket", rows[0].reason)
        self.assertEqual(rows[0].target, "12.0, 5 days")

    def test_manual_ticket_sells_a_core_position(self):
        d = scen.scratch("pages_manual_sell")
        core_from(d, "public", "alpha")
        core_from(d, "tam_public", "tamx")
        o = g.ManualOrder(core="alpha", action="sell", symbol="ABC")
        j, errs = g.build_manual_request(d, o, at(600), 1)   # all
        self.assertNotIn("shares", j)
        ok, path, _ = g.write_manual_request(d, j)
        self.assertTrue(ok)
        self.assertTrue(os.path.exists(d + "/cores/alpha/manual/requests/" + j["id"] + ".json"))
        o.shares = 40
        j, errs = g.build_manual_request(d, o, at(601), 2)
        self.assertEqual(j["shares"], 40)
        o.limit = 10.25
        j, errs = g.build_manual_request(d, o, at(602), 3)
        self.assertEqual(j["limit"], 10.25)
        o.core, o.shares, o.limit = "tamx", 0, 0
        j, errs = g.build_manual_request(d, o, at(603), 4)
        self.assertTrue(g.write_manual_request(d, j)[0])
        self.assertEqual(len(g.read_manual(d, "tamx")), 1)
        self.assertEqual(errs, [])

    def test_sip_window_hides_scale_in_columns_and_text(self):
        for c in ("Entry_Style", "Add_Price", "add_zone_low", "Scale_Plan"):
            self.assertTrue(g.hidden_plan_column(c), c)
        for c in ("Buy_Start", "Stop_Exit", "Sell_Target_1", "Entry_State", "Ticker"):
            self.assertFalse(g.hidden_plan_column(c), c)
        self.assertEqual(g.shown_plan_value("Add_Price", "9.80"), "")
        self.assertEqual(g.shown_plan_value("Entry_State", "In add zone"), "")
        self.assertEqual(g.shown_plan_value("Entry_State", "Scale in on dip"), "")
        self.assertEqual(g.shown_plan_value("Entry_State", "Entry still ok"), "Entry still ok")
        self.assertEqual(g.shown_plan_value("Buy_Start", "10.00"), "10.00")

    def test_sip_confidence_page(self):
        d = scen.scratch("pages_confidence")
        none = pg.read_confidence(d)
        self.assertFalse(none.have)
        self.assertTrue(none.head.startswith("no confidence file yet"))
        val = d + "/staging/osa_data/screeners/sip/validation"
        self.assertEqual(pg.confidence_path(d), val + "/sip_confidence.json")
        self.assertTrue(none.sessions.note.startswith("no session scores file yet"))
        m = {"schema": "sip_confidence/2",
             "overall": {"taken": 120, "win_rate": 0.55, "avg_r": 0.31},
             "confidence": {"score": 62.5, "label": "Moderate", "sample": 120, "provisional": False,
                            "basis": "120 validated trades"},
             "calibration": [{"band": "55-70", "taken": 40, "win_rate": 0.6, "avg_r": 0.4, "min_sample": False}],
             "buckets": [{"bucket": "Breakout|55-70", "kind": "setup_band", "confidence": 70.0, "taken": 25,
                          "win_rate": 0.64, "avg_r": 0.5, "min_sample": False}],
             "picks": [{"session": "regular", "rank": 1, "symbol": "ABC", "setup": "Breakout", "score": 66.0,
                        "band": "55-70", "confidence": 70.0, "label": "Strong", "bucket": "Breakout|55-70",
                        "sample": 25, "win_rate": 0.64, "min_sample": False, "avg_r": 0.5, "target_rate": 0.4,
                        "stop_rate": 0.2},
                       {"session": "regular", "rank": 2, "symbol": "DEF", "setup": "Scale-in", "score": 50.0,
                        "confidence": 12.0, "label": "Low (provisional)", "bucket": "Scale-in", "sample": 4,
                        "min_sample": True}],
             "patterns": {"collapse_risk": [{"group": "High", "taken": 12, "win_rate": 0.33, "avg_r": -0.2,
                                             "min_sample": True}],
                          "setup": [{"group": "Breakout", "taken": 30, "win_rate": 0.6, "avg_r": 0.45,
                                     "min_sample": False}]},
             "trader_check": [{"setup": "Breakout", "trades": 8, "wins": 5, "win_rate": 0.625, "avg_r": 0.3,
                               "min_sample": True}],
             "plans": ["Keep collecting results.", "The average loss is -3.0%: lean more on Scale-in entries."],
             "days": 10, "first_day": "2026-12-01", "last_day": "2026-12-11", "records": 120, "source": "own",
             "min_samples": 20, "generated": "2026-12-11T16:40:00"}
        put(val + "/sip_confidence.json", json_io.dump1(m))
        c = pg.read_confidence(d)
        self.assertTrue(c.have)
        self.assertTrue(c.head.startswith("Confidence 62.5 / 100: Moderate"), c.head)
        self.assertEqual(len(c.picks.rows), 2)
        self.assertEqual(c.picks.rows[0][5], "70.0")
        self.assertEqual(c.picks.rows[0][9], "met")
        self.assertEqual(c.picks.rows[1][9], "under (provisional)")
        self.assertEqual(c.picks.rows[0][10], "64.0%")
        self.assertEqual(c.picks.rows[1][3], "")   # no scale-in text
        self.assertEqual(c.calibration.rows[0][8], "yes")
        self.assertEqual(len(c.buckets.rows), 1)
        self.assertEqual(c.plans, "- Keep collecting results.\n")
        self.assertEqual(len(c.groups.rows), 3)
        self.assertEqual((c.groups.rows[0][0], c.groups.rows[0][3], c.groups.rows[0][7]), ("collapse risk", "33.0%", "no"))
        self.assertEqual(c.groups.rows[1][1], "Breakout")
        self.assertEqual((c.groups.rows[2][0], c.groups.rows[2][2]), ("trader check", "8"))
        t = g.CsvTable(header=["DT_Rank", "Ticker", "Day_Trade_Score", "Buy_Start"],
                       rows=[["1", "ABC", "66", "10"], ["2", "DEF", "50", "5"], ["3", "XYZ", "40", "2"]])
        pg.add_confidence_column(t, d)
        self.assertEqual(t.col("Confidence"), 3)
        self.assertEqual(t.get(0, "Confidence"), "70.0")
        self.assertEqual(t.get(1, "Confidence"), "12.0 (min sample)")
        self.assertEqual(t.get(2, "Confidence"), "")
        self.assertEqual(t.get(0, "Buy_Start"), "10")
        sessions = {"days": {
            "2026-12-10": {"day": "2026-12-10",
                           "sessions": {"regular": {"phase": "regular", "label": "Regular", "status": "final",
                                                    "score": 55.0, "taken": 3, "win_rate": 0.6667}},
                           "combined": {"phase": "day", "label": "Combined", "status": "final", "score": 55.0}},
            "2026-12-11": {"day": "2026-12-11",
                           "sessions": {"pre": {"phase": "pre", "label": "Premarket", "status": "final",
                                                "score": 48.5, "picks": 5, "taken": 2, "wins": 1, "win_rate": 0.5,
                                                "avg_result": 0.0123, "net_dollars": 41.5},
                                        "regular": {"phase": "regular", "label": "Regular", "status": "live"}},
                           "combined": {"phase": "day", "label": "Combined", "status": "live", "score": 48.5}}},
            "updated": "2026-12-11 16:40", "shares": 100,
            "averages": {"pre": {"avg_score": 48.5, "days": 1, "taken": 2},
                         "day": {"avg_score": 55.0, "days": 1, "taken": 3}}}
        put(val + "/sip_session_scores.json", json_io.dump1(sessions))
        s = pg.read_confidence(d)
        self.assertEqual(pg.session_scores_path(d), val + "/sip_session_scores.json")
        r = s.sessions.rows
        self.assertEqual(len(r), 5)
        self.assertEqual((r[0][0], r[0][1], r[0][3], r[0][7], r[0][8]),
                         ("2026-12-11", "Premarket", "48.5", "50.0%", "1.2%"))
        self.assertEqual(r[1][2], "live")
        self.assertEqual(r[2][1], "Combined")
        self.assertEqual(r[4][0], "2026-12-10")
        self.assertIn("pre 48.5 over 1d", s.sessions.note)
        put(val + "/sip_confidence.json", '{"schema":"sip_confidence/1"}')
        self.assertTrue(pg.read_confidence(d).head.startswith("not a sip_confidence/2 file"))


if __name__ == "__main__":
    unittest.main()
