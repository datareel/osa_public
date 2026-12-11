# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The exit trail and the removed gates (the 11/06 funnel audit, OSA_1106_FUNNEL.md): exit_trail 'on' / 'partial'
(trail_activate_r, trail_closes, trail_stop_r), missed_entry 'half', ext_entry_ttl_min 0, vwap_ext_block_pct 0,
resting_entry_recheck off and the list-side ETF rule (sip.etf_list_rule). Offline:
python3 -m unittest tests.test_exit_trail (python/osa_sip).
"""

import dataclasses
import datetime
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

from osa_sip import etf_policy, model_params  # noqa: E402
from osa_sip.broker import explosive as X, planner, strategy  # noqa: E402
from osa_sip.broker.settings import TradeConfigError, TradeSettings  # noqa: E402
from osa_sip.broker.trader import Trader  # noqa: E402
from test_broker import Harness, at, plan_row, pm_row, v1_settings  # noqa: E402
from test_explosive_runner import RUN, runner_bars  # noqa: E402

# the buy at 17.6 with the stop at 16.6: R = 1.00
ROW = dict(Buy_Start=17.6, Add_Price=17.3, Stop_Exit=16.6, Sell_Target_1=18.2, Sell_Target_2=18.6,
           Reference_Price=17.6, Close=17.6, Intraday_Last=17.6, ATR_14=1.0)
HOLD = RUN + [(17.5, 17.6)]                              # 10:20: high 17.78 = +0.18R
UP = HOLD + [(17.6, 18.0), (17.9, 18.1)]                 # 10:25 / 10:30: high 18.28 = +0.68R
TOP = UP + [(18.0, 18.3)] * 6                            # 10:35-11:00: the EMA9 catches up
FADE = TOP + [(17.4, 17.5), (17.35, 17.45)]              # 11:05 / 11:10: two closes under the EMA9, over the stops


class Base(unittest.TestCase):
    def setUp(self):
        self.h = Harness([plan_row(**ROW)])
        self.h.settings = v1_settings(max_position_dollars=2000.0, max_risk_per_trade=500.0, max_total_exposure=5000.0,
                                      max_limit_drift_pct=5.0, explosive_runner='off', big_gainer_exit='off',
                                      exit_trail='on')
        self.h.broker.cash = 10000.0

    def tearDown(self):
        self.h.close()

    def trader(self, when, path=RUN, **over):
        if over:
            self.h.settings = dataclasses.replace(self.h.settings, **over)
        bars = runner_bars(path)
        return self.h.trader(when, bars_loader=lambda s, b=bars: b)

    def cycle(self, when, path, **over):
        t = self.trader(when, path, **over)
        with mock.patch.object(Trader, '_pre_buy', return_value=''), \
                mock.patch.object(Trader, '_explosive_daily', return_value=(100_000.0, None)), \
                mock.patch.object(Trader, '_vwap_ext_gate', return_value=('', False)):
            t.cycle()
        return t

    def records(self, event, when=at(16, 0)):
        return [r for r in self.h.trader(when).ledger.records if r['event'] == event]

    def bought(self):
        """Buy at 10:20, filled by the dry-run broker at the 10:21 cycle."""
        self.cycle(at(10, 20), RUN)
        self.cycle(at(10, 21), RUN)
        held = self.h.state(at(10, 22)).held()
        self.assertIn('RUN', held, self.records('placed'))
        return held['RUN']

    def exits(self, since=None):
        ex = [r for r in self.records('placed') if r['intent']['purpose'] == 'exit']
        return [r['intent'] for r in ex if since is None or r['time'] >= since.isoformat()]


class Trail(Base):
    def test_fixed_exits_until_activation_then_cap_and_stop(self):
        h = self.bought()
        self.assertAlmostEqual(h.avg_cost, 17.6)
        self.cycle(at(10, 25), HOLD)                        # +0.18R: the plan's own exits
        self.assertFalse(self.records('exit_trail'))
        first = self.exits()
        self.assertIn(18.2, [i['limit_price'] for i in first if i['order_type'] == 'LIMIT'])     # Target 1 rests
        self.cycle(at(10, 35), UP)                          # +0.68R (>= 0.5R): the trail takes over
        tr = self.records('exit_trail')
        self.assertEqual(len(tr), 1)
        self.assertEqual(tr[0]['mode'], X.RUNNER)
        self.assertAlmostEqual(tr[0]['risk'], 1.0)
        self.assertEqual(self.records('exit_mode')[-1]['mode'], X.RUNNER)
        cancels = [r['reason'] for r in self.records('cancel_requested')]
        self.assertTrue(any('exit trail' in c for c in cancels), cancels)
        again = self.exits(at(10, 35))
        tgt = [i['limit_price'] for i in again if i['order_type'] == 'LIMIT']
        stp = [i['stop_price'] for i in again if i['order_type'] == 'STOP_LOSS']
        self.assertEqual(tgt, [X.cap_level(17.6, self.h.settings)])            # no Target 1 sale: the cap
        self.assertEqual(len(stp), 1)
        self.assertGreater(stp[0], 16.6)                    # the trailing stop: the high - 1R, over the first stop
        self.assertAlmostEqual(stp[0], round(18.1 * 1.01 - 1.0, 2), places=2)

    def test_two_closes_under_ema9_sell(self):
        self.bought()
        self.cycle(at(10, 25), HOLD)
        self.cycle(at(10, 35), UP)
        self.cycle(at(11, 5), TOP, trail_stop_r=0.0)        # no trailing stop: the EMA9 rule only
        self.assertFalse([r for r in self.records('plan_exit') if r.get('exit_plan') == 'exit_trail'])
        self.cycle(at(11, 15), FADE)
        pe = [r for r in self.records('plan_exit') if r.get('exit_plan') == 'exit_trail']
        self.assertTrue(pe and '2 5m closes under EMA9' in pe[0]['reason'], self.records('plan_exit'))

    def test_off_keeps_the_fixed_exits(self):
        self.h.settings = dataclasses.replace(self.h.settings, exit_trail='off')
        self.bought()
        self.cycle(at(10, 25), HOLD)
        self.cycle(at(10, 35), UP)
        self.cycle(at(11, 15), FADE)
        self.assertFalse(self.records('exit_trail'))
        self.assertFalse([r for r in self.records('plan_exit') if r.get('exit_plan') == 'exit_trail'])

    def test_activation_level_is_a_setting(self):
        self.h.settings = dataclasses.replace(self.h.settings, trail_activate_r=1.0)
        self.bought()
        self.cycle(at(10, 25), HOLD)
        self.cycle(at(10, 35), UP)                          # +0.68R < 1R
        self.assertFalse(self.records('exit_trail'))

    def test_runner_tagged_trails_at_once_and_no_time_stop(self):
        h = self.bought()
        t = self.trader(at(10, 25), HOLD)
        st = t.ledger.state()
        out = t._exit_trail('RUN', h, st, {'Stop_Exit': 16.6}, strategy.TARGET1, 16.6, 17.6, runner=True)
        self.assertTrue(out and out['new'])
        self.assertEqual(self.records('exit_trail')[0]['reason'], 'runner-tagged')
        t = self.trader(at(10, 26), HOLD)
        out = t._exit_trail('RUN', h, t.ledger.state(), {'Stop_Exit': 16.6}, X.RUNNER, 16.6, 17.6, runner=True)
        self.assertFalse(out['new'])                        # one activation per round
        # the time stop is skipped while the trail is on (a runner HOD entry, held past runner_time_stop_min)
        with mock.patch.object(Trader, '_runner_hod_entries', return_value={'RUN'}), \
                mock.patch.object(Trader, '_runner_hod_time_up', return_value=90.0):
            self.cycle(at(11, 50), TOP)
        self.assertFalse([r for r in self.records('plan_exit') if 'runner time stop' in r.get('reason', '')])

    def test_explosive_runner_keeps_its_own_trail(self):
        h = self.bought()
        t = self.trader(at(10, 25), HOLD)
        self.assertIsNone(t._exit_trail('RUN', h, t.ledger.state(), {'Stop_Exit': 16.6, 'Exit_Plan': X.RUNNER},
                                        X.RUNNER, 16.6, 18.5, runner=False))

    def test_partial_keeps_a_part_at_target_1(self):
        self.h.settings = dataclasses.replace(self.h.settings, exit_trail='partial')
        h = self.bought()
        self.cycle(at(10, 25), HOLD)
        self.cycle(at(10, 35), UP)
        self.assertEqual(self.records('exit_trail')[0]['mode'], X.PARTIAL)
        tg = {i['leg']: (i['quantity'], i['limit_price']) for i in self.exits(at(10, 35)) if i['order_type'] == 'LIMIT'}
        q1 = X.first_qty(h.shares, self.h.settings.big_gainer_t1_frac)
        self.assertEqual(tg, {'x1t': (q1, 18.2), 'x2t': (h.shares - q1, X.cap_level(17.6, self.h.settings))})
        self.cycle(at(11, 15), FADE, trail_stop_r=0.0)      # the trail sells the rest before Target 1 fills
        pe = [r for r in self.records('plan_exit') if r.get('exit_plan') == 'exit_trail']
        self.assertTrue(pe, self.records('plan_exit'))


class TrailSettings(unittest.TestCase):
    def test_defaults_validation_and_live_off(self):
        s = TradeSettings()
        self.assertEqual((s.exit_trail, s.trail_activate_r, s.trail_closes, s.trail_stop_r), ('off', 0.5, 2, 1.0))
        on = dataclasses.replace(s, exit_trail='on')
        self.assertEqual(on.live_settings().exit_trail, 'off')
        self.assertEqual(on.live_rules().exit_trail, 'off')
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 's.json'
            for bad in ({'exit_trail': 'yes'}, {'trail_closes': 0}, {'trail_activate_r': -1}, {'missed_entry': 'x'}):
                p.write_text(json.dumps(bad))
                with self.assertRaises(TradeConfigError):
                    TradeSettings.load(p)
            p.write_text(json.dumps({'exit_trail': 'partial', 'trail_activate_r': 1.0, 'missed_entry': 'refuse'}))
            got = TradeSettings.load(p)
            self.assertEqual((got.exit_trail, got.trail_activate_r, got.missed_entry), ('partial', 1.0, 'refuse'))


class RemovedGates(unittest.TestCase):
    def test_defaults(self):
        s = TradeSettings()
        self.assertEqual(s.vwap_ext_block_pct, 0.0)
        self.assertFalse(s.resting_entry_recheck)
        self.assertEqual(s.ext_entry_ttl_min, 0)
        self.assertEqual(s.missed_entry, 'half')

    def test_vwap_ext_off_at_0_restored_at_8(self):
        h = Harness()
        try:
            t = h.trader(at(10, 0))
            with mock.patch.object(Trader, '_fuel_shadow', return_value={'vwap_ext_pct': 12.0}):
                self.assertEqual(t._vwap_ext_gate('RUN'), ('', False))
                h.settings = dataclasses.replace(h.settings, vwap_ext_block_pct=8.0)
                self.assertEqual(h.trader(at(10, 0))._vwap_ext_gate('RUN'), ('step3 vwap_ext 12.00% > 8%', False))
        finally:
            h.close()

    def test_recheck_off_keeps_a_resting_buy(self):
        h = Harness(settings=v1_settings(regular_entry_ttl_min=0))
        try:
            h.cycle(at(10, 0))
            self.assertEqual(len(h.state().open_orders('RUN', 'entry')), 1)
            with mock.patch.object(Trader, '_pre_buy', return_value='step2 score 40 < 50: align -10'):
                h.trader(at(10, 5)).cycle()
            self.assertEqual(len(h.state().open_orders('RUN', 'entry')), 1)      # recheck off: still working
            h.settings = dataclasses.replace(h.settings, resting_entry_recheck=True)
            with mock.patch.object(Trader, '_pre_buy', return_value='step2 score 40 < 50: align -10'):
                h.trader(at(10, 10)).cycle()
            self.assertEqual(h.state().open_orders('RUN', 'entry'), [])          # restored: cancelled
        finally:
            h.close()

    def ext(self, ttl):
        h = Harness(settings=v1_settings(extended_hours=True, ext_entry_ttl_min=ttl))
        path = h.paths.session_plan_file('pre')
        path.parent.mkdir(parents=True, exist_ok=True)
        pd.DataFrame([pm_row(Session_Phase='pre', Stop_Exit=9.65)]).to_csv(path, index=False)
        h.trader(at(7, 5), session_plans=True).cycle()
        h.trader(at(8, 5), session_plans=True).cycle()
        n = len(h.state().open_orders('RUN', 'entry'))
        h.close()
        return n

    def test_ext_expiry_off_restored_at_30(self):
        self.assertEqual(self.ext(0), 1)                    # off: still working an hour later
        self.assertEqual(self.ext(30), 0)                   # restored: cancelled at 30 min

    def test_missed_half_size(self):
        s = v1_settings()
        self.assertEqual(planner.eligible(plan_row(Entry_State='Missed'), s), '')
        self.assertEqual(planner.eligible(plan_row(Entry_State='Missed'), dataclasses.replace(s, missed_entry='refuse')),
                         'entry state Missed')
        self.assertEqual(planner.eligible(plan_row(Entry_State='Below stop'), s), 'entry state Below stop')

        def qty(**row):
            h = Harness([plan_row(**row)])
            try:
                h.cycle(at(10, 0))
                r = h.trader(at(10, 1)).ledger.records
                return sum(x['intent']['quantity'] for x in r if x['event'] == 'placed'
                           and x['intent']['purpose'] == 'entry'), [x for x in r if x['event'] == 'missed_half']
            finally:
                h.close()

        full, _ = qty()
        half, rec = qty(Entry_State='Missed')
        self.assertGreater(full, 1)
        self.assertEqual(half, full // 2)
        self.assertEqual(len(rec), 1)
        self.assertEqual(rec[0]['shares'], full)


class EtfListRule(unittest.TestCase):
    def test_list_exclusion(self):
        p = model_params.load_sip({})
        self.assertFalse(p['etf_list_rule'])
        row = {'Ticker': 'APPX', 'Company': 'Tradr 2X Long APP Daily ETF'}
        self.assertEqual(etf_policy.list_exclusion(row, p, [], {}), '')                 # off: the trader decides
        self.assertIn('only fast 3x', etf_policy.exclusion(row, p, [], {}))             # the trader's rule stands
        on = model_params.load_sip({'etf_list_rule': True})
        self.assertIn('only fast 3x', etf_policy.list_exclusion(row, on, [], {}))      # restored
        deny = model_params.load_sip({'etf_denylist': ['APPX']})
        self.assertEqual(etf_policy.list_exclusion(row, deny, [], {}), 'ETF on the denylist')   # the denylist stays
        with self.assertRaises(ValueError):
            model_params.load_sip({'etf_list_rule': 'yes'})


if __name__ == '__main__':
    unittest.main()
