#!/bin/bash
#
# osa_data_archive.sh - keep every osa_data "archive" folder in osa_data_archive, in the same directory structure
#
# the owner, 2026-11-16: "create an osa_data_archive dir and move all the archive files there in the same directory
# structure", "add any scripts needed to make this automated".
#
# Every folder named "archive" under $OSAdata (the first one on a path: an archive inside an archive moves with it)
# is moved to $OSA_DATA_ARCHIVE/<the same relative path>, and a symlink is left at the old path. Today's code keeps
# reading and writing <dir>/archive through the link, so new archive files land in osa_data_archive with no code
# change: the SIP runs, validation, osa_archive.sh (20:30), log rotate, TAM / FAM, the dev cores. Both trees are on
# the same filesystem, so a move is one rename (instant, no copy). Folders that are links already are skipped.
#
# Besides the "archive" folders, every path in the reviewed list file (automate/osa_data_archive.list, the owner,
# 2026-11-16: "anything we don't need for the web or trading models that is archive data should get moved to
# osa_data_archive") moves the same way, with a link left behind. The list goes first, so a listed folder moves
# whole, with its own archive folders inside.
#
# When the target already exists (a writer re-created <dir>/archive between two runs), the source's files are merged
# into it: a missing file is moved, an identical file is dropped, a different file is moved beside it as
# <name>.dup_<stamp> (nothing is overwritten); then the emptied folder becomes the link.
#
# Commands
#   status            the archive root, how many archive folders are links / real folders / excluded, and sizes
#   check             every link points into the archive root and resolves (exit 1 on a dangling or foreign link)
#   move [--run]      move the real archive folders (DRY RUN unless --run); then a check
#
# Settings (environment)
#   OSAdata / OSA_DATA     the data root (default ~/osa_data); both are honored, OSAdata wins
#   OSA_DATA_ARCHIVE       the archive root (default: osa_data_archive next to the data root)
#   OSA_ARCHIVE_EXCLUDE    relative folders never moved (default "var/osa_monitor/archive logs/archive":
#                          the realtime database's archive is a database that gxrepl's config names, not archive files;
#                          the rotated logs are purged after 30 days and the backup mirror leaves logs out on purpose)
#   OSA_ARCHIVE_LIST       the reviewed list of other paths (default: osa_data_archive.list beside this script;
#                          one relative path per line, '#' comments)
#   OSA_SYNC_LIST          the DRCM sync list (default /etc/drcm/my_cluster_conf/osa_sync_list.sh). `move --run`
#                          refuses unless it mirrors the archive root, because the backup mirrors osa_data only:
#                          without the line, the next sync would delete backup's copy of the moved archives
#   OSA_ARCHIVE_MIRROR_CHECK=off   skip that check (a node without DRCM, tests)
#
# Exit codes: 0 ok, 1 errors (failed moves, bad links), 2 refused (mirror line missing, not the same filesystem,
# locked), 64 usage.
#
# Cron: not scheduled (in no crontab yet). The plan is 20:50 daily `move --run`, node-gated, after osa_archive.sh,
# so the folders a run or the archiver creates are moved the same evening.

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

set -u
DATA=${OSAdata:-${OSA_DATA:-${HOME}/osa_data}}
DATA=${DATA%/}
ROOT=${OSA_DATA_ARCHIVE:-$(dirname "${DATA}")/osa_data_archive}
ROOT=${ROOT%/}
EXCLUDE=${OSA_ARCHIVE_EXCLUDE-var/osa_monitor/archive logs/archive}
SYNC_LIST=${OSA_SYNC_LIST:-/etc/drcm/my_cluster_conf/osa_sync_list.sh}
LIST=${OSA_ARCHIVE_LIST:-$(dirname "$(readlink -f "$0")")/osa_data_archive.list}
STAMP=$(date +%Y%m%d_%H%M%S)
LOGDIR=${OSAlogs:-${DATA}/logs}
LOGFILE=""

usage() { sed -n '3,40p' "$0" | sed 's/^# \{0,1\}//'; }
log() { if [ -n "${LOGFILE}" ]; then echo "$@" | tee -a "${LOGFILE}"; else echo "$@"; fi; }

