# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The plan engine of OSA TAM (swing trades) and OSA FAM (long holds), shared by both models; a port of the OCA
TAM / FAM plan engine (open_crypto python/oca_cip/oca_cip/hold) to US stocks.

A model (python/osa_tam/osa_tam/swing.py, python/osa_fam/osa_fam/longhold.py) scores stocks and proposes
levels. This package turns the levels into a dated plan (an entry zone with a buy-by time, average-down
levels, sell points with expected dates, a stop, time limits), keeps every plan in a plan book, follows it
hour by hour on the regular session bars (fills, sells, stop), raises the model's sell warnings with the
time they fired, and writes the pages:

  market_days.py  trading days, NYSE holidays, the 16:00 ET daily close and the weekly close
  data.py         daily, weekly and hourly bars (batch downloads of the whole pool)
  universe.py     the stock pool (saved screener tables, the screener subscription, Nasdaq, a seed list)
  plans.py        plan creation, tracking and the plan book
  profiles.py     profiles/<user>/watchlists/*.txt (the default user is openstock)
  report.py       the HTML pages (top 10, open plans, closed plans, watch lists)
  run.py          one model run (full or follow): pool, analysis, top 10, plans, watch lists, files
  cli.py          the shared command line

NOTICE: Output is a rules based estimate from public market data. It is not financial advice.
"""

__version__ = '1.0.0'
