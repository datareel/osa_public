#!/bin/bash
#
# osa_repl_promote.sh - the OSA takeover step on the standby: the replicated databases become the node's own
# (OCA's twin: oca_prod automate/oca_repl_promote.sh). DRY RUN unless --apply.
#
#   automate/osa_repl_promote.sh [--apply] [--hub DIR] [--data DIR] [--wait SECS] [--db NAME]...
#        --hub   the copy hub's folder (default $OSA_OBJREPL_HUB or ~/osa_objrepl_hub: osa_objrepl.sh hub copy / apply)
#        --data  the OSA data root the writers and managers read (default $OSA_DATA / $OSAdata, ~/osa_data)
#        --db    only these databases (default: every db/NAME line of <data>/flags/replicate)
#
# On the standby, osa_objrepl.sh apply fills <hub>/NAME (the copy hub's applied stores), while OSA reads its own
# folders under <data>, and the DRCM rsync leaves realtime, patterns, news_learn and news/oodb out (osa_sync_list.sh);
# learning and forecast live in var/, which the rsync never copies. At a takeover, before the OSA writers and
# managers start (osa_oca_crontab.sh start), this:
#   1. stops the copy hub and the six applies: the pids that hold their cron flock files (<hub>/hub.lock,
#      <hub>/NAME.apply.lock; fuser), each checked in /proc to be that program (never a pattern match), TERM, then
#      waits; then holds every one of those locks itself while the days move, so cron cannot start them again.
#   2. for every database, every replicated day (realtime: each day folder; patterns: the one store): when the
#      node's own copy reads the same (the same dump osa_objrepl.sh check-remote compares between the nodes) it is
#      left; otherwise the copy's day goes in (cp --reflink=auto into a hidden stage folder, then one rename), the
#      node's old day moved to <data>/backups/osa_repl_promote/<stamp>/NAME/... (kept), then checked: it must read
#      as the copy reads, else the old day is put back. A day the copy cannot read is refused (exit 1).
#   3. writes <hub>/PROMOTED (when, by whom, how many). The failover cron file and backup's own apply / copy lines
#      skip while it is there; the failback procedure removes it once the workstation has the days back.
# Exit 0 = every day promoted or already equal (or would be), 1 = a day refused or failed, 2 = usage, 3 = a copy
# hub or apply process would not stop.
#
# NOTICE: Rules based automation from public market data. It is not financial advice.

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

set -u
HERE=$(cd "$(dirname "$0")" && pwd)
REPO=$(cd "${HERE}/.." && pwd)
BIN=${OSA_PROMOTE_BIN:-${REPO}/cpp/bin}      # tests may point at another build
HUB=${OSA_OBJREPL_HUB:-${HOME}/osa_objrepl_hub}
DATA=${OSA_DATA:-${OSAdata:-${HOME}/osa_data}}
APPLY=0
WAIT=60
ONLY=()
while [ $# -gt 0 ]; do
    case "$1" in
        --apply) APPLY=1 ;;
        --hub) HUB=$2; shift ;;
        --data) DATA=$2; shift ;;
        --wait) WAIT=$2; shift ;;
        --db) ONLY+=("$2"); shift ;;
        *) echo "usage: osa_repl_promote.sh [--apply] [--hub DIR] [--data DIR] [--wait SECS] [--db NAME]..."; exit 2 ;;
    esac
    shift
done
case "${WAIT}" in ''|*[!0-9]*) echo "osa_repl_promote: --wait takes seconds"; exit 2 ;; esac
[ -d "${HUB}" ] || { echo "osa_repl_promote: no copy hub folder ${HUB}"; exit 2; }
[ -f "${DATA}/flags/replicate" ] || { echo "osa_repl_promote: no ${DATA}/flags/replicate"; exit 2; }
for p in osa_news_db osa_news_learn_db osa_learn_db osa_forecast_db osa_ingest osa_pattern_ingest osa_repl_hub; do
    [ -x "${BIN}/${p}" ] || { echo "osa_repl_promote: ${BIN}/${p} is not built"; exit 2; }
done
export OSA_DATA="${DATA}" OSAdata="${DATA}" OSAvar="${DATA}/var"
STAMP=$(date +%Y%m%d_%H%M%S)
say() { echo "$(date '+%Y-%m-%d %H:%M:%S') osa_repl_promote: $*"; }
[ ${APPLY} -eq 1 ] || say "DRY RUN (nothing changes): add --apply"

