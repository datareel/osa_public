#!/bin/bash
#
# osa_sip_asset_names.sh - the trader's ETF guard name cache, nightly 20:40 (cpp/bin/osa_asset_names refresh):
# every active US equity / ETF name from Alpaca -> var/osa_sip_run_cpp/asset_names.json (a short answer never replaces it).

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

if [ -z "${TZ}" ]; then
    export TZ="America/New_York"
fi
if [ -z "${OSA_REPO}" ]; then
    export OSA_REPO=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
fi
source ${OSA_REPO}/bash/env/set_vars.sh > /dev/null
# the data flags (osa_data_flags.sh): who downloads the primary data
source ${OSA_REPO}/automate/osa_data_flags.sh
osa_data_gate osa_sip_asset_names download || exit 0
export OSA_DATA=${OSAdata}
unset OSA_CORE OSA_CORE_MAIN_DATA
mkdir -p ${OSAlogs}
source ${OSA_REPO}/automate/osa_market_keys.sh    # the Alpaca key (environment only)
LOGFILE=${OSAlogs}/osa_sip_asset_names_$(date +%Y%m%d_%H%M%S).log
echo "asset names: engine cpp (osa_prod)" | tee -a ${LOGFILE}
${OSA_REPO}/cpp/bin/osa_asset_names refresh --data "${OSA_DATA}" "$@" 2>&1 | tee -a ${LOGFILE}
exit ${PIPESTATUS[0]}
