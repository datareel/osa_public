#!/bin/bash
#
# run_osa_screener_tests.sh - python/osa_screener/osa_screener.py on a scratch data root with a fake `claude`
# (no AI call, no feed call): init, set-primary / revert, new (options merged), the AI tick in both modes (refused
# settings, the hold window, approve / auto), the schedule slots. Exit 0 when every check passes.
# DEV twin of osa_prod automate/tests/run_osa_screener_tests.sh, plus the DEV roots: osa_public's own screener root
# by default, production's screeners written only with flags/writers/osa_screeners. Offline: no network, no AI call.

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

REPO=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
T=$(mktemp -d)
trap 'rm -rf "${T}"' EXIT
FAIL=0
ok() { echo "ok   $1"; }
bad() { echo "FAIL $1"; FAIL=1; }
check() { if eval "$2"; then ok "$1"; else bad "$1"; fi; }

D=${T}/data
mkdir -p ${D}/etc/osa_sip_manager ${D}/cores/personal ${D}/var/osa_agent_learning ${D}/var/osa_sip_run_cpp/driver/20261202_100000/inputs ${T}/bin
echo '{"extra_args": ["--no-tech-gate", "--alpaca-gainers", "--gainers-min-price", "0.01"]}' > ${D}/etc/osa_sip_manager/config.json
echo '{"name": "personal", "sip_settings": ["--no-tech-gate"]}' > ${D}/cores/personal/core.json
cat > ${D}/var/osa_sip_run_cpp/driver/20261202_100000/inputs/gainers.csv <<'EOF'
Ticker,Price,Change,Avg_Volume,Market_Cap,Rel_Volume,Source,Dollar_Volume,Spread_Pct
AAA,0.50,0.80,5000000,10000000,3,Finviz gainers,,
BBB,2.50,0.40,800000,40000000,2,Finviz gainers,,
CCC,12.00,0.15,3000000,900000000,2,Finviz gainers,,
DDD,55.00,0.08,9000000,9000000000,1.5,Finviz gainers,,
EOF
echo 'Ticker,Price,Change,Avg_Volume,Market_Cap,Rel_Volume,Source' > ${D}/var/osa_sip_run_cpp/driver/20261202_100000/inputs/universe.csv
cat > ${T}/bin/claude <<'EOF'
#!/bin/bash
dec=$(echo "$2" | grep -o 'Write your decision as JSON to [^ ]* and' | awk '{print $7}')
echo "${FAKE_DECISION}" > "${dec}"
echo '{"total_cost_usd": 0.05}'
EOF
chmod +x ${T}/bin/claude
export PATH=${T}/bin:${PATH}
# the tool's own environment: never the real data roots, never the real osa_proc
export OSAdata=${T}/unused OSA_DATA=${T}/unused OSA_DEV_DATA=${T}/unused_dev OSA_FLAGS_DIR=${T}/unused/flags
unset OSA_CORE_MAIN_DATA OSA_DATA_UPDATER
P="python3 ${REPO}/python/osa_screener/osa_screener.py --data ${D} --repo ${REPO}"
nohold() { python3 -c "import json,sys;f=sys.argv[1];d=json.load(open(f));d['ai']['hold']=[];json.dump(d,open(f,'w'))" ${D}/etc/osa_screeners/primary.json; }
args() { ${P} args | tr '\n' ' '; }

${P} init > /dev/null
check "init makes standard, personal, primary" "[ -f ${D}/etc/osa_screeners/standard.json ] && [ -f ${D}/etc/osa_screeners/personal.json ] && [ -f ${D}/etc/osa_screeners/primary.json ]"
check "standard = the config extra_args" "[ \"\$(args)\" == '--no-tech-gate --alpaca-gainers --gainers-min-price 0.01 ' ]"
check "init never overwrites" "${P} init | grep -q 'nothing'"
${P} validate > /dev/null; check "validate ok" "[ $? -eq 0 ]"

${P} new liquid -- --gainers-min-price 3 --min-avg-volume 500000 > /dev/null
${P} set-primary liquid > /dev/null
check "new merges options (no duplicates)" "[ \"\$(args)\" == '--no-tech-gate --alpaca-gainers --gainers-min-price 3 --min-avg-volume 500000 ' ]"
check "preview drops the sub-\$3 rows" "${P} preview | python3 -c 'import json,sys;d=json.load(sys.stdin);sys.exit(0 if d[\"by_price\"][\"under_1\"]==0 and d[\"by_price\"][\"1_to_3\"]==0 and d[\"stocks\"]==2 else 1)'"
${P} revert > /dev/null
check "revert goes back to standard" "${P} list | grep -q '^\* standard '"
check "a bad option is refused" "! ${P} new broken -- --no-such-option 1 2> /dev/null"

# suggestions (mode fixed): nothing new -> no AI run
${P} ai-tick --now > ${T}/out.txt
check "no new suggestions: no AI run" "grep -q 'no new screener suggestions' ${T}/out.txt && [ ! -d ${D}/var/osa_screeners/ai ]"
echo '{"time": "2026-12-02T09:37:51", "core": "ai_core_a", "suggestion": "price floor", "reason": "micro caps lose"}' >> ${D}/var/osa_agent_learning/screener_suggestions.jsonl
FAKE_DECISION='{"changes": {"gainers_min_price": 3, "candidates": 99}, "reason": "micro caps lose"}' ${P} ai-tick --now > ${T}/out.txt
check "the AI may not set a manager count" "grep -q 'candidates: not a screen filter' ${T}/out.txt"
check "approve mode queues the change" "${P} pending | grep -q 'gainers_min_price'"
check "the primary did not change while pending" "${P} list | grep -q '^\* standard '"
check "the screener AI cost is in its own folder" "cat ${D}/var/osa_screeners/ai/*/costs.jsonl | grep -q 0.05"
ID=$(ls ${D}/var/osa_screeners/pending | head -1 | sed 's/.json$//')
${P} approve ${ID} > /dev/null
check "approve makes a new primary" "[ \"\$(args)\" == '--no-tech-gate --alpaca-gainers --gainers-min-price 3 ' ] && ${P} list | grep -q '^\* standard_'"
check "an approved suggestion cannot be approved again" "! ${P} approve ${ID} 2> /dev/null"

