# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""alpaca_bars.py: the Python Alpaca bars that replaced osa_fetch bars in the ETF / premium lists, the market regime
and the next-day scan (offline: a fake bars module answers the Alpaca requests)."""

import datetime
import json
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.append(str(HERE.parents[1]))

from pandas.testing import assert_frame_equal  # noqa: E402

from osa_sip import alpaca_bars, cpp_fetch, etf_policy  # noqa: E402

DAILY = {'AAA': [{'t': '2026-11-02T05:00:00Z', 'o': 1, 'h': 2, 'l': 0.5, 'c': 1.5, 'v': 100},
                 {'t': '2026-11-03T05:00:00Z', 'o': 1.5, 'h': 2.5, 'l': 1, 'c': 2, 'v': 200}],
         'BRK.B': [{'t': '2026-11-03T05:00:00Z', 'o': 400, 'h': 401, 'l': 399, 'c': 400.5, 'v': 7}]}


class FakeBars:
    class BarsError(Exception):
        pass

    def __init__(self, answer, paused=''):
        self.answer, self.paused, self.asked, self.pauses = answer, paused, [], []

    def alpaca_paused(self, clock=None):
        return self.paused

    def pause_alpaca(self, why, clock=None):
        self.pauses.append(why)

    def alpaca_bars_many(self, symbols, start, end=None, feed='sip', timeout=15, secrets=None, timeframe='1Day',
                         adjustment='raw'):
        self.asked.append((tuple(symbols), start, timeframe, feed, adjustment))
        return {s: self.answer[s] for s in symbols if s in self.answer}


def provider(fake):
    from get_market_data.alpaca.provider import AlpacaFirstProvider
    from get_market_data.yfinance.provider import YahooProvider
    now = datetime.datetime(2026, 11, 4, 1, 0, tzinfo=datetime.timezone.utc)
    return AlpacaFirstProvider(YahooProvider(), now=lambda: now, bars_module=fake)


class History(unittest.TestCase):
    def test_daily_frames_are_osa_fetch_frames(self):
        fake = FakeBars(DAILY)
        got, tail = alpaca_bars.history_many(['AAA', 'BRK-B', 'ZZZ'], '1mo', '1d', provider=provider(fake))
        self.assertEqual(sorted(got), ['AAA', 'BRK-B'])          # Yahoo names back, as osa_fetch answers
        self.assertEqual(tail, {'missing': ['ZZZ'], 'error': ''})
        self.assertEqual(fake.asked[0][2:], ('1Day', 'sip', 'all'))
        self.assertIn('BRK.B', fake.asked[0][0])
        lines = [{'d': '2026-11-02', 'o': 1.0, 'h': 2.0, 'l': 0.5, 'c': 1.5, 'v': 100.0},
                 {'d': '2026-11-03', 'o': 1.5, 'h': 2.5, 'l': 1.0, 'c': 2.0, 'v': 200.0}]
        assert_frame_equal(got['AAA'], cpp_fetch.frame_from_lines(lines, '1d'), check_exact=True)

    def test_refusals_raise(self):
        with self.assertRaises(Exception):
            alpaca_bars.history_many(['AAA'], '1mo', '1d', provider=provider(FakeBars(DAILY, paused='429')))
        with self.assertRaises(RuntimeError):
            alpaca_bars.history_many(['AAA'], '1mo', '7m', provider=provider(FakeBars(DAILY)))


class DailyLines(unittest.TestCase):
    def test_lines_read_back_as_the_policies_read_them(self):
        lines = alpaca_bars.daily_lines(['AAA', 'BRK-B'], '1mo', provider=provider(FakeBars(DAILY)))
        self.assertEqual(json.loads(lines[0]), {'k': 'd', 's': 'AAA', 'd': '2026-11-02', 'o': 1.0, 'h': 2.0, 'l': 0.5,
                                                'c': 1.5, 'v': 100.0})
        bars = etf_policy.bars_from_lines(lines)
        self.assertEqual([b['d'] for b in bars['AAA']], ['2026-11-02', '2026-11-03'])
        self.assertEqual(bars['BRK-B'][0]['c'], 400.5)


if __name__ == '__main__':
    unittest.main()
