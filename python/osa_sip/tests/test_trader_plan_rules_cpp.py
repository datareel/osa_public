# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Parity of the plan rules and position slots in C++ (cpp/osa_trader/plan_rules.h; cpp/bin/osa_trader_rules) with the
Python rules (osa_sip/broker/plan_rules.py, conditions.py), which stay the development versions and the reference:
python3 -m unittest tests.test_trader_plan_rules_cpp (from python/osa_sip).

The bars are synthetic but shaped like real ones: random walks with spikes, fades, gaps between days, NaN prices,
zero and missing volume, 5 minute bars over two sessions (04:00-20:00), 1,200 seeded series. Every call goes to both
sides; results must be equal (floats bit for bit), and a call that raises in Python must fail in C++.
"""

from __future__ import annotations

import dataclasses
import datetime
import json
import os
import random
import subprocess
import sys
import unittest
from pathlib import Path

import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE.parent.parent))

from osa_sip.broker import conditions, plan_rules  # noqa: E402
from osa_sip.broker.settings import TradeSettings  # noqa: E402

REPO = HERE.parents[2]
PROD_REPO = Path(os.environ.get('OSA_PROD_REPO', Path.home() / 'git' / 'osa_prod'))   # the C++ twin is osa_prod's
BIN = Path(os.environ.get('OSA_TRADER_RULES_BIN', PROD_REPO / 'cpp' / 'bin' / 'osa_trader_rules'))
SERIES = int(os.environ.get('OSA_PLAN_RULES_SERIES', '1200'))


def jsonable(v):
    if isinstance(v, dict):
        return {str(k): jsonable(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [jsonable(x) for x in v]
    if hasattr(v, 'record') and callable(v.record):          # an OrderIntent
        return jsonable(v.record())
    if hasattr(v, 'item') and callable(v.item):
        return v.item()
    return v


def _nan_none(v):
    """The C++ side writes a NaN in a result as null (JSON has no NaN): compare that way."""
    if isinstance(v, float) and v != v:
        return None
    if isinstance(v, dict):
        return {k: _nan_none(x) for k, x in v.items()}
    if isinstance(v, list):
        return [_nan_none(x) for x in v]
    return v


def canon(v) -> str:
    return json.dumps(_nan_none(jsonable(v)), sort_keys=True, allow_nan=True)


def make_bars(seed: int) -> list:
    """[[iso, o, h, l, c, v], ...] 5 minute bars over two days."""
    r = random.Random(seed)
    price = r.choice([0.35, 1.2, 3.5, 8.0, 25.0, 140.0])
    rows = []
    for day in ('2026-11-16', '2026-11-17'):
        price *= 1 + r.uniform(-0.15, 0.25)                       # overnight gap
        t = datetime.datetime.fromisoformat(f'{day}T04:00:00')
        end = datetime.datetime.fromisoformat(f'{day}T{r.choice(["11:00", "16:00", "20:00"])}:00')
        spike_at = r.randint(10, 150)
        i = 0
        while t < end:
            drift = 0.06 if spike_at <= i < spike_at + 6 else (-0.02 if spike_at + 6 <= i < spike_at + 14 else 0.0)
            o = price
            c = max(0.01, o * (1 + drift + r.gauss(0, 0.012)))
            h = max(o, c) * (1 + abs(r.gauss(0, 0.006)))
            lo = min(o, c) * (1 - abs(r.gauss(0, 0.006)))
            v = r.choice([0.0, r.uniform(100, 5e5), r.uniform(1e4, 3e6)])
            if r.random() < 0.01:
                c = float('nan')
            if r.random() < 0.02:
                v = float('nan')
            rows.append([t.isoformat(), o, h, lo, c, v])
            price = c if c == c else o
            t += datetime.timedelta(minutes=5)
            i += 1
    return rows


def frame(rows: list) -> pd.DataFrame:
    if not rows:
        return pd.DataFrame()
    idx = pd.DatetimeIndex([x[0] for x in rows])
    return pd.DataFrame({'Open': [x[1] for x in rows], 'High': [x[2] for x in rows], 'Low': [x[3] for x in rows],
                         'Close': [x[4] for x in rows], 'Volume': [x[5] for x in rows]}, index=idx)


def settings_variants() -> list:
    a = TradeSettings()
    b = TradeSettings()
    for k, v in (('entry_gate', True), ('pressure_exits', True), ('resting_breakeven_pct', 2.0),
                 ('resting_trail_from_pct', 5.0), ('trail_wide_from_pct', 15.0), ('position_pct_of_capital', 20.0),
                 ('max_trades_per_day', 3), ('max_tickers_scope', 'session'), ('pre_blackout_start', '7:00'),
                 ('pre_blackout_end', '07:30'), ('post_news_only', True)):
        setattr(b, k, v)
    c = TradeSettings()
    for k, v in (('entry_gate', True), ('entry_red_candle', False), ('entry_vwap_max_over_pct', 0.0),
                 ('pressure_exits', True), ('pressure_bars', 3), ('pressure_fade_votes', 1), ('pre_blackout_start', 'x'),
                 ('max_position_dollars', 0.0)):
        setattr(c, k, v)
    return [a, b, c]


def run_cpp(requests: list) -> list:
    text = ''.join(json.dumps({'fn': fn, 'args': jsonable(args)}, allow_nan=True) + '\n' for fn, args in requests)
    r = subprocess.run([str(BIN)], input=text, capture_output=True, text=True, timeout=1800)
    if r.returncode != 0:
        raise AssertionError(f"osa_trader_rules exited {r.returncode}: {r.stderr[-500:]}")
    return [json.loads(line) for line in r.stdout.splitlines()]


def calls(seed: int, s, sd: dict) -> list:
    rnd = random.Random(seed * 31 + 7)
    rows = make_bars(seed)
    df = frame(rows)
    out = []
    times = [x[0] for x in rows]
    for now in rnd.sample(times, min(6, len(times))) + [times[-1], '2026-11-17T03:00:00']:
        nowdt = datetime.datetime.fromisoformat(now)
        last = rnd.choice([None, df['Close'].iloc[-1], 0.0, 5.0])
        out.append(('plan_rules.entry_gate_reason', lambda now=nowdt, last=last: plan_rules.entry_gate_reason(df, now, last, s),
                    {'bars': rows, 'now': now, 'last': last, 'settings': sd}))
        day = plan_rules.session_bars(df, nowdt)
        drows = [r for r in rows if r[0][:10] == now[:10] and r[0] <= now]
        out.append(('plan_rules.uptrend', lambda day=day: plan_rules.uptrend(day), {'bars': drows}))
        for n, fv in ((6, 2), (3, 1), (10, 3), (1, 2)):
            out.append(('plan_rules.buyer_pressure', lambda day=day, n=n, fv=fv: plan_rules.buyer_pressure(day, n, fv),
                        {'bars': drows, 'n': n, 'fade_votes': fv}))
        if len(day):
            cost = float(day['Open'].iloc[0])
            lst = day['Close'].iloc[-1]
            lst = float(lst) if lst == lst else None
            hi = float(day['High'].max())
            for ac, la, h in ((cost, lst, hi), (cost, lst, None), (cost * 0.9, lst, hi), (0.0, lst, hi), (cost, None, hi)):
                out.append(('plan_rules.pressure_exit', lambda ac=ac, la=la, h=h, day=day: plan_rules.pressure_exit(ac, la, h, day, s),
                            {'avg_cost': ac, 'last': la, 'high': h, 'bars': drows, 'settings': sd}))
                out.append(('plan_rules.ratchet_stop', lambda ac=ac, h=h: plan_rules.ratchet_stop(ac, h, s),
                            {'avg_cost': ac, 'high': h, 'settings': sd}))
        row = rnd.choice([{}, {'News_Count': 2}, {'News_Count': 0, 'Latest_News': 'nan'}, {'Latest_News': ' Big deal '},
                          {'News_Count': float('nan'), 'Latest_News': None}, {'News_Count': '3'}])
        for phase in ('pre', 'regular', 'post'):
            for traded in (0, 3, 5):
                out.append(('plan_rules.session_reason',
                            lambda row=row, phase=phase, now=nowdt, traded=traded: plan_rules.session_reason(row, phase, now, s, traded),
                            {'row': row, 'phase': phase, 'now': now, 'settings': sd, 'traded': traded}))
        sub = [r for r in rows if r[0] <= now]
        sdf = frame(sub)
        for mm, db in ((15.0, 3), (5.0, 2), (30.0, 4)):
            out.append(('plan_rules.momentum_fade', lambda sdf=sdf, mm=mm, db=db: plan_rules.momentum_fade(sdf, mm, db),
                        {'bars': sub, 'min_move_pct': mm, 'decline_bars': db}))
        if len(sdf):
            lc = sdf['Close'].dropna()
            for lastv in ([float(lc.iloc[-1]) * k for k in (1.0, 1.2, 1.5)] if len(lc) else []) + [0.0]:
                out.append(('plan_rules.extended_wait', lambda sdf=sdf, lastv=lastv: plan_rules.extended_wait(sdf, lastv),
                            {'bars': sub, 'last': lastv}))
    out.append(('plan_rules.vwap', lambda: list(plan_rules.vwap(df)) if len(df) else [], {'bars': rows}))
    closes = [x[4] for x in rows if x[4] == x[4]]
    out.append(('plan_rules.rsi', lambda: list(plan_rules.rsi(pd.Series(closes))), {'close': closes}))
    for cap in (None, 0.0, 500.0, 5000.0):
        for rpd, cut in ((1000.0, 0.5), (1000.0, 1.7), (2500.0, -1.0)):
            out.append(('plan_rules.runner_dollars', lambda rpd=rpd, cut=cut, cap=cap: plan_rules.runner_dollars(rpd, cut, cap),
                        {'runner_position_dollars': rpd, 'cut': cut, 'cap': cap}))
    for capital in (None, 0.0, 12345.67):
        out.append(('plan_rules.position_cap', lambda capital=capital: plan_rules.position_cap(s, capital),
                    {'settings': sd, 'capital': capital}))
    for sh, lot in ((0, 100), (99, 100), (250, 100), (7, 0), (1234, 50)):
        out.append(('plan_rules.round_lot', lambda sh=sh, lot=lot: plan_rules.round_lot(sh, lot), {'shares': sh, 'lot': lot}))
    for st, en in (('07:00', '07:30'), ('7:0', '7:5'), ('07:30', '07:00'), ('x', '07:00'), ('24:00', '25:00'), (None, '07:00')):
        for now in ('2026-11-17T06:59:59', '2026-11-17T07:00:00', '2026-11-17T07:04:59.500000', '2026-11-17T07:29:59'):
            out.append(('plan_rules.in_blackout',
                        lambda st=st, en=en, now=now: plan_rules.in_blackout(st, en, datetime.datetime.fromisoformat(now)),
                        {'start': st, 'end': en, 'now': now}))
    for trend in ('Bullish', 'Bearish', 'Neutral', 'x'):
        out.append(('conditions.market_factor', lambda trend=trend: conditions.market_factor(trend, s), {'trend': trend, 'settings': sd}))
        for score in (None, 0.0, 39.9, 40.0, 59.99, 60.0, 95.0):
            out.append(('conditions.score_factor', lambda score=score: conditions.score_factor(score, s), {'score': score, 'settings': sd}))
            for open_now, spend in ((0, None), (1, 0.0), (2, 9999.99), (0, 3300.0), (1, -50.0)):
                def py(trend=trend, score=score, open_now=open_now, spend=spend):
                    sl = conditions.position_slots(s, trend, score, 'src', open_now, spend)
                    d = sl.record()
                    d['why'] = sl.why()
                    return d
                out.append(('conditions.position_slots', py, {'settings': sd, 'trend': trend, 'score': score,
                                                              'score_source': 'src', 'open_now': open_now,
                                                              'spendable': spend}))
    return out


class PlanRulesParity(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        if not os.access(BIN, os.X_OK):
            raise AssertionError(f"{BIN} is not built: cmake --build <osa_prod>/cpp/build --target osa_trader_rules")

    def test_plan_rules(self):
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
                    if len(report) < 30:
                        report.append(f"{fn}: py={'raise ' + repr(err) if err else canon(w)[:200]} cpp={json.dumps(g)[:200]}")
        print(f"\nplan rules parity: {n} calls, {mism} differences {by_fn}", file=sys.stderr)
        self.assertEqual(mism, 0, '\n'.join(report))


if __name__ == '__main__':
    unittest.main()
