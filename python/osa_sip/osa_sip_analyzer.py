#!/usr/bin/env python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
OSA SIP stocks in play screener.

  ./osa_sip_analyzer.py                        screen the market (Finviz, Yahoo as fallback)
  ./osa_sip_analyzer.py --source yahoo         Yahoo's most active, gainers and losers lists only
  ./osa_sip_analyzer.py --source none AMC GME  only the given tickers

Writes to ~/osa_data/screeners/sip (or $OSA_DATA / --data-dir):
  reports/sip_report.html      top 10 long, top 10 short and every analyzed stock
  reports/sip_candidates.csv   every measure and score of the analyzed stocks
  watchlists/sip_top10.txt     the top tickers as a watch list

Run ./osa_sip_analyzer.py --help for every option.
NOTICE: Output is a rules based estimate from public market data. It is not financial advice.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from osa_sip.cli import main  # noqa: E402

if __name__ == '__main__':
    sys.exit(main())
