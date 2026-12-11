# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Offline tests of the SIP trader (osa_sip/broker): python3 -m unittest tests.test_broker (from python/osa_sip)
No network and no Webull SDK: the dry-run broker and a fake SDK client stand in for Webull.
"""

from __future__ import annotations

import dataclasses
import datetime
import io
import json
import logging
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

import pandas as pd  # noqa: E402

from osa_sip.broker import agbrf, cli, conditions, planner, report, risk, strategy  # noqa: E402
from osa_sip.broker import settings as trade_settings  # noqa: E402
from osa_sip.broker import live_switch  # noqa: E402
from osa_sip.broker.ledger import Ledger  # noqa: E402
from osa_sip.broker.settings import (Credentials, TradeConfigError, TradePaths, TradeSettings,  # noqa: E402
                                     check_mode, credentials_from_env)
from osa_sip.broker.trader import Trader  # noqa: E402
from osa_sip.broker.webull_client import (BrokerError, DryRunBroker, RedactFilter, WebullBroker,  # noqa: E402
                                          find_order, parse_account_type, parse_positions, parse_settled_cash,
                                          preview_orders)

DAY = datetime.date(2026, 10, 21)       # a Wednesday
# The small v1 limits the order flow tests were written for (the defaults are now sized for $10k and AGBRF)
V1 = dict(max_position_dollars=500.0, max_risk_per_trade=50.0, max_total_exposure=1500.0, max_daily_loss=100.0,
          tech_gate=False,             # the gate has its own tests (test_techcheck.py)
          price_tier_max=0.0)          # the price tier has its own tests (test_explosive_runner.py)


def v1_settings(**over) -> TradeSettings:
    return TradeSettings(**{**V1, **over})


def at(hh: int, mm: int) -> datetime.datetime:
    return datetime.datetime.combine(DAY, datetime.time(hh, mm))


def plan_row(**over) -> dict:
    row = {'DT_Rank': 1, 'Session_Day': str(DAY), 'Ticker': 'RUN', 'Day_Trade_Score': 70.0,
           'Reference_Price': 10.0, 'Close': 10.0, 'Entry_Style': 'Full size', 'Buy_Start': 9.8,
           'Add_Price': 9.5, 'Stop_Exit': 9.2, 'Sell_Target_1': 10.4, 'Sell_Target_2': 10.8,
           'Reward_Risk': 2.0, 'Direction': 'Bullish', 'Intraday_Trend': 'Sideways', 'Selloff_Type': 'n/a',
           'Peak_Broken': False, 'Entry_State': 'Wait', 'Intraday_Last': 10.0, 'ATR_14': 0.5}
    row.update(over)
    return row


class EnvKill(risk.KillSwitch):
    def __init__(self, path):
        super().__init__(path, env={})


class Harness:
    """A temp data dir, a plan file, the dry-run broker and a trader per cycle (like cron)."""

    def __init__(self, rows=None, settings=None):
        self.tmp = tempfile.TemporaryDirectory()
        self.paths = TradePaths(Path(self.tmp.name))
        # The trader's ETF guard (etf_policy.trader_exclusion) reads its name sources from $OSA_DATA, else
        # ~/osa_data: the live profile table and nightly asset names name test tickers (AAA, BBB) as real ETFs.
        # Point it at this temp dir, so a test sees only the files it writes.
        self._env = mock.patch.dict(os.environ, {'OSA_DATA': self.tmp.name})
        self._env.start()
        for name in ('OSA_CORE_MAIN_DATA', 'OSAdata'):
            os.environ.pop(name, None)
        _etf_cache_clear()
        self.plan = Path(self.tmp.name) / 'plan.csv'
        self.settings = settings or v1_settings()
        self.broker = DryRunBroker(10000.0)
        self.write(rows or [plan_row()])

    def write(self, rows):
        pd.DataFrame(rows).to_csv(self.plan, index=False)

    def trader(self, when, **kw) -> Trader:
        return Trader('dry_run', self.settings, self.paths, self.broker, self.plan, clock=lambda: when,
                      kill=EnvKill(self.paths.kill_file), sleep=lambda s: None, **kw)

    def cycle(self, when, **row) -> str:
        if row:
            self.write([plan_row(**row)])
        return self.trader(when).cycle()

    def state(self, when=None):
        return self.trader(when or at(10, 0)).ledger.state()

    def close(self):
        self._env.stop()
        _etf_cache_clear()
        self.tmp.cleanup()


def _etf_cache_clear():
    from osa_sip import etf_policy
    etf_policy._TRADER_CACHE.clear()


# The plan tickers the CLI tests trade, as a saved Finviz profile table names them (etf_policy.profile_info)
PROFILE_NAMES = {'RUN': ('Sunrun Inc', 'Solar'), 'GO': ('Grocery Outlet Holding Corp', 'Grocery Stores')}


def isolate_data_root(case: unittest.TestCase, data: Path) -> None:
    """The CLI tests' own data root for the ETF guard. cli.main loads the profile without etf_unnamed_refuse in it,
    so the guard fails closed (etf_policy.trader_exclusion): a plan row with no Company is refused unless the newest
    Finviz profile table under $OSA_DATA (else ~/osa_data) names it. Without this the tests read the LIVE table and
    entered RUN only while the newest live file named it (11/10 08:44: 'expect an entry' failed in pre-market, the
    suite passed after hours). OSA_DATA is pointed at the test's data dir, with a table naming the plan tickers."""
    env = mock.patch.dict(os.environ, {'OSA_DATA': str(data)})
    env.start()
    case.addCleanup(env.stop)
    for name in ('OSA_CORE_MAIN_DATA', 'OSAdata'):
        os.environ.pop(name, None)          # restored by the patch's stop
    _etf_cache_clear()
    case.addCleanup(_etf_cache_clear)
    table = Path(data) / 'var' / 'stock_market_data' / 'finvizelite_profile_stock_table_20261021_040000_0.csv'
    table.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame([{'Ticker': t, 'Company': c, 'Sector': '', 'Industry': i} for t, (c, i) in PROFILE_NAMES.items()]
                 ).to_csv(table, index=False)


class StrategyTests(unittest.TestCase):
    def test_entry_modes(self):
        self.assertEqual(strategy.entry_mode(plan_row()), strategy.FULL)
        self.assertEqual(strategy.entry_mode(plan_row(Entry_Style='Scale in')), strategy.SCALE_IN)
        self.assertEqual(strategy.entry_mode(plan_row(Intraday_Trend='Bearish')), strategy.BOTTOM)
        self.assertEqual(strategy.entry_mode(plan_row(Selloff_Type='Exhausted')), strategy.BOTTOM)
        self.assertEqual(strategy.entry_mode(plan_row(Selloff_Type='Bounce likely', Intraday_Trend='Bearish')),
                         strategy.SCALE_IN)
        self.assertEqual(strategy.entry_mode(plan_row(Selloff_Type='Holding', Higher_Low=True)), strategy.SCALE_IN)

    def test_exit_modes(self):
        self.assertEqual(strategy.exit_mode(plan_row()), strategy.SPLIT)
        self.assertEqual(strategy.exit_mode(plan_row(Reward_Risk=1.0)), strategy.TARGET1)
        self.assertEqual(strategy.exit_mode(plan_row(Peak_Broken='True')), strategy.TARGET1)
        self.assertEqual(strategy.exit_mode(plan_row(Direction='Neutral')), strategy.TARGET1)
        self.assertEqual(strategy.exit_mode(plan_row(Intraday_Trend='Bearish')), strategy.TARGET1)
        self.assertTrue(strategy.weakened(plan_row(Selloff_Type='Exhausted')))
        self.assertFalse(strategy.weakened(plan_row(Peak_Broken=float('nan'))))

    def test_buy_levels_and_bottom(self):
        row = plan_row()
        self.assertEqual(strategy.buy_levels(row, strategy.FULL), [9.8])
        self.assertEqual(strategy.buy_levels(row, strategy.BOTTOM), [9.5])
        self.assertEqual(strategy.buy_levels(row, strategy.SCALE_IN), [9.8, 9.5, 9.35])
        self.assertFalse(strategy.bottom_confirmed(plan_row(Intraday_Last=9.4, Intraday_Trend='Bearish')))
        self.assertTrue(strategy.bottom_confirmed(plan_row(Intraday_Last=9.4, Selloff_Type='Bounce likely')))
        self.assertFalse(strategy.bottom_confirmed(plan_row(Intraday_Last=9.1, Selloff_Type='Bounce likely')))

    def test_higher_low(self):
        bars = pd.DataFrame({'Low': [10.0, 9.8, 9.9]})
        self.assertTrue(strategy.higher_low(bars))
        self.assertFalse(strategy.higher_low(pd.DataFrame({'Low': [10.0, 9.8, 9.7]})))


class PlannerTests(unittest.TestCase):
    def setUp(self):                    # the ETF guard in planner.eligible reads $OSA_DATA (not the live data)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        isolate_data_root(self, Path(tmp.name))

    def test_client_order_id(self):
        cid = planner.client_order_id(DAY, 'BRK.B', 'x1v12t')
        self.assertEqual(cid, 'osa261021BRKBx1v12t')
        self.assertEqual(cid, planner.client_order_id(DAY, 'BRK.B', 'x1v12t'))
        self.assertLessEqual(len(planner.client_order_id(DAY, 'A' * 30, 'b1')), 32)

    def test_sizing_full_and_scale_in(self):
        s = v1_settings()
        full = planner.entry_intents(plan_row(), strategy.FULL, s, DAY)
        self.assertEqual([(i.leg, i.quantity, i.limit_price) for i in full], [('b1', 51, 9.8)])   # 500 / 9.8
        scale = planner.entry_intents(plan_row(), strategy.SCALE_IN, s, DAY)
        self.assertEqual([i.quantity for i in scale], [18, 17, 17])                                # 52 split
        risk_at_stop = sum(i.quantity * (i.limit_price - 9.2) for i in scale)
        self.assertLessEqual(risk_at_stop, s.max_risk_per_trade)
        order = full[0].to_webull()
        self.assertEqual((order['side'], order['order_type'], order['limit_price'], order['quantity'],
                          order['time_in_force'], order['support_trading_session']),
                         ('BUY', 'LIMIT', '9.80', '51', 'DAY', 'CORE'))

    def test_exit_pairs(self):
        split = planner.exit_intents('RUN', 51, plan_row(), strategy.SPLIT, DAY)
        self.assertEqual([(i.leg, i.order_type, i.quantity) for i in split],
                         [('x1t', 'LIMIT', 26), ('x1s', 'STOP_LOSS', 26), ('x2t', 'LIMIT', 25), ('x2s', 'STOP_LOSS', 25)])
        self.assertTrue(all(i.combo_type == 'OCO' for i in split))
        self.assertEqual(split[0].combo_id, split[1].combo_id)
        one = planner.exit_intents('RUN', 1, plan_row(), strategy.SPLIT, DAY)
        self.assertEqual([(i.leg, i.quantity) for i in one], [('x1t', 1), ('x1s', 1)])

    def test_eligible(self):
        s = TradeSettings(symbol_denylist=['RUN'])
        self.assertIn('deny', planner.eligible(plan_row(), s))
        self.assertIn('score', planner.eligible(plan_row(Day_Trade_Score=40), TradeSettings()))
        self.assertIn('bearish', planner.eligible(plan_row(Direction='Bearish'), TradeSettings()))
        self.assertEqual(planner.eligible(plan_row(), TradeSettings()), '')
        # a pre-market / after-hours list row is held to the session score minimum, not the day score's
        self.assertEqual(planner.eligible(plan_row(Day_Trade_Score=40, Session_Phase='pre'), TradeSettings()), '')
        self.assertIn('session score', planner.eligible(plan_row(Day_Trade_Score=30, Session_Phase='post'),
                                                        TradeSettings()))
        self.assertIn('day trade score', planner.eligible(plan_row(Day_Trade_Score=40, Session_Phase='regular'),
                                                          TradeSettings()))


