# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Parity of AGBRF in C++ (cpp/osa_trader/agbrf.h; cpp/bin/osa_trader_rules) with the Python goal rules
(osa_sip/broker/agbrf.py), which stay the development version and the reference:
python3 -m unittest tests.test_trader_agbrf_cpp (from python/osa_sip).

Seeded P/L histories over every goal period, settings variants (no edge, capital floors, day targets, carry caps),
the projection grid and its text, and the day P/L of the real ledgers on this node (read only).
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

from osa_sip.broker import agbrf  # noqa: E402
from osa_sip.broker.settings import TradeSettings  # noqa: E402
from tests.test_trader_plan_rules_cpp import BIN, jsonable, run_cpp  # noqa: E402
from tests.test_trader_risk_cpp import DATA, canon  # noqa: E402

CASES = int(os.environ.get('OSA_AGBRF_CASES', '600'))


def settings_for(r: random.Random) -> TradeSettings:
    s = TradeSettings()
    s.goal_period = r.choice(['daily', 'weekly', 'monthly', 'yearly', 'weekly', 'hourly'])
    s.goal_amount = r.choice([100.0, 1000.0, 25.0])
    s.goal_base_capital = r.choice([10000.0, 2500.0, 0.0])
    s.goal_win_rate = r.choice([0.5, 0.35, 0.6, 0.4])
    s.goal_reward_risk = r.choice([1.5, 1.0, 2.0])
    s.goal_max_carryover_pct = r.choice([50.0, 0.0, 200.0])
    s.goal_max_risk_pct = r.choice([2.0, 0.5, 5.0])
    s.goal_min_risk = r.choice([10.0, 0.0, 50.0])
    s.goal_start = r.choice(['', '', '2026-10-01', '2026-11-20'])
    s.goal_max_day_multiple = r.choice([2.0, 1.0, 5.0])
    s.goal_trades_per_day = r.choice([3, 1, 0, 10])
    s.goal_trades_pre, s.goal_trades_regular, s.goal_trades_post = r.choice([(5, 25, 3), (0, 1, 0)])
    s.goal_min_capital_pct = r.choice([50.0, 0.0, 95.0])
    s.goal_stop_on_day_target = r.choice([True, False])
    s.max_risk_per_trade = r.choice([200.0, 20.0])
    return s


def calls(seed: int) -> list:
    r = random.Random(seed)
    s = settings_for(r)
    sd = jsonable(dataclasses.asdict(s))
    today = datetime.date(2026, r.choice([1, 2, 3, 6, 10, 11, 12]), r.randint(1, 28))
    pnls = {}
    d = today - datetime.timedelta(days=r.randint(0, 120))
    while d < today + datetime.timedelta(days=3):
        if r.random() < 0.8:
            pnls[d] = round(r.gauss(20, 150), 2)
        d += datetime.timedelta(days=1)
    plist = [[str(k), v] for k, v in pnls.items()]
    out = []
    base = {'settings': sd, 'pnls': plist, 'today': str(today)}
    out.append(('agbrf.fold', lambda: dataclasses.asdict(agbrf.fold(pnls, today, s)), base))
    try:
        hist = agbrf.fold(pnls, today, s)
    except Exception:
        hist = None
    if hist is not None:
        for tp, et, sess, se in ((0.0, 0, None, 0), (r.gauss(0, 100), r.randint(0, 5), 'pre', r.randint(0, 6)),
                                 (500.0, 2, 'regular', 30), (-300.0, 1, 'post', 3), (5.0, 0, 'night', 0)):
            def py(tp=tp, et=et, sess=sess, se=se):
                g = agbrf.plan(s, today, hist, tp, et, sess, se)
                return {**g.record(), 'summary': g.summary()}
            out.append(('agbrf.plan', py, {**base, 'today_pnl': tp, 'entries_today': et, 'session': sess or '',
                                           'session_entries': se}))
        for steps in (7, 1, 3):
            def pj(steps=steps):
                p = agbrf.projection(s, today, hist, steps)
                return {**p, 'text': agbrf.format_projection(p)}
            out.append(('agbrf.projection', pj, {**base, 'steps': steps}))
    for cap in (0.0, 1500.0, 10000.0, 50000.0):
        out.append(('agbrf.adjusted_goal', lambda cap=cap: agbrf.adjusted_goal(s, cap), {'settings': sd, 'capital': cap}))
        out.append(('agbrf.risk_cap', lambda cap=cap: agbrf.risk_cap(s, cap), {'settings': sd, 'capital': cap}))
        out.append(('agbrf.losses_to_floor', lambda cap=cap: agbrf._losses_to_floor(s, cap), {'settings': sd, 'capital': cap}))
        for need, el in ((0.0, 3), (55.5, 0), (1000.0, 2), (-5.0, 1), (7.0, 10)):
            out.append(('agbrf.risk_for', lambda cap=cap, need=need, el=el: list(agbrf.risk_for(s, need, el, cap)),
                        {'settings': sd, 'need': need, 'entries_left': el, 'capital': cap}))
    for pnl, tg in ((100.0, 50.0), (10.0, 50.0), (5000.0, 0.0)):
        out.append(('agbrf.carry_out', lambda pnl=pnl, tg=tg: agbrf.carry_out(s, pnl, tg), {'settings': sd, 'pnl': pnl, 'target': tg}))
    out.append(('agbrf.edge', lambda: agbrf.edge(s), {'settings': sd}))
    for per in ('daily', 'weekly', 'monthly', 'yearly', 'x'):
        out.append(('agbrf.period_bounds', lambda per=per: [str(x) for x in agbrf.period_bounds(today, per)],
                    {'day': str(today), 'period': per}))
    out.append(('agbrf.next_trading_day', lambda: str(agbrf.next_trading_day(today)), {'day': str(today)}))
    out.append(('agbrf.trading_days', lambda: [str(x) for x in agbrf.trading_days(today - datetime.timedelta(days=9), today)],
                {'start': str(today - datetime.timedelta(days=9)), 'end': str(today)}))
    return out


class AgbrfParity(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        if not os.access(BIN, os.X_OK):
            raise AssertionError(f"{BIN} is not built: cmake --build cpp/build --target osa_trader_rules")

    def test_agbrf(self):
        cs = []
        for seed in range(CASES):
            cs.extend(calls(seed))
        before = datetime.date(2026, 12, 31)
        for d in sorted(set((DATA / 'trading').glob('*/*'))):
            if d.is_dir() and any(d.glob('*.jsonl')):
                cs.append(('agbrf.ledger_day_pnls',
                           lambda d=d: [[str(k), v] for k, v in agbrf.ledger_day_pnls(d, before).items()],
                           {'dir': str(d), 'before': str(before)}))
        got = run_cpp([(fn, args) for fn, _, args in cs])
        self.assertEqual(len(got), len(cs))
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
                if len(report) < 12:
                    report.append(f"{fn}: py={'raise ' + repr(err) if err else canon(w)[:700]}\n  cpp={json.dumps(g)[:700]}")
        print(f"\nagbrf parity: {n} calls, {mism} differences {by_fn}", file=sys.stderr)
        self.assertEqual(mism, 0, '\n'.join(report))


if __name__ == '__main__':
    unittest.main()
