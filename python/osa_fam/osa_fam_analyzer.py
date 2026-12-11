#!/usr/bin/env python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
OSA FAM fundamental analysis.

  ./osa_fam_analyzer.py AAPL MSFT NVDA
  ./osa_fam_analyzer.py --watchlists              every ticker of ~/osa_data/profiles/*/watchlists
  ./osa_fam_analyzer.py -f my_list.txt

Writes to ~/osa_data/fam (or $OSA_DATA / --data-dir):
  <TICKER>/<TICKER>.html                         report with the FAM score, every check and the
                                                 toxic asset checks
  summary_reports/fam_summary.html               sortable summary of every ticker

The FAM long holds top 10 is osa_fam_long_holds.py; the original swing trade analysis is
osa_fam_swing_trade.py.

Run ./osa_fam_analyzer.py --help for every option.
NOTICE: Output is a rules based estimate from public company data. It is not financial advice.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from osa_fam.cli import main  # noqa: E402

if __name__ == '__main__':
    sys.exit(main())
