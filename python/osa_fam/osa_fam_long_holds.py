#!/usr/bin/env python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
OSA FAM long holds (Open Stock Analysis Fundamental Analysis Model) by Datareel Software Development.

The best 10 stocks to buy and hold for months or years among the largest US companies. Each pick has a dated
plan (an accumulation zone with a buy-by time, average-down levels, sell points with expected dates, a
weekly-close stop, quarterly reviews) that is followed hour by hour through the session, with sell warnings
that show when it is time to sell. Every watch list under ~/osa_data/profiles/<user>/watchlists (default user
openstock) gets the same analysis, kept under that profile.

  ./osa_fam_long_holds.py                      the top 10 and every watch list (a full run, after the close)
  ./osa_fam_long_holds.py --follow             move the plans on the latest hourly bars
  ./osa_fam_long_holds.py --user openstock     only that profile's watch lists
  ../../automate/osa_fam_long_holds.sh         the cron entry: long holds and upload

Output under ~/osa_data/screeners/fam/reports (fam_top10.html, fam_top10.csv, fam_plans.json ...),
~/osa_data/profiles/<user>/reports/fam (one page, CSV file and plan book per watch list) and the company
fundamentals report of each stock shown, ~/osa_data/fam/<TICKER>/<TICKER>.html.

Run ./osa_fam_long_holds.py --help for every option.
NOTICE: Output is a rules based estimate from public market and company data. It is not financial advice.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'osa_hold'))

from osa_fam.longhold_cli import main  # noqa: E402

if __name__ == '__main__':
    sys.exit(main())
