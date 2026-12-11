#!/bin/bash
#
# run_make_failover_crontab_tests.sh - automate/make_failover_crontab.sh (the backup failover /etc/cron.d file, the bash
# port of open_stock's make_failover_crontab.py): small template fixtures in a temp folder, the repo's own template
# (automate/osa_models_prod.crontab) read only. Nothing is installed; the crontab and /etc/cron.d are never touched.
# OSA_FAILOVER_PY=/path/to/make_failover_crontab.py also compares the outputs with the Python original on the fixtures.

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

HERE=$(cd "$(dirname "$0")" && pwd)
REPO=$(cd "${HERE}/../.." && pwd)
GEN=${REPO}/automate/make_failover_crontab.sh
pass=0; fail=0
ok()  { echo "ok   $1"; pass=$((pass+1)); }
bad() { echo "FAIL $1"; fail=$((fail+1)); }
check() { if eval "$2"; then ok "$1"; else bad "$1"; fi; }
W=$(mktemp -d "${TMPDIR:-/tmp}/failcron.XXXXXX"); trap 'rm -rf ${W}' EXIT
R=/home/u/git/osa_prod; C=/home/u/git/oca_prod
cat > ${W}/osa <<EOF2
# >>> OSA crontab
CRON_TZ=America/New_York
32 5 * * mon-fri   \${DRTRADE_GATE:-true} a.sh || exit 0; ${R}/automate/a.sh &> /tmp/a.log
#*/5 * * * *       \${DRTRADE_GATE:-true} osa_sip_trader.sh || exit 0; ${R}/automate/osa_sip_trader.sh cycle --mode live &> /tmp/l.log
* * * * *          ${R}/automate/osa_sip_regression_manager.sh --model sip ensure &> /dev/null
@reboot            ${R}/automate/gxrepl.sh ensure &> /tmp/g.log
* * * * *          ${R}/automate/gxrepl.sh ensure &> /tmp/g.log
2-57/5 * * * *     flock -n /tmp/s.lock ${R}/automate/gxrepl_stall_check.py --alert &> /tmp/s.log
0 22 * * sun-thu   \${DRTRADE_GATE:-true} osa_premarket_ready.sh || exit 0; ${R}/automate/osa_premarket_ready_cron.sh &> /tmp/r.log
35 0 * * *         \${DRTRADE_GATE:-true} osa_news_db || exit 0; nice -n 10 ${R}/cpp/bin/osa_news_db --nightly &> /tmp/n.log
10 16 * * mon-fri  ${R}/automate/osa_early_close.sh normal || exit 0; \${DRTRADE_GATE:-true} x.sh || exit 0; ${R}/automate/x.sh &> /tmp/x.log
OSA_UPLOAD_KEY=/home/u/.ssh/k
CRON_TZ=UTC
# <<< OSA crontab
EOF2
cat > ${W}/oca <<EOF2
*/5 * * * *  \${DRTRADE_GATE:-true} oca_run.sh || exit 0; ${C}/automate/oca_run.sh &> /tmp/o.log
EOF2
${GEN} ${W}/osa ${W}/oca ${W}/out ${W}/always > ${W}/msg; RC=$?
check "generates: exit 0, 5 active job lines, 3 workstation-only lines left out" '[ ${RC} -eq 0 ] && grep -q ": 5 active job lines, live lines: 0 active; 3 workstation-only" ${W}/msg'
check "  every job line carries the user field datareel" '[ $(grep -cE "^#?(@\w+|\S+ \S+ \S+ \S+ \S+)\s+datareel  " ${W}/out) -eq 6 ]'
check "  the commented live trader line stays commented" 'grep -q "^#\*/5 \* \* \* \*       datareel  .*--mode live" ${W}/out'
check "  the readiness wrapper line is in (gated)" 'grep -q "^0 22 \* \* sun-thu   datareel  \${DRTRADE_GATE:-true} osa_premarket_ready.sh" ${W}/out'
check "  no gxrepl ensure / stall check line (backup runs gxrepl from its own crontab)" '! grep -qE "^[^#].*(gxrepl\.sh ensure|gxrepl_stall_check)" ${W}/out'
check "  the header says what was left out and why" 'grep -q "^#   2 line(s): backup.s own user crontab" ${W}/out && grep -q "^#   1 line(s): the stall check" ${W}/out'
check "  the backup venv and the gate in the header" 'grep -q "^OSA_PYTHON=/home/user/venvs/drtrade/bin/python" ${W}/out && grep -q "^DRTRADE_GATE=" ${W}/out'
check "  the regression manager goes to the always-on file only" 'grep -q "regression_manager" ${W}/always && ! grep -q regression_manager ${W}/out'
check "  a gated cpp/bin line is carried (osa_news_db --nightly)" 'grep -q "^35 0 \* \* \*         datareel  \${DRTRADE_GATE:-true} osa_news_db .*cpp/bin/osa_news_db --nightly" ${W}/out'
check "  an early-close-first gated line is carried" 'grep -q "datareel  ${R}/automate/osa_early_close.sh normal || exit 0; \${DRTRADE_GATE:-true} x.sh" ${W}/out'
check "  the template env lines are carried; the header's own CRON_TZ wins" 'grep -q "^OSA_UPLOAD_KEY=/home/u/.ssh/k$" ${W}/out && ! grep -q "^CRON_TZ=UTC" ${W}/out && grep -q "^CRON_TZ=America/New_York" ${W}/out'
for extra in "*/5 * * * *  nice ${R}/cpp/bin/osa_thing --run &> /tmp/u.log" "#*/5 * * * *  /usr/bin/other_job.sh &> /tmp/o.log" \
             "*/5 * * * *  echo \${DRTRADE_GATE:-true}; ${R}/automate/late_gate.sh &> /tmp/l.log"; do
    cp ${W}/osa ${W}/osa3; echo "${extra}" >> ${W}/osa3
    ${GEN} ${W}/osa3 ${W}/oca ${W}/out3 > ${W}/msg3x 2>&1; RC=$?
    check "refused (exit 2, nothing written): ${extra:0:60}" '[ ${RC} -eq 2 ] && grep -q "ERROR: not gated" ${W}/msg3x && [ ! -e ${W}/out3 ]'
