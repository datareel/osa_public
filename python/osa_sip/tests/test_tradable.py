# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The broker's per-symbol trade permission before an entry (osa_sip/broker/tradable.py, Trader._tradable_refusal):
python3 -m unittest tests.test_tradable (from python/osa_sip). Offline: the dry-run broker with a tradability answer.
"""

from __future__ import annotations

import os
import datetime
import sys
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

from osa_sip.broker import planner  # noqa: E402
from osa_sip.broker import tradable as tm  # noqa: E402
from osa_sip.broker.apis.webull import parse_tradability  # noqa: E402
from osa_sip.broker.base import PreviewBroker  # noqa: E402
from osa_sip.broker.webull_client import BrokerError, DryRunBroker  # noqa: E402
from test_broker import DAY, Harness, at, plan_row  # noqa: E402
from test_personal_quota import QuotaBase, row  # noqa: E402
os.environ['OSA_QUOTA_CORE'] = 'personal'   # the quota's core for these tests (never the live data root's flags/quota_core)


class StatusBroker(DryRunBroker):
    """The dry-run broker with Webull's instrument trading status (None: the lookup fails)."""

    def __init__(self, cash, statuses):
        super().__init__(cash)
        self.statuses, self.asked = statuses, []

    def tradability(self, symbols):
        self.asked.append(sorted(symbols))
        if self.statuses is None:
            raise BrokerError('instruments: HTTP 500 SYSTEM_ERROR', 500, 'SYSTEM_ERROR')
        return {s: self.statuses[s] for s in symbols if s in self.statuses}


def bought(h) -> set:
    return {r['intent']['ticker'] for r in h.trader(at(9, 59)).ledger.records
            if r['event'] == 'placed' and r['intent']['side'] == 'BUY'}


