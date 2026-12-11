#!/bin/bash
#
# osa_study.sh - run a study, analysis, replay or backtest ISOLATED from production (design rule 2026-11-11:
# "All studies are put in a container and must not interfere with production or impede any production fixes").
#
#   osa_study.sh run --name NAME [--rev SHA] [--cpus 2] [--memory 6g] [--net] -- <command...>
#   osa_study.sh list                 the studies (state, cpu %, memory, age, rev)
#   osa_study.sh logs NAME            the study's output, then its guard log
#   osa_study.sh stop NAME            stop + remove the container (or unit) and its worktree; the outputs stay
#   osa_study.sh build-image          build the study image once (osa-study:<YYYYMMDD>); never in a run's path
#
# The study sees:  /osa_data    ~/osa_data, READ-ONLY, with the broker folders (trading/webull, tokens) hidden
#                  /study/src   a git worktree of osa_public at --rev (default origin/main), READ-ONLY
#                  /study/out   ~/osa_data_studies/NAME/out, the ONLY writable place (plus a private /tmp)
# Never mounted: ~/.config/osa, ~/.ssh, ~/.drsecrets, ~/.config/gxrepl or any other home path, so no broker or
# vendor call can authenticate. Network: none, unless --net (data pulls only; the broker hosts resolve to 127.0.0.1).
# Limits: --cpus 2, --memory 6g (no swap), --pids-limit 512, nice 19 + ionice idle inside (rootless podman has
# no io controller here, so idle I/O class stands in for the lowest blkio weight).
# Production always wins: a guard (one per study, started by run) pauses the study while the 1-min load > 12 or
# a SIP run is past its expected time, and resumes when clear; every pause/resume goes to NAME/guard.log.
#
# Fallback (OSA_STUDY_BACKEND=systemd, or auto when rootless podman can't apply limits): a systemd --user service
# with CPUQuota/MemoryMax/TasksMax/IOWeight/Nice/idle I/O, ReadOnlyPaths=~/osa_data, InaccessiblePaths= the key
# paths, PrivateNetwork; it runs from the same read-only worktree. See docs/automation/osa_study.md.
#
# Environment (tests set these): OSA_STUDY_ROOT (~/osa_data_studies), OSA_STUDY_DATA (~/osa_data),
#   OSA_STUDY_GIT_URL (git@git-server:osa/osa_public), OSA_STUDY_BACKEND (auto|podman|systemd),
#   OSA_STUDY_IMAGE (newest osa-study:*), OSA_STUDY_MAX_LOAD (12), OSA_STUDY_RESUME_LOAD (10),
#   OSA_STUDY_GUARD_SEC (10), OSA_STUDY_MIN_HOLD (60 s paused before a resume), OSA_STUDY_SIP_GRACE (30 s),
#   OSA_STUDY_LOADAVG (/proc/loadavg), OSA_STUDY_SIP_STATE (DATA/var/osa_sip_manager/state.json),
#   OSA_STUDY_CGROUP_ROOT (/sys/fs/cgroup), OSA_STUDY_NO_FETCH=1 (skip the git fetch).

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

export TZ=${TZ:-America/New_York}
ROOT=${OSA_STUDY_ROOT:-${HOME}/osa_data_studies}
DATA=${OSA_STUDY_DATA:-${HOME}/osa_data}
GIT_URL=${OSA_STUDY_GIT_URL:-git@git-server:osa/osa_public}
MIRROR=${ROOT}/.osa_public.git
BACKEND=${OSA_STUDY_BACKEND:-auto}
MAX_LOAD=${OSA_STUDY_MAX_LOAD:-12}
RESUME_LOAD=${OSA_STUDY_RESUME_LOAD:-10}
GUARD_SEC=${OSA_STUDY_GUARD_SEC:-10}
MIN_HOLD=${OSA_STUDY_MIN_HOLD:-60}
SIP_GRACE=${OSA_STUDY_SIP_GRACE:-30}
LOADAVG=${OSA_STUDY_LOADAVG:-/proc/loadavg}
SIP_STATE=${OSA_STUDY_SIP_STATE:-${DATA}/var/osa_sip_manager/state.json}
CG_ROOT=${OSA_STUDY_CGROUP_ROOT:-/sys/fs/cgroup}
HERE=$(cd "$(dirname "$0")" && pwd)
SELF=${HERE}/$(basename "$0")
# key / secret paths that are never mounted (and are made inaccessible on the systemd fallback)
KEY_PATHS="${HOME}/.config/osa ${HOME}/.ssh ${HOME}/.drsecrets ${HOME}/.config/gxrepl ${HOME}/.gnupg ${HOME}/.aws"
# broker hosts: blackholed when --net is on (keys are not mounted, so they could not authenticate anyway)
BROKER_HOSTS="api.webull.com api.sandbox.webull.com events-api.webull.com quotes-api.webull.com
 openapi.webull.com api.alpaca.markets paper-api.alpaca.markets api.ibkr.com api.schwabapi.com"

