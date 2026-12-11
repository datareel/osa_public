# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The 11/02 stops review's mechanics bugs (~/golive_phase2/stops_review_20261102.md), each on the trader end to end
on the virtual broker:
  1. a stop raise (breakeven / trail / ratchet / Target 1 to cost / pattern / news / night) never lands at or over the
     market: skipped and logged, the old stop stays (11/02 CLRO 11:33 -$41, INLF at cost)
  2. the high since entry reads only bars that opened at or after the fill (11/02 FTFT 13:05: the 13:00 bar's high
     printed before the 13:01:58 fill)
  3. a working buy at or under the stop in force is cancelled as soon as the stop reaches it (11/02 INLF b3 under the
     11:17 raise, INLF b2 / CLRO b3, AXGN 10/28, IOVA 10/29)
  4. a duplicate reject on an exit is "already placed", never a reason to sell (11/02 INO 08:02 -$295)
  5. a failed target + stop pair gets a plain resting stop, never no stop and never a market exit (10/27 CLRO -$709)
python3 -m unittest tests.test_stop_mechanics (from python/osa_sip). No network.
"""
import datetime
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

import pandas as pd  # noqa: E402

from osa_sip.broker.base import BrokerError  # noqa: E402
from osa_sip.broker.settings import TradePaths  # noqa: E402
from osa_sip.broker.trader import Trader  # noqa: E402
from osa_sip.broker.virtual import VirtualBroker  # noqa: E402
from test_broker import EnvKill, plan_row, v1_settings  # noqa: E402
from test_plan_rules import at, bars  # noqa: E402
import test_safety_exits  # noqa: E402  (the module: its tests are not collected again here)
from test_virtual import IDEAL  # noqa: E402

OPEN = {'09:30': (10.1, 10.15, 10.05, 10.1), '09:35': (10.1, 10.12, 10.02, 10.05)}
FILL = {'09:40': (10.05, 10.06, 9.99, 10.0), '09:45': (10.0, 10.1, 10.0, 10.1)}    # b1 10.00 fills, seen at 09:51


class StopBase(unittest.TestCase):
    """RUN on the plan at 10.00 (stop 9.50), bought at 10.00 and seen at 09:51; bars added step by step."""

    def setup_trader(self, row=None, **over):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        tp = TradePaths(Path(tmp.name))
        tp.create('virtual')
        plan = Path(tmp.name) / 'plan.csv'
        pd.DataFrame([plan_row(**{**dict(Buy_Start=10.0, Stop_Exit=9.5, Sell_Target_1=12.0, Sell_Target_2=12.5,
                                         Reward_Risk=1.0), **(row or {})})]).to_csv(plan, index=False)
        self.clock = {'t': at('09:41')}
        self.rows = dict(OPEN)
        self.data = {'RUN': bars(self.rows)}
        settings = v1_settings(**{**dict(resting_breakeven_pct=3.0), **over})
        self.b = VirtualBroker(tp.mode_dir('virtual') / 'account.json', 100000.0, clock=lambda: self.clock['t'],
                               bars=lambda s: self.data.get(s, pd.DataFrame()), **IDEAL)

        def trader():
            return Trader('virtual', settings, tp, self.b, plan, clock=lambda: self.clock['t'],
                          bars_loader=lambda s: self.data.get(s), kill=EnvKill(tp.kill_file), sleep=lambda s: None)
        self.trader = trader
        self.step('09:41')
        return trader

    def step(self, when, new=None):
        self.rows.update(new or {})
        self.data['RUN'] = bars(self.rows)
        self.b._bars.clear()
        self.clock['t'] = at(when)
        t = self.trader()
        t.cycle()
        return t

    def ev(self, t, name):
        return [r for r in t.ledger.records if r['event'] == name and r.get('ticker', r.get('intent', {}).get('ticker'))
                == 'RUN']

    def stops(self, t):
        return [o['stop_price'] for o in t.ledger.state().open_orders('RUN', 'exit') if o['order_type'] == 'STOP_LOSS']

    def sells(self, t):
        return [r for r in t.ledger.records if r['event'] == 'placed' and r['intent']['leg'] == 'xs']


class BreakevenOverMarketTests(StopBase):
    def test_clro_1102_breakeven_over_the_market_is_skipped(self):
        """11/02 CLRO 11:33: breakeven from a high +7% over the cost, the market back under the cost (5.93 vs 6.05):
        the raise sold at once (-$41). Now the raise is skipped, logged, and the plan stop keeps resting."""
        self.setup_trader()
        t = self.step('09:51', FILL)
        self.assertEqual(t.ledger.state().held()['RUN'].avg_cost, 10.0)
        t = self.step('10:06', {'09:50': (10.1, 10.12, 10.05, 10.1), '09:55': (10.1, 10.6, 10.1, 10.5),
                                '10:00': (10.5, 10.5, 9.9, 9.93)})
        self.assertIn('RUN', t.ledger.state().held())
        self.assertEqual(self.sells(t), [])                                   # no marketable sell
        self.assertFalse([r for r in self.ev(t, 'stop_level') if r.get('note') == 'plan: stop raised'])
        (skip,) = self.ev(t, 'stop_raise_skipped')
        self.assertEqual((skip['stop_price'], skip['market'], skip['source']), (10.01, 9.93, 'plan'))
        self.assertEqual(self.stops(t), [9.5])                                # the old stop stays
        t = self.step('10:11', {'10:05': (9.93, 10.2, 9.9, 10.15)})          # back over the cost: raised now
        self.assertEqual(self.stops(t), [10.01])
        self.assertEqual(len(self.ev(t, 'stop_raise_skipped')), 1)           # logged once

    def test_inlf_1102_raise_over_the_last_close(self):
        """11/02 INLF 11:33: the breakeven 0.3003 went in with the last close under it (0.2880) and stopped at cost.
        The last closed bar's close counts as the market too."""
        self.setup_trader()
        self.step('09:51', FILL)
        self.rows.update({'09:50': (10.1, 10.12, 10.05, 10.1), '09:55': (10.1, 10.6, 10.1, 9.98)})
        self.data['RUN'] = bars(self.rows)
        self.clock['t'] = at('10:01')
        t = self.trader()
        self.assertEqual(t._market_ref('RUN', 10.2), 9.98)
        self.assertFalse(t._raise_ok('RUN', 10.01, t._market_ref('RUN', 10.2), 9.5, 'plan'))
        self.assertTrue(t._raise_ok('RUN', 9.9, t._market_ref('RUN', 10.2), 9.5, 'plan'))

    def test_target1_stop_to_cost_over_the_market_keeps_the_stop(self):
        """Split exits, Target 1 fills and the price is under the cost: the stop to cost would sell at once."""
        self.setup_trader({'Sell_Target_1': 10.4, 'Sell_Target_2': 10.8, 'Reward_Risk': 2.0}, resting_breakeven_pct=0.0)
        t = self.step('09:51', FILL)
        self.assertEqual(sorted(o['leg'] for o in t.ledger.state().open_orders('RUN', 'exit')),
                         ['x1s', 'x1t', 'x2s', 'x2t'])                       # split: two pairs
        t = self.step('10:06', {'09:50': (10.1, 10.12, 10.05, 10.1), '09:55': (10.1, 10.45, 10.1, 10.3),
                                '10:00': (10.3, 10.3, 9.9, 9.95)})          # Target 1 fills, then under the cost
        held = t.ledger.state().held()['RUN']
        self.assertLess(held.shares, 50)                                      # Target 1 sold half
        self.assertEqual(self.sells(t), [])
        self.assertEqual(self.stops(t), [9.49])                               # x2's plan stop stays (a tick off x1's)
        self.assertEqual([r['source'] for r in self.ev(t, 'stop_raise_skipped')], ['target 1: to cost'])


