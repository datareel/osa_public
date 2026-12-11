# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The 11/23 book rules (settings.py, Trader._book_gate; claude_code_docs OSA_BOOK_PROFITABILITY_REVIEW_20261123):
max_stop_pct, min_entry_reward_risk, max_losses_per_day and no_reentry_after_stop, and the regime overlays
(TradeSettings.regime_overlays, market_regime.trend_state). Every default keeps the behaviour before.
Offline: python3 -m unittest tests.test_book_rules (python/osa_sip).
"""

import json
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

from osa_sip import market_regime  # noqa: E402
from osa_sip.broker.ledger import DayState, Holding  # noqa: E402
from osa_sip.broker.planner import OrderIntent  # noqa: E402
from osa_sip.broker.settings import TradeConfigError, TradePaths, TradeSettings  # noqa: E402
from osa_sip.broker.trader import Trader  # noqa: E402
from test_broker import at  # noqa: E402
from test_exit_trail import Base  # noqa: E402
from test_explosive_runner import RUN  # noqa: E402


def gate(settings, ticker, row, intents, state):
    return Trader._book_gate(types.SimpleNamespace(settings=settings), ticker, row, intents, state)


def buy(q, p):
    return OrderIntent(ticker='X', leg='b1', side='BUY', order_type='LIMIT', quantity=q, client_order_id='c', limit_price=p)


def state_with(**closed):
    st = DayState()
    for t, pnl in closed.items():
        h = Holding()
        h.buy(100, 10.0)
        h.sell(100, 10.0 + pnl / 100)
        st.holdings[t] = h
    return st


class Defaults(unittest.TestCase):
    def test_defaults_off(self):
        d = TradeSettings()
        self.assertEqual((d.max_stop_pct, d.min_entry_reward_risk, d.max_losses_per_day, d.no_reentry_after_stop,
                          d.regime_overlays, d.regime_state), (0.0, 0.0, 0, False, {}, ''))
        row = {'Stop_Exit': 5.0, 'Sell_Target_1': 10.5}
        self.assertEqual(gate(d, 'A', row, [buy(100, 10.0)], state_with(B=-50, C=-20)), '')


class BookGate(unittest.TestCase):
    def s(self, **kw):
        return TradeSettings(**kw)

    def test_max_stop_pct(self):
        row = {'Stop_Exit': 9.0, 'Sell_Target_1': 12.0}
        self.assertEqual(gate(self.s(max_stop_pct=10), 'A', row, [buy(100, 10.0)], DayState()), '')
        why = gate(self.s(max_stop_pct=6), 'A', row, [buy(100, 10.0)], DayState())
        self.assertIn('10.0% under the average buy 10', why)
        self.assertIn('max_stop_pct 6', why)

    def test_average_of_the_legs(self):
        row = {'Stop_Exit': 9.0}
        # 100 @ 10 and 300 @ 9.5: average 9.625, stop 6.49% under
        self.assertIn('6.5%', gate(self.s(max_stop_pct=6), 'A', row, [buy(100, 10.0), buy(300, 9.5)], DayState()))
        self.assertEqual(gate(self.s(max_stop_pct=7), 'A', row, [buy(100, 10.0), buy(300, 9.5)], DayState()), '')

    def test_min_entry_reward_risk(self):
        row = {'Stop_Exit': 9.5, 'Sell_Target_1': 10.9}
        self.assertEqual(gate(self.s(min_entry_reward_risk=1.5), 'A', row, [buy(100, 10.0)], DayState()), '')
        self.assertIn('reward:risk 1.80', gate(self.s(min_entry_reward_risk=2), 'A', row, [buy(100, 10.0)], DayState()))

    def test_missing_levels_never_block(self):
        s = self.s(max_stop_pct=1, min_entry_reward_risk=5)
        self.assertEqual(gate(s, 'A', {}, [buy(100, 10.0)], DayState()), '')
        self.assertEqual(gate(s, 'A', {'Stop_Exit': 9.0}, [], DayState()), '')
        self.assertEqual(gate(s, 'A', {'Stop_Exit': 11.0}, [buy(100, 10.0)], DayState()), '')

    def test_max_losses_per_day(self):
        st = state_with(B=-50, C=30)
        self.assertEqual(gate(self.s(max_losses_per_day=2), 'A', {}, [buy(1, 1.0)], st), '')
        st = state_with(B=-50, C=-30)
        self.assertEqual(gate(self.s(max_losses_per_day=2), 'A', {}, [buy(1, 1.0)], st),
                         '2 losing trades today (max_losses_per_day 2)')

    def test_open_positions_are_not_losses(self):
        st = DayState()
        h = Holding(); h.buy(100, 10.0); h.sell(50, 9.0)
        st.holdings['B'] = h
        self.assertEqual(gate(self.s(max_losses_per_day=1), 'A', {}, [buy(1, 1.0)], st), '')

    def test_no_reentry_after_stop(self):
        st = state_with(B=-50, C=40)
        s = self.s(no_reentry_after_stop=True)
        self.assertEqual(gate(s, 'B', {}, [buy(1, 1.0)], st), 'B closed at a loss today (no_reentry_after_stop)')
        self.assertEqual(gate(s, 'C', {}, [buy(1, 1.0)], st), '')
        self.assertEqual(gate(self.s(), 'B', {}, [buy(1, 1.0)], st), '')

    def test_validation(self):
        with tempfile.TemporaryDirectory() as d:
            for bad in ({'max_stop_pct': -1}, {'min_entry_reward_risk': 'x'}, {'max_losses_per_day': 1.5},
                        {'no_reentry_after_stop': 'yes'}):
                p = Path(d) / 't.json'
                p.write_text(json.dumps(bad))
                with self.assertRaises(TradeConfigError, msg=bad):
                    TradeSettings.load(p)


class InTheCycle(Base):
    """The exit trail harness's RUN row bought at 10:20: a tight max_stop_pct refuses it, the defaults buy."""

    def test_defaults_buy(self):
        self.bought()

    def test_max_stop_pct_refuses(self):
        self.cycle(at(10, 20), RUN, max_stop_pct=0.01)
        self.cycle(at(10, 21), RUN, max_stop_pct=0.01)
        reasons = [r['reason'] for r in self.records('refused')]
        self.assertTrue(any('max_stop_pct' in r for r in reasons), reasons)


