#!/bin/bash
#
# Validates the previous trading day's OSA SIP day trade top 10 and refreshes the confidence model,
# then uploads the results to the website. Run it in the morning, before osa_sip_screener.sh makes
# the new list, so the validation page shows yesterday's results and the confidence model has learned
# from them. Any options are passed to osa_sip_analyzer.py, for example a specific day:
#   osa_sip_validate.sh                        the most recent weekday before today
#   osa_sip_validate.sh --validate [DAY]       DAY (YYYY-MM-DD), else the most recent weekday before today
#   osa_sip_validate.sh --confidence           only the confidence model, rebuilt from the learning database (no
#                                              validation, no bars: osa_sip_analyzer.py --confidence), then the upload
#                                              (with --validate: the model is refreshed after the validation, as always)
#
# Cron (weekdays, as osa_prod): 05:32 the previous day; 16:35 (13:35 on early-close days) the same day
# (automate/tests/fixtures/osa_models_prod2.crontab).
#
# Exit codes (from the analyzer): 0 done, 1 nothing validated. ${OSAall_stocks}/osa_sip_validate_last_update.txt
# holds the time of the last run; the website's status page lists it.
#
# Python (11/23/2026: osa_public is Python; no validate.<core> switch file). The C++ twin is osa_prod's
# (osa_sip_validate); OSA_SIP_VALIDATE=cpp in the environment runs it as a parity check only (validate_cpp.py).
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

# --confidence without --validate: the confidence model only (osa_prod's osa_sip_validate.sh --confidence)
CONFIDENCE=0
VALIDATE=0
for A in "$@"; do
    case "${A}" in
        --confidence) CONFIDENCE=1 ;;
        --validate|--validate=*) VALIDATE=1 ;;
    esac
done
if [ ${CONFIDENCE} -eq 1 ] && [ ${VALIDATE} -eq 0 ]; then
    LOGFILE=${OSAlogs}/osa_sip_validate_confidence_$(date +%Y%m%d_%H%M%S).log
    echo "Starting the OSA SIP confidence refresh at $(date +"%m/%d/%Y %I:%M:%S %p %Z")" | tee ${LOGFILE}
    ${OSA_PYTHON:-python3} ${OSA_PYTHON_HOME}/osa_sip/osa_sip_analyzer.py "$@" 2>&1 | tee -a ${LOGFILE}
    RC=${PIPESTATUS[0]}
    if [ ${RC} -eq 0 ] && [ "${OSA_UPLOAD:-1}" != "0" ]; then
        source ${OSA_PUBLIC_REPO}/automate/osa_upload.sh
        osa_upload ${OSAscreeners} . --exclude=archive --exclude=finviz_check --exclude=nextday || \
            echo "ERROR - Upload failed, the website shows the previous confidence page" | tee -a ${LOGFILE}
    fi
    echo "Finished at $(date +"%m/%d/%Y %I:%M:%S %p %Z") exit ${RC}" | tee -a ${LOGFILE}
    exit ${RC}
fi

source ${OSA_PUBLIC_REPO}/automate/osa_market_keys.sh    # the Alpaca market data key (drsecrets news on AWS)

STAMP=$(date +%Y%m%d_%H%M%S)
LOGFILE=${OSAlogs}/osa_sip_validate_${STAMP}.log
START=$(date +%s)
echo "Starting the OSA SIP day trade validation at $(date +"%m/%d/%Y %I:%M:%S %p %Z")" | tee ${LOGFILE}

# --validate with no date backtests the most recent weekday; --confidence is implied after it
${OSA_PYTHON:-python3} ${OSA_PYTHON_HOME}/osa_sip/osa_sip_analyzer.py --validate "$@" 2>&1 | tee -a ${LOGFILE}
RC=${PIPESTATUS[0]}
if [ ${RC} -ne 0 ]; then
    echo "WARNING - Validation reported exit code ${RC} (no list for the day, or no intraday data)" | tee -a ${LOGFILE}
fi

date +%s > ${OSAall_stocks}/.osa_sip_validate_last_update.txt.tmp && \
    mv -f ${OSAall_stocks}/.osa_sip_validate_last_update.txt.tmp ${OSAall_stocks}/osa_sip_validate_last_update.txt

if [ "${OSA_UPLOAD:-1}" != "0" ]; then
    source ${OSA_PUBLIC_REPO}/automate/osa_upload.sh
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
