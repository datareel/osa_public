#!/usr/bin/env python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
OSA SIP process checker: checks a day's SIP processing (the process manager's runs, their logs, the
SIP cron jobs, archiving, log rotation and purging) against the schedule. Writes a colored terminal
report, a CSV and a PNG under ~/osa_data/proc/admin/osa_process_checking/sip.

  ./osa_sip_process_check.py [--date YYYY-MM-DD|today|yesterday] [--days N] [--quiet]

Normally started through automate/osa_sip_process_check.sh, which sets up the OSA environment.
See osa_sip/proc_check.py for the checks.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from osa_sip.proc_check import main  # noqa: E402

if __name__ == '__main__':
    sys.exit(main())