REGIME = {'drawdown_pct': 7.2, 'last_close': 722.98, 'sma50': 760.03, 'sma200': 730.28, 'state': 'bull'}


class Trend(unittest.TestCase):
    def test_states(self):
        ts = market_regime.trend_state
        self.assertEqual(ts(None), 'unknown')
        self.assertEqual(ts({'drawdown_pct': 2, 'last_close': 110, 'sma50': 105, 'sma200': 100}), 'bull')
        self.assertEqual(ts({'drawdown_pct': 2, 'last_close': 104, 'sma50': 105, 'sma200': 100}), 'pullback')
        self.assertEqual(ts({'drawdown_pct': 6, 'last_close': 110, 'sma50': 105, 'sma200': 100}), 'pullback')
        self.assertEqual(ts(REGIME), 'correction')
        self.assertEqual(ts({'drawdown_pct': 12, 'last_close': 110, 'sma50': 105, 'sma200': 100}), 'correction')
        self.assertEqual(ts({'drawdown_pct': 12, 'last_close': 95, 'sma50': 98, 'sma200': 100}), 'bear')
        self.assertEqual(ts({'drawdown_pct': 21}), 'bear')
        self.assertEqual(ts({**REGIME, 'override': 'bull'}), 'bull')


class Overlays(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name)
        (self.d / 'trading').mkdir()
        (self.d / 'var' / 'market_regime').mkdir(parents=True)
        (self.d / 'var' / 'market_regime' / 'regime.json').write_text(json.dumps(REGIME))
        env = {k: v for k, v in os.environ.items() if k not in ('OSA_REGIME_STATE', 'OSA_CORE_MAIN_DATA')}
        self.env = mock.patch.dict(os.environ, env, clear=True)
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def load(self, doc):
        (self.d / 'trading' / 'trade_settings_paper.json').write_text(json.dumps(doc))
        return TradeSettings.load_for_mode(TradePaths(self.d), 'paper')

    def test_the_state_layer_is_laid_over(self):
        s = self.load({'max_risk_per_trade': 100.0, 'regime_overlays': {
            'correction': {'max_risk_per_trade': 50.0, 'goal_trades_per_day': 2}, 'bull': {'max_risk_per_trade': 150.0}}})
        self.assertEqual((s.regime_state, s.max_risk_per_trade, s.goal_trades_per_day), ('correction', 50.0, 2))

    def test_no_layer_for_the_state(self):
        s = self.load({'max_risk_per_trade': 100.0, 'regime_overlays': {'bear': {'max_risk_per_trade': 25.0}}})
        self.assertEqual((s.regime_state, s.max_risk_per_trade), ('', 100.0))

    def test_env_state_and_unknown_keys(self):
        with mock.patch.dict(os.environ, {'OSA_REGIME_STATE': 'bull'}):
            with self.assertLogs('osa_sip.broker', 'WARNING'):
                s = self.load({'regime_overlays': {'bull': {'max_risk_per_trade': 150.0, 'bogus': 1, 'live_max_daily_loss': 1}}})
        self.assertEqual((s.regime_state, s.max_risk_per_trade), ('bull', 150.0))

    def test_overlay_values_are_validated(self):
        with self.assertRaises(TradeConfigError):
            self.load({'regime_overlays': {'correction': {'max_stop_pct': -2}}})
        with self.assertRaises(TradeConfigError):
            self.load({'regime_overlays': {'crash': {'max_risk_per_trade': 1.0}}})
        with self.assertRaises(TradeConfigError):
            self.load({'regime_overlays': {'correction': 5}})

    def test_candidate_reads_the_main_regime(self):
        main = self.d
        core = self.d / 'cores' / 'x'
        (core / 'trading').mkdir(parents=True)
        (core / 'trading' / 'trade_settings_paper.json').write_text(json.dumps(
            {'regime_overlays': {'correction': {'max_risk_per_trade': 40.0}}}))
        s = TradeSettings.load_for_mode(TradePaths(core), 'paper')
        self.assertEqual(s.regime_state, '')
        with mock.patch.dict(os.environ, {'OSA_CORE_MAIN_DATA': str(main)}):
            s = TradeSettings.load_for_mode(TradePaths(core), 'paper')
        self.assertEqual((s.regime_state, s.max_risk_per_trade), ('correction', 40.0))


