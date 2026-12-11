#!/bin/bash
# Tests of runner_first_pullback (cpp/osa_trader/runner.h first_pullback / first_pullback_levels / first_pullback_mode,
# 12/08): the runner entry that does not need a new session high, through cpp/bin/osa_trader_rules (pure calls, no
# data, no network), and the trade settings check of its keys through cpp/bin/osa_trader report on a scratch data root.
#
#   automate/tests/run_osa_trader_runner_pullback_tests.sh            (OSA_TEST_BIN=<dir> to test another build's bin)

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

set -u
REPO=$(cd "$(dirname "$0")/../.." && pwd)
BIN=${OSA_TEST_BIN:-${REPO}/cpp/bin}
RULES=${BIN}/osa_trader_rules
T=$(mktemp -d)
trap 'rm -rf "${T}"' EXIT
pass=0; fail=0
ok() { if [ "$2" == "$3" ]; then echo "ok   $1"; pass=$((pass + 1)); else echo "FAIL $1: got '$2', want '$3'"; fail=$((fail + 1)); fi; }
[ -x "${RULES}" ] || { echo "FAIL ${RULES} is not built"; exit 1; }
export OSA_ALERT_MAIL_CMD=/bin/true OSA_ALERT_PUSH_CMD=/bin/true OSA_ALERT_DISABLE=1

# one call: fn, args JSON -> the result JSON (compact)
call() { echo "{\"fn\": \"$1\", \"args\": $2}" | ${RULES} | jq -c 'if .ok then .result else {error: .error} end'; }

# a 04:00 gapper: previous close 1.00, high 2.00 in the first bar (+100%), a pullback to 1.55 (45% of the run), then a
# green bar over the bar before's high: the turn. 200,000 shares a bar: about $1.4M traded.
D=2026-12-08
B0="[\"${D}T04:00:00\", 1.50, 2.00, 1.50, 1.90, 200000]"
B1="[\"${D}T04:05:00\", 1.90, 1.92, 1.65, 1.70, 200000]"
B2="[\"${D}T04:10:00\", 1.70, 1.72, 1.55, 1.60, 200000]"
B3="[\"${D}T04:15:00\", 1.60, 1.76, 1.58, 1.75, 200000]"
S='{"runner_first_pullback": "on", "runner_buy_pad_pct": 0.2}'
R=$(call runner.first_pullback "{\"bars\": [${B0}, ${B1}, ${B2}, ${B3}], \"ref\": 1.0, \"settings\": ${S}}")
ok "turn: an entry read" "$(echo "${R}" | jq -r '.[1]')" ""
ok "turn: trigger, low, high, run, pullback" "$(echo "${R}" | jq -r '.[0] | [.trigger, .low, .high, .run_pct, .pullback_pct, .bars_since_high, .held_bars] | map(tostring) | join(" ")')" "turn 1.55 2.0 100.0 45.0 3 1"
READ=$(echo "${R}" | jq -c '.[0]')
L=$(call runner.first_pullback_levels "{\"read\": ${READ}, \"settings\": ${S}}")
ok "levels: no refusal" "$(echo "${L}" | jq -r '.[1]')" ""
ok "levels: buy 0.2% over the last, stop 1% under the low, Target 1 at 2R (cents)" "$(echo "${L}" | jq -r '.[0] | [.Buy_Start, .Stop_Exit, .Sell_Target_1, .Reward_Risk, .Model] | map(tostring) | join(" ")')" "1.75 1.53 2.19 2.0 runner_hod"
ok "levels: the wide stop is kept (12.6% > max_stop_pct 6)" "$(echo "${L}" | jq -r '.[0].Runner_FP_Stop_Pct')" "12.57"
L=$(call runner.first_pullback_levels "{\"read\": ${READ}, \"settings\": {\"runner_fp_max_stop_pct\": 10}}")
ok "levels: a stop past runner_fp_max_stop_pct refuses" "$(echo "${L}" | jq -r '.[1]')" "first pullback: the stop 1.53 is 12.6% under the buy 1.75 (runner_fp_max_stop_pct 10)"
L=$(call runner.first_pullback_levels "{\"read\": ${READ}, \"settings\": {\"runner_fp_target_r\": 1}}")
ok "levels: runner_fp_target_r 1" "$(echo "${L}" | jq -r '.[0].Sell_Target_1')" "1.97"

