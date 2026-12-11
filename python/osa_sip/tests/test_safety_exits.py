# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The 11/02 safety fixes (the losses-vs-wins study): a plain stop when the exit pair fails (10/27 CLRO), no buy at or
under its stop, pre-market buys cancelled at the open, the pre-market list runners carried into the regular session
(INLF), and the Alpaca gainers kept when the Finviz gainers fail. python3 -m unittest tests.test_safety_exits
"""
import datetime
import sys
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

import pandas as pd  # noqa: E402

from osa_sip.broker.base import BrokerError  # noqa: E402
from osa_sip.broker.settings import TradeSettings  # noqa: E402
from test_broker import DAY, plan_row  # noqa: E402
from test_plan_rules import ListRunnerTests, at  # noqa: E402


class SafetyBase(ListRunnerTests):
    def held_setup(self, **over):
        """RUN bought at 11.50 from the list (the 10:30 bar fills it), its exits due at 10:41."""
        trader = self.list_setup(at('10:26'), self.spike_bars(), list_runner_min_gain_pct=0.0, **over)
        trader().cycle()
        day = datetime.datetime.combine(DAY, datetime.time(10, 25))
        bars = [(day + datetime.timedelta(minutes=5 * i), (11.95, 12.0, 11.4 if i == 1 else 11.6, 11.8, 100000))
                for i in range(3)]
        self.data['RUN'] = self.spike_bars(bars)
        self.b._bars.clear()
        self.clock['t'] = at('10:41')
        return trader

    def fail_oco(self):
        real = self.b.place

        def place(batch, combo_id=None):
            if combo_id:                    # 10/27 CLRO: the pair failed with a message-only error (infra)
                raise BrokerError('preview: ServerException: invalid combo_type, value: ["OCO","OCO"]')
            return real(batch, combo_id)
        return mock.patch.object(self.b, 'place', side_effect=place)

    def legs(self, t, ticker='RUN'):
        return [(r['intent']['leg'], r['intent']['order_type'], r['intent'].get('stop_price'))
                for r in t.ledger.records if r['event'] == 'placed' and r['intent']['ticker'] == ticker
                and r['intent']['purpose'] == 'exit']


    def fail_oco_preview(self):
        def preview(broker, batch, combo_id=None):
            if combo_id:                    # 10/27 CLRO: the pair's preview failed (message only: infra)
                raise BrokerError('preview: ServerException: invalid combo_type, value: ["OCO","OCO"]')
        return mock.patch('osa_sip.broker.trader.preview_orders', side_effect=preview)


class ProtectStopTests(SafetyBase):
    def test_failed_exit_pair_gets_a_plain_stop(self):
        trader = self.held_setup()
        # the pair fails in its preview (never sent): no place_unknown, so the protective stop goes in at once
        with self.fail_oco_preview():
            t = trader()
            t.cycle()
            self.assertIn('RUN', t.ledger.state().held())
            self.assertEqual(self.legs(t), [('ps', 'STOP_LOSS', 11.0)])
            self.assertEqual([r['event'] for r in t.ledger.records if r['event'] == 'exit_protect'], ['exit_protect'])
            self.clock['t'] = at('10:46')               # within exit_protect_retry_min: the plain stop is kept
            t = trader()
            t.cycle()
            self.assertFalse([r for r in t.ledger.records if r['event'] == 'cancel_requested'
                              and r['ticker'] == 'RUN'])
        self.clock['t'] = at('10:58')                   # later, the broker takes pairs again: back to target + stop
        t = trader()
        t.cycle()
        t = trader()
        t.cycle()
        self.assertIn(('x1t', 'LIMIT', None), self.legs(t))

    def test_off_is_as_before(self):
        trader = self.held_setup(exit_protect_stop=False)
        with self.fail_oco(), mock.patch('osa_sip.broker.trader.preview_orders'):
            t = trader()
            t.cycle()
        self.assertEqual(self.legs(t), [])
        self.assertFalse([r for r in t.ledger.records if r['event'] == 'exit_protect'])


class EntryStopTests(SafetyBase):
    def refusals(self, t):
        return [r['reason'] for r in t.ledger.records if r['event'] == 'refused' and r['ticker'] == 'RUN']

    def test_no_buy_at_or_under_the_stop(self):
        trader = self.list_setup(at('10:26'), self.spike_bars(), list_runner_min_gain_pct=0.0)
        plan = Path(trader().plan_file)
        df = pd.read_csv(plan)
        df['Stop_Exit'] = 11.6                          # over the 11.50 buy (the planner sizes it 0 too)
        df.to_csv(plan, index=False)
        t = trader()
        t.cycle()
        self.assertTrue([r for r in t.ledger.records if r['event'] == 'invalid_plan' and r['ticker'] == 'RUN'])
        self.assertFalse([r for r in t.ledger.records if r['event'] == 'placed'])

    def test_last_under_the_stop(self):
        trader = self.list_setup(at('10:26'), self.spike_bars(), list_runner_min_gain_pct=0.0)
        t = trader()
        plan = Path(t.plan_file)
        df = pd.read_csv(plan)
        df['Stop_Exit'], df['Buy_Start'], df['Add_Price'] = 12.5, 12.6, 12.6      # last 11.9 under the 12.50 stop
        df['Sell_Target_1'], df['Sell_Target_2'] = 13.5, 14.0
        df.to_csv(plan, index=False)
        t = trader()
        t.cycle()
        self.assertFalse([r for r in t.ledger.records if r['event'] == 'placed'])
        self.assertTrue(self.refusals(t))


class OpenCancelTests(SafetyBase):
    def premarket_buy(self, **over):
        b = self.spike_bars()
        today = b.index.date == DAY
        b.index = pd.DatetimeIndex([i - pd.Timedelta(minutes=330) if d else i for i, d in zip(b.index, today)])
        trader = self.list_setup(at('09:10'), b, phase='pre', ext_entry_ttl_min=0, list_runner_min_gain_pct=0.0,
                                 ext_require_window=False, ext_min_timing_days=0, **over)
        plan = Path(trader().plan_file)
        pd.DataFrame([plan_row(Ticker='RUN', Buy_Start=11.0, Add_Price=11.0, Stop_Exit=10.5, Sell_Target_1=12.5,
                               Sell_Target_2=13.0, Reference_Price=11.6, Close=11.6, Session_Phase='pre',
                               Session_Score=70.0)]).to_csv(plan, index=False)
        t = trader()
        t.cycle()
        self.assertTrue([r for r in t.ledger.records if r['event'] == 'placed'],
                        [r for r in t.ledger.records if r['event'] == 'refused'])
        self.clock['t'] = at('09:31')
        t = trader()
        t.cycle()
        return [r['reason'] for r in t.ledger.records if r['event'] == 'cancel_requested']

    def test_cancelled_at_the_open(self):
        self.assertIn('pre-market buy still working at the open', self.premarket_buy())

    def test_off_keeps_it(self):
        self.assertNotIn('pre-market buy still working at the open', self.premarket_buy(pre_entry_cancel_at_open=False))


class CarryTests(SafetyBase):
    def carry(self, until):
        """INLF: on the pre-market list only; the regular list lacks it; it breaks the day's high after 9:30."""
        b = self.spike_bars()
        trader = self.list_setup(at('10:26'), b, list_runner_min_gain_pct=10.0, runner_sessions=['pre'],
                                 pre_list_carry_until=until)
        t = trader()
        regular = Path(t.plan_file)
        pd.DataFrame([plan_row(Ticker='OTHER', Buy_Start=5.0, Stop_Exit=4.0, Session_Phase='regular')]) \
            .to_csv(regular, index=False)
        pre = t.paths.session_plan_file('pre')
        pre.parent.mkdir(parents=True, exist_ok=True)
        pd.DataFrame([plan_row(Ticker='RUN', Buy_Start=11.5, Add_Price=11.5, Stop_Exit=11.0, Sell_Target_1=12.5,
                               Sell_Target_2=13.0, Session_Phase='pre')]).to_csv(pre, index=False)
        with mock.patch.object(type(t), 'plan_path', lambda s: regular):
            t = trader()
            t.session_plans = True
            t.cycle()
        return [r for r in t.ledger.records if r['event'] == 'entry_levels' and r['ticker'] == 'RUN']

    def test_carried_runner_breaks_out_after_the_open(self):
        lv = self.carry('10:30')
        self.assertEqual(len(lv), 1)
        self.assertEqual(lv[0].get('model'), 'runner_hod')

    def test_off_is_as_before(self):
        self.assertEqual(self.carry(''), [])