if __name__ == '__main__':
    unittest.main()


class OverlayParityCpp(unittest.TestCase):
    """The C++ loader (osa_prod cpp/osa_trader/settings.h via cpp/bin/osa_trader_rules) gives the same settings or the
    same refusal as the Python one for every overlay case (OSA_PROD_REPO, default ~/git/osa_prod)."""

    def test_same_as_python(self):
        import random
        import test_trader_settings_cpp as P
        if not os.access(P.BIN, os.X_OK):
            self.skipTest(f"{P.BIN} is not built")
        cases = [
            {'max_risk_per_trade': 100.0, 'regime_overlays': {'correction': {'max_risk_per_trade': 50.0, 'goal_trades_per_day': 2}}},
            {'regime_overlays': {'bear': {'max_risk_per_trade': 25.0}}},
            {'regime_overlays': {'correction': {'bogus': 1, 'live_max_daily_loss': 3, 'max_stop_pct': 6}}},
            {'regime_overlays': {'correction': {'max_stop_pct': -2}}},
            {'regime_overlays': {'crash': {'max_risk_per_trade': 1.0}}},
            {'regime_overlays': {'correction': 5}},
            {'regime_overlays': {}},
            {'max_stop_pct': 6.0, 'min_entry_reward_risk': 2, 'max_losses_per_day': 2, 'no_reentry_after_stop': True},
        ]
        regimes = [REGIME, {'drawdown_pct': 2, 'last_close': 110, 'sma50': 105, 'sma200': 100},
                   {'drawdown_pct': 21}, None]
        with tempfile.TemporaryDirectory() as tmp:
            want, cs = [], []
            for i, (doc, reg) in enumerate((d, g) for d in cases for g in regimes):
                d = Path(tmp) / f'd{i}'
                (d / 'trading').mkdir(parents=True)
                if reg is not None:
                    (d / 'var' / 'market_regime').mkdir(parents=True)
                    (d / 'var' / 'market_regime' / 'regime.json').write_text(json.dumps(reg))
                (d / 'trading' / 'trade_settings_paper.json').write_text(json.dumps(doc))
                with mock.patch.dict(os.environ, {}, clear=False):
                    os.environ.pop('OSA_REGIME_STATE', None)
                    os.environ.pop('OSA_CORE_MAIN_DATA', None)
                    want.append(P.py_load(lambda d=d: TradeSettings.load_for_mode(TradePaths(d), 'paper')))
                cs.append(('settings.load_for_mode', {'data_dir': str(d), 'mode': 'paper'}))
            env = {k: v for k, v in os.environ.items() if k not in ('OSA_REGIME_STATE', 'OSA_CORE_MAIN_DATA')}
            with mock.patch.dict(os.environ, env, clear=True):
                got = P.run_cpp(cs)
        bad = []
        for (fn, a), w, g in zip(cs, want, got):
            if 'error' in w:
                if g['ok'] and 'config_error' not in g['result']:
                    bad.append(f"{a}: py raised ({w}), cpp loaded")
            elif not g['ok'] or P.canon(w) != P.canon(g['result']):
                bad.append(f"{a}: py {json.dumps(w)[:200]} cpp {json.dumps(g)[:200]}")
        self.assertEqual(bad, [], '\n'.join(bad[:5]))
        self.assertEqual(len(cs), 32)


