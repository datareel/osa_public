#!/bin/bash
#
# osa_update.sh - the osa_prod code update: stop the OSA jobs and managers, install the new code, restart what was
# stopped. The osa_prod version of osa_public's automate/osa_update.sh (the same commands, options, state files and
# pause marker), adapted to the C++ production checkout:
#
#   1. GUARDS: refused inside a no-switch window (cpp/bin/osa_calendar no-switch: 03:50-04:15, 09:25-09:35,
#      15:50-16:05, 19:45-20:05 ET on a normal day) and whenever the pause could still be on at a trader flatten
#      (15:55, 19:50, the overnight news trader's news_night_flatten to 4:00; on an early close day also the moved
#      ones, 12:55 and 16:50 to 17:00 on a 13:00 close); --force skips both.
#   2. PAUSES CRON: comments out every OSA crontab job line (one that runs osa_prod/automate/ or osa_prod/cpp/bin/, or
#      any line of this checkout inside the "# >>> OSA crontab" block) with the prefix "#OSA_PAUSED# "; other lines
#      (the OCA block) are untouched; a backup of the crontab is kept in the state folder. It writes the pause marker
#      $OSAvar/osa_update/paused that osa_ctl, osa_ready, the process check and the scheduled steps check.
#   3. DRAINS the C++ managers (SIP, trader paper + live, regression sip + sip_trader, news, hold tam + fam: no new
#      runs), stops the dev cores' managers (osa_core managers stop NAME; the ones that were on are recorded), waits up
#      to --wait seconds for the MUST-FINISH jobs (the trader's cycles and flattens, uploads, anything unknown) and
#      stops the SAFE-TO-ABORT ones at once (the SIP runs, validation, screeners, patterns, ...: they rerun).
#   4. STOPS the managers, then whatever job is still running (its process tree: SIGINT, SIGTERM after --grace
#      seconds, SIGKILL after 10 more), each RECORDED for the restart; then the core engine (safe to abort).
#   5. INSTALLS (update): git pull --ff-only of the git-server remote's master in this checkout, then the C++ build in a
#      staging folder ($STATE/build, its binaries in $STATE/bin.new) and, for each binary that changed, cp to
#      cpp/bin/.X.new + mv over cpp/bin/X (never a copy over a running binary); the old one is kept in
#      $STATE/bin.prev. A failed build or install puts back the binaries it moved in and the sources of before the
#      pull (git reset --keep), so the restart runs the old code whole.
#   6. RESUMES CRON (un-comments the paused lines, or merges --crontab FILE as the OSA block, keeping every other line
#      and any #HALT_<tag># halt, and un-comments the lines step 2 paused outside the block: $STATE/paused.outside),
#      starts the managers that were stopped (through the node gate), the recorded dev cores (osa_core managers start
#      NAME), the core engine (ensure) and the recorded jobs with the same arguments.
#   MANAGER INSTANCES: after the managers' own stop (it finds each one by its lock files), every process still running
#      a manager program of this checkout (cpp/bin/osa_*_manager, a replaced binary too) is stopped with its children
#      and never recorded as a job; start (resuming a stop) stops any found alive again and refuses when one will not.
#
# USAGE
#   osa_update.sh update [options]   stop, pull + build + install, restart (the one-shot path)
#   osa_update.sh stop   [options]   pause cron and stop the jobs, then install by hand
#   osa_update.sh start  [options]   resume cron and restart what the last stop recorded
#   osa_update.sh status             paused or not, the managers, running OSA jobs, jobs waiting for a restart
#   osa_update.sh core-update ...    not in osa_prod (osa_public's hot update of one dev core reads its Python code
#                                    table): use osa_core managers stop NAME / start NAME around a dev core's change
#
# OPTIONS
#   --wait SEC        stop/update: seconds to let the must-finish jobs finish first (default 300, 0 = stop now)
#   --grace SEC       stop/update: seconds between SIGINT and SIGTERM (default 30)
#   --crontab FILE    start/update: merge FILE in as the OSA crontab block instead of un-pausing the old one (the
#                     lines stop paused outside the block are un-paused)
#   --remote git-server   update: pull from the production git server (the checkout's remote "git-server", else "git-server-old", "aws" or
#                     "origin" on a checkout not yet renamed; --remote aws is the same); the only source of
#                     osa_prod code (GitHub is a backup). Checked before any job is stopped.
#   --no-pull         update: skip the pull (same as stop + build + start)
#   --no-build        update: skip the C++ build and install (the sources only)
#   --no-restart      start/update: resume cron only, do not start the managers or the recorded jobs (their cron
#                     'ensure' lines start the managers within a minute)
#   --dry-run         stop/update: show what would be paused, stopped and pulled, change nothing
#   --force           run inside a no-switch or flatten window, or stop again while a stop is recorded
#   -h, --help        this help
#
# ENVIRONMENT
#   OSA_REPO (default this checkout)   OSA_PRODUCTION_REPO (default ~/git/osa_prod): "update" refuses another tree
#                     unless OSA_UPDATE_ANY_REPO=1    OSA_UPDATE_BRANCH (default master)
#   OSA_UPDATE_STATE  (default $OSAvar/osa_update)   OSA_UPDATE_CRONTAB (default crontab: the crontab program; tests)
#   OSA_UPDATE_CLOCK  "<day 1-7> HH MM SS [YYYY-MM-DD]" (tests; with a date, that day's calendar)   OSA_UPDATE_JOBS (default 4: make -j for the build, nice + ionice)
#   OSA_UPDATE_STRAY_GRACE (default 30: seconds a left-over manager instance gets after SIGTERM)
#
# Exit codes: 0 done, 1 error (for update: the pull or build failed, the jobs were still restarted on the old code),
# 64 bad options.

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
if [ ! -f ${OSA_REPO}/bash/env/set_vars.sh ]; then
    echo "ERROR - Missing ENV cfg file: ${OSA_REPO}/bash/env/set_vars.sh"
    exit 1
fi
source ${OSA_REPO}/bash/env/set_vars.sh > /dev/null
export OSA_DATA=${OSAdata}

BRANCH=${OSA_UPDATE_BRANCH:-master}
FINVIZ_AUTH=${FINVIZ_AUTH:-${OSA_REPO}/automate/osa_keys.sh}
STATE=${OSA_UPDATE_STATE:-${OSAvar}/osa_update}
CRONTAB=${OSA_UPDATE_CRONTAB:-crontab}
PAUSE_TAG='#OSA_PAUSED# '
BLOCK_START='# >>> OSA crontab'
BLOCK_END='# <<< OSA crontab'
NO_SWITCH_WINDOWS="0350-0415 0925-0935 1550-1605 1945-2005"

usage() { sed -n '2,/^# 64 bad options/s/^# \{0,1\}//p' "${OSA_UPDATE_SELF:-$0}"; }

CMD=$1
case "${CMD}" in
    update|stop|start|status) shift ;;
    core-update)
        echo "ERROR - core-update is not in osa_prod: stop a dev core with 'osa_core managers stop NAME', change it, then"
        echo "        'osa_core managers start NAME' (the production managers and main paper keep running)"
        exit 64 ;;
    -h|--help|help) usage; exit 0 ;;
    *) echo "ERROR - give a command: update, stop, start or status (see --help)"; exit 64 ;;
esac

WAIT=300
GRACE=30
NEW_CRONTAB=""
REMOTE=git-server
PULL=1
BUILD=1
RESTART=1
DRY_RUN=0
FORCE=0
while [ $# -gt 0 ]; do
    case "$1" in
        --wait) WAIT=$2; shift 2 ;;
        --grace) GRACE=$2; shift 2 ;;
        --crontab) NEW_CRONTAB=$2; shift 2 ;;
        --remote) REMOTE=$2; shift 2 ;;
        --no-pull) PULL=0; shift ;;
        --no-build) BUILD=0; shift ;;
        --no-restart) RESTART=0; shift ;;
        --dry-run) DRY_RUN=1; shift ;;
        --force) FORCE=1; shift ;;
        -h|--help) usage; exit 0 ;;
        *) echo "ERROR - unknown option: $1 (see --help)"; exit 64 ;;
    esac
