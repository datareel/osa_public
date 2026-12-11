#!/bin/bash
#
# hot_install - install a tested commit while production keeps trading (the owner, 11/11: "fix bugs and add features
# in real time and keep production moving"). Rebuilds only the touched C++ programs in the build clone, swaps each one
# atomically into cpp/bin (X.new + mv), restarts only the affected managers, one at a time, between SIP runs / trader
# cycles and outside the no-switch windows, checks each one's health and rolls everything back by itself when a check
# fails. The osa_public twin of osa_prod's automate/osa_steps/hot_install.sh (both ported from open_stock's, 11/11):
# the same commands, files and checks, adapted to osa_public's managers (Python, or their C++ builds when
# osa_manager_select.sh picks C++: a manager restart runs the new Python code and the rebuilt binary either way).
# docs/automation/osa_hot_update.md.
# STEP_ABOUT=hot install a tested rev: rebuild the touched binaries, restart only those managers, auto-rollback
# STEP_LATE_OK=30
# STEP_TIMEOUT=5400
# STEP_NO_SWITCH=1
#
#   hot_install.sh --rev SHA --targets LIST [--dry-run] [--health-wait SEC] [--run-wait SEC] [--idle-wait SEC]
#   hot_install.sh --mark-tested SHA --note TEXT [--by NAME]
#   hot_install.sh --rollback BACKUP_DIR [--dry-run] [--health-wait SEC] [--idle-wait SEC]
#   hot_install.sh --targets-table
#
#     --rev          the commit to install: on <remote>/master and a fast-forward of the live HEAD
#     --targets      comma list (one at a time, in this order):
#                      sip_manager  news_manager  trader:paper (any mode but live)  regression:sip|sip_trader
#                      hold:tam|fam  core_engine:feed|market|<core>
#                      bin:<program> (a per-run program of cpp/bin, rebuilt, no restart)
#                      none (a code-only pull: the per-run Python / shell code is used at its next run)
#     --health-wait  seconds for a restarted manager's new pid + status (default 90)
#     --run-wait     seconds for the first SIP run / trader cycle after a restart to finish (default 1500); when the
#                    manager's next run is due later than that, only the pid / status / fallback checks apply
#     --idle-wait    seconds to wait for a quiet moment before a restart (default 900): no SIP run, the manager's own
#                    child done, not in a no-switch window; the trader also its next cycle >= 60 s away and flat or
#                    with exits working (osa_trader.sh check: no positions, or a working order for each one)
#     --mark-tested  write the test marker $OSAetc/osa_steps/tested/<sha> (what was tested, by whom): an install
#                    without one is refused
#     --rollback     the one-line rollback of an install: the backup's binaries back (atomic), git reset --keep to
#                    its head, its targets restarted on the old binaries (the same quiet-moment and health checks)
#
#   1. pre-checks (exit 2, nothing changed): the targets are known; the no-switch windows, cron paused by
#      osa_update.sh, the node gate (as halt / resume); the live checkout is on master and clean (untracked files
#      allowed); the rev is on <remote>/master and fast-forwards from HEAD; a test marker for the rev exists; a trader
#      target's account is flat or has its exits working
#   2. backup: $OSAetc/osa_steps/backups/hot_<stamp>/ (head, the touched binaries, their md5s)
#   3. build each binary in the build clone ($HOT_BUILD_CLONE, default ~/build/hot/osa_public: a clone of the live
#      checkout, detached at the rev): cmake -S cpp -B cpp/build -DOSA_BIN_DIR=<clone>/cpp/bin, --target <bin> -j2 at
#      nice 19 + ionice -c3. Never in the live cpp/ (the CMake programs write straight into bin/). A failed build
#      stops here: nothing in production changed.
#   4. git merge --ff-only <rev> in the live checkout (after the fetch: git pull --ff-only <remote> master up to the rev)
#   5. per binary: install -m755 -> cpp/bin/<bin>.new, mv -f over cpp/bin/<bin> (a running process keeps its old
#      file; the path never holds a partial file)
#   6. per target, ONE AT A TIME: wait for the quiet moment (--idle-wait), then the manager's own stop --wait 30 +
#      start; then health (a new pid, status OK, no new $OSAvar/osa_manager/*.fallback, sip_manager: the next run ok,
#      trader: the next cycle ok)
#   7. a failed check -> ROLLBACK of everything: the backed-up binaries back (atomic), git reset --keep to the old
#      HEAD when it moved, the restarted targets restarted again (last first), the step fails with the reason
#   8. a summary: per target the old / new pid, the binary md5 before / after, the timings, and the rollback line
# A second run for the same rev and targets finds it installed and does nothing.
# Exit 0 done, 1 failed (rolled back), 2 refused, 64 bad options.

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

