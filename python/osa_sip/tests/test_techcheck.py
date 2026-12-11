# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The technical confirmation gate (techcheck.py; design rule 2026-11-01: "news puts it on the map but there has to be
technical reasons to justify the rating"): each check from synthetic 5 minute bars, the verdict rule (every check
with data passes, no data is neutral, too little data is refused), the public reason text, the day list and the
trader refusing a stock that fails whatever its news. Offline: python3 -m unittest tests.test_techcheck
"""

import datetime
import logging
import sys
import types
import unittest
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from osa_sip import techcheck as T  # noqa: E402
from osa_sip.broker.settings import TradeSettings  # noqa: E402
from osa_sip.broker.trader import Trader  # noqa: E402
from osa_sip.config import Settings  # noqa: E402
from osa_sip.storage import PUBLIC_BANNED  # noqa: E402

ET = 'America/New_York'
DAY = datetime.date(2026, 10, 30)
NOW = pd.Timestamp('2026-10-30 11:00', tz=ET)


def session(day, closes, volume, start='09:30'):
    idx = pd.date_range(pd.Timestamp(f"{day} {start}", tz=ET), periods=len(closes), freq='5min')
    c = np.array(closes, dtype=float)
    return pd.DataFrame({'Open': np.r_[c[0], c[:-1]], 'High': c * 1.002, 'Low': c * 0.998, 'Close': c,
                         'Volume': [volume] * len(c)}, index=idx)


def bars(today_closes, today_volume=5000, prev_close=10.0):
    """Two quiet earlier days (1000 shares a bar, closing at prev_close) and today's first bars."""
    days = [session(DAY - datetime.timedelta(days=d), [prev_close] * 78, 1000) for d in (2, 1)]
    return pd.concat(days + [session(DAY, today_closes, today_volume)])


RUNNER = [10.0 + 0.02 * i + (0.03 if i % 3 == 1 else 0) for i in range(18)]      # steady climb, higher lows
FADE = [10.0 + 0.1 * i for i in range(9)] + [10.8 - 0.12 * i for i in range(9)]  # spikes, then gives it all back
DAILY = {'RSI_14': 62.0, 'ADR_Pct': 0.05, 'Direction': 'Bullish'}


class ChecksTest(unittest.TestCase):
    def test_a_confirmed_runner(self):
        out = T.evaluate(dict(DAILY), 'regular', Settings(), NOW, bars=bars(RUNNER))
        self.assertTrue(out['Tech_Pass'], out['Tech_Refusal'])
        self.assertEqual(out['Tech_Checks'], ';'.join(f"{c}=pass" for c in T.CHECKS))
        self.assertEqual(out['Tech_Passed'], '7/7')
        self.assertTrue(out['Tech_Reasons'].startswith('Above VWAP, holding gains, RVOL 5.0x, higher lows'))
        self.assertIn('daily trend up', out['Tech_Reasons'])
        self.assertIsNone(PUBLIC_BANNED.search(out['Tech_Reasons']))

    def test_a_fade_fails_vwap_hold_and_lows(self):
        out = T.evaluate(dict(DAILY), 'regular', Settings(), NOW, bars=bars(FADE))
        self.assertFalse(out['Tech_Pass'])
        checks = dict(x.split('=') for x in out['Tech_Checks'].split(';'))
        self.assertEqual((checks['vwap'], checks['hold'], checks['higher_lows']), ('fail', 'fail', 'fail'))
        self.assertIn('under VWAP', out['Tech_Refusal'])

    def test_daily_reads_fail_on_their_own(self):
        for over, word in (({'RSI_14': 91}, 'RSI 91 > 85'), ({'Direction': 'Bearish'}, 'daily trend bearish'),
                           ({'ADR_Pct': 0.005}, 'ADR')):
            out = T.evaluate({**DAILY, **over}, 'regular', Settings(), NOW, bars=bars(RUNNER))
            self.assertFalse(out['Tech_Pass'], over)
            self.assertIn(word, out['Tech_Refusal'])

    def test_thin_volume_fails_rvol(self):
        out = T.evaluate(dict(DAILY), 'regular', Settings(), NOW, bars=bars(RUNNER, today_volume=500))
        self.assertIn('RVOL 0.5x < 1.5x', out['Tech_Refusal'])
        self.assertTrue(T.evaluate(dict(DAILY), 'regular', Settings(tech_min_rvol=0.4), NOW,
                                   bars=bars(RUNNER, today_volume=500))['Tech_Pass'])

    def test_no_data_is_neutral_but_too_little_is_refused(self):
        out = T.evaluate({'RSI_14': 50, 'Direction': 'Sideways', 'ADR_Pct': 0.05, 'Change': 0.02}, 'regular',
                         Settings(), NOW, bars=None)
        self.assertTrue(out['Tech_Pass'])                                 # 3 checks with data, all pass
        out = T.evaluate({'RSI_14': 50}, 'regular', Settings(), NOW, bars=None)
        self.assertFalse(out['Tech_Pass'])
        self.assertIn('insufficient technical data (1 of 3', out['Tech_Refusal'])

    def test_early_and_thin_sessions_are_no_data(self):
        """10/30 replay: the 04:00 / 09:30 refusals came from one bar still forming. Only closed bars count, and
        VWAP / hold / higher lows need tech_min_bars; VWAP / lows also need tech_min_coverage of the slots traded."""
        early = pd.Timestamp('2026-10-30 09:41', tz=ET)                   # 09:30, 09:35 closed; 09:40 still forming
        out = T.evaluate(dict(DAILY), 'regular', Settings(), early, bars=bars(FADE))
        checks = dict(x.split('=') for x in out['Tech_Checks'].split(';'))
        self.assertEqual((checks['vwap'], checks['hold'], checks['higher_lows']), ('na', 'na', 'na'))
        self.assertTrue(out['Tech_Pass'], out['Tech_Refusal'])           # judged on the daily checks only
        thin = bars(RUNNER).iloc[::3]                                     # a third of the slots traded
        out = T.evaluate(dict(DAILY), 'regular', Settings(), NOW, bars=thin)
        checks = dict(x.split('=') for x in out['Tech_Checks'].split(';'))
        self.assertEqual((checks['vwap'], checks['higher_lows']), ('na', 'na'))

    def test_night_from_the_quote_path(self):
        ok = T.evaluate(dict(DAILY), 'night', Settings(), NOW, path=[5.0, 5.05, 5.08, 5.12, 5.15, 5.2], base=5.0)
        self.assertTrue(ok['Tech_Pass'], ok['Tech_Refusal'])
        faded = T.evaluate(dict(DAILY), 'night', Settings(), NOW, path=[5.0, 5.6, 5.4, 5.2, 5.0, 4.9], base=5.0)
        self.assertIn("gave back the session's gains", faded['Tech_Refusal'])


