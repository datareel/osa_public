#!/bin/bash
#
# OSA log rotate and purge - keeps the OSA log directory (OSAlogs, default ~/osa_data/logs) clean.
#
# Every SIP run (every 5 minutes on a busy day), TAM, FAM, validate, screener, trader and update run
# writes its own timestamped log into OSAlogs, so the folder gains hundreds of files a day. This
# script keeps only today's logs at the top level and files the rest by day, compressed, then deletes
# the days that are past the retention window.
#
# COMMANDS
#   rotate   1. Per-run logs (a *.log whose name holds a _YYYYmmdd_HHMMSS stamp) from before today are
#               moved into OSAlogs/archive/YYYYmmdd/ (the day in the file name) and gzipped.
#            2. An un-stamped log (for example a *_cron.log that cron rewrites each run) larger than
#               OSA_LOG_ROTATE_MB is moved into OSAlogs/archive/<today>/<name>.<stamp>.log and gzipped;
#               the job writing it starts a fresh one on its next run.
#            Never touched: a log that any process still has open (checked in /proc, so a run going
#            past midnight is safe), a log changed in the last OSA_LOG_MIN_AGE_MIN minutes, and the
#            logs that rotate themselves (osa_sip.log, osa_tam.log, osa_fam.log, osa_sip_manager.log; the
#            C++ TAM swing / FAM long hold write osa_tam_swing.log / osa_fam_longhold.log as osa_public's
#            logsetup does: 10 MB, 10 backups) and their .1 .. .N backups, see OSA_LOG_SELF_ROTATING.
#            3. News database days ($OSA_DATA/db/news/store, news/store before the 2026-11-02n migration) older
#               than OSA_NEWS_KEEP_DAYS (90) are gzipped into $OSA_DATA/db/news/archive (cpp/bin/osa_news_archive).
#   purge    1. Deletes OSAlogs/archive/YYYYmmdd/ day folders older than OSA_LOG_KEEP_DAYS.
#            2. Deletes per-run logs still at the top level that are older than OSA_LOG_KEEP_DAYS
#               (only if rotate has not been running).
#            3. If OSA_LOG_ARCHIVE_MAX_MB is above 0 and the archive is still bigger, deletes the
#               oldest day folders until it fits (today's and yesterday's are always kept).
#            Only files under OSAlogs are ever deleted.
#   status   Shows the log folder size, file counts, the archive days and the last rotate/purge runs.
#   all      rotate, then purge.
#
# OPTIONS
#   --dry-run   print what would move or be deleted, change nothing
#   -h|--help   this help
#
# SETTINGS (environment variables; the defaults are the production values)
#   OSA_LOG_KEEP_DAYS        30   days of logs kept (archive day folders older than this are deleted)
#   OSA_LOG_ROTATE_MB        50   an un-stamped log bigger than this is rotated
#   OSA_LOG_MIN_AGE_MIN      60   a log changed less than this many minutes ago is left alone
#   OSA_LOG_ARCHIVE_MAX_MB   0    size cap for OSAlogs/archive (0 = no cap, age only)
#   OSA_LOG_SELF_ROTATING    "osa_sip.log osa_tam.log osa_fam.log osa_sip_manager.log osa_tam_swing.log osa_fam_longhold.log"
#
# OUTPUT
#   Each run writes OSAlogs/osa_log_<command>_<YYYYmmdd_HHMMSS>.log. Problem lines start "ERROR -" or
#   "WARNING -", and the last line starts "Finished at" with the counts and "N error(s), N warning(s)"
#   (the SIP process checker reads these).
#
# CRON (America/New_York, every day, in the quiet window after FAM 21:30 and before TAM 03:00):
#   10 1 * * *  ~/git/osa_prod/automate/osa_log_rotate.sh rotate &> ~/osa_data/logs/osa_log_rotate_cron.log
#   40 1 * * *  ~/git/osa_prod/automate/osa_log_rotate.sh purge  &> ~/osa_data/logs/osa_log_purge_cron.log
#
# Exit codes: 0 done, 1 something failed (see the ERROR lines), 64 bad options, 75 another
# rotate/purge run holds the lock.
#
# Needs only bash, coreutils, findutils, gzip and util-linux (flock): all in the RHEL 8, 9 and 10 base.

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

