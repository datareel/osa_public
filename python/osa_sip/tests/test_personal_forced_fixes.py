# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
11/04 close review section 5, the personal core's forced buys (6 of 14 cancelled as "setup broken" within minutes):
  a. low_since counts only bars that opened at or after the first entry placement (CMTG: cancelled 26 s after the
     buy on the low of the 5 minute bar that held the placement time), the cached 1 minute bars when fresh;
  b. a forced buy refreshes its price first and skips a stale quote, a halt (a resumption still ahead: OMH / CHSN
     were placed during LULD pauses) and a name inside the resume window; the refreshed price replaces the list's
     or the gainers list's (DUOG);
  c. halt_guard on: the forced path takes its refusal, and a forced buy still working is cancelled on a halt.
python3 -m unittest tests.test_personal_forced_fixes (from python/osa_sip)
"""
from __future__ import annotations

import os
import datetime
import sys
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

import pandas as pd  # noqa: E402

from osa_sip.broker import personal_quota as dq  # noqa: E402
from osa_sip.broker.trader import Trader  # noqa: E402
from test_broker import EnvKill, Harness, falling_bars, plan_row  # noqa: E402
from test_broker import at as at_hm  # noqa: E402
from test_personal_quota import QuotaBase, at, row  # noqa: E402
from test_loss_fixes import halt_item  # noqa: E402
os.environ['OSA_QUOTA_CORE'] = 'personal'   # the quota's core for these tests (never the live data root's flags/quota_core)

REAL_HALT_OPEN = Trader._halt_open          # QuotaBase patches it; the halt tests here use the real one


def forced(t):
    return [r for r in t.ledger.records if r['event'] == 'entry_levels' and (r.get('quota') or {}).get('forced')]


def bars5(points):
    """5 minute bars (ET, tz-aware): [(HH:MM, low, close)]."""
    idx = pd.DatetimeIndex([at(t) for t, _, _ in points]).tz_localize('America/New_York')
    return pd.DataFrame({'Open': [c for *_, c in points], 'High': [c + 0.05 for *_, c in points],
                         'Low': [lo for _, lo, _ in points], 'Close': [c for *_, c in points],
                         'Volume': [1000] * len(points)}, index=idx)


class LowSinceTests(unittest.TestCase):
    """a: the bar holding the placement time never counts."""

    def trader(self, when, bars, **settings):
        h = Harness(rows=[plan_row()])
        self.addCleanup(h.close)
        for k, v in settings.items():
            setattr(h.settings, k, v)
        t = h.trader(when)
        t._bars = {'RUN': bars}
        return t

    def test_placement_bar_does_not_count(self):
        bars = bars5([('10:00', 1.62, 1.75), ('10:05', 1.74, 1.76)])
        t = self.trader(datetime.datetime.combine(at('10:00').date(), datetime.time(10, 6)), bars)
        placed = datetime.datetime.combine(at('10:00').date(), datetime.time(10, 3, 9))
        self.assertEqual(t.low_since('RUN', placed), 1.74)           # CMTG: 1.62 was before the buy
        self.assertEqual(t.low_since('RUN', at('10:05')), 1.74)      # a bar opening at the placement counts
        self.assertEqual(t.low_since('RUN', at('10:00')), 1.62)
        self.assertIsNone(t.low_since('RUN', datetime.datetime.combine(at('10:00').date(), datetime.time(10, 5, 1))))

    def test_fresh_1m_cache_is_read_first(self):
        bars = bars5([('10:00', 1.62, 1.75), ('10:05', 1.60, 1.76)])
        m1 = pd.DataFrame({'Open': [1.75] * 3, 'High': [1.8] * 3, 'Low': [1.70, 1.73, 1.74], 'Close': [1.75] * 3,
                           'Volume': [100] * 3},
                          index=pd.DatetimeIndex([at('10:03'), at('10:04'), at('10:05')]))
        now = datetime.datetime.combine(at('10:00').date(), datetime.time(10, 6))
        t = self.trader(now, bars, bar_cache_mode='patterns')
        placed = datetime.datetime.combine(at('10:00').date(), datetime.time(10, 3, 9))
        with mock.patch('osa_sip.bar_cache.frame', return_value=m1):
            self.assertEqual(t.low_since('RUN', placed), 1.73)       # 10:04 on: the 10:03 minute held the buy
        self.assertEqual(t.low_since('RUN', placed), 1.60)           # no cache: the 5 minute bars after the buy

    def test_a_low_before_the_buy_keeps_the_buys_one_after_cancels(self):
        h = Harness(rows=[plan_row(Entry_Style='Scale in', Buy_Start=9.8, Add_Price=9.5, Stop_Exit=9.2,
                                   Intraday_Last=9.9)])
        self.addCleanup(h.close)
        placed = datetime.datetime.combine(at('10:00').date(), datetime.time(10, 3, 9))
        h.trader(placed).cycle()
        self.assertEqual(len(h.state().open_orders(purpose='entry')), 3)
        orig = h.broker.update_prices
        h.broker.update_prices = lambda prices, now=None: orig({'RUN': 9.9}, now)
        day = at('10:00').date()
        before = falling_bars(day, [(360, 9.1, 9.9), (365, 9.6, 9.9)])        # 10:00 bar held the placement
        h.trader(at_hm(10, 6), bars_loader=lambda s: before).cycle()
        self.assertEqual(len(h.state().open_orders(purpose='entry')), 3)
        after = falling_bars(day, [(360, 9.1, 9.9), (365, 9.15, 9.6)])         # 10:05: after the buy
        t = h.trader(at_hm(10, 8), bars_loader=lambda s: after)
        t.cycle()
        broken = [r for r in t.ledger.records if r['event'] == 'entry_broken']
        self.assertEqual(broken[-1]['low'], 9.15)
        self.assertEqual(h.state().open_orders(purpose='entry'), [])


class ForcedRefreshTests(QuotaBase):
    """b / c: the forced candidate's price and halt checks (virtual, the virtual broker's bars)."""
    mode = 'virtual'

    def trader(self, when, bars, **over):
        return Trader('virtual', self.settings(**over), self.tp, self.broker, self.plan, clock=lambda: at(when),
                      kill=EnvKill(self.tp.kill_file), sleep=lambda s: None, bars_loader=lambda sym: bars)

    def check(self, t, prices=None, ticker='RUN', halts=()):
        with mock.patch.object(Trader, '_halt_open', REAL_HALT_OPEN), \
                mock.patch.object(Trader, '_halt_items', lambda tr, tk: list(halts)):
            return t._quota_impossible(ticker, row(ticker), prices if prices is not None else {}, set(),
                                       t.ledger.state())

    def test_refreshed_price_replaces_the_list_price(self):
        t = self.trader('10:00', bars5([('09:50', 62.0, 62.4), ('09:55', 62.3, 62.5)]))
        prices = {'RUN': 67.56}                                    # DUOG: the gainers list's price
        self.assertEqual(self.check(t, prices), ('', 62.5))
        self.assertEqual(prices['RUN'], 62.5)

    def test_a_bar_still_forming_is_fresh(self):
        t = self.trader('10:02', bars5([('09:55', 9.9, 10.0), ('10:00', 9.95, 10.1)]))
        self.assertEqual(self.check(t), ('', 10.1))

    def test_stale_quote_skips(self):
        t = self.trader('10:00', bars5([('09:45', 9.9, 10.0), ('09:50', 9.9, 10.0)]))   # closed 09:55: 5 min
        why, last = self.check(t, {'RUN': 10.0})
        self.assertIsNone(last)
        self.assertTrue(why.startswith('stale quote: the last bar (09:50) closed 300 s ago'), why)
        t = self.trader('09:56', bars5([('09:45', 9.9, 10.0), ('09:50', 9.9, 10.0)]))   # 60 s: fresh
        self.assertEqual(self.check(t), ('', 10.0))
        self.assertEqual(dq.QUOTE_MAX_AGE_SEC, 90)

    def test_stale_skip_moves_to_the_next_candidate(self):
        fresh = bars5([('09:50', 9.9, 10.0), ('09:55', 9.9, 10.0)])
        stale = bars5([('09:40', 9.9, 10.0), ('09:45', 9.9, 10.0)])
        self.write([row('OLD', score=20), row('NEW', score=10)])
        t = Trader('virtual', self.settings(personal_quota_regular_target=1, personal_quota_schedule={'10:00': 1}),
                   self.tp, self.broker, self.plan, clock=lambda: at('10:00'), kill=EnvKill(self.tp.kill_file),
                   sleep=lambda s: None, bars_loader=lambda sym: stale if sym == 'OLD' else fresh)
        t.cycle()
        skips = {r['ticker']: r['reason'] for r in t.ledger.records if r['event'] == 'quota_skip'}
        self.assertTrue(skips['OLD'].startswith('stale quote'))
        self.assertEqual([r['ticker'] for r in forced(t)], ['NEW'])

    def test_fresh_1m_cache_price_first(self):
        t = self.trader('10:00', bars5([('09:50', 9.9, 10.0), ('09:55', 9.9, 10.0)]), bar_cache_mode='patterns')
        m1 = pd.DataFrame({'Open': [9.5], 'High': [9.6], 'Low': [9.4], 'Close': [9.55], 'Volume': [100]},
                          index=pd.DatetimeIndex([at('09:59')]))
        with mock.patch('osa_sip.bar_cache.frame', return_value=m1), \
                mock.patch('osa_sip.bar_cache.refresh', return_value={'asked': [], 'written': 0}) as ref:
            self.assertEqual(self.check(t), ('', 9.55))
        ref.assert_called_once()

    def test_halt_with_the_resume_still_ahead_skips(self):
        """OMH 11/04: halted 09:51:13, the item already 'resumed 10:01:13', forced at 10:00:09."""
        t = self.trader('10:00', bars5([('09:50', 5.9, 6.18), ('09:55', 6.1, 6.18)]))
        halts = [halt_item(at('09:51'), at('10:01'))]
        self.assertEqual(self.check(t, halts=halts), ('halted', None))
        with mock.patch.object(Trader, '_halt_items', lambda tr, tk: list(halts)):
            self.assertTrue(REAL_HALT_OPEN(t, 'RUN'))
            self.assertEqual(t._halt_guard_reason('RUN'), '')            # halt_guard off
        g = self.trader('10:00', bars5([('09:55', 6.1, 6.18)]), halt_guard=True)
        with mock.patch.object(Trader, '_halt_items', lambda tr, tk: list(halts)):
            self.assertEqual(g._halt_guard_reason('RUN'), 'step3 halt: halted (resumes at 10:01:00 ET)')

    def test_open_halt_skips(self):
        t = self.trader('10:00', bars5([('09:55', 6.1, 6.18)]))
        self.assertEqual(self.check(t, halts=[halt_item(at('09:58'))]), ('halted', None))

    def test_resume_window(self):
        t = self.trader('10:00', bars5([('09:55', 6.1, 6.18)]))
        why, _ = self.check(t, halts=[halt_item(at('09:50'), at('09:58'))])
        self.assertEqual(why, 'halt resumed 2m00s ago (resume window 5 min)')
        self.assertEqual(self.check(t, halts=[halt_item(at('09:40'), at('09:54'))]), ('', 6.18))
        t = self.trader('10:00', bars5([('09:55', 6.1, 6.18)]), halt_guard_resume_min=0)
        why, _ = self.check(t, halts=[halt_item(at('09:50'), at('09:58'))])
        self.assertIn(f"resume window {dq.HALT_RESUME_MIN:g} min", why)

    def test_halt_guard_on_is_respected(self):
        """c: halt_guard's own window (10 min here) refuses the forced buy too."""
        t = self.trader('10:00', bars5([('09:55', 6.1, 6.18)]), halt_guard=True, halt_guard_resume_min=10)
        why, last = self.check(t, halts=[halt_item(at('09:40'), at('09:53'))])
        self.assertIsNone(last)
        self.assertEqual(why, 'halt_guard: step3 halt: resumed 7m00s ago (halt_guard_resume_min 10)')
        t = self.trader('10:00', bars5([('09:55', 6.1, 6.18)]), halt_guard=False, halt_guard_resume_min=10)
        self.assertEqual(self.check(t, halts=[halt_item(at('09:40'), at('09:53'))]),
                         ('halt resumed 7m00s ago (resume window 10 min)', None))     # b's window, guard off