done
if ! [[ "${WAIT}" =~ ^[0-9]+$ && "${GRACE}" =~ ^[0-9]+$ ]]; then
    echo "ERROR - --wait and --grace take whole seconds"
    exit 64
fi
case "${REMOTE,,}" in
    git-server|git-server-old|aws)   # the git server's remote: git-server since 12/02; git-server-old / aws (the same server) on a checkout not yet renamed
        REMOTE=git-server; GIT_REMOTE=git-server
        for r in git-server git-server-old aws origin; do
            git -C "${OSA_REPO}" remote get-url "${r}" > /dev/null 2>&1 && { GIT_REMOTE=${r}; break; }
        done ;;
    github) echo "ERROR - osa_prod pulls from the git-server server only (--remote git-server; GitHub is a backup)"; exit 64 ;;
    *) echo "ERROR - --remote takes git-server, not: ${REMOTE}"; exit 64 ;;
esac
if [ -n "${NEW_CRONTAB}" ] && [ ! -f "${NEW_CRONTAB}" ]; then
    echo "ERROR - no such crontab file: ${NEW_CRONTAB}"
    exit 64
fi
[ -n "${NEW_CRONTAB}" ] && NEW_CRONTAB=$(realpath "${NEW_CRONTAB}")

# The production checkout: the crontab runs ~/git/osa_prod (OSA_PRODUCTION_REPO); "update" refuses any other tree
# (a worktree or a scratch clone) before anything is stopped, unless OSA_UPDATE_ANY_REPO=1; the other commands warn.
PROD_REPO=${OSA_PRODUCTION_REPO:-${HOME}/git/osa_prod}
if [ "$(realpath -m "${OSA_REPO}")" != "$(realpath -m "${PROD_REPO}")" ]; then
    echo "WARNING - OSA_REPO=${OSA_REPO} is not the production checkout ${PROD_REPO} (the crontab runs ${PROD_REPO})"
    if [ "${CMD}" = "update" ] && [ ${DRY_RUN} -eq 0 ] && [ "${OSA_UPDATE_ANY_REPO:-0}" != "1" ]; then
        echo "ERROR - not updating another tree than the production checkout; nothing was stopped"
        echo "        (set OSA_UPDATE_ANY_REPO=1 to update ${OSA_REPO} on purpose)"
        exit 64
    fi
fi

# Where "update" pulls from, checked before any job is stopped (a wrong or unreachable remote changes nothing)
if [ "${CMD}" = "update" ] && [ ${PULL} -eq 1 ] && [ ${DRY_RUN} -eq 0 ]; then
    if ! git -C "${OSA_REPO}" remote get-url "${GIT_REMOTE}" > /dev/null 2>&1; then
        echo "ERROR - ${OSA_REPO} has no git remote \"${GIT_REMOTE}\" (the git-server server)"
        exit 64
    fi
    if ! timeout 60 git -C "${OSA_REPO}" ls-remote --exit-code --heads "${GIT_REMOTE}" "${BRANCH}" > /dev/null 2>&1; then
        echo "ERROR - cannot reach branch ${BRANCH} on ${REMOTE} (remote \"${GIT_REMOTE}\"); nothing was stopped"
        exit 1
    fi
    if [ -n "$(git -C "${OSA_REPO}" status --porcelain --untracked-files=no 2> /dev/null)" ]; then
        echo "ERROR - ${OSA_REPO} has local changes to tracked files: a fast-forward pull may refuse; nothing was stopped"
        exit 1
    fi
fi

# "update" pulls this very file. Bash reads a script as it runs, so run from a private copy.
if [ "${CMD}" = "update" ] && [ -z "${OSA_UPDATE_SELF}" ] && [ ${DRY_RUN} -eq 0 ]; then
    mkdir -p "${STATE}" && chmod 700 "${STATE}" || exit 1
    cp -f "$0" "${STATE}/osa_update.running.sh" || exit 1
    export OSA_UPDATE_SELF=$(realpath "$0")
    exec bash "${STATE}/osa_update.running.sh" "${CMD}" \
         --wait "${WAIT}" --grace "${GRACE}" ${NEW_CRONTAB:+--crontab "${NEW_CRONTAB}"} --remote "${REMOTE}" \
         $( [ ${PULL} -eq 0 ] && echo --no-pull ) $( [ ${BUILD} -eq 0 ] && echo --no-build ) \
         $( [ ${RESTART} -eq 0 ] && echo --no-restart ) $( [ ${FORCE} -eq 1 ] && echo --force )
fi
SELF=$(realpath "${OSA_UPDATE_SELF:-$0}")
REPO_REAL=$(realpath -m "${OSA_REPO}")

mkdir -p "${OSAlogs}" 2>/dev/null
LOGFILE=${OSAlogs}/osa_update_$(date +%Y%m%d_%H%M%S).log
log() { echo "$*" | tee -a "${LOGFILE}"; }

# ---------------------------------------------------------------------------------------------
# Finding the OSA jobs
# ---------------------------------------------------------------------------------------------
# A process is an OSA job when it runs a file of this checkout: a shell running automate/*.sh, or a program under
# cpp/bin/ (the C++ jobs and the runs the managers start). A job's ROOT is the outermost such process; its children
# go with it. The managers and the core engine are handled on their own (below), so they are never jobs.
MANAGER_FILES="osa_sip_manager.sh osa_trader_manager.sh osa_sip_regression_manager.sh osa_news_manager.sh
               osa_hold_manager.sh osa_core_engine.sh osa_sip_manager osa_sip_trader_manager osa_sip_regression_manager
               osa_news_manager osa_hold_manager osa_market osa_market_feed osa_core_eval"

declare -A PARENT
load_ps() {
    PARENT=()
    local pid ppid
    while read -r pid ppid; do
        PARENT[$pid]=$ppid
    done < <(ps -eo pid=,ppid=)
}

