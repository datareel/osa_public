# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The trading layer, with the engine's test cases: the risk gate (test_risk), recovery from the journal
(test_journal), the executor (test_executor), the session's and the gate's short side (test_shorts), the per-ticker
cap (test_ticker_cap), the options lean entry filter (test_options_lean), the macro pause (test_macro_pause) and the
extended-hours exit price (test_prod_venue).

Where an engine test names a repository core, the config is built inline here (the cores are not ported yet). The
two executor tests the engine runs through its day runner (entry_hard_ttl, breakeven) are driven bar by bar here in
the runner's order (bars, then fills to the executor, then its on_bar)."""
import json
import os
import unittest

from osa.broker import OrderIntent, OrderType, Purpose, VirtualBroker
from osa.calendar import market as cal
from osa.calendar.macro import load_macro_calendar, major_events_on
from osa.core.json_io import append_jsonl, read_jsonl
from osa.core.types import Bar, Dir, Side, px
from osa.settings.settings import CoreConfig, ExtExitSettings, TradeSettings
from osa.store import FileOptionsLeanSource
from osa.trading import (DayState, EntryPlan, Executor, FixedTickerCap, MarketBook, Offer, OrderVenue, Position,
                          Session, StrategyContext, TickerCapFile, TickerCapMode, TickerCapSettings, TickerExposure,
                          TickerHolders, BookTickerCap, ext_exit_assess, ext_exit_final_due, ext_exit_step,
                          load_ticker_cap, risk_check, ticker_cap_over)
from tests import scen

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))   # the repository root


def bar(t, o, h, l, c, v=100):
    return Bar(t, px(o), px(h), px(l), px(c), v)


def intent(s, side, t, q, limit, stop, p):
    return OrderIntent(symbol=s, side=side, type=t, qty=q, limit=px(limit), stop=px(stop), purpose=p)


def buy(s, price, q, stop):
    return OrderIntent(symbol=s, side=Side.Buy, type=OrderType.Limit, limit=px(price), qty=q, purpose=Purpose.Entry,
                       risk_stop=px(stop))


def market_sell(s, q, purpose=Purpose.Exit):
    return OrderIntent(symbol=s, side=Side.Sell, type=OrderType.Market, qty=q, purpose=purpose)


def cash(c):
    return DayState(cash=px(c))


def journal(folder):
    return read_jsonl(os.path.join(folder, "journal.jsonl"))[0]


def decisions(folder):
    return read_jsonl(os.path.join(folder, "decisions.jsonl"))[0]


# ---------------- the risk gate (test_risk) ----------------

def ts():
    return TradeSettings(max_position_dollars=5000, max_risk_per_trade=100, max_daily_loss=300, max_total_exposure=8000,
                         max_open_positions=2, max_losses_per_day=2, max_trades_per_day=3)


def day0():
    return cash(25000)


class Risk(unittest.TestCase):
    def test_passes_inside_every_limit(self):
        self.assertEqual(risk_check(ts(), buy("A", 10, 400, 9.80), day0(), [], scen.at(10, 0)), "")

    def test_refuses_over_position_and_risk(self):
        now = scen.at(10, 0)
        self.assertEqual(risk_check(ts(), buy("A", 10, 600, 9.95), day0(), [], now), "over max_position_dollars")
        self.assertEqual(risk_check(ts(), buy("A", 10, 400, 9.50), day0(), [], now), "over max_risk_per_trade")
        self.assertEqual(risk_check(ts(), buy("A", 10, 400, 10.0), day0(), [], now), "the stop is not under the buy")

    def test_refuses_outside_the_window(self):
        for hh, mm in ((9, 31), (15, 31), (7, 0)):
            self.assertTrue(risk_check(ts(), buy("A", 10, 100, 9.5), day0(), [], scen.at(hh, mm))
                            .startswith("outside the entry window"))
        e = ts()
        e.extended_hours = True
        self.assertEqual(risk_check(e, buy("A", 10, 100, 9.5), day0(), [], scen.at(7, 0)), "")

    def test_refuses_after_daily_loss_losses_and_trades(self):
        now = scen.at(10, 0)
        d = day0()
        d.realized = px(-300)
        self.assertEqual(risk_check(ts(), buy("A", 10, 100, 9.5), d, [], now), "max_daily_loss reached (-300.0)")
        d = day0()
        d.losses = 2
        self.assertEqual(risk_check(ts(), buy("A", 10, 100, 9.5), d, [], now), "max_losses_per_day reached")
        d = day0()
        d.entries = 3
        self.assertEqual(risk_check(ts(), buy("A", 10, 100, 9.5), d, [], now), "max_trades_per_day reached")

    def test_refuses_over_open_positions_exposure_and_cash(self):
        now = scen.at(10, 0)
        d = day0()
        d.positions["X"] = Position(100, px(10) * 100)
        d.positions["Y"] = Position(100, px(10) * 100)
        self.assertEqual(risk_check(ts(), buy("A", 10, 100, 9.5), d, [], now), "max_open_positions reached")
        self.assertTrue(risk_check(ts(), buy("X", 10, 100, 9.5), d, [], now)
                        .startswith("one entry per position: X is already held"))
        e = day0()
        e.positions["X"] = Position(500, px(10) * 500)
        self.assertEqual(risk_check(ts(), buy("A", 10, 300, 9.8), e, [], now), "")
        self.assertEqual(risk_check(ts(), buy("A", 10, 400, 9.8), e, [], now), "over max_total_exposure")
        t = ts()
        t.max_total_exposure = 8500
        self.assertEqual(risk_check(t, buy("A", 10, 400, 9.8), e, [], now), "over max_total_exposure")
        poor = day0()
        poor.cash = px(1000)
        self.assertEqual(risk_check(ts(), buy("A", 10, 400, 9.8), poor, [], now), "not enough cash")

    def test_price_limits(self):
        now = scen.at(10, 0)
        t = ts()
        t.min_price = 2
        self.assertEqual(risk_check(t, buy("A", 1.5, 100, 1.4), day0(), [], now), "price under min_price")
        t.max_price = 50
        self.assertEqual(risk_check(t, buy("A", 60, 10, 59), day0(), [], now), "price over max_price")

    def test_session_submit_refuses_and_journals(self):
        c = CoreConfig(name="t", trade=ts())
        out = scen.scratch("risk_s")
        s = Session(c, out, scen.day())
        self.assertFalse(s.submit(buy("A", 10, 600, 9.95), scen.at(10, 0)).ok)
        self.assertEqual(s.refusals(), 1)
        recs = journal(out)
        self.assertEqual(len(recs), 1)
        self.assertEqual(recs[0]["type"], "refused")
        self.assertFalse(s.submit(market_sell("A", 10), scen.at(10, 0)).ok)
        # the same refusal again is journaled once
        self.assertFalse(s.submit(buy("A", 10, 600, 9.95), scen.at(10, 1)).ok)
        self.assertEqual(len(journal(out)), 2)

    def test_cash_and_exposure_free_up_after_a_sale(self):
        t = ts()
        t.virtual_cash, t.max_position_dollars, t.max_risk_per_trade = 10000, 8000, 1000
        s = Session(CoreConfig(name="t", trade=t), "", scen.day())
        self.assertTrue(s.submit(buy("A", 10, 800, 9.0), scen.at(10, 0)).ok)
        s.on_bar("A", bar(scen.at(10, 0), 10, 10, 10, 10))
        self.assertEqual(s.held("A"), 800)
        self.assertFalse(s.submit(buy("B", 10, 100, 9.0), scen.at(10, 1)).ok)
        sell = OrderIntent(symbol="A", side=Side.Sell, type=OrderType.Limit, limit=px(10.5), qty=800,
                           purpose=Purpose.Target)
        self.assertTrue(s.submit(sell, scen.at(10, 2)).ok)
        s.on_bar("A", bar(scen.at(10, 2), 10.5, 10.6, 10.5, 10.5))
        self.assertEqual(s.held("A"), 0)
        self.assertEqual(s.day_state().cash, px(10400))
        self.assertTrue(s.submit(buy("B", 10, 800, 9.0), scen.at(10, 3)).ok)


# ---------------- recovery (test_journal) ----------------

def lim(side, sym, p, q, pu, risk_stop=0):
    return OrderIntent(symbol=sym, side=side, type=OrderType.Limit, limit=px(p), qty=q, purpose=pu,
                       risk_stop=px(risk_stop), tag="x")


class Journal(unittest.TestCase):
    def test_recovered_books_equal_live_books(self):
        c = CoreConfig(name="t")
        out = scen.scratch("jr")
        live = Session(c, out, scen.day())
        self.assertTrue(live.submit(lim(Side.Buy, "A", 10, 100, Purpose.Entry, 9.5), scen.at(10, 0)).ok)
        self.assertTrue(live.submit(lim(Side.Buy, "B", 5, 200, Purpose.Entry, 4.8), scen.at(10, 0)).ok)
        live.on_bar("A", bar(scen.at(10, 0), 10, 10, 9.9, 10))
        self.assertTrue(live.submit(lim(Side.Sell, "A", 11, 100, Purpose.Target), scen.at(10, 1)).ok)
        live.on_bar("A", bar(scen.at(10, 1), 11, 11.2, 11, 11.1))
        self.assertTrue(live.submit(lim(Side.Buy, "C", 2, 300, Purpose.Entry, 1.9), scen.at(10, 2)).ok)
        live.on_bar("C", bar(scen.at(10, 2), 2, 2, 2, 2))
        bid = live.submit(lim(Side.Buy, "D", 3, 10, Purpose.Entry, 2.9), scen.at(10, 3)).id
        live.cancel(bid, scen.at(10, 4), "test")
        back = Session(c, out, scen.day())
        self.assertTrue(back.recover())
        a, b = live.day_state(), back.day_state()
        self.assertEqual((a.cash, a.realized, a.entries, len(a.closed)), (b.cash, b.realized, b.entries, len(b.closed)))
        self.assertEqual(a.realized, px(100))
        self.assertEqual(back.held("C"), 300)
        self.assertEqual(back.held("A"), 0)
        self.assertEqual(len(live.open_orders()), len(back.open_orders()))
        self.assertEqual(len(back.open_orders()), 1)
        f1 = live.on_bar("B", bar(scen.at(10, 5), 5, 5, 4.9, 5))
        f2 = back.on_bar("B", bar(scen.at(10, 5), 5, 5, 4.9, 5))
        self.assertEqual(len(f1), len(f2))
        self.assertEqual(live.submit(lim(Side.Buy, "E", 4, 10, Purpose.Entry, 3.9), scen.at(10, 6)).id,
                         back.submit(lim(Side.Buy, "E", 4, 10, Purpose.Entry, 3.9), scen.at(10, 6)).id)

    def test_a_bad_journal_line_is_reported(self):
        out = scen.scratch("jr_bad")
        s = Session(CoreConfig(name="t"), out, scen.day())
        s.submit(lim(Side.Buy, "A", 10, 100, Purpose.Entry, 9.5), scen.at(10, 0))
        with open(os.path.join(out, "journal.jsonl"), "a") as f:
            f.write("{not json\n")
        r = Session(CoreConfig(name="t"), out, scen.day()).recover()
        self.assertFalse(r)
        self.assertIn("bad line", r.why)

    def test_torn_last_line_is_not_damage(self):
        p = os.path.join(scen.scratch("jr_torn"), "j.jsonl")
        append_jsonl(p, {"a": 1})
        with open(p, "a") as f:
            f.write('{"a": 2, "b"')
        v, bad = read_jsonl(p)
        self.assertEqual((len(v), bad), (1, 0))

    def test_concurrent_appends_never_read_as_bad(self):
        p = os.path.join(scen.scratch("jr_conc"), "j.jsonl")
        n = 3000
        kid = os.fork()
        if kid == 0:
            try:
                pad = "x" * 300
                for i in range(n):
                    append_jsonl(p, {"i": i, "pad": pad})
            finally:
                os._exit(0)
        last, worst, ordered = 0, 0, True
        for _ in range(400):
            v, bad = read_jsonl(p)
            worst = max(worst, bad)
            if len(v) < last or any(r["i"] != i for i, r in enumerate(v)):
                ordered = False
            last = len(v)
        os.waitpid(kid, 0)
        self.assertEqual(worst, 0)
        self.assertTrue(ordered)
        self.assertEqual(len(read_jsonl(p)[0]), n)


