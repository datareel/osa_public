# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Offline tests of the outcome labels (osa_sip/outcome_labels.py): python3 -m unittest tests.test_outcome_labels
"""
import datetime
import json
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE.parent.parent / 'osa_news'))

from osa_sip import outcome_labels as L  # noqa: E402

DAY = datetime.date(2026, 11, 2)       # a Monday


def bar(day, hh, mm, h, l, c):
    """A 1 minute bar at hh:mm ET (EST: UTC-5 in November)."""
    t = datetime.datetime.combine(day, datetime.time(hh, mm)) + datetime.timedelta(hours=5)
    return {'t': t.strftime('%Y-%m-%dT%H:%M:%SZ'), 'h': h, 'l': l, 'c': c}


class LabelTests(unittest.TestCase):
    def test_next_session_mapping(self):
        self.assertEqual(L.next_session(DAY, 'pre'), (DAY, 'regular'))
        self.assertEqual(L.next_session(DAY, 'regular'), (DAY, 'post'))
        fri = datetime.date(2026, 10, 30)
        self.assertEqual(L.next_session(fri, 'post'), (DAY, 'pre'))           # Friday after hours -> Monday 4:00

    def test_up3_before_dn5_order(self):
        up_first = [bar(DAY, 9, 30, 10.0, 9.9, 10.0), bar(DAY, 9, 31, 10.4, 10.0, 10.3), bar(DAY, 9, 32, 10.3, 9.4, 9.5)]
        lab = L.label(10.0, 10.0, up_first)
        self.assertIs(lab['up3_before_dn5'], True)
        self.assertEqual(lab['first_touch_min'], 1.0)
        self.assertEqual((lab['max_up_pct'], lab['max_down_pct'], lab['close_to_close_pct']), (4.0, -6.0, -5.0))
        dn_first = [bar(DAY, 9, 30, 10.0, 9.4, 9.5), bar(DAY, 9, 31, 10.5, 9.5, 10.4)]
        self.assertIs(L.label(10.0, 10.0, dn_first)['up3_before_dn5'], False)
        self.assertIsNone(L.label(10.0, 10.0, [bar(DAY, 9, 30, 10.1, 9.9, 10.0)])['up3_before_dn5'])


class RunTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data = Path(self.tmp.name)
        for side, stem in (('gainers', 'alpaca_gainers'), ('losers', 'alpaca_losers')):
            for session, price in (('pre', 10.0), ('post', 20.0)):
                p = self.data / 'screeners' / 'sip' / side / 'history' / str(DAY) / f'{stem}_{session}.json'
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(json.dumps({'rows': [{'Ticker': 'AAA', 'Price': price, 'Change': 0.3, 'Rank': 1}]}))
        self.calls = []

    def tearDown(self):
        self.tmp.cleanup()

    def fetch(self, symbols, start, end):
        self.calls.append((tuple(symbols), start, end))
        return {'AAA': [bar(DAY, 9, 0, 10, 10, 10), bar(DAY, 9, 45, 10.5, 10.0, 10.4), bar(DAY, 10, 0, 10.4, 9.0, 9.2)]}

    def test_labels_finished_sessions_and_leaves_the_rest(self):
        at = datetime.datetime.combine(DAY, datetime.time(20, 12))
        c = L.run_day(self.data, DAY, at, fetch=self.fetch)
        self.assertEqual((c['labelled'], c['waiting']), (2, 2))               # pre labelled; post waits for Tuesday
        lines = [json.loads(x) for x in (self.data / 'screeners/sip/labels' / f'{DAY}.jsonl').read_text().splitlines()]
        self.assertEqual({(r['side'], r['session'], r['next_session']) for r in lines},
                         {('gainers', 'pre', 'regular'), ('losers', 'pre', 'regular')})
        self.assertTrue(all(r['up3_before_dn5'] is True and r['ref_price'] == 10.0 for r in lines))
        self.assertEqual(len(self.calls), 1)                                  # one batched request a session
        again = L.run_day(self.data, DAY, at, fetch=self.fetch)               # idempotent
        self.assertEqual((again['labelled'], again['done_before']), (0, 2))
        tue = datetime.datetime.combine(DAY + datetime.timedelta(days=1), datetime.time(9, 31))
        later = L.run_day(self.data, DAY, tue, fetch=self.fetch)              # Tuesday's pre-market is done
        self.assertEqual(later['labelled'], 2)
        self.assertEqual(len((self.data / 'screeners/sip/labels' / f'{DAY}.jsonl').read_text().splitlines()), 4)

    def test_snapshot_fallback_only_for_its_own_day_and_session(self):
        base = self.data / 'screeners' / 'sip' / 'gainers'
        (base / 'alpaca_gainers.json').write_text(json.dumps({'local': f'{DAY}T11:00:00', 'phase': 'regular',
                                                              'rows': [{'Ticker': 'BBB', 'Price': 5}]}))
        self.assertEqual([r['Ticker'] for r in L.records(self.data, DAY, 'regular', 'gainers')], ['BBB'])
        self.assertEqual(L.records(self.data, DAY + datetime.timedelta(days=1), 'regular', 'gainers'), [])


if __name__ == '__main__':
    unittest.main()
