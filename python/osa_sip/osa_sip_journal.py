#!/usr/bin/env python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
# ----------------------------------------------------------- #
# osa_sip_journal.py: the trading journal's scorer (osa_sip/journal.py): how each refused stock did afterwards,
# the rule scorecard and the missed session list picks, for the cockpit window (cpp/bin/osa_cockpit).
# Internal only: nothing is uploaded.
#
#   osa_sip_journal.py                       score 10/26 .. today once
#   osa_sip_journal.py --loop 300            again every 5 minutes
#   osa_sip_journal.py --from 2026-11-02 --out /tmp/journal
# ----------------------------------------------------------- #
import os
import sys

_here = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _here)
sys.path.insert(0, os.path.join(os.path.dirname(_here), 'osa_news'))

from osa_sip.journal import main  # noqa: E402

if __name__ == '__main__':
    sys.exit(main())