class HighSinceFillTests(StopBase):
    def test_ftft_1102_pre_fill_high_never_raises(self):
        """11/02 FTFT: filled 13:01:58, raised at 13:05 from the 13:00 bar's 3.52 high (printed before the fill), sold
        at 3.35. Here the fill is seen at 09:51; the 09:50 bar's 10.60 high must not count, the 09:55 bar's does."""
        self.setup_trader()
        self.step('09:51', FILL)
        t = self.step('09:56', {'09:50': (10.1, 10.6, 10.1, 10.3)})
        self.assertIsNone(t._high_since_entry('RUN', t._plan_bars('RUN')))
        self.assertFalse([r for r in self.ev(t, 'stop_level') if r.get('note') == 'plan: stop raised'])
        self.assertEqual(self.stops(t), [9.5])
        t = self.step('10:01', {'09:55': (10.3, 10.35, 10.2, 10.3)})         # +3.5 % after the fill: raised
        self.assertEqual(t._high_since_entry('RUN', t._plan_bars('RUN')), 10.35)
        self.assertEqual(self.stops(t), [10.01])

    def test_second_round_reads_its_own_high(self):
        """A second round (11/02 CLRO b3 at 13:21 after the 11:36 stop out) starts its high at its own fill."""
        self.setup_trader()
        t = self.step('09:51', FILL)
        start = t._round_start('RUN')
        self.assertEqual(start, at('09:51'))
        t.ledger.append('status', client_order_id='nope', ticker='RUN', status='FILLED', filled_qty=5)  # unknown: no effect
        self.assertEqual(t._round_start('RUN'), start)