class GateTest(unittest.TestCase):
    def test_gate_keeps_the_confirmed_and_logs_the_rest(self):
        good = {'Ticker': 'GOOD', '_bars': bars(RUNNER), **DAILY}
        bad = {'Ticker': 'NEWSY', '_bars': bars(FADE), **DAILY, 'News_Hot_Rating': 'explode'}
        with self.assertLogs('osa_sip.test', level='INFO') as logs:
            kept = T.gate([good, bad], 'regular', Settings(), NOW, logging.getLogger('osa_sip.test'), 'day')
        self.assertEqual([r['Ticker'] for r in kept], ['GOOD'])
        self.assertTrue(any('NEWSY refused: technical check failed' in x for x in logs.output))
        self.assertFalse(bad['Tech_Pass'])                                # the verdict stays on the row
        off = T.gate([dict(bad)], 'regular', Settings(tech_gate=False), NOW, logging.getLogger('x'), 'day')
        self.assertEqual(len(off), 1)

    def test_trader_refuses_on_its_live_bars(self):
        fake = types.SimpleNamespace(phase='regular', now=NOW.to_pydatetime(),
                                     _plan_bars=lambda t: {'GOOD': bars(RUNNER), 'NEWSY': bars(FADE)}.get(t))
        reason = Trader._tech_reason(fake, {'Ticker': 'NEWSY', **DAILY}, 'NEWSY', None, TradeSettings())
        self.assertTrue(reason.startswith('technical check failed'), reason)
        self.assertEqual(Trader._tech_reason(fake, {'Ticker': 'GOOD', **DAILY}, 'GOOD', None, TradeSettings()), '')
        # no bars: the list's own verdict
        self.assertEqual(Trader._tech_reason(fake, {'Ticker': 'X', 'Tech_Pass': 'False',
                                                    'Tech_Refusal': 'technical check failed: lower lows'},
                                             'X', None, TradeSettings()), 'technical check failed: lower lows')


class GateOffTest(unittest.TestCase):
    """tech_gate false restores the lists as they were before the gate: the same picks, scores and levels as a
    build with the gate taken out of the code (the public scrub still applies when the files are written)."""

    def build(self, settings, no_gate=False):
        from osa_sip import daytrade, quotes
        orig_resolve, orig_gate = quotes.resolve_bars, T.gate
        quotes.resolve_bars = lambda t, *a: (bars(FADE if t.startswith('F') else RUNNER), 'test', False)
        if no_gate:
            T.gate = lambda rows, *a, **k: list(rows)
        try:
            base = dict(Close=10.0, Runup_P70=0.2, Dip_P40=0.05, Dip_P75=0.1, Dip_P90=0.15, ATR_14=0.2, **DAILY)
            rows = [{'Ticker': f'{"F" if i % 2 else "R"}{i:02d}', 'Company': f'Co {i}', 'Side': 'Long',
                     'Setup_Score': 40 - i, 'RVOL': 4.0, **base} for i in range(14)]
            keep, _, _ = daytrade.build(rows, None, settings, NOW.to_pydatetime(), logging.getLogger('test'), None)
            cols = ['Ticker', 'Day_Trade_Score', 'Buy_Start', 'Stop_Exit', 'Sell_Target_1']
            return [tuple(r.get(c) for c in cols) for r in keep]
        finally:
            quotes.resolve_bars, T.gate = orig_resolve, orig_gate

    def test_gate_off_equals_no_gate(self):
        kw = dict(intraday=True, intraday_timing=False, charts=False, daytrade_candidates=25, news_hot=False)
        off = self.build(Settings(tech_gate=False, **kw))
        removed = self.build(Settings(tech_gate=True, **kw), no_gate=True)
        on = self.build(Settings(tech_gate=True, **kw))
        self.assertEqual(off, removed)
        self.assertEqual(len(off), 10)
        self.assertTrue(on and all(t[0].startswith('R') for t in on))     # the gate on: the fades are refused
        self.assertNotEqual(on, off)


if __name__ == '__main__':
    unittest.main()
