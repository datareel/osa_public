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
if [ -z "${OSA_PUBLIC_REPO}" ]; then
    export OSA_PUBLIC_REPO=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
fi
if [ ! -f ${OSA_PUBLIC_REPO}/bash/env/set_vars.sh ]; then
    echo "ERROR - Missing ENV cfg file: ${OSA_PUBLIC_REPO}/bash/env/set_vars.sh"
    exit 1
fi
source ${OSA_PUBLIC_REPO}/bash/env/set_vars.sh > /dev/null
export OSA_DATA=${OSAdata}

TRADER_MANAGER=${OSA_STEPS_TRADER_MANAGER:-${OSA_PUBLIC_REPO}/automate/osa_trader_manager.sh}
TRADER=${OSA_STEPS_TRADER:-${OSA_PUBLIC_REPO}/automate/osa_trader.sh}
CORE_TOOL=${OSA_STEPS_CORE_TOOL:-${OSA_PUBLIC_REPO}/automate/osa_core.sh}
OSA_CTL=${OSA_STEPS_OSA_CTL:-${OSA_PUBLIC_REPO}/automate/osa_ctl.sh}
STEPS_DIR=${OSA_STEPS_DIR:-${OSAetc}/osa_steps}
CORES_HOME=${OSA_DEV_DATA:-${HOME}/osa_public_data}/cores     # DEV's cores (12/04/2026; the main root's are production's)
STEP_NAME=${OSA_STEP_NAME:-$(basename "$0" .sh)}
NO_SWITCH_WINDOWS="0350-0415 0925-0935 1550-1605 1945-2005"   # 19:45: the 19:50 flatten (11/13)
HALT_RE_ALL='#HALT_[A-Za-z0-9_]+# '
TRADER_ENSURE='osa_trader_manager.sh --mode paper ensure'
# the same line as an ERE: osa_public's own line only (since 11/21 osa_prod's line has the same script name, and the
# crontab guard never edits a line without osa_public/); the old name osa_sip_trader_manager.sh (a shim) still counts
TRADER_ENSURE_RE='osa_public/automate/osa_(sip_)?trader_manager[.]sh --mode paper ensure'
DRY_RUN=0
STEP_FAILS=0
# steps_git_remote REPO -> the name of the git server's remote in REPO: $OSA_GIT_REMOTE when set, else "origin",
# else the checkout's first remote, else "origin"
steps_git_remote() {
    [ -n "${OSA_GIT_REMOTE:-}" ] && { echo "${OSA_GIT_REMOTE}"; return 0; }
    git -C "$1" remote get-url origin > /dev/null 2>&1 && { echo origin; return 0; }
    local r
    r=$(git -C "$1" remote 2>/dev/null | head -n 1)
    echo "${r:-origin}"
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
    # the day's windows (they move with an early close: market_calendar.no_switch_windows through
    # osa_early_close.sh no-switch, the twin of osa_prod's osa_calendar no-switch), else the fixed ones
    wins=$("${OSA_STEPS_CALENDAR:-${OSA_PUBLIC_REPO}/automate/osa_early_close.sh}" no-switch "$(steps_clock +%F)" 2>/dev/null)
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
        local gate=${DRTRADE_GATE:-${OSA_PUBLIC_REPO}/automate/drtrade_node_gate.sh}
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
# expects: $1 = how many lines may change. Every changed line must be an osa_public job line (it names osa_public/:
# DEV never edits an osa_prod line) on one side and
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
                  if (x != y || x ~ /^[ \t]*#/ || index(x, "osa_public/") == 0) bad++ }
        END { print n + 0, bad + 0 }')
    set -- ${want} ${changed}
    if [ "$3" != "0" ] || [ "$2" != "$1" ]; then
        say "ERROR - the crontab edit would change $2 line(s) ($3 not a plain #HALT_ prefix on an osa_public job line); expected $1: not installed"
        return 1
    fi
    printf '%s\n' "${new}" | crontab - || { say "ERROR - crontab install failed"; return 1; }
    if [ "$(crontab -l 2>/dev/null)" != "${new}" ]; then
        say "ERROR - the installed crontab is not the edited one (restore from the backup)"; return 1
    fi
}

# Reads the paper flat check (osa_trader.sh check --mode paper, read-only). Sets FLAT_POS, FLAT_ORD, FLAT_KILL.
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
    python3 - "${HALT_RECORD}" "$1" <<'PY'
import json, sys
r = json.load(open(sys.argv[1]))
v = r.get(sys.argv[2])
if isinstance(v, list):
    print('\n'.join(str(x) for x in v))
elif v is not None:
    print(v)
PY
}

steps_record_write() {   # steps_record_write TAG CORE... (an older record is kept in backups/)
    local tag=$1; shift
    mkdir -p "${STEPS_DIR}/backups"
    [ -f "${HALT_RECORD}" ] && cp -p "${HALT_RECORD}" "${STEPS_DIR}/backups/halt_record.$(steps_clock +%Y%m%d_%H%M%S).json"
    python3 - "${HALT_RECORD}" "${tag}" "$(steps_clock '+%F %T')" "$(hostname -s)" "${OSA_STEP_ID}" "$@" <<'PY'
import json, os, sys
path, tag, when, host, step = sys.argv[1:6]
rec = {'tag': tag, 'time': when, 'host': host, 'step_id': step or None, 'cores': sys.argv[6:],
       'about': 'the dev cores that were ON when halt_paper ran; resume_paper (no --cores) turns on exactly these'}
tmp = path + '.tmp'
json.dump(rec, open(tmp, 'w'), indent=1)
os.replace(tmp, path)
PY
}

steps_record_mark_resumed() {
    python3 - "${HALT_RECORD}" "$(steps_clock '+%F %T')" "${OSA_STEP_ID}" <<'PY'
import json, os, sys
path, when, step = sys.argv[1:4]
r = json.load(open(path))
r['resumed'] = when
r['resumed_step_id'] = step or None
json.dump(r, open(path + '.tmp', 'w'), indent=1)
os.replace(path + '.tmp', path)
PY
}
