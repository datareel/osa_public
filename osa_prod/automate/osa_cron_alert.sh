#!/bin/bash
#
# osa_cron_alert.sh - alerts for the OSA cron jobs that had none (11/23 alert gaps): put at the END of a crontab line,
# after the job and its log redirect, it sees the job's exit code.
#   ... osa_xyz.sh &> LOG; /path/osa_cron_alert.sh NAME $? LOG
#       exit 0 (or an --ok code): clears NAME (one "recovered" email + push when it was failing)
#       anything else: an alert (osa_alert.sh open cron_NAME) with the log's last 25 lines in the email; again after
#       --quiet MIN (default 360) while it keeps failing
#   osa_cron_alert.sh --propose [CRONTAB]
#       print the crontab (default: crontab -l) with this call appended to every job line that has no alert of its
#       own, the replication watch line (osa_objrepl.sh watch, */5) when there is none, and a summary on stderr. It
#       changes nothing: review it, then install it with crontab FILE.
# NAME is [A-Za-z0-9_.-] (--propose takes it from the log file's name). Mute one job: touch
# $OSAvar/osa_alerts/cron_NAME.mute. OSA_CRON_ALERTS=off: none. Exit codes: always the job's own code (the cron
# line's status stays the job's), 64 bad options.

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

if [ -z "${OSA_REPO}" ]; then
    export OSA_REPO=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
fi
SELF=${OSA_REPO}/automate/osa_cron_alert.sh

if [ "$1" == "--propose" ]; then
    SRC=${2:-}
    if [ -n "${SRC}" ]; then IN=$(cat "${SRC}") || exit 64; else IN=$(crontab -l) || exit 64; fi
    # lines that alert on their own (or whose exit code is not a failure): never wrapped
    SKIP='osa_cron_alert\.sh|[ /]osa_[a-z_]*manager\.sh .*ensure|osa_core_engine\.sh .*ensure|osa_objrepl\.sh (hub|send|check-remote|watch)|osa_premarket_ready_cron\.sh|osa_news_db_alert|osa_sip_process_check\.sh|osa_scheduled_steps\.sh run|osa_list_alarm\.sh|trader_port_push\.sh|^#RETIRED'
    printf '%s\n' "${IN}" | SKIP="${SKIP}" awk -v self="${SELF}" 'BEGIN { skip = ENVIRON["SKIP"] }
        function out(s) { print s }
        /^[[:space:]]*#/ || /^[[:space:]]*$/ || /^[A-Za-z_][A-Za-z0-9_]*=/ { out($0); next }
        /osa_objrepl\.sh watch/ { watch = 1 }
        /osa_objrepl\.sh send/ && !/^[[:space:]]*#/ { sendline = $0 }
        $0 ~ skip { out($0); kept++; next }
        $0 !~ /osa_prod/ { out($0); other++; next }
        {
            # the log: the last redirect target (&> FILE, &>> FILE, > FILE 2>&1, >> FILE 2>&1)
            line = $0; lf = ""
            n = split(line, w, /[ \t]+/)
            for (i = 1; i < n; i++) if (w[i] == "&>" || w[i] == "&>>" || w[i] == ">" || w[i] == ">>") lf = w[i + 1]
            if (lf == "" || lf == "/dev/null") { out($0); nolog++; print "no log, not wrapped: " substr($0, 1, 120) > "/dev/stderr"; next }
            name = lf; sub(/.*\//, "", name); sub(/\.log$/, "", name); sub(/_cron$/, "", name)
            gsub(/\$\(date[^)]*\)/, "HH", name); gsub(/[^A-Za-z0-9_.-]/, "_", name)
            out($0 "; " self " " name " $? " lf)
            wrapped++
            print "wrapped " name > "/dev/stderr"
        }
        END {
            if (!watch && sendline != "") {   # the replication watch (osa_objrepl.sh watch): a new line after send
                repo = self; sub(/\/automate\/osa_cron_alert\.sh$/, "", repo)
                lg = sendline; sub(/.*>> */, "", lg); sub(/osa_objrepl_send\.log.*/, "", lg)
                print "# replication alerts (11/23): hub down / restarted / not OK, check-remote stale (osa_objrepl.sh watch)"
                lk = sendline; sub(/.*flock -n */, "", lk); sub(/send\.lock.*/, "watch.lock", lk)
                print "3-58/5 * * * * flock -n " lk " " repo "/automate/osa_objrepl.sh watch >> " lg "osa_objrepl_watch.log 2>&1"
                print "added the osa_objrepl.sh watch line" > "/dev/stderr"
            }
            printf "%d wrapped, %d with their own alerts, %d without a log, %d not osa_prod\n", wrapped, kept, nolog, other > "/dev/stderr" }'
    exit 0
fi

NAME=$1; RC=$2; LOGF=$3; shift 3 2> /dev/null
[[ "${NAME}" =~ ^[A-Za-z0-9_.-]+$ ]] && [[ "${RC}" =~ ^[0-9]+$ ]] || { sed -n '2,/^# line/s/^# \{0,1\}//p' "$0" >&2; exit 64; }
OK=0; QUIET=360
while [ $# -gt 0 ]; do
    case "$1" in
        --ok) OK=$2; shift 2 ;;
        --quiet) QUIET=$2; shift 2 ;;
        *) shift ;;
    esac
done
[ "${OSA_CRON_ALERTS}" == "off" ] && exit ${RC}
ALERT=${OSA_CRON_ALERT_CMD:-${OSA_REPO}/automate/osa_alert.sh}
if [ -z "${OSAvar}" ] && [ -f ${OSA_REPO}/bash/env/set_vars.sh ]; then
    source ${OSA_REPO}/bash/env/set_vars.sh > /dev/null 2>&1
fi
AST=${OSA_ALERT_STATE:-${OSAvar:-${HOME}/osa_data/var}/osa_alerts}
if [[ ",${OK}," == *",${RC},"* ]]; then
    [ -f "${AST}/cron_${NAME}.state" ] && ${ALERT} clear "cron_${NAME}" "the cron job ${NAME} exits ${RC} again" > /dev/null 2>&1
    exit ${RC}
fi
{ echo "The cron job ${NAME} exited ${RC}$([ ${RC} -eq 124 ] && echo ' (timeout)')."
  echo; echo "Log ${LOGF:-?} (last lines):"; [ -n "${LOGF}" ] && tail -n 25 "${LOGF}" 2> /dev/null; } \
    | ${ALERT} open "cron_${NAME}" "cron job ${NAME} FAILED (exit ${RC})" --quiet "${QUIET}" --sig "${RC}" > /dev/null 2>&1
exit ${RC}
