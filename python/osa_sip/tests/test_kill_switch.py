# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Offline tests of the kill switch redesign (broker/risk.py, broker/trader.py): error classes, per-ticker
refusals, the reject storm, pre-send checks, auto reset and the sync after the flatten.
python3 -m unittest tests.test_kill_switch (from python/osa_sip). No network.
"""

from __future__ import annotations

import datetime
import json
import sys
import tempfile
import unittest
from unittest import mock
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

from osa_sip.broker import planner, risk  # noqa: E402
from osa_sip.broker.ledger import DayState  # noqa: E402
from osa_sip.broker.settings import TradePaths  # noqa: E402
from osa_sip.broker.trader import Trader  # noqa: E402
from osa_sip.broker.webull_client import BrokerError, DryRunBroker  # noqa: E402
from test_broker import DAY, Harness, at, plan_row, v1_settings  # noqa: E402

AGGRESSIVE = 'OPENAPI_ORDER_RISK_RULE_PRICE_AGGRESSIVE'


def aggressive(msg='place') -> BrokerError:
    return BrokerError(f"{msg}: ServerException: HTTP Status: 417, Code: {AGGRESSIVE}, Msg: The order price is too "
                       "deviated.", 417, AGGRESSIVE)


class WebullLikeBroker(DryRunBroker):
    """Refuses a limit priced more than 10% through the last price, as Webull's PRICE_AGGRESSIVE rule does."""

    def place(self, orders, combo_id=None):
        for o in orders:
            last, limit = self.prices.get(o['symbol']), o.get('limit_price')
            if o['order_type'] == 'LIMIT' and last and limit:
                limit = float(limit)
                if (o['side'] == 'SELL' and limit < last * 0.9) or (o['side'] == 'BUY' and limit > last * 1.1):
                    self.calls.append(('refused', [x['client_order_id'] for x in orders]))
                    raise aggressive()
        return super().place(orders, combo_id)


class RefuseSells(DryRunBroker):
    """Refuses every sell of the given tickers (a symbol the broker won't take an exit for, at any price)."""

    def __init__(self, tickers, *a, **kw):
        super().__init__(*a, **kw)
        self.refuse = set(tickers)

    def place(self, orders, combo_id=None):
        if any(o['symbol'] in self.refuse and o['side'] == 'SELL' for o in orders):
            self.calls.append(('refused', [o['client_order_id'] for o in orders]))
            raise aggressive()
        return super().place(orders, combo_id)


def post_row(**over) -> dict:
    return plan_row(**{'Session_Phase': 'post', **over})


def cycles(start, end, step=5):
    t = start
    while t <= end:
        yield t
        t += datetime.timedelta(minutes=step)


def events(h, name, when=None):
    return [r for r in h.trader(when or at(19, 59)).ledger.records if r['event'] == name]


class ErrorClassTests(unittest.TestCase):
    def test_classes(self):
        self.assertEqual(aggressive().error_class, 'reject')
        self.assertEqual(BrokerError('x', 417, 'OPENAPI_CAN_NOT_CREATE_A_OPEN_ORDER').error_class, 'reject')
        self.assertEqual(BrokerError('x', 400, 'INSUFFICIENT_BUYING_POWER').error_class, 'reject')
        self.assertEqual(BrokerError('x', 417, 'DUPLICATE').error_class, 'reject')
        self.assertEqual(BrokerError('x', 401, 'AUTH').error_class, 'auth')
        self.assertEqual(BrokerError('x', 403).error_class, 'auth')
        self.assertEqual(BrokerError('x', 500, 'SYSTEM_ERROR').error_class, 'infra')
        self.assertEqual(BrokerError('x', 429, 'TOO_MANY_REQUESTS').error_class, 'rate')   # slows down, never the streak
        self.assertEqual(BrokerError('connect: timeout').error_class, 'infra')        # no status, no code
        self.assertEqual(BrokerError('x', 417, '').error_class, 'infra')              # empty code (10/27)


