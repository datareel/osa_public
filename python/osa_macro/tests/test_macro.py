# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
osa_macro: the calendar, the scales, the reaction and the events.json contract.
python3 -m unittest tests.test_macro (from python/osa_macro). Offline.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from osa_macro import calendar_db as cdb, published, reaction, scale  # noqa: E402
from osa_macro import cli  # noqa: E402

D = dt.date


def cal(events=None, types=None):
    return {'types': types or {
        'CPI': {'label': 'CPI', 'enabled': True, 'group': 'CPI', 'kind': 'cpi', 'session': 'pre'},
        'FOMC': {'label': 'FOMC decision', 'enabled': True, 'group': 'FOMC', 'kind': 'fomc', 'session': 'regular'},
        'FOMC_PRESS': {'label': 'press', 'enabled': True, 'group': 'FOMC', 'kind': 'fomc', 'session': 'regular'},
        'PPI': {'label': 'PPI', 'enabled': False, 'group': 'PPI', 'kind': 'ppi', 'session': 'pre'}},
        'events': events if events is not None else [
            {'date': '2026-11-10', 'event': 'CPI', 'time': '08:30', 'source': 'bls'},
            {'date': '2026-11-13', 'event': 'PPI', 'time': '08:30', 'source': 'bls'},
            {'date': '2026-12-09', 'event': 'FOMC', 'time': '14:00', 'source': 'fed'},
            {'date': '2026-12-09', 'event': 'FOMC_PRESS', 'time': '14:30', 'source': 'fed'},
            {'date': '2026-12-09', 'event': 'GDP', 'time': '08:30', 'source': 'x'}]}


class TemplateTests(unittest.TestCase):
    def test_repo_calendar_is_valid_and_has_the_official_dates(self):
        doc = json.loads(cdb.TEMPLATE.read_text())
        errors, warns = cdb.validate(doc)
        self.assertEqual(errors, [])
        evs = cdb.all_events(doc)
        cpi = [e.date for e in evs if e.event == 'CPI']
        self.assertIn(D(2026, 11, 10), cpi)
        self.assertIn(D(2026, 12, 10), cpi)
        self.assertIn(D(2027, 12, 10), cpi)
        fomc = [e for e in evs if e.event == 'FOMC']
        self.assertIn(D(2026, 10, 28), [e.date for e in fomc])
        self.assertIn(D(2026, 12, 9), [e.date for e in fomc])
        self.assertTrue(all(e.time == '14:00' for e in fomc))
        self.assertTrue(all(e.time == '14:30' for e in evs if e.event == 'FOMC_PRESS'))
        self.assertTrue(all(e.time == '08:30' for e in evs if e.event in ('CPI', 'PPI', 'NFP')))
        self.assertFalse(next(e for e in fomc if e.date.year == 2027).confirmed)     # tentative on the Fed page
        # PPI / jobs / minutes / PCE are off by default
        self.assertEqual({k for k, t in doc['types'].items() if t['enabled']}, {'CPI', 'FOMC', 'FOMC_PRESS'})


