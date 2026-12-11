#!/usr/bin/env python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
OSA picks: every SIP list's picks with their technical ratings (each check, technical vs news points, the gate's
verdict, the SIP trader's latest technical refusal) next to their headlines and links (see osa_sip/picks_gui.py).
Without news keys or a news database it shows the technical side and a "news not configured" note.
Normally started through automate/osa_picks_gui.sh or the OSA launcher.

  ./osa_sip_picks.py [--data-dir DIR]
"""

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from osa_sip import picks_gui  # noqa: E402


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog='osa_sip_picks.py', description=__doc__.split('\n\n')[0])
    p.add_argument('--data-dir', default=None, help='the OSA data folder (default $OSA_DATA, else ~/osa_data)')
    args = p.parse_args(argv)
    return picks_gui.run(args.data_dir)


if __name__ == '__main__':
    sys.exit(main())
