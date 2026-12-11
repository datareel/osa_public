#!/usr/bin/env python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
OSA manual trades: enter a trade with your own parameters and have the SIP trader place and manage it,
outside the trader's limits (see osa_sip/broker/manual.py).

  ./osa_sip_manual_trade.py [gui] [--mode paper]        open the manual trade window (the default)
  ./osa_sip_manual_trade.py list [--mode paper] [--all] the tickets and what they have done
  ./osa_sip_manual_trade.py show ID [--mode paper]      one ticket and its manual ledger lines
  ./osa_sip_manual_trade.py cancel ID [--mode paper]    ask the trader to cancel a ticket (next run)

For other windows (the C++ manual trade window), JSON in and out:
  ./osa_sip_manual_trade.py check  [--mode paper] < {"form": {...}, "last": 1.23, "view": {...}}
        the ticket the form makes, its errors, warnings and preview (broker/manual_form.py)
  ./osa_sip_manual_trade.py submit [--mode paper] < the same: writes the ticket when it has no errors (a dev core:
        refused in live, and in paper unless it trades its own paper account, as a trader cycle is; exit 2)
  ./osa_sip_manual_trade.py tickets [--mode paper]      every ticket's summary, newest first
  ./osa_sip_manual_trade.py history ID [--mode paper]   one ticket as entered and its manual ledger lines

