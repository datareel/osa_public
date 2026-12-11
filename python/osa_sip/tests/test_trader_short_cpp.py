# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Parity of the short trader in C++ (cpp/osa_trader/short_trader.h with kill.h, ledger.h's Writer, csv_frame.h;
cpp/bin/osa_trader_rules) with the Python one (osa_sip/broker/short_trader.py), which stays the development version
and the reference: python3 -m unittest tests.test_trader_short_cpp (from python/osa_sip).

Each trial makes two identical scratch data roots (the short lists as CSV, news, earlier ledgers and manual tickets
for the pattern day trader rule, sometimes a kill file) and runs one trading day of steps on each: price updates,
short cycles and flattens, each a new ShortTrader at its own time as cron runs them. The Python side calls a
tests.fake_margin_broker directly; the C++ side drives the same broker class through the broker bridge
(osa_sip.broker.bridge), so the bridge is exercised too. Checked: every answer, and every file the two traders wrote
(the short ledger, the kill files, order_rate.json) byte for byte. Nothing touches $OSA_DATA or a real account.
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

import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE.parent.parent))

os.environ['TZ'] = 'America/New_York'
time.tzset()

from osa_sip.broker import risk  # noqa: E402
from osa_sip.broker import short_trader as ST  # noqa: E402
from osa_sip.broker.settings import TradePaths, TradeSettings  # noqa: E402
from tests.fake_margin_broker import FakeMarginBroker  # noqa: E402
from tests.test_trader_plan_rules_cpp import BIN, jsonable, run_cpp  # noqa: E402

TICKERS = ['ABC', 'XYZ', 'LOW', 'MIX', 'SUB', 'QQQ']
UTC = datetime.timezone.utc


def list_rows(r: random.Random, n: int, china: bool = False) -> list:
    rows = []
    for t in r.sample(TICKERS, n):
        entry = round(r.uniform(1.0, 20.0), r.choice([2, 4]))
        row = {'Ticker': r.choice([t, t, t, t.lower()]), 'Short_Score': r.choice([30, 45.5, 60, 80, None]),
               'Short_Entry': entry, 'Stop_Cover': round(entry * r.uniform(0.9, 1.15), 2),
               'Cover_Target_1': r.choice([round(entry * r.uniform(0.85, 0.98), 2), None]),
               'Close': r.choice([round(entry * r.uniform(0.95, 1.1), 2), None])}
        if r.random() < 0.15:
            row['Position_Dollars'] = r.choice([500, 2000.0, None])
        if china or r.random() < 0.1:
            row['Model'] = 'first_spike_short'
            row['Spike_At'] = '10:01'
            row['Spike_Why'] = 'spike é'
            row['China_Info'] = 'CN'
        rows.append(row)
    return rows


def write_lists(r, data: Path, rows: list) -> None:
    reports = data / 'screeners' / 'sip' / 'reports'
    reports.mkdir(parents=True, exist_ok=True)
    for name in ['sip_daytrade_short_top10.csv'] + [f'sip_daytrade_short_top10_{p}.csv' for p in ('pre', 'regular', 'post')]:
        x = r.random()
        if x < 0.5:
            pd.DataFrame(r.sample(rows, len(rows))).to_csv(reports / name, index=False)
        elif x < 0.55:
            (reports / name).write_text('')
        elif x < 0.6:
            (reports / name).write_text('Ticker,Short_Score\nABC,50,extra,cols\n')


def write_news(r, data: Path, day: datetime.date) -> None:
    bs = data / 'db' / 'news' / 'by_symbol'
    bs.mkdir(parents=True, exist_ok=True)
    for t in TICKERS:
        if r.random() < 0.3:
            items = []
            for k in range(r.randint(1, 3)):
                when = datetime.datetime(day.year, day.month, day.day, r.randint(8, 23), r.randint(0, 59), tzinfo=UTC)
                items.append({'id': f"{t}{k}", 'time': when.strftime('%Y-%m-%dT%H:%M:%SZ'), 'title': f"{t} story {k}",
                              'rating': r.choice(['explode', 'up_lot', 'down_lot', 'flat']), 'subjects': [t]})
            (bs / f'{t}.json').write_text(json.dumps({'items': items}))


