# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Parity of the grid's bar reads in C++ (cpp/osa_trader/mtf_feed.h; cpp/bin/osa_trader_rules) with the Python ones
(osa_sip/mtf_matrix.py for_ticker / prior_m1 / today_bars / _prior_days and osa_sip/htf_context.py fetch), which stay
the development versions and the reference: python3 -m unittest tests.test_trader_mtf_feed_cpp (from python/osa_sip).
Scratch data roots with and without the day's bar cache, the prior days' cache and the higher-timeframe cache (some
corrupt or wrongly shaped), one canned Alpaca source (sometimes failing): the same grid, the same bars calls (symbols,
start, end, timeframe, adjustment, timeout) and byte-identical cache files afterwards.
"""

from __future__ import annotations

import datetime
import json
import os
import random
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE.parent.parent))

from osa_sip import bar_cache, htf_context, mtf_matrix as M  # noqa: E402
from osa_sip.var_paths import sip_cache  # noqa: E402
from tests.test_trader_plan_rules_cpp import BIN, run_cpp  # noqa: E402
from tests.test_trader_risk_cpp import canon  # noqa: E402

TRIALS = int(os.environ.get('OSA_MTF_FEED_TRIALS', '160'))
SYMS = ['ABC', 'XYZQ', 'NVDA']


def utc_iso(t: datetime.datetime) -> str:
    return t.astimezone(datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def bars(r, start_utc: datetime.datetime, n: int, step: datetime.timedelta, price: float, dup: bool) -> list:
    out, t = [], start_utc
    for _ in range(n):
        o = price
        c = max(0.05, price * (1 + r.gauss(0, 0.01)))
        out.append({'t': utc_iso(t), 'o': round(o, 4), 'h': round(max(o, c) * 1.003, 4), 'l': round(min(o, c) * 0.997, 4),
                    'c': round(c, 4), 'v': r.choice([0, r.randint(1, 50000), None]) if r.random() < 0.9 else r.randint(1, 9)})
        if dup and r.random() < 0.03:
            out.append(dict(out[-1], c=round(c * 1.01, 4)))
        price = c
        t += step
    return out


def scenario(seed: int):
    r = random.Random(seed)
    sym = r.choice(SYMS)
    day = datetime.date(2026, 10, 1) + datetime.timedelta(days=r.randint(0, 45))
    while day.weekday() >= 5:
        day += datetime.timedelta(days=1)
    et = __import__('zoneinfo').ZoneInfo('America/New_York')
    now = datetime.datetime(day.year, day.month, day.day, r.randint(4, 19), r.randint(0, 59), r.choice([0, 7, 59]))
    open_utc = datetime.datetime(day.year, day.month, day.day, 4, tzinfo=et)
    dup = r.random() < 0.3
    price = r.uniform(0.5, 80)
    today = bars(r, open_utc, r.randint(0, 600), datetime.timedelta(minutes=1), price, dup)
    prior_start = datetime.datetime.combine(datetime.date.fromisoformat(M._prior_days(day.isoformat())[0]),
                                            datetime.time(4), tzinfo=et)
    prior = bars(r, prior_start, r.randint(0, 900), datetime.timedelta(minutes=r.choice([1, 3])), price, dup)
    daily = bars(r, open_utc - datetime.timedelta(days=r.randint(30, 400)), r.randint(0, 260), datetime.timedelta(days=1), price, dup)
    m60 = bars(r, open_utc - datetime.timedelta(days=r.randint(5, 90)), r.randint(0, 900), datetime.timedelta(hours=1), price, dup)
    canned = {'1Min': {sym: prior} if r.random() < 0.9 else {}, '1Day': {sym: daily} if r.random() < 0.9 else {},
              '1Hour': {sym: m60} if r.random() < 0.9 else {}}
    state = {'today': r.random() < 0.8, 'prior': r.choice(['none', 'ok', 'corrupt']),
             'htf': r.choice(['none', 'ok', 'corrupt', 'nokey'])}
    return dict(sym=sym, day=day.isoformat(), now=now.isoformat(), today=today, prior=prior, daily=daily, m60=m60,
                canned=canned, state=state, fail=r.random() < 0.1)


def seed_root(root: Path, sc: dict) -> None:
    sym, day, st = sc['sym'], sc['day'], sc['state']
    if st['today'] and sc['today']:
        bar_cache.put(root, day, sym, sc['today'])
    cache = sip_cache(root)
    if st['prior'] != 'none':
        f = cache / 'mtf' / day / f'{sym}.json'
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps(sc['prior'][: len(sc['prior']) // 2]) if st['prior'] == 'ok' else '{"broken": ')
    if st['htf'] != 'none':
        f = cache / 'htf' / day / f'{sym}.json'
        f.parent.mkdir(parents=True, exist_ok=True)
        doc = {'daily': sc['daily'][:40], 'm60': sc['m60'][:200]}
        f.write_text(json.dumps(doc) if st['htf'] == 'ok' else ('[1, 2' if st['htf'] == 'corrupt' else json.dumps({'daily': []})))


def files_of(root: Path) -> dict:
    return {str(p.relative_to(root)): p.read_bytes() for p in sorted(root.rglob('*')) if p.is_file()}


def py_run(root: Path, sc: dict, fn: str):
    calls = []

    def fake(symbols, start, end=None, **kw):
        calls.append({'symbols': list(symbols), 'start': start.isoformat(), 'end': end.isoformat() if end else '',
                      'timeframe': kw.get('timeframe', '1Min'), 'adjustment': kw.get('adjustment', ''),
                      'timeout': float(kw.get('timeout'))})
        if sc['fail']:
            raise ConnectionError('canned failure')
        by = sc['canned'].get(kw.get('timeframe', '1Min'), {})
        return {s: by[s] for s in symbols if s in by}

    M._MEMO.clear()
    if fn == 'for_ticker':
        out = M.for_ticker(sc['sym'], sc['now'], root, bars_many=fake)
        out = {k: v for k, v in out.items() if k != 'ms'}
    elif fn == 'prior_m1':
        try:
            out = M.prior_m1(sc['sym'], sc['day'], root, fake)
        except Exception as error:      # noqa: BLE001
            out = {'raised': type(error).__name__}
    else:
        try:
            got = htf_context.fetch([sc['sym'], 'ZZZ'], sc['day'], root, bars_many=fake)
            out = {s: [None, None] for s in got}
            # the frames: compare the cache file contents (written) and the frame sizes
            out = {s: [len(p[0]), len(p[1])] for s, p in got.items()}
        except Exception as error:      # noqa: BLE001
            out = {'raised': type(error).__name__}
    return out, calls


class MtfFeedParity(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        if not os.access(BIN, os.X_OK):
            raise AssertionError(f"{BIN} is not built: cmake --build cpp/build --target osa_trader_rules")

    def test_prior_days(self):
        cs, want = [], []
        d = datetime.date(2026, 1, 1)
        for i in range(800):
            day = (d + datetime.timedelta(days=i)).isoformat()
            n = 1 + i % 6
            cs.append(('mtf_feed.prior_days', {'day': day, 'n': n}))
            want.append(M._prior_days(day, n))
        got = run_cpp(cs)
        bad = [(c, w, g) for c, w, g in zip(cs, want, got) if not g['ok'] or g['result'] != w]
        self.assertEqual(len(bad), 0, str(bad[:3]))

    def test_reads(self):
        bad, n = [], 0
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            for seed in range(TRIALS):
                sc = scenario(seed)
                for fn in ('for_ticker', 'prior_m1', 'htf_fetch'):
                    a, b = tmp / f"{seed}_{fn}_py", tmp / f"{seed}_{fn}_cpp"
                    a.mkdir()
                    seed_root(a, sc)
                    shutil.copytree(a, b)
                    want, wcalls = py_run(a, sc, fn)
                    args = {'symbol': sc['sym'], 'now': sc['now'], 'day': sc['day'], 'data_dir': str(b), 'canned': sc['canned'],
                            'fail': sc['fail'], 'clear': True, 'symbols': [sc['sym'], 'ZZZ']}
                    g = run_cpp([(f'mtf_feed.{fn}', args)])[0]
                    n += 1
                    if not g['ok']:
                        got, gcalls = {'raised': g.get('error', '')}, None
                    else:
                        got, gcalls = g['result']['result'], g['result']['calls']
                        if fn == 'htf_fetch' and 'raised' not in got:
                            got = {s: [len(p[0]), len(p[1])] for s, p in got.items()}
                    same = canon(want) == canon(got)
                    fa, fb = files_of(a), files_of(b)
                    if not same or canon(wcalls) != canon(gcalls) or fa != fb:
                        diff = sorted(k for k in set(fa) | set(fb) if fa.get(k) != fb.get(k))
                        bad.append((seed, fn, sc['state'], sc['fail'], canon(want)[:300], canon(got)[:300],
                                    wcalls if canon(wcalls) != canon(gcalls) else '', gcalls if canon(wcalls) != canon(gcalls) else '', diff[:3]))
        print(f"\nmtf feed parity: {n} reads, {len(bad)} differences", file=sys.stderr)
        self.assertEqual(len(bad), 0, str(bad[:2])[:3000])

    def test_today_bars(self):
        bad = []
        with tempfile.TemporaryDirectory() as tmp:
            for seed in range(60):
                sc = scenario(seed + 1000)
                root = Path(tmp) / str(seed)
                root.mkdir()
                seed_root(root, sc)
                df = M.today_bars(root, sc['sym'], sc['now'])
                want = [[t.isoformat(), *[None if v != v else float(v) for v in row]]
                        for t, row in zip(df.index, df[['Open', 'High', 'Low', 'Close', 'Volume']].values.tolist())]
                g = run_cpp([('mtf_feed.today_bars', {'data_dir': str(root), 'symbol': sc['sym'], 'now': sc['now']})])[0]
                if not g['ok'] or canon(want) != canon(g['result']):
                    bad.append((seed, canon(want)[:200], canon(g.get('result'))[:200]))
        self.assertEqual(len(bad), 0, str(bad[:2]))


if __name__ == '__main__':
    unittest.main()
