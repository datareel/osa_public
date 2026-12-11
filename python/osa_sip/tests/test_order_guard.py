# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Offline tests of the broker-layer order guard (broker/order_guard.py, the Knight Capital lesson): the order-rate
cap per rolling 60 s / 10 min (persisted across processes, kill switch trip), the position-count check before a
buy (hard cap, runaway trip, one open entry a ticker), and the short / manual paths.
python3 -m unittest tests.test_order_guard (from python/osa_sip). No network, no broker.
"""

from __future__ import annotations

import datetime
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

from osa_sip.broker import order_guard, risk  # noqa: E402
from osa_sip.broker.planner import OrderIntent  # noqa: E402
from osa_sip.broker.base import DryRunBroker  # noqa: E402
from test_broker import Harness, at, v1_settings  # noqa: E402


def buys(ticker: str, n: int = 3, tag: str = 'a') -> list:
    return [OrderIntent(ticker, f"b{k}", 'BUY', 'LIMIT', 10, f"{ticker}-{tag}-b{k}", limit_price=9.9 - k * 0.1)
            for k in range(1, n + 1)]


class Clock:
    def __init__(self, when: datetime.datetime):
        self.when = when

    def __call__(self):
        return self.when

    def advance(self, seconds: float):
        self.when += datetime.timedelta(seconds=seconds)


class RateTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.folder = Path(self.tmp.name)
        self.clock = Clock(at(10, 0))
        self.settings = v1_settings(order_cap_per_min=5, order_cap_per_10min=12)

    def rate(self, mode='paper'):
        return order_guard.OrderRate(self.folder, self.settings, mode, self.clock)   # a new process each time

    def test_cap_per_minute_survives_new_processes(self):
        for _ in range(5):
            self.assertEqual(self.rate().admit('replace'), '')
        why = self.rate().admit('replace')
        self.assertIn('order-rate cap: 5 orders in the last 60 s', why)
        self.assertEqual(self.rate().counts(), {'min': 5, '10min': 5})      # a refusal takes no slot
        self.clock.advance(61)
        self.assertEqual(self.rate().admit('place', 2), '')                  # the minute rolled over

    def test_ten_minute_cap(self):
        for k in range(12):
            self.assertEqual(self.rate().admit('cancel' if k % 2 else 'place'), '')
            self.clock.advance(31)
        why = self.rate().admit('place')
        self.assertIn('per 10 min', why)
        self.clock.advance(600)
        self.assertEqual(self.rate().admit('place'), '')

    def test_exits_and_cancels_keep_a_reserve_to_twice_the_cap(self):
        for _ in range(5):
            self.rate().admit('place')
        self.assertTrue(self.rate().admit('replace'))
        for _ in range(5):
            self.assertEqual(self.rate().admit('cancel', reducing=True), '')
        self.assertIn('twice the cap', self.rate().admit('cancel', reducing=True))

    def test_a_batch_counts_each_order(self):
        self.assertEqual(self.rate().admit('place', 3), '')
        self.assertTrue(self.rate().admit('place', 3))     # 3 + 3 > 5
        self.assertEqual(self.rate().admit('place', 2), '')

    def test_live_never_looser_and_zero_is_off(self):
        s = v1_settings(order_cap_per_min=30, order_cap_per_10min=90)
        self.assertEqual(order_guard.caps(s, 'live'), (15, 40))
        self.assertEqual(order_guard.caps(s, 'paper'), (30, 90))
        self.assertEqual(order_guard.caps(v1_settings(order_cap_per_min=0, order_cap_per_10min=0), 'paper'), (0, 0))
        self.assertEqual(order_guard.caps(v1_settings(order_cap_per_min=0), 'live')[0], 15)
        self.assertEqual(order_guard.caps(v1_settings(order_cap_per_min=5), 'live')[0], 5)
        off = order_guard.OrderRate(self.folder, v1_settings(order_cap_per_min=0, order_cap_per_10min=0), 'paper')
        for _ in range(1000):
            self.assertEqual(off.admit('place'), '')

    def test_future_times_from_an_earlier_replay_are_dropped(self):
        for _ in range(5):
            self.rate().admit('place')
        self.clock.when = at(9, 0)                  # a replay started earlier in the day
        self.assertEqual(self.rate().admit('place'), '')

    def test_corrupt_file_is_an_empty_counter(self):
        (self.folder / order_guard.FILE).write_text('{not json')
        self.assertEqual(self.rate().admit('place'), '')


class TraderGuardTest(unittest.TestCase):
    def setUp(self):
        self.h = Harness(settings=v1_settings(order_cap_per_min=6, order_cap_per_10min=15))
        self.addCleanup(self.h.close)

    def ledger(self, when):
        return self.h.trader(when).ledger.records

    def test_normal_day_is_unaffected(self):
        out = self.h.cycle(at(10, 0))
        self.assertNotIn('kill', out.lower())
        recs = self.ledger(at(10, 0))
        self.assertFalse([r for r in recs if r['event'] == 'order_guard'])
        self.assertTrue([r for r in recs if r['event'] == 'placed'])
        self.assertFalse(self.h.trader(at(10, 0)).kill.tripped())

    def test_replace_storm_stops_at_the_cap_and_trips_the_kill_switch(self):
        self.h.cycle(at(10, 0))
        used = order_guard.OrderRate(self.h.paths.mode_dir('dry_run'), self.h.settings, 'dry_run',
                                     lambda: at(10, 0)).counts()['min']
        order = self.h.state().open_orders()[0]
        before = sum(1 for c in self.h.broker.calls if c[0] == 'replace')
        for k in range(50):                     # a runaway: each one a new process, like cron / the fast passes
            self.h.trader(at(10, 0))._replace(order, limit_price=round(9.0 + k * 0.01, 2))
        replaces = sum(1 for c in self.h.broker.calls if c[0] == 'replace') - before
        self.assertEqual(replaces, 6 - used)
        t = self.h.trader(at(10, 0))
        self.assertTrue(t.kill.tripped())
        self.assertIn('order-rate cap', t.kill.reason())
        self.assertEqual(t.kill.info()['category'], risk.ORDER_CAP)
        self.assertIsNotNone(t.kill.info()['auto_reset_at'])      # dry_run / paper / virtual reset; live by hand
        self.assertIsNotNone(risk.auto_reset_at(risk.ORDER_CAP, 'paper', at(10, 0)))
        self.assertIsNone(risk.auto_reset_at(risk.ORDER_CAP, 'live', at(10, 0)))
        guard = [r for r in t.ledger.records if r['event'] == 'order_guard']
        self.assertTrue(guard and all(r['action'] == 'replace' for r in guard))

    def test_protective_replace_is_risk_reducing(self):
        """11/11 review: a replace of a protective stop / target (an exit order) counts like a sell or a cancel, with
        the reserve to twice the cap; an entry buy's replace stops at the cap."""
        from osa_sip.broker import trader as tmod
        clock = Clock(at(10, 0))
        t = self.h.trader(clock())
        rate = order_guard.OrderRate(self.h.paths.mode_dir('dry_run'), self.h.settings, 'dry_run', clock)
        while not rate.admit('place'):          # fill the minute to the cap (6) with entry places
            pass
        entry = {'client_order_id': 'E1', 'ticker': 'AAA', 'side': 'BUY', 'purpose': 'entry', 'leg': 'b1',
                 'order_type': 'LIMIT', 'limit_price': 9.9, 'status': 'SUBMITTED'}
        stop = {'client_order_id': 'S1', 'ticker': 'AAA', 'side': 'SELL', 'purpose': 'exit', 'leg': 's',
                'order_type': 'STOP', 'stop_price': 9.0, 'status': 'SUBMITTED'}
        target = dict(stop, client_order_id='T1', leg='t1', order_type='LIMIT', limit_price=11.0)
        self.assertTrue(tmod._protective(stop) and tmod._protective(target))
        self.assertFalse(tmod._protective(entry))
        sent = []
        self.h.broker.replace = lambda cid, **change: sent.append(cid)
        t._replace(entry, limit_price=9.95)                 # at the cap: refused and tripped
        self.assertEqual(sent, [])
        guard = [r for r in t.ledger.records if r['event'] == 'order_guard']
        self.assertEqual(guard[-1]['action'], 'replace')
        self.assertTrue(t.kill.tripped())
        for k in range(6):                                  # the stop moves go out up to twice the cap (12)
            t._replace(stop if k % 2 else target, **({'stop_price': 9.1} if k % 2 else {'limit_price': 11.1}))
        self.assertEqual(sent, ['T1', 'S1'] * 3)
        t._replace(stop, stop_price=9.2)                    # past twice the cap nothing is sent
        self.assertEqual(len(sent), 6)
        self.assertIn('stop / target moves', [r for r in t.ledger.records if r['event'] == 'order_guard'][-1]['reason'])

    def test_reentry_loop_is_stopped_by_count_and_by_time(self):
        clock = Clock(at(10, 0))
        per_step = []
        for k in range(40):                     # place a ladder, cancel it, place again: every 5 s, for 200 s
            n0 = len(self.h.broker.calls)
            t = self.h.trader(clock())
            t._place(buys('LOOP', 3, tag=str(k)), preview=False)
            for o in t.ledger.state().open_orders('LOOP'):
                t._cancel(o, 'loop')
            new = self.h.broker.calls[n0:]
            per_step.append((sum(len(c[1]) for c in new if c[0] == 'place'), sum(1 for c in new if c[0] == 'cancel')))
            clock.advance(5)
        first_minute = per_step[:12]
        self.assertLessEqual(sum(p for p, _ in first_minute), 6)               # 6 a minute (places)
        self.assertLessEqual(sum(p + c for p, c in first_minute), 12)          # cancels: the reserve to twice it
        self.assertLessEqual(sum(p for p, _ in per_step), 15)                  # 15 in any 10 minutes
        self.assertLess(sum(p for p, _ in per_step), 3 * 40)                   # the loop alone would send 120
        t = self.h.trader(clock())
        self.assertTrue(t.kill.tripped())
        self.assertIn('order guard', t.kill.reason())
        self.assertIn('order-rate cap', t.kill.reason())
        # and once tripped, a real cycle places no new entries
        n0 = sum(1 for c in self.h.broker.calls if c[0] == 'place')
        self.h.cycle(clock())
        self.assertEqual(sum(1 for c in self.h.broker.calls if c[0] == 'place'), n0)

    def test_one_open_entry_a_ticker(self):
        t = self.h.trader(at(10, 0))
        t._place(buys('ONE', 3, 'a'), preview=False)
        t = self.h.trader(at(10, 0))
        t._place(buys('ONE', 3, 'b'), preview=False)        # a second ladder of the same ticker
        placed = [c for c in self.h.broker.calls if c[0] == 'place']
        self.assertEqual(sum(len(c[1]) for c in placed), 3)
        refused = [r for r in t.ledger.records if r['event'] == 'order_guard']
        self.assertIn('max_entry_buys_per_ticker', refused[-1]['reason'])
        self.assertFalse(t.kill.tripped())                  # refused, not a runaway


