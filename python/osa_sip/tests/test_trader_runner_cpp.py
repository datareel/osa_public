# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Parity of runner mode in C++ (cpp/osa_trader/runner.h; cpp/bin/osa_trader_rules) with the Python one
(osa_sip/broker/runner.py), which stays the development version and the reference:
python3 -m unittest tests.test_trader_runner_cpp (from python/osa_sip).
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

from osa_sip.broker import plan_rules, runner  # noqa: E402
from osa_sip.broker.settings import TradeSettings  # noqa: E402
from tests.test_trader_plan_rules_cpp import BIN, frame, jsonable, make_bars, run_cpp  # noqa: E402
from tests.test_trader_risk_cpp import canon  # noqa: E402

SERIES = int(os.environ.get('OSA_RUNNER_SERIES', '500'))


def settings_for(r: random.Random) -> TradeSettings:
    s = TradeSettings()
    for k, v in (('runner_spike_pct', r.choice([2.0, 4.0, 0.5])), ('runner_no_chase_pct', r.choice([0.0, 2.0, 5.0])),
                 ('runner_rsi_max', r.choice([70.0, 101.0])), ('runner_min_bar_volume', r.choice([0, 50000.0])),
                 ('runner_min_session_volume', r.choice([0, 1e6])), ('runner_entry', r.choice(['pullback', 'hod_break'])),
                 ('runner_top', r.choice([1, 3, 10])), ('runner_min_gain_pct', r.choice([5.0, 20.0, 0.0])),
                 ('runner_min_gain_pre_pct', r.choice([0.0, 10.0])), ('runner_ladder_shares', r.choice([[], [1000, 5000, 10000], ['500', 0, 2000]])),
                 ('runner_max_capital_pct', r.choice([0.0, 50.0])), ('runner_max_volume_pct', r.choice([0.0, 5.0])),
                 ('runner_upside_step_pct', r.choice([0.0, 50.0])), ('max_risk_per_trade', r.choice([0.0, 200.0])),
                 ('list_runner_vwap_min_dollar_volume', r.choice([0.0, 1e5])), ('list_runner_vwap_test_bars', r.choice([0, 3])),
                 ('list_runner_vwap_band_pct', r.choice([0.5, 3.0])), ('list_runner_vwap_no_chase_pct', r.choice([0.0, 3.0]))):
        if hasattr(s, k):
            setattr(s, k, v)
    s = dataclasses.replace(s, hod_break_volume=r.choice(['off', 'on']), short_trap_target_r=r.choice([2.0, 1.5])) if isinstance(s, TradeSettings) else s
    return s


