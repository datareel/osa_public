#!/bin/bash
#
# The OSA SIP 5 minute gainer pickup (python/osa_sip/osa_sip/fast_gainers.py): one light pass, the Alpaca SIP
# gainers scan only (no Finviz request). The SIP process manager runs it every fast_gainers_every_min (5) minutes
# inside the cadence windows, never during a SIP run; a pass that finds a new top gainer (one the last full run did
# not analyze) writes $OSA_SIP_MANAGER_DIR/fast_gainers/wake.json and the manager starts a full run right away.
# Options go to osa_sip_fast_gainers.py (--out DIR, --top N, --min-move F). Nothing is uploaded here: the full
# run publishes.
#
# NOTICE: Output is a rules based estimate from market data. It is not financial advice.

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
source ${OSA_PUBLIC_REPO}/automate/osa_core_env.sh "$@" || exit 64
source ${OSA_PUBLIC_REPO}/automate/osa_market_keys.sh    # the Alpaca market data key (drsecrets news on AWS)

START=$(date +%s)
echo "$(date +"%m/%d/%Y %I:%M:%S %p %Z") fast gainers pass"
${OSA_PYTHON:-python3} ${OSA_PYTHON_HOME}/osa_sip/osa_sip_fast_gainers.py --data-dir ${OSA_DATA} "$@"
RC=$?
echo "$(date +"%m/%d/%Y %I:%M:%S %p %Z") done, exit ${RC}, $(( $(date +%s) - START ))s"
exit ${RC}