class SettingsTests(unittest.TestCase):
    def test_settings_file_refuses_secrets_and_unknown_keys(self):
        with tempfile.TemporaryDirectory() as tmp:
            f = Path(tmp) / 's.json'
            f.write_text(json.dumps({'app_secret': 'x'}))
            with self.assertRaises(TradeConfigError):
                TradeSettings.load(f)
            f.write_text(json.dumps({'max_position_dolars': 1}))
            with self.assertRaises(TradeConfigError):           # strict (live, the settings window's saves)
                TradeSettings.load(f, strict=True)
            with self.assertLogs('osa_sip.broker', 'WARNING'):    # else a warning, and the key ignored (11/03)
                self.assertEqual(TradeSettings.load(f).max_position_dollars, TradeSettings().max_position_dollars)
            f.write_text(json.dumps({'max_position_dollars': 100, 'symbol_denylist': ['gme']}))
            s = TradeSettings.load(f)
            self.assertEqual((s.max_position_dollars, s.symbol_denylist), (100, ['GME']))

    def test_modes(self):
        check_mode('paper', {})
        with self.assertRaises(TradeConfigError):
            check_mode('live', {'OSA_WEBULL_LIVE': 'yes'})          # not enabled in this version
        with self.assertRaises(TradeConfigError):
            check_mode('paper', {'OSA_TRADING_DISABLED': '1'})

    def test_credentials_from_env_only(self):
        paths = TradePaths(Path('/tmp/osa'))
        with self.assertRaises(TradeConfigError):
            credentials_from_env('paper', paths, {})
        creds = credentials_from_env('paper', paths, {'WEBULL_PAPER_APP_KEY': 'k' * 8,
                                                      'WEBULL_PAPER_APP_SECRET': 's' * 8})
        self.assertEqual(creds.host, 'api.sandbox.webull.com')
        self.assertTrue(creds.token_dir.endswith('trading/webull/paper/token'))
        self.assertNotIn('kkkkkkkk', repr(creds))
        self.assertNotIn('ssssssss', repr(creds))


class RiskTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ledger = Ledger(Path(self.tmp.name) / 'l.jsonl', clock=lambda: at(10, 0))

    def tearDown(self):
        self.tmp.cleanup()

    def fill(self, ticker, side, qty, price, leg):
        intent = planner.OrderIntent(ticker, leg, side, 'LIMIT', qty, f"{ticker}{leg}", limit_price=price,
                                     purpose='entry' if side == 'BUY' else 'exit')
        self.ledger.append('placed', intent=intent.record())
        self.ledger.append('status', client_order_id=intent.client_order_id, status='FILLED',
                           filled_qty=qty, filled_price=price)

    def test_todays_proceeds_are_not_spendable(self):
        self.ledger.append('start_of_day', settled_cash=1000.0)
        self.fill('AAA', 'BUY', 50, 10.0, 'b1')
        self.fill('AAA', 'SELL', 50, 11.0, 'x1t')
        state = self.ledger.state()
        # the broker may already report the sale as cash; the ledger still only allows 1000 - 500
        self.assertAlmostEqual(risk.spendable_cash(state, 1050.0), 500.0)
        self.assertAlmostEqual(state.day_pnl(), 50.0)

    def test_check_entry_limits(self):
        self.ledger.append('start_of_day', settled_cash=600.0)
        state = self.ledger.state()
        s = v1_settings()
        intents = planner.entry_intents(plan_row(), strategy.FULL, s, DAY)
        self.assertEqual(risk.check_entry(intents, plan_row(), state, s, 600.0, {'RUN': 10.0}), [])
        self.assertTrue(risk.check_entry(intents, plan_row(), state, s, 100.0, {'RUN': 10.0}))   # settled cash
        self.assertTrue(risk.check_entry(intents, plan_row(), state, s, 600.0, {'RUN': 9.0}))    # limit drift
        self.assertTrue(risk.check_entry(intents, plan_row(), state, v1_settings(max_orders_per_day=0),
                                         600.0, {'RUN': 10.0}))

    def test_auto_trip(self):
        self.fill('AAA', 'BUY', 100, 10.0, 'b1')
        state = self.ledger.state()
        s = v1_settings()
        self.assertEqual(risk.auto_trip_reason(state, s, {'AAA': 9.5}, {'AAA': 100}), '')
        self.assertIn('daily loss', risk.auto_trip_reason(state, s, {'AAA': 8.9}, {'AAA': 100}))
        self.assertIn('mismatch', risk.auto_trip_reason(state, s, {'AAA': 10.0}, {'AAA': 40}))


class TraderFlowTests(unittest.TestCase):
    def setUp(self):
        self.h = Harness()

    def tearDown(self):
        self.h.close()

    def test_full_day_split_exit(self):
        h = self.h
        self.assertIn('entered RUN (full, 51 sh)', h.cycle(at(9, 40)))
        h.cycle(at(9, 45))                                        # re-run: no duplicate entry
        self.assertEqual(sum(1 for c in h.broker.calls if c[0] == 'place'), 1)
        h.cycle(at(9, 50), Intraday_Last=9.75)                    # buy fills, split exits placed
        st = h.state()
        self.assertEqual(st.held()['RUN'].shares, 51)
        self.assertEqual(st.exit_modes['RUN'], strategy.SPLIT)
        self.assertEqual(sorted(o['leg'] for o in st.open_orders('RUN', 'exit')), ['x1s', 'x1t', 'x2s', 'x2t'])
        h.cycle(at(10, 30), Intraday_Last=10.5)                   # Target 1 fills, stop moves to cost
        h.cycle(at(10, 35), Intraday_Last=10.5)
        st = h.state()
        self.assertEqual(st.held()['RUN'].shares, 25)
        stop = [o for o in st.open_orders('RUN', 'exit') if o['order_type'] == 'STOP_LOSS']
        self.assertEqual([o['stop_price'] for o in stop], [9.8])
        h.cycle(at(11, 0), Intraday_Last=10.9)                    # Target 2 fills
        st = h.state()
        self.assertEqual(st.held(), {})
        self.assertAlmostEqual(st.day_pnl(), 26 * 0.6 + 25 * 1.0, places=2)

    def test_exits_use_the_levels_the_entry_was_priced_from(self):
        """FTFT 10/28: refused at 11:25 (caps) on a list at 1.97, bought at 16:20 on a list at 2.86. Its
        exits must come from the list the buys were priced from, not the refusal's entry_mode record."""
        h = self.h
        full = h.settings
        h.settings = dataclasses.replace(full, max_open_positions=0)
        h.cycle(at(9, 40))                                        # entry mode chosen, then refused
        self.assertEqual(h.state().entry_modes['RUN'], strategy.FULL)
        self.assertEqual(h.state().open_orders(), [])
        h.settings = full
        higher = dict(Reference_Price=13.0, Close=13.0, Buy_Start=12.8, Add_Price=12.5, Stop_Exit=12.2,
                      Sell_Target_1=13.4, Sell_Target_2=13.8, Intraday_Last=13.0)
        self.assertIn('entered RUN', h.cycle(at(11, 0), **higher))
        h.cycle(at(11, 5), **{**higher, 'Intraday_Last': 12.75})  # buy fills, exits placed
        exits = {o['leg']: o for o in h.state().open_orders('RUN', 'exit')}
        self.assertEqual(exits['x1t']['limit_price'], 13.4)
        self.assertEqual(exits['x1s']['stop_price'], 12.2)

    def test_weak_uptrend_sells_all_at_target_1_and_downgrade(self):
        h = self.h
        h.cycle(at(9, 40))
        h.cycle(at(9, 45), Intraday_Last=9.7)
        self.assertEqual(h.state().exit_modes['RUN'], strategy.SPLIT)
        h.cycle(at(9, 50), Intraday_Last=9.9, Peak_Broken=True)  # weakens before Target 1
        st = h.state()
        self.assertEqual(st.exit_modes['RUN'], strategy.TARGET1)
        x2t = [o for o in st.open_orders('RUN', 'exit') if o['leg'] == 'x2t']
        self.assertEqual([o['limit_price'] for o in x2t], [10.4])

    def test_bottom_mode_waits_for_the_bottom(self):
        h = self.h
        self.assertIn('no new entries', h.cycle(at(9, 40), Intraday_Trend='Bearish', Intraday_Last=9.9))
        self.assertEqual(h.state().entry_modes['RUN'], strategy.BOTTOM)
        h.cycle(at(9, 45), Intraday_Trend='Bearish', Intraday_Last=9.45)          # still falling
        self.assertEqual(h.state().open_orders(), [])
        out = h.cycle(at(9, 50), Intraday_Trend='Bearish', Selloff_Type='Bounce likely', Intraday_Last=9.45)
        self.assertIn('RUN (bottom', out)
        self.assertEqual([(o['leg'], o['limit_price']) for o in h.state().open_orders()], [('b1', 9.5)])

    def test_stale_plan_and_window(self):
        h = self.h
        self.assertIn('no plan for today', h.cycle(at(9, 40), Session_Day='2026-10-20'))
        self.assertIn('outside the entry window', h.cycle(at(9, 31), Session_Day=str(DAY)))
        self.assertIn('weekend', h.trader(datetime.datetime(2026, 10, 24, 10, 0)).cycle())

    def test_unfilled_entries_cancelled_after_window(self):
        h = self.h
        h.cycle(at(9, 40))
        h.cycle(at(15, 35))                                         # entry_end 15:30
        self.assertEqual(h.state().open_orders(), [])

    def test_kill_switch(self):
        h = self.h
        h.trader(at(9, 39)).trip('test')
        self.assertIn('kill switch', h.cycle(at(9, 40)))
        self.assertEqual(h.state().open_orders(), [])
        self.assertIn('test', risk.KillSwitch(h.paths.kill_file).clear())
        self.assertIn('entered', h.cycle(at(9, 45)))

    def test_daily_loss_trips_kill_switch(self):
        h = self.h
        h.cycle(at(9, 40))
        h.cycle(at(9, 45), Intraday_Last=9.7)
        h.settings.max_daily_loss = 10
        h.cycle(at(9, 50), Intraday_Last=9.45)
        self.assertTrue(h.paths.kill_file.exists())

    def test_flatten_sells_only_our_shares(self):
        h = self.h
        h.cycle(at(9, 40))
        h.cycle(at(9, 45), Intraday_Last=9.7)
        out = h.trader(at(15, 55)).flatten()
        self.assertIn('RUN 51', out)
        h.trader(at(15, 56)).flatten()                             # market sell fills at last
        st = h.state()
        self.assertEqual(st.held(), {})
        self.assertEqual(st.open_orders(), [])

    def test_broker_errors_trip_after_limit(self):
        h = self.h

        class Failing(DryRunBroker):
            def settled_cash(self):
                raise BrokerError('down', 500, 'SYSTEM_ERROR')
        h.broker = Failing()
        h.settings.max_api_errors = 2
        h.cycle(at(9, 40))
        self.assertFalse(h.paths.kill_file.exists())
        h.cycle(at(9, 45))
        self.assertTrue(h.paths.kill_file.exists())



def pm_row(**over) -> dict:
    """A pre-market list row (daytrade.session_list) whose learned low window is 7:00-7:30 AM."""
    return plan_row(**{'Session_Phase': 'pre', 'PM_Timing_Days': 5, 'PM_Buy_Window': '7:00 AM–7:30 AM',
                       'AH_Timing_Days': 5, 'AH_Buy_Window': '5:00 PM–5:30 PM', **over})


