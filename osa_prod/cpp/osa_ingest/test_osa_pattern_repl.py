#!/usr/bin/env python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""test_osa_pattern_repl.py - the pattern database (osa_pattern_ingest) on the gxObjRepl replication root.

  python3 cpp/osa_ingest/test_osa_pattern_repl.py     (cpp/bin built from this tree: osa_pattern_ingest)

A copy node (osa_pattern_ingest --repl-copy) on 127.0.0.1 appends the store's records in seq order to its own store
(keys made from each line): the same records byte for byte and a sound copy (--repl-check), after a first pass,
after new days, and after --rebuild; --repl-fill sends a store written before the root existed. The fixtures come
from the dev Python pattern job (test_osa_pattern_ingest.py). Port $OSA_PAT_REPL_TEST_PORT (default 27341).
"""
import datetime
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import test_osa_pattern_ingest as M     # noqa: E402
sys.path.insert(0, str(HERE.parents[0] / 'osa_oodb'))
import repl_hub_testlib as HUB         # noqa: E402

PORT = os.environ.get('OSA_PAT_REPL_TEST_PORT', '27341')
CERTS = HERE.parents[0] / '3plibs' / 'datareel' / 'utils' / 'objrepl' / 'objrepl_certs.sh'


class PatternReplTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.pat = self.tmp / 'patterns'
        self.data = self.tmp / 'data'
        self.var = self.data / 'var'
        self.env = dict(os.environ, OSA_DATA=str(self.data), OSA_PATTERNS_DIR=str(self.pat))
        self.env.pop('OSAdb', None); self.env.pop('OSAvar', None)
        os.environ['OSA_PATTERNS_DIR'] = str(self.pat)
        M.store.write_catalog()
        self.day(0, datetime.date(2026, 10, 20))
        self.procs = []

    def tearDown(self):
        if getattr(self, 'hub', None):
            self.hub.stop()
        for p in self.procs:
            if p.poll() is None:
                p.terminate()
                p.wait(30)
        os.environ.pop('OSA_PATTERNS_DIR', None)
        subprocess.run(['rm', '-rf', str(self.tmp)])

    def day(self, k, day):
        minute = {t: M.synth(10 * k + j, f'{day - datetime.timedelta(days=1)} 20:00') for j, t in enumerate(('AAA', 'BBB'))}
        M.collect.collect_day(day, {'AAA': 'list', 'BBB': 'gainers'}, daily={}, minute=minute,
                              now=datetime.datetime(2026, 10, 25), with_baseline=False)

    def run_bin(self, *args):
        return subprocess.run([str(M.BIN), '--patterns', str(self.pat), '--var', str(self.var), '--no-publish', *args],
                              capture_output=True, text=True, timeout=300, env=self.env)

    def replicate(self):
        """11/19/2026: one gxObjRepl node per host (osa_repl_hub): spool -> hubs -> --repl-apply-spool."""
        (self.data / 'flags').mkdir(parents=True, exist_ok=True)
        (self.data / 'flags' / 'replicate').write_text('db/patterns\n')
        self.hub = HUB.Hub(self, self.tmp, self.data, ['patterns'], int(PORT))
        self.hub.start()
        a = subprocess.Popen([str(M.BIN), '--repl-apply-spool', str(self.tmp / 'in' / 'patterns'), '--into',
                              str(self.tmp / 'copystore'), '--apply-secs', '1'], stdout=subprocess.DEVNULL,
                             stderr=subprocess.PIPE, text=True, env=self.env)
        self.hub.procs.append(a)
        self.procs.append(a)

    def wait_equal(self, secs=30):
        last = ''
        for _ in range(secs * 5):
            r = self.run_bin('--repl-check', '--into', str(self.tmp / 'copystore'))
            last = r.stdout + r.stderr
            if r.returncode == 0:
                return json.loads(r.stdout)
            time.sleep(0.2)
        err = ''
        for p in self.procs:
            p.terminate()
            err += p.communicate(timeout=30)[1][-3000:]
        self.fail('the copy never matched: ' + last + '\ncopy stderr:\n' + err)

    def test_repl_copy_after_passes_and_a_rebuild(self):
        self.replicate()
        r = self.run_bin('--once')
        self.assertEqual(r.returncode, 0, r.stderr)
        j = self.wait_equal()
        self.assertTrue(j['equal'] and j['primary'] > 100, j)
        self.day(1, datetime.date(2026, 10, 21))
        r = self.run_bin('--once')
        self.assertEqual(r.returncode, 0, r.stderr)
        j2 = self.wait_equal()
        self.assertGreater(j2['primary'], j['primary'])
        r = self.run_bin('--rebuild')
        self.assertEqual(r.returncode, 0, r.stderr)
        j3 = self.wait_equal()
        self.assertEqual(j3['primary'], j2['primary'])
        # the detections carry patterns/setup/v1: the copy's own vector index finds a detection itself first
        self.hub.stop()
        found = None
        for seq in range(1, 2000):
            r = self.run_bin('--repl-similar', str(seq), '--repl-root', str(self.tmp / 'hubcopyroot'), '--repl-conf',
                             str(self.tmp / 'hubcopy.conf'), '--k', '5')
            if r.returncode == 0:
                found = (seq, [json.loads(x) for x in r.stdout.splitlines()])
                break
        self.assertIsNotNone(found, 'no detection with a vector in the copy')
        seq, hits = found
        self.assertEqual(len(hits), 5)
        self.assertEqual(hits[0]['distance'], 0.0)
        self.assertTrue(any(h['seq'] == seq for h in hits if h['distance'] == 0.0), hits)
        self.assertTrue(all(hits[i]['distance'] <= hits[i + 1]['distance'] for i in range(4)), hits)

    def test_repl_fill_sends_an_existing_store(self):
        r = self.run_bin('--once')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.replicate()
        r = self.run_bin('--repl-fill')
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        j = self.wait_equal()
        self.assertTrue(j['equal'] and j['primary'] > 100, j)

    def test_repl_kill_between_commit_and_send_leaves_no_gap(self):
        """11/24/2026 (the osa_ingest 11/23 gap): a writer SIGKILLed between a batch's journal commit and its send
        (OSA_PATTERN_INGEST_KILL_AFTER_COMMIT) left the batch durable and never spooled. The next open sends the
        records past the root's mark (the mark keeps its first fingerprint): the copy ends equal, never made again."""
        self.replicate()
        r = self.run_bin('--once')
        self.assertEqual(r.returncode, 0, r.stderr)
        j = self.wait_equal()
        self.day(1, datetime.date(2026, 10, 21))
        env = dict(self.env, OSA_PATTERN_INGEST_KILL_AFTER_COMMIT='1')
        r = subprocess.run([str(M.BIN), '--patterns', str(self.pat), '--var', str(self.var), '--no-publish', '--once'],
                           capture_output=True, text=True, timeout=300, env=env)
        self.assertEqual(r.returncode, -9, 'killed right after the journal commit: ' + r.stderr)
        mark = self.tmp / 'data' / 'db' / 'objrepl' / 'spool' / 'patterns' / 'marks' / '1'
        self.assertEqual(int.from_bytes(mark.read_bytes()[8:16], 'little'), j['primary'], 'the mark is the first pass')
        self.day(2, datetime.date(2026, 10, 22))                    # the next batch goes out past the lost one
        r = self.run_bin('--once')
        self.assertEqual(r.returncode, 0, r.stderr)
        j2 = self.wait_equal()
        self.assertTrue(j2['equal'] and j2['primary'] > j['primary'], j2)
        self.assertIn('committed but never sent', r.stderr)
        a = self.procs[0]
        a.terminate()
        err = a.communicate(timeout=30)[1]
        self.hub.procs.remove(a)                  # its stderr is read here (the hub's stop reads the others)
        self.assertNotIn('made again', err)
        self.assertNotIn('waits past a gap', err)

    def test_repl_kill_before_the_first_send_sends_the_store_whole(self):
        """The first batch killed before its send: no mark at all. The next open sends the store whole."""
        self.replicate()
        env = dict(self.env, OSA_PATTERN_INGEST_KILL_AFTER_COMMIT='1')
        r = subprocess.run([str(M.BIN), '--patterns', str(self.pat), '--var', str(self.var), '--no-publish', '--once'],
                           capture_output=True, text=True, timeout=300, env=env)
        self.assertEqual(r.returncode, -9, r.stderr)
        r = self.run_bin('--once')
        self.assertEqual(r.returncode, 0, r.stderr)
        j = self.wait_equal()
        self.assertTrue(j['equal'] and j['primary'] > 100, j)
        self.assertIn('no mark in the replication root', r.stderr)


if __name__ == '__main__':
    unittest.main()
