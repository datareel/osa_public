#!/bin/bash
#
# OSA core engine: the resident processes that keep every SIP core scored in C++ from the DataReel bar store,
# and the per-core hot update. See docs/automation/osa_core_engine.md.
#
#   feed     C++     cpp/bin/osa_market_feed  bars + inputs of the SIP symbols -> $OSA_DATA/market/{feed,inputs}
#                                             (osa_prod: the C++ port of osa_public's osa_sip.market_feed)
#   market   C++     cpp/bin/osa_market       the one writer of the bar store ($OSAvar/osa_market, DataReel 7)
#   <core>   C++     osa_core_eval --core X   one resident evaluator per core -> $OSAvar/osa_core_engine/<core>/
#
# USAGE
#   osa_core_engine.sh start [all|feed|market|CORE ...]     (all: feed, market and every core in cores.txt)
#   osa_core_engine.sh stop [all|feed|market|CORE ...]      SIGTERM (an evaluator stops in < 1 s), SIGKILL after 10 s
#   osa_core_engine.sh restart [...]
#   osa_core_engine.sh status [--json]
#   osa_core_engine.sh ensure                               cron: start what should run, restart a hung evaluator
#   osa_core_engine.sh reload CORE                          re-read its params now (SIGHUP; it also watches the file)
#   osa_core_engine.sh params CORE [--show | --check FILE | --set FILE]
#                                                           --set: checked, then put in place; the running evaluator
#                                                           uses it on its next pass - nothing restarts
#   osa_core_engine.sh swap CORE BINARY [--force]           hot update of ONE core's evaluator: the candidate runs a
#                                                           pass beside the running one; same rows (or --force) ->
#                                                           it replaces only that core's process; others untouched
#   osa_core_engine.sh rollback CORE                        back to that core's previous binary
#   osa_core_engine.sh on | off                             off: ensure starts nothing (stop still works)
#   osa_core_engine.sh on CORE | off CORE                   one core's evaluator only (<core>/eval.off): ensure leaves
#                                                           it alone (osa_update.sh core-update pauses its core so)
#   osa_core_engine.sh cores                                the engine's cores (cores.txt, default main)
#   osa_core_engine.sh bridge [off|shadow|use]              what the SIP runs do with the engine's rows (the next run
#                                                           reads it; OSA_SIP_ENGINE in a run's environment wins)
#
# Files: $OSAvar/osa_core_engine/cores.txt (one core per line, default "main"), engine.off, run/<name>.pid,
#        <core>/{params.json,rows.jsonl,status.json,heartbeat,eval.off,bin/osa_core_eval[.prev]}; logs $OSAlogs/osa_core_engine_<name>.log
#
# Stopping: every process here is a resident daemon that is SAFE TO ABORT (osa_update.sh stop stops it with
# 'stop', start / the cron ensure line starts it again): SIGTERM ends an evaluator between tickers (rows.jsonl is
# only ever replaced whole), the market writer finishes the batch it is in and closes the store (each batch is one
# journal transaction: all in or all out, even on SIGKILL) and the feeder's files are rebuilt from the provider.
#
# Cron (commented in the install notes until the shadow week is done):
#   * * * * *  ${DRTRADE_GATE:-~/git/osa_prod/automate/drtrade_node_gate.sh} osa_core_engine.sh || exit 0; OSA_REPO=~/git/osa_prod ~/git/osa_prod/automate/osa_core_engine.sh ensure
# osa_prod runs the production core's binaries from its cpp/bin; the swap check (cpp/bin/osa_core_rows_compare) and the
# status summary (jq) need no Python.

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

ENGINE=${OSAvar}/osa_core_engine
RUN=${ENGINE}/run
BIN=${OSA_REPO}/cpp/bin
HANG_SEC=${OSA_ENGINE_HANG_SEC:-180}
mkdir -p ${RUN} ${OSAlogs}

alive() { kill -0 "$1" 2> /dev/null && ! grep -q '^State:.*Z' /proc/$1/status 2> /dev/null; }   # a zombie is gone

log() { echo "$(date '+%Y-%m-%d %H:%M:%S') $*"; }

