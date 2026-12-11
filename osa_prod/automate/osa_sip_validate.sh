#!/bin/bash
#
# osa_sip_validate.sh - the SIP day trade validation in C++ (cpp/bin/osa_sip_validate, moved from osa_public): backtests
# a past day's day trade top 10 (fixed shares and the trader replay, cpp/bin/osa_trader replay), refreshes the confidence
# model, then uploads the validation pages. Production core only.
#
#   osa_sip_validate.sh                        the most recent weekday before today
#   osa_sip_validate.sh --validate [DAY]       DAY (YYYY-MM-DD), else the most recent weekday before today
#   osa_sip_validate.sh --confidence           only the confidence model, rebuilt from the learning database (no
#                                              validation, no bars: osa_sip_analyzer.py --confidence), then the upload
#   other options go to the program: --shares N, --trader-replay paper|live|off, --replay-from HH:MM,
#   --confidence-lookback N, --request-delay S, --record DIR, --inputs DIR
#
# Cron (weekdays): 05:32 the previous day; 16:35 (13:35 on early-close days) the same day.
# Exit codes: 0 done, 1 nothing validated (no list for the day, or no intraday data), 130 cancelled.
# ${OSAall_stocks}/osa_sip_validate_last_update.txt holds the time of the last run; the website's status page lists it.
# The fill check and the trader replay run in C++ only (osa_trader fills / replay; no Python rollback since 11/19).
# The Yahoo bars backup is osa_prod's python/osa_yahoo (yfinance). Nothing from osa_public (the owner 11/19: the code bases
# are split).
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
DAY=""
VALIDATE=0
CONFIDENCE=0
ARGS=()
while [ $# -gt 0 ]; do
    case "$1" in
        --core)
            if [ -n "$2" ] && [ "$2" != "main" ]; then
                echo "ERROR: osa_prod runs the production core only (dev cores: osa_public's osa_sip_validate.sh)"
                exit 64
            fi
            shift 2
            continue
            ;;
        --validate)
            VALIDATE=1
            if [[ "$2" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}$ ]]; then
                DAY=$2
                shift
            fi
            shift
            continue
            ;;
        --confidence)
            CONFIDENCE=1                # with --validate implied (the model is refreshed after a validation); alone:
            shift                       # the model only
            continue
            ;;
    esac
    ARGS+=("$1")
    shift
done
BIN=${OSA_REPO}/cpp/bin/osa_sip_validate
if [ ${CONFIDENCE} -eq 1 ] && [ ${VALIDATE} -eq 0 ]; then
    if [ ! -x "${BIN}" ]; then
        echo "ERROR - ${BIN} is not built (cmake -S cpp -B cpp/build && cmake --build cpp/build --target osa_sip_validate)"
        exit 1
    fi
    LOGFILE=${OSAlogs}/osa_sip_validate_confidence_$(date +%Y%m%d_%H%M%S).log
    echo "Starting the OSA SIP confidence refresh at $(date +"%m/%d/%Y %I:%M:%S %p %Z")" | tee ${LOGFILE}
    "${BIN}" --data ${OSA_DATA} --confidence --confidence-lookback 0 --now $(date +%Y-%m-%dT%H:%M:%S.%6N) "${ARGS[@]}" 2>&1 | tee -a ${LOGFILE}
    RC=${PIPESTATUS[0]}
    if [ ${RC} -eq 0 ] && [ "${OSA_UPLOAD:-1}" != "0" ]; then
        source ${OSA_REPO}/automate/osa_upload.sh
        osa_upload ${OSAscreeners} . --exclude=archive --exclude=finviz_check --exclude=nextday || \
            echo "ERROR - Upload failed, the website shows the previous confidence page" | tee -a ${LOGFILE}
    fi
    echo "Finished at $(date +"%m/%d/%Y %I:%M:%S %p %Z") exit ${RC}" | tee -a ${LOGFILE}
    exit ${RC}
