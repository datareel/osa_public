#!/bin/bash
# Similar setups in C++ (cpp/osa_trader/similar.h, cpp/bin/osa_similar, the trader's similar_setups 'log') against
# osa_public's python/osa_sip/osa_sip/similar.py (the development version), offline on the recorded fixture
# (automate/tests/similar/fixture: learning exports incl. a superseded DD.txt / DD.v2.txt pair and the reader's v1
# test day, annotations, SIP run inputs):
#   1. the CLI: every case of similar/cli_cases.txt must print exactly expected/cli_NN.out (DEV's output, rc too)
#   2. the trader hook (osa_similar --hook-test: similar::TraderHook + log_line, the code the trader runs) on
#      similar/hook_*.json: the 'similar' ledger lines (or none) must equal expected/hook_*.out; then the background
#      load, the setup cache ($OSAvar/osa_similar/setups: written, reused with the export unreadable, a day outside the
#      window pruned) and the warm-cache wait
#   3. the trader: a one-ticker dry_run replay day (similar/replay_setup.sh, no keys, no network) with similar_setups
#      'log' writes the 'similar' line and otherwise the same ledger as 'off' (a log line only); default off writes
#      none; OSA_ANALOGS_SHADOW=on adds the six analog_* shadow fields (None without a corpus, as DEV) and changes
#      nothing else; a failed 'similar' ledger write (OSA_TEST_LEDGER_FAIL_EVENT) ends the run; 'gate' with a boost never
#      passes the entry's risk per trade
#   4. the gate's boost size (osa_trader_rules risk.boost_intents): capped by the entry's own limits, re-checked against
#      the cash and the position checks, shrunk to fit (personal 12/10, release gate decision 3)
# No DEV Python needed. Opt-in live parity: OSA_CORE_PY_DIR=~/git/osa_public/python/osa_sip also runs DEV on every
# case and compares; --record (with OSA_CORE_PY_DIR) rewrites expected/ from DEV.
#   automate/tests/run_osa_similar_tests.sh [--record]
# Needs cpp/bin/osa_similar, cpp/bin/osa_trader and cpp/bin/osa_trader_rules (cmake --build cpp/build --target osa_similar
# osa_trader osa_trader_rules).

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

HERE=$(cd "$(dirname "$0")" && pwd)
REPO=$(cd "${HERE}/../.." && pwd)
BIN=${REPO}/cpp/bin/osa_similar
TRADER=${REPO}/cpp/bin/osa_trader
FIX=${HERE}/similar/fixture
EXP=${HERE}/similar/expected
PYDIR=${OSA_CORE_PY_DIR:-}
RECORD=0
[ "$1" = "--record" ] && RECORD=1
[ ${RECORD} = 1 ] && [ -z "${PYDIR}" ] && { echo "FAIL --record needs OSA_CORE_PY_DIR (osa_public's python/osa_sip)"; exit 1; }
for b in "${BIN}" "${TRADER}"; do
  [ -x "${b}" ] || { echo "FAIL no ${b}: build cpp first (cmake --build cpp/build --target osa_similar osa_trader)"; exit 1; }
done
W=$(mktemp -d)
trap 'chmod -R u+rw "${W}" 2>/dev/null; rm -rf -- "${W:?}"' EXIT
export OSAdata=${W}/osa_data OSA_DATA=${W}/osa_data OSAvar=${W}/osa_data/var TZ=America/New_York      # never the live data
unset OSA_ANALOGS_SHADOW
mkdir -p "${OSA_DATA}" "${EXP}"
pass=0; fail=0
ok() { echo "ok   $1"; pass=$((pass+1)); }
no() { echo "FAIL $1"; [ -n "$2" ] && echo "$2" | head -12 | cut -c1-300; fail=$((fail+1)); }
chk() { if eval "$2"; then ok "$1"; else no "$1" "$3"; fi; }
DATA=(--exports "${FIX}/export" --annotations "${FIX}/annotations.jsonl" --history "${FIX}/history")
dev() { PYTHONPATH="${PYDIR}" python3 -m osa_sip.similar "$@"; }

