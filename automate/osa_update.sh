#!/bin/bash
#
# OSA code update helper - stop the OSA jobs, install new code, restart what was stopped.
#
# Every OSA process (SIP, TAM, FAM, the SIP validator and quote poller, the archiver and the Webull
# trader) is a cron-launched, one-shot run. Pulling new code under a run that is half way through
# can mix old and new code, so this script:
#
#   1. PAUSES CRON: comments out every OSA crontab job line - inside the OSA block, or running
#      osa_public/automate/ or osa_public/cpp/bin/ (prefix
#      "#OSA_PAUSED# "), so no new run starts during the install. Other crontab lines (the OCA jobs of
#      open_crypto) are untouched, and a backup of the crontab is kept in the state folder.
#   2. DRAINS: waits up to --wait seconds for the running MUST-FINISH jobs (the trader's cycles and
#      flattens, uploads, anything unknown) to finish on their own, printing each with its age and the
#      time left every 15 s. A job that finishes by itself needs no restart. SAFE-TO-ABORT jobs
#      (SAFE_ABORT_JOBS: the validation, screener and model runs, patterns, ...: they rerun) are not
#      waited for: stopped at once with a 15 s grace, recorded and restarted at step 5.
#   3. STOPS what is still running after the wait: each job's whole process tree gets SIGINT (Python
#      unwinds and releases its run lock), then SIGTERM after --grace seconds, then SIGKILL.
#      The command line of every stopped job is RECORDED in the state folder.
#   4. INSTALLS the code (the "update" command): git pull --ff-only <remote> main in osa_public and
#      websites. With "stop" / "start" you install the code yourself in between.
#   5. RESUMES CRON (un-comments the paused lines, or merges --crontab FILE: the OSA block between
#      the "# >>> OSA crontab" / "# <<< OSA crontab" markers is replaced by FILE and every other line,
#      such as the OCA block of open_crypto, is kept; the lines step 1 paused outside the block, recorded in
#      $STATE/paused.outside, are un-commented too) and RESTARTS only the
#      recorded jobs, with the same arguments, in the background. The model jobs get the Finviz
#      token by sourcing automate/osa_keys.sh (the secrets database; environment only, never on the command line); the trader
#      sources its own ~/.config/osa/webull.env.
#
#   The CORE ENGINE (osa_core_engine.sh: feeder, bar store writer, one evaluator per core) is resident and
#   SAFE TO ABORT: after the jobs are stopped (cron paused, so its ensure line cannot restart it) it is stopped
#   with its own 'osa_core_engine.sh stop' (SIGTERM: an evaluator stops between tickers, the writer closes the
#   store after its batch; SIGKILL after 10 s) and recorded; step 5 runs 'osa_core_engine.sh ensure'.
#
#   The SIP process manager (osa_sip_manager.sh, which starts the SIP runs instead of cron) is not a
#   job itself: at step 1 it is told to DRAIN (start no new run), its current run drains like any
#   job at step 2, and before step 3 the manager is stopped (stopping its run, if still going, so it
#   is never recorded as a cron job). At step 5 the manager is started again and plans its own runs.
#
# USAGE
#   osa_update.sh update [options]   stop, git pull both repos, restart (the one-shot path)
#   osa_update.sh stop   [options]   pause cron and stop the running jobs, then install by hand
#   osa_update.sh start  [options]   resume cron and restart the jobs the last stop recorded
#   osa_update.sh status             paused or not, running OSA jobs, jobs waiting for a restart
#   osa_update.sh core-update --core NAME [--mode virtual|paper] [--pull --remote REMOTE|github] [--wait SEC]
#                                    HOT UPDATE of one dev core: restart only its managers (and pull first
#                                    with --pull, only when every changed file is that core's own); main
#                                    paper and the other cores keep running untouched (see CORE UPDATE)
#
# OPTIONS
#   --wait SEC        stop/update: seconds to let running jobs finish first (default 300, 0 = stop now)
#   --grace SEC       stop/update: seconds between SIGINT and SIGTERM (default 30)
#   --crontab FILE    start/update: merge FILE in as the OSA crontab block instead of un-pausing the
#                     old one (the OCA lines are kept), e.g.
#                     --crontab ~/git/osa_public/automate/osa_models_prod2.crontab
#   --remote REMOTE|github
#                     update: pull from your git server (the git remote named REMOTE, e.g. "server") or GitHub (remote
#                     "origin"). Asked for when not given; with no terminal to ask on, update stops
#                     with exit code 64. The remote is checked before any job is stopped.
#   --no-pull         update: skip the git pull (same as stop + start)
#   --no-restart      start/update: resume cron only, do not re-launch the stopped jobs (or the SIP
#                     manager - its cron "ensure" process check then starts it within a minute)
#   --dry-run         stop/update: show what would be paused and stopped, change nothing
#   --force           run when cron could be paused at the trader's 15:55 or 19:55 flatten (from
#                     5 minutes before, or earlier when --wait would reach it), or at the overnight
#                     news trader's night flatten (news_night_flatten, 03:40, to 4:00, when a paper
#                     profile has news_overnight on), or stop again while paused
#   -h, --help        this help
#
# ENVIRONMENT
#   OSA_PUBLIC_REPO   (default ~/git/osa_public)   WEBSITES_REPO (default ~/git/websites)
#   OSA_PRODUCTION_REPO (default ~/git/osa_public): "update" refuses an OSA_PUBLIC_REPO that is not it
#                     (the crontab runs it) unless OSA_UPDATE_ANY_REPO=1
#   OSA_UPDATE_BRANCH (default main)               FINVIZ_AUTH   (default automate/osa_keys.sh: the keys from the EPDB)
#   OSA_UPDATE_STATE  (default $OSAvar/osa_update) where the crontab backup and stopped jobs are kept
#
# EXAMPLES
#   osa_update.sh update --remote server --crontab ~/git/osa_public/automate/osa_models_prod2.crontab
#   osa_update.sh stop --wait 0 ; (install / test by hand) ; osa_update.sh start
#
# CORE UPDATE (core-update; docs/automation/osa_hot_update.md)
#   1. Refuses the production core (public / main paper: a full stop / start is still needed), a full
#      update in progress (cron paused or jobs recorded), and a core that is off (managers.off).
#   2. --pull: fetch, list the files the fast-forward would change and classify each with the code table
#      (python/osa_sip/osa_sip/hot_reload.py CODE_TABLE: core-only, inert, else shared). Any shared file:
#      refused, with the files, and a full osa_update.sh stop / pull / start is needed. Core-only: the new
#      code is extracted to a temp folder and must compile, import (broker/trader.py imports every core's
#      module) and load every core's trading profile before anything is paused.
#   3. PAUSES ONLY THAT CORE: its managers.off (so production's managers do not start it again), its own
#      crontab lines (--core NAME / OSA_CORE=NAME, prefix "#OSA_PAUSED_CORE_NAME# ", if any), and a
#      drain to its SIP and trader managers. Waits up to --wait seconds for its in-flight trader run (its
#      trader lock, its trader manager's child) and SIP run; a trader run still going at the timeout
#      aborts the update (the core is resumed as it was); a SIP run is stopped (it runs again on the next
#      snapshot).
#   4. Stops the core's managers (osa_core.sh managers stop NAME), then any process still running for
#      that core (--core NAME or OSA_CORE=NAME, SIGINT / SIGTERM / SIGKILL) - never another core's.
#      The core's engine evaluator (osa_core_eval --core NAME, when NAME is in the engine's cores.txt) is
#      paused at step 3 (its eval.off: the shared cron ensure line leaves it alone), stopped here and
#      started again at step 6; the shared feeder, bar store writer and ensure line keep running.
#   5. --pull: git merge --ff-only of exactly the commit that was classified.
#   6. Removes managers.off, un-pauses its crontab lines, osa_core.sh managers ensure NAME, and waits up
#      to --verify-wait seconds for the first trader run after the restart: rc 0 is a pass.
#   What is per run (new code and settings at the next run, no restart) and what is long-running (needs
#   this or a full restart): python3 -m osa_sip.hot_reload table, or osa_param_check.sh.
#   --mode MODE        the core's trader manager (default: the core's run_mode, virtual)
#   --pull             pull first (only core-only changes); --remote as for update (asked when not given)
#   --wait SEC         seconds to let the in-flight cycle finish (default 300)
#   --verify-wait SEC  seconds to wait for the first run after the restart (default 420; 0 = do not wait)
#   --dry-run          show the classification and the plan, change nothing
#   Exit codes: 0 done (first run rc 0), 1 refused or failed, 2 restarted but no run to verify in
#   --verify-wait (e.g. outside 4:00-19:50), 64 bad options.
#
# Exit codes: 0 done, 1 error (for update: the pull failed, the jobs were still restarted on the
# old code), 64 bad options.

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

WEBSITES_REPO=${WEBSITES_REPO:-${HOME}/git/websites}
BRANCH=${OSA_UPDATE_BRANCH:-main}
FINVIZ_AUTH=${FINVIZ_AUTH:-${OSA_PUBLIC_REPO:-${HOME}/git/osa_public}/automate/osa_keys.sh}
STATE=${OSA_UPDATE_STATE:-${OSAvar}/osa_update}
PAUSE_TAG='#OSA_PAUSED# '
BLOCK_START='# >>> OSA crontab'
BLOCK_END='# <<< OSA crontab'

usage() { sed -n '2,/^# old code), 64/s/^# \{0,1\}//p' "${OSA_UPDATE_SELF:-$0}"; }

CMD=$1
case "${CMD}" in
    update|stop|start|status|core-update) shift ;;
    -h|--help|help) usage; exit 0 ;;
    *) echo "ERROR - give a command: update, stop, start or status (see --help)"; exit 64 ;;
esac

WAIT=300
GRACE=30
NEW_CRONTAB=""
REMOTE=""
PULL=1
RESTART=1
DRY_RUN=0
FORCE=0
CU_CORE=""
CU_MODE=""
CU_PULL=0
VERIFY_WAIT=420
while [ $# -gt 0 ]; do
    case "$1" in
        --wait) WAIT=$2; shift 2 ;;
        --grace) GRACE=$2; shift 2 ;;
        --crontab) NEW_CRONTAB=$2; shift 2 ;;
        --remote) REMOTE=$2; shift 2 ;;
        --no-pull) PULL=0; shift ;;
        --no-restart) RESTART=0; shift ;;
        --dry-run) DRY_RUN=1; shift ;;
        --force) FORCE=1; shift ;;
        --core) CU_CORE=$2; shift 2 ;;
        --mode) CU_MODE=$2; shift 2 ;;
        --pull) CU_PULL=1; shift ;;
        --verify-wait) VERIFY_WAIT=$2; shift 2 ;;
        -h|--help) usage; exit 0 ;;
        *) echo "ERROR - unknown option: $1 (see --help)"; exit 64 ;;
    esac
