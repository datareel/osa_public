#!/bin/bash
#
# osa_objrepl.sh - the OSA production databases on DataReel 7.5 gxObjRepl (cpp/osa_oodb; plan claude_code_docs
# OSA_DB_PORT_VECTORS_OBJREPL_PLAN_20261119.md). Every step is a DRY RUN unless --run is given.
#
#   osa_objrepl.sh send  [--run]       the day databases' send (learning, forecast: one object a day; cron */5)
#   osa_objrepl.sh fill NAME FROM [TO] [--run]   the first fill of a root: news and realtime by a request the running
#                                      writer serves (db/objrepl/spool/NAME/fill.request, one day a pass; fill.done), the
#                                      others directly (news_learn --repl-fill, patterns --repl-fill; learning and
#                                      forecast need none: send sends every changed day)
#   osa_objrepl.sh hub primary|copy [--run]   THE replication (11/19): one gxObjRepl node per host, one stream on 2073
#   osa_objrepl.sh apply NAME [--run]  the standby: a database's apply from its IN spool
#   osa_objrepl.sh check-remote [DAY] [--run]   the same against the backup standby's copies (sha256 of one dump each side)
#   osa_objrepl.sh watch               the primary's replication alerts (hub down / restarted / check, check-remote
#                                      stale, a gap on the standby; cron */5). send and check-remote --run alert on their own failures too.
#                                      OSA_OBJREPL_ALERTS=off: no alerts (automate/osa_alert.sh)
#
# Only the folders in $OSA_DATA/flags/replicate are replicated; dev (osa_public) never is. A database spools only
# once this host's hub is set up (db/objrepl/hub/objrepl.conf names the standby, "copy HOST:2073"). Port 2073 is the
# only replication port; only gxObjRepl objects go over it; each node builds its own indexes.
#
# NOTICE: Rules based automation from public market data. It is not financial advice.

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

if [ -z "${TZ}" ]; then export TZ="America/New_York"; fi
if [ -z "${OSA_REPO}" ]; then export OSA_REPO=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd); fi
source ${OSA_REPO}/bash/env/set_vars.sh > /dev/null 2>&1
export OSA_DATA=${OSA_DATA:-${OSAdata:-${HOME}/osa_data}}
VAR=${OSAvar:-${OSA_DATA}/var}
BIN=${OSA_REPO}/cpp/bin
CERTS=${OSA_REPO}/cpp/3plibs/datareel/utils/objrepl/objrepl_certs.sh
LOGS=${OSA_DATA}/logs

DBS="news learning forecast patterns realtime news_learn"
listed()   { grep -v '^[[:space:]]*#' "${OSA_DATA}/flags/replicate" 2>/dev/null | awk '{print $1}' | grep -qx "db/$1"; }

CMD=$1; shift
RUN=0; ARGS=()
for a in "$@"; do if [ "$a" = "--run" ]; then RUN=1; else ARGS+=("$a"); fi; done
say() { echo "$(date '+%F %T') osa_objrepl: $*"; }
ALERT=${OSA_OBJREPL_ALERT_CMD:-${OSA_REPO}/automate/osa_alert.sh}   # 11/23 alerts (send, check-remote, watch)
[ "${OSA_OBJREPL_ALERTS}" == "off" ] && ALERT=true
alert_clear() { [ -f "${OSA_ALERT_STATE:-${VAR}/osa_alerts}/$1.state" ] && ${ALERT} clear "$1" "$2" > /dev/null 2>&1; return 0; }
do_or_say() { if [ ${RUN} -eq 1 ]; then "$@"; else echo "DRY RUN: $*"; fi; }