done
cp ${W}/osa ${W}/osa2; echo "*/5 * * * *  ${R}/automate/ungated.sh &> /tmp/u.log" >> ${W}/osa2
${GEN} ${W}/osa2 ${W}/oca ${W}/out2 > ${W}/msg2 2>&1; RC=$?
check "an ungated job line (not on the allow-list) is refused, exit 2, nothing written" '[ ${RC} -eq 2 ] && grep -q "ERROR: not gated: .*ungated.sh" ${W}/msg2 && [ ! -e ${W}/out2 ]'
${GEN} ${W}/osa ${W}/oca --check ${W}/out > ${W}/c1; RC=$?
check "--check: the same file = exit 0 'same'" '[ ${RC} -eq 0 ] && grep -q "^same as" ${W}/c1'
sed -e '/oca_run.sh/d' -e 's|^0 22 \* \* sun-thu.*$||' -e 's|^32 5 \* \* mon-fri   datareel  |#32 5 * * mon-fri   datareel  |' ${W}/out > ${W}/old
echo "15 1 * * *  datareel  \${DRTRADE_GATE:-true} gone.sh || exit 0; ${R}/automate/gone.sh &> /tmp/x.log" >> ${W}/old
${GEN} ${W}/osa ${W}/oca --check ${W}/old > ${W}/c2; RC=$?
check "--check: an older file = exit 1 with counts (2 added, 1 removed, 1 changed: now ON) and a unified diff" \
    '[ ${RC} -eq 1 ] && grep -q "2 added, 1 removed, 1 changed" ${W}/c2 && grep -q "^  - .*gone.sh" ${W}/c2 && grep -q "^  ~ 32 5 \* \* mon-fri a.sh \[now ON\]" ${W}/c2 && grep -q "^--- unified diff ---" ${W}/c2'