class OrderCheckTests(unittest.TestCase):
    def intent(self, side='SELL', leg='x1t', price=2.17, purpose='exit'):
        return planner.OrderIntent('FTFT', leg, side, 'LIMIT', 100, 'id', limit_price=price, purpose=purpose)

    def test_target_under_cost_and_band(self):
        self.assertIn('under the average cost', risk.check_order(self.intent(), 2.85, 2.86, 10))
        self.assertIn('10% under', risk.check_order(self.intent(), 2.85, None, 10))
        self.assertEqual(risk.check_order(self.intent(price=3.23), 2.83, 2.83, 10), '')   # passive target waits
        self.assertIn('5% over', risk.check_order(self.intent('BUY', 'b1', 3.0, 'entry'), 2.8, None, 5))
        self.assertEqual(risk.check_order(self.intent('BUY', 'b1', 2.5, 'entry'), 2.8, None, 5), '')
        stop = planner.OrderIntent('FTFT', 'x1s', 'SELL', 'STOP_LOSS', 100, 'id', stop_price=1.73, purpose='exit')
        self.assertEqual(risk.check_order(stop, 2.85, 2.86, 5), '')

    def test_safe_target(self):
        self.assertEqual(risk.safe_target(2.17, 2.85, 2.86, 10), 2.86)              # up to the cost
        self.assertEqual(risk.safe_target(2.17, 2.85, 2.0, 10), 2.57)               # up to the band
        self.assertEqual(risk.safe_target(3.12, 2.85, 2.86, 10), 3.12)              # fine as it is


class AutoResetTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.paths = TradePaths(Path(self.tmp.name))

    def tearDown(self):
        self.tmp.cleanup()

    def test_policy(self):
        wed = at(17, 5)
        self.assertEqual(risk.auto_reset_at('infra', 'paper', wed), datetime.datetime(2026, 10, 22, 4, 0))
        self.assertEqual(risk.auto_reset_at('daily_loss', 'paper', wed), datetime.datetime(2026, 10, 22, 4, 0))
        self.assertEqual(risk.auto_reset_at('reject_storm', 'live', wed), datetime.datetime(2026, 10, 22, 4, 0))
        self.assertIsNone(risk.auto_reset_at('daily_loss', 'live', wed))
        # order_cap (11/11 review): paper clears at the next 4:00 like its other non-live categories; live by hand
        self.assertEqual(risk.auto_reset_at('order_cap', 'paper', wed), datetime.datetime(2026, 10, 22, 4, 0))
        self.assertIsNone(risk.auto_reset_at('order_cap', 'live', wed))
        for category in ('auth', 'position_mismatch', 'manual'):
            self.assertIsNone(risk.auto_reset_at(category, 'paper', wed), category)
            self.assertIsNone(risk.auto_reset_at(category, 'live', wed), category)
        fri = datetime.datetime(2026, 10, 23, 17, 5)
        self.assertEqual(risk.next_premarket(fri), datetime.datetime(2026, 10, 26, 4, 0))    # Monday
        self.assertEqual(risk.next_premarket(datetime.datetime(2026, 10, 22, 3, 0)),
                         datetime.datetime(2026, 10, 22, 4, 0))

    def test_kill_file_and_reset_in_the_first_cycle(self):
        h = Harness(rows=[plan_row()])
        self.addCleanup(h.close)
        trader = Trader('paper', h.settings, h.paths, h.broker, h.plan, clock=lambda: at(17, 5), sleep=lambda s: None)
        trader.trip('5 broker errors in a row', category='infra')
        path = h.paths.mode_kill_file('paper')
        data = json.loads(path.read_text())
        self.assertEqual((data['category'], data['auto_reset_at'], data['time']),
                         ('infra', '2026-10-22T04:00:00', '2026-10-21T17:05:00'))
        self.assertIn('[infra, auto reset 2026-10-22T04:00:00]', trader.kill.reason())
        nxt = DAY + datetime.timedelta(days=1)
        early = Trader('paper', h.settings, h.paths, h.broker, h.plan,
                       clock=lambda: datetime.datetime.combine(nxt, datetime.time(3, 55)), sleep=lambda s: None)
        early.cycle()
        self.assertTrue(path.exists())
        t = Trader('paper', h.settings, h.paths, h.broker, h.plan,
                   clock=lambda: datetime.datetime.combine(nxt, datetime.time(4, 0)), sleep=lambda s: None)
        t.cycle()
        self.assertFalse(path.exists())
        self.assertEqual([r['event'] for r in t.ledger.records][:1], ['kill_reset'])

    def test_paper_order_cap_resets_at_4_live_does_not(self):
        """An order guard trip (order_cap): the paper kill file says auto reset at the next 4:00 and the first cycle
        from 4:00 clears it; live's stays until the owner clears it."""
        h = Harness(rows=[plan_row()])
        self.addCleanup(h.close)
        nxt = DAY + datetime.timedelta(days=1)
        for mode in ('paper', 'live'):
            t = Trader(mode, h.settings, h.paths, h.broker, h.plan, clock=lambda: at(10, 0), sleep=lambda s: None)
            t.trip('order guard: order-rate cap: 30 orders in the last 60 s', category=risk.ORDER_CAP)
            path = h.paths.mode_kill_file(mode)
            data = json.loads(path.read_text())
            self.assertEqual(data['category'], 'order_cap')
            self.assertEqual(data['auto_reset_at'], '2026-10-22T04:00:00' if mode == 'paper' else None, mode)
            reset = risk.KillSwitch(path, {}).auto_reset(datetime.datetime.combine(nxt, datetime.time(4, 0)))
            if mode == 'paper':
                self.assertTrue(reset)
                self.assertFalse(path.exists())
            else:
                self.assertEqual(reset, '')
                self.assertTrue(path.exists())
                self.assertIn('clear by hand', t.kill.reason())

    def test_manual_live_loss_and_old_files_stay(self):
        h = Harness(rows=[plan_row()])
        self.addCleanup(h.close)
        live = Trader('live', h.settings, h.paths, h.broker, h.plan, clock=lambda: at(10, 0), sleep=lambda s: None)
        live.trip('daily loss -30.00 reached the 25.00 limit', category='daily_loss')
        self.assertIsNone(json.loads(h.paths.mode_kill_file('live').read_text())['auto_reset_at'])
        self.assertIn('clear by hand', live.kill.reason())
        old = h.paths.mode_kill_file('paper')
        old.write_text(json.dumps({'reason': '5 broker errors in a row', 'time': '2026-10-21T17:05:08'}) + '\n')
        paper = risk.KillSwitch(old, {})
        self.assertEqual(paper.info()['category'], 'manual')
        self.assertEqual(paper.auto_reset(datetime.datetime(2026, 11, 2, 4, 0)), '')
        self.assertTrue(old.exists())
        self.assertEqual(risk.KillSwitch(h.paths.mode_kill_file('live'), {}).auto_reset(
            datetime.datetime(2026, 11, 2, 4, 0)), '')


