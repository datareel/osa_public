#!/usr/bin/env python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
OSA TAM watch list report: the trend summary table for the tickers of one watch list.

  ./osa_tam_watchlist_report.py --name "Space Exploration Stocks" \
      --output ~/osa_data/profiles/openstock/reports/space.html ASTS LUNR RKLB

Run osa_tam_analyzer.py for the tickers first. Run with --help for every option.
NOTICE: Output is a rules based estimate from public market data. It is not financial advice.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from osa_tam.watchlist import main  # noqa: E402

if __name__ == '__main__':
    sys.exit(main())
