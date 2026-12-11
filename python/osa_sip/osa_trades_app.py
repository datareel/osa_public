#!/usr/bin/env python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
OSA SIP Trader Trades: the SIP trader's positions and results, live (see osa_sip/trades_app.py; the DEV port of
PROD's cpp/osa_trades). Read only, except the Trader panel's confirmed controls. Normally started through
automate/osa_trades_gui.sh or the OSA launcher.

  ./osa_trades_app.py [--mode=paper|live|dry_run|live_preview|virtual] [--day=YYYY-MM-DD] [--data=DIR]
                      [--api=webull] [--core=NAME] [--side=long|short|night] [--dump] [--smoke]
                      [--osa-home=DIR] [--no-control] [--version]
"""

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


def main(argv=None) -> int:
    from osa_sip import trades_app as T
    p = argparse.ArgumentParser(prog='osa_trades_app.py', description=T.DESCRIPTION)
    p.add_argument('--mode', default=None, choices=T.MODES, help='paper (default), live, dry_run, live_preview, virtual')
    p.add_argument('--day', default=None, help='day to show (default: today, following the date)')
    p.add_argument('--data', '--data-dir', dest='data', default=None,
                   help='the main OSA data root (default $OSA_DATA or ~/osa_data)')
    p.add_argument('--api', default='webull', choices=[b[0] for b in T.BROKERS], help='the broker (default webull)')
    p.add_argument('--core', default='', help='the SIP model core (default the production core)')
    p.add_argument('--side', default='long', choices=('long', 'short', 'night'),
                   help='the long trader (default), the short trader or the night trader')
    p.add_argument('--dump', action='store_true', help='print every trade of every day (or --day) as CSV, no window')
    p.add_argument('--smoke', action='store_true', help='open the window, draw it once and close (start test)')
    p.add_argument('--osa-home', default=None, help='the osa_public checkout whose trader the controls run')
    p.add_argument('--no-control', action='store_true', help='watch only: no control panel or right-click controls')
    p.add_argument('--version', action='store_true')
    a = p.parse_args(argv)
    if a.version:
        print(f"{T.DESCRIPTION} version {T.VERSION}")
        return 0
    opt = T.resolve_options(a.data, a.core, a.mode, a.api, a.side, a.day, a.osa_home, not a.no_control)
    if a.dump:
        try:
            sys.stdout.reconfigure(encoding='utf-8')
        except (AttributeError, ValueError):
            pass
        return T.dump(opt['root'], opt['api'], opt['mode'], opt['side'], opt['day'] or None)
    if a.smoke:
        return T.smoke(opt)
    return T.run(opt)


if __name__ == '__main__':
    sys.exit(main())