excluded() {
    local d=$1 x
    for x in ${EXCLUDE}; do [ "${d}" = "${x%/}" ] && return 0; done
    return 1
}

# The archive folders under the data root, relative, one per line (the first "archive" on a path; links are listed
# too: find does not follow them, so nothing under a link is walked)
archive_dirs() {
    ( cd "${DATA}" && find . -xdev \( -type d -o -type l \) -name archive -prune -print 2>/dev/null ) | sed 's#^\./##' | sort
}

# The listed paths, relative, one per line (comments and blanks dropped; absolute or ".." paths refused)
listed_paths() {
    [ -r "${LIST}" ] || return 0
    sed -e 's/#.*//' -e 's/[[:space:]]*$//' -e 's/^[[:space:]]*//' "${LIST}" | while IFS= read -r p; do
        p=${p%/}
        [ -z "${p}" ] && continue
        case "${p}" in /*|*..*) echo "SKIP bad list path '${p}'" >&2; continue;; esac
        echo "${p}"
    done
}
# Everything to move: the listed paths first, then the archive folders
move_candidates() { listed_paths; archive_dirs; }

mirror_ok() {
    [ "${OSA_ARCHIVE_MIRROR_CHECK:-on}" = off ] && return 0
    [ -r "${SYNC_LIST}" ] || return 1
    grep -Eq "^[[:space:]]*RsyncMirror[[:space:]]+\"?${ROOT}/?\"?[[:space:]]*$" "${SYNC_LIST}"
}

# merge <src> <dst>: move src's files into dst (never overwrite), then remove src's empty folders
merge() {
    local src=$1 dst=$2 f rel out n=0
    while IFS= read -r -d '' f; do
        rel=${f#${src}/}; out=${dst}/${rel}
        if [ -L "${f}" ] && [ "$(readlink "${f}")" = "${out}" ]; then rm -f "${f}"; continue; fi   # moved earlier
        mkdir -p "$(dirname "${out}")" || return 1
        if [ ! -e "${out}" ] && [ ! -L "${out}" ]; then
            mv -n "${f}" "${out}" || return 1
        elif [ -f "${out}" ] && [ -f "${f}" ] && cmp -s "${f}" "${out}"; then
            rm -f "${f}"
        else
            mv -n "${f}" "${out}.dup_${STAMP}" || return 1
            log "  kept both: ${rel} (the new one as ${rel}.dup_${STAMP})"
        fi
        n=$((n + 1))
    done < <(find "${src}" \( -type f -o -type l \) -print0)
    [ -d "${dst}" ] || return 1
    find "${src}" -depth -type d -empty -delete 2>/dev/null
    [ ! -e "${src}" ] || rmdir "${src}" 2>/dev/null || { log "  ERROR - ${src} is not empty after the merge"; return 1; }
    log "  merged ${n} files"
}

cmd_status() {
    local links=0 real=0 excl=0 d
    echo "data root     ${DATA}"
    echo "archive root  ${ROOT} $([ -d "${ROOT}" ] && echo "($(du -sh --apparent-size "${ROOT}" 2>/dev/null | cut -f1))" || echo '(not created yet)')"
    echo "mirror line   $(mirror_ok && echo "yes (${SYNC_LIST})" || echo "MISSING in ${SYNC_LIST}")"
    while IFS= read -r d; do
        [ -z "${d}" ] && continue
        if excluded "${d}"; then excl=$((excl + 1))
        elif [ -L "${DATA}/${d}" ]; then links=$((links + 1))
        elif [ -e "${DATA}/${d}" ]; then real=$((real + 1)); echo "  to move: ${d}"; fi
    done < <(move_candidates)
    echo "archive folders + listed paths: ${links} moved (links), ${real} still to move, ${excl} excluded (${EXCLUDE:-none}); list ${LIST}"
}

cmd_check() {
    local bad=0 n=0 d t
    while IFS= read -r d; do
        [ -L "${DATA}/${d}" ] || continue
        n=$((n + 1))
        t=$(readlink "${DATA}/${d}")
        if [ "${t}" != "${ROOT}/${d}" ]; then log "BAD link ${d} -> ${t} (want ${ROOT}/${d})"; bad=1
        elif [ ! -e "${t}" ]; then log "DANGLING ${d} -> ${t}"; bad=1; fi
    done < <(move_candidates | sort -u)
    log "check: ${n} links, $([ ${bad} = 0 ] && echo 'all good' || echo 'ERRORS')"
    return ${bad}
}

cmd_move() {
    local run=0 d s t moved=0 merged=0 err=0 todo=0
    CANDS=$(mktemp); trap 'rm -f "${CANDS}"' RETURN
    local -a planned=()
    local under q
    [ "${1:-}" = "--run" ] && run=1
    if [ ${run} = 1 ]; then
        mirror_ok || { echo "REFUSED - ${SYNC_LIST} has no 'RsyncMirror ${ROOT}' line: the backup mirror would delete the moved archives (add it as root, or OSA_ARCHIVE_MIRROR_CHECK=off on a node without DRCM)"; return 2; }
        mkdir -p "${ROOT}" || return 1
        [ "$(stat -c %d "${DATA}")" = "$(stat -c %d "${ROOT}")" ] || { echo "REFUSED - ${ROOT} is not on the same filesystem as ${DATA}"; return 2; }
        exec 9> "${ROOT}/.osa_data_archive.lock"
        flock -n 9 || { echo "REFUSED - another osa_data_archive.sh is running"; return 2; }
        mkdir -p "${LOGDIR}" 2>/dev/null && LOGFILE=${LOGDIR}/osa_data_archive_${STAMP}.log && : > "${LOGFILE}" || LOGFILE=""
        log "osa_data_archive move starting $(date '+%F %T %Z'): ${DATA} -> ${ROOT}"
    fi
    while IFS= read -r d; do
        [ -z "${d}" ] && continue
        excluded "${d}" && continue
        s=${DATA}/${d}; t=${ROOT}/${d}
        [ -L "${s}" ] && continue
        [ -e "${s}" ] || continue
        case "$(readlink -f "${s}")" in "${ROOT}"/*) continue ;; esac   # under a path that moved already
        under=0; for q in "${planned[@]}"; do case "${d}" in "${q}"|"${q}"/*) under=1 ;; esac; done
        [ ${under} = 1 ] && continue                                    # a listed path of this run, or inside one
        planned+=("${d}")
        todo=$((todo + 1))
        if [ ${run} = 0 ]; then
            echo "would move ${d}$([ -e "${t}" ] && echo ' (merge: the target exists)')"
            continue
        fi
        mkdir -p "$(dirname "${t}")" || { log "ERROR - mkdir for ${d}"; err=1; continue; }
        if [ -e "${t}" ] || [ -L "${t}" ]; then
            log "merge ${d}"
            merge "${s}" "${t}" || { log "ERROR - merge ${d}"; err=1; continue; }
            merged=$((merged + 1))
        else
            mv -T "${s}" "${t}" || { log "ERROR - mv ${d}"; err=1; continue; }
            moved=$((moved + 1))
        fi
        ln -s "${t}" "${s}" || { log "ERROR - link ${d} (the folder is at ${t})"; err=1; continue; }
        log "moved ${d}"
    done < <(move_candidates > "${CANDS}"; cat "${CANDS}")
    if [ ${run} = 0 ]; then
        echo "DRY RUN: ${todo} folders (listed paths + archive folders) would move to ${ROOT} (move --run to do it)"
        mirror_ok || echo "NOTE - ${SYNC_LIST} has no 'RsyncMirror ${ROOT}' line yet: move --run refuses until it does"
        return 0
    fi
    log "moved ${moved}, merged ${merged}, errors ${err}"
    cmd_check || err=1
    return ${err}
}

case "${1:-}" in
    status) cmd_status ;;
    check)  cmd_check ;;
    move)   shift; cmd_move "$@" ;;
    -h|--help) usage; exit 0 ;;
    *) usage; exit 64 ;;
esac
