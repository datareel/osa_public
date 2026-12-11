# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The China small cap timing core (china_timing_mode, broker/china_timing.py; the preset 'china_timing'): the universe,
the entry gate (3 of 4 timeframes, the VWAP, the post-spike lock), the halt-risk sizing, the time stop, the reversal
exit, the hard max loss, the daily cap kill, never overnight (session only, the session room, the 19:55 flatten with
the virtual broker's session-edge fill), the shorts (off by default), the logging, the registry preset (off by
default) and the graduation report. python3 -m unittest tests.test_china_timing (from python/osa_sip)
"""
import datetime
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

import pandas as pd  # noqa: E402

from osa_sip.broker import china_timing as ct  # noqa: E402
from osa_sip.broker import risk  # noqa: E402
from osa_sip.broker.settings import TradePaths, TradeSettings  # noqa: E402
from osa_sip.broker.trader import Trader, entry_type, entry_types  # noqa: E402
from osa_sip.broker.virtual import VirtualBroker  # noqa: E402
from test_broker import DAY, EnvKill, plan_row, v1_settings  # noqa: E402
from test_virtual import IDEAL  # noqa: E402

FACTS = {'CHN': {'Country': 'China', 'Market_Cap': 50.0, 'Sector': 'Technology', 'Industry': 'Software'},
         'USA': {'Country': 'USA', 'Market_Cap': 50.0, 'Sector': 'Energy'}}


def at(hhmm: str, sec: int = 0) -> datetime.datetime:
    h, m = hhmm.split(':')
    return datetime.datetime.combine(DAY, datetime.time(int(h), int(m), sec))


def grid(*labels):
    """An mtf matrix with these labels for 1m, 5m, 15m, 4h."""
    m = {tf: {'s': 7 if lb == 'bull' else 2, 'n': 9, 'l': lb} for tf, lb in zip(ct.TFS, labels)}
    m['align'] = sum(1 for lb in labels if lb == 'bull')
    m['bear'] = sum(1 for lb in labels if lb == 'bear')
    return m


def m1_frame(start: str, closes, volume=20000) -> pd.DataFrame:
    """1 minute bars (naive Eastern) from start, each opening at the close before it."""
    idx, rows, prev = [], [], closes[0]
    for i, c in enumerate(closes):
        idx.append(at(start) + datetime.timedelta(minutes=i))
        rows.append({'Open': prev, 'High': max(prev, c) + 0.01, 'Low': min(prev, c) - 0.01, 'Close': c,
                     'Volume': volume})
        prev = c
    return pd.DataFrame(rows, index=pd.DatetimeIndex(idx))


def m5_frame(rows: dict) -> pd.DataFrame:
    """{'HH:MM': (o, h, l, c)} 5 minute bars, tz-aware Eastern."""
    keys = sorted(rows)
    return pd.DataFrame([dict(zip(('Open', 'High', 'Low', 'Close'), rows[k]), Volume=100000) for k in keys],
                        index=pd.DatetimeIndex([at(k) for k in keys]).tz_localize('America/New_York'))


def rising(start: str, n: int, lo=4.80, hi=5.00):
    return [round(lo + (hi - lo) * i / (n - 1), 4) for i in range(n)]


class PureTests(unittest.TestCase):
    def test_halt_risk_sizing(self):
        """personal's $1,000 a trade with the -$100 cap and a 90 % gap: the cap wins, $100 / 0.9 = $111.11."""
        s = TradeSettings()
        self.assertEqual(ct.effective_dollars(s), 111.11)
        self.assertIn('halt risk', ct.sizing_note(s))
        self.assertEqual(ct.effective_dollars(TradeSettings(china_timing_daily_loss_cap=1000.0)), 1000.0)
        self.assertEqual(ct.effective_dollars(TradeSettings(china_timing_gap_pct=0.0)), 1000.0)
        loss = ct.effective_dollars(s) * 0.9
        self.assertLessEqual(loss, 100.0 + 1e-6)              # a 90 % gap stays within the daily cap
        self.assertEqual(ct.daily_cap(TradeSettings(max_daily_loss=500.0)), 100.0)
        self.assertEqual(ct.daily_cap(TradeSettings(max_daily_loss=50.0)), 50.0)

    def test_entry_gate(self):
        s = TradeSettings()
        self.assertEqual(ct.entry_reason(grid('bull', 'bull', 'bull', 'neutral'), 5.0, 4.9, s), '')
        self.assertIn('2 of 4', ct.entry_reason(grid('bull', 'bull', 'neutral', 'bear'), 5.0, 4.9, s))
        self.assertIn('no grid', ct.entry_reason({'na': 'no data'}, 5.0, 4.9, s))       # fail closed
        self.assertIn('2 of 4', ct.entry_reason(grid('bull', 'na', 'na', 'bull'), 5.0, 4.9, s))   # na never counts
        self.assertIn('under the VWAP', ct.entry_reason(grid('bull', 'bull', 'bull', 'bull'), 4.8, 4.9, s))

    def test_levels_hard_stop_and_t1(self):
        s = TradeSettings()
        lv = ct.levels(5.0, s)
        self.assertEqual(lv['Buy_Start'], 5.01)                           # +0.3 % (5.015 at the tick), marketable
        self.assertEqual(lv['Stop_Exit'], round(5.01 * 0.97, 2))          # the 3 % hard stop rests there
        self.assertEqual(lv['Sell_Target_1'], lv['Sell_Target_2'])        # T1 all out
        self.assertEqual(ct.levels(5.0, TradeSettings(china_timing_disaster_extra_pct=2.0))['Stop_Exit'],
                         round(5.01 * 0.95, 2))
        self.assertEqual(ct.mental_stop(5.0, 4.86, s), '')
        self.assertIn('hard stop', ct.mental_stop(5.0, 4.85, s))

    def test_reversal(self):
        m1 = m1_frame('09:30', rising('09:30', 30) + [5.0, 5.02, 5.03])
        fill = at('10:00')
        self.assertEqual(ct.reversal(m1, fill, []), '')
        before = {'name': 'bear_engulfing', 'tf': '1m', 'direction': 'short', 'time': at('09:58').isoformat()}
        after = {**before, 'time': at('10:01').isoformat()}
        single = {**after, 'name': 'shooting_star'}                       # not confirmed alone
        self.assertEqual(ct.reversal(m1, fill, [before, single]), '')
        self.assertIn('bear_engulfing@1m 10:01', ct.reversal(m1, fill, [after]))
        under = m1_frame('09:30', rising('09:30', 30) + [5.0, 4.6])        # a close back under the VWAP
        self.assertIn('back under the VWAP', ct.reversal(under, fill, []))

    def test_session_room(self):
        s = TradeSettings()
        ends = Trader.SESSION_ENDS
        self.assertEqual(ct.session_room(at('19:39'), 'post', s, ends), '')
        self.assertIn('no new entry', ct.session_room(at('19:40'), 'post', s, ends))
        self.assertIn('no new entry', ct.session_room(at('15:41'), 'regular', s, ends))
        self.assertIn('no new entry', ct.session_room(at('09:15'), 'pre', s, ends))

    def test_entry_type_and_live_off(self):
        self.assertEqual(entry_type({'Model': 'china_timing'}), 'china_timing')
        self.assertEqual(entry_types([{'event': 'entry_levels', 'ticker': 'CHN', 'model': 'china_timing'}]),
                         {'CHN': 'china_timing'})
        live = TradeSettings(china_timing_mode=True, china_timing_short=True).live_settings()
        self.assertFalse(live.china_timing_mode or live.china_timing_short)
        self.assertFalse(TradeSettings().china_timing_short)               # shorts off by default

    def test_graduation(self):
        win = {'result': 'Win', 'net': 2.0, 'cost': 111.0}
        loss = {'result': 'Loss', 'net': -3.3, 'cost': 111.0}
        g = ct.graduation([win] * 50)
        self.assertEqual((g['trades'], g['graduated']), (50, 'no'))      # too few trades
        g = ct.graduation([win] * 95 + [loss] * 5 + [{'result': 'Open', 'net': 0, 'cost': 111}])
        self.assertEqual((g['trades'], g['open'], g['win_pct'], g['graduated']), (100, 1, 95.0, 'yes'))
        self.assertAlmostEqual(g['expectancy'], round((95 * 2.0 - 5 * 3.3) / 100, 2))
        g = ct.graduation([win] * 85 + [loss] * 15)
        self.assertEqual((g['checks']['win_rate'], g['graduated']), (False, 'no'))   # win rate under 90 %
        g = ct.graduation([{**win, 'net': 0.2}] * 95 + [{**loss, 'net': -10.0}] * 5)
        self.assertEqual((g['checks']['expectancy'], g['graduated']), (False, 'no'))  # negative expectancy
        g = ct.graduation([win] * 100, extra_slippage_pct=1.0)            # 2 x 1 % of $111 more per trade
        self.assertAlmostEqual(g['expectancy'], round(2.0 - 2.22, 2))
        self.assertIn('graduated: no', ct.graduation_text(g))


