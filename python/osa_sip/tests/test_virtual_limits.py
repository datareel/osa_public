# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
11/04 close review section 6.6, the virtual broker: a sell limit never fills under its limit, a buy limit never over
it (NVTS 9.2561 against a 9.27 limit and BLNK 0.4604 against 0.4605 were watched-stop limit sells that paid the
marketable slippage through their limits). Stop and market orders keep their slippage; the session-end fallback of an
urgent exit (flatten / watched stop) still fills at the last close less the slippage (the documented exception).
python3 -m unittest tests.test_virtual_limits (from python/osa_sip)
"""
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

from osa_sip.broker.virtual import limit_clamp, limit_reached  # noqa: E402
import test_session_edge as TSE  # noqa: E402
from test_session_edge import frame, t  # noqa: E402
import test_virtual as TV  # noqa: E402
from test_virtual import at, order  # noqa: E402

SLIP = dict(slippage_pct=0.05, spread_pct=0.1)        # the model's default marketable cost (0.1 % in core)


class ClampTests(unittest.TestCase):
    def test_clamp_and_reach(self):
        sell, buy = order('s', side='SELL', limit=9.27), order('b', limit=9.27)
        self.assertEqual(limit_clamp(sell, 9.2561), 9.27)
        self.assertEqual(limit_clamp(sell, 9.30), 9.30)
        self.assertEqual(limit_clamp(buy, 9.30), 9.27)
        self.assertEqual(limit_clamp(buy, 9.20), 9.20)
        self.assertEqual(limit_clamp(order('st', side='SELL', kind='STOP_LOSS', stop=9.0), 8.9), 8.9)
        self.assertEqual(limit_clamp(order('mk', side='SELL', kind='MARKET'), 8.9), 8.9)
        self.assertTrue(limit_reached(sell, 9.27, 9.0))
        self.assertFalse(limit_reached(sell, 9.26, 9.0))
        self.assertTrue(limit_reached(buy, 9.5, 9.27))
        self.assertFalse(limit_reached(buy, 9.5, 9.28))
        self.assertTrue(limit_reached(order('mk', side='SELL', kind='MARKET'), 1, 1))


class LimitFillTests(unittest.TestCase):
    """The 5 minute fill model (test_virtual's harness, without its tests)."""
    setUp, tearDown = TV.VirtualBrokerTests.setUp, TV.VirtualBrokerTests.tearDown
    broker, set_bars = TV.VirtualBrokerTests.broker, TV.VirtualBrokerTests.set_bars

    def hold(self, b, shares=1000, cost=9.67):
        b.state['positions']['ABC'] = {'shares': shares, 'cost': shares * cost}

    def test_nvts_premarket_watched_stop_fills_at_its_limit(self):
        """NVTS 11/04 09:13: the watched-stop sell walked down to 9.27; the bar opened over it: filled AT 9.27."""
        self.clock.t = at('09:13')
        b = self.broker(**SLIP)
        b.update_prices({'ABC': 9.3})
        self.hold(b)
        b.place([order('osa261104ABCxsv2', side='SELL', qty=1000, limit=9.27, session='ALL')])
        self.set_bars('ABC', {'09:15': (9.29, 9.3, 9.2, 9.25), '09:20': (9.28, 9.3, 9.2, 9.25)})
        self.clock.t = at('09:26')
        d = b.order('osa261104ABCxsv2')
        self.assertEqual((d['status'], d['filled_price']), ('FILLED', 9.27))

    def test_premarket_watched_stop_waits_while_the_bars_open_under(self):
        self.clock.t = at('09:13')
        b = self.broker(**SLIP)
        b.update_prices({'ABC': 9.3})
        self.hold(b)
        b.place([order('osa261104ABCxsv2', side='SELL', qty=1000, limit=9.27, session='ALL')])
        self.set_bars('ABC', {'09:15': (9.2, 9.3, 9.1, 9.2), '09:20': (9.2, 9.3, 9.1, 9.2)})
        self.clock.t = at('09:26')
        self.assertEqual(b.order('osa261104ABCxsv2')['status'], 'SUBMITTED')

    def test_blnk_regular_watched_stop_never_under_its_limit(self):
        """BLNK 11/04 10:00: the watched-stop sell at 0.4605 filled at 0.4604 (the slippage): now at 0.4605."""
        self.clock.t = at('10:00')
        b = self.broker(**SLIP)
        b.update_prices({'ABC': 0.47})
        self.hold(b, 1000, 0.4789)
        b.place([order('osa261104ABCxsv2', side='SELL', qty=1000, limit=0.4605)])
        b.state['orders']['osa261104ABCxsv2']['limit_price'] = 0.4605     # order() rounds to cents
        self.set_bars('ABC', {'10:05': (0.4605, 0.47, 0.455, 0.46)})
        self.clock.t = at('10:11')
        d = b.order('osa261104ABCxsv2')
        self.assertEqual(d['status'], 'FILLED')
        self.assertGreaterEqual(d['filled_price'], 0.4605)

    def test_marketable_sell_over_its_limit_keeps_the_slippage_down_to_the_limit(self):
        self.clock.t = at('10:00')
        b = self.broker(**SLIP)
        b.update_prices({'ABC': 10.0})
        self.hold(b, 100, 9.0)
        b.place([order('osa261104ABCxsv2', side='SELL', limit=9.0)])
        self.set_bars('ABC', {'10:05': (10.0, 10.1, 9.9, 10.0)})
        self.clock.t = at('10:11')
        self.assertAlmostEqual(b.order('osa261104ABCxsv2')['filled_price'], round(10.0 * (1 - 0.001), 4), places=4)

    def test_urgent_cover_never_over_its_limit(self):
        self.clock.t = at('10:00')
        b = self.broker(**SLIP)
        b.update_prices({'ABC': 10.0})
        b.state['shorts']['ABC'] = {'shares': 100, 'proceeds': 1000.0, 'held': 1500.0, 'borrow_fees': 0.0,
                                    'opened': at('09:40').isoformat(), 'charged': at('09:40').date().isoformat()}
        b.place([order('osa261104ABCxsv2', side='BUY', limit=10.0)])
        self.set_bars('ABC', {'10:05': (10.0, 10.1, 9.9, 10.0)})
        self.clock.t = at('10:11')
        d = b.order('osa261104ABCxsv2')
        self.assertEqual((d['status'], d['filled_price']), ('FILLED', 10.0))

    def test_stop_and_market_keep_their_slippage(self):
        self.clock.t = at('10:00')
        b = self.broker(**SLIP)
        b.update_prices({'ABC': 10.0})
        self.hold(b, 200, 9.0)
        b.place([order('st', side='SELL', kind='STOP_LOSS', stop=9.5), order('mk', side='SELL', kind='MARKET')])
        self.set_bars('ABC', {'10:00': (10.0, 10.0, 10.0, 10.0), '10:05': (9.8, 9.9, 9.4, 9.5)})
        self.clock.t = at('10:11')
        self.assertLess(b.order('st')['filled_price'], 9.5)
        self.assertLess(b.order('mk')['filled_price'], 10.0)

    def test_buy_limit_entry_never_over(self):
        self.clock.t = at('10:00')
        b = self.broker(**SLIP)
        b.update_prices({'ABC': 10.0})
        b.place([order('b1', limit=9.9)])
        self.set_bars('ABC', {'10:05': (9.95, 10.0, 9.8, 9.85)})
        self.clock.t = at('10:11')
        d = b.order('b1')
        self.assertEqual(d['status'], 'FILLED')
        self.assertLessEqual(d['filled_price'], 9.9)


class EdgeLimitTests(unittest.TestCase):
    """The 1 minute session edge and the session-end fallback (test_session_edge's harness, without its tests)."""
    setUp, broker, lines = TSE.SessionEdgeTests.setUp, TSE.SessionEdgeTests.broker, TSE.SessionEdgeTests.lines
    hold = TSE.SessionEdgeTests.hold

    def test_edge_minute_fill_never_under_the_limit_with_slippage(self):
        b = self.broker(**SLIP)
        self.m1['ABC'] = frame('15:50', [9.45] * 10, 1)
        self.hold(b, 'ABC', 100, 10.5)
        b.update_prices({'ABC': 9.45})
        self.clock.t = t('15:56', 20)
        b.place([order('osa261104ABCxsv1', side='SELL', qty=100, limit=9.45, session='ALL', symbol='ABC')])
        self.clock.t = t('15:58', 1)
        d = b.order('osa261104ABCxsv1')
        self.assertEqual((d['status'], d['filled_price']), ('FILLED', 9.45))

    def test_session_end_fallback_is_the_exception(self):
        """A flatten limit still working at 20:00 fills at the last close less the slippage, under its limit (a
        position is never carried past its session): kept from 11/03."""
        b = self.broker(minute_bars=False, **SLIP)
        self.m5['ABC'] = frame('19:30', [5.0] * 6, 5)
        self.hold(b, 'ABC', 100, 4.0)
        b.update_prices({'ABC': 5.0})
        self.clock.t = t('19:55', 10)
        b.place([order('osa261104ABCflv1', side='SELL', qty=100, limit=5.0, session='ALL', symbol='ABC')])
        self.clock.t = t('20:00', 3)
        d = b.order('osa261104ABCflv1')
        self.assertEqual(d['status'], 'FILLED')
        self.assertLess(d['filled_price'], 5.0)
        self.assertTrue(self.lines('session_end_fill'))


if __name__ == '__main__':
    unittest.main()