done
if ! [[ "${WAIT}" =~ ^[0-9]+$ && "${GRACE}" =~ ^[0-9]+$ && "${VERIFY_WAIT}" =~ ^[0-9]+$ ]]; then
    echo "ERROR - --wait, --grace and --verify-wait take whole seconds"
    exit 64
fi
if [ "${CMD}" = "core-update" ]; then
    if [ -z "${CU_CORE}" ]; then
        echo "ERROR - core-update needs --core NAME"
        exit 64
    fi
    if ! [[ "${CU_CORE}" =~ ^[a-z][a-z0-9_]{0,31}$ ]]; then
        echo "ERROR - not a core name: ${CU_CORE}"
        exit 64
    fi
    case "${CU_MODE}" in ''|virtual|paper) ;; *) echo "ERROR - --mode takes virtual or paper"; exit 64 ;; esac
    PULL=${CU_PULL}
elif [ -n "${CU_CORE}${CU_MODE}" ] || [ ${CU_PULL} -eq 1 ]; then
    echo "ERROR - --core, --mode and --pull are core-update options"
    exit 64
fi
if [ -n "${NEW_CRONTAB}" ] && [ ! -f "${NEW_CRONTAB}" ]; then
    echo "ERROR - no such crontab file: ${NEW_CRONTAB}"
    exit 64
fi
if [ -n "${NEW_CRONTAB}" ]; then
    NEW_CRONTAB=$(realpath "${NEW_CRONTAB}")
fi

# The production checkout: the crontab runs ~/git/osa_public (OSA_PRODUCTION_REPO), so an update from any other
# tree (an OSA_PUBLIC_REPO left exported to a worktree or a test clone) would pull and restart the wrong code and
# merge an old crontab. "update" refuses it before anything is stopped (OSA_UPDATE_ANY_REPO=1 to do it anyway);
# every other command warns.
PROD_REPO=${OSA_PRODUCTION_REPO:-${HOME}/git/osa_public}
if [ "$(realpath -m "${OSA_PUBLIC_REPO}")" != "$(realpath -m "${PROD_REPO}")" ]; then
    echo "WARNING - OSA_PUBLIC_REPO=${OSA_PUBLIC_REPO} is not the production checkout ${PROD_REPO}"
    echo "          (the crontab runs ${PROD_REPO}). Run 'unset OSA_PUBLIC_REPO' to update production."
    if { [ "${CMD}" = "update" ] || [ "${CMD}" = "core-update" ]; } && [ ${DRY_RUN} -eq 0 ] \
            && [ "${OSA_UPDATE_ANY_REPO:-0}" != "1" ]; then
        echo "ERROR - not updating another tree than the production checkout; nothing was stopped"
        echo "        (set OSA_UPDATE_ANY_REPO=1 to update ${OSA_PUBLIC_REPO} on purpose)"
        exit 64
    fi
fi

# A git checkout: a clone (.git folder) or a worktree (.git file); git itself decides
is_checkout() {
    git -C "$1" rev-parse --is-inside-work-tree > /dev/null 2>&1
}

# Where "update" pulls from: your git server (the remote named by --remote) or GitHub (remote "origin"). Settled before any job is
# stopped, so a wrong or unreachable remote changes nothing.
GIT_REMOTE=""
if { [ "${CMD}" = "update" ] || [ "${CMD}" = "core-update" ]; } && [ ${PULL} -eq 1 ] \
        && { [ ${DRY_RUN} -eq 0 ] || [ "${CMD}" = "core-update" ]; }; then
    if [ -z "${REMOTE}" ]; then
        if [ ! -t 0 ]; then
            echo "ERROR - give --remote REMOTE (your git server's remote name) or --remote github (no terminal to ask on)"
            exit 64
        fi
        read -r -p "Pull the new code from which git remote (your git server's remote name, or github)? " REMOTE || exit 64
    fi
    case "${REMOTE,,}" in
        github) REMOTE=github; GIT_REMOTE=origin ;;
        ''|-*|*[!a-z0-9._-]*) echo "ERROR - --remote takes a git remote name or github, not: ${REMOTE}"; exit 64 ;;
        *) GIT_REMOTE=${REMOTE} ;;   # your git server's remote (checked below: every repo must have it)
    esac
    for repo in "${OSA_PUBLIC_REPO}" $( [ "${CMD}" = "update" ] && echo "${WEBSITES_REPO}" ); do
        is_checkout "${repo}" || continue
        if ! git -C "${repo}" remote get-url "${GIT_REMOTE}" > /dev/null 2>&1; then
            echo "ERROR - ${repo} has no git remote \"${GIT_REMOTE}\" for --remote ${REMOTE}"
            exit 64
        fi
        if ! timeout 60 git -C "${repo}" ls-remote --exit-code --heads "${GIT_REMOTE}" "${BRANCH}" > /dev/null 2>&1; then
            echo "ERROR - cannot reach branch ${BRANCH} on ${REMOTE} (remote \"${GIT_REMOTE}\") from ${repo}; nothing was stopped"
            exit 1
        fi
    done
fi

# "update" pulls this very file. Bash reads a script as it runs, so run from a private copy.
if [ "${CMD}" = "update" ] && [ -z "${OSA_UPDATE_SELF}" ] && [ ${DRY_RUN} -eq 0 ]; then
    mkdir -p "${STATE}" && chmod 700 "${STATE}" || exit 1
    cp -f "$0" "${STATE}/osa_update.running.sh" || exit 1
    export OSA_UPDATE_SELF=$(realpath "$0")
    exec bash "${STATE}/osa_update.running.sh" "${CMD}" \
         --wait "${WAIT}" --grace "${GRACE}" ${NEW_CRONTAB:+--crontab "${NEW_CRONTAB}"} ${REMOTE:+--remote "${REMOTE}"} \
         $( [ ${PULL} -eq 0 ] && echo --no-pull ) $( [ ${RESTART} -eq 0 ] && echo --no-restart ) \
         $( [ ${FORCE} -eq 1 ] && echo --force )
fi
SELF=$(realpath "${OSA_UPDATE_SELF:-$0}")
REPO_REAL=$(realpath -m "${OSA_PUBLIC_REPO}")

mkdir -p "${OSAlogs}" 2>/dev/null
LOGFILE=${OSAlogs}/osa_update_$(date +%Y%m%d_%H%M%S).log
log() { echo "$*" | tee -a "${LOGFILE}"; }

# ---------------------------------------------------------------------------------------------
# Finding the OSA jobs
# ---------------------------------------------------------------------------------------------
# A process is an OSA job when bash/sh/python is running a file under osa_public/automate/*.sh or
# osa_public/python/**/*.py (so an editor or a "cd" in the repo is not one). A job's ROOT is the
# outermost such process; its children (the analyzer, tee, rsync, ...) go with it. OCA jobs run from
# open_crypto/, so they are never matched, stopped or restarted here.

declare -A PARENT
load_ps() {
    PARENT=()
    local pid ppid
    while read -r pid ppid; do
        PARENT[$pid]=$ppid
    done < <(ps -eo pid=,ppid=)
}

# Succeeds when the pid is an OSA job: sets ARGV to its argv, IDX to the index of the OSA script
# in it and MATCH to the script's full path.
osa_script_index() {
    local pid=$1 i a cwd exe
    [ -r /proc/${pid}/cmdline ] || return 1
    mapfile -d '' -t ARGV < /proc/${pid}/cmdline 2>/dev/null || return 1
    [ ${#ARGV[@]} -gt 0 ] || return 1
    exe=$(basename -- "${ARGV[0]}")
    case "${exe}" in
        bash|sh|dash|python|python3|python3.*|*.sh|*.py) ;;
        *) return 1 ;;
    esac
    cwd=$(readlink /proc/${pid}/cwd 2>/dev/null)
    for i in 0 1 2; do
        a=${ARGV[$i]}
        [ -n "${a}" ] || continue
        case "${a}" in -*) continue ;; esac
        [[ "${a}" == /* ]] || a="${cwd}/${a}"
        a=$(realpath -m -- "${a}")
        case "${a}" in
            "${REPO_REAL}"/automate/*.sh|"${REPO_REAL}"/python/*.py)
                [ "${a}" = "${SELF}" ] && return 1
                # The SIP manager is handled on its own (manager_* below); its runs are jobs
                case "${a}" in */osa_sip_manager.py|*/osa_sip_manager.sh) return 1 ;; esac
                # So are the trader managers (each command they start is waited for like a job)
                case "${a}" in */osa_sip_trader_manager.py|*/osa_trader_manager.sh|*/osa_sip_trader_manager.sh) return 1 ;; esac
                # And the regression managers (their fits are waited for like jobs)
                case "${a}" in */osa_sip_regression_manager.py|*/osa_sip_regression_manager.sh) return 1 ;; esac
                # And the news manager (its polls are threads inside it)
                case "${a}" in */osa_news_manager.py|*/osa_news_manager.sh) return 1 ;; esac
                # And the TAM / FAM hold managers (their runs and hold trader passes are waited for like jobs)
                case "${a}" in */osa_hold_manager.sh|*/osa_hold/manager.py) return 1 ;; esac
                # And the C++ news manager's Python children (its hot list worker and yfinance polls end with it)
                case "${a}" in */osa_news/osa_news/cpp_worker.py|*/osa_news/osa_news/cpp_child.py) return 1 ;; esac
                # The core engine's evaluator launcher (it execs python -m osa_sip.osa_core_eval): a resident daemon,
                # stopped by engine_stop, never a job
                case "${a}" in */automate/osa_core_eval.sh) return 1 ;; esac
                # The trader manager's persistent fast pass worker belongs to it: it ends with the manager
                case "${a}" in */osa_trader.sh|*/osa_sip_trader.sh|*/osa_sip_trader.py)
                    [ "${ARGV[$((i + 1))]}" == "fast-worker" ] && return 1 ;;
                esac
                MATCH=${a}
                IDX=${i}
                return 0 ;;
        esac
    done
    return 1
}

