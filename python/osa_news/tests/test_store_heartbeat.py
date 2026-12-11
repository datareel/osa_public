# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The news manager's heartbeat while one store add works or waits (11/23/2026: osa_prod's C++ news manager was
killed as hung - no heartbeat for 180 s - six times on 11/19 and 11/23, each time while one nasdaq poll's items went
into the store over day files of 100+ MB on a loaded box). Store.progress is called while add() reads day files,
goes through the items, writes by_symbol files and waits for store/.lock; the manager beats there."""

import json
import os
import subprocess
import sys
import threading
import time
import unittest

from fakes import HERE, temp_data

sys.path.insert(0, os.path.join(HERE, '..', '..', 'osa_sip'))

from osa_news import manager as M  # noqa: E402
from osa_news.store import Store  # noqa: E402
from osa_sip import manager as sipm  # noqa: E402

from test_manager import FakeApi, Sync, make_data, write, FRI  # noqa: E402


def big_day(store, lines=10000):
    """A day file of `lines` items over 40 symbols; returns 200 of its items with a new symbol (200 merges)."""
    d = os.path.join(store.store_dir, '2026-11-20')
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, 'news.jsonl'), 'w') as f:
        for i in range(lines):
            f.write(json.dumps({'id': f'id{i:05d}', 'time': '2026-11-20T15:00:00Z', 'title': f'Item {i}',
                                'symbols': [f'S{i % 40:02d}'], 'apis': ['nasdaq'], 'kind': 'news'},
                               separators=(',', ':')) + '\n')
    return [{'id': f'id{i:05d}', 'time': '2026-11-20T15:00:00Z', 'title': f'Item {i}', 'symbols': ['NEWZ'],
             'apis': ['nasdaq'], 'kind': 'news'} for i in range(200)]


def hold_lock(path, sec):
    """Another writer (SIP's direct fetch, the CLI, a rebuild) holding store/.lock for sec seconds."""
    p = subprocess.Popen([sys.executable, '-I', '-c',
                          'import fcntl,sys,time\nf=open(sys.argv[1],"a")\nfcntl.flock(f,fcntl.LOCK_EX)\n'
                          'print("held",flush=True)\ntime.sleep(float(sys.argv[2]))', path, str(sec)],
                         stdout=subprocess.PIPE, text=True)
    p.stdout.readline()
    return p


class StoreProgressTest(unittest.TestCase):
    def test_a_big_add_calls_progress(self):
        store = Store(os.path.join(temp_data(), 'news'), keep_days=36500)
        items = big_day(store)
        calls = []
        store.progress = lambda: calls.append(1)
        stats = store.add(items)
        self.assertEqual(stats['merged'], 200)
        # 10000 lines / 2000 + 200 items / 25 + 41 by_symbol files
        self.assertGreaterEqual(len(calls), 54)

    def test_without_progress_the_add_is_as_before(self):
        store = Store(os.path.join(temp_data(), 'news'), keep_days=36500)       # one blocking flock
        self.assertEqual(store.add(big_day(store, 100))['merged'], 100)

    def test_the_lock_wait_calls_progress(self):
        store = Store(os.path.join(temp_data(), 'news'), keep_days=36500)
        items = big_day(store, 100)
        calls = []
        store.progress = lambda: calls.append(time.time())
        p = hold_lock(os.path.join(store.store_dir, '.lock'), 2)
        t0 = time.time()
        try:
            stats = store.add(items)
        finally:
            p.wait()
            p.stdout.close()
        self.assertGreaterEqual(time.time() - t0, 1.5)
        self.assertEqual(stats['merged'], 100)
        waits = [t for t in calls if t < t0 + 1.5]
        self.assertGreaterEqual(len(waits), 5)          # about every 0.2 s while the lock was held


class ManagerBeatsTest(unittest.TestCase):
    """A real NewsManager tick: a market-wide poll's add waits 4 s for store/.lock; the heartbeat goes on."""

    def test_heartbeat_while_the_add_waits_for_the_lock(self):
        data = make_data()
        files = sipm.Files(os.path.join(data, 'var', 'osa_news_manager'))
        files.create()
        wide = FakeApi('wide', 'market_wide', items={'_market': [
            {'id': 'w1', 'time': '2026-10-30T13:00:00Z', 'title': 'Wide one', 'symbols': ['ABCD'], 'apis': ['wide'],
             'kind': 'news'}]})
        cfg = os.path.join(data, 'cfg.json')
        write(cfg, json.dumps({'apis': ['wide'], 'gate': '/bin/gate', 'runner_detector': False, 'ingest': False,
                               'news_db_enabled': False, 'check_quote': False, 'keep_days': 36500}))
        m = M.NewsManager(files, cfg, data=data, clock=lambda: FRI, gate_runner=lambda argv: 0,
                          api_factory=lambda n: wide, executor=Sync())
        os.makedirs(m.store.store_dir, exist_ok=True)
        sipm.beat(files)
        oldest = [0.0]
        done = threading.Event()

        def watch():
            while not done.is_set():
                oldest[0] = max(oldest[0], time.time() - os.path.getmtime(files.heartbeat))
                time.sleep(0.1)
        p = hold_lock(os.path.join(m.store.store_dir, '.lock'), 4)
        t = threading.Thread(target=watch)
        t.start()
        t0 = time.time()
        try:
            m.tick(FRI)
        finally:
            done.set()
            t.join()
            p.wait()
            p.stdout.close()
        self.assertGreaterEqual(time.time() - t0, 3.5)          # the tick did wait for the lock
        with open(m.store.day_file('2026-10-30')) as f:
            self.assertIn('"id":"w1"', f.read())             # stored once the lock was free
        self.assertLess(oldest[0], 2.5, f"the heartbeat was {oldest[0]:.1f} s old during the wait")


if __name__ == '__main__':
    unittest.main()
