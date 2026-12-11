#!/bin/bash
#
# preflight - read-only checks before a trading switch, as a PASS / WARN / FAIL / INFO table.
# STEP_ABOUT=read-only: main == the git server's main, C++ managers, osa_ctl check, HALT count, paper settings, live switches, load
# STEP_LATE_OK=0
# STEP_TIMEOUT=600
#
#   preflight.sh [--dry-run] [--remote REMOTE] [--expect-halt N] [--expect KEY=VALUE]... [--managers "a b"] [--no-ctl]
#     --expect-halt N   the #HALT_ line count the crontab should have (default: shown as INFO)
#     --expect K=V      a paper trade setting that must have this value (V parsed as JSON, else a string)
#     --managers        the manager switch files that must say cpp (default: osa_sip_manager
#                       osa_sip_trader_manager_paper osa_news_manager)
#     --no-ctl          skip osa_ctl.sh check (the paper settings rows still use osa_ctl.sh settings-check)
# Rows: the checkout is on main and equals <remote>/main (git ls-remote), each manager switch file says cpp and no
# $OSAvar/osa_manager/*.fallback marker, osa_ctl.sh check, the HALT count, trade_settings_paper.json parses and has
# only catalog keys (osa_ctl.sh settings-check; and the --expect values), no live switch on (trading/live_switches.json), the 1-min load under 12, the scheduled steps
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
REPO=${OSA_STEPS_GIT_REPO:-${OSA_PUBLIC_REPO}}
NFAIL=0
row() {   # row LEVEL CHECK DETAIL
    printf '%-5s %-46s %s\n' "$1" "$2" "$3"
    [ "$1" == "FAIL" ] && NFAIL=$((NFAIL + 1))
    SUMMARY+=("$1 $2${3:+: $3}")
}
echo "=== preflight $(steps_clock '+%F %T') ET on $(hostname -s)"

# git: the server remote is --remote, else $OSA_GIT_REMOTE, else origin, else the checkout's first remote
[ -n "${REMOTE}" ] || REMOTE=$(steps_git_remote "${REPO}")
BR=$(git -C "${REPO}" rev-parse --abbrev-ref HEAD 2>/dev/null)
HEAD=$(git -C "${REPO}" rev-parse HEAD 2>/dev/null)
REM=$(timeout 30 git -C "${REPO}" ls-remote "${REMOTE}" refs/heads/main 2>/dev/null | cut -f1)
[ "${BR}" == "main" ] && row PASS "checkout on branch main" "${REPO}" || row FAIL "checkout on branch main" "on ${BR:-?}"
if [ -z "${REM}" ]; then row WARN "main == ${REMOTE}/main" "cannot reach ${REMOTE} (HEAD ${HEAD:0:7})"
elif [ "${REM}" == "${HEAD}" ]; then row PASS "main == ${REMOTE}/main" "${HEAD:0:7}"
else row FAIL "main == ${REMOTE}/main" "HEAD ${HEAD:0:7}, ${REMOTE}/main ${REM:0:7}"; fi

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
printf '%s\n' "${CT}" | grep -v '^[[:space:]]*#' | grep -q 'osa_scheduled_steps.sh run' \
    && row PASS "crontab: scheduled steps runner line" "" || row WARN "crontab: scheduled steps runner line" "not active"

# paper settings
SET=${OSA_DATA}/trading/trade_settings_paper.json
[ -f "${SET}" ] || SET=${OSA_DATA}/trading/trade_settings.json
# osa_ctl.sh settings-check (osa_ctl.py settings_check; osa_prod's preflight runs cpp/bin/osa_ctl settings-check)
# A crash (a traceback, no osa_ctl.sh, a bad OSA_PYTHON) gives no FAIL line: a non-zero exit, a level other than
# PASS / WARN / FAIL / INFO, or no PASS / FAIL line at all is a FAIL row (the settings were not checked)
# (stdout is parsed; stderr only goes into that FAIL row, so a Python warning on stderr is not a row)
SERR=$(mktemp)
OUT=$("${OSA_CTL}" settings-check "${SET}" "${EXPECTS[@]}" 2> "${SERR}"); SRC=$?
[ ${SRC} -ne 0 ] && [ -z "${OUT}" ] && OUT=$(tail -1 "${SERR}" | sed 's/^/ERR\t/')
rm -f "${SERR}"
SNAME="paper settings $(basename "${SET}")"
SGOT=0; SBAD=""
while IFS=$'\t' read -r lvl det; do
    [ -n "${lvl}" ] || continue
    case "${lvl}" in
        PASS|FAIL) SGOT=1; row "${lvl}" "${SNAME}" "${det}" ;;
        WARN|INFO) row "${lvl}" "${SNAME}" "${det}" ;;
        *) [ -z "${SBAD}" ] && SBAD=$(printf '%s %s' "${lvl}" "${det}" | cut -c1-120) ;;
    esac
done <<< "${OUT}"
if [ ${SRC} -ne 0 ] || [ -n "${SBAD}" ] || [ ${SGOT} -eq 0 ]; then
    row FAIL "${SNAME}: settings-check did not run cleanly" "rc ${SRC}${SBAD:+; ${SBAD}}"
fi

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
