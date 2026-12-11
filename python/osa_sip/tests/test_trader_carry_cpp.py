# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Parity of the overnight carry and the overnight session hours in C++ (cpp/osa_trader/carry.h; cpp/bin/osa_trader_rules)
with the Python ones (osa_sip/broker/carry.py, night_hours.py), which stay the development versions and the reference:
python3 -m unittest tests.test_trader_carry_cpp (from python/osa_sip).

The carry snapshot runs on every real day ledger on this node (read only) and the risk test's random days; the carry
file and the holiday config are written in scratch folders (byte-identical files checked).
"""

from __future__ import annotations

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

from osa_sip.broker import carry, night_hours  # noqa: E402
from osa_sip.broker.ledger import Ledger  # noqa: E402
from osa_sip.broker.settings import TradePaths  # noqa: E402
from tests.test_trader_plan_rules_cpp import BIN, jsonable, run_cpp  # noqa: E402
from tests.test_trader_risk_cpp import canon, random_day, real_ledgers  # noqa: E402


def fold(recs):
    led = Ledger.__new__(Ledger)
    led.records, led._cache = recs, None
    return led._fold()


class CarryParity(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        if not os.access(BIN, os.X_OK):
            raise AssertionError(f"{BIN} is not built: cmake --build cpp/build --target osa_trader_rules")

    def test_carry_and_night(self):
        cs = []
        days = real_ledgers() + [random_day(seed) for seed in range(300)]
        r = random.Random(5)
        for recs in days:
            st = fold(recs)
            tickers = list(st.holdings)
            positions = r.choice([None, {}, {t: r.choice([0, 5, 12.5, None]) for t in tickers}])
            refs = r.choice([None, {t: r.choice([None, 1.25, 0]) for t in tickers}])
            cs.append(('carry.snapshot', lambda st=st, p=positions, f=refs: [carry.snapshot(st, p, f),
                                                                              carry.describe(carry.snapshot(st, p, f))],
                       {'records': recs, 'positions': positions, 'refs': refs}))
            cs.append(('carry.old_prefixes', lambda recs=recs: carry.old_prefixes(recs), {'records': recs}))
        recs = [{'event': 'carry_checked', 'prefix': p} for p in ('osa261116', 'osa261113', '', None, 'osa261116')]
        cs.append(('carry.old_prefixes', lambda: carry.old_prefixes(recs), {'records': recs}))
        hol = ['2026-11-27', '2026-12-25', '2027-01-01']
        t = datetime.datetime(2026, 11, 20, 0, 0)
        while t < datetime.datetime(2027, 1, 5):
            cs.append(('night_hours.evening_of', lambda t=t: str(night_hours.evening_of(t)), {'now': t.isoformat()}))
            for h in ([], hol):
                cs.append(('night_hours.in_night', lambda t=t, h=h: night_hours.in_night(t, h), {'now': t.isoformat(), 'holidays': h}))
            cs.append(('night_hours.night_ok', lambda t=t: night_hours.night_ok(t.date(), hol),
                       {'evening': t.date().isoformat(), 'holidays': hol}))
            t += datetime.timedelta(minutes=r.choice([17, 59, 121, 239]), seconds=r.choice([0, 30]))
        got = run_cpp([(fn, args) for fn, _, args in cs])
        n = mism = 0
        report = []
        for (fn, py, args), g in zip(cs, got):
            n += 1
            w = py()
            if not g['ok'] or canon(jsonable(w)) != canon(g['result']):
                mism += 1
                if len(report) < 8:
                    report.append(f"{fn}: py={json.dumps(jsonable(w))[:400]}\n  cpp={json.dumps(g)[:400]}")

        # files: carry write / read / previous_day, holidays_from, something_open
        with tempfile.TemporaryDirectory() as tmp:
            for trial in range(40):
                r = random.Random(trial)
                base = Path(tmp) / f't{trial}'
                for side in ('py', 'cpp'):
                    md = base / side / 'mode'
                    md.mkdir(parents=True)
                    for back in r.sample(range(1, 9), r.randint(0, 4)):
                        d = datetime.date(2026, 11, 17) - datetime.timedelta(days=back)
                        name = f"{d}.jsonl" if r.random() < 0.6 else f"carry_{d}.json"
                        (md / name).write_text('{}\n')
                    r.seed(trial)               # the same files on both sides
                st = fold(random_day(trial))
                snap = carry.snapshot(st, {}, {'ABC': 1.5})
                when = '2026-11-17T19:58:30'
                carry.write(base / 'py' / 'mode', datetime.date(2026, 11, 17), 'paper', 'after_flatten', snap, when)
                g = run_cpp([('carry.write', {'mode_dir': str(base / 'cpp' / 'mode'), 'day': '2026-11-17', 'mode': 'paper',
                                              'stage': 'after_flatten', 'snap': snap, 'when': when}),
                             ('carry.read', {'mode_dir': str(base / 'cpp' / 'mode'), 'day': '2026-11-17'}),
                             ('carry.previous_day', {'mode_dir': str(base / 'cpp' / 'mode'), 'day': '2026-11-17'})])
                n += 3
                pf = (base / 'py' / 'mode' / 'carry_2026-11-17.json').read_bytes()
                cf = (base / 'cpp' / 'mode' / 'carry_2026-11-17.json').read_bytes()
                if pf != cf:
                    mism += 1
                    report.append(f"carry file differs:\n{pf[:300]}\n{cf[:300]}")
                if canon(carry.read(base / 'py' / 'mode', datetime.date(2026, 11, 17))) != canon(g[1]['result']):
                    mism += 1
                    report.append('carry.read differs')
                pd_ = carry.previous_day(base / 'py' / 'mode', datetime.date(2026, 11, 17))
                if (str(pd_) if pd_ else None) != g[2]['result']:
                    mism += 1
                    report.append(f"previous_day py={pd_} cpp={g[2]}")
                # holidays_from: etc/ or old var/ config, broken, missing
                var = base / 'osa' / 'var'
                choice = r.choice(['etc', 'var', 'both', 'broken', 'none', 'nolist'])
                docs = {'etc': {'holidays': ['2026-11-26', '2026-12-25']}, 'var': {'holidays': ['2026-07-03']}}
                if choice in ('etc', 'both'):
                    (base / 'osa' / 'etc' / 'osa_sip_manager').mkdir(parents=True)
                    (base / 'osa' / 'etc' / 'osa_sip_manager' / 'config.json').write_text(json.dumps(docs['etc']))
                if choice in ('var', 'both', 'broken', 'nolist'):
                    (var / 'osa_sip_manager').mkdir(parents=True)
                    (var / 'osa_sip_manager' / 'config.json').write_text(
                        '{bad' if choice == 'broken' else json.dumps({'x': 1} if choice == 'nolist' else docs['var']))
                # something_open: a night ledger with a holding, a working order, or nothing
                tp = TradePaths(base / 'osa', 'webull')
                now = datetime.datetime(2026, 11, 17, r.choice([21, 2]), 5)
                ev = night_hours.evening_of(now)
                kind = r.choice(['held', 'working', 'flat', 'none', 'torn'])
                if kind != 'none':
                    f = tp.night_ledger_file('paper', ev)
                    f.parent.mkdir(parents=True, exist_ok=True)
                    lines = [{'time': '2026-11-16T21:00:00', 'event': 'placed', 'intent': {
                        'ticker': 'ABC', 'leg': 'n1', 'side': 'BUY', 'order_type': 'LIMIT', 'quantity': 10,
                        'client_order_id': 'n1', 'limit_price': 1.0, 'purpose': 'entry', 'session': 'NIGHT'}}]
                    if kind in ('held', 'flat'):
                        lines.append({'time': '2026-11-16T21:01:00', 'event': 'status', 'client_order_id': 'n1',
                                      'status': 'FILLED', 'filled_qty': 10, 'filled_price': 1.0})
                    if kind == 'flat':
                        lines.append({'time': '2026-11-16T21:02:00', 'event': 'placed', 'intent': {
                            'ticker': 'ABC', 'leg': 'n2', 'side': 'SELL', 'order_type': 'LIMIT', 'quantity': 10,
                            'client_order_id': 'n2', 'limit_price': 1.1, 'purpose': 'exit', 'session': 'NIGHT'}})
                        lines.append({'time': '2026-11-16T21:03:00', 'event': 'status', 'client_order_id': 'n2',
                                      'status': 'FILLED', 'filled_qty': 10, 'filled_price': 1.1})
                    f.write_text('\n'.join(json.dumps(x) for x in lines) + ('\n{torn' if kind == 'torn' else '\n'))
                g = run_cpp([('night_hours.holidays_from', {'var_dir': str(var)}),
                             ('night_hours.something_open', {'mode_dir': str(tp.mode_dir('paper')), 'now': now.isoformat()})])
                n += 2
                if night_hours.holidays_from(var) != g[0]['result']:
                    mism += 1
                    report.append(f"holidays_from {choice}: py={night_hours.holidays_from(var)} cpp={g[0]}")
                if night_hours.something_open(tp, 'paper', now) != g[1]['result']:
                    mism += 1
                    report.append(f"something_open {kind}: py={night_hours.something_open(tp, 'paper', now)} cpp={g[1]}")
        print(f"\ncarry + night hours parity: {len(days)} day ledgers, {n} checks, {mism} differences", file=sys.stderr)
        self.assertEqual(mism, 0, '\n'.join(report))


if __name__ == '__main__':
    unittest.main()