cores() {
    if [ -f ${ENGINE}/cores.txt ]; then
        grep -v '^\s*#' ${ENGINE}/cores.txt | awk 'NF {print $1}'
    else
        echo main
    fi
}

valid_core() { [[ "$1" =~ ^[A-Za-z0-9_-]+$ ]] && [ "$1" != "feed" ] && [ "$1" != "market" ]; }

pid_of() {   # the pid of a running process of this name, else nothing
    local f=${RUN}/$1.pid pid
    [ -f "$f" ] || return 1
    pid=$(cat "$f" 2> /dev/null)
    [ -n "$pid" ] && alive "$pid" || return 1
    grep -qa -e "osa_market" -e "osa_core_eval" -e "market_feed" /proc/${pid}/cmdline 2> /dev/null || return 1
    echo "$pid"
}

core_binary() {   # the core's own binary (after a swap) else the shared one
    if [ -x ${ENGINE}/$1/bin/osa_core_eval ]; then echo ${ENGINE}/$1/bin/osa_core_eval; else echo ${BIN}/osa_core_eval; fi
}

start_one() {
    local name=$1 pid
    if pid=$(pid_of ${name}); then log "${name}: running (pid ${pid})"; return 0; fi
    local logf=${OSAlogs}/osa_core_engine_${name}.log
    case ${name} in
        feed)
            [ -x ${BIN}/osa_market_feed ] || { log "ERROR - ${BIN}/osa_market_feed not built (cmake --build cpp/build --target osa_market_feed)"; return 1; }
            source ${OSA_REPO}/automate/osa_market_keys.sh          # the Alpaca market data key (environment only)
            setsid nohup ${BIN}/osa_market_feed >> ${logf} 2>&1 < /dev/null &
            ;;
        market)
            [ -x ${BIN}/osa_market ] || { log "ERROR - ${BIN}/osa_market not built (cmake --build cpp/build --target osa_market)"; return 1; }
            setsid nohup ${BIN}/osa_market --follow >> ${logf} 2>&1 < /dev/null &
            ;;
        *)
            valid_core ${name} || { log "ERROR - bad core name ${name}"; return 1; }
            local b=$(core_binary ${name})
            [ -x ${b} ] || { log "ERROR - ${b} not built (cmake --build cpp/build --target osa_core_eval)"; return 1; }
            setsid nohup ${b} --core ${name} --follow >> ${logf} 2>&1 < /dev/null &
            ;;
    esac
    local new=$!
    echo ${new} > ${RUN}/${name}.pid
    sleep 0.3
    if alive ${new}; then log "${name}: started (pid ${new})"; else log "ERROR - ${name} exited at start, see ${logf}"; return 1; fi
}

stop_one() {
    local name=$1 pid i
    pid=$(pid_of ${name}) || { log "${name}: not running"; rm -f ${RUN}/${name}.pid; return 0; }
    kill -TERM ${pid} 2> /dev/null
    for i in $(seq 1 100); do
        alive ${pid} || { log "${name}: stopped (pid ${pid}, $((i / 10)).$((i % 10)) s)"; rm -f ${RUN}/${name}.pid; return 0; }
        sleep 0.1
    done
    kill -KILL ${pid} 2> /dev/null
    log "${name}: killed after 10 s (pid ${pid})"
    rm -f ${RUN}/${name}.pid
}

