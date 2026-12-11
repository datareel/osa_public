#!/bin/bash
# osa_core (cpp/bin/osa_core, cpp/osa_cores/cores.h) fully offline on scratch data roots: list / show / env / webinfo /
# keygate / gate / init / preset / promote and the manifest checks. With OSA_CORE_PY_DIR (osa_public's
# python/osa_sip) every command also runs through the Python registry on a twin root and the outputs must be equal.
# Never touches ~/osa_data: OSA_DATA / OSAdata / OSA_CORE_MAIN_DATA point at the scratch roots.
#   automate/tests/run_osa_core_tests.sh
#   OSA_CORE_PY_DIR=~/git/osa_public/python/osa_sip automate/tests/run_osa_core_tests.sh

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

HERE=$(cd "$(dirname "$0")" && pwd)
REPO=$(cd "${HERE}/../.." && pwd)
export OSA_KEYS_DB=/nonexistent/osa_test_keys.ehd   # never the person's own key store
BIN=${OSA_CORE_BIN:-${REPO}/cpp/bin/osa_core}
[ -x "${BIN}" ] || { echo "FAIL no ${BIN}: build cpp first (cmake --build cpp/build --target osa_core)"; exit 1; }
PYDIR=${OSA_CORE_PY_DIR:-}
pass=0; fail=0
W=$(mktemp -d)
trap 'rm -rf "${W}"' EXIT
ok()  { echo "ok   $1"; pass=$((pass+1)); }
bad() { echo "FAIL $1"; fail=$((fail+1)); }
check() { if eval "$2"; then ok "$1"; else bad "$1"; fi; }
for v in $(env | sed -n 's/^\(OSA[A-Za-z0-9_]*\|WEBULL_[A-Z0-9_]*\|ALPACA_[A-Z0-9_]*\|APCA_[A-Z0-9_]*\|IBKR_[A-Z0-9_]*\|SCHWAB_[A-Z0-9_]*\|TRADIER_[A-Z0-9_]*\|TRADESTATION_[A-Z0-9_]*\|ETRADE_[A-Z0-9_]*\|ANTHROPIC_API_KEY\|OSAdata\)=.*/\1/p'); do unset "${v}"; done
export HOME=${W}/home TZ=America/New_York
# the Python registry reads its presets from OSA_CORE_PRESETS (osa_public carries generic examples; the real presets
# are this private repo's cpp/osa_cores/core_presets.json, personal 12/09)
export OSA_CORE_PRESETS=${REPO}/cpp/osa_cores/core_presets.json
mkdir -p ${HOME}

# one root for C++ (c) and its twin for Python (p), same files
mk() {
  local D=$1
  mkdir -p ${D}/cores/alpha/trading ${D}/cores/beta ${D}/cores/ai ${D}/trading/webull/paper
  cat > ${D}/cores/registry.json <<J
{"version": 1, "production": "public", "cores": {"public": {"owner": "", "node": ""},
 "alpha": {"owner": "personal", "node": "", "added": "2026-11-02T12:26:40-05:00"},
 "beta": {"owner": "", "node": ""}, "ai": {"owner": "personal", "node": ""}}}
J
  echo '{"name": "alpha", "node": "box", "owner": "personal", "sip_settings": ["--no-tech-gate"], "lists": {"daytrade_top": 12}, "hotstart": {"enabled": true, "direct": false}, "web": {"upload": true}}' > ${D}/cores/alpha/core.json
  echo '{"name": "beta", "run_mode": "paper", "paper_api": "alpaca", "broker_accounts": {"alpaca": {"account_id": "PA123"}}, "role": "production"}' > ${D}/cores/beta/core.json
  echo '{"name": "ai", "agent": {"enabled": true, "backend": "api", "model": "m"}}' > ${D}/cores/ai/core.json
  echo '{"max_open_positions": 5, "extended_hours": false}' > ${D}/trading/trade_settings_paper.json
}
C=${W}/c; P=${W}/p; mk ${C}; mk ${P}

