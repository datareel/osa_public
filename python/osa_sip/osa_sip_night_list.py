#!/usr/bin/env python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The OSA SIP overnight list (osa_sip/night_list.py): one pass, 20:00-04:00 ET on the nights Webull trades.

    osa_sip_night_list.py [--data-dir DIR] [--force] [--log-level LEVEL]

The SIP process manager runs it (automate/osa_sip_night_list.sh) every 30 minutes and on each news wake.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from osa_sip.night_list import main  # noqa: E402

if __name__ == '__main__':
    sys.exit(main())
