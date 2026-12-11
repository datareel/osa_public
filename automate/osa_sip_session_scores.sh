#!/bin/bash
#
# Scores today's OSA SIP pre-market, day and after-hours day trade lists, and the day combined, for the
# confidence page, then uploads the results to the website. Run it every hour on weekdays: a session
# still going is scored on its bars so far, and a session that has ended gets its final score, which is
# frozen (later runs keep it as it is). Each run also finishes the last few weekdays, so a missed run
# still finalizes yesterday's after hours. Any options are passed to osa_sip_analyzer.py, for example a
# specific day:
#   osa_sip_session_scores.sh --session-scores 2026-10-16
#
# Run from the user's crontab, for example (every hour at :12, 5 AM to 8 PM ET, weekdays; the 10:12,
# 16:12 and 20:12 runs freeze the pre-market, day and after-hours scores):
# 12 5-20 * * mon,tue,wed,thu,fri ${HOME}/git/osa_public/automate/osa_sip_session_scores.sh &> /dev/null
#
# ${OSAall_stocks}/osa_sip_session_scores_last_update.txt holds the time of the last run; the website's
# status page lists it.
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
# The SIP core (--core NAME / OSA_CORE): a dev core runs on its own root, $OSA_DEV_DATA/cores/<name>; none = today's paths
source ${OSA_PUBLIC_REPO}/automate/osa_core_env.sh "$@" || exit 64
source ${OSA_PUBLIC_REPO}/automate/osa_market_keys.sh    # the Alpaca market data key (drsecrets news on AWS)

STAMP=$(date +%Y%m%d_%H%M%S)
LOGFILE=${OSAlogs}/osa_sip_session_scores_${STAMP}.log
START=$(date +%s)
echo "Starting the OSA SIP session scores at $(date +"%m/%d/%Y %I:%M:%S %p %Z")" | tee ${LOGFILE}

if [ $# -eq 0 ]; then
    set -- --session-scores
fi
${OSA_PYTHON:-python3} ${OSA_PYTHON_HOME}/osa_sip/osa_sip_analyzer.py "$@" 2>&1 | tee -a ${LOGFILE}
RC=${PIPESTATUS[0]}
if [ ${RC} -ne 0 ]; then
    echo "WARNING - Session scores reported exit code ${RC}" | tee -a ${LOGFILE}
fi

date +%s > ${OSAall_stocks}/.osa_sip_session_scores_last_update.txt.tmp && \
    mv -f ${OSAall_stocks}/.osa_sip_session_scores_last_update.txt.tmp ${OSAall_stocks}/osa_sip_session_scores_last_update.txt

if [ "${OSA_UPLOAD:-1}" != "0" ]; then
    source ${OSA_PUBLIC_REPO}/automate/osa_upload.sh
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
