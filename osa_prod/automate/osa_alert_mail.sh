#!/bin/bash
#
# osa_alert_mail.sh - send one OSA alert email: the body from stdin, to OSA_ALERT_EMAIL.
#   echo body | osa_alert_mail.sh "subject"
#   echo text | osa_alert_mail.sh --sms         a short text to OSA_ALERT_SMS (a carrier email-to-text address):
#                                               plain ASCII, at most 140 characters, subject "OSA"
# Config: ~/.config/osa/alerts.env (OSA_ALERT_EMAIL=...), ~/.msmtprc account "osa" (smtp.gmail.com:587 TLS,
# passwordeval automate/osa_alert_pass.sh, the app password from the EPDB, never in a file).
# Exit codes: 0 sent, 1 not sent (reason on stderr), 2 alerts not configured (no OSA_ALERT_EMAIL or msmtp).

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

ENVF=${OSA_ALERT_ENV:-${HOME}/.config/osa/alerts.env}
if [ -f "${ENVF}" ]; then
    source "${ENVF}"
fi
if [ -z "${OSA_ALERT_EMAIL}" ] || ! command -v msmtp > /dev/null 2>&1; then
    echo "osa_alert_mail: not configured (OSA_ALERT_EMAIL / msmtp)" >&2
    exit 2
fi
TO=${OSA_ALERT_EMAIL}
if [ "$1" == "--sms" ]; then
    if [ -z "${OSA_ALERT_SMS}" ]; then
        echo "osa_alert_mail: no OSA_ALERT_SMS (text alerts off)" >&2
        exit 2
    fi
    TO=${OSA_ALERT_SMS}
    BODY=$(tr -cd '\11\12\15\40-\176' | tr '\n\t' '  ' | tr -s ' ' | cut -c1-140)
    {
        echo "To: ${TO}"
        echo "From: ${OSA_ALERT_EMAIL}"
        echo "Subject: OSA"
        echo "Date: $(date -R)"
        echo "Content-Type: text/plain; charset=US-ASCII"
        echo
        echo "${BODY}"
    } | timeout 60 msmtp -a osa "${TO}"
    RC=$?
    [ ${RC} -eq 0 ] || { echo "osa_alert_mail: msmtp exit ${RC} (text)" >&2; exit 1; }
    exit 0
fi
# one header line: a CR or LF in the subject would start a new header (Bcc: ...), so they become spaces and the other
# control characters go (security review S6)
SUBJECT=$(printf '%s' "$1" | tr '\r\n' '  ' | tr -d '\000-\010\013-\037\177')
[ -n "${SUBJECT//[[:space:]]/}" ] || SUBJECT="OSA alert"
{
    echo "To: ${TO}"
    echo "From: OSA $(hostname -s) <${OSA_ALERT_EMAIL}>"
    echo "Subject: ${SUBJECT}"
    echo "Date: $(date -R)"
    echo "Content-Type: text/plain; charset=UTF-8"
    echo
    cat
} | timeout 60 msmtp -a osa "${TO}"
RC=$?
if [ ${RC} -ne 0 ]; then
    echo "osa_alert_mail: msmtp exit ${RC}" >&2
    exit 1
fi
exit 0
