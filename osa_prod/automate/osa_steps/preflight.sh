#!/bin/bash
# preflight - read-only checks before a trading switch, as a PASS / WARN / FAIL / INFO table.
# STEP_ABOUT=read-only: master == git-server master, C++ managers, osa_ctl check, HALT count, paper settings, live switches, load
# STEP_LATE_OK=0
# STEP_TIMEOUT=600
#
#   preflight.sh [--dry-run] [--remote git-server] [--expect-halt N] [--expect KEY=VALUE]... [--managers "a b"] [--no-ctl]
#     --expect-halt N   the #HALT_ line count the crontab should have (default: shown as INFO)
#     --expect K=V      a paper trade setting that must have this value (V parsed as JSON, else a string)
#     --managers        the manager switch files that must say cpp (default: osa_sip_manager
#                       osa_sip_trader_manager_paper osa_news_manager)
#     --no-ctl          skip osa_ctl.sh check
# Rows: the osa_prod checkout is on master (local main tracking it is fine) and equals <remote>/master (git ls-remote), each manager switch file says cpp and no
# $OSAvar/osa_manager/*.fallback marker, osa_ctl.sh check, the HALT count, trade_settings_paper.json parses and has
# only catalog keys (osa_ctl settings-check; and the --expect values), no live switch on (trading/live_switches.json), the 1-min load under 12, the scheduled steps
# cron line. Never writes, signals or calls a broker. --dry-run is the same (it is read-only).
# Exit 0 no FAIL, 1 a FAIL, 64 bad options.

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

source "$(dirname "$0")/_lib.sh"
REMOTE=
EXPECT_HALT=
EXPECTS=()
MANAGERS="osa_sip_manager osa_sip_trader_manager_paper osa_news_manager"
CTL=1
while [ $# -gt 0 ]; do
    case "$1" in
        --dry-run) DRY_RUN=1; shift ;;
        --remote) REMOTE=$2; shift 2 ;;
        --expect-halt) EXPECT_HALT=$2; shift 2 ;;
        --expect) EXPECTS+=("$2"); shift 2 ;;
        --managers) MANAGERS=$2; shift 2 ;;
        --no-ctl) CTL=0; shift ;;
        -h|--help) sed -n '2,/^# Exit 0/s/^# \{0,1\}//p' "$0"; exit 0 ;;
        *) echo "unknown option $1"; exit 64 ;;
    esac
done
REPO=${OSA_STEPS_GIT_REPO:-${OSA_REPO}}
NFAIL=0
row() {   # row LEVEL CHECK DETAIL
    printf '%-5s %-46s %s\n' "$1" "$2" "$3"
    [ "$1" == "FAIL" ] && NFAIL=$((NFAIL + 1))
    SUMMARY+=("$1 $2${3:+: $3}")
}
echo "=== preflight $(steps_clock '+%F %T') ET on $(hostname -s)"

# git: the server remote is git-server (git-server-old / aws before the 12/02 rename; --remote aws still works where it exists)
[ -n "${REMOTE}" ] || REMOTE=$(steps_git_remote "${REPO}")
BR=$(git -C "${REPO}" rev-parse --abbrev-ref HEAD 2>/dev/null)
UP=$(git -C "${REPO}" rev-parse --abbrev-ref --symbolic-full-name @{u} 2>/dev/null)
HEAD=$(git -C "${REPO}" rev-parse HEAD 2>/dev/null)
REM=$(timeout 30 git -C "${REPO}" ls-remote "${REMOTE}" refs/heads/master 2>/dev/null | cut -f1)
if [ "${BR}" == "master" ] || [ "${UP}" == "${REMOTE}/master" ]; then row PASS "checkout on master" "${REPO} (${BR})"
else row FAIL "checkout on master" "on ${BR:-?}${UP:+ tracking ${UP}}"; fi
if [ -z "${REM}" ]; then row WARN "HEAD == ${REMOTE}/master" "cannot reach ${REMOTE} (HEAD ${HEAD:0:7})"
elif [ "${REM}" == "${HEAD}" ]; then row PASS "HEAD == ${REMOTE}/master" "${HEAD:0:7}"
else row FAIL "HEAD == ${REMOTE}/master" "HEAD ${HEAD:0:7}, ${REMOTE}/master ${REM:0:7}"; fi

# managers
for m in ${MANAGERS}; do
    w=$(awk 'NR == 1 { print $1 }' "${OSAetc}/osa_manager/${m}" 2>/dev/null)
    [ "${w}" == "cpp" ] && row PASS "manager ${m}: C++" "" || row FAIL "manager ${m}: C++" "switch file says ${w:-nothing (Python)}"
