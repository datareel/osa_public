#!/bin/bash
#
# OSA TAM runner - the cron entry point.
#
#   run_osa_tam_model.sh            a full run, after the close: the swing trades top 10 and every watch
#                                   list's swing trade plans (osa_tam_swing_trades.py), then the detailed
#                                   technical report of every watch list ticker and every top 10 ticker of
#                                   TAM and FAM with each watch list's technical analysis table (the
#                                   profiles page's "Technical analysis" tab, osa_tam_watchlists.sh -x),
#                                   then the swing trade pages
#                                   again so their cards link to those reports, then the upload
#   run_osa_tam_model.sh --follow   every hour of the session: the active swing trade plans move on the
#                                   latest hourly bars (fills, sell points, stops), the pages are written
#                                   again and uploaded; nothing else runs
#   run_osa_tam_model.sh [--follow] --core NAME
#                                   a dev core (automate/osa_hold_core.sh): its own root ($OSA_DEV_DATA/cores/hold/tam/NAME)
#                                   and params ($OSA_DEV_DATA/var/osa_hold/tam/NAME/params.json), the main core's bars of the
#                                   slot (bars_latest.json, under 6 h old, the missing symbols from Yahoo), no
#                                   detailed reports, no upload
#
# Schedule (osa_prod's, US Eastern, weekdays that are trading days): full 03:00 and 20:30; --follow at :35 10-15
# and 16:10 (13:10 on an early close day, and no follow run at or after the early close). The TAM / FAM manager
# runs it (automate/osa_hold_manager.sh --model tam ensure from cron: catch-up windows, time limits, the node
# gate, holidays, early closes); docs/automation/osa_hold_manager.md has the cron lines that are the fallback.
#
# The core's live params ($OSAvar/osa_hold/tam/main/params.json, python/osa_hold/osa_hold/params.py) are read at
# the start of every run. The main core keeps its bars in $OSAvar/osa_hold/tam/bars_latest.json for the dev cores.
#
# OSA_UPLOAD=0 skips the uploads.
#
# Exit codes: 0 done, 1 error (a step did not run, or writing the update time or an upload failed),
# 2 done but some tickers were not processed, 3 another run is active.
# ${OSAall_stocks}/osa_tam_last_update.txt (the detailed reports) is only updated when the detailed
# analysis ran (0 or 2); the swing trade pages carry their own run time (screeners/tam/reports).

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

FOLLOW=0
CORE=main
while [ $# -gt 0 ]; do
    case "$1" in
        --follow) FOLLOW=1; shift ;;
        --core) CORE=$2; shift 2 ;;
        -h|--help) awk 'NR > 1 && /^#/ { sub(/^# ?/, ""); print; next } NR > 1 { exit }' "$0"; exit 0 ;;
        *) echo "ERROR - Unknown option: $1 (see --help)"; exit 1 ;;
    esac
done

# Set the timezone
if [ -z "${TZ}" ]; then
    export TZ="America/New_York"
fi

# This script's own checkout (osa_public), as osa_prod's OSA_REPO; OSA_PUBLIC_REPO is what set_vars.sh reads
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
# the data flags (osa_data_flags.sh, design rule 11/18): who writes screeners (a dev core writes only its own root)
source "$(dirname "${BASH_SOURCE[0]}")/osa_data_flags.sh"       # osa_public's own copy: this repo is "osa_public"
if [ "${CORE}" = "main" ]; then
    osa_data_gate run_osa_tam_model write screeners || exit 0
fi

