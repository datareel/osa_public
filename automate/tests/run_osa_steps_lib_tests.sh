#!/bin/bash
# automate/osa_steps/_lib.sh rules ported from osa_prod (11/20), fully offline: a scratch OSAdata, a fake crontab
# (a file, through a fake `crontab` on PATH), fake trader / trader manager / core tools, a fake clock (OSA_STEPS_NOW).
#   1. the guarded crontab edit changes osa_public/ job lines only (it used to want open_stock/ lines, so a halt on
#      an osa_public crontab halted nothing); an osa_prod line is never edited by DEV
#   2. halt_paper really halts the osa_public paper trader ensure lines, resume_paper puts them back
#   3. the no-switch windows move with an early close (osa_early_close.sh no-switch, market_calendar.py)
#   4. a DRCM node without its gate script refuses (fails closed); the step runner does the same
#   5. DEV jobs ask osa_proc in osa_data_gate; 6. osa_patterns.sh asks the data flags as osa_prod's does
# No real crontab, process, broker or ~/osa_data is touched.

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

HERE=$(cd "$(dirname "$0")" && pwd)
REPO=$(cd "${HERE}/../.." && pwd)
pass=0; fail=0
W=$(mktemp -d); trap 'rm -rf ${W}' EXIT
ok()  { echo "ok   $1"; pass=$((pass+1)); }
bad() { echo "FAIL $1"; fail=$((fail+1)); }
check() { if eval "$2"; then ok "$1"; else bad "$1"; fi; }

for v in OSAdata OSA_DATA OSAvar OSAetc OSAlogs OSAproc OSA_CORE OSA_STEPS_DIR OSA_STEPS_VAR OSA_STEPS_NOW OSA_STEP_ID \
         OSA_STEP_RESULTS DRTRADE_GATE CFGFILE OSA_DRCM_CLUSTER_INFO OSA_STEPS_CALENDAR; do unset ${v}; done
export OSA_PUBLIC_REPO=${REPO}
export OSAdata=${W}/data OSA_DATA=${W}/data
export OSAvar=${W}/data/var OSAetc=${W}/data/etc OSAlogs=${W}/data/logs
mkdir -p ${W}/bin ${W}/state ${OSAvar} ${OSAetc} ${OSAlogs} ${OSAetc}/osa_sip_manager
echo '{"early_closes": {"2026-11-27": "13:00"}}' > ${OSAetc}/osa_sip_manager/config.json
export FAKE_CT=${W}/crontab CALLS=${W}/calls.log FSTATE=${W}/state
cat > ${W}/bin/crontab <<'EOF'
#!/bin/bash
if [ "$1" == "-l" ]; then [ -f "${FAKE_CT}" ] && cat "${FAKE_CT}" || { echo "no crontab" >&2; exit 1; }
elif [ "$1" == "-" ]; then cat > "${FAKE_CT}.new" && mv "${FAKE_CT}.new" "${FAKE_CT}"
else echo "fake crontab: $*" >&2; exit 1; fi
EOF
cat > ${W}/bin/fake_trader_manager.sh <<'EOF'
#!/bin/bash
mode=$2; action=$3
echo "manager ${mode} ${action} ${*:4}" >> "${CALLS}"
case "${action}" in
    status) [ -f "${FSTATE}/${mode}.running" ] ;;
    ensure|start) touch "${FSTATE}/${mode}.running" ;;
    stop) rm -f "${FSTATE}/${mode}.running" ;;
    drain) exit 0 ;;
esac
EOF
cat > ${W}/bin/fake_trader.sh <<'EOF'
#!/bin/bash
echo "trader $*" >> "${CALLS}"
[ "$1" == "check" ] && { echo "paper: account TEST, settled cash 1000.0, 0 positions, kill switch clear"; echo "  open orders at Webull: 0"; }
exit 0
EOF
cat > ${W}/bin/fake_core.sh <<'EOF'
#!/bin/bash
echo "core $*" >> "${CALLS}"
case "$1" in
    devcores) echo personal ;;
    managers) [ "$2" == "stop" ] && mkdir -p "${OSA_DATA}/cores/$3/var" && date > "${OSA_DATA}/cores/$3/var/managers.off" ;;
