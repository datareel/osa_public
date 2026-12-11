# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""11/05 fixes: the trader replay finds a list that a SIP run moved to archive/history mid-replay; the process check
allows for the day trade 3x ETFs a run adds (etf_add_to_run)."""

import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from osa_sip.broker import replay  # noqa: E402
from osa_sip import proc_check  # noqa: E402


class PresentPath(unittest.TestCase):
    def test_moved_to_history(self):
        with tempfile.TemporaryDirectory() as d:
            arc = Path(d) / 'archive'
            (arc / 'history').mkdir(parents=True)
            f = arc / 'sip_daytrade_top10_20261104_080013.csv'
            f.write_text('x\n')
            self.assertEqual(replay._present(f), f)
            moved = arc / 'history' / f.name
            f.rename(moved)                               # prune_runs while the replay runs
            self.assertEqual(replay._present(f), moved)
            moved.unlink()
            self.assertEqual(replay._present(f), f)       # gone everywhere: the original path (the error says so)


class EtfAllowance(unittest.TestCase):
    def scan(self, text):
        cls = [c for c in vars(proc_check).values() if isinstance(c, type) and hasattr(c, 'scan_log')][0]
        return cls.scan_log(None, text)

    def test_etfs_counted(self):
        t = ("2026-11-05 09:30:05 INFO    [osa_sip.pipeline] day trade ETFs: SOXL, SOXS, GDXU, KORU, LABD "
             "(list 2026-11-05T00:40:43-05:00, 8.8 h old)\n")
        self.assertEqual(self.scan(t)['etfs'], 5)
        self.assertEqual(self.scan("day trade ETFs: none (list -)\n")['etfs'], 0)
        self.assertEqual(self.scan("no line\n")['etfs'], 0)


if __name__ == '__main__':
    unittest.main()
