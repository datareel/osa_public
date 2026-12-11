# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Offline tests of Webull's per-endpoint rate limits (2026-10-29, second pass after the 429s): the sliding
window per endpoint and app key, the shared rate folder, the balance / positions / open orders caches, fill
invalidation, flatten priority inside a cycle, and a load simulation with 21 working orders.
python3 -m unittest tests.test_rate_classes
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

from test_broker import FakeResponse, FakeSdk, Harness, at, plan_row  # noqa: E402
from test_rate_limit import Clock, ListingBroker  # noqa: E402

from osa_sip.broker.apis.webull import ENDPOINT_LIMITS, WebullBroker, endpoint_limits, rate_dir  # noqa: E402
from osa_sip.broker.base import EndpointLimiter  # noqa: E402
from osa_sip.broker.settings import Credentials  # noqa: E402

LIMITED = ('balance', 'positions', 'open orders', 'order detail')


def worst_window(times, seconds=2.0) -> int:
    """The most calls in any `seconds` long window."""
    times = sorted(times)
    return max((sum(1 for u in times[i:] if u - t < seconds) for i, t in enumerate(times)), default=0)


class LimiterTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.clock = Clock()
        self.clock.sleep_calls = []

    def limiter(self):
        return EndpointLimiter(self.tmp.name, ENDPOINT_LIMITS, clock=self.clock, sleep=self.clock.sleep)

    def test_two_per_two_seconds_then_wait(self):
        lim = self.limiter()
        self.assertEqual(lim.take('positions'), 0.0)
        self.assertEqual(lim.take('positions'), 0.0)
        waited = lim.take('positions')
        self.assertAlmostEqual(waited, 2.05)
        self.assertEqual(lim.calls_in_window('positions'), 1)       # the first two slid out of the window
        self.assertEqual(lim.take('balance'), 0.0)                  # each endpoint has its own counter

    def test_shared_by_processes(self):
        a, b = self.limiter(), self.limiter()
        a.take('order detail')
        a.take('order detail')
        self.assertGreater(b.take('order detail'), 0)

    def test_unknown_endpoint_is_free(self):
        self.assertEqual(self.limiter().take('something new'), 0.0)

    def test_quote_limit_by_host(self):
        self.assertEqual(endpoint_limits('api.sandbox.webull.com')['quotes'], (30, 60))
        self.assertEqual(endpoint_limits('api.webull.com')['quotes'], (60, 60))

    def test_rate_folder_is_per_app_key(self):
        paths = SimpleNamespace(mode_dir=lambda m: Path('/d/trading/webull') / m)
        self.assertEqual(rate_dir(paths, 'paper', 'KEY1'), rate_dir(paths, 'live', 'KEY1'))
        self.assertNotEqual(rate_dir(paths, 'paper', 'KEY1'), rate_dir(paths, 'paper', 'KEY2'))
        self.assertNotIn('KEY1', str(rate_dir(paths, 'paper', 'KEY1')))   # a hash, never the key


class CountingSdk(FakeSdk):
    def __init__(self, working=0, clock=None):
        super().__init__()
        self.clock = clock or (lambda: 0.0)
        self.log = []                                   # (endpoint, time)
        self.working = {f"C{i}": {'client_order_id': f"C{i}", 'status': 'SUBMITTED', 'filled_quantity': '0'}
                        for i in range(working)}
        base = self.account_v2
        self.account_v2 = SimpleNamespace(
            get_account_list=base.get_account_list,
            get_account_balance=self._count('balance', base.get_account_balance),
            get_account_position=self._count('positions', base.get_account_position))
        o = self.order_v3
        o.get_order_detail = self._count('order detail', self._detail)
        o.list_order_open = self._count('open orders', self._list)
        o.cancel_order = self._count('cancel', self._cancel)
        o.place_order = self._count('place', o.place_order)

    def _count(self, name, fn):
        def call(*a, **kw):
            self.log.append((name, self.clock()))
            return fn(*a, **kw)
        return call

    def _list(self, account_id, pagination_key=None):
        return FakeResponse(200, {'orders': list(self.working.values())})

    def _detail(self, account_id, cid):
        status = 'SUBMITTED' if cid in self.working else 'CANCELLED'
        return FakeResponse(200, {'orders': [{'client_order_id': cid, 'status': status, 'filled_quantity': '0'}]})

    def _cancel(self, account_id, cid):
        self.working.pop(cid, None)
        return FakeResponse(200, {})

    def times(self, name):
        return [t for n, t in self.log if n == name]


class CacheTests(unittest.TestCase):
    def setUp(self):
        self.sdk = CountingSdk(working=3)
        self.b = WebullBroker(Credentials('k', 's', account_id='ACC1'), 'paper', client=self.sdk)

    def count(self, name):
        return len(self.sdk.times(name))

    def test_settled_cash_and_positions_once_a_run(self):
        for _ in range(5):
            self.b.settled_cash()
            self.b.positions()
        self.assertEqual((self.count('balance'), self.count('positions')), (1, 1))

    def test_an_order_change_drops_balance_positions_and_open_orders(self):
        self.b.settled_cash(), self.b.positions(), self.b.open_order_map()
        self.b.cancel('C1')
        self.b.settled_cash(), self.b.positions(), self.b.open_order_map()
        # PROD broker_webull.h 11/20: the positions cache is dropped after an order change too
        self.assertEqual((self.count('balance'), self.count('positions'), self.count('open orders')), (2, 2, 2))
        self.b.invalidate_cache()
        self.b.positions()
        self.assertEqual(self.count('positions'), 3)

    def test_open_order_list_is_reused_only_briefly(self):
        self.b.open_order_map()
        self.b.open_order_map()
        self.assertEqual(self.count('open orders'), 1)
        self.b.OPEN_ORDERS_CACHE_SEC = 0.0      # a sync waiting for fills always asks again
        self.b.open_order_map()
        self.assertEqual(self.count('open orders'), 2)

    def test_check_counts_the_paged_list_every_leg(self):
        """check's open order count is the trader's paged list (OCO legs one each), not get_order_open."""
        self.sdk.working['C1']['combo'] = [{'client_order_id': 'C1s', 'status': 'SUBMITTED', 'filled_quantity': '0'}]
        self.sdk.order_v3.get_order_open = lambda *a, **k: (_ for _ in ()).throw(AssertionError('one-page list'))
        lines = self.b.check_lines('paper')
        self.assertIn('  open orders at Webull: 4', lines)

    def test_cached_map_is_a_copy(self):
        self.b.open_order_map().clear()
        self.assertEqual(len(self.b.open_order_map()), 3)


