#!/bin/bash
#
# OSA SIP (Stocks In Play Model) runner - the cron entry point, named to match
# run_osa_tam_model.sh and run_osa_fam_model.sh. It wraps the worker osa_sip_screener.sh
# (which runs the analyzer, writes the update time and uploads to the website) with
# intraday-friendly defaults, and passes any extra options through to the analyzer.
#
# INTRADAY USE (Finviz Elite): run it every 30 minutes to refresh the day trade top 10 through the
# day. The model is time-aware - it plans for TODAY when it runs before 4:00 PM ET (pre-market and
# regular-hours runs), and for the NEXT trading day after 4:00 PM (after-hours runs). Each run also
# relearns the entry / peak / bounce time windows and the live "buy / chasing" state and redraws the
# per-pick and summary charts (osa_sip/intraday.py, charts.py), so you can see when to buy and when
# you are chasing. Each run refreshes the website; the archive and the learning database keep history.
#
# The universe comes from Finviz Elite (not rate limited); the 5 minute bars for the ~25 candidates
# come from Yahoo (yfinance), which can rate limit at a high cadence - pass --daytrade-candidates 15
# or lower the cron frequency if needed. Chase sensitivity: --chase-mode halfway (default) | target1 |
# atr. The charts and timing can be turned off with --no-charts / --no-intraday-timing.
#
# Defaults set here (override by passing options, which go to the analyzer):
#   --finviz-max-age 0.5   fetch a fresh Finviz Elite snapshot each run (reuse only within 30 min)
#   --keep-runs 60         keep more archived runs, since there are many per day
#
# Needs the Finviz Elite token in the environment (see get_market_data/README.md); source it in
# the crontab. Without a token the analyzer falls back to the free Nasdaq screener.
#
# Example crontab (America/New_York; `. automate/osa_keys.sh finviz` exports FINVIZ_AUTH_TOKEN from the secrets database):
#
#   CRON_TZ=America/New_York
#   # Validate yesterday's picks and rebuild the confidence model, before the first pre-market run
#   32 5  * * mon,tue,wed,thu,fri  . ~/git/osa_public/automate/osa_keys.sh finviz; ~/git/osa_public/automate/osa_sip_validate.sh &>/dev/null
#   # Every 30 minutes, pre-market (7:00) through after hours (to 18:45)
#   0,30 7-18 * * mon,tue,wed,thu,fri  . ~/git/osa_public/automate/osa_keys.sh finviz; ~/git/osa_public/automate/run_osa_sip_model.sh &>/dev/null
#   45 18    * * mon,tue,wed,thu,fri  . ~/git/osa_public/automate/osa_keys.sh finviz; ~/git/osa_public/automate/run_osa_sip_model.sh &>/dev/null
#
# A run that overlaps a still-running one exits 3 (the analyzer's run lock) and does nothing, so
# close-together runs are safe. Exit codes come from osa_sip_screener.sh / the analyzer: 0 done,
# 1 error, 2 done but some tickers failed, 3 another run active, 64 bad options.
#
# NOTICE: Output is a rules based estimate from public and subscription data. Not financial advice.

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

if [ -z "${TZ}" ]; then
    export TZ="America/New_York"
fi
if [ -z "${OSA_PUBLIC_REPO}" ]; then
    export OSA_PUBLIC_REPO=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
fi

# Intraday defaults first, so an explicit option passed to this script still overrides them.
exec ${OSA_PUBLIC_REPO}/automate/osa_sip_screener.sh --finviz-max-age 0.5 --keep-runs 60 "$@"
