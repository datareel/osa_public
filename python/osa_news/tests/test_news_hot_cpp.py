# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Parity of the C++ news hot list (osa_prod cpp/osa_news_hot, `osa_news_hot rules`) with this Python development
version: hot.py (HotList.add / qualify, same_story, read_hot, requeue, refilter, run probability), check.py with
bars.py / options.py / reader.news_for (canned Alpaca / Yahoo answers), runners.detect (canned 2 day bars), watch.build,
calibrate.py (canned daily bars) and facts.build_cache (canned .info answers). Every case runs on two copies of one
scratch data root built from real osa_data files (read only); the answers and every file written are compared byte for
byte (only timings are masked).

  OSA_NEWS_HOT_BIN=<build>/osa_news_hot python3 -m unittest tests.test_news_hot_cpp      # from python/osa_news
  OSA_NEWS_HOT_SOURCE   the data root the fixtures are copied from (default ~/osa_data); OSA_NEWS_HOT_N scales the
                        number of random cases (default 1)

NOTICE: Rules based automation from public market data. It is not financial advice.
"""

from __future__ import annotations

import copy
import datetime
import glob
import json
import os
import random
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..'))

from osa_news import bars as B  # noqa: E402
from osa_news import calibrate as C  # noqa: E402
from osa_news import check as K  # noqa: E402
from osa_news import facts as F  # noqa: E402
from osa_news import hot as H  # noqa: E402
from osa_news import options as O  # noqa: E402
from osa_news import reader as RD  # noqa: E402
from osa_news import runners as R  # noqa: E402
from osa_news import watch as W  # noqa: E402

BIN = os.environ.get('OSA_NEWS_HOT_BIN') or os.path.expanduser('~/git/osa_prod/cpp/bin/osa_news_hot')
SOURCE = os.path.expanduser(os.environ.get('OSA_NEWS_HOT_SOURCE') or '~/osa_data')
SCALE = int(os.environ.get('OSA_NEWS_HOT_N') or 1)
UTC = datetime.timezone.utc


def us(dt: datetime.datetime) -> int:
    return int(round(dt.timestamp() * 1e6))


def from_us(v: int) -> datetime.datetime:
    return datetime.datetime(1970, 1, 1, tzinfo=UTC) + datetime.timedelta(microseconds=v)


class Rules:
    """The C++ parity runner: one JSON request a line."""

    def __init__(self):
        env = dict(os.environ)
        env.pop('OSA_LEARN_OUT', None)
        env.setdefault('TZ', 'America/New_York')
        self.p = subprocess.Popen([BIN, 'rules'], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, env=env)

    def __call__(self, **req):
        line = json.dumps(req)
        if os.environ.get('OSA_NEWS_HOT_LAST'):             # the last request, to replay a failure by hand
            with open(os.environ['OSA_NEWS_HOT_LAST'], 'w') as h:
                h.write(line + '\n')
        self.p.stdin.write(line + '\n')
        self.p.stdin.flush()
        ans = json.loads(self.p.stdout.readline())
        if not ans['ok']:
            raise RuntimeError(ans['error'])
        return ans['out']

    def close(self):
        self.p.stdin.close()
        self.p.wait(10)


def read(path) -> bytes:
    try:
        with open(path, 'rb') as h:
            return h.read()
    except OSError:
        return b'<missing>'


def copy_file(src_root, dst_root, rel):
    src = os.path.join(src_root, rel)
    if os.path.exists(src):
        os.makedirs(os.path.dirname(os.path.join(dst_root, rel)), exist_ok=True)
        shutil.copy2(src, os.path.join(dst_root, rel))


def build_fixture(dst: str, store_lines: int = 6000) -> dict:
    """A scratch data root from the real one: the hot list, the facts files, the newest Finviz tables, the SEC names,
    the calibration, the priors, the by_symbol files and FAM rows of the hot list's symbols, a slice of two store days."""
    for rel in ('news/hot/hot_list.json', 'news/hot/settings.json', 'news/facts/facts.json', 'news/calibration/calibration.json',
                'screeners/sip/reports/sip_candidates.csv', 'db/news/sec/company_tickers.json', 'learn/priors/priors.json'):
        copy_file(SOURCE, dst, rel)
    md = os.path.join(SOURCE, 'var', 'stock_market_data')
    for name in ('overview', 'technical', 'ownership'):
        files = glob.glob(os.path.join(md, f"finvizelite_{name}_stock_table_*.csv"))
        if files:
            copy_file(SOURCE, dst, os.path.relpath(max(files, key=os.path.getmtime), SOURCE))
    hot = json.load(open(os.path.join(dst, 'news/hot/hot_list.json'))).get('items') or []
    syms = sorted({e['symbol'] for e in hot})
    for s in syms:
        copy_file(SOURCE, dst, f"db/news/by_symbol/{s}.json")
        copy_file(SOURCE, dst, f"var/osa_fam/fundamentals/{s}.json")
    days = sorted(d for d in os.listdir(os.path.join(SOURCE, 'db/news/store')) if d[:2] == '20')[-3:-1]
    items = []
    for d in days:
        out = os.path.join(dst, 'db/news/store', d)
        os.makedirs(out, exist_ok=True)
        with open(os.path.join(SOURCE, 'db/news/store', d, 'news.jsonl'), 'rb') as src, \
                open(os.path.join(out, 'news.jsonl'), 'wb') as h:
            for k, line in enumerate(src):
                if k >= store_lines:
                    break
                h.write(line)
                try:
                    items.append(json.loads(line))
                except ValueError:
                    pass
    return {'hot': hot, 'symbols': syms, 'items': items, 'days': days}


class Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not os.path.exists(BIN):
            raise unittest.SkipTest(f"no C++ build at {BIN} (OSA_NEWS_HOT_BIN)")
        cls.tmp = tempfile.mkdtemp(prefix='news_hot_cpp_')
        cls.base = os.path.join(cls.tmp, 'base')
        cls.fx = build_fixture(cls.base)
        cls.rules = Rules()
        cls.rng = random.Random(20261118)

    @classmethod
    def tearDownClass(cls):
        cls.rules.close()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def roots(self, name):
        a, b = os.path.join(self.tmp, name + '_py'), os.path.join(self.tmp, name + '_cpp')
        for d in (a, b):
            shutil.rmtree(d, ignore_errors=True)
            shutil.copytree(self.base, d, symlinks=True)
        return a, b

    def same_files(self, a, b, rels, mask=None):
        for rel in rels:
            x, y = read(os.path.join(a, rel)), read(os.path.join(b, rel))
            if mask:
                x, y = mask(x), mask(y)
            self.assertEqual(x, y, rel)


# ---------------------------------------------------------------------------------------------------------------
class SameStoryTest(Base):
    def test_same_story(self):
        titles = [e.get('title', '') for e in self.fx['hot']] + [i.get('title', '') for i in self.fx['items'][:3000]]
        titles += ['CORRECTION: ' + t for t in titles[:50]] + [t + ' - Reuters' for t in titles[:50]]
        n = 0
        for _ in range(4000 * SCALE):
            a = self.rng.choice(titles)
            b = self.rng.choice(titles) if self.rng.random() < 0.6 else ' '.join(a.split()[:max(1, len(a.split()) - 2)]) + ' shares'
            thr = self.rng.choice([0.3, 0.5, 0.7])
            self.assertEqual(self.rules(fn='same_story', a=a, b=b, thr=thr), H.same_story(a, b, thr), (a, b, thr))
            n += 1
        print(f"same_story: {n} pairs")