class ExtendedHoursTests(unittest.TestCase):
    """Pre-market / after-hours trading (settings.extended_hours) from the session lists."""

    def setUp(self):
        self.h = Harness(settings=v1_settings(extended_hours=True))

    def tearDown(self):
        self.h.close()

    def write(self, phase, **row):
        path = self.h.paths.session_plan_file(phase)
        path.parent.mkdir(parents=True, exist_ok=True)
        pd.DataFrame([(pm_row if phase != 'regular' else plan_row)(**{'Session_Phase': phase, **row})]).to_csv(path, index=False)

    def cycle(self, when, phase=None, **row):
        if phase:
            self.write(phase, **row)
        return self.h.trader(when, session_plans=True).cycle()

    def test_off_by_default_and_quiet_outside_the_regular_session(self):
        h = Harness()
        try:
            self.assertFalse(TradeSettings().extended_hours)
            self.assertIn('before the regular session', h.cycle(at(5, 0)))
            self.assertIn('flattened', h.cycle(at(16, 30)) + h.cycle(at(16, 35)))
            self.assertIn('nothing held', h.cycle(at(16, 40)))
            self.assertEqual(h.broker.calls, [])
        finally:
            h.close()

    def test_premarket_entry_window_size_and_session(self):
        h = self.h
        self.assertIn('no new entries', self.cycle(at(6, 0), 'pre'))      # before its learned low window
        refused = [r for r in h.trader(at(6, 1)).ledger.records if r['event'] == 'refused']
        self.assertIn('outside its learned buy window', refused[-1]['reason'])
        out = self.cycle(at(7, 5), 'pre')
        self.assertIn('entered RUN (full, 25 sh)', out)                      # half of the regular 51
        (buy,) = h.state().open_orders('RUN', 'entry')
        self.assertEqual(buy['session'], 'ALL')
        self.assertEqual(h.broker.orders[buy['client_order_id']]['support_trading_session'], 'ALL')

    def test_ext_stop_widened_by_volatility_or_skipped(self):
        from osa_sip.broker.trader import ext_stop
        st = TradeSettings()
        tight = plan_row(Stop_Exit=9.65)                                     # 1.5 % under the 9.80 buy
        row, why = ext_stop(tight, st)
        self.assertEqual((row['Stop_Exit'], why), (9.51, ''))               # the 3 % floor
        row, why = ext_stop(plan_row(Stop_Exit=9.65, ATR_14=2.0), st)        # ATR 20 %: 0.3 x = 6 %
        self.assertEqual((row['Stop_Exit'], why), (9.21, ''))
        row, why = ext_stop(plan_row(Stop_Exit=9.65, Sell_Target_1=9.9), st)
        self.assertIn('reward / risk 0.34 under 0.5', why)                  # Target 1 can't pay for the room
        wide = plan_row()                                                    # 6 % stop: already roomy
        self.assertIs(ext_stop(wide, st)[0], wide)
        off = dataclasses.replace(st, ext_min_stop_pct=0.0, ext_stop_atr_mult=0.0)
        self.assertEqual(ext_stop(tight, off), (tight, ''))

    def test_ext_buy_time_limit_and_widened_levels(self):
        self.h.close()                  # ext_entry_ttl_min is 0 (off) by default since the 11/06 funnel audit
        self.h = h = Harness(settings=v1_settings(extended_hours=True, ext_entry_ttl_min=30))
        out = self.cycle(at(7, 5), 'pre', Stop_Exit=9.65)
        self.assertIn('entered RUN', out)
        levels = [r['levels'] for r in h.trader(at(7, 6)).ledger.records if r['event'] == 'entry_levels']
        self.assertEqual(levels[-1]['Stop_Exit'], 9.51)                      # exits watch the widened stop
        self.cycle(at(7, 30), 'pre', Stop_Exit=9.65)                         # 25 min: still working
        self.assertEqual(len(h.state().open_orders('RUN', 'entry')), 1)
        self.cycle(at(7, 35), 'pre', Stop_Exit=9.65)                         # 30 min: cancelled
        self.assertEqual(h.state().open_orders('RUN', 'entry'), [])
        reasons = [r['reason'] for r in h.trader(at(7, 36)).ledger.records if r['event'] == 'cancel_requested']
        self.assertIn('extended-hours buy still working after 30 min', reasons)
        self.cycle(at(7, 40), 'pre', Stop_Exit=9.65)                         # not entered again today
        self.assertEqual(sum(1 for c in h.broker.calls if c[0] == 'place'), 1)

    def test_premarket_needs_learned_trading_days(self):
        self.assertIn('no new entries', self.cycle(at(7, 5), 'pre', PM_Timing_Days=1))
        refused = [r for r in self.h.trader(at(7, 6)).ledger.records if r['event'] == 'refused']
        self.assertIn('days of pre-market trading', refused[-1]['reason'])

    def test_wrong_list_for_the_session_is_not_traded(self):
        self.write('pre', Session_Phase='post')
        self.assertIn('no plan for today', self.h.trader(at(7, 5), session_plans=True).cycle())

    def test_limit_exits_watched_stop_and_session_boundaries(self):
        h = self.h
        self.cycle(at(7, 5), 'pre')
        self.cycle(at(7, 10), 'pre', Intraday_Last=9.75)                    # buy fills: limit targets only
        exits = h.state().open_orders('RUN', 'exit')
        self.assertEqual(sorted((o['leg'], o['order_type'], o['session']) for o in exits),
                         [('x1t', 'LIMIT', 'ALL'), ('x2t', 'LIMIT', 'ALL')])
        self.cycle(at(9, 30), 'regular', Intraday_Last=9.9)                 # the open: target + stop pairs
        self.assertEqual(sorted(o['leg'] for o in h.state().open_orders('RUN', 'exit')), ['x1s', 'x1t', 'x2s', 'x2t'])
        self.cycle(at(16, 0), 'post', Intraday_Last=9.9)                    # the close: limit targets again
        exits = h.state().open_orders('RUN', 'exit')
        self.assertEqual(sorted(o['leg'] for o in exits), ['x1t', 'x2t'])
        self.assertTrue(all(o['order_type'] == 'LIMIT' for o in exits))
        self.cycle(at(16, 30), 'post', Intraday_Last=9.1)                    # under the 9.20 stop: watched stop
        (xs,) = h.state().open_orders('RUN', 'exit')
        self.assertEqual((xs['leg'], xs['order_type'], xs['limit_price']), ('xs', 'LIMIT', round(9.1 * 0.99, 2)))
        self.assertIn('ext_stop', [r['event'] for r in h.trader(at(16, 31)).ledger.records])
        h.broker.prices['RUN'] = 8.9                                          # gaps under the stop-out limit
        h.broker.orders[xs['client_order_id']]['limit_price'] = '9.01'
        self.cycle(at(16, 35), 'post', Intraday_Last=8.9)                    # re-priced under the last price
        self.assertEqual([o['limit_price'] for o in h.state().open_orders('RUN', 'exit')], [round(8.9 * 0.99, 2)])
        self.cycle(at(16, 40), 'post', Intraday_Last=8.9)                    # and filled
        self.assertEqual(h.state().held(), {})

    def test_stop_moves_to_cost_after_target_1_in_extended_hours(self):
        h = self.h
        self.cycle(at(7, 5), 'pre')
        self.cycle(at(7, 10), 'pre', Intraday_Last=9.75)
        self.cycle(at(7, 20), 'pre', Intraday_Last=10.5)                     # Target 1 fills
        self.cycle(at(7, 25), 'pre', Intraday_Last=10.5)
        st = h.state()
        self.assertEqual(st.stops['RUN'], 9.8)
        self.cycle(at(9, 30), 'regular', Intraday_Last=10.5)                 # the open's real stop keeps it
        stops = [o['stop_price'] for o in h.state().open_orders('RUN', 'exit') if o['order_type'] == 'STOP_LOSS']
        self.assertEqual(stops, [9.8])

    def test_flatten_gives_up_waiting_and_says_so(self):
        h = self.h
        self.cycle(at(17, 5), 'post')
        self.cycle(at(17, 10), 'post', Intraday_Last=9.75)
        h.broker.prices['RUN'] = 9.0                                         # under the flatten limit: no fill
        trader = h.trader(at(19, 55))
        slept = []
        trader.sleep = slept.append
        trader.bars_loader = lambda s: pd.DataFrame({'Close': [9.75]})       # the flatten limit from 9.75
        out = trader.scheduled_flatten()
        self.assertIn('not filled yet: RUN', out)
        self.assertEqual(sum(slept), h.settings.flatten_fill_wait)
        self.assertEqual(len(h.state().open_orders('RUN', 'flatten')), 1)

    def test_scheduled_flatten_and_limit_flatten_after_hours(self):
        h = self.h
        self.cycle(at(16, 5), 'post')                                        # nothing: before the 5 PM window
        self.cycle(at(17, 5), 'post')
        self.cycle(at(17, 10), 'post', Intraday_Last=9.75)
        self.assertIn('RUN', h.state().held())
        self.assertIn('not yet', h.trader(at(15, 55)).scheduled_flatten())   # the 15:55 line leaves it alone
        out = h.trader(at(19, 55)).scheduled_flatten()
        self.assertIn('RUN', out)
        (fl,) = [o for o in h.state().orders.values() if o['purpose'] == 'flatten']
        self.assertEqual((fl['order_type'], fl['session'], fl['limit_price']), ('LIMIT', 'ALL', round(9.75 * 0.98, 2)))
        # the flatten waits for its sell and records the fill: no cycle runs after 19:55 to see it
        self.assertEqual(fl['status'], 'FILLED')
        self.assertEqual(h.state().held(), {})
        self.assertNotIn('not filled yet', out)
        off = Harness()
        try:
            self.assertIn('nothing held', off.trader(at(15, 55)).scheduled_flatten())
            self.assertIn('not yet', off.trader(at(15, 40)).scheduled_flatten())
        finally:
            off.close()

    def test_plan_path_by_session(self):
        h = self.h
        self.assertEqual(h.trader(at(7, 0), session_plans=True).plan_path(), h.paths.session_plan_file('pre'))
        self.assertEqual(h.trader(at(10, 0), session_plans=True).plan_path(), h.plan)   # no regular list yet
        self.write('regular')
        self.assertEqual(h.trader(at(10, 0), session_plans=True).plan_path(), h.paths.session_plan_file('regular'))
        self.assertEqual(h.trader(at(17, 0)).plan_path(), h.plan)                        # --plan-file given

    def test_dry_run_fills_follow_the_session(self):
        b = DryRunBroker()
        core = planner.OrderIntent('RUN', 'b1', 'BUY', 'LIMIT', 10, 'c1', limit_price=10.0).to_webull()
        allx = planner.OrderIntent('RUN', 'b2', 'BUY', 'LIMIT', 10, 'c2', limit_price=10.0, session='ALL').to_webull()
        b.place([core]); b.place([allx])
        b.update_prices({'RUN': 9.9}, at(7, 0))
        self.assertEqual((b.order('c1')['status'], b.order('c2')['status']), ('SUBMITTED', 'FILLED'))
        b.update_prices({'RUN': 9.9}, at(9, 35))
        self.assertEqual(b.order('c1')['status'], 'FILLED')

    def test_window_parsing(self):
        s = v1_settings(extended_hours=True)
        self.assertEqual(strategy.parse_window('7:05 AM–8:10 AM'), (425.0, 490.0))
        self.assertEqual(strategy.ext_window_reason(pm_row(), 'pre', 425, s), '')
        self.assertEqual(strategy.ext_window_reason(pm_row(), 'pre', 448, s), '')              # 10 min slack
        self.assertIn('outside', strategy.ext_window_reason(pm_row(), 'pre', 462, s))
        self.assertEqual(strategy.ext_window_reason(pm_row(), 'pre', 462, dataclasses.replace(s, ext_require_window=False)), '')
        self.assertEqual(risk.entry_window(TradeSettings(), 'pre'), None)                       # off: no pre entries
        self.assertEqual(risk.end_times(TradeSettings()), ('15:50', '15:55'))
        self.assertEqual(risk.end_times(s), ('19:45', '19:50'))   # 19:50 flatten (design rule 11/13)

class FakeResponse:
    def __init__(self, status, body):
        self.status_code, self.body, self.text = status, body, json.dumps(body)

    def json(self):
        return self.body


class FakeSdk:
    """Stands in for webull.trade.trade_client.TradeClient."""

    def __init__(self, account_type=None):
        self.calls = []
        account = {'account_id': 'ACC1', **({'account_type': account_type} if account_type else {})}
        self.account_v2 = SimpleNamespace(
            get_account_list=lambda: FakeResponse(200, [account]),
            get_account_balance=lambda a: FakeResponse(200, {'account_currency_assets': [
                {'currency': 'USD', 'cash_balance': '1200', 'settled_cash': '1000.50'}]}),
            get_account_position=lambda a: FakeResponse(200, [{'symbol': 'run', 'quantity': '5',
                                                               'instrument_type': 'EQUITY'}]))
        self.order_v3 = SimpleNamespace(place_order=self.place, preview_order=self.place,
                                        cancel_order=lambda a, c: FakeResponse(200, {}),
                                        replace_order=lambda a, o: FakeResponse(200, {}),
                                        get_order_open=lambda a, page_size=None, last_client_order_id=None:
                                        FakeResponse(200, []),
                                        list_order_open=lambda a, pagination_key=None: FakeResponse(200, []),
                                        get_order_detail=lambda a, c: FakeResponse(200, {'orders': [
                                            {'client_order_id': c, 'status': 'FILLED', 'filled_quantity': '3',
                                             'filled_price': '9.80'}]}))

    def place(self, account_id, orders, client_combo_order_id=None):
        self.calls.append((account_id, orders, client_combo_order_id))
        if orders[0]['symbol'] == 'BAD':
            return FakeResponse(417, {'error_code': 'OPENAPI_NO_NIGHT_TRADING_TIME', 'message': 'no'})
        return FakeResponse(200, {'order_id': 'W1', 'client_order_id': orders[0]['client_order_id']})


