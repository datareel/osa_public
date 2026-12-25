# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The trade report: the schedule over the journals, each fill sent once through the cursor, nothing twice after a
restart, the first run seeds instead of sending, a failed send keeps the cursor, the closes and their P/L. A fake
sender only: nothing here sends anything."""
import io
import os
import unittest

from osa.calendar import market as cal
from osa.core import json_io
from osa.core.types import px
from osa.report.trade_report import TradeReportOptions, decide_trade_report, run_trade_report
from tests.scen import scratch


def at(y, m, d, hh, mm):
    return cal.from_et(cal.Date(y, m, d), hh * 60 + mm)


def tue(hh, mm):
    return at(2026, 12, 15, hh, mm)


class FakeSender:
    def __init__(self, push_rc=0, mail_rc=0):
        self.push_rc, self.mail_rc = push_rc, mail_rc
        self.sent = []

    def push(self, text):
        self.sent.append(("push", "", text))
        return self.push_rc

    def mail(self, subject, body):
        self.sent.append(("mail", subject, body))
        return self.mail_rc


def fill(i, sym, side, qty, price, t, purpose):
    return {"type": "fill", "id": i, "symbol": sym, "side": side, "qty": qty, "price": px(price), "t": t,
            "purpose": purpose, "tag": "", "time": cal.et_iso(t)}


def core(prod_root, name, mode):
    d = prod_root + "/cores/" + name
    json_io.atomic_write(d + "/core.json", json_io.dumps({"name": name, "run_mode": mode}) + "\n")
    return d


def run(prod_root, now, s, send=True, force=False):
    out = io.StringIO()
    rc = run_trade_report(TradeReportOptions(prod_root, now, send, force), s, out)
    return rc, out.getvalue()


def pushes(s):
    return sum(1 for k, _, _ in s.sent if k == "push")


class TradeReport(unittest.TestCase):
    def test_schedule(self):
        d = decide_trade_report(tue(4, 0))
        self.assertTrue(d.trading)
        self.assertEqual(d.slot_key, "2026-12-15 04:00")
        self.assertEqual(decide_trade_report(tue(4, 9)).slot, 240)
        self.assertEqual(decide_trade_report(tue(4, 10)).slot, -1)
        self.assertEqual(decide_trade_report(tue(8, 45)).slot, 8 * 60 + 45)
        self.assertEqual(decide_trade_report(tue(10, 45)).slot, -1)
        self.assertEqual(decide_trade_report(tue(16, 0)).window, "the close")
        self.assertFalse(decide_trade_report(tue(16, 30)).scheduled_period)
        early = decide_trade_report(at(2026, 11, 27, 13, 0))
        self.assertEqual((early.close, early.slot), (780, 780))
        self.assertEqual(decide_trade_report(at(2026, 11, 27, 14, 0)).slot, -1)
        self.assertFalse(decide_trade_report(at(2026, 12, 25, 10, 30)).trading)
        self.assertFalse(decide_trade_report(at(2026, 12, 19, 10, 30)).trading)

    def test_scheduled_slot_sends_once_with_fills_and_closes(self):
        prod_root = scratch("tr_slot")
        j = core(prod_root, "alpha", "virtual") + "/2026-12-15/journal.jsonl"
        json_io.append_jsonl(j, fill(1, "ABC", "BUY", 100, 1.00, tue(9, 40), "entry"))
        json_io.append_jsonl(j, fill(2, "ABC", "SELL", 100, 1.10, tue(10, 5), "target"))
        json_io.append_jsonl(j, fill(3, "XYZ", "BUY", 50, 2.00, tue(10, 20), "entry"))
        s = FakeSender()
        self.assertEqual(run(prod_root, tue(10, 31), s)[0], 0)
        self.assertEqual(len(s.sent), 2)
        self.assertEqual(s.sent[0][0], "mail")
        self.assertTrue(s.sent[0][1].startswith("OSA trades 2026-12-15 10:31 ET"))
        push = s.sent[1][2]
        self.assertTrue(push.startswith("OSA 12-15 10:31: alpha VIRTUAL 3 fills, 1 closed 1W/0L, P/L real +$10.00, 1 open"), push)
        self.assertIn("LIVE no trades", push)
        self.assertIn("XYZ     long  50", s.sent[0][2])
        self.assertEqual(run(prod_root, tue(10, 35), s)[0], 0)
        self.assertEqual(len(s.sent), 2)
        json_io.append_jsonl(j, fill(4, "XYZ", "SELL", 50, 1.90, tue(10, 50), "stop"))
        self.assertEqual(run(prod_root, tue(10, 55), s)[0], 0)
        self.assertEqual(len(s.sent), 2)
        self.assertEqual(run(prod_root, tue(11, 0), s)[0], 0)
        self.assertEqual(pushes(s), 2)
        self.assertIn("4 fills, 2 closed 1W/1L, P/L real +$5.00, 0 open", s.sent[-1][2])

    def test_after_hours_fill_sent_once_and_never_again_after_a_restart(self):
        prod_root = scratch("tr_after")
        j = core(prod_root, "beta", "paper") + "/2026-12-15/journal.jsonl"
        json_io.append_jsonl(j, fill(1, "ABC", "BUY", 10, 5.00, tue(9, 45), "entry"))
        s = FakeSender()
        self.assertEqual(run(prod_root, tue(16, 0), s)[0], 0)
        self.assertEqual(pushes(s), 1)
        json_io.append_jsonl(j, fill(2, "ABC", "SELL", 10, 5.50, tue(17, 2), "exit"))
        self.assertEqual(run(prod_root, tue(17, 5), s)[0], 0)
        self.assertEqual(pushes(s), 2)
        self.assertTrue(s.sent[-1][2].startswith("OSA 12-15 17:05 trade: beta PAPER 2 fills, 1 closed 1W/0L, P/L real +$5.00"))
        self.assertIn("*", s.sent[-2][2])
        self.assertEqual(run(prod_root, tue(17, 10), s)[0], 0)
        self.assertEqual(pushes(s), 2)
        recs = json_io.read_jsonl(j)[0]
        os.remove(j)
        for r in recs:
            json_io.append_jsonl(j, r)
        self.assertEqual(run(prod_root, tue(17, 15), s)[0], 0)
        self.assertEqual(pushes(s), 2)
        s2 = FakeSender()
        self.assertEqual(run(prod_root, tue(18, 0), s2)[0], 0)
        self.assertEqual(s2.sent, [])

    def test_first_run_outside_a_slot_seeds_and_sends_nothing(self):
        prod_root = scratch("tr_seed")
        j = core(prod_root, "gamma", "virtual") + "/2026-12-15/journal.jsonl"
        json_io.append_jsonl(j, fill(1, "ABC", "BUY", 10, 5.00, tue(9, 45), "entry"))
        s = FakeSender()
        rc, out = run(prod_root, tue(18, 0), s)
        self.assertEqual(rc, 0)
        self.assertIn("first run", out)
        self.assertEqual(s.sent, [])
        self.assertTrue(os.path.exists(prod_root + "/var/trade_report/state.json"))
        self.assertEqual(run(prod_root, tue(18, 5), s)[0], 0)
        self.assertEqual(s.sent, [])
        json_io.append_jsonl(j, fill(2, "ABC", "SELL", 10, 4.00, tue(18, 6), "exit"))
        self.assertEqual(run(prod_root, tue(18, 10), s)[0], 0)
        self.assertEqual(pushes(s), 1)
        self.assertIn("P/L real -$10.00", s.sent[-1][2])

    def test_dry_run_sends_nothing_and_records_nothing(self):
        prod_root = scratch("tr_dry")
        j = core(prod_root, "delta", "live") + "/2026-12-15/journal.jsonl"
        json_io.append_jsonl(j, fill(1, "ABC", "BUY", 10, 5.00, tue(9, 45), "entry"))
        s = FakeSender()
        rc, out = run(prod_root, tue(10, 0), s, send=False)
        self.assertEqual(rc, 0)
        self.assertTrue(out.startswith("decision: "))
        self.assertIn("push: OSA 12-15 10:00: delta LIVE 1 fill", out)
        self.assertNotIn("LIVE no trades", out)
        self.assertEqual(s.sent, [])
        self.assertFalse(os.path.exists(prod_root + "/var/trade_report/state.json"))

    def test_failed_send_keeps_the_cursor_and_alerts(self):
        prod_root = scratch("tr_fail")
        j = core(prod_root, "eps", "virtual") + "/2026-12-15/journal.jsonl"
        json_io.append_jsonl(j, fill(1, "ABC", "BUY", 10, 5.00, tue(9, 45), "entry"))
        self.assertEqual(run(prod_root, tue(10, 0), FakeSender(1, 1))[0], 1)
        self.assertFalse(os.path.exists(prod_root + "/var/trade_report/state.json"))
        self.assertIn('"key":"trade_report:not_sent"', json_io.read_text(prod_root + "/var/alerts.jsonl"))
        self.assertEqual(run(prod_root, tue(10, 1), FakeSender(2, 2))[0], 2)
        good = FakeSender()
        self.assertEqual(run(prod_root, tue(10, 2), good)[0], 0)
        self.assertEqual(pushes(good), 1)
        half = FakeSender(0, 1)
        json_io.append_jsonl(j, fill(2, "ABC", "SELL", 10, 5.00, tue(10, 10), "exit"))
        self.assertEqual(run(prod_root, tue(10, 15), half)[0], 0)
        self.assertEqual(run(prod_root, tue(10, 16), half)[0], 0)
        self.assertEqual(pushes(half), 1)

    def test_hold_journal_and_weekend_trade(self):
        prod_root = scratch("tr_hold")
        d = core(prod_root, "tam_x", "virtual")
        sat = at(2026, 12, 19, 11, 0)
        json_io.append_jsonl(d + "/hold/journal.jsonl", fill(7, "HLD", "BUY", 20, 10.0, tue(20, 30), "entry"))
        s = FakeSender()
        self.assertEqual(run(prod_root, at(2026, 12, 16, 4, 0), s)[0], 0)
        self.assertEqual(pushes(s), 1)
        self.assertIn("(VIRTUAL, hold)", s.sent[0][2])
        self.assertEqual(run(prod_root, sat, s)[0], 0)
        self.assertEqual(pushes(s), 1)
        json_io.append_jsonl(d + "/hold/journal.jsonl", fill(8, "HLD", "SELL", 20, 9.0, sat - 60, "stop"))
        self.assertEqual(run(prod_root, sat, s)[0], 0)
        self.assertEqual(pushes(s), 2)
        self.assertTrue(s.sent[-1][2].startswith("OSA 12-19 11:00 trade: tam_x VIRTUAL 1 fill, 1 closed 0W/1L, P/L real -$20.00"))

    def test_hold_journal_real_format_is_reported(self):
        # A160: the hold journal's real format (HoldBook): "price" in dollars as a float, no "t", only "time" in ET
        prod_root = scratch("tr_hold_real")
        d = core(prod_root, "tam_y", "virtual")
        j = d + "/hold/journal.jsonl"
        json_io.append_jsonl(j, {"type": "adopt", "plan_id": "tam-HLD-1", "symbol": "HLD", "time": "2026-12-15T09:40:20"})
        json_io.append_jsonl(j, {"type": "fill", "id": 5, "leg": "e", "plan_id": "tam-HLD-1", "symbol": "HLD", "side": "BUY",
                                 "qty": 2, "price": 1031.0, "cash_after": 47938.0, "time": cal.et_iso(tue(9, 45))})
        s = FakeSender()
        self.assertEqual(run(prod_root, at(2026, 12, 16, 4, 0), s)[0], 0)
        self.assertEqual(pushes(s), 1)
        self.assertIn("(VIRTUAL, hold)", s.sent[0][2])
        sat = at(2026, 12, 19, 11, 0)
        json_io.append_jsonl(j, {"type": "fill", "id": 6, "leg": "x", "plan_id": "tam-HLD-1", "symbol": "HLD", "side": "SELL",
                                 "qty": 2, "price": 1041.5, "time": cal.et_iso(sat - 60)})
        self.assertEqual(run(prod_root, sat, s)[0], 0)
        self.assertEqual(pushes(s), 2)
        self.assertIn("1 fill, 1 closed 1W/0L, P/L real +$21.00", s.sent[-1][2])

    def test_open_pnl_last_days_and_account(self):
        # A424: the open positions at the last price the core used, the last days with the total since the start
        prod_root = scratch("tr_open")
        d = prod_root + "/cores/day_x"
        json_io.atomic_write(d + "/core.json", '{"name":"day_x","run_mode":"virtual","settings":{"virtual_cash":25000}}')
        json_io.atomic_write(d + "/2026-12-11/journal.jsonl", "")
        json_io.atomic_write(d + "/2026-12-11/summary.json", '{"realized":-50.0,"round_trips":3,"wins":1,"losses":2}')
        mon = at(2026, 12, 14, 10, 0)   # 12/14 never finished (no summary.json): its journal is replayed
        json_io.append_jsonl(d + "/2026-12-14/journal.jsonl", fill(1, "MMM", "BUY", 10, 5.0, mon, "entry"))
        json_io.append_jsonl(d + "/2026-12-14/journal.jsonl", fill(2, "MMM", "SELL", 10, 7.0, mon + 60, "target"))
        j = d + "/2026-12-15/journal.jsonl"
        for r in (fill(1, "AAA", "BUY", 10, 5.0, tue(9, 40), "entry"), fill(2, "SSS", "SHORT", 10, 8.0, tue(9, 41), "entry"),
                  fill(3, "NOB", "BUY", 1, 3.0, tue(9, 42), "entry"),   # no bar of it
                  fill(4, "DDD", "BUY", 10, 5.0, tue(9, 43), "entry"), fill(5, "DDD", "SELL", 10, 6.0, tue(9, 44), "target")):
            json_io.append_jsonl(j, r)

        def minute(t, a, b):
            json_io.append_jsonl(d + "/2026-12-15/inputs.jsonl", {"type": "minute", "bars": [
                ["AAA", t, px(a), px(a), px(a), px(a), 100], ["SSS", t, px(b), px(b), px(b), px(b), 100]]})
        minute(tue(9, 50), 9.0, 9.0)
        minute(tue(9, 58), 5.5, 7.0)   # the newest counts: +5 long, +10 short
        s = FakeSender()
        rc, out = run(prod_root, tue(10, 0), s, send=False)
        self.assertEqual(rc, 0)
        for t in ("P/L real +$10.00, 3 open (+$15.00, 1 without a price)",
                  "P/L of the open positions +$15.00 (1 without a price); today's closed plus open +$25.00",
                  "5.50      +$5.00      09:58:00",
                  "2026-12-11  3       1     -$50.00     -$50.00",
                  "2026-12-14  1       1     +$20.00     -$30.00",
                  "2026-12-15  1       1     +$10.00     -$20.00",
                  "Since 2026-12-11: 5 closed, 3 wins, net -$20.00",
                  "Account: start $25,000.00, closed trades -$20.00, open positions +$15.00, now $24,995.00"):
            self.assertIn(t, out)
        # a hold core: its book's marks, each day's closes from its one journal
        h = prod_root + "/cores/tam_z"
        json_io.atomic_write(h + "/core.json", '{"name":"tam_z","hold":{"virtual_cash":50000}}')
        json_io.append_jsonl(h + "/hold/journal.jsonl", fill(1, "HLD", "BUY", 20, 10.0, mon, "entry"))
        json_io.append_jsonl(h + "/hold/journal.jsonl", fill(2, "HLD", "SELL", 5, 12.0, tue(9, 45), "target"))
        json_io.atomic_write(h + "/hold/book.json", '{"last_close":"2026-12-14","marks":{"HLD":110000}}')
        rc, out = run(prod_root, tue(10, 0), s, send=False)
        self.assertEqual(rc, 0)
        self.assertIn("tam_z VIRTUAL 1 fill, 0 closed, P/L real +$10.00, 1 open (+$15.00)", out)
        self.assertIn("12-14 close", out)
        self.assertIn("now $50,025.00", out)

    def test_carried_positions_and_cash_flows(self):
        # A132 / A133 / A288 on a synthetic carried day: 12/14 carried out 10 QZAA at $5.00; before 12/15's session the
        # open position is the carried one; on 12/15 its carry_in and a sale at 6.00 close it +$10.00 (one win), a
        # $0.00 round trip is neither; a deposit of $5,000 on 12/15 is in the account's start, not its profit
        prod_root = scratch("tr_carry")
        d = prod_root + "/cores/ai_x"
        json_io.atomic_write(d + "/core.json", '{"name":"ai_x","run_mode":"virtual","settings":{"virtual_cash":25000}}')
        json_io.atomic_write(d + "/etc/cash_flows.json", '{"schema":"cash_flows/1","starting_cash":25000,'
                             '"flows":[{"day":"2026-12-15","amount":5000,"note":"test"}]}')
        mon = at(2026, 12, 14, 10, 0)
        j14 = d + "/2026-12-14/journal.jsonl"
        json_io.append_jsonl(j14, fill(1, "QZAA", "BUY", 10, 5.0, mon, "entry"))
        json_io.append_jsonl(j14, {"type": "carry_out", "symbol": "QZAA", "qty": 10, "cost": px(50.0), "realized": 0})
        json_io.append_jsonl(j14, {"type": "snapshot"})
        s = FakeSender()
        rc, out = run(prod_root, tue(8, 0), s, send=False)
        self.assertEqual(rc, 0)
        self.assertIn("QZAA    long  10       5.00      $50.00", out)
        j15 = d + "/2026-12-15/journal.jsonl"
        json_io.append_jsonl(j15, {"type": "carry_in", "symbol": "QZAA", "qty": 10, "cost": px(50.0), "realized": 0,
                                   "from_day": "2026-12-14"})
        json_io.append_jsonl(j15, fill(2, "QZAA", "SELL", 10, 6.0, tue(9, 35), "target"))
        json_io.append_jsonl(j15, fill(3, "QZBB", "BUY", 10, 4.0, tue(9, 40), "entry"))
        json_io.append_jsonl(j15, fill(4, "QZBB", "SELL", 10, 4.0, tue(9, 41), "stop"))
        rc, out = run(prod_root, tue(10, 0), s, send=False)
        self.assertEqual(rc, 0)
        self.assertIn("ai_x VIRTUAL 3 fills, 2 closed 1W/0L, P/L real +$10.00, 0 open", out)
        self.assertIn("Account: start $25,000.00, deposited $5,000.00 on 2026-12-15 (put in $30,000.00), closed trades"
                      " +$10.00", out)

    def test_a_carried_short_is_a_short_in_the_report(self):
        # carried past its day end (12/25): open as a short the next morning, then covered: 265 x (4.38 - 4.70)
        prod_root = scratch("tr_carry_short")
        d = prod_root + "/cores/shorty"
        json_io.atomic_write(d + "/core.json", '{"name":"shorty","run_mode":"virtual"}')
        rec = {"symbol": "QZSH", "qty": 265, "cost": px(4.38) * 265, "realized": 0, "from_day": "2026-12-14",
               "plan": {"exit": "next_bar"}, "side": "short", "held": px(4.38) * 265 * 5 // 2}
        j14, j15 = d + "/2026-12-14/journal.jsonl", d + "/2026-12-15/journal.jsonl"
        json_io.append_jsonl(j14, fill(1, "QZSH", "SHORT", 265, 4.38, at(2026, 12, 14, 12, 30), "entry"))
        json_io.append_jsonl(j14, dict(rec, type="carry_out"))
        json_io.append_jsonl(j14, {"type": "snapshot"})
        s = FakeSender()
        rc, out = run(prod_root, tue(8, 0), s, send=False)
        self.assertEqual(rc, 0)
        self.assertIn("QZSH    short 265", out)
        json_io.append_jsonl(j15, dict(rec, type="carry_in"))
        json_io.append_jsonl(j15, fill(2, "QZSH", "COVER", 265, 4.70, tue(9, 30), "flatten"))
        rc, out = run(prod_root, tue(10, 0), s, send=False)
        self.assertEqual(rc, 0)
        self.assertIn("shorty VIRTUAL 1 fill, 1 closed 0W/1L, P/L real -$84.80, 0 open", out)


if __name__ == "__main__":
    unittest.main()