class SimilarGate(unittest.TestCase):
    """similar_setups 'gate' (11/24): similar.gate on the nearest setups' results"""

    def S(self, pct, outcome='taken'):
        from osa_sip import similar
        return similar.Setup('2026-11-20', 'X', '10:00', 600, outcome=outcome, result_pct=pct)

    def test_gate(self):
        from osa_sip import similar
        g = lambda ps: similar.gate([self.S(p) for p in ps], 5, 0.30, 0.45)
        self.assertEqual(g([1, -1, -1])[0], 'none')                       # 3 results < 5
        self.assertEqual(g([1, -1, -1, -1, -1, None])[0], 'skip')         # 1/5 = 20%
        self.assertEqual(g([1, 1, -1, -1, -1])[0], 'half')                # 2/5 = 40%
        self.assertEqual(g([1, 1, 1, -1, -1])[0], 'none')                 # 3/5 = 60%, no boost rate given
        self.assertEqual(similar.gate([self.S(p) for p in [1, 1, 1, 1, -1]], 5, 0.30, 0.45, 0.65)[0], 'boost')
        self.assertEqual(similar.gate([self.S(p) for p in [1, 1, 1, -1, -1]], 5, 0.30, 0.45, 0.65)[0], 'none')
        self.assertEqual(g([1, -1, -1, -1, -1])[1], 'similar setups: 1/5 won (20%) <= 30% (similar_skip_win_rate)')
        mixed = [self.S(1), self.S(-1), self.S(-2, 'refused'), self.S(-3, 'missed'), self.S(0, 'refused')]
        self.assertEqual(similar.gate(mixed, 5, 0.30, 0.45)[0], 'skip')  # 1/5, a 0% move is not a win

    def test_settings(self):
        d = TradeSettings()
        self.assertEqual((d.similar_setups, d.similar_gate_min, d.similar_skip_win_rate, d.similar_half_win_rate),
                         ('off', 5, 0.30, 0.45))
        with tempfile.TemporaryDirectory() as t:
            p = Path(t) / 's.json'
            for good in ({'similar_setups': 'gate'}, {'similar_skip_win_rate': 0, 'similar_half_win_rate': 1}):
                p.write_text(json.dumps(good)); TradeSettings.load(p)
            for bad in ({'similar_setups': 'on'}, {'similar_gate_min': 0}, {'similar_skip_win_rate': 1.5},
                        {'similar_half_win_rate': 'x'}):
                p.write_text(json.dumps(bad))
                with self.assertRaises(TradeConfigError, msg=bad):
                    TradeSettings.load(p)