# ---- 1. the CLI
n=0
while IFS= read -r line; do
  case "${line}" in ''|'#'*) continue ;; esac
  n=$((n+1)); id=$(printf '%02d' ${n})
  read -r -a args <<< "${line}"
  { "${BIN}" "${args[@]}" "${DATA[@]}" 2>/dev/null; echo "rc=$?"; } > "${W}/c_${id}.out"
  if [ -n "${PYDIR}" ]; then
    { dev "${args[@]}" "${DATA[@]}" 2>/dev/null; echo "rc=$?"; } > "${W}/p_${id}.out"
    [ ${RECORD} = 1 ] && cp "${W}/p_${id}.out" "${EXP}/cli_${id}.txt"
    chk "cli ${id} live: C++ = DEV (${line})" 'cmp -s "${W}/c_${id}.out" "${W}/p_${id}.out"' "$(diff "${W}/p_${id}.out" "${W}/c_${id}.out")"
  fi
  chk "cli ${id}: as recorded (${line})" 'cmp -s "${W}/c_${id}.out" "${EXP}/cli_${id}.txt"' "$(diff "${EXP}/cli_${id}.txt" "${W}/c_${id}.out" 2>&1)"
done < "${HERE}/similar/cli_cases.txt"

# ---- 2. the trader hook
# DEV's hook on the same script: similar.TraderHook and the trader's _similar_log (the seen-key rule), as JSON lines
dev_hook() {
  PYTHONPATH="${PYDIR}" python3 - "$1" <<'PY'
import datetime, json, sys
from osa_sip import similar
doc = json.load(open(sys.argv[1]))
similar.BACKGROUND = bool(doc.get('background', False))
hook = similar.TraderHook(exports=doc['exports'], annotations=doc['annotations'], history=doc['history'],
                          cache_dir=doc['cache_dir'], days=doc.get('days', 5))
seen = {(r.get('ticker'), r.get('decision')): r.get('key') for r in doc.get('records', []) if r.get('event') == 'similar'}
for ev in doc['events']:
    if 'prime' in ev:
        hook.prime(datetime.date.fromisoformat(ev['prime'])); continue
    if 'wait' in ev:
        print('ready' if hook.wait(ev['wait']) else 'not ready'); continue
    r = hook.result(ev['ticker'], ev.get('row'), ev.get('session') or '', ev.get('last'), datetime.datetime.fromisoformat(ev['now']))
    if r is None or seen.get((ev['ticker'], ev['decision'])) == r.key:
        print('null'); continue
    seen[(ev['ticker'], ev['decision'])] = r.key
    print(json.dumps({'ticker': ev['ticker'], 'decision': ev['decision'], 'key': r.key, 'reason': r.summary}))
PY
}
script() {          # $1 template, $2 cache dir, $3 out
  sed -e "s#@FIX@#${FIX}#g" -e "s#@CACHE@#$2#g" "$1" > "$3"
}
for t in "${HERE}"/similar/hook_*.json; do
  name=$(basename "${t}" .json)
  script "${t}" "${W}/cache_${name}" "${W}/${name}.json"
  "${BIN}" --hook-test "${W}/${name}.json" > "${W}/c_${name}.out" 2>&1
  if [ -n "${PYDIR}" ]; then
    script "${t}" "${W}/pcache_${name}" "${W}/p_${name}.json"
    dev_hook "${W}/p_${name}.json" > "${W}/p_${name}.out" 2>&1
    [ ${RECORD} = 1 ] && cp "${W}/p_${name}.out" "${EXP}/${name}.txt"
    chk "${name} live: C++ = DEV" 'cmp -s "${W}/c_${name}.out" "${W}/p_${name}.out"' "$(diff "${W}/p_${name}.out" "${W}/c_${name}.out")"
    if [ -d "${W}/pcache_${name}" ]; then
      for f in "${W}/pcache_${name}"/*.json; do
        g=${W}/cache_${name}/$(basename "${f}")
        chk "${name} live: the cache file $(basename "${f}") = DEV's" 'cmp -s "${f}" "${g}"' "$(diff <(tr , '\n' < "${f}") <(tr , '\n' < "${g}") 2>&1)"
      done
    fi
  fi
  chk "${name}: as recorded" 'cmp -s "${W}/c_${name}.out" "${EXP}/${name}.txt"' "$(diff "${EXP}/${name}.txt" "${W}/c_${name}.out" 2>&1)"
done
C=${W}/cache_hook_inline
chk "hook: the cache holds the window's past days only" '[ "$(ls "${C}" | tr "\n" " ")" = "2026-11-10.json 2026-11-11.json 2026-11-12.json " ]' "$(ls -a "${C}")"
chk "hook: no temp file left" '[ -z "$(ls -a "${C}" | grep "\.tmp$")" ]'
# background: the first answer may be none (loading), after the wait the line, and the thread writes the cache
BG=${W}/bg; mkdir -p "${BG}"
want=$(sed -n 1p "${EXP}/hook_inline.txt")
script "${HERE}/similar/bg_cold.tpl" "${BG}/cache_cold" "${BG}/cold.json"
"${BIN}" --hook-test "${BG}/cold.json" > "${BG}/cold.out" 2>&1
first=$(sed -n 1p "${BG}/cold.out")
chk "hook background: loading -> none or the line, then ready" '{ [ "${first}" = null ] || [ "${first}" = "${want}" ]; } && [ "$(sed -n 2p "${BG}/cold.out")" = ready ]' "$(cat "${BG}/cold.out")"
chk "hook background: after the wait the line (none when the first call wrote it)" '[ "$(sed -n 3p "${BG}/cold.out")" = "$( [ "${first}" = null ] && echo "${want}" || echo null)" ]' "$(cat "${BG}/cold.out")"
chk "hook background: the thread wrote the cache" '[ -s "${BG}/cache_cold/2026-11-10.json" ] && [ -s "${BG}/cache_cold/2026-11-11.json" ]' "$(ls -a "${BG}/cache_cold" 2>&1)"
# warm: every day cached and the exports unreadable (same size / mtime): one bounded wait, the line from the cache
cp -a "${FIX}" "${BG}/fix"
sed -e "s#@FIX@#${BG}/fix#g" -e "s#@CACHE@#${BG}/cache_warm#g" "${HERE}/similar/bg_warm.tpl" > "${BG}/warm.json"
sed -e 's/"background": true/"background": false/' "${BG}/warm.json" > "${BG}/fill.json"
"${BIN}" --hook-test "${BG}/fill.json" > /dev/null 2>&1          # fill the cache of the copy
chmod 000 "${BG}/fix/export/2026/11/10.txt" "${BG}/fix/export/2026/11/11.v2.txt"
"${BIN}" --hook-test "${BG}/warm.json" > "${BG}/warm.out" 2>&1
chk "hook warm cache: one bounded wait, the line from the cache (the exports unreadable)" '[ "$(cat "${BG}/warm.out")" = "${want}" ]' "$(cat "${BG}/warm.out")"
touch -d '2026-11-01 00:00' "${BG}/fix/export/2026/11/10.txt"
"${BIN}" --hook-test "${BG}/fill.json" > "${BG}/stale.out" 2>&1
chk "hook: a changed export is not served from the cache (unreadable: no line, no error)" '[ "$(cat "${BG}/stale.out")" = null ]' "$(cat "${BG}/stale.out")"
chmod 644 "${BG}/fix/export/2026/11/10.txt" "${BG}/fix/export/2026/11/11.v2.txt"
echo '{}' > "${C}/2026-11-01.json"; : > "${C}/.2026-11-10.json.1.2.tmp"; : > "${C}/.2026-11-11.json.1.3.tmp"
touch -d '2 hours ago' "${C}/.2026-11-10.json.1.2.tmp"
"${BIN}" --hook-test "${W}/hook_inline.json" > /dev/null 2>&1
chk "hook: cache files before the window and old temp files pruned, a new temp file kept" '[ ! -e "${C}/2026-11-01.json" ] && [ ! -e "${C}/.2026-11-10.json.1.2.tmp" ] && [ -e "${C}/.2026-11-11.json.1.3.tmp" ] && [ -s "${C}/2026-11-11.json" ]' "$(ls -a "${C}")"

# ---- 3. the trader (a dry_run replay day: one list, recorded bars; no keys, no network)
R=${W}/replay; mkdir -p "${R}"
bash "${HERE}/similar/replay_setup.sh" "${R}" || no "replay setup"
run_replay() {      # $1 name, $2 settings json, rest: NAME=VALUE environment
  local name=$1 sett=$2; shift 2
  local wk=${R}/work_${name}
  rm -rf "${wk}"; mkdir -p "${wk}/db/learning" "${wk}/journal/losses"
  cp -a "${FIX}/export" "${wk}/db/learning/export"; cp "${FIX}/annotations.jsonl" "${wk}/journal/losses/"
  echo "${sett}" > "${R}/data/trading/trade_settings_paper.json"
  # the hook's cache filled first (as a running trader leaves it), so the first entry decision gets its line
  sed -e "s#@FIX@/export#${wk}/db/learning/export#" -e "s#@FIX@/annotations.jsonl#${wk}/journal/losses/annotations.jsonl#" \
      -e "s#@FIX@/history#${wk}/screeners/sip/reports/archive/history#" -e "s#@CACHE@#${R}/var_${name}/osa_similar/setups#" \
      -e 's/"background": true/"background": false/' "${HERE}/similar/bg_warm.tpl" > "${R}/fill_${name}.json"
  "${BIN}" --hook-test "${R}/fill_${name}.json" > /dev/null 2>&1
  env -i PATH=/usr/bin:/bin HOME="${R}/home" TZ=America/New_York OSA_DATA="${R}/data" OSAdata="${R}/data" OSAvar="${R}/var_${name}" "$@" \
    "${TRADER}" replay --mode dry_run --day 2026-11-12 --now 2026-11-13T09:00:00 --inputs "${R}/bars" --work-dir "${wk}" > "${R}/${name}.out" 2>&1
  echo $?
}
ledger() { cat "${R}/work_$1/trading/webull/dry_run/2026-11-12.jsonl" 2>/dev/null; }
strip_sim() { grep -v '"event": "similar"' | sed -e 's/^{"time": "[^"]*", //'; }
rc_off=$(run_replay off '{"similar_setups": "off"}')
rc_log=$(run_replay log '{"similar_setups": "log", "similar_days": 3}')
chk "trader replay: off and log both run (no not-ported error)" '[ "${rc_off}" = 0 ] && [ "${rc_log}" = 0 ] && ! grep -qi "not ported" "${R}/off.out" "${R}/log.out"' "$(head -5 "${R}/log.out")"
chk "trader replay: the day traded (an entry placed)" 'ledger off | grep -q "\"event\": \"placed\""' "$(ledger off | cut -c1-200 | head -5)"
chk "trader replay: default off writes no similar line" '! ledger off | grep -q "\"event\": \"similar\""'
chk "trader replay: log writes the similar line (ticker, decision, key, reason)" 'ledger log | grep "\"event\": \"similar\"" | grep -q "\"ticker\": \"SIMX\", \"decision\": \"entry\", \"key\": \"[0-9]*|[0-9]*/[0-9]*|[0-9]*/[0-9]*|[a-z_,]*\", \"reason\": \"[0-9]* similar (regular, "' "$(ledger log | grep similar | head -3)"
chk "trader replay: one line per change of substance (no repeats)" '[ "$(ledger log | grep "\"event\": \"similar\"" | sed "s/^{\"time\": \"[^\"]*\", //" | sort | uniq -d | wc -l)" = 0 ]'
chk "trader replay: a log line only, every other line the same as off" 'diff <(ledger off | strip_sim) <(ledger log | strip_sim) > /dev/null' "$(diff <(ledger off | strip_sim) <(ledger log | strip_sim) | head -6)"
rc_an=$(run_replay an '{"similar_setups": "off"}' OSA_ANALOGS_SHADOW=on)
chk "trader replay: OSA_ANALOGS_SHADOW=on runs (no not-ported error)" '[ "${rc_an}" = 0 ] && ! grep -qi "not ported" "${R}/an.out"' "$(head -5 "${R}/an.out")"
chk "trader replay: the six analog shadow fields on the entry line (None without a corpus)" 'ledger an | grep "\"event\": \"entry_levels\"" | grep -Eq "\"pct_under_peak\": null, (\"vwap\": [^,]*, )?\"analog_n\": null, \"analog_win\": null, \"analog_fade\": null, \"analog_ev\": null, \"analog_mae\": null, \"analog_dist\": null}"' "$(ledger an | grep '"entry_levels"' | head -2 | cut -c1-900)"
nshadow() { sed -e 's/, "analog_[a-z]*": null//g' | sed -e 's/^{"time": "[^"]*", //'; }
chk "trader replay: the analogs shadow changes nothing else" 'diff <(ledger off | nshadow) <(ledger an | nshadow) > /dev/null' "$(diff <(ledger off | nshadow) <(ledger an | nshadow) | head -6)"
rc_a0=$(run_replay a0 '{"similar_setups": "off"}' OSA_ANALOGS_SHADOW=no)
chk "trader replay: OSA_ANALOGS_SHADOW=no adds no field" '[ "${rc_a0}" = 0 ] && ! ledger a0 | grep -q analog_' "$(head -3 "${R}/a0.out")"
# a failed 'similar' ledger write (a full disk; OSA_TEST_LEDGER_FAIL_EVENT, tests only) ends the run as every other
# ledger write does (the replay reports it as {"ok": false, "error": ...}) (review 11/20: similar_log swallowed the LedgerWriteError and the run went on)
rc_lf=$(run_replay lf '{"similar_setups": "log", "similar_days": 3}' OSA_TEST_LEDGER_FAIL_EVENT=similar)
chk "trader replay: a failed similar ledger write ends the run" 'grep -q "\"ok\": false, \"error\": \"ledger .*write failed (similar)\"" "${R}/lf.out" && ! ledger lf | grep -q "\"event\": \"similar\""' "rc=${rc_lf} $(tail -3 "${R}/lf.out")"
chk "trader replay: nothing written after the failed similar line" '[ "$(ledger lf | wc -l)" -lt "$(ledger log | wc -l)" ]' "$(ledger lf | wc -l) vs $(ledger log | wc -l)"