class MinStopTests(SafetyBase):
    def stop_of(self, **over):
        t = self.list_setup(at('10:26'), self.spike_bars(), list_runner_min_gain_pct=0.0, **over)()
        t.cycle()
        lv = [r for r in t.ledger.records if r['event'] == 'entry_levels' and r['ticker'] == 'RUN']
        return lv[0]['levels']['Stop_Exit']

    def test_regular_stop_floor(self):
        """min_stop_pct: the list's 11.00 stop (4.3 % under 11.50) is kept at 3 %, widened at 6 %, as before at 0."""
        self.assertEqual(self.stop_of(), 11.0)
        self.assertEqual(self.stop_of(min_stop_pct=3.0), 11.0)
        self.assertEqual(self.stop_of(min_stop_pct=6.0), 10.81)
        self.assertEqual(TradeSettings().min_stop_pct, 0.0)


class TwinTests(unittest.TestCase):
    def test_no_two_orders_alike(self):
        """11/02 INO: two same-price, same-size target legs; Webull refused the second as a duplicate."""
        from osa_sip.broker import planner
        from osa_sip.broker.trader import _no_twins
        I = planner.OrderIntent
        legs = [I('INO', 'x1t', 'SELL', 'LIMIT', 2456, 'a', limit_price=2.75, combo_type='OCO', combo_id='c1', purpose='exit'),
                I('INO', 'x1s', 'SELL', 'STOP_LOSS', 2456, 'b', stop_price=2.13, combo_type='OCO', combo_id='c1', purpose='exit'),
                I('INO', 'x2t', 'SELL', 'LIMIT', 2456, 'c', limit_price=2.75, combo_type='OCO', combo_id='c2', purpose='exit'),
                I('INO', 'x2s', 'SELL', 'STOP_LOSS', 2456, 'd', stop_price=2.13, combo_type='OCO', combo_id='c2', purpose='exit'),
                I('SUB', 'b2', 'BUY', 'LIMIT', 1000, 'e', limit_price=0.5),
                I('SUB', 'b3', 'BUY', 'LIMIT', 1000, 'f', limit_price=0.5)]
        out = _no_twins(legs)
        self.assertEqual([(i.leg, i.limit_price or i.stop_price) for i in out],
                         [('x1t', 2.75), ('x1s', 2.13), ('x2t', 2.76), ('x2s', 2.12), ('b2', 0.5), ('b3', 0.4999)])
        self.assertEqual(_no_twins(legs[:1], {('INO', 'SELL', 'LIMIT', 2.75, None, 2456)})[0].limit_price, 2.76)
        self.assertEqual(_no_twins(legs[:2]), legs[:2])                    # nothing alike: unchanged


