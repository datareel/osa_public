# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Parity of the entry discipline in C++ (cpp/osa_trader/entry_discipline.h; cpp/bin/osa_trader_rules) with the Python
rules (osa_sip/broker/entry_discipline.py), which stay the development version and the reference:
python3 -m unittest tests.test_trader_entry_discipline_cpp (from python/osa_sip).

Synthetic 1 minute sessions (pre, regular, post) shaped to hit every pattern: hold-and-break at the VWAP, flush and
reclaim, ABCD C, first touches, chases, volume spikes with and without a news time (UTC 'Z', offsets, naive, bad
text). Verdicts must be equal (floats bit for bit); an 'error' text inside numbers is compared as present / absent
only (the exception wording is each language's own).
"""

from __future__ import annotations

import dataclasses
import datetime
import json
import os
import random
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE.parent.parent))

from osa_sip.broker import entry_discipline as ed  # noqa: E402
from osa_sip.broker.settings import TradeSettings  # noqa: E402
from tests.test_trader_plan_rules_cpp import BIN, _nan_none, frame, jsonable, run_cpp  # noqa: E402

SERIES = int(os.environ.get('OSA_DISCIPLINE_SERIES', '800'))


def mask_errors(v):
    if isinstance(v, dict):
        return {k: ('<error>' if k == 'error' else mask_errors(x)) for k, x in v.items()}
    if isinstance(v, list):
        return [mask_errors(x) for x in v]
    return v


def canon(v) -> str:
    return json.dumps(mask_errors(_nan_none(jsonable(v))), sort_keys=True, allow_nan=True)


def session(seed: int) -> tuple[list, str]:
    r = random.Random(seed)
    phase = r.choice(['pre', 'regular', 'post'])
    start = {'pre': '04:00', 'regular': '09:30', 'post': '16:00'}[phase]
    t = datetime.datetime.fromisoformat(f'2026-11-17T{start}:00') - datetime.timedelta(minutes=r.choice([0, 3]))
    price = r.choice([0.45, 0.95, 2.2, 7.5, 33.0])
    shape = r.choice(['hold_break', 'flush_reclaim', 'abcd', 'chase', 'flat', 'fall'])
    n = r.randint(2, 120)
    rows = []
    for i in range(n):
        o = price
        f = i / max(n - 1, 1)
        if shape == 'hold_break':
            drift = 0.0005 if f < 0.7 else 0.01
        elif shape == 'flush_reclaim':
            drift = -0.01 if 0.3 < f < 0.5 else (0.012 if f >= 0.5 else 0.0)
        elif shape == 'abcd':
            drift = 0.02 if f < 0.3 else (-0.01 if f < 0.55 else 0.006)
        elif shape == 'chase':
            drift = 0.015
        elif shape == 'fall':
            drift = -0.008
        else:
            drift = 0.0
        c = max(0.01, o * (1 + drift + r.gauss(0, 0.004)))
        h = max(o, c) * (1 + abs(r.gauss(0, 0.002)))
        lo = min(o, c) * (1 - abs(r.gauss(0, 0.002)))
        v = r.choice([0.0, r.uniform(1e3, 5e4), r.uniform(5e4, 3e5)])
        if r.random() < 0.05:
            v = r.uniform(1e6, 5e6)                 # a spike
        if r.random() < 0.01:
            v = float('nan')
        rows.append([t.isoformat(), o, h, lo, c, v])
        price = c
        t += datetime.timedelta(minutes=1)
    if r.random() < 0.1:
        rows.append(['2026-11-16T10:00:00', 1, 1, 1, 1, 100])   # yesterday: dropped
    return rows, phase


def settings_variants() -> list:
    a = TradeSettings()
    b = TradeSettings()
    for k, v in (('entry_discipline', 'on'), ('entry_vwap_chase', 'on'), ('entry_vwap_no_reclaim', 'off'),
                 ('entry_vwap_max_ext_pct', 0.0), ('entry_vwap_pattern_bars', 0), ('entry_ext_prenews_dollars', 0)):
        setattr(b, k, v)
    c = TradeSettings()
    for k, v in (('entry_discipline', ' Shadow '), ('entry_vwap_chase', 'bogus'), ('entry_vwap_band_pct', 2.0),
                 ('entry_vwap_hold_bars', 1), ('entry_vwap_min_bars', 1), ('entry_ext_max_price', 3),
                 ('entry_vwap_pattern_bars', 0.5)):
        setattr(c, k, v)
    return [a, b, c]


def calls(seed: int, s, sd: dict) -> list:
    r = random.Random(seed * 13 + 5)
    rows, phase = session(seed)
    df = frame(rows)
    out = []
    end = datetime.datetime.fromisoformat(rows[-1][0]) if rows else datetime.datetime(2026, 11, 17, 10)
    news = r.choice([None, '', 'nan', 'None', '2026-11-17T21:05:00Z', '2026-11-17T09:12:00Z', '2026-11-17 16:20:00',
                     '2026-11-17T11:40:00-05:00', 'garbage', float('nan'), '2026-11-14T16:06:08Z'])
    row = {'Market_Cap': r.choice([None, 12.5, 40.0, 3e8, -1, 'x', float('nan')]),
           'Toxicity': r.choice([None, 10, 55, 'x', float('nan')]), 'News_Hot_Time': news}
    for now in (end + datetime.timedelta(minutes=1), end, end - datetime.timedelta(minutes=r.randint(1, 30)),
                end + datetime.timedelta(seconds=30)):
        nows = now.isoformat()
        for price in (None, rows[-1][4] if rows else 1.0, (rows[-1][4] if rows else 1.0) * 1.05, 0.0, 'x'):
            out.append(('entry_discipline.evaluate',
                        lambda now=now, price=price, phase=phase: ed.evaluate(row, phase, price, df if len(df) else None, now, s),
                        {'row': row, 'phase': phase, 'price': price, 'bars': rows, 'now': nows, 'settings': sd}))
    out.append(('entry_discipline.mode', lambda: ed.mode(s), {'settings': sd}))
    vs = ed.evaluate(row, phase, None, df if len(df) else None, end + datetime.timedelta(minutes=1), s)
    out.append(('entry_discipline.refusal', lambda: ed.refusal(vs), {'verdicts': vs}))
    for v in vs:
        out.append(('entry_discipline.tags', lambda v=v: ed.tags(v), {'verdict': v}))
    return out


class EntryDisciplineParity(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        if not os.access(BIN, os.X_OK):
            raise AssertionError(f"{BIN} is not built: cmake --build cpp/build --target osa_trader_rules")

    def test_entry_discipline(self):
        n = mism = 0
        report, by_fn = [], {}
        for s in settings_variants():
            sd = jsonable(dataclasses.asdict(s))
            cs = []
            for seed in range(SERIES):
                cs.extend(calls(seed, s, sd))
            got = run_cpp([(fn, args) for fn, _, args in cs])
            self.assertEqual(len(got), len(cs))
            for (fn, py, args), g in zip(cs, got):
                n += 1
                try:
                    w, err = py(), None
                except Exception as e:
                    w, err = None, e
                bad = (g['ok'] if err is not None else (not g['ok'] or canon(w) != canon(g['result'])))
                if bad:
                    mism += 1
                    by_fn[fn] = by_fn.get(fn, 0) + 1
                    if len(report) < 15:
                        report.append(f"{fn}: py={'raise ' + repr(err) if err else canon(w)[:600]}\n   cpp={canon(g.get('result'))[:600] if g['ok'] else g}"
                                      f"\n   args={json.dumps(jsonable({k: v for k, v in args.items() if k not in ('bars', 'settings')}), allow_nan=True)[:200]}")
        print(f"\nentry discipline parity: {n} calls, {mism} differences {by_fn}", file=sys.stderr)
        self.assertEqual(mism, 0, '\n'.join(report))


if __name__ == '__main__':
    unittest.main()