class WebullBrokerTests(unittest.TestCase):
    def setUp(self):
        self.sdk = FakeSdk()
        self.broker = WebullBroker(Credentials('k', 's'), 'paper', client=self.sdk)

    def test_modes(self):
        with self.assertRaises(TradeConfigError):
            WebullBroker(Credentials('k', 's'), 'dry_run', client=self.sdk)
        with self.assertRaises(TradeConfigError):           # live never guesses the account
            WebullBroker(Credentials('k', 's'), 'live', client=self.sdk)

    def test_calls_and_parsing(self):
        self.assertEqual(self.broker.account_id(), 'ACC1')
        self.assertEqual(self.broker.settled_cash(), 1000.5)
        self.assertEqual(self.broker.positions(), {'RUN': 5.0})
        self.assertEqual(self.broker.order('c1'), {'status': 'FILLED', 'filled_qty': 3.0, 'filled_price': 9.8,
                                                   'order_id': None})
        pair = planner.exit_intents('RUN', 4, plan_row(), strategy.TARGET1, DAY)
        self.broker.place([i.to_webull() for i in pair], pair[0].combo_id)
        account, orders, combo = self.sdk.calls[-1]
        self.assertEqual((account, len(orders), combo), ('ACC1', 2, pair[0].combo_id))

    def test_business_error(self):
        with self.assertRaises(BrokerError) as ctx:
            self.broker.place([{'symbol': 'BAD', 'client_order_id': 'x'}])
        self.assertEqual((ctx.exception.status, ctx.exception.code), (417, 'OPENAPI_NO_NIGHT_TRADING_TIME'))
        self.assertFalse(ctx.exception.auth_failure)

    def test_parsers(self):
        self.assertIsNone(parse_settled_cash({}))
        self.assertEqual(parse_positions({'data': [{'symbol': 'A', 'quantity': '2'}]}), {'A': 2.0})
        self.assertEqual(find_order({'data': []}, 'x'), {})


class CancelRefusedTests(unittest.TestCase):
    """Webull 417 OPENAPI_ORDER_CAN_NOT_BE_CANCEL on a cancel (11/09 SERV 10:20:20, XHLD 13:01:52, TLS 14:06:49: a
    resting sell leg that filled / had a fill or replace in flight): one status re-read after a wait; a final status
    is no refusal; still working re-raises the 417 (the next cycle tries again); never a retry loop."""
    REFUSED = {'error_code': 'OPENAPI_ORDER_CAN_NOT_BE_CANCEL', 'message': 'Order can not be canceled'}

    def broker(self, status='FILLED', cancel_code='OPENAPI_ORDER_CAN_NOT_BE_CANCEL', detail_fails=False):
        sdk = FakeSdk()
        self.counts = {'cancel': 0, 'detail': 0}
        self.sleeps = []

        def cancel(a, c):
            self.counts['cancel'] += 1
            return FakeResponse(417, {**self.REFUSED, 'error_code': cancel_code})

        def detail(a, c):
            self.counts['detail'] += 1
            if detail_fails:
                return FakeResponse(500, {'error_code': 'INTERNAL', 'message': 'down'})
            return FakeResponse(200, {'orders': [{'client_order_id': c, 'status': status, 'filled_quantity': '303',
                                                  'filled_price': '3.31'}]})
        sdk.order_v3.cancel_order, sdk.order_v3.get_order_detail = cancel, detail
        return WebullBroker(Credentials('k', 's'), 'paper', client=sdk, sleep=self.sleeps.append)

    def test_filled_is_final(self):
        b = self.broker('FILLED')
        res = b.cancel('osa261109SERVx1v1s')
        self.assertTrue(res['cancel_refused'])
        self.assertEqual(res['final']['status'], 'FILLED')
        self.assertEqual(res['final']['filled_qty'], 303.0)
        self.assertEqual((self.counts, self.sleeps), ({'cancel': 1, 'detail': 1}, [WebullBroker.CANCEL_RECHECK_SEC]))

    def test_cancelled_and_failed_are_final(self):
        for st in ('CANCELLED', 'FAILED'):
            self.assertEqual(self.broker(st).cancel('c')['final']['status'], st)
            self.assertEqual(self.counts, {'cancel': 1, 'detail': 1})

    def test_still_working_raises_once(self):
        b = self.broker('SUBMITTED')
        with self.assertRaises(BrokerError) as ctx:
            b.cancel('c')
        self.assertEqual((ctx.exception.status, ctx.exception.code), (417, 'OPENAPI_ORDER_CAN_NOT_BE_CANCEL'))
        self.assertIn('status re-read: SUBMITTED', str(ctx.exception))
        self.assertEqual(self.counts, {'cancel': 1, 'detail': 1})      # no retry storm
        self.assertEqual(len(self.sleeps), 1)

    def test_reread_failure_raises_the_417(self):
        with self.assertRaises(BrokerError) as ctx:
            self.broker(detail_fails=True).cancel('c')
        self.assertEqual(ctx.exception.code, 'OPENAPI_ORDER_CAN_NOT_BE_CANCEL')
        self.assertEqual(self.counts, {'cancel': 1, 'detail': 1})

    def test_other_cancel_refusals_unchanged(self):
        with self.assertRaises(BrokerError) as ctx:
            self.broker(cancel_code='OPENAPI_ORDER_NOT_FOUND').cancel('c')
        self.assertEqual(ctx.exception.code, 'OPENAPI_ORDER_NOT_FOUND')
        self.assertEqual((self.counts['detail'], self.sleeps), (0, []))

    def test_trader_records_the_status_not_a_reject(self):
        h = Harness()
        try:
            t = h.trader(at(10, 20))
            calls = []
            order = {'client_order_id': 'osa261109SERVx1v1s', 'ticker': 'SERV', 'status': 'SUBMITTED', 'leg': 'x1s',
                     'side': 'SELL', 'order_type': 'STOP_LOSS', 'stop_price': 3.29, 'purpose': 'exit',
                     'filled_qty': 0, 'quantity': 303}
            t.broker = SimpleNamespace(
                cancel=lambda c: {'client_order_id': c, 'cancel_refused': True,
                                  'final': {'status': 'FILLED', 'filled_qty': 303.0, 'filled_price': 3.31, 'order_id': 'W'}},
                order=lambda c: calls.append(c) or {})
            t._cancel(order, 'exit trail: the fixed target / time stop off, re-placed as a cap + the stop')
            ev = [(r['event'], r.get('status')) for r in t.ledger.records if r.get('ticker') == 'SERV']
            self.assertEqual(ev, [('cancel_not_needed', 'FILLED'), ('status', 'FILLED')])
            self.assertEqual(calls, [])                                     # no second status read
            self.assertFalse([r for r in t.ledger.records if r['event'] in ('reject', 'cancel_requested')])
            # still working: the 417 goes up as before (the cycle's ticker guard records the reject)
            def refuse(c):
                raise BrokerError('cancel: HTTP 417 (status re-read: SUBMITTED)', 417, 'OPENAPI_ORDER_CAN_NOT_BE_CANCEL')
            t.broker = SimpleNamespace(cancel=refuse, order=lambda c: calls.append(c) or {})
            self.assertFalse(t._guard('SERV', t._cancel, {**order, 'client_order_id': 'osa261109SERVx2v1s'}, 'x'))
            rej = [r for r in t.ledger.records if r['event'] == 'reject']
            self.assertEqual([(r['action'], r['code']) for r in rej], [('cancel', 'OPENAPI_ORDER_CAN_NOT_BE_CANCEL')])
        finally:
            h.close()


class RedactionTests(unittest.TestCase):
    def test_secrets_never_logged(self):
        record = logging.LogRecord('t', logging.INFO, __file__, 1, 'key %s and x-signature: abc', ('SECRET123',), None)
        RedactFilter(['SECRET123']).filter(record)
        text = record.getMessage()
        self.assertNotIn('SECRET123', text)
        self.assertNotIn('abc', text)


class CliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data = Path(self.tmp.name)
        isolate_data_root(self, self.data)

    def tearDown(self):
        self.tmp.cleanup()

    def run_cli(self, *argv, env=None, **kw):
        out = io.StringIO()
        with redirect_stdout(out):
            code = cli.main([*argv, '--data-dir', str(self.data), '--log-level', 'ERROR'],
                            env=env if env is not None else {}, clock=lambda: at(9, 40), **kw)
        return code, out.getvalue()

    def test_off_live_and_missing_credentials(self):
        self.assertIn('mode is off', self.run_cli('cycle')[1])
        self.assertEqual(self.run_cli('cycle', '--mode', 'live')[0], 2)
        code, out = self.run_cli('check', '--mode', 'paper')
        self.assertEqual(code, 2)
        self.assertIn('WEBULL_PAPER_APP_KEY', out)

    def test_dry_run_cycle_status_kill(self):
        plan = self.data / 'screeners' / 'sip' / 'reports'
        plan.mkdir(parents=True)
        pd.DataFrame([plan_row()]).to_csv(plan / 'sip_daytrade_top10.csv', index=False)
        code, out = self.run_cli('cycle', '--mode', 'dry_run', bars_loader=lambda s: None)
        self.assertEqual(code, 0)
        self.assertIn('entered RUN', out)
        self.assertTrue((self.data / 'trading' / 'webull' / 'dry_run' / f"{DAY}.jsonl").exists())
        status = json.loads(self.run_cli('status', '--mode', 'dry_run')[1])
        self.assertEqual(status['open_orders'][0][:2], ['RUN', 'b1'])
        self.assertIn('kill switch tripped', self.run_cli('kill', '--mode', 'dry_run', '--reason', 'test')[1])
        self.assertEqual(json.loads(self.run_cli('status', '--mode', 'dry_run')[1])['open_orders'], [])
        self.assertIn('test', self.run_cli('unkill', '--mode', 'dry_run')[1])
        self.assertIn('not yet', self.run_cli('flatten', '--mode', 'dry_run', '--scheduled')[1])


class ComboRefusingBroker(DryRunBroker):
    """Webull's preview as seen 2026-10-27: an OCO pair is refused (invalid combo_type), place takes it."""

    def preview(self, orders, combo_id=None):
        if combo_id or any(o.get('combo_type') == 'OCO' for o in orders):
            raise BrokerError('preview: invalid combo_type', 417, 'OPENAPI_PARAM_ERR')
        return super().preview(orders, combo_id)


class OcoPreviewTests(unittest.TestCase):
    def test_combo_legs_previewed_one_by_one_as_normal(self):
        seen = []
        broker = SimpleNamespace(preview=lambda orders, combo_id=None: seen.append((orders, combo_id)))
        legs = [{'client_order_id': 'a', 'combo_type': 'OCO'}, {'client_order_id': 'b', 'combo_type': 'OCO'}]
        preview_orders(broker, legs, 'combo1')
        self.assertEqual([(o[0]['client_order_id'], o[0]['combo_type'], c) for o, c in seen],
                         [('a', 'NORMAL', None), ('b', 'NORMAL', None)])
        self.assertEqual(legs[0]['combo_type'], 'OCO')          # the orders placed keep their combo type
        seen.clear()
        preview_orders(broker, [{'client_order_id': 'c', 'combo_type': 'NORMAL'}], None)
        self.assertEqual(len(seen), 1)

    def test_exit_pairs_placed_when_preview_refuses_combos(self):
        h = Harness()
        self.addCleanup(h.close)
        h.broker = ComboRefusingBroker(10000.0)
        h.cycle(at(9, 40))
        h.cycle(at(9, 45), Intraday_Last=9.7)                   # the entry fills: exits go in
        st = h.state()
        exits = st.open_orders(purpose='exit')
        self.assertTrue(exits)
        self.assertTrue(all(o.get('combo_type') == 'OCO' for o in exits))
        self.assertEqual(st.error_streak, 0)
        self.assertFalse(h.paths.kill_file.exists())


class OpenPlanFallbackTests(unittest.TestCase):
    """At the open the regular list is yesterday's until the 9:30 run writes it: trade today's blended list."""

    def setUp(self):
        self.h = Harness(settings=v1_settings(extended_hours=True))
        self.regular = self.h.paths.session_plan_file('regular')
        self.regular.parent.mkdir(parents=True, exist_ok=True)

    def tearDown(self):
        self.h.close()

    def write_regular(self, day, ticker='OLD'):
        pd.DataFrame([plan_row(Ticker=ticker, Session_Day=str(day), Session_Phase='regular')]).to_csv(
            self.regular, index=False)

    def plan(self, when):
        return [r['Ticker'] for r in self.h.trader(when, session_plans=True)._todays_plan()]

    def test_stale_regular_list_falls_back_to_todays_blended(self):
        self.write_regular(DAY - datetime.timedelta(days=1))
        self.h.write([plan_row(Session_Phase='regular')])          # the pre-open run's blended list, today
        self.assertEqual(self.plan(at(9, 35)), ['RUN'])
        self.assertIn('entered RUN', self.h.trader(at(9, 35), session_plans=True).cycle())

    def test_no_fallback_to_a_stale_or_extended_blended_list(self):
        self.write_regular(DAY - datetime.timedelta(days=1))
        self.h.write([plan_row(Session_Day=str(DAY - datetime.timedelta(days=1)))])
        self.assertEqual(self.plan(at(9, 35)), [])
        self.h.write([plan_row(Session_Phase='pre')])               # not a regular-session list
        self.assertEqual(self.plan(at(9, 35)), [])

    def test_todays_regular_list_wins(self):
        self.write_regular(DAY, ticker='NEW')
        self.h.write([plan_row()])
        self.assertEqual(self.plan(at(9, 35)), ['NEW'])


