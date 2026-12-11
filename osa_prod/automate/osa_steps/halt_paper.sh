#!/bin/bash
#
# halt_paper - halt Webull PAPER trading (the reverse of resume_paper).
# STEP_ABOUT=halt the paper trader ensure lines, drain + stop the paper manager, managers.off for dev cores
# STEP_LATE_OK=0
# STEP_TIMEOUT=900
# STEP_NO_SWITCH=1
#
#   halt_paper.sh [--dry-run] [--tag TAG] [--cores NAME,NAME|all|none] [--wait SEC] [--allow-open]
#     --tag         the prefix "#HALT_<tag># " (default the day, MMDD)
#     --cores       dev cores to stop with managers.off (osa_core.sh managers stop NAME; default all; none: leave)
#     --wait        seconds the paper manager may take to drain and stop (default 300)
#     --allow-open  halt even when the read-only flat check shows positions or open orders (they are then left
#                   to nobody: default refuse)
#
#   1. read-only flat check (refused with positions / open orders unless --allow-open)
#   2. back up the crontab; prefix the active paper trader ensure lines with "#HALT_<tag># " (guarded edit:
#      only those lines change; re-read and compared); verify none is left active
#   3. osa_trader_manager.sh --mode paper drain, then stop --wait SEC; verify it is stopped
#   4. dev cores: records the ones that are ON (no managers.off) in $OSAetc/osa_steps/halt_record.json (tag, time,
#      cores; an older record is kept in backups/), then osa_core.sh managers stop NAME (writes managers.off) for
#      each; verify managers.off. resume_paper turns on exactly the recorded cores.
#   5. a summary
# Same refusals as resume_paper (no-switch windows, cron paused by osa_update.sh, the node gate).
# Exit 0 done, 1 a part failed, 2 refused, 64 bad options.

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

source "$(dirname "$0")/_lib.sh"
TAG=$(steps_clock +%m%d)
CORES=all
WAIT=300
ALLOW_OPEN=0
while [ $# -gt 0 ]; do
    case "$1" in
        --dry-run) DRY_RUN=1; shift ;;
        --tag) TAG=$2; shift 2 ;;
        --cores) CORES=$2; shift 2 ;;
        --wait) WAIT=$2; shift 2 ;;
        --allow-open) ALLOW_OPEN=1; shift ;;
        -h|--help) sed -n '2,/^# Exit 0/s/^# \{0,1\}//p' "$0"; exit 0 ;;
        *) echo "unknown option $1"; exit 64 ;;
    esac
done
[[ "${TAG}" =~ ^[A-Za-z0-9_]+$ ]] || { echo "bad --tag ${TAG}"; exit 64; }
[[ "${WAIT}" =~ ^[0-9]+$ ]] || { echo "bad --wait ${WAIT}"; exit 64; }

say "start (tag ${TAG}, cores ${CORES}$([ ${DRY_RUN} -eq 1 ] && echo ', DRY RUN'))"
steps_switch_guards

# 1. flat check
if [ ${DRY_RUN} -eq 1 ]; then
    say "DRY RUN - would run the read-only flat check (osa_trader.sh check --mode paper)"
else
    steps_flat_check
    # open positions or orders seen: refuse; else a check that failed or printed no counts is not "flat" either
    # (fail closed: empty counts used to read as 0)
    if [ "${FLAT_POS:-0}" != "0" ] || [ "${FLAT_ORD:-0}" != "0" ]; then
        if [ ${ALLOW_OPEN} -eq 1 ]; then
            say "WARNING - ${FLAT_POS:-?} position(s), ${FLAT_ORD:-?} open order(s): halting anyway (--allow-open)"
        else
            say "REFUSED - the paper account has ${FLAT_POS:-?} position(s) and ${FLAT_ORD:-?} open order(s): a halt would leave them unmanaged (--allow-open to halt anyway)"
            exit 2
        fi
    elif [ "${FLAT_RC:-1}" != "0" ] || [ -z "${FLAT_POS}" ] || [ -z "${FLAT_ORD}" ]; then
        if [ ${ALLOW_OPEN} -eq 1 ]; then
            say "WARNING - the flat check failed (rc ${FLAT_RC:-?}, positions '${FLAT_POS}', open orders '${FLAT_ORD}'): halting anyway (--allow-open)"
        else
            say "REFUSED - the flat check failed (rc ${FLAT_RC:-?}, positions '${FLAT_POS}', open orders '${FLAT_ORD}'): cannot tell the paper account is flat (--allow-open to halt anyway)"
            exit 2
        fi
    fi
