# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The C++ news manager's Python hot worker keeps its memory flat (11/11: 918 MB after 21 h).

The cause: runners.halted_today (the news runner detector, every minute in the fast window, on whichever executor
thread was free) built a new Store and parsed the WHOLE store day file (60-90 MB by the afternoon) to find a few
dozen halts; each thread's malloc arena kept that peak. These tests run the worker's tick loop many times with
fakes (no network) and check: halted_today reads only what was added, its per-pass peak stays small, Python-object
growth (tracemalloc) and RSS stay flat, and the worker's memory backstop asks for a restart only when idle."""

import datetime
import gc
import json
import os
import random
import sys
import tempfile
import tracemalloc
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # fakes.py, also when run as tests.<name> from python/osa_news
from fakes import HERE

sys.path.insert(0, os.path.join(HERE, '..', '..', 'osa_sip'))

from osa_news import check as C  # noqa: E402
from osa_news import cpp_worker  # noqa: E402
from osa_news import hot as H  # noqa: E402
from osa_news import options as O  # noqa: E402
from osa_news import paths  # noqa: E402
from osa_news import runners as R  # noqa: E402
from osa_news.items import _et  # noqa: E402

UTC = datetime.timezone.utc


def _line(i: int, halt: bool = False) -> bytes:
    """One store day file line about the size of the real ones (~1.4 KB)."""
    sym = f"H{i:04d}" if halt else f"S{i % 900:04d}"
    item = {'id': f"{i:016x}", 'symbols': [sym], 'time': '2026-11-11T14:30:16Z',
            'title': f"{sym} trading halted (LULD)" if halt else f"{sym} story {i}",
            'summary': 'word ' * 230, 'url': 'https://example.com/' + 'p' * 60, 'publisher': 'Fake',
            'apis': ['nasdaq_halts' if halt else 'fake'], 'kind': 'halt' if halt else 'news', 'tags': []}
    return (json.dumps(item, separators=(',', ':')) + '\n').encode()


def write_day(data: str, lines: int, halts=(), now_et=None) -> str:
    now_et = now_et or datetime.datetime.now(_et())
    d = os.path.join(paths.store_root(data), now_et.strftime('%Y-%m-%d'))
    os.makedirs(d, exist_ok=True)
    path = os.path.join(d, 'news.jsonl')
    with open(path, 'wb') as handle:
        for i in range(lines):
            handle.write(_line(i, halt=i in halts))
    return path


def fake_quote(symbol, timeout=8, shadow=False):
    now = datetime.datetime.now(UTC).replace(second=0, microsecond=0)
    bars = [{'t': (now - datetime.timedelta(minutes=k)).strftime('%Y-%m-%dT%H:%M:%SZ'), 'o': 5.0, 'h': 5.1,
             'l': 4.9, 'c': 5.0 + random.random() / 10, 'v': 1000 + k, 'n': 10} for k in range(330, 0, -1)]
    from osa_news.bars import quote_from_bars
    q = quote_from_bars({'bars': bars, 'source': 'alpaca_sip'})
    q['_bars'] = bars
    return q


def fake_options(symbol, price, now=None, previous=None):
    return {'call_volume': 10.0, 'put_volume': 5.0, 'ntm_short_calls': 1.0, 'source': 'fake', 'fallback': '',
            'jump': None}


