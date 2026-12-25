# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""A restart pinned to the previous journal (A187, DayRunner.pin_to_journal), the engine's a441448 cases:
  - T6 (test_golden): an entry that expired unfilled stays done for the day after the pin when reenter_after_unfilled
    is false; with it true the pinned day trades the same as the day that never restarted;
  - a core with no executor keeps its working exits (its protective stop) through the pin, listed as "kept_exits" in
    the replay_pinned record. The engine's case is a private edge core; here a test model on public settings places
    its own entry and stop.
Invented tickers only."""
import os
import shutil
import unittest

from osa.broker import OrderIntent, OrderType, Purpose
from osa.calendar import market as cal
from osa.core.types import Side
from osa.cores.runner import DayRunner, make_strategy
from osa.settings.settings import CoreConfig, TradeSettings
from osa.trading.strategy import Strategy

from . import scen


def drive(run, src, frm, to):
    """The runner's minutes frm..to: each minute's bars and the plan rows timed inside it."""
    day = scen.day()
    by_min = {}
    for s in src.symbols(day):
        for b in src.bars(s, day):
            by_min.setdefault(b.t, []).append((s, b))
    plan = src.plan(day)
    for m in range(frm, to + 1):
        start = cal.from_et(day, m)
        rows = [r for r in plan if start < r.time <= start + 60]
        run.minute(m, by_min.get(start, []), rows)


def pinned_record(folder):
    rec = None
    for r in scen.records(folder):
        if r.get("type") == "replay_pinned":
            rec = r
    return rec


def restarted(cfg, src, make, tag, stop_at):
    """The day traded to stop_at (the manager stopped), then a restart: the replay to stop_at in a new folder, pinned
    to the first run's journal, and the rest of the day. (the restarted folder, its replay_pinned record)."""
    day = scen.day()
    b, c = scen.scratch("pin_" + tag + "_before"), scen.scratch("pin_" + tag + "_after")
    run = DayRunner(cfg, day, b, make(b), None, True)
    drive(run, src, 240, stop_at)
    shutil.copyfile(os.path.join(b, "journal.jsonl"), os.path.join(b, "prev.jsonl"))
    run = DayRunner(cfg, day, c, make(c), None, True)
    drive(run, src, 240, stop_at)
    ok, why = run.pin_to_journal(os.path.join(b, "prev.jsonl"))
    if not ok:
        raise AssertionError(why)
    drive(run, src, stop_at + 1, 1199)
    run.finish()
    return c, pinned_record(c)


def unbroken(cfg, src, make, tag):
    out = scen.scratch("pin_" + tag + "_norestart")
    run = DayRunner(cfg, scen.day(), out, make(out), None, True)
    drive(run, src, 240, 1199)
    run.finish()
    return out


# ---------------- T6: an expired entry stays done after a pinned restart ----------------
# QZRN's 09:36 buy (10.00) expires (the price stays 4% over it); the manager stops at 10:00 and the restart pins the
# journal; the list's 10:20 row for QZRN must be refused ("already entered today") as in the run that never
# restarted, so the 10:31 drop to 9.90 fills nothing. Before, the pin's reset() forgot the expired track and the 10:20
# row placed the entry again.

def t6_source():
    src = scen.Source()
    src.row(9, 36, 0, "QZRN", 10.00, 9.50, 11.00, 11.00)
    src.flat("QZRN", 9 * 60 + 36, 10 * 60 + 30, 10.40)   # never back to 10.00: the entry expires
    src.row(10, 20, 0, "QZRN", 10.00, 9.50, 11.00, 11.00)  # the list's next row, after the restart
    src.flat("QZRN", 10 * 60 + 31, 15 * 60 + 59, 9.90)    # would fill an entry placed again
    return src


def t6_run(reenter, restart, tag):
    cfg = scen.core("public")
    cfg.trade.reenter_after_unfilled = reenter
    src = t6_source()

    def make(folder):
        return make_strategy(cfg, src, scen.day(), folder, "")
    if not restart:
        return scen.fills(unbroken(cfg, src, make, tag)), None
    out, rec = restarted(cfg, src, make, tag, 599)
    return scen.fills(out), rec


