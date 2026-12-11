#!/bin/bash
#
# osa_ocacore_export.sh - the trader cores' results for https://ocacore.com/ (cpp/bin/osa_ocacore_export): writes
# $OSAdata/ocacore/osa_cores.json (contract ocacore-site/1, websites repo tools/ocacore/SITE_EXPORT_CONTRACT.md) and,
# with --upload, copies just that file to the web server's osa_data/ocacore/ (automate/osa_upload.sh, no --delete).
# the author's own cores are never in the file (his trades stay behind his User Login).
#
#   osa_ocacore_export.sh [--upload] [--force] [osa_ocacore_export options]
#
# The SIP manager runs it (daily_jobs, personal 12/04: managers, not cron): every 10 minutes on market days, doing work
# 04:00-20:15 ET (outside that it exits at once), and once at 20:40 with --force after the flatten and the scoreboard.
# The manager's gate runs it on the active node only. --force: whatever the time. --print, --now, --cores, --data,
# --out: passed to the program (--print writes and uploads nothing). OSA_OCACORE_UPLOAD=off in ~/.config/osa/alerts.env
# stops the upload (the file is still written). OSA_OCACORE_HIDE="key key" in alerts.env leaves those cores out
# (osa_ocacore_export --list keys) unless --cores. Without --cores the program publishes sip_rules (the production
# rule based core) and sip_ai (the one AI trader), each only under its code name from $OSAdata/etc/ocacore_site.json,
# which also holds the AI switch "show_ai" (personal 12/10/2026; docs/automation/osa_ocacore_export.md). One run at a time
# (flock).
# Exit: 0 done or outside the hours, 1 the export or the upload failed, 3 another run is active, 64 bad options.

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
export OSA_DATA=${OSA_DATA:-${OSAdata}}
unset OSA_CORE OSA_CORE_MAIN_DATA
ENVF=${OSA_ALERT_ENV:-${HOME}/.config/osa/alerts.env}
[ -f "${ENVF}" ] && source "${ENVF}"
BIN=${OSA_REPO}/cpp/bin/osa_ocacore_export
UPLOAD=0
FORCE=0
PRINT=0
ARGS=()
for a in "$@"; do
    case "${a}" in
        --upload) UPLOAD=1 ;;
        --force) FORCE=1 ;;
        --print|--list|-h|--help) PRINT=1; ARGS+=("${a}") ;;
        *) ARGS+=("${a}") ;;
    esac
done
if [ ! -x "${BIN}" ]; then
    echo "ERROR - ${BIN} is not built (cmake --build cpp/build --target osa_ocacore_export)"
    exit 1
fi
if [ "${PRINT}" == 1 ]; then
    exec "${BIN}" "${ARGS[@]}"
fi
# the cores kept off the site (OSA_OCACORE_HIDE), unless the caller picked its own --cores
# (review 12/10 F1: fails closed: a failed --list-public stops the run, and --cores is always passed, even empty, so
# a hide list that hides every public core publishes none, never all)
PUBLIC=""
if [ -n "${OSA_OCACORE_HIDE:-}" ] || [ "${UPLOAD}" == 1 ]; then
    PUBLIC=$("${BIN}" --data "${OSA_DATA}" --list-public) || {
        echo "$(date '+%F %T') ERROR osa_ocacore_export: --list-public failed: nothing written or uploaded"; exit 1; }
fi
if [ -n "${OSA_OCACORE_HIDE:-}" ] && [[ " ${ARGS[*]} " != *" --cores "* ]]; then
    KEEP=""
    for k in ${PUBLIC}; do         # hide from the public set only (never widen it)
        [[ " ${OSA_OCACORE_HIDE//,/ } " == *" ${k} "* ]] || KEEP="${KEEP:+${KEEP},}${k}"
    done
    ARGS+=(--cores "${KEEP}")
fi
# F2: an upload publishes public cores only: a --cores key that is not public (an internal key) is refused with --upload
if [ "${UPLOAD}" == 1 ]; then
    PREV=""
    for a in "${ARGS[@]}"; do
        if [ "${PREV}" == "--cores" ]; then
            for k in ${a//,/ }; do
                if [[ " $(echo ${PUBLIC}) " != *" ${k} "* ]]; then
                    echo "ERROR - osa_ocacore_export: --cores ${k} is not a public core (--list-public): it is never uploaded; drop --upload for a private check"
                    exit 64
                fi
            done
        fi
        PREV=${a}
    done
fi
# the hours: 04:00-20:15 ET (the cores trade 04:00-20:00; the last run after 20:00 has the flatten)
if [ "${FORCE}" == 0 ]; then
    HM=$(date +%H%M)
    if [ "${HM}" -lt 400 ] || [ "${HM}" -gt 2015 ]; then
        exit 0
    fi
fi
STATE=${OSAvar}/osa_ocacore_export
mkdir -p "${STATE}" || exit 1
exec 9> "${STATE}/run.lock"
if ! flock -n 9; then
    echo "$(date '+%F %T') osa_ocacore_export: another run is active"
    exit 3
fi
OUT=$(timeout 120 nice -n 10 "${BIN}" --data "${OSA_DATA}" "${ARGS[@]}" 2>&1)
RC=$?
echo "$(date '+%F %T') ${OUT}"
if [ ${RC} -ne 0 ]; then
    [ ${RC} -eq 64 ] && exit 64
    exit 1
fi
if [ "${UPLOAD}" == 1 ]; then
    if [ "${OSA_OCACORE_UPLOAD:-on}" == "off" ]; then
        echo "$(date '+%F %T') osa_ocacore_export: upload off (OSA_OCACORE_UPLOAD=off)"
        exit 0
    fi
    # F3: the file the program wrote: --out, else <--data>/ocacore/osa_cores.json (the caller's --data wins, as in the program)
    DDIR=${OSA_DATA} OUTF="" PREV=""
    for a in "${ARGS[@]}"; do
        [ "${PREV}" == "--out" ] && OUTF=${a}
        [ "${PREV}" == "--data" ] && DDIR=${a}
        PREV=${a}
    done
    FILE=${OUTF:-${DDIR}/ocacore/osa_cores.json}
    source ${OSA_REPO}/automate/osa_upload.sh
    # the server folder is made once (osa_upload's mkdir is one more ssh call; the mark keeps it to the first upload)
    [ -f "${STATE}/remote_dir_ok" ] || export OSA_UPLOAD_MKDIR=1
    if osa_upload "${FILE}" ocacore; then
        touch "${STATE}/remote_dir_ok"
    else
        echo "$(date '+%F %T') ERROR osa_ocacore_export: upload of ${FILE} failed"
        exit 1
    fi
fi
exit 0