fi

# 2. crontab
CUR=$(crontab -l 2>/dev/null)
N=$(printf '%s\n' "${CUR}" | grep -v '^[[:space:]]*#' | grep -cF "${TRADER_ENSURE}")
if [ "${N}" -eq 0 ]; then
    done_ "2. no active paper trader ensure line (already halted)"
else
    say "2. the crontab edit (dry run): prefix #HALT_${TAG}# on ${N} line(s):"
    printf '%s\n' "${CUR}" | grep -v '^[[:space:]]*#' | grep -F "${TRADER_ENSURE}" | sed 's/^/    + /'
    if [ ${DRY_RUN} -eq 1 ]; then
        say "DRY RUN - would install the edit"
    else
        done_ "2. crontab backed up: $(steps_backup_crontab)"
        if printf '%s\n' "${CUR}" | awk -v p="#HALT_${TAG}# " -v m="${TRADER_ENSURE}" \
                '!/^[ \t]*#/ && index($0, m) { print p $0; next } { print }' | steps_install_crontab "${N}"; then
            done_ "2. halted ${N} line(s) with #HALT_${TAG}#"
        else
            fail "2. the crontab edit was not installed"
        fi
        LEFT=$(crontab -l 2>/dev/null | grep -v '^[[:space:]]*#' | grep -cF "${TRADER_ENSURE}")
        [ "${LEFT}" -eq 0 ] || fail "2. ${LEFT} paper trader ensure line(s) still active"
    fi
fi
if [ ${STEP_FAILS} -gt 0 ]; then
    fail "3. not stopping the paper trader manager: the crontab would start it again"
    steps_write_summary; exit 1
fi

# 3. drain + stop
if "${TRADER_MANAGER}" --mode paper status > /dev/null 2>&1; then
    act "${TRADER_MANAGER}" --mode paper drain
    act "${TRADER_MANAGER}" --mode paper stop --wait "${WAIT}"
    if [ ${DRY_RUN} -eq 0 ]; then
        "${TRADER_MANAGER}" --mode paper status > /dev/null 2>&1 && fail "3. the paper trader manager still runs" \
            || done_ "3. paper trader manager drained and stopped"
    fi
else
    done_ "3. no paper trader manager running"
fi

# 4. dev cores: record the ones that are ON, then stop them
LIST=
if [ "${CORES}" != "none" ]; then
    LIST=$([ "${CORES}" == "all" ] && steps_dev_cores || echo "${CORES//,/ }")
fi
ON=()
for c in ${LIST}; do
    [[ "${c}" =~ ^[A-Za-z0-9_]+$ ]] && [ ! -e "${OSA_DATA}/cores/${c}/var/managers.off" ] && ON+=("${c}")
done
if [ -f "${HALT_RECORD}" ] && [ "$(steps_record_read tag)" == "${TAG}" ] && [ -z "$(steps_record_read resumed)" ]; then
    # a second halt (idempotent): the cores are off now, the first run's record says which were on
    done_ "4. halt record for tag ${TAG} kept (from $(steps_record_read time)): cores ON then: $(steps_record_read cores | tr '\n' ' ')"
elif [ ${DRY_RUN} -eq 1 ]; then
    say "DRY RUN - would record the cores ON now in ${HALT_RECORD}: ${ON[*]:-none}"
else
    steps_record_write "${TAG}" "${ON[@]}" && done_ "4. halt record ${HALT_RECORD}: tag ${TAG}, cores ON: ${ON[*]:-none}" \
        || fail "4. could not write the halt record ${HALT_RECORD}"
fi
if [ "${CORES}" != "none" ]; then
    [ -n "${LIST}" ] || done_ "4. no dev cores"
    for c in ${LIST}; do
        [[ "${c}" =~ ^[A-Za-z0-9_]+$ ]] || { fail "4. bad core name ${c}"; continue; }
        if act "${CORE_TOOL}" managers stop "${c}"; then
            [ ${DRY_RUN} -eq 1 ] || { [ -f "${OSA_DATA}/cores/${c}/var/managers.off" ] && done_ "4. core ${c}: stopped, managers.off" \
                || fail "4. core ${c}: no managers.off after the stop"; }
        else
            fail "4. core ${c}: managers stop failed"
        fi
    done
fi

steps_write_summary
[ ${STEP_FAILS} -eq 0 ]
