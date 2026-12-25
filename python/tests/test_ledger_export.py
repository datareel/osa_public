# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The stock project's trade ledgers written from osa_prod's journals (file contract 39). A hand-built journal day (a long
round trip filled in two parts, a short covered by a day-end fill with no order, two cancels) is turned into ledger
lines and read back the two ways the ledger is read: OTT's `ott compare` reader (copied below: placed
intent.client_order_id / ticker / side; status client_order_id / filled_qty (cumulative) / filled_price; BUY / COVER /
BUY_TO_COVER add shares) and the twin's own baseline (old_osa_ledger.old_osa_round_trips). Both must give the
journal's realized result, and the lines must have the stock project's keys in its order."""
import collections
import json
import os
import unittest

from osa.core import json_io
from osa.cores.old_osa_ledger import old_osa_round_trips
from osa.manager import ledger_export as le
from tests import scen


def ott_compare_net(text):
    """OTT's compare reader, as it reads the ledger."""
    orders, fills = {}, []
    for line in text.splitlines():
        j = json.loads(line)
        ev = j.get("event", "")
        if ev == "placed":
            it = j["intent"]
            oid = it.get("client_order_id", "")
            if oid:
                orders[oid] = {"symbol": it.get("ticker", ""), "side": it.get("side", ""), "cum": 0.0, "avg": 0.0}
        elif ev == "status":
            o = orders.get(j.get("client_order_id", ""))
            if o is None:
                continue
            cum = j["filled_qty"] if isinstance(j.get("filled_qty"), (int, float)) else 0
            avg = j["filled_price"] if isinstance(j.get("filled_price"), (int, float)) else 0
            if cum <= o["cum"] + 1e-12 or not avg > 0:
                continue
            dq = cum - o["cum"]
            px = (cum * avg - o["cum"] * o["avg"]) / dq
            buy = o["side"] in ("BUY", "COVER", "BUY_TO_COVER")
            fills.append((o["symbol"], dq if buy else -dq, px if px > 0 else avg))
            o["cum"], o["avg"] = cum, avg
    book = collections.defaultdict(lambda: [0.0, 0.0])
    net = 0.0
    for sym, q, price in fills:
        p = book[sym]
        if abs(p[0]) > 1e-9 and (p[0] > 0) != (q > 0):
            n = min(abs(q), abs(p[0]))
            net += (price - p[1]) * n * (1 if p[0] > 0 else -1)
            p[0] += n if q > 0 else -n
            q += -n if q > 0 else n
            if abs(p[0]) < 1e-9:
                p[0], p[1] = 0.0, 0.0
        if abs(q) > 1e-9:
            was = abs(p[0])
            p[1] = (p[1] * was + price * abs(q)) / (was + abs(q))
            p[0] += q
    return net


def keys_of(line):
    j = json.loads(line, object_pairs_hook=collections.OrderedDict)
    out = []
    for k, v in j.items():
        out.append(k)
        if isinstance(v, dict):
            out += [k + "." + k2 for k2 in v]
    return out


def rec(**kw):
    return kw


