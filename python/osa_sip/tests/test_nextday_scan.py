# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The next-day runner scan (osa_sip/nextday_scan.py). Offline: python3 -m unittest tests.test_nextday_scan
"""

import datetime
import io
import json
import sys
import tempfile
import unittest
from unittest import mock
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from osa_sip import nextday_scan as nd  # noqa: E402

ET = 'America/New_York'
DAY = datetime.date(2026, 11, 5)


def daily_crash(n=60, crash=(-0.05, -0.08, -0.17)):
    """A steady climb then three down days, the last one closing at its low on 3x volume."""
    idx = pd.bdate_range(end=pd.Timestamp(DAY), periods=n)
    close = list(100 * np.cumprod([1.002] * (n - 3)))
    for c in crash:
        close.append(close[-1] * (1 + c))
    close = np.array(close)
    df = pd.DataFrame({'Open': close * 1.01, 'High': close * 1.02, 'Low': close * 0.99, 'Close': close,
                       'Volume': [1e6] * (n - 1) + [3e6]}, index=idx)
    df.iloc[-1, df.columns.get_loc('Open')] = close[-2] * 0.99
    df.iloc[-1, df.columns.get_loc('High')] = close[-2]
    df.iloc[-1, df.columns.get_loc('Low')] = close[-1] * 0.999
    return df


def intraday_day(close_low=True, ah=0.05):
    t = pd.date_range(f'{DAY} 09:30', f'{DAY} 19:55', freq='5min', tz=ET)
    px = np.linspace(100, 90, len(t))
    df = pd.DataFrame({'Open': px, 'High': px + 0.1, 'Low': px - 0.1, 'Close': px, 'Volume': 1000.0}, index=t)
    reg = (t.hour * 60 + t.minute < 960)
    last = (t.hour * 60 + t.minute >= 930) & reg
    df.loc[last, 'Volume'] = 5000.0
    post = ~reg
    rc = float(df.loc[reg, 'Close'].iloc[-1])
    df.loc[post, ['Open', 'High', 'Low', 'Close']] = rc * (1 + ah)
    df.loc[post, 'Low'] = rc * (1 + ah) - 0.1
    return df


class Features(unittest.TestCase):
    def test_daily_washout(self):
        f = nd.daily_features(daily_crash(), DAY)
        self.assertLess(f['chg3'], -0.15)
        self.assertLess(f['rsi2'], 10)
        self.assertLess(f['loc'], 0.05)
        self.assertAlmostEqual(f['rvol'], 3.0)
        self.assertLess(f['z'], -2)

    def test_daily_needs_the_day(self):
        self.assertIsNone(nd.daily_features(daily_crash(), DAY + datetime.timedelta(days=1)))

    def test_intraday(self):
        f = nd.intraday_features(intraday_day(), DAY)
        self.assertTrue(f['low_last30'])
        self.assertGreater(f['last30'], 0.15)
        self.assertAlmostEqual(f['ah_move'], 0.05, places=3)
        self.assertLess(f['vwap_dist'], 0)

    def test_group_sync_and_breadth(self):
        rows = [dict(sym=s, group='semis_ai', z=-3, chg=-0.1, low_last30=True) for s in ('A', 'B', 'C')]
        rows.append(dict(sym='D', group='semis_ai', z=0.5, chg=0.01, low_last30=False))
        nd.group_features(rows)
        self.assertEqual(rows[0]['group_breadth'], 0.75)
        self.assertEqual(rows[0]['group_sync'], 0.75)
        self.assertGreater(rows[3]['rs_group'], 0)


class Scoring(unittest.TestCase):
    def row(self, **kw):
        r = nd.daily_features(daily_crash(), DAY)
        r.update(nd.intraday_features(intraday_day(), DAY))
        r.update(sym='SOXL', source='leveraged', group='semis_ai', news_n=0, news_tone=0.0,
                 group_breadth=0.9, group_sync=0.7, rs_group=0.0, dollar_vol=1e9)
        r.update(kw)
        return r

    def test_r6_and_levels(self):
        r = nd.score_row(self.row())
        self.assertEqual(r['rule'], 'R6')
        self.assertEqual(r['kind'], 'setup')
        for k in ('washout_3d', 'group_crash', 'late_low_on_volume', 'ah_up_5'):
            self.assertIn(k, r['signals'])
        lv = nd.levels(r)
        self.assertLessEqual(lv['entry_flush'], lv['entry_close'])
        self.assertLess(lv['stop'], lv['entry_flush'])
        self.assertGreater(lv['target_1'], lv['entry_close'])

    def test_ah_drop_costs_points(self):
        up = nd.score_row(self.row())['score']
        down = nd.score_row(self.row(ah_move=-0.04))['score']
        self.assertLess(down, up)

    def test_no_crowd_is_r5(self):
        self.assertEqual(nd.score_row(self.row(group_breadth=0.1, low_last30=False))['rule'], 'R5')

    def test_r8_late_capitulation_without_washout(self):
        r = nd.score_row(self.row(chg3=-0.05, group_breadth=0.1))
        self.assertEqual(r['rule'], 'R8')
        self.assertEqual(r['kind'], 'setup')

    def test_bad_news_is_never_a_setup(self):
        r = nd.score_row(self.row(news_n=3, news_tone=-1.0))
        self.assertEqual(r['rule'], 'R6')
        self.assertEqual(r['kind'], 'watch')

    def test_plain_oversold_is_watch_only(self):
        r = nd.score_row(self.row(chg3=-0.05, z=-1.0, group_breadth=0.1))
        self.assertEqual(r['rule'], '')
        self.assertEqual(r['kind'], 'watch')

    def test_rank_drops_inverse_and_small(self):
        rows = [nd.score_row(self.row(sym=s)) for s in ('SOXL', 'SOXS')]
        rows.append(nd.score_row(self.row(sym='TINY', dollar_vol=1e5)))
        self.assertEqual([r['sym'] for r in nd.rank(rows)], ['SOXL'])


class Options(unittest.TestCase):
    def test_occ_and_expiry(self):
        self.assertEqual(nd.occ('SOXL', datetime.date(2026, 11, 6), 'C', 50), 'SOXL261106C00050000')
        self.assertEqual(nd.next_expiry(DAY), datetime.date(2026, 11, 6))
        self.assertEqual(nd.next_expiry(datetime.date(2026, 11, 6)), datetime.date(2026, 11, 13))

    def test_fresh_strike_from_bars(self):
        closes = {d.date(): 40.0 for d in pd.bdate_range(end=pd.Timestamp(DAY), periods=11)}

        def opener(req, timeout=30):
            names = req.full_url.split('symbols=')[1].split('&')[0].replace('%2C', ',').split(',')
            bars = {}
            for n in names:
                if n.endswith('C00045000'):
                    bars[n] = [{'t': f'{d}T05:00:00Z', 'v': 10, 'vw': 1.0, 'c': 1.0} for d in closes if d < DAY]
                    if n.startswith('SOXL261106'):
                        bars[n].append({'t': f'{DAY}T05:00:00Z', 'v': 25000, 'vw': 0.8, 'c': 0.8})
                if n.endswith('P00035000'):
                    bars[n] = [{'t': f'{d}T05:00:00Z', 'v': 100, 'vw': 0.5, 'c': 0.5} for d in closes]
            return io.BytesIO(json.dumps({'bars': bars}).encode())

        with mock.patch.object(nd.time, 'sleep', lambda s: None):    # restored after (it is the global time module)
            f = nd.option_features('SOXL', DAY, closes, ('k', 's'), opener)
        self.assertEqual(f['opt_fresh_strike'], 45.0)
        self.assertGreater(f['opt_fresh'], 20)
        self.assertGreater(f['opt_cprem'], 2 * f['opt_pprem'])
        self.assertGreater(f['opt_cv_rel'], 2)


class Review(unittest.TestCase):
    def test_review_scores_next_day(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            nd.learn_dir(root).mkdir(parents=True)
            rec = dict(kind='nextday_pick', day=DAY.isoformat(), phase='after', stamp='x', ticker='SOXL', rank=1,
                       score=60, rule='R6', pick_kind='setup', signals=['washout_3d'], close=40.87,
                       levels=dict(entry_close=40.87, entry_flush=38.0, entry_reclaim=44.8, stop=36, target_1=45,
                                   target_2=50))
            (nd.learn_dir(root) / 'learning.jsonl').write_text(json.dumps(rec) + '\n')
            nxt = pd.DataFrame({'Open': [48.785], 'High': [49.41], 'Low': [43.64], 'Close': [45.72], 'Volume': [1]},
                               index=pd.DatetimeIndex([pd.Timestamp('2026-11-06')]))
            nd.fetch_bars = lambda syms, period, interval, prepost: {'SOXL': nxt}
            s = nd.review(root, datetime.date(2026, 11, 6))
            self.assertEqual(s['reviewed'], 1)
            self.assertEqual(s['by_rule']['R6']['up'], 1.0)
            out = [json.loads(x) for x in (nd.learn_dir(root) / 'learning.jsonl').read_text().splitlines()]
            self.assertFalse(out[-1]['flush_filled'])
            self.assertAlmostEqual(out[-1]['maxrun'], 49.41 / 40.87 - 1)
            self.assertEqual(nd.review(root, datetime.date(2026, 11, 6))['reviewed'], 1)    # not scored twice


if __name__ == '__main__':
    unittest.main()
