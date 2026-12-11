#!/usr/bin/env python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""test_osa_realtime_repl.py - the realtime object database (osa_ingest) on the gxObjRepl replication root
(osa_realtime_repl.h, cpp/osa_oodb/osa_objrepl.h).

  python3 cpp/osa_ingest/test_osa_realtime_repl.py     (cpp/bin built from this tree: osa_ingest)

The writer fills db/objrepl/realtime only when flags/replicate lists db/realtime and objrepl.conf names the copy; a
copy node (osa_ingest --repl-copy) on 127.0.0.1 appends each new record to its own day store: the same records,
byte for byte, and sound indexes (--repl-check), while following and after a --rebuild renumbers the day;
--repl-fill sends a day that was written before the root existed. Certificates from DataReel's objrepl_certs.sh.
Port $OSA_RT_REPL_TEST_PORT (default 27331).
"""
import json
import os
import subprocess
import sys
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import test_osa_ingest as M             # noqa: E402
sys.path.insert(0, str(HERE.parents[0] / 'osa_oodb'))
import repl_hub_testlib as HUB         # noqa: E402

DAY = M.DAY
PORT = os.environ.get('OSA_RT_REPL_TEST_PORT', '27331')
CERTS = HERE.parents[0] / '3plibs' / 'datareel' / 'utils' / 'objrepl' / 'objrepl_certs.sh'


class RealtimeReplTest(M.IngestTest):
    # 11/19/2026: one gxObjRepl node per host (osa_repl_hub): the writer fills its OUT spool, the hubs carry it,
    # the apply (--repl-apply-spool) builds the copy
    def root(self):
        return Path(self.data) / 'db' / 'objrepl' / 'spool' / 'realtime'

    def replicate(self, conf=True):
        flags = Path(self.data) / 'flags'
        flags.mkdir(parents=True, exist_ok=True)
        (flags / 'replicate').write_text('db/realtime\n')
        if conf:
            self.hub = HUB.Hub(self, self.tmp, self.data, ['realtime'], int(PORT))

    def into(self):
        return str(Path(self.tmp) / 'copy_realtime')

    def start_copy(self):
        self.hub.start()
        a = self.hub.apply('osa_ingest', 'realtime', self.into(), '--apply-secs', '1')
        return a

    def tearDown(self):
        if getattr(self, 'hub', None):
            self.hub.stop()
        super().tearDown()

    def check(self):
        return subprocess.run([str(M.BIN), '--repl-check', DAY, '--into', self.into(), '--data', self.data, '--var',
                               self.var], capture_output=True, text=True, timeout=120)

    def wait_equal(self, want=None, secs=60):
        last = ''
        for _ in range(secs * 5):
            r = self.check()
            last = r.stdout + r.stderr
            if r.returncode == 0:
                j = json.loads(r.stdout)
                if want is None or j['primary'] == want:
                    return j
            time.sleep(0.2)
        self.fail('the copy never matched: ' + last)

    def test_repl_no_root_unless_listed_with_a_copy(self):
        self.write([M.item(k, ['A']) for k in range(5)])
        self.assertEqual(self.run_bin('--once').returncode, 0)
        self.assertFalse(self.root().exists())
        self.replicate(conf=False)                 # listed, but no objrepl.conf naming the copy
        self.write([M.item(10 + k, ['A']) for k in range(5)])
        r = self.run_bin('--once')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(self.root().exists(), 'no hub set up: nothing is spooled')
        self.assertEqual(len(self.dump()), 10)

    def test_repl_copy_follows_and_survives_a_rebuild(self):
        self.replicate()
        copy = self.start_copy()
        self.write([M.item(k, [f"T{k % 5}", 'MENT'], rating=('up_lot', 'down_lot')[k % 2]) for k in range(40)])
        self.assertEqual(self.run_bin('--once').returncode, 0)
        j = self.wait_equal(40)
        self.assertTrue(j['equal'] and j['copy_sound'] is True, j)
        # following: lines arrive while the writer runs
        w = subprocess.Popen(self.argv('--follow'), stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
        self.procs.append(w)
        time.sleep(1.5)
        for k in range(3):
            self.write([M.item(100 + 10 * k + i, ['F']) for i in range(10)])
            time.sleep(0.5)
        self.wait_equal(70)
        self._stop(w)
        # a rebuild renumbers the day from its files (here a line was removed first): the copy makes it again
        with open(self.store) as h:
            lines = h.readlines()
        with open(self.store, 'w') as h:
            h.writelines(lines[1:])
        r = self.run_bin('--rebuild', DAY)
        self.assertEqual(r.returncode, 0, r.stderr)
        j = self.wait_equal(69)
        self.assertTrue(j['equal'], j)
        # a rebuild that keeps the first record the same (the last line removed): seen by the mark's salt
        with open(self.store) as h:
            lines = h.readlines()
        with open(self.store, 'w') as h:
            h.writelines(lines[:-1])
        self.assertEqual(self.run_bin('--rebuild', DAY).returncode, 0)
        j = self.wait_equal(68)
        self.assertTrue(j['equal'], j)
        # the copy's queries through its own indexes are the primary's
        a = subprocess.run([str(M.BIN), '--dump', DAY, '--ticker', 'T3', '--data', self.data, '--var', self.var],
                           capture_output=True, text=True).stdout
        cvar = Path(self.tmp) / 'cvar'
        (cvar / 'osa_monitor').mkdir(parents=True, exist_ok=True)
        os.symlink(self.into(), cvar / 'osa_monitor' / 'realtime')
        b = subprocess.run([str(M.BIN), '--dump', DAY, '--ticker', 'T3', '--data', self.data, '--var', str(cvar)],
                           capture_output=True, text=True).stdout
        self.assertEqual(a, b)
        self.assertTrue(a.strip())
        self._stop(copy)

    def test_repl_fill_sends_an_older_day(self):
        self.write([M.item(k, ['A', 'B']) for k in range(25)])
        self.assertEqual(self.run_bin('--once').returncode, 0)    # written before the root existed
        self.replicate()
        copy = self.start_copy()
        r = subprocess.run([str(M.BIN), '--repl-fill', DAY, '--data', self.data, '--var', self.var], capture_output=True,
                           text=True, timeout=120)
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertIn('25 records of 1 days', r.stdout)
        j = self.wait_equal(25)
        self.assertTrue(j['equal'], j)
        self._stop(copy)

    def test_repl_fill_again_keeps_the_day(self):
        """11/21/2026: a second fill of an unchanged day (a new day mark: the first record's salt is the store's file
        id) comes records first, mark last: the copy keeps the day (the same records by crc), never drops it."""
        self.write([M.item(k, ['A']) for k in range(12000)])
        self.assertEqual(self.run_bin('--once').returncode, 0)
        self.replicate()
        copy = self.start_copy()
        fill = lambda: subprocess.run([str(M.BIN), '--repl-fill', DAY, '--data', self.data, '--var', self.var],
                                      capture_output=True, text=True, timeout=120)
        self.assertEqual(fill().returncode, 0)
        self.assertTrue(self.wait_equal(12000, 180)['equal'])
        # a new store file (a new file id: a new first fingerprint) with the same records, sent again
        d = Path(self.data) / 'db' / 'realtime' if (Path(self.data) / 'db' / 'realtime' / DAY).exists() else Path(self.var) / 'osa_monitor' / 'realtime'
        ev = d / DAY / 'events.gxd'
        self.assertTrue(ev.exists(), ev)
        if ev.exists():
            tmp = ev.with_suffix('.copy')
            tmp.write_bytes(ev.read_bytes())
            os.replace(tmp, ev)
        self.assertEqual(fill().returncode, 0)
        time.sleep(6)
        j = self.wait_equal(12000, 180)
        self.assertTrue(j['equal'], j)
        copy.terminate()
        err = copy.communicate(timeout=30)[1]
        self.hub.procs.remove(copy)               # its stderr is read here (the hub's stop reads the others)
        self.assertNotIn('made again here', err)
        self.assertIn('the same records', err)


class RealtimeFillWhileFollowing(RealtimeReplTest):
    def test_repl_fill_request_served_by_the_follower(self):
        """The running --follow writer holds the root: ROOT/fill.request makes it send a day written before."""
        self.write([M.item(k, ['A', 'B']) for k in range(30)])
        self.assertEqual(self.run_bin('--once').returncode, 0)      # before the root existed
        self.replicate()
        copy = self.start_copy()
        w = subprocess.Popen(self.argv('--follow'), stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
        self.procs.append(w)
        time.sleep(1.5)
        self.write([M.item(100 + k, ['C']) for k in range(5)])     # new lines: sent at once, the day waits for 1..30
        (self.root() / 'fill.request').write_text(DAY + '\n')
        j = self.wait_equal(35)
        self.assertTrue(j['equal'], j)
        for _ in range(300):                       # 11/24/2026: the start's catch-up may have sent the day first
            if (self.root() / 'fill.done').exists() and not (self.root() / 'fill.request').exists():
                break
            time.sleep(0.1)
        self.assertFalse((self.root() / 'fill.request').exists())
        self.assertIn(DAY, (self.root() / 'fill.done').read_text())
        self._stop(w)
        self._stop(copy)


class RealtimeKillAfterCommit(RealtimeReplTest):
    def test_repl_kill_between_commit_and_send_leaves_no_gap(self):
        """11/24/2026 (11/02, 11/23 15:41): a writer SIGKILLed between a batch's journal commit and its send
        (OSA_INGEST_KILL_AFTER_COMMIT) left the batch durable and never spooled; the next start's batch went out
        past it and the standby waited past the gap for good. The start now sends the records past the root's last
        day mark (and a mark that keeps the day's first fingerprint): the copy ends equal, with no gap."""
        self.replicate()
        copy = self.start_copy()
        self.write([M.item(k, ['A']) for k in range(10)])
        self.assertEqual(self.run_bin('--once').returncode, 0)
        self.assertTrue(self.wait_equal(10)['equal'])
        self.write([M.item(100 + k, ['B']) for k in range(5)])
        env = dict(os.environ, OSA_INGEST_KILL_AFTER_COMMIT='1')
        r = subprocess.run(self.argv('--once'), capture_output=True, text=True, env=env, timeout=120)
        self.assertEqual(r.returncode, -9, 'killed right after the journal commit: ' + r.stderr)
        mark = self.root() / 'marks' / DAY.replace('-', '')
        self.assertEqual(int.from_bytes(mark.read_bytes()[8:16], 'little'), 10, 'the mark still says 10: 11..15 unsent')
        self.write([M.item(200 + k, ['C']) for k in range(5)])      # the next batch (11/23: 72928 onward)
        r = self.run_bin('--once')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(len(self.dump()), 20)
        j = self.wait_equal(20)
        self.assertTrue(j['equal'] and j['copy_sound'] is True, j)
        self.assertIn('committed but never sent', r.stderr)
        gaps = Path(self.into()) / '.repl_spool' / 'gaps'
        self.assertFalse(gaps.exists() and gaps.read_text().strip(), 'a gap on the standby')
        self._stop(copy)
        self.hub.procs.remove(copy)
        err = copy.stderr.read()
        self.assertNotIn('made again', err)
        self.assertNotIn('waits past a gap', err)

    def test_repl_kill_on_a_new_day_sends_it_whole(self):
        """The first batch of a day killed before its send: no day mark at all. The start sends the day whole."""
        self.replicate()
        copy = self.start_copy()
        self.write([M.item(k, ['A']) for k in range(8)])
        env = dict(os.environ, OSA_INGEST_KILL_AFTER_COMMIT='1')
        r = subprocess.run(self.argv('--once'), capture_output=True, text=True, env=env, timeout=120)
        self.assertEqual(r.returncode, -9, r.stderr)
        self.assertFalse((self.root() / 'marks' / DAY.replace('-', '')).exists())
        r = self.run_bin('--once')
        self.assertEqual(r.returncode, 0, r.stderr)
        j = self.wait_equal(8)
        self.assertTrue(j['equal'], j)
        self.assertIn('no day mark', r.stderr)
        self._stop(copy)


class RealtimeApplyPendingCap(RealtimeReplTest):
    def test_over_the_pending_cap_drops_past_the_gap_and_heals(self):
        """11/21/2026: over the pending cap (here 0 MB) the apply drops the records past a gap with an ALERT and reads
        on: a fill then heals the day, and an export afterwards (its reset comes through the same spool) keeps it."""
        self.write([M.item(k, ['A']) for k in range(30)])
        self.assertEqual(self.run_bin('--once').returncode, 0)      # before the root existed: the copy has a gap
        self.replicate()
        self.hub.start()
        env = dict(os.environ, OSA_APPLY_PENDING_CAP_MB='0')
        copy = subprocess.Popen([str(HUB.BIN / 'osa_ingest'), '--repl-apply-spool', str(Path(self.tmp) / 'in' / 'realtime'),
                                 '--into', self.into(), '--apply-secs', '1'], stdout=subprocess.DEVNULL,
                                stderr=subprocess.PIPE, text=True, env=env)
        w = subprocess.Popen(self.argv('--follow'), stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
        self.procs.append(w)
        time.sleep(1.5)
        self.write([M.item(100 + k, ['C']) for k in range(5)])
        time.sleep(4)
        self.write([M.item(200 + k, ['D']) for k in range(5)])       # pending is over 0 MB now: these are dropped
        time.sleep(4)
        (self.root() / 'fill.request').write_text(DAY + '\n')       # the cure: the whole day again
        j = self.wait_equal(40, 120)
        self.assertTrue(j['equal'], j)
        (Path(self.tmp) / 'hubcopyroot' / 'export.request').write_text('realtime\n')
        for _ in range(150):
            if not (Path(self.tmp) / 'hubcopyroot' / 'export.request').exists():
                break
            time.sleep(0.2)
        time.sleep(4)
        self.assertTrue(self.wait_equal(40)['equal'])
        self._stop(w)
        copy.terminate()
        err = copy.communicate(timeout=30)[1]
        self.assertIn('records past a gap dropped', err)
        self.assertNotIn('made again here', err)


class RealtimeTradeVectors(RealtimeReplTest):
    def test_repl_trade_events_carry_their_vector(self):
        """realtime/trade/v1: a placed entry and a refusal travel with their vector (class trades); the standby's
        node finds a trade itself first (no bars in this test: the bar values are missing, the slots still set)."""
        self.replicate()
        self.start_copy()
        self.write([M.item(k, ['NEWS']) for k in range(3)])
        paper = os.path.join(self.data, 'trading', 'webull', 'paper', f"{DAY}.jsonl")
        os.makedirs(os.path.dirname(paper), exist_ok=True)
        self.write([{'time': f"{DAY}T09:40:00", 'event': 'placed', 'intent': {'ticker': 'AAA', 'side': 'BUY',
                     'limit_price': 3.2, 'purpose': 'entry', 'session': 'ALL'}},
                    {'time': f"{DAY}T10:05:00", 'event': 'refused', 'ticker': 'BBB', 'reason': 'x'},
                    {'time': f"{DAY}T15:40:00", 'event': 'placed', 'intent': {'ticker': 'CCC', 'side': 'SELL',
                     'limit_price': 55.0, 'purpose': 'exit', 'session': 'ALL'}}], paper)
        self.assertEqual(self.run_bin('--once').returncode, 0)
        n = len(self.dump())
        self.wait_equal(n)
        # 11/20/2026 (review): a trades-only fill sends no day mark: the standby keeps the day whole (never made again)
        r = self.run_bin('--repl-fill-trades', DAY)
        self.assertEqual(r.returncode, 0, r.stderr)
        time.sleep(3)
        self.wait_equal(n)
        self.hub.stop()
        hits, seqs = None, []
        for seq in range(1, n + 1):
            r = subprocess.run([str(M.BIN), '--repl-similar-trade', DAY, str(seq), '--repl-root',
                                str(Path(self.tmp) / 'hubcopyroot'), '--repl-conf', str(Path(self.tmp) / 'hubcopy.conf'),
                                '--k', '5'], capture_output=True, text=True, timeout=60)
            if r.returncode == 0:
                seqs.append(seq)
                if hits is None:
                    hits = (seq, [json.loads(x) for x in r.stdout.splitlines()])
        self.assertEqual(len(seqs), 2, 'the placed entry and the refusal carry a vector, the exit does not')
        seq, h = hits
        self.assertEqual(h[0]['seq'], seq)
        self.assertEqual(h[0]['distance'], 0.0)
        self.assertEqual(sorted(x['ticker'] for x in h), ['AAA', 'BBB'])


def load_tests(loader, tests, pattern):
    s = unittest.TestSuite()
    for n in loader.getTestCaseNames(RealtimeReplTest):
        if n.startswith('test_repl'):
            s.addTest(RealtimeReplTest(n))
    s.addTest(RealtimeFillWhileFollowing('test_repl_fill_request_served_by_the_follower'))
    s.addTest(RealtimeTradeVectors('test_repl_trade_events_carry_their_vector'))
    for n in loader.getTestCaseNames(RealtimeKillAfterCommit):
        if n.startswith('test_repl_kill'):
            s.addTest(RealtimeKillAfterCommit(n))
    return s


if __name__ == '__main__':
    unittest.main()