esac
exit 0
EOF
printf '#!/bin/bash\nexit 0\n' > ${W}/bin/gate_yes.sh
chmod +x ${W}/bin/*
export PATH=${W}/bin:${PATH}
export OSA_STEPS_TRADER_MANAGER=${W}/bin/fake_trader_manager.sh OSA_STEPS_TRADER=${W}/bin/fake_trader.sh
export OSA_STEPS_CORE_TOOL=${W}/bin/fake_core.sh DRTRADE_GATE=${W}/bin/gate_yes.sh
STEPS_LIB=${REPO}/automate/osa_steps

# a DEV crontab: the osa_public paper trader ensure lines, an osa_prod line with the same text, an OCA line
CRON0=${W}/crontab.orig
cat > ${CRON0} <<'EOF'
# >>> OSA crontab (managed block: keep these marker lines)
CRON_TZ=America/New_York
@reboot    ${DRTRADE_GATE:-~/git/osa_public/automate/drtrade_node_gate.sh} osa_trader_manager.sh || exit 0; ~/git/osa_public/automate/osa_trader_manager.sh --mode paper ensure &> /dev/null
* * * * *  ${DRTRADE_GATE:-~/git/osa_public/automate/drtrade_node_gate.sh} osa_trader_manager.sh || exit 0; ~/git/osa_public/automate/osa_trader_manager.sh --mode paper ensure &> /dev/null
* * * * *  ~/git/osa_public/automate/osa_scheduled_steps.sh run &> /dev/null
# <<< OSA crontab
* * * * *  ~/git/osa_prod/automate/osa_trader_manager.sh --mode paper ensure &> /dev/null
*/5 * * * * ~/git/open_crypto/automate/oca_run.sh &> /dev/null
EOF

echo "--- 1. the guarded crontab edit: osa_public lines only"
lib() { bash -c "source ${STEPS_LIB}/_lib.sh; $1"; }
cp ${CRON0} ${FAKE_CT}
out=$(sed 's|^\* \* \* \* \*  \(.*osa_public/automate/osa_scheduled_steps.sh\)|#HALT_T# * * * * *  \1|' ${CRON0} | \
      OSA_STEP_NAME=t bash -c "source ${STEPS_LIB}/_lib.sh; steps_install_crontab 1" 2>&1); rc=$?
check "an osa_public line gets its #HALT_ prefix" '[ ${rc} -eq 0 ] && [ $(grep -c "^#HALT_T# " ${FAKE_CT}) -eq 1 ]'
cp ${CRON0} ${FAKE_CT}
out=$(sed 's|^\(\* \* \* \* \*  ~/git/osa_prod/.*\)$|#HALT_T# \1|' ${CRON0} | \
      OSA_STEP_NAME=t bash -c "source ${STEPS_LIB}/_lib.sh; steps_install_crontab 1" 2>&1); rc=$?
check "an osa_prod line is refused (DEV never edits PROD's lines), crontab unchanged" \
    '[ ${rc} -ne 0 ] && grep -q "not a plain #HALT_ prefix on an osa_public job line" <<< "${out}" && cmp -s ${FAKE_CT} ${CRON0}'
out=$(sed 's|^\(\*/5 .*open_crypto.*\)$|#HALT_T# \1|' ${CRON0} | \
      OSA_STEP_NAME=t bash -c "source ${STEPS_LIB}/_lib.sh; steps_install_crontab 1" 2>&1); rc=$?
check "an OCA line is refused" '[ ${rc} -ne 0 ] && cmp -s ${FAKE_CT} ${CRON0}'