why() { call runner.first_pullback "{\"bars\": [$1], \"ref\": $2, \"settings\": $3}" | jq -r '.[1]'; }
ok "small run refuses" "$(why "${B0}, ${B1}, ${B2}, ${B3}" 1.8 "${S}")" "first pullback: the run to the high 2 is +11%, under 30%"
ok "the high on the last bar: no pullback yet" "$(why "${B1}, ${B2}, [\"${D}T04:15:00\", 1.6, 2.1, 1.6, 2.05, 200000]" 1.0 "${S}")" "first pullback: the last bar made the session high (no pullback yet)"
ok "a deep fade is a failed run" "$(why "${B0}, ${B1}, [\"${D}T04:10:00\", 1.7, 1.72, 1.20, 1.25, 200000], [\"${D}T04:15:00\", 1.25, 1.40, 1.24, 1.38, 200000]" 1.0 "${S}")" "first pullback: pulled back 80% of the run, over 60% (the run failed)"
ok "a shallow dip waits" "$(why "${B0}, [\"${D}T04:05:00\", 1.9, 1.95, 1.85, 1.88, 200000], [\"${D}T04:10:00\", 1.88, 1.97, 1.87, 1.96, 200000]" 1.0 "${S}")" "first pullback: pulled back 15% of the run, under 20%"
ok "a new low on the last bar has not held" "$(why "${B0}, ${B1}, [\"${D}T04:10:00\", 1.70, 1.80, 1.55, 1.78, 200000]" 1.0 "${S}")" "first pullback: the low 1.55 held 0 bars, under 1"
ok "a red last bar waits" "$(why "${B0}, ${B1}, ${B2}, [\"${D}T04:15:00\", 1.65, 1.66, 1.58, 1.62, 200000]" 1.0 "${S}" | grep -c "^first pullback: waiting for a green bar over the bar before's high or a VWAP reclaim (low 1.55, 45% of the run)$")" 1
ok "too little money traded" "$(why "${B0}, ${B1}, ${B2}, ${B3}" 1.0 '{"runner_fp_min_dollar_volume": 5000000}')" 'first pullback: $1,390,000 traded this session, under $5,000,000'
ok "the high too long ago" "$(why "${B0}, ${B1}, ${B2}, ${B3}" 1.0 '{"runner_fp_max_bars_since_high": 2}')" "first pullback: the high was 3 bars ago (runner_fp_max_bars_since_high 2)"
ok "two bars of hold needed" "$(why "${B0}, ${B1}, ${B2}, ${B3}" 1.0 '{"runner_fp_hold_bars": 2}')" "first pullback: the low 1.55 held 1 bars, under 2"

# the VWAP reclaim: a green close over the VWAP after a close under it, not over the bar before's high
V0="[\"${D}T04:00:00\", 1.00, 1.60, 1.00, 1.50, 100000]"
V1="[\"${D}T04:05:00\", 1.50, 1.52, 1.26, 1.30, 400000]"
V2="[\"${D}T04:10:00\", 1.30, 1.36, 1.25, 1.27, 400000]"
V3="[\"${D}T04:15:00\", 1.26, 1.34, 1.26, 1.33, 400000]"
VW='{"runner_fp_trigger": "vwap"}'
R=$(call runner.first_pullback "{\"bars\": [${V0}, ${V1}, ${V2}, ${V3}], \"ref\": 1.0, \"settings\": ${VW}}")
ok "vwap reclaim: an entry read" "$(echo "${R}" | jq -r '[.[1], .[0].trigger] | join("|")')" "|vwap"
ok "vwap reclaim: not a turn (trigger turn waits)" "$(why "${V0}, ${V1}, ${V2}, ${V3}" 1.0 '{"runner_fp_trigger": "turn"}' | grep -c "^first pullback: waiting for a green bar over the bar before's high (low")" 1

ok "mode: default off" "$(call runner.first_pullback_mode '{"settings": {}}')" '"off"'
ok "mode: shadow" "$(call runner.first_pullback_mode '{"settings": {"runner_first_pullback": "Shadow"}}')" '"shadow"'
ok "mode: true is on" "$(call runner.first_pullback_mode '{"settings": {"runner_first_pullback": true}}')" '"on"'
ok "mode: a bad word is off" "$(call runner.first_pullback_mode '{"settings": {"runner_first_pullback": "maybe"}}')" '"off"'

# the trade settings: the entry type is one entry_types_off knows; the mode and trigger words are checked
if [ -x "${BIN}/osa_trader" ]; then
    D2=${T}/d
    mkdir -p ${D2}/trading
    run() { (cd ${T} && env -i HOME=${T} PATH=/usr/bin:/bin TZ=America/New_York OSA_DATA=${D2} OSA_UPLOAD=0 ${BIN}/osa_trader report --mode paper > ${T}/out 2> ${T}/err); echo $?; }
    echo '{"entry_types_off": "news_slot,runner_pullback,surge_slot,runner_first_pullback", "runner_first_pullback": "shadow"}' > ${D2}/trading/trade_settings_paper.json
    ok "settings: entry_types_off takes runner_first_pullback" "$(run)" 0
    rm -rf ${D2}/var
    echo '{"runner_first_pullback": "maybe"}' > ${D2}/trading/trade_settings_paper.json
    run > /dev/null
    ok "settings: a bad mode is refused" "$(cat ${T}/out ${T}/err | grep -c 'runner_first_pullback must be off, shadow or on')" 1
fi
echo "runner first pullback: ${pass} passed, ${fail} failed"
[ ${fail} -eq 0 ]
