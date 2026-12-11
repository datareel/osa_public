# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Parity of the low bounce, the candle core and the overrides in C++ (cpp/osa_trader/setups.h;
cpp/bin/osa_trader_rules) with the Python ones (osa_sip/broker/low_bounce.py, candles.py, overrides.py), which stay
the development versions and the reference: python3 -m unittest tests.test_trader_setups_cpp (from python/osa_sip).
The overrides files written by each language are compared byte for byte (the learning case's clear time masked).
"""

from __future__ import annotations

import dataclasses
import datetime
import json
import os
import random
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE.parent.parent))

from osa_sip.broker import candles, low_bounce, overrides  # noqa: E402
from osa_sip.broker.settings import TradeSettings  # noqa: E402
from tests.test_trader_plan_rules_cpp import BIN, frame, jsonable, make_bars, run_cpp  # noqa: E402
from tests.test_trader_risk_cpp import canon  # noqa: E402

SERIES = int(os.environ.get('OSA_SETUPS_SERIES', '600'))


def settings_for(r: random.Random) -> TradeSettings:
    s = TradeSettings()
    for k, v in (('low_bounce_entry_pad_pct', r.choice([0.0, 0.2, 1.0])), ('low_bounce_stop_usd', r.choice([0.0, 3.0, 0.5])),
                 ('low_bounce_target_usd', r.choice([5.0, 1.0])), ('low_bounce_target', r.choice(['usd', 'vwap'])),
                 ('low_bounce_vwap_offset_cents', r.choice([0, 3])), ('candle_rule_source', r.choice(['book_or_general', 'book_only', 'book_entry', ''])),
                 ('candle_min_reward_risk', r.choice([0, 1.5])), ('candle_entry_pad_pct', r.choice([0, 0.5, None])),
                 ('candle_min_stop_pct', r.choice([0, 2.0])), ('candle_fallback_stop_pct', r.choice([0, 20, 5])),
                 ('candle_min_price', r.choice([1.0, 0.5])), ('candle_max_price', r.choice([20.0, 200.0])),
                 ('candle_shares', r.choice([0, 1000, 250])), ('max_risk_per_trade', r.choice([0, 200.0, 1e12, 75.5]))):
        setattr(s, k, v)
    return s


def item(r: random.Random) -> dict:
    i = {'name': r.choice(['hammer', 'bull_flag', 'mystery', 'hod_break', None]), 'tf': r.choice(['1m', '5m']),
         'direction': r.choice(['long', 'long', 'short']), 'use': r.choice(['entry', 'entry', 'exit']),
         'score': r.choice([None, 0, 0.4, 0.9, '0.7']), 'rule_source': r.choice([None, 'book', 'entry book, x', 'general']),
         'reward_risk': r.choice([None, 0.5, 2.0]), 'entry_rule': r.choice([None, 'close', 'break']),
         'stop': r.choice([None, 0, 1.0, 2.9, 9.0]), 'pattern_stop': r.choice([None, 1.5]), 'target': r.choice([None, 0, 2.0, 4.5])}
    k = r.random()
    if k < 0.5:
        i['entry'] = r.choice([None, 2.5, 3.3, 'x'])
    elif k < 0.75:
        i['level'] = r.choice([0, 2.0, 4.0])
    else:
        i['price'] = r.choice([None, 3.0])
    if r.random() < 0.3:
        i['book_ref'] = r.choice(['', 'Own ref 1.1'])
    return i


def calls(seed: int) -> list:
    r = random.Random(seed)
    s = settings_for(r)
    sd = jsonable(dataclasses.asdict(s))
    rows = make_bars(seed)
    rows = [[x[0].replace('2026-11-16', '2026-11-17') if r.random() < 0.02 else x[0], *x[1:]] for x in rows]   # a duplicate stamp
    df = frame(rows)
    df = df.sort_index(kind='stable')
    rows_sorted = [[t.isoformat(), *v] for t, v in zip(df.index, df.values.tolist())]
    now = r.choice(['2026-11-17T09:31:00', '2026-11-17T11:00:00', '2026-11-17T15:59:00', '2026-11-17T17:00:00'])
    nowdt = datetime.datetime.fromisoformat(now)
    out = []
    day = low_bounce.session5(df, nowdt)
    out.append(('low_bounce.session5', lambda: [t.isoformat() for t in day.index], {'bars': rows_sorted, 'now': now}))
    out.append(('low_bounce.trigger', lambda: low_bounce.trigger(day), {'bars': rows_sorted, 'now': now}))
    out.append(('low_bounce.rth_vwap', lambda: low_bounce.rth_vwap(day), {'bars': rows_sorted, 'now': now}))
    last = r.choice([0.5, 3.0, 45.0])
    vw = r.choice([None, 0.0, last * 1.05, last * 0.9])
    out.append(('low_bounce.levels', lambda: low_bounce.levels(last, s, vw), {'last': last, 'vwap': vw, 'settings': sd}))
    items = [item(r) for _ in range(r.randint(0, 6))]
    lastc = r.choice([None, 2.0, 3.0, 4.0])
    out.append(('candles.pick', lambda: candles.pick(items, lastc, s, lambda i: i.get('use')),
                {'items': items, 'last': lastc, 'settings': sd}))
    for it in items[:3]:
        out.append(('candles.book_ref', lambda it=it: candles.book_ref(it), {'item': it}))
        out.append(('candles.trigger', lambda it=it: candles.trigger(it), {'item': it}))
        out.append(('candles.levels', lambda it=it: candles.levels(it, 3.0, s), {'item': it, 'last': 3.0, 'settings': sd}))
        base = r.choice([{}, {'Reference_Price': 2.9, 'Close': 0, 'Other': 1}])
        out.append(('candles.row', lambda it=it, base=base: candles.row(base, 'ABC', it, 3.0, s, '2026-11-17', 'regular'),
                    {'base': base, 'ticker': 'ABC', 'item': it, 'last': 3.0, 'settings': sd, 'day': '2026-11-17', 'phase': 'regular'}))
    rw = r.choice([{}, {'Intraday_Last': 0, 'Price': 5.0}, {'Close': 250.0}, {'Reference_Price': 0.3}, {'Buy_Start': 3.0, 'Stop_Exit': 2.7},
                   {'Buy_Start': 3.0, 'Stop_Exit': 3.0}, {'Buy_Start': 3.0, 'Stop_Exit': None}])
    out.append(('candles.in_range', lambda: candles.in_range(rw, s), {'row': rw, 'settings': sd}))
    out.append(('candles.shares', lambda: candles.shares(rw, s), {'row': rw, 'settings': sd}))
    return out


class SetupsParity(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        if not os.access(BIN, os.X_OK):
            raise AssertionError(f"{BIN} is not built: cmake --build cpp/build --target osa_trader_rules")

    def test_setups(self):
        cs = []
        for seed in range(SERIES):
            cs.extend(calls(seed))
        got = run_cpp([(fn, args) for fn, _, args in cs])
        n = mism = 0
        report, by_fn = [], {}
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
                if len(report) < 10:
                    report.append(f"{fn}: py={'raise ' + repr(err) if err else canon(w)[:500]}\n  cpp={json.dumps(g)[:500]}\n"
                                  f"  args={json.dumps(jsonable({k: v for k, v in args.items() if k not in ('settings', 'bars')}))[:400]}")
        print(f"\nsetups parity: {n} calls, {mism} differences {by_fn}", file=sys.stderr)
        self.assertEqual(mism, 0, '\n'.join(report))

    def test_override_files(self):
        r = random.Random(5)
        with tempfile.TemporaryDirectory() as tmp:
            mism = 0
            for trial in range(40):
                pyd, cd = Path(tmp) / f'py{trial}', Path(tmp) / f'cpp{trial}'
                for d in (pyd, cd):
                    (d / 'mode').mkdir(parents=True)
                if r.random() < 0.3:
                    junk = r.choice(['junk', '[]', json.dumps({'abc': {'action': 'block', 'until': '2026-11-17T12:00:00'},
                                                               'X': 'str', 'Y': {'action': 'allow', 'until': 'bad'}})])
                    for d in (pyd, cd):
                        (d / 'mode' / 'human').mkdir(parents=True)
                        (d / 'mode' / 'human' / 'overrides.json').write_text(junk)
                now = datetime.datetime(2026, 11, 17, 10, r.randint(0, 59), r.randint(0, 59))
                ops = []
                for _ in range(r.randint(1, 6)):
                    if r.random() < 0.75:
                        ops.append(('set', r.choice(['abc', 'XYZ ', 'q']), r.choice(['allow', 'block', 'hold', 'bad']),
                                    r.choice([30, 0.5, 390, 0, 20000, 1.2345]), r.choice(['', 'no news'])))
                    else:
                        ops.append(('clear', r.choice(['ABC', 'XYZ', 'none'])))
                cpp_reqs = []
                for op in ops:
                    if op[0] == 'set':
                        try:
                            overrides.set_override(pyd, pyd / 'mode', op[1], op[2], op[3], op[4], 'personal', now)
                        except ValueError:
                            pass
                        cpp_reqs.append(('overrides.set', {'data_dir': str(cd), 'mode_dir': str(cd / 'mode'), 'ticker': op[1],
                                                           'action': op[2], 'minutes': op[3], 'reason': op[4], 'actor': 'personal',
                                                           'now': now.isoformat()}))
                    else:
                        overrides.clear(pyd, pyd / 'mode', op[1])
                        cpp_reqs.append(('overrides.clear', {'data_dir': str(cd), 'mode_dir': str(cd / 'mode'), 'ticker': op[1],
                                                             'now': now.isoformat()}))
                for later in (now, now + datetime.timedelta(minutes=45), now + datetime.timedelta(days=2)):
                    cpp_reqs.append(('overrides.load', {'mode_dir': str(cd / 'mode'), 'now': later.isoformat()}))
                got = run_cpp(cpp_reqs)
                loads = got[-3:]
                for g, later in zip(loads, (now, now + datetime.timedelta(minutes=45), now + datetime.timedelta(days=2))):
                    want = overrides.load(pyd / 'mode', later)
                    if not g['ok'] or canon(want) != canon(g['result']):
                        mism += 1
                        print('load differs', want, g)
                fa, fb = overrides.path(pyd / 'mode'), overrides.path(cd / 'mode')
                if fa.exists() != fb.exists() or (fa.exists() and fa.read_bytes() != fb.read_bytes()):
                    mism += 1
                    print('overrides.json differs:\n', fa.read_text() if fa.exists() else None, '\n', fb.read_text() if fb.exists() else None)
                la, lb = (d / 'news' / 'learn_cases' / 'overrides.jsonl' for d in (pyd, cd))

                def norm(p, root):
                    if not p.exists():
                        return None
                    out = []
                    for line in p.read_text().splitlines():
                        c = json.loads(line)
                        if c.get('label') == 'clear':
                            c['set'] = '<now>'
                        c['mode_dir'] = c['mode_dir'].replace(str(root), '<root>')
                        out.append(c)
                    return out
                if norm(la, pyd) != norm(lb, cd):
                    mism += 1
                    print('learn cases differ:\n', la.read_text() if la.exists() else None, '\n', lb.read_text() if lb.exists() else None)
            print(f"\noverride files: 40 trials, {mism} differences", file=sys.stderr)
            self.assertEqual(mism, 0)


if __name__ == '__main__':
    unittest.main()