# Succeeds when the pid is an OSA job: sets ARGV, IDX (the index of the OSA file in it) and MATCH (its full path).
osa_script_index() {
    local pid=$1 i a cwd
    [ -r /proc/${pid}/cmdline ] || return 1
    mapfile -d '' -t ARGV < /proc/${pid}/cmdline 2>/dev/null || return 1
    [ ${#ARGV[@]} -gt 0 ] || return 1
    cwd=$(readlink /proc/${pid}/cwd 2>/dev/null)
    for i in 0 1 2; do
        a=${ARGV[$i]}
        [ -n "${a}" ] || continue
        case "${a}" in -*) continue ;; esac
        [[ "${a}" == /* ]] || a="${cwd}/${a}"
        a=$(realpath -m -- "${a}")
        case "${a}" in
            "${REPO_REAL}"/automate/*.sh|"${REPO_REAL}"/automate/*/*.sh|"${REPO_REAL}"/cpp/bin/*)
                [ "${a}" = "${SELF}" ] && return 1
                case "${a}" in "${STATE}"/*) return 1 ;; esac
                case " $(echo ${MANAGER_FILES}) " in *" $(basename -- "${a}") "*) return 1 ;; esac
                # a cpp/bin program is itself the job only as argv[0] (not an argument of something else)
                case "${a}" in "${REPO_REAL}"/cpp/bin/*) [ ${i} -eq 0 ] || continue ;; esac
                MATCH=${a}
                IDX=${i}
                return 0 ;;
        esac
    done
    return 1
}

# Sets JOB_ROOTS to the root pids of the running OSA jobs. This run's own ancestors are never jobs (12/02/2026:
# osa_deploy.sh --run, which runs osa_update.sh update, was found as a job, stopped and recorded for a restart: the
# deploy killed itself and left OSA stopped with cron paused).
find_jobs() {
    load_ps
    local pid p
    declare -A IS_OSA=() MINE=()
    p=$$
    while [ -n "${p}" ] && [ "${p}" != "0" ] && [ "${p}" != "1" ]; do
        MINE[$p]=1
        p=${PARENT[$p]}
    done
    for pid in "${!PARENT[@]}"; do
        [ -n "${MINE[$pid]}" ] && continue
        osa_script_index ${pid} && IS_OSA[$pid]=1
    done
    JOB_ROOTS=()
    for pid in "${!IS_OSA[@]}"; do
        p=${PARENT[$pid]}
        while [ -n "${p}" ] && [ "${p}" != "0" ] && [ "${p}" != "1" ]; do
            [ -n "${IS_OSA[$p]}" ] && continue 2
            p=${PARENT[$p]}
        done
        JOB_ROOTS+=(${pid})
    done
}

# The pid and every descendant of it, children first.
job_tree() {
    local root=$1 pid p
    local -a tree=()
    for pid in "${!PARENT[@]}"; do
        p=${pid}
        while [ -n "${p}" ] && [ "${p}" != "0" ] && [ "${p}" != "1" ]; do
            if [ "${p}" = "${root}" ]; then
                [ "${pid}" != "${root}" ] && tree+=(${pid})
                break
            fi
            p=${PARENT[$p]}
        done
    done
    echo "${tree[@]}" ${root}
}

describe() {
    osa_script_index $1 || { echo "(pid $1 gone)"; return; }
    echo "$(basename -- "${MATCH}") ${ARGV[*]:$((IDX + 1))}"
}

# The command that restarts a job, shell quoted: the script (or the cpp/bin program) and its arguments.
restart_command() {
    osa_script_index $1 || return 1
    printf '%q ' "${MATCH}" "${ARGV[@]:$((IDX + 1))}"
}

alive() { kill -0 "$1" 2>/dev/null; }
any_alive() {
    local pid
    for pid in "$@"; do alive ${pid} && return 0; done
    return 1
}

# ---------------------------------------------------------------------------------------------
# The managers (C++, cpp/bin/osa_*_manager through their automate/ wrappers): each one KIND|WRAPPER|ARGS
# ---------------------------------------------------------------------------------------------
MANAGERS="sip|osa_sip_manager.sh|
trader.paper|osa_trader_manager.sh|--mode paper
trader.live|osa_trader_manager.sh|--mode live
regression.sip|osa_sip_regression_manager.sh|--model sip
regression.sip_trader|osa_sip_regression_manager.sh|--model sip_trader
news|osa_news_manager.sh|
hold.tam|osa_hold_manager.sh|--model tam
hold.fam|osa_hold_manager.sh|--model fam"

mgr_running() {     # mgr_running WRAPPER ARGS
    local w=${REPO_REAL}/automate/$1
    [ -x "${w}" ] && "${w}" $2 status > /dev/null 2>&1
}

managers_drain() {
    local kind wrap args
    while IFS='|' read -r kind wrap args; do
        mgr_running "${wrap}" "${args}" || continue
        date > "${STATE}/manager.${kind}.stopped"
        "${REPO_REAL}/automate/${wrap}" ${args} drain >> "${LOGFILE}" 2>&1
        log "Manager ${kind}: draining (no new runs); its current run is waited for like the other jobs"
    done <<< "${MANAGERS}"
}

managers_stop() {
    local kind wrap args
    while IFS='|' read -r kind wrap args; do
        [ -f "${STATE}/manager.${kind}.stopped" ] || continue
        mgr_running "${wrap}" "${args}" || continue
        log "Stopping the manager ${kind}"
        "${REPO_REAL}/automate/${wrap}" ${args} stop --wait 60 2>&1 | tee -a "${LOGFILE}"
    done <<< "${MANAGERS}"
}

# The DRCM node gate (as the managers' cron 'ensure' lines): a manager is not started on a node it refuses
node_gate_allows() {
    local gate=${DRTRADE_GATE:-${REPO_REAL}/automate/drtrade_node_gate.sh}
    if [ ! -x "${gate}" ]; then
        # a DRCM node without its gate script fails closed (as osa_steps/_lib.sh and the managers' gate 'auto');
        # a box that is not a DRCM node has no gate and starts everything (review prod-ops-stores 2)
        if [ -e "${OSA_DRCM_CLUSTER_INFO:-/etc/drcm/my_cluster_conf/my_cluster_info.sh}" ]; then
            log "Node gate ${gate} is missing on this DRCM node: refused (fails closed)"
            return 1
        fi
        return 0
    fi
    timeout 30 "${gate}" "$1" < /dev/null > /dev/null 2>&1
}

# Every running instance of this checkout's manager programs (cpp/bin/<MANAGER_BINS>), whatever its lock files say.
# The wrappers' status / stop find a manager by its state folder's manager.lock / supervisor.lock pids only, so an
# instance those files do not name (11/23/2026: a supervisor and its manager from a cron 'ensure' at 14:56, with an
# osa_news_hot worker child, that the news manager's log and lock files did not show) is neither drained nor stopped: it kept
# polling on the replaced binary next to the new manager start launched, and stop took its worker child for a job
# (stopped, recorded, and restarted bare by start). A process is an instance when its exe is cpp/bin/<name> of this
# checkout ("(deleted)" once the install moved a new binary over it) or its argv[0] resolves there.
MANAGER_BINS="osa_sip_manager osa_sip_trader_manager osa_sip_regression_manager osa_news_manager osa_hold_manager"
STRAY_GRACE=${OSA_UPDATE_STRAY_GRACE:-30}
manager_instance() {     # manager_instance PID: prints the program name (and " (replaced binary)") of an instance
    local pid=$1 exe a cwd n deleted=""
    exe=$(readlink /proc/${pid}/exe 2>/dev/null)
    case "${exe}" in *" (deleted)") exe=${exe% (deleted)}; deleted=" (replaced binary)" ;; esac
    for n in ${MANAGER_BINS}; do
        [ "${exe}" = "${REPO_REAL}/cpp/bin/${n}" ] && { echo "${n}${deleted}"; return 0; }
    done
    [ -r /proc/${pid}/cmdline ] || return 1
    a=$(tr '\0' '\n' < /proc/${pid}/cmdline 2>/dev/null | head -1)
    [ -n "${a}" ] || return 1
    if [[ "${a}" != /* ]]; then
        cwd=$(readlink /proc/${pid}/cwd 2>/dev/null) || return 1
        a="${cwd}/${a}"
    fi
    a=$(realpath -m -- "${a}")
    for n in ${MANAGER_BINS}; do
        [ "${a}" = "${REPO_REAL}/cpp/bin/${n}" ] && { echo "${n}${deleted}"; return 0; }
    done
    return 1
}
# Sets MGR_ROOTS to the outermost running manager instances (a supervisor; its manager and their children go with it)
# and MGR_WHAT[pid] to what each one is.
declare -A MGR_WHAT
find_manager_instances() {
    load_ps
    local pid p what
    declare -A IS_MGR=()
    MGR_WHAT=()
    for pid in "${!PARENT[@]}"; do
        [ "${pid}" = "$$" ] && continue
        what=$(manager_instance ${pid}) || continue
        IS_MGR[$pid]=1
        MGR_WHAT[$pid]="${what}: $(tr '\0' ' ' < /proc/${pid}/cmdline 2>/dev/null | sed 's/ $//')"
    done
    MGR_ROOTS=()
    for pid in "${!IS_MGR[@]}"; do
        p=${PARENT[$pid]}
        while [ -n "${p}" ] && [ "${p}" != "0" ] && [ "${p}" != "1" ]; do
            [ -n "${IS_MGR[$p]}" ] && continue 2
            p=${PARENT[$p]}
        done
        MGR_ROOTS+=(${pid})
    done
}
# Stops every manager instance still running (once the managers' own stop has run, and cron is paused, every one left
# is one its lock files did not name): SIGTERM to the outermost one (a supervisor stops its manager, the manager its
# children), STRAY_GRACE seconds, SIGTERM to the whole tree, SIGKILL after 10 more. Never recorded as a job: start
# starts the managers stop stopped, their cron 'ensure' lines the others. Fails when one is still alive after that.
stop_manager_instances() {
    local why=$1 root tree pid left all=""
    find_manager_instances
    [ ${#MGR_ROOTS[@]} -gt 0 ] || return 0
    for root in "${MGR_ROOTS[@]}"; do
        tree=$(job_tree ${root})
        all="${all} ${tree}"
        log "Stopping a manager instance ${why}: pid ${root} ($(echo ${tree} | wc -w) process(es), up $(job_age ${root})s): ${MGR_WHAT[$root]}"
        kill -TERM ${root} 2>/dev/null
    done
    for (( left=STRAY_GRACE; left > 0; left-- )); do any_alive ${all} || break; sleep 1; done
    if any_alive ${all}; then
        log "    still running after ${STRAY_GRACE}s, sending SIGTERM to every process of the instance(s)"
        kill -TERM ${all} 2>/dev/null
        for (( left=10; left > 0; left-- )); do any_alive ${all} || break; sleep 1; done
    fi
    for pid in ${all}; do
        alive ${pid} && { log "    pid ${pid} did not exit, sending SIGKILL"; kill -KILL ${pid} 2>/dev/null; }
    done
    sleep 1
    find_manager_instances
    if [ ${#MGR_ROOTS[@]} -gt 0 ]; then
        for root in "${MGR_ROOTS[@]}"; do log "ERROR - manager instance pid ${root} is still running: ${MGR_WHAT[$root]}"; done
        return 1
    fi
    return 0
}

managers_start() {
    local kind wrap args
    while IFS='|' read -r kind wrap args; do
        [ -f "${STATE}/manager.${kind}.stopped" ] || continue
        if [ ${RESTART} -eq 0 ]; then
            log "--no-restart: not starting the manager ${kind} (its cron 'ensure' line starts it within a minute)"
        elif ! node_gate_allows "${wrap}"; then
            log "Node gate refused: not starting the manager ${kind} here (its cron 'ensure' line starts it once the gate allows)"
        else
            "${REPO_REAL}/automate/${wrap}" ${args} start 2>&1 | tee -a "${LOGFILE}"     # each wrapper loads its keys
        fi
        rm -f "${STATE}/manager.${kind}.stopped"
    done <<< "${MANAGERS}"
}

# The dev cores (osa_core devcores): the ones whose managers are on are recorded, then stopped with managers.off
# (osa_core managers stop NAME); start turns exactly those on again.
CORE_BIN=${REPO_REAL}/cpp/bin/osa_core
dev_cores_stop() {
    local c
    [ -x "${CORE_BIN}" ] || return 0
    for c in $("${CORE_BIN}" devcores 2>/dev/null); do
        "${CORE_BIN}" managers status "${c}" 2>/dev/null | grep -q ': on$' || continue
        echo "${c}" >> "${STATE}/cores.stopped"
        log "Stopping dev core ${c}'s managers (osa_core managers stop ${c})"
        "${CORE_BIN}" managers stop "${c}" 2>&1 | tee -a "${LOGFILE}"
    done
}

dev_cores_start() {
    local c
    [ -s "${STATE}/cores.stopped" ] || return 0
    if [ ${RESTART} -eq 0 ]; then
        log "--no-restart: the dev cores stay off: $(paste -sd' ' "${STATE}/cores.stopped") (osa_core managers start NAME)"
        return 0
    fi
    for c in $(sort -u "${STATE}/cores.stopped"); do
        "${CORE_BIN}" managers start "${c}" 2>&1 | tee -a "${LOGFILE}"
    done
    rm -f "${STATE}/cores.stopped"
}

# The core engine (automate/osa_core_engine.sh): resident and SAFE TO ABORT; stopped with its own stop once cron is
# paused, started again with ensure
ENGINE_TOOL=${REPO_REAL}/automate/osa_core_engine.sh
ENGINE_DIR=${OSAvar}/osa_core_engine
engine_running() {
    local f pid
    [ -d "${ENGINE_DIR}/run" ] || return 0
    for f in "${ENGINE_DIR}"/run/*.pid; do
        [ -f "${f}" ] || continue
        pid=$(cat "${f}" 2>/dev/null)
        [ -n "${pid}" ] && alive ${pid} || continue
        grep -qa -e osa_market -e osa_core_eval -e osa_market_feed /proc/${pid}/cmdline 2>/dev/null && basename -- "${f}" .pid
    done
}
engine_stop() {
    local names
    [ -x "${ENGINE_TOOL}" ] || return 0
    names=$(engine_running | paste -sd' ')
    [ -n "${names}" ] || return 0
    echo "${names}" > "${STATE}/engine.stopped"
    log "Stopping the core engine (safe to abort: osa_core_engine.sh stop): ${names}"
    "${ENGINE_TOOL}" stop ${names} 2>&1 | tee -a "${LOGFILE}"
}
engine_start() {
    [ -f "${STATE}/engine.stopped" ] || return 0
    if [ ${RESTART} -eq 0 ]; then
        log "--no-restart: not starting the core engine (its cron 'ensure' line starts it within a minute)"
    elif ! node_gate_allows osa_core_engine.sh; then
        log "Node gate refused: not starting the core engine here (its cron 'ensure' line starts it once the gate allows)"
    else
        "${ENGINE_TOOL}" ensure 2>&1 | tee -a "${LOGFILE}"
        log "Core engine: ensure ran (was: $(cat "${STATE}/engine.stopped"); now: $(engine_running | paste -sd' '))"
    fi
    rm -f "${STATE}/engine.stopped"
}

# ---------------------------------------------------------------------------------------------
# Pausing and resuming cron
# ---------------------------------------------------------------------------------------------
# awk over crontab lines with two helpers (the program text is the last argument):
#   is_setting()  a comment, blank or VAR=value line;  runs_osa()  a line that runs osa_prod/automate/ or
#   osa_prod/cpp/bin/ (by that name or under this checkout);  is_osa()  an OSA job line: runs_osa(), or a line of
#   this checkout inside the OSA block. Lines of other blocks (the OCA one) are never OSA's.
osa_cron_awk() {
    local prog=${!#}
    set -- "${@:1:$(($# - 1))}"
    awk -v osa_s="${BLOCK_START}" -v osa_e="${BLOCK_END}" -v osa_repo="${REPO_REAL}/" "$@" '
        function is_setting() { return ($0 ~ /^[ \t]*#/ || $0 ~ /^[ \t]*$/ || $0 ~ /^[ \t]*[A-Za-z_][A-Za-z_0-9]*[ \t]*=/) }
        function runs_osa() { return (index($0, "osa_prod/automate/") || index($0, "osa_prod/cpp/bin/") ||
                                      index($0, osa_repo "automate/") || index($0, osa_repo "cpp/bin/")) }
        function is_osa() { return (runs_osa() || (osa_in && (index($0, "osa_prod/") || index($0, osa_repo)))) && !is_setting() }
        index($0, osa_s) == 1 { osa_in = 1 }
        index($0, osa_e) == 1 { osa_in = 0 }
        '"${prog}"
}

other_jobs() { osa_cron_awk 'is_setting() || is_osa() { next } { print }' | sort; }

pause_cron() {
    local current
    if [ -f "${STATE}/paused" ]; then
        log "Cron is already paused (since $(cat "${STATE}/paused"))"
        return 0
    fi
    current=$(${CRONTAB} -l 2>/dev/null)
    if [ -z "${current}" ]; then
        log "No crontab installed - nothing to pause"
        rm -f "${STATE}/paused.outside"
        date > "${STATE}/paused"
        return 0
    fi
    printf '%s\n' "${current}" > "${STATE}/crontab.before.$(date +%Y%m%d_%H%M%S)"
    # the lines paused OUTSIDE the OSA block (the objrepl hub block's osa_objrepl.sh lines, ...): a start --crontab
    # replaces only the block, so it un-pauses exactly these (unpause_outside)
    printf '%s\n' "${current}" | osa_cron_awk 'is_osa() && !osa_in' > "${STATE}/paused.outside"
    chmod 600 "${STATE}/paused.outside"
    printf '%s\n' "${current}" | osa_cron_awk -v tag="${PAUSE_TAG}" '
        is_setting() { print; next }
        is_osa() { print tag $0; next }
        { print }' | ${CRONTAB} - || { log "ERROR - could not install the paused crontab"; rm -f "${STATE}/paused.outside"; return 1; }
    date > "${STATE}/paused"
    log "Paused cron: $(${CRONTAB} -l | grep -c "^${PAUSE_TAG}") OSA line(s) commented out with '${PAUSE_TAG}' ($(grep -c . "${STATE}/paused.outside") outside the OSA block)"
}

# The crontab (stdin) with the lines stop paused outside the OSA block un-paused (stdout): exactly the lines recorded in
# $STATE/paused.outside; a pause without that record (an osa_update.sh before 11/23/2026) un-pauses every "#OSA_PAUSED# "
# line outside the block (only stop writes that prefix). Lines inside the block are left to the merge. 11/23/2026: a
# start --crontab replaced the block only, and the objrepl hub block's three osa_objrepl.sh lines stayed paused.
unpause_outside() {
    local rec=${STATE}/paused.outside all=0
    if [ ! -f "${rec}" ]; then
        [ -f "${STATE}/paused" ] || { cat; return 0; }
        all=1
        rec=/dev/null
    fi
    awk -v s="${BLOCK_START}" -v e="${BLOCK_END}" -v tag="${PAUSE_TAG}" -v rec="${rec}" -v all="${all}" '
        BEGIN { while ((getline l < rec) > 0) want[l] = 1 }
        index($0, s) == 1 { inb = 1 }
        index($0, e) == 1 { inb = 0 }
        !inb && index($0, tag) == 1 && (all == 1 || (substr($0, length(tag) + 1) in want)) { print substr($0, length(tag) + 1); next }
        { print }'
}

# --crontab FILE as the OSA block (between the BLOCK_START / BLOCK_END markers), every other line kept: the block is
# replaced in place, or (no block yet) the OSA lines are taken out and FILE goes first. A #HALT_<tag># halt survives:
# the same prefix goes on the identical line of the new block; a halted line the new block has in a changed form
# refuses the merge (OSA_UPDATE_DROP_HALT=1 to merge anyway). A merge that would change a non-OSA line is refused.
merge_crontab() {
    local current merged stamp how halted hfile rc outside
    if ! grep -q "^${BLOCK_START}" "${NEW_CRONTAB}" || ! grep -q "^${BLOCK_END}" "${NEW_CRONTAB}"; then
        log "ERROR - ${NEW_CRONTAB} has no '${BLOCK_START}' / '${BLOCK_END}' marker lines; not installed"
        return 1
    fi
    mkdir -p "${STATE}" && chmod 700 "${STATE}" || return 1
    stamp=$(date +%Y%m%d_%H%M%S)
    current=$(${CRONTAB} -l 2>/dev/null)
    printf '%s\n' "${current}" > "${STATE}/crontab.before_merge.${stamp}"
    local unpaused
    unpaused=$(printf '%s\n' "${current}" | unpause_outside) || { log "ERROR - could not read the paused lines outside the OSA block; crontab left as it is"; return 1; }
    outside=$(diff <(printf '%s\n' "${current}") <(printf '%s\n' "${unpaused}") | grep -c '^>')
    current=${unpaused}
    if printf '%s\n' "${current}" | awk -v s="${BLOCK_START}" -v e="${BLOCK_END}" '
            index($0, s) == 1 { a = NR } index($0, e) == 1 && a { b = NR } END { exit !(a && b) }'; then
        merged=$(printf '%s\n' "${current}" | awk -v s="${BLOCK_START}" -v e="${BLOCK_END}" -v new="${NEW_CRONTAB}" '
            index($0, s) == 1 && !done { while ((getline l < new) > 0) print l; done = 1; skip = 1; next }
            skip { if (index($0, e) == 1) skip = 0; next }
            { print }')
        how="OSA block replaced in place"
    else
        merged=$( cat "${NEW_CRONTAB}"; echo
                  printf '%s\n' "${current}" | osa_cron_awk '
            /^# >>> / { inblock = 1 }
            inblock { print; if (/^# <<< /) inblock = 0; next }
            runs_osa() { next }
            { print }' | cat -s | sed '/./,$!d' )
        how="old OSA lines replaced by the OSA block, put first"
    fi
    halted=$(printf '%s\n' "${current}" | grep -E '^#HALT_[A-Za-z0-9_]+# ')
    if [ -n "${halted}" ]; then
        hfile=${STATE}/crontab.halted.${stamp}
        printf '%s\n' "${halted}" > "${hfile}"
        merged=$(printf '%s\n' "${merged}" | awk -v hf="${hfile}" -v drop="${OSA_UPDATE_DROP_HALT:-0}" '
            BEGIN { while ((getline l < hf) > 0) { match(l, /^#HALT_[A-Za-z0-9_]+# /); p = substr(l, 1, RLENGTH)
                                                    r = substr(l, RLENGTH + 1); pre[r] = p; n++ } }
            ($0 in pre) { print pre[$0] $0; seen[$0] = 1; next }
            match($0, /^#HALT_[A-Za-z0-9_]+# /) && (substr($0, RLENGTH + 1) in pre) { seen[substr($0, RLENGTH + 1)] = 1 }
            { print }
            END { for (r in pre) if (!(r in seen)) { miss++; print "HALT-MISSING " pre[r] r > "/dev/stderr" }
                  exit (miss && drop != "1") ? 3 : 0 }' 2> "${hfile}.missing")
        rc=$?
        if [ ${rc} -ne 0 ]; then
            log "ERROR - the crontab has halted lines (#HALT_<tag>#) that ${NEW_CRONTAB} has in a changed form or not at all:"
            sed 's/^HALT-MISSING /    /' "${hfile}.missing" | while IFS= read -r l; do log "${l}"; done
            log "        crontab left as it is (keep the halt in the new file, or OSA_UPDATE_DROP_HALT=1 to merge anyway)"
            rm -f "${hfile}" "${hfile}.missing"
            return 1
        fi
        log "Kept the halt on $(printf '%s\n' "${merged}" | grep -cE '^#HALT_[A-Za-z0-9_]+# ') crontab line(s)"
        rm -f "${hfile}" "${hfile}.missing"
    fi
    if [ "$(printf '%s\n' "${current}" | other_jobs)" != "$(printf '%s\n' "${merged}" | other_jobs)" ]; then
        log "ERROR - merging ${NEW_CRONTAB} would change non-OSA crontab lines; crontab left as it is"
        return 1
    fi
    printf '%s\n' "${merged}" | ${CRONTAB} - || { log "ERROR - could not install the merged crontab"; return 1; }
    log "Merged ${NEW_CRONTAB} into the crontab (${how}; $(printf '%s\n' "${current}" | other_jobs | grep -c .) non-OSA"
    log "    job line(s) kept; the crontab before: ${STATE}/crontab.before_merge.${stamp})"
    [ "${outside}" -gt 0 ] && log "Resumed ${outside} OSA line(s) paused outside the OSA block (un-commented: ${STATE}/paused.outside)"
    return 0
}

resume_cron() {
    local current
    if [ -n "${NEW_CRONTAB}" ]; then
        merge_crontab || return 1
    elif current=$(${CRONTAB} -l 2>/dev/null) && printf '%s\n' "${current}" | grep -q "^${PAUSE_TAG}"; then
        printf '%s\n' "${current}" | sed "s/^${PAUSE_TAG}//" | ${CRONTAB} - || { log "ERROR - could not resume cron"; return 1; }
        log "Resumed cron (un-commented the paused OSA lines)"
    else
        log "No paused crontab lines found - cron left as it is"
    fi
    rm -f "${STATE}/paused" "${STATE}/paused.outside"
}

# ---------------------------------------------------------------------------------------------
# The guards: the no-switch windows and the flatten windows
# ---------------------------------------------------------------------------------------------
# news_night_flatten of each paper trading profile (production's and the cores') with news_overnight on (jq)
night_flatten_times() {
    command -v jq > /dev/null || return 0
    local f
    for f in "${OSA_DATA}"/trading/trade_settings_paper.json "${OSA_DATA}"/trading/*/trade_settings_paper.json \
             "${OSA_DATA}"/cores/*/trading/trade_settings_paper.json "${OSA_DATA}"/cores/*/trading/*/trade_settings_paper.json; do
        [ -f "${f}" ] || continue
        jq -r 'select(type == "object" and .news_overnight == true) | (.news_night_flatten // "03:40") | tostring' "${f}" 2> /dev/null
    done | sort -u | paste -sd' '
}

# The day's close (cpp/bin/osa_calendar show: "<day> HH:MM HH:MM"), in minutes; 960 (16:00) when it cannot be read
day_close_minute() {
    local c
    c=$("${REPO_REAL}/cpp/bin/osa_calendar" show "$1" 2>/dev/null | awk '{print $2}')
    [[ ${c} =~ ^[0-9]{2}:[0-9]{2}$ ]] && echo $(( 10#${c%:*} * 60 + 10#${c#*:} )) || echo 960
}
# market_calendar.h shift_minute: a time from 15:00 to 20:00 moves with an early close (15:55 -> 12:55, 19:50 -> 16:50
# and 20:00 -> 17:00 on a 13:00 close), as the trader manager moves its flattens (trader_manager.cpp Schedule::at)
shift_minute() {
    local m=$1 close=$2
    if [ ${close} -le 0 ] || [ ${close} -ge 960 ]; then echo ${m}
    elif [ ${m} -ge 900 ] && [ ${m} -le 1200 ]; then echo $(( m - (960 - close) ))
    elif [ ${m} -gt $(( close - 60 )) ] && [ ${m} -lt 900 ]; then echo $(( close - 60 ))
    else echo ${m}
    fi
}

window_guard() {
    local dow hh mm ss day now_s flatten_s end_s pause_s at night w wins hm close m e list item
    [ ${FORCE} -eq 0 ] || return 0
    read dow hh mm ss day <<< "${OSA_UPDATE_CLOCK:-$(date '+%u %H %M %S %F')}"
    [ ${dow} -le 5 ] || return 0
    # the no-switch windows of the day (cpp/bin/osa_calendar: they move with an early close), else the fixed ones
    # (a test clock without a date uses the fixed ones)
    wins=""
    [ -n "${day}" ] && wins=$("${REPO_REAL}/cpp/bin/osa_calendar" no-switch "${day}" 2>/dev/null)
    [ -n "${wins}" ] || wins=${NO_SWITCH_WINDOWS}
    hm=${hh}${mm}
    for w in ${wins}; do
        if [[ ! "${hm}" < "${w%-*}" ]] && [[ "${hm}" < "${w#*-}" ]]; then
            log "ERROR - it is ${hh}:${mm} ET, inside the no-switch window ${w:0:2}:${w:2:2}-${w:5:2}:${w:7:2} (no update at the"
            log "        opens, closes and flattens). Wait until it ends, or pass --force."
            exit 1
        fi
    done
    now_s=$(( 10#${hh} * 3600 + 10#${mm} * 60 + 10#${ss} ))
    pause_s=$(( WAIT + GRACE + 10 + 60 ))
    [ "${CMD}" = "update" ] && [ ${BUILD} -eq 1 ] && pause_s=$(( pause_s + 600 ))     # the build
    # "flatten:end" in minutes: the trader flattens (15:55 to 16:00, 19:50 to 20:00) and, on an early close day, the
    # same moved with the close (12:55 to 13:00, 16:50 to 17:00 on a 13:00 close: review prod-ops-stores 1); the fixed
    # ones are always kept, so a calendar that cannot be read never makes the guard weaker
    close=960
    [ -n "${day}" ] && close=$(day_close_minute "${day}")
    list=""
    for m in 955 1190; do
        e=$(( m == 955 ? m + 5 : 1200 ))
        list+=" ${m}:${e}"
        [ ${close} -lt 960 ] && list+=" $(shift_minute ${m} ${close}):$(shift_minute ${e} ${close})"
    done
    for at in $(night_flatten_times); do
        [[ ${at} =~ ^[0-9]{1,2}:[0-9]{2}$ ]] || continue
        list+=" night$(( 10#${at%:*} * 60 + 10#${at#*:} )):240"
    done
    for item in ${list}; do
        night=0
        if [ "${item#night}" != "${item}" ]; then night=1; item=${item#night}; fi
        flatten_s=$(( ${item%:*} * 60 )); end_s=$(( ${item#*:} * 60 ))
        at=$(printf '%02d:%02d' $(( ${item%:*} / 60 )) $(( ${item%:*} % 60 )))
        if [ ${now_s} -lt ${end_s} ] && { [ ${now_s} -ge $(( flatten_s - 5 * 60 )) ] ||
                                          [ $(( now_s + pause_s )) -ge ${flatten_s} ]; }; then
            log "ERROR - it is ${hh}:${mm} ET: with --wait ${WAIT} cron and the trader manager could still be stopped at the"
            log "        ${at} $([ ${night} -eq 1 ] && echo "overnight news trader's night flatten (to 04:00)" || echo "trader flatten")."
            log "        Wait until it is over, use a shorter --wait, or pass --force (then check the trader is flat)."
            exit 1
        fi
    done
}

# ---------------------------------------------------------------------------------------------
# Stopping and starting the jobs
# ---------------------------------------------------------------------------------------------
# SAFE TO ABORT: they rerun and write their outputs whole at the end; stopped at once (ABORT_GRACE between SIGINT and
# SIGTERM), recorded and restarted. Everything else MUST FINISH (the trader, uploads, archives, anything unknown).
SAFE_ABORT_JOBS="osa_sip_validate.sh osa_sip_screener.sh run_osa_sip_model.sh osa_patterns.sh osa_pattern_ingest.sh
                 osa_sip_session_scores.sh osa_outcome_labels.sh osa_sip_regression.sh osa_sip_night_list.sh
                 osa_news_learn.sh osa_sip_run osa_sip_validate osa_patterns_collect osa_pattern_study osa_news_learn_db
                 osa_regression_fit osa_sip_nextday osa_forecast_fit osa_tam_report osa_fam_report"
ABORT_GRACE=${OSA_UPDATE_ABORT_GRACE:-15}
# CRON OWNED: a cron ensure line starts these each minute under its flock (osa_objrepl_hub/hub.lock), and readiness
# (osa_ready check 16) reads that flock. stop still stops and records them; start leaves them to cron. 11/22/2026: the
# reboot's start re-launched osa_repl_hub bare a second before cron's flock line ran, so the hub ran with hub.lock free
# (readiness FAIL 16) and cron's line logged "in use by another process" every minute.
CRON_OWNED_JOBS=${OSA_UPDATE_CRON_OWNED:-"osa_repl_hub"}

job_class() {
    osa_script_index $1 || { echo finish; return; }
    case " $(echo ${SAFE_ABORT_JOBS}) " in
        *" $(basename -- "${MATCH}") "*) echo abort ;;
        *) echo finish ;;
    esac
}
job_age() { ps -o etimes= -p $1 2>/dev/null | tr -d ' '; }

# Record a job for the restart, then stop its whole tree: SIGINT, SIGTERM after GRACE seconds, SIGKILL after 10 more.
stop_job() {
    local root=$1 grace=$2 tree pid left cmd
    alive ${root} || return 1
    cmd=$(restart_command ${root}) || return 1
    printf '%s\t%s\t%s\n' "$(describe ${root})" "$(readlink /proc/${root}/cwd 2>/dev/null)" "${cmd}" >> "${STATE}/stopped.list"
    tree=$(job_tree ${root})
    log "Stopping pid ${root} ($(echo ${tree} | wc -w) process(es), up $(job_age ${root})s, $(job_class ${root})): $(describe ${root})"
    kill -INT ${tree} 2>/dev/null
    for (( left=grace; left > 0; left-- )); do any_alive ${tree} || break; sleep 1; done
    if any_alive ${tree}; then
        log "    still running after ${grace}s, sending SIGTERM"
        kill -TERM ${tree} 2>/dev/null
        for (( left=10; left > 0; left-- )); do any_alive ${tree} || break; sleep 1; done
    fi
    for pid in ${tree}; do
        alive ${pid} && { log "    pid ${pid} did not exit, sending SIGKILL"; kill -KILL ${pid} 2>/dev/null; }
    done
    return 0
}

stop_abortable() {
    local root keep=() n=0
    for root in "${JOB_ROOTS[@]}"; do
        if [ "$(job_class ${root})" = abort ]; then
            stop_job ${root} ${ABORT_GRACE} && n=$((n + 1))
        else
            keep+=(${root})
        fi
    done
    JOB_ROOTS=("${keep[@]}")
    ABORTED=$((ABORTED + n))
}

do_stop() {
    local root deadline stopped=0 next_note kind wrap args
    ABORTED=0
    window_guard
    if [ ${DRY_RUN} -eq 1 ]; then
        find_jobs
        log "DRY RUN - would comment out these crontab lines:"
        ${CRONTAB} -l 2>/dev/null | osa_cron_awk 'is_osa()' | sed 's/^/    /' | tee -a "${LOGFILE}"
        while IFS='|' read -r kind wrap args; do
            mgr_running "${wrap}" "${args}" && log "DRY RUN - the manager ${kind} is running: it would drain, then stop and be started again"
        done <<< "${MANAGERS}"
        find_manager_instances
        for root in "${MGR_ROOTS[@]}"; do
            log "DRY RUN - manager process pid ${root} (any still running after the managers' stop is stopped too): ${MGR_WHAT[$root]}"
        done
        [ -n "$(engine_running)" ] && log "DRY RUN - the core engine runs ($(engine_running | paste -sd' ')): it would be stopped and started again"
        if [ -x "${CORE_BIN}" ]; then
            local c on=""
            for c in $("${CORE_BIN}" devcores 2>/dev/null); do
                "${CORE_BIN}" managers status "${c}" 2>/dev/null | grep -q ': on$' && on="${on} ${c}"
            done
            [ -n "${on}" ] && log "DRY RUN - the dev cores whose managers are on would be stopped and started again:${on}"
        fi
        log "DRY RUN - running OSA jobs (must-finish: waited up to ${WAIT}s; safe-to-abort: stopped at once with"
        log "          ${ABORT_GRACE}s grace; both recorded for the restart):"
        for root in "${JOB_ROOTS[@]}"; do
            log "    pid ${root} ($(job_class ${root}), up $(job_age ${root})s): $(describe ${root})"
        done
        [ ${#JOB_ROOTS[@]} -eq 0 ] && log "    (none)"
        return 0
    fi
    mkdir -p "${STATE}" && chmod 700 "${STATE}" || return 1
    if [ -s "${STATE}/stopped.list" ] && [ ${FORCE} -eq 0 ]; then
        log "ERROR - a previous stop's jobs have not been restarted yet (${STATE}/stopped.list)."
        log "        Run 'osa_update.sh start' first, or pass --force to add to that list."
        return 1
    fi
    pause_cron || return 1
    managers_drain
    dev_cores_stop
    find_jobs
    stop_abortable
    if [ ${#JOB_ROOTS[@]} -gt 0 ] && [ ${WAIT} -gt 0 ]; then
        log "Waiting up to ${WAIT}s for ${#JOB_ROOTS[@]} must-finish OSA job(s) to finish:"
        for root in "${JOB_ROOTS[@]}"; do log "    pid ${root} (up $(job_age ${root})s): $(describe ${root})"; done
        deadline=$(( $(date +%s) + WAIT ))
        next_note=$(( $(date +%s) + 15 ))
        while [ ${#JOB_ROOTS[@]} -gt 0 ] && [ $(date +%s) -lt ${deadline} ]; do
            sleep 5
            find_jobs
            stop_abortable
            if [ ${#JOB_ROOTS[@]} -gt 0 ] && [ $(date +%s) -ge ${next_note} ]; then
                for root in "${JOB_ROOTS[@]}"; do
                    log "    still waiting on pid ${root} (up $(job_age ${root})s, $(( deadline - $(date +%s) ))s left): $(describe ${root})"
                done
                next_note=$(( $(date +%s) + 15 ))
            fi
        done
        [ ${#JOB_ROOTS[@]} -eq 0 ] && log "All must-finish OSA jobs finished on their own"
    fi
    if ls "${STATE}"/manager.*.stopped > /dev/null 2>&1; then
        managers_stop
    fi
    # any manager instance still running now is one its lock files did not name (it would keep running the old code
    # next to the one start launches): stopped with its children, before the jobs are listed (never one of them)
    if ! stop_manager_instances "still running after the managers' stop"; then
        log "WARNING - a manager instance could not be stopped (above): start refuses while it runs"
    fi
    find_jobs
    for root in "${JOB_ROOTS[@]}"; do
        stop_job ${root} ${GRACE} && stopped=$((stopped + 1))
    done
    [ -f "${STATE}/stopped.list" ] && chmod 600 "${STATE}/stopped.list"
    engine_stop
    log "Stopped ${stopped} must-finish and ${ABORTED} safe-to-abort OSA job(s); cron is paused. Recorded for restart: ${STATE}/stopped.list"
}

do_start() {
    local name cwd cmd restarted=0 out root
    # Resuming a stop (cron paused by it): every manager instance of this checkout was stopped, so one alive now is an
    # old one (11/23/2026: a news manager left from before the install kept polling next to the new one). It is
    # stopped; if it cannot be, start refuses before anything changes (cron stays paused, nothing started).
    if [ -f "${STATE}/paused" ]; then
        if ! stop_manager_instances "left from before the start (cron is still paused)"; then
            log "ERROR - an old manager instance is still running (above): not starting; cron stays paused. Stop it, then"
            log "        run 'osa_update.sh start' again"
            return 1
        fi
    else
        find_manager_instances
        for root in "${MGR_ROOTS[@]}"; do
            case "${MGR_WHAT[$root]}" in
                *"(replaced binary)"*) log "WARNING - manager pid ${root} runs a replaced binary (cron not paused by osa_update.sh, so it is left running): ${MGR_WHAT[$root]}" ;;
            esac
        done
    fi
    resume_cron || return 1
    managers_start
    dev_cores_start
    engine_start
    if [ ! -s "${STATE}/stopped.list" ]; then
        log "No stopped jobs recorded - nothing to restart"
        return 0
    fi
    if [ ${RESTART} -eq 0 ]; then
        log "--no-restart: not re-launching the recorded jobs:"
        sed 's/\t.*//; s/^/    /' "${STATE}/stopped.list" | tee -a "${LOGFILE}"
    else
        while IFS=$'\t' read -r name cwd cmd; do
            [ -n "${cmd}" ] || continue
            eval "set -- ${cmd}"
            case " $(echo ${CRON_OWNED_JOBS}) " in
                *" $(basename -- "$1") "*) log "Left to cron (its ensure line starts it under its flock): ${name}"; continue ;;
            esac
            out=${OSAlogs}/osa_update_restart_$(date +%Y%m%d_%H%M%S)_${restarted}.log
            eval "set -- ${cmd}"
            # setsid -f: its own session (not "&", which would make it ignore the SIGINT of the next update's stop)
            (
                cd "${cwd}" 2>/dev/null || cd "${HOME}"
                exec setsid -f "$@" > "${out}" 2>&1 < /dev/null
            )
            log "Restarted: ${name} (log ${out})"
            restarted=$((restarted + 1))
        done < "${STATE}/stopped.list"
    fi
    mv -f "${STATE}/stopped.list" "${STATE}/stopped.list.$(date +%Y%m%d_%H%M%S).done"
}

do_pull() {
    log "git pull --ff-only ${GIT_REMOTE} ${BRANCH} (${REMOTE}) in ${OSA_REPO} (was $(git -C "${OSA_REPO}" rev-parse --short HEAD))"
    if git -C "${OSA_REPO}" pull --ff-only "${GIT_REMOTE}" "${BRANCH}" 2>&1 | tee -a "${LOGFILE}"; [ ${PIPESTATUS[0]} -eq 0 ]; then
        log "    now at $(git -C "${OSA_REPO}" log -1 --format='%h %s')"
        return 0
    fi
    log "ERROR - git pull failed in ${OSA_REPO}; it is left on the old code"
    return 1
}

# The C++ build in a staging folder, then each changed binary in by cp X.new + mv (never over a running file)
do_build() {
    local stage=${STATE}/build bin_new=${STATE}/bin.new prev=${STATE}/bin.prev f n=0 jobs=${OSA_UPDATE_JOBS:-4}
    rm -rf "${bin_new}" && mkdir -p "${stage}" "${bin_new}" "${prev}" || return 1
    : > "${STATE}/installed.list"       # "<name>\t<had an old one: 1|0>" of this install (undo_install)
    log "Building the C++ (nice 10, ionice -c3, -j${jobs}) in ${stage}, binaries into ${bin_new}"
    if ! nice -n 10 cmake -S "${REPO_REAL}/cpp" -B "${stage}" -DCMAKE_BUILD_TYPE=Release -DOSA_BIN_DIR="${bin_new}" >> "${LOGFILE}" 2>&1 ||
       ! nice -n 10 ionice -c3 cmake --build "${stage}" -j "${jobs}" >> "${LOGFILE}" 2>&1; then
        log "ERROR - the C++ build failed (see ${LOGFILE}): no binary installed, the old ones stay"
        return 1
    fi
    for f in "${bin_new}"/*; do
        [ -f "${f}" ] && [ -x "${f}" ] || continue
        local name=$(basename -- "${f}") dst=${REPO_REAL}/cpp/bin/$(basename -- "${f}")
        cmp -s "${f}" "${dst}" && continue
        local had=0
        if [ -f "${dst}" ]; then
            cp -pf "${dst}" "${prev}/${name}" || { log "ERROR - could not keep the old ${name} in ${prev}"; return 1; }
            had=1
        fi
        cp -f "${f}" "${REPO_REAL}/cpp/bin/.${name}.new" && mv -f "${REPO_REAL}/cpp/bin/.${name}.new" "${dst}" || { rm -f "${REPO_REAL}/cpp/bin/.${name}.new"; log "ERROR - could not install ${name}"; return 1; }
        printf '%s\t%s\n' "${name}" "${had}" >> "${STATE}/installed.list"
        n=$((n + 1))
    done
    log "Installed ${n} changed binar$([ ${n} -eq 1 ] && echo y || echo ies) into cpp/bin (the old ones in ${prev})"
}

# After a failed build or install (review prod-ops-stores 5): put back the binaries this install already moved in
# (from bin.prev, cp .X.new + mv; a new one is removed) and the sources of before the pull, so the restart never runs
# new scripts on old binaries or the other way round. git reset --keep keeps any local change and refuses when one
# is in the way (then the error says so and the jobs still restart).
undo_install() {
    local old_head=$1 name had dst rc=0
    if [ -s "${STATE}/installed.list" ]; then
        while IFS=$'\t' read -r name had; do
            [ -n "${name}" ] || continue
            dst=${REPO_REAL}/cpp/bin/${name}
            if [ "${had}" = "1" ]; then
                cp -pf "${STATE}/bin.prev/${name}" "${REPO_REAL}/cpp/bin/.${name}.new" &&
                    mv -f "${REPO_REAL}/cpp/bin/.${name}.new" "${dst}" || { log "ERROR - could not put back the old ${name}"; rc=1; }
            else
                rm -f "${dst}"
            fi
        done < "${STATE}/installed.list"
        log "Put back the old binaries of this install: $(cut -f1 "${STATE}/installed.list" | paste -sd' ')"
        : > "${STATE}/installed.list"
    fi
    if [ -n "${old_head}" ] && [ "$(git -C "${OSA_REPO}" rev-parse HEAD 2>/dev/null)" != "${old_head}" ]; then
        if git -C "${OSA_REPO}" reset -q --keep "${old_head}" 2>&1 | tee -a "${LOGFILE}"; [ ${PIPESTATUS[0]} -eq 0 ]; then
            log "Sources put back to ${old_head:0:7} (the commit before the pull): the restart runs the old code"
        else
            log "ERROR - could not put the sources back to ${old_head:0:7}: the new scripts run with the old binaries; fix by hand"
            rc=1
        fi
    fi
    return ${rc}
}

manager_build() {
    local pid exe
    pid=$(cat "$1/manager.lock" 2> /dev/null)
    [[ "${pid}" =~ ^[0-9]+$ ]] && [ -d /proc/${pid} ] || return 0
    exe=$(readlink /proc/${pid}/exe 2> /dev/null)
    case "${exe}" in */cpp/bin/osa_*) echo " [C++]" ;; *) echo " [${exe##*/}]" ;; esac
}

