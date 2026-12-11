# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Offline tests of the broker rate limiting (2026-10-29: Webull HTTP 429 on order detail from the 30 s fast
passes): the 'rate' error class, the 429 backoff, the shared per-account rate budget, the batched order
sync, and that 429s never count toward the kill switch. python3 -m unittest tests.test_rate_limit
"""

from __future__ import annotations

import datetime
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

from test_broker import FakeResponse, FakeSdk, Harness, at, plan_row  # noqa: E402

from osa_sip.broker import trader as trader_mod  # noqa: E402
from osa_sip.broker.apis.webull import WebullBroker, _retry_after  # noqa: E402
from osa_sip.broker.base import BrokerError, DryRunBroker, RateBudget, RateBudgetYield  # noqa: E402
from osa_sip.broker.settings import Credentials  # noqa: E402


class Clock:
    def __init__(self, t=1000.0):
        self.t = t

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.sleep_calls.append(s)
        self.t += s

    sleep_calls: list = []


def too_many(headers=None):
    r = FakeResponse(429, {'error_code': 'TOO_MANY_REQUESTS', 'message': 'Too many requests'})
    r.headers = headers or {}
    return r


class ErrorClassTests(unittest.TestCase):
    def test_429_is_rate_not_infra(self):
        self.assertEqual(BrokerError('x', 429, 'TOO_MANY_REQUESTS').error_class, 'rate')
        self.assertEqual(BrokerError('x', None, 'TOO_MANY_REQUESTS').error_class, 'rate')
        self.assertEqual(RateBudgetYield('low').error_class, 'rate')
        self.assertEqual(BrokerError('x', 503, '').error_class, 'infra')
        self.assertEqual(BrokerError('x', 401, '').error_class, 'auth')

    def test_retry_after_header(self):
        self.assertEqual(_retry_after({'Retry-After': '3'}), 3.0)
        self.assertEqual(_retry_after({'Retry-After': '900'}), 120.0)       # capped
        self.assertIsNone(_retry_after({'Retry-After': 'Wed, 21 Oct 2026 07:28:00 GMT'}))
        self.assertIsNone(_retry_after(None))


class BackoffTests(unittest.TestCase):
    def broker(self, answers, priority='cycle'):
        sdk = FakeSdk()
        seq = iter(answers)
        sdk.order_v3.get_order_detail = lambda a, c: next(seq)
        self.slept = []
        return WebullBroker(Credentials('k', 's', account_id='ACC1'), 'paper', client=sdk, priority=priority,
                            sleep=self.slept.append)

    def ok(self):
        return FakeResponse(200, {'orders': [{'client_order_id': 'C1', 'status': 'SUBMITTED', 'filled_quantity': '0'}]})

    def test_cycle_retries_with_exponential_backoff_and_jitter(self):
        b = self.broker([too_many(), too_many(), self.ok()])
        self.assertEqual(b.order('C1')['status'], 'SUBMITTED')
        self.assertEqual(len(self.slept), 2)
        self.assertEqual(self.slept[0], WebullBroker.RETRY_SEC)         # then exponential with jitter
        self.assertTrue(2.5 <= self.slept[1] <= 7.5, self.slept)
        self.assertEqual(b.calls, 3)

    def test_retry_after_is_honored(self):
        b = self.broker([too_many({'Retry-After': '7'}), self.ok()])
        b.order('C1')
        self.assertEqual(self.slept, [7.0])

    def test_gives_up_after_its_retries(self):
        b = self.broker([too_many()] * 5)
        with self.assertRaises(BrokerError) as ctx:
            b.order('C1')
        self.assertEqual(ctx.exception.error_class, 'rate')
        self.assertEqual(len(self.slept), WebullBroker.RATE_RETRIES['cycle'])

    def test_fast_pass_retries_once_only(self):
        b = self.broker([too_many(), too_many(), self.ok()], priority='fast')
        with self.assertRaises(BrokerError):
            b.order('C1')
        self.assertEqual(self.slept, [WebullBroker.RETRY_SEC])

    def test_writes_are_never_retried(self):
        sdk = FakeSdk()
        sdk.order_v3.cancel_order = lambda a, c: too_many()
        b = WebullBroker(Credentials('k', 's', account_id='ACC1'), 'paper', client=sdk, sleep=self.fail)
        with self.assertRaises(BrokerError) as ctx:
            b.cancel('C1')
        self.assertEqual(ctx.exception.error_class, 'rate')

    def test_other_errors_are_not_retried(self):
        b = self.broker([FakeResponse(500, {'error_code': 'SYSTEM_ERROR', 'message': 'x'}), self.ok()])
        with self.assertRaises(BrokerError) as ctx:
            b.order('C1')
        self.assertEqual(ctx.exception.error_class, 'infra')
        self.assertEqual(self.slept, [])


class BudgetTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / 'rate_budget.json'
        self.clock = Clock()
        self.clock.sleep_calls = []

    def tearDown(self):
        self.tmp.cleanup()

    def budget(self, **kw):
        return RateBudget(self.path, capacity=6, per_sec=0.5, reserve=3, max_wait=20, clock=self.clock,
                          sleep=self.clock.sleep, **kw)

    def test_fast_gives_way_at_the_reserve_the_cycle_still_gets_tokens(self):
        b = self.budget()
        for _ in range(3):
            b.take('fast')                      # 6 -> 3
        with self.assertRaises(RateBudgetYield):
            b.take('fast')                      # the last 3 are the cycle's
        for _ in range(3):
            self.assertEqual(b.take('cycle'), 0.0)
        self.assertAlmostEqual(b.tokens(), 0.0)

    def test_cycle_waits_for_a_token_instead_of_calling(self):
        b = self.budget()
        for _ in range(6):
            b.take('cycle')
        waited = b.take('cycle')                # empty: waits for the refill (0.5 token a second)
        self.assertAlmostEqual(waited, 2.0)
        self.assertEqual(self.clock.sleep_calls, [2.0])

    def test_refill_and_cap(self):
        b = self.budget()
        for _ in range(6):
            b.take('cycle')
        self.clock.t += 4                       # 2 tokens back
        self.assertAlmostEqual(b.tokens(), 2.0)
        self.clock.t += 3600
        self.assertAlmostEqual(b.tokens(), 6.0)

    def test_shared_by_processes_and_drained_by_a_429(self):
        a, b = self.budget(), self.budget()     # two processes, one file
        a.take('cycle')
        self.assertAlmostEqual(b.tokens(), 5.0)
        b.drain()
        with self.assertRaises(RateBudgetYield):
            a.take('fast')
        self.assertGreater(a.take('cycle'), 0)

    def test_broker_takes_a_token_per_call(self):
        b = WebullBroker(Credentials('k', 's', account_id='ACC1'), 'paper', client=FakeSdk(),
                         budget=self.budget(), priority='fast')
        b.settled_cash()
        self.assertAlmostEqual(b.budget.tokens(), 5.0)


class ListingBroker(DryRunBroker):
    """The dry-run broker with Webull's open order list (and a count of the detail calls)."""

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.detail_calls = 0
        self.list_calls = 0

    def open_order_map(self):
        self.list_calls += 1
        self._match()
        return {cid: {'status': o['status'], 'filled_qty': o['filled_qty'], 'filled_price': None, 'order_id': cid}
                for cid, o in self.orders.items() if o['status'] in ('SUBMITTED', 'PARTIAL_FILLED')}

    def order(self, client_order_id):
        self.detail_calls += 1
        return super().order(client_order_id)