die()  { echo "osa_study.sh: $*" >&2; exit 1; }
now()  { date +%s; }
usage() { sed -n '3,9p' "${SELF}" | sed 's/^# \{0,1\}//'; exit "${1:-64}"; }

valid_name() { [[ "$1" =~ ^[a-z0-9][a-z0-9_.-]{0,39}$ ]]; }
sdir() { echo "${ROOT}/$1"; }
cname() { echo "osa-study-$1"; }
jget() {   # jget FILE KEY -> the value (python3, read only)
    python3 -c 'import json,sys
try: v = json.load(open(sys.argv[1])).get(sys.argv[2], "")
except Exception: v = ""
print("" if v is None else v)' "$1" "$2" 2>/dev/null
}
jset() {   # jset FILE KEY=VALUE... (numbers stay numbers; atomic rename)
    python3 - "$@" <<'EOF'
import json, os, sys
p = sys.argv[1]
try:
    d = json.load(open(p))
except Exception:
    d = {}
for kv in sys.argv[2:]:
    k, v = kv.split('=', 1)
    try:
        v = json.loads(v)
    except ValueError:
        pass
    d[k] = v
tmp = p + '.tmp'
with open(tmp, 'w') as f:
    json.dump(d, f, indent=1)
os.replace(tmp, p)
EOF
}

# ---------------------------------------------------------------------------------------------- backend choice
podman_limits_ok() {   # rootless podman on cgroup v2 with cpu, memory and pids delegated to this user's manager
    # (podman info's CgroupControllers shows its own cgroup, "[memory pids]" here, though cpu.max is applied:
    # the user manager's cgroup.controllers is what a container's scope gets)
    command -v podman >/dev/null 2>&1 || return 1
    [ "$(podman info --format '{{.Host.CgroupsVersion}}' 2>/dev/null)" = v2 ] || return 1
    local u; u=$(id -u)
    local c; c=$(cat "${CG_ROOT}/user.slice/user-${u}.slice/user@${u}.service/cgroup.controllers" 2>/dev/null)
    for need in cpu memory pids; do
        echo " ${c} " | grep -qw "${need}" || return 1
    done
}
pick_backend() {
    case "${BACKEND}" in
        podman|systemd) echo "${BACKEND}" ;;
        auto) if podman_limits_ok; then echo podman
              elif command -v systemd-run >/dev/null 2>&1; then echo systemd
              else echo none; fi ;;
        *) die "OSA_STUDY_BACKEND must be auto, podman or systemd" ;;
    esac
}
image() {
    if [ -n "${OSA_STUDY_IMAGE}" ]; then echo "${OSA_STUDY_IMAGE}"; return; fi
    podman images --format '{{.Repository}}:{{.Tag}}' 2>/dev/null | grep -E '(^|/)osa-study:[0-9]{8}$' | sort -t: -k2 | tail -1
}