# the gate's boost in the trader (decision 3, 12/10): SIMX's plan is already sized to its max_risk_per_trade (1,650
# shares, $165 to the stop), so a boost can add no share; before 12/10 it scaled up to 1.5x, capped only by the base
# max_position_dollars (past the risk per trade)
rc_gb=$(run_replay gb '{"similar_setups": "gate", "similar_days": 3, "similar_gate_min": 1, "similar_skip_win_rate": 0, "similar_half_win_rate": 0, "similar_boost_win_rate": 0.01}')
buys() { ledger "$1" | jq -r 'select(.event == "placed" and .intent.side == "BUY") | .intent.quantity' | paste -sd, ; }
chk "trader replay: gate boost runs and decides boost" '[ "${rc_gb}" = 0 ] && ledger gb | grep -q "\"event\": \"similar_gate\", \"ticker\": \"SIMX\", \"action\": \"boost\""' "$(head -3 "${R}/gb.out")"
chk "trader replay: a boost never passes the entry's risk per trade (550,550,550 as off)" '[ "$(buys gb)" = "$(buys off)" ] && [ "$(buys off)" = 550,550,550 ]' "gb=$(buys gb) off=$(buys off)"

# ---- 4. the gate's boost size (personal 12/10, release gate decision 3): planner::boost_intents through osa_trader_rules
# (risk.boost_intents: the trader's re-run of risk::check_entry on the boosted size). The boost is capped by the
# entry's own limits (max_position_dollars, max_risk_per_trade to the stop, max_shares) and must fit the settled cash
# and the position checks, shrinking to the biggest size that fits; nothing fits: the unboosted size.
RULES=${REPO}/cpp/bin/osa_trader_rules
if [ ! -x "${RULES}" ]; then
  no "boost: no ${RULES} (cmake --build cpp/build --target osa_trader_rules)"
