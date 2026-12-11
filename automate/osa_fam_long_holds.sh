#!/bin/bash
#
# OSA FAM long holds worker (run_osa_fam_model.sh execs it).
#
#   osa_fam_long_holds.sh            a full run, after the close: the long holds top 10 and every watch
#                                    list's long hold plans (osa_fam_long_holds.py), with the company
#                                    fundamentals report of every stock they show, then the upload
#   osa_fam_long_holds.sh --follow   every hour of the session: the active long hold plans move on the
#                                    latest hourly bars, the pages are written again and uploaded
#   osa_fam_long_holds.sh [--follow] --core NAME
#                                    a dev core (automate/osa_hold_core.sh): its own root
#                                    ($OSA_DEV_DATA/cores/hold/fam/NAME) and params ($OSA_DEV_DATA/var/osa_hold/fam/NAME/params.json),
#                                    the main core's bars of the slot (bars_latest.json, under 6 h old, the missing
#                                    symbols from Yahoo), no update time, no upload
#   Other options are passed to osa_fam_long_holds.py, for example: osa_fam_long_holds.sh --top 15
#
# The core's live params ($OSAvar/osa_hold/fam/main/params.json, python/osa_hold/osa_hold/params.py) are read at
# the start of every run. The main core keeps its bars in $OSAvar/osa_hold/fam/bars_latest.json for the dev cores.
#
# The fundamentals come from the company profiles, cached for 3 days (var/osa_fam/fundamentals); with
# the screener subscription token in the environment (sourced from its chmod 600 file by the crontab
# line, never on the command line) its export is the primary fundamentals source.
#
# Exit codes (from osa_fam_long_holds.py): 0 done, 1 error, 2 done but some stocks failed, 3 another
# run is active, 64 bad options. ${OSAall_stocks}/osa_fam_last_update.txt holds the time of the last
# full run that finished (0 or 2); the website's update status page lists it. OSA_UPLOAD=0 skips the
# upload; a failed upload exits 1.
#
# NOTICE: Output is a rules based estimate from public market and company data. Not financial advice.

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

if [ -z "${TZ}" ]; then
    export TZ="America/New_York"
fi
# this script's own checkout (osa_public), as osa_prod's OSA_REPO; OSA_PUBLIC_REPO is what set_vars.sh reads
if [ -z "${OSA_REPO}" ]; then
    export OSA_REPO=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
fi
if [ -z "${OSA_PUBLIC_REPO}" ]; then
    export OSA_PUBLIC_REPO=${OSA_REPO}
fi
if [ ! -f ${OSA_PUBLIC_REPO}/bash/env/set_vars.sh ]; then
    echo "ERROR - Missing ENV cfg file: ${OSA_PUBLIC_REPO}/bash/env/set_vars.sh"
    exit 1
fi
source ${OSA_PUBLIC_REPO}/bash/env/set_vars.sh > /dev/null