check "--check writes nothing" '[ ! -e ${W}/generated ]'
check "no tmp file left after a write" '! ls ${W}/*.tmp.* > /dev/null 2>&1'
${GEN} ${REPO}/automate/osa_models_prod.crontab ${W}/oca ${W}/real ${W}/real_always > ${W}/msg3 2>&1; RC=$?
# 12/04/2026: promote-due (and the other supervised jobs) run from the SIP manager, whose ensure line is gated
check "the repo's own OSA template generates (readiness lines in, SIP manager gated, promote-due not a line, no live line active)" \
    '[ ${RC} -eq 0 ] && [ $(grep -c "osa_premarket_ready_cron.sh" ${W}/real) -eq 2 ] && grep -q "drtrade_node_gate.sh} osa_sip_manager.sh || exit 0; .*osa_sip_manager.sh ensure" ${W}/real && ! grep -v "^[[:space:]]*#" ${W}/real | grep -q "osa_core.sh promote-due" && grep -q "live lines: 0 active; 1 workstation-only" ${W}/msg3'
check "  its regression manager lines (4) go to the always-on file only" '[ $(grep -c regression_manager ${W}/real_always) -eq 4 ] && ! grep -q regression_manager ${W}/real'
check "  its path-default gate lines are carried (\${DRTRADE_GATE:-/.../drtrade_node_gate.sh})" 'grep -q "datareel  \${DRTRADE_GATE:-/home/user/git/osa_prod/automate/drtrade_node_gate.sh} osa_sip_manager.sh" ${W}/real'
check "  the header gate is osa_prod's, and no open_stock path is left" 'grep -q "^DRTRADE_GATE=/home/user/git/osa_prod/automate/drtrade_node_gate.sh$" ${W}/real && ! grep -q open_stock ${W}/real'
check "the repo template has the OSA block markers and no open_stock path" 'grep -q "^# >>> OSA crontab" ${REPO}/automate/osa_models_prod.crontab && grep -q "^# <<< OSA crontab" ${REPO}/automate/osa_models_prod.crontab && ! grep -q open_stock ${REPO}/automate/osa_models_prod.crontab'
OCA_T=${HOME}/git/oca_prod/automate/oca_prod.crontab
if [ -r "${OCA_T}" ]; then
    ${GEN} ${REPO}/automate/osa_models_prod.crontab ${OCA_T} ${W}/both > ${W}/msg4 2>&1; RC=$?
    check "with oca_prod's own template (read only): exit 0, its manager lines carried" '[ ${RC} -eq 0 ] && grep -q "datareel  \${DRTRADE_GATE:-true} oca_cip_manager.sh" ${W}/both'
fi
if [ -n "${OSA_FAILOVER_PY}" ] && [ -r "${OSA_FAILOVER_PY}" ]; then
    python3 -I "${OSA_FAILOVER_PY}" ${W}/osa ${W}/oca ${W}/py_out ${W}/py_always > /dev/null 2>&1
    norm() { sed -e 's/make_failover_crontab\.\(py\|sh\)/make_failover_crontab/' -e 's|git/open_stock/automate/drtrade|git/osa_prod/automate/drtrade|' "$1"; }
    check "parity: the failover file equals the Python original's (script name and gate path normalised)" 'diff <(norm ${W}/py_out) <(norm ${W}/out) > /dev/null'
    check "parity: the always-on file equals the Python original's" 'diff <(norm ${W}/py_always) <(norm ${W}/always) > /dev/null'
    python3 -I "${OSA_FAILOVER_PY}" ${W}/osa ${W}/oca --check ${W}/old > ${W}/py_c2 2>&1
    check "parity: the --check summary lines equal the Python original's" 'diff <(sed "/^--- unified diff ---/q" ${W}/py_c2) <(sed "/^--- unified diff ---/q" ${W}/c2) > /dev/null'
fi
echo "== ${pass} passed, ${fail} failed"
[ ${fail} -eq 0 ]