# ---- 1. the copy hub and the applies stop and stay stopped ----
# lock file : the program that holds it (argv[0]'s base name) and its first argument
LOCKS=("hub.lock:osa_repl_hub:copy")
for n in news news_learn realtime patterns learning forecast; do LOCKS+=("${n}.apply.lock:"); done
prog_of() {          # PID -> "base-name first-arg" from /proc (empty when gone)
    [ -r "/proc/$1/cmdline" ] || return 1
    local a0 a1
    { IFS= read -r -d '' a0; IFS= read -r -d '' a1; } < "/proc/$1/cmdline"
    echo "${a0##*/} ${a1}"
}
expected() {         # PID LOCKSPEC -> 0 when the pid is the program that lock belongs to (or its flock / shell)
    local p; p=$(prog_of "$1") || return 1
    case "$2" in
        hub.lock:*) case "${p}" in "osa_repl_hub copy"|"flock -n"|"sh -c"|"bash -c") return 0 ;; esac ;;
        *.apply.lock:*) case "${p}" in *" --repl-apply-spool"|"flock -n"|"sh -c"|"bash -c"|"bash "*/osa_objrepl.sh|"nice -n") return 0 ;; esac ;;
    esac
    return 1
}
FD=20
for spec in "${LOCKS[@]}"; do
    L="${HUB}/${spec%%:*}"
    [ -e "${L}" ] || { [ ${APPLY} -eq 1 ] && : > "${L}"; }
    PIDS=$(fuser "${L}" 2>/dev/null | tr -s ' ' '\n' | grep -E '^[0-9]+$')
    for P in ${PIDS}; do
        if ! expected "${P}" "${spec}"; then say "${L##*/}: pid ${P} ($(prog_of "${P}")) is not its program: refused"; exit 3; fi
        if [ ${APPLY} -eq 0 ]; then say "would stop pid ${P} ($(prog_of "${P}")) holding ${L##*/}"; continue; fi
        kill -TERM "${P}" 2>/dev/null
    done
    if [ ${APPLY} -eq 1 ]; then
        eval "exec ${FD}>>\"\${L}\""
        if ! flock -w "${WAIT}" ${FD}; then
            # 11/29/2026: the copy hub ignored TERM for 60 s and the takeover left OSA off for 1.5 h. Its program (and only
            # its program, checked again in /proc) gets KILL, then 30 s more: the copy's days are the replicated ones, the
            # hub's state is rebuilt from them when it starts again, so a killed hub loses nothing the promote needs.
            for P in $(fuser "${L}" 2>/dev/null | tr -s ' ' '\n' | grep -E '^[0-9]+$'); do
                # this script (and its own subshells) hold the file open themselves (the flock above); a pid gone meanwhile too
                [ "${P}" = "$$" ] && continue
                [ "$(awk '/^PPid:/ {print $2}' "/proc/${P}/status" 2>/dev/null)" = "$$" ] && continue
                prog_of "${P}" > /dev/null || continue
                expected "${P}" "${spec}" || { say "${L##*/}: pid ${P} ($(prog_of "${P}")) is not its program: refused"; exit 3; }
                say "${L##*/}: pid ${P} ($(prog_of "${P}")) did not stop in ${WAIT} s after TERM: KILL"
                kill -KILL "${P}" 2>/dev/null
            done
            if ! flock -w 30 ${FD}; then say "${L##*/} is still held after KILL: nothing promoted"; exit 3; fi
        fi
        FD=$((FD + 1))
    fi
done
[ ${APPLY} -eq 1 ] && say "the copy hub and the applies are stopped; their locks are held until the end"

