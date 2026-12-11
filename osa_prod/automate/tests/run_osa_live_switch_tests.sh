#!/bin/bash
# Tests of the safeguards (docs/safeguards.md) on a scratch data folder, no network, no key:
#   - cpp/bin/osa_live_switch_test (live_switch.h: the switch, the typed confirm, halt, the throttles, the gate log)
#   - osa_trader switch / halt and automate/osa_trader.sh switch / halt (status, the confirm, the node gate exit 4)
#   - live off by default: a live order command and a live read are refused before any broker is made
#   - kill_all_osa.sh turns every live switch off (switch-level kill)
#   - the logs hold no key, account number or balance
#   automate/tests/run_osa_live_switch_tests.sh

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

set -u
REPO=$(cd "$(dirname "$0")/../.." && pwd)
BIN=${OSA_TRADER_BIN:-${REPO}/cpp/bin/osa_trader}
UNIT=${OSA_LIVE_SWITCH_TEST_BIN:-${REPO}/cpp/bin/osa_live_switch_test}
W=$(mktemp -d "${TMPDIR:-/tmp}/osa_live_switch.XXXXXX") || exit 1
trap 'rm -rf "${W}"' EXIT
pass=0; fail=0
check() { if eval "$2"; then echo "ok   $1"; pass=$((pass + 1)); else echo "FAIL $1"; fail=$((fail + 1)); fi; }
for b in "${BIN}" "${UNIT}"; do [ -x "${b}" ] || { echo "FAIL ${b} is not built"; exit 1; }; done
D=${W}/data
mkdir -p ${D}/trading ${W}/home
printf '#!/bin/bash\nexit 0\n' > ${W}/gate_yes; printf '#!/bin/bash\nexit 1\n' > ${W}/gate_no; chmod +x ${W}/gate_yes ${W}/gate_no
# every run: a clean environment, the scratch data folder, a made-up key in the environment (it must never be logged)
E=(env -i HOME=${W}/home PATH=/usr/bin:/bin TZ=America/New_York OSA_DATA=${D} OSAdata=${D} OSA_UPLOAD=0
   OSA_DRCM_CLUSTER_INFO=${W}/no_cluster_info.sh DRTRADE_GATE=${W}/gate_yes OSA_NODE_GATED=1
   WEBULL_LIVE_APP_KEY=MADE-UP-LIVE-KEY-QQQ WEBULL_LIVE_APP_SECRET=MADE-UP-LIVE-SECRET-QQQ WEBULL_LIVE_ACCOUNT_ID=MADE-UP-ACCT-777)

# 1 the unit tests
OUT=$("${UNIT}" ${W}/unit 2>&1); rc=$?
echo "${OUT}" | sed 's/^/  unit: /' | grep -v '^  unit: ok'
check "osa_live_switch_test: $(echo "${OUT}" | tail -1)" '[ ${rc} -eq 0 ]'

# 2 live off by default (no file), paper on
OUT=$("${E[@]}" "${BIN}" switch status --json 2>&1)
check "switch status: every live switch off, paper on, no file needed" \
  '[ "$(jq -r "[.switches[].live] | unique | join(\",\")" <<< "${OUT}")" = off ] && [ "$(jq -r "[.switches[].paper] | unique | join(\",\")" <<< "${OUT}")" = on ]'
check "  the throttles: live tighter than paper" \
  '[ "$(jq -r ".limits.live.max_orders_minute < .limits.paper.max_orders_minute and .limits.live.max_opening_orders_day < .limits.paper.max_opening_orders_day" <<< "${OUT}")" = true ]'
