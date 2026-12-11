# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Offline tests of the owner's regression overrides (osa_sip/regression/human.py):
python3 -m unittest tests.test_regression_human (from python/osa_sip)
"""

import json
import shutil
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

from osa_sip.regression import apply, store  # noqa: E402
from test_regression import Data, trader_doc  # noqa: E402


def sip_doc(**fit):
    f = {'score_offset': -6.0, 'dip_factor': 0.5, 'target_factor': 0.9, 'stop_factor': 1.1, 'features': {}}
    f.update(fit)
    return {'generated': store.stamp_now(), 'phases': {'regular': f, 'pre': dict(f)}}


class RegressionHumanTests(unittest.TestCase):
    def setUp(self):
        self.data = Data()

    def tearDown(self):
        self.data.close()

    def human(self, model, **d):
        folder = store.model_dir(model, self.data.root)
        folder.mkdir(parents=True, exist_ok=True)
        (folder / 'human.json').write_text(json.dumps(d))

    def test_no_file_changes_nothing(self):
        store.write('sip', sip_doc(), self.data.root)
        doc = apply.sip_corrections(self.data.root)
        self.assertEqual(doc['phases']['regular']['score_offset'], -6.0)
        self.assertNotIn('human', doc)

    def test_sip_off_and_phase_off(self):
        store.write('sip', sip_doc(), self.data.root)
        self.human('sip', apply=False, reason='bad day')
        self.assertEqual(apply.sip_corrections(self.data.root), {})
        self.human('sip', phases_off=['pre'])
        doc = apply.sip_corrections(self.data.root)
        self.assertNotIn('pre', doc['phases'])
        self.assertIn('regular', doc['phases'])
        self.assertIn('human: off in pre', doc['human'])

    def test_sip_strength(self):
        store.write('sip', sip_doc(), self.data.root)
        self.human('sip', strength=0.5)
        fit = apply.sip_corrections(self.data.root)['phases']['regular']
        self.assertAlmostEqual(fit['score_offset'], -3.0)
        self.assertAlmostEqual(fit['dip_factor'], 0.75)
        self.assertAlmostEqual(fit['stop_factor'], 1.05)
        self.human('sip', strength=7)                   # never stronger than the fit
        fit = apply.sip_corrections(self.data.root)['phases']['regular']
        self.assertAlmostEqual(fit['score_offset'], -6.0)

    def test_freeze_uses_the_frozen_fit(self):
        store.write('sip', sip_doc(score_offset=-2.0), self.data.root)
        folder = store.model_dir('sip', self.data.root)
        shutil.copyfile(folder / 'corrections.json', folder / 'frozen.json')
        store.write('sip', sip_doc(score_offset=-9.0), self.data.root)     # a newer fit
        self.human('sip', freeze=True)
        self.assertEqual(apply.sip_corrections(self.data.root)['phases']['regular']['score_offset'], -2.0)
        (folder / 'frozen.json').unlink()                                   # frozen but no copy: nothing applied
        self.assertEqual(apply.sip_corrections(self.data.root), {})

    def test_trader_off_phase_and_strength(self):
        store.write('sip_trader', trader_doc('paper', entry_offset_pct=0.4, size_factor=0.6, floor_raise=6),
                    self.data.root)
        self.human('sip_trader', strength=0.5, reason='watching')
        c = apply.trader_corrections(self.data.root, 'paper')
        p = c.phase('regular')
        self.assertAlmostEqual(p.entry_offset_pct, 0.2)
        self.assertAlmostEqual(p.size_factor, 0.8)
        self.assertAlmostEqual(p.floor_raise, 3.0)
        self.assertIn('human: strength 0.50 (watching)', c.source)
        self.human('sip_trader', phases_off=['regular'])
        self.assertFalse(apply.trader_corrections(self.data.root, 'paper').active)
        self.human('sip_trader', apply=False)
        c = apply.trader_corrections(self.data.root, 'paper')
        self.assertFalse(c.active)
        self.assertIn('human: off', c.source)

    def test_bad_file_changes_nothing(self):
        store.write('sip', sip_doc(), self.data.root)
        folder = store.model_dir('sip', self.data.root)
        (folder / 'human.json').write_text('{oops')
        self.assertEqual(apply.sip_corrections(self.data.root)['phases']['regular']['score_offset'], -6.0)


if __name__ == '__main__':
    unittest.main()