class Ftft1028Tests(unittest.TestCase):
    """10/28 replay: FTFT bought at 2.86 after hours with exit levels from 11:25 (target 2.17, stop 1.73);
    every cycle 16:45-19:45 sent the same target sell, Webull refused it 37 times and the 5th refusal tripped
    the paper kill switch at 17:05. DIN, held at the same time, must keep its exits."""

    STALE = dict(Ticker='FTFT', Buy_Start=2.86, Add_Price=2.85, Stop_Exit=1.73, Sell_Target_1=2.17,
                 Sell_Target_2=2.23, Reference_Price=2.86, Close=2.86, Intraday_Last=2.90)
    DIN = dict(Ticker='DIN', DT_Rank=2, Buy_Start=35.3, Add_Price=35.09, Stop_Exit=34.0, Sell_Target_1=35.9,
               Sell_Target_2=36.2, Reference_Price=35.3, Close=35.3, Intraday_Last=35.4)

    def run_day(self, broker, ftft=None):
        # FTFT's buy at 2.86 under a 2.17 Target 1 is an inverted plan: the trader's plan check (planner.invalid_plan,
        # 11/07) now refuses that entry. These tests are about the exits of such a position, so the check is off here.
        patch = mock.patch('osa_sip.broker.planner.invalid_plan', return_value='')
        patch.start()
        self.addCleanup(patch.stop)
        h = Harness(settings=v1_settings(extended_hours=True, ext_require_window=False, ext_min_timing_days=0, max_api_errors=5))
        self.addCleanup(h.close)
        h.broker = broker
        ftft = ftft or self.STALE
        h.write([post_row(**ftft), post_row(**self.DIN)])
        h.trader(at(16, 20)).cycle()                                       # both buys placed
        h.write([post_row(**{**ftft, 'Intraday_Last': 2.85}), post_row(**{**self.DIN, 'Intraday_Last': 35.25})])
        # to 19:40: the manage window ends at 19:45 since the flatten moved to 19:50 (11/13)
        outs = [h.trader(t).cycle() for t in cycles(at(16, 25), at(19, 40))]
        flat = h.trader(at(19, 55)).scheduled_flatten()
        return h, outs, flat

    def assert_no_global_trip(self, h, outs):
        self.assertFalse(h.paths.kill_file.exists())
        self.assertFalse(any('kill switch' in o for o in outs), [o for o in outs if 'kill switch' in o][:1])
        self.assertEqual(h.state().error_streak, 0)
        self.assertEqual(len(events(h, 'cycle_ok')), 1 + len(outs))      # 16:20 + every cycle after
        self.assertEqual(events(h, 'error'), [])

    def test_stale_target_is_moved_to_cost_and_never_refused(self):
        h, outs, flat = self.run_day(WebullLikeBroker(100000.0))
        self.assert_no_global_trip(h, outs)
        self.assertEqual(events(h, 'reject'), [])
        checks = [r for r in events(h, 'order_check') if r['ticker'] == 'FTFT']
        self.assertEqual([(r['leg'], r['limit_price'], r['new_limit_price']) for r in checks],
                         [('x1t', 2.17, 2.86), ('x2t', 2.23, 2.86)])     # once, at the fill
        self.assertIn('under the average cost', checks[0]['reason'])
        self.assertEqual([c for c in h.broker.calls if c[0] == 'refused'], [])
        self.assertIn('FTFT', flat)
        self.assertEqual(h.state().held(), {})                          # both flattened and synced

    def test_refused_exits_lock_the_ticker_out_not_the_account(self):
        broker = RefuseSells({'FTFT'}, 100000.0)
        h, outs, flat = self.run_day(broker)
        self.assert_no_global_trip(h, outs)
        rejects = [r for r in events(h, 'reject') if r['ticker'] == 'FTFT']
        self.assertEqual(len(rejects) - 1, 3)                           # 3 in the session + 1 at the flatten
        self.assertEqual([r['leg'] for r in rejects[:3]], ['x1t', 'xs', 'xs'])
        self.assertEqual(len(events(h, 'exit_fallback')), 1)             # recomputed once
        (lock,) = events(h, 'lockout')
        self.assertEqual((lock['ticker'], lock['session']), ('FTFT', 'post'))
        refused = sum(1 for c in broker.calls if c[0] == 'refused')
        self.assertEqual(refused, 4)                                     # not 37
        din = h.state().orders
        self.assertTrue(any(o['ticker'] == 'DIN' and o['purpose'] == 'exit' for o in din.values()))
        self.assertIn('FTFT', h.state().held())                          # the flatten was refused too: still held
        self.assertNotIn('DIN', h.state().held())                        # DIN flattened and synced

    def test_locked_ticker_still_stops_out(self):
        broker = RefuseSells({'FTFT'}, 100000.0)
        patch = mock.patch('osa_sip.broker.planner.invalid_plan', return_value='')    # as in run_day
        patch.start()
        self.addCleanup(patch.stop)
        h = Harness(settings=v1_settings(extended_hours=True, ext_require_window=False, ext_min_timing_days=0))
        self.addCleanup(h.close)
        h.broker = broker
        row = dict(self.STALE, Stop_Exit=2.70)
        h.write([post_row(**row)])
        h.trader(at(16, 20)).cycle()
        h.write([post_row(**{**row, 'Intraday_Last': 2.85})])
        for t in cycles(at(16, 25), at(16, 40)):
            h.trader(t).cycle()
        self.assertTrue(events(h, 'lockout'))
        broker.refuse.clear()                                            # the broker takes sells again
        h.write([post_row(**{**row, 'Intraday_Last': 2.65})])            # under the stop
        h.trader(at(16, 45)).cycle()
        h.trader(at(16, 50)).cycle()
        self.assertTrue(events(h, 'ext_stop'))
        self.assertNotIn('FTFT', h.state().held())


