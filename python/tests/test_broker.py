# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The virtual broker's fill rules on one bar (the engine's test_broker, and the broker part of test_shorts)."""
import unittest

from osa.broker import OrderIntent, OrderType, Purpose, VirtualBroker
from osa.calendar import market as cal
from osa.core.types import Bar, Side, px
from tests import scen

R = scen.at(10, 0)   # a regular-session time: stops rest at the broker


def bar(t, o, h, l, c, v=100):
    return Bar(t, px(o), px(h), px(l), px(c), v)


def oi(side, t, price, q):
    o = OrderIntent(symbol="S", side=side, type=t, qty=q)
    if t == OrderType.Stop:
        o.stop = px(price)
    else:
        o.limit = px(price)
    return o


def intent(s, side, t, q, limit, stop, p):
    return OrderIntent(symbol=s, side=side, type=t, qty=q, limit=px(limit), stop=px(stop), purpose=p)


class Broker(unittest.TestCase):
    def test_market_fills_at_open(self):
        b = VirtualBroker()
        b.submit(oi(Side.Buy, OrderType.Market, 0, 10), R + 60)
        f = b.on_bar("S", bar(R + 60, 5, 6, 4, 5.5))
        self.assertEqual(len(f), 1)
        self.assertEqual(f[0].price, px(5))

    def test_not_before_it_was_placed(self):
        b = VirtualBroker()
        b.submit(oi(Side.Buy, OrderType.Market, 0, 10), R + 120)
        self.assertEqual(b.on_bar("S", bar(R + 60, 5, 6, 4, 5.5)), [])
        self.assertEqual(len(b.on_bar("S", bar(R + 120, 5, 6, 4, 5.5))), 1)

    def test_limits_and_gaps(self):
        b = VirtualBroker()
        b.submit(oi(Side.Buy, OrderType.Limit, 5.0, 10), R)
        self.assertEqual(b.on_bar("S", bar(R + 60, 4.8, 4.9, 4.7, 4.8))[0].price, px(4.8))
        s = VirtualBroker()
        s.submit(oi(Side.Sell, OrderType.Limit, 6.0, 10), R)
        self.assertEqual(s.on_bar("S", bar(R + 60, 5.5, 5.99, 5.4, 5.9)), [])
        self.assertEqual(s.on_bar("S", bar(R + 120, 6.2, 6.3, 6.1, 6.2))[0].price, px(6.2))
        st = VirtualBroker()
        st.submit(oi(Side.Sell, OrderType.Stop, 4.5, 10), R)
        self.assertEqual(st.on_bar("S", bar(R + 60, 4.3, 4.4, 4.2, 4.3))[0].price, px(4.3))

    def test_stop_before_target_in_the_same_bar(self):
        b = VirtualBroker()
        b.submit(oi(Side.Sell, OrderType.Limit, 6.0, 10), R)
        b.submit(oi(Side.Sell, OrderType.Stop, 4.5, 10), R)
        f = b.on_bar("S", bar(R + 60, 5, 6.5, 4.0, 5))
        self.assertEqual(len(f), 2)
        self.assertEqual(f[0].price, px(4.5))

    def test_cancel(self):
        b = VirtualBroker()
        i = b.submit(oi(Side.Buy, OrderType.Limit, 5.0, 10), R)
        self.assertTrue(b.cancel(i))
        self.assertFalse(b.cancel(i))
        self.assertEqual(b.on_bar("S", bar(R + 60, 4, 4, 4, 4)), [])

    def test_extended_session_stop_is_watched_next_bar_open(self):
        d = scen.day()
        post, reg = cal.from_et(d, 17 * 60), cal.from_et(d, 10 * 60)
        b = VirtualBroker()
        i = b.submit(oi(Side.Sell, OrderType.Stop, 9.50, 10), post - 600)
        self.assertEqual(b.on_bar("S", bar(post, 9.8, 9.8, 9.4, 9.45)), [])
        self.assertTrue(b.triggered(i))
        self.assertEqual(len(b.take_triggered()), 1)
        self.assertEqual(b.take_triggered(), [])
        f = b.on_bar("S", bar(post + 60, 9.6, 9.7, 9.55, 9.6))
        self.assertEqual(len(f), 1)
        self.assertEqual(f[0].price, px(9.6))
        r = VirtualBroker()
        r.submit(oi(Side.Sell, OrderType.Stop, 9.50, 10), reg - 600)
        g = r.on_bar("S", bar(reg, 9.8, 9.8, 9.4, 9.45))
        self.assertEqual(len(g), 1)
        self.assertEqual(g[0].price, px(9.5))
        c = VirtualBroker()
        c.submit(oi(Side.Cover, OrderType.Stop, 10.50, 10), post - 600)
        self.assertEqual(c.on_bar("S", bar(post, 10.2, 10.6, 10.2, 10.55)), [])
        e = VirtualBroker()
        e.submit(oi(Side.Buy, OrderType.Stop, 10.50, 10), post - 600)
        self.assertEqual(len(e.on_bar("S", bar(post, 10.2, 10.6, 10.2, 10.55))), 1)

    def test_broker_short_fill_rules(self):
        b = VirtualBroker()
        t0 = scen.at(10, 0)
        b.submit(intent("A", Side.Short, OrderType.Limit, 100, 10.00, 0, Purpose.Entry), t0)
        self.assertEqual(b.on_bar("A", bar(t0, 9.90, 9.99, 9.80, 9.95, 1000)), [])
        f = b.on_bar("A", bar(t0 + 60, 10.20, 10.30, 10.10, 10.20, 1000))
        self.assertEqual(len(f), 1)
        self.assertEqual(f[0].side, Side.Short)
        self.assertEqual(f[0].price, px(10.20))
        b.submit(intent("A", Side.Cover, OrderType.Stop, 100, 0, 10.50, Purpose.Stop), t0 + 120)
        f = b.on_bar("A", bar(t0 + 120, 10.70, 10.80, 10.60, 10.75, 1000))
        self.assertEqual(len(f), 1)
        self.assertEqual(f[0].price, px(10.70))
        b.submit(intent("B", Side.Cover, OrderType.Limit, 50, 9.00, 0, Purpose.Target), t0)
        f = b.on_bar("B", bar(t0, 9.20, 9.30, 8.90, 9.00, 1000))
        self.assertEqual(len(f), 1)
        self.assertEqual(f[0].price, px(9.00))

    def test_broker_cover_stop_before_cover_target(self):
        b = VirtualBroker()
        t0 = scen.at(10, 0)
        tg = b.submit(intent("A", Side.Cover, OrderType.Limit, 100, 9.00, 0, Purpose.Target), t0)
        sl = b.submit(intent("A", Side.Cover, OrderType.Stop, 100, 0, 10.50, Purpose.Stop), t0)
        f = b.on_bar("A", bar(t0, 10.00, 10.60, 8.90, 9.50, 1000))
        self.assertEqual([x.order_id for x in f], [sl, tg])

    def test_submit_copies_the_intent_and_restore_keeps_ids(self):
        b = VirtualBroker()
        o = oi(Side.Buy, OrderType.Limit, 5.0, 10)
        i = b.submit(o, R)
        o.qty = 99
        self.assertEqual(b.order(i).in_.qty, 10)
        from osa.broker import Order
        b.restore(Order(7, oi(Side.Sell, OrderType.Limit, 6.0, 10), R, True))
        self.assertEqual(b.submit(o, R), 8)
        self.assertEqual([x.id for x in b.open_orders("S")], [1, 7, 8])


if __name__ == "__main__":
    unittest.main()
