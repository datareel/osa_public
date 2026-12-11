#!/bin/bash
#
# osa_sip_job.sh - runs one of the SIP manager's supervised jobs (cpp/osa_managers/supervised_jobs.h, 12/04/2026: the
# every-minute crontab lines folded into the SIP manager) the way its crontab line did:
#
#   osa_sip_job.sh [--keys] [--alert NAME] -- COMMAND [ARGS...]
#       --keys        source automate/osa_keys.sh first (the hold managers' lines: ". osa_keys.sh; ...")
#       --alert NAME  COMMAND's output appended to $OSAlogs/NAME_cron.log, then automate/osa_cron_alert.sh NAME $? LOG
#                     (the core promote-due line's alert, unchanged)
#   Exit code: COMMAND's.
#
# NOTICE: Rules based automation from public market data. It is not financial advice.

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

if [ -z "${OSA_REPO}" ]; then
    export OSA_REPO=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
fi
KEYS=0
ALERT=""
while [ $# -gt 0 ]; do
    case "$1" in
        --keys)  KEYS=1; shift ;;
        --alert) [ $# -ge 2 ] || { echo "osa_sip_job.sh: --alert needs a NAME"; exit 64; }; ALERT=$2; shift 2 ;;
        --)      shift; break ;;
        *)       echo "usage: osa_sip_job.sh [--keys] [--alert NAME] -- COMMAND [ARGS...]"; exit 64 ;;
    esac
done
[ $# -gt 0 ] || { echo "osa_sip_job.sh: no COMMAND"; exit 64; }
if [ ${KEYS} -eq 1 ]; then
    . ${OSA_REPO}/automate/osa_keys.sh
fi
if [ -z "${ALERT}" ]; then
    exec "$@"
fi
if [ -z "${OSAlogs}" ]; then
    source ${OSA_REPO}/bash/env/set_vars.sh > /dev/null
fi
LOG=${OSAlogs}/${ALERT}_cron.log
"$@" >> "${LOG}" 2>&1
${OSA_REPO}/automate/osa_cron_alert.sh "${ALERT}" $? "${LOG}"
