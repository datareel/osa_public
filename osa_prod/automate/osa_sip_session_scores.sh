#!/bin/bash
#
# osa_sip_session_scores.sh - the SIP session scores in C++ (cpp/bin/osa_sip_validate --session-scores): how each
# session's day trade list (overnight, pre-market, day, after-hours, combined) is doing today, replayed on that
# session's own 5 minute bars; finishes the last few days. Writes screeners/sip/validation/sip_session_scores.* and
# uploads them. Production core only.
#
#   osa_sip_session_scores.sh                          today (and the 3 weekdays before it, until each is final)
#   osa_sip_session_scores.sh --session-scores [DAY]   one day (YYYY-MM-DD), else as above
#
# Cron: hourly :12 5-20 weekdays. Exit 0 done.
# All C++ (cpp/bin/osa_sip_validate --session-scores); nothing from osa_public.
#
# NOTICE: Output is a rules based estimate from past bars. It is not financial advice.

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
unset OSA_PUBLIC_REPO OSA_PYTHON_HOME
WHICH=today
ARGS=()
while [ $# -gt 0 ]; do
    case "$1" in
        --core)
            if [ -n "$2" ] && [ "$2" != "main" ]; then
                echo "ERROR: osa_prod runs the production core only (dev cores: osa_public's osa_sip_session_scores.sh)"
                exit 64
            fi
            shift 2
            continue
            ;;
        --session-scores)
            if [[ "$2" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}$ ]] || [ "$2" == "today" ]; then
                WHICH=$2
                shift
            fi
            shift
            continue
            ;;
    esac
    ARGS+=("$1")
    shift
done
source ${OSA_REPO}/automate/osa_market_keys.sh          # the Alpaca market data key (environment only)
BIN=${OSA_REPO}/cpp/bin/osa_sip_validate
if [ ! -x "${BIN}" ]; then
    echo "ERROR - ${BIN} is not built (cmake -S cpp -B cpp/build && cmake --build cpp/build --target osa_sip_validate)"
    exit 1
fi
STAMP=$(date +%Y%m%d_%H%M%S)
LOGFILE=${OSAlogs}/osa_sip_session_scores_${STAMP}.log
START=$(date +%s)
echo "Starting the OSA SIP session scores at $(date +"%m/%d/%Y %I:%M:%S %p %Z")" | tee ${LOGFILE}
"${BIN}" --data ${OSA_DATA} --session-scores ${WHICH} --shares 1000 --python ${OSA_PYTHON:-python3} "${ARGS[@]}" 2>&1 | tee -a ${LOGFILE}
RC=${PIPESTATUS[0]}
if [ ${RC} -ne 0 ]; then
    echo "WARNING - Session scores reported exit code ${RC}" | tee -a ${LOGFILE}
fi
date +%s > ${OSAall_stocks}/.osa_sip_session_scores_last_update.txt.tmp && \
    mv -f ${OSAall_stocks}/.osa_sip_session_scores_last_update.txt.tmp ${OSAall_stocks}/osa_sip_session_scores_last_update.txt
if [ "${OSA_UPLOAD:-1}" != "0" ]; then
    source ${OSA_REPO}/automate/osa_upload.sh
    echo "Uploading the SIP session scores to the OSA website" | tee -a ${LOGFILE}
    osa_upload ${OSAscreeners}/sip/validation screeners/sip --exclude=archive --exclude=finviz_check --exclude=nextday
    UP1=$?
    UP2=1
    if [ ${UP1} -eq 0 ]; then
        osa_upload ${OSAall_stocks}/osa_sip_session_scores_last_update.txt all_stocks
        UP2=$?
    fi
    if [ ${UP1} -ne 0 ] || [ ${UP2} -ne 0 ]; then
        echo "ERROR - Upload failed (rsync exit codes ${UP1} and ${UP2}), the website shows the previous data" | tee -a ${LOGFILE}
    fi
fi
echo "Finished at $(date +"%m/%d/%Y %I:%M:%S %p %Z"), run time $(( $(date +%s) - START ))s" | tee -a ${LOGFILE}
exit ${RC}
