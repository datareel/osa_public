# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
max_positions_per_theme (settings.py, Trader._theme_gate / _theme_of): a buy of a new position is refused while
that many positions of its theme are open or working. Off (0) by default: the behaviour before.
Offline: python3 -m unittest tests.test_theme_cap (python/osa_sip).
"""

import dataclasses
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

from osa_sip import settings_catalog  # noqa: E402
from osa_sip.broker import china_timing  # noqa: E402
from osa_sip.broker.settings import TradeConfigError, TradeSettings  # noqa: E402
from osa_sip.broker.trader import Trader  # noqa: E402
from test_broker import at  # noqa: E402
from test_exit_trail import Base  # noqa: E402
from test_explosive_runner import RUN  # noqa: E402


class FakeState:
    def __init__(self, held=(), working=()):
        self._held, self._working = {t: object() for t in held}, list(working)

    def held(self):
        return self._held

    def open_orders(self, purpose=None):
        return [{'ticker': t, 'purpose': 'entry'} for t in self._working]


THEMES = {'AAA': 'healthcare', 'BBB': 'healthcare', 'CCC': 'technology', 'NEW': 'healthcare', 'UNK': ''}


class Gate(Base):
    def gate(self, ticker, held=(), working=(), cap=2, themes=THEMES):
        t = self.trader(at(10, 20), RUN, max_positions_per_theme=cap)
        with mock.patch.object(Trader, '_theme_of', lambda self_, x, row=None: themes.get(str(x).upper(), '')):
            return t._theme_gate(ticker, {}, FakeState(held, working))

    def test_default_off_buys_as_before(self):
        self.assertEqual(TradeSettings().max_positions_per_theme, 0)
        self.assertEqual(self.gate('NEW', held=('AAA', 'BBB'), cap=0), '')
        self.bought()

    def test_cap_reached_refused(self):
        why = self.gate('NEW', held=('AAA',), working=('BBB',))
        self.assertTrue(why.startswith('theme cap: 2 healthcare'), why)
        self.assertIn('max_positions_per_theme 2', why)

    def test_under_the_cap_or_other_theme_passes(self):
        self.assertEqual(self.gate('NEW', held=('AAA', 'CCC')), '')
        self.assertEqual(self.gate('CCC', held=('AAA', 'BBB')), '')

    def test_add_to_held_and_unknown_theme_pass(self):
        self.assertEqual(self.gate('AAA', held=('AAA', 'BBB'), cap=1), '')
        self.assertEqual(self.gate('UNK', held=('AAA', 'BBB'), cap=1), '')

    def test_error_never_blocks(self):
        t = self.trader(at(10, 20), RUN, max_positions_per_theme=1)
        with mock.patch.object(Trader, '_theme_of', side_effect=RuntimeError('boom')):
            self.assertEqual(t._theme_gate('NEW', {}, FakeState(('AAA',))), '')

    def test_refusal_reaches_the_ledger(self):
        with mock.patch.object(Trader, '_theme_gate', return_value='theme cap: 2 healthcare positions (test)'):
            self.cycle(at(10, 20), RUN, max_positions_per_theme=2)
            self.cycle(at(10, 21), RUN)
        self.assertNotIn('RUN', self.h.state(at(10, 22)).held())
        self.assertIn('theme cap: 2 healthcare positions (test)', [r['reason'] for r in self.records('refused')])

    def test_theme_of(self):
        t = self.trader(at(10, 20), RUN)
        cases = [({'Sector': 'Healthcare'}, {}, 'healthcare'),
                 ({}, {'Sector': 'Financial Services'}, 'financial'),
                 ({'Sector': 'Financial'}, {'Industry': 'Exchange Traded Fund'}, 'fund'),
                 ({'Sector': 'Technology', 'Country': 'China', 'Market_Cap': 50}, {}, 'china_small_cap'),
                 ({'Sector': 'nan'}, {}, '')]
        for i, (row, fx, want) in enumerate(cases):
            with mock.patch.object(china_timing, 'facts', return_value=fx):
                self.assertEqual(t._theme_of(f'T{i}', row), want, (row, fx))


class Settings(unittest.TestCase):
    def load(self, **kw):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 'trade_settings.json'
            p.write_text(json.dumps(kw))
            return TradeSettings.load(p)

    def test_values(self):
        self.assertEqual(self.load(max_positions_per_theme=2).max_positions_per_theme, 2)
        for bad in (-1, 1.5, True, 'two'):
            with self.assertRaises(TradeConfigError, msg=str(bad)):
                self.load(max_positions_per_theme=bad)

    def test_in_the_catalog(self):
        s = settings_catalog.TRADER['max_positions_per_theme']
        self.assertEqual((s.kind, s.min), ('int', 0))


if __name__ == '__main__':
    unittest.main()
