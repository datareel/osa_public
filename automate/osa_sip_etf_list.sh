#!/bin/bash
#
# The SIP day trade ETF list (python/osa_sip/osa_sip/etf_policy.py): ranks the 3x ETF pool (the params file's
# sip.etf_pool_3x) by speed on its daily bars (one Alpaca daily bars request in Python, osa_sip/alpaca_bars.py) and writes
# ${OSA_DATA}/var/osa_sip_run_cpp/etf_effective.json, which every SIP run and the SIP trader read. A missing or
# stale (> sip.etf_max_age_hours) file means only sip.etf_allowlist ETFs are day traded. Refuses a fetch in market
# hours (09:30-16:00 ET). Options go to `python -m osa_sip.etf_policy refresh` (e.g. --bars FILE, --out DIR).
#
# Cron (commented in osa_models_prod2.crontab until the owner installs it): 30 20 * * mon-fri, after the 20:00 run.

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
osa_data_gate osa_sip_etf_list download || exit 0
export OSA_DATA=${OSAdata}
source ${OSA_PUBLIC_REPO}/automate/osa_market_keys.sh    # the Alpaca market data key (environment only)

STAMP=$(date +%Y%m%d_%H%M%S)
LOGFILE=${OSAlogs}/osa_sip_etf_list_${STAMP}.log
cd ${OSA_PYTHON_HOME}/osa_sip || exit 1
${OSA_PYTHON:-python3} -m osa_sip.etf_policy refresh --data "${OSA_DATA}" "$@" 2>&1 | tee ${LOGFILE}
exit ${PIPESTATUS[0]}
