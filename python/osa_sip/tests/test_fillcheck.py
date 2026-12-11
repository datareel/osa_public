# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Offline tests of the fill check (osa_sip/broker/fillcheck.py): python3 -m unittest tests.test_fillcheck
(from python/osa_sip). Synthetic ledgers and bars, no network.
"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

import pandas as pd  # noqa: E402

from osa_sip.broker import fillcheck, report  # noqa: E402
from osa_sip.broker.ledger import Ledger  # noqa: E402

DAY = '2026-10-27'


def bars(rows: dict) -> pd.DataFrame:
    """5 minute bars {'HH:MM': (open, high, low, close)} on DAY, tz aware like the providers."""
    idx = pd.DatetimeIndex([pd.Timestamp(f"{DAY} {t}") for t in rows]).tz_localize('America/New_York')
    return pd.DataFrame([dict(zip(('Open', 'High', 'Low', 'Close'), v), Volume=100) for v in rows.values()],
                        index=idx)


def fill(**over) -> dict:
    f = {'ticker': 'CLRO', 'leg': 'xs', 'purpose': 'exit', 'side': 'SELL', 'order_type': 'LIMIT',
         'session': 'ALL', 'limit_price': 5.03, 'stop_price': None, 'placed': f"{DAY}T16:00:08",
         'seen': f"{DAY}T16:10:09", 'shares': 897.0, 'fill_price': 4.70}
    f.update(over)
    return f


STEP = bars({'16:00': (4.99, 5.00, 4.48, 4.66), '16:05': (4.70, 4.71, 4.51, 4.58), '16:10': (4.58, 4.74, 4.56, 4.74)})


class CheckFillTests(unittest.TestCase):
    def test_sell_limit_filled_under_its_limit(self):
        row = fillcheck.check_fill(fill(), STEP)
        self.assertTrue(row['Suspect'])
        self.assertIn('under the sell limit 5.03', row['Flags'])
        self.assertEqual(row['Gap_Dollars'], round(0.33 * 897, 2))
        self.assertTrue(row['In_Range'])                      # inside 4.48-5.00: only the limit is wrong

    def test_a_replaced_limit_is_the_one_that_counts(self):
        """CLRO 10/27 for real: the trader re-priced the stop sell to 4.65 at 16:05, so 4.70 is a fair fill."""
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / f"{DAY}.jsonl"
            lines = [{'time': f"{DAY}T16:00:08", 'event': 'placed',
                      'intent': {'ticker': 'CLRO', 'leg': 'xs', 'side': 'SELL', 'order_type': 'LIMIT', 'quantity': 897,
                                 'client_order_id': 'osa261027CLROxsv1', 'limit_price': 5.03, 'stop_price': None,
                                 'purpose': 'exit', 'session': 'ALL'}},
                     {'time': f"{DAY}T16:05:09", 'event': 'replaced', 'client_order_id': 'osa261027CLROxsv1',
                      'ticker': 'CLRO', 'limit_price': 4.65},
                     {'time': f"{DAY}T16:10:09", 'event': 'status', 'client_order_id': 'osa261027CLROxsv1',
                      'ticker': 'CLRO', 'status': 'FILLED', 'filled_qty': 897.0, 'filled_price': 4.7}]
            path.write_text(''.join(json.dumps(r) + '\n' for r in lines))
            (f,) = fillcheck.fills(Ledger(path))
            self.assertEqual(f['limit_price'], 4.65)
            rows = fillcheck.check_day(path, 'paper', lambda s: STEP)
        self.assertFalse(rows[0]['Suspect'], rows[0]['Flags'])
        self.assertEqual(rows[0]['Order_Price'], 4.65)

    def test_late_fill(self):
        """IOVA 10/29: a buy limit the price went through long before the fill was seen."""
        b = bars({'04:10': (16.5, 16.6, 16.4, 16.5), '04:15': (16.4, 16.4, 16.2, 16.3), '07:05': (15.2, 15.2, 11.95, 14.7)})
        row = fillcheck.check_fill(fill(ticker='IOVA', leg='b1', purpose='entry', side='BUY', limit_price=16.29,
                                        placed='2026-10-27T04:10:10', seen='2026-10-27T07:05:16', fill_price=15.94,
                                        shares=103.0), b)
        self.assertEqual(row['Through_At'], '04:15')
        self.assertAlmostEqual(row['Minutes_Late'], 165.3, places=1)
        self.assertIn('seen 165 min after the price went through', row['Flags'])
        self.assertEqual(row['Gap_Dollars'], 0.0)            # a buy filled under its limit costs nothing

    def test_fair_fill_and_out_of_range(self):
        ok = fillcheck.check_fill(fill(limit_price=4.65), STEP)
        self.assertFalse(ok['Suspect'])
        self.assertLessEqual(ok['Minutes_Late'], fillcheck.LATE_MIN)
        out = fillcheck.check_fill(fill(limit_price=4.0, fill_price=4.30), STEP)
        self.assertIn("under the bars' range 4.48-5.00", out['Flags'])
        self.assertEqual(out['Gap_Dollars'], round(0.18 * 897, 2))
        never = fillcheck.check_fill(fill(side='BUY', limit_price=4.40, fill_price=4.40), STEP)
        self.assertIn('never reached its price', never['Flags'])
        nobars = fillcheck.check_fill(fill(limit_price=4.65), pd.DataFrame())
        self.assertFalse(nobars['Suspect'])
        self.assertEqual(nobars['Flags'], 'no bars')

    def test_stop_order(self):
        b = bars({'09:35': (10.0, 10.1, 9.9, 10.0), '09:40': (9.5, 9.6, 9.1, 9.2)})
        row = fillcheck.check_fill(fill(ticker='RUN', leg='x1s', session='CORE', order_type='STOP_LOSS', limit_price=None,
                                        stop_price=9.5, placed='2026-10-27T09:35:10', seen='2026-10-27T09:45:10',
                                        fill_price=9.45), b)
        self.assertEqual(row['Through_At'], '09:40')
        self.assertFalse(row['Suspect'])


