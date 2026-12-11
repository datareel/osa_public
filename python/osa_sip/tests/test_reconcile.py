# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The trader puts back in its ledger the working orders a failover's synced ledger missed (Trader._reconcile_open_orders):
python3 -m unittest tests.test_reconcile (from python/osa_sip). No network: the dry-run broker with an open order list.
"""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

from test_broker import Harness, at, plan_row  # noqa: E402

from osa_sip.broker.base import DryRunBroker  # noqa: E402
from osa_sip.broker.apis.webull import parse_open_order_details  # noqa: E402


class ListingBroker(DryRunBroker):
    """The dry-run broker with Webull's open order list (the fields parse_open_order_details gives)."""

    def open_order_details(self):
        self._match()
        out = {}
        for cid, o in self.orders.items():
            if o['status'] in ('SUBMITTED', 'PARTIAL_FILLED'):
                out[cid] = {'client_order_id': cid, 'status': o['status'], 'filled_qty': o['filled_qty'],
                            'filled_price': o['filled_price'], 'order_id': 'DRY-' + cid, 'symbol': o['symbol'],
                            'side': o['side'], 'order_type': o['order_type'], 'quantity': int(float(o['quantity'])),
                            'limit_price': float(o['limit_price']) if o.get('limit_price') else None,
                            'stop_price': float(o['stop_price']) if o.get('stop_price') else None,
                            'combo_type': o.get('combo_type'), 'session': o.get('support_trading_session')}
        return out


def lose_records(ledger_file: Path, keep: int) -> None:
    """The backup's copy of the ledger: the first `keep` records (the file sync ran before the rest)."""
    lines = ledger_file.read_text().splitlines()
    ledger_file.write_text('\n'.join(lines[:keep]) + '\n')


