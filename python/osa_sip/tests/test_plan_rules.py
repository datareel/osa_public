# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The trading plan rules (broker/plan_rules.py): off by default, and each rule on its own in the trader:
python3 -m unittest tests.test_plan_rules (from python/osa_sip)
"""

import datetime
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

import pandas as pd  # noqa: E402

from osa_sip.broker import plan_rules, runner  # noqa: E402
from osa_sip.broker.settings import TradeSettings  # noqa: E402
from osa_sip.broker.virtual import VirtualBroker  # noqa: E402
from osa_sip.broker.trader import Trader  # noqa: E402
from test_broker import DAY, EnvKill, Harness, plan_row, v1_settings  # noqa: E402
from test_virtual import IDEAL  # noqa: E402
from test_virtual import at as _at  # noqa: E402


def at(hhmm: str) -> datetime.datetime:
    return _at(hhmm, DAY)


def bars(rows: dict, volume=100000) -> pd.DataFrame:
    """{'HH:MM': (open, high, low, close)} -> tz-aware 5 minute bars on DAY; volume a number or one per bar."""
    keys = sorted(rows)
    vols = volume if isinstance(volume, (list, tuple)) else [volume] * len(keys)
    data = [dict(zip(('Open', 'High', 'Low', 'Close'), rows[k]), Volume=v) for k, v in zip(keys, vols)]
    return pd.DataFrame(data, index=pd.DatetimeIndex([at(k) for k in keys]).tz_localize('America/New_York'))


def fading():
    """Four green bars up to 10.41, then two red bars on heavier volume closing at their lows."""
    rows = {f'09:{30 + 5 * i}': (10 + 0.1 * i, 10.15 + 0.1 * i, 9.99 + 0.1 * i, 10.1 + 0.1 * i) for i in range(4)}
    rows.update({'09:50': (10.4, 10.41, 10.3, 10.31), '09:55': (10.31, 10.32, 10.2, 10.21)})
    return bars(rows, volume=[1000, 1000, 1000, 1000, 3000, 3000])


def climb(start='09:30', n=12, price=10.0, step=0.05, volume=100000, red_last=False):
    """n green 5 minute bars climbing from price (the last one red with red_last)."""
    rows, t = {}, datetime.datetime.combine(DAY, datetime.time(*map(int, start.split(':'))))
    for i in range(n):
        o = price + i * step
        c = o + step
        if red_last and i == n - 1:
            o, c = c, o - step
        rows[t.strftime('%H:%M')] = (o, max(o, c) + 0.01, min(o, c) - 0.01, c)
        t += datetime.timedelta(minutes=5)
    return bars(rows, volume=volume)


class DefaultsTests(unittest.TestCase):
    def test_every_rule_is_off_by_default(self):
        s = TradeSettings(tech_gate=False)
        self.assertEqual((s.position_pct_of_capital, s.position_lot, s.add_enabled, s.entry_gate, s.pressure_exits,
                          s.post_news_only, s.max_trades_per_day), (0.0, 0, True, False, False, False, 0))
        self.assertFalse(plan_rules.in_blackout(s.pre_blackout_start, s.pre_blackout_end, at('07:00')))
        self.assertEqual(plan_rules.entry_gate_reason(climb(), at('10:30'), 99.0, s), '')
        self.assertEqual(plan_rules.pressure_exit(10.0, 11.0, 11.0, climb(), s), '')
        self.assertIsNone(plan_rules.position_cap(s, 10000.0))
        self.assertEqual(plan_rules.session_reason({}, 'post', at('17:00'), s, 99), '')
        self.assertEqual((s.max_tickers_scope, s.runner_mode, s.trail_from_pct, s.fade_from_pct,
                          s.trail_wide_from_pct), ('day', False, 7.0, 3.0, 0.0))


class RuleTests(unittest.TestCase):
    def test_sizing(self):
        s = TradeSettings(tech_gate=False, position_pct_of_capital=2.0, position_lot=1000)
        self.assertEqual(plan_rules.position_cap(s, 25000.0), 500.0)
        self.assertEqual(plan_rules.round_lot(2600, 1000), 2000)
        self.assertEqual(plan_rules.round_lot(600, 1000), 600)          # under a lot: as it is

    def test_sessions(self):
        s = TradeSettings(tech_gate=False, post_news_only=True, pre_blackout_start='06:55', pre_blackout_end='07:15',
                          max_trades_per_day=3)
        self.assertIn('blackout', plan_rules.session_reason({}, 'pre', at('07:05'), s, 0))
        self.assertEqual(plan_rules.session_reason({}, 'pre', at('07:20'), s, 0), '')
        self.assertIn('no news', plan_rules.session_reason({'News_Count': 0}, 'post', at('17:00'), s, 0))
        self.assertEqual(plan_rules.session_reason({'News_Count': 2}, 'post', at('17:00'), s, 0), '')
        self.assertIn('3 tickers bought today', plan_rules.session_reason({}, 'regular', at('10:00'), s, 3))

    def test_entry_gate(self):
        s = TradeSettings(tech_gate=False, entry_gate=True)
        up = climb()                                         # a steady climb: over VWAP, RSI high
        self.assertIn('entry gate', plan_rules.entry_gate_reason(up, at('10:30'), None, s))
        loose = TradeSettings(tech_gate=False, entry_gate=True, entry_vwap_max_over_pct=50, entry_rsi_max=101)
        self.assertIn('red candle', plan_rules.entry_gate_reason(up, at('10:30'), None, loose))
        dip = climb(red_last=True)
        reason = plan_rules.entry_gate_reason(dip, at('10:30'), None, loose)
        self.assertNotIn('red candle', reason)
        self.assertEqual(plan_rules.entry_gate_reason(dip, at('10:30'), None, loose), '')
        self.assertIn('not enough bars', plan_rules.entry_gate_reason(climb(n=2), at('09:40'), None, s))

    def test_buyer_pressure(self):
        strong = plan_rules.buyer_pressure(plan_rules.session_bars(climb(), at('10:30')))
        self.assertFalse(strong['faded'])
        self.assertTrue(plan_rules.buyer_pressure(plan_rules.session_bars(fading(), at('10:00')))['faded'])

    def test_pressure_exit(self):
        s = TradeSettings(tech_gate=False, pressure_exits=True)
        day = plan_rules.session_bars(climb(), at('10:30'))
        self.assertEqual(plan_rules.pressure_exit(10.0, 10.2, 10.2, day, s), '')          # +2%: hold
        self.assertIn('back to cost', plan_rules.pressure_exit(10.0, 10.0, 10.35, day, s))
        self.assertEqual(plan_rules.pressure_exit(10.0, 10.5, 10.5, day, s), '')          # +5%, buyers: hold
        self.assertEqual(plan_rules.pressure_exit(10.0, 11.0, 11.1, day, s), '')          # +10%, trailing ok
        self.assertIn('trailing stop', plan_rules.pressure_exit(10.0, 10.8, 11.2, day, s))
        fade = plan_rules.session_bars(fading(), at('10:00'))
        self.assertIn('buyer pressure faded', plan_rules.pressure_exit(10.0, 10.31, 10.41, fade, s))

    def test_extended_hours_bars_without_volume(self):
        day = plan_rules.session_bars(climb(start='16:05', volume=0), at('17:30'))
        self.assertFalse(plan_rules.vwap(day).isna().any())
        read = plan_rules.buyer_pressure(day)
        self.assertIsNone(read['up_volume'])


def runner_bars(pull_low=11.4, pull_volume=120000, last_close=11.5):
    """Yesterday's close 10.00, today a climb to 11.20, a +6% spike to 11.90, then a red pullback bar."""
    prev = DAY - datetime.timedelta(days=1)
    rows = [(datetime.datetime.combine(prev, datetime.time(13, 30)) + datetime.timedelta(minutes=5 * i),
             (10.0, 10.1, 9.9, 10.05 if i % 2 else 9.95, 80000)) for i in range(29)]
    rows.append((datetime.datetime.combine(prev, datetime.time(15, 55)), (10.0, 10.05, 9.95, 10.0, 80000)))
    t = datetime.datetime.combine(DAY, datetime.time(9, 30))
    price = 10.6
    for i in range(10):                                   # a choppy climb on good volume
        step = 0.2 if i % 2 == 0 else -0.12
        rows.append((t, (price, max(price, price + step) + 0.02, min(price, price + step) - 0.02, price + step, 90000)))
        price += step
        t += datetime.timedelta(minutes=5)
    rows.append((t, (11.2, 11.97, 11.18, 11.9, 200000)))  # the spike
    t += datetime.timedelta(minutes=5)
    rows.append((t, (11.9, 11.92, pull_low, last_close, pull_volume)))   # the red pullback
    idx = pd.DatetimeIndex([r[0] for r in rows]).tz_localize('America/New_York')
    return pd.DataFrame([dict(zip(('Open', 'High', 'Low', 'Close', 'Volume'), r[1])) for r in rows], index=idx)


