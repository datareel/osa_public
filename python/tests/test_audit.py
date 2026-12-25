# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The audit trail, with the engine's test cases (test_audit): the default sink's hash chain verifies on a normal day
and across days; an edited byte, a deleted line, a reordered line and a broken cross-day link are each found; every
event type is emitted exactly once by its step (the trading code's hooks reach the sink); a sink that cannot write
raises one alert and trading goes on; two writers keep one chain; a replay (quiet) emits nothing.

The engine's scenario drives promote, the live switch, the breaker and the kill switch through its live code, which
the twin does not have: those steps call the audit helpers the live code calls."""
import fcntl
import json
import os
import time
import unittest

from osa.audit import chain as ch
from osa.audit import events as ev
from osa.calendar import market as cal
from osa.core import json_io
from osa.core.types import Bar, px
from osa.trading import audit_hooks
from tests import scen


class Clock:
    def __init__(self):
        self.t = scen.at(9, 0)

    def __call__(self):
        return self.t


def chain(d, c, alerts=""):
    return ch.JsonlChainSink(ch.ChainOptions(d, alerts, lock_wait_ms=50, clock=c))


def event(t, core, n):
    return ev.AuditEvent(t, scen.at(10, 0) + n, "", core, ev.MANAGER,
                         {"n": n, "price": 10.25, "text": 'a "quoted" note'})


def lines_of(p):
    t = json_io.read_text(p)
    return [] if t is None else t.split("\n")[:-1]


def write_lines(p, ls):
    json_io.atomic_write(p, "".join(l + "\n" for l in ls))


def two_days(name):
    d = scen.scratch(name) + "/audit"
    c = Clock()
    c.t = cal.from_et(cal.parse_date("2026-12-10"), 600)
    s = chain(d, c)
    for i in range(4):
        s.emit(event(ev.ORDER_PLACED, "a", i))
    c.t = cal.from_et(cal.parse_date("2026-12-11"), 600)
    for i in range(3):
        s.emit(event(ev.FILL, "a", 10 + i))
    return d


class Recorder(ev.AuditSink):
    def __init__(self):
        self.ev = []

    def emit(self, e):
        self.ev.append(e)

    def count(self, t):
        return sum(1 for e in self.ev if e.type == t)


class Chain(unittest.TestCase):
    def test_chain_verifies_on_a_normal_day(self):
        d = scen.scratch("audit_ok") + "/audit"
        s = chain(d, Clock())
        for i in range(20):
            s.emit(event(ev.FILL if i % 2 else ev.ORDER_PLACED, "open_momentum", i))
        self.assertEqual(s.failures(), 0)
        r = ch.verify_all(d)
        self.assertTrue(r.ok)
        self.assertEqual((r.records, r.days), (20, 1))
        self.assertTrue(ch.verify_day(d, "2026-12-11").ok)
        ls = lines_of(d + "/2026-12-11.jsonl")
        self.assertEqual(len(ls), 20)
        first, second = json.loads(ls[0]), json.loads(ls[1])
        self.assertEqual(first["prev"], ch.GENESIS)
        self.assertEqual(second["prev"], first["hash"])
        self.assertEqual(first["seq"], 1)
        self.assertEqual(first["type"], "order_placed")
        self.assertEqual(first["time"], cal.et_iso(scen.at(10, 0)))
        self.assertEqual(first["epoch"], scen.at(10, 0))
        self.assertEqual(first["actor"], "manager")
        self.assertEqual(first["payload"]["text"], 'a "quoted" note')
        self.assertEqual(ch.sha256_hex(ch.canonical_line(first)), first["hash"])
        self.assertEqual(ch.sha256_hex("abc"), "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad")
        self.assertEqual(r.text(), "OK: 1 day(s), 20 record(s)")
        # the hash is the line's last field
        self.assertTrue(ls[0].endswith(',"hash":"' + first["hash"] + '"}'))

    def test_day_end_seal_and_cross_day_link(self):
        d = two_days("audit_days")
        self.assertTrue(ch.verify_all(d).ok)
        self.assertEqual(ch.verify_all(d).records, 7)
        self.assertTrue(ch.verify_day(d, "2026-12-10").ok and ch.verify_day(d, "2026-12-11").ok)
        d1, d2 = lines_of(d + "/2026-12-10.jsonl"), lines_of(d + "/2026-12-11.jsonl")
        self.assertEqual(len(d1), 5)
        seal = json.loads(d1[-1])
        self.assertEqual(seal["type"], "day_seal")
        self.assertEqual(seal["payload"]["records"], 4)
        self.assertEqual(seal["payload"]["last_hash"], json.loads(d1[3])["hash"])
        self.assertEqual(json.loads(d2[0])["prev"], seal["hash"])
        c = Clock()
        c.t = cal.from_et(cal.parse_date("2026-12-12"), 30)
        s = chain(d, c)
        self.assertTrue(s.seal_before("2026-12-12")[0])
        self.assertEqual(len(lines_of(d + "/2026-12-11.jsonl")), 4)
        self.assertTrue(s.seal_before("2026-12-12")[0])
        self.assertEqual(len(lines_of(d + "/2026-12-11.jsonl")), 4)
        self.assertTrue(ch.verify_all(d).ok)
        d2 = scen.scratch("audit_tick") + "/audit"
        c2 = Clock()
        c2.t = cal.from_et(cal.parse_date("2026-12-10"), 600)
        s2 = chain(d2, c2)
        s2.emit(event(ev.HALT, "", 1))
        s2.tick(cal.from_et(cal.parse_date("2026-12-11"), 1))
        self.assertEqual(json.loads(lines_of(d2 + "/2026-12-10.jsonl")[-1])["type"], "day_seal")

    def test_tamper_edited_byte_is_found(self):
        d = scen.scratch("audit_edit") + "/audit"
        s = chain(d, Clock())
        for i in range(5):
            s.emit(event(ev.FILL, "a", i))
        p = d + "/2026-12-11.jsonl"
        ls = lines_of(p)
        at = ls[2].find("10.25")
        ls[2] = ls[2][:at + 3] + "9" + ls[2][at + 4:]
        write_lines(p, ls)
        r = ch.verify_all(d)
        self.assertFalse(r.ok)
        self.assertEqual(r.line, 3)
        self.assertIn("edited", r.why)
        self.assertIn("BROKEN 2026-12-11.jsonl:3:", r.text())
        j = json.loads(ls[2])
        ls[2] = ch.chained_line(ch.canonical_line(j))[0]
        write_lines(p, ls)
        r = ch.verify_day(d, "2026-12-11")
        self.assertFalse(r.ok)
        self.assertEqual(r.line, 4)
        self.assertIn("prev does not match", r.why)
        l2 = lines_of(p)
        k = l2[-1].find('"core":"a"') + 8
        l2[-1] = l2[-1][:k] + "b" + l2[-1][k + 1:]
        write_lines(p, l2)
        self.assertFalse(ch.verify_all(d).ok)

    def test_tamper_deleted_line_is_found(self):
        d = scen.scratch("audit_del") + "/audit"
        s = chain(d, Clock())
        for i in range(5):
            s.emit(event(ev.FILL, "a", i))
        p = d + "/2026-12-11.jsonl"
        ls = lines_of(p)
        del ls[1]
        write_lines(p, ls)
        r = ch.verify_all(d)
        self.assertFalse(r.ok)
        self.assertEqual(r.line, 2)
        self.assertIn("deleted", r.why)
        d2 = two_days("audit_del2")
        d1 = lines_of(d2 + "/2026-12-10.jsonl")
        write_lines(d2 + "/2026-12-10.jsonl", d1[:-1])
        r = ch.verify_all(d2)
        self.assertFalse(r.ok)
        self.assertIn("not sealed", r.why)

    def test_tamper_reordered_line_is_found(self):
        d = scen.scratch("audit_order") + "/audit"
        s = chain(d, Clock())
        for i in range(5):
            s.emit(event(ev.FILL, "a", i))
        p = d + "/2026-12-11.jsonl"
        ls = lines_of(p)
        ls[2], ls[3] = ls[3], ls[2]
        write_lines(p, ls)
        r = ch.verify_all(d)
        self.assertFalse(r.ok)
        self.assertEqual(r.line, 3)
        self.assertIn("moved", r.why)

    def test_tamper_broken_cross_day_link_is_found(self):
        d = two_days("audit_link")
        p2 = d + "/2026-12-11.jsonl"
        ls = lines_of(p2)
        prev = "f" * 64
        out = []
        for l in ls:
            j = json.loads(l)
            j.pop("hash")
            j["prev"] = prev
            line, prev = ch.chained_line(ch.canonical_line(j))
            out.append(line)
        write_lines(p2, out)
        r = ch.verify_all(d)
        self.assertFalse(r.ok)
        self.assertEqual((r.file, r.line), ("2026-12-11.jsonl", 1))
        self.assertIn("does not chain to the last record of the day before", r.why)
        self.assertFalse(ch.verify_day(d, "2026-12-11").ok)
        self.assertTrue(ch.verify_day(d, "2026-12-10").ok)
        d2 = two_days("audit_link2")
        c = Clock()
        c.t = cal.from_et(cal.parse_date("2026-12-14"), 600)
        chain(d2, c).emit(event(ev.RESUME, "", 1))
        self.assertTrue(ch.verify_all(d2).ok)
        os.remove(d2 + "/2026-12-11.jsonl")
        r = ch.verify_all(d2)
        self.assertFalse(r.ok)
        self.assertEqual(r.file, "2026-12-14.jsonl")
        d3 = two_days("audit_link3")
        d1 = lines_of(d3 + "/2026-12-10.jsonl")
        k = d1[-1].find('"records":4') + 10
        d1[-1] = d1[-1][:k] + "5" + d1[-1][k + 1:]
        write_lines(d3 + "/2026-12-10.jsonl", d1)
        r = ch.verify_day(d3, "2026-12-11")
        self.assertFalse(r.ok)
        self.assertIn("link to the next day", r.why)

    def test_two_writers_keep_one_chain(self):
        d = scen.scratch("audit_two") + "/audit"
        c = Clock()
        a, b = chain(d, c), chain(d, c)
        for i in range(10):
            (a if i % 3 else b).emit(event(ev.FILL, "a" if i % 3 else "b", i))
        r = ch.verify_all(d)
        self.assertTrue(r.ok)
        self.assertEqual(r.records, 10)


def _buy(sym):
    from osa.broker import OrderIntent, OrderType, Purpose
    from osa.core.types import Side
    return OrderIntent(symbol=sym, side=Side.Buy, type=OrderType.Limit, limit=px(10), qty=100, purpose=Purpose.Entry,
                       risk_stop=px(9.5), tag="b1")


class Scenario(unittest.TestCase):
    def tearDown(self):
        ev.install(None)

    def test_scenario_every_event_type_once(self):
        from osa.cores.ai_memory import FilesAiMemory
        from osa.cores.core_host import CoreHost
        from osa.trading import Session
        rec = Recorder()
        ev.install(rec)
        covered = set()

        def step(t, fn):
            before = rec.count(t)
            fn()
            self.assertEqual(rec.count(t) - before, 1, "step " + t)
            covered.add(t)

        # orders, fills, cancels (Session, through the trading code's hooks)
        s = Session(scen.core("open_momentum"), "", scen.day())
        sr = []
        step(ev.ORDER_PLACED, lambda: sr.append(s.submit(_buy("AAA"), scen.at(10, 0))))
        self.assertTrue(sr[0].ok)
        step(ev.FILL, lambda: s.on_bar("AAA", Bar(scen.at(10, 1), px(10), px(10.1), px(9.9), px(10), 1000)))
        self.assertEqual(s.held("AAA"), 100)
        sb = s.submit(_buy("BBB"), scen.at(10, 2))
        step(ev.CANCEL, lambda: s.cancel(sb.id, scen.at(10, 3), "test"))
        self.assertEqual((rec.ev[-1].core, rec.ev[-1].actor), ("open_momentum", "manager"))
        # stops: the executor's hooks
        step(ev.STOP_PLACED, lambda: audit_hooks.stop("open_momentum", False, False, 7, "CCC", "SELL", px(9.5), 100,
                                                      "protective", scen.at(10, 2)))
        step(ev.STOP_MOVED, lambda: audit_hooks.stop("open_momentum", False, True, 8, "CCC", "SELL", px(10), 100,
                                                     "break-even", scen.at(10, 3)))
        self.assertEqual(rec.ev[-1].payload["stop_dollars"], 10.0)
        step(ev.STOP_FAILED, lambda: audit_hooks.stop_failed("open_momentum", False, "CCC", "SELL", px(9.5), 100,
                                                             "broker reject (test)", scen.at(10, 4),
                                                             "closed at the market"))
        # manual orders (the owner's actor)
        step(ev.MANUAL_TRADE, lambda: audit_hooks.manual("open_momentum", {"action": "buy", "symbol": "DDD"}, "placed",
                                                         "", scen.at(10, 0)))
        step(ev.MANUAL_SELL, lambda: audit_hooks.manual("open_momentum", {"action": "sell", "symbol": "DDD"}, "placed",
                                                        "", scen.at(10, 2)))
        self.assertEqual(rec.ev[-1].actor, "owner-manual")
        self.assertEqual(rec.ev[-1].payload["request"]["symbol"], "DDD")
        # inside an actor scope the order flow names the owner
        with ev.actor_scope(ev.OWNER_MANUAL):
            s.submit(_buy("EEE"), scen.at(10, 5))
        self.assertEqual((rec.ev[-1].type, rec.ev[-1].actor), (ev.ORDER_PLACED, "owner-manual"))
        # config applied / refused (CoreHost)
        root = scen.scratch("audit_scn")
        json_io.atomic_write(root + "/cores/cfgcore/core.json", json_io.dump1({"name": "cfgcore", "model": "sip_rules"}))
        host = CoreHost(root, False)
        step(ev.CONFIG_APPLIED, lambda: host.begin_cycle(scen.at(10, 10)))
        self.assertEqual(rec.ev[-1].payload["action"], "started")
        json_io.atomic_write(root + "/cores/cfgcore/core.json",
                             json_io.dump1({"name": "cfgcore", "model": "sip_rules", "no_such_key": 1}))
        step(ev.CONFIG_REFUSED, lambda: host.begin_cycle(scen.at(10, 11)))
        n = rec.count(ev.CONFIG_REFUSED)
        host.begin_cycle(scen.at(10, 12))
        self.assertEqual(rec.count(ev.CONFIG_REFUSED), n)
        # promote, live switch, breaker, kill switch: the helpers the live code calls
        step(ev.PROMOTE, lambda: ev.promote("p3", {"time": "2026-12-11T10:15:00", "to": "prod"}))
        self.assertEqual((rec.ev[-1].epoch, rec.ev[-1].actor), (scen.at(10, 15), "owner-manual"))
        step(ev.LIVE_SWITCH, lambda: ev.live_switch_seen("p3", "paper", "test", scen.at(10, 16)))
        self.assertEqual(rec.ev[-1].payload["to"], "paper")
        n = rec.count(ev.LIVE_SWITCH)
        ev.live_switch_seen("p3", "paper", "test", scen.at(10, 17))
        self.assertEqual(rec.count(ev.LIVE_SWITCH), n)
        ev.live_switch_seen("p3", "off", "test", scen.at(10, 18))
        self.assertEqual(rec.count(ev.LIVE_SWITCH), n + 1)
        self.assertFalse(rec.ev[-1].payload["on"])
        step(ev.BREAKER_TRIP, lambda: ev.breaker_trip("p3", "over max_daily_loss", scen.at(10, 21)))
        step(ev.HALT, lambda: ev.halt("test halt", scen.at(10, 30)))
        step(ev.RESUME, lambda: ev.resume(scen.at(10, 31)))
        # AI decision and memory
        step(ev.AI_DECISION, lambda: audit_hooks.ai_decision("ai_trader", True, True, {"entries": []}, 0.0, "",
                                                             scen.at(10, 40)))
        self.assertEqual((rec.ev[-1].actor, rec.ev[-1].core), ("ai", "ai_trader"))
        mem = FilesAiMemory(scen.scratch("audit_mem"), "ai_trader")
        step(ev.AI_MEMORY_SAVED, lambda: self.assertTrue(mem.write_notes_version("2026-12-10", "v1\n", "", "review",
                                                                                 scen.at(16, 30))[0]))
        mem.write_notes_version("2026-12-11", "osa_prod\n", "", "review", scen.at(16, 30))
        saved = rec.count(ev.AI_MEMORY_SAVED)
        step(ev.AI_MEMORY_ROLLBACK, lambda: self.assertTrue(mem.rollback("2026-12-10_1", scen.at(18, 0))[0]))
        self.assertEqual(rec.count(ev.AI_MEMORY_SAVED), saved)
        self.assertEqual(rec.ev[-1].payload["of"], "2026-12-10_1")
        # the hooks
        step(ev.READINESS_PASS, lambda: ev.hook_readiness(True, {"checks": 12}, scen.at(7, 58)))
        step(ev.READINESS_FAIL, lambda: ev.hook_readiness(False, {"failed": "bars"}, scen.at(7, 59)))
        step(ev.FEEDS_OWNER_SWITCH, lambda: ev.hook_feeds_owner_switch("old_osa", "osa_v2", {}, scen.at(8, 0)))
        step(ev.TAKEOVER_STEP, lambda: ev.hook_takeover_step("jobs_on", {"dry_run": True}, scen.at(8, 1)))
        step(ev.DEMOTE, lambda: ev.hook_demote("p3", {"why": "test"}, scen.at(8, 2)))
        step(ev.BREAKER_RESET, lambda: ev.hook_breaker_reset("p3", "a new day", scen.at(8, 3)))
        step(ev.AUDIT_ANCHOR, lambda: ev.anchor_event({"day": "2026-12-10", "seal_sha256": "a" * 64}, scen.at(0, 20)))
        step(ev.AUTO_PAUSE_CLEARED, lambda: audit_hooks.auto_pause_cleared("p3", {"red_weeks": 2}, scen.at(8, 4)))
        # osa feeds enable|disable (osa.data.feeds_registry)
        step(ev.FEED_CHANGE, lambda: ev.feed_change("news", "wires", False, "not used", {}, scen.at(8, 5)))
        step(ev.READINESS_RELEASE, lambda: ev.readiness_release({"day": "2026-12-10", "reason": "x"}, scen.at(8, 6)))
        for t in ev.event_types():
            self.assertIn(t, covered, "not covered: " + t)
        for e in rec.ev:
            self.assertTrue(ev.known_type(e.type))
            self.assertTrue(e.epoch > 0 and e.time and e.actor)

    def test_quiet_replay_emits_nothing(self):
        rec = Recorder()
        ev.install(rec)
        with ev.quiet():
            ev.halt("x", scen.at(10, 0))
            ev.journal_event("a", False, {"type": "order", "id": 1}, scen.at(10, 0))
        with audit_hooks.quiet():   # the trading code's own quiet counts too
            audit_hooks.journal_event("a", False, {"type": "order", "id": 1}, scen.at(10, 0))
            ev.halt("x", scen.at(10, 0))
        self.assertEqual(len(rec.ev), 0)
        ev.halt("x", scen.at(10, 0))
        self.assertEqual(len(rec.ev), 1)
        ev.journal_event("a", False, {"type": "refused"}, scen.at(10, 0))
        ev.journal_event("a", False, {"type": "snapshot"}, scen.at(10, 0))
        self.assertEqual(len(rec.ev), 1)
        ev.install(None)
        self.assertNotIn(ev._hook, audit_hooks.listeners)
        ev.halt("x", scen.at(10, 0))
        self.assertEqual(len(rec.ev), 1)

    def test_default_sink_on_a_data_root(self):
        prod_root = scen.scratch("audit_default")
        ev.install_default(prod_root)
        ev.hook_takeover_step("dry_run", {"n": 1}, scen.at(10, 0))
        ev.live_switch_seen("p3", "paper", "test", scen.at(10, 1))
        ev.install(None)
        files = ch.audit_days(prod_root + "/audit")
        self.assertEqual(len(files), 1)
        self.assertTrue(ch.verify_all(prod_root + "/audit").ok)
        self.assertEqual(json_io.read_json(prod_root + "/audit/live_switch_seen.json")[0], {"p3": "paper"})

    def test_sink_write_failure_does_not_stop_trading(self):
        from osa.trading import Session
        base = scen.scratch("audit_fail")
        json_io.atomic_write(base + "/not_a_dir", "x\n")
        s = chain(base + "/not_a_dir/audit", Clock(), base + "/var/alerts.jsonl")
        ev.install(s)
        ses = Session(scen.core("open_momentum"), base + "/day", scen.day())
        self.assertTrue(ses.submit(_buy("AAA"), scen.at(10, 0)).ok)
        f = ses.on_bar("AAA", Bar(scen.at(10, 1), px(10), px(10.1), px(9.9), px(10), 1000))
        self.assertEqual(len(f), 1)
        self.assertEqual(ses.held("AAA"), 100)
        self.assertTrue(ses.submit(_buy("BBB"), scen.at(10, 2)).ok)
        self.assertGreaterEqual(s.failures(), 3)
        self.assertTrue(s.alerted())
        al = json_io.read_jsonl(base + "/var/alerts.jsonl")[0]
        self.assertEqual(sum(1 for a in al if a.get("key") == "audit:write_failed"), 1)
        self.assertEqual(len(json_io.read_jsonl(base + "/day/journal.jsonl")[0]), 3)
        ev.install(None)
        d = scen.scratch("audit_lock") + "/audit"
        s2 = chain(d, Clock(), d + "/../alerts.jsonl")
        s2.emit(event(ev.FILL, "a", 1))
        fd = os.open(d + "/2026-12-11.jsonl", os.O_RDWR)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            t0 = time.monotonic()
            s2.emit(event(ev.FILL, "a", 2))
            self.assertLess(time.monotonic() - t0, 1.0)
            self.assertEqual(s2.failures(), 1)
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)
        s2.emit(event(ev.FILL, "a", 3))
        self.assertEqual(s2.failures(), 1)
        self.assertFalse(s2.alerted())
        self.assertTrue(ch.verify_all(d).ok)
        self.assertEqual(ch.verify_all(d).records, 2)


if __name__ == "__main__":
    unittest.main()