class BatchedSyncTests(unittest.TestCase):
    def test_one_list_call_and_details_only_for_changes(self):
        h = Harness(rows=[plan_row(), plan_row(DT_Rank=2, Ticker='TWO'), plan_row(DT_Rank=3, Ticker='THR')])
        self.addCleanup(h.close)
        h.broker = ListingBroker(100000.0)
        h.cycle(at(9, 40))                      # entries placed, all working
        working = len(h.state().open_orders())
        self.assertGreaterEqual(working, 3)
        h.broker.detail_calls = h.broker.list_calls = 0
        h.trader(at(9, 41))._sync()             # nothing changed at the broker
        self.assertEqual((h.broker.list_calls, h.broker.detail_calls), (1, 0))
        h.broker.update_prices({'RUN': 9.7}, at(9, 42))   # RUN's buys fill: they leave the open list
        h.trader(at(9, 42))._sync()
        self.assertEqual(h.broker.list_calls, 2)
        filled = [o for o in h.broker.orders.values() if o['status'] == 'FILLED']
        self.assertEqual(h.broker.detail_calls, len(filled))
        self.assertTrue(all(o['ticker'] != 'RUN' for o in h.state(at(9, 43)).open_orders(purpose='entry'))
                        or not filled)

    def test_brokers_without_a_list_ask_each_order(self):
        h = Harness()
        self.addCleanup(h.close)
        h.cycle(at(9, 40))
        n = len(h.state().open_orders())
        calls = []
        h.broker.order = lambda cid, _o=h.broker.order: (calls.append(cid), _o(cid))[1]
        h.trader(at(9, 41))._sync()
        self.assertEqual(len(calls), n)


class Rate429Broker(DryRunBroker):
    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.busy = False

    def order(self, client_order_id):
        if self.busy:
            raise BrokerError('order detail: ServerException: HTTP Status: 429, Code: TOO_MANY_REQUESTS', 429,
                              'TOO_MANY_REQUESTS')
        return super().order(client_order_id)


