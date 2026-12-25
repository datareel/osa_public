# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""trade_memory on the hold cores: the hold record, the lookup without look-ahead, and SHADOW ONLY (the same orders
and fills as a core with no memory, the lookup logged, each close recorded once). Synthetic data only."""
import unittest

from osa.calendar import market as cal
from osa.core.json_io import read_jsonl
from osa.core.types import px
from osa.cores.trade_memory import TradeMemory, TradeRecord, score_band
from osa.settings.settings import load_core_config

from .scen import scratch
from .test_hold import AT, D, World, plan_json, repo_core


class MemWorld(World):
    def __init__(self, n, core_name, mem, edit=None):
        self.mem = mem
        super().__init__(n, core_name, edit)

    def restart(self):
        super().restart()
        if self.mem is not None:
            self.mgr.set_trade_memory(self.mem, lambda day: "bull")

    def events(self):
        return ["%s %s %d %s %s" % (r["type"], r.get("side", ""), r.get("qty", 0), r.get("leg", ""), r["time"])
                for r in self.journal_recs() if r.get("type") in ("fill", "order", "refused")]

    def decisions(self):
        return read_jsonl(self.prod_root + "/cores/h/hold/decisions.jsonl")[0]


def aaa(src):
    """TAM AAA as test_hold's golden book, with the model's rating BUY and score 72 (no time stop): +85.99, closed
    "stop 50.03 hit"."""
    p = plan_json("tam-AAA", "AAA", "2026-12-07T20:30:00-05:00", 50.00, 45.00,
                  [(55.00, 1.0 / 3), (60.00, 0.5), (70.00, 1.0)], "2026-12-11T16:00:00-05:00",
                  "2027-06-01T16:00:00-04:00", score=72)
    p["rating"] = "BUY"
    src.add(p)
    for d, b in (("2026-12-07", (50.00, 50.80, 49.90, 50.50)), ("2026-12-08", (50.80, 51.00, 49.80, 50.20)),
                 ("2026-12-09", (51.00, 53.00, 50.50, 52.00)), ("2026-12-10", (53.00, 55.50, 52.80, 55.20)),
                 ("2026-12-11", (54.00, 54.50, 49.00, 49.50))):
        src.bar("AAA", d, *b)


def hold_rec(day, pid, pnl, r, model="tam_rules"):
    """A closed hold record (tam_rules, rating buy, entry 50.00 -> 50up)."""
    t = TradeRecord(core="other", model=model, day=day, symbol="S" + pid, plan_id=pid, setup="buy",
                    entry_bucket="open", price_band="50up", gap_bucket="unknown", rvol_bucket="unknown", news="unknown",
                    regime="bull", score_band="70_80", entry_day="2026-11-20", exit_reason="stop 45.00 hit",
                    hold_days=5)
    t.closed = cal.from_et(D(day), 960)
    t.entered = t.closed - 5 * 86400
    t.pnl, t.r_mult = pnl, r
    return t


class HoldMemory(unittest.TestCase):
    def test_hold_record_round_trip(self):
        h = hold_rec("2026-12-09", "tam-ABC-1", 123.45, 0.8)
        j = h.to_json()
        self.assertEqual((j["plan_id"], j["hold_days"], j["score_band"], j["exit_reason"]),
                         ("tam-ABC-1", 5, "70_80", "stop 45.00 hit"))
        self.assertEqual(j["id"], h.id())
        self.assertIn("|tam-ABC-1", h.id())
        b = TradeRecord.from_json(j)
        self.assertTrue(b.is_hold())
        self.assertEqual((b.plan_id, b.hold_days, b.entry_day, b.side), (h.plan_id, 5, "2026-11-20", "long"))
        self.assertEqual(b.to_json(), j)
        d = TradeRecord(**vars(h))
        d.plan_id = ""
        dj = d.to_json()
        for k in ("plan_id", "hold_days", "score_band", "entry_day", "exit_reason", "side"):
            self.assertNotIn(k, dj)
        o = TradeRecord.from_json({"id": "c|2026-12-01|X|1", "core": "c", "model": "sip_rules", "day": "2026-12-01",
                                   "symbol": "X", "closed": 1})
        self.assertFalse(o.is_hold())
        self.assertEqual((o.hold_days, o.score_band, o.entry_day, o.exit_reason, o.side),
                         (-1, "unknown", "unknown", "unknown", "long"))
        self.assertEqual(o.id(), "c|2026-12-01|X|1")
        self.assertEqual([score_band(x) for x in (0, 55, 72.5, 95)], ["unknown", "50_60", "70_80", "90up"])

    def test_hold_lookup_no_look_ahead(self):
        m = TradeMemory(scratch("hm_lookahead") + "/t.jsonl")
        for day, pid in (("2026-12-09", "p1"), ("2026-12-10", "p3"), ("2026-12-11", "p4"), ("2025-01-02", "p5")):
            m.add(hold_rec(day, pid, -100, -1))
        m.add(hold_rec("2026-12-09", "p2", 50, 0.5))
        day = hold_rec("2026-12-09", "x", -100, -1)
        day.plan_id = ""
        m.add(day)   # a day trade with the same key values
        q = hold_rec("2026-12-10", "q", 0, 0)
        keys = ["model", "setup", "price_band"]
        s = m.lookup(q, keys, D("2026-12-10"), 365)
        self.assertEqual((s.n, s.wins), (2, 1))
        self.assertEqual(m.lookup(q, keys, D("2026-12-12"), 365).n, 4)
        dq = TradeRecord(**vars(q))
        dq.plan_id = ""
        self.assertEqual(m.lookup(dq, keys, D("2026-12-12"), 365).n, 1)   # the day trade only
        fq = TradeRecord(**vars(q))
        fq.model = "fam_rules"
        self.assertEqual(m.lookup(fq, keys, D("2026-12-12"), 365).n, 0)

    def test_shadow_never_changes_an_order_on_hold_cores(self):
        """12 losing TAM holds closed 12/05 (and one 12/08: not seen) make AAA's lookup poor; the same orders and fills
        as a core with no memory; AAA's own close is recorded once (85.99, R 85.99 / 250)."""
        m = TradeMemory(scratch("hm_shadow_store") + "/t.jsonl")
        for i in range(12):
            m.add(hold_rec("2026-12-05", "loser%d" % i, -200, -1))
        m.add(hold_rec("2026-12-08", "sameday", -200, -1))
        plain = MemWorld("hm_plain", "tam_public", None)
        mem = MemWorld("hm_mem", "tam_public", m)
        aaa(plain.src)
        aaa(mem.src)
        for d in ("2026-12-08", "2026-12-09", "2026-12-10", "2026-12-11"):
            plain.day(d)
            mem.day(d)
        self.assertNotEqual(plain.events(), [])
        self.assertEqual(plain.events(), mem.events())
        self.assertEqual(mem.book().realized(), px(85.99))
        self.assertEqual(plain.decisions(), [])
        md = mem.decisions()
        self.assertEqual(len(md), 1)
        r = md[0]
        self.assertEqual((r["type"], r["plan_id"], r["day"], r["verdict"], r["action"], r["applied"], r["mode"]),
                         ("memory", "tam-AAA", "2026-12-08", "poor", "skip", False, "shadow"))
        self.assertEqual(r["stats"]["matches"], 12)
        self.assertEqual(r["keys"], {"setup": "buy", "price_band": "50up", "model": "tam_rules"})
        st = mem.core().status(AT("2026-12-11", 17, 0))
        self.assertEqual((st["memory"]["applied"], st["memory"]["recorded"]), (0, 1))
        self.assertNotIn("memory", plain.core().status(AT("2026-12-11", 17, 0)))
        rec = [x for x in m.records() if x.plan_id == "tam-AAA"]
        self.assertEqual(len(rec), 1)
        a = rec[0]
        self.assertEqual((a.core, a.model, a.day, a.entry_day, a.setup, a.price_band, a.score_band, a.regime),
                         ("h", "tam_rules", "2026-12-11", "2026-12-08", "buy", "50up", "70_80", "bull"))
        self.assertEqual((a.hold_days, a.exit_reason, a.source), (3, "stop 50.03 hit", "osa"))
        self.assertAlmostEqual(a.pnl, 85.99)
        self.assertAlmostEqual(a.r_mult, 85.99 / 250.0)
        n = len(m.records())
        mem.day("2026-12-14")
        self.assertEqual(len(m.records()), n)

    def test_hold_core_without_a_block_is_off(self):
        m = TradeMemory(scratch("hm_off_store") + "/t.jsonl")
        w = MemWorld("hm_off", "tam_public", m, lambda j: j.pop("memory"))
        aaa(w.src)
        for d in ("2026-12-08", "2026-12-09", "2026-12-10", "2026-12-11"):
            w.day(d)
        self.assertEqual((w.decisions(), m.records()), ([], []))

    def test_settings_accept_memory_on_hold_cores(self):
        for name in ("tam_public", "fam_public"):
            j = repo_core(name)
            c, e = load_core_config(j)
            self.assertEqual((c.memory.enabled, c.memory.mode, c.memory.keys[0], len(c.memory.keys)),
                             (True, "shadow", "model", 3))
            k = repo_core(name)
            k["memory"]["mode"] = "enforce"
            c, e = load_core_config(k)
            self.assertIsNone(c)
            self.assertIn("shadow only", e[0])
            off = repo_core(name)
            del off["memory"]
            self.assertFalse(load_core_config(off)[0].memory.enabled)   # opt in
            sb = repo_core(name)
            sb["memory"]["keys"] = ["score_band", "regime"]
            self.assertIsNotNone(load_core_config(sb)[0])
        ai = repo_core("tam_ai")
        ai["memory"] = {"mode": "shadow"}
        self.assertIsNotNone(load_core_config(ai)[0])   # accepted, inert
        ai["memory"]["mode"] = "enforce"
        self.assertIsNone(load_core_config(ai)[0])
        at = repo_core("ai_trader")
        at["memory"] = {"mode": "shadow"}
        self.assertIsNone(load_core_config(at)[0])   # ai_trader: none
        for name in ("open_momentum", "public", "short_bias"):
            c, _ = load_core_config(repo_core(name))
            self.assertEqual((c.memory.enabled, c.memory.mode), (True, "shadow"))
        sb = repo_core("short_bias")
        sb["memory"]["mode"] = "enforce"
        self.assertIsNone(load_core_config(sb)[0])


if __name__ == "__main__":
    unittest.main()