class SimilarGateInTrader(unittest.TestCase):
    """Trader._similar_gate on a stub hook: skip, half (with the floor at half of the pre-cone size), none, loading"""

    def run_gate(self, pcts, intents, pre_cone, row=None):
        from osa_sip import similar
        res = None if pcts is None else types.SimpleNamespace(
            nearest=[similar.Setup('2026-11-20', 'X', '10:00', 600, outcome='taken', result_pct=p) for p in pcts])
        hook = types.SimpleNamespace(result=lambda *a, **k: res)
        recs = []
        fake = types.SimpleNamespace(settings=TradeSettings(similar_setups='gate'), phase='regular',
                                     now=__import__('datetime').datetime(2026, 11, 24, 10, 0),
                                     _similar_hook=lambda: hook,
                                     ledger=types.SimpleNamespace(append=lambda ev, **kw: recs.append((ev, kw))))
        fake.__dict__['_similar_gate_seen'] = {}
        out, why = Trader._similar_gate(fake, 'X', row or {}, None, intents, pre_cone)
        return out, why, recs

    def test_paths(self):
        two = [buy(100, 10.0), buy(50, 9.0)]
        out, why, recs = self.run_gate([1, -1, -1, -1, -1], two, 150)
        self.assertIn('similar_skip_win_rate', why)
        self.assertEqual(recs[0][1]['action'], 'skip')
        out, why, _ = self.run_gate([1, 1, -1, -1, -1], two, 150)
        self.assertEqual((why, [i.quantity for i in out]), ('', [50, 25]))
        # the cone cut 200 -> 150 already: half of 200 = 100, so x 0.667, not x 0.5
        out, why, _ = self.run_gate([1, 1, -1, -1, -1], two, 200)
        self.assertEqual([i.quantity for i in out], [66, 33])
        out, why, _ = self.run_gate([1, 1, 1, -1, -1], two, 150)
        self.assertEqual([i.quantity for i in out], [100, 50])
        # boost: 4/5 won; cost 100*10 + 50*9 = 1450, x1.5 = 2175 under max_position_dollars 3300; the risk to the
        # stop 9.80 (100 x 0.20, the 9.00 leg under it adds none) x1.5 = 30 under max_risk_per_trade 200
        out, why, _ = self.run_gate([1, 1, 1, 1, -1], two, 150, {'Stop_Exit': 9.8})
        self.assertEqual([i.quantity for i in out], [150, 75])
        # release gate decision 3 (planner.boost_intents, as the C++): capped by the risk per trade to the stop
        # (8.40: 105 x 1.60 + 52 x 0.60 = 199.20 fits max_risk_per_trade 200; 106 / 53 would be 201.40) ...
        out, why, _ = self.run_gate([1, 1, 1, 1, -1], two, 150, {'Stop_Exit': 8.4})
        self.assertEqual([i.quantity for i in out], [105, 52])
        # ... and no stop: no boost (the unboosted size, which passed every check)
        out, why, _ = self.run_gate([1, 1, 1, 1, -1], two, 150)
        self.assertEqual([i.quantity for i in out], [100, 50])
        out, why, recs = self.run_gate(None, two, 150)
        self.assertEqual(([i.quantity for i in out], why, recs), ([100, 50], '', []))


class SimilarGateParityCpp(unittest.TestCase):
    """similar::gate in C++ (cpp/bin/osa_trader_rules 'similar.gate') == similar.gate, text included"""

    def test_same(self):
        import random
        import test_trader_settings_cpp as P
        from osa_sip import similar
        if not os.access(P.BIN, os.X_OK):
            self.skipTest(f"{P.BIN} is not built")
        cs, want = [], []
        for t in range(400):
            r = random.Random(t)
            res = [r.choice([None, -5.0, -0.1, 0.0, 0.2, 3.0]) for _ in range(r.randint(0, 9))]
            mn, sk, hf, bo = r.randint(1, 6), r.choice([0.0, 0.3, 0.25]), r.choice([0.45, 0.5, 0.0]), r.choice([0.0, 0.65, 0.6])
            near = [similar.Setup('2026-11-20', 'X', '10:00', 600, outcome='taken', result_pct=p) for p in res]
            want.append(list(similar.gate(near, mn, sk, hf, bo)))
            cs.append(('similar.gate', {'results': res, 'min': mn, 'skip': sk, 'half': hf, 'boost': bo}))
        got = P.run_cpp(cs)
        bad = [(a, w, g) for (_f, a), w, g in zip(cs, want, got) if not g['ok'] or g['result'] != w]
        self.assertEqual(bad[:3], [])


def _bars(rows, day='2026-11-24', start='09:30'):
    import pandas as pd
    idx = pd.date_range(f'{day} {start}', periods=len(rows), freq='5min')
    return pd.DataFrame(rows, columns=['Open', 'High', 'Low', 'Close', 'Volume'], index=idx)