class SdkServerException(Exception):
    """The Webull SDK's ServerException: error_code / http_status attributes."""

    def __init__(self, code, msg='', http_status=None):
        super().__init__(f"HTTP Status: {http_status}, Code: {code}, Msg: {msg}")
        self.error_code, self.error_msg, self.http_status = code, msg, http_status


class ClosingOnlyTests(unittest.TestCase):
    """A symbol Webull restricts to closing orders: skipped for the day, never a kill switch error."""

    class Broker(DryRunBroker):
        def place(self, orders, combo_id=None):
            if any(o['symbol'] == 'RUN' and o['side'] == 'BUY' for o in orders):
                self.calls.append(('refused', [o['client_order_id'] for o in orders]))
                raise BrokerError('place: ServerException: HTTP Status: 417, Code: OPENAPI_CAN_NOT_CREATE_A_OPEN_ORDER, '
                                  'Msg: This symbol is restricted to closing orders only.', 417,
                                  'OPENAPI_CAN_NOT_CREATE_A_OPEN_ORDER')
            return super().place(orders, combo_id)

    def test_restricted_symbol_skipped_rest_of_day(self):
        h = Harness(rows=[plan_row(), plan_row(DT_Rank=2, Ticker='GOOD')])
        self.addCleanup(h.close)
        h.broker = self.Broker(10000.0)
        h.settings.max_api_errors = 1
        out = h.cycle(at(9, 40))
        self.assertIn('entered GOOD', out)
        st = h.state()
        self.assertEqual(st.error_streak, 0)
        self.assertFalse(h.paths.kill_file.exists())
        self.assertEqual([r['ticker'] for r in h.trader(at(9, 41)).ledger.records if r['event'] == 'restricted'], ['RUN'])
        tries = sum(1 for c in h.broker.calls if c[0] == 'refused')
        h.cycle(at(9, 45))
        self.assertEqual(sum(1 for c in h.broker.calls if c[0] == 'refused'), tries)   # not tried again today

    def test_other_broker_errors_still_count(self):
        self.assertFalse(BrokerError('place: HTTP 500 SYSTEM_ERROR', 500, 'SYSTEM_ERROR').closing_only)
        self.assertTrue(BrokerError('place: ... Msg: This symbol is restricted to closing orders only.').closing_only)

    def test_sdk_exception_code_kept(self):
        def boom():
            raise SdkServerException('OPENAPI_CAN_NOT_CREATE_A_OPEN_ORDER', 'restricted', '417')
        with self.assertRaises(BrokerError) as ctx:
            WebullBroker._call_once(None, 'place', boom)
        self.assertEqual((ctx.exception.status, ctx.exception.code), (417, 'OPENAPI_CAN_NOT_CREATE_A_OPEN_ORDER'))
        self.assertTrue(ctx.exception.closing_only)


class KillPerModeTests(unittest.TestCase):
    """A paper error must never stop live: each mode has its own kill switch and lock."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data = Path(self.tmp.name)
        self.paths = TradePaths(self.data)
        isolate_data_root(self, self.data)

    def tearDown(self):
        self.tmp.cleanup()

    def switch(self, mode):
        return cli.mode_kill(self.paths, mode, {})

    def test_paper_trip_does_not_stop_live(self):
        self.switch('paper').trip('5 broker errors in a row', at(9, 55))
        self.assertTrue(self.paths.mode_kill_file('paper').exists())
        self.assertTrue(self.switch('paper').tripped())
        self.assertFalse(self.switch('live').tripped())
        self.assertFalse(self.paths.kill_file.exists())

    def test_every_mode_kill_blocks_all_and_clears_apart(self):
        risk.KillSwitch(self.paths.kill_file, {}).trip('owner', at(9, 0))
        self.switch('paper').trip('paper error', at(9, 5))
        for mode in ('dry_run', 'paper', 'live'):
            self.assertTrue(self.switch(mode).tripped(), mode)
        self.assertIn('KILL: owner', self.switch('live').reason())
        self.assertIn('paper error', self.switch('paper').clear())
        self.assertTrue(self.paths.kill_file.exists())           # clearing paper leaves the every-mode switch
        self.assertTrue(self.switch('paper').tripped())
        self.assertEqual(self.switch('live').clear(), '')        # nothing of live's own to clear
        self.assertTrue(self.paths.kill_file.exists())

    def test_trader_trips_its_own_mode_only(self):
        h = Harness()
        self.addCleanup(h.close)
        trader = Trader('paper', h.settings, h.paths, h.broker, h.plan, clock=lambda: at(9, 40), sleep=lambda s: None)
        trader.trip('test')
        self.assertTrue(h.paths.mode_kill_file('paper').exists())
        self.assertFalse(h.paths.kill_file.exists())
        live = Trader('live', h.settings, h.paths, h.broker, h.plan, clock=lambda: at(9, 40), sleep=lambda s: None)
        self.assertFalse(live.kill.tripped())

    def test_cli_unkill_per_mode(self):
        run = CliTests.run_cli.__get__(self)
        self.assertIn('kill switch tripped', run('kill', '--reason', 'everything')[1])
        self.assertIn('kill switch tripped', run('kill', '--mode', 'dry_run', '--reason', 'dry')[1])
        out = run('unkill', '--mode', 'dry_run')[1]
        self.assertIn('KILL_dry_run cleared', out)
        self.assertIn('still tripped: KILL', out)
        self.assertIn('everything', run('unkill')[1])
        self.assertFalse(self.paths.kill_file.exists())

    def test_lock_per_mode(self):
        import fcntl
        self.assertNotEqual(self.paths.lock_file('paper'), self.paths.lock_file('live'))
        plan = self.data / 'screeners' / 'sip' / 'reports'
        plan.mkdir(parents=True)
        pd.DataFrame([plan_row()]).to_csv(plan / 'sip_daytrade_top10.csv', index=False)
        self.paths.root.mkdir(parents=True, exist_ok=True)
        run = CliTests.run_cli.__get__(self)
        with open(self.paths.lock_file('paper'), 'w') as held:  # a paper cycle is running
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
            code, out = run('cycle', '--mode', 'dry_run', bars_loader=lambda s: None)
            self.assertNotIn('another trader run', out)
            self.assertIn('entered RUN', out)
        with open(self.paths.lock_file('dry_run'), 'w') as held:
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.assertIn('another trader run', run('cycle', '--mode', 'dry_run', bars_loader=lambda s: None)[1])


def book_day(mode_dir: Path, day: datetime.date, pnl: float) -> None:
    """A past day's ledger with one round trip that made `pnl`."""
    led = Ledger(Path(mode_dir) / f"{day}.jsonl", clock=lambda: datetime.datetime.combine(day, datetime.time(10)))
    for side, leg, price in (('BUY', 'b1', 10.0), ('SELL', 'x1t', 10.0 + pnl / 100)):
        i = planner.OrderIntent('AAA', leg, side, 'LIMIT', 100, f"{day:%m%d}{leg}", limit_price=price,
                                purpose='entry' if side == 'BUY' else 'exit')
        led.append('placed', intent=i.record())
        led.append('status', client_order_id=i.client_order_id, status='FILLED', filled_qty=100, filled_price=price)


MON = datetime.date(2026, 10, 19)


def week(*pnls, start=MON) -> dict:
    return {start + datetime.timedelta(days=i): v for i, v in enumerate(pnls)}


