#!/bin/bash
#
# osa_premarket_ready_cron.sh - the scheduled readiness run (osa_models_prod2.crontab: Sun-Thu 22:00, Mon-Fri 02:30 /
# 03:30). Runs osa_premarket_ready.sh --alert under one flock -n and a timeout, and is never silent when the run did
# not complete: a run killed by the timeout (exit 124), a run skipped because the lock is held, or any exit other than
# 0 (READY) and 1 (a FAIL: osa_premarket_ready.sh --alert sent its own alert) sends an email (osa_alert_mail.sh) and a
# push (osa_alert_push.sh): "OSA readiness did not complete on <host> at HH:MM (timeout|lock held|exit N)".
#   osa_premarket_ready_cron.sh [osa_premarket_ready.sh options]     (--alert is always added)
# Env: OSA_READY_CRON_LOCK (default $OSAvar/osa_premarket_ready.lock), OSA_READY_CRON_TIMEOUT (seconds, default 900),
# OSA_READY_CRON_READY / OSA_READY_CRON_MAIL / OSA_READY_CRON_PUSH (the programs; tests point them at stubs).
# Read-only like the preflight: it never stops, starts or signals anything but its own timed-out run.
# Exit codes: the preflight's (0 ready, 1 a FAIL), 124 timeout, 75 lock held, 64 bad options.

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
case "$1" in
    -h|--help) sed -n '2,/^# Exit codes/s/^# \{0,1\}//p' "$0"; exit 0 ;;
esac
if [ -f ${OSA_PUBLIC_REPO}/bash/env/set_vars.sh ]; then
    source ${OSA_PUBLIC_REPO}/bash/env/set_vars.sh > /dev/null
fi
LOCK=${OSA_READY_CRON_LOCK:-${OSAvar:-${OSAdata:-${HOME}/osa_data}/var}/osa_premarket_ready.lock}
LIMIT=${OSA_READY_CRON_TIMEOUT:-900}
READY=${OSA_READY_CRON_READY:-${OSA_PUBLIC_REPO}/automate/osa_premarket_ready.sh}
MAIL=${OSA_READY_CRON_MAIL:-${OSA_PUBLIC_REPO}/automate/osa_alert_mail.sh}
PUSH=${OSA_READY_CRON_PUSH:-${OSA_PUBLIC_REPO}/automate/osa_alert_push.sh}
case "${LIMIT}" in ''|*[!0-9]*) echo "ERROR - OSA_READY_CRON_TIMEOUT must be whole seconds"; exit 64 ;; esac

not_complete() {    # not_complete WHY
    local text="OSA readiness did not complete on $(hostname -s) at $(date '+%H:%M') ($1)"
    echo "${text}"
    { echo "${text}."; echo; echo "Lock: ${LOCK}; timeout ${LIMIT} s; log: this run's cron log."; } \
        | "${MAIL}" "OSA READINESS NOT COMPLETE $(hostname -s) $(date '+%m-%d %H:%M')" \
        || echo "osa_premarket_ready_cron: alert email NOT sent" >&2
    echo "${text}" | "${PUSH}" 2> /dev/null
    case $? in
        0|2) ;;
        *) echo "osa_premarket_ready_cron: alert push NOT sent" >&2 ;;
    esac
}

mkdir -p "$(dirname "${LOCK}")" 2> /dev/null
exec 9>> "${LOCK}" || { not_complete "lock file not writable"; exit 75; }
if ! flock -n 9; then
    not_complete "lock held"
    exit 75
fi
timeout -k 30 "${LIMIT}" nice -n 19 "${READY}" --alert "$@" 9>&-
RC=$?
case ${RC} in
    0|1) ;;
    124|137) not_complete "timeout"; RC=124 ;;
    *) not_complete "exit ${RC}" ;;
esac
exit ${RC}
