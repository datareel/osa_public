# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""Manual orders for a virtual core: sell all or part of a position, cancel a working entry, buy, flatten, through the
core's executor and the session's risk gate. Hand-built days, the repo's open_momentum core."""
import os
import unittest

from osa.calendar import market as cal
from osa.core.json_io import atomic_write, read_json
from osa.core.types import px
from osa.cores.manual_orders import answer_manual_request, manual_request_files
from osa.cores.runner import DayRunner, make_strategy

from . import scen
from .scen import Source, core, decisions, fills, scratch


def req(action, symbol, **extra):
    r = {"schema": "manual_order/1", "id": "20261211T100000-ab12", "core": "open_momentum", "created": "",
         "action": action, "symbol": symbol, "limit": None, "target": None, "note": "test"}
    r.update(extra)
    return r


def m_of(hh, mm):
    return hh * 60 + mm


class Day:
    """A day run minute by minute with manual requests at given minutes (as the manager does)."""

    def __init__(self):
        self.src = Source()
        self.manual = {}
        self.results = []

    def run(self, name, out):
        cfg = core(name)
        cfg.trade.confirm_entry = False
        st = make_strategy(cfg, self.src, scen.day(), out, "")
        run = DayRunner(cfg, scen.day(), out, st, None, True)
        by_min = {}
        for s in self.src.symbols(scen.day()):
            for b in self.src.bars(s, scen.day()):
                by_min.setdefault(b.t, []).append((s, b))
        plan = self.src.plan(scen.day())
        nxt = 0
        for m in range(240, 1200):
            for r in self.manual.get(m, []):
                self.results.append(run.manual(m, r))
            start = cal.from_et(scen.day(), m)
            rows = []
            while nxt < len(plan) and plan[nxt].time <= start + 60:
                rows.append(plan[nxt])
                nxt += 1
            run.minute(m, by_min.get(start, []), rows)
        return run.finish()


def entry_day(d, sym):
    d.src.row(9, 59, 30, sym, 10.00, 9.50, 11.00, 12.00)
    d.src.flat(sym, m_of(9, 35), m_of(10, 0), 10.20)
    d.src.bar(sym, 10, 1, 10.05, 10.05, 9.98, 10.00)   # BUY 500 @ 10.00