class CoreBase(unittest.TestCase):
    """A virtual china_timing trader: CHN (China small cap) and USA on the list, CHN's 1 minute bars rising to 5.00
    over its VWAP, its grid 3 of 4 bullish; the virtual broker fills from CHN's 5 minute bars (and the 1 minute bars
    at the session edge)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.tp = TradePaths(Path(self.tmp.name))
        self.tp.create('virtual')
        self.plan = Path(self.tmp.name) / 'plan.csv'
        pd.DataFrame([plan_row(Ticker='CHN', Close=5.0, Reference_Price=5.0, Buy_Start=4.9, Add_Price=4.9,
                               Stop_Exit=4.5, Sell_Target_1=5.5, Sell_Target_2=5.6, Intraday_Last=5.0),
                      plan_row(Ticker='USA', Close=5.0, Reference_Price=5.0, Buy_Start=4.9, Add_Price=4.9,
                               Stop_Exit=4.5, Sell_Target_1=5.5, Sell_Target_2=5.6, Intraday_Last=5.0)]
                     ).to_csv(self.plan, index=False)
        self.clock = {'t': at('10:26')}
        self.m1 = {'CHN': m1_frame('09:30', rising('09:30', 56)), 'USA': m1_frame('09:30', rising('09:30', 56))}
        self.m5 = {'CHN': m5_frame({'10:15': (4.95, 4.99, 4.94, 4.98), '10:20': (4.98, 5.0, 4.97, 5.0)}),
                   'USA': m5_frame({'10:20': (4.98, 5.0, 4.97, 5.0)})}
        self.grids = {'CHN': grid('bull', 'bull', 'bull', 'neutral'), 'USA': grid('bull', 'bull', 'bull', 'bull')}
        self.items = []
        self.headline = False
        self.over = {}
        self.patches = [
            mock.patch.object(ct, 'facts', side_effect=lambda root, tk: dict(FACTS.get(tk, {}))),
            mock.patch('osa_sip.broker.candles.gainers', return_value=[]),
            mock.patch.object(ct, 'fresh_headline', side_effect=lambda *a, **k: self.headline),
            mock.patch.object(Trader, '_mtf', lambda tr, tk: self.grids.get(tk, {'na': 'none'})),
            mock.patch.object(Trader, '_china_m1', lambda tr, tk: self._closed(tk)),
            mock.patch('osa_sip.broker.trader.pattern_signal_mod.pattern_checks', side_effect=lambda *a, **k: self.items),
        ]
        for p in self.patches:
            p.start()
            self.addCleanup(p.stop)

    def _closed(self, tk):
        m = self.m1.get(tk)
        if m is None:
            return pd.DataFrame()
        return m[m.index + pd.Timedelta(minutes=1) <= pd.Timestamp(self.clock['t'])]

    def settings(self, **over):
        base = dict(china_timing_mode=True, max_position_dollars=5000.0, max_risk_per_trade=2000.0,
                    max_total_exposure=100000.0, max_daily_loss=500.0, extended_hours=True, bar_cache_mode='off',
                    min_price=0.01, max_open_positions=10, goal_enabled=False, pre_entry_end='09:29',
                    entry_end='15:50', post_entry_end='19:50')
        return v1_settings(**{**base, **self.over, **over})

    def trader(self, **over):
        s = self.settings(**over)
        if not hasattr(self, 'b'):
            self.b = VirtualBroker(self.tp.mode_dir('virtual') / 'account.json', 100000.0,
                                   clock=lambda: self.clock['t'], bars=lambda sym: self.m5.get(sym, pd.DataFrame()),
                                   bars1m=lambda sym: self.m1.get(sym), ledger_dir=self.tp.mode_dir('virtual'), **IDEAL)
        self.b._bars.clear()

        def sleep(sec):
            self.clock['t'] += datetime.timedelta(seconds=sec)
        return Trader('virtual', s, self.tp, self.b, self.plan, clock=lambda: self.clock['t'],
                      bars_loader=lambda sym: self.m5.get(sym), kill=EnvKill(self.tp.kill_file), sleep=sleep)

    def cycle(self, when=None, **over):
        if when:
            self.clock['t'] = at(when) if isinstance(when, str) else when
        t = self.trader(**over)
        t.cycle()
        return t

    def recs(self, t, event, ticker='CHN'):
        return [r for r in t.ledger.records if r['event'] == event and r.get('ticker') == ticker]

    def enter_and_fill(self):
        """CHN bought at 10:26 (5.02 limit), the 10:30 bar fills it, the 10:36 cycle records the fill."""
        t = self.cycle()
        self.m5['CHN'] = pd.concat([self.m5['CHN'], m5_frame({'10:30': (5.0, 5.05, 4.99, 5.03)})])
        self.m1['CHN'] = m1_frame('09:30', rising('09:30', 56) + [5.0, 5.01, 5.02, 5.03, 5.03, 5.04, 5.04, 5.05,
                                                                5.05, 5.05])
        t = self.cycle('10:36')
        self.assertIn('CHN', t.ledger.state().held(), [r for r in t.ledger.records if r['event'] == 'refused'])
        return t


class CoreEntryTests(CoreBase):
    def test_entry_size_logging_and_universe(self):
        t = self.cycle()
        lv = self.recs(t, 'entry_levels')
        self.assertEqual(len(lv), 1, [r for r in t.ledger.records if r['event'] == 'refused'])
        self.assertEqual((lv[0]['model'], lv[0]['entry_type']), ('china_timing', 'china_timing'))
        china = lv[0]['china']
        self.assertEqual((china['country'], china['sector'], china['industry']), ('China', 'Technology', 'Software'))
        self.assertEqual((china['aligned'], china['size_dollars']), (3, 111.11))
        placed = [r['intent'] for r in t.ledger.records if r['event'] == 'placed' and r['intent']['ticker'] == 'CHN']
        self.assertEqual([(p['leg'], p['quantity'], p['limit_price']) for p in placed], [('b1', 22, 5.01)])
        self.assertLessEqual(22 * 5.01, 111.12)                          # the halt-risk size, not $1,000
        self.assertFalse(self.recs(t, 'entry_levels', 'USA'))            # not a China small cap: never traded
        self.assertFalse(self.recs(t, 'refused', 'USA'))

    def test_two_of_four_aligned_is_refused(self):
        self.grids['CHN'] = grid('bull', 'bull', 'neutral', 'bear')
        t = self.cycle()
        self.assertFalse(self.recs(t, 'entry_levels'))
        self.assertTrue(any('2 of 4 timeframes aligned' in r['reason'] for r in self.recs(t, 'refused')))

    def test_under_the_vwap_is_refused(self):
        self.m1['CHN'] = m1_frame('09:30', [5.5] * 40 + rising('10:10', 16, 4.6, 4.9))
        t = self.cycle()
        self.assertFalse(self.recs(t, 'entry_levels'))
        self.assertTrue(any('under the VWAP' in r['reason'] for r in self.recs(t, 'refused')))

    def test_post_spike_lock_no_catalyst(self):
        """A no-catalyst first spike of CHN today: no long for the rest of the day (and no short with shorts off)."""
        closes = [4.0] * 20 + [5.2, 5.1] + rising('09:52', 34, 4.9, 5.0)
        vols = [1000] * 20 + [200000] + [20000] * 35
        m = m1_frame('09:30', closes)
        m['Volume'] = vols
        self.m1['CHN'] = m
        t = self.cycle()
        self.assertFalse(self.recs(t, 'entry_levels'))
        self.assertTrue(any('post-spike lock' in r['reason'] for r in self.recs(t, 'refused')))
        self.assertEqual(t.china_short_rows, [])
        self.headline = True                                            # a catalyst: no lock
        t = self.cycle('10:27')
        self.assertTrue(self.recs(t, 'entry_levels'))

    def test_kill_and_session_room(self):
        t = self.cycle(china_timing_kill=True)
        self.assertFalse(self.recs(t, 'entry_levels'))
        t = self.cycle('19:41')                                          # post: within 15 min of the 19:55 end
        self.assertFalse(self.recs(t, 'entry_levels'))

    def test_hard_flags_stay_on_with_no_long_off(self):
        """toxicity_hard_flags: step 1 runs with china_no_long False (the core trades China small caps) and a hard
        flag (a late filing) still refuses."""
        seen = {}

        def tox(ticker, row, now, *a, **k):
            seen.update(k)
            return 'toxicity 70 hard flags: late_filing 2026-10-20 10-K', {'hard_flags': ['late_filing']}
        with mock.patch('osa_sip.broker.trader.tox_flags.pre_buy_toxicity', side_effect=tox):
            t = self.cycle(toxicity_hard_flags=True, toxicity_mode='gate', china_small_cap_no_long=False)
        self.assertIs(seen.get('china_no_long'), False)
        self.assertFalse(self.recs(t, 'entry_levels'))
        self.assertTrue(any('late_filing' in r['reason'] for r in self.recs(t, 'refused')))


class CoreExitTests(CoreBase):
    def exits(self, t):
        return [r['reason'] for r in self.recs(t, 'plan_exit')]

    def test_t1_all_out_and_resting_disaster_stop(self):
        t = self.enter_and_fill()
        t = self.cycle('10:37')
        legs = [(r['intent']['leg'], r['intent']['order_type'], r['intent'].get('limit_price'),
                 r['intent'].get('stop_price'), r['intent']['quantity'])
                for r in t.ledger.records if r['event'] == 'placed' and r['intent']['purpose'] == 'exit']
        lv = ct.levels(5.0, self.settings())
        self.assertIn(('x1t', 'LIMIT', lv['Sell_Target_1'], None, 22), legs)            # T1, all 22 shares
        self.assertIn(('x1s', 'STOP_LOSS', None, lv['Stop_Exit'], 22), legs)            # the resting 3 % stop

    def test_time_stop(self):
        t = self.enter_and_fill()
        t = self.cycle('10:40')
        self.assertFalse(self.exits(t))
        t = self.cycle('10:46')                                          # 10 min after the 10:36 fill line
        self.assertTrue(any('time stop' in w for w in self.exits(t)), self.exits(t))
        self.assertTrue([r for r in t.ledger.records if r['event'] == 'placed' and r['intent']['leg'] == 'xs'])

    def test_reversal_pattern_exit(self):
        t = self.enter_and_fill()
        self.items = [{'name': 'three_inside_down', 'tf': '1m', 'direction': 'short',
                       'time': at('10:37').isoformat()}]
        self.clock['t'] = at('10:39')
        t = self.trader()
        t.fast_pass()
        self.assertTrue(any('three_inside_down@1m' in w for w in self.exits(t)), self.exits(t))

    def test_vwap_loss_exit(self):
        t = self.enter_and_fill()
        self.m1['CHN'] = pd.concat([self.m1['CHN'], m1_frame('10:40', [4.7, 4.7])])
        self.clock['t'] = at('10:42')
        t = self.trader()
        t.fast_pass()
        self.assertTrue(any('back under the VWAP' in w for w in self.exits(t)), self.exits(t))

    def test_mental_stop(self):
        t = self.enter_and_fill()
        self.m5['CHN'] = pd.concat([self.m5['CHN'], m5_frame({'10:35': (5.0, 5.0, 4.80, 4.80)})])
        self.clock['t'] = at('10:40', 30)
        t = self.trader()
        t.fast_pass()
        self.assertTrue(any('hard stop' in w for w in self.exits(t)), self.exits(t))

    def test_daily_cap_kills_the_core(self):
        """The day's P&L at -$100 (the china cap, under max_daily_loss 500) trips the kill switch for the day."""
        self.over = dict(china_timing_daily_loss_cap=100.0, china_timing_gap_pct=10.0)     # $1,000 a trade
        t = self.enter_and_fill()
        self.assertEqual(t.ledger.state().held()['CHN'].shares, 199)
        self.assertEqual(t._trip_settings().max_daily_loss, 100.0)
        self.m5['CHN'] = pd.concat([self.m5['CHN'], m5_frame({'10:35': (5.0, 5.0, 4.45, 4.45)})])
        t = self.cycle('10:41')
        kills = [r for r in t.ledger.records if r['event'] == 'kill']
        self.assertTrue(kills and kills[0]['category'] == risk.DAILY_LOSS, kills)
        self.assertTrue(kills[0]['auto_reset_at'].startswith(str(DAY + datetime.timedelta(days=1))))   # for the day
        self.assertTrue(t.kill.tripped())
        self.grids['USA'] = grid('bull', 'bull', 'bull', 'bull')
        FACTS['USA2'] = FACTS['CHN']
        try:
            t = self.cycle('10:46')
        finally:
            FACTS.pop('USA2')
        self.assertEqual(len([r for r in t.ledger.records if r['event'] == 'entry_levels']), 1)   # no new entries