class ForcedHaltCancelTests(QuotaBase):
    """c: a forced buy still working when its ticker halts is cancelled under halt_guard (it no longer is exempt)."""

    def after(self, **over):
        """A forced buy placed at 10:00 still working; at 10:05 a halt item from 10:02 and halt_guard per `over`:
        the halt cancel pass alone (the dry-run broker would fill the marketable buy in a full cycle)."""
        self.write([row('RUN', score=10)])
        t = self.cycle('10:00', personal_quota_regular_target=1, personal_quota_schedule={'10:00': 1})
        self.assertEqual([r['ticker'] for r in forced(t)], ['RUN'])
        self.assertTrue(t.ledger.state().open_orders('RUN', 'entry'))
        t = Trader(self.mode, self.settings(**over), self.tp, self.broker, self.plan, clock=lambda: at('10:05'),
                   kill=EnvKill(self.tp.kill_file), sleep=lambda s: None)
        with mock.patch.object(Trader, '_halt_items', lambda tr, tk: [halt_item(at('10:02'))]):
            t._cancel_halted_entries()
        return t

    def test_working_forced_buy_cancelled_on_a_halt(self):
        t = self.after(halt_guard=True)
        self.assertTrue([r for r in t.ledger.records if r['event'] == 'entry_halted' and r['ticker'] == 'RUN'])
        self.assertFalse(t.ledger.state().open_orders('RUN', 'entry'))

    def test_halt_guard_off_keeps_it(self):
        t = self.after()
        self.assertFalse([r for r in t.ledger.records if r['event'] == 'entry_halted'])
        self.assertTrue(t.ledger.state().open_orders('RUN', 'entry'))

if __name__ == '__main__':
    unittest.main()