CMD=""
DRY_RUN=0
while [ $# -gt 0 ]; do
    case "$1" in
        rotate|purge|status|all) CMD="$1" ;;
        --dry-run) DRY_RUN=1 ;;
        -h|--help) sed -n '2,55p' "$0"; exit 0 ;;
        *) echo "ERROR - unknown option: $1 (try --help)" >&2; exit 64 ;;
    esac
    shift
done
if [ -z "${CMD}" ]; then
    echo "ERROR - give a command: rotate, purge, status or all (try --help)" >&2
    exit 64
fi

if [ -z "${TZ:-}" ]; then
    export TZ="America/New_York"
fi
if [ -z "${OSA_REPO:-}" ]; then
    export OSA_REPO=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
fi
if [ ! -f ${OSA_REPO}/bash/env/set_vars.sh ]; then
    echo "ERROR - Missing ENV cfg file: ${OSA_REPO}/bash/env/set_vars.sh" >&2
    exit 1
fi
source ${OSA_REPO}/bash/env/set_vars.sh > /dev/null

OSA_LOG_KEEP_DAYS=${OSA_LOG_KEEP_DAYS:-30}
OSA_LOG_ROTATE_MB=${OSA_LOG_ROTATE_MB:-50}
OSA_LOG_MIN_AGE_MIN=${OSA_LOG_MIN_AGE_MIN:-60}
OSA_LOG_ARCHIVE_MAX_MB=${OSA_LOG_ARCHIVE_MAX_MB:-0}
OSA_LOG_SELF_ROTATING=${OSA_LOG_SELF_ROTATING:-"osa_sip.log osa_tam.log osa_fam.log osa_sip_manager.log osa_tam_swing.log osa_fam_longhold.log"}

for v in OSA_LOG_KEEP_DAYS OSA_LOG_ROTATE_MB OSA_LOG_MIN_AGE_MIN OSA_LOG_ARCHIVE_MAX_MB; do
    if ! [[ ${!v} =~ ^[0-9]+$ ]]; then
        echo "ERROR - ${v} must be a whole number (got '${!v}')" >&2
        exit 64
    fi
done
if [ "${OSA_LOG_KEEP_DAYS}" -lt 2 ]; then
    echo "ERROR - OSA_LOG_KEEP_DAYS must be at least 2 (got ${OSA_LOG_KEEP_DAYS})" >&2
    exit 64
fi

LOGDIR=$(readlink -f "${OSAlogs%/}" 2>/dev/null || echo "${OSAlogs%/}")
ARCHIVE=${LOGDIR}/archive
if [ -z "${LOGDIR}" ] || [ "${LOGDIR}" = "/" ] || [ "${LOGDIR}" = "${HOME%/}" ]; then
    echo "ERROR - refusing to work on OSAlogs='${OSAlogs}'" >&2
    exit 1
fi

TODAY=$(date +%Y%m%d)
YESTERDAY=$(date -d "1 day ago" +%Y%m%d 2>/dev/null)
KEEP_CUTOFF=$(date -d "$((OSA_LOG_KEEP_DAYS - 1)) days ago" +%Y%m%d 2>/dev/null)
if [ -z "${KEEP_CUTOFF}" ] || [ -z "${YESTERDAY}" ]; then
    echo "ERROR - this system's 'date' does not support -d; cannot compute the retention window" >&2
    exit 1
fi

ERRORS=0
WARNINGS=0
LOGFILE=""

function log {
    if [ -n "${LOGFILE}" ]; then echo "$@" | tee -a "${LOGFILE}"; else echo "$@"; fi
}
function error { log "ERROR - $*"; ERRORS=$((ERRORS + 1)); }
function warn  { log "WARNING - $*"; WARNINGS=$((WARNINGS + 1)); }

# Human readable size of a byte count.
function human {
    awk -v b="$1" 'BEGIN { split("B KB MB GB TB", u); i = 1; while (b >= 1024 && i < 5) { b /= 1024; i++ }
                           printf (i == 1 ? "%d %s" : "%.1f %s"), b, u[i] }'
}

# Bytes used under a path (0 if missing).
function bytes_of {
    [ -e "$1" ] || { echo 0; return; }
    du -sb "$1" 2>/dev/null | awk '{print $1+0}'
}

# OPEN_FILES: every file under LOGDIR that one of this user's processes has open right now.
declare -A OPEN_FILES
function scan_open_files {
    OPEN_FILES=()
    local target
    while IFS= read -r target; do
        OPEN_FILES["${target}"]=1
    done < <(find /proc/[0-9]*/fd -maxdepth 1 -type l -lname "${LOGDIR}/*" -printf '%l\n' 2>/dev/null)
}

