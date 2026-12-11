# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Rating calibration (calibrate.py): the reaction day, each rating's test, the per-rule calibrated confidence, and the
hot list using it (calibrated_conf, on by default; off = the fixed confidences). Offline: python3 -m unittest discover -s tests -p test_calibrate.py
"""

import datetime
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # fakes.py, also when run as tests.<name> from python/osa_news
from fakes import temp_data

from osa_news import calibrate as C
from osa_news import hot as H

BARS = [('2026-10-28', 10, 10.5, 9.8, 10.0), ('2026-10-29', 10, 12, 9.9, 11.0), ('2026-10-30', 11, 11.2, 10.4, 10.5),
        ('2026-11-02', 10.5, 10.6, 9.0, 9.2)]


def utc(y, mo, d, h, mi):
    return datetime.datetime(y, mo, d, h, mi, tzinfo=datetime.timezone.utc)


class FakeCache:
    def __init__(self, bars):
        self.bars, self.asked = bars, []

    def get(self, symbols, start):
        self.asked.append(sorted(symbols))
        return {s: self.bars.get(s, []) for s in symbols}


def item(i, sym, rating, rule, when, conf=0.5, subjects=None):
    return {'id': f"id{i}", 'symbols': [sym], 'subjects': [sym] if subjects is None else subjects, 'time': when,
            'title': f"{sym} news {i}", 'rating': rating, 'rating_rule': rule, 'rating_conf': conf}


def write_store(d, day, items):
    folder = os.path.join(d, 'news', 'store', day)
    os.makedirs(folder, exist_ok=True)
    with open(os.path.join(folder, 'news.jsonl'), 'a') as h:
        for i in items:
            h.write(json.dumps(i) + '\n')


class ReactionTest(unittest.TestCase):
    def test_reaction_day(self):
        pre = C.reaction(BARS, utc(2026, 10, 29, 12, 0))           # 8:00 ET: that day
        self.assertEqual(pre['day'], '2026-10-29')
        self.assertAlmostEqual(pre['close'], 0.10)
        self.assertAlmostEqual(pre['high'], 0.20)
        self.assertAlmostEqual(pre['next'], 0.05)
        after = C.reaction(BARS, utc(2026, 10, 29, 21, 0))         # 17:00 ET: the next session
        self.assertEqual(after['day'], '2026-10-30')
        weekend = C.reaction(BARS, utc(2026, 10, 31, 15, 0))       # Saturday: Monday
        self.assertEqual((weekend['day'], weekend['next']), ('2026-11-02', None))
        self.assertIsNone(C.reaction(BARS, utc(2026, 10, 27, 15, 0)))   # no close before it
        self.assertIsNone(C.reaction(BARS, utc(2026, 11, 3, 15, 0)))    # not traded yet

    def test_hits(self):
        m = {'close': 0.02, 'high': 0.16, 'low': -0.01}
        self.assertTrue(C.hit('explode', m))
        self.assertTrue(C.hit('up_lot', m))
        self.assertTrue(C.hit('up_little', m))
        self.assertFalse(C.hit('down_little', m))
        self.assertFalse(C.hit('up_lot', {'close': -0.01, 'high': 0.08, 'low': -0.02}))   # faded: not a hit
        self.assertTrue(C.hit('down_lot', {'close': -0.03, 'high': 0.0, 'low': -0.06}))
        self.assertFalse(C.hit('dumped', {'close': -0.03, 'high': 0.0, 'low': -0.06}))


class CalibrateTest(unittest.TestCase):
    def test_calibrate(self):
        d = temp_data()
        rows = []
        for k in range(25):                 # a rule right 20 times in 25 (pre-market items, the 10/29 +10% day)
            sym = f"U{k}"
            rows.append(item(k, sym, 'up_little', 'beat', '2026-10-29T12:00:00Z', conf=0.6))
        rows.append(item(99, 'MENT', 'up_lot', 'surge', '2026-10-29T12:00:00Z', subjects=[]))     # mentioned only
        write_store(d, '2026-10-29', rows)
        bars = {f"U{k}": BARS if k < 20 else [(b[0], b[1], b[2], b[3], b[4] if b[0] != '2026-10-29' else 9.5)
                                               for b in BARS] for k in range(25)}
        cache = FakeCache(bars)
        doc = C.calibrate(d, days=10, cache=cache, today='2026-11-03')
        self.assertNotIn('MENT', cache.asked[0])
        self.assertEqual(doc['measured'], 25)
        r = doc['rules']['beat']
        self.assertEqual((r['n'], r['hit']), (25, 0.8))
        self.assertAlmostEqual(r['conf_cal'], (20 + 0.6 * 10) / 35, places=3)
        self.assertEqual(doc['ratings']['up_little']['n'], 25)
        self.assertTrue(os.path.exists(os.path.join(d, 'news', 'calibration', 'report.txt')))
        self.assertEqual(C.calibrated_conf(d), {'beat': round((20 + 6) / 35, 3)})
        few = C.calibrate(d, days=10, cache=cache, today='2026-11-03', min_n=30, write=False)
        self.assertIsNone(few['rules']['beat']['conf_cal'])
        self.assertIn('beat', C.report(doc))

    def test_bounded_and_locked(self):
        import fcntl
        d = temp_data()
        write_store(d, '2026-10-29', [item(k, f"S{k % 3}", 'up_little', 'beat', '2026-10-29T12:00:00Z') for k in range(7)])
        cache = FakeCache({'S0': BARS, 'S1': BARS, 'S2': BARS})
        doc = C.calibrate(d, days=10, cache=cache, today='2026-11-03', max_symbols=2, write=False)
        self.assertEqual(cache.asked[0], ['S0', 'S1'])                  # the most named first (S0: 3, S1: 2, S2: 2)
        self.assertEqual(doc['measured'], 5)
        os.makedirs(os.path.join(d, 'news', 'calibration'), exist_ok=True)
        with open(os.path.join(d, 'news', 'calibration', 'calibrate.lock'), 'w') as held:
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with self.assertRaises(C.CalibrateBusy):
                C.calibrate(d, days=10, cache=cache, today='2026-11-03')
        seen = []

        def fetch(symbols, start, end, deadline=None):
            seen.append(deadline)
            return {}
        C.DailyCache(d, fetch=fetch, today='2026-11-03', deadline=123.0).get(['S9'], '2026-10-20')
        self.assertEqual(seen, [123.0])

    def test_hot_list_uses_it_only_when_on(self):
        d = temp_data()
        os.makedirs(os.path.join(d, 'news', 'calibration'))
        with open(os.path.join(d, 'news', 'calibration', 'calibration.json'), 'w') as h:
            json.dump({'rules': {'surge': {'conf_cal': 0.3}}}, h)
        now = datetime.datetime(2026, 10, 30, 14, 0, tzinfo=datetime.timezone.utc)
        it = {'id': 'x1', 'symbols': ['RUNC'], 'subjects': ['RUNC'], 'title': 'Runco surges 40%', 'rating': 'up_lot',
              'rating_rule': 'surge', 'rating_conf': 0.6, 'time': '2026-10-30T13:50:00Z',
              'fetched': '2026-10-30T13:55:00Z'}
        off = H.HotList(d, settings={**H.DEFAULTS, 'calibrated_conf': False}, clock=lambda: now)
        self.assertTrue(H.DEFAULTS['calibrated_conf'])                 # on by default (design rule 2026-10-31)
        self.assertIsNotNone(off.qualify(it, 'RUNC', now)[0])
        on = H.HotList(d, settings={**H.DEFAULTS, 'calibrated_conf': True}, clock=lambda: now)
        entry, why = on.qualify(it, 'RUNC', now)
        self.assertIsNone(entry)
        self.assertIn('confidence 0.3', why)
        self.assertEqual(C.calibrated_conf(temp_data()), {})       # no file: nothing


if __name__ == '__main__':
    unittest.main()