source "$(dirname "$0")/_lib.sh"
REPO=${OSA_PUBLIC_REPO}
GIT_REMOTE=${HOT_REMOTE:-$(steps_git_remote "${REPO}")}   # $OSA_GIT_REMOTE, else origin, else the first remote
BRANCH=${HOT_BRANCH:-master}
AUTOMATE=${HOT_AUTOMATE:-${REPO}/automate}
CPP_BIN=${REPO}/cpp/bin
BUILD_CLONE=${HOT_BUILD_CLONE:-${HOME}/build/hot/osa_public}
CMAKE=${HOT_CMAKE:-cmake}
JOBS=${HOT_JOBS:-2}
POLL=${HOT_POLL:-5}
TRADER_MARGIN=${HOT_TRADER_MARGIN:-60}
FALLBACK_DIR=${OSAvar}/osa_manager
SELF=$(cd "$(dirname "$0")" && pwd)/$(basename "$0")
REV=
TARGETS=
HEALTH_WAIT=90
RUN_WAIT=1500
IDLE_WAIT=900
MARK=
NOTE=
ROLLBACK_DIR=
BY=${USER:-unknown}

# target -> binary (cpp/bin) and CMake target (the same name), restart script + its arguments, kind. osa_public's
# managers are Python with a C++ build (osa_manager_select.sh); the hold managers and the feeder are Python only (no
# binary: the restart runs the new code)
#   kind: sip = a manager (wait for no SIP run and its own child); trader = also no cycle due, flat or exits working;
#   engine = osa_core_engine.sh stop/start NAME; none = no restart
target_table() {   # target_table TARGET -> sets T_BIN T_CMAKE T_SCRIPT T_ARGS T_KIND, rc 1 unknown
    T_BIN=; T_CMAKE=; T_SCRIPT=; T_ARGS=; T_KIND=
    case "$1" in
        none)               T_KIND=none ;;
        sip_manager)        T_BIN=osa_sip_manager;            T_SCRIPT=osa_sip_manager.sh;    T_KIND=sip ;;
        news_manager)       T_BIN=osa_news_manager;           T_SCRIPT=osa_news_manager.sh;   T_KIND=sip ;;
        trader:live)        return 1 ;;   # never the live account
        trader:*)           [[ "${1#*:}" =~ ^[a-z_]+$ ]] || return 1
                            T_BIN=osa_sip_trader_manager;     T_SCRIPT=osa_trader_manager.sh
                            T_ARGS="--mode ${1#*:}";          T_KIND=trader ;;
        regression:sip|regression:sip_trader)
                            T_BIN=osa_sip_regression_manager; T_SCRIPT=osa_sip_regression_manager.sh
                            T_ARGS="--model ${1#*:}";         T_KIND=sip ;;
        hold:tam|hold:fam)                                    T_SCRIPT=osa_hold_manager.sh
                            T_ARGS="--model ${1#*:}";         T_KIND=sip ;;
        core_engine:feed)                                     T_SCRIPT=osa_core_engine.sh; T_ARGS=feed;   T_KIND=engine ;;
        core_engine:market) T_BIN=osa_market;                 T_SCRIPT=osa_core_engine.sh; T_ARGS=market; T_KIND=engine ;;
        core_engine:*)      [[ "${1#*:}" =~ ^[A-Za-z0-9_]+$ ]] || return 1
                            T_BIN=osa_core_eval;              T_SCRIPT=osa_core_engine.sh; T_ARGS=${1#*:}; T_KIND=engine ;;
        bin:*)              [[ "${1#*:}" =~ ^[a-z][a-z0-9_]*$ ]] || return 1
                            T_BIN=${1#*:};                    T_KIND=none ;;
        *) return 1 ;;
    esac
    T_CMAKE=${T_BIN}
}

while [ $# -gt 0 ]; do
    case "$1" in
        --dry-run) DRY_RUN=1; shift ;;
        --rev) REV=$2; shift 2 ;;
        --targets) TARGETS=$2; shift 2 ;;
        --health-wait) HEALTH_WAIT=$2; shift 2 ;;
        --run-wait) RUN_WAIT=$2; shift 2 ;;
        --idle-wait) IDLE_WAIT=$2; shift 2 ;;
        --mark-tested) MARK=$2; shift 2 ;;
        --note) NOTE=$2; shift 2 ;;
        --by) BY=$2; shift 2 ;;
        --rollback) ROLLBACK_DIR=$2; shift 2 ;;
        --targets-table)
            for t in none sip_manager news_manager trader:paper regression:sip regression:sip_trader hold:tam hold:fam \
                     core_engine:feed core_engine:market core_engine:main bin:osa_sip_run; do
                target_table ${t}
                printf '%-24s binary %-28s restart %s\n' "${t}" "${T_BIN:--}" \
                    "$([ -n "${T_SCRIPT}" ] && echo "${T_SCRIPT} ${T_ARGS} (${T_KIND})" || echo -)"
            done; exit 0 ;;
        -h|--help) sed -n '2,/^# Exit 0/s/^# \{0,1\}//p' "$0"; exit 0 ;;
        *) echo "unknown option $1"; exit 64 ;;
    esac