# ---------------- the executor (test_executor) ----------------

def base():
    return CoreConfig(name="t", trade=TradeSettings(max_position_dollars=10000, max_risk_per_trade=100,
                                                     max_total_exposure=25000, max_open_positions=5,
                                                     split_min_reward_risk=99))


class Rig:
    def __init__(self, c, folder=""):
        self.s = Session(c, folder, scen.day())
        self.book = MarketBook()
        self.ex = Executor()

    def ctx(self, now):
        return StrategyContext(self.s, self.book, now)

    def offer(self, b, stop, t1, add=0, sym="A", side=Dir.Long, now=None):
        p = EntryPlan(symbol=sym, side=side, buy=px(b), stop=px(stop), t1=px(t1), t2=px(t1), add=px(add))
        return self.ex.offer(self.ctx(now or scen.at(10, 0)), p)

    def orders(self):
        return self.s.open_orders()

    def feed(self, sym, b):
        """One bar in the day runner's order: the book, the session's fills to the executor, then its on_bar."""
        self.book.add(sym, b)
        fills = self.s.on_bar(sym, b)
        ctx = self.ctx(b.t + 60)
        for f in fills:
            self.ex.on_fill(ctx, f)
        self.ex.on_bar(ctx, sym, b)
        return fills


class StopVenue(OrderVenue):
    """The broker refuses every stop order when reject_stops; a cancel is answered "pending" when pending_cancel."""

    def __init__(self):
        self.reject_stops = self.pending_cancel = False

    def pre_submit(self, o, s, now):
        return ""

    def send(self, o, s, now):
        return "broker reject: the stop was refused (test)" if self.reject_stops and o.in_.type == OrderType.Stop else ""

    def cancel(self, o, s, now):
        return not self.pending_cancel

    def poll(self, s, now, last):
        return []

    def describe(self):
        return "stop test"


def stop_qty(s, sym):
    return sum(o.in_.qty for o in s.open_orders(sym) if o.in_.side == Side.Sell and o.in_.type == OrderType.Stop)


def market_exit(s, sym):
    return any(o.in_.side == Side.Sell and o.in_.type == OrderType.Market and o.in_.purpose == Purpose.Exit
               for o in s.open_orders(sym))


