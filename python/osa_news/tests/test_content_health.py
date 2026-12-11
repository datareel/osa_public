# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The news manager's content health check (PROD news_manager.cpp content_problem, 218beba): NEWS CONTENT PROBLEM
in the log and one alert (its own quiet file alert_content.json) when, in the fast window, no item was stored for
15 min, or the APIs healthy the hour before fail more than half their polls over the last 15 min."""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # fakes.py, also when run as tests.<name> from python/osa_news
from fakes import HERE

sys.path.insert(0, os.path.join(HERE, '..', '..', 'osa_sip'))

from osa_news import manager as M  # noqa: E402
from osa_sip import manager as sipm  # noqa: E402

import test_manager as T  # noqa: E402

FRI = T.FRI                 # Friday 10:00 ET, fast window
SAT = T.SAT


class ContentHealthTest(unittest.TestCase):
    def setUp(self):
        self.sent = []
        self.old = sipm.ALERT_SENDER
        sipm.ALERT_SENDER = lambda subject, body, short: self.sent.append(short)

    def tearDown(self):
        sipm.ALERT_SENDER = self.old

    def manager(self, started):
        case = T.ManagerTest('test_fast_and_slow_windows')
        m = case.make([T.FakeApi('a', 'market_wide')], now=started)
        m.started = m.last_store_write = started
        m.runs = []
        self.files = m.files
        return m

    def test_no_item_stored_for_15_min(self):
        m = self.manager(FRI)
        self.assertEqual(m.content_problem(FRI + 899), '')
        self.assertIn('no news item stored for 15 min', m.content_problem(FRI + 900))
        m.last_store_write = FRI + 800
        self.assertEqual(m.content_problem(FRI + 900), '')
        self.assertEqual(m.content_problem(SAT + 3600), '')             # outside the fast window: never

    def test_window_opening_counts_from_fast_from(self):
        start = FRI - 6 * 3600 - 1800                                    # 03:30 ET, before the 04:00 open
        m = self.manager(start)
        opens = FRI - 6 * 3600                                           # 04:00 ET
        self.assertEqual(m.content_problem(opens + 600), '')
        self.assertIn('no news item stored', m.content_problem(opens + 900))

    def test_healthy_apis_failing(self):
        m = self.manager(FRI - 7200)
        now = FRI
        m.last_store_write = now                                        # items are arriving (not the quiet case)
        for i in range(10):                                              # the hour before: healthy
            m.runs.append((now - 3000 + i * 60, 'alpaca', True))
            m.runs.append((now - 3000 + i * 60, 'never_good', False))
        for i in range(6):                                               # the last 15 min: alpaca fails 5 of 6
            m.runs.append((now - 800 + i * 60, 'alpaca', i == 0))
            m.runs.append((now - 800 + i * 60, 'never_good', False))   # not healthy before: not counted
        why = m.content_problem(now)
        self.assertEqual(why, '5 of 6 polls failed in 15 min on APIs healthy the hour before (alpaca)')

    def test_too_few_runs_or_no_baseline(self):
        m = self.manager(FRI - 7200)
        m.last_store_write = FRI
        for i in range(5):
            m.runs.append((FRI - 3000 + i * 60, 'alpaca', True))
            m.runs.append((FRI - 800 + i * 60, 'alpaca', False))
        self.assertEqual(m.content_problem(FRI), '')                    # 5 runs < 6
        m2 = self.manager(FRI - 600)                                     # started 10 min ago: no baseline
        m2.last_store_write = FRI
        m2.runs = [(FRI - 500 + i * 10, 'alpaca', False) for i in range(10)]
        self.assertEqual(m2.content_problem(FRI), '')

    def test_check_logs_and_alerts_once(self):
        m = self.manager(FRI)
        with self.assertLogs('osa_news', level='ERROR') as logs:
            m.check_content(FRI + 900)
            m.check_content(FRI + 960)                                   # 16 min: the same problem, not logged again
            m.check_content(FRI + 1020)
        self.assertEqual(sum('NEWS CONTENT PROBLEM' in r for r in logs.output), 1)
        self.assertEqual(len(self.sent), 1)
        self.assertTrue(os.path.exists(os.path.join(self.files.root, 'alert_content.json')))
        self.assertFalse(os.path.exists(os.path.join(self.files.root, 'alert.json')))  # crash / hang quiet time apart
        self.assertEqual(m.content_state['problem'][:19], 'no news item stored')
        m.last_store_write = FRI + 1050
        m.check_content(FRI + 1080)
        self.assertIsNone(m.content_state['problem'])
        self.assertEqual(m.content_logged, '')


if __name__ == '__main__':
    unittest.main()
