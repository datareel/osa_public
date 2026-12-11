#!/bin/bash
#
# osa_sip_night_list.sh - the SIP overnight list in C++ (cpp/bin/osa_sip_night_list): every 30 minutes from 20:00 to
# 04:00 on the nights Webull trades (and on each news wake) the SIP manager's night_list job writes the overnight list
# (screeners/sip/reports/sip_daytrade_top10_night.csv, its HTML tab and chart, the public copy), then uploads it.
# Options go to the program (--force: outside the night too). Production core only.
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
            echo "ERROR: osa_prod runs the production core only (dev cores: osa_public's osa_sip_night_list.sh)"
            exit 64
        fi
        shift 2
        continue
    fi
    ARGS+=("$1")
    shift
done
source ${OSA_REPO}/automate/osa_market_keys.sh          # the Alpaca market data key (environment only)
BIN=${OSA_REPO}/cpp/bin/osa_sip_night_list
if [ ! -x "${BIN}" ]; then
    echo "ERROR - ${BIN} is not built (cmake -S cpp -B cpp/build && cmake --build cpp/build --target osa_sip_night_list)"
    exit 1
fi
STAMP=$(date +%Y%m%d_%H%M%S)
LOGFILE=${OSAlogs}/osa_sip_night_list_${STAMP}.log
START=$(date +%s)
echo "Starting the OSA SIP overnight list at $(date +"%m/%d/%Y %I:%M:%S %p %Z")" | tee ${LOGFILE}
"${BIN}" --data-dir ${OSA_DATA} "${ARGS[@]}" 2>&1 | tee -a ${LOGFILE}
RC=${PIPESTATUS[0]}
if [ ${RC} -ne 0 ]; then
    echo "WARNING - The overnight list reported exit code ${RC}" | tee -a ${LOGFILE}
fi
date +%s > ${OSAall_stocks}/.osa_sip_night_list_last_update.txt.tmp && \
    mv -f ${OSAall_stocks}/.osa_sip_night_list_last_update.txt.tmp ${OSAall_stocks}/osa_sip_night_list_last_update.txt
if [ "${OSA_UPLOAD:-1}" != "0" ] && [ -f ${OSAscreeners}/sip/reports/sip_daytrade_night.inc.html ]; then
    source ${OSA_REPO}/automate/osa_upload.sh
    echo "Uploading the overnight list to the OSA website" | tee -a ${LOGFILE}
    osa_upload ${OSAscreeners}/sip/reports screeners/sip --exclude=archive
    UP1=$?
    UP2=1
    if [ ${UP1} -eq 0 ]; then
        osa_upload ${OSAall_stocks}/osa_sip_night_list_last_update.txt all_stocks
        UP2=$?
    fi
    if [ ${UP1} -ne 0 ] || [ ${UP2} -ne 0 ]; then
        echo "ERROR - Upload failed (rsync exit codes ${UP1} and ${UP2}), the website shows the previous list" | tee -a ${LOGFILE}
        RC=1
    fi
fi
echo "Finished at $(date +"%m/%d/%Y %I:%M:%S %p %Z"), run time $(( $(date +%s) - START ))s" | tee -a ${LOGFILE}
exit ${RC}
