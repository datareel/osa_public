# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The AI traders on their own (11/30/2026; DEV twin of osa_prod ce2d277, d2c6b80): an ai_trader core's own trade plan
row (Model 'ai_trader', cores/agent.py own_trade_rows) skips every SIP gate, level rewrite and size factor, and is
bought in full at the agent's price (no SIP entry mode). The owner's own manual controls still apply.
Offline: python3 -m unittest tests.test_ai_own_rules (python/osa_sip).
"""

import sys
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

from osa_sip.broker import explosive as X  # noqa: E402
from osa_sip.broker.trader import Trader  # noqa: E402
from test_broker import Harness, at, plan_row, v1_settings  # noqa: E402

BIG = dict(Ticker='BIG', Buy_Start=25.0, Add_Price=25.0, Stop_Exit=24.0, Sell_Target_1=27.0, Sell_Target_2=27.0,
           Reference_Price=25.0, Close=25.0, Intraday_Last=25.1)


class AiOwnRules(unittest.TestCase):
    def cycle(self, **row):
        h = Harness(rows=[plan_row(**{**BIG, **row})], settings=v1_settings(price_tier_max=10.0))
        self.addCleanup(h.close)
        with mock.patch.object(Trader, '_fast_etf', return_value=False), \
                mock.patch.object(X, 'premium_names', return_value=set()):
            t = h.trader(at(10, 0))
            t.cycle()
        return h, t

    @staticmethod
    def events(t, name):
        return [r for r in t.ledger.records if r['event'] == name]

    def test_sip_gate_refuses_a_list_row(self):
        _, t = self.cycle()
        self.assertEqual([r['reason'] for r in self.events(t, 'refused')], ['price tier: over $10, not premium (25.00)'])
        self.assertEqual(self.events(t, 'placed'), [])

    def test_ai_row_skips_the_sip_gates(self):
        _, t = self.cycle(Model='ai_trader')
        self.assertEqual(self.events(t, 'refused'), [])
        placed = self.events(t, 'placed')
        self.assertEqual([(p['intent']['ticker'], p['intent']['purpose']) for p in placed], [('BIG', 'entry')])

    def test_ai_row_full_at_its_price_not_bottom(self):
        # a strong downtrend: the list's row waits for a bottom; the agent's row buys in full at its price
        _, t = self.cycle(Intraday_Trend='Bearish')
        self.assertEqual(self.events(t, 'placed'), [])
        _, t = self.cycle(Model='ai_trader', Intraday_Trend='Bearish')
        placed = self.events(t, 'placed')
        self.assertEqual(len(placed), 1)
        self.assertEqual(placed[0]['intent']['limit_price'], 25.0)

    def test_owner_block_still_applies(self):
        with mock.patch('osa_sip.broker.human.HumanControls.blocked', return_value='owner blocked'):
            _, t = self.cycle(Model='ai_trader')
        self.assertEqual(self.events(t, 'placed'), [])


if __name__ == '__main__':
    unittest.main()
