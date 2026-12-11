#!/bin/bash
#
# osa_alert_push.sh - one Pushover notification to the owner's phone: the text from stdin (plain ASCII, first 250
# characters), title "OSA", priority 1 (high: past quiet hours) unless OSA_ALERT_PUSH_PRIORITY is set.
#   echo text | osa_alert_push.sh
# The user key and app token come from the EPDB record alerts/pushover (Username = user key, Password = API
# token) at send time, loaded in this script's own shell from a private drsecrets folder (drsecrets.sh unchanged,
# no trading job can load them). They go only in the HTTPS POST body (curl, from 0600 files), never in argv, a URL or a
# log. Log: ~/.config/osa/push.log (time, HTTP status, Pushover status only).
# Off: OSA_ALERT_PUSH=off in ~/.config/osa/alerts.env. Exit codes: 0 sent, 1 not sent, 2 not configured / off.

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

ENVF=${OSA_ALERT_ENV:-${HOME}/.config/osa/alerts.env}
# settings only: a key in it (a *_KEY / *_SECRET / *_TOKEN / *_PASSWORD / OSA_PUSHOVER_USER name) refuses the whole file
# (12/10/2026: nothing stays plain text for keys; the Pushover keys live in the EPDB record alerts/pushover)
if [ -f "${ENVF}" ] && grep -qE '^[[:space:]]*(export[[:space:]]+)?([A-Z0-9_]*(_KEY|_SECRET|_TOKEN|_PASSWORD)|OSA_PUSHOVER_USER)[[:space:]]*=' "${ENVF}"; then
    echo "osa_alert_push: plaintext key refused in ${ENVF} (keys go in the encrypted secrets store: automate/osa_key_files_migrate.sh --dry-run)" >&2
    exit 1
fi
if [ -f "${ENVF}" ]; then
    source "${ENVF}"
fi
if [ "${OSA_ALERT_PUSH}" == "off" ]; then
    echo "osa_alert_push: off (OSA_ALERT_PUSH=off)" >&2
    exit 2
fi
if [ -z "${OSA_PUBLIC_REPO}" ]; then
    OSA_PUBLIC_REPO=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
fi
TEXT=$(tr -cd '\11\12\15\40-\176' | tr '\n\t' '  ' | tr -s ' ' | cut -c1-250)
if [ -z "${OSA_PUSHOVER_USER}" ] || [ -z "${OSA_PUSHOVER_TOKEN}" ]; then      # tests set both
    REAL=${HOME}/.drsecrets
    [ -f "${REAL}/locked" ] && { echo "osa_alert_push: the secrets database is locked" >&2; exit 1; }
    PRIV=${HOME}/.config/osa/alert_push_drsecrets
    (umask 077; mkdir -p "${PRIV}") || exit 1
    printf '%s\n' 'alerts OSA_PUSHOVER_USER 2 alerts/pushover' 'alerts OSA_PUSHOVER_TOKEN 3 alerts/pushover' \
        > "${PRIV}/drsecrets.map"
    printf '%s\n' "[ -f ${REAL}/drsecrets.conf ] && source ${REAL}/drsecrets.conf" \
        "DRSECRETS_DB=${REAL}/drtrade_secrets.ehd" > "${PRIV}/drsecrets.conf"
    DRSECRETS_DIR=${PRIV} source "${OSA_PUBLIC_REPO}/automate/drsecrets.sh" alerts 2> /dev/null
    if [ -z "${OSA_PUSHOVER_USER}" ] || [ -z "${OSA_PUSHOVER_TOKEN}" ]; then
        echo "osa_alert_push: no EPDB record alerts/pushover (push alerts not configured)" >&2
        exit 2
    fi
fi
export OSA_PUSHOVER_USER OSA_PUSHOVER_TOKEN
# the POST (curl; the token and user key go only in the request body, read from 0600 files in a private temp folder,
# never in argv, a URL or a log)
URL=${OSA_PUSHOVER_URL:-https://api.pushover.net/1/messages.json}
TMPD=$(umask 077; mktemp -d) || exit 1
trap 'rm -rf "${TMPD}"' EXIT
(umask 077; printf '%s' "${OSA_PUSHOVER_TOKEN}" > "${TMPD}/t"; printf '%s' "${OSA_PUSHOVER_USER}" > "${TMPD}/u"
 printf '%s' "${TEXT:-OSA alert}" > "${TMPD}/m")
unset OSA_PUSHOVER_TOKEN OSA_PUSHOVER_USER
CODE=$(curl -sS --max-time 30 -o "${TMPD}/r" -w '%{http_code}' -X POST \
       --data-urlencode "token@${TMPD}/t" --data-urlencode "user@${TMPD}/u" --data-urlencode "title=OSA" \
       --data-urlencode "message@${TMPD}/m" --data-urlencode "priority=${OSA_ALERT_PUSH_PRIORITY:-1}" "${URL}" 2> /dev/null)
[ -z "${CODE}" ] || [ "${CODE}" == "000" ] && CODE="error curl"
STATUS=$(grep -o '"status" *: *[0-9]*' "${TMPD}/r" 2> /dev/null | grep -o '[0-9]*$')
LOG=${OSA_PUSH_LOG:-${HOME}/.config/osa/push.log}
printf '%s http %s status %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "${CODE}" "${STATUS:--}" >> "${LOG}" 2> /dev/null
if [ "${CODE}" == "200" ] && [ "${STATUS}" == "1" ]; then
    exit 0
fi
echo "osa_alert_push: Pushover http ${CODE} status ${STATUS:--}" >&2
exit 1