class CalendarTests(unittest.TestCase):
    def test_unknown_event_ignored_and_selection(self):
        c = cal()
        self.assertEqual([e.event for e in cdb.events('2026-12-09', None, c)], ['FOMC', 'FOMC_PRESS'])
        self.assertEqual(cdb.events('2026-11-13', None, c), [])                  # PPI is off
        self.assertEqual([e.event for e in cdb.events('2026-11-13', 'CPI,PPI', c)], ['PPI'])
        self.assertEqual([e.event for e in cdb.events('2026-12-09', 'FOMC', c)], ['FOMC', 'FOMC_PRESS'])
        self.assertEqual(cdb.events('2026-12-09', 'false', c), [])
        errors, warns = cdb.validate(c)
        self.assertEqual(errors, [])
        self.assertTrue(any('GDP' in w and 'unknown' in w for w in warns))

    def test_validate_errors(self):
        bad = cal([{'date': '2026-11-14', 'event': 'CPI', 'time': '8:30'},
                   {'date': '2026-13-01', 'event': 'CPI', 'time': '08:30'},
                   {'date': '2026-11-10', 'event': 'CPI', 'time': '08:30'},
                   {'date': '2026-11-10', 'event': 'CPI', 'time': '08:30'}])
        errors, _ = cdb.validate(bad)
        self.assertTrue(any('not HH:MM' in e for e in errors))
        self.assertTrue(any('weekend' in e for e in errors))
        self.assertTrue(any('YYYY-MM-DD' in e for e in errors))
        self.assertTrue(any('twice' in e for e in errors))
        self.assertEqual(cdb.validate([])[0], ['not a JSON object'])

    def test_windows_at_the_minute_boundaries(self):
        c = cal()
        (w,) = cdb.windows('2026-11-10', None, 15, 15, {'FOMC': 30}, c)
        self.assertEqual((w.start, w.end), (dt.datetime(2026, 11, 10, 8, 15), dt.datetime(2026, 11, 10, 8, 45)))
        self.assertFalse(w.contains(dt.datetime(2026, 11, 10, 8, 14, 59)))
        self.assertTrue(w.contains(dt.datetime(2026, 11, 10, 8, 15)))
        self.assertTrue(w.contains(dt.datetime(2026, 11, 10, 8, 30)))
        self.assertTrue(w.contains(dt.datetime(2026, 11, 10, 8, 44, 59)))
        self.assertFalse(w.contains(dt.datetime(2026, 11, 10, 8, 45)))
        (f,) = cdb.windows('2026-12-09', None, 15, 15, {'FOMC': 30}, c)
        self.assertEqual((f.start, f.first, f.last, f.end),
                         (dt.datetime(2026, 12, 9, 13, 45), dt.datetime(2026, 12, 9, 14, 0),
                          dt.datetime(2026, 12, 9, 14, 30), dt.datetime(2026, 12, 9, 15, 0)))
        self.assertEqual(f.tag(), 'FOMC 14:00; FOMC_PRESS 14:30')

    def test_dst_change_dates_keep_the_et_wall_clock(self):
        # 2026-11-02 (the Monday after DST ends 11/01) and 2026-03-09 (after it starts 03/08): 08:30 ET stays 08:30
        c = cal([{'date': '2026-11-02', 'event': 'CPI', 'time': '08:30', 'source': 't'},
                 {'date': '2026-03-09', 'event': 'CPI', 'time': '08:30', 'source': 't'}])
        for d in ('2026-11-02', '2026-03-09'):
            (w,) = cdb.windows(d, None, 15, 15, None, c)
            self.assertEqual(w.first.time(), dt.time(8, 30))
        # Alpaca bars are UTC: 13:30Z is 08:30 ET in winter (EST), 12:30Z in summer (EDT)
        self.assertEqual(reaction.et_naive('2026-11-02T13:30:00Z'), dt.datetime(2026, 11, 2, 8, 30))
        self.assertEqual(reaction.et_naive('2026-03-09T12:30:00Z'), dt.datetime(2026, 3, 9, 8, 30))
        self.assertEqual(reaction.et_naive('2026-10-30T12:30:00Z'), dt.datetime(2026, 10, 30, 8, 30))

    def test_upcoming_and_for_run(self):
        c = cal()
        self.assertEqual([e.id for e in cdb.upcoming('2026-11-01', 40, None, c)],
                         ['2026-11-10/CPI', '2026-12-09/FOMC', '2026-12-09/FOMC_PRESS'])
        rec = cdb.for_run(dt.datetime(2026, 11, 10, 8, 0), None, c, {})
        self.assertEqual((rec['tag'], rec['pre_event'], rec['surprise']), ('CPI 08:30', '08:30', ''))
        rd = {'2026-11-10/CPI': {'manual_step': 1}}
        self.assertEqual(cdb.for_run(dt.datetime(2026, 11, 10, 8, 29), None, c, rd)['surprise'], '')   # not out yet
        after = cdb.for_run(dt.datetime(2026, 11, 10, 8, 35), None, c, rd)
        self.assertEqual((after['pre_event'], after['surprise']), ('', 'CPI hot (+1, manual)'))
        self.assertEqual(cdb.for_run(dt.datetime(2026, 11, 11, 8, 0), None, c, rd)['tag'], '')