class ExecutorTests(unittest.TestCase):
    def test_level_checks(self):
        r = Rig(base())
        self.assertEqual(r.offer(10, 10, 11).reason, "the stop is not under the buy")
        self.assertEqual(r.offer(10, 9, 10).reason, "target 1 is not over the buy")
        self.assertEqual(r.offer(10, 9, 11).status, Offer.Placed)
        self.assertEqual(r.offer(10, 9, 11).reason, "working")

    def test_stop_distance_and_reward_risk(self):
        c = base()
        c.trade.max_stop_pct, c.trade.min_entry_reward_risk = 5, 2
        r = Rig(c)
        self.assertEqual(r.offer(10, 9.40, 12).reason, "the stop is farther than max_stop_pct")
        self.assertEqual(r.offer(10, 9.60, 10.70).reason, "reward/risk under min_entry_reward_risk")
        self.assertEqual(r.offer(10, 9.60, 10.80).status, Offer.Placed)
        self.assertEqual(r.orders()[0].in_.qty, 250)

    def test_min_stop_widens(self):
        c = base()
        c.trade.min_stop_pct = 4
        r = Rig(c)
        self.assertEqual(r.offer(10, 9.90, 11).status, Offer.Placed)
        self.assertEqual(r.orders()[0].in_.qty, 250)
        self.assertEqual(r.orders()[0].in_.risk_stop, px(9.60))

    def test_sizing_by_cost_cash_and_max_shares(self):
        c = base()
        c.trade.max_risk_per_trade = 10000
        r = Rig(c)
        r.offer(10, 9, 11)
        self.assertEqual(r.orders()[0].in_.qty, 1000)
        d = base()
        d.trade.max_shares = 30
        q = Rig(d)
        q.offer(10, 9, 11)
        self.assertEqual(q.orders()[0].in_.qty, 30)

    def test_missed_entry_half_or_refuse(self):
        r = Rig(base())
        r.book.add("A", bar(scen.at(9, 59), 11, 11, 11, 11, 1))
        r.offer(10, 9, 11)
        self.assertEqual(r.orders()[0].in_.qty, 50)
        c = base()
        c.trade.missed_entry = "refuse"
        q = Rig(c)
        q.book.add("A", bar(scen.at(9, 59), 11, 11, 11, 11, 1))
        self.assertEqual(q.offer(10, 9, 11).reason, "missed: the price is at target 1")

    def test_one_leg_even_with_an_add_price(self):
        r = Rig(base())
        self.assertEqual(r.offer(10, 9, 11, 9.5).reason, "placed")
        self.assertEqual(len(r.orders()), 1)

    def test_price_qty_tiers_cap_the_shares(self):
        c = base()
        c.trade.max_risk_per_trade = 10000
        c.trade.price_qty_tiers = [(100.0, 10), (5.0, 300), (0.0, 500)]
        r = Rig(c)
        r.offer(10, 9, 11)
        self.assertEqual(r.orders()[0].in_.qty, 300)

    def test_entry_hard_ttl(self):
        c = base()
        c.trade.entry_ttl_min, c.trade.entry_ttl_hard_min = 0, 30
        r = Rig(c)
        self.assertEqual(r.offer(10.00, 9.50, 11.00).status, Offer.Placed)
        fills = []
        for m in range(10 * 60, 11 * 60 + 1):
            p = 10.05 if m <= 10 * 60 + 40 else 9.90
            fills += r.feed("A", bar(cal.from_et(scen.day(), m), p, p, p, p, 1000))
        self.assertEqual(fills, [])
        self.assertEqual(r.orders(), [])

    # CHANGELOG A97 (12/17-12/18, core public): an entry whose ticker gets no bars was never aged (the time limit ran
    # only in the bar handler), so it worked to the 15:55 flatten and held a max_open_positions slot all day. Now it
    # expires at entry_ttl_hard_min ("entry expired (no bars)") and the slot goes to the next row.
    def test_entry_with_no_bars_expires_and_frees_the_slot(self):
        from osa.cores.runner import run_day
        src = scen.Source()
        src.row(10, 0, 0, "NOBAR", 10.00, 9.50, 11.00, 11.00)    # no bar of NOBAR all day
        src.row(10, 5, 0, "OTHER", 20.00, 19.00, 22.00, 22.00)   # waits: max_open_positions 1
        src.flat("OTHER", 10 * 60, 10 * 60 + 39, 20.05)
        src.bar("OTHER", 10, 40, 20.05, 20.05, 19.95, 20.00)     # the buy at 20.00 fills here (once placed)
        src.flat("OTHER", 10 * 60 + 41, 15 * 60 + 59, 20.00)
        c = base()
        c.trade.max_open_positions = 1
        c.trade.entry_ttl_min, c.trade.entry_ttl_away_pct, c.trade.entry_ttl_hard_min = 15, 1.5, 30
        out = scen.scratch("ex_ttl_nobars")
        s = run_day(c, src, scen.day(), out)
        sym, nobar_cancel, nobar_cancel_t, other_bought = {}, "", "", False
        for r in read_jsonl(os.path.join(out, "journal.jsonl"))[0]:
            t = r.get("type", "")
            if t == "order":
                sym[r["id"]] = r.get("symbol", "")
            if t == "cancel" and sym.get(r["id"]) == "NOBAR":
                nobar_cancel, nobar_cancel_t = r.get("why", ""), r.get("time", "")
            if t == "fill" and r.get("symbol") == "OTHER" and r.get("side") == "BUY":
                other_bought = True
        self.assertEqual(nobar_cancel, "entry expired (no bars)")
        self.assertEqual(nobar_cancel_t, cal.et_iso(scen.at(10, 30)))
        self.assertTrue(other_bought)
        self.assertGreaterEqual(s.fills, 1)

    def test_orphaned_entry_order_expires(self):
        # the same with the entry's track lost (an orphaned working entry order): the clock cancels it at the hard
        # limit too
        c = base()
        c.trade.entry_ttl_hard_min = 30
        r = Rig(c)
        o = OrderIntent(symbol="ORPH", side=Side.Buy, type=OrderType.Limit, limit=px(10), qty=10,
                        purpose=Purpose.Entry, tag="b1", risk_stop=px(9))
        self.assertTrue(r.ctx(scen.at(10, 0)).submit(o).ok)   # not through the executor: no track
        self.assertEqual(r.offer(20, 19, 22, sym="TRK").status, Offer.Placed)   # tracked, no bars either
        r.ex.on_clock(r.ctx(scen.at(10, 29)))
        self.assertEqual(len(r.orders()), 2)   # 29 minutes: both work (no price: the away test waits for the hard limit)
        r.ex.on_clock(r.ctx(scen.at(10, 30)))
        self.assertEqual(len(r.orders()), 0)
        self.assertFalse(r.ex.working("TRK"))

    def test_entry_ttl_away_runs_without_a_bar(self):
        # the soft limit with a price but no bar this minute: entry_ttl_min and entry_ttl_away_pct still apply
        c = base()
        c.trade.entry_ttl_min, c.trade.entry_ttl_away_pct, c.trade.entry_ttl_hard_min = 15, 1.5, 30
        r = Rig(c)
        r.book.add("A", bar(scen.at(9, 59), 10.50, 10.50, 10.50, 10.50, 1))
        self.assertEqual(r.offer(10, 9, 12).status, Offer.Placed)
        r.ex.on_clock(r.ctx(scen.at(10, 14)))
        self.assertTrue(r.ex.working("A"))
        r.ex.on_clock(r.ctx(scen.at(10, 15)))   # 15 minutes, the last price 5% over the buy: expired
        self.assertFalse(r.ex.working("A"))
        self.assertEqual(len(r.orders()), 0)

    def test_ai_virtual_entry_does_not_expire_on_the_clock(self):
        # C8: an AI core in virtual keeps no entry time limit, tracked or not, bars or none
        from osa.trading.session import GateMode, gate_mode
        c = base()
        c.model, c.run_mode = "ai_trader", "virtual"
        c.trade.entry_ttl_min, c.trade.entry_ttl_hard_min = 15, 30
        self.assertEqual(gate_mode(c), GateMode.AiVirtualFree)
        r = Rig(c)
        p = EntryPlan(symbol="AI", buy=px(10), stop=px(9), t1=px(12), shares=10, own_risk=True)
        self.assertEqual(r.ex.offer(r.ctx(scen.at(10, 0)), p).status, Offer.Placed)
        for m in (30, 60, 300):
            r.ex.on_clock(r.ctx(scen.at(10, 0) + m * 60))
        self.assertTrue(r.ex.working("AI"))
        self.assertEqual(len(r.orders()), 1)

    # cancel_entries_at_cutoff_since: from that time a rules core's working entry is cancelled at the last entry time
    # (a 09:35 short filled at 12:49, 19 minutes after its 12:30 cutoff). The day before it, an AI core and a fill
    # made before the cutoff are untouched.
    @staticmethod
    def cutoff_cfg(since):
        c = base()
        c.trade.entry_end = 12 * 60 + 30
        c.trade.flatten_at = 15 * 60 + 55
        c.trade.entry_ttl_min = 0
        c.trade.entry_ttl_hard_min = 0
        c.trade.cancel_entries_at_cutoff_since = since
        return c

    def test_entry_cutoff_cancels_a_working_entry(self):
        from osa.settings.settings import et_stamp
        r = Rig(self.cutoff_cfg("2026-12-11 04:00"))   # scen.day() is 12/11
        self.assertEqual(r.offer(10, 9, 12).status, Offer.Placed)
        r.ex.on_clock(r.ctx(scen.at(12, 29)))
        self.assertTrue(r.ex.working("A"))
        r.ex.on_clock(r.ctx(scen.at(12, 30)))
        self.assertFalse(r.ex.working("A"))
        self.assertEqual(len(r.orders()), 0)
        before = Rig(self.cutoff_cfg("2026-12-12 04:00"))   # the day before its time: as it ran, the entry keeps working
        self.assertEqual(before.offer(10, 9, 12).status, Offer.Placed)
        before.ex.on_clock(before.ctx(scen.at(12, 30)))
        self.assertTrue(before.ex.working("A"))
        off = Rig(self.cutoff_cfg(""))   # "" never
        self.assertEqual(off.offer(10, 9, 12).status, Offer.Placed)
        off.ex.on_clock(off.ctx(scen.at(15, 0)))
        self.assertTrue(off.ex.working("A"))
        self.assertEqual(TradeSettings().cancel_entries_at_cutoff_since, "2026-12-28 04:00")   # 12/24 replays as it ran
        self.assertLess(et_stamp("2026-12-24 19:59"), et_stamp(TradeSettings().cancel_entries_at_cutoff_since))

    def test_entry_cutoff_keeps_an_ai_core_and_an_orphan_goes(self):
        from osa.trading.session import GateMode, gate_mode
        a = self.cutoff_cfg("2026-12-11 04:00")
        a.model, a.run_mode = "ai_trader", "paper"   # not virtual-free: only the AI exemption keeps it
        self.assertNotEqual(gate_mode(a), GateMode.AiVirtualFree)
        r = Rig(a)
        p = EntryPlan(symbol="AI", buy=px(10), stop=px(9), t1=px(12), shares=10, own_risk=True)
        self.assertEqual(r.ex.offer(r.ctx(scen.at(10, 0)), p).status, Offer.Placed)
        r.ex.on_clock(r.ctx(scen.at(12, 31)))
        self.assertTrue(r.ex.working("AI"))
        o = Rig(self.cutoff_cfg("2026-12-11 04:00"))   # a rules core's entry with no track, and a manual buy
        oi = OrderIntent(symbol="ORPH", side=Side.Buy, type=OrderType.Limit, limit=px(10), qty=10,
                         purpose=Purpose.Entry, tag="b1", risk_stop=px(9))
        s0 = o.ctx(scen.at(10, 0))
        self.assertTrue(s0.submit(oi).ok)
        man = OrderIntent(symbol="MAN", side=Side.Buy, type=OrderType.Limit, limit=px(10), qty=10,
                          purpose=Purpose.Entry, tag="manual", risk_stop=px(9))
        self.assertTrue(s0.submit(man).ok)
        o.ex.on_clock(o.ctx(scen.at(12, 30)))
        self.assertEqual(len(o.orders()), 1)
        self.assertEqual(o.orders()[0].in_.symbol, "MAN")

    def test_entry_cutoff_leaves_a_live_core_by_default(self):
        # a live rules core is untouched unless cancel_entries_at_cutoff_live (the owner's call, off by default)
        from osa.settings.settings import load_core_config
        lc = self.cutoff_cfg("2026-12-11 04:00")
        lc.run_mode = "live"
        self.assertFalse(lc.trade.cancel_entries_at_cutoff_live)
        r = Rig(lc)
        self.assertEqual(r.offer(10, 9, 12).status, Offer.Placed)
        r.ex.on_clock(r.ctx(scen.at(12, 30)))
        self.assertTrue(r.ex.working("A"))
        lc = self.cutoff_cfg("2026-12-11 04:00")
        lc.run_mode = "live"
        lc.trade.cancel_entries_at_cutoff_live = True
        on = Rig(lc)
        self.assertEqual(on.offer(10, 9, 12).status, Offer.Placed)
        on.ex.on_clock(on.ctx(scen.at(12, 30)))
        self.assertFalse(on.ex.working("A"))
        x, e = load_core_config({"name": "t", "model": "sip_rules", "settings": {"cancel_entries_at_cutoff_live": True}})
        self.assertEqual(e, [])
        self.assertTrue(x.trade.cancel_entries_at_cutoff_live)

    def test_entry_cutoff_keeps_a_fill_made_before_it(self):
        from osa.cores.runner import run_day
        from osa.settings.settings import load_core_config
        src = scen.Source()
        src.row(10, 0, 0, "FIL", 10.00, 9.00, 13.00, 13.00)
        src.bar("FIL", 10, 1, 10.00, 10.00, 9.95, 10.00)   # bought before the cutoff
        src.flat("FIL", 10 * 60 + 2, 15 * 60 + 59, 10.20)
        out = scen.scratch("ex_cutoff_fill")
        d = run_day(self.cutoff_cfg("2026-12-11 04:00"), src, scen.day(), out)
        self.assertGreaterEqual(d.fills, 1)
        bought = cut = False
        for j in journal(out):
            if j.get("type") == "fill" and j.get("side") == "BUY":
                bought = True
            if j.get("type") == "cancel" and "last entry time" in j.get("why", ""):
                cut = True
        self.assertTrue(bought)
        self.assertFalse(cut)   # the position's stop and target are exits: never cancelled by the cutoff
        x, e = load_core_config({"name": "t", "model": "sip_rules", "settings": {"cancel_entries_at_cutoff_since": ""}})
        self.assertEqual(e, [])
        self.assertEqual(x.trade.cancel_entries_at_cutoff_since, "")
        x, e = load_core_config({"name": "t", "model": "sip_rules",
                                 "settings": {"cancel_entries_at_cutoff_since": "12/28"}})
        self.assertTrue(e)

    def test_breakeven_moves_the_stop_up(self):
        c = base()
        c.trade.breakeven_at_r = 1
        r = Rig(c)
        self.assertEqual(r.offer(10.00, 9.00, 13.00, sym="BE").status, Offer.Placed)
        r.feed("BE", bar(scen.at(10, 1), 10.00, 10.00, 9.95, 10.00, 1000))
        self.assertEqual(r.s.held("BE"), 100)
        r.feed("BE", bar(scen.at(10, 2), 10.50, 11.00, 10.50, 10.90, 1000))
        r.feed("BE", bar(scen.at(10, 3), 10.20, 10.20, 9.80, 9.90, 1000))
        st = r.s.day_state()
        self.assertEqual(st.realized, 0)
        self.assertEqual(len(st.closed), 1)
        self.assertEqual(r.orders(), [])

    def test_a_refused_stop_closes_the_position(self):
        r = Rig(base())
        v = StopVenue()
        v.reject_stops = True
        r.s.set_venue(v)
        self.assertEqual(r.offer(10, 9, 11).status, Offer.Placed)
        oid = r.orders()[0].id
        t = scen.at(10, 1)
        f, ok = r.s.external_fill(oid, 100, px(10), t, True)
        self.assertTrue(ok)
        seen = []
        from osa.trading import audit_hooks
        audit_hooks.listeners.append(lambda kind, fields: seen.append(kind))
        try:
            r.ex.on_fill(r.ctx(t), f)
        finally:
            audit_hooks.listeners.clear()
        self.assertEqual(r.s.held("A"), 100)
        self.assertEqual(stop_qty(r.s, "A"), 0)
        self.assertTrue(market_exit(r.s, "A"))
        self.assertIn("stop_failed", seen)

    def test_a_resize_waiting_on_a_pending_cancel_places_the_stop_again(self):
        r = Rig(base())
        v = StopVenue()
        r.s.set_venue(v)
        self.assertEqual(r.offer(10, 9, 11).status, Offer.Placed)
        oid = r.orders()[0].id
        t = scen.at(10, 1)
        f1, ok = r.s.external_fill(oid, 50, px(10), t, False)
        r.ex.on_fill(r.ctx(t), f1)
        self.assertEqual(stop_qty(r.s, "A"), 50)
        old_stop = [o.id for o in r.s.open_orders("A") if o.in_.type == OrderType.Stop][0]
        v.pending_cancel = True
        f2, ok = r.s.external_fill(oid, 50, px(10), t + 30, True)
        r.ex.on_fill(r.ctx(t + 30), f2)
        self.assertEqual(r.s.held("A"), 100)
        self.assertFalse(market_exit(r.s, "A"))
        self.assertEqual(stop_qty(r.s, "A"), 50)
        v.pending_cancel = False
        r.s.external_end(old_stop, "broker canceled", t + 60)
        tb = scen.at(10, 2)
        r.ex.on_bar(r.ctx(tb), "A", bar(tb, 10, 10, 10, 10))
        self.assertEqual(stop_qty(r.s, "A"), 100)
        self.assertFalse(market_exit(r.s, "A"))

    def test_trail_and_ema_closes_exit(self):
        c = base()
        c.trade.exit_trail, c.trade.trail_activate_r, c.trade.trail_stop_r, c.trade.trail_closes = True, 1, 0, 2
        r = Rig(c)
        self.assertEqual(r.offer(10.00, 9.00, 13.00).status, Offer.Placed)
        r.feed("A", bar(scen.at(10, 0), 10, 10, 10, 10))
        r.feed("A", bar(scen.at(10, 1), 11, 11.2, 11, 11.1))        # 1.2R: the trail takes over, targets off
        self.assertFalse(any(o.in_.purpose == Purpose.Target for o in r.orders()))
        for m in range(2, 15):                                     # three 5m buckets falling under the EMA9
            p = 11.1 if m < 5 else (10.5 if m < 10 else 10.2)
            r.feed("A", bar(scen.at(10, m), p, p, p, p))
        self.assertTrue(market_exit(r.s, "A"))


