#!/usr/bin/env python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
OSA SIP Trader Flow: what the SIP trader is doing, ticker by ticker - goal, cash, P&L and health cards, one lane
per ticker with its 04:00-20:00 timeline, the event log, a time slider replay and the trader control panel (see
osa_sip/trader_flow_app.py). The DEV (Tk) port of PROD's osa_trader_flow, with the same --dump text.
Normally started through automate/osa_trader_flow_gui.sh or the OSA launcher.

  ./osa_trader_flow_app.py [--mode MODE] [--day YYYY-MM-DD] [--at HH:MM] [--data DIR] [--api NAME] [--core NAME]
                           [--side long|short|night] [--osa-home DIR] [--no-control] [--dump] [--smoke] [--version]
"""

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog='osa_trader_flow_app.py', description=__doc__.split('\n\n')[1].strip())
    p.add_argument('--mode', default=None, help='paper (default), live, dry_run, live_preview or virtual')
    p.add_argument('--day', default=None, help='the day to show (default today, following the date)')
    p.add_argument('--at', default=None, help='start replayed at this time (HH:MM) instead of live')
    p.add_argument('--data', '--data-dir', dest='data', default=None,
                   help='the OSA data root (default $OSA_DATA, else ~/osa_data)')
    p.add_argument('--api', default='webull', help='the broker: webull (default), alpaca, ibkr, schwab or tradier')
    p.add_argument('--core', default=None, help='the SIP model core (default the production core)')
    p.add_argument('--side', default='long', choices=('long', 'short', 'night'),
                   help='the long trader (default), the short trader or the night trader (an evening)')
    p.add_argument('--osa-home', default=None,
                   help='the osa_public checkout whose trader the control panel runs (default $OSA_PUBLIC_REPO, '
                        'else this checkout)')
    p.add_argument('--no-control', action='store_true', help='watch only: no control panel')
    p.add_argument('--panel', default='trader', help='the control tab shown first (trader)')
    p.add_argument('--dump', action='store_true', help='print the lanes as text and exit (no window)')
    p.add_argument('--smoke', action='store_true', help='open the window, draw it once and close (start test)')
    p.add_argument('--version', action='store_true')
    a = p.parse_args(argv)
    from osa_sip import trader_flow_app as F
    if a.version:
        print(f"{F.DESCRIPTION} version {F.VERSION} (Tk)")
        return 0
    try:
        opt = F.options(a.data, a.mode, a.day, a.at, a.api, a.core, a.side, a.osa_home, not a.no_control)
    except ValueError as error:
        print(f"ERROR - {error}", file=sys.stderr)
        return 1
    if a.dump:
        rc, text = F.dump_options(opt)
        (sys.stdout if rc == 0 else sys.stderr).write(text)
        return rc
    if a.smoke:
        return F.smoke(opt)
    return F.run(opt)


if __name__ == '__main__':
    sys.exit(main())
