# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The broker bridge: a Python broker behind one JSON-lines child process, the other end of osa_prod's
cpp/osa_trader/broker.h BridgeBroker. It was the C++ trader's way to the Webull OpenAPI SDK (the owner 2026-11-16:
"only the CPP code except where python APIs have to be used"); since osa_prod talks to Webull natively
(broker_webull.h) it is kept for the parity tests that run fake brokers under the C++ trader
(tests/test_trader_manual_cpp.py, test_trader_night_cpp.py: fake_margin_broker.py, fake_night_broker.py) and for a
future broker whose only API is Python.

    python3 -m osa_sip.broker.bridge --mode paper [--api webull] [--read-only] [--data DIR]

One JSON object a line on stdin, one answer a line on stdout, in order:
    {"id": 7, "call": "place", "args": {"orders": [...], "combo_id": "osa..x1v1"}}
    {"id": 7, "ok": true, "result": {...}}
    {"id": 7, "ok": false, "error": {"message": "...", "status": 417, "code": "DUPLICATE", "class": "reject",
                                     "auth_failure": false, "rate_limited": false, "closing_only": false,
                                     "retry_after": null}}
A call outside CALLS, or a malformed line, answers ok false with class 'bridge'. EOF on stdin ends the process.

The broker is the trader's own (cli.make_broker): the same credentials from the environment (osa_keys.sh), the
same rate budget and endpoint limiter, token folder, caching and log redaction, so nothing about the account
changes when the trader around it is C++. Level 2 book data (depth_quote) is answered over the pipe to the trader's
memory only, never written (the Webull non-display terms). The bridge writes nothing but its log lines (stderr).
"""

from __future__ import annotations

import argparse
import datetime
import json
import logging
import os
import sys
from pathlib import Path

from .base import BrokerError

# The broker methods the trader may call through the bridge (read and order calls; nothing else is reachable)
CALLS = ('account_id', 'account_type', 'settled_cash', 'cash_balances', 'positions', 'preview', 'place', 'replace',
         'cancel', 'order', 'open_order_map', 'open_order_details', 'open_orders', 'quotes', 'quote_details',
         'depth_quote', 'ticks', 'overnight_supported', 'borrow_status', 'tradability', 'check_lines',
         'invalidate_cache', 'update_prices')
ATTRS = ('depth_options', 'priority', 'prices')


def error_record(error: Exception) -> dict:
    if isinstance(error, BrokerError):
        return {'message': str(error), 'status': error.status, 'code': error.code, 'class': error.error_class,
                'auth_failure': error.auth_failure, 'rate_limited': error.rate_limited,
                'closing_only': error.closing_only, 'retry_after': getattr(error, 'retry_after', None)}
    return {'message': f"{type(error).__name__}: {error}", 'status': None, 'code': '', 'class': 'bridge',
            'auth_failure': False, 'rate_limited': False, 'closing_only': False, 'retry_after': None}


def _jsonable(v):
    if isinstance(v, dict):
        return {str(k): _jsonable(x) for k, x in v.items()}
    if isinstance(v, (list, tuple, set, frozenset)):
        return [_jsonable(x) for x in v]
    if isinstance(v, (datetime.datetime, datetime.date)):
        return v.isoformat()
    if hasattr(v, 'item') and callable(v.item):
        return v.item()
    return v


def answer(broker, request: dict) -> dict:
    rid = request.get('id')
    call = request.get('call')
    args = request.get('args') or {}
    if call == 'has':                   # hasattr(broker, name): the trader's capability checks
        return {'id': rid, 'ok': True, 'result': callable(getattr(broker, str(args.get('name')), None))
                or str(args.get('name')) in ATTRS and hasattr(broker, str(args.get('name')))}
    if call == 'attr':                  # a plain attribute the trader reads (depth_options, priority, prices)
        name = str(args.get('name'))
        if name not in ATTRS:
            return {'id': rid, 'ok': False, 'error': error_record(ValueError(f"attribute {name!r} is not allowed"))}
        return {'id': rid, 'ok': True, 'result': _jsonable(getattr(broker, name, None))}
    if call == 'set_priority':          # the rate budget priority (Trader._protect_priority)
        if hasattr(broker, 'priority'):
            broker.priority = args.get('priority')
        return {'id': rid, 'ok': True, 'result': None}
    if call not in CALLS:
        return {'id': rid, 'ok': False, 'error': error_record(ValueError(f"call {call!r} is not allowed"))}
    fn = getattr(broker, call, None)
    if not callable(fn):
        return {'id': rid, 'ok': False, 'error': error_record(AttributeError(f"this broker has no {call}"))}
    try:
        if call == 'update_prices' and args.get('now'):
            args = {**args, 'now': datetime.datetime.fromisoformat(args['now'])}
        return {'id': rid, 'ok': True, 'result': _jsonable(fn(**args))}
    except Exception as error:          # noqa: BLE001 - every failure is an answer, the bridge keeps running
        return {'id': rid, 'ok': False, 'error': error_record(error)}


def serve(broker, stdin=sys.stdin, stdout=sys.stdout) -> int:
    for line in stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
            if not isinstance(req, dict):
                raise ValueError('not an object')
        except ValueError as error:
            out = {'id': None, 'ok': False, 'error': error_record(error)}
        else:
            out = answer(broker, req)
        stdout.write(json.dumps(out, allow_nan=True, default=str) + '\n')
        stdout.flush()
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description='The broker bridge of the C++ SIP trader (JSON lines on stdin / stdout)')
    ap.add_argument('--mode', required=True)
    ap.add_argument('--api', default=None, help='the trade setting api (default: the mode settings file\'s)')
    ap.add_argument('--data', default=os.environ.get('OSA_DATA') or str(Path.home() / 'osa_data'))
    ap.add_argument('--read-only', action='store_true')
    ap.add_argument('--day', default=None, help='YYYY-MM-DD (the dry run state file of that day)')
    a = ap.parse_args(argv)
    logging.basicConfig(stream=sys.stderr, level=logging.WARNING, format='bridge %(levelname)s %(message)s')
    from .cli import make_broker
    from .settings import TradePaths, TradeSettings
    probe = TradePaths(Path(a.data), a.api or 'webull')
    settings = TradeSettings.load_for_mode(probe, a.mode)
    if a.api:
        settings.api = a.api
    tpaths = TradePaths(Path(a.data), settings.api)
    day = datetime.date.fromisoformat(a.day) if a.day else datetime.date.today()
    broker = make_broker(a.mode, tpaths, settings, day, read_only=a.read_only)
    return serve(broker)


if __name__ == '__main__':
    sys.exit(main())
