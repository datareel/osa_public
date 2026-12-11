#!/bin/bash
#
# The OSA SIP next-day runner scan (python/osa_sip/osa_sip/nextday_scan.py): after the close (16:05, scan) and after
# hours (20:00, scan + review of the previous night's list), a ranked "tomorrow long" watch list with entry levels
# for the pre-market: screeners/sip/nextday/nextday_watchlist.csv / .json; learning records in
# screeners/sip/validation/nextday/learning.jsonl. NOT installed: the crontab lines are commented out.
#
#   osa_sip_nextday_scan.sh scan [--phase close|after]     osa_sip_nextday_scan.sh review
#   osa_sip_nextday_scan.sh replay --start D --end D [--options]
#
# Python (11/23/2026: osa_public is Python; no nextday.<core> switch file). The C++ twin is osa_prod's
# (osa_sip_nextday); OSA_SIP_NEXTDAY=cpp in the environment runs it as a parity check only (nextday_scan.py).
#
# NOTICE: Output is a rules based estimate from past bars. It is not financial advice.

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
source ${OSA_PUBLIC_REPO}/automate/osa_market_keys.sh    # the Alpaca market data key (stock + OPRA bars)

CMD=${1:-scan}
shift
STAMP=$(date +%Y%m%d_%H%M%S)
LOGFILE=${OSAlogs}/osa_sip_nextday_scan_${CMD}_${STAMP}.log
echo "Starting the OSA SIP next-day scan (${CMD}) at $(date +"%m/%d/%Y %I:%M:%S %p %Z")" | tee ${LOGFILE}
nice -n 19 ${OSA_PYTHON:-python3} ${OSA_PYTHON_HOME}/osa_sip/osa_sip_nextday_scan.py ${CMD} --data-dir ${OSA_DATA} "$@" 2>&1 | tee -a ${LOGFILE}
RC=${PIPESTATUS[0]}
echo "Finished at $(date +"%m/%d/%Y %I:%M:%S %p %Z") exit ${RC}" | tee -a ${LOGFILE}
exit ${RC}
