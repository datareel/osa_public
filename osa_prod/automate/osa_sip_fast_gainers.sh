#!/bin/bash
#
# osa_sip_fast_gainers.sh - the SIP 5 minute gainer pickup in C++ (cpp/bin/osa_sip_fast_gainers): one light pass, the
# Alpaca SIP gainers scan only (no Finviz request). The SIP process manager runs it every fast_gainers_every_min (5)
# minutes inside the cadence windows, never during a SIP run; a pass that finds a new top gainer (one the last full
# run did not analyze) writes $OSA_SIP_MANAGER_DIR/fast_gainers/wake.json and the manager starts a full run right away.
# Options go to the program (--out DIR, --top N, --min-move F, --daytrade-gainers N, --alpaca-gainers-min-price F,
# --alpaca-gainers-min-dollar-volume F). Production core only. Nothing is uploaded here: the full run publishes.
#
# NOTICE: Rules based automation from public market data. It is not financial advice.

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
ARGS=()
while [ $# -gt 0 ]; do
    if [ "$1" == "--core" ]; then
        if [ -n "$2" ] && [ "$2" != "main" ]; then
            echo "ERROR: osa_prod runs the production core only (dev cores: osa_public's osa_sip_fast_gainers.sh)"
            exit 64
        fi
        shift 2
        continue
    fi
    ARGS+=("$1")
    shift
done
source ${OSA_REPO}/automate/osa_market_keys.sh          # the Alpaca market data key (environment only)
BIN=${OSA_REPO}/cpp/bin/osa_sip_fast_gainers
if [ ! -x "${BIN}" ]; then
    echo "ERROR - ${BIN} is not built (cmake -S cpp -B cpp/build && cmake --build cpp/build --target osa_sip_fast_gainers)"
    exit 1
fi
START=$(date +%s)
echo "$(date +"%m/%d/%Y %I:%M:%S %p %Z") fast gainers pass"
"${BIN}" --data-dir ${OSA_DATA} "${ARGS[@]}"
RC=$?
echo "$(date +"%m/%d/%Y %I:%M:%S %p %Z") done, exit ${RC}, $(( $(date +%s) - START ))s"
exit ${RC}
