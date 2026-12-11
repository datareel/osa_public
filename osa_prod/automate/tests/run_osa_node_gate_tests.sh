#!/bin/bash
#
# run_osa_node_gate_tests.sh - the DRCM node gate fails closed when its script is missing on a DRCM node (as
# osa_public's broker/cli.py node_gate, osa_steps/_lib.sh and osa_scheduled_steps.sh, and osa_prod's managers):
#   cpp/bin/osa_trader      cycle / manual-flatten --place: refused (exit 3) with the gate script missing on a DRCM
#                           node, or a gate script that refuses; let through off a DRCM node or with a gate that allows
#   osa_steps/_lib.sh       halt_paper: refused (exit 2, the crontab untouched) on a DRCM node without the gate
#   osa_scheduled_steps.sh  run: nothing runs on a DRCM node without the gate
# The DRCM cluster info file decides (OSA_DRCM_CLUSTER_INFO; default /etc/drcm/my_cluster_conf/my_cluster_info.sh).
# Everything runs in a scratch folder with a clean environment (env -i: no broker keys), a fake crontab on PATH and a
# fake trader for the steps; OSA_TRADING_DISABLED=1 stops a let-through trader run before any broker. No network.
#
#   run_osa_node_gate_tests.sh [WORK]
# Needs cpp/bin/osa_trader and cpp/bin/osa_scheduled_steps built. Exit 0 all passed, 1 a failure.

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

HERE=$(cd "$(dirname "$0")" && pwd)
REPO=$(cd "${HERE}/../.." && pwd)
TR=${REPO}/cpp/bin/osa_trader
for b in osa_trader osa_scheduled_steps; do
    [ -x "${REPO}/cpp/bin/${b}" ] || { echo "FAIL ${REPO}/cpp/bin/${b} is not built (cmake --build cpp/build --target ${b})"; exit 1; }
done
W=${1:-$(mktemp -d /tmp/osa_node_gate_test.XXXXXX)}
[ -n "$1" ] || trap 'rm -rf "${W}"' EXIT
rm -rf "${W}/t" && mkdir -p "${W}/t" || exit 1
T=${W}/t
mkdir -p ${T}/bin ${T}/data/etc ${T}/data/var ${T}/data/logs ${T}/data/proc ${T}/home ${T}/repo/automate ${T}/allow/automate ${T}/refuse/automate
echo "PRIMARY_FILESYSTEMS_HOST=prim" > ${T}/cluster.sh
printf '#!/bin/bash\nexit 0\n' > ${T}/allow/automate/drtrade_node_gate.sh
printf '#!/bin/bash\nexit 1\n' > ${T}/refuse/automate/drtrade_node_gate.sh
chmod +x ${T}/allow/automate/drtrade_node_gate.sh ${T}/refuse/automate/drtrade_node_gate.sh
# a fake crontab (reads ${T}/crontab.txt, writes it; never the real one) and a fake trader (2 positions: not flat)
cat > ${T}/bin/crontab <<EOF
#!/bin/bash
if [ "\$1" = "-l" ]; then cat ${T}/crontab.txt 2>/dev/null; exit 0; fi
cat > ${T}/crontab.txt
EOF
printf '#!/bin/bash\necho "paper: 0.00 cash, 2 positions, kill switch off"\n' > ${T}/bin/fake_trader
chmod +x ${T}/bin/crontab ${T}/bin/fake_trader
echo "*/1 * * * * /x/osa_trader_manager.sh --mode paper ensure" > ${T}/crontab.txt
cp ${T}/crontab.txt ${T}/crontab.orig
pass=0; fail=0
ok()  { echo "ok   $1"; pass=$((pass + 1)); }
bad() { echo "FAIL $1"; fail=$((fail + 1)); }
check() { if eval "$2"; then ok "$1"; else bad "$1"; fi; }
clean() {   # clean ENV... CMD...: a clean environment, the scratch data, the fake crontab first on PATH
    env -i PATH="${T}/bin:/usr/bin:/bin" HOME="${T}/home" TZ=America/New_York OSAdata="${T}/data" OSA_DATA="${T}/data" \
        OSAetc="${T}/data/etc" OSAvar="${T}/data/var" OSAlogs="${T}/data/logs" OSAproc="${T}/data/proc" OSA_TRADING_DISABLED=1 "$@"
}

echo "--- 1. cpp/bin/osa_trader node_gate"
out=$(clean OSA_REPO=${T}/repo OSA_DRCM_CLUSTER_INFO=${T}/cluster.sh ${TR} cycle --mode paper --data-dir ${T}/data 2>&1); rc=$?
check "cycle --mode paper on a DRCM node without the gate script: refused, exit 3" \
    '[ ${rc} -eq 3 ] && grep -q "node gate missing (.*drtrade_node_gate.sh) on a DRCM node: refused (fails closed)" <<< "${out}"'
out=$(clean OSA_REPO=${T}/repo OSA_DRCM_CLUSTER_INFO=${T}/cluster.sh ${TR} flatten --mode paper --data-dir ${T}/data 2>&1); rc=$?
check "  flatten --mode paper: refused too (exit 3, --force runs it anyway)" '[ ${rc} -eq 3 ] && grep -q "fails closed" <<< "${out}" && grep -q "force" <<< "${out}"'
out=$(clean OSA_REPO=${T}/repo OSA_DRCM_CLUSTER_INFO=${T}/none.sh ${TR} cycle --mode paper --data-dir ${T}/data 2>&1); rc=$?
check "  not a DRCM node, no gate script: let through (stops at OSA_TRADING_DISABLED)" \
    '! grep -q "not trading this account" <<< "${out}" && grep -q "OSA_TRADING_DISABLED is set" <<< "${out}"'