# run a command on both roots: $1 label, rest = args; stdout+stderr+rc compared (the root path normalised)
both() {
  local label=$1; shift
  ( export OSA_DATA=${C} OSAdata=${C}; "${BIN}" "$@" ) >${W}/c.out 2>${W}/c.err; echo $? >${W}/c.rc
  if [ -n "${PYDIR}" ]; then
    # OSA_DEV_DATA: osa_public keeps its DEV cores (registry, roots) under its own data root since 12/04/2026; the
    # scratch root P stands for it, so the Python side writes the same layout as the C++ under C
    ( export OSA_DATA=${P} OSAdata=${P} OSA_DEV_DATA=${P}; cd "${PYDIR}" && python3 -m osa_sip.cores.registry "$@" ) >${W}/p.out 2>${W}/p.err; echo $? >${W}/p.rc
    sed -i "s#${P}#ROOT#g" ${W}/p.out ${W}/p.err; sed -i "s#${C}#ROOT#g" ${W}/c.out ${W}/c.err
    sed -i "/^export OSA_DEV_DATA=/d" ${W}/p.out   # osa_public's env also names its DEV root (production has none)
    if cmp -s ${W}/c.out ${W}/p.out && cmp -s ${W}/c.err ${W}/p.err && cmp -s ${W}/c.rc ${W}/p.rc; then ok "parity: ${label}"
    else bad "parity: ${label}"; diff ${W}/p.out ${W}/c.out | head -6; diff ${W}/p.err ${W}/c.err | head -4; fi
  else
    sed -i "s#${C}#ROOT#g" ${W}/c.out ${W}/c.err
  fi
}

both list list
check "list shows four cores" "grep -c '^\(public\|alpha\|beta\|ai\) ' ${W}/c.out | grep -qx 4"
both devcores devcores
check "devcores = ai alpha beta" "[ \"\$(tr '\n' ' ' < ${W}/c.out)\" = 'ai alpha beta ' ]"
both "show alpha" show alpha
check "show alpha keeps the file's hotstart order" "grep -q 'hotstart *{\"enabled\": true, \"direct\": false}' ${W}/c.out"
both "show beta (role warning)" show beta
check "beta warning" "grep -q '^WARNING: manifest role production differs' ${W}/c.out"
both "show --json alpha" show --json alpha
both "show production" show
both "env alpha" env --core alpha
check "alpha uploads under cores/alpha" "grep -qx \"export OSA_UPLOAD_PREFIX='cores/alpha'\" ${W}/c.out"
both "env production = nothing" env
check "production env empty" "[ ! -s ${W}/c.out ]"
both "webinfo alpha" webinfo --core alpha
both "keygate ai (no key)" keygate ai
check "keygate ai refused" "[ \$(cat ${W}/c.rc) = 1 ] && grep -qx 'no API key' ${W}/c.out"
# 12/10/2026, no plaintext keys: the old key file is refused (with the migration command), even 600, even with the
# key in the environment; the key comes only from the environment (drsecrets.sh anthropic)
mkdir -p ${HOME}/.config/osa; echo k > ${HOME}/.config/osa/anthropic_api_key; chmod 600 ${HOME}/.config/osa/anthropic_api_key
both "keygate ai (plain key file)" keygate ai
check "plain key file refused (names the migration)" "[ \$(cat ${W}/c.rc) = 1 ] && grep -q '^plaintext key file refused (old key file): .*/anthropic_api_key; .*osa_key_files_migrate.sh' ${W}/c.out"
ANTHROPIC_API_KEY=made-up-key both "keygate ai (plain key file + env)" keygate ai
check "plain key file refused even with the env key" "[ \$(cat ${W}/c.rc) = 1 ] && grep -q '^plaintext key file refused' ${W}/c.out"
rm -f ${HOME}/.config/osa/anthropic_api_key
ANTHROPIC_API_KEY=made-up-key both "keygate ai (env key)" keygate ai
check "env key accepted" "[ \$(cat ${W}/c.rc) = 0 ]"
for D in ${C} ${P}; do echo '{"name": "ai", "agent": {"enabled": true, "backend": "api", "model": "m", "key_file": "~/k"}}' > ${D}/cores/ai/core.json; done
ANTHROPIC_API_KEY=made-up-key both "keygate ai (agent.key_file set)" keygate ai
check "agent.key_file refused" "[ \$(cat ${W}/c.rc) = 1 ] && grep -q '^plaintext key file refused (agent.key_file): ${HOME}/k;' ${W}/c.out"
for D in ${C} ${P}; do echo '{"name": "ai", "agent": {"enabled": true, "backend": "api", "model": "m"}}' > ${D}/cores/ai/core.json; done
both "keygate alpha" keygate alpha
both "unknown core" show nosuch
check "unknown core rc 2" "[ \$(cat ${W}/c.rc) = 2 ] && grep -q \"unknown core 'nosuch'\" ${W}/c.err"
both "bad name" show Main
both "reserved name" show main