class TradabilityTests(unittest.TestCase):
    def setUp(self):
        self.h = Harness(rows=[plan_row(), plan_row(DT_Rank=2, Ticker='GOOD')])
        self.addCleanup(self.h.close)

    def events(self, name):
        return [r for r in self.h.trader(at(9, 59)).ledger.records if r['event'] == name]

    def test_close_only_refused_before_the_order(self):
        self.h.broker = StatusBroker(10000.0, {'RUN': 'CO', 'GOOD': 'OC'})
        out = self.h.cycle(at(9, 40))
        self.assertIn('entered GOOD', out)
        self.assertEqual(bought(self.h), {'GOOD'})               # RUN never sent to the broker
        rows = self.events('restricted')
        self.assertEqual([(r['ticker'], r['status'], r['source']) for r in rows], [('RUN', 'CO', 'instrument')])
        self.assertEqual(self.h.broker.asked, [['GOOD', 'RUN']])  # one batched lookup for the plan
        self.assertTrue(tm.cache_file(self.h.paths.mode_dir('dry_run'), DAY).exists())
        self.h.cycle(at(9, 45))
        self.assertEqual(self.h.broker.asked, [['GOOD', 'RUN']])  # cached for the day: no second lookup
        self.assertEqual(len(self.events('restricted')), 1)      # one ledger line a day
        self.assertEqual(self.h.state().error_streak, 0)         # never a kill switch error

    def test_not_tradable_refused(self):
        self.h.broker = StatusBroker(10000.0, {'RUN': 'NT', 'GOOD': 'OC'})
        self.h.cycle(at(9, 40))
        self.assertEqual(bought(self.h), {'GOOD'})

    def test_unknown_allowed_in_paper_with_a_warning(self):
        self.h.broker = StatusBroker(10000.0, None)
        out = self.h.cycle(at(9, 40))
        self.assertIn('RUN', out)
        self.assertEqual(bought(self.h), {'RUN', 'GOOD'})
        rows = self.events('tradable_unknown')
        self.assertEqual(sorted(r['ticker'] for r in rows), ['GOOD', 'RUN'])
        self.assertFalse(any(r['refused'] for r in rows))
        self.assertIn('SYSTEM_ERROR', rows[0]['reason'])
        self.assertEqual(len(self.h.broker.asked), 1)            # a failed batch is not retried within the cycle

    def test_unknown_refused_in_live(self):
        self.h.broker = StatusBroker(10000.0, None)
        with mock.patch.object(tm, 'strict', lambda mode: True):
            out = self.h.cycle(at(9, 40))
            self.assertNotIn('entered', out)
            self.assertEqual(bought(self.h), set())
            self.assertTrue(all(r['refused'] for r in self.events('tradable_unknown')))
            self.h.broker.statuses = {'RUN': 'OC', 'GOOD': 'OC'}  # asked again after the 10 min backoff, then buys
            self.h.cycle(at(9, 45))
            self.assertEqual(len(self.h.broker.asked), 1)
            self.h.cycle(at(9, 50))
        self.assertEqual(len(self.h.broker.asked), 2)
        self.assertTrue(bought(self.h))

    def test_unlisted_status_code_is_unknown(self):
        self.h.broker = StatusBroker(10000.0, {'RUN': 'XX', 'GOOD': 'OC'})
        with mock.patch.object(tm, 'strict', lambda mode: True):
            self.h.cycle(at(9, 40))
        self.assertEqual(bought(self.h), {'GOOD'})
        self.assertEqual([r['status'] for r in self.events('tradable_unknown')], ['XX'])

    def test_place_screen_drops_entry_buys_keeps_exits(self):
        self.h.broker = StatusBroker(10000.0, {'RUN': 'CO'})
        t = self.h.trader(at(9, 40))
        buy = planner.OrderIntent('RUN', 'nb1', 'BUY', 'LIMIT', 5, planner.client_order_id(DAY, 'RUN', 'nb1'),
                                  limit_price=10.0)
        sell = planner.OrderIntent('RUN', 'xs', 'SELL', 'LIMIT', 5, planner.client_order_id(DAY, 'RUN', 'xs'),
                                   limit_price=10.0, purpose='exit')
        self.assertEqual(t._tradable_screen([buy, sell]), [sell])

    def test_brokers_without_the_lookup_are_not_checked(self):
        t = self.h.trader(at(9, 40))                              # the plain dry-run broker
        self.assertEqual(t._tradable_refusal('RUN'), '')
        self.assertEqual(self.events('tradable_unknown'), [])

    def test_no_fetch_pass_uses_the_cache_only(self):
        broker = StatusBroker(10000.0, {'RUN': 'CO'})
        tr = tm.Tradability(broker, 'paper', self.h.paths.mode_dir('paper'), DAY)
        tr.fetch = False
        self.assertEqual(tr.status('RUN'), ('unknown', None))
        self.assertEqual(broker.asked, [])
        tr.new_cycle()
        self.assertEqual(tr.status('RUN'), ('blocked', 'CO'))
        self.assertEqual(broker.asked, [['RUN']])

    def test_fast_pass_never_looks_up(self):
        self.h.broker = StatusBroker(10000.0, {'RUN': 'OC', 'GOOD': 'OC'})
        self.h.cycle(at(9, 40))
        asked = list(self.h.broker.asked)
        t = self.h.trader(at(9, 41))
        t.fast_pass()
        self.assertFalse(t._tradability().fetch)
        self.assertEqual(self.h.broker.asked, asked)

    def test_strict_modes(self):
        self.assertTrue(tm.strict('live'))
        self.assertTrue(tm.strict('live_preview'))
        for mode in ('paper', 'dry_run', 'virtual'):
            self.assertFalse(tm.strict(mode))

    def test_parse_and_preview_delegation(self):
        data = {'data': [{'symbol': 'tnxp', 'status': 'CO'}, {'symbol': 'AAPL', 'status': 'OC'}, {'symbol': 'X'}]}
        self.assertEqual(parse_tradability(data), {'TNXP': 'CO', 'AAPL': 'OC'})
        live = mock.Mock()
        live.tradability.return_value = {'TNXP': 'CO'}
        self.assertEqual(PreviewBroker(live).tradability(['TNXP']), {'TNXP': 'CO'})


