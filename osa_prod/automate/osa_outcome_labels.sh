#!/bin/bash
#
# osa_outcome_labels.sh - the outcome labels of the session gainers and losers (cpp/bin/osa_outcome_labels): what
# each record's next session did, on Alpaca SIP 1 minute bars -> screeners/sip/labels/<day>.jsonl. Cron 20:12.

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
export OSA_DATA=${OSAdata}
export OSAvar
source ${OSA_REPO}/automate/osa_market_keys.sh    # the Alpaca market data key (environment only)
mkdir -p ${OSAlogs}
${OSA_REPO}/cpp/bin/osa_outcome_labels "$@" 2>&1 | tee -a ${OSAlogs}/osa_outcome_labels.log
exit ${PIPESTATUS[0]}
