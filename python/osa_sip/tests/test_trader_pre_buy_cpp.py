# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Parity of the pre-buy checks in C++ (cpp/osa_trader/pre_buy.h; cpp/bin/osa_trader_rules) with the Python checks
(osa_sip/broker/pre_buy.py), which stay the development version and the reference:
python3 -m unittest tests.test_trader_pre_buy_cpp (from python/osa_sip).

Synthetic bars (5 minute, and 1 minute for the fuel shadow, with volume bursts), synthetic 4-chart grids, toxicity
info, rows and profiles (the defaults and random weights / vetoes / switches). Results must be equal (floats bit for
bit), and a call that raises in Python must fail in C++.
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

from osa_sip.broker import pre_buy  # noqa: E402
from osa_sip.broker.settings import TradeSettings  # noqa: E402
from tests.test_trader_plan_rules_cpp import BIN, canon, frame, jsonable, make_bars, run_cpp  # noqa: E402

SERIES = int(os.environ.get('OSA_PRE_BUY_SERIES', '600'))


def spiky(rows: list, rnd: random.Random) -> list:
    """Add a distribution spike (huge volume, long upper wick) somewhere today."""
    out = [list(r) for r in rows]
    today = [i for i, r in enumerate(out) if r[0][:10] == out[-1][0][:10]]
    if len(today) > 3:
        i = rnd.choice(today[:-1])
        o, c = out[i][1], out[i][4]
        if c == c:
            hi = max(o, c) * rnd.uniform(1.05, 1.3)
            out[i][2] = hi
            out[i][5] = rnd.uniform(5e6, 5e7)
    return out


def minute_bars(seed: int) -> list:
    r = random.Random(seed + 99)
    t = datetime.datetime.fromisoformat('2026-11-17T03:50:00')
    price = r.choice([0.6, 2.4, 11.0])
    rows = []
    burst_at = r.randint(40, 200)
    for i in range(r.randint(3, 260)):
        o = price
        jump = 0.04 if burst_at <= i < burst_at + 3 else 0.0
        c = max(0.01, o * (1 + jump + r.gauss(0, 0.004)))
        h = max(o, c) * (1 + abs(r.gauss(0, 0.003)))
        lo = min(o, c) * (1 - abs(r.gauss(0, 0.003)))
        v = r.uniform(2e5, 2e6) if burst_at <= i < burst_at + 3 else r.choice([0.0, r.uniform(500, 3e4)])
        if r.random() < 0.01:
            v = float('nan')
        rows.append([t.isoformat(), o, h, lo, c, v])
        price = c
        t += datetime.timedelta(minutes=1)
    if r.random() < 0.2:
        r.shuffle(rows)                 # out of order: fuel_shadow sorts
    return rows


def grid(r: random.Random) -> dict:
    m = {}
    for tf in ('1m', '5m', '15m', '4h', 'D'):
        if r.random() < 0.15:
            continue
        n = r.choice([0, 3, 7, 9, 10])
        m[tf] = {'l': r.choice(['bull', 'bear', 'na', None, 'neutral']), 'n': n, 's': r.randint(0, max(n, 1)),
                 'c': r.choice(['', 'x', 'x101', 'x1-0', 'x111', 'x000', 'x-1-']),
                 'val': {'ema20': r.choice([None, 0, 1.5, 9.0]), 'sma50': r.choice([None, 1.2, 8.5, 50.0])}}
    m['align'] = r.choice([None, 0, 1, 2, 3, 4])
    m['na'] = r.choice([False, True, None, 0])
    m['bear'] = r.choice([None, 0, 1, 2, 3, 0.0, 2.0])
    return m


def info(r: random.Random):
    return r.choice([None, {}, {'fresh_headline_24h': True}, {'fresh_headline_24h': False, 'flags': ['atm', 'shelf']},
                     {'flags': ['late_filing']}, {'flags': ['share_capital'], 'toxicity': 72},
                     {'toxicity': None}, {'toxicity': 'abc'}, {'toxicity': '35.5'}, {'toxicity': -4}])


def profile(r: random.Random) -> dict:
    if r.random() < 0.3:
        return pre_buy.profiles(None)[r.choice(pre_buy.PROFILE_TYPES)]
    comps = list(pre_buy.COMPONENTS)
    p = {'enabled': r.sample(comps, r.randint(0, 8)),
         'weights': {c: r.choice([0, 10, -15, 30, 2.5]) for c in r.sample(comps, r.randint(0, 8))},
         'threshold': r.choice([40, 50, 55.5, 70]), 'vetoes': r.sample(comps, r.randint(0, 3)),
         'switches': {s: {'off': r.sample(comps, 2), 'on': r.sample(comps, 2)} for s in r.sample(pre_buy.SWITCHES, r.randint(0, 2))}}
    if r.random() < 0.2:
        del p['threshold']
    return p


def settings_variants() -> list:
    a = TradeSettings()
    b = TradeSettings()
    for k, v in (('prebuy_spike_ratio', 4.0), ('prebuy_spike_lookback', 10), ('prebuy_fade_pct', 2.0),
                 ('prebuy_wick_frac', 0.3), ('prebuy_turnover_x', 2.0)):
        if hasattr(b, k):
            setattr(b, k, v)
    return [a, b]


