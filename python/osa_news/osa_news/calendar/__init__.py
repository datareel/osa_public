# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The calendar branch's input (docs/design/osa_news_branches.md, "calendar"): scheduled macro releases, FOMC
meetings and company earnings, one JSONL file per scheduled ET day (entries.py), which osa_news_db turns into
CalendarDay / CalendarEntry objects under each NewsDay.

  python -m osa_news.calendar fetch [--out DIR] [--days N] [--sources fomc,bea,census,bls_file,finnhub,finnhub_economic,fred]
  python -m osa_news.calendar show DAY [--out DIR]

BLS's schedule (CPI, PPI, jobs, JOLTS): bls.gov refuses automated clients, so a person saves it from a browser into
<out>/inputs/: the calendar file https://www.bls.gov/schedule/news_release/bls.ics as bls.ics (or a release's page,
e.g. cpi.htm). bls_file reads them from disk; no request. Re-save after BLS changes its dates (a shutdown).

Run a few times a day at most (cron line commented in the OSA block until the install). Keys come from the
environment only (osa_keys.sh news: FINNHUB_API_KEY; FRED_API_KEY when it exists): FRED is skipped without it.
"""
