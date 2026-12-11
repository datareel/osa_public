#!/usr/bin/env python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The OSA SIP 5 minute gainer pickup (osa_sip/fast_gainers.py): one light pass, the Alpaca SIP gainers scan only.

    osa_sip_fast_gainers.py [--data-dir DIR] [--out DIR] [--top N] [--min-move F] [--log-level LEVEL]

The SIP process manager runs it (automate/osa_sip_fast_gainers.sh) every 5 minutes between the full runs; a pass
that finds a new top gainer makes the manager start a full run right away.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from osa_sip.fast_gainers import main  # noqa: E402

if __name__ == '__main__':
    sys.exit(main())
