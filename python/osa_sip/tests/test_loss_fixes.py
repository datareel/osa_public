# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The 11/03 loss review's fixes (~/golive_phase2/loss_review_20261103.md):
  C. a stop-out sell, the sync before it and the exit pair right after a fill never give way to the rate budget
  A. vwap_ext_block_pct / vwap_ext_block_mode: a buy too far over the session VWAP is refused at step 3 (or halved)
  B. regular_entry_ttl_min / resting_entry_recheck: resting regular-session buys expire, and are re-checked (steps 1-2)
  D. halt_guard / halt_guard_resume_min: no buy into a halt or right after its resume; resting buys cancelled on a halt
python3 -m unittest tests.test_loss_fixes (from python/osa_sip). No network.
"""
from __future__ import annotations

import datetime
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

from test_broker import DAY, Harness, QuoteDryRun, at, plan_row  # noqa: E402

from osa_sip.broker.base import RateBudget, RateBudgetYield  # noqa: E402
from osa_sip.broker.settings import TradeConfigError, TradeSettings  # noqa: E402
from osa_sip.broker.trader import Trader, _resume_time  # noqa: E402
from osa_sip import settings_catalog  # noqa: E402


class Clock:
    def __init__(self, t=1000.0):
        self.t = t

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.t += s


class BudgetDryRun(QuoteDryRun):
    """The dry-run broker behind the shared rate budget: every call takes a token at self.priority."""

    def __init__(self, budget):
        super().__init__()
        self.budget = budget
        self.priority = 'cycle'
        self.yields = []
        self.priorities = []

    def _take(self, what):
        self.priorities.append((what, self.priority))
        try:
            self.budget.take(self.priority)
        except RateBudgetYield:
            self.yields.append(what)
            raise

    def order(self, client_order_id):
        self._take('order')
        return super().order(client_order_id)

    def place(self, orders, combo_id=None):
        self._take('place')
        return super().place(orders, combo_id)

    def replace(self, client_order_id, quantity=None, limit_price=None, stop_price=None):
        self._take('replace')
        return super().replace(client_order_id, quantity, limit_price, stop_price)

    def cancel(self, client_order_id):
        self._take('cancel')
        return super().cancel(client_order_id)


def t_(hh, mm, ss):
    return datetime.datetime.combine(DAY, datetime.time(hh, mm, ss))


class StopOutPriorityTests(unittest.TestCase):
    """C: 11/03 DTST / CNSY / ATHE / EBS: every watched-stop sell waited 27 s to 3 min 44 s for the next cycle."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.clock = Clock()
        self.budget = RateBudget(Path(self.tmp.name) / 'rate_budget.json', capacity=6, per_sec=0.5, reserve=3,
                                 max_wait=20, clock=self.clock, sleep=self.clock.sleep)
        self.h = Harness(rows=[plan_row(Intraday_Last=9.9)])
        self.addCleanup(self.h.close)
        self.h.broker = BudgetDryRun(self.budget)
        self.h.cycle(at(10, 0))                 # the buy at 9.80 works

    def fill(self):
        """The buy fills on a fast pass with tokens to spare; the exit pair goes in."""
        self.h.broker.priority = 'fast'
        self.h.broker.quote_map = {'RUN': 9.75}
        self.h.trader(t_(10, 0, 30)).fast_pass()
        state = self.h.state()
        self.assertIn('RUN', state.held())
        return state

    def test_exit_pair_after_a_fill_never_gives_way(self):
        self.h.broker.priority = 'fast'
        self.h.broker.quote_map = {'RUN': 9.75}
        real = self.h.broker.place

        def drained_place(orders, combo_id=None):   # the budget runs dry between the sync and the exit pair
            self.budget.drain()
            return real(orders, combo_id)
        self.h.broker.place = drained_place
        out = self.h.trader(t_(10, 0, 30)).fast_pass()
        self.assertNotIn('gave way', out)
        state = self.h.state()
        self.assertTrue(state.open_orders(purpose='exit'))
        self.assertIn(('place', 'cycle'), self.h.broker.priorities)
        self.assertEqual(self.h.broker.priority, 'fast')        # given back after the pair

    def test_watched_stop_sell_on_an_exhausted_budget(self):
        state = self.fill()
        self.h.trader(t_(10, 0, 40)).ledger.append('lockout', ticker='RUN', session='regular', rejects=3)
        self.budget.drain()                     # nothing left: a fast-priority call would yield at once
        self.h.broker.yields.clear()
        self.h.broker.priorities.clear()
        self.h.broker.quote_map = {'RUN': 9.0}  # under the 9.20 stop
        orig = self.h.broker.update_prices
        self.h.broker.update_prices = lambda prices, now=None: orig({}, now)   # the resting exits don't fill
        out = self.h.trader(t_(10, 1, 0)).fast_pass()
        self.assertNotIn('gave way', out)
        self.assertEqual(self.h.broker.yields, [])
        recs = self.h.trader(t_(10, 1, 5)).ledger.records
        self.assertTrue([r for r in recs if r['event'] == 'ext_stop' and r['ticker'] == 'RUN'])
        sells = [o for o in self.h.state().open_orders(purpose='exit') if o['leg'] == 'xs']
        self.assertEqual(len(sells), 1)
        self.assertTrue(all(p == 'cycle' for _, p in self.h.broker.priorities))
        self.assertEqual(self.h.broker.priority, 'fast')
        self.assertTrue(state.held())

    def test_other_fast_pass_work_still_gives_way(self):
        self.fill()
        self.budget.drain()
        self.h.broker.quote_map = {'RUN': 9.6}  # over the stop: nothing pressing
        out = self.h.trader(t_(10, 1, 0)).fast_pass()
        self.assertIn('gave way', out)

    def test_stop_out_direct_restores_the_priority_on_an_error(self):
        self.fill()
        t = self.h.trader(t_(10, 1, 0))

        def boom(*a, **kw):
            raise RuntimeError('x')
        t._stop_out_now = boom
        with self.assertRaises(RuntimeError):
            t._stop_out('RUN', [], 9.0, 'test')
        self.assertEqual(self.h.broker.priority, 'fast')


