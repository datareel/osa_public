# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The news runner detector (runners.py): its score on 1 minute bars and one pass writing runners.json."""

import datetime
import json
import os
import sys
import unittest

import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # fakes.py, also when run as tests.<name> from python/osa_news
from fakes import temp_data

from osa_news import runners as R
from osa_news.hot import hot_dir

ET = 'America/New_York'
NOW = datetime.datetime(2026, 10, 30, 14, 0, tzinfo=datetime.timezone.utc)      # 10:00 ET


def bars(prev_close=10.0, today=None, minutes=60, start_price=11.0, step=0.0, accel=0.0, vol=1000, last_vol=None):
    """Yesterday's regular session (closing at prev_close) and today's minute bars from 9:00 ET."""
    y = pd.date_range('2026-10-29 15:50', periods=10, freq='1min', tz=ET)
    rows = [{'Open': prev_close, 'High': prev_close, 'Low': prev_close, 'Close': prev_close, 'Volume': 100}] * 10
    t = pd.date_range('2026-10-30 09:00', periods=minutes, freq='1min', tz=ET)
    out, p = [], start_price
    for i in range(minutes):
        p += step + (accel if i >= minutes - 15 else 0)
        v = last_vol if (last_vol and i >= minutes - 15) else vol
        out.append({'Open': p, 'High': p, 'Low': p, 'Close': p, 'Volume': v})
    return pd.DataFrame(rows + out, index=y.append(t))


class ScoreTest(unittest.TestCase):
    S = dict(R.DEFAULTS)

    def test_runner(self):
        b = bars(step=0.01, accel=0.05, vol=1000, last_vol=5000)
        r = R.score(b, NOW.astimezone(R._et()), {'float_shares': 8e6}, {'rating': 'up_lot', 'rating_after': 'explode'},
                    True, self.S)
        self.assertTrue(r['runner'])
        self.assertGreater(r['Gain_Pct'], 10)
        self.assertEqual(r['Runner_Score'], 6)          # explode 2, volume, accelerating, low float, up-halt
        for part in ('explode news', 'volume surge', 'accelerating', 'low float', 'up-halt'):
            self.assertIn(part, r['Runner_Reasons'])

    def test_not_a_runner(self):
        flat = R.score(bars(start_price=10.2), NOW.astimezone(R._et()), {}, None, False, self.S)
        self.assertFalse(flat['runner'])                # +2%, no points
        big = R.score(bars(start_price=13.0), NOW.astimezone(R._et()), {}, None, False, self.S)
        self.assertFalse(big['runner'])                 # +30% but no score
        self.assertIsNone(R.score(None, NOW, {}, None, False, self.S))


class DetectTest(unittest.TestCase):
    def test_pass_writes_runners_json(self):
        d = temp_data()
        os.makedirs(hot_dir(d))
        hot = [{'symbol': 'HOT', 'rating': 'up_lot', 'rating_after': 'explode', 'title': 'Hot news',
                'published': '2026-10-30T13:30:00Z'}]
        with open(os.path.join(hot_dir(d), 'hot_list.json'), 'w') as h:
            json.dump({'items': hot}, h)
        asked = []

        def fake_bars(symbols):
            asked.append(list(symbols))
            return {'HOT': bars(step=0.01, accel=0.05, last_vol=5000)}

        class Facts:
            def get(self, s):
                return {'float_shares': 5e6} if s == 'HOT' else {}
        doc = R.detect(d, bars_fn=fake_bars, facts=Facts(), now=NOW)
        self.assertEqual(asked, [['HOT']])               # one request for every candidate
        self.assertEqual([r['Ticker'] for r in doc['runners']], ['HOT'])
        self.assertEqual(doc['runners'][0]['News_Hot_Rating'], 'explode')
        with open(os.path.join(hot_dir(d), 'runners.json')) as h:
            self.assertEqual(json.load(h)['runners'][0]['Ticker'], 'HOT')

    def test_bars_failure(self):
        d = temp_data()

        def broken(symbols):
            raise RuntimeError('down')
        doc = R.detect(d, bars_fn=broken, now=NOW)
        self.assertEqual(doc['runners'], [])


if __name__ == '__main__':
    unittest.main()
