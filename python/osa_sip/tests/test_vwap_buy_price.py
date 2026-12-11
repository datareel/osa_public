# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
"We never buy above VWAP" (DEV twin of osa_prod 33d0904 / 964b6d3): the step 3 VWAP gate (Trader._vwap_ext_gate)
checks the buy price (the row's Buy_Start) against the session VWAP, not only the last closed bar
(pre_buy.fuel_shadow returns the VWAP itself), and the last screen of _place (Trader._vwap_place_screen) drops any
entry buy over the VWAP by more than vwap_ext_block_pct, whatever path made it; the owner's manual tickets (osm...)
and cores without the rule are untouched.
Offline: python3 -m unittest tests.test_vwap_buy_price (from python/osa_sip)
"""

import dataclasses
import sys
import unittest
from pathlib import Path
from unittest import mock

import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent.parent / 'osa_news'))

from osa_sip.broker import pre_buy  # noqa: E402
from osa_sip.broker.planner import OrderIntent  # noqa: E402
from osa_sip.broker.trader import Trader  # noqa: E402
from test_broker import DAY, Harness, at  # noqa: E402
from test_fuel_shadow import expected_vwap_pct, frame, minutes  # noqa: E402

# DOGZ 11/30: the last close 0.09 % under the VWAP 0.4325, the buy 0.445 2.9 % over it
DOGZ = {'vwap_ext_pct': -0.09, 'vwap': 0.4325}


def buy(ticker='DOGZ', limit=0.445, cid='osa261130DOGZb1', order_type='LIMIT'):
    return OrderIntent(ticker, 'b1', 'BUY', order_type, 100, cid, limit_price=limit if order_type == 'LIMIT' else None)


class Base(unittest.TestCase):
    def setUp(self):
        self.h = Harness()
        self.h.settings = dataclasses.replace(self.h.settings, vwap_ext_block_pct=1.0, vwap_ext_block_mode='block')

    def tearDown(self):
        self.h.close()

    def trader(self, **over):
        if over:
            self.h.settings = dataclasses.replace(self.h.settings, **over)
        return self.h.trader(at(10, 0))


class FuelShadowVwap(unittest.TestCase):
    def test_vwap_returned_and_none_when_failing_open(self):
        rows = [(t, 10, 10.2, 9.8, 10.0, 1000) for t in minutes('09:30', '09:44')]
        rows.append(('09:45', 10, 11, 10, 11, 5000))
        sh = pre_buy.fuel_shadow(frame(rows), pd.Timestamp(f"{DAY} 09:50"), None)
        self.assertIn('vwap', pre_buy.FUEL_KEYS)
        self.assertAlmostEqual(100 * (11 / sh['vwap'] - 1), expected_vwap_pct(rows), places=2)
        self.assertIsNone(pre_buy.fuel_shadow(None, pd.Timestamp(f"{DAY} 09:50"), None)['vwap'])


class GateBuyPrice(Base):
    def test_buy_over_vwap_refused_although_last_close_under(self):
        t = self.trader()
        with mock.patch.object(Trader, '_fuel_shadow', return_value=DOGZ):
            self.assertEqual(t._vwap_ext_gate('DOGZ'), ('', False))         # the last close alone passes
            why, half = t._vwap_ext_gate('DOGZ', 0.445)
        self.assertFalse(half)
        self.assertEqual(why, 'step3 vwap_ext buy 0.445 2.89% over the VWAP 0.4325 (> 1%)')

    def test_buy_within_limit_passes_and_half_mode_halves(self):
        t = self.trader()
        with mock.patch.object(Trader, '_fuel_shadow', return_value=DOGZ):
            self.assertEqual(t._vwap_ext_gate('DOGZ', 0.436), ('', False))   # 0.8 % over: inside 1 %
        t = self.trader(vwap_ext_block_mode='half')
        with mock.patch.object(Trader, '_fuel_shadow', return_value=DOGZ):
            self.assertEqual(t._vwap_ext_gate('DOGZ', 0.445), ('', True))

    def test_off_at_0_and_no_vwap_never_refuses(self):
        t = self.trader(vwap_ext_block_pct=0.0)
        with mock.patch.object(Trader, '_fuel_shadow', return_value=DOGZ):
            self.assertEqual(t._vwap_ext_gate('DOGZ', 0.445), ('', False))
        t = self.trader(vwap_ext_block_pct=1.0)
        with mock.patch.object(Trader, '_fuel_shadow', return_value=dict.fromkeys(pre_buy.FUEL_KEYS)):
            self.assertEqual(t._vwap_ext_gate('DOGZ', 0.445), ('', False))


class PlaceScreen(Base):
    def screen(self, intents, shadow=DOGZ, **over):
        t = self.trader(**over)
        with mock.patch.object(Trader, '_fuel_shadow', return_value=shadow):
            out = t._vwap_place_screen(intents)
        return t, out

    def refused(self, t):
        return [r for r in t.ledger.records if r['event'] == 'refused']

    def test_limit_buy_over_vwap_dropped_and_logged(self):
        stop = OrderIntent('DOGZ', 'x1s', 'SELL', 'STOP_LOSS', 100, 'osa261130DOGZx1s', stop_price=0.40,
                           purpose='exit')
        t, out = self.screen([buy(), buy(limit=0.43, cid='osa261130DOGZb2'), stop])
        self.assertEqual(out, [stop])           # every entry buy of the ticker goes, the exit stays
        (r,) = self.refused(t)
        self.assertEqual(r['ticker'], 'DOGZ')
        self.assertEqual(r['step'], 3)
        self.assertTrue(r['reason'].endswith('(at the order: never buy above VWAP)'))

    def test_pullback_limit_under_vwap_passes_while_last_close_over(self):
        t, out = self.screen([buy(limit=0.43)], shadow={'vwap_ext_pct': 5.0, 'vwap': 0.4325})
        self.assertEqual(len(out), 1)
        self.assertEqual(self.refused(t), [])

    def test_market_buy_uses_last_close_extension(self):
        mkt = buy(order_type='MARKET')
        _t, out = self.screen([mkt], shadow={'vwap_ext_pct': 5.0, 'vwap': 0.4325})
        self.assertEqual(out, [])
        _t, out = self.screen([mkt], shadow={'vwap_ext_pct': 0.5, 'vwap': 0.4325})
        self.assertEqual(out, [mkt])

    def test_manual_tickets_half_mode_and_off_unchanged(self):
        manual = buy(cid='osm261130DOGZ1b1v1')
        self.assertEqual(self.screen([manual])[1], [manual])
        self.assertEqual(self.screen([buy()], vwap_ext_block_mode='half')[1], [buy()])
        self.assertEqual(self.screen([buy()], vwap_ext_block_pct=0.0)[1], [buy()])

    def test_error_passes_the_buy(self):
        t = self.trader()
        with mock.patch.object(Trader, '_fuel_shadow', side_effect=RuntimeError('no bars')):
            self.assertEqual(t._vwap_place_screen([buy()]), [buy()])


if __name__ == '__main__':
    unittest.main()
