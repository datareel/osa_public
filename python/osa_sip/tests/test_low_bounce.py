# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Session low bounce (P6, broker/low_bounce.py; design rule 11/05: "Buy at the session lows and sell at the 4 or 5 dollar
bounce"). Offline: python3 -m unittest tests.test_low_bounce (python/osa_sip).
"""

import dataclasses
import datetime
import sys
import unittest
from pathlib import Path
from unittest import mock

import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

from osa_sip.broker import explosive as X, low_bounce as B  # noqa: E402
from osa_sip.broker.settings import TradeSettings  # noqa: E402
from osa_sip.broker.trader import Trader  # noqa: E402
from test_broker import DAY, Harness, at, plan_row, v1_settings  # noqa: E402

PREV = DAY - datetime.timedelta(days=1)


def bars(path, prev_close=200.0):
    """Yesterday flat at prev_close; today from 9:30 one 5m bar per (open, high, low, close)."""
    rows = []
    t = datetime.datetime.combine(PREV, datetime.time(9, 30))
    while t.time() < datetime.time(16, 0):
        rows.append((t, prev_close, prev_close + 0.1, prev_close - 0.1, prev_close, 100_000.0))
        t += datetime.timedelta(minutes=5)
    t = datetime.datetime.combine(DAY, datetime.time(9, 30))
    for o, h, l, c in path:
        rows.append((t, o, h, l, c, 200_000.0))
        t += datetime.timedelta(minutes=5)
    return pd.DataFrame(rows, columns=['t', 'Open', 'High', 'Low', 'Close', 'Volume']).set_index('t')


# down from 200: the flush at 9:45 (low 186, high 189), 9:50 holds 187 and closes 190 over 189: the trigger
FLUSH = [(199, 199.5, 195, 195.5), (195.5, 196, 191, 191.5), (191.5, 192, 188.5, 189), (189, 189, 186, 187.5),
         (187.5, 190.5, 187, 190)]


class Pure(unittest.TestCase):
    def test_trigger(self):
        day = B.session5(bars(FLUSH), at(9, 55))
        hit = B.trigger(day)
        self.assertEqual((hit['bar'], hit['flush_low'], hit['flush_high'], hit['session_low']), ('09:50', 186, 189, 186))
        self.assertIsNone(B.trigger(B.session5(bars(FLUSH), at(9, 50))))       # the trigger bar not closed yet
        self.assertIsNone(B.trigger(B.session5(bars(FLUSH + [(190, 191, 189.5, 190.5)]), at(10, 0))))  # only the first
        lower = FLUSH[:-1] + [(187.5, 190.5, 185.5, 190)]                      # a new low: a new flush, no trigger
        self.assertIsNone(B.trigger(B.session5(bars(lower), at(9, 55))))

    def test_levels_and_defaults(self):
        s = TradeSettings()
        self.assertEqual((s.low_bounce, s.low_bounce_target_usd, s.low_bounce_stop_usd, s.low_bounce_time_stop_min,
                          s.low_bounce_max_tries), ('shadow', 5.0, 3.0, 60.0, 2))
        self.assertEqual(s.live_rules().low_bounce, 'shadow')
        lv = B.levels(190.0, s)
        self.assertEqual((lv['Buy_Start'], lv['Stop_Exit'], lv['Sell_Target_1']), (190.09, 187.09, 195.09))
        v = dataclasses.replace(s, low_bounce_target='vwap')
        self.assertEqual(B.levels(190.0, v, 193.5)['Sell_Target_1'], 193.45)        # the VWAP minus 5 cents
        self.assertEqual(B.levels(190.0, v, 189.0)['Sell_Target_1'], 195.09)        # VWAP under the buy: dollars
        self.assertAlmostEqual(B.rth_vwap(B.session5(bars(FLUSH), at(9, 55))), 191.15, places=1)


class Trading(unittest.TestCase):
    def setUp(self):
        self.h = Harness([plan_row(Ticker='ALAB', Premium_Slot=1, Buy_Start=185.0, Add_Price=184.0, Stop_Exit=180.0,
                                   Sell_Target_1=192.0, Sell_Target_2=195.0, Reference_Price=190.0, Close=190.0,
                                   Intraday_Last=190.0, ATR_14=8.0)])
        self.h.settings = v1_settings(max_position_dollars=5000.0, max_risk_per_trade=300.0, max_total_exposure=20000.0,
                                      explosive_runner='off', big_gainer_exit='off', low_bounce='on')
        self.h.broker.cash = 50000.0

    def tearDown(self):
        self.h.close()

    def cycle(self, when, path=FLUSH, **over):
        if over:
            self.h.settings = dataclasses.replace(self.h.settings, **over)
        b = bars(path)
        t = self.h.trader(when, bars_loader=lambda s, b=b: b)
        with mock.patch.object(Trader, '_pre_buy', return_value='step2 score 30 < 50: align -10'), \
                mock.patch.object(Trader, '_explosive_daily', return_value=(None, None)):
            t.cycle()
        return self.h.trader(at(16, 0)).ledger.records

    def test_on_buys_sized_by_risk(self):
        recs = self.cycle(at(9, 55))
        lb = [r for r in recs if r['event'] == 'low_bounce']
        self.assertEqual(len(lb), 1)
        self.assertEqual((lb[0]['session_low'], lb[0]['stop'], lb[0]['target']), (186, 187.09, 195.09))
        buys = [r['intent'] for r in recs if r['event'] == 'placed' and r['intent']['purpose'] == 'entry']
        self.assertEqual(len(buys), 1, [r for r in recs if r['event'] == 'refused'])
        self.assertEqual(buys[0]['limit_price'], 190.09)
        self.assertEqual(buys[0]['quantity'], 26)          # min(300 / 3 = 100, 5000 / 190.09 = 26)
        el = [r for r in recs if r['event'] == 'entry_levels'][0]
        self.assertEqual(el.get('model'), B.LOW_BOUNCE)
        self.assertEqual(el['levels']['Sell_Target_1'], 195.09)

    def test_shadow_and_off(self):
        recs = self.cycle(at(9, 55), low_bounce='shadow')
        self.assertEqual(len([r for r in recs if r['event'] == 'low_bounce']), 1)
        self.assertFalse([r for r in recs if r['event'] == 'placed'])

    def test_rules_gates_apply(self):
        """A low bounce buy is entry type low_bounce: entry_types_off and regular_entry_not_before refuse it."""
        recs = self.cycle(at(9, 55), entry_types_off='low_bounce')
        self.assertFalse([r for r in recs if r['event'] == 'placed'])
        self.assertTrue([r for r in recs if r['event'] == 'refused' and 'entry_types_off' in r['reason']])

    def test_regular_entry_not_before_applies(self):
        el = self.cycle(at(9, 55), regular_entry_not_before='10:00')
        self.assertFalse([r for r in el if r['event'] == 'placed'])
        self.assertTrue([r for r in el if r['event'] == 'refused' and 'regular_entry_not_before' in r['reason']])

    def test_entry_type_name(self):
        from osa_sip.broker.trader import ENTRY_TYPES, entry_type
        self.assertEqual(entry_type({'Model': B.LOW_BOUNCE}), 'low_bounce')
        self.assertIn('low_bounce', ENTRY_TYPES)

    def test_off(self):
        recs = self.cycle(at(9, 55), low_bounce='off')
        self.assertFalse([r for r in recs if r['event'] == 'low_bounce'])

    def test_not_premium_not_down_and_late(self):
        self.h.write([plan_row(Ticker='ALAB', Buy_Start=185.0, Stop_Exit=180.0, Sell_Target_1=192.0,
                               Reference_Price=190.0, Close=190.0, Intraday_Last=190.0)])
        with mock.patch.object(X, 'premium_names', return_value=set()):
            self.assertFalse([r for r in self.cycle(at(9, 55)) if r['event'] == 'low_bounce'])
        self.h.write([plan_row(Ticker='ALAB', Premium_Slot=1, Buy_Start=185.0, Stop_Exit=180.0, Sell_Target_1=192.0,
                               Reference_Price=190.0, Close=190.0, Intraday_Last=190.0)])
        up = [(o + 20, h + 20, l + 20, c + 20) for o, h, l, c in FLUSH]       # up on the day: no bounce trade
        self.assertFalse([r for r in self.cycle(at(9, 55), up) if r['event'] == 'low_bounce'])
        late = self.cycle(datetime.datetime.combine(DAY, datetime.time(15, 30)))
        self.assertFalse([r for r in late if r['event'] == 'low_bounce'])

    def test_time_stop(self):
        self.cycle(at(9, 55))
        t = self.h.trader(at(9, 56))
        for o in t.ledger.state().open_orders(purpose='entry'):
            t.ledger.append('status', client_order_id=o['client_order_id'], ticker=o['ticker'], status='FILLED',
                            filled_qty=o['quantity'], filled_price=o['limit_price'])
        self.assertIsNone(self.h.trader(at(10, 30))._runner_hod_time_up('ALAB'))
        self.assertGreaterEqual(self.h.trader(at(10, 57))._runner_hod_time_up('ALAB'), 60)


if __name__ == '__main__':
    unittest.main()
