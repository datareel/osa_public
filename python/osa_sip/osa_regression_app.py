#!/usr/bin/env python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
OSA Regression Models: the SIP model and SIP trader regressions and the owner's overrides (see
osa_sip/regression_app.py; the DEV port of PROD's cpp/osa_regression). Read only, except the Regressions panel's
confirmed overrides (db/regression/<model>/human.json). Normally started through automate/osa_regression_gui.sh.

  ./osa_regression_app.py [--data=DIR] [--core=NAME] [--mode=paper|live|virtual] [--api=webull]
                          [--osa-home=DIR] [--dump] [--smoke] [--version]
"""

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


def main(argv=None) -> int:
    from osa_sip import regression_app as R
    from osa_sip import trades_app as T
    p = argparse.ArgumentParser(prog='osa_regression_app.py', description=R.DESCRIPTION)
    p.add_argument('--data', '--data-dir', dest='data', default=None,
                   help='the main OSA data root (default $OSA_DATA or ~/osa_data)')
    p.add_argument('--core', default='', help='the SIP model core (default the production core)')
    p.add_argument('--mode', default=None, choices=T.MODES, help='the trader mode the SIP trader tab shows (paper)')
    p.add_argument('--api', default='webull', choices=[b[0] for b in T.BROKERS], help='the broker (default webull)')
    p.add_argument('--osa-home', default=None, help='the osa_public checkout (its code reads the overrides)')
    p.add_argument('--dump', action='store_true', help='print the shown models and overrides as text, no window')
    p.add_argument('--smoke', action='store_true', help='open the window, draw it once and close (start test)')
    p.add_argument('--version', action='store_true')
    a = p.parse_args(argv)
    if a.version:
        print(f"{R.DESCRIPTION} version {R.VERSION}")
        return 0
    opt = R.resolve_options(a.data, a.core, a.mode, a.api, a.osa_home)
    if a.dump:
        try:
            sys.stdout.reconfigure(encoding='utf-8')
        except (AttributeError, ValueError):
            pass
        st = R.RegState(opt['root'], opt['api'], opt['mode']).load()
        sys.stdout.write(R.dump_text(st, opt['osa_home']))
        return 0
    if a.smoke:
        return R.smoke(opt)
    return R.run(opt)


if __name__ == '__main__':
    sys.exit(main())