class InvalidatingBroker(ListingBroker):
    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.invalidations = 0
        self.priority = 'cycle'
        self.seen = []

    def invalidate_cache(self):
        self.invalidations += 1

    def cancel(self, client_order_id):
        self.seen.append(('cancel', self.priority))
        return super().cancel(client_order_id)

    def place(self, *a, **kw):
        self.seen.append(('place', self.priority))
        return super().place(*a, **kw)


class TraderTests(unittest.TestCase):
    def test_a_recorded_fill_invalidates_the_cache(self):
        h = Harness()
        self.addCleanup(h.close)
        h.broker = InvalidatingBroker(100000.0)
        h.cycle(at(9, 40))
        h.broker.invalidations = 0
        h.trader(at(9, 41))._sync()
        self.assertEqual(h.broker.invalidations, 0)             # nothing filled
        h.broker.update_prices({'RUN': 9.7}, at(9, 42))
        h.trader(at(9, 42))._sync()
        self.assertGreater(h.broker.invalidations, 0)

    def test_flatten_runs_at_flatten_priority_and_restores_it(self):
        h = Harness()
        self.addCleanup(h.close)
        h.broker = InvalidatingBroker(100000.0)
        h.cycle(at(9, 40))
        h.broker.seen = []
        h.trader(at(9, 41)).flatten('kill: test')
        self.assertTrue(h.broker.seen)
        self.assertTrue(all(p == 'flatten' for _, p in h.broker.seen), h.broker.seen)
        self.assertEqual(h.broker.priority, 'cycle')

    def test_kill_trip_with_flatten_inside_a_cycle(self):
        h = Harness()
        self.addCleanup(h.close)
        h.broker = InvalidatingBroker(100000.0)
        h.cycle(at(9, 40))
        h.broker.seen = []
        h.trader(at(9, 41)).trip('test trip', flatten=True)
        self.assertTrue(h.broker.seen and all(p == 'flatten' for _, p in h.broker.seen), h.broker.seen)
        self.assertEqual(h.broker.priority, 'cycle')


class LoadSimulationTests(unittest.TestCase):
    """21 working orders; a cycle (5 entry checks, positions checks, two syncs, 6 cancels each confirmed
    by a detail call), a fast pass and a flatten of every order run interleaved, one process each, on one
    app key. Worst 2 s window per account / order endpoint with the limiter (<= 2) and without it."""

    def run_load(self, limited: bool):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        clock = Clock()
        clock.sleep_calls = []
        sdk = CountingSdk(working=21, clock=clock)

        def broker(priority):
            lim = EndpointLimiter(tmp.name, ENDPOINT_LIMITS, clock=clock, sleep=clock.sleep) if limited else None
            return WebullBroker(Credentials('k', 's', account_id='ACC1'), 'paper', client=sdk,
                                priority=priority, sleep=clock.sleep, limiter=lim)

        cyc, fast, flat = broker('cycle'), broker('fast'), broker('flatten')
        for b in (cyc, fast, flat):
            b.OPEN_ORDERS_CACHE_SEC = 0.0       # worst case: no list reuse
            b.CACHE_SEC = 0.0                   # and no balance / positions reuse either
        cycle = [cyc.settled_cash] * 5 + [cyc.positions] * 3 + [cyc.open_order_map]
        cycle += [lambda i=i: cyc.order(f"C{i}") for i in range(7)]                  # left the list
        for i in range(6):
            cycle += [lambda i=i: cyc.cancel(f"C{i}"), lambda i=i: cyc.order(f"C{i}")]
        cycle += [cyc.open_order_map, cyc.positions]
        fastp = [fast.open_order_map, fast.positions] * 4
        flatten = []
        for i in range(21):
            flatten += [lambda i=i: flat.cancel(f"C{i}"), lambda i=i: flat.order(f"C{i}")]
        flatten += [flat.open_order_map, flat.positions] * 3
        queues = [cycle, fastp, flatten]
        while any(queues):
            for q in queues:
                if q:
                    q.pop(0)()
        return {name: worst_window(sdk.times(name)) for name in LIMITED}, clock.t - 1000.0

    def test_worst_two_second_window(self):
        worst, took = self.run_load(limited=True)
        self.assertTrue(all(n <= 2 for n in worst.values()), worst)
        unlimited, _ = self.run_load(limited=False)
        self.assertGreater(max(unlimited.values()), 2)          # the bursts the 429s came from
        self.assertLess(took, 120)                              # and the flatten still finishes fast
        print(f"\n  load simulation, worst 2 s window: limited {worst} (took {took:.1f} s simulated), "
              f"unlimited {unlimited}")


if __name__ == '__main__':
    unittest.main()