class ReportTests(unittest.TestCase):
    """The trader page (broker/report.py) from the ledgers only."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data = Path(self.tmp.name)
        self.paper = self.data / 'trading' / 'webull' / 'paper'

    def tearDown(self):
        self.tmp.cleanup()

    def test_days_weeks_and_goals(self):
        for day, pnl in ((MON - datetime.timedelta(days=3), -50.0), (MON, 1200.0), (MON + datetime.timedelta(days=1), 300.0)):
            book_day(self.paper, day, pnl)
        daily, weekly = report.goals(TradeSettings(goal_period='weekly', goal_amount=5000.0))
        self.assertEqual((daily, weekly), (1000.0, 5000.0))
        self.assertEqual(report.goals(TradeSettings(goal_period='daily', goal_amount=1000.0)), (1000.0, 5000.0))
        trades, days = report.collect(self.paper, daily)
        self.assertEqual([d['Net'] for d in days], [-50.0, 1200.0, 300.0])
        self.assertEqual(days[-1]['Cumulative'], 1450.0)
        self.assertEqual(days[1]['Goal_Pct'], 1.2)
        self.assertEqual([t['Result'] for t in trades], ['Loss', 'Win', 'Win'])
        self.assertEqual(trades[1]['Exits'], 'T1')
        self.assertEqual(trades[1]['Session'], 'Day')
        w = report.weeks(days, weekly)
        self.assertEqual([(x['Week'], x['Days'], x['Net']) for x in w],
                         [('2026-10-12', 1, -50.0), ('2026-10-19', 2, 1500.0)])
        self.assertAlmostEqual(w[-1]['Goal_Pct'], 0.3)

    def test_open_position_counts_at_cost(self):
        led = Ledger(self.paper / f"{DAY}.jsonl", clock=lambda: datetime.datetime.combine(DAY, datetime.time(9, 45)))
        i = planner.OrderIntent('BBB', 'b1', 'BUY', 'LIMIT', 10, 'bbbb1', limit_price=5.0)
        led.append('placed', intent=i.record())
        led.append('status', client_order_id='bbbb1', status='FILLED', filled_qty=10, filled_price=5.0)
        x = planner.OrderIntent('BBB', 'x1t', 'SELL', 'LIMIT', 10, 'bbbx1', limit_price=5.5, purpose='exit')
        led.append('placed', intent=x.record())
        led.append('cash', settled=900.0, unsettled=None, sold_today=0.0, spendable=850.0)
        trades, days = report.collect(self.paper, 1000.0)
        self.assertEqual((trades[0]['Result'], trades[0]['Net']), ('Open', 0.0))
        status = report.today_status(Ledger(self.paper / f"{DAY}.jsonl"), None)
        self.assertEqual(status['held'][0]['Ticker'], 'BBB')
        self.assertEqual(status['open_orders'][0]['What'], 'x1t sell limit')
        html = report.render('paper', trades, days, report.weeks(days, 5000.0), status, 1000.0, 5000.0,
                             f"{DAY} 09:50")
        self.assertIn('0.00 of 1,000.00', html)
        self.assertIn('Spendable now', html)
        pub = report.render('paper', trades, days, report.weeks(days, 5000.0), status, 1000.0, 5000.0,
                            f"{DAY} 09:50", public=True)                    # the open website's copy
        self.assertNotIn('x1t sell limit', pub)
        self.assertNotIn('Avg buy', pub)
        self.assertIn('Every trade', pub)

    def test_cli_report_needs_no_broker(self):
        book_day(self.paper, DAY, 250.0)
        out = io.StringIO()
        with redirect_stdout(out):
            code = cli.main(['report', '--mode', 'paper', '--data-dir', str(self.data), '--log-level', 'ERROR'],
                            env={}, clock=lambda: at(16, 30))
        self.assertEqual(code, 0, out.getvalue())
        folder = self.data / 'screeners' / 'sip' / 'trader'
        head = json.loads((folder / 'sip_trader.json').read_text())
        self.assertEqual((head['trades'], head['net'], head['daily_goal']), (1, 250.0, 200.0))   # default goal: 1000 a week
        self.assertIn('osa-trader', (folder / 'sip_trader.inc.html').read_text())
        self.assertTrue((folder / 'sip_trader_trades.csv').exists())
        with redirect_stdout(io.StringIO()):
            cli.main(['report', '--mode', 'dry_run', '--data-dir', str(self.data), '--log-level', 'ERROR'],
                     env={}, clock=lambda: at(16, 30))
        self.assertTrue((folder / 'sip_trader_dry_run.inc.html').exists())


class AgbrfTests(unittest.TestCase):
    def setUp(self):
        self.s = TradeSettings(max_risk_per_trade=500.0)       # 2% of 10000 = 200 caps the risk

    def test_calendar(self):
        self.assertEqual(agbrf.period_bounds(DAY, 'weekly'), (MON, datetime.date(2026, 10, 25)))
        self.assertEqual(agbrf.period_bounds(DAY, 'monthly'), (datetime.date(2026, 10, 1), datetime.date(2026, 10, 31)))
        self.assertEqual(agbrf.period_bounds(DAY, 'yearly')[1], datetime.date(2026, 12, 31))
        self.assertEqual(len(agbrf.trading_days(*agbrf.period_bounds(DAY, 'monthly'))), 22)
        self.assertEqual(agbrf.next_trading_day(datetime.date(2026, 10, 23)), datetime.date(2026, 10, 26))
        with self.assertRaises(TradeConfigError):
            agbrf.period_bounds(DAY, 'hourly')

    def test_carryover_capped_and_shortfall_not_carried(self):
        nxt = datetime.date(2026, 10, 26)
        h = agbrf.fold(week(400, 300, -100, 500, 200), nxt, self.s)          # +1300 on a 1000 goal
        self.assertEqual((h.carry_in, h.capital, h.period_pnl), (300.0, 11300.0, 0.0))
        self.assertEqual(agbrf.fold(week(2000, 1000), nxt, self.s).carry_in, 500.0)   # 50% cap
        self.assertEqual(agbrf.fold(week(100, 100), nxt, self.s).carry_in, 0.0)
        # two weeks: the carry lowers week 2's target, so 900 in week 2 still carries 200
        two = {**week(1300), **week(900, start=nxt)}
        h = agbrf.fold(two, datetime.date(2026, 11, 2), self.s)
        self.assertEqual([p.target for p in h.periods], [1000.0, 700.0])
        self.assertEqual(h.carry_in, 200.0)
        # mid-week: P/L of the current week so far
        self.assertEqual(agbrf.fold(week(150, 250), DAY, self.s).period_pnl, 400.0)

    def test_risk_follows_distance_to_the_goal(self):
        h = agbrf.fold({}, DAY, self.s)
        base = agbrf.plan(self.s, DAY, h)
        self.assertEqual((base.days_left, base.day_target), (3, 333.33))     # Wednesday: 1000 over 3 days
        self.assertEqual((base.risk_per_trade, base.risk_bound), (200.0, 'capped'))
        ahead = agbrf.plan(self.s, DAY, h, today_pnl=300.0, entries_today=1)
        self.assertAlmostEqual(ahead.risk_per_trade, (333.33 - 300) / (2 * 0.25), places=1)
        self.assertEqual(agbrf.plan(self.s, DAY, h, today_pnl=330.0, entries_today=1).risk_bound, 'floor')
        # a good week so far lowers today's risk; a bad one raises it (to the cap)
        good = agbrf.plan(self.s, DAY, agbrf.fold(week(400, 400), DAY, self.s))
        bad = agbrf.plan(self.s, DAY, agbrf.fold(week(-300, -200), DAY, self.s))
        self.assertLess(good.risk_per_trade, 200.0)
        self.assertEqual(bad.risk_per_trade, round(9500 * 0.02, 2))
        # the day target is never more than 2x the plain daily share, even on a Friday far behind
        fri = datetime.date(2026, 10, 23)
        self.assertEqual(agbrf.plan(self.s, fri, agbrf.fold(week(-200, -200, -200, -200), fri, self.s)).day_target,
                         round(2 * agbrf.adjusted_goal(self.s, 9200) / 5, 2))

    def test_stops(self):
        h = agbrf.fold(week(600, 500), DAY, self.s)
        self.assertIn('week goal met; trading resumes 2026-10-26', agbrf.plan(self.s, DAY, h).stop)
        h = agbrf.fold({}, DAY, self.s)
        self.assertIn("today's target", agbrf.plan(self.s, DAY, h, today_pnl=340.0).stop)
        no_day_stop = dataclasses.replace(self.s, goal_stop_on_day_target=False)
        self.assertEqual(agbrf.plan(no_day_stop, DAY, h, today_pnl=340.0).stop, '')
        # the over trading guard counts each session's entries against that session's cap
        self.assertEqual((self.s.goal_trades_pre, self.s.goal_trades_regular, self.s.goal_trades_post), (5, 25, 3))
        self.assertEqual(agbrf.plan(self.s, DAY, h, entries_today=3, session='pre', session_entries=3).stop, '')
        gp = agbrf.plan(self.s, DAY, h, entries_today=5, session='pre', session_entries=5)
        self.assertEqual((gp.stop, gp.stop_kind), ('5 pre-market entries (overtrading guard)', 'entries'))
        self.assertEqual(agbrf.plan(self.s, DAY, h, entries_today=5, session='regular', session_entries=0).stop, '')
        self.assertIn('25 regular session', agbrf.plan(self.s, DAY, h, entries_today=30, session='regular',
                                                        session_entries=25).stop)
        self.assertIn('3 after-hours', agbrf.plan(self.s, DAY, h, entries_today=8, session='post',
                                                   session_entries=3).stop)
        self.assertEqual(agbrf.plan(self.s, DAY, h, entries_today=40).stop, '')    # outside the sessions
        self.assertIn('floor', agbrf.plan(self.s, DAY, agbrf.fold(week(-5100), DAY, self.s)).stop)
        with self.assertRaises(TradeConfigError):
            agbrf.plan(TradeSettings(goal_win_rate=0.3, goal_reward_risk=1.5), DAY, h)

    def test_drawdown_lowers_the_goal_and_recovery_restores_it(self):
        down = agbrf.plan(self.s, DAY, agbrf.fold(week(-2000), DAY, self.s))
        self.assertEqual(down.goal, 800.0)                        # 80% of the capital, 80% of the goal
        back = agbrf.plan(self.s, DAY, agbrf.fold(week(-2000, 2500), DAY, self.s))
        self.assertEqual(back.goal, 1000.0)

    def test_daily_and_monthly_periods(self):
        daily = dataclasses.replace(self.s, goal_period='daily', goal_amount=200.0)
        gp = agbrf.plan(daily, DAY, agbrf.fold({}, DAY, daily))
        self.assertEqual((gp.day_target, gp.days_left), (200.0, 1))
        self.assertIn('day goal met', agbrf.plan(daily, DAY, agbrf.fold({}, DAY, daily), today_pnl=200.0).stop)
        monthly = dataclasses.replace(self.s, goal_period='monthly', goal_amount=4000.0)
        gp = agbrf.plan(monthly, DAY, agbrf.fold({}, DAY, monthly))
        self.assertEqual(gp.days_left, 8)                         # Oct 21 to Oct 30

    def test_projection(self):
        p = agbrf.projection(self.s, DAY, agbrf.fold({}, DAY, self.s))
        self.assertEqual([r['weekday'] for r in p['rows']], ['Mon', 'Tue', 'Wed', 'Thu', 'Fri'])
        self.assertIsNone(p['rows'][0]['risk'][-1])               # a whole goal made: stop
        self.assertEqual(p['expected_at_cap'], 200 * 0.25 * 3 * 5)
        self.assertFalse(p['reachable'])
        self.assertIn('NOT reachable', agbrf.format_projection(p))
        yearly = dataclasses.replace(self.s, goal_period='yearly', goal_amount=40000.0)
        self.assertEqual(len(agbrf.projection(yearly, DAY, agbrf.fold({}, DAY, yearly))['rows']), 12)


class AgbrfTraderTests(unittest.TestCase):
    def test_goal_sizes_the_position(self):
        s = TradeSettings(max_risk_per_trade=500.0, max_position_dollars=5000.0, max_total_exposure=5000.0)
        h = Harness(settings=s)
        self.assertIn('entered RUN (full, 333 sh)', h.cycle(at(9, 40)))     # 200 risk / 0.60 a share
        goal = [r for r in h.trader(at(9, 40)).ledger.records if r['event'] == 'goal']
        self.assertEqual(goal[0]['risk_per_trade'], 200.0)
        h.close()
        h = Harness(settings=dataclasses.replace(s, goal_enabled=False))
        self.assertIn('entered RUN (full, 510 sh)', h.cycle(at(9, 40)))     # position dollars only
        h.close()

    def test_goal_met_stops_new_entries(self):
        h = Harness()
        book_day(h.paths.mode_dir('dry_run'), MON, 600.0)
        book_day(h.paths.mode_dir('dry_run'), datetime.date(2026, 10, 20), 500.0)
        out = h.cycle(at(9, 40))
        self.assertIn('AGBRF: week goal met', out)
        self.assertEqual(h.broker.calls, [])
        self.assertIn('week goal met', h.trader(at(9, 45)).status()['goal'])
        h.close()

    def test_session_entry_cap_keeps_working_buys(self):
        h = Harness(settings=TradeSettings(goal_trades_regular=1))
        self.assertIn('entered RUN', h.cycle(at(9, 40), Intraday_Last=10.5))
        working = h.state().open_orders(purpose='entry')
        self.assertTrue(working)
        h.write([plan_row(), plan_row(Ticker='SUN', DT_Rank=2)])
        out = h.trader(at(9, 45)).cycle()
        self.assertIn('AGBRF: 1 regular session entries (overtrading guard)', out)
        state = h.state(at(9, 45))
        self.assertEqual(len(state.open_orders(purpose='entry')), len(working))   # nothing cancelled
        self.assertNotIn('SUN', state.tickers_traded())
        self.assertFalse([r for r in h.trader(at(9, 45)).ledger.records if r['event'] == 'cancel_requested'])
        h.close()

    def test_cash_is_tracked_in_the_ledger(self):
        h = Harness(settings=TradeSettings())
        records = lambda when: [r for r in h.trader(when).ledger.records if r['event'] == 'cash']
        self.assertIn('cash settled 10000.00, unsettled 0.00', h.cycle(at(9, 40)))
        h.cycle(at(9, 45), Intraday_Last=9.7)                      # the buy fills, exits placed
        cash = records(at(9, 45))[-1]
        self.assertEqual(cash['start_settled'], 10000.0)
        self.assertGreater(cash['bought_today'], 0)
        self.assertAlmostEqual(cash['spendable'], 10000.0 - cash['bought_today'] - cash['working_buys'], places=2)
        for mm in (50, 55, 59):                                     # the targets fill: the sales are unsettled
            out = h.cycle(at(10, mm), Intraday_Last=10.9)
        sold = h.state(at(10, 59)).sold_proceeds()
        self.assertGreater(sold, 0)
        self.assertIn(f"unsettled {sold:.2f}", out)
        self.assertEqual(h.trader(at(11, 0)).status()['cash']['sold_today'], round(sold, 2))
        n = len(records(at(11, 0)))
        h.cycle(at(11, 5), Intraday_Last=10.9)                      # unchanged: no new cash line
        self.assertEqual(len(records(at(11, 5))), n)
        h.close()

    def test_parse_cash(self):
        from osa_sip.broker.webull_client import parse_cash
        bal = {'account_currency_assets': [{'currency': 'USD', 'settled_cash': '995098.22',
                                            'unsettled_cash': '4963.18', 'cash_balance': '1000061.40'}]}
        self.assertEqual(parse_cash(bal), {'settled': 995098.22, 'unsettled': 4963.18, 'cash_balance': 1000061.40})
        self.assertEqual(parse_cash({}), {'settled': None, 'unsettled': None, 'cash_balance': None})

    def test_live_has_its_own_goal(self):
        s = TradeSettings(goal_amount=5000.0, live_goal_amount=500.0)
        self.assertEqual((s.for_mode('paper').goal_amount, s.for_mode('live').goal_amount), (5000.0, 500.0))
        self.assertEqual(s.for_mode('live').goal_period, 'weekly')

    def test_default_limits_for_10k(self):
        s = TradeSettings()                                   # $10k, $1000 a week, the 2% cap binds
        self.assertEqual((s.goal_base_capital, s.goal_amount, s.goal_period), (10000.0, 1000.0, 'weekly'))
        self.assertEqual(agbrf.risk_cap(s, 10000.0), 200.0)
        h = Harness(settings=s)
        self.assertIn('entered RUN (full, 333 sh)', h.cycle(at(9, 40)))     # 200 risk / 0.60 a share
        h.close()

    def test_cli_goal_projection(self):
        with tempfile.TemporaryDirectory() as tmp:
            isolate_data_root(self, Path(tmp))
            out = io.StringIO()
            with redirect_stdout(out):
                code = cli.main(['goal', '--mode', 'paper', '--data-dir', tmp, '--log-level', 'ERROR'],
                                env={}, clock=lambda: at(9, 40))
            self.assertEqual(code, 0)                              # no credentials needed: ledgers only
            self.assertIn('Risk per trade at the open', out.getvalue())


if __name__ == '__main__':
    unittest.main()


def live_broker(sdk, **kw) -> WebullBroker:
    return WebullBroker(Credentials('k', 's', account_id='ACC1', host='api.webull.com'), 'live', client=sdk, **kw)


class LiveEnabled:
    """The live switch of webull on (typed confirm) in a data folder for one test; off again after (it ships off)."""

    def __init__(self, data):
        self.trading = Path(data) / 'trading'

    def __enter__(self):
        self.trading.mkdir(parents=True, exist_ok=True)
        assert live_switch.set_switch(self.trading, 'webull', 'live', 'on', 'LIVE WEBULL', 'test', 'test') == ''

    def __exit__(self, *exc):
        live_switch.halt(self.trading, 'all', 'live', 'test', 'test')


class LiveTests(unittest.TestCase):
    def test_live_is_read_only_while_off(self):
        self.assertFalse(hasattr(trade_settings, 'LIVE_ENABLED'))      # no compile-time flag: the live switch
        sdk = FakeSdk('CASH')
        broker = live_broker(sdk)
        self.assertTrue(broker.read_only)
        self.assertEqual((broker.account_id(), broker.account_type(), broker.settled_cash()), ('ACC1', 'CASH', 1000.5))
        order = [{'symbol': 'RUN', 'client_order_id': 'x'}]
        for call in (lambda: broker.preview(order), lambda: broker.place(order), lambda: broker.cancel('x'),
                     lambda: broker.replace('x', limit_price=1.0)):
            with self.assertRaises(TradeConfigError):
                call()
        self.assertEqual(sdk.calls, [])
        broker = live_broker(sdk, live_on=True)     # the switch on (make_broker reads it)
        self.assertFalse(broker.read_only)
        broker.place(order)
        self.assertEqual(len(sdk.calls), 1)
        self.assertTrue(live_broker(sdk, read_only=True, live_on=True).read_only)

    def test_kill_path_cancels_below_on(self):
        """review 12/10 PI2-1: only a broker asked for the kill path (allow_kill_cancels) cancels while the live switch
        is not on; place / replace / preview stay refused. Any other live broker below on refuses a cancel too."""
        sdk = FakeSdk('CASH')
        broker = live_broker(sdk)
        self.assertFalse(broker.cancel_ok)
        with self.assertRaises(TradeConfigError):
            broker.cancel('x')
        broker.allow_kill_cancels()
        order = [{'symbol': 'RUN', 'client_order_id': 'x'}]
        for call in (lambda: broker.preview(order), lambda: broker.place(order),
                     lambda: broker.replace('x', limit_price=1.0)):
            with self.assertRaises(TradeConfigError):
                call()
        self.assertEqual(sdk.calls, [])
        broker.cancel('x')                      # reaches the (fake) SDK's cancel_order: no read-only refusal

    def test_check_mode_and_credentials(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        data = tmp.name
        check_mode('live', {}, read_only=True, data_dir=data)
        with self.assertRaisesRegex(TradeConfigError, 'live switch of webull is off'):
            check_mode('live', {'OSA_WEBULL_LIVE': 'yes'}, data_dir=data)     # OSA_WEBULL_LIVE is ignored now
        with LiveEnabled(data):
            check_mode('live', {'OSA_DATA': data}, data_dir=data)
        with self.assertRaises(TradeConfigError):
            check_mode('live', {'OSA_TRADING_DISABLED': '1'}, read_only=True)
        paths = TradePaths(Path('/data'))
        env = {'WEBULL_LIVE_APP_KEY': 'k', 'WEBULL_LIVE_APP_SECRET': 's', 'WEBULL_OPENAPI_TOKEN_DIR': '/tmp/tok'}
        with self.assertRaises(TradeConfigError):
            credentials_from_env('live', paths, env)
        creds = credentials_from_env('live', paths, {**env, 'WEBULL_LIVE_ACCOUNT_ID': 'L1'})
        self.assertEqual((creds.host, creds.account_id, creds.token_dir),
                         ('api.webull.com', 'L1', '/data/trading/webull/live/token'))
        paper = credentials_from_env('paper', paths, {'WEBULL_PAPER_APP_KEY': 'k', 'WEBULL_PAPER_APP_SECRET': 's',
                                                      'WEBULL_OPENAPI_TOKEN_DIR': '/tmp/tok'})
        self.assertEqual((paper.host, paper.token_dir), ('api.sandbox.webull.com', '/tmp/tok'))

    def test_account_type_and_settled_cash(self):
        self.assertEqual(parse_account_type({'account_type': 'CASH'}), 'CASH')
        self.assertEqual(parse_account_type({'account_class': 'INDIVIDUAL_MARGIN'}), 'MARGIN')
        self.assertIsNone(parse_account_type({'account_id': 'x'}))
        bal = {'account_currency_assets': [{'currency': 'USD', 'settled_cash': '900', 'cash_balance': '1000',
                                            'unsettled_cash': '300'}]}
        self.assertEqual(parse_settled_cash(bal), 700.0)      # never more than balance less unsettled

    def test_live_settings(self):
        s = TradeSettings().live_settings()
        self.assertEqual((s.max_position_dollars, s.ext_size_factor, s.max_daily_loss, s.max_risk_per_trade),
                         (100.0, 1.0, 25.0, 25.0))
        self.assertTrue(s.dynamic_positions)
        self.assertEqual((s.max_open_positions, s.position_slots_max, s.max_total_exposure), (5, 5, 500.0))
        self.assertIs(TradeSettings().for_mode('paper').dynamic_positions, False)


class LiveCliTests(unittest.TestCase):
    setUp, tearDown, run_cli = CliTests.setUp, CliTests.tearDown, CliTests.run_cli

    def test_check_live_reads_only(self):
        sdk = FakeSdk('CASH')
        code, out = self.run_cli('check', '--mode', 'live', broker=live_broker(sdk))
        self.assertEqual(code, 0, out)
        self.assertIn('account type CASH', out)
        self.assertIn('usd.settled_cash=1000.50', out)
        self.assertIn('read-only', out)
        self.assertEqual(sdk.calls, [])
        code, out = self.run_cli('check', '--mode', 'live')     # no live keys in the environment
        self.assertEqual(code, 2)
        self.assertIn('WEBULL_LIVE_APP_KEY', out)

    def test_live_cycle_refused(self):
        env = {'OSA_WEBULL_LIVE': 'yes'}
        code, out = self.run_cli('cycle', '--mode', 'live', env=env, broker=live_broker(FakeSdk('CASH')))
        self.assertEqual(code, 2)
        self.assertIn('live switch of webull is off', out)
        with LiveEnabled(self.data):
            code, out = self.run_cli('cycle', '--mode', 'live', env=env, broker=live_broker(FakeSdk('MARGIN')),
                                     bars_loader=lambda s: None)
            self.assertEqual(code, 2)
            self.assertIn('needs a cash account', out)
            code, out = self.run_cli('cycle', '--mode', 'live', env=env, broker=live_broker(FakeSdk()),
                                     bars_loader=lambda s: None)
            self.assertIn('unknown type', out)
            code, out = self.run_cli('cycle', '--mode', 'live', env=env, broker=live_broker(FakeSdk('CASH')),
                                     bars_loader=lambda s: None)
            self.assertEqual(code, 0, out)
            self.assertIn('no plan for today', out)


def index_bars(day, closes, prior_close=100.0, start=(9, 30)) -> pd.DataFrame:
    """5 minute bars of the index ETF: the prior day's last bar, then today's from `start`."""
    t0 = pd.Timestamp(datetime.datetime.combine(day, datetime.time(*start)), tz='America/New_York')
    prior = pd.Timestamp(datetime.datetime.combine(day - datetime.timedelta(days=1), datetime.time(15, 55)),
                         tz='America/New_York')
    idx = [prior] + [t0 + pd.Timedelta(minutes=5 * i) for i in range(len(closes))]
    c = [prior_close] + list(closes)
    return pd.DataFrame({'Open': c, 'High': [x + 0.1 for x in c], 'Low': [x - 0.1 for x in c], 'Close': c,
                         'Volume': [1000] * len(c)}, index=pd.DatetimeIndex(idx))


class ConditionsTests(unittest.TestCase):
    def test_market_trend(self):
        now = at(10, 0)
        self.assertEqual(conditions.market_trend(index_bars(DAY, [100.2, 100.4, 100.6, 100.9]), now, 'regular'),
                         'Bullish')
        self.assertEqual(conditions.market_trend(index_bars(DAY, [99.8, 99.5, 99.2, 98.9]), now, 'regular'),
                         'Bearish')
        self.assertEqual(conditions.market_trend(index_bars(DAY, [100.2, 99.9, 100.1, 99.9]), now, 'regular'),
                         'Neutral')
        self.assertEqual(conditions.market_trend(None, now, 'regular'), 'Neutral')
        pre = index_bars(DAY, [100.5, 100.8, 101.0], start=(7, 0))
        self.assertEqual(conditions.market_trend(pre, at(7, 20), 'pre'), 'Bullish')
        self.assertEqual(conditions.market_trend(pre, at(7, 20), 'regular'), 'Neutral')   # no bars this session

    def test_slots(self):
        s = TradeSettings().live_settings()
        self.assertEqual(conditions.position_slots(s, 'Bullish', 70, 'x', 0, 10000).slots, 5)
        self.assertEqual(conditions.position_slots(s, 'Neutral', 50, 'x', 0, 10000).slots, 2)       # 5 x .6 x .6
        self.assertEqual(conditions.position_slots(s, 'Bearish', 30, 'x', 0, 10000).slots, 0)       # 5 x .3 x .3
        self.assertEqual(conditions.position_slots(s, 'Bullish', None, '', 0, 10000).slots, 3)      # unknown .6
        capped = conditions.position_slots(s, 'Bullish', 70, 'x', 1, 250)
        self.assertEqual((capped.slots, capped.by_capital), (3, 3))           # 1 held + $250 pays for 2 more
        self.assertIn('market Bullish', capped.why())

    def test_session_score_sources(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            self.assertEqual(conditions.session_score(d, 'pre', 5), (None, ''))
            (d / 'sip_confidence.json').write_text(json.dumps({'confidence': {'score': 74.8}}))
            self.assertEqual(conditions.session_score(d, 'pre', 5), (74.8, 'confidence level'))
            days = {f"2026-10-{n}": {'sessions': {'pre': {'status': 'final', 'score': n * 2.0},
                                                  'regular': {'status': 'live', 'score': 99.0}}}
                    for n in (19, 20, 21)}
            (d / 'sip_session_scores.json').write_text(json.dumps({'days': days}))
            self.assertEqual(conditions.session_score(d, 'pre', 2), (41.0, 'last 2 pre sessions'))
            self.assertEqual(conditions.session_score(d, 'regular', 5)[1], 'confidence level')   # live never counts

    def test_trader_uses_the_slots(self):
        h = Harness(settings=v1_settings(dynamic_positions=True))
        try:
            val = h.paths.data_dir / 'screeners' / 'sip' / 'validation'
            val.mkdir(parents=True)
            (val / 'sip_confidence.json').write_text(json.dumps({'confidence': {'score': 30}}))
            bear = index_bars(DAY, [99.8, 99.5, 99.2, 98.9])
            out = h.trader(at(10, 0), bars_loader=lambda s: bear if s == 'SPY' else None).cycle()
            self.assertIn('no new entries', out)
            state_records = h.trader(at(10, 0)).ledger.records
            self.assertEqual(next(r for r in state_records if r['event'] == 'positions')['slots'], 0)
            self.assertIn('0 positions', next(r for r in state_records if r['event'] == 'refused')['reason'])
            (val / 'sip_confidence.json').write_text(json.dumps({'confidence': {'score': 80}}))
            bull = index_bars(DAY, [100.2, 100.4, 100.6, 100.9])
            out = h.trader(at(10, 5), bars_loader=lambda s: bull if s == 'SPY' else None).cycle()
            self.assertIn('entered RUN', out)
        finally:
            h.close()


class LiveReadinessTests(unittest.TestCase):
    setUp, tearDown, run_cli = CliTests.setUp, CliTests.tearDown, CliTests.run_cli

    def test_live_always_skips_account_held(self):
        self.assertTrue(TradeSettings(skip_account_held=False).live_rules().skip_account_held)
        self.assertTrue(TradeSettings(skip_account_held=False).live_settings().skip_account_held)
        self.assertFalse(TradeSettings(skip_account_held=False).for_mode('paper').skip_account_held)

    def test_skips_tickers_held_outside_the_trader(self):
        h = Harness(rows=[plan_row(), plan_row(Ticker='GO', DT_Rank=2)])
        try:
            h.broker.positions = lambda: {'RUN': 7.0}       # the owner's own shares
            out = h.cycle(at(10, 0))
            self.assertIn('entered GO', out)
            self.assertNotIn('RUN', out)
            refused = [r for r in h.trader(at(10, 0)).ledger.records if r['event'] == 'refused']
            self.assertIn('already held in the account', refused[0]['reason'])
        finally:
            h.close()

    def test_preview_rehearsal_places_nothing(self):
        plan = self.data / 'screeners' / 'sip' / 'reports'
        plan.mkdir(parents=True)
        pd.DataFrame([plan_row(), plan_row(Ticker='GO', DT_Rank=2)]).to_csv(plan / 'sip_daytrade_top10.csv',
                                                                           index=False)
        sdk = FakeSdk('CASH')
        previews = []
        sdk.order_v3.preview_order = lambda a, o, client_combo_order_id=None: (previews.append(o),
                                                                               FakeResponse(200, {'ok': 1}))[1]
        # the instrument trading status (tradable.py): live refuses an entry whose status is unknown, so the fake
        # SDK answers list_instruments with OC (open and close) for every symbol asked
        sdk.account_v2.client = object()
        instruments = []

        class FakeInstrument:
            def __init__(self, api):
                pass

            def list_instruments(self, symbols, *a, **kw):
                instruments.append(symbols)
                return FakeResponse(200, {'data': [{'symbol': s, 'status': 'OC'} for s in symbols.split(',')]})

        with mock.patch('webull.data.quotes.instrument.Instrument', FakeInstrument):
            code, out = self.run_cli('cycle', '--mode', 'live', '--preview-only', broker=live_broker(sdk),
                                     bars_loader=lambda s: None)
        self.assertEqual(code, 0, out)
        self.assertEqual(sdk.calls, [])                      # place_order never called
        self.assertTrue(previews)
        self.assertEqual(instruments, ['GO,RUN'])           # one batched lookup for the plan
        self.assertIn('preview', out)
        trading = self.data / 'trading'
        self.assertTrue((trading / 'webull' / 'live_preview' / f"{DAY}.jsonl").exists())
        self.assertFalse((trading / 'webull' / 'live' / f"{DAY}.jsonl").exists())
        self.assertFalse((trading / 'KILL_live').exists())
        self.assertEqual(self.run_cli('cycle', '--mode', 'paper', '--preview-only')[0], 2)


def falling_bars(day, points, start=(4, 0)) -> pd.DataFrame:
    """5 minute bars of one stock: (minutes after start, low, close) points."""
    t0 = pd.Timestamp(datetime.datetime.combine(day, datetime.time(*start)), tz='America/New_York')
    idx = [t0 + pd.Timedelta(minutes=m) for m, _, _ in points]
    return pd.DataFrame({'Open': [c for _, _, c in points], 'High': [c + 0.05 for _, _, c in points],
                         'Low': [lo for _, lo, _ in points], 'Close': [c for _, _, c in points],
                         'Volume': [1000] * len(points)}, index=pd.DatetimeIndex(idx))


class BrokenSetupTests(unittest.TestCase):
    """Working buys are cancelled once the price reaches the stop (IOVA, 2026-10-29 pre-market)."""

    def run_day(self, bars_at, plan=None):
        h = Harness(rows=[plan or plan_row(Entry_Style='Scale in', Buy_Start=9.8, Add_Price=9.5, Stop_Exit=9.2,
                                           Intraday_Last=9.9)])
        outs = []
        for when, bars in bars_at:
            outs.append(h.trader(when, bars_loader=lambda s, b=bars: b).cycle())
        return h, outs

    def test_last_at_the_stop_cancels_the_buys(self):
        h, _ = self.run_day([(at(10, 0), None)])
        try:
            self.assertEqual(len(h.state().open_orders(purpose='entry')), 3)
            # the trader sees the last price at the stop; the dry-run broker is held above the limits, so no
            # buy fills first (it would fill any limit at or over its price)
            h.write([plan_row(Entry_Style='Scale in', Intraday_Last=9.2)])
            orig = h.broker.update_prices
            h.broker.update_prices = lambda prices, now=None: orig({'RUN': 9.9}, now)
            out = h.trader(at(10, 5)).cycle()
            state = h.state()
            self.assertEqual(state.open_orders(purpose='entry'), [])
            broken = [r for r in h.trader(at(10, 5)).ledger.records if r['event'] == 'entry_broken']
            self.assertIn('at or under the stop 9.20', broken[0]['reason'])
            self.assertNotIn('entered', out)
            self.assertIn('no new entries', h.trader(at(10, 10)).cycle())      # not entered again today
        finally:
            h.close()

    def test_a_dip_to_the_stop_between_cycles_cancels(self):
        h, _ = self.run_day([(at(10, 0), None)])
        try:
            orig = h.broker.update_prices
            h.broker.update_prices = lambda prices, now=None: orig({'RUN': 9.9}, now)
            dip = falling_bars(DAY, [(360, 9.85, 9.9), (365, 9.15, 9.6), (370, 9.55, 9.6)])   # 10:00-10:10
            h.trader(at(10, 10), bars_loader=lambda s: dip).cycle()
            broken = [r for r in h.trader(at(10, 10)).ledger.records if r['event'] == 'entry_broken']
            self.assertEqual(broken[0]['low'], 9.15)
            self.assertEqual(h.state().open_orders(purpose='entry'), [])
            before = falling_bars(DAY, [(355, 9.1, 9.9), (365, 9.6, 9.6)])     # a dip before the buys went in
            h2, _ = self.run_day([(at(10, 0), None)])
            try:
                orig2 = h2.broker.update_prices
                h2.broker.update_prices = lambda prices, now=None: orig2({'RUN': 9.9}, now)
                h2.trader(at(10, 10), bars_loader=lambda s: before).cycle()
                self.assertEqual(len(h2.state().open_orders(purpose='entry')), 3)
            finally:
                h2.close()
        finally:
            h.close()

    def test_no_entry_at_the_stop(self):
        h = Harness(rows=[plan_row(Intraday_Last=9.2)])
        try:
            h.cycle(at(10, 0))
            refused = [r for r in h.trader(at(10, 0)).ledger.records if r['event'] == 'refused']
            self.assertIn('at or under the stop', refused[0]['reason'])
        finally:
            h.close()


class QuoteDryRun(DryRunBroker):
    """The dry-run broker with Webull-style quotes for the fast pass."""

    def __init__(self, quotes=None):
        super().__init__(10000.0)
        self.quote_map = quotes or {}

    def quotes(self, symbols):
        return {s: self.quote_map[s] for s in symbols if s in self.quote_map}


class FastPassTests(unittest.TestCase):
    """The trader manager's 30 s pass: fills, exits and stops between cycles, no new entries."""

    def setUp(self):
        self.h = Harness(rows=[plan_row(Entry_Style='Scale in', Intraday_Last=9.9)])
        self.h.broker = QuoteDryRun()

    def tearDown(self):
        self.h.close()

    def test_nothing_open(self):
        self.assertEqual(self.h.trader(at(10, 0)).fast_pass(), 'fast: nothing held or working')

    def test_broken_setup_between_cycles_on_quotes(self):
        self.h.cycle(at(10, 0))
        self.assertEqual(len(self.h.state().open_orders(purpose='entry')), 3)
        orig = self.h.broker.update_prices
        self.h.broker.update_prices = lambda prices, now=None: orig({'RUN': 9.9}, now)   # no dry-run fills
        self.h.broker.quote_map = {'RUN': 9.15}
        out = self.h.trader(datetime.datetime.combine(DAY, datetime.time(10, 0, 30))).fast_pass()
        self.assertIn('prices from Webull quotes', out)
        self.assertEqual(self.h.state().open_orders(purpose='entry'), [])
        self.assertFalse([r for r in self.h.trader(at(10, 1)).ledger.records
                          if r['event'] == 'placed' and r['time'] > f"{DAY}T10:00:10"])   # no new buys

    def test_exits_right_after_a_fill(self):
        self.h.cycle(at(10, 0))
        self.h.broker.quote_map = {'RUN': 9.75}                    # the first chunk (9.80) fills
        out = self.h.trader(datetime.datetime.combine(DAY, datetime.time(10, 0, 30))).fast_pass()
        state = self.h.state()
        self.assertTrue(state.held())
        self.assertTrue(state.open_orders(purpose='exit'))
        self.assertIn('holding 1', out)

    def test_errors_never_count_toward_the_streak(self):
        self.h.cycle(at(10, 0))

        def down(cid):
            raise BrokerError('order detail: connection reset', None, '')
        self.h.broker.order = down
        out = self.h.trader(datetime.datetime.combine(DAY, datetime.time(10, 0, 30))).fast_pass()
        # PROD 11/20: one order's lookup error never stops the sync (nor the pass): the pass goes on
        self.assertIn('fast: holding', out)
        self.assertEqual(self.h.state().error_streak, 0)