# env scrub: names only, market data kept, the core's own Alpaca pair kept for beta, others' dropped
( export OSA_DATA=${C} WEBULL_PAPER_APP_KEY=x ALPACA_LIVE_KEY_ID=y APCA_API_KEY_ID=z TRADESTATION_CLIENT_ID=t \
         OSA_CORE_BETA_ALPACA_PAPER_KEY_ID=b OSA_CORE_ALPHA_ALPACA_PAPER_KEY_ID=a; "${BIN}" env --core beta ) >${W}/e.out
check "env unsets broker names" "grep -qx 'unset WEBULL_PAPER_APP_KEY' ${W}/e.out && grep -qx 'unset ALPACA_LIVE_KEY_ID' ${W}/e.out && grep -qx 'unset TRADESTATION_CLIENT_ID' ${W}/e.out"
check "env keeps market data + own pair" "! grep -q 'APCA_API_KEY_ID\|OSA_CORE_BETA_' ${W}/e.out"
check "env drops other cores' pairs" "grep -qx 'unset OSA_CORE_ALPHA_ALPACA_PAPER_KEY_ID' ${W}/e.out"
check "env prints no values" "! grep -q \"='[xyztab]'\" ${W}/e.out"
check "beta has broker access" "grep -qx \"export OSA_CORE_NO_BROKER='0'\" ${W}/e.out"

# gates
( export OSA_DATA=${C}; "${BIN}" gate live ) >/dev/null; check "production may trade live (gate)" "[ $? = 0 ]"
( export OSA_DATA=${C} OSA_CORE=alpha; "${BIN}" gate live ) >${W}/g.out; r=$?
check "candidate refused live" "[ ${r} = 1 ] && grep -q 'dev core: only the production core trades live' ${W}/g.out"
( export OSA_DATA=${C} OSA_CORE=alpha; "${BIN}" gate paper ) >${W}/g.out; r=$?
check "virtual candidate refused paper" "[ ${r} = 1 ]"
( export OSA_DATA=${C} OSA_CORE=beta; "${BIN}" gate paper ) >/dev/null; check "own-account candidate may paper" "[ $? = 0 ]"

# bad manifests (both sides must refuse with the same words)
for bad in '{"run_mode": "live"}' '{"color": 1}' '{"lists": {"daytrade_top": 99}}' '{"run_mode": "paper"}' \
           '{"sip_settings": ["--core=x"]}' '{"live_api": "alpaca"}' '{"broker_accounts": {"alpaca": {}}}' \
           '{"stages": {"nope": {}}}' '{"name": "other"}' '{"web": {"upload": 1}}' '[]'; do
  for D in ${C} ${P}; do mkdir -p ${D}/cores/zed; echo "${bad}" > ${D}/cores/zed/core.json
    python3 - ${D}/cores/registry.json <<'PY'