echo "--- 2. halt_paper halts, resume_paper restores"
cp ${CRON0} ${FAKE_CT}
out=$(OSA_STEPS_NOW="2026-11-30 21:00" bash ${STEPS_LIB}/halt_paper.sh --tag 1130 --cores none 2>&1); rc=$?
check "halt_paper: exit 0, both osa_public paper ensure lines halted" \
    '[ ${rc} -eq 0 ] && [ $(grep -c "^#HALT_1130# .*osa_public/automate/osa_trader_manager.sh --mode paper ensure" ${FAKE_CT}) -eq 2 ]'
check "  the osa_prod and OCA lines untouched, nothing else changed" \
    'grep -q "^\* \* \* \* \*  ~/git/osa_prod/automate/osa_trader_manager.sh" ${FAKE_CT} && [ "$(sed "s/^#HALT_1130# //" ${FAKE_CT})" = "$(cat ${CRON0})" ]'
check "  no active osa_public paper ensure line left" '! grep -v "^[[:space:]]*#" ${FAKE_CT} | grep -q "osa_public/automate/osa_trader_manager.sh --mode paper ensure"'
out=$(OSA_STEPS_NOW="2026-11-30 21:05" bash ${STEPS_LIB}/resume_paper.sh --tag 1130 --cores none 2>&1); rc=$?
check "resume_paper: exit 0, the crontab is the original again" '[ ${rc} -eq 0 ] && cmp -s ${FAKE_CT} ${CRON0}'
# a crontab that still has the old wrapper name (osa_sip_trader_manager.sh, a shim since 11/21): halted the same way;
# osa_prod's line (the same script name as DEV's new one) is never counted
sed 's|osa_public/automate/osa_trader_manager.sh|osa_public/automate/osa_sip_trader_manager.sh|' ${CRON0} > ${W}/crontab.old
cp ${W}/crontab.old ${FAKE_CT}
out=$(OSA_STEPS_NOW="2026-11-30 21:00" bash ${STEPS_LIB}/halt_paper.sh --tag 1130 --cores none 2>&1); rc=$?
check "halt_paper on old-name lines: exit 0, both halted, osa_prod's line untouched" \
    '[ ${rc} -eq 0 ] && [ $(grep -c "^#HALT_1130# .*osa_public/automate/osa_sip_trader_manager.sh --mode paper ensure" ${FAKE_CT}) -eq 2 ] && grep -q "^\* \* \* \* \*  ~/git/osa_prod/automate/osa_trader_manager.sh" ${FAKE_CT}'
out=$(OSA_STEPS_NOW="2026-11-30 21:05" bash ${STEPS_LIB}/resume_paper.sh --tag 1130 --cores none 2>&1); rc=$?
check "  resume_paper restores the old-name lines" '[ ${rc} -eq 0 ] && cmp -s ${FAKE_CT} ${W}/crontab.old'

echo "--- 3. the no-switch windows move with an early close"
check "osa_early_close.sh no-switch: a 13:00 close moves the close and flatten windows" \
    '[ "$(${REPO}/automate/osa_early_close.sh no-switch 2026-11-27)" = "0350-0415 0925-0935 1250-1305 1645-1705" ]'
check "  a normal day keeps 15:50-16:05 and 19:45-20:05" \
    '[ "$(${REPO}/automate/osa_early_close.sh no-switch 2026-11-30)" = "0350-0415 0925-0935 1550-1605 1945-2005" ]'
cp ${CRON0} ${FAKE_CT}
out=$(OSA_STEPS_NOW="2026-11-27 12:55" bash ${STEPS_LIB}/halt_paper.sh --tag 1127 --cores none 2>&1); rc=$?
check "halt_paper at 12:55 on the 13:00 close day: refused (12:50-13:05)" \
    '[ ${rc} -eq 2 ] && grep -q "inside the no-switch window 12:50-13:05" <<< "${out}" && cmp -s ${FAKE_CT} ${CRON0}'
