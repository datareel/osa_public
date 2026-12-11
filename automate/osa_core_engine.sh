#!/bin/bash
#
# OSA core engine: the resident processes that keep every SIP core scored from the DataReel bar store, and the
# per-core hot update. See docs/automation/osa_core_engine.md.
#
#   feed     python  osa_sip.market_feed      bars + inputs of the SIP symbols -> $OSA_DATA/market/{feed,inputs}
#   market   C++     cpp/bin/osa_market       the one writer of the bar store ($OSAvar/osa_market, DataReel 7)
#   <core>   python  osa_core_eval.sh --core X   one resident evaluator per core -> <engine>/<core>/
#                    (python -m osa_sip.osa_core_eval; it reads the store through osa_market --export, the store's
#                    own reader. osa_prod's C++ cpp/bin/osa_core_eval is the production twin)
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
#   osa_core_engine.sh swap CORE PROGRAM [--force]          hot update of ONE core's evaluator: the candidate runs a
#                                                           pass beside the running one; same rows (or --force) ->
#                                                           it replaces only that core's process; others untouched
#                                                           DEV: PROGRAM must be the Python evaluator (a script that
#                                                           runs osa_sip.osa_core_eval); a compiled one (osa_prod's
#                                                           C++ osa_core_eval ignores OSA_CORE_ENGINE_DIR and would
#                                                           write the main root) is refused: one line, exit 64
#   osa_core_engine.sh rollback CORE                        back to that core's previous evaluator
#   osa_core_engine.sh on | off                             off: ensure starts nothing (stop still works)
#   osa_core_engine.sh on CORE | off CORE                   one core's evaluator only (<core>/eval.off): ensure leaves
#                                                           it alone (osa_update.sh core-update pauses its core so)
#   osa_core_engine.sh cores                                the engine's cores (cores.txt, default main)
#   osa_core_engine.sh bridge [off|shadow|use]              what the SIP runs do with the engine's rows (the next run
#                                                           reads it; OSA_SIP_ENGINE in a run's environment wins)
#
# Files: <engine>/cores.txt (one core per line, default "main"), engine.off, run/<name>.pid, sip_engine_mode,
#        <core>/{params.json,rows.jsonl,status.json,heartbeat,eval.off,bin/osa_core_eval[.prev]};
#        logs <dev logs>/osa_core_engine[_<name>].log
#
# DEV (12/04/2026): everything the engine keeps is DEV's, under $OSA_DEV_DATA (~/osa_public_data): <engine> is
# $OSA_DEV_DATA/var/osa_core_engine (exported to the evaluators as OSA_CORE_ENGINE_DIR), the logs $OSA_DEV_DATA/logs.
# The main root (~/osa_data, production's) is only read by the evaluators: the bar store ($OSAvar/osa_market) and the
# feeder's inputs ($OSA_DATA/market/inputs). The core's params are DEV's (<engine>/main/params.json is where a DEV
# promotion carries a core's params, python/osa_sip/osa_sip/cores/promote.py); a core with none gets a copy of
# production's ($OSAvar/osa_core_engine/<core>/params.json, read only) at its start. The two processes that write the
# main root run only when the data flags say this repo may (automate/osa_data_flags.sh, as the other dev wrappers):
#   feed     the primary download (flags/primary_download) and writers/market ($OSA_DATA/market/{feed,inputs})
#   market   writers/var (the bar store, $OSAvar/osa_market)
# A refused one is skipped (logged, exit 0); the evaluators write only DEV's folder and are not gated.
#
# Stopping: every process here is a resident daemon that is SAFE TO ABORT (osa_update.sh stop stops it with
# 'stop', start / the cron ensure line starts it again): SIGTERM ends an evaluator between tickers (rows.jsonl is
# only ever replaced whole), the market writer finishes the batch it is in and closes the store (each batch is one
# journal transaction: all in or all out, even on SIGKILL) and the feeder's files are rebuilt from the provider.
#
# Cron (commented in the install notes until the shadow week is done):
#   * * * * *  ${DRTRADE_GATE:-~/git/osa_public/automate/drtrade_node_gate.sh} osa_core_engine.sh || exit 0; ~/git/osa_public/automate/osa_core_engine.sh ensure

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
if [ ! -f ${OSA_PUBLIC_REPO}/bash/env/set_vars.sh ]; then
    echo "ERROR - Missing ENV cfg file: ${OSA_PUBLIC_REPO}/bash/env/set_vars.sh"
    exit 1
