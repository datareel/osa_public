#!/bin/bash
# Tests of automate/kill_all_osa.sh (the live-only master kill switch) on a scratch data root: trip, keep an existing
# trip, status, unkill, a bad argument, the Python KillSwitch reading the trip as a manual one, and the trader step
# getting the scratch root (a stub osa_trader.sh in a copy of the repo; nothing reaches a broker).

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
run() { env -i HOME="${T}" PATH=/usr/bin:/bin OSA_DATA="${D}" OSA_KILL_ALL_NO_TRADER=1 bash "${K}" "$@" > "${T}/out" 2>&1; echo $?; }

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
ok "status tripped exits 0" "$(run --status)" 0
PY=$(cd "${REPO}/python/osa_sip" && python3 - "${D}/trading/alpaca/KILL_live" <<'PY'
import sys
from pathlib import Path
from osa_sip.broker import risk
k = risk.KillSwitch(Path(sys.argv[1]))
print('tripped' if k.tripped() else 'clear')
PY
)
ok "the Python trader sees the trip" "${PY}" tripped
ok "unkill exits 0" "$(run --unkill)" 0
n=0; for a in ${APIS}; do [ -e "${D}/trading/${a}/KILL_live" ] && n=$((n + 1)); done
ok "unkill clears every api" "${n}" 0
ok "status clear again" "$(run --status)" 1
ok "bad argument exits 2" "$(run --nope)" 2
ok "no trading folder exits 2" "$(env -i HOME="${T}" PATH=/usr/bin:/bin OSA_DATA="${T}/none" bash "${K}" --status > /dev/null 2>&1; echo $?)" 2

# the trader step: a stub osa_trader.sh in a repo copy records its arguments and the data root it was given
F="${T}/repo"
mkdir -p "${F}/automate"
cp "${K}" "${F}/automate/kill_all_osa.sh"
cat > "${F}/automate/osa_trader.sh" <<'SH'
#!/bin/bash
echo "ARGS=$* DATA=${OSA_DATA} OSADATA=${OSAdata}" > "${OSA_DATA}/trader_args"
SH
chmod +x "${F}/automate/osa_trader.sh"
rm -f "${D}"/trading/KILL_live
# review 12/10 PI2-1: no live switch on (the default, or a halt before): the trader step still runs (an order placed
# while live was on stays working after a halt; the kill's cancels pass every switch level, it sends no new order)
env -i HOME="${T}" PATH=/usr/bin:/bin OSA_DATA="${D}" bash "${F}/automate/kill_all_osa.sh" --reason r0 > "${T}/out" 2>&1
ok "no live switch on: the trader step still runs (cancels pass every level)" "$(cat "${D}/trader_args" 2>/dev/null)" \
   "ARGS=kill --mode live --reason r0 DATA=${D} OSADATA=${D}"
ok "  no 'trader step skipped' text" "$(grep -c 'trader step skipped\|no live order can be working' "${T}/out")" 0
rm -f "${D}"/trading/KILL_live "${D}/trader_args"
printf '{"switches":{"webull":{"live":"off"}},"halted":{"time":"t","by":"test","reason":"x"}}' > "${D}/trading/live_switches.json"
env -i HOME="${T}" PATH=/usr/bin:/bin OSA_DATA="${D}" bash "${F}/automate/kill_all_osa.sh" --reason r2 > "${T}/out" 2>&1
ok "every live switch off (halted): the trader step still runs" "$(cat "${D}/trader_args" 2>/dev/null)" \
   "ARGS=kill --mode live --reason r2 DATA=${D} OSADATA=${D}"
rm -f "${D}/trader_args"
# a live switch on: the trader step runs (with --flatten its sells can still go), then the switch-level kill turns every live switch off (no Python module in
# the repo copy: the jq fallback writes the file)
rm -f "${D}"/trading/KILL_live
printf '{"switches":{"webull":{"live":"on","paper":"on"},"alpaca":{"live":"view"}}}' > "${D}/trading/live_switches.json"
env -i HOME="${T}" PATH=/usr/bin:/bin OSA_DATA="${D}" bash "${F}/automate/kill_all_osa.sh" --reason r --flatten > "${T}/out" 2>&1
ok "trader asked to kill live and flatten, on the scratch root" "$(cat "${D}/trader_args" 2>/dev/null)" \
   "ARGS=kill --mode live --reason r --flatten DATA=${D} OSADATA=${D}"
ok "switch-level kill (jq fallback): every live switch off, paper kept" \
   "$(jq -r '[.switches.webull.live, .switches.alpaca.live, .switches.schwab.live, .switches.tradestation.live, .switches.webull.paper, .halted.by] | join(" ")' "${D}/trading/live_switches.json")" \
   "off off off off on kill_all_osa"
ok "switch-level kill logged" "$(tail -1 "${D}/trading/live_switch_log.jsonl" | jq -r '.action + " " + .mode + " " + .by')" "halt live kill_all_osa"
# the real repo: the Python live_switch module does it (with OSA_KILL_ALL_NO_TRADER=1, the switch step still runs)
printf '{"switches":{"webull":{"live":"on"}}}' > "${D}/trading/live_switches.json"
rm -f "${D}"/trading/KILL_live
ok "trip with a live switch on exits 0" "$(run --reason 'switch trip')" 0
ok "the module turned the live switch off" "$(jq -r .switches.webull.live "${D}/trading/live_switches.json")" off
ok "the module's output is shown" "$(grep -c 'switch: HALTED' "${T}/out")" 1
ok "no key, account or balance in the switch files" "$(cat "${D}"/trading/live_switch*.json* | grep -ciE 'key|account|balance|cash')" 0

echo "kill_all_osa: ${pass} passed, ${fail} failed"
[ ${fail} -eq 0 ]
