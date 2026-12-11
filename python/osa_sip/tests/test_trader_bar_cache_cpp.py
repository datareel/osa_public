# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Parity of the 1-minute bar cache in C++ (cpp/osa_trader/bar_cache.h with var_paths and the provider's to_frame /
session_resample; cpp/bin/osa_trader_rules) with the Python one (osa_sip/bar_cache.py, var_paths.py,
get_market_data/alpaca/provider.py), which stay the development versions and the reference:
python3 -m unittest tests.test_trader_bar_cache_cpp (from python/osa_sip).
The same sequences of put / refresh (with a recorded fetch) / read / frame / frame5 / prune on two scratch roots:
the same answers, the same fetch requests and byte-identical cache files.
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
from zoneinfo import ZoneInfo

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE.parent.parent))

from osa_sip import bar_cache as BC  # noqa: E402
from tests.test_trader_plan_rules_cpp import BIN, jsonable, run_cpp  # noqa: E402
from tests.test_trader_risk_cpp import canon  # noqa: E402

ET = ZoneInfo('America/New_York')
UTC = datetime.timezone.utc


SUFFIX = ['Z']


def alpaca_bars(r, day, start_min, n, price):
    out = []
    t = datetime.datetime.combine(day, datetime.time(0), ET) + datetime.timedelta(minutes=start_min)
    for _ in range(n):
        if r.random() > 0.1:
            o = price
            c = max(0.05, price * (1 + r.gauss(0, 0.004)))
            ts = t.astimezone(UTC).strftime('%Y-%m-%dT%H:%M:%S') + SUFFIX[0]
            out.append({'t': ts, 'o': round(o, 4), 'h': round(max(o, c) * 1.002, 4), 'l': round(min(o, c) * 0.998, 4),
                        'c': round(c, 4), 'v': r.choice([r.randint(0, 9000), 0]), 'vw': round(c, 4), 'n': 3})
            price = c
        t += datetime.timedelta(minutes=1)
    return out


def frame_rows(df):
    if df is None:
        return None
    idx = df.index.tz_convert(ET).tz_localize(None) if df.index.tz is not None else df.index
    return [[ts.strftime('%Y-%m-%dT%H:%M:%S'), float(o), float(h), float(lo), float(c), float(v)]
            for ts, o, h, lo, c, v in zip(idx, df['Open'], df['High'], df['Low'], df['Close'], df['Volume'])]


