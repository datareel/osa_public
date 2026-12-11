# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Parity of the SIP trader's rules in C++ (cpp/osa_trader: strategy.h, planner.h; cpp/bin/osa_trader_rules) with the
Python rules (osa_sip/broker/strategy.py, planner.py), which stay the development versions and the reference:
python3 -m unittest tests.test_trader_rules_cpp (from python/osa_sip).

Inputs:
  - the archived day trade lists ($OSA_DATA/screeners/sip/reports/archive/sip_daytrade_top10*.csv, read only, read
    the way the trader reads them: broker.trader.read_plan); every 7th file by default, all with OSA_RULES_ALL=1
  - the live internal lists ($OSA_DATA/var/internal/screeners/sip/reports/, which keep the news and pick columns)
  - synthetic edge rows: NaN, text, None, zero and negative levels, sub-$1 prices, long tickers (the SHA-1 id),
    every Entry_State / Selloff_Type / Direction value, news and pick rows, windows in both forms
Every rule call goes to both sides; each result must be equal (floats bit for bit), and a call that raises in Python
must fail in C++. Nothing is written to $OSA_DATA.
"""

from __future__ import annotations

import dataclasses
import itertools
import json
import math
import os
import random
import subprocess
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE.parent.parent))

from osa_sip.broker import planner, strategy  # noqa: E402
from osa_sip.broker.settings import TradeSettings  # noqa: E402
from osa_sip.broker.trader import read_plan  # noqa: E402

REPO = HERE.parents[2]
PROD_REPO = Path(os.environ.get('OSA_PROD_REPO', Path.home() / 'git' / 'osa_prod'))   # the C++ twin is osa_prod's
BIN = Path(os.environ.get('OSA_TRADER_RULES_BIN', PROD_REPO / 'cpp' / 'bin' / 'osa_trader_rules'))
DATA = Path(os.environ.get('OSA_DATA', os.environ.get('OSAdata', Path.home() / 'osa_data')))
DAY = '2026-11-17'


def jsonable(v):
    """A row / result value as JSON: numpy scalars to Python, tuples and sets to lists, NaN kept (allow_nan)."""
    if isinstance(v, dict):
        return {str(k): jsonable(x) for k, x in v.items()}
    if isinstance(v, (list, tuple, set, frozenset)):
        return [jsonable(x) for x in (sorted(v) if isinstance(v, (set, frozenset)) else v)]
    if isinstance(v, planner.OrderIntent):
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


def settings_variants() -> list:
    out = [TradeSettings()]
    paper = DATA / 'trading' / 'trade_settings_paper.json'
    if paper.exists():
        try:
            out.append(TradeSettings.load(paper))
        except Exception:                       # a settings file the loader refuses: defaults only
            pass
    alt = TradeSettings()
    for k, v in (('missed_entry', 'refuse'), ('news_only', True), ('news_min_score', 20.0), ('max_shares', 50),
                 ('sub1_min_dollar_volume', 250000.0), ('symbol_denylist', ['TSLA', 'AAPL']),
                 ('ext_require_window', False), ('pick_size_factor_max', 0.0), ('pick_min_score', 10.0)):
        if hasattr(alt, k):
            setattr(alt, k, v)
    out.append(alt)
    return out


def settings_dict(s) -> dict:
    d = dataclasses.asdict(s) if dataclasses.is_dataclass(s) else dict(vars(s))
    return jsonable(d)


def archived_rows() -> list:
    files = sorted((DATA / 'screeners' / 'sip' / 'reports' / 'archive').glob('sip_daytrade_top10*.csv'))
    if os.environ.get('OSA_RULES_ALL') != '1':
        files = files[::7]
    files += sorted((DATA / 'var' / 'internal' / 'screeners' / 'sip' / 'reports').glob('sip_daytrade_top10*.csv'))
    rows = []
    for f in files:
        rows.extend(read_plan(f))
    return rows


def edge_rows(base: list) -> list:
    rnd = random.Random(20261117)
    seed = base[:50] if base else [{'Ticker': 'ABC', 'Buy_Start': 5.0, 'Add_Price': 4.8, 'Stop_Exit': 4.5,
                                    'Sell_Target_1': 5.5, 'Sell_Target_2': 6.0, 'Day_Trade_Score': 70.0}]
    out = []
    values = {
        'Selloff_Type': ['Bounce likely', 'Holding', 'Exhausted', 'None', float('nan'), None, ''],
        'Intraday_Trend': ['Bullish', 'Bearish', 'Sideways', float('nan'), None],
        'Entry_Style': ['Full size', 'Scale in', 'Hold off', float('nan')],
        'Higher_Low': [True, False, 'True', 'false', 'yes', 1, 0, float('nan'), None],
        'Peak_Broken': [True, False, 'True', 'nan', float('nan'), 1.0],
        'Direction': ['Bullish', 'Bearish', 'Neutral', float('nan')],
        'Entry_State': ['Below stop', 'Missed', 'Ready', '', float('nan')],
        'Session_Phase': ['pre', 'post', 'regular', 'night', float('nan')],
        'News_Hot_Rating': ['explode', 'up_lot', ' up_lot ', 'down_lot', float('nan'), None],
        'Pick_Source': ['manual', 'finviz', 'nan', '', ' ', float('nan'), None],
        'Pick_Size_Factor': [0.5, 2.0, 0.0, -1.0, 'x', float('nan')],
        'Runner_Gain_Pct': [None, '', 35.0, float('nan')],
        'Reward_Risk': [0.5, 1.5, 1.4999999, 3.0, 'n/a', float('nan'), float('inf')],
        'Reference_Price': [0.0, 0.3456, 0.99995, 1.0, 1.005, 2.675, 199.99, 250.0, float('nan'), 'abc'],
        'Session_Volume': [None, 1000.0, 1e7, float('nan')],
        'PM_Timing_Days': [0, 2, 3, 10, float('nan'), '5'],
        'AH_Timing_Days': [0, 3, 12, float('nan')],
        'PM_Buy_Window': ['7:05 AM–8:10 AM', '7:05AM-8:10AM', '12:00 PM–1:00 PM', 'none', float('nan'), ''],
        'AH_Buy_Window': ['4:30 PM–5:45 PM', '', float('nan')],
        'PM_Buy_Window_Min': [[425.0, 490.0], [float('nan'), 490.0], ['425', '490'], [425.0], None],
        'Ticker': ['ABC', 'brk.b', 'VERYLONGTICKERNAMEXYZ', 'A-B', ' x '],
    }
    for r in seed:
        for k, vs in values.items():
            for v in vs:
                e = dict(r)
                e[k] = v
                out.append(e)
        e = dict(r)                              # level edges
        for k in ('Buy_Start', 'Add_Price', 'Stop_Exit', 'Sell_Target_1', 'Sell_Target_2'):
            e[k] = rnd.choice([None, float('nan'), 0.0, -1.0, 0.00015, 0.5, 0.99999, 1.0, 3.333, 'x', 12.345])
        out.append(e)
    return out


def calls_for(row: dict, s, sd: dict, rnd: random.Random) -> list:
    """(fn name, python callable, args for C++) for one row and one settings object."""
    c = []
    a = {'row': row, 'settings': sd}
    for name in ('downtrend', 'entry_mode', 'bottom_confirmed', 'weakened'):
        c.append((f'strategy.{name}', lambda name=name: getattr(strategy, name)(row), {'row': row}))
    for rr in (1.5, s.split_min_reward_risk if hasattr(s, 'split_min_reward_risk') else 1.5, 2.0):
        c.append(('strategy.exit_mode', lambda rr=rr: strategy.exit_mode(row, rr), {'row': row, 'min_reward_risk': rr}))
    for mode in (strategy.BOTTOM, strategy.SCALE_IN, strategy.FULL):
        c.append(('strategy.buy_levels', lambda mode=mode: strategy.buy_levels(row, mode), {'row': row, 'mode': mode}))
    for phase in ('pre', 'post'):
        for minute in (240.0, 425.0, 415.0, 500.0, 990.0, 1100.0):
            c.append(('strategy.ext_window_reason',
                      lambda phase=phase, minute=minute: strategy.ext_window_reason(row, phase, minute, s),
                      {**a, 'phase': phase, 'minute': minute}))
    for name in ('news_pick', 'hot_pick'):
        c.append((f'planner.{name}', lambda name=name: getattr(planner, name)(row), {'row': row}))
    c.append(('planner.pick_size_factor', lambda: planner.pick_size_factor(row, s), a))
    # eligible: the ETF guard's answer is computed in Python (it reads files) and handed to both sides
    from osa_sip import etf_policy
    try:
        why = etf_policy.trader_exclusion(row, refuse_unnamed=bool(getattr(s, 'etf_unnamed_refuse', None)))
    except Exception:
        why = None
    if why is not None:
        def py_eligible(why=why):
            orig = etf_policy.trader_exclusion
            etf_policy.trader_exclusion = lambda *x, **k: why
            try:
                return planner.eligible(row, s)
            finally:
                etf_policy.trader_exclusion = orig
        c.append(('planner.eligible', py_eligible, {**a, 'etf_why': why or ''}))
    for mode in (strategy.BOTTOM, strategy.SCALE_IN, strategy.FULL):
        lv = strategy.buy_levels(row, mode)
        stop = strategy.num(row.get('Stop_Exit'))
        c.append(('planner.position_size', lambda lv=lv, stop=stop: planner.position_size(lv, stop, s),
                  {'levels': lv, 'stop': stop, 'settings': sd}))
        sess = rnd.choice(['CORE', 'ALL'])
        try:
            ents = planner.entry_intents(row, mode, s, _date(), sess)
        except Exception:
            ents = None
        c.append(('planner.entry_intents', lambda mode=mode, sess=sess: planner.entry_intents(row, mode, s, _date(), sess),
                  {**a, 'mode': mode, 'day': DAY, 'session': sess}))
        if ents is not None:
            c.append(('planner.invalid_plan', lambda ents=ents: planner.invalid_plan(row, ents),
                      {'levels': row, 'intents': jsonable(ents)}))
            for i in ents:
                c.append(('planner.to_webull', lambda i=i: i.to_webull(), {'intent': jsonable(i)}))
    tk = str(row.get('Ticker', 'X')).upper()
    for shares, mode, ver in itertools.product((0, 1, 2, 3, 7, 100), ('split', 'target1', 'partial'), (1, 3)):
        so = rnd.choice([None, 0.5, 4.2])
        to = rnd.choice([None, 0.0, 9.99])
        ff = rnd.choice([1 / 3, 0.5, 0.25])
        c.append(('planner.exit_intents',
                  lambda shares=shares, mode=mode, ver=ver, so=so, to=to, ff=ff:
                  planner.exit_intents(tk, shares, row, mode, _date(), ver, so, to, ff),
                  {'ticker': tk, 'shares': shares, 'row': row, 'mode': mode, 'day': DAY, 'version': ver,
                   'stop_price': so, 'target_override': to, 'first_frac': ff}))
        c.append(('planner.ext_exit_intents',
                  lambda shares=shares, mode=mode, ver=ver, to=to, ff=ff:
                  planner.ext_exit_intents(tk, shares, row, mode, _date(), ver, to, ff),
                  {'ticker': tk, 'shares': shares, 'row': row, 'mode': mode, 'day': DAY, 'version': ver,
                   'target_override': to, 'first_frac': ff}))
    last = strategy.num(row.get('Reference_Price')) or 3.21
    for slip in (1.0, 2.0, 99.9):
        c.append(('planner.stop_out_intent', lambda slip=slip: planner.stop_out_intent(tk, 10, last, slip, _date(), 2),
                  {'ticker': tk, 'shares': 10, 'last': last, 'slippage_pct': slip, 'day': DAY, 'version': 2}))
    for lst, slip, lim in ((None, None, None), (last, 2.0, None), (last, None, None), (None, 2.0, None),
                           (last, 2.0, 0.987654), (0.0, 2.0, None), (last, 2.0, 0.0)):
        c.append(('planner.flatten_intent',
                  lambda lst=lst, slip=slip, lim=lim: planner.flatten_intent(tk, 5, _date(), 1, lst, slip, lim),
                  {'ticker': tk, 'shares': 5, 'day': DAY, 'version': 1, 'last': lst, 'slippage_pct': slip,
                   'limit': lim}))
    return c


def _date():
    import datetime
    return datetime.date.fromisoformat(DAY)


def run_cpp(requests: list) -> list:
    text = ''.join(json.dumps({'fn': fn, 'args': jsonable(args)}, allow_nan=True) + '\n' for fn, args in requests)
    r = subprocess.run([str(BIN)], input=text, capture_output=True, text=True, timeout=1800)
    if r.returncode != 0:
        raise AssertionError(f"osa_trader_rules exited {r.returncode}: {r.stderr[-500:]}")
    return [json.loads(line) for line in r.stdout.splitlines()]


class TraderRulesParity(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        if not os.access(BIN, os.X_OK):
            raise AssertionError(f"{BIN} is not built: cmake --build <osa_prod>/cpp/build --target osa_trader_rules")

    def test_fixed_helpers(self):
        reqs, want = [], []
        for p in (0.0, 0.00005, 0.12345, 0.99994, 0.99995, 0.999951, 1.0, 1.005, 2.675, 10.125, 199.995, -0.5, -3.335):
            reqs.append(('strategy.px', {'price': p})); want.append(strategy.px(p))
            reqs.append(('strategy.tick', {'price': p})); want.append(strategy.tick(p))
            reqs.append(('planner.price_text', {'price': p})); want.append(planner.price_text(p))
        reqs.append(('strategy.px', {'price': None})); want.append(None)
        reqs.append(('strategy.tick', {'price': None})); want.append(strategy.tick(None))
        for lows in ([], [1.0, 2.0], [3.0, 2.0, 2.5], [3.0, 2.0, 1.5], [2.0, 2.0, 2.0], [1.0, 3.0, 1.0001]):
            import pandas as pd
            reqs.append(('strategy.higher_low', {'lows': lows}))
            want.append(strategy.higher_low(pd.DataFrame({'Low': lows}) if lows else None))
        for t in ('7:05 AM–8:10 AM', '12:00 AM-12:30 AM', '11:59 PM 1:00 AM', '7:05 AM', 'x', '', '1:00 PM 2:00 PM 3:00 PM'):
            reqs.append(('strategy.parse_window', {'text': t})); want.append(strategy.parse_window(t))
        for tk, leg in (('abc', 'b1'), ('BRK.B', 'x1v12t'), ('VERYLONGTICKERNAMEXYZ', 'x2v3s'), ('A' * 30, 'fl')):
            reqs.append(('planner.client_order_id', {'day': DAY, 'ticker': tk, 'leg': leg}))
            want.append(planner.client_order_id(_date(), tk, leg))
        for total, parts in ((0, 3), (1, 3), (10, 3), (11, 3), (100, 1), (7, 2)):
            reqs.append(('planner.split', {'total': total, 'parts': parts})); want.append(planner.split(total, parts))
        got = run_cpp(reqs)
        for (fn, args), w, g in zip(reqs, want, got):
            self.assertTrue(g['ok'], f"{fn} {args}: {g}")
            self.assertEqual(canon(w), canon(g['result']), f"{fn} {args}")

    def test_rules_on_real_and_edge_rows(self):
        rows = archived_rows()
        rows = rows + edge_rows(rows)
        self.assertGreater(len(rows), 100, 'no archived day trade lists found')
        rnd = random.Random(7)
        n = mism = 0
        report = []
        for s in settings_variants():
            sd = settings_dict(s)
            calls = []
            for row in rows:
                calls.extend(calls_for(row, s, sd, rnd))
            got = run_cpp([(fn, args) for fn, _, args in calls])
            self.assertEqual(len(got), len(calls))
            for (fn, py, args), g in zip(calls, got):
                n += 1
                try:
                    w = py()
                    err = None
                except Exception as e:                 # Python raises: C++ must fail too
                    w, err = None, e
                if err is not None:
                    if g['ok']:
                        mism += 1
                        report.append(f"{fn}: Python raised {err!r}, C++ returned {g['result']!r}")
                elif not g['ok'] or canon(w) != canon(g['result']):
                    mism += 1
                    report.append(f"{fn} row {jsonable(args.get('row', {})).get('Ticker') if isinstance(args.get('row'), dict) else ''}:"
                                  f" py={canon(w)[:300]} cpp={json.dumps(g)[:300]}")
        print(f"\ntrader rules parity: {n} calls, {mism} differences", file=sys.stderr)
        by_fn = {}
        for line in report:
            by_fn[line.split(':')[0].split(' ')[0]] = by_fn.get(line.split(':')[0].split(' ')[0], 0) + 1
        for k, v in sorted(by_fn.items()):
            print(f"  {k}: {v}", file=sys.stderr)
        self.assertEqual(mism, 0, '\n'.join(report[:30]))


if __name__ == '__main__':
    unittest.main()
