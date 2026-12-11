# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Parity of the broker layer in C++ (cpp/osa_trader/broker.h; cpp/bin/osa_trader_rules) with the Python one
(osa_sip/broker/base.py BrokerError / DryRunBroker), and the bridge (osa_sip/broker/bridge.py) end to end:
python3 -m unittest tests.test_trader_broker_cpp (from python/osa_sip).

  dry run   the same random call sequences on the Python and the C++ dry run broker (separate state files): the same
            answers, the same errors (status, code, class) and byte-identical state files after every sequence
  bridge    the C++ BridgeBroker driving `python3 -m osa_sip.broker.bridge --mode dry_run` in a scratch OSA_DATA:
            the same answers as the Python dry run broker called directly (the protocol adds nothing and loses nothing)
Nothing touches a real broker account or $OSA_DATA.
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

from osa_sip.broker import planner  # noqa: E402
from osa_sip.broker.base import BrokerError, DryRunBroker  # noqa: E402
from tests.test_trader_plan_rules_cpp import BIN, jsonable, run_cpp  # noqa: E402
from tests.test_trader_risk_cpp import canon  # noqa: E402

TICKERS = ['ABC', 'XYZ', 'LOW']


def ops_for(r: random.Random) -> list:
    ops, cids = [], []
    for _ in range(r.randint(3, 30)):
        k = r.random()
        if k < 0.3:
            t = r.choice(TICKERS)
            row = {'Ticker': t, 'Sell_Target_1': r.choice([1.2, 5.5]), 'Sell_Target_2': 6.0, 'Stop_Exit': r.choice([0.8, 4.5])}
            day = datetime.date(2026, 11, 17)
            if r.random() < 0.5:
                intents = planner.exit_intents(t, r.randint(1, 50), row, r.choice(['split', 'target1']), day, r.randint(1, 3))
            else:
                intents = [planner.OrderIntent(t, 'b1', 'BUY', r.choice(['LIMIT', 'MARKET']), r.randint(1, 100),
                                               planner.client_order_id(day, t, f"b{r.randint(1, 3)}"),
                                               limit_price=r.choice([0.95, 5.2, 1.0]),
                                               session=r.choice(['CORE', 'ALL', 'NIGHT']))]
            orders = [i.to_webull() for i in intents]
            combo = intents[0].combo_id or None
            cids += [o['client_order_id'] for o in orders]
            ops.append(['place', {'orders': orders, 'combo_id': combo}])
        elif k < 0.45:
            ops.append(['update_prices', {'prices': {t: r.choice([None, 0, 0.9, 1.0, 5.0, 5.6, 4.4]) for t in r.sample(TICKERS, 2)},
                                          'now': r.choice(['2026-11-17T10:00:00', '2026-11-17T06:00:00', '2026-11-17T21:00:00',
                                                           '2026-11-27T13:30:00', '2026-11-17T03:59:00'])}])
        elif k < 0.6 and cids:
            ops.append(['order', {'client_order_id': r.choice(cids + ['nope'])}])
        elif k < 0.7 and cids:
            ops.append(['cancel', {'client_order_id': r.choice(cids + ['nope'])}])
        elif k < 0.8 and cids:
            ops.append(['replace', {'client_order_id': r.choice(cids + ['nope']), 'quantity': r.choice([None, 7, 3.9]),
                                    'limit_price': r.choice([None, 0.5, 2.345]), 'stop_price': r.choice([None, 0.12345, 9.0])}])
        elif k < 0.9:
            ops.append([r.choice(['positions', 'settled_cash', 'cash_balances', 'account_id']), {}])
        else:
            ops.append(['preview', {'orders': [{'client_order_id': 'p1'}], 'combo_id': None}])
    return ops


def run_python(broker, ops, bridge=False) -> list:
    out = []
    for name, args in ops:
        try:
            if name == 'update_prices':
                now = datetime.datetime.fromisoformat(args['now']) if args.get('now') else None
                broker.update_prices(args['prices'], now)
                res = None
            else:
                res = getattr(broker, name)(**args)
            out.append({'ok': True, 'result': jsonable(res)})
        except BrokerError as e:
            out.append({'ok': False, 'status': e.status, 'code': e.code, 'class': e.error_class})
        except Exception:                     # noqa: BLE001
            out.append({'ok': False, 'status': None, 'code': '', 'class': 'bridge' if bridge else 'python'})
    return out


def strip_msg(results: list) -> list:
    return [{k: v for k, v in r.items() if k != 'error'} for r in results]


class BrokerParity(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        if not os.access(BIN, os.X_OK):
            raise AssertionError(f"{BIN} is not built: cmake --build cpp/build --target osa_trader_rules")

    def test_dry_run(self):
        r = random.Random(1)
        mism = n = 0
        with tempfile.TemporaryDirectory() as tmp:
            for trial in range(300):
                ops = ops_for(r)
                pf, cf = Path(tmp) / f'py{trial}.json', Path(tmp) / f'cpp{trial}.json'
                want = run_python(DryRunBroker(5000.0, pf), ops)
                got = run_cpp([('broker.dryrun', {'cash': 5000.0, 'state_file': str(cf), 'ops': ops})])[0]
                n += len(ops) + 1
                if not got['ok']:
                    mism += 1
                    print('runner failed', got)
                    continue
                for i, (w, g) in enumerate(zip(want, strip_msg(got['result']))):
                    if canon(w) != canon(g):
                        mism += 1
                        if mism < 6:
                            print('dry run differs', trial, i, ops[i][0], w, g)
                if (pf.read_bytes() if pf.exists() else None) != (cf.read_bytes() if cf.exists() else None):
                    mism += 1
                    if mism < 6:
                        print('state file differs', trial, pf.read_text()[:300] if pf.exists() else None,
                              cf.read_text()[:300] if cf.exists() else None)
        print(f"\ndry run broker parity: {n} checks, {mism} differences", file=sys.stderr)
        self.assertEqual(mism, 0)

    @unittest.skip("the Python broker bridge (broker/bridge.py) is gone: osa_prod's C++ trader talks to Webull natively "
                   "(broker_webull.h); its unused BridgeBroker is the only remnant")
    def test_bridge(self):
        r = random.Random(2)
        mism = n = 0
        pythonpath = str(HERE.parent)
        with tempfile.TemporaryDirectory() as tmp:
            for trial in range(15):
                ops = ops_for(r)
                data = Path(tmp) / f'data{trial}'
                (data / 'trading').mkdir(parents=True)
                ref_dir = Path(tmp) / f'ref{trial}'
                want = run_python(DryRunBroker(10000.0, ref_dir / 'dry_run_orders_2026-11-17.json'), ops, bridge=True)
                argv = [sys.executable, '-m', 'osa_sip.broker.bridge', '--mode', 'dry_run', '--data', str(data), '--day', '2026-11-17']
                got = run_cpp([('broker.bridge', {'argv': argv, 'pythonpath': pythonpath, 'timeout': 60, 'ops': ops})])[0]
                n += len(ops)
                if not got['ok']:
                    mism += 1
                    print('bridge failed', got)
                    continue
                for i, (w, g) in enumerate(zip(want, strip_msg(got['result']))):
                    if canon(w) != canon(g):
                        mism += 1
                        if mism < 6:
                            print('bridge differs', trial, i, ops[i][0], w, g)
        print(f"\nbroker bridge: {n} calls, {mism} differences", file=sys.stderr)
        self.assertEqual(mism, 0)


if __name__ == '__main__':
    unittest.main()