fi
source ${OSA_PUBLIC_REPO}/bash/env/set_vars.sh > /dev/null
export OSA_DATA=${OSAdata}
# the data flags (osa_data_flags.sh): who downloads the primary data, who writes which main root folder
source ${OSA_PUBLIC_REPO}/automate/osa_data_flags.sh

# DEV's engine (12/04/2026): its state and logs under $OSA_DEV_DATA, never the main root's var / logs
DEV_DATA=${OSA_DEV_DATA:-${HOME}/osa_public_data}
ENGINE=${DEV_DATA}/var/osa_core_engine
LOGS=${DEV_DATA}/logs
PROD_ENGINE=${OSAvar}/osa_core_engine            # production's: only a params file is read (seed_params)
export OSA_CORE_ENGINE_DIR=${ENGINE}             # the evaluators' state folder (python/osa_devdb.py engine_dir)
RUN=${ENGINE}/run
BIN=${OSA_CPP_HOME}/bin
EVAL=${OSA_CORE_EVAL:-${OSA_PUBLIC_REPO}/automate/osa_core_eval.sh}    # the Python evaluator (osa_sip.osa_core_eval)
PY=${OSA_PYTHON:-python3}
HANG_SEC=${OSA_ENGINE_HANG_SEC:-180}
mkdir -p ${RUN} ${LOGS}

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

gate() {   # the data flags of a process that writes the main root: 0 = run it (feed, market); evaluators always 0
    case $1 in
        feed)   osa_data_gate osa_core_engine_feed download && osa_data_gate osa_core_engine_feed write market ;;
        market) osa_data_gate osa_core_engine_market write var ;;
        *)      return 0 ;;
    esac
}

seed_params() {   # a core without DEV params: a copy of production's (read only), when production has one
    local mine=${ENGINE}/$1/params.json prod=${PROD_ENGINE}/$1/params.json
    [ -f ${mine} ] || [ ! -f ${prod} ] && return 0
    mkdir -p ${ENGINE}/$1 && cp ${prod} ${ENGINE}/$1/.params.json.new && mv -f ${ENGINE}/$1/.params.json.new ${mine} \
        && log "$1: params copied from production's ${prod} (read only) to ${mine}"
}

python_eval() {   # DEV (12/04/2026): the swap's candidate is the Python evaluator, the only one that keeps its state
    # in OSA_CORE_ENGINE_DIR (DEV's engine): a script (#!) that runs osa_sip.osa_core_eval (automate/osa_core_eval.sh or
    # a copy), never a compiled program (osa_prod's C++ cpp/bin/osa_core_eval writes the main root's var) or a script
    # that starts one (comment lines aside)
    [ -f "$1" ] && [ "$(head -c 2 "$1")" == '#!' ] || return 1
    local code
    code=$(grep -v '^[[:space:]]*#' "$1")
    grep -qE 'osa_sip[.]osa_core_eval|osa_core_eval[.]py' <<< "${code}" && ! grep -q 'cpp/bin/osa_core_eval' <<< "${code}"
}

pid_of() {   # the pid of a running process of this name, else nothing
    local f=${RUN}/$1.pid pid
    [ -f "$f" ] || return 1
    pid=$(cat "$f" 2> /dev/null)
    [ -n "$pid" ] && alive "$pid" || return 1
    grep -qa -e "osa_market" -e "osa_core_eval" -e "market_feed" /proc/${pid}/cmdline 2> /dev/null || return 1
    echo "$pid"
}