class RejectTests(unittest.TestCase):
    def test_refused_entry_skips_the_ticker_for_the_session_only(self):
        class RefuseBuys(DryRunBroker):
            def place(self, orders, combo_id=None):
                if any(o['symbol'] == 'RUN' and o['side'] == 'BUY' for o in orders):
                    raise BrokerError('place: insufficient buying power', 417, 'INSUFFICIENT_BUYING_POWER')
                return super().place(orders, combo_id)
        h = Harness(rows=[plan_row(), plan_row(DT_Rank=2, Ticker='GOOD')], settings=v1_settings(max_api_errors=1))
        self.addCleanup(h.close)
        h.broker = RefuseBuys(10000.0)
        self.assertIn('entered GOOD', h.cycle(at(9, 40)))
        h.cycle(at(9, 45))
        self.assertEqual(len(events(h, 'reject')), 1)                    # not tried again this session
        self.assertFalse(h.paths.kill_file.exists())
        self.assertEqual(h.state().error_streak, 0)

    def test_same_order_never_resent_more_than_twice(self):
        h = Harness(rows=[plan_row()])
        self.addCleanup(h.close)
        t = h.trader(at(9, 40))
        intent = planner.OrderIntent('RUN', 'b1', 'BUY', 'LIMIT', 10, 'osaX', limit_price=9.8)
        for _ in range(2):
            t.ledger.append('reject', ticker='RUN', side='BUY', order_type='LIMIT', price=9.8, purpose='entry',
                            leg='b1', action='place', session='regular')
        before = len(h.broker.calls)
        t._place([intent])
        self.assertEqual(len(h.broker.calls), before)
        t._place([planner.OrderIntent('RUN', 'b1', 'BUY', 'LIMIT', 10, 'osaY', limit_price=9.75)])
        self.assertEqual(h.broker.calls[-1], ('place', ['osaY']))         # a new price is a new order

    def test_reject_storm_trips_with_its_category(self):
        rows = [plan_row(Ticker=t, DT_Rank=i + 1) for i, t in enumerate(('AAA', 'BBB', 'CCC'))]

        class RefuseAll(DryRunBroker):
            def place(self, orders, combo_id=None):
                raise aggressive()
        h = Harness(rows=rows, settings=v1_settings(max_open_positions=5, max_total_exposure=5000.0))
        self.addCleanup(h.close)
        h.broker = RefuseAll(10000.0)
        h.cycle(at(9, 40))
        data = json.loads(h.paths.kill_file.read_text())
        self.assertEqual(data['category'], 'reject_storm')
        self.assertIn('3 tickers', data['reason'])

    def test_rejects_spread_out_do_not_storm(self):
        s = v1_settings()
        state = DayState()
        for t, hhmm in (('AAA', '09:55'), ('BBB', '10:05'), ('CCC', '10:20')):
            state.rejects.append({'ticker': t, 'time': f"{DAY}T{hhmm}:00"})
        self.assertIn('3 tickers', risk.reject_storm(state, at(10, 20), s))
        self.assertEqual(risk.reject_storm(state, at(10, 45), s), '')