# ---------------- the manual switches (docs/manual_switches.md): off by default, rules cores only ----------------

def sw_entry(sym, buy, stop, t1, source, side=Dir.Long):
    return EntryPlan(symbol=sym, side=side, buy=px(buy), stop=px(stop), t1=px(t1), t2=px(t1), source=source)


def offer_at_ten(r, p):
    return r.ex.offer(r.ctx(scen.at(10, 0)), p)


def ai_paper():
    """An AI Trader in paper: its plans go through the rules path (not the virtual own-risk one), so only the AI
    exemption keeps a switch off it."""
    c = base()
    c.model, c.run_mode = "ai_trader", "paper"
    return c


def with_shorts(c):
    c.trade.allow_short = True
    return c


def target_limit(s, sym):
    for o in s.open_orders(sym):
        if o.in_.purpose == Purpose.Target:
            return o.in_.limit
    return 0


def cover_exit(s, sym):
    return any(o.in_.side == Side.Cover and o.in_.type == OrderType.Market and o.in_.purpose == Purpose.Exit
               for o in s.open_orders(sym))


def fill_entry(tc, r, sym, price):
    """The entry of sym filled in full at price at 10:01 (a venue set: the stop and the targets only rest)."""
    oid = q = 0
    for o in r.s.open_orders(sym):
        if o.in_.purpose == Purpose.Entry:
            oid, q = o.id, o.in_.qty
    tc.assertNotEqual(oid, 0)
    f, ok = r.s.external_fill(oid, q, price, scen.at(10, 1), True)
    tc.assertTrue(ok)
    r.ex.on_fill(r.ctx(scen.at(10, 1)), f)


def hold_a(tc, r, v):
    r.s.set_venue(v)
    tc.assertEqual(r.offer(10, 9, 11).status, Offer.Placed)
    t = scen.at(10, 1)
    f, ok = r.s.external_fill(r.orders()[0].id, 100, px(10), t, True)
    tc.assertTrue(ok)
    r.ex.on_fill(r.ctx(t), f)


def flat_bar(minute, p):
    return bar(scen.at(10, minute), p, p, p, p)


class ManualSwitchesExecutor(unittest.TestCase):
    def test_entry_types_off_refuses_the_named_entry_rule(self):
        self.assertEqual(TradeSettings().entry_types_off, [])
        off = Rig(base())
        self.assertEqual(offer_at_ten(off, sw_entry("QZA", 10, 9, 11, "sip_plan")).status, Offer.Placed)
        c = base()
        c.trade.entry_types_off = ["sip_plan"]
        on = Rig(c)
        r = offer_at_ten(on, sw_entry("QZA", 10, 9, 11, "sip_plan"))
        self.assertEqual((r.status, r.reason), (Offer.Refused, "entry type sip_plan off (entry_types_off)"))
        self.assertEqual(on.orders(), [])
        self.assertEqual(offer_at_ten(on, sw_entry("QZB", 10, 9, 11, "confirm_break")).status, Offer.Placed)
        sc = with_shorts(base())
        sc.trade.entry_types_off = ["sip_short_plan"]
        sh = Rig(sc)
        self.assertEqual(offer_at_ten(sh, sw_entry("QZS", 10, 11, 9, "sip_short_plan", Dir.Short)).reason,
                         "entry type sip_short_plan off (entry_types_off)")
        self.assertEqual(offer_at_ten(sh, sw_entry("QZT", 10, 11, 9, "short_trap", Dir.Short)).status, Offer.Placed)
        ai = ai_paper()
        ai.trade.entry_types_off = ["sip_plan"]
        a = Rig(ai)
        self.assertEqual(offer_at_ten(a, sw_entry("QZA", 10, 9, 11, "sip_plan")).status, Offer.Placed)   # AI: never

    def test_max_target_r_pulls_the_targets_in(self):
        # max_target_r 2: buy 10.00, stop 9.00 (1 R), target 15.00 (5 R): target 1 pulled in to 12.00 (2 R), and the
        # target order rests there once bought. A target inside 2 R is kept; a short is mirrored; off or AI: as planned
        self.assertEqual(TradeSettings().max_target_r, 0.0)
        r = Rig(base())
        r.s.set_venue(StopVenue())
        self.assertEqual(offer_at_ten(r, sw_entry("QZA", 10, 9, 15, "sip_plan")).reason, "placed")
        fill_entry(self, r, "QZA", px(10))
        self.assertEqual(target_limit(r.s, "QZA"), px(15))
        c = base()
        c.trade.max_target_r = 2
        r = Rig(c)
        r.s.set_venue(StopVenue())
        self.assertEqual(offer_at_ten(r, sw_entry("QZA", 10, 9, 15, "sip_plan")).reason,
                         "placed; max_target_r: target 1 15 -> 12 (2 R)")
        fill_entry(self, r, "QZA", px(10))
        self.assertEqual(target_limit(r.s, "QZA"), px(12))
        self.assertEqual(offer_at_ten(r, sw_entry("QZB", 10, 9, 11.5, "sip_plan")).reason, "placed")   # 1.5 R: kept
        r = Rig(with_shorts(c))
        self.assertEqual(offer_at_ten(r, sw_entry("QZS", 10, 11, 5, "sip_short_plan", Dir.Short)).reason,
                         "placed; max_target_r: target 1 5 -> 8 (2 R)")
        ai = ai_paper()
        ai.trade.max_target_r = 2
        a = Rig(ai)
        self.assertEqual(offer_at_ten(a, sw_entry("QZA", 10, 9, 15, "ai")).reason, "placed")

    def test_max_loss_r_closes_the_position_at_n_r(self):
        # max_loss_r 1: 100 A bought at 10.00, stop 9.00 (1 R), the stop resting at the broker unfilled: a close at
        # 9.05 (0.95 R) keeps it; one at 8.90 (1.1 R) closes it at the market (its stop cancelled). Off, an AI core and
        # a manual order: never; a short is mirrored (a close of 11.10 over a 10.00 sale with its stop at 11.00)
        self.assertEqual(TradeSettings().max_loss_r, 0.0)
        r = Rig(base())
        hold_a(self, r, StopVenue())
        r.ex.on_bar(r.ctx(scen.at(10, 2)), "A", flat_bar(2, 8.90))
        self.assertFalse(market_exit(r.s, "A"))   # off: the stop's own business
        self.assertEqual(stop_qty(r.s, "A"), 100)
        c = base()
        c.trade.max_loss_r = 1
        r = Rig(c)
        hold_a(self, r, StopVenue())
        r.ex.on_bar(r.ctx(scen.at(10, 2)), "A", flat_bar(2, 9.05))
        self.assertFalse(market_exit(r.s, "A"))
        r.ex.on_bar(r.ctx(scen.at(10, 3)), "A", flat_bar(3, 8.90))
        self.assertTrue(market_exit(r.s, "A"))
        self.assertEqual(stop_qty(r.s, "A"), 0)
        ai = ai_paper()
        ai.trade.max_loss_r = 1
        r = Rig(ai)
        hold_a(self, r, StopVenue())
        r.ex.on_bar(r.ctx(scen.at(10, 2)), "A", flat_bar(2, 8.90))
        self.assertFalse(market_exit(r.s, "A"))   # AI cores: never
        r = Rig(c)
        r.s.set_venue(StopVenue())
        m = sw_entry("QZM", 10, 9, 11, "manual")
        m.shares = 100
        self.assertEqual(r.ex.manual_entry(r.ctx(scen.at(10, 0)), m).status, "placed")
        fill_entry(self, r, "QZM", px(10))
        r.ex.on_bar(r.ctx(scen.at(10, 2)), "QZM", flat_bar(2, 8.90))
        self.assertFalse(market_exit(r.s, "QZM"))   # the owner's manual order: never
        r = Rig(with_shorts(c))
        r.s.set_venue(StopVenue())
        self.assertEqual(offer_at_ten(r, sw_entry("QZS", 10, 11, 9, "sip_short_plan", Dir.Short)).status, Offer.Placed)
        fill_entry(self, r, "QZS", px(10))
        self.assertEqual(r.s.held_short("QZS"), 100)
        r.ex.on_bar(r.ctx(scen.at(10, 2)), "QZS", flat_bar(2, 10.95))
        self.assertFalse(cover_exit(r.s, "QZS"))
        r.ex.on_bar(r.ctx(scen.at(10, 3)), "QZS", flat_bar(3, 11.10))
        self.assertTrue(cover_exit(r.s, "QZS"))


# ---------------- the short side (test_shorts) ----------------

def short_cfg():
    return CoreConfig(name="t", trade=TradeSettings(allow_short=True, max_position_dollars=10000, max_risk_per_trade=500,
                                                     max_total_exposure=25000, max_open_positions=2,
                                                     short_max_positions=2, split_min_reward_risk=99))


def short_entry(s, price, q, stop):
    o = intent(s, Side.Short, OrderType.Limit, q, price, 0, Purpose.Entry)
    o.risk_stop = px(stop)
    return o


def long_entry(s, price, q, stop):
    o = intent(s, Side.Buy, OrderType.Limit, q, price, 0, Purpose.Entry)
    o.risk_stop = px(stop)
    return o