case "${CMD}" in
send)
    bad=()
    for n in learning forecast; do listed $n || continue
        case $n in
            learning) do_or_say nice -n 10 ${BIN}/osa_learn_db --repl-send --data "${OSA_DATA}" ;;
            forecast) do_or_say nice -n 10 ${BIN}/osa_forecast_db --repl-send --data "${OSA_DATA}" --var "${VAR}" ;;
        esac
        rc=$?; [ ${rc} -ne 0 ] && { bad+=("$n (exit ${rc})"); say "ERROR - $n send exit ${rc}"; }
    done
    # 11/23 alerts: a failing send (cron */5) alerts once, again after 2 h while it fails, and "recovered" once after
    if [ ${RUN} -eq 1 ]; then
        if [ ${#bad[@]} -gt 0 ]; then
            { echo "osa_objrepl.sh send failed for: ${bad[*]}. The day databases are not reaching the replication spool."
              echo; echo "Log: ${LOGS}/osa_objrepl_send.log (last lines):"; tail -n 20 ${LOGS}/osa_objrepl_send.log 2> /dev/null; } \
                | ${ALERT} open objrepl_send "replication send FAILED" --quiet 120 --sig "${bad[*]}" > /dev/null 2>&1
            exit 1
        fi
        alert_clear objrepl_send "the replication send works again"
    fi
    ;;
fill)
    n=${ARGS[0]}; FROM=${ARGS[1]}; TO=${ARGS[2]:-${ARGS[1]}}
    case " ${DBS} " in *" $n "*) ;; *) n="";; esac
    [ -n "$n" ] && [ -n "${FROM}" ] || { echo "osa_objrepl.sh fill NAME FROM [TO] [--run]"; exit 64; }
    R=${OSA_DATA}/db/objrepl/spool/$n      # the database's OUT spool: its running writer serves fill.request
    case $n in
        news|realtime)
            days=(); d=${FROM}; while [[ ! "$d" > "${TO}" ]]; do days+=("$d"); d=$(date -d "$d +1 day" +%F); done
            if [ ${RUN} -eq 1 ]; then printf '%s\n' "${days[@]}" >> ${R}/fill.request; say "$n: ${#days[@]} day(s) asked of the writer (${R}/fill.request)"
            else echo "DRY RUN: ${#days[@]} day(s) ${FROM}..${TO} into ${R}/fill.request"; fi ;;
        news_learn) do_or_say nice -n 10 ${BIN}/osa_news_learn_db --repl-fill ${FROM} ${TO} --data "${OSA_DATA}" ;;
        patterns)   do_or_say nice -n 10 ${BIN}/osa_pattern_ingest --repl-fill --patterns ${OSA_DATA}/patterns --var "${VAR}" ;;
        learning|forecast) say "$n: nothing to fill (send sends every changed day)" ;;
    esac
    ;;
hub)
    # 11/19/2026 (the owner: DataReel 7.4's own replication, every database in ONE stream on 2073): the host's one node.
    #   hub primary [--run]   this host's primary node db/objrepl/hub (objrepl.conf: copy STANDBY:2073 + certificates)
    #   hub copy [--run]      the standby's node $HUBDIR/root (its objrepl.conf: listen 0.0.0.0:2073), IN spools $HUBDIR/in
    # HUBDIR = $OSA_OBJREPL_HUB (default ~/osa_objrepl_hub)
    HUBDIR=${OSA_OBJREPL_HUB:-${HOME}/osa_objrepl_hub}
    case "${ARGS[0]}" in
        primary) c=(${BIN}/osa_repl_hub primary --data ${OSA_DATA})
                 # 12/04: no node indexes on the primary either (the .vix graphs sat in the hub's heap: 12 GB in 13 h)
                 [ "${OSA_REPL_HUB_NO_INDEX:-1}" = "1" ] && c+=(--no-index) ;;
        copy)    c=(${BIN}/osa_repl_hub copy --root ${HUBDIR}/root --conf ${HUBDIR}/copy.conf --spool-in ${HUBDIR}/in)
                 [ "${OSA_REPL_HUB_NO_INDEX:-1}" = "1" ] && c+=(--no-index) ;;   # 11/19: the backup disk is slow; see osa_repl_hub.cpp
        *) echo "osa_objrepl.sh hub primary|copy [--run]"; exit 64 ;;
    esac
    if [ ${RUN} -eq 1 ]; then exec nice -n 10 "${c[@]}"; else echo "DRY RUN: ${c[*]}"; fi
    ;;