done
for v in HEALTH_WAIT RUN_WAIT IDLE_WAIT; do [[ "${!v}" =~ ^[0-9]+$ ]] || { echo "bad ${v} ${!v}"; exit 64; }; done

G() { git -C "${REPO}" "$@"; }
md5() { [ -f "$1" ] && md5sum "$1" | awk '{print $1}' || echo absent; }
now_s() { date +%s; }
jv() { jq -r "$@" 2> /dev/null; }   # jv [jq args] FILTER < json: the value, nothing for null / false / bad JSON

# --- --mark-tested
if [ -n "${MARK}" ]; then
    [ -n "${NOTE}" ] || { echo "--mark-tested needs --note TEXT (what was tested)"; exit 64; }
    full=$(G rev-parse -q --verify "${MARK}^{commit}" 2>/dev/null) || { G fetch -q "${GIT_REMOTE}" 2>/dev/null; full=$(G rev-parse -q --verify "${MARK}^{commit}" 2>/dev/null); }
    [ -n "${full}" ] || { echo "unknown commit ${MARK}"; exit 64; }
    mkdir -p "${STEPS_DIR}/tested"
    jq -n --indent 1 --arg sha "${full}" --arg note "${NOTE}" --arg by "${BY}" --arg time "$(steps_clock '+%F %T')" \
        --arg host "$(hostname -s)" '{sha: $sha, note: $note, by: $by, time: $time, host: $host}' \
        > "${STEPS_DIR}/tested/${full}.tmp" && mv -f "${STEPS_DIR}/tested/${full}.tmp" "${STEPS_DIR}/tested/${full}"
    echo "marked tested: ${full} (${NOTE}, by ${BY})"
    exit 0
fi

if [ -n "${ROLLBACK_DIR}" ]; then
    [ -f "${ROLLBACK_DIR}/head" ] && [ -f "${ROLLBACK_DIR}/install" ] || { echo "not a hot_install backup: ${ROLLBACK_DIR}"; exit 64; }
    read -r _ TARGETS < "${ROLLBACK_DIR}/install"
elif [ -z "${REV}" ] || [ -z "${TARGETS}" ]; then
    echo "need --rev SHA and --targets LIST (or --mark-tested SHA --note TEXT, or --rollback BACKUP_DIR)"; exit 64
