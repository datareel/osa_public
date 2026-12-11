# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""cpp_fetch.py (parity tooling): no runtime switch, the bars frames from osa_fetch lines, and the Python fallback (offline)."""

import json
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.append(str(HERE.parents[1]))

import pandas as pd  # noqa: E402
from pandas.testing import assert_frame_equal  # noqa: E402

from osa_sip import cpp_fetch  # noqa: E402
from osa_sip.config import Settings  # noqa: E402


class P:
    def __init__(self, root):
        self.root = Path(root)


class Inner:
    def __init__(self):
        self.asked = []

    def history_many(self, symbols, period=None, interval='1d', start=None, chunk=40, prepost=False):
        self.asked.append((tuple(symbols), period, interval, start, prepost))
        return {s: pd.DataFrame({'Close': [1.0]}) for s in symbols}

    def _count(self, *a, **k):
        pass

    other = 'passes through'


def fake_binary(folder, body):
    p = Path(folder) / 'osa_fetch'
    p.write_text('#!/bin/sh\n' + body)
    p.chmod(p.stat().st_mode | stat.S_IXUSR)
    return p


class NoRuntimeSwitch(unittest.TestCase):
    def test_the_run_does_not_ask_cpp_fetch(self):
        """11/23/2026: osa_public's run fetches in Python; cpp_fetch is parity tooling against osa_prod's osa_fetch."""
        self.assertFalse(hasattr(cpp_fetch, 'mode'))
        for name in ('cli.py', 'pipeline.py', 'news_source.py', 'etf_policy.py', 'premium_policy.py',
                     'market_regime.py', 'nextday_scan.py'):
            text = (HERE.parent / 'osa_sip' / name).read_text()
            self.assertNotIn('cpp_fetch.mode', text, name)
            self.assertNotIn('cpp_history_many', text, name)
            self.assertNotIn('cpp_fetch import BINARY', text, name)
        self.assertIn('osa_prod', str(cpp_fetch.BINARY))


class Bars(unittest.TestCase):
    def test_frames_match_the_provider(self):
        from get_market_data.alpaca.provider import _tag, to_frame
        rows = [{'t': '2026-11-02T05:00:00Z', 'o': 1, 'h': 2, 'l': 0.5, 'c': 1.5, 'v': 100},
                {'t': '2026-11-03T05:00:00Z', 'o': 1.5, 'h': 2.5, 'l': 1, 'c': 2, 'v': 200}]
        lines = [{'d': '2026-11-02', 'o': 1.0, 'h': 2.0, 'l': 0.5, 'c': 1.5, 'v': 100.0},
                 {'d': '2026-11-03', 'o': 1.5, 'h': 2.5, 'l': 1.0, 'c': 2.0, 'v': 200.0}]
        assert_frame_equal(cpp_fetch.frame_from_lines(lines, '1d'), _tag(to_frame(rows, '1d', False), 'alpaca_sip'),
                           check_exact=True)
        rows = [{'t': '2026-11-03T14:30:00Z', 'o': 1, 'h': 2, 'l': 0.5, 'c': 1.5, 'v': 100}]
        lines = [{'ts': 1793716200, 'o': 1.0, 'h': 2.0, 'l': 0.5, 'c': 1.5, 'v': 100.0}]
        assert_frame_equal(cpp_fetch.frame_from_lines(lines, '5m'), _tag(to_frame(rows, '5m', True), 'alpaca_sip'),
                           check_exact=True)

    def test_missing_symbols_and_failures_fall_back(self):
        with tempfile.TemporaryDirectory() as tmp:
            line = json.dumps({'k': 'd', 's': 'AAA', 'd': '2026-11-03', 'o': 1.0, 'h': 1.0, 'l': 1.0, 'c': 1.0,
                               'v': 5.0, 'f': 1})
            ok = fake_binary(tmp, f"echo '{line}'\necho '{{\"missing\": [\"BBB\"], \"error\": \"\"}}'\n")
            inner = Inner()
            c = cpp_fetch.CppBars(inner, binary=ok)
            got = c.history_many(['AAA', 'BBB'], period='1y', interval='1d')
            self.assertEqual(list(got), ['AAA', 'BBB'])
            self.assertEqual(got['AAA'].attrs['source'], 'alpaca_sip')
            self.assertEqual(inner.asked, [(('BBB',), '1y', '1d', None, False)])      # only the missing one
            self.assertEqual(c.other, 'passes through')
            bad = fake_binary(tmp, 'exit 3\n')
            inner = Inner()
            got = cpp_fetch.CppBars(inner, binary=bad).history_many(['AAA', 'BBB'], period='1y', interval='1d')
            self.assertEqual(sorted(got), ['AAA', 'BBB'])
            self.assertEqual(inner.asked, [(('AAA', 'BBB'), '1y', '1d', None, False)])
            inner = Inner()                                    # a start= request or a built interval: Python
            cpp_fetch.CppBars(inner, binary=ok).history_many(['AAA'], interval='1d', start='2026-11-01')
            cpp_fetch.CppBars(inner, binary=ok).history_many(['AAA'], period='5d', interval='10m')
            self.assertEqual(len(inner.asked), 2)