class NeverOvernightTests(CoreBase):
    def test_session_only_before_the_regular_end(self):
        t = self.enter_and_fill()
        t = self.cycle('15:51', china_timing_max_hold_min=0.0)
        self.assertTrue(self.recs(t, 'session_only_exit'), [r['event'] for r in t.ledger.records][-10:])

    def test_1955_flatten_sells_with_the_session_edge(self):
        """Held in the after hours at 19:55:10: the flatten's limit sell fills from the 1 minute bars (before the fix it
        expired at 20:00 and the position was carried overnight, 11/02 news_trader)."""
        pd.DataFrame([plan_row(Ticker='CHN', Close=5.0, Reference_Price=5.0, Buy_Start=4.9, Add_Price=4.9,
                               Stop_Exit=4.5, Sell_Target_1=5.5, Sell_Target_2=5.6, Intraday_Last=5.0,
                               Session_Phase='post')]).to_csv(self.plan, index=False)
        self.m1['CHN'] = m1_frame('19:00', rising('19:00', 26))
        self.m5['CHN'] = m5_frame({'19:15': (4.9, 4.95, 4.89, 4.94), '19:20': (4.95, 5.0, 4.94, 5.0)})
        t = self.cycle('19:26')
        self.assertTrue(self.recs(t, 'entry_levels'), [r for r in t.ledger.records if r['event'] == 'refused'])
        self.m5['CHN'] = pd.concat([self.m5['CHN'], m5_frame({'19:30': (5.0, 5.05, 4.99, 5.03),
                                                             '19:35': (5.03, 5.05, 5.0, 5.03)})])
        t = self.cycle('19:41', china_timing_max_hold_min=0.0)
        self.assertIn('CHN', t.ledger.state().held())
        self.m5['CHN'] = pd.concat([self.m5['CHN'], m5_frame({k: (5.03, 5.06, 5.0, 5.04) for k in
                                                             ('19:40', '19:45', '19:50', '19:55')})])
        self.m1['CHN'] = m1_frame('19:00', rising('19:00', 26) + [5.03] * 34)          # to 19:59
        self.clock['t'] = at('19:55', 10)
        t = self.trader(china_timing_max_hold_min=0.0)
        out = t.flatten()
        self.assertNotIn('not filled yet', out)
        self.assertNotIn('CHN', t.ledger.state().held())
        self.assertEqual(self.b.positions(), {})
        from osa_sip.broker.ledger import Ledger
        edge = [r for r in Ledger(self.tp.ledger_file('virtual', DAY)).records
                if r['event'] == 'virtual_edge_fill' and r['ticker'] == 'CHN']
        self.assertEqual(edge[0]['source'], '1m')