else
  bq() {    # bq SETTINGS_EXTRA CASH STOP INTENTS [FACTOR] -> the boosted quantities, comma separated
    local s='{"max_position_dollars": 1000, "max_risk_per_trade": 100, "max_open_positions": 5, "max_orders_per_day": 50, "max_total_exposure": 1000000, "max_limit_drift_pct": 5'"$1"'}'
    printf '{"fn": "risk.boost_intents", "args": {"settings": %s, "settled_cash": %s, "stop": %s, "intents": %s, "factor": %s, "records": [], "prices": {}}}\n' \
      "${s}" "$2" "$3" "$4" "${5:-1.5}" | "${RULES}" 2>&1 | jq -r 'if .ok then ([.result[].quantity] | map(tostring) | join(",")) else "error: " + .error end' 2>&1
  }
  one='[{"ticker": "BST", "leg": "b1", "side": "BUY", "order_type": "LIMIT", "quantity": 100, "limit_price": 5.0}]'
  two='[{"ticker": "BST", "leg": "b1", "side": "BUY", "order_type": "LIMIT", "quantity": 60, "limit_price": 5.0}, {"ticker": "BST", "leg": "b2", "side": "BUY", "order_type": "LIMIT", "quantity": 40, "limit_price": 4.9}]'
  b=$(bq '' 10000 4.5 "${one}");                                 chk "boost: everything fits: 1.5x (100 -> 150)" '[ "${b}" = 150 ]' "${b}"
  b=$(bq ', "max_position_dollars": 600' 10000 4.5 "${one}");    chk "boost: capped by the entry's max_position_dollars (\$600 -> 120)" '[ "${b}" = 120 ]' "${b}"
  b=$(bq '' 600 4.5 "${one}");                                   chk "boost: shrinks to the settled cash (\$600 -> 120, was 150 over the cash)" '[ "${b}" = 120 ]' "${b}"
  b=$(bq ', "max_risk_per_trade": 130' 10000 4.0 "${one}");      chk "boost: shrinks to the risk per trade (\$130 at \$1 a share -> 130)" '[ "${b}" = 130 ]' "${b}"
  b=$(bq '' 10000 4.0 "${one}");                                 chk "boost: no room under the risk per trade: the unboosted 100" '[ "${b}" = 100 ]' "${b}"
  b=$(bq ', "max_shares": 110' 10000 4.5 "${one}");              chk "boost: capped by max_shares (110)" '[ "${b}" = 110 ]' "${b}"
  b=$(bq ', "max_open_positions": 0' 10000 4.5 "${one}");        chk "boost: a position check that refuses the boosted size: the unboosted 100" '[ "${b}" = 100 ]' "${b}"
  b=$(bq '' 400 4.5 "${one}");                                   chk "boost: the unboosted size over the cash too: unchanged (the earlier checks own that)" '[ "${b}" = 100 ]' "${b}"
  b=$(bq '' 10000 4.5 "${one}" 1.0);                             chk "boost: factor 1: unchanged" '[ "${b}" = 100 ]' "${b}"
  b=$(bq '' 10000 4.5 "${two}");                                 chk "boost: two legs scale together (60,40 -> 90,60)" '[ "${b}" = 90,60 ]' "${b}"
  b=$(bq '' 700 4.5 "${two}");                                   chk "boost: two legs shrink together to the cash (\$700 -> 85,56 = \$699.40)" '[ "${b}" = 85,56 ]' "${b}"
  b=$(bq ', "max_position_dollars": 0' 10000 4.5 "${one}");      chk "boost: no position limit: unchanged (as before)" '[ "${b}" = 100 ]' "${b}"
fi

echo "similar setups: ${pass} passed, ${fail} failed"
[ ${fail} = 0 ]