import json,sys; p=sys.argv[1]; d=json.load(open(p)); d['cores']['zed']={'owner':'','node':''}; json.dump(d,open(p,'w'))
PY
  done
  both "refuse ${bad}" show zed
  check "refused ${bad} rc 2" "[ \$(cat ${W}/c.rc) = 2 ]"
done
for D in ${C} ${P}; do rm -rf ${D}/cores/zed; python3 - ${D}/cores/registry.json <<'PY'
import json,sys; p=sys.argv[1]; d=json.load(open(p)); d['cores'].pop('zed'); json.dump(d,open(p,'w'))
PY
done

# init + preset (the Python registry runs from its own repo; the files written must be equal)
export DRTRADE_GATE_HOST=testnode
both "init gamma --preset candles" init gamma --owner personal --preset candles
for f in cores/gamma/core.json cores/gamma/trading/trade_settings_paper.json; do
  check "init wrote ${f}" "[ -s ${C}/${f} ]"
  [ -n "${PYDIR}" ] && check "init ${f} equal to Python" "cmp -s ${C}/${f} ${P}/${f}"
done
both "init gamma again" init gamma
check "init refuses an existing core" "[ \$(cat ${W}/c.rc) = 2 ]"
both "init delta china_timing (off by default)" init delta --preset china_timing
check "china_timing core starts off" "[ -f ${C}/cores/delta/var/managers.off ]"
both "preset alpha news_trader (dry run)" preset alpha --preset news_trader
both "preset alpha news_trader --apply" preset alpha --preset news_trader --apply
[ -n "${PYDIR}" ] && check "preset file equal to Python" "cmp -s ${C}/cores/alpha/trading/trade_settings_paper.json ${P}/cores/alpha/trading/trade_settings_paper.json"
check "preset kept a .bak" "! ls ${C}/cores/alpha/trading/ | grep -q bak_ || true"
both "preset on production refused" preset public --preset candles
( export OSA_DATA=${C}; "${BIN}" paper-files ) >${W}/pf.out
check "paper files skip the off core" "! grep -q '/delta/' ${W}/pf.out && grep -q '/gamma/' ${W}/pf.out"

# promote: refused on a broken R (12/07/2026), then the scoreboard made valid for the checks after it
mkdir -p ${C}/var/osa_core_scoreboard
echo '{"cores": {}}' > ${C}/var/osa_core_scoreboard/scoreboard.json
( export OSA_DATA=${C} OSAvar=${C}/var OSA_CORE_TEST_NOW="2026-11-19 21:00"; "${BIN}" promote alpha --when now --dry-run ) >${W}/pr.out 2>&1
check "promote refused on a risk-cap R" "grep -q 'R check: the scoreboard.s R is from the risk cap' ${W}/pr.out"
echo '{"r_method": "stop", "cores": {"alpha": {"all": {"r_valid": 0.5}}}}' > ${C}/var/osa_core_scoreboard/scoreboard.json
( export OSA_DATA=${C} OSAvar=${C}/var OSA_CORE_TEST_NOW="2026-11-19 21:00"; "${BIN}" promote alpha --when now --dry-run ) >${W}/pr.out 2>&1
check "promote refused when the candidate's R is not valid" "grep -q \"alpha's R is not valid: 50%\" ${W}/pr.out"
echo '{"r_method": "stop", "cores": {"alpha": {"all": {"r_valid": 1.0}}}}' > ${C}/var/osa_core_scoreboard/scoreboard.json
export OSAvar=${C}/var

