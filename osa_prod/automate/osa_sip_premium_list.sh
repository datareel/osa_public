#!/bin/bash
#
# osa_sip_premium_list.sh - the SIP premium list, nightly 20:35 (cpp/bin/osa_premium_inputs: the params and the newest run's universe;
# cpp/bin/osa_premium_list refresh --inputs)
# -> var/osa_sip_run_cpp/premium_effective.json.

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
osa_data_gate osa_sip_premium_list download || exit 0
export OSA_DATA=${OSAdata}
unset OSA_CORE OSA_CORE_MAIN_DATA
mkdir -p ${OSAlogs}
source ${OSA_REPO}/automate/osa_market_keys.sh    # the Alpaca market data key (environment only)
LOGFILE=${OSAlogs}/osa_sip_premium_list_$(date +%Y%m%d_%H%M%S).log
echo "premium list: engine cpp (osa_prod)" | tee -a ${LOGFILE}
INPUTS=${OSAvar}/osa_sip_run_cpp/.premium_inputs.$$.json
${OSA_REPO}/cpp/bin/osa_premium_inputs --data "${OSA_DATA}" > ${INPUTS} || { echo "ERROR - osa_premium_inputs failed" | tee -a ${LOGFILE}; rm -f ${INPUTS}; exit 1; }
${OSA_REPO}/cpp/bin/osa_premium_list refresh --data "${OSA_DATA}" --inputs ${INPUTS} "$@" 2>&1 | tee -a ${LOGFILE}
RC=${PIPESTATUS[0]}
rm -f ${INPUTS}
exit ${RC}