# ---------------------------------------------------------------------------------------------------------------
class HotAddTest(Base):
    def test_add_batches(self):
        a, b = self.roots('add')
        items = [i for i in self.fx['items'] if isinstance(i, dict) and i.get('symbols') and i.get('id')]
        hotr = [i for i in items if i.get('rating') in H.HOT]
        # items made from the real hot entries (new ids, sometimes reworded or the other way, the times moved), so
        # many qualify: new stories, story copies, stronger copies, old news, other liquidity
        made = []
        for k, e in enumerate(self.fx['hot'] * 4):
            words = (e.get('title') or '').split()
            title = e.get('title') or ''
            r = self.rng.random()
            if r < 0.3 and len(words) > 4:
                title = ' '.join(words[:-1]) + ' ' + self.rng.choice(['today', 'shares', 'Reuters'])
            elif r < 0.4:
                title = 'Correction: ' + title
            pub = H.parse_iso(e['published']) + datetime.timedelta(minutes=self.rng.choice([0, 5, 90, 500]))
            seen = pub + datetime.timedelta(seconds=self.rng.choice([3, 60, 3000, 20000]))
            made.append({'id': f"t{k:05d}{e['id'][:8]}", 'symbols': [e['symbol']] + (['AAPL'] if self.rng.random() < 0.1 else []),
                         'title': title, 'time': H.iso(pub), 'fetched': H.iso(seen), 'kind': e.get('kind', 'news'),
                         'apis': self.rng.sample(['finviz', 'alpaca', 'benzinga', 'wires'], self.rng.randint(1, 3)),
                         'rating': self.rng.choice([e['rating'], 'explode', 'up_lot', 'dumped', 'up_little']),
                         'rating_rule': e.get('rule', ''), 'rating_conf': self.rng.choice([0.9, 0.6, 0.45, None]),
                         'tags': e.get('tags') or [], 'url': e.get('url', ''), 'publisher': e.get('publisher', '')})
        pool = made * 6 + hotr + items[:2000]
        self.rng.shuffle(pool)
        n_new = 0
        steps = 80 * SCALE
        for step in range(steps):
            batch = [copy.deepcopy(self.rng.choice(pool)) for _ in range(self.rng.randint(1, 12))]
            for it in batch:
                if self.rng.random() < 0.3:
                    it.pop('subjects', None)
                if self.rng.random() < 0.2:
                    it.pop('rating', None)
            fetched = max((H.parse_iso(i.get('fetched')) or H.parse_iso(i.get('time')) or H.utc_now()) for i in batch)
            now = fetched + datetime.timedelta(seconds=self.rng.uniform(0, 600))
            now = now.replace(microsecond=self.rng.randint(0, 999999))
            with mock.patch.object(RD, 'utc_now', lambda: now):
                py = H.HotList(a, clock=lambda: now).add(batch)
            cpp = self.rules(fn='hot_add', data=b, items=batch, now_us=us(now))
            self.assertEqual(json.loads(json.dumps(py)), cpp, step)
            self.same_files(a, b, ['news/hot/hot_list.json', 'news/hot/events.jsonl'])
            n_new += len(py)
        print(f"hot_add: {steps} batches, {n_new} new entries")

    def test_qualify_reasons(self):
        items = [i for i in self.fx['items'] if isinstance(i, dict) and i.get('symbols') and i.get('id')]
        n = 0
        for it in self.rng.sample(items, min(len(items), 1500 * SCALE)):
            sym = self.rng.choice(it['symbols'])
            now = (H.parse_iso(it.get('fetched')) or H.utc_now()) + datetime.timedelta(seconds=self.rng.choice([5, 900, 20000]))
            py = H.HotList(self.base, clock=lambda: now).qualify(it, sym, now)
            cpp = self.rules(fn='qualify', data=self.base, item=it, symbol=sym, now_us=us(now))
            self.assertEqual(json.loads(json.dumps(list(py))), cpp, (it.get('id'), sym))
            n += 1
        print(f"qualify: {n} item / symbol pairs")


# ---------------------------------------------------------------------------------------------------------------
def synth_bars(rng, start: datetime.datetime, n: int, px: float):
    out = []
    t = start
    for _ in range(n):
        o = px
        c = max(0.01, px * (1 + rng.gauss(0, 0.01)))
        h, lo = max(o, c) * (1 + abs(rng.gauss(0, 0.003))), min(o, c) * (1 - abs(rng.gauss(0, 0.003)))
        bar = {'t': t.strftime('%Y-%m-%dT%H:%M:%SZ'), 'o': round(o, 4), 'h': round(h, 4), 'l': round(lo, 4), 'c': round(c, 4),
               'v': rng.choice([rng.randint(0, 50000), rng.randint(0, 900), 0])}
        if rng.random() < 0.5:
            bar['n'] = rng.randint(0, 300)
            bar['vw'] = round((h + lo + c) / 3, 4)
        if rng.random() < 0.1:
            bar['v'] = float(bar['v'])
        out.append(bar)
        px = c
        t += datetime.timedelta(minutes=1)
    return out