fi
if [ -z "${DAY}" ]; then                # the most recent weekday before today (cli._last_weekday)
    DAY=$(date -d yesterday +%F)
    while [ $(date -d "${DAY}" +%u) -gt 5 ]; do
        DAY=$(date -d "${DAY} - 1 day" +%F)
    done
fi
source ${OSA_REPO}/automate/osa_market_keys.sh          # the Alpaca market data key (environment only)
for B in ${BIN} ${OSA_REPO}/cpp/bin/osa_trader; do
    if [ ! -x "${B}" ]; then
        echo "ERROR - ${B} is not built (cmake -S cpp -B cpp/build && cmake --build cpp/build --target $(basename ${B}))"
        exit 1
    fi
done
STAMP=$(date +%Y%m%d_%H%M%S)
LOGFILE=${OSAlogs}/osa_sip_validate_${STAMP}.log
START=$(date +%s)
echo "Starting the OSA SIP day trade validation of ${DAY} at $(date +"%m/%d/%Y %I:%M:%S %p %Z")" | tee ${LOGFILE}
NOW=$(date +%Y-%m-%dT%H:%M:%S.%6N)
timeout ${OSA_SIP_VALIDATE_TIMEOUT:-3600} "${BIN}" --data ${OSA_DATA} --day ${DAY} --shares 1000 --now ${NOW} --trader-replay paper \
    --confidence-lookback 0 --request-delay 2.0 --python ${OSA_PYTHON:-python3} "${ARGS[@]}" 2>&1 | tee -a ${LOGFILE}
RC=${PIPESTATUS[0]}
case ${RC} in
    0) ;;
    10) RC=1; echo "WARNING - Nothing validated for ${DAY} (no list for the day, or no intraday data)" | tee -a ${LOGFILE} ;;
    130) echo "WARNING - The validation was cancelled" | tee -a ${LOGFILE} ;;
    *) echo "ERROR - The validation failed (exit code ${RC})" | tee -a ${LOGFILE} ;;
esac
# the engine record osa_public's analyzer kept (validate_engine.jsonl)
mkdir -p ${OSAdata}/var/osa_sip_run_cpp
printf '{"at": "%s", "day": "%s", "engine": "cpp", "why": "osa_prod", "ok": %s, "rc": %s, "error": "", "seconds": %s, "published": "cpp"}\n' \
    "$(date +%Y-%m-%dT%H:%M:%S)" "${DAY}" "$([ ${RC} -le 1 ] || [ ${RC} -eq 130 ] && echo true || echo false)" "${RC}" "$(( $(date +%s) - START ))" \
    >> ${OSAdata}/var/osa_sip_run_cpp/validate_engine.jsonl
date +%s > ${OSAall_stocks}/.osa_sip_validate_last_update.txt.tmp && \
    mv -f ${OSAall_stocks}/.osa_sip_validate_last_update.txt.tmp ${OSAall_stocks}/osa_sip_validate_last_update.txt
if [ "${OSA_UPLOAD:-1}" != "0" ]; then
    source ${OSA_REPO}/automate/osa_upload.sh
    echo "Uploading the SIP validation and confidence data to the OSA website" | tee -a ${LOGFILE}
    osa_upload ${OSAscreeners} . --exclude=archive --exclude=finviz_check --exclude=nextday
    UP1=$?
    UP2=1
    if [ ${UP1} -eq 0 ]; then
        osa_upload ${OSAall_stocks}/osa_sip_validate_last_update.txt all_stocks
        UP2=$?
    fi
    if [ ${UP1} -ne 0 ] || [ ${UP2} -ne 0 ]; then
        echo "ERROR - Upload failed (rsync exit codes ${UP1} and ${UP2}), the website shows the previous data" | tee -a ${LOGFILE}
    fi
fi
echo "Finished at $(date +"%m/%d/%Y %I:%M:%S %p %Z"), run time $(( $(date +%s) - START ))s" | tee -a ${LOGFILE}
exit ${RC}
