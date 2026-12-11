#!/usr/bin/env python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The OSA SIP next-day runner scan (osa_sip/nextday_scan.py).

    osa_sip_nextday_scan.py scan   [--data-dir DIR] [--phase close|after] [--no-options]
    osa_sip_nextday_scan.py review [--data-dir DIR] [--day YYYY-MM-DD]
    osa_sip_nextday_scan.py replay [--data-dir DIR] --start D --end D [--options] [--write-odds]

automate/osa_sip_nextday_scan.sh runs it (crontab lines commented out until the owner sees the hit rates).
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from osa_sip.nextday_scan import main  # noqa: E402

if __name__ == '__main__':
    sys.exit(main())
