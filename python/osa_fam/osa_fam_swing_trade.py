#!/usr/bin/env python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The original OSA swing trade analysis, as a command line tool (it is no longer on the FAM web pages).

  ./osa_fam_swing_trade.py AAPL MSFT          print the analysis of each ticker
  ./osa_fam_swing_trade.py -q AAPL MSFT       only the score lines
  ./osa_fam_swing_trade.py -o ~/sta AAPL      also write AAPL_swing_trade_analysis_<stamp>.txt into ~/sta

The text keeps its sts_csv1 / sts_csv2 lines, so bash/queries/get_swing_trade_analysis.sh style searches
keep working on the saved files.

Run ./osa_fam_swing_trade.py --help for every option.
NOTICE: Output is a rules based estimate from public company data. It is not financial advice.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from osa_fam.swing_trade_cli import main  # noqa: E402

if __name__ == '__main__':
    sys.exit(main())
