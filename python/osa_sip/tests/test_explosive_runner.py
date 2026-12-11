# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Explosive runner mode (P1), the big gainer exit (P2), the open bridge (P4, trader part) and the 3x ETF news-only
exemption (broker/explosive.py, broker/trader.py; design rule 11/05 LABT +306 %: "we need to get this to make money off the
runners"). Offline: python3 -m unittest tests.test_explosive_runner (python/osa_sip).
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

from osa_sip.broker import explosive as X, planner, risk  # noqa: E402
from osa_sip.broker.news_gate import NewsGate  # noqa: E402
from osa_sip.broker.settings import TradeSettings  # noqa: E402
from osa_sip.broker.trader import Trader  # noqa: E402
from test_broker import DAY, Harness, at, plan_row, v1_settings  # noqa: E402

PREV = DAY - datetime.timedelta(days=1)
STEP2 = 'step2 score 40 < 50: align -10'


def runner_bars(path: list, prev_close: float = 10.0, vol: float = 200_000.0, start=datetime.time(9, 30)) -> pd.DataFrame:
    """5 minute bars: yesterday's regular session flat at prev_close, today from `start` one bar per (low, close)
    pair of `path` (open = the previous close, high = max(open, close) + 1 %)."""
    rows = []
    t = datetime.datetime.combine(PREV, datetime.time(9, 30))
    while t.time() < datetime.time(16, 0):
        rows.append((t, prev_close, prev_close * 1.001, prev_close * 0.999, prev_close, 10_000.0))
        t += datetime.timedelta(minutes=5)
    t = datetime.datetime.combine(DAY, start)
    o = prev_close
    for low, close in path:
        rows.append((t, o, max(o, close) * 1.01, low, close, vol))
        o = close
        t += datetime.timedelta(minutes=5)
    df = pd.DataFrame(rows, columns=['t', 'Open', 'High', 'Low', 'Close', 'Volume']).set_index('t')
    return df


# a run from 10 to ~17.6 with higher lows, 9:30-10:15: qualifies at 10:20 (the 10:15 bar closed)
RUN = [(10.0, 11.0), (10.8, 12.0), (11.8, 13.0), (12.6, 13.5), (13.2, 14.5), (14.0, 15.2), (14.8, 16.0),
       (15.6, 16.8), (16.4, 17.6), (17.2, 17.6)]
Q = at(10, 20)
FLAT = [(17.5, 17.6)] * 6                        # 10:20-10:45: the EMA9 catches up
DOWN = RUN + FLAT + [(16.9, 17.0), (16.8, 16.95)]   # 10:50 and 10:55: two closes under the EMA9 (over the stop)


class Pure(unittest.TestCase):
    def setUp(self):
        self.s = TradeSettings()

    def feats(self, path=RUN, now=Q, adv=100_000.0):
        return X.features(runner_bars(path), now, adv)

    def test_defaults(self):
        s = self.s
        self.assertEqual((s.explosive_runner, s.big_gainer_exit, s.open_bridge, s.etf_news_only_exempt),
                         ('on', 'on', True, True))
        self.assertEqual(s.explosive_sessions, ['regular', 'post'])
        self.assertEqual(s.explosive_skip, ['step2', 'vwap_ext', 'direction'])
        live = s.live_rules()
        self.assertEqual((live.explosive_runner, live.big_gainer_exit, live.open_bridge), ('shadow', 'off', False))
        self.assertEqual(s.live_settings().explosive_runner, 'shadow')
        off = dataclasses.replace(s, explosive_runner='off')
        self.assertEqual(off.live_rules().explosive_runner, 'off')

    def test_qualifies(self):
        f = self.feats()
        self.assertEqual(f['bar'], '10:15')
        self.assertGreater(f['gain_pct'], 50)
        self.assertGreater(f['rvol'], 5)
        self.assertTrue(f['higher_lows'])
        self.assertEqual(X.misses(f, self.s, 'regular'), [])
        self.assertEqual(X.misses(f, self.s, 'pre'), ['session pre not in explosive_sessions'])

    def test_misses(self):
        s = self.s
        self.assertIn('no 20 day average volume', X.misses(self.feats(adv=None), s, 'regular'))
        self.assertTrue(any('volume' in m for m in X.misses(self.feats(adv=1_000_000.0), s, 'regular')))
        fade = RUN[:-1] + [(12.0, 12.5)]              # the last bar gives most of it back
        miss = X.misses(self.feats(fade), s, 'regular')
        self.assertTrue(any('of the high' in m for m in miss), miss)
        small = [(10.0, 10.5 + i * 0.05) for i in range(10)]
        self.assertTrue(any(m.startswith('gain') for m in X.misses(self.feats(small), s, 'regular')))
        self.assertIn('no fresh news of its own',
                      X.misses(self.feats(), dataclasses.replace(s, explosive_require_news=True), 'regular'))
        self.assertEqual(X.misses(self.feats(), dataclasses.replace(s, explosive_require_news=True), 'regular',
                                  news=True), [])
        self.assertEqual(X.misses({}, s, 'regular'), ['no bars today or no previous close'])

    def test_vwap_closes_and_reclaim_volume(self):
        s = self.s
        f = self.feats()
        self.assertGreaterEqual(f['vwap_closes'], 2)
        # a dip under the VWAP, then one close back over it: 1 of 2
        dip = [(10.0, 11.0), (10.8, 12.0), (11.8, 13.0), (12.6, 13.5), (13.2, 14.0), (9.0, 9.5), (9.4, 14.6)]
        g = X.features(runner_bars(dip), at(10, 5), 100_000.0)
        self.assertEqual(g['vwap_closes'], 1)
        self.assertTrue(any('closes above VWAP' in m for m in X.misses(g, s, 'regular')))
        self.assertNotIn('closes above VWAP', ' '.join(X.misses(g, dataclasses.replace(s, runner_vwap_closes=1),
                                                                 'regular')))
        # reclaim on falling volume: the reclaim bar's volume under the bar before
        b = runner_bars(dip + [(14.4, 15.0)])
        b.loc[b.index[-2], 'Volume'] = 50_000.0
        h = X.features(b, at(10, 10), 100_000.0)
        self.assertEqual((h['vwap_closes'], h['reclaim_volume_up']), (2, False))
        self.assertIn('VWAP reclaim bar on falling volume', X.misses(h, s, 'regular'))
        self.assertNotIn('VWAP reclaim bar on falling volume',
                         X.misses(h, dataclasses.replace(s, runner_reclaim_volume_rising=False), 'regular'))

    def test_etf_thresholds(self):
        s = self.s
        etf = [(10.0, 10.5), (10.4, 11.0), (10.9, 11.4), (11.2, 11.6), (11.4, 11.9), (11.7, 12.2), (12.0, 12.5)]
        f = X.features(runner_bars(etf), at(10, 5), 300_000.0)          # +25 %, 7 bars at 200K = 4.7x
        self.assertTrue(X.misses(f, s, 'regular'))
        self.assertEqual(X.misses(f, s, 'regular', etf=True), [])
        self.assertEqual(X.thresholds(dataclasses.replace(s, explosive_etf_min_gain_pct=0), True)[0], 50.0)

    def test_levels(self):
        f = self.feats()
        entry = X.entry_price(17.6, self.s)
        self.assertEqual(entry, 17.69)
        stop = X.stop_level(f, entry, self.s)
        self.assertEqual(stop, round(max(f['low3'], f['vwap'] * 0.98, entry * 0.85), 2))
        self.assertLess(stop, entry)
        self.assertEqual(X.cap_level(entry, self.s), 35.38)
        low = dataclasses.replace(self.s, explosive_stop_mode='lowest')
        self.assertEqual(X.stop_level(f, entry, low), round(max(min(f['low3'], f['vwap'] * 0.98), entry * 0.85), 2))
        self.assertLessEqual(X.stop_level(f, entry, low), stop)
        self.assertEqual(X.first_qty(300, 1 / 3), 100)
        self.assertEqual(X.first_qty(2, 1 / 3), 1)
        self.assertEqual(X.first_qty(1, 1 / 3), 1)

    def test_trail(self):
        b = runner_bars(DOWN)
        self.assertIsNone(X.trail_due(b, at(10, 55), Q))         # one close under
        due = X.trail_due(b, at(11, 0), Q)
        self.assertEqual(due['bar'], '10:55')
        self.assertIsNone(X.trail_due(b, at(11, 0), at(10, 55)))       # only one bar since that entry
        self.assertIsNone(X.trail_due(runner_bars(RUN), Q, at(9, 30)))

    def test_gain_pct(self):
        self.assertAlmostEqual(X.gain_pct(runner_bars(RUN), Q), 76.0)
        self.assertEqual(X.gain_pct(None, at(10, 0), {'Gainer_Change': 0.25}), 25.0)
        self.assertIsNone(X.gain_pct(None, at(10, 0), {}))

    def test_partial_pairs(self):
        row = plan_row()
        out = planner.exit_intents('RUN', 30, row, X.PARTIAL, DAY, target_override=19.6, first_frac=1 / 3)
        legs = [(i.leg, i.quantity, i.limit_price or i.stop_price) for i in out]
        self.assertEqual(legs, [('x1t', 10, 10.4), ('x1s', 10, 9.2), ('x2t', 20, 19.6), ('x2s', 20, 9.2)])
        ext = planner.ext_exit_intents('RUN', 30, row, X.PARTIAL, DAY, target_override=19.6, first_frac=1 / 3)
        self.assertEqual([(i.leg, i.quantity, i.limit_price) for i in ext], [('x1t', 10, 10.4), ('x2t', 20, 19.6)])
        # split and target1 unchanged
        self.assertEqual([i.quantity for i in planner.exit_intents('RUN', 30, row, 'split', DAY)], [15, 15, 15, 15])


class Base(unittest.TestCase):
    def setUp(self):
        self.h = Harness([plan_row(Buy_Start=16.5, Add_Price=16.0, Stop_Exit=15.5, Sell_Target_1=17.0,
                                   Sell_Target_2=17.5, Reference_Price=17.6, Close=17.6, Intraday_Last=17.6,
                                   ATR_14=1.0)])
        self.h.settings = v1_settings(max_position_dollars=2000.0, max_risk_per_trade=500.0,
                                      max_total_exposure=5000.0, max_limit_drift_pct=5.0)
        self.h.broker.cash = 10000.0

    def tearDown(self):
        self.h.close()

    def trader(self, when, path=RUN, **over):
        if over:
            self.h.settings = dataclasses.replace(self.h.settings, **over)
        bars = runner_bars(path)
        return self.h.trader(when, bars_loader=lambda s, b=bars: b)

    def run_cycle(self, when=Q, path=RUN, step2=STEP2, vwap='step3 vwap_ext 20.00% > 8%', **over):
        t = self.trader(when, path, **over)
        with mock.patch.object(Trader, '_pre_buy', return_value=step2), \
                mock.patch.object(Trader, '_explosive_daily', return_value=(100_000.0, None)), \
                mock.patch.object(Trader, '_vwap_ext_gate', return_value=(vwap, False)):
            t.cycle()
        return t

    def records(self, event, when=at(16, 0)):
        return [r for r in self.h.trader(when).ledger.records if r['event'] == event]

    def buys(self):
        return [r['intent'] for r in self.records('placed') if r['intent']['purpose'] == 'entry']


class RunnerOn(Base):
    def test_on_skips_step2_and_vwap_ext_half_size(self):
        self.run_cycle()
        b = self.buys()
        self.assertEqual(len(b), 1, self.records('refused'))
        self.assertEqual(b[0]['limit_price'], X.entry_price(17.6, self.h.settings))
        self.assertLessEqual(b[0]['quantity'] * b[0]['limit_price'], 1000.0 + 0.01)    # half of 2,000
        rm = self.records('runner_mode')[0]
        self.assertEqual(rm['skipped'], [STEP2, 'step3 vwap_ext 20.00% > 8%'])
        lv = self.records('entry_levels')[0]['levels']
        self.assertEqual(lv['Exit_Plan'], X.RUNNER)
        self.assertEqual(lv['Trail_Cap'], X.cap_level(b[0]['limit_price'], self.h.settings))

    def test_direction_bearish_skipped(self):
        self.h.write([plan_row(Buy_Start=16.5, Add_Price=16.0, Stop_Exit=15.5, Sell_Target_1=17.0, Sell_Target_2=17.5,
                               Reference_Price=17.6, Close=17.6, Intraday_Last=17.6, ATR_14=1.0, Direction='Bearish')])
        self.run_cycle()
        self.assertEqual(len(self.buys()), 1, self.records('refused'))
        self.assertEqual(self.records('entry_levels')[0]['levels']['Direction'], 'Runner')
        self.h.close()
        self.setUp()
        self.h.write([plan_row(Buy_Start=16.5, Add_Price=16.0, Stop_Exit=15.5, Sell_Target_1=17.0, Sell_Target_2=17.5,
                               Reference_Price=17.6, Close=17.6, Intraday_Last=17.6, ATR_14=1.0, Direction='Bearish')])
        self.run_cycle(explosive_skip=['step2', 'vwap_ext'])
        self.assertFalse(self.buys())
        self.assertEqual(self.records('refused')[0]['reason'], 'daily direction is bearish')

    def test_off_and_not_qualified_refuse(self):
        self.run_cycle(explosive_runner='off')
        self.assertFalse(self.buys())
        self.assertEqual(self.records('refused')[0]['reason'], STEP2)
        self.assertFalse(self.records('runner_mode') + self.records('runner_shadow'))

    def test_step1_and_override_still_refuse(self):
        self.run_cycle(step2='override block: manual (by the owner, until x)')
        self.assertFalse(self.buys())

    def test_kill_switch_still_stops(self):
        self.h.paths.kill_file.parent.mkdir(parents=True, exist_ok=True)
        t = self.trader(Q)
        t.kill.trip('test', Q)
        with mock.patch.object(Trader, '_pre_buy', return_value=STEP2), \
                mock.patch.object(Trader, '_explosive_daily', return_value=(100_000.0, None)):
            t.cycle()
        self.assertFalse(self.buys())

    def fill_all(self, when):
        t = self.h.trader(when)
        for o in t.ledger.state().open_orders(purpose='entry'):
            t.ledger.append('status', client_order_id=o['client_order_id'], ticker=o['ticker'], status='FILLED',
                            filled_qty=o['quantity'], filled_price=o['limit_price'])

    def test_exits_cap_and_trail(self):
        self.run_cycle()
        self.fill_all(at(10, 21))
        with mock.patch.object(Trader, '_pre_buy', return_value=''):
            self.trader(at(10, 25), RUN + [(17.5, 17.6)]).cycle()
        ex = [r['intent'] for r in self.records('placed') if r['intent']['purpose'] == 'exit']
        tgt = [i for i in ex if i['order_type'] == 'LIMIT']
        stp = [i for i in ex if i['order_type'] == 'STOP_LOSS']
        lv = self.records('entry_levels')[0]['levels']
        self.assertEqual([i['limit_price'] for i in tgt], [lv['Trail_Cap']])     # no Target 1 sale
        self.assertEqual([i['stop_price'] for i in stp], [lv['Stop_Exit']])
        self.assertEqual(self.records('exit_mode')[0]['mode'], X.RUNNER)
        with mock.patch.object(Trader, '_pre_buy', return_value=''):
            self.trader(at(11, 0), DOWN).cycle()
        pe = [r for r in self.records('plan_exit') if r.get('exit_plan') == X.RUNNER]
        self.assertTrue(pe and 'closes under EMA9' in pe[0]['reason'], self.records('plan_exit'))


class RunnerShadow(Base):
    def test_shadow_changes_nothing_and_follows_up(self):
        self.run_cycle(explosive_runner='shadow')
        self.assertFalse(self.buys())
        self.assertEqual(self.records('refused')[0]['reason'], STEP2)
        sh = self.records('runner_shadow')
        self.assertEqual(len(sh), 1)
        self.assertEqual(sh[0]['entry'], X.entry_price(17.6, self.h.settings))
        self.assertGreater(sh[0]['shares'], 0)
        self.assertIn('EMA9', sh[0]['exit_plan'])
        self.run_cycle(at(10, 25), RUN + [(17.5, 17.6)], explosive_runner='shadow')
        self.assertEqual(len(self.records('runner_shadow')), 1)                 # one open shadow per ticker
        self.assertFalse(self.records('runner_shadow_exit'))
        self.run_cycle(at(11, 0), DOWN, explosive_runner='shadow')
        ex = self.records('runner_shadow_exit')
        self.assertEqual(len(ex), 1)
        self.assertEqual(ex[0]['why'], '2 5m closes under EMA9')
        self.assertEqual(ex[0]['exit'], 16.95)
        self.assertAlmostEqual(ex[0]['pnl'], round(sh[0]['shares'] * (16.95 - sh[0]['entry']), 2))

    def test_shadow_stop(self):
        self.run_cycle(explosive_runner='shadow')
        sh = self.records('runner_shadow')[0]
        crash = RUN + [(sh['stop'] - 1.0, sh['stop'] - 0.5)]
        self.run_cycle(at(10, 25), crash, explosive_runner='shadow')
        ex = self.records('runner_shadow_exit')
        self.assertEqual((ex[0]['why'], ex[0]['exit']), ('stop', sh['stop']))


class BigGainer(Base):
    def setUp(self):
        super().setUp()
        self.h.settings = dataclasses.replace(self.h.settings, explosive_runner='off')
        self.h.write([plan_row(Buy_Start=17.6, Add_Price=17.3, Stop_Exit=16.6, Sell_Target_1=18.2, Sell_Target_2=18.6,
                               Reference_Price=17.6, Close=17.6, Intraday_Last=17.6, ATR_14=1.0)])

    def test_partial_exit_then_trail(self):
        self.run_cycle(step2='', vwap='')
        self.assertTrue(self.buys())
        lv = self.records('entry_levels')[0]['levels']
        self.assertEqual(lv['Exit_Plan'], X.PARTIAL)
        t = self.h.trader(at(10, 21))
        for o in t.ledger.state().open_orders(purpose='entry'):
            t.ledger.append('status', client_order_id=o['client_order_id'], ticker=o['ticker'], status='FILLED',
                            filled_qty=o['quantity'], filled_price=o['limit_price'])
        shares = t.ledger.state().held()['RUN'].shares
        with mock.patch.object(Trader, '_pre_buy', return_value=''):
            self.trader(at(10, 25), RUN + [(17.5, 17.6)]).cycle()
        ex = [r['intent'] for r in self.records('placed') if r['intent']['purpose'] == 'exit']
        tg = {i['leg']: (i['quantity'], i['limit_price']) for i in ex if i['order_type'] == 'LIMIT'}
        q1 = X.first_qty(shares, self.h.settings.big_gainer_t1_frac)
        self.assertEqual(tg, {'x1t': (q1, 18.2), 'x2t': (shares - q1, lv['Trail_Cap'])})
        # before Target 1: no trail
        down = DOWN
        t = self.trader(at(11, 0), down)
        self.assertEqual(t._trail_due('RUN', X.PARTIAL, t.ledger.state()), '')
        x1 = next(o for o in t.ledger.state().open_orders('RUN', 'exit') if o['leg'] == 'x1t')
        t.ledger.append('status', client_order_id=x1['client_order_id'], ticker='RUN', status='FILLED',
                        filled_qty=x1['quantity'], filled_price=x1['limit_price'])
        t = self.trader(at(11, 0), down)
        self.assertIn('big gainer rest', t._trail_due('RUN', X.PARTIAL, t.ledger.state()))

    def test_small_gainer_keeps_its_exits(self):
        flat = [(10.0, 10.1 + i * 0.02) for i in range(10)]
        self.h.write([plan_row(Buy_Start=10.28, Add_Price=10.1, Stop_Exit=9.8, Sell_Target_1=10.6, Sell_Target_2=10.9,
                               Reference_Price=10.28, Close=10.28, Intraday_Last=10.28)])
        self.run_cycle(path=flat, step2='', vwap='')
        lv = self.records('entry_levels')
        self.assertTrue(lv and not lv[0]['levels'].get('Exit_Plan'), lv)

    def test_off(self):
        self.run_cycle(step2='', vwap='', big_gainer_exit='off')
        self.assertFalse(self.records('entry_levels')[0]['levels'].get('Exit_Plan'))


class BigGainerCapOff(BigGainer):
    """explosive_cap_pct 100000 (personal core 11/27, no hard caps): the runner shares get no cap sell, only a plain
    stop in the regular session (leg xrs) next to the Target 1 pair; the exits are not re-placed every cycle."""
    def setUp(self):
        super().setUp()
        self.h.settings = dataclasses.replace(self.h.settings, explosive_cap_pct=100000.0)

    def test_partial_exit_then_trail(self):
        self.run_cycle(step2='', vwap='')
        lv = self.records('entry_levels')[0]['levels']
        self.assertEqual(lv['Exit_Plan'], X.PARTIAL)
        self.assertTrue(X.cap_off(lv['Trail_Cap'], 17.6))
        t = self.h.trader(at(10, 21))
        for o in t.ledger.state().open_orders(purpose='entry'):
            t.ledger.append('status', client_order_id=o['client_order_id'], ticker=o['ticker'], status='FILLED',
                            filled_qty=o['quantity'], filled_price=o['limit_price'])
        shares = t.ledger.state().held()['RUN'].shares
        with mock.patch.object(Trader, '_pre_buy', return_value=''):
            self.trader(at(10, 25), RUN + [(17.5, 17.6)]).cycle()
            self.trader(at(10, 30), RUN + [(17.5, 17.6), (17.55, 17.6)]).cycle()
        ex = [r['intent'] for r in self.records('placed') if r['intent']['purpose'] == 'exit']
        q1 = X.first_qty(shares, self.h.settings.big_gainer_t1_frac)
        got = sorted((i['leg'], i['order_type'], i['quantity'], i['combo_type']) for i in ex)
        self.assertEqual(got, [('x1s', 'STOP_LOSS', q1, 'OCO'), ('x1t', 'LIMIT', q1, 'OCO'),
                               ('xrs', 'STOP_LOSS', shares - q1, 'NORMAL')])      # once: no re-place churn
        self.assertFalse([r for r in self.records('cancel_requested') if r.get('ticker') == 'RUN'])

    def test_pure(self):
        self.assertFalse(X.cap_off(None, 2.74))
        self.assertFalse(X.cap_off(5.48, 2.74))                 # the 100% default cap is a real cap
        self.assertTrue(X.cap_off(2742.74, 2.74))
        row = plan_row()
        out = planner.exit_intents('RUN', 30, row, X.PARTIAL, DAY, target_override=2742.74, first_frac=1 / 3)
        out = planner.drop_runner_cap(out, 'x2', DAY, 1)
        self.assertEqual([(i.leg, i.quantity, i.combo_type) for i in out],
                         [('x1t', 10, 'OCO'), ('x1s', 10, 'OCO'), ('xrs', 20, 'NORMAL')])
        ext = planner.ext_exit_intents('RUN', 30, row, X.PARTIAL, DAY, target_override=2742.74, first_frac=1 / 3)
        self.assertEqual([i.leg for i in planner.drop_runner_cap(ext, 'x2', DAY, 1)], ['x1t'])
        run = planner.ext_exit_intents('RUN', 30, {**row, 'Sell_Target_1': 2742.74}, 'target1', DAY)
        self.assertEqual(planner.drop_runner_cap(run, 'x1', DAY, 1), [])


class OpenBridge(unittest.TestCase):
    def test_windows(self):
        s = TradeSettings(extended_hours=True, pre_entry_end='09:25')
        self.assertEqual(risk.entry_window(s, 'pre'), ('04:00', '09:30'))
        self.assertTrue(risk.bridge_open(s, 'regular', at(9, 31)))
        self.assertFalse(risk.bridge_open(s, 'regular', at(9, 35)))
        off = dataclasses.replace(s, open_bridge=False)
        self.assertEqual(risk.entry_window(off, 'pre'), ('04:00', '09:25'))
        self.assertFalse(risk.bridge_open(off, 'regular', at(9, 31)))
        self.assertFalse(risk.bridge_open(dataclasses.replace(s, extended_hours=False), 'regular', at(9, 31)))

    def test_bridge_trades_only_the_pre_rows(self):
        h = Harness()
        try:
            h.settings = v1_settings(extended_hours=True, explosive_runner='off', big_gainer_exit='off')
            pre = h.paths.session_plan_file('pre')
            pre.parent.mkdir(parents=True, exist_ok=True)
            pd.DataFrame([plan_row(Ticker='PRE', Session_Phase='pre')]).to_csv(pre, index=False)
            reg = h.paths.session_plan_file('regular')
            pd.DataFrame([plan_row(Ticker='REG', Session_Phase='regular')]).to_csv(reg, index=False)
            t = h.trader(at(9, 31), session_plans=True)
            rows = t._todays_plan()
            self.assertEqual({r['Ticker']: r.get('Carried_From') for r in rows}, {'REG': None, 'PRE': 'pre'})
            seen = {}

            def enter(self_, plan, prices):
                seen['plan'] = [r['Ticker'] for r in plan]
                return []
            with mock.patch.object(Trader, '_enter', enter):
                t.cycle()
            self.assertEqual(seen.get('plan'), ['PRE'])
            seen.clear()
            h.settings = dataclasses.replace(h.settings, open_bridge=False)
            with mock.patch.object(Trader, '_enter', enter):
                h.trader(at(9, 32), session_plans=True).cycle()
            self.assertNotIn('plan', seen)                      # no entries 9:30-9:35 without the bridge
        finally:
            h.close()


class PriceTier(unittest.TestCase):
    def test_tier(self):
        h = Harness()
        try:
            h.settings = v1_settings(price_tier_max=10.0)
            self.assertEqual((TradeSettings().price_tier_max, TradeSettings().price_tier_sessions), (10.0, 'all'))
            t = h.trader(at(10, 0))
            with mock.patch.object(Trader, '_fast_etf', return_value=False), \
                    mock.patch.object(X, 'premium_names', return_value=set()):
                self.assertEqual(t._price_tier_reason('RUN', plan_row(Buy_Start=9.8)), '')
                self.assertEqual(t._price_tier_reason('BIG', plan_row(Buy_Start=25.0)),
                                 'price tier: over $10, not premium (25.00)')
                self.assertEqual(t._price_tier_reason('BIG', plan_row(Buy_Start=25.0, Premium_Slot=1)), '')
                self.assertEqual(t._price_tier_reason('BIG', plan_row(Buy_Start=25.0, Premium_Slot='nan')),
                                 'price tier: over $10, not premium (25.00)')
                t.settings = dataclasses.replace(t.settings, price_tier_sessions='pre')
                self.assertEqual(t._price_tier_reason('BIG', plan_row(Buy_Start=25.0)), '')    # regular: off
                h.settings = dataclasses.replace(h.settings, price_tier_sessions='pre')
                self.assertIn('price tier', h.trader(at(8, 0))._price_tier_reason('BIG', plan_row(Buy_Start=25.0)))
                t.settings = dataclasses.replace(t.settings, price_tier_max=0)
                self.assertEqual(t._price_tier_reason('BIG', plan_row(Buy_Start=25.0)), '')
            with mock.patch.object(Trader, '_fast_etf', return_value=False), \
                    mock.patch.object(X, 'premium_names', return_value=set()):
                t2 = h.trader(at(10, 0))
                t2.settings = dataclasses.replace(t2.settings, price_tier_sessions='all', price_tier_max=10.0)
                for col in ('Gainer_Slot', 'News_Slot', 'Etf_Slot', 'Pick_Slot'):
                    self.assertEqual(t2._price_tier_reason('BIG', plan_row(Buy_Start=25.0, **{col: True})), '', col)
                self.assertIn('price tier', t2._price_tier_reason('BIG', plan_row(Buy_Start=25.0, Gainer_Slot='nan')))
                for kw in ({'Gainer_Change': 0.6}, {'News_Hot_Rating': 'up_lot'}, {'Source': 'Finviz gainers'},
                           {'Source': 'News hot'}):
                    self.assertEqual(t2._price_tier_reason('BIG', plan_row(Buy_Start=25.0, **kw)), '', kw)
                self.assertIn('price tier', t2._price_tier_reason('BIG', plan_row(Buy_Start=25.0, Source='Movers',
                                                                                  Gainer_Change='nan')))
                t2.settings = dataclasses.replace(t2.settings, price_tier_exempt='news')
                self.assertIn('price tier', t2._price_tier_reason('BIG', plan_row(Buy_Start=25.0, Gainer_Slot=True)))
                self.assertIn('price tier', t2._price_tier_reason('BIG', plan_row(Buy_Start=25.0, Gainer_Change=0.6)))
            X._PREMIUM_CACHE.clear()
            self.assertEqual(X.premium_names(h.paths.data_dir), set(X.PREMIUM_SEED))     # no file: the seed
            X._PREMIUM_CACHE.clear()
            with mock.patch.object(Trader, '_fast_etf', return_value=True):
                self.assertEqual(h.trader(at(10, 0))._price_tier_reason('SOXS', plan_row(Buy_Start=25.0)), '')
            with mock.patch.object(Trader, '_fast_etf', return_value=False), \
                    mock.patch.object(X, 'premium_names', return_value={'PLTR'}):
                self.assertEqual(h.trader(at(10, 0))._price_tier_reason('PLTR', plan_row(Buy_Start=150.0)), '')
        finally:
            h.close()


class TierSizing(unittest.TestCase):
    def test_shares(self):
        h = Harness()
        try:
            h.settings = v1_settings(tier_sizing='on')
            t = h.trader(at(10, 0))
            self.assertEqual(t._tier_shares(plan_row(Buy_Start=0.33), t.settings, False), 1000)
            self.assertEqual(t._tier_shares(plan_row(Buy_Start=0.33, Session_Volume=10_000), t.settings, False), 500)
            self.assertEqual(t._tier_shares(plan_row(Buy_Start=25.0), t.settings, False), 0)     # premium: risk
            self.assertEqual(t._tier_shares(plan_row(Buy_Start=0.33), t.settings, True), 0)      # own models
            t.settings = dataclasses.replace(t.settings, runner_ladder_shares=[], tier_shares=2000)
            self.assertEqual(t._tier_shares(plan_row(Buy_Start=0.33), t.settings, False), 2000)
            t.settings = dataclasses.replace(t.settings, tier_sizing='off')
            self.assertEqual(t._tier_shares(plan_row(Buy_Start=0.33), t.settings, False), 0)
            self.assertEqual(TradeSettings(tier_sizing='on').live_rules().tier_sizing, 'off')
        finally:
            h.close()


class EtfNewsOnly(unittest.TestCase):
    def test_gate_skips_news_only_for_a_fast_etf(self):
        h = Harness()
        try:
            h.settings = v1_settings(news_only_sessions=['pre'])
            t = h.trader(at(8, 0))
            with mock.patch.object(NewsGate, '_finder', return_value=lambda tk, r: None):
                with mock.patch.object(Trader, '_fast_etf', return_value=False):
                    self.assertIn('news_only_sessions (pre)', t._gate_reason('SOXS', 'long', 'pre'))
                with mock.patch.object(Trader, '_fast_etf', return_value=True):
                    self.assertEqual(t._gate_reason('SOXS', 'long', 'pre'), '')
                    t.settings = dataclasses.replace(t.settings, etf_news_only_exempt=False)
                    self.assertIn('news_only_sessions (pre)', t._gate_reason('SOXS', 'long', 'pre'))
        finally:
            h.close()

    def test_fast_etfs_reads_the_effective_file(self):
        import json
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 'var' / 'osa_sip_run_cpp'
            p.mkdir(parents=True)
            now = datetime.datetime.now().astimezone()
            (p / 'etf_effective.json').write_text(json.dumps({'selected': ['SOXS', 'SOXL'],
                                                              'generated_epoch': now.timestamp()}))
            X._ETF_CACHE.clear()
            self.assertTrue({'SOXS', 'SOXL'} <= X.fast_etfs(now, d))
            X._ETF_CACHE.clear()


if __name__ == '__main__':
    unittest.main()
