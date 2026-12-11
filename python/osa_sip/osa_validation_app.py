#!/usr/bin/env python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
OSA SIP Day Trade Validation: today's picks scored live and every validated day, the model against the SIP trader
(see osa_sip/validation_app.py; the DEV port of production's C++ osa_validation). Read only; "Score today now" runs
automate/osa_sip_session_scores.sh. Normally started through automate/osa_validation_gui.sh or the OSA launcher.

  ./osa_validation_app.py [--data DIR] [--core NAME] [--side long|short] [--osa-home DIR] [--day YYYY-MM-DD]
                          [--dump] [--smoke] [--version]
"""

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog='osa_validation_app.py', description=__doc__.strip().split('\n\n')[0])
    p.add_argument('--data', '--data-dir', dest='data', default=None,
                   help='the main OSA data root (default $OSA_DATA, else ~/osa_data)')
    p.add_argument('--core', default=None, help='the SIP model core (default the production core)')
    p.add_argument('--side', default='long', choices=('long', 'short'),
                   help="long, or short (the short side's own validation files)")
    p.add_argument('--osa-home', default=None, help='the osa_public checkout whose scorer the button runs')
    p.add_argument('--day', default=None, help='a validated day to open on (default: today, live)')
    p.add_argument('--dump', action='store_true', help='print what the window shows as text, no window')
    p.add_argument('--smoke', action='store_true', help='open the window, draw it once and close it (start test)')
    p.add_argument('--version', action='store_true')
    a = p.parse_args(argv)
    from osa_sip import validation_app as V
    if a.version:
        print(f"osa_validation_app version {V.VERSION} ({V.DESCRIPTION})")
        return 0
    from osa_sip.config import default_data_dir
    data = a.data or str(default_data_dir())
    if a.dump:
        sys.stdout.write(V.dump(V.state_for(data, a.core, a.side), a.day or ''))
        return 0
    if a.smoke:
        return V.smoke(data, a.core, a.side, a.osa_home, a.day)
    return V.run(data, a.core, a.side, a.osa_home, a.day)


if __name__ == '__main__':
    sys.exit(main())
