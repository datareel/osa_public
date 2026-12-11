# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Offline tests of exits when the price is already through the stop (ACCO 2026-10-30 09:40: Webull refused
the re-placed OCO pair, OPENAPI_STOP_PRICE_MUST_BE_LESS_THAN_MARKET_PRICE, stop 5.24 with the market at 5.20).
python3 -m unittest tests.test_stop_through (from python/osa_sip). No network.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

from osa_sip.broker import risk  # noqa: E402
from osa_sip.broker.base import BrokerError, DryRunBroker, _f  # noqa: E402
from test_broker import Harness, at, v1_settings  # noqa: E402

CODE = 'OPENAPI_STOP_PRICE_MUST_BE_LESS_THAN_MARKET_PRICE'


def through(price) -> BrokerError:
    return BrokerError(f"place: ServerException: HTTP Status: 417, Code: {CODE}, Msg: Stop price must be less than "
                       f"market price for a sell order({price})", 417, CODE)


class WebullStops(DryRunBroker):
    """Refuses a sell stop at or above the market, as Webull does (the whole OCO pair is refused)."""

    def __init__(self, *a, market=None, **kw):
        super().__init__(*a, **kw)
        self.market = market or {}          # the broker's own price when it differs from the trader's read
        self.refused = []

    def _price(self, symbol):
        return self.market.get(symbol) or self.prices.get(symbol)

    def place(self, orders, combo_id=None):
        for o in orders:
            last = self._price(o['symbol'])
            if o['order_type'] == 'STOP_LOSS' and o['side'] == 'SELL' and last and _f(o.get('stop_price')) >= last:
                self.refused.append([x['client_order_id'] for x in orders])
                raise through(last)
        return super().place(orders, combo_id)

    def replace(self, client_order_id, quantity=None, limit_price=None, stop_price=None):
        o = self.orders[client_order_id]
        last = self._price(o['symbol'])
        if stop_price is not None and o['side'] == 'SELL' and last and stop_price >= last:
            self.refused.append([client_order_id])
            raise through(last)
        return super().replace(client_order_id, quantity, limit_price, stop_price)


def events(h, name):
    return [r for r in h.trader(at(15, 59)).ledger.records if r['event'] == name]