def fuel(ext):
    return lambda self, ticker, full, max_stale_min=None: {'vwap_ext_pct': ext}


class VwapExtTests(unittest.TestCase):
    """A: 11/03 DTST +9.43%, CNSY +9.35%, ATHE +9.78%, INO +11.44%, EBS +11.94% over VWAP at entry."""

    def run_cycle(self, ext, **over):
        h = Harness(rows=[plan_row()])
        self.addCleanup(h.close)
        for k, v in over.items():
            setattr(h.settings, k, v)
        with mock.patch.object(Trader, '_fuel_shadow', fuel(ext)):
            h.cycle(at(10, 0))
        recs = h.trader(at(10, 1)).ledger.records
        buys = [r['intent'] for r in recs if r['event'] == 'placed' and r['intent']['side'] == 'BUY']
        refused = [r for r in recs if r['event'] == 'refused']
        return buys, refused, recs

    def test_off_is_no_change(self):
        buys, refused, _ = self.run_cycle(50.0)
        self.assertEqual([b['quantity'] for b in buys], [51])
        self.assertFalse(refused)

    def test_over_the_limit_is_refused_at_step3(self):
        buys, refused, _ = self.run_cycle(9.0, vwap_ext_block_pct=8.0)
        self.assertFalse(buys)
        self.assertEqual(refused[-1]['reason'], 'step3 vwap_ext 9.00% > 8%')
        self.assertEqual(refused[-1]['step'], 3)

    def test_under_the_limit_passes(self):
        buys, refused, _ = self.run_cycle(7.0, vwap_ext_block_pct=8.0)
        self.assertEqual([b['quantity'] for b in buys], [51])
        self.assertFalse(refused)

    def test_no_bars_never_refuse(self):
        buys, _, _ = self.run_cycle(None, vwap_ext_block_pct=8.0)
        self.assertEqual([b['quantity'] for b in buys], [51])

    def test_half_mode_halves_the_buy(self):
        buys, refused, recs = self.run_cycle(9.0, vwap_ext_block_pct=8.0, vwap_ext_block_mode='half')
        self.assertEqual([b['quantity'] for b in buys], [25])
        self.assertFalse(refused)
        half = [r for r in recs if r['event'] == 'vwap_ext_half']
        self.assertEqual((half[0]['vwap_ext_pct'], half[0]['limit'], half[0]['shares']), (9.0, 8.0, 51))

    def test_settings_declared_and_checked(self):
        s = TradeSettings()
        self.assertEqual((s.vwap_ext_block_pct, s.vwap_ext_block_mode), (0.0, 'block'))
        for k in ('vwap_ext_block_pct', 'vwap_ext_block_mode'):
            self.assertIn(k, settings_catalog.TRADER)
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 'trade_settings.json'
            p.write_text('{"vwap_ext_block_pct": 8.0, "vwap_ext_block_mode": "half"}')
            self.assertEqual(TradeSettings.load(p).vwap_ext_block_mode, 'half')
            p.write_text('{"vwap_ext_block_mode": "quarter"}')
            with self.assertRaises(TradeConfigError):
                TradeSettings.load(p)