# ---------------------------------------------------------------------------------------------- git worktree
mirror() {
    if [ ! -d "${MIRROR}" ]; then
        git init -q --bare "${MIRROR}" && git -C "${MIRROR}" remote add origin "${GIT_URL}" || die "can't set up ${MIRROR}"
    elif ! git -C "${MIRROR}" remote get-url origin > /dev/null 2>&1; then
        # an older mirror names the git server's remote otherwise (e.g. "aws"): rename its first remote to origin
        old=$(git -C "${MIRROR}" remote | head -n 1)
        git -C "${MIRROR}" remote rename "${old:-aws}" origin || die "can't rename the ${old:-aws} remote in ${MIRROR}"
    fi
    if [ "${OSA_STUDY_NO_FETCH:-0}" != 1 ]; then
        nice -n 19 git -C "${MIRROR}" fetch -q origin '+refs/heads/*:refs/remotes/origin/*' || die "git fetch ${GIT_URL} failed"
    fi
}
resolve_rev() {   # resolve_rev REV -> a full sha that is on origin/main, or refuse
    local rev=${1/#aws\//origin/} sha   # aws/<branch> (an old remote name of the same server) is origin/<branch>
    sha=$(git -C "${MIRROR}" rev-parse -q --verify "${rev}^{commit}" 2>/dev/null) || die "--rev ${rev}: not found in ${GIT_URL}"
    git -C "${MIRROR}" merge-base --is-ancestor "${sha}" refs/remotes/origin/main 2>/dev/null \
        || die "--rev ${rev} (${sha:0:9}) is not on origin/main: studies run merged code only"
    echo "${sha}"
}

# ---------------------------------------------------------------------------------------------- run
podman_args() {   # the podman run argument list (one per line) for study $1 in dir $2
    local name=$1 d=$2
    printf '%s\n' run -d --name "$(cname "${name}")" --label "osa-study=${name}" \
        --cpus "${CPUS}" --memory "${MEMORY}" --memory-swap "${MEMORY}" --pids-limit 512 \
        --cap-drop=all --security-opt=no-new-privileges --security-opt=label=disable --read-only --tmpfs /tmp:rw,size=1g \
        -e HOME=/tmp -e OSAdata=/osa_data -e OSA_DATA=/osa_data -e OSA_PUBLIC_REPO=/study/src \
        -e OSA_STUDY=1 -e OSA_STUDY_NAME="${name}" -e OSA_STUDY_OUT=/study/out -e PYTHONPATH=/study/src/python/osa_sip \
        -v "${DATA}:/osa_data:ro" -v "${d}/src:/study/src:ro" -v "${d}/out:/study/out:rw" -w /study/out
    # hide the broker folders (tokens, api settings) inside the read-only data
    local b
    for b in $(broker_dirs); do printf '%s\n' --mount "type=tmpfs,destination=/osa_data/${b},tmpfs-size=1k,ro,notmpcopyup"; done
    if [ "${NET}" = 1 ]; then
        local h; for h in ${BROKER_HOSTS}; do printf '%s\n' --add-host "${h}:127.0.0.1"; done
    else
        printf '%s\n' --network none
    fi
}
broker_dirs() {   # data-relative broker folders to hide: trading/<broker> in the data root and in every core
    ( cd "${DATA}" 2>/dev/null && for p in trading/webull trading/alpaca trading/ibkr trading/schwab \
            cores/*/trading/webull cores/*/trading/alpaca cores/*/trading/ibkr cores/*/trading/schwab; do
        [ -d "${p}" ] && echo "${p}"; done )
}
systemd_args() {   # systemd-run arguments for study $1 in dir $2 (the fallback: no container)
    local name=$1 d=$2 p
    local quota=$(( ${CPUS%.*} * 100 ))
    printf '%s\n' --user --unit "$(cname "${name}")" --quiet \
        -p CPUQuota=${quota}% -p MemoryMax="${MEMORY^^}" -p MemorySwapMax=0 -p TasksMax=512 -p IOWeight=10 \
        -p Nice=19 -p IOSchedulingClass=idle -p NoNewPrivileges=yes -p PrivateTmp=yes -p RemainAfterExit=yes \
        -p ReadOnlyPaths="${DATA}" -p ReadOnlyPaths="${d}/src" -p ReadWritePaths="${d}/out" \
        -p StandardOutput="append:${d}/study.log" -p StandardError="append:${d}/study.log" \
        --working-directory "${d}/out" \
        --setenv OSAdata="${DATA}" --setenv OSA_DATA="${DATA}" --setenv OSA_PUBLIC_REPO="${d}/src" \
        --setenv OSA_STUDY=1 --setenv OSA_STUDY_NAME="${name}" --setenv OSA_STUDY_OUT="${d}/out" \
        --setenv PYTHONPATH="${d}/src/python/osa_sip"
    for p in ${KEY_PATHS}; do [ -e "${p}" ] && printf '%s\n' -p InaccessiblePaths="-${p}"; done
    for p in $(broker_dirs); do printf '%s\n' -p InaccessiblePaths="-${DATA}/${p}"; done
    [ "${NET}" = 1 ] || printf '%s\n' -p PrivateNetwork=yes
}

cmd_run() {
    local name="" rev="origin/main"
    CPUS=2; MEMORY=6g; NET=0
    while [ $# -gt 0 ]; do
        case "$1" in
            --name) name=$2; shift 2 ;;
            --rev) rev=$2; shift 2 ;;
            --cpus) CPUS=$2; shift 2 ;;
            --memory) MEMORY=$2; shift 2 ;;
            --net) NET=1; shift ;;
            --) shift; break ;;
            *) die "run: unknown option $1 (the command goes after --)" ;;
        esac
    done
    [ $# -gt 0 ] || die "run: no command (osa_study.sh run --name NAME -- <command...>)"
    valid_name "${name}" || die "run: --name must be [a-z0-9][a-z0-9_.-]{0,39}"
    [[ "${CPUS}" =~ ^[0-9]+$ ]] && [ "${CPUS}" -ge 1 ] && [ "${CPUS}" -le 4 ] || die "run: --cpus 1..4 (whole CPUs)"
    [[ "${MEMORY}" =~ ^[0-9]+[mMgG]$ ]] || die "run: --memory like 6g or 512m"
    [ -d "${DATA}" ] || die "no data folder ${DATA}"
    local backend; backend=$(pick_backend)
    [ "${backend}" != none ] || die "neither rootless podman with cgroup limits nor systemd-run --user works here (see docs/automation/osa_study.md: root step)"
    mkdir -p "${ROOT}" || die "can't create ${ROOT}"
    local d; d=$(sdir "${name}")
    if [ -f "${d}/study.json" ] && [ -z "$(jget "${d}/study.json" ended)" ]; then
        die "study ${name} exists and has not been stopped (osa_study.sh stop ${name})"
    fi
    local img=""
    if [ "${backend}" = podman ]; then
        img=$(image); [ -n "${img}" ] || die "no osa-study image: run osa_study.sh build-image first (once)"
    fi
    mirror
    local sha; sha=$(resolve_rev "${rev}") || exit 1
    rm -rf "${d}/src"; git -C "${MIRROR}" worktree prune 2>/dev/null
    mkdir -p "${d}/out" || die "can't create ${d}/out"
    git -C "${MIRROR}" worktree add -q --detach "${d}/src" "${sha}" >/dev/null 2>&1 || die "git worktree add ${sha:0:9} failed"
    chmod -R a-w "${d}/src" 2>/dev/null   # read-only on the systemd fallback too
    rm -f "${d}/study.json" "${d}/guard.json" "${d}/study.log"
    local cmd_json; cmd_json=$(python3 -c 'import json,sys; print(json.dumps(sys.argv[1:]))' "$@")
    jset "${d}/study.json" name="${name}" backend="${backend}" rev="${rev}" sha="${sha}" cpus="${CPUS}" \
        memory="\"${MEMORY}\"" pids=512 net="${NET}" image="${img}" unit="$(cname "${name}")" \
        command="${cmd_json}" started="$(now)" ended=""
    local -a args
    if [ "${backend}" = podman ]; then
        mapfile -t args < <(podman_args "${name}" "${d}")
        podman "${args[@]}" "${img}" nice -n 19 ionice -c3 "$@" > "${d}/podman.id" 2> "${d}/podman.err" || {
            jset "${d}/study.json" ended="$(now)" result=start_failed
            cat "${d}/podman.err" >&2; die "podman run failed"; }
    else
        mapfile -t args < <(systemd_args "${name}" "${d}")
        systemctl --user reset-failed "$(cname "${name}").service" >/dev/null 2>&1
        systemd-run "${args[@]}" -- "$@" 2> "${d}/systemd.err" || {
            jset "${d}/study.json" ended="$(now)" result=start_failed
            cat "${d}/systemd.err" >&2; die "systemd-run failed"; }
    fi
    # the guard: detached, lowest priority, one per study
    setsid nohup nice -n 19 "${SELF}" _guard "${name}" >> "${d}/guard.log" 2>&1 < /dev/null &
    echo $! > "${d}/guard.pid"
    echo "study ${name} started (${backend}, ${sha:0:9}, ${CPUS} cpus, ${MEMORY}, net $([ "${NET}" = 1 ] && echo data-only || echo none))"
    echo "  out: ${d}/out    logs: osa_study.sh logs ${name}    stop: osa_study.sh stop ${name}"
}

