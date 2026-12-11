# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Parity of the order guard and the tradability cache in C++ (cpp/osa_trader/order_guard.h; cpp/bin/osa_trader_rules)
with the Python ones (osa_sip/broker/order_guard.py, tradable.py), which stay the development versions and the
reference: python3 -m unittest tests.test_trader_order_guard_cpp (from python/osa_sip).

The order-rate counter is checked twice: the same admit sequence on two scratch folders (one per language) must
give the same answers and byte-identical order_rate.json files, and each language must read the other's file.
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

from osa_sip.broker import order_guard, tradable  # noqa: E402
from osa_sip.broker.settings import TradeSettings  # noqa: E402
from tests.test_trader_plan_rules_cpp import BIN, jsonable, run_cpp  # noqa: E402
from tests.test_trader_risk_cpp import canon  # noqa: E402

MODES = ('paper', 'live', 'virtual', 'dry_run', 'live_preview')


class FakeBroker:
    def __init__(self, held, working, fail=None):
        self.held, self.working, self.fail = held, working, fail

    def positions(self):
        if self.fail:
            raise RuntimeError(self.fail)
        return self.held

    def open_order_details(self):
        return {f'c{i}': {'side': 'BUY', 'symbol': t} for i, t in enumerate(self.working)}


def settings_for(r: random.Random) -> TradeSettings:
    s = TradeSettings()
    for k in ('order_cap_per_min', 'order_cap_per_10min', 'live_order_cap_per_min', 'live_order_cap_per_10min',
              'virtual_order_cap_per_min', 'virtual_order_cap_per_10min', 'max_broker_positions',
              'live_max_broker_positions', 'max_entry_buys_per_ticker', 'max_open_positions', 'position_slots_max',
              'news_slots', 'news_max_open_positions'):
        if hasattr(s, k):
            setattr(s, k, r.choice([0, 1, 2, 3, 5, 30]))
    s.dynamic_positions = r.choice([True, False])
    s.news_book = r.choice([True, False])
    return s