out=$(clean OSA_REPO=${T}/refuse OSA_DRCM_CLUSTER_INFO=${T}/cluster.sh ${TR} cycle --mode paper --data-dir ${T}/data 2>&1); rc=$?
check "  a gate script that refuses: exit 3 (node gate refused)" '[ ${rc} -eq 3 ] && grep -q "node gate refused" <<< "${out}"'
out=$(clean OSA_REPO=${T}/allow OSA_DRCM_CLUSTER_INFO=${T}/cluster.sh ${TR} cycle --mode paper --data-dir ${T}/data 2>&1); rc=$?
check "  a gate script that allows: let through" '! grep -q "not trading this account" <<< "${out}" && grep -q "OSA_TRADING_DISABLED is set" <<< "${out}"'
out=$(clean OSA_REPO=${T}/repo OSA_DRCM_CLUSTER_INFO=${T}/cluster.sh OSA_NODE_GATED=1 ${TR} cycle --mode paper --data-dir ${T}/data 2>&1); rc=$?
check "  OSA_NODE_GATED=1 (a manager's child, already gated): let through" '! grep -q "not trading this account" <<< "${out}"'
out=$(clean OSA_REPO=${T}/repo OSA_DRCM_CLUSTER_INFO=${T}/cluster.sh ${TR} cycle --mode dry_run --data-dir ${T}/data 2>&1); rc=$?
check "  dry_run is never gated" '! grep -q "not trading this account" <<< "${out}"'
out=$(clean OSA_REPO=${T}/repo OSA_DRCM_CLUSTER_INFO=${T}/cluster.sh ${TR} manual-flatten --day 2026-11-20 --place AAA:10 2>&1); rc=$?
check "manual-flatten --place on a DRCM node without the gate script: not run, exit 3" \
    '[ ${rc} -eq 3 ] && grep -q "manual-flatten not run" <<< "${out}" && grep -q "fails closed" <<< "${out}"'

echo "--- 2. automate/osa_steps/_lib.sh (halt_paper)"
out=$(clean OSA_REPO=${REPO} OSA_DRCM_CLUSTER_INFO=${T}/cluster.sh DRTRADE_GATE=${T}/missing_gate.sh OSA_STEPS_NOW="2026-11-30 21:00" \
      OSA_STEPS_DIR=${T}/steps OSA_STEPS_TRADER=${T}/bin/fake_trader bash ${REPO}/automate/osa_steps/halt_paper.sh --tag 1130 --cores none 2>&1); rc=$?
check "halt_paper on a DRCM node without the gate: refused (exit 2), crontab unchanged" \
    '[ ${rc} -eq 2 ] && grep -q "the node gate .* is missing (fails closed)" <<< "${out}" && cmp -s ${T}/crontab.txt ${T}/crontab.orig'
out=$(clean OSA_REPO=${REPO} OSA_DRCM_CLUSTER_INFO=${T}/none.sh DRTRADE_GATE=${T}/missing_gate.sh OSA_STEPS_NOW="2026-11-30 21:00" \
      OSA_STEPS_DIR=${T}/steps OSA_STEPS_TRADER=${T}/bin/fake_trader bash ${REPO}/automate/osa_steps/halt_paper.sh --tag 1130 --cores none 2>&1); rc=$?
check "  not a DRCM node: past the gate (stops at the flat check: 2 positions), crontab unchanged" \
    '[ ${rc} -eq 2 ] && ! grep -q "fails closed" <<< "${out}" && grep -q "2 position(s)" <<< "${out}" && cmp -s ${T}/crontab.txt ${T}/crontab.orig'
out=$(clean OSA_REPO=${REPO} OSA_DRCM_CLUSTER_INFO=${T}/cluster.sh DRTRADE_GATE=${T}/refuse/automate/drtrade_node_gate.sh OSA_STEPS_NOW="2026-11-30 21:00" \
      OSA_STEPS_DIR=${T}/steps OSA_STEPS_TRADER=${T}/bin/fake_trader bash ${REPO}/automate/osa_steps/halt_paper.sh --tag 1130 --cores none 2>&1); rc=$?
check "  a gate that refuses: refused (exit 2, not the active node)" '[ ${rc} -eq 2 ] && grep -q "it is not the active node" <<< "${out}"'

echo "--- 3. automate/osa_scheduled_steps.sh run"
out=$(clean OSA_REPO=${REPO} OSA_DRCM_CLUSTER_INFO=${T}/cluster.sh DRTRADE_GATE=${T}/missing_gate.sh ${REPO}/automate/osa_scheduled_steps.sh run 2>&1); rc=$?
check "the step runner on a DRCM node without the gate: nothing runs (fails closed)" \
    '[ ${rc} -eq 0 ] && grep -q "missing on a DRCM node: no step runs (fails closed)" <<< "${out}"'
out=$(clean OSA_REPO=${REPO} OSA_DRCM_CLUSTER_INFO=${T}/none.sh DRTRADE_GATE=${T}/missing_gate.sh ${REPO}/automate/osa_scheduled_steps.sh run 2>&1); rc=$?
check "  not a DRCM node: the runner runs (no steps file: nothing due)" '! grep -q "fails closed\|node gate refused" <<< "${out}"'
check "the repo ships the node gate script" '[ -x ${REPO}/automate/drtrade_node_gate.sh ]'

echo "node gate: ${pass} passed, ${fail} failed"
[ ${fail} = 0 ]
