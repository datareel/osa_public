# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The paid / free market data switch for the news stack (data_feeds.py, the Python twin of PROD
cpp/osa_fetch/data_feeds.h): the flag file, the environment override, and the order of the sources in the instant
check's bars, the options note, the runner detector and the calibration's daily bars."""

import datetime
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # fakes.py, also when run as tests.<name> from python/osa_news
from fakes import temp_data

from osa_news import bars as B
from osa_news import calibrate as C
from osa_news import data_feeds as F
from osa_news import options as O
from osa_news import runners as R

NOW = datetime.datetime(2026, 11, 20, 15, 0, tzinfo=datetime.timezone.utc)


class ModeTest(unittest.TestCase):
    def setUp(self):
        self.env = mock.patch.dict(os.environ)
        self.env.start()
        os.environ.pop('OSA_DATA_FEEDS', None)
        self.data = temp_data()
        os.environ['OSA_DATA'] = self.data

    def tearDown(self):
        self.env.stop()

    def flag(self, text):
        os.makedirs(os.path.join(self.data, 'flags'), exist_ok=True)
        with open(os.path.join(self.data, 'flags', 'data_feeds'), 'w') as h:
            h.write(text)

    def test_file_words_and_default(self):
        self.assertEqual(F.read_mode_full(self.data)[0], 'paid')                 # no file
        self.flag('')
        self.assertEqual(F.read_mode_full(self.data)[0], 'paid')                 # empty
        self.flag('# the owner switch\n  FREE   # for the weekend\n')
        self.assertEqual(F.read_mode_full(self.data)[0], 'free')
        self.flag('cheap\n')
        self.assertEqual(F.read_mode_full(self.data), ('paid', os.path.join(self.data, 'flags', 'data_feeds'), 'cheap'))

    def test_env_overrides_and_reload_on_change(self):
        self.flag('free\n')
        self.assertEqual(F.mode(self.data), 'free')
        os.environ['OSA_DATA_FEEDS'] = 'paid'
        self.assertEqual(F.mode(self.data), 'paid')
        del os.environ['OSA_DATA_FEEDS']
        self.flag('paid\n')
        st = os.stat(os.path.join(self.data, 'flags', 'data_feeds'))
        os.utime(os.path.join(self.data, 'flags', 'data_feeds'), (st.st_atime, st.st_mtime + 5))
        self.assertEqual(F.mode(self.data), 'paid')


class OrderTest(unittest.TestCase):
    def test_minute_bars_free_is_yahoo_first_then_iex(self):
        calls = []
        alpaca = lambda s, start, **k: calls.append(('alpaca', k.get('feed', 'sip'))) or [{'t': 'x', 'c': 1}]  # noqa: E731
        yahoo_ok = lambda s, t: calls.append(('yahoo',)) or [{'t': 'y', 'c': 2}]                               # noqa: E731
        r = B.minute_bars('ACME', now=NOW, alpaca=alpaca, yahoo=yahoo_ok, feeds='free')
        self.assertEqual((r['source'], calls), ('yahoo', [('yahoo',)]))
        calls.clear()
        r = B.minute_bars('ACME', now=NOW, alpaca=alpaca, yahoo=lambda s, t: [], feeds='free')
        self.assertEqual((r['source'], calls), ('alpaca_iex', [('alpaca', 'iex')]))
        calls.clear()
        r = B.minute_bars('ACME', now=NOW, alpaca=alpaca, yahoo=yahoo_ok, feeds='paid', clock=lambda: 1e12)
        self.assertEqual((r['source'], calls), ('alpaca_sip', [('alpaca', 'sip')]))

    def test_options_free_has_no_opra(self):
        asked = []
        with mock.patch.dict(os.environ, {'OSA_DATA_FEEDS': 'free'}):
            out = O.activity('ACME', 10.0, now=NOW, alpaca=lambda s, d: asked.append(s) or [],
                             yahoo=lambda s, d: [], clock=lambda: 1e12)
        self.assertEqual(asked, [])
        self.assertIn('free feeds: no OPRA', out['fallback'])

    def test_runner_bars_backup_fills_the_missing(self):
        got = []
        alpaca = lambda syms, feed='sip': got.append(('alpaca', feed, tuple(syms))) or {'A': 'a-bars'}   # noqa: E731
        yahoo = lambda syms: got.append(('yahoo', tuple(syms))) or {s: 'y-' + s for s in syms}           # noqa: E731
        out = R.market_bars(['A', 'B'], yahoo=yahoo, alpaca=alpaca, feeds='paid')
        self.assertEqual(out, {'A': 'a-bars', 'B': 'y-B'})
        self.assertEqual(got, [('alpaca', 'sip', ('A', 'B')), ('yahoo', ('B',))])
        got.clear()
        out = R.market_bars(['A', 'B'], yahoo=yahoo, alpaca=alpaca, feeds='free')
        self.assertEqual(out, {'A': 'y-A', 'B': 'y-B'})
        self.assertEqual(got, [('yahoo', ('A', 'B'))])
        broken = lambda syms, feed='sip': (_ for _ in ()).throw(RuntimeError('HTTP 403'))               # noqa: E731
        self.assertEqual(R.market_bars(['A'], yahoo=yahoo, alpaca=broken, feeds='paid'), {'A': 'y-A'})

    def test_alpaca_frames_shape(self):
        rows = {'A': [{'t': '2026-11-20T14:30:00Z', 'o': 1, 'h': 2, 'l': 0.5, 'c': 1.5, 'v': 100},
                      {'t': '2026-11-20T14:31:00Z', 'o': 1.5, 'h': 2, 'l': 1, 'c': 1.8, 'v': 0}]}
        fr = R.alpaca_frames(['A'], now=NOW, alpaca_many=lambda syms, start, feed='sip': rows)
        df = fr['A']
        self.assertEqual(list(df.columns), ['Open', 'High', 'Low', 'Close', 'Volume'])
        self.assertEqual(str(df.index.tz), 'America/New_York')
        self.assertEqual(df.index[0].hour, 9)
        self.assertEqual(float(df['Close'].iloc[-1]), 1.8)

    def test_calibration_daily(self):
        rows = {'A': [{'t': '2026-11-19T05:00:00Z', 'o': 1, 'h': 2, 'l': 0.5, 'c': 1.5}]}
        alpaca = lambda syms, s, e, feed='sip': C.alpaca_daily(syms, s, e, feed, alpaca_many=lambda *a, **k: rows)  # noqa: E731
        yahoo = lambda syms, s, e, deadline=None, timeout=20: {x: [('2026-11-19', 9, 9, 9, 9)] for x in syms}      # noqa: E731
        out = C.market_daily(['A', 'B'], '2026-11-01', '2026-11-21', yahoo=yahoo, alpaca=alpaca, feeds='paid')
        self.assertEqual(out['A'], [('2026-11-19', 1.0, 2.0, 0.5, 1.5)])
        self.assertEqual(out['B'], [('2026-11-19', 9, 9, 9, 9)])
        out = C.market_daily(['A'], '2026-11-01', '2026-11-21', yahoo=yahoo, alpaca=alpaca, feeds='free')
        self.assertEqual(out['A'], [('2026-11-19', 9, 9, 9, 9)])


if __name__ == '__main__':
    unittest.main()
