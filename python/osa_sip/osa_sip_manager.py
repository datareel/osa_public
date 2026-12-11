#!/usr/bin/env python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
OSA SIP process manager: starts the SIP runs (instead of cron), one at a time, with a run landing
exactly at the 9:30 open and the 16:00 close. Standard library only (Python 3.6+).

  ./osa_sip_manager.py start | stop [--wait SEC] | status | run [full|fast|slim] | pause | resume | plan

Normally started through automate/osa_sip_manager.sh, which sets up the OSA environment.
See osa_sip/manager.py for how runs are scheduled.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from osa_sip.manager import main  # noqa: E402

if __name__ == '__main__':
    sys.exit(main())
