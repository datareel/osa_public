# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The daily report, on hand-made data roots with every number worked out by hand in the comments: the daily
scorecard, the stock project's baseline FIFO, weekly scoring and its alerts, the go-live gate, auto pause, the PROD
regime guard, the PROD candidate ranking and AI vs rules. Nothing here sends anything: the PROD alerts go to a
scratch alerts.jsonl."""
import json
import os

import unittest

from osa.calendar import market as cal
from osa.core import json_io
from osa.core.types import Side, px
from osa.broker.broker import OrderIntent, OrderType, Purpose
from osa.cores.old_osa_ledger import old_osa_round_trips
from osa.cores.regime import Regime
from osa.manager.alerts import AlertLog
from osa.report import daily_report as D
from osa.report import gate as G
from osa.report import scorecard as S
from osa.report.prod_review import VirtualSnapshotReader, reconcile_day
from osa.report.regime_guard import entry_guards_for, regime_matches
from osa.settings.settings import CoreConfig, load_core_file
from osa.trading.session import EntryGuard, Session
from tests import scen
from tests.scen import REPO, scratch


def put(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(text)


def dumps(j):
    return json.dumps(j, separators=(",", ":"))


def make_core(data, name, model="sip_rules", extra=None):
    src = {"ai_trader": "ai_trader", "simple_rules": "public_simple"}.get(model, "public")
    j = json_io.read_json(os.path.join(REPO, "cores", src, "core.json"))[0]
    j["name"] = name
    j["settings"]["max_daily_loss"] = 1000
    j.update(extra or {})
    put(data + "/cores/" + name + "/core.json", json.dumps(j, indent=2) + "\n")


def day(data, core, d, realized, trips=-1):
    if trips < 0:
        trips = 1 if realized != 0 else 0
    s = {"core": core, "day": d, "realized": float(realized), "round_trips": trips,
         "wins": trips if realized > 0 else 0, "losses": trips if realized < 0 else 0, "fills": trips * 2,
         "refusals": 0, "trades": []}
    put(data + "/cores/" + core + "/" + d + "/summary.json", json.dumps(s, indent=1) + "\n")


def ai_cost(data, core, d, costs):
    put(data + "/cores/" + core + "/" + d + "/inputs.jsonl",
        "".join(dumps({"type": "ai", "t": 0, "ok": True, "cost_usd": c}) + "\n" for c in costs))


ALPHA = [("2026-11-27", 300), ("2026-11-30", 100), ("2026-12-01", -50), ("2026-12-02", 0), ("2026-12-03", -40),
         ("2026-12-04", -30), ("2026-12-07", 200), ("2026-12-08", -100), ("2026-12-09", -60), ("2026-12-10", -20),
         ("2026-12-11", -10)]


def alpha_root(name):
    d = scratch(name)
    make_core(d, "alpha")
    put(d + "/cores/registry.json", '{"production": "alpha"}\n')
    for x, v in ALPHA:
        day(d, "alpha", x, v)
    return d


def two_red_weeks(d, core):
    for x, v in [("2026-11-30", -10), ("2026-12-01", -10), ("2026-12-02", -10), ("2026-12-03", -10),
                 ("2026-12-04", -10), ("2026-12-07", 5), ("2026-12-08", -20), ("2026-12-09", -20),
                 ("2026-12-10", -20), ("2026-12-11", -1)]:
        day(d, core, x, v)


def keys(alerts):
    return {a.key for a in alerts}


def regime_of(label):
    return Regime(label=label, why="test")


class Scorecards(unittest.TestCase):
    def test_scorecard_by_hand(self):
        d = alpha_root("rp_score")
        days = S.read_core_days(d, "alpha", "2026-12-11")
        self.assertEqual(len(days), 11)
        c = S.score_days("alpha", days, "2026-12-11", 1000)
        self.assertEqual((c.days, c.traded, c.green, c.red, c.flat), (11, 10, 3, 7, 1))
        self.assertAlmostEqual(c.win_pct, 30.0)
        self.assertEqual((c.r10.days, c.r10.traded, c.r10.green), (10, 9, 2))
        self.assertAlmostEqual(c.r10.win_pct, 200.0 / 9)
        self.assertAlmostEqual(c.r10.net, -10)
        self.assertEqual((c.longest_red_streak, c.red_streak), (4, 4))
        self.assertAlmostEqual(c.avg_green, 200)
        self.assertAlmostEqual(c.avg_red, -310.0 / 7)
        self.assertAlmostEqual(c.worst, -100)
        self.assertEqual(c.worst_day, "2026-12-08")
        self.assertAlmostEqual(c.worst_vs_limit_pct, 10)
        self.assertAlmostEqual(c.net, 290)
        self.assertTrue(c.have_today)
        self.assertEqual(c.today.color(), "red")
        e = S.score_days("alpha", days, "2026-12-07", 1000)
        self.assertEqual((e.days, e.red_streak, e.longest_red_streak), (7, 0, 2))
        self.assertEqual(e.today.color(), "green")

    def test_ai_cost_counts_against_the_day(self):
        d = scratch("rp_ai")
        make_core(d, "brain", "ai_trader")
        day(d, "brain", "2026-12-10", 0)
        ai_cost(d, "brain", "2026-12-10", [1.0])
        day(d, "brain", "2026-12-11", 5)
        ai_cost(d, "brain", "2026-12-11", [2.5, 5.0])
        v = S.read_core_days(d, "brain")
        self.assertEqual(len(v), 2)
        self.assertAlmostEqual(v[0].net, -1)
        self.assertTrue(v[0].traded())
        self.assertEqual(v[0].color(), "red")
        self.assertAlmostEqual(v[1].realized, 5)
        self.assertAlmostEqual(v[1].ai_cost, 7.5)
        self.assertAlmostEqual(v[1].net, -2.5)
        c = S.score_days("brain", v, "2026-12-11", 1000)
        self.assertEqual((c.traded, c.red, c.red_streak), (2, 2, 2))
        self.assertAlmostEqual(c.win_pct, 0)

    def test_day_in_progress_from_the_journal(self):
        d = scratch("rp_prog")
        make_core(d, "alpha")
        t = cal.from_et(cal.parse_date("2026-12-11"), 600)
        j = (dumps({"type": "fill", "id": 0, "symbol": "AAA", "side": "BUY", "qty": 100, "price": px(10.0), "t": t,
                    "purpose": "entry", "tag": "b1"}) + "\n" +
             dumps({"type": "fill", "id": 0, "symbol": "AAA", "side": "SELL", "qty": 100, "price": px(10.25), "t": t + 60,
                    "purpose": "target", "tag": "t1"}) + "\n")
        put(d + "/cores/alpha/2026-12-11/journal.jsonl", j)
        r = S.read_day_result(d + "/cores/alpha/2026-12-11", "2026-12-11")
        self.assertFalse(r.finished)
        self.assertAlmostEqual(r.realized, 25)
        self.assertEqual((r.round_trips, r.wins), (1, 1))


def led(t, ev, extra):
    j = {"time": t, "event": ev}
    j.update(extra)
    return dumps(j) + "\n"


def placed(t, oid, sym, side, q):
    return led(t, "placed", {"intent": {"ticker": sym, "side": side, "quantity": q, "client_order_id": oid}})


def filled(t, oid, sym, q, p):
    return led(t, "status", {"client_order_id": oid, "ticker": sym, "status": "FILLED", "filled_qty": float(q),
                             "filled_price": float(p)})


class Baseline(unittest.TestCase):
    # 12/10 long: AAA BUY 100 @ 10, BUY 100 @ 11, SELL 150 @ 12, SELL 50 @ 9 -> +150; DDD never sold.
    # 12/10 short: BBB SHORT 200 @ 5, cover 200 @ 5.50 -> -100. Day +50, up. 12/11: CCC -10, down. 12/09 no file.
    def test_old_osa_baseline_fifo(self):
        od = scratch("rp_osa")
        paper = od + "/trading/webull/paper/"   # no-feeds-ok: the stock project's ledger folder
        put(paper + "2026-12-10.jsonl",
            placed("2026-12-10T09:40:00", "a1", "AAA", "BUY", 100) + filled("2026-12-10T09:40:05", "a1", "AAA", 100, 10) +
            placed("2026-12-10T09:45:00", "a2", "AAA", "BUY", 100) + filled("2026-12-10T09:45:05", "a2", "AAA", 100, 11) +
            placed("2026-12-10T09:46:00", "d1", "DDD", "BUY", 10) + filled("2026-12-10T09:46:05", "d1", "DDD", 10, 5) +
            placed("2026-12-10T10:00:00", "a3", "AAA", "SELL", 150) + filled("2026-12-10T10:00:05", "a3", "AAA", 150, 12) +
            placed("2026-12-10T11:00:00", "a4", "AAA", "SELL", 50) + filled("2026-12-10T11:00:05", "a4", "AAA", 50, 9))
        put(paper + "2026-12-10_short.jsonl",
            placed("2026-12-10T09:50:00", "s1", "BBB", "SHORT", 200) + filled("2026-12-10T09:50:05", "s1", "BBB", 200, 5) +
            placed("2026-12-10T10:30:00", "s2", "BBB", "BUY", 200) + filled("2026-12-10T10:30:05", "s2", "BBB", 200, 5.5))
        put(paper + "2026-12-11.jsonl",
            placed("2026-12-11T09:40:00", "c1", "CCC", "BUY", 10) + filled("2026-12-11T09:40:05", "c1", "CCC", 10, 20) +
            placed("2026-12-11T09:50:00", "c2", "CCC", "SELL", 10) + filled("2026-12-11T09:50:05", "c2", "CCC", 10, 19))
        trips = old_osa_round_trips(paper + "2026-12-10.jsonl", "production", "", "2026-12-10")
        self.assertEqual(len(trips), 1)
        self.assertAlmostEqual(trips[0].pnl, 150)
        sh = old_osa_round_trips(paper + "2026-12-10_short.jsonl", "production", "", "2026-12-10")
        self.assertEqual(len(sh), 1)
        self.assertAlmostEqual(sh[0].pnl, -100)
        self.assertEqual(sh[0].side, "short")
        b = S.old_osa_baseline(od, "", ["2026-12-09", "2026-12-10", "2026-12-11"], "PROD")
        self.assertEqual((b.days, b.traded, b.up, b.down), (2, 2, 1, 1))
        self.assertAlmostEqual(b.net, 40)
        self.assertEqual(b.by_day["2026-12-10"]["trips"], 2)
        self.assertTrue(b.line().startswith("PROD up 1 of 2 traded days"))


def tree(d):
    out = []
    for base, dirs, names in os.walk(d):
        out += [os.path.join(base, n) for n in sorted(dirs + names)]
    return sorted(out)


class Report(unittest.TestCase):
    def test_report_is_read_only_and_sums_all_cores(self):
        d = alpha_root("rp_all")
        make_core(d, "brain", "ai_trader")
        day(d, "brain", "2026-12-11", 5)
        ai_cost(d, "brain", "2026-12-11", [2.5, 5.0])
        hold = json_io.read_json(os.path.join(REPO, "cores", "tam_public", "core.json"))[0]
        hold["name"] = "tamx"
        put(d + "/cores/tamx/core.json", json.dumps(hold, indent=2))

        # A407: the hold core's own line. Two evening steps the week before, two this week, one after the report's day
        def step(dd, equity, realized, unrealized, n):
            return json.dumps({"type": "equity", "day": dd, "equity": equity, "realized": realized,
                               "unrealized": unrealized, "positions_open": n}) + "\n"
        put(d + "/cores/tamx/hold/journal.jsonl", step("2026-12-03", 50100, 0, 100, 2) + step("2026-12-04", 50200, 0, 200, 3) +
            step("2026-12-10", 50150, 50, 100, 3) + step("2026-12-11", 49900, 20, -120, 2) + step("2026-12-14", 99999, 0, 0, 9))
        put(d + "/cores/tamx/hold/book.json", json.dumps(
            {"settings": {"virtual_cash": 50000.0},
             "closed": [{"symbol": "AAA", "closed": "2026-12-10", "invested": 1000, "realized": 500000},
                        {"symbol": "BBB", "closed": "2026-12-11", "invested": 1000, "realized": -300000},
                        {"symbol": "CCC", "closed": "2026-12-11", "invested": 0, "realized": 0},   # never bought
                        {"symbol": "DDD", "closed": "2026-12-14", "invested": 1000, "realized": 1}]}))
        before = tree(d)
        r = D.build_daily_report(D.ReportOptions(d, d + "/no_osa", ""))
        self.assertEqual(before, tree(d))
        self.assertEqual(r["day"], "2026-12-11")
        self.assertEqual(r["production"], "alpha")
        self.assertIn("alpha", r["cores"])
        self.assertIn("brain", r["cores"])
        self.assertNotIn("tamx", r["cores"])
        self.assertAlmostEqual(r["all"]["today"]["net"], -12.5)
        self.assertAlmostEqual(r["all"]["net"], 287.5)
        text = D.render_report_text(r)
        self.assertIn("alpha [PROD]", text)
        h = r["hold_cores"]["tamx"]
        self.assertAlmostEqual(h["day_change"], -250)
        self.assertAlmostEqual(h["week_change"], -300)   # against 12/04
        self.assertAlmostEqual(h["total"], -100)
        self.assertEqual((h["wins"], h["losses"]), (1, 1))
        self.assertIn("day -250.00, week -300.00, since the start -100.00 (equity 49900.00); 2 open -120.00, closed 1 won"
                      " / 1 lost, realized +20.00", text)
        json_io.dump1(r)   # serializable

    def test_weekly_score_alerts_and_the_gate(self):
        d = scratch("rp_week")
        make_core(d, "gamma")
        two_red_weeks(d, "gamma")
        days = S.read_core_days(d, "gamma")
        cfg, e = load_core_file(d + "/cores/gamma/core.json")
        self.assertIsNotNone(cfg, e)
        a = S.score_days("gamma", days, "2026-12-04", 1000)
        self.assertEqual(len(a.weeks), 1)
        self.assertAlmostEqual(a.weeks[0].net, -50)
        self.assertTrue(a.weeks[0].complete)
        self.assertEqual(a.weeks[0].color(), "red")
        self.assertEqual(a.red_weeks_in_row, 1)
        al = keys(G.score_alerts(a, True))
        self.assertTrue({"red_day:gamma:2026-12-04", "red_days_3:gamma:2026-12-04", "red_week:gamma:2026-11-30"} <= al)
        self.assertNotIn("review_core:gamma:2026-11-30", al)
        self.assertEqual(G.gate_from_scorecard(a, cfg, True, 0).status, "pass")
        b = S.score_days("gamma", days, "2026-12-10", 1000)
        self.assertEqual(b.red_streak, 3)
        self.assertFalse(b.weeks[-1].complete)
        bl = G.score_alerts(b, True)
        self.assertEqual(len(bl), 2)
        self.assertIn("red_days_3:gamma:2026-12-10", keys(bl))
        cl = G.score_alerts(S.score_days("gamma", days, "2026-12-09", 1000), True)
        self.assertEqual(keys(cl), {"red_day:gamma:2026-12-09"})
        c = S.score_days("gamma", days, "2026-12-11", 1000)
        self.assertAlmostEqual(c.weeks[-1].net, -56)
        self.assertEqual((c.red_weeks, c.red_weeks_in_row, c.red_streak), (2, 2, 4))
        dl = G.score_alerts(c, True)
        self.assertEqual(len(dl), 4)
        self.assertTrue({"red_week:gamma:2026-12-07", "review_core:gamma:2026-12-07"} <= keys(dl))
        for x in dl:
            if x.key.startswith("review_core"):
                self.assertIn("review this core", x.text)
        g = G.gate_from_scorecard(c, cfg, True, 0)
        self.assertEqual((g.status, g.red_weeks_in_row), ("fail", 2))
        self.assertTrue(G.write_gate(d, g)[0])
        back, _ = G.read_gate(d, "gamma")
        self.assertEqual((back.status, back.day), ("fail", "2026-12-11"))
        ok, why = G.gate_allows_promote(d, "gamma")
        self.assertFalse(ok)
        self.assertIn("fails the go-live gate", why)
        ok, why = G.gate_allows_promote(d, "nobody")
        self.assertTrue(ok)
        self.assertIn("never scored", why)
        for x in ("2026-12-14", "2026-12-15", "2026-12-16", "2026-12-17", "2026-12-18"):
            day(d, "gamma", x, 20)
        f = S.score_days("gamma", S.read_core_days(d, "gamma"), "2026-12-18", 1000)
        self.assertEqual(f.red_weeks_in_row, 0)
        self.assertEqual(G.gate_from_scorecard(f, cfg, True, 0).status, "pass")

    def test_prod_alerts_pushed_dev_alerts_report_only(self):
        d = scratch("rp_push")
        make_core(d, "prodc")
        make_core(d, "devc")
        put(d + "/cores/registry.json", '{"production": "prodc"}\n')
        two_red_weeks(d, "prodc")
        two_red_weeks(d, "devc")
        r = D.build_daily_report(D.ReportOptions(d, d + "/no_osa", "2026-12-11", 1797000000))
        self.assertEqual(len(r["alerts"]), 8)
        out = scratch("rp_push_out")
        log = AlertLog(out + "/var/alerts.jsonl")
        a = D.apply_daily_report(r, out, log, 1797000000)
        self.assertEqual((a.pushed, a.report_only, a.gates), (4, 4, 2))
        lines = json_io.read_jsonl(out + "/var/alerts.jsonl")[0]
        self.assertEqual(len(lines), 4)
        for x in lines:
            self.assertIn(":prodc:", x["key"])
        again = D.apply_daily_report(r, out, log, 1797000100)
        self.assertEqual(again.pushed, 0)
        self.assertEqual(len(json_io.read_jsonl(out + "/var/alerts.jsonl")[0]), 4)
        gp, _ = G.read_gate(out, "prodc")
        gd, _ = G.read_gate(out, "devc")
        self.assertTrue(gp.production and not gd.production)
        self.assertEqual(gd.status, "fail")
        text = D.render_report_text(r)
        self.assertLess(text.find("PROD review: prodc"), text.find("Scorecards"))
        self.assertIn("[report only] core devc: review this core", text)
        self.assertIn("[PROD alert] PROD core prodc: review this core", text)
        self.assertFalse(os.path.exists(d + "/var/alerts.jsonl"))
        self.assertFalse(os.path.exists(G.gate_path(d, "prodc")))

    def test_prod_review_groups_reasons_by_kind(self):
        # A408: refusals that differ only in the ticker, the numbers or the adjustments after ";" are one reason
        d = scratch("rp_kinds")
        make_core(d, "alpha")
        put(d + "/cores/registry.json", '{"production": "alpha"}\n')
        lines = ""
        for i in range(40):
            s = "Q" + chr(ord("A") + i // 26) + chr(ord("A") + i % 26)
            lines += dumps({"type": "refused", "symbol": s, "purpose": "entry",
                            "reason": "%s is %d.5%% from its entry; stop moved to %d" % (s, i, i)}) + "\n"
        put(d + "/cores/alpha/2026-12-11/journal.jsonl", lines)
        r = D.build_daily_report(D.ReportOptions(d, "", "2026-12-11", 0))
        self.assertEqual(r["prod_review"]["refused"], {"(ticker) is N% from its entry": 40})

    def test_report_reads_what_the_filters_saved(self):
        # the learning tables' refused_value_by_day.csv: alpha's saved filters -1.500 R (2) and -2.000 R (2) -> saved
        # 3.50 R (4); its cost filter +2.000 R (1); the unscored row and the day before count for nothing; beta even
        d = scratch("rp_filters")
        make_core(d, "alpha")
        self.assertIsNone(D.build_daily_report(D.ReportOptions(d, "", "2026-12-11", 0))["filters"])
        put(d + "/learning/refused_value_by_day.csv",
            "day,core,reason,refused,scored,sum_r,avg_r,sum_dollars,verdict\n"
            "2026-12-10,alpha,no news,5,5,9.000,1.800,,cost\n"
            "2026-12-11,alpha,low volume,1,0,,,,unscored\n"
            "2026-12-11,alpha,no news,1,1,2.000,2.000,,cost\n"
            "2026-12-11,alpha,\"spread, wide\",3,2,-1.500,-0.750,,saved\n"
            "2026-12-11,alpha,waiting: volume floor,2,2,-2.000,-1.000,-200.00,saved\n"
            "2026-12-11,beta,max_open_positions reached,1,1,0.000,0.000,,even\n")
        r = D.build_daily_report(D.ReportOptions(d, "", "2026-12-11", 0))
        a = r["filters"]["alpha"]
        self.assertAlmostEqual(a["saved_r"], 3.5)
        self.assertEqual((a["saved_n"], a["cost_n"]), (4, 1))
        self.assertAlmostEqual(a["cost_r"], 2.0)
        text = D.render_report_text(r)
        self.assertIn("\n  alpha: filters: saved 3.50 R (4), cost 2.00 R (1)\n", text)
        self.assertIn("\n  beta: filters: saved 0.00 R (0), cost 0.00 R (0)\n", text)
        self.assertIn("none for this day in the learning tables yet",
                      D.render_report_text(D.build_daily_report(D.ReportOptions(d, "", "2026-12-12", 0))))

    def test_prod_review_refusals_and_reconcile(self):
        d = scratch("rp_review")
        make_core(d, "alpha")
        put(d + "/cores/registry.json", '{"production": "alpha"}\n')
        t = cal.from_et(cal.parse_date("2026-12-11"), 600)

        def fill(side, q, p, dt):
            return dumps({"type": "fill", "id": 0, "symbol": "AAA", "side": side, "qty": q, "price": px(p), "t": t + dt,
                          "purpose": "entry", "tag": ""}) + "\n"

        def refused(sym, why):
            return dumps({"type": "refused", "symbol": sym, "side": "BUY", "purpose": "entry", "qty": 10, "reason": why}) + "\n"
        folder = d + "/cores/alpha/2026-12-11"
        snap = dumps({"type": "snapshot", "cash": 0, "realized": px(50), "entries": 1, "losses": 0, "closed": 1,
                      "positions": {}}) + "\n"
        put(folder + "/journal.jsonl", fill("BUY", 100, 10, 0) + refused("BBB", "max_open_positions reached") +
            refused("CCC", "max_open_positions reached") + fill("SELL", 100, 10.5, 60) + snap)
        put(folder + "/decisions.jsonl",
            dumps({"symbol": "CCC", "result": "refused", "why": "max_open_positions reached"}) + "\n" +
            dumps({"symbol": "DDD", "result": "refused", "why": "Day_Trade_Score under min_day_trade_score"}) + "\n")
        put(folder + "/summary.json", dumps({"realized": 50.0, "round_trips": 1, "wins": 1, "losses": 0,
                                             "trades": [{"symbol": "AAA", "pnl": 50.0}]}))
        r = D.build_daily_report(D.ReportOptions(d, "", "2026-12-11", 0))
        pr = r["prod_review"]
        self.assertEqual(pr["core"], "alpha")
        self.assertEqual(len(pr["trades"]), 1)
        self.assertEqual(pr["refused"]["max_open_positions reached"], 2)
        self.assertEqual(pr["refused"]["Day_Trade_Score under min_day_trade_score"], 1)
        self.assertTrue(pr["reconcile"]["ok"], pr["reconcile"])
        put(folder + "/summary.json", dumps({"realized": 50.0, "round_trips": 2}))
        bad = dumps({"type": "snapshot", "realized": px(40), "closed": 1, "positions": {"AAA": {"qty": 5}}}) + "\n"
        put(folder + "/journal.jsonl", fill("BUY", 100, 10, 0) + fill("SELL", 100, 10.5, 60) + bad)
        rc = reconcile_day(folder, "alpha", "2026-12-11", VirtualSnapshotReader())
        self.assertFalse(rc["ok"])
        self.assertEqual(len(rc["differences"]), 3, rc["differences"])


class AutoPause(unittest.TestCase):
    def test_auto_pause_prod_only_and_only_when_set(self):
        on, off = CoreConfig(), CoreConfig()
        on.auto_pause_after_red_weeks = 2
        off.auto_pause_after_red_weeks = 0
        two, one = G.GateStatus(), G.GateStatus()
        two.red_weeks_in_row, one.red_weeks_in_row = 2, 1
        due, why = G.auto_pause_due(on, True, two)
        self.assertTrue(due)
        self.assertIn("auto pause", why)
        self.assertFalse(G.auto_pause_due(on, True, one)[0])
        self.assertFalse(G.auto_pause_due(on, False, two)[0])
        self.assertFalse(G.auto_pause_due(off, True, two)[0])
        self.assertFalse(G.auto_pause_due(on, True, None)[0])
        d = scratch("rp_pause")
        make_core(d, "p", "sip_rules", {"auto_pause_after_red_weeks": 2})
        make_core(d, "q", "sip_rules", {"auto_pause_after_red_weeks": 2})
        put(d + "/cores/registry.json", '{"production": "p"}\n')
        two_red_weeks(d, "p")
        two_red_weeks(d, "q")
        r = D.build_daily_report(D.ReportOptions(d, "", "2026-12-11", 0))
        self.assertTrue(r["cores"]["p"]["gate"]["auto_pause"]["paused"])
        self.assertFalse(r["cores"]["q"]["gate"]["auto_pause"]["paused"])

    def test_auto_pause_default_flag_in_virtual_on_in_paper_and_clear(self):
        c = CoreConfig()
        c.name = "p"
        two, one, three = G.GateStatus(), G.GateStatus(), G.GateStatus()
        two.red_weeks_in_row, one.red_weeks_in_row, three.red_weeks_in_row = 2, 1, 3
        self.assertEqual(c.auto_pause_after_red_weeks, -1)
        m, why = G.auto_pause_mode(c, True, two, None)
        self.assertEqual(m, G.FLAG)
        self.assertIn("flag only in virtual", why)
        self.assertFalse(G.auto_pause_due(c, True, two)[0])
        self.assertEqual(G.auto_pause_mode(c, True, one, None)[0], G.NONE)
        self.assertEqual(G.auto_pause_mode(c, False, two, None)[0], G.NONE)
        gv = entry_guards_for(c, True, Regime(), two)
        self.assertTrue(len(gv) == 1 and gv[0].kind == "auto_pause" and not gv[0].enforce)
        c.run_mode = "paper"
        self.assertEqual(G.auto_pause_mode(c, True, two, None)[0], G.ENFORCE)
        self.assertTrue(G.auto_pause_due(c, True, two)[0])
        gp = entry_guards_for(c, True, Regime(), two)
        self.assertTrue(len(gp) == 1 and gp[0].kind == "auto_pause" and gp[0].enforce)
        c.run_mode = "live"
        self.assertEqual(G.auto_pause_mode(c, True, two, None)[0], G.ENFORCE)
        c.auto_pause_after_red_weeks = 0
        self.assertEqual(G.auto_pause_mode(c, True, three, None)[0], G.NONE)
        c.run_mode = "virtual"
        c.auto_pause_after_red_weeks = 3
        self.assertEqual(G.auto_pause_mode(c, True, two, None)[0], G.NONE)
        self.assertEqual(G.auto_pause_mode(c, True, three, None)[0], G.ENFORCE)
        d = scratch("rp_pause_clear")
        c.auto_pause_after_red_weeks = -1
        c.run_mode = "paper"
        self.assertFalse(G.clear_auto_pause(d, "p", scen.at(9, 0))[0])
        st = G.AutoPauseState()
        st.paused = True
        st.since = "2026-12-11T09:00:00-05:00"
        st.why = "auto pause: 2 red weeks"
        st.red_weeks = 2
        self.assertTrue(G.write_auto_pause(d, "p", st)[0])
        g = G.GateStatus()
        g.core = "p"
        g.red_weeks_in_row = 2
        self.assertTrue(G.write_gate(d, g)[0])
        rd = G.read_auto_pause(d, "p")
        self.assertTrue(rd.paused)
        m, why = G.auto_pause_mode(c, True, one, rd)
        self.assertEqual(m, G.ENFORCE)
        self.assertIn("clear-pause p", why)
        seen = []
        from osa.trading import audit_hooks
        audit_hooks.listeners.append(lambda k, f: seen.append(k))
        try:
            self.assertTrue(G.clear_auto_pause(d, "p", scen.at(9, 5))[0])
        finally:
            audit_hooks.listeners.pop()
        self.assertEqual(seen, ["auto_pause_cleared"])
        rd = G.read_auto_pause(d, "p")
        self.assertTrue(not rd.paused and rd.cleared and rd.red_weeks == 2)
        self.assertEqual(G.auto_pause_mode(c, True, two, rd)[0], G.NONE)
        self.assertEqual(G.auto_pause_mode(c, True, three, rd)[0], G.ENFORCE)
        self.assertFalse(G.clear_auto_pause(d, "p", scen.at(9, 6))[0])


def guard_day():
    src = scen.Source()
    src.row(9, 36, 5, "TEST", 10.00, 9.50, 11.00, 12.00)
    src.row(10, 0, 0, "NEW", 5.00, 4.80, 5.60, 5.60)
    src.bar("TEST", 9, 36, 10.20, 10.30, 10.10, 10.20)
    src.bar("TEST", 9, 37, 10.10, 10.10, 9.95, 10.00)
    src.flat("TEST", 9 * 60 + 38, 10 * 60 + 29, 10.10)
    src.bar("TEST", 10, 30, 9.60, 9.60, 9.40, 9.45)
    src.flat("TEST", 10 * 60 + 31, 15 * 60 + 59, 9.45)
    src.flat("NEW", 9 * 60 + 30, 15 * 60 + 59, 5.00)
    return src


def run_guarded(cfg, src, out, guard_from, guards):
    from osa.cores.runner import DayRunner, make_strategy
    st = make_strategy(cfg, src, scen.day(), out, "")
    run = DayRunner(cfg, scen.day(), out, st, None, True)
    by_min = {}
    for s in src.symbols(scen.day()):
        for b in src.bars(s, scen.day()):
            by_min.setdefault(b.t, []).append((s, b))
    plan = src.plan(scen.day())
    nxt = 0
    for m in range(240, 1200):
        if m == guard_from:
            run.session().set_entry_guards(guards)
        start = cal.from_et(scen.day(), m)
        rows = []
        while nxt < len(plan) and plan[nxt].time <= start + 60:
            rows.append(plan[nxt])
            nxt += 1
        run.minute(m, by_min.get(start, []), rows)
    return run.finish()


def count_type(path, typ, field="", prefix=""):
    return sum(1 for r in json_io.read_jsonl(path)[0]
               if r.get("type", "") == typ and (not field or r.get(field, "").startswith(prefix)))


class RegimeGuard(unittest.TestCase):
    def test_regime_matches_table(self):
        c = CoreConfig()
        c.name = "x"
        c.regime = "any"
        self.assertTrue(regime_matches(c, regime_of("bear"))[0])
        c.regime = "bull"
        self.assertTrue(regime_matches(c, regime_of("bull"))[0])
        ok, why = regime_matches(c, regime_of("bear"))
        self.assertFalse(ok)
        self.assertIn("declares bull but the market is bear", why)
        self.assertFalse(regime_matches(c, regime_of("neutral"))[0])
        ok, why = regime_matches(c, regime_of("unknown"))
        self.assertTrue(ok)
        self.assertIn("not enforced", why)
        c.regime = "neutral"
        self.assertTrue(regime_matches(c, regime_of("neutral"))[0])
        c.regime = "bear"
        self.assertTrue(regime_matches(c, regime_of("bear"))[0])
        self.assertFalse(regime_matches(c, regime_of("bull"))[0])
        c.regime = "bull"
        c.auto_pause_after_red_weeks = 2
        red2 = G.GateStatus()
        red2.red_weeks_in_row = 2
        p = entry_guards_for(c, True, regime_of("bear"), red2)
        # A285: a warning by default (prod_regime_filter shadow)
        self.assertEqual([(g.kind, g.enforce) for g in p], [("prod_regime_guard", False), ("auto_pause", True)])
        c.prod_regime_filter = "enforce"
        p = entry_guards_for(c, True, regime_of("bear"), red2)
        self.assertEqual([(g.kind, g.enforce) for g in p], [("prod_regime_guard", True), ("auto_pause", True)])
        dv = entry_guards_for(c, False, regime_of("bear"), red2)
        self.assertEqual([(g.kind, g.enforce) for g in dv], [("regime_guard", False)])
        c.regime_filter = "enforce"
        self.assertTrue(entry_guards_for(c, False, regime_of("bear"), None)[0].enforce)
        self.assertEqual(entry_guards_for(c, True, regime_of("bull"), None), [])

    def test_prod_regime_guard_opens_nothing_but_exits(self):
        cfg = scen.core("open_momentum")
        cfg.regime = "bull"
        cfg.prod_regime_filter = "enforce"   # A285: the guard as it was (the default is a warning now)
        prod = entry_guards_for(cfg, True, regime_of("bear"), None)
        self.assertEqual(len(prod), 1)
        out = scratch("rg_free")
        run_guarded(cfg, guard_day(), out, -1, [])
        f = scen.fills(out)
        self.assertIn("BUY 500@10.0 b1", f)
        self.assertTrue(any(x.startswith("BUY 1250@5.0") for x in f))
        out = scratch("rg_all")
        s = run_guarded(cfg, guard_day(), out, 240, prod)
        self.assertEqual(scen.fills(out), [])
        self.assertEqual(count_type(out + "/journal.jsonl", "order"), 0)
        self.assertGreaterEqual(count_type(out + "/journal.jsonl", "refused", "reason",
                                           "prod_regime_guard: open_momentum declares bull but the market is bear"), 2)
        self.assertEqual(count_type(out + "/decisions.jsonl", "entry_guard"), 2)
        self.assertEqual(s.round_trips, 0)
        out = scratch("rg_held")
        s = run_guarded(cfg, guard_day(), out, 9 * 60 + 50, prod)
        self.assertEqual(scen.fills(out), ["BUY 500@10.0 b1", "SELL 500@9.5 sl"])
        self.assertEqual(s.realized, px(-250))
        self.assertEqual(count_type(out + "/journal.jsonl", "refused", "reason", "prod_regime_guard:"), 1)

    def test_dev_core_trades_with_a_shadow_record(self):
        cfg = scen.core("open_momentum")
        cfg.regime = "bull"
        dev = entry_guards_for(cfg, False, regime_of("bear"), None)
        self.assertTrue(dev and not dev[0].enforce)
        out = scratch("rg_dev")
        run_guarded(cfg, guard_day(), out, 240, dev)
        self.assertIn("BUY 500@10.0 b1", scen.fills(out))
        self.assertEqual(count_type(out + "/journal.jsonl", "refused", "reason", "regime_guard"), 0)
        shadow = sum(1 for r in json_io.read_jsonl(out + "/decisions.jsonl")[0]
                     if r.get("type", "") == "entry_guard" and r.get("mode", "") == "shadow")
        self.assertEqual(shadow, 2)

    def test_guard_holds_short_sales_not_exits(self):
        cfg = scen.core("short_bias")
        s = Session(cfg, "", scen.day())
        s.set_entry_guards([EntryGuard("prod_regime_guard", True, "declares bear but the market is bull")])
        o = OrderIntent(symbol="SSS", side=Side.Short, type=OrderType.Limit, qty=10, limit=px(5), purpose=Purpose.Entry)
        r = s.submit(o, scen.at(10, 0))
        self.assertFalse(r.ok)
        self.assertTrue(r.reason.startswith("prod_regime_guard:"))
        x = OrderIntent(symbol="SSS", side=Side.Sell, type=OrderType.Limit, qty=10, limit=px(5), purpose=Purpose.Exit)
        self.assertNotEqual(s.submit(x, scen.at(10, 0)).reason, r.reason)


class Candidates(unittest.TestCase):
    def test_prod_candidate_ranking(self):
        d = scratch("rp_cand")
        wd = ["2026-11-30", "2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04", "2026-12-07"]

        def fill(core, v, regime):
            make_core(d, core, "sip_rules", {"regime": regime})
            for k, x in enumerate(v):
                day(d, core, wd[k], x)
        fill("prod", [10, 10, 10, -10, -10, -10], "any")
        fill("c1", [50, 50, 50, 50, -20, -20], "any")
        fill("c2", [10, 10, 10, 10, -30, -30], "any")
        fill("c3", [5, 5, 5, 5, 5, -100], "any")
        fill("c4", [100] * 6, "bear")
        fill("c5", [100, 100], "any")
        day(d, "prod", "2026-12-11", 0)
        put(d + "/cores/registry.json", '{"production": "prod"}\n')
        bull = regime_of("bull")
        bull.day = "2026-12-14"
        put(d + "/regime/2026-12-14.json", dumps(bull.to_json()))
        r = D.build_daily_report(D.ReportOptions(d, "", "2026-12-11", 0))
        c = r["candidates"]
        self.assertEqual((c["regime"], c["regime_day"]), ("bull", "2026-12-14"))
        order = [x["core"] + ("-" if x["rank"] is None else "") for x in c["ranked"]]
        self.assertEqual(order, ["c3", "c1", "c2", "c5", "c4-"])
        self.assertAlmostEqual(c["ranked"][1]["window"]["net"], 160)
        self.assertAlmostEqual(c["ranked"][0]["window"]["win_pct"], 83.3)
        self.assertFalse(c["ranked"][4]["eligible"])
        self.assertIn("declares bear but the market is bull", c["ranked"][4]["why"])
        self.assertEqual(c["recommend"], "c1")
        self.assertTrue(c["text"].startswith("consider promoting c1"))
        self.assertIn("PROD candidates (regime bull for 2026-12-14", D.render_report_text(r))

    def test_ai_vs_rules_windows(self):
        d = scratch("rp_ai_rules")
        make_core(d, "brain", "ai_trader")
        make_core(d, "r1")
        make_core(d, "r2", "simple_rules")
        put(d + "/cores/registry.json", '{"production": "r1"}\n')
        day(d, "brain", "2026-11-20", 100)
        day(d, "brain", "2026-12-03", 30)
        ai_cost(d, "brain", "2026-12-03", [10])
        day(d, "brain", "2026-12-08", 0)
        ai_cost(d, "brain", "2026-12-08", [5])
        day(d, "brain", "2026-12-10", 40)
        ai_cost(d, "brain", "2026-12-10", [4, 6])
        for x, v in [("2026-11-20", -50), ("2026-12-01", -10), ("2026-12-09", 20), ("2026-12-11", -40)]:
            day(d, "r1", x, v)
        day(d, "r2", "2026-12-10", 10)
        r = D.build_daily_report(D.ReportOptions(d, "", "2026-12-11", 0))
        self.assertIn("r2", r["cores"])
        w = r["ai_vs_rules"]["windows"]
        self.assertEqual(w["5"]["from"], "2026-12-07")
        self.assertEqual(w["20"]["from"], "2026-11-13")

        def chk(n, g, traded, green, pct, net, worst, rw):
            x = w[n][g]
            self.assertEqual((x["traded"], x["green"], x["red_weeks"]), (traded, green, rw))
            self.assertAlmostEqual(x["win_pct"], round(pct * 10) / 10)
            self.assertAlmostEqual(x["net"], net)
            self.assertAlmostEqual(x["worst"], worst)
        chk("5", "ai", 2, 1, 50, 25, -5, 0)
        chk("10", "ai", 3, 2, 200.0 / 3, 45, -5, 0)
        chk("20", "ai", 4, 3, 75, 145, -5, 0)
        chk("5", "rules", 3, 2, 200.0 / 3, -10, -40, 1)
        chk("10", "rules", 4, 2, 50, -20, -40, 2)
        chk("20", "rules", 5, 2, 40, -70, -50, 3)
        self.assertEqual(w["20"]["rules"]["worst_day"], "r1 2026-11-20")
        self.assertIn("brain", w["10"]["ai"]["cores"])
        self.assertIn("AI vs rules", D.render_report_text(r))


if __name__ == "__main__":
    unittest.main()