class ConfirmEntry(unittest.TestCase):
    """confirm_entry (11/24): runner.pullback_break / confirm_levels and Trader._confirm_row"""

    BREAK = [(10.0, 10.4, 9.9, 10.3, 1000), (10.3, 10.8, 10.2, 10.7, 1200), (10.7, 10.75, 10.4, 10.5, 600),
             (10.5, 10.95, 10.45, 10.9, 1500)]

    def test_read(self):
        from osa_sip.broker import runner
        read, why = runner.pullback_break(_bars(self.BREAK))
        self.assertEqual(why, '')
        self.assertEqual((read['level'], read['low'], read['last']), (10.75, 10.4, 10.9))
        no_pull = [list(b) for b in self.BREAK]; no_pull[2] = (10.4, 10.75, 10.4, 10.7, 600)
        self.assertIn('no pullback bar', runner.pullback_break(_bars(no_pull))[1])
        no_close = [list(b) for b in self.BREAK]; no_close[3] = (10.5, 10.95, 10.45, 10.7, 1500)
        self.assertIn('no close over', runner.pullback_break(_bars(no_close))[1])
        thin = [list(b) for b in self.BREAK]; thin[3] = (10.5, 10.95, 10.45, 10.9, 100)
        self.assertIn('average volume', runner.pullback_break(_bars(thin))[1])
        self.assertIn('not enough bars', runner.pullback_break(_bars(self.BREAK[:3]))[1])

    def test_levels(self):
        from osa_sip.broker import runner
        s = TradeSettings()
        read = {'last': 10.9, 'level': 10.75, 'low': 10.4, 'vwap': 10.5}
        lv = runner.confirm_levels(read, {'Sell_Target_1': 11.0}, s)
        buy, stop = round(10.9 * 1.002, 2), round(10.4 * 0.995, 2)
        self.assertEqual((lv['Buy_Start'], lv['Stop_Exit'], lv['Model']), (buy, stop, 'confirm_break'))
        self.assertAlmostEqual(lv['Sell_Target_1'], round(buy + 2 * (buy - stop), 2))     # the plan's 11.0 is under 2R
        lv = runner.confirm_levels(read, {'Sell_Target_1': 13.0}, s)
        self.assertEqual(lv['Sell_Target_1'], 13.0)

    def row(self, **over):
        import datetime
        recs = []
        st = TradeSettings(confirm_entry='on', **over)
        fake = types.SimpleNamespace(settings=st, phase='regular', now=datetime.datetime(2026, 11, 24, 9, 50))
        return lambda row, bars: Trader._confirm_row(fake, row, bars)

    def test_row(self):
        go = self.row()
        bars = _bars(self.BREAK)
        out = go({'Ticker': 'X', 'Buy_Start': 10.0, 'Sell_Target_1': 11.0}, bars)
        self.assertEqual((out[1], out[0]['Model'], out[0]['Entry_State']), ('', 'confirm_break', 'Confirmation break'))
        self.assertIsNone(go({'Ticker': 'X', 'Buy_Start': 10.85}, bars))               # 10.9 is not 1% over 10.85
        self.assertIsNone(go({'Ticker': 'X', 'Buy_Start': 10.0, 'Model': 'candle'}, bars))
        self.assertIsNone(self.row(confirm_until='09:45')({'Ticker': 'X', 'Buy_Start': 10.0}, bars))
        wait = [list(b) for b in self.BREAK]; wait[3] = (10.5, 10.6, 10.45, 10.55, 1500)
        out = go({'Ticker': 'X', 'Buy_Start': 10.0}, _bars(wait))
        self.assertIn('confirm: no close over', out[1])

    def test_settings(self):
        d = TradeSettings()
        self.assertEqual((d.confirm_entry, d.confirm_min_run_pct, d.confirm_target_r, d.confirm_until), ('off', 1.0, 2.0, '15:00'))
        with tempfile.TemporaryDirectory() as t:
            p = Path(t) / 's.json'
            for bad in ({'confirm_entry': 'yes'}, {'confirm_min_run_pct': -1}, {'confirm_target_r': 0.1}, {'confirm_until': '17:00'}):
                p.write_text(json.dumps(bad))
                with self.assertRaises(TradeConfigError, msg=bad):
                    TradeSettings.load(p)