class BackoffTests(unittest.TestCase):
    """A ticker with no answer (a failed batch, or left out of the answer) backs off RETRY_MIN, MAX_TRIES a day."""

    def setUp(self):
        self.h = Harness()
        self.addCleanup(self.h.close)
        self.mode_dir = self.h.paths.mode_dir('paper')

    def view(self, broker, when):
        return tm.Tradability(broker, 'paper', self.mode_dir, DAY, clock=lambda: when)

    def test_failed_batch_backs_off_and_stops_after_max_tries(self):
        broker = StatusBroker(10000.0, None)
        for n in range(12):                                     # every 5 min for an hour, a new run each time
            tr = self.view(broker, at(9, 30) + datetime.timedelta(minutes=5 * n))
            self.assertEqual(tr.status('RUN')[0], 'unknown')
        self.assertEqual(len(broker.asked), 6)                 # 9:30, 9:40, ... 10:20: then unknown for the day
        tr = self.view(broker, at(15, 0))
        tr.status('RUN')
        self.assertEqual(len(broker.asked), tm.Tradability.MAX_TRIES)
        self.assertEqual(tm.load(self.mode_dir, DAY)[1]['RUN'][0], 6)

    def test_left_out_ticker_backs_off_answered_one_cached(self):
        broker = StatusBroker(10000.0, {'RUN': 'OC'})
        tr = self.view(broker, at(9, 40))
        tr.prefetch(['RUN', 'GONE'])
        self.assertEqual(broker.asked, [['GONE', 'RUN']])
        self.view(broker, at(9, 45)).prefetch(['RUN', 'GONE'])     # RUN known, GONE backed off: no call
        self.assertEqual(len(broker.asked), 1)
        broker.statuses['GONE'] = 'CO'
        tr = self.view(broker, at(9, 50))
        tr.prefetch(['RUN', 'GONE'])
        self.assertEqual(broker.asked[-1], ['GONE'])
        self.assertEqual(tr.status('GONE'), ('blocked', 'CO'))
        self.assertNotIn('GONE', tm.load(self.mode_dir, DAY)[1])  # answered: its tries are cleared

    def test_one_run_asks_a_ticker_once(self):
        broker = StatusBroker(10000.0, None)
        tr = self.view(broker, at(9, 40))
        tr.status('RUN')
        tr.new_cycle()
        tr.status('RUN')                                       # the same minute: still backed off
        self.assertEqual(len(broker.asked), 1)


