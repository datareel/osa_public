# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
hot.run_probability scores an overnight / queued entry with the learning job's closed-market priors
(learn/priors.score_entry): None before a learning run has written priors.json, then a probability that ranks a
historically running catalyst above a quiet one. Offline: python3 -m unittest tests.test_run_probability
"""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from osa_news import hot  # noqa: E402
from osa_news.learn import priors  # noqa: E402


class RunProbabilityTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data = self.tmp.name
        os.environ.pop('OSA_LEARN_OUT', None)

    def tearDown(self):
        self.tmp.cleanup()

    def write_priors(self):
        rows = ([{'rule': 'fda approval', 'price_bucket': '1-5', 'pub_slot': 'evening', 'ran': 1}] * 8 +
                [{'rule': 'fda approval', 'price_bucket': '1-5', 'pub_slot': 'evening', 'ran': 0}] * 2 +
                [{'rule': 'conference', 'price_bucket': '1-5', 'pub_slot': 'evening', 'ran': 0}] * 30)
        base = sum(r['ran'] for r in rows) / len(rows)
        doc = {'base': {'ran': base}, 'ran': priors.table(rows, 'ran', base)}
        d = Path(self.data) / 'learn' / 'priors'
        d.mkdir(parents=True)
        (d / 'priors.json').write_text(json.dumps(doc))

    def test_none_before_the_first_learning_run(self):
        self.assertIsNone(hot.run_probability({'symbol': 'ACME', 'rule': 'fda approval'}, self.data))

    def test_scored_from_the_priors(self):
        self.write_priors()
        strong = hot.run_probability({'symbol': 'ACME', 'rule': 'fda approval', 'price': 3.2,
                                      'published': '2026-11-03T01:30:00Z'}, self.data)
        weak = hot.run_probability({'symbol': 'ZETA', 'rule': 'conference', 'price': 3.2,
                                    'published': '2026-11-03T01:30:00Z'}, self.data)
        self.assertIsInstance(strong, float)
        self.assertTrue(0 < weak < strong < 1, (weak, strong))

    def test_an_entry_with_nothing_to_score(self):
        self.write_priors()
        self.assertIsNone(hot.run_probability({'symbol': 'ACME'}, self.data))


if __name__ == '__main__':
    unittest.main()
