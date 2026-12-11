# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The trader-area features PROD (osa_prod, the C++ trader and trader manager) has and DEV now has too (11/20 parity
port): python3 -m unittest tests.test_prod_parity_trader (from python/osa_sip). No network: the dry-run broker, fake
SDK answers and fake child processes.
"""
from __future__ import annotations

import datetime
import io
import json
import os
import stat
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

os.environ['TZ'] = 'America/New_York'
time.tzset()

from test_broker import DAY, Harness, at, isolate_data_root, plan_row  # noqa: E402

from osa_sip.broker import agbrf, cli, cone_gate, human, replay, risk, virtual  # noqa: E402
from osa_sip.broker.base import INFRA, BrokerError, DryRunBroker  # noqa: E402
from osa_sip.broker.ledger import Ledger, LedgerWriteError  # noqa: E402
from osa_sip.broker.settings import TradeConfigError, TradeSettings, check_mode  # noqa: E402

EARLY = datetime.date(2026, 11, 27)         # the day after Thanksgiving: a 13:00 close (market_calendar.EARLY_CLOSES)


class TimeoutPlaceBroker(DryRunBroker):
    """A place that times out: `taken` says whether the broker kept the order anyway."""

    def __init__(self, taken=True, purposes=('entry',)):
        super().__init__(10000.0)
        self.taken, self.fail = taken, True
        self.purposes = purposes

    def place(self, orders, combo_id=None):
        legs = {o['client_order_id'][-2:] for o in orders}
        entry = any(leg.startswith('b') for leg in legs)
        if self.fail and (('entry' in self.purposes and entry) or ('exit' in self.purposes and not entry)):
            if self.taken:
                super().place(orders, combo_id)
            raise BrokerError('place: ReadTimeout: the request timed out')      # no status, no code: infra
        return super().place(orders, combo_id)


class PlaceUnknownTests(unittest.TestCase):
    def setUp(self):
        self.h = Harness()

    def tearDown(self):
        self.h.close()

    def recs(self, event, when=at(10, 30)):
        return [r for r in self.h.trader(when).ledger.records if r['event'] == event]

    def test_a_timed_out_place_found_at_the_broker_is_adopted(self):
        self.h.broker = TimeoutPlaceBroker(taken=True)
        self.h.cycle(at(9, 40))
        [pu] = self.recs('place_unknown')
        self.assertEqual(pu['intents'][0]['ticker'], 'RUN')
        self.assertEqual(self.h.state().open_orders(), [])          # not in the ledger yet
        self.h.broker.fail = False
        self.h.cycle(at(9, 45))
        adopted = [r for r in self.recs('placed') if r.get('adopted')]
        self.assertEqual([r['intent']['client_order_id'] for r in adopted], [pu['intents'][0]['client_order_id']])
        self.assertEqual([(r['found'], r['how']) for r in self.recs('place_unknown_resolved')],
                         [(True, 'adopted after a failed place')])

    def test_not_found_is_final_only_after_15_minutes(self):
        self.h.broker = TimeoutPlaceBroker(taken=False)
        self.h.cycle(at(9, 40))
        self.h.broker.fail = False
        t = self.h.trader(at(9, 50))
        t._adopt_unknown_places()
        self.assertEqual(self.recs('place_unknown_resolved'), [])  # 10 min: the broker may not list it yet
        t = self.h.trader(at(9, 56))
        t._adopt_unknown_places()
        self.assertEqual([(r['found'], r['how']) for r in self.recs('place_unknown_resolved')],
                         [(False, 'the broker has no such order')])

    def test_reconcile_off_skips_it(self):
        self.h.broker = TimeoutPlaceBroker(taken=True)
        self.h.cycle(at(9, 40))
        with mock.patch.dict(os.environ, {'OSA_RECONCILE': 'off'}):
            self.assertEqual(self.h.trader(at(9, 45))._reconcile_open_orders(), [])
        self.assertEqual(self.recs('place_unknown_resolved'), [])

    def test_exit_pair_infra_failure_defers_the_protective_stop_while_young(self):
        h = self.h
        h.cycle(at(9, 40))
        t = h.trader(at(9, 41))
        t.ledger.append('place_unknown', intents=[{'ticker': 'RUN', 'purpose': 'exit', 'client_order_id': 'X1'}],
                        version=1, error='timeout')
        err = BrokerError('place: ReadTimeout')
        with mock.patch.object(t, '_protect') as protect:
            t.settings.exit_protect_after = 1
            t._pair_failed('RUN', 10, 9.2, 9.5, 1, err, {})
            protect.assert_not_called()
        self.assertEqual(len(self.recs('exit_protect_deferred')), 1)
        t = h.trader(at(9, 57))                             # 16 min later: no longer deferred
        with mock.patch.object(t, '_protect') as protect:
            t._pair_failed('RUN', 10, 9.2, 9.5, 1, err, {})
            protect.assert_called_once()


class CoveringBroker(DryRunBroker):
    """A broker whose exit sells refuse to end on a cancel (the cancel 'takes' but the order keeps working)."""

    def cancel(self, client_order_id):
        o = self.orders.get(client_order_id)
        if o and o['side'] == 'SELL':
            self.calls.append(('cancel', client_order_id))
            return {'client_order_id': client_order_id}
        return super().cancel(client_order_id)


class FlattenTests(unittest.TestCase):
    def setUp(self):
        self.h = Harness()
        self.alerts = []

    def tearDown(self):
        self.h.close()

    def held(self):
        self.h.cycle(at(9, 40))
        self.h.cycle(at(9, 45), Intraday_Last=9.7)
        self.assertIn('RUN', self.h.state().held())
        self.assertTrue(self.h.state().open_orders('RUN', 'exit'))

    def trader(self, when):
        return self.h.trader(when, alert=lambda m, s, x: self.alerts.append(s))

    def test_a_covered_ticker_is_never_sold_twice_and_the_flatten_is_incomplete(self):
        self.h.broker = CoveringBroker()
        self.held()
        t = self.trader(at(15, 55))
        slept = []
        t.sleep = slept.append
        out = t.flatten()
        self.assertTrue(t.flatten_incomplete)
        self.assertIn('nothing held', out)
        [fl] = [r for r in t.ledger.records if r['event'] == 'flattened']
        self.assertEqual(fl['exit_still_working'], ['RUN'])
        self.assertFalse(t.ledger.state().open_orders('RUN', 'flatten'))     # no flatten sell beside the exit
        self.assertGreaterEqual(sum(slept), 20)                              # 20 s of re-cancels
        self.assertIn('OSA dry_run: flatten incomplete', self.alerts)

    def test_a_cancel_error_never_stops_the_flatten(self):
        self.held()
        real = self.h.broker.cancel
        calls = []

        def cancel(cid):
            calls.append(cid)
            if len(calls) == 1:
                raise BrokerError('cancel: order not found', 404, 'ORDER_NOT_FOUND')
            return real(cid)
        self.h.broker.cancel = cancel
        t = self.trader(at(15, 55))
        out = t.flatten()
        self.assertIn('RUN', out)
        self.assertFalse(t.flatten_incomplete)

    def test_unknown_broker_positions_are_named_once_and_never_sold(self):
        self.held()
        positions = self.h.broker.positions
        self.h.broker.positions = lambda: {**positions(), 'ZZZ': 100}
        t = self.trader(at(15, 55))
        t._carry_check('after the flatten') if t.settings.carry_alarm else t._unknown_positions(
            t.ledger.state(), t.broker.positions(), 'after the flatten')
        t._unknown_positions(t.ledger.state(), t.broker.positions(), 'again')
        lines = [r for r in t.ledger.records if r['event'] == 'unknown_broker_positions']
        self.assertEqual(len(lines), 1)
        self.assertEqual(lines[0]['positions'], {'ZZZ': {'broker': 100.0, 'ledger': 0.0}})
        self.assertNotIn('ZZZ', json.dumps([r for r in t.ledger.records if r['event'] == 'placed']))


class KillTests(unittest.TestCase):
    def setUp(self):
        self.h = Harness()

    def tearDown(self):
        self.h.close()

    def test_a_kill_tripped_elsewhere_cancels_the_working_entry_buys(self):
        self.h.cycle(at(9, 40))
        self.assertTrue(self.h.state().open_orders(purpose='entry'))
        risk.KillSwitch(self.h.paths.kill_file, env={}).trip('by hand', at(9, 42))    # another process
        out = self.h.cycle(at(9, 45))
        self.assertIn('kill switch', out)
        self.assertEqual(self.h.state().open_orders(purpose='entry'), [])

    def test_any_main_kill_trip_stops_the_news_book(self):
        t = self.h.trader(at(9, 40))
        self.assertTrue(t._news_open())
        t.kill.trip('daily loss', at(9, 40), risk.DAILY_LOSS)
        self.assertFalse(t._news_open())


class ErrorIsolationTests(unittest.TestCase):
    def setUp(self):
        self.h = Harness()

    def tearDown(self):
        self.h.close()

    def test_a_non_broker_error_stays_with_its_ticker(self):
        t = self.h.trader(at(9, 40))

        def bug():
            raise KeyError('Sell_Target_1')
        self.assertFalse(t._guard('RUN', bug))
        self.assertTrue(t._guard('GO', lambda: None))

    def test_a_ledger_write_failure_ends_the_run(self):
        t = self.h.trader(at(9, 40))
        with mock.patch('builtins.open', side_effect=OSError(28, 'No space left on device')):
            with self.assertRaises(LedgerWriteError):
                t._guard('RUN', t.ledger.append, 'test_line')
        self.assertFalse(issubclass(LedgerWriteError, Exception))       # never caught by an 'except Exception'

    def test_one_order_lookup_error_never_stops_the_sync(self):
        self.h.write([plan_row(Entry_Style='Scale in')])
        self.h.cycle(at(9, 40))
        self.assertGreater(len(self.h.state().open_orders()), 1)
        real = self.h.broker.order
        asked = []

        def order(cid):
            asked.append(cid)
            if len(asked) == 1:
                raise BrokerError('order detail: 503', 503, '')
            return real(cid)
        self.h.broker.order = order
        t = self.h.trader(at(9, 41))
        t._sync()
        self.assertEqual(len(asked), len(t.ledger.state().open_orders()))      # every order still asked
        self.assertTrue([r for r in t.ledger.records if r['event'] == 'error' and r.get('status') == 503])


class HumanCommandTests(unittest.TestCase):
    def test_a_command_that_is_not_an_object_moves_to_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = human.human_dir(Path(tmp)) / 'commands'
            folder.mkdir(parents=True)
            (folder / 'a.json').write_text('[1, 2]')
            (folder / 'b.json').write_text(json.dumps({'id': 'b', 'action': 'sell_now', 'ticker': 'run'}))
            out = human.pending_commands(Path(tmp), set())
            self.assertEqual([c.ticker for c in out], ['RUN'])
            self.assertTrue((folder / 'rejected' / 'a.json').exists())
            self.assertFalse((folder / 'a.json').exists())


class CalendarTests(unittest.TestCase):
    def test_virtual_broker_uses_the_early_close(self):
        self.assertEqual(virtual.close_of(EARLY), datetime.time(13, 0))
        self.assertEqual(virtual.ext_end_of(EARLY), datetime.time(17, 0))
        placed = datetime.datetime.combine(EARLY, datetime.time(10, 0))
        self.assertEqual(virtual.session_end(placed, 'CORE').time(), datetime.time(13, 0))
        self.assertEqual(virtual.session_end(placed, 'ALL').time(), datetime.time(17, 0))
        self.assertFalse(virtual.in_core(datetime.datetime.combine(EARLY, datetime.time(13, 30))))
        self.assertTrue(virtual.in_core(datetime.datetime.combine(DAY, datetime.time(13, 30))))
        self.assertEqual(virtual.phase_end(datetime.datetime.combine(EARLY, datetime.time(14, 0))).time(),
                         datetime.time(17, 0))

    def test_replay_flattens_at_close_and_extended_end_less_5(self):
        self.assertEqual(replay.flatten_times(EARLY), (datetime.time(12, 55), datetime.time(16, 55)))
        self.assertEqual(replay.flatten_times(DAY), (datetime.time(15, 55), datetime.time(19, 55)))
        self.assertEqual(replay.cycle_times(EARLY)[-1].time().replace(second=0), datetime.time(16, 55))
        self.assertEqual(replay.cycle_times(DAY)[-1].time().replace(second=0), datetime.time(19, 55))

    def test_agbrf_skips_market_holidays(self):
        days = agbrf.trading_days(datetime.date(2026, 11, 23), datetime.date(2026, 11, 27))
        self.assertEqual(len(days), 4)                                  # Thanksgiving 11/26 is no trading day
        self.assertNotIn(datetime.date(2026, 11, 26), days)


class ConeOriginAgeTests(unittest.TestCase):
    def test_an_old_origin_bar_is_no_cone(self):
        import dataclasses
        s = dataclasses.replace(TradeSettings(), cone_mode='on', cone_max_age_min=0)
        now = datetime.datetime(2026, 11, 20, 11, 30)
        doc = {'stamp': '2026-11-20 11:29', 'day': '2026-11-20', 'picks': []}
        pick = {'ticker': 'RUN', 'origin_time': '2026-11-20 10:00', 'levels': {}}
        with mock.patch.object(cone_gate, '_stale', return_value=''), \
                mock.patch.object(cone_gate, '_pick', return_value=pick):
            d = cone_gate.decide(doc, 'RUN', plan_row(), 9.8, s, now, '2026-11-20', 'regular')
            self.assertEqual(d.action, cone_gate.NO_CONE)
            self.assertIn("origin bar (10:00) is over 60 min old", d.reason)
            pick['origin_time'] = '2026-11-20 11:00'
            d = cone_gate.decide(doc, 'RUN', plan_row(), 9.8, s, now, '2026-11-20', 'regular')
            self.assertNotIn('origin bar', d.reason)
        self.assertEqual(TradeSettings().cone_max_origin_age_min, 60.0)


class CliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data = Path(self.tmp.name)
        isolate_data_root(self, self.data)
        plan = self.data / 'screeners' / 'sip' / 'reports'
        plan.mkdir(parents=True)
        import pandas as pd
        pd.DataFrame([plan_row()]).to_csv(plan / 'sip_daytrade_top10.csv', index=False)

    def tearDown(self):
        self.tmp.cleanup()

    def run_cli(self, *argv, env=None, when=at(9, 40), **kw):
        out = io.StringIO()
        with redirect_stdout(out):
            code = cli.main([*argv, '--data-dir', str(self.data), '--log-level', 'ERROR'],
                            env=env if env is not None else {}, clock=lambda: when, **kw)
        return code, out.getvalue()

    def test_trading_disabled_never_blocks_a_flatten(self):
        check_mode('paper', {'OSA_TRADING_DISABLED': '1'}, read_only=True, allow_disabled=True)
        with self.assertRaises(TradeConfigError):
            check_mode('paper', {'OSA_TRADING_DISABLED': '1'})
        with self.assertRaises(TradeConfigError):       # the live gates stay for a flatten
            check_mode('live', {'OSA_TRADING_DISABLED': '1'}, allow_disabled=True)
        code, out = self.run_cli('flatten', '--mode', 'dry_run', env={'OSA_TRADING_DISABLED': '1'},
                                 bars_loader=lambda s: None, when=at(15, 55))
        self.assertEqual(code, 0, out)
        self.assertIn('flatten', out)

    def test_an_incomplete_flatten_exits_3(self):
        def flatten(trader, reason='end of day'):
            trader.flatten_incomplete = True
            return 'flatten (end of day): nothing held'
        with mock.patch.object(cli.Trader, 'flatten', autospec=True, side_effect=flatten):
            code, out = self.run_cli('flatten', '--mode', 'dry_run', bars_loader=lambda s: None, when=at(15, 55))
        self.assertEqual(code, cli.FLATTEN_INCOMPLETE_RC, out)

    def test_a_kill_trips_its_file_before_waiting_for_the_lock(self):
        tp = cli.TradePaths(self.data, 'webull')
        tp.create('dry_run')
        import fcntl
        with open(tp.lock_file('dry_run'), 'w') as held:
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)            # a running cycle holds the lock
            with mock.patch.object(cli, 'LOCK_WAIT_SEC', 1.0), mock.patch.object(cli, '_sleep', lambda s: None):
                code, out = self.run_cli('kill', '--mode', 'dry_run', '--reason', 'by hand')
        self.assertEqual(code, 2)
        self.assertIn('the kill switch is tripped, orders not cancelled', out)
        self.assertTrue(tp.mode_kill_file('dry_run').exists())

    def test_a_cycle_error_never_skips_the_manual_and_short_traders(self):
        ran = []
        with mock.patch.object(cli.Trader, 'cycle', side_effect=ValueError('a bug')), \
                mock.patch.object(cli, 'manual_pass', side_effect=lambda *a, **k: ran.append('manual') or 'manual: ok'):
            code, out = self.run_cli('cycle', '--mode', 'dry_run', bars_loader=lambda s: None)
        self.assertEqual(code, 2)
        self.assertIn('ERROR: cycle: a bug', out)
        self.assertEqual(ran, ['manual'])

    def test_a_ledger_write_failure_exits_2(self):
        with mock.patch.object(cli.Trader, 'cycle', side_effect=LedgerWriteError('ledger x: write failed (placed)')):
            code, out = self.run_cli('cycle', '--mode', 'dry_run', bars_loader=lambda s: None)
        self.assertEqual(code, 2)
        self.assertIn('write failed', out)


class FakeRes:
    def __init__(self, status, body=None, text=None):
        self.status_code, self._body = status, body
        self.text = text if text is not None else ('' if body is None else json.dumps(body))
        self.headers = {}

    def json(self):
        if self._body is None:
            raise ValueError('no JSON')
        return self._body


class WebullRuleTests(unittest.TestCase):
    def broker(self):
        from osa_sip.broker.apis import webull
        return webull.WebullBroker(webull.Credentials('k', 's', account_id='ACC1'), 'paper', client=object())

    def test_an_empty_200_is_infra(self):
        b = self.broker()
        with self.assertRaises(BrokerError) as cm:
            b._call_once('positions', lambda: FakeRes(200, None, ''))
        self.assertEqual(cm.exception.error_class, INFRA)
        self.assertIn('an empty body', str(cm.exception))
        with self.assertRaises(BrokerError) as cm:
            b._call_once('positions', lambda: FakeRes(200, None, '<html>proxy</html>'))
        self.assertIn('not JSON', str(cm.exception))

    def test_a_2xx_that_is_not_200_on_a_write_is_infra(self):
        b = self.broker()
        with self.assertRaises(BrokerError) as cm:
            b._call_once('place', lambda: FakeRes(202, {'error_code': 'ORDER_PENDING', 'message': 'accepted'}))
        self.assertEqual((cm.exception.error_class, cm.exception.code), (INFRA, ''))
        with self.assertRaises(BrokerError) as cm:          # a read keeps the code
            b._call_once('positions', lambda: FakeRes(202, {'error_code': 'ORDER_X', 'message': 'x'}))
        self.assertEqual(cm.exception.code, 'ORDER_X')

    def test_replace_refuses_zero_and_non_finite(self):
        b = self.broker()
        for kw in ({'limit_price': 0}, {'stop_price': float('nan')}, {'quantity': float('inf')}):
            with self.assertRaises(BrokerError):
                b.replace('C1', **kw)

    def test_the_token_lock(self):
        from osa_sip.broker.apis import webull
        with tempfile.TemporaryDirectory() as tmp:
            with webull._token_lock(tmp):
                mode = stat.S_IMODE(os.stat(Path(tmp) / 'token.lock').st_mode)
                self.assertEqual(mode, 0o600)
                with mock.patch.object(webull, 'TOKEN_LOCK_WAIT_SEC', 0.0):
                    with self.assertRaises(BrokerError) as cm:
                        with webull._token_lock(tmp):
                            pass
                self.assertIn('token.lock held', str(cm.exception))

    def test_rejected_and_expired_are_final_on_a_refused_cancel(self):
        from osa_sip.broker.base import CANCEL_FINAL_STATUSES
        self.assertIn('REJECTED', CANCEL_FINAL_STATUSES)
        self.assertIn('EXPIRED', CANCEL_FINAL_STATUSES)


class RegistryTests(unittest.TestCase):
    def test_the_broker_names_are_prods(self):
        from osa_sip.broker import apis
        from osa_sip.cores import registry
        self.assertEqual(apis.API_NAMES, ('webull', 'alpaca', 'ibkr', 'tradier', 'schwab', 'tradestation', 'public',
                                          'etrade'))
        for name in ('public', 'ibkr', 'etrade'):
            self.assertFalse(apis.implemented(name))
        for name in ('schwab', 'tradestation'):         # PROD's C++ OAuth brokers, ported 11/21
            self.assertTrue(apis.implemented(name))
        self.assertTrue(registry.BROKER_ENV_RE.match('TRADESTATION_PAPER_KEY'))
        self.assertTrue(registry.BROKER_ENV_RE.match('ETRADE_LIVE_KEY'))


class TraderManagerFlattenTests(unittest.TestCase):
    """trader_manager.py: the flatten retry + alert, the pre-emption of a running cycle, the paused flatten, the
    flatten_started marker, and the gate refusal / missed window alerts (PROD trader_manager.cpp 11/20)."""

    def setUp(self):
        import test_trader_manager as ttm
        self.ttm, self.tm = ttm, ttm.tm
        self.h = ttm.Harness()
        self.alerts = []
        self.h.mgr.alert = lambda mode, subject, text: self.alerts.append(subject)
        self.rcs = []                           # the exit codes the next flattens end with
        real = self.h.mgr.launcher

        def launcher(argv, out):
            p = real(argv, out)
            if argv[1] == 'flatten' and self.rcs:
                p.rc = self.rcs.pop(0)
            return p
        self.h.mgr.launcher = launcher

    def tearDown(self):
        self.h.close()

    def tick_until(self, until, every=1.0):
        while self.h.now < until:
            self.h.mgr.tick(self.h.now)
            self.h.now += every

    def flattens(self):
        return [t for t, k in self.h.kinds('flatten')]

    def test_a_failed_flatten_alerts_and_runs_again_twice_at_most(self):
        T = self.ttm.T
        self.rcs = [3, 3, 3]                    # incomplete three times
        self.h.now = T('15:54:30')
        self.tick_until(T('16:01:00'))
        self.assertEqual(len(self.flattens()), 3)                       # the first run and 2 more
        self.assertEqual(len([a for a in self.alerts if 'the flatten at 15:55:00 ended exit 3' in a]), 3)

    def test_a_flatten_that_ends_ok_is_not_run_again(self):
        T = self.ttm.T
        self.rcs = [3, 0]
        self.h.now = T('15:54:30')
        self.tick_until(T('16:01:00'))
        self.assertEqual(len(self.flattens()), 2)

    def test_a_due_flatten_stops_a_stuck_cycle_two_minutes_into_its_slot(self):
        T = self.ttm.T
        self.h.runs = None                      # the cycle never ends by itself
        self.h.mgr.config['timeouts'] = dict(self.h.mgr.config['timeouts'], cycle=1000)   # stuck, not timed out
        self.h.now = T('15:50:00')
        self.tick_until(T('15:50:05'))
        [cycle] = [p for p in self.h.procs]
        self.h.runs = 1.0
        self.tick_until(T('15:56:59'))
        self.assertEqual(cycle.signals, [])                             # not before 2 min into the slot
        self.tick_until(T('15:57:30'))
        self.assertTrue(cycle.signals)
        self.assertTrue(self.flattens())

    def test_a_flatten_runs_while_paused(self):
        T = self.ttm.T
        self.h.mgr.paused = True
        self.h.now = T('15:50:00')
        self.tick_until(T('15:56:00'))
        self.assertEqual([k for _, k in self.h.kinds()], ['flatten'])  # no cycles, the flatten still

    def test_the_flatten_marker_keeps_a_restarted_manager_from_a_second_flatten(self):
        T = self.ttm.T
        self.h.now = T('15:55:00')
        self.h.mgr.launch(self.h.now, 'flatten', 'flatten at 15:55:00', T('15:55:00'))
        mark = json.loads(Path(self.h.mgr.flatten_mark_path()).read_text())
        self.assertEqual(mark['slot'], T('15:55:00'))
        # a flatten that still runs (here: this test process, its own pid and start time) blocks the slot
        mark.update(pid=os.getpid(), proc_start=self.tm.proc_start(os.getpid()))
        Path(self.h.mgr.flatten_mark_path()).write_text(json.dumps(mark))
        os.unlink(self.h.files.history) if os.path.exists(self.h.files.history) else None
        mgr = self.tm.TraderManager(self.h.files, 'paper', repo=self.h.tmp.name, log_dir=self.h.mgr.log_dir,
                                    data=self.h.data, clock=lambda: T('15:55:30'), launcher=self.h.mgr.launcher)
        self.assertIn(T('15:55:00'), mgr.done_flatten)
        mark['proc_start'] = -5                 # a reused pid is not it: the slot may run again
        Path(self.h.mgr.flatten_mark_path()).write_text(json.dumps(mark))
        mgr = self.tm.TraderManager(self.h.files, 'paper', repo=self.h.tmp.name, log_dir=self.h.mgr.log_dir,
                                    data=self.h.data, clock=lambda: T('15:55:30'), launcher=self.h.mgr.launcher)
        self.assertNotIn(T('15:55:00'), mgr.done_flatten)

    def test_a_refused_and_a_missed_flatten_each_alert_once(self):
        T = self.ttm.T
        self.h.mgr.gate_allows = lambda now: False
        self.h.now = T('15:54:30')
        self.tick_until(T('16:01:30'))
        self.assertEqual(self.flattens(), [])
        self.assertEqual(len([a for a in self.alerts if 'node gate refuses' in a]), 1)
        self.assertEqual(len([a for a in self.alerts if 'did not run in its window' in a]), 1)


if __name__ == '__main__':
    unittest.main()