class ShortTests(CoreBase):
    def test_virtual_broker_supports_shorts_but_off_by_default(self):
        t = self.trader()
        self.assertEqual(self.b.account_type(), 'MARGIN')
        from osa_sip.broker.short_trader import ShortTrader
        st = ShortTrader('virtual', self.settings(), self.tp, self.b, lambda: self.clock['t'], kill=t.kill)
        self.assertEqual(st.gate(), 'allow_short is off')
        st = ShortTrader('virtual', self.settings(china_timing_short=True), self.tp, self.b, lambda: self.clock['t'],
                         kill=t.kill)
        self.assertEqual(st.gate(), '')

    def test_first_spike_short_row_and_entry(self):
        closes = [4.0] * 20 + [5.2, 5.1] + rising('09:52', 34, 4.9, 5.0)[:4]
        m = m1_frame('09:30', closes)
        m['Volume'] = [1000] * 20 + [200000] + [20000] * 5
        self.m1['CHN'] = m
        self.m5['CHN'] = m5_frame({'09:50': (4.0, 5.25, 4.0, 5.1)})
        t = self.cycle('09:56', china_timing_short=True)
        self.assertEqual(len(t.china_short_rows), 1)
        r = t.china_short_rows[0]
        self.assertEqual((r['Ticker'], r['Short_Entry']), ('CHN', round(closes[-1], 2)))
        self.assertGreater(r['Stop_Cover'], 5.2)
        from osa_sip.broker.short_trader import ShortTrader
        st = ShortTrader('virtual', self.settings(china_timing_short=True), self.tp, self.b, lambda: self.clock['t'],
                         kill=t.kill, extra_rows=t.china_short_rows)
        st.cycle()
        lv = [x for x in st.ledger.records if x['event'] == 'short_levels']
        self.assertEqual((lv[0]['entry_type'], lv[0]['china']['country']), ('china_timing_short', 'China'))
        placed = [x['intent'] for x in st.ledger.records if x['event'] == 'placed']
        self.assertEqual(placed[0]['quantity'], int(111.11 / r['Short_Entry']))


