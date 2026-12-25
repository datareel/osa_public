# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""Group 1 trade fixes, with the engine's test cases: early close flatten and entry end (A125, A152, A492), no price
rule, the liquidity floor (A214, A285), the virtual daily loss with open P/L, realistic virtual fills (A435), the virtual order
delay (order_delay_sec, from 12/25), late bars (A199) and quotes (A214) checking exits only, entries that wait under the stop (A163, A189), the fill bar's high
(A266), held entries (A268), closing sales tried again (A458), part fills expiring (A459), watched targets (A460),
far levels clamped (12/23 RETO), the ticker cap per group (A192), manual levels, one-ticker flatten (A260), manual
limit sales (A261), manual shorts (A481) and the owner's controls (A485).

The engine tests that use a private core are built here on a public core or inlined."""
import os
import unittest

from osa.broker import (OrderType, Purpose, Quote, VirtualBroker, fill_rules_at, fill_rules_json, load_fill_rules,
                        order_delay_at, parse_fill_rules)
from osa.broker.fill_rules import FillRules
from osa.calendar import market as cal
from osa.core.json_io import atomic_write, read_jsonl
from osa.core.types import Bar, Side, px
from osa.cores.manual_orders import parse_manual_request
from osa.cores.runner import DayRunner, make_strategy, run_day
from osa.settings.settings import CoreConfig, TradeSettings
from osa.trading import GateMode, Offer, Session, StrategyContext, TickerExposure, risk_check
from osa.trading.owner_controls import OwnerControls, owner_controls_path, read_owner_controls, write_owner_controls
from osa.trading.session import (Liquidity, liquidity_floor_check, liquidity_window, post_entry_end_minute,
                                 post_flatten_minute, regular_entry_end_minute, regular_flatten_minute)

from . import scen
from .test_broker import R, oi
from .test_manual_orders import Day, entry_day, m_of, req
from .test_trading import Rig, StopVenue, base, buy, day0, market_exit, stop_qty, ts

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
EVE = cal.parse_date("2026-12-24")


def vbar(t, o, h, l, c, v=100):
    return Bar(t, px(o), px(h), px(l), px(c), v)


def recs(folder, name):
    return [r for r in read_jsonl(os.path.join(folder, name))[0] if isinstance(r, dict)]


# ---------------- early close (test_extended_hours, test_risk) ----------------

class EarlyClose(unittest.TestCase):
    def test_flatten_minutes_follow_the_calendar(self):
        normal = scen.day()
        self.assertTrue(cal.is_early_close(EVE))
        reg = TradeSettings()
        self.assertEqual(regular_flatten_minute(reg, normal), 955)
        self.assertEqual(regular_flatten_minute(reg, EVE), 775)
        self.assertEqual(post_flatten_minute(reg, normal), -1)
        ext = TradeSettings(extended_hours=True)
        self.assertEqual(regular_flatten_minute(ext, normal), 955)
        self.assertEqual(regular_flatten_minute(ext, EVE), 775)
        self.assertEqual(TradeSettings().post_flatten_at, 1195)
        self.assertEqual(post_flatten_minute(ext, normal), 1195)
        self.assertEqual(post_flatten_minute(ext, EVE), 1015)

    def test_a492_the_entry_end_keeps_its_distance(self):
        normal = scen.day()
        t = TradeSettings(extended_hours=True)
        self.assertEqual(regular_entry_end_minute(t, normal), 930)
        self.assertEqual(regular_entry_end_minute(t, EVE), 750)
        self.assertEqual(post_entry_end_minute(t, normal), 1170)
        self.assertEqual(post_entry_end_minute(t, EVE), 990)
        t.entry_end = 690
        self.assertEqual(regular_entry_end_minute(t, normal), 690)
        self.assertEqual(regular_entry_end_minute(t, EVE), 690)
        t.entry_end = t.flatten_at
        self.assertEqual(regular_entry_end_minute(t, EVE), 775)
        t.extended_hours = False
        self.assertEqual(post_entry_end_minute(t, EVE), -1)
        g = TradeSettings(extended_hours=True)
        o = buy("EVE", 10, 10, 0)
        o.risk_stop = 0
        d = scen_cash(100000)

        def at(m, mode):
            return risk_check(g, o, d, [], cal.from_et(EVE, m), mode)
        self.assertEqual(at(749, GateMode.Rules), "")
        self.assertTrue(at(750, GateMode.Rules).startswith("outside the entry window"))
        self.assertEqual(at(989, GateMode.Rules), "")
        self.assertTrue(at(990, GateMode.Rules).startswith("outside the entry window"))
        self.assertEqual(at(770, GateMode.AiVirtualFree), "")
        self.assertEqual(at(1010, GateMode.AiVirtualFree), "")

    def test_early_close_entry_window_ends_at_the_flatten(self):
        def at(hh, mm):
            return cal.from_et(EVE, hh * 60 + mm)
        t = ts()
        self.assertEqual(risk_check(t, buy("A", 10, 100, 9.5), day0(), [], at(12, 29)), "")
        self.assertTrue(risk_check(t, buy("A", 10, 100, 9.5), day0(), [], at(12, 30))
                        .startswith("outside the entry window (regular)"))
        t.entry_end = t.flatten_at
        self.assertEqual(risk_check(t, buy("A", 10, 100, 9.5), day0(), [], at(12, 54)), "")
        for mm in (55, 56, 59):
            self.assertTrue(risk_check(t, buy("A", 10, 100, 9.5), day0(), [], at(12, mm))
                            .startswith("outside the entry window (regular)"))
        e = ts()
        e.extended_hours = True
        e.post_entry_end = 19 * 60 + 30
        self.assertEqual(risk_check(e, buy("A", 10, 100, 9.5), day0(), [], at(12, 29)), "")
        self.assertTrue(risk_check(e, buy("A", 10, 100, 9.5), day0(), [], at(12, 58))
                        .startswith("outside the entry window (regular)"))
        self.assertEqual(risk_check(e, buy("A", 10, 100, 9.5), day0(), [], at(16, 29)), "")
        self.assertTrue(risk_check(e, buy("A", 10, 100, 9.5), day0(), [], at(16, 30))
                        .startswith("outside the entry window (post)"))


    def test_early_close_no_entry_after_the_flatten(self):
        from osa.cores.runner import run_day
        c = scen.core("public")
        c.trade.price_qty_tiers = []
        c.trade.extended_hours = False
        c.trade.max_open_positions = 1

        class EveSource(scen.Source):
            def flat(self, s, from_min, to_min, p):
                for m in range(from_min, to_min + 1):
                    self._bars.setdefault(s, []).append(Bar(cal.from_et(EVE, m), px(p), px(p), px(p), px(p), 1000))

            def row(self, hh, mm, ss, s, buy, stop, t1, t2, add=0):
                from osa.store.market_source import PlanRow
                self._rows.append(PlanRow(time=cal.from_et(EVE, hh * 60 + mm) + ss, symbol=s, buy=px(buy),
                                          stop=px(stop), t1=px(t1), t2=px(t2), add=px(add), direction="Bullish"))
        src = EveSource()
        src.row(12, 0, 0, "QZAA", 10.00, 9.50, 11.00, 11.00)
        src.flat("QZAA", 12 * 60, 12 * 60 + 59, 10.00)
        src.row(12, 50, 0, "QZBB", 10.00, 9.50, 11.00, 11.00)
        src.flat("QZBB", 12 * 60 + 50, 19 * 60 + 59, 10.00)
        out = scen.scratch("risk_eve")
        run_day(c, src, EVE, out)
        f = scen.fills(out)
        for x in f:
            self.assertTrue(not x.startswith("BUY") or "@10.0" in x)
            self.assertNotIn("session_end", x)
        self.assertEqual(sum(1 for r in recs(out, "journal.jsonl") if r.get("type") == "fill"
                             and r.get("symbol") == "QZBB"), 0)
        # QZAA at the 12:55 flatten (prod's test uses the private core, 2500 shares; the public core sizes 500)
        self.assertEqual(f, ["BUY 500@10.0 b1", "SELL 500@10.0 flat"])
        sells = [r for r in recs(out, "journal.jsonl") if r.get("type") == "fill" and r.get("side") == "SELL"]
        self.assertEqual(sells[0]["time"][11:16], "12:56")   # the 12:55 flatten fills on that minute's bar


def scen_cash(c):
    from osa.trading import DayState
    return DayState(cash=px(c))


# ---------------- the risk gate (test_risk) ----------------

class FixedLiquidity:
    def __init__(self, m):
        self.m = m
        self.asked = []

    def get(self, s, frm, to):
        self.asked.append((frm, to))
        return self.m.get(s, Liquidity())


class RiskG1(unittest.TestCase):
    def test_price_limits_zero_is_none(self):
        t = ts()
        self.assertEqual((t.min_price, t.max_price), (0, 0))
        self.assertEqual(risk_check(t, buy("A", 0.0004, 100000, 0.0003), day0(), [], scen.at(10, 0)), "")
        self.assertNotEqual(risk_check(t, buy("A", 0.0004, 100000, 0), day0(), [], scen.at(10, 0)),
                            "price under min_price")
        big = ts()
        big.max_position_dollars = big.max_total_exposure = 1000000
        big.max_risk_per_trade = 100000
        self.assertEqual(risk_check(big, buy("A", 500000, 1, 490000), scen_cash(1000000), [], scen.at(10, 0)), "")
        self.assertEqual(risk_check(t, buy("A", 0, 10, 0), day0(), [], scen.at(10, 0)), "no price")

    def test_virtual_daily_loss_with_open_pl_is_logged_not_refused(self):
        src = scen.Source()
        src.row(9, 36, 0, "LOSS", 10.00, 9.00, 12.00, 12.00)
        src.bar("LOSS", 9, 37, 10.00, 10.00, 10.00, 10.00)
        src.flat("LOSS", 9 * 60 + 38, 15 * 60 + 59, 9.20)
        src.row(10, 0, 0, "WIN", 20.00, 19.00, 22.00, 22.00)
        src.flat("WIN", 9 * 60 + 30, 15 * 60 + 59, 20.00)
        c = scen.core("public")
        c.trade.max_daily_loss = 50
        out = scen.scratch("risk_open_loss")
        run_day(c, src, scen.day(), out)
        self.assertTrue(any(f.startswith("BUY 50@20.0") for f in scen.fills(out)))
        d = [r for r in scen.decisions(out, "daily_loss_open")]
        self.assertEqual(len(d), 1)
        self.assertEqual(d[0]["symbol"], "WIN")
        self.assertAlmostEqual(d[0]["open"], -80.0, places=2)
        self.assertEqual(d[0]["filter"], "shadow_would_refuse")

    def test_liquidity_floor_refuses_thin_entries(self):
        t = TradeSettings()
        frm, to, w = liquidity_window(t, scen.at(10, 0))
        self.assertEqual((w, frm), (30, scen.at(9, 30)))
        frm, to, w = liquidity_window(t, scen.at(9, 45))
        self.assertEqual((w, frm), (15, scen.at(9, 30)))
        self.assertEqual(liquidity_window(t, scen.at(4, 10))[2], 10)
        thin, full = Liquidity(True, 6, px(8900)), Liquidity(True, 30, px(60000))
        self.assertNotEqual(liquidity_floor_check(t, thin, 30), "")
        self.assertEqual(liquidity_floor_check(t, full, 30), "")
        self.assertEqual(liquidity_floor_check(t, Liquidity(True, 8, px(5000)), 15), "")
        self.assertNotEqual(liquidity_floor_check(t, Liquidity(True, 7, px(5000)), 15), "")
        self.assertNotEqual(liquidity_floor_check(t, Liquidity(True, 8, px(4999)), 15), "")
        self.assertEqual(liquidity_floor_check(t, Liquidity(False, 0, 0), 30), "")
        bars_only = TradeSettings(liquidity_min_dollars=0)
        self.assertEqual(liquidity_floor_check(bars_only, Liquidity(True, 15, 0), 30), "")
        self.assertEqual(liquidity_floor_check(t, thin, 30),
                         "6 bars and $8900 in the last 30 min (floor 15 bars, $10000)")

        def cfg(**kw):
            c = CoreConfig(name="t", trade=ts())
            c.trade.max_open_positions = 10
            c.trade.max_trades_per_day = 0
            c.trade.liquidity_floor_refuse = True
            for k, v in kw.items():
                setattr(c.trade, k, v)
            return c
        src = FixedLiquidity({"THIN": thin, "FULL": full})
        out = scen.scratch("risk_liq")
        s = Session(cfg(), out, scen.day())
        s0 = Session(cfg(), "", scen.day())
        self.assertTrue(s0.submit(buy("THIN", 10, 10, 9.5), scen.at(10, 0)).ok)
        s.set_liquidity(src)
        r = s.submit(buy("THIN", 10, 10, 9.5), scen.at(10, 1))
        self.assertFalse(r.ok)
        self.assertTrue(r.reason.startswith("liquidity_floor: 6 bars"), r.reason)
        self.assertTrue(s.submit(buy("FULL", 10, 10, 9.5), scen.at(10, 1)).ok)
        self.assertTrue(s.submit(buy("NONE", 10, 10, 9.5), scen.at(10, 1)).ok)
        self.assertEqual(len([d for d in scen.decisions(out, "liquidity_floor") if d.get("symbol") == "THIN"]), 1)
        so = Session(cfg(liquidity_floor=False), "", scen.day())
        so.set_liquidity(src)
        self.assertTrue(so.submit(buy("THIN", 10, 10, 9.5), scen.at(10, 1)).ok)
        ai = cfg()
        ai.model = "ai_trader"
        sa = Session(ai, "", scen.day())
        sa.set_liquidity(src)
        self.assertTrue(sa.submit(buy("THIN", 10, 10, 9.5), scen.at(10, 1)).ok)
        out2 = scen.scratch("risk_liq_log")
        sl = Session(cfg(liquidity_floor_refuse=False), out2, scen.day())
        sl.set_liquidity(src)
        self.assertTrue(sl.submit(buy("THIN", 10, 10, 9.5), scen.at(10, 1)).ok)
        self.assertEqual(len([d for d in scen.decisions(out2, "liquidity_floor")
                              if d.get("filter") == "shadow_would_refuse"]), 1)


# ---------------- realistic fills, late bars, quotes (test_broker) ----------------

def real_rules(since):
    return [FillRules(since=since, realistic=True)]


def delay_rules(since, realistic, delay):
    return [FillRules(since=since, realistic=realistic, order_delay_sec=delay)]


def rb(since=R):
    b = VirtualBroker()
    b.set_fill_rules(real_rules(since))
    return b


class FillsG1(unittest.TestCase):
    def test_a435_market_and_stop_fills_pay_the_spread(self):
        b = rb()
        b.submit(oi(Side.Buy, OrderType.Market, 0, 10), R)
        self.assertEqual(b.on_bar("S", vbar(R + 60, 100, 101, 99, 100, 100000))[0].price, px(100.07))
        s = rb()
        s.submit(oi(Side.Sell, OrderType.Stop, 99, 10), R)
        self.assertEqual(s.on_bar("S", vbar(R + 60, 100, 101, 98, 98.5, 100000))[0].price, px(99 - 0.0693))
        big = rb()
        big.submit(oi(Side.Sell, OrderType.Market, 0, 30000), R)
        self.assertEqual(big.on_bar("S", vbar(R + 60, 100, 101, 99, 100, 100000))[0].price, px(100 - 0.37))

    def test_a435_a_touched_limit_does_not_fill(self):
        b = rb()
        b.submit(oi(Side.Buy, OrderType.Limit, 10, 10), R)
        self.assertEqual(b.on_bar("S", vbar(R + 60, 10.2, 10.3, 10.0, 10.1, 100000)), [])
        f = b.on_bar("S", vbar(R + 120, 10.2, 10.3, 9.99, 10.1, 100000))
        self.assertEqual([x.price for x in f], [px(10)])
        g = rb()
        g.submit(oi(Side.Buy, OrderType.Limit, 10, 10), R)
        self.assertEqual(g.on_bar("S", vbar(R + 60, 9.90, 10.3, 9.8, 10.1, 100000))[0].price, px(9.905))
        t = rb()
        t.submit(oi(Side.Sell, OrderType.Limit, 11, 10), R)
        self.assertEqual(t.on_bar("S", vbar(R + 60, 10.5, 11.0, 10.4, 10.9, 100000)), [])
        self.assertEqual(t.on_bar("S", vbar(R + 120, 10.9, 11.01, 10.4, 10.9, 1))[0].price, px(11))

    def test_a435_an_entry_needs_volume_at_its_price(self):
        b = rb()
        b.submit(oi(Side.Buy, OrderType.Limit, 10, 500), R)
        self.assertEqual(b.on_bar("S", vbar(R + 60, 9.9, 10, 9.8, 9.9, 3000)), [])
        self.assertEqual(b.on_bar("S", vbar(R + 120, 10.5, 10.6, 10.4, 10.5, 90000)), [])
        self.assertEqual(len(b.on_bar("S", vbar(R + 180, 9.9, 10, 9.8, 9.9, 2000))), 1)

    def test_a435_rules_hold_from_their_time(self):
        b = rb(R + 120)
        b.submit(oi(Side.Sell, OrderType.Limit, 6, 10), R)
        b.submit(oi(Side.Sell, OrderType.Limit, 7, 10), R)
        self.assertEqual(len(b.on_bar("S", vbar(R + 60, 5.5, 6, 5.4, 5.9, 1000))), 1)
        self.assertEqual(b.on_bar("S", vbar(R + 120, 6.5, 7, 6.4, 6.9, 1000)), [])

    def test_a435_no_profit_from_a_buy_that_opened_under_its_stop(self):
        b = VirtualBroker()
        x = vbar(R + 60, 9.0, 9.6, 8.8, 9.2, 100000)
        b.submit(oi(Side.Buy, OrderType.Limit, 10, 10), R)
        self.assertEqual(b.on_bar("S", x)[0].price, px(9))
        b.submit(oi(Side.Sell, OrderType.Stop, 9.5, 10), R + 120)
        self.assertEqual(b.stops_on_fill_bar("S", x)[0].price, px(9))

    def test_a435_the_setting_file(self):
        v, why = load_fill_rules(os.path.join(REPO, "etc", "virtual_fills.json"))
        self.assertIsNotNone(v, why)
        self.assertTrue(len(v) == 2 and v[0].realistic and v[1].realistic)
        again, why = parse_fill_rules(fill_rules_json(v))
        self.assertTrue(again is not None and len(again) == 2 and again[0].since == v[0].since)
        self.assertIsNone(fill_rules_at(v, v[0].since - 1))
        self.assertIsNotNone(fill_rules_at(v, v[0].since))
        j = fill_rules_json(v)
        j["changes"].append({"since": "2027-01-04 09:30", "mode": "simple"})
        prod_root, why = parse_fill_rules(j)
        self.assertIsNotNone(prod_root, why)
        self.assertIsNone(fill_rules_at(prod_root, prod_root[2].since))
        self.assertIsNotNone(fill_rules_at(prod_root, prod_root[2].since - 60))
        j["changes"][2]["since"] = "2026-01-04 09:30"
        self.assertIsNone(parse_fill_rules(j)[0])
        self.assertIsNone(parse_fill_rules({"changes": [{"since": "2026-12-24 00:00", "mode": "real"}]})[0])
        v3, why = load_fill_rules("/nonexistent/x.json")
        self.assertEqual(v3, [])

    def test_late_bar_checks_exits_only(self):
        b = VirtualBroker()
        b.submit(oi(Side.Buy, OrderType.Limit, 5.0, 10), R)
        b.submit(oi(Side.Sell, OrderType.Stop, 4.5, 10), R)
        b.submit(oi(Side.Sell, OrderType.Stop, 4.4, 10), R + 600)
        f = b.exits_on_late_bar("S", vbar(R + 60, 4.6, 4.7, 4.3, 4.4))
        self.assertEqual([(x.price, x.side, x.t) for x in f], [(px(4.5), Side.Sell, R + 60)])
        t = VirtualBroker()
        t.submit(oi(Side.Sell, OrderType.Limit, 6.0, 10), R)
        self.assertEqual(t.exits_on_late_bar("S", vbar(R + 60, 5.5, 5.9, 5.4, 5.8)), [])
        self.assertEqual(t.exits_on_late_bar("S", vbar(R + 120, 6.2, 6.3, 6.1, 6.2))[0].price, px(6.2))
        c = VirtualBroker()
        c.submit(oi(Side.Cover, OrderType.Stop, 5.5, 10), R)
        self.assertEqual(c.exits_on_late_bar("S", vbar(R + 60, 5.6, 5.8, 5.5, 5.7))[0].price, px(5.6))

    def test_quote_checks_exits_only(self):
        def qt(bid, ask, seen):
            return Quote("S", px(bid), px(ask), seen - 10, seen)
        b = VirtualBroker()
        b.submit(oi(Side.Buy, OrderType.Limit, 5.0, 10), R)
        b.submit(oi(Side.Sell, OrderType.Stop, 4.5, 10), R)
        b.submit(oi(Side.Sell, OrderType.Stop, 4.6, 10), R + 600)
        b.submit(oi(Side.Sell, OrderType.Market, 0, 10), R)
        self.assertEqual(b.exits_on_quote(qt(4.51, 4.55, R + 50), R), [])
        f = b.exits_on_quote(qt(4.40, 4.48, R + 50), R)
        self.assertEqual([(x.price, x.side, x.t) for x in f], [(px(4.40), Side.Sell, R)])
        self.assertEqual(b.exits_on_quote(qt(4.40, 4.48, R + 50), R), [])
        t = VirtualBroker()
        t.submit(oi(Side.Sell, OrderType.Limit, 6.0, 10), R)
        self.assertEqual(t.exits_on_quote(qt(5.99, 6.05, R + 50), R), [])
        self.assertEqual(t.exits_on_quote(qt(6.02, 6.05, R + 50), R)[0].price, px(6.02))
        c = VirtualBroker()
        c.submit(oi(Side.Cover, OrderType.Stop, 5.5, 10), R)
        self.assertEqual(c.exits_on_quote(qt(5.45, 5.49, R + 50), R), [])
        self.assertEqual(c.exits_on_quote(qt(5.48, 5.53, R + 50), R)[0].price, px(5.53))
        g = VirtualBroker()
        g.submit(oi(Side.Cover, OrderType.Limit, 4.0, 10), R)
        self.assertEqual(g.exits_on_quote(qt(3.95, 4.01, R + 50), R), [])
        self.assertEqual(g.exits_on_quote(qt(3.95, 3.99, R + 50), R)[0].price, px(3.99))
        d = VirtualBroker()
        d.submit(oi(Side.Sell, OrderType.Stop, 4.5, 10), R)
        self.assertEqual(len(d.exits_on_quote(qt(4.40, 4.48, R + 50), R, False)), 1)
        self.assertEqual(len(d.open_orders("S")), 1)

    # order_delay_sec: an order dated at the end of the minute it was decided on is written lag_sec (75) later by the
    # SIP manager. With the delay set, no bar that started before the order existed fills it: not an entry, not a stop
    # or a target, not on a late bar, not on a quote. 0 (no key) is the rule before it: the bar that starts at the
    # date fills.
    def test_order_delay_no_fill_from_before_the_order_existed(self):
        def qt(bid, ask, seen):
            return Quote("S", px(bid), px(ask), seen - 10, seen)
        b = VirtualBroker()   # simple mode, delay 75: orders dated R + 60 exist from R + 135, so the first bar is R + 180
        b.set_fill_rules(delay_rules(R, False, 75))
        b.submit(oi(Side.Buy, OrderType.Market, 0, 10), R + 60)
        b.submit(oi(Side.Sell, OrderType.Stop, 4.5, 10), R + 60)
        b.submit(oi(Side.Sell, OrderType.Limit, 6.0, 10), R + 60)
        self.assertEqual(b.on_bar("S", vbar(R + 60, 5, 6.5, 4, 5.5)), [])      # over before they were written
        self.assertEqual(b.on_bar("S", vbar(R + 120, 5, 6.5, 4, 5.5)), [])     # started 15 s before they were written
        self.assertEqual(b.exits_on_late_bar("S", vbar(R + 120, 5, 6.5, 4, 5.5)), [])
        self.assertEqual(b.exits_on_quote(qt(4.40, 4.48, R + 130), R + 120), [])   # seen before the stop existed
        self.assertEqual(len(b.open_orders("S")), 3)
        f = b.on_bar("S", vbar(R + 180, 5.1, 5.2, 5.0, 5.1))
        self.assertEqual([(x.price, x.t) for x in f], [(px(5.1), R + 180)])   # the market buy, at this bar's open
        self.assertEqual(len(b.exits_on_quote(qt(4.40, 4.48, R + 140), R + 120)), 1)   # seen after: the stop fills
        z = VirtualBroker()   # no key (0): today's rule, the bar that starts at the date fills
        z.set_fill_rules(delay_rules(R, False, 0))
        z.submit(oi(Side.Buy, OrderType.Market, 0, 10), R + 60)
        self.assertEqual(len(z.on_bar("S", vbar(R + 60, 5, 6, 4, 5.5))), 1)
        r = VirtualBroker()   # realistic, the delay from its time on only: a bar before the change fills as before
        r.set_fill_rules(delay_rules(R + 600, True, 75))
        r.submit(oi(Side.Sell, OrderType.Limit, 6.0, 10), R + 60)
        self.assertEqual(len(r.on_bar("S", vbar(R + 60, 6.2, 6.3, 6.1, 6.2, 1000))), 1)
        r.submit(oi(Side.Sell, OrderType.Limit, 6.0, 10), R + 600)
        self.assertEqual(r.on_bar("S", vbar(R + 660, 6.2, 6.3, 6.1, 6.2, 1000)), [])
        self.assertEqual(len(r.on_bar("S", vbar(R + 720, 6.2, 6.3, 6.1, 6.2, 1000))), 1)

    def test_order_delay_setting(self):
        j = {"schema": "virtual_fills/1", "changes": [{"since": "2026-12-28 00:00", "mode": "realistic",
                                                       "order_delay_sec": 75}]}
        v, why = parse_fill_rules(j)
        self.assertTrue(v is not None and len(v) == 1 and v[0].order_delay_sec == 75, why)
        self.assertEqual(order_delay_at(v, v[0].since - 1), 0)
        self.assertEqual(order_delay_at(v, v[0].since), 75)
        self.assertEqual(fill_rules_json(v)["changes"][0]["order_delay_sec"], 75)
        del j["changes"][0]["order_delay_sec"]
        v, why = parse_fill_rules(j)
        self.assertTrue(v is not None and v[0].order_delay_sec == 0, why)
        self.assertNotIn("order_delay_sec", fill_rules_json(v)["changes"][0])   # a snapshot without the key is unchanged
        j["changes"][0]["order_delay_sec"] = 75.5
        self.assertIsNone(parse_fill_rules(j)[0])
        j["changes"][0]["order_delay_sec"] = 601
        self.assertIsNone(parse_fill_rules(j)[0])

    # the repo's setting (owner 12/24): realistic fills from 12/24 00:00 with no delay, the 75 s delay from 12/25
    # 04:00. A day dated 12/24 (its post-market too) fills as it did; 12/28 waits for the first bar that starts after
    # the write.
    def test_order_delay_from_12_25_not_on_12_24(self):
        def et_at(day, minute):
            return cal.from_et(cal.parse_date(day), minute)
        v, why = load_fill_rules(os.path.join(REPO, "etc", "virtual_fills.json"))
        self.assertIsNotNone(v, why)
        self.assertTrue(len(v) == 2 and v[0].order_delay_sec == 0 and v[1].order_delay_sec == 75)
        self.assertEqual(v[1].since, et_at("2026-12-25", 4 * 60))
        self.assertEqual(fill_rules_json(v)["changes"][1]["order_delay_sec"], 75)
        self.assertNotIn("order_delay_sec", fill_rules_json(v)["changes"][0])
        self.assertEqual(order_delay_at(v, et_at("2026-12-24", 10 * 60)), 0)
        self.assertEqual(order_delay_at(v, et_at("2026-12-24", 19 * 60 + 59)), 0)   # the last post-market bar of 12/24
        self.assertEqual(order_delay_at(v, et_at("2026-12-28", 4 * 60)), 75)
        d24, d28 = et_at("2026-12-24", 10 * 60), et_at("2026-12-28", 10 * 60)
        a = VirtualBroker()   # 12/24: the bar that starts at the order's date fills it, as live did
        a.set_fill_rules(v)
        a.submit(oi(Side.Sell, OrderType.Limit, 6.0, 10), d24 + 60)
        self.assertEqual(len(a.on_bar("S", vbar(d24 + 60, 6.2, 6.3, 6.1, 6.2, 1000))), 1)
        b = VirtualBroker()   # 12/28: not that bar, nor the next (it started before the write); the one after
        b.set_fill_rules(v)
        b.submit(oi(Side.Sell, OrderType.Limit, 6.0, 10), d28 + 60)
        self.assertEqual(b.on_bar("S", vbar(d28 + 60, 6.2, 6.3, 6.1, 6.2, 1000)), [])
        self.assertEqual(b.on_bar("S", vbar(d28 + 120, 6.2, 6.3, 6.1, 6.2, 1000)), [])
        self.assertEqual(len(b.on_bar("S", vbar(d28 + 180, 6.2, 6.3, 6.1, 6.2, 1000))), 1)
        # an order carried from 12/24 (dated then) is not held back on the first 12/28 bar. The engine's case
        # expects a fill on that 04:00 bar, but a sell stop hit in the pre-market is watched, not filled (on_bar's
        # extended-session rule, the same in the engine): it triggers there and fills at the next bar's open
        c = VirtualBroker()
        c.set_fill_rules(v)
        sid = c.submit(oi(Side.Sell, OrderType.Stop, 5.0, 10), et_at("2026-12-24", 19 * 60 + 59))
        self.assertEqual(c.on_bar("S", vbar(et_at("2026-12-28", 4 * 60), 4.9, 5.0, 4.8, 4.9, 1000)), [])
        self.assertEqual(c.take_triggered(), [sid])
        self.assertEqual(len(c.on_bar("S", vbar(et_at("2026-12-28", 4 * 60 + 1), 4.85, 4.9, 4.8, 4.85, 1000))), 1)


# ---------------- the executor (test_executor) ----------------

def flat_bar(minute, p):
    return vbar(scen.at(10, minute), p, p, p, p, 100)


def hold_a(t, r, v, first=100, final=True):
    """100 A bought at 10.00, stop 9.00, target 11.00."""
    r.s.set_venue(v)
    t.assertEqual(r.offer(10, 9, 11).status, Offer.Placed)
    at = scen.at(10, 1)
    f, ok = r.s.external_fill(r.orders()[0].id, first, px(10), at, final)
    t.assertTrue(ok)
    r.ex.on_fill(StrategyContext(r.s, r.book, at), f)


class G1Venue(StopVenue):
    """StopVenue with the engine's two new switches: reject_targets (the target refused, shares held for the stop) and
    reject_sales (the next N market sales refused)."""

    def __init__(self):
        super().__init__()
        self.reject_targets = False
        self.reject_sales = 0

    def send(self, o, s, now):
        if o.in_.type == OrderType.Market and o.in_.side == Side.Sell and self.reject_sales > 0:
            self.reject_sales -= 1
            return "broker reject: insufficient quantity available (test)"
        if self.reject_targets and o.in_.purpose == Purpose.Target:
            return "broker reject: the shares are held for the stop (test)"
        return super().send(o, s, now)



class ExecutorG1(unittest.TestCase):
    def test_a163_long_entry_waits_while_the_last_price_is_under_the_stop(self):
        r = Rig(base())
        r.book.add("A", vbar(scen.at(9, 59), 8.95, 8.95, 8.95, 8.95, 1))
        o = r.offer(10, 9, 11)
        self.assertEqual((o.status, o.reason), (Offer.Retry, "the last price is at or under the stop"))
        self.assertEqual(r.orders(), [])
        r.book.add("A", vbar(scen.at(9, 59), 9, 9, 9, 9, 1))
        self.assertEqual(r.offer(10, 9, 11).status, Offer.Retry)
        r.book.add("A", vbar(scen.at(9, 59), 9.5, 9.5, 9.5, 9.5, 1))
        self.assertEqual(r.offer(10, 9, 11).status, Offer.Placed)

    def test_a189_long_entry_waits_while_the_last_bar_traded_under_the_stop(self):
        r = Rig(base())
        r.book.add("A", vbar(scen.at(9, 59), 9.40, 9.60, 8.98, 9.50, 1))
        o = r.offer(10, 9, 11)
        self.assertEqual((o.status, o.reason), (Offer.Retry, "the last bar's low is at or under the stop"))
        self.assertEqual(r.orders(), [])
        r.book.add("A", vbar(scen.at(9, 59), 9.50, 9.60, 9.00, 9.55, 1))
        self.assertEqual(r.offer(10, 9, 11).status, Offer.Retry)
        r.book.add("A", vbar(scen.at(9, 59), 9.50, 9.60, 9.01, 9.55, 1))
        self.assertEqual(r.offer(10, 9, 11).status, Offer.Placed)

    def test_no_price_rule_sizes_and_ticks_at_both_ends(self):
        c = base()
        c.trade.max_shares = 100000000
        r = Rig(c)
        self.assertEqual(r.offer(0.0004, 0.0003, 0.0006, 0, "TINY").status, Offer.Placed)
        o = r.orders()[-1]
        self.assertEqual((o.in_.limit, o.in_.risk_stop), (4, 3))
        self.assertTrue(0 < o.in_.qty <= 25000000)
        self.assertLessEqual(o.in_.qty * o.in_.limit, px(10000))
        d = base()
        d.trade.max_position_dollars = d.trade.max_total_exposure = 1000000
        d.trade.max_risk_per_trade = 100000
        d.trade.virtual_cash = 2000000
        q = Rig(d)
        self.assertEqual(q.offer(500000, 490000, 520000, 0, "HUGE").status, Offer.Placed)
        self.assertEqual((q.orders()[-1].in_.qty, q.orders()[-1].in_.limit), (2, px(500000)))
        poor = Rig(base())
        self.assertNotEqual(poor.offer(500000, 490000, 520000, 0, "HUGE").status, Offer.Placed)
        self.assertEqual(poor.orders(), [])

    def test_a_stop_rounding_onto_the_buy_is_refused(self):
        c = base()
        c.trade.min_stop_pct = 0.1
        r = Rig(c)
        o = r.offer(2.00, 1.999, 2.10)
        self.assertEqual((o.status, o.reason), (Offer.Refused, "the stop or target 1 rounds onto the buy"))
        self.assertEqual(r.orders(), [])
        s = Rig(c)
        self.assertEqual(s.offer(0.50, 0.4999, 0.60, 0, "SUB").status, Offer.Placed)
        self.assertEqual(s.orders()[-1].in_.risk_stop, px(0.4995))
        self.assertLess(s.orders()[-1].in_.risk_stop, s.orders()[-1].in_.limit)

    def test_a266_the_fill_bar_high_before_the_fill_does_not_start_the_trail(self):
        def day(later_high):
            src = scen.Source()
            src.row(10, 0, 0, "TR", 10.00, 9.00, 13.00, 13.00)
            src.bar("TR", 10, 1, 10.80, 11.60, 9.95, 10.20)
            if later_high:
                src.bar("TR", 10, 2, 10.30, 11.50, 10.30, 11.40)
                src.bar("TR", 10, 3, 11.00, 11.00, 10.80, 10.90)
                src.flat("TR", 10 * 60 + 4, 15 * 60 + 59, 10.90)
            else:
                src.flat("TR", 10 * 60 + 2, 15 * 60 + 59, 10.20)
            c = base()
            c.trade.exit_trail = True
            c.trade.trail_activate_r = 1
            c.trade.trail_stop_r = 0.5
            out = scen.scratch("ex_a266b" if later_high else "ex_a266a")
            s = run_day(c, src, scen.day(), out)
            return s, len([r for r in recs(out, "decisions.jsonl") if r.get("action") == "trail_on"])
        s, on = day(False)
        self.assertEqual((on, s.realized), (0, px(20.0)))
        s, on = day(True)
        self.assertEqual((on, s.realized), (1, px(100.0)))

    def test_a268_held_entries_keep_the_exits(self):
        src = scen.Source()
        src.row(10, 0, 0, "HX", 10.00, 9.00, 13.00, 13.00)
        src.bar("HX", 10, 1, 10.00, 10.00, 9.95, 10.00)
        src.row(10, 2, 0, "HY", 20.00, 19.00, 23.00, 23.00)
        src.bar("HY", 10, 3, 20.00, 20.00, 19.95, 20.00)
        src.bar("HX", 10, 4, 9.50, 9.50, 8.90, 8.95)
        src.flat("HY", 10 * 60 + 5, 15 * 60 + 59, 20.00)
        c = base()
        out = scen.scratch("ex_a268")
        day = scen.day()
        st = make_strategy(c, src, day, out, "")
        run = DayRunner(c, day, out, st, None, True)
        by_min = {}
        for s in src.symbols(day):
            for b in src.bars(s, day):
                by_min.setdefault(b.t, []).append((s, b))
        plan = src.plan(day)
        nxt = 0
        for m in range(240, 1200):
            if m == 10 * 60 + 2:
                run.hold_entries(True, m, "trading failed: test")
            start = cal.from_et(day, m)
            rows = []
            while nxt < len(plan) and plan[nxt].time <= start + 60:
                rows.append(plan[nxt])
                nxt += 1
            run.minute(m, by_min.get(start, []), rows)
        run.finish()
        self.assertTrue(run.entries_held())
        f = scen.fills(out)
        self.assertEqual(len(f), 2, f)
        self.assertTrue(f[0].startswith("BUY 100@10.0"))
        self.assertTrue(f[1].startswith("SELL 100@9.0"))

    def test_a458_a_refused_closing_sale_is_tried_again(self):
        r = Rig(base())
        v = G1Venue()
        hold_a(self, r, v)
        v.reject_sales = 2
        self.assertTrue(r.ex.exit_position(StrategyContext(r.s, r.book, scen.at(10, 2)), "A", "test"))
        self.assertFalse(market_exit(r.s, "A"))
        r.s.cycle(scen.at(10, 3), {})
        self.assertFalse(market_exit(r.s, "A"))
        r.s.cycle(scen.at(10, 4), {})
        self.assertTrue(market_exit(r.s, "A"))
        n = len(r.s.open_orders("A"))
        r.s.cycle(scen.at(10, 5), {})
        self.assertEqual(len(r.s.open_orders("A")), n)
        oid = r.s.open_orders("A")[0].id
        r.s.external_end(oid, "broker rejected", scen.at(10, 6))
        r.s.cycle(scen.at(10, 7), {})
        self.assertTrue(market_exit(r.s, "A"))

    def test_a459_the_rest_of_a_part_fill_expires(self):
        c = base()
        c.trade.entry_ttl_min = 15
        r = Rig(c)
        hold_a(self, r, G1Venue(), 40, False)

        def entries():
            return sum(1 for o in r.s.open_orders("A") if o.in_.purpose == Purpose.Entry)
        self.assertEqual(entries(), 1)
        r.ex.on_clock(StrategyContext(r.s, r.book, scen.at(10, 10)))
        self.assertEqual(entries(), 1)
        r.ex.on_clock(StrategyContext(r.s, r.book, scen.at(10, 16)))
        self.assertEqual(entries(), 0)
        self.assertEqual(stop_qty(r.s, "A"), 40)

    def test_a460_a_refused_target_is_watched_here(self):
        r = Rig(base())
        v = G1Venue()
        v.reject_targets = True
        hold_a(self, r, v)
        self.assertEqual(stop_qty(r.s, "A"), 100)
        r.ex.on_bar(StrategyContext(r.s, r.book, scen.at(10, 2)), "A", flat_bar(2, 10.90))
        self.assertFalse(market_exit(r.s, "A"))
        r.ex.on_bar(StrategyContext(r.s, r.book, scen.at(10, 3)), "A", flat_bar(3, 11.05))
        self.assertTrue(market_exit(r.s, "A"))
        self.assertEqual(stop_qty(r.s, "A"), 0)


# ---------------- shorts (test_shorts) and the ticker cap (test_ticker_cap) ----------------

class ShortsG1(unittest.TestCase):
    def test_reto_far_levels_are_clamped_not_refused(self):
        src = scen.Source()
        src.flat("RETO", 9 * 60 + 30, 9 * 60 + 35, 7.70)
        src.short_row(9, 36, 0, "RETO", 7.78, 107.82, 0.01, 0.01, 60)
        src.bar("RETO", 9, 36, 7.70, 7.85, 7.70, 7.80)
        src.bar("RETO", 9, 37, 8.00, 12.00, 8.00, 11.80)
        src.flat("RETO", 9 * 60 + 38, 15 * 60 + 59, 11.80)
        out = scen.scratch("g_reto_clamp")
        run_day(scen.core("short_bias"), src, scen.day(), out)
        self.assertEqual(scen.fills(out), ["SHORT 64@7.78 s1", "COVER 64@11.67 sl"])
        c = [r for r in recs(out, "decisions.jsonl") if r.get("action") == "levels_clamped"]
        self.assertEqual(len(c), 1)
        self.assertEqual((c[0]["new"]["stop"], c[0]["new"]["t1"], c[0]["old"]["stop"]), (11.67, 3.89, 107.82))

    def test_a285_the_short_band_is_15_by_default(self):
        self.assertEqual(TradeSettings().short_limit_band_pct, 15)


class TickerCapG1(unittest.TestCase):
    def test_a192_ticker_cap_counts_only_the_same_group(self):
        book = TickerExposure()
        book.set("a", lambda s: px(4000) if s == "XYZ" else 0)
        book.set("tam", lambda s: px(500) if s == "XYZ" else 0)
        book.set("ai_x", lambda s: px(1000) if s == "XYZ" else 0)
        book.set("hold_ai", lambda s: px(300) if s == "XYZ" else 0)
        book.set("me", lambda s: px(99999))
        book.set_ai("ai_x", True)
        book.set_ai("hold_ai", True)
        book.set_ai("tam", False)
        rules = book.others("XYZ", "me")
        self.assertEqual((rules.dollars, rules.cores), (px(4500), ["a", "tam"]))
        ai = book.others("XYZ", "ai_x")
        self.assertEqual((ai.dollars, ai.cores), (px(300), ["hold_ai"]))


# ---------------- manual orders and the owner's controls (test_manual_orders) ----------------

class ManualG1(unittest.TestCase):
    def test_manual_levels_move_the_stop_and_target(self):
        d = Day()
        entry_day(d, "LVL")
        d.src.flat("LVL", m_of(10, 2), m_of(10, 9), 10.20)
        d.src.bar("LVL", 10, 10, 10.30, 10.65, 10.25, 10.60)
        d.src.flat("LVL", m_of(10, 11), m_of(15, 59), 10.60)
        d.manual[m_of(10, 4)] = [req("levels", "LVL", stop=10.50)]
        d.manual[m_of(10, 5)] = [req("levels", "LVL", stop=9.90, target=10.60)]
        out = scen.scratch("man_levels")
        s = d.run("open_momentum", out)
        self.assertEqual(scen.fills(out), ["BUY 500@10.0 b1", "SELL 500@10.6 t1"])
        self.assertEqual(s.realized, px(300.0))
        self.assertEqual([r["status"] for r in d.results], ["refused", "done"])
        self.assertIn("the stop is at or over the last price", d.results[0]["reason"])
        m = [r for r in recs(out, "decisions.jsonl") if r.get("action") == "manual_levels"]
        self.assertEqual(len(m), 1)
        self.assertEqual((m[0]["old"]["stop"], m[0]["new"]["stop"], m[0]["new"]["t1"], m[0]["new"]["t2"]),
                         (px(9.50), px(9.90), px(10.60), 0))
        self.assertFalse(m[0].get("loosened", True))

    def test_manual_levels_tighter_stop_sells_there(self):
        d = Day()
        entry_day(d, "TGT")
        d.src.flat("TGT", m_of(10, 2), m_of(10, 9), 10.20)
        d.src.bar("TGT", 10, 10, 10.00, 10.00, 9.70, 9.75)
        d.src.flat("TGT", m_of(10, 11), m_of(15, 59), 9.75)
        d.manual[m_of(10, 5)] = [req("levels", "TGT", stop=9.80)]
        out = scen.scratch("man_levels_stop")
        s = d.run("open_momentum", out)
        self.assertEqual(scen.fills(out), ["BUY 500@10.0 b1", "SELL 500@9.8 sl"])
        self.assertEqual(s.realized, px(-100.0))
        r, why = parse_manual_request(req("levels", "TGT"))
        self.assertIsNone(r)
        self.assertIn("levels needs a stop or a target", why)

    def test_a436_flatten_with_nothing_held_is_refused(self):
        d = Day()
        d.src.flat("HLD", m_of(9, 35), m_of(15, 59), 10.10)
        d.manual[m_of(10, 5)] = [req("flatten", "")]
        out = scen.scratch("man_flat_none")
        d.run("open_momentum", out)
        with open(os.path.join(out, "decisions.jsonl")) as f:
            self.assertIn("nothing held or working", f.read())

    def test_a260_manual_flatten_one_ticker(self):
        d = Day()
        entry_day(d, "HLD")
        d.src.flat("HLD", m_of(10, 2), m_of(15, 59), 10.10)
        entry_day(d, "KEEP")
        d.src.flat("KEEP", m_of(10, 2), m_of(15, 59), 10.10)
        d.src.row(9, 59, 30, "WRK", 20.00, 19.00, 22.00, 24.00)
        d.src.flat("WRK", m_of(9, 35), m_of(10, 9), 20.50)
        d.src.flat("WRK", m_of(10, 10), m_of(15, 59), 19.90)
        d.manual[m_of(10, 5)] = [req("flatten", "HLD"), req("flatten", "NONE")]
        out = scen.scratch("man_flat_one")
        d.run("open_momentum", out)
        f = scen.fills(out)
        self.assertIn("SELL 500@10.1 manual", f)
        self.assertEqual(len([x for x in f if " manual" in x]), 1)
        self.assertTrue(any(r.get("type") == "fill" and r.get("symbol") == "WRK" and r.get("side") == "BUY"
                            for r in recs(out, "journal.jsonl")))
        self.assertEqual([r["status"] for r in d.results], ["placed", "refused"])
        self.assertIn("HLD only", d.results[0]["reason"])

    def test_a261_manual_limit_sale_keeps_the_stop(self):
        d = Day()
        entry_day(d, "MAN")
        d.src.flat("MAN", m_of(10, 2), m_of(10, 19), 10.20)
        d.src.flat("MAN", m_of(10, 20), m_of(15, 59), 9.40)
        d.manual[m_of(10, 5)] = [req("sell", "MAN", limit=11.50)]
        out = scen.scratch("man_a261_stop")
        d.run("open_momentum", out)
        f = scen.fills(out)
        self.assertEqual(len(f), 2, f)
        self.assertEqual(f[0], "BUY 500@10.0 b1")
        self.assertTrue(f[1].startswith("SELL 500@") and " sl" in f[1], f[1])
        self.assertTrue(any(r.get("type") == "cancel" and "A261" in r.get("why", "")
                            for r in recs(out, "journal.jsonl")))

    def test_a261_manual_cancel_takes_back_a_manual_sale(self):
        d = Day()
        entry_day(d, "MAN")
        d.src.flat("MAN", m_of(10, 2), m_of(10, 29), 10.20)
        d.src.flat("MAN", m_of(10, 30), m_of(15, 59), 11.10)
        d.manual[m_of(10, 5)] = [req("sell", "MAN", limit=11.50)]
        d.manual[m_of(10, 10)] = [req("cancel", "MAN")]
        out = scen.scratch("man_a261_cancel")
        d.run("open_momentum", out)
        self.assertEqual(len(d.results), 2)
        self.assertEqual(d.results[1]["status"], "done")
        self.assertIn("manual sale", d.results[1]["reason"])
        f = scen.fills(out)
        self.assertTrue(any(" t1" in x for x in f), f)
        self.assertFalse(any(" manual" in x for x in f), f)

    def test_a481_manual_short_with_stop_and_target(self):
        d = Day()
        d.src.flat("MSH", m_of(9, 30), m_of(10, 0), 9.95)
        d.src.bar("MSH", 10, 1, 9.98, 10.05, 9.95, 10.00)
        d.src.flat("MSH", m_of(10, 2), m_of(10, 2), 9.90)
        d.src.bar("MSH", 10, 3, 9.50, 9.50, 8.95, 9.10)
        d.src.flat("MSH", m_of(10, 4), m_of(15, 59), 10.60)
        d.manual[m_of(10, 0)] = [req("short", "MSH", shares=100, limit=10.00, stop=10.50, target=9.00)]
        out = scen.scratch("man_new_short")
        s = d.run("short_bias", out)
        self.assertEqual(scen.fills(out), ["SHORT 100@10.0 manual", "COVER 100@9.0 t1"])
        self.assertEqual(s.realized, px(100.0))

    def test_a481_manual_short_stop_and_refusals(self):
        d = Day()
        d.src.flat("MSH", m_of(9, 30), m_of(10, 0), 9.95)
        d.src.bar("MSH", 10, 1, 9.98, 10.05, 9.95, 10.00)
        d.src.bar("MSH", 10, 2, 10.10, 10.60, 10.10, 10.55)
        d.src.flat("MSH", m_of(10, 3), m_of(15, 59), 10.55)
        d.manual[m_of(9, 59)] = [req("short", "MSH", shares=100, limit=10.00, stop=9.50),
                                 req("short", "MSH", shares=100, limit=10.00, stop=10.50, target=10.20),
                                 req("short", "MSH", shares=100, limit=10.00)]
        d.manual[m_of(10, 0)] = [req("short", "MSH", shares=100, limit=10.00, stop=10.50)]
        out = scen.scratch("man_new_short_stop")
        d.run("short_bias", out)
        self.assertEqual(len(d.results), 4)
        self.assertIn("a stop over its price", d.results[0]["reason"])
        self.assertIn("not under the short sale", d.results[1]["reason"])
        self.assertIn("a short needs a stop", d.results[2]["reason"])
        self.assertEqual(d.results[3]["status"], "placed")
        f = scen.fills(out)
        self.assertEqual(len(f), 2, f)
        self.assertTrue(f[1].startswith("COVER 100@10.5"))

    def test_a481_manual_short_needs_allow_short(self):
        d = Day()
        d.src.flat("MSH", m_of(9, 30), m_of(15, 59), 10.00)
        d.manual[m_of(10, 0)] = [req("short", "MSH", shares=100, limit=10.00, stop=10.50)]
        out = scen.scratch("man_no_short")
        d.run("open_momentum", out)
        self.assertEqual([r["reason"] for r in d.results], ["allow_short is off"])
        self.assertEqual(scen.fills(out), [])

    def test_manual_request_bad_types_are_errors_not_throws(self):
        base_ = {"schema": "manual_order/1", "id": "x1", "action": "cancel", "symbol": "A"}

        def parse(j):
            return parse_manual_request(j)
        self.assertIsNotNone(parse(base_)[0])
        self.assertIsNotNone(parse(dict(base_, note=None, created=None, core=None))[0])
        for k in ("id", "core", "action", "symbol", "note", "created"):
            r, why = parse(dict(base_, **{k: 7}))
            self.assertIsNone(r)
            self.assertEqual(why, k + ": must be text")
        r, why = parse(dict(base_, id=None))
        self.assertEqual((r, why), (None, "id: missing"))
        self.assertIsNone(parse(dict(base_, schema=None))[0])
        self.assertIsNone(parse([])[0])
        self.assertIsNone(parse(dict(base_, action="buy", shares=1000000000000, stop=9.0))[0])
        r, why = parse(dict(base_, action="buy", dollars=1e30, stop=9.0))
        self.assertIsNone(r)
        self.assertIn("sane maximum", why)
        self.assertIsNone(parse(dict(base_, action="sell", limit=1e30))[0])

    def test_a485_pause_holds_new_entries_until_resumed(self):
        def run(asks, res=None):
            d = Day()
            d.src.row(9, 59, 30, "PSE", 10.00, 9.50, 11.00, 12.00)
            d.src.flat("PSE", m_of(9, 35), m_of(10, 0), 10.20)
            d.src.bar("PSE", 10, 1, 10.05, 10.05, 9.98, 10.00)
            d.src.flat("PSE", m_of(10, 2), m_of(10, 9), 10.20)
            d.src.bar("PSE", 10, 10, 10.05, 10.05, 9.98, 10.00)
            d.src.flat("PSE", m_of(10, 11), m_of(15, 59), 10.20)
            for m, a in asks:
                d.manual.setdefault(m, []).append(a)
            out = scen.scratch("man_pause")
            d.run("open_momentum", out)
            if res is not None:
                res[:] = d.results
            return [r["time"][11:16] for r in recs(out, "journal.jsonl")
                    if r.get("type") == "fill" and r.get("side") == "BUY"]
        res = []
        self.assertEqual(run([]), ["10:02"])
        self.assertEqual(run([(m_of(9, 50), req("pause", ""))], res), [])
        self.assertEqual(res[0]["status"], "done")
        self.assertEqual(run([(m_of(9, 50), req("pause", "", session="regular")),
                              (m_of(10, 5), req("resume", "", session="regular"))], res), ["10:11"])
        self.assertEqual(run([(m_of(9, 50), req("pause", "", session="pre"))]), ["10:02"])
        self.assertEqual(run([(m_of(10, 1), req("pause", ""))]), ["10:02"])
        run([(m_of(9, 50), req("pause", "", session="lunch")), (m_of(9, 51), req("resume", ""))], res)
        self.assertEqual([r["status"] for r in res], ["refused", "refused"])

    def test_a485_block_and_size(self):
        d = Day()
        for s in ("AAA", "BBB"):
            entry_day(d, s)
        for s in ("AAA", "BBB"):
            d.src.flat(s, m_of(10, 2), m_of(10, 20), 10.10)
        d.src.bar("BBB", 10, 21, 9.60, 9.60, 9.40, 9.45)
        d.manual[m_of(9, 50)] = [req("block", "AAA"), req("size", "", part=0.8), req("size", "BBB", part=0.5),
                                 req("size", "BBB", part=1.5), req("block", "aaa")]
        d.manual[m_of(10, 5)] = [req("pause", ""), req("block", "BBB")]
        d.manual[m_of(10, 6)] = [req("buy", "AAA", shares=100, stop=9.0, limit=10.15)]
        out = scen.scratch("man_block")
        d.run("open_momentum", out)
        f = scen.fills(out)
        self.assertEqual(f.count("BUY 250@10.0 b1"), 1, f)
        self.assertEqual(f.count("SELL 250@9.5 sl"), 1, f)
        self.assertFalse(any(x.startswith("BUY 500") or x.startswith("BUY 400") for x in f))
        self.assertTrue(any(x.startswith("BUY 100@") for x in f))
        self.assertEqual((d.results[2]["status"], d.results[3]["status"], d.results[4]["status"]),
                         ("done", "refused", "error"))

    def test_a485_controls_file(self):
        dr = scen.scratch("man_controls")
        c = OwnerControls()
        c.apply("pause", "", "pre", 0)
        c.apply("block", "XYZ", "", 0)
        ok, _ = c.apply("size", "", "", 0.25)
        self.assertTrue(ok and write_owner_controls(dr, "2026-12-11", c))
        self.assertEqual(read_owner_controls(dr, "2026-12-11").to_json(), c.to_json())
        self.assertTrue(read_owner_controls(dr, "2026-12-14").none())
        self.assertTrue(write_owner_controls(dr, "", c))
        self.assertFalse(read_owner_controls(dr, "2026-12-14").none())
        self.assertEqual((c.sized("ABC", 3), c.sized("ABC", 1)), (1, 1))
        ok, _ = c.apply("size", "", "", 1)
        self.assertTrue(ok)
        self.assertEqual(c.sized("ABC", 3), 3)
        atomic_write(owner_controls_path(dr), "[]")
        self.assertTrue(read_owner_controls(dr, "2026-12-14").none())


if __name__ == "__main__":
    unittest.main()
