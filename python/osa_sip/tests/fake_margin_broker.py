# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
A test-only margin broker for the short trader parity test (tests/test_trader_short_cpp.py): the dry run broker
(base.DryRunBroker) reporting an account type and cash, filling SHORT limits at or under the last price, and
refusing every n-th place. Run as the bridge's broker (the C++ side) or used directly (the Python side):
    python3 -m tests.fake_margin_broker --state FILE [--kind MARGIN|CASH|error|''] [--equity N|error] [--fail-every N]
Nothing touches a real account.
"""

from __future__ import annotations

import argparse
import datetime
import sys

from osa_sip import market_calendar
from osa_sip.broker.base import BrokerError, DryRunBroker, _f
from osa_sip.broker.bridge import serve


class FakeMarginBroker(DryRunBroker):
    def __init__(self, state_file, kind='MARGIN', equity=10000.0, fail_every=0):
        super().__init__(10000.0, state_file)
        self.kind, self.equity, self.fail_every, self.n = kind, equity, int(fail_every or 0), 0

    def account_type(self):
        if self.kind == 'error':
            raise BrokerError('account type unreadable', 503, 'SERVICE_UNAVAILABLE')
        return self.kind or None

    def cash_balances(self):
        if self.equity == 'error':
            raise BrokerError('balances unreadable', 503, 'SERVICE_UNAVAILABLE')
        return {'settled': self.equity, 'unsettled': None, 'cash_balance': None}

    def place(self, orders, combo_id=None):
        self.n += 1
        if self.fail_every and self.n % self.fail_every == 0:
            raise BrokerError(f"place: price too far from the market ({orders[0]['client_order_id']})", 417, 'PRICE_DEVIATED')
        return super().place(orders, combo_id)

    def _match(self) -> None:
        core = self.now is None or market_calendar.session_of_minute(
            self.now.hour * 60 + self.now.minute, market_calendar.close_minute(self.now.date())) == 'regular'
        for o in self.orders.values():
            last = self.prices.get(o['symbol'])
            if o['status'] != 'SUBMITTED' or not last:
                continue
            kind, side = o['order_type'], o['side']
            session = o.get('support_trading_session', 'CORE')
            if not core and (kind != 'LIMIT' or session != 'ALL'):
                continue
            limit, stop = _f(o.get('limit_price')), _f(o.get('stop_price'))
            hit = ((kind == 'MARKET') or (kind == 'LIMIT' and side == 'BUY' and last <= limit)
                   or (kind == 'LIMIT' and side in ('SELL', 'SHORT') and last >= limit)
                   or (kind == 'STOP_LOSS' and last >= stop))
            if hit:
                o.update(status='FILLED', filled_qty=float(o['quantity']), filled_price=limit if kind == 'LIMIT' else last)
                if o.get('combo'):
                    for other in self.orders.values():
                        if other is not o and other.get('combo') == o['combo'] and other['status'] == 'SUBMITTED':
                            other['status'] = 'CANCELLED'


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--state', required=True)
    ap.add_argument('--kind', default='MARGIN')
    ap.add_argument('--equity', default='10000')
    ap.add_argument('--fail-every', type=int, default=0)
    a = ap.parse_args(argv)
    equity = a.equity if a.equity == 'error' else float(a.equity)
    return serve(FakeMarginBroker(a.state, a.kind, equity, a.fail_every))


if __name__ == '__main__':
    sys.exit(main())
