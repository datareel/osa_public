# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""quick_charts.py: the Python 5 minute chart refresh (osa_prod's osa_sip_run --quick-charts), offline: the bucketing
rules of sip_run_quick_charts.h quick_bars, the osa_market --dump reader (a fake binary), the feeder-file fallback,
the rows file the full run writes, and a refresh end to end."""

import io
import json
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

from osa_sip import quick_charts as qc  # noqa: E402

ET = 'America/New_York'


def ts(day, hhmm):
    return int(pd.Timestamp(f'{day} {hhmm}').tz_localize(ET).timestamp())


class Bucket(unittest.TestCase):
    def test_quick_bars_rules(self):
        d = '2026-11-20'
        bars = [(ts(d, '03:59'), 1, 1, 1, 1, 5),                       # before 04:00: out
                (ts(d, '09:30'), 10, 11, 9.5, 10.5, 100),
                (ts(d, '09:31') * 1000000, 10.5, 12, 10, 11, 50),      # microseconds: read as seconds
                (ts(d, '09:34'), 11, 11.5, 8, 9, 25),
                (ts(d, '09:35'), 9, 9, 9, 9, 1),                       # the next bucket, still forming at now
                (ts(d, '20:00'), 1, 1, 1, 1, 1)]                       # 20:00: out
        f = qc.bucket(bars, now_s=ts(d, '09:39'))
        self.assertEqual([x.strftime('%H:%M') for x in f.index], ['09:30'])    # 03:55 / 20:00 out, 09:35 forming
        self.assertEqual(list(f.iloc[0]), [10, 12, 8, 9, 175])            # first open, max, min, last close, sum
        f2 = qc.bucket(bars, now_s=ts(d, '09:40'))                     # 09:35 closed at 09:40
        self.assertEqual([x.strftime('%H:%M') for x in f2.index], ['09:30', '09:35'])
        self.assertEqual(str(f2.index.tz), ET)


class Readers(unittest.TestCase):
    def test_dump_parse_and_fake_binary(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            b = tmp / 'osa_market'
            b.write_text('#!/bin/sh\n[ "$1" = --dump ] && [ "$3" = --minute ] && [ "$5" = --var ] || exit 9\n'
                         'echo "$2 $4 09:30 o 10.0000 h 11.0000 l 9.5000 c 10.5000 v 100"\n'
                         'echo "$2 $4 09:31 o 10.5000 h 12.0000 l 10.0000 c 11.0000 v 50 (provisional)"\n'
                         'echo "garbage"\n')
            b.chmod(b.stat().st_mode | stat.S_IXUSR)
            got = qc.read_store(tmp / 'var' / 'osa_market', '2026-11-20', 'AAA', b)
            self.assertEqual(got, [(ts('2026-11-20', '09:30'), 10, 11, 9.5, 10.5, 100),
                                   (ts('2026-11-20', '09:31'), 10.5, 12, 10, 11, 50)])
            self.assertIsNone(qc.read_store(tmp, '2026-11-20', 'AAA', tmp / 'missing'))

    def test_feed_fallback_last_line_wins(self):
        with tempfile.TemporaryDirectory() as tmp:
            f = Path(tmp) / 'market' / 'feed' / '2026-11-20'
            f.mkdir(parents=True)
            t = ts('2026-11-20', '09:30')
            lines = [{'k': 'm', 's': 'AAA', 'ts': t, 'o': 1, 'h': 2, 'l': 0.5, 'c': 1.5, 'v': 10},
                     {'k': 'd', 's': 'AAA', 'd': '2026-11-19', 'o': 1, 'h': 1, 'l': 1, 'c': 1, 'v': 1},
                     {'k': 'm', 's': 'BBB', 'ts': t, 'o': 9, 'h': 9, 'l': 9, 'c': 9, 'v': 9},
                     {'k': 'm', 's': 'AAA', 'ts': t, 'o': 1, 'h': 3, 'l': 0.5, 'c': 2.5, 'v': 20}]
            (f / 'bars.jsonl').write_text('\n'.join(json.dumps(x) for x in lines) + '\n')
            self.assertEqual(qc.read_feed(Path(tmp), '2026-11-20', 'AAA'), [(t, 1.0, 3.0, 0.5, 2.5, 20.0)])


def minute_lines(day, ticker, start='04:00', end='12:00', p0=10.0):
    rng = np.random.default_rng(1)
    t0, t1 = ts(day, start), ts(day, end)
    out, p = [], p0
    for t in range(t0, t1, 60):
        o = p
        p = max(1.0, p + rng.normal(0, 0.02))
        out.append({'k': 'm', 's': ticker, 'ts': t, 'o': o, 'h': max(o, p) + 0.01, 'l': min(o, p) - 0.01, 'c': p,
                    'v': 1000})
    return out


class EndToEnd(unittest.TestCase):
    def test_rows_file_and_refresh(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp)
            days = ['2026-11-18', '2026-11-19', '2026-11-20']
            for d in days:
                (data / 'var' / 'osa_market' / 'minute' / d).mkdir(parents=True)
                f = data / 'market' / 'feed' / d
                f.mkdir(parents=True)
                (f / 'bars.jsonl').write_text('\n'.join(json.dumps(x) for x in minute_lines(d, 'AAA')) + '\n')
            row = {'Ticker': 'AAA', 'Buy_Start': 10.0, 'Stop_Exit': 9.5, 'Sell_Target_1': 10.5, 'Chart': 'x',
                   '_bars': pd.DataFrame(), 'Score': np.float64(1.5), 'Gap': float('nan')}
            now = pd.Timestamp('2026-11-20 11:02').tz_localize(ET)
            qc.write_rows(data, None, '20261120_1100', now,
                          [{'name': 'AAA_intraday.png', 'full': 'AAA_intraday_full.png', 'row': qc.chart_row(row)},
                           {'name': 'ZZZ_intraday.png', 'full': 'ZZZ_intraday_full.png', 'row': {'Ticker': 'ZZZ'}}])
            doc = json.loads((data / 'var' / 'osa_sip_run_cpp' / 'chart_rows_day.json').read_text())
            self.assertEqual((doc['phase'], doc['stamp'], doc['day']), ('', '20261120_1100', 20261120))
            self.assertNotIn('_bars', doc['charts'][0]['row'])
            self.assertIsNone(doc['charts'][0]['row']['Gap'])
            self.assertEqual(doc['charts'][0]['row']['Score'], 1.5)
            out = io.StringIO()
            rc = qc.quick_charts(data, now_s=now.timestamp(), binary=data / 'no_osa_market', out=out)
            self.assertEqual(out.getvalue().strip(), "quick charts: 1 drawn, 1 without today's bars")
            self.assertEqual(rc, 0)
            charts = data / 'screeners' / 'sip' / 'reports' / 'charts'
            self.assertTrue((charts / 'AAA_intraday.png').stat().st_size > 1000)
            self.assertTrue((charts / 'AAA_intraday_full.png').stat().st_size > 1000)
            out = io.StringIO()                                        # the next day: no bars of today yet
            self.assertEqual(qc.quick_charts(data, now_s=ts('2026-11-21', '09:00'), binary=data / 'x', out=out), 3)
            self.assertIn('0 drawn, 2 without', out.getvalue())

    def test_no_rows_is_exit_3(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = io.StringIO()
            self.assertEqual(qc.quick_charts(Path(tmp), now_s=0, out=out), 3)
            self.assertEqual(out.getvalue().strip(), "quick charts: 0 drawn, 0 without today's bars")


if __name__ == '__main__':
    unittest.main()
