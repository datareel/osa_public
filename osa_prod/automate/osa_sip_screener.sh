#!/bin/bash
#
# osa_sip_screener.sh - one SIP run (cpp/bin/osa_sip_driver: the screens to the published lists, the public pages and
# the Finviz check), then the last update stamp and the website upload (in the background under the SIP manager, one
# at a time) and the forecast cone upload. The options go to osa_sip_driver (the analyzer's options).
#
# Exit: the driver's (0 ok, 2 published with failed tickers, 3 another run holds the lock, 1 failed), 1 when the
# stamp could not be written.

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
if [ ! -f ${OSA_REPO}/bash/env/set_vars.sh ]; then
    echo "ERROR - Missing ENV cfg file: ${OSA_REPO}/bash/env/set_vars.sh"
    exit 1
fi
source ${OSA_REPO}/bash/env/set_vars.sh > /dev/null
export OSA_DATA=${OSAdata}
# the production core, or a production candidate whose manager activated it (OSA_CORE_MAIN_DATA another root)
if [ -z "${OSA_CORE_MAIN_DATA}" ] || [ "$(realpath -m "${OSA_CORE_MAIN_DATA}")" == "$(realpath -m "${OSAdata}")" ]; then
    unset OSA_CORE OSA_CORE_MAIN_DATA
fi
source ${OSA_REPO}/automate/osa_market_keys.sh            # the Alpaca market data key (drsecrets news on backup)
STAMP=$(date +%Y%m%d_%H%M%S)
LOGFILE=${OSAlogs}/osa_sip_screener_${STAMP}.log
START=$(date +%s)
echo "Starting the OSA SIP stocks in play screener at $(date +"%m/%d/%Y %I:%M:%S %p %Z")" | tee ${LOGFILE}
${OSA_REPO}/cpp/bin/osa_sip_driver "$@" 2>&1 | tee -a ${LOGFILE}
RC=${PIPESTATUS[0]}
case ${RC} in
    0) ;;
    2) echo "WARNING - Done, but some tickers could not be analyzed" | tee -a ${LOGFILE} ;;
    3) echo "INFO - Another run is active, exiting with no action taken" | tee -a ${LOGFILE}; exit 3 ;;
    5) echo "WARNING - The run finished but no stock was scored: nothing published" | tee -a ${LOGFILE}; exit 5 ;;
    *) echo "ERROR - The analysis failed (exit code ${RC})" | tee -a ${LOGFILE}; exit ${RC} ;;
esac
date +%s > ${OSAall_stocks}/.osa_sip_last_update.txt.tmp && \
    mv -f ${OSAall_stocks}/.osa_sip_last_update.txt.tmp ${OSAall_stocks}/osa_sip_last_update.txt
if [ $? -ne 0 ]; then
    echo "ERROR - Could not write ${OSAall_stocks}/osa_sip_last_update.txt" | tee -a ${LOGFILE}
    RC=1
fi
function osa_sip_upload_all {
    local UP1 UP2
    source ${OSA_REPO}/automate/osa_upload.sh
    echo "Uploading the SIP data to the OSA website" | tee -a ${LOGFILE}
    osa_upload ${OSAscreeners} . --exclude=archive --exclude=finviz_check
    UP1=$?
    UP2=1
    if [ ${UP1} -eq 0 ]; then   # the update time only after the data, so it never claims data that is not there
        osa_upload ${OSAall_stocks}/osa_sip_last_update.txt all_stocks
        UP2=$?
    fi
    if [ ${UP1} -ne 0 ] || [ ${UP2} -ne 0 ]; then
        echo "ERROR - Upload failed (rsync exit codes ${UP1} and ${UP2}), the website shows the previous data" | tee -a ${LOGFILE}
        return 1
    fi
    return 0
}
if [ "${OSA_UPLOAD:-1}" != "0" ]; then
    if [ -n "${OSA_SIP_PROGRESS_FILE}" ]; then
        printf '{"stage": "upload", "pid": %d, "time": %d}\n' $$ "$(date +%s)" > "${OSA_SIP_PROGRESS_FILE}.$$.tmp" &&
            mv -f "${OSA_SIP_PROGRESS_FILE}.$$.tmp" "${OSA_SIP_PROGRESS_FILE}"
    fi
    if [ -n "${OSA_SIP_PROGRESS_FILE}" ] && [ "${OSA_SIP_UPLOAD_DETACH:-1}" != "0" ]; then
        UPLOAD_LOG=${OSAlogs}/osa_sip_end_upload.log
        UPLOAD_LOCK=${OSAvar:-${OSAdata}/var}/osa_sip_end_upload.lock
        mkdir -p "$(dirname "${UPLOAD_LOCK}")"
        set -m      # the background job gets its own process group: the manager's clean-up of this run leaves it
        (
            exec 9> "${UPLOAD_LOCK}"
            if ! flock -n 9; then
                echo "$(date '+%F %T') ${STAMP}: the previous upload is still running: this run's upload skipped (the next one carries it)"
                exit 0
            fi
            echo "$(date '+%F %T') ${STAMP}: upload started"
            LOGFILE=""
            osa_sip_upload_all
            echo "$(date '+%F %T') ${STAMP}: upload ended, exit $?"
        ) < /dev/null >> "${UPLOAD_LOG}" 2>&1 &
        UPLOAD_PID=$!
        set +m
        echo "Upload of the SIP data started in the background (pid ${UPLOAD_PID}, log ${UPLOAD_LOG})" | tee -a ${LOGFILE}
    else
        osa_sip_upload_all || RC=1
    fi
    CONE_ON=$(echo "${OSA_SIP_CONE:-}" | tr 'A-Z' 'a-z')
    if [ "${CONE_ON}" == "on" ] || { [ -z "${CONE_ON}" ] && [ -f "${OSAvar}/osa_sip_run_cpp/cone.on" ]; }; then
        nohup setsid ${OSA_REPO}/automate/osa_sip_cone_upload.sh --wait-newer ${START} \
            >> ${OSAlogs}/osa_sip_cone_upload.log 2>&1 < /dev/null &
        echo "Forecast cone upload started in the background (log ${OSAlogs}/osa_sip_cone_upload.log)" | tee -a ${LOGFILE}
    fi
fi
echo "Finished at $(date +"%m/%d/%Y %I:%M:%S %p %Z"), run time $(( $(date +%s) - START ))s" | tee -a ${LOGFILE}
exit ${RC}
