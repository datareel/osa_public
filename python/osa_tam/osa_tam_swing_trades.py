#!/usr/bin/env python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
OSA TAM swing trades (Open Stock Analysis Technical Analysis Model) by Datareel Software Development.

The best 10 stock swing trades: buy and hold for days, weeks, possibly months. Each pick has a dated plan (an
entry zone with a buy-by time, average-down levels, sell points with expected dates, a stop, a time stop) that
is followed hour by hour through the session, with sell warnings that show when it is time to sell. Every
watch list under ~/osa_data/profiles/<user>/watchlists (default user openstock) gets the same analysis, kept
under that profile.

  ./osa_tam_swing_trades.py                    the top 10 and every watch list (a full run, after the close)
  ./osa_tam_swing_trades.py --follow           move the plans on the latest hourly bars (every hour of the session)
  ./osa_tam_swing_trades.py --user openstock   only that profile's watch lists
  ./osa_tam_swing_trades.py --watchlists-only  only the watch lists
  ../../automate/run_osa_tam_model.sh          the cron entry: swing trades, detailed reports, upload

Output under ~/osa_data/screeners/tam/reports (tam_top10.html, tam_top10.csv, tam_plans.json ...) and
~/osa_data/profiles/<user>/reports/tam (one page, CSV file and plan book per watch list).

The detailed per-stock technical report (trend, options, gamma and short squeeze, catalysts) is
osa_tam_analyzer.py; the swing trade cards link to it.

Run ./osa_tam_swing_trades.py --help for every option.
NOTICE: Output is a rules based estimate from public market data. It is not financial advice.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from osa_tam.swing_cli import main  # noqa: E402

if __name__ == '__main__':
    sys.exit(main())