names() {   # the arguments, or all
    if [ $# -eq 0 ] || [ "$1" == "all" ]; then echo feed market $(cores); else echo "$@"; fi
}

heartbeat_age() {   # seconds since the evaluator's last beat (999999 when none)
    local hb=${ENGINE}/$1/heartbeat
    [ -f ${hb} ] || { echo 999999; return; }
    echo $(( $(date +%s) - $(awk '{print $1}' ${hb}) ))
}

status() {
    local json=$1 name pid age
    [ -n "${json}" ] && echo "{"
    local first=1
    for name in feed market $(cores); do
        pid=$(pid_of ${name}) || pid=""
        if [ -n "${json}" ]; then
            [ ${first} -eq 1 ] || echo ","
            first=0
            if [ "${name}" == "feed" ] || [ "${name}" == "market" ]; then
                printf '  "%s": {"pid": %s}' ${name} ${pid:-null}
            else
                printf '  "%s": {"pid": %s, "heartbeat_age": %s, "status": %s}' ${name} ${pid:-null} $(heartbeat_age ${name}) \
                    "$(cat ${ENGINE}/${name}/status.json 2> /dev/null | tr -d '\n' || echo null)"
            fi
        else
            if [ "${name}" == "feed" ] || [ "${name}" == "market" ]; then
                echo "${name}: $([ -n "${pid}" ] && echo "running pid ${pid}" || echo "not running")"
            else
                echo "${name}: $([ -n "${pid}" ] && echo "running pid ${pid}" || echo "not running"), heartbeat $(heartbeat_age ${name}) s ago, binary $(core_binary ${name})$([ -f ${ENGINE}/${name}/eval.off ] && echo ", OFF (eval.off: ensure leaves it alone)")"
                [ -f ${ENGINE}/${name}/status.json ] && jq -r '"   last pass \(.finished // "-"): \(.rows // 0) rows, \(.failed // 0) failed, \(.no_bars // 0) without bars, \((.pass_ms // 0) | round) ms (\(.reason // "")); params v\(.params_version)" + (if ((.params_error // "") | tostring) != "" then "; PARAMS REFUSED: \(.params_error)" else "" end) + (if ((.params_unknown_keys // []) | length) > 0 then "; unknown keys \(.params_unknown_keys)" else "" end)' ${ENGINE}/${name}/status.json 2> /dev/null
            fi
        fi
    done
    if [ -n "${json}" ]; then echo; echo "}"; fi
    [ -f ${ENGINE}/engine.off ] && [ -z "${json}" ] && echo "(engine.off: ensure starts nothing)"
    [ -x ${BIN}/osa_market ] && [ -z "${json}" ] && ${BIN}/osa_market --stats 2> /dev/null
}

check_params() {   # exit 0 when FILE is a params file the evaluator accepts
    ${BIN}/osa_core_eval --batch /dev/null --params "$1"
}

cmd=$1; shift
case "${cmd}" in
    start)   for n in $(names "$@"); do start_one ${n}; done ;;
    stop)    for n in $(names "$@"); do stop_one ${n}; done ;;
    restart) for n in $(names "$@"); do stop_one ${n}; start_one ${n}; done ;;
    status)  status "$([ "$1" == "--json" ] && echo json)" ;;
    bridge)
        if [ -z "$1" ]; then echo "SIP run bridge: $(head -c 20 ${ENGINE}/sip_engine_mode 2> /dev/null || echo off)"; exit 0; fi
        case "$1" in off|shadow|use) ;; *) echo "usage: osa_core_engine.sh bridge [off|shadow|use]"; exit 64 ;; esac
        echo "$1" > ${ENGINE}/.sip_engine_mode.new && mv -f ${ENGINE}/.sip_engine_mode.new ${ENGINE}/sip_engine_mode
        log "SIP run bridge: $1 (from the next SIP run)" ;;
    on)
        if [ -n "$1" ]; then
            valid_core "$1" || { echo "usage: osa_core_engine.sh on [CORE]"; exit 64; }
            rm -f ${ENGINE}/$1/eval.off; log "$1: evaluator on (ensure starts it)"
        else
            rm -f ${ENGINE}/engine.off; log "engine on (ensure starts it)"
        fi ;;
    off)
        if [ -n "$1" ]; then
            valid_core "$1" || { echo "usage: osa_core_engine.sh off [CORE]"; exit 64; }
            mkdir -p ${ENGINE}/$1 && echo "${2:-off} $(date '+%Y-%m-%d %H:%M:%S')" > ${ENGINE}/$1/eval.off
            log "$1: evaluator off: ensure leaves it alone; 'stop $1' to stop it now"
        else
            touch ${ENGINE}/engine.off; log "engine off: ensure starts nothing; 'stop all' to stop it now"
        fi ;;
    cores)   cores ;;
    ensure)
        # 11/23 alerts (osa_alert.sh, email + text + push): a process that DIED (its pid file is still there: 'stop'
        # removes it, so a planned stop never alerts) or HUNG and was restarted (one per process per 30 min), and a
        # process that cannot be started (open until it runs again, then one "recovered"). The first 15 minutes after
        # a boot only start, never alert a death (every pid file is stale then). OSA_ENGINE_ALERTS=off: none.
        [ -f ${ENGINE}/engine.off ] && exit 0
        ELOG=${OSAlogs}/osa_core_engine.log
        ALERT=${OSA_ENGINE_ALERT_CMD:-${OSA_REPO}/automate/osa_alert.sh}
        [ "${OSA_ENGINE_ALERTS}" == "off" ] && ALERT=true
        AST=${OSA_ALERT_STATE:-${OSAvar}/osa_alerts}       # clear only a key that is open (no fork a minute)
        UP=$(awk '{print int($1)}' /proc/uptime 2> /dev/null || echo 99999)
        for n in $(names all); do
            [ -f ${ENGINE}/${n}/eval.off ] && continue          # this core's evaluator is paused (core-update)
            if ! pid_of ${n} > /dev/null; then
                died=""
                if [ -f ${RUN}/${n}.pid ] && [ "${UP}" -gt "${OSA_ENGINE_BOOT_GRACE_SEC:-900}" ]; then
                    died=$(cat ${RUN}/${n}.pid 2> /dev/null)
                fi
                if start_one ${n} >> ${ELOG}; then
                    [ -n "${died}" ] && { echo "The core engine's ${n} process (pid ${died}) was not running: the cron ensure check started it again."
                                          echo; echo "Its log: ${OSAlogs}/osa_core_engine_${n}.log (last lines):"; tail -n 15 ${OSAlogs}/osa_core_engine_${n}.log 2> /dev/null; } \
                        | ${ALERT} event engine_${n}_died "core engine ${n} died, restarted" > /dev/null 2>&1
                    [ -f ${AST}/engine_${n}_start.state ] && ${ALERT} clear engine_${n}_start "the core engine's ${n} is running again" > /dev/null 2>&1
                else
                    { echo "The core engine's ${n} process is down and the cron ensure check could not start it (it retries every minute)."
                      echo; echo "${ELOG} (last lines):"; tail -n 5 ${ELOG}
                      echo; echo "${OSAlogs}/osa_core_engine_${n}.log (last lines):"; tail -n 15 ${OSAlogs}/osa_core_engine_${n}.log 2> /dev/null; } \
                        | ${ALERT} open engine_${n}_start "core engine ${n} DOWN, will not start" --quiet 60 > /dev/null 2>&1
                fi
            elif [ "${n}" != "feed" ] && [ "${n}" != "market" ] && [ $(heartbeat_age ${n}) -gt ${HANG_SEC} ]; then
                age=$(heartbeat_age ${n})
                log "${n}: heartbeat ${age} s old, restarting" >> ${ELOG}
                stop_one ${n} >> ${ELOG}
                if start_one ${n} >> ${ELOG}; then
                    echo "The core engine's evaluator ${n} had no heartbeat for ${age} s (limit ${HANG_SEC}): stopped and started again." \
                        | ${ALERT} event engine_${n}_hung "core engine ${n} hung, restarted" > /dev/null 2>&1
                else
                    { echo "The core engine's evaluator ${n} was hung (no heartbeat for ${age} s) and does not start again."
                      echo; tail -n 15 ${OSAlogs}/osa_core_engine_${n}.log 2> /dev/null; } \
                        | ${ALERT} open engine_${n}_start "core engine ${n} DOWN, will not start" --quiet 60 > /dev/null 2>&1
                fi
            elif [ -f ${AST}/engine_${n}_start.state ]; then
                ${ALERT} clear engine_${n}_start "the core engine's ${n} is running again" > /dev/null 2>&1
            fi
        done
        ;;
    reload)
        valid_core "$1" || { echo "usage: osa_core_engine.sh reload CORE"; exit 64; }
        pid=$(pid_of $1) || { log "$1: not running"; exit 1; }
        kill -HUP ${pid} && log "$1: params re-read (pid ${pid})"
        ;;
    params)
        core=$1; what=$2; file=$3
        valid_core "${core}" || { echo "usage: osa_core_engine.sh params CORE [--show | --check FILE | --set FILE]"; exit 64; }
        mkdir -p ${ENGINE}/${core}
        case "${what}" in
            ""|--show)
                if [ -f ${ENGINE}/${core}/params.json ]; then cat ${ENGINE}/${core}/params.json
                else echo "(no params file: the built-in rules)"; ${BIN}/osa_core_eval --defaults; fi ;;
            --check) check_params "${file}" && log "${file}: accepted" ;;
            --set)
                check_params "${file}" || { log "ERROR - ${file} refused, nothing changed"; exit 2; }
                [ -f ${ENGINE}/${core}/params.json ] && cp -p ${ENGINE}/${core}/params.json ${ENGINE}/${core}/params.json.prev
                cp "${file}" ${ENGINE}/${core}/.params.json.new && mv -f ${ENGINE}/${core}/.params.json.new ${ENGINE}/${core}/params.json
                log "${core}: params in place (previous kept as params.json.prev); the evaluator uses them on its next pass" ;;
            *) echo "usage: osa_core_engine.sh params CORE [--show | --check FILE | --set FILE]"; exit 64 ;;
        esac
        ;;
    swap)
        core=$1; cand=$2; force=$3
        valid_core "${core}" && [ -x "${cand}" ] || { echo "usage: osa_core_engine.sh swap CORE BINARY [--force]"; exit 64; }
        trial=$(mktemp -d ${ENGINE}/.swap_${core}_XXXX)
        log "${core}: trial pass of ${cand}"
        if ! "${cand}" --core ${core} --once --output ${trial} --params ${ENGINE}/${core}/params.json > ${trial}/out.log 2>&1; then
            log "ERROR - the candidate failed its trial pass, nothing changed:"; tail -5 ${trial}/out.log; rm -rf ${trial}; exit 2
        fi
        if [ -f ${ENGINE}/${core}/rows.jsonl ]; then
            ${OSA_REPO}/cpp/bin/osa_core_rows_compare ${ENGINE}/${core}/rows.jsonl ${trial}/rows.jsonl
            if [ $? -ne 0 ] && [ "${force}" != "--force" ]; then
                log "${core}: the candidate scores differently; nothing changed (use --force when that is the point)"; rm -rf ${trial}; exit 3
            fi
        fi
        mkdir -p ${ENGINE}/${core}/bin
        [ -x ${ENGINE}/${core}/bin/osa_core_eval ] && cp -p ${ENGINE}/${core}/bin/osa_core_eval ${ENGINE}/${core}/bin/osa_core_eval.prev
        [ -x ${ENGINE}/${core}/bin/osa_core_eval ] || cp -p ${BIN}/osa_core_eval ${ENGINE}/${core}/bin/osa_core_eval.prev 2> /dev/null
        cp "${cand}" ${ENGINE}/${core}/bin/.osa_core_eval.new && mv -f ${ENGINE}/${core}/bin/.osa_core_eval.new ${ENGINE}/${core}/bin/osa_core_eval
        rm -rf ${trial}
        stop_one ${core}; start_one ${core}
        log "${core}: swapped (previous binary kept: osa_core_engine.sh rollback ${core}); no other process was touched"
        ;;
    rollback)
        core=$1
        valid_core "${core}" && [ -x ${ENGINE}/${core}/bin/osa_core_eval.prev ] || { log "${core}: no previous binary"; exit 1; }
        mv -f ${ENGINE}/${core}/bin/osa_core_eval.prev ${ENGINE}/${core}/bin/osa_core_eval
        stop_one ${core}; start_one ${core}
        log "${core}: back on the previous binary"
        ;;
    *)
        sed -n '2,/^$/p' $0 | sed 's/^# \{0,1\}//'
        exit 64
        ;;
esac
