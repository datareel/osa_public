#!/bin/bash
#
# run_osa_fam_model.sh - the OSA FAM long holds on osa_prod, in C++ (cpp/bin/osa_fam_hold: the company fundamentals,
# the trend lines and the company report pages too; only the raw Yahoo reads go through python/osa_yahoo, yfinance).
#
#   run_osa_fam_model.sh            the full run (cron 21:30 weekdays): the long holds top 10 and every watch list's
#                                   plans, the company reports, the pages; then the uploads and the update time
#   run_osa_fam_model.sh --follow   every hour of the session (cron :50 10-15, 16:20; 13:20 on early-close days)
#   other options go to the program (--user NAME, --no-watchlists, --watchlists-only, tickers ...)
#
# The data flags (automate/osa_data_flags.sh): a main core run, by hand or cron too, runs only when this repo may write
# screeners and fam (flags/writers/...); otherwise it logs why and exits 0.
# OSA_UPLOAD=0 skips the uploads. Exit codes: 0 done, 1 error, 2 done but some stocks could not be analyzed, 3 another
# run is active.
#
# NOTICE: Rules based estimate from public market data. It is not financial advice.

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
# a dev core (osa_hold_core.sh): its own root and params, the main core's bars of the slot, no upload
CORE=main
ARGS=()
while [ $# -gt 0 ]; do
    if [ "$1" = "--core" ]; then CORE=$2; shift 2; continue; fi
    ARGS+=("$1"); shift
done
set -- "${ARGS[@]}"
# the data flags (osa_data_flags.sh, design rule 11/18): who writes screeners and fam; a hand or cron call is gated the
# same as the manager's runs (a dev core writes only its own root, so it is not gated)
if [ "${CORE}" = "main" ]; then
    source ${OSA_REPO}/automate/osa_data_flags.sh
    osa_data_gate run_osa_fam_model write screeners fam || exit 0
fi
MAIN_VAR=${OSAvar}
BARS_ARGS=(--record-bars ${MAIN_VAR}/osa_hold/fam/bars_latest.json)
if [ "${CORE}" != "main" ]; then
    [[ "${CORE}" =~ ^[A-Za-z0-9_-]+$ ]] || { echo "ERROR - bad core name ${CORE}"; exit 64; }
    CORE_ROOT=${OSAdata}/cores/hold/fam/${CORE}
    [ -d ${CORE_ROOT} ] || { echo "ERROR - no core ${CORE} (osa_hold_core.sh init fam ${CORE})"; exit 64; }
    export OSA_HOLD_PARAMS=${MAIN_VAR}/osa_hold/fam/${CORE}/params.json
    BARS=${MAIN_VAR}/osa_hold/fam/bars_latest.json
    BARS_ARGS=()
    if [ -f ${BARS} ] && [ $(( $(date +%s) - $(stat -c %Y ${BARS}) )) -lt 21600 ]; then
        BARS_ARGS=(--bars-file ${BARS} --bars-fallback)
    fi
    export OSA_UPLOAD=0
    unset OSAlogs OSAvar OSAetc OSAproc OSAscreeners OSAprofiles OSAall_stocks OSAtam_work OSAdb
    export OSAdata=${CORE_ROOT}
    source ${OSA_REPO}/bash/env/set_vars.sh > /dev/null
    export OSA_DATA=${OSAdata}
fi
mkdir -p ${MAIN_VAR}/osa_hold/fam
BIN=${OSA_REPO}/cpp/bin/osa_fam_hold
if [ ! -x "${BIN}" ]; then
    echo "ERROR - ${BIN} is not built (cmake -S cpp -B cpp/build && cmake --build cpp/build --target osa_fam_hold)"
    exit 1
fi
FOLLOW=0
for ARG in "$@"; do
    [ "${ARG}" = "--follow" ] && FOLLOW=1
done
STAMP=$(date +%Y%m%d_%H%M%S)
mkdir -p ${OSAlogs}
if [ ${FOLLOW} -eq 1 ]; then
    LOGFILE=${OSAlogs}/osa_fam_follow_${STAMP}.log
    WHAT="Following the OSA FAM long hold plans (C++)"
else
    LOGFILE=${OSAlogs}/osa_fam_long_holds_${STAMP}.log
    WHAT="Starting the OSA FAM long holds (C++)"
fi
START=$(date +%s)
echo "${WHAT} at $(date +"%m/%d/%Y %I:%M:%S %p %Z")" | tee ${LOGFILE}
"${BIN}" --data-dir ${OSAdata} "${BARS_ARGS[@]}" "$@" 2>&1 | tee -a ${LOGFILE}
RC=${PIPESTATUS[0]}
case ${RC} in
    0) ;;
    2) echo "WARNING - Done, but some stocks could not be analyzed" | tee -a ${LOGFILE} ;;
    3) echo "INFO - Another run is active, exiting with no action taken" | tee -a ${LOGFILE}; exit 3 ;;
    *) echo "ERROR - The long hold run failed (exit code ${RC})" | tee -a ${LOGFILE}; exit ${RC} ;;
esac
if [ ${FOLLOW} -eq 0 ] && [ "${CORE}" = "main" ]; then
    date +%s > ${OSAall_stocks}/.osa_fam_last_update.txt.tmp && \
        mv -f ${OSAall_stocks}/.osa_fam_last_update.txt.tmp ${OSAall_stocks}/osa_fam_last_update.txt
    if [ $? -ne 0 ]; then
        echo "ERROR - Could not write ${OSAall_stocks}/osa_fam_last_update.txt" | tee -a ${LOGFILE}
        RC=1
    fi
fi
if [ "${OSA_UPLOAD:-1}" != "0" ]; then
    source ${OSA_REPO}/automate/osa_upload.sh
    echo "Uploading the FAM data to the OSA website" | tee -a ${LOGFILE}
    FAILED=0
    osa_upload ${OSAscreeners}/fam screeners --exclude=archive || FAILED=$((FAILED + 1))
    osa_upload ${OSAprofiles} . --exclude=archive || FAILED=$((FAILED + 1))
    if [ ${FOLLOW} -eq 0 ]; then
        # fam keeps the same retention on the website as here (personal 12/02): dated files moved to archive/ here are
        # deleted on the server too (--delete-after; archive/ is never deleted)
        osa_upload ${OSAdata}/fam . --exclude=archive --delete-after || FAILED=$((FAILED + 1))
        if [ ${FAILED} -eq 0 ]; then   # the update time only after the data, so it never claims data that is not there
            osa_upload ${OSAall_stocks}/osa_fam_last_update.txt all_stocks || FAILED=$((FAILED + 1))
        fi
    fi
    if [ ${FAILED} -ne 0 ]; then
        echo "ERROR - ${FAILED} upload(s) failed, the website shows the previous data" | tee -a ${LOGFILE}
        RC=1
    fi
fi
echo "Finished at $(date +"%m/%d/%Y %I:%M:%S %p %Z"), run time $(( $(date +%s) - START ))s" | tee -a ${LOGFILE}
exit ${RC}