def write_history(r, mode_dir: Path, day: datetime.date) -> None:
    """Earlier ledgers (long and short) and manual tickets with day trades, for the pattern day trader rule."""
    mode_dir.mkdir(parents=True, exist_ok=True)
    for back in range(1, 8):
        d = day - datetime.timedelta(days=back)
        for name in (f"{d:%Y-%m-%d}.jsonl", f"{d:%Y-%m-%d}_short.jsonl"):
            if r.random() < 0.5:
                continue
            lines = []
            for k in range(r.randint(0, 4)):
                t = r.choice(TICKERS[:3])
                for side in r.sample(['BUY', 'SELL', 'SHORT'], r.randint(1, 2)):
                    cid = f"h{back}{k}{side}"
                    lines.append(json.dumps({'time': f"{d}T10:00:00", 'event': 'placed',
                                             'intent': {'ticker': t, 'side': side, 'client_order_id': cid}}))
                    if r.random() < 0.8:
                        lines.append(json.dumps({'time': f"{d}T10:05:00", 'event': 'status', 'status': 'FILLED',
                                                 'client_order_id': cid}))
            if r.random() < 0.1:
                lines.append('{torn')
            (mode_dir / name).write_text('\n'.join(lines) + '\n')
    if r.random() < 0.5:
        (mode_dir / 'manual').mkdir(exist_ok=True)
        lines = []
        for k in range(r.randint(1, 5)):
            d = day - datetime.timedelta(days=r.randint(0, 6))
            for side in ('BUY', 'SELL'):
                cid = f"m{k}{side}"
                lines.append(json.dumps({'event': 'placed', 'intent': {'ticker': 'MAN', 'side': side, 'client_order_id': cid}}))
                lines.append(json.dumps({'event': 'status', 'status': 'FILLED', 'client_order_id': cid,
                                         'time': f"{d}T11:00:00"}))
        (mode_dir / 'manual' / 'manual.jsonl').write_text('\n'.join(lines) + '\n')


def steps_for(r: random.Random, day: datetime.date, rows: list) -> list:
    """One day of steps: price updates, cycles and flattens at increasing times."""
    out = []
    t = datetime.datetime.combine(day, datetime.time(4, r.randint(0, 30)))
    levels = {x['Ticker'].upper(): x['Short_Entry'] * r.uniform(0.97, 1.03) for x in rows}
    while t.hour < 20 and len(out) < 40:
        for k in levels:
            levels[k] *= r.uniform(0.95, 1.05)
        prices = {k: round(v, 2) for k, v in levels.items() if r.random() < 0.9}
        out.append({'op': 'update_prices', 'prices': prices, 'now': t.isoformat()})
        bars = {}
        for k, v in levels.items():
            x = r.random()
            bars[k] = round(v, 2) if x < 0.7 else 'nan' if x < 0.75 else None
        bars = {k: v for k, v in bars.items() if v is not None}
        kind = 'flatten' if (t.hour, t.minute) >= (19, 50) or r.random() < 0.05 else 'cycle'
        out.append({'op': kind, 'now': t.isoformat(), 'bars': bars, 'reason': r.choice(['end of day', 'scheduled'])})
        t += datetime.timedelta(minutes=r.choice([5, 5, 10, 30, 60]), seconds=r.choice([0, 2]))
    return out


def py_bars(bars: dict):
    def load(ticker):
        if ticker not in bars:
            return None
        v = bars[ticker]
        return pd.DataFrame({'Close': [float('nan') if v == 'nan' else v]})
    return load


def run_python(data: Path, mode: str, s, broker, kill, steps, extra_rows) -> list:
    tpaths = TradePaths(data, 'webull')
    out = []
    for st in steps:
        try:
            if st['op'] == 'update_prices':
                broker.update_prices(st['prices'], datetime.datetime.fromisoformat(st['now']))
                out.append({'ok': True, 'result': None})
                continue
            now = datetime.datetime.fromisoformat(st['now'])
            tr = ST.ShortTrader(mode, s, tpaths, broker, lambda now=now: now, kill=kill, bars_loader=py_bars(st['bars']),
                                extra_rows=extra_rows)
            res = tr.cycle() if st['op'] == 'cycle' else tr.flatten(st['reason'])
            out.append({'ok': True, 'result': res})
        except Exception as e:                  # noqa: BLE001
            out.append({'ok': False, 'error': repr(e)})
    return out


def files_of(root: Path) -> dict:
    out = {}
    for p in sorted(root.rglob('*')):
        if p.is_file() and not p.name.endswith('.lock'):
            out[str(p.relative_to(root))] = p.read_bytes()
    return out


