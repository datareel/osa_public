# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The 11/09 rules replay gates (settings.py, Trader._rules_gate): regular_entry_not_before (+ _exempt),
big_day_gain_pct (+ _pullback_pct / _vwap_ok) and entry_types_off. Every default keeps the behaviour before.
Offline: python3 -m unittest tests.test_rules_1109 (python/osa_sip).
"""

import dataclasses
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

from osa_sip.broker import settings as S, trader as T  # noqa: E402
from osa_sip.broker.settings import TradeConfigError, TradeSettings  # noqa: E402
from test_broker import at  # noqa: E402
from test_exit_trail import Base  # noqa: E402
from test_explosive_runner import RUN, Base as RunnerBase  # noqa: E402
from osa_sip.broker import explosive as X  # noqa: E402
from osa_sip.broker.trader import Trader  # noqa: E402
from unittest import mock  # noqa: E402


class Gates(Base):
    """The exit trail harness: the RUN row (prev close 10, up to ~17.8 by 10:15, +78 %) bought at 10:20."""

    def refused(self):
        return [r['reason'] for r in self.records('refused')]

    def test_defaults_buy_as_before(self):
        d = TradeSettings()
        self.assertEqual((d.regular_entry_not_before, d.regular_entry_not_before_exempt, d.big_day_gain_pct,
                          d.entry_types_off), ('09:30', '', 0.0, ''))
        self.bought()

    def test_not_before_holds_the_entry_back(self):
        self.cycle(at(10, 20), RUN, regular_entry_not_before='10:30')
        self.cycle(at(10, 21), RUN)
        self.assertNotIn('RUN', self.h.state(at(10, 22)).held())
        self.assertTrue(any('regular_entry_not_before' in r for r in self.refused()), self.refused())

    def test_not_before_exempt_type_buys(self):
        self.h.settings = dataclasses.replace(self.h.settings, regular_entry_not_before='10:30',
                                              regular_entry_not_before_exempt='plan_limit,news_slot')
        self.bought()

    def test_not_before_passed_buys(self):
        self.h.settings = dataclasses.replace(self.h.settings, regular_entry_not_before='10:15')
        self.bought()

    def test_big_day_gain_without_pullback_refused(self):
        self.cycle(at(10, 20), RUN, big_day_gain_pct=50.0)
        self.cycle(at(10, 21), RUN)
        self.assertNotIn('RUN', self.h.state(at(10, 22)).held())
        self.assertTrue(any(r.startswith('big day gain') for r in self.refused()), self.refused())

    def test_big_day_gain_under_the_limit_or_pulled_back_buys(self):
        self.h.settings = dataclasses.replace(self.h.settings, big_day_gain_pct=100.0)     # +78 %: under 100
        self.bought()

    def test_big_day_gain_pullback_setting(self):
        self.h.settings = dataclasses.replace(self.h.settings, big_day_gain_pct=50.0, big_day_gain_pullback_pct=0.5)
        self.bought()                                       # ~1 % under the high >= 0.5 %

    def test_entry_types_off(self):
        self.cycle(at(10, 20), RUN, entry_types_off='news_slot,plan_limit')
        self.cycle(at(10, 21), RUN)
        self.assertNotIn('RUN', self.h.state(at(10, 22)).held())
        self.assertTrue(any('entry_types_off' in r for r in self.refused()), self.refused())

    def test_entry_types_off_other_type_buys(self):
        self.h.settings = dataclasses.replace(self.h.settings, entry_types_off='news_slot,runner_pullback,surge_slot')
        self.bought()


class ExplosiveTrailStop(RunnerBase):
    """11/09 NWGL (ledger 2026-11-09): an explosive runner bought 10:50 at 5.92, first stop 5.04 (R 0.88), Exit_Plan
    runner. The 1m bars: high 8.00 at 10:56, 8.32 at 10:57 (+2.7R), 10:58 from 7.87 to 5.69, a halt to 11:08, the stop
    sold 5.03 at 11:09 (-15 %). exit_trail never activated: an explosive runner keeps its own exits (the EMA9 rule
    needs 2 closed 5m bars, the first stop stayed). explosive_trail_stop_r 1: the stop trails the high - 1R.
    The same shape here: the RUN runner bought at 10:20, a spike bar, then a crash bar."""

    SPIKE = RUN + [(17.5, 17.6), (17.6, 21.0)]           # 10:20 hold, 10:25 spike (high 21.21)
    CRASH = SPIKE + [(15.0, 15.2)]                      # 10:30 crash

    def fill_all(self, when):
        t = self.h.trader(when)
        for o in t.ledger.state().open_orders(purpose='entry'):
            t.ledger.append('status', client_order_id=o['client_order_id'], ticker=o['ticker'], status='FILLED',
                            filled_qty=o['quantity'], filled_price=o['limit_price'])

    def bought(self, **over):
        self.run_cycle(**over)
        self.fill_all(at(10, 21))
        lv = self.records('entry_levels')[0]['levels']
        self.assertEqual(lv['Exit_Plan'], X.RUNNER)
        return lv

    def manage(self, when, path):
        with mock.patch.object(Trader, '_pre_buy', return_value=''), \
                mock.patch.object(Trader, '_explosive_daily', return_value=(100_000.0, None)):
            self.trader(when, path).cycle()

    def trail_stops(self):
        return [r for r in self.records('stop_level') if 'explosive runner trail' in str(r.get('note'))]

    def test_off_by_default_keeps_the_first_stop(self):
        self.assertEqual(TradeSettings().explosive_trail_stop_r, 0.0)
        self.bought()
        self.manage(at(10, 25), RUN + [(17.5, 17.6)])
        self.manage(at(10, 31), self.SPIKE)
        self.assertFalse(self.trail_stops())
        self.assertFalse(self.records('exit_trail'))        # the NWGL symptom: no trail of any kind

    def test_stop_trails_the_high(self):
        lv = self.bought(explosive_trail_stop_r=1.0)
        self.manage(at(10, 25), RUN + [(17.5, 17.6)])
        self.manage(at(10, 31), self.SPIKE)
        st = self.trail_stops()
        self.assertTrue(st, self.records('stop_raise_skipped'))
        avg = self.h.state(at(10, 31)).held()['RUN'].avg_cost
        risk_ = avg - lv['Stop_Exit']
        high = round(21.0 * 1.01, 4)
        self.assertAlmostEqual(st[-1]['stop_price'], round(high - risk_, 2), places=2)
        self.assertGreater(st[-1]['stop_price'], avg)       # over the buy: the crash no longer reaches -15 %
        rep = [r for r in self.records('replaced') if (r.get('changes') or r).get('stop_price')]
        self.assertTrue(rep or any(r['intent']['order_type'] == 'STOP_LOSS' and
                                   abs((r['intent']['stop_price'] or 0) - st[-1]['stop_price']) < 0.006
                                   for r in self.records('placed')), self.records('replaced'))
        self.manage(at(10, 36), self.CRASH)                 # never lowered on the crash
        self.assertEqual(self.trail_stops()[-1]['stop_price'], st[-1]['stop_price'])


class Breakeven(Base):
    """breakeven_at_r: the exit trail harness (buy 17.6, stop 16.6, R 1.00), exit_trail off so only this moves it."""

    def be_stops(self):
        return [r for r in self.records('stop_level') if str(r.get('note', '')).startswith('breakeven')]

    def test_off_by_default(self):
        self.h.settings = dataclasses.replace(self.h.settings, exit_trail='off')
        self.bought()
        from test_exit_trail import UP
        self.cycle(at(10, 35), UP)                          # +0.68R
        self.assertFalse(self.be_stops())

    def test_stop_to_cost_at_half_r(self):
        from test_exit_trail import HOLD, UP
        self.h.settings = dataclasses.replace(self.h.settings, exit_trail='off', breakeven_at_r=0.5)
        h = self.bought()
        self.cycle(at(10, 25), HOLD)                        # +0.18R: not yet
        self.assertFalse(self.be_stops())
        self.cycle(at(10, 35), UP)                          # +0.68R
        st = self.be_stops()
        self.assertEqual(len(st), 1, self.records('stop_raise_skipped'))
        self.assertAlmostEqual(st[0]['stop_price'], round(h.avg_cost * 1.001, 2), places=2)

    def test_one_r_not_reached(self):
        from test_exit_trail import UP
        self.h.settings = dataclasses.replace(self.h.settings, exit_trail='off', breakeven_at_r=1.0)
        self.bought()
        self.cycle(at(10, 35), UP)                          # +0.68R < 1R
        self.assertFalse(self.be_stops())


class Validation(unittest.TestCase):
    def load(self, **kw):
        import json
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 'trade_settings.json'
            p.write_text(json.dumps(kw))
            return TradeSettings.load(p)

    def test_values(self):
        s = self.load(regular_entry_not_before='09:45', big_day_gain_pct=100, big_day_gain_pullback_pct=20,
                      entry_types_off='news_slot,runner_pullback,surge_slot', regular_entry_not_before_exempt='')
        self.assertEqual(s.regular_entry_not_before, '09:45')
        for bad in (dict(regular_entry_not_before='9:45'), dict(regular_entry_not_before='08:00'),
                    dict(big_day_gain_pct=-1), dict(entry_types_off='news_slot,bogus'),
                    dict(regular_entry_not_before_exempt='runner'), dict(explosive_trail_stop_r=-1), dict(breakeven_at_r=-0.5)):
            with self.assertRaises(TradeConfigError, msg=str(bad)):
                self.load(**bad)

    def test_entry_type_names_match_the_trader(self):
        self.assertEqual(set(S.GATE_ENTRY_TYPES), set(T.ENTRY_TYPES))


if __name__ == '__main__':
    unittest.main()
