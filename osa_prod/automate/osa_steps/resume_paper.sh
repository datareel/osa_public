#!/bin/bash
#
# resume_paper - resume Webull PAPER trading after a halt (the 11/11 03:30 resume that a chat session lost).
# STEP_ABOUT=un-halt the paper trader ensure lines, clear dev cores' managers.off, ensure the paper manager, flat check
# STEP_LATE_OK=0
# STEP_TIMEOUT=900
# STEP_NO_SWITCH=1
#
#   resume_paper.sh [--dry-run] [--tag TAG|all] [--cores NAME,NAME|all|none] [--wait SEC]
#     --tag     the #HALT_<tag># prefixes to remove (default all)
#     --cores   the dev cores whose var/managers.off is removed: NAME,NAME | all (every core that has one) | none.
#               Default: EXACTLY the cores halt_paper recorded as ON ($OSAetc/osa_steps/halt_record.json); a recorded
#               core that no longer exists is skipped with a warning. No record (a halt made by hand): REFUSED,
#               naming the cores that have managers.off - pass --cores. A record already used by an earlier resume
#               is refused too when there are #HALT_ lines to remove (that halt was not halt_paper's).
#     --wait    seconds to wait for the paper manager's pid after ensure (default 120)
#
# The sequence (each part idempotent: a second run finds nothing to do and passes):
#   a. back up the crontab ($OSAetc/osa_steps/backups/)
#   b. remove the "#HALT_<tag># " prefixes: the lines are printed first (the dry run), then a guarded edit installs
#      it (only those lines may change, each an osa_prod / osa_public job line; re-read and compared)
#   c. verify no #HALT_<tag># line is left
#   d. remove the dev cores' var/managers.off (the halt record's cores, or --cores)
#   e. stop the dry_run trader manager if it runs (one manager trades the paper list)
#   f. osa_trader_manager.sh --mode paper ensure
#   g. wait for the paper manager's pid, then the read-only flat check (osa_trader.sh check --mode paper):
#      0 positions, 0 open orders, kill switch clear
#   h. a summary (the log, and results/<id>.summary.txt under the runner)
# REFUSES inside 03:50-04:15, 09:25-09:35, 15:50-16:05 and 19:45-20:05 ET, while osa_update.sh has cron paused,
# and on a node the DRCM node gate refuses. Exit 0 done, 1 a part failed, 2 refused, 64 bad options.

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

source "$(dirname "$0")/_lib.sh"
TAG=all
CORES=record
WAIT=120
while [ $# -gt 0 ]; do
    case "$1" in
        --dry-run) DRY_RUN=1; shift ;;
        --tag) TAG=$2; shift 2 ;;
        --cores) CORES=$2; shift 2 ;;
        --wait) WAIT=$2; shift 2 ;;
        -h|--help) sed -n '2,/^# and on a node/s/^# \{0,1\}//p' "$0"; exit 0 ;;
        *) echo "unknown option $1"; exit 64 ;;
    esac
done
[[ "${TAG}" =~ ^[A-Za-z0-9_]+$ ]] || { echo "bad --tag ${TAG}"; exit 64; }
[[ "${WAIT}" =~ ^[0-9]+$ ]] || { echo "bad --wait ${WAIT}"; exit 64; }

say "start (tag ${TAG}, cores ${CORES}$([ ${DRY_RUN} -eq 1 ] && echo ', DRY RUN'))"
steps_switch_guards