class ManualOrders(unittest.TestCase):
    def test_sell_all_no_rebuy_no_orphan_stop(self):
        d = Day()
        entry_day(d, "MAN")
        d.src.flat("MAN", m_of(10, 2), m_of(10, 4), 10.20)
        d.src.flat("MAN", m_of(10, 5), m_of(10, 29), 10.30)
        d.src.row(10, 29, 30, "MAN", 10.00, 9.50, 11.00, 12.00)
        d.src.flat("MAN", m_of(10, 30), m_of(10, 40), 10.00)
        d.src.flat("MAN", m_of(10, 41), m_of(15, 59), 9.40)
        d.manual[m_of(10, 5)] = [req("sell", "MAN")]
        out = scratch("man_all")
        s = d.run("open_momentum", out)
        self.assertEqual([r["status"] for r in d.results], ["placed"])
        self.assertEqual(fills(out), ["BUY 500@10.0 b1", "SELL 500@10.3 manual"])
        self.assertEqual(s.realized, px(150.0))
        self.assertEqual([r["source"] for r in decisions(out, "manual")], ["manual"])

    def test_partial_sell_keeps_exits_for_the_rest(self):
        d = Day()
        entry_day(d, "PART")
        d.src.flat("PART", m_of(10, 2), m_of(10, 4), 10.20)
        d.src.flat("PART", m_of(10, 5), m_of(10, 9), 10.30)
        d.src.bar("PART", 10, 10, 9.60, 9.60, 9.40, 9.45)
        d.src.flat("PART", m_of(10, 11), m_of(15, 59), 9.45)
        d.manual[m_of(10, 5)] = [req("sell", "PART", shares=200)]
        out = scratch("man_part")
        s = d.run("open_momentum", out)
        self.assertEqual(fills(out), ["BUY 500@10.0 b1", "SELL 200@10.3 manual", "SELL 300@9.5 sl"])
        self.assertEqual(s.realized, px(-90.0))

    def test_cancel_working_entry_no_replace(self):
        d = Day()
        d.src.row(9, 59, 30, "CXL", 10.00, 9.50, 11.00, 12.00)
        d.src.flat("CXL", m_of(9, 35), m_of(10, 9), 10.20)
        d.src.bar("CXL", 10, 10, 10.05, 10.05, 9.95, 10.00)
        d.src.row(10, 19, 30, "CXL", 10.00, 9.50, 11.00, 12.00)
        d.src.flat("CXL", m_of(10, 11), m_of(15, 59), 9.98)
        d.manual[m_of(10, 3)] = [req("cancel", "CXL")]
        out = scratch("man_cxl")
        d.run("open_momentum", out)
        self.assertEqual([r["status"] for r in d.results], ["done"])
        self.assertEqual(fills(out), [])

    def test_buy_with_stop_and_target(self):
        d = Day()
        d.src.flat("MBUY", m_of(9, 35), m_of(10, 0), 5.05)
        d.src.bar("MBUY", 10, 1, 5.02, 5.02, 4.99, 5.00)
        d.src.bar("MBUY", 10, 2, 5.20, 5.55, 5.20, 5.50)
        d.src.flat("MBUY", m_of(10, 3), m_of(15, 59), 5.50)
        d.manual[m_of(10, 0)] = [req("buy", "MBUY", shares=100, limit=5.00, stop=4.80, target=5.50)]
        out = scratch("man_buy")
        s = d.run("open_momentum", out)
        self.assertEqual(fills(out), ["BUY 100@5.0 manual", "SELL 100@5.5 t1"])
        self.assertEqual(s.realized, px(50.0))

    def test_plan_row_refused_on_a_held_position(self):
        d = Day()
        d.src.flat("ONE", m_of(9, 35), m_of(10, 0), 5.05)
        d.src.bar("ONE", 10, 1, 5.02, 5.02, 4.99, 5.00)
        d.src.flat("ONE", m_of(10, 2), m_of(15, 59), 5.01)
        d.src.row(10, 4, 30, "ONE", 5.00, 4.80, 5.60, 6.00)
        d.manual[m_of(10, 0)] = [req("buy", "ONE", shares=100, limit=5.00, stop=4.50)]
        out = scratch("man_one")
        d.run("open_momentum", out)
        f = fills(out)
        self.assertEqual(f[0], "BUY 100@5.0 manual")
        self.assertEqual([x for x in f if x.startswith("BUY")], ["BUY 100@5.0 manual"])
        text = ""
        for base, _, names in os.walk(out):
            for n in names:
                with open(os.path.join(base, n), encoding="utf-8") as fh:
                    text += fh.read()
        self.assertIn("one entry per position: ONE is already held", text)

    def test_flatten_all(self):
        d = Day()
        entry_day(d, "HLD")
        d.src.flat("HLD", m_of(10, 2), m_of(15, 59), 10.10)
        d.src.row(9, 59, 30, "WRK", 20.00, 19.00, 22.00, 24.00)
        d.src.flat("WRK", m_of(9, 35), m_of(10, 9), 20.50)
        d.src.flat("WRK", m_of(10, 10), m_of(15, 59), 19.90)
        d.manual[m_of(10, 5)] = [req("flatten", "")]
        out = scratch("man_flat")
        s = d.run("open_momentum", out)
        self.assertEqual(fills(out), ["BUY 500@10.0 b1", "SELL 500@10.1 manual"])
        self.assertEqual(s.realized, px(50.0))

    def test_refusals(self):
        d = Day()
        d.src.flat("NOP", m_of(9, 35), m_of(15, 59), 10.00)
        stale = req("sell", "NOP", created="2026-12-11T09:00:00")
        d.manual[m_of(10, 0)] = [req("sell", "NOP"), req("buy", "NOP", shares=10, limit=10.0),
                                 req("buy", "NOP", shares=10, dollars=100.0, stop=9.0), {"schema": "x"}, stale]
        out = scratch("man_ref")
        d.run("open_momentum", out)
        self.assertEqual([r["status"] for r in d.results], ["refused", "error", "error", "error", "refused"])
        self.assertIn("stale", d.results[4]["reason"])
        self.assertEqual(fills(out), [])

    def test_cover_short(self):
        d = Day()
        d.src.flat("SHM", m_of(9, 30), m_of(9, 35), 9.80)
        d.src.short_row(9, 36, 0, "SHM", 10.00, 10.50, 9.00, 0, 60)
        d.src.bar("SHM", 9, 36, 9.90, 10.05, 9.88, 10.00)
        d.src.flat("SHM", m_of(9, 37), m_of(10, 30), 9.80)
        d.src.flat("SHM", m_of(10, 31), m_of(15, 59), 10.60)
        d.manual[m_of(10, 0)] = [req("sell", "SHM")]
        out = scratch("man_short")
        s = d.run("short_bias", out)
        self.assertEqual(fills(out), ["SHORT 500@10.0 s1", "COVER 500@9.8 manual"])
        self.assertEqual(s.realized, px(100.0))

    def test_request_files_and_answer(self):
        d = scratch("man_files")
        rq = os.path.join(d, "manual", "requests")
        atomic_write(os.path.join(rq, "20261211T100200-0002.json"), "{}")
        atomic_write(os.path.join(rq, "20261211T100100-0001.json"), "{}")
        atomic_write(os.path.join(rq, ".20261211T100300-0003.json.tmp"), "{}")
        f = manual_request_files(d)
        self.assertEqual(len(f), 2)
        self.assertIn("0001", f[0])
        self.assertTrue(answer_manual_request(d, f[0], {"id": "x"}, {"status": "done"}))
        self.assertFalse(os.path.exists(f[0]))
        done, _ = read_json(os.path.join(d, "manual", "done", "20261211T100100-0001.json"))
        self.assertEqual(done["result"]["status"], "done")


if __name__ == "__main__":
    unittest.main()