The trader works the tickets on every cycle and on `osa_sip_trader.py manual --mode MODE`.
Normally started through automate/osa_manual_trade_gui.sh, which sets up the OSA and Webull environment.
Files: $OSA_DATA/trading/<api>/<mode>/manual/ (tickets/*.json, manual.jsonl); --api picks the broker (webull).
"""

import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from osa_sip.broker import manual                         # noqa: E402
from osa_sip.broker.apis import API_NAMES                 # noqa: E402
from osa_sip.broker.settings import TradePaths            # noqa: E402
from osa_sip.config import default_data_dir               # noqa: E402


def ticker_arg(value: str) -> str:
    from osa_sip.broker.manual_form import checked_ticker
    try:
        return checked_ticker(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError(str(error)) from None


def side_arg(value: str) -> str:
    from osa_sip.broker.manual_form import checked_side
    try:
        return checked_side(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError(str(error)) from None


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog='osa_sip_manual_trade.py', description=__doc__.split('\n\n')[0],
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('command', nargs='?', default='gui',
                   choices=('gui', 'list', 'show', 'cancel', 'check', 'submit', 'tickets', 'history'))
    p.add_argument('ticket', nargs='?', help='show / cancel: the ticket id')
    p.add_argument('--mode', default='paper', choices=('paper', 'dry_run', 'live', 'virtual'))
    p.add_argument('--core', default=None, help="the SIP model core (default the production core, or OSA_CORE): a dev "
                                                "core's tickets are in its own data root")
    p.add_argument('--api', default='webull', choices=API_NAMES,
                   help='the broker the tickets go to (default webull); each broker has its own tickets')
    p.add_argument('--data-dir', default=None, help='$OSA_DATA (default: ~/osa_data)')
    p.add_argument('--all', action='store_true', help='list: finished tickets too')
    p.add_argument('--ticker', default=None, type=ticker_arg,
                   help="gui: start with this ticker in the form (A-Z, 0-9, '.', '-', at most 12; nothing is sent)")
    p.add_argument('--side', default=None, type=side_arg,
                   help='gui (the Tk window): long = Buy; short shows that the Tk window cannot short (the C++ window can, on a margin account; nothing is sent)')
    args = p.parse_args(argv)
    data_dir = Path(args.data_dir or default_data_dir()).expanduser()
    dev_core = ''
    if args.core or os.environ.get('OSA_CORE'):     # a dev core: its own root (and environment for the trader runs)
        from osa_sip.cores import registry
        try:
            core = registry.activate(args.core)
        except registry.CoreError as error:
            print(json.dumps({'ok': False, 'error': f"core: {error}"}) if args.command in ('check', 'submit') else f"ERROR: {error}")
            return 2
        if not core.production:
            data_dir = Path(core.root)
            dev_core = core.name
    tpaths = TradePaths(data_dir, args.api)
    if args.command == 'gui':
        from osa_sip import manual_gui
        return manual_gui.run(data_dir, args.mode, args.api, dev_core, args.ticker or '', args.side or '')
    if args.command == 'submit' and dev_core and args.mode in ('paper', 'live'):
        why = manual.dev_core_submit_refusal(dev_core, args.mode)
        if why:
            print(json.dumps({'ok': False, 'error': why}))
            return 2
    if args.command in ('check', 'submit'):
        return form_command(args.command, tpaths, args.mode)
    if args.command == 'tickets':
        print(json.dumps(manual.summaries(tpaths, args.mode), default=str))
        return 0
    if args.command == 'history':
        ticket, lines = manual.ticket_history(tpaths, args.mode, args.ticket or '')
        print(json.dumps({'ticket': ticket, 'lines': lines}, default=str))
        return 0 if ticket else 1
    if args.command == 'list':
        rows = [s for s in manual.summaries(tpaths, args.mode) if args.all or s['status'] not in manual.FINAL]
        if not rows:
            print(f"{args.mode}: no {'' if args.all else 'open '}manual tickets")
        for s in rows:
            print(f"{s['id']}  {s['created'][:16].replace('T', ' ')}  {s['side']:<4} {s['shares']:>6} {s['ticker']:<6} "
                  f"{s['status']:<9} bought {s['bought']} sold {s['sold']} held {s['held']} open {s['open_orders']}  "
                  f"{s['reason'] or s['note']}")
        return 0
    if not args.ticket:
        p.error(f"{args.command} needs a ticket id")
    if args.command == 'show':
        ticket, lines = manual.ticket_history(tpaths, args.mode, args.ticket)
        if ticket is None:
            print(f"no ticket {args.ticket}")
            return 1
        print(json.dumps(ticket, indent=2))
        for r in lines:
            print(json.dumps(r, default=str))
        return 0
    try:
        manual.request_cancel(tpaths, args.mode, args.ticket)
    except manual.TicketError as error:
        print(f"ERROR: {error}")
        return 1
    print(f"cancel requested for {args.ticket}: the next trader run (cycle or osa_sip_trader.py manual) cancels it")
    return 0


def form_command(command: str, tpaths, mode: str) -> int:
    """check / submit: the form in JSON on stdin, the result in JSON on stdout."""
    import datetime
    from osa_sip.broker import manual_form
    from osa_sip.broker.settings import TradeConfigError, TradeSettings
    from osa_sip.broker.trader import eastern_now     # not manual_gui: it imports tkinter (no GUI here)
    try:
        data = json.loads(sys.stdin.read() or '{}')
    except ValueError as error:
        print(json.dumps({'ok': False, 'error': f"input is not JSON: {error}"}))
        return 2
    view, last = data.get('view') or {}, manual_form.num(data.get('last'))
    try:
        settings = TradeSettings.load_for_mode(tpaths, mode)
    except TradeConfigError as error:
        print(json.dumps({'ok': False, 'error': f"settings: {error}"}))
        return 2
    try:
        ticket = manual_form.build(data.get('form') or {}, last, view, mode)
    except (ValueError, TypeError) as error:
        print(json.dumps({'ok': False, 'error': str(error)}))
        return 1
    errors = ticket.errors() + manual_form.short_errors(ticket, view)
    warns = manual_form.warnings(ticket, mode, view, settings, last, eastern_now())
    out = {'ok': not errors, 'errors': errors, 'warnings': warns, 'ticket': ticket.to_dict(),
           'preview': manual_form.preview(ticket, last)}
    if command == 'submit':
        if errors:
            print(json.dumps(out))
            return 1
        if mode == 'live':
            from osa_sip.broker import live_switch
            lvl = live_switch.level(tpaths.root, getattr(tpaths, 'api', None) or 'webull', 'live')
            if lvl != 'on':
                out.update(ok=False, error='the live switch is not on (live is ' + lvl + '): live is view only')
                print(json.dumps(out))
                return 1
        ticket.warnings = warns
        try:
            path = manual.submit(tpaths, mode, ticket, eastern_now())
        except (manual.TicketError, OSError) as error:
            out.update(ok=False, error=str(error))
            print(json.dumps(out))
            return 1
        out.update(id=ticket.id, file=str(path), ticket=ticket.to_dict())
    print(json.dumps(out, default=str))
    return 0


if __name__ == '__main__':
    sys.exit(main())