done
FB=$(ls -1 "${OSAvar}"/osa_manager/*.fallback 2>/dev/null | xargs -r -n1 basename | tr '\n' ' ')
[ -z "${FB}" ] && row PASS "no C++ manager .fallback marker" "" || row FAIL "no C++ manager .fallback marker" "${FB}"

# osa_ctl check
if [ ${CTL} -eq 1 ]; then
    OUT=$("${OSA_CTL}" check 2>&1); RC=$?
    NF=$(printf '%s\n' "${OUT}" | grep -c '^FAIL'); NW=$(printf '%s\n' "${OUT}" | grep -c '^WARN')
    if [ ${RC} -eq 0 ]; then row PASS "osa_ctl.sh check" "$(printf '%s\n' "${OUT}" | tail -1)"
    elif [ "${NF}" -gt 0 ]; then row FAIL "osa_ctl.sh check" "${NF} FAIL: $(printf '%s\n' "${OUT}" | grep '^FAIL' | head -3 | sed 's/^FAIL *//' | tr '\n' ';')"
    elif [ "${NW}" -gt 0 ]; then row WARN "osa_ctl.sh check" "${NW} WARN: $(printf '%s\n' "${OUT}" | grep '^WARN' | head -3 | sed 's/^WARN *//' | tr '\n' ';')"
    else row FAIL "osa_ctl.sh check" "rc ${RC}"; fi
fi

# crontab
CT=$(crontab -l 2>/dev/null)
NH=$(printf '%s\n' "${CT}" | grep -cE "^${HALT_RE_ALL}")
if [ -z "${EXPECT_HALT}" ]; then row INFO "crontab #HALT_ lines: ${NH}" ""
elif [ "${NH}" == "${EXPECT_HALT}" ]; then row PASS "crontab #HALT_ lines: ${NH}" "expected ${EXPECT_HALT}"
else row FAIL "crontab #HALT_ lines: ${NH}" "expected ${EXPECT_HALT}"; fi
NP=$(printf '%s\n' "${CT}" | grep -c '^#OSA_PAUSED')
[ "${NP}" -eq 0 ] && row PASS "crontab: no #OSA_PAUSED line" "" || row FAIL "crontab: no #OSA_PAUSED line" "${NP} paused"
# 12/04/2026: or the production SIP manager runs it (its state.json "supervised", cpp/osa_managers/supervised_jobs.h)
if printf '%s\n' "${CT}" | grep -v '^[[:space:]]*#' | grep -q 'osa_scheduled_steps.sh run'; then
    row PASS "crontab: scheduled steps runner line" ""
elif _st="${OSAvar:-${OSA_DATA}/var}/osa_sip_manager/state.json" && \
     grep -q '"osa_scheduled_steps.sh run"' "${_st}" 2> /dev/null && [ -n "$(find "${_st}" -mmin -5 2> /dev/null)" ]; then
    # review 12/10 F6: only a state file written in the last 5 minutes (a stopped manager leaves an old one behind)
    row PASS "scheduled steps runner: run by the SIP manager" ""
else
    row WARN "crontab: scheduled steps runner line" "not active (and the SIP manager does not run it)"
fi

# paper settings
SET=${OSA_DATA}/trading/trade_settings_paper.json
[ -f "${SET}" ] || SET=${OSA_DATA}/trading/trade_settings.json
OUT=$("${OSA_STEPS_CTL_BIN:-${OSA_REPO}/cpp/bin/osa_ctl}" settings-check "${SET}" "${EXPECTS[@]}" 2>&1)
while IFS=$'\t' read -r lvl det; do
    [ -n "${lvl}" ] && row "${lvl}" "paper settings $(basename "${SET}")" "${det}"
done <<< "${OUT}"

# live switches (12/10/2026: the runtime switch per broker, trading/live_switches.json; "on" = live orders armed)
LON=$(jq -r '[(.switches // {}) | to_entries[] | select((.value.live? // "off") == "on") | .key] | join(" ")' \
      "${OSA_DATA}/trading/live_switches.json" 2> /dev/null)
[ -z "${LON}" ] && row PASS "no live switch on" "" || row FAIL "no live switch on" "live orders on for ${LON}"

# load
L1=$(cut -d' ' -f1 ${OSA_STEPS_LOADAVG:-/proc/loadavg})
awk -v l="${L1}" 'BEGIN { exit !(l < 12) }' && row PASS "1-min load ${L1} under 12" "" || row FAIL "1-min load ${L1} under 12" "heavy steps wait"

echo "=== preflight: ${NFAIL} FAIL"
STEP_FAILS=${NFAIL}
steps_write_summary > /dev/null
[ ${NFAIL} -eq 0 ]