class TargetRefusedTests(SafetyBase):
    def refuse_targets(self, price_first=None):
        real = self.b.place
        seen = {'n': 0}

        def place(batch, combo_id=None):
            if combo_id and seen['n'] == 0:     # the first pair: Webull's duplicate order check
                seen['n'] += 1
                raise BrokerError('OPENAPI_ORDER_RISK_RULE_DUPLICATE_ORDER_CHECK', status=417,
                                  code='OPENAPI_ORDER_RISK_RULE_DUPLICATE_ORDER_CHECK')
            return real(batch, combo_id)
        return mock.patch.object(self.b, 'place', side_effect=place)

    def test_a_refused_target_keeps_the_position(self):
        trader = self.held_setup()
        with self.refuse_targets(), mock.patch('osa_sip.broker.trader.preview_orders'):
            t = trader()
            t.cycle()
        recs = t.ledger.records
        self.assertIn('RUN', t.ledger.state().held())
        self.assertFalse([r for r in recs if r['event'] in ('exit_fallback', 'ext_stop')])
        self.assertTrue([r for r in recs if r['event'] == 'target_refused'])
        self.assertEqual(self.legs(t), [('ps', 'STOP_LOSS', 11.0)])           # the shares keep a stop
        first = [r['price'] for r in recs if r['event'] == 'reject'][0]
        self.clock['t'] = at('10:46')                                       # the target again, a tick higher
        for _ in range(2):
            t = trader()
            t.cycle()
        targets = [r['intent']['limit_price'] for r in t.ledger.records if r['event'] == 'placed'
                   and r['intent']['leg'].endswith('t') and r['intent']['ticker'] == 'RUN']
        self.assertIn(round(first + 0.01, 2), targets)                       # Target 1 a tick higher (and Target 2)
        self.assertIn('RUN', t.ledger.state().held())

    def test_a_duplicate_never_sells_with_the_protect_stop_off(self):
        # was: off, the exit fallback sold. A duplicate is never a reason to sell (stop-mechanics bug 4, 11/02 INO)
        trader = self.held_setup(exit_protect_stop=False)
        with self.refuse_targets(), mock.patch('osa_sip.broker.trader.preview_orders'):
            t = trader()
            t.cycle()
        self.assertFalse([r for r in t.ledger.records if r['event'] == 'exit_fallback'])
        self.assertIn('RUN', t.ledger.state().held())