class ShortTraderParity(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        if not os.access(BIN, os.X_OK):
            raise AssertionError(f"{BIN} is not built: cmake --build cpp/build --target osa_trader_rules")

    def test_short_trader(self):
        n = mism = 0
        report, kinds = [], {}
        saved = os.environ.pop('OSA_TRADING_DISABLED', None)
        try:
            with tempfile.TemporaryDirectory() as tmp:
                for trial in range(int(os.environ.get('SHORT_TRIALS', '60'))):
                    r = random.Random(trial)
                    day = datetime.date(2026, 11, r.choice([16, 17, 18, 19, 20, 21, 27]))
                    mode = r.choice(['paper', 'paper', 'live', 'virtual'])
                    s = TradeSettings()
                    s.allow_short = r.random() < 0.9
                    s.extended_hours = r.random() < 0.85
                    s.short_max_positions = r.choice([1, 2, 3, 5])
                    s.short_min_score = r.choice([40.0, 50.0, 0.0])
                    s.short_size_factor = r.choice([1.0, 0.5])
                    s.news_only_sessions = r.choice([[], [], ['post']])
                    if r.random() < 0.3:
                        s.order_cap_per_min, s.order_cap_per_10min = r.choice([(2, 5), (4, 0), (0, 6)])
                        s.virtual_order_cap_per_min, s.live_order_cap_per_min = 3, 3
                    china = r.random() < 0.1
                    s.china_timing_mode = china
                    s.china_timing_short = china and r.random() < 0.7
                    rows = list_rows(r, r.randint(1, 5), china)
                    extra = rows if china else []
                    base = Path(tmp) / f't{trial}'
                    src = base / 'src'
                    write_lists(r, src, rows)
                    write_news(r, src, day)
                    mode_rel = Path('trading') / 'webull' / mode
                    write_history(r, src / mode_rel, day)
                    if r.random() < 0.1:
                        (src / 'trading').mkdir(parents=True, exist_ok=True)
                        (src / 'trading' / r.choice([f'KILL_{mode}', 'KILL'])).write_text(
                            r.choice(['{"reason": "by hand", "time": "2026-11-16T09:00:00"}', 'not json']))
                    py_data, cpp_data = base / 'py', base / 'cpp'
                    shutil.copytree(src, py_data)
                    shutil.copytree(src, cpp_data)
                    kind = r.choice(['MARGIN'] * 6 + ['CASH', '', 'error'])
                    equity = r.choice([10000.0, 30000.0, 'error'])
                    fail_every = r.choice([0, 0, 0, 3, 7])
                    steps = steps_for(r, day, rows)
                    pyb = FakeMarginBroker(base / 'py_state.json', kind, equity, fail_every)
                    kill = risk.KillSwitch(py_data / 'trading' / f'KILL_{mode}', env={}, also=[py_data / 'trading' / 'KILL'])
                    want = run_python(py_data, mode, s, pyb, kill, steps, extra)
                    argv = [sys.executable, '-m', 'tests.fake_margin_broker', '--state', str(base / 'cpp_state.json'),
                            '--kind', kind, '--equity', str(equity), '--fail-every', str(fail_every)]
                    args = {'mode': mode, 'data_dir': str(cpp_data), 'mode_dir': str(cpp_data / mode_rel),
                            'settings': jsonable(dataclasses.asdict(s)),
                            'bridge': {'argv': argv, 'pythonpath': f"{HERE.parent}", 'timeout': 60},
                            'kill': {'path': str(cpp_data / 'trading' / f'KILL_{mode}'),
                                     'also': [str(cpp_data / 'trading' / 'KILL')], 'off': ''},
                            'ops': [dict(st, extra_rows=extra) for st in steps]}
                    got = run_cpp([('short_trader.run', args)])[0]
                    n += len(steps)
                    if not got['ok']:
                        mism += 1
                        report.append(f"trial {trial}: runner failed {got}")
                        continue
                    for i, (st, w, g) in enumerate(zip(steps, want, got['result'])):
                        tag = (st['op'] + ':' + (str(w.get('result') or '')[:18] if w['ok'] else 'error'))
                        kinds[tag] = kinds.get(tag, 0) + 1
                        same = w['ok'] == g['ok'] and (not w['ok'] or w['result'] == g['result'])
                        if not same:
                            mism += 1
                            if len(report) < 8:
                                report.append(f"trial {trial} step {i} {st['op']} {st['now']}:\n  py={w}\n  cpp={g}")
                    pf, cf = files_of(py_data), files_of(cpp_data)
                    for name in sorted(set(pf) | set(cf)):
                        n += 1
                        if pf.get(name) != cf.get(name):
                            mism += 1
                            if len(report) < 8:
                                report.append(f"trial {trial} file {name} differs:\n  py={(pf.get(name) or b'')[-600:]}\n"
                                              f"  cpp={(cf.get(name) or b'')[-600:]}")
                    if (base / 'py_state.json').read_bytes() != (base / 'cpp_state.json').read_bytes():
                        mism += 1
                        report.append(f"trial {trial}: broker state differs")
        finally:
            if saved is not None:
                os.environ['OSA_TRADING_DISABLED'] = saved
        top = dict(sorted(kinds.items(), key=lambda kv: -kv[1])[:14])
        print(f"\nshort trader parity: {n} checks, {mism} differences; {top}", file=sys.stderr)
        self.assertEqual(mism, 0, '\n'.join(report))


if __name__ == '__main__':
    unittest.main()