class FakePositions(DryRunBroker):
    def __init__(self, held: dict, working: dict | None = None):
        super().__init__(100000.0)
        self.held, self.working = held, working or {}

    def positions(self):
        return dict(self.held)

    def open_order_details(self):
        return {cid: {'symbol': t, 'side': 'BUY'} for cid, t in self.working.items()}


class PositionCapTest(unittest.TestCase):
    S = dict(max_broker_positions=4, max_open_positions=3, news_slots=0, news_book=False)

    def test_at_the_cap_a_new_ticker_is_refused_an_add_is_not(self):
        s = v1_settings(**self.S)
        b = FakePositions({'A': 10, 'B': 10, 'C': 10}, {'x1': 'D'})
        why, runaway = order_guard.check_buys(b, s, 'paper', {'E': 3}, [])
        self.assertIn('hard cap of 4', why)
        self.assertFalse(runaway)
        self.assertEqual(order_guard.check_buys(b, s, 'paper', {'A': 1}, []), ('', False))
        self.assertEqual(order_guard.check_buys(FakePositions({'A': 1}), s, 'paper', {'E': 3}, []), ('', False))

    def test_more_positions_than_the_cap_is_a_runaway(self):
        b = FakePositions({t: 5 for t in 'ABCDEF'})
        why, runaway = order_guard.check_buys(b, v1_settings(**self.S), 'paper', {'A': 1}, [])
        self.assertTrue(runaway)
        self.assertIn('runaway', why)

    def test_the_cap_is_never_below_the_traders_own_books(self):
        s = v1_settings(max_broker_positions=4, max_open_positions=10, news_slots=2, news_book=False)
        self.assertEqual(order_guard.position_cap(s, 'paper'), 12)
        self.assertEqual(order_guard.position_cap(v1_settings(max_broker_positions=0), 'paper'), 0)
        news = v1_settings(max_broker_positions=4, max_open_positions=3, news_slots=0, news_book=True,
                           news_max_open_positions=10)
        self.assertEqual(order_guard.position_cap(news, 'paper'), 13)     # the news book's positions count

    def test_trader_runaway_trips_the_kill_switch(self):
        h = Harness(settings=v1_settings(**self.S))
        self.addCleanup(h.close)
        h.broker = FakePositions({t: 5 for t in 'ABCDEF'})
        t = h.trader(at(10, 0))
        t._place(buys('NEW'), preview=False)
        self.assertFalse([c for c in h.broker.calls if c[0] == 'place'])
        self.assertTrue(t.kill.tripped())
        self.assertIn('runaway', t.kill.reason())

    def test_broker_positions_unavailable_fails_closed(self):
        class Down(DryRunBroker):
            def positions(self):
                raise RuntimeError('down')
        why, _ = order_guard.check_buys(Down(), v1_settings(**self.S), 'paper', {'A': 1}, [])
        self.assertIn('unavailable', why)


