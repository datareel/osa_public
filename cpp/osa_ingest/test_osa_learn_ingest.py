#!/usr/bin/env python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
osa_learn_ingest (the learning database, cpp/bin/osa_learn_ingest, built first) against the learn job's JSONL:
every query matches a scan of the JSONL (python/osa_news/osa_news/learn/db.py, the first record of each key), a
rebuild from scratch equals the database built incrementally (with a .gz archive day), a key read again adds
nothing, and a writer killed with -9 in the middle of a burst leaves nothing lost or doubled after a restart.
    python3 cpp/osa_ingest/test_osa_learn_ingest.py
"""

import gzip
import json
import os
import random
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
BIN = HERE.parents[0] / 'bin' / 'osa_learn_ingest'
sys.path.insert(0, str(HERE.parents[1] / 'python' / 'osa_news'))

from osa_news.learn import db as L  # noqa: E402

TYPES = ('runner', 'news', 'surge', 'miss', 'false_alarm', 'action', 'check', 'closed_item')
REASONS = ('no_news', 'wrong_rating', 'late', 'not_subject', 'gate_block')
RULES = ('earnings beat', 'fda approval', 'priced offering', 'merger / takeover')
PHRASES = ('private placement', 'reverse split', 'raises guidance', 'definitive agreement', 'phase 3')


def record(day, i, rnd):
    t = rnd.choice(TYPES + ('phrase_item',))
    r = {'type': t, 'key': f"{t}:{day}:{i}", 'day': day, 'symbol': rnd.choice(['AAA', 'BBB', 'CCC', 'DDD']),
         'session': rnd.choice(['pre', 'regular', 'post']), 'time': f"{day}T{10 + i % 8:02d}:{i % 60:02d}:00Z"}
    if t == 'miss':
        r['reason'] = rnd.choice(REASONS)
    if t in ('news', 'runner', 'false_alarm'):
        r['rule'] = rnd.choice(RULES)
        r['news_rules'] = rnd.sample(RULES, 2)
    if t == 'phrase_item':
        r['phrases'] = rnd.sample(PHRASES, 3)
    return r


@unittest.skipUnless(BIN.exists(), 'cpp/bin/osa_learn_ingest not built')
class LearnDbTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.learn = self.tmp / 'learn'
        self.var = self.tmp / 'var'
        (self.learn / 'runners').mkdir(parents=True)
        (self.learn / 'phrases' / 'items').mkdir(parents=True)
        self.rnd = random.Random(7)

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def write_day(self, day, n, dup=0):
        recs = [record(day, i, self.rnd) for i in range(n)]
        recs += recs[:dup]                                  # the same key again (a rerun of the day)
        runners = [r for r in recs if r['type'] != 'phrase_item']
        items = [r for r in recs if r['type'] == 'phrase_item']
        with open(self.learn / 'runners' / f"{day}.jsonl", 'a') as h:
            h.writelines(json.dumps(r) + '\n' for r in runners)
        with open(self.learn / 'phrases' / 'items' / f"{day}.jsonl", 'a') as h:
            h.writelines(json.dumps(r) + '\n' for r in items)

    def run_bin(self, *args, check=True):
        r = subprocess.run([str(BIN), '--learn', str(self.learn), '--var', str(self.var), *args],
                           capture_output=True, text=True, timeout=120)
        if check:
            self.assertEqual(r.returncode, 0, r.stderr)
        return r

    def q(self, **f):
        return L.query(self.learn, self.var, **f)

    def keys(self, rows):
        return [r['key'] for r in rows]

    def assert_parity(self):
        for f in ({}, {'ticker': 'AAA'}, {'type': 'miss'}, {'reason': 'no_news'}, {'catalyst': 'fda approval'},
                  {'phrase': 'reverse split'}, {'session': 'pre'}, {'from': '2026-10-28', 'to': '2026-10-29'},
                  {'reason': 'late', 'from': '2026-10-29'}, {'ticker': 'BBB', 'type': 'runner'}):
            db = sorted(self.keys(self.q(**f)))
            js = sorted(self.keys(L.scan(self.learn, **f)))
            self.assertEqual(db, js, f)
            self.assertTrue(js or f, f)

    def test_queries_match_the_jsonl(self):
        for day in ('2026-10-27', '2026-10-28', '2026-10-29', '2026-10-30'):
            self.write_day(day, 300, dup=40)
        self.run_bin('--once')
        self.assert_parity()
        out = self.run_bin('--once').stderr
        self.assertIn('0 records added', out)                                   # nothing twice

    def test_publish_to_db_and_read_fallback(self):
        """install 2026-11-02n: --once publishes the finished database to <var>/../db/news_learn_ingest (11/20: its own folder; one folder swap:
        no lock, no journal, nothing half made); --query reads db/news_learn_ingest, else var/osa_learn."""
        db = self.tmp / 'db' / 'news_learn_ingest'
        self.write_day('2026-10-28', 200)
        out = self.run_bin('--once', '--no-publish').stderr
        self.assertNotIn('published', out)
        self.assertFalse(db.exists())
        before = sorted(self.keys(self.q()))
        self.assertTrue(before)                                            # read from var (the fallback)
        self.run_bin('--publish')
        self.assertTrue((db / 'learn.gxd').is_file() and (db / 'commit.bin').is_file())
        self.assertFalse((db / 'learn.lock').exists() or (db / 'learn.jnl').exists())
        self.assertFalse(list(db.parent.glob('.*tmp*')))
        self.write_day('2026-10-29', 100)
        out = self.run_bin('--once').stderr                                # added: published again
        self.assertIn('published to', out)
        after = sorted(self.keys(self.q()))
        self.assertGreater(len(after), len(before))
        work = self.var / 'osa_learn'
        work.rename(self.tmp / 'hidden')                                   # the reader uses db/ alone
        try:
            self.assertEqual(sorted(self.keys(self.q())), after)
        finally:
            (self.tmp / 'hidden').rename(work)
        self.assertNotIn('published', self.run_bin('--once').stderr)       # nothing new: no publish

    def test_publish_leaves_news_learn_oodb_alone(self):
        """11/20/2026: the publish never swaps db/news_learn, where osa_news_learn_db keeps oodb/ and export/; the old
        learn files left there are removed after the first publish to db/news_learn_ingest."""
        nl = self.tmp / 'db' / 'news_learn'
        (nl / 'oodb' / '2026').mkdir(parents=True)
        (nl / 'export').mkdir()
        (nl / 'oodb' / '2026' / 'keep').write_text('x')
        (nl / 'learn.gxd').write_text('old')
        self.write_day('2026-10-28', 50)
        self.run_bin('--once')
        self.assertTrue((self.tmp / 'db' / 'news_learn_ingest' / 'learn.gxd').is_file())
        self.assertEqual((nl / 'oodb' / '2026' / 'keep').read_text(), 'x')
        self.assertTrue((nl / 'export').is_dir())
        self.assertFalse((nl / 'learn.gxd').exists())

    def test_follow_publishes_at_exit(self):
        self.write_day('2026-10-28', 50)
        p = subprocess.Popen([str(BIN), '--learn', str(self.learn), '--var', str(self.var), '--follow'],
                             stderr=subprocess.PIPE, text=True)
        try:
            deadline = time.time() + 30
            while time.time() < deadline and not (self.tmp / 'db' / 'news_learn_ingest' / 'learn.gxd').exists():
                time.sleep(0.2)
            self.write_day('2026-10-29', 50)
            time.sleep(3)
        finally:
            p.send_signal(signal.SIGTERM)
            err = p.communicate(timeout=30)[1]
        self.assertIn('(pass)', err)
        self.assertIn('(exit)', err)                                       # the change since: published at exit
        self.assertEqual(len(self.q()), len(L.scan(self.learn)))

    def test_torn_line_and_lost_offsets(self):
        """A line without its newline is left for the next read; offsets lost after a commit (sources.json from
        before the batch) re-read the file and add nothing: each key is looked up in by_id first."""
        day = '2026-10-21'
        self.write_day(day, 20)
        path = self.learn / 'runners' / f"{day}.jsonl"
        last = json.dumps({'type': 'runner', 'key': f"runner:{day}:torn", 'day': day, 'symbol': 'TORN',
                           'session': 'pre', 'time': f"{day}T11:00:00Z"})
        with open(path, 'a') as h:
            h.write(last[:25])                                        # the writer is mid-line
        self.run_bin('--once')
        self.assertEqual(self.q(ticker='TORN'), [])
        state = self.var / 'osa_learn' / 'sources.json'
        stale = state.read_text()
        with open(path, 'a') as h:
            h.write(last[25:] + '\n')
        self.run_bin('--once')
        self.assertEqual(len(self.q(ticker='TORN')), 1)
        n = len(self.q())
        state.write_text(json.dumps({'files': [{**f, 'offset': 0} for f in json.loads(stale)['files']]}))
        out = self.run_bin('--once').stderr
        self.assertIn('0 records added', out)                         # everything read again, nothing twice
        self.assertEqual(len(self.q()), n)

    def test_rebuild_equals_incremental_with_an_archive(self):
        self.write_day('2026-10-27', 200)
        arch = self.learn / 'archive' / '2026' / '10'
        arch.mkdir(parents=True)
        for sub, name in (('runners', 'runners'), ('phrases/items', 'phrases')):
            src = self.learn / sub / '2026-10-27.jsonl'
            with open(src, 'rb') as a, gzip.open(arch / f"2026-10-27.{name}.jsonl.gz", 'wb') as b:
                b.write(a.read())
            src.unlink()
        self.run_bin('--rebuild')                                                 # the archive read
        for day in ('2026-10-28', '2026-10-29'):
            self.write_day(day, 200)
            self.run_bin('--once')                                                # incremental
        inc = {json.dumps(k): sorted(self.keys(self.q(**k))) for k in ({'type': 'news'}, {'ticker': 'CCC'}, {})}
        self.run_bin('--rebuild')
        reb = {json.dumps(k): sorted(self.keys(self.q(**k))) for k in ({'type': 'news'}, {'ticker': 'CCC'}, {})}
        self.assertEqual(inc, reb)
        self.assert_parity()

    def test_kill_9_mid_burst(self):
        self.write_day('2026-10-27', 50)
        rounds = 8
        for k in range(rounds):
            p = subprocess.Popen([str(BIN), '--learn', str(self.learn), '--var', str(self.var), '--follow'],
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            day = f"2026-11-{k + 1:02d}"
            self.write_day(day, 400, dup=20)
            time.sleep(self.rnd.uniform(0.05, 0.6))
            p.send_signal(signal.SIGKILL)
            p.wait()
        r = self.run_bin('--once')                                                # the restart: verify + resume
        self.assertNotIn('rebuilding', r.stderr)
        self.assert_parity()
        stats = self.run_bin('--stats').stdout
        n = len(L.scan(self.learn))
        self.assertIn(f"learn: {n} records", stats)

    def test_same_key_on_two_days(self):
        """A key like runner:SYM:session repeats across days: each day keeps its own record."""
        for day in ('2026-09-08', '2026-10-06'):
            with open(self.learn / 'runners' / f"{day}.jsonl", 'w') as h:
                h.write(json.dumps({'type': 'runner', 'key': 'runner:MOBX:regular', 'day': day, 'symbol': 'MOBX',
                                    'session': 'regular'}) + '\n')
        self.run_bin('--once')
        self.assertEqual(sorted(r['day'] for r in self.q(ticker='MOBX')), ['2026-09-08', '2026-10-06'])
        self.assertEqual(len(self.q(**{'from': '2026-10-06', 'to': '2026-10-06'})), 1)
        self.assert_parity()

    def test_an_older_database_is_not_read(self):
        """A database of the older id scheme (commit block version 1): --query refuses (exit 3), the readers use
        the JSONL, and the writer rebuilds it."""
        self.write_day('2026-10-27', 60)
        self.run_bin('--once')
        for commit in (self.var / 'osa_learn' / 'commit.bin', self.tmp / 'db' / 'news_learn_ingest' / 'commit.bin'):
            data = bytearray(commit.read_bytes())          # the working and the published copy (what --query reads)
            data[4:8] = (1).to_bytes(4, 'little')
            commit.write_bytes(bytes(data))
        r = self.run_bin('--query', check=False)
        self.assertEqual(r.returncode, 3, r.stderr)
        self.assertIn('version 1', r.stderr)
        self.assertEqual(sorted(self.keys(self.q())), sorted(self.keys(L.scan(self.learn))))    # the JSONL
        self.assertIn('rebuilding', self.run_bin('--once').stderr)
        self.assertEqual(self.run_bin('--query').returncode, 0)
        self.assert_parity()

    def test_window_reads_while_the_writer_follows(self):
        """osa_learn --dump (the window's reader, osa_learn_db.h, no subprocess) while osa_learn_ingest --follow
        writes: every read is from the database, whole and never shorter than the one before."""
        gui = BIN.parent / 'osa_learn'
        if not gui.exists():
            self.skipTest('cpp/bin/osa_learn not built')
        import threading
        self.write_day('2026-10-27', 20)
        self.run_bin('--once')
        p = subprocess.Popen([str(BIN), '--learn', str(self.learn), '--var', str(self.var), '--follow'],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        stop, counts, bad = threading.Event(), [], []

        def reader():
            while not stop.is_set():
                r = subprocess.run([str(gui), f"--learn={self.learn}", f"--var={self.var}", '--days=60', '--dump'],
                                   capture_output=True, text=True, timeout=60)
                head = r.stdout.split('\n', 1)[0]
                if 'osa_learn: database' not in head:
                    bad.append(head)
                    continue
                counts.append(sum(int(line.split('(')[1].rstrip(')')) for line in r.stdout.splitlines()
                                  if line.startswith('== ') and line[3:].split(' (')[0] in ('Runners', 'Misses')))
        t = threading.Thread(target=reader)
        t.start()
        try:
            for i, day in enumerate(('2026-10-28', '2026-10-29', '2026-10-30')):
                self.write_day(day, 150, dup=10)
                time.sleep(1.0)
            time.sleep(3)
        finally:
            stop.set()
            t.join()
            p.terminate()
            p.wait(10)
        self.assertEqual(bad, [])
        self.assertEqual(counts, sorted(counts))
        db = subprocess.run([str(gui), f"--learn={self.learn}", f"--var={self.var}", '--days=60', '--dump'],
                            capture_output=True, text=True).stdout
        js = subprocess.run([str(gui), f"--learn={self.learn}", f"--var={self.var}/none", '--days=60', '--dump'],
                            capture_output=True, text=True).stdout
        self.assertEqual(sorted(db.splitlines()[1:]), sorted(js.splitlines()[1:]))     # the database = the JSONL

    def test_busy_reader_and_stats(self):
        self.write_day('2026-10-27', 100)
        self.run_bin('--once')
        s = self.run_bin('--stats').stdout
        self.assertIn('by_tag', s)
        self.assertEqual(self.run_bin('--query', '--ticker', 'ZZZ').stdout, '')


if __name__ == '__main__':
    unittest.main()