class RestingEntryTests(unittest.TestCase):
    """B: 11/03 CNSY rested 39 min (filled when the grid read align 0), EBS 152 min (filled under its stop)."""

    def setUp(self):
        self.h = Harness(rows=[plan_row()])     # a buy at 9.80, the price 10.00: it rests
        self.addCleanup(self.h.close)
        self.h.cycle(at(10, 0))
        self.assertEqual(len(self.h.state().open_orders(purpose='entry')), 1)

    def records(self, event):
        return [r for r in self.h.trader(at(11, 0)).ledger.records if r['event'] == event]

    def test_ttl_off_keeps_the_buy(self):
        self.h.cycle(at(10, 30))
        self.assertEqual(len(self.h.state().open_orders(purpose='entry')), 1)
        self.assertFalse(self.records('entry_expired'))

    def test_ttl_cancels_after_n_minutes(self):
        self.h.settings.regular_entry_ttl_min = 15
        self.h.cycle(at(10, 10))
        self.assertEqual(len(self.h.state().open_orders(purpose='entry')), 1)   # 10 min: still resting
        self.h.cycle(at(10, 15))
        self.assertEqual(self.h.state().open_orders(purpose='entry'), [])
        exp = self.records('entry_expired')
        self.assertEqual((exp[0]['ticker'], exp[0]['ttl_min']), ('RUN', 15))
        self.assertTrue(self.records('cancel_requested'))

    def test_ttl_alone_never_rechecks(self):
        self.h.settings.regular_entry_ttl_min = 60
        with mock.patch.object(Trader, '_pre_buy', lambda *a, **k: 'step2 score 40 < 50: align -10'):
            self.h.cycle(at(10, 5))
        self.assertEqual(len(self.h.state().open_orders(purpose='entry')), 1)

    def test_recheck_cancels_on_a_refusal(self):
        self.h.settings.resting_entry_recheck = True
        with mock.patch.object(Trader, '_pre_buy', lambda *a, **k: 'step2 score 40 < 50: align -10'):
            self.h.cycle(at(10, 5))
        self.assertEqual(self.h.state().open_orders(purpose='entry'), [])
        rc = self.records('entry_rechecked')
        self.assertEqual((rc[0]['ticker'], rc[0]['step'], rc[0]['reason'], rc[0]['legs']),
                         ('RUN', 2, 'step2 score 40 < 50: align -10', ['b1']))

    def test_recheck_keeps_on_a_pass(self):
        self.h.settings.resting_entry_recheck = True
        with mock.patch.object(Trader, '_pre_buy', lambda *a, **k: ''):
            self.h.cycle(at(10, 5))
        self.assertEqual(len(self.h.state().open_orders(purpose='entry')), 1)
        self.assertFalse(self.records('entry_rechecked'))

    def test_recheck_never_on_the_fast_pass(self):
        self.h.settings.resting_entry_recheck = True
        with mock.patch.object(Trader, '_pre_buy', lambda *a, **k: 'step1 toxicity: hard flags atm'):
            self.h.trader(t_(10, 0, 30)).fast_pass()
        self.assertEqual(len(self.h.state().open_orders(purpose='entry')), 1)

    def test_forced_quota_buys_are_left_alone(self):
        self.h.settings.resting_entry_recheck = True
        self.h.settings.regular_entry_ttl_min = 5
        self.h.trader(at(10, 0)).ledger.append('entry_levels', ticker='RUN', levels={}, quota={'forced': True})
        with mock.patch.object(Trader, '_pre_buy', lambda *a, **k: 'step1 toxicity: hard flags atm'):
            self.h.cycle(at(10, 30))
        self.assertEqual(len(self.h.state().open_orders(purpose='entry')), 1)

    def test_settings_declared(self):
        s = TradeSettings()
        self.assertEqual((s.regular_entry_ttl_min, s.resting_entry_recheck), (0, False))
        for k in ('regular_entry_ttl_min', 'resting_entry_recheck'):
            self.assertIn(k, settings_catalog.TRADER)