class FastCliTests(unittest.TestCase):
    setUp, tearDown, run_cli = CliTests.setUp, CliTests.tearDown, CliTests.run_cli

    def test_fast_without_anything_open_needs_no_broker(self):
        code, out = self.run_cli('fast', '--mode', 'paper')      # no Webull keys in the environment
        self.assertEqual(code, 0, out)
        self.assertIn('nothing held or working', out)
        logs = list((self.data / 'logs').glob('*trader_fast_paper_*.log'))
        self.assertEqual(len(logs), 1)


class RateLimitTests(unittest.TestCase):
    def test_a_429_on_a_read_is_retried_once(self):
        sdk = FakeSdk('CASH')
        calls = []

        def detail(a, c):
            calls.append(c)
            if len(calls) == 1:
                return FakeResponse(429, {'error_code': 'TOO_MANY_REQUESTS', 'message': 'Too many requests'})
            return FakeResponse(200, {'orders': [{'client_order_id': c, 'status': 'SUBMITTED'}]})
        sdk.order_v3.get_order_detail = detail
        broker = WebullBroker(Credentials('k', 's'), 'paper', client=sdk)
        slept = []
        broker.sleep = slept.append
        self.assertEqual(broker.order('c1')['status'], 'SUBMITTED')
        self.assertEqual((len(calls), slept), (2, [broker.RETRY_SEC]))

    def test_orders_are_not_retried(self):
        sdk = FakeSdk('CASH')
        sdk.order_v3.place_order = lambda *a, **k: FakeResponse(429, {'error_code': 'TOO_MANY_REQUESTS'})
        broker = WebullBroker(Credentials('k', 's'), 'paper', client=sdk)
        broker.sleep = lambda s: self.fail('a place is never retried')
        with self.assertRaises(BrokerError):
            broker.place([{'symbol': 'RUN', 'client_order_id': 'x'}])


