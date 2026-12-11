# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Parity of the C++ hot list worker (`osa_news_hot worker`, osa_prod cpp/osa_news_hot/worker.h) with the Python one
(osa_news/cpp_worker.py + the NewsManager hot methods), over the protocol the C++ news manager speaks. Both run on
copies of one scratch data root (real hot list entries moved onto a scripted Sunday night and Monday) with the same
canned Alpaca / Yahoo answers and the tick's clock (tests/news_hot_worker_fake.py; OSA_NEWS_HOT_FAKE_IO /
OSA_NEWS_HOT_FAKE_CLOCK on the C++ side). The day: the 20:00 night queue pass, the 03:58 early and 04:00 open queue
passes, the 9:30 hot adds with their checks, trader wakes and the wake dedupe, the runner detector, the provisional
rechecks, the watch list; every answer and every file written is compared (only timings masked).

  OSA_NEWS_HOT_BIN=<build>/osa_news_hot python3 -m unittest tests.test_news_hot_worker_cpp      # from python/osa_news

NOTICE: Rules based automation from public market data. It is not financial advice.
"""

from __future__ import annotations

import datetime
import json
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..'))
sys.path.insert(0, HERE)

import test_news_hot_cpp as T  # noqa: E402
from osa_news import hot as H  # noqa: E402

from osa_news.items import _et  # noqa: E402
ET = _et()
KEEP = re.compile(r'^(HOT|CHECKED|WAKE|QUEUE|RECHECK|RUNNER|story copy)')


def et(y, mo, d, h, mi, s=0):
    return datetime.datetime(y, mo, d, h, mi, s, tzinfo=ET)


class Worker:
    def __init__(self, argv, env):
        self.p = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, env=env)

    def __call__(self, **req):
        self.p.stdin.write(json.dumps(req) + '\n')
        self.p.stdin.flush()
        line = self.p.stdout.readline()
        if not line:
            raise RuntimeError('the worker exited')
        return json.loads(line)

    def close(self):
        try:
            self(op='quit')
        except (RuntimeError, BrokenPipeError, ValueError):
            pass
        self.p.wait(20)


def mask_text(b: bytes) -> bytes:
    b = re.sub(rb'"(seconds|check_sec)": [0-9.e-]+', rb'"\1": 0', b)
    return b


def clean_answer(a: dict) -> dict:
    a = json.loads(json.dumps(a))
    a.pop('pid', None)
    a.pop('trace', None)
    if isinstance(a.get('runners'), dict):
        a['runners'].pop('seconds', None)
    a['log'] = [re.sub(r' in [0-9.]+s$', ' in Xs', m) for lv, m in a.get('log') or [] if KEEP.match(m)]
    a.pop('recycle', None)
    a.pop('recycle_why', None)
    return a


class WorkerParityTest(unittest.TestCase):
    def setUp(self):
        if not os.path.exists(T.BIN):
            self.skipTest(f"no C++ build at {T.BIN}")
        self.tmp = tempfile.mkdtemp(prefix='news_hot_worker_')
        self.rng = random.Random(1118)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def scenario(self, base):
        """The hot list moved onto Sun 11/15 - Mon 11/16 2026; items for the 9:30 adds; the canned reads."""
        rng = self.rng
        path = os.path.join(base, 'news/hot/hot_list.json')
        doc = json.load(open(path))
        items = doc['items']
        sun = et(2026, 11, 15, 12, 0)
        for k, e in enumerate(items):
            closed = k % 2 == 0
            seen = (sun + datetime.timedelta(minutes=7 * k)) if closed else et(2026, 11, 13, 10, 0) + datetime.timedelta(minutes=3 * k)
            pub = seen - datetime.timedelta(minutes=rng.choice([1, 20, 90]))
            e['published'], e['seen'], e['rated'] = H.iso(pub), H.iso(seen), H.iso(seen)
            for x in ('fresh_at', 'requeued_at', 'requeued_for', 'real_rating', 'copy_keys', 'copies'):
                e.pop(x, None)
            if rng.random() < 0.4:
                e['check'] = {'provisional': True, 'rating_after': e['rating'], 'checked': e['seen']}
                e['rating_after'] = e['rating']
        doc['items'] = sorted(items, key=lambda e: e['published'], reverse=True)
        H._write(path, doc)
        os.makedirs(os.path.join(base, 'trading'), exist_ok=True)
        json.dump({'news_overnight': True}, open(os.path.join(base, 'trading/trade_settings_paper.json'), 'w'))
        syms = sorted({e['symbol'] for e in items})
        io, runner_bars = {}, {}
        for s in syms:
            pub = et(2026, 11, 16, 9, 28)
            def bars():
                r = rng.random()
                if r < 0.1:
                    return {'error': ['BarsError', 'HTTP 403: no']}
                if r < 0.15:
                    return {'value': []}
                return {'value': T.synth_bars(rng, pub.astimezone(datetime.timezone.utc) - datetime.timedelta(minutes=40),
                                              rng.randint(5, 60), rng.choice([0.6, 4.0, 22.0]))}
            io[s] = {'alpaca_bars': bars(), 'yahoo_bars': bars(),
                     'alpaca_contracts': {'error': ['OptionsError', 'HTTP 403']},
                     'yahoo_contracts': {'value': [{'type': rng.choice('CP'), 'expiry': '2026-11-20', 'strike': 5.0,
                                                    'volume': float(rng.randint(0, 900)), 'oi': 100.0} for _ in range(rng.randint(0, 6))]}}
            if rng.random() < 0.8:
                rows = []
                t = et(2026, 11, 13, 4, 0)
                px = rng.choice([0.6, 4.0, 22.0])
                while t <= et(2026, 11, 16, 9, 50):
                    if 4 <= t.hour < 20 and t.weekday() < 5:
                        c = max(0.01, px * (1 + rng.gauss(0.002, 0.012)))
                        rows.append([T.us(t), px, max(px, c) * 1.002, min(px, c) * 0.998, c, float(rng.randint(0, 30000))])
                        px = c
                    t += datetime.timedelta(minutes=1)
                runner_bars[s] = rows
        made = []
        for k, e in enumerate(items):
            made.append({'id': f"w{k:04d}", 'symbols': [e['symbol']], 'title': e.get('title') or f"{e['symbol']} news",
                         'kind': e.get('kind') or 'news', 'apis': ['finviz'], 'rating': rng.choice(['explode', 'up_lot', 'dumped']),
                         'rating_rule': e.get('rule', ''), 'rating_conf': 0.9, 'tags': [], 'url': '', 'publisher': 'x'})
        fake = os.path.join(self.tmp, 'fake_io.json')
        json.dump({'io': io, 'runner_bars': runner_bars}, open(fake, 'w'))
        return made, fake

    def test_day(self):
        base = os.path.join(self.tmp, 'base')
        T.build_fixture(base, store_lines=200)
        made, fake = self.scenario(base)
        roots = {}
        for side in ('py', 'cpp'):
            roots[side] = os.path.join(self.tmp, side)
            shutil.copytree(base, roots[side], symlinks=True)
            os.makedirs(os.path.join(roots[side], 'var/osa_news_manager'), exist_ok=True)
            # one pool thread: the checks run one after another on both sides (the Yahoo in-flight limit of 2 would
            # otherwise depend on thread timing)
            json.dump({'workers': 1}, open(os.path.join(roots[side], 'var/osa_news_manager/config.json'), 'w'))
        env = dict(os.environ, TZ='America/New_York', OSA_NEWS_HOT_FAKE_IO=fake, OSA_NEWS_HOT_FAKE_CLOCK='1',
                   OSA_NEWS_WORKER_MAX_RSS_MB='0')
        for k in ('OSAvar', 'OSAetc', 'OSA_LEARN_OUT', 'OSA_NEWS_SHADOW', 'OSA_CORE_MAIN_DATA'):
            env.pop(k, None)
        workers = {
            'py': Worker([sys.executable, os.path.join(HERE, 'news_hot_worker_fake.py')], dict(env, OSA_DATA=roots['py'])),
            'cpp': Worker([T.BIN, 'worker'], dict(env, OSA_DATA=roots['cpp'])),
        }
        try:
            for side, w in workers.items():
                a = w(op='init', dir=os.path.join(roots[side], 'var/osa_news_manager'),
                      config=os.path.join(roots[side], 'var/osa_news_manager/config.json'), data=roots[side], shadow=False)
                self.assertTrue(a['ok'], (side, a))
            times = [et(2026, 11, 15, 20, 0, 30), et(2026, 11, 15, 20, 1, 30)]
            times += [et(2026, 11, 16, 3, 58, 10), et(2026, 11, 16, 3, 59, 10), et(2026, 11, 16, 4, 0, 10), et(2026, 11, 16, 4, 1, 10)]
            times += [et(2026, 11, 16, 9, 30) + datetime.timedelta(seconds=40 * i + 7) for i in range(30)]
            n_hot = n_check = 0
            for i, t in enumerate(times):
                now = t.timestamp() + self.rng.random() * 0.5
                if i % 5 == 0:
                    named = {s: now - self.rng.uniform(0, 90000) for s in ('AAPL', 'TSLA', 'NVDA')}
                    ans = {s: clean_answer(w(op='watch', now=now, named=named)) for s, w in workers.items()}
                    self.assertEqual(ans['py'], ans['cpp'], f"watch {t}")
                batches = []
                if t.hour == 9 and i % 3 == 0:
                    batch = []
                    for it in self.rng.sample(made, min(len(made), self.rng.randint(1, 4))):
                        it = dict(it, time=H.iso(t - datetime.timedelta(minutes=self.rng.randint(0, 6))), fetched=H.iso(t))
                        batch.append(it)
                    batches = [batch]
                req = dict(op='tick', now=now, active=True, stop=False, batches=batches,
                           add_only=bool(batches) and self.rng.random() < 0.3)
                if batches and not req['add_only']:
                    # A full tick reaps the checks right after it adds its batches, so whether a check it starts is
                    # already done in that same tick is thread timing: the Python side reaps (and writes) the earlier
                    # results slowly enough that a new check ends before its turn, the C++ side does not (11/21:
                    # HLSQ after a RECHECK pass of 7). The adds go in an add_only request first, the checks end in
                    # the pause, and the full tick (same now, no batches) reaps them on both sides.
                    ans = {s: clean_answer(w(**dict(req, add_only=True))) for s, w in workers.items()}
                    self.assertEqual(ans['py'], ans['cpp'], f"tick {i} adds {t}")
                    n_hot += sum(1 for m in ans['cpp']['log'] if m.startswith('HOT'))
                    time.sleep(0.6)
                    req['batches'] = []
                ans = {s: clean_answer(w(**req)) for s, w in workers.items()}
                self.assertEqual(ans['py'], ans['cpp'], f"tick {i} {t}")
                n_hot += sum(1 for m in ans['cpp']['log'] if m.startswith('HOT'))
                n_check += sum(1 for m in ans['cpp']['log'] if m.startswith('CHECKED'))
                time.sleep(0.6)                 # the checks and the detector finish before the next tick reaps them
                for rel in ('news/hot/hot_list.json', 'news/hot/events.jsonl', 'news/hot/wake_dedupe.json', 'news/hot/trader_wake',
                            'news/hot/runners.json'):
                    x = mask_text(T.read(os.path.join(roots['py'], rel)))
                    y = mask_text(T.read(os.path.join(roots['cpp'], rel)))
                    self.assertEqual(x, y, f"{rel} after tick {i} {t}")
            ans = {s: clean_answer(w(op='reload')) for s, w in workers.items()}
            self.assertEqual(ans['py'], ans['cpp'])
            print(f"worker day: {len(times)} ticks, {n_hot} hot adds, {n_check} checks reaped")
        finally:
            for w in workers.values():
                w.close()


if __name__ == '__main__':
    unittest.main()
