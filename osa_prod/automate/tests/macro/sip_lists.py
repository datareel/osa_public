#!/usr/bin/env python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The SIP lists' macro columns through this repo's cpp/bin/osa_sip_run (run_osa_macro_tests.sh step 4): osa_public's
tests/test_sip_run_cpp.py SessionGainerSpots fixture (a pre-market run on 2026-11-03, the Python shadow run against the
C++ run, every field of every list compared by run_parity.compare_lists) with settings.macro_record set: Macro_Event on
every day and session row, Macro_Surprise once a reading is out, the pre-market Session_Score factor before a CPI 08:30
still ahead; macro_tag off or no record: no columns. (The osa_public branch macro-tam's MacroTags test, run on PROD's
binary: osa_public's own cpp/ does not carry the C++ side.)

    python3 sip_lists.py DEV_REPO PROD_OSA_SIP_RUN
"""

import shutil
import sys
import tempfile
import unittest
from pathlib import Path

DEV = Path(sys.argv[1]).resolve()
BINARY = Path(sys.argv[2]).resolve()
sys.path.insert(0, str(DEV / 'python' / 'osa_sip'))
sys.path.insert(0, str(DEV / 'python' / 'osa_sip' / 'tests'))

from osa_sip import run_parity  # noqa: E402
import test_sip_run_cpp as t  # noqa: E402

run_parity.run_cpp.__defaults__ = (BINARY,) + run_parity.run_cpp.__defaults__[1:]   # PROD's osa_sip_run
t.BINARY = BINARY


class MacroTags(t.SessionGainerSpots):
    def test_session_gainer_spots_match(self):         # the fixture's own test: run in osa_public
        pass

    def test_tags_and_pre_factor_match(self):
        tmp = Path(tempfile.mkdtemp())
        try:
            rec = {'day': '2026-11-03', 'tag': 'CPI 08:30', 'surprise': '', 'pre_event': '08:30',
                   'pre_score_factor': 1.0}
            day, session = self.run_lists(tmp / 'tag', macro_record=rec)
            self.assertTrue(session and day)
            self.assertTrue(all(r.get('Macro_Event') == 'CPI 08:30' for r in day + session))
            self.assertFalse(any('Macro_Surprise' in r for r in day + session))
            _, scaled = self.run_lists(tmp / 'scaled', macro_record={**rec, 'pre_score_factor': 0.8})
            base = {r['Ticker']: r['Session_Score'] for r in session}
            self.assertTrue(any(r['Ticker'] in base for r in scaled))
            for r in scaled:
                if r['Ticker'] in base:
                    self.assertLess(r['Session_Score'], base[r['Ticker']])
            after = {**rec, 'pre_event': '', 'surprise': 'CPI hot (+1, consensus)'}
            day2, sess2 = self.run_lists(tmp / 'after', macro_record=after)
            self.assertTrue(all(r.get('Macro_Surprise') == 'CPI hot (+1, consensus)' for r in day2 + sess2))
            d3, s3 = self.run_lists(tmp / 'off', macro_record=rec, macro_tag=False)
            self.assertFalse(any('Macro_Event' in r for r in d3 + s3))
            d4, s4 = self.run_lists(tmp / 'none')
            self.assertFalse(any('Macro_Event' in r for r in d4 + s4))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


MacroTags.__unittest_skip__ = False     # the fixture's skip looks at osa_public's own cpp/bin: PROD's binary is given


if __name__ == '__main__':
    r = unittest.main(argv=[sys.argv[0], '-v'], exit=False).result
    sys.exit(0 if r.wasSuccessful() and not r.skipped else 1)