do_status() {
    local root kind wrap args
    if [ -f "${STATE}/paused" ]; then
        echo "Cron: PAUSED since $(cat "${STATE}/paused") ($(${CRONTAB} -l 2>/dev/null | grep -c "^${PAUSE_TAG}") line(s))"
    else
        echo "Cron: not paused by osa_update.sh"
    fi
    while IFS='|' read -r kind wrap args; do
        if mgr_running "${wrap}" "${args}"; then
            echo "Manager ${kind}: running ($(basename -- "${wrap}") ${args} status for details)"
        elif [ -f "${STATE}/manager.${kind}.stopped" ]; then
            echo "Manager ${kind}: stopped by osa_update.sh, waiting for 'osa_update.sh start'"
        fi
    done <<< "${MANAGERS}"
    [ -s "${STATE}/cores.stopped" ] && echo "Dev cores stopped by osa_update.sh: $(sort -u "${STATE}/cores.stopped" | paste -sd' ')"
    if [ -f "${STATE}/engine.stopped" ]; then
        echo "Core engine: stopped by osa_update.sh ($(cat "${STATE}/engine.stopped")), waiting for 'osa_update.sh start'"
    elif [ -n "$(engine_running)" ]; then
        echo "Core engine: running ($(engine_running | paste -sd' '))"
    fi
    find_manager_instances
    for root in "${MGR_ROOTS[@]}"; do
        echo "Manager process pid ${root} (up $(ps -o etime= -p ${root} | tr -d ' ')): ${MGR_WHAT[$root]}"
    done
    find_jobs
    echo "Running OSA jobs: ${#JOB_ROOTS[@]}"
    for root in "${JOB_ROOTS[@]}"; do
        echo "    pid ${root} (up $(ps -o etime= -p ${root} | tr -d ' ')): $(describe ${root})"
    done
    if [ -s "${STATE}/stopped.list" ]; then
        echo "Stopped, waiting for 'osa_update.sh start':"
        sed 's/\t.*//; s/^/    /' "${STATE}/stopped.list"
    fi
}

