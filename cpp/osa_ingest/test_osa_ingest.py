#!/usr/bin/env python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
osa_ingest against its source files (cpp/bin/osa_ingest, built first), for both storage backends (DataReel, the
default, and SQLite: IngestTest / IngestTestSqlite): every index query matches the JSONL, the follow mode makes a new
line readable at once, reads stay whole while the writer writes, one writer at a time, a writer killed in the
middle of a burst leaves nothing lost or doubled, a day left unsound is remade, and --rebuild makes the same day
again; switching backends remakes the days from the JSONL.
    python3 cpp/osa_ingest/test_osa_ingest.py
"""

import collections
import json
import re
import mmap
import os
import shutil
import struct
import subprocess
import tempfile
import threading

os.environ['OSA_INGEST_HOT_GAP_SEC'] = '0'   # every change (the gap has its own test)
import time
import unittest
from pathlib import Path

BIN = Path(__file__).resolve().parents[1] / 'bin' / 'osa_ingest'
DAY = time.strftime('%Y-%m-%d')                 # osa_ingest follows today's and yesterday's day files (TZ below)
os.environ['TZ'] = 'America/New_York'
time.tzset()
DAY = time.strftime('%Y-%m-%d')


def item(k, syms, rating='up_little', subjects=None, apis=('finviz',), when=None):
    return {'id': f"{k:016x}", 'symbols': list(syms), 'subjects': list(syms if subjects is None else subjects),
            'time': when or f"{DAY}T14:{k % 60:02d}:00Z", 'fetched': f"{DAY}T15:00:00Z", 'title': f"item {k}",
            'rating': rating, 'apis': list(apis), 'kind': 'news'}


class IngestTest(unittest.TestCase):
    BACKEND = 'datareel'
    EXTRA = []                                  # IngestTestNoJournal: ['--no-journal']
    WRITES = ('--once', '--follow', '--rebuild', '--recover', '--compact-hot')
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.data = os.path.join(self.tmp, 'data')
        self.var = os.path.join(self.tmp, 'var')
        self.store = os.path.join(self.data, 'news', 'store', DAY, 'news.jsonl')
        self.events = os.path.join(self.data, 'news', 'hot', 'events.jsonl')
        os.makedirs(os.path.dirname(self.store))
        os.makedirs(os.path.dirname(self.events))
        self.procs = []

    def tearDown(self):
        for p in self.procs:
            self._stop(p, clean=False)
        shutil.rmtree(self.tmp)

    def _stop(self, p, secs=60, clean=True):
        """11/13/2026 (load timing): a --follow's clean stop commits and syncs (each commit fdatasync'd with
        --no-journal): seconds on a loaded box. Wait generously, then kill (its state is crash safe anyway).
        11/14: a test's own stop (clean=True) fails unless the writer left on SIGTERM with exit 0 (a writer that
        ignores SIGTERM or dies is a bug); tearDown only cleans up (clean=False)."""
        if p.poll() is not None:
            if clean:
                self.assertEqual(p.returncode, 0, 'the writer had already stopped')
            return
        p.terminate()
        try:
            rc = p.wait(secs)
        except subprocess.TimeoutExpired:
            p.kill()
            p.wait(30)
            if clean:
                self.fail(f'the writer ignored SIGTERM for {secs} s (killed)')
            return
        if clean:
            self.assertEqual(rc, 0, 'the writer did not stop cleanly on SIGTERM')

    def write(self, rows, path=None):
        with open(path or self.store, 'a') as h:
            for r in rows:
                h.write(json.dumps(r) + '\n')

    def argv(self, *args):
        extra = ['--backend', self.BACKEND, *self.EXTRA] if args and args[0] in self.WRITES else []
        return [str(BIN), *args, *extra, '--data', self.data, '--var', self.var]

    READS = ('--dump', '--stats')

    def run_bin(self, *args):
        """A read (--dump / --stats) that finds the writer busy for its whole retry (rc 2, "busy": a loaded box) is
        asked again for up to 60 s (11/13/2026, load timing); everything else runs once."""
        end = time.time() + 60
        while True:
            r = subprocess.run(self.argv(*args), capture_output=True, text=True)
            if not (args and args[0] in self.READS and r.returncode == 2 and 'busy' in r.stderr) or time.time() > end:
                return r
            time.sleep(0.2)

    def dump(self, *args):
        r = self.run_bin('--dump', DAY, *args)
        self.assertEqual(r.returncode, 0, r.stderr)
        return [json.loads(x) for x in r.stdout.splitlines() if x.strip()]

    def test_queries_match_the_source(self):
        rows = [item(k, [f"T{k % 7}", 'MENT'], rating=('up_lot', 'down_lot', 'up_little')[k % 3],
                     subjects=[f"T{k % 7}"], apis=('finviz', 'alpaca') if k % 2 else ('sec',)) for k in range(300)]
        rows.append({**rows[5], 'apis': ['finviz', 'nasdaq']})          # a merged item: a newer line, same id
        self.write(rows)
        self.write([{'event': 'hot', 'key': f"{5:016x}:T5", 'symbol': 'T5', 'rating': 'down_lot',
                     'published': f"{DAY}T14:05:00Z", 'seen': f"{DAY}T14:06:00Z"},
                    {'event': 'checked', 'key': f"{5:016x}:T5", 'symbol': 'T5', 'rating_after': 'dumped',
                     'checked': f"{DAY}T14:06:01Z"}], self.events)
        r = self.run_bin('--once')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('ingested 303', r.stdout)
        by_t = collections.Counter(s for x in rows for s in x['symbols'])
        for t in ('T0', 'T3', 'MENT'):
            got = [x for x in self.dump('--ticker', t) if 'event' not in x]
            self.assertEqual(len(got), by_t[t], t)
        self.assertEqual(len(self.dump()), 303)
        times = [x['time'] for x in self.dump() if 'event' not in x]
        self.assertEqual(times, sorted(times))                           # by_time: in time order
        self.assertEqual(len([x for x in self.dump('--rating', 'down_lot') if 'event' not in x]),
                         sum(1 for x in rows if x['rating'] == 'down_lot'))
        self.assertEqual(len(self.dump('--source', 'nasdaq')), 1)
        self.assertEqual(len(self.dump('--source', 'hot:checked')), 1)
        self.assertEqual([x['apis'] for x in self.dump('--id', f"{5:016x}") if 'event' not in x],
                         [['finviz', 'alpaca'], ['finviz', 'nasdaq']])   # both versions, the newer last
        self.assertEqual(len(self.dump('--ticker', 'T5', '--limit', '3')), 3)
        import calendar
        since_utc = calendar.timegm(time.strptime(f"{DAY}T14:50:00", '%Y-%m-%dT%H:%M:%S'))
        late = self.dump('--since', time.strftime('%H:%M', time.localtime(since_utc)))   # --since is US Eastern
        self.assertTrue(late and all(x.get('time', '') >= f"{DAY}T14:50" or 'event' in x for x in late))
        self.assertIn('by_ticker: 604 keys', self.run_bin('--stats', DAY).stdout)
        # nothing new: a second --once adds nothing
        self.assertIn('ingested 0', self.run_bin('--once').stdout)

    def test_trade_ledgers(self):
        """Trader ledger lines (KIND_TRADE_EVENT): by account and event, by ticker, the same after a rebuild."""
        paper = os.path.join(self.data, 'trading', 'webull', 'paper', f"{DAY}.jsonl")
        night = os.path.join(self.data, 'trading', 'webull', 'paper', 'night', f"{DAY}.jsonl")
        core = os.path.join(self.data, 'cores', 'dev1', 'trading', 'webull', 'virtual', f"{DAY}.jsonl")
        for p in (paper, night, core):
            os.makedirs(os.path.dirname(p), exist_ok=True)
        self.write([{'time': f"{DAY}T09:40:00", 'event': 'refused', 'ticker': 'AAA', 'reason': 'daily direction is bearish'},
                    {'time': f"{DAY}T09:41:00", 'event': 'placed', 'intent': {'ticker': 'BBB', 'side': 'BUY',
                     'client_order_id': 'osaBBBb1', 'quantity': 10}},
                    {'time': f"{DAY}T19:55:00", 'event': 'flattened', 'sold': ['BBB 10', 'CCC 5']}], paper)
        self.write([{'time': f"{DAY}T20:01:00", 'event': 'refused', 'ticker': 'AAA', 'reason': 'news gate'}], night)
        self.write([{'time': f"{DAY}T09:42:00", 'event': 'refused', 'ticker': 'AAA', 'reason': 'news_only'}], core)
        r = self.run_bin('--once')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('ingested 5', r.stdout)
        self.assertEqual(len(self.dump('--source', 'paper')), 3)
        self.assertEqual([x['reason'] for x in self.dump('--source', 'paper-night')], ['news gate'])
        self.assertEqual([x['reason'] for x in self.dump('--source', 'core:dev1')], ['news_only'])
        self.assertEqual(len(self.dump('--source', 'ev:refused')), 3)
        self.assertEqual(len(self.dump('--ticker', 'AAA')), 3)
        self.assertEqual(len(self.dump('--ticker', 'CCC')), 1)          # a flattened line's sold tickers
        self.assertEqual(self.dump('--source', 'paper', '--since', '09:41')[0]['event'], 'placed')   # Eastern clock
        again = self.run_bin('--once')                                    # a restart finds the day sound
        self.assertIn('ingested 0', again.stdout)
        self.assertNotIn('made again', again.stderr)
        self.assertNotIn('not sound', again.stderr)
        before = self.dump('--source', 'paper')
        r = self.run_bin('--rebuild', DAY)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.dump('--source', 'paper'), before)
        self.assertEqual(len(self.dump('--source', 'ev:refused')), 3)

    def test_trade_ledgers_non_display(self):
        """Webull order book data is non-display: the old depth lines (11/03) are not copied, an old entry line's
        shadow is copied without the book fields (and its Webull tape fields)."""
        paper = os.path.join(self.data, 'trading', 'webull', 'paper', f"{DAY}.jsonl")
        os.makedirs(os.path.dirname(paper), exist_ok=True)
        self.write([{'time': f"{DAY}T09:40:00", 'event': 'entry_levels', 'ticker': 'AAA', 'levels': {'Buy_Start': 9.8},
                     'shadow': {'vwap_ext_gt8': False, 'spread_pct': 0.14, 'ask_wall_price': 10.017,
                                'tape_source': 'webull', 'tape_avg_size': 211.0}},
                    {'time': f"{DAY}T09:41:00", 'event': 'depth_sample', 'ticker': 'AAA',
                     'shadow': {'spread_pct': 0.14, 'depth_levels': 20}},
                    {'time': f"{DAY}T09:42:00", 'event': 'depth_wall', 'ticker': 'AAA', 'price': 10.017, 'max': 7919},
                    {'time': f"{DAY}T09:43:00", 'event': 'entry_levels', 'ticker': 'BBB',
                     'shadow': {'tape_source': 'alpaca', 'tape_burst': True}}], paper)
        r = self.run_bin('--once')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('ingested 2', r.stdout)
        got = {x['ticker']: x for x in self.dump('--source', 'paper')}
        self.assertEqual(got['AAA']['shadow'], {'vwap_ext_gt8': False})
        self.assertEqual(got['AAA']['levels'], {'Buy_Start': 9.8})
        self.assertEqual(got['BBB']['shadow'], {'tape_source': 'alpaca', 'tape_burst': True})
        self.assertIn('ingested 0', self.run_bin('--once').stdout)

    def test_follow_new_lines_and_whole_reads(self):
        self.write([item(k, ['BASE']) for k in range(200)])
        p = subprocess.Popen(self.argv('--follow'), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.procs.append(p)
        for _ in range(100):
            if os.path.exists(os.path.join(self.var, 'osa_monitor', 'realtime', DAY, 'commit.bin')):
                break
            time.sleep(0.05)
        time.sleep(0.3)
        self.assertEqual(self.run_bin('--once').returncode, 3)          # one writer at a time
        lat = []
        for k in range(5):
            t0 = time.perf_counter()
            self.write([item(1000 + k, [f"NEW{k}"])])
            while not self.dump('--ticker', f"NEW{k}") and time.perf_counter() - t0 < 5:
                time.sleep(0.005)
            lat.append(time.perf_counter() - t0)
        self.assertLess(max(lat), 1.0, lat)
        stop, bad, counts = [False], [], []

        busy = [0]

        def reader():
            while not stop[0]:
                r = subprocess.run(self.argv('--dump', DAY, '--ticker', 'BURST'), capture_output=True, text=True)
                if r.returncode == 2 and 'busy' in r.stderr:     # gave up waiting (a loaded box): not a torn read
                    busy[0] += 1
                    continue
                if r.returncode != 0:
                    bad.append(r.stderr)
                    continue
                for x in r.stdout.splitlines():
                    json.loads(x)
                counts.append(len(r.stdout.splitlines()))
        th = threading.Thread(target=reader)
        th.start()
        for k in range(20):
            self.write([item(5000 + k * 100 + j, ['BURST']) for j in range(100)])
            time.sleep(0.02)
        time.sleep(1.0)
        stop[0] = True
        th.join()
        self.assertEqual(bad, [])
        self.assertTrue(counts, f"no read got through ({busy[0]} busy)")
        self.assertTrue(all(b >= a for a, b in zip(counts, counts[1:])), counts)
        self.assertEqual(len(self.dump('--ticker', 'BURST')), 2000)

    def test_recover_after_a_writer_died_inside_a_batch(self):
        self.write([item(k, ['A']) for k in range(50)])
        self.assertEqual(self.run_bin('--once').returncode, 0)
        cf = os.path.join(self.var, 'osa_monitor', 'realtime', DAY, 'commit.bin')
        with open(cf, 'r+b') as h:                                       # generation odd: died mid-batch
            m = mmap.mmap(h.fileno(), 4096)
            gen = struct.unpack_from('<Q', m, 8)[0]
            struct.pack_into('<Q', m, 8, gen | 1)
            m.close()
        self.write([item(100 + k, ['A']) for k in range(10)])
        r = self.run_bin('--once')                                       # recovered from the files, no rebuild
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('left inside a batch', r.stderr)
        self.assertNotIn('made again', r.stderr)
        self.assertEqual(len(self.dump('--ticker', 'A')), 60)
        r = self.run_bin('--recover')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(len(self.dump('--ticker', 'A')), 60)
        self.write([item(200, ['A'])])
        self.assertIn('ingested 1', self.run_bin('--once').stdout)       # follows on from the end
        self.assertEqual(len(self.dump('--ticker', 'A')), 61)

    def test_lost_writes_are_found_at_start(self):
        """What a crash can leave even with an even generation (the disk lost writes the kernel had): fewer records
        than the commit block says, an index short of keys, a broken record. The start check remakes the day."""
        self.write([item(k, [f"L{k % 4}"], rating='down_lot') for k in range(40)])
        self.run_bin('--once')
        before = self.dump()
        day_dir = os.path.join(self.var, 'osa_monitor', 'realtime', DAY)
        cf = os.path.join(day_dir, 'commit.bin')
        with open(cf, 'r+b') as h:                                       # the commit block ahead of the records
            m = mmap.mmap(h.fileno(), 4096)
            last = struct.unpack_from('<Q', m, 24)[0]
            struct.pack_into('<QQ', m, 16, last + 5, last + 5)
            m.close()
        r = self.run_bin('--once')                                       # the files are sound: the block follows them
        self.assertIn('commit block reset', r.stderr)
        self.assertNotIn('made again', r.stderr)
        self.assertEqual(self.dump(), before)
        gxd = os.path.join(day_dir, 'events.gxd')                         # a byte of a record changed on disk
        with open(gxd, 'r+b') as h:
            data = h.read()
            k = data.index(b'"title": "item 7"')
            h.seek(k + 11)
            h.write(b'X')
        r = self.run_bin('--once')
        self.assertIn('fails its CRC', r.stderr)
        self.assertEqual(self.dump(), before)
        shutil.copy(os.path.join(day_dir, 'by_rating.btx'), os.path.join(self.tmp, 'r.btx'))
        self.write([item(500, ['L1'], rating='down_lot')])
        self.run_bin('--once')
        shutil.copy(os.path.join(self.tmp, 'r.btx'), os.path.join(day_dir, 'by_rating.btx'))   # an index left behind
        r = self.run_bin('--once')
        self.assertIn('by_rating has', r.stderr)
        self.assertEqual(len(self.dump('--rating', 'down_lot')), 41)

    def test_follow_opens_today_at_once(self):
        """With no new line at all, --follow opens today: the commit block beats (and the journal exists)."""
        self.write([item(k, ['Q']) for k in range(3)])
        self.run_bin('--once')
        cf = os.path.join(self.var, 'osa_monitor', 'realtime', DAY, 'commit.bin')
        p = subprocess.Popen(self.argv('--follow'), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.procs.append(p)
        time.sleep(3.0)
        with open(cf, 'rb') as h:
            raw = h.read(64)
        beat, pid = struct.unpack_from('<qi', raw, 40)
        self.assertLess(time.time() - beat / 1e6, 2.5)
        self.assertEqual(pid, p.pid)
        if self.BACKEND == 'datareel' and not self.EXTRA:
            self.assertTrue(os.path.exists(os.path.join(self.var, 'osa_monitor', 'realtime', DAY, 'news.jnl')))

    def test_kill_9_while_following(self):
        """osa_ingest --follow killed with SIGKILL in the middle of a burst, 25 times: after each restart the
        database holds every line of the day file exactly once, and the gate table agrees with the day file."""
        import random
        import signal
        rnd = random.Random(7)
        lines, k = [], 0
        for rnd_no in range(25):
            p = subprocess.Popen(self.argv('--follow'), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            time.sleep(0.05)
            batch = []
            for j in range(rnd.randint(50, 400)):
                rating = ('up_lot', 'down_lot', 'up_little')[k % 3]
                batch.append(item(k, [f"K{k % 9}"], rating=rating,
                                  when=f"{DAY}T{10 + (k // 3600) % 8:02d}:{(k // 60) % 60:02d}:{k % 60:02d}Z"))
                k += 1
            with open(self.store, 'a') as h:
                for b in batch:
                    h.write(json.dumps(b) + '\n')
                    if rnd.random() < 0.05:
                        h.flush()
            lines += batch
            time.sleep(rnd.uniform(0.0, 0.08))                           # killed somewhere in the batch's writing
            p.send_signal(signal.SIGKILL)
            p.wait(5)
        r = self.run_bin('--once')                                       # the restart: check, remake, catch up
        self.assertEqual(r.returncode, 0, r.stderr)
        got = [x for x in self.dump() if 'event' not in x]
        self.assertEqual(sorted(x['id'] for x in got), sorted(x['id'] for x in lines))      # each line once
        for t in (f"K{i}" for i in range(9)):
            self.assertEqual(len(self.dump('--ticker', t)), sum(1 for x in lines if x['symbols'] == [t]))
        self.assertIn('by_time: %d keys' % len(lines), self.run_bin('--stats', DAY).stdout)
        # the gate table against the day file: per ticker the newest up and down item
        import sys as _sys
        _sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'python' / 'osa_sip'))
        from osa_sip.broker.news_gate import GateTable
        table = GateTable(os.path.join(self.var, 'osa_monitor', 'realtime', 'news_gate.bin'), max_age_sec=3600)
        for t in (f"K{i}" for i in range(9)):
            up, down = table.lookup(t)
            mine = [x for x in lines if x['symbols'] == [t]]
            ups = [x for x in mine if x['rating'] in ('up_lot', 'explode')]
            downs = [x for x in mine if x['rating'] in ('down_lot', 'dumped')]
            newest = lambda xs: max(xs, key=lambda x: (x['time'], x['id']))['time'] if xs else None
            self.assertEqual(up['time'] if up else None, newest(ups), t)
            self.assertEqual(down['time'] if down else None, newest(downs), t)

    def test_day_reader_follows_a_swapped_day(self):
        """11/13/2026 (gxrepl F7 review 5): a gxrepl copy swaps a newer commit of a day in as new files (the old
        commit.bin made odd first, the data files renamed in, the new commit.bin last). A long-lived DayReader (the
        monitor GUIs, osa_news_db) opened on the old files sees its odd commit block, finds commit.bin replaced,
        opens the day again and reads on: every record once, none twice. Needs the test tool osa_day_reader_probe
        (cmake --build B --target osa_day_reader_probe; OSA_DAY_READER_PROBE=path, or cpp/bin)."""
        if self.BACKEND != 'datareel':
            self.skipTest('the DataReel commit block')
        probe = os.environ.get('OSA_DAY_READER_PROBE') or str(BIN.parent / 'osa_day_reader_probe')
        if not os.path.exists(probe):
            self.skipTest('no osa_day_reader_probe (a test tool: build it with --target osa_day_reader_probe)')
        self.write([item(k, ['SWP']) for k in range(5)])
        self.assertEqual(self.run_bin('--once').returncode, 0)
        var_b = os.path.join(self.tmp, 'var_b')                          # the newer commit, made elsewhere
        self.write([item(k, ['SWP']) for k in range(5, 8)])
        r = subprocess.run([str(BIN), '--once', '--backend', self.BACKEND, *self.EXTRA, '--data', self.data,
                            '--var', var_b], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        rt = os.path.join(self.var, 'osa_monitor', 'realtime')
        live, new = os.path.join(rt, DAY), os.path.join(var_b, 'osa_monitor', 'realtime', DAY)
        p = subprocess.Popen([probe, rt, DAY, '6'], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.procs.append(p)
        self.assertEqual(p.stdout.readline().strip(), 'open')
        time.sleep(1)                                                    # it has the 5 records
        with open(os.path.join(live, 'commit.bin'), 'r+b') as h:         # the swap, as gxrepl's stage_swap does it
            h.seek(8)
            g = struct.unpack('<Q', h.read(8))[0]
            h.seek(8)
            h.write(struct.pack('<Q', g + 1 if g % 2 == 0 else g))
            h.flush()
            os.fsync(h.fileno())
        for n in sorted(os.listdir(new)):
            if n != 'commit.bin' and os.path.isfile(os.path.join(new, n)):
                os.rename(os.path.join(new, n), os.path.join(live, n))
        os.rename(os.path.join(new, 'commit.bin'), os.path.join(live, 'commit.bin'))
        out, err = p.communicate(timeout=30)
        self.assertEqual(p.returncode, 0, err)
        last = out.strip().splitlines()[-1]
        self.assertEqual(last, 'records 8 last_seq 8 reopens 1 unique 8', out)   # before the fix: "records 5 ... reopens 0"

    def test_day_reader_after_a_rebuild_that_renumbers_the_day(self):
        """11/13/2026 (trading review of the F7 readers): a dead writer's day is made again (--recover / a rebuild)
        and its records come out numbered differently (here: 3 new items first, then the 5 the reader had). A
        long-lived DayReader that opens it again reads on by record identity, not by sequence: the 3 new records
        once, the 5 it had not again (by sequence it would skip the new ones and give the old ones twice)."""
        if self.BACKEND != 'datareel':
            self.skipTest('the DataReel commit block')
        probe = os.environ.get('OSA_DAY_READER_PROBE') or str(BIN.parent / 'osa_day_reader_probe')
        if not os.path.exists(probe):
            self.skipTest('no osa_day_reader_probe (a test tool: build it with --target osa_day_reader_probe)')
        old = [item(k, ['RNB']) for k in range(5)]
        new = [item(k, ['RNB']) for k in range(5, 8)]
        self.write(old)
        self.assertEqual(self.run_bin('--once').returncode, 0)
        data_b = os.path.join(self.tmp, 'data_b')             # the rebuilt day: the same items, new ones first
        store_b = os.path.join(data_b, 'news', 'store', DAY, 'news.jsonl')
        os.makedirs(os.path.dirname(store_b))
        os.makedirs(os.path.join(data_b, 'news', 'hot'))
        self.write(new + old, store_b)
        var_b = os.path.join(self.tmp, 'var_b')
        r = subprocess.run([str(BIN), '--once', '--backend', self.BACKEND, *self.EXTRA, '--data', data_b,
                            '--var', var_b], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        rt = os.path.join(self.var, 'osa_monitor', 'realtime')
        live, rebuilt = os.path.join(rt, DAY), os.path.join(var_b, 'osa_monitor', 'realtime', DAY)
        p = subprocess.Popen([probe, rt, DAY, '6'], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.procs.append(p)
        self.assertEqual(p.stdout.readline().strip(), 'open')
        time.sleep(1)
        with open(os.path.join(live, 'commit.bin'), 'r+b') as h:     # the dead writer's day: odd
            h.seek(8)
            g = struct.unpack('<Q', h.read(8))[0]
            h.seek(8)
            h.write(struct.pack('<Q', g + 1 if g % 2 == 0 else g))
        for n in sorted(os.listdir(rebuilt)):
            if n != 'commit.bin' and os.path.isfile(os.path.join(rebuilt, n)):
                os.rename(os.path.join(rebuilt, n), os.path.join(live, n))
        os.rename(os.path.join(rebuilt, 'commit.bin'), os.path.join(live, 'commit.bin'))
        out, err = p.communicate(timeout=30)
        self.assertEqual(p.returncode, 0, err)
        # 8 records given, 8 distinct; the last one given is the rebuilt day's record 3 (the new items came first)
        self.assertEqual(out.strip().splitlines()[-1], 'records 8 last_seq 3 reopens 1 unique 8', out)

    def test_reads_wait_for_a_busy_writer(self):
        """11/13/2026 (--busy-wait): a read finding the day inside a batch (an odd generation) waits up to
        --busy-wait seconds (default 10) instead of giving up after ~1 s; 0 = one try; a batch that ends while it
        waits is read whole."""
        if self.BACKEND != 'datareel':
            self.skipTest('the DataReel commit block')
        self.write([item(k, ['BW']) for k in range(5)])
        self.assertEqual(self.run_bin('--once').returncode, 0)
        cb = os.path.join(self.var, 'osa_monitor', 'realtime', DAY, 'commit.bin')

        def set_odd(odd):
            with open(cb, 'r+b') as h:
                h.seek(8)
                g = struct.unpack('<Q', h.read(8))[0]
                g = (g | 1) if odd else (g + 1 if g % 2 else g)
                h.seek(8)
                h.write(struct.pack('<Q', g))
        raw = lambda *a: subprocess.run(self.argv('--dump', DAY, '--ticker', 'BW', *a), capture_output=True, text=True)
        set_odd(True)
        t0 = time.time(); r = raw('--busy-wait', '0'); d0 = time.time() - t0
        self.assertEqual(r.returncode, 2, r.stderr)
        t0 = time.time(); r = raw('--busy-wait', '1.5'); d15 = time.time() - t0
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertGreaterEqual(d15, 1.4)
        self.assertIn('busy for 1.5 s', r.stderr)
        self.assertLess(d0, d15 - 0.5)          # 11/14: one try, measured against the 1.5 s wait (start-up cancels)
        # 11/14: a bad value is refused (exit 64), never quietly 0
        for bad in ('abc', '10s', '-1', 'inf', 'nan', '1e9', ''):
            r = raw('--busy-wait', bad)
            self.assertEqual(r.returncode, 64, f'--busy-wait {bad!r}: {r.stderr}')
        r = raw('--busy-wait=2.5x')
        self.assertEqual(r.returncode, 64, r.stderr)
        res = {}
        th = threading.Thread(target=lambda: res.update(r=raw()))      # the default 10 s
        t0 = time.time()
        th.start()
        time.sleep(1.0)
        set_odd(False)                                                  # the batch ends
        th.join(30)
        self.assertFalse(th.is_alive(), 'the default --busy-wait read did not end within 30 s')
        self.assertIn('r', res, 'the --dump thread raised before it ran')
        self.assertEqual(res['r'].returncode, 0, res['r'].stderr)
        self.assertEqual(len(res['r'].stdout.splitlines()), 5)
        self.assertLess(time.time() - t0, 10)

    def test_rebuild_index_makes_the_same_indexes(self):
        """11/10/2026: --rebuild-index DAY_DIR remakes the five indexes from events.gxd alone (each record's keys
        remade the way the writer made them; trade accounts and losers tags from sources.json): every query
        answers the same as before, for news items, hot events, trade ledgers and snapshots. A day in a batch
        (an odd generation) is refused (exit 3). gxrepl runs it on a copy (derived = by_*.btx)."""
        if self.BACKEND != 'datareel':
            self.skipTest('the DataReel indexes')
        rows = [item(k, [f"T{k % 7}", 'MENT'], rating=('up_lot', 'down_lot', 'up_little')[k % 3],
                     subjects=[f"T{k % 7}"], apis=('finviz', 'alpaca') if k % 2 else ('sec',)) for k in range(120)]
        self.write(rows)
        self.write([{'event': 'hot', 'key': f"{5:016x}:T5", 'symbol': 'T5', 'rating': 'down_lot',
                     'published': f"{DAY}T14:05:00Z", 'seen': f"{DAY}T14:06:00Z"},
                    {'event': 'checked', 'key': f"{5:016x}:T5", 'symbol': 'T5', 'rating_after': 'dumped',
                     'checked': f"{DAY}T14:06:01Z"}], self.events)
        paper = os.path.join(self.data, 'trading', 'webull', 'paper', f"{DAY}.jsonl")
        night = os.path.join(self.data, 'trading', 'webull', 'paper', 'night', f"{DAY}.jsonl")
        core = os.path.join(self.data, 'cores', 'dev1', 'trading', 'webull', 'virtual', f"{DAY}.jsonl")
        for p in (paper, night, core):
            os.makedirs(os.path.dirname(p), exist_ok=True)
        self.write([{'time': f"{DAY}T09:40:00", 'event': 'refused', 'ticker': 'AAA', 'reason': 'x'},
                    {'time': f"{DAY}T09:41:00", 'event': 'placed', 'intent': {'ticker': 'BBB', 'side': 'BUY',
                     'client_order_id': 'osaBBBb1', 'quantity': 10}},
                    {'time': f"{DAY}T19:55:00", 'event': 'flattened', 'sold': ['BBB 10', 'CCC 5']}], paper)
        self.write([{'time': f"{DAY}T20:01:00", 'event': 'refused', 'ticker': 'AAA', 'reason': 'y'}], night)
        self.write([{'time': f"{DAY}T09:42:00", 'event': 'refused', 'ticker': 'AAA', 'reason': 'z'}], core)
        self.snap_files(2)
        r = self.run_bin('--once')
        self.assertEqual(r.returncode, 0, r.stderr)
        queries = [(), ('--ticker', 'T3'), ('--ticker', 'MENT'), ('--ticker', 'AAA'), ('--ticker', 'CCC'),
                   ('--rating', 'down_lot'), ('--source', 'finviz'), ('--source', 'sec'), ('--source', 'hot:checked'),
                   ('--source', 'paper'), ('--source', 'paper-night'), ('--source', 'core:dev1'),
                   ('--source', 'ev:refused'), ('--source', 'snapshot:hot_list'), ('--source', 'snapshot:runners'),
                   ('--source', 'snapshot:news_status'), ('--id', f"{5:016x}")]
        before = {q: self.dump(*q) for q in queries}
        # 11/13/2026: "beat N s ago" is the writer's heartbeat age (a load-timed value, 0 or 1 across a second): masked
        unbeat = lambda t: re.sub(r'beat \d+ s ago', 'beat N s ago', t)
        stats = unbeat(self.run_bin('--stats', DAY).stdout)
        self.assertTrue(before[('--source', 'core:dev1')] and before[('--source', 'snapshot:runners')])
        d = os.path.join(self.var, 'osa_monitor', 'realtime', DAY)
        for n in ('by_time', 'by_ticker', 'by_rating', 'by_source', 'by_id'):
            os.remove(os.path.join(d, n + '.btx'))
        r = subprocess.run([str(BIN), '--rebuild-index', d], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('rebuilt', r.stdout)
        for q in queries:
            self.assertEqual(self.dump(*q), before[q], q)
        self.assertEqual(unbeat(self.run_bin('--stats', DAY).stdout), stats)
        # In a batch (odd generation): refused, the indexes left alone
        import struct
        cb = os.path.join(d, 'commit.bin')
        with open(cb, 'r+b') as f:
            f.seek(8); g = struct.unpack('<Q', f.read(8))[0]; f.seek(8); f.write(struct.pack('<Q', g + 1))
        r = subprocess.run([str(BIN), '--rebuild-index', d], capture_output=True, text=True)
        self.assertEqual(r.returncode, 3, r.stderr)
        with open(cb, 'r+b') as f:
            f.seek(8); f.write(struct.pack('<Q', g))

    def test_rebuild_index_waits_for_a_lagging_sources_json(self):
        """11/14/2026: on a gxrepl copy sources.json arrives by its own scan and can lag the first batch of a new
        trade ledger. --rebuild-index then must not guess the ledger's account (the empty path gave trades the
        by_source key ":" in indexes stamped as sound): exit 3 (gxrepl tries again later), nothing replaced or
        stamped; once sources.json lists the file, the rebuild is whole (paper keys, no ":" keys)."""
        if self.BACKEND != 'datareel':
            self.skipTest('the DataReel indexes')
        self.write([item(k, ['NEWS']) for k in range(5)])
        paper = os.path.join(self.data, 'trading', 'webull', 'paper', f"{DAY}.jsonl")
        os.makedirs(os.path.dirname(paper), exist_ok=True)
        self.write([{'time': f"{DAY}T09:40:00", 'event': 'refused', 'ticker': 'AAA', 'reason': 'x'},
                    {'time': f"{DAY}T09:41:00", 'event': 'refused', 'ticker': 'BBB', 'reason': 'y'}], paper)
        self.assertEqual(self.run_bin('--once').returncode, 0)
        paper_before = self.dump('--source', 'paper')
        self.assertEqual(len(paper_before), 2)
        d = os.path.join(self.var, 'osa_monitor', 'realtime', DAY)
        sj = os.path.join(self.var, 'osa_monitor', 'realtime', 'sources.json')
        full = open(sj).read()
        lagging = json.loads(full)
        lagging['sources'] = [e for e in lagging['sources'] if not e['path'].endswith(os.path.join('paper', f"{DAY}.jsonl"))]
        self.assertLess(len(lagging['sources']), len(json.loads(full)['sources']))
        with open(sj, 'w') as f:
            json.dump(lagging, f)
        files = {n: open(os.path.join(d, n), 'rb').read() for n in os.listdir(d) if n.endswith('.btx')}
        stamp = os.path.join(d, 'derived.stamp')
        had_stamp = open(stamp).read() if os.path.exists(stamp) else None
        r = subprocess.run([str(BIN), '--rebuild-index', d, '--stamp-lsn', '7'], capture_output=True, text=True)
        self.assertEqual(r.returncode, 3, r.stderr)
        self.assertIn('does not list yet', r.stderr)
        for n, b in files.items():
            self.assertEqual(open(os.path.join(d, n), 'rb').read(), b, n + ' replaced')
        self.assertEqual(open(stamp).read() if os.path.exists(stamp) else None, had_stamp)
        self.assertFalse([n for n in os.listdir(d) if n.endswith('.rebuild')])
        with open(sj, 'w') as f:                                # sources.json catches up
            f.write(full)
        r = subprocess.run([str(BIN), '--rebuild-index', d, '--stamp-lsn', '7'], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.dump('--source', 'paper'), paper_before)
        self.assertEqual(self.dump('--source', ':'), [])
        self.assertTrue(open(stamp).read().startswith('gen '))
        marker = os.path.join(self.var, 'osa_monitor', 'realtime', '.osa_unlisted', DAY)
        self.assertFalse(os.path.exists(marker))                # a whole rebuild leaves no marker
        # The cap: sources.json can lose entries for good (an unreadable one starts again empty), so the wait ends
        # after OSA_REBUILD_UNLISTED_MAX_SEC (here 0): built without that key, WARN, marker "allowed"
        with open(sj, 'w') as f:
            json.dump(lagging, f)
        env = dict(os.environ, OSA_REBUILD_UNLISTED_MAX_SEC='0')
        r = subprocess.run([str(BIN), '--rebuild-index', d, '--stamp-lsn', '7'], capture_output=True, text=True, env=env)
        self.assertEqual(r.returncode, 3, r.stderr)              # the first wait starts the clock
        self.assertTrue(open(marker).read().startswith('waiting '))
        r = subprocess.run([str(BIN), '--rebuild-index', d, '--stamp-lsn', '7'], capture_output=True, text=True, env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('source key "unlisted" instead of their account/session', r.stderr)
        self.assertTrue(open(marker).read().startswith('allowed '))
        self.assertEqual(self.dump('--source', 'paper'), [])     # never ":", never a guess
        self.assertEqual(self.dump('--source', ':'), [])
        self.assertEqual(len(self.dump('--source', 'unlisted')), 2)
        self.assertEqual(len(self.dump('--ticker', 'AAA')), 1)  # every other key is there
        self.assertEqual(len(self.dump('--source', 'ev:refused')), 2)
        # (review M1) the next batch's rebuild, still lagging, does not wait another cap for the same file
        r = subprocess.run([str(BIN), '--rebuild-index', d, '--stamp-lsn', '8'], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(open(marker).read().startswith('allowed '))
        with open(sj, 'w') as f:                                # listed again: a rebuild makes the keys whole
            f.write(full)
        r = subprocess.run([str(BIN), '--rebuild-index', d, '--stamp-lsn', '7'], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.dump('--source', 'paper'), paper_before)
        self.assertFalse(os.path.exists(marker))

    def test_takeover_never_waits_for_sources_json(self):
        """11/14/2026: a take over (the writer opening a gxrepl copy) whose sources.json lacks a trade ledger's entry
        (it never came before the primary went) opens the day anyway: the trade's other keys are built, its account
        key is "unlisted" (never ":"), a loud WARNING names the source file, and a marker makes the indexes a
        derived_problem (a rebuild) once sources.json lists the file."""
        if self.BACKEND != 'datareel':
            self.skipTest('the DataReel indexes')
        self.write([item(k, ['NEWS']) for k in range(5)])
        paper = os.path.join(self.data, 'trading', 'webull', 'paper', f"{DAY}.jsonl")
        os.makedirs(os.path.dirname(paper), exist_ok=True)
        self.write([{'time': f"{DAY}T09:40:00", 'event': 'refused', 'ticker': 'AAA', 'reason': 'x'}], paper)
        self.assertEqual(self.run_bin('--once').returncode, 0)
        rt = os.path.join(self.var, 'osa_monitor', 'realtime')
        d = os.path.join(rt, DAY)
        sj = os.path.join(rt, 'sources.json')
        full = json.loads(open(sj).read())
        lagging = dict(full)
        lagging['sources'] = [e for e in full['sources'] if not e['path'].endswith(os.path.join('paper', f"{DAY}.jsonl"))]
        with open(sj, 'w') as f:
            json.dump(lagging, f)
        os.rename(paper, paper + '.away')                       # the primary's file: not on this node
        for n in os.listdir(d):                                 # the copy AWS holds
            if n.endswith('.jnl') or n.endswith('.btx') or n == 'derived.stamp':
                os.remove(os.path.join(d, n))
        with open(os.path.join(d, 'commit.bin'), 'rb') as h:
            h.seek(8)
            gen = int.from_bytes(h.read(8), 'little')
        units = os.path.join(rt, '.gxrepl', 'units')
        os.makedirs(units)
        with open(os.path.join(units, '_' + DAY), 'w') as h:
            h.write(f"log {gen} 42\n")
        r = self.run_bin('--once')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn('REFUSED', r.stderr)
        self.assertIn('source key "unlisted" instead of their account/session', r.stderr)
        marker = os.path.join(rt, '.osa_unlisted', DAY)
        self.assertTrue(open(marker).read().startswith('allowed '))
        self.assertEqual(self.dump('--source', 'paper'), [])
        self.assertEqual(self.dump('--source', ':'), [])
        self.assertEqual(len(self.dump('--source', 'unlisted')), 1)
        self.assertEqual(len(self.dump('--ticker', 'AAA')), 1)
        self.assertEqual(len(self.dump('--ticker', 'NEWS')), 5)
        # (review H0) the source index the lost entry had is never handed to a new file
        gone = {e['index'] for e in full['sources']} - {e['index'] for e in lagging['sources']}
        self.assertEqual(len(gone), 1)
        live = os.path.join(self.data, 'trading', 'webull', 'live', f"{DAY}.jsonl")
        os.makedirs(os.path.dirname(live), exist_ok=True)
        self.write([{'time': f"{DAY}T10:00:00", 'event': 'refused', 'ticker': 'ZZZ', 'reason': 'n'}], live)
        self.assertEqual(self.run_bin('--once').returncode, 0)
        now = {e['path']: e['index'] for e in json.loads(open(sj).read())['sources']}
        self.assertIn(live, now)
        self.assertNotIn(now[live], gone)
        self.assertEqual(len(self.dump('--source', 'live')), 1)

    def test_rebuild_index_of_a_folder_gone_is_later(self):
        """11/14/2026: --rebuild-index of a day folder that is gone (the late pass archived again a day it reopened for
        late lines while gxrepl's copy rebuilt it) exits 3, "later", not 1: gxrepl retries without a FAILED state, and
        the copy's seal goes with the folder. A folder that is there but broken stays a failure (1)."""
        if self.BACKEND != 'datareel':
            self.skipTest('the DataReel indexes')
        self.write([item(k, ['GONE']) for k in range(3)])
        self.assertEqual(self.run_bin('--once').returncode, 0)
        rt = os.path.join(self.var, 'osa_monitor', 'realtime')
        d = os.path.join(rt, DAY)
        moved = d + '.archived'
        os.rename(d, moved)                                       # the re-archive: the whole folder moves away
        r = subprocess.run([str(BIN), '--rebuild-index', d], capture_output=True, text=True)
        self.assertEqual(r.returncode, 3, r.stderr)
        self.assertIn('is gone', r.stderr)
        os.rename(moved, d)
        os.remove(os.path.join(d, 'events.gxd'))                  # there, but broken: still a failure
        r = subprocess.run([str(BIN), '--rebuild-index', d], capture_output=True, text=True)
        self.assertEqual(r.returncode, 1, r.stderr)

    def test_rebuild_is_the_same(self):
        self.write([item(k, [f"R{k % 5}"], rating='down_little') for k in range(120)])
        self.run_bin('--once')
        before = self.dump()
        r = self.run_bin('--rebuild', DAY)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.dump(), before)
        self.assertIn('ingested 0', self.run_bin('--once').stdout)       # the follow offsets kept

    # ---- snapshots (KIND_HOT_STATE / _NEWS_STATUS / _RUNNERS) ----
    def snap_files(self, n=1):
        self.hot_list = os.path.join(self.data, 'news', 'hot', 'hot_list.json')
        self.runners = os.path.join(self.data, 'news', 'hot', 'runners.json')
        self.state = os.path.join(self.var, 'osa_news_manager', 'state.json')
        os.makedirs(os.path.dirname(self.state), exist_ok=True)
        self.put(self.hot_list, {'items': [{'id': f"{k:016x}", 'symbol': f"H{k}", 'rating': 'up_lot'} for k in range(n)]})
        self.put(self.runners, {'runners': [{'symbol': 'RUN', 'move': 0.2}]})
        self.put(self.state, {'pid': 1, 'apis': {'finviz': 'ok'}})

    def put(self, path, doc):
        tmp = path + '.tmp'
        with open(tmp, 'w') as h:
            json.dump(doc, h)
        os.replace(tmp, path)
        st = os.stat(path)                                      # a new mtime even inside the same second
        os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 1000))

    def snaps(self, tag):
        return self.dump('--source', f"snapshot:{tag}")

    def test_snapshots_only_on_change(self):
        self.write([item(1, ['AAA'])])
        self.snap_files(2)
        self.run_bin('--once')
        self.assertEqual([len(d['items']) for d in self.snaps('hot_list')], [2])
        self.assertEqual(self.snaps('news_status'), [{'pid': 1, 'apis': {'finviz': 'ok'}}])
        self.assertEqual(self.snaps('runners'), [{'runners': [{'symbol': 'RUN', 'move': 0.2}]}])
        self.run_bin('--once')                                  # nothing changed: nothing written
        self.snap_files(2)                                      # rewritten, the same content
        self.run_bin('--once')
        self.assertEqual(len(self.snaps('hot_list')), 1)
        self.snap_files(3)                                      # a new item
        self.run_bin('--once')
        self.assertEqual([len(d['items']) for d in self.snaps('hot_list')], [2, 3])
        self.assertEqual(len(self.snaps('runners')), 1)
        self.assertEqual(len([r for r in self.dump() if 'title' in r]), 1)        # the news item, once

    def test_hot_list_snapshot_gap(self):
        # 12/08: the hot list is snapshotted at most once a minute (OSA_INGEST_HOT_GAP_SEC); the other files at once
        os.environ['OSA_INGEST_HOT_GAP_SEC'] = '60'
        try:
            self.write([item(1, ['AAA'])])
            self.snap_files(2)
            self.run_bin('--once')
            self.snap_files(3)                                  # a new item, within the minute
            self.run_bin('--once')
            self.assertEqual([len(d['items']) for d in self.snaps('hot_list')], [2])
        finally:
            os.environ['OSA_INGEST_HOT_GAP_SEC'] = '0'

    def realtime_root(self):
        return os.path.join(self.var, 'osa_monitor', 'realtime')

    def with_env(self, **kv):
        old = {k: os.environ.get(k) for k in kv}
        os.environ.update({k: str(v) for k, v in kv.items()})
        def restore():
            for k, v in old.items():
                if v is None: os.environ.pop(k, None)
                else: os.environ[k] = v
        self.addCleanup(restore)

    def test_restart_seeds_from_snap_state_not_the_day(self):
        """12/09 (the 12/08 18:39 freeze: a start read a 27.6 GB day): a start takes the last snapshots from
        realtime/snap_state.json; with the day scan turned off entirely, a restart still writes nothing twice."""
        self.write([item(1, ['AAA'])])
        self.snap_files(2)
        self.run_bin('--once')
        state = os.path.join(self.realtime_root(), 'snap_state.json')
        self.assertTrue(os.path.exists(state))
        with open(state) as h:
            doc = json.load(h)
        self.assertEqual(doc['day'], DAY)
        self.assertIn('snapshot:hot_list', doc['snaps'])
        self.with_env(OSA_INGEST_SEED_SCAN_MAX_MB='-1')                # no scan at all
        for _ in range(2):
            self.run_bin('--once')
        self.snap_files(2)                                           # rewritten, the same content
        self.run_bin('--once')
        for t in ('hot_list', 'news_status', 'runners'):
            self.assertEqual(len(self.snaps(t)), 1, t)
        self.snap_files(3)                                           # a real change: written
        self.run_bin('--once')
        self.assertEqual([len(d['items']) for d in self.snaps('hot_list')], [2, 3])

    def test_restart_without_snap_state_scans_only_a_small_day(self):
        """no (or another day's) snap_state.json: a day under OSA_INGEST_SEED_SCAN_MAX_MB is scanned as before (no
        repeat); a bigger day is not read, and the first snapshots repeat once at most."""
        self.write([item(1, ['AAA'])])
        self.snap_files(2)
        self.run_bin('--once')
        state = os.path.join(self.realtime_root(), 'snap_state.json')
        with open(state, 'w') as h:
            json.dump({'day': '2000-01-01', 'snaps': {}}, h)           # another day's state: not used
        self.run_bin('--once')
        self.assertEqual(len(self.snaps('hot_list')), 1)               # the small day was scanned
        os.remove(state)
        self.with_env(OSA_INGEST_SEED_SCAN_MAX_MB='-1')
        r = self.run_bin('--once')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('not scanned', r.stderr)
        self.assertEqual(len(self.snaps('hot_list')), 2)               # one repeat, no more
        self.run_bin('--once')
        self.assertEqual(len(self.snaps('hot_list')), 2)

    @staticmethod
    def hot_apply(doc, d):
        """osa_hot_delta.h hot_apply in Python: a delta on the hot list before it"""
        items = {e['key']: e for e in doc.get('items', [])}
        order = [e['key'] for e in doc.get('items', [])]
        for k in d.get('remove', []):
            del items[k]
        added = []
        for e in d.get('upsert', []):
            if e['key'] not in items:
                added.append(e['key'])
            items[e['key']] = e
        if 'order' in d:
            order = d['order']
        else:
            order = [k for k in order if k in items and k not in added] + added
        out = dict(d.get('top', {}))
        if 'items' in doc or order:
            out['items'] = [items[k] for k in order]
        return out

    def keyed_hot(self, n, checked=()):
        return {'updated': f"t{n}-{len(checked)}",
                'items': [{'key': f"k{k}", 'id': f"{k:016x}", 'symbol': f"H{k}", 'rating': 'up_lot', 'pad': 'p' * 2000,
                           **({'check': {'verdict': 'ok'}} if k in checked else {})} for k in range(n)]}

    def test_hot_list_deltas_while_following(self):
        """12/09: a following writer writes the hot list whole once, then only what changed (KIND_HOT_DELTA,
        snapshot:hot_delta); the whole copy and the deltas after it make the file exactly"""
        self.write([item(1, ['AAA'])])
        self.snap_files(1)
        self.put(self.hot_list, self.keyed_hot(50))
        p = subprocess.Popen(self.argv('--follow'), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.procs.append(p)

        def count(tag):                                             # -1 while the day isn't there yet
            r = self.run_bin('--dump', DAY, '--source', f"snapshot:{tag}")
            return len([x for x in r.stdout.splitlines() if x.strip()]) if r.returncode == 0 else -1

        def wait_for(pred, secs=20):
            end = time.time() + secs
            while time.time() < end:
                if pred():
                    return True
                time.sleep(0.1)
            return False
        self.assertTrue(wait_for(lambda: count('hot_list') == 1))
        docs = [self.keyed_hot(50, checked={3}), self.keyed_hot(52, checked={3, 7}), self.keyed_hot(40, checked={7})]
        moved = self.keyed_hot(40, checked={7})
        moved['items'] = moved['items'][::-1]                           # the same entries, another order
        docs.append(moved)
        for i, d in enumerate(docs):
            self.put(self.hot_list, d)
            self.assertTrue(wait_for(lambda: count('hot_delta') == i + 1), i)
        self._stop(p)
        full = self.snaps('hot_list')
        deltas = self.snaps('hot_delta')
        self.assertEqual(len(full), 1)
        self.assertEqual(len(deltas), 4)
        self.assertIn('order', deltas[3])
        self.assertNotIn('order', deltas[0])
        doc = full[0]
        for d, want in zip(deltas, docs):
            self.assertLess(len(json.dumps(d)), len(json.dumps(want)) // 2)
            doc = self.hot_apply(doc, d)
            self.assertEqual(doc, want)
        self.run_bin('--once')                                          # a restart, nothing changed: nothing written
        self.assertEqual((len(self.snaps('hot_list')), len(self.snaps('hot_delta'))), (1, 4))
        self.put(self.hot_list, self.keyed_hot(41))                     # a change after a restart: a whole copy
        self.run_bin('--once')
        self.assertEqual((len(self.snaps('hot_list')), len(self.snaps('hot_delta'))), (2, 4))

    def test_compact_hot_turns_a_past_day_into_deltas(self):
        """12/09 (12/08 was 27 GB of whole hot list copies): --compact-hot DAY makes a past day again with its news
        and every snapshot, the hot list's whole copies after the first as changes-only records that replay to each
        copy exactly; the old day is kept in realtime_compacted/"""
        y = time.strftime('%Y-%m-%d', time.localtime(time.time() - 86400))
        now = f"{y}T15:00:00Z"
        ystore = os.path.join(self.data, 'news', 'store', y, 'news.jsonl')
        os.makedirs(os.path.dirname(ystore), exist_ok=True)
        self.write([item(k, ['CMP'], when=f"{y}T14:{k:02d}:00Z") for k in range(20)], ystore)
        self.snap_files(1)
        docs = [self.keyed_hot(30), self.keyed_hot(30, checked={2}), self.keyed_hot(32, checked={2, 5}),
                self.keyed_hot(25, checked={5})]
        moved = self.keyed_hot(25, checked={5})
        moved['items'] = moved['items'][::-1]
        docs.append(moved)
        for i, d in enumerate(docs):
            self.put(self.hot_list, d)
            self.put(self.runners, {'runners': [{'symbol': 'RUN', 'move': i}]})
            r = self.run_bin('--once', '--now', now)
            self.assertEqual(r.returncode, 0, r.stderr)

        def snaps(tag):
            r = self.run_bin('--dump', y, '--source', f"snapshot:{tag}")
            self.assertEqual(r.returncode, 0, r.stderr)
            return [json.loads(x) for x in r.stdout.splitlines() if x.strip()]

        def items():
            r = self.run_bin('--dump', y, '--ticker', 'CMP')
            return sorted(json.loads(x)['id'] for x in r.stdout.splitlines() if x.strip())
        self.assertEqual(len(snaps('hot_list')), 5)
        before_items, before_runners = items(), snaps('runners')
        self.assertEqual(len(before_items), 20)
        argv = [str(BIN), '--compact-hot', y, '--backend', self.BACKEND, *self.EXTRA, '--data', self.data, '--var', self.var]
        r = subprocess.run(argv, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('1 whole + 4 changes-only', r.stdout)
        self.assertTrue(os.path.isdir(os.path.join(self.var, 'osa_monitor', 'realtime_compacted', y)))
        full, deltas = snaps('hot_list'), snaps('hot_delta')
        self.assertEqual((len(full), len(deltas)), (1, 4))
        doc = full[0]
        self.assertEqual(doc, docs[0])
        for d, want in zip(deltas, docs[1:]):
            doc = self.hot_apply(doc, d)
            self.assertEqual(doc, want)
        self.assertEqual(items(), before_items)
        self.assertEqual(snaps('runners'), before_runners)
        r = subprocess.run(argv, capture_output=True, text=True)          # the old day is still aside: refused
        self.assertEqual(r.returncode, 1)
        self.assertEqual(subprocess.run([str(BIN), '--compact-hot', DAY, '--data', self.data, '--var', self.var],
                                        capture_output=True, text=True).returncode, 2)   # today: never
        for bad in ('../../abcd', '2026/12/01', '20261201xx'):                              # YYYY-MM-DD only (W1)
            self.assertEqual(subprocess.run([str(BIN), '--compact-hot', bad, '--data', self.data, '--var', self.var],
                                            capture_output=True, text=True).returncode, 2)
        self.assertEqual(self.run_bin('--once').returncode, 0)          # the writer goes on

    def test_snapshot_size_cap(self):
        self.write([item(1, ['AAA'])])
        self.snap_files(1)
        self.put(self.hot_list, {'items': [{'id': 'x', 'pad': 'z' * (5 << 20)}]})
        r = self.run_bin('--once')
        self.assertIn('no snapshot', r.stderr)
        self.assertEqual(self.snaps('hot_list'), [])
        self.assertEqual(len(self.snaps('runners')), 1)          # the others still written

    def test_rebuild_equals_incremental_with_snapshots(self):
        self.write([item(k, [f"R{k % 5}"]) for k in range(40)])
        self.snap_files(1)
        self.run_bin('--once')
        self.snap_files(4)
        self.write([item(k, [f"R{k % 5}"]) for k in range(40, 60)])
        self.run_bin('--once')
        items = [r for r in self.dump() if 'title' in r]
        last = {t: self.snaps(t)[-1] for t in ('hot_list', 'news_status', 'runners')}
        r = self.run_bin('--rebuild', DAY)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual([r for r in self.dump() if 'title' in r], items)         # the items the same
        for t, doc in last.items():                                             # today's state again (once)
            self.assertEqual(self.snaps(t), [doc], t)
        self.assertIn('ingested 0', self.run_bin('--once').stdout)

    def status_doc(self, i, available='yes', pad=0):
        return {'now': 1000 + i, 'pid': 1, 'apis': {'finviz': {'available': available, 'last_start': 900 + i,
                                                               'next_due': 960 + i, 'running': i % 2 == 0,
                                                               'items_today': 10 * i, 'errors_today': i // 3,
                                                               'last_error_time': 800 + i // 3,
                                                               'day': '2026-11-01'}},
                'watch': {'named': 40 + i % 7},
                'gate': {'ok': True, 'checked': 999 + i}, 'pad': 'x' * pad}

    def put_at(self, path, doc, epoch):
        with open(path, 'w') as h:
            json.dump(doc, h)
        os.utime(path, (epoch, epoch))

    def test_status_snapshots_bounded(self):
        """state.json rewritten every second for 5 minutes (its file time as the clock): the timings alone give a
        snapshot at most every 60 s; a real change (an API turns unavailable) is written at once."""
        self.write([item(1, ['AAA'])])
        self.snap_files(1)
        base = int(time.time()) - 400
        for i in range(300):
            self.put_at(self.state, self.status_doc(i, 'no' if i >= 150 else 'yes'), base + i)
            r = self.run_bin('--once')
            self.assertEqual(r.returncode, 0, r.stderr)
        docs = self.snaps('news_status')
        self.assertLessEqual(len(docs), 300 // 60 + 2, [d['now'] for d in docs])
        self.assertGreaterEqual(len(docs), 300 // 60)
        self.assertIn(1150, [d['now'] for d in docs])                 # the change, written at once
        nows = [d['now'] for d in docs if d['apis']['finviz']['available'] == 'yes']
        self.assertTrue(all(b - a >= 60 for a, b in zip(nows, nows[1:])), nows)

    def test_restart_load_stays_flat_as_snapshots_grow(self):
        self.write([item(k, [f"L{k % 5}"]) for k in range(50)])
        self.snap_files(1)
        base = int(time.time()) - 100000

        def once():
            t0 = time.time()
            r = self.run_bin('--once')
            self.assertEqual(r.returncode, 0, r.stderr)
            return time.time() - t0
        once()
        small = min(once() for _ in range(3))
        for i in range(120):                                           # 120 status snapshots of ~60 KB
            self.put_at(self.state, self.status_doc(i, f"v{i}", pad=60000), base + 61 * i)
            once()
        self.assertGreaterEqual(len(self.snaps('news_status')), 120)
        big = min(once() for _ in range(3))
        self.assertLess(big, small + 0.75, (small, big))               # restart cost: not the snapshots

    def test_bad_snapshot_file_read_once(self):
        self.write([item(1, ['AAA'])])
        self.snap_files(1)
        with open(self.hot_list, 'w') as h:
            h.write('{not json')
        for _ in range(3):
            self.assertEqual(self.run_bin('--once').returncode, 0)
        self.assertEqual(self.snaps('hot_list'), [])
        self.put(self.hot_list, {'items': []})                         # fixed: written
        self.run_bin('--once')
        self.assertEqual(self.snaps('hot_list'), [{'items': []}])

    def test_snapshot_reads_stay_whole_while_written(self):
        self.write([item(1, ['AAA'])])
        self.snap_files(1)
        p = subprocess.Popen(self.argv('--follow'), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.procs.append(p)
        time.sleep(1.5)
        stop = threading.Event()
        seen, bad = [], []

        def reader():
            while not stop.is_set():
                r = self.run_bin('--dump', DAY, '--source', 'snapshot:hot_list')
                if r.returncode == 2:
                    continue                                    # busy: try again
                try:
                    docs = [json.loads(x) for x in r.stdout.splitlines() if x.strip()]
                    seen.append([len(d['items']) for d in docs])
                except (ValueError, KeyError) as error:
                    bad.append(str(error))
        t = threading.Thread(target=reader)
        t.start()
        for n in range(2, 30):
            self.snap_files(n)
            time.sleep(0.12)
        time.sleep(6)                                            # the 5 s scan picks up the last change
        stop.set()
        t.join()
        self.assertEqual(bad, [])
        for lens in seen:                                        # each read: whole snapshots, in order
            self.assertEqual(lens, sorted(lens))
        self.assertEqual(seen[-1][-1], 29)

    def test_backfill_of_the_gate_days(self):
        old = time.strftime('%Y-%m-%d', time.localtime(time.time() - 2.5 * 86400))
        path = os.path.join(self.data, 'news', 'store', old, 'news.jsonl')
        os.makedirs(os.path.dirname(path))
        self.write([item(k, ['OLD'], when=f"{old}T15:00:00Z") for k in range(5)], path)
        self.write([item(50, ['NOW'])])
        r = self.run_bin('--once')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(f"rebuilt {old}: 5 records", r.stdout)
        self.assertEqual(len(self.run_bin('--dump', old, '--ticker', 'OLD').stdout.splitlines()), 5)
        self.assertEqual(len(self.dump('--ticker', 'NOW')), 1)                # today still followed
        self.assertIn('ingested 0', self.run_bin('--once').stdout)

    def test_old_days_are_archived(self):
        old = time.strftime('%Y-%m-%d', time.localtime(time.time() - 10 * 86400))
        path = os.path.join(self.data, 'news', 'store', old, 'news.jsonl')
        os.makedirs(os.path.dirname(path))
        self.write([item(k, ['ARC'], when=f"{old}T15:00:00Z") for k in range(4)], path)
        self.assertEqual(self.run_bin('--rebuild', old).returncode, 0)
        rt = os.path.join(self.var, 'osa_monitor', 'realtime')
        self.assertTrue(os.path.isdir(os.path.join(rt, old)))
        self.write([item(9, ['NOW'])])
        r = self.run_bin('--once')                                       # archives what is past the look-back
        self.assertIn('archived', r.stderr)
        self.assertFalse(os.path.isdir(os.path.join(rt, old)))
        y, mo, d = old.split('-')
        store = {'datareel': 'events.gxd', 'sqlite': 'events.sqlite'}[self.BACKEND]
        self.assertTrue(os.path.isfile(os.path.join(self.var, 'osa_monitor', 'archive', y, mo, d, store)))
        self.assertEqual(len(self.run_bin('--dump', old, '--ticker', 'ARC').stdout.splitlines()), 4)   # still read
        self.assertIn('4 records', self.run_bin('--stats', old).stdout)
        self.assertEqual(len(self.dump('--ticker', 'NOW')), 1)


    def wait_for(self, fn, secs=60):         # 11/13/2026: 60 s (was 15): a loaded box
        t0 = time.time()
        while time.time() - t0 < secs:
            if fn():
                return True
            time.sleep(0.1)
        return False

    def test_late_lines_wait_for_the_nightly_late_pass(self):
        """Following, a late line for an archived day is only noted: the day is not reopened, archived or published
        during the day. After 20:30 one late pass adds the lines and archives and publishes each changed day once;
        more late lines that night wait for the next one."""
        old = time.strftime('%Y-%m-%d', time.localtime(time.time() - 5 * 86400))
        path = os.path.join(self.data, 'news', 'store', old, 'news.jsonl')
        os.makedirs(os.path.dirname(path))
        self.write([item(k, ['LATE'], when=f"{old}T15:00:00Z") for k in range(4)], path)
        self.assertEqual(self.run_bin('--rebuild', old).returncode, 0)
        self.write([item(9, ['NOW'])])
        self.assertEqual(self.run_bin('--once').returncode, 0)          # archived and published
        rt = os.path.join(self.var, 'osa_monitor', 'realtime')
        store = {'datareel': 'events.gxd', 'sqlite': 'events.sqlite'}[self.BACKEND]
        pub = os.path.join(self.data, 'db', 'realtime', old, store)
        late = os.path.join(self.var, 'osa_monitor', 'late_pass.json')
        if os.path.exists(late):
            os.remove(late)
        published = os.stat(pub).st_mtime_ns

        def follow(at):
            p = subprocess.Popen(self.argv('--follow'), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                 env=dict(os.environ, OSA_INGEST_LATE_PASS_AT=at))
            self.procs.append(p)
            self.assertTrue(self.wait_for(lambda: os.path.exists(os.path.join(rt, DAY, 'commit.bin'))))
            time.sleep(0.5)
            return p
        p = follow('2359')                                               # the day: before the late pass time
        self.write([item(k, ['LATE'], when=f"{old}T15:30:00Z") for k in range(100, 102)], path)
        self.write([item(10, ['NOW'])])
        self.assertTrue(self.wait_for(lambda: len(self.dump('--ticker', 'NOW')) == 2))
        time.sleep(6)                                                    # a scan or two
        self.assertFalse(os.path.isdir(os.path.join(rt, old)))           # not reopened
        self.assertEqual(os.stat(pub).st_mtime_ns, published)            # not published again
        self.assertEqual(len(self.run_bin('--dump', old, '--ticker', 'LATE').stdout.splitlines()), 4)
        self._stop(p)
        p = follow('0000')                                               # after 20:30: the late pass
        self.assertTrue(self.wait_for(lambda: os.path.exists(late)), 'no late pass')
        with open(late) as h:
            rep = json.load(h)
        self.assertEqual((rep['lines'], rep['days'], rep['date']), (2, [old], DAY))
        self.assertFalse(os.path.isdir(os.path.join(rt, old)))           # archived again at once
        self.assertEqual(len(self.run_bin('--dump', old, '--ticker', 'LATE').stdout.splitlines()), 6)
        again = os.stat(pub).st_mtime_ns
        self.assertNotEqual(again, published)                            # published once
        self.write([item(103, ['LATE'], when=f"{old}T15:40:00Z")], path)
        time.sleep(6)
        self.assertEqual(os.stat(pub).st_mtime_ns, again)                # the next late line waits for tomorrow
        self.assertFalse(os.path.isdir(os.path.join(rt, old)))
        self._stop(p)
        self.assertIn('ingested 1', self.run_bin('--once').stdout)       # --once: a late pass each time
        self.assertEqual(len(self.run_bin('--dump', old, '--ticker', 'LATE').stdout.splitlines()), 7)

    def _gen(self, day):
        with open(os.path.join(self.var, 'osa_monitor', 'realtime', day, 'commit.bin'), 'rb') as h:
            h.seek(8)
            return struct.unpack('<Q', h.read(8))[0]

    def _gate(self, ticker):
        import sys as _sys
        _sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'python' / 'osa_sip'))
        from osa_sip.broker.news_gate import GateTable
        return GateTable(os.path.join(self.var, 'osa_monitor', 'realtime', 'news_gate.bin'),
                         max_age_sec=4 * 86400).lookup(ticker)

    def test_late_lines_of_a_followed_day_are_batched(self):
        """11/13/2026: following, a late line of a day other than today (here yesterday, still in realtime/) goes to
        the news gate at once but waits for the batch commit (--late-batch-sec / OSA_INGEST_LATE_BATCH_SEC): many
        late lines make one commit of their day (the gxrepl copy rebuilt a whole day's indexes per late line,
        about 30 times an hour), today's lines still commit at once, and a writer killed with late lines waiting
        loses nothing and doubles nothing (the restart reads each file on from its day's records)."""
        if self.BACKEND != 'datareel':
            self.skipTest('the DataReel commit block')
        yday = time.strftime('%Y-%m-%d', time.localtime(time.time() - 86400))
        path = os.path.join(self.data, 'news', 'store', yday, 'news.jsonl')
        os.makedirs(os.path.dirname(path))
        self.write([item(k, ['OLD'], when=f"{yday}T15:00:00Z") for k in range(3)], path)
        self.write([item(50, ['NOW'])])
        self.assertEqual(self.run_bin('--once').returncode, 0)
        rt = os.path.join(self.var, 'osa_monitor', 'realtime')
        late_n = lambda: len(self.run_bin('--dump', yday, '--ticker', 'LATE').stdout.splitlines())

        def follow(batch):
            p = subprocess.Popen(self.argv('--follow'), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                 env=dict(os.environ, OSA_INGEST_LATE_BATCH_SEC=str(batch)))
            self.procs.append(p)
            self.assertTrue(self.wait_for(lambda: os.path.exists(os.path.join(rt, DAY, 'commit.bin'))))
            time.sleep(0.5)
            return p
        p = follow(10)
        g0 = self._gen(yday)
        t0 = time.time()
        for k in range(100, 120):                                        # 20 late lines over 4 s
            self.write([item(k, ['LATE'], rating='up_lot', when=f"{yday}T20:{k % 60:02d}:00Z")], path)
            time.sleep(0.2)
        self.write([item(51, ['NOW'])])
        self.assertTrue(self.wait_for(lambda: len(self.dump('--ticker', 'NOW')) == 2))      # today: at once
        self.assertIsNotNone(self._gate('LATE')[0], 'the gate has the late item at once')
        self.assertEqual(self._gate('LATE')[0]['time'], max(f"{yday}T20:{k % 60:02d}:00Z" for k in range(100, 120)))
        if time.time() - t0 < 9:
            self.assertEqual(late_n(), 0, 'late lines committed before the batch')
            self.assertEqual(self._gen(yday), g0, 'the late day committed before the batch')
        self.assertTrue(self.wait_for(lambda: late_n() == 20, secs=60), 'the batch never came')
        self.assertEqual(self._gen(yday), g0 + 2, 'one commit for the 20 late lines')
        # killed with late lines waiting: nothing lost, nothing doubled
        self.write([item(k, ['LATE'], when=f"{yday}T21:{k % 60:02d}:00Z") for k in range(200, 205)], path)
        time.sleep(2)
        p.kill(); p.wait(10)
        self.assertEqual(late_n(), 20)                                   # still waiting when killed
        r = self.run_bin('--once')
        self.assertEqual(r.returncode, 0, r.stderr)
        got = [x['id'] for x in json.loads('[' + ','.join(self.run_bin('--dump', yday, '--ticker', 'LATE')
                                                          .stdout.splitlines()) + ']')]
        self.assertEqual(sorted(got), sorted(f"{k:016x}" for k in [*range(100, 120), *range(200, 205)]))
        # a clean stop commits the waiting lines
        p = follow(3600)
        self.write([item(k, ['LATE'], when=f"{yday}T22:{k % 60:02d}:00Z") for k in range(300, 303)], path)
        time.sleep(6)
        self.assertEqual(late_n(), 25)
        self._stop(p)
        self.assertEqual(late_n(), 28)
        # --late-batch-sec 0: at once, as before
        p = follow(0)
        self.write([item(400, ['LATE'], when=f"{yday}T23:00:00Z")], path)
        self.assertTrue(self.wait_for(lambda: late_n() == 29, secs=60))
        self._stop(p)
        self.assertIn('ingested 0', self.run_bin('--once').stdout)

    def _late_setup(self, days):
        """Followed days (each with 2 lines already ingested), today with 1: returns {day: store path}."""
        paths = {}
        for k, back in enumerate(days):
            d = time.strftime('%Y-%m-%d', time.localtime(time.time() - back * 86400))
            p = os.path.join(self.data, 'news', 'store', d, 'news.jsonl')
            os.makedirs(os.path.dirname(p), exist_ok=True)
            self.write([item(1000 * (k + 1) + i, ['OLD'], when=f"{d}T15:00:00Z") for i in range(2)], p)
            paths[d] = p
        self.write([item(50, ['NOW'])])
        self.assertEqual(self.run_bin('--once').returncode, 0)
        return paths

    def _follow(self, env):
        rt = os.path.join(self.var, 'osa_monitor', 'realtime')
        p = subprocess.Popen(self.argv('--follow'), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             env=dict(os.environ, **env))
        self.procs.append(p)
        self.assertTrue(self.wait_for(lambda: os.path.exists(os.path.join(rt, DAY, 'commit.bin'))))
        time.sleep(0.5)
        return p

    def test_late_batch_review_gate_published_at_once(self):
        """11/13/2026 (SIP review of the late batch, 1): a late line alone (no line of today with it) reaches the
        published news gate at once, not at the batch or the next today line (before: up to 60-600 s)."""
        if self.BACKEND != 'datareel':
            self.skipTest('the DataReel commit block')
        paths = self._late_setup([1])
        (d, path), = paths.items()
        self._follow({'OSA_INGEST_LATE_BATCH_SEC': '3600'})
        self.write([item(7001, ['GATEX'], rating='up_lot', when=f"{d}T20:00:00Z")], path)
        self.assertTrue(self.wait_for(lambda: self._gate('GATEX')[0] is not None, secs=30),
                        'the late up_lot item never reached the published gate')

    def test_late_batch_review_one_commit_per_day(self):
        """(review 2) late lines of 3 followed days arriving interleaved over several scans (with today open: 4 days, 3 kept open)
        commit each day once in the batch (sorted by day), not once per day switch."""
        if self.BACKEND != 'datareel':
            self.skipTest('the DataReel commit block')
        paths = self._late_setup([1, 2, 3])
        g0 = {d: self._gen(d) for d in paths}
        p = self._follow({'OSA_INGEST_LATE_BATCH_SEC': '3600'})
        for i in range(6):                             # a line per day per scan: the queue interleaves the days
            for k, (d, path) in enumerate(sorted(paths.items())):
                self.write([item(5000 + 100 * k + i, ['MIX'], when=f"{d}T21:{i:02d}:00Z")], path)
            time.sleep(1.5)
        self._stop(p)                      # a clean stop commits the batch
        for d in paths:
            self.assertEqual(self._gen(d), g0[d] + 2, (d, 'one commit for its 6 late lines'))
            self.assertEqual(len(self.run_bin('--dump', d, '--ticker', 'MIX').stdout.splitlines()), 6, d)

    def test_late_batch_review_killed_queue_survives_the_day_sliding_out(self):
        """(review 3) killed (-9) with late lines queued for a followed day; the restart comes when that day is no
        longer followed (here --once --now 4 days later): the lines are still added (sources.json never saved past
        a queued line; before: lost)."""
        if self.BACKEND != 'datareel':
            self.skipTest('the DataReel commit block')
        paths = self._late_setup([1])
        (d, path), = paths.items()
        p = self._follow({'OSA_INGEST_LATE_BATCH_SEC': '3600'})
        self.write([item(8000 + i, ['SLIDE'], when=f"{d}T22:{i:02d}:00Z") for i in range(3)], path)
        self.write([item(51, ['NOW'])])                 # a today line: sources.json is saved with the queue
        self.assertTrue(self.wait_for(lambda: len(self.dump('--ticker', 'NOW')) == 2))
        time.sleep(1)
        p.kill(); p.wait(10)
        later = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(time.time() + 4 * 86400))
        r = self.run_bin('--once', '--now', later)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(len(self.run_bin('--dump', d, '--ticker', 'SLIDE').stdout.splitlines()), 3, r.stderr)

    def test_late_batch_review_byte_cap(self):
        """(review 4) the queue is committed at once past OSA_INGEST_LATE_MAX_BYTES (64 MB; 4 KB here), long before
        the batch time."""
        if self.BACKEND != 'datareel':
            self.skipTest('the DataReel commit block')
        paths = self._late_setup([1])
        (d, path), = paths.items()
        g0 = self._gen(d)
        self._follow({'OSA_INGEST_LATE_BATCH_SEC': '3600', 'OSA_INGEST_LATE_MAX_BYTES': '4096'})
        self.write([item(9000 + i, ['CAP'], when=f"{d}T23:{i % 60:02d}:00Z") for i in range(60)], path)
        self.assertTrue(self.wait_for(lambda: self._gen(d) > g0, secs=60), 'no commit before the batch time')
        self.assertTrue(self.wait_for(lambda: len(self.run_bin('--dump', d, '--ticker', 'CAP').stdout.splitlines()) == 60,
                                      secs=60))

    def test_late_batch_review_archive_tick_flushes_only_after_close(self):
        """(review 5) the 10-minute archive check (OSA_INGEST_ARCHIVE_SEC=1 here) commits the queue only after
        20:30 (OSA_INGEST_LATE_PASS_AT): during the day the lines wait for their batch."""
        if self.BACKEND != 'datareel':
            self.skipTest('the DataReel commit block')
        paths = self._late_setup([1])
        (d, path), = paths.items()
        g0 = self._gen(d)
        p = self._follow({'OSA_INGEST_LATE_BATCH_SEC': '3600', 'OSA_INGEST_ARCHIVE_SEC': '1',
                          'OSA_INGEST_LATE_PASS_AT': '2359'})
        self.write([item(9500, ['ARC'], when=f"{d}T23:00:00Z")], path)
        time.sleep(5)                                  # several archive ticks
        self.assertEqual(self._gen(d), g0, 'the archive tick committed the queue during the day')
        self._stop(p)

    def test_late_window_skips_older_days(self):
        """The late pass adds late lines only to archived days up to --late-days (default 14) old; an older day's
        late lines are counted (late_pass.json skipped_days / skipped_lines), the day is not published again, and the
        lines stay in the store file: a wider window adds them from the day's own records."""
        recent = time.strftime('%Y-%m-%d', time.localtime(time.time() - 5 * 86400))
        old = time.strftime('%Y-%m-%d', time.localtime(time.time() - 20 * 86400))
        paths = {}
        for d, t in ((recent, 'NEAR'), (old, 'FAR')):
            paths[d] = os.path.join(self.data, 'news', 'store', d, 'news.jsonl')
            os.makedirs(os.path.dirname(paths[d]))
            self.write([item(k, [t], when=f"{d}T15:00:00Z") for k in range(3)], paths[d])
            self.assertEqual(self.run_bin('--rebuild', d).returncode, 0)
        self.write([item(9, ['NOW'])])
        self.assertEqual(self.run_bin('--once').returncode, 0)          # both archived and published
        store = {'datareel': 'events.gxd', 'sqlite': 'events.sqlite'}[self.BACKEND]
        pub = os.path.join(self.data, 'db', 'realtime', old, store)
        published = os.stat(pub).st_mtime_ns
        late = os.path.join(self.var, 'osa_monitor', 'late_pass.json')
        self.write([item(k, ['NEAR'], when=f"{recent}T15:30:00Z") for k in range(100, 102)], paths[recent])
        self.write([item(k, ['FAR'], when=f"{old}T15:30:00Z") for k in range(200, 202)], paths[old])
        r = self.run_bin('--once')
        self.assertIn('ingested 2', r.stdout, r.stderr)
        with open(late) as h:
            rep = json.load(h)
        self.assertEqual((rep['days'], rep['skipped_days'], rep['skipped_lines'], rep['late_days']),
                         ([recent], [old], 2, 14))
        self.assertIn('not added', r.stderr)
        self.assertEqual(len(self.run_bin('--dump', recent, '--ticker', 'NEAR').stdout.splitlines()), 5)
        self.assertEqual(len(self.run_bin('--dump', old, '--ticker', 'FAR').stdout.splitlines()), 3)
        self.assertEqual(os.stat(pub).st_mtime_ns, published)           # not published again
        r = self.run_bin('--once')                                       # counted once
        with open(late) as h:
            self.assertEqual(json.load(h)['skipped_lines'], 0)
        self.write([item(202, ['FAR'], when=f"{old}T15:40:00Z")], paths[old])
        r = subprocess.run(self.argv('--once') + ['--late-days', '30'], capture_output=True, text=True)
        self.assertIn('ingested 3', r.stdout, r.stderr)                  # the skipped two and the new one
        self.assertEqual(len(self.run_bin('--dump', old, '--ticker', 'FAR').stdout.splitlines()), 6)

    def test_late_append_to_a_5_day_old_file(self):
        """The news store appends a late item (or a merged line) to the day it was published, up to 90 days back:
        osa_ingest follows every open day file, reopens the archived day for the late lines, archives and publishes
        it again, and reads nothing twice (the day's records say how far its file was read). A day it never held
        is not started from late lines."""
        old = time.strftime('%Y-%m-%d', time.localtime(time.time() - 5 * 86400))
        never = time.strftime('%Y-%m-%d', time.localtime(time.time() - 6 * 86400))
        path = os.path.join(self.data, 'news', 'store', old, 'news.jsonl')
        os.makedirs(os.path.dirname(path))
        self.write([item(k, ['LATE'], when=f"{old}T15:00:00Z") for k in range(4)], path)
        self.assertEqual(self.run_bin('--rebuild', old).returncode, 0)
        self.write([item(9, ['NOW'])])
        r = self.run_bin('--once')
        self.assertEqual(r.returncode, 0, r.stderr)
        rt = os.path.join(self.var, 'osa_monitor', 'realtime')
        self.assertFalse(os.path.isdir(os.path.join(rt, old)))           # archived (5 days > the look-back)
        self.write([item(k, ['LATE'], when=f"{old}T15:30:00Z") for k in range(100, 102)], path)   # late lines
        nev = os.path.join(self.data, 'news', 'store', never, 'news.jsonl')
        os.makedirs(os.path.dirname(nev))
        self.write([item(200, ['NEVER'], when=f"{never}T15:00:00Z")], nev)
        r = self.run_bin('--once')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('ingested 2', r.stdout, r.stderr)
        self.assertIn('reopened', r.stderr)
        self.assertFalse(os.path.isdir(os.path.join(rt, old)))           # archived again
        self.assertFalse(os.path.isdir(os.path.join(rt, never)))         # never held: not started
        self.assertEqual(len(self.run_bin('--dump', old, '--ticker', 'LATE').stdout.splitlines()), 6)
        store = {'datareel': 'events.gxd', 'sqlite': 'events.sqlite'}[self.BACKEND]
        self.assertTrue(os.path.isfile(os.path.join(self.data, 'db', 'realtime', old, store)))   # published again
        self.assertIn('ingested 0', self.run_bin('--once').stdout)       # nothing twice
        state = os.path.join(self.var, 'osa_monitor', 'realtime', 'sources.json')
        if os.path.exists(state):                                        # a stale sources.json: the records decide
            with open(state) as h:
                j = json.load(h)
            for src in j['sources']:
                if src['path'].endswith(f"{old}/news.jsonl"):
                    src['offset'] = 0
            with open(state, 'w') as h:
                json.dump(j, h)
        self.write([item(103, ['LATE'], when=f"{old}T15:40:00Z")], path)
        r = self.run_bin('--once')
        self.assertIn('ingested 1', r.stdout, r.stderr)
        self.assertEqual(len(self.run_bin('--dump', old, '--ticker', 'LATE').stdout.splitlines()), 7)

    def _require_ship_log(self):
        """11/28/2026: the gxrepl ship log is gone in DataReel 7.5 (osa_ingest ignores --ship-log, as osa_prod since
        9b15aea): the ship log tests skip. Replication is gxObjRepl (osa_prod's osa_repl_hub)."""
        self.skipTest('no gxrepl ship log in DataReel 7.5')

    def test_ship_log_records_carry_the_commit_block(self):
        """11/10/2026: with --ship-log, each commit record carries the day's commit block as it is once the commit
        lands (gxdShipLog::SetCommitBlock), so a copy applies the data and the commit block together."""
        self._require_ship_log()
        if self.BACKEND != 'datareel' or '--no-journal' in self.EXTRA:
            self.skipTest('the ship log rides on the DataReel journal')
        rt = os.path.join(self.var, 'osa_monitor', 'realtime')
        os.makedirs(rt, exist_ok=True)
        self.write([item(k, ['CB']) for k in range(5)])
        env = dict(os.environ, GXDSHIP_COMPRESS='0')                 # plain records: the names are readable
        r = subprocess.run(self.argv('--once', '--ship-log', rt), capture_output=True, text=True, env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        seg = b''
        sd = os.path.join(rt, '.gxrepl', 'log', f"{DAY}_news.jnl")
        for n in sorted(os.listdir(sd)):
            if n.endswith('.gxl'):
                with open(os.path.join(sd, n), 'rb') as h:
                    seg += h.read()
        self.assertIn(f"{DAY}/commit.bin".encode(), seg)
        self.assertIn(f"{DAY}/events.gxd".encode(), seg)

    def _ship_records(self, rt):
        """(type, payload) of every record of today's realtime stream, in lsn order (gxdrepl.h's segment layout)"""
        out = []
        sd = os.path.join(rt, '.gxrepl', 'log', f"{DAY}_news.jnl")
        for n in sorted(os.listdir(sd)):
            if not n.endswith('.gxl'):
                continue
            with open(os.path.join(sd, n), 'rb') as h:
                b = h.read()
            p = 32
            while p + 32 <= len(b):
                magic, typ, _lsn, _t, ln, _crc = struct.unpack_from('<IIQQII', b, p)
                if magic != 0x52525847:
                    break
                out.append((typ, b[p + 32:p + 32 + ln]))
                p += 32 + ln
        return out

    def test_ship_objects_puts_an_objects_record_before_each_commit(self):
        """11/15/2026 (osa-perobject-74): with --ship-objects, each commit record of the day's stream has its objects
        record (type 5) right before it, with every file's notes complete (so the copy applies by_*.btx object by
        object, never "rebuild needed"); without it, no objects record at all."""
        if self.BACKEND != 'datareel' or '--no-journal' in self.EXTRA:
            self.skipTest('the ship log rides on the DataReel journal')
        self._require_ship_log()
        if b'--ship-objects' not in open(BIN, 'rb').read():
            self.skipTest(f"{BIN} predates --ship-objects: rebuild it")
        rt = os.path.join(self.var, 'osa_monitor', 'realtime')
        os.makedirs(rt, exist_ok=True)
        env = dict(os.environ, GXDSHIP_COMPRESS='0')
        env.pop('GXDSHIP_OBJECTS', None)
        self.write([item(k, ['OB']) for k in range(5)])
        r = subprocess.run(self.argv('--once', '--ship-log', rt, '--ship-log-derived', 'by_*.btx'),
                           capture_output=True, text=True, env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        recs = self._ship_records(rt)
        self.assertTrue(any(t in (1, 4) for t, _ in recs), [t for t, _ in recs])
        self.assertFalse(any(t == 5 for t, _ in recs), "objects records without --ship-objects")
        n0 = len(recs)
        self.write([item(k, ['OB']) for k in range(5, 12)])
        r = subprocess.run(self.argv('--once', '--ship-log', rt, '--ship-log-derived', 'by_*.btx', '--ship-objects'),
                           capture_output=True, text=True, env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        new = self._ship_records(rt)[n0:]
        commits = [i for i, (t, _) in enumerate(new) if t in (1, 4)]
        self.assertTrue(commits, [t for t, _ in new])
        for i in commits:
            self.assertGreater(i, 0)
            t, pl = new[i - 1]
            self.assertEqual(t, 5, f"commit record {i} has no objects record before it: {[t for t, _ in new]}")
            fmt, flags = struct.unpack_from('<II', pl, 0)
            self.assertEqual(fmt, 1)
            self.assertTrue(flags & 1, "the objects record's notes are not complete")

    def test_start_replays_a_journal_through_the_ship_log(self):
        """11/14/2026: a writer killed between its journal commit and its ship log append leaves a committed batch in
        an older day's journal with no ship log record. start() must not replay it with a bare gxdJournal::Recover()
        (the pages would reach the files with no record, and a gxrepl copy of a day not opened again stays stale):
        it opens the day for writing, whose journal open recovers the batch and whose EnableShipLog() writes the
        stream's open record, so the copy verifies the day. Simulated: the day's files and ship log as they were
        before a late batch, with the journal a --follow writer held after committing that batch (then kill -9)."""
        if self.BACKEND != 'datareel' or '--no-journal' in self.EXTRA:
            self.skipTest('the ship log rides on the DataReel journal')
        self._require_ship_log()
        rt = os.path.join(self.var, 'osa_monitor', 'realtime')
        os.makedirs(rt, exist_ok=True)
        yday = time.strftime('%Y-%m-%d', time.localtime(time.time() - 86400))
        path = os.path.join(self.data, 'news', 'store', yday, 'news.jsonl')
        os.makedirs(os.path.dirname(path))
        self.write([item(k, ['OLD'], when=f"{yday}T15:00:00Z") for k in range(3)], path)
        once = lambda: subprocess.run(self.argv('--once', '--ship-log', rt, '--late-batch-sec', '0'),
                                      capture_output=True, text=True)
        r = once()
        self.assertEqual(r.returncode, 0, r.stderr)
        d = os.path.join(rt, yday)
        sd = os.path.join(rt, '.gxrepl', 'log', f"{yday}_news.jnl")
        self.assertTrue(os.path.isdir(sd), os.listdir(os.path.join(rt, '.gxrepl', 'log')))
        snap = lambda folder: {n: open(os.path.join(folder, n), 'rb').read() for n in os.listdir(folder)
                               if os.path.isfile(os.path.join(folder, n))}
        before_day, before_log = snap(d), snap(sd)
        # A --follow writer commits the late batch and keeps its journal open (a clean close empties it); then
        # it is killed (-9), as a crash would
        p = subprocess.Popen(self.argv('--follow', '--ship-log', rt, '--late-batch-sec', '0'),
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.procs.append(p)
        self.write([item(k, ['LATE'], when=f"{yday}T20:00:00Z") for k in range(100, 102)], path)
        self.assertTrue(self.wait_for(lambda: len(self.run_bin('--dump', yday, '--ticker', 'LATE').stdout
                                                  .splitlines()) == 2, secs=60))
        after_events = open(os.path.join(d, 'events.gxd'), 'rb').read()
        jnl = open(os.path.join(d, 'news.jnl'), 'rb').read()
        p.kill(); p.wait(30)
        self.assertGreater(len(jnl), 8)                          # the open journal: its header and the batch
        # The kill: the files and the ship log as before the batch, the batch committed in the journal only
        for n, b in before_day.items():
            if n != 'news.jnl':
                with open(os.path.join(d, n), 'wb') as h:
                    h.write(b)
        with open(os.path.join(d, 'news.jnl'), 'wb') as h:
            h.write(b'GXDWAL01' + jnl[8:])                      # as a crash leaves it (header magic set)
        for n in os.listdir(sd):
            os.remove(os.path.join(sd, n))
        for n, b in before_log.items():
            with open(os.path.join(sd, n), 'wb') as h:
                h.write(b)
        self.assertEqual(len(self.run_bin('--dump', yday, '--ticker', 'LATE').stdout.splitlines()), 0)
        log_bytes = sum(len(b) for b in before_log.values())
        r = once()                                              # start(): no new line for yday
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('through the day', r.stderr)
        self.assertEqual(open(os.path.join(d, 'events.gxd'), 'rb').read(), after_events)   # the batch is in
        self.assertEqual(len(self.run_bin('--dump', yday, '--ticker', 'LATE').stdout.splitlines()), 2)
        now_bytes = sum(os.path.getsize(os.path.join(sd, n)) for n in os.listdir(sd))
        self.assertGreater(now_bytes, log_bytes, "no open record in the older day's ship log")
        self.assertNotEqual(open(os.path.join(d, 'news.jnl'), 'rb').read()[:8], b'GXDWAL01')

    def test_takeover_open_of_a_gxrepl_copy(self):
        """11/10/2026: the writer opening a gxrepl copy (a take over): a copy sealed "copying" (or odd) is refused
        (exit 75, nothing read past it) unless OSA_ACCEPT_TORN=1; a whole copy whose derived indexes are missing
        (by_*.btx never shipped) gets them rebuilt and stamped (derived.stamp at the seal's ship log record) before
        it opens, then it is live data (its seal dropped) and every query answers as on the source."""
        if self.BACKEND != 'datareel':
            self.skipTest('the DataReel indexes')
        rows = [item(k, [f"T{k % 5}", 'TAKE'], rating=('up_lot', 'down_lot')[k % 2], subjects=[f"T{k % 5}"])
                for k in range(80)]
        self.write(rows)
        r = self.run_bin('--once')
        self.assertEqual(r.returncode, 0, r.stderr)
        queries = [('--ticker', 'T3'), ('--ticker', 'TAKE'), ('--rating', 'down_lot')]
        before = {q: self.dump(*q) for q in queries}
        rt = os.path.join(self.var, 'osa_monitor', 'realtime')
        d = os.path.join(rt, DAY)
        # Make it the copy AWS holds: no journal, the derived indexes never shipped, sealed by ship log record 42
        for n in os.listdir(d):
            if n.endswith('.jnl') or n.endswith('.btx') or n == 'derived.stamp':
                os.remove(os.path.join(d, n))
        with open(os.path.join(d, 'commit.bin'), 'rb') as h:
            h.seek(8)
            gen = int.from_bytes(h.read(8), 'little')
        units = os.path.join(rt, '.gxrepl', 'units')
        os.makedirs(units)
        seal = os.path.join(units, '_' + DAY)
        # 1. a copy stopped half way: refused, nothing read
        with open(seal, 'w') as h:
            h.write('copying\n')
        self.write([item(k, ['LATE']) for k in range(100, 103)])
        r = self.run_bin('--once')
        self.assertEqual(r.returncode, 75, r.stderr)
        self.assertIn('REFUSED', r.stderr)
        self.assertFalse(any(n.endswith('.btx') for n in os.listdir(d)))      # untouched
        # 2. a whole copy (sealed "log G L"): the indexes rebuilt and stamped first, then it opens as live data
        with open(seal, 'w') as h:
            h.write(f"log {gen} 42\n")
        r = self.run_bin('--once')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('rebuilding them', r.stderr)
        with open(os.path.join(d, 'derived.stamp')) as h:
            stamp = h.read().split()
        self.assertEqual((stamp[0], stamp[1], stamp[2], stamp[3]), ('gen', str(gen), 'lsn', '42'))
        self.assertEqual(stamp[5], stamp[7])                                   # keys == records
        self.assertFalse(os.path.exists(seal))                                 # live data now
        for q in queries:
            self.assertEqual(self.dump(*q), before[q], q)
        self.assertEqual(len(self.dump('--ticker', 'LATE')), 3)                # the lines held back are in

    def test_takeover_seal_per_folder(self):
        """11/14/2026 (seal per folder, DataReel gxrepl-seal-per-folder): the seal "log G L S C" keeps the stream's
        position L and the record C that last changed the folder. A copy whose indexes were stamped at C opens as it
        is, with no rebuild, however far L moved on (records of the stream's other folders, a writer's open record).
        A seal from before C ("log G L S") reads as C = L: indexes stamped earlier are rebuilt and stamped at L."""
        if self.BACKEND != 'datareel':
            self.skipTest('the DataReel indexes')
        rows = [item(k, [f"T{k % 5}", 'SEAL'], subjects=[f"T{k % 5}"]) for k in range(40)]
        self.write(rows)
        r = self.run_bin('--once')
        self.assertEqual(r.returncode, 0, r.stderr)
        before = self.dump('--ticker', 'SEAL')
        rt = os.path.join(self.var, 'osa_monitor', 'realtime')
        d = os.path.join(rt, DAY)
        units = os.path.join(rt, '.gxrepl', 'units')
        os.makedirs(units, exist_ok=True)
        seal = os.path.join(units, '_' + DAY)

        def as_copy(seal_line):
            # the copy AWS holds: no journal, indexes rebuilt there and stamped at ship log record 42
            for n in os.listdir(d):
                if n.endswith('.jnl') or n.endswith('.btx') or n == 'derived.stamp':
                    os.remove(os.path.join(d, n))
            rr = self.run_bin('--rebuild-index', d, '--stamp-lsn', '42')
            self.assertEqual(rr.returncode, 0, rr.stderr + rr.stdout)
            with open(os.path.join(d, 'commit.bin'), 'rb') as h:
                h.seek(8)
                gen = int.from_bytes(h.read(8), 'little')
            with open(seal, 'w') as h:
                h.write(seal_line.format(gen=gen))
        # 1. sealed by the stream at 50, the folder last changed at 42 (its stamp): opens with no rebuild
        as_copy(f"log {{gen}} 50 {DAY}_news.jnl 42\n")
        self.write([item(k, ['NEW1']) for k in range(200, 202)])
        r = self.run_bin('--once')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn('rebuilding them', r.stderr)
        self.assertFalse(os.path.exists(seal))                                 # live data now
        self.assertEqual(self.dump('--ticker', 'SEAL'), before)
        # 2. an old seal (no 4th field) at 50: changed at 50 as far as it says, the stamp at 42 is stale: rebuilt
        as_copy(f"log {{gen}} 50 {DAY}_news.jnl\n")
        self.write([item(k, ['NEW2']) for k in range(300, 302)])
        r = self.run_bin('--once')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('rebuilding them', r.stderr)
        self.assertIn('the folder last changed at 50', r.stderr)
        self.assertEqual(self.dump('--ticker', 'SEAL'), before)
        self.assertEqual(len(self.dump('--ticker', 'NEW1')), 2)
        self.assertEqual(len(self.dump('--ticker', 'NEW2')), 2)

    def test_ship_log_stream_goes_with_its_archived_day(self):
        """11/10/2026: with --ship-log <realtime>, each day's journal ships to the stream <day>_news.jnl. Archiving a
        day purges its stream once the copy has applied all of it (acked/<copy>); before that it is kept, and the next
        open sweeps it. The live day's stream stays."""
        self._require_ship_log()
        if self.BACKEND != 'datareel' or '--no-journal' in self.EXTRA:
            self.skipTest('the ship log rides on the DataReel journal')
        rt = os.path.join(self.var, 'osa_monitor', 'realtime')
        logd = os.path.join(rt, '.gxrepl', 'log')
        old = time.strftime('%Y-%m-%d', time.localtime(time.time() - 10 * 86400))
        path = os.path.join(self.data, 'news', 'store', old, 'news.jsonl')
        os.makedirs(os.path.dirname(path))
        self.write([item(k, ['SHIP'], when=f"{old}T15:00:00Z") for k in range(3)], path)
        os.makedirs(rt, exist_ok=True)
        r = self.run_bin('--rebuild', old, '--ship-log', rt)
        self.assertEqual(r.returncode, 0, r.stderr)
        s_old, s_now = f"{old}_news.jnl", f"{DAY}_news.jnl"
        self.assertIn(s_old, os.listdir(logd))
        # Archived with no copy that ACKed it: the stream is kept
        self.write([item(9, ['NOW'])])
        r = self.run_bin('--once', '--ship-log', rt)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('archived', r.stderr)
        self.assertIn(f"ship-log stream {s_old} kept: no copy has acknowledged it yet", r.stderr)
        self.assertEqual(sorted(n for n in os.listdir(logd) if not n.startswith('.')), sorted([s_old, s_now]))
        # The copy has applied all of it: the next open's sweep removes it; today's live stream stays
        os.makedirs(os.path.join(logd, s_old, 'acked'))
        with open(os.path.join(logd, s_old, 'acked', 'aws-osa'), 'w') as h:
            h.write('999999\n')
        self.write([item(10, ['NOW'])])
        r = self.run_bin('--once', '--ship-log', rt)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(sorted(n for n in os.listdir(logd) if not n.startswith('.')), [s_now])
        self.assertEqual(len(self.dump('--ticker', 'NOW')), 2)
        self.assertEqual(len(self.run_bin('--dump', old, '--ticker', 'SHIP').stdout.splitlines()), 3)

    def test_archived_days_are_published_to_db(self):
        """install 2026-11-02n: a closed day goes to the var archive AND is published to <data>/db/realtime/<day>;
        readers find it in db/ first, the var archive is the fallback; --publish-archive does the older ones."""
        old = time.strftime('%Y-%m-%d', time.localtime(time.time() - 10 * 86400))
        older = time.strftime('%Y-%m-%d', time.localtime(time.time() - 11 * 86400))
        for d, t in ((old, 'ARC'), (older, 'OLD')):
            path = os.path.join(self.data, 'news', 'store', d, 'news.jsonl')
            os.makedirs(os.path.dirname(path))
            self.write([item(k, [t], when=f"{d}T15:00:00Z") for k in range(3)], path)
        self.assertEqual(self.run_bin('--rebuild', older).returncode, 0)
        self.assertEqual(subprocess.run(self.argv('--once', '--no-publish'), capture_output=True).returncode, 0)
        dbrt = os.path.join(self.data, 'db', 'realtime')
        self.assertFalse(os.path.exists(os.path.join(dbrt, older)))      # archived, not published (--no-publish)
        self.assertEqual(self.run_bin('--rebuild', old).returncode, 0)
        r = self.run_bin('--once')
        self.assertIn('published', r.stderr)
        store = {'datareel': 'events.gxd', 'sqlite': 'events.sqlite'}[self.BACKEND]
        self.assertTrue(os.path.isfile(os.path.join(dbrt, old, store)))
        self.assertFalse([n for n in os.listdir(dbrt) if 'tmp' in n])
        r = self.run_bin('--publish-archive', 'all')                      # the day archived before
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(os.path.isfile(os.path.join(dbrt, older, store)))
        y, mo, d = old.split('-')
        arc = os.path.join(self.var, 'osa_monitor', 'archive', y, mo, d)
        os.rename(arc, arc + '_hidden')                                   # db/ alone
        self.assertEqual(len(self.run_bin('--dump', old, '--ticker', 'ARC').stdout.splitlines()), 3)
        os.rename(arc + '_hidden', arc)
        os.rename(os.path.join(dbrt, old), os.path.join(self.tmp, 'pub_hidden'))   # the var archive fallback
        self.assertEqual(len(self.run_bin('--dump', old, '--ticker', 'ARC').stdout.splitlines()), 3)

    def test_store_in_db_keeps_the_offsets(self):
        """The migration copies news/store to db/news/store (byte copy): a restarted writer follows the copy and
        reads on where the records end (no line twice)."""
        self.write([item(k, ['MIG']) for k in range(5)])
        self.assertEqual(self.run_bin('--once').returncode, 0)
        shutil.copytree(os.path.join(self.data, 'news', 'store'), os.path.join(self.data, 'db', 'news', 'store'))
        moved = os.path.join(self.data, 'db', 'news', 'store', DAY, 'news.jsonl')
        self.write([item(k, ['MIG']) for k in range(5, 7)], moved)
        r = self.run_bin('--once')
        self.assertIn('ingested 2', r.stdout, r.stderr)
        self.assertEqual(len(self.dump('--ticker', 'MIG')), 7)

    def test_bad_lines_are_skipped(self):
        with open(self.store, 'a') as h:
            h.write('{not json\n[1,2]\n')
            h.write(json.dumps(item(1, ['OK'])) + '\n')
            h.write(json.dumps(item(2, ['HALF']))[:20])                 # no newline yet: read next time
        self.assertIn('ingested 1', self.run_bin('--once').stdout)
        with open(self.store, 'a') as h:
            h.write(json.dumps(item(2, ['HALF']))[20:] + '\n')
        self.assertIn('ingested 1', self.run_bin('--once').stdout)
        self.assertEqual(len(self.dump('--ticker', 'HALF')), 1)

    def test_offsets_lost_after_the_commit_add_nothing(self):
        """A crash after a batch committed but before sources.json was saved: the restart reads the files again from
        where the DATABASE says each one ends, so nothing is inserted twice (osa_ingest never trusts sources.json's
        offsets; start() takes them from the records)."""
        self.write([item(k, ['ONCE']) for k in range(30)])
        self.write([{'event': 'hot', 'key': f"{k:016x}:ONCE", 'symbol': 'ONCE', 'rating': 'up_lot'} for k in range(5)],
                   self.events)
        self.assertEqual(self.run_bin('--once').returncode, 0)
        state = Path(self.var, 'osa_monitor', 'realtime', 'sources.json')
        doc = json.loads(state.read_text())
        for s in doc['sources']:
            s['offset'] = 0                                         # as if the save never happened
        state.write_text(json.dumps(doc))
        before = self.dump('--ticker', 'ONCE')
        self.assertEqual(self.run_bin('--once').returncode, 0)
        self.assertEqual(self.dump('--ticker', 'ONCE'), before)
        self.assertEqual(len(before), 35)

    def test_long_ticker_refused_not_truncated(self):
        long = 'ABCDEFGHIJKLMN'                                     # 14 characters: over the 12-byte key
        self.write([item(1, [long, 'ABCDEFGHIJKL']), item(2, ['ABCDEFGHIJKL'])])
        r = self.run_bin('--once')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(f"ticker '{long}' is over 12 characters", r.stderr)
        self.assertEqual(len(self.dump('--ticker', 'ABCDEFGHIJKL')), 2)    # the 12-character one: its own items only
        self.assertEqual(self.dump('--ticker', long), [])                 # never a truncated match
        self.assertEqual(len(self.dump()), 2)                             # the item itself is still stored

    def records_raw(self):
        """Each record header in events.gxd: (kind, node) from the 64-byte header (magic 'OSAR')."""
        raw = Path(self.var, 'osa_monitor', 'realtime', DAY, 'events.gxd').read_bytes()
        out, at = [], raw.find(b'OSAR')
        while at >= 0:
            if raw[at + 4:at + 6] == struct.pack('<H', 1):
                out.append((struct.unpack_from('<H', raw, at + 6)[0], raw[at + 45]))
            at = raw.find(b'OSAR', at + 4)
        return out

    def test_node_id_in_byte_45(self):
        if self.BACKEND != 'datareel':
            self.skipTest('the SQLite backend does not keep the node id')
        self.write([item(1, ['NODE'])])
        r = subprocess.run(self.argv('--once'), capture_output=True, text=True, env=dict(os.environ, OSA_NODE_ID='7'))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual({n for _, n in self.records_raw()}, {7})

    def test_loss_review_is_kind_19(self):
        """journal/losses/<day>.jsonl (osa_sip loss_review.py): one record a line, kind 19, by ticker and by account."""
        if self.BACKEND != 'datareel':
            self.skipTest('reads the DataReel file')
        d = Path(self.data, 'journal', 'losses')
        d.mkdir(parents=True)
        rec = {'id': f'{DAY}|paper|ACH', 'day': DAY, 'account': 'paper', 'ticker': 'ACH', 'pnl': -377.67,
               'exits': [{'time': f'{DAY}T12:48:54', 'price': 0.26}]}
        (d / f'{DAY}.jsonl').write_text(json.dumps(rec) + '\n' + json.dumps({**rec, 'pnl': -377.0}) + '\n')
        self.assertEqual(self.run_bin('--once').returncode, 0)
        self.assertEqual([k for k, _ in self.records_raw()].count(19), 2)       # both versions (the last one current)
        got = self.dump('--source', 'loss:paper')
        self.assertEqual([g['pnl'] for g in got], [-377.67, -377.0])
        self.assertEqual(len(self.dump('--ticker', 'ACH')), 2)

    def test_pick_replay_is_kind_15(self):
        if self.BACKEND != 'datareel':
            self.skipTest('reads the DataReel file')
        val = Path(self.data, 'screeners', 'sip', 'validation')
        val.mkdir(parents=True)
        (val / 'sip_session_scores.json').write_text(json.dumps({'days': {}}))
        self.assertEqual(self.run_bin('--once').returncode, 0)
        self.assertIn(15, [k for k, _ in self.records_raw()])
        self.assertNotIn(11, [k for k, _ in self.records_raw()])
        self.assertEqual(self.dump('--source', 'snapshot:replay'), [{'days': {}}])


class IngestTestNoJournal(IngestTest):
    """DataReel without the write-ahead journal (--no-journal): fdatasync at each commit, as before 7.3."""
    EXTRA = ['--no-journal']


class IngestTestSqlite(IngestTest):
    """The same tests with --backend sqlite (events.sqlite, WAL), and its own ways to be left unsound."""
    BACKEND = 'sqlite'

    def test_recover_after_a_writer_died_inside_a_batch(self):
        """SQLite rolls an unfinished batch back by itself; the commit block is then set from the database."""
        self.write([item(k, ['A']) for k in range(50)])
        self.assertEqual(self.run_bin('--once').returncode, 0)
        cf = os.path.join(self.var, 'osa_monitor', 'realtime', DAY, 'commit.bin')
        with open(cf, 'r+b') as h:
            m = mmap.mmap(h.fileno(), 4096)
            gen = struct.unpack_from('<Q', m, 8)[0]
            struct.pack_into('<Q', m, 8, gen | 1)
            m.close()
        self.write([item(100 + k, ['A']) for k in range(10)])
        r = self.run_bin('--once')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(len(self.dump('--ticker', 'A')), 60)
        with open(cf, 'rb') as h:
            self.assertEqual(struct.unpack_from('<Q', h.read(64), 8)[0] % 2, 0)

    def test_lost_writes_are_found_at_start(self):
        """A key table out of step with the records, a record whose line changed, a gap in the sequence: the start
        check remakes the day."""
        import sqlite3
        self.write([item(k, [f"L{k % 4}"], rating='down_lot') for k in range(40)])
        self.run_bin('--once')
        before = self.dump()
        path = os.path.join(self.var, 'osa_monitor', 'realtime', DAY, 'events.sqlite')
        for change, says in (("DELETE FROM tickers WHERE seq = 3", 'tickers has'),
                             ("UPDATE records SET payload = CAST(REPLACE(CAST(payload AS TEXT), 'item 7', 'item X') "
                              "AS BLOB) WHERE seq = 8", 'fail their CRC'),
                             ("DELETE FROM records WHERE seq = 20", 'a gap')):
            db = sqlite3.connect(path)
            db.execute(change)
            db.commit()
            db.close()
            r = self.run_bin('--once')
            self.assertIn(says, r.stderr, change)
            self.assertEqual(self.dump(), before, change)

    def test_switching_backends(self):
        """A day kept by the other backend is remade from the day file with the one asked for (both ways)."""
        self.write([item(k, [f"W{k % 3}"], rating='up_lot') for k in range(30)])
        r = subprocess.run([str(BIN), '--once', '--backend', 'datareel', '--data', self.data, '--var', self.var],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        before = self.dump()
        r = self.run_bin('--once')                                       # sqlite now
        self.assertIn('kept by the datareel backend', r.stderr)
        day_dir = os.path.join(self.var, 'osa_monitor', 'realtime', DAY)
        self.assertTrue(os.path.exists(os.path.join(day_dir, 'events.sqlite')))
        self.assertFalse(os.path.exists(os.path.join(day_dir, 'events.gxd')))
        self.assertEqual(self.dump(), before)
        r = subprocess.run([str(BIN), '--once', '--backend', 'datareel', '--data', self.data, '--var', self.var],
                           capture_output=True, text=True)
        self.assertIn('kept by the sqlite backend', r.stderr)
        self.assertEqual(self.dump(), before)


if __name__ == '__main__':
    unittest.main()
