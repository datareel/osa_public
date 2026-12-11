#!/bin/bash
#
# The SIP premium list (python/osa_sip/osa_sip/premium_policy.py): the seed list (the params file's sip.premium_seed)
# and every stock of the newest SIP run's universe passing the premium numbers (price >= sip.premium_min_price, 14 day
# ATR >= sip.premium_min_atr_usd dollars, average dollar volume >= sip.premium_min_dollar_volume, market cap >=
# sip.premium_min_market_cap), checked on their daily bars (one Alpaca daily bars request in Python, osa_sip/alpaca_bars.py),
# up to sip.premium_max -> ${OSA_DATA}/var/osa_sip_run_cpp/premium_effective.json, which every SIP run reads (premium
# spots, price tiers). A missing or stale (> sip.premium_max_age_hours) file means the seed list. Refuses a fetch in
# market hours (09:30-16:00 ET). Options go to `python -m osa_sip.premium_policy refresh` (e.g. --bars FILE, --out DIR).
#
# Cron (osa_models_prod2.crontab): 35 20 * * mon-fri, after the 20:00 run and the 20:30 ETF list.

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
if [ ! -f ${OSA_PUBLIC_REPO}/bash/env/set_vars.sh ]; then
    echo "ERROR - Missing ENV cfg file: ${OSA_PUBLIC_REPO}/bash/env/set_vars.sh"
    exit 1
fi
source ${OSA_PUBLIC_REPO}/bash/env/set_vars.sh > /dev/null
# the data flags (osa_data_flags.sh, design rule 11/18): who downloads the primary data
source "$(dirname "${BASH_SOURCE[0]}")/osa_data_flags.sh"       # osa_public's own copy: this repo is "osa_public"
osa_data_gate osa_sip_premium_list download || exit 0
export OSA_DATA=${OSAdata}
source ${OSA_PUBLIC_REPO}/automate/osa_market_keys.sh    # the Alpaca market data key (environment only)

STAMP=$(date +%Y%m%d_%H%M%S)
LOGFILE=${OSAlogs}/osa_sip_premium_list_${STAMP}.log
mkdir -p "${OSAlogs}"

# Python only (11/23/2026: osa_public is Python; the C++ twin and its switch are osa_prod's)

cd ${OSA_PYTHON_HOME}/osa_sip || exit 1
${OSA_PYTHON:-python3} -m osa_sip.premium_policy refresh --data "${OSA_DATA}" "$@" 2>&1 | tee -a ${LOGFILE}
exit ${PIPESTATUS[0]}