def calls(seed: int, s, sd: dict) -> list:
    r = random.Random(seed * 17 + 3)
    rows = spiky(make_bars(seed), r) if r.random() < 0.7 else make_bars(seed)
    n = r.randint(1, len(rows))
    sub = rows[:n]
    df = frame(sub)
    out = []
    last_close = sub[-1][4] if sub[-1][4] == sub[-1][4] else sub[-1][1]
    for last in (last_close, last_close * 0.9, None, 0.0):
        out.append(('pre_buy.spike_fade', lambda last=last: pre_buy.spike_fade(df if len(df) else None, last),
                    {'bars': sub, 'last': last, 'settings': sd}))
    m, inf = grid(r), info(r)
    price = r.choice([None, 0.0, 0.5, last_close, 3.0])
    turnover = r.choice([None, 0.0, 120.0, 600.0, -5.0, 2500.0])
    row = r.choice([{}, {'Pattern_Bearish': True}, {'Pattern_Bearish': float('nan')}, {'Pattern_Signal': 0.4},
                    {'Pattern_Signal': '2'}, {'Pattern_Signal': ''}, {'Pattern_Signal': 'x'},
                    {'Pattern_Signal': float('nan')}, {'Toxicity': 80}, {'Toxicity': ''}])
    for gr in (m, None, {'bear': 2}, {'bear': 0.0}):
        out.append(('pre_buy.no_catalyst_reason',
                    lambda gr=gr: pre_buy.no_catalyst_reason(inf, price, df if len(df) else None, turnover, gr),
                    {'info': inf, 'price': price, 'bars': sub, 'turnover_pct': turnover, 'grid': gr, 'settings': sd}))
    for hb in (None, True, False):
        for with_bars in (True, False):
            def py(hb=hb, wb=with_bars):
                orig = None
                if hb is not None:
                    from osa_sip import htf_context
                    orig = htf_context.htf_blocks
                    htf_context.htf_blocks = lambda *a, **k: hb
                try:
                    return pre_buy.components(m, row, inf, price, df if (wb and len(df)) else None, turnover,
                                              {'x': 1} if hb is not None else None)
                finally:
                    if orig is not None:
                        htf_context.htf_blocks = orig
            out.append(('pre_buy.components', py, {'m': m, 'row': row, 'info': inf, 'price': price,
                                                   'bars': sub if (with_bars and sub) else None, 'turnover': turnover,
                                                   'htf_block': hb, 'settings': sd}))
    comps = pre_buy.components(m, row, inf, price, None, turnover)
    ctx = pre_buy.switch_context(m, price, turnover, inf, row)
    out.append(('pre_buy.switch_context', lambda: pre_buy.switch_context(m, price, turnover, inf, row),
                {'m': m, 'price': price, 'turnover': turnover, 'info': inf, 'row': row, 'settings': sd}))
    for _ in range(3):
        p = profile(r)
        c2 = dict(comps)
        for k in r.sample(list(c2), 4):
            c2[k] = r.choice([None, -1.0, -0.5, -0.49, 0.0, 0.333, 1.0])
        out.append(('pre_buy.score', lambda p=p, c2=c2: pre_buy.score(c2, p, ctx), {'comps': c2, 'profile': p, 'ctx': ctx}))
        out.append(('pre_buy.score_reason', lambda p=p, c2=c2: pre_buy.score_reason(c2, p, ctx),
                    {'comps': c2, 'profile': p, 'ctx': ctx}))
    out.append(('pre_buy.shadow', lambda: pre_buy.shadow(m, price, turnover), {'m': m, 'price': price, 'turnover': turnover,
                                                                              'settings': sd}))
    for e in ('plan_limit', 'news_slot', 'runner_x', 'list_runner', 'candle', 'short', 'night_news', 'ma_reversion', ''):
        out.append(('pre_buy.profile_type', lambda e=e: pre_buy.profile_type(e), {'entry_type': e}))
    m1 = minute_bars(seed)
    m1df = frame(m1)
    for now in ('2026-11-17T05:00:00', '2026-11-17T06:30:30', '2026-11-17T08:10:00', '2026-11-17T03:59:00'):
        for full, stale in ((True, None), (False, 5.0), (None, None), (True, 30.0)):
            out.append(('pre_buy.fuel_shadow',
                        lambda now=now, full=full, stale=stale: pre_buy.fuel_shadow(
                            m1df if len(m1df) else None, datetime.datetime.fromisoformat(now), full, stale),
                        {'bars': m1, 'now': now, 'full': full, 'max_stale_min': stale}))
    return out


class PreBuyParity(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        if not os.access(BIN, os.X_OK):
            raise AssertionError(f"{BIN} is not built: cmake --build cpp/build --target osa_trader_rules")

    def test_pre_buy(self):
        n = mism = 0
        report, by_fn = [], {}
        for s in settings_variants():
            pre_buy.configure(s)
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
                    if len(report) < 25:
                        report.append(f"{fn}: py={'raise ' + repr(err) if err else canon(w)[:250]} cpp={json.dumps(g)[:250]}"
                                      f" args={json.dumps(jsonable({k: v for k, v in args.items() if k not in ('bars', 'settings')}), allow_nan=True)[:300]}")
        pre_buy.configure(TradeSettings())
        print(f"\npre_buy parity: {n} calls, {mism} differences {by_fn}", file=sys.stderr)
        self.assertEqual(mism, 0, '\n'.join(report))


if __name__ == '__main__':
    unittest.main()