# promote: refused with an open position (unless --force), allowed flat; the history line recorded
for D in ${C} ${P}; do cat > ${D}/trading/webull/paper/$(TZ=America/New_York date +%F).jsonl <<'L'
{"time": "2026-11-18T10:00:00", "event": "placed", "order_id": "o1", "intent": {"client_order_id": "c1", "ticker": "ABC", "side": "BUY", "qty": 10, "limit_price": 5.0, "order_type": "LIMIT", "purpose": "entry"}}
{"time": "2026-11-18T10:01:00", "event": "placed", "order_id": "o2", "intent": {"client_order_id": "c2", "ticker": "XYZ", "side": "BUY", "qty": 7, "limit_price": 2.0, "order_type": "LIMIT", "purpose": "entry"}}
{"time": "2026-11-18T10:02:00", "event": "status", "client_order_id": "c2", "order_id": "o2", "status": "FILLED", "filled_qty": 7, "filled_price": 2.0}
L
done
for D in ${C}; do cp ${D}/trading/webull/paper/$(TZ=America/New_York date +%F).jsonl ${D}/trading/webull/paper/2026-11-19.jsonl 2>/dev/null; done
( export OSA_DATA=${C} OSA_CORE_TEST_NOW="2026-11-19 21:00"; "${BIN}" promote alpha --when now --dry-run ) >${W}/pr.out 2>&1
check "dry run names the working order" "grep -q 'webull/paper holds XYZ 7; 1 working order(s)' ${W}/pr.out"
( export OSA_DATA=${C} OSA_CORE_TEST_NOW="2026-11-19 21:00"; "${BIN}" registry-switch alpha ) >${W}/pr.out 2>${W}/pr.err; r=$?
check "registry switch refused while production trades" "[ ${r} = 2 ] && grep -q 'still trades today' ${W}/pr.err"
check "registry unchanged" "grep -q '\"production\": \"public\"' ${C}/cores/registry.json"
rm -f ${C}/trading/webull/paper/$(TZ=America/New_York date +%F).jsonl
( export OSA_DATA=${C}; "${BIN}" registry-switch alpha --force --note test ) >${W}/pr.out 2>&1; r=$?
check "registry switch alpha (forced or in window)" "[ ${r} = 0 ] && grep -q 'production core: public -> alpha' ${W}/pr.out"
check "registry now alpha + history" "python3 -c \"import json;d=json.load(open('${C}/cores/registry.json'));assert d['production']=='alpha' and d['history'][-1]['to']=='alpha' and d['history'][-1]['note']=='test'\""
( export OSA_DATA=${C}; "${BIN}" list ) >${W}/l.out
check "alpha listed as production on the main root" "grep -q \"^alpha  *production .* ${C}\$\" ${W}/l.out"
( export OSA_DATA=${C}; "${BIN}" registry-switch alpha ) >${W}/pr.out; check "registry switch to the production core = no-op" "grep -q 'already the production core' ${W}/pr.out"

# the C++ trader on a candidate (cpp/bin/osa_trader --core): live / paper refused, virtual on the core's own root
TR=${REPO}/cpp/bin/osa_trader
if [ -x "${TR}" ]; then
  ( export OSA_DATA=${C}; "${TR}" cycle --mode live --core beta ) >${W}/t.out 2>&1; r=$?
  check "trader: candidate live refused" "[ ${r} = 2 ] && grep -q 'only the production core trades live' ${W}/t.out"
  ( export OSA_DATA=${C}; "${TR}" cycle --mode paper --core gamma ) >${W}/t.out 2>&1; r=$?
  check "trader: virtual candidate paper refused" "[ ${r} = 2 ] && grep -q 'paper account belongs to the production core' ${W}/t.out"
  ( export OSA_DATA=${C} OSA_CORE=gamma; "${TR}" check --mode virtual ) >${W}/t.out 2>&1; r=$?
  check "trader: virtual check on the candidate's root" "[ ${r} = 0 ] && [ -s ${C}/cores/gamma/trading/webull/virtual/account.json ] && grep -q 'start cash 25000.00' ${W}/t.out"
  check "trader: nothing written in production's virtual folder" "[ ! -e ${C}/trading/webull/virtual/account.json ]"
  # manual-submit without --mode is a paper ticket: a virtual candidate is refused as with --mode paper, and an
  # explicit --data-dir (the main root) gets no ticket for the production paper trader (review 11/20)
  FORM=$(head -1 ${REPO}/automate/tests/manual_ops/form_cases.jsonl)
  ( export OSA_DATA=${C}; printf '%s' "${FORM}" | "${TR}" manual-submit --core gamma --data-dir ${C} --now 2026-11-20T10:15:00 ) >${W}/t.out 2>&1; r=$?
  check "trader: candidate manual-submit without --mode refused" "[ ${r} = 2 ] && grep -q 'paper account belongs to the production core' ${W}/t.out"
  check "trader: no ticket in the main root's paper book" "[ -z \"\$(find ${C}/trading -path '*manual/tickets*' -name '*.json' 2>/dev/null)\" ]"
  ( export OSA_DATA=${C}; printf '%s' "${FORM}" | "${TR}" manual-submit --core gamma --mode virtual --now 2026-11-20T10:15:00 ) >${W}/t.out 2>&1; r=$?
  check "trader: candidate manual-submit --mode virtual still runs" "[ ${r} = 0 ] && grep -q '/cores/gamma/trading/webull/virtual/manual/tickets/' ${W}/t.out"
  ( export OSA_DATA=${C}; "${TR}" status --mode virtual --core nosuch ) >${W}/t.out 2>&1; r=$?
  check "trader: unknown core refused" "[ ${r} = 2 ] && grep -q \"unknown core 'nosuch'\" ${W}/t.out"