# Sets JOB_ROOTS to the root pids of the running OSA jobs.
# This run's own ancestors are never jobs (12/02/2026, DEV twin of osa_prod d3bfd19: a deploy that ran osa_update.sh
# update was found as a job, stopped and recorded for a restart, so the deploy killed itself and left OSA stopped).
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

# One line describing a job: the script name and its arguments.
describe() {
    osa_script_index $1 || { echo "(pid $1 gone)"; return; }
    echo "$(basename -- "${MATCH}") ${ARGV[*]:$((IDX + 1))}"
}

# The command that restarts a job, shell quoted. A wrapper script that exec'd its Python program
# (trader, quote poller) is restarted through the wrapper, so it sets its environment up again.
restart_command() {
    local script
    osa_script_index $1 || return 1
    script=${MATCH}
    case "$(basename -- "${script}")" in
        osa_sip_trader.py) script=${REPO_REAL}/automate/osa_trader.sh ;;
        osa_sip_quote_poller.py) script=${REPO_REAL}/automate/osa_sip_quote_poller.sh ;;
        *.py) printf '%q ' "${ARGV[@]}"; return 0 ;;     # a Python program started by hand
    esac
    printf '%q ' "${script}" "${ARGV[@]:$((IDX + 1))}"
}

alive() { kill -0 "$1" 2>/dev/null; }

# Succeeds while any of the given pids is still running.
any_alive() {
    local pid
    for pid in "$@"; do alive ${pid} && return 0; done
    return 1
}

# ---------------------------------------------------------------------------------------------
# The SIP process manager
# ---------------------------------------------------------------------------------------------
SIP_MANAGER=${REPO_REAL}/automate/osa_sip_manager.sh

# Succeeds while the manager is running ("status" exits 0 only then).
manager_running() {
    [ -x "${SIP_MANAGER}" ] && "${SIP_MANAGER}" status > /dev/null 2>&1
}

# Step 1: no new SIP runs. The run in progress drains with the other jobs.
manager_drain() {
    manager_running || return 0
    date > "${STATE}/manager.stopped"
    "${SIP_MANAGER}" drain >> "${LOGFILE}" 2>&1
    log "SIP manager: draining (no new runs); its current run is waited for like the other jobs"
}

# Before the stop step: stop the manager, and its run if one is still going (so the run is not
# recorded and restarted as a stand-alone job - the restarted manager plans its own runs).
manager_stop() {
    [ -f "${STATE}/manager.stopped" ] || return 0
    manager_running || return 0
    log "Stopping the SIP manager"
    "${SIP_MANAGER}" stop --wait 0 2>&1 | tee -a "${LOGFILE}"
}

# The dev cores' managers (cores/registry.json) are stopped first, their runs with them, so none is recorded
# and restarted as a stand-alone job. Nothing starts them here: the production SIP manager and paper trader
# manager start every dev core's managers again within a minute of their own start (manager.DevCores).
CORE_TOOL=${REPO_REAL}/automate/osa_core.sh
dev_cores_stop() {
    [ -x "${CORE_TOOL}" ] || return 0
    local cores
    cores=$("${CORE_TOOL}" devcores 2>/dev/null)
    [ -n "${cores}" ] || return 0
    log "Stopping the dev cores' managers: $(echo ${cores})"
    "${CORE_TOOL}" managers stop --all --update 2>&1 | tee -a "${LOGFILE}"
}

# The DRCM node gate (the same check that starts the managers' cron 'ensure' lines): on a node it refuses
# (this node in DRCM standby, a failback copy pending, the backup while the primary is alive) the SIP and
# trader managers are not started here either; their cron 'ensure' lines start them once it allows.
# No gate script = allowed (the behavior before the gate).
node_gate_allows() {
    local gate=${DRTRADE_GATE:-${REPO_REAL}/automate/drtrade_node_gate.sh}
    [ -x "${gate}" ] || return 0
    timeout 30 "${gate}" "$1" < /dev/null > /dev/null 2>&1
}

manager_start() {
    [ -f "${STATE}/manager.stopped" ] || return 0
    if [ ${RESTART} -eq 0 ]; then
        log "--no-restart: not starting the SIP manager (its cron 'ensure' process check starts it within a minute)"
    elif ! node_gate_allows osa_sip_manager.sh; then
        log "Node gate refused: not starting the SIP manager on this node (its cron 'ensure' line starts it once the gate allows)"
    else
        (
            [ -f "${FINVIZ_AUTH}" ] && . "${FINVIZ_AUTH}"
            "${SIP_MANAGER}" start
        ) 2>&1 | tee -a "${LOGFILE}"
    fi
    rm -f "${STATE}/manager.stopped"
}

# ---------------------------------------------------------------------------------------------
# The SIP trader process managers (one per account: paper, live)
# ---------------------------------------------------------------------------------------------
TRADER_MANAGER=${REPO_REAL}/automate/osa_trader_manager.sh
TRADER_MODES="paper live"

trader_manager_running() {
    [ -x "${TRADER_MANAGER}" ] && "${TRADER_MANAGER}" --mode "$1" status > /dev/null 2>&1
}

# Step 1, with the SIP manager: start no new trader commands; the one running is waited for as a job.
trader_managers_drain() {
    local mode
    for mode in ${TRADER_MODES}; do
        trader_manager_running ${mode} || continue
        date > "${STATE}/trader_manager.${mode}.stopped"
        "${TRADER_MANAGER}" --mode ${mode} drain >> "${LOGFILE}" 2>&1
        log "SIP trader manager (${mode}): draining (no new trader commands)"
    done
}

trader_managers_stop() {
    local mode
    for mode in ${TRADER_MODES}; do
        [ -f "${STATE}/trader_manager.${mode}.stopped" ] || continue
        trader_manager_running ${mode} || continue
        log "Stopping the SIP trader manager (${mode})"
        "${TRADER_MANAGER}" --mode ${mode} stop --wait 60 2>&1 | tee -a "${LOGFILE}"
    done
}

trader_managers_start() {
    local mode
    for mode in ${TRADER_MODES}; do
        [ -f "${STATE}/trader_manager.${mode}.stopped" ] || continue
        if [ ${RESTART} -eq 0 ]; then
            log "--no-restart: not starting the SIP trader manager (${mode}) (its cron 'ensure' line starts it)"
        elif ! node_gate_allows osa_trader_manager.sh; then
            log "Node gate refused: not starting the SIP trader manager (${mode}) on this node (its cron 'ensure' line starts it once the gate allows)"
        else
            "${TRADER_MANAGER}" --mode ${mode} start 2>&1 | tee -a "${LOGFILE}"
        fi
        rm -f "${STATE}/trader_manager.${mode}.stopped"
    done
}

# The regression process managers (one per model: sip, sip_trader)
# ---------------------------------------------------------------------------------------------
REGRESSION_MANAGER=${REPO_REAL}/automate/osa_sip_regression_manager.sh
REGRESSION_MODELS="sip sip_trader"

regression_manager_running() {
    [ -x "${REGRESSION_MANAGER}" ] && "${REGRESSION_MANAGER}" --model "$1" status > /dev/null 2>&1
}

regression_managers_drain() {
    local model
    for model in ${REGRESSION_MODELS}; do
        regression_manager_running ${model} || continue
        date > "${STATE}/regression_manager.${model}.stopped"
        "${REGRESSION_MANAGER}" --model ${model} drain >> "${LOGFILE}" 2>&1
        log "Regression manager (${model}): draining (no new fits)"
    done
}

regression_managers_stop() {
    local model
    for model in ${REGRESSION_MODELS}; do
        [ -f "${STATE}/regression_manager.${model}.stopped" ] || continue
        regression_manager_running ${model} || continue
        log "Stopping the regression manager (${model})"
        "${REGRESSION_MANAGER}" --model ${model} stop --wait 60 2>&1 | tee -a "${LOGFILE}"
    done
}

regression_managers_start() {
    local model
    for model in ${REGRESSION_MODELS}; do
        [ -f "${STATE}/regression_manager.${model}.stopped" ] || continue
        if [ ${RESTART} -eq 0 ]; then
            log "--no-restart: not starting the regression manager (${model}) (its cron 'ensure' line starts it)"
        else
            "${REGRESSION_MANAGER}" --model ${model} start 2>&1 | tee -a "${LOGFILE}"
        fi
        rm -f "${STATE}/regression_manager.${model}.stopped"
    done
}

# The TAM / FAM hold process managers (automate/osa_hold_manager.sh, one per model; every core of its cores list)
# ---------------------------------------------------------------------------------------------
HOLD_MANAGER=${REPO_REAL}/automate/osa_hold_manager.sh
HOLD_MODELS="tam fam"

hold_manager_running() {
    [ -x "${HOLD_MANAGER}" ] && "${HOLD_MANAGER}" --model "$1" status > /dev/null 2>&1
}

# Step 1: no new model runs, hold trader passes or agent points; the one running is waited for as a job
hold_managers_drain() {
    local model
    for model in ${HOLD_MODELS}; do
        hold_manager_running ${model} || continue
        date > "${STATE}/hold_manager.${model}.stopped"
        "${HOLD_MANAGER}" --model ${model} drain >> "${LOGFILE}" 2>&1
        log "Hold manager (${model}): draining (no new runs or hold trader passes)"
    done
}

hold_managers_stop() {
    local model
    for model in ${HOLD_MODELS}; do
        [ -f "${STATE}/hold_manager.${model}.stopped" ] || continue
        hold_manager_running ${model} || continue
        log "Stopping the hold manager (${model})"
        "${HOLD_MANAGER}" --model ${model} stop --wait 60 2>&1 | tee -a "${LOGFILE}"
    done
}

hold_managers_start() {
    local model
    for model in ${HOLD_MODELS}; do
        [ -f "${STATE}/hold_manager.${model}.stopped" ] || continue
        if [ ${RESTART} -eq 0 ]; then
            log "--no-restart: not starting the hold manager (${model}) (its cron 'ensure' line starts it)"
        elif ! node_gate_allows osa_hold_manager.sh; then
            log "Node gate refused: not starting the hold manager (${model}) on this node"
        else
            "${HOLD_MANAGER}" --model ${model} start 2>&1 | tee -a "${LOGFILE}"
        fi
        rm -f "${STATE}/hold_manager.${model}.stopped"
    done
}

# The news process manager (automate/osa_news_manager.sh)
# ---------------------------------------------------------------------------------------------
NEWS_MANAGER=${REPO_REAL}/automate/osa_news_manager.sh

news_manager_running() {
    [ -x "${NEWS_MANAGER}" ] && "${NEWS_MANAGER}" status > /dev/null 2>&1
}