class OpenOrderSyncTests(unittest.TestCase):
    """A sync asks for the working-order list once and details only for orders that left it."""

    def test_one_list_call_then_details_for_the_rest(self):
        h = Harness(rows=[plan_row(Entry_Style='Scale in')])
        try:
            h.cycle(at(10, 0))
            ids = [o['client_order_id'] for o in h.state().open_orders()]
            self.assertEqual(len(ids), 3)
            broker = h.broker
            details = []
            orig = broker.order
            broker.order = lambda cid: (details.append(cid), orig(cid))[1]
            broker.open_order_map = lambda: {cid: {'status': 'SUBMITTED', 'filled_qty': 0, 'filled_price': None,
                                                   'order_id': 'x'} for cid in ids[:2]}
            h.trader(at(10, 5))._sync()
            self.assertEqual(details, ids[2:])                     # only the one missing from the list
        finally:
            h.close()

    def test_parse_open_orders_reads_oco_legs(self):
        from osa_sip.broker.apis.webull import parse_open_orders
        data = {'data': [{'client_order_id': 'combo', 'combo_type': 'OCO', 'orders': [
            {'client_order_id': 'a', 'status': 'SUBMITTED', 'filled_quantity': '0'},
            {'client_order_id': 'b', 'status': 'PARTIAL_FILLED', 'filled_quantity': '5', 'filled_price': '9.8'}]}]}
        out = parse_open_orders(data)
        self.assertEqual(sorted(out), ['a', 'b'])
        self.assertEqual((out['b']['status'], out['b']['filled_qty'], out['b']['filled_price']),
                         ('PARTIAL_FILLED', 5.0, 9.8))