def canned(c):
    def fn(*a, **k):
        if 'error' in c:
            t, m = c['error']
            if t == 'BarsError':
                raise B.BarsError(m)
            if t == 'OptionsError':
                raise O.OptionsError(m)
            raise {'TimeoutError': TimeoutError, 'ValueError': ValueError, 'OSError': OSError}.get(t, RuntimeError)(m)
        return copy.deepcopy(c['value'])
    return fn


def canned_contracts(c):
    f = canned(c)

    def fn(*a, **k):
        v = f()
        for x in v:
            x['expiry'] = datetime.date.fromisoformat(x['expiry'])
        return v
    return fn


class CheckTest(Base):
    def io(self, now, pub):
        rng = self.rng
        start = pub - datetime.timedelta(minutes=rng.randint(0, 60))
        px = rng.choice([0.4, 2.5, 7.0, 31.0])
        def bars():
            r = rng.random()
            if r < 0.15:
                return {'error': ['BarsError', 'HTTP 403: {"message":"subscription does not permit"}']}
            if r < 0.22:
                return {'value': []}
            if r < 0.27:
                return {'error': ['TimeoutError', 'timed out']}
            return {'value': synth_bars(rng, start, rng.randint(1, 120), px)}

        def contracts(alpaca):
            r = rng.random()
            if r < 0.2:
                return {'error': ['OptionsError', 'HTTP 403'] if alpaca else ['ValueError', 'no chain']}
            if r < 0.3:
                return {'value': []}
            today = now.date()
            out = []
            for _ in range(rng.randint(1, 30)):
                out.append({'type': rng.choice('CP'), 'expiry': (today + datetime.timedelta(days=rng.randint(0, 30))).isoformat(),
                            'strike': round(px * rng.uniform(0.7, 1.3) * 2) / 2 or 0.5,
                            'volume': float(rng.randint(0, 5000)), 'oi': None if alpaca else float(rng.randint(0, 9000))})
            return {'value': out}
        return {'alpaca_bars': bars(), 'yahoo_bars': bars(), 'alpaca_contracts': contracts(True), 'yahoo_contracts': contracts(False)}

    def py_check(self, data, entry, settings, io, now):
        B._alpaca_paused.update(until=0.0, why='')
        O._opra_paused.update(until=0.0, why='')
        O._yahoo.update(until=0.0)
        mb = B.minute_bars.__defaults__
        act = O.activity.__defaults__
        yb = B.yahoo_bars
        try:
            B.minute_bars.__defaults__ = (None, 8, None, canned(io['alpaca_bars']), canned(io['yahoo_bars']), None, None)
            O.activity.__defaults__ = (None, None, canned_contracts(io['alpaca_contracts']),
                                       canned_contracts(io['yahoo_contracts']), None)
            B.yahoo_bars = canned(io['yahoo_bars'])
            with mock.patch.object(RD, 'utc_now', lambda: now):
                out = K.Checker(data, settings, clock=lambda: now).check(entry)
        finally:
            B.minute_bars.__defaults__, O.activity.__defaults__, B.yahoo_bars = mb, act, yb
        out.pop('seconds', None)
        return json.loads(json.dumps(out))

    def test_check(self):
        entries = [e for e in self.fx['hot']]
        n = 0
        for k in range(300 * SCALE):
            e = copy.deepcopy(self.rng.choice(entries))
            e['rating'] = self.rng.choice(['explode', 'up_lot', 'down_lot', 'dumped', e['rating']])
            pub = H.parse_iso(e['published'])
            now = pub + datetime.timedelta(seconds=self.rng.choice([30, 400, 1900, 7200]), microseconds=self.rng.randint(0, 999999))
            if self.rng.random() < 0.3 and e.get('check'):
                e['check'] = dict(e['check'], options={'call_volume': float(self.rng.randint(0, 3000))})
            settings = {'quote': self.rng.random() < 0.95, 'options': self.rng.random() < 0.8, 'shadow_yahoo': self.rng.random() < 0.7}
            io = self.io(now, pub)
            py = self.py_check(self.base, e, settings, io, now)
            cpp = self.rules(fn='check', data=self.base, entry=e, settings=settings, io=io, now_us=us(now))
            self.assertEqual(py, cpp, (k, e['key']))
            n += 1
        print(f"check: {n} checks")

    def test_store_and_apply(self):
        a, b = self.roots('apply')
        n = 0
        for k in range(200 * SCALE):
            doc = json.load(open(os.path.join(a, 'news/hot/hot_list.json')))
            if not doc['items']:
                break
            e = self.rng.choice(doc['items'])
            res = {'verdict': 'confirm', 'rating_after': self.rng.choice(list(H.SCORE)), 'points': 0, 'reasons': [],
                   'provisional': self.rng.random() < 0.5, 'provisional_why': '', 'quote': {'source': 'alpaca_sip'},
                   'volume_after': {}, 'lag_sec': None, 'shadow': None if self.rng.random() < 0.5 else {'lag_sec': 1.5, 'volume_after': {}},
                   'options': None, 'facts': {},
                   'checked': (H.utc_now() + datetime.timedelta(seconds=k - 100)).strftime('%Y-%m-%dT%H:%M:%SZ'), 'seconds': 0.31}
            self.assertEqual(json.loads(json.dumps(K.store(copy.deepcopy(e), res))),
                             self.rules(fn='store', entry=e, result=res))
            py = K.apply(a, e['key'], res)
            cpp = self.rules(fn='apply', data=b, key=e['key'], result=res)
            self.assertEqual(json.loads(json.dumps(py)), cpp)
            self.same_files(a, b, ['news/hot/hot_list.json', 'news/hot/events.jsonl'])
            n += 1
        print(f"store / apply: {n}")