out=$(OSA_STEPS_NOW="2026-11-27 15:55" bash ${STEPS_LIB}/halt_paper.sh --tag 1127 --cores none --dry-run 2>&1); rc=$?
check "  15:55 that day is not a window (the close was at 13:00)" '[ ${rc} -eq 0 ] && ! grep -q "REFUSED" <<< "${out}"'
out=$(OSA_STEPS_NOW="2026-11-30 15:55" bash ${STEPS_LIB}/halt_paper.sh --tag 1130 --cores none --dry-run 2>&1); rc=$?
check "  15:55 on a normal day is refused (15:50-16:05)" '[ ${rc} -eq 2 ] && grep -q "15:50-16:05" <<< "${out}"'
out=$(OSA_STEPS_CALENDAR=/nonexistent OSA_STEPS_NOW="2026-11-27 15:55" bash ${STEPS_LIB}/halt_paper.sh --tag 1127 --cores none --dry-run 2>&1); rc=$?
check "  no calendar answer: the fixed windows (15:55 refused)" '[ ${rc} -eq 2 ] && grep -q "15:50-16:05" <<< "${out}"'

echo "--- 4. a DRCM node without its gate script fails closed"
echo "PRIMARY_FILESYSTEMS_HOST=prim" > ${W}/cluster.sh
cp ${CRON0} ${FAKE_CT}
out=$(OSA_DRCM_CLUSTER_INFO=${W}/cluster.sh DRTRADE_GATE=${W}/missing_gate.sh OSA_STEPS_NOW="2026-11-30 21:00" \
      bash ${STEPS_LIB}/halt_paper.sh --tag 1130 --cores none 2>&1); rc=$?
check "halt_paper refused (exit 2), crontab unchanged" '[ ${rc} -eq 2 ] && grep -q "fails closed" <<< "${out}" && cmp -s ${FAKE_CT} ${CRON0}'
out=$(OSA_DRCM_CLUSTER_INFO=${W}/nothing.sh DRTRADE_GATE=${W}/missing_gate.sh OSA_STEPS_NOW="2026-11-30 21:00" \
      bash ${STEPS_LIB}/halt_paper.sh --tag 1130 --cores none 2>&1); rc=$?
check "  not a DRCM node and no gate script: allowed" '[ ${rc} -eq 0 ]'
cp ${CRON0} ${FAKE_CT}
out=$(OSA_DRCM_CLUSTER_INFO=${W}/cluster.sh DRTRADE_GATE=${W}/missing_gate.sh ${REPO}/automate/osa_scheduled_steps.sh run 2>&1); rc=$?
check "the step runner on a DRCM node without its gate: nothing runs (fails closed)" \
    '[ ${rc} -eq 0 ] && grep -q "missing on a DRCM node: no step runs (fails closed)" <<< "${out}"'
check "the repo ships the node gate script (managers' gate auto finds it)" '[ -x ${REPO}/automate/drtrade_node_gate.sh ]'
out=$(DRTRADE_NODE_GATE=on CFGFILE=${W}/none.sh ${REPO}/automate/drtrade_node_gate.sh job); rc=$?
check "  drtrade_node_gate.sh: not a DRCM node = allowed" '[ ${rc} -eq 0 ]'

echo "--- 5. DEV jobs ask osa_proc in osa_data_gate (download / heavy / dbwrite)"
mkdir -p ${OSA_DATA}/flags
gate() { ( export OSA_DATA_UPDATER=osa_public; source ${REPO}/automate/osa_data_flags.sh; osa_data_gate "$@" ); }
out=$(gate osa_sip_journal write journal); rc=$?
check "a light job with no flags: go" '[ ${rc} -eq 0 ]'
echo "prod dev=stop" > ${OSA_DATA}/flags/node_role
out=$(gate osa_sip_journal write journal); rc=$?
check "node is PROD with dev=stop: osa_proc says DENY, the job does not run (logged)" \
    '[ ${rc} -eq 1 ] && grep -q "osa_proc: DENY: this node is PROD" <<< "${out}" && grep -q "osa_public osa_sip_journal .*skipped osa_proc: DENY" ${OSA_DATA}/flags/data_updates.log'
