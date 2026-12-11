#!/bin/bash
#
# osa_sip_etf_list.sh - the SIP day trade ETF list, nightly 20:30 (cpp/bin/osa_sip_etf_list refresh): the 3x pool's
# daily bars -> var/osa_sip_run_cpp/etf_effective.json. Refuses a fetch in market hours (09:30-16:00 ET).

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
osa_data_gate osa_sip_etf_list download || exit 0
export OSA_DATA=${OSAdata}
unset OSA_CORE OSA_CORE_MAIN_DATA
mkdir -p ${OSAlogs}
source ${OSA_REPO}/automate/osa_market_keys.sh    # the Alpaca market data key (environment only)
LOGFILE=${OSAlogs}/osa_sip_etf_list_$(date +%Y%m%d_%H%M%S).log
${OSA_REPO}/cpp/bin/osa_sip_etf_list refresh --data "${OSA_DATA}" "$@" 2>&1 | tee ${LOGFILE}
exit ${PIPESTATUS[0]}