OUT=$("${E[@]}" "${BIN}" cycle --mode live 2>&1); rc=$?
check "live off: osa_trader cycle --mode live is refused (the live switch), nothing sent" '[ ${rc} -ne 0 ] && grep -q "live switch of webull is off" <<< "${OUT}"'
OUT=$("${E[@]}" "${BIN}" status --mode live 2>&1); rc=$?
check "live off: even a read (status --mode live) is refused before the broker" '[ ${rc} -ne 0 ] && grep -q "nothing is sent to the live host, not even a read" <<< "${OUT}"'
OUT=$(printf '{"form": {}}' | "${E[@]}" "${BIN}" manual-submit --mode live 2>&1)
check "live off: a live manual ticket is refused" '! grep -q "\"ok\": *true" <<< "${OUT}"'

# 3 turning live on needs the typed confirm; down never does
OUT=$("${E[@]}" "${BIN}" switch webull --mode live --on 2>&1); rc=$?
check "switch webull --mode live --on without --confirm: REFUSED (exit 3)" '[ ${rc} -eq 3 ] && grep -q "REFUSED.*--confirm \"LIVE WEBULL\"" <<< "${OUT}"'
OUT=$("${E[@]}" "${BIN}" switch webull --mode live --on --confirm "LIVE ALPACA" 2>&1); rc=$?
check "  with the wrong confirm: REFUSED" '[ ${rc} -eq 3 ]'
check "  still off" '[ "$(jq -r ".switches.webull.live" <<< "$("${E[@]}" "${BIN}" switch status --json)")" = off ]'
OUT=$("${E[@]}" "${BIN}" switch webull --mode live --view --confirm "LIVE WEBULL" 2>&1); rc=$?
check "live view with the confirm: done, with the real-money warning" '[ ${rc} -eq 0 ] && grep -q "webull live: off -> view" <<< "${OUT}" && grep -q "real money" <<< "${OUT}"'
OUT=$("${E[@]}" "${BIN}" cycle --mode live 2>&1); rc=$?
check "live view: a live order command is still refused" '[ ${rc} -ne 0 ] && grep -q "live switch of webull is view" <<< "${OUT}"'
OUT=$("${E[@]}" "${BIN}" switch webull --mode live --off 2>&1); rc=$?
check "off needs no confirm" '[ ${rc} -eq 0 ] && grep -q "view -> off" <<< "${OUT}"'

