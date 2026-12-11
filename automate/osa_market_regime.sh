#!/bin/bash
#
# The shared market regime (python/osa_sip/osa_sip/market_regime.py): how far the S&P 500 (SPY adjusted closes)
# closes under its 2 year high - bull (< 10%), correction (10-20%), bear (>= 20%). One Alpaca daily bars call
# in Python (osa_sip/alpaca_bars.py), then $OSAvar/market_regime/regime.json, which SIP, the SIP trader, TAM, FAM and the
# cockpit read. Live config: $OSAvar/market_regime/config.json (thresholds, high_sessions, override). Options go to
# `python -m osa_sip.market_regime refresh` (e.g. --bars FILE, --out DIR).
#
# Cron (commented in osa_models_prod2.crontab until the owner installs it): 25 20 * * mon-fri, after the 20:00 run.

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
export OSA_DATA=${OSAdata}
source ${OSA_PUBLIC_REPO}/automate/osa_market_keys.sh    # the Alpaca market data key (environment only)

STAMP=$(date +%Y%m%d_%H%M%S)
LOGFILE=${OSAlogs}/osa_market_regime_${STAMP}.log
cd ${OSA_PYTHON_HOME}/osa_sip || exit 1
${OSA_PYTHON:-python3} -m osa_sip.market_regime refresh --data "${OSA_DATA}" "$@" 2>&1 | tee ${LOGFILE}
exit ${PIPESTATUS[0]}