# a dev core (osa_hold_core.sh): its own root and params, the main core's bars of the slot, no upload
MAIN_VAR=${OSAvar}
BARS_ARGS=(--record-bars ${MAIN_VAR}/osa_hold/tam/bars_latest.json)
if [ "${CORE}" != "main" ]; then
    [[ "${CORE}" =~ ^[A-Za-z0-9_-]+$ ]] || { echo "ERROR - bad core name ${CORE}"; exit 64; }
    # 12/04/2026: a dev core's root and params are DEV's ($OSA_DEV_DATA), never under the main root (production's)
    DEV_DATA=${OSA_DEV_DATA:-${HOME}/osa_public_data}
    CORE_ROOT=${DEV_DATA}/cores/hold/tam/${CORE}
    [ -d ${CORE_ROOT} ] || { echo "ERROR - no core ${CORE} (osa_hold_core.sh init tam ${CORE})"; exit 64; }
    export OSA_HOLD_PARAMS=${DEV_DATA}/var/osa_hold/tam/${CORE}/params.json
    BARS=${MAIN_VAR}/osa_hold/tam/bars_latest.json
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
[ "${CORE}" = "main" ] && mkdir -p ${MAIN_VAR}/osa_hold/tam
# the main core's params (12/04/2026): DEV's own ($OSA_DEV_DATA/var/osa_hold/tam/main/params.json: osa_hold_core.sh
# promote writes it) when DEV has them, else production's ($OSAvar/osa_hold/tam/main/params.json, read only)
if [ "${CORE}" = "main" ] && [ -z "${OSA_HOLD_PARAMS}" ] && [ -f ${OSA_DEV_DATA:-${HOME}/osa_public_data}/var/osa_hold/tam/main/params.json ]; then
    export OSA_HOLD_PARAMS=${OSA_DEV_DATA:-${HOME}/osa_public_data}/var/osa_hold/tam/main/params.json
fi

PYTHON=${OSA_PYTHON:-python3}
SWING=${OSA_PYTHON_HOME}/osa_tam/osa_tam_swing_trades.py
STAMP=$(date +%Y%m%d_%H%M%S)
if [ ${FOLLOW} -eq 1 ]; then
    LOGFILE=${OSAlogs}/run_osa_tam_follow_${STAMP}.log
else
    LOGFILE=${OSAlogs}/run_osa_tam_model_${STAMP}.log
fi
ERROR_LEVEL=0

mkdir -p ${OSAlogs}
cat /dev/null > ${LOGFILE}

# The swing trade plans: osa_tam_swing_trades.py with the given options; sets SWING_RC
swing() {
    ${PYTHON} ${SWING} --data-dir ${OSAdata} "${BARS_ARGS[@]}" "$@" 2>&1 | tee -a ${LOGFILE}
    SWING_RC=${PIPESTATUS[0]}
}

source ${OSA_PUBLIC_REPO}/automate/osa_upload.sh
# OSA_UPLOAD=0 skips every upload, for example when testing
upload() {
    if [ "${OSA_UPLOAD:-1}" = "0" ]; then
        return 0
    fi
    osa_upload "$@"
}

if [ ${FOLLOW} -eq 1 ]; then
    echo "Following the OSA TAM swing trade plans at $(date +"%m/%d/%Y %I:%M:%S %p %Z")" | tee -a ${LOGFILE}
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

START=$(date +"%m/%d/%Y %I:%M:%S %p %Z")
echo "Starting the OSA TAM model run at ${START}" | tee -a ${LOGFILE}

# 1. The swing trades top 10 and the watch lists' swing trade plans
echo "Swing trades: the top 10 and every watch list" | tee -a ${LOGFILE}
swing
case ${SWING_RC} in
    0) ;;
    2) echo "WARNING - Swing trades done, but some stocks could not be analyzed" | tee -a ${LOGFILE}; ERROR_LEVEL=2 ;;
    3) echo "INFO - Another TAM swing trade run is active, swing trades skipped" | tee -a ${LOGFILE} ;;
    *) echo "ERROR - The swing trade run failed (exit code ${SWING_RC})" | tee -a ${LOGFILE}; ERROR_LEVEL=1 ;;
esac

# 2. The detailed technical report of every watch list ticker and every TAM and FAM top 10 ticker,
#    and each watch list's technical analysis table (profiles/<profile>/reports/<list>.html)
EXTRA=${OSAtam_work}/osa_tam_top10_tickers.txt     # var/osa_tam (set_vars.sh; proc/ before 2026-11-02n)
mkdir -p ${OSAtam_work}
cat /dev/null > ${EXTRA}
for CSV in ${OSAscreeners}/tam/reports/tam_top10.csv ${OSAscreeners}/fam/reports/fam_top10.csv; do
    if [ -s ${CSV} ]; then
        awk -F, 'NR > 1 && $1 != "" { print $1 }' ${CSV} >> ${EXTRA}
    fi