class PassVenue(OrderVenue):
    def pre_submit(self, o, s, now):
        return ""

    def send(self, o, s, now):
        return ""

    def cancel(self, o, s, now):
        return True

    def poll(self, s, now, last):
        return []

    def describe(self):
        return "pass"


class Shorts(unittest.TestCase):
    def test_session_short_cash_and_pnl(self):
        s = Session(short_cfg(), "", scen.day())
        t0 = scen.at(10, 0)
        self.assertTrue(s.submit(short_entry("A", 10.00, 100, 10.50), t0).ok)
        s.on_bar("A", bar(t0, 10, 10, 10, 10, 1000))
        self.assertEqual((s.held_short("A"), s.held("A")), (100, 0))
        self.assertEqual(s.day_state().cash, px(24500))
        self.assertEqual(s.day_state().entries, 1)
        self.assertFalse(s.submit(intent("A", Side.Cover, OrderType.Limit, 101, 9.00, 0, Purpose.Target), t0 + 60).ok)
        self.assertFalse(s.submit(intent("A", Side.Sell, OrderType.Limit, 100, 9.00, 0, Purpose.Target), t0 + 60).ok)
        self.assertTrue(s.submit(intent("A", Side.Cover, OrderType.Limit, 100, 9.00, 0, Purpose.Target), t0 + 60).ok)
        s.on_bar("A", bar(t0 + 60, 9.10, 9.10, 8.90, 9.00, 1000))
        st = s.day_state()
        self.assertEqual(s.held_short("A"), 0)
        self.assertEqual(st.cash, px(25100))
        self.assertEqual(st.realized, px(100))
        self.assertEqual(len(st.closed), 1)
        self.assertEqual(st.closed[0].side, Dir.Short)
        self.assertEqual(st.losses, 0)

    def test_session_short_recovery(self):
        d = scen.scratch("sh_recover")
        t0 = scen.at(10, 0)
        s = Session(short_cfg(), d, scen.day())
        self.assertTrue(s.submit(short_entry("A", 10.00, 200, 10.50), t0).ok)
        s.on_bar("A", bar(t0, 10.00, 10.10, 9.90, 10.00, 1000))
        self.assertTrue(s.submit(intent("A", Side.Cover, OrderType.Stop, 200, 0, 10.50, Purpose.Stop), t0 + 60).ok)
        r = Session(short_cfg(), d, scen.day())
        self.assertTrue(r.recover())
        self.assertEqual(r.held_short("A"), 200)
        self.assertEqual(r.day_state().cash, px(25000 - 1000))
        self.assertEqual(len(r.open_orders("A")), 1)
        self.assertEqual(r.open_orders("A")[0].in_.side, Side.Cover)

    def test_risk_short_rules(self):
        t = short_cfg().trade
        now = scen.at(10, 0)
        self.assertEqual(risk_check(t, short_entry("A", 10, 400, 10.50), cash(25000), [], now), "")
        self.assertEqual(risk_check(t, short_entry("A", 10, 400, 10.00), cash(25000), [], now),
                         "the stop is not over the sale")
        self.assertEqual(risk_check(t, short_entry("A", 10, 400, 11.50), cash(25000), [], now), "over max_risk_per_trade")
        off = short_cfg().trade
        off.allow_short = False
        self.assertEqual(risk_check(off, short_entry("A", 10, 400, 10.50), cash(25000), [], now), "allow_short is off")
        htb = short_cfg().trade
        htb.hard_to_borrow = ["A"]
        self.assertEqual(risk_check(htb, short_entry("A", 10, 400, 10.50), cash(25000), [], now), "hard to borrow")
        self.assertEqual(risk_check(htb, short_entry("B", 10, 400, 10.50), cash(25000), [], now), "")
        d = cash(20000)
        d.positions["A"] = Position(100, px(1000))
        self.assertEqual(risk_check(t, short_entry("A", 10, 100, 10.50), d, [], now),
                         "held long: a short sale would sell those shares")
        e = cash(24500)
        e.shorts["B"] = Position(100, px(1000), 0, px(1500))
        self.assertEqual(risk_check(t, long_entry("B", 10, 100, 9.50), e, [], now), "held short: a buy would cover it")
        self.assertTrue(risk_check(t, short_entry("A", 10, 400, 10.50), cash(25000), [], scen.at(9, 31))
                        .startswith("outside the entry window"))

    def test_risk_short_cash_and_exposure(self):
        t = short_cfg().trade
        now = scen.at(10, 0)
        d = cash(5000)
        d.positions["L"] = Position(2000, px(20000))
        t.max_open_positions = 5
        self.assertEqual(risk_check(t, short_entry("S", 10, 600, 10.20), d, [], now), "over max_total_exposure")
        self.assertEqual(risk_check(t, short_entry("S", 10, 500, 10.20), d, [], now), "")
        e = cash(2000)
        e.positions["L"] = Position(1000, px(10000))
        self.assertEqual(risk_check(t, short_entry("S", 10, 500, 10.20), e, [], now), "not enough cash")
        b = VirtualBroker()
        b.submit(short_entry("S", 10, 500, 10.20), now)
        f = cash(3000)
        self.assertEqual(risk_check(t, long_entry("L", 10, 100, 9.50), f, b.open_orders(), now), "not enough cash")
        self.assertEqual(risk_check(t, long_entry("L", 10, 50, 9.50), f, b.open_orders(), now), "")
        g = cash(20000)
        g.shorts["S1"] = Position(10, px(100), 0, px(150))
        g.shorts["S2"] = Position(10, px(100), 0, px(150))
        self.assertEqual(risk_check(t, short_entry("S3", 10, 10, 10.50), g, [], now), "short_max_positions reached")

    def test_short_not_blocked_by_own_long_limits(self):
        t = short_cfg().trade
        now = scen.at(10, 0)
        d = cash(19000)
        d.positions["L1"] = Position(100, px(1000))
        d.positions["L2"] = Position(100, px(1000))
        b = VirtualBroker()
        b.submit(long_entry("L3", 10, 100, 9.5), now - 60)
        self.assertEqual(risk_check(t, long_entry("L4", 10, 100, 9.5), d, b.open_orders(), now),
                         "max_open_positions reached")
        self.assertEqual(risk_check(t, short_entry("S", 10, 500, 10.5), d, b.open_orders(), now), "")
        c = short_cfg()
        c.trade.max_total_exposure = 40000
        r = Rig(c)
        for sym in ("L1", "L2"):
            self.assertEqual(r.ex.offer(r.ctx(now), EntryPlan(symbol=sym, buy=px(10), stop=px(9.5), t1=px(11),
                                                              t2=px(11))).status, Offer.Placed)
            fills = r.s.on_bar(sym, bar(now, 10, 10, 10, 10, 1000))
            for f in fills:
                r.ex.on_fill(r.ctx(now + 60), f)
        self.assertEqual((r.s.held("L1"), r.s.held("L2")), (1000, 1000))
        ctx = r.ctx(now + 60)
        self.assertEqual(r.ex.offer(ctx, EntryPlan(symbol="L3", buy=px(10), stop=px(9.5), t1=px(11))).status,
                         Offer.Retry)
        res = r.ex.offer(ctx, EntryPlan(symbol="S", side=Dir.Short, buy=px(10), stop=px(10.5), t1=px(9)))
        self.assertEqual((res.status, res.reason), (Offer.Placed, "placed"))

    def test_one_entry_per_position_at_submit(self):
        c = short_cfg()
        c.trade.max_total_exposure = 40000
        s = Session(c, "", scen.day())
        t0 = scen.at(10, 0)

        def lbuy(p):
            return long_entry("A", p, 100, p - 0.5)

        def sshort(p):
            return short_entry("B", p, 100, p + 0.5)
        self.assertTrue(s.submit(lbuy(10.00), t0).ok)
        r = s.submit(lbuy(9.80), t0)
        self.assertFalse(r.ok)
        self.assertTrue(r.reason.startswith("one entry per position: A already has a working entry"))
        s.on_bar("A", bar(t0, 10, 10, 10, 10, 1000))
        self.assertEqual(s.held("A"), 100)
        r = s.submit(lbuy(9.90), t0 + 60)
        self.assertTrue(r.reason.startswith("one entry per position: A is already held"))
        self.assertTrue(s.submit(sshort(20.00), t0 + 60).ok)
        r = s.submit(sshort(20.20), t0 + 60)
        self.assertTrue(r.reason.startswith("one entry per position: B already has a working entry"))
        s.on_bar("B", bar(t0 + 60, 20, 20, 20, 20, 1000))
        self.assertEqual(s.held_short("B"), 100)
        r = s.submit(sshort(20.10), t0 + 120)
        self.assertTrue(r.reason.startswith("one entry per position: B is already held"))
        self.assertTrue(s.submit(intent("A", Side.Sell, OrderType.Stop, 100, 0, 9.50, Purpose.Stop), t0 + 120).ok)
        self.assertTrue(s.submit(intent("A", Side.Sell, OrderType.Limit, 100, 11.00, 0, Purpose.Target), t0 + 120).ok)
        self.assertTrue(s.submit(intent("B", Side.Cover, OrderType.Limit, 100, 19.00, 0, Purpose.Target), t0 + 120).ok)
        s.on_bar("A", bar(t0 + 120, 11, 11.1, 10.9, 11, 1000))
        s.on_bar("B", bar(t0 + 120, 19, 19.1, 18.9, 19, 1000))
        self.assertEqual((s.held("A"), s.held_short("B")), (0, 0))
        for w in s.open_orders():
            s.cancel(w.id, t0 + 180, "flat")
        self.assertTrue(s.submit(lbuy(10.50), t0 + 180).ok)
        self.assertTrue(s.submit(sshort(19.50), t0 + 180).ok)

    def test_prod_day_end_keeps_a_short_without_a_made_up_cover(self):
        d = scen.scratch("sh_prod_day_end")
        s = Session(short_cfg(), d, scen.day())
        t0 = scen.at(10, 0)
        o = short_entry("A", 10.00, 100, 10.50)
        self.assertTrue(s.submit(o, t0).ok)
        s.on_bar("A", bar(t0, 10, 10, 10, 10, 1000))
        s.set_venue(PassVenue())
        s.end_of_day(scen.at(20, 0), {"A": px(9.00)})
        self.assertEqual(s.held_short("A"), 100)
        self.assertEqual(s.day_state().realized, 0)
        recs = journal(d)
        self.assertEqual(sum(1 for r in recs if r.get("type") == "fill" and r.get("side") == "COVER"), 0)
        held = [r for r in recs if r.get("type") == "held_at_day_end" and r.get("symbol") == "A"
                and r.get("side") == "short"]
        self.assertEqual(len(held), 1)
        self.assertEqual(held[0]["qty"], 100)
        snap = [r for r in recs if r.get("type") == "snapshot"][-1]
        self.assertEqual(snap["shorts"], {"A": {"qty": 100, "cost": px(1000)}})
        vs = Session(short_cfg(), "", scen.day())
        self.assertTrue(vs.submit(o, t0).ok)
        vs.on_bar("A", bar(t0, 10, 10, 10, 10, 1000))
        vs.end_of_day(scen.at(20, 0), {"A": px(9.00)})
        self.assertEqual(vs.held_short("A"), 100)   # carried, not covered at the last price (12/25; before: +100)
        self.assertEqual(vs.day_state().realized, 0)

    def test_executor_short_plan_mirrored(self):
        r = Rig(short_cfg())
        self.assertEqual(r.offer(10, 10.50, 9, side=Dir.Short).status, Offer.Placed)
        self.assertEqual(r.orders()[0].in_.qty, 1000)    # 500 risk / 0.50
        r.feed("A", bar(scen.at(10, 1), 10, 10, 10, 10, 1000))
        self.assertEqual(r.s.held_short("A"), 1000)
        kinds = sorted((o.in_.side.value, o.in_.type.value) for o in r.orders())
        self.assertEqual(kinds, [("COVER", "LIMIT"), ("COVER", "STOP")])
        r.feed("A", bar(scen.at(10, 2), 9.5, 9.5, 8.9, 9.0, 1000))
        self.assertEqual(r.s.held_short("A"), 0)
        self.assertEqual(r.s.day_state().realized, px(1000))
        self.assertEqual(r.orders(), [])


