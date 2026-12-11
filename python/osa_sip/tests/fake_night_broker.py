# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
A test-only overnight broker for the night trader parity test (tests/test_trader_night_cpp.py): the dry run broker
(base.DryRunBroker) with Webull's overnight answers read from a market file the test writes before each pass:
quote_details (prices with their trade times), overnight_supported (or a failure), refused symbols and symbols with no
overnight session. Run as the bridge's broker (the C++ side) or used directly (the Python side):
    python3 -m tests.fake_night_broker --state FILE --market FILE
Nothing touches a real account.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from osa_sip.broker.base import BrokerError, DryRunBroker
from osa_sip.broker.bridge import serve


class FakeNightBroker(DryRunBroker):
    def __init__(self, state_file, market_file, cash=20000.0):
        super().__init__(cash, state_file)
        self.market_file = Path(market_file)

    def _m(self) -> dict:
        try:
            return json.loads(self.market_file.read_text())
        except (OSError, ValueError):
            return {}

    def quote_details(self, symbols):
        m = self._m()
        if m.get('quotes_fail'):
            raise BrokerError('quotes: HTTP 503', 503, 'SERVICE_UNAVAILABLE')
        q, age, now = m.get('quote') or {}, m.get('age') or {}, float(m.get('now_ts') or 0)
        return {s: {'price': q[s], 'time': None if age.get(s) == 'none' else now - float(age.get(s, 0))} for s in symbols if s in q}

    def overnight_supported(self, symbols):
        m = self._m()
        if m.get('ovn_fail'):
            raise BrokerError('instruments: HTTP 500')
        sup = m.get('supported') or {}
        return {s: sup[s] for s in symbols if s in sup}

    def settled_cash(self):
        m = self._m()
        if m.get('cash_fail'):
            raise BrokerError('balances unreadable', 503, 'SERVICE_UNAVAILABLE')
        return super().settled_cash()

    def place(self, orders, combo_id=None):
        m = self._m()
        if any(o['symbol'] in (m.get('refuse') or []) for o in orders):
            raise BrokerError('symbol does not support this order', 417, 'OVERNIGHT_NOT_SUPPORTED')
        if any(o['symbol'] in (m.get('no_night') or []) for o in orders):
            raise BrokerError('place: HTTP 417 OPENAPI_OVERNIGHT_CANT_SUPPORT_TICKER not available for overnight',
                              417, 'OPENAPI_OVERNIGHT_CANT_SUPPORT_TICKER')
        return super().place(orders, combo_id)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--state', required=True)
    ap.add_argument('--market', required=True)
    a = ap.parse_args(argv)
    return serve(FakeNightBroker(a.state, a.market))


if __name__ == '__main__':
    sys.exit(main())