# is_self_rotating <name> : the Python RotatingFileHandler logs and their numbered backups.
function is_self_rotating {
    local name="$1" s
    for s in ${OSA_LOG_SELF_ROTATING}; do
        [ "${name}" = "${s}" ] && return 0
        [[ ${name} =~ ^${s//./\\.}\.[0-9]+$ ]] && return 0
    done
    return 1
}

# archive_one <file> <day> <archived name> : move into archive/<day>/ and gzip it there.
function archive_one {
    local f="$1" day="$2" name="$3"
    local dest="${ARCHIVE}/${day}"
    local target="${dest}/${name}" n=1
    while [ -e "${target}" ] || [ -e "${target}.gz" ]; do
        target="${dest}/${name%.log}.${n}.log"; n=$((n + 1))
    done
    if [ ${DRY_RUN} -eq 1 ]; then
        log "would rotate ${f#${LOGDIR}/} -> ${target#${LOGDIR}/}.gz"
        return 0
    fi
    mkdir -p "${dest}" || { error "could not create ${dest}"; return 1; }
    mv -f "${f}" "${target}" || { error "could not move ${f} to ${dest}"; return 1; }
    if ! gzip -6 -f "${target}" 2>/dev/null; then
        warn "could not gzip ${target#${LOGDIR}/} (kept uncompressed)"
    fi
    return 0
}

function do_rotate {
    if [ ! -d "${LOGDIR}" ]; then
        log "No log folder ${LOGDIR}; nothing to rotate"
        return 0
    fi
    scan_open_files
    local rotated=0 big=0 skipped_open=0 skipped_new=0
    local limit=$((OSA_LOG_ROTATE_MB * 1024 * 1024))
    local now f name day size mtime
    now=$(date +%s)
    shopt -s nullglob
    for f in "${LOGDIR}"/*.log; do
        [ -f "${f}" ] || continue
        [ "${f}" = "${LOGFILE}" ] && continue
        name=${f##*/}
        is_self_rotating "${name}" && continue
        if [[ ${name} =~ _([0-9]{8})_[0-9]{6} ]]; then
            day=${BASH_REMATCH[1]}
            [ $((10#${day})) -ge $((10#${TODAY})) ] && continue            # today's: stays live
            size=-1
        else
            size=$(stat -c %s "${f}" 2>/dev/null || echo 0)
            [ "${OSA_LOG_ROTATE_MB}" -eq 0 ] && continue
            [ "${size}" -le "${limit}" ] && continue
            day=${TODAY}
        fi
        if [ -n "${OPEN_FILES[${f}]:-}" ]; then
            [ "${size}" -ge 0 ] && warn "${name} is $(human ${size}) but still open by a running job; not rotated"
            skipped_open=$((skipped_open + 1)); continue
        fi
        mtime=$(stat -c %Y "${f}" 2>/dev/null || echo "${now}")
        if [ $((now - mtime)) -lt $((OSA_LOG_MIN_AGE_MIN * 60)) ]; then
            skipped_new=$((skipped_new + 1)); continue
        fi
        if [ "${size}" -ge 0 ]; then
            log "Rotating ${name} ($(human ${size}), over ${OSA_LOG_ROTATE_MB} MB)"
            archive_one "${f}" "${day}" "${name%.log}.$(date +%Y%m%d_%H%M%S).log" && big=$((big + 1))
        else
            archive_one "${f}" "${day}" "${name}" && rotated=$((rotated + 1))
        fi
    done
    shopt -u nullglob
    [ ${skipped_open} -gt 0 ] && log "Left ${skipped_open} log(s) alone: still open by a running job"
    [ ${skipped_new} -gt 0 ] && log "Left ${skipped_new} log(s) alone: changed in the last ${OSA_LOG_MIN_AGE_MIN} min"
    SUMMARY="${rotated} per-run log(s) rotated, ${big} large log(s) rotated"
    log "${SUMMARY}"
    rotate_news
}

# The OSA news database ($OSA_DATA/db/news): store days older than OSA_NEWS_KEEP_DAYS (90) are gzipped into
# db/news/archive/ by cpp/bin/osa_news_archive (the store's lock; a dry run lists them; osa_news.sh archive's twin).
function rotate_news {
    local news=${OSA_REPO}/cpp/bin/osa_news_archive out
    [ -x "${news}" ] && { [ -d "${OSAdata}/db/news/store" ] || [ -d "${OSAdata}/news/store" ]; } || return 0   # db/news since 2026-11-02n
    if [ ${DRY_RUN} -eq 1 ]; then
        out=$("${news}" --data "${OSAdata}" --keep-days "${OSA_NEWS_KEEP_DAYS:-90}" 2>&1)
    else
        out=$("${news}" --data "${OSAdata}" --keep-days "${OSA_NEWS_KEEP_DAYS:-90}" --apply 2>&1)
    fi
    if [ $? -eq 0 ]; then
        log "News database: ${out}"
    else
        warn "news database archive failed: ${out}"
    fi
}

# remove_day <dir> <why> : delete one archive day folder.
function remove_day {
    local d="$1" why="$2" sz
    sz=$(bytes_of "${d}")
    if [ ${DRY_RUN} -eq 1 ]; then
        log "would purge ${d#${LOGDIR}/} ($(human ${sz}), ${why})"
    else
        rm -rf -- "${d}" || { error "could not delete ${d}"; return 1; }
        log "Purged ${d#${LOGDIR}/} ($(human ${sz}), ${why})"
    fi
    FREED=$((FREED + sz))
    return 0
}

function do_purge {
    if [ ! -d "${LOGDIR}" ]; then
        log "No log folder ${LOGDIR}; nothing to purge"
        return 0
    fi
    local days=0 loose=0 capped=0 d day f sz
    FREED=0
    shopt -s nullglob
    # 1. Archive day folders past the window.
    for d in "${ARCHIVE}"/*/; do
        d=${d%/}; day=${d##*/}
        [[ ${day} =~ ^[0-9]{8}$ ]] || continue
        [ $((10#${day})) -ge $((10#${KEEP_CUTOFF})) ] && continue
        remove_day "${d}" "older than ${OSA_LOG_KEEP_DAYS} days" && days=$((days + 1))
    done
    # 2. Per-run logs left at the top level past the window (rotate not running).
    scan_open_files
    for f in "${LOGDIR}"/*.log "${LOGDIR}"/*.log.gz; do
        [ -f "${f}" ] || continue
        [ "${f}" = "${LOGFILE}" ] && continue
        [[ ${f##*/} =~ _([0-9]{8})_[0-9]{6} ]] || continue
        [ $((10#${BASH_REMATCH[1]})) -ge $((10#${KEEP_CUTOFF})) ] && continue
        [ -n "${OPEN_FILES[${f}]:-}" ] && continue
        sz=$(stat -c %s "${f}" 2>/dev/null || echo 0)
        if [ ${DRY_RUN} -eq 1 ]; then
            log "would purge ${f#${LOGDIR}/}"
        else
            rm -f -- "${f}" || { error "could not delete ${f}"; continue; }
        fi
        FREED=$((FREED + sz)); loose=$((loose + 1))
    done
    [ ${loose} -gt 0 ] && warn "purged ${loose} per-run log(s) older than ${OSA_LOG_KEEP_DAYS} days from the top level: is the rotate job running?"
    # 3. Optional size cap, oldest day first, never today or yesterday.
    if [ "${OSA_LOG_ARCHIVE_MAX_MB}" -gt 0 ] && [ -d "${ARCHIVE}" ]; then
        local cap=$((OSA_LOG_ARCHIVE_MAX_MB * 1024 * 1024)) total
        total=$(bytes_of "${ARCHIVE}")
        [ ${DRY_RUN} -eq 1 ] && total=$((total - FREED))
        for d in "${ARCHIVE}"/*/; do
            [ "${total}" -le "${cap}" ] && break
            d=${d%/}; day=${d##*/}
            [[ ${day} =~ ^[0-9]{8}$ ]] || continue
            [ $((10#${day})) -ge $((10#${YESTERDAY})) ] && continue
            sz=$(bytes_of "${d}")
            remove_day "${d}" "archive over ${OSA_LOG_ARCHIVE_MAX_MB} MB" && { capped=$((capped + 1)); total=$((total - sz)); }
        done
        [ "${total}" -gt "${cap}" ] && warn "the log archive is $(human ${total}), still over OSA_LOG_ARCHIVE_MAX_MB=${OSA_LOG_ARCHIVE_MAX_MB} after keeping today and yesterday"
    fi
    shopt -u nullglob
    SUMMARY="$((days + capped)) archive day(s) purged, ${loose} loose log(s) purged, $(human ${FREED}) freed"
    log "${SUMMARY}"
}

function do_status {
    local top arch=0 ndays=0 first="" last="" d f
    shopt -s nullglob
    top=$(find "${LOGDIR}" -maxdepth 1 -type f 2>/dev/null | wc -l)
    echo "OSA logs:       ${LOGDIR} ($(human $(bytes_of "${LOGDIR}")) in all)"
    echo "Top level:      ${top} file(s), $(human $(find "${LOGDIR}" -maxdepth 1 -type f -printf '%s\n' 2>/dev/null | awk '{s+=$1} END {print s+0}'))"
    for d in "${ARCHIVE}"/*/; do
        d=${d%/}; [[ ${d##*/} =~ ^[0-9]{8}$ ]] || continue
        [ -z "${first}" ] && first=${d##*/}
        last=${d##*/}; ndays=$((ndays + 1))
    done
    arch=$(bytes_of "${ARCHIVE}")
    if [ ${ndays} -gt 0 ]; then
        echo "Archive:        ${ndays} day(s) ${first} .. ${last}, $(human ${arch})"
    else
        echo "Archive:        empty"
    fi
    echo "Retention:      ${OSA_LOG_KEEP_DAYS} days (purge before ${KEEP_CUTOFF}); rotate un-stamped logs over ${OSA_LOG_ROTATE_MB} MB; archive cap $([ "${OSA_LOG_ARCHIVE_MAX_MB}" -gt 0 ] && echo "${OSA_LOG_ARCHIVE_MAX_MB} MB" || echo off)"
    echo "Disk:           $(df -P "${LOGDIR}" 2>/dev/null | awk 'NR==2 {printf "%s used, %d MB free on %s", $5, $4/1024, $6}')"
    for c in rotate purge; do
        f=$(find "${LOGDIR}" -maxdepth 1 -type f -name "osa_log_${c}_[0-9]*_[0-9]*.log" 2>/dev/null | sort | tail -1)
        if [ -n "${f}" ]; then
            echo "Last ${c}:$(printf '%*s' $((10 - ${#c})) '')$(tail -1 "${f}")"
        else
            echo "Last ${c}:$(printf '%*s' $((10 - ${#c})) '')none at the top level (older runs are in archive/)"
        fi
    done
    shopt -u nullglob
}

if [ "${CMD}" = "status" ]; then
    do_status
    exit 0
fi

mkdir -p "${LOGDIR}" 2>/dev/null

# One rotate/purge at a time: rotate and purge share the lock so they can never overlap.
LOCKFILE=${LOGDIR}/.osa_log_rotate.lock
if command -v flock > /dev/null 2>&1; then
    exec 9> "${LOCKFILE}" || { echo "ERROR - cannot open the lock file ${LOCKFILE}" >&2; exit 1; }
    if ! flock -n 9; then
        echo "WARNING - another osa_log_rotate.sh run holds ${LOCKFILE}; exiting" >&2
        exit 75
    fi
else
    LOCKDIR=${LOCKFILE}.d
    if ! mkdir "${LOCKDIR}" 2>/dev/null; then
        echo "WARNING - another osa_log_rotate.sh run holds ${LOCKDIR}; exiting (remove it if no run is going)" >&2
        exit 75
    fi
    trap 'rmdir "${LOCKDIR}" 2>/dev/null' EXIT
fi

STAMP=$(date +%Y%m%d_%H%M%S)
if [ ${DRY_RUN} -eq 0 ]; then
    LOGFILE=${LOGDIR}/osa_log_${CMD}_${STAMP}.log
    : > "${LOGFILE}" 2>/dev/null || LOGFILE=""
fi

log "OSA log ${CMD} starting at $(date +"%m/%d/%Y %I:%M:%S %p %Z") in ${LOGDIR}$([ ${DRY_RUN} -eq 1 ] && echo " (dry run, nothing changes)")"
BEFORE=$(bytes_of "${LOGDIR}")
SUMMARY=""
case "${CMD}" in
    rotate) do_rotate ;;
    purge)  do_purge ;;
    all)    do_rotate; R=${SUMMARY}; do_purge; SUMMARY="${R}, ${SUMMARY}" ;;
esac
AFTER=$(bytes_of "${LOGDIR}")
log "Log folder $(human ${BEFORE}) -> $(human ${AFTER})"
log "Finished at $(date +"%m/%d/%Y %I:%M:%S %p %Z"): ${SUMMARY}, ${ERRORS} error(s), ${WARNINGS} warning(s)"
[ ${ERRORS} -eq 0 ] && exit 0 || exit 1