# ---------------------------------------------------------------------------------------------------------------
class RequeueTest(Base):
    def test_requeue(self):
        n = 0
        for k in range(40 * SCALE):
            a, b = self.roots('requeue')
            doc = json.load(open(os.path.join(a, 'news/hot/hot_list.json')))
            items = doc['items']
            seen = sorted(H.parse_iso(e['seen']) for e in items if H.parse_iso(e.get('seen')))
            if not seen:
                self.skipTest('empty hot list')
            now = seen[-1] + datetime.timedelta(minutes=self.rng.randint(1, 600), microseconds=self.rng.randint(0, 999999))
            for e in items:                     # some of them requeued already, some for the night
                r = self.rng.random()
                if r < 0.2:
                    e['requeued_at'] = e['seen']
                    e['requeued_for'] = self.rng.choice(['night', 'open'])
            for p in (a, b):
                H._write(os.path.join(p, 'news/hot/hot_list.json'), doc)
            ranges = []
            t0 = seen[0].replace(second=0, microsecond=0)
            while t0 < now:
                if self.rng.random() < 0.5:
                    ranges.append([us(t0), us(t0 + datetime.timedelta(hours=self.rng.randint(1, 8)))])
                t0 += datetime.timedelta(hours=self.rng.randint(1, 10))
            checks = {}
            for e in items:
                if self.rng.random() < 0.7:
                    checks[e['key']] = {'verdict': 'confirm', 'rating_after': self.rng.choice(list(H.SCORE)), 'points': 0,
                                        'reasons': ['x'], 'provisional': self.rng.random() < 0.5, 'checked': e['seen']}
                elif self.rng.random() < 0.5:
                    checks[e['key']] = {'error': 'boom'}

            class Chk:
                def check(self, e):
                    c = checks.get(e['key'])
                    if c is None or 'error' in c:
                        raise RuntimeError('no canned check')
                    return dict(c)
            ratings = self.rng.choice([None, ['explode', 'up_lot'], ['explode', 'up_lot', 'down_lot', 'dumped']])
            stage = self.rng.choice(['open', 'night'])
            fresh_at = now + datetime.timedelta(seconds=self.rng.choice([0, 90])) if self.rng.random() < 0.5 else None
            days = self.rng.choice([1, 5])

            def mopen(ts, ranges=ranges):
                v = int(round(ts * 1e6))
                return any(x <= v < y for x, y in ranges)
            prog = {}
            py = H.requeue(a, now.timestamp(), mopen, days, checker=Chk() if checks else None,
                           fresh_at=fresh_at.timestamp() if fresh_at else None, ratings=ratings, stage=stage, progress=prog)
            cpp = self.rules(fn='requeue', data=b, now_us=us(now), days=days, checks=checks or None,
                             fresh_at_us=us(fresh_at) if fresh_at else None, ratings=ratings, stage=stage, market_open_ranges=ranges)
            self.assertEqual(json.loads(json.dumps(py)), cpp['done'], k)
            self.same_files(a, b, ['news/hot/hot_list.json', 'news/hot/events.jsonl'])
            n += len(py)
        print(f"requeue: {40 * SCALE} passes, {n} entries requeued")

    def test_score_entry(self):
        n = 0
        for e in self.fx['hot'] * (3 * SCALE):
            e = copy.deepcopy(e)
            for k in ('price', 'float_shares', 'market_cap', 'rule'):
                if self.rng.random() < 0.3:
                    e[k] = None
            if self.rng.random() < 0.3:
                e['prior_move_pct'] = self.rng.uniform(-20, 20)
                e['n_stories'] = self.rng.randint(1, 6)
                e['short_float'] = self.rng.uniform(0, 0.4)
            with mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop('OSA_LEARN_OUT', None)
                py = H.run_probability(e, self.base)
            self.assertEqual(py, self.rules(fn='score_entry', data=self.base, entry=e), e.get('key'))
            n += 1
        print(f"score_entry: {n}")

    def test_read_hot_and_refilter(self):
        now = H.utc_now()
        for m in (None, 30, 240, 1440, 10000):
            for ratings in (None, ['explode', 'up_lot']):
                for up in (False, True):
                    py = H.read_hot(self.base, max_age_min=m, ratings=ratings, up_only=up, now=now)
                    cpp = self.rules(fn='read_hot', data=self.base, max_age_min=m, ratings=ratings, up_only=up, now_us=us(now))
                    self.assertEqual(json.loads(json.dumps(py)), cpp)
        a, b = self.roots('refilter')
        self.assertEqual(json.loads(json.dumps(H.refilter(a, apply=True))), self.rules(fn='refilter', data=b, apply=True))
        self.same_files(a, b, ['news/hot/hot_list.json'])