class AddBuyUnderRaisedStopTests(StopBase):
    def test_inlf_1102_working_adds_cancelled_when_the_stop_reaches_them(self):
        """11/02 INLF 11:17: the stop was raised to 0.2469 (a human raise) over the working b3 at 0.2024 while the
        price stayed over the stop; b2 0.2661 later filled under the 0.3003 breakeven and was sold at once. A buy at
        or under the stop in force is cancelled as soon as the stop gets there, whatever the price does."""
        self.setup_trader({'Entry_Style': 'Scale in', 'Add_Price': 9.8})
        t = self.trader()
        buys = {o['leg']: o['limit_price'] for o in t.ledger.state().open_orders('RUN', 'entry')}
        self.assertEqual(sorted(buys), ['b1', 'b2', 'b3'])
        t = self.step('09:51', FILL)
        self.assertIn('RUN', t.ledger.state().held())
        raise_to = round(max(v for k, v in buys.items() if k != 'b1') + 0.03, 2)     # over b2 / b3, under the market
        t.ledger.append('stop_level', ticker='RUN', stop_price=raise_to, note='human: raise stop')
        t = self.step('09:56', {'09:50': (10.1, 10.2, 10.05, 10.15)})
        self.assertEqual(t.ledger.state().open_orders('RUN', 'entry'), [])
        broken = self.ev(t, 'entry_broken')
        self.assertEqual(sorted(r['leg'] for r in broken), ['b2', 'b3'])
        self.assertIn('RUN', t.ledger.state().held())                         # the shares keep their exits


class DuplicateExitTests(test_safety_exits.SafetyBase):
    def dup_after_placing(self, code='OPENAPI_ORDER_RISK_RULE_DUPLICATE_ORDER_CHECK'):
        """The broker takes the pair, then answers with a duplicate reject (a retried request that went through)."""
        real = self.b.place
        seen = {'n': 0}

        def place(batch, combo_id=None):
            if combo_id and seen['n'] == 0:
                seen['n'] += 1
                real(batch, combo_id)
                raise BrokerError(f'place: ServerException: HTTP Status: 417, Code: {code}, Msg: Duplicate Order.',
                                  417, code)
            return real(batch, combo_id)
        return mock.patch.object(self.b, 'place', side_effect=place)

    def test_ino_1102_duplicate_is_already_placed(self):
        """11/02 INO 08:02: a duplicate reject on an exit leg sold all 4,912 shares a minute after the buy. A duplicate
        is reconciled with the broker's orders: the pair is recorded as placed, nothing is sold, no extra stop."""
        trader = self.held_setup()
        with self.dup_after_placing(), mock.patch('osa_sip.broker.trader.preview_orders'):
            t = trader()
            t.cycle()
        recs = t.ledger.records
        self.assertIn('RUN', t.ledger.state().held())
        self.assertFalse([r for r in recs if r['event'] in ('exit_fallback', 'ext_stop')])
        legs = [r['intent']['leg'] for r in recs if r['event'] == 'placed' and r['intent']['ticker'] == 'RUN'
                and r['intent']['purpose'] == 'exit']
        self.assertNotIn('xs', legs)
        self.assertNotIn('ps', legs)                                          # the pair's stop is at the broker
        rec = [r for r in recs if r['event'] == 'placed' and r.get('reconciled')]
        self.assertEqual(sorted(r['intent']['leg'] for r in rec), ['x1s', 'x1t'])
        (dup,) = [r for r in recs if r['event'] == 'exit_duplicate']
        self.assertEqual(sorted(dup['reconciled']), ['x1s', 'x1t'])
        self.clock['t'] = at('10:42')
        t = trader()
        t.cycle()                                                             # synced like any order: kept
        self.assertEqual(sorted(o['leg'] for o in t.ledger.state().open_orders('RUN', 'exit')),
                         ['x1s', 'x1t', 'x2s', 'x2t'])

    def test_a_duplicate_never_sells_even_with_the_protect_stop_off(self):
        trader = self.held_setup(exit_protect_stop=False)
        with self.dup_after_placing('DUPLICATE'), mock.patch('osa_sip.broker.trader.preview_orders'):
            t = trader()
            t.cycle()
        self.assertFalse([r for r in t.ledger.records if r['event'] in ('exit_fallback', 'ext_stop')])
        self.assertIn('RUN', t.ledger.state().held())

    def test_ino_1102_premarket_second_target_twin(self):
        """The INO shape: pre-market split exits (limit targets only), the second target refused as a twin of the
        first (Webull's same-details check, nothing placed): kept, no sell, the target a tick higher next time."""
        trader = self.held_setup()
        real = self.b.place

        def place(batch, combo_id=None):
            if batch[0]['client_order_id'].endswith('x2v1t'):
                raise BrokerError('place: ServerException: HTTP Status: 417, Code: OPENAPI_ORDER_RISK_RULE_DUPLICATE_'
                                  'ORDER_CHECK', 417, 'OPENAPI_ORDER_RISK_RULE_DUPLICATE_ORDER_CHECK')
            return real(batch, combo_id)
        t = trader()
        with mock.patch.object(self.b, 'place', side_effect=place), \
                mock.patch('osa_sip.broker.trader.preview_orders'), \
                mock.patch.object(Trader, 'extended', new_callable=mock.PropertyMock, return_value=True), \
                mock.patch('osa_sip.broker.strategy.exit_mode', return_value='split'):
            t.cycle()
        recs = t.ledger.records
        self.assertFalse([r for r in recs if r['event'] in ('exit_fallback', 'ext_stop')])
        self.assertTrue([r for r in recs if r['event'] == 'exit_duplicate'])
        self.assertIn('RUN', t.ledger.state().held())


