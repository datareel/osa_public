#!/usr/bin/env python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
OSA stocks in play: the SIP page (pre-market, day, after-hours and overnight top 10s, Blended and the gainers, with
their charts) as a Tk window, the DEV port of osa_prod's C++ osa_sip (see osa_sip/sip_app.py). Read only. Normally
started through automate/osa_sip_gui.sh or the OSA launcher.

  ./osa_sip_app.py [--data=DIR] [--dump] [--dump-cone] [--smoke] [--select=N] [--chart=session|pick|cone] [--chart-only]
                   [--test-trade=ROW:long|short] [--version]
"""

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog='osa_sip_app.py', description=__doc__.split('\n\n')[0])
    p.add_argument('--data', '--data-dir', dest='data', default=None,
                   help='OSA data root (default $OSA_DATA or ~/osa_data)')
    p.add_argument('--dump', action='store_true', help="print the tabs in the page's order with their rows, no window")
    p.add_argument('--dump-cone', action='store_true',
                   help="print each session's newest forecast cone run, pick by pick, no window")
    p.add_argument('--smoke', action='store_true', help='open the window, draw it once and close it (start test)')
    p.add_argument('--select', type=int, default=0, help='select row N (1 = first) of the first tab at start')
    p.add_argument('--chart', choices=('session', 'pick', 'cone'), default='', help='the chart pane to start with (not saved)')
    p.add_argument('--chart-only', action='store_true', help='start with the table hidden (not saved)')
    p.add_argument('--test-trade', default='', metavar='ROW:long|short',
                   help="print the order window's command for that row of the first tab (nothing started), exit")
    p.add_argument('--version', action='store_true')
    a = p.parse_args(argv)
    from osa_sip import sip_app
    if a.version:
        print(f"{sip_app.DESCRIPTION} version {sip_app.VERSION}")
        return 0
    root = a.data or sip_app.default_data_root()
    if a.dump:
        sys.stdout.write(sip_app.dump(root))
        return 0
    if a.dump_cone:
        sys.stdout.write(sip_app.dump_cone(root))
        return 0
    if a.test_trade:
        return sip_app.test_trade(root, a.test_trade)
    if a.smoke:
        return sip_app.smoke(root, a.select)
    return sip_app.run(root, a.select, a.chart, a.chart_only)


if __name__ == '__main__':
    sys.exit(main())
