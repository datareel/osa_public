# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The higher-timeframe context (osa_sip/htf_context.py) and htf_resistance_block: python3 -m unittest tests.test_htf_context
"""
import datetime
import sys
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

from osa_sip import htf_context as H  # noqa: E402

ET = 'America/New_York'


def frame(closes, start='2026-08-03 04:00', freq='4h', vol=1000.0, last_vol=None, open_shift=0.0):
    idx = pd.date_range(start, periods=len(closes), freq=freq, tz=ET)
    c = np.array(closes, dtype=float)
    o = c - open_shift
    v = np.full(len(c), vol)
    if last_vol is not None:
        v[-1] = last_vol
    return pd.DataFrame({'Open': o, 'High': np.maximum(o, c) * 1.01, 'Low': np.minimum(o, c) * 0.99, 'Close': c,
                         'Volume': v}, index=idx)


class BiasTest(unittest.TestCase):
    def test_bullish_bearish_neutral(self):
        up = frame(list(np.linspace(1.0, 2.0, 80)), last_vol=5000, open_shift=0.05)
        b = H.bias_4h(up)
        self.assertEqual(b['bias'], 'bullish')
        self.assertTrue(b['sar_below'] and b['above_mas'] and b['vol_up'])
        down = frame(list(np.linspace(2.0, 1.0, 80)), last_vol=5000, open_shift=-0.05)
        b = H.bias_4h(down)
        self.assertEqual(b['bias'], 'bearish')
        self.assertTrue(b['sar_above'] and b['below_mas'] and b['vol_down'])
        flat = frame([1.0 + 0.01 * ((-1) ** i) for i in range(80)])
        self.assertIn(H.bias_4h(flat)['bias'], ('neutral', 'bullish', 'bearish'))
        self.assertEqual(H.bias_4h(frame([1, 2]))['bias'], 'unknown')

    def test_to_4h_grid(self):
        m60 = frame([1.0] * 16, start='2026-11-02 04:00', freq='1h')
        b4 = H.to_4h(m60)
        self.assertEqual([t.strftime('%H:%M') for t in b4.index], ['04:00', '08:00', '12:00', '16:00'])


class LevelsTest(unittest.TestCase):
    def test_resistance_support_and_unconfirmed_breakout(self):
        closes = [1.0, 1.1, 1.3, 1.1, 1.0, 0.9, 0.8, 0.9, 1.0, 1.1, 1.0, 0.95, 1.0, 1.05, 1.0]
        d = frame(closes, freq='1D')
        lv = H.levels(d, pd.DataFrame(), 1.0)
        self.assertGreater(lv['resistance'], 1.0)
        self.assertLess(lv['support'], 1.0)
        near = H.levels(d, pd.DataFrame(), lv['resistance'] * 1.005)     # 0.5 % over it: still the resistance
        self.assertEqual(near['resistance'], lv['resistance'])
        self.assertLess(near['resistance_pct'], 0)


class RuleTest(unittest.TestCase):
    def ctx(self, bias, pct):
        return {'4h': {'bias': bias, 'sar_above': True, 'below_mas': True}, 'resistance': 1.0,
                'resistance_kind': 'daily swing high', 'resistance_pct': pct}

    def test_bullish_never_blocks_bearish_near_resistance_does(self):
        self.assertEqual(H.htf_blocks(self.ctx('bullish', 1.0)), '')
        self.assertEqual(H.htf_blocks(self.ctx('neutral', 1.0)), '')
        self.assertIn('4h bearish', H.htf_blocks(self.ctx('bearish', 3.0)))
        self.assertIn('unconfirmed', H.htf_blocks(self.ctx('bearish', -0.5)))
        self.assertEqual(H.htf_blocks(self.ctx('bearish', 8.0)), '')
        self.assertEqual(H.htf_blocks(self.ctx('bearish', None)), '')

    def test_clip_has_no_look_ahead(self):
        m60 = frame([1.0] * 40, start='2026-11-01 04:00', freq='1h')
        d = frame([1.0] * 30, start='2026-10-01 00:00', freq='1D')
        dc, b4 = H.clip(d, m60, pd.Timestamp('2026-11-02 11:09', tz=ET))
        self.assertTrue((b4.index + pd.Timedelta(hours=4) <= pd.Timestamp('2026-11-02 11:09', tz=ET)).all())
        self.assertEqual(dc.index[-1].date(), datetime.date(2026, 11, 2))          # today's partial
        self.assertTrue((dc.index[:-1].date < datetime.date(2026, 11, 2)).all())


class TraderRuleTest(unittest.TestCase):
    def test_off_never_asks_on_blocks_a_bearish_runner(self):
        from test_plan_rules import RunnerHodTests, at, runner_bars
        from osa_sip.broker import trader as tr

        class T(RunnerHodTests):
            def runTest(self):
                pass
        case = T()
        case.setUp() if hasattr(case, 'setUp') else None
        try:
            def run(**over):
                t = case.trader_setup(runner_entry='pullback', tech_gate=False, **over)()
                case.data['RUN'] = runner_bars()
                case.clock['t'] = at('10:31')
                with mock.patch.object(tr.Trader, '_htf_reason', return_value='higher timeframe: 4h bearish') as m:
                    t.cycle()
                return t, m
            t, m = run()
            self.assertFalse(m.called)                                          # off: as before
            t, m = run(htf_resistance_block=True)
            self.assertTrue(m.called)
            self.assertIn('higher timeframe: 4h bearish', [r['reason'] for r in t.ledger.records if r['event'] == 'refused'])
        finally:
            case.doCleanups()


if __name__ == '__main__':
    unittest.main()


class LossReviewHtfTest(unittest.TestCase):
    def test_htf_entry_recorded(self):
        import os
        from test_loss_review import LossReviewTest
        from osa_sip import loss_review as LR

        class C(LossReviewTest):
            def runTest(self):
                pass
        c = C()
        c.setUp()
        try:
            def bars_many(symbols, start, end, feed='sip', timeout=60, timeframe='1Day', adjustment='split'):
                n = 300 if timeframe == '1Day' else 900
                step = '1D' if timeframe == '1Day' else '1h'
                idx = pd.date_range(end - datetime.timedelta(days=299 if timeframe == '1Day' else 40), periods=n,
                                    freq=step, tz='UTC')
                return {s: [{'t': t.strftime('%Y-%m-%dT%H:%M:%SZ'), 'o': 1.0, 'h': 1.05, 'l': 0.95, 'c': 1.0,
                             'v': 1000} for t in idx] for s in symbols}
            with mock.patch.dict(os.environ, {'OSAvar': str(Path(c.tmp.name) / 'var'), 'OSA_DEV_DATA': c.tmp.name}):
                recs = LR.review(c.data, '2026-11-02', fetch=c.fetch, now=datetime.datetime(2026, 11, 2, 21, 0),
                                 log=lambda *a: None, htf_fetch=bars_many)
            h = recs[0]['htf_entry']
            self.assertIn(h['4h']['bias'], ('bullish', 'bearish', 'neutral'))
            self.assertIn('trend', h['daily'])
            self.assertIn('Higher timeframe at entry', (Path(c.tmp.name) / 'journal' / 'losses' / '2026-11-02.md').read_text())
        finally:
            c.tearDown()