# ---------------- the per-ticker cap (test_ticker_cap) ----------------

# The broker's borrow facts (trading/borrow.py, settings.shortable_check_since): from the setting's time a rules core's
# short of a not-shortable stock is refused, and every short when the list is unknown; before it, nothing changes; an
# AI core is never refused; allow_locate_shorts lets a not-shortable stock through

def borrow_facts(known, no):
    from osa.trading.borrow import BorrowFacts, BorrowList
    return BorrowFacts([BorrowList(known=known, asof="2026-12-11T04:02:03" if known else "", not_shortable=set(no))])


def borrow_short(sym):
    return short_entry(sym, 10.00, 100, 10.50)


class Borrow(unittest.TestCase):
    def cfg(self):
        c = short_cfg()
        c.trade.max_open_positions = c.trade.short_max_positions = 5
        c.trade.shortable_check_since = "2026-12-11 04:00"
        return c

    def test_short_refused_when_the_broker_says_not_shortable(self):
        import copy
        c, t = self.cfg(), scen.at(10, 0)
        out = scen.scratch("borrow_refuse")
        s = Session(c, out, scen.day())
        s.set_borrow(borrow_facts(True, {"QZCR", "QZDD"}))
        r = s.submit(borrow_short("QZCR"), t)
        self.assertEqual((r.ok, r.reason), (False, "not shortable at the broker (asset list 2026-12-11T04:02:03)"))
        self.assertTrue(s.submit(borrow_short("QZXF"), t).ok)   # shortable: as before
        d = [x for x in scen.decisions(out, "borrow")]
        self.assertEqual([(x["symbol"], x["status"], x["filter"]) for x in d],
                         [("QZCR", "not_shortable", "refuse"), ("QZXF", "shortable", "pass")])
        self.assertFalse(s.submit(borrow_short("QZCR"), t + 60).ok)
        self.assertEqual(len(scen.decisions(out, "borrow")), 2)   # once a symbol and status
        # the list missing or not refreshed today: "unknown", and the short goes through (a missing input never
        # refuses an entry by itself)
        s = Session(c, "", scen.day())
        s.set_borrow(borrow_facts(False, ()))
        r = s.submit(borrow_short("QZXF"), t)
        self.assertTrue(r.ok)
        self.assertNotIn("borrow", r.reason)
        # before shortable_check_since: no check (the days before it replay as they ran); "" never
        early = copy.deepcopy(c)
        early.trade.shortable_check_since = "2026-12-11 10:01"
        s = Session(early, "", scen.day())
        s.set_borrow(borrow_facts(True, {"QZCR"}))
        self.assertTrue(s.submit(borrow_short("QZCR"), t).ok)
        never = copy.deepcopy(c)
        never.trade.shortable_check_since = ""
        n = Session(never, "", scen.day())
        n.set_borrow(borrow_facts(False, ()))
        self.assertTrue(n.submit(borrow_short("QZCR"), t).ok)
        # no list given (a recorded day without the record): no check
        self.assertTrue(Session(c, "", scen.day()).submit(borrow_short("QZCR"), t).ok)
        # allow_locate_shorts: a not-shortable stock goes through; an unknown list passes as always
        loc = copy.deepcopy(c)
        loc.trade.allow_locate_shorts = True
        s = Session(loc, "", scen.day())
        s.set_borrow(borrow_facts(True, {"QZCR"}))
        self.assertTrue(s.submit(borrow_short("QZCR"), t).ok)
        u = Session(loc, "", scen.day())
        u.set_borrow(borrow_facts(False, ()))
        self.assertTrue(u.submit(borrow_short("QZCR"), t).ok)
        # an AI core: never refused for borrow (the status is written in its decisions)
        ai = copy.deepcopy(c)
        ai.model = "ai_trader"
        s = Session(ai, "", scen.day())
        s.set_borrow(borrow_facts(True, {"QZCR"}))
        r = s.submit(borrow_short("QZCR"), t)
        self.assertNotIn("shortable", r.reason)
        self.assertNotIn("borrow", r.reason)
        u = Session(ai, "", scen.day())
        u.set_borrow(borrow_facts(False, ()))
        self.assertNotIn("borrow", u.submit(borrow_short("QZCR"), t).reason)

    def test_shortable_check_settings(self):
        from osa.settings.settings import et_stamp, load_core_config
        self.assertEqual(TradeSettings().shortable_check_since, "2026-12-25 04:00")   # 12/24 replays as it ran
        self.assertLess(et_stamp("2026-12-24 19:59"), et_stamp(TradeSettings().shortable_check_since))
        self.assertFalse(TradeSettings().allow_locate_shorts)
        x, e = load_core_config({"name": "t", "model": "sip_rules",
                                 "settings": {"shortable_check_since": "", "allow_locate_shorts": True}})
        self.assertEqual((x.trade.shortable_check_since, x.trade.allow_locate_shorts), ("", True))
        x, e = load_core_config({"name": "t", "model": "sip_rules", "settings": {"shortable_check_since": "12/25"}})
        self.assertIsNone(x)

    def test_borrow_readings_apply_from_their_minute(self):
        # unknown from 04:01, the day's list from 04:03 (a restart or a replay gives the same answers at the same
        # minutes); the records of inputs.jsonl read back the same
        from osa.trading.borrow import BorrowFacts, BorrowList, borrow_facts_from_records, borrow_record
        f = BorrowFacts([BorrowList(at=scen.at(4, 1)),
                         BorrowList(at=scen.at(4, 3), known=True, asof="2026-12-11T04:02:03", not_shortable={"QZSH"})])
        self.assertEqual(f.status("QZOK", scen.at(4, 0)), "unknown")   # before the first reading
        self.assertEqual(f.status("QZOK", scen.at(4, 2)), "unknown")
        self.assertEqual(f.status("QZOK", scen.at(4, 3)), "shortable")
        self.assertEqual(f.status("QZSH", scen.at(4, 3)), "not_shortable")
        self.assertTrue(f.known())
        again = borrow_facts_from_records([{"type": "level2"}] + [borrow_record(x) for x in f.lists])
        self.assertEqual(again, f)
        c = short_cfg()
        c.trade.shortable_check_since = "2026-12-11 00:00"
        c.trade.extended_hours = True
        s = Session(c, "", scen.day())
        s.set_borrow(f)
        self.assertNotIn("borrow", s.submit(borrow_short("QZUN"), scen.at(4, 2)).reason)   # unknown: passes
        self.assertNotIn("borrow", s.submit(borrow_short("QZOK"), scen.at(4, 3)).reason)
        self.assertNotIn("not shortable", s.submit(borrow_short("QZSH"), scen.at(4, 2)).reason)   # not yet known
        self.assertTrue(s.submit(borrow_short("QZSH"), scen.at(4, 3)).reason.startswith("not shortable at the broker"))


def holders(d, cores):
    return TickerHolders(px(d), list(cores))


def cap_decisions(folder):
    return [r for r in decisions(folder) if r.get("type") == "ticker_cap"]


