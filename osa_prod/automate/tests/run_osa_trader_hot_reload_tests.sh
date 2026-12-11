#!/bin/bash
# Tests of the trader's hot reload (cpp/osa_trader/hot_reload.h, the twin of osa_public's hot_reload.py
# note_trade_settings / trade_settings_fallback / changed_key_errors and broker/cli.py load_profile) through
# cpp/bin/osa_trader report on a scratch data root (the ledgers only: no broker, no network): the first load is
# recorded and kept as the last good copy; an edit is logged "settings reloaded" with old -> new; a broken file and a
# changed key of the wrong kind use the last good copy (paper) and are recorded; live refuses as before.
# osa_param_check (when built) then sees nothing pending after a load.

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

set -u
REPO=$(cd "$(dirname "$0")/../.." && pwd)
BIN=${REPO}/cpp/bin/osa_trader
T=$(mktemp -d)
trap 'rm -rf "${T}"' EXIT
pass=0; fail=0
ok() { if [ "$2" == "$3" ]; then echo "ok   $1"; pass=$((pass + 1)); else echo "FAIL $1: got '$2', want '$3'"; fail=$((fail + 1)); fi; }
[ -x "${BIN}" ] || { echo "FAIL ${BIN} is not built"; exit 1; }
D=${T}/d
mkdir -p ${D}/trading
TS=${D}/trading/trade_settings_paper.json
HR=${D}/var/hot_reload
run() { (cd ${T} && env -i HOME=${T} PATH=/usr/bin:/bin TZ=America/New_York OSA_DATA=${D} OSA_UPLOAD=0 ${BIN} "$@" > ${T}/out 2> ${T}/err); echo $?; }
lines() { [ -f "$1" ] && wc -l < "$1" | tr -d ' ' || echo 0; }

echo '{"max_position_dollars": 500}' > ${TS}
ok "first load: report runs" "$(run report --mode paper)" 0
ok "first load: one record" "$(lines ${HR}/loads.jsonl)" 1
ok "first load: start record, ok" "$(jq -r '[.start, .ok, .source] | map(tostring) | join(" ")' ${HR}/loads.jsonl)" "true true trade_settings"
ok "first load: the process" "$(jq -r .process ${HR}/loads.jsonl)" "trader report (paper)"
ok "first load: sha256 prefix" "$(jq -r .sha ${HR}/loads.jsonl)" "$(sha256sum ${TS} | cut -c1-16)"
ok "first load: state file" "$(ls ${HR}/state | grep -c '^trader__')" 1
ok "first load: last good copy" "$(cat ${HR}/last_good/*.json)" '{"max_position_dollars": 500}'
ok "first load: no reload line" "$(grep -c 'settings reloaded' ${T}/err)" 0
ok "same file again: no new record" "$(run report --mode paper; lines ${HR}/loads.jsonl)" "0
1"

echo '{"max_position_dollars": 600}' > ${TS}
ok "edit: report runs" "$(run report --mode paper)" 0
ok "edit: the reload line" "$(grep -c 'settings reloaded (trade_settings, .*) by trader report (paper) pid [0-9]*: max_position_dollars 500 -> 600' ${T}/err)" 1
ok "edit: recorded old -> new" "$(tail -1 ${HR}/loads.jsonl | jq -c .changed)" '{"max_position_dollars":[500,600]}'
ok "edit: the last good copy follows" "$(cat ${HR}/last_good/*.json)" '{"max_position_dollars": 600}'

echo '{"max_position_dollars": 700,' > ${TS}
ok "broken file, paper: report still runs" "$(run report --mode paper)" 0
ok "broken file: the NOT reloaded line" "$(grep -c 'settings NOT reloaded (trade_settings, .*this run uses the last good copy' ${T}/err)" 1
ok "broken file: a failed record" "$(tail -1 ${HR}/loads.jsonl | jq -r '.ok')" false
ok "broken file: the last good copy is kept" "$(cat ${HR}/last_good/*.json)" '{"max_position_dollars": 600}'
echo '{"max_position_dollars": 700,' > ${D}/trading/trade_settings_live.json
ok "broken live profile: refused as before (no last good copy for live)" "$(run report --mode live)" 2
rm -f ${D}/trading/trade_settings_live.json

echo '{"max_position_dollars": "lots"}' > ${TS}
ok "a number given a word: report runs" "$(run report --mode paper)" 0
ok "a number given a word: held back" "$(grep -c "max_position_dollars: 'lots' is not a number - this run uses the last good copy" ${T}/err)" 1

echo '{"max_position_dollars": 650}' > ${TS}
run report --mode paper > /dev/null
ok "fixed: recorded as a load from the last good values" "$(tail -1 ${HR}/loads.jsonl | jq -c '[.ok, .changed]')" '[true,{"max_position_dollars":[600,650]}]'
if [ -x ${REPO}/cpp/bin/osa_param_check ]; then
    ok "osa_param_check: nothing pending after the load" "$(env -i HOME=${T} PATH=/usr/bin:/bin OSA_DATA=${D} OSA_REPO=${T}/norepo ${REPO}/cpp/bin/osa_param_check check --core public --data ${D} --no-code | tail -1)" "RESTART NEEDED: none"
fi
echo "trader hot reload: ${pass} passed, ${fail} failed"
[ ${fail} -eq 0 ]
