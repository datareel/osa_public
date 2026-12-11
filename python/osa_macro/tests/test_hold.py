# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""osa_macro.hold: the TAM / FAM side of the macro events. python3 -m unittest tests.test_hold (python/osa_macro)."""

from __future__ import annotations

import datetime as dt
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from osa_macro import hold  # noqa: E402

DOC = {'schema_version': 1, 'events': [
    {'id': '2026-10-28/FOMC', 'date': '2026-10-28', 'event': 'FOMC', 'kind': 'fomc', 'time_et': '14:00',
     'group': 'FOMC', 'enabled': True, 'status': 'released', 'surprise': 1, 'label': 'hawkish Fed',
     'surprise_basis': 'reaction'},
    {'id': '2026-11-10/CPI', 'date': '2026-11-10', 'event': 'CPI', 'kind': 'cpi', 'time_et': '08:30', 'group': 'CPI',
     'enabled': True, 'status': 'released', 'surprise': 1, 'label': 'hot inflation', 'surprise_basis': 'reaction'},
    {'id': '2026-11-13/PPI', 'date': '2026-11-13', 'event': 'PPI', 'kind': 'ppi', 'time_et': '08:30', 'group': 'PPI',
     'enabled': False, 'status': 'upcoming', 'surprise': None},
    {'id': '2026-12-09/FOMC', 'date': '2026-12-09', 'event': 'FOMC', 'kind': 'fomc', 'time_et': '14:00',
     'group': 'FOMC', 'enabled': True, 'status': 'upcoming', 'surprise': None},
    {'id': '2026-12-09/FOMC_PRESS', 'date': '2026-12-09', 'event': 'FOMC_PRESS', 'kind': 'fomc', 'time_et': '14:30',
     'group': 'FOMC', 'enabled': True, 'status': 'upcoming', 'surprise': None},
    {'id': '2026-12-10/CPI', 'date': '2026-12-10', 'event': 'CPI', 'kind': 'cpi', 'time_et': '08:30', 'group': 'CPI',
     'enabled': True, 'status': 'upcoming', 'surprise': None}]}
TECH = {'Ticker': 'NXPI', 'Sector': 'Technology', 'Industry': 'Semiconductors', 'Market_Cap': 5e10}
BANK = {'Ticker': 'XB', 'Sector': 'Financial', 'Industry': 'Banks - Regional', 'Market_Cap': 1e9}


class HoldTests(unittest.TestCase):
    def test_config(self):
        cfg = hold.config({})
        self.assertEqual((cfg['enabled'], cfg['mode'], hold.active(cfg)), (False, 'shadow', 'off'))
        self.assertEqual(hold.active(hold.config({'macro': {'enabled': True}})), 'shadow')
        for bad in ({'mode': 'maybe'}, {'macro_drift': 'on'}, {'event_size_factor': 1.5}, {'nope': 1},
                    {'score_tilt': {'tech_growth': {'hot': 2}}}, {'watch_groups': ['crypto']}):
            with self.assertRaises(hold.MacroConfigError, msg=bad):
                hold.config({'macro': bad})

    def test_groups(self):
        self.assertEqual(hold.groups_of(TECH), {'tech_growth'})
        self.assertEqual(hold.groups_of(BANK), {'financials', 'regional_banks', 'small_caps'})
        self.assertEqual(hold.groups_of({}), set())

    def test_entry_waits_for_the_release(self):
        cfg = hold.config({'macro': {'enabled': True}})
        a = hold.entry_advice(cfg, dt.date(2026, 12, 9), dt.datetime(2026, 12, 8, 20, 30), TECH, DOC)
        self.assertEqual((a['action'], a['event']), ('wait_release', '2026-12-09/FOMC'))
        a = hold.entry_advice(cfg, dt.date(2026, 12, 1), dt.datetime(2026, 11, 30, 20, 30), TECH, DOC)
        self.assertEqual(a['action'], 'none')
        off = hold.config({'macro': {'enabled': True, 'entry_timing': 'off', 'reading_size_factor': 0.5}})
        a = hold.entry_advice(off, dt.date(2026, 11, 11), dt.datetime(2026, 11, 10, 20, 30), TECH, DOC)
        self.assertEqual((a['action'], a['factor']), ('smaller', 0.5))          # after the hot CPI
        self.assertEqual(hold.entry_advice(cfg, dt.date(2026, 12, 9), dt.datetime(2026, 12, 8), TECH,
                                           {'events': 'junk'})['action'], 'none')      # a bad document: no advice

    def test_hold_and_watch(self):
        cfg = hold.config({'macro': {'enabled': True}})
        a = hold.hold_advice(cfg, dt.datetime(2026, 11, 11, 10, 0), TECH, DOC)
        self.assertEqual(a['action'], 'watch')                                   # hot CPI, tech
        self.assertEqual(hold.hold_advice(cfg, dt.datetime(2026, 11, 11, 10, 0), BANK, DOC)['action'], 'none')
        t = hold.config({'macro': {'enabled': True, 'hold_through': 'tighten'}})
        self.assertEqual(hold.hold_advice(t, dt.datetime(2026, 12, 8, 16, 0), BANK, DOC)['action'], 'tighten')

    def test_tilt_never_positive_and_line(self):
        cfg = hold.config({'macro': {'score_tilt': {'tech_growth': {'hot': -3}}}})
        self.assertEqual(hold.score_tilt(cfg, dt.datetime(2026, 11, 11, 9, 0), TECH, DOC), -3.0)
        self.assertEqual(hold.score_tilt(cfg, dt.datetime(2026, 11, 11, 9, 0), BANK, DOC), 0.0)
        line = hold.macro_line(dt.datetime(2026, 12, 7, 20, 0), DOC)
        self.assertEqual(line, 'Macro: FOMC 12/09 14:00 (in 2 days); CPI 12/10 08:30 (in 3 days)')
        self.assertEqual(hold.macro_line(dt.datetime(2026, 11, 11, 20, 0), DOC),
                         'Macro: last CPI 11/10 hot inflation (+1, reaction)')
        self.assertEqual(hold.macro_line(dt.datetime(2026, 11, 11, 20, 0), {}), '')


if __name__ == '__main__':
    unittest.main()