class ReconcileTests(unittest.TestCase):
    def setUp(self):
        self.h = Harness()
        self.h.broker = ListingBroker(10000.0)

    def tearDown(self):
        self.h.close()

    def ledger_file(self):
        return self.h.paths.ledger_file('dry_run', at(9, 40).date())

    def test_entry_missing_from_the_ledger_is_adopted_not_placed_again(self):
        h = self.h
        self.assertIn('entered RUN', h.cycle(at(9, 40)))
        records = [json.loads(x) for x in self.ledger_file().read_text().splitlines()]
        first_placed = next(i for i, r in enumerate(records) if r['event'] == 'placed')
        lose_records(self.ledger_file(), first_placed)          # the failover: the 'placed' line never synced
        self.assertEqual(h.state().open_orders(), [])
        h.cycle(at(9, 45))
        st = h.state()
        self.assertEqual([o['leg'] for o in st.open_orders('RUN', 'entry')], ['b1'])
        adopted = [r for r in h.trader(at(9, 46)).ledger.records if r['event'] == 'placed' and r.get('adopted')]
        self.assertEqual(len(adopted), 1)
        self.assertEqual(sum(1 for c in h.broker.calls if c[0] == 'place'), 1)    # never placed twice
        h.cycle(at(9, 50), Intraday_Last=9.75)                  # the adopted buy fills: exits go in
        st = h.state()
        self.assertEqual(st.held()['RUN'].shares, 51)
        self.assertTrue(st.open_orders('RUN', 'exit'))

    def test_exits_missing_from_the_ledger_are_adopted_and_flattened(self):
        h = self.h
        h.cycle(at(9, 40))
        h.cycle(at(9, 50), Intraday_Last=9.75)                  # filled, exit pairs placed
        records = [json.loads(x) for x in self.ledger_file().read_text().splitlines()]
        exit_at = next(i for i, r in enumerate(records)
                       if r['event'] == 'placed' and r['intent']['purpose'] == 'exit')
        lose_records(self.ledger_file(), exit_at)               # the exit placements never synced
        self.assertFalse(h.state().open_orders('RUN', 'exit'))
        out = h.trader(at(15, 55)).flatten()
        self.assertIn('RUN 51', out)
        st = h.state()
        legs = sorted(o['leg'] for o in st.orders.values() if o['purpose'] == 'exit')
        self.assertEqual(legs, ['x1s', 'x1t', 'x2s', 'x2t'])
        self.assertTrue(all(o['status'] == 'CANCELLED' for o in st.orders.values() if o['purpose'] == 'exit'))
        h.trader(at(15, 56)).flatten()
        self.assertEqual(h.state().held(), {})

    def test_filled_buy_and_its_exits_missing_are_all_adopted(self):
        h = self.h
        h.cycle(at(9, 40))
        h.cycle(at(9, 50), Intraday_Last=9.75)                  # filled, exit pairs placed
        records = [json.loads(x) for x in self.ledger_file().read_text().splitlines()]
        first_placed = next(i for i, r in enumerate(records) if r['event'] == 'placed')
        lose_records(self.ledger_file(), first_placed)          # neither the buy nor the exits synced
        self.assertEqual(h.state().held(), {})
        adopted = h.trader(at(9, 55))._reconcile_open_orders()
        self.assertIn('RUN b1', adopted)
        st = h.state()
        self.assertEqual(st.held()['RUN'].shares, 51)            # the fill is back, found by id
        self.assertEqual(sorted(o['leg'] for o in st.open_orders('RUN', 'exit')), ['x1s', 'x1t', 'x2s', 'x2t'])
        h.trader(at(15, 55)).flatten()
        h.trader(at(15, 56)).flatten()
        self.assertEqual(h.state().held(), {})

    def test_other_books_orders_are_reported_not_adopted(self):
        h = self.h
        day = at(9, 40).date()
        h.broker.orders = {
            f"osa{day:%y%m%d}RUNsb1": {'client_order_id': f"osa{day:%y%m%d}RUNsb1", 'symbol': 'RUN', 'side': 'SHORT',
                                       'order_type': 'LIMIT', 'quantity': '10', 'limit_price': '11.00',
                                       'status': 'SUBMITTED', 'filled_qty': 0, 'filled_price': None},
            f"osa{day:%y%m%d}RUNxsv1": {'client_order_id': f"osa{day:%y%m%d}RUNxsv1", 'symbol': 'RUN', 'side': 'BUY',
                                        'order_type': 'LIMIT', 'quantity': '10', 'limit_price': '9.00',
                                        'status': 'SUBMITTED', 'filled_qty': 0, 'filled_price': None},
            f"osm{day:%y%m%d}T1b1v1": {'client_order_id': f"osm{day:%y%m%d}T1b1v1", 'symbol': 'RUN', 'side': 'BUY',
                                       'order_type': 'LIMIT', 'quantity': '5', 'limit_price': '9.00',
                                       'status': 'SUBMITTED', 'filled_qty': 0, 'filled_price': None},
            "osa261020RUNb1": {'client_order_id': "osa261020RUNb1", 'symbol': 'RUN', 'side': 'BUY',
                               'order_type': 'LIMIT', 'quantity': '5', 'limit_price': '9.00',
                               'status': 'SUBMITTED', 'filled_qty': 0, 'filled_price': None},
        }
        t = h.trader(at(9, 40))
        self.assertEqual(t._reconcile_open_orders(), [])
        t._reconcile_open_orders()                              # reported once a day each
        unknown = [r['client_order_id'] for r in t.ledger.records if r['event'] == 'unknown_order']
        self.assertEqual(sorted(unknown), sorted([f"osa{day:%y%m%d}RUNsb1", f"osa{day:%y%m%d}RUNxsv1"]))
        self.assertEqual(t.ledger.state().orders, {})

    def test_switch_off(self):
        import os
        from unittest import mock
        h = self.h
        h.cycle(at(9, 40))
        lose_records(self.ledger_file(), 0)
        with mock.patch.dict(os.environ, {'OSA_RECONCILE': 'off'}):
            self.assertEqual(h.trader(at(9, 41))._reconcile_open_orders(), [])


class ParseTests(unittest.TestCase):
    def test_parse_open_order_details(self):
        data = {'orders': [{'client_order_id': 'osa261021RUNx1v1t', 'status': 'SUBMITTED', 'symbol': 'RUN',
                            'side': 'SELL', 'order_type': 'LIMIT', 'total_quantity': '25', 'limit_price': '10.40',
                            'combo_type': 'OCO', 'support_trading_session': 'CORE', 'filled_quantity': '0'}]}
        d = parse_open_order_details(data)['osa261021RUNx1v1t']
        self.assertEqual((d['symbol'], d['side'], d['quantity'], d['limit_price'], d['combo_type'], d['session']),
                         ('RUN', 'SELL', 25, 10.4, 'OCO', 'CORE'))


if __name__ == '__main__':
    unittest.main()