# ---------------------------------------------------------------------------------------------- state
study_state() {   # study_state NAME -> running | paused | exited:RC | gone
    local name=$1 d; d=$(sdir "$1")
    local backend; backend=$(jget "${d}/study.json" backend)
    if [ "${backend}" = podman ]; then
        local s; s=$(podman inspect --format '{{.State.Status}} {{.State.ExitCode}}' "$(cname "${name}")" 2>/dev/null) || { echo gone; return; }
        case "${s%% *}" in
            running|created) echo running ;;
            paused) echo paused ;;
            *) echo "exited:${s##* }" ;;
        esac
    else
        local u; u=$(cname "${name}").service
        local a; a=$(systemctl --user show -p ActiveState -p SubState -p ExecMainStatus "${u}" 2>/dev/null)
        local as ss rc
        as=$(echo "${a}" | sed -n 's/^ActiveState=//p'); ss=$(echo "${a}" | sed -n 's/^SubState=//p')
        rc=$(echo "${a}" | sed -n 's/^ExecMainStatus=//p')
        if [ "${ss}" = exited ] || [ "${as}" = failed ] || { [ "${as}" = inactive ] && [ -n "${rc}" ]; }; then
            echo "exited:${rc:-?}"     # RemainAfterExit keeps the unit (and its status) until stop
        else
            case "${as}" in
                active|activating|reloading) [ -f "${d}/.stopped" ] && echo paused || echo running ;;
                *) echo gone ;;
            esac
        fi
    fi
}
cgroup_dir() {   # the study's cgroup folder (podman: its CgroupPath; systemd: the unit's ControlGroup)
    local name=$1 d; d=$(sdir "$1"); local p=""
    if [ "$(jget "${d}/study.json" backend)" = podman ]; then
        p=$(podman inspect --format '{{.State.CgroupPath}}' "$(cname "${name}")" 2>/dev/null)
    else
        p=$(systemctl --user show -p ControlGroup --value "$(cname "${name}").service" 2>/dev/null)
    fi
    [ -n "${p}" ] && [ -d "${CG_ROOT}${p}" ] && echo "${CG_ROOT}${p}"
}
cg_usage() {   # cg_usage DIR -> "usage_usec memory_bytes limited(1/0)"
    local c=$1 u=0 m=0 lim=0
    [ -r "${c}/cpu.stat" ] && u=$(awk '$1=="usage_usec"{print $2}' "${c}/cpu.stat")
    [ -r "${c}/memory.current" ] && m=$(cat "${c}/memory.current")
    if [ -r "${c}/cpu.max" ] && [ -r "${c}/memory.max" ] && [ -r "${c}/pids.max" ]; then
        [ "$(cut -d' ' -f1 "${c}/cpu.max")" != max ] && [ "$(cat "${c}/memory.max")" != max ] \
            && [ "$(cat "${c}/pids.max")" != max ] && lim=1
    fi
    echo "${u:-0} ${m:-0} ${lim}"
}
pause_study() {
    local name=$1 d; d=$(sdir "$1")
    if [ "$(jget "${d}/study.json" backend)" = podman ]; then
        podman pause "$(cname "${name}")" >/dev/null 2>&1
    else
        systemctl --user kill -s SIGSTOP "$(cname "${name}").service" && touch "${d}/.stopped"
    fi
}
resume_study() {
    local name=$1 d; d=$(sdir "$1")
    if [ "$(jget "${d}/study.json" backend)" = podman ]; then
        podman unpause "$(cname "${name}")" >/dev/null 2>&1
    else
        systemctl --user kill -s SIGCONT "$(cname "${name}").service"; rm -f "${d}/.stopped"
    fi
}
busy_reason() {   # why production needs the box now ("" = clear). $1 = threshold load
    local load; load=$(cut -d' ' -f1 "${LOADAVG}" 2>/dev/null)
    if [ -n "${load}" ] && awk -v l="${load}" -v m="$1" 'BEGIN{exit !(l > m)}'; then
        echo "1-min load ${load} > $1"; return
    fi
    # a SIP run in progress past its expected time (manager state.json "run": start + estimate + grace)
    [ -r "${SIP_STATE}" ] && python3 - "${SIP_STATE}" "${SIP_GRACE}" "$(now)" <<'EOF'
import json, sys
try:
    r = json.load(open(sys.argv[1])).get('run') or {}
    start, est = float(r.get('start') or 0), float(r.get('estimate') or 0)
except Exception:
    sys.exit(0)
over = float(sys.argv[3]) - (start + est + float(sys.argv[2]))
if start and over > 0:
    print('SIP run {} past its expected {:.0f} s by {:.0f} s'.format(r.get('reason') or r.get('profile') or '', est, over))
EOF
}