DAY = "2026-12-11"
# realized: long AAA 300 bought 100 @ 2.70 + 200 @ 2.73 (816.00), sold 300 @ 2.90 (870.00) = +54.00;
# short BBB 100 @ 9.51, covered 100 @ 9.41 at the day end = +10.00; CCC entry cancelled unfilled
JOURNAL = [
    rec(type="order", id=1, symbol="AAA", side="BUY", otype="LIMIT", qty=300, limit=27300, stop=0, purpose="entry",
        time="2026-12-11T09:35:11"),
    rec(type="fill", id=1, symbol="AAA", side="BUY", qty=100, price=27000, purpose="entry", time="2026-12-11T09:36:00"),
    rec(type="fill", id=1, symbol="AAA", side="BUY", qty=200, price=27300, purpose="entry", time="2026-12-11T09:37:00"),
    rec(type="order", id=2, symbol="AAA", side="SELL", otype="LIMIT", qty=300, limit=29000, stop=0, purpose="target",
        time="2026-12-11T09:37:01"),
    rec(type="fill", id=2, symbol="AAA", side="SELL", qty=300, price=29000, purpose="target", time="2026-12-11T10:10:00"),
    rec(type="order", id=3, symbol="BBB", side="SHORT", otype="LIMIT", qty=100, limit=95100, stop=0, purpose="entry",
        time="2026-12-11T09:40:00"),
    rec(type="fill", id=3, symbol="BBB", side="SHORT", qty=100, price=95100, purpose="entry", time="2026-12-11T09:41:00"),
    rec(type="order", id=4, symbol="BBB", side="COVER", otype="STOP", qty=100, limit=0, stop=98000, purpose="stop",
        time="2026-12-11T09:41:01"),
    rec(type="cancel", id=4, time="2026-12-11T15:55:00"),
    rec(type="fill", id=0, symbol="BBB", side="COVER", qty=100, price=94100, purpose="flatten", time="2026-12-11T15:55:01"),
    rec(type="order", id=5, symbol="CCC", side="BUY", otype="LIMIT", qty=50, limit=50000, stop=0, purpose="entry",
        time="2026-12-11T11:00:00"),
    rec(type="cancel", id=5, time="2026-12-11T11:30:00"),
    rec(type="cancel", id=5, time="2026-12-11T11:31:00"),   # a second cancel of a done order: no line
]
REALIZED = 64.0


