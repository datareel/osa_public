#!/usr/bin/env python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
OSA trend analyzer.

  ./osa_tam_analyzer.py AAPL MSFT NVDA TSLA GME
  ./osa_tam_analyzer.py --tickers-file tickers.txt --log-level WARNING

Writes to ~/osa_data (or $OSA_DATA / --data-dir):
  logs/                                log files
  all_stocks/<TICKER>/                 CSV files, charts and <TICKER>.html for each ticker
  all_stocks/summary_reports/          all_stocks_summary.csv and all_stocks_summary.html

Run ./osa_tam_analyzer.py --help for every option.
NOTICE: Output is a rules based estimate from public market data. It is not financial advice.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import matplotlib  # noqa: E402

matplotlib.use('Agg')   # charts are only written to files

from osa_tam.cli import main  # noqa: E402

if __name__ == '__main__':
    sys.exit(main())