apply)
    # the standby: one database's apply from its IN spool into $HUBDIR/NAME (cron ensure, under flock)
    HUBDIR=${OSA_OBJREPL_HUB:-${HOME}/osa_objrepl_hub}
    n=${ARGS[0]}; IN=${HUBDIR}/in/$n; S=${HUBDIR}/$n
    case $n in
        news)       c=(${BIN}/osa_news_db --repl-apply-spool $IN --into $S) ;;
        news_learn) c=(${BIN}/osa_news_learn_db --repl-apply-spool $IN --into $S) ;;
        realtime)   c=(${BIN}/osa_ingest --repl-apply-spool $IN --into $S)
                    # OSA_APPLY_FAST=1 (a first load on a slow disk): no journal, no fdatasync per commit. A crash then
                    # leaves a day to make again (copy hub export.request realtime); the primary is never touched
                    [ "${OSA_APPLY_FAST:-0}" = "1" ] && c+=(--no-journal --no-sync) ;;
        patterns)   c=(${BIN}/osa_pattern_ingest --repl-apply-spool $IN --into $S) ;;
        learning)   c=(${BIN}/osa_learn_db --repl-apply-spool $IN --into $S) ;;
        forecast)   c=(${BIN}/osa_forecast_db --repl-apply-spool $IN --into $S) ;;
        *) echo "osa_objrepl.sh apply NAME [--run]"; exit 64 ;;
    esac
    if [ ${RUN} -eq 1 ]; then mkdir -p $S; exec nice -n 10 "${c[@]}"; else echo "DRY RUN: ${c[*]}"; fi
    ;;
check-remote)
    # 11/19/2026: the copies are on the backup standby: each database's day here against the same read on backup
    # (sha256 of the same deterministic dump on both nodes), nightly; logs/osa_objrepl_check_remote_DAY.json
    DAY=${ARGS[0]:-$(date -d yesterday +%F)}
    HOST=${OSA_OBJREPL_STANDBY_HOST:-backup}
    RB='~/git/osa_prod/cpp/bin'; RS='~/osa_objrepl_hub'      # the standby's applied stores (osa_objrepl.sh apply)
    OUT=${LOGS}/osa_objrepl_check_remote_${DAY}.json
    rc=0; rows=()
    for n in ${DBS}; do listed $n || continue
        case $n in
            news)       l=(${BIN}/osa_news_db --dump ${DAY}); r="${RB}/osa_news_db --dump ${DAY} --out ${RS}/news" ;;
            news_learn) l=(${BIN}/osa_news_learn_db --dump ${DAY}); r="${RB}/osa_news_learn_db --dump ${DAY} --out ${RS}/news_learn" ;;
            realtime)   l=(${BIN}/osa_ingest --dump ${DAY}); r="${RB}/osa_ingest --dump ${DAY} --var ${RS}/views/realtime --data ~/osa_data" ;;
            patterns)   l=(${BIN}/osa_pattern_ingest --query --from ${DAY} --to ${DAY} --var "${VAR}"); r="${RB}/osa_pattern_ingest --query --from ${DAY} --to ${DAY} --var ${RS}/views/patterns" ;;
            learning)   l=(${BIN}/osa_learn_db --dump ${DAY} --data "${OSA_DATA}"); r="${RB}/osa_learn_db --dump ${DAY} --out ${RS}/learning" ;;
            forecast)   l=(${BIN}/osa_forecast_db --show ${DAY} --data "${OSA_DATA}" --var "${VAR}"); r="${RB}/osa_forecast_db --show ${DAY} --var ${RS}/views/forecast" ;;
        esac
        if [ ${RUN} -eq 0 ]; then echo "DRY RUN: ${l[*]} | sha256sum  vs  ssh ${HOST} '${r} | sha256sum'"; continue; fi
        for try in 1 2 3 4 5; do
            a=$(nice -n 10 "${l[@]}" 2>/dev/null | sha256sum | cut -c1-16)
            b=$(ssh -o BatchMode=yes ${HOST} "${r} 2>/dev/null | sha256sum" | cut -c1-16)
            [ "$a" = "$b" ] && break
            [ $try -lt 5 ] && sleep 30
        done
        eq=false; [ "$a" = "$b" ] && eq=true || rc=1
        echo "$n ${DAY}: primary ${a} standby ${b} equal ${eq}"
        rows+=("{\"db\":\"$n\",\"primary\":\"$a\",\"standby\":\"$b\",\"equal\":$eq}")
    done
    if [ ${RUN} -eq 1 ]; then (IFS=,; echo "{\"day\":\"${DAY}\",\"rc\":${rc},\"databases\":[${rows[*]}]}") > "${OUT}"; say "wrote ${OUT} (rc ${rc})"; fi
    # 11/23 alerts: the nightly standby comparison found a difference (or could not read the standby)
    if [ ${RUN} -eq 1 ] && [ ${rc} -ne 0 ]; then
        diff=$(printf '%s\n' "${rows[@]}" | grep '"equal":false' | sed 's/.*"db":"\([^"]*\)".*/\1/' | tr '\n' ' ')
        { echo "check-remote ${DAY}: the backup standby's copy differs (or was unreadable) for: ${diff:-?}"
          echo; cat "${OUT}" 2> /dev/null; } \
            | ${ALERT} open objrepl_check_remote "replication check-remote ${DAY}: standby DIFFERS" --quiet 600 --sig "${DAY} ${diff}" > /dev/null 2>&1
    elif [ ${RUN} -eq 1 ]; then
        alert_clear objrepl_check_remote "check-remote ${DAY}: the standby is equal again"
    fi
    exit ${rc}
    ;;