# Which dev cores to turn back on, decided before anything changes
OFF_NOW=$(ls -1d "${OSA_DATA}"/cores/*/var/managers.off 2>/dev/null | awk -F/ '{ print $(NF-2) }' | tr '\n' ' ')
if [ "${CORES}" == "record" ]; then
    if [ ! -f "${HALT_RECORD}" ]; then
        say "REFUSED - no halt record (${HALT_RECORD}): this halt was not made by halt_paper, so which dev cores were ON is"
        say "          not known. Cores with managers.off now: ${OFF_NOW:-none}. Pass --cores NAME,NAME (or none) to say which to turn on."
        exit 2
    fi
    REC_TAG=$(steps_record_read tag)
    REC_CORES=$(steps_record_read cores | tr '\n' ' ')
    REC_RESUMED=$(steps_record_read resumed)
    # only the paper trader ensure lines count (a job halted by hand stays halted; recheck 11/20)
    PENDING=$(crontab -l 2>/dev/null | grep -E "$(steps_halt_re "${TAG}")" | grep -cF "${TRADER_ENSURE}")
    if [ "${TAG}" != "all" ] && [ "${TAG}" != "${REC_TAG}" ]; then
        say "REFUSED - the halt record is for tag ${REC_TAG}, not ${TAG}: pass --cores NAME,NAME (or none)"
        exit 2
    fi
    if [ -n "${REC_RESUMED}" ] && [ "${PENDING}" -gt 0 ]; then
        say "REFUSED - the halt record (tag ${REC_TAG}, ${REC_CORES:-no cores}) was already used by a resume at ${REC_RESUMED},"
        say "          and the crontab has ${PENDING} #HALT_ line(s) again: a later halt not made by halt_paper. Cores with"
        say "          managers.off now: ${OFF_NOW:-none}. Pass --cores NAME,NAME (or none)."
        exit 2
    fi
    say "halt record: tag ${REC_TAG}, $(steps_record_read time), cores ON then: ${REC_CORES:-none}"
    CORE_LIST=${REC_CORES}
elif [ "${CORES}" == "all" ]; then
    CORE_LIST=${OFF_NOW}
elif [ "${CORES}" == "none" ]; then
    CORE_LIST=
else
    CORE_LIST=${CORES//,/ }
fi

# a. backup
if [ ${DRY_RUN} -eq 1 ]; then
    say "DRY RUN - would back up the crontab to ${STEPS_DIR}/backups/"
else
    done_ "a. crontab backed up: $(steps_backup_crontab)"
fi

# b. un-halt
RE=$(steps_halt_re "${TAG}")
CUR=$(crontab -l 2>/dev/null)
# only the paper trader ensure lines halt_paper prefixed (review 11/20: every #HALT_ line was un-halted, including a
# job someone halted by hand)
N=$(printf '%s\n' "${CUR}" | grep -E "${RE}" | grep -cF "${TRADER_ENSURE}")
if [ "${N}" -eq 0 ]; then
    done_ "b. no #HALT_${TAG/all/<tag>}# line in the crontab (already resumed)"
else
    say "b. the crontab edit (dry run): remove the prefix from ${N} line(s):"
    printf '%s\n' "${CUR}" | grep -E "${RE}" | grep -F "${TRADER_ENSURE}" | sed 's/^/    - /'
    if [ ${DRY_RUN} -eq 1 ]; then
        say "DRY RUN - would install the edit"
    elif printf '%s\n' "${CUR}" | awk -v re="${RE}" -v m="${TRADER_ENSURE}" 'index($0, m) && $0 ~ re { sub(re, "") } { print }' | steps_install_crontab "${N}"; then
        done_ "b. removed the #HALT_ prefix from ${N} line(s)"
    else
        fail "b. the crontab edit was not installed"
    fi
fi

# c. verify
if [ ${DRY_RUN} -eq 0 ]; then
    LEFT=$(crontab -l 2>/dev/null | grep -E "${RE}" | grep -cF "${TRADER_ENSURE}")
    OTHER=$(crontab -l 2>/dev/null | grep -E "${RE}" | grep -vcF "${TRADER_ENSURE}")
    [ "${OTHER}" -gt 0 ] && say "   (${OTHER} other #HALT_ line(s) stay halted: not halt_paper's trader ensure lines)"
    [ "${LEFT}" -eq 0 ] && done_ "c. HALT count 0 on the paper trader ensure lines" || fail "c. ${LEFT} paper trader #HALT_ line(s) still in the crontab"
fi

# d. managers.off: exactly the chosen cores
if [ -z "${CORE_LIST// /}" ]; then
    done_ "d. no dev core to turn on (${CORES})"
fi
for c in ${CORE_LIST}; do
    if ! [[ "${c}" =~ ^[A-Za-z0-9_]+$ ]]; then fail "d. bad core name ${c}"; continue; fi
    if [ ! -d "${OSA_DATA}/cores/${c}" ]; then
        say "WARNING - d. core ${c} no longer exists (${OSA_DATA}/cores/${c}): skipped"
        SUMMARY+=("warn d. core ${c} no longer exists: skipped")
        continue
    fi
    f=${OSA_DATA}/cores/${c}/var/managers.off
    if [ ! -e "${f}" ]; then
        done_ "d. core ${c}: no managers.off (already on)"
    elif act rm -f "${f}"; then
        [ ${DRY_RUN} -eq 1 ] || { [ ! -e "${f}" ] && done_ "d. core ${c}: managers.off removed" || fail "d. core ${c}: managers.off still there"; }
    fi
done

# e. the dry_run trader manager
if "${TRADER_MANAGER}" --mode dry_run status > /dev/null 2>&1; then
    act "${TRADER_MANAGER}" --mode dry_run stop
    if [ ${DRY_RUN} -eq 0 ]; then
        "${TRADER_MANAGER}" --mode dry_run status > /dev/null 2>&1 && fail "e. the dry_run trader manager still runs" \
            || done_ "e. the dry_run trader manager stopped"
    fi
else
    done_ "e. no dry_run trader manager running"
fi

# f. ensure the paper manager
if [ ${STEP_FAILS} -gt 0 ]; then
    fail "f. not starting the paper trader manager: an earlier part failed"
    steps_write_summary; exit 1
fi
if act "${TRADER_MANAGER}" --mode paper ensure; then
    [ ${DRY_RUN} -eq 1 ] || done_ "f. paper trader manager ensure rc 0"
else
    fail "f. paper trader manager ensure failed"
fi

# g. pid + flat check
if [ ${DRY_RUN} -eq 1 ]; then
    say "DRY RUN - would wait up to ${WAIT} s for the paper manager, then run the read-only flat check"
    steps_write_summary; exit 0
fi
T0=$(date +%s)
until "${TRADER_MANAGER}" --mode paper status > /dev/null 2>&1; do
    if [ $(( $(date +%s) - T0 )) -ge ${WAIT} ]; then break; fi
    sleep 5
done
if "${TRADER_MANAGER}" --mode paper status > /dev/null 2>&1; then
    done_ "g. paper trader manager running"
else
    fail "g. the paper trader manager is not running ${WAIT} s after ensure"
fi
steps_flat_check
if [ "${FLAT_RC}" != "0" ] || [ -z "${FLAT_POS}" ]; then
    fail "g. flat check: osa_trader.sh check --mode paper rc ${FLAT_RC}, output not understood"
else
    [ "${FLAT_POS}" -eq 0 ] && done_ "g. positions 0" || fail "g. the paper account holds ${FLAT_POS} position(s): not flat"
    if [ -z "${FLAT_ORD}" ]; then fail "g. open orders not shown by the check"
    elif [ "${FLAT_ORD}" -eq 0 ]; then done_ "g. open orders 0"
    else fail "g. ${FLAT_ORD} open order(s) at the broker: not flat"; fi
    [ "${FLAT_KILL}" == "clear" ] && done_ "g. kill switch clear" || fail "g. kill switch: ${FLAT_KILL:-unknown}"
fi

[ ${STEP_FAILS} -eq 0 ] && [ "${CORES}" == "record" ] && steps_record_mark_resumed
steps_write_summary
[ ${STEP_FAILS} -eq 0 ]
