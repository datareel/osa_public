#!/bin/bash
# Tests of automate/kill_all_osa.sh (the live-only master kill switch) on a scratch data root: trip, keep an existing
# trip, status, unkill, a bad argument, the trader step
# getting the scratch root (a stub osa_trader.sh in a copy of the repo; nothing reaches a broker), and the node gate
# (stub gates via DRTRADE_GATE and a scratch OSA_DRCM_CLUSTER_INFO: the real gate and /etc/drcm are never asked).

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

set -u
REPO=$(cd "$(dirname "$0")/../.." && pwd)
T=$(mktemp -d)
trap 'rm -rf "${T}"' EXIT
pass=0; fail=0
ok() { if [ "$2" == "$3" ]; then echo "ok   $1"; pass=$((pass + 1)); else echo "FAIL $1: got '$2', want '$3'"; fail=$((fail + 1)); fi; }
K="${REPO}/automate/kill_all_osa.sh"
D="${T}/data"
mkdir -p "${D}/trading"
APIS="alpaca schwab tradestation ibkr tradier public etrade"
# stub node gates: yes (this node is active) and no (it is not); never the real drtrade_node_gate.sh
printf '#!/bin/bash\nexit 0\n' > "${T}/gate_yes"; printf '#!/bin/bash\nexit 1\n' > "${T}/gate_no"
chmod +x "${T}/gate_yes" "${T}/gate_no"
GATE="${T}/gate_yes"
NOCLUSTER="${T}/no_cluster_info.sh"
run() { env -i HOME="${T}" PATH=/usr/bin:/bin OSA_DATA="${D}" OSA_KILL_ALL_NO_TRADER=1 DRTRADE_GATE="${GATE}" \
            OSA_DRCM_CLUSTER_INFO="${NOCLUSTER}" bash "${K}" "$@" > "${T}/out" 2>&1; echo $?; }

ok "status clear exits 1" "$(run --status)" 1
ok "trip exits 0" "$(run --reason 'test trip')" 0
n=0; for a in ${APIS}; do [ -e "${D}/trading/${a}/KILL_live" ] && n=$((n + 1)); done
ok "every api's KILL_live written" "${n}" 7
ok "webull KILL_live written" "$([ -e "${D}/trading/KILL_live" ] && echo yes)" yes
ok "no paper kill file" "$(ls "${D}/trading" | grep -c 'KILL_paper')" 0
ok "category manual, no auto reset" "$(jq -r '.category + "/" + (.auto_reset_at|tostring)' "${D}/trading/alpaca/KILL_live")" "manual/null"
ok "reason kept" "$(jq -r .reason "${D}/trading/KILL_live")" "test trip"
echo '{"reason": "older", "category": "loss"}' > "${D}/trading/schwab/KILL_live"
run --reason second > /dev/null
ok "an existing trip is kept" "$(jq -r .reason "${D}/trading/schwab/KILL_live")" older
echo '{"reason": "infra", "category": "infra", "auto_reset_at": "2026-12-11T04:00:00"}' > "${D}/trading/alpaca/KILL_live"
run --reason third > /dev/null
ok "an auto reset trip becomes manual" "$(jq -r '.category + "/" + (.auto_reset_at|tostring) + "/" + .reason' "${D}/trading/alpaca/KILL_live")" "manual/null/third"
ok "the auto reset trip is kept in was" "$(jq -r '.was.category' "${D}/trading/alpaca/KILL_live")" infra
ok "status tripped exits 0" "$(run --status)" 0
ok "unkill exits 0" "$(run --unkill)" 0
n=0; for a in ${APIS}; do [ -e "${D}/trading/${a}/KILL_live" ] && n=$((n + 1)); done
ok "unkill clears every api" "${n}" 0
ok "status clear again" "$(run --status)" 1
ok "bad argument exits 2" "$(run --nope)" 2
ok "no trading folder exits 2" "$(env -i HOME="${T}" PATH=/usr/bin:/bin OSA_DATA="${T}/none" bash "${K}" --status > /dev/null 2>&1; echo $?)" 2

# the trader step: a stub osa_trader.sh in a repo copy records its arguments and the data root it was given. It runs at
# every switch level (review 12/10 PI2-1: an order placed while live was on stays working after a halt; the kill's
# cancels pass every level); run_osa_live_switch_tests.sh covers the switch-level kill
swon() { printf '{"switches":{"webull":{"live":"on"}}}' > "${D}/trading/live_switches.json"; }
F="${T}/repo"
mkdir -p "${F}/automate"
cp "${K}" "${F}/automate/kill_all_osa.sh"
cat > "${F}/automate/osa_trader.sh" <<'SH'
#!/bin/bash
echo "ARGS=$* DATA=${OSA_DATA} OSADATA=${OSAdata}" > "${OSA_DATA}/trader_args"
SH
chmod +x "${F}/automate/osa_trader.sh"
rm -f "${D}"/trading/KILL_live; swon
env -i HOME="${T}" PATH=/usr/bin:/bin OSA_DATA="${D}" DRTRADE_GATE="${GATE}" OSA_DRCM_CLUSTER_INFO="${NOCLUSTER}" bash "${F}/automate/kill_all_osa.sh" --reason r --flatten > /dev/null 2>&1
ok "trader asked to kill live and flatten, on the scratch root" "$(cat "${D}/trader_args" 2>/dev/null)" \
   "ARGS=kill --mode live --reason r --flatten DATA=${D} OSADATA=${D}"