class ManualAndShortTest(unittest.TestCase):
    def test_manual_guard_raises_and_trips(self):
        from osa_sip.broker import manual
        h = Harness(settings=v1_settings(order_cap_per_min=2, order_cap_per_10min=10))
        self.addCleanup(h.close)
        kill = h.trader(at(10, 0)).kill
        m = manual.ManualTrader('dry_run', h.settings, h.paths, h.broker, lambda: at(10, 0), kill=kill,
                                auto_held={})
        m._guard('cancel', [], True)
        m._guard('replace', [], False)
        with self.assertRaises(order_guard.OrderGuardRefused) as ctx:
            m._guard('replace', [], False)
        self.assertEqual(ctx.exception.error_class, 'reject')
        self.assertTrue(kill.tripped())

    def test_short_trader_shares_the_mode_counter(self):
        from osa_sip.broker import short_trader
        h = Harness(settings=v1_settings(order_cap_per_min=3, order_cap_per_10min=10))
        self.addCleanup(h.close)
        kill = h.trader(at(10, 0)).kill
        order_guard.OrderRate(h.paths.mode_dir('dry_run'), h.settings, 'dry_run', lambda: at(10, 0)).admit('place', 3)
        st = short_trader.ShortTrader('dry_run', h.settings, h.paths, h.broker, lambda: at(10, 0), kill=kill)
        st._place([OrderIntent('SH', 's1', 'SHORT', 'LIMIT', 10, 'SH-s1', limit_price=5.0)])
        self.assertFalse([c for c in h.broker.calls if c[0] == 'place'])
        self.assertTrue(kill.tripped())


if __name__ == '__main__':
    unittest.main()
