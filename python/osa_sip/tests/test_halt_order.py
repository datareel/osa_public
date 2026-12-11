# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
11/04 close review section 6.4: halt items with the same time (ARRY: 'halted (T1 news pending)', 'halted (T2 news
released)' and 'halted (T3 ...), resumed 07:30' all at 11:55Z) sort with the resumed one first, so the halt guard
never reads a resumed halt as open (ARRY was refused 5 times as "halted (T1 news pending)").
python3 -m unittest tests.test_halt_order (from python/osa_sip)
"""
from __future__ import annotations

import itertools
import sys
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

from osa_sip.broker.news_gate import NewsGate  # noqa: E402
from osa_sip.broker.trader import Trader, halt_order  # noqa: E402
from test_broker import Harness, at, plan_row  # noqa: E402

T1 = {'kind': 'halt', 'time': '2026-10-21T11:55:00Z', 'title': 'ARRY trading halted (T1 news pending)'}
T2 = {'kind': 'halt', 'time': '2026-10-21T11:55:00Z', 'title': 'ARRY trading halted (T2 news released)'}
T3 = {'kind': 'halt', 'time': '2026-10-21T11:55:00Z',
      'title': 'ARRY trading halted (T3 news and resumption times), resumed 10/21/2026 07:30:00 ET'}


class HaltOrderTests(unittest.TestCase):
    def test_resumed_wins_a_tie_in_every_input_order(self):
        for items in itertools.permutations([T1, T2, T3]):
            self.assertIs(halt_order(list(items))[0], T3)

    def test_newer_time_still_first(self):
        later = {'kind': 'halt', 'time': '2026-10-21T14:00:00Z', 'title': 'ARRY trading halted (LUDP)'}
        self.assertEqual(halt_order([T3, T1, later, T2])[0], later)
        self.assertEqual(halt_order([T3, T1, later, T2])[1], T3)

    def test_a_timed_resumption_beats_one_without_a_time(self):
        """OMH 11/04 had 'resumed 11/04/2026 ET' and 'resumed ... 09:47:14 ET' at the same time."""
        bare = {'kind': 'halt', 'time': '2026-10-21T13:42:14Z', 'title': 'OMH trading halted (LUDP), resumed 10/21/2026 ET'}
        timed = {'kind': 'halt', 'time': '2026-10-21T13:42:14Z',
                 'title': 'OMH trading halted (LUDP), resumed 10/21/2026 09:47:14 ET'}
        self.assertIs(halt_order([bare, timed])[0], timed)
        self.assertIs(halt_order([timed, bare])[0], timed)

    def test_arry_not_halted_through_the_trader(self):
        h = Harness(rows=[plan_row(Ticker='ARRY')])
        self.addCleanup(h.close)
        h.settings.halt_guard = True
        t = h.trader(at(9, 35))
        with mock.patch.object(NewsGate, 'fresh', lambda gate, tk: [dict(T1), dict(T2), dict(T3)]):
            self.assertIn('resumed', t._halt_items('ARRY')[0]['title'])
            self.assertFalse(t._halt_open('ARRY'))
            self.assertEqual(t._halt_guard_reason('ARRY'), '')
        with mock.patch.object(NewsGate, 'fresh', lambda gate, tk: [dict(T1), dict(T2)]):
            self.assertTrue(t._halt_open('ARRY'))                    # no resumption yet: halted
            self.assertTrue(t._halt_guard_reason('ARRY').startswith('step3 halt: halted'))


if __name__ == '__main__':
    unittest.main()
