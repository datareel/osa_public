#!/bin/bash
#
# osa_alert.sh - one OSA alert (email + short text + Pushover push) with de-duplication, for the shell jobs that had no
# alert of their own (11/23 alert gaps: core engine, replication, the process check, scheduled steps, cron jobs).
#   echo body | osa_alert.sh open KEY "SUBJECT" [--quiet MIN] [--sig TEXT]
#       a problem that lasts (a job failing, the hub down). The first call sends; while KEY stays open, later calls are
#       quiet for MIN minutes (default 30) unless --sig differs from the last sent one (a new set of failing checks).
#   echo body | osa_alert.sh event KEY "SUBJECT" [--quiet MIN]
#       a one-off (a process died and was restarted): sent, then nothing for KEY for MIN minutes (default 30).
#   osa_alert.sh clear KEY ["TEXT"]
#       the problem is gone: when KEY is open, ONE "recovered" email + push ("SUBJECT recovered: TEXT"); else nothing.
#   osa_alert.sh status                       every key: open / event, last sent, subject
# The push and the short text are the SUBJECT and the body's first line; the email is the whole body.
# Mute: touch $STATE/KEY.mute (one key) or $STATE/all.mute (every key of this script) - logged, never sent.
# Files: STATE = $OSA_ALERT_STATE (default $OSAvar/osa_alerts): KEY.state, KEY.lock; log $OSAlogs/osa_alerts.log.
# Senders: OSA_ALERT_MAIL_CMD / OSA_ALERT_PUSH_CMD (default automate/osa_alert_mail.sh / osa_alert_push.sh; tests
# point them at stubs). The KEY is [A-Za-z0-9_.-] only. A state is recorded only when a sender returned 0.
# Exit codes: 0 sent (or clear done), 1 nothing could be sent, 3 quiet (de-duplicated or muted), 64 bad options.

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

if [ -z "${OSA_REPO}" ]; then
    export OSA_REPO=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
fi
if [ -z "${OSAvar}" ] && [ -f ${OSA_REPO}/bash/env/set_vars.sh ]; then
    source ${OSA_REPO}/bash/env/set_vars.sh > /dev/null 2>&1
fi
STATE=${OSA_ALERT_STATE:-${OSAvar:-${HOME}/osa_data/var}/osa_alerts}
LOG=${OSA_ALERT_LOG:-${OSAlogs:-${HOME}/osa_data/logs}/osa_alerts.log}
MAIL=${OSA_ALERT_MAIL_CMD:-${OSA_REPO}/automate/osa_alert_mail.sh}
PUSH=${OSA_ALERT_PUSH_CMD:-${OSA_REPO}/automate/osa_alert_push.sh}
HOST=$(hostname -s)

usage() { sed -n '2,/^# Exit codes/s/^# \{0,1\}//p' "$0"; exit 64; }
note() { mkdir -p "$(dirname "${LOG}")" 2> /dev/null; echo "$(date '+%Y-%m-%d %H:%M:%S') $*" >> "${LOG}" 2> /dev/null; }

