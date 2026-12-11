# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The TAM / FAM manual trader (DEV twin of osa_prod c85cc8f): automate/osa_hold_manual.py writes the owner's tickets
(the model book's plan shape, "manual": true, a fixed share count) to <core root>/trading/hold_manual_<model>.json;
a dev core's hold trader (broker/hold.py) adopts them beside its plans without the plan-count limit, buys the
ticket's own shares at its limit, holds with no stop and no target, and sells everything on a manual sell. Main
never reads manual tickets.
Offline: python3 -m unittest tests.test_hold_manual (from python/osa_sip)
"""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

from osa_sip.broker import hold  # noqa: E402
from test_hold_trader import IDEAL, MON, TUE, Case, at, flat, plan  # noqa: E402

SCRIPT = HERE.parents[2] / 'automate' / 'osa_hold_manual.py'


def ticket(ticker='MAN', shares=30, limit=50.0, stop=0.0, targets=(), closed=None, status='WAITING'):
    """A ticket as osa_hold_manual.py buy writes it."""
    issued = at(MON, '08:00')
    return {'id': f"manual-tam-{ticker}-{issued:%Y%m%d%H%M%S}", 'product': ticker, 'issued': issued.isoformat(),
            'manual': True, 'shares': shares, 'entry_low': limit, 'entry_high': limit, 'entry_weight': 1.0,
            'entry_by': at(TUE, '16:00').isoformat(), 'stop': stop,
            'targets': [{'label': f"Sell {i + 1}", 'price': p, 'part': 1.0} for i, p in enumerate(targets)],
            'max_hold': '2099-12-31T16:00:00-05:00', 'status': status, 'reasons': ['owner: manual buy'],
            'closed': closed, 'close_reason': 'owner: manual sell' if closed else ''}


class ManualTickets(Case):
    def setUp(self):
        super().setUp()
        self.paths = hold.HoldPaths(self.root, self.model, 'virtual', production=False)
        self.settings = hold.HoldSettings(start_day=MON.isoformat(), virtual=IDEAL, max_open_plans=1,
                                          virtual_cash=50000.0, max_exposure=50000.0)

    def write(self, *tickets, paths=None):
        p = (paths or self.paths).manual
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({'tickets': list(tickets)}))

    def test_adopted_past_the_plan_cap_own_shares_buy_and_hold_then_manual_sell(self):
        model = plan('ABC', issued=at(MON, '03:00'))
        self.plans = [model]
        tk = ticket()
        self.write(tk)
        self.add_bars('ABC', flat(MON, 49.5))
        self.add_bars('MAN', flat(MON, 49.5))
        self.add_bars('MAN', flat(TUE, 30.0))           # far under any stop a plan would have: no stop, still held
        t = self.trader()
        self.run_at(at(MON, '09:35', 20), t)
        pos = t.book['positions'][tk['id']]
        self.assertTrue(pos['manual'])
        self.assertIn(model['id'], t.book['positions'])  # the model plan used the one plan slot
        (o,) = pos['orders'].values()
        self.assertEqual((o['side'], o['qty'], o['limit']), ('BUY', 30, 49.99))     # its own 30 shares
        self.run_at(at(MON, '10:00', 20), t)
        self.assertEqual((pos['status'], pos['shares']), ('open', 30))
        self.assertFalse([x for x in pos['orders'].values() if x['side'] == 'SELL' and x['status'] in hold.WORKING])
        self.run_at(at(TUE, '09:40', 10), t, 'stops')
        self.run_at(at(TUE, '10:00', 20), t)
        self.assertEqual(t.book['positions'][tk['id']]['shares'], 30)
        self.write(ticket(closed=at(TUE, '10:10').isoformat(), status='SOLD'))      # osa_hold_manual.py sell
        self.run_at(at(TUE, '10:15', 20), t)
        self.run_at(at(TUE, '10:30', 20), t)
        self.assertNotIn(tk['id'], t.book['positions'])
        closed = [c for c in t.book['closed'] if c['plan_id'] == tk['id']]
        self.assertEqual(closed[0]['close_reason'], 'owner: manual sell')

    def test_main_never_reads_manual_tickets(self):
        main = hold.HoldPaths(self.root, self.model, 'virtual', production=True)
        self.write(ticket(), paths=main)
        self.paths = main
        self.add_bars('MAN', flat(MON, 49.5))
        t = self.trader()
        self.run_at(at(MON, '09:35', 20), t)
        self.assertEqual(t.book['positions'], {})

    def test_bad_manual_file_is_no_tickets(self):
        self.paths.manual.parent.mkdir(parents=True, exist_ok=True)
        self.paths.manual.write_text('{not json')
        self.assertEqual(hold.load_manual(self.paths.manual), [])
        self.assertEqual(hold.load_manual(self.root / 'missing.json'), [])


class ManualScript(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data = Path(self.tmp.name)
        (self.data / 'cores' / 'hold' / 'tam' / 'mine').mkdir(parents=True)
        self.env = {**os.environ, 'OSA_DATA': str(self.data), 'OSAdata': str(self.data),
                    'OSA_DEV_DATA': str(self.data)}             # DEV's hold cores: <data>/cores/hold here

    def tearDown(self):
        self.tmp.cleanup()

    def run_script(self, *args):
        return subprocess.run([sys.executable, str(SCRIPT), *args], env=self.env, capture_output=True, text=True)

    def tickets(self):
        p = self.data / 'cores' / 'hold' / 'tam' / 'mine' / 'trading' / 'hold_manual_tam.json'
        return json.loads(p.read_text())['tickets']

    def test_buy_list_cancel_sell_and_refusals(self):
        r = self.run_script('buy', 'tam', 'mine', 'abc', '10', '20.5', '--target', '25', '--target', '23')
        self.assertEqual(r.returncode, 0, r.stderr)
        (t,) = self.tickets()
        self.assertEqual((t['product'], t['shares'], t['entry_high'], t['stop'], t['manual']),
                         ('ABC', 10, 20.5, 0.0, True))
        self.assertEqual([x['price'] for x in t['targets']], [23.0, 25.0])
        self.assertIn('already has an open manual ticket', self.run_script('buy', 'tam', 'mine', 'ABC', '5', '20').stderr)
        self.assertIn('not main', self.run_script('buy', 'tam', 'main', 'ABC', '5', '20').stderr)
        self.assertIn('stop must be under', self.run_script('buy', 'tam', 'mine', 'XYZ', '5', '20', '--stop', '21').stderr)
        self.assertEqual(self.run_script('cancel', 'tam', 'mine', 'ABC').returncode, 0)
        self.assertEqual(self.tickets()[0]['status'], 'CANCELLED')
        self.assertEqual(self.run_script('buy', 'tam', 'mine', 'ABC', '5', '20').returncode, 0)
        self.assertEqual(self.run_script('sell', 'tam', 'mine', 'ABC').returncode, 0)
        self.assertEqual([x['status'] for x in self.tickets()], ['CANCELLED', 'SOLD'])
        self.assertIn('no open manual ticket', self.run_script('sell', 'tam', 'mine', 'ABC').stderr)
        st = json.loads(self.run_script('status', 'tam', 'mine').stdout)
        self.assertEqual((st['model'], st['core'], len(st['tickets']), st['positions']), ('tam', 'mine', 2, []))


if __name__ == '__main__':
    unittest.main()