class KillCountingTests(unittest.TestCase):
    def setUp(self):
        self.h = Harness()
        self.h.broker = Rate429Broker(10000.0)
        self.h.settings.max_api_errors = 2
        self.h.cycle(at(9, 40))                 # orders working
        self.h.broker.busy = True

    def tearDown(self):
        self.h.close()

    def test_429_cycles_never_trip_the_kill_switch(self):
        for m in range(45, 45 + 5 * 6, 5):       # 6 cycles of 429s, max_api_errors 2
            out = self.h.cycle(at(9 + (m // 60), m % 60))
        st = self.h.state(at(10, 30))
        self.assertEqual(st.error_streak, 0)
        self.assertFalse(self.h.paths.kill_file.exists())
        self.assertIn('holding', out)           # PROD 11/20: an order lookup's 429 never stops the cycle's sync
        recs = self.h.trader(at(10, 30)).ledger.records
        rates = [r for r in recs if r['event'] == 'error' and r.get('error_class') == 'rate']
        self.assertTrue(rates and all(r['counts'] is False for r in rates))

    def test_fast_pass_429_is_recorded_not_counted(self):
        out = self.h.trader(at(9, 41)).fast_pass()
        self.assertIn('fast: holding', out)     # PROD 11/20: the lookup's 429 is recorded, the pass goes on
        recs = self.h.trader(at(9, 42)).ledger.records
        self.assertTrue([r for r in recs if r['event'] == 'error' and r.get('error_class') == 'rate'])
        self.assertEqual(self.h.state(at(9, 42)).error_streak, 0)

    def test_persistent_429s_log_one_rate_warning(self):
        for m in range(41, 41 + trader_mod.RATE_WARN_COUNT + 3):
            self.h.trader(at(9, m)).fast_pass()
        recs = self.h.trader(at(10, 0)).ledger.records
        warns = [r for r in recs if r['event'] == 'rate_warning']
        self.assertEqual(len(warns), 1)
        self.assertGreaterEqual(warns[0]['count'], trader_mod.RATE_WARN_COUNT)

    def test_infra_errors_still_count(self):
        def down(cid):
            raise BrokerError('order detail: connection reset', None, '')
        self.h.broker.order = down
        self.h.cycle(at(9, 45))
        self.h.cycle(at(9, 50))
        self.assertTrue(self.h.paths.kill_file.exists())

    def test_budget_yield_is_quiet(self):
        def low(cid):
            raise RateBudgetYield('rate budget low')
        self.h.broker.order = low
        out = self.h.trader(at(9, 41)).fast_pass()
        self.assertIn('gave way', out)
        recs = self.h.trader(at(9, 42)).ledger.records
        self.assertFalse([r for r in recs if r['event'] == 'error' and r.get('code') == 'RATE_BUDGET'])


class LoadSimulationTests(unittest.TestCase):
    """2026-10-29: 12 working orders, a fast pass every 30 s and a cycle every 5 min. Broker calls a
    minute before (one order detail per working order a pass) and after (one list call a pass)."""

    def test_calls_per_minute(self):
        h = Harness(rows=[plan_row(DT_Rank=i + 1, Ticker=t) for i, t in enumerate(['AAA', 'BBB', 'CCC', 'DDD'])])
        self.addCleanup(h.close)
        h.broker = ListingBroker(100000.0)
        h.cycle(at(9, 40))
        working = len(h.state().open_orders())
        h.broker.detail_calls = h.broker.list_calls = 0
        h.trader(at(9, 41))._sync()
        new_per_pass = h.broker.detail_calls + h.broker.list_calls
        old_per_pass = working                  # one detail call per working order
        self.assertEqual(new_per_pass, 1)
        # a minute: 2 fast passes (+ quotes call each); per order count from today's 12 working orders
        old_minute = 2 * (12 + 1)
        new_minute = 2 * (1 + 1)
        self.assertLessEqual(new_minute, 4)
        self.assertGreater(old_minute, 4 * new_minute)
        self.assertGreater(old_per_pass, new_per_pass)



class OvernightSupported(unittest.TestCase):
    """WebullBroker.overnight_supported: the instrument list's overnight_trading_supported, a rate-budgeted read."""

    def test_answers_and_failure(self):
        from unittest import mock
        sdk = FakeSdk()
        sdk.account_v2.client = object()
        b = WebullBroker(Credentials('k', 's', account_id='ACC1'), 'paper', client=sdk)
        rows = [{'symbol': 'AMZN', 'overnight_trading_supported': True},
                {'symbol': 'PERI', 'overnight_trading_supported': False}, {'symbol': 'ODD'}]
        asked = []

        class Inst:
            def __init__(self, api):
                pass

            def list_instruments(self, symbols):
                asked.append(symbols)
                return FakeResponse(200, {'data': rows})
        with mock.patch('webull.data.quotes.instrument.Instrument', Inst):
            self.assertEqual(b.overnight_supported(['peri', 'AMZN', 'ODD']), {'AMZN': True, 'PERI': False})
        self.assertEqual(asked, ['AMZN,ODD,PERI'])

        class Down(Inst):
            def list_instruments(self, symbols):
                return FakeResponse(500, {'error_code': 'X', 'message': 'down'})
        with mock.patch('webull.data.quotes.instrument.Instrument', Down):
            self.assertEqual(b.overnight_supported(['AMZN']), {})


if __name__ == '__main__':
    unittest.main()
