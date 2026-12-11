#!/bin/bash
#
# osa_premarket_ready.sh - the READ-ONLY 4 AM readiness preflight of OSA (cpp/bin/osa_ready): one PASS / WARN / FAIL
# row per check (crontab, managers, binaries, git, dev cores, paper config, Webull paper, Finviz token, calendar, disk,
# news worker, step runner, data feeds, last runs, kill switches, replication, C++ choice + program files on both
# nodes), a summary line. Checks point at osa_prod only (its cpp/bin, git checkout, trader, keys, the replication hub,
# cpp/bin/osa_config_sync and the backup osa_prod checkout); nothing reads osa_public.
#   osa_premarket_ready.sh [--json] [--no-write] [--no-remote] [--no-network] [--no-broker]
#   osa_premarket_ready.sh --remedy [--dry-run]   (the 02:30 run) a manager not alive gets its own crontab
#                                                 ensure line run once, then check 2 runs again
#   osa_premarket_ready.sh --record               after each install: ~/.config/osa_ready/osa_prod_install_record.json
#   osa_premarket_ready.sh --alert ...            also email the rows on any FAIL (osa_alert_mail.sh), a short
#                                                 text and a Pushover push (osa_alert_push.sh)
# The result: $OSAproc/admin/premarket_ready.json + .txt. Never prints a key, token or account id; never stops,
# starts or signals anything, never edits the crontab or trading state.
# Exit codes: 0 no FAIL, 1 a FAIL, 64 bad options.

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
case "$1" in
    -h|--help) sed -n '2,/^# Exit codes/s/^# \{0,1\}//p' "$0"; exit 0 ;;
esac
source ${OSA_REPO}/bash/env/set_vars.sh > /dev/null
export OSA_DATA=${OSAdata}
export OSAetc OSAvar OSAproc OSAlogs

ALERT=no
ARGS=()
for A in "$@"; do
    if [ "${A}" == "--alert" ]; then
        ALERT=yes
    else
        ARGS+=("${A}")
    fi
done
READY=${OSA_READY_BIN:-${OSA_REPO}/cpp/bin/osa_ready}
if [ "${ALERT}" != "yes" ]; then
    exec "${READY}" "${ARGS[@]}"
fi
# --alert: the same run, its rows kept for the email on a FAIL (exit 1)
OUT=$(mktemp "${TMPDIR:-/tmp}/osa_ready.XXXXXX") || exit 1
"${READY}" "${ARGS[@]}" > "${OUT}" 2>&1
RC=$?
cat "${OUT}"
if [ ${RC} -eq 1 ]; then
    { echo "OSA premarket readiness FAILED on $(hostname -s) at $(date '+%Y-%m-%d %H:%M:%S %Z'):"; echo
      grep -E '^(FAIL|WARN)' "${OUT}"; echo; tail -n 1 "${OUT}"; echo; echo "Full rows:"; cat "${OUT}"; } \
        | ${OSA_REPO}/automate/osa_alert_mail.sh "OSA READINESS FAIL $(hostname -s) $(date '+%m-%d %H:%M')" \
        || echo "osa_premarket_ready: alert email NOT sent (see the line above)" >&2
    # the short text (OSA_ALERT_SMS): "OSA READY FAIL host HH:MM: #2 managers, #7 webull - see email"
    FAILS=$(awk '$1 == "FAIL" { n = tolower($3); printf "%s#%s %s", (c++ ? ", " : ""), $2, n }' "${OUT}")
    echo "OSA READY FAIL $(hostname -s) $(date '+%H:%M'): ${FAILS} - see email" \
        | ${OSA_REPO}/automate/osa_alert_mail.sh --sms 2> /dev/null
    case $? in
        0|2) ;;
        *) echo "osa_premarket_ready: alert text NOT sent" >&2 ;;
    esac
    # the phone push (Pushover, EPDB alerts/pushover), priority 1
    echo "OSA READY FAIL $(hostname -s) $(date '+%H:%M'): ${FAILS} - see email" \
        | ${OSA_REPO}/automate/osa_alert_push.sh 2> /dev/null
    case $? in
        0|2) ;;
        *) echo "osa_premarket_ready: alert push NOT sent" >&2 ;;
    esac
fi
rm -f "${OUT}"
exit ${RC}
