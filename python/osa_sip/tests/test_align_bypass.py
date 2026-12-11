# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
align_bypass (broker/trader.py): list-spot / gainers-screen / news rows have the step 2 score taken without its align
component when the VWAP guard holds (11/05: the align gate blocked LABT, AEHL, SOXS, DNUT ...).
Offline: python3 -m unittest tests.test_align_bypass (python/osa_sip).
"""

import dataclasses
import sys
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

from osa_sip.broker import explosive as X  # noqa: E402
from osa_sip.broker.settings import TradeSettings  # noqa: E402
from osa_sip.broker.trader import Trader  # noqa: E402
from test_broker import at, plan_row  # noqa: E402
from test_explosive_runner import RUN, Base, runner_bars  # noqa: E402

STEP2 = 'step2 score 40 < 50: align -10'


def fake_pre_buy(score=40.0, align=-10.0):
    def pre(self, ticker, row=None, last=None, etype=None):
        self.__dict__.setdefault('_score_seen', {})[str(ticker).upper()] = {
            'score': score, 'threshold': 50.0, 'veto': '', 'parts': [('align', align), ('4h', 0.0)]}
        return STEP2 if score < 50 else ''
    return pre


class AlignBypass(Base):
    def setUp(self):
        super().setUp()
        self.h.settings = dataclasses.replace(self.h.settings, explosive_runner='off', big_gainer_exit='off',
                                              price_tier_max=0.0)
        self.h.write([plan_row(Buy_Start=17.5, Add_Price=17.2, Stop_Exit=16.6, Sell_Target_1=18.2,
                               Sell_Target_2=18.6, Reference_Price=17.6, Close=17.6, Intraday_Last=17.6, ATR_14=1.0,
                               Gainer_Slot=True)])

    def go(self, mode, align=-10.0, path=RUN, **row):
        if row:
            self.h.write([plan_row(Buy_Start=17.5, Add_Price=17.2, Stop_Exit=16.6, Sell_Target_1=18.2,
                                   Sell_Target_2=18.6, Reference_Price=17.6, Close=17.6, Intraday_Last=17.6,
                                   ATR_14=1.0, **row)])
        self.h.settings = dataclasses.replace(self.h.settings, align_bypass=mode)
        b = runner_bars(path)
        t = self.h.trader(at(10, 20), bars_loader=lambda s, b=b: b)
        with mock.patch.object(Trader, '_pre_buy', fake_pre_buy(align=align)), \
                mock.patch.object(Trader, '_vwap_ext_gate', return_value=('', False)):
            t.cycle()
        return self.h.trader(at(16, 0)).ledger.records

    def test_defaults(self):
        self.assertEqual(TradeSettings().align_bypass, 'off')
        self.assertEqual(TradeSettings(align_bypass='on').live_rules().align_bypass, 'shadow')

    def test_on_buys(self):
        recs = self.go('on')
        self.assertTrue([r for r in recs if r['event'] == 'placed' and r['intent']['purpose'] == 'entry'],
                        [r for r in recs if r['event'] == 'refused'])
        ab = [r for r in recs if r['event'] == 'align_bypass']
        self.assertEqual((ab[0]['passed'], ab[0]['spot'], ab[0]['without_align']), (True, 'gainer', 50.0))
        lv = [r for r in recs if r['event'] == 'entry_levels'][0]['levels']
        self.assertTrue(lv['Align_Bypass'])

    def test_shadow_refuses_with_a_line(self):
        recs = self.go('shadow')
        self.assertFalse([r for r in recs if r['event'] == 'placed'])
        self.assertEqual([r['reason'] for r in recs if r['event'] == 'refused'][:1], [STEP2])
        self.assertTrue([r for r in recs if r['event'] == 'align_bypass' and r['passed']])

    def test_not_a_spot_row_or_other_parts_low(self):
        recs = self.go('on', Gainer_Slot='')
        self.assertFalse([r for r in recs if r['event'] in ('placed', 'align_bypass')])
        self.h.close()
        self.setUp()
        recs = self.go('on', align=-5.0)                 # 40 + 5 = 45 < 50: the other parts fail too
        self.assertFalse([r for r in recs if r['event'] == 'placed'])
        self.assertIn('score without align', [r for r in recs if r['event'] == 'align_bypass'][0]['guard'])

    def test_vwap_guard(self):
        s = TradeSettings()
        self.assertTrue(X.vwap_guard(runner_bars(RUN), at(10, 20), s)[0])
        dip = [(10.0, 11.0), (10.8, 12.0), (11.8, 13.0), (12.6, 13.5), (13.2, 14.0), (9.0, 9.5), (9.4, 14.6)]
        ok, why = X.vwap_guard(runner_bars(dip), at(10, 5), s)
        self.assertEqual((ok, why), (False, '1 of the last 2 closes above VWAP'))
        recs = self.go('on', path=dip, Gainer_Slot=True)
        self.assertFalse([r for r in recs if r['event'] == 'placed'])

    def test_etf_and_news_rows(self):
        for row in ({'Etf_Slot': True}, {'News_Hot_Rating': 'up_lot'}, {'Gainer_Change': 0.4}):
            self.h.close()
            self.setUp()
            recs = self.go('on', **row)
            self.assertTrue([r for r in recs if r['event'] == 'placed'], row)


if __name__ == '__main__':
    unittest.main()