class InfraErrorTests(unittest.TestCase):
    def test_one_tickers_outage_does_not_stop_the_others_and_counts_once_a_cycle(self):
        class Down(DryRunBroker):
            def place(self, orders, combo_id=None):
                if any(o['symbol'] in ('RUN', 'ALT') for o in orders):
                    raise BrokerError('place: HTTP 503 SERVICE_UNAVAILABLE', 503, 'SERVICE_UNAVAILABLE')
                return super().place(orders, combo_id)
        rows = [plan_row(), plan_row(DT_Rank=2, Ticker='ALT'), plan_row(DT_Rank=3, Ticker='GOOD')]
        h = Harness(rows=rows, settings=v1_settings(max_api_errors=2, max_total_exposure=5000.0))
        self.addCleanup(h.close)
        h.broker = Down(10000.0)
        out = h.cycle(at(9, 40))
        self.assertIn('entered GOOD', out)
        self.assertIn('broker error this cycle', out)
        self.assertEqual(h.state().error_streak, 1)                     # 2 errors, one cycle
        self.assertFalse(h.paths.kill_file.exists())
        h.cycle(at(9, 45))
        data = json.loads(h.paths.kill_file.read_text())
        self.assertEqual((data['category'], data['reason']), ('infra', '2 broker errors in a row'))

    def test_auth_failure_trips_at_once_by_hand(self):
        class Denied(DryRunBroker):
            def settled_cash(self):
                raise BrokerError('account: HTTP 401', 401, 'UNAUTHORIZED')
        h = Harness()
        self.addCleanup(h.close)
        h.broker = Denied()
        h.cycle(at(9, 40))
        data = json.loads(h.paths.kill_file.read_text())
        self.assertEqual((data['category'], data['auto_reset_at']), ('auth', None))


if __name__ == '__main__':
    unittest.main()