class EntryTypeTests(SafetyBase):
    def test_entry_levels_carry_the_entry_type(self):
        t = self.list_setup(at('10:26'), self.spike_bars(), list_runner_min_gain_pct=0.0)()
        t.cycle()
        lv = [r for r in t.ledger.records if r['event'] == 'entry_levels' and r['ticker'] == 'RUN']
        self.assertEqual(lv[0]['entry_type'], 'plan_limit')
        t = self.list_setup(at('10:26'), self.spike_bars())()                 # a list runner, first hour
        t.cycle()
        lv = [r for r in t.ledger.records if r['event'] == 'entry_levels' and r['ticker'] == 'RUN']
        self.assertEqual(lv[0]['entry_type'], 'list_runner_wide')
        t = self.trader_setup()()                                              # the runner plan's HOD break
        t.cycle()
        lv = [r for r in t.ledger.records if r['event'] == 'entry_levels' and r['ticker'] == 'RUN']
        self.assertEqual(lv[0]['entry_type'], 'runner_hod')

    def test_the_rule_and_the_fallback_for_older_ledgers(self):
        from osa_sip.broker.trader import entry_type, entry_types
        self.assertEqual(entry_type({'Model': 'runner_hod', 'Entry_State': 'List runner HOD break'}), 'list_runner_hod')
        self.assertEqual(entry_type({'Runner_Gain_Pct': 40, 'Entry_State': 'Runner pullback'}), 'runner_pullback')
        self.assertEqual(entry_type({}, play=True), 'news_play')
        self.assertEqual(entry_type({}, slot={'slot': 'surge'}), 'surge_slot')
        self.assertEqual(entry_type({}, news=True), 'news_pick')
        old = [{'event': 'entry_mode', 'ticker': 'A', 'reads': {'Entry_State': 'Runner pullback'}},
               {'event': 'entry_levels', 'ticker': 'A', 'levels': {}},
               {'event': 'entry_levels', 'ticker': 'B', 'model': 'runner_hod', 'levels': {}},
               {'event': 'news_entry', 'ticker': 'C', 'book': 'news'}, {'event': 'entry_levels', 'ticker': 'C'},
               {'event': 'slot_entry', 'ticker': 'D', 'slot': 'news'}, {'event': 'entry_levels', 'ticker': 'D'},
               {'event': 'entry_levels', 'ticker': 'E', 'levels': {}},
               {'event': 'news_entry', 'ticker': 'F', 'night': True, 'book': 'news'},
               {'event': 'entry_levels', 'ticker': 'G', 'entry_type': 'list_runner_hod'}]
        self.assertEqual(entry_types(old), {'A': 'runner_pullback', 'B': 'runner_hod', 'C': 'news_play', 'D': 'news_slot',
                                            'E': 'plan_limit', 'F': 'night_news', 'G': 'list_runner_hod'})


class RaisedStopBreaksSetupTests(SafetyBase):
    def test_working_chunk_cancelled_under_a_raised_stop(self):
        """11/02 INLF: the breakeven stop sold the first chunk at cost; the second chunk kept working under it,
        filled later and was sold at once. A raised stop now breaks the setup like the plan's stop."""
        trader = self.list_setup(at('10:26'), self.spike_bars(), list_runner_min_gain_pct=0.0)
        t = trader()
        t.cycle()
        working = t.ledger.state().open_orders('RUN', 'entry')
        self.assertTrue(working)
        t.ledger.append('stop_level', ticker='RUN', stop_price=12.5, note='plan: stop raised')   # over the last 11.9
        self.clock['t'] = at('10:31')
        t = trader()
        t.cycle()
        self.assertTrue([r for r in t.ledger.records if r['event'] == 'entry_broken' and r['ticker'] == 'RUN'])
        self.assertFalse(t.ledger.state().open_orders('RUN', 'entry'))


class GainersSourceTests(unittest.TestCase):
    def test_finviz_failure_keeps_the_alpaca_gainers(self):
        from osa_sip import alpaca_gainers, pipeline
        from osa_sip.config import Settings
        al = pd.DataFrame([{'Ticker': 'RBNE', 'Change': 1.02, 'Source': 'Alpaca SIP gainers'}])
        now = datetime.datetime(2026, 11, 2, 9, 40)
        with mock.patch.object(pipeline, 'finviz_gainers', side_effect=TypeError('expected string, got float')), \
                mock.patch.object(alpaca_gainers, 'scan', return_value=al):
            got = pipeline.session_gainers(Settings(alpaca_gainers=True), None, now, 'regular')
            self.assertEqual(list(got['Ticker']), ['RBNE'])          # the regular session too
            self.assertTrue(pipeline.session_gainers(Settings(), None, now, 'regular').empty)   # off: Finviz only


if __name__ == '__main__':
    unittest.main()
