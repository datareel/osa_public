#!/bin/bash
#
# run_osa_tam_model.sh - the OSA TAM runner on osa_prod.
#
#   run_osa_tam_model.sh --follow   every hour of the session: the active swing trade plans move on the latest hourly
#                                   bars (fills, sell points, stops) and the pages are written again, in C++
#                                   (cpp/bin/osa_tam_swing --follow), then uploaded
#   run_osa_tam_model.sh            the full run, after the close: the swing trades top 10 and every watch list's plans
#                                   (cpp/bin/osa_tam_swing), then the detailed technical reports of every watch list
#                                   ticker and every TAM / FAM top 10 ticker (automate/osa_tam_watchlists.sh -x:
#                                   cpp/bin/osa_tam_report; C++ only), then the swing pages again (a
#                                   follow run, so the cards link to those reports), then the uploads
#
# Cron (weekdays): full 20:30 and 03:00; --follow at :35 10-15 and 16:10 (13:10 on early-close days).
# The data flags (automate/osa_data_flags.sh): a main core run, by hand or cron too, runs only when this repo may write
# screeners (flags/writers/screeners); otherwise it logs why and exits 0.
# OSA_UPLOAD=0 skips the uploads. Exit codes: 0 done, 1 error, 2 done but some tickers were not processed, 3 another run
# is active.
#
# NOTICE: Rules based estimate from public market data. It is not financial advice.

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

CORE_ARGS=("$@")
FOLLOW=0
for A in "$@"; do [ "${A}" = "--follow" ] && FOLLOW=1; done
case "${1}" in
    --follow|--core) ;;
    "") ;;
    -h|--help) awk 'NR > 1 && /^#/ { sub(/^# ?/, ""); print; next } NR > 1 { exit }' "$0"; exit 0 ;;
    *) echo "ERROR - Unknown option: $1 (see --help)"; exit 1 ;;
esac
if [ -z "${TZ}" ]; then
    export TZ="America/New_York"
fi
if [ -z "${OSA_REPO}" ]; then
    export OSA_REPO=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
fi
source ${OSA_REPO}/bash/env/set_vars.sh > /dev/null
export OSA_DATA=${OSAdata}
# the Yahoo bars child (python/osa_yahoo) runs from osa_prod's python
set -- "${CORE_ARGS[@]}"
# a dev core (osa_hold_core.sh): its own root and params, the main core's bars of the slot, no upload
CORE=main
ARGS=()
while [ $# -gt 0 ]; do
    if [ "$1" = "--core" ]; then CORE=$2; shift 2; continue; fi
    ARGS+=("$1"); shift
done
set -- "${ARGS[@]}"
# the data flags (osa_data_flags.sh, design rule 11/18): who writes screeners; a hand or cron call is gated the same as
# the manager's runs (a dev core writes only its own root, so it is not gated)
if [ "${CORE}" = "main" ]; then
    source ${OSA_REPO}/automate/osa_data_flags.sh
    osa_data_gate run_osa_tam_model write screeners || exit 0
fi
MAIN_VAR=${OSAvar}
BARS_ARGS=(--record-bars ${MAIN_VAR}/osa_hold/tam/bars_latest.json)
if [ "${CORE}" != "main" ]; then
    [[ "${CORE}" =~ ^[A-Za-z0-9_-]+$ ]] || { echo "ERROR - bad core name ${CORE}"; exit 64; }
    CORE_ROOT=${OSAdata}/cores/hold/tam/${CORE}
    [ -d ${CORE_ROOT} ] || { echo "ERROR - no core ${CORE} (osa_hold_core.sh init tam ${CORE})"; exit 64; }
    export OSA_HOLD_PARAMS=${MAIN_VAR}/osa_hold/tam/${CORE}/params.json
    BARS=${MAIN_VAR}/osa_hold/tam/bars_latest.json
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
mkdir -p ${MAIN_VAR}/osa_hold/tam
BIN=${OSA_REPO}/cpp/bin/osa_tam_swing
if [ ! -x "${BIN}" ]; then
    echo "ERROR - ${BIN} is not built (cmake -S cpp -B cpp/build && cmake --build cpp/build --target osa_tam_swing)"
    exit 1
fi
STAMP=$(date +%Y%m%d_%H%M%S)
mkdir -p ${OSAlogs}
source ${OSA_REPO}/automate/osa_upload.sh
upload() {                                  # OSA_UPLOAD=0 skips every upload
    if [ "${OSA_UPLOAD:-1}" = "0" ]; then
        return 0
    fi
    osa_upload "$@"
}
swing() {                                   # sets SWING_RC (the --follow given here, not the run's own args)
    "${BIN}" --data-dir ${OSAdata} "${BARS_ARGS[@]}" "$@" 2>&1 | tee -a ${LOGFILE}
    SWING_RC=${PIPESTATUS[0]}
}

if [ ${FOLLOW} -eq 1 ]; then
    LOGFILE=${OSAlogs}/run_osa_tam_follow_${STAMP}.log
    echo "Following the OSA TAM swing trade plans (C++) at $(date +"%m/%d/%Y %I:%M:%S %p %Z")" | tee ${LOGFILE}
    swing --follow
    case ${SWING_RC} in
        0|2) ;;
        3) echo "INFO - Another TAM swing trade run is active, exiting with no action taken" | tee -a ${LOGFILE}; exit 3 ;;
        *) echo "ERROR - The swing trade follow run failed (exit code ${SWING_RC})" | tee -a ${LOGFILE}; exit 1 ;;
    esac
    UPLOAD_ERRORS=0
    upload ${OSAscreeners}/tam screeners --exclude=archive || UPLOAD_ERRORS=$((UPLOAD_ERRORS + 1))
    upload ${OSAprofiles} . --exclude=archive || UPLOAD_ERRORS=$((UPLOAD_ERRORS + 1))
    if [ ${UPLOAD_ERRORS} -ne 0 ]; then
        echo "ERROR - ${UPLOAD_ERRORS} upload(s) failed, the website shows the previous plans" | tee -a ${LOGFILE}
        exit 1
    fi
    echo "Swing trade plans followed and uploaded at $(date +"%m/%d/%Y %I:%M:%S %p %Z")" | tee -a ${LOGFILE}
    exit 0