class RestingEntryTuningTests(unittest.TestCase):
    """11/07 tuning of B (close reviews 11/04-11/05): regular_entry_ttl_away_pct, regular_entry_ttl_hard_min and
    resting_recheck_mode 'hard'. The buy rests at 9.80 (placed 10:00); the defaults keep the 11/04 behaviour."""

    def setUp(self):
        self.h = Harness(rows=[plan_row()])
        self.addCleanup(self.h.close)
        self.h.cycle(at(10, 0))
        self.assertEqual(len(self.h.state().open_orders(purpose='entry')), 1)

    def working(self):
        return len(self.h.state().open_orders(purpose='entry'))

    def records(self, event):
        return [r for r in self.h.trader(at(11, 0)).ledger.records if r['event'] == event]

    def levels(self, align):
        self.h.trader(at(10, 0)).ledger.append('entry_levels', ticker='RUN', levels={'Buy_Start': 9.8},
                                                mtf={'align': align})

    def test_defaults_keep_current_behaviour(self):
        s = TradeSettings()
        self.assertEqual((s.regular_entry_ttl_away_pct, s.regular_entry_ttl_hard_min, s.resting_recheck_mode),
                         (0.0, 0, 'any'))
        self.h.settings.regular_entry_ttl_min = 15
        self.h.cycle(at(10, 15), Intraday_Last=9.81)        # the price at the limit: still cancelled at the TTL
        self.assertEqual(self.working(), 0)
        exp = self.records('entry_expired')
        self.assertEqual(exp[0]['reason'], 'regular-session buy still working after 15 min')
        self.assertNotIn('away_pct', exp[0])

    def test_away_keeps_a_buy_near_its_limit(self):
        self.h.settings.regular_entry_ttl_min = 15
        self.h.settings.regular_entry_ttl_away_pct = 1.0
        self.h.cycle(at(10, 15), Intraday_Last=9.85)        # 0.5% over the limit
        self.h.cycle(at(10, 40), Intraday_Last=9.85)
        self.assertEqual(self.working(), 1)
        self.assertFalse(self.records('entry_expired'))

    def test_away_cancels_a_buy_the_price_ran_from(self):
        self.h.settings.regular_entry_ttl_min = 15
        self.h.settings.regular_entry_ttl_away_pct = 1.0
        self.h.cycle(at(10, 10), Intraday_Last=10.2)        # under the TTL: kept whatever the price
        self.assertEqual(self.working(), 1)
        self.h.cycle(at(10, 15), Intraday_Last=10.0)        # 2.04% over the limit
        self.assertEqual(self.working(), 0)
        exp = self.records('entry_expired')[0]
        self.assertEqual((exp['away_pct'], exp['last'], exp['limit'], exp['ttl_min']), (1.0, 10.0, 9.8, 15))
        self.assertIn('over the limit', exp['reason'])

    def test_away_without_a_price_cancels_as_before(self):
        self.h.settings.regular_entry_ttl_min = 15
        self.h.settings.regular_entry_ttl_away_pct = 1.0
        tr = self.h.trader(at(10, 15))
        tr._expire_ext_entries({})
        self.assertEqual(self.working(), 0)
        self.assertIn('no price', self.records('entry_expired')[0]['reason'])

    def test_hard_limit_cancels_a_buy_kept_by_away(self):
        self.h.settings.regular_entry_ttl_min = 15
        self.h.settings.regular_entry_ttl_away_pct = 3.0
        self.h.settings.regular_entry_ttl_hard_min = 30
        self.h.cycle(at(10, 25), Intraday_Last=9.85)
        self.assertEqual(self.working(), 1)
        self.h.cycle(at(10, 30), Intraday_Last=9.85)
        self.assertEqual(self.working(), 0)
        exp = self.records('entry_expired')[0]
        self.assertEqual(exp['hard_min'], 30)
        self.assertIn('hard limit', exp['reason'])

    def test_hard_limit_alone(self):
        self.h.settings.regular_entry_ttl_hard_min = 20
        self.h.cycle(at(10, 15), Intraday_Last=10.0)
        self.assertEqual(self.working(), 1)
        self.h.cycle(at(10, 20), Intraday_Last=10.0)
        self.assertEqual(self.working(), 0)

    def test_hard_limit_leaves_forced_quota_buys(self):
        self.h.settings.regular_entry_ttl_hard_min = 20
        self.h.trader(at(10, 0)).ledger.append('entry_levels', ticker='RUN', levels={}, quota={'forced': True})
        self.h.cycle(at(10, 30), Intraday_Last=10.0)
        self.assertEqual(self.working(), 1)

    def recheck(self, why, align_now, when=at(10, 5)):
        self.h.settings.resting_entry_recheck = True
        self.h.settings.resting_recheck_mode = 'hard'
        with mock.patch.object(Trader, '_pre_buy', lambda *a, **k: why), \
                mock.patch.object(Trader, '_mtf', lambda *a, **k: {'align': align_now}):
            self.h.cycle(when)

    def test_recheck_hard_keeps_a_one_frame_flicker(self):
        self.levels(3)
        self.recheck('step2 score 40 < 50: align -10', 2)
        self.recheck('step2 score 40 < 50: align -10', 2, at(10, 10))
        self.assertEqual(self.working(), 1)
        self.assertFalse(self.records('entry_rechecked'))
        kept = self.records('entry_recheck_kept')
        self.assertEqual(len(kept), 1)                      # logged once per ticker and reason
        self.assertEqual((kept[0]['ticker'], kept[0]['step']), ('RUN', 2))
        self.assertIn('align 3 at placement, 2 now', kept[0]['reason'])

    def test_recheck_hard_cancels_on_a_drop_of_two(self):
        self.levels(4)
        self.recheck('step2 score 40 < 50: align -10', 2)
        self.assertEqual(self.working(), 0)
        rc = self.records('entry_rechecked')[0]
        self.assertEqual(rc['step'], 2)
        self.assertIn('align 4 at placement, 2 now', rc['reason'])

    def test_recheck_hard_keeps_a_veto_without_an_align_drop(self):
        self.levels(3)
        self.recheck('step2 veto distribution (score 60): align +10', 3)
        self.assertEqual(self.working(), 1)

    def test_recheck_hard_cancels_on_a_hard_flag(self):
        self.levels(3)
        self.recheck('step1 toxicity: hard flags atm', 3)
        self.assertEqual(self.working(), 0)
        self.assertEqual(self.records('entry_rechecked')[0]['step'], 1)

    def test_recheck_hard_keeps_a_soft_step1(self):
        self.levels(3)
        self.recheck('step1 toxicity: toxicity 70 at or over 60', 3)
        self.assertEqual(self.working(), 1)
        self.assertIn('not a hard flag', self.records('entry_recheck_kept')[0]['reason'])

    def test_recheck_hard_cancels_on_an_override_block(self):
        self.levels(3)
        self.recheck('override block: manual (by the owner, until 16:00)', 3)
        self.assertEqual(self.working(), 0)

    def test_recheck_hard_without_a_placement_align_cancels_as_any(self):
        self.recheck('step2 score 40 < 50: align -10', 2)    # the harness's entry line has no grid
        self.assertEqual(self.working(), 0)

    def test_recheck_any_cancels_a_one_frame_flicker(self):
        self.levels(3)
        self.h.settings.resting_entry_recheck = True
        with mock.patch.object(Trader, '_pre_buy', lambda *a, **k: 'step2 score 40 < 50: align -10'), \
                mock.patch.object(Trader, '_mtf', lambda *a, **k: {'align': 2}):
            self.h.cycle(at(10, 5))
        self.assertEqual(self.working(), 0)

    def test_settings_declared_and_checked(self):
        for k in ('regular_entry_ttl_away_pct', 'regular_entry_ttl_hard_min', 'resting_recheck_mode'):
            self.assertIn(k, settings_catalog.TRADER)
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 'trade_settings.json'
            p.write_text('{"regular_entry_ttl_away_pct": 1.5, "regular_entry_ttl_hard_min": 45, '
                         '"resting_recheck_mode": "hard"}')
            s = TradeSettings.load(p)
            self.assertEqual((s.regular_entry_ttl_away_pct, s.regular_entry_ttl_hard_min, s.resting_recheck_mode),
                             (1.5, 45, 'hard'))
            for bad in ('{"resting_recheck_mode": "soft"}', '{"regular_entry_ttl_away_pct": -1}',
                        '{"regular_entry_ttl_hard_min": -5}', '{"regular_entry_ttl_hard_min": 1.5}'):
                p.write_text(bad)
                with self.assertRaises(TradeConfigError):
                    TradeSettings.load(p)