CORE=main
ARGS=()
while [ $# -gt 0 ]; do
    if [ "$1" = "--core" ]; then CORE=$2; shift 2; continue; fi
    ARGS+=("$1"); shift
done
set -- "${ARGS[@]}"
# a dev core (osa_hold_core.sh): its own root and params, the main core's bars of the slot, no upload
MAIN_VAR=${OSAvar}
BARS_ARGS=(--record-bars ${MAIN_VAR}/osa_hold/fam/bars_latest.json)
if [ "${CORE}" != "main" ]; then
    [[ "${CORE}" =~ ^[A-Za-z0-9_-]+$ ]] || { echo "ERROR - bad core name ${CORE}"; exit 64; }
    # 12/04/2026: a dev core's root and params are DEV's ($OSA_DEV_DATA), never under the main root (production's)
    DEV_DATA=${OSA_DEV_DATA:-${HOME}/osa_public_data}
    CORE_ROOT=${DEV_DATA}/cores/hold/fam/${CORE}
    [ -d ${CORE_ROOT} ] || { echo "ERROR - no core ${CORE} (osa_hold_core.sh init fam ${CORE})"; exit 64; }
    export OSA_HOLD_PARAMS=${DEV_DATA}/var/osa_hold/fam/${CORE}/params.json
    BARS=${MAIN_VAR}/osa_hold/fam/bars_latest.json
    BARS_ARGS=()
    if [ -f ${BARS} ] && [ $(( $(date +%s) - $(stat -c %Y ${BARS}) )) -lt 21600 ]; then
        BARS_ARGS=(--bars-file ${BARS} --bars-fallback)
    fi
    export OSA_UPLOAD=0
    unset OSAlogs OSAvar OSAetc OSAproc OSAscreeners OSAprofiles OSAall_stocks OSAtam_work OSAdb
    export OSAdata=${CORE_ROOT}
    source ${OSA_PUBLIC_REPO}/bash/env/set_vars.sh > /dev/null
fi
export OSA_DATA=${OSAdata}
[ "${CORE}" = "main" ] && mkdir -p ${MAIN_VAR}/osa_hold/fam
# the main core's params (12/04/2026): DEV's own ($OSA_DEV_DATA/var/osa_hold/fam/main/params.json: osa_hold_core.sh
# promote writes it) when DEV has them, else production's ($OSAvar/osa_hold/fam/main/params.json, read only)
if [ "${CORE}" = "main" ] && [ -z "${OSA_HOLD_PARAMS}" ] && [ -f ${OSA_DEV_DATA:-${HOME}/osa_public_data}/var/osa_hold/fam/main/params.json ]; then
    export OSA_HOLD_PARAMS=${OSA_DEV_DATA:-${HOME}/osa_public_data}/var/osa_hold/fam/main/params.json
fi

FOLLOW=0
for ARG in "$@"; do
    [ "${ARG}" = "--follow" ] && FOLLOW=1
done

STAMP=$(date +%Y%m%d_%H%M%S)
mkdir -p ${OSAlogs}
if [ ${FOLLOW} -eq 1 ]; then
    LOGFILE=${OSAlogs}/osa_fam_follow_${STAMP}.log
    WHAT="Following the OSA FAM long hold plans"
else
    LOGFILE=${OSAlogs}/osa_fam_long_holds_${STAMP}.log
    WHAT="Starting the OSA FAM long holds"
fi
START=$(date +%s)
echo "${WHAT} at $(date +"%m/%d/%Y %I:%M:%S %p %Z")" | tee ${LOGFILE}

${OSA_PYTHON:-python3} ${OSA_PYTHON_HOME}/osa_fam/osa_fam_long_holds.py --data-dir ${OSAdata} "${BARS_ARGS[@]}" "$@" 2>&1 | tee -a ${LOGFILE}
# The model's exit code, not tee's: save it once from PIPESTATUS
RC=${PIPESTATUS[0]}

case ${RC} in
    0) ;;
    2) echo "WARNING - Done, but some stocks could not be analyzed" | tee -a ${LOGFILE} ;;
    3) echo "INFO - Another run is active, exiting with no action taken" | tee -a ${LOGFILE}; exit 3 ;;
    *) echo "ERROR - The long hold run failed (exit code ${RC})" | tee -a ${LOGFILE}; exit ${RC} ;;
esac

# Time of a full run (Unix time), written to a temporary file and renamed so a reader never sees a
# half written time
if [ ${FOLLOW} -eq 0 ] && [ "${CORE}" = "main" ]; then
    date +%s > ${OSAall_stocks}/.osa_fam_last_update.txt.tmp && \
        mv -f ${OSAall_stocks}/.osa_fam_last_update.txt.tmp ${OSAall_stocks}/osa_fam_last_update.txt
    if [ $? -ne 0 ]; then
        echo "ERROR - Could not write ${OSAall_stocks}/osa_fam_last_update.txt" | tee -a ${LOGFILE}
        RC=1
    fi
fi

# Upload to the website (the same server and folder as automate/run_osa_tam_model.sh), so the
# FAM pages show this run right away. OSA_UPLOAD=0 skips it, for example when testing.
if [ "${OSA_UPLOAD:-1}" != "0" ]; then
    # osa_upload (automate/osa_upload.sh) retries a failed upload with timeouts on every attempt
    source ${OSA_PUBLIC_REPO}/automate/osa_upload.sh
    echo "Uploading the FAM data to the OSA website" | tee -a ${LOGFILE}
    FAILED=0
    osa_upload ${OSAscreeners}/fam screeners --exclude=archive || FAILED=$((FAILED + 1))
    osa_upload ${OSAprofiles} . --exclude=archive || FAILED=$((FAILED + 1))
    if [ ${FOLLOW} -eq 0 ]; then
        # fam keeps the same retention on the website as here (the owner 12/02, DEV twin of osa_prod 2bccd53): dated files
        # moved to archive/ here are deleted on the server too (--delete-after; archive/ is never deleted)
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
