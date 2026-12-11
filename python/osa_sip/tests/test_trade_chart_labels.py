# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""trade_chart.time_labels: readable time axis labels (design rule 11/04), the same rule as sip_run_trade_chart.h."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from osa_sip.trade_chart import time_labels  # noqa: E402


class TimeLabels(unittest.TestCase):
    def test_never_closer_than_a_label_and_sessions_kept(self):
        for x0, xend, width in ((240, 950, 1220), (240, 1200, 1220), (240, 950, 330), (570, 960, 330), (300, 700, 900)):
            ppm, lab = width / (xend - x0), 36
            got = time_labels(x0, xend, ppm, lab)
            for b in (240, 570, 960, 1200):
                if x0 <= b <= xend:
                    self.assertIn(b, got)
            gaps = [(b - a) * ppm for a, b in zip(got, got[1:])]
            self.assertTrue(all(g >= lab - 1e-9 for g in gaps), (x0, xend, width, got))

    def test_wide_chart_uses_small_steps(self):
        self.assertEqual(time_labels(570, 690, 10, 36)[:3], [570, 585, 600])


if __name__ == '__main__':
    unittest.main()
