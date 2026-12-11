#!/usr/bin/env python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
OSA Cockpit: every account and trader of one model (core) in one window - P&L, positions, what each trader is
doing, misses and the rule scorecard (see osa_sip/cockpit_app.py, the Python port of osa_prod's C++ osa_cockpit).
Read only. Normally started through automate/osa_cockpit_gui.sh or the OSA launcher.

  ./osa_cockpit_app.py [--core NAME] [--day YYYY-MM-DD] [--data DIR] [--var DIR] [--tab N] [--dump] [--smoke]
                       [--version]
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


def main(argv=None) -> int:
    from osa_sip import cockpit_app
    return cockpit_app.main(argv)


if __name__ == '__main__':
    sys.exit(main())
