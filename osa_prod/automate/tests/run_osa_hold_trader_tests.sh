#!/bin/bash
# The C++ hold trader (cpp/osa_trader/hold_trader.h, cpp/bin/osa_hold_trader) against osa_public's broker/hold.py and
# hold_replay.py (the development version) on the same plan books and bars: book.json, the day ledgers, the virtual
# account (or the dry-run orders), every step's result, and the replay command's results.json / results.csv /
# summary.txt must be byte-equal (the work folder's path normalised). Scripts (automate/tests/hold_trader/
# make_scripts.py): the hand made cases of osa_public's tests/test_hold_trader.py and the plan books the real TAM and
# FAM models write on osa_public's offline fixtures, traded over two weeks of bars, and the production plan books of
# 11/23 (hold_trader/real/, copied read-only) on bars made around their levels. Scratch folders only.
#   OSA_PARITY_DEV=~/git/osa_public automate/tests/run_osa_hold_trader_tests.sh

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

HERE=$(cd "$(dirname "$0")" && pwd)
REPO=$(cd "${HERE}/../.." && pwd)
export OSA_KEYS_DB=/nonexistent/osa_test_keys.ehd   # never the person's own key store
BIN=${OSA_HOLD_TRADER_BIN:-${REPO}/cpp/bin/osa_hold_trader}
DEV=${OSA_PARITY_DEV:-${HOME}/git/osa_public}          # the Python reference: an osa_public checkout
PY=${DEV}/python
[ -x "${BIN}" ] || { echo "FAIL no ${BIN}: build cpp first (make -C cpp/build osa_hold_trader)"; exit 1; }
[ -f "${PY}/osa_sip/osa_sip/broker/hold.py" ] || { echo "FAIL set OSA_PARITY_DEV to an osa_public checkout with broker/hold.py"; exit 1; }
W=$(mktemp -d)
trap 'rm -rf "${W}"' EXIT
export TZ=America/New_York
unset OSA_TRADING_DISABLED OSA_TAM_CORE OSA_FAM_CORE
pass=0; fail=0
norm() { find "$1" -type f -exec sed -i "s#$2#WORK#g" {} +; }
names=$(PYTHONPATH="${PY}/osa_sip" python3 "${HERE}/hold_trader/make_scripts.py" "${W}/scripts" "${PY}" 2>"${W}/make.err") \
    || { echo "FAIL make_scripts.py"; tail -5 "${W}/make.err"; exit 1; }
for n in ${names}; do
  f=${W}/scripts/${n}.json
  PYTHONPATH="${PY}/osa_sip" python3 "${HERE}/hold_trader/hold_parity.py" "${f}" "${W}/py/${n}" 2>"${W}/py_${n}.err" \
    || { echo "FAIL ${n}: the Python side failed"; tail -3 "${W}/py_${n}.err"; fail=$((fail+1)); continue; }
  "${BIN}" script "${f}" "${W}/c/${n}" 2>"${W}/c_${n}.err" || { echo "FAIL ${n}: the C++ side failed"; tail -3 "${W}/c_${n}.err"; fail=$((fail+1)); continue; }
  norm "${W}/py/${n}" "${W}/py/${n}"; norm "${W}/c/${n}" "${W}/c/${n}"
  if diff -r "${W}/py/${n}" "${W}/c/${n}" >"${W}/d_${n}.txt"; then
    led=$(cat "${W}/py/${n}"/data/trading/webull/*/hold_*/20*.jsonl 2>/dev/null | wc -l)
    fills=$(cat "${W}/py/${n}"/data/trading/webull/*/hold_*/20*.jsonl 2>/dev/null | grep -c '"status": "FILLED"')
    echo "ok   ${n}: equal ($(wc -l < "${W}/py/${n}/out.jsonl") steps, ${led} ledger lines, ${fills} fills)"; pass=$((pass+1))
  else
    echo "FAIL ${n}: differs"; head -16 "${W}/d_${n}.txt" | cut -c1-300; fail=$((fail+1))
  fi
