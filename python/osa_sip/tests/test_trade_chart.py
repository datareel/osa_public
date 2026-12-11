# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The Python twin of the C++ trading charts (osa_sip/trade_chart.py): both PNGs, closed bars only, the labels."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np
import pandas as pd

from osa_sip import trade_chart


def bars(now):
    rng = np.random.default_rng(1)
    idx = []
    for d in pd.date_range('2026-10-29', '2026-11-04', freq='B'):
        idx += list(pd.date_range(d + pd.Timedelta(hours=4), d + pd.Timedelta(hours=19, minutes=55), freq='5min'))
    idx = pd.DatetimeIndex(idx).tz_localize('America/New_York')
    c = 10 + np.cumsum(rng.normal(0, 0.03, len(idx)))
    df = pd.DataFrame({'Open': c, 'Close': c, 'High': c + 0.03, 'Low': c - 0.03,
                       'Volume': rng.integers(1000, 9000, len(c)).astype(float)}, index=idx)
    return df[df.index <= now]


class TradeChart(unittest.TestCase):
    def test_both_charts(self):
        now = pd.Timestamp('2026-11-04 10:12', tz='America/New_York')
        b = bars(now)
        last = b['Close'].iloc[-1]
        row = {'Ticker': 'TEST', 'Buy_Start': last * 0.99, 'Add_Price': last * 0.98, 'Stop_Exit': last * 0.965,
               'Sell_Target_1': last * 1.01, 'Sell_Target_4': last * 1.05, 'Entry_Window_Min': [575, 620],
               'Entry_State': 'Entry still ok', 'Intraday_Trend': 'Bullish'}
        texts = []
        real = trade_chart.Figure.text
        with tempfile.TemporaryDirectory() as d, \
                mock.patch.object(trade_chart.Figure, 'text', lambda f, x, y, s, *a, **k: texts.append(s) or real(f, x, y, s, *a, **k)):
            self.assertTrue(trade_chart.trade_chart(row, b, now, None, Path(d) / 'a.png', Path(d) / 'a_full.png'))
            self.assertTrue(os.path.getsize(Path(d) / 'a.png') > 10000)
            self.assertTrue(os.path.getsize(Path(d) / 'a_full.png') > 10000)
        foot = [t for t in texts if t.startswith('5 min bars to')]
        self.assertTrue(foot and foot[0].startswith('5 min bars to 10:10 ET'), foot)   # the 10:10 bar is still forming
        self.assertIn('next update ~10:16', foot[0])

    def test_next_update(self):
        self.assertEqual(trade_chart.next_update(602), 606)
        with mock.patch.dict(os.environ, {'OSA_SIP_QUICK_CHARTS': 'off'}):
            self.assertEqual(trade_chart.next_update(662), 678)    # 15 min cadence at 11:02 -> 11:15 + 3


if __name__ == '__main__':
    unittest.main()