class ScaleTests(unittest.TestCase):
    def test_cpi_steps(self):
        self.assertEqual(scale.cpi_step(0.3, 0.3), 0)
        self.assertEqual(scale.cpi_step(0.4, 0.3), 1)        # float noise: 0.4 - 0.3 is 0.1
        self.assertEqual(scale.cpi_step(0.5, 0.3), 2)
        self.assertEqual(scale.cpi_step(0.2, 0.3), -1)
        self.assertEqual(scale.cpi_step(0.1, 0.3), -2)
        self.assertIsNone(scale.cpi_step(None, 0.3))

    def test_fomc_steps(self):
        self.assertEqual(scale.fomc_step(-25, -24), 0)       # a priced cut
        self.assertEqual(scale.fomc_step(0, -20), 2)         # no cut when 80 % priced: very hawkish
        self.assertEqual(scale.fomc_step(-25, -15), -1)
        self.assertEqual(scale.fomc_step(-25, -24, tone=2), 1)   # hawkish dots move it one step
        self.assertEqual(scale.fomc_step(None, None, tone=-1), -1)

    def test_reaction(self):
        hot = {'SPY': -0.6, 'QQQ': -0.8, 'TLT': -0.5, 'UUP': 0.24}
        self.assertEqual(scale.reaction_step(hot)[0], 2)
        self.assertEqual(scale.reaction_step({k: -v for k, v in hot.items()})[0], -2)
        step, score, conf = scale.reaction_step({'SPY': 0.05, 'TLT': -0.02})
        self.assertEqual(step, 0)
        self.assertEqual(scale.reaction_step({}), (None, None, 0.0))

    def test_names_and_reading(self):
        self.assertEqual(scale.step_from_name('very_hot'), 2)
        self.assertEqual(scale.step_from_name('dovish'), -1)
        self.assertEqual(scale.step_from_name('in line'), 0)
        self.assertEqual(scale.step_from_name('+1'), 1)
        self.assertIsNone(scale.step_from_name('lukewarm'))
        r = scale.combine('CPI', 'cpi', data_step=1, reaction=(1, 1.3, 1.0))
        self.assertEqual((r.step, r.basis, r.confidence), (1, 'consensus', 1.0))
        r = scale.combine('CPI', 'cpi', reaction=(-1, -1.2, 1.0))
        self.assertEqual((r.step, r.basis, r.text()), (-1, 'reaction', 'CPI cool (-1, reaction)'))
        self.assertEqual(scale.combine('FOMC', 'fomc', 2, (0, 0.1, 0), manual=-2).basis, 'manual')
        self.assertEqual(scale.label_of('fomc', 1, long=True), 'hawkish Fed')

    def test_reading_from_numbers_and_group_fallback(self):
        rd = {'2026-11-10/CPI': {'consensus': {'core_mom': 0.3}, 'actual': {'core_mom': 0.4}},
              '2026-12-09/FOMC': {'consensus': {'expected_bp': -22}, 'actual': {'change_bp': 0}}}
        self.assertEqual(cdb.reading('2026-11-10', 'CPI', rd, cal()).text(), 'CPI hot (+1, consensus)')
        self.assertEqual(cdb.reading('2026-12-09', 'FOMC_PRESS', rd, cal()).step, 2)   # the press: FOMC's reading


def bars(day, start_hhmm_utc, closes, step_min=1):
    h, m = start_hhmm_utc
    t0 = dt.datetime.combine(day, dt.time(h, m))
    return [{'t': (t0 + dt.timedelta(minutes=i * step_min)).strftime('%Y-%m-%dT%H:%M:%SZ'),
             'o': c, 'h': c * 1.001, 'l': c * 0.999, 'c': c, 'v': 100} for i, c in enumerate(closes)]


class ReactionTests(unittest.TestCase):
    def test_moves_after_release(self):
        day = D(2026, 11, 10)                                   # EST: 08:30 ET = 13:30Z
        closes = [100.0] * 10 + [99.5, 99.4] + [99.0] * 20      # 13:20Z..; the 13:30Z bar closes 99.5
        rows = bars(day, (13, 20), closes)
        mv = reaction.moves(rows, dt.datetime(2026, 11, 10, 8, 30))
        self.assertEqual(mv[1], -0.5)
        self.assertEqual(mv[5], -1.0)
        st = reaction.window_stats(rows, dt.datetime(2026, 11, 10, 8, 30), 15)
        self.assertTrue(st['stopped'][1.0])
        self.assertFalse(st['stopped'][2.0])
        self.assertEqual(reaction.moves(rows, dt.datetime(2026, 11, 10, 12, 0)), {})    # no base near it


class PublishedTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.env = mock.patch.dict(os.environ, {'OSA_DATA': self.tmp.name})
        self.env.start()
        for k in ('OSA_MACRO_CALENDAR', 'OSA_MACRO_READINGS'):
            os.environ.pop(k, None)
        (self.root / 'etc').mkdir()
        (self.root / 'etc' / 'macro_calendar.json').write_text(json.dumps(cal()))
        cdb._memo.clear()

    def tearDown(self):
        self.env.stop()
        cdb._memo.clear()
        self.tmp.cleanup()

    def test_contract_and_reader(self):
        cdb.update_reading('2026-11-10', 'CPI', consensus={'core_mom': 0.3}, actual={'core_mom': 0.5},
                           reaction={'moves': {'SPY': {'1': -0.4, '5': -0.7, '15': -0.9}}, 'step': 2, 'score': 2.4,
                                     'confidence': 1.0})
        self.assertTrue((self.root / 'db' / 'macro' / 'readings.json').exists())    # the durable copy
        p = published.write(now=dt.datetime(2026, 11, 10, 9, 0))
        self.assertEqual(p, self.root / 'proc' / 'macro' / 'events.json')
        doc = published.load()
        self.assertEqual(doc['schema_version'], 1)
        (cpi,) = published.on_day('2026-11-10')
        for k in ('id', 'kind', 'time_et', 'consensus', 'prior', 'actual', 'surprise', 'label', 'status', 'source',
                  'reaction', 'reaction_surprise', 'surprise_basis'):
            self.assertIn(k, cpi)
        self.assertEqual((cpi['kind'], cpi['time_et'], cpi['surprise'], cpi['label'], cpi['status'],
                          cpi['surprise_basis'], cpi['reaction_surprise']),
                         ('cpi', '08:30', 2, 'very hot inflation', 'released', 'consensus', 2))
        fomc = [e for e in published.upcoming(40, day=D(2026, 11, 10)) if e['kind'] == 'fomc']
        self.assertEqual([e['status'] for e in fomc], ['upcoming', 'upcoming'])
        self.assertIsNone(fomc[0]['actual'])
        self.assertIsNone(fomc[0]['surprise'])
        self.assertEqual(published.latest('cpi')['id'], '2026-11-10/CPI')
        self.assertIsNone(published.latest('fomc'))
        self.assertFalse(list(p.parent.glob('.*.tmp')))          # the temp file was renamed

    def test_missing_bad_schema_and_temp_file(self):
        self.assertIsNone(published.load())                      # missing
        self.assertEqual(published.on_day('2026-11-10'), [])
        p = published.events_path()
        p.parent.mkdir(parents=True)
        p.write_text(json.dumps({'schema_version': 99, 'events': []}))
        self.assertIsNone(published.load())                      # another schema
        p.write_text('{"schema_version": 1, "events": [')        # torn file
        self.assertIsNone(published.load())
        published.write(now=dt.datetime(2026, 11, 10, 7, 0))
        (p.parent / '.events.json.abc.tmp').write_text('{"schema_version": 1, "events": [{"id": "junk"')
        self.assertEqual([e['id'] for e in published.on_day('2026-11-10')], ['2026-11-10/CPI'])   # temp ignored

    def test_cli_set_and_check(self):
        self.assertEqual(cli.main(['set', '2026-12-09', 'FOMC', 'hawkish']), 0)
        self.assertEqual(cdb.reading('2026-12-09', 'FOMC').text(), 'FOMC hawkish (+1, manual)')
        self.assertEqual(cli.main(['set', '2026-12-09', 'FOMC', 'lukewarm']), 2)
        self.assertEqual(cli.main(['set', '2026-12-09', 'GDP', '1']), 2)
        self.assertEqual(cli.main(['check']), 0)
        (self.root / 'etc' / 'macro_calendar.json').write_text(json.dumps(cal([{'date': '2026-11-14',
                                                                                 'event': 'CPI', 'time': '08:30'}])))
        self.assertEqual(cli.main(['check']), 1)


if __name__ == '__main__':
    unittest.main()
