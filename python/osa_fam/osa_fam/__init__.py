# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""OSA FAM (Open Stock Analysis Fundamental Analysis Model), Datareel Software Development.

Scores company fundamentals 0-100: profitability (EPS, EPS growth, return on equity, net margin),
valuation (forward P/E, PEG, price / book, EV / EBITDA), financial health (debt to equity, current
ratio, free cash flow), growth (revenue and earnings) and the analyst view (price target upside,
recommendation), and flags toxic assets. Writes CSV files and HTML reports under ~/osa_data/fam.

  longhold.py      the FAM long holds: the best 10 stocks to buy and hold for months or years, with dated
                   plans (python/osa_hold), and the same for every watch list under its profile
  pipeline.py      the per-company reports (osa_fam_analyzer.py)
  legacy.py        the original OSA swing trade analysis, a command line tool only (osa_fam_swing_trade.py)

NOTICE: Output is a rules based estimate from public company data. It is not financial advice.
"""

__version__ = "1.0.0"
