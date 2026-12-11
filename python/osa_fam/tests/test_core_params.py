# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""OSA FAM long holds with a core's params.json (osa_prod hold_params.h, fam_param_defaults): the levels and the sell
warnings follow the file's rule numbers; the built-in values are the old constants. Offline."""

import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..'))
sys.path.insert(0, os.path.join(HERE, '..', '..', 'osa_hold', 'tests'))

from osa_fam.longhold import FAM_PARAM_DEFAULTS, FamModel  # noqa: E402
from osa_hold.params import Params  # noqa: E402
import hold_fakes as F  # noqa: E402

ROW = {'Price': 100.0, 'Rating': 'BUY', 'SMA_200': 95.0, 'Low_1y': 0.0, 'Low_2y': 0.0, 'High_52W': 110.0,
       'Target_Mean': 130.0, 'Trend_CAGR': 0.15, 'Fund_Score': 70, 'Product': 'AAPL'}
LAST = {'time': F.NOW.isoformat(), 'close': 100.0, 'below_w50': False, 'week_time': None, 'week_close': None,
        'to200': 1.5, 'weekly_rsi': 80.0, 'cross': False, 'toxic': False, 'fund': 45}


class FamParamsTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def model(self, doc=None):
        m = FamModel()
        if doc is not None:
            p = self.dir / 'params.json'
            p.write_text(json.dumps({'params': doc}))
            prm = Params.load(FAM_PARAM_DEFAULTS, p)
            self.assertEqual(prm.error, '')
            m.use_params(prm)
        return m

    def test_built_in_levels(self):
        lv = self.model().levels(dict(ROW), F.NOW)
        self.assertAlmostEqual(lv['entry_low'], 93.0)
        self.assertAlmostEqual(lv['adds'][0][1], 88.0)
        self.assertAlmostEqual(lv['targets'][0][1], 130.0)
        self.assertEqual([t[2] for t in lv['targets']], [0.25, 1 / 3, 0.5])
        self.assertAlmostEqual(lv['stop'], min(88.0 * 0.88, 76.0) * 0.85)

    def test_levels_from_the_file(self):
        lv = self.model({'buy_zone_low': 0.9, 'add1_entry': 0.85, 'sell1_max': 1.25, 'sell3_part': 0.4,
                         'review_days': 21}).levels(dict(ROW), F.NOW)
        self.assertAlmostEqual(lv['entry_low'], 90.0)
        self.assertAlmostEqual(lv['adds'][0][1], 85.0)
        self.assertAlmostEqual(lv['targets'][0][1], 125.0)
        self.assertEqual(lv['targets'][2][2], 0.4)
        self.assertLess(lv['reviews'][0], self.model().levels(dict(ROW), F.NOW)['reviews'][0])

    def test_warnings_from_the_file(self):
        row = dict(ROW, _last=dict(LAST))
        plan = {'targets': [{'hit': False}], 'meta': {'fund': 70}}
        codes = {w['code']: w['level'] for w in self.model().warnings(row, plan, {}, F.NOW)}
        self.assertEqual(codes, {'stretched': 'TRIM', 'fundamentals': 'TRIM'})
        codes = {w['code']: w['level'] for w in self.model({'warn_stretched_trim': 1.6, 'warn_weekly_rsi': 75,
                                                             'warn_fund_floor': 50}).warnings(row, plan, {}, F.NOW)}
        self.assertEqual(codes, {'weekly_rsi': 'TRIM', 'fundamentals': 'SELL'})


if __name__ == '__main__':
    unittest.main()
