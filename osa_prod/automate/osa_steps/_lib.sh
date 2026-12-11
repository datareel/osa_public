#!/bin/bash
#
# Shared helpers of the scheduled steps (automate/osa_steps/*.sh), sourced first by each step. Not a step itself
# (a leading _ keeps it out of the step library). docs/automation/osa_scheduled_steps.md.
#
# The tools a step calls (the tests point them at fakes): OSA_STEPS_TRADER_MANAGER, OSA_STEPS_TRADER,
# OSA_STEPS_CORE_TOOL, OSA_STEPS_OSA_CTL; `crontab` comes from PATH. OSA_STEPS_NOW="YYYY-MM-DD HH:MM[:SS]" stands in
# for the clock (US Eastern).

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

if [ -z "${TZ}" ]; then
    export TZ="America/New_York"
fi
if [ -z "${OSA_REPO}" ]; then
    export OSA_REPO=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
fi
source ${OSA_REPO}/bash/env/set_vars.sh > /dev/null
export OSA_DATA=${OSAdata}

TRADER_MANAGER=${OSA_STEPS_TRADER_MANAGER:-${OSA_REPO}/automate/osa_trader_manager.sh}
TRADER=${OSA_STEPS_TRADER:-${OSA_REPO}/automate/osa_trader.sh}
CORE_TOOL=${OSA_STEPS_CORE_TOOL:-${OSA_REPO}/automate/osa_core.sh}       # osa_prod's C++ osa_core (managers stop|start)
OSA_CTL=${OSA_STEPS_OSA_CTL:-${OSA_REPO}/automate/osa_ctl.sh}
STEPS_DIR=${OSA_STEPS_DIR:-${OSAetc}/osa_steps}
STEP_NAME=${OSA_STEP_NAME:-$(basename "$0" .sh)}
NO_SWITCH_WINDOWS="0350-0415 0925-0935 1550-1605 1945-2005"   # 19:45: the 19:50 flatten (11/13)
HALT_RE_ALL='#HALT_[A-Za-z0-9_]+# '
TRADER_ENSURE='osa_trader_manager.sh --mode paper ensure'
DRY_RUN=0
STEP_FAILS=0
# steps_git_remote REPO -> the name of the git server's remote in REPO: "git-server" (the production git server,
# personal 12/02), else the older names "git-server-old" / "aws" (the same server), else "origin"
steps_git_remote() {
    local r
    for r in git-server git-server-old aws origin; do
        git -C "$1" remote get-url "${r}" > /dev/null 2>&1 && { echo "${r}"; return 0; }
    done
    echo git-server
}
SUMMARY=()

say()  { echo "$(steps_clock '+%F %T') ${STEP_NAME}: $*"; }
fail() { say "FAIL - $*"; STEP_FAILS=$((STEP_FAILS + 1)); SUMMARY+=("FAIL $*"); }
done_() { say "ok   - $*"; SUMMARY+=("ok   $*"); }

steps_clock() {   # steps_clock FORMAT
    if [ -n "${OSA_STEPS_NOW}" ]; then date -d "${OSA_STEPS_NOW}" "$1"; else date "$1"; fi
}

# The no-switch window the clock is in (HHMM-HHMM), or nothing: no trading switch at the opens, closes, flattens
steps_no_switch_window() {
    local now w wins
    now=$(steps_clock +%H%M)
    # the day's windows from cpp/bin/osa_calendar (they move with an early close; review round 3), else the fixed ones
    wins=$("${OSA_REPO:-$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)}/cpp/bin/osa_calendar" no-switch "$(steps_clock +%F)" 2>/dev/null)
    [ -n "${wins}" ] || wins=${NO_SWITCH_WINDOWS}
    for w in ${wins}; do
        if [[ ! "${now}" < "${w%-*}" ]] && [[ "${now}" < "${w#*-}" ]]; then
            echo "${w:0:2}:${w:2:2}-${w:5:2}:${w:7:2}"
            return 0
        fi
    done
    return 1
}