done

if [ "${CORE}" = "main" ]; then
    ${OSA_PUBLIC_REPO}/automate/osa_tam_watchlists.sh -x ${EXTRA} 2>&1 | tee -a ${LOGFILE}
    # The exit code of osa_tam_watchlists.sh, not of tee: $? after a pipe is the last command's
    # code (tee, always 0) and every [ ] test replaces $? again, so save it once
    RC=${PIPESTATUS[0]}
else
    RC=3                                    # a dev core: no detailed reports (they are main's)
fi

DETAILED=1
case ${RC} in
    0)
	;;
    2)
	echo "WARNING - TAM detailed reports completed but not all tickers were processed" | tee -a ${LOGFILE}
	ERROR_LEVEL=2
	;;
    3)
	echo "INFO - Another TAM detailed analysis is active, skipped" | tee -a ${LOGFILE}
	DETAILED=0
	;;
    *)
	echo "ERROR - The TAM detailed analysis reported a fatal error (exit code ${RC}) and did not run" | tee -a ${LOGFILE}
	echo "ERROR - The last update time was not changed" | tee -a ${LOGFILE}
	DETAILED=0
	ERROR_LEVEL=1
	;;
esac

# 3. The swing trade pages again (a follow run), so the cards link to today's detailed reports
if [ ${SWING_RC} -eq 0 ] || [ ${SWING_RC} -eq 2 ]; then
    [ "${CORE}" = "main" ] && BARS_ARGS=()     # the full run's bars stay the ones kept for the dev cores
    swing --follow
    if [ ${SWING_RC} -ne 0 ] && [ ${SWING_RC} -ne 2 ]; then
        echo "WARNING - The swing trade pages were not rewritten (exit code ${SWING_RC}); the links follow next run" | tee -a ${LOGFILE}
    fi
fi

END=$(date +"%m/%d/%Y %I:%M:%S %p %Z")
echo "TAM model run completed at ${END}" | tee -a ${LOGFILE}
echo "" | tee -a ${LOGFILE}

# Time of this update (Unix time), read by the website's update status page. Only written when
# the detailed analysis ran (exit code 0 or 2). Written to a temporary file and renamed, so a
# reader never sees a half written time.
if [ ${DETAILED} -eq 1 ]; then
    date +%s > ${OSAall_stocks}/.osa_tam_last_update.txt.tmp && \
	mv -f ${OSAall_stocks}/.osa_tam_last_update.txt.tmp ${OSAall_stocks}/osa_tam_last_update.txt
    if [ $? -ne 0 ]; then
	echo "ERROR - Could not write ${OSAall_stocks}/osa_tam_last_update.txt" | tee -a ${LOGFILE}
	ERROR_LEVEL=1
    fi
fi

echo "Rsyncing data to the OSA website" | tee -a ${LOGFILE}

# osa_upload (automate/osa_upload.sh) retries a failed upload with timeouts on every attempt;
# see that file for the settings (OSA_UPLOAD_RETRIES, OSA_UPLOAD_KEY, ...)
UPLOAD_ERRORS=0
# all_stocks keeps the same retention on the website as here (the owner 12/02, DEV twin of osa_prod 2bccd53): the dated
# files that move into archive/ here are deleted on the server after the copy (--delete-after; archive/ and the
# upload's own excludes are never deleted). osa_public uploads only when it is named in the website flags.
upload ${OSAall_stocks} . --exclude=archive --delete-after || UPLOAD_ERRORS=$((UPLOAD_ERRORS + 1))
for DIR in $OSAprofiles $OSAscreeners; do
    upload ${DIR} . --exclude=archive
    if [ $? -ne 0 ]; then
	UPLOAD_ERRORS=$((UPLOAD_ERRORS + 1))
    fi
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