done
# the replay command on the recorded plan books (a data root and a bars file), both sides
for spec in recorded:tam recorded:fam real:tam real:fam; do
  kind=${spec%%:*}; m=${spec##*:}
  n=replay_${kind}_${m}
  root=${W}/scripts/${kind}_${m}_root; bars=${W}/scripts/${kind}_${m}_bars.json
  if [ ${kind} = real ]; then from=2026-10-26; to=2026-11-20; else from=2026-10-23; to=2026-11-06; fi
  PYTHONPATH="${PY}/osa_sip" python3 "${PY}/osa_sip/osa_sip_trader.py" hold replay --model ${m} --data-dir "${root}" --from ${from} \
      --to ${to} --out "${W}/py/${n}" --bars-file "${bars}" --log-level ERROR >"${W}/py/${n}.out" 2>"${W}/py_${n}.err" \
    || { echo "FAIL ${n}: the Python side failed"; tail -3 "${W}/py_${n}.err"; fail=$((fail+1)); continue; }
  "${BIN}" replay --model ${m} --data-dir "${root}" --from ${from} --to ${to} --out "${W}/c/${n}" --bars-file "${bars}" \
      >"${W}/c/${n}.out" 2>"${W}/c_${n}.err" || { echo "FAIL ${n}: the C++ side failed"; tail -3 "${W}/c_${n}.err"; fail=$((fail+1)); continue; }
  norm "${W}/py/${n}" "${W}/py/${n}"; norm "${W}/c/${n}" "${W}/c/${n}"
  sed -i "s#${W}/py/${n}#WORK#g" "${W}/py/${n}.out"; sed -i "s#${W}/c/${n}#WORK#g" "${W}/c/${n}.out"
  if diff -r "${W}/py/${n}" "${W}/c/${n}" >"${W}/d_${n}.txt" && diff "${W}/py/${n}.out" "${W}/c/${n}.out" >>"${W}/d_${n}.txt"; then
    echo "ok   ${n}: equal ($(head -1 "${W}/py/${n}/summary.txt"))"; pass=$((pass+1))
  else
    echo "FAIL ${n}: differs"; head -16 "${W}/d_${n}.txt" | cut -c1-300; fail=$((fail+1))
  fi
done
# a Claude_AI hold core's agent run (cpp/bin/osa_hold_agent against `osa_sip_trader.py hold agent`): the context, the
# decision as the fake claude (agent_runner/fake_claude, never a model call) writes it, the run's JSON and exit code,
# decisions.jsonl; runs.log is the wall clock's (only its presence is compared)
AGENT=${REPO}/cpp/bin/osa_hold_agent
FAKE=${W}/fakebin
mkdir -p "${FAKE}" && ln -s "${HERE}/agent_runner/fake_claude" "${FAKE}/claude"
if [ -x "${AGENT}" ]; then
  cat > "${W}/dec_entry.json" <<'JSON'
{"schema": "hold_entry_review/1", "day": "@DAY@", "model": "tam", "side": "long", "context": "@CONTEXT@", "tickers": {"KO": {"hold": true, "reason": "earnings"}, "MSFT": {"size_factor": 2.5}}}
JSON
  cat > "${W}/dec_pick.json" <<'JSON'
{"schema": "hold_pick_review/1", "day": "@DAY@", "model": "tam", "side": "long", "context": "@CONTEXT@", "keep": ["KO", "MSFT", "NEW"], "drop": [{"ticker": "nvda", "reason": "extended"}]}
JSON
  for side in py c; do
    r=${W}/agent_${side}; mkdir -p "${r}/cores/hold/tam"
    cp -r "${W}/scripts/recorded_tam_root" "${r}/cores/hold/tam/claude_ai"
    echo '{"agent": {"enabled": true}}' > "${r}/cores/hold/tam/claude_ai/trading/hold_settings_tam.json"
  done
  k=0
  while read -r point now dec delay core; do
    k=$((k+1)); n=agent_run_${k}_${point}_${core}
    for side in py c; do
      r=${W}/agent_${side}
      if [ ${side} = py ]; then cmd=(python3 "${PY}/osa_sip/osa_sip_trader.py" hold agent); else cmd=("${AGENT}"); fi
      # OSA_DEV_DATA (12/05): osa_public keeps its DEV hold cores under its own data root since 12/04; the case's root stands for it
      env -i PATH="${FAKE}:/usr/bin:/bin" HOME="${W}" OSA_DEV_DATA="${r}" TZ=America/New_York PYTHONPATH="${PY}/osa_sip" FAKE_CLAUDE_DECISION="${W}/${dec}" \
          FAKE_CLAUDE_DELAY=${delay} "${cmd[@]}" --model tam --core ${core} --point ${point} --mode virtual --data-dir "${r}" --now ${now} \
          >"${W}/${n}_${side}.out" 2>"${W}/${n}_${side}.err"
      echo "rc $?" >> "${W}/${n}_${side}.out"
      sed -i "s#${r}#ROOT#g" "${W}/${n}_${side}.out"
    done
    for side in py c; do
      find "${W}/agent_${side}/cores/hold/tam/claude_ai/agent" -type f -exec sed -i "s#${W}/agent_${side}#ROOT#g" {} + 2>/dev/null
    done
    if diff "${W}/${n}_py.out" "${W}/${n}_c.out" >"${W}/d_${n}.txt" && \
       diff -r -x runs.log "${W}/agent_py/cores/hold/tam/claude_ai/agent" "${W}/agent_c/cores/hold/tam/claude_ai/agent" >>"${W}/d_${n}.txt" 2>&1; then
      echo "ok   ${n}: equal ($(tail -1 "${W}/${n}_py.out"), $(grep -o '"status": "[a-z]*"' "${W}/${n}_py.out" | head -1 || echo refused))"; pass=$((pass+1))
    else
      echo "FAIL ${n}: differs"; head -16 "${W}/d_${n}.txt" | cut -c1-300; fail=$((fail+1))
    fi
  done <<'RUNS'
entry_review 2026-11-02T09:15:00 dec_entry.json 20 claude_ai
pick_review 2026-11-02T20:45:00 dec_pick.json 30 claude_ai
entry_review 2026-11-03T09:15:00 dec_entry.json 1000 claude_ai
warning_review 2026-11-03T11:00:00 dec_entry.json 20 claude_ai
nope 2026-11-03T11:00:00 dec_entry.json 20 claude_ai
entry_review 2026-11-03T11:00:00 dec_entry.json 20 main
RUNS
else
  echo "FAIL no ${AGENT}: make -C cpp/build osa_hold_agent"; fail=$((fail+1))
fi
# the hold manager's slots with the trader off and on (cpp/bin/hold_manager_slots_test against manager.py)
SLOTS=${REPO}/cpp/bin/hold_manager_slots_test
if [ -x "${SLOTS}" ]; then
  mkdir -p "${W}/slots"
  PYTHONPATH="${PY}/osa_hold:${PY}/osa_sip" python3 "${HERE}/hold_trader/hold_manager_slots.py" "${W}/slots" >"${W}/slots_py.txt" 2>"${W}/slots_py.err"
  "${SLOTS}" "${W}/slots" >"${W}/slots_c.txt" 2>"${W}/slots_c.err"
  if [ -s "${W}/slots_py.txt" ] && diff "${W}/slots_py.txt" "${W}/slots_c.txt" >"${W}/d_slots.txt"; then
    echo "ok   manager_slots: equal ($(wc -l < "${W}/slots_py.txt") lines)"; pass=$((pass+1))
  else
    echo "FAIL manager_slots: differs"; head -16 "${W}/d_slots.txt" "${W}/slots_py.err" | cut -c1-300; fail=$((fail+1))
  fi
else
  echo "FAIL no ${SLOTS}: make -C cpp/build hold_manager_slots_test"; fail=$((fail+1))
fi
# the macro hooks of the hold run (cpp/bin/osa_tam_swing against osa_tam_swing_trades.py): the TAM model's recorded
# bars, a saved screener table with sectors and a macro events.json; no block, shadow and on: every file under
# screeners/ byte-equal (score tilts in the summary's macro entry; on: added to the scores; shadow / on: the macro
# line on the cards and in the levels CSV files)
SWING=${REPO}/cpp/bin/osa_tam_swing
if [ -x "${SWING}" ] && python3 "${HERE}/hold_trader/macro_run_fixture.py" "${W}/mrun" "${PY}" > "${W}/mrun.log" 2>&1; then
  for mode in none shadow on; do
    n=macro_run_${mode}
    for side in py c; do
      r=${W}/mrun/${side}-${mode}; mkdir -p ${r}/trading ${r}/proc/macro ${r}/var/stock_market_data
      cp ${W}/mrun/events.json ${r}/proc/macro/; cp ${W}/mrun/table/*.csv ${r}/var/stock_market_data/
      tilt='"score_tilt": {"tech_growth": {"hot": -2}, "financials": {"hot": -4}}'
      [ ${mode} = shadow ] && echo "{\"macro\": {\"enabled\": true, ${tilt}}}" > ${r}/trading/hold_settings_tam.json
      [ ${mode} = on ] && echo "{\"macro\": {\"enabled\": true, \"mode\": \"on\", ${tilt}}}" > ${r}/trading/hold_settings_tam.json
      if [ ${side} = py ]; then cmd=(python3 "${PY}/osa_tam/osa_tam_swing_trades.py"); else cmd=("${SWING}"); fi
      env TZ=America/New_York OSA_CORE_MAIN_DATA=${r} PYTHONPATH="${PY}/osa_tam:${PY}/osa_hold" "${cmd[@]}" --data-dir ${r} \
          --bars-file ${W}/mrun/bars.json --pool-source tables --no-watchlists --now 2026-10-23T17:00:00 --log-level ERROR > ${r}.log 2>&1
      rm -f ${r}/screeners/tam/.osa_tam_plans.lock
    done
    if [ -f ${W}/mrun/py-${mode}/screeners/tam/reports/tam_summary.json ] && diff -r ${W}/mrun/py-${mode}/screeners ${W}/mrun/c-${mode}/screeners > ${W}/d_${n}.txt; then
      echo "ok   ${n}: equal ($(find ${W}/mrun/py-${mode}/screeners -type f | wc -l) files, $(grep -c 'osa-hp-macro' ${W}/mrun/py-${mode}/screeners/tam/reports/tam_top10.inc.html) macro card lines, macro $(python3 -c "import json,sys; print(json.dumps(json.load(open(sys.argv[1])).get('macro', {}).get('tilts')))" ${W}/mrun/py-${mode}/screeners/tam/reports/tam_summary.json))"; pass=$((pass+1))
    else
      echo "FAIL ${n}: differs"; head -12 ${W}/d_${n}.txt | cut -c1-300; fail=$((fail+1))
    fi
  done
else
  echo "FAIL the macro run fixture (or no ${SWING}: make -C cpp/build osa_tam_swing)"; tail -3 ${W}/mrun.log; fail=$((fail+1))
fi
# the same for FAM (cpp/bin/osa_fam_hold against osa_fam_long_holds.py): the FAM model's recorded bars and the company
# fundamentals it read (one cache for both sides, --no-fund-fetch), the screener table and events.json, a watch list;
# the full run and a follow run two hours later; no block, shadow and on: every file under screeners/ and profiles/
# byte-equal (shadow / on: the macro line on the cards and in the levels CSV files)
FAMB=${REPO}/cpp/bin/osa_fam_hold
if [ -x "${FAMB}" ] && python3 "${HERE}/hold_trader/macro_run_fixture.py" "${W}/frun" "${PY}" fam > "${W}/frun.log" 2>&1; then
  for mode in none shadow on; do
    n=macro_run_fam_${mode}
    for side in py c; do
      r=${W}/frun/${side}-${mode}
      mkdir -p ${r}/trading ${r}/proc/macro ${r}/var/stock_market_data ${r}/var/osa_fam ${r}/profiles/openstock/watchlists
      cp ${W}/frun/events.json ${r}/proc/macro/; cp ${W}/frun/table/*.csv ${r}/var/stock_market_data/
      cp -r ${W}/frun/funds ${r}/var/osa_fam/fundamentals
      printf '# NAME:Tech Stocks\nAAPL NVDA INTC\n' > ${r}/profiles/openstock/watchlists/tech.txt
      tilt='"score_tilt": {"tech_growth": {"hot": -2}, "financials": {"hot": -4}}'
      [ ${mode} = shadow ] && echo "{\"macro\": {\"enabled\": true, ${tilt}}}" > ${r}/trading/hold_settings_fam.json
      [ ${mode} = on ] && echo "{\"macro\": {\"enabled\": true, \"mode\": \"on\", ${tilt}}}" > ${r}/trading/hold_settings_fam.json
      if [ ${side} = py ]; then cmd=(python3 "${PY}/osa_fam/osa_fam_long_holds.py"); else cmd=("${FAMB}"); fi
      for run in "--now 2026-10-23T17:00:00" "--follow --now 2026-10-23T19:00:00"; do
        env TZ=America/New_York OSA_CORE_MAIN_DATA=${r} PYTHONPATH="${PY}/osa_fam:${PY}/osa_hold" "${cmd[@]}" --data-dir ${r} \
            --bars-file ${W}/frun/bars.json --pool-source tables --no-fund-fetch ${run} --log-level ERROR >> ${r}.log 2>&1
      done
      rm -f ${r}/screeners/fam/.osa_fam_plans.lock
    done
    if [ -f ${W}/frun/py-${mode}/screeners/fam/reports/fam_summary.json ] && \
       diff -r ${W}/frun/py-${mode}/screeners ${W}/frun/c-${mode}/screeners > ${W}/d_${n}.txt && \
       diff -r ${W}/frun/py-${mode}/profiles ${W}/frun/c-${mode}/profiles >> ${W}/d_${n}.txt; then
      cards=$(grep -c 'osa-hp-macro' ${W}/frun/py-${mode}/screeners/fam/reports/fam_top10.inc.html)
      echo "ok   ${n}: equal ($(find ${W}/frun/py-${mode}/screeners ${W}/frun/py-${mode}/profiles -type f | wc -l) files, ${cards} macro card lines, macro $(python3 -c "import json,sys; print(json.dumps(json.load(open(sys.argv[1])).get('macro', {}).get('tilts')))" ${W}/frun/py-${mode}/screeners/fam/reports/fam_summary.json))"; pass=$((pass+1))
    else
      echo "FAIL ${n}: differs"; head -12 ${W}/d_${n}.txt | cut -c1-300; tail -n 3 ${W}/frun/py-${mode}.log ${W}/frun/c-${mode}.log; fail=$((fail+1))
    fi
  done
else
  echo "FAIL the FAM macro run fixture (or no ${FAMB}: make -C cpp/build osa_fam_hold)"; tail -3 ${W}/frun.log; fail=$((fail+1))
fi
# the hold manager on scripts of ticks (cpp/bin/hold_manager_sim_test against manager.py): the yield windows, SIP's run
# lock, the light stop watch, the uploads, the agent after a run
SIM=${REPO}/cpp/bin/hold_manager_sim_test
for f in "${HERE}"/hold_trader/sims/sim_*.json; do
  n=manager_$(basename "${f}" .json)
  if [ ! -x "${SIM}" ]; then echo "FAIL no ${SIM}: make -C cpp/build hold_manager_sim_test"; fail=$((fail+1)); break; fi
  mkdir -p "${W}/${n}/py" "${W}/${n}/c"
  OSA_DEV_DATA="${W}/${n}/py" PYTHONPATH="${PY}/osa_hold:${PY}/osa_sip" python3 "${HERE}/hold_trader/hold_manager_sim.py" "${f}" "${W}/${n}/py" >"${W}/${n}_py.txt" 2>"${W}/${n}_py.err"
  "${SIM}" "${f}" "${W}/${n}/c" >"${W}/${n}_c.txt" 2>"${W}/${n}_c.err"
  if [ -s "${W}/${n}_py.txt" ] && diff "${W}/${n}_py.txt" "${W}/${n}_c.txt" >"${W}/d_${n}.txt"; then
    echo "ok   ${n}: equal ($(grep -c ' start ' "${W}/${n}_py.txt") ticks with a start, $(grep -c '^history' "${W}/${n}_py.txt") history records)"; pass=$((pass+1))
  else
    echo "FAIL ${n}: differs"; head -16 "${W}/d_${n}.txt" "${W}/${n}_py.err" | cut -c1-300; fail=$((fail+1))
  fi
done
# the process checker's hold manager rows (cpp/bin/osa_proc_check against osa_sip_process_check.py) on a scratch day
PC=${REPO}/cpp/bin/osa_proc_check
if [ -x "${PC}" ]; then
  P=${W}/pc; mkdir -p ${P}/var/osa_hold_manager/tam ${P}/var/osa_sip_manager ${P}/etc/osa_hold_manager ${P}/logs ${P}/out_py ${P}/out_c
  echo '{"trader_mode": "virtual", "cores": ["main", "dev1"]}' > ${P}/etc/osa_hold_manager/tam.json
  TZ=America/New_York python3 - "${P}" <<'PYEOF'
import datetime, json, sys, time
P = sys.argv[1]
def at(h): return time.mktime(datetime.datetime.strptime('2026-11-24 ' + h, '%Y-%m-%d %H:%M').timetuple())
with open(P + '/var/osa_hold_manager/tam/history.jsonl', 'w') as f:
    for kind, a, core, hh, res in (('full', '03:00', 'main', '03:00', 'ok'), ('full', '03:00', 'dev1', '03:20', 'exit 1'),
                                   ('follow', '10:35', 'main', '10:35', 'ok'), ('cycle', '09:40', 'main', '09:40', 'ok'),
                                   ('stops', '09:35', 'main', '09:35', 'busy'), ('upload', 'after a pass', 'main', '09:41', 'ok'),
                                   ('agent:pick_review', 'after a run', 'dev1', '03:25', 'exit 2')):
        f.write(json.dumps({'day': '2026-11-24', 'kind': kind, 'at': a, 'core': core, 'start': at(hh), 'end': at(hh) + 5,
                            'duration': 5.0, 'rc': 0, 'result': res, 'summary': ''}) + '\n')
PYEOF
  echo '* * * * * ~/git/osa_prod/automate/osa_hold_manager.sh --model tam ensure' > ${P}/cron.txt
  for side in py c; do
    if [ ${side} = py ]; then cmd=(python3 "${PY}/osa_sip/osa_sip_process_check.py"); else cmd=("${PC}"); fi
    env -i PATH=/usr/bin:/bin HOME=${P} TZ=America/New_York OSA_DATA=${P} OSA_DEV_DATA=${P} OSAdata=${P} OSAvar=${P}/var OSAetc=${P}/etc OSAlogs=${P}/logs \
        OSAproc=${P}/proc OSA_SIP_MANAGER_DIR=${P}/var/osa_sip_manager "${cmd[@]}" --date 2026-11-24 --now "2026-11-24 11:10" \
        --crontab ${P}/cron.txt --out ${P}/out_${side} --quiet --no-png > /dev/null 2>&1
    grep -h "TAM " ${P}/out_${side}/sip_process_check_20261124.csv > ${P}/${side}.txt 2>/dev/null
  done
  if [ -s ${P}/py.txt ] && diff ${P}/py.txt ${P}/c.txt > ${W}/d_pc.txt; then
    echo "ok   proc_check_hold_rows: equal ($(wc -l < ${P}/py.txt) rows)"; pass=$((pass+1))
  else
    echo "FAIL proc_check_hold_rows: differs"; head -12 ${W}/d_pc.txt | cut -c1-300; fail=$((fail+1))
  fi
else
  echo "FAIL no ${PC}: make -C cpp/build osa_proc_check"; fail=$((fail+1))
fi
echo "hold trader parity: ${pass} equal, ${fail} failed"
[ ${fail} = 0 ]