# The guards every switching step (resume_paper, halt_paper) runs first. Exit 2 = refused.
steps_switch_guards() {
    local w
    if w=$(steps_no_switch_window); then
        say "REFUSED - $(steps_clock +%H:%M) ET is inside the no-switch window ${w} ET (no trading switch at the opens, closes and flattens)"
        exit 2
    fi
    if [ -f "${OSAvar}/osa_update/paused" ] || crontab -l 2>/dev/null | grep -q '^#OSA_PAUSED# '; then
        say "REFUSED - osa_update.sh has cron paused (an update is in progress): finish it first (osa_update.sh status)"
        exit 2
    fi
    if [ ${DRY_RUN} -eq 0 ]; then
        local gate=${DRTRADE_GATE:-${OSA_REPO}/automate/drtrade_node_gate.sh}
        # a DRCM node without its gate script fails closed (as the managers' gate 'auto')
        if [ ! -x "${gate}" ] && [ -e "${OSA_DRCM_CLUSTER_INFO:-/etc/drcm/my_cluster_conf/my_cluster_info.sh}" ]; then
            say "REFUSED - this is a DRCM node and the node gate ${gate} is missing (fails closed)"
            exit 2
        fi
        if [ -x "${gate}" ] && ! timeout 30 "${gate}" "osa_steps/${STEP_NAME}" < /dev/null > /dev/null 2>&1; then
            say "REFUSED - the DRCM node gate refuses this node (${gate}): it is not the active node"
            exit 2
        fi
    fi
}

# Runs a command, or only shows it with --dry-run
act() {
    if [ ${DRY_RUN} -eq 1 ]; then
        say "DRY RUN - would run: $*"
        return 0
    fi
    say "run: $*"
    "$@"
}

steps_backup_crontab() {   # -> the backup's path on stdout
    local f
    mkdir -p "${STEPS_DIR}/backups" && chmod 700 "${STEPS_DIR}/backups"
    f=${STEPS_DIR}/backups/crontab.${STEP_NAME}.$(steps_clock +%Y%m%d_%H%M%S)${OSA_STEP_ID:+.step${OSA_STEP_ID}}
    crontab -l > "${f}" 2>/dev/null
    chmod 600 "${f}"
    echo "${f}"
}

steps_halt_re() {   # steps_halt_re TAG|all
    if [ -z "$1" ] || [ "$1" == "all" ]; then echo "^${HALT_RE_ALL}"; else echo "^#HALT_$1# "; fi
}

