#!/usr/bin/env python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
OSA launcher: one window to pick and start every OSA app, from ~/.config/osa/osa_launcher.ini
(see osa_sip/launcher.py). Normally started through automate/osa_launcher.sh or its GNOME menu entry.

  ./osa_launcher.py [--config FILE]
"""

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from osa_sip import launcher  # noqa: E402


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog='osa_launcher.py', description=__doc__.split('\n\n')[0])
    p.add_argument('--config', default=None, help='the apps file (default ~/.config/osa/osa_launcher.ini)')
    args = p.parse_args(argv)
    return launcher.run(args.config)


if __name__ == '__main__':
    sys.exit(main())