# ---------------------------------------------------------------------------------------------- guard
cmd_guard() {   # internal: one per study, until the study ends
    local name=$1 d; d=$(sdir "$1")
    local paused=0 paused_at=0 pauses=0 last_u="" last_t="" cpu=0 reason
    log() { echo "$(date '+%Y-%m-%d %H:%M:%S') $*"; }
    log "guard start pid $$ (pause at load > ${MAX_LOAD}, resume at <= ${RESUME_LOAD}, SIP overdue +${SIP_GRACE}s)"
    while :; do
        local st; st=$(study_state "${name}")
        case "${st}" in
            exited:*|gone)
                [ "${paused}" = 1 ] && log "study ended while paused"
                local rc=${st#exited:}; [ "${st}" = gone ] && rc=""
                if [ "$(jget "${d}/study.json" backend)" = podman ] && [ "${st}" != gone ]; then
                    podman logs "$(cname "${name}")" > "${d}/study.log" 2>&1
                fi
                [ -z "$(jget "${d}/study.json" ended)" ] && jset "${d}/study.json" ended="$(now)" rc="\"${rc}\""
                jset "${d}/guard.json" state=exited rc="\"${rc}\"" checked="$(now)" pauses="${pauses}"
                log "study ${st}; guard exit"; return 0 ;;
        esac
        local cg u=0 m=0 lim=0 t; cg=$(cgroup_dir "${name}"); t=$(date +%s.%N)
        [ -n "${cg}" ] && read -r u m lim < <(cg_usage "${cg}")
        if [ -n "${last_u}" ]; then
            cpu=$(awk -v a="${last_u}" -v b="${u}" -v s="${last_t}" -v e="${t}" 'BEGIN{d=e-s; printf "%.0f", (d>0 && b>=a)?(b-a)/1e4/d:0}')
        fi
        last_u=${u}; last_t=${t}
        if [ "${paused}" = 0 ]; then
            reason=$(busy_reason "${MAX_LOAD}")
            if [ -n "${reason}" ]; then
                if pause_study "${name}"; then paused=1; paused_at=$(now); pauses=$((pauses+1)); log "PAUSE: ${reason}"
                else log "pause FAILED (${reason})"; fi
            fi
        else
            reason=$(busy_reason "${RESUME_LOAD}")
            if [ -z "${reason}" ] && [ $(( $(now) - paused_at )) -ge "${MIN_HOLD}" ]; then
                if resume_study "${name}"; then paused=0; log "RESUME: clear (paused $(( $(now) - paused_at )) s)"
                else log "resume FAILED"; fi
            fi
        fi
        jset "${d}/guard.json" state="$([ ${paused} = 1 ] && echo paused || echo running)" reason="\"${reason}\"" \
            cpu_pct="${cpu}" mem_bytes="${m}" limited="${lim}" checked="$(now)" pauses="${pauses}" guard_pid=$$
        sleep "${GUARD_SEC}"
    done
}

