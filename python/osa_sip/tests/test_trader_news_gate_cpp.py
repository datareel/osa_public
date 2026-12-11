# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Parity of the news gate in C++ (cpp/osa_trader/news_gate.h; cpp/bin/osa_trader_rules) with the Python one
(osa_sip/broker/news_gate.py), which stays the development version and the reference:
python3 -m unittest tests.test_trader_news_gate_cpp (from python/osa_sip).

Each trial builds a scratch news folder (by_symbol files in the old or the db layout, a hot list with checked
ratings and requeued items, and some broken files), and in some trials a news gate table (news_gate.bin, fresh,
stale, busy or bad) on the wall clock. One Python gate and one C++ gate answer the same calls (fresh, qualifying,
reason): the same answers and the same source (table | json) after every call. Nothing touches $OSA_DATA.
"""

from __future__ import annotations

import dataclasses
import datetime
import json
import os
import random
import struct
import sys
import tempfile
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE.parent.parent))

from osa_sip.broker import news_gate as G  # noqa: E402
from osa_sip.broker.settings import TradeSettings  # noqa: E402
from tests.test_trader_plan_rules_cpp import BIN, jsonable, run_cpp  # noqa: E402
from tests.test_trader_risk_cpp import canon  # noqa: E402

UTC = datetime.timezone.utc
TICKERS = ['ABC', 'XYZ', 'LOW', 'MIX', 'REQ', 'BAD', 'NUM']
RATINGS = ['explode', 'up_lot', 'up_little', 'down_little', 'down_lot', 'dumped', 'flat', None, '']
CODES = {'explode': 3, 'up_lot': 2, 'up_little': 1, 'down_little': -1, 'down_lot': -2, 'dumped': -3, 'other': 7}
TITLES = ['ABC gets FDA approval', 'XYZ cuts guidance é', 'Ünïcødé ' * 20, None, 7, '']


def iso(dt, r=None):
    if r is not None and r.random() < 0.2:
        return dt.astimezone(UTC).isoformat()
    return dt.astimezone(UTC).strftime('%Y-%m-%dT%H:%M:%SZ')


def an_id(r, k):
    x = r.random()
    if x < 0.7:
        return f"{0xA000 + k:016x}"
    if x < 0.85:
        return k
    if x < 0.95:
        return None
    return [k]


def subjects(r, t):
    x = r.random()
    if x < 0.4:
        return 'missing'
    return r.choice([[t], ['OTHER'], [t, 'OTHER'], None, t + 'D', {t: 1}, 'Q', 5 if r.random() < 0.1 else [t]])


def by_symbol_doc(r, t, now, items_out):
    x = r.random()
    if x < 0.04:
        return '{not json'
    if x < 0.06:
        return json.dumps([1, 2])
    if x < 0.08:
        return json.dumps({'items': 'abc'})
    if x < 0.09:
        return json.dumps({'items': 3})
    items = []
    for _ in range(r.randint(0, 8)):
        k = r.randint(1, 40)
        when = now - datetime.timedelta(minutes=r.randint(-90, 900))
        it = {'id': an_id(r, k), 'time': r.choice([iso(when, r)] * 8 + ['bad', None, '2026-11-17']),
              'title': r.choice(TITLES), 'rating': r.choice(RATINGS), 'kind': 'news'}
        sub = subjects(r, t)
        if sub != 'missing':
            it['subjects'] = sub
        if r.random() < 0.2:
            it['symbol_ratings'] = {t: r.choice(RATINGS), 'OTHER': 'explode'}
        if r.random() < 0.03:
            it = 'not an item'
        items.append(it)
        items_out.append(it)
    return json.dumps({'items': items})


def hot_doc(r, now, items):
    if r.random() < 0.05:
        return r.choice(['{bad', json.dumps({'items': 'x'}), json.dumps([1])])
    entries = []
    for it in items:
        if isinstance(it, dict) and r.random() < 0.3 and not isinstance(it.get('id'), list):
            sym = r.choice(TICKERS + [''])
            e = {'id': it['id'], 'rating_after': r.choice(RATINGS[:6] + [None])}
            if r.random() < 0.6:
                e['symbol'] = sym
            else:
                e['key'] = f"{it['id']}:{sym}"
            entries.append(e)
    for k in range(r.randint(0, 4)):
        fresh = now - datetime.timedelta(minutes=r.randint(-60, 500))
        e = {'id': r.choice([f"{0xB000 + k:016x}", k]), 'symbol': r.choice(TICKERS + ['req', None]),
             'rating': r.choice(RATINGS), 'rating_after': r.choice(RATINGS[:6] + [None]),
             'fresh_at': r.choice([iso(fresh)] * 4 + ['', 'bad']), 'title': r.choice(TITLES), 'kind': 'filing'}
        if r.random() < 0.2:
            del e['title']
        if r.random() < 0.05:
            e['id'] = [1]
        entries.append(e)
    if r.random() < 0.03:
        entries.append('broken')
    return json.dumps({'items': entries})


def table_bytes(r, wall, now):
    slots, size = 64, 256
    beat = wall if r.random() < 0.8 else wall - 30
    gen = 4 if r.random() < 0.9 else 5
    magic = G.GateTable.MAGIC if r.random() < 0.95 else 1
    body = bytearray(slots * size)
    for t in r.sample(TICKERS, r.randint(0, len(TICKERS))):
        i = G.GateTable.slot_of(t, slots)
        while body[i * size]:
            i = (i + 1) % slots
        off = i * size
        body[off:off + 16] = t.encode().ljust(16, b'\0')
        for half in range(2):
            if r.random() < 0.25:
                continue                        # id 0: no item
            when = now - datetime.timedelta(minutes=r.randint(-30, 500))
            ev = int(when.timestamp() * 1e6) + r.randint(0, 999999)
            title = r.choice(['Plain title', 'é' * 60, 'x' * 95 + 'é', 'A' * 120]).encode()
            rating = CODES[r.choice(list(CODES))] * (1 if half == 0 else -1)
            item = G.GateTable.ITEM.pack(ev, r.randint(1, 2 ** 63), rating, title)
            body[off + 16 + half * 120:off + 16 + (half + 1) * 120] = item
    head = G.GateTable.HEADER.pack(magic, G.GateTable.VERSION, gen, int(beat * 1e6), slots, size, 1, 0)
    return head + bytes(body)


def calls_for(r):
    out = []
    for _ in range(r.randint(5, 20)):
        t = r.choice(TICKERS + ['abc', None, '', 'A B', 'NONE'])
        f = r.choice(['fresh', 'qualifying', 'reason', 'reason'])
        out.append({'fn': f, 'ticker': t, 'side': r.choice(['long', 'short']),
                    'phase': r.choice([None, 'pre', 'regular', 'post', '']), 'news_only': r.choice([True, False])})
    return out


def run_python(gate, calls):
    out = []
    for c in calls:
        try:
            if c['fn'] == 'fresh':
                res = gate.fresh(c['ticker'])
            elif c['fn'] == 'qualifying':
                res = gate.qualifying(c['ticker'], c['side'])
            else:
                res = gate.reason(c['ticker'], c['side'], c['phase'], c['news_only'])
            out.append({'ok': True, 'result': jsonable(res), 'source': gate.source})
        except Exception:                     # noqa: BLE001
            out.append({'ok': False, 'source': gate.source})
    return out


class NewsGateParity(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        if not os.access(BIN, os.X_OK):
            raise AssertionError(f"{BIN} is not built: cmake --build cpp/build --target osa_trader_rules")

    def test_news_gate(self):
        saved = {k: os.environ.get(k) for k in ('OSA_CORE_MAIN_DATA', 'OSA_NEWS_GATE_TABLE')}
        n = mism = 0
        report, sources = [], {}
        try:
            with tempfile.TemporaryDirectory() as tmp:
                for trial in range(400):
                    r = random.Random(trial)
                    data = Path(tmp) / f'd{trial}'
                    main = Path(tmp) / f'm{trial}'
                    use_main = r.random() < 0.15
                    root = main if use_main else data
                    with_table = r.random() < 0.45
                    wall = time.time()
                    now = (datetime.datetime.fromtimestamp(wall, UTC) - datetime.timedelta(seconds=r.randint(0, 300))
                           if with_table else datetime.datetime(2026, 11, 17, 15, r.randint(0, 59), r.randint(0, 59), tzinfo=UTC))
                    layout = r.choice(['old', 'db'])
                    bs = (root / 'news' / 'by_symbol') if layout == 'old' else (root / 'db' / 'news' / 'by_symbol')
                    bs.mkdir(parents=True)
                    (data / 'news').mkdir(parents=True, exist_ok=True)
                    items = []
                    for t in TICKERS:
                        if r.random() < 0.85:
                            (bs / f'{t}.json').write_text(by_symbol_doc(r, t, now, items), encoding='utf-8')
                    (bs / 'A_B.json').write_text(by_symbol_doc(r, 'A B', now, items), encoding='utf-8')
                    if r.random() < 0.9:
                        (root / 'news' / 'hot').mkdir(parents=True, exist_ok=True)
                        (root / 'news' / 'hot' / 'hot_list.json').write_text(hot_doc(r, now, items), encoding='utf-8')
                    if with_table or r.random() < 0.2:
                        p = root / 'var' / 'osa_monitor' / 'realtime'
                        p.mkdir(parents=True)
                        (p / 'news_gate.bin').write_bytes(table_bytes(r, wall, now) if r.random() < 0.95 else b'')
                    env = {'OSA_CORE_MAIN_DATA': str(main) if use_main else None,
                           'OSA_NEWS_GATE_TABLE': r.choice([None, None, None, 'off', 'OFF', 'on'])}
                    for k, v in env.items():
                        if v is None:
                            os.environ.pop(k, None)
                        else:
                            os.environ[k] = v
                    s = TradeSettings()
                    s.news_gate = r.random() < 0.8
                    s.news_gate_hours = r.choice([6.0, 0.5, 2.25, 1 / 3, 12.0, 6])
                    s.news_only_sessions = r.sample(['pre', 'regular', 'post'], r.randint(0, 2))
                    calls = calls_for(r)
                    want = run_python(G.NewsGate(data, s, now=now), calls)
                    args = {'data_dir': str(data), 'settings': jsonable(dataclasses.asdict(s)), 'now': now.isoformat(),
                            'env': env, 'calls': calls}
                    got = run_cpp([('news_gate.run', args)])[0]
                    n += len(calls)
                    if not got['ok']:
                        mism += 1
                        report.append(f"trial {trial}: runner failed {got}")
                        continue
                    for c, w, g in zip(calls, want, got['result']):
                        sources[g['source']] = sources.get(g['source'], 0) + 1
                        kind = c['fn'] + (':refuse' if c['fn'] == 'reason' and w.get('result') else
                                          ':item' if c['fn'] == 'qualifying' and w.get('result') else
                                          ':items' if c['fn'] == 'fresh' and w.get('result') else
                                          ':error' if not w['ok'] else '')
                        sources[kind] = sources.get(kind, 0) + 1
                        same = w['ok'] == g['ok'] and w['source'] == g['source'] and \
                            (not w['ok'] or canon(w['result']) == canon(g['result']))
                        if not same:
                            mism += 1
                            if len(report) < 10:
                                report.append(f"trial {trial} {c}:\n  py={json.dumps(w)[:500]}\n  cpp={json.dumps(g)[:500]}")
        finally:
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
        print(f"\nnews gate parity: {n} calls, {mism} differences, sources {sources}", file=sys.stderr)
        self.assertEqual(mism, 0, '\n'.join(report))


if __name__ == '__main__':
    unittest.main()