CMD=$1; KEY=$2
case "${CMD}" in
    open|event|clear) ;;
    status)
        for f in "${STATE}"/*.state; do
            [ -f "$f" ] || continue
            IFS=$'\t' read -r kind at sig subj < "$f"
            printf '%-40s %-5s %s  %s\n' "$(basename "$f" .state)" "${kind}" "$(date -d @"${at}" '+%m-%d %H:%M' 2> /dev/null)" "${subj}"
        done
        exit 0 ;;
    *) usage ;;
esac
[[ "${KEY}" =~ ^[A-Za-z0-9_.-]+$ ]] || usage
shift 2
mkdir -p "${STATE}" || exit 1
exec 8>> "${STATE}/${KEY}.lock"
flock -w 30 8 || { echo "osa_alert: ${KEY} locked" >&2; exit 1; }
SF=${STATE}/${KEY}.state
NOW=$(date +%s)
kind=""; at=0; lsig=""; lsubj=""
[ -f "${SF}" ] && IFS=$'\t' read -r kind at sig_ lsubj < "${SF}" && lsig=${sig_}
[[ "${at}" =~ ^[0-9]+$ ]] || at=0

oneline() { tr -cd '\11\12\15\40-\176' | tr '\n\t\r' '   ' | tr -s ' ' | sed 's/^ //; s/ $//'; }

send_all() {   # send_all SUBJECT BODY-FILE: email, short text, push; 0 when one of them sent
    local subject=$1 body=$2 first short ok=1 rc
    first=$(grep -m1 -v '^[[:space:]]*$' "${body}" | oneline)
    short="${subject}${first:+: ${first}}"
    timeout 120 "${MAIL}" "${subject}" < "${body}" > /dev/null 2>&1; rc=$?; [ ${rc} -eq 0 ] && ok=0; local rm=${rc}
    printf '%s' "${short}" | timeout 120 "${MAIL}" --sms > /dev/null 2>&1; rc=$?; [ ${rc} -eq 0 ] && ok=0; local rs=${rc}
    printf '%s' "${short}" | timeout 120 "${PUSH}" > /dev/null 2>&1; rc=$?; [ ${rc} -eq 0 ] && ok=0; local rp=${rc}
    note "${KEY} sent (mail ${rm} text ${rs} push ${rp}): ${short:0:200}"
    return ${ok}
}

muted() { [ -f "${STATE}/${KEY}.mute" ] || [ -f "${STATE}/all.mute" ]; }

if [ "${CMD}" == "clear" ]; then
    [ "${kind}" == "open" ] || exit 0
    TEXT=$(printf '%s' "$*" | oneline)
    if muted; then note "${KEY} recovered (muted, not sent)"; rm -f "${SF}"; exit 3; fi
    B=$(mktemp) || exit 1
    { echo "${TEXT:-back to normal}"; echo; echo "Host ${HOST}, $(date '+%Y-%m-%d %H:%M:%S %Z'). Problem first alerted: $(date -d @"${at}" '+%Y-%m-%d %H:%M')."; } > "${B}"
    send_all "OSA ${HOST}: ${lsubj#OSA ${HOST}: } recovered" "${B}"
    rm -f "${B}" "${SF}"
    exit 0
fi

SUBJECT=$1; shift
QUIET=30; SIG=""
while [ $# -gt 0 ]; do
    case "$1" in
        --quiet) QUIET=$2; shift 2 ;;
        --sig) SIG=$(printf '%s' "$2" | oneline | cut -c1-300); shift 2 ;;
        *) usage ;;
    esac
done
[[ "${QUIET}" =~ ^[0-9]+$ ]] || usage
SUBJECT=$(printf '%s' "${SUBJECT}" | oneline | cut -c1-150)
[ -n "${SUBJECT}" ] || usage
case "${SUBJECT}" in "OSA ${HOST}: "*) ;; *) SUBJECT="OSA ${HOST}: ${SUBJECT}" ;; esac
B=$(mktemp) || exit 1
trap 'rm -f "${B}"' EXIT
cat > "${B}"
[ -s "${B}" ] || echo "${SUBJECT}" > "${B}"
printf '\n-- %s, %s (osa_alert.sh %s %s; mute: touch %s/%s.mute)\n' "${HOST}" "$(date '+%Y-%m-%d %H:%M:%S %Z')" \
    "${CMD}" "${KEY}" "${STATE}" "${KEY}" >> "${B}"

if [ -n "${kind}" ] && [ $(( NOW - at )) -lt $(( QUIET * 60 )) ]; then
    if [ "${CMD}" == "event" ] || [ "${kind}" == "event" ] || [ -z "${SIG}" ] || [ "${SIG}" == "${lsig}" ]; then
        note "${KEY} quiet (last sent $(( (NOW - at) / 60 )) min ago): ${SUBJECT:0:150}"
        exit 3
    fi
fi
if muted; then note "${KEY} muted, not sent: ${SUBJECT:0:150}"; exit 3; fi
if send_all "${SUBJECT}" "${B}"; then
    printf '%s\t%s\t%s\t%s\n' "${CMD}" "${NOW}" "${SIG:--}" "${SUBJECT}" > "${SF}.new" && mv -f "${SF}.new" "${SF}"
    exit 0
fi
echo "osa_alert: ${KEY}: no sender succeeded" >&2
exit 1
