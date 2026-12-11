#!/bin/bash
#
# Optional tool: cron runs run_osa_fam_model.sh (osa_fam_long_holds.sh), whose long hold plans cover
# every watch list under its profile and write the company report of every stock they show.
#
# Runs the OSA FAM (Fundamental Analysis Model) for every ticker of the watch lists under
# ${OSAprofiles}/*/watchlists (archive folders and # PROC:NO files skipped). Fundamentals change
# with the quarterly reports, so once a week is enough. Options are passed to osa_fam_analyzer.py,
# for example: osa_fam_watchlists.sh --replace-summary
#
# With a Finviz Elite subscription, export FINVIZ_AUTH_TOKEN (see get_market_data/README.md) and the
# Elite export becomes the primary fundamentals source, with Yahoo filling only the fields Finviz
# lacks; this is more reliable than the Yahoo profile on its own.
#
# Run from the user's crontab, for example (source the token file first for Finviz Elite):
# 15 17 * * sat . ${HOME}/git/osa_public/automate/osa_keys.sh finviz; ${HOME}/git/osa_public/automate/osa_fam_watchlists.sh &> /dev/null
#
# Exit codes (from the analyzer): 0 done, 1 error, 2 done but some tickers failed, 3 another run
# is active, 64 bad options. ${OSAall_stocks}/osa_fam_last_update.txt holds the time of the last
# run that finished (0 or 2); the website's update status page lists it. After the run the
# output is uploaded to the website (OSA_UPLOAD=0 skips the upload); a failed upload exits 1.
#
# NOTICE: Output is a rules based estimate from public data. It is not financial advice.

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

STAMP=$(date +%Y%m%d_%H%M%S)
LOGFILE=${OSAlogs}/osa_fam_watchlists_${STAMP}.log
START=$(date +%s)
echo "Starting the OSA FAM fundamental analysis at $(date +"%m/%d/%Y %I:%M:%S %p %Z")" | tee ${LOGFILE}

${OSA_PYTHON:-python3} ${OSA_PYTHON_HOME}/osa_fam/osa_fam_analyzer.py --watchlists "$@" 2>&1 | tee -a ${LOGFILE}
# The analyzer's exit code, not tee's: save it once from PIPESTATUS
RC=${PIPESTATUS[0]}

case ${RC} in
    0) ;;
    2) echo "WARNING - Done, but some tickers could not be analyzed" | tee -a ${LOGFILE} ;;
    3) echo "INFO - Another run is active, exiting with no action taken" | tee -a ${LOGFILE}; exit 3 ;;
    *) echo "ERROR - The analysis failed (exit code ${RC})" | tee -a ${LOGFILE}; exit ${RC} ;;
esac

# Time of this run (Unix time), written to a temporary file and renamed so a reader never sees a
# half written time
date +%s > ${OSAall_stocks}/.osa_fam_last_update.txt.tmp && \
    mv -f ${OSAall_stocks}/.osa_fam_last_update.txt.tmp ${OSAall_stocks}/osa_fam_last_update.txt
if [ $? -ne 0 ]; then
    echo "ERROR - Could not write ${OSAall_stocks}/osa_fam_last_update.txt" | tee -a ${LOGFILE}
    RC=1
fi

# Upload to the website (the same server and folder as automate/run_osa_tam_model.sh), so the
# FAM pages show this run right away. OSA_UPLOAD=0 skips it, for example when testing.
if [ "${OSA_UPLOAD:-1}" != "0" ]; then
    # osa_upload (automate/osa_upload.sh) retries a failed upload with timeouts on every attempt
    source ${OSA_PUBLIC_REPO}/automate/osa_upload.sh
    echo "Uploading the FAM data to the OSA website" | tee -a ${LOGFILE}
    osa_upload ${OSAdata}/fam . --exclude=archive
    UP1=$?
    UP2=1
    if [ ${UP1} -eq 0 ]; then   # the update time only after the data, so it never claims data that is not there
        osa_upload ${OSAall_stocks}/osa_fam_last_update.txt all_stocks
        UP2=$?
    fi
    if [ ${UP1} -ne 0 ] || [ ${UP2} -ne 0 ]; then
        echo "ERROR - Upload failed (rsync exit codes ${UP1} and ${UP2}), the website shows the previous data" | tee -a ${LOGFILE}
        RC=1
    fi
fi

echo "Finished at $(date +"%m/%d/%Y %I:%M:%S %p %Z"), run time $(( $(date +%s) - START ))s" | tee -a ${LOGFILE}
exit ${RC}