# 4 the switch-level kill: halt, no confirm, logged; the shell wrapper and the node gate
"${E[@]}" "${BIN}" switch webull --mode live --on --confirm "LIVE WEBULL" > /dev/null
"${E[@]}" "${BIN}" switch alpaca --mode live --view --confirm "LIVE ALPACA" > /dev/null
OUT=$("${E[@]}" "${BIN}" halt 2>&1); rc=$?
check "osa_trader halt: every live switch off, no confirm" '[ ${rc} -eq 0 ] && grep -q "^HALTED" <<< "${OUT}" && [ "$("${E[@]}" "${BIN}" switch status --json | jq -r "[.switches[].live] | unique | join(\",\")")" = off ]'
check "  paper untouched by the default (live) halt" '[ "$("${E[@]}" "${BIN}" switch status --json | jq -r .switches.webull.paper)" = on ]'
mkdir -p ${D}/cores/cand1/trading
OUT=$("${E[@]}" "${BIN}" halt all --mode all --reason "test all" 2>&1); rc=$?
check "halt --mode all: paper off too, and a core root's paper switch" '[ ${rc} -eq 0 ] && [ "$("${E[@]}" "${BIN}" switch status --json | jq -r "[.switches[].paper] | unique | join(\",\")")" = off ] && [ "$(jq -r .switches.webull.paper ${D}/cores/cand1/trading/live_switches.json)" = off ]'
check "  both halts are in trading/live_switch_log.jsonl" '[ "$(grep -c "\"action\":\"halt\"" ${D}/trading/live_switch_log.jsonl)" -ge 2 ] && grep -q "test all" ${D}/trading/live_switch_log.jsonl'
OUT=$("${E[@]}" "${BIN}" switch webull --mode paper --on 2>&1); rc=$?
check "paper on again needs PAPER WEBULL" '[ ${rc} -eq 3 ] && grep -q "PAPER WEBULL" <<< "${OUT}"'
"${E[@]}" "${BIN}" switch webull --mode paper --on --confirm "PAPER WEBULL" > /dev/null
# the wrapper: straight to the program (no key loaded), exit 4 on a node the gate says is not active
mkdir -p ${W}/repo/automate ${W}/repo/bash/env ${W}/repo/cpp/bin
cp ${REPO}/automate/osa_trader.sh ${W}/repo/automate/
printf 'export OSAdata=${OSA_DATA}\n' > ${W}/repo/bash/env/set_vars.sh
ln -s "${BIN}" ${W}/repo/cpp/bin/osa_trader
for f in osa_keys.sh osa_trader_switches.sh osa_market_keys.sh; do : > ${W}/repo/automate/${f}; done     # no key here
OUT=$("${E[@]}" bash ${W}/repo/automate/osa_trader.sh switch status 2>&1); rc=$?
check "osa_trader.sh switch status (no key, no broker)" '[ ${rc} -eq 0 ] && grep -q "webull.*live off" <<< "${OUT}"'
OUT=$(env -i HOME=${W}/home PATH=/usr/bin:/bin OSA_DATA=${D} OSA_DRCM_CLUSTER_INFO=${W}/no_cluster_info.sh DRTRADE_GATE=${W}/gate_no bash ${W}/repo/automate/osa_trader.sh halt 2>&1); rc=$?
check "osa_trader.sh halt on a node the gate refuses: switches off locally, NOT ACTIVE, exit 4" '[ ${rc} -eq 4 ] && grep -q "^HALTED" <<< "${OUT}" && grep -q "NOT ACTIVE" <<< "${OUT}"'
OUT=$(env -i HOME=${W}/home PATH=/usr/bin:/bin OSA_DATA=${D} OSA_DRCM_CLUSTER_INFO=${W}/no_cluster_info.sh DRTRADE_GATE=${W}/gate_yes bash ${W}/repo/automate/osa_trader.sh halt 2>&1); rc=$?
check "osa_trader.sh halt on the active node: exit 0" '[ ${rc} -eq 0 ] && ! grep -q "NOT ACTIVE" <<< "${OUT}"'
# review 12/10 PI2-1: after the switches are off the live trader's kill cancels its working entries
check "  then the live trader's kill runs (cancels pass every switch level): kill switch tripped" 'grep -q "cancelling the live trader" <<< "${OUT}" && grep -q "trader: kill switch tripped" <<< "${OUT}" && [ -e ${D}/trading/KILL_live ]'
# 12/11 D1: the halt says how to resume live (unkill, then the switch's typed confirm)
check "  the halt names KILL_live and the resume steps (unkill --mode live, then the switch confirm)" 'grep -q "trips the live kill switch (trading/KILL_live)" <<< "${OUT}" && grep -q "KILL_live is tripped. To resume live: osa_trader.sh unkill --mode live" <<< "${OUT}" && grep -q "To resume live: osa_trader.sh unkill --mode live, then the switch with its typed confirm" <<< "${OUT}"'
rm -f ${D}/trading/KILL_live
OUT=$(env -i HOME=${W}/home PATH=/usr/bin:/bin OSA_DATA=${D} OSA_DRCM_CLUSTER_INFO=${W}/no_cluster_info.sh DRTRADE_GATE=${W}/gate_yes OSA_HALT_NO_CANCEL=1 bash ${W}/repo/automate/osa_trader.sh halt 2>&1); rc=$?
check "  OSA_HALT_NO_CANCEL=1 skips the cancel step" '[ ${rc} -eq 0 ] && ! grep -q "cancelling the live trader" <<< "${OUT}" && [ ! -e ${D}/trading/KILL_live ]'
OUT=$(env -i HOME=${W}/home PATH=/usr/bin:/bin OSA_DATA=${D} OSA_DRCM_CLUSTER_INFO=${W}/no_cluster_info.sh DRTRADE_GATE=${W}/gate_yes bash ${W}/repo/automate/osa_trader.sh halt --mode paper 2>&1); rc=$?
check "  a paper-only halt runs no live cancel step" '[ ${rc} -eq 0 ] && ! grep -q "cancelling the live trader" <<< "${OUT}" && ! grep -q "unkill" <<< "${OUT}" && grep -q "To resume paper" <<< "${OUT}"'
OUT=$("${E[@]}" "${BIN}" kill --mode live --reason "test kill at off" 2>&1); rc=$?
check "live off: osa_trader kill --mode live still runs (its broker is made at every level; only cancels can go)" '[ ${rc} -eq 0 ] && grep -q "kill switch tripped" <<< "${OUT}" && ! grep -q "not even a read" <<< "${OUT}"'
OUT=$("${E[@]}" "${BIN}" cycle --mode live 2>&1); rc=$?
check "  a live cycle is still refused at off" '[ ${rc} -ne 0 ] && grep -q "live switch of webull is off" <<< "${OUT}"'
rm -f ${D}/trading/KILL_live ${D}/trading/KILL

