# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The stale-list alarm (osa_sip/list_alarm.py): python3 -m unittest tests.test_list_alarm
"""
import datetime
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from osa_sip import list_alarm  # noqa: E402


class ListAlarmTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data = Path(self.tmp.name)
        (self.data / 'screeners' / 'sip' / 'reports').mkdir(parents=True)
        (self.data / 'screeners' / 'sip' / 'gainers').mkdir(parents=True)
        (self.data / 'logs').mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def touch(self, rel, at: datetime.datetime, text=''):
        p = self.data / rel
        p.write_text(text)
        t = time.mktime(at.timetuple())
        os.utime(p, (t, t))

    def test_stale_regular_list_and_crash(self):
        now = datetime.datetime(2026, 11, 2, 10, 30)          # a Monday, the regular session
        self.touch('screeners/sip/reports/sip_daytrade_top10_regular.csv', datetime.datetime(2026, 10, 30, 15, 56))
        self.touch('screeners/sip/gainers/alpaca_gainers.json', now - datetime.timedelta(minutes=3))
        self.touch('logs/run_osa_sip_model_mgr_20261102_102953.log', now - datetime.timedelta(minutes=1),
                   'Traceback (most recent call last):\nTypeError: expected string')
        w = list_alarm.check(self.data, now)
        self.assertEqual(len(w), 2, w)
        self.assertIn('the regular SIP list is', w[0])
        self.assertIn('crashed', w[1])

    def test_fresh_weekend_and_grace(self):
        now = datetime.datetime(2026, 11, 2, 10, 30)
        self.touch('screeners/sip/reports/sip_daytrade_top10_regular.csv', now - datetime.timedelta(minutes=4))
        self.touch('screeners/sip/gainers/alpaca_gainers.json', now - datetime.timedelta(minutes=4))
        self.assertEqual(list_alarm.check(self.data, now), [])
        self.assertEqual(list_alarm.check(self.data, datetime.datetime(2026, 11, 1, 10, 30)), [])     # Sunday
        self.assertEqual(list_alarm.check(self.data, datetime.datetime(2026, 11, 2, 9, 35)), [])      # grace
        self.assertEqual(list_alarm.check(self.data, datetime.datetime(2026, 11, 2, 21, 0)), [])      # no session


if __name__ == '__main__':
    unittest.main()