out=$(OSA_PROC_ASK=off gate osa_sip_journal write journal); rc=$?
check "  OSA_PROC_ASK=off skips the question" '[ ${rc} -eq 0 ]'
out=$( ( export OSA_DATA_UPDATER=osa_prod; source ${REPO}/automate/osa_data_flags.sh; osa_data_gate osa_sip_journal write journal ) ); rc=$?
check "  a PROD repo never asks" '[ ${rc} -eq 0 ]'
rm ${OSA_DATA}/flags/node_role
printf 'osa_sip_screener download,heavy screeners\n' > ${OSA_DATA}/flags/jobs; echo osa_prod > ${OSA_DATA}/flags/primary_download
out=$(gate osa_sip_screener download); rc=$?
check "a download with osa_prod primary: skipped by the flags before osa_proc" '[ ${rc} -eq 1 ] && grep -q "primary download is osa_prod" <<< "${out}"'
out=$(${REPO}/automate/osa_proc.sh may osa_sip_screener --data ${OSA_DATA}); rc=$?
check "osa_proc.sh may: DENY (exit 3) with the reason" '[ ${rc} -eq 3 ] && grep -q "osa_prod runs the primary data download" <<< "${out}"'

echo "--- 6. osa_patterns.sh asks the data flags (osa_prod's gate block)"
rm -f ${OSA_DATA}/flags/jobs
printf '#!/bin/bash\necho "fakepy $*" >> "${CALLS}"\n' > ${W}/bin/fakepy; chmod +x ${W}/bin/fakepy
pat() {   # pat ARGS -> the wrapper with test-only dummy key values (no secrets database read), a fake python
    env -i HOME=${W} PATH=${W}/bin:/usr/bin:/bin OSA_PUBLIC_REPO=${REPO} OSAdata=${OSA_DATA} OSA_DATA=${OSA_DATA} \
        OSAlogs=${OSAlogs} OSA_DATA_UPDATER=osa_public OSA_PROC_ASK=off OSA_PYTHON=${W}/bin/fakepy CALLS=${CALLS} \
        APCA_API_KEY_ID=test-dummy FINVIZ_AUTH_TOKEN=test-dummy ${REPO}/automate/osa_patterns.sh "$@"
}
: > ${CALLS}
echo osa_prod > ${OSA_DATA}/flags/primary_download
out=$(pat); rc=$?
check "patterns collect with osa_prod the primary download: not run (exit 0, logged)" \
    '[ ${rc} -eq 0 ] && grep -q "INFO - osa_patterns: not run by osa_public: primary download is osa_prod" <<< "${out}" && ! grep -q fakepy ${CALLS} && grep -q "osa_public osa_patterns download skipped" ${OSA_DATA}/flags/data_updates.log'
echo osa_public > ${OSA_DATA}/flags/primary_download; mkdir -p ${OSA_DATA}/flags/writers; echo osa_prod > ${OSA_DATA}/flags/writers/patterns
out=$(pat study --fit a:b); rc=$?
check "  study with osa_prod the patterns writer: not run" '[ ${rc} -eq 0 ] && grep -q "osa_pattern_study: not run by osa_public: patterns is written by osa_prod" <<< "${out}" && ! grep -q fakepy ${CALLS}'
out=$(pat catalog); rc=$?
check "  catalog: the writer flag too" '[ ${rc} -eq 0 ] && grep -q "osa_patterns: not run by osa_public: patterns is written by" <<< "${out}" && ! grep -q fakepy ${CALLS}'
out=$(pat show --day 2026-11-19); rc=$?
check "  show is read only: no gate" '[ ${rc} -eq 0 ] && grep -q "fakepy .*osa_patterns.py show --day 2026-11-19" ${CALLS}'
echo osa_public > ${OSA_DATA}/flags/writers/patterns; : > ${CALLS}
out=$(pat); rc=$?
check "  both flags name osa_public: the nightly collect runs" '[ ${rc} -eq 0 ] && grep -q "fakepy .*osa_patterns.py collect --from .* --finviz" ${CALLS}'
rm -rf ${OSA_DATA}/flags/writers ${OSA_DATA}/flags/primary_download

echo "== ${pass} passed, ${fail} failed"
[ ${fail} -eq 0 ]