class Leveraged(unittest.TestCase):
    def test_rules(self):
        from osa_sip.broker import leveraged
        s = TradeSettings(leveraged_mode='on')
        self.assertEqual(leveraged.info('soxs')[:2], ('semis', -1))
        self.assertIsNone(leveraged.info('AAPL'))
        self.assertTrue(leveraged.agrees(9.0, 10.0, 9.5, -1))
        self.assertFalse(leveraged.agrees(9.6, 10.0, 9.5, -1))
        self.assertIsNone(leveraged.agrees(None, 10.0, 9.5, 1))
        self.assertEqual(leveraged.breadth_reason([True] * 4 + [False] * 2, s), '')
        self.assertIn('3/6 members agree', leveraged.breadth_reason([True] * 3 + [False] * 3, s))
        self.assertIn('4 members with bars', leveraged.breadth_reason([True] * 4 + [None] * 8, s))
        r = leveraged.sized_row({'Buy_Start': 50.0, 'Stop_Exit': 49.0, 'Sell_Target_1': 55.0}, s)
        self.assertEqual((r['Stop_Exit'], r['Reward_Risk']), (42.5, round(5 / 7.5, 2)))


class Traps(unittest.TestCase):
    def test_failed_breakout(self):
        from osa_sip.broker import runner
        b = _bars([(10, 10.5, 9.9, 10.4, 100), (10.4, 10.6, 10.3, 10.5, 100), (10.5, 10.9, 10.45, 10.8, 300),
                   (10.8, 10.85, 10.3, 10.4, 400)])
        read, why = runner.failed_breakout(b)
        self.assertEqual((why, read['level'], read['high']), ('', 10.6, 10.9))
        lv = runner.trap_short_levels(read, TradeSettings())
        self.assertEqual((lv['Short_Entry'], lv['Stop_Cover'], lv['Model']), (round(10.4 * 0.998, 2), round(10.9 * 1.005, 2), 'trap_short'))
        held = _bars([(10, 10.5, 9.9, 10.4, 100), (10.4, 10.6, 10.3, 10.5, 100), (10.5, 10.9, 10.45, 10.8, 300),
                      (10.8, 10.95, 10.7, 10.9, 400)])
        self.assertIn('has not failed', runner.failed_breakout(held)[1])

    def test_hod_volume(self):
        from osa_sip.broker import runner
        b = _bars([(10, 10.5, 9.9, 10.4, 500), (10.4, 10.6, 10.3, 10.5, 500), (10.5, 10.9, 10.45, 10.8, 100)])
        self.assertEqual(runner.hod_break(b, TradeSettings())[1], '')
        self.assertIn('under the average volume', runner.hod_break(b, TradeSettings(hod_break_volume='on'))[1])


class LeveragedParityCpp(unittest.TestCase):
    """broker/leveraged.py == cpp/osa_trader/leveraged.h (osa_trader_rules), text included"""

    def test_same(self):
        import dataclasses
        import random
        import test_trader_settings_cpp as P
        from osa_sip.broker import leveraged
        if not os.access(P.BIN, os.X_OK):
            self.skipTest(f"{P.BIN} is not built")
        cs, want = [], []
        for t in range(300):
            r = random.Random(t)
            s = TradeSettings(leveraged_mode='on', leveraged_min_breadth=r.choice([0.6, 0.5, 0.75]),
                              leveraged_min_members=r.choice([5, 3, 8]), leveraged_catastrophe_pct=r.choice([15.0, 10.0, 20.0]))
            sd = P.jsonable(dataclasses.asdict(s))
            votes = [r.choice([True, False, None]) for _ in range(r.randint(0, 12))]
            cs.append(('leveraged.breadth_reason', {'votes': votes, 'settings': sd})); want.append(leveraged.breadth_reason(votes, s))
            row = {'Buy_Start': r.choice([None, 0, 3.17, 54.85]), 'Sell_Target_1': r.choice([None, 4.0, 60.0])}
            cs.append(('leveraged.sized_row', {'row': row, 'settings': sd})); want.append(leveraged.sized_row(row, s))
            a = [r.choice([None, 9.0, 10.5]), r.choice([None, 0, 10.0]), r.choice([None, 9.5, 10.2]), r.choice([1, -1])]
            cs.append(('leveraged.agrees', {'last': a[0], 'prev': a[1], 'vwap': a[2], 'dir': a[3]})); want.append(leveraged.agrees(*a))
        got = P.run_cpp(cs)
        bad = [(c, w, g) for c, w, g in zip(cs, want, got) if not g['ok'] or P.canon(g['result']) != P.canon(w)]
        self.assertEqual(bad[:3], [])