core_binary() {   # the core's own evaluator (after a swap) else the shared Python one
    if [ -x ${ENGINE}/$1/bin/osa_core_eval ]; then echo ${ENGINE}/$1/bin/osa_core_eval; else echo ${EVAL}; fi
}

start_one() {
    local name=$1 pid
    if pid=$(pid_of ${name}); then log "${name}: running (pid ${pid})"; return 0; fi
    local why
    if ! why=$(gate ${name}); then log "${name}: skipped, not run by this repo: ${why#INFO - }"; return 0; fi
    local logf=${LOGS}/osa_core_engine_${name}.log
    case ${name} in
        feed)
            source ${OSA_PUBLIC_REPO}/automate/osa_market_keys.sh    # the Alpaca market data key (drsecrets on AWS)
            ( cd ${OSA_PYTHON_HOME}/osa_sip && exec setsid nohup ${PY} -m osa_sip.market_feed >> ${logf} 2>&1 < /dev/null ) &
            ;;
        market)
            [ -x ${BIN}/osa_market ] || { log "ERROR - ${BIN}/osa_market not built (cmake --build cpp/build --target osa_market)"; return 1; }
            setsid nohup ${BIN}/osa_market --follow >> ${logf} 2>&1 < /dev/null &
            ;;
        *)
            valid_core ${name} || { log "ERROR - bad core name ${name}"; return 1; }
            local b=$(core_binary ${name})
            [ -x ${b} ] || { log "ERROR - ${b} is missing or not executable"; return 1; }
            seed_params ${name}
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
                echo "${name}: $([ -n "${pid}" ] && echo "running pid ${pid}" || echo "not running"), heartbeat $(heartbeat_age ${name}) s ago, evaluator $(core_binary ${name})$([ -f ${ENGINE}/${name}/eval.off ] && echo ", OFF (eval.off: ensure leaves it alone)")"
                [ -f ${ENGINE}/${name}/status.json ] && ${PY} - ${ENGINE}/${name}/status.json <<'EOF'
import json, sys
s = json.load(open(sys.argv[1]))
print(f"   last pass {s.get('finished', '-')}: {s.get('rows', 0)} rows, {s.get('failed', 0)} failed, "
      f"{s.get('no_bars', 0)} without bars, {s.get('pass_ms', 0):.0f} ms ({s.get('reason', '')}); params v{s.get('params_version')}"
      + (f"; PARAMS REFUSED: {s['params_error']}" if s.get('params_error') else '')
      + (f"; unknown keys {s['params_unknown_keys']}" if s.get('params_unknown_keys') else ''))
EOF
            fi
        fi
    done
    if [ -n "${json}" ]; then echo; echo "}"; fi
    [ -f ${ENGINE}/engine.off ] && [ -z "${json}" ] && echo "(engine.off: ensure starts nothing)"
    [ -x ${BIN}/osa_market ] && [ -z "${json}" ] && ${BIN}/osa_market --stats 2> /dev/null
}