class LedgerExport(unittest.TestCase):
    def write_day(self, name):
        d = scen.scratch(name)
        jp = os.path.join(d, "journal.jsonl")
        for r in JOURNAL:
            json_io.append_jsonl(jp, r)
        return d, jp

    def test_day_reads_the_same_in_ott_compare_and_the_baseline(self):
        d, jp = self.write_day("ledger_day")
        root = os.path.join(d, "out")
        folder = "cores/open_momentum/trading/webull/virtual"   # no-feeds-ok: the ledger folder (a file path)
        self.assertEqual(le.write_ledger(jp, root, folder, DAY), (True, ""))
        dd = os.path.join(root, folder)
        main = json_io.read_text(os.path.join(dd, DAY + ".jsonl"))
        shorts = json_io.read_text(os.path.join(dd, DAY + "_short.jsonl"))
        self.assertTrue(main and shorts)
        self.assertAlmostEqual(ott_compare_net(main) + ott_compare_net(shorts), REALIZED, delta=0.01)
        base, trips = 0.0, 0
        for f in (DAY + ".jsonl", DAY + "_short.jsonl"):
            for r in old_osa_round_trips(os.path.join(dd, f), "open_momentum", "", DAY):
                base += r.pnl
                trips += 1
        self.assertAlmostEqual(base, REALIZED, delta=0.01)
        self.assertEqual(trips, 2)
        # an unchanged journal: the files are not rewritten
        t0 = os.stat(os.path.join(dd, DAY + ".jsonl")).st_mtime_ns
        os.utime(os.path.join(dd, DAY + ".jsonl"), ns=(1, 1))
        self.assertTrue(le.write_ledger(jp, root, folder, DAY)[0])
        self.assertEqual(os.stat(os.path.join(dd, DAY + ".jsonl")).st_mtime_ns, 1)
        self.assertNotEqual(t0, 1)

    def test_lines(self):
        t = le.ledger_from_journal(JOURNAL, DAY)
        m, s = t.main.splitlines(), t.shorts.splitlines()
        # long: placed b1, partial, filled, placed xt2, filled, placed CCC, cancelled; short: placed, filled,
        # placed stop, cancelled, MARKET placed, filled
        self.assertEqual(len(m), 7)
        self.assertEqual(len(s), 6)
        self.assertEqual((t.placed, t.status), (6, 7))
        placed = ('{"time": "2026-12-11T09:35:11", "event": "placed", "intent": {"ticker": "AAA", "leg": "b", "side": "BUY", '
                  '"order_type": "LIMIT", "quantity": 300, "client_order_id": "osa261211AAAb1", "limit_price": 2.73, '
                  '"stop_price": null, "combo_type": "NORMAL", "combo_id": "", "purpose": "entry", "session": "CORE"}, '
                  '"order_id": "VIRT-osa261211AAAb1"}')
        self.assertEqual(m[0], placed)
        self.assertEqual(m[1], '{"time": "2026-12-11T09:36:00", "event": "status", "client_order_id": "osa261211AAAb1", '
                               '"ticker": "AAA", "status": "PARTIAL_FILLED", "filled_qty": 100.0, "filled_price": 2.7, '
                               '"order_id": "VIRT-osa261211AAAb1"}')
        self.assertIn('"filled_qty": 300.0, "filled_price": 2.72', m[2])   # the cumulative average, Python's text
        self.assertIn('"status": "CANCELLED", "filled_qty": 0.0, "filled_price": null', m[6])
        self.assertEqual(keys_of(m[1]), ["time", "event", "client_order_id", "ticker", "status", "filled_qty",
                                         "filled_price", "order_id"])
        self.assertEqual(keys_of(m[0]), ["time", "event", "intent", "intent.ticker", "intent.leg", "intent.side",
                                         "intent.order_type", "intent.quantity", "intent.client_order_id",
                                         "intent.limit_price", "intent.stop_price", "intent.combo_type", "intent.combo_id",
                                         "intent.purpose", "intent.session", "order_id"])
        # the short ledger: "side": "short" after the order id on placed lines, after the ticker on status lines
        self.assertTrue(s[0].endswith('"order_id": "VIRT-osa261211BBBb3", "side": "short"}'))
        self.assertIn('"side": "SHORT"', s[0])
        self.assertEqual(keys_of(s[1])[:5], ["time", "event", "client_order_id", "ticker", "side"])
        self.assertIn('"leg": "sxs", "side": "BUY", "order_type": "STOP_LOSS"', s[2])   # a cover is a BUY
        self.assertIn('"stop_price": 9.8', s[2])
        self.assertIn('"order_type": "MARKET"', s[4])
        self.assertIn('"client_order_id": "osa261211BBBe1"', s[4])
        self.assertIn('"leg": "sf"', s[4])
        self.assertIn('"status": "FILLED", "filled_qty": 100.0, "filled_price": 9.41', s[5])

    def test_pyf_is_pythons_text(self):
        self.assertEqual(le.pyf(367), "367.0")
        self.assertEqual(le.pyf(2.7), "2.7")
        self.assertEqual(le.pyf(1e-05), "1e-05")
        self.assertEqual(le.pyf(1e16), "1e+16")
        self.assertEqual(le.pyf(float("nan")), "null")

    def test_one_writer_per_folder(self):
        cores = {n: scen.core(n) for n in os.listdir(os.path.join(scen.REPO, "cores"))
                 if os.path.isfile(os.path.join(scen.REPO, "cores", n, "core.json"))}
        f, notes = le.ledger_folders(cores, "public")
        self.assertEqual(f["public"], le.PAPER)
        self.assertEqual(f["open_momentum"], "cores/open_momentum" + le.VIRTUAL)
        self.assertEqual(f["short_bias"], "cores/short_bias" + le.VIRTUAL)
        self.assertEqual(f["ai_alt"], "cores/ai_alt_trader" + le.VIRTUAL)   # the disabled api-backend stub keeps its osa_core
        self.assertEqual(len(f), 4)   # the _simple twins, the osa_core "" cores and the hold cores write none
        self.assertIn("open_momentum_simple: cores/open_momentum" + le.VIRTUAL + " is written by open_momentum", notes)
        self.assertTrue(any(n.startswith('ai_trader: osa_core ""') for n in notes))
        self.assertFalse(any(n.startswith(("tam_", "fam_")) for n in notes))

    def test_write_outside_the_data_folder_is_refused(self):
        d, jp = self.write_day("ledger_refuse")
        ok, why = le.write_ledger(jp, "/proc/osa_not_allowed", "x", DAY)
        self.assertFalse(ok)
        self.assertTrue(why)


if __name__ == "__main__":
    unittest.main()