# ---------------------------------------------------------------------------------------------------------------
class DetectTest(Base):
    def frame(self, rows):
        import pandas as pd
        idx = pd.to_datetime([r[0] for r in rows], unit='us', utc=True).tz_convert('America/New_York')
        return pd.DataFrame({'Open': [r[1] for r in rows], 'High': [r[2] for r in rows], 'Low': [r[3] for r in rows],
                             'Close': [r[4] for r in rows], 'Volume': [r[5] for r in rows]}, index=idx)

    def test_detect(self):
        n = 0
        for k in range(60 * SCALE):
            a, b = self.roots('detect')
            hot = json.load(open(os.path.join(a, 'news/hot/hot_list.json')))['items']
            pubs = [H.parse_iso(e['published']) for e in hot if H.parse_iso(e.get('published'))]
            now = (max(pubs) if pubs else H.utc_now()) + datetime.timedelta(minutes=self.rng.randint(0, 200),
                                                                           microseconds=self.rng.randint(0, 999999))
            now_et = now.astimezone(R._et())
            syms = sorted({e['symbol'] for e in hot})
            # today's store file with halts, the movers screen
            day = now_et.strftime('%Y-%m-%d')
            halts = self.rng.sample(syms, min(3, len(syms))) + ['HALTX']
            # one movers screen per phase, the same file in both roots (drawn once: drawing it per root gave the two
            # sides different movers whenever the files counted as today's, as on the fixtures' own day 11/20)
            screens = {ph: 'Ticker,Change\n' + ''.join(f" {s.lower()} ,{self.rng.random()}\n"
                                                        for s in self.rng.sample(syms, min(30, len(syms))))
                       for ph in ('pre', 'regular', 'post')}
            for p in (a, b):
                d = os.path.join(p, 'db/news/store', day)
                os.makedirs(d, exist_ok=True)
                with open(os.path.join(d, 'news.jsonl'), 'a') as h:
                    for s in halts:
                        h.write(json.dumps({'kind': 'halt', 'symbols': [s], 'title': f"{s} halt"}) + '\n')
                    h.write('{"kind": "news", "title": "not a halt"}\n')
                rep = os.path.join(p, 'screeners/sip/reports')
                os.makedirs(rep, exist_ok=True)
                for ph, text in screens.items():
                    with open(os.path.join(rep, f"sip_movers_{ph}.csv"), 'w') as h:
                        h.write(text)
            bars, frames = {}, {}
            for s in syms + ['HALTX']:
                if self.rng.random() < 0.15:
                    continue
                rows = []
                t = (now_et - datetime.timedelta(days=1)).replace(hour=4, minute=0, second=0, microsecond=0)
                px = self.rng.choice([0.5, 3.0, 12.0])
                while t <= now_et:
                    if self.rng.random() < 0.97:
                        c = max(0.01, px * (1 + self.rng.gauss(0.001, 0.01)))
                        v = float(self.rng.randint(0, 40000)) if self.rng.random() > 0.02 else float('nan')
                        rows.append([us(t), px, max(px, c) * 1.002, min(px, c) * 0.998, c, v])
                        px = c
                    t += datetime.timedelta(minutes=1)
                    if t.hour >= 20:
                        t = (t + datetime.timedelta(days=1)).replace(hour=4, minute=0)
                if rows:
                    bars[s] = rows
                    frames[s] = self.frame(rows)
            error = self.rng.random() < 0.05
            settings = {'min_gain_pct': self.rng.choice([5.0, 10.0]), 'min_score': self.rng.choice([1, 2, 3])}
            R._HALTS.update(path=None, ino=None, size=0, symbols=set())

            def bars_fn(cands):
                if error:
                    raise RuntimeError('yahoo down')
                return {s: frames[s].copy() for s in cands if s in frames}
            py = R.detect(a, settings=settings, bars_fn=bars_fn, now=now)
            py.pop('seconds')
            cpp = self.rules(fn='detect', data=b, settings=settings, now_us=us(now),
                             bars={'error': ['RuntimeError', 'yahoo down']} if error else
                             {s: [[r[0], r[1], r[2], r[3], r[4], None if r[5] != r[5] else r[5]] for r in v] for s, v in bars.items()})
            self.assertEqual(json.loads(json.dumps(py, default=str)), cpp, k)
            mask = lambda x: b'\n'.join(l for l in x.split(b'\n') if b'"seconds"' not in l)
            self.same_files(a, b, ['news/hot/runners.json'], mask)
            n += len(py['runners'])
        print(f"detect: {60 * SCALE} passes, {n} runners")