class HaltedTodayTest(unittest.TestCase):
    def setUp(self):
        self.data = tempfile.mkdtemp(prefix='osa_news_mem_')
        R._HALTS.update(path=None, ino=None, size=0, symbols=set())

    def test_reads_only_what_was_added(self):
        now_et = datetime.datetime.now(_et())
        path = write_day(self.data, 200, halts={3, 150}, now_et=now_et)
        self.assertEqual(R.halted_today(self.data, now_et), {'H0003', 'H0150'})
        size = os.path.getsize(path)
        self.assertEqual(R._HALTS['size'], size)
        with open(path, 'ab') as handle:            # one more halt and a torn last line
            handle.write(_line(201, halt=True))
            handle.write(_line(202, halt=True)[:50])
        self.assertEqual(R.halted_today(self.data, now_et), {'H0003', 'H0150', 'H0201'})
        self.assertEqual(R._HALTS['size'], size + len(_line(201, halt=True)))     # the torn line waits
        with open(path, 'ab') as handle:
            handle.write(_line(202, halt=True)[50:])
        self.assertIn('H0202', R.halted_today(self.data, now_et))

    def test_replaced_file_and_new_day(self):
        now_et = datetime.datetime.now(_et())
        write_day(self.data, 100, halts={5}, now_et=now_et)
        self.assertEqual(R.halted_today(self.data, now_et), {'H0005'})
        write_day(self.data, 20, halts={7}, now_et=now_et)          # rebuilt by hand: smaller, read again
        self.assertEqual(R.halted_today(self.data, now_et), {'H0007'})
        tomorrow = now_et + datetime.timedelta(days=1)
        self.assertEqual(R.halted_today(self.data, tomorrow), set())  # no file yet for the new day
        write_day(self.data, 10, halts={1}, now_et=tomorrow)
        self.assertEqual(R.halted_today(self.data, tomorrow), {'H0001'})

    def test_pass_peak_is_small(self):
        """The old code parsed the whole file every pass (a peak of several times its size); now a pass after the
        first allocates only for the bytes added."""
        now_et = datetime.datetime.now(_et())
        path = write_day(self.data, 6000, halts={10, 4000}, now_et=now_et)   # ~8 MB
        R.halted_today(self.data, now_et)
        tracemalloc.start()
        try:
            for _ in range(20):
                with open(path, 'ab') as handle:
                    handle.write(_line(random.randint(0, 10 ** 6)))
                tracemalloc.reset_peak()
                self.assertEqual(R.halted_today(self.data, now_et), {'H0010', 'H4000'})
                self.assertLess(tracemalloc.get_traced_memory()[1], 512 * 1024)
        finally:
            tracemalloc.stop()


