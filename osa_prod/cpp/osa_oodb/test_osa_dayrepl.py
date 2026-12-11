#!/usr/bin/env python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""test_osa_dayrepl.py - the day-organized databases on the gxObjRepl replication root (osa_dayrepl.h): the
forecast database (osa_forecast_db) and the learning database (osa_learn_db).

  python3 cpp/osa_oodb/test_osa_dayrepl.py      (cpp/bin built from this tree: osa_forecast_db, osa_learn_db)

Real days are COPIED (read only) from ~/osa_data/var into a scratch folder ($OSA_DAYREPL_SOURCE overrides the
source data root); nothing is written outside the scratch folder. For each database: --repl-send sends nothing
unless flags/replicate lists it and objrepl.conf names the copy; a copy node (--repl-copy) on 127.0.0.1 imports
each sent day and its export is the primary's byte for byte (--repl-check); a second send sends only what changed
(a day added). Port $OSA_DAYREPL_TEST_PORT (default 27351, 27352).
"""
import json
import os
import shutil
import subprocess
import tempfile
import sys
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
BIN = HERE.parents[0] / 'bin'
CERTS = HERE.parents[0] / '3plibs' / 'datareel' / 'utils' / 'objrepl' / 'objrepl_certs.sh'
SRC = Path(os.environ.get('OSA_DAYREPL_SOURCE', os.path.expanduser('~/osa_data'))) / 'var'
PORT = int(os.environ.get('OSA_DAYREPL_TEST_PORT', '27351'))

DBS = {   # name: (program, store under var, flag folder)
    'forecast': ('osa_forecast_db', 'osa_forecast/oodb', 'db/forecast'),
    'learning': ('osa_learn_db', 'osa_learn_db/oodb', 'db/learning'),
}


def source_days(store, n=3):
    days = sorted(str(p.relative_to(store)) for p in store.glob('????/??/??') if (p / 'commit.bin').exists())
    return days[-(n + 1):-1]        # closed days only (not the newest, which a writer may still change)


class DayReplTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.procs = []

    def tearDown(self):
        if getattr(self, 'hub', None):
            self.hub.stop()
        for p in self.procs:
            if p.poll() is None:
                p.terminate()
                p.wait(30)
        shutil.rmtree(self.tmp)

    def opts(self, name):
        prog = DBS[name][0]
        if prog == 'osa_forecast_db':
            return ['--data', str(self.tmp / 'data'), '--var', str(self.tmp / 'data' / 'var')]
        return ['--data', str(self.tmp / 'data'), '--out', str(self.tmp / 'data' / 'var' / DBS[name][1])]

    def run_bin(self, name, *args):
        return subprocess.run([str(BIN / DBS[name][0]), *args, *self.opts(name)], capture_output=True, text=True,
                              timeout=300, env=dict(os.environ, OSA_DATA=str(self.tmp / 'data')))

    def copy_day(self, name, day):
        src = SRC / DBS[name][1] / day
        dst = self.tmp / 'data' / 'var' / DBS[name][1] / day
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(src, dst, ignore=shutil.ignore_patterns('*.lock'))

    def roots(self, name, port):
        """11/19/2026: one gxObjRepl node per host (osa_repl_hub): spool -> hubs -> --repl-apply-spool."""
        import repl_hub_testlib as HUB
        self.hub = HUB.Hub(self, self.tmp, self.tmp / 'data', [DBS[name][2].split('/')[1]], port)
        self.hub.start()
        return self.hub.apply(DBS[name][0], DBS[name][2].split('/')[1], self.tmp / f'{name}_copy', '--apply-secs', '1',
                              *self.opts(name))

    def wait_equal(self, name, day, secs=60):
        last = ''
        for _ in range(secs * 5):
            r = self.run_bin(name, '--repl-check', day, '--into', str(self.tmp / f'{name}_copy'))
            last = r.stdout + r.stderr
            if r.returncode == 0:
                return json.loads(r.stdout)
            time.sleep(0.2)
        self.fail(f'{name} {day}: the copy never matched: {last}')

    def one(self, name, port):
        store = SRC / DBS[name][1]
        days = source_days(store)
        if len(days) < 2:
            self.fail(f'{store} has fewer than 2 closed days to copy (set OSA_DAYREPL_SOURCE)')
        dash = [d.replace('/', '-') for d in days]
        for d in days[:-1]:
            self.copy_day(name, d)
        r = self.run_bin(name, '--repl-send')                  # not listed yet: nothing sent, no failure
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse((self.tmp / 'data' / 'db' / 'objrepl' / 'spool').exists())
        self.roots(name, port)
        r = self.run_bin(name, '--repl-send')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(f'{len(days) - 1} day(s) sent', r.stdout)
        for d in dash[:-1]:
            j = self.wait_equal(name, d)
            self.assertTrue(j['equal'] and j['primary'] > 100, j)
        r = self.run_bin(name, '--repl-send')                  # nothing changed
        self.assertIn('0 day(s) sent', r.stdout)
        self.copy_day(name, days[-1])                          # a new day: only it goes
        r = self.run_bin(name, '--repl-send')
        self.assertIn('1 day(s) sent', r.stdout)
        self.wait_equal(name, dash[-1])

    def test_forecast(self):
        self.one('forecast', PORT)
        # forecast/cone/v1: every cone went as a "cones" object with its vector; the copy's own index finds a cone
        # itself first, and the vector is the one the database computes
        self.hub.stop()
        r = self.run_bin('forecast', '--query', '--kind', 'forecast', '--limit', '3')
        self.assertEqual(r.returncode, 0, r.stderr)
        ids = [json.loads(x)['id'] for x in r.stdout.splitlines()][:3]
        self.assertTrue(ids)
        for cid in ids:
            r = self.run_bin('forecast', '--cone-vector', cid)
            self.assertEqual(r.returncode, 0, r.stderr)
            v = json.loads(r.stdout)['vector']
            self.assertEqual(len(v), 56)
            self.assertEqual(sum(v[51:54]), 1.0, 'one session slot')
            r = subprocess.run([str(BIN / 'osa_forecast_db'), '--repl-similar-cone', cid, '--repl-root',
                                str(self.tmp / 'hubcopyroot'), '--repl-conf', str(self.tmp / 'hubcopy.conf'), '--k', '5'],
                               capture_output=True, text=True, timeout=60)
            self.assertEqual(r.returncode, 0, r.stderr)
            hits = [json.loads(x) for x in r.stdout.splitlines()]
            self.assertEqual(len(hits), 5)
            self.assertEqual(hits[0]['distance'], 0.0, hits)
            self.assertIn(cid, [h['id'] for h in hits if h['distance'] == 0.0])
        # a send with nothing changed puts no cone again
        r = self.run_bin('forecast', '--repl-send')
        self.assertIn('0 day(s) sent', r.stdout)

    def test_learning(self):
        self.one('learning', PORT + 1)
        # learning/day/v1 inside each day object: the copy's own vector index finds a day itself first
        self.hub.stop()
        days = sorted(json.load(open(self.tmp / 'learning_copy' / 'repl_applied.json')))
        r = subprocess.run([str(BIN / 'osa_learn_db'), '--repl-similar', days[0], '--repl-root',
                            str(self.tmp / 'hubcopyroot'), '--repl-conf', str(self.tmp / 'hubcopy.conf'),
                            '--k', str(len(days))], capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        hits = [json.loads(x) for x in r.stdout.splitlines()]
        self.assertEqual(len(hits), len(days))
        self.assertEqual((hits[0]['day'], hits[0]['distance']), (days[0], 0.0))
        self.assertEqual(sorted(h['day'] for h in hits), days)


if __name__ == '__main__':
    unittest.main()