class PairFailedTests(test_safety_exits.SafetyBase):
    ERR = ('preview: ServerException: HTTP Status: 417, Code: OPENAPI_PARAM_ERR, Msg: Parameter error, invalid '
           'combo_type, value: ["OCO","OCO"]')

    def fail_pairs(self):
        def preview(broker, batch, combo_id=None):
            if combo_id:                  # 10/27 CLRO: every OCO pair refused at the preview (417 OPENAPI_PARAM_ERR)
                raise BrokerError(self.ERR, 417, 'OPENAPI_PARAM_ERR')
        return mock.patch('osa_sip.broker.trader.preview_orders', side_effect=preview)

    def test_clro_1027_refused_pair_gets_a_plain_stop(self):
        """10/27 CLRO: the refusal (a reject, not an error) left the position without exits all day (-$709); the
        exit fallback would have sold it at the market. Now a plain resting stop goes in, with an alert."""
        trader = self.held_setup()
        with self.fail_pairs():
            t = trader()
            t.cycle()
        recs = t.ledger.records
        self.assertIn('RUN', t.ledger.state().held())
        self.assertFalse([r for r in recs if r['event'] in ('exit_fallback', 'ext_stop')])
        self.assertEqual(self.legs(t), [('ps', 'STOP_LOSS', 11.0)])
        (alert,) = [r for r in recs if r['event'] == 'exit_protect']
        self.assertTrue(alert['alert'])
        rej = [r for r in recs if r['event'] == 'reject']
        self.assertTrue(rej and not any(r.get('counts', True) for r in rej))     # never the lockout / reject storm
        self.clock['t'] = at('10:46')                                         # the plain stop rests
        with self.fail_pairs():
            t = trader()
            t.cycle()
        self.assertEqual(self.legs(t), [('ps', 'STOP_LOSS', 11.0)])

    def test_after_n_attempts_and_the_stop_watched_meanwhile(self):
        trader = self.held_setup(exit_protect_after=2, exit_protect_target=True)
        with self.fail_pairs():
            t = trader()
            t.cycle()
            self.assertEqual(self.legs(t), [])                                # attempt 1: watched, tried again
            self.assertEqual([r['attempt'] for r in t.ledger.records if r['event'] == 'exit_pair_failed'], [1])
            self.clock['t'] = at('10:42')
            t = trader()
            t.cycle()
        legs = self.legs(t)
        self.assertEqual(legs[0], ('ps', 'STOP_LOSS', 11.0))                  # attempt 2: the plain stop
        self.assertEqual([lg[0] for lg in legs], ['ps', 'pt'])                # and the plain target beside it
        self.assertFalse([r for r in t.ledger.records if r['event'] == 'exit_fallback'])


if __name__ == '__main__':
    unittest.main()
