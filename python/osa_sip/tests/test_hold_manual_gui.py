# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The TAM / FAM manual trade window (osa_sip/hold_manual_gui.py; DEV twin of osa_prod 7e237e6's C++
osa_hold_manual_trade): the ticket checks, the estimate, the positions / tickets rows and the commands it hands to
automate/osa_hold_manual.py. The window test needs an X display (skipped without DISPLAY); it never runs the script.
Offline: python3 -m unittest tests.test_hold_manual_gui (from python/osa_sip)
"""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from osa_sip import hold_manual_gui as G  # noqa: E402

VIEW = {'model': 'tam', 'core': 'mine', 'time': '2026-12-01T10:15:00-05:00', 'cash': 48000.0, 'start_cash': 50000.0,
        'positions': [{'ticker': 'ABC', 'shares': 10, 'cost': 200.0, 'status': 'open', 'manual': True},
                      {'ticker': 'XYZ', 'shares': 0, 'cost': 0.0, 'status': 'waiting', 'manual': False}],
        'tickets': [{'product': 'ABC', 'shares': 10, 'entry_high': 20.0, 'stop': 0.0, 'targets': [],
                     'entry_by': '2026-12-08T16:00:00-05:00', 'status': 'WAITING', 'closed': None},
                    {'product': 'DEF', 'shares': 5, 'entry_high': 9.5, 'stop': 9.0,
                     'targets': [{'price': 11.0}, {'price': 12.5}], 'entry_by': '2026-12-08T16:00:00-05:00',
                     'status': 'SOLD', 'closed': '2026-12-02T11:30:00-05:00'}]}


class Helpers(unittest.TestCase):
    def test_buy_order_arguments_and_confirm_text(self):
        args, desc = G.buy_order('tam', 'mine', ' abc ', 10, '20.5', '19', '23, 25', 3)
        self.assertEqual(args, ['buy', 'tam', 'mine', 'ABC', '10', '20.5000', '--days', '3', '--stop', '19.0000',
                                '--target', '23.0000', '--target', '25.0000'])
        self.assertEqual(desc, 'Buy 10 ABC at 20.50 (205.00) in the tam mine virtual account, stop 19.00, targets '
                               '23.00, 25.00?')
        self.assertTrue(G.buy_order('fam', 'mine', 'abc', 1, '20')[1].endswith('(buy and hold)?'))

    def test_buy_order_refusals(self):
        for bad, why in ((('', 'ABC', 1, '20'), 'Pick a core'), (('mine', 'ABC', 0, '20'), 'Shares'),
                         (('mine', 'ABC', 1, 'x'), 'limit price'), (('mine', 'ABC', 1, '20', '21'), 'stop'),
                         (('mine', 'ABC', 1, '20', '', '19'), 'target')):
            with self.subTest(why=why), self.assertRaisesRegex(ValueError, why):
                G.buy_order('tam', *bad)

    def test_estimate(self):
        self.assertEqual(G.estimate(10, ''), 'Enter a limit price')
        self.assertEqual(G.estimate(10, '20'), 'Estimated cost 200.00   (buy and hold)')
        self.assertEqual(G.estimate(10, '20', '18'), 'Estimated cost 200.00   risk to the stop 20.00')

    def test_rows_account_and_json(self):
        self.assertEqual(G.position_rows(VIEW, {'ABC': 22.0}),
                         [('ABC', '10', '200.00', '20.00', '22.00', '+20.00', 'manual'),
                          ('XYZ', 'waiting', '0.00', '', '', '', 'plan')])
        self.assertEqual(G.ticket_rows(VIEW),
                         [('ABC', '10', '20.00', 'none', 'none (hold)', '2026-12-08', 'WAITING'),
                          ('DEF', '5', '9.50', '9.00', '11.00, 12.50', '2026-12-08', 'SOLD 12-02 11:30')])
        self.assertEqual(G.account_line('tam', 'mine', VIEW),
                         'TAM mine  virtual account: cash 48,000.00   positions at cost 200.00')
        self.assertIn('no account yet', G.account_line('fam', 'x', {}))
        self.assertEqual(G.json_of('warning\n{"last": 1.5}'), {'last': 1.5})
        self.assertIsNone(G.json_of('ERROR: no core'))

    def test_cores_and_the_script(self):
        with tempfile.TemporaryDirectory() as d:
            for c in ('b', 'a'):
                (Path(d) / 'cores' / 'hold' / 'tam' / c).mkdir(parents=True)
            self.assertEqual(G.cores('tam', Path(d)), ['a', 'b'])
            self.assertEqual(G.cores('fam', Path(d)), [])
        self.assertTrue(G.SCRIPT.is_file())
        self.assertEqual(G.manual_argv('status', 'tam', 'a')[1:], [str(G.SCRIPT), 'status', 'tam', 'a'])


@unittest.skipUnless(os.environ.get('DISPLAY'), 'needs an X display')
class Window(unittest.TestCase):
    def test_refresh_fill_and_buy(self):
        calls = []

        def runner(argv, done):
            calls.append(argv[2:])
            if argv[2] == 'status':
                done(0, '{"time": "2026-12-01T10:15:00"}' if len(calls) > 1 else json.dumps(VIEW), '')
            elif argv[2] == 'quote':
                done(0, '{"last": 22.0}', '')
            else:
                done(0, 'ok', '')
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ, {'OSA_DATA': d, 'OSA_DEV_DATA': d}):
            (Path(d) / 'cores' / 'hold' / 'tam' / 'mine').mkdir(parents=True)
            w = G.HoldManualWindow('tam', runner=runner)
            try:
                w.withdraw()
                self.assertEqual(w.core.get(), 'mine')
                self.assertEqual(calls[0], ['status', 'tam', 'mine'])
                self.assertIn(['quote', 'ABC'], calls)
                rows = [w.positions.item(i, 'values') for i in w.positions.get_children()]
                self.assertEqual(rows[0][5], '+20.00')
                self.assertEqual(len(w.tickets.get_children()), 2)
                w.vars['ticker'].set('def')
                w.vars['limit'].set('10')
                w.shares.set(3)
                self.assertEqual(w.estimate.cget('text'), 'Estimated cost 30.00   (buy and hold)')
                with mock.patch.object(G.messagebox, 'askokcancel', return_value=True) as ask:
                    w.order()
                self.assertIn('Buy 3 DEF at 10.00', ask.call_args[0][1])
                self.assertIn(['buy', 'tam', 'mine', 'DEF', '3', '10.0000', '--days', '5'], calls)
            finally:
                w.destroy()


if __name__ == '__main__':
    unittest.main()
