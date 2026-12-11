#!/bin/bash
#
# Runs the OSA SIP (Stocks In Play Model) screener after the market close: screens US stocks
# (Finviz overview, technical, performance and ownership tables; Nasdaq then Yahoo when Finviz fails),
# writes the day trade top 10, the report and ${OSAscreeners}/sip/watchlists/sip_top10.txt.
# Options are passed to osa_sip_analyzer.py, for example: osa_sip_screener.sh --source nasdaq
#
# Candidate source (--source, default auto = Finviz -> Nasdaq -> Yahoo):
#   - Finviz now puts its screener behind a Cloudflare bot wall. With a Finviz Elite subscription,
#     export FINVIZ_AUTH_TOKEN=<your token> (in the crontab) and the Elite CSV export is used, which
#     gets past it. Without a token, pass --source nasdaq to use the free Nasdaq screener, or
#     --source seed with a watch-list file (--seed-file).
#
# Run from the user's crontab, for example (Nasdaq source, or add FINVIZ_AUTH_TOKEN for Elite):
# 45 16 * * mon,tue,wed,thu,fri ${HOME}/git/osa_public/automate/osa_sip_screener.sh --source nasdaq &> /dev/null
#
# Exit codes (from the analyzer): 0 done, 1 error, 2 done but some tickers failed, 3 another run
# is active, 64 bad options. ${OSAall_stocks}/osa_sip_last_update.txt holds the time of the last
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
# The SIP core (--core NAME / OSA_CORE): a dev core runs on its own root, $OSA_DEV_DATA/cores/<name>; none = today's paths
source ${OSA_PUBLIC_REPO}/automate/osa_core_env.sh "$@" || exit 64
source ${OSA_PUBLIC_REPO}/automate/osa_market_keys.sh    # the Alpaca market data key (drsecrets news on AWS)

STAMP=$(date +%Y%m%d_%H%M%S)
LOGFILE=${OSAlogs}/osa_sip_screener_${STAMP}.log
START=$(date +%s)
echo "Starting the OSA SIP stocks in play screener at $(date +"%m/%d/%Y %I:%M:%S %p %Z")" | tee ${LOGFILE}

${OSA_PYTHON:-python3} ${OSA_PYTHON_HOME}/osa_sip/osa_sip_analyzer.py "$@" 2>&1 | tee -a ${LOGFILE}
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
date +%s > ${OSAall_stocks}/.osa_sip_last_update.txt.tmp && \
    mv -f ${OSAall_stocks}/.osa_sip_last_update.txt.tmp ${OSAall_stocks}/osa_sip_last_update.txt
if [ $? -ne 0 ]; then
    echo "ERROR - Could not write ${OSAall_stocks}/osa_sip_last_update.txt" | tee -a ${LOGFILE}
    RC=1
fi

# Upload to the website (the same server and folder as automate/run_osa_tam_model.sh), so the
# SIP pages show this run right away. OSA_UPLOAD=0 skips it, for example when testing.
# Under the SIP process manager (OSA_SIP_PROGRESS_FILE set) the upload runs DETACHED (11/10: a refused ssh held the
# 10:30 run in its upload retries and the 10:35 slot was lost): the run ends at once and the next run starts on time.
# One upload at a time (flock -n on $OSAvar/osa_sip_end_upload.lock): while the last one still runs, this run's is
# skipped (the next one carries every file). Its output goes to $OSAlogs/osa_sip_end_upload.log. A failed upload then
# no longer fails the run. OSA_SIP_UPLOAD_DETACH=0 uploads in the run as before.
function osa_sip_upload_all {
    local UP1 UP2
    # osa_upload (automate/osa_upload.sh) retries a failed upload with timeouts on every attempt
    source ${OSA_PUBLIC_REPO}/automate/osa_upload.sh
    echo "Uploading the SIP data to the OSA website" | tee -a ${LOGFILE}
    if [ -n "${OSA_UPLOAD_PREFIX}" ]; then
        # a dev core: what the website needs to list it (name, owner, modes; osa_core.sh webinfo), uploaded first
        PYTHONPATH=${OSA_PYTHON_HOME}/osa_sip ${OSA_PYTHON:-python3} -m osa_sip.cores.registry webinfo \
            > ${OSAdata}/web_core.json.tmp && mv -f ${OSAdata}/web_core.json.tmp ${OSAdata}/web_core.json && \
            osa_upload ${OSAdata}/web_core.json .
    fi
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
    # Tell the SIP process manager (automate/osa_sip_manager.sh) the run has reached the upload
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
    # The forecast cone charts (INTERNAL ONLY: the admin page's Forecast cones page), when the cone is on. The cone runs
    # detached after the publish, so the upload waits in the background for this run's cone (at most 45 s) and never
    # delays or fails the run (automate/osa_sip_cone_upload.sh; off: OSA_SIP_CONE_UPLOAD=off or cone_upload.off).
    CONE_ON=$(echo "${OSA_SIP_CONE:-}" | tr 'A-Z' 'a-z')
    if [ "${CONE_ON}" == "on" ] || { [ -z "${CONE_ON}" ] && [ -f "${OSAvar}/osa_sip_run_cpp/cone.on" ]; }; then
        nohup setsid ${OSA_PUBLIC_REPO}/automate/osa_sip_cone_upload.sh --wait-newer ${START} \
            >> ${OSAlogs}/osa_sip_cone_upload.log 2>&1 < /dev/null &
        echo "Forecast cone upload started in the background (log ${OSAlogs}/osa_sip_cone_upload.log)" | tee -a ${LOGFILE}
    fi
fi

echo "Finished at $(date +"%m/%d/%Y %I:%M:%S %p %Z"), run time $(( $(date +%s) - START ))s" | tee -a ${LOGFILE}
exit ${RC}