def calls(seed: int) -> list:
    r = random.Random(seed)
    s = settings_for(r)
    sd = jsonable(dataclasses.asdict(s))
    out = []
    tks = ['AAA', 'BBB', 'CCC', 'DDD']
    bars_for = {t: make_bars(seed * 7 + i) for i, t in enumerate(tks)}
    now = r.choice(['2026-11-17T08:00:00', '2026-11-17T10:30:00', '2026-11-17T15:00:00', '2026-11-17T17:30:00'])
    nowdt = datetime.datetime.fromisoformat(now)
    phase = r.choice(['pre', 'regular', 'post', None])
    rows = bars_for['AAA']
    df = frame(rows)
    full = plan_rules.bars_to(df, nowdt)
    full_rows = [x for x in rows if x[0] <= now]
    sess = runner.phase_bars(full[full.index.date == nowdt.date()], phase)
    sess_rows = [[t.isoformat(), *v] for t, v in zip(sess.index, sess[['Open', 'High', 'Low', 'Close', 'Volume']].values.tolist())]
    row = r.choice([{}, {'Volume': 2e6}, {'Gainer_Change': 0.3}, {'Volume': 'x'}])
    out.append(('runner.session_gain', lambda: runner.session_gain(df, nowdt, phase), {'bars': rows, 'now': now, 'phase': phase or ''}))
    out.append(('runner.volume_ok', lambda: runner.volume_ok(sess, phase, row, s), {'bars': sess_rows, 'phase': phase or '', 'row': row, 'settings': sd}))
    out.append(('runner.pullback', lambda: list(runner.pullback(sess, full, s)), {'bars': sess_rows, 'full': full_rows, 'settings': sd}))
    out.append(('runner.hod_break', lambda: list(runner.hod_break(sess, s)), {'bars': sess_rows, 'settings': sd}))
    out.append(('runner.vwap_hold', lambda: list(runner.vwap_hold(sess, s)), {'bars': sess_rows, 'settings': sd}))
    out.append(('runner.session_vwap', lambda: runner.session_vwap(sess), {'bars': sess_rows}))
    out.append(('runner.pullback_break', lambda: list(runner.pullback_break(sess)), {'bars': sess_rows}))
    out.append(('runner.failed_breakout', lambda: list(runner.failed_breakout(sess)), {'bars': sess_rows}))
    for sub in range(2, min(len(sess), 12)):                 # every early cut of the session: breaks and pullbacks
        cut = sess.iloc[:sub]
        cut_rows = sess_rows[:sub]
        out.append(('runner.pullback_break', lambda cut=cut: list(runner.pullback_break(cut)), {'bars': cut_rows}))
        out.append(('runner.failed_breakout', lambda cut=cut: list(runner.failed_breakout(cut)), {'bars': cut_rows}))
        out.append(('runner.hod_break', lambda cut=cut: list(runner.hod_break(cut, s)), {'bars': cut_rows, 'settings': sd}))
    rd = {'last': r.choice([0.8, 3.3]), 'low': 3.0, 'ema9': r.choice([2.9, 3.4]), 'level': 3.1, 'high': 3.6, 'vwap': r.choice([3.05, 2.5])}
    for fn, f in (('runner.levels', runner.levels), ('runner.hod_levels', runner.hod_levels), ('runner.vwap_levels', runner.vwap_levels)):
        out.append((fn, lambda f=f: f(rd, s), {'read': rd, 'settings': sd}))
    crow = {'Sell_Target_1': r.choice([None, 3.4, 9.0, 'x'])}
    out.append(('runner.confirm_levels', lambda: runner.confirm_levels(rd, crow, s), {'read': rd, 'row': crow, 'settings': sd}))
    out.append(('runner.trap_short_levels', lambda: runner.trap_short_levels(rd, s), {'read': rd, 'settings': sd}))
    prow = {'Upside_Pct': r.choice([None, 80.0, 'x']), 'High52_Dist': r.choice([None, -0.4, 0.7, 1.5]),
            'Runner_Gain_Pct': r.choice([None, 12.0, 45.0, 100.0]), 'Runner_Score': r.choice([None, 6, 2]),
            'News_Hot_Rating': r.choice([None, 'explode', 'up_lot']), 'Buy_Start': r.choice([None, 0, 2.5]),
            'Stop_Exit': r.choice([None, 2.2, 2.6]), 'Session_Volume': r.choice([None, 0, 3e5]), 'Volume': r.choice([None, 1e6])}
    out.append(('runner.upside_pct', lambda: runner.upside_pct(prow), {'row': prow}))
    out.append(('runner.strength', lambda: runner.strength(prow, s, phase), {'row': prow, 'settings': sd, 'phase': phase or ''}))
    out.append(('runner.min_gain', lambda: runner.min_gain(s, phase), {'settings': sd, 'phase': phase or ''}))
    cap = r.choice([None, 0, 25000.0])
    out.append(('runner.ladder_shares', lambda: list(runner.ladder_shares(prow, s, phase, cap)),
                {'row': prow, 'settings': sd, 'phase': phase or '', 'capital': cap}))
    movers = [{'Ticker': t.lower() if r.random() < 0.3 else t, 'Volume': 1e6, 'News_X': r.choice([None, '', 'n'])} for t in r.sample(tks, 2)]
    srows = [{'Ticker': t, 'News_X': 'sess', 'News_Y': r.choice([float('nan'), 'y', '']), 'Direction': 'Bearish'} for t in r.sample(tks, 3)]
    srows.append({'Ticker': '', 'News_X': 'z'})
    out.append(('runner.candidates', lambda: runner.candidates(movers, srows), {'movers': movers, 'session_rows': srows}))
    cands = runner.candidates(movers, srows)
    for c in cands:
        c['Ticker'] = c['Ticker'].upper()
    day = '2026-11-17'
    out.append(('runner.plan_rows', lambda: list(runner.plan_rows(cands, lambda t: frame(bars_for[t]) if t in bars_for else None, nowdt, phase, s, day)),
                {'cands': cands, 'bars_for': bars_for, 'now': now, 'phase': phase or '', 'settings': sd, 'day': day}))
    return out


class RunnerParity(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        if not os.access(BIN, os.X_OK):
            raise AssertionError(f"{BIN} is not built: cmake --build cpp/build --target osa_trader_rules")

    def test_runner(self):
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
                    report.append(f"{fn}: py={'raise ' + repr(err) if err else canon(w)[:600]}\n  cpp={json.dumps(g)[:600]}\n"
                                  f"  args={json.dumps(jsonable({k: v for k, v in args.items() if k not in ('settings', 'bars', 'full', 'bars_for')}), allow_nan=True)[:300]}")
        print(f"\nrunner parity: {n} calls, {mism} differences {by_fn}", file=sys.stderr)
        self.assertEqual(mism, 0, '\n'.join(report))


if __name__ == '__main__':
    unittest.main()
