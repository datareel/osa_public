# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
osa_trade_status, the Python DEV twin of osa_prod's cpp/osa_ops/osa_trade_status.cpp (osa_sip/trade_status.py): the
formatting and grouping helpers, and a small data root (a SIP core with a round trip and a held position, a TAM
core, a stopped manager). The full fixture test is automate/tests/run_osa_trade_status_tests.sh (the same
expectations as osa_prod's). Offline: python3 -m unittest tests.test_trade_status (python/osa_sip).
"""

import contextlib
import io
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

os.environ['TZ'] = 'America/New_York'
time.tzset()

from osa_sip import trade_status as T  # noqa: E402

DAY = '2026-12-02'


def write(path, text):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def jl(*records):
    return ''.join(json.dumps(r) + '\n' for r in records)


def placed(t, ticker, side, q, cid, px, purpose='entry'):
    return {'time': t, 'event': 'placed', 'order_id': 'X' + cid,
            'intent': {'ticker': ticker, 'side': side, 'order_type': 'LIMIT', 'quantity': q, 'client_order_id': cid,
                       'limit_price': px, 'stop_price': None, 'purpose': purpose}}


def filled(t, ticker, cid, q, px):
    return {'time': t, 'event': 'status', 'client_order_id': cid, 'ticker': ticker, 'status': 'FILLED',
            'filled_qty': q, 'filled_price': px}


class Helpers(unittest.TestCase):
    def test_money_and_prices(self):
        self.assertEqual(T.money(1055.855), '+$1,055.86')
        self.assertEqual(T.money(-200), '-$200.00')
        self.assertEqual(T.money(0.004), '$0.00')
        self.assertEqual(T.dollars(1234567.891), '$1,234,567.89')
        self.assertEqual(T.price(0.5), '0.5000')
        self.assertEqual(T.price(58.4), '58.40')
        self.assertEqual(T.qty(500.0), '500')
        self.assertEqual(T.qty(10.5), '10.5')

    def test_reason_key_groups_numbers_and_parentheses(self):
        a = T.reason_key('list runner (+14%): no break of the session high 6.44')
        b = T.reason_key('list runner (+150%): no break of the session high 3')
        self.assertEqual(a, 'list runner: no break of the session high')
        self.assertEqual(a, b)
        self.assertEqual(T.reason_key('step2 score 40 < 50: align -10'), 'step2 score: align')
        self.assertEqual(T.reason_key('42'), '42')

    def test_reasons_top_most_common_then_by_text(self):
        r = T.Reasons()
        for tk, why in (('B', 'zeta 1'), ('A', 'alpha 2'), ('C', 'zeta 3'), ('D', 'beta')):
            r.add(tk, why)
        self.assertEqual(r.top(3), [('zeta', 2), ('alpha', 1), ('beta', 1)])
        self.assertEqual(r.example['alpha'], 'A: alpha 2')

    def test_clock_helpers(self):
        self.assertEqual(T.ago(45), '45 s ago')
        self.assertEqual(T.ago(600), '10 min ago')
        self.assertEqual(T.ago(3 * 86400), '3 days ago')
        self.assertEqual(T.stamp_time('trade_plan_20261202_085119'), '08:51')
        self.assertEqual(T.Et(T.parse_now('2026-12-02T08:40')).iso, '2026-12-02T08:40:00')
        self.assertIsNone(T.parse_now('bad'))
        self.assertEqual(T.run_summary('INFO data_feeds: paid | no new entries | x'), 'no new entries; x')


class Report(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        D = self.D = self.tmp.name
        now = T.parse_now(DAY + 'T08:40')
        state = {'pid': os.getpid(), 'now': now, 'last_start': {'cycle': now - 60},
                 'last': {'kind': 'cycle', 'start': now - 60, 'rc': 0, 'result': 'ok', 'summary': 'no new entries'}}
        write(D + '/trading/webull/paper/' + DAY + '.jsonl', jl({'time': DAY + 'T08:35:00', 'event': 'cycle_ok'}))
        write(D + '/var/osa_sip_trader_manager/paper/state.json', json.dumps(state))
        write(D + '/cores/registry.json', json.dumps({'cores': {'public': {}, 'personal': {}, 'stale': {}},
                                                      'production': 'public'}))
        for name in ('personal', 'stale'):
            write(D + '/cores/%s/core.json' % name, json.dumps({'run_mode': 'virtual'}))
        write(D + '/cores/personal/trading/webull/virtual/' + DAY + '.jsonl', jl(
            placed(DAY + 'T05:35:00', 'TWG', 'BUY', 500, 'b1', 2.74), filled(DAY + 'T05:45:00', 'TWG', 'b1', 500, 2.74),
            placed(DAY + 'T07:00:00', 'TWG', 'SELL', 500, 'x1', 3.24, 'exit'), filled(DAY + 'T07:01:00', 'TWG', 'x1', 500, 3.24),
            placed(DAY + 'T08:00:00', 'JEM', 'BUY', 10, 'b2', 23.0), filled(DAY + 'T08:01:00', 'JEM', 'b2', 10, 23.0),
            {'time': DAY + 'T08:39:00', 'event': 'cycle_ok'}, {'time': DAY + 'T09:00:00', 'event': 'error', 'message': 'later'}))
        write(D + '/cores/personal/var/osa_sip_trader_manager/virtual/state.json', json.dumps(state))
        write(D + '/screeners/sip/quotes/' + DAY + '.csv', 'Time,Ticker,Price,Volume\n' + DAY + 'T08:30:00,JEM,24.5,1\n')
        stale = dict(state, pid=0, last_start={'cycle': now - 7200}, last=dict(state['last'], start=now - 7200))
        write(D + '/cores/stale/var/osa_sip_trader_manager/virtual/state.json', json.dumps(stale))
        write(D + '/etc/osa_hold_manager/tam.json', json.dumps({'cores': ['personal'], 'trader_mode': 'virtual'}))
        write(D + '/var/osa_hold_manager/tam/state.json', json.dumps({'pid': os.getpid(), 'now': now}))
        write(D + '/cores/hold/tam/personal/trading/webull/virtual/account.json', json.dumps(
            {'cash': 40000.0, 'start_cash': 50000.0, 'last': {'WMT': 130.0}, 'positions': {'WMT': {'shares': 20, 'cost': 2400.0}}}))
        self.env = {k: os.environ.pop(k) for k in ('OSAetc', 'OSAvar') if k in os.environ}

    def tearDown(self):
        os.environ.update(self.env)
        self.tmp.cleanup()

    def run_ts(self, *args):
        out = []
        with contextlib.redirect_stderr(io.StringIO()):
            rc = T.run(['--data', self.D, '--now', DAY + 'T08:40'] + list(args), out)
        return rc, ''.join(out)

    def test_everything(self):
        rc, text = self.run_ts()
        self.assertEqual(rc, 1)
        self.assertIn('  ! SIP stale: manager not running\n', text)
        self.assertIn('  ! SIP stale: last cycle 06:40 (2 h ago)\n', text)
        self.assertNotIn('later', text)                       # after --now
        self.assertIn('* personal: +$265.00 on JEM, TWG. bought 500 TWG at $2.74 (05:45), sold 500 TWG at $3.24 '
                      '(07:01), bought 10 JEM at $23.00 (08:01). Holding 10 JEM.\n', text)
        self.assertIn('    JEM        10 sh  avg 23.00     last 24.50     open +$15.00\n', text)
        self.assertIn('* personal: equity $42,600.00 (-$7,400.00 since the start), 1 open position (open +$200.00); '
                      'no fills today.\n', text)
        self.assertIn('\n---------------- SIP cores ----------------\n== PROD  [paper, webull] ==\n', text)
        self.assertTrue(text.endswith('else the last SIP quote, else cost.\n'))

    def test_filters_and_options(self):
        rc, text = self.run_ts('--core', 'personal', '--brief')
        self.assertEqual(rc, 0)
        self.assertIn('All 1 SIP core is cycling with no errors; the TAM/FAM managers are running with no failed runs.', text)
        self.assertNotIn('---------------- SIP cores', text)
        rc, text = self.run_ts('--day', '2026-12-01')
        self.assertEqual((rc, 'Past day: the health checks are skipped.' in text), (0, True))
        self.assertEqual(self.run_ts('--model', 'xyz')[0], 64)
        self.assertEqual(self.run_ts('--core', 'nosuch')[0], 64)
        self.assertEqual(self.run_ts('--bogus')[0], 64)

    def test_night_order_then_fill(self):
        # the night ledger's records keep their file order in front of the day's: the order is folded before its
        # fill, so it is filled (not working) and the night position is held
        write(self.D + '/cores/personal/trading/webull/virtual/night/2026-12-01.jsonl', jl(
            placed('2026-12-01T20:30:00', 'NITE', 'BUY', 100, 'n1', 4.10), filled('2026-12-01T20:35:00', 'NITE', 'n1', 100, 4.10)))
        rc, text = self.run_ts('--core', 'personal', '--model', 'sip')
        self.assertEqual(rc, 0)
        self.assertNotIn('working: BUY 100 NITE', text)
        self.assertIn('bought 100 NITE at $4.10 (20:35)', text)
        self.assertIn('Holding 100 NITE, 10 JEM.', text)
        self.assertIn('    NITE      100 sh  avg 4.10 ', text)


    def test_without_data_devs_cores_and_hold_lists(self):
        """12/04/2026: no --data: the dev cores are DEV's ($OSA_DEV_DATA/cores/registry.json, its hold lists), PROD
        stays the main root's; production's cores/ and etc/osa_hold_manager are not listed."""
        dev = self.D + '/dev'
        write(dev + '/cores/registry.json', json.dumps({'cores': {'public': {}, 'devonly': {}}, 'production': 'public'}))
        write(dev + '/cores/devonly/core.json', json.dumps({'run_mode': 'virtual'}))
        write(dev + '/cores/devonly/trading/webull/virtual/' + DAY + '.jsonl', jl(
            {'time': DAY + 'T08:39:00', 'event': 'cycle_ok'}))
        write(dev + '/etc/osa_hold_manager/tam.json', json.dumps({'cores': ['devhold'], 'trader_mode': 'virtual'}))
        write(dev + '/cores/hold/tam/devhold/trading/webull/virtual/account.json', json.dumps(
            {'cash': 1000.0, 'start_cash': 1000.0, 'positions': {}}))
        # DEV's hold manager state ($OSA_DEV_DATA/var/osa_hold_manager, 12/04/2026); the main root's has no "next"
        write(dev + '/var/osa_hold_manager/tam/state.json', json.dumps(
            {'pid': os.getpid(), 'now': T.parse_now(DAY + 'T08:40'), 'next': {'kind': 'stops', 'at': '09:35'}}))
        old = {k: os.environ.get(k) for k in ('OSA_DATA', 'OSA_DEV_DATA')}
        os.environ.update(OSA_DATA=self.D, OSA_DEV_DATA=dev)
        try:
            out = []
            with contextlib.redirect_stderr(io.StringIO()):
                T.run(['--now', DAY + 'T08:40'], out)
            text = ''.join(out)
        finally:
            for k, v in old.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
        self.assertIn('== PROD  [paper, webull] ==', text)
        self.assertIn('* devonly:', text)
        self.assertIn('* devhold: equity $1,000.00', text)
        self.assertNotIn('personal', text)
        self.assertNotIn('stale', text)
        self.assertIn('next stops at 09:35', text)              # DEV's hold manager state
        self.assertIn('* personal:', self.run_ts()[1])        # --data: the folder's own cores (the C++'s)
        self.assertNotIn('next stops at 09:35', self.run_ts()[1])   # --data: the folder's own var (the C++'s)


if __name__ == '__main__':
    unittest.main()