# PI2-1: every live switch already off (a halt before): the trader step still runs (it cancels what was working)
rm -f "${D}"/trading/KILL_live "${D}/trader_args"
printf '{"switches":{"webull":{"live":"off"}},"halted":{"time":"t","by":"test","reason":"x"}}' > "${D}/trading/live_switches.json"
env -i HOME="${T}" PATH=/usr/bin:/bin OSA_DATA="${D}" DRTRADE_GATE="${GATE}" OSA_DRCM_CLUSTER_INFO="${NOCLUSTER}" bash "${F}/automate/kill_all_osa.sh" --reason r2 > "${T}/out_off" 2>&1
ok "every live switch off (halted): the trader step still runs (cancels pass every level)" "$(cat "${D}/trader_args" 2>/dev/null)" \
   "ARGS=kill --mode live --reason r2 DATA=${D} OSADATA=${D}"
ok "  no 'no live order can be working' text" "$(grep -c 'no live order can be working' "${T}/out_off")" 0
# a failed trader step: exit 0 without --flatten (the trip stands), 3 with --flatten (the sell did not happen)
printf '#!/bin/bash\nexit 1\n' > "${F}/automate/osa_trader.sh"
rm -f "${D}"/trading/KILL_live
swon; ok "failed trader step without --flatten exits 0" "$(env -i HOME="${T}" PATH=/usr/bin:/bin OSA_DATA="${D}" DRTRADE_GATE="${GATE}" OSA_DRCM_CLUSTER_INFO="${NOCLUSTER}" bash "${F}/automate/kill_all_osa.sh" --reason r > /dev/null 2>&1; echo $?)" 0
swon; ok "failed trader step with --flatten exits 3" "$(env -i HOME="${T}" PATH=/usr/bin:/bin OSA_DATA="${D}" DRTRADE_GATE="${GATE}" OSA_DRCM_CLUSTER_INFO="${NOCLUSTER}" bash "${F}/automate/kill_all_osa.sh" --reason r --flatten > /dev/null 2>&1; echo $?)" 3
ok "the trip stands after a failed flatten" "$([ -e "${D}/trading/KILL_live" ] && echo yes)" yes


# ---- the node gate (decision 4, 12/10): a node the gate refuses writes its local kill files but never claims "killed"
ok "trip says killed on the active node" "$(run --reason g1 > /dev/null; grep -c 'OSA live trading is killed' "${T}/out")" 1
run --unkill > /dev/null
GATE="${T}/gate_no"
ok "non-active node: trip exits 4" "$(run --reason g2)" 4
ok "non-active node: never says killed" "$(grep -c 'is killed' "${T}/out")" 0
ok "non-active node: says not the active node" "$(grep -c '^NOT ACTIVE: .*this node is not the active node' "${T}/out")" 1
ok "non-active node: points at the active node" "$(grep -c 'The active node may still be trading live' "${T}/out")" 1
n=0; for a in ${APIS}; do [ -e "${D}/trading/${a}/KILL_live" ] && n=$((n + 1)); done
ok "non-active node: local kill files still written" "${n}" 7
ok "non-active node: webull KILL_live written" "$(jq -r .reason "${D}/trading/KILL_live")" g2
ok "non-active node: --status unchanged (exit 0 tripped)" "$(run --status)" 0
ok "non-active node: --unkill unchanged (exit 0)" "$(run --unkill)" 0
# the local trader step still runs on a non-active node (safe): the stub records it, and the exit is 4 not 3
printf '#!/bin/bash\necho "ARGS=$*" > "${OSA_DATA}/trader_args2"\nexit 1\n' > "${F}/automate/osa_trader.sh"
swon; ok "non-active node: failed flatten still exits 4" "$(env -i HOME="${T}" PATH=/usr/bin:/bin OSA_DATA="${D}" DRTRADE_GATE="${GATE}" OSA_DRCM_CLUSTER_INFO="${NOCLUSTER}" bash "${F}/automate/kill_all_osa.sh" --reason g3 --flatten > "${T}/out" 2>&1; echo $?)" 4
ok "non-active node: the local trader step still ran" "$(cat "${D}/trader_args2" 2>/dev/null)" "ARGS=kill --mode live --reason g3 --flatten"
run --unkill > /dev/null
# no executable gate: a DRCM node (cluster info present) fails closed (4); a node without DRCM is active (0)
GATE="${T}/no_such_gate"
ok "no gate, not a DRCM node: trip exits 0" "$(run --reason g4)" 0
run --unkill > /dev/null
: > "${T}/cluster_info.sh"
ok "no gate on a DRCM node: trip exits 4 (fails closed)" "$(env -i HOME="${T}" PATH=/usr/bin:/bin OSA_DATA="${D}" OSA_KILL_ALL_NO_TRADER=1 DRTRADE_GATE="${GATE}" OSA_DRCM_CLUSTER_INFO="${T}/cluster_info.sh" bash "${K}" --reason g5 > "${T}/out" 2>&1; echo $?)" 4
ok "no gate on a DRCM node: says the gate is missing" "$(grep -c 'node gate .* is missing (fails closed)' "${T}/out")" 1
# a kill file that cannot be written stays exit 1 on a non-active node
run --unkill > /dev/null
GATE="${T}/gate_no"
mkdir -p "${D}/trading/schwab/KILL_live.tmp.blk"; chmod 500 "${D}/trading/schwab"
rc=$(run --reason g6); chmod 700 "${D}/trading/schwab"
if [ "$(id -u)" != 0 ]; then ok "non-active node with a kill file not written exits 1" "${rc}" 1; fi
rm -rf "${D}/trading/schwab/KILL_live.tmp.blk"

echo "kill_all_osa: ${pass} passed, ${fail} failed"
[ ${fail} -eq 0 ]
