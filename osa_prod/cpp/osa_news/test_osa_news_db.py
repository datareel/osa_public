#!/usr/bin/env python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
osa_news reads everything from the news object database (cpp/bin/osa_ingest, cpp/bin/osa_news --dump): its items,
hot flags and Queued view from the database equal the ones from the JSON files; a day written before the snapshots
existed takes its hot list from the day's hot events; a reader dumping while osa_ingest --follow writes items and
rewrites the hot list sees whole, growing data and ends with every item.
    python3 cpp/osa_news/test_osa_news_db.py
"""

import csv
import io
import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path

BIN = Path(__file__).resolve().parents[1] / 'bin'
os.environ['TZ'] = 'America/New_York'
time.tzset()
DAY = time.strftime('%Y-%m-%d')


def item(k, sym, rating='up_lot'):
    return {'id': f"{k:016x}", 'symbols': [sym], 'subjects': [sym], 'time': f"{DAY}T14:{k % 60:02d}:00Z",
            'fetched': f"{DAY}T15:00:00Z", 'title': f"{sym} item {k}", 'rating': rating, 'apis': ['finviz'],
            'kind': 'news'}


def hot(k, sym):
    return {'key': f"{k:016x}:{sym}", 'id': f"{k:016x}", 'symbol': sym, 'rating': 'up_lot', 'title': f"{sym} item {k}",
            'published': f"{DAY}T14:{k % 60:02d}:00Z", 'seen': f"{DAY}T14:{k % 60:02d}:30Z", 'apis': ['finviz'],
            'check': {'verdict': 'confirm', 'rating_after': 'up_lot'}}


@unittest.skipUnless((BIN / 'osa_news').exists() and (BIN / 'osa_ingest').exists(), 'osa_news / osa_ingest not built')
class NewsDbTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.data, self.var, self.empty = self.tmp / 'data', self.tmp / 'var', self.tmp / 'empty'
        self.store = self.data / 'news' / 'store' / DAY / 'news.jsonl'
        self.hotdir = self.data / 'news' / 'hot'
        self.store.parent.mkdir(parents=True)
        self.hotdir.mkdir(parents=True)
        (self.var / 'osa_news_manager').mkdir(parents=True)
        self.empty.mkdir()
        self.procs = []

    def tearDown(self):
        for p in self.procs:
            p.terminate()
            p.wait(5)
        shutil.rmtree(self.tmp)

    def add(self, rows, path=None):
        with open(path or self.store, 'a') as h:
            h.writelines(json.dumps(r) + '\n' for r in rows)

    def put_hot(self, entries):
        tmp = self.hotdir / 'hot_list.json.tmp'
        tmp.write_text(json.dumps({'items': entries}))
        os.replace(tmp, self.hotdir / 'hot_list.json')

    def ingest(self, *args):
        return subprocess.run([str(BIN / 'osa_ingest'), *args, '--data', str(self.data), '--var', str(self.var)],
                              capture_output=True, text=True)

    def news(self, var, *extra):
        r = subprocess.run([str(BIN / 'osa_news'), f"--data={self.data}", f"--day={DAY}", '--dump', *extra],
                           capture_output=True, text=True, env=dict(os.environ, OSAvar=str(var)), timeout=60)
        return r.returncode, r.stdout, r.stderr

    def test_database_equals_the_json(self):
        self.add([item(k, f"S{k % 4}") for k in range(30)])
        self.put_hot([hot(k, f"S{k % 4}") for k in range(0, 30, 3)])
        (self.hotdir / 'runners.json').write_text(json.dumps({'runners': [{'symbol': 'S1'}]}))
        (self.var / 'osa_news_manager' / 'state.json').write_text(json.dumps({'pid': 7}))
        self.assertEqual(self.ingest('--once').returncode, 0)
        rc, db, err = self.news(self.var)
        self.assertEqual(rc, 0, err)
        self.assertIn('from the object database', err)
        rc, js, err2 = self.news(self.empty)
        self.assertIn('JSON files', err2)
        self.assertEqual(db, js)
        rows = list(csv.DictReader(io.StringIO(db)))
        self.assertEqual(len(rows), 30)
        self.assertEqual(sum(1 for r in rows if r['Hot']), 10)
        for view in ('--queued',):                               # the Queued view from the snapshot too
            self.assertEqual(self.news(self.var, view)[1], self.news(self.empty, view)[1])

    def test_a_day_without_snapshots_uses_its_hot_events(self):
        self.add([item(k, f"E{k % 3}") for k in range(12)])
        self.add([dict(hot(k, f"E{k % 3}"), event='hot') for k in range(0, 12, 4)], self.hotdir / 'events.jsonl')
        self.add([{'event': 'checked', 'key': f"{k:016x}:E{k % 3}", 'symbol': f"E{k % 3}", 'rating': 'up_lot',
                   'verdict': 'confirm', 'rating_after': 'up_lot', 'checked': f"{DAY}T14:{k % 60:02d}:40Z"}
                  for k in range(0, 12, 4)], self.hotdir / 'events.jsonl')
        self.assertEqual(self.ingest('--once').returncode, 0)        # no hot_list.json: no snapshot
        rc, out, err = self.news(self.var)
        self.assertIn('hot list from the day', err)
        rows = list(csv.DictReader(io.StringIO(out)))
        self.assertEqual(sorted(r['Tickers'] for r in rows if r['Hot']), ['E0', 'E1', 'E2'])

    def test_reader_while_the_writer_follows(self):
        self.add([item(0, 'W0')])
        self.put_hot([hot(0, 'W0')])
        p = subprocess.Popen([str(BIN / 'osa_ingest'), '--follow', '--data', str(self.data), '--var', str(self.var)],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.procs.append(p)
        time.sleep(1.5)
        stop, counts, bad = threading.Event(), [], []

        def reader():
            while not stop.is_set():
                rc, out, err = self.news(self.var)
                if rc != 0:
                    bad.append(err)
                    continue
                rows = list(csv.DictReader(io.StringIO(out)))
                if any(not r['Tickers'] or not r['Title'] for r in rows):
                    bad.append('a torn row')
                counts.append(len(rows))
        t = threading.Thread(target=reader)
        t.start()
        for k in range(1, 120):
            self.add([item(k, f"W{k % 9}")])
            if k % 10 == 0:
                self.put_hot([hot(j, f"W{j % 9}") for j in range(0, k, 10)])
            time.sleep(0.02)
        time.sleep(6)
        stop.set()
        t.join()
        self.assertEqual(bad, [])
        self.assertEqual(counts, sorted(counts))                          # never fewer than before
        self.assertEqual(counts[-1], 120)
        rc, out, err = self.news(self.var)
        self.assertIn('from the object database', err)
        self.assertEqual(sum(1 for r in csv.DictReader(io.StringIO(out)) if r['Hot']), 11)     # the last hot list: 0, 10 .. 100


if __name__ == '__main__':
    unittest.main()