cp ${REPO}/automate/kill_all_osa.sh ${W}/repo/automate/
# 5 kill_all_osa.sh: the switch-level kill (every live switch off) after the kill files
"${E[@]}" "${BIN}" switch webull --mode live --view --confirm "LIVE WEBULL" > /dev/null
OUT=$("${E[@]}" OSA_KILL_ALL_NO_TRADER=1 OSA_TRADER_BIN=${BIN} bash ${REPO}/automate/kill_all_osa.sh --reason "test kill" 2>&1); rc=$?
check "kill_all_osa.sh: every live switch off too" '[ ${rc} -eq 0 ] && [ "$("${E[@]}" "${BIN}" switch status --json | jq -r .switches.webull.live)" = off ] && grep -q "switch: HALTED" <<< "${OUT}"'
check "  logged as a halt by kill_all_osa" 'grep -q "\"by\":\"kill_all_osa\"" ${D}/trading/live_switch_log.jsonl'
"${E[@]}" "${BIN}" switch webull --mode live --view --confirm "LIVE WEBULL" > /dev/null
OUT=$("${E[@]}" OSA_KILL_ALL_NO_TRADER=1 OSA_TRADER_BIN=${W}/no_such_program bash ${REPO}/automate/kill_all_osa.sh --reason "no program" 2>&1); rc=$?
check "kill_all_osa.sh without the program: the switch file itself (jq), every live switch off" '[ ${rc} -eq 0 ] && [ "$(jq -r .switches.webull.live ${D}/trading/live_switches.json)" = off ] && [ "$(jq -r .switches.alpaca.live ${D}/trading/live_switches.json)" = off ]'
OUT=$("${E[@]}" OSA_TRADER_BIN=${BIN} OSA_REPO=${W}/repo bash ${W}/repo/automate/kill_all_osa.sh --reason "no live" 2>&1)
check "kill_all_osa.sh with no live switch on: the trader step still runs (PI2-1: a halt leaves working orders)" 'grep -q "asking the live trader" <<< "${OUT}" && grep -q "trader: kill switch tripped" <<< "${OUT}"'