class BadCacheTests(unittest.TestCase):
    """A day cache that is valid JSON of the wrong shape is an empty cache; a view that cannot be built never stops
    an exit, a stop-out or the day-end flatten."""

    def setUp(self):
        self.h = Harness()
        self.addCleanup(self.h.close)

    def write_cache(self, mode, text):
        path = tm.cache_file(self.h.paths.mode_dir(mode), DAY)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')

    def test_wrong_shapes_are_an_empty_cache(self):
        for text in ('[]', '"x"', '{"status": ["a"]}', '{"status": {"RUN": 5}, "tries": [1]}', '{"tries": {"RUN": 7}}',
                     'not json'):
            with self.subTest(text=text):
                self.write_cache('paper', text)
                self.assertEqual(tm.load(self.h.paths.mode_dir('paper'), DAY), ({}, {}))
                broker = StatusBroker(10000.0, {'RUN': 'CO'})
                tr = tm.Tradability(broker, 'paper', self.h.paths.mode_dir('paper'), DAY, clock=lambda: at(9, 40))
                self.assertEqual(tr.status('RUN'), ('blocked', 'CO'))      # asked again, cache rewritten
                self.assertEqual(tm.load(self.h.paths.mode_dir('paper'), DAY)[0], {'RUN': 'CO'})

    def test_wrong_shape_cache_cycle_runs(self):
        for text in ('[]', '"x"', '{"status": ["a"]}'):
            with self.subTest(text=text):
                h = Harness(rows=[plan_row(), plan_row(DT_Rank=2, Ticker='GOOD')])
                self.addCleanup(h.close)
                h.broker = StatusBroker(10000.0, {'RUN': 'CO', 'GOOD': 'OC'})
                path = tm.cache_file(h.paths.mode_dir('dry_run'), DAY)
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text, encoding='utf-8')
                self.assertIn('entered GOOD', h.cycle(at(9, 40)))
                self.assertTrue(h.trader(at(9, 41)).fast_pass().startswith('fast:'))

    def held_run(self):
        """RUN bought at 9:40 and filled at 9:45 (the dry-run broker, no tradability lookup)."""
        h = self.h
        h.cycle(at(9, 40))
        h.cycle(at(9, 45), Intraday_Last=9.7)
        self.assertIn('RUN', h.state().held())

    def test_view_that_raises_still_lets_exits_and_the_flatten_out(self):
        self.held_run()
        self.h.broker = self.h_broker_with_lookup()
        boom = mock.Mock(side_effect=RuntimeError('cache exploded'))
        with mock.patch.object(tm, 'Tradability', boom):
            t = self.h.trader(at(10, 0))
            self.assertIsInstance(t._tradability(), tm.Unavailable)
            sell = planner.OrderIntent('RUN', 'xs', 'SELL', 'LIMIT', 1, planner.client_order_id(DAY, 'RUN', 'xs9'),
                                       limit_price=9.7, purpose='exit')
            self.assertEqual(t._tradable_screen([sell]), [sell])
            buy = planner.OrderIntent('RUN', 'b9', 'BUY', 'LIMIT', 1, planner.client_order_id(DAY, 'RUN', 'b9'),
                                      limit_price=9.7)
            self.assertEqual(t._tradable_screen([buy, sell]), [buy, sell])        # paper: unknown is allowed
            with mock.patch.object(tm, 'strict', lambda mode: True):
                self.assertEqual(t._tradable_screen([buy, sell]), [sell])         # live: the buy is refused
            self.assertIn('RUN', self.h.trader(at(15, 55)).flatten())
            self.h.trader(at(15, 56)).flatten()
            self.h.cycle(at(15, 57))
        self.assertEqual(self.h.state().held(), {})
        self.assertTrue(boom.called)

    def test_screen_that_raises_passes_exits(self):
        self.h.broker = self.h_broker_with_lookup()
        t = self.h.trader(at(10, 0))
        sell = planner.OrderIntent('RUN', 'xs', 'SELL', 'LIMIT', 1, planner.client_order_id(DAY, 'RUN', 'xs9'),
                                   limit_price=9.7, purpose='exit')
        buy = planner.OrderIntent('RUN', 'b9', 'BUY', 'LIMIT', 1, planner.client_order_id(DAY, 'RUN', 'b9'),
                                  limit_price=9.7)
        with mock.patch.object(type(t), '_tradable_refusal', side_effect=RuntimeError('boom')):
            self.assertEqual(t._tradable_screen([sell]), [sell])
            self.assertEqual(t._tradable_screen([buy, sell]), [buy, sell])
            with mock.patch.object(tm, 'strict', lambda mode: True):
                self.assertEqual(t._tradable_screen([buy, sell]), [sell])

    def h_broker_with_lookup(self):
        """The harness's dry-run broker (its orders and fills kept) with a tradability lookup added."""
        broker = self.h.broker
        broker.tradability = lambda symbols: {s: 'OC' for s in symbols}
        return broker


class QuotaBatchTests(QuotaBase):
    """The personal quota's candidates (the list, then the SIP gainers) are looked up in one batch a quota pass."""

    def test_quota_candidates_batched(self):
        self.broker = StatusBroker(100000.0, {})
        self.broker.statuses = {'ONE': 'CO', **{f"G{i:02d}": 'OC' for i in range(30)}}
        self.write([row('ONE', score=10)])
        self.gainers = [{'Ticker': f"G{i:02d}", 'Price': None} for i in range(30)]
        t = self.cycle('10:00')
        self.assertTrue(all(len(a) > 1 or a == ['ONE'] for a in self.broker.asked), self.broker.asked)
        self.assertLessEqual(len(self.broker.asked), 2)        # the cycle's plan batch, the quota pass's batch
        self.assertEqual(sorted(sum(self.broker.asked, [])), sorted(self.broker.statuses))
        skips = {r['ticker']: r['reason'] for r in t.ledger.records if r['event'] == 'quota_skip'}
        self.assertIn('restricted', skips['ONE'])
        self.assertEqual(skips['G00'], 'no quote')
        self.assertFalse([r for r in t.ledger.records if r['event'] == 'placed'])


if __name__ == '__main__':
    unittest.main()