# ---------------------------------------------------------------------------------------------------------------
class WatchTest(Base):
    def test_build_on_live(self):
        day = datetime.datetime.now(R._et()).strftime('%Y-%m-%d')
        hot = [e['symbol'] for e in self.fx['hot']] + ['^VIX', 'bad sym']
        named = {s: 1.0 + i for i, s in enumerate(['AAPL', 'MSFT', 'ZZZZ', 'TSLA'])}
        py = W.build(SOURCE, datetime.datetime.strptime(day, '%Y-%m-%d'), named, hot)
        cpp = self.rules(fn='watch_build', data=SOURCE, day=day, named=named, hot=hot)
        self.assertEqual(json.dumps(py), json.dumps(cpp))
        print(f"watch.build: {len(py)} symbols")


# ---------------------------------------------------------------------------------------------------------------
class CalibrateTest(Base):
    def test_calibrate(self):
        n = 0
        for k in range(6 * SCALE):
            a, b = self.roots('calib')
            today = self.fx['days'][-1]
            items = C.load_items(a, None, None)
            syms = sorted({s for i in items for s in i['subjects']})
            daily = {}
            for s in syms:
                if self.rng.random() < 0.1:
                    continue
                d = datetime.date.fromisoformat(today) - datetime.timedelta(days=20)
                px = self.rng.choice([1.0, 5.0, 40.0])
                rows = []
                while d <= datetime.date.fromisoformat(today):
                    if d.weekday() < 5:
                        c = max(0.01, px * (1 + self.rng.gauss(0, 0.08)))
                        rows.append([d.isoformat(), px, max(px, c) * (1 + abs(self.rng.gauss(0, 0.05))), min(px, c) * (1 - abs(self.rng.gauss(0, 0.05))), c])
                        px = c
                    d += datetime.timedelta(days=1)
                daily[s] = rows
            min_n = self.rng.choice([1, 3, 20])
            max_symbols = self.rng.choice([0, 50, 3000])

            def fetch(stale, start, end, deadline=None):
                return {s: [tuple(r) for r in daily[s]] for s in sorted(set(stale)) if s in daily and daily[s]}
            cache = C.DailyCache(a, fetch=fetch, today=today)
            py = C.calibrate(a, days=self.rng.choice([5, 90]), cache=cache, min_n=min_n, today=today, max_minutes=0,
                             max_symbols=max_symbols)
            days = int((datetime.date.fromisoformat(py['to']) - datetime.date.fromisoformat(py['from'])).days)
            py.pop('updated')
            cpp = self.rules(fn='calibrate', data=b, today=today, days=days, min_n=min_n, max_symbols=max_symbols, daily=daily)
            self.assertEqual(json.loads(json.dumps(py)), cpp, k)
            mask = lambda x: b'\n'.join(l for l in x.split(b'\n') if b'"updated"' not in l)
            self.same_files(a, b, ['news/calibration/calibration.json'], mask)
            self.same_files(a, b, ['news/calibration/report.txt', 'news/calibration/daily.json'])
            self.assertEqual(json.loads(json.dumps(C.calibrated_conf(a))), self.rules(fn='calibrated_conf', data=b))
            n += py['measured']
        print(f"calibrate: {6 * SCALE} runs, {n} item-stock pairs measured")


