#!/bin/bash
#
# OSA archiver / purger - keeps the live web data lean and the full run history off-web.
#
# WHAT IT DOES
#   1. Archive (TAM + FAM live web trees: all_stocks/ and fam/):
#        The models write one timestamped set of files per run into each ticker folder
#        (<T>_<kind>_<YYYYmmdd_HHMMSS>.{csv,png,html}) and into summary_reports/. The website only
#        serves the un-timestamped pages (<T>.html, <T>.inc.html, all_stocks_summary.*) and the
#        newest run's charts. This moves every run older than OSA_WEB_KEEP_DAYS into the folder's
#        "archive" subdirectory, so the website (and the rsync, which already excludes "archive")
#        carries only the recent data. The newest run of each ticker is ALWAYS kept live, even if
#        it is older than the window, so a stock that has not been re-analyzed still shows a chart.
#        Nothing is deleted - the files are moved, and kept forever under "archive".
#        (SIP writes its per-run files straight into reports/archive, watchlists/archive and
#        validation/archive; the SIP pipeline itself moves the superseded ones into an "archive/
#        history" subfolder on every run, so SIP needs no sweep here. See osa_sip pipeline.)
#
#   2. Purge logs (OSAlogs): deletes the per-run log files (run_*.log and *_<stamp>.log) older than
#        OSA_LOG_KEEP_DAYS. Logs are never uploaded and are the only thing this script deletes.
#        The rotating osa_<model>.log (and its .1..N) are left alone - they are already bounded.
#
#   3. Archive purge (OFF by default): if OSA_ARCHIVE_KEEP_DAYS is greater than 0, run files under
#        "archive"/"history" folders older than that many days are deleted too. The default is 0 =
#        keep every previous copy forever, which is what the production box wants.
#
# RETENTION (override with environment variables; the defaults are the recommended production values):
#   OSA_WEB_KEEP_DAYS      3    days of runs kept live on the website (older runs -> archive)
#   OSA_LOG_KEEP_DAYS      30   days of per-run logs kept (older -> deleted)
#   OSA_ARCHIVE_KEEP_DAYS  0    days of archived history kept (0 = keep forever, never delete)
#
# Age is read from the YYYYmmdd stamp in each file name (the run time, America/New_York), not the
# file's modification time, so rsync and git copies are aged correctly.
#
# USAGE
#   osa_archive.sh [--dry-run] [-h|--help]
#     --dry-run   print what would move or be deleted, change nothing
#
# Run it once a day from cron, after the day's last model run. Example (America/New_York):
#   CRON_TZ=America/New_York
#   30 20 * * *  . ~/git/osa_public/automate/osa_keys.sh finviz; ~/git/osa_public/automate/osa_archive.sh &>/dev/null
#
# Exit codes: 0 done (even if nothing needed moving), 1 a move or delete failed, 64 bad options.
#
# NOTICE: Output is a rules based estimate from public and subscription data. Not financial advice.

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

DRY_RUN=0
while [ $# -gt 0 ]; do
    case "$1" in
        --dry-run) DRY_RUN=1 ;;
        -h|--help) sed -n '2,46p' "$0"; exit 0 ;;
        *) echo "ERROR - unknown option: $1 (try --help)" >&2; exit 64 ;;
    esac
    shift
done

if [ -z "${TZ:-}" ]; then
    export TZ="America/New_York"
fi
if [ -z "${OSA_PUBLIC_REPO:-}" ]; then
    export OSA_PUBLIC_REPO=${HOME}/git/osa_public
fi
if [ ! -f ${OSA_PUBLIC_REPO}/bash/env/set_vars.sh ]; then
    echo "ERROR - Missing ENV cfg file: ${OSA_PUBLIC_REPO}/bash/env/set_vars.sh" >&2
    exit 1
fi
source ${OSA_PUBLIC_REPO}/bash/env/set_vars.sh > /dev/null

OSA_WEB_KEEP_DAYS=${OSA_WEB_KEEP_DAYS:-3}
OSA_LOG_KEEP_DAYS=${OSA_LOG_KEEP_DAYS:-30}
OSA_ARCHIVE_KEEP_DAYS=${OSA_ARCHIVE_KEEP_DAYS:-0}

STAMP=$(date +%Y%m%d_%H%M%S)
LOGFILE=${OSAlogs}/osa_archive_${STAMP}.log
mkdir -p "${OSAlogs}" 2>/dev/null
: > "${LOGFILE}" 2>/dev/null || LOGFILE=""

ERRORS=0
MOVED=0
PURGED=0

function log {
    if [ -n "${LOGFILE}" ]; then echo "$@" | tee -a "${LOGFILE}"; else echo "$@"; fi
}

# The date (YYYYmmdd) this many days ago, for the "older than" comparisons.
WEB_CUTOFF=$(date -d "${OSA_WEB_KEEP_DAYS} days ago" +%Y%m%d 2>/dev/null)
ARCHIVE_CUTOFF=$(date -d "${OSA_ARCHIVE_KEEP_DAYS} days ago" +%Y%m%d 2>/dev/null)
if [ -z "${WEB_CUTOFF}" ]; then
    log "ERROR - this system's 'date' does not support -d; cannot compute the retention window"
    exit 1
fi

