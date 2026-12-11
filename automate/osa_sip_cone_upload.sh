#!/bin/bash
#
# Upload of the forecast cone charts (INTERNAL ONLY) to the website's data folder, for the admin page's
# "Forecast cones" page (/stocks/osa_admin_page/forecast_cone.php, behind the OSA admin login).
#
# osa_sip_cone (started by osa_sip_run after the lists are published, docs/automation/osa_sip_cone.md) writes
#   ${OSAvar}/internal/screeners/sip/reports/forecast/sip_forecast_latest.json
#   ${OSAvar}/internal/screeners/sip/reports/forecast/charts/sip_forecast_<TICKER>_<phase>.png
# Only those two kinds of files are sent (not the per-run sip_forecast_<stamp>.json), to the SAME relative path under
# ${OSA_UPLOAD_DEST} on the server (var/internal/screeners/sip/reports/forecast): outside the web root, never under
# screeners/ (the public pages' data). The website sends them only to a signed-in OSA admin (file.php). The charts
# are labeled internal only: never copy them to a public page or a public upload.
#
# USAGE
#   osa_sip_cone_upload.sh [--wait-newer EPOCH] [--max-wait SEC] [--dry-run]
#     --wait-newer EPOCH  first wait until sip_forecast_latest.json is at least that new (the cone runs detached
#                         after the publish, so a run's own cone can land after the run's upload); default: no wait
#     --max-wait SEC      how long to wait (default 45); still not newer = nothing uploaded (the next run's will be)
#     --dry-run           rsync -n: list what would be sent, send nothing
#
# osa_sip_screener.sh starts it in the background after a production run's upload when the cone is on
# (${OSAvar}/osa_sip_run_cpp/cone.on or OSA_SIP_CONE=on) and OSA_SIP_CONE_UPLOAD is not off. A dev core
# (OSA_UPLOAD_PREFIX) uploads under its cores/<name>/ only (osa_upload); OSA_UPLOAD=0 skips the upload.
# Off switch: OSA_SIP_CONE_UPLOAD=off, or the file ${OSAvar}/osa_sip_run_cpp/cone_upload.off.
#
# Exit codes: 0 uploaded (or nothing to do / switched off), 1 the upload failed, 64 bad options.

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

NEWER=""
MAX_WAIT=45
DRY=""
while [ $# -gt 0 ]; do
    case "$1" in
        --wait-newer) NEWER="$2"; shift 2 ;;
        --max-wait) MAX_WAIT="$2"; shift 2 ;;
        --dry-run) DRY="-n"; shift ;;
        -h|--help) sed -n '2,30p' "$0"; exit 0 ;;
        *) echo "ERROR - unknown option: $1 (try --help)" >&2; exit 64 ;;
    esac
done
if [ -n "${NEWER}" ] && ! [[ "${NEWER}" =~ ^[0-9]+$ ]]; then
    echo "ERROR - --wait-newer needs a Unix time" >&2; exit 64
fi
if ! [[ "${MAX_WAIT}" =~ ^[0-9]+$ ]]; then
    echo "ERROR - --max-wait needs seconds" >&2; exit 64
fi

REL=var/internal/screeners/sip/reports/forecast
SRC=${OSAvar}/internal/screeners/sip/reports/forecast

case "$(echo "${OSA_SIP_CONE_UPLOAD:-}" | tr 'A-Z' 'a-z')" in
    off|0|no|false) echo "OSA_SIP_CONE_UPLOAD=off: not uploading the cone charts"; exit 0 ;;
esac
if [ -z "${OSA_SIP_CONE_UPLOAD}" ] && [ -f "${OSAvar}/osa_sip_run_cpp/cone_upload.off" ]; then
    echo "${OSAvar}/osa_sip_run_cpp/cone_upload.off: not uploading the cone charts"; exit 0
fi
if [ "${OSA_UPLOAD:-1}" == "0" ] && [ -z "${DRY}" ]; then
    echo "OSA_UPLOAD=0: not uploading ${SRC}"
    exit 0
fi

if [ -n "${NEWER}" ]; then
    T=0
    while :; do
        M=$(stat -c %Y "${SRC}/sip_forecast_latest.json" 2>/dev/null || echo 0)
        [ "${M}" -ge "${NEWER}" ] && break
        if [ ${T} -ge ${MAX_WAIT} ]; then
            echo "No cone newer than $(date -d @${NEWER} '+%H:%M:%S') after ${MAX_WAIT} s: nothing uploaded"
            exit 0
        fi
        sleep 3
        T=$((T + 3))
    done
fi
if [ ! -f "${SRC}/sip_forecast_latest.json" ]; then
    echo "Nothing to upload: no ${SRC}/sip_forecast_latest.json"
    exit 0
fi

# One cone upload at a time
if command -v flock > /dev/null 2>&1; then
    mkdir -p "${OSAvar}" 2>/dev/null
    exec 9> "${OSAvar}/osa_sip_cone_upload.lock"
    flock -w 300 9 || { echo "ERROR - another cone upload has held the lock for 5 minutes"; exit 1; }
fi

export OSA_UPLOAD_SITE=internal          # the internal (admin) site: website/internal.updaters decides who uploads
source ${OSA_PUBLIC_REPO}/automate/osa_upload.sh
# the folder may not exist on the server yet (osa_upload makes it); the filters keep the latest JSON and the charts
OSA_UPLOAD_MKDIR=1
osa_upload "${SRC}/" "${REL}" ${DRY} --include=/sip_forecast_latest.json --include=/charts/ \
    '--include=/charts/sip_forecast_*.png' --exclude='*'
exit $?