news_manager_drain() {
    news_manager_running || return 0
    date > "${STATE}/news_manager.stopped"
    "${NEWS_MANAGER}" drain >> "${LOGFILE}" 2>&1
    log "News manager: draining (no new polls)"
}

news_manager_stop() {
    [ -f "${STATE}/news_manager.stopped" ] || return 0
    news_manager_running || return 0
    log "Stopping the news manager"
    "${NEWS_MANAGER}" stop --wait 60 2>&1 | tee -a "${LOGFILE}"
}

news_manager_start() {
    [ -f "${STATE}/news_manager.stopped" ] || return 0
    if [ ${RESTART} -eq 0 ]; then
        log "--no-restart: not starting the news manager (its cron 'ensure' line starts it)"
    elif ! node_gate_allows osa_news_manager.sh; then
        log "Node gate refused: not starting the news manager on this node (its cron 'ensure' line starts it once the gate allows)"
    else
        "${NEWS_MANAGER}" start 2>&1 | tee -a "${LOGFILE}"
    fi
    rm -f "${STATE}/news_manager.stopped"
}

# ---------------------------------------------------------------------------------------------
# Every running instance of this checkout's managers, whatever their lock files say
# ---------------------------------------------------------------------------------------------
# The wrappers' status / stop find a manager by its state folder's lock files only, so an instance those files do not
# name is neither drained nor stopped: it keeps running the old code next to the one start launches (11/23/2026, the
# osa_prod twin: an old news manager supervisor + manager + its hot list worker kept polling beside the new one, and
# stop took the worker for a job: stopped, recorded and restarted bare). A process is an instance when its argv[0..2]
# names one of MANAGER_SCRIPTS of this checkout, or it is "python -m osa_hold.manager" with this checkout's
# python/osa_hold first on its PYTHONPATH (automate/osa_hold_manager.sh).
MANAGER_SCRIPTS="python/osa_sip/osa_sip_manager.py python/osa_sip/osa_sip_trader_manager.py
                 python/osa_sip/osa_sip_regression_manager.py python/osa_news/osa_news_manager.py"