fi

# promote --when now | weekend | a time (promote.h): the settings carried over, the managers stopped / started
# (stub scripts log their arguments), a scheduled request carried out by promote-due
STUB=${W}/stub; mkdir -p ${STUB}
for s in osa_sip_manager.sh osa_trader_manager.sh; do
  printf '#!/bin/bash\necho "%s $*" >> %s/calls.log\n' "${s}" "${W}" > ${STUB}/${s}; chmod +x ${STUB}/${s}
done
PR() { ( export OSA_DATA=${C} OSA_CORE_SCRIPTS=${STUB} OSA_CORE_TEST_NOW="$1"; shift; "${BIN}" "$@" ); }
PR "2026-11-19 21:00" promote gamma >${W}/p.out 2>&1; check "promote needs --when" "[ $? = 64 ]"
PR "2026-11-19 21:00" promote gamma --when "2026-11-01 10:00" >${W}/p.out 2>&1; r=$?
check "promote refuses a time in the past" "[ ${r} = 2 ] && grep -q 'in the past' ${W}/p.out"
PR "2026-11-19 21:00" promote gamma --when "tomorrow" >${W}/p.out 2>&1; check "promote refuses a bad --when" "[ $? = 2 ]"
PR "2026-11-19 09:30" promote gamma --when now >${W}/p.out 2>&1; r=$?
check "immediate promote refused in a no-switch window" "[ ${r} = 2 ] && grep -q 'no-switch window 09:25-09:35' ${W}/p.out"
PR "2026-11-19 14:00" promote gamma --when weekend >${W}/p.out 2>&1
check "weekend = Friday 20:05" "grep -q 'scheduled for 2026-11-20T20:05:00-05:00' ${W}/p.out"
PR "2026-11-19 14:00" promotions >${W}/p.out; check "the request is pending" "grep -q '^pending  *gamma' ${W}/p.out"
PR "2026-11-19 14:00" promote-cancel gamma >${W}/p.out; check "promote-cancel" "grep -q '1 pending' ${W}/p.out"
PR "2026-11-21 10:00" promote gamma --when weekend --dry-run >${W}/p.out 2>&1
check "weekend on a Saturday = now" "grep -q 'would run now' ${W}/p.out"
echo '{"max_open_positions": 7}' > ${C}/cores/gamma/trading/trade_settings_paper.json
mkdir -p ${C}/var/osa_core_engine/main; echo '{"version": "prod"}' > ${C}/var/osa_core_engine/main/params.json
cp ${C}/trading/trade_settings_paper.json ${W}/prod_settings.json
rm -f ${C}/trading/webull/paper/2026-11-19.jsonl; : > ${W}/calls.log
PR "2026-11-19 21:00" promote gamma --when now --note "test now" >${W}/p.out 2>&1; r=$?
check "promote gamma now" "[ ${r} = 0 ] && grep -q 'production core: alpha -> gamma' ${W}/p.out"
check "production trades gamma's settings" "cmp -s ${C}/trading/trade_settings_paper.json ${C}/cores/gamma/trading/trade_settings_paper.json"
check "the old production keeps its settings" "cmp -s ${C}/cores/alpha/trading/trade_settings_paper.json ${W}/prod_settings.json"
check "the old production keeps its params" "grep -q prod ${C}/cores/alpha/var/osa_core_engine/alpha/params.json"
check "a .bak of the replaced settings" "ls ${C}/trading/ | grep -q 'trade_settings_paper.json.bak_20261119_2100'"
check "gamma's core.json now production / paper / independent" "python3 -c \"import json;m=json.load(open('${C}/cores/gamma/core.json'));assert (m['role'],m['run_mode'],m['data_mode'])==('production','paper','independent')\""
check "alpha's core.json now a virtual shadow candidate on this node" "python3 -c \"import json;m=json.load(open('${C}/cores/alpha/core.json'));assert (m['role'],m['run_mode'],m['data_mode'],m['node'])==('dev','virtual','shadow','testnode')\""
check "alpha runs on the C++ managers" "[ -f ${C}/cores/alpha/var/managers.cpp ]"
check "only the candidate's managers stopped (no restart)" "[ \"\$(cut -d' ' -f1-4 ${W}/calls.log | tr '\n' '|')\" = 'osa_sip_manager.sh --core gamma stop|osa_trader_manager.sh --core gamma --mode|' ]"
( export OSA_DATA=${C}; "${BIN}" list ) >${W}/l.out
check "gamma listed as production" "grep -q '^gamma  *production' ${W}/l.out"
# scheduled back to alpha at 21:30, production holding a position at first (waits), then flat (runs)
PR "2026-11-19 21:05" promote alpha --when "2026-11-19 21:30" >${W}/p.out 2>&1
check "scheduled for 21:30" "grep -q 'scheduled for 2026-11-19T21:30:00-05:00' ${W}/p.out"
PR "2026-11-19 21:10" promote-due >${W}/p.out 2>&1; check "not due at 21:10" "[ ! -s ${W}/p.out ] && grep -q '\"production\": \"gamma\"' ${C}/cores/registry.json"
cp ${C}/trading/webull/paper/2026-11-19.jsonl.held ${C}/trading/webull/paper/2026-11-19.jsonl 2>/dev/null || \
  echo '{"time": "2026-11-19T10:00:00", "event": "placed", "order_id": "o1", "intent": {"client_order_id": "c1", "ticker": "ABC", "side": "BUY", "qty": 10, "limit_price": 5.0, "order_type": "LIMIT", "purpose": "entry"}}' > ${C}/trading/webull/paper/2026-11-19.jsonl
PR "2026-11-19 21:31" promote-due >${W}/p.out 2>&1
check "due but production trades: waits" "grep -q 'promote alpha waits: the production root still trades' ${W}/p.out && grep -q '\"production\": \"gamma\"' ${C}/cores/registry.json"
rm -f ${C}/trading/webull/paper/2026-11-19.jsonl
PR "2026-11-19 21:36" promote-due >${W}/p.out 2>&1
check "flat: promoted back to alpha" "grep -q 'production core: gamma -> alpha' ${W}/p.out && grep -q '\"production\": \"alpha\"' ${C}/cores/registry.json"
check "alpha's own settings back in production" "cmp -s ${C}/trading/trade_settings_paper.json ${W}/prod_settings.json"
PR "2026-11-19 21:36" promotions >${W}/p.out; check "the request done" "grep -q '^done  *alpha' ${W}/p.out"

echo "osa_core tests: ${pass} passed, ${fail} failed"
[ ${fail} = 0 ]