watch)
    # 11/23 alerts (cron */5 under flock; the primary only): the hub is the one stream to the standby, so
    #   - hub.lock free on two checks in a row (cron's flock line restarts it within a minute; still free = it will not
    #     stay up): open alert "hub DOWN", recovered once it holds the lock again
    #   - the hub process changed since the last check (it exited and cron started it again): one event per 30 min
    #   - objrepl check of the hub node not OK (WARN or FAIL): open alert, again when the message changes
    #   - the newest check-remote result older than 30 h (the 06:15 comparison stopped running): open alert
    #   - 11/24/2026: a gap file on the standby not empty (ssh ${OSA_OBJREPL_STANDBY_HOST:-backup}, read only): open
    #     alert, again when the gaps change, recovered once they clear (OSA_OBJREPL_SSH: the ssh command, tests)
    # State $OSAvar/osa_alerts/objrepl_watch.*; the alerts themselves: automate/osa_alert.sh.
    HUBDIR=${OSA_OBJREPL_HUB:-${HOME}/osa_objrepl_hub}
    HUB=${OSA_DATA}/db/objrepl/hub
    W=${OSA_ALERT_STATE:-${VAR}/osa_alerts}; mkdir -p ${W}
    [ -f ${HUB}/objrepl.conf ] || { say "no hub node here (${HUB}/objrepl.conf): nothing to watch"; exit 0; }
    if flock -n "${HUBDIR}/hub.lock" true 2> /dev/null; then
        n=$(( $(cat ${W}/objrepl_watch.free 2> /dev/null || echo 0) + 1 )); echo $n > ${W}/objrepl_watch.free
        say "hub.lock free (${n} check(s) in a row)"
        if [ $n -ge 2 ]; then
            { echo "osa_repl_hub primary is not running: ${HUBDIR}/hub.lock was free on ${n} checks in a row (5 min apart). Nothing reaches the backup standby."
              echo; echo "Hub log ${LOGS}/osa_objrepl_hub.log (last lines):"; tail -n 20 ${LOGS}/osa_objrepl_hub.log 2> /dev/null; } \
                | ${ALERT} open objrepl_hub "replication hub DOWN" --quiet 60 > /dev/null 2>&1
        fi
        exit 1
    fi
    rm -f ${W}/objrepl_watch.free
    alert_clear objrepl_hub "osa_repl_hub primary holds hub.lock again"
    pid=$(pgrep -o -f "osa_repl_hub primary" 2> /dev/null)
    last=$(cat ${W}/objrepl_watch.pid 2> /dev/null)
    [ -n "${pid}" ] && echo "${pid}" > ${W}/objrepl_watch.pid
    if [ -n "${pid}" ] && [ -n "${last}" ] && [ "${pid}" != "${last}" ]; then
        { echo "osa_repl_hub primary restarted: pid ${last} is gone, cron started pid ${pid}."
          echo; echo "Hub log (last lines):"; tail -n 20 ${LOGS}/osa_objrepl_hub.log 2> /dev/null; } \
            | ${ALERT} event objrepl_hub_restart "replication hub restarted" > /dev/null 2>&1
    fi
    out=$(timeout 60 ${BIN}/objrepl check ${HUB} 2>&1); crc=$?
    first=$(printf '%s\n' "${out}" | head -n 1 | cut -c1-160)
    if [ ${crc} -eq 0 ] && [ "${first:0:2}" == "OK" ]; then
        alert_clear objrepl_hub_check "objrepl check of the hub node: ${first}"
    else
        { echo "objrepl check ${HUB} (exit ${crc}): ${first}"; echo; printf '%s\n' "${out}" | head -n 30; } \
            | ${ALERT} open objrepl_hub_check "replication hub check: ${first:0:60}" --quiet 180 --sig "${first}" > /dev/null 2>&1
    fi
    newest=$(ls -1t ${LOGS}/osa_objrepl_check_remote_*.json 2> /dev/null | head -n 1)
    age=999999; [ -n "${newest}" ] && age=$(( $(date +%s) - $(stat -c %Y "${newest}") ))
    if [ ${age} -gt $(( ${OSA_REPL_CHECK_REMOTE_MAX_H:-30} * 3600 )) ]; then
        echo "The newest check-remote result is $(( age / 3600 )) h old (${newest:-none}): the nightly 06:15 standby comparison is not running (log ${LOGS}/osa_objrepl_check_remote_cron.log)." \
            | ${ALERT} open objrepl_check_remote_stale "replication check-remote not running" --quiet 720 > /dev/null 2>&1
    else
        alert_clear objrepl_check_remote_stale "check-remote results are current again"
    fi
    # 11/24/2026: the standby's gap files (an apply that waits past a gap: records the primary committed and never sent,
    # 11/02 and 11/23 15:41): read over the same read-only ssh as check-remote; an alert while any is not empty,
    # recovered once they are empty again. An unreachable standby changes nothing here (check-remote alerts on it).
    SHOST=${OSA_OBJREPL_STANDBY_HOST:-backup}
    gaps=$(timeout 60 ${OSA_OBJREPL_SSH:-ssh} -o BatchMode=yes -o ConnectTimeout=15 ${SHOST} \
        'grep -H . ~/osa_objrepl_hub/*/.repl_spool/gaps 2> /dev/null; true' 2> /dev/null); grc=$?
    if [ ${grc} -ne 0 ]; then
        gapsay="standby ${SHOST} not reached (exit ${grc}): gap files not read"
    elif [ -n "${gaps}" ]; then
        ng=$(printf '%s\n' "${gaps}" | grep -c .)
        { echo "The backup standby (${SHOST}) waits past a gap in ${ng} day(s): records the primary committed were never sent, so the standby's apply holds every later record of those days."
          echo "Each line: gap file: day have_seq next_pending pending_count."; echo
          printf '%s\n' "${gaps}" | head -n 20; echo
          echo "Repair: osa_objrepl.sh fill NAME DAY --run (the day sent whole again; the writer's start also sends what it committed and never sent)."; } \
            | ${ALERT} open objrepl_standby_gap "replication standby GAP (${ng} day(s))" --quiet 60 --sig "${gaps}" > /dev/null 2>&1
        gapsay="standby gaps: ${ng} day(s)"
    else
        alert_clear objrepl_standby_gap "the standby's gap files are empty again"
        gapsay="no standby gap"
    fi
    say "watch: hub pid ${pid:-?}, check ${first:-?}, newest check-remote $(( age / 3600 )) h old, ${gapsay}"
    ;;
*)
    sed -n '3,/^# NOTICE/p' "$0"; exit 64 ;;
esac