class RunnerTests(unittest.TestCase):
    def test_candidates_take_the_session_rows_news(self):
        """A runner on the movers list and the session list keeps the movers row (its volume) and gets the session
        row's news: news_only sees explode news (11/02 INO)."""
        movers = [{'Ticker': 'ino', 'Volume': 2.4e7, 'News_Hot_Rating': ''}, {'Ticker': 'ABC', 'Volume': 1e6}]
        session = [{'Ticker': 'INO', 'Volume': 1.0, 'News_Hot_Rating': 'explode', 'Buy_Start': 1.95, 'Direction': 'Bearish'},
                   {'Ticker': 'XYZ', 'News_Hot_Rating': 'up_lot'}]
        got = {r['Ticker']: r for r in runner.candidates(movers, session)}
        self.assertEqual(list(got), ['INO', 'ABC', 'XYZ'])
        self.assertEqual(got['INO']['Volume'], 2.4e7)                  # the movers row's values stay
        self.assertEqual(got['INO']['News_Hot_Rating'], 'explode')     # what it lacked comes from the session row
        self.assertNotIn('Buy_Start', got['INO'])                     # only the news fields are taken
        self.assertNotIn('Direction', got['INO'])
        self.assertEqual(got['XYZ']['News_Hot_Rating'], 'up_lot')
        from osa_sip.broker import planner
        self.assertTrue(planner.news_pick(got['INO']))

    def setUp(self):
        self.s = TradeSettings(tech_gate=False, runner_mode=True)
        self.now = at('10:30')

    def plan(self, settings=None, **kw):
        return runner.plan_rows([{'Ticker': 'RUN'}], lambda t: runner_bars(**kw), self.now, 'regular',
                                settings or self.s, DAY)

    def test_session_gain(self):
        self.assertAlmostEqual(runner.session_gain(runner_bars(), self.now, 'regular'), 15.0, places=1)

    def test_pullback_entry_and_levels(self):
        rows, skipped = self.plan()
        self.assertEqual(len(rows), 1, skipped)
        r = rows[0]
        self.assertEqual((r['Buy_Start'], r['Add_Price']), (round(11.5 * 1.002, 2), round(11.5 * 1.002, 2)))
        self.assertLess(r["Stop_Exit"], 11.4)
        self.assertAlmostEqual(r['Sell_Target_1'], round(r['Buy_Start'] * 1.25, 2), places=2)

    def test_refusals(self):
        self.assertIn('9 EMA', self.plan(pull_low=10.9, last_close=11.0)[1]['RUN'])
        self.assertIn('session average', self.plan(pull_volume=10000)[1]['RUN'])
        self.assertIn('session high', self.plan(pull_low=11.8, last_close=11.85)[1]['RUN'])
        self.assertIn('under 50', self.plan(TradeSettings(tech_gate=False, runner_mode=True, runner_min_gain_pct=50))[1]['RUN'])

    def test_extended_hours_volume(self):
        empty = pd.DataFrame({'Volume': []})
        self.assertIn('no volume', runner.volume_ok(empty, 'pre', {}, self.s))
        self.assertEqual(runner.volume_ok(empty, 'pre', {'Volume': 500000}, self.s), '')
        self.assertEqual(runner.volume_ok(empty, 'post', {'Gainer_Change': 0.3}, self.s), '')

    def test_wider_trail_and_late_fade(self):
        s = TradeSettings(tech_gate=False, pressure_exits=True, trail_from_pct=3, trail_pct=2, trail_wide_from_pct=10,
                          trail_wide_pct=3, fade_from_pct=7)
        day = plan_rules.session_bars(fading(), at('10:00'))
        self.assertEqual(plan_rules.pressure_exit(10.0, 10.5, 10.5, day, s), '')        # +5% fading: no fade under 7
        self.assertIn('trailing stop', plan_rules.pressure_exit(10.0, 10.4, 10.65, day, s))
        self.assertEqual(plan_rules.pressure_exit(10.0, 11.45, 11.6, day.iloc[:4], s), '')  # +16%: the 3% trail holds
        self.assertIn('3% under', plan_rules.pressure_exit(10.0, 11.2, 11.6, day.iloc[:4], s))
        self.assertIn('buyer pressure', plan_rules.pressure_exit(10.0, 10.8, 10.8, day, s))