fi

LOGFILE=${OSAlogs}/run_osa_tam_model_${STAMP}.log
ERROR_LEVEL=0
echo "Starting the OSA TAM model run (C++ swing trades) at $(date +"%m/%d/%Y %I:%M:%S %p %Z")" | tee ${LOGFILE}
# 1. The swing trades top 10 and the watch lists' swing trade plans
echo "Swing trades: the top 10 and every watch list" | tee -a ${LOGFILE}
swing
case ${SWING_RC} in
    0) ;;
    2) echo "WARNING - Swing trades done, but some stocks could not be analyzed" | tee -a ${LOGFILE}; ERROR_LEVEL=2 ;;
    3) echo "INFO - Another TAM swing trade run is active, swing trades skipped" | tee -a ${LOGFILE} ;;
    *) echo "ERROR - The swing trade run failed (exit code ${SWING_RC})" | tee -a ${LOGFILE}; ERROR_LEVEL=1 ;;
esac
# 2. The detailed technical reports (C++, cpp/bin/osa_tam_report): the main core's only
EXTRA=${OSAtam_work:-${OSAvar}/osa_tam}/osa_tam_top10_tickers.txt
mkdir -p $(dirname ${EXTRA})
cat /dev/null > ${EXTRA}
for CSV in ${OSAscreeners}/tam/reports/tam_top10.csv ${OSAscreeners}/fam/reports/fam_top10.csv; do
    if [ -s ${CSV} ]; then
        awk -F, 'NR > 1 && $1 != "" { print $1 }' ${CSV} >> ${EXTRA}
    fi
done
if [ "${CORE}" = "main" ]; then
    ${OSA_REPO}/automate/osa_tam_watchlists.sh -x ${EXTRA} 2>&1 | tee -a ${LOGFILE}
    RC=${PIPESTATUS[0]}
else
    RC=3                                    # a dev core: no detailed reports (they are main's)
fi
DETAILED=1
case ${RC} in
    0) ;;
    2) echo "WARNING - TAM detailed reports completed but not all tickers were processed" | tee -a ${LOGFILE}; ERROR_LEVEL=2 ;;
    3) echo "INFO - Another TAM detailed analysis is active, skipped" | tee -a ${LOGFILE}; DETAILED=0 ;;
    *) echo "ERROR - The TAM detailed analysis reported a fatal error (exit code ${RC}) and did not run" | tee -a ${LOGFILE}
       echo "ERROR - The last update time was not changed" | tee -a ${LOGFILE}; DETAILED=0; ERROR_LEVEL=1 ;;
esac
# 3. The swing trade pages again (a follow run), so the cards link to today's detailed reports
if [ ${SWING_RC} -eq 0 ] || [ ${SWING_RC} -eq 2 ]; then
    [ "${CORE}" = "main" ] && BARS_ARGS=()     # the full run's bars stay the ones kept for the dev cores
    swing --follow
    if [ ${SWING_RC} -ne 0 ] && [ ${SWING_RC} -ne 2 ]; then
        echo "WARNING - The swing trade pages were not rewritten (exit code ${SWING_RC}); the links follow next run" | tee -a ${LOGFILE}
    fi
fi
echo "TAM model run completed at $(date +"%m/%d/%Y %I:%M:%S %p %Z")" | tee -a ${LOGFILE}
echo "" | tee -a ${LOGFILE}
if [ ${DETAILED} -eq 1 ]; then
    date +%s > ${OSAall_stocks}/.osa_tam_last_update.txt.tmp && \
        mv -f ${OSAall_stocks}/.osa_tam_last_update.txt.tmp ${OSAall_stocks}/osa_tam_last_update.txt
    if [ $? -ne 0 ]; then
        echo "ERROR - Could not write ${OSAall_stocks}/osa_tam_last_update.txt" | tee -a ${LOGFILE}
        ERROR_LEVEL=1
    fi
fi
echo "Rsyncing data to the OSA website" | tee -a ${LOGFILE}
UPLOAD_ERRORS=0
# all_stocks keeps the same retention on the website as here (personal 12/02): the dated files that move into archive/
# here are deleted on the server after the copy (--delete-after; archive/ and the upload's own excludes are never
# deleted). Without it every old bars/trend/report file stayed on web host and filled the 10 GB quota.
upload ${OSAall_stocks} . --exclude=archive --delete-after || UPLOAD_ERRORS=$((UPLOAD_ERRORS + 1))
for DIR in ${OSAprofiles} ${OSAscreeners}; do
    upload ${DIR} . --exclude=archive || UPLOAD_ERRORS=$((UPLOAD_ERRORS + 1))
done
if [ ${UPLOAD_ERRORS} -eq 0 ]; then
    echo "Data upload complete" | tee -a ${LOGFILE}
else
    echo "ERROR - ${UPLOAD_ERRORS} data upload(s) failed, the website shows the previous data" | tee -a ${LOGFILE}
    ERROR_LEVEL=1
fi
echo "" | tee -a ${LOGFILE}
echo "Exiting run script with error level ${ERROR_LEVEL}" | tee -a ${LOGFILE}
exit ${ERROR_LEVEL}
