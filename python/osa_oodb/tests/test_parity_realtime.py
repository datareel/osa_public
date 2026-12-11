# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""osa_oodb parity for realtime: a trade event (kind 10) lives in class "trades", every other record in "records",
and the day mark counts both (11/20/2026: 118 paper trade events read as seq gaps). No node is opened.

    cd python && python3 -m unittest discover -s osa_oodb/tests
"""
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace as NS

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from osa_oodb import __main__ as cli  # noqa: E402


def rec(seq, kind=1):
    return (seq, NS(header=NS(seq=seq, kind=kind), crc_ok=lambda: True))


class FakeDb:
    def __init__(self, records, trades, mark, classes=('days', 'records', 'trades')):
        self.cls = {'records': records, 'trades': trades}
        self.mark, self.classes = mark, list(classes)

    def databases(self):
        return self.classes

    def day_marks(self):
        return {'2026-11-20': NS(records=self.mark)}

    def records_day(self, day, cls='records'):
        if cls not in self.classes:
            raise KeyError(cls)
        return list(self.cls[cls])


class ParityRealtime(unittest.TestCase):
    def test_trades_count_with_records(self):
        db = FakeDb([rec(1), rec(2), rec(4)], [rec(3, 10), rec(5, 10)], 5)
        verdict, line = cli._parity_realtime(db, '2026-11-20')
        self.assertEqual(verdict, 'ok', line)
        self.assertIn('5 records (day mark 5)', line)
        self.assertIn('seq gaps 0', line)

    def test_a_real_gap_still_fails(self):
        db = FakeDb([rec(1), rec(2)], [rec(4, 10)], 4)
        verdict, line = cli._parity_realtime(db, '2026-11-20')
        self.assertEqual(verdict, 'FAIL', line)
        self.assertIn('seq gaps 1', line)

    def test_a_node_without_trades(self):
        db = FakeDb([rec(1), rec(2)], [], 2, classes=('days', 'records'))
        self.assertEqual(cli._parity_realtime(db, '2026-11-20')[0], 'ok')


if __name__ == '__main__':
    unittest.main()