# ---- 2. the databases ----
# NAME -> where the copy's days are, where the node's own go, the folder layout, and the two reads compared
#   ymd: YYYY/MM/DD folders   iso: YYYY-MM-DD folders   store: one store (all of it)
src_of() { echo "${HUB}/$1"; }
dst_of() {
    case "$1" in
        news) echo "${DATA}/db/news/oodb" ;;  news_learn) echo "${DATA}/db/news_learn/oodb" ;;
        learning) echo "${DATA}/var/osa_learn_db/oodb" ;;  forecast) echo "${DATA}/var/osa_forecast/oodb" ;;
        realtime) echo "${DATA}/var/osa_monitor/realtime" ;;  patterns) echo "${DATA}/var/osa_patterns" ;;
    esac
}
layout_of() { case "$1" in realtime) echo iso ;; patterns) echo store ;; *) echo ymd ;; esac; }
read_copy() {        # NAME DAY: the copy's read (osa_objrepl.sh check-remote's standby side)
    case "$1" in
        news)       "${BIN}/osa_news_db" --dump "$2" --out "${HUB}/news" ;;
        news_learn) "${BIN}/osa_news_learn_db" --dump "$2" --out "${HUB}/news_learn" ;;
        learning)   "${BIN}/osa_learn_db" --dump "$2" --out "${HUB}/learning" ;;
        forecast)   "${BIN}/osa_forecast_db" --show "$2" --var "${HUB}/views/forecast" ;;
        realtime)   "${BIN}/osa_ingest" --dump "$2" --var "${HUB}/views/realtime" --data "${DATA}" ;;
        patterns)   "${BIN}/osa_pattern_ingest" --query --from 2000-01-01 --to 2100-12-31 --var "${HUB}/views/patterns" ;;
    esac
}
read_node() {        # NAME DAY: the node's own read (check-remote's primary side, on this node's data root)
    case "$1" in
        # --out = the folder the promote writes (dst_of): without it the tools read var/osa_news_db/{oodb,learn},
        # the pre-objrepl layout, so every promoted news / news_learn day failed its check (failover 11/29/2026)
        news)       "${BIN}/osa_news_db" --dump "$2" --data "${DATA}" --var "${DATA}/var" --out "${DATA}/db/news/oodb" ;;
        news_learn) "${BIN}/osa_news_learn_db" --dump "$2" --data "${DATA}" --out "${DATA}/db/news_learn/oodb" ;;
        learning)   "${BIN}/osa_learn_db" --dump "$2" --data "${DATA}" ;;
        forecast)   "${BIN}/osa_forecast_db" --show "$2" --data "${DATA}" --var "${DATA}/var" ;;
        realtime)   "${BIN}/osa_ingest" --dump "$2" --var "${DATA}/var" --data "${DATA}" ;;
        patterns)   "${BIN}/osa_pattern_ingest" --query --from 2000-01-01 --to 2100-12-31 --var "${DATA}/var" ;;
    esac
}
fingerprint() {      # DIR -> 16 hex of its commit.bin and every store file's name + size ("" when no commit.bin)
    [ -f "$1/commit.bin" ] || { echo ""; return; }
    { sha256sum < "$1/commit.bin"; (cd "$1" && find . -maxdepth 1 -type f \( -name '*.gxd' -o -name '*.btx' -o -name '*.vix' -o -name commit.bin \) \
        -printf '%f %s\n' | sort); } | sha256sum | cut -c1-16
}
digest() {           # NAME DAY copy|node -> 16 hex of the read, or "" when the read failed or was empty
    # realtime (19 GB of days) and patterns (one 9 GB store) are compared by their commit block and file sizes, never
    # by a full read: a whole-store query of patterns pushed the 8 GB standby into swap (load 47, 11/21)
    case "$1" in
        realtime) if [ "$3" = copy ]; then fingerprint "${HUB}/realtime/$2"; else fingerprint "${DATA}/var/osa_monitor/realtime/$2"; fi; return ;;
        patterns) if [ "$3" = copy ]; then fingerprint "$(readlink -f "${HUB}/patterns")"; else fingerprint "${DATA}/var/osa_patterns"; fi; return ;;
    esac
    local out rc
    out=$( { if [ "$3" = copy ]; then read_copy "$1" "$2"; else read_node "$1" "$2"; fi; } 2>/dev/null); rc=$?
    [ ${rc} -eq 0 ] && [ -n "${out}" ] || { echo ""; return; }
    printf '%s' "${out}" | sha256sum | cut -c1-16
}
DBS=()
if [ ${#ONLY[@]} -gt 0 ]; then DBS=("${ONLY[@]}")
else while read -r line; do case "${line}" in db/*) n=${line#db/}; DBS+=("${n%%/*}") ;; esac; done < "${DATA}/flags/replicate"; fi
RC=0; N_SAME=0; N_MOVED=0
for NAME in "${DBS[@]}"; do
    SRC=$(src_of "${NAME}"); DST=$(dst_of "${NAME}"); LAY=$(layout_of "${NAME}")
    [ -n "${DST}" ] || { say "${NAME}: not an OSA replicated database: refused"; RC=1; continue; }
    [ -d "${SRC}" ] || { say "${NAME}: nothing replicated (${SRC})"; continue; }
    case "${LAY}" in
        ymd)   ITEMS=$(cd "${SRC}" && ls -d [0-9][0-9][0-9][0-9]/[0-9][0-9]/[0-9][0-9] 2>/dev/null) ;;
        iso)   ITEMS=$(cd "${SRC}" && ls -d [0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9] 2>/dev/null) ;;
        store) ITEMS="." ;;
    esac
    for R in ${ITEMS}; do
        case "${LAY}" in ymd) DAY=${R:0:4}-${R:5:2}-${R:8:2} ;; iso) DAY=${R} ;; store) DAY=all ;; esac
        D="${SRC}/${R}"
        [ "${LAY}" = store ] || [ -n "$(ls -A "${D}" 2>/dev/null)" ] || continue
        A=$(digest "${NAME}" "${DAY}" copy)
        if [ -z "${A}" ]; then say "${NAME} ${DAY}: the copy cannot be read: refused"; RC=1; continue; fi
        if [ -e "${DST}/${R}" ]; then
            B=$(digest "${NAME}" "${DAY}" node)
            if [ "${A}" = "${B}" ]; then N_SAME=$((N_SAME + 1)); continue; fi
        fi
        if [ ${APPLY} -eq 0 ]; then
            say "${NAME} ${DAY}: would copy the replicated $([ "${LAY}" = store ] && echo store || echo day) in$([ -e "${DST}/${R}" ] && echo " (this node's differs: kept in backups/osa_repl_promote)")"
            N_MOVED=$((N_MOVED + 1)); continue
        fi
        if [ "${LAY}" = store ]; then T="${DST}"; else T="${DST}/${R}"; fi
        PARENT=$(dirname "${T}"); BASE=$(basename "${T}")
        TMP="${PARENT}/.${BASE}.promote.$$"
        BACK="${DATA}/backups/osa_repl_promote/${STAMP}/${NAME}/${R}"
        [ "${LAY}" = store ] && BACK="${DATA}/backups/osa_repl_promote/${STAMP}/${NAME}/store"
        mkdir -p "${PARENT}"; rm -rf "${TMP}"
        if ! cp -a --reflink=auto "$( [ "${LAY}" = store ] && readlink -f "${SRC}" || echo "${D}")" "${TMP}"; then
            say "${NAME} ${DAY}: copy failed"; rm -rf "${TMP}"; RC=1; continue
        fi
        rm -f "${TMP}"/*.lock "${TMP}"/*.repl.import.lock 2>/dev/null
        # the patterns store: a sources.json the node had and the copy lacks stays (the readers' source list)
        [ "${LAY}" = store ] && [ ! -e "${TMP}/sources.json" ] && [ -e "${T}/sources.json" ] && cp -p "${T}/sources.json" "${TMP}/"
        if [ -e "${T}" ]; then
            mkdir -p "$(dirname "${BACK}")" && mv "${T}" "${BACK}" || { say "${NAME} ${DAY}: the node's old copy not moved"; rm -rf "${TMP}"; RC=1; continue; }
        fi
        mv "${TMP}" "${T}"
        B=$(digest "${NAME}" "${DAY}" node)
        if [ "${A}" != "${B}" ]; then
            say "${NAME} ${DAY}: the promoted copy does not read as the replicated one: old copy put back"
            rm -rf "${T:?}"; [ -e "${BACK}" ] && mv "${BACK}" "${T}"
            RC=1; continue
        fi
        say "${NAME} ${DAY}: promoted$([ -e "${BACK}" ] && echo " (old copy in ${BACK#"${DATA}"/})")"
        N_MOVED=$((N_MOVED + 1))
    done
done

# ---- 2b. the news writer's working days ----
# osa_news_db --follow / osa_news_learn_db work in var/osa_news_db/{oodb,learn} and publish to db/: at a takeover the
# node's working days are whatever an old rsync left (11/29/2026 on backup: the days to 11/19 an older layout the writer
# could not read). Every replicated day goes into the working tree too, so the writer starts from the promoted data.
# WORK_SINCE=YYYY-MM-DD: only working days before it (a node already running as primary keeps its newer days).
work_of() { case "$1" in news) echo "${DATA}/var/osa_news_db/oodb" ;; news_learn) echo "${DATA}/var/osa_news_db/learn" ;; esac; }
work_digest() {      # NAME DAY -> the working day's read
    local out W; W=$(work_of "$1")
    out=$( case "$1" in
        news)       "${BIN}/osa_news_db" --dump "$2" --data "${DATA}" --var "${DATA}/var" --out "${W}" ;;
        news_learn) "${BIN}/osa_news_learn_db" --dump "$2" --data "${DATA}" --out "${W}" ;;
    esac 2>/dev/null ) && [ -n "${out}" ] && printf '%s' "${out}" | sha256sum | cut -c1-16
}
N_WORK=0
for NAME in "${DBS[@]}"; do
    case "${NAME}" in news|news_learn) ;; *) continue ;; esac
    W=$(work_of "${NAME}"); DST=$(dst_of "${NAME}")
    [ -d "${DST}" ] || continue
    for R in $(cd "${DST}" && ls -d [0-9][0-9][0-9][0-9]/[0-9][0-9]/[0-9][0-9] 2>/dev/null); do
        DAY=${R:0:4}-${R:5:2}-${R:8:2}
        [ -n "${WORK_SINCE:-}" ] && [[ "${DAY}" > "${WORK_SINCE}" || "${DAY}" == "${WORK_SINCE}" ]] && continue
        A=$(digest "${NAME}" "${DAY}" node); [ -n "${A}" ] || continue
        [ "$(work_digest "${NAME}" "${DAY}")" = "${A}" ] && continue
        if [ ${APPLY} -eq 0 ]; then say "${NAME} ${DAY}: would set the writer's working day (${W#"${DATA}"/}) to the promoted one"; N_WORK=$((N_WORK + 1)); continue; fi
        WT="${W}/.${R//\//_}.promote.$$"; WB="${DATA}/backups/osa_repl_promote/${STAMP}/work_${NAME}/${R}"
        mkdir -p "${W}/${R%/*}"; rm -rf "${WT}"
        cp -a --reflink=auto "${DST}/${R}" "${WT}" && rm -f "${WT}"/*.lock
        if [ -e "${W}/${R}" ]; then mkdir -p "$(dirname "${WB}")"; mv "${W}/${R}" "${WB}"; fi
        mv "${WT}" "${W}/${R}"
        if [ "$(work_digest "${NAME}" "${DAY}")" = "${A}" ]; then N_WORK=$((N_WORK + 1))
        else say "${NAME} ${DAY}: the working day does not read as the promoted one: old one put back"; rm -rf "${W:?}/${R}"; [ -e "${WB}" ] && mv "${WB}" "${W}/${R}"; RC=1; fi
    done
done
[ ${N_WORK} -gt 0 ] && say "${N_WORK} news working day(s) $([ ${APPLY} -eq 1 ] && echo set || echo 'would be set') to the promoted days"

# ---- 3. the mark ----
if [ ${APPLY} -eq 1 ] && [ ${RC} -eq 0 ]; then
    printf 'promoted %s by %s on %s: %d copied in, %d already equal\n' "$(date -Is)" "$(id -un)" "$(hostname -s)" \
        "${N_MOVED}" "${N_SAME}" > "${HUB}/PROMOTED"
    # ---- 4. the cores that follow the active node ----
    # core.json "node": "active" (personal, the AI traders: not DEV, 11/29/2026) must run here now. A stop on this node (its
    # own reboot, an earlier failback, osa_update.sh stop) leaves var/managers.off, which keeps them off: cleared.
    for cj in "${DATA}"/cores/*/core.json; do
        [ -f "${cj}" ] || continue
        n=$(python3 -I -c 'import json,sys; print(json.load(open(sys.argv[1])).get("node",""))' "${cj}" 2>/dev/null)
        [ "${n}" = active ] || continue
        off="$(dirname "${cj}")/var/managers.off"
        [ -e "${off}" ] && rm -f "${off}" && say "$(basename "$(dirname "${cj}")"): managers.off cleared (node active)"
    done
fi
say "${N_MOVED} $([ ${APPLY} -eq 1 ] && echo promoted || echo 'would be promoted'), ${N_SAME} already equal, exit ${RC}"
exit ${RC}