# ---------------------------------------------------------------------------------------------- list / logs / stop
age_text() { local s=$1; if [ "${s}" -ge 3600 ]; then echo "$((s/3600))h$(( (s%3600)/60 ))m"; else echo "$((s/60))m$((s%60))s"; fi; }
cmd_list() {
    local f any=0
    printf '%-20s %-8s %-10s %5s %9s %8s %-9s %s\n' NAME BACKEND STATE CPU% MEM AGE REV LIMITS
    for f in "${ROOT}"/*/study.json; do
        [ -f "${f}" ] || continue; any=1
        local d; d=$(dirname "${f}"); local name; name=$(basename "${d}")
        local st; st=$(jget "${f}" result); [ -n "$(jget "${f}" rc)" ] && st="exited:$(jget "${f}" rc)"
        st=${st:-ended}; [ -z "$(jget "${f}" ended)" ] && st=$(study_state "${name}")
        local g=${d}/guard.json cpu="-" mem="-" lim="-"
        if [ -f "${g}" ] && [[ "${st}" =~ ^(running|paused)$ ]]; then
            cpu=$(jget "${g}" cpu_pct); mem=$(( $(jget "${g}" mem_bytes || echo 0) / 1048576 ))M
            lim=$([ "$(jget "${g}" limited)" = 1 ] && echo "yes" || echo "NO")
        fi
        local start; start=$(jget "${f}" started); local end; end=$(jget "${f}" ended); end=${end:-$(now)}
        printf '%-20s %-8s %-10s %5s %9s %8s %-9s %s\n' "${name}" "$(jget "${f}" backend)" "${st}" "${cpu}" "${mem}" \
            "$(age_text $(( end - ${start:-end} )))" "$(jget "${f}" sha | cut -c1-9)" "${lim} ($(jget "${f}" cpus) cpus, $(jget "${f}" memory))"
    done
    [ ${any} = 1 ] || echo "(no studies in ${ROOT})"
}
need_study() { valid_name "$1" && [ -f "$(sdir "$1")/study.json" ] || die "no study named '$1' (osa_study.sh list)"; }
cmd_logs() {
    need_study "$1"; local d; d=$(sdir "$1")
    if [ "$(jget "${d}/study.json" backend)" = podman ] && podman inspect "$(cname "$1")" >/dev/null 2>&1; then
        podman logs "$(cname "$1")" 2>&1
    elif [ -f "${d}/study.log" ]; then cat "${d}/study.log"; fi
    echo "--- guard (${d}/guard.log)"; tail -n 30 "${d}/guard.log" 2>/dev/null
}
cmd_stop() {
    need_study "$1"; local name=$1 d; d=$(sdir "$1")
    local gp; gp=$(cat "${d}/guard.pid" 2>/dev/null)
    if [ -n "${gp}" ] && grep -q "_guard" "/proc/${gp}/cmdline" 2>/dev/null; then kill "${gp}" 2>/dev/null; fi
    if [ "$(jget "${d}/study.json" backend)" = podman ]; then
        if podman inspect "$(cname "${name}")" >/dev/null 2>&1; then
            podman unpause "$(cname "${name}")" >/dev/null 2>&1
            podman logs "$(cname "${name}")" > "${d}/study.log" 2>&1
            podman rm -f -t 10 "$(cname "${name}")" >/dev/null 2>&1 || echo "WARN: podman rm $(cname "${name}") failed" >&2
        fi
    else
        systemctl --user kill -s SIGCONT "$(cname "${name}").service" >/dev/null 2>&1
        systemctl --user stop "$(cname "${name}").service" >/dev/null 2>&1; rm -f "${d}/.stopped"
        systemctl --user reset-failed "$(cname "${name}").service" >/dev/null 2>&1
    fi
    chmod -R u+w "${d}/src" 2>/dev/null
    git -C "${MIRROR}" worktree remove --force "${d}/src" >/dev/null 2>&1 || rm -rf "${d}/src"
    git -C "${MIRROR}" worktree prune 2>/dev/null
    [ -z "$(jget "${d}/study.json" ended)" ] && jset "${d}/study.json" ended="$(now)" result=stopped
    jset "${d}/guard.json" state=stopped checked="$(now)"
    echo "study ${name} stopped; outputs kept in ${d}/out"
}
cmd_build_image() {
    local tag; tag="osa-study:$(date +%Y%m%d)"
    echo "building ${tag} at nice 19 / idle I/O (once; not part of any run)"
    nice -n 19 ionice -c3 podman build --cpu-shares 128 -t "${tag}" -f "${HERE}/osa_study/Containerfile" "${HERE}/osa_study"
}

case "$1" in
    run) shift; cmd_run "$@" ;;
    list) cmd_list ;;
    logs) cmd_logs "$2" ;;
    stop) cmd_stop "$2" ;;
    build-image) cmd_build_image ;;
    _guard) cmd_guard "$2" ;;
    -h|--help|help) usage 0 ;;
    *) usage ;;
esac