def halt_item(halted_at, resumed_at=None):
    """A nasdaq_halts item as the news database holds it: 'time' the halt (ISO UTC), the resume in the title / extra."""
    from zoneinfo import ZoneInfo
    utc = halted_at.replace(tzinfo=ZoneInfo('America/New_York')).astimezone(datetime.timezone.utc)
    title = 'RUN trading halted (LUDP Volatility Trading Pause)'
    extra = {'reason': 'LUDP', 'resumed': ''}
    if resumed_at is not None:
        stamp = resumed_at.strftime('%m/%d/%Y %H:%M:%S')
        title += f", resumed {stamp} ET"
        extra['resumed'] = stamp
    return {'kind': 'halt', 'title': title, 'time': utc.strftime('%Y-%m-%dT%H:%M:%SZ'), 'extra': extra}


class HaltGuardTests(unittest.TestCase):
    """D: 11/03 DTST bought during its LULD halt (-$652); CNSY's buy rested through 3 halts (-$484)."""

    def run_cycle(self, halts, when=None, **over):
        h = Harness(rows=[plan_row()])
        self.addCleanup(h.close)
        for k, v in over.items():
            setattr(h.settings, k, v)
        with mock.patch.object(Trader, '_halt_items', lambda self, t: list(halts)):
            h.cycle(when or at(10, 20))
        recs = h.trader(at(11, 0)).ledger.records
        buys = [r for r in recs if r['event'] == 'placed' and r['intent']['side'] == 'BUY']
        refused = [r['reason'] for r in recs if r['event'] == 'refused']
        return buys, refused

    def test_off_is_no_change(self):
        buys, refused = self.run_cycle([halt_item(at(10, 10))])
        self.assertEqual(len(buys), 1)
        self.assertFalse(refused)

    def test_no_buy_while_halted(self):
        buys, refused = self.run_cycle([halt_item(at(10, 10))], halt_guard=True)
        self.assertFalse(buys)
        self.assertTrue(refused[-1].startswith('step3 halt: halted (RUN trading halted'))

    def test_no_buy_right_after_the_resume(self):
        item = halt_item(at(10, 10), datetime.datetime.combine(DAY, datetime.time(10, 17, 30)))
        buys, refused = self.run_cycle([item], halt_guard=True)
        self.assertFalse(buys)
        self.assertEqual(refused[-1], 'step3 halt: resumed 2m30s ago (halt_guard_resume_min 5)')

    def test_resume_boundary_and_message(self):
        """11/05 NTCL: "resumed 5.0 min ago (halt_guard_resume_min 5)" was 4.97 min. Refused only while under the
        window (strict <), the elapsed time shown as XmYYs rounded down; at exactly 5 min the buy goes in."""
        from osa_sip.broker.trader import _ago
        self.assertEqual(_ago(4.97), '4m58s')
        self.assertEqual(_ago(299.9 / 60), '4m59s')
        self.assertEqual(_ago(-1), '0m00s')
        resumed = datetime.datetime.combine(DAY, datetime.time(10, 15, 2))      # 4 min 58 s before 10:20
        buys, refused = self.run_cycle([halt_item(at(10, 10), resumed)], halt_guard=True)
        self.assertFalse(buys)
        self.assertEqual(refused[-1], 'step3 halt: resumed 4m58s ago (halt_guard_resume_min 5)')
        buys, refused = self.run_cycle([halt_item(at(10, 10), at(10, 15))], halt_guard=True)    # exactly 5 min
        self.assertEqual(len(buys), 1, refused)

    def test_buy_after_the_resume_window(self):
        item = halt_item(at(10, 5), at(10, 10))
        buys, refused = self.run_cycle([item], halt_guard=True)
        self.assertEqual(len(buys), 1)
        buys, refused = self.run_cycle([halt_item(at(10, 15), at(10, 18))], halt_guard=True, halt_guard_resume_min=0)
        self.assertEqual(len(buys), 1)          # 0: only while halted

    def test_no_news_never_refuses(self):
        buys, _ = self.run_cycle([], halt_guard=True)
        self.assertEqual(len(buys), 1)

    def resting(self, halts, **over):
        h = Harness(rows=[plan_row()])
        self.addCleanup(h.close)
        for k, v in over.items():
            setattr(h.settings, k, v)
        h.cycle(at(10, 0))                      # the buy rests (no halt known)
        with mock.patch.object(Trader, '_halt_items', lambda self, t: list(halts)):
            h.trader(t_(10, 12, 30)).fast_pass()
        return h

    def test_resting_buy_cancelled_on_a_new_halt(self):
        h = self.resting([halt_item(at(10, 10))], halt_guard=True)
        self.assertEqual(h.state().open_orders(purpose='entry'), [])
        recs = [r for r in h.trader(at(11, 0)).ledger.records if r['event'] == 'entry_halted']
        self.assertEqual(recs[0]['legs'], ['b1'])

    def test_resumed_halt_after_the_buy_still_cancels(self):
        h = self.resting([halt_item(at(10, 5), at(10, 10))], halt_guard=True)
        self.assertEqual(h.state().open_orders(purpose='entry'), [])

    def test_halt_before_the_buy_keeps_it(self):
        h = self.resting([halt_item(at(9, 40), at(9, 45))], halt_guard=True)
        self.assertEqual(len(h.state().open_orders(purpose='entry')), 1)

    def test_resting_buy_kept_with_the_guard_off(self):
        h = self.resting([halt_item(at(10, 10))])
        self.assertEqual(len(h.state().open_orders(purpose='entry')), 1)

    def test_resume_time_from_the_title(self):
        item = {'title': 'DTST trading halted (LUDP), resumed 11/03/2026 10:15:29 ET'}
        self.assertEqual(_resume_time(item), datetime.datetime(2026, 11, 3, 10, 15, 29))
        self.assertIsNone(_resume_time({'title': 'DTST trading halted (LUDP)'}))

    def test_settings_declared(self):
        s = TradeSettings()
        self.assertEqual((s.halt_guard, s.halt_guard_resume_min), (False, 5))
        for k in ('halt_guard', 'halt_guard_resume_min'):
            self.assertIn(k, settings_catalog.TRADER)


if __name__ == '__main__':
    unittest.main()