fi
LIST=()
for t in ${TARGETS//,/ }; do
    target_table "${t}" || { echo "unknown target ${t} (hot_install.sh --targets-table)"; exit 64; }
    [ "${t}" == "none" ] || LIST+=("${t}")
done

# --- the manager helpers
status_json() {   # status_json TARGET
    target_table "$1"
    if [ "${T_KIND}" == "engine" ]; then "${AUTOMATE}/${T_SCRIPT}" status --json 2>/dev/null
    else "${AUTOMATE}/${T_SCRIPT}" ${T_ARGS} status --json 2>/dev/null; fi
}
cur_pid() {   # the running manager's pid, or nothing
    target_table "$1"
    if [ "${T_KIND}" == "engine" ]; then status_json "$1" | jv --arg n "${T_ARGS}" '.[$n].pid // empty'
    else status_json "$1" | jv 'if .manager_running then .pid // empty else empty end'; fi
}
status_ok() {
    target_table "$1"
    if [ "${T_KIND}" == "engine" ]; then [ -n "$(cur_pid "$1")" ]
    else "${AUTOMATE}/${T_SCRIPT}" ${T_ARGS} status > /dev/null 2>&1; fi
}
restart_target() {
    target_table "$1"
    if [ "${T_KIND}" == "engine" ]; then
        say "run: ${T_SCRIPT} stop ${T_ARGS}; ${T_SCRIPT} start ${T_ARGS}"
        "${AUTOMATE}/${T_SCRIPT}" stop ${T_ARGS} 2>&1 | sed 's/^/    /'
        "${AUTOMATE}/${T_SCRIPT}" start ${T_ARGS} 2>&1 | sed 's/^/    /'
    else
        say "run: ${T_SCRIPT} ${T_ARGS} stop --wait 30; ${T_SCRIPT} ${T_ARGS} start"
        "${AUTOMATE}/${T_SCRIPT}" ${T_ARGS} stop --wait 30 2>&1 | sed 's/^/    /'
        "${AUTOMATE}/${T_SCRIPT}" ${T_ARGS} start 2>&1 | sed 's/^/    /'
    fi
}
sip_busy() {   # a SIP run is in progress (the SIP manager's own or an external one)
    [ -n "$("${AUTOMATE}/osa_sip_manager.sh" status --json 2>/dev/null | jv 'if (.run or .external) then 1 else empty end')" ]
}
# The trader rule: a trader manager is switched only when its account is flat or has its exits working (a working
# order at the broker for each position). Read-only: osa_trader.sh check --mode M. Sets FLAT_NOTE.
trader_flat_ok() {   # trader_flat_ok MODE -> 0 ok
    local out pos ord
    out=$("${TRADER}" check --mode "$1" 2>&1)
    pos=$(printf '%s\n' "${out}" | sed -n 's/.*, \([0-9][0-9]*\) positions, kill switch.*/\1/p' | head -1)
    ord=$(printf '%s\n' "${out}" | sed -n 's/.*open orders at [A-Za-z]*: \([0-9][0-9]*\).*/\1/p' | head -1)
    if [ -z "${pos}" ]; then FLAT_NOTE="the flat check (osa_trader.sh check --mode $1) was not understood"; return 1; fi
    if [ "${pos}" -eq 0 ]; then FLAT_NOTE="flat"; return 0; fi
    if [ -n "${ord}" ] && [ "${ord}" -ge "${pos}" ]; then FLAT_NOTE="${pos} position(s), ${ord} working order(s): exits working"; return 0; fi
    FLAT_NOTE="${pos} position(s) but ${ord:-no} working order(s): not flat and the exits are not all working"
    return 1
}
busy_why() {   # busy_why TARGET -> the reason it is not a quiet moment on stdout (rc 0), rc 1 quiet
    local t=$1 js w now
    target_table "${t}"
    [ "${T_KIND}" == "none" ] && return 1
    if w=$(steps_no_switch_window); then echo "inside the no-switch window ${w}"; return 0; fi
    sip_busy && { echo "a SIP run"; return 0; }
    [ "${T_KIND}" == "engine" ] && return 1
    js=$(status_json "${t}")
    [ -n "$(jv 'if .child then 1 else empty end' <<< "${js}")" ] && { echo "its own run (child)"; return 0; }
    if [ "${T_KIND}" == "trader" ]; then
        now=$(now_s)
        [ -n "$(jv --argjson now ${now} --argjson m ${TRADER_MARGIN} \
              'if ((.next_cycle // 0) > $now and (.next_cycle - $now) < $m) then 1 else empty end' <<< "${js}")" ] \
            && { echo "the next trader cycle is < ${TRADER_MARGIN} s away"; return 0; }
        trader_flat_ok "${T_ARGS#--mode }" || { echo "${FLAT_NOTE}"; return 0; }
    fi
    return 1
}
wait_idle() {   # wait_idle TARGET SEC -> 0 quiet, 1 not in time (IDLE_WHY says why)
    local t=$1 until=$(( $(now_s) + $2 ))
    while :; do
        IDLE_WHY=$(busy_why "${t}") || return 0
        [ $(now_s) -ge ${until} ] && return 1
        sleep "${POLL}"
    done
}
wait_new_pid() {   # wait_new_pid TARGET OLDPID SEC -> the new pid on stdout
    local until=$(( $(now_s) + $3 )) p
    while :; do
        p=$(cur_pid "$1")
        [ -n "${p}" ] && [ "${p}" != "$2" ] && { echo "${p}"; return 0; }
        [ $(now_s) -ge ${until} ] && return 1
        sleep "${POLL}"
    done
}
fallbacks() { ls -1 "${FALLBACK_DIR}"/*.fallback 2>/dev/null | while read -r f; do echo "${f} $(stat -c %Y "${f}")"; done; }
wait_first_run() {   # wait_first_run TARGET SINCE -> 0 ok / skipped (HEALTH_NOTE says), 1 failed (HEALTH_NOTE why)
    local t=$1 since=$2 until=$(( $(now_s) + RUN_WAIT )) js due res what=run
    target_table "${t}"
    [ "${T_KIND}" == "trader" ] && what=cycle
    while :; do
        js=$(status_json "${t}")
        if [ "${T_KIND}" == "trader" ]; then
            res=$(jv --argjson s "${since}" 'if (.last and .last.kind == "cycle" and (.last.start // 0) >= $s) then .last.result else empty end' <<< "${js}")
            due=$(jv '.next_cycle // empty | floor' <<< "${js}")
        else
            res=$(jv --argjson s "${since}" 'if (.last and (.last.start // 0) >= $s) then .last.result else empty end' <<< "${js}")
            due=$(jv 'if (.next and (.run | not)) then .next.time | floor else empty end' <<< "${js}")
        fi
        if [ -n "${res}" ]; then
            [ "${res}" == "ok" ] && { HEALTH_NOTE="first ${what} ok"; return 0; }
            HEALTH_NOTE="the first ${what} after the restart: ${res}"; return 1
        fi
        if [ -n "${due}" ] && [ "${due}" -gt "${until}" ]; then
            HEALTH_NOTE="no ${what} due within ${RUN_WAIT} s (next $(date -d @${due} +%H:%M)): pid / status checks only"; return 0
        fi
        [ $(now_s) -ge ${until} ] && { HEALTH_NOTE="no finished ${what} within ${RUN_WAIT} s"; return 1; }
        sleep "${POLL}"
    done
}

# --- rollback (everything this run changed, or with --rollback everything the backup's install changed)
SWAPPED=()
RESTARTED=()
declare -A MD5_OLD MD5_NEW
rollback() {   # rollback REASON
    local reason=$1 b t i op np
    say "ROLLBACK - ${reason}"
    for b in "${SWAPPED[@]}"; do
        if [ ${DRY_RUN} -eq 1 ]; then say "DRY RUN - would put back ${b} from ${BK}/bin (md5 ${MD5_OLD[$b]})"; continue; fi
        if [ -f "${BK}/bin/${b}" ]; then
            cp -p "${BK}/bin/${b}" "${CPP_BIN}/.${b}.rollback" && mv -f "${CPP_BIN}/.${b}.rollback" "${CPP_BIN}/${b}"
        else
            rm -f "${CPP_BIN}/${b}"
        fi
        [ "$(md5 "${CPP_BIN}/${b}")" == "${MD5_OLD[$b]}" ] && done_ "rollback: ${b} restored (md5 ${MD5_OLD[$b]})" \
            || fail "rollback: ${b} NOT restored (md5 $(md5 "${CPP_BIN}/${b}"), wanted ${MD5_OLD[$b]}): copy ${BK}/bin/${b} by hand"
    done
    if [ "$(G rev-parse HEAD)" != "${OLD_HEAD}" ]; then
        if [ ${DRY_RUN} -eq 1 ]; then say "DRY RUN - would run: git reset --keep ${OLD_HEAD:0:12}"
        else
            G reset -q --keep "${OLD_HEAD}" && [ "$(G rev-parse HEAD)" == "${OLD_HEAD}" ] \
                && done_ "rollback: HEAD back to ${OLD_HEAD:0:12}" || fail "rollback: HEAD NOT back to ${OLD_HEAD:0:12}: git reset --keep ${OLD_HEAD} by hand"
        fi
    fi
    for (( i=${#RESTARTED[@]}-1; i>=0; i-- )); do
        t=${RESTARTED[$i]}
        target_table "${t}"
        [ -n "${T_SCRIPT}" ] || continue
        if [ ${DRY_RUN} -eq 1 ]; then say "DRY RUN - would restart ${t} on the old binary (${T_SCRIPT} ${T_ARGS})"; continue; fi
        if [ "${t}" != "${FAILED_TARGET}" ] && ! wait_idle "${t}" "${IDLE_WAIT}"; then
            fail "rollback: ${t} left on the new binary (no quiet moment in ${IDLE_WAIT} s: ${IDLE_WHY}): restart it by hand"
            continue
        fi
        op=$(cur_pid "${t}")
        restart_target "${t}"
        np=$(wait_new_pid "${t}" "${op}" "${HEALTH_WAIT}")
        [ -n "${np}" ] && status_ok "${t}" && done_ "rollback: ${t} restarted on the old binary (pid ${op:-none} -> ${np})" \
            || fail "rollback: ${t} did not come back healthy after the rollback restart: look at it NOW"
    done
    if [ -n "${ROLLBACK_DIR}" ]; then
        [ ${STEP_FAILS} -eq 0 ] && done_ "rolled back by hand to ${OLD_HEAD:0:12} (${BK})"
        steps_write_summary
        [ ${STEP_FAILS} -eq 0 ]; exit $?
    fi
    fail "ROLLED BACK: ${reason}"
    steps_write_summary
    exit 1
}

say "start ($([ -n "${ROLLBACK_DIR}" ] && echo "rollback of ${ROLLBACK_DIR}" || echo "rev ${REV}"), targets ${TARGETS}$([ ${DRY_RUN} -eq 1 ] && echo ', DRY RUN'))"
steps_switch_guards

# one hot install at a time
mkdir -p "${OSAvar}/osa_steps"
exec 9> "${OSAvar}/osa_steps/hot_install.lock"
flock -n 9 || { say "REFUSED - another hot_install is running"; exit 2; }

refuse() { say "REFUSED - $*"; SUMMARY+=("REFUSED $*"); STEP_FAILS=1; steps_write_summary; exit 2; }
G rev-parse --git-dir > /dev/null 2>&1 || refuse "${REPO} is not a git checkout"

# --- the one-line rollback of an earlier install
if [ -n "${ROLLBACK_DIR}" ]; then
    BK=${ROLLBACK_DIR}
    OLD_HEAD=$(cat "${BK}/head")
    G merge-base --is-ancestor "${OLD_HEAD}" HEAD || refuse "the backup's head ${OLD_HEAD:0:12} is not an ancestor of the live HEAD"
    DIRTY=$(G status --porcelain --untracked-files=no)
    [ -z "${DIRTY}" ] || refuse "the live checkout has local changes to tracked files: $(echo ${DIRTY} | head -c 300)"
    while read -r b m; do
        [ -n "${b}" ] || continue
        MD5_OLD[$b]=${m}; SWAPPED+=("${b}")
    done < "${BK}/md5"
    RESTARTED=("${LIST[@]}")
    FAILED_TARGET=
    rollback "by hand (--rollback ${BK})"
fi

# --- 1. pre-checks
[ "$(G symbolic-ref -q --short HEAD)" == "${BRANCH}" ] || refuse "the live checkout is not on ${BRANCH} ($(G symbolic-ref -q --short HEAD || echo detached))"
DIRTY=$(G status --porcelain --untracked-files=no)
[ -z "${DIRTY}" ] || refuse "the live checkout has local changes to tracked files: $(echo ${DIRTY} | head -c 300)"
if [ ${DRY_RUN} -eq 1 ]; then
    say "DRY RUN - no fetch: checking against the last fetched ${GIT_REMOTE}/${BRANCH}"
else
    G fetch -q "${GIT_REMOTE}" || refuse "git fetch ${GIT_REMOTE} failed"
fi
OLD_HEAD=$(G rev-parse HEAD)
SHA=$(G rev-parse -q --verify "${REV}^{commit}") || refuse "unknown commit ${REV} (not fetched from ${GIT_REMOTE}?)"
G merge-base --is-ancestor "${SHA}" "${GIT_REMOTE}/${BRANCH}" || refuse "${SHA:0:12} is not on ${GIT_REMOTE}/${BRANCH}"
G merge-base --is-ancestor "${OLD_HEAD}" "${SHA}" || refuse "${SHA:0:12} does not fast-forward from the live HEAD ${OLD_HEAD:0:12}"
[ -f "${STEPS_DIR}/tested/${SHA}" ] || refuse "no test marker ${STEPS_DIR}/tested/${SHA} (hot_install.sh --mark-tested ${SHA:0:12} --note \"what was tested\")"
done_ "1. pre-checks: ${OLD_HEAD:0:12} -> ${SHA:0:12} fast-forward, tested ($(jv '.note // empty' < "${STEPS_DIR}/tested/${SHA}"))"
DONE_MARK=${STEPS_DIR}/hot_installed/${SHA}.$(echo "${TARGETS}" | tr -c 'A-Za-z0-9_\n' '_')
if [ "${OLD_HEAD}" == "${SHA}" ] && [ -f "${DONE_MARK}" ]; then
    done_ "already installed (${DONE_MARK}): nothing to do"
    steps_write_summary; exit 0
fi
for t in "${LIST[@]}"; do
    target_table "${t}"
    if [ "${T_KIND}" == "trader" ]; then
        trader_flat_ok "${T_ARGS#--mode }" || refuse "${t}: ${FLAT_NOTE} (the trader is switched only flat or with its exits working)"
        done_ "1. ${t}: ${FLAT_NOTE}"
    fi
done
CHANGED=$(G diff --name-only "${OLD_HEAD}" "${SHA}" | wc -l)
say "   ${CHANGED} tracked file(s) change"

BINS=()   # the binaries to rebuild, once each
for t in "${LIST[@]}"; do
    target_table "${t}"
    [ -n "${T_BIN}" ] && [[ ! " ${BINS[*]} " =~ " ${T_BIN} " ]] && BINS+=("${T_BIN}")
done

if [ ${DRY_RUN} -eq 1 ]; then
    say "DRY RUN - would back up HEAD ${OLD_HEAD:0:12} and ${BINS[*]:-no binaries} into ${STEPS_DIR}/backups/hot_<stamp>/"
    for b in "${BINS[@]}"; do say "DRY RUN - would build ${b} at ${SHA:0:12} in ${BUILD_CLONE}/cpp/build and swap it into ${CPP_BIN}/${b} (md5 now $(md5 ${CPP_BIN}/${b}))"; done
    say "DRY RUN - would run: git merge --ff-only ${SHA:0:12}"
    for t in "${LIST[@]}"; do
        target_table "${t}"
        [ -n "${T_SCRIPT}" ] && say "DRY RUN - would restart ${t}: ${T_SCRIPT} ${T_ARGS} (wait: ${T_KIND}), then the health checks"
    done
    steps_write_summary; exit 0
fi

# --- 2. backup
BK=${STEPS_DIR}/backups/hot_$(steps_clock +%Y%m%d_%H%M%S)${OSA_STEP_ID:+_step${OSA_STEP_ID}}
mkdir -p "${BK}/bin" && chmod 700 "${STEPS_DIR}/backups" "${BK}"
echo "${OLD_HEAD}" > "${BK}/head"
echo "${SHA} ${TARGETS}" > "${BK}/install"
: > "${BK}/md5"
for b in "${BINS[@]}"; do
    MD5_OLD[$b]=$(md5 "${CPP_BIN}/${b}")
    [ -f "${CPP_BIN}/${b}" ] && cp -p "${CPP_BIN}/${b}" "${BK}/bin/${b}"
    echo "${b} ${MD5_OLD[$b]}" >> "${BK}/md5"
done
done_ "2. backup ${BK} (head ${OLD_HEAD:0:12}, ${BINS[*]:-no binaries})"

# --- 3. build in the build clone, never in the live checkout
T0=$(now_s)
if [ ${#BINS[@]} -gt 0 ]; then
    if [ ! -d "${BUILD_CLONE}/.git" ]; then
        mkdir -p "$(dirname "${BUILD_CLONE}")"
        git clone -q --no-checkout "${REPO}" "${BUILD_CLONE}" > "${BK}/build_clone.log" 2>&1 \
            || { fail "3. git clone of the build clone ${BUILD_CLONE} failed: nothing installed, production unchanged"; steps_write_summary; exit 1; }
    fi
    # the live checkout's fetched <remote>/master holds the rev; unchanged files keep their mtimes (incremental build)
    if ! { git -C "${BUILD_CLONE}" fetch -q "${REPO}" "+refs/remotes/${GIT_REMOTE}/${BRANCH}:refs/hot/${BRANCH}" \
           && git -C "${BUILD_CLONE}" checkout -q -f --detach "${SHA}" && git -C "${BUILD_CLONE}" clean -fdq \
           && [ "$(git -C "${BUILD_CLONE}" rev-parse HEAD)" == "${SHA}" ]; } >> "${BK}/build_clone.log" 2>&1; then
        fail "3. the build clone ${BUILD_CLONE} could not check out ${SHA:0:12} (${BK}/build_clone.log): nothing installed, production unchanged"
        steps_write_summary; exit 1
    fi
    BD=${BUILD_CLONE}/cpp/build
    OUT=${BUILD_CLONE}/cpp/bin
    mkdir -p "${OUT}"
    for b in "${BINS[@]}"; do
        say "3. build ${b} in ${BD}"
        rm -f "${OUT}/${b}"
        if ! { nice -n 19 ionice -c3 ${CMAKE} -S "${BUILD_CLONE}/cpp" -B "${BD}" -DCMAKE_BUILD_TYPE=Release -DOSA_BIN_DIR="${OUT}" > "${BK}/build_${b}.log" 2>&1 \
               && nice -n 19 ionice -c3 ${CMAKE} --build "${BD}" --target "${b}" -j"${JOBS}" >> "${BK}/build_${b}.log" 2>&1; } \
           || [ ! -s "${OUT}/${b}" ]; then
            tail -20 "${BK}/build_${b}.log" | sed 's/^/    build: /'
            fail "3. the build of ${b} failed (${BK}/build_${b}.log): nothing installed, production unchanged"
            steps_write_summary; exit 1
        fi
        MD5_NEW[$b]=$(md5 "${OUT}/${b}")
    done
    done_ "3. built ${BINS[*]} in $(( $(now_s) - T0 )) s"
fi

# --- 4. the code
if [ "${OLD_HEAD}" != "${SHA}" ]; then
    if G merge -q --ff-only "${SHA}" && [ "$(G rev-parse HEAD)" == "${SHA}" ]; then
        done_ "4. git merge --ff-only ${SHA:0:12} (${CHANGED} file(s))"
    else
        rollback "git merge --ff-only ${SHA:0:12} failed"
    fi
else
    done_ "4. the live checkout is already at ${SHA:0:12}"
fi

# --- 5. atomic swaps
for b in "${BINS[@]}"; do
    if install -m755 "${OUT}/${b}" "${CPP_BIN}/${b}.new" && mv -f "${CPP_BIN}/${b}.new" "${CPP_BIN}/${b}"; then
        SWAPPED+=("${b}")
        [ "$(md5 "${CPP_BIN}/${b}")" == "${MD5_NEW[$b]}" ] || rollback "${b}: the installed md5 is not the built one"
        done_ "5. ${b} swapped in (md5 ${MD5_OLD[$b]} -> ${MD5_NEW[$b]})"
    else
        rm -f "${CPP_BIN}/${b}.new"; SWAPPED+=("${b}")
        rollback "${b}: install / rename into ${CPP_BIN} failed"
    fi
done
for t in "${LIST[@]}"; do
    target_table "${t}"
    E=${OSA_DEV_DATA:-${HOME}/osa_public_data}/var/osa_core_engine       # DEV's engine (osa_core_engine.sh, 12/04/2026)
    if [ "${T_BIN}" == "osa_core_eval" ] && [ -x "${E}/${T_ARGS}/bin/osa_core_eval" ]; then
        say "WARNING - core ${T_ARGS} runs its own ${E}/${T_ARGS}/bin/osa_core_eval (osa_core_engine.sh swap): cpp/bin does not reach it"
    fi
done

# --- 6. restarts, one at a time, each with its health checks
FAILED_TARGET=
for t in "${LIST[@]}"; do
    target_table "${t}"
    if [ -z "${T_SCRIPT}" ]; then done_ "6. ${t}: a per-run program, used at its next run (md5 ${MD5_NEW[${T_BIN}]})"; continue; fi
    w0=$(now_s)
    wait_idle "${t}" "${IDLE_WAIT}" || { FAILED_TARGET=${t}; rollback "${t}: no quiet moment in ${IDLE_WAIT} s (${IDLE_WHY})"; }
    w1=$(now_s)
    FB_BEFORE=$(fallbacks)
    OPID=$(cur_pid "${t}")
    RESTARTED+=("${t}")
    restart_target "${t}"
    w2=$(now_s)
    NPID=$(wait_new_pid "${t}" "${OPID}" "${HEALTH_WAIT}")
    FAILED_TARGET=${t}
    [ -n "${NPID}" ] || rollback "${t}: no new pid within ${HEALTH_WAIT} s (old ${OPID:-none})"
    status_ok "${t}" || rollback "${t}: status not OK after the restart (pid ${NPID})"
    NEWFB=$(comm -13 <(echo "${FB_BEFORE}" | sort) <(fallbacks | sort) | awk '{print $1}')
    [ -z "${NEWFB}" ] || rollback "${t}: a new fallback: ${NEWFB}"
    HEALTH_NOTE="pid / status checks"
    if [ "${t}" == "sip_manager" ] || [ "${T_KIND}" == "trader" ]; then
        wait_first_run "${t}" "${w2}" || rollback "${t}: ${HEALTH_NOTE}"
        NEWFB=$(comm -13 <(echo "${FB_BEFORE}" | sort) <(fallbacks | sort) | awk '{print $1}')
        [ -z "${NEWFB}" ] || rollback "${t}: a new fallback: ${NEWFB}"
    fi
    FAILED_TARGET=
    w3=$(now_s)
    done_ "6. ${t}: pid ${OPID:-none} -> ${NPID}, ${T_BIN:-no binary}${T_BIN:+ md5 ${MD5_OLD[${T_BIN}]} -> ${MD5_NEW[${T_BIN}]}}, waited $((w1 - w0)) s, restart $((w2 - w1)) s, health $((w3 - w2)) s (${HEALTH_NOTE})"
done

mkdir -p "$(dirname "${DONE_MARK}")"
echo "$(steps_clock '+%F %T') ${OLD_HEAD} -> ${SHA} targets ${TARGETS} backup ${BK}" > "${DONE_MARK}"
cp -p "${DONE_MARK}" "${BK}/installed"
done_ "installed ${SHA:0:12} (${TARGETS}) in $(( $(now_s) - T0 )) s; rollback: ${SELF} --rollback ${BK}"
steps_write_summary
[ ${STEP_FAILS} -eq 0 ]
