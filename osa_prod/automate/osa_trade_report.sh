#!/bin/bash
#
# osa_trade_report.sh - the SIP trader's trade and P/L report (cpp/bin/osa_trade_report): a short Pushover summary and
# a detailed email, paper and live labelled. Cron runs it every 5 minutes; the program decides whether a report is due:
#   trading days (US Eastern): hourly 04:00-08:00, every 15 minutes 08:30-10:30, hourly 11:00-16:00 (to 13:00 on an
#   early close); after the close, overnight, weekends and holidays only when the ledgers have a new fill.
#
#   osa_trade_report.sh --send            the cron line: send when due (state $OSAvar/osa_trade_report/state.json)
#   osa_trade_report.sh [--now T]         a dry run: print the decision, the push line and the email (nothing sent)
#   osa_trade_report.sh --why [--now T]   the decision only
#   osa_trade_report.sh --force [--send]  the report now, whatever the schedule
# --now YYYY-MM-DDTHH:MM (US Eastern) or a Unix time. Senders: automate/osa_alert_mail.sh and osa_alert_push.sh
# (OSA_ALERT_MAIL_CMD / OSA_ALERT_PUSH_CMD name others; tests point them at stubs). OSA_TRADE_REPORT=off in
# ~/.config/osa/alerts.env stops the sends (the dry run still prints). One run at a time (flock).
# Exit: 0 sent or nothing due, 1 not sent, 2 no sender configured, 3 another run is active, 64 bad options.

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
unset OSA_CORE OSA_CORE_MAIN_DATA
mkdir -p ${OSAlogs} ${OSAvar}/osa_trade_report || exit 1
ENVF=${OSA_ALERT_ENV:-${HOME}/.config/osa/alerts.env}
[ -f "${ENVF}" ] && source "${ENVF}"
for a in "$@"; do
    if [ "${a}" == "--send" ] && [ "${OSA_TRADE_REPORT:-on}" == "off" ]; then
        echo "$(date '+%F %T') osa_trade_report: off (OSA_TRADE_REPORT=off)"
        exit 0
    fi
done
exec 9>> ${OSAvar}/osa_trade_report/run.lock
flock -n 9 || { echo "osa_trade_report: another run is active"; exit 3; }
LOG=${OSAlogs}/osa_trade_report.log
OUT=$(${OSA_REPO}/cpp/bin/osa_trade_report "$@" 2>&1)
RC=$?
printf '%s\n' "${OUT}"
# the send log: one line per run that sent (or failed), not the dry runs
if [[ " $* " == *" --send "* ]] && printf '%s\n' "${OUT}" | grep -q '^sent:\|could not'; then
    printf '%s rc %s %s\n' "$(date '+%F %T')" "${RC}" "$(printf '%s\n' "${OUT}" | grep '^sent:' | head -1)" >> "${LOG}"
fi
exit ${RC}
