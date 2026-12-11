# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""feed_health.py: the fast gainers pass and Finviz profile rows (proc_check and osa_ctl show them)."""

import datetime
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from osa_sip import feed_health as fh  # noqa: E402


def at(h, m):
    return datetime.datetime(2026, 11, 9, h, m).timestamp()


def iso(ts):
    return datetime.datetime.fromtimestamp(ts).astimezone(datetime.timezone.utc).isoformat(timespec='seconds')


class FastGainers(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def state(self, **doc):
        with open(os.path.join(self.dir, 'state.json'), 'w') as h:
            json.dump(doc, h)

    def test_rows(self):
        self.assertEqual(fh.fast_gainers_rows(self.dir, at(4, 10))[0][0], 'INFO')      # the first 15 min
        self.assertEqual(fh.fast_gainers_rows(self.dir, at(4, 20))[0][0], 'FAIL')      # never succeeded
        self.state(at=iso(at(10, 0)), last_ok=iso(at(10, 0)), ok=True)
        self.assertEqual(fh.fast_gainers_rows(self.dir, at(10, 14))[0][0], 'PASS')
        self.state(at=iso(at(10, 20)), last_ok=iso(at(10, 0)), ok=False, error='scan failed')
        level, name, detail = fh.fast_gainers_rows(self.dir, at(10, 20))[0]
        self.assertEqual(level, 'FAIL')
        self.assertIn('scan failed', detail)
        self.assertEqual(fh.fast_gainers_rows(self.dir, at(20, 30))[0][0], 'INFO')     # outside 04:00-20:00
        self.assertEqual(fh.fast_gainers_rows(self.dir, at(10, 20), active=False)[0][0], 'INFO')
        self.assertEqual(fh.fast_gainers_rows(self.dir, at(10, 20), enabled=False)[0][0], 'INFO')


class FastGainersSipCadence(unittest.TestCase):
    """09:41 / 16:08 11/09: FAIL "no success since 09:25" while the 5 minute SIP cadence ran: both managers'
    FastGainersJob.due() skip the pass within every_min of a run start, so the runs cover the gap."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.sip = self.tmp.name
        self.fg = os.path.join(self.sip, 'fast_gainers')
        os.makedirs(self.fg)
        with open(os.path.join(self.fg, 'state.json'), 'w') as h:
            json.dump({'at': iso(at(9, 25)), 'last_ok': iso(at(9, 25)), 'ok': True}, h)

    def tearDown(self):
        self.tmp.cleanup()

    def sip_state(self, **doc):
        with open(os.path.join(self.sip, 'state.json'), 'w') as h:
            json.dump(doc, h)

    def history(self, *docs):
        with open(os.path.join(self.sip, 'history.jsonl'), 'w') as h:
            for d in docs:
                h.write(json.dumps(d) + '\n')

    def test_cadence_covers_the_gap(self):
        self.sip_state(run=None, last={'start': at(9, 40), 'end': at(9, 42), 'result': 'ok'}, updated=at(9, 41))
        level, name, _ = fh.fast_gainers_rows(self.fg, at(9, 41))[0]
        self.assertEqual(level, 'PASS', name)
        self.assertIn('SIP run', name)

    def test_running_run_covers(self):
        # a long run in progress (started 20 min ago); the state is fresh
        self.sip_state(run={'start': at(9, 30), 'pid': 1}, last={'start': at(9, 25), 'result': 'ok'},
                       updated=at(9, 50))
        self.assertEqual(fh.fast_gainers_rows(self.fg, at(9, 50))[0][0], 'PASS')

    def test_real_stall_fails(self):
        # no fast gainers success and no SIP run for over 15 min
        self.sip_state(run=None, last={'start': at(9, 30), 'result': 'ok'}, updated=at(10, 0))
        level, name, _ = fh.fast_gainers_rows(self.fg, at(10, 0))[0]
        self.assertEqual(level, 'FAIL', name)
        # a stale "run" (manager stopped writing state) does not keep it covered
        self.sip_state(run={'start': at(9, 30), 'pid': 1}, updated=at(9, 35))
        self.assertEqual(fh.fast_gainers_rows(self.fg, at(10, 0))[0][0], 'FAIL')

    def test_failed_runs_do_not_cover(self):
        # the last run failed: history's last OK run (09:30) is too old
        self.sip_state(run=None, last={'start': at(9, 55), 'result': 'failed'}, updated=at(10, 0))
        self.history({'start': at(9, 30), 'result': 'ok'}, {'start': at(9, 55), 'result': 'failed'})
        self.assertEqual(fh.fast_gainers_rows(self.fg, at(10, 0))[0][0], 'FAIL')
        self.history({'start': at(9, 50), 'result': 'ok'}, {'start': at(9, 55), 'result': 'failed'})
        self.assertEqual(fh.fast_gainers_rows(self.fg, at(10, 0))[0][0], 'PASS')

    def test_explicit_sip_dir(self):
        other = os.path.join(self.sip, 'elsewhere')
        os.makedirs(other)
        with open(os.path.join(other, 'state.json'), 'w') as h:
            json.dump({'last': {'start': at(9, 58), 'result': 'ok'}}, h)
        self.assertEqual(fh.fast_gainers_rows(self.fg, at(10, 0), sip_dir=other)[0][0], 'PASS')
        self.assertEqual(fh.fast_gainers_rows(self.fg, at(10, 0))[0][0], 'FAIL')


class Profile(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name
        os.makedirs(os.path.join(self.root, 'var', 'osa_sip_run_cpp'))
        os.makedirs(os.path.join(self.root, 'var', 'stock_market_data'))

    def tearDown(self):
        self.tmp.cleanup()

    def test_state_rows(self):
        self.assertEqual(fh.profile_rows(self.root, at(10, 0))[0][0], 'INFO')
        p = os.path.join(self.root, 'var', 'osa_sip_run_cpp', 'profile_state.json')
        for doc, want in (({'ok': True, 'kind': 'wide', 'wide_on': True, 'rows': 11759,
                            'tries': [{'kind': 'wide', 'rows': 11759}]}, 'PASS'),
                          ({'ok': True, 'kind': 'narrow', 'wide_on': True, 'rows': 6826,
                            'tries': [{'kind': 'wide', 'rows': 0}, {'kind': 'narrow', 'rows': 6826}]}, 'WARN'),
                          ({'ok': False, 'kind': 'narrow', 'wide_on': True, 'rows': 0,
                            'tries': [{'kind': 'wide', 'rows': 0}, {'kind': 'narrow', 'rows': 0}]}, 'FAIL')):
            with open(p, 'w') as h:
                json.dump({**doc, 'at': at(9, 0)}, h)
            self.assertEqual(fh.profile_rows(self.root, at(10, 0))[0][0], want, doc)

    def test_newest_table_without_state(self):
        d = os.path.join(self.root, 'var', 'stock_market_data')
        with open(os.path.join(d, 'finvizelite_profile_stock_table_20261109_090000_1793000000.csv'), 'w') as h:
            h.write('Ticker\n' + ''.join(f"T{i}\n" for i in range(12)))
        self.assertEqual(fh.profile_rows(self.root, at(10, 0), min_rows=10)[0][0], 'PASS')
        self.assertEqual(fh.profile_rows(self.root, at(10, 0), min_rows=20)[0][0], 'FAIL')


if __name__ == '__main__':
    unittest.main()