# auto mode
${P} suggestions auto > /dev/null
nohold
echo '{"time": "2026-12-02T09:50:00", "core": "ai_core_b", "suggestion": "volume", "reason": "thin books"}' >> ${D}/var/osa_agent_learning/screener_suggestions.jsonl
FAKE_DECISION='{"changes": {"min_avg_volume": 2000000}, "reason": "thin books"}' ${P} ai-tick --now > /dev/null
check "auto applies at once" "args | grep -q -- '--min-avg-volume 2000000'"

# AI-owned primary
${P} mode ai > /dev/null
FAKE_DECISION='{"settings": {"include_etfs": true, "gainers_min_price": "x"}, "description": "liquid gappers", "reason": "test"}' ${P} ai-tick --now > ${T}/out.txt
check "a bad AI value is refused, the good one applied" "grep -q 'gainers_min_price: a number' ${T}/out.txt && args | grep -q -- '--include-etfs'"
check "the AI screener is the primary, owned by the AI core" "${P} list | grep -E -q '^\* ai_ai_core_a_[0-9_]+ +ai_core_a'"
FAKE_DECISION='{"settings": {}, "reason": "keep"}' ${P} ai-tick --now > ${T}/out.txt
check "an empty AI decision keeps the primary" "grep -q 'kept the primary' ${T}/out.txt"
touch ${D}/var/osa_screeners/x; mkdir -p ${D}/cores/ai_core_a/agent; touch ${D}/cores/ai_core_a/agent/KILL
${P} ai-tick --now > ${T}/out.txt
check "the core's KILL switch stops the screener AI" "grep -q 'KILL' ${T}/out.txt"
rm -f ${D}/cores/ai_core_a/agent/KILL

# the cost cap
python3 -c "import json,sys;f=sys.argv[1];d=json.load(open(f));d['ai']['max_cost_usd_per_day']=0.01;json.dump(d,open(f,'w'))" ${D}/etc/osa_screeners/primary.json
${P} ai-tick --now > ${T}/out.txt
check "the daily cost cap stops the AI" "grep -q 'cost cap' ${T}/out.txt"

# the schedule
python3 -I - "${REPO}" <<'EOF' && ok "schedule slots (times, 24x7 window, hold)" || bad "schedule slots"
import sys, datetime as dt
sys.path.insert(0, sys.argv[1] + '/python/osa_screener')
import osa_screener as o
tz = dt.datetime.now().astimezone().tzinfo
ai = {'times': ['08:00', '20:00'], 'hold': [['09:30', '16:00']], 'days': 'all'}
w = lambda h, m, st={}, a=ai, d=2: o.due_slot(a, st, dt.datetime(2026, 12, d, h, m, tzinfo=tz))
assert w(8, 5) == 'time 08:00'
assert w(8, 5, {'slots': {'time 08:00': '2026-12-02'}}) == ''
assert w(9, 5) == '' and w(20, 59) == 'time 20:00' and w(21, 0) == ''
a2 = {'windows': [['00:00', '24:00', 60]], 'hold': [['09:30', '16:00']]}
assert w(11, 0, a=a2, d=5) == 'window 00:00-24:00'      # Saturday: no hold
assert w(11, 0, a=a2, d=2) == ''                         # Wednesday session: hold
assert w(8, 0, {'last_run': 9e18}, a=a2) == ''           # every 60 min
EOF

# DEV roots (osa_public): its own root by default; production's screeners are read, written only with the flag
M=${T}/main; V=${T}/dev
mkdir -p ${M}/flags/writers
cp -r ${D}/etc ${M}/etc
DEV="env OSA_DATA_UPDATER=osa_public OSAdata=${M} OSA_DATA=${M} OSA_DEV_DATA=${V} OSA_FLAGS_DIR=${M}/flags python3 ${REPO}/python/osa_screener/osa_screener.py --repo ${REPO}"
PRIMARY_BEFORE=$(cat ${M}/etc/osa_screeners/primary.json)
${DEV} init > ${T}/out.txt
check "DEV init copies production's screeners into its own root" "grep -q 'from production' ${T}/out.txt && [ -f ${V}/etc/osa_screeners/primary.json ] && [ -f ${V}/etc/osa_screeners/standard.json ]"
${DEV} set-primary standard > /dev/null
check "DEV set-primary changes its own root only" "grep -q '\"primary\": \"standard\"' ${V}/etc/osa_screeners/primary.json && [ \"\$(cat ${M}/etc/osa_screeners/primary.json)\" == \"\${PRIMARY_BEFORE}\" ]"
check "DEV may not write production's screeners without the flag" "! ${DEV} --data ${M} set-primary standard 2> ${T}/err.txt && grep -q 'writers/osa_screeners' ${T}/err.txt"
check "DEV reads production's screeners without the flag" "${DEV} --data ${M} list | grep -q '^\* '"
echo osa_public > ${M}/flags/writers/osa_screeners
check "with the flag, DEV writes the main root" "${DEV} set-primary standard > /dev/null && grep -q '\"primary\": \"standard\"' ${M}/etc/osa_screeners/primary.json"

[ ${FAIL} -eq 0 ] && echo "all osa_screener tests passed" || echo "osa_screener tests FAILED"
exit ${FAIL}