check_params() {   # exit 0 when FILE is a params file the evaluator accepts
    ${EVAL} --batch /dev/null --params "$1"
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
        [ -f ${ENGINE}/engine.off ] && exit 0
        for n in $(names all); do
            [ -f ${ENGINE}/${n}/eval.off ] && continue          # this core's evaluator is paused (core-update)
            if ! pid_of ${n} > /dev/null; then
                start_one ${n} >> ${LOGS}/osa_core_engine.log
            elif [ "${n}" != "feed" ] && [ "${n}" != "market" ] && [ $(heartbeat_age ${n}) -gt ${HANG_SEC} ]; then
                log "${n}: heartbeat $(heartbeat_age ${n}) s old, restarting" >> ${LOGS}/osa_core_engine.log
                stop_one ${n} >> ${LOGS}/osa_core_engine.log; start_one ${n} >> ${LOGS}/osa_core_engine.log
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
                else echo "(no params file: the built-in rules)"; ${EVAL} --defaults; fi ;;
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
        valid_core "${core}" && [ -x "${cand}" ] || { echo "usage: osa_core_engine.sh swap CORE PROGRAM [--force]"; exit 64; }
        python_eval "${cand}" || { echo "ERROR - swap ${core}: ${cand} is not the Python evaluator (python -m osa_sip.osa_core_eval): in DEV a compiled one (osa_prod's C++ osa_core_eval) ignores OSA_CORE_ENGINE_DIR and would write the main root; nothing changed"; exit 64; }
        trial=$(mktemp -d ${ENGINE}/.swap_${core}_XXXX)
        log "${core}: trial pass of ${cand}"
        if ! "${cand}" --core ${core} --once --output ${trial} --params ${ENGINE}/${core}/params.json > ${trial}/out.log 2>&1; then
            log "ERROR - the candidate failed its trial pass, nothing changed:"; tail -5 ${trial}/out.log; rm -rf ${trial}; exit 2
        fi
        if [ -f ${ENGINE}/${core}/rows.jsonl ]; then
            PYTHONPATH=${OSA_PYTHON_HOME}/osa_sip ${PY} - ${ENGINE}/${core}/rows.jsonl ${trial}/rows.jsonl <<'EOF'
import json, sys
from osa_sip import engine
old = {json.loads(l)['Ticker']: json.loads(l) for l in open(sys.argv[1]) if l.strip()}
new = {json.loads(l)['Ticker']: json.loads(l) for l in open(sys.argv[2]) if l.strip()}
same = [t for t in new if t in old and old[t].get('As_Of') == new[t].get('As_Of') and old[t].get('Volume') == new[t].get('Volume')]
diff = {t: engine.compare(old[t], new[t]) for t in same}
diff = {t: d for t, d in diff.items() if d}
print(f"compared {len(same)} tickers on the same bars: {len(same) - len(diff)} same, {len(diff)} differ")
for t, d in list(diff.items())[:10]:
    print(f"  {t}: " + ", ".join(f"{f} {a} -> {b}" for f, a, b in d[:4]))
sys.exit(1 if diff else 0)
EOF
            if [ $? -ne 0 ] && [ "${force}" != "--force" ]; then
                log "${core}: the candidate scores differently; nothing changed (use --force when that is the point)"; rm -rf ${trial}; exit 3
            fi
        fi
        mkdir -p ${ENGINE}/${core}/bin
        [ -x ${ENGINE}/${core}/bin/osa_core_eval ] && cp -p ${ENGINE}/${core}/bin/osa_core_eval ${ENGINE}/${core}/bin/osa_core_eval.prev
        [ -x ${ENGINE}/${core}/bin/osa_core_eval ] || cp -p ${EVAL} ${ENGINE}/${core}/bin/osa_core_eval.prev 2> /dev/null
        cp "${cand}" ${ENGINE}/${core}/bin/.osa_core_eval.new && mv -f ${ENGINE}/${core}/bin/.osa_core_eval.new ${ENGINE}/${core}/bin/osa_core_eval
        rm -rf ${trial}
        stop_one ${core}; start_one ${core}
        log "${core}: swapped (previous evaluator kept: osa_core_engine.sh rollback ${core}); no other process was touched"
        ;;
    rollback)
        core=$1
        valid_core "${core}" && [ -x ${ENGINE}/${core}/bin/osa_core_eval.prev ] || { log "${core}: no previous evaluator"; exit 1; }
        mv -f ${ENGINE}/${core}/bin/osa_core_eval.prev ${ENGINE}/${core}/bin/osa_core_eval
        stop_one ${core}; start_one ${core}
        log "${core}: back on the previous evaluator"
        ;;
    *)
        sed -n '2,/^$/p' $0 | sed 's/^# \{0,1\}//'
        exit 64
        ;;
esac
