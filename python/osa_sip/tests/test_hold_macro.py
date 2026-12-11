# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The macro events on the hold trader (broker/hold.py, osa_macro/hold.py; docs/automation/osa_macro.md TAM / FAM hold
side): off by default, shadow logs the advice, on waits for a release, shrinks an entry, tightens or reduces a held
plan before an event. python3 -m unittest tests.test_hold_macro (from python/osa_sip)"""

import datetime
import json
import os
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

from osa_sip.broker import hold  # noqa: E402
import test_hold_trader as T  # noqa: E402

MON = T.MON


def events(root):
    """Monday 11/02 14:00 FOMC (upcoming), a hot CPI on 10/30."""
    doc = {'schema_version': 1, 'events': [
        {'id': '2026-10-30/CPI', 'date': '2026-10-30', 'event': 'CPI', 'kind': 'cpi', 'time_et': '08:30', 'group': 'CPI',
         'enabled': True, 'status': 'released', 'surprise': 1, 'label': 'hot inflation', 'surprise_basis': 'reaction'},
        {'id': '2026-11-03/FOMC', 'date': '2026-11-03', 'event': 'FOMC', 'kind': 'fomc', 'time_et': '14:00',
         'group': 'FOMC', 'enabled': True, 'status': 'upcoming', 'surprise': None}]}
    path = Path(root) / 'proc' / 'macro' / 'events.json'
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc))


class MacroTraderTests(T.Case):
    def setUp(self):
        super().setUp()
        events(self.root)
        self.saved = os.environ.get('OSA_CORE_MAIN_DATA')
        os.environ['OSA_CORE_MAIN_DATA'] = str(self.root)

    def tearDown(self):
        if self.saved is None:
            os.environ.pop('OSA_CORE_MAIN_DATA', None)
        else:
            os.environ['OSA_CORE_MAIN_DATA'] = self.saved
        super().tearDown()

    def run_mon(self, macro):
        self.settings.macro = macro
        self.plans = [T.plan(entry_by=T.at(T.TUE, '16:00'))]
        self.add_bars('ABC', T.flat(MON, 49.5))
        t = self.trader()
        self.run_at(T.at(MON, '09:35', 20), t)
        return t, [r for r in self.records(MON) if r['event'] == 'macro_advice']

    def test_off_by_default(self):
        t, adv = self.run_mon({})
        self.assertEqual(adv, [])
        self.assertEqual(next(iter(t.book['positions'].values()))['orders'] and 1, 1)

    def test_shadow_logs_and_buys_as_usual(self):
        t, adv = self.run_mon({'enabled': True})
        self.assertEqual((adv[0]['stage'], adv[0]['action'], adv[0]['mode']), ('entry', 'wait_release', 'shadow'))
        pos = next(iter(t.book['positions'].values()))
        self.assertEqual(len(pos['orders']), 1)                   # bought as usual

    def test_on_waits_for_the_release(self):
        t, adv = self.run_mon({'enabled': True, 'mode': 'on'})
        pos = next(iter(t.book['positions'].values()))
        self.assertEqual(pos['orders'], {})
        self.assertEqual(adv[0]['macro_event'], '2026-11-03/FOMC')

    def test_on_smaller_entry(self):
        t, adv = self.run_mon({'enabled': True, 'mode': 'on', 'entry_timing': 'off', 'reading_size_factor': 0.5, 'reading_days': 4})
        pos = next(iter(t.book['positions'].values()))
        self.assertEqual(next(iter(pos['orders'].values()))['qty'], 12)    # half of 25 after the hot CPI

    def test_on_reduce_before_the_event(self):
        self.settings.macro = {'enabled': True, 'mode': 'on', 'entry_timing': 'off', 'hold_through': 'reduce'}
        self.plans = [T.plan()]
        self.add_bars('ABC', T.flat(MON, 49.5))
        t = self.trader()
        self.run_at(T.at(MON, '09:35', 20), t)
        self.run_at(T.at(MON, '10:00', 20), t)
        pos = t.book['positions'][self.plans[0]['id']]
        self.assertEqual(pos['shares'], 25)
        self.run_at(T.at(MON, '10:15', 20), t)
        self.run_at(T.at(MON, '10:30', 20), t)
        self.assertEqual(pos['shares'], 13)                       # half sold once before the FOMC
        self.run_at(T.at(MON, '10:45', 20), t)
        self.assertEqual(pos['shares'], 13)
        self.assertEqual(pos['macro_acts'], ['2026-11-03/FOMC'])

    def test_a_bad_block_is_refused(self):
        with self.assertRaises(hold.HoldError):
            hold.HoldSettings.load(None, {'macro': {'mode': 'maybe'}})


if __name__ == '__main__':
    unittest.main()
