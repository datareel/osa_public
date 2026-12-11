# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The SIP trader's macro event rule (broker/macro_gate.py, Trader._macro_*; python/osa_macro):
python3 -m unittest tests.test_macro_gate (from python/osa_sip). Offline: the dry-run broker, a calendar written here.
"""

from __future__ import annotations

import dataclasses
import datetime
import json
import os
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

from osa_sip.broker import macro_gate as mg  # noqa: E402
from osa_sip.broker.settings import TradeConfigError, TradeSettings  # noqa: E402
from test_broker import DAY, Harness, at, plan_row, v1_settings  # noqa: E402

from osa_macro import calendar_db as cdb  # noqa: E402  (macro_gate put python/osa_macro on the path)

TYPES = {'CPI': {'label': 'CPI', 'enabled': True, 'group': 'CPI', 'kind': 'cpi', 'session': 'pre'},
         'FOMC': {'label': 'FOMC', 'enabled': True, 'group': 'FOMC', 'kind': 'fomc', 'session': 'regular'},
         'FOMC_PRESS': {'label': 'press', 'enabled': True, 'group': 'FOMC', 'kind': 'fomc', 'session': 'regular'}}
EVENTS = [{'date': str(DAY), 'event': 'CPI', 'time': '08:30', 'source': 't'},
          {'date': str(DAY), 'event': 'FOMC', 'time': '14:00', 'source': 't'},
          {'date': str(DAY), 'event': 'FOMC_PRESS', 'time': '14:30', 'source': 't'},
          {'date': str(DAY), 'event': 'GDP', 'time': '10:00', 'source': 't'}]       # unknown: ignored


def s(**over):
    return v1_settings(**{'macro_mode': 'on', **over})


class MacroHarness(Harness):
    def __init__(self, settings=None, readings=None, rows=None):
        super().__init__(rows=rows, settings=settings)
        root = Path(self.tmp.name)
        (root / 'etc').mkdir(exist_ok=True)
        (root / 'etc' / 'macro_calendar.json').write_text(json.dumps({'types': TYPES, 'events': EVENTS}))
        for k in ('OSA_MACRO_CALENDAR', 'OSA_MACRO_READINGS'):
            os.environ.pop(k, None)
        if readings:
            p = root / 'db' / 'macro' / 'readings.json'
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(json.dumps({'schema_version': 1, 'readings': readings}))
        cdb._memo.clear()

    def shadow_lines(self):
        p = mg.shadow_path(self.paths.mode_dir('dry_run'), DAY)
        return [json.loads(x) for x in p.read_text().splitlines()] if p.exists() else []

    def events(self, name):
        return [r for r in self.trader(at(16, 30)).ledger.records if r['event'] == name]

    def places(self):
        return [c for c in self.broker.calls if c[0] == 'place']


class SettingsTests(unittest.TestCase):
    def load(self, **data):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 'trade_settings.json'
            p.write_text(json.dumps(data))
            return TradeSettings.load(p)

    def test_defaults_off_and_modes(self):
        d = TradeSettings()
        self.assertEqual((d.macro_mode, d.macro_events_on, d.macro_no_entry_before_min, d.macro_no_entry_after_min,
                          d.macro_fomc_no_entry_after_min, d.macro_size_factor, d.macro_stop_mode),
                         ('off', 'true', 15.0, 15.0, 30.0, 0.5, 'hold'))
        for m in ('off', 'shadow', 'on'):
            self.assertEqual(self.load(macro_mode=m).macro_mode, m)
        for bad in (dict(macro_mode='maybe'), dict(macro_size_factor=1.5), dict(macro_size_factor=0),
                    dict(macro_stop_mode='sell'), dict(macro_step_size='lukewarm:0.5'),
                    dict(macro_step_size='very_hot:2'), dict(macro_step_lift='1'), dict(macro_size_scope='week'),
                    dict(macro_no_entry_before_min=-5), dict(macro_rate_sensitive='yes')):
            with self.assertRaises(TradeConfigError, msg=bad):
                self.load(**bad)

    def test_live_runs_shadow_at_most(self):
        on = TradeSettings(macro_mode='on', macro_rate_sensitive='on')
        self.assertEqual(on.live_settings().macro_mode, 'shadow')
        self.assertEqual(on.live_rules().macro_mode, 'shadow')
        self.assertEqual(on.live_rules().macro_rate_sensitive, 'off')
        self.assertEqual(TradeSettings().live_rules().macro_mode, 'off')


class MacroDayTests(unittest.TestCase):
    def setUp(self):
        self.cal = {'types': TYPES, 'events': EVENTS}

    def day(self, readings=None, **over):
        return mg.MacroDay(s(**over), DAY, self.cal, readings or {})

    def test_cpi_window_boundaries(self):
        m = self.day()
        self.assertEqual(m.entry(at(8, 14), None).action, mg.NONE)
        self.assertEqual(m.entry(at(8, 15), None).action, mg.BLOCK)
        self.assertEqual(m.entry(datetime.datetime.combine(DAY, datetime.time(8, 44, 59)), None).action, mg.BLOCK)
        d = m.entry(at(8, 45), None)                 # after it: the rest of the pre-market at half size
        self.assertEqual((d.action, d.factor), (mg.SIZE, 0.5))
        self.assertEqual(m.entry(at(9, 40), None).action, mg.NONE)      # the regular session: full size again
        self.assertEqual(self.day(macro_size_scope='day').entry(at(9, 40), None).action, mg.SIZE)

    def test_fomc_window_and_press(self):
        m = self.day()
        self.assertEqual(m.entry(at(13, 44), None).action, mg.NONE)
        self.assertIn('FOMC 14:00; FOMC_PRESS 14:30 blackout 13:45-15:00', m.entry(at(13, 45), None).reason)
        self.assertEqual(m.entry(at(14, 30), None).action, mg.BLOCK)
        self.assertEqual(m.entry(at(14, 59), None).action, mg.BLOCK)
        self.assertEqual(m.entry(at(15, 0), None).action, mg.SIZE)
        self.assertEqual(self.day(macro_events_on='CPI').entry(at(14, 0), None).action, mg.NONE)

    def test_reading_extends_lifts_and_sizes(self):
        hot2 = {f'{DAY}/CPI': {'manual_step': 2}}
        m = self.day(hot2)
        self.assertEqual(m.entry(at(8, 50), None).action, mg.BLOCK)     # +15 min on a +-2 reading
        self.assertEqual(m.entry(at(9, 0), None).action, mg.SIZE)
        d = m.entry(at(10, 0), None)                                    # very_hot:0.5 for the rest of the day
        self.assertEqual((d.action, d.factor), (mg.SIZE, 0.5))
        inline = {f'{DAY}/CPI': {'manual_step': 0}}
        m = self.day(inline, macro_step_lift='in_line')
        self.assertEqual(m.entry(at(8, 34), None).action, mg.BLOCK)
        self.assertEqual(m.entry(at(8, 35), None).action, mg.SIZE)      # ended 5 min after the release

    def test_rate_sensitive_and_exit(self):
        hot = {f'{DAY}/FOMC': {'manual_step': 1}}
        m = self.day(hot, macro_rate_sensitive='on')
        small = plan_row(Market_Cap=4e8)
        self.assertEqual(m.entry(at(15, 10), small, 'RUN').action, mg.SKIP)
        self.assertEqual(m.entry(at(15, 10), plan_row(Market_Cap=5e10), 'RUN').action, mg.SIZE)
        self.assertEqual(m.entry(at(15, 10), plan_row(), 'RUN').action, mg.SIZE)    # no cap known: not skipped
        t = self.day(macro_stop_mode='tighten')
        self.assertIsNone(t.exit(at(13, 54), 10.0, 9.2, 10.4))          # before the lead
        kind, stop, _ = t.exit(at(13, 55), 10.0, 9.2, 10.4)
        self.assertEqual((kind, stop), ('tighten', 10.01))              # to cost + resting_breakeven_pad_pct
        self.assertEqual(t.exit(at(13, 55), 10.0, 9.2, 9.8)[1], 9.5)    # under cost: halfway up
        self.assertIsNone(t.exit(at(13, 55), 10.0, 10.01, 10.4))         # never lowered / no change
        f = self.day(macro_stop_mode='flatten_before')
        self.assertEqual(f.exit(at(13, 56), 10.0, 9.2, 10.4)[0], 'flatten')
        self.assertIsNone(f.exit(at(14, 1), 10.0, 9.2, 10.4))           # after the release: no sell

    def test_bad_calendar_is_no_effect(self):
        m = mg.MacroDay(s(), DAY, {'types': 'junk', 'events': 7}, {})
        self.assertEqual(m.entry(at(14, 0), None).action, mg.NONE)


class TraderTests(unittest.TestCase):
    def tearDown(self):
        self.h.close()

    def test_off_changes_nothing(self):
        self.h = MacroHarness(v1_settings())
        self.assertIn('entered RUN (full, 51 sh)', self.h.cycle(at(13, 50)))
        self.assertEqual(self.h.shadow_lines(), [])
        self.assertEqual(self.h.events('macro_pause'), [])

    def test_shadow_places_and_logs(self):
        self.h = MacroHarness(s(macro_mode='shadow'))
        self.assertIn('entered RUN (full, 51 sh)', self.h.cycle(at(13, 50)))
        self.h.cycle(at(13, 55))
        lines = self.h.shadow_lines()
        # the pause once (not every cycle); the 13:50 buy still working at 13:55: a would-be cancel
        self.assertEqual([x['event'] for x in lines], ['macro_pause', 'macro_cancel'])
        self.assertEqual(lines[0]['effect'], 'none (shadow)')
        self.assertFalse(any(r['event'].startswith('macro_') for r in self.h.trader(at(16, 30)).ledger.records))

    def test_on_blocks_inside_and_resizes_after(self):
        self.h = MacroHarness(s())
        out = self.h.cycle(at(13, 50))
        self.assertIn('no new entries', out)
        self.assertEqual(self.h.places(), [])
        self.assertEqual(len(self.h.events('macro_pause')), 1)
        self.assertIn('macro: FOMC', self.h.events('refused')[0]['reason'])
        self.assertEqual(self.h.shadow_lines(), [])
        self.assertIn('entered RUN (full, 25 sh)', self.h.cycle(at(15, 5)))    # 51 x 0.5
        self.assertEqual(self.h.events('macro_size')[0]['new_shares'], 25)

    def test_on_before_the_window_is_full_size(self):
        self.h = MacroHarness(s())
        self.assertIn('entered RUN (full, 51 sh)', self.h.cycle(at(13, 40)))

    def test_working_buy_cancelled_in_the_blackout(self):
        self.h = MacroHarness(s())
        self.assertIn('entered RUN', self.h.cycle(at(13, 40)))
        self.h.cycle(at(13, 50))                                       # unfilled (last 10.0 over the 9.8 buy)
        self.assertEqual(len(self.h.events('macro_cancel')), 1)
        self.assertTrue(any('macro' in r.get('reason', '') for r in self.h.events('cancel_requested')))

    def test_shadow_cancel_is_logged_only(self):
        self.h = MacroHarness(s(macro_mode='shadow'))
        self.h.cycle(at(13, 40))
        self.h.cycle(at(13, 50))
        self.assertEqual(self.h.events('cancel_requested'), [])
        self.assertIn('macro_cancel', [x['event'] for x in self.h.shadow_lines()])

    def test_tighten_open_position(self):
        self.h = MacroHarness(s(macro_stop_mode='tighten'))
        self.h.cycle(at(13, 30))
        self.h.cycle(at(13, 35), Intraday_Last=9.75)                   # the buy fills
        self.assertEqual(self.h.state().held()['RUN'].shares, 51)
        self.h.cycle(at(13, 55), Intraday_Last=10.2)
        lv = [r for r in self.h.events('stop_level') if 'macro' in r.get('note', '')]
        self.assertEqual(len(lv), 1)
        self.assertGreater(lv[0]['stop_price'], 9.2)
        self.assertLess(lv[0]['stop_price'], 10.2)
        self.assertEqual(self.h.events('macro_stop')[0]['action'], 'tighten')

    def test_rate_sensitive_skip_and_surprise_line(self):
        hot = {f'{DAY}/FOMC': {'manual_step': 1}}
        self.h = MacroHarness(s(macro_rate_sensitive='on'), readings=hot, rows=[plan_row(Market_Cap=4e8)])
        out = self.h.cycle(at(15, 10))
        self.assertIn('no new entries', out)
        self.assertIn('rate-sensitive', self.h.events('refused')[0]['reason'])
        self.assertEqual(self.h.events('macro_surprise')[0]['label'], 'hawkish')
        self.h.close()
        self.h = MacroHarness(s(macro_rate_sensitive='shadow'), readings=hot, rows=[plan_row(Market_Cap=4e8)])
        self.assertIn('entered RUN', self.h.cycle(at(15, 10)))


if __name__ == '__main__':
    unittest.main()