log "OSA update helper (osa_prod): ${CMD} at $(date +"%m/%d/%Y %I:%M:%S %p %Z")"
case "${CMD}" in
    status)
        do_status
        ;;
    stop)
        do_stop || exit 1
        [ ${DRY_RUN} -eq 0 ] && log "Install the code now (cp X.new + mv for binaries), then run: $(basename -- "${SELF}") start"
        ;;
    start)
        do_start || exit 1
        ;;
    update)
        if [ ${DRY_RUN} -eq 1 ]; then
            do_stop
            log "DRY RUN - would pull --ff-only ${GIT_REMOTE} ${BRANCH} in ${OSA_REPO}$([ ${PULL} -eq 0 ] && echo ' (no: --no-pull)'),"
            log "          build the C++ in ${STATE}/build$([ ${BUILD} -eq 0 ] && echo ' (no: --no-build)') and install the changed binaries, then start"
            exit 0
        fi
        do_stop || exit 1
        RC=0
        OLD_HEAD=$(git -C "${OSA_REPO}" rev-parse HEAD 2>/dev/null)
        if [ ${PULL} -eq 1 ]; then
            do_pull || RC=1
        fi
        if [ ${RC} -eq 0 ] && [ ${BUILD} -eq 1 ]; then
            if ! do_build; then
                RC=1
                undo_install "$([ ${PULL} -eq 1 ] && echo "${OLD_HEAD}")"
            fi
        fi
        do_start || RC=1      # restart even after a failed pull or build, so the models keep running
        log "Update finished with exit code ${RC} (log ${LOGFILE})"
        exit ${RC}
        ;;
esac
exit 0