class StopThroughTests(unittest.TestCase):
    def harness(self, broker):
        h = Harness()
        self.addCleanup(h.close)
        h.broker = broker
        return h

    def test_fill_below_the_stop_sells_at_once_without_a_refused_stop(self):
        """The buy fills and the price is already under the stop: no OCO pair, a marketable sell."""
        h = self.harness(WebullStops(100000.0))
        h.cycle(at(9, 40))
        h.cycle(at(9, 50), Intraday_Last=9.1)                   # buy limit 9.8 fills; stop 9.2 is above 9.1
        self.assertEqual(h.broker.refused, [])
        self.assertEqual(events(h, 'reject'), [])
        st = h.state()
        legs = [o for o in st.orders.values() if o['purpose'] == 'exit']
        self.assertEqual([(o['leg'], o['order_type']) for o in legs], [('xs', 'LIMIT')])
        self.assertLess(legs[0]['limit_price'], 9.1)            # marketable: under the last price
        (stop,) = events(h, 'ext_stop')
        self.assertEqual((stop['stop'], stop['last']), (9.2, 9.1))
        h.cycle(at(9, 55), Intraday_Last=9.1)
        self.assertEqual(h.state().held(), {})

    def test_a_stop_just_above_the_read_is_still_placed(self):
        h = self.harness(WebullStops(100000.0))
        h.cycle(at(9, 40))
        h.cycle(at(9, 50), Intraday_Last=9.3)                   # above the 9.2 stop: normal OCO pairs
        legs = sorted(o['leg'] for o in h.state().open_orders('RUN', 'exit'))
        self.assertEqual(legs, ['x1s', 'x1t', 'x2s', 'x2t'])
        self.assertEqual(h.broker.refused, [])

    def test_refusal_between_read_and_order_falls_back_and_never_counts(self):
        """The trader read 9.3, the broker's market is 9.15 (the price moved): refused, sold at once, and
        the refusal counts toward neither the ticker lockout nor the reject storm."""
        h = self.harness(WebullStops(100000.0, market={'RUN': 9.15}))
        h.settings.ticker_reject_lockout = 1
        h.settings.reject_storm_tickers = 1
        h.cycle(at(9, 40))
        h.broker.market = {}
        h.cycle(at(9, 45), Intraday_Last=9.75)                  # filled, exits placed normally
        h.broker.prices['RUN'] = 9.75
        for o in list(h.state().open_orders('RUN', 'exit')):    # exits cancelled (e.g. a resize) ...
            h.broker.cancel(o['client_order_id'])
        h.trader(at(9, 46))._sync()
        h.broker.market = {'RUN': 9.15}
        h.cycle(at(9, 50), Intraday_Last=9.3)                   # ... re-placed with the market through the stop
        self.assertTrue(h.broker.refused)
        (rej,) = events(h, 'reject')
        self.assertEqual((rej['stop_through'], rej['counts']), (True, False))
        self.assertEqual(h.state().rejects, [])
        self.assertEqual(events(h, 'lockout'), [])
        self.assertFalse(h.paths.kill_file.exists() or h.paths.mode_kill_file('dry_run').exists())
        self.assertEqual(len(events(h, 'exit_fallback')), 1)
        self.assertEqual([o['leg'] for o in h.state().open_orders('RUN', 'exit')], ['xs'])

    def test_stop_to_cost_at_or_above_the_market_keeps_the_stop(self):
        """Split exits, Target 1 fills, then the price falls under the cost before the stop moves up. The stop to cost
        would land over the market: the raise is skipped (stop_raise_skipped), the plan stop stays, nothing is sold
        (was: sold the rest at once; stop-mechanics bug 1, a raise never lands at or over the market)."""
        h = self.harness(WebullStops(100000.0))
        h.cycle(at(9, 40))
        h.cycle(at(9, 50), Intraday_Last=9.75)                  # fill at 9.75 (cost 9.8), split pairs
        h.broker.update_prices({'RUN': 10.5}, at(10, 30))      # Target 1 fills between cycles ...
        h.trader(at(10, 30))._sync()
        self.assertEqual(h.state().held()['RUN'].shares, 25)
        h.cycle(at(10, 35), Intraday_Last=9.6)                  # ... and the price is under the cost: kept
        self.assertEqual(h.broker.refused, [])
        self.assertEqual(events(h, 'reject'), [])
        self.assertEqual(sorted(o['leg'] for o in h.state().open_orders('RUN', 'exit')), ['x2s', 'x2t'])
        self.assertEqual([r['source'] for r in events(h, 'stop_raise_skipped')], ['target 1: to cost'])
        h.cycle(at(10, 40), Intraday_Last=10.2)                 # back over the cost: the stop goes to cost
        stops = [o['stop_price'] for o in h.state().open_orders('RUN', 'exit') if o['order_type'] == 'STOP_LOSS']
        self.assertEqual(stops, [9.8])

    def test_stop_to_cost_above_the_market_still_moves(self):
        h = self.harness(WebullStops(100000.0))
        h.cycle(at(9, 40))
        h.cycle(at(9, 50), Intraday_Last=9.75)
        h.cycle(at(10, 30), Intraday_Last=10.5)
        h.cycle(at(10, 35), Intraday_Last=10.5)
        stops = [o['stop_price'] for o in h.state().open_orders('RUN', 'exit') if o['order_type'] == 'STOP_LOSS']
        self.assertEqual(stops, [9.8])

    def test_other_refusals_still_count(self):
        h = self.harness(DryRunBroker(100000.0))
        tr = h.trader(at(9, 40))
        e = BrokerError('place: Code: OPENAPI_ORDER_RISK_RULE_PRICE_AGGRESSIVE', 417, 'OPENAPI_ORDER_RISK_RULE_PRICE_AGGRESSIVE')
        e.order = {'side': 'SELL', 'order_type': 'LIMIT', 'purpose': 'exit', 'leg': 'x1t', 'action': 'place'}
        tr._rejected('RUN', e)
        self.assertEqual(len(h.state().rejects), 1)


if __name__ == '__main__':
    unittest.main()