class RunnerHodTests(unittest.TestCase):
    """The runner HOD break (runner_entry 'hod_break', design rule 11/02): the entry, its levels and model, its own
    rules (kill switch, sessions, the day's cap), $ sizing and the time stop, end to end on the virtual broker."""

    def hod(self, **over):
        return TradeSettings(**{**dict(tech_gate=False, runner_mode=True, runner_entry='hod_break',
                                       runner_sessions=['regular'], runner_detector=False), **over})

    def spike_bars(self, extra=()):
        b = runner_bars()
        b = b.iloc[:-1]                                   # the last closed bar is the spike: a session high break
        if extra:
            b = pd.concat([b, pd.DataFrame([dict(zip(('Open', 'High', 'Low', 'Close', 'Volume'), r)) for _, r in extra],
                                            index=pd.DatetimeIndex([t for t, _ in extra]).tz_localize('America/New_York'))])
        return b

    def test_break_levels_and_model(self):
        s = self.hod()
        rows, skipped = runner.plan_rows([{'Ticker': 'RUN'}], lambda t: self.spike_bars(), at('10:26'), 'regular', s, DAY)
        self.assertEqual(len(rows), 1, skipped)
        r = rows[0]
        buy = round(11.9 * 1.002, 2)
        self.assertEqual((r['Model'], r['Buy_Start'], r['Stop_Exit'], r['Sell_Target_1']),
                         ('runner_hod', buy, round(buy * 0.9, 2), round(buy * 1.1, 2)))
        self.assertEqual(r['Entry_State'], 'Runner HOD break')
        # the pullback bar after the spike: no new high, no entry
        rows, skipped = runner.plan_rows([{'Ticker': 'RUN'}], lambda t: runner_bars(), at('10:31'), 'regular', s, DAY)
        self.assertEqual(rows, [])
        self.assertIn('no break of the session high', skipped['RUN'])
        # the pullback mode is unchanged
        self.assertEqual(TradeSettings().runner_entry, 'pullback')

    def trader_setup(self, **over):
        import os
        import tempfile
        from osa_sip.broker.settings import TradePaths
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        tp = TradePaths(Path(tmp.name))
        tp.create('virtual')
        plan = Path(tmp.name) / 'plan.csv'
        pd.DataFrame([plan_row(Ticker='OTHER', Buy_Start=5.0, Stop_Exit=4.0)]).to_csv(plan, index=False)
        movers = plan.parent / 'sip_movers_regular.csv'
        pd.DataFrame([{'Ticker': 'RUN', 'Volume': 5e6}]).to_csv(movers, index=False)
        stamp = datetime.datetime.combine(DAY, datetime.time(9, 0)).timestamp()
        os.utime(movers, (stamp, stamp))                  # the movers list is today's
        self.clock = {'t': at('10:26')}
        self.data = {'RUN': self.spike_bars()}
        settings = v1_settings(**{**dict(runner_mode=True, runner_entry='hod_break', runner_sessions=['regular'],
                                         runner_detector=False, tech_gate=False, max_position_dollars=5000.0,
                                         max_risk_per_trade=2000.0), **over})
        b = VirtualBroker(tp.mode_dir('virtual') / 'account.json', 100000.0, clock=lambda: self.clock['t'],
                          bars=lambda s: self.data.get(s, pd.DataFrame()), **IDEAL)
        self.b = b

        def trader():
            return Trader('virtual', settings, tp, b, plan, clock=lambda: self.clock['t'],
                          bars_loader=lambda s: self.data.get(s), kill=EnvKill(tp.kill_file), sleep=lambda s: None)
        return trader

    def test_end_to_end_entry_and_time_stop(self):
        trader = self.trader_setup()
        t = trader()
        t.cycle()
        recs = t.ledger.records
        lv = [r for r in recs if r['event'] == 'entry_levels' and r['ticker'] == 'RUN']
        self.assertEqual(len(lv), 1, [r for r in recs if r['event'] == 'refused'])
        self.assertEqual(lv[0].get('model'), 'runner_hod')
        buys = [r for r in recs if r['event'] == 'placed' and r['intent']['ticker'] == 'RUN']
        self.assertEqual(len(buys), 1)
        qty, price = buys[0]['intent']['quantity'], buys[0]['intent']['limit_price']
        self.assertEqual(qty, int(1000.0 // price))       # runner_position_dollars, not the $5,000 position limit
        # it fills on the next bar and is held flat: 65 minutes later the time stop sells it
        day = datetime.datetime.combine(DAY, datetime.time(10, 25))
        flat = [(day + datetime.timedelta(minutes=5 * i), (11.95, 11.98, 11.85, 11.95, 100000)) for i in range(16)]
        self.data['RUN'] = self.spike_bars(flat)
        self.b._bars.clear()
        self.clock['t'] = at('10:36')                     # the 10:30 bar fills it (synced at 10:36)
        t = trader()
        t.cycle()
        self.assertIn('RUN', t.ledger.state().held())
        self.clock['t'] = at('11:30')                     # 54 minutes: still held, no time stop yet
        t = trader()
        t.cycle()
        self.assertFalse([r for r in t.ledger.records if r['event'] == 'plan_exit'])
        self.clock['t'] = at('11:41')
        t = trader()
        t.cycle()
        exits = [r for r in t.ledger.records if r['event'] == 'plan_exit' and r['ticker'] == 'RUN']
        self.assertEqual(len(exits), 1, [r['event'] for r in t.ledger.records][-15:])
        self.assertEqual(exits[0]['model'], 'runner_hod')
        self.assertIn('runner time stop', exits[0]['reason'])

    def test_kill_switch_and_session_and_cap(self):
        for over, why in ((dict(runner_kill=True), 'runner_kill'), (dict(runner_sessions=['pre']), 'runner_sessions'),
                          (dict(runner_max_entries=0, runner_kill=False), None)):
            trader = self.trader_setup(**over)
            t = trader()
            t.cycle()
            placed = [r for r in t.ledger.records if r['event'] == 'placed' and r['intent']['ticker'] == 'RUN']
            if why:
                self.assertEqual(placed, [], why)
            else:
                self.assertEqual(len(placed), 1)              # 0 = no cap


class ListRunnerTests(RunnerHodTests):
    """Runner-type list rows (list_runner_min_gain_pct): pre-market a HOD break with the runner rules, the first
    hour a wider stop; off by default and in live."""

    def list_setup(self, when, data, phase='regular', **over):
        trader = self.trader_setup(**{**dict(runner_mode=False, list_runner_min_gain_pct=10.0, extended_hours=True,
                                             max_total_exposure=100000.0), **over})
        plan = Path(trader().plan_file)
        pd.DataFrame([plan_row(Ticker='RUN', Buy_Start=11.5, Add_Price=11.5, Stop_Exit=11.0, Sell_Target_1=12.5,
                               Sell_Target_2=13.0, Reference_Price=11.6, Close=11.6, Session_Phase=phase, Session_Score=70.0)]).to_csv(plan, index=False)
        self.clock['t'] = when
        self.data['RUN'] = data
        return trader

    def test_first_hour_wider_stop(self):
        t = self.list_setup(at('10:26'), self.spike_bars())()
        t.cycle()
        lv = [r for r in t.ledger.records if r['event'] == 'entry_levels' and r['ticker'] == 'RUN']
        self.assertEqual(len(lv), 1, [r for r in t.ledger.records if r['event'] == 'refused'])
        self.assertAlmostEqual(lv[0]['levels']['Stop_Exit'], 10.75)     # 11.5 - 1.5 x 0.5
        t = self.list_setup(at('10:26'), self.spike_bars(), list_runner_min_gain_pct=0.0)()
        t.cycle()
        lv = [r for r in t.ledger.records if r['event'] == 'entry_levels' and r['ticker'] == 'RUN']
        self.assertEqual(lv[0]['levels']['Stop_Exit'], 11.0)             # off: the list's stop

    def test_premarket_hod_break(self):
        b = self.spike_bars()
        today = b.index.date == DAY
        b.index = pd.DatetimeIndex([i - pd.Timedelta(minutes=330) if d else i for i, d in zip(b.index, today)])
        t = self.list_setup(at('04:56'), b, phase='pre', runner_sessions=['pre'])()
        t.cycle()
        lv = [r for r in t.ledger.records if r['event'] == 'entry_levels' and r['ticker'] == 'RUN']
        self.assertEqual(len(lv), 1, [r for r in t.ledger.records if r['event'] == 'refused'])
        self.assertEqual(lv[0].get('model'), 'runner_hod')
        self.assertEqual(lv[0]['levels']['Stop_Exit'], round(round(11.9 * 1.002, 2) * 0.9, 2))

    def test_live_keeps_it_off(self):
        self.assertEqual(TradeSettings(list_runner_min_gain_pct=10.0).live_settings().list_runner_min_gain_pct, 0.0)

    def vwap_bars(self):
        """Yesterday's close 10.00; pre-market today a spike to 13.20 at 4:00, a fade to the session VWAP and a green
        close over it (no session-high break)."""
        prev = DAY - datetime.timedelta(days=1)
        rows = [(datetime.datetime.combine(prev, datetime.time(15, 55)), (10.0, 10.05, 9.95, 10.0, 80000))]
        t = datetime.datetime.combine(DAY, datetime.time(4, 0))
        for o, h, l, c, v in ((10.5, 13.2, 10.5, 12.8, 400000), (12.8, 12.9, 12.0, 12.2, 300000),
                              (12.2, 12.3, 11.9, 12.0, 250000), (12.0, 12.1, 11.95, 12.05, 200000),
                              (12.05, 12.4, 12.0, 12.35, 220000)):
            rows.append((t, (o, h, l, c, v)))
            t += datetime.timedelta(minutes=5)
        idx = pd.DatetimeIndex([r[0] for r in rows]).tz_localize('America/New_York')
        return pd.DataFrame([dict(zip(('Open', 'High', 'Low', 'Close', 'Volume'), r[1])) for r in rows], index=idx)

    def test_premarket_vwap_hold(self):
        """list_runner_pre_vwap: no HOD break, the pullback held the VWAP: bought with the runner HOD model's exits and
        no fresh news needed in a news_only_sessions session; off: refused as before."""
        from osa_sip.broker import runner as rmod
        b = self.vwap_bars()
        sess = b[b.index.date == DAY]
        self.assertLessEqual(float(sess['Low'].iloc[-3:].min()), rmod.session_vwap(sess) * 1.01)
        for on in (False, True):
            t = self.list_setup(at('04:26'), b, phase='pre', runner_sessions=['pre'], news_only_sessions=['pre'],
                                list_runner_pre_vwap=on)()
            t.cycle()
            lv = [r for r in t.ledger.records if r['event'] == 'entry_levels' and r['ticker'] == 'RUN']
            refused = [r['reason'] for r in t.ledger.records if r['event'] == 'refused' and r['ticker'] == 'RUN']
            if not on:
                self.assertEqual(lv, [])
                self.assertTrue(any('no break of the session high' in r for r in refused), refused)
                continue
            self.assertEqual(len(lv), 1, refused)
            self.assertEqual(lv[0].get('model'), 'runner_hod')
            self.assertEqual(lv[0]['levels']['Buy_Start'], round(12.35 * 1.002, 2))
        t = self.list_setup(at('04:26'), b, phase='pre', runner_sessions=['pre'], news_only_sessions=['pre'],
                            list_runner_pre_vwap=True, list_runner_vwap_news_exempt=False)()
        t.cycle()
        self.assertEqual([r for r in t.ledger.records if r['event'] == 'entry_levels' and r['ticker'] == 'RUN'], [])
        self.assertTrue(any('news_only_sessions' in r['reason'] for r in t.ledger.records if r['event'] == 'refused'))

    def test_premarket_vwap_shadow(self):
        """list_runner_pre_vwap 'shadow' (11/10): the same detection, nothing placed (the broker gets no order), the
        ledger exactly as 'off' (the old refusal), one pre_vwap_shadow record with the levels, size and gates; the
        next cycle on the same bar writes nothing more."""
        from osa_sip.broker import pre_vwap_shadow as pvs
        b = self.vwap_bars()

        def run(mode):
            trader = self.list_setup(at('04:26'), b, phase='pre', runner_sessions=['pre'], news_only_sessions=['pre'],
                                     list_runner_pre_vwap=mode)
            sent = []
            orig = self.b.place
            self.b.place = lambda orders, combo_id=None: sent.append(orders) or orig(orders, combo_id)
            t = trader()
            t.cycle()
            return trader, t, sent

        _, off, off_sent = run('off')
        trader, t, sent = run('shadow')
        self.assertEqual(sent, [])
        self.assertEqual(off_sent, [])
        strip = (lambda recs: [{k: v for k, v in r.items() if k != 'time'} for r in recs])
        self.assertEqual(strip(t.ledger.records), strip(off.ledger.records))      # no ledger trace at all
        self.assertFalse([r for r in t.ledger.records if r['event'] in ('placed', 'entry_levels', 'entry_mode')])
        refused = [r['reason'] for r in t.ledger.records if r['event'] == 'refused' and r['ticker'] == 'RUN']
        self.assertTrue(refused and 'no break of the session high' in refused[0] and 'vwap' not in refused[0], refused)
        path = pvs.path_for(t.paths, t.mode, t.day)
        self.assertEqual(path.parent.name, 'pre_vwap_shadow')
        self.assertFalse(pvs.path_for(off.paths, off.mode, off.day).exists())
        recs = pvs.read(path)
        self.assertEqual(len(recs), 1, recs)
        r = recs[0]
        for k in ('time', 'ticker', 'session', 'bar', 'last', 'gain_pct', 'vwap', 'session_high', 'pullback_low',
                  'entry', 'stop', 'target', 'targets', 'time_stop_min', 'shares', 'cost', 'kind', 'would_refuse',
                  'would_place', 'news', 'toxicity'):
            self.assertIn(k, r)
        self.assertEqual((r['ticker'], r['session'], r['kind']), ('RUN', 'pre', 'entry'))
        self.assertEqual(r['entry'], round(12.35 * 1.002, 2))                       # the 'on' path's Buy_Start
        self.assertEqual(r['session_high'], 13.2)
        self.assertLess(r['stop'], min(r['vwap'], r['pullback_low']))
        self.assertGreater(r['target'], r['entry'])
        self.assertGreater(r['shares'], 0)
        self.assertLessEqual(r['cost'], t.settings.runner_position_dollars + 0.01)
        self.assertEqual(r['would_place'], not r['would_refuse'])
        self.assertTrue(r['news']['exempt'])
        self.assertIn('news_only_sessions', r['news']['strict_gate'])               # no news: exempt, else refused
        self.assertNotIn('news', r['would_refuse'])
        t2 = trader()
        t2.cycle()                                                                  # the same bar: no second record
        self.assertEqual(len(pvs.read(path)), 1)
        # 'on' places it (unchanged): the shadow's record is that entry
        _, on, on_sent = run('on')
        lv = [x for x in on.ledger.records if x['event'] == 'entry_levels' and x['ticker'] == 'RUN']
        self.assertEqual(len(lv), 1)
        self.assertEqual(lv[0]['levels']['Buy_Start'], r['entry'])
        self.assertEqual(lv[0]['levels']['Stop_Exit'], r['stop'])
        self.assertTrue(on_sent)
        placed = [x['intent'] for x in on.ledger.records if x['event'] == 'placed' and x['intent']['ticker'] == 'RUN']
        self.assertEqual(sum(i['quantity'] for i in placed), r['shares'])          # the size it would use
        self.assertFalse(pvs.path_for(on.paths, on.mode, on.day).exists())

    def test_premarket_vwap_error_never_fails_the_cycle(self):
        """11/11 review: an exception inside the VWAP hold detection (runner.vwap_hold or vwap_levels) is logged once
        per ticker per cycle and the check is skipped: in shadow the cycle is exactly 'off' (no record), in on the
        old HOD refusal stands (with the reason), no order either way."""
        from unittest import mock
        from osa_sip.broker import pre_vwap_shadow as pvs, runner as rmod
        b = self.vwap_bars()

        def run(mode, target):
            trader = self.list_setup(at('04:26'), b, phase='pre', runner_sessions=['pre'], news_only_sessions=['pre'],
                                     list_runner_pre_vwap=mode)
            sent = []
            orig = self.b.place
            self.b.place = lambda orders, combo_id=None: sent.append(orders) or orig(orders, combo_id)
            t = trader()
            with mock.patch.object(rmod, target, side_effect=ValueError('bad bars')), \
                    self.assertLogs('osa_sip.broker', 'WARNING') as logs:
                summary = t.cycle()
            warned = [x for x in logs.output if 'VWAP hold check failed' in x]
            return t, sent, summary, warned

        off = self.list_setup(at('04:26'), b, phase='pre', runner_sessions=['pre'], news_only_sessions=['pre'],
                              list_runner_pre_vwap='off')()
        off.cycle()
        strip = (lambda recs: [{k: v for k, v in r.items() if k != 'time'} for r in recs])
        for mode in ('shadow', 'on'):
            for target in ('vwap_hold', 'vwap_levels'):
                t, sent, summary, warned = run(mode, target)
                self.assertIsInstance(summary, str)
                self.assertEqual(sent, [], (mode, target))
                self.assertEqual(len(warned), 1, (mode, target, warned))
                self.assertIn('RUN', warned[0])
                self.assertFalse(pvs.path_for(t.paths, t.mode, t.day).exists())
                self.assertFalse([r for r in t.ledger.records if r['event'] in ('placed', 'entry_levels')])
                refused = [r['reason'] for r in t.ledger.records if r['event'] == 'refused' and r['ticker'] == 'RUN']
                self.assertTrue(refused and 'no break of the session high' in refused[0], (mode, refused))
                if mode == 'shadow':
                    self.assertEqual(strip(t.ledger.records), strip(off.ledger.records))
                else:
                    self.assertIn('VWAP hold check failed', refused[0])

    def test_premarket_vwap_shadow_gates(self):
        """A shadow record names the gates that would refuse it (here the runner session cap), and still no order."""
        from osa_sip.broker import pre_vwap_shadow as pvs
        t = self.list_setup(at('04:26'), self.vwap_bars(), phase='pre', runner_sessions=['regular'],
                            list_runner_pre_vwap='shadow')()
        t.cycle()
        r = pvs.read(pvs.path_for(t.paths, t.mode, t.day))[0]
        self.assertIn('runner', r['would_refuse'])
        self.assertFalse(r['would_place'])
        self.assertFalse([x for x in t.ledger.records if x['event'] == 'placed'])

    def test_live_keeps_vwap_hold_off(self):
        for v in ('on', 'shadow', True):
            live = TradeSettings(list_runner_min_gain_pct=10.0, list_runner_pre_vwap=v).live_settings()
            self.assertEqual((live.list_runner_min_gain_pct, live.list_runner_pre_vwap), (0.0, 'off'))
            rules = TradeSettings(list_runner_min_gain_pct=10.0, list_runner_pre_vwap=v).live_rules()
            self.assertEqual((rules.list_runner_min_gain_pct, rules.list_runner_pre_vwap), (0.0, 'off'))


class VwapHoldTests(unittest.TestCase):
    """11/10 (JDZG 11/09: a pre-market list runner refused every cycle for no break of its 4:01 high): the VWAP hold
    (runner.vwap_hold / vwap_levels, list_runner_pre_vwap, off by default)."""

    def sess(self, closes, lows=None, vol=200000.0):
        idx = pd.date_range('2026-11-09 04:00', periods=len(closes), freq='5min')
        opens = [closes[0]] + closes[:-1]
        lows = lows or [min(o, c) for o, c in zip(opens, closes)]
        return pd.DataFrame({'Open': opens, 'High': [max(o, c) for o, c in zip(opens, closes)], 'Low': lows,
                             'Close': closes, 'Volume': vol}, index=idx)

    def test_hold_and_refusals(self):
        from osa_sip.broker import runner
        s = TradeSettings()
        self.assertEqual(s.list_runner_pre_vwap, 'off')
        b = self.sess([1.0, 1.6, 1.4, 1.3, 1.25, 1.3])
        vw = runner.session_vwap(b)
        b.iloc[-2, b.columns.get_loc('Low')] = vw          # the pullback touched the VWAP
        read, why = runner.vwap_hold(b, s)
        self.assertEqual(why, '')
        self.assertAlmostEqual(read['vwap'], runner.session_vwap(b))
        lv = runner.vwap_levels(read, s)
        self.assertEqual(lv['Buy_Start'], round(1.3 * 1.002, 2))
        self.assertEqual(lv['Stop_Exit'], round(min(read['vwap'], read['low']) * 0.99, 2))
        self.assertEqual(lv['Model'], 'runner_hod')
        self.assertIn('under $500,000', runner.vwap_hold(self.sess([1.0, 1.6, 1.4, 1.3, 1.25, 1.3], vol=1000.0), s)[1])
        self.assertIn('green close', runner.vwap_hold(self.sess([1.0, 1.6, 1.4, 1.3, 1.3, 1.25]), s)[1])
        high = self.sess([1.0, 1.6, 1.55, 1.58, 1.56, 1.59])
        self.assertIn('no pullback', runner.vwap_hold(high, s)[1])
        self.assertIn('not enough bars', runner.vwap_hold(self.sess([1.0, 1.6, 1.4]), s)[1])


class NewsCoreTradeTests(ListRunnerTests):
    def test_list_runner_stop_capped(self):
        """The first hour's wider list-runner stop is capped at list_runner_max_stop_pct under the buy (INLF -55 %)."""
        for over, want in ((dict(), 10.75), (dict(list_runner_max_stop_pct=5.0), 10.92),
                           (dict(list_runner_max_stop_pct=0.0), 10.75)):
            t = self.list_setup(at('10:26'), self.spike_bars(), **over)()
            t.cycle()
            lv = [r for r in t.ledger.records if r['event'] == 'entry_levels' and r['ticker'] == 'RUN']
            self.assertAlmostEqual(lv[0]['levels']['Stop_Exit'], want, msg=over)

    def test_runner_mode_merge_keeps_the_list(self):
        """runner_mode: the runners only (as before), or with runner_mode_merge the list rows too."""
        def seen(**over):
            t = self.trader_setup(**over)()
            t.cycle()
            return {r.get('ticker') for r in t.ledger.records if r['event'] in ('entry_mode', 'refused', 'entry_levels')}
        self.assertNotIn('OTHER', seen())
        got = seen(runner_mode_merge=True)
        self.assertIn('OTHER', got)
        self.assertIn('RUN', got)


class Sub1VolumeTests(unittest.TestCase):
    def test_list_row_without_volume(self):
        """11/02 TLSA: a sub-$1 list row has no volume column; unknown volume is not refused, a known one is checked."""
        from osa_sip.broker import planner
        s = TradeSettings(tech_gate=False, min_price=0.01, sub1_min_dollar_volume=250000.0)
        row = plan_row(Ticker='TLSA', Reference_Price=0.83, Close=0.83, Buy_Start=0.82, Add_Price=0.8, Stop_Exit=0.78,
                       Sell_Target_1=0.9, Sell_Target_2=0.95)
        self.assertNotIn('under $1', planner.eligible(row, s))
        self.assertIn('under $1', planner.eligible({**row, 'Session_Volume': 1000}, s))
        self.assertEqual(planner.eligible({**row, 'Session_Volume': 1e6}, s), '')


class PatternWiringTests(ListRunnerTests):
    """pattern_mode (osa_sip/patterns): off reads nothing and decides as before; all moves the score, records the
    names and the best long stop; a gate pass only on the candles gets a smaller position; live keeps it off."""

    def run_cycle(self, mode, items=None, **over):
        from unittest import mock
        from osa_sip.broker import trader as tr
        trader = self.list_setup(at('10:26'), self.spike_bars(), list_runner_min_gain_pct=0.0, pattern_mode=mode,
                                 **over)
        calls = []

        def fake_checks(*a, **k):
            calls.append(k)
            return list(items or [])
        with mock.patch.object(tr.pattern_signal_mod, 'pattern_checks', side_effect=fake_checks):
            t = trader()
            t.cycle()
        return t, calls

    def decisions(self, t):
        return [(r['event'], r.get('ticker') or (r.get('intent') or {}).get('ticker'),
                 (r.get('intent') or {}).get('quantity'), (r.get('intent') or {}).get('limit_price'))
                for r in t.ledger.records if r['event'] in ('refused', 'placed', 'entry_mode')]

    def test_off_reads_nothing_and_decides_as_before(self):
        from unittest import mock
        from osa_sip.broker import trader as tr
        self.assertIsNotNone(tr.pattern_signal_mod)
        t_off, calls = self.run_cycle('off', items=[{'name': 'x', 'tf': '5m', 'direction': 'long', 'score': 1.0}])
        self.assertEqual(calls, [])
        with mock.patch.object(tr, 'pattern_signal_mod', None):       # no module at all: the same decisions
            t_none = self.list_setup(at('10:26'), self.spike_bars(), list_runner_min_gain_pct=0.0)()
            t_none.cycle()
        self.assertEqual(self.decisions(t_off), self.decisions(t_none))
        self.assertTrue(self.decisions(t_off))

    def test_all_moves_the_score_and_records_the_pattern(self):
        items = [{'name': 'bull_flag', 'tf': '5m', 'direction': 'long', 'score': 0.6, 'stop': 11.1, 'verdict': 'UNTESTED'},
                 {'name': 'doji', 'tf': '5m', 'direction': 'neutral', 'score': 0.0, 'stop': None, 'verdict': 'UNTESTED'}]
        t, calls = self.run_cycle('all', items)
        self.assertTrue(calls and calls[0].get('tfs') == ('5m',) and calls[0].get('bars') is not None)
        lv = [r for r in t.ledger.records if r['event'] == 'entry_levels' and r['ticker'] == 'RUN']
        self.assertEqual(len(lv), 1, [r for r in t.ledger.records if r['event'] == 'refused'])
        p = lv[0]['patterns']
        self.assertEqual((p['Pattern_Names'], p['Pattern_Signal'], p['Pattern_Score_Adj'], p['Pattern_Stop']),
                         ('bull_flag@5m,doji@5m', 0.6, 6.0, 11.1))
        self.assertEqual(lv[0]['levels']['Stop_Exit'], 11.0)            # the trader's own stop is kept
        # edge mode: an UNTESTED pattern counts for nothing
        t, _ = self.run_cycle('edge', items)
        lv = [r for r in t.ledger.records if r['event'] == 'entry_levels' and r['ticker'] == 'RUN']
        self.assertNotIn('patterns', lv[0])

    def test_candle_fill_and_half_size(self):
        from unittest import mock
        from osa_sip.broker import trader as tr
        t = self.list_setup(at('10:26'), self.spike_bars(), list_runner_min_gain_pct=0.0, pattern_mode='all')()
        detail = {c: ('na', None) for c in ('vwap', 'hold', 'rvol', 'higher_lows', 'extension', 'rsi', 'trend')}
        detail['trend'] = ('pass', 'Bullish')
        out = {'Tech_Pass': False, 'Tech_Detail': detail, 'Tech_Refusal': 'insufficient technical data'}
        with mock.patch.object(tr.pattern_signal_mod, 'candle_checks',
                               return_value={'vwap': 'pass', 'hold': 'pass', 'rvol': 'pass', 'higher_lows': 'na',
                                             'reasons': ['candles: close over VWAP']}):
            filled = t._candle_fill(out, 'RUN', self.spike_bars(), t.settings)
        self.assertTrue(filled['Tech_Pass'])
        self.assertIn('candles:', filled['Tech_Reasons'])
        full, _ = self.run_cycle('all', [])
        half_trader = self.list_setup(at('10:26'), self.spike_bars(), list_runner_min_gain_pct=0.0, pattern_mode='all')
        with mock.patch.object(tr.pattern_signal_mod, 'pattern_checks', return_value=[]):
            half = half_trader()
            half._candle_passed.add('RUN')                              # the gate passed only on the candles
            half.cycle()
        q = lambda t: sum(r['intent']['quantity'] for r in t.ledger.records
                          if r['event'] == 'placed' and r['intent']['ticker'] == 'RUN')
        self.assertGreater(q(full), 0)
        self.assertLessEqual(q(half), q(full) // 2 + 1)
        lv = [r for r in half.ledger.records if r['event'] == 'entry_levels' and r['ticker'] == 'RUN']
        self.assertTrue(lv[0].get('candle_fill'))

    def test_candle_fill_rvol_fail_has_a_reason(self):
        """A candle RVOL fail comes without a value: a refusal text, not a format error (2026-11-20 NXAT)."""
        from unittest import mock
        from osa_sip.broker import trader as tr
        t = self.list_setup(at('10:26'), self.spike_bars(), list_runner_min_gain_pct=0.0, pattern_mode='all')()
        detail = {c: ('na', None) for c in ('vwap', 'hold', 'rvol', 'higher_lows', 'extension', 'rsi', 'trend')}
        detail['trend'] = ('pass', 'Bullish')
        out = {'Tech_Pass': False, 'Tech_Detail': detail, 'Tech_Refusal': 'insufficient technical data'}
        with mock.patch.object(tr.pattern_signal_mod, 'candle_checks',
                               return_value={'vwap': 'pass', 'hold': 'na', 'rvol': 'fail', 'higher_lows': 'na',
                                             'reasons': ['candles: last bar RVOL 0.4x']}):
            filled = t._candle_fill(out, 'RUN', self.spike_bars(), t.settings)
        self.assertFalse(filled['Tech_Pass'])
        self.assertEqual(filled['Tech_Refusal'], 'technical check failed: low RVOL')

    def test_live_keeps_patterns_off(self):
        self.assertEqual(TradeSettings(pattern_mode='all').live_settings().pattern_mode, 'off')


class BearishRefuseTests(PatternWiringTests):
    def test_refuse_on_a_bearish_candle(self):
        items = [{'name': 'bear_engulfing', 'tf': '5m', 'direction': 'short', 'score': -0.5, 'verdict': 'UNTESTED'},
                 {'name': 'hammer', 'tf': '5m', 'direction': 'long', 'score': 0.5, 'verdict': 'UNTESTED'}]
        t, _ = self.run_cycle('all', items, pattern_refuse_bearish=True)
        refused = [r['reason'] for r in t.ledger.records if r['event'] == 'refused' and r['ticker'] == 'RUN']
        self.assertTrue(refused and 'bearish candle at entry: bear_engulfing@5m' in refused[0], refused)
        t, _ = self.run_cycle('all', items)                          # off (the default): entered as before
        self.assertTrue([r for r in t.ledger.records if r['event'] == 'entry_levels' and r['ticker'] == 'RUN'])


class NewsTechGateTests(RunnerHodTests):
    def test_runner_entries_pass_the_tech_checks(self):
        """news_tech_gate: a runner / news entry runs the technical checks with tech_gate off (the list's)."""
        from unittest import mock
        from osa_sip.broker import trader as tr
        def run(**over):
            t = self.trader_setup(runner_entry='pullback', tech_gate=False, **over)()
            self.data['RUN'] = runner_bars()
            self.clock['t'] = at('10:31')
            with mock.patch.object(tr.Trader, '_tech_reason', return_value='below VWAP') as m:
                t.cycle()
            return t, m
        t, m = run(news_tech_gate=True)
        self.assertTrue(m.called)
        self.assertIn('below VWAP', [r['reason'] for r in t.ledger.records if r['event'] == 'refused'])
        t, m = run()                                                  # off (the default): as before
        self.assertFalse(m.called)


class FixedExitTests(ListRunnerTests):
    def test_fixed_stop_and_target_on_a_list_entry(self):
        t = self.list_setup(at('10:26'), self.spike_bars(), list_runner_min_gain_pct=0.0, entry_stop_pct=20.0,
                            entry_target_pct=100.0)()
        t.cycle()
        lv = [r for r in t.ledger.records if r['event'] == 'entry_levels' and r['ticker'] == 'RUN']
        self.assertEqual(len(lv), 1, [r for r in t.ledger.records if r['event'] == 'refused'])
        self.assertEqual((lv[0]['levels']['Stop_Exit'], lv[0]['levels']['Sell_Target_1'], lv[0]['levels']['Sell_Target_2']),
                         (9.2, 23.0, 23.0))                          # 11.5 x 0.8 / x 2
        t = self.list_setup(at('10:26'), self.spike_bars(), list_runner_min_gain_pct=0.0)()
        t.cycle()
        lv = [r for r in t.ledger.records if r['event'] == 'entry_levels' and r['ticker'] == 'RUN']
        self.assertEqual((lv[0]['levels']['Stop_Exit'], lv[0]['levels']['Sell_Target_1']), (11.0, 12.5))   # off


class RunnerCapTests(ListRunnerTests):
    """A runner HOD entry never costs more than runner_position_dollars (11/02 INO on the personal core: 2,000 x 1.87
    = $3,740 from the share ladder), cut by the list limit's own factors; the list runner and a big news core cap."""

    def cost(self, t):
        placed = [r['intent'] for r in t.ledger.records if r['event'] == 'placed' and r['intent']['ticker'] == 'RUN'
                  and r['intent']['side'] == 'BUY']
        self.assertTrue(placed, [r for r in t.ledger.records if r['event'] == 'refused'])
        return sum(i['quantity'] * i['limit_price'] for i in placed)

    def test_runner_hod_entry_capped(self):
        for over, cap in ((dict(runner_ladder_shares=[1000, 5000, 10000]), 1000.0),
                          (dict(runner_position_dollars=10000.0, max_position_dollars=10000.0,
                                max_risk_per_trade=10000.0, max_total_exposure=100000.0), 10000.0)):
            t = self.trader_setup(**over)()
            t.cycle()
            self.assertLessEqual(self.cost(t), cap + 0.01, over)
            self.assertGreater(self.cost(t), 900.0, over)

    def test_capital_cap_is_a_cap_not_a_cut(self):
        """With the plan's 2% of capital the HOD entry costs min(runner_position_dollars, 2% of capital), in whole
        shares (11/06: the cap was also applied as a cut, $1,000 x $2,000 / $5,000 = $400)."""
        for over, dollars in ((dict(position_pct_of_capital=2.0, position_lot=1000), 1000.0),     # 2% of $100k: $2,000
                              (dict(position_pct_of_capital=0.5, position_lot=1000), 500.0)):     # 0.5%: $500
            t = self.trader_setup(runner_size_cap='on', **over)()
            t.cycle()
            placed = [r['intent'] for r in t.ledger.records if r['event'] == 'placed'
                      and r['intent']['ticker'] == 'RUN' and r['intent']['side'] == 'BUY']
            self.assertEqual(len(placed), 1, over)
            self.assertEqual(placed[0]['quantity'], int(dollars // placed[0]['limit_price']), over)

    def test_runner_size_cap_off_keeps_the_cut(self):
        """runner_size_cap 'off' (the default): the plan's % of capital still cuts the runner dollars as before
        ($1,000 x $2,000 / $5,000 = $400 at 2% of $100k)."""
        t = self.trader_setup(position_pct_of_capital=2.0, position_lot=1000)()
        t.cycle()
        placed = [r['intent'] for r in t.ledger.records if r['event'] == 'placed'
                  and r['intent']['ticker'] == 'RUN' and r['intent']['side'] == 'BUY']
        self.assertEqual(len(placed), 1)
        self.assertLess(placed[0]['quantity'], int(1000.0 // placed[0]['limit_price']))

    def test_runner_share_math(self):
        """11/02 INO: $1.87 with a $1,000 cap is 534 shares; 1,000-share lots only round down, and only at 1,000+."""
        from osa_sip.broker import planner
        s = v1_settings(max_position_dollars=plan_rules.runner_dollars(1000.0, 1.0, None), max_risk_per_trade=1e9)
        self.assertEqual(planner.position_size([1.87], 1.70, s), 534)
        self.assertEqual(plan_rules.round_lot(534, 1000), 534)
        self.assertEqual(plan_rules.round_lot(2674, 1000), 2000)
        self.assertEqual(plan_rules.runner_dollars(1000.0, 1.0, 200.46), 200.46)     # 2% of $10,023
        self.assertEqual(plan_rules.runner_dollars(1000.0, 0.5, None), 500.0)        # extended hours x 0.5
        self.assertEqual(plan_rules.runner_dollars(1000.0, 3.0, None), 1000.0)       # never more
        s = v1_settings(max_position_dollars=plan_rules.runner_dollars(1000.0, 1.0, 1.0), max_risk_per_trade=1e9)
        self.assertEqual(planner.position_size([1.87], 1.70, s), 0)                  # under one share: no buy

    def test_cut_by_the_extended_hours_factor(self):
        b = self.spike_bars()
        today = b.index.date == DAY
        b.index = pd.DatetimeIndex([i - pd.Timedelta(minutes=330) if d else i for i, d in zip(b.index, today)])
        t = self.list_setup(at('04:56'), b, phase='pre', runner_sessions=['pre'], ext_size_factor=0.5)()
        t.cycle()
        lv = [r for r in t.ledger.records if r['event'] == 'entry_levels' and r['ticker'] == 'RUN']
        self.assertEqual(lv[0].get('model'), 'runner_hod')
        self.assertLessEqual(self.cost(t), 500.01)                       # $1,000 x 0.5 in the pre-market


class EqualTargetTests(unittest.TestCase):
    def test_one_exit_pair_when_the_targets_match(self):
        """entry_target_pct makes Target 1 = Target 2: one OCO pair (11/02 INO: the second, same-price target was
        refused and the exit fallback sold the position)."""
        from osa_sip.broker import planner, strategy
        row = {'Sell_Target_1': 23.0, 'Sell_Target_2': 23.0, 'Stop_Exit': 9.2}
        legs = [i.leg for i in planner.exit_intents('RUN', 100, row, strategy.SPLIT, DAY)]
        self.assertEqual(legs, ['x1t', 'x1s'])
        self.assertEqual([i.quantity for i in planner.ext_exit_intents('RUN', 100, row, strategy.SPLIT, DAY)], [100])
        row['Sell_Target_2'] = 25.0                                    # two targets: split as before
        self.assertEqual(len(planner.exit_intents('RUN', 100, row, strategy.SPLIT, DAY)), 4)


class LadderCapTests(RunnerHodTests):
    def test_ladder_never_over_the_position_limit(self):
        """A pullback runner sized by the share ladder is capped by max_position_dollars (11/02 INO on paper:
        4,912 x 2.20 = $10.8k on a $5,000 limit)."""
        costs = {}
        for limit in (100000.0, 2000.0):
            trader = self.trader_setup(runner_entry='pullback', runner_ladder_shares=[1000, 5000, 10000],
                                       max_position_dollars=limit, max_risk_per_trade=1e6, max_total_exposure=1e6,
                                       runner_position_dollars=1e6)
            self.data['RUN'] = runner_bars()
            self.clock['t'] = at('10:31')
            t = trader()
            t.cycle()
            costs[limit] = sum(r['intent']['quantity'] * r['intent']['limit_price'] for r in t.ledger.records
                               if r['event'] == 'placed' and r['intent']['ticker'] == 'RUN')
        self.assertGreater(costs[100000.0], 2000.0, costs)          # the ladder alone: over $2,000
        self.assertLessEqual(costs[2000.0], 2000.01, costs)

    def test_pullback_runner_capped_by_runner_dollars(self):
        """A pullback runner costs at most runner_position_dollars too."""
        trader = self.trader_setup(runner_entry='pullback', runner_ladder_shares=[1000, 5000, 10000],
                                   max_position_dollars=100000.0, max_risk_per_trade=1e6, max_total_exposure=1e6,
                                   runner_position_dollars=1500.0, runner_size_cap='on')
        self.data['RUN'] = runner_bars()
        self.clock['t'] = at('10:31')
        t = trader()
        t.cycle()
        cost = sum(r['intent']['quantity'] * r['intent']['limit_price'] for r in t.ledger.records
                   if r['event'] == 'placed' and r['intent']['ticker'] == 'RUN')
        self.assertGreater(cost, 1000.0)
        self.assertLessEqual(cost, 1500.01)


class RunnerTrailTests(RunnerHodTests):
    def run_up(self, **over):
        trader = self.trader_setup(resting_trail_from_pct=1.0, trail_pct=2.0, **over)
        trader().cycle()
        day = datetime.datetime.combine(DAY, datetime.time(10, 25))
        up = [(day + datetime.timedelta(minutes=5 * i), (11.95, 12.6, 11.85, 12.5, 100000)) for i in range(5)]
        self.data['RUN'] = self.spike_bars(up)
        self.b._bars.clear()
        for when in ('10:41', '10:51'):                  # the fill is seen at 10:41; the 10:40 bar closes at 10:45
            self.clock['t'] = at(when)
            t = trader()
            t.cycle()
        self.assertIn('RUN', t.ledger.state().held())
        return [r for r in t.ledger.records if r['event'] == 'stop_level' and r['ticker'] == 'RUN']

    def test_runner_trail_raises_a_normal_stop(self):
        self.assertEqual(self.run_up(), [])                              # off: the runner's fixed stop only
        raised = self.run_up(runner_trail=True)
        self.assertEqual(raised[-1]['stop_price'], round(12.6 * 0.98, 2))   # 2 % under the high, a stop order


class ToxicityTests(ListRunnerTests):
    def test_score(self):
        from osa_sip import toxicity
        tox, why = toxicity.score({'Close': 0.23, 'Market_Cap': 12.5e6, 'Gainer_Change': 1.02, 'Country': 'China'},
                                  'INLF announces registered direct offering')
        self.assertEqual(tox, 100)
        self.assertIn('news: dilution (registered direct)', why)
        self.assertEqual(toxicity.score({'Close': 45.0, 'Market_Cap': 5e9, 'Change': 0.05}), (0, []))
        self.assertEqual(toxicity.score({'Close': 'x', 'Market_Cap': None})[0], 0)      # never raises
        s = TradeSettings(toxicity_day_only=True)
        self.assertTrue(toxicity.day_only(s, 60) and not toxicity.day_only(s, 59))
        self.assertFalse(toxicity.day_only(TradeSettings(), 100))                         # off by default
        self.assertFalse(TradeSettings(toxicity_day_only=True).live_settings().toxicity_day_only)

    def test_recorded_on_the_entry(self):
        trader = self.list_setup(at('10:26'), self.spike_bars(), list_runner_min_gain_pct=0.0)
        plan = Path(trader().plan_file)
        df = pd.read_csv(plan)
        df['Market_Cap'], df['Latest_News'] = 20e6, 'RUN files for a reverse split'
        df.to_csv(plan, index=False)
        t = trader()
        t.cycle()
        lv = [r for r in t.ledger.records if r['event'] == 'entry_levels' and r['ticker'] == 'RUN']
        self.assertEqual(lv[0]['toxicity'], 50)                          # cap +20, listing risk +30
        self.assertIn('reverse split', lv[0]['toxicity_reasons'])

    def test_list_rows_carry_it(self):
        from osa_sip import daytrade
        df = daytrade.to_frame([{'Ticker': 'X', 'Close': 0.4, 'Market_Cap': 10e6, 'Tech_Reasons': 'VWAP held'}])
        self.assertEqual(int(df.loc[0, 'Toxicity']), 45)
        self.assertIn('toxicity 45', df.loc[0, 'Tech_Reasons'])


class PatternEdgeTests(PatternWiringTests):
    """pattern_mode edge: use=entry patterns move the buy score, use=exit ones tighten the stop or sell (never short)."""

    ITEMS = [{'name': 'gap_and_go', 'tf': '1m', 'direction': 'long', 'score': 0.8, 'stop': 11.2, 'verdict': 'EDGE',
              'use': 'entry', 'time': 't1'},
             {'name': 'shooting_star', 'tf': '1m', 'direction': 'short', 'score': -0.6, 'stop': 12.5, 'verdict': 'EDGE',
              'use': 'exit', 'time': 't1'},
             {'name': 'hammer', 'tf': '5m', 'direction': 'long', 'score': 0.5, 'stop': None, 'verdict': 'UNTESTED',
              'time': 't1'}]

    def test_edge_entry_score_uses_only_entry_patterns(self):
        t, _ = self.run_cycle('edge', self.ITEMS)
        lv = [r for r in t.ledger.records if r['event'] == 'entry_levels' and r['ticker'] == 'RUN']
        self.assertEqual(lv[0]['patterns']['Pattern_Names'], 'gap_and_go@1m')
        self.assertEqual(lv[0]['patterns']['Pattern_Score_Adj'], 8.0)

    def held(self, action):
        from unittest import mock
        from osa_sip.broker import trader as tr
        trader = self.list_setup(at('10:26'), self.spike_bars(), list_runner_min_gain_pct=0.0, pattern_mode='edge',
                                 pattern_exit=action)
        with mock.patch.object(tr.pattern_signal_mod, 'pattern_checks', return_value=[]):
            trader().cycle()
        day = datetime.datetime.combine(DAY, datetime.time(10, 25))
        bars = [(day + datetime.timedelta(minutes=5 * i), (11.95, 12.3, 11.4 if i == 1 else 11.9, 12.2, 100000))
                for i in range(3)]                                   # the 10:30 bar fills the 11.50 buy
        self.data['RUN'] = self.spike_bars(bars)
        self.b._bars.clear()
        self.clock['t'] = at('10:41')
        with mock.patch.object(tr.pattern_signal_mod, 'pattern_checks', return_value=self.ITEMS):
            t = trader()
            t.cycle()
        return t

    def test_exit_pattern_tightens_the_stop(self):
        t = self.held('tighten')
        self.assertIn('RUN', t.ledger.state().held())
        warn = [r for r in t.ledger.records if r['event'] == 'pattern_warning']
        self.assertEqual((warn[0]['patterns'], warn[0]['action']), ('shooting_star@1m', 'tighten'))
        lv = [r for r in t.ledger.records if r['event'] == 'stop_level' and 'pattern' in (r.get('note') or '')]
        self.assertEqual(lv[-1]['stop_price'], 11.9)                     # the last closed bar's low
        self.assertFalse([r for r in t.ledger.records if r['event'] == 'placed' and r['intent']['side'] == 'SELL'
                          and r['intent'].get('purpose') == 'short'])

    def test_exit_pattern_sells(self):
        t = self.held('exit')
        exits = [r for r in t.ledger.records if r['event'] == 'plan_exit' and r['ticker'] == 'RUN']
        self.assertTrue(exits and 'exit pattern shooting_star@1m' in exits[-1]['reason'])

    def test_all_mode_unchanged(self):
        t, _ = self.run_cycle('all', self.ITEMS)
        lv = [r for r in t.ledger.records if r['event'] == 'entry_levels' and r['ticker'] == 'RUN']
        self.assertEqual(lv[0]['patterns']['Pattern_Names'], 'gap_and_go@1m,shooting_star@1m,hammer@5m')
        self.assertFalse([r for r in t.ledger.records if r['event'] == 'pattern_warning'])


class RestingStopTests(unittest.TestCase):
    def test_ratchet(self):
        s = TradeSettings(tech_gate=False, resting_breakeven_pct=3, resting_trail_from_pct=5, trail_pct=3)
        self.assertIsNone(plan_rules.ratchet_stop(10.0, 10.2, s))                       # +2%: the plan's stop
        self.assertEqual(plan_rules.ratchet_stop(10.0, 10.4, s), 10.01)                 # +4%: cost + 0.1%
        self.assertEqual(plan_rules.ratchet_stop(10.0, 11.0, s), round(11.0 * 0.97, 2)) # +10%: 3% under the high
        self.assertIsNone(plan_rules.ratchet_stop(10.0, 11.0, TradeSettings(tech_gate=False)))         # off by default

    def test_min_gain_per_session(self):
        s = TradeSettings(tech_gate=False, runner_min_gain_pct=10, runner_min_gain_pre_pct=20)
        self.assertEqual((runner.min_gain(s, 'pre'), runner.min_gain(s, 'regular'), runner.min_gain(s, 'post')),
                         (20, 10, 10))

    def test_resting_stop_is_raised_and_fills_intrabar(self):
        """A held position at +6%: the stop order moves to 3% under the high; a later bar through it fills there."""
        import tempfile
        from osa_sip.broker.settings import TradePaths
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        tp = TradePaths(Path(tmp.name))
        tp.create('virtual')
        plan = Path(tmp.name) / 'plan.csv'
        pd.DataFrame([plan_row(Buy_Start=10.0, Stop_Exit=9.5, Sell_Target_1=12.0, Sell_Target_2=12.5,
                               Reward_Risk=1.0)]).to_csv(plan, index=False)
        clock = {'t': at('09:41')}
        data = {'RUN': bars({'09:30': (10.1, 10.15, 10.05, 10.1), '09:35': (10.1, 10.12, 10.02, 10.05)})}
        settings = v1_settings(resting_breakeven_pct=3, resting_trail_from_pct=5, trail_pct=3)
        b = VirtualBroker(tp.mode_dir('virtual') / 'account.json', 10000.0, clock=lambda: clock['t'],
                          bars=lambda s: data.get(s, pd.DataFrame()), **IDEAL)

        def trader():
            return Trader('virtual', settings, tp, b, plan, clock=lambda: clock['t'], bars_loader=lambda s: data.get(s),
                          kill=EnvKill(tp.kill_file), sleep=lambda s: None)
        trader().cycle()
        data['RUN'] = bars({'09:30': (10.1, 10.15, 10.05, 10.1), '09:35': (10.1, 10.12, 10.02, 10.05),
                            '09:40': (10.05, 10.06, 9.99, 10.0), '09:45': (10.0, 10.1, 10.0, 10.1)})
        b._bars.clear()
        clock['t'] = at('09:51')
        trader().cycle()                                                   # filled at 10.00 (seen 09:51), exits placed
        # the high counts from the bars that opened at or after the fill was seen: the 09:55 bar, read at 10:01
        data['RUN'] = pd.concat([data['RUN'], bars({'09:50': (10.1, 10.15, 10.1, 10.1),
                                                    '09:55': (10.1, 10.6, 10.1, 10.55)})])
        b._bars.clear()
        clock['t'] = at('10:01')
        trader().cycle()
        st = trader().ledger.state()
        stops = [o for o in st.open_orders('RUN', 'exit') if o['order_type'] == 'STOP_LOSS']
        self.assertEqual(stops[0]['stop_price'], round(10.6 * 0.97, 2))    # 10.28: the resting stop moved up
        data['RUN'] = pd.concat([data['RUN'], bars({'10:00': (10.55, 10.56, 10.45, 10.5),
                                                    '10:05': (10.5, 10.52, 10.1, 10.15)})])
        b._bars.clear()
        clock['t'] = at('10:11')
        trader().cycle()
        st = trader().ledger.state()
        self.assertNotIn('RUN', st.held())
        sold = [o for o in st.orders.values() if o['order_type'] == 'STOP_LOSS' and o['status'] == 'FILLED']
        self.assertAlmostEqual(sold[0]['filled_price'], 10.28, places=2)  # filled at the stop, inside the bar


class TraderTests(unittest.TestCase):
    def setUp(self):
        self.h = Harness()

    def tearDown(self):
        self.h.close()

    def buys(self):
        return [r['intent'] for r in self.h.trader(at('10:00')).ledger.records
                if r['event'] == 'placed' and r['intent']['purpose'] == 'entry']

    def test_public_scales_in_and_no_add_buys_once(self):
        self.h.cycle(at('10:00'), Entry_Style='Scale in')
        self.assertEqual(len(self.buys()), 3)

    def test_no_add(self):
        self.h.settings = v1_settings(add_enabled=False)
        self.h.cycle(at('10:00'), Entry_Style='Scale in')
        buys = self.buys()
        self.assertEqual([(b['leg'], b['limit_price']) for b in buys], [('b1', 9.8)])

    def test_position_pct_of_capital(self):
        self.h.settings = v1_settings(position_pct_of_capital=2.0)     # $10,000 settled: $200 a position
        self.h.cycle(at('10:00'))
        buys = self.buys()
        self.assertTrue(buys)
        self.assertLessEqual(sum(b['quantity'] * b['limit_price'] for b in buys), 200.0)

    def fill(self, ticker, when):
        t = self.h.trader(when)
        for o in t.ledger.state().open_orders(purpose='entry'):
            if o['ticker'] == ticker:
                t.ledger.append('status', client_order_id=o['client_order_id'], ticker=ticker, status='FILLED',
                                filled_qty=o['quantity'], filled_price=o['limit_price'])

    def test_trades_per_day_counts_filled_buys(self):
        self.h.settings = v1_settings(max_trades_per_day=1)
        self.h.write([plan_row(), plan_row(Ticker='TWO', DT_Rank=2)])
        self.h.trader(at('10:00')).cycle()
        t = self.h.trader(at('10:01'))
        self.assertEqual(t._bought_tickers(self.h.settings), set())          # both buys working: none bought
        self.fill('RUN', at('10:02'))
        t = self.h.trader(at('10:03'))
        self.assertEqual(t._bought_tickers(self.h.settings), {'RUN'})
        self.assertIn('1 tickers bought today',
                      plan_rules.session_reason({}, 'regular', at('10:03'), self.h.settings, 1))

    def test_unfilled_buys_do_not_count(self):
        self.h.settings = v1_settings(max_trades_per_day=1)
        self.h.write([plan_row(), plan_row(Ticker='TWO', DT_Rank=2)])
        self.h.trader(at('10:00')).cycle()
        self.assertEqual({b['ticker'] for b in self.buys()}, {'RUN', 'TWO'})

    def test_per_session_scope(self):
        self.h.settings = v1_settings(max_trades_per_day=1, max_tickers_scope='session', extended_hours=True,
                                      ext_require_window=False, ext_min_timing_days=0)
        self.h.write([plan_row(Session_Phase='pre')])
        self.h.trader(at('08:00')).cycle()
        self.fill('RUN', at('08:01'))
        t = self.h.trader(at('10:00'))
        self.assertEqual(t._bought_tickers(self.h.settings), set())          # the pre-market buy: not this session
        self.assertEqual(t._bought_tickers(v1_settings(max_trades_per_day=1)), {'RUN'})

    def test_a_cancelled_unfilled_buy_gives_its_slot_back(self):
        self.h.settings = v1_settings(max_trades_per_day=1)
        self.h.write([plan_row(), plan_row(Ticker='TWO', DT_Rank=2)])
        self.h.trader(at('10:00')).cycle()
        t = self.h.trader(at('10:05'))
        for o in t.ledger.state().open_orders(purpose='entry'):
            t._cancel(o, 'test: never filled')
        self.h.trader(at('10:10')).cycle()
        self.assertEqual({b['ticker'] for b in self.buys()}, {'RUN', 'TWO'})

    def test_entry_gate_refuses_a_chase(self):
        self.h.settings = v1_settings(entry_gate=True)
        loader = lambda s: climb(price=9.0)                  # noqa: E731 - a steady run up, RSI high
        self.h.write([plan_row(Buy_Start=9.6, Add_Price=9.5, Stop_Exit=9.2)])
        self.h.trader(at('10:30'), bars_loader=loader).cycle()
        self.assertFalse(self.buys())
        refused = [r for r in self.h.trader(at('10:30')).ledger.records if r['event'] == 'refused']
        self.assertIn('entry gate', refused[-1]['reason'])


class PressureExitTraderTests(unittest.TestCase):
    """A virtual account holding RUN: the resting target is the cap and the trader sells on a fade."""

    def setUp(self):
        import tempfile
        from osa_sip.broker.settings import TradePaths
        self.tmp = tempfile.TemporaryDirectory()
        self.tp = TradePaths(Path(self.tmp.name))
        self.tp.create('virtual')
        self.plan = Path(self.tmp.name) / 'plan.csv'
        pd.DataFrame([plan_row(Buy_Start=10.0, Stop_Exit=9.5, Sell_Target_1=10.3, Sell_Target_2=10.6)]) \
            .to_csv(self.plan, index=False)
        self.t = at('09:41')
        self.data = {'RUN': bars({'09:30': (10.1, 10.15, 10.05, 10.1), '09:35': (10.1, 10.12, 10.02, 10.05)})}
        self.settings = v1_settings(pressure_exits=True)

    def tearDown(self):
        self.tmp.cleanup()

    def trader(self, b):
        return Trader('virtual', self.settings, self.tp, b, self.plan, clock=lambda: self.t,
                      bars_loader=lambda s: self.data.get(s), kill=EnvKill(self.tp.kill_file), sleep=lambda s: None)

    def test_cap_target_then_fade_sell(self):
        b = VirtualBroker(self.tp.mode_dir('virtual') / 'account.json', 10000.0, clock=lambda: self.t,
                          bars=lambda s: self.data.get(s, pd.DataFrame()), **IDEAL)
        self.trader(b).cycle()                                           # the buy at 10.00
        self.data['RUN'] = bars({'09:30': (10.1, 10.15, 10.05, 10.1), '09:35': (10.1, 10.12, 10.02, 10.05),
                                 '09:40': (10.05, 10.06, 9.99, 10.0), '09:45': (10.0, 10.1, 10.0, 10.1)})
        b._bars.clear()
        self.t = at('09:51')
        self.trader(b).cycle()                                           # filled: exits placed
        st = self.trader(b).ledger.state()
        self.assertIn('RUN', st.held())
        targets = [o for o in st.open_orders('RUN', 'exit') if o['order_type'] == 'LIMIT']
        self.assertEqual(targets[0]['limit_price'], 12.5)                # +25% cap, not Sell_Target_1
        # up 4% and the buyers leave: red bars, closes at the lows, under VWAP
        self.data['RUN'] = bars({'09:30': (10.1, 10.15, 10.05, 10.1), '09:35': (10.1, 10.12, 10.02, 10.05),
                                 '09:40': (10.05, 10.06, 9.99, 10.0), '09:45': (10.0, 10.1, 10.0, 10.1),
                                 '09:50': (10.1, 10.6, 10.1, 10.55), '09:55': (10.55, 10.56, 10.4, 10.41)})
        self.data['RUN'] = pd.concat([self.data['RUN'].iloc[:4], bars(
            {'09:50': (10.1, 10.6, 10.1, 10.5), '09:55': (10.5, 10.51, 10.38, 10.39)}, volume=[100000, 300000])])
        b._bars.clear()
        self.t = at('10:01')
        self.trader(b).cycle()
        recs = self.trader(b).ledger.records
        exits = [r for r in recs if r['event'] == 'plan_exit']
        self.assertTrue(exits, [r for r in recs if r['event'] in ('refused', 'error')])
        self.assertIn('buyer pressure faded', exits[0]['reason'])


class FlattenTests(PressureExitTraderTests):
    """A flatten sell still working after hours: the next cycle places no exits beside it."""

    def test_no_exits_beside_a_working_flatten(self):
        self.settings = v1_settings(extended_hours=True)
        b = VirtualBroker(self.tp.mode_dir('virtual') / 'account.json', 10000.0, clock=lambda: self.t,
                          bars=lambda s: self.data.get(s, pd.DataFrame()), **IDEAL)
        self.trader(b).cycle()
        self.data['RUN'] = bars({'09:30': (10.1, 10.15, 10.05, 10.1), '09:35': (10.1, 10.12, 10.02, 10.05),
                                 '09:40': (10.05, 10.06, 9.99, 10.0), '09:45': (10.0, 10.1, 10.0, 10.1)})
        b._bars.clear()
        self.t = at('09:51')
        self.trader(b).cycle()
        self.assertIn('RUN', self.trader(b).ledger.state().held())
        self.t = at('16:30')                               # after hours: the flatten is a limit under the last
        self.data['RUN'] = pd.concat([self.data['RUN'], bars({'16:20': (10.1, 10.12, 10.08, 10.1)}, volume=0)])
        b._bars.clear()
        self.trader(b).flatten('owner')
        self.t = at('16:36')
        self.data['RUN'] = pd.concat([self.data['RUN'], bars({'16:30': (10.2, 10.3, 10.2, 10.25)}, volume=0)])
        b._bars.clear()
        self.trader(b).cycle()
        st = self.trader(b).ledger.state()
        self.assertIn('RUN', st.held())                     # 16:30 bar over the limit, but no volume: unfilled
        self.assertTrue(st.open_orders('RUN', 'flatten'))
        self.assertFalse(st.open_orders('RUN', 'exit'))


if __name__ == '__main__':
    unittest.main()