# ---------------------------------------------------------------------------------------------------------------
class FactsTest(Base):
    def test_get_and_fam(self):
        f = F.Facts(self.base)
        syms = self.fx['symbols'] + self.rng.sample(sorted(f.all()), min(400, len(f.all()))) + ['NOPE']
        for s in syms:
            self.assertEqual(json.loads(json.dumps(f.get(s))), self.rules(fn='facts_get', data=self.base, symbol=s), s)
            self.assertEqual(json.loads(json.dumps(K.fam_fundamentals(self.base, s))),
                             self.rules(fn='fam_fundamentals', data=self.base, symbol=s), s)
        print(f"facts get / FAM rows: {len(syms)} symbols")

    def test_build_cache(self):
        n = 0
        for k in range(8 * SCALE):
            a, b = self.roots('facts')
            allsyms = sorted(F.Facts(a).all())
            syms = self.rng.sample(allsyms, min(len(allsyms), 120)) + self.fx['symbols']
            info = {}
            for s in syms:
                r = self.rng.random()
                if r < 0.15:
                    continue                        # Yahoo failed
                rec = {}
                if r < 0.9:
                    rec['totalCash'] = self.rng.randint(0, 10 ** 9)
                    rec['operatingCashflow'] = self.rng.choice([None, -self.rng.randint(1, 10 ** 8), self.rng.randint(0, 10 ** 8)])
                    rec['floatShares'] = self.rng.randint(10 ** 5, 10 ** 9)
                    rec['shortPercentOfFloat'] = round(self.rng.random() * 0.4, 4)
                    rec['sector'] = 'Technology'
                    if self.rng.random() < 0.5:
                        rec['fullTimeEmployees'] = self.rng.randint(1, 5000)
                info[s] = {k2: v for k2, v in rec.items() if v is not None}
            clock = 1795000000.0 + k * 3600
            kw = dict(max_symbols=self.rng.choice([50, 1500]), fresh_hours=self.rng.choice([0, 20]),
                      runway_max_cap=self.rng.choice([0, 2e9]), save_every=self.rng.choice([10, 100]))

            def info_fn(s):
                if s not in info:
                    raise RuntimeError('no info')
                out = {key: info[s][kk] for kk, key in F.INFO_KEYS.items() if info[s].get(kk) is not None}
                if out:
                    out['runway_months'] = F.runway(out.get('total_cash'), out.get('operating_cash_flow'))
                return out
            py = F.build_cache(a, symbols=syms, rate_per_min=0, info=info_fn, clock=lambda: clock, workers=1,
                               max_minutes=0, request_timeout=0, **kw)
            cpp = self.rules(fn='facts_build', data=b, symbols=syms, info=info, clock=clock, **kw)
            self.assertEqual(json.loads(json.dumps(py)), cpp, k)
            pa = json.load(open(os.path.join(a, 'news/facts/facts.json')))
            pb = json.load(open(os.path.join(b, 'news/facts/facts.json')))
            self.assertEqual(pa, pb, k)
            n += cpp['yahoo']
        print(f"facts build: {8 * SCALE} runs, {n} Yahoo reads")


if __name__ == '__main__':
    unittest.main()