class PinnedRestartT6(unittest.TestCase):
    def test_expired_entry_stays_done_after_a_pinned_restart(self):
        self.assertEqual(t6_run(False, False, "t6_norestart")[0], [])   # never restarted: the 10:20 row is refused
        got, rec = t6_run(False, True, "t6_pinned")
        self.assertEqual(got, [])
        self.assertIsNotNone(rec)
        self.assertEqual([(d["symbol"], d["expired"]) for d in rec.get("done", [])], [("QZRN", True)])
        self.assertNotIn("kept_exits", rec)   # an executor core: its exits are placed again, none kept

    def test_reenter_after_unfilled_true_places_again_with_or_without_a_pin(self):
        one, _ = t6_run(True, False, "t6_re_norestart")
        two, _ = t6_run(True, True, "t6_re_pinned")
        self.assertNotEqual(one, [])   # the 10:20 row is placed again and fills on the drop
        self.assertEqual(one, two)     # a pinned restart trades it the same way


# ---------------- a core with no executor keeps its working exits ----------------

class OwnStops(Strategy):
    """A test model with no executor: a plan row's buy at its price, and its own protective stop once bought."""

    def __init__(self):
        self.stops = {}

    def name(self):
        return "own_stops_test"

    def on_plan(self, ctx, row):
        if ctx.held(row.symbol) > 0 or ctx.open_orders(row.symbol):
            return
        self.stops[row.symbol] = row.stop
        ctx.submit(OrderIntent(symbol=row.symbol, side=Side.Buy, type=OrderType.Limit, limit=row.buy, qty=100,
                               purpose=Purpose.Entry, tag="e1", risk_stop=row.stop))

    def on_fill(self, ctx, f):
        if f.side == Side.Buy and f.symbol in self.stops:
            ctx.submit(OrderIntent(symbol=f.symbol, side=Side.Sell, type=OrderType.Stop, stop=self.stops[f.symbol],
                                   qty=f.qty, purpose=Purpose.Stop, tag="st"))


def own_cfg():
    return CoreConfig(name="own", trade=TradeSettings(max_position_dollars=10000, max_risk_per_trade=100,
                                                      max_total_exposure=25000, max_open_positions=5))


class PinnedRestartKeptExits(unittest.TestCase):
    def test_a_core_with_no_executor_keeps_its_stop(self):
        # QZKE bought at 10.00 at 10:01 with its stop at 9.50; the manager stops at 10:19 and the restart pins the
        # journal. The stop keeps working (not cancelled: nothing would place it again) and sells on the 10:31 drop
        src = scen.Source()
        src.row(10, 0, 0, "QZKE", 10.00, 9.50, 11.00, 11.00)
        src.flat("QZKE", 10 * 60 + 1, 10 * 60 + 30, 10.00)
        src.flat("QZKE", 10 * 60 + 31, 15 * 60 + 59, 9.40)
        cfg = own_cfg()
        out, rec = restarted(cfg, src, lambda folder: OwnStops(), "kept_exits", 10 * 60 + 19)
        self.assertIsNotNone(rec)
        kept = rec.get("kept_exits", [])
        self.assertEqual([(k["symbol"], k["purpose"]) for k in kept], [("QZKE", "stop")])
        pinned_cancels = [r for r in scen.records(out) if r.get("type") == "cancel"
                          and str(r.get("why", "")).startswith("a restart pinned to the journal")]
        self.assertEqual(pinned_cancels, [])
        f = scen.fills(out)
        self.assertEqual(len(f), 2, f)
        self.assertTrue(f[0].startswith("BUY 100@10.0"), f)
        self.assertTrue(f[1].startswith("SELL 100@") and f[1].endswith(" st"), f)   # the kept stop sold it
        self.assertEqual(f, scen.fills(unbroken(cfg, src, lambda folder: OwnStops(), "kept_exits")))


if __name__ == "__main__":
    unittest.main()