class WorkerLoopMemoryTest(unittest.TestCase):
    """The worker's tick loop (hot list adds, instant checks on the executor, the runner detector) run many
    times: Python objects and RSS stay flat once warm."""

    def setUp(self):
        self.data = tempfile.mkdtemp(prefix='osa_news_mem_')
        R._HALTS.update(path=None, ino=None, size=0, symbols=set())
        os.makedirs(H.hot_dir(self.data), exist_ok=True)
        with open(os.path.join(H.hot_dir(self.data), 'settings.json'), 'w') as handle:
            json.dump({'calibrated_conf': False}, handle)
        self.cfg = os.path.join(self.data, 'config.json')
        with open(self.cfg, 'w') as handle:
            json.dump({'runner_sec': 0, 'provisional_recheck_sec': 0, 'queue_enabled': False,
                       'fast_days': [0, 1, 2, 3, 4, 5, 6], 'fast_from': '00:00', 'fast_to': '23:59'}, handle)
        write_day(self.data, 6000, halts={10, 20})              # the detector's halts come from this file
        self.patches = [mock.patch.object(C, 'bars_quote', fake_quote),
                        mock.patch.object(O, 'activity', fake_options),
                        mock.patch.object(R, 'yahoo_bars', lambda symbols: {})]
        for p in self.patches:
            p.start()
        self.w = cpp_worker.Worker({'dir': os.path.join(self.data, 'var', 'osa_news_manager_cpp'),
                                    'config': self.cfg, 'data': self.data, 'shadow': True})
        self.n = 0

    def tearDown(self):
        self.w.quit()
        for p in self.patches:
            p.stop()
        cpp_worker._drain()

    def tick(self, items=3):
        import time
        now = datetime.datetime.now(UTC).strftime('%Y-%m-%dT%H:%M:%SZ')
        batch = []
        for _ in range(items):
            self.n += 1
            s = f"S{self.n % 300:04d}"
            batch.append({'id': f"id{self.n}", 'symbols': [s], 'subjects': [s], 'kind': 'news', 'rating': 'up_lot',
                          'rating_rule': 'contract', 'rating_conf': 0.9, 'title': f"{s} wins contract {self.n}",
                          'time': now, 'fetched': now, 'apis': ['fake']})
        w = self.w
        w.tick({'now': time.time(), 'batches': [batch], 'add_only': True})
        w.tick({'now': time.time(), 'batches': []})
        deadline = time.time() + 20
        while time.time() < deadline and (any(not j['future'].done() for j in w.mgr.checking.values())
                                          or (w.mgr.runner_job and not w.mgr.runner_job['future'].done())):
            time.sleep(0.005)
        ans = w.tick({'now': time.time(), 'batches': []})
        cpp_worker._drain()
        return ans

    def test_flat_over_many_ticks(self):
        for _ in range(30):                     # warm: the caches, the executor's threads, the hot list's size
            self.tick()
        self.assertTrue(self.w.mgr.runner_last.get('at'), self.w.mgr.runner_last)
        self.assertGreater(len(H.read_hot(self.data)), 0)
        gc.collect()
        rss0 = cpp_worker.rss_mb()
        tracemalloc.start(3)
        try:
            gc.collect()
            snap0 = tracemalloc.take_snapshot()
            for _ in range(60):
                self.tick()
            gc.collect()
            snap1 = tracemalloc.take_snapshot()
        finally:
            tracemalloc.stop()
        grown = sum(s.size_diff for s in snap1.compare_to(snap0, 'filename'))
        self.assertLess(grown, 2 * 1024 * 1024, [str(s) for s in snap1.compare_to(snap0, 'traceback')[:3]])
        cpp_worker._malloc_trim()
        self.assertLess(cpp_worker.rss_mb() - rss0, 40.0)

    def test_recycle_only_when_idle(self):
        self.tick()
        job = self.w.mgr.runner_job                 # the last tick started a detector pass: let it end
        if job is not None:
            job['future'].result(timeout=20)
            self.w.mgr.runner_job = None
        with mock.patch.dict(os.environ, {'OSA_NEWS_WORKER_MAX_RSS_MB': '1'}):
            ans = self.w.memory({})
            self.assertTrue(ans.get('recycle'))
            self.assertIn('MB', ans['recycle_why'])
            self.w.mgr.checking['x'] = {'future': None}         # a check under way: never now
            self.assertNotIn('recycle', self.w.memory({}))
            del self.w.mgr.checking['x']
        with mock.patch.dict(os.environ, {'OSA_NEWS_WORKER_MAX_RSS_MB': '0'}):
            self.assertNotIn('recycle', self.w.memory({}))
        # the default limit, far above a worker: the RSS fixed at 100 MB (a whole suite in one process reaches
        # 800+ MB, which says nothing about a worker)
        with mock.patch.object(sys.modules[type(self.w).__module__], 'rss_mb', return_value=100.0):
            self.assertNotIn('recycle', self.w.memory({}))



import test_manager_cpp as TC  # noqa: E402


@TC.SKIP
class CppManagerWorkerMemory(unittest.TestCase):
    """The C++ manager starts the worker with MALLOC_ARENA_MAX=2 and restarts it when it asks ('recycle')."""

    def pids(self, env):
        import re
        return [int(x) for x in re.findall(r'hot list worker started, pid (\d+)', env.log())]

    def test_arena_env_and_recycle(self):
        env = TC.Env()
        try:
            env.routes([('wire.test/prn.rss', TC.rss([])), ('nasdaqtrader.com', TC.rss([]))])
            env.start('start', '--foreground', OSA_NEWS_WORKER_MAX_RSS_MB='0')
            self.assertTrue(TC.wait_for(lambda: self.pids(env), timeout=60), env.log()[-2000:])
            pid = self.pids(env)[0]
            with open(f'/proc/{pid}/environ', 'rb') as handle:
                self.assertIn(b'MALLOC_ARENA_MAX=2', handle.read().split(b'\0'))
            env.stop()
            env.start('start', '--foreground', OSA_NEWS_WORKER_MAX_RSS_MB='1')     # every idle tick: over the limit
            self.assertTrue(TC.wait_for(lambda: 'asks to be restarted' in env.log() and len(self.pids(env)) >= 3,
                                        timeout=90), env.log()[-3000:])
            self.assertNotIn('hot list worker: the worker exited', env.log())
            env.stop()
        finally:
            env.close()


if __name__ == '__main__':
    unittest.main()
