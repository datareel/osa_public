# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Ledger.state() cache: the cached DayState equals a fresh fold after every record (the real paper ledgers under
$OSA_DATA/trading/webull/paper when present, read only), append invalidates it, it never outlives the Ledger,
and a torn last line never swallows the next record.
"""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
import sys  # noqa: E402
sys.path.insert(0, str(HERE.parent))

from osa_sip.broker.ledger import Ledger  # noqa: E402

PAPER = Path(os.environ.get('OSA_DATA', str(Path.home() / 'osa_data'))) / 'trading' / 'webull' / 'paper'


def real_ledgers() -> list:
    return sorted(PAPER.glob('????-??-??.jsonl')) if PAPER.is_dir() else []


class LedgerCacheTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / 'day.jsonl'

    def tearDown(self):
        self.tmp.cleanup()

    def test_real_ledgers_cached_equals_fresh_after_each_record(self):
        files = real_ledgers()
        if not files:
            self.skipTest(f"no paper ledgers in {PAPER}")
        for src in files:
            records = Ledger(src).records              # read only: the real file is never written
            ledger = Ledger(self.path)                 # an empty ledger fed the same records one by one
            for r in records:
                ledger.records.append(r)
                cached = ledger.state()
                self.assertEqual(cached, ledger._fold(), f"{src.name} after {len(ledger.records)} records")
                self.assertIs(ledger.state(), cached)  # nothing new: the same object, no refold
            self.assertEqual(ledger.state(), Ledger(src).state())

    def test_append_invalidates(self):
        ledger = Ledger(self.path)
        first = ledger.state()
        ledger.append('entry_mode', ticker='ABC', mode='pullback')
        second = ledger.state()
        self.assertIsNot(first, second)
        self.assertEqual(first.entry_modes, {})                # the old object is never changed
        self.assertEqual(second.entry_modes, {'ABC': 'pullback'})
        ledger.records = list(ledger.records)                  # a new records list refolds too
        self.assertIsNot(ledger.state(), second)

    def test_cache_never_survives_across_instances(self):
        a = Ledger(self.path)
        a.append('start_of_day', settled_cash=100.0)
        a.state()
        b = Ledger(self.path)                                  # another process appended: a new Ledger sees it
        b.append('flattened')
        self.assertFalse(a.state().flattened)
        self.assertTrue(Ledger(self.path).state().flattened)
        self.assertEqual(Ledger(self.path).state().start_cash, 100.0)

    def test_verify_catches_a_caller_that_changes_the_state(self):
        ledger = Ledger(self.path)
        ledger.append('entry_mode', ticker='ABC', mode='pullback')
        ledger.verify = True
        ledger.state().entry_modes['XYZ'] = 'breakout'
        with self.assertRaises(AssertionError):
            ledger.state()

    def test_torn_last_line_never_swallows_the_next_record(self):
        Ledger(self.path).append('start_of_day', settled_cash=100.0)
        with open(self.path, 'a') as f:
            f.write('{"time": "2026-10-30T10:00:00", "event": "fla')   # a crash mid write, no newline
        ledger = Ledger(self.path)
        ledger.append('flattened')
        lines = self.path.read_text().splitlines()
        self.assertEqual(len(lines), 3)
        self.assertEqual(json.loads(lines[-1])['event'], 'flattened')
        again = Ledger(self.path)
        self.assertEqual([r['event'] for r in again.records], ['start_of_day', 'flattened'])
        self.assertTrue(again.state().flattened)
        Ledger(self.path).append('cycle_ok')                    # a whole last line: no blank line added
        self.assertEqual(len(self.path.read_text().splitlines()), 4)


if __name__ == '__main__':
    unittest.main()