class OrderGuardParity(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        if not os.access(BIN, os.X_OK):
            raise AssertionError(f"{BIN} is not built: cmake --build cpp/build --target osa_trader_rules")

    def compare(self, cs):
        got = run_cpp([(fn, args) for fn, _, args in cs])
        mism, report = 0, []
        for (fn, py, args), g in zip(cs, got):
            try:
                w, err = py(), None
            except Exception as e:
                w, err = None, e
            bad = (g['ok'] if err is not None else (not g['ok'] or canon(w) != canon(g['result'])))
            if bad:
                mism += 1
                if len(report) < 10:
                    report.append(f"{fn}: py={'raise ' + repr(err) if err else canon(w)[:400]} cpp={json.dumps(g)[:400]} "
                                  f"args={json.dumps(jsonable({k: v for k, v in args.items() if k != 'settings'}))[:300]}")
        return len(cs), mism, report

    def test_pure(self):
        cs = []
        for seed in range(800):
            r = random.Random(seed)
            s = settings_for(r)
            sd = jsonable(dataclasses.asdict(s))
            for mode in MODES:
                cs.append(('order_guard.caps', lambda s=s, mode=mode: list(order_guard.caps(s, mode)), {'settings': sd, 'mode': mode}))
                cs.append(('order_guard.position_cap', lambda s=s, mode=mode: order_guard.position_cap(s, mode),
                           {'settings': sd, 'mode': mode}))
            tks = ['AAA', 'BBB', 'CCC', 'DDD', 'EEE', 'FFF']
            ledger_open = [{'ticker': r.choice(tks), 'side': r.choice(['BUY', 'buy', 'SELL', None]),
                            'purpose': r.choice(['entry', 'exit'])} for _ in range(r.randint(0, 6))]
            for o in ledger_open:
                if r.random() < 0.2:
                    del o['purpose']
            buys = {t: r.randint(1, 3) for t in r.sample(tks, r.randint(0, 3))}
            held = {t: r.choice([0, 5, 100, None]) for t in r.sample(tks, r.randint(0, 5))}
            working = r.sample(tks, r.randint(0, 3))
            fail = r.choice([None, None, None, 'timeout'])
            mode = r.choice(MODES)
            for t, n in list(buys.items())[:1]:
                cs.append(('order_guard.entry_buys_refusal', lambda s=s, t=t, n=n, lo=ledger_open: order_guard.entry_buys_refusal(s, t, n, lo),
                           {'settings': sd, 'ticker': t, 'n': n, 'ledger_open': ledger_open}))
            for per_ticker in (True, False):
                cs.append(('order_guard.check_buys',
                           lambda s=s, mode=mode, buys=buys, lo=ledger_open, held=held, w=working, fail=fail, pt=per_ticker:
                           list(order_guard.check_buys(FakeBroker(held, w, fail), s, mode, buys, lo, None, pt)),
                           {'settings': sd, 'mode': mode, 'buys': [[t, n] for t, n in buys.items()], 'ledger_open': ledger_open,
                            'held': held, 'broker_working': working, 'per_ticker': per_ticker,
                            'positions_error': fail or ''}))
        for st in ('OC', 'oc ', 'CO', 'NT', '', None, 'XX', ' nt'):
            cs.append(('tradable.classify', lambda st=st: tradable.classify(st), {'status': st or ''}))
        for m in MODES + ('', 'Live'):
            cs.append(('tradable.strict', lambda m=m: tradable.strict(m), {'mode': m}))
        n, mism, report = self.compare(cs)
        print(f"\norder guard parity: {n} calls, {mism} differences", file=sys.stderr)
        self.assertEqual(mism, 0, '\n'.join(report))

    def test_order_rate_files(self):
        r = random.Random(3)
        with tempfile.TemporaryDirectory() as tmp:
            total = mism = 0
            for trial in range(30):
                s = settings_for(r)
                s.order_cap_per_min, s.order_cap_per_10min = r.choice([(3, 5), (2, 0), (0, 4), (1, 1)])
                sd = jsonable(dataclasses.asdict(s))
                a, b = Path(tmp) / f'py{trial}', Path(tmp) / f'cpp{trial}'
                t0 = 1.79e9 + trial * 1000
                seq = []
                t = t0
                for _ in range(25):
                    t += r.choice([0.5, 3, 20, 61, 300])
                    seq.append((t, r.choice(['place', 'replace', 'cancel']), r.choice([1, 2, 0]), r.choice([False, True])))
                if r.random() < 0.3:                  # a stale / junk file first (the same in both folders)
                    pre = r.choice(['{"times": [[1, "place"]]}', 'junk', '[]',
                                    json.dumps({'times': [[t0 + 5000, 'place'], [t0 - 50, 'cancel']]})])
                    for d in (a, b):
                        d.mkdir(parents=True)
                        (d / 'order_rate.json').write_text(pre)
                py_out = []
                for t, kind, n, red in seq:
                    rate = order_guard.OrderRate(a, s, 'paper', clock=lambda t=t: t)
                    py_out.append([rate.admit(kind, n, red), rate.counts()])
                cpp_out = run_cpp([('order_guard.admit', {'folder': str(b), 'settings': sd, 'mode': 'paper', 'epoch': t,
                                                          'kind': kind, 'n': n, 'reducing': red}) for t, kind, n, red in seq])
                for i, (p, c) in enumerate(zip(py_out, cpp_out)):
                    total += 1
                    if not c['ok'] or canon(p) != canon(c['result']):
                        mism += 1
                        print('admit differs:', trial, i, seq[i], p, c)
                fa, fb = a / 'order_rate.json', b / 'order_rate.json'
                total += 1
                if fa.exists() != fb.exists() or (fa.exists() and fa.read_bytes() != fb.read_bytes()):
                    mism += 1
                    print('file differs:', fa.read_text()[:200] if fa.exists() else None, fb.read_text()[:200] if fb.exists() else None)
                if fb.exists():                       # Python reads the C++ file
                    rate = order_guard.OrderRate(b, s, 'paper', clock=lambda: seq[-1][0])
                    total += 1
                    if rate.counts() != order_guard.OrderRate(a, s, 'paper', clock=lambda: seq[-1][0]).counts():
                        mism += 1
            # the tradability cache: a Python file read by C++
            day = datetime.date(2026, 11, 17)
            d = Path(tmp) / 'mode'
            tradable.save(d, day, {'ABC': 'OC', 'XYZ': 'CO'}, {'QQ': [2, datetime.datetime(2026, 11, 17, 9, 30)]})
            got = run_cpp([('tradable.load', {'dir': str(d), 'day': '2026-11-17'})])[0]
            st, tr = tradable.load(d, day)
            total += 1
            want = [st, {k: [n, at.isoformat(timespec='seconds')] for k, (n, at) in tr.items()}]
            if not got['ok'] or canon(want) != canon(got['result']):
                mism += 1
                print('tradable cache:', want, got)
            print(f"\norder rate files: {total} checks, {mism} differences", file=sys.stderr)
            self.assertEqual(mism, 0)


if __name__ == '__main__':
    unittest.main()