class TickerCap(unittest.TestCase):
    def test_ticker_cap_settings_file(self):
        with open(os.path.join(REPO, "etc", "ticker_cap.json")) as f:
            repo = json.load(f)
        s, e = load_ticker_cap(repo)
        self.assertEqual(e, [])
        self.assertEqual(s.mode, TickerCapMode.Shadow)
        self.assertEqual(TickerCapSettings().mode, TickerCapMode.Shadow)
        self.assertIsNone(load_ticker_cap({"mode": "maybe"})[0])
        self.assertIsNone(load_ticker_cap({"max_cores_per_ticker": -1})[0])
        self.assertIsNone(load_ticker_cap({"max_dollars": 5})[0])
        self.assertIsNone(load_ticker_cap({"max_cores_per_ticker": True})[0])
        s, e = load_ticker_cap({"mode": "enforce", "max_cores_per_ticker": 1, "max_dollars_per_ticker": 0})
        self.assertEqual(s.mode, TickerCapMode.Enforce)
        d = scen.scratch("tc_file")
        path = os.path.join(d, "ticker_cap.json")
        f = TickerCapFile(path)
        got = [TickerCapSettings(mode=TickerCapMode.Enforce)]
        self.assertTrue(f.reload(got))
        self.assertEqual(got[0].mode, TickerCapMode.Shadow)
        with open(path, "w") as w:
            w.write('{"mode": "off"}')
        self.assertTrue(f.reload(got))
        self.assertEqual(got[0].mode, TickerCapMode.Off)
        with open(path, "w") as w:
            w.write('{"mode": "loud"}')
        self.assertFalse(f.reload(got))
        self.assertEqual(got[0].mode, TickerCapMode.Off)
        self.assertNotEqual(f.error, "")

    def test_ticker_cap_over_the_caps(self):
        s = TickerCapSettings(max_cores_per_ticker=2, max_dollars_per_ticker=16500)
        self.assertEqual(ticker_cap_over(s, holders(0, []), 0, px(8000)), "")
        self.assertEqual(ticker_cap_over(s, holders(8000, ["a"]), 0, px(8000)), "")
        self.assertNotEqual(ticker_cap_over(s, holders(8000, ["a", "b"]), 0, px(100)), "")
        self.assertEqual(ticker_cap_over(s, holders(9000, ["a"]), 0, px(8000)),
                         "17000.0 dollars in the ticker over max_dollars_per_ticker 16500.0")
        self.assertNotEqual(ticker_cap_over(s, holders(4000, ["a"]), px(5000), px(8000)), "")
        s.max_cores_per_ticker, s.max_dollars_per_ticker = 0, 0
        self.assertEqual(ticker_cap_over(s, holders(1e6, ["a", "b", "c"]), 0, px(8000)), "")
        s.max_cores_per_ticker, s.mode = 1, TickerCapMode.Off
        self.assertEqual(ticker_cap_over(s, holders(1, ["a"]), 0, px(1)), "")

    def test_ticker_cap_shadow_never_changes_an_order_enforce_refuses(self):
        cap = FixedTickerCap()
        cap.s.max_cores_per_ticker = 1
        cap.m["XYZ"] = holders(5000, ["other_core"])
        out = scen.scratch("tc_shadow")
        s = Session(CoreConfig(name="t"), out, scen.day())
        s.set_ticker_cap(cap)
        self.assertTrue(s.submit(buy("XYZ", 10, 500, 9.5), scen.at(10, 0)).ok)
        self.assertEqual(s.open_orders("XYZ")[0].in_.qty, 500)
        d = cap_decisions(out)
        self.assertEqual(len(d), 1)
        self.assertEqual((d[0]["filter"], d[0]["mode"]), ("shadow_would_refuse", "shadow"))
        self.assertEqual(s.ticker_cap_status()["shadow_would_refuse"], 1)
        self.assertEqual(s.ticker_cap_status()["refused"], 0)
        self.assertTrue(s.submit(buy("FREE", 10, 100, 9.5), scen.at(10, 1)).ok)
        self.assertEqual(len(cap_decisions(out)), 1)
        cap.s.mode = TickerCapMode.Enforce
        out = scen.scratch("tc_enforce")
        s = Session(CoreConfig(name="t"), out, scen.day())
        s.set_ticker_cap(cap)
        r = s.submit(buy("XYZ", 10, 500, 9.5), scen.at(10, 0))
        self.assertFalse(r.ok)
        self.assertTrue(r.reason.startswith("ticker_cap: "))
        self.assertEqual(s.open_orders("XYZ"), [])
        self.assertEqual(s.ticker_cap_status()["refused"], 1)
        x = s.submit(market_sell("XYZ", 1), scen.at(10, 1))
        self.assertNotIn("ticker_cap", x.reason)

    def test_ticker_cap_never_checks_an_ai_core(self):
        cap = FixedTickerCap()
        cap.s.mode, cap.s.max_cores_per_ticker = TickerCapMode.Enforce, 1
        cap.m["XYZ"] = holders(5000, ["other_core"])
        out = scen.scratch("tc_ai")
        s = Session(CoreConfig(name="ai", model="ai_trader"), out, scen.day())
        s.set_ticker_cap(cap)
        self.assertTrue(s.submit(buy("XYZ", 10, 100, 9.5), scen.at(10, 0)).ok)
        self.assertEqual(cap_decisions(out), [])
        self.assertFalse(s.ticker_cap_status()["checked"])

    def test_ticker_cap_book_and_replay_record(self):
        book = TickerExposure()
        book.set("a", lambda s: px(4000) if s == "XYZ" else 0)
        book.set("ai_core", lambda s: px(1000) if s == "XYZ" else 0)
        book.set("me", lambda s: px(99999))
        h = book.others("XYZ", "me")
        self.assertEqual((h.dollars, len(h.cores)), (px(5000), 2))
        self.assertEqual(book.others("ABC", "me").cores, [])
        d = scen.scratch("tc_rec")
        rec = os.path.join(d, "inputs.jsonl")
        holder = [TickerCapSettings()]
        self.assertEqual(BookTickerCap(book, holder, "me", rec).others("XYZ", 100).dollars, px(5000))
        two = BookTickerCap(TickerExposure(), holder, "me", rec)
        self.assertEqual(two.others("XYZ", 100).dollars, px(5000))
        self.assertEqual(two.others("XYZ", 160).dollars, 0)


# ---------------- the options lean entry filter (test_options_lean) ----------------

FX = os.path.join(REPO, "tests", "fixtures", "options_lean")


def try_entry(flt, src, sym, side=Side.Buy):
    c = CoreConfig(name="t")
    c.trade.options_lean_filter = flt
    c.trade.allow_short = True
    s = Session(c, "", scen.day())
    s.set_options_lean(src)
    o = OrderIntent(symbol=sym, side=side, type=OrderType.Limit, qty=100, limit=px(10.00),
                    risk_stop=px(9.50) if side == Side.Buy else px(10.50), purpose=Purpose.Entry,
                    tag="b1" if side == Side.Buy else "s1")
    r = s.submit(o, scen.at(10, 0))
    return "" if r.ok else r.reason


class OptionsLeanFilter(unittest.TestCase):
    def test_filter_refuses_only_entries_against_a_present_lean(self):
        src = FileOptionsLeanSource(os.path.join(FX, "ooa_data/feed/options"),
                                    os.path.join(FX, "osa_data/market/inputs/inputs.json"))
        self.assertEqual(try_entry(True, src, "AAA"), "")
        self.assertTrue(try_entry(True, src, "BBB").startswith("options_lean: bearish"))
        self.assertEqual(try_entry(True, src, "CCC"), "")
        for absent in ("DDD", "EEE", "FFF", "HHH"):
            self.assertEqual(try_entry(True, src, absent), "")
        self.assertIn("options_lean: bullish", try_entry(True, src, "AAA", Side.Short))
        self.assertNotIn("options_lean", try_entry(True, src, "BBB", Side.Short))
        self.assertEqual(try_entry(False, src, "BBB"), "")
        none = FileOptionsLeanSource("/nonexistent/feed/options", "/nonexistent/inputs.json")
        self.assertEqual(try_entry(True, none, "BBB"), "")
        self.assertEqual(try_entry(True, None, "BBB"), "")


# ---------------- the macro pause (test_macro_pause) ----------------

def day_events():
    allev, e = load_macro_calendar({"schema": "macro_calendar/1", "events": [
        {"date": "2026-12-11", "time": "14:00", "name": "FOMC decision", "major": True},
        {"date": "2026-12-11", "time": "08:30", "name": "PPI", "major": False},
        {"date": "2026-12-12", "time": "10:00", "name": "Other day", "major": True}]})
    assert e == []
    return major_events_on(allev, scen.day())


def om(pause, window=15):
    c = CoreConfig(name="t")
    c.trade.pause_window_min = window
    c.trade.entry_end = 15 * 60 + 30
    c.trade.pause_on_major_event = pause
    return c


def entry_at(pause, hh, mm, window=15):
    s = Session(om(pause, window), "", scen.day())
    s.set_macro_events(day_events())
    r = s.submit(buy("AAA", 10, 100, 9.5), scen.at(hh, mm))
    return "" if r.ok else r.reason


class MacroPause(unittest.TestCase):
    def test_entry_refused_inside_the_window_only_when_on(self):
        self.assertEqual(len(day_events()), 1)
        self.assertEqual(entry_at(True, 13, 44), "")
        self.assertTrue(entry_at(True, 13, 45).startswith("macro_pause: FOMC decision at 14:00 ET"))
        self.assertTrue(entry_at(True, 14, 0).startswith("macro_pause:"))
        self.assertTrue(entry_at(True, 14, 14).startswith("macro_pause:"))
        self.assertEqual(entry_at(True, 14, 15), "")
        self.assertNotIn("macro_pause", entry_at(True, 8, 30))
        self.assertEqual(entry_at(False, 13, 45), "")
        self.assertEqual(entry_at(False, 14, 0), "")
        self.assertEqual(entry_at(True, 13, 29, 30), "")
        self.assertTrue(entry_at(True, 13, 30, 30)
                        .startswith("macro_pause: FOMC decision at 14:00 ET (no new entry 30 min"))
        self.assertTrue(entry_at(True, 14, 29, 30).startswith("macro_pause:"))
        self.assertEqual(entry_at(True, 14, 30, 30), "")
        self.assertEqual(entry_at(True, 13, 58, 1), "")
        self.assertTrue(entry_at(True, 13, 59, 1).startswith("macro_pause:"))
        self.assertEqual(entry_at(True, 14, 1, 1), "")
        s = Session(om(True), "", scen.day())
        self.assertTrue(s.submit(buy("AAA", 10, 100, 9.5), scen.at(14, 0)).ok)

    def test_exits_run_inside_the_window(self):
        s = Session(om(True), "", scen.day())
        s.set_macro_events(day_events())
        self.assertTrue(s.submit(buy("AAA", 10, 100, 9.5), scen.at(13, 30)).ok)
        s.on_bar("AAA", bar(scen.at(13, 31), 10, 10, 10, 10, 1000))
        self.assertEqual(s.held("AAA"), 100)
        sell = OrderIntent(symbol="AAA", side=Side.Sell, type=OrderType.Limit, qty=100, limit=px(10.50),
                           purpose=Purpose.Target, tag="t1")
        self.assertTrue(s.submit(sell, scen.at(14, 0)).ok)
        stop = OrderIntent(symbol="AAA", side=Side.Sell, type=OrderType.Stop, qty=100, stop=px(9.50),
                           purpose=Purpose.Stop, tag="sl")
        self.assertTrue(s.submit(stop, scen.at(14, 1)).ok)
        s.flatten(scen.at(14, 5), "test")
        s.on_bar("AAA", bar(scen.at(14, 6), 10, 10, 10, 10, 1000))
        self.assertEqual(s.held("AAA"), 0)


# ---------------- entry guards, origin and the day's end ----------------

