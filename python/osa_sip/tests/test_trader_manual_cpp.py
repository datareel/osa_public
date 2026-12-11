# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Parity of the manual tickets in C++ (cpp/osa_trader/manual.h; cpp/bin/osa_trader_rules) with the Python ones
(osa_sip/broker/manual.py), which stay the development version and the reference:
python3 -m unittest tests.test_trader_manual_cpp (from python/osa_sip).

Each trial runs two trading days of passes on two identical scratch data roots: ticket and cancel files appear
between passes (as the window writes them), prices move, and each pass is a new ManualTrader at its own time. The
Python side calls a tests.fake_margin_broker directly; the C++ side drives the same broker class through the broker
bridge. Checked: every pass's answer, and every file the two traders wrote (manual.jsonl, the kill files,
order_rate.json) byte for byte, and the brokers' states. Plus the window's helpers (ladder, weighted_split,
shares_for_dollars, the ticket checks and warnings, buy_warnings). Nothing touches $OSA_DATA or a real account.
"""

from __future__ import annotations

import dataclasses
import datetime
import json
import os
import random
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path

os.environ['TZ'] = 'America/New_York'
time.tzset()

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE.parent.parent))

from osa_sip.broker import manual as M  # noqa: E402
from osa_sip.broker import risk  # noqa: E402
from osa_sip.broker.settings import TradePaths, TradeSettings  # noqa: E402
from tests.fake_margin_broker import FakeMarginBroker  # noqa: E402
from tests.test_trader_plan_rules_cpp import BIN, jsonable, run_cpp  # noqa: E402
from tests.test_trader_risk_cpp import canon  # noqa: E402
from tests.test_trader_short_cpp import files_of, py_bars  # noqa: E402

TICKERS = ['ABC', 'XYZ', 'LOW']


def a_ticket(r: random.Random, k: int, levels: dict) -> dict:
    """Mostly tickets that trade (a few broken ones: every refusal path still runs)."""
    bad = r.random() < 0.15
    t = r.choice(TICKERS) if not bad or r.random() < 0.5 else r.choice(['bad sym', 'x', ''])
    side = r.choice(['BUY'] * 5 + ['SELL', 'SHORT', 'SHORT']) if not bad or r.random() < 0.5 else r.choice(['buy', 'HOLD'])
    base = levels.get(t.upper(), 5.0)
    n = r.randint(1, 4)
    ot = 'MARKET' if r.random() < 0.15 and side != 'SHORT' else 'LIMIT'
    if side == 'SHORT':
        tr = [{'price': round(base * (1 + 0.004 * i), 2), 'shares': r.randint(1, 30)} for i in range(n)]
        stop = round(base * 1.06, 2) if not bad else r.choice([None, round(base * 0.9, 2)])
        targets = r.choice([[], [{'price': round(base * 0.97, 2), 'shares': 5}, {'price': round(base * 0.94, 2), 'shares': 5}]])
    else:
        tr = [{'price': round(base * (1 - 0.004 * i), 2) if ot != 'MARKET' else None, 'shares': r.randint(1, 40)}
              for i in range(n if ot != 'MARKET' else 1)]
        if bad:
            tr[0] = r.choice([{'price': None, 'shares': 3}, {'price': '3.5', 'shares': '5'}, {'price': 0, 'shares': 0}])
        stop = r.choice([None, round(base * 0.97, 2), round(base * 0.95, 2)]) if not bad else r.choice([-1, round(base * 1.2, 2)])
        targets = (r.choice([[], [{'price': round(base * 1.02, 2), 'shares': 10}, {'price': round(base * 1.05, 2), 'shares': 15}]])
                   if side == 'BUY' else ([] if not bad else [{'price': 9, 'shares': 1}]))
        if side == 'BUY' and r.random() < 0.01:
            targets = [{'price': None, 'shares': 3}]          # a target without a price: errors() raises (a Python bug)
    d = {'ticker': t if r.random() < 0.9 else ' ' + t.lower(), 'side': side, 'tranches': tr, 'order_type': ot,
         'stop': stop, 'targets': targets, 'extended': r.random() < 0.6, 'duration': r.choice(['day', 'gtc', 'gtc'] + (['week'] if bad else [])),
         'note': 'n', 'mode': 'paper', 'id': f"{k:02d}{r.choice(['ab', 'cd'])}", 'created': '', 'warnings': []}
    if bad and r.random() < 0.1:
        del d['ticker']
    return d


def manual_settings(r: random.Random):
    s = TradeSettings()
    s.allow_short = r.random() < 0.7
    s.goal_base_capital = r.choice([10000.0, 2000.0])
    s.goal_min_capital_pct = r.choice([50.0, 10.0])
    s.max_position_dollars = r.choice([500.0, 5000.0])
    s.ext_stop_slippage_pct = r.choice([1.0, 2.5])
    if r.random() < 0.3:
        s.order_cap_per_min, s.order_cap_per_10min = r.choice([(3, 8), (0, 6)])
        s.virtual_order_cap_per_min, s.live_order_cap_per_min = 3, 3
    if r.random() < 0.3:
        s.max_broker_positions = r.choice([1, 2])
    if r.random() < 0.2:
        s.max_entry_buys_per_ticker = 1
    return s


def plan(r: random.Random) -> list:
    """Two trading days of steps: price moves, ticket / cancel files, passes."""
    steps = []
    levels = {t: r.uniform(1.0, 20.0) for t in TICKERS}
    k = 0
    tickets = []
    for day in (datetime.date(2026, 11, r.choice([17, 20])), datetime.date(2026, 11, 23)):
        t = datetime.datetime.combine(day, datetime.time(r.choice([4, 9]), r.choice([0, 31])))
        while t.hour < 20 and len(steps) < 70:
            for x in levels:
                levels[x] *= r.uniform(0.96, 1.04)
            files = {}
            if r.random() < 0.35 and k < 10:
                d = a_ticket(r, k, levels)
                name = f"tickets/{t:%Y%m%d_%H%M%S}_{d.get('id', 'x')}.json"
                files[name] = json.dumps(d, indent=2) + '\n' if r.random() < 0.95 else '{torn'
                tickets.append(name)
                k += 1
            if tickets and r.random() < 0.06:
                files[r.choice(tickets)[:-5] + '.cancel'] = json.dumps({'time': t.isoformat()}) + '\n'
            if files:
                steps.append({'op': 'files', 'files': files})
            steps.append({'op': 'update_prices', 'prices': {x: round(v, 2) for x, v in levels.items()}, 'now': t.isoformat()})
            bars = {x: (round(v, 2) if r.random() < 0.9 else 'nan') for x, v in levels.items() if r.random() < 0.95}
            steps.append({'op': 'run', 'now': t.isoformat(), 'bars': bars})
            if r.random() < 0.3:            # the window's manual-status view (cli.manual_status, quotes given)
                steps.append({'op': 'status', 'now': t.isoformat(),
                              'quotes': {x: (round(v, 2) if r.random() < 0.8 else None) for x, v in levels.items() if r.random() < 0.5}})
            t += datetime.timedelta(minutes=r.choice([5, 10, 30, 60, 120]))
    return steps


def _nan_none(v):
    """NaN as None: the C++ runner writes a NaN as null (the CLI prints NaN like Python)."""
    if isinstance(v, float) and v != v:
        return None
    if isinstance(v, dict):
        return {k: _nan_none(x) for k, x in v.items()}
    if isinstance(v, list):
        return [_nan_none(x) for x in v]
    return v


def run_python(data: Path, mode: str, s, broker, kill, steps) -> list:
    tp = TradePaths(data, 'webull')
    md = tp.mode_dir(mode)
    out = []
    for st in steps:
        try:
            if st['op'] == 'files':
                for name, text in st['files'].items():
                    p = md / 'manual' / name
                    p.parent.mkdir(parents=True, exist_ok=True)
                    p.write_text(text)
                out.append({'ok': True, 'result': None})
            elif st['op'] == 'update_prices':
                broker.update_prices(st['prices'], datetime.datetime.fromisoformat(st['now']))
                out.append({'ok': True, 'result': None})
            elif st['op'] == 'status':
                from osa_sip.broker.short_trader import short_gate
                now = datetime.datetime.fromisoformat(st['now'])
                view = M.status_view(mode, s, tp, broker, now, kill, st['quotes'])
                why = short_gate(s, broker, mode, tp, now.date(), kill=None, manual=True)
                view['short'] = {'allowed': not why, 'why': why}
                out.append({'ok': True, 'result': _nan_none(json.loads(json.dumps(view, default=str)))})
            else:
                now = datetime.datetime.fromisoformat(st['now'])
                mt = M.ManualTrader(mode, s, tp, broker, lambda now=now: now, kill=kill, bars_loader=py_bars(st['bars']))
                out.append({'ok': True, 'result': mt.run()})
        except Exception as e:      # noqa: BLE001
            out.append({'ok': False, 'error': repr(e)})
    return out


class ManualParity(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        if not os.access(BIN, os.X_OK):
            raise AssertionError(f"{BIN} is not built: cmake --build cpp/build --target osa_trader_rules")

    def test_helpers(self):
        cs = []
        for seed in range(2000):
            r = random.Random(seed)
            side = r.choice(['BUY', 'SELL'])
            args = dict(first=r.choice([0.5, 3.0, 12.34]), step=r.choice([1.0, 0.25, 5.0]), count=r.choice([1, 3, 9, 12, 0]),
                        total=r.choice([10, 7, 0, 100]), side=side, step_kind=r.choice(['pct', 'abs']),
                        weighting=r.choice(['even', 'heavier']))
            cs.append(('manual.helpers', lambda a=args: M.ladder(a['first'], a['step'], a['count'], a['total'], a['side'],
                                                                 a['step_kind'], a['weighting']), {'f': 'ladder', **args}))
            w = [r.randint(0, 5) for _ in range(r.randint(1, 6))]
            tot = r.choice([0, 7, 23])
            cs.append(('manual.helpers', lambda w=w, tot=tot: M.weighted_split(tot, w), {'f': 'weighted_split', 'weights': w, 'total': tot}))
            pr = [r.choice([1.5, 2.25, 0, None]) for _ in range(r.randint(0, 4))]
            dol = r.choice([0, 100.0, 999.0])
            cs.append(('manual.helpers', lambda pr=pr, dol=dol: M.shares_for_dollars(dol, pr), {'f': 'shares_for_dollars', 'prices': pr, 'dollars': dol}))
            d = a_ticket(r, seed % 50, {t: r.uniform(1, 20) for t in TICKERS})
            last = r.choice([None, 5.0, 4.2, 0])
            now = datetime.datetime(2026, 11, r.choice([17, 21]), r.randint(3, 21), r.randint(0, 59))

            def tk(d=d, last=last, now=now):
                t = M.Ticket.from_dict(d)
                return {'dict': t.to_dict(), 'errors': t.errors(), 'cost': t.cost(last), 'limit_warnings': M.limit_warnings(t, last, 5.0),
                        'session_warnings': M.session_warnings(t, now)}
            cs.append(('manual.helpers', tk, {'f': 'ticket', 'data': d, 'last': last, 'drift': 5.0, 'now': now.isoformat()}))
            s = manual_settings(r)
            settled, cost = r.choice([None, 5000.0, 900.0]), r.choice([100.0, 4000.0])
            aw, mw = r.choice([0.0, 300.0]), r.choice([0.0, 1200.0])
            cs.append(('manual.helpers', lambda s=s, a=(settled, cost, aw, mw): M.buy_warnings(s, *a),
                       {'f': 'buy_warnings', 'settings': jsonable(dataclasses.asdict(s)), 'settled': settled, 'cost': cost, 'auto': aw, 'manual': mw}))
        got = run_cpp([(fn, a) for fn, _, a in cs])
        mism, rep = 0, []
        for (fn, py, a), g in zip(cs, got):
            try:
                w, err = jsonable(py()), None
            except Exception as e:      # noqa: BLE001
                w, err = None, e
            if (g['ok'] if err is not None else (not g['ok'] or canon(w) != canon(g['result']))):
                mism += 1
                if len(rep) < 8:
                    rep.append(f"{a['f']}: py={'raise ' + repr(err) if err else json.dumps(w)[:500]}\n  cpp={json.dumps(g)[:500]}\n  args={json.dumps(a)[:400]}")
        print(f"\nmanual helpers parity: {len(cs)} calls, {mism} differences", file=sys.stderr)
        self.assertEqual(mism, 0, '\n'.join(rep))

    def test_manual_trader(self):
        n = mism = 0
        report, kinds = [], {}
        saved = os.environ.pop('OSA_TRADING_DISABLED', None)
        try:
            with tempfile.TemporaryDirectory() as tmp:
                for trial in range(int(os.environ.get('MANUAL_TRIALS', '80'))):
                    r = random.Random(trial)
                    mode = r.choice(['paper', 'paper', 'live', 'virtual'])
                    s = manual_settings(r)
                    base = Path(tmp) / f't{trial}'
                    src = base / 'src'
                    md_rel = Path('trading') / 'webull' / mode
                    (src / md_rel).mkdir(parents=True)
                    if r.random() < 0.4:            # the SIP trader's own day: shares the manual sells never touch
                        lines = [{'time': '2026-11-17T09:40:00', 'event': 'placed', 'intent': {
                            'ticker': 'ABC', 'leg': 'b1', 'side': 'BUY', 'order_type': 'LIMIT', 'quantity': 20, 'client_order_id': 'osa1',
                            'limit_price': 5.0, 'purpose': 'entry', 'session': 'CORE'}},
                            {'time': '2026-11-17T09:41:00', 'event': 'status', 'client_order_id': 'osa1', 'status': 'FILLED',
                             'filled_qty': 20, 'filled_price': 5.0}]
                        for d in ('2026-11-17', '2026-11-20', '2026-11-23'):
                            (src / md_rel / f"{d}.jsonl").write_text(''.join(json.dumps(x) + '\n' for x in lines))
                    if r.random() < 0.08:
                        (src / 'trading' / f'KILL_{mode}').write_text('{"reason": "by hand", "time": "2026-11-16T09:00:00"}')
                    py_data, cpp_data = base / 'py', base / 'cpp'
                    shutil.copytree(src, py_data)
                    shutil.copytree(src, cpp_data)
                    kind = r.choice(['MARGIN'] * 4 + ['CASH'])
                    fail_every = r.choice([0, 0, 0, 4, 9])
                    steps = plan(r)
                    pyb = FakeMarginBroker(base / 'py_state.json', kind, 10000.0, fail_every)
                    kill = risk.KillSwitch(py_data / 'trading' / f'KILL_{mode}', env={}, also=[py_data / 'trading' / 'KILL'])
                    want = run_python(py_data, mode, s, pyb, kill, steps)
                    argv = [sys.executable, '-m', 'tests.fake_margin_broker', '--state', str(base / 'cpp_state.json'),
                            '--kind', kind, '--equity', '10000.0', '--fail-every', str(fail_every)]
                    args = {'mode': mode, 'mode_dir': str(cpp_data / md_rel), 'settings': jsonable(dataclasses.asdict(s)),
                            'bridge': {'argv': argv, 'pythonpath': f"{HERE.parent}", 'timeout': 60},
                            'kill': {'path': str(cpp_data / 'trading' / f'KILL_{mode}'), 'also': [str(cpp_data / 'trading' / 'KILL')], 'off': ''},
                            'ops': [dict(st, files={'manual/' + k: v for k, v in st['files'].items()}) if st['op'] == 'files' else st
                                    for st in steps]}
                    got = run_cpp([('manual.run', args)])[0]
                    n += len(steps)
                    if not got['ok']:
                        mism += 1
                        report.append(f"trial {trial}: runner failed {got}")
                        continue
                    for i, (st, w, g) in enumerate(zip(steps, want, got['result'])):
                        if st['op'] == 'run':
                            tag = (str(w.get('result') or '')[:22] if w['ok'] else 'error')
                            kinds[tag] = kinds.get(tag, 0) + 1
                        same = w['ok'] == g['ok'] and (not w['ok'] or w['result'] == g['result'])
                        if not same:
                            mism += 1
                            if len(report) < 8:
                                report.append(f"trial {trial} step {i} {st['op']} {st.get('now')}:\n  py={w}\n  cpp={g}")
                    pf, cf = files_of(py_data), files_of(cpp_data)
                    for name in sorted(set(pf) | set(cf)):
                        n += 1
                        if pf.get(name) != cf.get(name):
                            mism += 1
                            if len(report) < 8:
                                report.append(f"trial {trial} file {name} differs:\n  py={(pf.get(name) or b'')[-900:]}\n"
                                              f"  cpp={(cf.get(name) or b'')[-900:]}")
                    n += 1
                    if (base / 'py_state.json').read_bytes() != (base / 'cpp_state.json').read_bytes():
                        mism += 1
                        report.append(f"trial {trial}: broker state differs")
        finally:
            if saved is not None:
                os.environ['OSA_TRADING_DISABLED'] = saved
        top = dict(sorted(kinds.items(), key=lambda kv: -kv[1])[:12])
        print(f"\nmanual trader parity: {n} checks, {mism} differences; {top}", file=sys.stderr)
        self.assertEqual(mism, 0, '\n'.join(report))


if __name__ == '__main__':
    unittest.main()
