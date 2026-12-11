#!/bin/bash
#
# run_drtrade_gate_merge_tests.sh - drtrade_node_gate.sh on the primary waits for a failback merge: staged files in
# <data>/.drcm_failback_merge/ (failback_safe.sh) refuse the jobs of that data folder for DRTRADE_GATE_MERGE_WAIT
# minutes after the staging, then let them run with a WARNING (a refused merge keeps its staged copy). 11/30/2026
# failback: the gated OCA start ran before the merge, which then refused 12 ledgers as out of order.
# Scratch folder, a fake cluster info file and a stand-in ssh (no flags on the backup). No network.
#
#   run_drtrade_gate_merge_tests.sh [WORK]
# Exit 0 all passed, 1 a failure.

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

HERE=$(cd "$(dirname "$0")" && pwd)
GATE=$(cd "${HERE}/.." && pwd)/drtrade_node_gate.sh
W=${1:-$(mktemp -d /tmp/drtrade_gate_merge.XXXXXX)}
[ -n "$1" ] || trap 'rm -rf "${W}"' EXIT
T=${W}/t; rm -rf "${T}"; mkdir -p ${T}/home/oca_data ${T}/home/osa_data ${T}/var ${T}/bin || exit 1
printf 'PRIMARY_FILESYSTEMS_HOST=prim\nBACKUP_FILESYSTEMS_HOST=back\nBACKUP_FILESYSTEMS_IP=back-ip\n' > ${T}/cluster.sh
printf '#!/bin/bash\necho __OK__\n' > ${T}/bin/ssh; chmod +x ${T}/bin/ssh
pass=0; fail=0
check() { if eval "$2"; then echo "ok   $1"; pass=$((pass + 1)); else echo "FAIL $1"; fail=$((fail + 1)); fi; }
gate() {   # gate JOB [ENV...]: rc of the gate as the primary
    local job=$1; shift
    env -i PATH=/usr/bin:/bin HOME=${T}/home CFGFILE=${T}/cluster.sh VARdir=${T}/var DRCM_STANDBY_FILE=${T}/var/standby \
        DRTRADE_GATE_LOG=${T}/gate.log DRTRADE_GATE_HOST=prim SSH=${T}/bin/ssh DRTRADE_GATE_CACHE=${T}/cache "$@" \
        bash ${GATE} ${job}
}
stage() { mkdir -p ${T}/home/$1/.drcm_failback_merge/1795972817/trading; echo '{}' > ${T}/home/$1/.drcm_failback_merge/1795972817/trading/2026-11-30.jsonl; }

gate oca_ha_start; check "no staging: oca_ha_start runs" '[ $? -eq 0 ]'
stage oca_data
gate oca_ha_start; rc=$?
check "oca_data staged just now: oca_ha_start refused" '[ ${rc} -eq 1 ] && tail -1 ${T}/gate.log | grep -q "failback merge pending"'
gate oca_trader_manager.sh; check "  and oca_trader_manager.sh refused" '[ $? -eq 1 ]'
gate osa_news_manager.sh; check "  an osa job runs (osa_data has nothing staged)" '[ $? -eq 0 ]'
gate drcm_test; check "  any other job checks both folders: refused" '[ $? -eq 1 ]'
gate oca_ha_start DRTRADE_GATE_MERGE_WAIT=0; rc=$?
check "past DRTRADE_GATE_MERGE_WAIT: runs with a WARNING (a refused merge never stops the node)" \
    '[ ${rc} -eq 0 ] && tail -1 ${T}/gate.log | grep -q "WARNING staged failback files"'
rm -rf ${T}/home/oca_data/.drcm_failback_merge/1795972817/trading/*
gate oca_ha_start; check "staging folder left empty (all merged): runs" '[ $? -eq 0 ]'
stage osa_data
gate osa_sip_manager.sh; check "osa_data staged: osa jobs refused" '[ $? -eq 1 ]'
gate oca_ha_start; check "  oca jobs run" '[ $? -eq 0 ]'
gate oca_ha_start DRTRADE_GATE_MERGE_DIRS="${T}/home/osa_data"; check "  DRTRADE_GATE_MERGE_DIRS overrides the folders" '[ $? -eq 1 ]'
touch ${T}/var/standby
gate osa_sip_manager.sh; check "standby still refuses first" '[ $? -eq 1 ] && tail -1 ${T}/gate.log | grep -q "DRCM standby"'
echo "gate merge: ${pass} passed, ${fail} failed"
[ ${fail} = 0 ]