class SessionRecords(unittest.TestCase):
    def test_entry_guard_shadow_and_enforce(self):
        from osa.trading import EntryGuard
        out = scen.scratch("guard")
        s = Session(CoreConfig(name="t"), out, scen.day())
        s.set_entry_guards([EntryGuard("regime_shadow", False, "bear day")])
        self.assertTrue(s.submit(buy("A", 10, 100, 9.5), scen.at(10, 0)).ok)
        s.set_entry_guards([EntryGuard("auto_pause", True, "two red weeks")])
        r = s.submit(buy("B", 10, 100, 9.5), scen.at(10, 1))
        self.assertEqual(r.reason, "auto_pause: two red weeks")
        d = [x for x in decisions(out) if x["type"] == "entry_guard"]
        self.assertEqual([(x["kind"], x["filter"]) for x in d],
                         [("regime_shadow", "shadow_would_refuse"), ("auto_pause", "refuse")])

    def test_replay_origin_on_every_record(self):
        out = scen.scratch("origin")
        s = Session(CoreConfig(name="t"), out, scen.day())
        s.set_origin("replay")
        s.submit(buy("A", 10, 100, 9.5), scen.at(10, 0))
        s.decision({"type": "x"}, scen.at(10, 0))
        self.assertTrue(all(r.get("origin") == "replay" for r in journal(out) + decisions(out)))

    def test_virtual_day_end_carries_a_rules_long_and_snapshots(self):
        # A201: a rules core in virtual no longer sells at the last price with no bar: the long is held_at_day_end
        # and carried out (plan exit next_bar), to be sold at the next session's first bar
        from osa.trading import carried_out
        out = scen.scratch("eod")
        s = Session(CoreConfig(name="t"), out, scen.day())
        s.submit(buy("A", 10, 100, 9.5), scen.at(10, 0))
        s.on_bar("A", bar(scen.at(10, 0), 10, 10, 10, 10))
        s.end_of_day(scen.at(16, 0), {"A": px(10.25)})
        self.assertEqual(s.held("A"), 100)
        self.assertEqual(s.day_state().realized, 0)
        j = journal(out)
        self.assertEqual([r["symbol"] for r in j if r["type"] == "held_at_day_end"], ["A"])
        co = [r for r in j if r["type"] == "carry_out"]
        self.assertEqual(len(co), 1)
        self.assertEqual((co[0]["qty"], co[0]["plan"]["exit"]), (100, "next_bar"))
        self.assertEqual([(x.symbol, x.qty) for x in carried_out(out)], [("A", 100)])
        snap = j[-1]
        self.assertEqual((snap["type"], snap["realized"]), ("snapshot", 0))
        self.assertNotIn("shorts", snap)

    def test_virtual_day_end_carries_a_short_to_its_next_bar_cover(self):
        # 12/25: a short still held at the day's end is no longer covered at its last price: it is carried out, the
        # next day starts with it and the same cash, and its cover at 9.00 gives +100 in cash and in P&L
        from osa.trading import carried_out
        from osa.trading.session import Carry, carried_days, carried_for_next_bar
        cfg = CoreConfig(name="t")
        cfg.trade.allow_short = True
        out = scen.scratch("eod_short")
        s = Session(cfg, out, scen.day())
        o = OrderIntent(symbol="QZSH", side=Side.Short, type=OrderType.Limit, qty=100, limit=px(10), purpose=Purpose.Entry,
                        risk_stop=px(10.5))
        r = s.submit(o, scen.at(10, 0))
        self.assertTrue(r.ok, r)
        s.on_bar("QZSH", bar(scen.at(10, 0), 10, 10, 10, 10))
        s.end_of_day(scen.at(20, 0), {"QZSH": px(9)})
        self.assertEqual((s.held_short("QZSH"), s.day_state().realized), (100, 0))
        self.assertEqual([x["side"] for x in journal(out) if x["type"] == "fill"], ["SHORT"])   # no made-up cover
        cs = carried_out(out)
        self.assertEqual([(c.symbol, c.qty, c.cost, c.side, c.last) for c in cs],
                         [("QZSH", 100, px(1000), Dir.Short, px(9))])
        self.assertTrue(carried_for_next_bar(cs[0]) and carried_days(cs[0]) == 1 and cs[0].held > cs[0].cost)
        d2 = cal.parse_date("2026-12-14")
        nxt = Session(cfg, scen.scratch("eod_short_next"), d2)
        start = nxt.day_state().cash
        nxt.carry_in(cs, cal.from_et(d2, 240))
        self.assertEqual((nxt.held_short("QZSH"), nxt.held("QZSH")), (100, 0))
        self.assertEqual(nxt.day_state().cash, s.day_state().cash)
        back = Session(cfg, nxt.folder(), d2)   # a restart in the same day
        self.assertTrue(back.recover())
        self.assertEqual((back.held_short("QZSH"), back.day_state().cash, back.day_state().carried_short),
                         (100, s.day_state().cash, {"QZSH": 1}))
        again = Session(cfg, scen.scratch("eod_short_again"), d2)   # no bar all day: carried again, its days counted
        again.carry_in(cs, cal.from_et(d2, 240))
        again.end_of_day(cal.from_et(d2, 1200), {})
        c2 = carried_out(again.folder())
        self.assertEqual([(carried_days(c), c.qty, c.cost, c.held) for c in c2], [(2, 100, cs[0].cost, cs[0].held)])
        nxt.submit(OrderIntent(symbol="QZSH", side=Side.Cover, type=OrderType.Market, qty=100, purpose=Purpose.Flatten,
                               tag="carried"), cal.from_et(d2, 569))
        nxt.on_bar("QZSH", bar(cal.from_et(d2, 570), 9, 9, 9, 9))
        self.assertEqual((nxt.held_short("QZSH"), nxt.day_state().realized, nxt.day_state().cash - start),
                         (0, px(100), px(100)))
        self.assertEqual(nxt.day_state().carried_short, {})
        self.assertIsNone(Carry.from_json(dict(cs[0].to_json(), side="sideways")))   # never read as a long

    def test_ai_virtual_core_carries_its_long_overnight(self):
        from osa.trading import carried_out
        out = scen.scratch("carry")
        c = CoreConfig(name="ai", model="ai_trader")
        s = Session(c, out, scen.day())
        self.assertTrue(s.submit(buy("A", 10, 100, 9.5), scen.at(10, 0)).ok)
        s.on_bar("A", bar(scen.at(10, 0), 10, 10, 10, 10))
        s.end_of_day(scen.at(20, 0), {"A": px(10.5)}, {"A": {"stop": px(9.5)}})
        self.assertEqual(s.held("A"), 100)
        cs = carried_out(out)
        self.assertEqual([(x.symbol, x.qty, x.cost, x.last, x.from_day) for x in cs],
                         [("A", 100, px(1000), px(10.5), "2026-12-11")])
        nxt = Session(c, scen.scratch("carry_next"), cal.parse_date("2026-12-14"))
        nxt.carry_in(cs, cal.from_et(cal.parse_date("2026-12-14"), 240))
        self.assertEqual(nxt.held("A"), 100)
        self.assertEqual(nxt.day_state().cash, px(25000 - 1000))
        back = Session(c, nxt.folder(), nxt.day())
        self.assertTrue(back.recover())
        self.assertEqual(back.held("A"), 100)

    def test_a_restart_after_the_close_writes_the_day_end_once(self):
        # cfa9c35: each restart after 20:00 ran the day end again (one more carry_out and snapshot); the next day
        # carried in every copy. Now a recovered day end only cancels, and carried_out reads the first day end only
        from osa.trading import carried_out
        out = scen.scratch("eod_once")
        c = CoreConfig(name="ai", model="ai_trader")
        s = Session(c, out, scen.day())
        self.assertTrue(s.submit(buy("QZAA", 10, 100, 9.5), scen.at(10, 0)).ok)
        s.on_bar("QZAA", bar(scen.at(10, 0), 10, 10, 10, 10))
        s.end_of_day(scen.at(20, 0), {"QZAA": px(10.5)}, {"QZAA": {"stop": px(9.5)}})
        for k in range(3):   # three restarts after the close
            back = Session(c, out, scen.day())
            self.assertTrue(back.recover())
            back.end_of_day(scen.at(20, 5 + k), {"QZAA": px(10.5)}, {"QZAA": {"stop": px(9.5)}})
        j = journal(out)
        self.assertEqual(sum(1 for r in j if r["type"] == "snapshot"), 1)
        self.assertEqual(sum(1 for r in j if r["type"] == "carry_out"), 1)
        self.assertEqual([(x.symbol, x.qty) for x in carried_out(out)], [("QZAA", 100)])
        # a journal written before the fix (two day ends): the first one's carries only
        old = scen.scratch("eod_twice_old")
        recs = [r for r in j if r["type"] in ("carry_out", "snapshot")]
        with open(os.path.join(old, "journal.jsonl"), "w") as f:
            for r in recs + recs:
                f.write(json.dumps(r) + "\n")
        self.assertEqual([(x.symbol, x.qty) for x in carried_out(old)], [("QZAA", 100)])


# ---------------- the extended-hours exit price (test_prod_venue) ----------------

class ExtExit(unittest.TestCase):
    def test_ext_exit_price_and_ladder_by_hand(self):
        s = ExtExitSettings()
        p = ext_exit_assess(Side.Sell, px(10.00), px(10.50), s)
        self.assertEqual((p.anchor, p.bound, p.suspect), (px(10.50), px(9.45), False))
        self.assertEqual([ext_exit_step(p, k, s).limit for k in range(4)], [px(9.80), px(9.70), px(9.60), px(9.51)])
        f = ext_exit_step(p, 4, s)
        self.assertTrue(f.final)
        self.assertEqual(f.limit, px(9.51))
        self.assertFalse(ext_exit_step(p, 3, s).final)
        q = ext_exit_assess(Side.Sell, px(9.00), px(10.50), s)
        self.assertTrue(q.suspect)
        self.assertIn("suspect", q.note)
        self.assertEqual(q.note, "the last 9.0 is 14 % under 10.5: suspect, the floor 9.45 stands "
                                 "(sell by hand if the drop is real)")
        self.assertEqual((ext_exit_step(q, 0, s).limit, ext_exit_step(q, 4, s).limit), (px(9.45), px(9.45)))
        n = ext_exit_assess(Side.Sell, px(10.00), 0, s)
        self.assertEqual(n.bound, px(9.00))
        self.assertEqual(ext_exit_step(n, 0, s).limit, px(9.80))
        b = ext_exit_assess(Side.Cover, px(10.00), px(9.50), s)
        self.assertEqual(b.bound, px(10.45))
        self.assertEqual([ext_exit_step(b, k, s).limit for k in (0, 1, 9)], [px(10.20), px(10.30), px(10.45)])
        off = ExtExitSettings(reprice=False)
        o = ext_exit_assess(Side.Sell, px(9.00), px(10.50), off)
        self.assertFalse(o.suspect)
        self.assertEqual((ext_exit_step(o, 0, off).limit, ext_exit_step(o, 5, off).limit), (px(8.82), px(8.82)))
        self.assertEqual(ext_exit_step(ext_exit_assess(Side.Sell, 0, px(10.50), s), 0, s).limit, 0)
        self.assertFalse(ext_exit_final_due(scen.at(19, 57), s))
        self.assertTrue(ext_exit_final_due(scen.at(19, 58), s))
        self.assertFalse(ext_exit_final_due(scen.at(9, 0), s))
        self.assertTrue(ext_exit_final_due(scen.at(9, 28), s))
        self.assertFalse(ext_exit_final_due(scen.at(12, 0), s))


if __name__ == "__main__":
    unittest.main()
