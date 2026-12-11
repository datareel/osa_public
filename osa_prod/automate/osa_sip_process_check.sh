#!/bin/bash
#
# osa_sip_process_check.sh - the SIP process checker (cpp/bin/osa_proc_check): did the SIP processing of a day run the
# way the schedule says it should? One PASS / FAIL / ERROR / WARN / NO IMPACT / INFO row per check, written as CSV,
# TXT, PNG and the index the admin page reads ($OSAproc/admin/osa_process_checking/sip).
#   osa_sip_process_check.sh [--date YYYY-MM-DD|today|yesterday] [--days N] [--out DIR] [--color auto|always|never]
#                            [--quiet] [--no-png] [--keep-days N] [--crontab FILE] [--upload]
#     --upload   then copy the report folder to the server (osa_admin_upload.sh osa_process_checking/sip)
# Cron: hourly :07 (4-23) and 02:07 --days 2, both with --quiet --upload.
# Alerts (11/23, automate/osa_alert.sh): an ERROR / FAIL day and a failed upload; OSA_PROC_CHECK_ALERTS=off: none.
# Exit 0 no ERROR / FAIL day, 1 an ERROR / FAIL day (or the upload failed), 64 bad options.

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
export OSAvar OSAetc OSAproc OSAlogs
UPLOAD=0
ARGS=()
for arg in "$@"; do
    case "${arg}" in
        --upload) UPLOAD=1 ;;
        -h|--help) sed -n '2,/^# Exit/s/^# \{0,1\}//p' "$0"; exit 0 ;;
        *) ARGS+=("${arg}") ;;
    esac
done
OUTDIR=${OSAproc}/admin/osa_process_checking/sip
for ((i = 0; i < ${#ARGS[@]}; i++)); do [ "${ARGS[i]}" == "--out" ] && OUTDIR=${ARGS[i+1]}; done
MARK=$(mktemp) || exit 1
trap 'rm -f "${MARK}"' EXIT
${OSA_REPO}/cpp/bin/osa_proc_check "${ARGS[@]}"
RC=$?
[ ${RC} -eq 64 ] && exit 64
# 11/23 alerts (automate/osa_alert.sh; OSA_PROC_CHECK_ALERTS=off: none): an ERROR / FAIL day alerts with its failing
# checks, again when that set changes or after 6 h while it lasts, and "recovered" once on a clean run. A failed
# upload is its own alert.
ALERT=${OSA_PROC_CHECK_ALERT_CMD:-${OSA_REPO}/automate/osa_alert.sh}
AST=${OSA_ALERT_STATE:-${OSAvar}/osa_alerts}
if [ "${OSA_PROC_CHECK_ALERTS}" != "off" ]; then
    if [ ${RC} -eq 1 ]; then
        BAD=$(find "${OUTDIR}" -maxdepth 1 -name 'sip_process_check_*.csv' -newer "${MARK}" 2> /dev/null | sort \
              | xargs -r awk -F, '$5 == "FAIL" || $5 == "ERROR"')
        SIG=$(printf '%s\n' "${BAD}" | awk -F, 'NF {print $1 " " $4}' | sort -u | tr '\n' ';')
        { echo "The SIP process check found ERROR / FAIL rows:"
          printf '%s\n' "${BAD}" | awk -F, 'NF {print $1 " " $2 " " $5 " " $3 " / " $4}' | sort -u | head -n 20
          echo; echo "Rows (date,time,category,check,status,detail):"; printf '%s\n' "${BAD}" | head -n 40
          echo; echo "Reports: ${OUTDIR}"; } \
            | ${ALERT} open proc_check "SIP process check FAIL: $(printf '%s' "${SIG}" | cut -c1-80)" --quiet 360 --sig "${SIG}" > /dev/null 2>&1
    elif [ ${RC} -eq 0 ] && [ -f ${AST}/proc_check.state ]; then
        ${ALERT} clear proc_check "the SIP process check has no ERROR / FAIL day" > /dev/null 2>&1
    fi
fi
if [ ${UPLOAD} -eq 1 ]; then
    if ${OSA_REPO}/automate/osa_admin_upload.sh osa_process_checking/sip; then
        [ -f ${AST}/proc_check_upload.state ] && ${ALERT} clear proc_check_upload "the process check upload works again" > /dev/null 2>&1
    else
        RC=1
        [ "${OSA_PROC_CHECK_ALERTS}" != "off" ] && echo "osa_admin_upload.sh osa_process_checking/sip failed: the website's process check page is not current." \
            | ${ALERT} open proc_check_upload "process check upload FAILED" --quiet 360 > /dev/null 2>&1
    fi
fi
exit ${RC}