# 5b an AI core's live limits file (review 12/10 M1): the check runs with the limit keys only and a price (it threw
# AttributeError max_limit_drift_pct before, failing the whole live cycle); the core's own drift limit applies
RULES=${REPO}/cpp/bin/osa_trader_rules
if [ -x "${RULES}" ]; then
  ail() {   # ail CORE_SETTINGS LIMITS QTY LAST -> the reasons (| joined) or "error: ..."
    printf '{"fn": "risk.ai_limit_reasons", "args": {"settings": %s, "limits": %s, "settled_cash": 100000, "row": {"Stop_Exit": 4.5}, "intents": [{"ticker": "AIL", "leg": "b1", "side": "BUY", "order_type": "LIMIT", "quantity": %s, "limit_price": 5.0}], "records": [], "prices": {"AIL": %s}}}\n' \
      "$1" "$2" "$3" "$4" | "${RULES}" 2>&1 | jq -r 'if .ok then (.result | join("|")) else "error: " + .error end' 2>&1
  }
  r=$(ail '{}' '{"max_position_dollars": 1000}' 100 5.0)
  check "AI live limits: a limits-only file with a price: no error, within the limits" '[ -z "${r}" ]'
  r=$(ail '{}' '{"max_position_dollars": 400}' 100 5.0)
  check "  over the file's position limit: refused" 'grep -q "position limit" <<< "${r}" && ! grep -q "^error" <<< "${r}"'
  r=$(ail '{"max_limit_drift_pct": 2}' '{"max_position_dollars": 1000}' 100 4.8)
  check "  the core's own max_limit_drift_pct applies" 'grep -q "more than 2% above the last price" <<< "${r}"'
  r=$(ail '{}' '{"max_risk_per_trade": 40}' 100 5.0)
  check "  over the file's risk per trade: refused" 'grep -q "risk per trade limit" <<< "${r}"'
  # 12/11 D2 (replaces the M2 clamp): live + AI core + no hard limits file = the entry is refused, nothing clamped
  ale() {   # ale MODE AI STATE -> the refusal ("" = may go on)
    printf '{"fn": "risk.ai_live_entry_refusal", "args": {"mode": "%s", "ai": %s, "core": "aicore", "hard_path": "/d/cores/aicore/etc/live_safety_limits.json", "hard_state": "%s"}}\n' \
      "$1" "$2" "$3" | "${RULES}" 2>&1 | jq -r 'if .ok then .result else "error: " + .error end' 2>&1
  }
  r=$(ale live true missing)
  check "D2: live AI core, no hard limits file: entry refused (core, file, how to create it)" 'grep -q "^AI core aicore: live entry refused" <<< "${r}" && grep -q "/d/cores/aicore/etc/live_safety_limits.json is missing" <<< "${r}" && grep -q "Create it" <<< "${r}" && grep -q "max_position_dollars" <<< "${r}" && grep -q "no clamp" <<< "${r}"'
  r=$(ale live true unreadable)
  check "  a hard limits file that is not a JSON object: refused too" 'grep -q "is not a JSON object of limits" <<< "${r}"'
  r=$(ale live true ok)
  check "  with the file: no refusal here (the limits check decides)" '[ -z "${r}" ]'
  r1=$(ale paper true missing); r2=$(ale virtual true missing); r3=$(ale dry_run true missing)
  check "  virtual, paper and dry_run unchanged: never refused by this rule" '[ -z "${r1}${r2}${r3}" ]'
  r=$(ale live false missing)
  check "  a rule core (not AI) in live: not refused by this rule" '[ -z "${r}" ]'
  check "  exits, stops, cancels and flattens never ask: only the entry path calls the AI live limits" '[ "$(grep -l "ai_live_limits(" ${REPO}/cpp/osa_trader/*.inc ${REPO}/cpp/osa_trader/*.h | xargs -n1 basename | tr "\n" " ")" = "trader_enter_main.inc " ]'
else
  check "AI live limits: ${RULES} is built" 'false'
fi

# 6 no telemetry: no key, account number or balance in any log the switches and the gate write
LOGS=$(find ${D} ${W}/unit -name '*.jsonl' -type f -exec cat {} + 2>/dev/null)
check "the logs exist" '[ -n "${LOGS}" ]'
check "no key, account number or balance in the logs" '! grep -q "MADE-UP\|ACCT-\|12345.67\|account\|balance\|cash" <<< "${LOGS}"'

echo "== ${pass} passed, ${fail} failed"
[ ${fail} -eq 0 ]
