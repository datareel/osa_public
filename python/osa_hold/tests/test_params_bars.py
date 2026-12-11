# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The core params loader (osa_hold/params.py, osa_prod hold_params.h) and the canned / recorded bars (osa_hold/bars.py,
osa_prod canned_fetch / recording_fetch / fallback_fetch). Offline: python3 -m unittest discover -s tests."""

import dataclasses
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..'))
sys.path.insert(0, HERE)

from osa_hold.bars import CannedBars, RecordingBars, SplitProvider  # noqa: E402
from osa_hold.data import to_daily, to_hourly  # noqa: E402
from osa_hold.params import Params, llround  # noqa: E402
import hold_fakes as F  # noqa: E402

def same(a, b):
    a, b = a.copy(), b.copy()
    a.index, b.index = a.index.as_unit('ns'), b.index.as_unit('ns')
    pd.testing.assert_frame_equal(a, b, check_freq=False, check_names=False)


DEFAULTS = {'pool': 150, 'min_score': 55.0, 'sell1_atr': 2.0}


@dataclasses.dataclass
class S:
    pool: int = 150
    min_score: float = 55.0
    pool_source: str = 'auto'


class ParamsTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        os.environ.pop('OSA_HOLD_PARAMS', None)

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)
        os.environ.pop('OSA_HOLD_PARAMS', None)

    def write(self, doc):
        p = self.dir / 'params.json'
        p.write_text(doc if isinstance(doc, str) else json.dumps(doc))
        return p

    def test_no_file_is_the_built_in_values(self):
        p = Params.load(DEFAULTS, self.dir / 'none.json')
        self.assertEqual(p.values, DEFAULTS)
        self.assertEqual((p.file, p.error, p.from_file), ('', '', False))
        self.assertIn('built-in values (no params file)', p.describe())

    def test_names_over_the_defaults_both_forms(self):
        for doc in ({'params': {'sell1_atr': 2.5}, '_comment': 'x'}, {'sell1_atr': 2.5, '_changed': 'today'}):
            p = Params.load(DEFAULTS, self.write(doc))
            self.assertTrue(p.from_file)
            self.assertEqual(p.get('sell1_atr'), 2.5)
            self.assertEqual(p.get('pool'), 150.0)
            self.assertTrue(p.describe().startswith('params: '))

    def test_a_bad_file_is_refused_whole(self):
        for doc, why in (({'params': {'sell1_atr': 2.5, 'nope': 1}}, 'unknown parameter nope'),
                         ({'sell1_atr': '2.5'}, 'parameter sell1_atr is not a number'),
                         ({'sell1_atr': True}, 'parameter sell1_atr is not a number'),
                         ('[1, 2]', 'not a JSON object'), ('{bad', 'unreadable')):
            p = Params.load(DEFAULTS, self.write(doc))
            self.assertIn(why, p.error)
            self.assertFalse(p.from_file)
            self.assertEqual(p.values, DEFAULTS)
            self.assertIn('REFUSED', p.describe())

    def test_default_path_and_override(self):
        self.assertEqual(Params.default_path('/d', 'tam', 'main'), Path('/d/var/osa_hold/tam/main/params.json'))
        os.environ['OSA_HOLD_PARAMS'] = '/x/p.json'
        self.assertEqual(Params.default_path('/d', 'tam', 'main'), Path('/x/p.json'))

    def test_settings_fields_and_llround(self):
        p = Params.load(DEFAULTS, self.write({'pool': 120.5, 'min_score': 60}))
        s = p.settings_over(S())
        self.assertEqual((s.pool, s.min_score, s.pool_source), (121, 60.0, 'auto'))
        self.assertIsInstance(s.pool, int)
        self.assertEqual((llround(2.5), llround(-2.5), llround(3.49)), (3, -3, 3))

    def test_examples_hold_every_name_with_the_built_in_values(self):
        sys.path.insert(0, os.path.join(HERE, '..', '..', 'osa_tam'))
        sys.path.insert(0, os.path.join(HERE, '..', '..', 'osa_fam'))
        from osa_fam.longhold import FAM_PARAM_DEFAULTS
        from osa_tam.swing import TAM_PARAM_DEFAULTS
        for name, d, n in (('tam', TAM_PARAM_DEFAULTS, 37), ('fam', FAM_PARAM_DEFAULTS, 42)):
            ex = json.loads((Path(HERE).parent / f'params_{name}.example.json').read_text())['params']
            self.assertEqual(ex, d)
            self.assertEqual(len(d), n)


class BarsTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_record_then_replay_gives_the_same_bars(self):
        live = F.HoldProvider()
        rec = RecordingBars(live)
        d = rec.history_many(['AAPL', 'SPY'], interval='1d', start='2025-01-01')
        h = rec.history_many(['AAPL'], interval='60m', start='2026-10-19')
        path = self.dir / 'bars.json'
        rec.save(path)
        doc = json.loads(path.read_text())
        self.assertEqual(sorted(doc), ['1d', '60m'])
        self.assertRegex(doc['1d']['AAPL'][0][0], r'^\d{4}-\d{2}-\d{2}$')
        self.assertIsInstance(doc['60m']['AAPL'][0][0], int)
        canned = CannedBars(path)
        d2 = canned.history_many(['AAPL', 'SPY', 'MISSING'], interval='1d')
        self.assertEqual(sorted(d2), ['AAPL', 'SPY'])
        same(to_daily(d2['AAPL']), to_daily(d['AAPL']))
        h2 = canned.history_many(['AAPL'], interval='60m')
        same(to_hourly(h2['AAPL']), to_hourly(h['AAPL']))

    def test_fallback_asks_the_live_provider_for_the_rest_only(self):
        path = self.dir / 'bars.json'
        rec = RecordingBars(F.HoldProvider())
        rec.history_many(['AAPL'], interval='1d', start='2025-01-01')
        rec.save(path)
        live = F.HoldProvider()
        got = CannedBars(path, live=live, fallback=True).history_many(['AAPL', 'MSFT'], interval='1d')
        self.assertEqual(sorted(got), ['AAPL', 'MSFT'])
        self.assertEqual([c[0] for c in live.calls], [('MSFT',)])
        self.assertEqual(sorted(CannedBars(path, live=live).history_many(['AAPL', 'MSFT'])), ['AAPL'])

    def test_split_provider(self):
        bars, tickers = F.HoldProvider(), F.HoldProvider()
        sp = SplitProvider(bars, tickers)
        sp.history_many(['AAPL'], interval='1d')
        sp.ticker('AAPL').info
        self.assertEqual(len(bars.calls), 1)
        self.assertEqual(tickers.calls, [('info', 'AAPL')])


class HourlyCacheTests(unittest.TestCase):
    """HoldData keeps each symbol's own hourly start: a symbol fetched from a later day is fetched again when an
    earlier day is asked for (one shared minimum `since` hid that gap)."""

    def test_per_symbol_since(self):
        from osa_hold.data import HoldData
        now = pd.Timestamp('2026-12-09 15:00', tz='America/New_York')
        bars = F.hourly_path(pd.Timestamp('2026-11-30 09:30'), [10.0] * 60).tz_localize('America/New_York')
        prov = F.HoldProvider(now=now, hourly={'X': bars, 'Y': bars})
        data = HoldData(prov, now)
        data.prefetch_hourly(['X'], pd.Timestamp('2026-12-08 09:00', tz='America/New_York'))
        data.prefetch_hourly(['Y'], pd.Timestamp('2026-12-01 09:00', tz='America/New_York'))
        got = data.hourly_since('X', pd.Timestamp('2026-12-03 09:00', tz='America/New_York'))
        self.assertEqual(got.index[0].date().isoformat(), '2026-12-03')


if __name__ == '__main__':
    unittest.main()
