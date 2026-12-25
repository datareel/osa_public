# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""hold_data: the TAM swing / FAM long hold plan data service (file readers only, no network).

  pool       stock_pool(): the stock pool from the saved screener tables or the seed list (a clean API others use)
  models     the TAM and FAM models: rows, plan levels, sell warnings, the parameter tables
  plan       the plan book: issue, follow on hourly bars, warnings, close, retire
  pages      the top 10, watch list and public pages
  famreport  the FAM company reports and the fundamentals summary
  run        run_hold(RunConfig): one full / follow / watch list run
  cli        python3 -m osa.data.hold_data.cli tam|fam run|follow|watchlists ...
"""