class ReplacedPriceTests(unittest.TestCase):
    def test_a_raised_stop_is_late_only_from_its_new_price(self):
        """HELE 11/04: a stop at 34.50 raised to 36.73 at 12:55:20; the bars went under 36.73 long before, but
        under the live stop only in the 12:55 bar, and the fill was seen at 12:59: not late."""
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / f"{DAY}.jsonl"
            lines = [{'time': f"{DAY}T09:37:19", 'event': 'placed',
                      'intent': {'ticker': 'HELE', 'leg': 'x1s', 'side': 'SELL', 'order_type': 'STOP_LOSS',
                                 'quantity': 100, 'client_order_id': 's1', 'limit_price': None, 'stop_price': 34.5,
                                 'purpose': 'exit', 'session': 'CORE'}},
                     {'time': f"{DAY}T12:55:20", 'event': 'replaced', 'client_order_id': 's1', 'ticker': 'HELE',
                      'stop_price': 36.73},
                     {'time': f"{DAY}T12:59:09", 'event': 'status', 'client_order_id': 's1', 'ticker': 'HELE',
                      'status': 'FILLED', 'filled_qty': 100.0, 'filled_price': 36.69}]
            path.write_text(''.join(json.dumps(r) + '\n' for r in lines))
            b = bars({'09:40': (36.5, 36.6, 36.0, 36.2), '10:00': (36.2, 36.3, 35.0, 35.5),
                      '12:50': (37.0, 37.6, 36.9, 37.0), '12:55': (37.0, 37.1, 36.6, 36.7)})
            (row,) = fillcheck.check_day(path, 'paper', lambda s: b)
        self.assertEqual(row['Through_At'], '12:55')
        self.assertEqual(row['Minutes_Late'], 0.0)
        self.assertFalse(row['Suspect'], row['Flags'])
        # with no replace history the final 36.73 is held against every bar from 09:37 (the old behaviour)
        unreplaced = fillcheck.check_fill(fill(ticker='HELE', leg='x1s', session='CORE', order_type='STOP_LOSS',
                                               limit_price=None, stop_price=36.73, placed=f"{DAY}T09:37:19",
                                               seen=f"{DAY}T12:59:09", fill_price=36.69, shares=100.0), b)
        self.assertEqual(unreplaced["Through_At"], "09:40")


class FilesAndPageTests(unittest.TestCase):
    def test_run_writes_files_and_the_page_shows_suspects(self):
        with tempfile.TemporaryDirectory() as tmp:
            data, out = Path(tmp), Path(tmp) / 'screeners' / 'sip' / 'trader'
            mode_dir = data / 'trading' / 'webull' / 'paper'
            mode_dir.mkdir(parents=True)
            lines = [{'time': f"{DAY}T16:00:08", 'event': 'placed',
                      'intent': {'ticker': 'CLRO', 'leg': 'xs', 'side': 'SELL', 'order_type': 'LIMIT', 'quantity': 897,
                                 'client_order_id': 'c1', 'limit_price': 5.03, 'purpose': 'exit', 'session': 'ALL'}},
                     {'time': f"{DAY}T16:10:09", 'event': 'status', 'client_order_id': 'c1', 'ticker': 'CLRO',
                      'status': 'FILLED', 'filled_qty': 897.0, 'filled_price': 4.7}]
            (mode_dir / f"{DAY}.jsonl").write_text(''.join(json.dumps(r) + '\n' for r in lines))
            rows = fillcheck.run(data, out, 'paper', [DAY, '2026-10-28'], lambda s: STEP)
            self.assertEqual(len(rows), 1)
            self.assertTrue((out / 'fills' / f"paper_{DAY}.csv").exists())
            back = fillcheck.read_all(out, 'paper')
            self.assertEqual(len(back), 1)
            html = report._fill_section(back)
            self.assertIn('1 suspect', html)
            self.assertIn('under the sell limit 5.03', html)
            self.assertEqual(fillcheck.read_all(out, 'live'), [])
            self.assertEqual(report._fill_section([]), '')
            # read only for trading: nothing but the ledger in the trading folder
            self.assertEqual([p.name for p in mode_dir.iterdir()], [f"{DAY}.jsonl"])


if __name__ == '__main__':
    unittest.main()