class BarCacheParity(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        if not os.access(BIN, os.X_OK):
            raise AssertionError(f"{BIN} is not built: cmake --build cpp/build --target osa_trader_rules")

    def test_cache(self):
        n = mism = 0
        rep, frames_seen, fb_trials = [], [0], [0]
        with tempfile.TemporaryDirectory() as tmp:
            for trial in range(400):
                r = random.Random(trial)
                SUFFIX[0] = 'Z' if r.random() < 0.85 else '.000000000Z'
                base = Path(tmp) / f't{trial}'
                py_d, cp_d = base / 'py', base / 'cpp'
                legacy = r.random() < 0.2
                for d in (py_d, cp_d):
                    (d / ('proc/osa_sip/cache' if legacy else 'var/osa_sip/cache')).mkdir(parents=True)
                days = [datetime.date(2026, 11, x) for x in (12, 13, 16, 17)]
                os.environ.pop('OSA_BAR_CACHE_FALLBACK', None)
                fb_days = []
                if r.random() < 0.4:            # OSA_BAR_CACHE_FALLBACK (replays): days the cache has no folder for
                    fb = base / 'fallback'
                    fb_days = [datetime.date(2026, 11, x) for x in (10, 11, 12, 17)]   # 12 / 17: the cache's, if it has them
                    for fd in fb_days:
                        (fb / str(fd)).mkdir(parents=True)
                        for sym in ('ABC', 'XYZ'):
                            if r.random() < 0.8:
                                bars = alpaca_bars(r, fd, r.choice([240, 570]), r.randint(1, 60), r.uniform(1, 20))
                                (fb / str(fd) / f"{sym}.json").write_text(json.dumps(bars))
                    os.environ['OSA_BAR_CACHE_FALLBACK'] = str(fb)
                    fb_trials[0] += 1
                ops = []
                for day in days[:r.randint(1, 4)]:
                    for sym in r.sample(['ABC', 'xyz', 'LOW'], r.randint(1, 3)):
                        ops.append({'op': 'put', 'day': str(day), 'symbol': sym,
                                    'bars': alpaca_bars(r, day, r.choice([180, 240, 570, 1190]), r.randint(0, 80), r.uniform(1, 20))})
                day = days[-1]
                for k in range(r.randint(1, 6)):
                    now = datetime.datetime.combine(day, datetime.time(r.randint(4, 19), r.randint(0, 59), r.choice([0, 30])))
                    syms = r.sample(['ABC', 'XYZ', 'LOW', 'NEW', '', None], r.randint(0, 4))
                    answer = r.choice([{s: alpaca_bars(r, day, 240 + k * 30, r.randint(0, 40), 5.0) for s in ['ABC', 'XYZ', 'NEW', 'ZZZ'] if r.random() < 0.7},
                                       {}, None, 'raise'])
                    ops.append({'op': 'refresh', 'symbols': syms, 'now': now.isoformat(), 'answer': answer})
                    for sym in ('ABC', 'XYZ'):
                        ops.append({'op': 'frame', 'symbol': sym, 'now': now.isoformat()})
                        ops.append({'op': 'frame5', 'symbol': sym, 'now': now.isoformat()})
                    ops.append({'op': 'read', 'day': str(day), 'symbol': r.choice(['abc', 'NEW'])})
                    for fd in fb_days[:2]:
                        ops.append({'op': 'read', 'day': str(fd), 'symbol': r.choice(['ABC', 'xyz'])})
                if r.random() < 0.3:
                    ops.append({'op': 'prune', 'keep': r.choice([1, 2, 3])})
                want = []
                for op in ops:
                    k = op['op']
                    if k == 'put':
                        want.append(BC.put(py_d, op['day'], op['symbol'], op['bars']))
                    elif k == 'read':
                        want.append(BC.read(py_d, op['day'], op['symbol']))
                    elif k == 'refresh':
                        seen = []

                        def fetch(due, start, op=op, seen=seen):
                            seen[:] = [list(due), start.astimezone(UTC).strftime('%Y-%m-%dT%H:%M:%SZ')]
                            if op['answer'] == 'raise':
                                raise RuntimeError('fetch failed')
                            return op['answer']
                        res = BC.refresh(py_d, op['symbols'], datetime.datetime.fromisoformat(op['now']), fetch=fetch)
                        res = {**res, 'fetched': seen}
                        want.append(res)
                    elif k == 'frame':
                        want.append(frame_rows(BC.frame(py_d, op['symbol'], datetime.datetime.fromisoformat(op['now']))))
                    elif k == 'frame5':
                        want.append(frame_rows(BC.frame5(py_d, op['symbol'], datetime.datetime.fromisoformat(op['now']))))
                    elif k == 'prune':
                        want.append(BC.prune(py_d, None, op['keep']))
                got = run_cpp([('bar_cache.run', {'data_dir': str(cp_d), 'ops': ops})])[0]
                os.environ.pop('OSA_BAR_CACHE_FALLBACK', None)
                n += len(ops)
                if not got['ok']:
                    mism += 1
                    rep.append(f"trial {trial}: {got}")
                    continue
                for op, w, g in zip(ops, want, got['result']):
                    w = jsonable(w)
                    if op['op'] == 'refresh' and 'error' in w:
                        w['error'] = 'x'
                        g = dict(g, error='x') if isinstance(g, dict) and 'error' in g else g
                    if op['op'] in ('frame', 'frame5') and w:
                        frames_seen[0] += 1
                    if canon(w) != canon(g):
                        mism += 1
                        if len(rep) < 6:
                            rep.append(f"trial {trial} {op['op']} {op.get('now')}: py={json.dumps(w)[:600]}\n  cpp={json.dumps(g)[:600]}")
                pf = {str(p.relative_to(py_d)): p.read_bytes() for p in sorted(py_d.rglob('*.json'))}
                cf = {str(p.relative_to(cp_d)): p.read_bytes() for p in sorted(cp_d.rglob('*.json'))}
                n += 1
                if pf != cf:
                    mism += 1
                    rep.append(f"trial {trial}: files differ {sorted(set(pf) ^ set(cf))[:5]} "
                               f"{[k for k in pf if k in cf and pf[k] != cf[k]][:3]}")
        print(f"\nbar cache parity: {n} checks ({frames_seen[0]} frames, {fb_trials[0]} trials with a fallback), {mism} differences",
              file=sys.stderr)
        self.assertEqual(mism, 0, '\n'.join(rep))


if __name__ == '__main__':
    unittest.main()