class PresetTests(unittest.TestCase):
    def test_preset_registered_off_and_listed(self):
        from osa_sip.cores import registry
        from osa_sip import journal_view
        import dataclasses
        fields = {f.name for f in dataclasses.fields(TradeSettings)}
        self.assertIn('china_timing', registry.OFF_BY_DEFAULT)
        self.assertEqual(sorted(k for k in registry.PRESETS['china_timing'] if k not in fields), [])
        # the presets are data (cores/core_presets.json is a generic example; OSA's own are private): this test lays
        # its own values over the preset's settings
        p = dict(registry.PRESETS['china_timing'], china_timing_mode=True, china_small_cap_no_long=False,
                 toxicity_hard_flags=True, china_timing_short=False, china_timing_position_dollars=400.0,
                 china_timing_daily_loss_cap=50.0, china_timing_gap_pct=50.0)
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ, {'OSA_DEV_DATA': d}), \
                mock.patch.dict(registry.PRESETS, {'china_timing': p}):                    # DEV's cores: d
            main = Path(d)
            (main / 'trading').mkdir()
            (main / 'trading' / 'trade_settings_paper.json').write_text(json.dumps({'china_small_cap_no_long': True}))
            root, made = registry.init_core(str(main), 'china_timing', 'personal', preset='china_timing')
            self.assertTrue((Path(root) / 'var' / 'managers.off').exists())
            got = json.loads((Path(root) / 'trading' / 'trade_settings_paper.json').read_text())
            self.assertFalse(got['china_small_cap_no_long'])
            self.assertIn(('china_timing', False), journal_view.cores(main))    # the pickers list it, off
            from osa_sip.manager import DevCores
            started = []
            dc = DevCores('trader', '/nonexistent', d, interval=0, runner=lambda argv, env: started.append(argv),
                          node=json.loads((Path(root) / 'core.json').read_text())['node'])
            dc.tick(1e9, main=str(main))
            self.assertEqual(started, [])                                # off: the managers never start it
            s = TradeSettings(**{k: v for k, v in got.items() if k in fields})
            self.assertEqual(ct.effective_dollars(s), 100.0)        # min(400, 50 / 50 %)

    def test_journal_graduation_section(self):
        from osa_sip import journal
        from osa_sip.broker.ledger import Ledger
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ, {'OSA_DEV_DATA': d}):  # DEV's cores: d
            led = Path(d) / 'cores' / 'china_timing' / 'trading' / 'webull' / 'virtual' / f"{DAY}.jsonl"
            led.parent.mkdir(parents=True)
            L = Ledger(led, clock=lambda: at('10:00'))
            L.append('entry_levels', ticker='CHN', model='china_timing', entry_type='china_timing', levels={})
            for leg, side, price in (('b1', 'BUY', 5.0), ('x1t', 'SELL', 5.15)):
                cid = f"osa{leg}CHN"
                L.append('placed', intent={'ticker': 'CHN', 'leg': leg, 'side': side, 'order_type': 'LIMIT',
                                           'quantity': 22, 'client_order_id': cid, 'limit_price': price,
                                           'purpose': 'entry' if side == 'BUY' else 'exit', 'session': 'CORE'})
                L.append('status', client_order_id=cid, ticker='CHN', status='FILLED', filled_qty=22.0,
                         filled_price=price)
            g = journal.graduation_card(Path(d), str(DAY), str(DAY))['china_timing']
            self.assertEqual((g['trades'], g['wins'], g['graduated']), (1, 1, 'no'))
            self.assertAlmostEqual(g['expectancy'], 3.3)


if __name__ == '__main__':
    unittest.main()