class Universe(unittest.TestCase):
    def test_read_back_round_trip(self):
        with tempfile.TemporaryDirectory() as tmp:
            df = pd.DataFrame({'Ticker': ['AAA', 'NA'], 'Company': ['A Inc', None], 'Change': [-0.25010000000000004, 0.1],
                               'Volume': [10, 20], 'Pre_Score': [99.9, float('nan')]})
            (Path(tmp) / 'u.csv').write_text(df.to_csv(index=False))
            (Path(tmp) / 'u.json').write_text(json.dumps({'Ticker': 'object', 'Company': 'object', 'Change': 'float64',
                                                          'Volume': 'int64', 'Pre_Score': 'float64'}))
            back = cpp_fetch._read_frame(Path(tmp) / 'u.csv', Path(tmp) / 'u.json')
            self.assertEqual(back.to_csv(index=False), df.to_csv(index=False))
            self.assertEqual(back['Change'].iloc[0], -0.25010000000000004)
            self.assertEqual(back['Ticker'].tolist(), ['AAA', 'NA'])                   # NA is a ticker


class GainersSideFiles(unittest.TestCase):
    def test_scan_answer_writes_the_cockpit_files_and_bar_cache(self):
        import datetime
        with tempfile.TemporaryDirectory() as tmp:
            from osa_sip.config import Paths
            paths = Paths(Path(tmp))
            scan = {'scanned': 11000, 'error': '',
                    'seen': [{'Passed': True, 'Ticker': 'AAA', 'Change': 0.5, 'Company': 'A', 'Price': 2.0,
                              'Dollar_Volume': 900000, 'Spread_Pct': 0.5, 'Exchange': 'NASDAQ'}],
                    'losers': [{'Ticker': 'ZZZ', 'Rank': 1, 'Change': -0.4, 'Company': 'Z', 'Price': 0.5, 'Volume': 10.0,
                                'Dollar_Volume': 5, 'Spread_Pct': None, 'Exchange': None, 'Passed': False,
                                'Reference_Close': 0.8}],
                    'bars': {'AAA': [{'t': '2026-11-04T14:30:00Z', 'o': 1, 'h': 2, 'l': 1, 'c': 2, 'v': 100, 'vw': 1.5}]}}
            now = datetime.datetime(2026, 11, 4, 10, 0)
            cpp_fetch.write_scan_side_files(Settings(), paths, now, 'regular', scan)
            g = json.loads((Path(paths.sip) / 'gainers' / 'alpaca_gainers.json').read_text())
            self.assertEqual(list(g['rows'][0]), list(cpp_fetch.SEEN_KEYS))           # alpaca_gainers' key order
            self.assertEqual((g['scanned'], g['phase']), (11000, 'regular'))
            l = json.loads((Path(paths.sip) / 'losers' / 'alpaca_losers_regular.json').read_text())
            self.assertEqual(list(l['rows'][0])[:3], ['Rank', 'Ticker', 'Company'])
            self.assertIn('Toxicity', l['rows'][0])
            self.assertTrue((Path(paths.sip) / 'losers' / 'history' / '2026-11-04' / 'alpaca_losers_regular.json').exists())
            self.assertTrue(list(Path(tmp).glob('var/**/bars1m/2026-11-04/AAA.json')))


if __name__ == '__main__':
    unittest.main()
