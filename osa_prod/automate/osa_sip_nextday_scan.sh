#!/bin/bash
#
# osa_sip_nextday_scan.sh - the SIP next-day runner scan (cpp/bin/osa_sip_nextday): scan --phase close (16:05)
# and after (20:00), review (20:10); WATCH ONLY. replay --start D --end D [--options] [--write-odds] by hand: the rules
# on past days, --write-odds stores the odds the list shows (screeners/sip/validation/nextday/odds.json).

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
unset OSA_CORE OSA_CORE_MAIN_DATA
mkdir -p ${OSAlogs}
source ${OSA_REPO}/automate/osa_market_keys.sh    # the Alpaca market data key (stock + OPRA bars)
CMD=${1:-scan}
shift
LOGFILE=${OSAlogs}/osa_sip_nextday_scan_${CMD}_$(date +%Y%m%d_%H%M%S).log
echo "Starting the OSA SIP next-day scan (${CMD}) at $(date +"%m/%d/%Y %I:%M:%S %p %Z")" | tee ${LOGFILE}
START=$(date +%s)
nice -n 19 timeout ${OSA_SIP_NEXTDAY_TIMEOUT:-900} ${OSA_REPO}/cpp/bin/osa_sip_nextday ${CMD} --data-dir ${OSA_DATA} "$@" 2>&1 | tee -a ${LOGFILE}
RC=${PIPESTATUS[0]}
printf '{"at": "%s", "command": "%s", "engine": "cpp", "why": "osa_prod", "ok": %s, "error": "%s", "seconds": %d.0, "published": "cpp"}\n' \
    "$(date -Iseconds)" "${CMD}" "$([ ${RC} -eq 0 ] && echo true || echo false)" "$([ ${RC} -eq 0 ] || echo "exit ${RC}")" $(( $(date +%s) - START )) \
    >> ${OSAvar}/osa_sip_run_cpp/nextday_engine.jsonl
echo "Finished at $(date +"%m/%d/%Y %I:%M:%S %p %Z") exit ${RC}" | tee -a ${LOGFILE}
exit ${RC}