STRAY_GRACE=${OSA_UPDATE_STRAY_GRACE:-30}
manager_instance() {     # manager_instance PID: prints which manager it is
    local pid=$1 i a cwd n pp
    local -a av
    [ -r /proc/${pid}/cmdline ] || return 1
    mapfile -d '' -t av < /proc/${pid}/cmdline 2>/dev/null || return 1
    [ ${#av[@]} -gt 0 ] || return 1
    case "$(basename -- "${av[0]}")" in python|python3|python3.*) ;; *) return 1 ;; esac
    cwd=$(readlink /proc/${pid}/cwd 2>/dev/null)
    for i in 1 2; do
        a=${av[$i]}
        [ -n "${a}" ] || continue
        if [ "${a}" = "-m" ] && [ "${av[$((i + 1))]}" = "osa_hold.manager" ]; then
            pp=$(tr '\0' '\n' < /proc/${pid}/environ 2>/dev/null | sed -n 's/^PYTHONPATH=//p' | cut -d: -f1)
            [ -n "${pp}" ] && [ "$(realpath -m -- "${pp}")" = "${REPO_REAL}/python/osa_hold" ] && { echo "osa_hold.manager"; return 0; }
            return 1
        fi
        case "${a}" in -*) continue ;; esac
        [[ "${a}" == /* ]] || a="${cwd}/${a}"
        a=$(realpath -m -- "${a}")
        for n in ${MANAGER_SCRIPTS}; do
            [ "${a}" = "${REPO_REAL}/${n}" ] && { basename -- "${n}"; return 0; }
        done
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

# ---------------------------------------------------------------------------------------------
# The core engine (automate/osa_core_engine.sh; docs/automation/osa_core_engine.md)
# ---------------------------------------------------------------------------------------------
# Resident daemons, not jobs: the feeder (python -m osa_sip.market_feed), the bar store writer (cpp/bin/osa_market
# --follow) and one evaluator per core (python -m osa_sip.osa_core_eval --core X --follow), kept running by the cron 'ensure' line of
# the CORE ENGINE section. They never "finish", so there is no drain: all are SAFE TO ABORT. An evaluator stops
# between tickers on SIGTERM and only ever replaces rows.jsonl whole; the writer finishes its batch and closes the
# store (each batch is one journal transaction, all in or all out); the feeder's files are rebuilt from the provider.
# stop uses the engine's own stop (SIGTERM, SIGKILL after 10 s) once cron is paused, so ensure cannot start them in
# between, and records what ran; start runs 'osa_core_engine.sh ensure' (honouring engine.off / eval.off and the
# node gate), else the un-paused ensure line starts them within a minute. A Python pull reaches the feeder this way.
ENGINE_TOOL=${REPO_REAL}/automate/osa_core_engine.sh
ENGINE_DIR=${OSA_DEV_DATA:-${HOME}/osa_public_data}/var/osa_core_engine   # DEV's engine state (12/04/2026)

# The names (feed, market, cores) of the engine processes that run now (their pid files; read only)
engine_running() {
    local f name pid
    [ -d "${ENGINE_DIR}/run" ] || return 0
    for f in "${ENGINE_DIR}"/run/*.pid; do
        [ -f "${f}" ] || continue
        name=$(basename -- "${f}" .pid)
        pid=$(cat "${f}" 2>/dev/null)
        [ -n "${pid}" ] && alive ${pid} || continue
        grep -qa -e osa_market -e osa_core_eval -e market_feed /proc/${pid}/cmdline 2>/dev/null && echo "${name}"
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
        log "Node gate refused: not starting the core engine on this node (its cron 'ensure' line starts it once the gate allows)"
    else
        "${ENGINE_TOOL}" ensure 2>&1 | tee -a "${LOGFILE}"
        log "Core engine: ensure ran (was: $(cat "${STATE}/engine.stopped"); now: $(engine_running | paste -sd' '))"
    fi
    rm -f "${STATE}/engine.stopped"
}

# core-update: does the engine run an evaluator for core $1 (cores.txt)?
engine_has_core() {
    [ -x "${ENGINE_TOOL}" ] && [ -d "${ENGINE_DIR}" ] || return 1
    "${ENGINE_TOOL}" cores 2>/dev/null | grep -qx -- "$1"
}

# ---------------------------------------------------------------------------------------------
# Pausing and resuming cron
# ---------------------------------------------------------------------------------------------
pause_cron() {
    local current
    if [ -f "${STATE}/paused" ]; then
        log "Cron is already paused (since $(cat "${STATE}/paused"))"
        return 0
    fi
    current=$(crontab -l 2>/dev/null)
    if [ -z "${current}" ]; then
        log "No crontab installed - nothing to pause"
        rm -f "${STATE}/paused.outside"
        date > "${STATE}/paused"
        return 0
    fi
    printf '%s\n' "${current}" > "${STATE}/crontab.before.$(date +%Y%m%d_%H%M%S)"
    # the lines paused OUTSIDE the OSA block (an objrepl hub block's osa_objrepl.sh lines, ...): a start --crontab
    # replaces only the block, so it un-pauses exactly these (unpause_outside)
    printf '%s\n' "${current}" | osa_cron_awk 'is_osa() && !osa_in' > "${STATE}/paused.outside"
    chmod 600 "${STATE}/paused.outside"
    printf '%s\n' "${current}" | osa_cron_awk -v tag="${PAUSE_TAG}" '
        is_setting() { print; next }
        is_osa() { print tag $0; next }
        { print }' | crontab - || { log "ERROR - could not install the paused crontab"; rm -f "${STATE}/paused.outside"; return 1; }
    date > "${STATE}/paused"
    log "Paused cron: $(crontab -l | grep -c "^${PAUSE_TAG}") OSA line(s) commented out with '${PAUSE_TAG}' ($(grep -c . "${STATE}/paused.outside") outside the OSA block)"
}

# awk over crontab lines with two helpers (the program text is "$@"):
#   is_setting()  a comment, blank or VAR=value line (not a job line);
#   is_osa()      an OSA job line: one that runs osa_public/automate/ or osa_public/cpp/bin/ (e.g. the
#                 05:30 cpp/bin/osa_news_learn_db --nightly), by that name or under ${REPO_REAL}, or one
#                 inside the OSA block ("# >>> OSA crontab" .. "# <<< OSA crontab") that runs anything under
#                 osa_public/. A line in the OSA block that is not osa_public's (hand-added) is NOT OSA's, so
#                 a merge that would drop or add one is still refused.
# Lines in other managed blocks (the OCA one of open_crypto) and anything else are never OSA's.
osa_cron_awk() {
    local prog=${!#}
    set -- "${@:1:$(($# - 1))}"
    awk -v osa_s="${BLOCK_START}" -v osa_e="${BLOCK_END}" -v osa_repo="${REPO_REAL}/" "$@" '
        function is_setting() { return ($0 ~ /^[ \t]*#/ || $0 ~ /^[ \t]*$/ || $0 ~ /^[ \t]*[A-Za-z_][A-Za-z_0-9]*[ \t]*=/) }
        function runs_osa() { return (index($0, "osa_public/automate/") || index($0, "osa_public/cpp/bin/") ||
                                      index($0, osa_repo "automate/") || index($0, osa_repo "cpp/bin/")) }
        function is_osa() { return (runs_osa() || (osa_in && (index($0, "osa_public/") || index($0, osa_repo)))) && !is_setting() }
        index($0, osa_s) == 1 { osa_in = 1 }
        index($0, osa_e) == 1 { osa_in = 0 }
        '"${prog}"
}

# The job lines of the crontab that are not OSA's (the OCA jobs and anything else): a merge must
# keep every one of them.
other_jobs() {
    osa_cron_awk 'is_setting() || is_osa() { next } { print }' | sort
}

# The crontab (stdin) with the lines stop paused outside the OSA block un-paused (stdout): exactly the lines recorded in
# $STATE/paused.outside; a pause without that record (an osa_update.sh before 11/23/2026) un-pauses every "#OSA_PAUSED# "
# line outside the block (only stop writes that prefix). Lines inside the block are left to the merge. 11/23/2026 (the
# osa_prod twin): a start --crontab replaced the block only, and the objrepl hub block's osa_objrepl.sh lines stayed paused.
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

# Installs --crontab FILE as the OSA part of the crontab, keeping every other line (the OCA block of
# open_crypto's oca_update.sh, and anything else). FILE is the OSA block between the BLOCK_START /
# BLOCK_END marker lines:
#   - the crontab has that block: it is replaced in place, so the env lines it sets (CRON_TZ,
#     OSA_UPLOAD_KEY) still come before the lines after it.
#   - no block yet (installed with a plain `crontab FILE` before the markers existed): the OSA lines
#     are taken out - every line that runs osa_public/automate/ (paused or not), and the comment,
#     blank and env lines of any version of the osa_models_*.crontab files - and FILE goes first.
#     Other managed blocks ("# >>> ... / # <<< ...", the OCA one) are kept whole.
merge_crontab() {
    local current merged ref stamp how outside unpaused
    if ! grep -q "^${BLOCK_START}" "${NEW_CRONTAB}" || ! grep -q "^${BLOCK_END}" "${NEW_CRONTAB}"; then
        log "ERROR - ${NEW_CRONTAB} has no '${BLOCK_START}' / '${BLOCK_END}' marker lines; not installed"
        log "        (they mark the OSA lines, so a later merge keeps the OCA lines of the crontab)"
        return 1
    fi
    mkdir -p "${STATE}" && chmod 700 "${STATE}" || return 1
    stamp=$(date +%Y%m%d_%H%M%S)
    current=$(crontab -l 2>/dev/null)
    printf '%s\n' "${current}" > "${STATE}/crontab.before_merge.${stamp}"
    # the lines stop paused outside the block are un-paused first (the merge replaces the block only)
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
        ref=${STATE}/crontab.osa_lines.${stamp}
        { cat "${NEW_CRONTAB}"
          git -C "${REPO_REAL}" log -p --format= -- 'automate/osa_models_*.crontab' 2>/dev/null |
              grep -v -e '^+++' -e '^---' | sed -n 's/^[-+]//p'
          cat "${REPO_REAL}"/automate/osa_models_*.crontab; } > "${ref}" 2>/dev/null
        merged=$( cat "${NEW_CRONTAB}"; echo
                  printf '%s\n' "${current}" | osa_cron_awk -v ref="${ref}" '
            BEGIN { while ((getline l < ref) > 0) known[l] = 1 }
            /^# >>> / { inblock = 1 }
            inblock { print; if (/^# <<< /) inblock = 0; next }
            runs_osa() { next }
            (/^[ \t]*#/ || /^[ \t]*$/ || /^[ \t]*[A-Za-z_][A-Za-z_0-9]*[ \t]*=/) && ($0 in known) { next }
            { print }' | cat -s | sed '/./,$!d' )
        rm -f "${ref}"
        how="old OSA lines replaced by the OSA block, put first"
    fi
    # A halt survives the merge (11/10: paper trading halted with "#HALT_1110# " on the trader ensure lines; a merge
    # of the repo file would have started the trader again). Every live line commented "#HALT_<tag># " gets the same
    # prefix on the identical line of the new block. A halted line the new block has in a changed form refuses the
    # merge (it might run the halted job): edit the new file, or OSA_UPDATE_DROP_HALT=1 to merge anyway.
    local halted hfile rc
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
        if [ -s "${hfile}.missing" ]; then
            log "WARNING - OSA_UPDATE_DROP_HALT=1: halted line(s) not in the new block were dropped:"
            sed 's/^HALT-MISSING /    /' "${hfile}.missing" | while IFS= read -r l; do log "${l}"; done
        fi
        log "Kept the halt on $(printf '%s\n' "${merged}" | grep -cE '^#HALT_[A-Za-z0-9_]+# ') crontab line(s)"
        rm -f "${hfile}" "${hfile}.missing"
    fi
    # Never drop a line that is not OSA's.
    if [ "$(printf '%s\n' "${current}" | other_jobs)" != "$(printf '%s\n' "${merged}" | other_jobs)" ]; then
        log "ERROR - merging ${NEW_CRONTAB} would change non-OSA crontab lines; crontab left as it is"
        return 1
    fi
    printf '%s\n' "${merged}" | crontab - || { log "ERROR - could not install the merged crontab"; return 1; }
    log "Merged ${NEW_CRONTAB} into the crontab (${how}; $(printf '%s\n' "${current}" | other_jobs | grep -c .)"
    log "    non-OSA job line(s) kept; the crontab before: ${STATE}/crontab.before_merge.${stamp})"
    [ "${outside}" -gt 0 ] && log "Resumed ${outside} OSA line(s) paused outside the OSA block (un-commented: ${STATE}/paused.outside)"
    return 0
}

resume_cron() {
    local current
    if [ -n "${NEW_CRONTAB}" ]; then
        merge_crontab || return 1
    elif current=$(crontab -l 2>/dev/null) && printf '%s\n' "${current}" | grep -q "^${PAUSE_TAG}"; then
        printf '%s\n' "${current}" | sed "s/^${PAUSE_TAG}//" | crontab - || { log "ERROR - could not resume cron"; return 1; }
        log "Resumed cron (un-commented the paused OSA lines)"
    else
        log "No paused crontab lines found - cron left as it is"
    fi
    rm -f "${STATE}/paused" "${STATE}/paused.outside"
}

# ---------------------------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------------------------
# Cron stays paused for up to --wait seconds (the drain), plus --grace + 10 s per job it has to stop,
# plus the pull. Refuse when that pause could still be on at a trader flatten, not just when it starts
# in the 5 minutes before it: with the default --wait 300, an update started at 15:49 would otherwise
# skip the flatten. The trader flattens at 15:55, or at 19:50 with extended_hours on (its cron lines run
# "flatten --scheduled" at both), so both are guarded; the 19:50 one re-prices its sells until 19:58:30, so its
# window runs to 20:00.
# Overnight news trading (python/osa_sip broker/night.py, news_overnight in a paper trading profile): the trader
# manager's night passes sell the night's positions from news_night_flatten (03:40) to 4:00, so that whole
# stretch is guarded too, on the mornings after the Sunday-Thursday nights (Monday-Friday).
night_flatten_times() {
    # news_night_flatten of each paper trading profile (production's and the cores') with news_overnight on
    # (DEV's cores are under $OSA_DEV_DATA/cores since 12/04/2026)
    python3 - "${OSA_DATA}" "${OSA_DEV_DATA:-${HOME}/osa_public_data}" <<'PY' 2>/dev/null
import glob, json, os, sys
d, dev = sys.argv[1], sys.argv[2]
files = glob.glob(os.path.join(d, 'trading', 'trade_settings_paper.json')) + \
    glob.glob(os.path.join(d, 'trading', '*', 'trade_settings_paper.json')) + \
    glob.glob(os.path.join(dev, 'cores', '*', 'trading', 'trade_settings_paper.json')) + \
    glob.glob(os.path.join(dev, 'cores', '*', 'trading', '*', 'trade_settings_paper.json'))
times = set()
for f in files:
    try:
        with open(f, encoding='utf-8') as h:
            s = json.load(h)
    except Exception:
        continue
    if isinstance(s, dict) and s.get('news_overnight') is True:
        times.add(str(s.get('news_night_flatten') or '03:40'))
print(' '.join(sorted(times)))
PY
}

flatten_window_guard() {
    local dow hh mm ss now_s flatten_s end_s pause_s at night
    [ ${FORCE} -eq 0 ] || return 0
    # OSA_UPDATE_CLOCK="<day 1-7> HH MM SS": the tests' clock
    read dow hh mm ss <<< "${OSA_UPDATE_CLOCK:-$(date '+%u %H %M %S')}"
    [ ${dow} -le 5 ] || return 0
    now_s=$(( 10#${hh} * 3600 + 10#${mm} * 60 + 10#${ss} ))
    pause_s=$(( WAIT + GRACE + 10 + 60 ))
    for at in 15:55 19:50 $(night_flatten_times | sed 's/[^ ]*/night&/g'); do
        night=0
        if [ "${at#night}" != "${at}" ]; then
            night=1; at=${at#night}
        fi
        [[ ${at} =~ ^[0-9]{1,2}:[0-9]{2}$ ]] || continue
        flatten_s=$(( 10#${at%:*} * 3600 + 10#${at#*:} * 60 ))
        end_s=$(( flatten_s + 5 * 60 ))
        [ "${at}" != "19:50" ] || end_s=$(( 20 * 3600 ))   # the ladder re-prices to 19:58:30
        [ ${night} -eq 0 ] || end_s=$(( 4 * 3600 ))          # the night flatten re-prices until 4:00
        if [ ${now_s} -lt ${end_s} ] && { [ ${now_s} -ge $(( flatten_s - 5 * 60 )) ] ||
                                          [ $(( now_s + pause_s )) -ge ${flatten_s} ]; }; then
            if [ ${night} -eq 1 ]; then
                log "ERROR - it is ${hh}:${mm} ET: with --wait ${WAIT} cron and the trader manager could still be"
                log "        stopped at the overnight news trader's night flatten (${at}-04:00, news_overnight is on)."
                log "        Wait until 04:00, use a shorter --wait (a pause must end before ${at}, and none may start"
                log "        in the 5 minutes before it), or pass --force (then check the night ledger is flat)."
            else
                log "ERROR - it is ${hh}:${mm} ET: with --wait ${WAIT} cron could still be paused at the Webull"
                log "        trader's ${at} flatten. Wait until 5 minutes after it, use a shorter --wait (a pause must"
                log "        end before ${at}, and none may start in the 5 minutes before it), or pass --force"
                log "        (then run the flatten by hand)."
            fi
            exit 1
        fi
    done
}

# Jobs that are SAFE TO ABORT: they rerun (the next cron line, the manager's next run, or the restart after the
# update) and write their outputs whole at the end (the SIP pipeline and the validation stop at their next safe point
# on the first SIGINT, osa_sip/cancel.py). They are not waited for: stopped at once with ABORT_GRACE (15 s) between
# SIGINT and SIGTERM, recorded and restarted like the others. Everything else MUST FINISH (the trader's cycles,
# flattens and night passes, uploads, archives, anything unknown): waited for up to --wait, as before.
SAFE_ABORT_JOBS="osa_sip_validate.sh osa_sip_screener.sh run_osa_sip_model.sh osa_patterns.sh osa_pattern_ingest.sh
                 osa_sip_session_scores.sh osa_outcome_labels.sh osa_sip_regression.sh highrisk_screener.sh
                 top10_screener.sh osa_sip_night_list.sh osa_news_learn.sh osa_sip_analyzer.py osa_sip_regression.py"
ABORT_GRACE=${OSA_UPDATE_ABORT_GRACE:-15}

job_class() {       # job_class PID -> "abort" or "finish"
    osa_script_index $1 || { echo finish; return; }
    case " $(echo ${SAFE_ABORT_JOBS}) " in
        *" $(basename -- "${MATCH}") "*) echo abort ;;
        *) echo finish ;;
    esac
}

job_age() {         # seconds a pid has run
    ps -o etimes= -p $1 2>/dev/null | tr -d ' '
}

# Record a job for the restart, then stop its whole tree: SIGINT, SIGTERM after GRACE seconds, SIGKILL after 10 more.
stop_job() {
    local root=$1 grace=$2 tree pid left cmd
    alive ${root} || return 1
    cmd=$(restart_command ${root}) || return 1
    printf '%s\t%s\t%s\n' "$(describe ${root})" "$(readlink /proc/${root}/cwd 2>/dev/null)" "${cmd}" \
        >> "${STATE}/stopped.list"
    tree=$(job_tree ${root})
    log "Stopping pid ${root} ($(echo ${tree} | wc -w) process(es), up $(job_age ${root})s, $(job_class ${root})): $(describe ${root})"
    kill -INT ${tree} 2>/dev/null
    for (( left=grace; left > 0; left-- )); do any_alive ${tree} || break; sleep 1; done
    if any_alive ${tree}; then
        log "    still running after ${grace}s, sending SIGTERM"
        kill -TERM ${tree} 2>/dev/null
        for (( left=10; left > 0; left-- )); do any_alive ${tree} || break; sleep 1; done
    fi
    # Make sure nothing of the tree is left (an orphaned analyzer would still hold the run lock).
    for pid in ${tree}; do
        alive ${pid} && { log "    pid ${pid} did not exit, sending SIGKILL"; kill -KILL ${pid} 2>/dev/null; }
    done
    return 0
}

# The safe-to-abort jobs among JOB_ROOTS are stopped now; JOB_ROOTS keeps the must-finish ones. Returns how many.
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
    local pid root deadline left stopped=0 tree next_note
    ABORTED=0
    flatten_window_guard
    if [ ${DRY_RUN} -eq 1 ]; then
        find_jobs
        log "DRY RUN - would comment out these crontab lines:"
        crontab -l 2>/dev/null | osa_cron_awk 'is_osa()' \
            | sed 's/^/    /' | tee -a "${LOGFILE}"
        if manager_running; then
            log "DRY RUN - the SIP manager is running: it would drain (no new runs), then stop and be started again"
        fi
        for mode in ${TRADER_MODES}; do
            trader_manager_running ${mode} && log "DRY RUN - the SIP trader manager (${mode}) is running: it would drain, then stop and be started again"
        done
        for model in ${REGRESSION_MODELS}; do
            regression_manager_running ${model} && log "DRY RUN - the regression manager (${model}) is running: it would drain, then stop and be started again"
        done
        news_manager_running && log "DRY RUN - the news manager is running: it would drain, then stop and be started again"
        for model in ${HOLD_MODELS}; do
            hold_manager_running ${model} && log "DRY RUN - the hold manager (${model}) is running: it would drain, then stop and be started again"
        done
        find_manager_instances
        for root in "${MGR_ROOTS[@]}"; do
            log "DRY RUN - manager process pid ${root} (any still running after the managers' stop is stopped too): ${MGR_WHAT[$root]}"
        done
        [ -n "$(engine_running)" ] && log "DRY RUN - the core engine runs ($(engine_running | paste -sd' ')): it would be stopped (safe to abort) and started again"
        [ -x "${CORE_TOOL}" ] && [ -n "$("${CORE_TOOL}" devcores 2>/dev/null)" ] && \
            log "DRY RUN - the dev cores' managers would be stopped (the production managers start them again): $("${CORE_TOOL}" devcores | tr '\n' ' ')"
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
    manager_drain
    trader_managers_drain
    regression_managers_drain
    news_manager_drain
    hold_managers_drain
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
            stop_abortable            # one that started since (a manager's run before its drain took)
            if [ ${#JOB_ROOTS[@]} -gt 0 ] && [ $(date +%s) -ge ${next_note} ]; then
                for root in "${JOB_ROOTS[@]}"; do
                    log "    still waiting on pid ${root} (up $(job_age ${root})s, $(( deadline - $(date +%s) ))s left): $(describe ${root})"
                done
                next_note=$(( $(date +%s) + 15 ))
            fi
        done
        [ ${#JOB_ROOTS[@]} -eq 0 ] && log "All must-finish OSA jobs finished on their own"
    fi
    if [ -f "${STATE}/manager.stopped" ]; then
        manager_stop
        find_jobs
    fi
    if ls "${STATE}"/trader_manager.*.stopped > /dev/null 2>&1; then
        trader_managers_stop
        find_jobs
    fi
    if ls "${STATE}"/regression_manager.*.stopped > /dev/null 2>&1; then
        regression_managers_stop
        find_jobs
    fi
    if [ -f "${STATE}/news_manager.stopped" ]; then
        news_manager_stop
        find_jobs
    fi
    if ls "${STATE}"/hold_manager.*.stopped > /dev/null 2>&1; then
        hold_managers_stop
        find_jobs
    fi
    # any manager instance still running now is one its lock files did not name (it would keep running the old code
    # next to the one start launches): stopped with its children, before the jobs are listed (never one of them)
    if ! stop_manager_instances "still running after the managers' stop"; then
        log "WARNING - a manager instance could not be stopped (above): start refuses while it runs"
    fi
    find_jobs

    for root in "${JOB_ROOTS[@]}"; do
        # Recorded first (stop_job), so a job is restarted even if stopping it goes wrong part way.
        stop_job ${root} ${GRACE} && stopped=$((stopped + 1))
    done
    [ -f "${STATE}/stopped.list" ] && chmod 600 "${STATE}/stopped.list"
    engine_stop
    log "Stopped ${stopped} must-finish and ${ABORTED} safe-to-abort OSA job(s); cron is paused. Recorded for restart: ${STATE}/stopped.list"
}

do_start() {
    local name cwd cmd restarted=0 out
    # Resuming a stop (cron paused by it): every manager instance of this checkout was stopped, so one alive now is an
    # old one. It is stopped; if it cannot be, start refuses before anything changes (cron stays paused, nothing started).
    if [ -f "${STATE}/paused" ] && ! stop_manager_instances "left from before the start (cron is still paused)"; then
        log "ERROR - an old manager instance is still running (above): not starting; cron stays paused. Stop it, then"
        log "        run 'osa_update.sh start' again"
        return 1
    fi
    resume_cron || return 1
    manager_start
    trader_managers_start
    regression_managers_start
    news_manager_start
    hold_managers_start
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
            out=${OSAlogs}/osa_update_restart_$(date +%Y%m%d_%H%M%S)_${restarted}.log
            eval "set -- ${cmd}"
            # setsid -f detaches the job into its own session. It is not started with "&", which
            # would make it ignore SIGINT (and so the graceful stop of the next update).
            (
                cd "${cwd}" 2>/dev/null || cd "${HOME}"
                # The Finviz token goes in through the environment only, never the command line.
                [ -f "${FINVIZ_AUTH}" ] && . "${FINVIZ_AUTH}"
                exec setsid -f "$@" > "${out}" 2>&1 < /dev/null
            )
            log "Restarted: ${name} (log ${out})"
            restarted=$((restarted + 1))
        done < "${STATE}/stopped.list"
    fi
    mv -f "${STATE}/stopped.list" "${STATE}/stopped.list.$(date +%Y%m%d_%H%M%S).done"
}

do_pull() {
    local repo rc=0
    for repo in "${OSA_PUBLIC_REPO}" "${WEBSITES_REPO}"; do
        if ! is_checkout "${repo}"; then
            log "WARNING - ${repo} is not a git checkout, NOT updated: set WEBSITES_REPO / OSA_PUBLIC_REPO"
            echo "******** WARNING - ${repo} was NOT pulled (not a git checkout) ********" >&2
            continue
        fi
        log "git pull --ff-only ${GIT_REMOTE} ${BRANCH} (${REMOTE}) in ${repo} (was $(git -C "${repo}" rev-parse --short HEAD))"
        if git -C "${repo}" pull --ff-only "${GIT_REMOTE}" "${BRANCH}" 2>&1 | tee -a "${LOGFILE}"; [ ${PIPESTATUS[0]} -eq 0 ]; then
            log "    now at $(git -C "${repo}" log -1 --format='%h %s')"
        else
            log "ERROR - git pull failed in ${repo}; it is left on the old code"
            rc=1
        fi
    done
    return ${rc}
}

# Which build runs a manager (its manager.lock pid's executable): " [C++]" / " [Python]", '' when not running
manager_build() {
    local pid exe
    pid=$(cat "$1/manager.lock" 2> /dev/null)
    [[ "${pid}" =~ ^[0-9]+$ ]] && [ -d /proc/${pid} ] || return 0
    exe=$(readlink /proc/${pid}/exe 2> /dev/null)
    case "${exe}" in */cpp/bin/osa_*) echo " [C++]" ;; *python*) echo " [Python]" ;; *) echo " [${exe##*/}]" ;; esac
}

do_status() {
    local root f
    if [ -f "${STATE}/paused" ]; then
        echo "Cron: PAUSED since $(cat "${STATE}/paused") ($(crontab -l 2>/dev/null | grep -c "^${PAUSE_TAG}") line(s))"
    else
        echo "Cron: not paused by osa_update.sh"
    fi
    if manager_running; then
        echo "SIP manager: running$(manager_build "${OSA_SIP_MANAGER_DIR:-${OSAvar}/osa_sip_manager}") ($(basename -- "${SIP_MANAGER}") status for details)"
    elif [ -f "${STATE}/manager.stopped" ]; then
        echo "SIP manager: stopped by osa_update.sh, waiting for 'osa_update.sh start'"
    else
        echo "SIP manager: not running"
    fi
    for mode in ${TRADER_MODES}; do
        if trader_manager_running ${mode}; then
            echo "SIP trader manager (${mode}): running$(manager_build "${OSA_TRADER_MANAGER_DIR:-${OSAvar}/osa_sip_trader_manager}/${mode}")"
        elif [ -f "${STATE}/trader_manager.${mode}.stopped" ]; then
            echo "SIP trader manager (${mode}): stopped by osa_update.sh, waiting for 'osa_update.sh start'"
        fi
    done
    for model in ${REGRESSION_MODELS}; do
        if regression_manager_running ${model}; then
            echo "Regression manager (${model}): running$(manager_build "${OSAvar}/osa_regression_manager/${model}")"
        elif [ -f "${STATE}/regression_manager.${model}.stopped" ]; then
            echo "Regression manager (${model}): stopped by osa_update.sh, waiting for 'osa_update.sh start'"
        fi
    done
    if news_manager_running; then
        echo "News manager: running$(manager_build "${OSAvar}/osa_news_manager")"
    elif [ -f "${STATE}/news_manager.stopped" ]; then
        echo "News manager: stopped by osa_update.sh, waiting for 'osa_update.sh start'"
    fi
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

# ---------------------------------------------------------------------------------------------
# core-update: the hot update of one dev core (see CORE UPDATE above, docs/automation/osa_hot_update.md)
# ---------------------------------------------------------------------------------------------
hot_py() {
    PYTHONPATH=${OSA_PYTHON_HOME}/osa_sip ${OSA_PYTHON:-python3} -m osa_sip.hot_reload "$@"
}

# The pids of every OSA process of core $1 (its managers, their supervisors, workers and runs): a process running a
# file of this checkout (automate/*.sh, python/**/*.py) with --core NAME on its command line or OSA_CORE=NAME in its
# environment. Nothing else: never another core's or production's.
core_pids() {
    local core=$1 pid a i hit env
    for pid in $(ls /proc | grep -E '^[0-9]+$'); do
        [ "${pid}" = "$$" ] && continue
        [ -O /proc/${pid} ] || continue
        mapfile -d '' -t ARGV < /proc/${pid}/cmdline 2>/dev/null || continue
        [ ${#ARGV[@]} -gt 0 ] || continue
        hit=0
        for (( i=0; i<3 && i<${#ARGV[@]}; i++ )); do
            a=${ARGV[$i]}
            case "${a}" in
                "${REPO_REAL}"/automate/*.sh|"${REPO_REAL}"/python/*.py) hit=1 ;;
            esac
        done
        [ ${hit} -eq 1 ] || continue
        [ "$(realpath -m -- "${ARGV[0]}")" = "${SELF}" ] && continue
        [ "$(realpath -m -- "${ARGV[1]:-}")" = "${SELF}" ] && continue
        for (( i=0; i<${#ARGV[@]}; i++ )); do
            if [ "${ARGV[$i]}" = "--core" ] && [ "${ARGV[$((i + 1))]:-}" = "${core}" ]; then hit=2; fi
            [ "${ARGV[$i]}" = "--core=${core}" ] && hit=2
        done
        if [ ${hit} -ne 2 ]; then
            env=$(tr '\0' '\n' < /proc/${pid}/environ 2>/dev/null | grep -x "OSA_CORE=${core}")
            [ -n "${env}" ] && hit=2
        fi
        [ ${hit} -eq 2 ] && echo ${pid}
    done
}

# Comment out / restore the core's own crontab lines (none in the standard crontab: production's managers run the
# dev cores). Only lines naming the core (--core NAME, OSA_CORE=NAME) - every other line is left as it is.
core_cron_tag() { echo "#OSA_PAUSED_CORE_${CU_CORE}# "; }
core_cron_pause() {
    local current tag n
    tag=$(core_cron_tag)
    current=$(crontab -l 2>/dev/null) || return 0
    [ -n "${current}" ] || return 0
    n=$(printf '%s\n' "${current}" | grep -v '^[[:space:]]*#' | grep -cE -- "--core[ =]${CU_CORE}( |$)|OSA_CORE=${CU_CORE}( |$)")
    [ "${n}" -gt 0 ] || return 0
    printf '%s\n' "${current}" > "${STATE}/crontab.before_core_${CU_CORE}.$(date +%Y%m%d_%H%M%S)"
    printf '%s\n' "${current}" | awk -v tag="${tag}" -v c="${CU_CORE}" '
        /^[ \t]*#/ { print; next }
        $0 ~ ("--core[ =]" c "( |$)") || $0 ~ ("OSA_CORE=" c "( |$)") { print tag $0; next }
        { print }' | crontab - || { log "ERROR - could not pause the core's crontab lines"; return 1; }
    log "Paused ${n} crontab line(s) of core ${CU_CORE} ('${tag}')"
}
core_cron_resume() {
    local current tag
    tag=$(core_cron_tag)
    current=$(crontab -l 2>/dev/null) || return 0
    printf '%s\n' "${current}" | grep -qF "${tag}" || return 0
    printf '%s\n' "${current}" | awk -v tag="${tag}" 'index($0, tag) == 1 { print substr($0, length(tag) + 1); next } { print }' \
        | crontab - || { log "ERROR - could not resume the core's crontab lines"; return 1; }
    log "Resumed the crontab lines of core ${CU_CORE}"
}

# The core is put back as it was (abort before the stop): its managers resume, cron and managers.off as before.
core_resume_abort() {
    [ "${CU_ENGINE}" = 1 ] && "${ENGINE_TOOL}" on "${CU_CORE}" >> "${LOGFILE}" 2>&1
    "${SIP_MANAGER}" --core "${CU_CORE}" resume >> "${LOGFILE}" 2>&1
    "${TRADER_MANAGER}" --core "${CU_CORE}" --mode "${CU_MODE}" resume >> "${LOGFILE}" 2>&1
    [ "${CU_MADE_OFF}" = 1 ] && rm -f "${CU_OFF}"
    core_cron_resume
    rm -f "${STATE}/core_update.${CU_CORE}"
}

# --pull: the files the fast-forward would change, classified; sets CU_NEW. 0 core-only (or inert), 1 refused.
core_pull_check() {
    local files out rc tmp
    log "git fetch ${GIT_REMOTE} ${BRANCH} in ${OSA_PUBLIC_REPO}"
    timeout 120 git -C "${REPO_REAL}" fetch "${GIT_REMOTE}" "${BRANCH}" >> "${LOGFILE}" 2>&1 \
        || { log "ERROR - git fetch failed; nothing was changed"; return 1; }
    CU_NEW=$(git -C "${REPO_REAL}" rev-parse "refs/remotes/${GIT_REMOTE}/${BRANCH}" 2>/dev/null) \
        || CU_NEW=$(git -C "${REPO_REAL}" rev-parse FETCH_HEAD)
    CU_OLD=$(git -C "${REPO_REAL}" rev-parse HEAD)
    if [ "${CU_NEW}" = "${CU_OLD}" ]; then
        log "Already at ${GIT_REMOTE}/${BRANCH} (${CU_OLD:0:8}): nothing to pull"
        CU_NEW=""
        return 0
    fi
    if ! git -C "${REPO_REAL}" merge-base --is-ancestor "${CU_OLD}" "${CU_NEW}"; then
        log "ERROR - ${GIT_REMOTE}/${BRANCH} (${CU_NEW:0:8}) is not a fast-forward of HEAD (${CU_OLD:0:8}): refused"
        return 1
    fi
    files=$(git -C "${REPO_REAL}" diff --name-only "${CU_OLD}" "${CU_NEW}")
    log "The fast-forward ${CU_OLD:0:8}..${CU_NEW:0:8} changes $(echo "${files}" | grep -c .) file(s):"
    out=$(printf '%s\n' "${files}" | hot_py classify --core "${CU_CORE}")
    rc=$?
    printf '%s\n' "${out}" | grep -v '^RESULT' | sed 's/^/    /' | tee -a "${LOGFILE}"
    if [ ${rc} -ne 0 ]; then
        log "REFUSED - the pull touches shared code (files marked 'shared' above): every process could load it,"
        log "          so a hot update of core ${CU_CORE} alone is not safe. Run the full update instead:"
        log "          osa_update.sh update --remote ${REMOTE} (or stop / pull / start)"
        return 1
    fi
    if [ -n "$(git -C "${REPO_REAL}" status --porcelain --untracked-files=no -- ${files} 2>/dev/null)" ]; then
        log "ERROR - local changes to files the pull would change: refused (git status in ${REPO_REAL})"
        return 1
    fi
    # The new code must compile, import (broker/trader.py imports every core's module, in every trader run) and
    # load every core's trading profile (read only) before anything is paused
    tmp=$(mktemp -d) || return 1
    git -C "${REPO_REAL}" archive "${CU_NEW}" python | tar -x -C "${tmp}" || { rm -rf "${tmp}"; return 1; }
    out=$(cd / && ${OSA_PYTHON:-python3} - "${tmp}/python/osa_sip" "${OSA_DATA}" "${OSA_DEV_DATA:-${HOME}/osa_public_data}" <<'PY' 2>&1
import compileall, glob, os, sys
code, data, dev = sys.argv[1], sys.argv[2], sys.argv[3]
sys.path.insert(0, code)
if not compileall.compile_dir(os.path.join(code, 'osa_sip'), quiet=1, legacy=False, workers=1):
    sys.exit('the new code does not compile')
from pathlib import Path
import osa_sip.broker.trader, osa_sip.broker.cli, osa_sip.trader_manager, osa_sip.manager  # noqa: F401
from osa_sip.broker.settings import TradeSettings
n = 0
for f in sorted(glob.glob(os.path.join(data, 'trading', 'trade_settings_paper.json')) +
                glob.glob(os.path.join(dev, 'cores', '*', 'trading', 'trade_settings_paper.json'))):
    TradeSettings.load(Path(f), own_file=True)
    n += 1
print('new code compiles, imports and loads %d trading profile(s)' % n)
PY
)
    rc=$?
    rm -rf "${tmp}"
    log "    ${out##*$'\n'}"
    if [ ${rc} -ne 0 ]; then
        log "ERROR - the new code failed its check, nothing was changed:"
        printf '%s\n' "${out}" | tail -5 | sed 's/^/    /' | tee -a "${LOGFILE}"
        return 1
    fi
    return 0
}

do_core_update() {
    local info role run_mode root deadline busy pids left pid since rc out
    info=$(PYTHONPATH=${OSA_PYTHON_HOME}/osa_sip ${OSA_PYTHON:-python3} -m osa_sip.cores.registry show "${CU_CORE}" --json 2>&1)
    if [ $? -ne 0 ]; then
        log "ERROR - core ${CU_CORE}: ${info}"
        return 64
    fi
    read -r role run_mode root <<< "$(printf '%s' "${info}" | ${OSA_PYTHON:-python3} -c \
        'import json,sys; d=json.load(sys.stdin); print(d["role"], d["manifest"]["run_mode"], d["root"])')"
    if [ "${role}" != "dev" ] || [ "${CU_CORE}" = "public" ]; then
        log "REFUSED - ${CU_CORE} is the production core (main paper): a hot update covers dev cores only."
        log "          Production needs the full osa_update.sh stop / pull / start (or update)."
        return 1
    fi
    CU_MODE=${CU_MODE:-$( [ "${run_mode}" = "paper" ] && echo paper || echo virtual )}
    if [ "${CU_MODE}" = "paper" ] && [ "${run_mode}" != "paper" ]; then
        log "REFUSED - core ${CU_CORE} has run_mode ${run_mode}: its trader manager is virtual (the paper account is production's)"
        return 64
    fi
    # the dev core's root (registry show): DEV's, $OSA_DEV_DATA/cores/<name> (12/04/2026)
    CU_OFF=${root}/var/managers.off
    CU_MADE_OFF=0
    CU_ENGINE=0
    CU_HAS_ENGINE=0
    engine_has_core "${CU_CORE}" && CU_HAS_ENGINE=1
    if [ -f "${STATE}/paused" ] || [ -s "${STATE}/stopped.list" ]; then
        log "REFUSED - a full update is in progress (cron paused or jobs recorded: osa_update.sh status)"
        return 1
    fi
    if [ -f "${STATE}/core_update.${CU_CORE}" ]; then
        log "REFUSED - another core-update of ${CU_CORE} is running or was interrupted (${STATE}/core_update.${CU_CORE});"
        log "          check 'osa_core.sh managers status ${CU_CORE}', then remove the file"
        return 1
    fi
    log "Core ${CU_CORE} (dev, run_mode ${run_mode}, trader manager ${CU_MODE}): hot update$( [ ${PULL} -eq 1 ] && echo ' with a pull')"
    CU_NEW=""
    if [ ${PULL} -eq 1 ]; then
        core_pull_check || return 1
    fi
    if [ -f "${CU_OFF}" ]; then
        if [ -n "${CU_NEW}" ] && [ ${DRY_RUN} -eq 0 ]; then
            git -C "${REPO_REAL}" merge --ff-only "${CU_NEW}" 2>&1 | tee -a "${LOGFILE}"
            [ ${PIPESTATUS[0]} -eq 0 ] || { log "ERROR - the fast-forward failed"; return 1; }
            log "Pulled to $(git -C "${REPO_REAL}" log -1 --format='%h %s')"
        fi
        log "Core ${CU_CORE} is off (managers.off): nothing to restart; 'osa_core.sh managers ensure ${CU_CORE}' starts it"
        return 0
    fi
    if [ ${DRY_RUN} -eq 1 ]; then
        log "DRY RUN - would pause core ${CU_CORE} only (managers.off, its crontab lines: $(crontab -l 2>/dev/null \
            | grep -v '^[[:space:]]*#' | grep -cE -- "--core[ =]${CU_CORE}( |$)|OSA_CORE=${CU_CORE}( |$)")), drain its managers,"
        log "DRY RUN - wait up to ${WAIT}s for: $(hot_py busy --root "${root}" --mode "${CU_MODE}" | paste -sd';' || true)"
        log "DRY RUN - stop and restart these processes of core ${CU_CORE}: $(core_pids "${CU_CORE}" | paste -sd' ')"
        [ ${CU_HAS_ENGINE} -eq 1 ] && log "DRY RUN - and its core engine evaluator (osa_core_eval --core ${CU_CORE}: eval.off, stop, start); the shared feed, market and cron ensure line keep running"
        [ -n "${CU_NEW}" ] && log "DRY RUN - git merge --ff-only ${CU_NEW:0:8} in between"
        return 0
    fi
    flatten_window_guard
    mkdir -p "${STATE}" && chmod 700 "${STATE}" || return 1
    date > "${STATE}/core_update.${CU_CORE}"

    # 1. pause only this core
    mkdir -p "$(dirname "${CU_OFF}")"
    echo "osa_update.sh core-update pid $$ $(date)" > "${CU_OFF}"
    CU_MADE_OFF=1
    core_cron_pause || { core_resume_abort; return 1; }
    if [ ${CU_HAS_ENGINE} -eq 1 ]; then          # the shared ensure line must not start its evaluator meanwhile
        out=$("${ENGINE_TOOL}" off "${CU_CORE}" "osa_update.sh-core-update" 2>&1) && CU_ENGINE=1
        log "${out}"
    fi
    "${SIP_MANAGER}" --core "${CU_CORE}" drain >> "${LOGFILE}" 2>&1
    "${TRADER_MANAGER}" --core "${CU_CORE}" --mode "${CU_MODE}" drain >> "${LOGFILE}" 2>&1
    log "Paused core ${CU_CORE} (managers.off, drain); main paper and the other cores keep running"

    # 2. its in-flight cycle finishes
    deadline=$(( $(date +%s) + WAIT ))
    while busy=$(hot_py busy --root "${root}" --mode "${CU_MODE}"); [ -n "${busy}" ]; do
        if [ $(date +%s) -ge ${deadline} ]; then
            if printf '%s\n' "${busy}" | grep -q '^trader'; then
                log "ERROR - core ${CU_CORE}'s trader run did not finish in ${WAIT}s (${busy//$'\n'/; }): update aborted,"
                log "        the core resumed as it was"
                core_resume_abort
                return 1
            fi
            log "Its SIP run did not finish in ${WAIT}s (${busy//$'\n'/; }): stopped with the manager (it runs again on the next snapshot)"
            break
        fi
        sleep 2
    done
    [ -z "${busy}" ] && log "No run of core ${CU_CORE} in flight"

    # 3. stop the core's managers, then anything of the core still running
    "${CORE_TOOL}" managers stop "${CU_CORE}" --mode "${CU_MODE}" 2>&1 | tee -a "${LOGFILE}"
    for (( left=GRACE; left > 0; left-- )); do
        [ -z "$(core_pids "${CU_CORE}")" ] && break
        sleep 1
    done
    pids=$(core_pids "${CU_CORE}")
    if [ -n "${pids}" ]; then
        log "Stopping what is left of core ${CU_CORE}: $(echo ${pids})"
        kill -INT ${pids} 2>/dev/null
        for (( left=10; left > 0; left-- )); do any_alive ${pids} || break; sleep 1; done
        kill -TERM ${pids} 2>/dev/null
        for (( left=10; left > 0; left-- )); do any_alive ${pids} || break; sleep 1; done
        for pid in ${pids}; do alive ${pid} && kill -KILL ${pid} 2>/dev/null; done
    fi
    if [ "${CU_ENGINE}" = 1 ]; then
        log "Stopping core ${CU_CORE}'s engine evaluator (safe to abort; the feed and the market writer keep running)"
        "${ENGINE_TOOL}" stop "${CU_CORE}" 2>&1 | tee -a "${LOGFILE}"
    fi

    # 4. the pull (exactly the classified commit)
    rc=0
    if [ -n "${CU_NEW}" ]; then
        git -C "${REPO_REAL}" merge --ff-only "${CU_NEW}" 2>&1 | tee -a "${LOGFILE}"
        if [ ${PIPESTATUS[0]} -eq 0 ]; then
            log "Pulled to $(git -C "${REPO_REAL}" log -1 --format='%h %s')"
        else
            log "ERROR - the fast-forward failed: core ${CU_CORE} restarts on the old code"
            rc=1
        fi
    fi

    # 5. restart only this core, unpause
    since=$(date +%s.%N)
    rm -f "${CU_OFF}"
    core_cron_resume
    if node_gate_allows osa_trader_manager.sh; then
        "${CORE_TOOL}" managers ensure "${CU_CORE}" --mode "${CU_MODE}" 2>&1 | tee -a "${LOGFILE}"
        log "Restarted core ${CU_CORE}'s managers: $(core_pids "${CU_CORE}" | paste -sd' ')"
    else
        log "Node gate refused: core ${CU_CORE} is not started here (production's managers start it once the gate allows)"
    fi
    if [ "${CU_ENGINE}" = 1 ]; then
        "${ENGINE_TOOL}" on "${CU_CORE}" >> "${LOGFILE}" 2>&1
        if [ -f "${ENGINE_DIR}/engine.off" ]; then
            log "Core engine is off (engine.off): core ${CU_CORE}'s evaluator is not started"
        elif node_gate_allows osa_core_engine.sh; then
            "${ENGINE_TOOL}" start "${CU_CORE}" 2>&1 | tee -a "${LOGFILE}"
        else
            log "Node gate refused: core ${CU_CORE}'s evaluator is not started here (the cron ensure line starts it once the gate allows)"
        fi
    fi
    rm -f "${STATE}/core_update.${CU_CORE}"

    # 6. the first run after the restart
    if [ ${VERIFY_WAIT} -gt 0 ]; then
        log "Waiting up to ${VERIFY_WAIT}s for core ${CU_CORE}'s first trader run after the restart ..."
        out=$(hot_py first-run --root "${root}" --mode "${CU_MODE}" --since "${since}" --timeout "${VERIFY_WAIT}")
        case $? in
            0) log "VERIFIED - first run after the restart: ${out}" ;;
            1) log "ERROR - the first run after the restart failed: ${out}"; rc=1 ;;
            *) log "NOT VERIFIED - no trader run in ${VERIFY_WAIT}s (outside 4:00-19:50 none runs): check later with"
               log "    osa_trader_manager.sh --core ${CU_CORE} --mode ${CU_MODE} history"
               [ ${rc} -eq 0 ] && rc=2 ;;
        esac
    fi
    log "core-update of ${CU_CORE} finished with exit code ${rc} (log ${LOGFILE})"
    return ${rc}
}

log "OSA update helper: ${CMD} at $(date +"%m/%d/%Y %I:%M:%S %p %Z")"
case "${CMD}" in
    status)
        do_status
        ;;
    stop)
        do_stop || exit 1
        [ ${DRY_RUN} -eq 0 ] && log "Install the code now, then run: $(basename -- "${SELF}") start"
        ;;
    start)
        do_start || exit 1
        ;;
    core-update)
        do_core_update
        exit $?
        ;;
    update)
        do_stop || exit 1
        [ ${DRY_RUN} -eq 1 ] && exit 0
        RC=0
        if [ ${PULL} -eq 1 ]; then
            do_pull || RC=1
        fi
        do_start || RC=1      # restart even after a failed pull, so the models keep running
        log "Update finished with exit code ${RC} (log ${LOGFILE})"
        exit ${RC}
        ;;
esac
exit 0
