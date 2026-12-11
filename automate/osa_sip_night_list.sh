#!/bin/bash
#
# The OSA SIP overnight list (python/osa_sip/osa_sip/night_list.py): the night session's own top 10, 8 PM to
# 4 AM ET, Sunday to Thursday evenings, only stocks Webull trades overnight; then uploads it to the website
# (the SIP page's Overnight tab). The SIP process manager runs it every 30 minutes in the night and on each news
# wake (night_list in its config.json); by hand outside the night with --force. Options go to
# osa_sip_night_list.py.
#
# ${OSAall_stocks}/osa_sip_night_list_last_update.txt holds the time of the last pass (the website's status page).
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
LOGFILE=${OSAlogs}/osa_sip_night_list_${STAMP}.log
START=$(date +%s)
echo "Starting the OSA SIP overnight list at $(date +"%m/%d/%Y %I:%M:%S %p %Z")" | tee ${LOGFILE}

${OSA_PYTHON:-python3} ${OSA_PYTHON_HOME}/osa_sip/osa_sip_night_list.py --data-dir ${OSA_DATA} "$@" 2>&1 | tee -a ${LOGFILE}
RC=${PIPESTATUS[0]}
if [ ${RC} -ne 0 ]; then
    echo "WARNING - The overnight list reported exit code ${RC}" | tee -a ${LOGFILE}
fi

date +%s > ${OSAall_stocks}/.osa_sip_night_list_last_update.txt.tmp && \
    mv -f ${OSAall_stocks}/.osa_sip_night_list_last_update.txt.tmp ${OSAall_stocks}/osa_sip_night_list_last_update.txt

if [ "${OSA_UPLOAD:-1}" != "0" ] && [ -f ${OSAscreeners}/sip/reports/sip_daytrade_night.inc.html ]; then
    source ${OSA_PUBLIC_REPO}/automate/osa_upload.sh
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