# archive_live_dir <dir> : move every run older than WEB_CUTOFF in <dir> into <dir>/archive,
# always keeping the newest run. Only files named *_<YYYYmmdd>_<HHMMSS>.<ext> are touched.
function archive_live_dir {
    local dir="$1"
    [ -d "${dir}" ] || return 0
    local base name="" newest=0 num datepart f
    shopt -s nullglob
    local -a stamped=()
    # First pass: collect the timestamped files and find the newest run (14 digit number).
    for f in "${dir}"/*; do
        [ -f "${f}" ] || continue
        base=${f##*/}
        if [[ ${base} =~ _([0-9]{8})_([0-9]{6})\.[A-Za-z0-9]+$ ]]; then
            stamped+=("${f}")
            num=$((10#${BASH_REMATCH[1]}${BASH_REMATCH[2]}))
            [ ${num} -gt ${newest} ] && newest=${num}
        fi
    done
    shopt -u nullglob
    [ ${#stamped[@]} -eq 0 ] && return 0
    local store="${dir}/archive"
    for f in "${stamped[@]}"; do
        base=${f##*/}
        [[ ${base} =~ _([0-9]{8})_([0-9]{6})\.[A-Za-z0-9]+$ ]] || continue
        datepart=${BASH_REMATCH[1]}
        num=$((10#${BASH_REMATCH[1]}${BASH_REMATCH[2]}))
        [ ${num} -eq ${newest} ] && continue                       # keep the newest run live
        [ $((10#${datepart})) -ge $((10#${WEB_CUTOFF})) ] && continue   # still inside the window
        if [ ${DRY_RUN} -eq 1 ]; then
            log "would archive ${f#${OSAdata}/} -> archive/"
        else
            mkdir -p "${store}" && mv -f "${f}" "${store}/"
            if [ $? -ne 0 ]; then log "ERROR - could not archive ${f}"; ERRORS=$((ERRORS + 1)); continue; fi
        fi
        MOVED=$((MOVED + 1))
    done
}

# sweep_web_tree <root> : archive every ticker folder and summary_reports under a live web root.
function sweep_web_tree {
    local root="$1"
    [ -d "${root}" ] || return 0
    local sub bn
    for sub in "${root}"/*/; do
        bn=$(basename "${sub}")
        case "${bn}" in
            css|archive|history) continue ;;      # no run files to age
        esac
        archive_live_dir "${sub%/}"
    done
}

log "OSA archive/purge starting at $(date +"%m/%d/%Y %I:%M:%S %p %Z")"
log "Keeping ${OSA_WEB_KEEP_DAYS} day(s) of web runs (cutoff ${WEB_CUTOFF}), ${OSA_LOG_KEEP_DAYS} day(s) of logs; archive purge: $([ ${OSA_ARCHIVE_KEEP_DAYS} -gt 0 ] && echo "${OSA_ARCHIVE_KEEP_DAYS} days" || echo off)"

# 1. Archive the TAM and FAM live web trees.
sweep_web_tree "${OSAall_stocks}"
sweep_web_tree "${OSAdata}/fam"
log "Archived ${MOVED} old run file(s) off the website"

# 2. Purge old per-run logs (never the bounded rotating osa_<model>.log).
if [ -d "${OSAlogs}" ]; then
    LOG_AGE=$((OSA_LOG_KEEP_DAYS - 1)); [ ${LOG_AGE} -lt 0 ] && LOG_AGE=0
    while IFS= read -r -d '' f; do
        if [ ${DRY_RUN} -eq 1 ]; then
            log "would purge log ${f#${OSAdata}/}"
        else
            rm -f "${f}" || { log "ERROR - could not delete ${f}"; ERRORS=$((ERRORS + 1)); continue; }
        fi
        PURGED=$((PURGED + 1))
    done < <(find "${OSAlogs}" -maxdepth 1 -type f \( -name 'run_*.log' -o -name '*_[0-9]*.log' \) \
                ! -name "$(basename "${LOGFILE:-osa_archive_none}")" -mtime +${LOG_AGE} -print0 2>/dev/null)
    log "Purged ${PURGED} old log file(s)"
fi

# 3. Optional: purge archived history older than OSA_ARCHIVE_KEEP_DAYS (off when 0).
if [ "${OSA_ARCHIVE_KEEP_DAYS}" -gt 0 ] 2>/dev/null; then
    APURGED=0
    while IFS= read -r -d '' f; do
        base=${f##*/}
        if [[ ${base} =~ _([0-9]{8})_[0-9]{6}\.[A-Za-z0-9]+$ ]]; then
            [ $((10#${BASH_REMATCH[1]})) -ge $((10#${ARCHIVE_CUTOFF})) ] && continue
            if [ ${DRY_RUN} -eq 1 ]; then
                log "would purge archived ${f#${OSAdata}/}"
            else
                rm -f "${f}" || { log "ERROR - could not delete ${f}"; ERRORS=$((ERRORS + 1)); continue; }
            fi
            APURGED=$((APURGED + 1))
        fi
    done < <(find "${OSAdata}" -type f \( -path '*/archive/*' -o -path '*/history/*' \) -print0 2>/dev/null)
    log "Purged ${APURGED} archived file(s) older than ${OSA_ARCHIVE_KEEP_DAYS} days"
fi

log "Finished at $(date +"%m/%d/%Y %I:%M:%S %p %Z"): ${MOVED} archived, ${PURGED} logs purged, ${ERRORS} error(s)"
[ ${ERRORS} -eq 0 ] && exit 0 || exit 1