# Installs a new crontab (stdin) only when it differs from the current one in exactly the lines the caller
# expects: $1 = how many lines may change. Every changed line must be an osa_prod / osa_public job line on one side and
# the same line with only a "#HALT_<tag># " prefix added / removed on the other. Then it re-reads and compares.
steps_install_crontab() {
    local want=$1 new cur changed bad
    new=$(cat)
    cur=$(crontab -l 2>/dev/null)
    if [ "$(printf '%s\n' "${cur}" | wc -l)" != "$(printf '%s\n' "${new}" | wc -l)" ]; then
        say "ERROR - the edited crontab has a different number of lines: not installed"; return 1
    fi
    changed=$(paste -d '\n' <(printf '%s\n' "${cur}") <(printf '%s\n' "${new}") | awk -v re="^${HALT_RE_ALL}" '
        NR % 2 == 1 { a = $0; next }
        a != $0 { n++
                  x = a; y = $0; sub(re, "", x); sub(re, "", y)
                  if (x != y || x ~ /^[ \t]*#/ || (index(x, "osa_prod/") == 0 && index(x, "osa_public/") == 0)) bad++ }
        END { print n + 0, bad + 0 }')
    set -- ${want} ${changed}
    if [ "$3" != "0" ] || [ "$2" != "$1" ]; then
        say "ERROR - the crontab edit would change $2 line(s) ($3 not a plain #HALT_ prefix on an osa_prod / osa_public job line); expected $1: not installed"
        return 1
    fi
    printf '%s\n' "${new}" | crontab - || { say "ERROR - crontab install failed"; return 1; }
    if [ "$(crontab -l 2>/dev/null)" != "${new}" ]; then
        say "ERROR - the installed crontab is not the edited one (restore from the backup)"; return 1
    fi
}

# Reads the paper flat check (osa_sip_trader.sh check --mode paper, read-only). Sets FLAT_POS, FLAT_ORD, FLAT_KILL.
steps_flat_check() {
    local out
    out=$("${TRADER}" check --mode paper 2>&1)
    FLAT_RC=$?
    printf '%s\n' "${out}" | sed 's/^/    check: /'
    FLAT_POS=$(printf '%s\n' "${out}" | sed -n 's/.*, \([0-9][0-9]*\) positions, kill switch.*/\1/p' | head -1)
    FLAT_ORD=$(printf '%s\n' "${out}" | sed -n 's/.*open orders at [A-Za-z]*: \([0-9][0-9]*\).*/\1/p' | head -1)
    FLAT_KILL=$(printf '%s\n' "${out}" | sed -n 's/.*kill switch \(.*\)$/\1/p' | head -1)
}

steps_write_summary() {
    local line
    echo "=== SUMMARY ${STEP_NAME} $(steps_clock '+%F %T') ET: $([ ${STEP_FAILS} -eq 0 ] && echo OK || echo "${STEP_FAILS} FAILED")"
    for line in "${SUMMARY[@]}"; do echo "    ${line}"; done
    if [ -n "${OSA_STEP_RESULTS}" ] && [ -n "${OSA_STEP_ID}" ]; then
        { echo "${STEP_NAME} $(steps_clock '+%F %T') ET: $([ ${STEP_FAILS} -eq 0 ] && echo OK || echo "${STEP_FAILS} FAILED")"
          for line in "${SUMMARY[@]}"; do echo "  ${line}"; done; } > "${OSA_STEP_RESULTS}/${OSA_STEP_ID}.summary.txt"
    fi
}

# The dev cores (a list, all = every one of the registry / every one with a managers.off, none)
steps_dev_cores() {
    "${CORE_TOOL}" devcores 2>/dev/null
}

# The halt record ($OSAetc/osa_steps/halt_record.json): the dev cores that were ON (no managers.off) when halt_paper
# ran, so resume_paper turns back on exactly those and nothing more (a core kept off on purpose stays off).
HALT_RECORD=${STEPS_DIR}/halt_record.json

steps_record_read() {   # steps_record_read FIELD -> the field (cores: one a line), nothing when no record
    [ -f "${HALT_RECORD}" ] || return 1
    jq -r --arg k "$1" '.[$k] | if type == "array" then .[] | tostring elif . == null then empty else tostring end' "${HALT_RECORD}"
}

steps_record_write() {   # steps_record_write TAG CORE... (an older record is kept in backups/)
    local tag=$1; shift
    mkdir -p "${STEPS_DIR}/backups"
    [ -f "${HALT_RECORD}" ] && cp -p "${HALT_RECORD}" "${STEPS_DIR}/backups/halt_record.$(steps_clock +%Y%m%d_%H%M%S).json"
    jq -n --indent 1 --arg tag "${tag}" --arg time "$(steps_clock '+%F %T')" --arg host "$(hostname -s)" --arg step "${OSA_STEP_ID}" \
        --args '{tag: $tag, time: $time, host: $host, step_id: (if $step == "" then null else $step end), cores: $ARGS.positional,
                 about: "the dev cores that were ON when halt_paper ran; resume_paper (no --cores) turns on exactly these"}' "$@" \
        > "${HALT_RECORD}.tmp" && mv -f "${HALT_RECORD}.tmp" "${HALT_RECORD}"
}

steps_record_mark_resumed() {
    jq --indent 1 --arg when "$(steps_clock '+%F %T')" --arg step "${OSA_STEP_ID}" \
        '.resumed = $when | .resumed_step_id = (if $step == "" then null else $step end)' "${HALT_RECORD}" > "${HALT_RECORD}.tmp" \
        && mv -f "${HALT_RECORD}.tmp" "${HALT_RECORD}"
}
