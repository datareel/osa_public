# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""NYSE trading days, closes and weekly bars of the plan engine."""

import datetime as dt
import os
import sys
import unittest

import pandas as pd

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))

from osa_hold.data import weekly_bars  # noqa: E402
from osa_hold.market_days import holidays, is_trading_day, next_close, trading_days_between  # noqa: E402

ET = 'America/New_York'


class MarketDayTests(unittest.TestCase):
    def test_holidays_2026(self):
        self.assertEqual(sorted(holidays(2026)), [
            dt.date(2026, 1, 1), dt.date(2026, 1, 19), dt.date(2026, 2, 16), dt.date(2026, 4, 3),
            dt.date(2026, 5, 25), dt.date(2026, 6, 19), dt.date(2026, 7, 3), dt.date(2026, 9, 7),
            dt.date(2026, 11, 26), dt.date(2026, 12, 25)])
        self.assertFalse(is_trading_day(dt.date(2026, 11, 26)))
        self.assertFalse(is_trading_day(dt.date(2026, 10, 24)))      # a Saturday

    def test_next_close(self):
        friday = pd.Timestamp('2026-10-23 12:00', tz=ET)
        self.assertEqual(next_close(friday), pd.Timestamp('2026-10-23 16:00', tz=ET))
        self.assertEqual(next_close(friday + pd.Timedelta(hours=5)), pd.Timestamp('2026-10-26 16:00', tz=ET))
        self.assertEqual(next_close(pd.Timestamp('2026-11-25 17:00', tz=ET), 1),
                         pd.Timestamp('2026-11-30 16:00', tz=ET))   # over Thanksgiving
        self.assertEqual(trading_days_between(friday, pd.Timestamp('2026-10-30 10:00', tz=ET)), 5)

    def test_weekly_bars_drop_the_forming_week(self):
        days = pd.bdate_range('2026-10-05', '2026-10-21')
        daily = pd.DataFrame({'Open': 1.0, 'High': 2.0, 'Low': 0.5, 'Close': range(len(days)), 'Volume': 1.0},
                             index=days)
        weeks = weekly_bars(daily, pd.Timestamp('2026-10-21 17:00', tz=ET))
        self.assertEqual(list(weeks.index.date), [dt.date(2026, 10, 9), dt.date(2026, 10, 16)])
        self.assertEqual(float(weeks['Close'].iloc[-1]), 9.0)


if __name__ == '__main__':
    unittest.main()
